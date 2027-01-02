"""How long a double click on FreeVideo.exe takes to bring up its window, and whether one ever brings up nothing. (Windows)

    python first_click.py <turn> <work folder> <last release's folder> <new version's folder>

A folder holds what a release publishes for Windows: the launcher and its update-windows.json. The installation is a stand-in
without an engine; every launcher opened is the real package, started as a double click starts it. Nobody can restart this computer
in between, so each turn is a computer of its own that was started for it: the first opening is the first one ever on it. The file
was written and read shortly before, which a person's file after a restart was not: a person's computer may take longer.

On each computer both versions are opened, an odd turn the new one first, an even turn the last release:
  first        the first double click
  again        after it was ended; then closed by its own X: when the window has gone, and when the last process has
  twice        a second double click three seconds after the first: one window in the end
  closed       closed by its own X, and double-clicked again 0.3, 1 and 2 seconds later
  updated      (the last release's computer) the new version came as a whole package: the desktop icon, which still names the old file
Every line says the seconds from the click to the window, and whether that window was in front.

On the first computer the new version is opened three more times, and its window is asked for 25 seconds whether it answers. A window that
does not is the one of which people say that it hangs. Twice longer than SILENT without an answer is red, and then the line of the program
is looked for that its window's thread stood at (py-spy, in one opening more). Once is only said: these computers are busy with themselves too.

The last line is VERDICT: PASS, DID NOT ANSWER (see above), NOTHING OPENED (after some click no window of the new version came within OPENS seconds, or not one
window was there in the end) or CANNOT TELL (something of the check itself did not work). Only the new version decides, what it does after the
last release's file was updated to it included. When the last release alone opened nothing, that is said and is no red: it is out already.
At the end the last release asks the real servers three times whether there is a newer version, in the way its key does.
How long it took decides nothing either: the numbers are for reading."""
import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import time

import back_check
import real_update

OPENS = 150
SILENT = .3
CannotTell = back_check.CannotTell


def windows_now():
    """FreeVideo's own windows a person can see: {number: process}. A message box is none, it is told apart in boxes()."""
    return {number: pid for number, pid, kind, _ in seen() if kind.startswith('Qt')}


def boxes():
    return [title for _, _, kind, title in seen() if not kind.startswith('Qt')]


def seen():
    import psutil
    from ctypes import wintypes
    user, found = ctypes.WinDLL('user32', use_last_error=True), []
    called = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def each(window, _):
        if not user.IsWindowVisible(window):
            return True
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(window, ctypes.byref(owner))
        try:            # asked each time: a number is given to another program once its own has ended
            name = psutil.Process(owner.value).name().lower()
        except (psutil.Error, OSError):
            return True
        if name.startswith('freevideo'):
            kind, title = ctypes.create_unicode_buffer(200), ctypes.create_unicode_buffer(200)
            user.GetClassNameW(window, kind, 200)
            user.GetWindowTextW(window, title, 200)
            found.append((window, owner.value, kind.value, title.value))
        return True
    user.EnumWindows.argtypes = [called, wintypes.LPARAM]
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetClassNameW.argtypes = user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.EnumWindows(called(each), 0)
    return found


def in_front():
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.GetForegroundWindow.restype = ctypes.c_void_p
    return user.GetForegroundWindow()


def aside(read, *more):
    """A reading that decides nothing: what goes wrong in it is said once and never ends the check."""
    try:
        return read(*more)
    except Exception as error:       # noqa: BLE001
        line = 'not read: %s: %r' % (getattr(read, '__name__', 'it'), error)
        if line not in _said:
            _said.add(line)
            print('    ' + line[:300], flush=True)


_said = set()


def pointer_busy():
    """Whether the pointer turns, which is all Windows itself shows of a program that starts; None where it cannot be asked."""
    from ctypes import wintypes

    class Pointer(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('flags', wintypes.DWORD), ('kind', ctypes.c_void_p), ('at', wintypes.POINT)]
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.LoadCursorW.argtypes, user.LoadCursorW.restype = [ctypes.c_void_p, ctypes.c_void_p], ctypes.c_void_p
    row = Pointer(ctypes.sizeof(Pointer))
    if not user.GetCursorInfo(ctypes.byref(row)) or not row.kind:
        return None
    return row.kind in (user.LoadCursorW(None, 32650), user.LoadCursorW(None, 32514))      # an arrow that turns, and only turning


def programs(began):
    """When each process of FreeVideo.exe that came after the click began, in seconds after it. A package in one file is two: the
    first unpacks it, the second is the program."""
    import psutil
    clicked, rows = time.time() - (time.monotonic() - began), []
    for process in psutil.process_iter(['name', 'create_time']):
        if (process.info['name'] or '').lower().startswith('freevideo') and (process.info['create_time'] or 0) > clicked - .5:
            rows.append(process.info['create_time'] - clicked)
    return sorted(rows)


def compiled(own):
    """The compiled forms of the window's files that Qt keeps under FreeVideo's name, all openings together: whether each adds some more.
    Windows tells Qt where they go, whatever the environment says, so the real folder is looked at beside this check's own."""
    found = [path.stat().st_size for folder in dict.fromkeys((os.environ['LOCALAPPDATA'], own)) for path in (Path(folder) / 'FreeVideo').rglob('*')
             if path.parent.name == 'qmlcache' and path.suffix in ('.qmlc', '.jsc')]
    return '%d compiled window files are kept, %.1f MB' % (len(found), sum(found) / 1e6)


class Meanwhile:
    """What there is to see between a click and its window, looked at ten times a second. It decides nothing."""
    def __init__(self, began):
        self.began, self.busy, self.asked, self.last = began, 0, 0, None

    def look(self):
        now = time.monotonic() - self.began
        busy = pointer_busy()
        if busy is not None:
            self.asked += 1
            self.busy += busy
            self.last = now if busy else self.last

    def said(self):
        turning = ('the pointer could not be asked' if not self.asked else 'the pointer never turned' if not self.busy else
                   'the pointer turned in %d of %d looks, last at %.1f s' % (self.busy, self.asked, self.last))
        ran = programs(self.began)
        return turning + ('; the program itself ran from %.1f s' % ran[1] if len(ran) == 2 else '; no process of it is there' if not ran else
                          '; processes began at ' + ', '.join('%.1f' % t for t in ran))


def press_x(number):
    from ctypes import wintypes
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    if not user.PostMessageW(number, 0x10, 0, 0):       # WM_CLOSE
        raise CannotTell('its window did not take the X')


def longest_silence(click, seconds=25):
    """(seconds from the click to the window, the longest time it then gave no answer, when that was); None where no window came."""
    from ctypes import wintypes
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.SendMessageTimeoutW.argtypes = wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)
    user.IsWindow.argtypes = (wintypes.HWND,)
    began, window = time.monotonic(), None
    click()
    while window is None and time.monotonic() - began < OPENS:
        window = next(iter(windows_now()), None)
        time.sleep(.01)
    if window is None:
        return None
    shown, longest, at, since = time.monotonic(), 0., 0., None
    while time.monotonic() - shown < seconds:
        asked = time.monotonic()
        if not user.IsWindow(window):       # another one in its place, or none for the moment: that is no silence
            window, since = next(iter(windows_now()), window), None
            time.sleep(.05)
            continue
        said = bool(user.SendMessageTimeoutW(window, 0, 0, 0, 0, 200, ctypes.byref(ctypes.c_size_t())))
        since = asked if since is None else since
        if time.monotonic() - since > longest:
            longest, at = time.monotonic() - since, since - shown
        if said:
            since = None
            time.sleep(.02)
    return shown - began, longest, at


def stood_at(click, work, seconds=25):
    """Where the window's thread stood in one opening more, the most often first. It decides nothing."""
    from collections import Counter
    subprocess.run([sys.executable, '-m', 'pip', 'install', '-q', 'py-spy==0.4.1'], check=True, timeout=120)
    click()
    end = time.monotonic() + OPENS
    while not windows_now() and time.monotonic() < end:
        time.sleep(.01)
    out, count = work / 'stood-at.txt', Counter()
    subprocess.run([str(Path(sysconfig.get_path('scripts')) / 'py-spy.exe'),
                    'record', '--pid', str(next(iter(windows_now().values()))), '--duration', str(seconds), '--rate', '50', '--threads', '--nonblocking', '--format', 'raw', '--output', str(out)],
                   check=True, timeout=seconds + 60)
    for line in out.read_text(encoding='utf-8', errors='replace').splitlines():
        stack, _, times = line.rpartition(' ')
        if 'MainThread' in stack or 'modern_launcher' in stack:
            count[' < '.join(reversed(stack.split(';')[-6:]))] += int(times)
    for stack, times in count.most_common(12):
        print('    STOOD %.2f s at %s' % (times / 50, stack[:400]), flush=True)


class Walk:
    def __init__(self, evidence, name):
        self.evidence, self.name, self.rows = evidence, name, []

    def came(self, how, began, before=()):
        """Wait for a window of a process that is not in `before`; one row of the table. A window of `before` that is still there
        after half a minute was not closed after all: the click brought that one back."""
        end, meanwhile = time.monotonic() + OPENS, Meanwhile(began)
        while time.monotonic() < end:
            now = windows_now()
            aside(meanwhile.look)
            new = {number: pid for number, pid in now.items() if pid not in before}
            if not new and now and time.monotonic() - began >= 30:
                print('NOTE the window from before the click is still there', flush=True)
                new = now
            if new:
                took = time.monotonic() - began
                print('    until then:', aside(meanwhile.said), flush=True)
                time.sleep(1)
                front = in_front() in new
                print('    after it:', aside(compiled, self.evidence.computer.env['LOCALAPPDATA']), flush=True)
                return self.row(how, took, front)
            time.sleep(.1)
        print('    all that time:', aside(meanwhile.said), flush=True)
        self.evidence.note('%s %s, no window' % (self.name, how), picture=True)
        return self.row(how, None, False)

    def row(self, how, took, front):
        self.rows.append(dict(version=self.name, how=how, seconds=None if took is None else round(took, 1), front=front))
        print('%s %-22s %s' % (self.name, how, 'NO WINDOW in %d s; message boxes: %s' % (OPENS, boxes()) if took is None
                               else 'window after %5.1f s, %s' % (took, 'in front' if front else 'NOT in front')), flush=True)
        return took is not None

    def one_stays(self, how, seconds=20):
        """One window in the end: what else was started has ended or stays behind it without one."""
        end = time.monotonic() + 100
        since, had = time.monotonic(), None
        while time.monotonic() < end:
            now = windows_now()
            if now != had or len(now) != 1:
                since, had = time.monotonic(), now
            elif time.monotonic() - since >= seconds:
                return True
            time.sleep(.5)
        self.evidence.note('%s %s, in the end' % (self.name, how), picture=True)
        self.rows.append(dict(version=self.name, how=how + ', in the end', seconds=None, front=False))
        print('%s %-22s IN THE END %d windows, not one' % (self.name, how, len(had or {})), flush=True)
        return False


def closes(walk):
    """Its own X, and the seconds until its window has gone and until no process of it is left. It decides nothing."""
    now = windows_now()
    if not now:
        return
    time.sleep(5)       # it settles
    began, seconds = time.monotonic(), []
    press_x(next(iter(now)))
    while time.monotonic() - began < 60 and len(seconds) < 2:
        if not seconds and not set(windows_now()) & set(now):
            seconds.append(time.monotonic() - began)
        if seconds and not aside(names_left):
            seconds.append(time.monotonic() - began)
        time.sleep(.02)
    said = ['%.2f' % value for value in seconds] + ['not in a minute'] * 2
    print('CLOSED %s: window gone after %s s, last process after %s s' % (walk.name, *said[:2]), flush=True)


def names_left():
    import psutil
    return [process.info['name'] for process in psutil.process_iter(['name']) if (process.info['name'] or '').lower().startswith('freevideo')]


ASKS = '''
import json, sys, time
from freevideo_engine import launcher_update as updates
row = json.loads(open(sys.argv[1], encoding='utf-8').read())
current = {key: value for key, value in row.items() if key != 'asset'}
for turn in range(3):
    began = time.monotonic()
    found = updates.check(current)
    print('ASKED for a newer version: %.2f s, %s' % (time.monotonic() - began, found['product_version'] if found else 'none'), flush=True)
'''


def asks(version, work):
    """How long the question for a newer version takes, with the source of this repository. It decides nothing."""
    source, home = Path(__file__).resolve().parents[2], work / 'asks'
    env = dict(os.environ, PYTHONPATH=str(source), PYTHONDONTWRITEBYTECODE='1', FREEVIDEO_LAUNCHER_HOME=str(home), FREEVIDEO_DOCUMENTS_HOME=str(home))
    try:
        done = subprocess.run([sys.executable, '-B', '-c', ASKS, str(version.update)], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', timeout=180)
        print(done.stdout.strip() or 'ASKED: ' + done.stderr[-800:], flush=True)
    except (OSError, subprocess.TimeoutExpired) as error:
        print('ASKED: not known, %r' % error, flush=True)


def nothing_runs(computer):
    computer.close()
    if windows_now():
        raise CannotTell('a window of before is still there')


def side(version, work, update=None, ask=False):
    """One version on a computer of its own; the rows. `update`: the version that comes afterwards as a whole package.

    The desktop and the Start menu are the real ones, which both versions share: an icon of the newer version left there is kept
    by the older one, as it should be, and the older one then makes none of its own."""
    icons = []
    try:
        return walked(version, work, update, icons, ask)
    finally:
        for icon in icons:
            Path(icon).unlink(missing_ok=True)


def walked(version, work, update, icons, ask=False):
    work.mkdir()
    computer = back_check.Computer(work)
    here = work / 'Downloads'
    here.mkdir()
    version.runs = Path(shutil.copy2(version.launcher, here / back_check.LAUNCHER))
    made = computer.code(version, back_check.INSTALL, version.update, computer.place, back_check.free_port())
    if made.returncode:
        raise CannotTell('the stand-in installation was not made: ' + made.stderr[-1500:])
    icons += json.loads(made.stdout.splitlines()[-1])
    walk = Walk(real_update.Evidence(computer, work / 'evidence'), version.name)
    click = computer.icon(str(version.runs))        # as Explorer opens a file that is double-clicked

    def opens(how, start=click, before=()):
        began = time.monotonic()
        start()
        return walk.came(how, began, before)

    def by_hand():
        opens('first')
        nothing_runs(computer)
        if opens('again'):
            closes(walk)
        nothing_runs(computer)

        began = time.monotonic()
        click()
        time.sleep(3)
        click()
        if walk.came('twice', began):
            walk.one_stays('twice')
        for wait in (.3, 1, 2):
            nothing_runs(computer)
            click()
            end = time.monotonic() + OPENS
            while not windows_now() and time.monotonic() < end:
                time.sleep(.2)
            if not windows_now():
                walk.row('before the X', None, False)
                continue
            time.sleep(5)       # it settles
            (number, pid), = list(windows_now().items())[:1]
            press_x(number)
            time.sleep(wait)
            how = 'X, %.1f s, click' % wait
            if opens(how, before={pid}):
                walk.one_stays(how, 8)
    try:
        try:
            by_hand()
        except Exception as error:
            if update is None:
                raise
            # The last release is out already: what cannot be told of it decides nothing. Its update to the new version still does.
            print('%s: the rest was not measured (the last release: it decides nothing here): %s' % (version.name, error), flush=True)
        nothing_runs(computer)
        if ask:
            found = []
            for turn in range(3):
                found.append(longest_silence(click))
                print('ANSWERS %s: %s' % (version.name, 'no window' if found[-1] is None else 'window after %.1f s; the longest without an answer %.2f s, %.1f s after it came' % found[-1]), flush=True)
                nothing_runs(computer)
            if None in found:
                raise CannotTell('no window came that could be asked')
            long = [one[1] for one in found if one[1] > SILENT]
            walk.rows.append(dict(version=version.name, how='answers', seconds=round(max(one[1] for one in found), 2), front=None, silent=len(long) > 1))
            if long:
                aside(stood_at, click, work)
                nothing_runs(computer)
        if update is not None:
            back_check.take(computer, version, update)
            walk.name = '%s to %s' % (version.name, update.name)
            for how in ('updated, icon', 'updated, icon again'):
                before = computer.noted_at()
                if opens(how, computer.icon(icons[0])):
                    revision = computer.settled(before)
                    if revision != update.revision:
                        raise CannotTell('the icon opened %s, not the new version: the time says nothing' % revision)
                nothing_runs(computer)
        return walk.rows
    finally:
        computer.close()


def own_numbers(work):
    """What FreeVideo itself wrote down about its openings, to read beside the times above; it decides nothing."""
    found = sorted((work / 'new').rglob('opens.jsonl')) + sorted((work / 'last').rglob('opens.jsonl'))
    print('OPENINGS as FreeVideo wrote them down: %d files' % len(found), flush=True)
    for path in found:
        try:
            print(path.relative_to(work).parts[0], path.read_text(encoding='utf-8', errors='replace')[-6000:].strip(), flush=True)
        except OSError as error:
            print('not read: %r' % error, flush=True)


def protection():
    """What the computer says of its own virus protection; it is off or looks away on many of these computers."""
    program = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    ask = ("$s = Get-MpComputerStatus; $p = Get-MpPreference; "
           "\"real-time protection: $($s.RealTimeProtectionEnabled); left out: $(@($p.ExclusionPath) -join ', ')\"")
    env = {key: value for key, value in os.environ.items() if key.upper() != 'PSMODULEPATH'}
    try:
        done = subprocess.run([str(program), '-NoProfile', '-NonInteractive', '-Command', ask], env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=60)
        return done.stdout.decode('utf-8', 'replace').strip() or 'not known: ' + done.stderr.decode('utf-8', 'replace').strip()[-200:]
    except (OSError, subprocess.TimeoutExpired) as error:
        return 'not known: %r' % error


def main():
    turn, work, last, new = int(sys.argv[1]), *(Path(value).resolve() for value in sys.argv[2:5])
    if os.name != 'nt':
        raise SystemExit('Windows only')
    if work.exists():
        raise SystemExit('the work folder must be new')
    work.mkdir(parents=True)
    kernel = ctypes.WinDLL('kernel32')
    kernel.GetTickCount64.restype = ctypes.c_uint64
    print('turn %d; this computer runs for %d minutes; %s' % (turn, kernel.GetTickCount64() // 60000, protection()), flush=True)
    rows, verdict = [], 'CANNOT TELL'
    try:
        last, new = back_check.Version(last, work), back_check.Version(new, work)
        sides = [lambda: side(new, work / 'new', ask=turn == 1), lambda: side(last, work / 'last', new)]
        for each in sides if turn % 2 else reversed(sides):
            rows += each()
        silent = [row for row in rows if row['seconds'] is None]
        for row in silent:
            print('nothing opened: %s, %s%s' % (row['version'], row['how'], ' (the last release: it decides nothing here)' if row['version'] == last.name else ''), flush=True)
        verdict = ('NOTHING OPENED' if any(row['version'] != last.name for row in silent) else 'DID NOT ANSWER' if any(row.get('silent') for row in rows) else 'PASS')
    except CannotTell as error:
        print('STOPPED', error, flush=True)
    except Exception:
        import traceback
        traceback.print_exc()
    (work / 'rows.json').write_text(json.dumps(dict(turn=turn, rows=rows, verdict=verdict), indent=1), encoding='utf-8')
    print('ROWS ' + json.dumps(rows), flush=True)
    aside(own_numbers, work)
    if isinstance(last, back_check.Version):
        asks(last, work)
    print('VERDICT: ' + verdict, flush=True)
    return 0 if verdict == 'PASS' else 1 if verdict in ('NOTHING OPENED', 'DID NOT ANSWER') else 2


if __name__ == '__main__':
    sys.exit(main())
