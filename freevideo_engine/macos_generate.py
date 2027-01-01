"""Native request entry point, using shared leases, supervision and reports.

Encoding and generation use separate children so their weights never overlap.
No tensor runtime is imported by this supervisor. CUDA orchestration is unchanged.
"""
import argparse
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import shutil
import sys
import time
import traceback

from . import processes
from .geometry import geometry
from .locking import LOCK_ENV, runtime_lock
from .monitoring import save
from .music_request import for_model
from .paths import data_root

GiB = 2**30
from .macos_compute import ENGINE_TRIPWIRE_BYTES, request_floor


def engine_floor(receipt, resource):
    """A floor read afresh at each guard sample from the stage controller's receipt.

    No readable receipt (not yet written, half written) keeps the full floor."""
    def floor():
        try:
            phase = json.loads(Path(receipt).read_text(encoding='utf-8')).get('phase')
        except (OSError, ValueError, AttributeError):
            phase = None
        return request_floor(phase, resource.get('engine_tripwire_bytes', ENGINE_TRIPWIRE_BYTES),
                             resource['emergency_floor_bytes'])
    return floor


MEMORY_BREAKDOWN = ('free_bytes', 'inactive_bytes', 'active_bytes', 'wired_bytes', 'compressor_physical_bytes',
                    'compressor_logical_bytes', 'swap_total_bytes', 'swap_free_bytes')


def policy(args, memory=None):
    from .system import system_memory
    memory = memory or system_memory()
    if (any(type(memory.get(k)) is not int or memory[k] < 0 for k in ('total_bytes', 'available_bytes'))
            or not 0 < memory['total_bytes'] or memory['available_bytes'] > memory['total_bytes']):
        raise ValueError('Invalid unified-memory observation')
    for name in ('vram_gib', 'gpu_reserve_gib', 'profile'):
        if getattr(args, name, None) is not None:
            raise ValueError('Mac uses a unified memory budget; --' + name.replace('_', '-') + ' is not supported')
    if getattr(args, 'attention', 'auto') not in ('auto', 'mps'):
        raise ValueError('Native Mac attention must be auto or mps')
    def amount(name, default):
        value = getattr(args, name, None)
        if value is None:
            return default
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(name + ' must be positive and finite')
        return int(value * GiB)
    # Memory macOS can free for this request without paging (macos_memory.room_to_take): counted as available while pressure
    # is normal, and the reserve drops to its 1 GiB minimum, as on the other platforms. The numbers without it go along
    # (`without_taking`): a stage that finds nothing left to take, or that runs out of memory, goes on with those.
    from .macos_memory import take_enabled
    taken = memory.get('take_bytes') if take_enabled() else 0
    taken = taken if type(taken) is int and taken > 0 else 0
    reserve = max(GiB, amount('ram_reserve_gib', GiB if taken else 2 * GiB))
    capacity = min(memory['total_bytes'], amount('ram_gib', memory['total_bytes']))
    available = min(memory['total_bytes'], memory['available_bytes'] + taken)
    working = min(capacity, available) - reserve
    if working < 2 * GiB:
        # Whole numbers lie by up to a GiB on an 8 GiB Mac: available rounds down, required rounds up.
        down = lambda value: math.floor(value / GiB * 10) / 10
        error = MemoryError('Native generation needs at least 2 GiB working unified memory after the system reserve; '
            '%.1f GiB of %.1f GiB is available and %.1f GiB is required' % (
                down(min(capacity, available)), capacity / GiB,
                -down(-(reserve + 2 * GiB))))
        # What the system reported at this moment, so the report shows whether the Mac is small or busy.
        error.memory_record = dict(total_bytes=memory['total_bytes'], available_bytes=memory['available_bytes'], reserve_bytes=reserve)
        if taken:
            error.memory_record['taken_bytes'] = taken
        # How the Mac splits its memory (free, cached, in use, compressed, swap) separates a small Mac from a busy one.
        for key in MEMORY_BREAKDOWN:
            if type(memory.get(key)) is int and memory[key] >= 0:
                error.memory_record[key] = memory[key]
        if getattr(args, 'ram_gib', None) is not None:
            error.memory_record['launcher_limit_bytes'] = amount('ram_gib', None)
        raise error
    # The original 4 GiB cap was a small-workload trial, not a device capacity.
    # Use the live unified allowance. The native backend additionally clamps it
    # to Metal's recommendation and rechecks availability when the worker starts.
    allocator = min(working, amount('allocator_limit_gib', working))
    allocator_capacity = min(capacity - reserve, amount('allocator_limit_gib', capacity - reserve))
    plain = {}
    if taken:
        plain_reserve = max(GiB, amount('ram_reserve_gib', 2 * GiB))
        plain_working = min(capacity, memory['available_bytes']) - plain_reserve
        if plain_working >= 2 * GiB:
            limit = min(plain_working, amount('allocator_limit_gib', plain_working))
            plain = dict(reserve_bytes=plain_reserve, allocator_bytes=limit, encoder_bytes=limit,
                         allocator_capacity_bytes=min(capacity - plain_reserve, amount('allocator_limit_gib', capacity - plain_reserve)),
                         ram_budget_bytes=capacity if getattr(args, 'ram_gib', None) is not None else plain_working)
    return dict(device_backend='mps', memory_model='unified', observed=memory,
        reserve_bytes=reserve, reserve_is_set=getattr(args, 'ram_reserve_gib', None) is not None,
        allocator_bytes=allocator, allocator_capacity_bytes=allocator_capacity,
        **({'ram_taken_bytes': taken} if taken else {}), **({'without_taking': plain} if plain else {}),
        # Text/vision encoding gets the same live allowance: a fixed 3 GiB trial
        # cap failed once reference images added vision tokens on large Macs.
        encoder_bytes=allocator,
        ram_budget_bytes=capacity if getattr(args, 'ram_gib', None) is not None else working,
        ram_budget_is_estimate=getattr(args, 'ram_gib', None) is None,
        emergency_floor_bytes=GiB, engine_tripwire_bytes=ENGINE_TRIPWIRE_BYTES, query_chunk=128, ff_chunk=256, projection_chunk=256,
        weight_decoder='metal', encoder_weight_decoder='metal', cpu_operator_fallback=False,
        sampling_lifetime='auto',
        scope='Live unified-memory bounds and eligible cross-pass weight retention; not proof of workload capacity.')


def encoder_checkpoint(args):
    filename = getattr(args, 'encoder', 'qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors')
    if Path(filename).name != filename:
        raise ValueError('Encoder must be an installed checkpoint filename')
    folders = [data_root() / 'models/encoder', data_root() / 'models/encoder/text_encoders']
    paths = getattr(args, 'model_paths', None)
    if paths:
        import yaml
        config = yaml.safe_load(Path(paths).read_text(encoding='utf-8'))
        for row in config.values():
            if not isinstance(row, dict):
                continue
            base = Path(row.get('base_path', Path(paths).parent)).expanduser()
            if not base.is_absolute():
                base = Path(paths).parent / base
            for folder in str(row.get('text_encoders', '')).splitlines():
                if folder.strip():
                    folders.append(base / folder.strip())
    matches = {(folder / filename).resolve() for folder in folders if (folder / filename).is_file()}
    if len(matches) != 1:
        raise ValueError('Expected one installed native H3 encoder checkpoint. In the FreeVideo launcher, open Settings and click Repair.')
    return matches.pop()


def conditioning_cache(checkpoint):
    from .input_cache import InputCache, digest
    from .storage import fingerprint
    # Include the actual encoder implementation (text_encoder/ is part of the engine tree), not only a nominal version.
    root = Path(__file__).parent
    sources = {'engine/' + path.relative_to(root).as_posix(): digest(path) for path in sorted(root.rglob('*.py'))}
    identity = dict(backend='mps', macos=platform.mac_ver()[0], checkpoint=fingerprint(checkpoint),
        torch=importlib.metadata.version('torch'), sources=sources, precision='native-h3-fp32-v1')
    return InputCache(identity)


def _memory_stop(error, metrics, resource):
    """What is known of a sampling pass that memory stopped, from the stages' own record or from the guard around them."""
    try:
        observed = json.loads(Path(metrics).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(observed, dict):
        return None
    if isinstance(observed.get('memory_stop'), dict):
        return observed['memory_stop']
    phase, guard = observed.get('phase'), (getattr(error, 'telemetry', None) or {}).get('ram_guard') or {}
    if phase not in ('first-pass', 'refinement') or not isinstance(error, MemoryError) or not guard.get('enforced_reasons'):
        return None
    numbers = {key: guard[name] for key, name in (('available_bytes', 'available_bytes'), ('floor_bytes', 'emergency_floor_bytes'))
               if type(guard.get(name)) is int}
    if len(numbers) == 2:
        numbers['missing_bytes'] = max(0, numbers['floor_bytes'] - numbers['available_bytes'])
    return dict(reason='request_floor', phase=phase, reserve_bytes=resource['reserve_bytes'], **numbers)


def _stopped_while_taking(error, name):
    """Whether a child that counted memory of other programs ended for want of memory: the guard stopped it, or a child that does
    not try again itself was refused memory or ended by the system. The engine has tried again without the taking by then."""
    if isinstance(error, MemoryError):
        return True
    from .adaptive import WorkerExit
    if name == 'engine' or not isinstance(error, WorkerExit):
        return False
    return error.returncode in (-9, 137) or 'MPS backend out of memory' in str(error) or 'MemoryError' in str(error)


def _smaller_after(stop, canvas, args, task, *, preview, scale, conditioning_rows):
    """Smaller requests for a pass that memory stopped, by the estimate that pass itself was run with and by what it could
    hold at that moment. A pass that needed more than its estimate counts that much more in the smaller ones too. Nothing is
    named where a number is missing."""
    from .macos_compute import LAYER_BYTES, generated_audio_tokens, lean_working_bytes
    from .policy import smaller_requests
    from .two_pass import plan
    allowed, missing = stop.get('allowed_bytes'), stop.get('missing_bytes')
    if type(allowed) is not int or type(missing) is not int or type(conditioning_rows) is not int:
        return []

    def need(width, height, frames):
        """Of the larger pass: the second where there are two."""
        sampling = plan(geometry(width, height, frames=frames), args.two_pass, task, base_steps=args.base_steps or 8,
                        refine_steps=args.refine_steps, staged=preview, scale=scale, made_for=getattr(args, 'made_for_steps', None))
        shape = geometry(**{key: sampling['second' if sampling['enabled'] and not preview else 'first'][key]
                            for key in ('width', 'height', 'frames')})
        rows = shape['video_tokens'] + conditioning_rows + generated_audio_tokens(frames)
        return lean_working_bytes(rows, frames=shape['latent_frames']) + LAYER_BYTES

    asked = need(canvas['width'], canvas['height'], canvas['frames'])
    beyond = max(0, allowed + missing - asked)

    def fits(width, height, frames):
        try:
            wanted = need(width, height, frames)
        except ValueError:
            return False
        return wanted < asked and wanted + beyond <= allowed

    return smaller_requests(canvas['width'], canvas['height'], canvas['frames'], fits)


def _stopped_for_memory(stop, rows):
    """The words of a pass that memory stopped; None where the first error says it already. The page's card reads the first
    line's beginning and the sizes after it (failure/advice.ts)."""
    if stop['reason'] == 'ended_by_system':
        return None
    missing = stop.get('missing_bytes')
    text = 'MPS generation reached the unified-memory limit in the %s%s.' % (
        'first pass' if stop.get('phase') == 'first-pass' else 'second pass',
        '' if not missing else ': about %.1f GiB more was needed' % max(.1, math.ceil(missing / GiB * 10) / 10))
    if rows:
        from .policy import describe_alternatives
        text += '\n' + describe_alternatives(rows)
    return text


def _tell_tight(admission, sampling):
    """Say before anything loads that the largest pass is estimated not to fit what is free now. It starts all the same:
    memory frees while it runs, there is a leaner way to run it, and only an allocation that fails ends it."""
    if admission['state'] == 'tight':
        print(json.dumps(dict(event='unified_memory_tight', phase=admission['phase'],
                              needed_bytes=admission['needed_bytes'],
                              allowance_bytes=admission['allowance_bytes'],
                              first_pass_steps=sampling['base_steps'])), flush=True)


def run(args):
    from .macos_bootstrap import require_native, environment, inventory
    from .sleep_guard import awake
    from .generate import child
    from .support_report import write as write_debug, code_identity
    from .two_pass import plan, first_pass_steps
    require_native()
    from . import fast_tier
    # The fastest mode: one pass of its two steps; refused with a preview, a continuation and the like (as on CUDA).
    fast_spec = fast_tier.request(args)
    from .preview import validate_flags, source as preview_source
    preview = getattr(args, 'preview', False) is True
    validate_flags(preview, getattr(args, 'refine_from', None), args.two_pass, getattr(args, 'base_steps', None),
                   getattr(args, 'made_for_steps', None))
    refine_source = preview_source(args.refine_from, native=True) if getattr(args, 'refine_from', None) else None
    # Whether the preview still has its first pass; if not, it is sampled again here, as the preview's own request was.
    first_pass_kept = refine_source is not None and refine_source['input'] is not None
    output = Path(args.out).expanduser().resolve()
    artifacts = output.with_suffix('.artifacts')
    if any(p.exists() for p in (output, artifacts, output.with_suffix('.request.json'))):
        raise FileExistsError('Choose a new output path; previous artifacts are retained')
    artifacts.mkdir(parents=True)
    started = time.monotonic()
    # At once: whatever stops this run from here on, the next one finds in it what the stopped one had finished.
    from . import macos_resume
    stopped = getattr(args, 'stopped_run', None)
    whole = not preview and refine_source is None       # those have a first pass of their own
    taken = stopped is not None and whole and macos_resume.take(stopped, output)
    report = dict(success=False, device_backend='mps', phase='preflight', seed=args.seed)
    if stopped is not None and whole and not taken:
        report['resumed_run'] = dict(reuse_sampling=False, reuse_first_pass=False, mismatch=True, differs='files')
        print(json.dumps(dict(event='stopped_run_mismatch', differs='files')), flush=True)
    def interrupted(signum, frame):
        raise KeyboardInterrupt('Request interrupted by signal ' + str(signum))
    previous = processes.termination_handler(interrupted)
    try:
        resource = policy(args)
        hardware = inventory()['hardware']
        resource['hardware'] = hardware
        report.update(runtime_hardware=hardware, runtime_code=code_identity(), runtime_software=runtime_software())
        print(json.dumps(dict(event='compute_device', backend='MPS', name=hardware['gpu_name'],
                              memory_model='unified', ram_total_bytes=hardware['ram_total'])), flush=True)
        from .continuation import part_frames, summary as continuation_summary
        from . import macos_continuation
        from .generate import hide_tail_geometry
        if getattr(args, 'continue_from', None) is not None and args.frames is not None:
            part_frames(args.frames)
        from .media_request import read as read_media, task_for, cache_key, TASKS, validate_middle
        from .original_audio import cli_media, prepare_request
        media = cli_media(args, read_media(args.media))
        original_audio, original_canvas = prepare_request(media, args.width, args.height,
            continuation=getattr(args, 'continue_from', None) is not None)
        if fast_spec is not None and original_audio is not None:
            raise ValueError('The fastest mode cannot be used with the original sound of a video')
        canvas = original_canvas or geometry(args.width, args.height, frames=args.frames, seconds=args.seconds,
                                             shortest=getattr(args, 'continue_from', None) is not None)
        validate_middle(media, canvas['frames'])
        canvas, hide_tail = hide_tail_geometry(canvas,
            Path(args.prompt_file).read_text(encoding='utf-8') if getattr(args, 'hide_tail', False) and args.prompt_file else None,
            getattr(args, 'hide_tail', False) and original_audio is None, preview=bool(preview or refine_source))
        if original_audio is not None and getattr(args, 'hide_tail', False):
            # The clip's samples set where the part ends; nothing is generated past them to hide.
            hide_tail = dict(requested=True, used=False, reason='original_audio')
        hide_tail_frames = hide_tail['frames'] if hide_tail and hide_tail['used'] else 0
        from .two_pass import sampling_canvas
        canvas, output_size = sampling_canvas(canvas, staged=bool(preview or refine_source), media=media,
                                              conditioned=bool(args.conditioning))
        continuation, media, continuation_details = macos_continuation.prepare(args, canvas, media, artifacts,
                                                                               original_audio)
        report.update(continuation_details)
        if hide_tail is not None:
            report['hide_tail'] = hide_tail
        if original_audio is not None:
            report['original_audio'] = original_audio
        if continuation is not None:
            report['continuation'] = continuation_summary(continuation, hide_tail_frames=hide_tail_frames)
            report['audio_context'] = continuation['audio_context']
        if hide_tail_frames:
            report['output_frames'] = (report['continuation']['new_frames'] if continuation is not None
                                       else canvas['frames'] - hide_tail_frames)
        structural = any(media.get(k) for k in ('first', 'last', 'references', 'conditioning_info'))
        task = args.task or task_for(media)
        if (args.task and structural and args.task != task_for(media)
                and not (media.get('references') and args.task in ('ref2va_audio', 'ref2va_av'))):
            raise ValueError('Native request task differs from its media inputs')
        if task not in TASKS:
            raise ValueError('Unsupported native conditioning task')
        raw_media = any(media.get(k) for k in ('first', 'last', 'references'))
        if media.get('conditioning_info') and (not args.conditioning or raw_media):
            raise ValueError('Use preencoded conditioning information with its file and no additional media')
        if args.conditioning and raw_media:
            raise ValueError('Preencoded conditioning already includes media; use its conditioning_info')
        if args.prompt_file and task != 't2va' and not raw_media:
            raise ValueError('Native media encoding requires its input files')
        from .generate import upscale_factor
        sampling = plan(canvas, args.two_pass, task, base_steps=args.base_steps or 8, refine_steps=args.refine_steps,
                        staged=bool(preview or refine_source), scale=upscale_factor(args),
                        made_for=getattr(args, 'made_for_steps', None))
        if (continuation is not None and not sampling['enabled']
                and sampling['base_steps'] != first_pass_steps(sampling.get('made_for'))):
            raise ValueError(sampling['reason'] + ' A continuation needs two-pass generation.')
        from .paths import base_path, checkpoint_path
        base = str(Path(args.base or base_path()).resolve())
        adapters = [row for row in media.get('loras', []) if row['strength'] != 0]
        prepared_cache = Path(args.cache).resolve()
        from .model_manifest import ensure as ensure_manifest, read as read_manifest
        ensure_manifest(prepared_cache)
        if fast_spec is not None:
            if read_manifest(prepared_cache).get('precision') != 'int8':
                raise ValueError('The fastest mode needs the int8 model')
            # First, so its branch order does not depend on which user LoRAs are on.
            adapters = [fast_tier.adapter_row(fast_spec), *adapters]
            report['fast_tier'] = dict(mode=fast_spec['mode'], adapter_sha256=fast_spec['adapter_sha256'])
        if output_size:
            report['output_size'] = output_size
        report.update(geometry=canvas, sampling_plan=sampling, profile=dict(policy=resource,
            engine=dict(device_backend='mps', task=task, attention='mps', steps=sampling['base_steps'])),
            encoder_mode='native H3 encoder library child' if args.prompt_file else 'preencoded shared conditioning')
        # Known before the text encoder and a 20-minute first pass: whether the
        # largest sampling pass can fit, and whether other applications leave it room.
        from .macos_compute import generated_audio_tokens, request_admission
        from .backends.mps import recommended_working_set_bytes
        working_set = recommended_working_set_bytes()
        conditioning_info = media.get('conditioning_info', {})
        reference_tokens = (conditioning_info.get('reference_video_tokens', 0)
                            + conditioning_info.get('reference_audio_tokens', 0))
        admission = report['memory_admission'] = request_admission(resource, sampling, preview=preview,
                                                                  working_set_bytes=working_set,
                                                                  reference_tokens=reference_tokens, continuation=continuation,
                                                                  fast_mode=fast_spec and fast_spec['mode'])
        # With the sampling already done only the decode is left: how large a pass is says nothing any more.
        sampled = taken and macos_resume.SAMPLED in macos_resume.passes(artifacts)
        if not sampled:
            _tell_tight(admission, sampling)
        if preview:
            report['preview'] = dict(geometry=dict(sampling['first'], fps=canvas['fps']))
        if refine_source:
            report['upscaled_preview'] = dict(output=refine_source['output'], **({} if first_pass_kept else dict(
                first_pass_reused=False, reason='The preview no longer had its first pass; it was sampled again.')))
        env = environment(data_root(), dict(os.environ, PYTHONUNBUFFERED='1', OMP_NUM_THREADS='2', MKL_NUM_THREADS='2'))
        with runtime_lock() as descriptor, awake() as idle_sleep_prevented:
            report['idle_sleep_prevented'] = idle_sleep_prevented
            from .keep_awake import record
            report['keep_awake'] = record()
            env[LOCK_ENV] = str(descriptor)
            def execute(value, name, module='freevideo_engine.macos_generate'):
                from .macos_memory import without_taking
                try:
                    return execute_once(value, name, module)
                except Exception as error:
                    plain = without_taking(resource)
                    if plain is resource or not _stopped_while_taking(error, name):
                        raise
                    # As if nothing had been taken, once: a video that is made without it is not lost to it.
                    report['memory_take_off'] = dict(phase=name, error_type=type(error).__name__)
                    resource.pop('ram_taken_bytes', None)
                    resource.pop('without_taking', None)
                    resource.update(plain)
                    save(output.with_suffix('.request.json'), report)
                    print(json.dumps(dict(event='resource_retry', retry=dict(failed_phase=name, kind='unified_memory', attempt=2,
                                                                          max_attempts=2, reuse_first_pass=False))), flush=True)
                    if name == 'engine' and macos_resume.passes(artifacts):
                        value = dict(value, stopped_run=True)       # what is finished is not made again
                    return execute_once(dict(value, **(dict(resources=resource) if 'resources' in value else {})), name, module)
            def execute_once(value, name, module):
                request = artifacts / (name + '-request.json')
                save(request, value)
                return child([sys.executable, '-m', module, '--request', str(request)],
                    env, descriptor, output.with_suffix('.' + name + '.log'),
                    ram_budget_bytes=resource['ram_budget_bytes'],
                    minimum_available_bytes=(engine_floor(output.with_suffix('.engine.json'), resource)
                                             if name == 'engine' else resource['emergency_floor_bytes']),
                    ram_budget_is_estimate=resource['ram_budget_is_estimate'],
                    metrics=output.with_suffix('.engine.json') if name == 'engine' else None)
            if not adapters:
                from .online_lora_folders import tidy
                for row in tidy(prepared_cache):
                    print(json.dumps(row), flush=True)
            else:
                report['phase'] = 'lora'
                save(output.with_suffix('.request.json'), report)
                result_path = artifacts / 'lora-result.json'
                print(json.dumps(dict(event='lora_prepare_start')), flush=True)
                from .online_lora_folders import renew
                renew(Path(prepared_cache).resolve().parent)
                report['lora_resources'] = execute(dict(cache=str(prepared_cache), adapters=adapters,
                    result=str(result_path), mode='online'), 'lora',
                    module='freevideo_engine.fast_tier' if fast_spec is not None else 'freevideo_engine.lora_cache')
                prepared = json.loads(result_path.read_text(encoding='utf-8'))
                prepared_cache = Path(prepared['cache']).resolve()
                report['lora'] = prepared['report']
            continuation = macos_continuation.freeze(continuation, canvas, sampling, prepared_cache, base, artifacts)
            if continuation is not None:
                report['continuation'] = continuation_summary(continuation, hide_tail_frames=hide_tail_frames)
                if 'tail' in continuation:
                    sampled = False         # its second pass is made again (macos_resume.go_on)
                    report['continuation']['context'] = 'encoded'
                    refreshed = request_admission(resource, sampling, working_set_bytes=working_set,
                        reference_tokens=reference_tokens, continuation=continuation,
                        fast_mode=fast_spec and fast_spec['mode'])
                    if refreshed['needed_bytes'] > admission['needed_bytes']:
                        admission = report['memory_admission'] = refreshed
                        _tell_tight(admission, sampling)
                media = macos_continuation.voice(continuation, media, continuation_details, artifacts)
                task = (task_for(media) if continuation_details.get('voice_reference', {}).get('used')
                        else args.task or task_for(media))
                report['profile']['engine']['task'] = task
            from .given_pictures import record as record_given
            report['given_media'] = record_given(media)
            conditioning = Path(args.conditioning).resolve() if args.conditioning else artifacts / 'conditioning.pt'
            if preview and args.conditioning:
                # Keep the preview self-contained for its later upscale.
                shutil.copyfile(conditioning, artifacts / 'conditioning.pt')
                conditioning = artifacts / 'conditioning.pt'
            if first_pass_kept:
                # The preview's own conditioning: the exact file its first pass used.
                conditioning = Path(refine_source['conditioning'])
                prior = refine_source['report']
                if prior.get('encoding'):
                    report['encoding'] = dict(prior['encoding'], reused_from_preview=True)
                conditioning_info = prior.get('encoding', {}).get('conditioning_info', {})
                task = prior.get('profile', {}).get('engine', {}).get('task', task)
                report['profile']['engine']['task'] = task
                print(json.dumps(dict(event='conditioning_reused', source='preview')), flush=True)
            conditioning_key = None
            if args.prompt_file and not first_pass_kept:
                report['phase'] = 'encoding'
                save(output.with_suffix('.request.json'), report)
                prompt = Path(args.prompt_file).read_text(encoding='utf-8')
                if not prompt.strip() and not getattr(args, 'allow_empty_prompt', False):
                    raise ValueError('A nonempty prompt is required')
                prompt_file = Path(args.prompt_file).resolve()
                encoder_prompt, told = for_model(prompt, words_only=task == 't2va' and getattr(args, 'continue_from', None) is None)
                if told:
                    report['prompt_rules'] = told
                if report.get('first_frame_reference', {}).get('used'):
                    from .continuation import first_frame_prompt
                    encoder_prompt = first_frame_prompt(encoder_prompt)
                if encoder_prompt != prompt:
                    prompt = encoder_prompt
                    prompt_file = artifacts / 'encoder-prompt.txt'
                    prompt_file.write_text(prompt, encoding='utf-8')
                checkpoint = encoder_checkpoint(args)
                library = Path(args.comfy_root or data_root() / 'vendor/h3-text-encoder').resolve()
                cache = None if args.no_tuning else conditioning_cache(checkpoint)
                from .keyframes import first_pass_size
                first_pass = first_pass_size(sampling)
                key = cache_key(prompt, media, canvas, first_pass)
                conditioning_key = macos_resume.key_of(cache, key)
                metrics = macos_resume.encoded(output, conditioning_key) if taken else None
                if metrics is None:
                    metrics = cache.get(key, conditioning) if cache else None
                if metrics is None:
                    report['encoding_resources'] = execute(dict(phase='encoding', root=str(data_root()),
                        prompt_file=str(prompt_file), output=str(conditioning),
                        report=str(output.with_suffix('.encoding.json')), checkpoint=str(checkpoint),
                        library=str(library), resources=resource, media=media, canvas=canvas, base=base, first_pass=first_pass,
                        **({'allow_empty_prompt': True} if getattr(args, 'allow_empty_prompt', False) else {})), 'encoding')
                    metrics = json.loads(output.with_suffix('.encoding.json').read_text())
                    if cache:
                        try:
                            cache.put(key, conditioning, metrics)
                        except (OSError, ValueError) as error:
                            report['input_cache_note'] = type(error).__name__ + ': input cache unavailable'
                else:
                    save(output.with_suffix('.encoding.json'), metrics)
                    print(json.dumps(dict(event='conditioning_cache_hit')), flush=True)
                report['input_cache'] = dict(conditioning_hit=bool(metrics.get('cache_hit')))
                report['encoding'] = metrics
                conditioning_info = metrics.get('conditioning_info', {})
                encoded_task = conditioning_info.get('task')
                if task.startswith('ref2va'):
                    if (encoded_task not in ('ref2va', 'ref2va_audio', 'ref2va_av') or
                            args.task in ('ref2va_audio', 'ref2va_av') and args.task != encoded_task):
                        raise ValueError('Native encoder did not return the requested reference task')
                    task = encoded_task
                    report['profile']['engine']['task'] = task
                elif task != 't2va' and encoded_task != task:
                    raise ValueError('Native encoder did not return the requested keyframe task')
            if not conditioning.is_file():
                raise FileNotFoundError('Conditioning is missing: ' + str(conditioning))
            reference_tokens = (conditioning_info.get('reference_video_tokens', 0)
                                + conditioning_info.get('reference_audio_tokens', 0))
            text_tokens = conditioning_info.get('text_tokens')
            if text_tokens is None:
                shape = report.get('encoding', {}).get('shape')
                text_tokens = shape[0] if shape else None
            if first_pass_kept and not conditioning_info:
                prior_admission = prior.get('memory_admission', {})
                reference_tokens = prior_admission.get('reference_tokens', reference_tokens)
                if text_tokens is None:
                    text_tokens = prior_admission.get('text_tokens')
            conditioning_tokens = 1024 if text_tokens is None else text_tokens + generated_audio_tokens(admission['frames'])
            if conditioning_tokens + reference_tokens > 1024 + admission['reference_tokens']:
                report['memory_admission_before_encoding'] = admission
                admission = report['memory_admission'] = request_admission(resource, sampling, preview=preview,
                    working_set_bytes=working_set, reference_tokens=reference_tokens, text_tokens=text_tokens,
                    continuation=continuation, fast_mode=fast_spec and fast_spec['mode'])
                if not sampled:
                    _tell_tight(admission, sampling)
            report['phase'] = 'engine'
            save(output.with_suffix('.request.json'), report)
            print(json.dumps(dict(event='sampling_plan', **sampling, **({'preview': True} if preview else {}))), flush=True)
            engine = dict(phase='engine', output=str(output), artifacts=str(artifacts),
                conditioning=str(conditioning), cache=str(prepared_cache),
                base=base, task=task,
                checkpoint=str(Path(args.checkpoint or checkpoint_path()).resolve()),
                seed=args.seed, canvas=canvas, sampling=sampling, resources=resource)
            if continuation is not None:
                engine['continuation'] = continuation
            if original_audio is not None:
                engine['original_audio'] = original_audio
            if text_tokens is not None:
                # Each sampling stage counts its packed rows as this admission did (macos_stages.stage_rows).
                engine['text_tokens'] = text_tokens
            if hide_tail_frames:
                engine['hide_tail_frames'] = hide_tail_frames
            if fast_spec is not None:
                engine['fast_tier'] = fast_spec['mode']
            if getattr(args, 'step_cache', None) == 'easycache-av':
                engine['step_cache'] = report['step_cache'] = args.step_cache
            if output_size:
                engine['output_size'] = [output_size['width'], output_size['height']]
            if preview:
                engine['preview'] = True
            if conditioning_key is not None:
                engine['conditioning_key'] = conditioning_key
            if taken:
                engine['stopped_run'] = True
            if first_pass_kept:
                engine['refine_from'] = {key: refine_source[key] for key in ('input', 'metrics', 'request', 'output')}
            try:
                report['resources'] = execute(engine, 'engine')
            except Exception as error:
                stop = _memory_stop(error, output.with_suffix('.engine.json'), resource)
                if stop is None:
                    raise
                # A clip, a continuation and a finished preview fix the size and the length of the video.
                rows = [] if original_audio is not None or continuation is not None or refine_source is not None else (
                    _smaller_after(stop, canvas, args, task, preview=bool(preview), scale=upscale_factor(args),
                                   conditioning_rows=None if text_tokens is None else text_tokens + reference_tokens))
                report['memory_stop'] = dict(stop, **(dict(alternatives=rows) if rows else {}))
                said = _stopped_for_memory(stop, rows)
                if said is None:
                    raise
                stopped = MemoryError(said)
                stopped.telemetry = getattr(error, 'telemetry', {})
                raise stopped from error
            metrics = json.loads(output.with_suffix('.engine.json').read_text())
            if (metrics.get('success') is not True or metrics.get('sampling_plan') != sampling
                    or len(metrics.get('step_seconds', [])) != (sampling['base_steps'] if preview else sampling['total_steps'])
                    or not output.is_file() or output.stat().st_size == 0):
                raise RuntimeError('Native worker did not complete the requested video')
            if metrics.get('resumed_run'):
                report['resumed_run'] = metrics['resumed_run']
            if refine_source:
                report['upscaled_preview'].update(metrics.get('upscaled_preview') or {})
            if continuation is not None:
                report['continuation']['audio_lead_in_samples'] = metrics.get('continuation', {}).get('audio_lead_in_samples', 0)
            report.update(success=True, phase='complete', video=metrics)
            return output
    except BaseException as error:
        report.update(error_type=type(error).__name__, error_message=str(error), exception=traceback.format_exc(),
                      cancelled=isinstance(error, KeyboardInterrupt))
        if getattr(error, 'memory_record', None):
            report['preflight_memory'] = error.memory_record
        if getattr(error, 'details', None):
            report['resource_error'] = error.details
        if 'runtime_hardware' not in report:
            identify_refused(report, inventory, code_identity)
        raise
    finally:
        processes.restore_handlers(previous)
        report['request_seconds'] = time.monotonic() - started
        save(output.with_suffix('.request.json'), report)
        from .speed_record import record
        record(output, report)
        write_debug(output)


def identify_refused(report, inventory, code_identity):
    """Name the chip, system and code of a request that stopped before its own record of them.

    Each lookup stands alone, so a failing one never hides the error being reported."""
    for key, lookup in (('runtime_hardware', lambda: inventory()['hardware']), ('runtime_code', code_identity),
                        ('runtime_software', runtime_software)):
        try:
            report[key] = lookup()
        except Exception:
            pass


def runtime_software():
    """The system and library versions a Metal failure depends on."""
    versions = dict(macos=platform.mac_ver()[0])
    for name in ('mlx', 'torch'):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
    return versions


def worker(value):
    from .macos_bootstrap import require_native
    require_native()
    if value['phase'] == 'engine':
        from .macos_stages import run
        return run(value)
    if value['phase'] != 'encoding':
        raise ValueError('Unknown native request worker phase')
    import torch
    from .macos_memory import settled
    torch.set_num_threads(2)
    resource, output = settled(value['resources']), Path(value['output'])
    path = Path(value['report'])
    result = dict(success=False, device_backend='mps', phase=value['phase'])
    started = time.monotonic()
    try:
        from .macos_encoder import encode
        result.update(encode(Path(value['prompt_file']).read_text(encoding='utf-8'), output,
            root=value['root'], library=value['library'], checkpoint=value['checkpoint'],
            budget_bytes=resource['encoder_bytes'], reserve_bytes=resource['reserve_bytes'],
            media_budget_bytes=resource.get('allocator_capacity_bytes', resource['encoder_bytes']),
            weight_decoder=resource.get('encoder_weight_decoder', 'cpu'),
            allow_empty_prompt=value.get('allow_empty_prompt') is True,
            media=value.get('media'), canvas=value.get('canvas'), base=value.get('base'),
            first_pass=value.get('first_pass')))
        result['work_seconds'] = time.monotonic() - started
    except BaseException as error:
        result.update(error_type=type(error).__name__, error_message=str(error), exception=traceback.format_exc())
        raise
    finally:
        result['worker_seconds'] = time.monotonic() - started
        save(path, result)


def dispatch(args):
    from .cli import write_json
    from .macos_bootstrap import require_native
    require_native()
    if args.command == 'generate':
        return run(args)
    if args.command == 'doctor':
        from .macos_doctor import doctor
        result = doctor(probe=args.probe, video_models=not args.without_video_models)
        write_json(result, args.out)
        from .macos_doctor import missing_required_paths
        if (args.probe and not result['ready']) or (args.require_paths and
                missing_required_paths(result, video_models=not args.without_video_models)):
            raise SystemExit(1)
    elif args.command == 'plan':
        write_json(policy(args), args.out)
    elif args.command == 'encode':
        from .macos_encoder import encode
        resource = policy(args)
        with runtime_lock():
            result = encode(for_model(args.prompt_file.read_text(encoding='utf-8'))[0], args.out,
                root=data_root(), library=args.comfy_root, checkpoint=encoder_checkpoint(args),
                budget_bytes=resource['encoder_bytes'], reserve_bytes=resource['reserve_bytes'],
                weight_decoder=resource['encoder_weight_decoder'])
        write_json(result, args.out.with_suffix('.encoding.json'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request', type=Path, required=True)
    worker(json.loads(parser.parse_args().request.read_text(encoding='utf-8')))
