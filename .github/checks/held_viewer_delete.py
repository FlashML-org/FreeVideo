"""A long video is deleted in the library's large view while it plays, and while another program has it open (Windows).

    python held_viewer_delete.py <FreeVideo source> <new work folder> <en|zh>

The real page service of that source, its real page in Edge, and works made for this check: one video of about 300 MB, so large that
the browser never has all of it and the service keeps the file open while it plays, and three small ones. Keys are pressed through the
browser (its debugging port), as a keyboard does. The six steps:

  1  the long one plays; Delete: it goes, the next one is shown, and "Moved to Recently deleted" offers Undo
  2  Undo: every file is back, and it plays again
  3  another program has its video.mp4 open; Delete: after some seconds the page says why not, the work stays in the large view at its
     place, playing if it played; the same once more while it stands paused, and it stays paused
  4  the same, but the person goes on to the next one while the service still tries: they are not taken back
  5  full screen (F), the same: the reason is seen on top of the full screen, which stays. (0.7.8 left full screen first. Since the
     change in 0.7.9 it stays, and that is what is asked for here: not for an earlier source.)
  6  the other program is done; Delete: the work goes

Before a delete is judged, Windows itself is asked whether the file is really held: the work's folder must refuse to be renamed. When it
does not, the answer is CANNOT TELL. The other program opens the file as a player does (others may read it, nobody may move it). Opened
so that nobody else may even read it, the page could not show the video at its old place again, so step 3 would ask for too much.

Needs: Edge, and in the Python that runs this the packages of the page's own Python (av and numpy are among them: they make the
videos). No graphics card, no models, no administrator. Downloads: none. About 1 GB on the disk. Limits: 180 s for the service to
answer, 30 s for each answer of the page; usually 3 minutes, give the job 20.
Can not show: a work that was really made here, with the engine still in memory (that needs a graphics card); the moment security
software or the thumbnails hold a file; Delete in the Create page; what a person sees between two pictures. The browser has no window
of its own (--headless=new), so full screen may be the page's own way of filling the window: which one it was is printed.

Every check ends in a line OK or BAD. Pictures are in <work folder>/screens, the service's log is <work folder>/logs/service.log. The
last line is VERDICT: PASS, FAIL or CANNOT TELL; the exit code is 0 for PASS alone."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import time
import urllib.request

DAY = '2026-09-29'
LONG, LARGE = 40, 230 * 10**6          # seconds, and the least number of bytes of the long video
WORDS = {
    'en': dict(tag='en', used='Not deleted: its second pass is running, or the video is still open. Try again in a moment.', undo='Undo', moved='Moved to Recently deleted'),
    'zh': dict(tag='zh-Hans', used='未删除：正在用它进行二采，或视频仍被占用，请稍后再试。', undo='撤销', moved='已移到最近删除')}
HOLD = "import sys, time\nstream = open(sys.argv[1], 'rb')\nstream.read(1)\nprint('open', flush=True)\ntime.sleep(900)\n"
KEYS = {'Delete': ('Delete', 46, ''), 'ArrowRight': ('ArrowRight', 39, ''), 'ArrowLeft': ('ArrowLeft', 37, ''), 'f': ('KeyF', 70, 'f')}
LOOK = '''(() => { const q = s => document.querySelector(s), v = q('.fv-library-viewer-stage > .fv-layer:not(.fv-leaving) video'), n = q('.fv-notice:not([data-leaving])'),
  root = q('.fv-library-viewer'), box = n && n.getBoundingClientRect();
  return {name: q('.fv-library-viewer-name') ? q('.fv-library-viewer-name').textContent : '', layers: document.querySelectorAll('.fv-library-viewer-stage > .fv-layer').length,
    video: v && {src: v.getAttribute('src'), at: v.currentTime, paused: v.paused, ready: v.readyState, seconds: v.duration, error: v.error && v.error.message,
                 read: v.buffered.length ? v.buffered.end(v.buffered.length - 1) : 0},
    notice: n ? n.querySelector('.fv-notice-text').textContent : '', keys: n ? [...n.querySelectorAll('.fv-notice-action')].map(k => k.textContent) : [],
    seen: !!n && n.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2)),
    full: !!root && document.fullscreenElement === root ? 'the browser\\'s own' : root && root.dataset.full === 'true' ? 'the window filled' : '',
    dialog: [...document.querySelectorAll('[aria-modal=true]')].map(d => d.textContent.slice(0, 200))}; })()'''
SMALL = ['Small film number %d' % number for number in (2, 3, 4)]
bad, told = [], 0


class CannotTell(Exception):
    pass


class Stop(Exception):
    """A step ended red, and the next ones start from where it should have ended."""


def check(name, good, *facts):
    global told
    told += 1
    print('OK ' if good else 'BAD', name, *([] if good else [str(fact)[-1500:] for fact in facts]), flush=True)
    if not good:
        bad.append(name)
    return good


def must(name, good, *facts):
    if not check(name, good, *facts):
        raise Stop(name)


def local(url, timeout=5):
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=timeout) as answer:
        return answer.read()


class Browser:
    """Edge, and as much of its debugging protocol as this needs: one page, one question at a time."""

    def __init__(self, work, screens):
        places = [Path(os.environ[name]) / 'Microsoft/Edge/Application/msedge.exe' for name in ('ProgramFiles(x86)', 'ProgramFiles') if os.environ.get(name)]
        program = next((path for path in places if path.is_file()), None)
        if program is None:
            raise CannotTell('Edge is not on this computer')
        self.screens, self.count, self.number = screens, 0, 0
        profile = work / 'edge'
        self.process = subprocess.Popen([str(program), '--headless=new', '--remote-debugging-port=0', '--user-data-dir=%s' % profile, '--no-first-run',
                                         '--no-default-browser-check', '--autoplay-policy=no-user-gesture-required', '--window-size=1440,900', '--no-proxy-server', 'about:blank'],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end, row = time.monotonic() + 60, None
        while row is None:
            if time.monotonic() > end:
                raise CannotTell('Edge did not open its debugging port in 60 s')
            time.sleep(.5)
            try:
                port = int((profile / 'DevToolsActivePort').read_text().split()[0])
                row = next((page for page in json.loads(local('http://127.0.0.1:%d/json/list' % port)) if page['type'] == 'page'), None)
            except (OSError, ValueError, IndexError):
                pass
        self.stream = socket.create_connection(('127.0.0.1', port), timeout=60)
        self.stream.sendall(('GET /%s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: %s\r\n'
                             'Sec-WebSocket-Version: 13\r\n\r\n' % (row['webSocketDebuggerUrl'].split('/', 3)[3], port, base64.b64encode(os.urandom(16)).decode())).encode())
        head = b''
        while not head.endswith(b'\r\n\r\n'):
            head += self.exactly(1)
        if b' 101 ' not in head.split(b'\r\n')[0]:
            raise CannotTell('Edge refused the connection: %r' % head[:200])
        self.ask('Page.enable')

    def exactly(self, size):
        data = b''
        while len(data) < size:
            part = self.stream.recv(size - len(data))
            if not part:
                raise CannotTell('Edge closed the connection')
            data += part
        return data

    def send(self, kind, data):
        size, mask = len(data), os.urandom(4)
        head = bytes([0x80 | kind]) + (bytes([0x80 | size]) if size < 126 else b'\xfe' + struct.pack('>H', size) if size < 65536 else b'\xff' + struct.pack('>Q', size))
        self.stream.sendall(head + mask + bytes(byte ^ mask[at % 4] for at, byte in enumerate(data)))

    def message(self):
        whole = b''
        while True:
            first, size = self.exactly(2)
            size &= 127
            size = struct.unpack('>H', self.exactly(2))[0] if size == 126 else struct.unpack('>Q', self.exactly(8))[0] if size == 127 else size
            data, kind = self.exactly(size), first & 15
            if kind == 8:
                raise CannotTell('Edge ended the connection')
            if kind == 9:
                self.send(10, data)
            elif kind in (0, 1, 2):
                whole += data
                if first & 128:
                    return json.loads(whole)

    def ask(self, method, **values):
        self.number += 1
        self.send(1, json.dumps(dict(id=self.number, method=method, params=values)).encode())
        while (answer := self.message()).get('id') != self.number:
            pass            # an event
        if 'error' in answer:
            raise CannotTell('%s: %s' % (method, answer['error']))
        return answer['result']

    def value(self, code):
        answer = self.ask('Runtime.evaluate', expression=code, returnByValue=True, awaitPromise=True, userGesture=True)
        if 'exceptionDetails' in answer:
            raise CannotTell('the page could not be asked: %s' % json.dumps(answer['exceptionDetails'])[:600])
        return answer['result'].get('value')

    def press(self, key):
        code, number, text = KEYS[key]
        row = dict(key=key, code=code, windowsVirtualKeyCode=number, nativeVirtualKeyCode=number)
        self.ask('Input.dispatchKeyEvent', type='keyDown' if text else 'rawKeyDown', **row, **(dict(text=text) if text else {}))
        self.ask('Input.dispatchKeyEvent', type='keyUp', **row)

    def click(self, what):
        at = self.value('(() => { const n = document.querySelector(%s); if (!n) return null; const r = n.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()' % json.dumps(what))
        if not at:
            return False
        for kind in ('mouseMoved', 'mousePressed', 'mouseReleased'):
            self.ask('Input.dispatchMouseEvent', type=kind, x=at[0], y=at[1], **(dict(button='left', clickCount=1) if kind != 'mouseMoved' else {}))
        return True

    def look(self):
        return self.value(LOOK)

    def until(self, good, seconds=30):
        """The page once it is as asked; as it is after so many seconds otherwise."""
        began = time.monotonic()
        while not (there := good(row := self.look())) and time.monotonic() < began + seconds:
            time.sleep(.1)
        if (took := time.monotonic() - began) > .4 * seconds:
            print('   %s %.1f s of the %d s it may take' % ('there after' if there else 'not there after', took, seconds), flush=True)
        return row

    def picture(self, name):
        self.count += 1
        path = self.screens / ('%02d %s.png' % (self.count, name))
        path.write_bytes(base64.b64decode(self.ask('Page.captureScreenshot', format='png')['data']))
        print('   picture', path.name, flush=True)

    def close(self):
        try:
            self.ask('Browser.close')
            self.process.wait(20)
        except (CannotTell, OSError, subprocess.TimeoutExpired):
            self.process.kill()


def film(path, seconds, rate, width, height, bits):
    import av
    import numpy as np
    chance = np.random.default_rng(len(str(path)))
    ground = [chance.integers(16, 235, (height * 3 // 2, width), np.uint8) for _ in range(4)]
    with av.open(str(path), 'w', format='mp4', options={'movflags': 'faststart'}) as output:
        video = output.add_stream('libx264', rate=rate)
        video.width, video.height, video.pix_fmt, video.bit_rate = width, height, 'yuv420p', bits
        video.options = {'preset': 'ultrafast'}
        for number in range(seconds * rate):
            picture = np.roll(ground[number % 4], number * 7 % height, axis=0)
            output.mux(video.encode(av.VideoFrame.from_ndarray(picture, format='yuv420p')))
        output.mux(video.encode(None))


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def files(folder):
    return {path.relative_to(folder).as_posix(): (path.stat().st_size, sha(path)) for path in sorted(folder.rglob('*')) if path.is_file()}


def differs(folder, whole):
    """What is not as it was: files that are gone or changed, and new ones. The small picture the library makes for itself is none."""
    now = files(folder) if folder.is_dir() else {}
    return sorted(name for name in {*now, *whole} if now.get(name) != whole.get(name) and not (name == 'video.thumbnail.jpg' and name not in whole))


def work(output, number, name, **how):
    folder = output / 'FreeVideo' / DAY / ('%032x' % number)
    folder.mkdir(parents=True)
    video = folder / 'video.mp4'
    film(video, **how)
    video.with_suffix('.request.json').write_text(json.dumps(dict(success=True, prompt=name, preview=False, geometry=dict(
        width=how['width'], height=how['height'], frames=how['seconds'] * how['rate']))), encoding='utf-8')
    (folder / 'prompt.txt').write_text(name, encoding='utf-8')         # what the library calls it
    video.with_suffix('.debug.json').write_text('{}', encoding='utf-8')
    (folder / 'comfy-request.json').write_text(json.dumps(dict(status='complete')), encoding='utf-8')
    when = time.time() - 600 - number * 60          # the library shows the newest first
    os.utime(video, (when, when))
    return folder


def is_held(folder, seconds=0):
    """Whether Windows refuses to rename this folder now, or within so many seconds. A folder that did move is put back at once."""
    other, end = folder.with_name(folder.name + '-moved'), time.monotonic() + seconds
    while True:
        try:
            folder.rename(other)
        except PermissionError:
            return True
        for _ in range(100):
            try:
                other.rename(folder)
                break
            except PermissionError:
                time.sleep(.1)
        else:
            raise CannotTell('the work could not be put back after looking whether it is held')
        if time.monotonic() >= end:
            return False
        time.sleep(.5)


def steps(page, url, say, folder, name):
    whole = files(folder)
    page.ask('Page.navigate', url=url + '/app/library?freevideo_lang=' + say['tag'])
    row = page.until(lambda row: row['name'] and row['video'], 60)
    page.picture('the library')
    if row['dialog']:
        raise CannotTell('something else is open on top of the library: %s' % row['dialog'])
    if not row['name']:
        raise CannotTell('the library shows no work: %s' % row)
    playing = lambda row: row['name'] == name and row['video'] and row['video']['ready'] >= 3 and not row['video']['paused'] and row['video']['at'] > 0 and row['layers'] == 1

    def shown(how, key='ArrowLeft'):
        """The long video in the large view, playing, not read to its end, at ten seconds."""
        for _ in range(8):
            # A work is called by its kind until its own name has been read: which one it is cannot be told before.
            row = page.until(lambda row: row['name'] in (name, *SMALL) and row['layers'] == 1)
            if row['name'] == name:
                break
            page.press(key)
            if page.until(lambda now: now['name'] != row['name'] and now['layers'] == 1, 5)['name'] == row['name']:
                key = 'ArrowLeft' if key == 'ArrowRight' else 'ArrowRight'          # the last one that way
        row = page.until(lambda row: row['name'] == name and row['layers'] == 1 and row['video'] and row['video']['ready'] >= 3)
        page.value("(() => { const v = document.querySelector('.fv-library-viewer-stage > .fv-layer video'); if (v && v.paused) v.play(); })()")
        row = page.until(playing)
        must(how + ': the long video plays in the large view', playing(row), row)
        page.value("document.querySelector('.fv-library-viewer-stage > .fv-layer video').currentTime = 10")
        row = page.until(lambda row: playing(row) and row['video']['at'] > 10)
        if not playing(row) or row['video']['read'] >= row['video']['seconds'] - .1:
            raise CannotTell('%s: it does not play from 10 s on, or the browser has all of it already: %s' % (how, row))

    def quiet():
        page.value("(() => { const key = document.querySelector('.fv-notice-close'); if (key) key.click(); })()")
        if page.until(lambda row: not row['notice'], 10)['notice']:
            raise CannotTell('the notice before could not be closed')

    def refused(row):
        return row['notice'] == say['used']

    def delete(how, wanted):
        """Delete is pressed; the page once it said something for good. "Deleting..." comes first when it takes longer."""
        quiet()
        began = time.monotonic()
        page.press('Delete')
        row = page.until(wanted)
        print('   %s: %.1f s, %s' % (how, time.monotonic() - began, row['notice']), flush=True)
        return row, time.monotonic() - began

    def moved(row):
        return row['notice'].startswith(say['moved']) and say['undo'] in row['keys']

    shown('1 playing', 'ArrowRight')
    if not is_held(folder, 10):
        raise CannotTell('the long video plays and Windows lets its folder be renamed: the page does not keep the file open here')
    if not playing(page.until(playing, 10)):
        raise CannotTell('looking at the folder stopped the video')
    print('   while it plays, Windows refuses to move its folder: the service has the file open', flush=True)
    row, _ = delete('1 deleted while it plays', moved)
    page.picture('1 deleted while it plays')
    must('1 deleted while it plays: it is gone, and Undo is offered', moved(row) and not folder.exists(), row, folder.exists())
    # 2 at once: Undo is offered for ten seconds only.
    if not page.click('.fv-notice-action'):
        raise CannotTell('2 Undo went away before it could be pressed')
    end = time.monotonic() + 15
    while not folder.is_dir() and time.monotonic() < end:
        time.sleep(.2)
    row = page.until(lambda row: row['name'] and row['layers'] == 1, 10)
    check('1 deleted while it plays: another one is shown after it', row['name'] and row['name'] != name, row)
    must('2 Undo: every file is back as it was', not differs(folder, whole), differs(folder, whole))
    shown('2 Undo')
    page.picture('2 Undo, it plays again')

    other = subprocess.Popen([sys.executable, '-I', '-c', HOLD, str(folder / 'video.mp4')], stdout=subprocess.PIPE, text=True)
    try:
        if other.stdout.readline().strip() != 'open' or not is_held(folder):
            raise CannotTell('the other program does not hold the file')
        for how, paused in (('3 held by another program, playing', False), ('3 held by another program, paused', True)):
            if paused:
                page.value("document.querySelector('.fv-library-viewer-stage > .fv-layer video').pause()")
            before = page.look()['video']
            row, took = delete(how, refused)
            page.picture(how)
            must(how + ': the page says why it was not deleted', refused(row), row)
            check(how + ': it was tried again for some seconds first', 2 <= took <= 15, '%.1f s' % took)
            check(how + ': every file is there', not differs(folder, whole), differs(folder, whole))
            good = lambda row: (row['name'] == name and row['video'] and row['video']['src'] == before['src'] and row['video']['ready'] >= 2 and not row['video']['error']
                                and row['video']['paused'] is paused and (abs(row['video']['at'] - before['at']) < .5 if paused else before['at'] <= row['video']['at'] < before['at'] + 20))
            row = page.until(good, 15)
            check(how + ': it is in the large view still, at its place, %s as before' % ('paused' if paused else 'playing'), good(row), before, row)
        if not is_held(folder):
            raise CannotTell('the other program let go of the file by itself')

        page.value("document.querySelector('.fv-library-viewer-stage > .fv-layer video').play()")
        how = '4 gone on while it is tried'
        quiet()
        page.press('Delete')
        time.sleep(1)
        if refused(page.look()):
            raise CannotTell('4 the answer came before the person could go on')
        page.press('ArrowRight')
        on = page.until(lambda row: row['name'] != name, 3)
        if on['name'] == name or refused(on):
            raise CannotTell('4 the next one was not shown before the answer came: %s' % on)
        row = page.until(refused)
        time.sleep(1.5)
        last = page.look()
        page.picture(how)
        check(how + ': the reason is said', refused(row), row)
        check(how + ': the person is left where they went', last['name'] == on['name'], on['name'], last)
        check(how + ': every file is there', not differs(folder, whole), differs(folder, whole))

        shown('5 before full screen')
        page.press('f')
        began = time.monotonic()
        row = page.until(lambda row: row['full'], 30)       # the first look after the key can take Edge ten seconds
        print('   %.1f s from F to the full screen' % (time.monotonic() - began), flush=True)
        must('5 full screen: F shows the video alone', bool(row['full']), row)
        print('   full screen here is', row['full'], flush=True)
        how = '5 held, in full screen'
        delete(how, refused)
        time.sleep(.5)
        row = page.look()
        page.picture(how)
        check(how + ': the reason is seen on top of it, and it stays full', refused(row) and row['seen'] and bool(row['full']), row)
        check(how + ': the video is still the one shown, and every file is there', row['name'] == name and not differs(folder, whole), row, differs(folder, whole))
        page.press('f')
        if page.until(lambda row: not row['full'], 30)['full']:
            raise CannotTell('full screen could not be left')
    finally:
        other.kill()
        other.wait()
        other.stdout.close()
    page.until(playing)
    row, _ = delete('6 let go', moved)
    page.picture('6 let go')
    check('6 let go: it is deleted', moved(row) and not folder.exists(), row, folder.exists())
    row = page.until(lambda row: row['name'] and row['name'] != name, 10)
    check('6 let go: another one is shown after it', row['name'] and row['name'] != name, row)


def trouble(log):
    """The errors in the service's log. A browser that closes a connection while it is written to is none."""
    text = log.read_text(encoding='utf-8', errors='replace')
    found = []
    for part in text.split('Traceback (most recent call last)')[1:]:
        last = next((line for line in part.splitlines()[1:] if re.match(r'[A-Za-z_][\w.]*(Error|Exception|Interrupt|Exit)\b', line)), part[:300])
        if not re.match(r'(\w+\.)*(Connection(Reset|Aborted)Error|ClientConnectionResetError|ConnectionError)\b', last):
            found.append(last)
    return found


def main():
    if len(sys.argv) != 4 or sys.argv[3] not in WORDS:
        raise SystemExit(__doc__)
    if os.name != 'nt':
        raise SystemExit('This needs Windows: other systems move a folder with an open file in it.')
    source, top, say = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), WORDS[sys.argv[3]]
    if top.exists() and any(top.iterdir()):
        raise SystemExit('the work folder must be new')
    base, screens, logs = top / 'base', top / 'screens', top / 'logs'
    for folder in (*(base / name for name in ('output', 'input', 'user', 'models')), screens, logs, top / 'home'):
        folder.mkdir(parents=True)
    service = page = None
    verdict = 'CANNOT TELL'
    try:
        name = 'The long film'         # the page may cut a name after 24 letters
        began = time.monotonic()
        try:
            folder = work(base / 'output', 1, name, seconds=LONG, rate=24, width=1280, height=720, bits=60_000_000)
            for number, small in enumerate(SMALL, 2):
                work(base / 'output', number, small, seconds=2, rate=24, width=640, height=352, bits=1_000_000)
        except ImportError as error:
            raise CannotTell('the packages of the page\'s own Python are not here: %s' % error)
        size = (folder / 'video.mp4').stat().st_size
        print('   the long video: %d MB, %d s, made in %.0f s' % (size // 10**6, LONG, time.monotonic() - began), flush=True)
        if size < LARGE:
            raise CannotTell('the long video is too small: the browser may read all of it')
        with socket.socket() as free:
            free.bind(('127.0.0.1', 0))
            port = free.getsockname()[1]
        url = 'http://127.0.0.1:%d' % port
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith('FREEVIDEO_')}
        env.update(FREEVIDEO_HOME=str(top / 'home'), CUDA_VISIBLE_DEVICES='', PYTHONUTF8='1', PYTHONPATH=str(source))
        with (logs / 'service.log').open('w', encoding='utf-8') as log:
            service = subprocess.Popen([sys.executable, '-B', '-m', 'freevideo_engine.page_service', '--base', str(base), '--listen', '127.0.0.1', '--port', str(port)],
                                       cwd=source, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        end = time.monotonic() + 180
        while True:
            try:
                local(url + '/app/')
                break
            except OSError:
                if service.poll() is not None or time.monotonic() > end:
                    raise CannotTell('the page service does not answer: ' + (logs / 'service.log').read_text(encoding='utf-8', errors='replace')[-1500:])
                time.sleep(1)
        page = Browser(top, screens)
        steps(page, url, say, folder, name)
        found = trouble(logs / 'service.log')
        check('the service noted no error of its own', not found, found)
        verdict = 'FAIL' if bad else 'PASS'
    except Stop as error:
        print('STOPPED after', error, flush=True)
        verdict = 'FAIL'
    except (CannotTell, OSError, ValueError, KeyError) as error:
        print('BAD the check itself could not go on: %s: %s' % (type(error).__name__, error), flush=True)
        verdict = 'FAIL' if bad else 'CANNOT TELL'
    finally:
        if page is not None:
            if verdict != 'PASS':
                try:
                    page.picture('at the end')
                except (CannotTell, OSError, ValueError):
                    pass
            page.close()
        if service is not None:
            service.terminate()
            service.wait(20)
    for text in bad:
        print('bad:', text)
    print('VERDICT:', verdict, flush=True)
    return 0 if verdict == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(main())
