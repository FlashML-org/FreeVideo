"""FreeVideo opens with the files an earlier start unpacked: a FreeVideo.exe built from this very source, on a real desktop. (Windows)

    python kept_files.py <new work folder> <folder with FreeVideo.exe and update-windows.json> <the small program>

Opened by its icon in a stand-in installation. The first start unpacks; a minute later its files are kept; it is closed by its X, and what
was kept has to be whole though the folder of that start has gone. Then: openings from the icon; FreeVideo opening itself again; and the
kept files spoiled in five ways, where one click has to end in FreeVideo's window and no message box may be seen.
Last the protection of Windows is turned on, as a person has it, and both ways are opened by turns in three ways: right after that protection
was off and on again; right after Windows has forgotten every file it had in memory; and as openings follow each other. In none of them
may the kept files be slower. (The first two are as near as this computer comes to the first opening after it was turned on. They are not
the same: it is not restarted.)"""
import ctypes
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import back_check
import first_click
import open_ways
from start_seen import LONGEST, check, bad, looked_into, opening, picture

from freevideo_engine import start_program
from freevideo_engine.desktop_shortcut import digest
from scripts import scan_windows_release

TURNS, FIRST_TIMES = 4, 3


def forget_files():
    """Windows lets go of what it keeps of files in memory; whether it did."""
    from ctypes import wintypes
    kernel, security, system = ctypes.WinDLL('kernel32', use_last_error=True), ctypes.WinDLL('advapi32', use_last_error=True), ctypes.WinDLL('ntdll')

    class Right(ctypes.Structure):
        _fields_ = [('count', wintypes.DWORD), ('low', wintypes.DWORD), ('high', wintypes.LONG), ('on', wintypes.DWORD)]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    security.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    security.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p]
    security.AdjustTokenPrivileges.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
    token, right = wintypes.HANDLE(), Right(1, 0, 0, 2)
    security.OpenProcessToken(kernel.GetCurrentProcess(), 0x28, ctypes.byref(token))
    security.LookupPrivilegeValueW(None, 'SeProfileSingleProcessPrivilege', ctypes.byref(right, Right.low.offset))
    security.AdjustTokenPrivileges(token, False, ctypes.byref(right), 0, None, None)
    for what in (3, 4):             # what was changed is written first, then all that stands by goes
        value = ctypes.c_int(what)
        said = system.NtSetSystemInformation(80, ctypes.byref(value), ctypes.sizeof(value))
    return said == 0


def boxes_seen(click, seconds=LONGEST):
    """Open once: (seconds to FreeVideo's window or None, every box seen and for how long)."""
    began, came, seen = time.monotonic(), None, {}
    click()
    while time.monotonic() - began < seconds:
        now = time.monotonic() - began
        for box in (title for _, _, kind, title in first_click.seen() if kind == '#32770'):         # the small window is of another kind
            first, _ = seen.get(box, (now, now))
            seen[box] = (first, now)
        if came is None and first_click.windows_now():
            came = round(now, 2)
        if came is not None and now - came > 3:
            break
        time.sleep(.02)
    return came, {box: 'from %.2f to %.2f s' % times for box, times in seen.items()}


def texts(window):
    """What stands in a message box."""
    from ctypes import wintypes
    user, found = ctypes.WinDLL('user32', use_last_error=True), []
    called = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def each(part, _):
        text = ctypes.create_unicode_buffer(2000)
        user.GetWindowTextW(part, text, 2000)
        found.append(text.value)
        return True
    user.EnumChildWindows.argtypes = [wintypes.HWND, called, wintypes.LPARAM]
    user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.EnumChildWindows(window, called(each), 0)
    return [text for text in found if text]


class Ends:
    """How every process of this FreeVideo.exe ends, whoever started it, and every window it has, hidden ones too."""

    def __init__(self, program):
        from ctypes import wintypes
        self.types, self.program = wintypes, os.path.normcase(str(program))
        self.kernel, self.user = ctypes.WinDLL('kernel32', use_last_error=True), ctypes.WinDLL('user32', use_last_error=True)
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.called = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self.user.EnumWindows.argtypes = [self.called, wintypes.LPARAM]
        self.user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user.IsWindowVisible.argtypes = [wintypes.HWND]
        self.began, self.held, self.rows, self.passed = time.monotonic(), {}, [], set()
        self.passed.update(psutil_pids())

    def now(self):
        return round(time.monotonic() - self.began, 2)

    def look(self):
        import psutil
        for pid in psutil_pids() - self.passed:
            self.passed.add(pid)
            try:
                process = psutil.Process(pid)
                if os.path.normcase(process.exe()) == self.program:
                    handle = self.kernel.OpenProcess(0x1000, False, pid)
                    if handle:
                        self.held[pid] = handle
                        self.rows.append('%.2f process %d began, started by %s' % (self.now(), pid, process.parent().name() if process.parent() else 'one that has gone'))
            except (psutil.Error, OSError):
                pass
        found = set()

        def each(window, _):
            pid, kind = self.types.DWORD(), ctypes.create_unicode_buffer(200)
            thread = self.user.GetWindowThreadProcessId(window, ctypes.byref(pid))
            if pid.value in self.held:
                self.user.GetClassNameW(window, kind, 200)
                found.add((pid.value, thread, kind.value, bool(self.user.IsWindowVisible(window))))
            return True
        self.user.EnumWindows(self.called(each), 0)
        for row in sorted(found - self.passed):
            self.passed.add(row)
            self.rows.append('%.2f process %d, thread %d has %s%s' % (self.now(), *row[:3], ', seen' if row[3] else ''))
        for pid, handle in list(self.held.items()):
            code = self.types.DWORD()
            if self.kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != 259:
                self.rows.append('%.2f process %d ended with %#x' % (self.now(), pid, code.value))
                self.kernel.CloseHandle(self.held.pop(pid))

    def close(self):
        for handle in self.held.values():
            self.kernel.CloseHandle(handle)


def psutil_pids():
    import psutil
    return set(psutil.pids())


def watched(title, click, work, program, seconds=20):
    """One opening: every window that comes and goes, and how each of its processes ends."""
    out, ends = (work / 'said.txt').open('w+b'), Ends(program)
    click(out)
    came = None
    while ends.now() < seconds and (came is None or ends.now() < came + 2):
        ends.look()
        if came is None and first_click.windows_now():
            came = ends.now()
        for window, _, kind, _ in first_click.seen() if came is None else ():
            if kind == '#32770':
                ends.rows.append('a box: %s' % texts(window))
        time.sleep(.005)
    ends.close()
    out.seek(0)
    print('WHY %s: window after %s s' % (title, came), flush=True)
    print('    ' + '\n    '.join(ends.rows), flush=True)
    said = out.read().decode('utf-8', 'replace')
    print('    wrote', len(said), 'letters', flush=True)
    out.close()


def why(program, front, start_program, computer, work, icon):
    """Why a start with kept files ended before its window: what FreeVideo wrote down, and the same files once more in several ways."""
    shown = set()

    def written():
        for path in sorted(path for folder in (work, computer.place) for path in folder.rglob('*') if path.suffix.lower() in ('.log', '.txt') and ('error' in path.name.lower() or path.parent.name == 'errors')
                           and 'engine-source' not in path.parts and '_MEI00000000' not in path.parts):
            text = path.read_text(encoding='utf-8', errors='replace')
            if (path, text) not in shown:
                shown.add((path, text))
                print('--- %s\n%s' % (path.relative_to(work), text[-4000:]), flush=True)
    written()
    for window in first_click.windows_now():
        first_click.press_x(window)
    first_click.nothing_runs(computer)
    kept = start_program.home_of(program) / 'opened' / program.parent.name[:16]
    rows = list(start_program._rows(kept / '_MEI00000000'))
    listed = ''.join('%d\t%s\n' % (size, name) for name, size in rows) + 'all\t%d\n' % len(rows)
    small = {name: value for name, value in computer.env.items() if name.upper() not in start_program.FIRST}
    usual = {name: value for name, value in small.items() if name.upper() != 'PYINSTALLER_RESET_ENVIRONMENT'}
    told = dict(usual, _PYI_ARCHIVE_FILE=str(program), _PYI_APPLICATION_HOME_DIR=str(kept / '_MEI00000000'), _PYI_PARENT_PROCESS_LEVEL='0')

    def straight(folder=program.parent, silent=True, flags=0, **more):
        """As the small program starts it, but for what is named: without anything to write to, and in its folder."""
        ways = {} if silent else dict(stdin=subprocess.DEVNULL)
        return lambda out: subprocess.Popen([str(program)], env=dict(told, **more), cwd=folder, close_fds=True, creationflags=flags, **ways, **({} if silent else dict(stdout=out, stderr=subprocess.STDOUT)))

    def front_way(**more):
        return lambda out: subprocess.Popen([str(front)], env=dict(small, **more), cwd=front.parent, close_fds=True)
    for title, click in (('straight, with a place to write to', straight(silent=False)),
                         ('straight, without one', straight(flags=8)),
                         ('straight, without one, in the folder of the small program', straight(folder=front.parent, flags=8)),
                         ('straight, without one, waited for', straight(flags=8, FREEVIDEO_START_WAITS='1')),
                         ('straight, without one, waited for, with a small window that is not there', straight(flags=8, FREEVIDEO_START_WAITS='1', FREEVIDEO_START_WINDOW='4')),
                         ('small program without its window', front_way(FREEVIDEO_NO_START_WINDOW='1')),
                         ('small program', front_way()),
                         ('icon', lambda out: icon())):
        (kept / 'files.txt').write_text(listed, encoding='utf-8', newline='\n')
        watched(title, click, work, program)
        print('    its list is still there:', (kept / 'files.txt').is_file(), flush=True)
        written()
        first_click.nothing_runs(computer)
        time.sleep(1)
    asked = subprocess.run(['powershell.exe', '-NoProfile', '-Command', "Get-WinEvent -FilterHashtable @{LogName='Application'; StartTime=(Get-Date).AddMinutes(-15)} -ErrorAction SilentlyContinue | "
                            "Where-Object { $_.ProviderName -match 'Error|Hang' } | Select-Object -First 6 | ForEach-Object { $_.Message }"], capture_output=True, text=True, errors='replace', timeout=90)
    print('what Windows noted of programs that broke down:', asked.stdout[-5000:] or 'nothing', flush=True)


def named(program, kept, computer):
    """What the small program must not hand on (start.c): FreeVideo begun as one whose title is its name for the taskbar, and without a title."""
    env = {name: value for name, value in computer.env.items() if name.upper() not in start_program.FIRST and name.upper() != 'PYINSTALLER_RESET_ENVIRONMENT'}
    env.update(_PYI_ARCHIVE_FILE=str(program), _PYI_APPLICATION_HOME_DIR=str(kept / '_MEI00000000'), _PYI_PARENT_PROCESS_LEVEL='0')
    for title, flags in (('as it is now', 0), ('with that said of it', 0x1000)):        # STARTF_TITLEISAPPID
        how = subprocess.STARTUPINFO()
        how.dwFlags = flags
        made, began = subprocess.Popen([str(program)], env=env, cwd=program.parent, startupinfo=how), time.monotonic()
        while made.poll() is None and not first_click.windows_now() and time.monotonic() - began < 30:
            time.sleep(.02)
        print('NOTE begun %s: after %.2f s %s' % (title, time.monotonic() - began, 'its window is there' if made.returncode is None else 'it ended with %#x' % (made.returncode & 0xffffffff)), flush=True)
        first_click.nothing_runs(computer)
        time.sleep(1)


def moved(program):
    """{process: MB it has read} of every process of this FreeVideo.exe."""
    import psutil
    rows = {}
    for process in psutil.process_iter(['exe']):
        if process.info['exe'] and os.path.normcase(process.info['exe']) == os.path.normcase(program):
            try:
                rows[process.pid] = process.io_counters().read_bytes >> 20
            except (psutil.Error, OSError):
                pass
    return rows


def main():
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise SystemExit('this changes the protection of Windows and ends programs: it runs only on a computer of GitHub that is thrown away afterwards')
    work, folder, small = (Path(value).resolve() for value in sys.argv[1:4])
    work.mkdir(parents=True)
    version, place = back_check.Version(folder, work), work / 'computer'
    place.mkdir()
    computer, icons = back_check.Computer(place), []
    os.environ.update({key: value for key, value in computer.env.items() if key.startswith(('FREEVIDEO_', 'TEMP', 'TMP', 'LOCALAPPDATA', 'QT_'))})
    home = computer.place / 'FreeVideo-engine/launcher'
    try:
        made = computer.code(version, back_check.INSTALL, version.update, computer.place, back_check.free_port())
        if made.returncode:
            raise back_check.CannotTell('the stand-in installation was not made: ' + made.stderr[-1500:])
        icons = json.loads(made.stdout.splitlines()[-1])
        name = back_check.sha(version.launcher)
        program, row = home / 'application' / name / 'FreeVideo.exe', start_program.given()
        if not program.is_file():
            program.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(version.launcher, program)
        check('the small program compiled here is the one this source takes', back_check.sha(small) == row['sha256'], back_check.sha(small))
        front = home / 'application' / row['sha256'] / 'FreeVideo.exe'
        front.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(small, front)
        check('it may run', start_program.get(home) and start_program.front(program) == front)
        icon, itself = computer.icon(str(front)), computer.icon(str(program))
        kept = home / 'opened' / name[:16]
        files, temporary = kept / '_MEI00000000', Path(computer.env['TMP'])
        unpacked = lambda: {path for path in temporary.glob('_MEI*') if path.is_dir()}

        def whole():
            rows = dict(reversed(line.split('\t')) for line in (kept / 'sums.txt').read_text(encoding='utf-8').splitlines())
            return len(rows), start_program.complete(kept) and all(digest(files / key) == value for key, value in rows.items())

        def are_kept(since, until=200):
            while time.monotonic() - since < until and not (kept / 'files.txt').is_file():
                time.sleep(.5)
            return round(time.monotonic() - since, 1)

        # one: it unpacks, and they are kept while it is open
        print('the first opening', json.dumps(looked_into(icon, program)), flush=True)
        since = time.monotonic()
        seconds = are_kept(since)
        check('a while after the window the files are kept', (kept / 'files.txt').is_file(), '%.1f s' % seconds)
        its_own = unpacked()
        two = next(files.rglob('Qt6Gui.dll')).stat().st_nlink
        print('NOTE a file has %d names while it is open; unpacked now: %s' % (two, [path.name for path in its_own]), flush=True)
        for window in first_click.windows_now():
            first_click.press_x(window)
        end = time.monotonic() + 90
        while computer.launchers() and time.monotonic() < end:
            time.sleep(.5)
        check('closed by its X it ends', not computer.launchers())
        time.sleep(3)
        count, good = whole()
        check('the folder of that start has gone and all that was kept is whole', good and not unpacked() & its_own, '%d files, still there: %s' % (count, unpacked()))
        first_click.nothing_runs(computer)

        # two: from the icon, and FreeVideo opening itself again
        before = unpacked()
        seen = [opening(icon)]
        check('from the icon it opens and unpacks nothing', seen[0]['own'] is not None and seen[0]['small'] is not None and unpacked() == before, str(seen[0]))
        picture(work, 'kept')
        if unpacked() != before or not (kept / 'files.txt').is_file():      # the rest would only say the same again
            why(program, front, start_program, computer, work, icon)
            raise back_check.CannotTell('the start with the kept files ended before its window')
        first_click.nothing_runs(computer)
        named(program, kept, computer)
        opening(icon)
        os.utime(kept / 'sums.txt', (time.time() - 2 * 86400,) * 2)         # two days later they are read again
        since = time.monotonic()
        while time.monotonic() - since < 150 and time.time() - (kept / 'sums.txt').stat().st_mtime > 86400 and (kept / 'files.txt').is_file():
            time.sleep(1)
        count, good = whole()
        check('open for a while with them, they are read, found whole and still kept', good and time.time() - (kept / 'sums.txt').stat().st_mtime < 86400, '%.0f s' % (time.monotonic() - since))
        first_click.nothing_runs(computer)
        opening(icon)
        renamed = kept.with_name(name[:16] + '.' + '0' * 32)
        try:
            kept.rename(renamed)
            renamed.rename(kept)
            print('NOTE Windows lets the folder be renamed while FreeVideo has it', flush=True)
        except OSError as error:
            print('NOTE Windows refuses to rename the folder while FreeVideo has it:', error, flush=True)
        check('while FreeVideo has them they are not taken away', start_program._remove(kept) is False and start_program.complete(kept))
        first_click.nothing_runs(computer)
        for turn in ('second', 'third'):
            seen = opening(icon)
            check('the %s time too' % turn, seen['own'] is not None and unpacked() == before and start_program.complete(kept), str(seen))
            first_click.nothing_runs(computer)
        env = start_program.environment(program, dict(computer.env))
        came, boxes = boxes_seen(lambda: subprocess.Popen([str(program)], env=env, cwd=program.parent, close_fds=True))
        check('opening itself again it unpacks nothing', came is not None and not boxes and unpacked() == before and '_PYI_ARCHIVE_FILE' in env, '%s %s' % (came, boxes))
        first_click.nothing_runs(computer)

        # three: spoiled
        shutil.copytree(kept, work / 'whole')

        def again():
            shutil.rmtree(kept)
            shutil.copytree(work / 'whole', kept)

        def of(name):
            return next(files.rglob(name))

        def zeroes(path):
            size = path.stat().st_size
            path.unlink()
            path.write_bytes(bytes(size))
        for title, spoil in (('python312.dll is gone', lambda: of('python312.dll').unlink()),
                             ('python312.dll has other content', lambda: zeroes(of('python312.dll'))),
                             ('Qt6Gui.dll has other content', lambda: zeroes(of('Qt6Gui.dll'))),
                             ('base_library.zip has other content', lambda: zeroes(of('base_library.zip'))),
                             ('another person unpacked them', lambda: subprocess.run(
                                 ['icacls', str(files / (kept / 'files.txt').read_text(encoding='utf-8').split('\n')[0].split('\t')[1]), '/deny', '*S-1-1-0:(R)'], check=True, capture_output=True)),
                             ('another file lies there', lambda: (files / 'version.dll').write_bytes(b'not ours'))):
            spoil()
            before = unpacked()
            came, boxes = boxes_seen(icon)
            check('%s: one click and FreeVideo is there, without a box' % title, came is not None and not boxes, 'window after %s s, boxes %s, unpacked anew: %s' % (came, boxes, unpacked() != before))
            picture(work, 'spoiled ' + title.split()[0])
            if title.startswith('python312.dll is gone'):
                since = time.monotonic()
                while time.monotonic() - since < 150 and not start_program.complete(kept):
                    time.sleep(1)
                check('and they are kept anew', start_program.complete(kept) and whole()[1], '%.0f s' % (time.monotonic() - since))
            first_click.nothing_runs(computer)
            if title.startswith('another person'):          # the day's reading and the tidying, as that person's FreeVideo does them
                def there():
                    return sorted((str(path), path.stat().st_size) for path in kept.rglob('*') if path.is_file())
                held = there()
                os.utime(kept / 'sums.txt', (time.time() - 2 * 86400,) * 2)
                start_program.compare(home)
                start_program.tidy(home)
                check('%s: reading and tidying take none of them' % title, held == there() and (kept / 'files.txt').is_file(), '%d files, %d before' % (len(there()), len(held)))
                subprocess.run(['icacls', str(files), '/remove:d', '*S-1-1-0', '/t', '/q'], capture_output=True)
            again()

        # the temporary folder on another drive than FreeVideo: they are copied
        if Path(computer.env['TMP']).drive.upper() != 'C:':
            there = Path(os.environ['SystemDrive'] + '/') / 'kept-files-temp'
            there.mkdir()
            shutil.rmtree(kept)
            old = {name: os.environ.get(name) for name in ('TEMP', 'TMP')}
            os.environ.update(TEMP=str(there), TMP=str(there))
            computer.env.update(TEMP=str(there), TMP=str(there))
            other = computer.icon(str(front))
            other()
            seconds = are_kept(time.monotonic(), 240)
            two = next(files.rglob('Qt6Gui.dll')).stat().st_nlink if files.is_dir() else None
            check('unpacked on another drive they are copied', start_program.complete(kept) and two == 1 and any(there.glob('_MEI*')), '%s s, %s names, %s' % (seconds, two, list(there.glob('_MEI*'))))
            first_click.nothing_runs(computer)
            os.environ.update(old)
            computer.env.update(old)
            again()

        # four: with the protection of Windows
        scan_windows_release.enable_realtime()
        reported = {row['id'] for row in scan_windows_release.threat_history()}
        print(first_click.aside(first_click.protection), flush=True)
        ways, found = dict(itself=itself, kept=icon), {}

        def once(title, name):
            row = looked_into(ways[name], program)
            found.setdefault((title, name), []).append(row)
            print('WHERE', title, name, json.dumps(row), flush=True)
            time.sleep(2)
            first_click.nothing_runs(computer)
            time.sleep(2)
        for turn in range(FIRST_TIMES):
            for name in ('itself', 'kept') if turn % 2 else ('kept', 'itself'):
                scan_windows_release.powershell('Set-MpPreference -DisableRealtimeMonitoring $true; ConvertTo-Json $true')
                time.sleep(3)
                scan_windows_release.enable_realtime()
                once('protection just turned on', name)
                check('Windows forgot its files', forget_files())
                once('files forgotten', name)
        for turn in range(TURNS):
            for name in ('itself', 'kept') if turn % 2 else ('kept', 'itself'):
                once('one after the other', name)
        middle = {}
        for (title, name), rows in found.items():
            check('%s, %s: a window each time' % (title, name), all('window' in row for row in rows))
            middle[title, name] = statistics.median(row.get('window', LONGEST) for row in rows)
            print('MIDDLE', title, name, middle[title, name], 's of', [row.get('window') for row in rows], flush=True)
        for title in ('protection just turned on', 'files forgotten', 'one after the other'):
            check('%s: with the kept files it is no slower' % title, middle[title, 'kept'] <= middle[title, 'itself'], '%s and %s s' % (middle[title, 'kept'], middle[title, 'itself']))
        for turn in range(3):           # does the window answer from the moment it can be seen, and what is read beside it
            said = first_click.aside(open_ways.answering, icon)
            print('ANSWERS', turn, json.dumps(said), 'read by then:', json.dumps(moved(program)), flush=True)
            first_click.nothing_runs(computer)
            time.sleep(3)
        check('after all of this the protection took neither the kept files nor the small program', start_program.complete(kept) and front.is_file())      # five takes them away itself

        # five: a version that was downloaded, at its first start, as the one before it opens it; the protection has not seen its files
        fetched, first = home / 'updates' / digest(program) / program.name, {}
        fetched.parent.mkdir(parents=True)
        shutil.copyfile(program, fetched)
        for turn in range(FIRST_TIMES):
            for beforehand in (False, True) if turn % 2 else (True, False):
                check('what was kept goes', start_program._remove(kept) or not kept.exists())
                scan_windows_release.powershell('Set-MpPreference -DisableRealtimeMonitoring $true; ConvertTo-Json $true')
                time.sleep(3)
                scan_windows_release.enable_realtime()
                began = time.monotonic()
                there = beforehand and start_program.unpack(fetched)
                took = round(time.monotonic() - began, 2)
                before, env = unpacked(), start_program.environment(fetched, dict(computer.env))
                came, boxes = boxes_seen(lambda: subprocess.Popen([str(fetched)], env=env, cwd=fetched.parent, close_fds=True))
                first.setdefault(beforehand, []).append(came or LONGEST)
                check('an update, unpacked beforehand: %s: it opens' % beforehand, came is not None and not boxes and there == beforehand and (unpacked() == before) == beforehand,
                      'unpacked in %s s, window after %s s, boxes %s' % (took if beforehand else None, came, boxes))
                first_click.nothing_runs(computer)
                if beforehand:
                    count, good = whole()
                    check('and what was unpacked is whole', good, '%d files' % count)
        print('MIDDLE an update opens:', {key: statistics.median(rows) for key, rows in first.items()}, 's of', first, '(True: unpacked beforehand)', flush=True)
        check('an update: unpacked beforehand it opens no slower', statistics.median(first[True]) <= statistics.median(first[False]))
        new = [row for row in scan_windows_release.threat_history() if row['id'] not in reported]
        check('the protection reported nothing and the small program is still there', not new and front.is_file(), str(new)[:600])
    finally:
        computer.close()
        for path in icons:
            Path(path).unlink(missing_ok=True)
    print('VERDICT:', 'GREEN' if not bad else 'RED ' + '; '.join(bad), flush=True)
    raise SystemExit(bool(bad))


if __name__ == '__main__':
    main()
