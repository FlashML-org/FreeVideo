"""Three ways to open FreeVideo, by turns, with where the seconds go: first as these computers are, then with the protection of Windows
turned on as a person has it. (Windows)

    python open_ways.py <new work folder> <folder of a release: FreeVideo.exe and update-windows.json> <FreeVideo.exe of a folder build>

usual    FreeVideo.exe as it is: it unpacks itself each time
kept     the same file, told where the files of an earlier start are (the three variables its own first process hands to the second one)
folder   those same files in a folder that stays, with the program of a folder build beside them: nothing is unpacked

All three are opened by Explorer's own call, in a stand-in installation. The release is the published one and is not changed. Afterwards:
how long it takes to look at every one of the files, and to read them all for their fingerprints; how a folder ends that lacks a library;
what FreeVideo's own code does before its window and when it keeps the window waiting afterwards (opening_pieces.py); and whether the
window answers once it can be seen. While it is open the first time, its files get second names. Nothing here says good or bad but
this: each way opens FreeVideo each time, and the protection finds nothing in the folder and takes nothing from it."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import time

import back_check
import first_click
from start_seen import LONGEST, STEPS

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts import scan_windows_release          # noqa: E402

TURNS = 5
TOLD = ('_PYI_ARCHIVE_FILE', '_PYI_APPLICATION_HOME_DIR', '_PYI_PARENT_PROCESS_LEVEL')


def looked_into(click):
    """{process 1, 2; each library; window; what processor and disk did for them until then}, in seconds since the click."""
    import psutil
    began, clock, row, runs = time.time(), time.monotonic(), {}, []
    click()
    while time.monotonic() - clock < LONGEST:
        if STEPS[-1] not in row:
            for process in psutil.process_iter(['name']):
                if (process.info['name'] or '').lower() == 'freevideo.exe' and process not in runs:
                    runs.append(process)
            for process in runs:
                try:
                    have = {Path(one.path).name.lower() for one in process.memory_maps()}
                except (psutil.Error, OSError):
                    continue
                for name in STEPS:
                    if name in have:
                        row.setdefault(name, round(time.monotonic() - clock, 2))
        if first_click.windows_now():
            row['window'] = round(time.monotonic() - clock, 2)
            break
        time.sleep(.03)
    for number, process in enumerate(sorted(runs, key=lambda one: one.pid in first_click.windows_now().values()), 1):
        try:
            used, moved = process.cpu_times(), process.io_counters()
            row['process %d' % number] = dict(began=round(process.create_time() - began, 2), processor=round(used.user + used.system, 2),
                                              read_mb=moved.read_bytes >> 20, written_mb=moved.write_bytes >> 20)
        except (psutil.Error, OSError):
            pass
    return row


def files(folder):
    return sorted(path for path in folder.rglob('*') if path.is_file())


def answering(click, seconds=25):
    """What the window does after it can be seen: each change of (in sight, answers, called not responding), with the second it came.

    Windows hides a window that leaves its messages for five seconds and shows a picture of it in its place. Each question waits for
    a fifth of a second at the most."""
    import ctypes
    from ctypes import wintypes
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.SendMessageTimeoutW.argtypes = wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)
    user.IsHungAppWindow.argtypes = user.IsWindowVisible.argtypes = (wintypes.HWND,)
    clock, window = time.monotonic(), None
    click()
    while window is None and time.monotonic() - clock < LONGEST:
        window = next(iter(first_click.windows_now()), None)
        time.sleep(.01)
    if window is None:
        return dict(window=None)
    shown, rows, longest, since = time.monotonic(), [], 0, None
    while time.monotonic() - shown < seconds:
        answer = ctypes.c_size_t()
        asked = time.monotonic()
        said = bool(user.SendMessageTimeoutW(window, 0, 0, 0, 0, 200, ctypes.byref(answer)))
        now = dict(seen=bool(user.IsWindowVisible(window)), answers=said, hung=bool(user.IsHungAppWindow(window)))
        since = None if said else since or asked
        longest = max(longest, time.monotonic() - asked, time.monotonic() - since if since else 0)
        if not rows or rows[-1][1] != now:
            rows.append((round(time.monotonic() - shown, 2), now))
        time.sleep(.05)
    return dict(window=round(shown - clock, 2), longest_without_an_answer=round(longest, 2), rows=rows[:40])


def second_names(there, to):
    """A second name for each file while FreeVideo has them open: which of them that works for."""
    done, failed = 0, []
    for path in files(there):
        target = to / path.relative_to(there)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(path, target)
            done += 1
        except OSError as error:
            failed.append('%s: %s' % (path.name, error))
    return dict(made=done, failed=len(failed), first=failed[:2])


def same_as(one, other):
    return sum((other / path.relative_to(one)).read_bytes() == path.read_bytes() for path in files(one))


def spoiled(computer, folder, work):
    """How a folder that lacks one library, or has one with other content of the same size, ends: what is seen, and whether it runs on."""
    for number, (name, how) in enumerate((('python312.dll', 'gone'), ('Qt6Gui.dll', 'gone'), ('Qt6Gui.dll', 'other content'))):
        copy = work / ('spoiled %d' % number)
        shutil.copytree(folder, copy)
        path = next(path for path in files(copy) if path.name.lower() == name.lower())
        size = path.stat().st_size
        path.unlink()
        if how != 'gone':
            path.write_bytes(bytes(size))
        computer.icon(str(copy / 'FreeVideo.exe'))()
        began, seen = time.monotonic(), []
        while time.monotonic() - began < 40:
            now = dict(windows=len(first_click.windows_now()), boxes=first_click.boxes(), runs=len(computer.launchers()))
            if not seen or seen[-1][1] != now:
                seen.append((round(time.monotonic() - began, 1), now))
            time.sleep(.2)
        print('SPOILED', name, how, json.dumps(seen), flush=True)
        computer.close()
        time.sleep(3)


def pieces(computer, kept, program, work):
    """Where the seconds of FreeVideo's own code go: as it is installed here, and for a person without anything."""
    new = dict(computer.env)
    for key, name in dict(FREEVIDEO_LAUNCHER_HOME='home', FREEVIDEO_DOCUMENTS_HOME='documents', LOCALAPPDATA='local', TEMP='temp', TMP='temp', USERPROFILE='person').items():
        new[key] = str(work / 'nobody' / name)
        Path(new[key]).mkdir(parents=True, exist_ok=True)
    for title, env in (('installed', computer.env), ('nothing installed', new)):
        for more in ((), (), ('profile',), ('still',)):
            print('PIECES', title, *more, flush=True)
            out = work / 'pieces.txt'
            try:
                with out.open('w', encoding='utf-8') as file:       # a file: what it starts would keep a pipe open
                    code = subprocess.run([sys.executable, '-X', 'utf8', '-B', str(Path(__file__).with_name('opening_pieces.py')), str(kept), 'program=%s' % program, *more],
                                          env=env, stdin=subprocess.DEVNULL, stdout=file, stderr=subprocess.STDOUT, timeout=150).returncode
            except subprocess.TimeoutExpired:
                code = 'not within 150 s'
            print(out.read_text(encoding='utf-8', errors='replace')[-30000:], 'ended with', code, flush=True)
            computer.close()
            time.sleep(3)


def main():
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise SystemExit('this changes the protection of Windows and ends programs: it runs only on a computer of GitHub that is thrown away afterwards')
    work, release, made = (Path(value).resolve() for value in sys.argv[1:4])
    work.mkdir(parents=True)
    version, place = back_check.Version(release, work), work / 'computer'
    place.mkdir()
    computer, icons, bad = back_check.Computer(place), [], []
    try:
        done = computer.code(version, back_check.INSTALL, version.update, computer.place, back_check.free_port())
        if done.returncode:
            raise back_check.CannotTell('the stand-in installation was not made: ' + done.stderr[-1500:])
        icons = json.loads(done.stdout.splitlines()[-1])
        program = computer.place / 'FreeVideo-engine/launcher/application' / back_check.sha(version.launcher) / 'FreeVideo.exe'
        if not program.is_file():
            program.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(version.launcher, program)
        usual = computer.icon(str(program))
        print('first of all', json.dumps(looked_into(usual)), flush=True)
        time.sleep(5)
        there = sorted(Path(computer.env['TMP']).glob('_MEI*'), key=lambda path: path.stat().st_ctime)[-1]
        kept, folder = work / 'kept/_MEI00000000', work / 'folder'
        shutil.copytree(there, kept)
        shutil.copytree(there, folder / '_internal')
        second = second_names(there, work / 'second')
        first_click.nothing_runs(computer)
        time.sleep(3)
        print('second names: %s; after FreeVideo ended its own folder is %s and %d of the second names still read as before' % (
            second, 'there' if there.exists() else 'gone', same_as(work / 'second', kept)), flush=True)
        shutil.copy2(made, folder / 'FreeVideo.exe')
        rows = files(kept)
        print('files: %d, %.0f MB; the program of the folder build: %.1f MB' % (len(rows), sum(path.stat().st_size for path in rows) / 1e6, made.stat().st_size / 1e6), flush=True)

        try:                # a program in a folder that appears is looked at more closely than one file that is known
            scan_windows_release.scan([folder / 'FreeVideo.exe'], work / 'scan/report.json')
        except Exception as error:
            bad.append('the protection of Windows on the program of the folder build: %s' % error)
        said = json.loads((work / 'scan/report.json').read_text(encoding='utf-8'))
        print('SCAN', json.dumps(said), *((work / 'scan' / name).read_text(encoding='utf-8', errors='replace')[-300:] for name in ('defender-scan-0.log',) if (work / 'scan' / name).is_file()), flush=True)

        def told():
            os.environ.update(dict(zip(TOLD, (str(program), str(kept), '0'))))
            try:
                usual()
            finally:
                for name in TOLD:
                    os.environ.pop(name, None)
        ways = dict(usual=usual, kept=told, folder=computer.icon(str(folder / 'FreeVideo.exe')))

        def by_turns(title):
            found = {name: [] for name in ways}
            print(title, first_click.aside(first_click.protection), flush=True)
            for turn in range(TURNS):
                order = list(ways)
                for name in order[turn % 3:] + order[:turn % 3]:
                    found[name].append(looked_into(ways[name]))
                    print('WHERE', title, name, turn, json.dumps(found[name][-1]), flush=True)
                    time.sleep(3)
                    first_click.nothing_runs(computer)
                    time.sleep(3)
            for name, seen in found.items():
                if any('window' not in row for row in seen):
                    bad.append('%s, %s: no window' % (title, name))
                keys = [key for key in (*STEPS, 'window') if any(key in row for row in seen)]
                print('MIDDLE', title, name, {key: statistics.median(row[key] for row in seen if key in row) for key in keys}, flush=True)
        by_turns('unprotected')
        scan_windows_release.enable_realtime()
        before = {row['id'] for row in scan_windows_release.threat_history()}
        by_turns('protected')
        new = [row for row in scan_windows_release.threat_history() if row['id'] not in before]
        if new or not (folder / 'FreeVideo.exe').is_file() or len(files(folder)) != len(rows) + 1:
            bad.append('protected: a file of the folder has gone or was reported: ' + json.dumps(new)[:600])
        for turn in range(3):
            began = time.monotonic()
            sizes = sum(path.stat().st_size for path in files(folder))
            looked = time.monotonic() - began
            for path in files(folder):
                hashlib.sha256(path.read_bytes()).digest()
            print('protected: every file looked at in %.2f s, read for its fingerprint in %.2f s (%.0f MB)' % (looked, time.monotonic() - began - looked, sizes / 1e6), flush=True)
        for turn in range(3):
            print('ANSWERS protected', turn, json.dumps(first_click.aside(answering, usual)), flush=True)
            computer.close()
            time.sleep(3)
        first_click.aside(spoiled, computer, folder, work)
        first_click.aside(pieces, computer, kept, program, work)
    finally:
        computer.close()
        for icon in icons:
            Path(icon).unlink(missing_ok=True)
    print('VERDICT:', 'READ' if not bad else 'RED ' + '; '.join(bad), flush=True)
    raise SystemExit(bool(bad))


if __name__ == '__main__':
    main()
