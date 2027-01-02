"""A large file comes whole, by itself, over a line that breaks: real curl, and a server beside it that breaks off where it is told to.

    python breaking_downloads.py <folder of freevideo_engine> <new work folder> [--rounds 20] [--only name ...] [--side 6] [--seen-red]

Each case is run so many times, each time in a process of its own, for what goes wrong depends on which part is first. It passes when the file is there
with the right bytes, nothing is left beside it, and nobody had to ask once more. The file is small and its parts are too, so the
ways are the same and a case takes seconds. --seen-red: this source is one that has the fault; the check passes when it is seen.
The last line is VERDICT: PASS or FAIL.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.server
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import threading
import time
import traceback

PART, PARTS, LIMIT = 2**17, 16, 180          # bytes of a part, parts of the file, seconds for one round


class Site(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, data, rule):
        super().__init__(('127.0.0.1', 0), Handler)
        self.data, self.rule, self.mutex, self.asked, self.broken = data, rule, threading.Lock(), [], 0
        self.opened = time.monotonic()
        threading.Thread(target=self.serve_forever, kwargs=dict(poll_interval=.05), daemon=True).start()

    def handle_error(self, *_):
        pass                    # curl was ended: nobody is there any more

    def address(self, name):
        return 'http://127.0.0.1:%d/%s' % (self.server_port, name)


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *_):
        pass

    def do_GET(self):
        site, data = self.server, self.server.data
        asked = re.fullmatch(r'bytes=(\d+)-(\d*)', self.headers.get('Range', ''))
        first, last = (int(asked[1]), min(int(asked[2] or len(data) - 1), len(data) - 1)) if asked else (0, len(data) - 1)
        with site.mutex:
            number = len(site.asked)
            site.asked.append((self.path, first, last))
        # What the rule says: a status in place of the file, an address to go to, or after how many bytes to break off, and how long before each block.
        said = site.rule(site, self.path, number, first, last) or {}
        time.sleep(said.get('late', 0))
        if 'status' in said:
            with site.mutex:
                site.broken += said['status'] != 302
            self.send_response(said['status'])
            if 'to' in said:
                self.send_header('Location', said['to'])
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        body = data[first:last + 1]
        self.send_response(206 if asked else 200)
        if asked:
            self.send_header('Content-Range', 'bytes %d-%d/%d' % (first, last, len(data)))
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        end = said.get('breaks', len(body))
        for at in range(0, min(end, len(body)), 2**14):
            self.wfile.write(body[at:min(at + 2**14, end)])
            self.wfile.flush()
            time.sleep(said.get('wait', .002))
        if end < len(body):
            with site.mutex:
                site.broken += 1
            if said.get('reset'):
                import socket
                import struct
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
                self.connection.close()
            self.close_connection = True


def breaks(where, times=1, reset=False, source=None, before=False):
    """A rule: the connection that brings the part `where` breaks off in the middle of it, so many times, or `before` its first byte. It is
    slow until then, so that the others get ahead of it."""
    def rule(site, path, number, first, last):
        if (source is None or path == source) and first <= where * PART <= last and site.broken < times:
            return dict(breaks=where * PART - first + (0 if before else PART // 3), wait=.03, reset=reset, late=.15 if before else 0)
    return rule


def three(site, path, number, first, last):
    """Three connections break off in the middle, one after the other, whatever they bring."""
    return dict(breaks=PART // 3, wait=.03) if site.broken < 3 and number % 2 == 0 else None


def line_gone(site, path, number, first, last):
    """Everything breaks off at once, and for two seconds nobody gets any further."""
    now = time.monotonic() - site.opened
    return dict(breaks=2**14 if now > .25 else 2**15, wait=.05) if site.broken < 4 or now < 2.2 else None


def answers(*statuses):
    """The site turns away who asks for the beginning, once with each of these, while other parts come already."""
    def rule(site, path, number, first, last):
        if not first and site.broken < len(statuses):
            return dict(status=statuses[site.broken], late=.15)
        return dict(wait=.01)
    return rule


def signed(site, path, number, first, last):
    """An address leads to another that is good for a moment only, as those of the model sites do."""
    if path == '/file':
        return dict(status=302, to=site.address('signed-%d' % int((time.monotonic() - site.opened) / .4)))
    if int(path.rsplit('-', 1)[1]) < int((time.monotonic() - site.opened) / .4) - 1:
        return dict(status=403)
    return dict(breaks=0 if not first else PART // 2, wait=.03, late=.1 if not first else 0) if site.broken < 3 else None


CASES = {       # name: (rule, what else)
    'nothing breaks': (lambda *_: None, {}),
    'the first part': (breaks(0), {}),
    'the first part, reset': (breaks(0, reset=True), {}),
    'before the first byte': (breaks(0, before=True), {}),
    'before the first byte, reset': (breaks(0, reset=True, before=True), {}),
    'before the first byte, three times': (breaks(0, 3, before=True), {}),
    'the middle': (breaks(PARTS // 2), {}),
    'the last part': (breaks(PARTS - 1), {}),
    'three times one after the other': (three, {}),
    'a line that is gone for two seconds': (line_gone, {}),
    'the first part, then another source': (breaks(0, 99, source='/file', before=True), dict(other=True)),
    'turned away with 403': (answers(403), {}),
    'turned away with 429': (answers(429, 429), {}),
    'the server is at fault, 500 502 503': (answers(500, 502, 503), {}),
    'an address that is good for a moment': (signed, {}),
    'with a speed limit': (breaks(0, before=True), dict(numbers=dict(speed_limit=4))),
    'the speed limit changes meanwhile': (breaks(0, 2, before=True), dict(numbers=dict(speed_limit=2), later=dict(speed_limit=6))),
    'the connections change meanwhile': (breaks(0, 2, before=True), dict(numbers=dict(connections=4), later=dict(connections=8))),
}


def one(source, work, name):
    """One round, in a process of its own: the last line it prints says how it went."""
    sys.path.insert(0, str(source))
    from freevideo_engine import download_hash, download_parts, network
    rule, more = CASES[name]
    download_parts.FROM_BYTES, download_parts.PART_BYTES, download_hash.FROM_BYTES, download_hash.LOOK, download_hash.BLOCK = 2 * PART, PART, 2 * PART, .05, 2**14
    work.mkdir(parents=True)
    data, path, settings, events = os.urandom(PARTS * PART + 777), work / '模型 1' / 'model.safetensors', work / 'download-settings.json', []
    path.parent.mkdir()
    settings.write_text(json.dumps(dict(source='auto', **more.get('numbers', {}))), encoding='utf-8')
    site = Site(data, rule)
    if 'later' in more:
        def change():
            time.sleep(.6)
            settings.write_text(json.dumps(dict(source='auto', **more['later'])), encoding='utf-8')
        threading.Thread(target=change, daemon=True).start()
    sources = [('official', site.address('file'))] + ([('hf-mirror', site.address('other'))] if more.get('other') else [])
    told, begun = '', time.monotonic()
    try:
        # As image_pack._transfer asks for the files of a model.
        network.download(sources, path, hashlib.sha256(data).hexdigest(), lambda *_: None, size=len(data), category='image-models', keep_going=True, keep_partial=True,
                         stall_seconds=30, slow_seconds=15, low_speed_limit=64 * 1024, cycles=4, patient=True,
                         network=dict(timeout_seconds=5, quiet=True, event_callback=events.append, download_settings_path=str(settings)))
        left = sorted(one.name for one in path.parent.iterdir() if one != path and not one.name.endswith('.source.json'))
        if path.read_bytes() != data:
            told = 'the bytes are others'
        elif left:
            told = 'left beside it: ' + ', '.join(left)
    except BaseException as error:      # noqa: BLE001 - whatever ends it is what is looked for
        last = traceback.extract_tb(error.__traceback__)[-1]
        told = '%s: %s (%s:%d)' % (type(error).__name__, str(error).replace(str(work), '...')[:300], Path(last.filename).name, last.lineno)
    print(json.dumps(dict(ok=not told, told=told, seconds=round(time.monotonic() - begun, 1), broken=site.broken, asked=len(site.asked),
                          went=[' '.join(str(row[key]) for key in ('action', 'reason', 'http_status', 'connections') if row.get(key) not in (None, '')) for row in events][-25:])), flush=True)
    sys.stdout.flush()
    os._exit(0)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('source', type=Path)
    parser.add_argument('work', type=Path)
    parser.add_argument('--rounds', type=int, default=20)
    parser.add_argument('--side', type=int, default=6)
    parser.add_argument('--only', nargs='*')
    parser.add_argument('--seen-red', action='store_true')
    parser.add_argument('--one')
    asked = parser.parse_args()
    if asked.one:
        return one(asked.source.resolve(), asked.work.resolve(), asked.one)
    asked.work.mkdir(parents=True)
    names = [name for name in CASES if not asked.only or name in asked.only]

    def run(job):
        name, number = job
        command = [sys.executable, '-B', str(Path(__file__).resolve()), str(asked.source), str(asked.work / ('%d-%d' % (names.index(name), number))), '--one', name]
        try:
            ended = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=LIMIT, env=dict(os.environ, PYTHONUTF8='1'))
            lines = ended.stdout.decode('utf-8', 'replace').splitlines()
            said = json.loads(lines[-1]) if lines and lines[-1].startswith('{"ok"') else dict(ok=False, told='ended with %s: %s' % (ended.returncode, ended.stderr.decode('utf-8', 'replace')[-600:]))
        except subprocess.TimeoutExpired:
            said = dict(ok=False, told='not done after %d seconds' % LIMIT)
        return name, said
    jobs = [(name, number) for number in range(asked.rounds) for name in names]
    with ThreadPoolExecutor(asked.side) as pool:
        ended = list(pool.map(run, jobs))
    red, unbroken = [], []
    for name in names:
        rows = [said for each, said in ended if each == name]
        bad = [said for said in rows if not said['ok']]
        times = [said['seconds'] for said in rows if 'seconds' in said]
        print('%s %s: %d of %d came by themselves, %s s at most, broken off %d times' % ('PASS' if not bad else 'FAIL', name, len(rows) - len(bad), len(rows), max(times, default='-'),
                                                                                       sum(said.get('broken', 0) for said in rows)), flush=True)
        if name != 'nothing breaks' and not any(said.get('broken') for said in rows):
            unbroken.append(name)
        for told in sorted({said['told'] for said in bad})[:4]:
            print('     %d times: %s' % (sum(said['told'] == told for said in bad), told), flush=True)
        if bad:
            print('     the way of one: ' + ' | '.join(bad[0].get('went', [])), flush=True)
            red.append(name)
    for name in unbroken:
        print('FAIL nothing broke in: ' + name, flush=True)
    first = 'before the first byte'
    good = not unbroken and ((first in red or first not in names) and bool(red) and 'nothing breaks' not in red if asked.seen_red else not red)
    print('VERDICT: %s' % ('PASS' if good else 'FAIL'), ('the fault is seen in: ' if asked.seen_red else '') + '; '.join(red), flush=True)
    return 0 if good else 1


if __name__ == '__main__':
    sys.exit(main())
