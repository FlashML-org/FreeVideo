"""The process that downloads what model_store's queue holds.

One runs per installation, found through a lease file. Whoever needs a download (the installer, the page service)
calls ensure_running(): it starts this process apart from its own process tree, so closing the window that asked
does not stop the download, and does nothing when one already runs. The process takes queued rows one at a time,
runs each row's provider, writes the progress into the queue file, and ends a little after the queue is empty.
A download that was running when its process died is queued again on the next start and carries on from the files
already written. Standard library only.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

from . import model_batches, shared_file
from .keep_awake import work
from .locking import runtime_lock
from .long_paths import io_path
from .model_store import Cancelled, ModelError, Paused, Store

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
END_TRIES = 10          # 28 seconds in all
LOG_BYTES = 1 << 20


def open_log(folder):
    """The downloader's log, added to by each start, and begun anew once it is larger than LOG_BYTES. Its end is not kept
    then: a cut could leave half of a path, which the reports no longer know as the home folder."""
    path = Path(folder) / 'model-downloader.log'
    try:
        if path.stat().st_size > LOG_BYTES:
            os.truncate(path, 0)
    except OSError:
        pass                                    # none yet, or held by another program: added to as it is
    return path.open('ab')                      # adding, so that two starts at once do not write over each other


def _speed(samples, done, now):
    samples.append((now, done))
    while len(samples) > 1 and now - samples[0][0] > 5:
        samples.pop(0)
    (start, first) = samples[0]
    return max(0, (done - first) / (now - start)) if now > start else 0


def _end(store, row_id, *how, fetched=None):
    """How a run ended, written down. Progress is written again in a moment, an end is not: it is worth more patience than
    one write has (shared_file), END_TRIES times that. Refused after all, or for another reason, it is raised."""
    for left in reversed(range(END_TRIES)):
        try:
            return store.finish(row_id, *how, fetched=fetched)
        except PermissionError:
            if not left or not shared_file.windows():
                raise


def run_one(store, row_id, clock=time.monotonic):
    """Run one claimed row to its end and record how it ended."""
    provider, row = next(((p, r) for p in store.providers.values() for r in p.rows() if r['id'] == row_id), (None, None))
    if provider is None:
        return _end(store, row_id, 'failed', 'unknown_model')
    begun = row.get('have_bytes') or 0, row.get('bytes') or 0
    samples, last, refused, fetched, asked, more_said, gone = [], [0.0, None], [], None, [], [None], []

    def check():
        stop = Stopping() if stop_asked(store.folder) else store.stopped(row_id)
        if stop is not None:
            asked[:] = [stop]
            raise stop

    def progress(done, total, reason=None, more=None):
        nonlocal fetched
        now, fetched, more_said[0] = clock(), (done, total), more
        # Each new try says how far it is as well: without a byte more the connection is still away, and the row goes on saying so.
        if reason is None and gone and gone[0] == done and (more or {}).get('phase') != 'verify':
            reason, more = 'offline', dict(more or {}, reconnecting=gone[1])
        else:
            gone.clear()
        if now - last[0] >= REPORT_SECONDS or done >= total or reason != last[1]:
            last[0], last[1] = now, reason
            try:
                store.report(row_id, done, total, 0 if reason else _speed(samples, done, now), reason, more)
            except OSError as error:
                # Only how far it is could not be written: the download goes on, and the next look writes it again. Where nothing
                # can be written at all, the end cannot either, and that is not passed over (finish).
                if not refused:
                    print('The progress of %s could not be saved: %s' % (row_id, error), file=sys.stderr)
                refused.append(now)

    def away(seconds):
        """No connection: the row says so, and goes on by itself when there is one again."""
        gone[:] = [(fetched or begun)[0], seconds]
        try:
            store.report(row_id, *(fetched or begun), 0, 'offline', dict(more_said[0] or {}, reconnecting=seconds))
        except OSError:
            pass                                # the next look writes it
    from . import network
    network.told[0] = away
    # A provider that waits for a generation asks whether the user wants it to go on.
    check.anyway = lambda: store.goes_on(row_id) or model_batches.goes_on(store, row_id)
    try:
        provider.run(row_id, progress, check)
    except Exception as error:
        # Most packs turn whatever ends them into an error of their own: what check() raised says whether it was asked for.
        ended = asked[0] if asked else error
        if isinstance(ended, Stopping):
            return store.requeue(row_id)
        if isinstance(ended, Paused):
            return _end(store, row_id, 'paused', fetched=fetched)
        if isinstance(ended, Cancelled):
            return _end(store, row_id, 'absent')
        if not isinstance(error, ModelError):
            traceback.print_exc()               # into the downloader's log
        reason, *more = provider.failed(row_id, error)
        ended = _end(store, row_id, 'failed', reason, *more, fetched=fetched)
        try:
            model_batches.failed(store, row_id, reason)
        except OSError as error:                # the file's own end is written: the others are tried, and end the same way
            print('The rest of the batch of %s could not be ended: %s' % (row_id, error), file=sys.stderr)
        return ended
    return _end(store, row_id, 'ready', fetched=fetched)


def serve(store, *, idle=IDLE_SECONDS, sleep=time.sleep, clock=time.monotonic):
    """Run the queue until it has been empty for `idle` seconds. False when another downloader holds the lease."""
    try:
        # Waited for a moment: running() takes it for an instant to look, and must not end a downloader that starts just then.
        lease = runtime_lock(store.folder / 'model-downloader.lock', inherit=False, wait_seconds=2)
        lease.__enter__()
    except BlockingIOError:
        return False
    try:
        from .uninstall_run import unfinished
        if unfinished(store.folder):
            return True             # the queue waits until the person has said whether FreeVideo stays
        store.recover()
        model_batches.mend(store)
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
    if not Path(folder).is_dir():
        return False    # asking must not make the folder: an engine folder that exists reads as an installation
    try:
        with runtime_lock(Path(folder) / 'model-downloader.lock', inherit=False):
            return False
    except BlockingIOError:
        return True
    except OSError:
        return False    # a folder that cannot hold the lease (read-only, missing) has no downloader in it


def detached_options():
    """Popen arguments that leave the caller's process tree, so the download outlives the window that asked.
    Linux and macOS: a new session. Windows: out of the caller's job (it must allow breakaway) and with no window;
    detached_ok() says whether that worked, and the caller says so when it did not."""
    if os.name == 'nt':
        from .processes import APART
        return dict(creationflags=APART, close_fds=True)
    return dict(start_new_session=True, close_fds=True)


class NotStarted(OSError):
    """The downloader cannot be started here: the installation has no Python or no code of its own to run it with."""


def installed_python(folder):
    """(python, source, environment) a packaged launcher starts the downloader with: the installation's own, never the
    launcher itself. Its program cannot run a module (Windows, macOS), and its files are gone once it closes (an AppImage
    is unmounted), while the download goes on. What the package set for its own program stays behind."""
    from . import portable
    try:
        if package := portable.unopened(folder):
            python, source = portable.runtime(package)      # its record comes with its first start, or with the first look at its acceleration
        else:
            saved = json.loads(io_path(Path(folder) / 'machine.json').read_text(encoding='utf-8'))
            python, source = Path(saved['python']), Path(saved['source'])
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise NotStarted('The installation does not say which Python runs it') from error
    if not io_path(python).is_file() or not io_path(source / 'freevideo_engine' / 'model_downloader.py').is_file():
        raise NotStarted('The Python or the code of the installation is missing')
    from .linux_bundle import child_environment
    environ = {name: value for name, value in os.environ.items() if not name.upper().startswith(('_PYI_', '_MEI', 'PYINSTALLER_'))}
    return python, source, child_environment(environ)


def ensure_running(folder, base, *, python=None, environ=None, idle=IDLE_SECONDS):
    """Start the downloader for `folder` unless one runs. Returns 'running', 'started' or 'attached' (it started but
    could not leave this process tree, so it stops when this one is closed and resumes on the next start)."""
    folder = Path(folder)
    if running(folder):
        return 'running'
    # Not `-m`: the Python of a portable Windows ComfyUI ignores PYTHONPATH and the working folder (module_command), so
    # the process ended at once with "No module named" and the row waited in the queue for ever. -u for the same reason.
    from . import processes
    from .linux_bundle import lasting_curl
    from .windows_ux import external_python
    source = None
    if python is None and getattr(sys, 'frozen', False):
        python, source, own = installed_python(folder)
        environ = dict(own if environ is None else environ, FREEVIDEO_HOME=str(folder))
    command = processes.module_command('freevideo_engine.model_downloader', '--folder', str(folder), '--base', str(base),
                                       '--idle', str(idle), python=python, source=source)
    command.insert(1, '-u')
    folder.mkdir(parents=True, exist_ok=True)
    # The page service, which the launcher started, passes the package's curl on just as the launcher does.
    environ = lasting_curl(environ, folder)
    # Its working folder is the installation's: the caller's may be inside a package that is unmounted when it closes.
    with open_log(folder) as out, external_python():
        try:
            subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=environ, cwd=str(folder),
                             **detached_options())
            return 'started'
        except OSError:
            if os.name != 'nt':
                raise
        # The job forbids breakaway: stay inside it. The download still runs, and ends when the job does.
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=environ, cwd=str(folder),
                         creationflags=processes.APART & ~processes.OUT_OF_JOB, close_fds=True)
        return 'attached'


def main(argv=None):
    parser = argparse.ArgumentParser(prog='freevideo_engine.model_downloader')
    parser.add_argument('--folder', required=True, help='the folder that holds model-queue.json')
    parser.add_argument('--base', required=True, help='the files folder (output, input, user, models)')
    parser.add_argument('--idle', type=float, default=IDLE_SECONDS)
    arguments = parser.parse_args(argv)
    from .model_providers import default_providers
    store = Store(arguments.folder, default_providers(arguments.base, arguments.folder))   # the queue is the installation's
    return 0 if serve(store, idle=arguments.idle) else 0


if __name__ == '__main__':
    sys.exit(main())
