"""A long small first pass on a small Windows card computes eight attention heads together: whether that pays there.

Windows does not refuse memory the card lacks. It moves some of it to system memory and the steps grow slower, without an
error that a retry could answer. The pass is therefore watched in its first steps (step_pressure): where it stays over the
memory Windows gives it, or where a step takes longer than this computer's own earlier videos of that size took with four heads, the
next step computes four. The record of the video says which group was used, and why.
"""
import json
from pathlib import Path
from statistics import median

from .effort_forecast import _user_adapters, effective_step_cache

NEWEST = 24         # saved videos looked at, newest first
ENOUGH = 3          # of them of this size, with four heads
AGAIN = 5           # videos of this size after which eight heads are tried again
LARGEST = 4 << 20   # bytes of one record
GIVEN_UP = 'over_budget', 'slower'      # what a pass says whose eight heads did not pay


def rows(canvas):
    return sum(canvas.get(name) or 0 for name in ('video_tokens', 'reference_video_tokens', 'reference_audio_tokens'))


def given_up(attempts):
    """What a pass of this video said that was stopped after its eight heads had not paid, or None: only its failure is kept."""
    for row in attempts or ():
        held = ((row or {}).get('failure') or {}).get('held_up')
        if isinstance(held, dict) and held.get('trial') in GIVEN_UP:
            return held['trial']
    return None


def planned(system, profile, canvas):
    """What to watch in the pass that `profile` was planned for, or None where eight heads are not new."""
    from .policy import WINDOWS_INT8_HEAD8_LONG_FRAMES, WINDOWS_INT8_HEAD8_LONG_ROWS, WINDOWS_SMALL_HEAD8_FRAMES
    engine = profile['engine']
    if (system == 'Windows' and engine.get('head_chunk') == 8 and (profile.get('policy') or {}).get('counted_heads')):
        return dict(video_tokens=canvas['video_tokens'], frames=canvas['frames'])
    if (system != 'Windows' or engine.get('head_chunk') != 8 or engine.get('linear_compute') != 'int8'
            or not WINDOWS_SMALL_HEAD8_FRAMES < canvas['frames'] <= WINDOWS_INT8_HEAD8_LONG_FRAMES
            or rows(canvas) > WINDOWS_INT8_HEAD8_LONG_ROWS):
        return None
    return dict(video_tokens=canvas['video_tokens'], frames=canvas['frames'])


def _pass(report, canvas, card):
    """The first pass of a saved video of this size made on this card with INT8 and no LoRA, or None."""
    if report.get('success') is not True:
        return None
    hardware = report.get('runtime_hardware') or {}
    if not card or hardware.get('gpu_uuid') != card or hardware.get('system') != 'Windows':
        return None
    video = report.get('video') or {}
    if (video.get('config') or {}).get('linear_compute') != 'int8' or _user_adapters(report, video):
        return None
    part = (video.get('sampling_passes') or [video])[0]
    shape = part.get('geometry') or {}
    if any(shape.get(name) != canvas[name] for name in ('width', 'height', 'frames')) or abs(rows(shape) - rows(canvas)) > .05 * rows(canvas):
        return None
    return part


def _seconds(report, part):
    """Its seconds per step where four heads were used throughout, or None."""
    times = part.get('step_seconds') or []
    if (len(report.get('resource_attempts') or []) > 1 or report.get('slept_seconds') or len(times) < 3
            or (part.get('compute_configuration') or {}).get('head_chunk') != 4
            or (part.get('step_pressure') or {}).get('actions') or effective_step_cache(part)):
        return None
    seconds = median(times[1:])
    return seconds if seconds > 0 else None


def _records(output, canvas, card):
    """(report, first pass) of this computer's newest videos of this size, newest first."""
    folder = Path(output).parent.parent.parent
    if folder.name != 'FreeVideo':
        return
    try:
        records = sorted(((path.stat().st_mtime_ns, path) for path in folder.glob('*/*/video.request.json')), reverse=True)
    except OSError:
        return
    for _, path in records[:NEWEST]:
        try:
            if path.stat().st_size > LARGEST:
                continue
            report = json.loads(path.read_bytes())
            part = _pass(report, canvas, card)
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            continue
        if part is not None:
            yield report, part


def usual_seconds(output, canvas, card):
    """Seconds a step of this size takes on this computer while it has the card's memory, or None without such a video."""
    times = []
    for report, part in _records(output, canvas, card):
        try:
            steps = part.get('step_seconds') or []
            if (len(steps) < 2 or len(report.get('resource_attempts') or []) > 1 or report.get('slept_seconds')
                    or (part.get('step_pressure') or {}).get('actions') or effective_step_cache(part)
                    or (((report.get('video') or {}).get('device_memory') or {}).get('held_budget') or {}).get('observed')):
                continue
            times.append(median(steps[1:]))
        except (ValueError, TypeError, AttributeError, KeyError):
            continue
        if len(times) == ENOUGH:
            break
    return median(times) if times else None


def earlier(output, canvas, card):
    """What this computer's newest videos of this size say: `four_head_seconds`, their seconds per step with four heads, None
    without one; and `four_from_start` where one of the last AGAIN found that eight do not pay here. Later they are tried again:
    another program may have held the memory then.

    `output` is the video being made, OUTPUT/FreeVideo/DAY/NAME/video.mp4; other places keep no such records.
    """
    times, results = [], []
    for report, part in _records(output, canvas, card):
        try:
            result = given_up(report.get('resource_attempts')) or ((part.get('step_pressure') or {}).get('trial') or {}).get('result')
            seconds = _seconds(report, part)
        except (ValueError, TypeError, AttributeError, KeyError):
            continue
        results.append(result)
        times += [seconds] if seconds is not None else []
    return dict(four_head_seconds=median(times[:ENOUGH]) if times else None,
                four_from_start=any(result in GIVEN_UP for result in results[:AGAIN]))


def start(profile):
    """The pass's profile with four heads from its first step; what it keeps on the card stays."""
    engine = dict(profile['engine'], head_chunk=4)
    policy = profile.get('policy')
    return dict(profile, engine=engine, **({} if not isinstance(policy, dict) else {'policy': dict(policy, engine=dict(policy.get('engine') or {}, head_chunk=4))}))
