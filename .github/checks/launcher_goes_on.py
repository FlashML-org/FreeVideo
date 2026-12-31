"""Three things the launcher did not go on after, or did not say, with the code of this package on a real Windows.

    python launcher_goes_on.py window <folder of the release before> <folder of this package> <new empty folder>
    python launcher_goes_on.py cut <folder of a release two back> <folder of the release before> <folder of this package> <new empty folder>
    python launcher_goes_on.py away          lets the network through again where `cut` was ended in the middle

window  the launcher's own window, on the screen, clicked in:
          an earlier fault (the browser could not be opened) is still shown while an installation waits to be agreed to: ticking the box
          and pressing Install must start it. The release before must not, or this shows nothing.
          the launcher itself, as it was downloaded, and a picture are dropped on the box for offline packages of the environment and on
          the one of the models: the line under the box must name the file and say what it is, and no import may start.
cut     an update that nobody asked for is being fetched when the network goes away, and stays away for more attempts than the release
        before made. It comes back: the file must be fetched to its end, from where it was, and the launcher close for it, with nobody
        pressing anything. The release before must have given up, or this shows nothing.

`cut` is only for a computer that is thrown away afterwards, and stops at once anywhere but on GitHub's: Windows' own firewall is turned on
and refuses curl and this Python the way out. The rest of the computer keeps its network. An answer that does come through is CANNOT TELL.

What stands in: the part that installs is a stand-in that only notes that it was asked, nothing is installed. The mouse and the dropped files
are given to the window by Qt, not by a hand. In `cut` this package's code has the place of a launcher two releases back, as nothing newer
is published; the whole launcher is fetched where a small update would do, whose file is fetched the same way; curl is held to 10 MB a
second, or the file would be there before the network can go; and the first wait between two attempts is 3 seconds in place of 60, with the
rest growing from it as they do.

Needs: a desktop, PySide6, psutil; back_check.py, older_app.py and real_update.py beside this file. `cut` needs a network and an
administrator. The last line is VERDICT: PASS, FAIL or CANNOT TELL; 0 for PASS alone."""
import json
import os
from pathlib import Path
import subprocess
import sys

from back_check import FROZEN, INSTALL, CannotTell, Version, free_port
from real_update import Desk, online

RULE = 'FreeVideoCheck'
WINDOWS = os.name == 'nt'

WINDOW = FROZEN + r'''
import time
from unittest.mock import Mock, patch
pictures = Path(sys.argv[4])
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from freevideo_engine import launcher_session
from freevideo_engine.launcher_settings import Store
from freevideo_engine.modern_launcher import create_ui
for name, value in (('freevideo_engine.windows_ux.browser_routes', []), ('freevideo_engine.graphics_card.cards', None),
                    ('freevideo_engine.launcher_session.Session.auto_update_due', False)):
    patch(name, return_value=value).start()
if os.name != 'nt': patch('freevideo_engine.launcher_session.runtime_packages_supported', return_value=True).start()
controller = Mock(state={'status': 'idle'}, busy=False, selection=None, section=None)
controller.restore.return_value = False
controller.terminal_sources.return_value = []
s = launcher_session.Session(runs, controller=controller, store=Store(home), smoke=True)
app, engine, window, bridge = create_ui(s)
bridge.timer.stop()
window.resize(1100, 860)

def pump(times=2):
    for _ in range(times):
        bridge.refresh(); QTest.qWait(60); app.processEvents()

def item(name):
    left = [window.contentItem()]
    while left:
        one = left.pop()
        if one.objectName() == name: return one
        left += one.childItems()

def middle(name):
    one = item(name)
    return one.mapToScene(QPointF(one.width() / 2, one.height() / 2))

def corners(one):
    return [one.mapToScene(QPointF(x, y)) for x in (1, one.width() - 1) for y in (1, one.height() - 1)] + [one.mapToScene(QPointF(one.width() / 2, one.height() / 2))]

def reveal(one):
    # Scrolled to, as a person does before dropping something on it: on a small screen it lies under the keys at the foot.
    up = one.parentItem()
    while up is not None:
        if up.property('contentY') is not None and up.property('contentHeight') is not None:
            top = one.mapToItem(up.property('contentItem'), QPointF(0, 0)).y() - (up.height() - one.height()) / 2
            up.setProperty('contentY', max(0.0, min(top, up.property('contentHeight') - up.height())))
        up = up.parentItem()
    pump()

def lies_on(one, at):
    # What is seen or takes the mouse. An empty area does neither, as the place of a page that is not shown; what is in it may.
    if not one.isVisible() or not one.opacity(): return False
    if one.contains(one.mapFromScene(at)):
        if one.flags() & (QQuickItem.ItemHasContents | QQuickItem.ItemAcceptsDrops) or one.acceptedMouseButtons() != Qt.NoButton: return True
    elif one.clip(): return False
    return any(lies_on(inside, at) for inside in one.childItems())

def in_sight(one):
    # Whole on the window: nothing cuts it off, and nothing that is drawn after it lies on it.
    points, below, up = corners(one), one.parentItem(), one.parentItem().parentItem()
    holds = lambda area, at: area.contains(area.mapFromScene(at))
    if not all(holds(window.contentItem(), at) for at in points): return False
    while up is not None:
        if up.clip() and not all(holds(up, at) for at in points): return False
        rows = up.childItems()
        for other in rows:
            later = (other.z(), rows.index(other)) > (below.z(), rows.index(below))
            if later and any(lies_on(other, at) for at in points): return False
        below, up = up, up.parentItem()
    return True

def click(name):
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, middle(name).toPoint())
    pump()

def language(name):
    s.language = name; s._ui_language = (None, None)

def picture(name):
    window.grabWindow().save(str(pictures / (name + '.png')))

def text(name):
    one = item(name)
    return str(one.property('text') or '').replace('\u2060', '').replace('\u00a0', ' ') if one is not None and one.isVisible() else ''

said = dict(platform=app.platformName(), shown=window.isVisible())
language('en'); s.page = 'progress'; pump()
controller.state = dict(status='review', errors=[], plan={'model_download_bytes': 2**30})
s.browser_error = 'FreeVideo is ready, but the browser could not be opened.'
pump()
said['fault_shown'] = s.browser_error in str(window.property('failureText') or '') + str(s.snapshot().get('failure') or '')
click('installConsent')
said['ticked'] = bool(item('installConsent').property('checked'))
controller.run.reset_mock()
picture('earlier-fault')
click('primaryButton')
said['asked'] = [list(map(str, call.args)) for call in controller.run.call_args_list]

controller.state, s.browser_error = dict(status='idle'), ''
s.form.update(environment_method='manual', model_method='manual', new_comfy=True)
drawn = pictures / 'a picture.png'
window.grabWindow().save(str(drawn))
said['dropped'] = []
window.resize(1100, 1000)
for page, box, notice in (('comfy', 'runtimeDrop', 'runtimeImportNotice'), ('models', 'packageDrop', 'offlineImportNotice')):
    for file in (Path(launcher), drawn):
        for spoken in ('en', 'zh'):
            language(spoken); s.page = page; s.action_notice = ''; s.error = ''; window.setProperty('pane', 'page'); pump(3)
            row = dict(box=box, file=file.name, language=spoken, there=item(box) is not None and item(box).isVisible())
            if row['there']:
                reveal(item(box))
                at, data = middle(box), QMimeData()
                data.setUrls([QUrl.fromLocalFile(str(file))])
                row['in_sight'] = in_sight(item(box))
                app.sendEvent(window, QDragEnterEvent(at.toPoint(), Qt.CopyAction, data, Qt.LeftButton, Qt.NoModifier))
                row['takes'] = bool(item(box).property('containsDrag'))
                app.sendEvent(window, QDropEvent(at, Qt.CopyAction, data, Qt.LeftButton, Qt.NoModifier))
                pump(3)
                end = time.monotonic() + 60
                while s.importer is not None and s.importer.busy and time.monotonic() < end: pump()
                state = dict(s.importer.state) if s.importer is not None else {}
                row.update(notice=text(notice), importer=state.get('status', 'idle'), error=str(state.get('error') or s.error or ''))
                picture('%s-%s-%s' % (box, 'launcher' if file != drawn else 'picture', spoken))
            said['dropped'].append(row)
print(json.dumps(said))
sys.stdout.flush()
os._exit(0)'''

CUT = FROZEN + r'''
import shutil, subprocess, time, urllib.request
import psutil
sys.path.insert(0, sys.argv[5])
from launcher_goes_on import block, let_through
from freevideo_engine import comfy_launcher_runtime as runtime, network, source_update
from freevideo_engine.launcher_session import Session
from freevideo_engine.launcher_settings import Store
now, store, gives_up = build(sys.argv[4]), Store(home), sys.argv[6] == 'gives up'
u.current_build = lambda: now
u.RETRY_SECONDS = 3
source_update.try_download = lambda *args, **kwargs: None
plain_command, closed = network.curl_command, []

def held(*args, **kwargs):
    command = plain_command(*args, **kwargs) + ['--limit-rate', '10M']
    return command + ['--proxy', 'http://127.0.0.1:9', '--noproxy', ''] if closed and os.name != 'nt' else command
network.curl_command = held

def curls():
    rows = []
    for process in psutil.process_iter(['name', 'exe']):
        try:
            if str(process.info['name']).lower() in ('curl', 'curl.exe') and process.ppid() == os.getpid(): rows.append(process)
        except psutil.Error: pass
    return rows

def through():
    """Whether anything still gets out, by either way the launcher fetches with."""
    answers = subprocess.run([network.curl_executable(dict(os.environ)), '-sS', '-m', '10', '-o', os.devnull, 'https://github.com'] + (
        ['--proxy', 'http://127.0.0.1:9'] if closed and os.name != 'nt' else []), capture_output=True).returncode == 0
    try: urllib.request.urlopen('https://github.com', timeout=10).close(); python_too = True
    except OSError: python_too = False
    return answers or (python_too and os.name == 'nt')

def fetched():
    sizes = [path.stat().st_size for path in (Path(home) / 'updates').rglob('*.partial') if path.is_file()]
    return max(sizes, default=0)

controller = runtime.Controller(runs)
controller.selection = dict(store.read()['installation'], ready=True)
as_launcher()
if os.name != 'nt': sys.executable = str(Path(bundle).parent / 'FreeVideo')
session = Session(runs, controller=controller, store=store, updater=u.UpdateClient(now, Path(home)), smoke=True)
session.set_auto_update(on=True, asked=True)
session.updater.run('check', background=True)
began, seen, at_cut, least, back, stopped = time.monotonic(), [], None, None, False, False
clock = lambda: round(time.monotonic() - began, 1)
def note(*text): print(clock(), *text, file=sys.stderr, flush=True)
try:
    while not session.update_restarting and clock() < 340:
        session.tick()
        row = dict(session.updater.state)
        mark = (row.get('status'), session.updater.failures, bool(row.get('retry_at')))
        if not seen or seen[-1] != mark:
            seen.append(mark); note(*mark, row.get('error') or '')
        size = fetched()
        if at_cut is None and size >= 20 << 20:
            closed.append(True)
            running = curls()
            block({python, sys._base_executable, network.curl_executable(dict(os.environ)), shutil.which('curl'), *(p.info['exe'] for p in running)})
            time.sleep(1); one = fetched(); time.sleep(3); at_cut = fetched()
            note('the network is gone at', at_cut, 'and what was under way', 'went on' if at_cut > one and running else 'stood still')
            if at_cut > one or os.name != 'nt':     # a connection that was let through before may be kept by Windows: it is broken off
                for process in curls(): process.kill()
                time.sleep(.5); at_cut = fetched()
            if through(): note('something still gets out'); break
            least = at_cut
        elif at_cut is not None:
            if size or not back: least = min(least, size)
            if row.get('status') == 'error' and not session.updater.busy and not session.updater.retry:
                stopped = True; note('it does not try again'); break
            if not back and session.updater.failures >= 5 and not session.updater.busy:
                if gives_up: break
                let_through(); closed.clear(); back = True; note('the network is back, kept', size)
        time.sleep(.2)
finally:
    let_through()
print(json.dumps(dict(closed_for_it=bool(session.update_restarting), cut_at=at_cut, least=least, back=back, gave_up=stopped, failures=max((m[1] for m in seen), default=0),
                      tried_out=closed == [True] and least is None, seconds=clock(), error=str(session.updater.state.get('error') or session.error or ''))))
sys.stdout.flush()
os._exit(0)'''

bad = []


def say(good, text):
    print('PASS' if good else 'FAIL', text, flush=True)
    if not good:
        bad.append(text)
    return good


def netsh(*words):
    return subprocess.run(['netsh', 'advfirewall', *words], capture_output=True, encoding='utf-8', errors='replace')


def block(programs):
    if not WINDOWS:
        return      # tried elsewhere, the launcher's curl is led to a place where nobody answers
    if netsh('set', 'allprofiles', 'state', 'on').returncode:
        raise SystemExit('the firewall could not be turned on')
    # By the name asked for and by the file behind it: a folder may only lead to another one.
    for program in sorted({name for path in programs if path for name in (str(path), os.path.realpath(path))}):
        done = netsh('firewall', 'add', 'rule', 'name=' + RULE, 'dir=out', 'action=block', 'program=' + program, 'enable=yes', 'profile=any')
        if done.returncode:
            raise SystemExit('a rule was not made: ' + done.stdout[-300:])


def let_through():
    if WINDOWS:
        netsh('firewall', 'delete', 'rule', 'name=' + RULE)     # also where there is none


def last(done, what):
    rows = done.stdout.strip().splitlines()
    if done.returncode or not rows:
        raise CannotTell(what + ' did not answer: ' + done.stderr[-2500:])
    return json.loads(rows[-1])


def seen(version, work):
    computer, pictures = Desk(work / ('computer ' + version.name)), work / 'pictures' / version.name
    pictures.mkdir(parents=True)
    said = last(computer.code(version, WINDOW, pictures), 'the window of ' + version.name)
    print(version.name, json.dumps(said, ensure_ascii=False, indent=1), flush=True)
    if WINDOWS and said['platform'] != 'windows' or not said['shown']:
        raise CannotTell('there is no window on the screen')
    if not said['ticked'] or not said['fault_shown']:
        raise CannotTell('%s: the box is not ticked or the fault is not there' % version.name)
    return said


def window(before, package, work):
    old, new = seen(before, work), seen(package, work)
    if old['asked']:
        raise CannotTell('%s starts it too: this is not what held the key' % before.name)
    say(['install', 'True'] in new['asked'], 'an earlier fault is still shown: ticked and pressed, Install starts')
    words = {('launcher', 'en'): 'is the FreeVideo installer, not an offline package', ('launcher', 'zh'): '是 FreeVideo 的安装程序，不是离线包',
             ('picture', 'en'): 'is not an offline package. Choose the .zip file you downloaded.', ('picture', 'zh'): '不是离线包。请选择下载好的 .zip 文件。'}
    hidden = [row['box'] for row in new['dropped'] if row['there'] and not row['in_sight']]
    if hidden:
        raise CannotTell('the box is not whole on this screen, so nothing could be dropped on it: ' + ', '.join(sorted(set(hidden))))
    for row in new['dropped']:
        kind = 'launcher' if row['file'] == package.launcher.name else 'picture'
        named = row['there'] and row['takes'] and row['notice'].startswith(row['file']) and words[kind, row['language']] in row['notice']
        say(named and row['importer'] == 'idle' and not row['error'], '%s dropped on %s, %s: it is named there and nothing is imported' % (row['file'], row['box'], row['language']))
    say(len(new['dropped']) == 8, 'both files on both boxes in both languages')


def cut(earlier, before, package, work):
    offered = online()['product_version']
    print('%s, then %s, in the place of %s; offered online now: %s' % (before.name, package.name, earlier.name, offered), flush=True)
    if offered in (earlier.name, package.name):
        raise CannotTell('the version offered online is not one between the two')

    def walk(version, how):
        computer = Desk(work / ('computer ' + version.name))
        try:
            made = computer.code(earlier, INSTALL, earlier.update, computer.place, free_port())
            if made.returncode:
                raise CannotTell('the stand-in installation was not made: ' + made.stderr[-1500:])
            done = computer.code(version, CUT, earlier.update, Path(__file__).resolve().parent, how)
        finally:
            let_through()
            computer.close()        # the version that was fetched is open by now
        print(version.name + ':', done.stdout[-1500:].strip(), done.stderr[-5000:].strip(), sep='\n', flush=True)
        row = last(done, version.name)
        if row['tried_out'] or not row['cut_at']:
            raise CannotTell('%s: the network was not gone while the file was fetched' % version.name)
        return row
    old = walk(before, 'gives up')
    if not old['gave_up'] or old['failures'] < 2:       # stopped at its first attempt, it stopped for something else
        raise CannotTell('%s does not give up after some attempts: this is not what stopped it' % before.name)
    new = walk(package, 'goes on')
    say(new['back'] and new['failures'] > old['failures'], 'it still tries after the %d attempts at which %s gave up' % (old['failures'], before.name))
    say(new['least'] >= new['cut_at'], 'what was fetched before is kept (%d of %d bytes)' % (new['least'], new['cut_at']))
    say(new['closed_for_it'], 'the network is back: the file is fetched to its end and the launcher closes for it, with nobody pressing anything')


def main():
    if sys.argv[1:] == ['away']:
        return let_through()
    way, work = sys.argv[1], Path(sys.argv[-1]).resolve()
    if way not in ('window', 'cut') or len(sys.argv) != dict(window=5, cut=6)[way]:
        raise SystemExit(__doc__)
    if way == 'cut' and WINDOWS and (os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'):
        raise SystemExit('Only on a computer that is thrown away afterwards.')
    if work.exists() and any(work.iterdir()):
        raise SystemExit('the work folder must be new')
    work.mkdir(parents=True, exist_ok=True)
    try:
        versions = [value if isinstance(value, Version) else Version(Path(value).resolve(), work) for value in sys.argv[2:-1]]
        dict(window=window, cut=cut)[way](*versions, work)
    except CannotTell as error:
        print('VERDICT: CANNOT TELL,', error, flush=True)
        return 2
    print('VERDICT:', 'FAIL' if bad else 'PASS', flush=True)
    return bool(bad)


if __name__ == '__main__':
    sys.exit(main())
