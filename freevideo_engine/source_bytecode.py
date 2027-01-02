"""Compile the deployed source once, so that later starts read it instead of compiling every module again.

FreeVideo ships no bytecode and starts Python with -B, which reads compiled modules but never writes them: every process
compiled all it imports at each start, about half of the page service's. The last step of an installation or an update writes
them where Python looks for them, in __pycache__ beside the source (compile_now). What is missing after that is written once
the page is open and nothing is being made, by a child process at the lowest priority.

Each file holds the hash of the source it was compiled from, and Python compares it at every import (PEP 552, checked):
source an update or a repair replaced never runs as what it was before, even with the same size and time, and is
compiled at the start as without this. Only the modules in the record of a folder materialize_source wrote are compiled.
A checkout, an app bundle and the launcher's own copy of an update, which may hold no other file, are left alone.
"""
import importlib.util
import marshal
import os
import subprocess
import sys
import threading
import time
import uuid

from . import processes
from .desktop_runtime import _deployed_identity, _inside, _source_record
from .long_paths import io_path
from .runtime_alias import is_junction

DELAY = 20.
POLL = .25
STOP_GRACE = 6.   # the Linux supervisor takes up to 4.5 s to end what it started
NOW_SECONDS, NOW_PROCESSES = 30., 4       # somebody waits for it: a few seconds on most drives
FAILURES = 3      # a full disk or a folder that cannot be written: not tried for every module
HASH_CHECKED = (0b11).to_bytes(4, 'little')


def modules(source):
    """The modules of a source folder materialize_source wrote; none for any other folder."""
    rows = _source_record(source) if _deployed_identity(source) else None
    return [io_path(source) / name for name in sorted(rows or ()) if name.endswith('.py') and _inside(name)
            and (name.startswith('freevideo_engine/') or '/' not in name)]


def compiled(path):
    """Where this Python looks for a module's bytecode. The name and the header carry its version, so another one ignores it."""
    return path.parent / '__pycache__' / ('%s.%s.pyc' % (path.stem, sys.implementation.cache_tag))


def current(path):
    """Whether a module was compiled as it is now, by its time alone. This only saves work: Python compares the hash."""
    try:
        return compiled(path).stat().st_mtime_ns == path.stat().st_mtime_ns
    except OSError:
        return False


def compile_module(path):
    modified = path.stat().st_mtime_ns
    data = path.read_bytes()
    code = compile(data, str(path), 'exec', dont_inherit=True)
    put(path, importlib.util.MAGIC_NUMBER + HASH_CHECKED + importlib.util.source_hash(data) + marshal.dumps(code), modified)


def put(path, data, modified=None, *, kept=True):
    """Write a module's compiled file whole or not at all. Not `kept`: it may be lost in a power cut, which the caller looks for."""
    target = compiled(path)
    target.parent.mkdir(exist_ok=True)
    for left in target.parent.glob(target.stem + '.part-*.pyc'):
        left.unlink()     # of a run that was stopped here
    # A .pyc as well: the clean-up of old versions keeps a folder that holds anything else (version_cleanup).
    stage = target.with_name('%s.part-%s.pyc' % (target.stem, uuid.uuid4().hex[:8]))
    try:
        with stage.open('xb') as stream:
            stream.write(data)
            stream.flush()
            # Python does not compile again when only the end of a file was lost, as after a power cut.
            if kept:
                os.fsync(stream.fileno())
        if modified is not None:
            os.utime(stage, ns=(modified, modified))
        os.replace(stage, target)
    finally:
        stage.unlink(missing_ok=True)


def remove(source):
    """Delete what was compiled from modules(), for every version of Python, and return how many files went.

    A damaged file ends a start in any way, from a ValueError to a crash of the process, and the source beside it shows
    nothing. Without the file Python compiles the module. One that cannot be deleted stays; nothing is raised."""
    names = {}
    for path in modules(source):
        names.setdefault(path.parent / '__pycache__', set()).add(path.stem)
    removed = 0
    for folder, stems in names.items():
        try:
            if folder.is_symlink() or is_junction(folder):
                continue
            found = [path for path in folder.iterdir() if path.suffix == '.pyc' and path.name.split('.')[0] in stems]
        except OSError:
            continue
        for path in found:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def main(source, share=None):
    """`share`: 'i/n', one of n processes that divide the modules between them for somebody who waits (compile_now)."""
    first, step = map(int, share.split('/')) if share else (0, 1)
    if not share:
        from .precompile import lower_priority
        lower_priority()
    failed = 0
    for path in modules(source)[first::step]:
        try:
            if not current(path):
                compile_module(path)
        except (OSError, ValueError, SyntaxError):
            failed += 1
            if failed == FAILURES:
                break
    return int(failed > 0)


def compile_now(source, python, *, cancelled=lambda: False, limit=NOW_SECONDS, code=None):
    """Compile what is not compiled yet with the Python the page runs in, as the last step of an installation or an update, so
    that already the first start reads it. What is not done within `limit` seconds or when it is cancelled follows once the page is
    quiet; nothing is raised. Whether all of it is compiled now. `code`: the folder this module is run from, the same one."""
    running = []
    try:
        if all(map(current, modules(source))):
            return True
        count = max(1, min(NOW_PROCESSES, os.cpu_count() or 1))
        for share in range(count):
            running.append(processes.popen(processes.module_command(__name__, source, '%d/%d' % (share, count), python=python, source=code or source), **SILENT))
        until = time.monotonic() + limit
        while any(process.poll() is None for process in running) and time.monotonic() < until and not cancelled():
            time.sleep(.05)
        return all(process.poll() == 0 for process in running)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return False
    finally:
        for process in running:
            if process.poll() is None:
                try:
                    processes.stop(process, grace=STOP_GRACE)
                except (OSError, subprocess.SubprocessError):
                    pass


def compile_when_quiet(source, busy, *, delay=DELAY):
    """Compile what is not compiled yet after `delay` seconds without work, and give way to work that starts meanwhile;
    the rest follows once it is over. False when there was nothing to do."""
    if all(map(current, modules(source))):
        return False
    return run_when_quiet(lambda: processes.popen(processes.module_command(__name__, source), **SILENT), busy, delay=delay)


SILENT = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, supervise=True)


class _Now:
    """The child process that compiles, and what it is held back for (give_way)."""
    guard, stopping, process, held, since = threading.Lock(), threading.Lock(), None, staticmethod(lambda: False), float('-inf')


def run_when_quiet(start, busy, *, delay=DELAY):
    """Run what `start` begins to its end, from the beginning again after work that came between."""
    while True:
        since = time.monotonic()
        while time.monotonic() - since < delay:
            time.sleep(min(1., delay))
            if busy() or _Now.held():
                since = time.monotonic()
        with _Now.guard:
            if _Now.held() or time.monotonic() - _Now.since < delay:
                continue
            process = _Now.process = start()
        while process.poll() is None:
            if busy():
                _stop(process)
                break
            time.sleep(POLL)
        else:
            if _take(process):      # it ended by itself, and was not stopped by give_way
                return True


def _take(process):
    """Whether this is still the child that compiles; from now on it is not."""
    with _Now.guard:
        if process is None or _Now.process is not process:
            return False
        _Now.process = None
        return True


def _stop(process):
    with _Now.stopping:     # whoever comes second returns once it is gone as well
        if _take(process):
            processes.stop(process, grace=STOP_GRACE)


def give_way(working):
    """Packages are about to be replaced: stop the child and return once it is gone, as Windows replaces no library a process has
    loaded. The next one starts when `working()` no longer says so."""
    with _Now.guard:
        _Now.held, _Now.since, process = working, time.monotonic(), _Now.process
    _stop(process)


if __name__ == '__main__':
    raise SystemExit(main(*sys.argv[1:3]))
