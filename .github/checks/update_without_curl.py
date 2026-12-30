"""No curl of this Windows can be used: does FreeVideo still update by itself, down to the new version being open? (Windows, as an administrator)

    python update_without_curl.py <missing|late|stops|switch> <source of the release before> <folder of the release before that> <folder of this package>
                                  <new empty folder>
    python update_without_curl.py away          takes the entry out where the first was ended in the middle

Only on a computer that is thrown away afterwards. It changes a setting for the whole of Windows, and stops at once anywhere but on GitHub's.

Windows can be told to start another program wherever one of a given name is asked for ("Image File Execution Options"). For as long as
the update is fetched, curl.exe has such an entry, so that it does not matter how many there are and where they lie:

  missing  the other program does not exist: Windows answers that there is no such file
  late     it waits and says nothing, like a program that is still being looked at
  stops    it ends at once with an error

Nothing newer than this package is published yet. So its own code is given the place of the launcher two releases back, with an
installation of that one, and is left alone with automatic updates on: it asks the real addresses, finds the release before, fetches
it, and closes for it; the real package of that release opens, and brings the installation up to date.

That last step makes a curl ready of its own where Windows has none that works. The entry goes by the name and would stop that one
too, which no broken curl does. So in missing and late it is taken out once the launcher has closed. In stops it stays until the
window of the new version is there, and what becomes of the installation then is told and not judged: the release before is what runs there.

  switch   this package itself is opened over an installation two releases back, with the entry of `stops` in place all the time: no curl
           starts, its own neither. The window must be there, and the key to update the installation, pressed by the launcher's own
           code, must bring it to this version all the same. This key only changes the code where nothing else is asked for, and never
           comes to the step that gets a curl ready. So the installation is then checked as Repair does it, which begins with that
           step: its record must say that no curl started, its own neither, and the check must come to its plan. The release two
           back is asked the same first, and stops there. Nothing is installed: that large files arrive without curl is not shown here.

  control  the update code of the release before stops at it, with no kind of its own for it
  what must hold   the update arrives by itself and is the published file; that version opens, and the installation becomes that version
           (stops: its window is there while no curl can be used);
           the record names what each curl answered and no folder; a file of another content is refused; where no address has the file,
           the reason given is the download tool

The installation is a stand-in without models (back_check.py). A small update takes the same way for its file, and is not walked here.
Needs: Windows, a network. The last line is VERDICT: PASS, FAIL or CANNOT TELL; 0 for PASS alone."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

from back_check import FROZEN, INSTALL, CannotTell, Version, free_port, sha
import older_app
from real_update import Desk, Evidence, online, until, windows_of
from goes_on_install import stand_in_card
from source_layout_check import STEP

PLACE = r'SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options\curl.exe'
MARK = 'FreeVideoCheck'
STATUS = dict(missing='CURL_NOT_FOUND', late='CURL_VERSION_TIMEOUT', stops='CURL_START_FAILED', switch='CURL_START_FAILED')

FETCH = r'''import json, sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from freevideo_engine import launcher_update as update
candidate, home, how = update.manifest(json.loads(Path(sys.argv[2]).read_text(encoding='utf-8'))), Path(sys.argv[3]), sys.argv[4]
if how == 'other content':
    candidate['asset'] = dict(candidate['asset'], sha256='0' * 64)
    # Each source is asked for all of it. Both are GitHub's address here: from its machines the mirror takes up to ten minutes for the same bytes.
    real = update.download_sources
    update.download_sources = lambda *a, **k: [(name, dict(real(*a, **k))['github']) for name, _ in real(*a, **k)]
if how == 'nowhere':
    update.download_sources = lambda *a, **k: [('github', 'https://github.com/FlashML-org/FreeVideo/releases/download/v0.0.0/none')]
    update.download_fallbacks = lambda *a, **k: {}
began = time.monotonic()
try:
    said = dict(path=str(update.download(candidate, home)))
except Exception as error:
    kind = update.failure_kind(error)
    # What each source came to, as the update's own log gets it.
    tries = [[str(row.get('source')), str(row.get('route')), str(row.get('error_class'))] for row in getattr(error.__cause__, 'package_attempts', None) or ()]
    said = dict(error=type(error).__name__, tries=tries, kind=kind, text=update.error_text(dict(error_code=kind, retry_at=1)), detail=str(error)[:300])
print('SAID ' + json.dumps(dict(said, seconds=round(time.monotonic() - began, 1))))'''

# The check of an installation that Repair begins with, by the launcher's own code; nothing is installed.
LOOK = STEP.split("s = session()")[0] + '''
from freevideo_engine import curl_windows
s = session()
began = time.time()
s.controller.run('inspect', dict(s.setup_values(s.installed_form(s.form)), only='engine', repair=True))
row = settled(s)
receipt = curl_windows.cache_root(dict(os.environ, FREEVIDEO_HOME=x)) / 'curl-diagnostic.json'
told = json.loads(receipt.read_text(encoding='utf-8')) if receipt.is_file() and receipt.stat().st_mtime >= began - 2 else {}
print(json.dumps(dict(status=row.get('status'), plan=bool(row.get('plan')), errors=[str(e)[:300] for e in row.get('errors') or []], error=chr(10).join(line for line in str(row.get('error') or '').splitlines() if '"event"' not in line)[-1500:],
                      curl=dict(status=told.get('status'), selected=told.get('selected'), candidates=[c['status'] for c in told.get('candidates', [])],
                                own=[a.get('probe', {}).get('status', a.get('status')) for a in told.get('repair_attempts', [])]) if told else None)))'''

# This package's code in the place of an earlier launcher, as its window's timer drives it. Nobody presses anything.
WALK = FROZEN + '''
import time
from freevideo_engine import comfy_launcher_runtime as runtime
from freevideo_engine.launcher_session import Session
from freevideo_engine.launcher_settings import Store
now, store = build(sys.argv[4]), Store(home)
u.current_build = lambda: now
controller = runtime.Controller(runs)
controller.selection = dict(store.read()['installation'], ready=True)
as_launcher()
if os.name != 'nt': sys.executable = str(Path(bundle).parent / 'FreeVideo')
session = Session(runs, controller=controller, store=store, updater=u.UpdateClient(now, Path(home)), smoke=True)
session.set_auto_update(on=True, asked=True)
session.updater.run('check', background=True)
end, seen = time.monotonic() + 330, []
while not session.update_restarting and time.monotonic() < end:
    session.tick()
    row = session.updater.state
    if not seen or seen[-1] != row.get('status'):
        seen.append(row.get('status'))
        print(row.get('status'), (row.get('candidate') or {}).get('product_version'), row.get('error') or '', file=sys.stderr, flush=True)
    if row.get('status') == 'error' and not session.updater.busy: break
    time.sleep(.2)
print(json.dumps(dict(closed_for_it=session.update_restarting, seen=seen, error=str(session.updater.state.get('error') or session.error or ''))))'''

bad = []


def say(good, text):
    print('PASS' if good else 'FAIL', text, flush=True)
    if not good:
        bad.append(text)
    return good


class NoCurl:
    """The entry for curl.exe, for as long as this lasts."""

    def __init__(self, way):
        python = '"%s" -I -c ' % sys.executable
        self.instead = dict(missing=r'C:\no such folder\none.exe', late=python + '"import time; time.sleep(60)"', stops=python + '"import os; os._exit(3)"')['stops' if way == 'switch' else way]

    def __enter__(self):
        import winreg
        try:
            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, PLACE, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY))
            raise CannotTell('this computer has an entry for curl.exe of its own')
        except FileNotFoundError:
            pass
        try:
            with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, PLACE, 0, winreg.KEY_ALL_ACCESS | winreg.KEY_WOW64_64KEY) as key:
                winreg.SetValueEx(key, MARK, 0, winreg.REG_DWORD, 1)
                winreg.SetValueEx(key, 'Debugger', 0, winreg.REG_SZ, self.instead)
        except OSError as error:
            away()
            raise CannotTell('the entry could not be made: %s' % error)
        return dict(os.environ)

    def __exit__(self, *_):
        print('the entry is taken out again' if not away()[1] else 'NOTE the entry was not taken out', flush=True)


def away():
    """Takes out the entry of this check, never another; how many there were, and how many are left."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, PLACE, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            winreg.QueryValueEx(key, MARK)
    except FileNotFoundError:
        return 0, 0
    try:
        winreg.DeleteKeyEx(winreg.HKEY_LOCAL_MACHINE, PLACE, winreg.KEY_WOW64_64KEY)
    except OSError as error:
        print('NOTE', error, flush=True)
        return 1, 1
    return 1, 0


def works(env):
    """Whether any curl of this computer answers, asked for by its name and in the system's folder."""
    for name in ('curl.exe', str(Path(os.environ.get('SystemRoot', '/')) / 'System32/curl.exe')) if os.name == 'nt' else ('curl',):
        try:
            done = subprocess.run([name, '--version'], capture_output=True, timeout=20, env=env)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if done.returncode == 0 and b'https' in done.stdout:
            return True
    return False


def fetch(source, published, home, how, env):
    env = {key: value for key, value in env.items() if not key.startswith(('FREEVIDEO_', 'PYTHONPATH'))}
    done = subprocess.run([sys.executable, '-B', '-c', FETCH, str(source), str(published), str(home), how], cwd=str(source), capture_output=True, encoding='utf-8',
                          errors='replace', timeout=600, env=dict(env, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1'))
    said = next((json.loads(line[5:]) for line in done.stdout.splitlines() if line.startswith('SAID ')), None)
    if said is None:
        said = dict(error='the process ended', kind='', text='', detail=done.stderr[-1500:], seconds=0)
    print('%s, %s: %s' % (Path(source).name, how, said), flush=True)
    for name, route, came_to in said.get('tries', []):
        print('     asked %s (%s): %s' % (name, route, 'all of it came, and it is of another content' if came_to == 'integrity' else came_to), flush=True)
    return said


def window(computer, wanted):
    """The titles of the windows the launcher itself shows, of the package with this content. A message of Windows' own is none."""
    if os.name != 'nt':
        return [str(found) for found in computer.shown() if found == wanted]
    import ctypes
    user, titles = ctypes.WinDLL('user32', use_last_error=True), []
    user.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    if wanted not in computer.shown():
        return titles
    for found in windows_of({process.pid for process in computer.launchers()}):
        kind = ctypes.create_unicode_buffer(200)
        user.GetClassNameW(found['number'], kind, 200)
        if kind.value.startswith('Qt'):
            titles.append(found['title'])
    return titles


def plain(text):
    """Without folders and without the name of the account: the last part of a path is enough here."""
    text = re.sub(r'(?i)(?<![a-z])[a-z]:(?:[\\/]+[^\\/"\'<>|*?\r\n]+)*[\\/]+', '.../', text)
    return text.replace(Path.home().name, '(account)') if len(Path.home().name) > 3 else text


class Watch(threading.Thread):
    """Every process of this computer's launchers: when it came, when it went and with which number."""

    def __init__(self, computer):
        super().__init__(daemon=True)
        self.computer, self.rows, self.began, self.over = computer, {}, time.monotonic(), threading.Event()
        self.start()

    def run(self):
        while not self.over.wait(.5):
            try:
                self.look()
            except Exception as error:      # what is only told must not end the check
                self.rows['trouble'] = dict(text=repr(error))

    def look(self):
        now, here = round(time.monotonic() - self.began, 1), set()
        for process in self.computer.launchers():
            here.add(process.pid)
            if process.pid not in self.rows:
                self.rows[process.pid] = dict(name=process.name(), parent=process.ppid(), came=now, handle=self.handle(process.pid))
        for pid, row in list(self.rows.items()):
            if pid not in here and 'came' in row and 'went' not in row:
                row.update(went=now, code=self.code(row['handle']))
                self.let_go(row)

    @staticmethod
    def handle(pid):
        if os.name != 'nt':
            return None
        import ctypes
        lib = ctypes.WinDLL('kernel32')
        lib.OpenProcess.restype = ctypes.c_void_p
        return lib.OpenProcess(0x1000, False, pid)      # it may be asked how it ended, also after it has

    @staticmethod
    def code(handle):
        if not handle:
            return None
        import ctypes
        lib, value = ctypes.WinDLL('kernel32'), ctypes.c_ulong()
        lib.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        return hex(value.value) if lib.GetExitCodeProcess(handle, ctypes.byref(value)) else None

    @staticmethod
    def let_go(row):
        if row.get('handle'):
            import ctypes
            ctypes.WinDLL('kernel32').CloseHandle(ctypes.c_void_p(row.pop('handle')))

    def end(self):
        """Before everything is closed: a process somebody still holds stays in the list of Windows after it has ended."""
        self.over.set()
        self.join(20)
        for row in self.rows.values():
            self.let_go(row)

    def tell(self):
        return ['%s %s of %s: came after %s s, %s' % (pid, row['name'], row['parent'], row['came'], 'went after %s s with %s' % (row['went'], row['code'])
                                                      if 'went' in row else 'still runs') if 'came' in row else row['text'] for pid, row in self.rows.items()]


def tell(computer, watch, work, how):
    """What ran, what is on the screen and what the launcher wrote: nobody can look at this computer afterwards."""
    def part(name, ask):
        try:
            print('NOTE %s, %s:' % (how, name), plain(str(ask())), flush=True)
        except Exception as error:
            print('NOTE %s, %s could not be told:' % (how, name), type(error).__name__, flush=True)
    part('processes', lambda: '\n  '.join(['', *watch.tell()]))
    part('ledger', lambda: json.dumps({key: value for key, value in computer.ledger().items() if key != 'entries'}))
    for path in sorted([*computer.home.rglob('*.log'), *computer.home.rglob('*.jsonl'), *computer.place.rglob('launcher/*.log'), *computer.place.rglob('comfy-runs/**/*.log')]):
        part(path.name, lambda: '\n  '.join(['', *path.read_text(encoding='utf-8', errors='replace').splitlines()[-30:]])[-6000:])
    if os.name == 'nt':
        part('windows', lambda: [found['title'] for found in windows_of({process.pid for process in computer.launchers()})])
        folder = work / 'pictures'
        part('picture', lambda: Evidence(computer, folder).picture(how))
    part('installation', lambda: computer.value(older_app.SOURCE))


def run(way, before, earlier, package, work, no_curl):
    latest = online()
    published = work / 'latest.json'
    published.write_text(json.dumps(latest), encoding='utf-8')
    old, new = Version(earlier, work), package if isinstance(package, Version) else Version(package, work)
    now = new.bundle / 'engine-source'
    print('%s, in the place of %s; offered online now: %s' % (new.name, old.name, latest['product_version']), flush=True)
    if latest['product_version'] in (old.name, new.name):
        raise CannotTell('the version offered online is not the one between the two')
    if not works(dict(os.environ)):
        raise CannotTell('no curl works here to begin with')
    computer = Desk(work / 'computer')
    computer.first_source, computer.asks, watch = str(old.bundle / 'engine-source'), None, None
    try:
        made = computer.code(old, INSTALL, old.update, computer.place, free_port())
        if made.returncode:
            raise CannotTell('the stand-in installation was not made: ' + made.stderr[-1500:])
        if computer.value(older_app.SOURCE) != old.name:
            raise CannotTell('the stand-in installation is not of ' + old.name)
        log = computer.home / 'updates/update-sources.log'
        with no_curl(way) as env:
            if works(env):
                raise CannotTell('a curl still answers')
            control = fetch(before, published, work / 'control', 'the file', env)
            if control.get('error') != 'RuntimeError' or control.get('kind') != 'unexpected':
                raise CannotTell('the release before does not stop at it')
            computer.env['PATH'] = env.get('PATH', '')
            watch = Watch(computer)
            began = time.monotonic()
            done = computer.code(new, WALK, old.update)
            print(done.stdout[-1500:].strip(), done.stderr[-1500:].strip(), 'after %d s' % (time.monotonic() - began), sep='\n', flush=True)
            rows = done.stdout.strip().splitlines()
            closed = done.returncode == 0 and rows and json.loads(rows[-1])['closed_for_it']
            say(closed, 'with nobody pressing anything, the update is fetched and the launcher closes for it')
            if not closed:
                tell(computer, watch, work, 'not closed')
            if way == 'stops':
                opens = closed and until(300, lambda: window(computer, latest['asset']['sha256']))
                say(opens, '%s opens, its window is there while no curl can be used' % latest['product_version'])
                time.sleep(20 if opens else 0)      # time for its first step with the installation
                if closed:
                    tell(computer, watch, work, 'no curl yet')
        if closed:
            came = [path for path in (computer.home / 'updates').rglob('FreeVideo*') if path.is_file() and sha(path) == latest['asset']['sha256']]
            say(bool(came), 'what it fetched is the published file')
        if closed and way != 'stops':
            opens = until(300, lambda: computer.ledger().get('last') == latest['revision'])
            say(opens, '%s opens' % latest['product_version'])
            moved = opens and until(180, lambda: computer.value(older_app.SOURCE) == latest['product_version'])
            say(moved, 'the installation is %s too' % latest['product_version'])
            if not moved:
                tell(computer, watch, work, 'not open')
        text = log.read_text(encoding='utf-8', errors='replace') if log.is_file() else ''
        print(text[-3000:], flush=True)
        say(STATUS[way] in text and 'without curl' in text, 'the record names what each curl answered, and that the file came without')
        say(bool(text) and not re.search(r'\b[A-Za-z]:[\\/](?!/)', text) and work.name not in text and Path.home().name not in text, 'the record names no folder')
    finally:
        if watch is not None:
            watch.end()
        computer.close()
    with no_curl(way) as env:
        if way == 'missing':
            said = fetch(now, published, work / 'other', 'other content', env)
            say(said.get('kind') == 'invalid' and not [path for path in (work / 'other').rglob('FreeVideo*') if path.suffix in ('.exe', '.AppImage')],
                'a file of another content is refused')
            refused = {name for name, _, came_to in said.get('tries', []) if came_to == 'integrity'}
            say(len(refused) >= 2, 'each source was asked for all of it, and each was refused' + ('' if len(refused) >= 2 else ': %s' % said.get('tries')))
        said = fetch(now, published, work / 'nowhere', 'nowhere', env)
        say(said.get('kind') == 'tool' and 'download tool' in said['text'], 'where no address has the file, the reason given is the download tool')
    say(works(dict(os.environ)), 'curl works again afterwards')


def look(computer, version, card, need_receipt=True):
    """What the check of the installation came to, and whether it stopped for want of a curl. It only counts where the record of that very
    check says that nothing started, not even the one FreeVideo gets ready itself."""
    began, path = time.monotonic(), computer.env.get('PATH', '')
    # The plan begins with the graphics card, and stops there where none is found, whatever curl does.
    computer.env['PATH'] = str(card) + os.pathsep + path if card else path
    try:
        done = computer.code(version, LOOK, version.update, 'look', computer.place / 'FreeVideo-engine', free_port())
    finally:
        computer.env['PATH'] = path
    if done.returncode or not done.stdout.strip():
        raise CannotTell('the check of the installation did not answer: ' + plain(done.stderr[-1500:]))
    row = json.loads(done.stdout.splitlines()[-1])
    print('%s checks the installation, %d s:' % (version.name, time.monotonic() - began), plain(str(row)), flush=True)
    curl = row['curl']
    if need_receipt and not (curl and not curl['selected'] and curl['own'] and set(curl['own']) == {STATUS['switch']}):
        raise CannotTell('that check did not come to a curl of its own that does not start: ' + plain(str(curl)))
    return row['status'] == 'review' and row['plan'], 'CURL_' in ' '.join([row['error'], *row['errors']])


def switch(earlier, package, work, no_curl):
    old, new = Version(earlier, work), package if isinstance(package, Version) else Version(package, work)
    print('%s is opened over an installation of %s' % (new.name, old.name), flush=True)
    if new.name == old.name:
        raise CannotTell('both are one version')
    if not works(dict(os.environ)):
        raise CannotTell('no curl works here to begin with')
    computer, watch = Desk(work / 'computer'), None
    computer.first_source, computer.asks = str(old.bundle / 'engine-source'), None
    try:
        made = computer.code(old, INSTALL, old.update, computer.place, free_port())
        if made.returncode:
            raise CannotTell('the stand-in installation was not made: ' + made.stderr[-1500:])
        if computer.value(older_app.SOURCE) != old.name:
            raise CannotTell('the stand-in installation is not of ' + old.name)
        card = stand_in_card(work / 'card') if os.name == 'nt' else None
        if not look(computer, old, card, False)[0]:
            raise CannotTell('%s does not come to its plan here with a curl that works either' % old.name)
        with no_curl('switch') as env:
            if works(env):
                raise CannotTell('a curl still answers')
            computer.env['PATH'] = env.get('PATH', '')
            watch = Watch(computer)
            computer.file(computer.launcher_of(new))()
            shown = until(120, lambda: window(computer, new.sha))
            say(shown, '%s opens, its window is there while no curl can be used' % new.name)
            tell(computer, watch, work, 'open')
            for process in computer.launchers():        # one launcher at a time at an installation
                process.kill()
            until(20, lambda: not computer.launchers())
            # The key to update what is installed, pressed by the launcher's own code.
            planned, for_curl = look(computer, old, card)
            if tuple(int(part) for part in old.name.split('.')) < (0, 7, 15) and (planned or not for_curl):
                raise CannotTell('%s needs a curl for this check, and did not stop' % old.name)
            began = time.monotonic()
            done = computer.code(new, STEP, new.update, 'update', computer.place / 'FreeVideo-engine', free_port())
            row = json.loads(done.stdout.splitlines()[-1]) if done.returncode == 0 and done.stdout.strip() else done.stderr[-1800:]
            print('the key answers, after %d s:' % (time.monotonic() - began), plain(str(row)), flush=True)
            moved = isinstance(row, dict) and (row['then'], row['engine']) == ('open', new.name)
            say(moved, 'the installation is %s too, with no curl at all' % new.name)
            done = computer.code(new, STEP, new.update, 'open', computer.place / 'FreeVideo-engine', free_port())
            row = json.loads(done.stdout.splitlines()[-1]) if done.returncode == 0 and done.stdout.strip() else done.stderr[-1800:]
            again = isinstance(row, dict) and (row['then'], row['engine']) == ('open', new.name)
            say(again, 'opened again, it runs %s' % new.name)
            if not (moved and again):
                print('opened again:', plain(str(row)), flush=True)
                tell(computer, watch, work, 'not switched')
            planned, for_curl = look(computer, new, card)
            say(planned and not for_curl, '%s checks the installation to its plan, with no curl at all' % new.name)
            if works(env):
                raise CannotTell('a curl answered again before the end')
    finally:
        if watch is not None:
            watch.end()
        computer.close()
    say(works(dict(os.environ)), 'curl works again afterwards')


def main(no_curl=None):
    if no_curl is None:
        if os.name != 'nt':
            raise SystemExit('This needs Windows.')
        if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
            raise SystemExit('Only on a computer that is thrown away afterwards.')
        if sys.argv[1:] == ['away']:
            found, left = away()
            print('%d entries of this check were still there, %d are left' % (found, left))
            return left
        no_curl = NoCurl
    way, *places = sys.argv[1:6]
    before, earlier, package, work = (Path(place).resolve() for place in places)
    work.mkdir(parents=True, exist_ok=True)
    try:
        if way == 'switch':
            switch(earlier, package, work, no_curl)
        else:
            run(way, before, earlier, package, work, no_curl)
    except CannotTell as error:
        print(error)
        print('VERDICT:', 'FAIL' if bad else 'CANNOT TELL', flush=True)
        return 1 if bad else 2
    except Exception:
        import traceback
        traceback.print_exc()
        print('VERDICT: CANNOT TELL', flush=True)
        return 2
    print('VERDICT:', 'FAIL' if bad else 'PASS', flush=True)
    return int(bool(bad))


if __name__ == '__main__':
    sys.exit(main())
