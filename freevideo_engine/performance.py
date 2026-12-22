"""The Performance slider: one value p, 50-100 (100 = full speed, the default), for every resource FreeVideo takes.

The page keeps p in the user store (freevideo.performance, app/src/queue/performance.ts); how p becomes each resource
is decided here only, the same on every platform:

- memory and video memory: the planner's budgets are the full-speed ones times p (generate.py planning), so less
  is kept resident and pinned; below 100 no other program's memory is counted as room (policy.memory_take);
- CPU threads: below full speed, the threads a video uses at full speed (THREADS, no more than the physical cores)
  times p, rounded, at least 2;
- the graphics card's time: from 95 down, a pause after each sampling step, as long as the step times
  (100 - p) / 50, so the step and the pause together take twice the step at 50;
- process priority: Windows normal from 81 to 99, below normal at 80 and under. Other systems keep theirs: a process
  there cannot raise its priority again once it lowered it.

At 100, and for anyone who never moved the slider, nothing is changed: a video has its THREADS and the priority stays
as the process has it (a value moved back to 100 restores it). A higher priority at full speed is not set until it is
measured.

Priority and the pause follow a change at the next sampling step (step_boundary); the budgets at the next plan; the
threads at the next video (video_threads; its prompt is encoded with THREADS). Never within one: torch's compiled
kernels are guarded on the thread count, so a change between two steps makes the next step trace every kernel again.

p never stops a request: a value that cannot be read is full speed.
"""
import json
import logging
import math
import os
import time

KEY = 'freevideo.performance'
LOWEST, FULL, STEP = 50, 100, 5
TIERS = tuple(range(LOWEST, FULL + 1, STEP))
THREADS = 8   # torch's CPU threads in a video at full speed
_cached = dict(signature=None, value=FULL)
_applied = dict(priority=None, original_priority=None)


def clamp(value):
    """p kept to the slider's range and steps; anything else (never set, a stray value) is full speed."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return FULL
    if not math.isfinite(number):
        return FULL
    return int(min(FULL, max(LOWEST, round(number / STEP) * STEP)))


def read(folder=None):
    """p as the page last kept it; read again only when its file changed, so every step may ask."""
    from . import user_store
    try:
        path = user_store._path(KEY, folder)
        info = os.stat(path)
        signature = (str(path), info.st_mtime_ns, info.st_size)
    except OSError:
        return FULL
    except Exception:   # noqa: BLE001 - the slider never stops a request
        return FULL
    if signature != _cached['signature']:
        try:
            value = clamp(user_store.get(KEY, folder=folder)['value'])
        except Exception:   # noqa: BLE001
            value = FULL
        _cached.update(signature=signature, value=value)
    return _cached['value']


def physical_cores():
    try:
        import psutil
        cores = psutil.cpu_count(logical=False)
        if cores:
            return int(cores)
    except Exception:   # noqa: BLE001
        pass
    return max(1, (os.cpu_count() or 2) // 2)


def resources(p, *, cores=None, system=None):
    """What p gives each resource."""
    p = clamp(p)
    cores = physical_cores() if cores is None else cores
    system = system or ('Windows' if os.name == 'nt' else 'other')
    if system == 'Windows' and p < FULL:
        priority = 'normal' if p > 80 else 'below_normal'
    else:
        priority = None
    return dict(value=p, memory=p / FULL, video_memory=p / FULL,
                # Rounded, not floored: on 4 cores 95 kept 3 threads (25% of the CPU) for a 5% step of the slider.
                cpu_threads=None if p >= FULL else max(2, math.floor(min(THREADS, cores) * p / FULL + .5)),
                step_pause=0. if p >= 95 else (FULL - p) / 50,
                priority=priority)


def budget_caps(p, hardware, vram_gib=None, ram_gib=None):
    """The planner's (vram_gib, ram_gib) at p: the full-speed free memory times p, inside any cap already set."""
    p = clamp(p)
    if p >= FULL:
        return vram_gib, ram_gib
    gib = 2 ** 30
    vram = hardware.vram_free * p / FULL / gib
    ram = hardware.ram_available * p / FULL / gib
    return (min(vram, vram_gib) if vram_gib else vram), (min(ram, ram_gib) if ram_gib else ram)


PRIORITY_CLASSES = dict(above_normal=0x8000, normal=0x20, below_normal=0x4000)


def _get_priority():
    """The process's Windows priority class as a number, or None elsewhere."""
    if os.name != 'nt':
        return None
    import ctypes
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    value = kernel32.GetPriorityClass(ctypes.c_void_p(kernel32.GetCurrentProcess()))
    return value or None


def _set_priority(name):
    """name: one of PRIORITY_CLASSES, or a priority class number (the one the process had)."""
    if name is None or os.name != 'nt':
        return
    import ctypes
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    value = PRIORITY_CLASSES[name] if isinstance(name, str) else int(name)
    if not kernel32.SetPriorityClass(ctypes.c_void_p(kernel32.GetCurrentProcess()), value):
        raise OSError(ctypes.get_last_error(), 'SetPriorityClass')


def video_threads(folder=None):
    """torch's CPU threads for a whole video at the slider's value now: set before its first step, kept to its end."""
    try:
        return resources(read(folder))['cpu_threads'] or THREADS
    except Exception:   # noqa: BLE001 - the slider never stops a request
        return THREADS


def apply(p):
    """Set the priority for p where it changed, or put back what the process had where p no longer asks for one (None);
    returns what p gives."""
    given = resources(p)
    try:
        wanted = given['priority']
        if wanted != _applied['priority']:
            if _applied['priority'] is None and wanted is not None:
                _applied['original_priority'] = _get_priority()
            _set_priority(wanted if wanted is not None else _applied['original_priority'] or 'normal')
            _applied['priority'] = wanted
    except Exception:   # noqa: BLE001
        logging.getLogger(__name__).debug('Performance: priority not set', exc_info=True)
    return given


def step_boundary(step_seconds, *, sleep=time.sleep, folder=None, stop=None):
    """After a sampling step: follow the slider's current value, and leave the card free for the pause it asks.

    A request that stops is not held up by the pause: stopping ends this process, and `stop` (the engine's own
    should_stop, set when another request needs the card) ends the pause at once."""
    p = read(folder)
    if p >= FULL and _applied['priority'] is None:
        return resources(p)   # full speed and nothing changed before: leave the process as it is
    given = apply(p)
    pause = given['step_pause'] * step_seconds if type(step_seconds) in (int, float) and step_seconds > 0 else 0.
    left = min(pause, 600.)
    while left > 0:
        if stop is not None:
            try:
                if stop():
                    break
            except Exception:   # noqa: BLE001
                pass
        sleep(min(.5, left))
        left -= .5
    return given


def reading(generating, folder=None, output_directory=None):
    """The monitor's `performance`: p as the engine uses it, whether a video is being made and, when none is, the
    seconds one video takes at each p it could work out (per_video_s). The seconds left of a video being made (eta_s)
    are not given yet: the page then shows no time."""
    result = dict(value=read(folder), generating=bool(generating))
    if not generating:
        seconds = per_video_seconds(output_directory)
        if seconds:
            result['per_video_s'] = seconds
    return result


# Seconds one video takes at each p (the monitor's per_video_s), from the newest finished request: each p is planned
# again on that request's own machine reading, and a p whose placement is that request's own differs from it only by
# the pauses after its steps, which the step times give exactly (they do not include a pause). A p that plans another
# placement would read or keep other weights; what that costs on this machine is not measured yet, so it is not given.
_PER_VIDEO = dict(key=None, value={})
# The monitor is read about once a second; the output folder is listed again at most this often.
LISTING_SECONDS = 15.
_LISTING = dict(folder=None, at=None, found=None)
PLACEMENT_IGNORED = ('base', 'checkpoint')


def _pauses(passes, p):
    """The pause seconds after every step but each pass's last (runtime: no pause after a pass's final step)."""
    ratio = resources(p, cores=2)['step_pause']
    return sum(sum(times[:-1]) * ratio for times in passes)


def _placement(plan):
    engine = {key: value for key, value in plan.engine.items() if key not in PLACEMENT_IGNORED}
    return json.dumps(dict(engine=engine, decoder=plan.decoder), sort_keys=True, default=str)


def tier_seconds(report):
    """{p: seconds} for one finished request's report (video.request.json), or {} when it cannot be planned again."""
    from .hardware import Hardware
    from .policy import choose
    try:
        video = report.get('video') or {}
        total = report.get('request_seconds')
        if report.get('success') is not True or video.get('phase') != 'complete' or not (total and total > 0):
            return {}
        passes = [part.get('step_seconds') for part in video.get('sampling_passes') or [video]]
        if not passes or not all(isinstance(times, list) and times for times in passes):
            return {}
        rows = [row for row in report.get('resource_planning') or [] if isinstance(row.get('adjusted'), dict)]
        row = rows[-1]
        hardware = Hardware.from_dict(row['adjusted'])
        canvas = (report.get('resource_prediction') or {}).get('geometry') or report['geometry']
        engine = report['profile']['engine']
        idle = report.get('idle_resources') or {}
        options = dict(canvas=canvas, available_backends=set((row.get('attention_backends') or {}).get('offered') or ()),
                       precision='int8' if engine.get('linear_compute') == 'int8' else 'fp8',
                       gpu_reserve_gib=idle.get('gpu_reserve_gib'))
        used = clamp(row.get('performance', FULL))
        plans = {}
        for p in TIERS:
            vram, ram = budget_caps(p, hardware, idle.get('vram_gib'), None)
            try:
                plans[p] = _placement(choose(hardware, vram_gib=vram, ram_gib=ram, **options))
            except Exception:   # noqa: BLE001 - a p that cannot be planned is not given
                plans[p] = None
        if plans.get(used) is None:
            return {}
        base = total - _pauses(passes, used)
        return {str(p): round(base + _pauses(passes, p), 1) for p in TIERS if plans[p] == plans[used]}
    except Exception:   # noqa: BLE001
        logging.getLogger(__name__).debug('Performance: no seconds per value', exc_info=True)
        return {}


def newest_report(output_directory, limit=8):
    """The newest finished request's report under the output folder, as (path, mtime_ns), or None."""
    from pathlib import Path
    root = Path(output_directory) / 'FreeVideo'
    now = time.monotonic()
    if _LISTING['folder'] == str(root) and _LISTING['at'] is not None and now - _LISTING['at'] < LISTING_SECONDS:
        found = _LISTING['found']
    else:
        found = []
        for path in root.glob('*/*/video.request.json'):
            try:
                found.append((path.stat().st_mtime_ns, path))
            except OSError:
                continue
        found = sorted(found, reverse=True)[:limit]
        _LISTING.update(folder=str(root), at=now, found=found)
    for stamp, path in found:
        try:
            if path.stat().st_size > 4 * 2 ** 20:
                continue
            report = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if isinstance(report, dict) and report.get('success') is True:
            return path, stamp, report
    return None


def per_video_seconds(output_directory):
    """tier_seconds of the newest finished request, worked out again only when that request changes."""
    if not output_directory:
        return {}
    newest = newest_report(output_directory)
    if newest is None:
        return {}
    path, stamp, report = newest
    key = (str(path), stamp)
    if _PER_VIDEO['key'] != key:
        _PER_VIDEO.update(key=key, value=tier_seconds(report))
    return dict(_PER_VIDEO['value'])
