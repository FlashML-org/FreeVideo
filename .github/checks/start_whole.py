"""From the double click to a page a person can click and type in, and what keeps them waiting in the minute after that. (Windows)

    python start_whole.py <new work folder> <environment package .zip> <small program> <name>=<release folder> [<name>=<release folder> ...]

Each version is installed on a computer of its own (the real package, the published environment's own Python) and its icon is opened three
times: the first time, once more after Windows let go of all files it kept in memory (near to a start after the computer was switched on, not the
same), and at once again. The browser is Edge and was open before, as most people have one open; what Windows runs for a link names it.

FreeVideo's own window does not open the page by itself: a person presses Launch FreeVideo in it. That is done here with the mouse, as soon as the key
can be pressed. Told for each opening, in seconds from the double click: `window` something of FreeVideo is on the screen, `own` its own window,
`pressed` that key, `answers` the page service takes connections, `address_open` the browser was given the address, `page` a window of the browser has
FreeVideo's name, `drawn` the page drew something, `typed` a click into the field for the words and a letter arrived there; `from_the_press` is the
time from the key to that letter. Then for a
minute every wait above 0.3 s: of the page (`frame`), of a letter typed (`letter`) and of the page service (`service`), with the programs that
worked or read from the drive meanwhile.

FreeVideo reads the file its first video needs ahead, once it was started. So each is opened twice more with a file of 9 GB in that one's place, first
after Windows let go of it: `model forgotten` and `model again`, and a third time with nobody touching the page in that minute: `model untouched`.
READ AHEAD is what FreeVideo itself wrote down of it. A version that reads only once the card is loaded is asked to here, as there is no card, and is
told every two seconds that somebody types, as its own page tells it.

SERVICE is where the time from the key to the page service went. Last come an opening with FreeVideo's own source compiled beforehand
(`compiled`), and for the version measured last four with the protection of Windows on, which people have and these computers come without (`protected`,
each twice: in the first one the files are looked through). IMPORTS is how long each module takes to load.

What stands in: the graphics card is one that is said to be there, and that file holds nothing. So loading onto a card is not in any number here: no
waits in these numbers do not say that there are none on a computer with a card.
The clicks and letters in the page come from the browser's own interface for tools, not from a mouse. The last line is VERDICT: MEASURED or CANNOT TELL."""
import asyncio
import ctypes
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
WAIT = .3           # seconds; a person notices
WATCH = 60          # seconds after the first letter
MODEL = 9 * 2**30   # bytes
UNTIL = 180         # seconds for the whole way
PORT = 9333
CARD = 'GPU-00000000-0000-0000-0000-000000000000'
# What is asked of a card before a start, answered by a program of its own.
SMI = r'''
#include <stdio.h>
#include <string.h>
static const char *rows[][2] = {{"index", "0"}, {"uuid", "GPU-00000000-0000-0000-0000-000000000000"}, {"name", "NVIDIA GeForce RTX 4070"}, {"gpu_name", "NVIDIA GeForce RTX 4070"},
    {"driver_version", "591.44"}, {"compute_cap", "8.9"}, {"memory.total", "12282"}, {"memory.free", "11000"}, {"memory.used", "1282"}, {"memory.reserved", "200"},
    {"pci.bus_id", "00000000:01:00.0"}, {"utilization.gpu", "0"}, {"temperature.gpu", "40"}, {"mig.mode.current", "[N/A]"}, {"driver_model.current", "WDDM"}};
int main(int count, char **words) {
    for (int i = 1; i < count; i++) {
        if (!strcmp(words[i], "-L")) { puts("GPU 0: NVIDIA GeForce RTX 4070 (UUID: GPU-00000000-0000-0000-0000-000000000000)"); return 0; }
        if (!strncmp(words[i], "--query-gpu=", 12)) {
            char asked[2048]; strncpy(asked, words[i] + 12, sizeof asked - 1); asked[sizeof asked - 1] = 0;
            int first = 1;
            for (char *name = strtok(asked, ","); name; name = strtok(0, ",")) {
                const char *value = "[N/A]";
                while (*name == ' ') name++;
                for (unsigned k = 0; k < sizeof rows / sizeof *rows; k++) if (!strcmp(rows[k][0], name)) value = rows[k][1];
                printf(first ? "%s" : ", %s", value); first = 0;
            }
            puts(""); return 0;
        }
    }
    return 0;
}
'''
# Runs in the page before anything of its own.
LOOKS = '''(() => {
  if (window.top !== window || window.__fv) return;
  performance.setResourceTimingBufferSize(3000);
  const seen = window.__fv = {origin: performance.timeOrigin, typed: null, letters: 0, gaps: [], long: []};
  let last = performance.now();
  const frame = () => { const now = performance.now(); if (now - last > 300) seen.gaps.push([last, now - last]); last = now; requestAnimationFrame(frame); };
  requestAnimationFrame(frame);
  addEventListener('input', event => { seen.letters++; if (seen.typed === null) seen.typed = performance.now(); }, true);
  try { new PerformanceObserver(list => { for (const row of list.getEntries()) if (row.duration > 300) seen.long.push([row.startTime, row.duration]); }).observe({type: 'longtask', buffered: true}); } catch (error) {}
})()'''
# Each thing the page asked for, in seconds since the page began: asked, sent, first answer, all of it. A page has six connections to one address
# at most, so one that is sent long after it was asked waited for others. Only the path is kept.
ASKED = '''performance.getEntriesByType('resource').map(each => [new URL(each.name).pathname, ...[each.startTime, each.requestStart, each.responseStart, each.responseEnd].map(at => Math.round(at) / 1000)])'''
FIELD = '''(() => {
  const field = [...document.querySelectorAll('textarea, [contenteditable="true"], [contenteditable="plaintext-only"]')].find(each => { const box = each.getBoundingClientRect(); return box.width > 80 && box.height > 15 && box.top >= 0 && box.top < innerHeight; });
  if (!field) return null;
  const box = field.getBoundingClientRect(), x = box.left + Math.min(box.width / 2, 200), y = box.top + Math.min(box.height / 2, 20), over = document.elementFromPoint(x, y);
  return {x, y, free: !!over && (over === field || field.contains(over) || over.contains(field)), over: over && (over.tagName + '.' + over.className).slice(0, 80), focused: document.activeElement === field};
})()'''
DRAWN = "(performance.getEntriesByName('first-contentful-paint')[0] || {}).startTime ?? null"


class Browser:
    """A running browser, spoken to by its interface for tools: pages are looked at from their first moment on."""

    def __init__(self, port=PORT):
        self.port, self.pages, self.waiting, self.count, self.loop = port, {}, {}, 0, asyncio.new_event_loop()
        self.ready, self.error = threading.Event(), None
        threading.Thread(target=self._run, daemon=True).start()
        if not self.ready.wait(60) or self.error:
            raise RuntimeError('the browser does not answer: %s' % self.error)

    def _run(self):
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._read())
        except Exception as error:
            self.error = repr(error)
            self.ready.set()

    async def _read(self):
        import aiohttp
        async with aiohttp.ClientSession(trust_env=False) as session:
            for left in range(60, -1, -1):
                try:
                    async with session.get('http://127.0.0.1:%d/json/version' % self.port) as reply:
                        address = (await reply.json(content_type=None))['webSocketDebuggerUrl']
                        break
                except (OSError, aiohttp.ClientError):
                    if not left:
                        raise
                    await asyncio.sleep(.5)
            async with session.ws_connect(address, max_msg_size=0, heartbeat=None) as self.socket:
                await self._send('Target.setAutoAttach', dict(autoAttach=True, waitForDebuggerOnStart=True, flatten=True))
                self.ready.set()
                async for message in self.socket:
                    row = json.loads(message.data)
                    if 'id' in row:
                        future = self.waiting.pop(row['id'], None)
                        if future and not future.done():
                            future.set_result(row)
                    elif row['method'] == 'Target.attachedToTarget':
                        session_id, target = row['params']['sessionId'], row['params']['targetInfo']
                        if target['type'] == 'page':
                            self.pages[session_id] = target['targetId']
                            await self._send('Page.enable', {}, session_id)
                            await self._send('Page.addScriptToEvaluateOnNewDocument', dict(source=LOOKS), session_id)          # its answer comes only once the page goes on
                        await self._send('Runtime.runIfWaitingForDebugger', {}, session_id)
                    elif row['method'] == 'Target.detachedFromTarget':
                        self.pages.pop(row['params']['sessionId'], None)

    async def _send(self, method, params, session=None):
        self.count += 1
        number, future = self.count, self.loop.create_future()
        self.waiting[number] = future
        await self.socket.send_str(json.dumps(dict(id=number, method=method, params=params, **(dict(sessionId=session) if session else {}))))
        return future

    def ask(self, method, params=None, session=None, seconds=30):
        async def whole():
            return await asyncio.wait_for(await self._send(method, params or {}, session), seconds)
        row = asyncio.run_coroutine_threadsafe(whole(), self.loop).result(seconds + 5)
        if 'error' in row:
            raise RuntimeError('%s: %s' % (method, row['error']))
        return row['result']

    def value(self, session, text, seconds=30):
        return self.ask('Runtime.evaluate', dict(expression=text, returnByValue=True), session, seconds).get('result', {}).get('value')

    def looked_at(self, session):
        """Whether what looks at the page was in it already; it is now. A page that Windows opened was there without it now and then."""
        return self.value(session, '(() => { const there = !!window.__fv; %s; return there; })()' % LOOKS)

    def page_of_freevideo(self):
        """(session, address) of a page with a local address, or None."""
        for session in list(self.pages):
            try:
                address = self.value(session, 'location.href', 5)
            except Exception:
                continue
            if address and address.startswith(('http://127.0.0.1:', 'http://localhost:')) and '/json' not in address:
                return session, address
        return None

    def click(self, session, x, y):
        for kind in ('mousePressed', 'mouseReleased'):
            self.ask('Input.dispatchMouseEvent', dict(type=kind, x=x, y=y, button='left', clickCount=1), session)

    def letter(self, session, text='a'):
        """Seconds until the page took it."""
        began = time.monotonic()
        self.ask('Input.dispatchKeyEvent', dict(type='keyDown', text=text, key=text, unmodifiedText=text), session, 60)
        self.ask('Input.dispatchKeyEvent', dict(type='keyUp', key=text), session, 60)
        return time.monotonic() - began

    def close_pages(self):
        for session, target in list(self.pages.items()):
            if (self.page_of_freevideo() or (None,))[0] == session:
                self.ask('Target.closeTarget', dict(targetId=target))


class Work:
    """Which programs worked, and what was read from the drive, twice a second."""

    def __init__(self):
        import psutil
        self.psutil, self.rows, self.stop, self.last = psutil, [], threading.Event(), {}
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        drive = self.psutil.disk_io_counters()
        while not self.stop.wait(.5):
            at, now, row = time.time(), {}, []
            for process in self.psutil.process_iter(['name']):
                try:
                    with process.oneshot():
                        times, io = process.cpu_times(), process.io_counters()
                    now[process.pid] = (process.info['name'], times.user + times.system, io.read_bytes)
                except (self.psutil.Error, OSError, AttributeError):
                    continue
            for pid, (name, seconds, read) in now.items():
                before = self.last.get(pid, (name, 0, 0))
                if seconds - before[1] > .05 or read - before[2] > 2**20:
                    row.append(('%s %d' % (name, pid), seconds - before[1], read - before[2]))
            disk = self.psutil.disk_io_counters()
            if self.last:
                self.rows.append((at, row, (disk.read_bytes - drive.read_bytes) if disk and drive else 0))
            self.last, drive = now, disk

    def during(self, since, until):
        """{programs, drive MB} between two times of day."""
        cpu, read, drive = {}, {}, 0
        for at, row, disk in self.rows:
            if since - .1 <= at <= until + .6:
                drive += disk
                for name, seconds, size in row:
                    cpu[name], read[name] = cpu.get(name, 0) + seconds, read.get(name, 0) + size
        top = lambda rows, form: {name: round(form(value), 1) for name, value in sorted(rows.items(), key=lambda each: -each[1])[:3] if value}
        return dict(cpu_s=top(cpu, float), read_mb=top(read, lambda value: value / 2**20), drive_mb=round(drive / 2**20))

    def close(self):
        self.stop.set()
        self.thread.join(10)


def asked(address, name, value):
    """The page service's answer to what its page would send, or None where this version does not know it."""
    request = urllib.request.Request('/'.join(address.split('/')[:3]) + '/api/freevideo/video/' + name, json.dumps(value).encode(), {'Content-Type': 'application/json'})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=60) as reply:
            return json.loads(reply.read() or b'null') or {}
    except (OSError, ValueError):
        return None


class Service:
    """Whether the page service answers at once: its page is asked for four times a second."""

    def __init__(self, address):
        self.address, self.waits, self.stop = address, [], threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        while not self.stop.wait(.25):
            at, began = time.time(), time.monotonic()
            try:
                with opener.open(self.address, timeout=60) as reply:
                    reply.read(1)
                said = None
            except OSError as error:
                said = repr(error)[:100]
            if time.monotonic() - began > WAIT or said:
                self.waits.append((at, time.monotonic() - began, said))

    def close(self):
        self.stop.set()
        self.thread.join(70)


def press_launch(lift=False):
    """The mouse on the key at the lower right of FreeVideo's own window, if it is there to be pressed: in full colour, and nothing over it.
    (pressed, what was seen of each window). `lift`: a window that another one covers there is brought before the others first."""
    from ctypes import wintypes
    import first_click
    user, gdi = ctypes.WinDLL('user32'), ctypes.WinDLL('gdi32')
    user.GetDC.restype, user.GetDC.argtypes, user.ReleaseDC.argtypes = ctypes.c_void_p, [ctypes.c_void_p], [ctypes.c_void_p, ctypes.c_void_p]
    gdi.GetPixel.restype, gdi.GetPixel.argtypes = ctypes.c_uint32, [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    user.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user.WindowFromPoint.restype, user.WindowFromPoint.argtypes = ctypes.c_void_p, [wintypes.POINT]
    user.GetAncestor.restype, user.GetAncestor.argtypes = ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_uint]
    user.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, *[ctypes.c_int] * 4, ctypes.c_uint]
    found = []
    for window in first_click.windows_now():
        edges = (ctypes.c_long * 4)()
        if not user.GetWindowRect(window, edges):
            continue
        x, y = edges[2] - 104, edges[3] - 33
        covered = user.GetAncestor(user.WindowFromPoint(wintypes.POINT(x, y)), 2) != window
        if covered and lift:
            for place in (-1, -2):          # before all others, and then no longer held there
                user.SetWindowPos(window, place, 0, 0, 0, 0, 0x13)          # its place, its size and who has the keyboard stay
        screen = user.GetDC(None)
        try:
            colours = [gdi.GetPixel(screen, x + aside, y - 15) for aside in (-50, 0, 50)]
        finally:
            user.ReleaseDC(None, screen)
        found.append(dict(window=list(edges), covered=covered, colours=['%06x' % colour for colour in colours]))
        if not covered and all(colour != 0xffffffff and (colour >> 16 & 255) - (colour & 255) > 140 for colour in colours):
            user.SetCursorPos(x, y)
            for what in (2, 4):          # the left button goes down and up
                user.mouse_event(what, 0, 0, 0, 0)
            return True, found
    return False, found


def answers(port):
    try:
        socket.create_connection(('127.0.0.1', port), .2).close()
        return True
    except OSError:
        return False


LOOKED = {'pressed after %d s' % seconds: seconds for seconds in (1, 3, 6)}         # a person looks at the window first; the page service loads meanwhile


def followed(browser, click, seen, watch=WATCH, until=UNTIL, model=False, touched=True, press=press_launch, port=None, hold=0):
    """One opening. `seen()` gives the names of what is on the screen now: 'window', 'own', 'page'."""
    work = Work()
    try:
        began, clock, row, session, tried = time.time(), time.monotonic(), dict(window=None, own=None, pressed=None, answers=None, page=None, drawn=None, typed=None), None, 0
        row['began'] = began
        click()
        passed, notes, covered, there = (lambda: round(time.monotonic() - clock, 2)), [], None, False
        while passed() < until:
            for name in seen():
                if row.get(name) is None:
                    row[name] = passed()
            if row['pressed'] is None and (row['own'] is None or passed() - row['own'] >= hold):          # `hold`: the person looks first
                waited = 0 if row['own'] is None else passed() - row['own'] - hold
                pressed, looked = press(lift=waited > 1)
                if waited > 1 and any(each['covered'] for each in looked) and 'lifted' not in row:
                    row['lifted'] = passed()
                    notes.append('%.1f s: another window was over the key and was put behind; that wait is not FreeVideo\'s' % row['lifted'])
                if pressed:
                    row['pressed'] = passed()
                elif waited > 60:
                    notes.append('the key could not be pressed for a minute: %s' % (looked,))
                    break
            if port and row['pressed'] is not None and row['answers'] is None and answers(port):
                row['answers'] = passed()
            if session is None:
                found = browser.page_of_freevideo()
                if found:
                    session, address = found
                    row['address_open'] = passed()
            elif row['typed'] is None and time.monotonic() - tried > .2:
                tried = time.monotonic()
                try:
                    field = browser.value(session, FIELD)
                    if field and not there:            # what the page of a later version says once it is drawn: what it loads by itself is counted from then
                        there = True
                        threading.Thread(target=asked, args=(address, 'in-use', {}), daemon=True).start()
                    if field and not field['free'] and field['over'] != covered:
                        covered = field['over']
                        notes.append('%.1f s: over the field is %s' % (passed(), covered))
                    if field and not browser.looked_at(session):          # before the first letter, which would go unseen
                        notes.append('%.1f s: what looks at the page was not in it, and is now: no pause before this is known' % passed())
                    if field and field['free']:
                        browser.click(session, field['x'], field['y'])
                        browser.letter(session)
                    state = browser.value(session, 'window.__fv')
                    if state and state['typed'] is not None:
                        row['typed'] = round(state['origin'] / 1000 + state['typed'] / 1000 - began, 2)
                        row['from_the_press'] = None if row['pressed'] is None else round(row['typed'] - row['pressed'], 2)
                        drawn = browser.value(session, DRAWN)
                        row['drawn'] = None if drawn is None else round((state['origin'] + drawn) / 1000 - began, 2)
                        break
                except Exception as error:          # it goes to another address meanwhile
                    notes.append('%.1f s: %r' % (passed(), error))
                    session = None if session not in browser.pages else session
            time.sleep(.02)
        row['notes'] = notes[:8]
        if row['typed'] is None:
            row['waits'] = None
            if session:
                notes.append('the page says: %s' % (browser.value(session, "document.body ? document.body.innerText.slice(0, 300) : ''"),))
            return row
        said = asked(address, 'in-use', {})
        if model and said is not None:
            row['asked_to_read'] = asked(address, 'warm', dict(level='light'))
        service, waits, end, told_at = Service(address), [], time.monotonic() + watch, time.monotonic()
        while time.monotonic() < end:
            if touched:
                at = time.time()
                seconds = browser.letter(session)
                if seconds > WAIT:
                    waits.append(('letter', at, seconds, None))
                if said is not None and time.monotonic() - told_at > 2:
                    told_at = time.monotonic()
                    threading.Thread(target=asked, args=(address, 'in-use', {}), daemon=True).start()
            time.sleep(.4)
        service.close()
        state = browser.value(session, 'window.__fv')
        waits += [('service', at, seconds, said) for at, seconds, said in service.waits]
        waits += [('frame', (state['origin'] + at) / 1000, long / 1000, None) for at, long in state['gaps']]
        time.sleep(1)
        row['waits'] = [dict(of=kind, at=round(at - began, 1), seconds=round(seconds, 2), **(dict(said=said) if said else {}), **work.during(at, at + seconds))
                        for kind, at, seconds, said in sorted(waits, key=lambda each: each[1])]
        row['letters'] = state['letters']
        row['requests'], row['page_began'] = browser.value(session, ASKED), round(state['origin'] / 1000 - began, 2)
        row['drive_mb_while_watched'] = work.during(time.time() - watch - 1, time.time())['drive_mb']
        return row
    finally:
        work.close()


def of_freevideo(place):
    """[(process, its name)] that were started from the folders under `place`."""
    import psutil
    found, folder = [], str(place).lower()
    for process in psutil.process_iter(['name', 'exe', 'cmdline']):
        words = ' '.join([process.info['exe'] or '', *(process.info['cmdline'] or ())]).lower()
        if folder in words and process.pid != os.getpid():
            found.append((process, process.info['name']))
    return found


def left_alone(click, place, seconds=120):
    """Opened, looked at for two minutes with no key pressed, and closed by its own cross: what its processes hold meanwhile, and who is there afterwards."""
    import first_click
    import psutil
    user = ctypes.WinDLL('user32')
    user.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    click()
    began, windows, held = time.monotonic(), [], {}
    while not windows and time.monotonic() - began < 90:
        time.sleep(.2)
        windows = first_click.windows_now()
    if not windows:
        return dict(window=None)
    there = time.monotonic()
    for at in (10, 30, 60, seconds):
        time.sleep(max(0, there + at - time.monotonic()))
        rows = []
        for process, name in of_freevideo(place):
            try:
                rows.append((name, round(process.memory_info().private / 2**20), round(sum(process.cpu_times()[:2]), 1)))
            except psutil.Error:
                pass
        held['%d s' % at] = dict(mb=sum(row[1] for row in rows), processes=sorted(rows, key=lambda row: -row[1])[:8])
    for window in first_click.windows_now():
        user.PostMessageW(window, 0x10, None, None)
    closed = time.monotonic()
    while of_freevideo(place) and time.monotonic() - closed < 40:
        time.sleep(.2)
    return dict(window=round(there - began, 2), held=held, gone_after=round(time.monotonic() - closed, 1), left=[name for _, name in of_freevideo(place)], windows=len(first_click.windows_now()))


def told(name, how, row):
    print('OPENING', json.dumps(dict(version=name, how=how, **{key: value for key, value in row.items() if key not in ('waits', 'requests')}), ensure_ascii=False), flush=True)
    for path, asked_at, sent, first, done in sorted(row.get('requests') or (), key=lambda each: each[1] - each[4])[:20]:          # the longest; all of them are in the .json
        if done - asked_at > WAIT:
            print('REQUEST', name, how, json.dumps(dict(path=path, at=round(row['page_began'] + asked_at, 2), not_sent_for=round(max(sent - asked_at, 0), 2), no_answer_for=round(max(first - sent, 0), 2), arriving=round(max(done - first, 0), 2))), flush=True)
    for wait in row.get('waits') or ():
        print('WAIT', name, how, json.dumps(wait, ensure_ascii=False), flush=True)
    if row['waits'] is not None:
        print('NOTE %s, %s: %s waits above %s s after the first letter, the longest %.2f s' % (name, how, len(row['waits']), WAIT, max([each['seconds'] for each in row['waits']] or [0])), flush=True)


def edge(folder):
    """Edge, open, and the one that Windows opens a link with."""
    import winreg
    from browser_ways_check import registry
    program = next(path for base in ('ProgramFiles(x86)', 'ProgramFiles') for path in [Path(os.environ[base]) / 'Microsoft/Edge/Application/msedge.exe'] if path.is_file())
    flags = ['--remote-debugging-port=%d' % PORT, '--user-data-dir=%s' % folder, '--no-first-run', '--no-default-browser-check', '--lang=en-US',
             '--disable-features=CalculateNativeWinOcclusion', '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding']
    kinds = {'MSEdgeHTM', 'http'}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice') as key:
            kinds.add(winreg.QueryValueEx(key, 'ProgId')[0])
    except OSError:
        pass
    for kind in kinds:
        registry(r'Software\Classes\%s\shell\open\command' % kind, '"%s" "--user-data-dir=%s" --no-first-run "%%1"' % (program, folder))
    print('NOTE a link is opened by', sorted(kinds), flush=True)
    return subprocess.Popen([str(program), *flags, 'about:blank'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)


def service_steps(home, row):
    """Where the time from the key to the service went, in seconds from the double click: what the service wrote of its own start."""
    folders = sorted((home / 'comfy-runs').glob('*'), key=lambda path: path.stat().st_mtime)
    note = folders[-1] / 'steps.txt' if folders else None
    if note is None or not note.is_file():
        return dict(said='nothing was written down')
    steps = [line.split() for line in note.read_text(encoding='utf-8', errors='replace').splitlines() if line.startswith('step ')]
    begun = note.stat().st_ctime - row['began']          # on Windows that is when the file was made
    at = {name: float(seconds) for _, seconds, name in steps}
    groups = [(round(float(after[1]) - float(before[1]), 1), after[2]) for before, after in zip(steps, steps[1:])]
    return dict(pressed=row['pressed'], folder_made=round(folders[-1].stat().st_ctime - row['began'], 2), python_runs=round(begun, 2),
                **{name: round(begun + at[name], 2) for name in ('loaded', 'built', 'listens') if name in at}, answers=row['answers'], longest=sorted(groups, reverse=True)[:8])


IMPORTS = '''
import importlib, sys, time
sys.path.insert(0, sys.argv[1])
began = time.perf_counter()
for name in sys.argv[2].split(','):
    for way in (name, '.'.join(name.rsplit('_', 1))):          # a part in a folder of its own is written down with a _
        try:
            importlib.import_module('freevideo_engine.' + way)
            break
        except ModuleNotFoundError as error:
            last = error
        except Exception as error:
            last = error
            break
    else:
        print('NOT', name, last)
print('ALL %.2f s, %d modules, of them FreeVideo\\'s %d' % (time.perf_counter() - began, len(sys.modules), sum(name.startswith('freevideo_engine') for name in sys.modules)))'''


def imports(python, source, note, title):
    """Every module the service loads, one process for all of them, as it does: how long each took by itself."""
    names = [line.split()[2].removeprefix('group_') for line in note.read_text(encoding='utf-8').splitlines() if line.startswith('step ') and ' group_' in line]
    done = subprocess.run([str(python), '-B', '-X', 'importtime', '-c', IMPORTS, str(source), ','.join(names)], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=180)
    rows = []
    for line in done.stderr.splitlines():
        parts = line.removeprefix('import time:').split('|')
        if line.startswith('import time:') and len(parts) == 3 and parts[0].strip().isdigit():
            rows.append((int(parts[0]) / 1e6, parts[2].strip()))
    own = [seconds for seconds, name in rows if name.startswith('freevideo_engine')]
    print('IMPORTS', title, done.stdout.strip().replace('\n', '; ')[-600:], '- by themselves: FreeVideo\'s %.2f s, others %.2f s; the longest' % (sum(own), sum(seconds for seconds, _ in rows) - sum(own)),
          [(round(seconds, 2), name) for seconds, name in sorted(rows, reverse=True)[:25]], flush=True)


def protect():
    """The protection of Windows on with nothing left out, as a person has it. It stays so to the end: what is measured without it comes before."""
    import first_click
    from scripts import scan_windows_release
    try:
        scan_windows_release.enable_realtime()
        print('NOTE', first_click.protection(), flush=True)
        return True
    except Exception as error:
        print('NOTE the protection could not be turned on here:', str(error)[-300:], flush=True)
        return False


def installs(back_check):
    """As back_check installs it, with this environment's Python and what its own start wrote down."""
    return back_check.INSTALL.replace("machine = dict.fromkeys(", "python, known = sys.argv[7], json.loads(Path(sys.argv[8]).read_text(encoding='utf-8'))\nmachine = dict.fromkeys(", 1).replace(
            "machine.update(ready=True,", "machine = dict({key: value for key, value in known.items() if not key.startswith('portable')}, comfy_root=str(files), source=str(deployed))\nmachine.update(ready=True,", 1)


def main():
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise SystemExit('this changes what Windows opens a link with, and ends programs: it runs only on a computer of GitHub that is thrown away afterwards')
    import psutil
    import back_check
    import first_click
    import offline_first
    from freevideo_engine import start_program
    from kept_files import forget_files
    from start_seen import picture, small_windows
    work, package, small = (Path(value).resolve() for value in sys.argv[1:4])
    versions = [(name, Path(folder).resolve()) for name, folder in (each.split('=', 1) for each in sys.argv[4:])]
    work.mkdir(parents=True)
    offline_first.as_most_computers()
    tools = work / 'tools'
    tools.mkdir()
    (tools / 'smi.c').write_text(SMI, encoding='utf-8')
    subprocess.run([sys.executable, '-m', 'ziglang', 'cc', '-target', 'x86_64-windows-gnu', '-O2', '-o', str(tools / 'nvidia-smi.exe'), str(tools / 'smi.c')], check=True)
    os.environ['PATH'] = str(tools) + os.pathsep + os.environ['PATH']
    os.environ.pop('CUDA_VISIBLE_DEVICES', None)
    os.environ['FREEVIDEO_PAGE_ENVIRONMENT'] = 'off'        # the page runs in the environment's own Python, as in an offline installation

    def titles():
        import ctypes
        from ctypes import wintypes
        user, found = ctypes.windll.user32, []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def each(window, _):
            if user.IsWindowVisible(window):
                text, kind = ctypes.create_unicode_buffer(300), ctypes.create_unicode_buffer(100)
                user.GetWindowTextW(window, text, 300)
                user.GetClassNameW(window, kind, 100)
                if kind.value.startswith('Chrome_WidgetWin') and 'FreeVideo' in text.value:
                    found.append(text.value)
            return True
        user.EnumWindows(each, 0)
        return found

    def seen():
        own = bool(first_click.windows_now())
        return [name for name, there in (('window', own or bool(small_windows())), ('own', own), ('page', bool(titles()))) if there]
    rows, open_edge, browser = [], None, None
    try:
        open_edge = edge(work / 'browser')
        browser = Browser()
        source = offline_first.unpack(str(versions[0][1] / 'FreeVideo.exe'), work)
        roots, text = offline_first.ask(sys.executable, offline_first.IMPORT, source, work / 'environment', package)
        if not roots:
            raise back_check.CannotTell('the environment was not unpacked: %s' % text)
        runtime = Path(roots[0])
        state, text = offline_first.ask(sys.executable, offline_first.PREPARE, source, runtime)
        python = runtime / 'python/python.exe'
        machine, more = offline_first.ask(python, offline_first.START, source, runtime)
        if not machine:
            raise back_check.CannotTell('the environment does not start: %s %s' % (text, more))
        ahead = work / 'models/text_encoders/words.safetensors'
        machine.update(encoder=ahead.name, encoder_model_root=str(ahead.parents[1]))
        (work / 'machine.json').write_text(json.dumps(machine), encoding='utf-8')
        install = installs(back_check)
        for name, folder in versions:
            version, place = back_check.Version(folder, work / (name + '-files')), work / name
            place.mkdir()
            computer, port = back_check.Computer(place), back_check.free_port()
            computer.env.pop('CUDA_VISIBLE_DEVICES', None)
            made = computer.code(version, install, version.update, computer.place, port, python, work / 'machine.json')
            if made.returncode:
                raise back_check.CannotTell('the installation was not made: ' + made.stderr[-1500:])
            home, icon = computer.place / 'FreeVideo-engine/launcher', None
            program = home / 'application' / back_check.sha(version.launcher) / 'FreeVideo.exe'
            program.parent.mkdir(parents=True, exist_ok=True)
            if not program.is_file():
                shutil.copy2(version.launcher, program)
            target, kept = program, None
            if name != 'before':            # the version before has no small program
                front = home / 'application' / start_program.given()['sha256'] / 'FreeVideo.exe'
                front.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(small, front)
                target, kept = front, home / 'opened' / program.parent.name[:16] / 'files.txt'
            icon = computer.icon(str(target))
            # Once the protection is on it stays on, so only the version measured last is opened with it: the other one on another computer.
            last = ('compiled, protected', 'compiled, protected again', 'protected', 'protected again') if name == versions[-1][0] else ()
            guarded, deployed = False, Path(json.loads((home.parent / 'machine.json').read_text(encoding='utf-8'))['source'])
            try:
                for how in ('first', 'files forgotten', 'again', *LOOKED, 'model forgotten', 'model again', 'model untouched', 'compiled', 'compiled, looked at first', *last):
                    if how == 'compiled':          # what Python would otherwise make of FreeVideo's own source anew at each start
                        note = max((home / 'comfy-runs').glob('*/steps.txt'), key=lambda path: path.stat().st_mtime)
                        print('NOTE compiled before:', len(list(deployed.rglob('*.pyc'))), 'of', len(list((deployed / 'freevideo_engine').rglob('*.py'))), flush=True)
                        imports(python, deployed, note, name + ', source alone')
                        at = time.monotonic()
                        subprocess.run([str(python), '-m', 'compileall', '-q', str(deployed / 'freevideo_engine')], timeout=300)
                        print('NOTE compiled in %.1f s: %d files' % (time.monotonic() - at, len(list(deployed.rglob('*.pyc')))), flush=True)
                        imports(python, deployed, note, name + ', compiled')
                    if how == 'compiled, protected':          # as a person has it: these computers are without it
                        guarded = protect()
                    if 'protected' in how and not guarded:
                        continue
                    if how == 'protected':
                        for path in list(deployed.rglob('*.pyc')):
                            path.unlink()
                    if how == 'model forgotten':
                        ahead.parent.mkdir(parents=True, exist_ok=True)
                        part, began = os.urandom(2**22), time.monotonic()
                        with ahead.open('wb') as file:
                            for _ in range(MODEL // len(part)):
                                file.write(part)
                            file.flush()
                            os.fsync(file.fileno())
                        print('NOTE a file of %d GB was written in %.0f s' % (MODEL // 2**30, time.monotonic() - began), flush=True)
                    if how.endswith(('forgotten', 'untouched')):
                        print('NOTE Windows let go of its files:', forget_files(), flush=True)
                    row = followed(browser, icon, seen, watch=20 if how == 'first' else 8 if how.startswith(('compiled', 'protected')) or how in LOOKED else WATCH, model=how.startswith('model'), touched=how != 'model untouched', port=port, hold=6 if how.endswith('looked at first') else LOOKED.get(how, 0))
                    rows.append((name, how, row))
                    told(name, how, row)
                    print('SERVICE', name, how, json.dumps(service_steps(home, row)), flush=True)
                    picture(work, '%s-%s' % (name, how.replace(' ', '-')))
                    (work / 'pictures').mkdir(exist_ok=True)
                    (work / 'pictures' / ('%s-%s.json' % (name, how.replace(' ', '-')))).write_text(json.dumps(row), encoding='utf-8')
                    report = computer.place / 'FreeVideo-engine/startup-prewarm.json'
                    if report.is_file():
                        value = json.loads(report.read_text(encoding='utf-8'))
                        print('READ AHEAD', name, how, json.dumps({key: value[key] for key in ('state', 'reason', 'read_bytes', 'done_bytes', 'elapsed_seconds', 'seconds', 'bytes_per_second') if key in value}), flush=True)
                        report.unlink()
                    elif how.startswith('model'):
                        print('READ AHEAD', name, how, 'nothing written down: not begun, or not at its end', flush=True)
                    end = time.monotonic() + 120
                    while how == 'first' and kept and not kept.is_file() and time.monotonic() < end:
                        time.sleep(1)
                    if how == 'first' and kept:
                        print('NOTE its files are kept:', kept.is_file(), flush=True)
                    browser.close_pages()
                    computer.close()
                    if how == 'first' and row['typed'] is None:
                        if name != 'before':
                            raise back_check.CannotTell('the page of %s was not there to type in: %s' % (name, row))
                        print('NOTE the version before was not measured, only this one: its page was not there to type in: %s' % row, flush=True)
                        break
                print('ALONE', name, json.dumps(left_alone(icon, computer.place)), flush=True)
            finally:
                computer.close()
                ahead.unlink(missing_ok=True)
                for path in json.loads(made.stdout.splitlines()[-1]):          # the next version makes its own
                    Path(path).unlink(missing_ok=True)
    except (back_check.CannotTell, subprocess.SubprocessError, RuntimeError, StopIteration) as error:
        print('NOTE', str(error)[-3000:], flush=True)
        for log in sorted((path for path in work.rglob('*.log') if work / 'browser' not in path.parents and path.stat().st_size), key=lambda path: -path.stat().st_mtime)[:12]:
            print('NOTE the end of', log.name, log.read_text(encoding='utf-8', errors='replace')[-1200:], flush=True)
        picture(work, 'ended')
        print('VERDICT: CANNOT TELL')
        return 1
    finally:
        if open_edge:
            for process in psutil.process_iter(['name']):
                if process.info['name'] == 'msedge.exe':
                    try:
                        process.kill()
                    except psutil.Error:
                        pass
    measured = [row['typed'] is not None for name, _, row in rows if name != 'before']
    print('VERDICT:', 'MEASURED' if measured and all(measured) else 'CANNOT TELL')
    return 0


if __name__ == '__main__':
    sys.exit(main())
