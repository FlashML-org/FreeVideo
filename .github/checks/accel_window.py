"""The acceleration page in the launcher's own window, with the code of this package: clicked in, closed and opened again.

    python accel_window.py <folder of this package> <new empty folder>              Windows, Linux
    python accel_window.py mac <folder with this package's disk image> <new empty folder>

first     the launcher as a person opens it, with nothing set: whether the page is there is written in the log, and is what the source says.
          Where it is, everything after this is done with nothing set too, and switched off (FREEVIDEO_ACCEL_PAGE=0) there is no way to it.
sets      at 100, 125 and 150 % of the size, in three languages: another attention is chosen and used for the usual level, kept under a name,
          shared; the level is brought back to what we made, and the kept one is chosen. The window is closed. Opened again, the kept one
          is still there, and Create asks for the same as before.
download  the fastest way of sampling needs a file: "Download and use" is pressed. The window is closed in the middle: the download goes
          on. It is opened again, and shows it. The process that downloads is ended from outside: with nobody pressing anything another one
          goes on from the byte the first had come to, and the set is in use at the end.
words     on every page, in two languages and widths, each line of words stands in the middle of its own height, with the letters this
          computer has: level with the icon beside it (only where FText.qml sees to it).
often     that window is opened twenty times more, four at a time; one that leaves no answer is red, with its exit code and its last words.
mac       no piece of it runs on a Mac: there is no way to the page, whatever is set, and the five quality levels are there as we made them.

Everything is in folders with a space and Chinese characters in their names. What stands in: the installation has a record and the code of
this package, and no engine; the graphics card is one that is said to be there; the files come from this computer, and hold nothing. The
clicks and keys are given to the window by Qt, not by a hand, and the size is Qt's own, not the one Windows is set to.

Needs: a desktop, PySide6, psutil; back_check.py, real_update.py and older_app.py beside this file. The last line is VERDICT: PASS,
FAIL or CANNOT TELL; 0 for PASS alone."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

from back_check import FROZEN, CannotTell, Version
from real_update import Desk

OPENS_WITH = (0, 8, 0)      # from this version on the page is there with nothing set
WINDOWS = os.name == 'nt'
SWITCH, OPEN = 'FREEVIDEO_ACCEL_PAGE', [False]        # whether the page is there with nothing set: known after the first window
CUDNN, FASTEST = 'attention/cudnn', 'sampler/pi-h3'
WEIGHT = 'pi-h3/pi_h3_2step_dwd_adapter_int8_convrot.safetensors'
FILES = {'pi-h3/NOTICE': b'notice', 'pi-h3/LICENSE.md': b'terms', 'pi-h3/pi_h3_adaln_constants.safetensors': random.Random(1).randbytes(2**20),
         WEIGHT: random.Random(2).randbytes(48 * 2**20)}

WINDOW = FROZEN + r'''
import faulthandler, time
faulthandler.enable()        # a fault below Python names the line it was at
from unittest.mock import Mock, patch
engine, pictures, step, spoken = Path(sys.argv[4]), Path(sys.argv[5]), sys.argv[6], sys.argv[7]
CUDNN, FASTEST = sys.argv[8:10]
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from freevideo_engine import accel_use, fast_pack, launcher_accel, launcher_session
from freevideo_engine.launcher_settings import Store
from freevideo_engine.modern_launcher import create_ui
try: from freevideo_engine import levels        # the page changes the quality levels themselves
except ImportError: levels = None               # before that, a set is taken into use beside them
as_launcher()
files = json.loads((engine / 'files.json').read_text(encoding='utf-8'))
CARD = {'vendor': 'nvidia', 'arch': 'ada', 'installed': 'int8', 'kernels': ['torch-flash', 'sage2', 'cudnn']}
real = launcher_accel.create
for name, value in (('freevideo_engine.windows_ux.browser_routes', []), ('freevideo_engine.graphics_card.cards', None),
                    ('freevideo_engine.launcher_session.Session.auto_update_due', False)):
    patch(name, return_value=value).start()
patch.object(fast_pack, 'catalog', lambda: files).start()
patch.object(accel_use, 'machine', lambda root, wait=None: CARD).start()
patch.object(launcher_accel, 'create', lambda parent, folder, **more: real(parent, folder, ask_facts=lambda say, stop: (say(dict(machine=CARD)), say(dict(estimate=None))), **more)).start()
if os.name != 'nt': patch('freevideo_engine.launcher_session.runtime_packages_supported', return_value=True).start()
controller = Mock(state={'status': 'idle'}, busy=False, selection=dict(ready=True), section=None)
controller.restore.return_value = False
controller.terminal_sources.return_value = []
s = launcher_session.Session(runs, controller=controller, store=Store(home), smoke=True)
s.selected = dict(root=str(engine.parent), engine=str(engine), url='http://127.0.0.1:9')
s.form.update(engine=str(engine))
s.language = spoken; s._ui_language = (None, None)
app, engine_, window, bridge = create_ui(s)
bridge.timer.stop()
wrong = []
engine_.warnings.connect(lambda rows: wrong.extend(row.toString()[:300] for row in rows))
window.resize(*map(int, os.environ.get('CHECK_SIZE', '1180x820').split('x')))     # Windows makes it no larger than the screen
s.page = 'launcher'

def pump(times=2):
    for _ in range(times):
        bridge.refresh(); QTest.qWait(30); app.processEvents()

def every():
    left = [window.contentItem()]
    while left:
        one = left.pop()
        if one.isVisible():
            yield one
            left += one.childItems()

def item(name): return next((one for one in every() if one.objectName() == name), None)

def middle(one): return one.mapToScene(QPointF(one.width() / 2, one.height() / 2)).toPoint()

def until(ask, what, seconds=30):
    end = time.monotonic() + seconds
    while not ask():
        pump(1)
        if time.monotonic() > end:
            picture('stuck'); raise SystemExit('nothing came: ' + what + ' ' + json.dumps(state(), ensure_ascii=False))

def bring(one):
    # What stands scrolled out of sight is scrolled to first, as a hand would.
    above = one.parentItem()
    while above:
        for far, size, content in (('contentX', 'width', 'contentWidth'), ('contentY', 'height', 'contentHeight')):
            if above.property(far) is None or above.property(content) is None: continue
            room, whole = above.property(size), above.property(content)
            begin = one.mapToItem(above, QPointF(0, 0)); begin = begin.x() if size == 'width' else begin.y(); length = one.property(size)
            if whole > room and (begin < 0 or begin + length > room):
                above.setProperty(far, max(0, min(whole - room, above.property(far) + begin + length / 2 - room / 2))); pump(2)
        above = above.parentItem()

def click(name):
    seen = []
    def still():        # one that has just come is put in its place a frame later
        one = item(name); seen.append(middle(one) if one else None)
        return one and len(seen) > 3 and seen[-1] == seen[-2] == seen[-3]
    until(still, name)
    bring(item(name)); at = middle(item(name))
    if not (0 <= at.x() < window.width() and 0 <= at.y() < window.height()): picture('outside'); raise SystemExit(name + ' cannot be brought into the window')
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, at); pump(4)

def piece(name):
    # From 0.9.3 five rows of a kind are seen and the others are under one key, which is pressed first.
    name = 'accelPiece_' + name
    until(lambda: item(name) or item('accelRest'), name)
    if not item(name): click('accelRest')
    click(name)

def choose(level):
    # In a narrow window one key stands for the levels once there are some of one's own; its list is opened first.
    until(lambda: item('accelSet_' + level) or item('accelLevel'), 'the level ' + level)
    if item('accelSet_' + level): return click('accelSet_' + level)
    click('accelLevel'); click('accelLevel_' + level); said['folded'] = True

def text(name):
    one = item(name)
    return str(one.property('text') or '').replace('\u2060', '').replace('\u00a0', ' ') if one else ''

def picture(name):
    pump(12); window.grabWindow().save(str(pictures / ('%s-%s-%s-%s.png' % (step, os.environ.get('QT_SCALE_FACTOR', '1'), spoken, name))))

cut = {}
def cut_off(where):
    """The words that do not fit where they stand."""
    for one in every():
        if one.property('truncated') is True and str(one.property('text') or '').strip(): cut.setdefault(where, []).append(str(one.property('text'))[:60])

def value(name):
    found = pane.property(name)
    return found.toVariant() if hasattr(found, 'toVariant') else found

def state():
    try: return dict(apply=(value('apply') or {}).get('state'), layers=[row['id'] for row in value('layers') or []], go=text('accelGo'), line=text('accelLine'), problem=str(value('problem')))
    except Exception as error: return dict(unread=repr(error))

def in_use():
    """What Create asks for with the usual level, and with those of one's own, as far as the page has changed it."""
    if levels is None:
        said = accel_use.request(engine)
        return {'light': said['attention'] if said.get('attention') else sorted(said)} if said else {}
    return {row['name'] if row['own'] else row['id']: (row['request'] or {}).get('attention') or sorted(row['request'] or {})
            for row in levels.here(engine).listing()['levels'] if row['own'] or row['changed']}

pump(4)
said = dict(platform=app.platformName(), shown=window.isVisible(), ratio=window.devicePixelRatio(), size=[window.width(), window.height()], screen=[window.screen().size().width(), window.screen().size().height()], there=item('navAccel') is not None)
until(lambda: window.findChild(object, 'accelPane') is not None, 'the page to be made')       # it comes after the window
pane = window.findChild(object, 'accelPane')
if step not in ('off', 'first', 'mac'):
    click('navAccel')
    until(lambda: value('known') and value('apply'), 'the page')

if step == 'sets':
    picture('first'); cut_off('first')
    click('accelTab_attention_global') if item('accelTab_attention_global') else click(next(one.objectName() for one in every() if one.objectName().startswith('accelTab_attention')))
    piece(CUDNN)
    until(lambda: CUDNN in state()['layers'], 'the piece on the stack')
    picture('chosen'); cut_off('chosen')
    settled = lambda: state()['apply'] == 'same' and not item('accelGo')
    if levels is None: click('accelGo')
    until(settled, 'it in use')
    said['used'] = in_use()
    if levels:      # beside the names, or in the menu where the window is too narrow for both
        until(lambda: item('accelSaveNew') or value('small') and item('accelMore'), 'the key that keeps it as a new level')
        said['saved_from'] = 'the row' if item('accelSaveNew') else 'the menu'
        if item('accelSaveNew'): click('accelSaveNew')
        else: click('accelMore'); click('accelSaveRow')
    else: click('accelSave')
    until(lambda: value('renaming'), 'its name to be typed')
    for letter in 'Night': QTest.keyClick(window, letter)
    QTest.keyClick(window, Qt.Key_Return)
    own = lambda: [row for row in value('sets') if row.get('own')]
    until(lambda: [row['name'] for row in own()] == ['Night'], 'the name')
    kept = own()[0]['id']
    click('accelMore'); picture('menu'); cut_off('menu'); click('accelShare')
    until(lambda: app.clipboard().text().startswith('FV-'), 'the code')
    said['code'] = app.clipboard().text()[:3]
    choose('light')
    if levels:
        keys = ('accelMore',) if value('small') else ('accelRestore', 'accelRestoreMark')       # in a small window it is in the menu
        until(lambda: any(map(item, keys)), 'the key that brings the level back')
        click(next(key for key in keys if item(key)))
        if value('small'): click('accelRestoreRow')
    until(lambda: CUDNN not in state()['layers'], 'the level as we made it')
    if levels is None: click('accelGo')
    until(settled, 'the level as we made it, in use')
    said['back'] = in_use()
    choose(kept)
    until(lambda: CUDNN in state()['layers'], 'the kept set')
    if levels is None: click('accelGo')
    until(settled, 'the kept set in use')
    picture('kept'); cut_off('kept')
elif step == 'again':
    if levels:
        choose(next(row['id'] for row in value('sets') if row.get('own')))
        until(lambda: CUDNN in state()['layers'], 'what the kept one has')
        began = time.monotonic()        # the names on the pyramid come first, and the rest of the page after them
        until(lambda: any(row.get('current') for row in value('sets') if row.get('own')), 'the mark of the kept one')
        said['marked_after'] = round(time.monotonic() - began, 1)
    said['sets'] = [[row['name'], bool(row.get('current'))] for row in value('sets') if row.get('own')]
    said['state'] = state(); picture('reopened'); cut_off('reopened')
elif step == 'fetch':
    click(next(one.objectName() for one in every() if one.objectName().startswith('accelTab_sampler')))
    piece(FASTEST)
    until(lambda: FASTEST in state()['layers'], 'the piece on the stack'); picture('needs'); cut_off('needs')
    said['key'] = text('accelGo'); click('accelGo')
    until(lambda: state()['apply'] == 'downloading', 'the download')
    until(lambda: (engine / 'half').exists(), 'half of it', 60); picture('half'); cut_off('half')
    said['state'] = state()
elif step == 'goes-on':
    until(lambda: (value('loading') or {}).get('state') == 'downloading', 'the download that was begun'); picture('seen-again')
    said['line'] = text('accelLine')
    (engine / 'end-it').touch()
    faulthandler.dump_traceback_later(140, file=open(engine / 'stacks.txt', 'w', encoding='utf-8'))        # where each thread is, should it not come
    until(lambda: not value('loading') and in_use() and (levels is None or FASTEST in state()['layers']), 'it in use when all is here', 150); picture('arrived'); cut_off('arrived')
    said['state'] = state(); said['follows'] = levels is not None
if step in ('first', 'mac'):
    said.update(opens=accel_use.shown(), asks=accel_use.request(engine))
    if levels:
        from freevideo_engine import level_choices
        rows = levels.here(engine).listing()['levels']
        said.update(levels=[row['id'] for row in rows], usable=all(row['usable'] and not row['changed'] and not row['own'] for row in rows),
                    built=list(levels.BUILT_IN), light=levels.numbers(engine, 'light'), others=level_choices.answer(engine)['accelerations'])
    if step == 'mac':
        for name in ('navModels', 'navSettings'):
            if item(name): click(name)
        said['there'] = said['there'] or item('navAccel') is not None or bool(pane and pane.isVisible())
    picture('opened')
if step == 'words':
    from PySide6.QtGui import QFontInfo, QFontMetricsF
    from PySide6.QtQml import QQmlExpression, qmlContext
    said.update(uneven=[], lines={}, letters=[])
    def off(one):
        # How far the capitals stand from the middle of the line's height, below it when positive: by the font's own measures.
        font = QFontMetricsF(one.property('font'))
        placed = QQmlExpression(qmlContext(one), one, 'verticalAlignment').evaluate()[0]
        drawn = font.height() * (one.property('lineHeight') - 1) / 2 if placed == Qt.AlignVCenter.value else 0      # Qt leaves that out of the baseline it tells
        return one.baselineOffset() + drawn - font.capHeight() / 2 - one.height() / 2
    for page in ('launcher', 'setup', 'navModels', 'navAccel', 'navTerminal', 'settingsButton'):
        if page in ('launcher', 'setup'): window.setProperty('pane', 'page'); s.page = page; pump(10)
        else: click(page); pump(10)
        if page == 'navAccel': until(lambda: value('known') and value('apply') and text('accelLine') + ''.join(state()['layers']), 'the page'); pump(10)
        def beside(one):        # by name: Python gives the id() of an object it has let go to another
            while one:
                if one.objectName().startswith('nav') or one.objectName() == 'settingsButton': return True
                one = one.parentItem()
            return False
        for one in every():
            has = one.metaObject().indexOfProperty
            if has('lineCount') < 0 or has('elide') < 0 or one.property('lineCount') != 1 or not one.opacity() or not str(one.property('text') or '').strip(): continue
            said['lines'][page] = said['lines'].get(page, 0) + (not beside(one))        # what the page has besides the way to every page
            size, by, name = one.property('font').pixelSize(), off(one), QFontInfo(one.property('font')).family()
            if name not in said['letters']: said['letters'].append(name)
            # Segoe UI stands 1.07 low at 13 on Windows' usual screen: looked at in the pictures and found in line. No other size, no other letters.
            if abs(by) > (1.1 if size == 13 and name == 'Segoe UI' else max(1, size * .08)): said['uneven'].append([page, str(one.property('text'))[:30], size, round(by, 2)])
        picture('words-' + page)
said.update(now=in_use(), cut=cut, wrong=wrong)
print(json.dumps(said))
sys.stdout.flush()
print('all is said', file=sys.stderr, flush=True)
leave = window.close
'''
MAKES = 'app, engine_, window, bridge = create_ui(s)\n'
# The window is opened, closed and let go by the launcher's own main(): what is above from MAKES on runs inside it, as soon as its window
# is there. This check then lets go of all it holds, `leave` is done, and main() returns; Python ends by itself. It ended with
# os._exit() before, which the launcher never does: that ends the threads wherever they are and leaves Qt as it is, and on Windows it
# was an access violation now and then.
AS_MAIN = r'''
import gc, types, weakref
from PySide6.QtCore import QTimer
from freevideo_engine import modern_launcher
made_, held_ = modern_launcher.create_ui, {}
def ui_(session, **more):
    as_launcher()
    got = made_(session, **more)
    globals().update(zip(('app', 'engine_', 'window', 'bridge'), got), s=session)
    held_.update((name, weakref.ref(globals()[name])) for name in ('s', 'app', 'engine_', 'window', 'bridge'))
    QTimer.singleShot(0, walk_)
    return got
def walk_():
    try: exec(compile(WALK, 'the walk', 'exec'), globals())
    except BaseException as error:
        import traceback
        print(error, file=sys.stderr) if isinstance(error, SystemExit) else traceback.print_exc()
        print('the walk stopped', file=sys.stderr, flush=True); os._exit(1)     # before any end
def lets_go_():
    # All that came with the window. What stood before it stays, but for the session and its controller: the stand-ins read it.
    # A module, a class, a function or a text holds none of them; `leave` may, and only its timer has it now.
    keep = types.ModuleType, type, types.FunctionType, str, int, float, Path
    for name, value in list(globals().items()):
        if name in ('leave', 's', 'controller') or name not in before_ and name != 'reading' and not isinstance(value, keep): del globals()[name]
def left_():
    # Whether this check still has one of them, and which of them outlive main() in the launcher itself: until Python ends.
    alive = {name: one() for name, one in held_.items() if one() is not None}
    mine = [name for name, one in alive.items() if any(who is globals() for who in gc.get_referrers(one))]
    return 'held by this check: %s; still there after main(): %s' % (mine or 'nothing', ', '.join(alive) or 'nothing')
modern_launcher.create_ui = ui_
before_ = {*globals(), 'before_'}
sys.argv[1:], sys.frozen = [], False            # main() is given its session, as the offline package does; its window is a packaged one's
modern_launcher.main(globals().pop('s'))
print('closed as the launcher closes;', left_(), file=sys.stderr, flush=True)
'''
LEAVES = r'''
faulthandler.dump_traceback_later(90, exit=True)        # a window that does not close says where it stands
bridge.timer.start()
QTimer.singleShot(0, leave)
lets_go_()
'''


def opened(window, after=''):
    """The program of WINDOW, opened by main(). `after` runs when that has returned."""
    before, makes, walk = window.partition(MAKES)
    assert makes and 'create_ui(' not in walk
    return before + 'WALK = ' + repr(walk + LEAVES) + AS_MAIN + after


bad = []


def say(good, text, *facts):
    print('PASS' if good else 'FAIL', text, *([] if good else facts), flush=True)
    if not good:
        bad.append(text)


class Host:
    """Where the files come from, slow until it is told otherwise."""
    def __init__(self):
        self.asked, self.sent, self.slow = [], {}, True
        host = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                name = self.path.partition('/files/')[2]
                data = FILES.get(name)
                if data is None:
                    return self.send_error(404)
                span = self.headers.get('Range')
                begin = int(span.removeprefix('bytes=').partition('-')[0]) if span else 0
                host.asked.append((name, begin))
                self.send_response(206 if span else 200)
                if span:
                    self.send_header('Content-Range', 'bytes %d-%d/%d' % (begin, len(data) - 1, len(data)))
                self.send_header('Content-Length', str(len(data) - begin))
                self.end_headers()
                try:
                    for at in range(begin, len(data), 2**17):
                        self.wfile.write(data[at:min(len(data), at + 2**17)])
                        host.sent[name] = max(host.sent.get(name, 0), min(len(data), at + 2**17))
                        if host.slow and len(data) > 2**22:
                            time.sleep(.2)          # 640 KB a second
                except OSError:
                    pass

            def log_message(self, *_):
                pass
        self.http = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.http.daemon_threads = True
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.address = 'http://127.0.0.1:%d/files' % self.http.server_port


class House(Desk):
    """One person's computer with a stand-in installation that has a downloader of its own."""
    def __init__(self, work, version, address, device='cuda'):
        super().__init__(work)
        self.version, self.pictures = version, work.parent / 'pictures'
        self.pictures.mkdir(exist_ok=True)
        self.engine = self.place / '引擎 one'
        self.engine.mkdir()
        self.source = self.place / '源码 one'
        inside = version.bundle / 'engine-source'
        shutil.copytree(inside, self.source, ignore=lambda folder, names: ['app_dist'] if Path(folder).name == 'freevideo_engine' else [])
        catalogue = json.loads((inside / 'freevideo_engine/fast_pack.json').read_text(encoding='utf-8'))
        engine_files = {row['file'] for row in catalogue['files'] if row.get('engine')}
        if engine_files != {name for name in FILES if name.endswith('.safetensors')}:
            raise CannotTell('the fastest way of sampling reads other files now: %s' % sorted(engine_files))
        catalogue.update(modelscope=address, repo='nobody/nothing', files=[dict(file=name, bytes=len(data), sha256=hashlib.sha256(data).hexdigest(),
                                                                              **({'engine': True} if name in engine_files else {})) for name, data in FILES.items()])
        for path in (self.source / 'freevideo_engine/fast_pack.json', self.engine / 'files.json'):
            path.write_text(json.dumps(catalogue), encoding='utf-8')
        self.models = self.place / '模型 one'
        self.models.mkdir()
        (self.engine / 'machine.json').write_text(json.dumps(dict(root=str(self.engine), cache=str(self.engine / 'own'), device_backend=device, python=sys.executable,
                                                                  source=str(self.source), model_root=str(self.models))), encoding='utf-8')
        (self.engine / 'download-settings.json').write_text(json.dumps(dict(source='modelscope', proxy_mode='direct')), encoding='utf-8')
        self.env.update(NO_PROXY='*', PYTHONDONTWRITEBYTECODE='1')
        self.env.pop(SWITCH, None)
        if not OPEN[0]:
            self.env[SWITCH] = '1'
        for name in [name for name in self.env if name.lower() in ('http_proxy', 'https_proxy', 'all_proxy')]:
            del self.env[name]

    def window(self, step, language='zh'):
        done = self.code(self.version, opened(WINDOW), self.engine, self.pictures, step, language, CUDNN, FASTEST)
        rows = done.stdout.strip().splitlines()
        if done.returncode or not rows:
            waited = next((row[len('nothing came: '):] for row in done.stderr.splitlines() if row.startswith('nothing came: ')), None)
            raise SystemExit('VERDICT: FAIL, the window (%s, %s) %s, exit code %d (0x%08X), its result %s: %s' % (
                step, language, 'stood there and this did not come: ' + waited.partition(' {')[0] if waited else 'came to no end', done.returncode, done.returncode & 0xffffffff, 'was said' if rows else 'was not said', ' | '.join(done.stderr[-6000:].split('\n'))))      # in one line: what is said last is why
        said = json.loads(rows[-1])
        print(step, language, json.dumps(said, ensure_ascii=False), flush=True)
        if WINDOWS and said['platform'] != 'windows' or not said['shown']:
            raise CannotTell('there is no window on the screen')
        say(not said['wrong'], 'the page (%s, %s) has no fault of its own' % (step, language), said['wrong'])
        return said

    def downloaders(self):
        import psutil
        found = []
        for process in psutil.process_iter():
            try:
                if any('model_downloader' in word for word in process.cmdline()) and str(self.engine) in process.cmdline():
                    found.append(process)
            except (psutil.Error, OSError):
                pass
        return found

    def end_downloaders(self):
        """Each with what it started, as the task manager ends a whole tree."""
        import psutil
        ended = []
        for process in self.downloaders():
            for one in (*process.children(recursive=True), process):
                try:
                    one.kill()
                    ended.append(one)
                except psutil.Error:
                    pass
        psutil.wait_procs(ended, timeout=10)        # Windows says so before it is so, and the file is written until then
        return len(ended)


class Followed:
    """What there is of the download every two seconds, and all that is left of it where it did not come to its end."""
    def __init__(self, house, host):
        self.house, self.host, self.rows, self.over = house, host, [], threading.Event()
        self.start = time.monotonic()
        threading.Thread(target=self.follow, daemon=True).start()

    def row(self):
        file = next((path.stat().st_size for path in self.house.models.rglob('*.partial')), None)
        try:
            queue = json.loads((self.house.engine / 'model-queue.json').read_text(encoding='utf-8'))
            states = {name: (kept.get('state'), kept.get('done'), kept.get('reason')) for name, kept in queue['rows'].items()}
        except (OSError, ValueError, KeyError) as error:
            states = type(error).__name__
        return dict(downloaders=[one.pid for one in self.house.downloaders()], asked=len(self.host.asked), slow=self.host.slow, partial=file, rows=states)

    def follow(self):
        while not self.over.wait(2):
            try:
                row = self.row()
            except Exception as error:      # noqa: BLE001 - only looked at
                row = dict(not_read=repr(error)[:200])
            if not self.rows or row != self.rows[-1][1]:
                self.rows.append((round(time.monotonic() - self.start, 1), row))

    def tell(self, noted):
        import psutil
        print('FOLLOWED: ended', noted, flush=True)
        for row in [*self.rows[:12], *self.rows[12:][-60:]]:
            print('  ', json.dumps(row, ensure_ascii=False))
        print('  all that was asked:', self.host.asked, 'sent:', self.host.sent)
        for one in psutil.process_iter(['pid', 'ppid', 'name', 'status', 'cmdline']):
            if one.info['name'] and one.info['name'].lower().startswith(('curl', 'python')):
                print('   process:', {name: one.info[name] for name in ('pid', 'ppid', 'name', 'status')}, ' '.join(one.info['cmdline'] or [])[-260:])
        for name in ('model-queue.json', 'model-downloader.log', 'stacks.txt'):
            try:
                text = (self.house.engine / name).read_text(encoding='utf-8', errors='replace')
            except OSError as error:
                text = repr(error)
            print('   ---', name, '---\n' + text[-9000:])
        for path in sorted(self.house.engine.glob('*')):
            print('  ', path.name, path.stat().st_size, round(time.time() - path.stat().st_mtime, 1), 's old')
        sys.stdout.flush()


SIZES = ('1', 'zh'), ('1.25', 'en'), ('1.5', 'de')


def often(version, work, address, times=20):
    """The same window again and again, four at a time: once, in an earlier round, it was gone without a word. Each has to leave its answer."""
    from concurrent.futures import ThreadPoolExecutor
    houses, began, gone = [House(work / ('电脑 常 %d' % number), version, address) for number in range(4)], time.monotonic(), []

    def hand(number):
        for count in range(number, times, len(houses)):
            house = houses[number]
            try:
                done = house.code(version, opened(WINDOW), house.engine, house.pictures, 'words', 'en', CUDNN, FASTEST)
                code, answered, last = done.returncode, bool(done.stdout.strip()), done.stderr
            except subprocess.TimeoutExpired as error:
                code, answered, last = None, False, str(error)
            if code or code is None or not answered:
                gone.append(count + 1)
                print('     window %d of %d: exit code %s, its result %s: %s' % (
                    count + 1, times, 'none, it did not end' if code is None else '%d (0x%08X)' % (code, code & 0xffffffff), 'was said' if answered else 'was not said',
                    ' | '.join(last[-6000:].split('\n'))), flush=True)
    with ThreadPoolExecutor(len(houses)) as hands:
        for one in [hands.submit(hand, number) for number in range(len(houses))]:
            one.result()
    say(not gone, 'words, en: opened %d times, and each window came to its end (%.0f s)' % (times, time.monotonic() - began), sorted(gone))


def sets(version, work, address):
    for number, (scale, language) in enumerate(SIZES):
        house = House(work / ('电脑 %d' % number), version, address)
        house.env['QT_SCALE_FACTOR'] = scale
        first = house.window('sets', language)
        if abs(first['ratio'] - float(scale)) > .01 and WINDOWS:
            print('the window is drawn at', first['ratio'], 'for', scale)
        with_levels = 'Night' in first['now']       # else a set in use is the usual level's
        attention = first['used'].get('light')
        say(str(attention).startswith('cudnn') and first['back'] == ({'Night': attention} if with_levels else {}) and first['now'] == ({'Night': attention} if with_levels else first['used']),
            'at %s: chosen and in use, the level as we made it again, the kept one again' % scale, first)
        say(first['code'] == 'FV-', 'at %s: it is shared as a code' % scale)
        again = house.window('again', language)
        say(again['sets'] == [['Night', True]] and again['state']['apply'] == 'same' and CUDNN in again['state']['layers'] and again['now'] == first['now'],
            'at %s: opened again, the kept one is there and Create asks for the same' % scale, again)


def download(version, work, host):
    house = House(work / '电脑 下载', version, host.address)

    def half():
        while host.sent.get(WEIGHT, 0) < 6 * 2**20:
            time.sleep(.1)
        (house.engine / 'half').touch()
    threading.Thread(target=half, daemon=True).start()
    followed, noted = Followed(house, host), {}
    try:
        first = house.window('fetch')
        say(first['state']['apply'] == 'downloading' and not first['now'], 'the file is fetched, and until it is here videos are made as before', first)
        at = host.sent[WEIGHT]
        time.sleep(4)
        if len(house.downloaders()) != 1:
            say(False, 'the window is closed and one process goes on fetching', '%d run' % len(house.downloaders()))
        else:
            say(host.sent[WEIGHT] > at + 2**20, 'the window is closed and the download goes on', at, host.sent[WEIGHT])

        def end():
            while not (house.engine / 'end-it').exists():
                time.sleep(.1)
            noted.update(count=len(host.asked), ended=house.end_downloaders())
            noted['had'] = next((path.stat().st_size for path in house.models.rglob('*.partial')), 0)
            host.slow = False
        threading.Thread(target=end, daemon=True).start()
        again = house.window('goes-on')
        later = host.asked[noted.get('count', 0):]
        print('ended:', noted, 'asked for afterwards:', later, flush=True)
        if not noted.get('ended') or not noted['had']:
            raise CannotTell('no download was under way when it was to be ended')
        say(later == [(WEIGHT, noted['had'])], 'ended from outside, it goes on by itself from the byte it had come to', later, noted)
        say((FASTEST in again['state']['layers'] or not again['follows']) and list(again['now']) == ['light'], 'all is here: it is in use, with nobody pressing anything', again)
        if not again['follows']:
            print('the page that was open shows', again['state']['layers'], 'and is not judged by it: this source has no levels of its own')
        there = next(iter(house.models.rglob(Path(WEIGHT).name)), None)
        say(there is not None and there.read_bytes() == FILES[WEIGHT], 'the file is whole')
        say(not list(house.models.rglob('*.partial*')), 'nothing half is left beside it')
    except SystemExit:
        followed.tell(noted)
        raise
    finally:
        followed.over.set()
        house.end_downloaders()


def mac(folder, work, address):
    """The app of the disk image, on a Mac."""
    import older_app
    computer = older_app.Mac(work / 'app')
    computer.install(folder / older_app.DMG)
    version = SimpleNamespace(folder=folder, bundle=computer.app / 'Contents/Resources', launcher=computer.app / 'Contents/MacOS/FreeVideo')
    on_a_mac(version, work, address)


def on_a_mac(version, work, address):
    for number, value in enumerate((None, '1')):
        house = House(work / ('电脑 %d' % number), version, address, 'mps')
        house.env.pop(SWITCH, None)
        house.env.update({SWITCH: value} if value else {})
        said, how = house.window('mac'), 'with the switch set' if value else 'with nothing set'
        say(not said['there'] and not said['opens'], how + ' there is no way to the page', said)
        say(said['asks'] is None and said.get('light') is None and not said.get('others') and not said['now'], how + ' a video is made as recommended', said)
        if 'levels' in said:
            say(said['levels'] == said['built'] and len(said['built']) == 5 and said['usable'], how + ' the five quality levels are there as we made them', said)


def main():
    apple = sys.argv[1:2] == ['mac']
    if apple:
        del sys.argv[1]
    only = sys.argv[3:] == ['download']
    if len(sys.argv) != 3 + only:
        raise SystemExit(__doc__)
    work = Path(sys.argv[2]).resolve()
    if work.exists() and any(work.iterdir()):
        raise SystemExit('the work folder must be new')
    work.mkdir(parents=True, exist_ok=True)
    host = Host()
    try:
        if apple:
            mac(Path(sys.argv[1]).resolve(), work, host.address)
        else:
            version = sys.argv[1] if isinstance(sys.argv[1], Version) else Version(Path(sys.argv[1]).resolve(), work)
            if only:                # the download alone, which opens the page by itself
                OPEN[0] = True
                download(version, work, host)
                print('VERDICT:', 'FAIL' if bad else 'PASS', flush=True)
                return bool(bad)
            house = House(work / '电脑 先看', version, host.address)
            house.env.pop(SWITCH, None)
            first = house.window('first')
            OPEN[0] = first['there']
            print('WITH NOTHING SET THE PAGE IS', 'THERE' if first['there'] else 'NOT THERE', flush=True)
            say(first['there'] == first['opens'], 'the window shows it when the source says so, and only then', first)
            if tuple(map(int, version.name.split('.')[:3])) >= OPENS_WITH:
                say(first['there'], 'this version (%s) opens with the page' % version.name)
            if OPEN[0]:
                house.env[SWITCH] = '0'
                say(not house.window('off')['there'], 'switched off there is no way to the page')
            if 'real lift' in (version.bundle / 'engine-source/freevideo_engine/launcher/FText.qml').read_text(encoding='utf-8'):
                for number, (language, size) in enumerate((('zh', '1180x820'), ('en', '690x820'))):
                    house = House(work / ('电脑 字 %d' % number), version, host.address)
                    house.env['CHECK_SIZE'] = size
                    found = house.window('words', language)
                    say(len(found['lines']) == 6 and min(found['lines'].values()) > 0 and min(found['lines'][page] for page in ('launcher', 'navModels', 'navAccel', 'settingsButton')) > 7, 'words, %s: every page has lines to measure' % language, found['lines'])
                    say(not found['uneven'], 'words, %s: each line stands in the middle of its height (%s)' % (language, ', '.join(found['letters'])), found['uneven'])
            if OPEN[0]:
                often(version, work, host.address)
            sets(version, work, host.address)
            download(version, work, host)
    except CannotTell as error:
        print('VERDICT: CANNOT TELL,', error, flush=True)
        return 2
    print('VERDICT:', 'FAIL' if bad else 'PASS', flush=True)
    return bool(bad)


if __name__ == '__main__':
    sys.exit(main())
