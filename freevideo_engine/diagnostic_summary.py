"""Compact local report formatting; no network access or background work."""
import hashlib
import json
import math
from pathlib import Path
import re

from . import __version__


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


def _measurements(value, names):
    value = value if isinstance(value, dict) else {}
    return {k:v for k in names if (v := _number(value.get(k))) is not None}


def _label(value):
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9 _().+-]{1,96}', value) else None


def _first_pass_of_another_request(report, engine):
    """'preview' or 'stopped_run' when an earlier request sampled the first pass and the time was that request's, else None.
    One kept from a failed attempt of this same request is part of this request's time."""
    if engine.get('first_pass_reused') is not True:
        return None
    if engine.get('first_pass_source') == 'stopped_run':
        return 'stopped_run'
    request = report.get('request')
    request = request if isinstance(request, dict) else {}
    preview = request.get('upscaled_preview')
    # Said by the request too: a second try after a failure names the first try as its source, not the preview.
    if engine.get('first_pass_source') == 'preview' or isinstance(preview, dict) and preview.get('first_pass_reused') is True:
        return 'preview'
    attempts, source = request.get('resource_attempts'), engine.get('first_pass_source_attempt')
    own = [row.get('id') for row in attempts if isinstance(row, dict)] if isinstance(attempts, list) else []
    return 'stopped_run' if source and own and source not in own else None


def summary_report(report):
    """Fresh structure, not a redacted copy of arbitrary diagnostic text."""
    from . import diagnostic_resources as diagnostic
    from .compilation_diagnostics import sanitize as compiler_summary
    from .speedups import public as speedups
    summary = report.get('summary') or {}
    engine = report.get('engine') or {}
    hardware = summary.get('hardware') or {}
    config = summary.get('effective_engine_config') or {}
    result = dict(kind='generation', status=summary.get('status') if summary.get('status') in
                  ('complete', 'reused', 'retrying', 'running') else 'incomplete',
                  version=__version__, hardware={}, config={}, geometry={}, memory={}, stages=[], steps=[], errors=[])
    result['precompile'] = diagnostic.precompile(summary.get('precompile'))
    model = summary.get('video_model')
    if isinstance(model, dict) and _label(model.get('id')):
        # Another model than the built-in one drew it: which, and where it stopped. All it said is in the report itself.
        result['video_model'] = {key: model[key] for key in ('id', 'version', 'failed_stage', 'failure') if _label(model.get(key))}
        result['video_model'].update(_measurements(model, ('steps',)))
        if model.get('went_back') is True:          # the program an update brought did not start
            result['video_model']['went_back'] = True
    page = report.get('app_page')
    if isinstance(page, dict) and page.get('state') == 'fallback':
        # /app/ had no page to show and said so: one line, so a reader does not miss it.
        from .app_serve import public
        page = public(page)
        result['app_page'] = 'fallback (%s%s)' % (page['reason'], ' ' + page['file'] if page['file'] else '')
    for k in ('gpu_name', 'system', 'architecture', 'driver_version', 'torch_version', 'cuda_version'):
        if _label(hardware.get(k)):
            result['hardware'][k] = hardware[k]
    capability = hardware.get('capability')
    if isinstance(capability, (tuple,list)) and len(capability)==2 and all(type(x) is int and x>=0 for x in capability):
        result['hardware']['capability'] = list(capability)
    result['hardware'].update(_measurements(hardware, ('vram_total','vram_free','ram_total','ram_available')))
    result['offload'] = diagnostic.weight_placement(summary.get('weight_placement'))
    result['sampling_passes'] = diagnostic.sampling_passes(summary.get('sampling_passes') or engine.get('sampling_passes'))
    earlier = _first_pass_of_another_request(report, engine) if len(result['sampling_passes']) > 1 else None
    if earlier:
        result['sampling_passes'][0]['from_earlier_request'] = earlier
    if engine.get('device_backend') == 'mps':
        conditions = diagnostic.mac_conditions_summary(result['sampling_passes'])
        decode = diagnostic.mapping(engine.get('decode'))
        if 'conditions' not in decode:
            decode = diagnostic.mapping(diagnostic.mapping(engine.get('stages')).get('decode'))
        if conditions or 'conditions' in decode:
            result['mac_conditions'] = dict(sampling_passes=conditions)
            if 'conditions' in decode:
                samples = [diagnostic.mac_condition(sample) for sample in diagnostic.sequence(decode['conditions'])[:2]]
                result['mac_conditions']['decode_conditions'] = samples
    result['latent_upscale'] = diagnostic.latent_upscale(summary.get('latent_upscale') or engine.get('latent_upscale'))
    decoder = summary.get('decoder_options') or {}
    result['decoder'] = _measurements(decoder, ('resident_blocks',))
    if 'mac_conditions' in result and 'decode_conditions' in result['mac_conditions']:
        result['decoder']['conditions'] = result['mac_conditions']['decode_conditions']
    for key in ('offload','prefetch','stream_weights','stream_output','pin_weights','preload','tile_group',
                'linear_compute_cache'):
        if type(decoder.get(key)) is bool:
            result['decoder'][key] = decoder[key]
    if engine.get('decode_phase') in diagnostic.DECODE_PHASES:
        result['decoder']['phase'] = engine['decode_phase']
    decoded = diagnostic.decoder_measurements(engine)
    if decoded:
        result['decoder']['measurements'] = decoded
    result['decoder_read_ahead'] = diagnostic.decoder_read_ahead(summary.get('decoder_read_ahead'))
    if summary.get('decode_ahead'):
        result['decode_ahead'] = diagnostic.decode_ahead(summary['decode_ahead'])
    kernels = diagnostic.kernel_receipt(summary.get('kernels') or engine)
    if kernels:
        result['kernels'] = kernels
    for key in ('conditioning_cache_hit','preencoded','conditioning_from_preview'):
        if type(summary.get(key)) is bool:
            result[key] = summary[key]
    result['geometry'] = _measurements(summary.get('geometry'), ('width','height','frames','fps','video_tokens','reference_video_tokens','reference_audio_tokens'))
    continuation = _measurements(summary.get('continuation') or engine.get('continuation'),
                                 ('overlap_frames', 'new_frames', 'frame_origin', 'audio_origin', 'segment', 'audio_lead_in_samples'))
    if type(continuation.get('audio_lead_in_samples')) is not int:
        continuation.pop('audio_lead_in_samples', None)
    if continuation:
        result['continuation'] = continuation
    shape = engine.get('conditioning_shape')
    if isinstance(shape, (list, tuple)) and len(shape) == 2 and all(type(x) is int and x > 0 for x in shape):
        result['geometry']['text_tokens'] = shape[0]
    for k in ('resident_blocks','pin_host_gb','head_chunk','window_batch','head_parallelism','ff_chunk','projection_chunk',
              'query_chunk','fp8_linears','resident_weight_bytes','pinned_model_bytes','pinned_host_allocated_bytes','steps',
              'adaln_optional_blocks','adaln_downloaded_files','adaln_downloaded_bytes'):
        if _number(config.get(k)) is not None:
            result['config'][k] = config[k]
    for k in ('prefetch','stream_weights','attention_cpu_outputs','grouped_attention_outputs','residual_offload','fp8_ff_recompute',
              'inference_kernels','window_varlen','varlen_smooth_k','reuse_block_outputs','preload_host','pin_host_weights','cache_refined_text'):
        if type(config.get(k)) is bool:
            result['config'][k] = config[k]
    for k, allowed in (('task', ('t2va','fl2va','ref2va')), ('linear_compute',('native-fp8','bf16-weight-only','int8')),
                       ('adaln_mode', ('portable-model-asset','optional-model-asset','local-precompute','original-projections'))):
        if config.get(k) in allowed:
            result['config'][k] = config[k]
    for k, allowed in (('fp8_gemm', ('torch','scaled-mm-epilogue','triton')),
                       ('fp8_scale_granularity', ('per_tensor','rowwise')), ('precision', ('fp8','int8','bf16','fp16'))):
        if config.get(k) in allowed:
            result['config'][k] = config[k]
    attention = config.get('attention', '')
    if isinstance(attention, str) and all(x in ('sage2','cudnn','torch-flash','fa2','fa4','dense') for x in attention.split('/')):
        result['config']['attention'] = attention
    if isinstance(report.get('runtime_code'), dict):
        result['build_id'] = hashlib.sha256(json.dumps(report['runtime_code'],sort_keys=True).encode()).hexdigest()
    result.update(_measurements(summary, ('request_seconds','seconds_per_completed_nfe')))
    if rows := speedups(summary.get('speedups')):
        result['speedups'] = rows
    for row in (summary.get('stages') or [])[:16]:
        if row.get('stage') in ('text_encoding','earlier_attempts','engine_start','model_load','sampling','latent_save','decode_save','other_or_unmeasured','installation'):
            result['stages'].append(dict(stage=row['stage'], **_measurements(row, ('seconds',))))
            for flag in ('reused_from_attempt', 'reused_from_preview'):
                if type(row.get(flag)) is bool:
                    result['stages'][-1][flag] = row[flag]
    begun = _measurements(summary.get('engine_start'), ('process_seconds', 'program_seconds', 'compiled_files', 'counted_files'))
    begun.update(_measurements(report.get('bridge'), ('engine_process_seconds',)))
    if begun:
        result['engine_start'] = begun
    from .wait_log import clean as waited_for
    if waited := waited_for((report.get('bridge') or {}).get('waited') if isinstance(report.get('bridge') or {}, dict) else None):
        result['waited'] = waited
    from .install_past import clean as installed_from
    if past := installed_from(summary.get('installation')):
        result['installation'] = past
    result['step_seconds'] = [x for x in (summary.get('step_seconds') or [])[:128] if _number(x) is not None]
    result['memory'] = _measurements(summary.get('observed_memory'), (
        'sampling_allocated_bytes','sampling_reserved_bytes','final_stage_allocated_bytes','final_stage_reserved_bytes',
        'whole_gpu_peak_bytes','working_ram_peak_bytes','rss_peak_bytes','pss_peak_bytes','private_commit_peak_bytes'))
    for phase in ('video_ram', 'encoding_ram'):
        result['memory'][phase] = _measurements((summary.get('observed_memory') or {}).get(phase), (
            'process_tree_peak_guard_bytes','process_tree_peak_rss_bytes','process_tree_peak_pss_bytes',
            'process_tree_peak_private_commit_bytes','system_min_available_bytes',
            'system_min_physical_available_bytes','system_min_commit_available_bytes'))
    result['budgets'] = _measurements(summary.get('budget_bytes'), ('gpu','ram'))
    chosen = diagnostic.choice(summary.get('choice'))
    if chosen:
        result['choice'] = chosen
    from .accel_record import clean as accel_said
    accel = accel_said(summary.get('accel'))
    if accel:
        seconds = diagnostic.mapping(diagnostic.mapping(summary.get('accel')).get('seconds'))
        shown = diagnostic.choice(seconds) or {}
        if _number(seconds.get('took')) is not None:
            shown['took'] = seconds['took']
        result['accel'] = dict(accel, **({'seconds': shown} if shown else {}))
    device = summary.get('device_memory') or engine.get('device_memory') or {}
    result['allocator'] = _measurements(device, ('budget_bytes','device_total_bytes','effective_allocator_limit_bytes'))
    if type(device.get('windows_allocator_limit_enforced')) is bool:
        result['allocator']['windows_allocator_limit_enforced'] = device['windows_allocator_limit_enforced']
    if device.get('dynamic_budget'):
        result['allocator']['dynamic_budget'] = diagnostic.dynamic_budget(device['dynamic_budget'])
    for row in ((summary.get('sampling_memory') or {}).get('steps') or [])[:128]:
        item = _measurements(row, ('step','seconds','elapsed_seconds','allocated_bytes','reserved_bytes','cumulative_peak_allocated_bytes',
                                     'cumulative_peak_reserved_bytes','inactive_split_bytes','allocation_retries','allocator_ooms'))
        item['host'] = diagnostic.numbers(row.get('host'), diagnostic.HOST_SAMPLE)
        item['process_delta'] = diagnostic.numbers(row.get('process_delta'), diagnostic.PROCESS_DELTA)
        item['compiler'] = compiler_summary(row.get('compiler'))
        for segment in ('local','nonlocal'):
            item[segment] = _measurements((row.get('windows') or {}).get(segment),
                diagnostic.WINDOWS_BUDGET)
        item['host_window'] = diagnostic.numbers(row.get('host_window'), diagnostic.HOST_WINDOW)
        device = diagnostic.numbers(row.get('device_activity'), diagnostic.STEP_ACTIVITY)
        if device:
            item['device'] = device
        result['steps'].append(item)
    sampling = summary.get('sampling_memory') or {}
    if sampling.get('windows_status') in ('observing','unavailable','not-applicable','reader-still-stopping'):
        result['windows_status'] = sampling['windows_status']
    result['incomplete_step_memory'] = dict(compiler=compiler_summary(sampling.get('incomplete_step_compiler')))
    for segment in ('local','nonlocal'):
        result['incomplete_step_memory'][segment] = _measurements((sampling.get('incomplete_step_windows') or {}).get(segment),
            diagnostic.WINDOWS_BUDGET)
    result['incomplete_step_memory']['host_window'] = diagnostic.numbers(
        sampling.get('incomplete_step_host_window'), diagnostic.HOST_WINDOW)
    failures = [engine.get('failure') or {}] + [r.get('failure') or {} for r in (summary.get('failed_attempts') or [])[:3]]
    for row in failures:
        kind = row.get('kind')
        if kind in ('gpu_oom','ram_pressure','cuda_error','timeout','cancelled','code_error','unknown_worker_exit','install_unreadable',
                    'kernel_failed','local_build_refused','not_finite'):
            error = dict(kind=kind, ram_guard=_measurements(row.get('ram_guard'),
                ('working_bytes','budget_bytes','available_bytes','emergency_floor_bytes')))
            if isinstance(row.get('worker_exit'), dict):
                from .exit_diagnostics import clean_reading
                error['worker_exit'] = clean_reading(row['worker_exit'])
            from .finite_steps import clean
            if clean(row.get('not_finite')):
                error['not_finite'] = clean(row['not_finite'])
            result['errors'].append(error)
    # Frame names from our own source help locate failures without retaining
    # arbitrary exception messages (which may contain a prompt or access key).
    known = {p.name for p in Path(__file__).parent.glob('*.py')}
    frames = []
    for text in (report.get('log_tails') or {}).values():
        if not isinstance(text, str):
            continue
        for filename, line, function in re.findall(r'freevideo_engine[\\/]([a-z_]+\.py)"?, line (\d+), in ([A-Za-z_0-9]+)', text[-8192:]):
            if filename in known:
                frames.append(dict(file=filename, line=int(line), function=function[:64]))
    result['stack_frames'] = frames[-24:]
    request = diagnostic.mapping(report.get('request'))
    result['resource_planning'] = diagnostic.planning(request.get('resource_planning'))
    result['attempts'] = diagnostic.attempts(request.get('resource_attempts'))
    result['exception'] = [diagnostic.trace(row) for row in diagnostic.sequence(request.get('exception'))[:4]]
    result['encoder_failure'] = diagnostic.failure(diagnostic.mapping(request.get('encoding_failure')).get('failure'))
    retry = diagnostic.mapping(request.get('encoding_retry'))
    # A first encoder worker that failed stays on record even when the second one finished the request.
    first = diagnostic.mapping(retry.get('first_attempt'))
    result['encoder_retry'] = dict(
        overrides={key: value for key, value in diagnostic.mapping(retry.get('overrides')).items()
                   if key in ('readonly_registration', 'extra_reserve_gib') and type(value) in (bool, int, float)},
        first_attempt=dict(phase=diagnostic.name(first.get('phase')) or 'unknown', failure=diagnostic.failure(first.get('failure')))) if first else {}
    result['encoder_resources'] = (diagnostic.resources(diagnostic.mapping(report.get('memory')).get('encoding'))
                                   if not any(summary.get(k) for k in ('conditioning_cache_hit', 'preencoded', 'conditioning_from_preview'))
                                   else {})
    previous_prewarm = diagnostic.encoder_prewarm(diagnostic.mapping(report.get('bridge')).get('encoder_prewarm'))
    if previous_prewarm:
        result['encoder_resources']['previous_prewarm'] = previous_prewarm
    if not any(summary.get(k) for k in ('conditioning_cache_hit', 'preencoded', 'conditioning_from_preview')):
        encoding = diagnostic.mapping(report.get('encoding'))
        from .encoder_diagnostics import STAGES
        result['encoder_resources']['timing'] = diagnostic.encoder_timing(encoding.get('timing'))
        result['encoder_resources']['runtime'] = diagnostic.encoder_runtime(encoding.get('runtime'))
        result['encoder_resources'].update({key: encoding[key] for key in
            ('resident_encoder_cache_hit', 'resident_encoder_gpu_ready_at_start') if type(encoding.get(key)) is bool})
        if encoding.get('phase') in STAGES:
            result['encoder_resources']['phase'] = encoding['phase']
        checkpoint = diagnostic.mapping(encoding.get('checkpoint'))
        if checkpoint.get('state') in ('read_only_mmap', 'native_mmap', 'resident_reuse'):
            result['encoder_resources']['checkpoint'] = dict(
                diagnostic.numbers(checkpoint, ('bytes', 'expected_bytes')), state=checkpoint['state'])
            if type(checkpoint.get('tested_size')) is bool:
                result['encoder_resources']['checkpoint']['tested_size'] = checkpoint['tested_size']
        # Reference videos: how long the encoder took, and whether a part had to be computed again in full precision.
        clips = diagnostic.numbers(diagnostic.mapping(encoding.get('reference_clips')), (
            'clips', 'frames', 'seconds', 'half_precision_chunks', 'full_precision_chunks', 'not_finite', 'half_for_room'))
        if clips:
            result['encoder_resources']['reference_clips'] = clips
        for key in ('prompt_memory', 'reference_memory'):
            # What Windows left while the prompt and the references were read, what was used and what was over it.
            if memory := diagnostic.numbers(encoding.get(key), diagnostic.STAGE_MEMORY):
                result['encoder_resources'][key] = memory
        result['encoder_resources']['load_stages'] = []
        result['encoder_resources']['gpu'] = dict(result['encoder_resources'].get('gpu', {}),
            **diagnostic.gpu_snapshot(encoding.get('gpu')))
        result['encoder_resources']['token_summary'] = diagnostic.token_summary(encoding.get('token_summary'))
        result['encoder_resources']['embedding'] = diagnostic.embedding(encoding.get('embedding'))
        retry = diagnostic.mapping(encoding.get('diagnostic_retry'))
        if type(retry.get('index')) is int and 1 <= retry['index'] <= 3:
            result['encoder_resources']['retry'] = dict(index=retry['index'], final_attempt=retry.get('final_attempt') is True)
        result['encoder_resources']['workspace'] = diagnostic.encoder_workspace(encoding.get('encoder_workspace'))
        result['encoder_resources']['resident_models'] = diagnostic.resident_decisions(encoding.get('resident_admission'))
        result['encoder_resources']['oom_attempts'] = []
        for row in diagnostic.sequence(encoding.get('encoder_attempts'))[:3]:
            row = diagnostic.mapping(row)
            result['encoder_resources']['oom_attempts'].append(dict(
                diagnostic.gpu_snapshot(row), **diagnostic.numbers(row, ('attempt',)),
                exception=[diagnostic.trace(trace) for trace in diagnostic.sequence(row.get('exception'))[:4]],
                embedding=diagnostic.embedding(row.get('embedding'))))
        for row in diagnostic.sequence(encoding.get('load_stages'))[-48:]:
            row = diagnostic.mapping(row)
            if row.get('stage') in STAGES:
                result['encoder_resources']['load_stages'].append(dict(
                    diagnostic.numbers(row, ('seconds', 'duration_seconds')), stage=row['stage'],
                    process_delta=diagnostic.numbers(row.get('process_delta'), diagnostic.PROCESS_DELTA),
                    memory=diagnostic.numbers(row.get('memory'), diagnostic.RAM_SAMPLE),
                    gpu=diagnostic.gpu_snapshot(row.get('gpu'))))
    result['worker_resources'] = diagnostic.resources(diagnostic.mapping(report.get('memory')).get('video'))
    result['worker_resources'].update(diagnostic.encoder_discard(engine))
    result['worker_resources'].update(diagnostic.sampling_checkpoint(engine))
    result['worker_resources']['resident_models'] = diagnostic.resident_decisions(engine.get('resident_admission'))
    if 'failure_cleanup' in engine:
        result['worker_resources']['failure_cleanup'] = diagnostic.failure_cleanup(engine['failure_cleanup'])
    # Keep the driver activity next to the kernel/backend receipt so a
    # performance review can correlate the actual backend and chunking with
    # utilization, clocks, power and allocator evidence.  This is whole-worker
    # activity (sampling plus decode), never a claim that it is sampling-only.
    if result.get('kernels') and result['worker_resources'].get('gpu'):
        result['kernels']['gpu_activity'] = result['worker_resources']['gpu']
    result['hardware_stage'] = 'request_start'
    result['diagnostic_revision'] = 10
    phase = (engine.get('phase') or diagnostic.mapping(request.get('encoding_failure')).get('phase')
             or request.get('phase'))
    if result['status'] == 'running':
        current = phase or diagnostic.mapping(report.get('encoding')).get('phase')
        if diagnostic.name(current):
            result['current_stage'] = current
    elif result['status'] not in ('complete', 'reused') and diagnostic.name(phase):
        result['failure_stage'] = phase
    if result['attempts']:
        result['errors'] = [dict(attempt=row['index'], phase=row.get('phase', 'unknown'),
                                kind=row['failure']['kind'], ram_guard=row['failure']['ram_guard'])
                            for row in result['attempts'] if row['failure'].get('kind')]
    peaks = [diagnostic.mapping(value.get('ram')) for value in
             [result['encoder_resources'], result['worker_resources']] + [r['resources'] for r in result['attempts']]]
    result['request_memory_peaks'] = {key: max(row[key] for row in peaks if key in row)
        for key in diagnostic.RAM_PEAKS if key.startswith('process_tree_peak_') and any(key in row for row in peaks)}
    result['coverage'] = dict(planning=bool(result['resource_planning']), attempts=bool(result['attempts']),
        encoder_timing=bool(result['encoder_resources'].get('timing', {}).get('stage_seconds')),
        encoder_memory=bool(result['encoder_resources'].get('ram')), worker_memory=bool(result['worker_resources'].get('ram')),
        structured_exception=bool(result['exception']) or bool(result['encoder_failure'].get('exception'))
            or any(row['failure'].get('exception') for row in result['attempts']))
    result['coverage'].update(attempts_observed=len(diagnostic.sequence(request.get('resource_attempts'))),
        attempts_retained=len(result['attempts']), planning_observed=len(diagnostic.sequence(request.get('resource_planning'))),
        planning_retained=len(result['resource_planning']))
    if type(engine.get('sampling_reused')) is bool:
        result['coverage']['sampling_reused'] = engine['sampling_reused']
    resumed = diagnostic.mapping(engine.get('resumed_run') or request.get('resumed_run'))
    if resumed:
        # What a request sent again took from the run that stopped; `differs` names the setting that kept it from more.
        result['resumed_run'] = {key: resumed[key] for key in ('reuse_sampling', 'reuse_first_pass', 'mismatch') if type(resumed.get(key)) is bool}
        if isinstance(resumed.get('differs'), str) and re.fullmatch('[a-z0-9_]{1,40}', resumed['differs']):
            result['resumed_run']['differs'] = resumed['differs']
    preview = diagnostic.mapping(report.get('preview_request'))
    if isinstance(preview.get('summary'), dict):
        # The preview an upscale continued from: an earlier request, analysed
        # on its own and never added to this request's time.
        try:
            previous = summary_report({k: v for k, v in preview.items() if k != 'preview_request'})
            version = diagnostic.mapping(preview.get('runtime_code')).get('version')
            previous.pop('version')
            if _label(version):
                previous['version'] = version
            previous['scope'] = 'earlier request; not part of request_seconds'
        except Exception:
            result['coverage']['preview_request'] = False
        else:
            result['preview_request'] = previous
            result['coverage']['preview_request'] = True
    return result


PLACEMENT_FIELDS = ('head_chunk', 'window_batch', 'resident_blocks', 'pin_host_gb',
                    'ff_chunk', 'projection_chunk', 'prefetch', 'stream_weights',
                    'attention_cpu_outputs', 'residual_offload', 'fp8_ff_recompute')
CALIBRATION_MEASUREMENTS = ('sample_seconds', 'steady_seconds_per_step', 'load_seconds',
                            'elapsed_seconds', 'torch_peak_reserved_bytes',
                            'torch_peak_allocated_bytes', 'whole_gpu_peak_bytes',
                            'host_peak_bytes', 'residual_staged_steps', 'attempt')


def _placement(value):
    from . import diagnostic_resources as diagnostic
    value = diagnostic.mapping(value)
    result = diagnostic.numbers(value, PLACEMENT_FIELDS)
    result.update({key: value[key] for key in PLACEMENT_FIELDS if type(value.get(key)) is bool})
    return result


def _failure_kind(message):
    # A message can quote the prompt or a credential, even when it contains
    # only ordinary ASCII. Classify it without transmitting the original text.
    from .adaptive import classify_failure
    return classify_failure(str(message or ''))['kind']


_CALIBRATION_QUESTIONS = ('baseline', 'attention_outputs', 'ff_recompute',
    'pinned_host_cache', 'window_batch', 'resident_blocks', 'residual_staging')
_CALIBRATION_VARIANTS = ('as_planned', 'as_planned_again', 'changed', 'no_staging', 'with_staging')


def calibration_report(report):
    """Compact local placement comparison without prompts, paths or media."""
    from . import diagnostic_resources as diagnostic
    hardware = _measurements(report.get('hardware'), ('vram_total', 'vram_free', 'ram_total', 'ram_available'))
    source = diagnostic.mapping(report.get('hardware'))
    for name in ('gpu_name', 'system', 'architecture', 'torch_version', 'cuda_version', 'driver_version'):
        # Keep absent or invalid labels unknown.
        if _label(source.get(name)):
            hardware[name] = source[name][:64]
    if isinstance(source.get('capability'), (list, tuple)) and len(source['capability']) == 2:
        hardware['capability'] = [_number(value) for value in source['capability']]
    result = dict(hardware=hardware,
                  calibration_id=report.get('calibration_id') if re.fullmatch(r'[0-9a-f]{32}', str(report.get('calibration_id', ''))) else None,
                  questions=[row['name'] for row in (report.get('questions') or [])
                             if isinstance(row, dict) and row.get('name') in _CALIBRATION_QUESTIONS][:8],
                  geometry=_measurements(report.get('geometry'),
                                         ('width', 'height', 'frames', 'video_tokens')),
                  plan=_placement(report.get('plan')),
                  budget_bytes=_number(report.get('budget_bytes')),
                  gpu_reserve_bytes=_number(report.get('gpu_reserve_bytes')),
                  status=report.get('status') if report.get('status') in ('complete', 'error') else 'incomplete',
                  diagnostic_revision=5, results=[], summary={})
    if report.get('status') == 'error':
        result['error'] = _failure_kind(report.get('error'))
        result['failure_stage'] = 'encode' if str(report.get('error', '')).startswith('encode:') else 'calibration'
        frames = []
        for line in str(report.get('traceback') or '').splitlines():
            found = re.search(r'freevideo_engine[\\/]([a-z_]+\.py)", line (\d+), in ([A-Za-z_0-9]+)', line)
            if found:
                frames.append(dict(file=found.group(1), line=int(found.group(2)),
                                   function=found.group(3)[:64]))
        result['traceback'] = frames[-8:]
    for row in (report.get('results') or [])[:16]:
        row = diagnostic.mapping(row)
        entry = dict(_measurements(row, CALIBRATION_MEASUREMENTS),
                     question=row.get('question') if row.get('question') in _CALIBRATION_QUESTIONS else None,
                     variant=row.get('variant') if row.get('variant') in _CALIBRATION_VARIANTS else None,
                     status=row.get('status') if row.get('status') in ('complete', 'error') else 'incomplete')
        if row.get('status') != 'complete':
            entry['error'] = _failure_kind(row.get('error'))
        if type(row.get('finite_latents')) is bool:
            entry['finite_latents'] = row['finite_latents']
        entry['overrides'] = _placement(row.get('overrides'))
        entry['step_seconds'] = [x for x in (row.get('step_seconds') or [])[:32]
                                 if _number(x) is not None]
        result['results'].append(entry)
    # summarise() keeps the baseline beside the questions, not inside them.
    source = diagnostic.mapping(report.get('summary'))
    variants = dict(diagnostic.mapping(source.get('questions')))
    variants['baseline'] = diagnostic.mapping(source.get('baseline'))
    for question, value in variants.items():
        name = question
        if name not in _CALIBRATION_QUESTIONS:
            continue
        value = diagnostic.mapping(value)
        row = _measurements(value, ('runs', 'steady_seconds_per_step', 'drift',
                                    'torch_peak_reserved_bytes', 'whole_gpu_peak_bytes',
                                    'host_peak_bytes', 'faster_than_baseline'))
        # Express signed memory changes as explicitly named savings or costs.
        for field in ('host', 'reserved', 'whole_gpu'):
            delta = value.get(field + '_delta_bytes')
            if type(delta) in (int, float) and math.isfinite(delta):
                row[field + ('_added_bytes' if delta > 0 else '_saved_bytes')] = abs(delta)
        row['over_budget'] = value.get('over_budget') is True
        result['summary'][name] = row
    if isinstance(source.get('failed'), list):
        result['summary']['failed_variants'] = dict(count=len(source['failed']))
    return result
