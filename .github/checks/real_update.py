"""After a release: the official earlier launcher updates by itself, from the real addresses.

    python real_update.py <work folder> <earlier folder>

The earlier folder holds what that release published for this system (see back_check.py). Its launcher is opened with automatic
updates on, and nothing answers in its place: it asks which version is the latest, downloads it, closes and opens it. Then
every way a person opens FreeVideo opens the new version, the engine is the new one too, the page opens, and two works, a canvas
and the settings are as they were. The installation is a stand-in without models: no video is made.
The last line is VERDICT: PASS, FAIL or CANNOT TELL (something of the check itself did not work)."""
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
            computer.close()
            computer.asks = new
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
        verdict = 'FAIL' if computer.failed else 'PASS'
    except CannotTell as error:
        print('STOPPED', error, flush=True)
    except Exception:
        import traceback
        traceback.print_exc()
    for text in computer.failed if computer else ():
        print('failed:', text)
    print('VERDICT: ' + verdict, flush=True)
    return dict(PASS=0, FAIL=1).get(verdict, 2)


if __name__ == '__main__':
    sys.exit(main())
