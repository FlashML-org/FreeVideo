"""What a diagnostic report says of a video made by a model of its own (video_part), in the places a reader already looks.

Such a video has none of the engine's receipts: what there is to go by is what the model's process said of itself (its stages,
steps and notes) and the computer as the installation read it. A video of the built-in model is left as it was."""
import json
import math
import re
import time
from pathlib import Path

from .video_models import BUILT_IN

# The process's stages, under the names the report has for the same work.
STAGES = (('text_encoding', '读提示词', ('encode',)), ('model_load', '载入模型', ('load',)), ('sampling', '采样', ('sample',)),
          ('decode_save', '解码与视频保存', ('decode', 'save')))
NAME = re.compile(r'[a-z][a-z0-9_]{0,40}')
ROWS, TEXT, DEPTH = 200, 200, 3
EVENT_BYTES = 2 * 2**20
MEMORY = ('total_bytes', 'available_bytes', 'physical_available_bytes', 'commit_available_bytes', 'commit_total_bytes')
HARDWARE = ('gpu_name', 'system', 'architecture', 'driver_version', 'torch_version', 'cuda_version', 'capability', 'vram_total',
            'vram_free', 'ram_total', 'ram_available')


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


def _plain(value, depth=0):
    """A note of the process, which may be of any shape: numbers, yes or no and short words, a few levels deep. Words are
    scrubbed with the rest of the report."""
    if value is None or type(value) is bool:
        return value
    if type(value) in (int, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return value[:TEXT]
    if depth < DEPTH and isinstance(value, dict):
        return {key: _plain(item, depth + 1) for key, item in list(value.items())[:ROWS]
                if isinstance(key, str) and NAME.fullmatch(key)}
    if depth < DEPTH and isinstance(value, (list, tuple)):
        return [_plain(item, depth + 1) for item in value[:ROWS]]
    return None


def made_by(request, bridge):
    """What the request says of the model that drew it, or None for the built-in one."""
    used = request.get('video_model') or bridge.get('video_model')
    return used if isinstance(used, dict) and used.get('id') not in (None, '', BUILT_IN) else None


def so_far(folder, now=None):
    """What a video that is not finished has done, from the lines its model's process wrote as it went (video_part's events.jsonl, each
    with its time): the run's own record has them only once it ends, and a report asked for while it runs would show none of it.
    {} where there is nothing to read. `now`: it is still running, and for how long it has said nothing counts."""
    from .diagnostics import read_bounded
    try:
        lines = read_bounded(Path(folder) / 'events.jsonl', EVENT_BYTES)[0].split(b'\n')
    except (OSError, ValueError):
        return {}
    stages, steps, notes, stage, began, since, last, at = {}, [], {}, None, None, None, None, None
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        said = _number(row.get('time')) if isinstance(row, dict) else None
        if said is None:
            continue
        began, before, last = said if began is None else began, last, said
        if stage:
            stages[stage] = max(0., said - since)
        if row.get('event') == 'stage' and isinstance(row.get('stage'), str) and NAME.fullmatch(row['stage']):
            stage, since = row['stage'], said - stages.get(row['stage'], 0.)
        elif row.get('event') == 'step' and type(row.get('done')) is int:
            seconds, at = _number(row.get('seconds')), row['done']
            steps.append(seconds if seconds is not None else max(0., said - before) if before is not None else 0.)
        elif row.get('event') == 'note':
            notes.update({key: value for key, value in row.items() if key not in ('event', 'time')})
    if began is None:
        return {}
    found = dict(started_at=began, stage=stage, stage_seconds={key: round(value, 3) for key, value in stages.items()},
                 step_seconds=[round(value, 3) for value in steps], steps_done=at, part=notes)
    if now is not None:
        found.update(seconds_so_far=round(max(0., now - began), 1), silent_seconds=round(max(0., now - last), 1))
    return found


def process_now(pid, gpu=None):
    """What the model's process holds and has done at this moment, and what the computer has left: whether it works, waits or reads
    shows by these. {} for one that is not there or cannot be read."""
    found = {}
    try:
        import psutil
        process = psutil.Process(pid)
        with process.oneshot():
            memory, cpu = process.memory_info(), process.cpu_times()
            found.update(alive=True, cpu_seconds=round(cpu.user + cpu.system, 1), ram_bytes=memory.rss,
                         committed_bytes=getattr(memory, 'private', None))
        traffic = process.io_counters()
        found.update(disk_read_bytes=traffic.read_bytes, disk_written_bytes=traffic.write_bytes)
    except Exception as error:      # noqa: BLE001 - a reading only: the report is written all the same
        if type(error).__name__ == 'NoSuchProcess':
            found['alive'] = False
    try:
        from .system import system_memory
        memory = system_memory()
        found['computer'] = {key: memory[key] for key in MEMORY if _number(memory.get(key)) is not None}
    except Exception:       # noqa: BLE001 - as above
        pass
    try:
        from .resident_process import gpu_memory
        used, total = gpu_memory(gpu)[:2] if gpu else (None, None)
        found.update(gpu_used_bytes=_number(used), gpu_total_bytes=_number(total))     # the whole card, other programs with it
    except Exception:       # noqa: BLE001 - as above
        pass
    return {key: value for key, value in found.items() if value is not None}


def log_part(output, bridge, live):
    """(file, from where on) of what the process printed for this video: a file of the video's own once it ended, the process's while it
    runs, where what it printed for the videos before is left out. None where there is none."""
    own = Path(output).with_name('run.log')
    if own.is_file():
        return own, 0
    start = bridge.get('log_from')
    if live and bridge.get('status') == 'running' and type(start) is int and isinstance(bridge.get('installation'), str):
        return Path(bridge['installation']) / 'logs' / 'video-part.log', start
    return None


def log_tail(output, bridge, live, limit):
    """The last of it as bytes, from the beginning of a line; b'' where there is none."""
    from .diagnostics import is_link
    found = log_part(output, bridge, live)
    if found is None or is_link(found[0]):
        return b''
    path, start = found
    try:
        with open(path, 'rb') as stream:
            size = stream.seek(0, 2)
            cut = size - limit > start
            stream.seek(size - limit if cut else min(start, size))
            said = stream.read(limit)
    except OSError:
        return b''
    return said.partition(b'\n')[2] if cut else said


def fill(summary, request, bridge, hardware, folder=None, live=False, gpu=None):
    """Puts into `summary` (support_report.summarize) what such a video has; returns whether it was one.
    `request`: what a finished video saved, empty for one that was not made; `bridge`: the record the run kept; `folder`: the video's own,
    read for what the record does not have yet; `live`: it is being made now, on the card `gpu`."""
    used = made_by(request, bridge)
    if used is None:
        return False
    done = request.get('success') is True
    going = {} if done or folder is None or bridge.get('stage_seconds') else so_far(folder, time.time() if live else None)
    failed = {} if live else dict(failed_stage=_plain(bridge.get('stage')), failure=_plain(bridge.get('error_code')))
    bridge = dict(going, **{key: value for key, value in bridge.items() if value not in (None, [], {})})      # one that was cancelled has them empty
    said = lambda name, other: request.get(name) if done else bridge.get(other or name)
    stages = said('stage_seconds', None)
    stages = stages if isinstance(stages, dict) else {}
    steps = said('step_seconds', None)
    steps = steps if isinstance(steps, list) and all(_number(value) is not None for value in steps) else []
    total = _number(said('request_seconds', 'bridge_seconds'))
    rows = []
    for name, zh, parts in STAGES:
        seconds = [value for value in (_number(stages.get(one)) for one in parts) if value is not None]
        rows.append(dict(stage=name, label_zh=zh, seconds=sum(seconds) if seconds else None))
    measured = sum(row['seconds'] or 0 for row in rows)
    complete = all(row['seconds'] is not None for row in rows)
    if total is not None and measured <= total + .01:
        rows.append(dict(stage='other_or_unmeasured', label_zh='其他／未单独计时', seconds=max(0., total - measured)))
    for row in rows:
        row['request_percent'] = 100 * row['seconds'] / total if total and row['seconds'] is not None and measured <= total + .01 else None
    ranked = sorted((row for row in rows if row['seconds'] is not None), key=lambda row: row['seconds'], reverse=True)
    model = dict(_plain(used), steps=_number(said('steps', None)), kept_model=_plain(said('kept_model', 'kept')),
                 sound=_plain(request.get('sound')), disk_read_bytes=_number(said('disk_read', None)),
                 disk_written_bytes=_number(said('disk_written', None)), notes=_plain(said('part', None)) or {})
    if not done:
        model.update(failed)
    if going:
        model['progress'] = {key: going[key] for key in ('started_at', 'stage', 'steps_done', 'seconds_so_far', 'silent_seconds') if going.get(key) is not None}
        if live and type(bridge.get('pid')) is int:
            model['process'] = process_now(bridge['pid'], gpu)
    summary.update(video_model=model, status='complete' if done else 'incomplete', request_seconds=total, stages=rows,
                   accounting='complete stage timers' if complete else 'partial: missing stage timers',
                   largest_category=ranked[0]['stage'] if ranked else None, step_seconds=steps, completed_nfe=len(steps),
                   seconds_per_completed_nfe=sum(steps) / len(steps) if steps else None,
                   geometry=summary.get('geometry') or bridge.get('geometry'),
                   hardware=summary.get('hardware') or {key: hardware[key] for key in HARDWARE if key in hardware},
                   findings=[])
    return True
