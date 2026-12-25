"""Going back to the previous version, with the packages themselves (Windows and Linux).

    python back_check.py <case> <work folder> <earliest> [<middle>] <newest>

Each version is a folder with what a release publishes for this system: the launcher and its update-<system>.json.
The installation is a stand-in without an engine; every launcher opened is the real package.

  hand   earliest was installed by hand; the newest came as an update; going back opens earliest.
  small  the middle version came to earliest as a small update, the newest as a whole package; going back opens middle.
  gone   the middle version came as a whole package and its file was removed since; going back downloads it again.
  both   the middle version and the newest both came as small updates; going back opens middle.
  new    earliest was installed by hand and the newest came as a small update; going back opens earliest.
  closed the newest came to earliest as a whole package; the launcher's own session goes back, with FreeVideo not open.
  open   the same with FreeVideo open: it must be open again by itself in the version gone back to.
  old    the same as closed for an earliest from before 0.7.0, which notes nothing about itself; the icon is pressed again at once.

    python back_check.py describe <launcher> <launcher-build.json> <folder>      a version that is not published yet

Going back calls what the launcher's own key calls. Afterwards every way a person opens FreeVideo (the first launcher file,
and on Windows the desktop icon and the Start menu) must open the version gone back to, twice, and no other one. Then the newest is taken again and must open.
The last line is VERDICT: PASS, FAIL or CANNOT TELL (something of the check itself did not work).
In closed and open automatic updates are on before, and must be on in the end. That needs an earliest that is the version
offered online now: an older one would update by itself. CHECK_AUTO=off leaves them off.
With CHECK_FACTS=1 it only says what happened at each step, and is red only when the check itself did not work.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

WINDOWS = os.name == 'nt'
LAUNCHER, UPDATE = ('FreeVideo.exe', 'update-windows.json') if WINDOWS else ('FreeVideo-Linux-x86_64.AppImage', 'update-linux.json')
OPENS = 300      # a one-file launcher unpacks itself first, and a busy computer takes minutes

# What each version's own code does, run as inside that launcher: its bundled source, and its file as the program.
FROZEN = '''import json, os, sys; from pathlib import Path
bundle, launcher, home = sys.argv[1:4]
python = sys.executable
sys.path.insert(0, str(Path(bundle) / 'engine-source'))
sys._MEIPASS = bundle
if os.name != 'nt': os.environ['APPIMAGE'] = launcher
import freevideo_source_bootstrap as source
# As the launcher's own start does: with the small update that is in use, before its code is imported.
source.activate(Path(home), (source.read_manifest(source.io_path(bundle) / 'source-base.json'), source.io_path(bundle) / 'engine-source'))
runs = Path(source.ACTIVE['source']) if source.ACTIVE else Path(bundle) / 'engine-source'
print('runs as', source.ACTIVE['folder'].name if source.ACTIVE else 'its own files', file=sys.stderr)
def as_launcher():
    sys.frozen, sys.executable = True, launcher
from freevideo_engine import launcher_update as u
def candidate(folder): return u.manifest(json.loads(Path(folder).read_text(encoding='utf-8')))
def build(folder): return u.build_identity({k: v for k, v in json.loads(Path(folder).read_text(encoding='utf-8')).items() if k != 'asset'})
class Started:
    pid = 0
    def poll(self): return None
'''
INSTALL = FROZEN + '''
manifest, place, port = sys.argv[4:7]
from freevideo_engine import desktop_shortcut
from freevideo_engine.desktop_runtime import materialize_source
from freevideo_engine.launcher_settings import Store
try: from freevideo_engine import installed_files
except ImportError: installed_files = None      # from when FreeVideo ran inside ComfyUI
engine, files = Path(place) / 'FreeVideo-engine', Path(place) / ('FreeVideo-files' if installed_files else 'ComfyUI')
(engine / 'launcher').mkdir(parents=True)
deployed = materialize_source(Path(bundle) / 'engine-source', engine / 'launcher/source')
if installed_files: installed_files.record(files, deployed, engine)
else:
    from freevideo_engine.comfy_launcher_runtime import deploy
    (files / 'comfy_api/latest').mkdir(parents=True)
    for name in ('main.py', 'folder_paths.py'): (files / name).write_text('')
    deploy(files, deployed, engine)
machine = dict.fromkeys(('cache', 'base', 'checkpoint', 'comfy_root', 'vdn_root', 'model_paths', 'model_root', 'encoder', 'gpu_uuid'), 'stand-in')
machine.update(ready=True, root=str(engine), python=python, comfy_python=python)
(engine / 'machine.json').write_text(json.dumps(machine), encoding='utf-8')
store = Store(home)
store.write({k: v for k, v in store.read().items() if k not in ('language', 'installation', 'setup', 'saved_at_ns')}, 'en',
            dict(root=str(files), engine=str(engine), source=str(deployed), python=python, url='http://127.0.0.1:' + port))
if hasattr(store, 'save_auto_update'): store.save_auto_update(on=False, asked=True)      # only what this check does updates anything
now = build(manifest); u.current_build = lambda: now
as_launcher()
made = desktop_shortcut.create(engine, deployed)      # on Linux its entries are read back (Computer.entry)
icons = [made['path'], made['start_menu']['path']] if os.name == 'nt' else []
print(json.dumps(icons))'''
TAKE = FROZEN + '''
manifest, package, small = sys.argv[4:7]
as_launcher()
new = candidate(manifest)
if small == 'yes':
    target = u.download(new, home, '', language='en')      # over the network, as a person gets it
    if 'overlay' not in Path(target).parts: sys.exit('it took the whole launcher: %s' % target)
else:
    import shutil
    target = u.executable_path(home, new)
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(package, target)
    if not u.verified(target, new['asset']): sys.exit('the package is not the published one')
u.launch_download(new, home, popen=lambda *a, **k: Started())
print(json.dumps(str(target)))'''
BACK = FROZEN + '''
manifest, removed = sys.argv[4:6]
from freevideo_engine import comfy_launcher_runtime as runtime, update_rollback as back
from freevideo_engine.launcher_settings import Store
installation = Store(home).read()['installation']
now, controller = build(manifest), runtime.Controller(runs)
as_launcher()
row = back.previous(home, now, fetch=True)
if back.noted(home, now) is None: sys.exit('this version is not noted, so the launcher offers no way back')
if row is None: sys.exit('no way back is offered')
print('offered', row.get('product_version'), 'to download' if back.fetchable(row) else 'on this computer', file=sys.stderr)
if removed == 'yes' and not back.fetchable(row): sys.exit('the removed version is not offered for download')
if back.fetchable(row) and not back.downloaded(home, row): u.download(back._package(row) if hasattr(back, '_package') else row['candidate'], home, '', language='en')
sys.executable = python if os.name != 'nt' else launcher
back.go(home, now, row, switch_engine=lambda source: controller.switch_source(installation, source), launch=lambda target: back.launch_row(target, home))
print(json.dumps(row['revision']))'''
AWAY = FROZEN + '''
manifest, opened = sys.argv[4:6]
import time
from freevideo_engine import comfy_launcher_runtime as runtime, update_rollback as back
from freevideo_engine.launcher_session import Session
from freevideo_engine.launcher_settings import Store, auto_update_setting
now, store = build(manifest), Store(home)
u.current_build = lambda: now
controller = runtime.Controller(runs)
controller.selection = dict(store.read()['installation'], ready=True)
as_launcher()
if os.name != 'nt': sys.executable = str(Path(bundle).parent / 'FreeVideo')      # what runs inside the mounted package
if back.noted(home, now) is None: sys.exit('this version is not noted, so the launcher offers no way back')
session = Session(runs, controller=controller, store=store, updater=u.UpdateClient(now, Path(home)), smoke=True)
if opened == 'yes':
    controller._connect()
    if controller.state.get('status') != 'open' or controller.owns_server() is not True: sys.exit('FreeVideo did not open: %s' % str(controller.state)[:1500])
print('SWITCHING', file=sys.stderr)
session.change_version('back')
end = time.monotonic() + 200
while not session.update_restarting and time.monotonic() < end:
    session._decide_waiting_version()
    if (session.version_switch or {}).get('phase') == 'failed' or session.version_refused or session.error: break
    time.sleep(.2)
print('switch', session.version_switch, 'refused', session.version_refused, 'error', session.error, 'automatic updates', auto_update_setting(), file=sys.stderr)
if not session.update_restarting:
    controller.stop_owned_server(grace=5)
    sys.exit('the switch did not happen')
print(json.dumps(session.version_switch.get('version')))'''
AUTO = FROZEN + '''
from freevideo_engine.launcher_settings import Store, auto_update_setting
if sys.argv[4:] == ['on']: Store(home).save_auto_update(on=True, asked=False)
from freevideo_engine import installed_files
from freevideo_engine.desktop_runtime import source_release
saved = Store(home).read()
installation = saved['installation']
machine = json.loads((Path(installation['engine']) / 'machine.json').read_text(encoding='utf-8'))
runs = installed_files.recorded(installation['engine'], installation['root'])['source']
print(json.dumps(dict(auto_update_setting(saved), engine=source_release(runs).get('product_version'), bound=machine.get('source') in (None, runs))))'''
ICON = FROZEN + '''
from freevideo_engine.desktop_shortcut import read_link_targets
print(json.dumps(read_link_targets(sys.argv[4:])))'''


FACTS = os.environ.get('CHECK_FACTS') == '1'      # a trial: say what happened at each step, without a verdict


class CannotTell(Exception):
    pass


class NotClosed(CannotTell):
    """A launcher this check opened runs on after everything was closed: what opens next says nothing."""


def plain(path):
    """A path without Windows' long form (\\\\?\\), written the same way each time. A launcher that a small update opened is given its folder
    in that form; compared as it stands it would not be known for one of this check's, and would stay open."""
    text = str(path)
    for long, short in (('\\\\?\\UNC\\', '\\\\'), ('\\\\?\\', '')):
        if text.upper().startswith(long):
            text = short + text[len(long):]
            break
    return os.path.normcase(os.path.normpath(text)) if text else ''


def sha(path):
    value = hashlib.sha256()
    with open(path, 'rb') as stream:
        while data := stream.read(1 << 20):
            value.update(data)
    return value.hexdigest()


def free_port():
    import socket
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def unpack(launcher, folder):
    """The source a launcher carries, as it finds it when it runs."""
    folder.mkdir(parents=True)
    if WINDOWS:
        from PyInstaller.archive.readers import CArchiveReader
        archive = CArchiveReader(str(launcher))
        for name in archive.toc:
            plain = name.replace('\\', '/')
            if plain == 'source-base.json' or plain.startswith('engine-source/'):
                (folder / plain).parent.mkdir(parents=True, exist_ok=True)
                (folder / plain).write_bytes(archive.extract(name))
        return folder
    subprocess.run([str(launcher), '--appimage-extract', 'usr/lib/FreeVideo'], cwd=folder, check=True, stdout=subprocess.DEVNULL)
    return folder / 'squashfs-root/usr/lib/FreeVideo/_internal'


class Version:
    def __init__(self, folder, work):
        self.folder, self.launcher, self.update = folder, folder / LAUNCHER, folder / UPDATE
        value = json.loads(self.update.read_text(encoding='utf-8'))
        self.name, self.revision, self.sha = value['product_version'], value['revision'], value['asset']['sha256']
        self.silent = tuple(map(int, self.name.split('.'))) < (0, 7, 0)     # it does not note itself
        if sha(self.launcher) != value['asset']['sha256']:
            raise CannotTell('%s is not the launcher its update file names' % self.launcher)
        self.bundle = unpack(self.launcher, work / 'bundles' / self.name)


class Computer:
    """One person's computer: a launcher folder, a stand-in installation, and what was opened."""

    def __init__(self, work):
        self.home, self.place, self.logs = work / 'launcher-home', work / 'my FreeVideo', work / 'logs'
        for folder in (self.home, self.place, self.logs, work / 'Temp', work / 'Documents'):
            folder.mkdir(parents=True, exist_ok=True)
        self.env = dict(os.environ, FREEVIDEO_LAUNCHER_HOME=str(self.home), FREEVIDEO_DOCUMENTS_HOME=str(work / 'Documents'),
                        TEMP=str(work / 'Temp'), TMP=str(work / 'Temp'), TMPDIR=str(work / 'Temp'), QT_QUICK_BACKEND='software',
                        CUDA_VISIBLE_DEVICES='')
        if WINDOWS:
            self.env['LOCALAPPDATA'] = str(work / 'LocalAppData')
            (work / 'LocalAppData').mkdir(exist_ok=True)
        else:
            self.env.update(APPIMAGE_EXTRACT_AND_RUN='1', QT_QPA_PLATFORM='offscreen', HOME=str(work), XDG_DATA_HOME=str(work / 'share'), XDG_CONFIG_HOME=str(work / 'config'))
        self.failed, self.told, self.icons, self.count, self.asks, self.hashes, self.silent, self.known, self.folders = [], 0, [], 0, None, {}, None, {}, set()

    def check(self, text, good, *facts):
        if FACTS:
            print('%s: %s' % (text, 'yes' if good else 'no'), *([] if good else ['|'.join(str(fact).strip().splitlines()[-1:])[-300:] for fact in facts]), flush=True)
        else:
            print('PASS' if good else 'FAIL', text, *([] if good else [str(fact)[-1500:] for fact in facts]), flush=True)
        self.told += 1
        if not good:
            self.failed.append(text)
        return good

    def code(self, version, code, *arguments):
        self.count += 1
        self.folders.add(version.folder)
        out, err = self.logs / ('code %02d.txt' % self.count), self.logs / ('code %02d.err.txt' % self.count)
        # Files, not pipes: the launcher that a switch opens keeps the pipes of the one that opened it.
        with out.open('w', encoding='utf-8') as stdout, err.open('w', encoding='utf-8') as stderr:
            done = subprocess.run([sys.executable, '-X', 'utf8', '-B', '-c', code, str(version.bundle), str(self.launcher_of(version)), str(self.home),
                                   *map(str, arguments)], env=self.env, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, timeout=400)
        done.stdout, done.stderr = (path.read_text(encoding='utf-8', errors='replace') for path in (out, err))
        return done

    def launcher_of(self, version):
        """The file that runs this version here: the one opened by hand, else the one the update kept."""
        return getattr(version, 'runs', version.launcher)

    def ledger(self):
        try:
            return json.loads((self.home / 'updates/versions.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}

    def noted_at(self):
        try:
            return (self.home / 'updates/versions.json').stat().st_mtime_ns
        except OSError:
            return 0

    def launchers(self):
        """Every process of a launcher started here, however it was started."""
        import psutil
        rows, mine = [], {os.getpid(), *(p.pid for p in psutil.Process().parents())}
        for process in psutil.process_iter():
            try:
                if process.pid not in mine and plain(process.environ().get('FREEVIDEO_LAUNCHER_HOME', '')) == plain(self.home):
                    rows.append(process)
            except (psutil.Error, OSError):
                pass
        return rows

    def left_open(self):
        """The launchers of this check that still run, told by the program itself: whatever folder they were given. (Windows)"""
        import psutil
        found, here = [], [plain(folder) + os.sep for folder in (self.home.parent, *self.folders)]
        for process in psutil.process_iter() if WINDOWS else ():
            try:
                path = process.exe()
                if Path(path).name.lower().startswith('freevideo') and plain(path).startswith(tuple(here)):
                    found.append('process %d of %d, since %s, %s' % (process.pid, process.ppid(), time.strftime('%H:%M:%S', time.gmtime(process.create_time())), path))
            except (psutil.Error, OSError):
                pass
        return found

    def all_closed(self):
        left = self.left_open()
        for _ in range(10):         # one that was ended may be listed for a moment, and one that began just now is known only a moment later
            if not left:
                return
            for process in self.launchers():
                try:
                    process.kill()
                except OSError:
                    pass
                except Exception as error:      # psutil's own, which are no OSError
                    print('NOTE not ended:', repr(error), flush=True)
            time.sleep(1)
            left = self.left_open()
        raise NotClosed('NOT CLOSED, a launcher of this check still runs: ' + '; '.join(left))

    def shown(self):
        """The packages whose launcher runs now, by the content of the file."""
        import psutil
        found = set()
        for process in self.launchers():
            try:
                path = process.exe() if WINDOWS else process.environ().get('APPIMAGE')
                if path and (path in self.hashes or Path(path).name.startswith('FreeVideo')):
                    self.hashes[path] = self.hashes.get(path) or sha(path)
                    found.add(self.hashes[path])
            except (psutil.Error, OSError):
                pass
        return found

    def close(self):
        import psutil
        for _ in range(3):      # one opens another: until none is left
            rows = self.launchers()
            for process in rows:
                try:
                    process.kill()
                except psutil.Error:
                    pass
            psutil.wait_procs(rows, timeout=20)
            time.sleep(1)
            if not self.launchers():
                self.all_closed()
                return
        raise NotClosed('NOT CLOSED, a launcher could not be ended')

    def opened(self, start):
        """The revision that runs in the end after `start`; every version notes itself at each start."""
        before = self.noted_at()
        if not WINDOWS and self.asks:
            # Linux asks which one to open when the older file is opened by hand; a person who updated says: the new one.
            path = self.home / 'updates/older-ask.json'
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps(dict(revision=self.asks.revision, choice='new', at=0)), encoding='utf-8')
        start()
        return self.settled(before)

    def settled(self, before):
        end, alone = time.monotonic() + OPENS, None
        while self.noted_at() == before and time.monotonic() < end:
            time.sleep(.5)
            if self.silent:     # nothing but its file tells that it runs: that one and no other, for ten seconds
                shown = self.shown()
                alone = (alone if alone and alone[0] == shown else (shown, time.monotonic())) if len(shown) == 1 else None
                # Another one hands over within seconds, or stays: then it is the one that opened (it notes itself only with its own engine).
                if alone and time.monotonic() - alone[1] > (10 if shown == {self.silent.sha} else 60):
                    return self.known.get(*shown, 'another package')
        if self.noted_at() == before:
            return None
        time.sleep(4)           # it may still hand over to another one
        return self.ledger().get('last')

    def file(self, path):
        return lambda: subprocess.Popen([str(path)], env=self.env, cwd=str(Path(path).parent), stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def entry(self):
        """The program the icon on a Linux desktop names now."""
        path = self.place / 'FreeVideo-engine/launcher/desktop-shortcut.json'
        self.file(json.loads(path.read_text(encoding='utf-8'))['target'])()

    def icon(self, path):
        def start():
            os.environ.update({key: self.env[key] for key in ('FREEVIDEO_LAUNCHER_HOME', 'FREEVIDEO_DOCUMENTS_HOME', 'LOCALAPPDATA', 'TEMP', 'TMP',
                                                              'QT_QUICK_BACKEND')})
            os.startfile(path)
        return start


def name_of(versions, revision):
    return next((version.name for version in versions if version.revision == revision), revision)


def open_as(computer, versions, start, how, wanted, stay=lambda: None):
    revision = computer.opened(start)
    stay()
    computer.close()
    if revision is None:
        raise CannotTell('%s: nothing noted itself in %d s' % (how, OPENS))
    return computer.check('%s opens %s' % (how, wanted.name), revision == wanted.revision, 'it opened', name_of(versions, revision))


def take(computer, by, version, small=False):
    done = computer.code(by, TAKE, version.update, version.launcher, 'yes' if small else 'no')
    if done.returncode:
        raise CannotTell('%s could not take %s: %s' % (by.name, version.name, done.stderr[-1500:]))
    if not small:
        version.runs = Path(json.loads(done.stdout.splitlines()[-1]))


def answers(url):
    from urllib.request import ProxyHandler, build_opener
    try:
        with build_opener(ProxyHandler({})).open(url, timeout=10) as reply:
            return reply.status == 200 and b'<' in reply.read(4096)
    except OSError:
        return False


def away(case, computer, versions, first, newest, mine, port):
    """Back through the launcher's own session, then every way to open FreeVideo twice, then forward again."""
    auto = case != 'old' and os.environ.get('CHECK_AUTO') != 'off'
    def setting(by):
        done = computer.code(by, AUTO)
        if done.returncode:
            raise CannotTell('the settings could not be read: ' + done.stderr[-800:])
        return json.loads(done.stdout.splitlines()[-1])
    if auto and computer.code(newest, AUTO, 'on').returncode:
        raise CannotTell('automatic updates could not be switched on')
    url, updates, before = 'http://127.0.0.1:%d' % port, computer.home / 'updates', computer.noted_at()
    done = computer.code(newest, AWAY, newest.update, 'yes' if case == 'open' else 'no')
    print('the switch said:', done.stderr.strip().splitlines()[-1:], flush=True)
    if 'SWITCHING' not in done.stderr:
        raise CannotTell('before the switch: ' + done.stderr[-1500:])
    if not computer.check('going back from %s is done' % newest.name, done.returncode == 0, done.stderr):
        return
    last = computer.settled(before)
    computer.check('going back opens ' + first.name, last == first.revision, 'it opened', name_of(versions, last))
    end = time.monotonic() + (240 if case == 'open' else 30)
    while not answers(url) and time.monotonic() < end:
        time.sleep(2)
    if case == 'open':
        computer.check('FreeVideo is open again by itself', answers(url), 'nothing answers at its address')
    else:
        computer.check('FreeVideo stays closed', not answers(url), 'it was opened')
    if case == 'old':
        def looked():
            return max((path.stat().st_mtime_ns for path in (updates / 'available.json', updates / 'update-sources.log') if path.exists()), default=0) > (updates / 'rollback.json').stat().st_mtime_ns
        end = time.monotonic() + 120
        while not looked() and time.monotonic() < end:
            time.sleep(2)
        if not looked():
            raise CannotTell('%s has not looked for updates in 120 s' % first.name)
    now = setting(newest)
    computer.check('the engine is %s too' % first.name, now['engine'] == first.name and now['bound'], now)
    if auto:
        print('NOTE automatic updates with %s: %s' % (first.name, now), flush=True)
    computer.close()
    ways = [('the downloaded file', mine)] + [(Path(path).parent.name, computer.icon(path)) for path in computer.icons]
    if not WINDOWS:
        ways.append(('the desktop icon', computer.entry))
    for again in ('', ', once more'):
        for how, start in reversed(ways):
            open_as(computer, versions, start, 'afterwards ' + how + again, first)
    take(computer, first, newest)
    open_as(computer, versions, mine, 'updated again, the downloaded file', newest, stay=lambda: time.sleep(20))
    now = setting(newest)
    computer.check('the engine is %s again' % newest.name, now['engine'] == newest.name and now['bound'], now)
    if auto:
        computer.check('automatic updates are on, as before', now['on'] is True, now)


def describe(launcher, build, folder):
    """The folder of a version that is not published yet, from its launcher and its launcher-build.json."""
    launcher, folder = Path(launcher), Path(folder)
    folder.mkdir(parents=True)
    shutil.copy2(launcher, folder / launcher.name)
    value = {k: v for k, v in json.loads(Path(build).read_text(encoding='utf-8')).items() if k != 'asset'}
    value['asset'] = dict(id=1, bytes=launcher.stat().st_size, sha256=sha(launcher))
    name = {'FreeVideo.exe': 'update-windows.json', 'FreeVideo-Mac-arm64.dmg': 'update-macos.json'}.get(launcher.name, 'update-linux.json')
    (folder / name).write_text(json.dumps(value), encoding='utf-8')


def main():
    if sys.argv[1] == 'describe':
        return describe(*sys.argv[2:5])
    if not (os.environ.get('GITHUB_ACTIONS') or os.environ.get('CHECK_OWN_PYTHON') == '1'):
        raise SystemExit('Changing versions installs FreeVideo into the Python that runs this check. Use an environment of your own and set CHECK_OWN_PYTHON=1.')
    case, work = sys.argv[1], Path(sys.argv[2]).resolve()
    if work.exists() and any(work.iterdir()):
        raise SystemExit('the work folder must be new')
    work.mkdir(parents=True, exist_ok=True)
    folders = [Path(value).resolve() for value in sys.argv[3:]]
    print('sha256 %s  %s' % (sha(folders[-1] / LAUNCHER), LAUNCHER), flush=True)
    versions = [Version(folder, work) for folder in folders]
    first, newest, middle = versions[0], versions[-1], versions[1] if len(versions) == 3 else None
    wanted = middle or first
    print(case + ':', ' -> '.join(version.name for version in versions), 'and back to', wanted.name, flush=True)
    here = work / 'Downloads'       # the file the person downloaded
    here.mkdir()
    first.runs = Path(shutil.copy2(first.launcher, here / LAUNCHER))
    computer = Computer(work)
    computer.asks = first
    try:
        port = free_port()
        computer.silent = first if first.silent else None
        computer.known = {version.sha: version.revision for version in versions}
        made = computer.code(first, INSTALL, first.update, computer.place, port)
        if made.returncode:
            raise CannotTell('the stand-in installation was not made: ' + made.stderr[-1500:])
        computer.icons = json.loads(made.stdout.splitlines()[-1])
        mine = computer.file(first.runs)
        open_as(computer, versions, mine, 'the downloaded file', first)
        if middle:
            take(computer, first, middle, small=case in ('small', 'both'))
            open_as(computer, versions, mine, 'after the first update, the downloaded file', middle)
            if case in ('small', 'both'):
                middle.runs, middle.bundle, computer.asks = first.runs, first.bundle, middle
        def newer():
            take(computer, middle or first, newest, small=case in ('both', 'new'))
            if case in ('both', 'new'):
                newest.runs, newest.bundle, computer.asks = first.runs, first.bundle, newest      # one program file carries both versions
        newer()
        open_as(computer, versions, mine, 'after the update, the downloaded file', newest)
        for path in computer.icons:
            open_as(computer, versions, computer.icon(path), 'after the update, ' + Path(path).parent.name, newest)
        if computer.failed:
            raise CannotTell('the updates before going back did not end as they should')
        if case == 'gone':
            middle.runs.unlink()
        before, done = computer.noted_at(), None
        if case in ('closed', 'open', 'old'):
            away(case, computer, versions, first, newest, mine, port)
        else:
            done = computer.code(newest, BACK, newest.update, 'yes' if case == 'gone' else 'no')
        if done and computer.check('going back from %s is offered and done' % newest.name, done.returncode == 0, done.stderr):
            end = time.monotonic() + OPENS
            while computer.noted_at() == before and time.monotonic() < end:
                time.sleep(.5)
            time.sleep(4)
            last = computer.ledger().get('last')
            computer.check('going back opens ' + wanted.name, computer.noted_at() != before and last == wanted.revision, 'it opened', name_of(versions, last))
            computer.close()
            for again in ('', ', once more'):
                open_as(computer, versions, mine, 'afterwards the downloaded file' + again, wanted)
                for path in computer.icons:
                    open_as(computer, versions, computer.icon(path), 'afterwards ' + Path(path).parent.name + again, wanted)
            if case != 'gone':
                newer()
                open_as(computer, versions, mine, 'updated again, the downloaded file', newest)
        works = computer.place / 'FreeVideo-engine/machine.json'
        computer.check('the installation is still there', works.is_file())
        verdict = 'FAIL' if computer.failed else 'PASS'
    except CannotTell as error:
        print('STOPPED', error, flush=True)
        verdict = 'CANNOT TELL'
    finally:
        try:
            computer.close()
        except CannotTell as error:
            print(error)
    if FACTS:
        print('DONE, %d answers: %d yes, %d no' % (computer.told, computer.told - len(computer.failed), len(computer.failed)) if verdict != 'CANNOT TELL' else 'NOT DONE', flush=True)
        return 0 if verdict != 'CANNOT TELL' else 2
    for text in computer.failed:
        print('failed:', text)
    print('VERDICT: ' + verdict, flush=True)
    return dict(PASS=0, FAIL=1).get(verdict, 2)


if __name__ == '__main__':
    sys.exit(main())
