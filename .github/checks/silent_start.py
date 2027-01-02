"""A page service that is alive, writes nothing and never listens: what the launcher makes of it. No card is needed.

    python silent_start.py <source> <a new folder> [early | stuck | without | rest]      (one part of it; without a word all of it)

The launcher's own Controller starts the real page service of a copy of <source>, in this Python, the way the packaged launcher does on
Windows: suspended, put in its Job, then let go. The copy differs in one thing: it can be told to stand still at a start, before
anything of FreeVideo runs or while the page service loads. The waits are made short, the steps are the product's.

  opens          nothing is in the way
  held           another program suspends the new process once more before it runs: that hold is its business and stays (Windows)
  suspended      another program suspends each start while it loads: one more start and no third, and the report says so
  before, once   the first start stands still before Python reaches FreeVideo; the second does not
  loading, once  the first start stands still while the page service loads; the second does not
  loading, always  each does: one more start and no third, and the report says where it stands
  slow           it loads for longer than that, and reads all the while: it is left alone, and opens
  no answer      Windows never answers what version it is (its WMI service is broken): the page opens all the same, one start
  blocked        no connection to this computer's own address gets through (a proxy, VPN or firewall drops it): said within ten seconds
  turned off     either part by itself is taken out by its number (None), and the report still says where a start stands
  time           Job.used() against the processes' own times (Windows)"""
import contextlib
import json
import os
from pathlib import Path
import shutil
import socket
import signal
import subprocess
import sys
import threading
import time
from unittest.mock import patch

WINDOWS = os.name == 'nt'
PARTS = ('early', 'stuck', 'without', 'rest')
PART = sys.argv[3] if len(sys.argv) > 3 else None
if PART not in (None, *PARTS):
    raise SystemExit('no such part: ' + PART)
IDLE, LIMIT = (12, 60) if WINDOWS else (4, 18)     # seconds until a start that does nothing is given up for the one more start (90 in the product), and until it has run out (600)
SOURCE, PLACE = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
COPY, TOLD = PLACE / 'source', PLACE / 'told'
STAND = '''import os
def _stand(where):
    """The first line of the file says where to stand still and at how many of the starts."""
    try:
        with open(%r, encoding='utf-8') as stream:
            asked, left = stream.read().split()
    except (OSError, ValueError):
        return
    if asked == 'slow' and where == 'loading':
        import time
        end = time.monotonic() + %d
        while time.monotonic() < end:
            with open(__file__, 'rb') as stream:
                stream.read()
            time.sleep(1)
    if asked == where and int(left) > 0:
        with open(%r, 'w', encoding='utf-8') as stream:
            stream.write('%%s %%d' %% (asked, int(left) - 1))
        import time
        time.sleep(900)
'''
WMI = '''
def _no_answer():
    """Python asks the WMI service for the version of Windows; in 3.12.3 without a limit. One that is broken never answers."""
    import sys, time, types
    try:
        with open(%r, encoding='utf-8') as stream:
            if not stream.read().startswith('no-answer'):
                return
    except OSError:
        return

    def never(query):
        print('asked: ' + query, file=sys.stderr, flush=True)
        time.sleep(900)
    if sys.platform == 'win32':
        import _wmi
        _wmi.exec_query = never
        return
    # Elsewhere Python does not ask: here it does as on Windows, and goes on with its own ways when that is refused.
    sys.modules['_wmi'] = types.SimpleNamespace(exec_query=never)
    import platform
    own = platform.uname

    def uname():
        try:
            if sys.modules.get('_wmi') is not None:
                platform._wmi_query('OS', 'Version')
        except OSError:
            pass
        return own()
    platform.uname = uname


_no_answer()
'''
bad, notes, steps = [], [], []


def say(good, text):
    print(('PASS ' if good else 'FAIL ') + text, flush=True)
    if not good:
        bad.append(text)


ANSWERS = COPY / 'freevideo_engine/windows_answers.py'     # not in every source
LOOPBACK = COPY / 'freevideo_engine/loopback.py'          # nor this one
BLOCKED = '''

_really = problem


def problem(seconds=TRY_SECONDS):
    """Told so, no connection gets through: each is dropped, as a program that says nothing drops it."""
    with open(%r, encoding='utf-8') as stream:
        if not stream.read().startswith('blocked'):
            return _really(seconds)
    time.sleep(seconds)
    return 'no answer in time'
'''


def copy():
    shutil.copytree(SOURCE, COPY, ignore=shutil.ignore_patterns('.git', 'node_modules', '__pycache__', 'tests', 'docs', 'release', 'new'))
    stand = STAND % (str(TOLD), 2 * IDLE + 2, str(TOLD))
    (COPY / 'sitecustomize.py').write_text(stand + WMI % str(TOLD) + "import sys\nif 'freevideo_engine.page_service' in sys.orig_argv:\n    _stand('before')\n", encoding='utf-8')
    page = COPY / 'freevideo_engine/page_service.py'
    text = page.read_text(encoding='utf-8')
    assert text.count('\nimport argparse\n') == 1
    page.write_text(text.replace('\nimport argparse\n', '\n' + stand + "_stand('loading')\nimport argparse\n"), encoding='utf-8')
    if ANSWERS.is_file() and not WINDOWS:       # there the part is put in only on Windows
        text = ANSWERS.read_text(encoding='utf-8')
        assert text.count("if os.name != 'nt':") == 1
        ANSWERS.write_text(text.replace("if os.name != 'nt':", 'if False:'), encoding='utf-8')
    if LOOPBACK.is_file():
        text = LOOPBACK.read_text(encoding='utf-8')
        assert text.count("if os.name != 'nt':") == 1
        LOOPBACK.write_text((text if WINDOWS else text.replace("if os.name != 'nt':", 'if False:')) + BLOCKED % str(TOLD), encoding='utf-8')
    steps = COPY / 'freevideo_engine/start_steps.py'
    text = steps.read_text(encoding='utf-8')
    assert text.count('\nEVERY_SECONDS = 60\n') == 1
    steps.write_text(text.replace('\nEVERY_SECONDS = 60\n', "\nEVERY_SECONDS = float(os.environ.get('SILENT_EVERY') or 2)\n"), encoding='utf-8')


copy()
os.environ.update(FREEVIDEO_HOME='', FREEVIDEO_LAUNCHER_HOME=str(PLACE / 'launcher'), FREEVIDEO_PAGE_ENVIRONMENT='off', PYTHONDONTWRITEBYTECODE='1')
sys.path.insert(0, str(COPY))
from freevideo_engine import comfy_launcher_runtime as launcher, processes, start_steps, win32   # noqa: E402

started, real = [], processes.popen
HELD, AGAIN = getattr(win32, 'HELD_SECONDS', None), getattr(start_steps, 'IDLE_SECONDS', None)      # None or not there: that part is taken out
TELLS = 'The whole process is suspended'
TELLS = TELLS if TELLS in Path(start_steps.__file__).read_text(encoding='utf-8') else ''       # the source may be older


def popen(command, *, held=0, frozen=0, **options):
    """processes.popen as the packaged launcher has it; on Windows that is the suspended start."""
    service = 'freevideo_engine.page_service' in list(map(str, command))
    if not WINDOWS or not service:
        process = real(command, **options)
    else:
        assign = win32.Job.assign

        def assigned(job, handle):
            assign(job, handle)
            for _ in range(held if not started else 0):
                print('     held once more; it had been suspended %d time(s)' % suspend(handle), flush=True)
        with patch.object(sys, 'frozen', True, create=True), patch.object(win32.Job, 'assign', assigned):
            process = real(command, **options)
    if service:
        started.append((process, time.monotonic()))
        if frozen:
            threading.Timer(frozen, freeze, (process,)).start()
    return process


def freeze(process):
    """What a program does that stops another one: every process of the start is suspended as it stands."""
    if not WINDOWS:
        waiting = [process.pid]
        while waiting:
            pid = waiting.pop()
            waiting += map(int, Path('/proc/%d/task/%d/children' % (pid, pid)).read_text().split())
            os.kill(pid, signal.SIGSTOP)
        return
    lib = win32.C.WinDLL('ntdll')
    lib.NtSuspendProcess.argtypes = [win32.HANDLE]
    for pid in process.job.pids():
        handle = win32.checked(win32.kernel32().OpenProcess(0x0800, False, pid))    # PROCESS_SUSPEND_RESUME
        print('     suspended while it loads: %#x' % (lib.NtSuspendProcess(handle) & 0xffffffff), flush=True)
        win32.kernel32().CloseHandle(handle)


def suspend(process):
    """What a program does that holds a new process back while it looks at it: SuspendThread; the count it had before."""
    lib = win32.C.WinDLL('kernel32', use_last_error=True)
    lib.OpenThread.restype, lib.OpenThread.argtypes = win32.HANDLE, [win32.DWORD, win32.BOOL, win32.DWORD]
    lib.SuspendThread.restype, lib.SuspendThread.argtypes = win32.DWORD, [win32.HANDLE]
    lib.GetProcessId.restype, lib.GetProcessId.argtypes = win32.DWORD, [win32.HANDLE]
    lib.CloseHandle.argtypes = [win32.HANDLE]
    thread = win32.checked(lib.OpenThread(2, False, win32.thread_ids(lib.GetProcessId(int(process)))[0]))
    try:
        return lib.SuspendThread(thread)
    finally:
        lib.CloseHandle(thread)


def free_port():
    with socket.socket() as one:
        one.bind(('127.0.0.1', 0))
        return one.getsockname()[1]


def case(name, stand=None, held=0, frozen=0):
    """(whether the page opened, whether each of its starts still lives, the error, seconds); the notes of the starts are in `notes`."""
    started.clear()
    TOLD.write_text('%s %d' % stand if stand else '', encoding='utf-8')
    root, engine = PLACE / name / 'FreeVideo', PLACE / name / 'engine'
    root.mkdir(parents=True), engine.mkdir()
    controller = launcher.Controller(COPY)
    controller.selection = dict(root=str(root), source=str(COPY), engine=str(engine), url='http://127.0.0.1:%d' % free_port(),
                                python=sys.executable, ready=True, separate=False)
    began, error = time.monotonic(), ''
    print('== ' + name, flush=True)
    with patch.object(processes, 'popen', lambda command, **options: popen(command, held=held, frozen=frozen, **options)), \
            patch.object(launcher.Controller, 'ensure_shortcut', lambda self, **asked: None):
        try:
            controller._connect()
        except Exception as failure:    # noqa: BLE001 - what the launcher shows
            error = '%s: %s' % (type(failure).__name__, failure)
    took, status = time.monotonic() - began, controller.state.get('status')
    log = controller.server_log.read_bytes() if controller.server_log else b''
    print('     %s after %.1f s, %d start(s), log %d bytes, start_note %r' % (
        status, took, len(started), len(log), [processes.start_note(one) for one, _ in started]), flush=True)
    for line in error.splitlines():
        print('     | ' + line, flush=True)
    alive = [one.poll() is None for one, _ in started]
    steps[:] = [start_steps.read(path) for path in sorted((engine / 'launcher/comfy-runs').iterdir())]
    print('     steps: %s' % steps, flush=True)
    notes[:] = [json.loads(path.read_text(encoding='utf-8')) for path in sorted((engine / 'launcher/comfy-runs').glob('*/launch.json'), key=lambda path: path.stat().st_mtime_ns)]
    for one in notes:
        print('     note: started_again %s, stopped_at %s' % (one.get('started_again'), (one.get('start_checks') or {}).get('stopped_at')), flush=True)
    controller.stop_owned_server(grace=3)
    for one, _ in started:
        if one.poll() is None:
            processes.end(one)
            one.wait(20)
    return status == 'open', alive, error, took


def times(pid):
    lib = win32.kernel32()
    handle = win32.checked(lib.OpenProcess(0x1000, False, pid))   # PROCESS_QUERY_LIMITED_INFORMATION
    try:
        values = [win32.QWORD() for _ in range(4)]
        win32.checked(lib.GetProcessTimes(handle, *(win32.C.byref(one) for one in values)))
        return (values[2].value + values[3].value) / 1e7
    finally:
        lib.CloseHandle(handle)


def used():
    """One process that works for three seconds and starts one more that does: the job must have both."""
    work = 'import time\nwhile time.process_time() < 3: pass\nprint("done", flush=True)\n'
    code = 'import subprocess,sys,time\none = subprocess.Popen([sys.executable, "-c", %r])\n' % work + work + 'print(one.pid, flush=True)\ntime.sleep(60)\n'
    with patch.object(sys, 'frozen', True, create=True):
        process = processes.popen([sys.executable, '-u', '-c', 'import time\ntime.sleep(60)'], stdin=subprocess.DEVNULL)
    time.sleep(3)
    idle = process.job.used()
    process.kill(), process.wait(20)
    print('     one that sleeps: %s' % (idle,), flush=True)
    say(idle is not None and idle[0] < 1 and idle[1] >= 1, 'Job.used(): next to nothing for one that sleeps')
    with patch.object(sys, 'frozen', True, create=True):
        process = processes.popen([sys.executable, '-u', '-c', code], stdin=subprocess.DEVNULL)
    time.sleep(12)
    found, own = process.job.used(), times(process.pid)
    process.kill(), process.wait(20)
    print('     two that work 3 s each: %s; the first by itself %.1f s' % (found, own), flush=True)
    say(5.9 <= found[0] <= 9, 'Job.used(): the time of both, in seconds')


def moved(start):
    """Not on Windows, where the job counts it: the same of a process and all below it, from Linux, so that the rest can be tried there."""
    ticks, faults, reads, waiting, seen = 0, 0, 0, [start.process.pid], 0
    try:
        while waiting:
            place = Path('/proc/%d' % waiting.pop())
            stat = (place / 'stat').read_text()
            fields = stat[stat.rindex(')') + 2:].split()
            ticks, faults = ticks + sum(map(int, fields[11:15])), faults + int(fields[7]) + int(fields[9])
            reads += int((place / 'io').read_text().split('syscr: ')[1].split()[0])
            waiting += map(int, (place / 'task' / place.name / 'children').read_text().split())
            seen += 1
    except OSError:
        return None
    return ticks / os.sysconf('SC_CLK_TCK'), faults, (reads, seen)


FOUR = ['python', 'loaded', 'built', 'listens']


def as_it_is():
    opened, alive, _, _ = case('opens')
    say(opened and len(alive) == 1, 'nothing in the way: it opens, one start')
    names = [name for _, name in (steps[0] or dict(steps=[]))['steps']]     # a newer source notes the own address and each group of routes too
    say([name for name in names if name in FOUR] == FOUR, 'its four steps can be read')
    if 'threads' in (steps[0] or {}):
        say(steps[0]['threads'] is True, 'a second thread of it ran')
    if WINDOWS and HELD is not None:
        for name, held in ('held', 1), ('held-twice', 2):
            opened, alive, _, _ = case(name, held=held)
            say(opened and len(alive) == 1, name + ', besides our own hold: it is let go and opens, one start')
            say('Another program held the new process' in str(notes[0].get('start_note')), 'the note of the start says so')
    if ANSWERS.is_file() or os.environ.get('SILENT_ASK'):       # SILENT_ASK: show that the stand-in stops a source without the part
        opened, alive, _, took = case('no-answer', ('no-answer', 9))
        say(opened and len(alive) == 1, 'Windows never answers what version it is: the page opens all the same, one start')
    else:
        print('     not looked at: this source still asks Windows through its WMI service', flush=True)
    if LOOPBACK.is_file():
        from freevideo_engine import loopback
        more = [patch.object(start_steps, 'IDLE_SECONDS', 90)] if AGAIN is not None else []     # the product's: the tries take eight seconds
        with patch.object(launcher, 'START_WAIT_LIMIT_SECONDS', 60), patch.object(launcher, 'START_WAIT_SECONDS', 60), (more[0] if more else contextlib.nullcontext()):
            opened, alive, error, took = case('blocked', ('blocked', 9))
        say(not opened and alive == [False] and loopback.BLOCKED in error, 'nothing gets through to 127.0.0.1: the service ends by itself and the report says so, one start')
        opened, _, _, plain_start = case('opens-again')
        say(opened and took - plain_start <= 10, 'it is said within ten seconds of an ordinary start (%.1f s, ordinary %.1f s)' % (took, plain_start))
    else:
        print('     not looked at: this source does not try its own address first', flush=True)
    if AGAIN is None:
        return
    for where in 'before', 'loading':
        opened, alive, _, _ = case(where + '-once', (where, 1))
        say(opened and alive == [False, True], 'the first start stands still (%s): it is closed, the second opens' % where)
        say(len(notes) == 2 and 'nothing listens' in str(notes[0].get('start_checks')) and notes[1].get('started_again') is True, 'both starts keep their note')
    opened, alive, _, took = case('slow', ('slow', 1))
    say(opened and len(alive) == 1 and took > 2 * IDLE, 'it loads slowly and reads all the while: no second start, it opens')


def stuck():
    """Each of its starts stands still."""
    if AGAIN is None:
        return
    opened, alive, error, _ = case('suspended', ('slow', 9), frozen=2)
    say(not opened and len(alive) == 2, 'another program suspends each start while it loads: one more start, no third')
    if WINDOWS and TELLS:
        say(TELLS in error, 'the report says that the whole process is suspended')
    opened, alive, error, _ = case('loading-always', ('loading', 9))
    say(not opened and len(alive) == 2, 'each start stands still: one more start, no third')
    say('Started a second time' in error, 'the report says that it was started twice')
    say('Waits in: page_service.py:' in error and '_stand' in error and 'nothing listens' in error, 'the report says where it stands, and that nothing listens')
    say(str(PLACE) not in error, 'the report names no folder')


def without(module, name):
    return patch.object(module, name, None) if hasattr(module, name) else contextlib.nullcontext()


def turned_off():
    """Each part taken out by its number: the other goes on, and the report says as much as before."""
    with without(start_steps, 'IDLE_SECONDS'):
        for where, words in ('loading', 'Waits in: page_service.py:'), ('before', 'did not get as far as running Python'):
            opened, alive, error, _ = case(where + '-off', (where, 9))
            say(not opened and len(alive) == 1 and words in error and 'nothing listens' in error, 'no second start (%s): one start, and the report says where it stands' % where)
            say(str(PLACE) not in error, 'the report names no folder')


def held_off():
    """The same for a process that another program holds."""
    if WINDOWS:
        with without(win32, 'HELD_SECONDS'):
            if AGAIN is not None:
                opened, alive, _, _ = case('held-off', held=1)
                say(opened and alive == [False, True], 'a held process is not let go: it stands still, and the second start opens')
            with without(start_steps, 'IDLE_SECONDS'):
                opened, alive, error, _ = case('both-off', held=1)
            say(not opened and len(alive) == 1 and 'did not get as far as running Python' in error and 'nothing listens' in error, 'neither part: one start, and the report says that it never ran')
            say('Another program held the new process' in str(notes[0].get('start_note')), 'the note of the start says that another program held it')
            if TELLS:
                say(TELLS in error, 'the report says that the whole process is suspended')


def at_rest():
    """What a start that stands still still counts by itself: the first note of where the threads stand, then 65 s with two more.
    The product notes once in 60 s and looks for 90."""
    TOLD.write_text('loading 1', encoding='utf-8')
    folder = PLACE / 'rest'
    folder.mkdir()
    command = launcher.page_service_command(dict(root=str(folder), python=sys.executable, source=str(COPY)), '127.0.0.1', free_port())
    env = dict(os.environ, SILENT_EVERY='30', PYTHONPATH=str(COPY), **{start_steps.ENV: str(folder)})
    process = popen(command, cwd=str(COPY), env=env, stdin=subprocess.DEVNULL)
    look = process.job.progress if WINDOWS else lambda: moved(type('One', (), dict(process=process)))
    time.sleep(10)
    seen = [look()]
    for seconds in 25, 65:
        time.sleep(seconds)
        seen.append(look())
    places = (start_steps.read(folder) or {}).get('places')
    alive = process.poll() is None
    processes.end(process), process.wait(20)
    print('== at rest\n     after 10, 35 and 100 s: %s; stands in %s' % (seen, places), flush=True)
    first, later, whole = ((b[1] - a[1], b[0] - a[0], b[2] == a[2]) for a, b in ((seen[0], seen[1]), (seen[1], seen[2]), (seen[0], seen[2])))
    print('     page faults: %d with the first note, %d in the 65 s after it with two more; processor time %.3f and %.3f s' % (first[0], later[0], first[1], later[1]), flush=True)
    say(alive and bool(places) and whole[2], 'at rest it reads nothing and starts nothing')
    say(whole[0] < start_steps.IDLE_FAULTS and whole[1] < start_steps.IDLE_CPU_SECONDS, 'what it counts by itself stays below the limits (%s page faults, %s s)' % (start_steps.IDLE_FAULTS, start_steps.IDLE_CPU_SECONDS))


def same_answers():
    """On real Windows: what Python says of the computer with the part in place is what it says when it asks the WMI service itself."""
    ask = 'import json,platform;print(json.dumps([*platform.uname(), platform.processor(), platform.platform(), *platform.win32_ver()]))'
    told = {}
    for name, first in (('asked', ''), ('answered', 'import sys;sys.path.insert(0,%r);import freevideo_engine;' % str(COPY)
                                        + "import platform;assert platform._wmi_query.__module__ == 'freevideo_engine.windows_answers';")):
        result = subprocess.run([sys.executable, '-I', '-B', '-c', first + ask], capture_output=True, text=True, timeout=60)
        told[name] = result.stdout.strip() or result.stderr[-600:]
        print('     %s: %s' % (name, told[name]), flush=True)
    say(told['asked'].startswith('[') and told['asked'] == told['answered'], 'without the WMI service Python says the same of this computer')


def main():
    print('lets go: %s, starts once more: %s' % (HELD, AGAIN), flush=True)
    more = [] if AGAIN is None else [patch.object(start_steps, 'IDLE_SECONDS', IDLE)]
    more += [patch.object(start_steps.Still, '_progress', moved)] if AGAIN is not None and not WINDOWS else []
    with patch.object(launcher, 'START_WAIT_LIMIT_SECONDS', LIMIT), patch.object(launcher, 'START_WAIT_SECONDS', LIMIT):
        for one in more:
            one.start()
        for name, part in ('early', as_it_is), ('stuck', stuck), ('without', turned_off), ('rest', held_off):
            if PART in (None, name):
                part()
    last = PART in (None, 'rest')
    if last and hasattr(start_steps, 'IDLE_FAULTS') and (WINDOWS or os.environ.get('SILENT_REST')):
        at_rest()
    if last and WINDOWS:
        used()
        if ANSWERS.is_file():
            same_answers()
    print('VERDICT:', 'FAIL' if bad else 'PASS')
    return bool(bad)


if __name__ == '__main__':
    sys.exit(main())
