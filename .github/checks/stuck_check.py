"""The launcher in use shows a white window and answers nothing; the person downloads the new version and opens it (Windows and Linux).

    python stuck_check.py <ended|beside> <new work folder> <earlier> <newer>

earlier, newer: folders as for back_check.py. Both launchers are the packages themselves; the engine is a stand-in.
The earlier one is opened and then stopped as a whole where it stands (its window, its lock and its files stay as they are),
which is what a layout that never comes to rest looks like from outside. Then the new file is opened from the download folder.

  ended   the stuck one is ended first, as Windows does when its white window is closed, or when the computer is restarted
  beside  it is still there (only a version that opens beside a launcher that does not answer can do this)

It must show its window within a minute and a half, in `beside` without the stuck one being ended, install its code into the installation
that is there, open FreeVideo, and leave works, models and settings of the person as they are. Once the stuck one is closed by
hand, opening the new file again must bring its window up and not start a second one. The last line is VERDICT: PASS, FAIL or
CANNOT TELL; with CHECK_FACTS=1 there is no verdict: red only when the check itself did not work."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import time

from back_check import FACTS, FROZEN, INSTALL, LAUNCHER, WINDOWS, CannotTell, Computer, Version, free_port, name_of
from source_layout_check import STEP

# What a person sets, by the version's own code. `set` changes some of it first; an update may only change where its code is.
SETTINGS = FROZEN + '''
from freevideo_engine.launcher_settings import Store
what, models = sys.argv[4:6]
store = Store(home); saved = store.read()
if what == 'set':
    values = {k: v for k, v in saved.items() if k not in ('language', 'installation', 'setup', 'saved_at_ns')}
    store.write(dict(values, model_dirs=[models]), 'zh', saved['installation'])
    saved = store.read()
print(json.dumps(dict({k: v for k, v in saved.items() if k not in ('installation', 'setup', 'saved_at_ns')},
                      installation={k: v for k, v in saved['installation'].items() if k not in ('source', 'python')})))'''
SOON = 90       # seconds from the click to a window: it unpacks itself and asks the stuck one for a while


def files_of(folders):
    return {path.relative_to(folder.parent).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for folder in folders for path in sorted(folder.rglob('*')) if path.is_file()}


def stays_open(computer, version, start):
    """Whether after `start` this package's launcher runs for ten seconds. It notes itself only once the
    installation runs its own code, so its file is what tells."""
    start()
    end, since = time.monotonic() + SOON, None
    while time.monotonic() < end:
        since = (since or time.monotonic()) if version.sha in computer.shown() else None
        if since and time.monotonic() - since > 10:
            return True
        time.sleep(.5)
    return False


def windows_of(pids):
    """The titles of the visible windows of these processes that answer within five seconds (Windows only)."""
    import ctypes
    from ctypes import wintypes
    user32, found = ctypes.WinDLL('user32', use_last_error=True), []
    kind = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT, wintypes.UINT,
                                           ctypes.POINTER(ctypes.c_size_t)]
    user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t

    def each(window, _):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(window) and user32.GetWindowTextLengthW(window):
            text = ctypes.create_unicode_buffer(300)
            user32.GetWindowTextW(window, text, 300)
            if user32.SendMessageTimeoutW(window, 0, 0, 0, 2, 5000, ctypes.byref(ctypes.c_size_t())):
                found.append(text.value)
        return True
    user32.EnumWindows(kind(each), 0)
    return found


def main():
    import psutil
    if not (os.environ.get('GITHUB_ACTIONS') or os.environ.get('CHECK_OWN_PYTHON') == '1'):
        raise SystemExit('An update installs FreeVideo into the Python that runs this check. Use an environment of your own and set CHECK_OWN_PYTHON=1.')
    case, work = sys.argv[1], Path(sys.argv[2]).resolve()
    if case not in ('ended', 'beside'):
        raise SystemExit(__doc__)
    if work.exists() and any(work.iterdir()):
        raise SystemExit('the work folder must be new')
    work.mkdir(parents=True, exist_ok=True)
    first, newest = (Version(Path(folder).resolve(), work) for folder in sys.argv[3:5])
    computer, port, verdict, stuck = Computer(work), free_port(), 'CANNOT TELL', []
    print('%s: %s is stuck, %s is opened' % (case, first.name, newest.name), flush=True)
    try:
        here = work / 'Downloads'
        here.mkdir()
        first.runs = Path(shutil.copy2(first.launcher, here / LAUNCHER))
        # As a browser names the second download of the same name.
        newest.runs = Path(shutil.copy2(newest.launcher, here / LAUNCHER.replace('.', ' (1).', 1)))
        made = computer.code(first, INSTALL, first.update, computer.place, port)
        if made.returncode:
            raise CannotTell('the stand-in installation was not made: ' + made.stderr[-1500:])
        engine = computer.place / 'FreeVideo-engine'
        own = [computer.place / 'FreeVideo-files' / 'output', computer.place / 'my models']
        for number, folder in enumerate(own):
            (folder / 'one').mkdir(parents=True, exist_ok=True)
            (folder / 'one' / ('a file %d.mp4' % number)).write_bytes(os.urandom(300_000))
        kept = files_of(own)
        def settings(version, what='read'):
            done = computer.code(version, SETTINGS, what, own[1])
            if done.returncode or not done.stdout.strip():
                raise CannotTell('the settings were not read: ' + done.stderr[-1500:])
            return json.loads(done.stdout.splitlines()[-1])
        chosen = settings(first, 'set')
        if chosen.get('model_dirs') != [str(own[1])] or chosen.get('language') not in ('zh', 'zh-Hans'):
            raise CannotTell('the settings were not taken: %s' % chosen)
        def settings_kept(when):
            now = settings(newest)
            computer.check('%s the settings are as they were' % when, all(name in now and now[name] == value for name, value in chosen.items()),
                           {name: (value, now.get(name)) for name, value in chosen.items() if now.get(name) != value})

        revision = computer.opened(computer.file(first.runs))
        if revision != first.revision:
            raise CannotTell('the earlier version did not open: %s' % name_of((first, newest), revision))
        time.sleep(8)           # its window is there and it listens
        stuck = computer.launchers()
        if not stuck:
            raise CannotTell('the earlier launcher is gone')
        for process in stuck:
            process.suspend()

        def end(rows):
            for process in rows:
                try:
                    process.kill()
                except psutil.Error:
                    pass
            psutil.wait_procs(rows, timeout=20)
        if case == 'ended':
            end(stuck)
        clicked = time.monotonic()
        started = stays_open(computer, newest, computer.file(newest.runs))
        computer.check('opened by hand, %s starts' % newest.name, started, 'open now', [path for path, value in computer.hashes.items() if value in computer.shown()])
        old = {process.pid for process in stuck}
        shown = []
        while WINDOWS and not shown and time.monotonic() - clicked < SOON + 30:
            shown = windows_of({process.pid for process in computer.launchers()} - old)
            time.sleep(1)
        took = time.monotonic() - clicked
        if WINDOWS:
            computer.check('its window is there and answers within %d s' % SOON, bool(shown) and took <= SOON, 'after %.0f s: %s' % (took, shown))
            print('   %.0f s from the click to the window' % took, flush=True)
        if case == 'beside':
            computer.check('the stuck one was not ended', all(process.is_running() for process in stuck), 'it is gone')

        # What its window does, by its own code; two launchers at work on one installation is not what is asked here.
        end([process for process in computer.launchers() if process.pid not in old])
        for step in ('update', 'open'):
            done = computer.code(newest, STEP, newest.update, step, engine, port)
            if done.returncode or not done.stdout.strip():
                raise CannotTell('%s: %s' % (step, done.stderr[-1800:]))
            row = json.loads(done.stdout.splitlines()[-1])
            computer.check('%s: FreeVideo opens on %s' % (step, newest.name), row['then'] == 'open' and row['engine'] == newest.name, row)
        now = files_of(own)     # its own notes beside them may be new
        computer.check('works and models are unchanged', bool(kept) and all(now.get(name) == value for name, value in kept.items()),
                       [name for name, value in kept.items() if now.get(name) != value][:6])

        settings_kept('installed and opened,')

        end(stuck)              # the person closes the white window
        computer.check('%s opens again' % newest.name, computer.opened(computer.file(newest.runs)) == newest.revision, 'it did not')
        before = {process.pid for process in computer.launchers()}
        computer.file(newest.runs)()
        time.sleep(15)          # it has started by now, and ends once the open one has answered
        end_of_wait = time.monotonic() + 90
        while (after := {process.pid for process in computer.launchers()}) != before and time.monotonic() < end_of_wait:
            time.sleep(1)
        computer.check('opened again, the window that is there comes up and no second one', bool(before) and after == before, 'before', before, 'after', after)
        settings_kept('in the end')
        verdict = 'FAIL' if computer.failed else 'PASS'
    except CannotTell as error:
        print('STOPPED', error, flush=True)
    finally:
        try:
            computer.close()    # ends a stopped process as well
        except CannotTell as error:
            print(error)
            verdict = 'CANNOT TELL'
    if FACTS and verdict != 'CANNOT TELL':
        verdict = 'none, a trial'
    print('VERDICT:', verdict, flush=True)
    raise SystemExit(verdict not in ('PASS', 'none, a trial'))


if __name__ == '__main__':
    main()
