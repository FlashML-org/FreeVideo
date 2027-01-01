"""What finished and cancelled downloads leave behind goes by itself, a little after FreeVideo has started.

Two kinds, and only where it is sure that nothing goes on from them:

* beside a file that is in place and checked: what an earlier download of the same file had fetched;
* of a download a person cancelled or deleted: what it had fetched, if nothing wrote to it since, and nobody put it back.

Both after a day. A download that is paused, has failed, waits or runs keeps everything, whatever its age: it goes on from
there. A cancelling that is not dated (an earlier version did not write it down) counts after a week without a change.

Only names that FreeVideo's own list of models gives a file are looked at (<file>.partial, the record beside it, and copies
of it that did not pass), never whatever else is in a folder. In a folder that people keep models in too, the record has to
name the file's own checksum. Never a finished file, a link, or a file with another name. Each is looked at again, with the
queue, while the file's download lease is held, so a download that begins at that moment waits, or keeps what is there.
"""
import json
import logging
import os
from pathlib import Path
import re
import stat
import threading
import time

from . import download_parts, failed_copies
from .long_paths import io_path
from .model_store import LIVE

DAY = 86400
AFTER = DAY
UNDATED = 7 * DAY
LATE = 60.              # a download may still write for so long after it was cancelled
DELAY = 90.             # after the start of the page service: the page opens first
RECORD = '.source.json'
_FAILED_PARTIAL = re.compile(r'\.partial' + failed_copies._SUFFIX.pattern[len(r'(?:\.partial)?'):])


def verdict(row, kept):
    """'done', 'dropped' or None: whether what is left of this row's download is of no use. `row`: the provider's, `kept`: the
    queue's. None too for one that was never asked for here: another program may have begun it."""
    state = (kept or {}).get('state')
    if state in LIVE:
        return None
    if row.get('ready'):
        return 'done'
    return 'dropped' if state == 'absent' else None


def _useless(said, kept, written, now):
    """Whether something last written at `written` can go."""
    if said == 'done':
        return now - written >= AFTER
    dropped = kept.get('dropped')
    if not isinstance(dropped, (int, float)):
        return now - written >= UNDATED
    return now - dropped >= AFTER and written <= dropped + LATE


def _lone(path):
    """lstat of a plain file with one name, else None."""
    try:
        info = io_path(path).lstat()
    except OSError:
        return None
    return info if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 else None


def _names(record, digest):
    """Whether the record beside a partial download is of this very file."""
    try:
        if _lone(record) is None or io_path(record).stat().st_size > 4096:
            return False
        said = json.loads(io_path(record).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return bool(digest) and isinstance(said, dict) and said.get('expected') == digest


def _parts(entry):
    """[(path, lstat)] of what an unfinished download of this file left; its record last, which tells whose the rest is."""
    path = Path(entry['path'])
    partial, record = path.with_name(path.name + '.partial'), path.with_name(path.name + '.partial' + RECORD)
    found = [(copy, _lone(copy)) for copy in failed_copies.copies(partial, _FAILED_PARTIAL)]
    if entry.get('own') or _names(record, entry.get('digest')):
        # The parts that were ahead of it come first (download_parts), the record that says whose all of it is comes last.
        found += [(piece, _lone(piece)) for _, _, piece in download_parts.pieces(partial)]
        found += [(partial, _lone(partial)), (record, _lone(record))]
    return [(each, info) for each, info in found if info is not None]


def _place(path):
    return os.path.normcase(os.path.abspath(path))


def _whole(entry):
    try:
        return io_path(entry['path']).stat().st_size == entry['bytes']
    except OSError:
        return False


def look(store, *, now=None):
    """[(row id, verdict, entry, parts)] of what can go now; removes nothing."""
    now = time.time() if now is None else now
    kept, found, needed = store.read(strict=True)['rows'], [], set()
    for provider in store.providers.values():
        try:
            offered = provider.rows()
            for row in offered:
                queue = kept.get(row['id']) or {}
                said = verdict(row, queue)
                if said is None and not queue:          # never asked for here: what is there of it is not ours to know
                    continue
                begun = provider.begun(row['id'])
                if said is None:
                    if queue:           # another row may be of the same file
                        needed.update(_place(entry['path']) for entry in begun)
                    continue
                found += [(row['id'], said, queue, entry) for entry in begun]
        except Exception as error:  # noqa: BLE001 - a kind that cannot say what it needs: another of the same files may be its own
            logging.warning('[FreeVideo] What is left of downloads was not looked at (%s: %s).', provider.kind, type(error).__name__)
            return []
    out, seen = [], set()
    for row_id, said, queue, entry in found:
        place = _place(entry['path'])
        if place in needed or place in seen or said == 'done' and not _whole(entry):
            continue
        parts = _parts(entry)
        if parts and all(_useless(said, queue, failed_copies.here_since(info), now) for _, info in parts):
            seen.add(place)
            out.append((row_id, said, entry, parts))
    return out


class _Taken(Exception):
    """Another program fetches this file now."""


def _taken():
    raise _Taken


def sweep(store, *, now=None):
    """Remove it. Returns the bytes that went; what is in use, or changed since, stays for the next start."""
    from .network import download_lease
    freed = 0
    for row_id, said, entry, parts in look(store, now=now):
        try:
            with download_lease(entry['path'], dict(resource_check=_taken, quiet=True)):
                again = next((each for each in look(store, now=now) if _place(each[2]['path']) == _place(entry['path'])), None)
                if again is None:
                    continue
                for path, info in again[3]:
                    io_path(path).unlink()
                    freed += info.st_size
        except (_Taken, OSError):
            continue
    dropped = any(row.get('state') == 'absent' for row in store.read(strict=True)['rows'].values())
    for provider in store.providers.values() if dropped else ():       # a cancelling that something held up then
        try:
            for row in provider.rows():
                queue = store.read(strict=True)['rows'].get(row['id']) or {}
                if verdict(row, queue) == 'dropped':
                    written = provider.left(row['id'])
                    if written is not None and _useless('dropped', queue, written, time.time() if now is None else now):
                        provider.cancelled(row['id'])
        except Exception as error:  # noqa: BLE001 - it stays, and is looked at again at the next start
            logging.warning('[FreeVideo] What a cancelled download left stays (%s: %s).', provider.kind, type(error).__name__)
    if freed:
        logging.info('[FreeVideo] Removed %.1f MB that finished and cancelled downloads had left.', freed / 1e6)
    return freed


def start(store, *, delay=DELAY):
    """Once, in the background, a little after the start."""
    def work():
        try:
            sweep(store)
        except Exception:  # noqa: BLE001 - never in the way of anything
            logging.warning('[FreeVideo] What downloads left was not removed.', exc_info=True)
    timer = threading.Timer(delay, work)
    timer.name, timer.daemon = 'freevideo-download-leftovers', True
    try:
        timer.start()
    except RuntimeError:        # no thread to be had: at the next start
        logging.warning('[FreeVideo] What downloads left is looked at another time.')
    return timer
