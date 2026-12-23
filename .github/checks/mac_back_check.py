"""Going back to the previous version on a Mac, with the disk images themselves.

    python mac_back_check.py kept <work folder> <earlier folder> <new folder>
    python mac_back_check.py fetched <work folder> <folder of the one before it> <earlier folder> <new folder>

Each folder holds what a release publishes for a Mac: FreeVideo-Mac-arm64.dmg and update-macos.json. The earlier app is installed and
opened, with a stand-in installation, two works, a canvas and changed settings; it updates to the new app by its own updater. The
new app runs until it has put the earlier one aside. Then the new launcher's own session goes back.

  kept     the earlier app is still aside: it comes back without the network.
  fetched  it was removed since: it is downloaded again. That is offered for a version that came as an update itself, so the walk
           begins one version before; the earlier one must be published.

The earlier app must be in its place with its own engine, open by itself, stay at the next two starts, answer with its page, and
find the works, the canvas and the settings as they were. Then the new app is taken again and must open.
No graphics card: no video is made. The last line is VERDICT: PASS, FAIL or CANNOT TELL."""
import json
import os
from pathlib import Path
import shutil
import sys
import time

from older_app import CODE, DMG, INSTALL, KINDS, MAKE, READ, SOURCE, UPDATE, UPDATE_APP, CannotTell, Mac, free_port, sha

SETTLES = 150      # the new app puts the earlier one aside for going back after it has run for a minute
NOTED = CODE + '''
rows = json.loads((Path(home) / 'updates/versions.json').read_text(encoding='utf-8'))
print(json.dumps(rows.get('last')))'''
# The engine a start really uses is the installation's own record; the launcher's settings follow at a later save.
ENGINE = CODE + '''
from freevideo_engine import installed_files
from freevideo_engine.desktop_runtime import source_release
runs = installed_files.recorded(engine, files)['source']
bound = json.loads((engine / 'machine.json').read_text(encoding='utf-8')).get('source') in (None, runs)
print(json.dumps(source_release(runs).get('product_version') if bound else 'the engine and the record differ'))'''
# The launcher's own key: the session of the app that is installed now, as inside it.
AWAY = CODE + '''
from freevideo_engine import comfy_launcher_runtime as runtime, launcher_update as u, update_rollback as back
from freevideo_engine.launcher_session import Session
from freevideo_engine.launcher_settings import Store
app, manifest, wanted = Path(sys.argv[4]), sys.argv[5], sys.argv[6]
value = json.loads(Path(manifest).read_text(encoding='utf-8'))
now = u.build_identity({k: v for k, v in value.items() if k != 'asset'})
u.current_build = lambda: now
store = Store(home)
controller = runtime.Controller(Path(code))
controller.selection = dict(store.read()['installation'], ready=True)
sys._MEIPASS = str(Path(code).parent)       # where the app finds its own files
sys.frozen, sys.executable = True, str(app / 'Contents/MacOS/FreeVideo')
if back.noted(home, now) is None: sys.exit('this version is not noted, so the launcher offers no way back')
row = back.previous(home, now, fetch=True)
if row is None: sys.exit('no way back is offered')
print('offered', row.get('product_version'), 'to download' if back.fetchable(row) else 'on this computer', file=sys.stderr)
if back.fetchable(row) != (wanted == 'fetched'): sys.exit('the earlier app is not where this case needs it')
session = Session(Path(code), controller=controller, store=store, updater=u.UpdateClient(now, Path(home)), smoke=True)
end = time.monotonic() + 90
while session.updater.busy and time.monotonic() < end: time.sleep(.2)      # it may be asking for updates, as at every start
session.change_version('back')
end = time.monotonic() + 600
while not session.update_restarting and time.monotonic() < end:
    session._decide_waiting_version()
    if (session.version_switch or {}).get('phase') == 'failed' or session.version_refused or session.error: break
    time.sleep(.2)
print('switch', session.version_switch, 'refused', session.version_refused, 'error', session.error, file=sys.stderr)
if not session.update_restarting: sys.exit('the switch did not happen')'''


def until(seconds, good):
    end = time.monotonic() + seconds
    while not good():
        if time.monotonic() > end:
            return False
        time.sleep(3)
    return True


def update(mac, new, newest):
    done = mac.code(UPDATE_APP, mac.app, new / DMG, new / UPDATE)
    if done.returncode:
        raise CannotTell('the update was not started: ' + done.stderr[-1500:])
    if not until(300, lambda: mac.version() == newest and mac.value(SOURCE) == newest):
        raise CannotTell('the update did not come: launcher %s, engine %s' % (mac.version(), mac.value(SOURCE)))


def walk(mac, case, folders, published):
    first, old, new = folders[0], folders[-2], folders[-1]
    earlier, newest = (published[folder]['product_version'] for folder in (old, new))
    mac.install(first / DMG)
    for name, code, arguments in (('the installation', INSTALL, (free_port(), KINDS[0])), ('the works', MAKE, ())):
        done = mac.code(code, *arguments)
        if done.returncode:
            raise CannotTell(name + ' was not made: ' + done.stderr[-1500:])
    before = mac.value(READ)
    if not isinstance(before, dict) or len(before['works']) != 2:
        raise CannotTell('what was made is not read back: %s' % before)
    if not mac.opens('at first the app', published[first]['product_version']):
        raise CannotTell('the earlier version does not work here by itself')
    if first != old:
        update(mac, old, earlier)
        until(60, lambda: mac.value(NOTED) == published[old]['revision'])
        time.sleep(20)       # the swap watches a new app for 15 s
        mac.close()
        if not mac.opens('after the first update the app', earlier):
            raise CannotTell('the first update did not end as it should')
    update(mac, new, newest)
    began = time.monotonic()
    aside = lambda: [path for path in mac.app.parent.glob('.FreeVideo-earlier.noindex/*/FreeVideo.app') if (path / 'Contents/Info.plist').is_file()]
    settled = until(SETTLES, lambda: len(aside()) == 1 and mac.value(NOTED) == published[new]['revision'])
    print('   after %d s' % (time.monotonic() - began), flush=True)
    if not mac.check('the new app keeps the earlier one for going back', settled, aside(), mac.value(NOTED)):
        return
    mac.close()
    if case == 'fetched':
        for path in aside():
            shutil.rmtree(path.parent)       # inside the work folder of this check
    done = mac.code(AWAY, mac.app, new / UPDATE, case)
    print('   ' + done.stderr.strip().replace('\n', '\n   ')[-1500:], flush=True)
    if not mac.check('going back is offered and done', done.returncode == 0, done.stderr):
        return
    came = until(180, lambda: mac.version() == earlier and mac.running() and mac.value(NOTED) == published[old]['revision'])
    mac.check('the earlier app opens by itself', came, mac.version(), mac.running(), mac.value(NOTED))
    time.sleep(20)       # the swap watches it for 15 s and puts the new one back when it does not stay
    mac.check('it stays', mac.version() == earlier and bool(mac.running()), mac.version(), mac.running())
    mac.check('its own engine is in use', mac.value(ENGINE) == earlier, mac.value(ENGINE))
    mac.close()
    for how in ('the next start', 'the start after it'):
        mac.opens(how, earlier)
    mac.page('gone back,')
    mac.whole('after that', before)
    update(mac, new, newest)
    time.sleep(20)
    mac.close()
    mac.opens('updated again, the app', newest)
    mac.page('updated again,')
    mac.whole('in the end', before)


def main():
    case = sys.argv[1]
    work, *folders = (Path(value).resolve() for value in sys.argv[2:])
    if len(folders) != dict(kept=2, fetched=3).get(case) or work.exists() and any(work.iterdir()):
        raise SystemExit('kept and two versions, or fetched and three; and a new work folder')
    new = folders[-1]
    print('sha256 %s  %s' % (sha(new / DMG), DMG), flush=True)
    published = {folder: json.loads((folder / UPDATE).read_text(encoding='utf-8')) for folder in folders}
    print(case + ':', ' -> '.join(published[folder]['product_version'] for folder in folders), 'and back', flush=True)
    mac = Mac(work)
    try:
        for folder, value in published.items():
            if sha(folder / DMG) != value['asset']['sha256']:
                raise CannotTell('%s is not the disk image its update file names' % folder)
        walk(mac, case, folders, published)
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
    for text in mac.failed:
        print('failed:', text)
    print('VERDICT: ' + verdict, flush=True)
    return dict(PASS=0, FAIL=1).get(verdict, 2)


if __name__ == '__main__':
    sys.exit(main())
