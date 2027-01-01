"""Run native generation stages with explicit sampling process lifetimes.

The controller imports no tensor runtime. Its existing parent supervises the
whole process tree and records one continuous engine log and memory observation.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import traceback

from . import macos_resume, processes, step_resume
from .locking import LOCK_ENV, runtime_lock
from .macos_compute import FLOOR_FAILURE, GiB, WORKER_FLOOR_BYTES
from .monitoring import save


def sampling_lifetime(resource):
    # New requests choose auto in macos_generate.policy. Preserve the historical
    # lifetime when replaying saved requests which predate this field.
    mode = resource.get('sampling_lifetime', 'phase')
    if mode not in ('phase', 'auto', 'request'):
        raise ValueError('Unknown native sampling lifetime: ' + str(mode))
    return mode


def read_receipt(receipt):
    try:
        observed = json.loads(receipt.read_text(encoding='utf-8'))
        if not isinstance(observed, dict):
            raise ValueError('Native stage receipt is not an object')
    except (OSError, ValueError) as error:
        # A child killed while writing its receipt must not
        # replace the original failure/cancellation with a
        # secondary JSON error in this controller.
        observed = dict(success=False, receipt_error=str(error))
    return observed


METAL_FAILURE = '[METAL] Command buffer execution failed'
# Torch's MPS allocator puts each buffer of 10 to 512 MiB into a heap of 1 GiB unless the process is above its low
# watermark, and that watermark (1.4 times Metal's recommendation) does not follow the allocator limit a stage sets.
# A few long-lived buffers then hold whole GiB, and the heap that passes the limit fails every later allocation.
# Any positive ratio below what the process holds makes each such heap the size of its buffer and returns cached
# buffers sooner. Read once when the allocator starts, so only a fresh process can take it.
EXACT_HEAPS = dict(PYTORCH_MPS_LOW_WATERMARK_RATIO='1e-6')


# A pass runs in at most this many processes that fail: as planned, with the smallest partitions, with the leanest profile;
# or, after two Metal failures in a row, with Torch attention.
SAMPLING_PROCESSES = 3


def memory_exhausted(stage, observed):
    """A sampling pass that stopped because MPS reached its allocator limit, Metal failed a command
    buffer or available RAM fell below the worker's own floor.

    A fresh process that needs less runs it again as long as there is less to need, keeping a finished
    first pass: the smallest partitions with no retained layers, then the leanest profile. Its own floor
    check and the request-level tripwire (lower than the worker's floor) still end a pass that cannot fit."""
    message = str(observed.get('error_message', ''))
    return (stage in ('first-pass', 'refinement') and observed.get('success') is False
            and ('MPS backend out of memory' in message or METAL_FAILURE in message
                 or FLOOR_FAILURE in message))


def memory_stop(error, resource):
    """What the memory of this process looked like when a sampling pass ran out of it, for the report and for the smaller
    video that is suggested; None when it stopped for something else. A number that could not be read is left out.

    `allowed_bytes`: what a pass may hold here at this moment. `missing_bytes`: how much more this one needed."""
    text = str(error)
    if 'MPS backend out of memory' in text:
        reason = 'allocation'
    elif FLOOR_FAILURE in text:
        reason = 'worker_floor'
    elif NO_ALLOWANCE in text:
        reason = 'no_allowance'
    else:
        return None
    result = dict(reason=reason, reserve_bytes=resource['reserve_bytes'])
    try:
        from .system import system_memory
        result['available_bytes'] = available = int(system_memory()['available_bytes'])
        if reason == 'allocation':
            # "(MPS allocated: 5.50 GiB, other allocations: 90.12 MiB, max allowed: 6.10 GiB). Tried to allocate 1.10 GiB"
            sizes = {name: float(number) * dict(b=1, K=2**10, M=2**20, G=2**30)[unit[0]] for name, number, unit in re.findall(
                r'(MPS allocated|other allocations|max allowed|Tried to allocate):? ([\d.]+) (bytes|KiB|MiB|GiB|KB|MB|GB)', text)}
            if len(sizes) == 4:
                result.update(allowed_bytes=int(sizes['max allowed']), requested_bytes=int(sizes['Tried to allocate']),
                              missing_bytes=max(0, int(sizes['MPS allocated'] + sizes['other allocations']
                                                       + sizes['Tried to allocate'] - sizes['max allowed'])))
        else:
            import torch
            held = int(torch.mps.driver_allocated_memory())
            result.update(held_bytes=held, allowed_bytes=max(0, held + available - resource['reserve_bytes']),
                          missing_bytes=max(0, (WORKER_FLOOR_BYTES if reason == 'worker_floor'
                                                else resource['reserve_bytes']) - available))
    except Exception:       # The pass has already failed; a number that cannot be read does not hide why.
        pass
    return result


def sampling_stop(stage, failed, returncode, waited):
    """What is known of a sampling process that memory stopped: its own numbers, or only that macOS ended it."""
    if stage not in ('first-pass', 'refinement'):
        return None
    wait = {} if waited is None else dict(waited_seconds=waited)
    if returncode in (-9, 137) and 'receipt_error' in failed:
        return dict(reason='ended_by_system', phase=stage, **wait)
    if not isinstance(failed.get('memory_stop'), dict):
        return None
    return dict(failed['memory_stop'], phase=failed.get('sampling_phase') or stage, compute=failed.get('compute'), **wait)


# The finished sampling is on disk when decoding starts, so a decode that ran out of memory is made again by itself, each
# time in a fresh process that needs less (macos_decode.tile_group_size).
DECODE_RETRIES = 2
DECODE_ROOM_BYTES = 4 * 2**30        # beyond the reserve: what four tiles together were measured to need
NO_ALLOWANCE = 'No unified-memory allowance remains'


def decode_retry(observed, returncode, earlier):
    """How the decode that just failed is made again: dict(kind, killed, smaller), or None when it is not.

    One that macOS ended (SIGKILL, no receipt) is made again only once, with the least memory: another try that takes as
    much could bring down the whole computer. `earlier` are the answers given before in this request."""
    if len(earlier) >= DECODE_RETRIES or any(row['killed'] for row in earlier):
        return None
    message = str(observed.get('error_message', ''))
    # 137: how macos_process_host, which every stage runs under on a Mac, passes a SIGKILL on.
    if returncode in (-9, 137) and 'receipt_error' in observed:
        return dict(kind='unified_memory', killed=True, smaller=DECODE_RETRIES)
    if observed.get('success') is not False or not any(text in message for text in (
            'MPS backend out of memory', METAL_FAILURE, FLOOR_FAILURE, NO_ALLOWANCE)):
        return None
    return dict(kind='metal_command_buffer' if METAL_FAILURE in message else 'unified_memory',
                killed=False, smaller=len(earlier) + 1)


def wait_for_decode_room(resource):
    """Memory the ended process or another program gives back can take a while to show as available."""
    from .system import system_memory
    deadline = time.monotonic() + SHORTFALL_WAIT_SECONDS
    while (system_memory()['available_bytes'] - resource['reserve_bytes'] < DECODE_ROOM_BYTES
            and time.monotonic() < deadline):
        time.sleep(SHORTFALL_POLL_SECONDS)


def joined_admission(engine, value):
    """Decide in the GPU worker, using its enforced cap and validated packed rows."""
    mode = sampling_lifetime(value['resources'])
    if value.get('continuation') is not None:
        # Context encoding and its VAE never share weights with sampling. Keep
        # joined residency off until its continuation workspace is calibrated.
        return dict(selected=False, mode=mode, reason='continuation-separate-stages')
    if mode == 'phase' or not value['sampling']['enabled']:
        return dict(selected=False, mode=mode, reason='separate-or-single-pass')
    task = value.get('task', 't2va')
    from .macos_runtime import conditioning_tokens, load_conditioning
    from .macos_compute import shared_sampling_plan
    if engine.policy.get('enforced') is not True:
        raise ValueError('Shared sampling requires an enforced MPS allocator policy')
    phase_tokens = None
    if task == 't2va':
        prompt, _, conditions = load_conditioning(value['conditioning'], 'cpu',
            task=task, canvas=value['canvas'])
        if conditions is not None:
            raise ValueError('Shared text sampling received unexpected media conditioning')
        prompt_rows = prompt.shape[0]
    else:
        from .geometry import geometry
        phase_tokens, prompt_rows = {}, None
        for phase, key in (('first-pass', 'first'), ('refinement', 'second')):
            canvas = geometry(**value['sampling'][key])
            prompt, _, conditions = load_conditioning(value['conditioning'], 'cpu',
                task=task, canvas=canvas, target=value['canvas'])
            if prompt_rows is not None and prompt.shape[0] != prompt_rows:
                raise ValueError('Prompt row count changed between sampling admissions')
            prompt_rows = prompt.shape[0]
            phase_tokens[phase] = conditioning_tokens(task, canvas, conditions)
            del prompt, conditions
    result = shared_sampling_plan(engine.policy['effective_allocator_limit_bytes'],
                                  value['sampling'], prompt_rows,
                                  phase_reference_tokens=phase_tokens)
    return dict(result, selected=mode == 'request' or result['eligible'], mode=mode)


def retain_joined_progress(result, observed):
    """Recover completed sampling when a joined child fails later in the request."""
    rows = observed.get('sampling_passes', [])
    expected = (result['sampling_plan']['base_steps'], result['sampling_plan']['refine_steps'])
    if (not isinstance(rows, list) or len(rows) > 2 or any(
            not isinstance(row, dict) or not isinstance(row.get('step_seconds'), list)
            or len(row['step_seconds']) != expected[index] for index, row in enumerate(rows))):
        raise ValueError('Invalid completed joined sampling report')
    result['sampling_passes'] = rows
    result['step_seconds'] = [t for row in rows for t in row['step_seconds']]
    result['load_seconds'] = observed.get('load_seconds', 0.)
    result['sample_seconds'] = observed.get('completed_work_seconds', 0.)
    result['latent_save_seconds'] = observed.get('latent_save_seconds', 0.)
    result['phase'] = observed.get('sampling_phase', result['phase'])


def first_pass_identity(value):
    """What a native first pass depends on: inputs, models, seed and sampling plan.

    Compute partitions change floating-point reduction order, not the math, so
    they are excluded, as for CUDA's retained first passes.
    """
    from .decode_resume import _digest
    from .model_folder import manifest_digest
    cache = Path(value['cache'])
    return dict(seed=value['seed'], canvas=value['canvas'], sampling=value['sampling'],
                task=value.get('task', 't2va'), base=str(Path(value['base']).resolve()),
                checkpoint=str(Path(value['checkpoint']).resolve()), cache=str(cache.resolve()),
                cache_manifest_sha256=manifest_digest(cache),
                conditioning=str(Path(value['conditioning']).resolve()),
                conditioning_sha256=_digest(value['conditioning']))


def reuse_preview(value, artifacts, result):
    """Start an upscale from its preview's first pass when it still matches. The conditioning is compared by its content,
    so a preview whose folder was moved since still does."""
    import shutil
    from .decode_resume import same_identity
    source = value['refine_from']
    receipt = json.loads(Path(source['metrics']).read_text(encoding='utf-8'))
    passes = receipt.get('sampling_passes')
    if (receipt.get('preview') is not True or not same_identity(receipt.get('first_pass_identity'), first_pass_identity(value))
            or not isinstance(passes, list) or len(passes) != 1
            or len(passes[0].get('step_seconds', [])) != value['sampling']['base_steps']):
        result['upscaled_preview'] = dict(first_pass_reused=False,
            reason='The preview no longer matches the current models or settings; its first pass was sampled again.')
        print(json.dumps(dict(event='preview_mismatch')), flush=True)
        return False
    target = artifacts / 'first-pass.pt'
    try:
        os.link(source['input'], target)
    except OSError:
        shutil.copyfile(source['input'], target)
    # The same first-pass receipt as a request that sampled it, naming its source.
    save(artifacts / 'first-pass.json', dict(sampling_plan=value['sampling'], sampling_passes=list(passes),
                                             first_pass_source='preview', preview_output=source.get('output')))
    result.update(sampling_passes=list(passes), first_pass_reused=True, first_pass_source='preview',
                  upscaled_preview=dict(first_pass_reused=True, output=source.get('output')))
    print(json.dumps(dict(event='first_pass_reused', source='preview', completed_steps=value['sampling']['base_steps'],
                          total=value['sampling']['total_steps'])), flush=True)
    return True


def run(value):
    from .macos_memory import without_taking
    output, artifacts = Path(value['output']), Path(value['artifacts'])
    sampling = value['sampling']
    path = output.with_suffix('.engine.json')
    preview = value.get('preview') is True
    geometry = value['canvas']
    if preview:
        # A preview stops after the first pass and decodes it at that canvas.
        geometry = dict(geometry, width=sampling['first']['width'], height=sampling['first']['height'])
    result = dict(success=False, device_backend='mps', phase='load', geometry=geometry,
                  sampling_plan=sampling, stages={}, sampling_passes=[])
    retained_joined = {}
    if preview:
        result['preview'] = True
    started = time.monotonic()
    def interrupted(signum, frame):
        raise KeyboardInterrupt('Native stage interrupted by signal ' + str(signum))
    previous = processes.termination_handler(interrupted)
    try:
        lifetime = sampling_lifetime(value['resources'])
        with runtime_lock() as descriptor:
            stages = ['first-pass', 'upscale', 'refinement', 'decode'] if sampling['enabled'] else ['first-pass', 'decode']
            if preview:
                stages = ['first-pass', 'decode']
            elif value.get('refine_from') and reuse_preview(value, artifacts, result):
                stages = ['upscale', 'refinement', 'decode']
            elif value.get('stopped_run') is True:
                stages = macos_resume.go_on(value, artifacts, result, stages)
            joined = sampled = False
            retry = metal_retry = avoid_mlx = exact_heaps = lean = False
            decode_retries, waited = [], {}
            for stage in stages:
                if joined and stage in ('upscale', 'refinement'):
                    continue
                result['phase'] = stage
                save(path, result)
                if stage == 'first-pass':
                    # Steps saved by an earlier request's pass must never be resumed.
                    step_resume.discard(artifacts)
                request = artifacts / (stage + '-request.json')
                receipt = artifacts / (stage + '-result.json')
                # Whether this pass itself has been run again after a failure. A second pass after a
                # joined child that failed past its first pass is already that pass's retry.
                pass_retried = stage == 'refinement' and bool(retained_joined)
                tries = int(pass_retried)       # failed processes of this pass
                while True:
                    # `lean` can outlast the upscale: a joined child that needs it failed in its second pass, which comes after.
                    sampling_pass = stage in ('first-pass', 'refinement')
                    retry_options = {'memory_retry': True} if retry and sampling_pass else {}
                    if lean and sampling_pass:
                        retry_options['lean_buffers'] = True
                    if retry_options and avoid_mlx:
                        retry_options['avoid_mlx'] = True
                    if retry_options and (exact_heaps or lean) and value.get('fast_tier') is not None:
                        # 2 GiB of the fastest mode's matrices, which the plan cannot make smaller.
                        retry_options['stream_fast_matrices'] = True
                    if stage == 'decode' and decode_retries:
                        retry_options = {'decode_smaller': decode_retries[-1]['smaller']}
                    save(request, dict(value, phase=stage, report=str(receipt), **retry_options))
                    tick = time.monotonic()
                    try:
                        # Inherit stdout/stderr: progress and errors stay in the same
                        # engine log consumed by the existing UI and report exporter.
                        processes.run([sys.executable, '-m', __name__, '--request', str(request)],
                            env=dict(os.environ, **{LOCK_ENV: str(descriptor)},
                                     # Only a sampling pass after such a retry: a decode that is made again has
                                     # its own options.
                                     **(EXACT_HEAPS if sampling_pass and lean or exact_heaps and retry_options.get('memory_retry') else {})),
                            pass_fds=(descriptor,), check=True)
                    except subprocess.CalledProcessError as error:
                        failed = read_receipt(receipt)
                        again = decode_retry(failed, error.returncode, decode_retries) if stage == 'decode' else None
                        if again:
                            decode_retries.append(again)
                            result.setdefault('memory_retries', []).append(dict(phase=stage, **again,
                                error_type=failed.get('error_type'), error_message=failed.get('error_message')
                                or 'Decoding was ended by macOS (signal 9)',
                                process_seconds=time.monotonic() - tick))
                            attempt = len(decode_retries) + 1
                            print(json.dumps(dict(event='resource_retry', retry=dict(failed_phase='decode',
                                kind=again['kind'], attempt=attempt,
                                max_attempts=attempt if again['killed'] else DECODE_RETRIES + 1,
                                reuse_first_pass=True, reuse_sampling=True))), flush=True)
                            receipt.unlink(missing_ok=True)
                            wait_for_decode_room(value['resources'])
                            continue
                        if failed.get('error_type') == 'ResumeRejected' and (artifacts / 'first-pass-step.pt').is_file():
                            # The saved step did not reach the sampler. Start the pass
                            # over without spending the retry.
                            step_resume.discard(artifacts)
                            result.setdefault('resume_rejections', []).append(failed.get('error_message'))
                            receipt.unlink(missing_ok=True)
                            continue
                        stopped = sampling_stop(stage, failed, error.returncode, waited.get(stage))
                        if stopped is not None:
                            result['memory_stop'] = stopped         # taken back below where the pass is run again
                        if not memory_exhausted(stage, failed):
                            raise
                        metal, tries = METAL_FAILURE in str(failed.get('error_message', '')), tries + 1
                        if tries >= SAMPLING_PROCESSES:
                            raise
                        value = dict(value, resources=without_taking(value['resources']))     # from here on as if nothing was taken
                        if lean:
                            # Nothing takes less memory, so a pass that ran out of it ends here. A Metal failure need not
                            # be memory: that gets its one process using Torch attention.
                            if not metal or avoid_mlx:
                                raise
                            avoid_mlx = True
                        elif not metal and (retry or (failed.get('compute') or {}).get('bounded_buffers') is True):
                            # The smallest partitions did not fit: once more with the leanest profile.
                            lean = True
                        elif retry:
                            # The smallest partitions are already in use. A Metal failure
                            # there gets one fresh process using Torch attention: a second
                            # one in a row in this pass, or the first one of a later pass
                            # (the first pass is saved, so only this pass runs again).
                            # Never after Torch, and never after a memory stop in this pass.
                            if not metal or avoid_mlx or (pass_retried and not metal_retry):
                                raise
                            avoid_mlx = True
                        # Unified memory taken by other applications can leave a
                        # sampling pass short of its plan, and Metal can fail a command
                        # buffer without naming memory. Retry it once in a fresh
                        # process with the smallest grouped-projection partitions.
                        # Keeping a saved first pass avoids changing its latents
                        # with those new partitions.
                        retry = pass_retried = True
                        metal_retry = metal
                        result.pop('memory_stop', None)
                        # A pass that already ran with those partitions would only repeat itself: what the
                        # retry can still give back is the memory the allocator holds beyond its buffers.
                        exact_heaps = exact_heaps or lean and not metal
                        rows = failed.get('sampling_passes')
                        if (stage == 'first-pass' and failed.get('joined_sampling') is True
                                and failed.get('sampling_phase') in ('upscale', 'refinement')
                                and (artifacts / 'first-pass.pt').is_file()
                                and (artifacts / 'first-pass.json').is_file()
                                and isinstance(rows, list) and len(rows) == 1
                                and isinstance(rows[0], dict) and isinstance(rows[0].get('step_seconds'), list)
                                and len(rows[0]['step_seconds']) == sampling['base_steps']):
                            retain_joined_progress(result, failed)
                            retained_joined = failed
                        result.setdefault('memory_retries', []).append(dict(phase=stage,
                            kind='metal_command_buffer' if metal else 'unified_memory',
                            attention='torch' if avoid_mlx else 'mlx',
                            error_type=failed.get('error_type'), error_message=failed.get('error_message'),
                            compute=failed.get('compute'), process_seconds=time.monotonic() - tick,
                            **(dict(memory_stop=stopped) if stopped is not None else {}),
                            **(dict(exact_heaps=True) if exact_heaps else {}), **(dict(lean_buffers=True) if lean else {})))
                        print(json.dumps(dict(event='resource_retry', retry=dict(
                            failed_phase='refinement' if stage == 'refinement' or retained_joined else 'sampling',
                            kind='metal_command_buffer' if metal else 'unified_memory',
                            attempt=tries + 1, max_attempts=tries + 1,
                            reuse_first_pass=stage == 'refinement' or bool(retained_joined)))), flush=True)
                        if stage == 'first-pass' and retained_joined:
                            break
                        receipt.unlink(missing_ok=True)
                        continue
                    finally:
                        if receipt.is_file():
                            result['stages'][stage] = dict(read_receipt(receipt),
                                                           process_seconds=time.monotonic() - tick)
                    if stage in ('first-pass', 'refinement'):
                        answered = result['stages'].get(stage) or {}
                        if answered.get('leaner') is True and not lean:
                            # The pass waited, and its smallest partitions still did not fit: it runs with the leanest
                            # profile, in a process whose allocator starts with exact heaps. Nothing has failed yet, so
                            # this is no retry.
                            lean = True
                            waited[stage] = answered.get('waited_seconds')
                            result.setdefault('leaner_passes', []).append(dict(phase=stage,
                                waited_seconds=waited[stage], compute=answered.get('compute')))
                            receipt.unlink(missing_ok=True)
                            continue
                        # A later pass's failure is not a consecutive failed retry, and it may fit with more.
                        metal_retry = lean = False
                    if stage == 'first-pass':
                        step_resume.discard(artifacts)
                    break
                if stage == 'first-pass' and retained_joined:
                    continue
                observed = result['stages'].get(stage, {})
                if observed.get('success') is not True:
                    raise RuntimeError('Native stage did not complete: ' + stage)
                if stage == 'first-pass' and observed.get('joined_sampling') is True:
                    if lifetime == 'phase':
                        raise ValueError('Separate sampling request reported a joined child')
                    if not sampling['enabled']:
                        raise ValueError('Single-pass request reported joined refinement')
                    retain_joined_progress(result, observed)
                    if len(result['sampling_passes']) != 2:
                        raise ValueError('Joined sampling omitted a requested pass')
                    result['latent_upscale'] = observed['latent_upscale']
                    result['shared_sampling_residency'] = observed['shared_sampling_residency']
                    result['sampling_admission'] = observed['sampling_admission']
                    joined = sampled = True
                elif stage in ('first-pass', 'refinement'):
                    result['sampling_passes'].append(observed['sampling'])
                    if stage == 'first-pass' and sampling['enabled']:
                        receipt = dict(sampling_plan=sampling, sampling_passes=result['sampling_passes'])
                        if preview:
                            # An upscale of this preview checks it still matches.
                            save(artifacts / 'first-pass.json', dict(receipt, preview=True, first_pass_identity=first_pass_identity(value)))
                        else:
                            # So does the same request sent again after this one stopped.
                            macos_resume.keep(artifacts, macos_resume.FIRST, value, receipt)
                    else:
                        sampled = True
                elif stage == 'upscale':
                    result['latent_upscale'] = observed['upscale']
                else:
                    for key in ('continuation', 'continuation_store', 'first_frame_kept', 'first_sound_kept',
                                'original_audio'):
                        if key in observed:
                            result[key] = observed[key]
                    result['decode'] = observed['decode']
                    result['decode_save_seconds'] = observed['work_seconds']
                if sampled and stage != 'decode':
                    macos_resume.keep(artifacts, macos_resume.SAMPLED, value, dict(sampling_plan=sampling,
                        sampling_passes=result['sampling_passes'],
                        **({'latent_upscale': result['latent_upscale']} if 'latent_upscale' in result else {})))
                # Keep completed work visible if a later stage fails or the
                # controller is interrupted. Failed/incomplete work is retained
                # separately in the stage receipt and process elapsed time.
                completed = {k: s for k, s in result['stages'].items() if s.get('success') is True}
                result.update(load_seconds=retained_joined.get('load_seconds', 0.)
                    + sum(s.get('load_seconds', 0.) for s in completed.values()),
                    sample_seconds=retained_joined.get('completed_work_seconds', 0.)
                    + sum(s['work_seconds'] for k, s in completed.items() if k != 'decode'),
                    latent_save_seconds=retained_joined.get('latent_save_seconds', 0.)
                    + sum(s.get('latent_save_seconds', 0.) for s in completed.values()),
                    step_seconds=[t for row in result['sampling_passes'] for t in row['step_seconds']])
            if (len(result['step_seconds']) != (sampling['base_steps'] if preview else sampling['total_steps']) or
                    not output.is_file() or output.stat().st_size == 0):
                raise RuntimeError('Native stages did not produce the complete requested video')
            result.update(success=True, phase='complete')
    except BaseException as error:
        observed = result['stages'].get('first-pass', {})
        if observed.get('joined_sampling') is True and observed.get('success') is not True and not retained_joined:
            try:
                retain_joined_progress(result, observed)
            except (ValueError, TypeError, KeyError) as receipt_error:
                observed['progress_receipt_error'] = str(receipt_error)
        result.update(error_type=type(error).__name__, error_message=str(error), exception=traceback.format_exc(),
                      cancelled=isinstance(error, KeyboardInterrupt))
        raise
    finally:
        processes.restore_handlers(previous)
        result['worker_seconds'] = time.monotonic() - started
        save(path, result)


def stage_compute(resource, canvas, retry=False, avoid_mlx=False, fast_mode=None, rows=None, lean=False):
    """Partitions for this sampling stage from its live unified-memory allowance.

    The supervisor's policy fixes the reserve and allocator ceiling; the stage
    process sees its own live availability, which is larger after the encoder
    or a previous stage exited. Explicit `compute_plan: False` keeps the
    reference partitions. A retry after running out of memory takes the
    smallest grouped-projection partitions; `lean` takes the leanest profile
    (macos_compute.plan). `rows` are the stage's packed rows
    (stage_rows), as request admission counts them; without them, the video rows
    and 1024 more stand for text, sound and references."""
    if resource.get('compute_plan') is False:
        return {}
    from .geometry import geometry
    from .macos_compute import fast_budget, plan
    from .system import system_memory
    from .macos_runtime import kept_bytes
    live = system_memory()
    # A request admitted with memory to take (policy ram_taken_bytes) counts what macOS can free now, which is 0 once
    # pressure is no longer normal.
    taken = live.get('take_bytes') or 0 if resource.get('ram_taken_bytes') else 0
    available = live['available_bytes'] + taken + kept_bytes() - resource['reserve_bytes']
    budget = fast_budget(int(max(1, min(resource['allocator_capacity_bytes'], available))), fast_mode)
    shape = geometry(canvas['width'], canvas['height'], frames=canvas['frames'])
    tokens = rows['total'] if rows is not None else shape['video_tokens'] + 1024
    frames = shape['latent_frames']
    result = plan(budget, tokens, frames=frames, allow_bounded=True, force_bounded=retry or lean,
                  **(dict(lean=True) if lean else {}))
    if avoid_mlx:
        result['attention_impl'] = 'torch'
    else:
        try:
            import mlx.core as mx
            mx.array([1.0])            # Fails early where Metal is unusable for MLX.
            result['attention_impl'] = 'mlx'
        except Exception:
            result['attention_impl'] = 'torch'
    result.update(fast_kernels=resource.get('fast_kernels', True), tokens=tokens, frames=frames)
    if rows is not None:
        result['packed_rows'] = rows
    return result


def stage_rows(value, canvas):
    """The packed rows of one sampling stage: the actual text rows, the generated sound and the reference rows.

    The same count as request admission and joined admission make (macos_compute.sequence_tokens with
    macos_runtime.conditioning_tokens); a reference video takes many rows at either canvas."""
    from .geometry import geometry
    from .macos_compute import sequence_tokens
    from .macos_runtime import conditioning_tokens, load_conditioning
    shape = geometry(canvas['width'], canvas['height'], frames=canvas['frames'])
    task = value.get('task', 't2va')
    # The engine's own load in this process takes what this read keeps (macos_runtime.saved_conditioning).
    prompt, _, conditions = load_conditioning(value['conditioning'], 'cpu', task=task, canvas=shape,
                                              target=value['canvas'], keep=True)
    shape.update(conditioning_tokens(task, shape, conditions))
    return sequence_tokens(shape, prompt.shape[0])


# Memory that the previous stage's process gave back can take a while to show as available, so a pass whose smallest
# partitions are estimated to need more than its whole allowance (the plan's own margin used up as well) waits this long
# for it. After that it runs with the leanest profile. The estimates choose how it runs and never end it: a pass ends only
# when an allocation really fails or the computer is about to run out of memory.
SHORTFALL_WAIT_SECONDS = 60
SHORTFALL_POLL_SECONDS = 3
MODEL_LOAD = 'Loading native MPS model'
MEMORY_WAIT = 'Waiting for free memory before the second pass'


def shortfall_bytes(compute):
    """Bytes the planned smallest partitions need beyond the pass's whole allowance; 0 when they fit or other
    partitions were planned. The estimate counts one decoded layer and the prefetch, not the plan's margin."""
    if not compute.get('bounded_buffers'):
        return 0
    from .macos_compute import LAYER_BYTES, PREFETCH_BYTES
    ahead = 0 if compute.get('prefetch') is False else PREFETCH_BYTES
    return max(0, compute['estimated_working_bytes'] + LAYER_BYTES + ahead - compute['budget_bytes'])


# A pass that already runs with the leanest profile and is still estimated not to fit leaves other programs this much
# instead of 2 GiB. The 1 GiB below which a pass stops itself is not touched.
LEAN_RESERVE_BYTES = GiB * 3 // 2


def lean_stage(resource, plan_stage):
    """(the pass's resources, its leanest plan). The reserve is lowered for this one pass, where that plan does not fit
    beside it either; one the user set, or one that is lower already, stays."""
    compute, reserve = plan_stage(resource), resource['reserve_bytes']
    if resource.get('reserve_is_set') is not False or reserve <= LEAN_RESERVE_BYTES or not shortfall_bytes(compute):
        return resource, compute
    total = (resource.get('observed') or {}).get('total_bytes')
    capacity = resource['allocator_capacity_bytes']
    # The capacity is the computer's memory less this reserve, unless the user set a limit of their own.
    given = reserve - LEAN_RESERVE_BYTES if type(total) is int and capacity == total - reserve else 0
    resource = dict(resource, reserve_bytes=LEAN_RESERVE_BYTES, allocator_capacity_bytes=capacity + given)
    return resource, plan_stage(resource)


def fitting_compute(plan_stage, phase):
    """(the pass's partitions once its smallest ones fit the live allowance, or as they are after the wait, seconds waited)."""
    compute = plan_stage()
    started = time.monotonic()
    deadline = started + SHORTFALL_WAIT_SECONDS
    waiting = bool(shortfall_bytes(compute)) and phase == 'refinement'
    if waiting:
        # The page says the second pass waits for memory, then goes back to loading once it fits.
        print(json.dumps(dict(event='model_load_phase', phase=MEMORY_WAIT)), flush=True)
    while shortfall_bytes(compute) and time.monotonic() < deadline:
        time.sleep(SHORTFALL_POLL_SECONDS)
        compute = plan_stage()
    if waiting and not shortfall_bytes(compute):
        print(json.dumps(dict(event='model_load_phase', phase=MODEL_LOAD)), flush=True)
    return compute, round(time.monotonic() - started, 1)


def worker(value):
    from .macos_bootstrap import require_native
    require_native()
    import torch
    from .macos_memory import settled
    torch.set_num_threads(2)
    resource, sampling = settled(value['resources']), value['sampling']
    artifacts, phase = Path(value['artifacts']), value['phase']
    result = dict(success=False, device_backend='mps', phase=phase)
    if phase == 'decode':
        from .macos_conditions import runtime_conditions
        result['conditions'] = [runtime_conditions()]
    started = time.monotonic()
    try:
        sampling_lifetime(resource)
        from . import continuation as chain
        from .macos_continuation import storage_failure
        hidden = chain.validate_hide_tail(value.get('hide_tail_frames', 0))
        original_audio = value.get('original_audio')
        if original_audio is not None:
            from .original_audio import verify, AudioUseError
            verify(original_audio)
            # A clip used as is continues only as a part of its own chain, and its samples set the part's length.
            if hidden or value.get('continuation') is not None and 'segment' not in original_audio:
                raise AudioUseError('audio_original_route')
            if value.get('task') not in ('ref2va_audio', 'ref2va_av'):
                raise ValueError('Original audio requires a clean audio reference layout')
            result['original_audio'] = original_audio
        continuation = value.get('continuation')
        if continuation is not None:
            chain.validate_route(task=value.get('task', 't2va'), backend='mps',
                anchor=bool(continuation.get('anchor')),
                sound=bool(continuation.get('sound')),
                # The clip used as is is not a reference, so there is no reference list to check beside it.
                media=None if original_audio is not None else dict(references=[
                    *([dict(kind='image')] if continuation.get('anchor') else []),
                    *([continuation['sound']] if continuation.get('sound') else [])]),
                two_pass=bool(sampling.get('requested')), preview=value.get('preview', False),
                refine_from=value.get('refine_from'), original_audio=original_audio is not None)
            continuation = dict(continuation, audio_context=chain.validate_audio_context(
                continuation.get('audio_context', chain.AUDIO_CONTEXT_DEFAULT)))
            if 'tail' in continuation:
                completed = artifacts / 'continuation-completed.json'
                if completed.is_file():
                    continuation = json.loads(completed.read_text(encoding='utf-8'))
                elif phase in ('first-pass', 'upscale', 'refinement'):      # the upscale comes first after a taken-over first pass
                    from .macos_vdn import activate
                    from .backends import get_backend
                    from .continuation_tail import complete
                    activate()
                    backend = get_backend('mps')
                    result['continuation_encode_policy'] = backend.configure_budget(
                        resource['allocator_capacity_bytes'], reserve_bytes=resource['reserve_bytes'])
                    manifest = json.loads((Path(value['cache']) / 'manifest.json').read_text(encoding='utf-8'))
                    continuation, result['continuation_encode'] = complete(
                        continuation, value['canvas'], manifest, sampling, device='mps')
                    save(completed, continuation)
                else:
                    raise ValueError('Continuation encoding did not complete before this stage')
            result['continuation'] = chain.summary(continuation, hide_tail_frames=hidden)
            result['audio_context'] = continuation['audio_context']
        continuable = (bool(sampling.get('enabled') or sampling.get('requested')) and not value.get('preview')
                       and (original_audio is None or 'segment' in original_audio))
        first_tail = None
        def capture_first(video):
            nonlocal first_tail
            if continuable:
                try:
                    first_tail = chain.tail(video, hide_tail_frames=hidden)
                except Exception as error:
                    storage_failure(error, result)
        if phase in ('first-pass', 'refinement'):
            from .macos_runtime import Engine
            from . import frame_preview
            # The picture goes next to the video, where the page's report link reads it.
            frame_preview.configure(Path(value['output']).parent, request_state=artifacts)
            refining = phase == 'refinement'
            if refining and not sampling['enabled']:
                raise ValueError('Refinement is absent from this sampling plan')
            initial = torch.load(artifacts / 'upscaled.pt', map_location='cpu', weights_only=True) if refining else None
            print(json.dumps(dict(event='model_load_phase', phase=MODEL_LOAD)), flush=True)
            retry = value.get('memory_retry') is True
            canvas = sampling['second' if refining else 'first']
            # A request that knows its text rows (macos_generate, after encoding) plans with its actual rows. A
            # continuation's context rows are not counted here yet: it keeps the earlier estimate.
            rows = (stage_rows(value, canvas) if value.get('text_tokens') is not None and continuation is None
                    and resource.get('compute_plan') is not False else None)
            lean = value.get('lean_buffers') is True
            # The matrices a retry of the fastest mode reads for each use are not held beside the pass.
            fast_mode = None if value.get('stream_fast_matrices') is True else value.get('fast_tier')
            def planned(resource, **options):
                return stage_compute(resource, canvas, retry=retry, avoid_mlx=value.get('avoid_mlx') is True,
                                     fast_mode=fast_mode, rows=rows, **options)
            if lean:
                resource, compute = lean_stage(resource, lambda resource: planned(resource, lean=True))
                result['reserve_bytes'] = resource['reserve_bytes']
            else:
                compute, waited = fitting_compute(lambda: planned(resource), phase)
                if shortfall_bytes(compute):
                    # Not in this process: what gives the allocator's memory back is read once, when it starts.
                    result.update(compute=compute, waited_seconds=waited, leaner=True)
                    return
            result['compute'] = compute
            if retry:
                result['memory_retry'] = True
            with Engine(value['cache'], base=value['base'], checkpoint=value['checkpoint'],
                        steps=sampling['base_steps'], budget_bytes=resource['allocator_capacity_bytes'],
                        budget_ceiling_bytes=resource['allocator_capacity_bytes'],
                        reserve_bytes=resource['reserve_bytes'], query_chunk=resource['query_chunk'],
                        ff_chunk=compute.get('ff_chunk', resource['ff_chunk']),
                        projection_chunk=resource['projection_chunk'],
                        attention_chunk=compute.get('attention_chunk', resource.get('attention_chunk')),
                        weight_decoder=resource['weight_decoder'],
                        head_chunk=compute.get('head_chunk', 4), window_batch=compute.get('window_batch', 1),
                        attention_impl=compute.get('attention_impl', 'torch'),
                        fast_kernels=compute.get('fast_kernels', False),
                        resident_bytes=compute.get('resident_bytes', 0),
                        attention_batch_bytes=compute.get('attention_batch_bytes', 1 << 29),
                        plan_compute=bool(compute), memory_retry=retry and bool(compute),
                        **(dict(lean_buffers=True) if lean and compute else {}),
                        task=value.get('task', 't2va'), canvas=value['canvas'],
                        step_cache=None if refining else value.get('step_cache'),
                        **(dict(fast_tier=value['fast_tier']) if value.get('fast_tier') is not None else {}),
                        **(dict(stream_fast_matrices=True) if value.get('stream_fast_matrices') is True else {}),
                        **(dict(adaln_task=value['task'] if original_audio is not None
                                else chain.ANCHOR_ADALN_TASK if continuation.get('anchor') else chain.ADALN_TASK)
                           if continuation is not None else {})) as engine:
                result['load_seconds'] = engine.load_seconds
                tick = time.monotonic()
                # A preview stops after the first pass; joining would also refine.
                # A memory retry keeps each pass in its own process.
                admission = (joined_admission(engine, value) if not refining and not retry and not lean
                             and value.get('preview') is not True else dict(selected=False))
                # A first pass saves each step so that a retry can continue after the last one.
                step_state = None
                if not refining and not admission['selected']:
                    try:
                        step_state = step_resume.StepState(step_resume.step_path(artifacts),
                            first_pass_identity(value), sampling['base_steps'])
                    except (OSError, KeyError, ValueError):
                        step_state = None
                result['sampling_admission'] = admission
                if admission['selected']:
                    result.update(joined_sampling=True, sampling_passes=[], latent_save_seconds=0.)
                    def changed(stage):
                        result['sampling_phase'] = stage
                        save(Path(value['report']), result)
                    def first_saved(video, audio, metrics):
                        save_started = time.monotonic()
                        capture_first(video)
                        (artifacts / 'first-pass.json').unlink(missing_ok=True)     # as below
                        torch.save(dict(video=video, audio=audio, **(
                            dict(continuation_first=first_tail) if first_tail is not None else {})), artifacts / 'first-pass.pt')
                        macos_resume.keep(artifacts, macos_resume.FIRST, value, metrics)
                        result['latent_save_seconds'] += time.monotonic() - save_started
                        result['sampling_passes'] = list(metrics['sampling_passes'])
                        result['completed_work_seconds'] = time.monotonic() - tick - result['latent_save_seconds']
                        save(Path(value['report']), result)
                    video, audio, measured = engine.generate(value['conditioning'], value['seed'],
                        width=value['canvas']['width'], height=value['canvas']['height'],
                        frames=value['canvas']['frames'], two_pass=True, refine_steps=sampling['refine_steps'],
                        reuse_weights=True, refinement_resident_bytes=admission['refinement_resident_bytes'],
                        first_pass_saved=first_saved, phase_changed=changed,
                        staged=sampling.get('staged', False), scale=sampling.get('scale', 2),
                        **(dict(made_for=sampling['made_for']) if sampling.get('made_for') is not None else {}),
                        **(dict(continuation=continuation) if continuation is not None else {}))
                    result.update(sampling_passes=measured['sampling_passes'],
                        shared_sampling_residency=measured['shared_sampling_residency'],
                        latent_upscale=measured['latent_upscale'], sampling_phase='latent-save')
                    result['work_seconds'] = time.monotonic() - tick - result['latent_save_seconds']
                    result['completed_work_seconds'] = result['work_seconds']
                else:
                    video, audio, measured = engine.sample(value['conditioning'],
                        value['seed'] + (sampling['restart_seed_offset'] if refining else 0),
                        **(dict(step_state=step_state) if step_state is not None else {}),
                        **sampling['second' if refining else 'first'],
                        **(dict(continuation=chain.load(continuation, 'final' if refining else 'first'))
                           if continuation is not None else {}),
                        progress_total=sampling['base_steps'] if value.get('preview') is True else sampling['total_steps'],
                        progress_offset=sampling['base_steps'] if refining else 0,
                        **(dict(initial_latents=(initial['video'], initial['audio']), refine_steps=sampling['refine_steps'],
                               refine_schedule=sampling.get('refine_schedule'))
                           if refining else {}))
                    if refining and not torch.equal(audio, initial['audio']):
                        raise ValueError('MPS refinement changed first-pass audio')
                    if measured.get('compute') is not None:
                        result.update(initial_compute=compute, compute=measured['compute'])
                    result.update(sampling=measured, work_seconds=time.monotonic() - tick)
                if value.get('fast_tier') is not None:
                    # The fastest mode's last-step features, already on the CPU, for the pixel head in the decode
                    # stage (another process: the transformer is released before the head loads).
                    features, grid = engine.fast.features.take()
                    tick = time.monotonic()
                    torch.save(dict(features=features, grid=list(grid), adapter=str(engine.fast.adapter),
                                    large=[list(at) for at in engine.fast.features.large]),
                               artifacts / 'pixel-features.pt')
                    result['feature_save_seconds'] = time.monotonic() - tick
                    del features
            if refining:
                first_tail = initial.get('continuation_first')
            elif not result.get('joined_sampling'):
                capture_first(video)
            name = ('first-pass.pt' if not refining and sampling['enabled']
                    and not result.get('joined_sampling') else 'latents.pt')
        elif phase == 'upscale':
            from .macos_vdn import activate
            activate()
            from .backends import get_backend
            from .macos_runtime import upscale_latents
            backend = get_backend('mps')
            result['policy'] = backend.configure_budget(resource['allocator_capacity_bytes'],
                                                        reserve_bytes=resource['reserve_bytes'])
            initial = torch.load(artifacts / 'first-pass.pt', map_location='cpu', weights_only=True)
            video, stats = upscale_latents(initial['video'], sampling, value['base'], backend)
            audio = initial['audio']
            first_tail = initial.get('continuation_first')
            if first_tail is None:
                # A preview keeps no ending of its first pass; the video made from it is gone on from like any other.
                capture_first(initial['video'])
            result.update(upscale=stats, work_seconds=stats['stage_seconds'])
            name = 'upscaled.pt'
        elif phase == 'decode' and value.get('fast_tier') is not None:
            # The fastest mode draws its pixels with the adapter's head; the video VAE is never read. No
            # continuation, preview or hidden tail reaches this mode (fast_tier.request refuses them).
            from .macos_vdn import activate
            activate()  # this process has loaded no engine: the pinned source the decode reads its frame rate from
            from .dwd_decode import pixels_to_file
            initial = torch.load(artifacts / 'latents.pt', map_location='cpu', weights_only=True)
            kept = torch.load(artifacts / 'pixel-features.pt', map_location='cpu', weights_only=True)
            tick = time.monotonic()
            result['decode'] = pixels_to_file(kept['features'], tuple(kept['grid']), initial['audio'], value['output'],
                base=value['base'], adapter=kept['adapter'], artifacts_dir=artifacts,
                output_size=value.get('output_size'), device='mps', large=kept.get('large', ()))
            del kept
            result.update(work_seconds=time.monotonic() - tick, success=True)
            return
        elif phase == 'decode':
            from .macos_decode import decode_to_file
            # A preview decodes its first pass; the upscale input stays for later.
            source = 'first-pass.pt' if value.get('preview') is True else 'latents.pt'
            initial = torch.load(artifacts / source, map_location='cpu', weights_only=True)
            tick = time.monotonic()
            data = initial.get('continuation_tail')
            def keep_audio_lead_in(lead):
                if lead is not None and data is not None:
                    data['audio_lead_in'] = lead
                    data['metadata']['source_id'] = continuation['source_id']
            result['decode'] = decode_to_file(initial['video'], initial['audio'], value['output'],
                base=value['base'], artifacts_dir=artifacts,
                budget_bytes=resource['allocator_capacity_bytes'], reserve_bytes=resource['reserve_bytes'],
                output_size=value.get('output_size'),
                **(dict(continuation=continuation) if continuation is not None else {}),
                # With a clip used as is the model's sound is never decoded, so there is no lead-in to keep.
                **(dict(audio_lead_in_callback=keep_audio_lead_in)
                   if continuation is not None and original_audio is None else {}),
                **(dict(original_audio=original_audio) if original_audio is not None else {}),
                **(dict(hide_tail_frames=hidden) if hidden else {}),
                **(dict(smaller=value['decode_smaller']) if value.get('decode_smaller') else {}))
            if original_audio is not None:
                # What was written into the file replaces what was asked for, as on CUDA.
                result['original_audio'] = result['decode']['original_audio']
            if continuable and data is not None:
                from .macos_continuation import store
                store(value['output'], data, continuation, result)
            elif continuable:
                result['continuation_store'] = dict(saved=False, reason='checkpoint_missing')
            result.update(work_seconds=time.monotonic() - tick, success=True)
            return
        else:
            raise ValueError('Unknown native generation stage: ' + str(phase))
        if not bool(video.isfinite().all()) or not bool(audio.isfinite().all()):
            raise ValueError('Native stage produced nonfinite latents')
        tick = time.monotonic()
        saved = dict(video=video, audio=audio)
        if first_tail is not None:
            if name in ('first-pass.pt', 'upscaled.pt'):
                saved['continuation_first'] = first_tail
            elif continuable:
                try:
                    manifest = json.loads((Path(value['cache']) / 'manifest.json').read_text(encoding='utf-8'))
                    saved['continuation_tail'] = chain.tail_data(first_tail, video, audio, value['canvas'],
                        sampling, manifest, continuation, hide_tail_frames=hidden)
                except Exception as error:
                    storage_failure(error, result)
        if name != 'upscaled.pt':
            # Never an earlier record beside a file half written.
            (artifacts / name).with_suffix('.json').unlink(missing_ok=True)
        torch.save(saved, artifacts / name)
        result.update(latent_save_seconds=result.get('latent_save_seconds', 0.) + time.monotonic() - tick,
                      success=True)
    except BaseException as error:
        result.update(error_type=type(error).__name__, error_message=str(error), exception=traceback.format_exc())
        stop = memory_stop(error, resource) if phase in ('first-pass', 'refinement') else None
        if stop is not None:
            result['memory_stop'] = stop
        raise
    finally:
        if phase in ('first-pass', 'refinement'):
            from . import frame_preview
            frame_preview.clear()
        if phase == 'decode':
            result['conditions'].append(runtime_conditions())
            if isinstance(result.get('decode'), dict):
                result['decode']['conditions'] = result['conditions']
        result['worker_seconds'] = time.monotonic() - started
        save(Path(value['report']), result)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request', type=Path, required=True)
    worker(json.loads(parser.parse_args().request.read_text(encoding='utf-8')))
