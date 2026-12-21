"""The process that downloads what model_store's queue holds.

One runs per installation, found through a lease file. Whoever needs a download (the installer, the page service)
calls ensure_running(): it starts this process apart from its own process tree, so closing the window that asked
does not stop the download, and does nothing when one already runs. The process takes queued rows one at a time,
runs each row's provider, writes the progress into the queue file, and ends a little after the queue is empty.
A download that was running when its process died is queued again on the next start and carries on from the files
already written. Standard library only.
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import time

from .keep_awake import work
from .locking import runtime_lock
from .model_store import Cancelled, Paused, Store

IDLE_SECONDS = 30
STOP_FILE = 'model-downloader.stop'
STOP_STALE_SECONDS = 120


class Stopping(Exception):
    """The process is asked to end (an update is about to replace the files it runs from)."""


def stop_asked(folder):
    """Whether a stop was asked for lately; a request nobody took back (its asker died) stops counting."""
    try:
        return time.time() - (Path(folder) / STOP_FILE).stat().st_mtime < STOP_STALE_SECONDS
    except OSError:
        return False
REPORT_SECONDS = 0.5


def _speed(samples, done, now):
    samples.append((now, done))
    while len(samples) > 1 and now - samples[0][0] > 5:
        samples.pop(0)
    (start, first) = samples[0]
    return max(0, (done - first) / (now - start)) if now > start else 0


def run_one(store, row_id, clock=time.monotonic):
    """Run one claimed row to its end and record how it ended."""
    provider = next((p for p in store.providers.values() if any(r['id'] == row_id for r in p.rows())), None)
    if provider is None:
        return store.finish(row_id, 'failed', 'unknown_model')
    samples, last = [], [0.0, None]

    def check():
        if stop_asked(store.folder):
            raise Stopping()
        stop = store.stopped(row_id)
        if stop is not None:
            raise stop

    def progress(done, total, reason=None):
        now = clock()
        if now - last[0] >= REPORT_SECONDS or done >= total or reason != last[1]:
            last[0], last[1] = now, reason
            store.report(row_id, done, total, 0 if reason else _speed(samples, done, now), reason)

    try:
        provider.run(row_id, progress, check)
    except Stopping:
        return store.requeue(row_id)
    except Paused:
        return store.finish(row_id, 'paused')
    except Cancelled:
        return store.finish(row_id, 'absent')
    except Exception as error:
        return store.finish(row_id, 'failed', getattr(error, 'reason', None) or 'failed')
    return store.finish(row_id, 'ready')


def serve(store, *, idle=IDLE_SECONDS, sleep=time.sleep, clock=time.monotonic):
    """Run the queue until it has been empty for `idle` seconds. False when another downloader holds the lease."""
    try:
        lease = runtime_lock(store.folder / 'model-downloader.lock', inherit=False)
        lease.__enter__()
    except BlockingIOError:
        return False
    try:
        store.recover()
        quiet = clock()
        while not stop_asked(store.folder):
            row_id = store.claim()
            if row_id is None:
                if clock() - quiet >= idle:
                    return True
                sleep(0.5)
                continue
            with work('download'):
                run_one(store, row_id, clock)
            quiet = clock()
    finally:
        lease.__exit__(None, None, None)


def stop_and_wait(folder, seconds=30, *, sleep=time.sleep, clock=time.monotonic):
    """End the downloader before its files are replaced: what it was fetching goes back to the queue and carries on
    when one starts again. True once no downloader holds the lease (at once when none ran), False if it would not end."""
    folder = Path(folder)
    if not running(folder):
        return True
    flag = folder / STOP_FILE
    try:
        flag.write_bytes(b'')
        end = clock() + seconds
        while running(folder):
            if clock() >= end:
                return False
            sleep(0.2)
            flag.touch()
        return True
    finally:
        try:
            flag.unlink()
        except OSError:
            pass


def ask_stop(folder):
    """The same as stop_and_wait without the waiting, for a caller that must not stand still (a window's tick): True once
    no downloader runs (the request is taken back); False while one still runs, with the request renewed. Call it again."""
    folder = Path(folder)
    flag = folder / STOP_FILE
    if not running(folder):
        try:
            flag.unlink()
        except OSError:
            pass
        return True
    try:
        flag.write_bytes(b'')
    except OSError:
        pass
    return False


def running(folder):
    """Whether a downloader holds the lease now."""
    try:
        with runtime_lock(Path(folder) / 'model-downloader.lock', inherit=False):
            return False
    except BlockingIOError:
        return True
    except OSError:
        return False    # a folder that cannot hold the lease (read-only, missing) has no downloader in it


def detached_options():
    """Popen arguments that leave the caller's process tree, so the download outlives the window that asked.
    Linux and macOS: a new session. Windows: out of the caller's job (it must allow breakaway) and with no console;
    detached_ok() says whether that worked, and the caller says so when it did not."""
    if os.name == 'nt':
        return dict(creationflags=0x01000000 | 0x00000008 | 0x00000200,   # BREAKAWAY_FROM_JOB | DETACHED_PROCESS | NEW_PROCESS_GROUP
                    close_fds=True)
    return dict(start_new_session=True, close_fds=True)


def ensure_running(folder, base, *, python=None, environ=None, idle=IDLE_SECONDS):
    """Start the downloader for `folder` unless one runs. Returns 'running', 'started' or 'attached' (it started but
    could not leave this process tree, so it stops when this one is closed and resumes on the next start)."""
    folder = Path(folder)
    if running(folder):
        return 'running'
    # Not `-m`: the Python of a portable Windows ComfyUI ignores PYTHONPATH and the working folder (module_command), so
    # the process ended at once with "No module named" and the row waited in the queue for ever. -u for the same reason.
    from . import processes
    command = processes.module_command('freevideo_engine.model_downloader', '--folder', str(folder), '--base', str(base),
                                       '--idle', str(idle), python=python)
    if command[1] == '-B':                        # not the packaged Linux launcher, which runs its own helpers
        command.insert(1, '-u')
    log = folder / 'model-downloader.log'
    folder.mkdir(parents=True, exist_ok=True)
    with log.open('ab') as out:
        try:
            subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=environ,
                             **detached_options())
            return 'started'
        except OSError:
            if os.name != 'nt':
                raise
        # The job forbids breakaway: stay inside it. The download still runs, and ends when the job does.
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=environ,
                         creationflags=0x00000200 | 0x08000000, close_fds=True)
        return 'attached'


def main(argv=None):
    parser = argparse.ArgumentParser(prog='freevideo_engine.model_downloader')
    parser.add_argument('--folder', required=True, help='the folder that holds model-queue.json')
    parser.add_argument('--base', required=True, help='the files folder (output, input, user, models)')
    parser.add_argument('--idle', type=float, default=IDLE_SECONDS)
    arguments = parser.parse_args(argv)
    from .model_providers import default_providers
    store = Store(arguments.folder, default_providers(arguments.base))
    return 0 if serve(store, idle=arguments.idle) else 0


if __name__ == '__main__':
    sys.exit(main())
