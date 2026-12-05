"""Videos cut off without an end: the computer restarted or lost power, or FreeVideo was stopped by force.

Each video's run folder holds its record (comfy-request.json). A run that ended says how; one that was cut off still
says 'starting' or 'running'. After ComfyUI starts, such a video of the creation panel gets its line in the finished-job
record as interrupted, with the id of its diagnostic report, so the task list shows it and the report can be exported.
Only ids, times and a fixed code go into that line.
"""
import json
import logging
import os
from pathlib import Path
import re
import threading
import time

from . import jobs_journal
from .long_paths import io_path

_LOG = logging.getLogger(__name__)
RECORD = 'comfy-request.json'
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


def _cut_off(folder, since, now):
    """(id, report id, started) of the run in `folder` when it was cut off before `since`, else None."""
    record = os.path.join(folder, RECORD)
    try:
        info = os.stat(record)
        if info.st_mtime >= since or now - info.st_mtime > jobs_journal.KEEP_SECONDS or info.st_size > READ_BYTES:
            return None
        with open(record, 'rb') as stream:
            state = json.loads(stream.read(READ_BYTES))
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict) or state.get('status') not in UNFINISHED:
        return None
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
        started = None
    return identity, report, started


def sweep(output_root, since):
    """List the videos cut off before `since` (when this ComfyUI started) that the finished-job record does not know.
    Returns how many were added."""
    root = Path(output_root)
    now = time.time()
    first = time.strftime('%Y-%m-%d', time.gmtime(now - jobs_journal.KEEP_SECONDS - 24 * 3600))
    found = []
    try:
        days = [day.path for day in os.scandir(io_path(root / 'FreeVideo'))
                if DAY.fullmatch(day.name) and day.name >= first and day.is_dir(follow_symlinks=False)]
    except OSError:
        return 0
    for day in days:
        try:
            folders = [run.path for run in os.scandir(day) if run.is_dir(follow_symlinks=False)]
        except OSError:
            continue
        found += filter(None, (_cut_off(folder, since, now) for folder in folders))
    if not found:
        return 0
    known = {row['id'] for row in jobs_journal.read(root=root)}
    added = 0
    for identity, report, started in found:
        if identity in known:
            continue
        known.add(identity)
        # finished_at is when it was found: the task list shows lines from the last hours, and this one is news now.
        jobs_journal.append(dict(id=identity, kind='video', origin='page', status='interrupted', started_at=started,
                                 finished_at=now, failure='engine_restarted', report=report), root=root)
        added += 1
    return added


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
                _LOG.info('[FreeVideo] Listed %d video(s) that did not finish before FreeVideo restarted.', added)
        except Exception:
            _LOG.warning('Videos that did not finish could not be listed.', exc_info=True)
