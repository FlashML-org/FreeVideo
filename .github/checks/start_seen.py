"""FreeVideo's icon with the small program behind it, on a real desktop. (Windows)

    python start_seen.py <new work folder> <folder of a release: FreeVideo.exe and update-windows.json> <the small program>

The release is the published one and is not changed. Its icon is opened as Explorer does it: FreeVideo.exe itself, then the small
program. Each time: seconds to the small window and to FreeVideo's own, and whether the small one has gone. Then: two double clicks, a
click while it is open, and no FreeVideo.exe at all. Last the real icons, written by this source, and the small program taken away as a protection program does it: between two openings and
while FreeVideo is open. The Start menu has to open FreeVideo each time, and the desktop's icon as soon as FreeVideo looked at it.
A picture of each, and what the protection that comes with Windows says of the small program. In the end that protection is turned on, as
it is on a person's computer, and both ways are opened by turns, with where the seconds go."""
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import threading
import time
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import back_check
import first_click

from freevideo_engine import desktop_shortcut, start_program, version_cleanup
from scripts import scan_windows_release

LONGEST, bad = 90, []


def small_windows():
    import ctypes
    from ctypes import wintypes
    user, found = ctypes.WinDLL('user32'), []
    user.FindWindowExW.restype, user.FindWindowExW.argtypes = wintypes.HWND, [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    at = None
    while True:
        at = user.FindWindowExW(None, at, 'FreeVideoStart', None)
        if not at:
            return found
        if user.IsWindowVisible(at):
            found.append(at)


def picture(work, name):
    from PIL import ImageGrab
    (work / 'pictures').mkdir(exist_ok=True)
    first_click.aside(lambda: ImageGrab.grab().save(work / 'pictures' / (name + '.png')))


def check(text, good, said=''):
    print('PASS' if good else 'FAIL', text, said, flush=True)
    if not good:
        bad.append(text)


def opening(click, work=None, name='', until=LONGEST):
    """{small, own, both, gone}: seconds to the small window and to FreeVideo's own, and how long the small one stayed after that."""
    began, row = time.monotonic(), dict(small=None, own=None, gone=None)
    click()
    while time.monotonic() - began < until:
        now = time.monotonic() - began
        small, own = small_windows(), first_click.windows_now()
        if small and row['small'] is None:
            row['small'] = round(now, 2)
            if name:
                time.sleep(.3)
                picture(work, name)
        if own and row['own'] is None:
            row['own'] = round(now, 2)
        if row['own'] is not None and not small:
            row['gone'] = round(now - row['own'], 2)
            break
        if row['own'] is not None and now - row['own'] > 10:
            break
        time.sleep(.01)
    return row


def taken_away(computer, work, home, program, front, small, icons):
    engine = home.parent

    def write():
        """The icons as FreeVideo writes them each time it opens: {desktop, menu}, and what each starts."""
        with mock.patch.object(desktop_shortcut, 'launcher_target', return_value=(program, [], program)):
            made = desktop_shortcut.create(engine, Path(__file__).resolve().parents[2])
        links = dict(desktop=made['path'], menu=made['start_menu']['path'])
        icons.extend(link for link in links.values() if link not in icons)
        return links

    def starts(link):
        return Path(desktop_shortcut.read_link_targets([link])[link])

    def picture_of(link, new=''):
        """The picture a shortcut has, as Windows itself says it; with `new` it is given that one first."""
        ask = ("$link = (New-Object -ComObject WScript.Shell).CreateShortcut($env:ASKED_LINK); "
               "if ($env:NEW_PICTURE) { $link.IconLocation = $env:NEW_PICTURE; $link.Save() }; $link.IconLocation")
        said = subprocess.run(['powershell.exe', '-NoProfile', '-Command', ask], env=dict(os.environ, ASKED_LINK=str(link), NEW_PICTURE=new),
                              capture_output=True, text=True, timeout=60)
        return said.stdout.strip().lower()

    def opens(link, name):
        row = opening(computer.icon(link))
        check(name, row['own'] is not None, str(row))
        picture(work, name.replace(' ', '-').replace(':', ''))
        return row

    def closed():
        first_click.nothing_runs(computer)
        time.sleep(3)
    first_click.nothing_runs(computer)
    links = write()
    check('the desktop starts the small program, the Start menu FreeVideo.exe itself', (starts(links['desktop']), starts(links['menu'])) == (front, program), str({key: str(starts(link)) for key, link in links.items()}))
    # As Windows does when a person pins the desktop's icon: a copy of it, in the folder of the pinned ones.
    pinned = Path(os.environ['APPDATA']) / 'Microsoft/Internet Explorer/Quick Launch/User Pinned/TaskBar/My films.lnk'
    pinned.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(links['desktop'], pinned)
    icons.append(str(pinned))
    painted = pinned.with_name('FreeVideo with my picture.lnk')
    shutil.copy2(links['desktop'], painted)
    icons.append(str(painted))
    own_picture = picture_of(painted, r'%SystemRoot%\System32\shell32.dll,3')
    check('a pinned copy is given another picture', 'shell32.dll' in own_picture, own_picture)
    other = pinned.with_name('FreeVideo of another folder.lnk')
    elsewhere = work / 'another folder/FreeVideo.exe'
    elsewhere.parent.mkdir(exist_ok=True)
    shutil.copy2(small, elsewhere)
    desktop_shortcut.write_link(other, elsewhere, ['--mine'], elsewhere.parent, elsewhere)
    icons.append(str(other))
    untouched = other.read_bytes()
    opens(links['desktop'], 'real icon: it opens')
    closed()
    opens(str(pinned), 'pinned copy: it opens')
    closed()
    opens(links['menu'], 'real Start menu entry: it opens')
    closed()

    front.unlink()
    try:
        row = opening(computer.icon(links['desktop']), until=15)
        print('NOTE taken away while FreeVideo was closed, and the desktop icon clicked first:', row, flush=True)
    except OSError as error:
        print('NOTE taken away while FreeVideo was closed, and the desktop icon clicked first: Windows says', error, flush=True)
    picture(work, 'taken-away-desktop-icon')
    closed()
    opens(links['menu'], 'taken away: the Start menu opens FreeVideo')
    links = write()         # what that opening does before its window, and then beside it
    check('taken away: the desktop icon starts FreeVideo.exe itself again', starts(links['desktop']) == program, str(starts(links['desktop'])))
    check('and so does the pinned copy', start_program.mend(home, program, write) and starts(str(pinned)) == program, str(starts(str(pinned))))
    check('its picture is the one of FreeVideo.exe', str(program).lower() in picture_of(pinned), picture_of(pinned))
    check('one with a picture of its own starts it too and keeps the picture', starts(str(painted)) == program and picture_of(painted) == own_picture, picture_of(painted))
    check('a shortcut to another program is not touched', other.read_bytes() == untouched)
    with mock.patch.object(start_program, '_fetched', side_effect=AssertionError('brought again')):
        check('it is not brought again', not start_program.get(home))
    closed()
    opens(links['desktop'], 'taken away: the desktop icon opens FreeVideo')
    closed()
    opens(str(pinned), 'taken away: the pinned copy opens FreeVideo')
    closed()

    (home / start_program.HOME / start_program.TRIED).unlink()
    shutil.copy2(small, front)
    check('once more: it may run', start_program.get(home))
    kept = version_cleanup.with_programs([program])
    check('cleaning up leaves it while it waits for the icon', front in [Path(path) for path in kept], str(kept))
    links = write()
    shutil.copy2(links['desktop'], pinned)
    shutil.copytree(front.parent, work / 'its folder')
    shutil.rmtree(front.parent)
    check('gone with its folder: noticed', start_program.missing(home))
    check('gone with its folder: every icon starts FreeVideo.exe itself', start_program.mend(home, program, write)
          and starts(links['desktop']) == starts(str(pinned)) == program, str(starts(str(pinned))))
    shutil.copytree(work / 'its folder', front.parent)
    check('brought again after that: it may run', start_program.get(home))
    links = write()
    shutil.copy2(links['desktop'], pinned)
    opens(links['desktop'], 'once more: the icon opens FreeVideo')
    written = threading.Event()
    watching = threading.Thread(target=start_program.watch, args=(home, program, lambda: (write(), written.set()), lambda seconds: time.sleep(1)), daemon=True)
    watching.start()
    time.sleep(3)
    check('as long as it is there nothing is written', not written.is_set())
    front.rename(work / 'taken.exe')        # a program that runs cannot be deleted, it can be moved
    check('taken away while FreeVideo is open: the icon is written at once', written.wait(20) and starts(links['desktop']) == program, str(starts(links['desktop'])))
    watching.join(20)
    check('the pinned copy too, and then the look ends', starts(str(pinned)) == program and not watching.is_alive(), str(starts(str(pinned))))
    import psutil
    for process in psutil.process_iter(['exe']):
        if process.info['exe'] and Path(process.info['exe']).parent in (front.parent, work):
            process.kill()
    time.sleep(3)
    check('and FreeVideo stays open when the small program is ended', bool(first_click.windows_now()))
    closed()
    opens(links['desktop'], 'after that: the desktop icon opens FreeVideo')
    closed()
    opens(str(pinned), 'after that: the pinned copy opens FreeVideo')
    closed()


def protection_says(work, small, expected):
    """What Microsoft Defender says of the file compiled here: asked as for a release, with signatures of these days. A scan that did not
    take place is not a good answer.

    These computers leave out their whole drives. A custom scan with -DisableRemediation looks there all the same ("File exclusions are
    ignored": Microsoft, command-line arguments of Defender Antivirus). So that this need not be believed, the harmless file every such
    program knows as a test lies beside it, and has to be found first."""
    known = work / 'known.txt'
    known.write_bytes(b'X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR' + b'-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*')

    def asked(path, name):
        for turn in range(4):       # the protection of a computer that was just made may not be there yet, or not get its update
            report = work / (name + ('-%d' % turn if turn else '')) / 'report.json'
            try:
                scan_windows_release.scan([path], report)
            except Exception as error:
                print('SCAN', name, error, flush=True)
            said = json.loads(report.read_text(encoding='utf-8'))
            if said['status'] != 'error' or 'exit_code' in said['files'][0]:
                break
            updated = report.parent / 'defender-update.log'
            print('NOTE the protection of this computer did not scan:', updated.read_text(encoding='utf-8', errors='replace').replace('\0', '')[-400:] if updated.is_file() else said.get('error'), flush=True)
            subprocess.run(['powershell.exe', '-NoProfile', '-Command', 'Start-Service WinDefend'], capture_output=True)
            time.sleep(30)
        log = report.parent / 'defender-scan-0.log'
        words = ' '.join(log.read_text(encoding='utf-8', errors='replace').replace('\0', '').split()) if log.is_file() else ''
        print('SCAN', name, json.dumps(said), words[-400:], flush=True)
        return said, words
    said, words = asked(known, 'scan-known')
    check('the protection of Windows finds the test file here', said['files'][0].get('exit_code') == 2 and 'EICAR' in words.upper(), words[-200:])
    known.unlink()
    there = small.is_file() and back_check.sha(small) == expected
    check('the small program is there to be looked at, the very one', there)
    said, words = asked(small, 'scan-small')
    check('the protection of Windows says that it found nothing', there and said['status'] == 'clean' and said['files'][0]['sha256'] == expected
          and 'found no threats' in words, words[-200:])


STEPS = ('python312.dll', 'qt6core.dll', 'qt6gui.dll', 'qt6qml.dll', 'qt6quick.dll', 'qt6quickcontrols2.dll')


def looked_into(click, program):
    """One opening, with where its seconds go: the first process (it unpacks), the second one (it is FreeVideo), when that has its
    libraries, FreeVideo's own window, and how long processor and disk were at work for both until then."""
    import psutil
    began, clock, row, runs = time.time(), time.monotonic(), {}, []
    click()
    while time.monotonic() - clock < LONGEST:
        if len(runs) < 2:
            for process in psutil.process_iter(['exe', 'create_time']):
                if process.info['exe'] and os.path.normcase(process.info['exe']) == os.path.normcase(program) and process not in runs:
                    runs.append(process)
            runs.sort(key=lambda process: process.create_time())
            row.update({'process %d' % number: round(process.create_time() - began, 2) for number, process in enumerate(runs, 1)})
        elif 'qt6quickcontrols2.dll' not in row:
            try:
                have = {Path(one.path).name.lower() for one in runs[1].memory_maps()}
            except (psutil.Error, OSError):
                have = set()
            for name in STEPS:
                if name in have:
                    row.setdefault(name, round(time.monotonic() - clock, 2))
        if first_click.windows_now():
            row['window'] = round(time.monotonic() - clock, 2)
            for process, name in zip(runs, ('first', 'second')):
                try:
                    used, moved = process.cpu_times(), process.io_counters()
                    row[name + ': processor s'], row[name + ': read, written MB'] = round(used.user + used.system, 2), (moved.read_bytes >> 20, moved.write_bytes >> 20)
                except (psutil.Error, OSError):
                    pass
            break
        time.sleep(.03)
    return row


def protected(computer, work, home, program, front, small):
    """The same with the protection of Windows turned on and nothing left out, as a person has it."""
    try:
        scan_windows_release.enable_realtime()
        before = {row['id'] for row in scan_windows_release.threat_history()}
    except Exception as error:
        print('NOTE the protection could not be turned on here:', error, flush=True)
        return check('the protection of Windows is on for the last openings', False)
    print(first_click.aside(first_click.protection), flush=True)
    (home / start_program.HOME / start_program.TRIED).unlink(missing_ok=True)
    front.parent.mkdir(exist_ok=True)
    front.unlink(missing_ok=True)
    shutil.copy2(small, front)
    began = time.monotonic()
    check('protected: it may run', start_program.get(home) and start_program.front(program) == front, '%.1f s' % (time.monotonic() - began))
    ways, found = dict(itself=computer.icon(str(program)), small=computer.icon(str(front))), dict(itself=[], small=[])
    for turn in range(5):
        for name in ('itself', 'small') if turn % 2 == 0 else ('small', 'itself'):
            found[name].append(looked_into(ways[name], program))
            print('WHERE', name, turn, json.dumps(found[name][-1]), flush=True)
            time.sleep(3)
            first_click.nothing_runs(computer)
            time.sleep(3)
    for name, rows in found.items():
        print('MIDDLE protected', name, {key: statistics.median(row[key] for row in rows if key in row) for key in rows[-1] if not isinstance(rows[-1][key], tuple)}, flush=True)
    row = opening(ways['small'])
    first_click.nothing_runs(computer)
    check('protected: the small window within half a second, then FreeVideo', row['small'] is not None and row['small'] <= .5 and row['own'] is not None, str(row))
    new = [row for row in scan_windows_release.threat_history() if row['id'] not in before]
    check('protected: the small program is still there and nothing was reported', front.is_file() and back_check.sha(front) == back_check.sha(small) and not new, str(new)[:600])


def main():
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise SystemExit('this puts icons on the desktop and ends programs: it runs only on a computer of GitHub that is thrown away afterwards')
    work, folder, small = (Path(value).resolve() for value in sys.argv[1:4])
    work.mkdir(parents=True)
    print(first_click.aside(first_click.protection), '; processors:', os.cpu_count(), flush=True)
    version, place = back_check.Version(folder, work), work / 'computer'
    place.mkdir()
    computer, icons, rows = back_check.Computer(place), [], dict(itself=[], small=[])
    os.environ.update({key: value for key, value in computer.env.items() if key.startswith(('FREEVIDEO_', 'TEMP', 'TMP', 'LOCALAPPDATA', 'QT_'))})
    home = computer.place / 'FreeVideo-engine/launcher'
    try:
        made = computer.code(version, back_check.INSTALL, version.update, computer.place, back_check.free_port())
        if made.returncode:
            raise back_check.CannotTell('the stand-in installation was not made: ' + made.stderr[-1500:])
        icons = json.loads(made.stdout.splitlines()[-1])
        program = home / 'application' / back_check.sha(version.launcher) / 'FreeVideo.exe'
        if not program.is_file():
            program.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(version.launcher, program)
        row = start_program.given()
        print('NOTE the small program compiled here is', 'the one this source takes' if back_check.sha(small) == row['sha256'] else 'another one than this source takes:', back_check.sha(small), flush=True)
        row = dict(row, sha256=back_check.sha(small), bytes=small.stat().st_size)
        (work / 'note.json').write_text(json.dumps(row), encoding='utf-8')
        start_program.NOTE = work / 'note.json'
        front = home / 'application' / row['sha256'] / 'FreeVideo.exe'
        front.parent.mkdir(parents=True)
        shutil.copy2(small, front)
        check('nobody tried it yet: the icon starts FreeVideo.exe itself', start_program.front(program) == program)
        began = time.monotonic()
        check('asked whether it may run it ends at once and shows nothing', start_program.get(home) and not small_windows(), '%.1f s' % (time.monotonic() - began))
        check('the icon starts it', start_program.front(program) == front)
        itself, icon = computer.icon(str(program)), computer.icon(str(front))

        def round_of(name, click, times):
            for turn in range(times):
                rows[name].append(opening(click, work, '%s-%d' % (name, turn) if name != 'itself' and not turn else ''))
                print(name, turn, rows[name][-1], flush=True)
                time.sleep(3)
                if not rows[name][-1]['own']:
                    picture(work, '%s-%d-none' % (name, turn))
                first_click.nothing_runs(computer)
                time.sleep(3)
        round_of('itself', itself, 4)
        round_of('small', icon, 4)
        check('the small window within half a second, each time', all(one['small'] is not None and one['small'] <= .5 for one in rows['small']))
        check('then FreeVideo, and the small one goes', all(one['own'] is not None and one['gone'] is not None for one in rows['small']))

        icon(), time.sleep(.4), icon()
        opening(lambda: None)
        time.sleep(8)
        check('two double clicks: one window', len(set(first_click.windows_now().values())) == 1 and not small_windows(), str(first_click.windows_now()))
        before = first_click.windows_now()
        icon()
        time.sleep(8)
        check('a click while it is open: the same window', set(first_click.windows_now().values()) == set(before.values()) and not small_windows(), str(first_click.windows_now()))
        picture(work, 'clicked-while-open')
        first_click.nothing_runs(computer)

        program.rename(work / 'FreeVideo.exe')
        icon()
        time.sleep(4)
        check('no FreeVideo.exe: the small window says so', len(small_windows()) == 1 and not first_click.windows_now())
        picture(work, 'no-program')
        (work / 'FreeVideo.exe').rename(program)
        first_click.nothing_runs(computer)
        alone = work / 'Downloads' / 'FreeVideo-start.exe'
        alone.parent.mkdir()
        shutil.copyfile(small, alone)
        one = subprocess.Popen([str(alone)], env=dict(computer.env), cwd=alone.parent)
        time.sleep(4)
        check('downloaded by hand and opened: the small window says what to download', len(small_windows()) == 1 and not first_click.windows_now())
        picture(work, 'downloaded-by-hand')
        one.kill()
        one.wait(20)
        taken_away(computer, work, home, program, front, small, icons)
        protection_says(work, small, row['sha256'])
        protected(computer, work, home, program, front, small)
    finally:
        computer.close()
        for path in icons:
            Path(path).unlink(missing_ok=True)
    for name, found in rows.items():
        for what in ('small', 'own'):
            seen = [one[what] for one in found if one[what] is not None]
            print('MIDDLE', name, what, statistics.median(seen) if seen else None, 's of', [one[what] for one in found], flush=True)
    print('VERDICT:', 'GREEN' if not bad else 'RED ' + '; '.join(bad), flush=True)
    raise SystemExit(bool(bad))


if __name__ == '__main__':
    main()
