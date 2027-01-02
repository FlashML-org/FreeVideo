"""Torch-free attempt admission, recovery and complete-request observations.

Placement can be retried without changing arithmetic. Chunk changes are search
candidates and need local full-request equivalence, not an OOM exception waiver.
"""
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import time

from . import slept
from .log_tail import last_error, said, tail as log_tail
from .paths import INSTALL_UNREADABLE, data_root
from .slow_cause import weight_wait


class WorkerExit(RuntimeError):
    def __init__(self, code, log, oom_kills=None):
        self.returncode, self.log, self.oom_kills = code, Path(log), oom_kills
        text = self.log.read_text(encoding='utf-8', errors='replace')
        super().__init__('Worker exited %s; see %s\n%s' % (code, log, log_tail(text, 4000)))
        # What kind of failure it is, is read from its last error; the end of the log above is for people and reports.
        self.said, self.traced = last_error(text)

    @property
    def oom_killed(self):
        return worker_exit_oom_killed(self)


def worker_exit_oom_killed(error):
    """Whether the system ended this worker for want of memory, by the kernel's count of such kills since the worker
    started (or the Windows memory status) and not by what its log says."""
    try:
        from .engine_exit import code_text, out_of_memory
        from .exit_diagnostics import exit_reading
        reading = dict(exit_reading(error.returncode), code_text=code_text(error.returncode))
        if error.oom_kills is not None:
            reading['oom_kills_since_start'] = error.oom_kills
        return out_of_memory(reading)
    except Exception:
        return False


def cuda_runtime_error(error):
    """A CUDA runtime error other than an allocation failure anywhere in the
    exception chain, whether or not it is a known sticky error."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        text = said(error).lower()
        if 'cuda error' in text and 'out of memory' not in text:
            return True
        error = error.__cause__ or error.__context__
    return False


def commit_exhausted(error):
    from .diagnostic_resources import commit_exhausted as found
    return found(error)


def commit_limited_allocation(error, failure):
    """A driver-level CUDA allocation failure on Windows with VRAM to spare.

    WDDM charges device allocations to the system commit limit. When that limit
    is spent the driver refuses to map more device memory although the card has
    room: the error is the bare "CUDA error: out of memory" of the runtime, not
    the caching allocator's "CUDA out of memory. Tried to allocate", and the
    device is not near its budget. A worker that keeps serving afterwards
    still holds the commit it charged (about 6 GiB private commit after a
    cleaned-up failure, against 0.03 GiB in a new process) and its device
    mappings are inconsistent: the retry in it failed with "resource already
    mapped" and the worker could not be stopped. WDDM non-local exhaustion is a
    separate case with its own recovery (``nonlocal_exhausted``).
    """
    from .system import windows
    if not windows() or failure.get('kind') != 'gpu_oom' or nonlocal_exhausted(failure):
        return False
    gpu = failure.get('gpu') if isinstance(failure.get('gpu'), dict) else {}
    free = gpu.get('free_bytes')
    if type(free) is not int or free < 2 * 2**30:
        return False
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        text = said(error).lower()
        if 'cuda error: out of memory' in text and 'cuda out of memory' not in text:
            return True
        error = error.__cause__ or error.__context__
    return False


# A CUDA error that may leave the device itself unusable: never retried in the same process or with another placement.
DEVICE_STATE_ERRORS = ('cuda error: unknown error', 'device is lost', 'device lost', 'gpu is lost',
    'illegal memory access', 'device-side assert', 'unspecified launch failure', 'driver shutting down',
    'device has been removed', 'cuda error: launch timeout', 'the launch timed out',
    'cudaerrorillegaladdress', 'cudaerrorunknown',
    'cuda error: an illegal instruction', 'cudaerrorillegalinstruction', 'cuda error: hardware stack error',
    'cudaerrorhardwarestackerror', 'cuda error: invalid program counter', 'cudaerrorinvalidpc')
# Of those, what a process reports when the card went away under it: the computer slept, or the driver was reset; and
# what a card says that went wrong in kernels that run everywhere else (a bad address or instruction). The card itself is
# there again for a new process, and a pass goes on after its last saved step: if it fails again, little was spent on it.
# A failed assertion comes from the numbers it was given and stays final.
CARD_LOST_ERRORS = tuple(text for text in DEVICE_STATE_ERRORS if text != 'device-side assert')


def card_lost(error, failure, metrics):
    """The card went away under the worker and it said so, or the worker was ended without a word."""
    if failure.get('kind') == 'unknown_worker_exit':
        return True
    if failure.get('kind') != 'cuda_error':
        return False
    text = (said(error) + '\n' + str((metrics or {}).get('error', '') if isinstance(metrics, dict) else '')).lower()
    return (any(part in text for part in CARD_LOST_ERRORS)
            and not any(part in text for part in DEVICE_STATE_ERRORS if part not in CARD_LOST_ERRORS))


# How a worker ends that would only end so again: an instruction this processor does not have, a library it cannot load.
SAME_AGAIN_EXITS = (-4, 0xC000001D, 0xC0000135, 0xC0000139, 0xC0000142)


def ended_once(error):
    """A worker that disappeared (another program ended it, or it crashed), so that the same try may well go through.
    Not one the user ended (a closed window, Ctrl+C) or that ended with an error of its own in its log, and not one the
    system may have ended for want of memory: known ones are not an unknown exit (classify_failure), and where the
    system keeps no count of them (macOS) a killed worker may be one."""
    if not isinstance(error, WorkerExit) or type(error.returncode) is not int:
        return False
    code = error.returncode
    if code in (-9, -15) and error.oom_kills != 0:
        return False
    from .engine_exit import by_the_user
    if by_the_user(code):
        return False
    return (code not in SAME_AGAIN_EXITS and code + 2 ** 32 not in SAME_AGAIN_EXITS
            and 'traceback (most recent call last)' not in str(error).lower())


def first_pass_resumable(error, failure, metrics, attempts, artifacts=None):
    """The card was lost before the first pass was whole: one fresh process goes on after its last saved step.

    The placement stays, so the saved steps are this pass's own and the video is the one the uninterrupted run would
    have made; without a saved step (the model was still loading, or the first step running) the pass starts over. After a
    worker that ended without a word in a computer that did not sleep it does so only where the end may have been a
    single one (ended_once). It is not repeated, and a worker that may still own the device never gets it.
    """
    from .decode_resume import completed_sampling, refine_checkpoint_complete
    if getattr(error, 'worker_stop_confirmed', None) is False or not card_lost(error, failure, metrics):
        return False
    if isinstance(metrics, dict) and (metrics.get('success') is True or refine_checkpoint_complete(metrics)
                                      or completed_sampling(metrics)):
        return False
    if failure.get('kind') == 'unknown_worker_exit' and not failure.get('slept_seconds'):
        from .step_resume import step_path
        if not (artifacts and step_path(artifacts).is_file()) and not ended_once(error):
            return False
    return not any(row.get('decision', {}).get('first_pass_resume') for row in attempts)


def second_pass_resumable(error, failure, metrics, attempts):
    """A rejected CUDA call in the second pass, or the card lost during it, first pass retained.

    The retry is one fresh process that loads the retained first pass and goes on
    after the second pass's last saved step with the same placement. A failed
    assertion, an unconfirmed worker stop, a failure after sampling finished
    and any earlier resumed attempt stay final; out-of-memory keeps its own path.
    """
    from .decode_resume import completed_sampling, refine_checkpoint_complete
    if not isinstance(metrics, dict) or getattr(error, 'worker_stop_confirmed', None) is False:
        return False
    if not card_lost(error, failure, metrics):
        recorded = str(metrics.get('error', '')).lower()
        if (failure.get('kind') != 'code_error' or not (cuda_runtime_error(error) or 'cuda error' in recorded)
                or 'out of memory' in recorded):
            return False
    if not refine_checkpoint_complete(metrics) or completed_sampling(metrics):
        return False
    return not any(row.get('decision', {}).get('second_pass_resume') for row in attempts)


def decode_resumable(error, failure, metrics, attempts):
    """A CUDA error after sampling finished and its latents were saved and validated.

    Any CUDA error qualifies, including a lost or unknown device state: the
    retry is one fresh process that loads only the retained latents and decodes
    them with the same placement, so no earlier context is reused and the
    sampling is not repeated. It is not repeated itself, and a worker that may
    still own the device never gets it. Out-of-memory keeps its own path.
    """
    from .decode_resume import completed_sampling
    if getattr(error, 'worker_stop_confirmed', None) is False:
        return False
    if not card_lost(error, failure, metrics):
        recorded = str((metrics or {}).get('error', '')).lower()
        if (failure.get('kind') not in ('cuda_error', 'code_error') or 'out of memory' in recorded
                or not (cuda_runtime_error(error) or 'cuda error' in recorded)):
            return False
    if not completed_sampling(metrics):
        return False
    return not any(row.get('decision', {}).get('decode_resume') for row in attempts)


def kernel_failure_text(text):
    from .kernel_failure import text_says_so
    return text_says_so(text)


def not_finite(text):
    from .finite_steps import text_says_so
    return text_says_so(text)


def local_build_refusal(error, text=None):
    from .local_build import REFUSAL_WORDS, refusal
    return refusal(error) or any(words in (text if text is not None else said(error).lower()) for words in REFUSAL_WORDS)


HELD_UP_EXIT = 76       # the process ended itself: worker.never_ends


def held_up_failure(judge, metrics, kept=None):
    """What the metrics say of a piece of work that `judge` found never to end, in the words of one that was stopped after a piece."""
    from .room.pace import Stopped
    from .step_resume import steps_kept
    stage, _ = key = judge.key
    error = Stopped('sampling' if stage == 'sample' else stage, judge.under_way(), judge.normal(key), judge.over, judge.used)
    said = dict(error=repr(error), failure=classify_failure(error))
    try:
        said['steps_kept'] = steps_kept(metrics, kept)
    except (KeyError, TypeError, ValueError, AttributeError):
        pass    # how many are kept is only said
    return said


def classify_failure(error, metrics=None):
    """Only positively identified resource failures are retriable.

    A GPU error may be the first synchronization point, not the fault origin.
    An unexplained native exit is not reclassified using post-reboot health.
    """
    from .diagnostic_resources import CPU_ALLOCATOR
    from .room.pace import Stopped
    metrics = metrics if isinstance(metrics, dict) else {}
    details = metrics.get('failure', {})
    details = details if isinstance(details, dict) else {}
    cleanup = metrics.get('cleanup_errors', [])
    cleanup = list(cleanup) if isinstance(cleanup, list) else [cleanup]
    attached = getattr(error, 'cleanup_errors', [])
    cleanup += attached if isinstance(attached, list) else [attached]
    text = '\n'.join([said(error), str(metrics.get('error', ''))] + [str(item) for item in cleanup]).lower()
    if any(part in text for part in DEVICE_STATE_ERRORS) or details.get('kind') == 'cuda_error':
        kind, outcome, retry = 'cuda_error', 'discarded', False
    elif getattr(error, 'worker_stop_confirmed', None) is False:
        kind, outcome, retry = 'worker_stop_unconfirmed', 'discarded', False
    elif isinstance(error, KeyboardInterrupt):
        kind, outcome, retry = 'cancelled', 'cancelled', False
    elif isinstance(error, subprocess.TimeoutExpired):
        kind, outcome, retry = 'timeout', 'cancelled', False
    elif (isinstance(getattr(error, 'details', None), dict) and error.details.get('ram_requirement') == 'paging_stop'
          and error.details.get('memory_take')):
        # A run that took other programs' memory (policy.memory_take) and was slowed by paging: it fits without taking,
        # so it is run again planned that way (next_placement), not refused.
        kind, outcome, retry = 'memory_take_paging', 'resource_failure', True
    elif isinstance(getattr(error, 'details', None), dict) and error.details.get('ram_requirement') == 'paging_stop':
        # A run of the memory fallback stopped because paging slowed it (paging_guard): a refusal, not a retry.
        kind, outcome, retry = 'paging_stop', 'resource_failure', False
    elif isinstance(error, Stopped) or details.get('kind') == 'gpu_oom' or 'cuda out of memory' in text or 'cuda error: out of memory' in text:
        kind, outcome, retry = 'gpu_oom', 'resource_failure', True
    elif (isinstance(error, MemoryError) or details.get('kind') == 'ram_pressure' or commit_exhausted(error)
          or CPU_ALLOCATOR.search(text)
          or (isinstance(error, WorkerExit) and error.oom_killed)):
        kind, outcome, retry = 'ram_pressure', 'resource_failure', True
    elif local_build_refusal(error, text):
        # The computer refused a module built on it (Smart App Control, #1373): the same video goes on in a fresh
        # worker on the route that builds nothing here. Not a resource failure: the placement stays.
        kind, outcome, retry = 'local_build_refused', 'discarded', False   # its own try in execute_attempts
    elif kernel_failure_text(text):
        # A kernel did not compile, or the driver refused its compiled file (#1582): nothing is wrong with the card or
        # the placement. The same video goes on in a fresh worker that compiles into a clean folder.
        kind, outcome, retry = 'kernel_failed', 'discarded', False   # its own tries in execute_attempts
    elif not_finite(text):
        # The calculation went wrong and gave no usable numbers. The same video starts over in a fresh worker with
        # PyTorch's own kernels, and nothing it computed before is taken up again.
        kind, outcome, retry = 'not_finite', 'discarded', False   # its own try in execute_attempts
    elif INSTALL_UNREADABLE.lower() in text:
        # The same files are there for the next try: only repairing the installation changes this.
        kind, outcome, retry = 'install_unreadable', 'discarded', False
    elif isinstance(error, WorkerExit) and not (metrics or {}).get('error'):
        kind, outcome, retry = 'unknown_worker_exit', 'discarded', False
    else:
        kind, outcome, retry = 'code_error', 'code_failure', False
    result = dict(kind=kind, outcome=outcome, retryable=retry, reason=str(error))
    if isinstance(details.get('runtime_libraries'), dict):
        # Found by the worker that loaded the libraries; the parent cannot see them.
        result['runtime_libraries'] = details['runtime_libraries']
    held_up = error.record if isinstance(error, Stopped) else details.get('held_up')
    if isinstance(held_up, dict):
        # Stopped because its memory was taken and every layer waited for it: answered as a card that ran out is.
        result['held_up'] = held_up
    allocation = getattr(error, 'freevideo_allocation', details.get('allocation'))
    if isinstance(allocation, dict) and type(allocation.get('fp8_ff_activation_stash_bytes')) is int and allocation['fp8_ff_activation_stash_bytes'] > 0:
        result['allocation'] = {'fp8_ff_activation_stash_bytes': allocation['fp8_ff_activation_stash_bytes']}
    from .diagnostic_resources import exception_details
    captured = exception_details(error)
    result['exception'] = details.get('exception') or captured
    if details.get('exception') and captured:
        result['controller_exception'] = captured
    # Preserve the worker's failure-time evidence when the controller wraps its
    # exit; the controller's CUDA context cannot reconstruct these readings.
    for key in ('gpu', 'memory', 'memory_collection_error', 'not_finite'):
        if key in details:
            result[key] = details[key]
    device_memory = metrics.get('device_memory', details.get('device_memory'))
    if kind == 'gpu_oom' and isinstance(device_memory, dict):
        result['device_memory'] = device_memory
    telemetry = getattr(error, 'telemetry', None)
    if kind == 'ram_pressure' and isinstance(telemetry, dict) and isinstance(telemetry.get('ram_guard'), dict):
        # Preserve the actual monitor decision; recovery must not parse rounded
        # GiB values out of an exception or mistake commit/RSS for working RAM.
        result['ram_guard'] = {key: telemetry['ram_guard'].get(key) for key in
            ('reasons', 'working_bytes', 'budget_bytes', 'available_bytes', 'emergency_floor_bytes',
             'physical_available_bytes', 'commit_available_bytes') if key in telemetry['ram_guard']}
    if isinstance(error, WorkerExit) and isinstance(telemetry, dict):
        # The worker is gone; these are the controller's readings at its start and at its exit.
        from .exit_diagnostics import clean_reading, clean_sample
        if isinstance(telemetry.get('worker_exit'), dict):
            result['worker_exit'] = clean_reading(telemetry['worker_exit'])
        if isinstance(telemetry.get('memory_at_start'), dict):
            result['memory_at_start'] = clean_sample(telemetry['memory_at_start'])
    if cleanup:
        result['cleanup_evidence'] = [str(item) for item in cleanup]
    if getattr(error, 'worker_stop_confirmed', None) is False:
        result['worker_stop_error'] = getattr(error, 'worker_stop_error', 'Worker exit could not be confirmed')
    return result


def history_path():
    return data_root() / 'resource-history.sqlite3'


def benchmark_allocator_limit(profile, explicit_gib, hardware):
    """Resolve the actually enforced optional cap before any model is loaded.

    An explicit CLI value overrides a saved profile. Profile byte values stay
    integers; silently rounding malformed metadata could fingerprint a cap that
    the worker does not enforce. This helper performs no device calls.
    """
    if explicit_gib is not None:
        if (type(explicit_gib) not in (int, float) or not math.isfinite(explicit_gib)
                or explicit_gib <= 0):
            raise ValueError('--allocator-limit-gib must be positive and finite')
        requested = explicit_gib * 2**30
        if not math.isfinite(requested):
            raise ValueError('--allocator-limit-gib exceeds representable memory capacity')
        value = round(requested)
    else:
        value = profile.get('benchmark_allocator_limit_bytes')
    if value is None:
        return None
    if type(value) is not int or value <= 0:
        raise ValueError('Benchmark allocator limit must be positive integer bytes')
    observed = hardware.to_dict() if hasattr(hardware, 'to_dict') else hardware
    total = observed.get('vram_total')
    if type(total) not in (int, float) or not math.isfinite(total) or total <= 0:
        raise ValueError('Detected physical VRAM is required for an explicit allocator cap')
    if value > total:
        raise ValueError('Benchmark allocator limit exceeds detected physical VRAM')
    return value


def demonstrated_ram_bytes(history, identity, canvas):
    """Largest RAM peak a complete verified request reached on this machine.

    Only the weight cache may use this, and only because it is a measurement
    of this machine rather than an assumption about it. Every fence is already
    enforced elsewhere and relied on here:

    * ``observations`` filters ``state='success'`` and exact-matches the whole
      software identity -- GPU UUID and driver, system, capability, package
      versions, kernel overlay, model manifest, and the digest of all 34
      compute source files. A different build or device cannot contribute.
    * ``complete_observation`` is the only writer, and it refuses anything
      that is not a finished sampling plan with matching geometry and
      verified retained frames and audio: "A probe or incomplete sample
      cannot become a resource observation."
    * The geometry is matched here as well, because a RAM peak scales with
      the request.
    * The recorded RAM metric must match the one this platform reports now.
      Windows measures a private working set and Linux a guard PSS; a peak
      read under one metric says nothing about capacity under the other, and
      'unknown' says nothing at all.

    Returns None when this machine has no such evidence, which leaves the
    plan exactly as it would have been.
    """
    if history is None or identity is None or canvas is None:
        return None
    keys = ('width', 'height', 'frames', 'fps')
    try:
        from .ram import ProcessMemory
        metric = ProcessMemory().sample(os.getpid()).get('ram_guard_metric')
        rows = history.observations(identity=identity, limit=512, include_details=False)
    except Exception:
        # Planning must not fail because the local history or a live sample is
        # unreadable; it falls back to the reported availability.
        return None
    if not metric or metric == 'unknown':
        return None
    peaks = []
    for row in rows:
        geometry = row.get('geometry') or {}
        if any(geometry.get(key) != canvas.get(key) for key in keys):
            continue
        observation = row.get('observation') or {}
        if observation.get('ram_metric') != metric:
            continue
        peak = observation.get('ram_peak_bytes')
        if type(peak) is int and peak > 0:
            peaks.append(peak)
    return max(peaks) if peaks else None


def demonstrated_local_ram(hardware, args, canvas):
    """Best-effort wrapper: never let this reduce a plan to an exception.

    Planning has to work on a machine with no history, no readable history, no
    prepared cache and no stable GPU UUID. Every one of those simply means
    there is no evidence, which is the same as a first run.
    """
    cache = getattr(args, 'cache', None)
    if cache is None:
        return None
    try:
        from .resource_history import ResourceHistory
        return demonstrated_ram_bytes(ResourceHistory(history_path()),
                                      local_identity(hardware, cache, (getattr(args, 'weight_delta', None) or (None, None))[1]), canvas)
    except Exception:
        return None


def local_identity(hardware, cache, weight_delta=None):
    """Exact software identity for comparable performance measurements.

    `weight_delta`: the SHA-256 of the change an acceleration LoRA makes to these weights (weight_delta), or None. The change is
    no part of the prepared model's own files, and takes host memory of its own: what was measured with one says nothing of
    another. Without one the identity is the one of earlier versions."""
    from .tuning import COMPUTE_FILES, digest, package_versions
    from .kernel_capabilities import identity as kernel_identity
    observed = hardware.to_dict()
    uuid = observed.get('gpu_uuid')
    if not uuid:
        visible = os.environ.get('CUDA_VISIBLE_DEVICES', '').split(',')[0]
        if visible.startswith('GPU-'):
            uuid = visible
    if not uuid:
        raise ValueError('A stable GPU UUID is required to retain local failure history.')
    package = Path(__file__).parent
    kernels = kernel_identity(hardware)
    return dict(gpu={'uuid': uuid, 'name': observed['gpu_name'],
                     'driver_version': observed.get('driver_version', '')},
                system=observed.get('system', platform.system()), capability=list(observed['capability']),
                identity_schema=1, dependency_manifest_sha256=digest(package/'dependencies.json'),
                manifest_sha256=digest(Path(cache)/'manifest.json'),
                engine_packages=package_versions(),
                kernel_packages=kernels['packages'],
                source_sha256={name: digest(package/name) for name in COMPUTE_FILES},
                **({'weight_delta': weight_delta} if weight_delta else {}))


def attempt_geometry(canvas, engine, text_tokens=None):
    value = dict(canvas, steps=engine.get('steps', 8), task=engine.get('task', 't2va'))
    if text_tokens is not None:
        value['text_tokens'] = text_tokens
    return value


def reduced_pinning(profile, failure, phase, previous_ram_retries):
    """One measured partial reduction before the minimal-memory fallback."""
    guard = failure.get('ram_guard')
    if previous_ram_retries or phase not in ('load', 'sample') or not isinstance(guard, dict):
        return None
    if guard.get('reasons') != ['working_memory_budget']:
        return None
    keys = ('working_bytes', 'budget_bytes', 'available_bytes', 'emergency_floor_bytes')
    if any(type(guard.get(k)) not in (int, float) or not math.isfinite(guard[k]) or guard[k] < 0 for k in keys):
        return None
    engine = profile['engine']
    pin = engine.get('pin_host_gb', 0.)
    if type(pin) not in (int, float) or not math.isfinite(pin) or pin <= 0:
        return None
    pin *= 1e9
    deficit = guard['working_bytes'] - guard['budget_bytes']
    if (deficit <= 0 or deficit > .25 * guard['budget_bytes']
            or guard['available_bytes'] < guard['emergency_floor_bytes'] + 2 * 2**30):
        return None
    # Leave useful weights resident in host memory; do not jump from a 0.11
    # GiB overflow to zero pinned weights on a 56 GiB Windows host. A complete
    # layer is the unit of pinning. This is a retry candidate, not a fit proof.
    from .policy import BLOCK_BYTES
    release = math.ceil(max(2 * 2**30, deficit + 2**30, .15 * pin) / BLOCK_BYTES) * BLOCK_BYTES
    remaining = max(0, pin - release)
    if remaining < 2 * BLOCK_BYTES:
        return None
    return remaining / 1e9, dict(mode='partial-pinning-reduction', observed_overflow_bytes=deficit,
        planned_release_bytes=release, retained_pin_budget_bytes=remaining,
        reason='Only the working-memory budget was exceeded and system headroom remains. '
               'Retain host caches with a smaller pin budget; a second RAM failure uses the bounded streaming fallback.')


def commit_shortfall(failure):
    """Commit headroom left when it, not physical RAM, ended the request; else None.

    Windows charges the GPU's reserved memory to commit, so resident weights
    are part of what ran out. The guard saw less commit headroom than physical
    memory and the emergency floor was crossed on that reading.
    """
    guard = failure.get('ram_guard')
    if not isinstance(guard, dict) or 'system_or_commit_pressure' not in (guard.get('reasons') or ()):
        return None
    commit, physical = guard.get('commit_available_bytes'), guard.get('physical_available_bytes')
    if any(type(value) not in (int, float) or not math.isfinite(value) or value < 0 for value in (commit, physical)):
        return None
    return commit if commit < physical else None


def nonlocal_exhausted(failure):
    """A CUDA out-of-memory raised while the WDDM non-local budget, not VRAM, was full.

    Page-locked host memory counts against that budget. A 20 s request failed
    with non-local usage at 13.14 of 13.24 GiB, 10.68 GiB of VRAM free and no
    caching-allocator OOM; the failed allocation itself is not in the usage.
    A 1920x1088 request failed with usage at 13.9 of 15.2 GiB: the allocation
    that did not fit was the 2 GiB residual buffer, so the margin is the pin
    reserve rather than one GiB.
    """
    gpu = failure.get('gpu') if isinstance(failure.get('gpu'), dict) else {}
    values = [gpu.get(key) for key in ('nonlocal_budget_bytes', 'nonlocal_usage_bytes',
                                       'local_budget_bytes', 'local_usage_bytes')]
    if not all(type(value) is int and value >= 0 for value in values) or not values[0]:
        return False
    budget, usage, local_budget, local_usage = values
    from .windows_gpu_memory import NONLOCAL_PIN_RESERVE
    return (usage >= budget - NONLOCAL_PIN_RESERVE and local_usage <= local_budget - 2 * 2**30
            and not gpu.get('allocator_ooms'))


def ran_out_beside_decoding(failure, metrics):
    """Sampling ran out of card memory while the decoders that were loaded beside it (decode_ahead) lay there too."""
    metrics = metrics if isinstance(metrics, dict) else {}
    ahead = metrics.get('decode_ahead')
    if failure['kind'] != 'gpu_oom' or metrics.get('phase') != 'sample' or not isinstance(ahead, dict) or nonlocal_exhausted(failure):
        return False
    parts = [part for part in (ahead.get('sound'), ahead.get('decoder')) if isinstance(part, dict)]
    if any(part.get('state') == 'dropped' and part.get('reason') == 'gpu_memory' for part in parts):
        return False        # given back before: sampling ran out without them
    return any(part.get('state') not in (None, 'skipped') for part in parts)


# Compute partitions a sampling OOM may shrink once placement is exhausted.
# Smaller slices change floating-point reduction order, never the requested
# video: geometry, frames, steps, seed, precision and attention backend stay.
# A 6 GiB RTX 3060 Laptop (2026.10.4.15209) completed the 288x480 first pass of
# a 544x960 two-pass request, then the 544x960 second pass ran out of memory
# in the VDN linear branch with zero resident blocks; with no smaller
# placement left the whole 13-minute request failed. Those branch states scale
# with frames x heads x head_dim^2, not with tokens, so a smaller canvas does
# not shrink them, while a smaller head group does.
#
# Only the head group moves the peak. Measured on int8 1344x768x243 second
# passes (0.3.3 code, host outputs): 4 -> 2 heads took the peak from 2.83 to
# 2.64 GiB, while window_batch 1, ff_chunk 512 and projection_chunk 512 each
# left it at 2.83 GiB; a smaller window batch also changes the arithmetic.
# Recovery therefore halves the head group and keeps every other partition.
COMPUTE_RECOVERY = (
    # Keep attention outputs on the GPU first: host outputs cost 19-36% of
    # sampling time in the small band.
    dict(head_chunk='half', head_parallelism=1),
    # The smallest bounded path: one head at a time, attention outputs in
    # grouped host buffers and the residual stream staged in host memory.
    dict(head_chunk=1, head_parallelism=1,
         attention_cpu_outputs=True, grouped_attention_outputs=True, residual_offload=True),
)
COMPUTE_RECOVERY_KEYS = ('head_chunk', 'ff_chunk', 'projection_chunk', 'window_batch', 'head_parallelism',
                         'attention_cpu_outputs', 'grouped_attention_outputs', 'residual_offload')
# Absent options run with these values; a chunk of 0 is unchunked, the widest.
COMPUTE_DEFAULTS = dict(window_batch=1, head_parallelism=1)


# One activation of the whole sequence is rows x 5376 channels x 2 bytes (bf16).
# A refused allocation of at least the video rows' worth does not shrink with
# the head group; the group only sizes the per-head workspaces.
SEQUENCE_ROW_BYTES = 5376 * 2
HEAD_GROUP_KEYS = ('head_chunk', 'head_parallelism')


def sequence_sized_failure(failure, canvas):
    """The refused allocation is at least one whole-sequence activation."""
    rows = (canvas or {}).get('video_tokens')
    if type(rows) is not int or rows <= 0:
        return False
    exceptions = failure.get('exception')
    for item in exceptions if isinstance(exceptions, list) else []:
        size = item.get('requested_allocation_bytes') if isinstance(item, dict) else None
        if type(size) is int and size >= rows * SEQUENCE_ROW_BYTES:
            return True
    return False


def compute_recovery(engine, fixed_heads=False):
    """The next smaller compute partition for the bounded inference path, or None.

    Integers only shrink and flags only switch on, so recovery never widens a
    partition that already failed. ``fixed_heads`` leaves the head group alone
    and offers only the remaining partitions and flags.
    """
    if engine.get('inference_kernels') is not True or type(engine.get('head_chunk')) is not int or engine['head_chunk'] <= 0:
        return None
    for rung in COMPUTE_RECOVERY:
        updates = {}
        for name, target in rung.items():
            if fixed_heads and name in HEAD_GROUP_KEYS:
                continue
            current = engine.get(name, COMPUTE_DEFAULTS.get(name))
            if target == 'half':
                # Once: a group of 2 or fewer heads goes on to the bounded rung.
                target = current // 2 if type(current) is int and current >= 4 else current
            if type(target) is bool:
                if current is not True:
                    updates[name] = True
            elif type(current) is not int or current <= 0 or current > target:
                updates[name] = target
        if updates:
            return updates
    return None


# A recovered request that peaked at most this share of its GPU budget had room
# for the partitions that failed: the failure was transient (other applications,
# fragmentation), so the next identical request tries the planned partitions.
REPROBE_PEAK_SHARE = .85
# What two runs of one video share when the partitions of one say something of the other, with the value an absent name has.
SAME_WORK = (('attention', 'dense'), ('step_cache', None))


def read_exposure(metrics):
    """Read time per step the GPU waited for in its slower pass, with the drive's rate: what policy.memory_take_cap reads.

    What the GPU waited for is slow_cause.weight_wait. The rate is the bytes the process read from the drive during
    sampling over the staging time. None when a pass has no offload record or nothing was read.
    """
    worst, staged, steps = 0., 0., 0
    for sampled in metrics.get('sampling_passes') or []:
        offload, count = sampled.get('offload'), len(sampled.get('step_seconds') or [])
        if not isinstance(offload, dict) or not count:
            return None
        waited, stage = weight_wait(offload), offload.get('host_stage_seconds') or 0.
        if waited is None:
            return None
        worst, staged, steps = max(worst, waited / count), staged + stage, steps + count
    reads = [((step.get('process_delta') or {}).get('read_bytes'))
             for step in (metrics.get('sampling_memory') or {}).get('steps') or []]
    if not steps or staged <= 0 or not reads or any(type(value) is not int or value < 0 for value in reads) or not sum(reads):
        return None
    return dict(exposed_seconds_per_step=worst, read_bytes_per_second=sum(reads) / staged, steps=steps)


def recovered_compute(profile, history, identity, canvas):
    """Start with the compute partitions this machine needed for the same request.

    Only a verified complete request counts whose attempt was a
    compute-partition recovery, with the identical software identity and
    geometry, so a request that failed once does not fail first every time.
    The partitions only shrink, and only while the budget is not more than
    0.5 GB above the recovered one; every other plan stays exactly as chosen.
    A recovery whose measured peak left room (REPROBE_PEAK_SHARE) is not kept:
    the next request tries the planned partitions once more, and only a failure
    of that retry makes the recovered partitions stick.
    """
    decision = dict(applied=False)
    engine = profile.get('engine') or {}
    if history is None or identity is None or canvas is None or compute_recovery(engine) is None:
        return profile, decision
    try:
        rows = history.observations(identity=identity, geometry=attempt_geometry(canvas, engine),
                                    limit=16, include_details=True)
    except Exception:
        return profile, decision  # Unreadable history is the same as none.
    for row in reversed(rows):
        evidence = ((row.get('details') or {}).get('decision_evidence') or {})
        config = row.get('config') or {}
        observed = config.get('engine') or {}
        budget = config.get('gpu_budget_gb')
        if any(observed.get(name, usual) != engine.get(name, usual) for name, usual in SAME_WORK):
            continue        # another attention, or a step cache: other memory beside the same video
        if (evidence.get('numerical_class') != 'compute-partition' or type(budget) not in (int, float)
                or profile.get('gpu_budget_gb', 0) > budget + .5):
            continue
        updates = {}
        for name in COMPUTE_RECOVERY_KEYS:
            value, current = observed.get(name), engine.get(name, COMPUTE_DEFAULTS.get(name))
            if type(value) is bool:
                if value and current is not True:
                    updates[name] = True
            elif type(value) is int and value > 0 and (type(current) is not int or current <= 0 or value < current):
                updates[name] = value
        # Eight heads by the count did not fit, in either pass: the tables' own group for both.
        four = four_heads(profile) or dict(copy.deepcopy(profile), policy=dict(profile.get('policy') or {}, four_heads=True)) \
            if evidence.get('four_heads') else None
        if not updates and four is None:
            return profile, decision
        peak = (row.get('observation') or {}).get('peak_reserved_bytes')
        if (type(peak) is int and peak <= REPROBE_PEAK_SHARE * budget * 1e9
                and not evidence.get('after_reprobe')):
            return profile, dict(applied=False, reprobe=True, source_attempt=row.get('id'),
                                 reason='The recovered request peaked at %.2f of its %.2f GB budget; '
                                        'try the planned partitions again.' % (peak / 1e9, budget))
        value = four or copy.deepcopy(profile)
        value['engine'].update(updates)
        if isinstance(value.get('policy'), dict):
            value['policy']['engine'] = dict(value['engine'])
        return value, dict(applied=True, source_attempt=row.get('id'), changes=updates, **({} if four is None else {'four_heads': True}),
                           numerical_class='compute-partition',
                           reason='A complete request with this geometry needed these partitions on this machine.')
    return profile, decision


def next_placement(profile, failure, phase, canvas=None, *, previous_ram_retries=0, previous_gpu_retries=0,
                   sampling_complete=False):
    """Bounded recovery after a resource failure; never change the request.

    Free activation space in one useful step instead of spending many full
    requests lowering residency two blocks at a time. Placement comes first.
    When a sampling OOM leaves no smaller placement, shrink compute partitions
    (``COMPUTE_RECOVERY``): a slightly different rounding is better than no
    video. This is recovery only; success does not declare the fallback faster
    than the initial candidate.
    """
    value = copy.deepcopy(profile)
    engine, decoder = value['engine'], value['decoder']
    changes = {}
    resume_finalization = phase == 'sample_finalize' and sampling_complete
    ram_recovery = None
    allocation = failure.get('allocation')
    stash_bytes = allocation.get('fp8_ff_activation_stash_bytes') if isinstance(allocation, dict) else None
    recompute_recovery = (failure['kind'] == 'gpu_oom' and phase == 'sample'
        and type(stash_bytes) is int and stash_bytes > 0
        and engine.get('inference_kernels') and engine.get('ff_chunk', 0) > 0
        and engine.get('linear_compute', 'native-fp8') == 'native-fp8' and not engine.get('fp8_ff_recompute'))
    def change(section, name, new):
        options = engine if section == 'engine' else decoder
        if options.get(name) != new:
            changes[section+'.'+name] = {'from': options.get(name), 'to': new}
            options[name] = new
    host_pins = failure['kind'] == 'gpu_oom' and nonlocal_exhausted(failure)
    compute = None
    heads_fixed = False
    if failure['kind'] == 'gpu_oom':
        if phase == 'sample' and engine.get('step_cache') == 'fbcache' and not host_pins:
            # Its two packed residuals are the newest GPU allocation in the
            # pass; sample every step in full before moving any weights.
            changes['engine.step_cache'] = {'from': 'fbcache', 'to': None}
            del engine['step_cache']
        elif host_pins and phase in ('load', 'sample') and (engine.get('pin_host_gb', 0.) > 0 or engine.get('pin_host_weights')):
            # Page-locked memory ran out, not VRAM: return pinned weights and
            # keep every GPU setting. Halve once, then pin nothing.
            change('engine', 'pin_host_gb', 0. if previous_gpu_retries else round(engine.get('pin_host_gb', 0.) / 2, 3))
            for name in ('pin_host_weights', 'preload_host'):
                if engine.get(name):
                    change('engine', name, False)
        elif recompute_recovery:
            # Keep the up/down GEMM row shapes, FP8 global scale and requested
            # output. Only regenerate identical FF tiles instead of stashing
            # the full intermediate matrix which actually failed to allocate.
            change('engine', 'fp8_ff_recompute', True)
        elif phase == 'decode' or resume_finalization:
            if host_pins:
                change('decoder', 'pin_weights', False)
            change('decoder', 'offload', True)
            change('decoder', 'prefetch', False)
            change('decoder', 'stream_output', True)
            if decoder.get('resident_blocks', 0):
                change('decoder', 'resident_blocks', 0)
            if value['inference_ram_budget_gb'] * 1e9 < 14 * 2**30:
                change('decoder', 'stream_weights', True)
                change('decoder', 'pin_weights', False)
                change('decoder', 'preload', False)
        else:
            if engine.get('head_parallelism', 1) > 1:
                # First remove extra simultaneous workspaces. Keep all GPU
                # weights and the original arithmetic partitions on this retry.
                change('engine', 'head_parallelism', 1)
            else:
                memory = failure.get('device_memory', {})
                limit = memory.get('effective_allocator_limit_bytes')
                resident = engine.get('resident_blocks', 0)
                from .policy import BLOCK_BYTES
                partial = (not previous_gpu_retries and memory.get('windows_allocator_limit_enforced') is True
                           and type(limit) is int and limit > 0 and type(resident) is int and resident > 0)
                if partial:
                    # The first allocator OOM frees a useful workspace, not all
                    # 50 weights. Full residency gains transfer slots when it is
                    # reduced: budget those too. This is a measured-failure
                    # recovery candidate, not a claim about the optimal count.
                    blocks = math.ceil(max(2 * 2**30, .1 * limit) / BLOCK_BYTES)
                    if resident == 50:
                        blocks += 2
                    change('engine', 'resident_blocks', max(0, resident - blocks))
                    if resident < blocks:       # not that many to give: the second transfer slot goes with them
                        change('engine', 'prefetch', False)
                else:
                    change('engine', 'resident_blocks', 0)
                    change('engine', 'prefetch', False)
                # This route retains the exact arithmetic partitions used by
                # the bounded small-card profile; only residual storage moves.
                # Unknown/other chunk configurations remain independent trials.
                if (engine.get('inference_kernels') and engine.get('head_chunk') == 2
                        and engine.get('ff_chunk') == 512 and engine.get('projection_chunk') == 512
                        and engine.get('attention_cpu_outputs') and engine.get('grouped_attention_outputs')
                        and engine.get('window_batch', 1) == 1):
                    change('engine', 'residual_offload', True)
                if not changes and phase == 'sample':
                    # A whole-sequence buffer that already failed with a group of two or
                    # fewer heads does not shrink with the group: the retry would only
                    # repeat the completed steps and fail in the same place.
                    heads_fixed = (type(engine.get('head_chunk')) is int and engine['head_chunk'] <= 2
                                   and sequence_sized_failure(failure, canvas))
                    compute = compute_recovery(engine, fixed_heads=heads_fixed)
                    for name, new in (compute or {}).items():
                        change('engine', name, new)
                # Offloading more GPU weights must not turn the next attempt
                # into a whole-model RAM allocation on a 16 GiB machine.
                from .system import weight_cache_headroom, residual_host_headroom
                ram = value['inference_ram_budget_gb'] * 1e9
                weights = (50 - engine['resident_blocks']) * BLOCK_BYTES
                working = (2 if engine.get('attention_cpu_outputs') else .5) * 2**30
                residual_host = residual_host_headroom(canvas) if engine.get('residual_offload') else 0
                working += residual_host
                if weights + working + 2 * 2**30 > ram:
                    change('engine', 'stream_weights', True)
                    host = weight_cache_headroom(system=value.get('policy', {}).get('hardware', {}).get('system', 'unknown'),
                        streamed=True, cpu_outputs=engine.get('attention_cpu_outputs', False), canvas=canvas)
                    host += residual_host
                    limit = max(0, min(weights, ram - host)) / 1e9
                    change('engine', 'pin_host_gb', min(engine.get('pin_host_gb', 0.), limit))
                    for name in ('pin_host_weights', 'preload_host'):
                        if engine.get(name):
                            change('engine', name, False)
                elif partial and not engine.get('preload_host') and not engine.get('pin_host_weights'):
                    from .system import HOST_WEIGHT_HEADROOM
                    added = (resident - engine['resident_blocks']) * BLOCK_BYTES
                    pins = engine.get('pin_host_gb', 0.) * 1e9 + added
                    change('engine', 'pin_host_gb', round(max(0, min(weights, ram - HOST_WEIGHT_HEADROOM, pins))/1e9, 3))
    elif failure['kind'] in ('ram_pressure', 'memory_take_paging'):
        # memory_take_paging: the pins that took other programs' memory made the system page; the retry is planned
        # without taking (generate turns policy.memory_take off for the rest of the request), so every host pin goes.
        partial = failure['kind'] == 'ram_pressure' and reduced_pinning(value, failure, phase, previous_ram_retries)
        if partial:
            amount, ram_recovery = partial
            change('engine', 'pin_host_gb', amount)
            # Legacy all-host modes would bypass a bounded partial budget.
            for name in ('preload_host', 'pin_host_weights'):
                if engine.get(name):
                    change('engine', name, False)
        else:
            for name in ('pin_host_gb', 'preload_host', 'pin_host_weights'):
                if name in engine:
                    change('engine', name, 0. if name == 'pin_host_gb' else False)
            change('engine', 'prefetch', False)
            change('engine', 'stream_weights', True)
            for name in ('pin_weights', 'preload', 'prefetch'):
                if name in decoder:
                    change('decoder', name, False)
            change('decoder', 'stream_output', True)
            if decoder.get('offload'):
                change('decoder', 'stream_weights', True)
        left = commit_shortfall(failure)
        if left is not None and phase in ('load', 'sample') and engine.get('resident_blocks', 0) > 0:
            # Fewer pins did not return GPU commit. Leave 2 GiB of commit
            # headroom by streaming that many resident blocks instead.
            from .policy import BLOCK_BYTES
            blocks = max(1, math.ceil(max(0, 2 * 2**30 - left) / BLOCK_BYTES))
            change('engine', 'resident_blocks', max(0, engine['resident_blocks'] - blocks))
    if not changes and resume_finalization and failure['kind'] in ('gpu_oom', 'ram_pressure'):
        # A fresh decode worker never loads the transformer whose finalization
        # failed. This single transition remains within the normal retry bound.
        return value, dict(reason='Reuse completed sampling in a fresh decoder worker after sampler finalization failed.',
                           changes={}, numerical_class='placement-only', measurement=failure,
                           ram_recovery=ram_recovery)
    if failure['kind'] == 'memory_take_paging':
        # Also with no pin to return (the taking only raised the budgets): the retry's budgets come without it.
        if 'policy' in value:
            value['policy'].update(engine=dict(engine), decoder=dict(decoder))
        return value, dict(reason='Paging slowed the run that counted other programs\' memory; run again planned '
                                  'without counting it. Geometry, steps, seed and precision are preserved.',
                           changes=changes, numerical_class='placement-only', measurement=failure,
                           memory_take_off=True)
    if not changes:
        if heads_fixed:
            return None, {'reason': 'The refused allocation is a whole-sequence buffer that a smaller head group '
                                    'does not shrink, and no other placement or partition is left.', 'changes': {}}
        return None, {'reason': 'No further placement or compute-partition recovery is available.', 'changes': {}}
    if 'policy' in value:
        value['policy'].update(engine=dict(engine), decoder=dict(decoder))
    cause = 'page-locked memory exhausted the WDDM non-local budget' if host_pins else failure['kind']
    if compute:
        return value, dict(reason='Fresh worker after %s with no smaller placement left; use smaller compute '
                                  'partitions. Geometry, steps, seed, precision and attention are preserved; '
                                  'floating-point reduction order may differ.' % cause, changes=changes,
                           numerical_class='compute-partition', measurement=failure, ram_recovery=ram_recovery)
    return value, dict(reason='Fresh worker after %s; preserve geometry, steps, seed, precision, '
                             'attention and chunk arithmetic.' % cause, changes=changes,
                       numerical_class='same-shape-ff-recompute' if recompute_recovery else 'placement-only',
                       measurement=failure, ram_recovery=ram_recovery)


def floor_placement(profile, kind='gpu_oom'):
    """The profile with every memory-saving setting that leaves the arithmetic as it is, or None when it already has them.

    The last try after the ladder is used up. For a card that ran out (gpu_oom): no resident blocks, nothing read
    ahead, one head group at a time, the decoder streamed. For host memory (ram_pressure) the resident blocks stay on
    the card, since taking them off would leave more of the weights in host memory: nothing pinned or preloaded, the
    weights streamed, nothing read ahead. Chunk sizes stay as they are, so the numbers do not change."""
    updated = copy.deepcopy(profile)
    engine, decoder = updated.get('engine', {}), updated.get('decoder', {})
    if kind == 'ram_pressure':
        wanted = (('engine', engine, dict(pin_host_gb=0., pin_host_weights=False, preload_host=False,
                                          prefetch=False, stream_weights=True)),
                  ('decoder', decoder, dict(stream_weights=True, pin_weights=False, preload=False, prefetch=False,
                                            stream_output=True)))
    else:
        wanted = (('engine', engine, dict(resident_blocks=0, prefetch=False, head_parallelism=1)),
                  ('decoder', decoder, dict(offload=True, stream_output=True, resident_blocks=0, prefetch=False)))
    changed = False
    for _, section, values in wanted:
        for name, new in values.items():
            if name in section and section[name] != new:
                section[name] = new
                changed = True
    return updated if changed else None


def smallest_placement(profile, failure, canvas=None, *, tries=0):
    """Where the ladder ends for a card that ran out while sampling, or None where it is there. It goes down a part at a time and its tries are
    counted: a large video on a small card would be given up before it came to what fits."""
    value = profile
    for more in range(16):
        after, _ = next_placement(value, failure, 'sample', canvas, previous_gpu_retries=tries + more)
        if after is None or after == value:
            break
        value = after
    return value if value != profile else None


def four_heads(profile, first_pass=None):
    """The profile with the tables' own four heads where the pass that failed was planned with eight by the count
    (step_budget.eight_heads), or None where it was not. `first_pass`: its policy, where that is the pass that failed. Everything else
    stays: `four_heads` in the profile's policy also plans the first pass with four."""
    failed = first_pass['profile'] if first_pass else profile
    if not (failed.get('policy') or {}).get('counted_heads') or failed['engine'].get('head_chunk') != 8:
        return None
    value = copy.deepcopy(profile)
    policy = value.setdefault('policy', {})
    if policy.pop('counted_heads', False):
        value['engine']['head_chunk'] = 4
        if isinstance(policy.get('engine'), dict):
            policy['engine']['head_chunk'] = 4
    policy['four_heads'] = True
    return value


def execute_attempts(history, identity, profile, canvas, launch, *,
                     validate, archive, report, persist, max_retries=2, automatic=True,
                     prepare=None, on_retry=None):
    """Run one complete request in fresh children, retaining every failed attempt.

    Callbacks make process death, OOM and promotion testable without a tensor
    runtime. ``begin`` commits before ``launch`` is invoked. No exception handler
    uses failed measurements to certify a profile.
    """
    current = copy.deepcopy(profile)
    from . import held_budget
    from .diagnostic_resources import attempt_metrics
    if type(max_retries) is not int or not 0 <= max_retries <= 2:
        raise ValueError('Resource retries must be an integer between zero and two.')
    report.setdefault('resource_attempts', [])
    evidence = {'reason': 'Initial automatic placement' if automatic else 'Explicit reproducible profile'}
    rescue, failure_kind, first_oom = False, None, None
    portable = bool(current.get('portable'))   # the route that builds nothing here: one try of its own
    smallest = False     # the end of the ladder where its tries were used up before it: a try of its own
    lifted = False       # the last placement again without the limit other programs' memory set: a try of its own
    recompiled = False   # kernels compiled again in a clean folder: one try of its own
    alone = False   # sampling without the decoders beside it: one try of its own
    narrowed = False   # four heads where eight were planned by the count: one try of its own
    sampled_again = beside = False   # numbers that went wrong: one try of its own, `beside` the portable route's
    from .resource_history import settle
    index, first_started = -1, None
    while True:
        index += 1
        if index > max_retries + rescue + smallest + lifted + recompiled + alone + narrowed + beside + (portable and not profile.get('portable')):
            break
        if prepare is not None:
            prepare(current)
        evidence['request_artifacts'] = report.get('artifacts')
        if report.get('fast_tier'):
            evidence['fast_tier'] = report['fast_tier']['mode']
        if report.get('weight_delta'):
            evidence['acceleration'] = True
        if report.get('resource_prediction') is not None:
            evidence['prediction'] = copy.deepcopy(report['resource_prediction'])
        geometry = attempt_geometry(canvas, current['engine'])
        config = current
        attempt = history.begin(identity, config, geometry, purpose='generation',
                                evidence=evidence)
        row = dict(id=attempt, profile=copy.deepcopy(current), state='started', decision=evidence)
        report['resource_attempts'].append(row)
        report['profile'] = current
        started, asleep = time.perf_counter(), slept.total()
        if first_started is None:
            first_started = started
        else:
            # The attempts before this one, with the stops and waits after them: the engine's own timers know only this one.
            report['earlier_attempts_seconds'] = started - first_started
        persist()
        try:
            metrics, telemetry = launch(current, attempt)
            observation = validate(metrics, telemetry, current)
        except BaseException as error:
            metrics = getattr(error, 'metrics', None)
            failure = classify_failure(error, metrics)
            details = dict(failure)
            if isinstance(metrics, dict):
                details['failed_phase'] = metrics.get('phase')
            telemetry = getattr(error, 'telemetry', None)
            if isinstance(telemetry, dict):
                details['incomplete_resource_observations'] = telemetry
                row['resources'] = telemetry
            row['phase'] = metrics.get('phase', 'unknown') if isinstance(metrics, dict) else 'unknown'
            row['seconds'] = time.perf_counter() - started
            if (napped := slept.since(asleep)) is not None:
                row['slept_seconds'] = details['slept_seconds'] = failure['slept_seconds'] = napped
            if isinstance(metrics, dict):
                row['metrics'] = attempt_metrics(metrics)
                details['completed_steps'] = row['metrics']['completed_steps']
            recorded = settle(history, attempt, failure['outcome'], details=details) or {}
            row.update(state=failure['outcome'], failure=failure)
            if 'history_error' in recorded:
                # The person sees why the video failed. Another try without a record would not be counted.
                row['history_error'] = recorded['history_error']
                persist()
                raise
            persist()
            decode_resume = (automatic and index < max_retries and not failure['retryable']
                             and decode_resumable(error, failure, metrics, report['resource_attempts']))
            second_resume = not decode_resume and (automatic and index < max_retries and not failure['retryable']
                                       and second_pass_resumable(error, failure, metrics, report['resource_attempts']))
            resume = decode_resume or second_resume or (automatic and index < max_retries and not failure['retryable']
                                       and first_pass_resumable(error, failure, metrics, report['resource_attempts'],
                                                                report.get('artifacts')))
            if first_oom is None and failure['kind'] in ('gpu_oom', 'ram_pressure'):
                first_oom = failure['kind']
            if automatic and max_retries and not alone and ran_out_beside_decoding(failure, metrics):
                # Its own try, before the resource ladder: what lay beside the model is several GB, and moving the model
                # off the card instead would make the rest of this video much slower for nothing.
                alone = row['beside_decoding'] = True
                row['recovery_note'] = 'Sampling ran out of card memory beside the decoder; the same placement without it.'
                row['retained'] = archive(index, row)
                evidence = dict(reason=row['recovery_note'], numerical_class='unchanged', changes={}, without_decode_ahead=True)
                persist()
                if on_retry is not None:
                    on_retry(index, row, current, evidence)
                continue
            from .decode_resume import completed_sampling, refine_checkpoint_complete
            if (failure['kind'] == 'ram_pressure' and (current.get('policy') or {}).get('host_trial') and not completed_sampling(metrics)
                    and any((r.get('failure') or {}).get('kind') == 'ram_pressure' for r in report['resource_attempts'][:-1])):
                # Tried below the estimate of system memory with the leanest placement, twice: a third time only takes longer.
                # Finished sampling is not thrown away: decoding it alone needs less.
                row['recovery_note'] = 'The computer ran out of system memory twice with the leanest placement.'
                persist()
                raise
            four = (four_heads(current, None if refine_checkpoint_complete(metrics) else report.get('first_pass_policy'))
                    if automatic and max_retries and not narrowed and failure['kind'] == 'gpu_oom' and failure['retryable']
                    and (metrics or {}).get('phase', 'sample') == 'sample' and not completed_sampling(metrics)
                    and not nonlocal_exhausted(failure) else None)
            if four is not None:
                # Its own try, before the resource ladder: the group the tables give, with every weight where it was. The pass goes
                # on after its last whole step, which another group may have made (step_resume).
                narrowed = row['four_heads'] = True
                row['recovery_note'] = 'Eight attention heads together did not fit; the same placement with four.'
                row['retained'] = archive(index, row)
                current, evidence = four, dict(reason=row['recovery_note'], numerical_class='compute-partition', four_heads=True)
                if (report.get('recovered_compute') or {}).get('reprobe'):
                    evidence['after_reprobe'] = True
                persist()
                if on_retry is not None:
                    on_retry(index, row, current, evidence)
                continue
            last = index >= max_retries + rescue + smallest + recompiled + alone + narrowed + lifted
            if (last and automatic and max_retries and not rescue and failure['kind'] in ('gpu_oom', 'ram_pressure')
                    and failure['retryable'] and not resume):
                # The ladder is used up: one more try with the card to this request alone and the floor settings.
                floor = floor_placement(current, failure['kind'])
                kept = held_budget.capped(metrics)
                if floor is not None:
                    rescue, last, failure_kind = True, False, failure['kind']
                    row['recovery_note'] = 'Last try with the memory-saving settings at their floor.'
                    row['retained'] = archive(index, row)
                    # Under the same limit as before: it is smaller, and may fit.
                    current, evidence = floor, dict(reason=row['recovery_note'], numerical_class='unchanged',
                                                    oom_rescue=True, **({'held_kept': True} if kept else {}))
                    persist()
                    if on_retry is not None:
                        on_retry(index, row, current, evidence)
                    continue
            least = (smallest_placement(current, failure, canvas, tries=index) if last and automatic and max_retries and not smallest and failure['kind'] == 'gpu_oom'
                     and failure['retryable'] and not resume and not completed_sampling(metrics)
                     and (metrics or {}).get('phase', 'sample') in ('load', 'sample') else None)
            if least is not None:
                # The tries are used up and the ladder is not.
                smallest, last, failure_kind = True, False, failure['kind']
                row['recovery_note'] = 'Last try with the smallest compute partitions; floating-point reduction order may differ.'
                row['retained'] = archive(index, row)
                current, evidence = least, dict(reason=row['recovery_note'], numerical_class='compute-partition', smallest=True,
                                                **({'held_kept': True} if held_budget.capped(metrics) else {}))
                persist()
                if on_retry is not None:
                    on_retry(index, row, current, evidence)
                continue
            if (last and automatic and max_retries and not lifted and failure['kind'] == 'gpu_oom' and not resume
                    and held_budget.capped(metrics)):
                # Every smaller placement ran out under the limit. Without it the same one is watched: it is stopped where
                # it is held up (room.pace), and goes on where being over the budget costs it little.
                lifted, last = True, False
                row['recovery_note'] = 'No smaller placement is left under the memory other programs leave; the same one without that limit.'
                row['retained'] = archive(index, row)
                evidence = dict(reason=row['recovery_note'], numerical_class='unchanged', held_lifted=True)
                persist()
                if on_retry is not None:
                    on_retry(index, row, current, evidence)
                continue
            if failure['kind'] == 'local_build_refused' and automatic and not portable:
                # Its own try, outside the resource ladder: the computer refused a module built on it (application
                # control, #1373). The same request goes on in a fresh worker that builds nothing here.
                from .local_build import portable_attention, record
                record(error)
                portable = True
                current = copy.deepcopy(current)
                current['portable'] = True
                current['engine']['attention'] = portable_attention(current['engine'].get('attention'))
                row['recovery_note'] = 'This computer refused a module built on it; the request goes on with PyTorch\'s own kernels.'
                row['retained'] = archive(index, row)
                evidence = dict(reason=row['recovery_note'], numerical_class='portable-kernels', local_build_refused=True)
                persist()
                if on_retry is not None:
                    on_retry(index, row, current, evidence)
                continue
            if failure['kind'] == 'kernel_failed' and automatic and not portable:
                # Its own tries, outside the resource ladder: first the same request with its kernels compiled again
                # in a clean folder, then without compiling. Finished sampling is taken up again (archive).
                if not recompiled:
                    recompiled = True
                    row['recovery_note'] = 'A compiled kernel could not be used; the request goes on with its kernels compiled again.'
                    evidence = dict(reason=row['recovery_note'], numerical_class='unchanged', kernels_renewed=True)
                else:
                    from .local_build import portable_attention
                    portable = True
                    current = copy.deepcopy(current)
                    current['portable'] = True
                    current['engine']['attention'] = portable_attention(current['engine'].get('attention'))
                    row['recovery_note'] = 'Kernels could not be compiled on this computer; the request goes on with PyTorch\'s own.'
                    evidence = dict(reason=row['recovery_note'], numerical_class='portable-kernels')
                row['retained'] = archive(index, row)
                persist()
                if on_retry is not None:
                    on_retry(index, row, current, evidence)
                continue
            if failure['kind'] == 'not_finite' and automatic and not sampled_again:
                # Its own try, outside the resource ladder, from the first step: what this one computed is not trusted.
                # A request that already runs on PyTorch's own kernels has it too, in a fresh worker.
                from .local_build import portable_attention
                sampled_again, beside, portable = True, portable, True
                current = copy.deepcopy(current)
                current['portable'] = True
                current['engine']['attention'] = portable_attention(current['engine'].get('attention'))
                row['recovery_note'] = 'The calculation gave values that are not finite; the request starts over with PyTorch\'s own kernels.'
                row['retained'] = archive(index, row)
                evidence = dict(reason=row['recovery_note'], numerical_class='portable-kernels', sampled_again=True)
                persist()
                if on_retry is not None:
                    on_retry(index, row, current, evidence)
                continue
            if not automatic or not (failure['retryable'] or resume) or last:
                raise
            previous_ram_retries = sum(r.get('failure', {}).get('kind') == 'ram_pressure'
                                       for r in report['resource_attempts'][:-1])
            previous_gpu_retries = sum(r.get('failure', {}).get('kind') == 'gpu_oom' and not r.get('beside_decoding') and not r.get('four_heads')
                                       for r in report['resource_attempts'][:-1])
            if decode_resume:
                updated, decision = copy.deepcopy(current), dict(
                    reason='A CUDA error ended the request after sampling finished; decode only the '
                           'retained latents in a fresh worker with the same placement.',
                    numerical_class='unchanged', decode_resume=True)
            elif resume and not second_resume:
                updated, decision = copy.deepcopy(current), dict(
                    reason=('The worker ended without a word in the first pass; '
                            if failure['kind'] == 'unknown_worker_exit' else
                            'The graphics card was lost in the first pass; ')
                           + 'go on after its last saved step, or from the start without one, '
                             'in a fresh worker with the same placement.',
                    numerical_class='unchanged', first_pass_resume=True)
            elif resume:
                updated, decision = copy.deepcopy(current), dict(
                    reason='A CUDA call was rejected in the second pass; repeat only the second pass '
                           'from the retained first pass with the same placement.',
                    numerical_class='unchanged', second_pass_resume=True)
            else:
                updated, decision = next_placement(current, failure, (metrics or {}).get('phase', 'sample'), canvas,
                                                   previous_ram_retries=previous_ram_retries,
                                                   previous_gpu_retries=previous_gpu_retries,
                                                   sampling_complete=completed_sampling(metrics))
            if updated is None and failure['kind'] == 'gpu_oom' and held_budget.capped(metrics):
                updated = None if rescue else floor_placement(current)
                if updated is not None:
                    rescue, decision = True, dict(reason='Last try with the memory-saving settings at their floor.',
                                                  numerical_class='unchanged', oom_rescue=True, held_kept=True)
                elif not lifted:
                    lifted = True
                    updated, decision = copy.deepcopy(current), dict(
                        reason='No smaller placement is left under the memory other programs leave; the same one without that limit.',
                        numerical_class='unchanged', held_lifted=True)
            if updated is None:
                row['recovery_note'] = decision['reason']
                persist()
                raise
            if resume and row.get('slept_seconds'):
                # The failure just recorded was not counted against the card (compatibility): the next one may be.
                decision['after_sleep'] = True
            row['retained'] = archive(index, row)
            if (decision.get('numerical_class') == 'compute-partition'
                    and (report.get('recovered_compute') or {}).get('reprobe')):
                # The planned partitions failed again after a roomy recovery:
                # this recovery is kept for the identical request from now on.
                decision['after_reprobe'] = True
            current, evidence = updated, decision
            persist()
            if on_retry is not None:
                on_retry(index, row, current, decision)
            continue
        # Failure to commit success must not trigger another GPU attempt.
        settled = settle(history, attempt, 'success', observation=observation,
                       details={'reason': 'Complete request, retained output and metrics verified.',
                                'prediction_error': report.get('resource_prediction_error')})
        settlement = (settled or {}).get('details', {})
        if 'history_error' in (settled or {}):
            row['history_error'] = settled['history_error']
        if settlement.get('compatibility') is not None:
            # Preserve the level/changes actually used by this request. Recovery
            # applies to the next request, but belongs in this one's diagnostics.
            report.setdefault('compatibility', {}).update(settlement['compatibility'])
        if 'compatibility_error' in settlement:
            row['compatibility_error'] = settlement['compatibility_error']
        if rescue or first_oom:
            from .oom_guard import record
            # The admission gap belongs to the first placement: a later one is rebuilt without it.
            started_with = report['resource_attempts'][0].get('profile')
            gap = (started_with.get('policy') or {}).get('capacity_gap') if isinstance(started_with, dict) else None
            report.setdefault('oom_recovered', []).append(record('video', 'request', failure_kind or first_oom, attempts=index + 1,
                                                                 **({} if gap is None else dict(admission_gap=gap))))
        row.update(state='success', phase='complete', observation=observation, resources=telemetry,
                   seconds=time.perf_counter() - started, metrics=attempt_metrics(metrics))
        if (napped := slept.since(asleep)) is not None:
            row['slept_seconds'] = napped
        report['profile'] = current
        persist()
        return metrics, telemetry, current


def _not_kept(reason):
    """No observation of this request, and why, in its log: the film itself is delivered."""
    print(json.dumps(dict(event='observation_not_kept', reason=reason)), flush=True)


def complete_observation(metrics, canvas, output, artifacts, telemetry):
    """Validate existing results without rerunning a model or decoding video again."""
    from .system import memory_complete, memory_peak
    from .validation import _retained_array_header, finite_number
    expected = canvas['frames']
    if metrics.get('redo_audio') is not None:
        # Only sound was drawn; the picture is the original's own packets, at its own size, length and rate. There are
        # no decoded arrays to compare, and the timings are not those of an ordinary request (no observation).
        if (metrics.get('success') is not True or metrics.get('phase') != 'complete'
                or metrics.get('finite_latents') is not True
                or any(metrics.get('geometry', {}).get(k) != canvas[k] for k in ('width','height','frames','fps'))):
            raise ValueError('A successful complete request with matching geometry is required.')
        import av
        with av.open(str(output)) as container:
            video, audio = container.streams.video, container.streams.audio
            if len(video) != 1 or len(audio) != 1 or audio[0].codec_context.channels != 2:
                raise ValueError('The completed MP4 must contain video and audio.')
        return None
    continuation = metrics.get('continuation')
    from .continuation import validate_hide_tail
    hidden = validate_hide_tail(metrics.get('hide_tail_frames', 0))
    output_frames = expected - hidden
    original_audio = metrics.get('original_audio')
    if original_audio is not None:
        if (not isinstance(original_audio, dict) or original_audio.get('mode') not in ('stream_copy', 'aac320')
                or type(original_audio.get('samples_per_channel')) is not int
                or type(original_audio.get('sample_rate')) is not int
                or original_audio['samples_per_channel'] <= 0 or original_audio['sample_rate'] <= 0):
            raise ValueError('Original audio export was not verified')
        count, rate = original_audio['samples_per_channel'], original_audio['sample_rate']
        output_frames = (count * canvas['fps'] + rate - 1) // rate
        if isinstance(original_audio.get('segment'), dict):
            # A chain part keeps its whole picture grid; the join trims the tail. Parts split the sound on the nearest
            # sample, so a part may end up to half a sample past its last picture, as the join also allows.
            output_frames = expected if 2 * (count * canvas['fps'] - expected * rate) <= canvas['fps'] else expected + 1
        if hidden or not 0 < output_frames <= expected:
            raise ValueError('Original audio exceeds the generated canvas')
    if continuation is not None:
        from .continuation import OVERLAP_FRAMES
        if (not isinstance(continuation, dict) or continuation.get('overlap_frames') != OVERLAP_FRAMES
                or continuation.get('new_frames') != expected - hidden - OVERLAP_FRAMES):
            raise ValueError('Invalid continuation output geometry')
        output_frames = continuation['new_frames']
    preview = metrics.get('preview') is True
    if preview:
        # A preview decodes its first pass at the planned smaller canvas.
        first = (metrics.get('sampling_plan') or {}).get('first') or {}
        canvas = dict(canvas, width=first.get('width'), height=first.get('height'))
    if (metrics.get('success') is not True or metrics.get('phase') != 'complete'
            or metrics.get('finite_latents') is not True or metrics.get('frames') != output_frames
            or any(metrics.get('geometry', {}).get(k) != canvas[k] for k in ('width','height','frames','fps'))):
        raise ValueError('A successful complete request with matching geometry is required.')
    steps = metrics.get('config', {}).get('steps')
    times = metrics.get('step_seconds', [])
    from .two_pass import steps as sampling_steps, same_strategy
    total_steps = sampling_steps(metrics.get('sampling_plan'))
    if preview:
        total_steps = metrics['sampling_plan']['base_steps']
    if (type(steps) is not int or steps != canvas.get('steps', 8) or len(times) != total_steps
            or not same_strategy(metrics, canvas) or not all(finite_number(t) and t > 0 for t in times)):
        raise ValueError('A probe or incomplete sample cannot become a resource observation.')
    rgb_shape, dtype = _retained_array_header(Path(artifacts)/'rgb.npy')
    if str(dtype) != 'uint8' or rgb_shape != (output_frames, canvas['height'], canvas['width'], 3):
        raise ValueError('Retained video frames do not match the complete request.')
    if original_audio is None:
        audio_shape, audio_dtype = _retained_array_header(Path(artifacts)/'audio.npy')
        if (str(audio_dtype) != 'float32' or len(audio_shape) != 2 or audio_shape[0] != 2
                or abs(audio_shape[1]/32000. - output_frames/canvas['fps']) > 1/canvas['fps']):
            raise ValueError('Retained stereo audio does not match the request duration.')
    import av
    with av.open(str(output)) as container:
        video, audio = container.streams.video, container.streams.audio
        # A redrawn area is laid on the original part: the file has that part's length, and its sound as it was (one
        # channel, two or more) or none, while the model drew a whole number of its own steps in time.
        region = metrics.get('region_edit')
        sounds = 1 if region is None or region['sound_kept'] else 0
        saved_frames = output_frames if region is None else region['frames']
        if len(video) != 1 or len(audio) != sounds or saved_frames < 1:
            raise ValueError('The completed MP4 must contain video and audio.')
        stream = video[0]
        # A request rendered at a larger size is saved at the size asked for.
        shown = metrics.get('output_size') or canvas
        if ((stream.width, stream.height, stream.frames) != (shown['width'],shown['height'],saved_frames)
                or (original_audio is None and float(stream.average_rate) != canvas['fps'])
                or (region is None and audio[0].codec_context.channels != (original_audio['channels'] if original_audio else 2))):
            raise ValueError('MP4 metadata does not match the requested output.')
    if original_audio is not None:
        # A skipped audio decode is not an ordinary request timing observation;
        # retain the existing conservative planner budgets.
        return None
    if metrics.get('sampling_reused') is True:
        # The output is validated, but these observations cover only a decoder
        # retry. Do not teach placement/ETA that a full request cost this little
        # time or occupied only the decoder's memory.
        return None
    if continuation is not None:
        # Clean prefix rows and the shorter decode have different timing from
        # ordinary text generation. Do not seed that request's history with it.
        return None
    if preview or metrics.get('first_pass_source') in ('preview', 'stopped_run'):
        # A preview stops after its first pass; its upscale, and a stopped run made again,
        # reuse that pass from an earlier request. Neither costs what a whole request costs.
        return None
    # The film is whole by now. What follows only teaches later requests what one costs, so a reading that is missing
    # (the driver's management library after a driver update without a restart, one failed sample) never costs the film.
    ram, gpu = telemetry.get('ram') or {}, telemetry.get('gpu') or {}
    counts = (ram.get('ram_observation_samples'), gpu.get('samples'))
    if (not memory_complete(ram) or any(type(n) is not int or n <= 0 for n in counts)
            or gpu.get('sampling_errors')):
        return _not_kept('The readings of the memory or of the card are incomplete.')
    if any(type(value) is not int or value <= 0 for value in (memory_peak(ram), gpu.get('gpu_peak_bytes'))):
        return _not_kept('A memory peak was not measured.')
    peaks = [metrics.get(name) for name in ('load_peak_reserved_bytes','torch_peak_reserved_bytes',
                                           'final_stage_peak_reserved_bytes')]
    if any(type(x) is not int or x <= 0 for x in peaks):
        return _not_kept('A GPU allocator peak is missing.')
    stages = {name: metrics.get(name) for name in ('load_seconds','sample_seconds','vae_load_seconds',
        'video_decode_seconds','audio_load_decode_seconds','encode_seconds','decode_save_seconds','work_seconds')}
    if not all(finite_number(t) for t in stages.values()):
        return _not_kept('The time of a stage is missing.')
    result = dict(full_request=True, validated=True, completed_steps=total_steps,
                  completed_frames=expected, media_verified=True, metrics_complete=True,
                  peak_reserved_bytes=max(peaks), whole_gpu_peak_bytes=gpu['gpu_peak_bytes'],
                  ram_peak_bytes=memory_peak(ram), ram_metric=ram.get('ram_guard_metric', 'unknown'),
                  step_seconds=times, stage_seconds=stages,
                  execution_context={
                      'adaln_table_cache_hits': metrics.get('config', {}).get('adaln_table_cache_hits'),
                      'host_threads': metrics.get('execution_context', {}).get('host_threads'),
                      'allocator_limit_bytes': metrics.get('device_memory', {}).get('benchmark_allocator_limit_bytes')},
                  load_breakdown=metrics.get('load_breakdown', {}),
                  evidence='Completed original request; existing array and MP4 metadata verified. '
                           'This is a resource observation, not proof of numerical equivalence to another configuration.')
    exposure = read_exposure(metrics)
    if exposure is not None:
        result['read_exposure'] = exposure
    shape = metrics.get('conditioning_shape')
    if shape and len(shape) == 2 and shape[1] == 5120:
        result['text_tokens'] = shape[0]
    return result
