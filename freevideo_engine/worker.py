"""Isolated VDN sampling and decode worker for one Engine request."""
import argparse
import json
import os
from pathlib import Path
import time

if __name__ == '__main__':
    # Before torch and the CUDA libraries load. With the stage event before the
    # model and the first prepared_blocks, a request held at "Loading video
    # model" shows in its log whether the process started, got as far as the
    # model, or stopped while reading blocks.
    print(json.dumps({'event': 'worker_start', 'pid': os.getpid(), 'epoch': time.time()}), flush=True)

import torch

from .compiler_keys import prefetch_compiler_keys
from .device_index import observed_card
from .policy import memory_fraction
from .runtime import Engine
from .decode import decode_to_file
from .locking import runtime_lock
from .monitoring import save
from .one_stack import on_one_stack
from .processes import worker_signals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request', required=True)
    args = parser.parse_args()
    request = json.loads(Path(args.request).read_text(encoding='utf-8'))
    with worker_signals(), runtime_lock():
        generate(request)


def device_memory_report(budget_bytes, allocator_limit_bytes=None, *, reserve_bytes=0, capacity_trial=False, **held):
    from .backends import get_backend
    return get_backend(torch_module=torch).configure_budget(
        budget_bytes, allocator_limit_bytes, reserve_bytes=reserve_bytes, capacity_trial=capacity_trial, **held)


def generate(request, resident=None):
    def released(engine):
        # A parked engine (ModelBank.park) holds no GPU weights either.
        return engine.closed or type(getattr(engine, 'parked', None)) is list
    started = time.perf_counter()
    prefetch_compiler_keys()
    from . import plugin_in_pass
    plugin_in_pass.begin_video()
    from .performance import video_threads
    torch.set_num_threads(video_threads())   # one count for the whole video: compiled kernels are guarded on it
    engine = None
    live_budget = loosening = None
    decode_read_ahead = decode_ahead = decoded_sound = upscaler_ahead = None
    decoder_read_ahead_closed = False
    pixel_head = False
    pixel_features = None  # the fastest mode's features for its pixel head, taken before the transformer is released
    original_error = None
    keeping = [None]        # the first pass's saved steps (step_resume.StepState)
    # A reused engine runs this request's tiling for the request and goes back to the one it was loaded with.
    from contextlib import ExitStack
    retarget = ExitStack()
    metrics = {'success': False, 'phase': 'load', 'geometry': request.get('geometry'),
               'gpu_budget_bytes': request['gpu_budget_bytes'],
               'compiler_threads': os.environ.get('TORCHINDUCTOR_COMPILE_THREADS'),
               'execution_context': {'host_threads': {
                   'OMP_NUM_THREADS': os.environ.get('OMP_NUM_THREADS'),
                   'MKL_NUM_THREADS': os.environ.get('MKL_NUM_THREADS'),
                   'torch_num_threads': torch.get_num_threads()}}}
    save(request['metrics'], metrics)
    def never_ends(judge):
        """Beside the work (room.pace.watch): one piece waits for its memory and does not come back, so nothing in it can give way. Written down as the
        stop between two pieces is, and this process ends: the next attempt, with less on the card, goes on after the last step on the disk."""
        metrics.update(ended_while_held_up=True, **held_up_failure(judge, metrics, keeping[0]))
        save(request['metrics'], metrics)
        os._exit(HELD_UP_EXIT)
    from .adaptive import HELD_UP_EXIT, held_up_failure
    from .room import pace
    watching = ExitStack()
    watching.enter_context(pace.watch(None, never_ends))
    try:
        from .continuation import validate_hide_tail
        hide_tail_frames = validate_hide_tail(request.get('hide_tail_frames', 0))
        if hide_tail_frames:
            metrics['hide_tail_frames'] = hide_tail_frames
        if 'sampling_plan' in request:
            from .two_pass import plan
            expected = plan(request['geometry'], request['sampling_plan']['requested'],
                            request['engine_options'].get('task', 't2va'),
                            base_steps=request['engine_options'].get('steps', 8),
                            refine_steps=request['sampling_plan']['refine_steps'] if request['sampling_plan']['enabled'] else 3,
                            staged=request['sampling_plan'].get('staged', False),
                            scale=request['sampling_plan'].get('scale', 2),
                            schedule=request['sampling_plan'].get('refine_schedule') if request.get('upscale_source') else None,
                            made_for=request['sampling_plan'].get('made_for'),
                            own_points=request['sampling_plan'].get('own_points', False))
            if request['sampling_plan'] != expected:
                raise ValueError('Sampling plan does not match the requested canvas and task')
            metrics['sampling_plan'] = expected
        original_audio = request.get('original_audio')
        if original_audio is not None:
            from .original_audio import verify, AudioUseError
            verify(original_audio)
            if request.get('continuation') is not None and 'segment' not in original_audio:
                raise AudioUseError('audio_original_route')
            if request['engine_options'].get('task') not in ('ref2va_audio', 'ref2va_av'):
                raise ValueError('Original audio requires a clean audio reference layout')
            if hide_tail_frames:
                # The clip's samples set the part's length; no frames are hidden after it.
                raise AudioUseError('audio_original_route')
            metrics['original_audio'] = original_audio
        continuation = request.get('continuation')
        if continuation is not None:
            from .continuation import (validate_route, summary, ADALN_TASK, ANCHOR_ADALN_TASK, UNSUPPORTED_DEVICE,
                                       validate_audio_context, AUDIO_CONTEXT_DEFAULT)
            validate_route(task=request['engine_options'].get('task', 't2va'),
                           anchor=bool(continuation.get('anchor')),
                           # A sound is planned (the voice) or found by the encoder (a reference video's own).
                           **(dict(sound=True, media=dict(references=[dict(kind='audio')]))
                              if original_audio is None and not continuation.get('anchor')
                              and (continuation.get('sound') or request['engine_options'].get('task') == 'ref2va_audio') else {}),
                           two_pass=bool(request.get('sampling_plan', {}).get('requested')),
                           preview=request.get('preview', False), refine_from=request.get('resume_first_pass'),
                           original_audio=original_audio is not None and 'segment' in original_audio)
            if isinstance(getattr(torch.version, 'hip', None), str):
                raise ValueError(UNSUPPORTED_DEVICE)
            continuation = dict(continuation,
                audio_context=validate_audio_context(continuation.get('audio_context', AUDIO_CONTEXT_DEFAULT)))
            if original_audio is not None:
                from .original_audio_chain import validate_continuation
                validate_continuation(original_audio, continuation)
                continuation.update(video_only=True, audio_context='clean')
            request['continuation'] = continuation
            request['engine_options'] = dict(request['engine_options'],
                adaln_task=(request['engine_options']['task'] if original_audio is not None
                            else ANCHOR_ADALN_TASK if continuation.get('anchor') else ADALN_TASK))
            metrics['continuation'] = summary(continuation, hide_tail_frames=hide_tail_frames)
            metrics['audio_context'] = continuation['audio_context']
        redo_sound = request.get('redo_audio')
        if redo_sound is not None:
            # New sound for a finished picture: no second pass, nothing continued, no sound of its own to keep.
            if (continuation is not None or original_audio is not None or request.get('resume')
                    or request.get('sampling_plan', {}).get('enabled')):
                raise ValueError('Making new sound for a video takes a single pass of its own')
            metrics['redo_audio'] = dict(frames=request['geometry']['frames'])
        region = request.get('region_edit')
        if region is not None:
            # Redraw area: one full-size pass over one part, nothing continued, the part's own sound kept.
            from .region_video import parse as parse_region
            region = parse_region(region)
            if (continuation is not None or original_audio is not None or redo_sound is not None or request.get('resume')
                    or request.get('sampling_plan', {}).get('enabled') or hide_tail_frames):
                raise ValueError('Redrawing an area takes a single pass of its own')
            metrics['region_edit'] = dict(remove=region['remove'], frame=region['frame'],
                                          shapes=[shape['kind'] for shape in region['shapes']])
        metrics['gpu_card'] = observed_card(torch)
        metrics['device_memory'] = device_memory_report(request['gpu_budget_bytes'], request.get('allocator_limit_bytes'),
            reserve_bytes=request.get('gpu_reserve_bytes', 0), capacity_trial=request.get('capacity_trial', False),
            **({'held': request['held_budget']} if request.get('held_budget') else {}))
        # What the commit headroom lets sampling reserve (Windows); the decoder runs
        # after the transformer is released and is not held to it.
        sampling_limit = request.get('sampling_gpu_limit_bytes')
        def sampled_part():
            return 'refine' if metrics.get('sample_stage') == 'refine' else 'first'
        def usual_step():
            # Only asked for where other programs hold the card: it reads the records of earlier videos.
            if 'usual_step' not in usual:
                from .group_trial import usual_seconds
                planned = request.get('first_pass_policy') or {}
                usual['usual_step'] = usual_seconds(request['output'], planned.get('geometry') or request['geometry'], request.get('gpu_uuid'))
            return usual['usual_step'] if sampled_part() == 'first' else None
        usual = {}
        def loosen(stage, seconds=None):
            # A later attempt keeps its placement and its limit; the limit alone goes up again when other programs
            # leave the card, or when a step under it takes no less than over the budget.
            if loosening is None:
                return
            if stage == 'sample':
                loosening.slower_than_over(seconds, sampled_part())
            if not metrics['device_memory']['held_budget'].get('lifted'):
                loosening.set_ceiling(None if stage == 'decode' else sampling_limit)
                loosening.refresh(stage, confirm=stage != 'sample')
            if resident is not None:
                resident.gpu_budget = min(resident_budget, loosening.limit)
        if (metrics['device_memory'].get('held_budget') or {}).get('applied') and not request.get('dynamic_gpu_budget'):
            from .gpu_budget import LiveGPUBudget
            loosening = LiveGPUBudget(torch, metrics['device_memory'],
                min(request['gpu_budget_bytes'], request.get('gpu_capacity_bytes', metrics['device_memory']['device_total_bytes'])),
                request.get('gpu_reserve_bytes', 0), grow_only=True)
        if request.get('dynamic_gpu_budget') and metrics['device_memory'].get('windows_allocator_limit_enforced'):
            from .gpu_budget import LiveGPUBudget
            reserve = request.get('gpu_reserve_bytes', 0)
            live_budget = LiveGPUBudget(torch, metrics['device_memory'],
                request.get('gpu_capacity_bytes', metrics['device_memory']['device_total_bytes']) - reserve, reserve,
                usual_step=usual_step, keep=request.get('retries', True))
            live_budget.set_ceiling(sampling_limit)

        def refresh_budget(stage, reclaim=None, workspace=None, confirm=False, fewer=None):
            def release(target):
                if reclaim is not None:
                    reclaim(target)
                if decode_ahead is not None and torch.cuda.memory_allocated() > target:
                    decode_ahead.let_go()   # first: its thread may be using a model dropped below
                if resident is not None:
                    for role in tuple(resident.entries):
                        if torch.cuda.memory_allocated() <= target:
                            break
                        if role != 'engine' or stage == 'decode':
                            resident.drop(role, 'Live GPU budget decreased')
            live_budget.set_ceiling(None if stage == 'decode' else sampling_limit)
            seconds = getattr(getattr(refresh_budget, 'pressure', None), 'step_seconds', None) if stage == 'sample' else None
            live_budget.over_step(seconds, sampled_part())
            limit = live_budget.refresh(stage, release, workspace=workspace, confirm=confirm, seconds=seconds, fewer=fewer)
            if resident is not None:
                resident.gpu_budget = limit
            return limit
        if live_budget is not None:
            # The pass cache grows only into memory no other process holds.
            refresh_budget.device_headroom = live_budget.device_headroom

            def release_idle():
                freed = 0
                if decode_ahead is not None:
                    held = torch.cuda.memory_allocated()
                    decode_ahead.let_go()
                    freed += max(0, held - torch.cuda.memory_allocated())
                if resident is not None:
                    for role in tuple(resident.entries):
                        if role != 'engine':
                            held = torch.cuda.memory_allocated()
                            resident.drop(role, 'Video memory budget was cut during sampling')
                            freed += max(0, held - torch.cuda.memory_allocated())
                return freed
            # Read between layers: a cut inside a step is answered there, not at the next step.
            from types import SimpleNamespace
            refresh_budget.pressure = SimpleNamespace(local=live_budget.local_memory, release=release_idle,
                                                      limit=lambda: live_budget.limit, held=torch.cuda.memory_reserved,
                                                      usual_step=live_budget.usual_step, cut=live_budget.cut,
                                                      trial=request.get('group_trial'))
        if resident is not None:
            # Idle models stay beside sampling only where the device holds both,
            # with this request's growth reserve left over.
            resident.device_free = live_budget.device_free if live_budget is not None else None
            resident.device_reserve = request.get('gpu_reserve_bytes', 0) if live_budget is not None else 0
            limit = metrics['device_memory'].get('effective_allocator_limit_bytes')
            resident_budget = resident.gpu_budget
            if limit is not None:
                resident.gpu_budget = min(resident.gpu_budget, limit)
        save(request['metrics'], metrics)
        manifest = json.loads((Path(request['cache']) / 'manifest.json').read_text(encoding='utf-8'))
        if (change := request['engine_options'].get('weight_delta')) is not None:
            from .weight_delta import beside
            manifest = beside(manifest, change)
        if continuation is not None and 'tail' in continuation:
            # Nothing was stored for the previous video: its ending is encoded here, before any model of
            # this run is loaded, and every later attempt reads the same record.
            from .continuation_tail import complete
            continuation, metrics['continuation_encode'] = complete(
                continuation, request['geometry'], manifest, request.get('sampling_plan'), resident=resident)
            request['continuation'] = continuation
        redo_latents = redo_frames = None
        if redo_sound is not None:
            from . import redo_audio
            from .paths import base_path
            tick = time.perf_counter()
            clip = redo_audio.read(redo_sound['video'], request['geometry'])
            if redo_audio.pass_frames(clip['frames']) != request['geometry']['frames']:
                raise ValueError('The video does not match the requested length')
            redo_frames = clip['frames']
            redo_latents = redo_audio.encode(clip['clips'], redo_sound.get('base') or base_path())
            metrics['redo_audio'].update(frames=redo_frames, passes=len(redo_latents),
                                         encode_seconds=time.perf_counter() - tick, source=clip['source'])
        region_data = region_clip = region_masks = region_kept = None
        if region is not None:
            from . import redo_audio, region_video
            from .paths import base_path
            tick = time.perf_counter()
            region_clip = region_video.read(region, request['geometry'])
            if region_clip['pictures'].shape[0] != request['geometry']['frames']:
                raise ValueError('The video does not match the requested length')
            from .image_gen.segment import point_tracker
            state = region.get('state')
            region_masks = None if state is not None else region_video.frame_masks(region, region_clip['pictures'].shape[0],
                                                    (request['geometry']['width'], request['geometry']['height']),
                                                    pictures=region_clip['pictures'], tracker=point_tracker())
            region_kept = None
            if region['remove']:
                region_kept = region_video.kept_area(region, (request['geometry']['width'], request['geometry']['height']))
                region_masks = region_video.removal_masks(region_masks, region_kept)   # the same area region_clean cleaned
            clips = [region_clip['pictures']]
            if region['remove'] and region['start'] > 0:
                # Keyframes the image model cleaned in its own process before this worker started (region_clean).
                from . import region_clean
                clean, made = region_clean.load(request['region_clean'], region_clip['pictures'].shape)
                metrics['region_edit'].update(keyframes=sorted(clean), keyframe_seconds=made['seconds'],
                                              keyframe_peak_gpu_bytes=made['peak_gpu_bytes'])
                clips.append(region_video.prefill(region_clip['pictures'], region_masks, clean=clean))
            latents = redo_audio.encode(clips, base_path())
            if state is not None:
                from . import video_state
                region_data = video_state.load(region, latents[0], request['conditioning'])
                share = float(region_data['area'].mean())
            else:
                region_data, share = region_video.sampler_data(latents[0], region_masks, request['geometry']['width'],
                                                               request['geometry']['height'],
                                                               start=latents[1] if len(latents) > 1 else None,
                                                               start_from=region['start'])
            metrics['region_edit'].update(frames=region_clip['frames'], source=region_clip['source'],
                                          redrawn_cells=round(share, 4), encode_seconds=time.perf_counter() - tick)
        if manifest.get('precision', 'bf16') not in ('fp8', 'int8', 'bf16'):
            raise ValueError('The Engine requires an official FP8 or int8 cache')
        options, decoder = request['engine_options'], request['decoder_options']

        def fit_decoder():
            # The plan sized the decoder's resident blocks to the request's
            # budget. When another program takes GPU memory during sampling,
            # the Windows limit shrinks below them: 29 of 36 blocks against a
            # 9.08 GB limit failed on the first clip, and the retry decoded
            # with none. Keep what the current limit holds, by the planner's
            # rule; resident and streamed blocks decode the same values.
            nonlocal decoder
            limit = metrics['device_memory'].get('effective_allocator_limit_bytes')
            planned = decoder.get('resident_blocks', 0)
            if decoder.get('offload') and planned and limit:
                from .policy import decoder_resident_blocks
                fit = decoder_resident_blocks(limit, canvas,
                                              linear_compute_cache=bool(decoder.get('linear_compute_cache')))
                if fit < planned:
                    decoder = dict(decoder, resident_blocks=fit)
                    metrics.setdefault('decoder_residency', dict(planned_resident_blocks=planned))
                    metrics['decoder_residency'].update(resident_blocks=fit, allocator_limit_bytes=int(limit))
        def room_decoder():
            # Models kept for the next request stay only where the decoder still fits beside them with
            # the allocator's slack; the room step drops resident blocks before it evicts one.
            nonlocal decoder
            planned = decoder.get('resident_blocks', 0)
            from .vae_int8 import bytes_wanted
            wanted = bytes_wanted(decoder, canvas, ten_bit=bool(request.get('output_10bit')))
            fitted = resident.decoder_room(decoder, canvas, **({'int8_bytes': wanted} if wanted else {}))
            if isinstance(fitted, dict) and fitted.get('resident_blocks', 0) < planned:
                decoder = fitted
                metrics.setdefault('decoder_residency', dict(planned_resident_blocks=planned))
                metrics['decoder_residency'].update(resident_blocks=fitted['resident_blocks'], room='kept models')
        resume = request.get('resume_decode') is not None
        if not resume and (options.get('task', 't2va') != 't2va' or request.get('geometry', {}).get('early_reference')):
            from .media_conditioning import describe
            canvas = request.get('geometry', {})
            value = torch.load(request['conditioning'], map_location='cpu', weights_only=True)
            # Older official keyframe caches have no explicit task field.
            value.setdefault('task', options['task'])
            actual = describe(value, canvas['width'], canvas['height'], canvas['frames'])
            from .original_audio import identity
            originals = [row for row in value.get('references', []) if row.get('use') == 'original']
            if originals or original_audio is not None:
                if (len(originals) != 1 or original_audio is None
                        or identity(originals[0].get('original_audio', {})) != identity(original_audio)):
                    raise ValueError('Encoded original audio does not match the retained source')
            if actual['task'] != options['task'] or any(canvas.get(name, actual[name]) != actual[name]
                    for name in ('reference_video_tokens', 'reference_audio_tokens')):
                raise ValueError('Encoded media disagrees with the admitted request layout')
            del value
            metrics['conditioning_info'] = actual
        canvas = request.get('geometry', {})
        artifacts = Path(request['artifacts']) if request.get('artifacts') else None
        # A request that runs as one pass continues too: its first and final
        # canvases are the same one, so one tail serves both stages. The fastest
        # mode, a redrawn area and a new sound keep nothing.
        # Whatever media conditioned the request, the sampler returns only the
        # generated picture and sound rows, so the tail is the same. A clip used
        # as is continues only as a part of its own chain.
        plan_flags = request.get('sampling_plan') or {}
        continuable = (bool(plan_flags) and redo_sound is None and region is None
                       and not request['engine_options'].get('fast_tier')
                       and (original_audio is None or 'segment' in original_audio)
                       and not request.get('preview'))
        first_tail = continuation_data = None
        def tail_failure(error):
            from .adaptive import classify_failure
            if (isinstance(error, torch.cuda.OutOfMemoryError)
                    or type(error).__name__ in ('InterruptProcessingException', 'CancelledError')
                    or classify_failure(error)['kind'] in ('gpu_oom', 'cancelled')):
                raise error
            metrics['continuation_store'] = dict(saved=False, error=type(error).__name__)
        def restore_first(value):
            nonlocal first_tail
            first_tail = value

        def restore_tail(value):
            nonlocal continuation_data
            continuation_data = value

        def capture_first(video):
            nonlocal first_tail
            if not continuable:
                return
            try:
                from .continuation import tail
                first_tail = tail(video, **({'hide_tail_frames': hide_tail_frames} if hide_tail_frames else {}))
            except Exception as error:
                tail_failure(error)
                first_tail = None
        if resume:
            from .decode_resume import load_saved_sampling
            metrics.update(phase='decode', decode_phase='latent_load')
            save(request['metrics'], metrics)
            tick = time.perf_counter()
            latents, audio, sampled, base = load_saved_sampling(request, torch,
                **({'continuation_tail_callback': restore_tail} if continuable else {}))
            metrics.update(sampled, phase='decode', decode_phase='latent_transfer')
            if artifacts:
                # Beside this attempt from now on: stopped again while it decodes, the next run finds them here.
                from .decode_resume import retain_latents
                retain_latents(request['resume_decode']['latents'], artifacts)
            if continuation is not None:
                metrics['continuation'] = summary(continuation, hide_tail_frames=hide_tail_frames)
            save(request['metrics'], metrics)
            print(json.dumps(dict(event='decode_resume', sampling_source_attempt=metrics['sampling_source_attempt'])), flush=True)
            fit_decoder()
            if resident is not None:
                room_decoder()
            latents, audio = latents.to('cuda'), audio.to('cuda')
            metrics['latent_reload_seconds'] = time.perf_counter() - tick
            metrics['transformer_released_before_decode'] = resident is None or not resident.engine_on_gpu()
        else:
            from .sampling_memory import SamplingMemory as _Counters
            load_read_start = _Counters.process_counters().get('read_bytes')
            tick = time.perf_counter()
            # Windows charges the allocator room still to be reserved to commit;
            # the engine keeps that room out of its locked weights.
            allocation = metrics['device_memory'].get('effective_allocator_limit_bytes') or request['gpu_budget_bytes']
            if sampling_limit:
                allocation = min(allocation, sampling_limit)
            upscale_first = None
            if request.get('upscale_source'):
                # Upscale a finished video: its frames, encoded before the video model takes the card,
                # are the first pass; the latent upscale and the light refinement follow.
                from .paths import base_path
                from .work_upscale import first_pass as encode_first_pass
                metrics.update(sample_stage='video_encode')
                save(request['metrics'], metrics)
                print(json.dumps({'event': 'model_load_phase', 'phase': 'Reading the video', 'stage': 'video_encode',
                                  'epoch': time.time(), 'seconds': time.perf_counter() - started}), flush=True)
                upscale_first = encode_first_pass(request, torch, base=Path(options.get('base') or base_path()))
                metrics.update(upscale_first[3], first_pass_load_seconds=upscale_first[2]['encode_seconds'])
                save(request['metrics'], metrics)
            factory = lambda: Engine(request['cache'], input_cache_dir=request.get('input_cache_dir'),
                                     gpu_allocation_bytes=int(allocation),
                                     **dict(options, canvas=request.get('geometry')))
            # CUDA and the GPU budget are ready; the model itself comes next.
            print(json.dumps({'event': 'model_load_phase', 'phase': 'Loading video model', 'stage': 'engine',
                              'epoch': time.time(), 'seconds': time.perf_counter() - started}), flush=True)
            engine, reused = resident.engine(request, factory) if resident is not None else (factory(), False)
            if reused:
                from .pass_configuration import configuration
                # A request that names no sparse attention has none, whatever the engine was loaded with.
                retarget.enter_context(configuration(engine, {'sparse_attention': None, **options}))
            from .shared_reading import within_budget
            within_budget(engine, options, request)
            loaded_seconds = time.perf_counter() - tick
            load_read_end = _Counters.process_counters().get('read_bytes')
            load_read_bytes = (load_read_end - load_read_start) if all(isinstance(v, (int, float)) for v in (load_read_start, load_read_end)) else None
            metrics.update(config=dict(engine.config), load_seconds=loaded_seconds,
                           resident_engine_cache_hit=reused,
                           load_breakdown=({'resident_lookup_seconds': loaded_seconds} if reused else engine.load_breakdown), phase='sample',
                           load_peak_allocated_bytes=torch.cuda.max_memory_allocated(),
                           load_peak_reserved_bytes=torch.cuda.max_memory_reserved())
            from .host_give import Desk
            engine.host_desk = host_desk = Desk(request['metrics'])
            if live_budget is not None:
                refresh_budget('load')
            if resident is not None:
                metrics['resident_admission'] = list(resident.decisions)
            save(request['metrics'], metrics)
            print(json.dumps({'event': 'loaded', 'seconds': loaded_seconds, 'resident_cache_hit': reused}), flush=True)
            if resident is not None:
                resident.set_aside()
            foreign_sample_bytes = 0
            if resident is not None:
                from .resident_models import gpu_bytes
                foreign_sample_bytes = max(0, torch.cuda.memory_allocated() - gpu_bytes(engine))
            from .decode_prefetch import DecoderReadAhead
            decode_read_ahead = DecoderReadAhead(engine.base, ram_budget_bytes=request.get('ram_budget_bytes'),
                                                 budget_is_estimate=request.get('ram_budget_is_estimate') is True)
            decoder_cached = resident is not None and 'video_vae' in resident.entries
            # Set only by a real Engine in the fastest mode (stand-ins and other engines have no such flag).
            pixel_head = getattr(engine, 'pixel_head', False) is True
            if pixel_head:
                # The fastest mode draws its pixels with its own head; the video VAE is never read.
                decoder_cached = True
                decode_read_ahead.result.update(state='skipped', reason='The fastest mode does not use the video VAE')
            elif decoder_cached:
                decode_read_ahead.result.update(state='skipped', reason='Video VAE is already resident on the GPU')
            def read_decoder_ahead():
                # Every offloaded layer in memory and none read in the last step.
                decode_read_ahead.start(drive_idle=getattr(engine, 'drive_idle', False) is True)
            if hasattr(decode_read_ahead, 'due'):
                read_decoder_ahead.due = decode_read_ahead.due
                if not reused and isinstance(load_read_bytes, (int, float)) and loaded_seconds > 0:
                    decode_read_ahead.load_read_rate = load_read_bytes / loaded_seconds
                    decode_read_ahead.result['load_read_bytes_per_second'] = round(decode_read_ahead.load_read_rate)
            from .sampling_memory import SamplingMemory
            memory_diagnostics = SamplingMemory(torch, Path(request['output']).with_suffix('.sampling-memory.json')).start()
            def step_done(value):
                memory_diagnostics.complete(value)
                loosen('sample', value)
            from . import frame_preview
            if not request.get('capacity_trial', False):
                frame_preview.configure(Path(request['output']).parent, decoder_bytes=request.get('preview_decoder_bytes', 0))
            def sample_finalize_phase(name):
                metrics.update(phase='sample_finalize', sample_finalize_phase=name)
                save(request['metrics'], metrics)
                print(json.dumps(dict(event='sample_finalize', phase=name)), flush=True)

            def sampling_complete(latents, audio, sampled):
                nonlocal continuation_data
                metrics.update(sampled, sampling_checkpoint_complete=False,
                    sample_metrics_scope='Completed sampling before offloader cleanup; finalization is excluded.')
                metrics['sampling_memory'] = memory_diagnostics.result()
                sample_finalize_phase('latent_validation')
                if not bool(torch.isfinite(latents).all() and torch.isfinite(audio).all()):
                    raise RuntimeError('Non-finite video/audio latents; refusing to save a corrupted result')
                metrics['finite_latents'] = True
                if continuable and not request['sampling_plan'].get('enabled'):
                    capture_first(latents)
                if continuable and first_tail is not None:
                    try:
                        from .continuation import tail_data
                        continuation_data = tail_data(first_tail, latents, audio, canvas,
                            request['sampling_plan'], manifest, continuation,
                            **({'hide_tail_frames': hide_tail_frames} if hide_tail_frames else {}))
                    except Exception as error:
                        tail_failure(error)
                        continuation_data = None
                if artifacts:
                    from .decode_resume import sampling_provenance, save_sampling
                    tick = time.perf_counter()
                    sample_finalize_phase('latent_save')
                    provenance = sampling_provenance(request)
                    save_sampling({'video': latents.cpu(), 'audio': audio.cpu(), 'seed': request['seed'],
                                   'geometry': canvas, 'sampling_provenance': provenance,
                                   **({'continuation_tail': continuation_data} if continuation_data is not None else {})}, artifacts, torch)
                    metrics.update(sampling_provenance=provenance, sampling_source_attempt=request.get('resource_attempt'),
                                   latent_save_seconds=time.perf_counter() - tick, sampling_checkpoint_complete=True)
                    # The final latents supersede this attempt's retained first pass and its saved steps.
                    (artifacts / 'refine-input.pt').unlink(missing_ok=True)
                    (artifacts / 'refine-progress.pt').unlink(missing_ok=True)
                sample_finalize_phase('offload_release')
                if artifacts and not pixel_head:
                    # After the receipt that names the final latents is written. The fastest mode keeps its saved step
                    # until its pixels are drawn: they need the last step's features (decode_resume).
                    from .step_resume import discard
                    discard(artifacts)
            def steps_saved(first_options, held=None):
                # The plain first pass saves each completed step beside the request's other checkpoints, and a
                # later attempt of this request (in this process's run or one started after it stopped) continues
                # after the last one. A failed setup only loses that shortcut.
                if not artifacts or request.get('capacity_trial', False):
                    return {}
                try:
                    from .step_resume import StepState, step_path
                    from .decode_resume import step_grouping, step_identity
                    identity = step_identity(request, first_options)
                    if held is not None:
                        from .video_mask import data_identity
                        if 'signal' in held:
                            from .video_state import identity as data_identity
                        identity['held'] = data_identity(held)
                    keeping[0] = StepState(step_path(artifacts), identity, engine.steps, grouping=step_grouping(request, first_options))
                    return dict(step_state=keeping[0])
                except (OSError, KeyError, ValueError, TypeError) as error:
                    metrics['step_resume_error'] = str(error)
                    return {}
            try:
                sampling_plan = request.get('sampling_plan', {})
                resumed_progress = None
                refine_identity = None
                if sampling_plan.get('enabled'):
                    from .two_pass import upscale_workspace, crop_latents
                    from .two_pass_metrics import combine
                    from .latent_upscale import upscale
                    if engine.steps != sampling_plan['base_steps']:
                        raise ValueError('Engine steps disagree with the requested sampling plan')
                    preview = request.get('preview') is True
                    if preview and (request.get('resume_refine') or request.get('resume_first_pass')):
                        raise ValueError('A preview samples its own first pass')
                    retained_first = None
                    if request.get('resume_refine'):
                        # A retry after a second-pass failure: this request's
                        # retained first pass, latent upscale and crop are
                        # reused instead of sampling them again.
                        from .decode_resume import load_refine_input
                        metrics.update(sample_stage='first_pass_load')
                        save(request['metrics'], metrics)
                        tick = time.perf_counter()
                        try:
                            retained_first = load_refine_input(request, torch,
                                **({'continuation_tail_callback': restore_first} if continuable else {}))
                        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as error:
                            if not request['resume_refine'].get('optional'):
                                raise
                            metrics['first_pass_not_reused'] = str(error)[:300]
                            print(json.dumps(dict(event='stopped_first_pass_mismatch')), flush=True)
                    if retained_first is not None:
                        latents, audio, first, lifted, reused = retained_first
                        latents, audio = latents.to('cuda'), audio.to('cuda')
                        metrics.update(reused, sampling_passes=[first], latent_upscale=lifted,
                                       first_pass_load_seconds=time.perf_counter() - tick)
                        if artifacts and request['resume_refine'].get('optional'):
                            # The stopped run's files were set aside: keep its first pass with this
                            # attempt too, so a second stop can continue again.
                            from .decode_resume import keep_refine_input
                            try:
                                keep_refine_input(request['resume_refine']['input'], artifacts)
                                metrics.update(refine_checkpoint_complete=True,
                                               refine_source_attempt=reused['first_pass_source_attempt'])
                            except OSError as error:
                                metrics['refine_checkpoint_error'] = str(error)
                        if request['resume_refine'].get('progress') and sampling_plan['refine_steps'] == 3:
                            # The failed attempt had finished some refinement steps: continue after them.
                            from .decode_resume import load_refine_progress
                            _, channels, frames_, rows_h, rows_w = latents.shape
                            resumed_progress = load_refine_progress(request, torch, request['resume_refine'],
                                (frames_ * (rows_h // 2) * (rows_w // 2), channels * 4))
                            if resumed_progress is None:
                                metrics['refine_resume'] = dict(steps_reused=0, reason='progress_not_usable')
                        print(json.dumps(dict(event='first_pass_reused', source_attempt=reused['first_pass_source_attempt'],
                                              **({'source': 'stopped_run'} if request['resume_refine'].get('optional') else {}),
                                              completed_steps=sampling_plan['base_steps'],
                                              total=sampling_plan['total_steps'])), flush=True)
                    else:
                        if upscale_first is not None:
                            latents, audio, first, _ = upscale_first
                            upscale_first = None
                            latents, audio = latents.to('cuda'), audio.to('cuda')
                            print(json.dumps(dict(event='first_pass_reused', source='finished_video',
                                                  completed_steps=0, total=sampling_plan['total_steps'])), flush=True)
                        elif request.get('resume_first_pass'):
                            # Upscale a finished preview: its retained first pass
                            # replaces sampling it again; upscale and refine follow.
                            from .decode_resume import load_first_pass
                            metrics.update(sample_stage='first_pass_load')
                            save(request['metrics'], metrics)
                            tick = time.perf_counter()
                            latents, audio, first, reused = load_first_pass(request, torch)
                            latents, audio = latents.to('cuda'), audio.to('cuda')
                            metrics.update(reused, first_pass_load_seconds=time.perf_counter() - tick)
                            print(json.dumps(dict(event='first_pass_reused', source='preview',
                                                  completed_steps=sampling_plan['base_steps'],
                                                  total=sampling_plan['total_steps'])), flush=True)
                        else:
                            pass_budget = (min(request['gpu_budget_bytes'],
                                metrics['device_memory'].get('effective_allocator_limit_bytes') or request['gpu_budget_bytes'],
                                sampling_limit or request['gpu_budget_bytes'])
                                if request.get('automatic_pass_cache', False) else None)
                            first_options = request.get('first_pass_policy', {}).get('profile', {}).get('engine')
                            metrics['first_pass_policy'] = request.get('first_pass_policy')
                            first_context = None
                            if continuation is not None:
                                from .continuation import load
                                first_context = load(continuation, 'first')
                            if not preview and resident is not None and sampling_plan['upscaler_sha256']:
                                from .upscaler_ahead import UpscalerAhead
                                upscaler_ahead = UpscalerAhead(request.get('upscaler_checkpoint'), sampling_plan['base_steps'], resident.ram_fits)
                            def first_step_done(value):
                                memory_diagnostics.complete(value)
                                loosen('sample', value)
                                if upscaler_ahead is not None:
                                    upscaler_ahead.step_done()
                            latents, audio, first = engine.sample(request['conditioning'], request['seed'],
                                **({'continuation': first_context} if first_context is not None else {}),
                                **steps_saved(first_options),
                                **sampling_plan['first'], allow_smaller_canvas=True,
                                pass_cache_budget_bytes=pass_budget, gpu_reserve_bytes=request.get('gpu_reserve_bytes', 0),
                                compute_options=first_options,
                                pass_resident_blocks=first_options.get('resident_blocks') if first_options else None,
                                step_callback=first_step_done,
                                progress_total=sampling_plan['base_steps'] if preview else sampling_plan['total_steps'],
                                budget_refresh=refresh_budget if live_budget is not None else None)
                        metrics['sampling_passes'] = [first]
                        capture_first(latents)
                        if preview:
                            # Keep the first pass before the latent upscale; an
                            # upscale of this preview starts from these latents.
                            if not artifacts:
                                raise ValueError('A preview needs an artifacts folder for its first pass')
                            if not bool(torch.isfinite(latents).all() and torch.isfinite(audio).all()):
                                raise RuntimeError('Non-finite first-pass latents; refusing to save a corrupted preview')
                            from .decode_resume import refine_provenance, save_first_pass
                            tick = time.perf_counter()
                            provenance = refine_provenance(request)
                            save_first_pass({'video': latents.cpu(), 'audio': audio.cpu(), 'seed': request['seed'],
                                             'geometry': canvas, 'refine_provenance': provenance}, artifacts, torch)
                            metrics.update(preview=True, finite_latents=True, first_pass_checkpoint_complete=True,
                                           refine_provenance=provenance, latent_save_seconds=time.perf_counter() - tick)
                        else:
                            metrics['sample_stage'] = 'latent_upscale'
                            save(request['metrics'], metrics)
                            print(json.dumps(dict(event='latent_upscale', completed_steps=sampling_plan['total_steps'] - sampling_plan['refine_steps'],
                                                  total=sampling_plan['total_steps'])), flush=True)
                            from .sampling_progress import elapsed_reports
                            with elapsed_reports(lambda event: print(json.dumps(event), flush=True),
                                                 dict(event='latent_upscale', completed_steps=sampling_plan['total_steps'] - sampling_plan['refine_steps'],
                                                      total=sampling_plan['total_steps'])):
                                tick = time.perf_counter()
                                loosen('upscale')
                                if live_budget is not None:
                                    refresh_budget('upscale', confirm=True)
                                need = upscale_workspace(sampling_plan['upscale_target']) if sampling_plan['upscaler_sha256'] else 0
                                # Its weights go straight to the GPU. Charging 2 GiB of
                                # host RAM evicted the second pass's own engine on
                                # tight-RAM machines, which then reloaded every block.
                                from .two_pass import UPSCALER_HOST_BYTES
                                if need and resident is not None and not resident.ram_fits(UPSCALER_HOST_BYTES, bounded=True):
                                    resident.make_room('latent_upscaler', need, ram_need=UPSCALER_HOST_BYTES, bounded_ram=True)
                                torch.cuda.empty_cache()
                                def upscale_available():
                                    from .room import free as free_now
                                    free = free_now(torch=torch)
                                    budget = metrics['device_memory'].get('effective_allocator_limit_bytes') or request['gpu_budget_bytes']
                                    return min(free - request.get('gpu_reserve_bytes', 0), budget - torch.cuda.memory_allocated())
                                available = upscale_available()
                                # Prefer buffer reuse before discarding useful host weights.
                                # The estimate selects this path, not permission to run.
                                # Actual allocation remains bounded by the worker's CUDA
                                # allocator limit. Keep the completed first-pass latents.
                                memory_saving = available < need
                                torch.cuda.reset_peak_memory_stats()
                                lift_canvas = sampling_plan['upscale_target']
                                retry_upscale = False
                                upscale_failures = []
                                headroom = getattr(resident, 'host_headroom', None)
                                metrics['latent_upscale'] = dict(estimated_workspace_bytes=need,
                                    **({'host_headroom_bytes': headroom} if type(headroom) is int else {}),
                                    available_workspace_bytes=max(0, available), attempted_below_estimate=memory_saving,
                                    buffer_reuse=memory_saving, allocation_retries=0, allocation_failures=upscale_failures)
                                save(request['metrics'], metrics)
                                try:
                                    kwargs = dict(memory_saving=True) if memory_saving else {}
                                    prepared = upscaler_ahead.take() if upscaler_ahead is not None else None
                                    if prepared:
                                        kwargs['prepared'] = prepared
                                    lifted_video, lifted = upscale(latents, request.get('upscaler_checkpoint'),
                                        lift_canvas['width'], lift_canvas['height'], **kwargs)
                                except Exception as error:
                                    from .adaptive import classify_failure
                                    if classify_failure(error)['kind'] != 'gpu_oom' or (released(engine) and memory_saving):
                                        raise
                                    from .diagnostic_resources import error_details
                                    upscale_failures.append(error_details(error))
                                    retry_upscale = True
                                if retry_upscale:
                                    # Leave the failed call's traceback before retrying so
                                    # its tensors no longer occupy the allocator. Do not
                                    # sample again or change the temporal normalization.
                                    if not released(engine):
                                        if resident is not None:
                                            resident.drop('engine', 'Latent upscale allocation needs additional workspace')
                                        else:
                                            engine.close()
                                    if resident is not None:
                                        resident.make_room('latent_upscaler', need, ram_need=UPSCALER_HOST_BYTES, bounded_ram=True)
                                    import gc
                                    gc.collect()
                                    torch.cuda.empty_cache()
                                    metrics['latent_upscale'].update(buffer_reuse=True, allocation_retries=1)
                                    save(request['metrics'], metrics)
                                    lifted_video, lifted = upscale(latents, request.get('upscaler_checkpoint'),
                                        lift_canvas['width'], lift_canvas['height'], memory_saving=True)
                                latents = lifted_video
                                del lifted_video
                                latents = crop_latents(latents, sampling_plan)
                            lifted.update(stage_seconds=time.perf_counter() - tick,
                                crop=dict(sampling_plan['crop']),
                                estimated_workspace_bytes=need,
                                available_workspace_bytes=max(0, available),
                                attempted_below_estimate=memory_saving,
                                allocation_retries=len(upscale_failures),
                                allocation_failures=upscale_failures,
                                torch_peak_allocated_bytes=torch.cuda.max_memory_allocated(),
                                torch_peak_reserved_bytes=torch.cuda.max_memory_reserved(),
                                transformer_reloaded=released(engine))
                            metrics['latent_upscale'] = lifted
                            # A parked engine is reacquired too: its GPU weights come back.
                            if released(engine):
                                tick = time.perf_counter()
                                engine, _ = resident.engine(request, factory) if resident is not None else (factory(), False)
                                engine.host_desk = host_desk
                                reload_seconds = time.perf_counter() - tick
                                metrics['load_seconds'] += reload_seconds
                                metrics['load_breakdown']['two_pass_reload_seconds'] = reload_seconds
                            if artifacts:
                                # Retain the second pass's input so an out-of-memory
                                # retry starts there. A failed save only loses that.
                                try:
                                    from .decode_resume import refine_provenance, save_refine_input
                                    provenance = refine_identity = refine_provenance(request)
                                    save_refine_input({'video': latents.cpu(), 'audio': audio.cpu(), 'seed': request['seed'],
                                                       'geometry': canvas, 'refine_provenance': provenance,
                                                       **({'continuation_first': first_tail} if first_tail is not None else {})}, artifacts, torch)
                                    metrics.update(refine_checkpoint_complete=True, refine_provenance=provenance,
                                                   refine_source_attempt=request.get('resource_attempt'))
                                    # The whole first pass is kept now, and the receipt says so before its saved
                                    # steps go: a stop in between finds one or the other.
                                    save(request['metrics'], metrics)
                                    from .step_resume import discard
                                    discard(artifacts)
                                except (OSError, RuntimeError, ValueError) as error:
                                    metrics['refine_checkpoint_error'] = str(error)
                    if preview:
                        sampled = dict(first, sampling_plan=sampling_plan, sampling_passes=[dict(first)],
                                       step_seconds=list(first['step_seconds']), sample_seconds=first['sample_seconds'])
                        if not decoder_cached:
                            read_decoder_ahead()
                    else:
                        metrics['sample_stage'] = 'refine'
                        save(request['metrics'], metrics)
                        carried = resumed_progress[2] if resumed_progress is not None else []
                        def refined(receipt):
                            if carried:
                                # Steps finished before the interruption belong to the failed attempt; the
                                # pass still reports all of its steps and their seconds.
                                receipt = dict(receipt, step_seconds=carried + list(receipt['step_seconds']),
                                               sample_seconds=receipt['sample_seconds'] + sum(carried))
                            result = combine(first, receipt, lifted, sampling_plan)
                            if request.get('resume_first_pass'):
                                # This request sampled only the refinement; the
                                # reused first pass's seconds belong to its preview.
                                result.update(reused_first_pass_seconds=first['sample_seconds'],
                                              sample_seconds=result['sample_seconds'] - first['sample_seconds'])
                            return result
                        def refined_complete(video, sound, receipt):
                            sampling_complete(video, sound, refined(decode_ahead.finished(receipt)))
                        restart_seed = (request['seed'] + sampling_plan['restart_seed_offset']) % (1 << 64)
                        final_context = None
                        if continuation is not None:
                            from .continuation import load
                            final_context = load(continuation, 'final')
                        # The first pass/upscaler can leave a lower WDDM cap
                        # than the one that selected the refinement's heads.
                        # Recheck before its first allocation, not after OOM.
                        from .policy import windows_int8_refinement_heads, windows_int8_refinement_head_need
                        guard = dict(windows=metrics['device_memory'].get('windows_allocator_limit_enforced', False)
                                     and not request.get('capacity_trial', False),
                                     lora=bool(manifest.get('online_lora')))
                        head_need = windows_int8_refinement_head_need(engine.config, canvas, **guard)
                        second_compute = None
                        loosen('refine')
                        if live_budget is not None:
                            refresh_budget('refine', confirm=True)
                        if head_need is not None:
                            limit = metrics['device_memory'].get('effective_allocator_limit_bytes')
                            second_compute = windows_int8_refinement_heads(engine.config, canvas, limit, **guard)
                            if second_compute:
                                metrics['refinement_head_planning'] = dict(planned_head_chunk=4, head_chunk=2,
                                    allocator_limit_bytes=limit, head4_need_bytes=head_need)
                                save(request['metrics'], metrics)
                        refine_options = {}
                        if sampling_plan['refine_steps'] == 3:
                            if resumed_progress is not None:
                                refine_options['refine_resume'] = dict(step=resumed_progress[0], rows=resumed_progress[1])
                                metrics['refine_resume'] = dict(steps_reused=resumed_progress[0], source='progress',
                                    scope='Seconds of the reused steps belong to the failed attempt that ran them.')
                                print(json.dumps(dict(event='refine_resumed', completed_steps=sampling_plan['total_steps'] - sampling_plan['refine_steps'] + resumed_progress[0],
                                                      total=sampling_plan['total_steps'])), flush=True)
                            if artifacts:
                                def refine_checkpoint(done, rows, seconds):
                                    # A failed save only loses this retry's shortcut, never the request.
                                    nonlocal refine_identity
                                    try:
                                        from .decode_resume import refine_provenance, save_refine_progress
                                        if refine_identity is None:
                                            refine_identity = refine_provenance(request)
                                        save_refine_progress({'video': rows, 'step': done, 'step_seconds': carried + list(seconds),
                                                              'seed': restart_seed, 'geometry': canvas,
                                                              'refine_provenance': refine_identity}, artifacts, torch)
                                        metrics['refine_steps_saved'] = done
                                    except (OSError, RuntimeError, ValueError) as error:
                                        metrics['refine_progress_error'] = str(error)
                                refine_options['refine_checkpoint'] = refine_checkpoint
                        from .decode_ahead import DecodeAhead
                        decode_ahead = DecodeAhead(engine.base, resident, engine, request, decoder, pixel_head=pixel_head).start(audio)
                        if decode_ahead.loads_decoder:
                            decode_read_ahead.result.update(state='skipped', reason='Video VAE is loaded beside the second pass')
                        latents, audio, second = engine.sample(request['conditioning'], restart_seed,
                            **({'continuation': final_context} if final_context is not None else {}),
                            **refine_options,
                            **sampling_plan['second'], initial_latents=(latents, audio), refine_steps=sampling_plan['refine_steps'],
                            refine_schedule=sampling_plan.get('refine_schedule'),
                            compute_options=second_compute,
                            final_step_callback=None if decoder_cached or decode_ahead.loads_decoder else read_decoder_ahead,
                            step_callback=step_done, sampling_complete_callback=refined_complete,
                            progress_offset=sampling_plan['total_steps'] - sampling_plan['refine_steps'], progress_total=sampling_plan['total_steps'],
                            gpu_reserve_bytes=request.get('gpu_reserve_bytes', 0),
                            budget_refresh=refresh_budget if live_budget is not None else None)
                        sampled = refined(decode_ahead.finished(second))
                        metrics.pop('sample_stage', None)
                else:
                    single_context = None
                    if continuation is not None:
                        from .continuation import load
                        single_context = load(continuation, 'final')
                    # A redrawn sound is made in passes that share one file's name: those save nothing.
                    single = dict(**(steps_saved(None, region_data) if redo_latents is None else {}),
                        **({'continuation': single_context} if single_context is not None else {}),
                        frames=canvas.get('frames', 243), width=canvas.get('width', 1344), height=canvas.get('height', 768),
                        final_step_callback=None if decoder_cached else read_decoder_ahead,
                        step_callback=step_done, sampling_complete_callback=sampling_complete,
                        gpu_reserve_bytes=request.get('gpu_reserve_bytes', 0),
                        budget_refresh=refresh_budget if live_budget is not None else None)
                    if region_data is not None:
                        latents, audio, sampled = engine.sample(request['conditioning'], request['seed'],
                                                                **dict(single, video_mask=region_data))
                        if region.get('state') is not None:
                            video_state.keep(region, latents, region_data)
                    elif redo_latents is None:
                        latents, audio, sampled = engine.sample(request['conditioning'], request['seed'], **single)
                    else:
                        from . import redo_audio

                        def redo_pass(index, mask, seed, join):
                            options, passes = dict(single, video_mask=mask), len(redo_latents)
                            if passes > 1:
                                last = index == passes - 1
                                options.update(progress_offset=index * engine.steps, progress_total=passes * engine.steps,
                                    final_step_callback=single['final_step_callback'] if last else None,
                                    # The saved latents are those of the whole sound, once it is complete.
                                    sampling_complete_callback=join.checkpoint(sampling_complete) if last else None)
                            return engine.sample(request['conditioning'], seed, **options)

                        latents, audio, sampled = redo_audio.draw(redo_pass, redo_latents, redo_frames, request['seed'])
                        audio = audio.to('cuda')
            finally:
                host_desk.done()
                frame_preview.clear()
                metrics['sampling_memory'] = memory_diagnostics.close()
            metrics.update(sampled)
            plugin_in_pass.end_video()
            metrics.pop('sample_metrics_scope', None)
            base = engine.base
            if pixel_head:
                # On the CPU already; kept before the transformer goes.
                pixel_features, pixel_adapter = engine.fast.features.take(), str(engine.fast.adapter)
                pixel_large = engine.fast.features.large
            sample_finalize_phase('transformer_release')
            # A one-shot worker releases the transformer. An interactive worker
            # keeps it if live memory also covers decoding, otherwise evicts it.
            fit_decoder()
            if decode_ahead is not None:
                # Before the room is made: the decoder then counts as what it is, a resident model of this request.
                decoded_sound = decode_ahead.take(audio)
                metrics['decode_ahead'] = decode_ahead.close()
            if resident is not None:
                room_decoder()
                # A kept transformer is not closed, so the sampling passes' freed locked blocks (the residual
                # buffer, the readouts) would still sit in the allocator's cache, in the buckets the decoder's
                # own locked buffers are asked from.
                from .torch_compat import empty_host_cache
                torch.cuda.synchronize()
                empty_host_cache(torch)
            else:
                engine.close()
            metrics['transformer_released_before_decode'] = released(engine)
            from .ram import release_freed_heap
            release_freed_heap()
            # Keep the bounded file reader alive through transformer teardown.
            # Releasing DiT mappings is independent of the decoder checkpoint,
            # so both operations can run concurrently and give slow storage
            # more time to populate the reclaimable OS cache.  close() still
            # cancels promptly when a memory gate or error stops the request.
            read_ahead = decode_read_ahead.close()
            if sampled.get('decoder_prefetch'):
                read_ahead['sampling'] = dict(sampled['decoder_prefetch'])
            metrics['decoder_read_ahead'] = read_ahead
            decoder_read_ahead_closed = True
            metrics.pop('sample_finalize_phase', None)
            metrics['decode_phase'] = 'decoder_admission'
        metrics['phase'] = 'decode'
        loosen('decode')
        if live_budget is not None:
            refresh_budget('decode', confirm=True)
            if engine is not None:
                metrics['transformer_released_before_decode'] = released(engine)
        if resident is not None:
            metrics['resident_admission'] = list(resident.decisions)
        save(request['metrics'], metrics)
        foreign_decode_bytes = 0
        if resident is not None:
            from .resident_models import gpu_bytes
            foreign_decode_bytes = sum(gpu_bytes(entry['model']) for role, entry in resident.entries.items()
                                       if role not in ('video_vae', 'audio_vae'))
        torch.cuda.reset_peak_memory_stats()
        def beside_decoder(size, spared=('video_vae', 'audio_vae')):
            """Models this decode does not use leave the card until `size` bytes are free."""
            held = torch.cuda.memory_allocated()
            for role in tuple(resident.entries):
                if held - torch.cuda.memory_allocated() >= size:
                    break
                if role not in spared:
                    resident.drop(role, 'Other programs took video memory while decoding')
        decoder_way = {} if resident is None or live_budget is None else dict(give_way=beside_decoder)
        def decode_phase(name):
            metrics['decode_phase'] = name
            if resident is not None:
                metrics['resident_admission'] = list(resident.decisions)
            save(request['metrics'], metrics)
        fit_decoder()
        output_size = request.get('output_size')
        if output_size is not None:
            output_size = (output_size['width'], output_size['height'])
            metrics['output_size'] = dict(width=output_size[0], height=output_size[1])
        def keep_audio_lead_in(value):
            if value is not None:
                continuation_data['audio_lead_in'] = value
                # Older retained sampling tails predate the predecessor binding.
                continuation_data['metadata']['source_id'] = continuation['source_id']
        if pixel_features is not None:
            from .dwd_decode import pixels_to_file
            metrics.update(pixels_to_file(*pixel_features, audio, request['output'], base=base, adapter=pixel_adapter,
                                          artifacts_dir=artifacts, phase_callback=decode_phase, model_cache=resident,
                                          output_size=output_size, large=pixel_large,
                                          # Without the video decoder: this one draws no picture with it.
                                          give_way=(lambda size: beside_decoder(size, ('audio_vae',))) if decoder_way else None))
            pixel_features = None
            if artifacts:
                from .step_resume import discard
                discard(artifacts)
        elif redo_sound is not None:
            from . import redo_audio
            decode_phase('audio_decode')
            sound = redo_audio.decode_sound(audio, base, redo_frames)
            decode_phase('mp4_save')
            seconds = redo_audio.mux(redo_sound['video'], sound, request['output'])
            metrics['redo_audio'].update(samples=int(sound.shape[1]), picture_seconds=round(seconds, 3))
        elif region is not None:
            from . import region_video
            drawn = Path(request['output']).with_name(Path(request['output']).stem + '.region-drawn.mp4')
            try:
                metrics.update(decode_to_file(latents, audio, str(drawn), base=base, artifacts_dir=artifacts,
                    model_cache=resident, phase_callback=decode_phase, ram_budget_bytes=request.get('ram_budget_bytes'),
                    **decoder_way, **decoder))
                decode_phase('region_compose')
                if region.get('state') is not None:
                    metrics['region_edit'].update(video_state.put_back(drawn, region, region_clip,
                                                                       video_state.area_of(region, region_data), request['output']))
                else:
                    metrics['region_edit'].update(region_video.compose(drawn, region, region_clip, region_masks, request['output'],
                                                                       kept=region_kept))
            finally:
                drawn.unlink(missing_ok=True)
        else:
            metrics.update(decode_to_file(latents, audio, request['output'], base=base, artifacts_dir=artifacts,
                                       **({'hide_tail_frames': hide_tail_frames} if hide_tail_frames else {}),
                                       **({'output_10bit': request['output_10bit']} if request.get('output_10bit') else {}),
                                       **({'original_audio': original_audio} if original_audio is not None else {}),
                                       **({'continuation': continuation} if continuation is not None else {}),
                                       **({'audio_lead_in_callback': keep_audio_lead_in}
                                          if continuation is not None and continuation_data is not None and original_audio is None else {}),
                                       model_cache=resident, phase_callback=decode_phase, output_size=output_size,
                                       **({'decoded_sound': decoded_sound} if decoded_sound is not None else {}),
                                       ram_budget_bytes=request.get('ram_budget_bytes'), **decoder_way, **decoder))
        if continuable and continuation_data is not None:
            if continuation is not None:
                # Every continuation of a film carries its first frame on, used or not: a later
                # part may ask for it. Without one this part is saved as before.
                try:
                    from .continuation import chain_first_frame
                    frame = chain_first_frame(continuation, continuation.get('source_video'))
                    if frame is not None:
                        continuation_data['metadata']['first_frame'] = frame
                except Exception as error:
                    if isinstance(error, MemoryError) or type(error).__name__ in (
                            'OutOfMemoryError', 'CancelledError', 'InterruptProcessingException'):
                        raise
                    metrics['first_frame_kept'] = dict(saved=False, error=type(error).__name__)
                try:
                    from .continuation import chain_first_sound
                    sound = chain_first_sound(continuation, continuation.get('source_video'))
                    if sound is not None:
                        continuation_data['metadata']['first_sound'] = sound
                except Exception as error:
                    if isinstance(error, MemoryError) or type(error).__name__ in (
                            'OutOfMemoryError', 'CancelledError', 'InterruptProcessingException'):
                        raise
                    metrics['first_sound_kept'] = dict(saved=False, error=type(error).__name__)
            try:
                from .continuation_store import save_with_retry as save_continuation
                metrics['continuation_store'] = dict(save_continuation(request['output'], continuation_data), saved=True)
                if continuation is not None and 'audio_lead_in' in continuation_data:
                    from .continuation import LEAD_IN_SAMPLES
                    metrics['continuation']['audio_lead_in_samples'] = LEAD_IN_SAMPLES
            except Exception as error:
                tail_failure(error)
                if getattr(error, 'freevideo_retried', False) and isinstance(metrics.get('continuation_store'), dict):
                    metrics['continuation_store']['retried'] = True
        elif continuable:
            metrics.setdefault('continuation_store', dict(saved=False, reason='checkpoint_missing'))
        metrics.update(success=True, phase='complete')
        if resident is not None:
            from .resident_models import key
            if not resume:
                from .two_pass_metrics import sampling_workspace_peak
                # A preview's first pass is kept apart from the complete request's peak.
                resident.observe_peak('engine_preview' if request.get('preview') is True else 'engine',
                    resident.engine_peak_key(request), sampling_workspace_peak(sampled) - foreign_sample_bytes)
            if metrics.get('vae_int8') is not True:      # its room is counted, not remembered (ModelBank.decoder_room)
                ran = metrics.get('vae_resident_blocks')
                if decoder.get('offload') and type(ran) is int:
                    decoder = dict(decoder, resident_blocks=ran)
                resident.observe_peak('decode', key(dict(options=decoder, canvas=canvas)), torch.cuda.max_memory_allocated() - foreign_decode_bytes)
            # What stays loaded is written down by the resident worker, once it has settled that.
    except BaseException as error:
        original_error = error
        from .app_control import annotate
        annotate(error)
        metrics['error'] = repr(error)
        if isinstance(request.get('region_edit'), dict) and request['region_edit'].get('state') is not None:
            from .video_state import said
            said(request['region_edit'], error)
        if getattr(error, 'report', None) and type(error).__name__ in ('InvalidPixels', 'DecoderFilesDamaged'):
            metrics['decode_invalid'] = error.report
        from .adaptive import classify_failure
        metrics['failure'] = classify_failure(error)
        from .finite_steps import NotFinite
        if isinstance(error, NotFinite):
            metrics['failure']['not_finite'] = error.record
        else:
            try:
                from .step_resume import steps_kept
                metrics['steps_kept'] = steps_kept(metrics, keeping[0])
            except (KeyError, TypeError, ValueError, AttributeError):
                pass    # how many are kept is only said
        from .runtime_libraries import mismatch, diagnose
        if mismatch(error):
            metrics['failure']['runtime_libraries'] = diagnose()
        # A driver query can itself fail. Persist the original exception first.
        save(request['metrics'], metrics)
        from .encoder_memory import failure_resources
        metrics['failure'].update(failure_resources(torch, query_cuda=metrics['failure']['kind'] != 'cuda_error'))
        if isinstance(error, torch.cuda.OutOfMemoryError):
            metrics['failure'].update(kind='gpu_oom', outcome='resource_failure', retryable=True)
            metrics['failure']['device_memory'] = metrics.get('device_memory', {})
        if metrics.get('phase') == 'decode' and metrics['failure']['kind'] != 'cuda_error':
            from . import room
            metrics['decode_memory'] = room.facts()
        # Write the first failure before any cleanup CUDA call: the device may
        # no longer be readable and that secondary error is not its cause.
        if resident is not None:
            metrics['resident_admission'] = list(resident.decisions)
        save(request['metrics'], metrics)
        raise
    finally:
        watching.close()
        if resident is not None:
            resident.device_free, resident.device_reserve = None, 0
        for budget in (live_budget, loosening):
            if budget is not None:
                budget.close()
        if resident is not None:
            metrics['resident_admission'] = list(resident.decisions)
        from .adaptive import classify_failure
        if decode_read_ahead is not None and not decoder_read_ahead_closed:
            metrics['decoder_read_ahead'] = decode_read_ahead.close()
        if upscaler_ahead is not None:
            upscaler_ahead.close()
        cleanup_error = None
        failed = classify_failure(original_error or '', metrics)['kind']
        unsafe = failed == 'cuda_error'
        if decode_ahead is not None and 'decode_ahead' not in metrics:
            # Before the engine is closed and any retry: a stopped request lets go of what lies ready within a second.
            metrics['decode_ahead'] = decode_ahead.close(ran_out=failed == 'gpu_oom', touch_card=not unsafe)
        if unsafe:
            metrics['cleanup_skipped'] = 'Unsafe CUDA evidence; retain first failure and let the isolated process exit.'
        if unsafe:
            retarget.pop_all()
        else:
            try:
                retarget.close()
            except BaseException as error:
                cleanup_error = error
                metrics.setdefault('cleanup_errors', []).append(repr(error))
        if engine is not None and not unsafe and (resident is None or not metrics['success']):
            try:
                engine.close()
            except BaseException as error:
                cleanup_error = error
                metrics.setdefault('cleanup_errors', []).append(repr(error))
        metrics['work_seconds'] = time.perf_counter() - started
        unsafe = classify_failure(original_error or '', metrics)['kind'] == 'cuda_error'
        if not unsafe and torch.cuda.is_initialized():
            try:
                metrics['final_stage_peak_allocated_bytes'] = torch.cuda.max_memory_allocated()
                metrics['final_stage_peak_reserved_bytes'] = torch.cuda.max_memory_reserved()
            except BaseException as error:
                cleanup_error = cleanup_error or error
                metrics.setdefault('cleanup_errors', []).append(repr(error))
        if cleanup_error is not None and original_error is None:
            from .adaptive import classify_failure
            metrics.update(success=False, error=repr(cleanup_error), failure=classify_failure(cleanup_error))
        save(request['metrics'], metrics)
        if cleanup_error is not None and original_error is None:
            raise cleanup_error


generate = on_one_stack(generate)


if __name__ == '__main__':
    main()
