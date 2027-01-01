"""Windows does not let FreeVideo put its icon on the desktop: what the launcher says and does, and what its cleanup keeps (Windows).

    python desktop_refused.py <refused|protected|older|held|read|copies> <en|zh> <new work folder> <earlier> <newer>

earlier, newer: folders as for back_check.py. refused, protected and copies use newer alone.

  refused    the desktop takes no new file (a deny entry in its permissions, which gives the same error 0x80070005). newer opens: one
             line says that the icon was not added and that FreeVideo is in the Start menu, and it is. The desktop is allowed again and the
             Start menu opens newer: nothing is said, and the desktop was not even tried. Refused again, "Create desktop shortcut" is
             pressed: Windows blocked it, and Windows Security is offered. Allowed, pressed again: the icon is there, opens newer, and
             the line is gone. Last, the key to Windows Security is pressed: a picture and a NOTE.
  protected  the same with the real "Controlled folder access" of Windows in place of the deny entry.
  older      an icon of earlier is there when the desktop is refused. newer came as an update and opens: nothing is said, the icon stays.
             What that icon opens is told as a NOTE, not judged.
  held       an icon of earlier is there and another program has it open so that nobody else may read it. newer opens: nothing is said,
             nothing is added to the desktop; the program lets go, and the next start puts newer behind the icon.
  read       the same, with a program that lets others read the icon.
  copies     what is left of old launchers in launcher/application, with the desktop refused and only the Start menu entry there. An icon
             that cannot be read: nothing is removed. It can be read: the copy it starts stays, a copy nothing starts goes, and the
             one behind the Start menu stays.

Needs: a Windows runner that is thrown away, with a desktop, and an administrator (the deny entry and the protection); clicks.py,
dialog.ps1, back_check.py, ok_bad.py and card.ps1 beside this file; PyInstaller and psutil; the packages. No graphics card, no models.
Downloads: none. Limits: 300 s for each start; usually 5 to 10 minutes a case, give each 30.
Can not show: which page Windows Security opens and how a person allows FreeVideo there (a picture is made, and "allowed" is done by
this script); the history of the protection; the cleanup as the launcher starts it, which waits until FreeVideo itself is open: `copies`
calls the same function of newer's code, on real folders, icons and permissions, with small stand-ins for the old launchers.
"protected" ends as CANNOT TELL where Windows trusts the launcher or this Python and lets it write all the same.

Every step ends in a line OK or BAD; a picture is made of each window (<work folder>/screens). The last line is VERDICT: PASS, FAIL or
CANNOT TELL; the exit code is 0 for PASS alone."""
import ctypes
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from back_check import FROZEN, ICON, CannotTell, Version, sha, take
from clicks import HERE, Red, new_folder, throwaway
from ok_bad import Walker, ended

CASES = ('refused', 'protected', 'older', 'held', 'read', 'copies')
# The launcher's plain lines are not told to UI Automation, its keys are. So a line is known by the keys that come with it, close below the
# key of the installation: each has Close, the one for a blocked icon also Windows Security, the one for the folder also Open folder.
SAY = dict(make='Create desktop shortcut', again='Create desktop shortcut again',
           menu='The desktop icon was not added. You can open FreeVideo from the Start menu.',
           folder='The desktop icon was not added. You can open FreeVideo from its install folder.',
           blocked='Windows blocked the icon. Allow FreeVideo in Controlled folder access and retry.',
           retry='The desktop icon was not added. Try again.', security='Open Windows Security', open='Open folder', close='Close')
LINES = ('menu', 'folder', 'blocked', 'retry')
UNDER = (*LINES, 'security', 'open', 'close')
FOLDERS = FROZEN + '''
from freevideo_engine import desktop_shortcut as d
print(json.dumps([str(d.desktop_directory()), str(d.start_menu_directory())]))'''
LINK = FROZEN + '''
from freevideo_engine import desktop_shortcut as d
d.write_link(Path(sys.argv[4]), Path(sys.argv[5]), [], Path(sys.argv[5]).parent, Path(sys.argv[5]))'''
CLEAN = FROZEN + '''
manifest, program = sys.argv[4:6]
from freevideo_engine import version_cleanup
from freevideo_engine.launcher_settings import Store
at = Store(home).read()['installation']
done = version_cleanup.run(launcher_root=Path(home), launcher_source=runs, launcher_build=build(manifest), running=[program],
                           engine=at['engine'], comfy_root=at['root'], engine_source=at['source'], server_source=at['source'])
print(json.dumps(dict(removed=done['removed'], kept=done['kept'], error=done.get('error'))))'''


def run(*command):
    done = subprocess.run(list(map(str, command)), stdin=subprocess.DEVNULL, capture_output=True, text=True, errors='replace', timeout=120)
    return done.returncode, (done.stdout + done.stderr).strip()


def powershell(command):
    env = {key: value for key, value in os.environ.items() if key.upper() != 'PSMODULEPATH'}
    program = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    done = subprocess.run([str(program), '-NoProfile', '-NonInteractive', '-Command', "$ErrorActionPreference='Stop'; " + command], env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, errors='replace', timeout=120)
    return done.returncode, (done.stdout + done.stderr).strip()


def quoted(path):
    return "'" + str(path).replace("'", "''") + "'"


class Refusal:
    """The desktop takes no new file while this is on. Always taken back at the end."""

    def __init__(self, desktop, real):
        self.desktop, self.real, self.is_on, self.undo = desktop, real, False, []
        self.who = '%s\\%s' % (os.environ.get('USERDOMAIN') or os.environ['COMPUTERNAME'], getpass.getuser())

    def refuses(self):
        trial = self.desktop / 'a file of this check.txt'
        try:
            trial.write_bytes(b'x')
        except PermissionError:
            return True
        trial.unlink()
        return False

    def wait(self, wanted):
        end = time.monotonic() + 60
        while self.refuses() is not wanted:
            if time.monotonic() > end:
                raise CannotTell('the desktop %s a new file, 60 s after that was changed' % ('still takes' if wanted else 'still refuses'))
            time.sleep(2)
        self.is_on = wanted

    def prepare(self):
        """The protection works only while Defender watches files, which build machines often have off."""
        names = {'0': 'Disabled', '1': 'Enabled', '2': 'AuditMode'}
        code, before = powershell('(Get-MpPreference).EnableControlledFolderAccess')
        if code or before not in names:
            raise CannotTell('the protection cannot be read here: ' + before[-300:])
        code, off = powershell('(Get-MpPreference).DisableRealtimeMonitoring')
        if code or off not in ('True', 'False'):
            raise CannotTell('Defender cannot be asked here: ' + off[-300:])
        if off == 'True':
            self.undo.append('Set-MpPreference -DisableRealtimeMonitoring $true')
            powershell('Set-MpPreference -DisableRealtimeMonitoring $false')
        self.undo.append('Remove-MpPreference -ControlledFolderAccessProtectedFolders %s; Set-MpPreference -EnableControlledFolderAccess %s' % (quoted(self.desktop), names[before]))

    def on(self):
        if self.real:
            if not self.undo:
                self.prepare()
            code, said = powershell('Set-MpPreference -EnableControlledFolderAccess Enabled; Add-MpPreference -ControlledFolderAccessProtectedFolders ' + quoted(self.desktop))
        else:
            code, said = run('icacls', self.desktop, '/deny', self.who + ':(WD)')
        if code:
            raise CannotTell('the desktop could not be closed: ' + said[-400:])
        self.wait(True)

    def off(self):
        if self.real:
            code, said = powershell('Set-MpPreference -EnableControlledFolderAccess Disabled')
        else:
            code, said = run('icacls', self.desktop, '/remove:d', self.who)
        if code:
            raise CannotTell('the desktop could not be opened again: ' + said[-400:])
        self.wait(False)

    def end(self):
        try:
            if self.is_on:
                self.off()
        finally:
            for command in reversed(self.undo):
                print('   put back:', *powershell(command), flush=True)


class Desk(Walker):
    def begin(self, version, real=False):
        """The two folders as the launcher finds them, and this version's own words in the person's language."""
        done = self.code(version, FOLDERS)
        if done.returncode:
            raise CannotTell('the desktop was not found: ' + done.stderr[-800:])
        self.desktop, self.menu = map(Path, json.loads(done.stdout.splitlines()[-1]))
        # Of every page of the window: a later version may keep its lines in another file than Main.qml.
        pages = sorted((version.bundle / 'engine-source/freevideo_engine/launcher').glob('*.qml'))
        page = '\n'.join(path.read_text(encoding='utf-8') for path in pages)
        self.say = {}
        for name, words in SAY.items():
            found = re.search(r't\("%s", "((?:[^"\\]|\\.)*)"\)' % re.escape(words), page)
            if not found:
                raise CannotTell('%s has no such words: %s' % (version.name, words))
            self.say[name] = json.loads('"%s"' % found[1]) if self.language == 'zh' else words
        self.receipt = self.place / 'FreeVideo-engine/launcher/desktop-shortcut.json'
        self.refusal = Refusal(self.desktop, real)
        if self.refusal.refuses():
            raise CannotTell('the desktop refuses a new file before anything was changed')
        self.first = self.links()
        if any('freevideo' in name.lower() for name in self.first):
            raise CannotTell('there is an icon of FreeVideo already: %s' % self.first)

    def must(self, how, good, *facts):
        if not self.check(how, good, *facts):
            raise Red(how)

    def links(self):
        return sorted(path.name for path in self.desktop.glob('*.lnk'))

    def added(self):
        return [name for name in self.links() if name not in self.first]

    def record(self):
        try:
            return json.loads(self.receipt.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}

    def record_once(self, good, seconds=90):
        """The launcher's record once it is as asked; as it is after so many seconds otherwise."""
        end = time.monotonic() + seconds
        while not good(row := self.record()) and time.monotonic() < end:
            time.sleep(1)
        return row

    def forget(self):
        """The computer as before FreeVideo ever made an icon: icons and record are moved into the work folder."""
        aside = self.work / 'aside'
        aside.mkdir()
        rows = [Path(path) for path in self.icons]
        for number, path in enumerate([*rows, self.receipt]):
            if not path.is_file():
                raise CannotTell('%s is not there after the installation' % path.name)
            (aside / ('%d %s' % (number, path.name))).write_bytes(path.read_bytes())
            path.unlink()
        if self.added():
            raise CannotTell('icons are left on the desktop: %s' % self.added())

    def page(self, how, file, press=''):
        """What can be seen of the launcher's words, after it was scrolled to the card of the installation; then the key is pressed."""
        path = self.screen(how)
        out, words = self.logs / ('card %02d.json' % self.step), self.logs / ('card words %02d.json' % self.step)
        words.write_text(json.dumps(dict(until=[self.say['make'], self.say['again']], under=[self.say[name] for name in UNDER], names=list(self.say.values()), press=self.say[press] if press else ''), ensure_ascii=False), encoding='utf-8')
        env = {key: value for key, value in os.environ.items() if key.upper() not in ('PSMODULEPATH', 'FREEVIDEO_LAUNCHER_HOME')}
        program = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        done = subprocess.run([str(program), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(HERE / 'card.ps1'), '-Exe', str(file),
                               '-Words', str(words), '-Picture', str(path), '-Result', str(out)], env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=240)
        try:
            row = json.loads(out.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            row = dict(why='card.ps1 left no answer: ' + (done.stderr or done.stdout).decode('utf-8', 'replace')[-600:])
        if done.returncode or row.get('done') is not True:
            raise CannotTell('%s: the page was not read: %s' % (how, row))
        back = {words: name for name, words in self.say.items()}
        seen = {back[words] for words in row['seen'] if words in back}
        if not seen & {'make', 'again'}:
            raise CannotTell('%s: the card of the installation and its key are not in sight: %s' % (how, row))
        print('   %s: in sight %s, there but hidden %s' % (how, sorted(seen), sorted(back.get(words, words) for words in row['hidden'])), flush=True)
        return seen

    @staticmethod
    def line(seen):
        """Which line about the icon is there, by its words where they can be read, else by its keys."""
        words = seen & set(LINES)
        if len(words) == 1:
            return words.pop()
        if words or 'close' not in seen:
            return 'several' if words else None
        return 'blocked' if 'security' in seen else 'folder' if 'open' in seen else 'menu'

    def lines(self, how, file, wanted, seconds=30):
        """Exactly the wanted one of the launcher's lines about the icon is on the page, or none."""
        end = time.monotonic() + seconds
        while True:
            seen = self.page(how, file)
            now = self.line(seen)
            if now == wanted or time.monotonic() > end:
                break
            time.sleep(3)
        self.check('%s: the page says %s' % (how, '"%s"' % self.say[wanted] if wanted else 'nothing about the icon'), now == wanted, now, sorted(seen))
        if wanted == 'menu' and not seen & set(LINES):
            print('   NOTE its words are not read, only that there is one line, without a key to Windows Security or to a folder: see the picture', flush=True)
        return seen

    def desktop_as_seen(self, how):
        """For a person to look at, never judged: the bare desktop, and the names Explorer shows on it. No launcher of ours is open then.
        The windows of others (the browser) are put away first in one way, then in the other: one of the two pictures shows the icons."""
        shell = '$s = New-Object -ComObject Shell.Application; '
        for number, code in enumerate(('$s.MinimizeAll(); Start-Sleep 3; $s.NameSpace(0).Items() | ForEach-Object { $_.Name }', '$s.ToggleDesktop(); Start-Sleep 3'), 1):
            try:
                program = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
                env = {key: value for key, value in os.environ.items() if key.upper() != 'PSMODULEPATH'}
                done = subprocess.run([str(program), '-NoProfile', '-NonInteractive', '-Command', shell + code], env=env, stdin=subprocess.DEVNULL,
                                      capture_output=True, text=True, errors='replace', timeout=60)
                if number == 1:
                    print('   NOTE %s, Explorer shows on the desktop: %s' % (how, done.stdout.split('\n') if done.stdout.strip() else done.stderr[-300:]), flush=True)
            except (OSError, KeyError, subprocess.SubprocessError) as error:
                print('   NOTE %s: the windows were not put away: %r' % (how, error), flush=True)
            self.picture('%s, the desktop %d' % (how, number))

    def names(self, version, *paths):
        """The program each icon starts, read by Windows."""
        done = self.code(version, ICON, *paths)
        if done.returncode or not done.stdout.strip():
            raise CannotTell('the icons were not read: ' + done.stderr[-800:])
        return json.loads(done.stdout.splitlines()[-1])

    def in_menu(self, how, version):
        path = Path((self.record().get('start_menu') or {}).get('path') or self.menu / 'FreeVideo.lnk')
        target = self.names(version, path).get(str(path)) if path.is_file() else None
        self.must('%s: the Start menu has FreeVideo, and it starts %s' % (how, version.name), bool(target) and Path(target).is_file() and sha(target) == version.sha, path, target)
        return path, Path(target)


def refused_first(person, newest):
    """newer opens for the first time on a computer whose desktop takes no new file."""
    person.install(newest, person.download(newest, 'FreeVideo.exe'))
    person.forget()
    person.refusal.on()
    person.click(newest.runs)
    person.runs('1 opened, the desktop refused', newest, newest.runs)
    row = person.record_once(lambda row: row.get('desktop_failed'))
    if person.refusal.real and not row.get('desktop_failed') and person.added():
        raise CannotTell('Windows let the launcher write to the protected desktop: %s' % person.added())
    person.must('1 opened, the desktop refused: the record says that Windows denied it', row.get('desktop_failed') == 'denied', row)
    person.check('1 opened, the desktop refused: nothing is left on the desktop', not person.added(), person.added())
    return person.in_menu('1 opened, the desktop refused', newest)


def refused(person, first, newest):
    link, program = refused_first(person, newest)
    person.lines('1 the page', newest.runs, 'menu')
    person.close()

    # Allowed now: a launcher that tried again would put the icon there. So its absence shows that none was tried.
    how = '2 from the Start menu'
    person.refusal.off()
    person.click(link)
    person.runs(how, newest, program)
    time.sleep(15)
    person.lines(how, program, None)
    person.check(how + ': the desktop was not tried again', not person.added() and person.record().get('desktop_failed') == 'denied', person.added(), person.record())

    person.refusal.on()
    person.page('3 before the key', program, press='make')
    seen = person.lines('3 the key, refused', program, 'blocked')
    person.check('3 the key, refused: Windows Security is offered', 'security' in seen, seen)
    person.check('3 the key, refused: nothing is left on the desktop', not person.added(), person.added())

    person.refusal.off()
    person.page('4 before the key', program, press='make')
    row = person.record_once(lambda row: row.get('path') and not row.get('desktop_failed'), 60)
    person.must('4 the key, allowed: the icon is there, and only that one', person.added() == ['FreeVideo.lnk'] and not row.get('desktop_failed'), person.added(), row)
    person.lines('4 the key, allowed', program, None)
    person.close()
    icon = person.desktop / 'FreeVideo.lnk'
    person.click(icon)
    person.runs('4 the new icon', newest, Path(person.names(newest, icon)[str(icon)]))
    person.close()

    # Last, for its window may cover the launcher: told, not judged.
    (person.work / 'aside/the new icon.lnk').write_bytes(icon.read_bytes())      # it may be on another drive: no rename
    icon.unlink()
    person.refusal.on()
    person.click(program)
    person.runs('5 opened once more', newest, program)
    seen = person.page('5 before the key', program)
    if 'make' not in seen:
        print('   NOTE 5 the page does not offer to make the icon that was taken away; the key to Windows Security was not pressed', flush=True)
        return
    person.page('5 the key', program, press='make')
    time.sleep(5)
    if 'security' in person.page('5 blocked', program):
        person.page('5 to Windows Security', program, press='security')
        time.sleep(12)
        person.picture('5 what Windows opened')
        import psutil
        found = sorted({process.info['name'] for process in psutil.process_iter(['name']) if (process.info['name'] or '').lower() in ('sechealthui.exe', 'applicationframehost.exe')})
        print('   NOTE 5 after "%s": %s runs; see the picture for the page. Where none opens, the key should go away' % (person.say['security'], found or 'no window of it'), flush=True)


def with_icon(person, first, newest):
    """earlier made its icon; newer came as an update and was not opened yet."""
    person.install(first, person.download(first, 'FreeVideo.exe'))
    icon = Path(person.icons[0])
    if person.added() != [icon.name]:
        raise CannotTell('one icon was expected on the desktop: %s' % person.added())
    take(person, first, newest)
    return icon


def older(person, first, newest):
    icon = with_icon(person, first, newest)
    before = icon.read_bytes()
    person.refusal.on()
    person.click(first.runs)
    person.runs('1 the update, the desktop refused', newest, newest.runs)
    row = person.record_once(lambda row: row.get('desktop_failed'))
    person.must('1 the update, the desktop refused: the record says that Windows denied it', row.get('desktop_failed') == 'denied', row)
    person.lines('1 the page', newest.runs, None)
    person.check('1 the update, the desktop refused: the older icon is as it was, and alone', person.added() == [icon.name] and icon.read_bytes() == before, person.added())
    person.in_menu('1 the update, the desktop refused', newest)
    person.close()
    person.mark()
    noted = person.noted_at()
    person.click(icon)
    last = person.settled(noted)
    person.picture('2 the older icon opened')
    print('   NOTE 2 the older icon opens %s' % ('nothing' if last is None else first.name if last == first.revision else newest.name if last == newest.revision else last), flush=True)
    person.close()


class Held:
    """Another program has the file open for reading; `share`: 0 nobody else may even read it, 1 others may read it."""

    def __init__(self, path, share):
        self.path, self.share = path, share

    def __enter__(self):
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.kernel.CreateFileW.restype = ctypes.c_void_p
        self.kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        self.kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        self.handle = self.kernel.CreateFileW(str(self.path), 0x80000000, self.share, None, 3, 0, None)
        if self.handle in (None, ctypes.c_void_p(-1).value):
            raise CannotTell('the icon could not be held: error %d' % ctypes.get_last_error())
        try:
            self.path.read_bytes()
            readable = True
        except PermissionError:
            readable = False
        if readable is not bool(self.share):
            self.__exit__()
            raise CannotTell('the icon is held, and others %s read it' % ('can' if readable else 'can not'))
        return self

    def __exit__(self, *error):
        self.kernel.CloseHandle(self.handle)


def held(person, first, newest, share=0):
    icon = with_icon(person, first, newest)
    old = person.names(newest, icon).get(str(icon))
    with Held(icon, share):
        for how, program in (('1 the update, the icon in use', first.runs), ('1 once more, the icon still in use', newest.runs)):
            person.click(program)
            person.runs(how, newest, newest.runs)
            row = person.record_once(lambda row: (row.get('start_menu') or {}).get('target') and row.get('desktop_failed') or len(person.added()) != 1)
            person.check(how + ': nothing is added to the desktop', person.added() == [icon.name], person.added(), row)
            person.check(how + ': that counts as something that passes', row.get('desktop_failed') == 'other', row)
            person.lines(how + ', the page', newest.runs, None)
            person.close()
        person.desktop_as_seen('1 the icon in use')
    if not old or person.names(newest, icon).get(str(icon)) != old:
        raise CannotTell('the icon was changed while it was held: %s, before %s' % (person.names(newest, icon).get(str(icon)), old))
    # Let go, it still starts the earlier version's copy: the person double-clicks it as it is.
    person.click(icon)
    person.runs('2 the icon is free, and opened as it was', newest, newest.runs)
    person.record_once(lambda row: row.get('target') and not row.get('desktop_failed'))
    target = person.names(newest, icon).get(str(icon))
    person.must('2 the icon is free: it starts %s now' % newest.name, bool(target) and Path(target).is_file() and sha(target) == newest.sha, target, person.record())
    person.check('2 the icon is free: it is the only one', person.added() == [icon.name], person.added())
    person.close()
    person.desktop_as_seen('2 the icon is free')
    person.click(icon)
    person.runs('2 the icon', newest, Path(target))
    person.close()


def copies(person, first, newest):
    link, program = refused_first(person, newest)
    person.close()
    person.refusal.off()
    parent = person.place / 'FreeVideo-engine/launcher/application'
    if program.parent.parent != parent:
        raise CannotTell('the launcher keeps its copy somewhere else: %s' % program)

    def old(words):
        data = b'MZ an old launcher of this check, ' + words
        folder = parent / hashlib.sha256(data).hexdigest()
        folder.mkdir()
        (folder / 'FreeVideo.exe').write_bytes(data)
        return folder
    linked, alone = old(b'with an icon'), old(b'without an icon')
    icon = person.desktop / 'My older FreeVideo.lnk'
    done = person.code(newest, LINK, icon, linked / 'FreeVideo.exe')
    if done.returncode or person.names(newest, icon).get(str(icon), '').lower() != str(linked / 'FreeVideo.exe').lower():
        raise CannotTell('the icon of an old copy was not made: ' + done.stderr[-800:])

    def clean(how):
        done = person.code(newest, CLEAN, newest.update, newest.runs)
        row = json.loads(done.stdout.splitlines()[-1]) if done.returncode == 0 and done.stdout.strip() else None
        person.must(how + ': the cleanup ends well', bool(row) and not row['error'], row, done.stderr[-900:])
        return row

    how = '2 an icon that can not be read'
    who = person.refusal.who
    code, said = run('icacls', icon, '/deny', who + ':(RD)')
    try:
        try:
            icon.read_bytes()
            raise CannotTell('the icon can still be read: ' + said[-300:])
        except PermissionError:
            pass
        row = clean(how)
    finally:
        run('icacls', icon, '/remove:d', who)
    person.check(how + ': no copy is removed', linked.is_dir() and alone.is_dir() and program.is_file(), row)

    how = '3 it can be read again'
    icon.read_bytes()
    row = clean(how)
    person.check(how + ': the copy it starts stays', (linked / 'FreeVideo.exe').is_file(), row)
    person.check(how + ': the copy that nothing starts is gone', not alone.exists(), row)
    person.check(how + ': the copy behind the Start menu stays', program.is_file() and sha(program) == newest.sha, row)
    person.click(link)
    person.runs(how + ', the Start menu', newest, program)
    person.close()


def main():
    if len(sys.argv) != 6 or sys.argv[1] not in CASES or sys.argv[2] not in ('en', 'zh'):
        raise SystemExit(__doc__)
    throwaway()
    case, language, work = sys.argv[1], sys.argv[2], new_folder(sys.argv[3])
    try:
        versions = [Version(Path(folder).resolve(), work) for folder in sys.argv[4:]]
    except CannotTell as error:
        print('BAD', error, '\nVERDICT: CANNOT TELL', flush=True)
        return 1
    print('%s, %s: %s' % (case, language, ' -> '.join('%s (%s)' % (version.name, version.sha) for version in versions)), flush=True)
    person, (first, newest) = Desk(work, language), versions
    person.refusal = None

    def steps():
        person.begin(newest, real=case == 'protected')
        if case in ('refused', 'protected'):
            refused(person, first, newest)
        elif case in ('held', 'read'):
            held(person, first, newest, share=0 if case == 'held' else 1)
        else:
            dict(older=older, copies=copies)[case](person, first, newest)
    try:
        return ended(person, versions, steps)
    finally:
        if person.refusal is not None:
            person.refusal.end()


if __name__ == '__main__':
    sys.exit(main())
