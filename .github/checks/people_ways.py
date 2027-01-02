"""What people do with the small program and the kept files: a name in Chinese with a space in it, a link, going back a version, uninstalling.

    python people_ways.py <new work folder> <folder of an earlier release> <folder of this version> <the small program>

One: everything lies below a folder named as such a person's own. The icon opens FreeVideo and keeps its files, opens it with them, is clicked
and a freevideo:// link is opened while it is open (the window that is there comes to the front: no second one, nothing unpacked), and opens it
with one click after a kept file was taken away. Then what uninstalling deletes is deleted: no kept file, no small program and no icon may stay.
Two: back_check.py with this version's small program in its place: the earlier release is installed, updated to this version, taken back, and
updated again; the downloaded file, the icon on the desktop and the one in the Start menu open the right one each time.
The installation is a stand-in without an engine. The last line is VERDICT."""
import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
NAME = '张 三'
UNINSTALL = '''
from freevideo_engine import uninstall, uninstall_run
print(json.dumps(uninstall_run.run(Path(sys.argv[4]), list(uninstall.KINDS)), default=str))'''


def programs(computer):
    import psutil
    found = set()
    for process in computer.launchers():
        try:
            if Path(process.exe()).name.lower() == 'freevideo.exe':
                found.add(process.pid)
        except (psutil.Error, OSError):
            pass
    return found


def one(work, folder, small):
    import back_check
    import first_click
    from freevideo_engine import link_scheme, start_program
    from kept_files import boxes_seen
    from start_seen import check, opening, picture
    version, place = back_check.Version(folder, work / 'files'), work / NAME
    place.mkdir()
    computer = back_check.Computer(place)
    os.environ.update({key: value for key, value in computer.env.items() if key.startswith(('FREEVIDEO_', 'TEMP', 'TMP', 'LOCALAPPDATA', 'QT_'))})
    home = computer.place / 'FreeVideo-engine/launcher'
    made = computer.code(version, back_check.INSTALL, version.update, computer.place, back_check.free_port())
    if made.returncode:
        raise back_check.CannotTell('the stand-in installation was not made: ' + made.stderr[-1500:])
    icons = json.loads(made.stdout.splitlines()[-1])
    name = back_check.sha(version.launcher)
    program, front = home / 'application' / name / 'FreeVideo.exe', home / 'application' / start_program.given()['sha256'] / 'FreeVideo.exe'
    for source, target in ((version.launcher, program), (small, front)):
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.is_file():
            shutil.copy2(source, target)
    check('the small program runs from such a folder', start_program.get(home) and start_program.front(program) == front, str(front))
    icon, kept, temporary = computer.icon(str(front)), home / 'opened' / name[:16], Path(computer.env['TMP'])
    unpacked = lambda: {path for path in temporary.glob('_MEI*') if path.is_dir()}

    def are_kept(seconds=200):
        end = time.monotonic() + seconds
        while not start_program.complete(kept) and time.monotonic() < end:
            time.sleep(.5)
        return start_program.complete(kept)
    try:
        said = opening(icon)
        check('the icon opens FreeVideo', said['own'] is not None, str(said))
        check('its files are kept', are_kept())
        first_click.nothing_runs(computer)
        before, said = unpacked(), opening(icon)
        check('the icon opens it with them', said['own'] is not None and unpacked() == before, str(said))
        picture(work, 'named')
        there, running, user = first_click.windows_now(), programs(computer), ctypes.windll.user32
        command = None
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, link_scheme.WINDOWS_KEY + r'\shell\open\command') as key:
                command = winreg.QueryValueEx(key, '')[0]
        except OSError:
            pass
        check('a link is opened by this FreeVideo', command is not None and NAME in command, str(command))
        for title, start in (('the icon', icon), ('a link', lambda: os.startfile('freevideo://plugin/nobody/nothing'))):
            for window in there:
                user.ShowWindow(window, 6)          # put away, as a person does
            time.sleep(1)
            try:
                start()
            except OSError as error:
                check('%s while it is open' % title, False, str(error))
                continue
            time.sleep(12)
            now, ahead = programs(computer), user.GetForegroundWindow()
            check('%s while it is open: the same window comes back, no second FreeVideo, nothing unpacked' % title,
                  first_click.windows_now() == there and now == running and unpacked() == before and not any(user.IsIconic(window) for window in there),
                  '%s, then %s; processes %s, then %s; in front: %s' % (there, first_click.windows_now(), running, now, ahead in there))
            picture(work, title.split()[-1] + ' while open')
        first_click.nothing_runs(computer)
        next((kept / '_MEI00000000').rglob('python312.dll')).unlink()
        came, boxes = boxes_seen(icon)
        check('a kept file was taken away: one click and FreeVideo is there, without a box', came is not None and not boxes, '%s s, boxes %s' % (came, boxes))
        check('and they are kept anew', are_kept())
        first_click.nothing_runs(computer)
        done = computer.code(version, back_check.FROZEN + UNINSTALL, computer.place / 'FreeVideo-engine')
        print('UNINSTALLED', done.returncode, done.stdout.strip()[-600:], done.stderr.strip()[-1200:], flush=True)
        left = [str(path.relative_to(home)) for part in ('opened', 'application') for path in (home / part).rglob('*') if path.is_file()]
        check('uninstalled: no kept file and no program stays', done.returncode == 0 and not left, '%d files, %s' % (len(left), left[:5]))
        check('uninstalled: no icon stays', not [path for path in icons if os.path.lexists(path)], str([path for path in icons if os.path.lexists(path)]))
        picture(work, 'uninstalled')
    finally:
        computer.close()
        for path in icons:          # the second part has icons of its own
            if os.path.lexists(path):
                os.remove(path)


def two(work, earlier, folder, small):
    import back_check
    from freevideo_engine import start_program
    from start_seen import check, picture
    opened, pointed = back_check.open_as, []

    class Computer(back_check.Computer):
        def code(self, version, code, *arguments):
            done = super().code(version, code, *arguments)
            if code is back_check.INSTALL and not done.returncode:          # as it is once this version brought it
                home = self.place / 'FreeVideo-engine/launcher'
                there = home / 'application' / start_program.given()['sha256'] / start_program.EXE
                there.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(small, there)
                start_program._note(home, 'ok')
            return done

    def open_as(computer, versions, start, how, wanted, stay=lambda: None):
        good = opened(computer, versions, start, how, wanted, stay)
        if how.startswith('after the update, '):
            pointed.append(how)
        if how == 'updated again, the downloaded file':
            for path in computer.icons:
                opened(computer, versions, computer.icon(path), 'updated again, ' + Path(path).parent.name, wanted)
        ask = '$s = New-Object -ComObject WScript.Shell; foreach ($p in $args) { $s.CreateShortcut($p).TargetPath }'
        said = subprocess.run(['powershell.exe', '-NoProfile', '-Command', '& {' + ask + '} ' + ' '.join("'%s'" % path for path in computer.icons)], capture_output=True, text=True)
        print('NOTE', how, '- the icons start', [Path(line).parent.name[:12] for line in said.stdout.splitlines() if line], flush=True)
        return good
    back_check.Computer, back_check.open_as = Computer, open_as
    sys.argv[1:] = ['whole', str(work / 'back'), str(earlier), str(folder)]
    check('updated, taken back and updated again, every way opens the right version', back_check.main() == 0 and bool(pointed))
    picture(work, 'back')


def main():
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise SystemExit('this installs, uninstalls and changes the icons of the desktop: it runs only on a computer of GitHub that is thrown away afterwards')
    import back_check
    import start_seen
    work, earlier, folder, small = (Path(value).resolve() for value in sys.argv[1:5])
    work.mkdir(parents=True)
    before = dict(os.environ)
    for part in (lambda: one(work, folder, small), lambda: two(work, earlier, folder, small)):
        try:
            part()
        except (back_check.CannotTell, OSError, subprocess.SubprocessError, StopIteration) as error:
            start_seen.check('it went on to its end', False, repr(error)[-2000:])
        os.environ.clear()
        os.environ.update(before)
    print('VERDICT:', 'RED ' + '; '.join(start_seen.bad) if start_seen.bad else 'GREEN')
    return bool(start_seen.bad)


if __name__ == '__main__':
    sys.exit(main())
