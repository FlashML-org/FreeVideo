"""One local FP8 request, reusing the native ComfyUI encoder in a separate child.

Use a saved profile or select placement from current available resources.
The parent imports no tensor runtime. Standalone requests use fresh workers;
ComfyUI can reuse an isolated worker and reclaim its idle models. Both paths
share the exclusive GPU-work lock and monitor the actual compute process.
"""
import argparse
import json
import os
import re
from pathlib import Path
import signal
import subprocess
import sys
import shutil
import time
from contextlib import nullcontext

from .locking import runtime_lock, LOCK_ENV
from .paths import vdn_root, comfy_root
from .monitoring import save
from .encoder_checkpoint import preflight_encoder
from .music_request import for_model
from . import tuning
from . import processes
from .system import (inference_headroom, inference_memory_sample, inference_environment, memory_sample,
                     windows, inference_pressure, inference_emergency_floor, ram_budget_is_estimate)
from .adaptive import (WorkerExit, classify_failure, local_identity, history_path,
                       attempt_geometry, execute_attempts, complete_observation, benchmark_allocator_limit)
from .resource_history import attach, settle, usable as usable_history


# A worker that exits after a CUDA error normally does so at once. One whose
# driver teardown never returns would otherwise hold the request forever, so
# the controller ends a worker that recorded this failure and is still running.
FAILED_WORKER_GRACE_SECONDS = 20.
# One that recorded success has written every file and only has to return; it is ended after this long too.
FINISHED_WORKER_GRACE_SECONDS = 90.      # a kept worker gives memory back first


class FailureReceipt:
    """Whether the worker's metrics file records a request ended by a CUDA error, or (`made`) one that succeeded."""
    made = False

    def __init__(self, command, path=None):
        self.path = self.stamp = None
        self.found = False
        self.since = time.time_ns()  # A receipt left by an earlier request is not this worker's.
        try:
            request = json.loads(Path(command[command.index('--request') + 1]).read_text(encoding='utf-8'))
            self.path = Path(request['metrics']) if request.get('metrics') else path and Path(path)
        except (ValueError, IndexError, KeyError, OSError, TypeError):
            pass
        try:
            found = self.path and self.path.stat()
            self.stamp = found and (found.st_mtime_ns, found.st_size)     # also where the clock was set back since
        except OSError:
            pass

    def recorded(self):
        if self.path is None or self.found:
            return self.found
        try:
            status = self.path.stat()
            stamp = (status.st_mtime_ns, status.st_size)
            if stamp == self.stamp or status.st_mtime_ns < self.since:
                return False
            metrics = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return False  # Unreadable or half written: read again at the next poll.
        self.stamp = stamp
        self.made = isinstance(metrics, dict) and metrics.get('success') is True
        failure = metrics.get('failure') if isinstance(metrics, dict) else None
        self.found = (isinstance(failure, dict) and metrics.get('success') is False
                      and failure.get('kind') == 'cuda_error')
        return self.found


# The FreeVideo process that started this request (the ComfyUI bridge sets it): the rest of its process tree is
# FreeVideo's own other work, which the GPU monitor counts apart from other programs.
HOST_PID_ENV = 'FREEVIDEO_HOST_PID'


def host_pid(env):
    """The starting FreeVideo process from the request's environment, or None when it is not one of ours."""
    try:
        value = int((env or {}).get(HOST_PID_ENV) or os.environ.get(HOST_PID_ENV) or 0)
    except (TypeError, ValueError):
        return None
    return value if value > 0 and value != os.getpid() else None


# How long a reading of all of a worker's mappings serves the watch over its memory (ram.ProcessMemory.sample). With a whole
# model locked in memory one reading takes a sixth of a second of the processor, and the watch looks twice a second.
PSS_REUSE_SECONDS = 5.
# The most by which the peak that is kept may fall short of memory a worker held between two readings: an estimate that much
# over the peak is read at once. Later placements spend what the peak left free (tuning.py), down to a quarter of a GiB.
PEAK_SHORTFALL_BYTES = 64 * 2**20


def child(command, env, descriptor, log, *, ram_budget_bytes=None, gpu=None, on_start=None,
          minimum_available_bytes=None, ram_budget_is_estimate=False, paging_guard=None, metrics=None, host_grace=None):
    """host_grace: a host_give.Grace where the worker may give locked memory back before a limit that was set by hand stops it.
    metrics: where this worker writes how it ended, when its request does not say so itself.
    paging_guard: a paging_guard.PagingGuard for a run of the memory fallback, fed this worker's step events and
    the host's paging readings; it writes one paging_slow line when paging slows a step, and stops the run (PagingStop)
    when paging keeps it slow enough to take more than twice its time."""
    from .ram import ProcessMemory
    memory = ProcessMemory(pss_reuse_seconds=PSS_REUSE_SECONDS) if ram_budget_bytes is not None else None
    telemetry = {}
    monitor = None
    from .exit_diagnostics import exit_reading, memory_sample
    # A worker that the system ends cannot report its own memory: this process reads it.
    telemetry['memory_at_start'] = memory_sample()
    telemetry['asked_at'] = time.time()     # with the worker's own marks: how long it took to start (start_times)
    if paging_guard is not None:
        from .host_pressure import sample as host_pressure
        from .paging_guard import PagingStop, StepEvents
        step_events = StepEvents(log)
    with log.open('w', encoding='utf-8') as stream:
        from .resident_process import ENV, RemoteProcess, SessionRestarted
        module = command[command.index('-m')+1] if '-m' in command else None
        # Before the worker starts: one that ends at once has written its receipt by the time the calls below return.
        receipt = FailureReceipt(command, metrics)
        process = None
        if env.get(ENV) and module in ('freevideo_engine.worker', 'freevideo_engine.encode_worker'):
            try:
                process = RemoteProcess(env[ENV], command, env, descriptor, log)
            except SessionRestarted as error:
                env = dict(env)
                env.pop(ENV, None)
                os.environ.pop(ENV, None)
                print(json.dumps({'event': 'resident_session_restart', 'reason': str(error)}), flush=True)
        if process is None:
            process = processes.popen(command, env=env, stdout=stream, stderr=subprocess.STDOUT,
                                       pass_fds=(descriptor,), start_new_session=True)
        pending_error = None
        try:
            from .engine_exit import oom_baseline
            oom_before = oom_baseline(process.pid)
        except Exception:
            oom_before = None
        failed_since = made_since = None
        ended = False
        try:
            if on_start:
                on_start(process.pid)
            if gpu:
                from .monitoring import Monitor
                try:
                    monitor = Monitor(log.with_suffix('.gpu.csv'), device=gpu, pid=process.pid, host=host_pid(env)).start()
                except (OSError, RuntimeError, AttributeError) as error:
                    # The driver's management library (NVML) does not start, as after a driver update without a restart.
                    # It only measures: the card itself may work, so the run goes on without the card's readings.
                    telemetry['gpu_monitor_error'] = str(error)[:200]
                    print(json.dumps({'event': 'gpu_monitor_off', 'reason': telemetry['gpu_monitor_error']}), flush=True)
            # Progressive residency takes up to this much beyond the planned budget while it samples
            # (progressive.target_bytes); the worker's pinned planes are that memory, not an overrun.
            from .progressive import target_bytes
            taking = target_bytes() if ram_budget_bytes is not None else 0
            def pressed(sample):
                # A callable gives a floor that follows the worker's stage (the Mac engine child).
                floor = minimum_available_bytes() if callable(minimum_available_bytes) else minimum_available_bytes
                return inference_pressure(sample, ram_budget_bytes + taking if taking else ram_budget_bytes,
                                          floor, budget_is_estimate=ram_budget_is_estimate)
            while process.poll() is None:
                if memory:
                    sample = memory.sample(process.pid)
                    telemetry.setdefault('ram_start', sample)
                    telemetry['ram_last'] = sample
                    pressure = pressed(sample)
                    # Two peaks are kept, of all of the worker's pages and without the file pages the system can take back.
                    # Mapped model files make the first one high early on; placements go by the second.
                    if sample.get('pss_estimated') and (pressure['reasons'] or any(
                            sample.get(name) is not None and sample[name] > peak + PEAK_SHORTFALL_BYTES for name, peak in
                            (('guard_bytes', memory.peak_pss), ('inference_guard_bytes', memory.peak_inference_pss)))):
                        # Said, stopped for and kept as the peak: a reading, never an estimate.
                        telemetry['ram_last'] = sample = memory.sample(process.pid, pss_reuse_seconds=0.)
                        pressure = pressed(sample)
                    telemetry['ram_guard'] = pressure
                    if pressure['reasons'] and not pressure['enforced_reasons']:
                        # Keep the first crossing even when later samples return
                        # below the estimate. Let the OS reclaim/page memory; do
                        # not trim another application's working set or alter its
                        # pagefile settings. One event per worker, not per sample.
                        if 'ram_budget_warning' not in telemetry:
                            telemetry['ram_budget_warning'] = dict(pressure)
                            print(json.dumps(dict(event='ram_budget_warning', **pressure)), flush=True)
                    graced = host_grace is not None and bool(pressure['enforced_reasons']) and host_grace.allows(pressure)
                    if host_grace is not None:
                        if not pressure['enforced_reasons']:
                            host_grace.within()
                        if host_grace.rows:
                            telemetry['host_given'] = host_grace.rows
                    if pressure['enforced_reasons'] and not graced:
                        detail = ''
                        if pressure.get('commit_available_bytes') is not None:
                            if pressure.get('physical_available_bytes') is not None:
                                detail = ' Physical RAM available %.2f GiB;' % (pressure['physical_available_bytes']/2**30)
                            detail += ' Windows commit headroom %.3f GiB.' % (pressure['commit_available_bytes']/2**30)
                            if pressure['commit_available_bytes'] <= pressure['emergency_floor_bytes']:
                                detail += ' Windows commit headroom exhausted; this is separate from physical RAM usage.'
                        raise MemoryError(('RAM guard: %s. Working RAM %.2f GiB / budget %.2f GiB; '
                            'available physical/commit headroom %.2f GiB / emergency floor %.3f GiB.' %
                            (', '.join(pressure['enforced_reasons']), pressure['working_bytes']/2**30,
                             pressure['budget_bytes']/2**30, pressure['available_bytes']/2**30,
                             pressure['emergency_floor_bytes']/2**30)) + detail)
                if paging_guard is not None:
                    reading = dict(host_pressure())
                    if memory:
                        reading['headroom_bytes'] = inference_headroom(sample)
                    paging_guard.pressure(reading)
                    for event in step_events():
                        verdict = paging_guard.step(event)
                        telemetry['paging_guard'] = paging_guard.result()
                        if verdict is not None and verdict['action'] == 'warn':
                            # Slower and paging, not yet enough to stop: one line in the log, the run goes on.
                            print(json.dumps(dict(verdict, event='paging_slow')), flush=True)
                        elif verdict is not None:
                            print(json.dumps(dict(verdict, event='paging_stop')), flush=True)
                            raise PagingStop(verdict)
                if receipt.recorded():
                    failed_since = time.monotonic() if failed_since is None else failed_since
                    if time.monotonic() - failed_since >= FAILED_WORKER_GRACE_SECONDS:
                        telemetry['worker_unresponsive_after_failure_seconds'] = time.monotonic() - failed_since
                        telemetry['worker_exit'] = dict(exit_reading(None), memory=memory_sample())
                        print(json.dumps({'event': 'worker_ended_after_failure',
                                          'seconds': telemetry['worker_unresponsive_after_failure_seconds']}), flush=True)
                        raise WorkerExit(None, log)
                elif receipt.made:
                    made_since = time.monotonic() if made_since is None else made_since
                    waited = time.monotonic() - made_since
                    if waited >= FINISHED_WORKER_GRACE_SECONDS:
                        telemetry['worker_unresponsive_after_success_seconds'] = waited
                        print(json.dumps({'event': 'worker_ended_after_success', 'seconds': waited}), flush=True)
                        try:
                            processes.stop(process)
                        except Exception as error:   # noqa: BLE001 - its files are complete either way
                            telemetry['worker_stop_error'] = repr(error)
                        if module != 'freevideo_engine.worker' and not processes.gone(process):
                            raise WorkerExit(None, log)      # the next stage needs the card it still holds
                        ended = True
                        break
                try:
                    process.wait(timeout=.5)
                except subprocess.TimeoutExpired:
                    pass
            code = 0 if ended else process.returncode
            if code:
                telemetry['worker_exit'] = dict(exit_reading(code), memory=memory_sample())
                kills = None
                try:
                    from .engine_exit import oom_since
                    kills, scope = oom_since(oom_before)
                    if kills is not None:
                        telemetry['worker_exit'].update(oom_kills_since_start=kills, oom_scope=scope)
                except Exception:
                    pass
                raise WorkerExit(code, log, oom_kills=kills)
        except BaseException as error:
            pending_error = error
            try:
                processes.stop(process)
            except BaseException as stop_error:
                # A stop timeout is not a controlled timeout. The worker may
                # still own CUDA; never convert this into an ordinary retry.
                # A worker observed gone afterwards owns nothing, whatever the
                # signal call reported while it was exiting.
                if not processes.gone(process):
                    error.worker_stop_confirmed = False
                    error.worker_stop_error = repr(stop_error)
            error.telemetry = telemetry
            raise
        finally:
            if host_grace is not None:
                host_grace.close()
            cleanup_errors = []
            for name, observed, suffix in (('ram', memory, '.memory.json'), ('gpu', monitor, '.gpu.json')):
                if observed is not None:
                    try:
                        telemetry[name] = observed.result() if name == 'ram' else observed.stop()
                        save(log.with_suffix(suffix), telemetry[name])
                    except BaseException as error:
                        cleanup_errors.append(error)
            if cleanup_errors:
                if pending_error is None:
                    raise cleanup_errors[0]
                pending_error.cleanup_errors = [repr(error) for error in cleanup_errors]
    return telemetry


def main():
    from .cli import main as cli
    sys.argv.insert(1, 'generate')
    cli()


def suggest_alternatives(error, hardware, options):
    """Name smaller requests this machine can run now, or the free VRAM this one needs, when a smaller one can help.

    VRAM and RAM alike: what a request holds in system memory grows with its size and length too. Each one is planned
    in full, so a machine with room for none of them is offered none.

    A request with a new prompt is first planned for its text encoder, which
    already applies the video stage's VRAM floor, so that is where most
    refusals happen. Suggestions are planned for the video stage either way.
    """
    short = error.details.get('insufficient')
    if not short or not options.get('canvas'):
        return
    from .policy import (describe_alternatives, describe_free_vram, feasible_alternatives, free_vram_needed,
                         starts_with_automatic_reserve)
    try:
        rows = feasible_alternatives(hardware, options['canvas'],
                                     **{key: value for key, value in options.items() if key not in ('canvas', 'stage')})
    except Exception:  # A suggestion is advisory; the refusal stands as planned.
        rows = []
    if rows:
        error.details['alternatives'] = rows
        error.args = (str(error) + '\n' + describe_alternatives(rows),)
    # A reserve the user set, which alone keeps the request out, has its own line in the refusal. The refusal compares only
    # the floor of its first check, which a longer video does not raise: the line stays only where the whole request starts.
    if ('gpu_budget_with_automatic_reserve_bytes' in error.details
            and not starts_with_automatic_reserve(hardware, **options)):
        error.withdraw_automatic_reserve()
    if short != ['gpu'] or 'gpu_budget_with_automatic_reserve_bytes' in error.details:
        return
    try:
        needed, advice = free_vram_needed(hardware, **options), ''
        # A card too small only because of the Reserved VRAM the user set is not a small card.
        if not needed and options.get('gpu_reserve_gib') is not None:
            needed = free_vram_needed(hardware, **dict(options, gpu_reserve_gib=None))
            advice = ' Set Reserved VRAM to automatic as well.' if needed else ''
        if not needed:
            needed = free_vram_needed(hardware, larger_card=True, **options)
            if options.get('gpu_reserve_gib') is not None:
                # The reserve the user set is not the request's: the smaller card that does without it is named.
                automatic = free_vram_needed(hardware, larger_card=True, **dict(options, gpu_reserve_gib=None))
                if automatic and (not needed or automatic < needed):
                    needed, advice = automatic, ' Set Reserved VRAM to automatic as well.'
        line = needed and describe_free_vram(hardware, needed) + advice
    except Exception:
        return
    if line:
        error.state_free_vram_needed(needed)
        error.args = (str(error) + '\n' + line,)


def paging_alternatives(canvas, selected):
    """For a run stopped by paging, or one that ran out of the card's memory: the smaller requests the planner admits on
    this machine now without paging other programs out (policy_fallback held), as a refusal names them. Advisory: []
    when unknown."""
    from .hardware import detect
    from .policy import feasible_alternatives
    from .policy_fallback import held
    try:
        engine, policy = selected.get('engine') or {}, selected.get('policy') or {}
        options = dict(available_backends=set(str(engine.get('attention') or 'sage2').split('/')),
                       precision='int8' if engine.get('linear_compute') == 'int8' else 'fp8',
                       lora_max_block_bytes=policy.get('lora_max_block_bytes', 0),
                       lora_root_bytes=policy.get('lora_root_bytes', 0),
                       weight_change_bytes=policy.get('weight_change_bytes', 0),
                       full_attention=policy.get('full_attention', False))
        with held():
            return feasible_alternatives(detect(), canvas, **options)
    except Exception:  # A suggestion is advisory; the stop stands as it is.
        return []


def ran_out(report, canvas, selected):
    """The error of a request that was tried below the planner's estimates and ran out of the card's memory in every
    placement (CardRanOut), or None: another failure, a request the planner admitted, or nothing smaller to name."""
    from .policy import CardRanOut
    last = (report.get('resource_attempts') or [{}])[-1].get('failure') or {}
    name, trial = dict(gpu_oom=('gpu', 'capacity_trial'), ram_pressure=('ram', 'host_trial')).get(last.get('kind'), (None, None))
    if name is None or not (selected.get('policy') or {}).get(trial):
        return None
    rows = paging_alternatives(canvas, selected)
    return CardRanOut(rows, name) if rows or name == 'ram' else None


def host_trial(profile):
    """Whether this plan is tried below the planner's estimate of system memory."""
    return bool((profile.get('policy') or {}).get('host_trial'))


def low_memory_mode(engine):
    """The placements that trade speed for a smaller GPU working set, if this plan uses them."""
    if engine.get('residual_offload') or engine.get('attention_cpu_outputs'):
        return dict(staging=bool(engine.get('residual_offload')), host_outputs=bool(engine.get('attention_cpu_outputs')))
    return None


# After the idle worker exits, the driver hands its video memory back a moment
# later, and a fresh measurement taken at once can still count it as used.
GPU_RETURN_SLACK = 512 * 2**20
GPU_RETURN_RISE = 64 * 2**20
GPU_RETURN_PATIENCE = 3.0
GPU_RETURN_LIMIT = 20.0


def await_released_gpu(raw, expected_free, detect, *, clock=time.monotonic, pause=time.sleep):
    """Measure again until the video memory the released worker held is free.

    Gives up when the free amount has stopped rising for GPU_RETURN_PATIENCE
    seconds (something else holds the memory) or after GPU_RETURN_LIMIT, and
    returns the latest measurement either way, so a card that never recovers
    is planned from what it really has. Nothing waits when it is already back.
    """
    target = expected_free - GPU_RETURN_SLACK
    first = clock()
    best, rose, polls = raw.vram_free, first, 0
    while raw.vram_free < target:
        now = clock()
        if now - rose >= GPU_RETURN_PATIENCE or now - first >= GPU_RETURN_LIMIT:
            break
        pause(.25)
        raw = detect()
        polls += 1
        if raw.vram_free > best + GPU_RETURN_RISE:
            best, rose = raw.vram_free, clock()
    return raw, dict(polls=polls, seconds=clock() - first, expected_free_bytes=expected_free,
                     free_bytes=raw.vram_free, recovered=raw.vram_free >= target)


def planned_canvas(args, canvas):
    """The request as the planner is asked about it: its size and length with what its options change."""
    asked = dict(canvas)
    if getattr(args, 'task', None):
        asked['task'] = args.task
    if getattr(args, 'fast_mode', None) is not None:
        # The planner puts the pixel head where the VAE decode was and counts two steps.
        from .fast_tier import STEPS
        asked.update(fast_mode=args.fast_mode, steps=STEPS)
    if getattr(args, 'step_cache', None):
        # The planner keeps the first-block cache only where it fits.
        asked['step_cache'] = args.step_cache
    return asked


def note_card_room(row, hardware, state, environment):
    """Puts card_room_beside into `row` while the plan is made: a reading takes some 20 ms, and nothing waits for it.
    Returns the thread."""
    import threading
    row['card_room'] = {}       # its place: a report written meanwhile meets a dictionary that does not grow

    def note():
        row['card_room'] = card_room_beside(hardware, state, environment)
    thread = threading.Thread(target=note, name='freevideo-card-room', daemon=True)
    thread.start()
    return thread


def card_room_beside(hardware, state, environment):
    """The one reading of the card (card_room.py) beside the figure the video is planned from; {} without it."""
    try:
        from dataclasses import replace
        from . import card_room
        held, page = card_room.told(environment)
        if page is None or not hardware.gpu_uuid:
            return {}
        models = (state or {}).get('reclaimable_gpu_bytes')
        held = [replace(holder, models=models) if holder.name == 'video' and type(models) is int else holder for holder in held]
        return card_room.beside(card_room.read(hardware.gpu_uuid, held, page=page), 'video', hardware.vram_free)
    except Exception:  # It decides nothing: a card that cannot be read this way is planned as before.
        return {}


def empty_idle_worker(environment, descriptor, keep_worker):
    """FreeVideo's own idle models give back their memory: the worker is emptied and stays (`keep_worker`), or ends."""
    from .resident_process import release_idle_cache, SessionRestarted
    lease_scope = runtime_lock() if descriptor is None else nullcontext(descriptor)
    with lease_scope as lease:
        try:
            return release_idle_cache(environment, lease, trim=keep_worker)
        except SessionRestarted:
            return dict(released=True, reason='Old worker already confirmed stopped')


def forget_worker(environment):
    from .resident_process import ENV
    environment.pop(ENV, None)
    os.environ.pop(ENV, None)


def read_beside_own_models(detect, environment, descriptor, asked=None):
    """(the hardware, what became of FreeVideo's own idle models for it: None, 'emptied' or 'stopped').

    Reading the card takes a CUDA context, a few hundred MB there. Models that FreeVideo itself keeps ready may fill a small card to
    the last of it: then they go, first out of the worker and then with it, and the card is read once more after each. Any other
    failure, and one with nothing of ours on the card, is raised as it is."""
    from .resident_process import ENV, status
    try:
        return detect(), None
    except RuntimeError as error:
        if not getattr(error, 'torch_probe_failed', False) or not environment.get(ENV):
            raise
        try:
            state = asked() if asked is not None else status(environment)
        except (OSError, RuntimeError, ValueError):
            raise error from None
        held = (state or {}).get('reclaimable_gpu_bytes')
        if not state or not state.get('idle') or type(held) is not int or held <= 0:
            raise
        failed = error
    for keep_worker in (True, False) if sys.platform.startswith('linux') else (False,):
        print(json.dumps(dict(event='release_idle_cache', trim=keep_worker,
            reason='The card could not be read beside the cached models; releasing them and reading it again')), flush=True)
        try:
            stopped = empty_idle_worker(environment, descriptor, keep_worker).get('released') is not False
        except (OSError, RuntimeError) as error:
            raise failed from error
        if stopped:
            forget_worker(environment)
        try:
            return detect(), 'stopped' if stopped else 'emptied'
        except RuntimeError as error:
            failed = error
            if stopped:
                break
    raise failed


def automatic_profile(args, canvas, *, stage, evidence, descriptor=None, environment=None):
    """Plan with idle-cache accounting; reclaim once if it prevents admission."""
    from .hardware import detect
    from .policy import choose, choose_or_try, ResourceBudgetError
    from .kernel_capabilities import available_backends
    from .resident_process import credit, status_meanwhile, ENV
    environment = os.environ if environment is None else environment
    released = None
    # A kept worker is first emptied and stays (Linux); the next pass measures again and only a worker that is still
    # in the way is stopped, as before. A pass for each: the first after nothing, one after the trim, one after the exit.
    trimmed = False
    for attempt in range(3):
        # The idle worker answers while the card is read: each takes about 0.2 s and neither waits for the other. After it
        # was told to let go of something, it is asked once the memory is back, as the card is.
        asked = dict(asked=status_meanwhile(environment)) if attempt == 0 and environment.get(ENV) else {}
        raw, own_models = read_beside_own_models(detect, environment, descriptor, **asked)
        if own_models:
            asked, trimmed = {}, own_models == 'emptied'
        if released is not None:
            released_row, expected_free = released
            raw, released_row['recovery']['gpu_return'] = await_released_gpu(raw, expected_free, detect)
        encoding_stage = stage == 'before-encoding' and bool(getattr(args, 'prompt_file', None))
        hardware, state = credit(raw, environment, reuse_encoder=encoding_stage, keep_worker=trimmed, **asked)
        row = dict(stage=stage, raw=raw.to_dict(), adjusted=hardware.to_dict(), idle_cache=state)
        if own_models:
            row['read_after_models'] = own_models
        if stage == 'before-encoding' and not evidence:     # once a video
            note_card_room(row, hardware, state, environment)
        release_first = False
        from .system import system_memory
        try:
            row['system_memory'] = system_memory()
        except (OSError, RuntimeError):
            pass
        from .host_pressure import sample as host_pressure
        pressure = host_pressure()
        # RAM in use by everything, this process tree included: with the own-memory figures a report already keeps
        # (resource_attempts, idle_cache.memory) it gives what other programs held. Own memory is not read here, since
        # that walks the process tree and an admitted request does not pay for it.
        memory = row.get('system_memory') or {}
        if type(memory.get('physical_available_bytes')) is int and type(memory.get('total_bytes')) is int:
            pressure['in_use_bytes'] = max(0, memory['total_bytes'] - memory['physical_available_bytes'])
        if pressure:
            row['host_pressure'] = pressure
        evidence.append(row)
        try:
            # What this machine has demonstrably held, for the weight cache
            # only. None on a first run, which leaves the plan unchanged.
            from .adaptive import demonstrated_local_ram
            options = {key: getattr(args, key) for key in
                ('vram_gib', 'ram_gib', 'attention', 'gpu_reserve_gib', 'ram_reserve_gib')}
            # The Performance slider: below full speed the budgets are the full-speed free memory times p.
            from .performance import budget_caps, read as performance_read
            performance = performance_read()
            if performance < 100:
                options['vram_gib'], options['ram_gib'] = budget_caps(performance, hardware, options['vram_gib'],
                                                                      options['ram_gib'])
                row['performance'] = performance
            planning_canvas = planned_canvas(args, canvas)
            kernels = {}
            try:
                offered = available_backends(hardware, probe_missing=False, evidence=kernels)
            except RuntimeError as error:
                from .failure_details import with_kernel_check_lines
                from .kernel_capabilities import asked_again
                offered = None
                if stage == 'before-encoding':
                    # A request that is stopped now ends the check with it, which has the card: the handler of the request comes later.
                    def interrupted(signum, frame):
                        raise KeyboardInterrupt(f'Request interrupted by signal {signum}')
                    previous = processes.termination_handler(interrupted)
                    try:
                        offered = asked_again(hardware, kernels, descriptor)
                    finally:
                        for number, handler in previous.items():
                            signal.signal(number, handler)
                if offered is None:
                    raise with_kernel_check_lines(error, hardware) from None
                kernels['checked_again'] = True
            row['attention_backends'] = dict(kernels, offered=sorted(offered))
            options.update(available_backends=offered, canvas=planning_canvas,
                demonstrated_ram_bytes=demonstrated_local_ram(hardware, args, canvas))
            cache = getattr(args, 'cache', None)
            if cache is not None and (Path(cache) / 'manifest.json').is_file():
                manifest = json.loads((Path(cache) / 'manifest.json').read_text(encoding='utf-8'))
                options['precision'] = 'int8' if manifest.get('precision') == 'int8' else 'fp8'
                from .base_model import describe
                options['full_attention'] = describe(manifest)['attention'] == 'full'
            if getattr(args, '_lora_max_block_bytes', 0):
                options['lora_max_block_bytes'] = args._lora_max_block_bytes
            if getattr(args, '_lora_root_bytes', 0):
                options['lora_root_bytes'] = args._lora_root_bytes
            if getattr(args, 'weight_delta', None):
                from .weight_delta import host_bytes
                options['weight_change_bytes'] = host_bytes(args.weight_delta[0])
            if encoding_stage:
                options['stage'] = 'encoding'
            # While FreeVideo's own idle models can still be released below, a refusal goes there first; the slower
            # memory fallback (policy_fallback) is for the measurement after that, or where nothing can be released.
            from .policy_fallback import held
            own_first = bool(state and environment.get(ENV) and not (attempt and not trimmed))

            def released_all(refusal):      # FreeVideo's own idle models go first; what they cannot make room for is tried
                nonlocal release_first
                details, idle = refusal.details, bool(state and environment.get(ENV))
                if 'ram' in details['insufficient']:
                    # Always, and a worker that was only emptied is stopped too: it still holds system memory.
                    release_first = idle and args.ram_gib is None and not (attempt and not trimmed)
                    return not release_first
                return (attempt or not idle or
                        details['gpu_capacity_bytes'] - details['gpu_reserve_bytes'] < details['gpu_minimum_bytes'])

            def plan(hardware, **asked):
                # The Performance slider's share is an estimate as well: only a limit someone set holds a trial back.
                return choose(hardware, **(dict(asked, ram_gib=args.ram_gib) if asked.get('allow_host_trial') else asked))
            with held() if own_first else nullcontext():
                selected, refusal = choose_or_try(hardware, may_try=released_all, planner=plan, **options)
            if refusal is not None:
                details = refusal.details
                if getattr(selected, 'capacity_trial', False) or 'gpu' in details['insufficient']:
                    budget = details['gpu_available_bytes'] - details['gpu_reserve_bytes']
                    row.update(capacity_trial=True, capacity_gap=(max(0., (details['gpu_minimum_bytes'] - budget) / budget)
                                                                  if budget > 0 else float('inf')))
                if getattr(selected, 'host_trial', False):
                    row['host_trial'] = True
                row['resource_error'] = details
            row['status'] = 'admitted'
            profile = selected.legacy_profile()
            if row.get('capacity_trial') and row.get('capacity_gap') is not None:
                profile.setdefault('policy', {})['capacity_gap'] = round(row['capacity_gap'], 3)
            if 'steps' in canvas:
                profile['engine']['steps'] = canvas['steps']
                profile['policy']['engine']['steps'] = canvas['steps']
            row['budget_bytes'] = dict(gpu=profile['gpu_budget_gb']*1e9, ram=profile['inference_ram_budget_gb']*1e9)
            row['reserve_bytes'] = dict(gpu=profile.get('policy', {}).get('gpu_system_reserve_bytes'),
                                        ram=profile.get('policy', {}).get('ram_system_reserve_bytes'))
            # Encoding is finished. Do not keep its process if its retained
            # working set already leaves less than the model loader's existing
            # 2 GiB increment inside the new whole-process RAM budget. Release
            # under the lease, then actually measure recovered commit/physical
            # capacity; never invent commit credit for GPU or mapped weights.
            memory = (state.get('memory') or {}) if state else {}
            used = memory.get('guard_bytes')
            mapped = memory.get('reclaimable_mapped_bytes')
            commit = memory.get('system_commit_available_bytes')
            # A read-only text-encoder checkpoint is cheap in the working-set
            # guard, but Windows still charges its section view to Commit until
            # the resident worker exits.  The old test only looked at
            # ``guard_bytes`` and therefore retained a 14--16 GiB mapping on a
            # 30 GiB machine: the next stage then had a 5.5 GiB budget and
            # reopened roughly 20 GiB of transformer weights on every step.
            # Releasing the idle worker is safe after conditioning is saved and
            # is preferable to letting Commit fall through the emergency floor.
            # Require both measurements so a missing/incomplete Windows sample
            # never causes a speculative restart.  On machines with genuine
            # commit headroom the resident encoder remains reusable.
            # Only Windows section views consume Commit while looking small in
            # the working-set guard.  Linux mappings are already represented by
            # MemAvailable/cgroup accounting and must not trigger a Windows
            # style encoder restart.
            mapped_commit_pressure = (
                hardware.system == 'Windows' and
                type(mapped) is int and mapped >= 4 * 2**30 and
                type(commit) is int and commit >= 0 and
                commit < mapped + 2 * 2**30)
            encoder_idle = state and any(m.get('role') == 'encoder' for m in state.get('models', []))
            # The plan counted the idle encoder's memory as reclaimable. If it
            # still streams every transformer block from disk with nothing
            # retained, actually reclaim it: a 16 GiB RTX 3060 Laptop kept the
            # encoder's 4.5 GiB while each step reread 21.6 GB of weights with
            # no room left for host read-ahead. Machines that retain weights
            # keep the encoder for the next prompt.
            from .policy import BLOCK_BYTES
            engine = profile['engine']
            before, after = getattr(raw, 'ram_available', None), getattr(hardware, 'ram_available', None)
            credited = after - before if type(before) is int and type(after) is int else 0
            retention_starved = (engine.get('stream_weights') is True and credited >= 2 * 2**30
                                 and engine.get('pin_host_gb', 0.) * 1e9 < BLOCK_BYTES)
            # The plan also counted the idle worker's GPU memory as free, but
            # only a process exit is sure to return memory the model bank does
            # not own. On a 6 GiB RTX 3060 Laptop the lowvram encoder's
            # streaming buffers held 0.80 GiB allocated (1.68 GiB reserved),
            # evicting the encoder released nothing, and the transformer,
            # planned with zero resident blocks, ran out of memory in its second
            # pass. The worker now frees those buffers after encoding; this
            # covers anything else it still holds.
            idle_gpu = state.get('reclaimable_gpu_bytes') if state else None
            # What the idle worker keeps for the video model itself (the
            # transformer it will reuse, the audio decoder) is the model
            # bank's to evict when the next stage needs the room, and a
            # restart would only reload 21 GB of pinned weights to free it: a
            # continuation of a preview on an 8 GiB card spent 40 s doing so.
            # Only memory the bank does not account for, or a text encoder
            # still on the card, makes the idle worker a reason to restart.
            models = state.get('models') if state else None
            allocated = state.get('allocated_gpu_bytes') if state else None
            if type(allocated) is int and isinstance(models, list):
                owned = sum(m.get('gpu_bytes', 0) for m in models if type(m.get('gpu_bytes')) is int)
                encoder = sum(m.get('gpu_bytes', 0) for m in models
                              if m.get('role') == 'encoder' and type(m.get('gpu_bytes')) is int)
                bank_only = encoder < 256 * 2**20 and allocated - owned < 256 * 2**20
                held = allocated - owned
            else:
                bank_only = False
                held = 0
            gpu_starved = (type(idle_gpu) is int and idle_gpu >= 256 * 2**20
                           and engine.get('resident_blocks', 0) == 0 and not bank_only)
            working_set_short = type(used) is int and used >= 0 and used + 2*2**30 > row['budget_bytes']['ram']
            # An emptied worker that stays holds nothing the bank accounts for; if card memory is still allocated, only
            # an exit is sure to return it, so the trim was not enough.
            still_held = trimmed and held >= 256 * 2**20
            reclaim = (stage == 'after-encoding' and environment.get(ENV)
                       and (still_held or (not attempt and encoder_idle
                            and (working_set_short or mapped_commit_pressure or retention_starved or gpu_starved))))
            if not reclaim:
                return hardware, state, profile
            reason = ('Emptied worker still holds GPU memory the model bank does not account for' if still_held
                      else 'Idle encoder working set leaves insufficient model-loading room' if working_set_short
                      else 'Idle encoder mapping leaves insufficient Windows Commit headroom' if mapped_commit_pressure
                      else 'Idle encoder GPU memory leaves the transformer no spare VRAM' if gpu_starved
                      else 'Idle encoder memory leaves the transformer rereading every weight from disk')
            row.update(status='reclaim-before-load', reason=reason,
                       mapped_bytes=mapped if type(mapped) is int else None,
                       commit_available_bytes=commit if type(commit) is int else None)
        except ResourceBudgetError as error:
            from .exit_diagnostics import own_memory
            own = dict(own_memory())
            resident = ((state or {}).get('memory') or {})
            if (resident.get('guard_metric') == 'tree private working set'
                    and type(resident.get('guard_bytes')) is int and resident['guard_bytes'] >= 0):
                own['resident_private_working_set_bytes'] = resident['guard_bytes']
            if own:
                error.add_own_memory(own)
                row['own_memory'] = own
            row.update(status='rejected', resource_error=error.details)
            error.resource_planning = evidence
            impossible_capacity = any(error.details[name+'_capacity_bytes'] - error.details[name+'_reserve_bytes']
                                      < error.details[name+'_minimum_bytes'] for name in error.details['insufficient'])
            if not release_first and ((attempt and not trimmed) or impossible_capacity or not state or not environment.get(ENV)):
                suggest_alternatives(error, hardware, options)
                raise
        keep_worker = hardware.system == 'Linux' and not trimmed
        print(json.dumps(dict(event='release_idle_cache', stage=stage, trim=keep_worker,
            reason='Cached models prevent next-stage loading; releasing them and measuring again',
            resources=row.get('resource_error', row.get('budget_bytes')))), flush=True)
        row['recovery'] = empty_idle_worker(environment, descriptor, keep_worker)
        if row['recovery'].get('released') is False and keep_worker:
            # Emptied, not stopped: the worker keeps its process and CUDA context, which the video shares.
            trimmed = True
            continue
        trimmed = False
        idle_gpu = (state or {}).get('reclaimable_gpu_bytes')
        if type(idle_gpu) is int and idle_gpu > 0 and row['recovery'].get('released'):
            released = (row, min(raw.vram_total, raw.vram_free + idle_gpu))
        forget_worker(environment)


def _runtime_libraries(error, record):
    """Check the cuDNN files when this process saw them refused, or when the
    hardware probe, which imports torch, failed. Workers check their own failures."""
    try:
        from .runtime_libraries import mismatch, diagnose
        if mismatch(error) or getattr(error, 'torch_probe_failed', False):
            record['runtime_libraries'] = diagnose()
    except Exception:
        pass


def cache_receipts(report):
    """Every input-cache receipt this request read or wrote, here or in its encoder, as <kind>/<identity>/<receipt>.json."""
    from .input_cache import used
    found = list(used())

    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key == 'cache_receipt' and isinstance(item, str):
                    found.append(item)
                elif key == 'cache_receipts' and isinstance(item, list):
                    found.extend(row for row in item if isinstance(row, str))
                else:
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    walk({key: value for key, value in report.items() if key != 'input_cache'})
    rows = []
    for row in found:
        parts = Path(row).parts
        if len(parts) >= 3:
            relative = '/'.join(parts[-3:])
            if relative not in rows:
                rows.append(relative)
    return rows[:256]


def encoded_in_smaller_blocks(encoding):
    """Whether the text was read in smaller blocks than usual for want of video memory: its last digits may differ, so it is for this video alone."""
    return any(isinstance(row, dict) and row.get('chunk') for row in (encoding.get('encoder_workspace') or [])[-1:])


def encoder_size_mismatch(encoding):
    # Cache hits retain the checkpoint with the original request's metrics.
    checkpoint = encoding.get('checkpoint') or (encoding.get('cache_source_metrics') or {}).get('checkpoint') or {}
    return checkpoint.get('tested_size') is False


def publish_snapshot(continuation, artifacts, resuming):
    """The run's own read-only copy of the ending it continues. A stopped attempt of the same run, which this
    one goes on from, left the copy of that same ending: it is written again."""
    from .continuation import persist_snapshot, remove_snapshot
    path = Path(artifacts) / 'continuation-source.safetensors'
    if resuming:
        remove_snapshot(path)
    return persist_snapshot(continuation, path)


def note_reference_rows(canvas, info):
    """The encoded references' rows, which the planner places the request by."""
    names = {'reference_video_tokens': 'reference_video_tokens', 'reference_audio_tokens': 'reference_audio_tokens'}
    # The prompt's own length with its pictures' vision tokens: what the planner sizes attention for.
    if str(info.get('task', '')).startswith('ref2va'):
        names['text_tokens'] = 'reference_text_tokens'
    for source, name in names.items():
        count = info.get(source, 0)
        if type(count) is not int or count < 0:
            raise ValueError('Invalid reference token count')
        if count or source != 'text_tokens':
            canvas[name] = count


def same_sampling(request, kept):
    """Whether finished sampling an earlier run left is this request's: the check the worker repeats and stops at."""
    from .decode_resume import same_identity, sampling_provenance
    try:
        receipt = json.loads(Path(kept['metrics']).read_text(encoding='utf-8'))
        prior = json.loads(Path(kept['request']).read_text(encoding='utf-8'))
        identity = sampling_provenance(request)
        return same_identity(identity, receipt.get('sampling_provenance')) and same_identity(identity, sampling_provenance(prior))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def finished_receipt(destination):
    """Whether the engine recorded this video as finished: a resumed run must not remove it."""
    try:
        return json.loads(Path(destination).with_suffix('.engine.json').read_text(encoding='utf-8')).get('success') is True
    except (OSError, ValueError, AttributeError):
        return False


def run(args):
    """Also retain admission/import failures before the main request starts."""
    output = Path(args.out).expanduser().resolve()
    preexisting = any(path.exists() for path in (output, output.with_suffix('.request.json'),
                                               output.with_suffix('.debug.json'), output.with_suffix('.artifacts')))
    started = time.perf_counter()
    try:
        return _run(args)
    except BaseException as error:
        # A run that goes on in its own folder and is refused before its report begins writes it too: who waits for the card reads there
        # why it stopped. A report that is there stays.
        new = not preexisting or getattr(args, 'resume_run', False) is True and not output.with_suffix('.request.json').exists()
        if new and not getattr(error, 'diagnostic_recorded', False):
            from .diagnostic_resources import exception_details
            from .support_report import write as write_debug, code_identity
            planning = getattr(error, 'resource_planning', [])
            record = dict(success=False, request_seconds=time.perf_counter()-started,
                phase=planning[-1]['stage'] if planning else 'preflight', resource_planning=planning,
                error_type=type(error).__name__, exception=exception_details(error),
                error_message=str(error), resource_error=getattr(error, 'details', None), runtime_code=code_identity())
            if getattr(error, 'code', None):
                record['error_code'] = error.code
            _runtime_libraries(error, record)
            try:
                save(output.with_suffix('.request.json'), record)
                write_debug(output, record)
            except (OSError, ValueError):
                pass
        raise


def upscale_factor(args):
    """The two-pass upscale factor a command asked for: 2 (the original half-size first pass) unless given."""
    factor = getattr(args, 'upscale_factor', None)
    return 2 if factor in (None, 2) else factor


def dialogue_reason(prompt):
    """Shared eligibility for opening-voice references and hidden dialogue tails."""
    from .prompt_vlm.rules import split_source
    if not prompt or not split_source(prompt)[2]:
        return 'no_lines'
    if re.search(r'(?i)\b(?:sing|sings|singing|sang|sung|lyrics)\b|唱', prompt):
        return 'singing'
    return None


def hide_tail_geometry(canvas, prompt, requested=False, *, preview=False, max_frames=None):
    """Plan the generated canvas while keeping the ordinary output duration."""
    if not requested:
        return canvas, None
    from .continuation import HIDE_TAIL_FRAMES
    from .geometry import geometry
    # The product's longest selectable request is 60 seconds on the H3 grid.
    limit = geometry(seconds=60)['frames'] if max_frames is None else max_frames
    reason = 'preview' if preview else dialogue_reason(prompt)
    if reason is None and canvas['frames'] + HIDE_TAIL_FRAMES > limit:
        reason = 'too_long'
    if reason is not None:
        return canvas, dict(requested=True, used=False, reason=reason)
    generated = dict(canvas, **geometry(canvas['width'], canvas['height'], frames=canvas['frames'] + HIDE_TAIL_FRAMES))
    return generated, dict(requested=True, used=True, frames=HIDE_TAIL_FRAMES)


def _run(args):
    from .hardware import detect, expect, EXPECT_WHILE_ENCODING
    from .geometry import geometry
    from .continuation import (part_frames, validate_route, prepare as prepare_continuation,
                               summary as continuation_summary, validate_snapshot, persist_snapshot, restore_snapshot,
                               audio_context, MISSING as CONTINUATION_MISSING)
    from .continuation_tail import pending as encoded_continuation, freeze as freeze_tail
    from .keyframes import first_pass_size
    continuation_directory = continuation_first = None

    def freeze_continuation(value):
        from .paths import base_path
        return freeze_tail(value, canvas, continuation_first, continuation_directory,
                           profile['engine'].get('base') or base_path())

    def usable_continuation(value, *check):
        """The stored context when it fits this run, otherwise the previous video's own ending."""
        if 'tail' in value:
            return value
        try:
            return validate_snapshot(value, *check)
        except ValueError as error:
            if str(error) != CONTINUATION_MISSING:
                raise
        # A record of another version, other weights or another first-pass size.
        value = dict(encoded_continuation(continue_from, canvas),
                     **{key: value[key] for key in ('audio_context', 'source_video', 'anchor', 'pictures', 'sound', 'video_only')
                        if key in value})
        return freeze_continuation(value) if continuation_directory is not None else value

    frames = getattr(args, 'frames', None)
    redo_sound = getattr(args, 'redo_sound', None)
    if redo_sound is not None:
        from .redo_audio import probe as redo_probe, pass_frames
        frames = pass_frames(redo_probe(redo_sound))   # a longer video is sampled in several passes of this length
    region = getattr(args, 'region_edit', None)
    if region is not None:
        from .region_video import probe as region_probe
        _, frames = region_probe(region)               # (part's frames, frames drawn): one pass over the whole part
        args.seconds = None                            # the part's own length, not the duration asked for
    continue_from = getattr(args, 'continue_from', None)
    continue_anchor = getattr(args, 'continue_anchor', None)
    if continue_anchor is not None and continue_from is None:
        raise ValueError('--continue-anchor requires --continue-from')
    # Every part of a long video is asked alike; only a part that continues another can use it.
    first_frame = None
    voice_reference = (dict(requested=True, used=False, reason=None)
                       if getattr(args, 'voice_reference', False) and continue_from is not None else None)
    if getattr(args, 'first_frame_reference', False) and continue_from is not None:
        if continue_anchor is not None:
            raise ValueError('Choose --first-frame-reference or --continue-anchor, not both')
        first_frame = dict(requested=True, used=False)
    from .media_request import read as read_media, task_for, cache_key, MAX_REFERENCES
    from .original_audio import cli_media, prepare_request
    media = cli_media(args, read_media(getattr(args, 'media', None), **({'continues': True} if continue_from is not None else {})))
    from .continuation import given_voice, sounds_named
    part_prompt = args.prompt_file.read_text(encoding='utf-8') if voice_reference is not None and args.prompt_file else None
    media, own_voice = given_voice(media, voice_reference is not None, part_prompt)
    upscale_work = None
    if getattr(args, 'upscale_from', None):
        # A finished video upscaled by one step: its own frames are the first pass
        # and its own sound, cut to its pictures, is used as is (work_upscale).
        from .work_upscale import media as work_media, source as work_source
        upscale_work = work_source(args.upscale_from)
        media = work_media(media, upscale_work)
    original_audio, original_canvas = prepare_request(media, getattr(args, 'width', 1344),
        getattr(args, 'height', 768), continuation=continue_from is not None)
    if continue_from is not None and frames is not None:
        part_frames(frames)
    canvas = original_canvas or geometry(getattr(args, 'width', 1344), getattr(args, 'height', 768),
                      frames=frames, seconds=getattr(args, 'seconds', None), shortest=continue_from is not None)
    from .media_request import validate_middle
    from .continuation import OVERLAP_FRAMES, place_guides
    validate_middle(media, canvas['frames'] - (OVERLAP_FRAMES if continue_from is not None else 0))
    visible_canvas = canvas
    canvas, hide_tail = hide_tail_geometry(canvas,
        args.prompt_file.read_text(encoding='utf-8') if getattr(args, 'hide_tail', False) and args.prompt_file else None,
        getattr(args, 'hide_tail', False) and original_audio is None,
        preview=bool(getattr(args, 'preview', False) or getattr(args, 'refine_from', None)))
    if original_audio is not None and getattr(args, 'hide_tail', False):
        # The clip's samples set where the part ends; nothing is generated past them to hide.
        hide_tail = dict(requested=True, used=False, reason='original_audio')
    hide_tail_frames = hide_tail['frames'] if hide_tail and hide_tail['used'] else 0
    continuation = None
    from . import fast_tier
    fast_spec = fast_tier.request(args)
    if fast_spec is not None and original_audio is not None:
        raise ValueError('The fastest mode cannot be used with the original sound of a video')
    from .two_pass import validate_steps
    requested_steps = getattr(args, 'base_steps', None)
    refine_steps = getattr(args, 'refine_steps', 3)
    two_pass = getattr(args, 'two_pass', True)
    preview = getattr(args, 'preview', False) is True
    from .preview import validate_flags, source as preview_source
    from .two_pass import level_steps
    made_for, own_points = getattr(args, 'made_for_steps', None), getattr(args, 'own_points', False) is True
    made_for = level_steps(made_for, requested_steps or 8, getattr(args, 'any_first_pass', False) is True and two_pass)
    validate_flags(preview, getattr(args, 'refine_from', None), two_pass, requested_steps, made_for)
    refine_source = preview_source(args.refine_from) if getattr(args, 'refine_from', None) else None
    # Whether the preview still has its first pass; if not, it is sampled again here, as the preview's own request was.
    first_pass_kept = refine_source is not None and refine_source['input'] is not None
    if upscale_work:
        if preview or getattr(args, 'refine_from', None) or continue_from is not None or not two_pass:
            raise ValueError('An upscale of a finished video is a request of its own')
        if upscale_factor(args) != 1.5 or (requested_steps or 8) != 8 or refine_steps != 3:
            raise ValueError('A finished video is upscaled with --upscale-factor 1.5 and the default steps')
        if getattr(args, 'step_cache', None) not in (None, 'none'):
            raise ValueError('An upscale of a finished video samples every step')
        if original_audio is None or Path(original_audio['path']) != Path(upscale_work['output']):
            raise ValueError("An upscale keeps the video's own sound")
    if requested_steps is not None:
        validate_steps(requested_steps, refine_steps, two_pass)
        if requested_steps != 8:
            canvas['steps'] = requested_steps
    # The references are sent with a continued part like with a part that starts fresh; the cast's pictures are among them.
    pictures = ([row for row in media.get('references') or [] if row['kind'] == 'image' and not row.get('guide')]
                if continue_from is not None else [])
    if continue_anchor is not None:
        from .continuation import anchor_media
        media = anchor_media(media, continue_anchor, beside=not pictures)
    from .continuation import senses
    anchored = continue_from is not None and senses(media.get('references'))[0]
    # Too small to sample cleanly: render larger, scale the picture down. Decided before anything
    # compares or stores the canvas, so every later check sees the size that is sampled.
    from .two_pass import sampling_canvas
    canvas, output_size = sampling_canvas(canvas, staged=bool(preview or refine_source or upscale_work), media=media,
                                          conditioned=bool(args.conditioning))
    if continue_from is not None:
        validate_route(task=getattr(args, 'task', None) or ('ref2va' if anchored else 't2va'),
                       anchor=anchored, two_pass=two_pass,
                       preview=preview, refine_from=getattr(args, 'refine_from', None), media=media,
                       original_audio=original_audio is not None and 'segment' in original_audio)
        # Reject absent/mismatched context before text encoding or model loading.
        preview_encoded = False
        if refine_source:
            from .preview import continuation_snapshot
            snapshot, digest, preview_encoded = continuation_snapshot(refine_source, continue_from)
            continuation = restore_snapshot(snapshot, digest, canvas)
        elif getattr(args, 'continuation_snapshot', None):
            continuation = restore_snapshot(args.continuation_snapshot,
                getattr(args, 'continuation_snapshot_sha256', None), canvas)
        else:
            try:
                continuation = prepare_continuation(continue_from, canvas)
            except ValueError as error:
                if str(error) != CONTINUATION_MISSING:
                    raise
                # Nothing was stored for this file: its own ending is encoded when the run starts.
                continuation = encoded_continuation(continue_from, canvas)
        continuation = dict(continuation, audio_context=audio_context(), source_video=str(continue_from))
        if original_audio is not None:
            from .original_audio_chain import validate_continuation
            validate_continuation(original_audio, continuation)
            continuation.update(video_only=True, audio_context='clean')
        if first_frame is not None and original_audio is not None:
            # The clip used as is is the part's only audio row; no first-frame picture is added beside it.
            first_frame['reason'] = 'original_audio'
        elif first_frame is not None and pictures:
            # The cast's pictures already hold the people; the film's first frame is not added to them.
            first_frame['reason'] = 'pictures'
        elif first_frame is not None:
            from .continuation import anchor_media, chain_first_frame_picture
            try:
                # A context encoded from the file carries no first frame; whoever planned this run saw none either.
                kept = (None if 'tail' in continuation or preview_encoded
                        else chain_first_frame_picture(continuation, continue_from))
            except ValueError:
                kept = None
                first_frame['reason'] = 'unreadable'
            if kept is None:
                # Optional help: the part is made as an ordinary continuation and the report says why.
                first_frame.setdefault('reason', 'source_predates')
            else:
                if args.out.resolve().exists():
                    raise FileExistsError(args.out.resolve())
                args.out.resolve().parent.mkdir(parents=True, exist_ok=True)
                picture, picture_width, picture_height = kept
                # A second pass names the same picture its preview was made with.
                continue_anchor = None
                if refine_source:
                    from .preview import continuation_anchor
                    continue_anchor = continuation_anchor(refine_source)
                if continue_anchor is None:
                    continue_anchor = args.out.resolve().with_suffix('.first-frame.png')
                    continue_anchor.write_bytes(picture)
                media = anchor_media(media, continue_anchor, beside=True)
                validate_route(task=getattr(args, 'task', None) or 'ref2va', anchor=True, two_pass=two_pass,
                               preview=preview, refine_from=getattr(args, 'refine_from', None), media=media)
                first_frame.update(used=True, width=picture_width, height=picture_height)
                anchored = True
        if anchored:
            seen = [row for row in media['references'] if senses([row])[0]]
            continuation['anchor'] = (seen[0] if continue_anchor is None else
                                      next(row for row in seen if row['path'] == str(Path(continue_anchor).expanduser().resolve())))
        if pictures:
            continuation['pictures'] = len(pictures)
        if voice_reference is not None:
            # The film's own opening sound gives way to its first frame, where there is one to show; a sound that was given is
            # used beside it. The second pass of a preview made before that leaves the sound out like its first pass, which is kept.
            beside, shown = own_voice is not None, first_frame is not None and first_frame['used']
            if refine_source and (beside or first_frame is not None and not shown):
                from .preview import continuation_sound
                heard = continuation_sound(refine_source)
                beside, shown = beside and heard, shown or first_frame is not None and not heard
            if original_audio is not None:
                voice_reference['reason'] = 'original_audio'
            elif shown and not pictures and not beside:
                voice_reference['reason'] = 'first_frame'
            elif continue_anchor is not None and not beside:
                voice_reference['reason'] = 'anchor'
            elif args.conditioning:
                # Preencoded conditioning cannot take another reference.
                voice_reference['reason'] = 'conditioning'
            elif (own_voice is None and any(row['kind'] == 'audio' or row.get('voice_only') for row in media.get('references') or [])
                  and sounds_named(part_prompt) != (False, True)):
                # The voices given are heard; the film's opening beside them would be one more.
                voice_reference['reason'] = 'sounds'
            else:
                voice_reference['reason'] = dialogue_reason(part_prompt)
    active_loras = [row for row in media.get('loras', []) if row['strength'] != 0]
    if fast_spec is not None:
        # First, so its branch order does not depend on which user LoRAs are on.
        active_loras = [fast_tier.adapter_row(fast_spec), *active_loras]
    model_lora = None
    if getattr(args, 'model_lora', None):
        if fast_spec is not None:
            raise ValueError('The fastest mode brings its own adapter')
        from .chosen_model import lora_row
        model_lora = lora_row(args.model_lora)
        active_loras = [model_lora, *active_loras]
    if media:
        inferred_task = task_for(media)
        structural = any(media.get(k) for k in ('first', 'last', 'references', 'conditioning_info'))
        if structural and getattr(args, 'task', None) and args.task != inferred_task:
            raise ValueError('Explicit task disagrees with the media input')
        args.task = inferred_task if structural or not getattr(args, 'task', None) else args.task
        if args.conditioning and any(media.get(k) for k in ('first', 'last', 'references')):
            raise ValueError('Preencoded conditioning already includes media; use conditioning_info, not another set of files')
    base_cache = args.cache
    # The planner below reads the precision from the manifest, so a missing one is fetched first.
    from .model_manifest import ensure as ensure_manifest, read as read_manifest
    if args.cache is not None:
        ensure_manifest(args.cache)
    from .resident_process import credit
    planning = []
    if args.profile:
        hardware, resident_credit = credit(detect())
        profile = json.loads(args.profile.read_text(encoding='utf-8'))
    else:
        from .policy import ResourceBudgetError
        try:
            hardware, resident_credit, profile = automatic_profile(args, canvas, stage='before-encoding', evidence=planning)
        except ResourceBudgetError:
            if not hide_tail_frames:
                raise
            # The optional tail must fit this size/step tier too. Re-admit the
            # original duration before encoding anything; never shorten it.
            canvas, output_size = sampling_canvas(dict(canvas, **visible_canvas),
                staged=bool(preview or refine_source or upscale_work), media=media, conditioned=bool(args.conditioning))
            hardware, resident_credit, profile = automatic_profile(args, canvas, stage='before-encoding', evidence=planning)
            hide_tail, hide_tail_frames = dict(requested=True, used=False, reason='too_long'), 0
            if continuation is not None:
                continuation = dict(continuation, new_frames=canvas['frames'] - OVERLAP_FRAMES)
    if continuation is not None:
        # Only now is the length settled that a last frame ends.
        media = place_guides(media, canvas['frames'], hide_tail_frames)
    from . import oom_guard
    oom_guard.STREAM = True
    print(json.dumps(dict(event='compute_device', backend='CUDA', name=getattr(hardware, 'gpu_name', None),
                          uuid=getattr(hardware, 'gpu_uuid', None), vram_total_bytes=getattr(hardware, 'vram_total', None),
                          vram_free_bytes=getattr(hardware, 'vram_free', None))), flush=True)
    if not args.profile and (getattr(hardware, 'ram_available', None) or 0) >= EXPECT_WHILE_ENCODING:
        expect()        # for the plan after the text encoding
    allocator_limit_bytes = benchmark_allocator_limit(profile, getattr(args, 'allocator_limit_gib', None), hardware)
    if 'gpu_budget_bytes' in profile:
        profile = dict(gpu_budget_gb=profile['gpu_budget_bytes'] / 1e9,
                       inference_ram_budget_gb=profile['ram_budget_bytes'] / 1e9,
                       engine=profile['engine'], decoder=profile['decoder'],
                       allocator_config=profile['allocator_config'], policy=profile)
    base_steps = requested_steps if requested_steps is not None else profile['engine'].get('steps', 8)
    from .step_grid import check_options
    check_options(*(getattr(args, name, None) for name in ('shifts', 'renoise', 'step_cache', 'fast_mode', 'step_points')), steps=base_steps,
                  step_rule=getattr(args, 'step_rule', None))
    if model_lora is not None and model_lora.get('heads'):
        from .interval_heads import check as check_heads
        check_heads(model_lora['heads'], steps=base_steps, points=getattr(args, 'step_points', None), renoise=getattr(args, 'renoise', None),
                    step_cache=getattr(args, 'step_cache', None), step_rule=getattr(args, 'step_rule', None),
                    # Three second steps have levels of their own, unless they are asked to take the first pass's (two_pass.plan).
                    own_levels=not two_pass or upscale_work is None and (refine_steps != 3 or own_points))
    sparse = None
    if getattr(args, 'sparse_attention', None):
        from .sparse_attention import for_weights
        sparse = for_weights(args.sparse_attention, args.cache)     # before anything is loaded
    from .weight_delta import beside as with_change
    weight_delta = None
    if getattr(args, 'sampling_tables', None) and not getattr(args, 'weight_delta', None):
        raise ValueError('Other sampling tables go with a weight change')
    if getattr(args, 'weight_delta', None):
        from .weight_delta import for_weights as change_for
        weight_delta = change_for(*args.weight_delta, args.cache, getattr(args, 'sampling_tables', None))
    validate_steps(base_steps, refine_steps, two_pass)
    profile['engine']['steps'] = base_steps
    if args.profile and getattr(args, 'step_cache', None):
        profile['engine']['step_cache'] = args.step_cache
    if 'engine' in profile.get('policy', {}):
        profile['policy']['engine']['steps'] = base_steps
    if base_steps != 8:
        canvas['steps'] = base_steps
    if args.base:
        profile['engine']['base'] = str(args.base.resolve())
    if args.checkpoint:
        profile['engine']['checkpoint'] = str(args.checkpoint.resolve())
    if getattr(args, 'task', None):
        profile['engine']['task'] = args.task
    if allocator_limit_bytes is not None:
        profile['benchmark_allocator_limit_bytes'] = allocator_limit_bytes
    if args.out.suffix.lower() != '.mp4':
        raise ValueError('--out must name an MP4 file')
    manifest = read_manifest(args.cache)
    from .base_model import check_request
    check_request(manifest, getattr(args, 'fast_mode', None))
    if continuation is not None:
        from .two_pass import plan as continuation_plan
        validate_route(task=profile['engine'].get('task', 't2va'), anchor=anchored, media=media,
                       original_audio=original_audio is not None)
        planned = continuation_plan(canvas, two_pass, base_steps=base_steps, refine_steps=refine_steps,
                                    staged=bool(preview or refine_source or upscale_work), scale=upscale_factor(args),
                                    made_for=made_for, own_points=own_points)
        continuation_first = first_pass_size(planned) or planned['first']
        continuation = usable_continuation(continuation, canvas, None if active_loras else with_change(manifest, weight_delta), planned)
    if fast_spec is not None and manifest.get('precision') != 'int8':
        raise ValueError('The fastest mode needs the int8 model')
    if manifest.get('precision', 'bf16') not in ('fp8', 'int8', 'bf16'):  # weights.prepare names none: unquantized
        raise ValueError('Select the prepared official FP8 or int8 cache')
    destination = args.out.resolve()
    artifacts = destination.with_suffix('.artifacts')
    # A run of this request that stopped: its folder is this run's. Anything it kept is filed below as an
    # earlier attempt and used only after the worker checks it against this request.
    resuming = getattr(args, 'resume_run', False) is True and artifacts.is_dir() and not artifacts.is_symlink()
    if destination.exists():
        if not resuming or finished_receipt(destination):
            raise FileExistsError(destination)
        # Its video was not the result: the caller found no completed receipt for it.
        destination.unlink()
    destination.parent.mkdir(parents=True, exist_ok=True)
    artifacts.mkdir(exist_ok=resuming)
    continuation_directory = artifacts
    if continuation is not None and 'tail' in continuation:
        continuation = freeze_continuation(continuation)
    elif continuation is not None and 'snapshot' not in continuation:
        continuation = publish_snapshot(continuation, artifacts, resuming)
    if region is not None and region['remove']:
        # Removing draws the selection with the engine's own prompt; whatever was written is not used.
        from .region_video import REMOVE_PROMPT
        (artifacts / 'prompt.txt').write_text(REMOVE_PROMPT, encoding='utf-8')
        args.prompt_file = artifacts / 'prompt.txt'
    elif args.prompt_file:
        shutil.copyfile(args.prompt_file, artifacts / 'prompt.txt')
    repo = Path(__file__).resolve().parents[1]
    from .triton_compat import settings_left_out
    left_out = settings_left_out()
    report = {'profile': profile, 'seed': args.seed, 'success': False, 'geometry': canvas,
              **({'output_size': output_size} if output_size else {}),
              **({'settings_left_out': left_out} if left_out else {}),
              'resource_planning': planning,
              'artifacts': str(artifacts),
              'idle_resources': dict(automatic=not bool(args.profile), system=hardware.system,
                  vram_gib=getattr(args, 'vram_gib', None),
                  gpu_reserve_gib=getattr(args, 'gpu_reserve_gib', None),
                  allocator_limit_bytes=allocator_limit_bytes),
              'reclaimable_resident_models': resident_credit,
              'encoder_mode': 'native H3 encoder library child' if args.prompt_file else 'preencoded shared conditioning'}
    if fast_spec is not None:
        # From here on, so that a failure while preparing the adapter is reported as this mode's.
        report['fast_tier'] = dict(mode=fast_spec['mode'], adapter_sha256=fast_spec['adapter_sha256'])
    if model_lora is not None:
        report['model_lora'] = dict(sha256=model_lora['sha256'], bytes=model_lora['bytes'])
    if weight_delta is not None:
        report['weight_delta'] = weight_delta['sha256']
    if args.attention != 'auto':
        report['attention_requested'] = args.attention
    if continuation is not None:
        report['continuation'] = continuation_summary(continuation, hide_tail_frames=hide_tail_frames)
        if 'tail' in continuation:
            report['continuation']['context'] = 'encoded'
        report['audio_context'] = continuation['audio_context']
        if continue_anchor is not None:
            report['continue_anchor'] = continuation['anchor']
        if pictures:
            report['continue_pictures'] = len(pictures)
    if first_frame is not None:
        report['first_frame_reference'] = first_frame
    if voice_reference is not None:
        report['voice_reference'] = voice_reference
    if hide_tail is not None:
        report['hide_tail'] = hide_tail
    if hide_tail_frames:
        report['output_frames'] = (report['continuation']['new_frames'] if continuation is not None
                                   else canvas['frames'] - hide_tail_frames)
    from .support_report import code_identity, write as write_debug
    report['runtime_hardware'] = hardware.to_dict()
    from .device_index import card_report
    report['gpu_card'] = card_report(hardware)
    report['runtime_code'] = code_identity()
    from .page_state import read as page_read
    page = page_read(Path(args.out).expanduser().resolve().parent)
    if page is not None:
        # Whether the page's last preview moved when this request was sent (page_state).
        report['page'] = page
    from .page_state import prompt_as_written
    as_written = prompt_as_written(Path(args.out).expanduser().resolve().parent)
    if as_written is not None:
        # Parts of a canvas shot's prompt sent in the script's language, and why (page_state.prompt_as_written).
        report['prompt_as_written'] = as_written
    from . import slept
    started, asleep = time.perf_counter(), slept.total()
    applied = None
    def interrupted(signum, frame):
        raise KeyboardInterrupt(f'Request interrupted by signal {signum}')
    previous = processes.termination_handler(interrupted)
    take_token = None
    try:
        from . import keep_awake
        from .sleep_guard import awake
        with runtime_lock() as descriptor, awake():
            report['keep_awake'] = keep_awake.record()
            from . import online_lora_folders
            if not active_loras:
                for row in online_lora_folders.tidy(args.cache):
                    print(json.dumps(row), flush=True)
            else:
                lora_request = artifacts / 'lora-request.json'
                lora_result = artifacts / 'lora-result.json'
                save(lora_request, {'cache': str(args.cache.resolve()), 'adapters': active_loras, 'result': str(lora_result),
                    'mode': 'online' if profile['engine'].get('head_chunk') and profile['engine'].get('inference_kernels') else 'fused'})
                lora_env = dict(os.environ, PYTHONPATH=str(repo), CUDA_VISIBLE_DEVICES='', PYTHONUNBUFFERED='1')
                lora_env[LOCK_ENV] = str(descriptor)
                # The fastest level checks (and the first time builds) its adapter files here: the page says so,
                # not that the video model is loading.
                print(json.dumps(dict(event='lora_prepare_start', **({'tier': 'fast2'} if fast_spec is not None else {}))),
                      flush=True)
                online_lora_folders.renew(args.cache.resolve().parent)
                # The folder of these LoRAs already built: read here, without the child's Torch import.
                prepared = fast_tier.built(json.loads(lora_request.read_text(encoding='utf-8')))
                if prepared is not None:
                    with destination.with_suffix('.lora.log').open('w', encoding='utf-8') as stream:
                        stream.writelines(json.dumps(row) + '\n' for row in prepared.pop('removed'))
                    report['lora_resources'] = dict(in_process=True)
                    save(lora_result, prepared)
                else:
                    report['lora_resources'] = child([sys.executable, '-m', 'freevideo_engine.fast_tier' if fast_spec is not None
                                                      else 'freevideo_engine.lora_cache', '--request', str(lora_request)],
                        lora_env, descriptor, destination.with_suffix('.lora.log'),
                        ram_budget_bytes=profile['inference_ram_budget_gb'] * 1e9,
                        **(dict(ram_budget_is_estimate=ram_budget_is_estimate(args),
                                minimum_available_bytes=inference_emergency_floor(profile['inference_ram_budget_gb'] * 1e9,
                                    getattr(args, 'ram_reserve_gib', None), trial=True)) if host_trial(profile) else {}))
                    prepared = json.loads(lora_result.read_text(encoding='utf-8'))
                args.cache = Path(prepared['cache'])
                if weight_delta is not None:    # it belongs on weights nothing was merged into
                    change_for(*args.weight_delta, args.cache, getattr(args, 'sampling_tables', None))
                report['lora'] = prepared['report']
                args._lora_max_block_bytes = prepared['report'].get('max_block_bytes', 0)
                args._lora_root_bytes = prepared['report'].get('root_bytes', 0)
                if continuation is not None:
                    continuation = usable_continuation(continuation, canvas, with_change(read_manifest(args.cache), weight_delta))
                    if 'tail' in continuation:
                        report['continuation']['context'] = 'encoded'
                if args._lora_max_block_bytes or args._lora_root_bytes:
                    profile.setdefault('policy', {})['lora_max_block_bytes'] = args._lora_max_block_bytes
                    profile['policy']['lora_root_bytes'] = args._lora_root_bytes
            if voice_reference is not None and voice_reference['reason'] is None:
                # Model identity, first-pass size and LoRA admission may have switched this
                # request to tail encoding. Decide only after those checks, before encoding media.
                if 'tail' in continuation and own_voice is None:
                    # A film made before the opening sound was kept has none to read; a sound given here is at hand.
                    voice_reference['reason'] = 'source_predates'
                elif len(media.get('references') or []) >= MAX_REFERENCES:
                    voice_reference['reason'] = 'references_full'
                else:
                    from .continuation import chain_first_sound, unpack_first_sound, with_sound
                    row = own_voice
                    if row is not None:
                        voice_reference['given'] = True
                    else:
                        try:
                            kept = chain_first_sound(continuation, continue_from)
                            sound = unpack_first_sound(kept) if kept is not None else None
                        except ValueError:
                            sound = None
                        if sound is not None:
                            path = destination.with_suffix('.first-sound.wav')
                            path.write_bytes(sound)
                            from .media_request import digest
                            row = dict(kind='audio', path=str(path), sha256=digest(path), bytes=path.stat().st_size)
                    if row is None:
                        voice_reference['reason'] = 'unreadable'
                    else:
                        # After the cast's pictures: the sound is the last reference.
                        media = with_sound(media, row)
                        validate_route(task=getattr(args, 'task', None) or ('ref2va' if anchored else 't2va'), sound=True,
                                       anchor=anchored, two_pass=two_pass,
                                       preview=preview, refine_from=getattr(args, 'refine_from', None), media=media)
                        continuation['sound'] = row
                        args.task = profile['engine']['task'] = task_for(media)
                        voice_reference['used'] = True
            resource_identity = local_identity(hardware, args.cache, weight_delta and weight_delta['sha256'])
            history = usable_history(history_path())
            history.recover_pending()
            report['resource_history'] = str(history.path)
            state = None
            input_cache = None
            report['tuning'] = {'profile_id': None, 'conditioning_cache_hit': False}
            report['input_cache'] = {'enabled': False, 'conditioning_hit': False}
            if not args.profile and not getattr(args, 'no_tuning', False):
                machine_path = tuning.state_path().parents[1] / 'machine.json'
                if machine_path.is_file():
                    try:
                        machine = json.loads(machine_path.read_text(encoding='utf-8'))
                        same_encoder = (args.encoder == machine['encoder']
                            and Path(args.comfy_python).absolute() == Path(machine['comfy_python']).absolute()
                            and (args.comfy_root or comfy_root()).resolve() == Path(machine['comfy_root']).resolve()
                            and args.model_paths and args.model_paths.resolve() == Path(machine['model_paths']).resolve())
                        if same_encoder:
                            # The text cache needs only the encoder and its code: no git, no video models. A video made
                            # with another model than the installation's own (chosen_model) has the same text.
                            from .input_cache import InputCache
                            input_cache = InputCache(tuning.text_identity(machine, hardware))
                            report['input_cache'].update(enabled=True, directory=str(input_cache.root))
                        if same_encoder and machine.get('cache') and base_cache.resolve() == Path(machine['cache']).resolve():
                            identity = tuning.identity(machine, hardware)
                            state, reason = tuning.load_state(identity)
                            if active_loras or weight_delta is not None:
                                state, reason = None, 'LoRA uses its own model history; encoder cache remains reusable'
                            report['tuning']['note'] = reason
                        else:
                            report['tuning']['note'] = 'Explicit model/encoder paths differ from the optimized installation'
                    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                        report['tuning']['note'] = 'Could not validate saved tuning: ' + str(error)
            else:
                report['tuning']['note'] = 'Saved optimization bypassed by --no-tuning or --profile'
            if state:
                report['tuning']['baseline_report'] = state.get('baseline_report')
                report['tuning']['optimization_report'] = state.get('optimization_report')
            save(destination.with_suffix('.request.json'), report)
            temporary = artifacts
            allocator = profile.get('allocator_config', os.environ.get('PYTORCH_ALLOC_CONF',
                os.environ.get('PYTORCH_CUDA_ALLOC_CONF', 'backend:native,pinned_max_round_threshold_mb:128')))
            profile['allocator_config'] = allocator
            env = dict(os.environ, HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', PYTHONUNBUFFERED='1',
                       PYTORCH_ALLOC_CONF=allocator, PYTORCH_CUDA_ALLOC_CONF=allocator)
            env[LOCK_ENV] = str(descriptor)
            prompt_budget = None
            condition = temporary / 'conditioning.pt'
            if first_pass_kept:
                # The preview's own conditioning: the exact file its first pass used.
                condition = Path(refine_source['conditioning'])
                if refine_source['report'].get('encoding'):
                    report['encoding'] = dict(refine_source['report']['encoding'], reused_from_preview=True)
                print(json.dumps({'event': 'conditioning_reused', 'source': 'preview'}), flush=True)
            elif args.conditioning:
                shutil.copyfile(args.conditioning, condition)
            if args.prompt_file and not first_pass_kept:
                prompt_text = args.prompt_file.read_text(encoding='utf-8')
                # Checked before any cache lookup: a cached conditioning never stands in for the explicit permission.
                if not prompt_text.strip() and getattr(args, 'allow_empty_prompt', False) is not True:
                    raise ValueError('A nonempty prompt is required')
                # What the prompt asks to leave out, in the form the model follows: read as the user wrote it. The changed text
                # is what every cache below is asked with; the report names the rules, never the words.
                prompt_text, told = for_model(prompt_text, words_only=task_for(media) == 't2va' and continue_from is None)
                if told:
                    report['prompt_rules'] = told
                if first_frame is not None and first_frame['used']:
                    # The saved prompt stays the user's own; the model is also told what the picture is.
                    from .continuation import first_frame_prompt
                    prompt_text = first_frame_prompt(prompt_text)
                encoding = {'prompt': prompt_text, 'encoder': args.encoder,
                            'comfy_root': str(args.comfy_root or comfy_root()),
                            'model_paths': str(args.model_paths.resolve()) if args.model_paths else None,
                            'output': str(condition), 'gpu_budget_gb': profile['gpu_budget_gb'],
                            'ram_budget_bytes': round(profile['inference_ram_budget_gb'] * 1e9),
                            'metrics': str(destination.with_suffix('.encoding.json')),
                            'diagnostic_output': str(destination)}
                if getattr(args, 'allow_empty_prompt', False):
                    encoding['allow_empty_prompt'] = True
                second = None
                if region is not None and region.get('state') is not None:
                    from .video_state import StateError, said, with_rows
                    try:
                        region = with_rows(region, prompt_text)
                    except StateError as error:
                        said(region, error)
                        raise
                    if region['state']['was'] is not None:
                        second = encoding['second_prompt'] = for_model(region['state']['was'], words_only=True)[0]
                if media:
                    from .paths import base_path
                    encoding.update(media=media, geometry=canvas, base=profile['engine'].get('base') or str(base_path()),
                                    reference_latent_cache=str(input_cache.root.parent.parent) if input_cache else None)
                # Lets the encoder child read the video model while it computes, on a slow drive.
                from .model_read_ahead import request_fields
                if getattr(args, 'cache', None):
                    encoding.update(request_fields(args.cache, profile['engine'],
                                                   budget_is_estimate=ram_budget_is_estimate(args)))
                first_pass = None
                if media.get('first') or media.get('last'):
                    from .keyframes import first_pass_size
                    from .two_pass import plan as plan_first_pass
                    first_pass = first_pass_size(plan_first_pass(
                        canvas, two_pass, task_for(media), base_steps=base_steps, refine_steps=refine_steps,
                        staged=bool(preview or refine_source), scale=upscale_factor(args), made_for=made_for, own_points=own_points))
                    if first_pass:
                        encoding['first_pass'] = first_pass
                conditioning_key = cache_key(encoding['prompt'], media, canvas, first_pass, second)
                encode_request = temporary / 'encode.json'
                stopped = None
                if resuming and not media and second is None:
                    from .stopped_run import conditioning as stopped_conditioning
                    stopped = stopped_conditioning(destination, condition, encoding)
                encode_request.write_text(json.dumps(encoding) + '\n', encoding='utf-8')
                cached = stopped or (input_cache.get(conditioning_key, condition) if input_cache else None)
                if cached and encoder_size_mismatch(cached):
                    cached = None
                elif cached and (cached.get('success') is not True or cached.get('conditioning_shape', [])[1:] != [5120]):
                    condition.rename(condition.with_name('conditioning.cache-rejected-' + str(time.time_ns()) + '.pt'))
                    cached = None
                if not cached and state and task_for(media) == 't2va' and second is None:
                    cached = tuning.cached_conditioning(state, encoding['prompt'], condition)
                    if cached and encoder_size_mismatch(cached):
                        cached = None
                if cached:
                    save(destination.with_suffix('.encoding.json'), cached)
                    destination.with_suffix('.encoding.log').write_text('Reused validated local text conditioning; encoder model was not loaded.\n', encoding='utf-8')
                    report['tuning']['conditioning_cache_hit'] = True
                    report['input_cache']['conditioning_hit'] = True
                    print(json.dumps({'event': 'conditioning_cache_hit'}), flush=True)
                    for trimmed in cached.get('reference_trims') or []:
                        print(json.dumps(dict(event='reference_trimmed', **trimmed)), flush=True)
                else:
                    try:
                        preflight_encoder(args.comfy_root or comfy_root(), args.encoder, encoding['model_paths'])
                    except Exception as error:
                        # Only a missing encoder stops the run; the worker stays the judge of anything else.
                        if str(error).startswith('ENCODER_MODEL_MISSING:'):
                            raise
                        print(json.dumps(dict(event='encoder_preflight_skipped', error=repr(error)[:300])), flush=True)
                    encoder_env = dict(env, PYTHONPATH=str(repo))
                    from .encoder_retry import fresh_process_retry
                    encoder_retry = None
                    for encoder_try in (1, 2):
                        print(json.dumps({'event': 'encoding_start'}), flush=True)
                        encoder_attempt = history.begin(resource_identity, {'encoder': args.encoder},
                            attempt_geometry(canvas, profile['engine']), purpose='encoding',
                            evidence={'reason': 'Text conditioning cache miss' if encoder_try == 1 else
                                      'Encoder worker lost its CUDA context; one fresh worker without read-only registration',
                                      'request_artifacts': str(artifacts)})
                        report['encoding_attempt'] = encoder_attempt
                        save(destination.with_suffix('.request.json'), report)
                        try:
                            report['encoding_resources'] = child(
                                [args.comfy_python, '-m', 'freevideo_engine.encode_worker', '--request', str(encode_request)],
                                encoder_env, descriptor, destination.with_suffix('.encoding.log'),
                                ram_budget_bytes=profile['inference_ram_budget_gb'] * 1e9,
                                ram_budget_is_estimate=ram_budget_is_estimate(args),
                                minimum_available_bytes=inference_emergency_floor(profile['inference_ram_budget_gb'] * 1e9,
                                    getattr(args, 'ram_reserve_gib', None), trial=host_trial(profile)),
                                on_start=lambda pid: attach(history, encoder_attempt, pid, phase='encoding'))
                            encoded = json.loads(destination.with_suffix('.encoding.json').read_text(encoding='utf-8'))
                            if encoded.get('success') is not True or not condition.is_file():
                                raise ValueError('Encoder exited without verified conditioning')
                        except BaseException as error:
                            try:
                                failed_encoding = json.loads(destination.with_suffix('.encoding.json').read_text(encoding='utf-8'))
                            except (OSError, ValueError):
                                failed_encoding = {}
                            failure = classify_failure(error, failed_encoding)
                            report['encoding_resources'] = getattr(error, 'telemetry', {})
                            failed_record = dict(phase=failed_encoding.get('phase', 'encoding'), failure=failure)
                            settle(history, encoder_attempt, failure['outcome'], details=failure)
                            overrides = fresh_process_retry(failure, failed_encoding) if encoder_try == 1 else None
                            if overrides is None:
                                report['encoding_failure'] = dict(failed_record)
                                if encoder_retry is not None:
                                    report['encoding_failure']['first_attempt'] = encoder_retry['first_attempt']
                                    report['encoding_retry'] = encoder_retry
                                if failure['kind'] == 'ram_pressure' and host_trial(profile):
                                    # A smaller video does not help the text encoder: none is named.
                                    from .policy import CardRanOut
                                    raise CardRanOut([], 'ram') from error
                                raise
                            # The first worker's evidence stays beside the second's own files.
                            for suffix in ('.encoding.log', '.encoding.json'):
                                try:
                                    os.replace(destination.with_suffix(suffix),
                                               destination.with_suffix('.encoding.attempt-1' + suffix[len('.encoding'):]))
                                except OSError:
                                    # Only the first worker's evidence is lost; its result must not stand for the second's.
                                    try:
                                        destination.with_suffix(suffix).unlink(missing_ok=True)
                                    except OSError:
                                        pass
                            encoder_retry = dict(first_attempt=failed_record, overrides=overrides)
                            report['encoding_retry'] = encoder_retry
                            encoding.update(overrides)
                            encode_request.write_text(json.dumps(encoding) + '\n', encoding='utf-8')
                            print(json.dumps(dict(event='encoder_fresh_retry', overrides=overrides)), flush=True)
                            continue
                        break
                    settle(history, encoder_attempt, 'success', details={'reason': 'Encoder exited with conditioning',
                        'encoding': encoded, 'resources': report.get('encoding_resources'),
                        'prompt_characters': len(encoding['prompt'])})
                report['encoding'] = json.loads(destination.with_suffix('.encoding.json').read_text(encoding='utf-8'))
                if not cached and report['encoding'].get('held_budget'):
                    # What Windows really left this video while its prompt was read; a saved encoding is from another time.
                    prompt_budget = report['encoding']['held_budget']
                report['encoder_process_exited_before_video'] = not bool(os.environ.get('FREEVIDEO_RESIDENT_SESSION'))
                cacheable = not cached and not encoder_size_mismatch(report['encoding']) and not encoded_in_smaller_blocks(report['encoding'])
                if input_cache and cacheable:
                    try:
                        report['input_cache']['conditioning_saved'] = input_cache.put(conditioning_key, condition, report['encoding'])
                        if input_cache.note:
                            report['input_cache']['note'] = input_cache.note
                    except (OSError, ValueError) as error:
                        report['input_cache']['note'] = str(error)
                if state and cacheable and task_for(media) == 't2va' and second is None:
                    try:
                        tuning.remember_conditioning(state, encoding['prompt'], condition, report['encoding'])
                        tuning.save_state(state)
                    except (OSError, ValueError) as error:
                        report['tuning']['cache_note'] = str(error)
            if not args.profile:
                expect()
            # The encoder is done with the reference frames it normalized (over 1 GB per reference video).
            for frames in (temporary / 'media').glob('*.npy'):
                try:
                    frames.unlink(missing_ok=True)
                except OSError:
                    pass  # Windows keeps a file open; the next start's release frees it
            info = report.get('encoding', {}).get('conditioning_info') or media.get('conditioning_info')
            if info:
                if any(info.get(k) != canvas[k] for k in ('width', 'height', 'frames')):
                    raise ValueError('Encoded media does not match the requested geometry')
                note_reference_rows(canvas, info)
                if 'early_reference' in info:
                    canvas['early_reference'] = info['early_reference']
                profile['engine']['task'] = info['task']
                if original_audio is not None:
                    # Include all clean clock constants in live re-planning;
                    # the original track adds no reference audio rows.
                    args.task = info['task']
            if not condition.is_file():
                raise FileNotFoundError(condition)
            from .two_pass import plan as plan_sampling, ensure_checkpoint
            from .refine_schedule import UPSCALE
            sampling_plan = plan_sampling(canvas, two_pass, profile['engine'].get('task', 't2va'),
                                          base_steps=base_steps, refine_steps=refine_steps,
                                          staged=bool(preview or refine_source or upscale_work), scale=upscale_factor(args),
                                          schedule=UPSCALE if upscale_work else None, made_for=made_for, own_points=own_points)
            report['sampling_plan'] = sampling_plan
            from .given_pictures import record as record_given
            report['given_media'] = record_given(media)
            if upscale_work:
                from .work_upscale import check as check_upscale
                check_upscale(upscale_work, canvas, sampling_plan)
                report['upscaled_work'] = dict(output=upscale_work['output'])
            if continuation is not None:
                validate_route(task=profile['engine'].get('task', 't2va'), anchor=anchored, media=media,
                               original_audio=original_audio is not None)
                continuation = usable_continuation(continuation, canvas,
                    with_change(read_manifest(args.cache), weight_delta), sampling_plan)
                if 'tail' in continuation:
                    report['continuation']['context'] = 'encoded'
            if preview:
                report['preview'] = dict(geometry=dict(sampling_plan['first'], fps=canvas['fps']))
            if refine_source:
                report['upscaled_preview'] = dict(output=refine_source['output'], **({} if first_pass_kept else dict(
                    first_pass_reused=False, reason='The preview no longer had its first pass; it was sampled again.')))
            if sampling_plan['enabled'] or sampling_plan['version'] == 2:
                canvas['sampling_plan'] = sampling_plan
            print(json.dumps(dict(event='sampling_plan', **sampling_plan, **({'preview': True} if preview else {}))), flush=True)
            save(destination.with_suffix('.request.json'), report)
            upscaler_checkpoint = None
            if sampling_plan.get('upscaler_sha256'):
                print(json.dumps(dict(event='latent_upscaler_prepare')), flush=True)
                upscaler_checkpoint = str(ensure_checkpoint())
            if not args.profile:
                # How much other programs' memory pays back here: what the last request of this size on this machine
                # measured (policy.memory_take_cap). It holds for this request's replans and ends with it (finally).
                from . import policy as take_policy
                take_token = take_policy._TAKE_EVIDENCE.set(take_policy.take_evidence(
                    history.observations(identity=resource_identity, limit=64, include_details=False),
                    canvas['width'], canvas['height'], canvas['frames']))
                # Encoding can take minutes; always recheck current free memory,
                # even before any optimization has been saved.
                hardware, resident_credit, live = automatic_profile(args, canvas, stage='after-encoding',
                    evidence=planning, descriptor=descriptor, environment=env)
                report['reclaimable_resident_models'] = resident_credit
                live['engine'].update({k: profile['engine'][k] for k in ('base', 'checkpoint', 'task', 'steps') if k in profile['engine']})
                profile = live
                report['profile'] = profile
                report['low_memory_mode'] = low_memory_mode(profile['engine'])
                if report['low_memory_mode']:
                    # Slower than usual but bounded; the panel says so while it runs.
                    print(json.dumps(dict(event='low_memory_mode', **report['low_memory_mode'])), flush=True)
                from .policy_fallback import taken_bytes
                taken = taken_bytes(profile)
                if taken is not None:
                    # Refused for want of RAM, and run at its size by counting memory the system pages out of other
                    # programs: slower than usual (policy_fallback).
                    report['memory_fallback'] = dict(ram_taken_bytes=taken)
            from .prediction import predict
            from .prediction_ui import show as show_prediction, errors as prediction_errors
            condition_hash = tuning.digest(condition)
            observations = history.observations(identity=resource_identity, limit=512, include_details=False)
            tokens = info.get('text_tokens') if info else report.get('encoding', {}).get('conditioning_shape', [None])[0]
            if tokens is None:
                tokens = next((row['observation'].get('text_tokens', row.get('geometry', {}).get('text_tokens'))
                    for row in reversed(observations)
                    if row['observation'].get('conditioning_sha256') == condition_hash), None)
            if state and args.attention == 'auto' and tokens is not None and sampling_plan['version'] in (1, 3):
                profile, applied = tuning.apply_profile(state, profile, canvas, tokens)
                report['profile'] = profile
                report['tuning']['profile_id'] = applied
            if allocator_limit_bytes is not None:
                profile['benchmark_allocator_limit_bytes'] = allocator_limit_bytes
            if not args.profile and not getattr(args, 'no_history_placement', False):
                from .prediction_policy import select
                profile, decision = select(profile, canvas, hardware, observations, resource_identity,
                                           text_tokens=tokens)
                report['history_placement'] = decision
                if decision.get('measured_pins'):
                    # Kept in the diagnostic report: the plan's pins are what this machine locked, not the policy's figure.
                    report['measured_pins'] = decision['measured_pins']
                report['profile'] = profile
                from .adaptive import recovered_compute
                profile, report['recovered_compute'] = recovered_compute(profile, history, resource_identity, canvas)
                report['profile'] = profile
                if report['recovered_compute']['applied'] or report['recovered_compute'].get('reprobe'):
                    print(json.dumps(dict(event='recovered_compute', **report['recovered_compute'])), flush=True)
            from .compatibility import Store as CompatibilityStore, apply as apply_compatibility
            compatibility_state = CompatibilityStore(history.path.parent).status(resource_identity, persist=True)
            profile, report['compatibility'] = apply_compatibility(profile, compatibility_state)
            report['profile'] = profile
            if compatibility_state['level']:
                print(json.dumps(dict(event='compatibility', **report['compatibility'])), flush=True)
            def forecast(selected):
                if not args.profile and report.get('resource_attempts'):
                    # A failed resident worker may have exited and returned tens
                    # of GiB. Refresh limits in both directions; keep the chosen
                    # recovery options so a replan cannot undo offload/recompute.
                    _, _, live = automatic_profile(args, canvas,
                        stage='retry-%d' % (len(report['resource_attempts']) + 1), evidence=planning,
                        descriptor=descriptor, environment=engine_env)
                    for key in ('gpu_budget_gb', 'inference_ram_budget_gb'):
                        selected[key] = live[key]
                    if 'policy' in selected:
                        selected['policy'].update({k: v for k, v in live.get('policy', {}).items()
                                                  if k not in ('engine', 'decoder')})
                        if selected['policy'].get('four_heads'):
                            selected['policy'].pop('counted_heads', None)   # the new plan's, which this retry does not follow
                        if 'commit_gpu_limit_bytes' not in live.get('policy', {}):
                            selected['policy'].pop('commit_gpu_limit_bytes', None)
                        if 'ram_taken_bytes' not in live.get('policy', {}):
                            # Planned without taking now (a retry after paging, policy.memory_take_off).
                            selected['policy'].pop('ram_taken_bytes', None)
                        if host_trial(live):
                            selected['engine'] = dict(selected['engine'], pin_host_gb=0.)
                        else:
                            selected['policy'].pop('host_trial', None)
                report['resource_prediction'] = predict(observations, resource_identity, selected, canvas, text_tokens=tokens)
                show_prediction(report['resource_prediction'])
            def validate(metrics, telemetry, selected):
                observation = complete_observation(metrics, canvas, destination, artifacts, telemetry)
                if observation is not None:
                    observation['conditioning_sha256'] = condition_hash
                    report['resource_prediction_error'] = prediction_errors(report['resource_prediction'], observation)
                return observation
            # A live policy may have replaced the initial profile after text
            # encoding. Record and execute that exact allocator consistently.
            allocator = profile.get('allocator_config', allocator)
            profile['allocator_config'] = allocator
            env.update(PYTORCH_ALLOC_CONF=allocator, PYTORCH_CUDA_ALLOC_CONF=allocator)
            save(destination.with_suffix('.request.json'), report)
            request = {'conditioning': str(condition), 'seed': args.seed, 'cache': str(args.cache.resolve()),
                       'input_cache_dir': str(input_cache.root.parent.parent) if input_cache else None,
                       'gpu_budget_bytes': round(profile['gpu_budget_gb'] * 1e9), 'engine_options': profile['engine'],
                       'decoder_options': profile['decoder'], 'output': str(destination),
                       'geometry': canvas, 'artifacts': str(artifacts),
                       **({'output_size': output_size} if output_size else {}),
                       'sampling_plan': sampling_plan, 'upscaler_checkpoint': upscaler_checkpoint,
                       'automatic_pass_cache': not bool(args.profile),
                       'metrics': str(destination.with_suffix('.engine.json'))}
            if redo_sound is not None:
                request['redo_audio'] = {'video': str(Path(redo_sound).resolve())}
            if region is not None:
                request['region_edit'] = region
            if continuation is not None:
                request['continuation'] = continuation
            if hide_tail_frames:
                request['hide_tail_frames'] = hide_tail_frames
            if getattr(args, 'ten_bit', None):
                skipped = ('preview' if preview else 'refine' if refine_source else 'continuation'
                           if continuation is not None else 'original_audio' if original_audio is not None else None)
                if skipped is None:
                    request['output_10bit'] = dict(
                        path=str(destination.with_name(destination.stem + '-10bit' + destination.suffix)), codec=args.ten_bit)
                else:
                    report['output_10bit'] = dict(requested=True, saved=False, reason=skipped)
            if original_audio is not None:
                request['original_audio'] = original_audio
                report['original_audio'] = original_audio
            if upscale_work:
                request['upscale_source'] = upscale_work
            if preview:
                request['preview'] = True
            if allocator_limit_bytes is not None:
                request['allocator_limit_bytes'] = allocator_limit_bytes
                report['benchmark_limit'] = {'pytorch_allocator_bytes': request['allocator_limit_bytes'],
                    'scope': 'PyTorch CUDA allocator only; other CUDA allocations and whole-device usage are measured separately.'}
            request_path = temporary / 'video.json'
            resume_decode = resume_refine = None
            # An upscale reuses its preview's first pass unless a later attempt
            # retains a newer checkpoint, or the current inputs no longer match.
            preview_pass = ({key: refine_source[key] for key in ('input', 'metrics', 'request')}
                            if first_pass_kept else None)
            # Keep explicit dependency overlays while keeping the snapshotted engine first.
            engine_env = dict(env, PYTHONPATH=os.pathsep.join((str(repo), str(vdn_root()),
                                                              env.get('PYTHONPATH', ''))))
            def persist():
                save(destination.with_suffix('.request.json'), report)
            spoiled = []
            def went_wrong():
                # Nothing of a calculation that went wrong is taken up again, by this request or by one that goes on
                # in its folder: not its saved steps, nor a first pass it finished.
                from .step_resume import discard
                discard(artifacts)
                for name in ('refine-input.pt', 'refine-progress.pt'):
                    (artifacts / name).unlink(missing_ok=True)
                spoiled.append(True)
            def launch(selected, attempt):
                nonlocal preview_pass, resume_decode
                selected_env = inference_environment(engine_env, selected['inference_ram_budget_gb'] * 1e9)
                if selected.get('portable'):
                    # Builds nothing on this computer (local_build), whether or not its record could be written.
                    from .local_build import ENV
                    selected_env = dict(selected_env, **{ENV: '1'})
                    if not profile.get('portable') or any(row.get('failure', {}).get('kind') == 'not_finite'
                                                          for row in report['resource_attempts']):
                        # The try that switched within this video goes to a fresh worker: the resident one tried the
                        # kernels a moment ago. Later videos start on the route and keep the resident worker (its
                        # engine is kept apart by resident_models.engine_parts).
                        from .resident_process import ENV as RESIDENT
                        selected_env.pop(RESIDENT, None)
                if continuation is not None:
                    from .continuation import ADALN_TASK, ANCHOR_ADALN_TASK
                    selected['engine'] = dict(selected['engine'],
                        adaln_task=(selected['engine']['task'] if original_audio is not None
                                    else ANCHOR_ADALN_TASK if anchored else ADALN_TASK))
                from .video_mask import shown_clean
                if shown_clean(region):
                    from .continuation import ADALN_TASK
                    selected['engine'] = dict(selected['engine'], adaln_task=ADALN_TASK)     # it knows the clean pictures' clock
                if fast_spec is not None:
                    selected['engine'] = dict(selected['engine'], fast_tier=fast_spec['mode'])
                if getattr(args, 'shifts', None):
                    selected['engine'] = dict(selected['engine'], shifts=list(args.shifts))
                if getattr(args, 'renoise', None):
                    selected['engine'] = dict(selected['engine'], renoise=args.renoise)
                if getattr(args, 'step_rule', None):
                    selected['engine'] = dict(selected['engine'], step_rule=args.step_rule)
                if getattr(args, 'step_points', None):
                    selected['engine'] = dict(selected['engine'], step_points=list(args.step_points))
                if sparse is not None:
                    selected['engine'] = dict(selected['engine'], sparse_attention=sparse)
                if weight_delta is not None:
                    selected['engine'] = dict(selected['engine'], weight_delta=weight_delta)
                request.update(engine_options=selected['engine'], decoder_options=selected['decoder'],
                               ram_budget_bytes=round(selected['inference_ram_budget_gb'] * 1e9),
                               ram_budget_is_estimate=ram_budget_is_estimate(args),
                               gpu_budget_bytes=round(selected['gpu_budget_gb'] * 1e9),
                               gpu_reserve_bytes=selected.get('policy', {}).get('gpu_system_reserve_bytes', 0),
                               capacity_trial=bool(selected.get('policy', {}).get('capacity_trial')),
                               preview_decoder_bytes=selected.get('policy', {}).get('preview_decoder_bytes', 0),
                               resource_attempt=attempt)
                request.pop('first_pass_policy', None)
                request['automatic_pass_cache'] = not bool(args.profile) and len(report.get('resource_attempts', [])) <= 1
                # Explicit profiles and recovery placements retain their cap.
                # Automatic Windows requests can use a later driver-budget rise
                # without exceeding a user/benchmark capacity constraint.
                request['dynamic_gpu_budget'] = (hardware.system == 'Windows' and
                    request['automatic_pass_cache'] and getattr(args, 'gpu_reserve_gib', None) is None)
                request['gpu_capacity_bytes'] = min(hardware.vram_total,
                    int(args.vram_gib * 2**30) if args.vram_gib else hardware.vram_total)
                request['gpu_uuid'] = getattr(hardware, 'gpu_uuid', None)
                limit = selected.get('policy', {}).get('commit_gpu_limit_bytes')
                if limit:
                    request['sampling_gpu_limit_bytes'] = limit
                else:
                    request.pop('sampling_gpu_limit_bytes', None)
                from .two_pass import clamp_first_pass_for_retry, first_pass_policy, keeps_everything_on_retry, keeps_first_pass_on_retry
                retry_keeps = (not args.profile and not request['automatic_pass_cache'] and keeps_first_pass_on_retry(
                    report.get('resource_attempts'), getattr(args, 'resource_retries', 2)))
                if request['automatic_pass_cache'] or retry_keeps:
                    first_policy = first_pass_policy(selected, canvas, sampling_plan)
                    if first_policy is not None:
                        first_policy['profile'], _ = apply_compatibility(first_policy['profile'], compatibility_state)
                        if retry_keeps and not keeps_everything_on_retry(report.get('resource_attempts')):
                            # A recovery attempt narrows placement, not the first pass's arithmetic
                            # partitions: keep those and never exceed what the retry frees.
                            # With the pass cache off only the compute options (chunks, residual
                            # offload, prefetch, recompute) take effect; the rest is diagnostic.
                            first_policy, clamped = clamp_first_pass_for_retry(first_policy, selected)
                            first_policy['retry_clamped'] = clamped
                        request['first_pass_policy'] = first_policy
                        report['first_pass_policy'] = first_policy
                from .held_budget import carried
                kept = any(plan['engine'].get('resident_blocks') for plan in
                           (selected, (request.get('first_pass_policy') or {}).get('profile') or selected))
                # Blocks planned to stay on the card fill the budget it was planned with: under a lower limit they would run
                # out first and cost a retry. What reading the prompt measured is then left to the steps to confirm.
                # Nor where nothing follows an attempt that ran out: the last one always runs without it.
                request['retries'] = getattr(args, 'resource_retries', 2) != 0
                held = (carried(report['resource_attempts'], None if kept else prompt_budget)
                        if hardware.system == 'Windows' and not args.profile and getattr(args, 'gpu_reserve_gib', None) is None
                        and request['retries'] else None)
                request.pop('held_budget', None)
                if held is not None:
                    request['held_budget'] = held
                request.pop('group_trial', None)
                if request['dynamic_gpu_budget']:
                    from . import group_trial
                    pass_policy = request.get('first_pass_policy') or dict(profile=selected, geometry=canvas)
                    trial = group_trial.planned(hardware.system, pass_policy['profile'], pass_policy['geometry'])
                    if trial is not None:
                        trial.update(group_trial.earlier(destination, pass_policy['geometry'], getattr(hardware, 'gpu_uuid', '')))
                        trial['four_from_start'] = trial['four_from_start'] or group_trial.given_up(report.get('resource_attempts')) is not None
                        request['group_trial'] = trial
                        if trial['four_from_start'] and 'first_pass_policy' in request:
                            first_policy['profile'] = group_trial.start(first_policy['profile'])
                        elif trial['four_from_start']:
                            selected = group_trial.start(selected)
                            request['engine_options'] = selected['engine']
                if resume_decode is not None and resume_decode.get('optional') and not same_sampling(request, resume_decode):
                    # Left by an earlier run, made with other models, settings or math: this request samples its own.
                    resume_decode = None
                    report['resumed_run'].update(reuse_sampling=False, mismatch=True)
                if resume_decode is not None:
                    request['resume_decode'] = {key: value for key, value in resume_decode.items() if key != 'optional'}
                else:
                    request.pop('resume_decode', None)
                if resume_decode is None and resume_refine is not None:
                    request['resume_refine'] = dict(resume_refine)
                else:
                    request.pop('resume_refine', None)
                if any(row.get('beside_decoding') for row in report['resource_attempts']):
                    request['decode_ahead'] = False     # sampling ran out of card memory beside it
                request.pop('resume_first_pass', None)
                if resume_decode is None and resume_refine is None and preview_pass is not None:
                    from .decode_resume import refine_provenance, same_identity
                    receipt = json.loads(Path(preview_pass['metrics']).read_text(encoding='utf-8'))
                    if same_identity(refine_provenance(request), receipt.get('refine_provenance')):
                        request['resume_first_pass'] = dict(preview_pass)
                        report['upscaled_preview']['first_pass_reused'] = True
                    else:
                        # Other models, settings or math: the preview's first pass
                        # is not this request's. Sample it again instead.
                        preview_pass = None
                        report['upscaled_preview'].update(first_pass_reused=False,
                            reason='The preview no longer matches the current models or settings; '
                                   'its first pass was sampled again.')
                        print(json.dumps(dict(event='preview_mismatch')), flush=True)
                region_job = request.get('region_edit')
                if region_job and region_job.get('remove') and region_job.get('start', 0) > 0 and not request.get('region_clean'):
                    # Removing: the image model cleans the keyframes in its own process first, so its weights are
                    # gone from memory before the video worker starts; a retry reuses them.
                    from .region_clean import run_process
                    request['region_ram_budget_bytes'] = round(selected['inference_ram_budget_gb'] * 1e9)
                    save(request_path, request)
                    request['region_clean'] = str(run_process(request_path, request, request_path, selected_env))
                save(request_path, request)
                try:   # A note of what the schemes would have chosen (schemes/observe.py); it changes nothing.
                    from .base_model import name as model_name
                    from .schemes import observe
                    from .tiers import TIERS
                    plan, factor = request['sampling_plan'], upscale_factor(args)
                    tier = next((n for n, t in TIERS.items() if (t['steps'], t['two_pass']) == (plan['base_steps'], plan['enabled'])
                                 and (not t['two_pass'] or t['upscale'] == factor)), 'other')
                    offered = next((r['attention_backends']['offered'] for r in reversed(report.get('resource_planning', [])) if 'attention_backends' in r), [])
                    applies = dict(profile=args.profile, compatibility=compatibility_state['level'],
                        history=applied or any(report.get(k, {}).get('applied') for k in ('history_placement', 'recovered_compute')))
                    observe.record(report, model=model_name(manifest), engine=selected['engine'], sampling=plan, tier=tier, fast=fast_spec is not None,
                        precision=manifest.get('precision', 'bf16'), asked=bool(getattr(args, 'step_cache', None)),
                        step_cache=selected['engine'].get('step_cache'), loras=active_loras, attempt=len(report.get('resource_attempts', [])),
                        reasons={k for k, v in applies.items() if v},
                        machine=dict(vendor='nvidia', arch=None, installed=manifest.get('precision', 'bf16'), kernels=offered))
                except Exception as error:   # noqa: BLE001
                    report.setdefault('schemes', []).append({'schema': 1, 'error': type(error).__name__})
                # The epoch pairs with the worker's own events to time its start.
                print(json.dumps({'event': 'decode_resume' if resume_decode else 'video_start', 'resource_attempt': attempt,
                                  'engine': selected['engine'], 'decoder': selected['decoder'],
                                  # Only while the slot is there: a retry gives it back with the blocks.
                                  'estimate_resident_blocks': (selected.get('policy') or {}).get('estimate_resident_blocks')
                                  if selected['engine'].get('prefetch') else None,
                                  'epoch': time.time()}), flush=True)
                from .policy_fallback import taken_bytes
                from .host_give import Grace
                from .paging_guard import PagingGuard, PagingStop
                fallback = report.get('memory_fallback') is not None or taken_bytes(selected) is not None
                # A run that took other programs' memory by default (policy.memory_take) is watched too; stopped, it is
                # run again planned without taking (adaptive.next_placement), where a fallback run is refused.
                took = (selected.get('policy') or {}).get('ram_taken_bytes') if not fallback else None
                took = took if type(took) is int and took > 0 else None
                trial = host_trial(selected)
                guarded = fallback or trial or took is not None
                try:
                    telemetry = child([sys.executable, '-m', 'freevideo_engine.worker', '--request', str(request_path)],
                        selected_env, descriptor, destination.with_suffix('.engine.log'),
                        ram_budget_bytes=selected['inference_ram_budget_gb'] * 1e9,
                        ram_budget_is_estimate=ram_budget_is_estimate(args),
                        minimum_available_bytes=inference_emergency_floor(selected['inference_ram_budget_gb'] * 1e9,
                            getattr(args, 'ram_reserve_gib', None), trial=trial),
                        gpu=resource_identity['gpu']['uuid'],
                        on_start=lambda pid: attach(history, attempt, pid, phase='video'),
                        paging_guard=PagingGuard(headroom=fallback or trial) if guarded else None,
                        # A trial measures what a video takes: it stays strict.
                        host_grace=None if trial or ram_budget_is_estimate(args) else Grace(request['metrics']))
                except BaseException as error:
                    if isinstance(error, PagingStop) and took is not None:
                        error.details['memory_take'] = took
                    elif isinstance(error, PagingStop):
                        error.name_alternatives(paging_alternatives(planned_canvas(args, canvas), selected))
                    try:
                        error.metrics = json.loads(destination.with_suffix('.engine.json').read_text(encoding='utf-8'))
                    except (OSError, ValueError):
                        pass
                    if isinstance(getattr(error, 'metrics', None), dict) and not error.metrics.get('sampling_memory'):
                        try:
                            from .diagnostics import read_bounded
                            raw, truncated = read_bounded(destination.with_suffix('.sampling-memory.json'), 2 * 2**20)
                            observed = json.loads(raw) if not truncated else None
                            if isinstance(observed, dict):
                                error.metrics['sampling_memory'] = observed
                        except (OSError, ValueError):
                            pass
                    from .adaptive import classify_failure
                    if classify_failure(error, getattr(error, 'metrics', None))['kind'] == 'not_finite':
                        went_wrong()
                    raise
                return json.loads(destination.with_suffix('.engine.json').read_text(encoding='utf-8')), telemetry
            def archive(index, row):
                nonlocal resume_decode, resume_refine
                retained = artifacts / 'attempts' / ('%02d-%s' % (index + 1, row['id']))
                retained.mkdir(parents=True, exist_ok=False)
                paths = [destination] + [destination.with_suffix('.engine.' + ext)
                         for ext in ('json','log','memory.json','gpu.json','gpu.csv')]
                paths.append(destination.with_suffix('.sampling-memory.json'))
                paths += [artifacts/name for name in ('latents.pt','refine-input.pt','refine-progress.pt','rgb.npy','audio.npy','audio.wav','video.json',
                                                      'kept.engine.json','kept.video.json')]
                from .file_ops import retain
                from .stopped_run import receipt_of
                for path in paths:
                    if path.exists():
                        retain(path, retained / path.name)
                save(retained / 'attempt.json', row)
                # Reuse only completed sampling from this request, never a
                # partial sample. The worker validates provenance and tensor
                # metadata again before loading the saved video/audio latents.
                # The controller's durable row can still say ``sample`` when
                # the worker has already written a complete sampling receipt
                # and is failing while releasing streamed weights.  The
                # worker receipt is authoritative: inspect it regardless of
                # the parent monitor phase, then require completed_sampling()
                # to validate all planned finite steps, provenance, and the
                # retained latent checkpoint before switching to decode-only.
                if resume_decode is None:
                    try:
                        from .decode_resume import completed_sampling
                        receipt = receipt_of(retained, completed_sampling, destination)
                        if (receipt and (retained / 'latents.pt').is_file() and (retained / 'latents.pt').stat().st_size > 0):
                            resume_decode = dict(latents=str(retained / 'latents.pt'), metrics=str(receipt[0]), request=str(receipt[1]))
                    except (OSError, ValueError, TypeError):
                        pass  # Older/incomplete artifacts retain full-request recovery.
                # A second-pass failure keeps its completed first pass. Later
                # retries reuse the first retained one; the worker validates
                # its provenance and tensors again before loading it.
                if resume_decode is None and (resume_refine is None or resume_refine.get('optional')):
                    try:
                        from .decode_resume import refine_checkpoint_complete
                        receipt = receipt_of(retained, refine_checkpoint_complete, destination)
                        source = retained / 'refine-input.pt'
                        if receipt and source.is_file() and source.stat().st_size > 0 and receipt[1].is_file():
                            resume_refine = dict(input=str(source), metrics=str(receipt[0]), request=str(receipt[1]))
                    except (OSError, ValueError, TypeError):
                        pass
                # Refinement steps a failed attempt finished are kept too; a later
                # attempt that got further replaces the pointer. The worker verifies
                # the file against this request and otherwise repeats the pass.
                if resume_decode is None and resume_refine is not None:
                    progress = retained / 'refine-progress.pt'
                    try:
                        if progress.is_file() and progress.stat().st_size > 0:
                            resume_refine['progress'] = str(progress)
                    except OSError:
                        pass
                return str(retained)
            take_off = []
            def retry(index, row, selected, decision):
                nonlocal resume_decode, resume_refine
                if decision.get('sampled_again'):
                    # As the files (went_wrong): nothing an earlier attempt kept is taken up again either. A first pass
                    # from an earlier video of its own (a preview's) stays.
                    resume_decode = resume_refine = None
                    spoiled.clear()
                if decision.get('kernels_renewed'):
                    from .triton_compat import renew_for_retry
                    renew_for_retry(engine_env)
                if decision.get('memory_take_off') and not take_off:
                    # Planned without taking for the rest of this request: the retry's budgets (forecast) too.
                    from .policy import memory_take_off
                    take_off.append(memory_take_off())
                retry_state = dict(attempt=index + 2, max_attempts=getattr(args, 'resource_retries', 2) + 1,
                                   failed_phase=row.get('phase'), kind=row['failure']['kind'],
                                   reuse_sampling=resume_decode is not None,
                                   reuse_first_pass=resume_decode is None and (resume_refine is not None
                                                                               or preview_pass is not None))
                if any(decision.get(key) for key in ('first_pass_resume', 'second_pass_resume', 'decode_resume')):
                    # Nothing about its placement changed: the same run goes on, from what it had finished if it had.
                    from .step_resume import step_path
                    retry_state['goes_on'] = bool(resume_decode or resume_refine or step_path(artifacts).is_file())
                if row.get('slept_seconds'):
                    retry_state['slept'] = True
                row['recovery'] = dict(decision, next_profile=selected, **retry_state)
                persist()
                print(json.dumps(dict(event='resource_retry', retained=row['retained'], retry=retry_state)), flush=True)
                from .support_report import write_retry
                write_retry(destination, report, index=index + 1, retained=row['retained'],
                            next_profile=selected, decision=row['recovery'])
            if resuming:
                # The stopped run as attempt zero: its finished latents, its whole first pass with any refinement
                # steps, are found as after any failed attempt. Saved first-pass steps stay where the worker looks.
                retained = archive(-1, dict(id='stopped-' + os.urandom(4).hex(), phase='stopped'))
                # Left by an earlier run: a mismatch samples again instead of failing.
                for kept in (resume_decode, resume_refine):
                    if kept is not None:
                        kept['optional'] = True
                report['resumed_run'] = dict(retained=retained,
                                             reuse_sampling=resume_decode is not None,
                                             reuse_first_pass=resume_decode is None and resume_refine is not None)
                persist()
                print(json.dumps(dict(event='run_resumed', **report['resumed_run'])), flush=True)
            from .local_build import portable_profile
            profile = portable_profile(profile)
            try:
                report['video'], report['resources'], profile = execute_attempts(
                    history, resource_identity, profile, canvas, launch,
                    validate=validate, prepare=forecast,
                    archive=archive, report=report, persist=persist, on_retry=retry,
                    automatic=not args.profile or getattr(args, 'recover_placement', False),
                    max_retries=getattr(args, 'resource_retries', 2))
            except BaseException as error:
                if not spoiled:
                    try:
                        from .stopped_run import put_back
                        put_back(artifacts, resume_decode, resume_refine)
                    except OSError:
                        pass    # the same request then begins further back
                if not isinstance(error, Exception):
                    raise
                named = ran_out(report, planned_canvas(args, canvas), profile)
                if named is None:
                    raise
                raise named from error
            finally:
                if take_off:
                    from .policy import memory_take_on
                    memory_take_on(take_off[0])
            if profile.get('portable'):
                # Made without modules built on this computer (local_build): the result says so once, the report names the route.
                # Not when it only started over because its numbers went wrong: nothing here blocks the kernels.
                from .local_build import refused
                again = any(row.get('failure', {}).get('kind') == 'not_finite' for row in report['resource_attempts'])
                report['compat_route'] = 'plain-kernels' if again and not refused() else 'no-local-build'
            report['gpu_card'] = {**report['gpu_card'], **(report['video'].get('gpu_card') or {})}
            if continuation is not None:
                report['continuation']['audio_lead_in_samples'] = report['video'].get('continuation', {}).get(
                    'audio_lead_in_samples', 0)
            if preview:
                # An upscale validates this receipt beside the retained first pass.
                shutil.copyfile(destination.with_suffix('.engine.json'), artifacts / 'first-pass.engine.json')
                from .preview import upscale_reads
                report['preview']['upscale_reads'] = upscale_reads(request['cache'], report['video'], upscaler_checkpoint)
            from .guide_audio import apply_to_report as keep_source_audio, requested as keeps_source_audio
            if keeps_source_audio(media):
                # A preview gets the guide clip's sound too; its upscale reads the retained first pass, not this MP4.
                keep_source_audio(destination, media, report, canvas=canvas)
            try:
                from .slow_cause import for_report
                # What mainly slowed this request, from its own step readings (the page's "mostly slowed by").
                import platform
                import psutil
                report.update(for_report(report['video'], destination.with_suffix('.engine.gpu.csv'),
                                         system=platform.system(), ram_total=psutil.virtual_memory().total,
                                         profile=report.get('profile'), planning=report.get('resource_planning')))
            except Exception:   # noqa: BLE001
                pass
            report['success'] = True
    except BaseException as error:
        from .diagnostic_resources import exception_details
        report['exception'] = exception_details(error)
        error.diagnostic_recorded = True
        report['error'] = repr(error)
        report['error_message'] = str(error)
        report['error_type'] = type(error).__name__
        if hasattr(error, 'details'):
            report['resource_error'] = error.details
        _runtime_libraries(error, report)
        if applied:
            report['tuning']['disabled_after_failure'] = tuning.disable_profile(applied, error)
        raise
    finally:
        processes.restore_handlers(previous)
        if take_token is not None:
            from .policy import _TAKE_EVIDENCE
            _TAKE_EVIDENCE.reset(take_token)
        report['request_seconds'] = time.perf_counter() - started
        if (napped := slept.in_clock(asleep)) is not None:
            report['slept_seconds'] = napped     # part of the seconds above and of a stage's
        receipts = cache_receipts(report)
        if receipts:
            report.setdefault('input_cache', {})['receipts'] = receipts
        from .speed_record import record
        record(destination, report)
        from .report_later import promised
        if report.get('success') is True and promised(destination):
            report['diagnostic_file'] = destination.with_suffix('.debug.json').name
        else:
            diagnostic = write_debug(destination, report)
            if diagnostic:
                report['diagnostic_file'] = diagnostic.name
        save(destination.with_suffix('.request.json'), report)


if __name__ == '__main__':
    main()
