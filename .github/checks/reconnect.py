"""A download whose connection goes away in the middle says so, waits, and goes on by itself, in the launcher's own window.

    python reconnect.py <folder of this package> <new empty folder>              Windows, Linux

The acceleration page is opened, the fastest way of sampling chosen, and "Download and use" pressed, as in accel_window.py, whose
stand-ins this uses: the file comes from a server in this check, which is taken away in the middle for 40 seconds and then is back at
the same address. No firewall, no setting of this computer is touched. Nobody presses anything after the first press.

broken   the server is gone and every connection to it is reset, as when a router starts anew
silent   the server is gone too, but the connection that was open stays open and brings nothing, as when a cable is pulled

What must hold, for both: the line on the page says that there is no network while it is so, and no longer once the download goes on; what
is here is not fetched again; the file is whole at the end, and in use; nothing half is left.

The product waits a minute at most between two looks, so it may go on a while after the server is back: how long is printed, and decides
nothing below two and a half minutes. Not shown here: a computer whose own network goes away, where names are not found either.

Needs what accel_window.py needs, and that file beside this one. The last line is VERDICT: PASS, FAIL or CANNOT TELL; 0 for PASS alone."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import socket
import struct
import sys
import threading
import time

import accel_window as page
from accel_window import FASTEST, FILES, WEIGHT, CannotTell, Version, say

AWAY_SECONDS, CASES = 40, ('broken', 'silent')
STEP = r'''
elif step == 'cut':
    click(next(one.objectName() for one in every() if one.objectName().startswith('accelTab_sampler')))
    click('accelPiece_' + FASTEST)
    until(lambda: FASTEST in state()['layers'], 'the piece on the stack'); click('accelGo')
    until(lambda: state()['apply'] == 'downloading', 'the download')
    until(lambda: (engine / 'half').exists(), 'half of it', 60)
    began, rows = time.time(), []
    def look():
        loading = value('loading') or {}
        now = [loading.get('state'), loading.get('reason'), ''.join('#' if letter.isdigit() else letter for letter in text('accelLine')), text('accelGo') and ''.join('#' if letter.isdigit() else letter for letter in text('accelGo'))]
        if not rows or rows[-1][1:] != now: rows.append([round(time.time() - began, 1), *now])
        return now
    look(); picture('before'); (engine / 'cut').touch()
    until(lambda: look()[1] == 'offline', 'the word that there is no network', 100); pump(20); look(); picture('away')
    until(lambda: look()[1] != 'offline' and (engine / 'back').exists(), 'the end of that word', 150); look(); picture('goes-on')
    until(lambda: not value('loading') and in_use() and (levels is None or FASTEST in state()['layers']), 'it in use when all is here', 150); look(); picture('arrived')
    said['rows'] = rows; said['began'] = began; said['state'] = state()
'''
before = "elif step == 'goes-on':\n"
assert page.WINDOW.count(before) == 1, 'the steps of accel_window.py are others now'
page.WINDOW = page.WINDOW.replace(before, STEP.lstrip('\n') + before)


class Host(page.Host):
    """The server of accel_window.py, which can be taken away and brought back at its address."""
    def __init__(self):
        super().__init__()
        self.open, self.quiet = set(), threading.Event()
        self.quiet.set()
        self.port, self.handler, host = self.http.server_port, self.http.RequestHandlerClass, self

        class Handler(self.handler):
            def setup(self):
                super().setup()
                host.open.add(self.connection)
                write = self.wfile.write

                def held(data):
                    host.quiet.wait()       # silent: the connection stays, and nothing comes
                    return write(data)
                self.wfile.write = held

            def finish(self):
                host.open.discard(self.connection)
                try:
                    super().finish()
                except OSError:
                    pass
        self.kind = Handler
        self.http.RequestHandlerClass = Handler

    def away(self, silent):
        self.held = list(self.open)
        if silent:
            self.quiet.clear()
        self.http.shutdown()
        self.http.server_close()
        if not silent:
            self.end()

    def end(self):
        for one in self.held:
            try:
                one.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('hh' if page.WINDOWS else 'ii', 1, 0))      # a reset, no goodbye
                one.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def back(self):
        self.end()          # what was silent never comes to life again
        self.quiet = threading.Event()
        self.quiet.set()
        self.http = ThreadingHTTPServer(('127.0.0.1', self.port), self.kind)
        self.http.daemon_threads = True
        threading.Thread(target=self.http.serve_forever, daemon=True).start()


def walk(version, work, name):
    host = Host()
    house = page.House(work / ('电脑 ' + name), version, host.address)
    noted = {}

    def server():
        while host.sent.get(WEIGHT, 0) < 6 * 2**20:
            time.sleep(.1)
        (house.engine / 'half').touch()
        while not (house.engine / 'cut').exists():
            time.sleep(.05)
        host.away(name == 'silent')
        noted['away'] = time.time()
        time.sleep(AWAY_SECONDS)
        noted.update(had=max((path.stat().st_size for path in house.models.rglob('*.partial')), default=0), count=len(host.asked))
        host.slow = False
        host.back()
        noted['back'] = time.time()
        (house.engine / 'back').touch()
    threading.Thread(target=server, daemon=True).start()
    try:
        said = house.window('cut', 'zh' if name == 'broken' else 'en')
    finally:
        house.end_downloaders()
        host.http.shutdown()
    later = host.asked[noted['count']:]
    rows = said['rows']
    print(name, json.dumps(dict(noted=noted, later=later), ensure_ascii=False), flush=True)
    away = next(row for row in rows if row[2] == 'offline')
    after = next((row for row in rows if row[0] > away[0] and row[2] != 'offline'), None)
    if not 6 * 2**20 <= noted['had'] < len(FILES[WEIGHT]):
        raise CannotTell('the server was not taken away in the middle: %d bytes were here' % noted['had'])
    shown = said['began'] + away[0] - noted['away']
    print('    the page said so %.0f s after the server was gone; the download went on %.0f s after it was back' % (
        shown, said['began'] + (after or away)[0] - noted['back']), flush=True)
    say(shown < AWAY_SECONDS, name + ': the page says that there is no network while it is so', rows)
    said_line = [row for row in rows if row[2] == 'offline'][-1]
    words = ('没有网络，恢复后自动继续下载', 'No network. The download continues when it is back')
    say(any(word in str(said_line[3]) for word in words), name + ': in these words', said_line)
    say(after is not None and not any(word in str(row[3]) for row in rows if row[0] >= after[0] for word in words),
        name + ': and no longer once the download goes on', rows)
    say(not any(row[1] == 'failed' for row in rows), name + ': it is at no time shown as failed', rows)
    weight = [begin for file, begin in later if file == WEIGHT]
    say(weight == [noted['had']], name + ': it goes on from the byte that was here, and fetches nothing twice', later, noted)
    say(list(said['now']) == ['light'], name + ': all is here, and it is in use with nobody pressing anything', said)
    there = next(iter(house.models.rglob(Path(WEIGHT).name)), None)
    say(there is not None and there.read_bytes() == FILES[WEIGHT], name + ': the file is whole')
    say(not list(house.models.rglob('*.partial*')), name + ': nothing half is left beside it')


def main():
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    work = Path(sys.argv[2]).resolve()
    if work.exists() and any(work.iterdir()):
        raise SystemExit('the work folder must be new')
    work.mkdir(parents=True, exist_ok=True)
    try:
        version = sys.argv[1] if isinstance(sys.argv[1], Version) else Version(Path(sys.argv[1]).resolve(), work)
        page.OPEN[0] = tuple(map(int, version.name.split('.')[:3])) >= page.OPENS_WITH
        for name in CASES:
            walk(version, work, name)
    except CannotTell as error:
        print('VERDICT: CANNOT TELL,', error, flush=True)
        return 2
    print('VERDICT:', 'FAIL' if page.bad else 'PASS', flush=True)
    return bool(page.bad)


if __name__ == '__main__':
    sys.exit(main())
