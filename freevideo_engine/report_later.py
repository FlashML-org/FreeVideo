"""A finished video is handed over before its diagnostic report is written.

The report takes about half a second to put together, and every video used to wait for it twice: in the engine's process and
in the page's. Everything it is made of is on the disk by then. Now the engine's process leaves a small mark in the run
folder, the page's process writes the report beside whatever comes next, and removes the mark. Whoever wants the report
meanwhile waits for it. A program that is closed first finishes the report; one that was killed leaves the mark, and the
report is written the next time the library is gone through.

A video that failed has its report written before anything else, as ever.
"""
import copy
import logging
import os
from pathlib import Path
import threading
import time

ENV = 'FREEVIDEO_REPORT_LATER'      # set by the page's process for the engine's
MARK = 'video.report.pending'
RECENT_SECONDS = 60                 # a younger mark belongs to a process that is still at it
_writing, _lock = {}, threading.Lock()


def mark(output):
    return Path(output).with_suffix('.report.pending')


def promised(output, environ=None):
    """In the engine's process: whether the report of the finished `output` is left to the process that asked for the video."""
    if (os.environ if environ is None else environ).get(ENV) != '1':
        return False
    try:
        mark(output).touch()
    except OSError:
        return False
    return True


def _write(output, state, **kept):
    from .support_report import write
    try:
        if output.parent.is_dir():      # deleted meanwhile: it is not made again
            write(output, bridge=state, **kept)
    finally:
        mark(output).unlink(missing_ok=True)


def soon(output, state):
    """In the page's process: write the report of the finished `output` while its video is already on the way."""
    from . import host
    if host.server(load=False) is None:
        return now(output, state)       # no page: nobody has the video before this returns
    from .comfy_progress import progress_timeline
    # The next video changes both: taken now.
    output, state, timeline = Path(output), copy.deepcopy(state), progress_timeline(output)
    def run():
        try:
            _write(output, state, timeline=timeline)
        except Exception:
            logging.warning('FreeVideo could not write the diagnostic report of a finished video.', exc_info=True)
        finally:
            with _lock:
                if _writing.get(output) is thread:
                    del _writing[output]
    # Not a daemon: Python ends only when the report is written.
    thread = threading.Thread(target=run, name='freevideo-report', daemon=False)
    try:
        mark(output).touch()
    except OSError:
        pass
    with _lock:
        _writing[output] = thread
    thread.start()


def now(output, state):
    """In the page's process: write it before going on, as for a video that was not finished."""
    _write(Path(output), state)


def wait(output, seconds=15.):
    """Return once the report of `output` is written, by this process or by the one that made the video."""
    output, until = Path(output), time.monotonic() + seconds
    with _lock:
        thread = _writing.get(output)
    if thread is not None:
        thread.join(seconds)
        return
    while _recent(mark(output)) and time.monotonic() < until:
        time.sleep(.05)


def _recent(path):
    try:
        return -5 < time.time() - path.stat().st_mtime < RECENT_SECONDS
    except OSError:
        return False


def write_missing(output_directory):
    """Write the reports that a program which was killed left unwritten. Returns how many."""
    from .comfy_library import _ID, _plain
    from .runtime_alias import AliasUnavailable, checked_real_path
    try:
        root = Path(checked_real_path(output_directory)).resolve() / 'FreeVideo'
    except AliasUnavailable:
        return 0
    written = 0
    for path in root.glob('*/*/' + MARK):
        folder = path.parent
        try:
            if (not _ID.fullmatch(folder.relative_to(root).as_posix()) or not _plain(folder.parent) or not _plain(folder)
                    or not _plain(path) or _recent(path)):
                continue
            if not (folder / 'video.debug.json').exists():
                _write(folder / 'video.mp4', None)
                written += 1
            else:
                path.unlink()
        except OSError:
            continue
    return written
