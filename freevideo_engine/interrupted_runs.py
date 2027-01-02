"""Videos cut off without an end: the computer restarted or lost power, or FreeVideo was stopped by force.

Each video's run folder holds its record (comfy-request.json). A run that ended says how; one that was cut off still
says 'starting' or 'running'. After ComfyUI starts, such a video of the creation panel gets its line in the finished-job
record as interrupted, with the id of its diagnostic report, so the task list shows it and the report can be exported.
Only ids, times and a fixed code go into that line. A video already made and checked when the restart came (its record
still says running but also that its file was saved and checked, and the file is there) gets its line as done, with its
library id, never as interrupted. A record that says complete is never listed here: its line was written as it ended
(and the finished-job record keeps only its last rows, so an old one without a line is not news).

A picture (H3, Qwen) has no run folder of its own: while one is made, a folder under FreeVideo/.image-runs holds the
same kind of record, the picture's report as it stood at the last stage, and the card's samples. It is removed when the
picture ends; one still there after a restart is listed as an interrupted picture the same way.
"""
import json
import logging
import os
from pathlib import Path
import re
import shutil
import threading
import time

from . import jobs_journal, shared_file
from .long_paths import io_path
from .runtime_alias import is_junction

_LOG = logging.getLogger(__name__)
RECORD = 'comfy-request.json'
IMAGE_RUNS = '.image-runs'
IMAGE_SAMPLES = 'gpu.csv'
UNFINISHED = ('starting', 'running')
READ_BYTES = 1024 * 1024
DAY = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')
_LOCK = threading.Lock()
_SWEPT = set()


def note(state, report_id):
    """Name the creation panel's video in a run's record as it starts, with the id of its report. Whether it did."""
    from .job_record import running
    job = running()
    if job is None:
        return False
    state['job'] = dict(id=job['id'], origin=job['origin'], report=report_id)
    return True


def _owner_alive(state, written):
    """Whether the process the record names still runs: another ComfyUI may share the output folder. A process id that a
    later process was given (after a restart of the computer) started after the record was written."""
    pid = state.get('pid')
    if type(pid) is not int or pid <= 0:
        return False
    try:
        import psutil
        process = psutil.Process(pid)
        if process.create_time() > written + 1:
            return False
        return any('freevideo_engine' in part for part in process.cmdline())
    except Exception:
        return False


def _made(folder, state):
    """Whether the run, cut off in its last steps, has its video in its folder, made: its record says the file was saved
    and checked."""
    if state.get('status') not in UNFINISHED or state.get('output_saved') is not True:
        return False
    output = state.get('output')
    if not isinstance(output, str) or not output:
        return False
    try:
        return os.stat(os.path.join(folder, os.path.basename(output.replace('\\', '/')))).st_size > 0
    except OSError:
        return False


def _cut_off(folder, since, now):
    """(id, report id, started, kind, status, result) of the run in `folder` when it ended without its line before
    `since`, else None. status: interrupted, or done (result: its library id) for a video made before the restart."""
    record = os.path.join(folder, RECORD)
    try:
        info = os.stat(record)
        if info.st_mtime >= since or now - info.st_mtime > jobs_journal.KEEP_SECONDS or info.st_size > READ_BYTES:
            return None
        with open(record, 'rb') as stream:
            state = json.loads(stream.read(READ_BYTES))
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict):
        return None
    kind = 'image' if state.get('kind') == 'image' else 'video'
    if state.get('status') not in UNFINISHED or state.get('listed') is True:
        return None
    made = kind == 'video' and _made(folder, state)
    job = state.get('job')
    if not isinstance(job, dict) or job.get('origin') != 'page':
        return None
    identity, report = job.get('id'), job.get('report')
    if not isinstance(identity, str) or not isinstance(report, str) or not jobs_journal.REPORT.fullmatch(report):
        return None
    if _owner_alive(state, info.st_mtime):
        return None
    try:
        started = os.stat(os.path.join(folder, 'prompt.txt')).st_mtime   # written once, as the run begins
    except OSError:
        started = state.get('started_at') if state.get('kind') == 'image' else None
        if type(started) not in (int, float) or not started > 0:
            started = None
    if made:
        return identity, report, started, kind, 'done', os.path.basename(os.path.dirname(folder)) + '/' + os.path.basename(folder)
    return identity, report, started, kind, 'interrupted', None


def _remove(folder):
    shutil.rmtree(folder, ignore_errors=True)


def _discarded(folder, now):
    """Whether a picture's folder is of no use: its record says it ended (the folder could not be removed then), it has
    no record and is a day old, or it was cut off more than a week ago and its process is gone."""
    record = os.path.join(folder, RECORD)
    try:
        info = os.stat(record)
    except FileNotFoundError:
        try:
            return now - os.stat(folder).st_mtime > 24 * 3600
        except OSError:
            return False
    except OSError:
        return False
    try:
        with open(record, 'rb') as stream:
            state = json.loads(stream.read(READ_BYTES))
    except (OSError, ValueError):
        state = None
    if not isinstance(state, dict):
        return now - info.st_mtime > jobs_journal.KEEP_SECONDS
    if state.get('status') not in UNFINISHED:
        return True
    return now - info.st_mtime > jobs_journal.KEEP_SECONDS and not _owner_alive(state, info.st_mtime)


def sweep(output_root, since):
    """List the videos cut off before `since` (when this ComfyUI started) that the finished-job record does not know.
    Returns how many were added."""
    root = Path(output_root)
    now = time.time()
    found = [run for _, run in _runs(root, since, now)]
    if not found:
        return 0
    known = {row['id'] for row in jobs_journal.read(root=root)}
    added = 0
    for identity, report, started, kind, status, result in found:
        if identity in known:
            continue
        known.add(identity)
        # finished_at is when it was found: the task list shows lines from the last hours, and this one is news now.
        row = dict(id=identity, kind=kind, origin='page', status=status, started_at=started, finished_at=now, report=report)
        row.update(failure='engine_restarted') if status == 'interrupted' else row.update(result=result)
        jobs_journal.append(row, root=root)
        added += 1
    return added


def listed(output_root, identities):
    """These are listed elsewhere (later.after_a_crash), under a new id when they are made: no later start lists the runs that were cut
    off. The folders stay, for their reports. Never raises."""
    try:
        now = time.time()
        for folder, (identity, _, _, _, status, _) in _runs(Path(output_root), now + 1, now):
            if identity not in identities or status != 'interrupted':
                continue
            record = Path(folder) / RECORD
            try:
                before, state = os.stat(record), json.loads(record.read_bytes())
                temporary = record.with_name(RECORD + '.partial')
                temporary.write_text(json.dumps(dict(state, listed=True), ensure_ascii=False), encoding='utf-8')
                os.utime(temporary, ns=(before.st_atime_ns, before.st_mtime_ns))      # it is dropped by its age
                os.replace(temporary, record)
            except (OSError, ValueError):
                _LOG.warning('What was cut off may be listed twice.', exc_info=True)
    except Exception:
        _LOG.warning('What was cut off may be listed twice.', exc_info=True)


def _runs(root, since, now):
    """The folder of each run that was cut off before `since`, and what _cut_off says of it."""
    first = time.strftime('%Y-%m-%d', time.gmtime(now - jobs_journal.KEEP_SECONDS - 24 * 3600))
    folders = []
    try:
        images = os.path.join(io_path(root / 'FreeVideo'), IMAGE_RUNS)
        for run in list(os.scandir(images)):
            if not run.is_dir(follow_symlinks=False) or is_junction(run.path):   # a link is never followed or removed
                continue
            if jobs_journal.REPORT.fullmatch(run.name) and _discarded(run.path, now):   # only the folders made here
                _remove(run.path)
                continue
            folders.append(run.path)
    except OSError:
        pass
    try:
        days = [day.path for day in os.scandir(io_path(root / 'FreeVideo'))
                if DAY.fullmatch(day.name) and day.name >= first and day.is_dir(follow_symlinks=False)]
    except OSError:
        return []
    for day in days:
        try:
            folders += [run.path for run in os.scandir(day) if run.is_dir(follow_symlinks=False)]
        except OSError:
            continue
    return [(folder, run) for folder in folders if (run := _cut_off(folder, since, now)) is not None]


def last_run(output_root):
    """The folder of the video that was begun last, where it did not come to its end; else None."""
    root = Path(io_path(Path(output_root) / 'FreeVideo'))
    for day in sorted((day for day in root.iterdir() if DAY.fullmatch(day.name)), reverse=True)[:2]:
        records = [run / RECORD for run in day.iterdir() if (run / RECORD).is_file()]
        if records:
            latest = max(records, key=lambda path: path.stat().st_mtime)
            state = json.loads(latest.read_text(encoding='utf-8'))
            return latest.parent if state.get('status') in UNFINISHED else None
    return None


def once(output_root, since):
    """sweep, once for each output folder in this process. Never raises."""
    with _LOCK:
        key = str(output_root)
        if key in _SWEPT:
            return
        _SWEPT.add(key)
        try:
            added = sweep(output_root, since)
            if added:
                _LOG.info('[FreeVideo] Listed %d video(s) or picture(s) that did not finish before FreeVideo restarted.', added)
        except Exception:
            _LOG.warning('Videos that did not finish could not be listed.', exc_info=True)


def _image_folder(output_root, report_id):
    if not isinstance(report_id, str) or not jobs_journal.REPORT.fullmatch(report_id):
        return None
    return Path(output_root) / 'FreeVideo' / IMAGE_RUNS / report_id


def _write_image_record(folder, key, report_id, snapshot, started):
    state = dict(kind='image', status='running', pid=os.getpid(), started_at=started,
                 job=dict(id=str(key), origin='page', report=report_id), report=snapshot)
    folder = io_path(folder)
    temporary = folder / (RECORD + '.partial')
    temporary.write_text(json.dumps(state, allow_nan=False), encoding='utf-8')
    shared_file.replace(temporary, folder / RECORD)


def image_start(output_root, key, report_id, snapshot):
    """Record that a picture is being made, with the id of its report and the report as it stands. The run's folder, or
    None when it could not be made (the picture then runs as before). Never raises."""
    try:
        folder = _image_folder(output_root, report_id)
        if folder is None or not key:
            return None
        folder = io_path(folder)
        base = folder.parent
        if base.is_symlink() or folder.is_symlink():
            return None
        folder.mkdir(parents=True, exist_ok=True)
        _write_image_record(folder, key, report_id, snapshot, time.time())
        return folder
    except Exception:
        _LOG.debug('The picture\'s record could not be written.', exc_info=True)
        return None


def image_update(folder, key, report_id, snapshot):
    """The picture's report after a new stage. Never raises."""
    try:
        state = json.loads((io_path(folder) / RECORD).read_bytes())
        _write_image_record(folder, key, report_id, snapshot, state.get('started_at'))
    except Exception:
        _LOG.debug('The picture\'s record could not be updated.', exc_info=True)


def image_end(folder):
    """The picture ended: its record and samples are not needed. The record goes first, alone, and when it cannot be
    removed it is rewritten as ended, so that a folder that cannot be removed (a file held open, read only) never lists
    a finished picture as interrupted. Never raises."""
    if folder is None:
        return
    try:
        folder = io_path(folder)
        record = folder / RECORD
        try:
            os.remove(record)
        except FileNotFoundError:
            pass
        except OSError:
            try:
                temporary = folder / (RECORD + '.partial')
                temporary.write_text(json.dumps(dict(kind='image', status='ended')), encoding='utf-8')
                shared_file.replace(temporary, record)
            except OSError:
                _LOG.debug('The picture\'s record could not be closed.', exc_info=True)
        shutil.rmtree(folder, ignore_errors=True)
    except Exception:
        pass


def image_report(output_root, report_id):
    """The report of a picture that an earlier process was making when it was cut off, with the card's samples as
    numbers; None when there is no such run or its process still runs."""
    try:
        folder = _image_folder(output_root, report_id)
        if folder is None:
            return None
        folder = io_path(folder)
        if folder.is_symlink():
            return None
        record = folder / RECORD
        info = os.stat(record)
        if info.st_size > READ_BYTES * 4:
            return None
        state = json.loads(record.read_bytes())
        report = state.get('report') if isinstance(state, dict) else None
        job = state.get('job') if isinstance(state, dict) else None
        if (not isinstance(report, dict) or state.get('kind') != 'image' or state.get('status') not in UNFINISHED
                or not isinstance(job, dict) or job.get('report') != report_id or _owner_alive(state, info.st_mtime)):
            return None
        report = dict(report, outcome='interrupted', current_stage=report.get('current_stage'))
        report['snapshot'] = dict(restarted_since_run=True)
        from .monitoring import last_samples
        samples = last_samples(folder / IMAGE_SAMPLES)
        if samples:
            report['gpu_samples'] = samples
        return report
    except (OSError, ValueError):
        return None
