"""After a release: the official earlier launcher updates by itself, from the real addresses.

    python real_update.py <work folder> <earlier folder>

The earlier folder holds what that release published for this system (see back_check.py). Its launcher is opened with automatic
updates on, and nothing answers in its place: it asks which version is the latest, downloads it, closes and opens it. Then
every way a person opens FreeVideo opens the new version, the engine is the new one too, the page opens, and two works, a canvas
and the settings are as they were. The installation is a stand-in without models: no video is made.

On Windows the downloaded file is double-clicked in four more ways, each told by itself: once while FreeVideo is open and its window put
away (that window must come back, and no second one), and three times after it was closed. What runs, the titles of its windows, the
launcher's own records and a picture are written to <work folder>/evidence before each and every ten seconds, for the good ones too.

The last line is VERDICT: and one of
  PASS
  FAIL                      something of FreeVideo is not as it must be
  NOTHING OPENED            it was double-clicked and in the end nothing of it runs, or it has no window
  OPEN WITHOUT A RECORD     its window is open, and it did not note in updates/versions.json that this version runs
  NOT CLOSED                a launcher of this check could not be closed, so what opened next says nothing about FreeVideo
  CANNOT TELL               something else of the check itself did not work
Only PASS ends with 0."""
import ctypes
import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import urllib.request

import back_check
import older_app

MAC = sys.platform == 'darwin'
UPDATE = older_app.UPDATE if MAC else back_check.UPDATE
WAITS = 900      # for the download and the change of version
CannotTell = (older_app if MAC else back_check).CannotTell
ENGINE = older_app.CODE + '''
from freevideo_engine.launcher_settings import Store
print(json.dumps(Store(home).read()['installation']['source']))'''
# A folder of models the person chose: back_check's installation names none, and it must still be there after the update.
CHOICES = older_app.CODE + '''
from freevideo_engine.launcher_settings import Store
store = Store(home)
saved = store.read()
values = {k: v for k, v in saved.items() if k not in ('language', 'installation', 'setup', 'saved_at_ns')}
store.write(dict(values, model_dirs=[str(Path(place) / 'my models')]), saved['language'], saved['installation'])'''


PICTURE = """$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing, System.Windows.Forms
$area = [System.Windows.Forms.SystemInformation]::VirtualScreen
$bitmap = New-Object System.Drawing.Bitmap $area.Width, $area.Height
$drawing = [System.Drawing.Graphics]::FromImage($bitmap)
$drawing.CopyFromScreen($area.Location, [System.Drawing.Point]::Empty, $area.Size)
$bitmap.Save($env:CHECK_PICTURE, [System.Drawing.Imaging.ImageFormat]::Png)"""


def windows_of(pids):
    """The windows a person can see of these processes: number, title, whether it is put away to the taskbar."""
    from ctypes import wintypes
    user, found = ctypes.WinDLL('user32', use_last_error=True), []
    called = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def each(window, _):
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(window, ctypes.byref(owner))
        if owner.value in pids and user.IsWindowVisible(window):
            text = ctypes.create_unicode_buffer(400)
            user.GetWindowTextW(window, text, 400)
            place = wintypes.RECT()
            user.GetWindowRect(window, ctypes.byref(place))
            away = bool(user.IsIconic(window))
            if away or place.right - place.left > 200 and place.bottom - place.top > 200:
                found.append(dict(number=window, title=text.value, away=away))
        return True
    user.EnumWindows.argtypes = [called, wintypes.LPARAM]
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user.IsWindowVisible.argtypes = user.IsIconic.argtypes = [wintypes.HWND]
    user.EnumWindows(called(each), 0)
    return found


def put_away(number):
    from ctypes import wintypes
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user.ShowWindow(number, 6)      # SW_MINIMIZE


class Evidence:
    """What was there at each moment, kept whatever comes out."""

    def __init__(self, computer, folder):
        self.computer, self.folder, self.count = computer, folder, 0
        folder.mkdir()

    def processes(self):
        """Every process of a FreeVideo file, whoever opened it: the machine this runs on is used for this alone."""
        import psutil
        rows = []
        for process in psutil.process_iter():
            try:
                if not process.name().lower().startswith('freevideo'):
                    continue
            except (psutil.Error, OSError):
                continue        # another program that just ended, or one of the system's: not known to be FreeVideo
            try:
                rows.append(dict(pid=process.pid, parent=process.ppid(), began=process.create_time(), file=process.exe(), command=process.cmdline(),
                                 home=process.environ().get('FREEVIDEO_LAUNCHER_HOME')))
            except psutil.NoSuchProcess:
                pass            # it ended while it was asked
            except (psutil.Error, OSError) as error:
                rows.append(dict(pid=process.pid, trouble=repr(error)))
        return sorted(rows, key=lambda row: row['pid'])

    def records(self):
        """The last lines the launcher wrote, and what it knows of the versions and of the engine."""
        home, said = self.computer.home, {}
        for path in sorted(home.rglob('*.log')):
            try:
                said[str(path.relative_to(home))] = path.read_text(encoding='utf-8', errors='replace').splitlines()[-8:]
            except OSError as error:
                said[str(path.relative_to(home))] = repr(error)
        for name in ('updates/versions.json', 'updates/active.json', 'updates/handoff.json', 'overlay/active.json'):
            try:
                said[name] = (home / name).read_text(encoding='utf-8', errors='replace')[-3000:]
            except OSError:
                said[name] = None
        return said

    def picture(self, name):
        path = self.folder / (name + '.png')
        env = {key: value for key, value in os.environ.items() if key.upper() not in ('PSMODULEPATH', 'FREEVIDEO_LAUNCHER_HOME')}
        program = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        try:
            done = subprocess.run([str(program), '-NoProfile', '-NonInteractive', '-Command', PICTURE], env=dict(env, CHECK_PICTURE=str(path)),
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
            return path.name if path.is_file() else done.stderr.decode('utf-8', 'replace')[-300:]
        except (OSError, subprocess.TimeoutExpired) as error:
            return repr(error)

    def note(self, how, picture=False):
        self.count += 1
        name = '%03d %s' % (self.count, how)
        rows = self.processes()
        try:
            windows = windows_of({row['pid'] for row in rows})
        except OSError as error:
            windows = [dict(trouble=repr(error))]
        row = dict(at=time.strftime('%H:%M:%S', time.gmtime()), how=how, processes=rows, windows=windows, records=self.records(),
                   engine=self.computer.value(older_app.SOURCE) if picture else None, picture=self.picture(name) if picture else None)
        (self.folder / (name + '.json')).write_text(json.dumps(row, ensure_ascii=False, indent=1), encoding='utf-8')
        return row


def brief(row):
    return '%d processes %s, windows %s' % (len(row['processes']), [(found['pid'], found.get('parent')) for found in row['processes']], [found.get('title') for found in row['windows']])


def still_open(computer, evidence, mine):
    """Double-clicked while it is open and its window is put away: that window comes back, and nothing more runs in the end."""
    before = evidence.note('open, before one more double click', picture=True)
    shown = [found for found in before['windows'] if found.get('number')]
    if not before['processes'] or not shown:
        raise CannotTell('FreeVideo has no window to put away: ' + brief(before))
    for found in shown:
        put_away(found['number'])
    if not until(20, lambda: all(found['away'] for found in windows_of({row['pid'] for row in before['processes']}))):
        raise CannotTell('its window could not be put away')
    had, noted = {(row['pid'], row.get('began')) for row in before['processes']}, computer.noted_at()
    mine()
    time.sleep(10)
    end, row = time.monotonic() + 80, None
    while time.monotonic() < end:
        row = evidence.note('open, after one more double click')
        now = {(found['pid'], found.get('began')) for found in row['processes']}
        back = [found for found in row['windows'] if found.get('away') is False]
        if now == had and back:
            break
        time.sleep(5)
    evidence.note('open, in the end', picture=True)
    computer.check('double-clicked while it is open: the window that was there comes back', bool(back), brief(row))
    computer.check('double-clicked while it is open: no second one runs', now == had and len(back) == len(shown), brief(before), brief(row))
    computer.check('double-clicked while it is open: it is not started again', computer.noted_at() == noted, computer.ledger())


def double_click(computer, evidence, mine, how, new):
    """Closed, then double-clicked. Returns what came of it: PASS, FAIL, NOTHING OPENED or OPEN WITHOUT A RECORD."""
    before = evidence.note(how + ', before', picture=True)
    print('NOTE %s, before: %s' % (how, brief(before)), flush=True)
    if before['processes']:
        raise back_check.NotClosed('NOT CLOSED before "%s": %s' % (how, before['processes']))
    noted = computer.noted_at()
    mine()
    end, last, row = time.monotonic() + back_check.OPENS, time.monotonic(), None
    while computer.noted_at() == noted and time.monotonic() < end:
        time.sleep(.5)
        if time.monotonic() - last >= 10:
            row, last = evidence.note(how), time.monotonic()
    time.sleep(6)       # it may still hand over to another one
    row = evidence.note(how + ', in the end', picture=True)
    opened, window = computer.noted_at() != noted, [found for found in row['windows'] if found.get('title')]
    print('NOTE %s, in the end: %s, noted: %s' % (how, brief(row), opened), flush=True)
    if not row['processes'] or not window:
        came = 'NOTHING OPENED'
    elif not opened:
        came = 'OPEN WITHOUT A RECORD'
    else:
        came = 'PASS' if computer.ledger().get('last') == new.revision else 'FAIL'
    computer.check('%s: %s opens, its window is there and it notes itself' % (how, new.name), came == 'PASS', came, computer.ledger().get('last'), brief(row))
    computer.close()
    return came


def online():
    """What the release page names as the latest now, for this system."""
    for left in (2, 1, 0):
        try:
            with urllib.request.urlopen('https://github.com/FlashML-org/FreeVideo/releases/latest/download/' + UPDATE, timeout=60) as reply:
                return json.load(reply)
        except (OSError, ValueError, http.client.HTTPException) as error:
            print('NOTE the release page was not read: %r' % error, flush=True)
            if not left:
                raise
            time.sleep(10)


def until(seconds, good):
    end = time.monotonic() + seconds
    while not good():
        if time.monotonic() > end:
            return False
        time.sleep(3)
    return True


def read(home, name):
    try:
        return json.loads((home / 'updates' / name).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def sources(home):
    """What the launcher noted about where it asked."""
    log = home / 'updates/update-sources.log'
    print('NOTE sources that failed:', log.read_text(encoding='utf-8', errors='replace')[-1500:].strip() if log.is_file() else 'none', flush=True)


class Desk(back_check.Computer):
    """Windows or Linux, with the questions the Mac check asks of an installation."""

    def value(self, code, *arguments):
        done = self.ask(code, *arguments)
        return json.loads(done.stdout.splitlines()[-1]) if done.returncode == 0 else 'not read: ' + done.stderr[-800:]

    def ask(self, code, *arguments):
        """By the engine that is in use now."""
        def run(source, code):
            return subprocess.run([sys.executable, '-X', 'utf8', '-B', '-c', code, source, str(self.home), str(self.place), *map(str, arguments)],
                                  env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=400)
        found = run(self.first_source, ENGINE)
        if found.returncode:
            raise CannotTell('the settings could not be read: ' + found.stderr[-800:])
        return run(json.loads(found.stdout.splitlines()[-1]), code)


def desk(work, folder, new):
    old = back_check.Version(folder, work)
    here = work / 'Downloads'
    here.mkdir()
    old.runs = Path(shutil.copy2(old.launcher, here / back_check.LAUNCHER))
    computer = Desk(work)
    computer.first_source, computer.asks = str(old.bundle / 'engine-source'), old
    try:
        made = computer.code(old, back_check.INSTALL, old.update, computer.place, back_check.free_port())
        if made.returncode:
            raise CannotTell('the stand-in installation was not made: ' + made.stderr[-1500:])
        computer.icons = json.loads(made.stdout.splitlines()[-1])
        done = computer.ask(CHOICES)
        if done.returncode:
            raise CannotTell('the choices were not saved: ' + done.stderr[-1500:])
        done = computer.ask(older_app.MAKE)
        if done.returncode:
            raise CannotTell('the works were not made: ' + done.stderr[-1500:])
        before = whole(computer)
        both, mine = [old, new], computer.file(old.runs)
        back_check.open_as(computer, both, mine, 'at first the downloaded file', old)
        if computer.failed:
            raise CannotTell('the earlier version does not work here by itself')
        done = computer.ask(older_app.AUTO)
        if done.returncode:
            raise CannotTell('automatic updates could not be switched on: ' + done.stderr[-800:])
        began = time.monotonic()
        mine()
        came = until(WAITS, lambda: computer.ledger().get('last') == new.revision)
        print('NOTE after %d s' % (time.monotonic() - began), flush=True)
        computer.check('with nobody pressing anything %s became %s' % (old.name, new.name), came, computer.ledger(), read(computer.home, 'available.json'))
        sources(computer.home)
        if came:
            moved = until(180, lambda: computer.value(older_app.SOURCE) == new.name)
            computer.check('the engine is %s too' % new.name, moved, computer.value(older_app.SOURCE))
            small = sorted(str(path.relative_to(computer.home)) for path in (computer.home / 'updates').rglob('*.zip'))
            same = [str(path.relative_to(computer.home)) for path in (computer.home / 'updates').rglob(back_check.LAUNCHER) if back_check.sha(path) == new.sha]
            print('NOTE it came as', 'the whole launcher, the published file: %s' % same if same else 'a small update: %s' % small, flush=True)
            time.sleep(20)
            computer.asks = new
            if back_check.WINDOWS:
                evidence = Evidence(computer, work / 'evidence')
                try:
                    still_open(computer, evidence, mine)
                except CannotTell as error:         # said, and red; what a double click does after closing is still looked at
                    computer.check('double-clicked while it is open', False, error)
                computer.close()
                computer.came = [double_click(computer, evidence, mine, 'closed, then the downloaded file, time %d' % time_, new) for time_ in (1, 2, 3)]
                if set(computer.came) != {'PASS'}:       # that is the answer; the other ways would only wait as long again and hide it
                    print('NOTE the other ways to open it, the page and the works were not looked at', flush=True)
                    return computer
            computer.close()
            ways = [('the downloaded file', mine)] + [(Path(path).parent.name, computer.icon(path)) for path in computer.icons]
            if not back_check.WINDOWS:
                ways.append(('the desktop icon', computer.entry))
            for again in ('', ', once more'):
                for how, start in ways:
                    back_check.open_as(computer, both, start, 'afterwards ' + how + again, new)
            done = computer.ask(older_app.PAGE)
            computer.check('its page opens', done.returncode == 0, done.stderr)
            now = computer.value(older_app.READ)
            computer.check('the works, the favourite, the canvas and the settings are as they were', now == before, now, before)
        return computer
    finally:
        computer.close()


def whole(computer):
    before = computer.value(older_app.READ)
    if not isinstance(before, dict) or len(before['works']) != 2 or len(before['canvases']) != 1:
        raise CannotTell('what was made is not read back: %s' % before)
    return before


def mac(work, folder, new):
    published = json.loads((folder / UPDATE).read_text(encoding='utf-8'))
    earlier, newest = published['product_version'], new.name
    if older_app.sha(folder / older_app.DMG) != published['asset']['sha256']:
        raise CannotTell('the earlier disk image is not the published one')
    computer = older_app.Mac(work)
    try:
        computer.install(folder / older_app.DMG)
        for name, code, arguments in (('the installation', older_app.INSTALL, (older_app.free_port(), older_app.KINDS[0])), ('the works', older_app.MAKE, ())):
            done = computer.code(code, *arguments)
            if done.returncode:
                raise CannotTell(name + ' was not made: ' + done.stderr[-1500:])
        before = whole(computer)
        if not computer.opens('at first the app', earlier):
            raise CannotTell('the earlier version does not work here by itself')
        done = computer.code(older_app.AUTO)
        if done.returncode:
            raise CannotTell('automatic updates could not be switched on: ' + done.stderr[-800:])
        began = time.monotonic()
        subprocess.Popen([computer.env['FREEVIDEO_OPEN'], str(computer.app)], env=computer.env)
        came = until(WAITS, lambda: computer.version() == newest)
        print('NOTE after %d s' % (time.monotonic() - began), flush=True)
        computer.check('with nobody pressing anything %s became %s' % (earlier, newest), came, computer.version(), read(computer.home, 'available.json'))
        sources(computer.home)
        if came:
            moved = until(180, lambda: computer.value(older_app.SOURCE) == newest)
            computer.check('the engine is %s too' % newest, moved, computer.value(older_app.SOURCE))
            time.sleep(20)       # the change is watched for 15 s and taken back when the new app does not stay
            computer.check('it is open and stays', bool(computer.running()) and computer.version() == newest, computer.version(), computer.running())
            signed = subprocess.run(['codesign', '--verify', '--deep', '--strict', str(computer.app)], capture_output=True, text=True)
            computer.check('its signature is whole', signed.returncode == 0, signed.stderr)
            images = [str(path.relative_to(computer.home)) for path in (computer.home / 'updates').rglob(older_app.DMG) if older_app.sha(path) == new.sha]
            print('NOTE the disk image it downloaded, the published file:', images or 'not kept', flush=True)
            computer.close()
            for how in ('the next start', 'the start after it'):
                computer.opens(how, newest)
            computer.page('then')
            computer.whole('in the end', before)
        return computer
    finally:
        computer.close()


class New:
    pass


def main():
    work, folder = (Path(value).resolve() for value in sys.argv[1:3])
    if work.exists() and any(work.iterdir()):
        raise SystemExit('the work folder must be new')
    work.mkdir(parents=True, exist_ok=True)
    if not (os.environ.get('GITHUB_ACTIONS') or os.environ.get('CHECK_OWN_PYTHON') == '1'):
        raise SystemExit('Changing versions installs FreeVideo into the Python that runs this check. Use an environment of your own and set CHECK_OWN_PYTHON=1.')
    computer, verdict = None, 'CANNOT TELL'
    try:
        latest, new = online(), New()
        new.name, new.revision, new.sha = latest['product_version'], latest['revision'], latest['asset']['sha256']
        earlier = json.loads((folder / UPDATE).read_text(encoding='utf-8'))['product_version']
        print('%s -> %s, offered online now; its launcher is sha256 %s' % (earlier, new.name, new.sha), flush=True)
        if new.name == earlier:
            raise CannotTell('the earlier version is still the one offered')
        computer = (mac if MAC else desk)(work, folder, new)
        if online()['revision'] != new.revision:
            raise CannotTell('another version became the latest meanwhile')
        # What a double click came to has a name of its own, unless something else is wrong too.
        came = {name for name in getattr(computer, 'came', ()) if name != 'PASS'}
        verdict = 'PASS' if not computer.failed else came.pop() if len(came) == 1 and len(computer.failed) == computer.came.count(*came) else 'FAIL'
    except CannotTell as error:
        print('STOPPED', error, flush=True)
        verdict = 'NOT CLOSED' if isinstance(error, back_check.NotClosed) else verdict
    except Exception:
        import traceback
        traceback.print_exc()
    for text in computer.failed if computer else ():
        print('failed:', text)
    print('VERDICT: ' + verdict, flush=True)
    return dict(PASS=0, FAIL=1).get(verdict, 2)


if __name__ == '__main__':
    sys.exit(main())
