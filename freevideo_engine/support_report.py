"""One small, torch-free report per request, including failed requests."""
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import sys
import time

from . import __version__
from .monitoring import OtherPrograms, last_samples, power_limited, shared_gpu, thermal_slowdown, worker_gpu
from . import interrupted_runs
from .slow_cause import weight_wait
from .speedups import used
from .diagnostics import Redactor, is_link, read_bounded
from .diagnostic_resources import decode_ahead, kernel_receipt
from .video_report import fill, log_tail, made_by
from .monitoring import save

AGENT_VIDEO_STALL_SECONDS = 180


def agent_video_stalls(rows, *, now=None):
    now = time.time() if now is None else now
    result = []
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict) or row.get('status') != 'running':
            continue
        registered = row.get('video_registered_at')
        diagnostics = mapping(row.get('generation_poll_diagnostics'))
        last = mapping(diagnostics.get('last'))
        if (type(registered) not in (int, float) or now - registered < AGENT_VIDEO_STALL_SECONDS
                or not isinstance(row.get('id'), str) or not last):
            continue
        result.append(dict(task_id=row['id'], status='running', video_registered_at=registered,
            last_poll={key: last.get(key) for key in ('time', 'queue_state', 'history_entry',
                'history_success', 'freevideo_summary')}, poll_count=diagnostics.get('count')))
    return result


def number(value):
    return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


def mapping(value):
    return value if isinstance(value, dict) else {}


def encoder_sizes(actual_bytes, expected_bytes):
    """GiB with enough precision to distinguish unequal byte counts."""
    values = (Decimal(actual_bytes) / 2**30, Decimal(expected_bytes) / 2**30)
    for places in range(1, 11):
        unit = Decimal(10) ** -places
        sizes = tuple(f'{value.quantize(unit, rounding=ROUND_HALF_UP):f}' for value in values)
        if actual_bytes == expected_bytes or sizes[0] != sizes[1]:
            return sizes
    return sizes


def code_identity():
    package = Path(__file__).parent
    names = ('generate.py', 'policy.py', 'runtime.py', 'attention.py', 'decode.py', 'worker.py',
             'encode_worker.py', 'encoder_checkpoint.py', 'system.py')
    if sys.platform == 'darwin':
        names = ('macos_generate.py', 'macos_stages.py', 'macos_runtime.py', 'macos_encoder.py', 'macos_decode.py',
                 'macos_vdn.py', 'backends/mps.py', 'backends/mps_weights.py', 'backends/mps_fp8.py',
                 'backends/mps_linear.py', 'backends/mps_attention.py', 'backends/mps_nvfp4.py',
                 'backends/mps_delta.py', 'backends/mps_features.py', 'backends/mps_qk.py',
                 'backends/mps_mlx_attention.py', 'backends/mps_vae_encode.py', 'backends/mps_modulation.py',
                 'macos_compute.py', 'macos_decode_tiles.py',
                 'macos_encoder_attention.py', 'macos_encoder_linear.py',
                 'macos_memory.py', 'macos_conditions.py', 'macos_process_memory.py',
                 'attention.py', 'refine.py', 'reference_sampler.py', 'adaln.py', 'latent_upscale.py',
                 'media_encoding.py', 'media_conditioning.py', 'encoder_checkpoint.py', 'system.py')
    values = {}
    for name in names:
        try:
            values[name] = hashlib.sha256((package / name).read_bytes()).hexdigest()
        except OSError:
            values[name] = None
    return dict(version=__version__, files_sha256=values)


# Waiting under this share of a pass is not felt: two videos of one size differ by a few percent.
WAITED_SHARE = .05


def _waited(row):
    """Whether this sampling pass waited for its weights long enough to be felt."""
    seconds = [value for value in (number(value) for value in row.get('step_seconds') or []) if value]
    whole = sum(seconds) or number(row.get('sample_seconds'))
    waited = weight_wait(mapping(row.get('offload')))
    return bool(whole and waited and waited >= WAITED_SHARE * whole)


def virtual_memory_short(engine, planning=None):
    """What Windows virtual memory running out cost this request, or None.

    Only limits measured while it ran and named 'commit' count: the page file a
    person can enlarge. 'pinned' when loading locked fewer model layers in memory
    than planned; 'read_ahead' with the sampling passes (1-based) that gave up
    their extra read-ahead block. Low physical memory, a GPU driver limit or a
    refused allocation are not this, and other systems record no commit limit.
    Nor is a limit that cost nothing: only passes that waited for their weights count (_waited). 'managed': the page
    file was already left to Windows (`planning`: the request's resource_planning), so there is nothing to change.
    """
    engine = mapping(engine)
    passes = engine.get('sampling_passes')
    rows = [mapping(row) for row in passes] if isinstance(passes, list) and passes else [engine]
    waited = [_waited(row) for row in rows]
    if not any(waited):
        return None
    read_ahead = [index for index, row in enumerate(rows, 1)
                  if waited[index - 1] and mapping(row.get('offload')).get('host_prefetch_shared_reason') in ('live_host_pressure', 'host_headroom')
                  and mapping(row.get('offload')).get('host_prefetch_shared_limit') == 'commit']
    pinned = mapping(engine.get('load_breakdown')).get('host_pin_limit') == 'commit'
    if not (pinned or read_ahead):
        return None
    managed = [mapping(mapping(mapping(row).get('host_pressure')).get('page_file')).get('system_managed')
               for row in (planning if isinstance(planning, list) else [])]
    return dict(pinned=pinned, read_ahead=read_ahead, managed=True in managed)


def earlier_attempts(report, engine):
    """Seconds of this request's attempts before the last one that its engine's timers do not hold, or None.

    What the last attempt went on from without doing it again is in its sampling time already: a whole sampling, a whole
    first pass with its upscale, or the refinement steps of the attempt before. Single steps of a first pass are not."""
    spent = number(report.get('earlier_attempts_seconds'))
    if spent is None:
        return None
    rows = report.get('resource_attempts')
    own = {row['id'] for row in rows if isinstance(row, dict) and row.get('id')} if isinstance(rows, list) else set()
    if engine.get('sampling_reused') is True:
        return max(0., spent - (number(engine.get('sample_seconds')) or 0.)) if engine.get('sampling_source_attempt') in own else spent
    if engine.get('first_pass_source_attempt') not in own:
        return spent
    passes = [mapping(row) for row in engine.get('sampling_passes') or []] if isinstance(engine.get('sampling_passes'), list) else []
    held = 0.
    if passes and number(engine.get('reused_first_pass_seconds')) is None:
        held += (number(passes[0].get('sample_seconds')) or 0.) + (number(mapping(engine.get('latent_upscale')).get('stage_seconds')) or 0.)
    again = mapping(engine.get('refine_resume')).get('steps_reused')
    if len(passes) > 1 and type(again) is int and again > 0 and isinstance(passes[1].get('step_seconds'), list):
        held += sum(number(value) or 0. for value in passes[1]['step_seconds'][:again])
    return max(0., spent - held)


def summarize(report, engine, encoding, start=None):
    """start: what start_times.read said of this request's worker."""
    profile = mapping(report.get('profile'))
    policy = mapping(profile.get('policy'))
    cache_hit = any(mapping(report.get(k)).get(flag) is True for k, flag in
                    (('input_cache', 'conditioning_hit'), ('tuning', 'conditioning_cache_hit'), ('encoding', 'cache_hit')))
    preencoded = str(report.get('encoder_mode', '')).startswith('preencoded')
    # An upscale carries its preview's encoding receipt; that time was spent
    # by the preview request, not this one.
    from_preview = mapping(encoding).get('reused_from_preview') is True
    sampling_reused = engine.get('sampling_reused') is True
    stages = []
    # Substage timers overlap their parent. Only these top-level stages may
    # contribute to request accounting. Cached receipts describe a past run.
    for name, zh, value in (
        ('text_encoding', '文本编码（含加载）', 0 if cache_hit or preencoded or from_preview else encoding.get('work_seconds')),
        ('model_load', '视频模型准备与加载', engine.get('load_seconds')),
        ('sampling', '采样', engine.get('sample_seconds')),
        ('latent_save', '保存潜变量', engine.get('latent_save_seconds')),
        ('decode_save', '解码与视频保存', engine.get('decode_save_seconds'))):
        stages.append(dict(stage=name, label_zh=zh, seconds=number(value)))
        if name == 'sampling' and sampling_reused:
            stages[-1].update(reused_from_attempt=True, label_zh='采样（复用本次请求已完成的采样）')
        if name == 'text_encoding' and from_preview:
            stages[-1].update(reused_from_preview=True, label_zh='文本编码（复用预览的结果）')
    total = number(report.get('request_seconds'))
    measured = sum(row['seconds'] for row in stages if row['seconds'] is not None)
    waited = number(mapping(start).get('seconds'))
    if waited is not None and (total is None or measured + waited <= total + .01):
        # Before the model's own timer; it was part of the rest until now.
        stages.insert(1, dict(stage='engine_start', label_zh='启动视频进程与载入程序', seconds=waited))
        measured += waited
    earlier = earlier_attempts(report, engine)
    if earlier is not None and (total is None or measured + earlier <= total + .01):
        stages.insert(1, dict(stage='earlier_attempts', label_zh='前面没有做完的尝试（含重新开始前的等待）', seconds=earlier))
        measured += earlier
    accounting = 'partial: missing stage timers' if any(r['seconds'] is None for r in stages) else 'complete stage timers'
    if total is not None and measured <= total + .01:
        stages.append(dict(stage='other_or_unmeasured', label_zh='其他／未单独计时', seconds=max(0., total-measured)))
    elif total is not None:
        accounting = 'inconsistent: stage sum exceeds request time; no percentages assigned'
    for row in stages:
        row['request_percent'] = (100 * row['seconds'] / total if total and row['seconds'] is not None
                                  and measured <= total + .01 else None)
    ranked = sorted((r for r in stages if r['seconds'] is not None), key=lambda r: r['seconds'], reverse=True)
    config = mapping(engine.get('config')) or mapping(profile.get('engine'))
    offload = mapping(engine.get('offload'))
    sampling_memory = mapping(engine.get('sampling_memory'))
    decoder_read_ahead = mapping(engine.get('decoder_read_ahead'))
    hardware = mapping(report.get('runtime_hardware')) or mapping(policy.get('hardware'))
    steps = engine.get('step_seconds', [])
    steps = steps if isinstance(steps, list) and all(number(x) is not None for x in steps) else []
    kernels = kernel_receipt(engine)
    hints = []
    checkpoint = mapping(encoding.get('checkpoint'))
    actual, expected = number(checkpoint.get('bytes')), number(checkpoint.get('expected_bytes'))
    if checkpoint.get('tested_size') is False and actual is not None and expected is not None:
        actual, expected = encoder_sizes(actual, expected)
        hints.append(dict(kind='configuration',
            message='The text encoder file used is %s GiB, not the %s GiB file with the same name that FreeVideo installs and tests. '
                    'Results and speed are not guaranteed to match the tested version.' % (actual, expected),
            message_zh='这次使用的文本编码器文件为 %s GiB，不是 FreeVideo 安装并测试的同名文件（%s GiB）。'
                       '生成结果和速度都不保证与测试过的版本一致。' % (actual, expected)))
    if (mapping(engine.get('config')).get('resident_blocks') == 50
            and number(offload.get('transfers')) == 0 and number(offload.get('h2d_bytes')) == 0):
        hints.append(dict(kind='measured', message='All 50 transformer blocks are configured on GPU and recorded weight transfers are zero. '
            'A larger host weight cache cannot remove transfers from this placement. This does not prove full GPU residency is the fastest placement.',
            message_zh='全部 50 个模型块配置为 GPU 常驻，记录到的权重传输为零；增大 RAM 权重缓存不能再减少这条路径的传输，但这不证明全驻留是最快的放置方式。'))
    if ranked:
        hints.append(dict(kind='measured', message='Largest measured wall-time category: ' + ranked[0]['stage'],
                          message_zh='耗时最大的已记录类别：' + ranked[0]['label_zh']))
    if len(steps) > 1 and statistics.median(steps[1:]) > 0 and steps[0] > 2 * statistics.median(steps[1:]):
        hints.append(dict(kind='needs_investigation', message='First sampling step exceeds twice the later-step median. '
            'Check compilation, cache preparation and transfers; these timers do not identify the cause.',
            message_zh='第一步耗时超过后续步骤中位数的两倍；需检查编译、缓存准备及传输，不能仅据此认定是编译。'))
    if config.get('attention_cpu_outputs') or config.get('residual_offload'):
        hints.append(dict(kind='configuration', message='CPU attention/residual staging is active. Check live VRAM and '
            'policy decisions before attributing slow sampling to GPU compute.',
            message_zh='已启用 attention 输出或残差的 CPU 暂存；需结合当时剩余显存及策略理由判断采样变慢原因。'))
    passes = engine.get('sampling_passes')
    for index, row in enumerate(passes if isinstance(passes, list) else [], 1):
        # Staging is a capacity route. Several GiB of the budget left unused
        # means the plan was more conservative than the request needed, for
        # example 13.5 of 30.3 GiB used on a 32 GB card.
        staged = mapping(mapping(row).get('compute_configuration'))
        admission = mapping(mapping(row).get('pass_cache_admission'))
        budget, peak = number(admission.get('gpu_budget_bytes')), number(admission.get('measured_peak_reserved_bytes'))
        if (staged.get('attention_cpu_outputs') or staged.get('residual_offload')) and budget and peak \
                and budget - peak >= 4 * 2**30:
            hints.append(dict(kind='needs_investigation',
                message='Sampling pass %d staged in host memory while its peak used %.1f of a %.1f GiB VRAM budget. '
                        'The plan may be more conservative than this request needs; please report it with this file.'
                        % (index, peak / 2**30, budget / 2**30),
                message_zh='第 %d 遍采样启用了内存暂存，但峰值只用了 %.1f／%.1f GiB 显存预算，策略可能过于保守，请附上本文件反馈。'
                           % (index, peak / 2**30, budget / 2**30)))
    reserved = number(engine.get('torch_peak_reserved_bytes'))
    capacity = number(hardware.get('vram_total'))
    if hardware.get('system') == 'Windows' and reserved and capacity and reserved > capacity:
        hints.append(dict(kind='needs_investigation', message='CUDA allocator peak reservation exceeds physical VRAM. '
            'Check Windows shared GPU memory/system-memory fallback and allocator fragmentation. '
            'Reservation alone does not prove paging caused the slowdown.',
            message_zh='CUDA 分配器保留峰值超过物理显存；需检查 Windows 共享 GPU 内存／系统内存回退和分配碎片。仅凭 reserved 不能确认变慢由换页造成。'))
    memory_steps = sampling_memory.get('steps') or []
    windows_observations = [mapping(row).get('windows') for row in memory_steps] if isinstance(memory_steps, list) else []
    windows_observations.append(sampling_memory.get('incomplete_step_windows'))
    if any((number(mapping(mapping(row).get('local')).get('over_budget_samples')) or 0) > 0 for row in windows_observations):
        hints.append(dict(kind='measured', message='This process exceeded its Windows local video-memory budget during sampling. '
            'Compare the per-step nonlocal memory and latency; this is pressure evidence, not a measured PCIe paging rate.',
            message_zh='采样时进程超过了 Windows 分配的本地显存预算。请对照每步共享内存与耗时；这是压力证据，不是 PCIe 换页速率测量。'))
    gpu = worker_gpu(report)
    thermal = thermal_slowdown(gpu)
    if thermal:
        hints.append(dict(kind='measured', message='The GPU was in thermal slowdown for %d%% of its busy time: %d of %d MHz on '
            'average%s. Cooling limited this request, not the plan.' % (round(100 * thermal['share']), thermal['sm_clock_mean_mhz'],
            thermal['sm_clock_max_mhz'], ' at %.0f °C' % thermal['temperature_mean_c'] if thermal['temperature_mean_c'] else ''),
            message_zh='显卡在 %d%% 的计算时间里处于温控降频，平均 %d／%d MHz%s。这次用时受散热限制，不是规划问题。' % (
            round(100 * thermal['share']), thermal['sm_clock_mean_mhz'], thermal['sm_clock_max_mhz'],
            '，%.0f °C' % thermal['temperature_mean_c'] if thermal['temperature_mean_c'] else '')))
    limit = power_limited(gpu)
    if limit:
        hints.append(dict(kind='measured', message='The GPU was held back by its power limit for %d%% of its busy time: %d of %d MHz '
            'on average%s. The power limit slowed this request, not the plan.' % (round(100 * limit['share']),
            limit['sm_clock_mean_mhz'], limit['sm_clock_max_mhz'], ' at %.0f W' % limit['power_mean_w'] if limit['power_mean_w'] else ''),
            message_zh='显卡在 %d%% 的计算时间里因功耗限制降频，平均 %d／%d MHz%s。这次用时受功耗限制，不是规划问题。' % (
            round(100 * limit['share']), limit['sm_clock_mean_mhz'], limit['sm_clock_max_mhz'],
            '，%.0f W' % limit['power_mean_w'] if limit['power_mean_w'] else '')))
    shared = shared_gpu(gpu)
    if shared:
        hints.append(dict(kind='measured', message='Other programs used about %d%% of the GPU while this request was computing, '
            'and at least %d%% of it for %d%% of that time, so it ran slower than with the GPU to itself.' % (
            shared['other_mean_percent'], OtherPrograms.share_percent, round(100 * shared['share'])),
            message_zh='这次请求计算期间，其他程序占用了约 %d%% 的显卡，其中 %d%% 的时间里不低于 %d%%，所以比独占显卡时慢。' % (
            shared['other_mean_percent'], round(100 * shared['share']), OtherPrograms.share_percent)))
    helpers = shared_gpu(gpu, who='helpers')
    if helpers:
        # The same thresholds for FreeVideo's own other work (prompt model, pictures, music): ours to fix, not the user's.
        hints.append(dict(kind='measured', message="FreeVideo's other work used about %d%% of the GPU while this request was "
            'computing, and at least %d%% of it for %d%% of that time, so it ran slower than with the GPU to itself.' % (
            helpers['helpers_mean_percent'], OtherPrograms.share_percent, round(100 * helpers['share'])),
            message_zh='这次请求计算期间，FreeVideo 的其他任务占用了约 %d%% 的显卡，其中 %d%% 的时间里不低于 %d%%，所以比独占显卡时慢。' % (
            helpers['helpers_mean_percent'], round(100 * helpers['share']), OtherPrograms.share_percent)))
    short = virtual_memory_short(engine, report.get('resource_planning'))
    if short:
        done = (['locked fewer model layers in memory while loading'] if short['pinned'] else []) + (
            ['gave up its extra read-ahead block in sampling pass%s %s' % ('es' if len(short['read_ahead']) > 1 else '',
                                                                          ' and '.join(map(str, short['read_ahead'])))]
            if short['read_ahead'] else [])
        done_zh = (['加载时少锁定了部分模型层'] if short['pinned'] else []) + (
            ['第 %s 遍采样停用了额外的提前读取缓冲' % '、'.join(map(str, short['read_ahead']))] if short['read_ahead'] else [])
        hints.append(dict(kind='measured', message='Windows was low on virtual memory (system commit) during this request, '
            'so FreeVideo %s, and the graphics card waited for model layers. %s' % (' and '.join(done),
            'Windows already manages its size.' if short['managed'] else 'Increasing virtual memory can make generation faster.'),
            message_zh='这次请求中 Windows 虚拟内存（提交内存）不足，FreeVideo 因此%s，采样时显卡要等模型层。%s' % ('，'.join(done_zh),
            '它的大小已由系统管理。' if short['managed'] else '调大虚拟内存可以加快生成。')))
    attempts = report.get('resource_attempts', [])
    failures = [dict(state=r.get('state'), failure=r.get('failure')) for r in attempts
                if isinstance(r, dict) and r.get('failure')] if isinstance(attempts, list) else []
    if failures:
        if sampling_reused:
            hints.append(dict(kind='measured', message='Request includes %d failed attempt(s). Sampling timings describe the '
                'completed sampling reused by the decoder retry; the final attempt did not run sampling again.' % len(failures),
                message_zh='本次请求包含 %d 次失败尝试。采样计时来自本次请求已完成的采样；最终尝试复用其结果，只重试解码。' % len(failures)))
        else:
            hints.append(dict(kind='measured', message='Request includes %d failed attempt(s); their cost is outside the final successful sampling timer.' % len(failures),
                message_zh='本次请求包含 %d 次失败尝试，其开销未计入最终成功的采样计时。' % len(failures)))
    def budget(key, fallback):
        measured = number(policy.get(key))
        planned = number(profile.get(fallback))
        return measured if measured is not None else planned*1e9 if planned is not None else None
    return dict(status='complete' if report.get('success') is True else 'incomplete',
        request_seconds=total, accounting=accounting, stages=stages, findings=hints,
        kernels=kernels or None,
        speedups=used(engine, report) or None,
        largest_category=ranked[0]['stage'] if ranked else None,
        step_seconds=steps, completed_nfe=len(steps),
        sampling_plan=engine.get('sampling_plan') or report.get('sampling_plan'),
        continuation=engine.get('continuation') or report.get('continuation'),
        sampling_passes=engine.get('sampling_passes'), latent_upscale=engine.get('latent_upscale'),
        sampling_reused=sampling_reused,
        sampling_memory=sampling_memory or None,
        decoder_read_ahead={key: decoder_read_ahead[key] for key in (
            'state', 'read_bytes', 'total_bytes', 'allowance_bytes', 'target_bytes',
            'elapsed_seconds', 'gpu_allocation_bytes', 'private_buffer_bytes',
            'sampling') if key in decoder_read_ahead} or None,
        **({'decode_ahead': decode_ahead(engine['decode_ahead'])} if engine.get('decode_ahead') else {}),
        device_memory=mapping(engine.get('device_memory')) or None,
        seconds_per_completed_nfe=(sum(steps)/len(steps) if steps else None),
        conditioning_cache_hit=cache_hit, preencoded=preencoded, conditioning_from_preview=from_preview,
        geometry=report.get('geometry') or engine.get('geometry'),
        task=config.get('task'), effective_engine_config=config,
        config_scope='executed' if engine.get('config') else 'planned; executed config unavailable',
        weight_placement=dict(resident_blocks=config.get('resident_blocks'), pin_host_gb=config.get('pin_host_gb'),
            pinned_model_bytes=config.get('pinned_model_bytes'),
            pinned_host_allocated_bytes=config.get('pinned_host_allocated_bytes'),
            pinned_layer_count=offload.get('pinned_layer_count'), streamed_layer_count=offload.get('streamed_layer_count'),
            pinned_buffer_bytes=offload.get('pinned_buffer_bytes'), pageable_buffer_bytes=offload.get('pageable_buffer_bytes'),
            cuda_buffer_bytes=offload.get('cuda_buffer_bytes'),
            host_buffer_wait_seconds=offload.get('host_buffer_wait_seconds'),
            prefetch_wait_seconds=offload.get('prefetch_wait_seconds'),
            stream_weights=config.get('stream_weights'), transfers=offload.get('transfers'),
            h2d_bytes=offload.get('h2d_bytes'), host_stage_seconds=offload.get('host_stage_seconds'),
            direct_read_layers=offload.get('direct_read_layers'), direct_read_bytes=offload.get('direct_read_bytes'),
            host_prefetch=offload.get('host_prefetch'), host_prefetch_reads=offload.get('host_prefetch_reads'),
            host_prefetch_wait_seconds=offload.get('host_prefetch_wait_seconds'),
            host_prefetch_buffer_bytes=offload.get('host_prefetch_buffer_bytes'),
            host_prefetch_disabled_reason=offload.get('host_prefetch_disabled_reason'),
            host_prefetch_shared_reason=offload.get('host_prefetch_shared_reason'),
            host_prefetch_shared_limit=offload.get('host_prefetch_shared_limit'),
            host_pin_limit=mapping(engine.get('load_breakdown')).get('host_pin_limit'),
            h2d_seconds=offload.get('h2d_seconds'), timing_scope='Transfer/wait timers may overlap; do not add to wall time.',
            pinning_scope='pin_host_gb is requested decimal GB. pinned_model_bytes is actual weight payload; '
                          'pinned_host_allocated_bytes includes rounded active and cached host allocations at load. '
                          'Per-step host counters describe the process during sampling.'),
        decoder_options=profile.get('decoder'),
        hardware=hardware, failed_attempts=failures,
        budget_bytes=dict(gpu=budget('gpu_budget_bytes', 'gpu_budget_gb'),
                          ram=budget('ram_budget_bytes', 'inference_ram_budget_gb')),
        observed_memory=dict(
            sampling_allocated_bytes=engine.get('torch_peak_allocated_bytes'), sampling_reserved_bytes=reserved,
            final_stage_allocated_bytes=engine.get('final_stage_peak_allocated_bytes'),
            final_stage_reserved_bytes=engine.get('final_stage_peak_reserved_bytes'),
            whole_gpu_peak_bytes=mapping(mapping(report.get('resources')).get('gpu')).get('gpu_peak_bytes'),
            video_ram=mapping(mapping(report.get('resources')).get('ram')),
            encoding_ram=None if cache_hit or preencoded or from_preview else mapping(mapping(report.get('encoding_resources')).get('ram'))),
        encoder_metrics_scope=('cached receipt from a previous request; excluded from current timing' if cache_hit else
                               "the preview's receipt; excluded from current timing" if from_preview else 'this request'),
        compile_seconds=None,
        compile_scope=(sampling_memory.get('compiler_scope') or
                       'Compilation is not timed separately; never infer it from a slow first step.'))


REQUEST_FIELDS = ('seed', 'encoder_mode', 'profile', 'resource_planning', 'compatibility',
    'reclaimable_resident_models', 'idle_resources', 'tuning', 'input_cache', 'resource_attempts',
    'resource_prediction', 'resource_prediction_error', 'error', 'error_message', 'error_type',
    'resource_error', 'exception', 'encoding_failure', 'encoding_retry', 'phase', 'continuation', 'preflight_memory',
    'gpu_card', 'output_10bit', 'measured_pins', 'page',
    'prompt_as_written', 'prompt_rules', 'slow_by', 'reads_slowest', 'vram_others_gb')


def preview_receipts(output, read_json):
    """The finished preview an upscale continued from, as its own request.

    The upscale reuses the preview's text encoding and first pass. That time
    belongs to the earlier request, but its process (encoding, load, each
    first-pass step, decode, failed attempts) stays in the upscale's report
    so a problem in the preview remains visible.
    """
    report = read_json('preview .request.json', output.with_suffix('.request.json'))
    if not report.get('preview'):
        return None
    report = dict(report)
    engine = mapping(report.get('video')) or read_json('preview .engine.json', output.with_suffix('.engine.json'))
    encoding = mapping(report.get('encoding')) or read_json('preview .encoding.json', output.with_suffix('.encoding.json'))
    if not report.get('resources'):
        report['resources'] = dict(
            ram=read_json('preview .engine.memory.json', output.with_suffix('.engine.memory.json')),
            gpu=read_json('preview .engine.gpu.json', output.with_suffix('.engine.gpu.json')))
    if not report.get('encoding_resources'):
        report['encoding_resources'] = dict(
            ram=read_json('preview .encoding.memory.json', output.with_suffix('.encoding.memory.json')))
    return report, engine, encoding


def write_retry(output, report, *, index, retained, next_profile=None, decision=None):
    """Save each failed attempt before its replacement starts.

    A separate file keeps the failure evidence alongside the final request's
    complete timings and the cost of every failed attempt.
    """
    if type(index) is not int or not 1 <= index <= 3 or not isinstance(report, dict):
        return None
    rows = report.get('resource_attempts')
    if not isinstance(rows, list) or index > len(rows) or not isinstance(rows[index - 1], dict):
        return None
    request = dict(report, success=False)
    rows = [dict(row) if isinstance(row, dict) else row for row in rows[:index]]
    failed = rows[-1]
    previous = mapping(failed.get('recovery'))
    failed['recovery'] = dict(previous,
        next_profile=mapping(next_profile) or mapping(previous.get('next_profile')),
        decision=mapping(decision))
    request['resource_attempts'] = rows
    request['profile'] = mapping(failed.get('profile')) or mapping(report.get('profile'))
    request['resources'] = mapping(failed.get('resources'))
    request.pop('video', None)  # Read the failed worker's retained sidecars.
    return write(output, request, _retry=dict(stage='video', index=index, retained=retained))


def write_encoder_retry(output, encoding, *, index):
    """Save encoder OOM evidence while the failed attempt is still resident."""
    if type(index) is not int or not 1 <= index <= 3 or not isinstance(encoding, dict):
        return None
    return write(output, _retry=dict(stage='encoding', index=index, encoding=encoding))


RESIDENT_ROWS = 20
RESIDENT_NUMBERS = ('seconds', 'idle_seconds', 'released_gpu_bytes', 'worker_rss_bytes', 'worker_private_bytes')


def resident_releases(rows):
    """What the kept video worker did since the last request, in fixed words and numbers only. Another program
    that took the card is described by its card bytes; its name and pid are only on this machine's monitor."""
    found = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        item = {key: row[key] for key in ('action', 'reason')
                if isinstance(row.get(key), str) and re.fullmatch(r'[a-z_0-9]{1,40}', row[key])}
        item.update({key: row[key] for key in RESIDENT_NUMBERS
                     if isinstance(row.get(key), (int, float)) and not isinstance(row.get(key), bool)})
        if isinstance(row.get('role'), str) and re.fullmatch(r'[a-z_0-9]{1,40}', row['role']):
            item['role'] = row['role']
        for key in ('held', 'roles'):
            if isinstance(row.get(key), list):
                item[key] = [role for role in row[key] if isinstance(role, str) and re.fullmatch(r'[a-z_0-9]{1,40}', role)]
        if isinstance(row.get('other_programs_gpu_bytes'), list):
            item['other_programs_gpu_bytes'] = [size if type(size) is int else None
                                                for size in row['other_programs_gpu_bytes']]
        if item:
            found.append(item)
    return found[-RESIDENT_ROWS:]


FALLBACK_REASONS = ('switched_off', 'no_card_read', 'one_card')


def card_waited(value):
    """card_wait.Wait.record() with nothing else in it."""
    value = value if isinstance(value, dict) else {}
    found = {key: value[key] for key in ('times', 'seconds', 'needed_bytes', 'others_bytes')
             if type(value.get(key)) in (int, float) and 0 <= value[key] < 1e15}
    if value.get('ended') in ('again', 'ours', 'tries', 'cancelled'):
        found['ended'] = value['ended']
    return found


def multi_gpu_fallback(value):
    """The single-card fallback of the multi-GPU queue as it may leave this computer: a fixed reason and two small
    counts (cards found by the last read, reads made), or None."""
    if not isinstance(value, dict) or value.get('reason') not in FALLBACK_REASONS:
        return None
    counts = {key: value.get(key) for key in ('cards', 'reads')}
    if any(type(count) is not int or not 0 <= count <= 64 for count in counts.values()):
        return None
    return dict(reason=value['reason'], **counts)


def learned(output, request, bridge, preview_source=None, notes=()):
    """(the redactor of one run's report and log, whether its logs may be shown): it knows what the person wrote for this video, what
    they called things and where the files are. Not shown when what they wrote cannot be read: it could stand in them.
    `notes`: a list, told why."""
    redactor = Redactor([(str(output.parent), '<RUN>')])
    try:
        redactor.replacements.append((str(Path.home()), '<HOME>'))
    except (OSError, RuntimeError):
        pass
    include_logs = True
    prompts = [output.parent / 'prompt.txt', output.with_suffix('.artifacts') / 'prompt.txt']
    if preview_source:
        prompts += [preview_source.parent / 'prompt.txt', preview_source.with_suffix('.artifacts') / 'prompt.txt']
    # The bridge prompt exists before the worker creates its artifacts.
    # Live exports during startup must redact it too.
    for prompt in prompts:
        if not prompt.exists():
            continue
        try:
            if is_link(prompt) or is_link(prompt.parent):
                raise ValueError('Linked prompt omitted')
            raw, truncated = read_bounded(prompt, 64*1024)
            if truncated:
                raise ValueError('Prompt exceeds redaction limit')
            text = raw.decode('utf-8', errors='replace').strip()
            if text:
                redactor.prompts.add(text)
        except (OSError, ValueError):
            include_logs = False
            if isinstance(notes, list):
                notes.append('Log text omitted: prompt could not be read safely for redaction')
    # The run's own request files name its LoRAs; logs and errors repeat those names.
    for name in ('media.json', 'lora-request.json'):
        for folder in (output.parent, output.with_suffix('.artifacts')):
            if (folder / name).is_file() and not is_link(folder / name):
                try:
                    redactor.structured(json.loads(read_bounded(folder / name, 256*1024)[0].decode('utf-8-sig')))
                except (OSError, ValueError):
                    pass
    # What they called their own levels, and the LoRAs they added for them, stands in no request of the video.
    from .comfy_bridge import installation_root
    try:
        root = installation_root()
    except (OSError, ValueError):
        root = None                     # no installation: nothing was called anything
    if root is not None and not redactor.learn_acceleration(root):
        include_logs = False
        if isinstance(notes, list):
            notes.append('Log text omitted: the names of added LoRAs could not be read safely for redaction')
    redactor.structured(request)  # Learn prompts before redacting repeated error text.
    redactor.structured(bridge)
    redactor.learn_names(request)
    redactor.learn_names(bridge)
    return redactor, include_logs


def write(output, report=None, bridge=None, *, _retry=None, live=False, restarted=False, timeline=None):
    """Bounded JSON/log reads only. Failure to write must not fail generation.

    restarted: a live report of a run that an earlier ComfyUI process started; nothing is still running it.
    timeline: this run's progress as the page's process held it, for a report written when it may hold the next one's.
    """
    output = Path(output)
    notes = []
    def read_json(suffix, path=None):
        path = path if path is not None else output.with_suffix(suffix)
        try:
            if is_link(path):
                if path.exists():
                    notes.append(suffix + ': linked file omitted')
                return {}
            raw, truncated = read_bounded(path, 2 * 2**20)
            if truncated:
                notes.append(suffix + ': exceeds report limit')
                return {}
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise ValueError('Report must be an object')
            return value
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            notes.append(suffix + ': unreadable or invalid')
            return {}
    def sampling_sidecar(metrics, artifact_output):
        # A terminated worker may never return Engine.sample() or finalize its
        # metrics, although SamplingMemory persisted every completed step.
        observed = read_json('.sampling-memory.json', artifact_output.with_suffix('.sampling-memory.json'))
        current = mapping(metrics.get('sampling_memory'))
        def count(value):
            rows = value.get('steps')
            return len(rows) if isinstance(rows, list) else 0
        if observed and (not current or count(observed) > count(current)):
            return dict(metrics, sampling_memory=observed)
        return metrics
    try:
        request = report if isinstance(report, dict) else read_json('.request.json')
        video_retry = _retry and _retry['stage'] == 'video'
        encoder_retry = _retry and _retry['stage'] == 'encoding'
        engine_output = Path(_retry['retained']) / output.name if video_retry else output
        engine = mapping(request.get('video')) or read_json('.engine.json', engine_output.with_suffix('.engine.json'))
        engine = sampling_sidecar(engine, engine_output)
        steps = mapping(engine.get('sampling_memory')).get('steps')
        if isinstance(steps, list) and steps:
            from .monitoring import step_activity
            # A decoder retry reuses an earlier attempt's steps; that worker's
            # GPU samples were retained with the attempt.
            sampled_output = engine_output
            if engine.get('sampling_reused') is True:
                for row in request.get('resource_attempts') or ():
                    if (isinstance(row, dict) and row.get('id') == engine.get('sampling_source_attempt')
                            and isinstance(row.get('retained'), str)):
                        sampled_output = Path(row['retained']) / output.name
            step_activity(sampled_output.with_suffix('.engine.gpu.csv'), steps)
        encoding = mapping(request.get('encoding')) or read_json('.encoding.json')
        if encoder_retry:
            request = dict(request, success=False, phase='encoder_oom')
            engine = {}  # A reused CLI output path may hold an older video's sidecars.
            encoding = dict(_retry['encoding'])
            encoding['diagnostic_retry'] = dict(index=_retry['index'], final_attempt=_retry['index'] >= 3)
            attempts = encoding.get('encoder_attempts')
            latest = mapping(attempts[-1]) if isinstance(attempts, list) and attempts else {}
            stages = encoding.get('load_stages')
            last_stage = mapping(stages[-1]) if isinstance(stages, list) and stages else {}
            request['encoding_failure'] = dict(phase='encoder_oom', failure=dict(kind='gpu_oom',
                exception=latest.get('exception', []), gpu=latest or mapping(encoding.get('gpu')),
                memory=mapping(last_stage.get('memory'))))
        bridge = mapping(bridge) or read_json('comfy-request', output.parent / 'comfy-request.json')
        agent_poll = read_json('agent-generation-poll', output.parent / 'agent-generation-poll.json')
        preview_source = mapping(request.get('upscaled_preview')).get('output')
        preview_source = Path(preview_source) if isinstance(preview_source, str) and preview_source else None
        if preview_source and preview_source.name in ('', '.', '..'):
            preview_source = None
        redactor, include_logs = learned(output, request, bridge, preview_source, notes)
        preview = None
        try:
            preview = preview_receipts(preview_source, read_json) if preview_source else None
            if preview:
                redactor.structured(preview[0])
                redactor.learn_names(preview[0])
        except Exception:
            # A broken earlier request must not discard this request's report.
            preview = preview_source = None
            notes.append('preview request: unreadable')
        # Failed children never return their telemetry into request['resources'].
        # Their retained memory files must feed the summary, not just an unused
        # raw section of the local report.
        request = dict(request)
        attempts = request.get('resource_attempts')
        if isinstance(attempts, list) and not encoder_retry:
            from .diagnostic_resources import attempt_metrics
            restored = []
            for index, row in enumerate(attempts, 1):
                if not isinstance(row, dict):
                    restored.append(row)
                    continue
                row = dict(row)
                retained = row.get('retained')
                if video_retry and index == _retry['index']:
                    artifact_output = engine_output
                elif isinstance(retained, str) and retained:
                    artifact_output = Path(retained) / output.name
                elif index == len(attempts) and row.get('failure'):
                    artifact_output = output
                else:
                    restored.append(row)
                    continue
                metrics = mapping(row.get('metrics'))
                observed = sampling_sidecar(metrics, artifact_output)
                if observed is not metrics:
                    row['metrics'] = dict(metrics, **attempt_metrics(observed))
                restored.append(row)
            request['resource_attempts'] = restored
        if encoder_retry:
            request['resources'] = {}
        elif not request.get('resources'):
            request['resources'] = dict(ram=read_json('.engine.memory.json', engine_output.with_suffix('.engine.memory.json')),
                                       gpu=read_json('.engine.gpu.json', engine_output.with_suffix('.engine.gpu.json')))
        if not request.get('encoding_resources'):
            request['encoding_resources'] = dict(ram=read_json('.encoding.memory.json'))
        from .start_times import read_file as read_start
        try:
            start = {} if encoder_retry else read_start(engine_output.with_suffix('.engine.log'),
                                                        mapping(request.get('resources')).get('asked_at'))
        except Exception:   # one strange line of a log must not cost the whole report
            start = {}
            notes.append('engine start: not read')
        summary = summarize(request, engine, encoding, start)
        if start:
            summary['engine_start'] = start
        if made_by(request, bridge):
            gpu = None
            try:
                from .comfy_bridge import installation
                from .feedback import setup_hardware
                machine = installation()[1]         # names the card alone: what the computer is stands in the plan of the setup run
                gpu = machine.get('gpu_uuid')
                machine = mapping(machine.get('hardware')) or setup_hardware(machine)
                # How much was free when setup ran says nothing of this video.
                machine = {key: value for key, value in machine.items() if key not in ('vram_free', 'ram_available')}
            except Exception:
                machine = {}            # a computer that cannot be read leaves the rest of the report
            running = live and not restarted and bridge.get('status') in ('starting', 'running')
            fill(summary, request, bridge, machine, output.parent, running, gpu)
        try:
            from .comfy_bridge import installation_root
            from .desktop_runtime import launcher_root
            from .install_past import collect as install_past
            past = install_past(installation_root(), launcher_root())
        except Exception:
            past = {}
        if past:
            summary['installation'] = past
        try:
            from .precompile_state import collect as precompile_status
            precompile = precompile_status()
        except Exception:
            # Status collection is optional even when the installation is broken.
            from .diagnostic_resources import precompile as sanitize_precompile
            precompile = sanitize_precompile(None)
        summary['precompile'] = precompile
        from .diagnostic_resources import choice
        chosen = choice(bridge.get('choice'))
        if chosen:
            # The level and the time shown beside Generate: what the person expected, next to what it took.
            summary['choice'] = chosen
        from .accel_record import clean as accel_said
        accel = accel_said(bridge.get('accel'))
        if accel:
            # What was chosen on the acceleration page and what the video was really made with, the time shown and the time taken.
            seconds = dict({key: value for key, value in (chosen or {}).items() if key.startswith('estimate_')},
                           **({'took': summary['request_seconds']} if summary.get('request_seconds') is not None else {}))
            summary['accel'] = dict(accel, **({'seconds': seconds} if seconds else {}))
        if live and not restarted and bridge.get('status') in ('starting', 'running'):
            summary['status'] = 'running'
        if bridge.get('status') == 'reused':
            summary['status'] = 'reused'
        if video_retry or encoder_retry and _retry['index'] < 3:
            summary['status'] = 'retrying'
        payload = dict(schema_version=1, summary=summary,
            runtime_code=request.get('runtime_code'), collector_version=__version__,
            request={k:request[k] for k in REQUEST_FIELDS if k in request},
            engine=engine, encoding=encoding,
            memory=dict(video=request.get('resources'),
                        encoding=request.get('encoding_resources') or dict(ram=read_json('.encoding.memory.json')),
                        scope='Keep working RAM, PSS/RSS, commit and whole-GPU/allocator observations separate. '
                              'Cached encoder receipts do not describe this request’s peak.'),
            bridge={k:bridge[k] for k in ('status', 'error', 'bridge_seconds', 'engine_process_seconds', 'waited', 'bridge_wall_seconds', 'sampling_cache_install', 'encoder_prewarm', 'traceback', 'busy_lock', 'ended_after_success_seconds') if k in bridge},
            collection_notes=notes, log_tails={})
        try:
            # What the Generation speed page says of this run, so a reader starts from it and can see a wrong one.
            from .comfy_bridge import installation_root
            from .speed_compare import conclusion
            speed = conclusion(installation_root(), engine_output)
        except Exception:
            speed = None
        if speed:
            payload['speed'] = speed
        try:
            from .comfy_bridge import installation_root
            from .download_notes import collect
            downloads = collect(installation_root())
        except Exception:
            downloads = []
            notes.append('downloads: not read')
        if downloads:
            payload['downloads'] = downloads
        stalled = agent_video_stalls(bridge.get('agent_generation_jobs') or
                                     agent_poll.get('agent_generation_jobs'))
        if stalled:
            payload['agent_generation_stalls'] = stalled
        try:
            from .given_pictures import compare
            pictures = compare(request, output.parent)
        except Exception:
            pictures = []
            notes.append('given pictures: not compared')
        if pictures:
            payload['given_pictures'] = pictures
        releases = resident_releases(bridge.get('resident_since_last'))
        if releases:
            payload['bridge']['resident_since_last'] = releases
        try:
            from .oom_guard import recovered
            rescued = (engine or {}).get('oom_recovered') if isinstance(engine, dict) else None
            rows = list(rescued or []) + recovered()
        except Exception:
            rows = []
        if rows:
            payload['oom_recovered'] = rows[-8:]
        try:
            if preview:
                previous, previous_engine, previous_encoding = preview
                previous_summary = summarize(previous, previous_engine, previous_encoding)
                payload['preview_request'] = dict(label_zh='预览阶段（之前的请求）',
                    scope='The preview this upscale continued from: an earlier request with its own encoding, load, '
                          "first pass and decode. Its time is not part of this request's request_seconds or stage table.",
                    runtime_code=previous.get('runtime_code'), summary=previous_summary,
                    request={k: previous[k] for k in REQUEST_FIELDS if k in previous},
                    engine=previous_engine, encoding=previous_encoding,
                    memory=dict(video=previous.get('resources'), encoding=previous.get('encoding_resources')))
            elif preview_source:
                # A preview deleted since keeps the section its upscale's final
                # report saved. Only a live export reads it: its run folder
                # belongs to this request, while a reused CLI output path may
                # hold an older video's report.
                saved = mapping(read_json('.debug.json').get('preview_request')) if live else {}
                if saved.get('summary'):
                    payload['preview_request'] = saved
                else:
                    notes.append('preview request: unavailable')
        except Exception:
            payload.pop('preview_request', None)
            notes.append('preview request: unreadable')
        seconds = number(mapping(mapping(payload.get('preview_request')).get('summary')).get('request_seconds'))
        if seconds is not None:
            summary['findings'].append(dict(kind='measured',
                message='This request continued from a preview, an earlier request of %.0f s. The preview\'s encoding, '
                        'load, first pass and decode are reported under preview_request and are not counted here.' % seconds,
                message_zh='本次请求从预览继续，预览是之前的一次请求（%.0f 秒）。预览的编码、加载、一采和解码单独列在'
                           '“预览阶段（之前的请求）”（preview_request），不计入本次用时。' % seconds))
        rewrite = read_json('prompt-rewrite', output.parent / 'prompt-rewrite.json')
        if rewrite.get('schema') == 'freevideo.prompt-vlm':
            payload['prompt_rewrite'] = rewrite
            payload['prompt_rewrite']['timing_scope'] = 'Before video generation; excluded from video request_seconds'
        if isinstance(bridge.get('result_cache'), dict):
            payload['bridge']['result_cache'] = {key: bridge['result_cache'][key]
                for key in ('enabled', 'hit', 'forced', 'stored')
                if type(bridge['result_cache'].get(key)) is bool}
            # Fixed counters and stage names only; never paths or cache keys.
            for key in ('inspection', 'store_inspection'):
                check = mapping(bridge['result_cache'].get(key))
                if not check:
                    continue
                shown = {k: check[k] for k in ('seconds', 'files', 'bytes_read', 'reused_hashes')
                         if type(check.get(k)) in (int, float) and math.isfinite(check[k]) and check[k] >= 0}
                if check.get('status') in ('complete', 'timeout', 'busy', 'unavailable'):
                    shown['status'] = check['status']
                if check.get('phase') in ('starting', 'code', 'models', 'settings', 'packages', 'inputs', 'output'):
                    shown['phase'] = check['phase']
                shown['phase_seconds'] = {k: v for k, v in mapping(check.get('phase_seconds')).items()
                    if k in ('code', 'models', 'settings', 'packages', 'inputs', 'output')
                    and type(v) in (int, float) and math.isfinite(v) and v >= 0}
                payload['bridge']['result_cache'][key] = shown
        preview_tokens = mapping(mapping(payload.get('preview_request')).get('encoding')).get('token_summary')
        from .comfy_progress import progress_timeline
        from .progress_timeline import validate as validate_timeline
        timeline = validate_timeline(progress_timeline(output) if timeline is None else timeline)
        if timeline is not None:
            payload['progress_timeline'] = timeline
            summary['progress_timeline'] = dict(events=len(timeline['events']), dropped=timeline['dropped'])
        # Scrub structured prompts before processing log tails that may repeat them.
        payload = redactor.structured(payload)
        if live:
            payload['snapshot'] = dict(collected_at=time.time(), running=summary['status'] == 'running')
            if restarted:
                payload['snapshot']['restarted_since_run'] = True
        # The generic secret redactor matches "token_summary" as a token key.
        # Restore only its fixed numeric counts, never token IDs or text.
        from .diagnostic_resources import token_summary
        payload['encoding']['token_summary'] = token_summary(encoding.get('token_summary'))
        if mapping(mapping(payload.get('preview_request')).get('encoding')):
            payload['preview_request']['encoding']['token_summary'] = token_summary(preview_tokens)
        for suffix in ('.engine.log', '.encoding.log', '.lora.log'):
            path = (engine_output if suffix == '.engine.log' else output).with_suffix(suffix)
            if include_logs and path.is_file() and not is_link(path):
                raw, truncated = read_bounded(path, 8192)
                payload['log_tails'][suffix] = redactor.text(raw.decode('utf-8', errors='replace'), engine=True)
        if bridge and include_logs:
            path = output.parent / 'generate.log'
            if path.is_file() and not is_link(path):
                raw, _ = read_bounded(path, 8192)
                payload['log_tails']['generate.log'] = redactor.text(raw.decode('utf-8', errors='replace'), engine=True)
        if include_logs and made_by(request, bridge):
            said = log_tail(output, bridge, live and not restarted, 8192)
            if said:
                payload['log_tails']['video-part.log'] = redactor.text(said.decode('utf-8', errors='replace'), engine=True)
        def clean(value, key=''):
            if isinstance(value, dict):
                return {k:clean(v, k) for k,v in value.items()}
            if isinstance(value, list):
                return [clean(v, key) for v in value]
            if isinstance(value, str):
                # Keep a useful relative name (for example ``<RUN>/video.mp4``
                # or ``models/cache.safetensors``) while removing drive
                # letters, usernames, mounts and unrelated parent folders.
                if redactor._path_key(key):
                    return redactor.path(value)
                return redactor.text(value, engine=redactor.engine_field(key))
            return value
        suffix = '.live.debug.json' if live else '.debug.json'
        if _retry:
            suffix = ('.encoder-retry-' if encoder_retry else '.retry-') + str(_retry['index']) + '.debug.json'
        target = output.with_suffix(suffix)
        cleaned = clean(payload)
        # Like token_summary, text_tokens is numeric shape metadata; restore
        # only this allowlisted section after the generic secret redactor.
        cleaned['summary']['precompile'] = precompile
        if timeline is not None:
            # Counter slashes in fixed label keys look like paths to the text
            # scrubber. Restore only the receipt already validated above.
            cleaned['progress_timeline'] = timeline
        try:
            # Whether /app/ showed the new page or sent the browser to the old one, and why: fixed words and a relative
            # file name of the build, checked by app_serve.public() (it is added after clean(), whose path scrubber
            # would take the file name's slashes for a path).
            from .app_serve import current as app_page
            page = app_page()
            if page is not None:
                cleaned['app_page'] = page
        except Exception:
            pass
        try:
            # What each attempt ran with and what the recommended stack would have been: codes, numbers and yes or no,
            # copied field by field by observe.public() (after clean(), which would take the slash of a code for a path).
            if request.get('schemes'):
                from .schemes.observe import public as public_schemes
                cleaned['schemes'] = public_schemes(request['schemes'])
        except Exception:
            pass
        try:
            # The error of a request the GPU checks stopped names the failed ones at most: the report has them all.
            from .failure_details import KERNEL_CHECKS_FAILED, kernel_check_report
            if KERNEL_CHECKS_FAILED in json.dumps([cleaned.get(key) for key in ('bridge', 'request', 'encoding', 'log_tails')]):
                checks = kernel_check_report(redactor.text)
                if checks:
                    cleaned['kernel_checks'] = checks
        except Exception:
            pass
        from .diagnostic_summary import summary_report
        cleaned['analysis'] = summary_report(cleaned)
        try:
            # Why the ComfyUI before this one stopped, when the launcher saw it end in this launcher run: numbers and
            # fixed words. An exit from an earlier run is about another time and is left out.
            from .comfy_bridge import installation_root
            from .engine_exit import current, public
            stopped = public(current(installation_root()))
            if stopped:
                cleaned['engine_exit'] = stopped
        except Exception:
            pass
        after_fast = bridge.get('after_fast')
        if isinstance(after_fast, str) and after_fast:
            # The Fast level did not finish and this run made the video with Light: Fast's own failure, redacted.
            cleaned['after_fast'] = redactor.text(after_fast[:4000], engine=True)
        if bridge.get('model_files_checked') in ('whole', 'damaged', 'not_checked'):
            # Whether the model's files were whole after a calculation that went wrong (comfy_bridge.read_model_files).
            cleaned['model_files_checked'] = bridge['model_files_checked']
        stood = mapping(bridge.get('stood_still'))
        if stood:
            # Nothing of the run moved for this long at this stage (run_still): kept when it goes on or is ended after all.
            cleaned['stood_still'] = {key: stood[key] for key in ('step', 'silent_seconds', 'still_seconds') if type(stood.get(key)) is int}
            if isinstance(stood.get('phase'), str) and re.fullmatch(r'[a-z][a-z0-9_-]{0,47}', stood['phase']):
                cleaned['stood_still']['phase'] = stood['phase']
        waited_card = card_waited(bridge.get('waited_for_card'))
        if waited_card:
            # There was no room on the card though the video took the least it can: how long it waited, and how often it went on by itself (card_wait).
            cleaned['waited_for_card'] = waited_card
        fallback = multi_gpu_fallback(bridge.get('multi_gpu_fallback'))
        if fallback is not None:
            # The launcher started this ComfyUI for the multi-GPU queue, which could not start: why, as fixed words and counts.
            cleaned['multi_gpu_fallback'] = fallback
        if live and restarted and bridge.get('status') in interrupted_runs.UNFINISHED:
            # The run was cut off (a restart, a power loss, a forced stop): what the card did up to then, from the run's
            # sample file only, as numbers.
            samples = last_samples(engine_output.with_suffix('.engine.gpu.csv'))
            if samples:
                cleaned['gpu_samples'] = samples
        try:
            # When the engine's event loop was held up: what every thread was doing (file names, lines and functions only).
            from .comfy_bridge import installation_root
            from .loop_stall import read as read_stalls
            stalls = read_stalls(installation_root())
            if stalls:
                cleaned['loop_stalls'] = stalls
        except Exception:
            pass
        try:
            # Long videos split on the 15 s assumption because the machine's limit was not known in time: numbers only.
            from .comfy_bridge import installation_root
            from .agent.length import assumed_records
            assumed = assumed_records(installation_root())
            if assumed:
                cleaned['length_limit_assumed'] = assumed
        except Exception:
            pass
        from .plugin_code import unnamed
        save(target, unnamed(cleaned))
        return target
    except Exception:
        # Diagnostics must not turn a saved video into a failed request, nor
        # replace an original OOM/error with a secondary reporting exception.
        return None
