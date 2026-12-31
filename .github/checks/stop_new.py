"""A process that is stopped right after it was started leaves nothing running, and Windows shows no error window for it.

    python stop_new.py <source>

Processes are really started as the program starts them, and stopped between 0 and 150 ms later, dozens of times; then the worker that the
Create page makes ready is started and the page is left just as soon. No graphics card is used and no page is opened: what the page calls is.
Whether Windows had an error window to show is read from its System log (event 26, "Application Popup"). A box of our own is shown first to
see that this log is written here: where it is not, "none was found" says nothing, and the check is red. At the end the same is done the old
way, with the stop signal: how many windows that made is only printed, for it tells whether this computer could have shown the fault at all.
Red is: an error window, something that still runs, or a stop that takes more than 5 seconds."""
import contextlib
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from unittest import mock

WINDOWS = os.name == 'nt'
PAUSES = (0, .003, .007, .01, .02, .04, .08, .15)
wrong = []


def judge(good, what):
    print('PASS' if good else 'FAIL', what, flush=True)
    if not good:
        wrong.append(what)


def popups(since):
    """What Windows wrote down of its error windows since then."""
    if not WINDOWS:
        return []
    asked = subprocess.run(['wevtutil', 'qe', 'System', '/f:xml', '/c:500', "/q:*[System[(EventID=26) and TimeCreated[@SystemTime>='%s']]]" % since],
                           capture_output=True, timeout=30)
    if asked.returncode:
        raise RuntimeError('The System log could not be read: ' + asked.stderr.decode(errors='replace'))
    return [' | '.join(re.findall(r'<Data[^>]*>([^<]*)</Data>', row)) for row in re.findall(r'<Event .*?</Event>', asked.stdout.decode(errors='replace'), re.S)
            if 'Application Popup' in row]


def now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z')


def log_is_written():
    """A box shown the way Windows shows its own errors is found in the log."""
    import ctypes
    since, title = now(), 'FreeVideo check'
    child = subprocess.Popen([sys.executable, '-c', 'import ctypes; ctypes.windll.user32.MessageBoxW(None, "seen", "%s", 0x200000)' % title])
    try:
        until, found = time.monotonic() + 20, False
        while not found and time.monotonic() < until:
            time.sleep(.5)
            found = any(title in row for row in popups(since))
        user = ctypes.windll.user32
        user.FindWindowW.restype = ctypes.c_void_p
        window = user.FindWindowW(None, title)
        if window:
            user.PostMessageW(ctypes.c_void_p(window), 0x10, None, None)       # WM_CLOSE: another window may wait behind it
            with contextlib.suppress(subprocess.TimeoutExpired):
                child.wait(5)
        return found
    finally:
        child.kill()


def alive(tree):
    import psutil
    _, left = psutil.wait_procs(tree, timeout=3)
    return [each.pid for each in left]


def tree_of(process):
    import psutil
    found = []
    for pid in process.job.pids() if WINDOWS else [process.pid]:
        with contextlib.suppress(psutil.Error):
            found.append(psutil.Process(pid))
    return found


def cancelled(processes, times):
    """(the longest a stop took, what still ran after it)."""
    longest, left = 0., []
    for number in range(times):
        process = processes.popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, start_new_session=True, supervise=True)
        time.sleep(PAUSES[number % len(PAUSES)])
        tree, began = tree_of(process), time.monotonic()
        processes.stop(process, grace=2)
        longest = max(longest, time.monotonic() - began)
        left += alive(tree)
    return longest, left


def page_left(processes, resident_process, source, folder, times):
    """(the longest it took, what still ran, how often a process was made, how often the worker had come up before the page was left)."""
    longest, left, made, up = 0., [], [], 0
    real, trees = processes.popen, []

    def popen(*rest, **more):
        made.append(real(*rest, **more))
        return made[-1]

    def stop(process, *rest, **more):
        trees.extend(tree_of(process))
        return ending(process, *rest, **more)
    ending = processes.stop
    with mock.patch.object(processes, 'popen', popen), mock.patch.object(processes, 'stop', stop):
        for number in range(times):
            owner, halt, before, asked = resident_process.SessionOwner(), threading.Event(), len(made), []

            def leave():
                while len(made) == before:
                    time.sleep(.0005)
                time.sleep(PAUSES[number % len(PAUSES)])
                asked.append(time.monotonic())
                halt.set()
            waiting = threading.Thread(target=leave, daemon=True)
            waiting.start()
            try:
                owner.start(folder, source, sys.executable, dict(os.environ, CUDA_VISIBLE_DEVICES=''), stop=halt)
                up += 1
            except resident_process.StartStopped:
                pass
            waiting.join(5)
            owner.close()
            longest = max(longest, time.monotonic() - asked[0])        # the start ends its worker itself, before it returns
            left += alive(trees + tree_of(made[-1]))       # also one that nothing was asked to end
            trees.clear()
        halt, before = threading.Event(), len(made)
        halt.set()
        try:
            resident_process.SessionOwner().start(folder, source, sys.executable, dict(os.environ, CUDA_VISIBLE_DEVICES=''), stop=halt)
        except resident_process.StartStopped:
            pass
        judge(len(made) == before, 'left before the worker is started: no process is made')
    return longest, left, len(made), up


def main():
    source = Path(sys.argv[1]).resolve()
    if WINDOWS and not (os.environ.get('GITHUB_ACTIONS') == 'true' and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted'):
        sys.exit('It shows error windows: only on a computer that is thrown away afterwards.')
    sys.path.insert(0, str(source))
    os.environ['PYTHONPATH'] = str(source)
    if WINDOWS:
        import ctypes
        import winreg
        # What starts this may have told Windows to show no error windows, and every process started here would keep that.
        print('error mode handed down', ctypes.windll.kernel32.SetErrorMode(0))
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\Windows') as key:
            print('ErrorMode of this Windows', winreg.QueryValueEx(key, 'ErrorMode')[0], flush=True)
    from freevideo_engine import processes, resident_process
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        since = now()
        longest, left = cancelled(processes, 48)
        judge(longest < 5 and not left, 'started and stopped 48 times: %.2f s at most, still running %s' % (longest, left or 'none'))
        longest, left, made, up = page_left(processes, resident_process, source, Path(folder), 32)
        judge(longest < 5 and not left and made == 32, 'the page left 32 times: %d workers made, %d had come up, %.2f s at most, still running %s'
              % (made, up, longest, left or 'none'))
        if WINDOWS:
            time.sleep(3)
            seen = popups(since)
            judge(not seen, 'error windows in the System log: %d %s' % (len(seen), seen[:3]))
            judge(log_is_written(), 'a box of our own is found in that log')
            since = now()
            with mock.patch.object(processes, 'NEW_SECONDS', 0.):
                longest, left = cancelled(processes, 48)
            time.sleep(3)
            seen = popups(since)
            print('ONLY PRINTED the old way, 48 times: %d error windows %s, %.2f s at most, still running %s' % (len(seen), seen[:3], longest, left or 'none'))
    print('VERDICT:', 'FAIL' if wrong else 'PASS')
    return bool(wrong)


if __name__ == '__main__':
    sys.exit(main())
