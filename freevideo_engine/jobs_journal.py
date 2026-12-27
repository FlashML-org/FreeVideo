"""The short record of finished generations that a restart or a closed page cannot lose.

One file in the output root, written by the server process only: a row is added when a job ends
(done, failed, cancelled or interrupted) and rows older than a week, or beyond the newest 200, are dropped.
A write that fails is logged and never reaches the job; a damaged file reads as empty."""
import json
import logging
import math
import os
import re
import stat
import threading
import time
import uuid

from .long_paths import io_path
from . import monitoring, shared_file

NAME = 'jobs-journal.json'
LIMIT = 200
KEEP_SECONDS = 7 * 24 * 3600
# Only these fields are kept. A prompt, a reference name or a path never reaches the file: it records that a job ran, not what it was about.
FIELDS = ('id', 'kind', 'origin', 'status', 'phase', 'created_at', 'started_at', 'finished_at', 'result', 'failure', 'report')
FINAL = ('done', 'failed', 'cancelled', 'interrupted')
_LOCK = threading.Lock()
_LOG = logging.getLogger(__name__)


TIMES = ('created_at', 'started_at', 'finished_at')
CODE = re.compile(r'[A-Za-z0-9_.:-]{1,64}')
LIBRARY = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}/[A-Za-z0-9_-]{1,64}')
# The id of a run's diagnostic report (comfy_progress.REPORTS).
REPORT = re.compile(r'[0-9a-f]{32}')
CHOICES = dict(kind=('video', 'image', 'chain'), status=('queued', 'running') + FINAL, origin=('page', 'agent'))


def clean(row):
    """Keep a field only when its value is a plain number or a short code; anything else is dropped, so nothing
    free-form (a message, a path, a prompt) can reach the file. None when the row has no usable id."""
    if not isinstance(row, dict):
        return None
    out = {}
    for key in FIELDS:
        value = row.get(key)
        if key in TIMES:
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                out[key] = float(value)
        elif key in CHOICES:
            if value in CHOICES[key]:
                out[key] = value
        elif key == 'report':
            if isinstance(value, str) and REPORT.fullmatch(value):
                out[key] = value
        elif isinstance(value, str) and (CODE.fullmatch(value) or (key == 'result' and LIBRARY.fullmatch(value))):
            out[key] = value
    return out if 'id' in out else None


def _rows(root, *, shown=False):
    """The rows. shown: only to be shown, so one that cannot be read now is an empty list; what is written back raises instead."""
    path = io_path(root / NAME)
    try:
        value = json.loads(shared_file.read_text(path, tries=1 if shown else shared_file.TRIES)) if path.is_file() else {}
    except (FileNotFoundError, ValueError):
        return []
    except OSError:
        if not shown:
            raise
        return []
    rows = value.get('jobs') if isinstance(value, dict) else None
    return [row for row in map(clean, rows) if row] if isinstance(rows, list) else []


def _recent(rows, now):
    kept = [row for row in rows if now - row.get('finished_at', 0.) <= KEEP_SECONDS]
    return kept[-LIMIT:]


_SWEPT = set()


def _sweep(root):
    """Once per process and output folder: a row naming a saved video that is no longer in the library goes. This
    clears rows left by deletions made before the record forgot them. Nothing is dropped while the library folder
    itself is missing (an unplugged drive) or any check fails other than "not found", and a row without a video is kept. Caller holds _LOCK. Never raises."""
    key = str(root)
    if key in _SWEPT:
        return
    _SWEPT.add(key)
    try:
        library = io_path(root / 'FreeVideo')
        if not library.is_dir() or not io_path(root / NAME).is_file():
            return
        os.listdir(library)  # a library that cannot be listed is not known to be empty
        rows = _rows(root)
        kept = []
        for row in rows:
            if 'result' in row:
                try:
                    (library / row['result'] / 'video.mp4').stat()
                except FileNotFoundError:
                    continue
                except OSError:
                    return  # no permission, a drive going away: the answer is open, so nothing is dropped
            kept.append(row)
        if len(kept) != len(rows):
            monitoring.save(root / NAME, dict(jobs=kept))
    except Exception:
        _LOG.warning('The finished-job record could not be updated.', exc_info=True)


def read(*, root):
    """The recorded jobs, oldest first; an unreadable file gives an empty list."""
    with _LOCK:
        _sweep(root)
        return _recent(_rows(root, shown=True), time.time())


def append(row, *, root):
    """Record a job that has ended. A row with the same id replaces the earlier one. Only the listed fields are kept. Never raises."""
    try:
        row = clean(row)
        if row is None or row.get('status') not in FINAL:
            return
        now = time.time()
        row.setdefault('finished_at', now)
        with _LOCK:
            rows = [old for old in _rows(root) if old['id'] != row['id']]
            rows.append(row)
            monitoring.save(root / NAME, dict(jobs=_recent(rows, now)))
    except Exception:
        _LOG.warning('The finished-job record could not be written.', exc_info=True)


def forget(results, *, root):
    """A saved video the user deleted for good: the rows naming it go, so no line of the record points at it. Never raises."""
    try:
        results = {value for value in results if isinstance(value, str)}
        if not results or not io_path(root / NAME).is_file():
            return
        with _LOCK:
            rows = _rows(root)
            kept = [row for row in rows if row.get('result') not in results]
            if len(kept) != len(rows):
                monitoring.save(root / NAME, dict(jobs=kept))
    except Exception:
        _LOG.warning('The finished-job record could not be updated.', exc_info=True)


def withdraw(identities, *, root):
    """Jobs that go on after all: the rows that say they were cut off go. Never raises."""
    try:
        gone = set(identities)
        with _LOCK:
            rows = _rows(root)
            kept = [row for row in rows if row['id'] not in gone or row.get('status') == 'done']
            if len(kept) != len(rows):
                monitoring.save(root / NAME, dict(jobs=kept))
    except Exception:
        _LOG.warning('The finished-job record could not be updated.', exc_info=True)


ADOPT_BYTES = 256 * 1024


def _written_here(value, kinds):
    """The rows of a file this module wrote with only these kinds of job, or None for anything else."""
    if not isinstance(value, dict) or set(value) != {'jobs'} or not isinstance(value['jobs'], list):
        return None
    rows = value['jobs']
    if not rows or len(rows) > LIMIT:
        return None
    for row in rows:
        # Every field must survive clean() unchanged: a file with any other field or value is not ours.
        if not isinstance(row, dict) or clean(row) != row or row.get('kind') not in kinds or row.get('status') not in FINAL \
                or 'finished_at' not in row:
            return None
    return rows


_ADOPT_SKIPPED = set()


def _plain_file(path):
    """The lstat of a regular file with one name, or None: a symbolic link, a junction or other reparse point, or a
    file with another name elsewhere (a hard link) is never read or moved."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    reparse = getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
    return info if stat.S_ISREG(info.st_mode) and not reparse and info.st_nlink == 1 else None


def _same_file(first, second):
    try:
        return os.path.samefile(first, second)
    except OSError:
        return False


def _read_written_here(path, kinds):
    try:
        if os.path.getsize(path) > ADOPT_BYTES:
            return None
        with open(path, encoding='utf-8') as stream:
            return _written_here(json.load(stream), kinds)
    except (OSError, ValueError):
        return None


def adopt(stray, *, root, kinds=CHOICES['kind']):
    """Move the rows of a record file written in the wrong folder into the one at root, then remove that file.

    Only a regular file with one name whose whole content is this module's own format is touched; any other file of
    that name, a link, or the record at root itself reached by another path stays as it is. The file is first renamed
    beside itself, so a folder it cannot leave adds nothing to the record. A row whose id the record already has keeps
    the record's row. Returns whether the file was moved. Never raises."""
    claimed = None
    try:
        source, target = io_path(stray), io_path(root / NAME)
        if _plain_file(source) is None or _same_file(source, target) or _read_written_here(source, kinds) is None:
            return False
        claimed = source.with_name(source.name + '.adopting-' + uuid.uuid4().hex[:12])
        try:
            os.rename(source, claimed)
        except OSError:
            claimed = None
            if str(source) not in _ADOPT_SKIPPED:
                _ADOPT_SKIPPED.add(str(source))
                _LOG.info('An earlier finished-job record could not be moved from its folder; it is left as it is.')
            return False
        # What was renamed is read again: it is the file that will be removed.
        rows = _read_written_here(claimed, kinds) if _plain_file(claimed) is not None else None
        if rows is None:
            os.rename(claimed, source)
            claimed = None
            return False
        with _LOCK:
            present = _rows(root)
            known = {row['id'] for row in present}
            merged = sorted(present + [row for row in rows if row['id'] not in known], key=lambda row: row['finished_at'])
            monitoring.save(root / NAME, dict(jobs=_recent(merged, time.time())))
        os.unlink(claimed)
        claimed = None
        return True
    except Exception:
        _LOG.warning('An earlier finished-job record could not be moved.', exc_info=True)
        return False
    finally:
        if claimed is not None:
            try:
                os.rename(claimed, source)
            except OSError:
                pass


def mark_interrupted(*, root):
    """At start-up: a row still queued or running belongs to a process that is gone."""
    try:
        with _LOCK:
            rows, now, changed = _rows(root), time.time(), False
            for row in rows:
                if row.get('status') in ('queued', 'running'):
                    row['status'], row['finished_at'], changed = 'interrupted', now, True
            if changed:
                monitoring.save(root / NAME, dict(jobs=_recent(rows, now)))
    except Exception:
        _LOG.warning('The finished-job record could not be updated.', exc_info=True)
