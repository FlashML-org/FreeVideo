"""One small row per finished generation, for the Generation speed page: how long each step took, and what was measured
beside it that can slow a run down.

Rows are numbers and fixed words only: no prompt, no file or folder name, no program's name, no device id. They are kept
apart from the works, in <data root>/speed-history.jsonl, so a deleted work leaves its times. The rows hold readings,
not verdicts: speed_compare judges them, and its thresholds can change without the rows.

row() reads a request's own record (video.request.json), so a work made before these rows gives the same one.
"""
from __future__ import annotations

import bisect
import csv
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from statistics import mean, median

from . import finished_records
from .monitoring import _count, step_activity, worker_gpu

VERSION = 1
FILE = 'speed-history.jsonl'
ROW_BYTES = 8192
FILE_BYTES = 8 * 2**20          # about 6,000 rows; the older half goes when it is reached
FILL_WORKS = 500                # works made before these rows, read once
CSV_BYTES = 64 * 2**20
# The card counts as waiting while its use stays under this, in stretches of at least WAIT_SECONDS.
IDLE_PERCENT = 20
WAIT_SECONDS = 1.
# The stretches the page names one by one, and the most values it draws the card's use with.
IDLE_SHOWN = 3.
BAND_VALUES = 1200
# What a stretch waited for (speed team's thresholds, slow_cause): the share of it the drive was busy or read at,
# and the processor time per second of it.
DISK_BUSY_SHARE = .3
READ_BYTES_PER_SECOND = 100e6
CPU_SHARE = .8
SWAP_INS_PER_SECOND = 2500
STAGES = ('prompt', 'load', 'first', 'second', 'render', 'other')
# What the card waits for while a phase of decoding and saving (decode.py) keeps it idle.
PHASES = dict(vae_load='model', audio_load_decode='model', video_postprocess='colors', rgb_save='saving', audio_save='saving',
              mp4_save='saving')
IDENTITY = re.compile(r'\d{4}-\d{2}-\d{2}/[0-9a-f]{32}\Z')
WORD = re.compile(r'[A-Za-z0-9_./+-]{1,40}\Z')
# The line that says the earlier works were read.
FILLED = b'{"filled":1}'
_LOCK = threading.Lock()


def _map(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def _seconds(value):
    return float(value) if type(value) in (int, float) and 0 <= value < 1e7 else None


def _word(value):
    return value if isinstance(value, str) and WORD.fullmatch(value) else None


def _round(value, digits=1):
    return None if value is None else round(value, digits)


def _kept(values):
    """Without what was not measured: an absent key is "not known", never zero."""
    return {key: value for key, value in values.items() if value is not None}


def kind(report):
    """What makes two runs the same work: the card, the size, the length, the steps, what it was made from, the LoRAs."""
    geometry, engine = _map(report.get('geometry')), _map(report.get('video'))
    profile = _map(report.get('profile'))
    hardware = _map(_map(profile.get('policy')).get('hardware')) or _map(report.get('runtime_hardware'))
    plan = _map(engine.get('sampling_plan')) or _map(report.get('sampling_plan')) or _map(geometry.get('sampling_plan'))
    if not all(type(geometry.get(key)) is int and geometry[key] > 0 for key in ('width', 'height', 'frames')):
        return None
    first, second = _map(plan.get('first')), _map(plan.get('second'))
    two = plan.get('enabled') is True
    config = _map(profile.get('engine'))
    loras = [(str(row.get('sha256') or row.get('name') or '')[:64], row.get('strength')) for row in _list(report.get('loras'))
             if isinstance(row, dict)]
    result = dict(
        width=geometry['width'], height=geometry['height'], frames=geometry['frames'], fps=geometry.get('fps') or 24,
        steps=[plan.get('base_steps') or len(_list(engine.get('step_seconds'))) or None,
               (plan.get('refine_steps') or 0) if two else 0],
        first=[first.get('width'), first.get('height')] if two and first else None,
        second=[second.get('width'), second.get('height')] if two and second else None,
        task=_word(config.get('task')) or _word(_map(engine.get('conditioning_info')).get('task')),
        references=(geometry.get('reference_video_tokens') or 0) + (geometry.get('reference_audio_tokens') or 0),
        loras=hashlib.sha256(json.dumps(loras, default=str).encode()).hexdigest()[:8] if loras else None,
        cache=_word(_map(engine.get('step_cache')).get('mode')),
        fast=_word(report.get('fast_mode')),
        part=next((part for name, part in (('upscaled_preview', 'second_pass'), ('preview', 'preview'), ('upscaled_work', 'larger_copy'),
                                           ('continuation', 'continued')) if report.get(name)), None),
        card=str(hardware.get('gpu_name') or '')[:80] or None,
        card_gb=round(hardware['vram_total'] / 2**30) if type(hardware.get('vram_total')) in (int, float) else None)
    return _kept(result)


def key(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]


def stages(report):
    """({step: seconds} as the page names them, [the steps an earlier result stood in for]).

    A reused step's own time is not in the run. Decoding and saving run together (render); the enlarging between the
    passes goes with the second one. `other` is what is left, never a measured step."""
    engine, encoding = _map(report.get('video')), _map(report.get('encoding'))
    reused = (any(_map(report.get(name)).get(flag) is True for name, flag in
                  (('input_cache', 'conditioning_hit'), ('tuning', 'conditioning_cache_hit'), ('encoding', 'cache_hit')))
              or str(report.get('encoder_mode', '')).startswith('preencoded') or encoding.get('reused_from_preview') is True)
    gone = ['prompt'] if reused else []
    passes = [row for row in _list(engine.get('sampling_passes')) if isinstance(row, dict)]
    took = [_seconds(row.get('sample_seconds')) if row.get('sample_seconds') is not None else
            sum(_count(value) for value in _list(row.get('step_seconds'))) for row in passes]
    sampling = _seconds(engine.get('sample_seconds'))
    found = dict(prompt=None if reused else _seconds(encoding.get('work_seconds')), load=_seconds(engine.get('load_seconds')),
                 render=_seconds(engine.get('decode_save_seconds')))
    if len(passes) < 2 or sampling is None or None in took:
        found['first'] = sampling
    elif took[0] + took[1] > sampling + 1:
        # The first pass came from an earlier run, a preview or a stopped one: its time was spent there.
        found['second'] = sampling
        gone.append('first')
    elif not _list(passes[0].get('step_seconds')):
        found['second'] = sampling   # a larger copy has no first pass, only the reading of its video
    else:
        found.update(first=took[0], second=sampling - took[0])
    total = _seconds(report.get('request_seconds'))
    if total is not None:
        left = total - sum(value for value in found.values() if value is not None)
        if left >= 0:
            found['other'] = left
    return {name: round(found[name], 2) for name in STAGES if found.get(name) is not None}, gone


def columns(csv_path, *names):
    """[(value of each named column)] of the card's monitor file in time order, or []; the first name is the time."""
    def number(row, name):
        try:
            value = float(row.get(name) or 'nan')
        except ValueError:
            return None
        return value if 0 <= value < float('inf') else None
    try:
        if Path(csv_path).is_symlink() or os.path.lexists(csv_path) and Path(csv_path).stat().st_size > CSV_BYTES:
            return []
        with finished_records.monitor(csv_path) as handle:
            found = [tuple(number(row, name) for name in names) for row in csv.DictReader(handle)]
    except (OSError, ValueError, csv.Error):
        return []
    return sorted((row for row in found if row[0] is not None), key=lambda row: row[0])


def samples(csv_path):
    """[(time, use %, bytes used, bytes of the card, other programs' %)] of the card's monitor file, or []."""
    return columns(csv_path, 'monotonic_seconds', 'gpu_util_percent', 'used_bytes', 'total_bytes', 'other_programs_percent')


def spans(engine, rows):
    """[(step, start, end, reading)] of the engine's part of a run on the monitor's clock: loading, each sampling step
    and each phase of decoding, `reading` what was counted beside it. [] when the steps carry no time."""
    steps = [row for row in _list(_map(engine.get('sampling_memory')).get('steps')) if isinstance(row, dict)
             and _seconds(row.get('monotonic_seconds')) is not None and _seconds(row.get('seconds')) is not None]
    if not steps or not rows:
        return []
    passes = _list(engine.get('sampling_passes'))
    first = len(_list(_map(passes[0]).get('step_seconds'))) if len(passes) >= 2 else len(steps)
    found, begin = [], steps[0]['monotonic_seconds'] - steps[0]['seconds']
    if rows[0][0] < begin:
        load = _seconds(engine.get('load_seconds'))
        found.append(('load', max(rows[0][0], begin - load) if load is not None else rows[0][0], begin, {}))
    for index, row in enumerate(steps):
        found.append(('first' if index < first else 'second', row['monotonic_seconds'] - row['seconds'],
                      row['monotonic_seconds'], row))
    at = steps[-1]['monotonic_seconds']
    phases = [row for row in _list(engine.get('decode_paging')) if isinstance(row, dict) and _seconds(row.get('seconds')) is not None]
    render = _seconds(engine.get('decode_save_seconds'))
    if phases and render is not None:
        # The phases follow each other at the end of decoding; what comes before them (freeing the video model) is a gap.
        end = min(rows[-1][0], at + render + 5)
        at = max(at, end - sum(row['seconds'] for row in phases))
        for row in phases:
            found.append(('render', at, min(at + row['seconds'], rows[-1][0]), row))
            at += row['seconds']
    elif render is not None:
        found.append(('render', at, rows[-1][0], {}))
    return [row for row in found if row[2] > row[1]]


def waited_for(stage, reading, seconds):
    """What an idle card waited for in one span, or None when the readings do not say.

    memory: memory was short. model: a model was being loaded. colors, saving: the processor turned the pictures into
    video colors, the file was written. disk, cpu: a sampling step read from the drive, or the processor worked."""
    delta, drive = _map(reading.get('process_delta')), _map(reading.get('disk_delta'))
    paging = _map(reading.get('paging')) or reading
    if _count(paging.get('swap_in_per_second')) >= SWAP_INS_PER_SECOND or _count(paging.get('memory_pressure_full_avg10')) >= 10:
        return 'memory'
    if stage == 'load':
        return 'model'
    if stage == 'render':
        return PHASES.get(reading.get('phase'))
    busy = _count(drive.get('busy_ms') if drive.get('busy_ms') is not None else drive.get('read_ms')) / 1000
    read = max(_count(delta.get('read_bytes')), _count(drive.get('read_bytes')))
    if min(busy, seconds) >= DISK_BUSY_SHARE * seconds or read >= READ_BYTES_PER_SECOND * seconds:
        return 'disk'
    if _count(delta.get('cpu_user_seconds')) + _count(delta.get('cpu_system_seconds')) >= CPU_SHARE * seconds:
        return 'cpu'
    return None


def stretches(found, rows):
    """[(step, start, end, for)]: each stretch of WAIT_SECONDS or more in which the card waited, within one span."""
    times = [row[0] for row in rows]
    result = []
    for stage, start, end, reading in found:
        inside = rows[bisect.bisect_left(times, start):bisect.bisect_right(times, end)]
        since = None
        reason = waited_for(stage, reading, end - start)
        for at, use, *_ in [*inside, (end, 100., None, None, None)]:
            idle = use is not None and use < IDLE_PERCENT
            if idle and since is None:
                since = at
            elif not idle and since is not None:
                if at - since >= WAIT_SECONDS:
                    result.append((stage, since, at, reason))
                since = None
    return result


def waits(engine, rows):
    """[{stage, seconds, of, for}]: how long the card waited in each step, by what for; `of` is how long that step was watched.

    Only while the monitor ran. A stretch shorter than WAIT_SECONDS is the ordinary gap between two pieces of work."""
    found, watched = {}, {}
    parts = spans(engine, rows)
    for stage, start, end, _ in parts:
        watched[stage] = watched.get(stage, 0.) + (end - start)
    for stage, start, end, reason in stretches(parts, rows):
        found[stage, reason] = found.get((stage, reason), 0.) + end - start
    return [_kept({'stage': stage, 'seconds': round(seconds, 1), 'of': round(watched[stage], 1), 'for': reason})
            for (stage, reason), seconds in sorted(found.items(), key=lambda item: -item[1])]


def timeline(took, engine, rows, total):
    """[(step, start, end)] in seconds from the start of the request, in the order they ran and without a gap: what no
    step claims is `other`, where it was. [] when the record does not place the steps.

    The monitor stops as the request ends (under a second apart in our own works), which puts its clock on the request's.
    Sampling ends with its last step; the passes and loading lie before it one after another, as long as stages() says.
    The prompt has no time of its own in the record: it is put at the start."""
    steps = [row for row in _list(_map(engine.get('sampling_memory')).get('steps')) if isinstance(row, dict)
             and _seconds(row.get('monotonic_seconds')) is not None]
    if not steps or not rows or not total:
        return []
    shift = total - rows[-1][0]
    at = steps[-1]['monotonic_seconds'] + shift
    placed = []
    if took.get('render'):
        end = min(total, at + took['render'] + 5)
        placed.append(('render', end - took['render'], end))
    for name in ('second', 'first', 'load'):
        if took.get(name):
            placed.append((name, at - took[name], at))
            at -= took[name]
    if took.get('prompt'):
        placed.append(('prompt', 0., took['prompt']))
    result, at = [], 0.
    for name, start, end in reversed(placed):
        if start < at - .5 or end > total + .5:
            return []   # the steps do not fit one after another: said by their lengths alone
        start, end = max(at, start), min(end, total)
        if start - at >= .05:
            result.append(('other', at, start))
        else:
            start = at
        result.append((name, start, max(start, end)))
        at = max(start, end)
    if total - at >= .05:
        result.append(('other', at, total))
    return result


def idle(engine, rows, total, placed):
    """[{at, seconds, step, for}]: each stretch of IDLE_SHOWN seconds or more in which the card waited, on the request's
    clock; `for` as in waits, left out when the readings do not say. Neighbours that waited for the same are one."""
    if not rows or not placed:
        return []
    shift = total - rows[-1][0]
    parts, at = [], rows[0][0]
    # Loading ends where the timeline ends it; what is prepared from there to the first sampling step is no loading.
    found = [('load', start - shift, end - shift, {}) for name, start, end in placed if name == 'load']
    found += [row for row in spans(engine, rows) if row[0] != 'load']
    for stage, start, end, reading in [*found, (None, rows[-1][0], rows[-1][0], {})]:
        if start > at:
            parts.append((None, at, start, {}))
        if stage is not None:
            parts.append((stage, max(at, start), end, reading))
        at = max(at, end)
    joined = []
    for _, start, end, reason in stretches([row for row in parts if row[2] > row[1]], rows):
        start, end = start + shift, end + shift
        step = max(placed, key=lambda row: min(end, row[2]) - max(start, row[1]))[0]
        if joined and joined[-1][3:] == [step, reason] and start - joined[-1][1] <= WAIT_SECONDS:
            joined[-1][1] = end
        else:
            joined.append([start, end, None, step, reason])
    return [_kept({'at': round(start, 1), 'seconds': round(end - start, 1), 'step': step, 'for': reason})
            for start, end, _, step, reason in joined if end - start >= IDLE_SHOWN]


def band(csv_path, total, detail=False):
    """How busy the card was through a run, from the work's own monitor file; None without one (a deleted work).

    {start, every, use: [%]}: `start` is the second of the request the first value begins at, each value the mean over
    `every` seconds, null where nothing was read. With detail also memory_gb (most), temperature (most) and watts (mean)."""
    rows = columns(csv_path, 'monotonic_seconds', 'gpu_util_percent', 'used_bytes', 'temperature_c', 'power_mw')
    if not rows or not total:
        return None
    every = next((one for one in (.5, 1., 2., 5., 10.) if total / one <= BAND_VALUES), 30.)
    shift, first = total - rows[-1][0], rows[0][0]
    # A record longer than the request (an earlier attempt's readings) is shown from the request's start.
    rows = [row for row in rows if row[0] + shift >= 0]
    first = max(first, -shift)
    slots = [[] for _ in range(int((rows[-1][0] - first) / every) + 1)]
    for row in rows:
        slots[int((row[0] - first) / every)].append(row)
    def series(index, reduce, scale=1., digits=0):
        result = []
        for slot in slots:
            values = [row[index] for row in slot if row[index] is not None]
            value = round(reduce(values) * scale, digits) if values else None
            result.append(int(value) if value is not None and not digits else value)
        return result
    result = dict(start=round(first + shift, 1), every=every, use=series(1, mean))
    if detail:
        result.update({name: values for name, values in (('memory_gb', series(2, max, 1 / 2**30, 1)), ('temperature', series(3, max)),
                                                         ('watts', series(4, mean, 1e-3))) if any(value is not None for value in values)})
    return result


def evidence(report, csv_path=None):
    """The readings the causes are judged from. A reading that was not taken is left out."""
    engine = _map(report.get('video'))
    measured = _map(worker_gpu(report))
    busy, clock = _map(measured.get('busy_activity')), {}
    counted, reasons = _count(busy.get('clock_reason_samples')), _map(busy.get('clock_reason_counts'))
    result = {}
    if counted:
        share = lambda *names: round(min(1., max(_count(reasons.get(name)) for name in names) / counted), 3)
        clock = _map(busy.get('sm_clock_mhz'))
        result.update(samples=int(counted), hot=share('sw_thermal', 'hw_thermal'), capped=share('sw_power_cap'),
                      braked=share('hw_power_brake'), clock=_round(_count(clock.get('mean')) or None, 0),
                      temperature=_round(_count(_map(busy.get('temperature_c')).get('maximum')) or None, 0))
    programs = _map(measured.get('other_programs'))
    if _count(programs.get('checks')) >= 30:
        result.update(others=_round(_count(programs.get('other_mean_percent'))),
                      own=_round(_count(programs.get('helpers_mean_percent'))) if programs.get('helpers_counted') is True else None)
    awake = _map(report.get('keep_awake'))
    if type(awake.get('battery')) is bool:
        result['battery'] = awake['battery']
    from .slow_cause import others_bytes
    held = others_bytes(report.get('profile'), report.get('resource_planning'))
    steps = [dict(row) for row in _list(_map(engine.get('sampling_memory')).get('steps')) if isinstance(row, dict)]
    over = [_map(_map(row.get('windows')).get('local')).get('over_budget_samples') for row in steps]
    over = [value for value in over if type(value) in (int, float)]
    result.update(held_gb=None if held is None else round(held / 2**30, 1),
                  over_budget=round(sum(value > 0 for value in over) / len(over), 2) if over else None)
    slow_by = report.get('slow_by')
    if slow_by in ('paging', 'vram_others', 'disk', 'power'):
        result['slow_by'] = slow_by
    if csv_path is not None and steps and step_activity(csv_path, steps):
        used = [_map(row.get('device_activity')).get('gpu_util_mean_percent') for row in steps]
        used = [value for value in used if type(value) in (int, float)]
        result['use'] = round(median(used)) if used else None
    reads = [_count(_map(row.get('process_delta')).get('read_bytes')) for row in steps]
    built = [sum(_count(value) for value in _map(_map(row.get('compiler')).get('time_seconds')).values()) for row in steps]
    result.update(read_gb=round(sum(reads) / 2**30, 1) if reads else None, built=round(sum(built), 1) if built else None)
    attempts = _list(report.get('resource_attempts'))
    compatibility = _map(report.get('compatibility'))
    config = _map(_map(report.get('profile')).get('engine'))
    attention = _word(config.get('attention'))
    offload = _map(engine.get('offload'))
    result.update(
        retries=max(0, len(attempts) - 1) if attempts else None,
        resumed=True if report.get('resumed_run') or engine.get('sampling_reused') is True else None,
        level=compatibility.get('level') if type(compatibility.get('level')) is int else None,
        level_manual=True if _count(compatibility.get('level')) and compatibility.get('origin') == 'manual' else None,
        portable=True if report.get('compat_route') else None,
        attention=attention, blocks=config.get('resident_blocks') if type(config.get('resident_blocks')) is int else None,
        ahead=offload.get('prefetch') if type(offload.get('prefetch')) is bool else None,
        model_kept=engine.get('resident_engine_cache_hit') if type(engine.get('resident_engine_cache_hit')) is bool else None,
        decoder_kept=engine.get('resident_vae_cache_hit') if type(engine.get('resident_vae_cache_hit')) is bool else None,
        saved_while_rendering=engine.get('streamed_video_output') if type(engine.get('streamed_video_output')) is bool else None)
    peak, total = measured.get('gpu_peak_bytes'), _map(_map(_map(report.get('profile')).get('policy')).get('hardware')).get('vram_total')
    if _count(peak) and _count(total):
        result['peak_gb'], result['card_gb'] = round(peak / 2**30, 1), round(total / 2**30, 1)
    return _kept(result)


def row(report, csv_path=None, *, identity=None, at=None, release=None):
    """The row of a finished request, or None for one that cannot be compared (it failed, or kept no times)."""
    if not isinstance(report, dict) or report.get('success') is not True or not isinstance(report.get('video'), dict):
        return None
    what, total = kind(report), _seconds(report.get('request_seconds'))
    if what is None or not total or _seconds(report['video'].get('sample_seconds')) is None:
        return None
    steps, reused = stages(report)
    if what.get('part') == 'second_pass':
        reused = [name for name in reused if name != 'first']   # every run of this kind has it from the preview
    watched = samples(csv_path) if csv_path is not None else []
    build = _map(report.get('runtime_code')).get('version')
    placed = timeline(steps, report['video'], watched, total)
    return _kept(dict(
        v=VERSION, id=identity if isinstance(identity, str) and IDENTITY.fullmatch(identity) else None,
        at=round(at) if type(at) in (int, float) and at > 0 else None,
        release=_word(release), build=_word(build), key=key(what), kind=what, total=round(total, 2), stages=steps,
        reused=reused or None, timeline=[[name, round(start, 1), round(end, 1)] for name, start, end in placed] or None,
        idle=idle(report['video'], watched, total, placed) or None, waits=waits(report['video'], watched) if watched else None,
        busy=round(100 * sum(one[1] >= IDLE_PERCENT for one in watched if one[1] is not None)
                   / max(1, sum(one[1] is not None for one in watched))) if watched else None,
        evidence=evidence(report, csv_path)))


def append(root, values):
    """Add rows; never raises. One write, so two finishing runs do not mix their lines."""
    try:
        lines = []
        for value in values:
            line = (json.dumps(value, separators=(',', ':')) + '\n').encode()
            if len(line) > ROW_BYTES:
                line = (json.dumps({k: v for k, v in value.items() if k not in ('waits', 'idle')}, separators=(',', ':')) + '\n').encode()
            lines.append(line)
        path = Path(root) / FILE
        with _LOCK:
            if path.is_symlink():
                return False
            with open(path, 'ab', buffering=0) as stream:
                stream.write(b''.join(lines))
            if path.stat().st_size > FILE_BYTES:
                kept = path.read_bytes().splitlines(keepends=True)
                kept = [line for line in kept[:len(kept) // 2] if line.startswith(FILLED[:-1])] + kept[len(kept) // 2:]
                pending = path.with_name(path.name + '.tmp')
                pending.write_bytes(b''.join(kept))
                os.replace(pending, path)
        return True
    except (OSError, TypeError, ValueError):
        return False


def record(destination, report, root=None):
    """Keep the row of a video just made in the library; anything else, and any failure, is left alone."""
    try:
        identity = '/'.join(Path(destination).parent.parts[-2:])
        if not IDENTITY.fullmatch(identity):
            return False
        from .paths import data_root
        from .release_notes import installed_details
        release = installed_details(Path(__file__).parent).get('product_version')
        value = row(report, Path(destination).with_suffix('.engine.gpu.csv'), identity=identity, at=time.time(), release=release)
        return value is not None and append(root or data_root(), [value])
    except Exception:   # noqa: BLE001 - never a reason for a finished video to fail
        return False


def _made(path, identity):
    """When a work was made: its record's time, or its folder's day when the files were copied later."""
    written = path.stat().st_mtime
    try:
        day = time.mktime(time.strptime(identity[:10], '%Y-%m-%d'))
    except (ValueError, OverflowError):
        return written
    return written if day <= written < day + 2 * 86400 else day + 43200


def fill(root, output_directory):
    """Once: the rows of works made before these were kept, from their own records. Those have no release number."""
    path = Path(root) / FILE
    try:
        if path.is_file() and any(line.startswith(FILLED[:-1]) for line in path.read_bytes().splitlines()):
            return 0
        works = []
        for one in (Path(output_directory) / 'FreeVideo').glob('*/*/video.request.json'):
            identity = '/'.join(one.parent.parts[-2:])
            if IDENTITY.fullmatch(identity) and not one.is_symlink():
                works.append((_made(one, identity), identity, one))
    except OSError:
        return 0
    have = {value.get('id') for value in rows(root)}
    found = []
    for at, identity, one in sorted(works)[-FILL_WORKS:]:
        if identity in have:
            continue
        try:
            value = row(json.loads(one.read_text(encoding='utf-8')), one.with_name('video.engine.gpu.csv'), identity=identity, at=at)
        except Exception:   # noqa: BLE001 - one odd record does not lose the others
            continue
        if value is not None:
            found.append(value)
    append(root, [*found, json.loads(FILLED)])
    return len(found)


def rows(root):
    """Every row that can be read, the last one of a work winning, oldest first. A cut or foreign line is left out."""
    path = Path(root) / FILE
    try:
        if path.is_symlink() or path.stat().st_size > 2 * FILE_BYTES:
            return []
        lines = path.read_bytes().splitlines()
    except OSError:
        return []
    found, plain = {}, []
    for line in lines:
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if (not isinstance(value, dict) or value.get('v') != VERSION or not isinstance(value.get('stages'), dict)
                or not isinstance(value.get('kind'), dict) or not _seconds(value.get('total'))):
            continue
        if isinstance(value.get('id'), str):
            found[value['id']] = value
        else:
            plain.append(value)
    return sorted([*found.values(), *plain], key=lambda value: value.get('at') or 0)
