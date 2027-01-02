"""How each opening of the launcher went: when it was asked for, and how long until its window was there.

A start that shows nothing leaves no error behind, so every opening is noted as it goes along: one line when the program
begins, one when it knows what it will do, one when its window is there. A start with only the first line showed no window.
The line of the window says with it when each part of the way was over, in seconds from the click (`steps`).
The diagnostic report carries the last ones. No path, name or address is noted, and a note that cannot be written costs nothing."""
import json
import os
import sys
import time
import uuid
from pathlib import Path

from .long_paths import io_path

FILE = 'opens.jsonl'
KEPT = 60                # lines left when the file is shortened
LONGEST = 32 * 1024      # bytes, above which it is shortened
EPOCH = 116444736000000000      # 1970 in the 100 ns since 1601 that Windows counts
UNPACKS = 600            # seconds; a parent older than this did not just unpack this program

_opening = {}


def _asked_at():
    """When the person opened the file, or None where it cannot be told. A program in one file is started twice: the first
    process unpacks it and starts this one, so the first one's time is the click."""
    if sys.platform != 'win32':
        return None
    try:
        from .win32 import process_start_tick
        own = process_start_tick(os.getpid())
        if own is None:
            return None
        unpacked = getattr(sys, '_MEIPASS', None)
        if unpacked and Path(unpacked).parent != Path(sys.executable).parent:
            first = process_start_tick(os.getppid())
            if first is None or not 0 <= own - first <= UNPACKS * 10**7:
                return None         # how long the unpacking took is not known
            own = first
        return (own - EPOCH) / 10**7
    except (OSError, AttributeError, ValueError):
        return None


def _started_at():
    """When this process, which shows the window, was started; 0 where it is not known."""
    try:
        from .win32 import process_start_tick
        return (process_start_tick(os.getpid()) - EPOCH) / 10**7
    except (OSError, AttributeError, TypeError, ValueError):
        return 0


def _write(root, row):
    path = io_path(root) / FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(row) + '\n')
    except OSError:
        pass


def _shorten(root):
    path = io_path(root) / FILE
    try:
        if path.stat().st_size <= LONGEST:
            return
        lines = path.read_text(encoding='utf-8', errors='replace').splitlines()[-KEPT:]
        fresh = path.with_name(FILE + '.' + uuid.uuid4().hex[:8])
        try:
            fresh.write_text('\n'.join(lines) + '\n', encoding='utf-8')
            os.replace(fresh, path)
        finally:
            fresh.unlink(missing_ok=True)
    except OSError:
        pass


def begin(root, version=None):
    """The program runs; nothing is shown yet."""
    now = time.time()
    asked = _asked_at()
    if asked is None or asked > now:
        asked = None
    _opening.clear()
    _opening.update(root=root, id=uuid.uuid4().hex[:8], since=now if asked is None else asked, steps={})
    if asked is not None:
        from . import launcher_code
        step('process', _started_at())
        step('code', launcher_code.BEGAN)
    step('begun', now)
    _shorten(root)
    _write(root, dict(id=_opening['id'], at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(_opening['since'])), version=version,
                      counted_from='program' if asked is None else 'click', program=round(now - _opening['since'], 1)))


def step(name, at=None):
    """A part of the way to the window is over, now or `at` that time (0: not known)."""
    at = time.time() if at is None else at
    if _opening and at:
        _opening['steps'][name] = round(max(0, at - _opening['since']), 2)


def note(**said):
    """What became of this opening. `result` is 'window' (its own), 'already_open' (that window was shown) or 'other_version'
    (another version was started, or nothing after a question); the seconds since the click go with it."""
    if not _opening:
        return
    if 'result' in said:
        said['seconds'] = round(max(0, time.time() - _opening['since']), 1)
        said['steps'] = dict(_opening['steps'])
    _write(_opening['root'], dict(id=_opening['id'], **said))


def last(root, most=10):
    """The last openings, newest first, one row each."""
    try:
        lines = (io_path(root) / FILE).read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return []
    found = {}
    for line in lines:
        try:
            row = json.loads(line)
            name = str(row.pop('id'))
        except (ValueError, KeyError, AttributeError, TypeError):
            continue
        if 'at' in row:
            found[name] = dict(result='no_window')
        if name in found:       # else its first line was shortened away
            found[name].update(row)
    return list(found.values())[::-1][:most]
