"""On a Mac: opening an earlier version again loses nothing (there is no key for going back there).

    python older_app.py <work folder> <earlier folder> <new folder>

Each folder holds what a release publishes for a Mac: FreeVideo-Mac-arm64.dmg and update-macos.json. The earlier app is installed, makes
its page's own environment, and gets two works, one favourite, a canvas and two changed settings. It updates to the new app by its own
updater. Then the earlier disk image is installed over it, as a person drags it; it is opened twice; and the new app is installed again.
Each time the app stays open, its page answers, and the works, the favourite, the canvas and the settings are as they were.
All of it is done twice, each time from nothing: with an installation that has the video model, and with one that has only the engine.
No graphics card: no video is made. The last line is VERDICT: PASS, FAIL or CANNOT TELL.
With CHECK_FACTS=1 it only says what happened at each step, and is red only when the check itself did not work.
"""
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import time
import urllib.request

DMG, UPDATE = 'FreeVideo-Mac-arm64.dmg', 'update-macos.json'
LATEST = 'https://github.com/FlashML-org/FreeVideo/releases/latest/download/update-macos.json'

CODE = '''import json, os, sys, time; from pathlib import Path
code, home, place = sys.argv[1:4]
sys.path.insert(0, code)
engine, files = Path(place) / 'FreeVideo-engine', Path(place) / 'FreeVideo-files'
'''
INSTALL = CODE + '''
from freevideo_engine import installed_files
from freevideo_engine.desktop_runtime import materialize_source
from freevideo_engine.launcher_settings import Store
from freevideo_engine.macos_memory import chip_name, memory_status
(engine / 'launcher').mkdir(parents=True)
deployed = materialize_source(code, engine / 'launcher/source')
installed_files.record(files, deployed, engine)
machine = dict.fromkeys(('cache', 'base', 'checkpoint', 'comfy_root', 'vdn_root', 'model_paths', 'model_root', 'encoder', 'gpu_uuid'), 'stand-in')
machine.update(ready=True, root=str(engine), python=sys.executable, comfy_python=sys.executable, device_backend='mps',
               device_identity=dict(backend='mps', name=chip_name(), unified_ram_bytes=memory_status()['total_bytes']))     # as macos_bootstrap writes it
if sys.argv[5] == 'engine only':     # as bootstrap writes it while there is no video model
    del machine['cache']
    machine.update(video_model=False, engine_only=True)
(engine / 'machine.json').write_text(json.dumps(machine), encoding='utf-8')
store = Store(home)
values = {k: v for k, v in store.read().items() if k not in ('language', 'installation', 'setup', 'saved_at_ns')}
store.write(dict(values, model_dirs=[place + '/my models']), 'zh',
            dict(root=str(files), engine=str(engine), source=str(deployed), python=sys.executable, url='http://127.0.0.1:' + sys.argv[4]))
store.save_auto_update(on=False, asked=True)'''
MAKE = CODE + '''
from freevideo_engine.comfy_library import set_favorite
from freevideo_engine.canvas_store import CanvasStore as Canvases
for number, name in enumerate(('2026-12-01/00000000000000000000000000000001', '2026-12-02/00000000000000000000000000000002')):
    work = files / 'output/FreeVideo' / name
    work.mkdir(parents=True, exist_ok=True)
    (work / 'video.mp4').write_bytes(os.urandom(200000))
    (work / 'video.request.json').write_text(json.dumps(dict(success=True, prompt='work %d' % number, seed=number, elapsed_seconds=1.,
        geometry=dict(width=960, height=544, frames=121, fps=24))), encoding='utf-8')
set_favorite(files / 'output', '2026-12-01/00000000000000000000000000000001', True)
(engine / 'canvas').mkdir(exist_ok=True)
print(Canvases(engine / 'canvas/canvas.db')
    .create(title='My canvas', document=dict(cards=[dict(id='a', type='text', rect=dict(x=0, y=0, w=300, h=200), title='A note', text='Words of a card')])))'''
READ = CODE + '''
import hashlib, sqlite3
from freevideo_engine.launcher_settings import Store, auto_update_setting
from freevideo_engine.comfy_library import list_videos
saved = Store(home).read()
db = sqlite3.connect('file:%s?mode=ro' % (engine / 'canvas/canvas.db'), uri=True)
from freevideo_engine.canvas_store import CanvasStore as Canvases
canvases = Canvases(engine / 'canvas/canvas.db')
print(json.dumps(dict(
    works=sorted((row['id'], row['favorite'], hashlib.sha256((files / 'output/FreeVideo' / row['id'] / 'video.mp4').read_bytes()).hexdigest())
                 for row in list_videos(files / 'output')['items']),
    canvases=sorted((row['title'], [(name, card.get('title'), card.get('text')) for name, card in canvases.get(row['id'])['document']['cards'].items()])
                    for row in canvases.list()),
    whole=db.execute('pragma integrity_check').fetchone()[0],
    settings=dict(language=saved['language'], model_dirs=saved['model_dirs']))))'''
SOURCE = CODE + '''
from freevideo_engine.desktop_runtime import source_release
from freevideo_engine.launcher_settings import Store
print(json.dumps(source_release(Store(home).read()['installation']['source']).get('product_version')))'''
WHERE = CODE + '''
# Why an update stands still: what the launcher that is installed now makes of the installation, and what it wrote last.
from freevideo_engine import comfy_bridge
from freevideo_engine import comfy_launcher_runtime as runtime
from freevideo_engine.launcher_settings import Store
installation = Store(home).read()['installation']
def told(what, ask):
    try: print(what, str(ask())[:600])
    except BaseException as error: print(what, 'said no:', type(error).__name__, str(error)[:600])
told('installation():', lambda: comfy_bridge.installation(installation['source'], {'FREEVIDEO_HOME': str(engine)}) and 'ready')
def inspect():
    controller = runtime.Controller(Path(code))
    controller._inspect(dict(comfy=str(files), engine=str(engine), url=installation['url'], model_method='auto', install_image=None,
                             sampling_caches=False, model_dirs=[]))
    state = controller.state
    # 'review' and not ready is the page that waits for a person to press Install.
    return dict(status=state.get('status'), ready=(state.get('selection') or {}).get('ready'), errors=[str(e)[:200] for e in state.get('errors') or []][:3])
told('the page it stops on:', inspect)
for path in sorted([*Path(home).rglob('status.json'), *Path(home).glob('updates/*.json')]):
    told(str(path.relative_to(home)) + ':', lambda: path.read_text(encoding='utf-8', errors='replace'))'''
AUTO = CODE + '''
from freevideo_engine.launcher_settings import Store
Store(home).save_auto_update(on=True, asked=True)'''
PAGE = CODE + '''
from urllib.request import ProxyHandler, build_opener
from freevideo_engine import comfy_launcher_runtime as runtime
from freevideo_engine.launcher_session import Session
from freevideo_engine.launcher_settings import Store
runtime.Controller.ensure_shortcut = lambda self: None
installation = Store(home).read()['installation']
controller = runtime.Controller(Path(code))
controller.selection = dict(installation, ready=True)
session = Session(Path(code), controller=controller, store=Store(home), smoke=True)
try:
    controller._connect()
    state = controller.state
    if state.get('status') != 'open': sys.exit('the page did not open: %s %s' % (state.get('status'), state.get('error')))
    with build_opener(ProxyHandler({})).open(state['url'], timeout=20) as reply:
        if reply.status != 200 or b'<' not in reply.read(4096): sys.exit('the page answered %s' % reply.status)
finally:
    controller.stop_owned_server(grace=5)'''
UPDATE_APP = CODE + '''
import shutil
from freevideo_engine import launcher_update as u, mac_app_update as m
app, package = Path(sys.argv[4]), sys.argv[5]
sys.executable = str(app / 'Contents/MacOS/FreeVideo')
new = u.manifest(json.loads(Path(sys.argv[6]).read_text(encoding='utf-8')))
dmg = u.executable_path(home, new)
dmg.parent.mkdir(parents=True, exist_ok=True)
shutil.copy2(package, dmg)
if not u.verified(dmg, new['asset']): sys.exit('the package is not the published one')
(dmg.parent / 'staged.txt').write_text(str(m.prepare(dmg, m.current_app(), dmg.parent)), encoding='utf-8')
u.launch_download(new, home)'''        # as the launcher does it: the record it leaves makes the new app take the engine along


FACTS = os.environ.get('CHECK_FACTS') == '1'      # a trial: say what happened at each step, without a verdict


class CannotTell(Exception):
    pass


def sha(path):
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class Mac:
    def __init__(self, work):
        self.work, self.home, self.place = work, work / 'home', work / 'my FreeVideo'
        self.app, self.failed, self.told, self.count = work / 'Applications/FreeVideo.app', [], 0, 0
        for folder in (self.home, self.place, work / 'docs', work / 'mnt', self.app.parent, work / 'logs'):
            folder.mkdir(parents=True, exist_ok=True)
        opener = self.home / 'open.sh'
        opener.write_text('#!/bin/sh\nnohup "$1/Contents/MacOS/FreeVideo" >> "%s/app.log" 2>&1 &\n' % self.home)
        opener.chmod(0o755)
        self.env = dict(os.environ, FREEVIDEO_OPEN=str(opener), FREEVIDEO_LAUNCHER_HOME=str(self.home), FREEVIDEO_DOCUMENTS_HOME=str(work / 'docs'))

    def check(self, text, good, *facts):
        if FACTS:
            print('%s: %s' % (text, 'yes' if good else 'no'), *([] if good else ['|'.join(str(fact).strip().splitlines()[-1:])[-300:] for fact in facts]), flush=True)
        else:
            print('PASS' if good else 'FAIL', text, *([] if good else [str(fact)[-1500:] for fact in facts]), flush=True)
        self.told += 1
        if not good:
            self.failed.append(text)
        return good

    def code(self, code, *arguments, timeout=900):
        """By the code of the app that is installed now."""
        self.count += 1
        out, err = (self.work / 'logs' / ('%02d.%s' % (self.count, name)) for name in ('out', 'err'))
        with out.open('w') as stdout, err.open('w') as stderr:
            done = subprocess.run([sys.executable, '-X', 'utf8', '-B', '-c', code, str(self.app / 'Contents/Resources/engine-source'), str(self.home),
                                   str(self.place), *map(str, arguments)], env=self.env, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, timeout=timeout)
        done.stdout, done.stderr = out.read_text(errors='replace'), err.read_text(errors='replace')
        return done

    def value(self, code):
        done = self.code(code)
        return json.loads(done.stdout.splitlines()[-1]) if done.returncode == 0 else 'not read: ' + done.stderr[-800:]

    def install(self, dmg):
        shutil.rmtree(self.app, ignore_errors=True)
        subprocess.run(['hdiutil', 'attach', '-nobrowse', '-readonly', '-quiet', '-mountpoint', str(self.work / 'mnt'), str(dmg)], check=True)
        try:
            subprocess.run(['ditto', str(self.work / 'mnt/FreeVideo.app'), str(self.app)], check=True)
        finally:
            subprocess.run(['hdiutil', 'detach', '-quiet', str(self.work / 'mnt')])

    def version(self):
        try:
            return plistlib.loads((self.app / 'Contents/Info.plist').read_bytes())['CFBundleShortVersionString']
        except (OSError, ValueError, KeyError):
            return None

    def running(self):
        return subprocess.run(['pgrep', '-f', str(self.app) + '/Contents/MacOS/'], capture_output=True, text=True).stdout.split()

    def close(self):
        for _ in range(20):
            rows = self.running() + subprocess.run(['pgrep', '-f', str(self.place) + '/'], capture_output=True, text=True).stdout.split()
            rows = [pid for pid in rows if int(pid) != os.getpid()]
            if not rows:
                return
            subprocess.run(['kill', *rows], capture_output=True)
            time.sleep(1)
        raise CannotTell('the app could not be closed')

    def opens(self, how, wanted):
        log = self.home / 'app.log'
        start = log.stat().st_size if log.is_file() else 0
        subprocess.Popen([self.env['FREEVIDEO_OPEN'], str(self.app)], env=self.env)
        end = time.monotonic() + 60
        while not self.running() and time.monotonic() < end:
            time.sleep(1)
        time.sleep(25)
        good = self.check('%s opens %s and stays open' % (how, wanted), bool(self.running()) and self.version() == wanted, self.version(), self.running())
        said = log.read_bytes()[start:].decode(errors='replace') if log.is_file() else ''
        good = self.check('%s says no error' % how, 'Traceback' not in said, said[said.find('Traceback'):][:1500]) and good
        self.close()
        return good

    def whole(self, when, wanted):
        now = self.value(READ)
        self.check('%s the works, the favourite, the canvas and the settings are as they were' % when, now == wanted, now, wanted)

    def page(self, how):
        done = self.code(PAGE)
        self.close()
        return self.check('%s its page opens' % how, done.returncode == 0, done.stderr)


def free_port():
    import socket
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


KINDS = ('with the video model', 'engine only')


def main():
    work, old, new = (Path(value).resolve() for value in sys.argv[1:4])
    if work.exists() and any(work.iterdir()):
        raise SystemExit('the work folder must be new')
    print('sha256 %s  %s' % (sha(new / DMG), DMG), flush=True)
    published = {folder: json.loads((folder / UPDATE).read_text(encoding='utf-8')) for folder in (old, new)}
    earlier, newest = (published[folder]['product_version'] for folder in (old, new))
    print('%s -> %s, then %s again' % (earlier, newest, earlier), flush=True)
    results = {}
    for number, kind in enumerate(KINDS, 1):
        print('== an installation %s' % kind, flush=True)
        results[kind] = one(work / str(number), old, new, published, earlier, newest, kind)
    if FACTS:
        return 0 if 'CANNOT TELL' not in results.values() else 2
    for kind, verdict in results.items():
        print('%s: %s' % (kind, verdict), flush=True)
    verdict = next((bad for bad in ('FAIL', 'CANNOT TELL') if bad in results.values()), 'PASS')
    print('VERDICT: ' + verdict, flush=True)
    return dict(PASS=0, FAIL=1).get(verdict, 2)


def one(work, old, new, published, earlier, newest, kind):
    mac = Mac(work)
    try:
        for folder, value in published.items():
            if sha(folder / DMG) != value['asset']['sha256']:
                raise CannotTell('%s is not the disk image its update file names' % folder)
        mac.install(old / DMG)
        for name, code, arguments in (('the installation', INSTALL, (free_port(), kind)), ('the works', MAKE, ())):
            done = mac.code(code, *arguments)
            if done.returncode:
                raise CannotTell(name + ' was not made: ' + done.stderr[-1500:])
        before = mac.value(READ)
        if not isinstance(before, dict) or len(before['works']) != 2 or [row[1] for row in before['works']] != [True, False] or before['canvases'] != [['My canvas', [['a', 'A note', 'Words of a card']]]]:
            raise CannotTell('what was made is not read back: %s' % before)
        if not (mac.opens('at first the app', earlier) and mac.page('at first')):
            raise CannotTell('the earlier version does not work here by itself')

        done = mac.code(UPDATE_APP, mac.app, new / DMG, new / UPDATE)
        if done.returncode:
            raise CannotTell('the update was not started: ' + done.stderr[-1500:])
        end = time.monotonic() + 300
        while (mac.version() != newest or mac.value(SOURCE) != newest) and time.monotonic() < end:
            time.sleep(5)
        time.sleep(10)
        engine = mac.value(SOURCE)
        mac.close()
        if (mac.version(), engine) != (newest, newest):
            said = mac.code(WHERE)
            print('WHERE', (said.stdout + said.stderr[-800:]).strip().replace('\n', '\nWHERE '), flush=True)
            raise CannotTell('the update did not come: launcher %s, engine %s' % (mac.version(), engine))
        mac.opens('after the update the app', newest)
        mac.page('after the update')
        print('the engine after the update is', mac.value(SOURCE), flush=True)
        if mac.failed:
            raise CannotTell('the update did not end as it should')
        mac.whole('after the update', before)       # what is lost here is lost: this one fails

        mac.install(old / DMG)
        for how in ('installed again, the earlier app', 'the next start', 'the start after it'):
            mac.opens(how, earlier)
        mac.page('installed again,')
        mac.whole('after that', before)
        engine = mac.value(SOURCE)
        print('NOTE with the earlier app: launcher %s and the engine %s' % (mac.version(), engine), flush=True)
        if engine not in (earlier, newest):
            raise CannotTell('which engine is in use could not be read')

        mac.install(new / DMG)
        mac.opens('the new app installed again', newest)
        mac.page('then')
        mac.whole('in the end', before)

        # Told, not judged: with automatic updates on, as they are at first.
        try:
            with urllib.request.urlopen(LATEST, timeout=30) as reply:
                online = json.load(reply).get('product_version')
        except (OSError, ValueError) as error:
            online = 'not read (%s)' % error
        print('NOTE the version offered online now is', online, flush=True)
        if kind != KINDS[0]:
            pass        # told once
        elif online == earlier:
            print('NOTE so what automatic updates do with %s cannot be seen before the release' % earlier, flush=True)
        else:
            mac.install(old / DMG)
            mac.code(AUTO)
            for _ in range(2):
                subprocess.Popen([mac.env['FREEVIDEO_OPEN'], str(mac.app)], env=mac.env)
                end = time.monotonic() + 300
                while mac.version() == earlier and time.monotonic() < end:
                    time.sleep(5)
                time.sleep(20)
                mac.close()
            print('NOTE with automatic updates on, after two starts of %s: launcher %s, engine %s' % (earlier, mac.version(), mac.value(SOURCE)), flush=True)
        verdict = 'FAIL' if mac.failed else 'PASS'
    except CannotTell as error:
        print('STOPPED', error, flush=True)
        verdict = 'CANNOT TELL'
    except Exception:
        import traceback
        traceback.print_exc()
        verdict = 'CANNOT TELL'
    try:
        mac.close()
    except CannotTell as error:
        print(error)
    if FACTS:
        print('DONE, %d answers: %d yes, %d no' % (mac.told, mac.told - len(mac.failed), len(mac.failed)) if verdict != 'CANNOT TELL' else 'NOT DONE', flush=True)
        return verdict
    for text in mac.failed:
        print('failed:', text)
    return verdict


if __name__ == '__main__':
    sys.exit(main())
