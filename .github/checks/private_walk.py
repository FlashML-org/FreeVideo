"""The private folder on a real FreeVideo service, as its page asks it: python .github/checks/private_walk.py

A password, a wrong one, a film and a picture moved in, watched from any place, moved out byte for byte, and the service ended by force
in between. After each step every file of the installation is searched for words, names and pieces of both. Only the standard library:
it runs as it is on Windows, on a Mac and on Linux. Exit code 0: all as it should be."""
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zlib

HERE = Path(__file__).resolve().parents[2]
WORD, WRONG = 'made up for the walk', 'made up for the wall'
PRIVATE = '/freevideo/private'
bad = []


def say(what, right, told=''):
    print('%-5s %s%s' % ('ok' if right else 'BAD', what, ' (%s)' % (told,) if told != '' else ''), flush=True)
    if not right:
        bad.append(what)


def png(seed, width=640, height=400):
    rows = b''.join(b'\0' + seed * (width * 3 // len(seed)) + seed[:width * 3 % len(seed)] for _ in range(height))
    chunk = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(rows, 0)) + chunk(b'IEND', b'')


class Service:
    def __init__(self, top):
        self.top, self.jar = top, http.cookiejar.CookieJar()
        with socket.socket() as free:
            free.bind(('127.0.0.1', 0))
            self.port = free.getsockname()[1]
        self.own, self.value = 'http://127.0.0.1:%d' % self.port, None
        self.ask_by = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(self.jar))

    def start(self):
        begun = time.monotonic()
        env = dict(os.environ, FREEVIDEO_HOME=str(self.top / 'home'), FREEVIDEO_DATA_ROOT=str(self.top / 'home'), CUDA_VISIBLE_DEVICES='', PYTHONUTF8='1',
                   PYTHONPATH=str(HERE), FREEVIDEO_PAGE_ENVIRONMENT='off', FREEVIDEO_BACKGROUND_COMPILE='0', TMP=str(self.top / 'tmp'), TEMP=str(self.top / 'tmp'), TMPDIR=str(self.top / 'tmp'))
        with open(self.top / 'service.log', 'ab') as log:
            self.process = subprocess.Popen([sys.executable, '-B', '-m', 'freevideo_engine.page_service', '--base', str(self.top / 'files'), '--port', str(self.port)],
                                            cwd=self.top, env=env, stdout=log, stderr=log)
        while time.monotonic() - begun < 120 and self.process.poll() is None:
            try:
                if self.ask('GET', '/status')[0] == 200:
                    return
            except OSError:
                time.sleep(.3)
        raise SystemExit('the service did not start:\n' + (self.top / 'service.log').read_text(errors='replace')[-3000:])

    def ended(self):
        self.process.kill()
        self.process.wait(30)

    def ask(self, method, path, body=None, headers=(), whole=False):
        """(status, what it said)."""
        given = {'Origin': self.own, 'Content-Type': 'application/json', **({'X-FreeVideo-Private': self.value} if self.value else {}), **dict(headers)}
        request = urllib.request.Request(self.own + (path if whole else PRIVATE + path), method=method, headers=given,
                                         data=json.dumps(body or {}).encode() if method == 'POST' else None)
        try:
            with self.ask_by.open(request, timeout=120) as answer:
                self.clears = answer.headers.get('Clear-Site-Data')
                status, kind, data = answer.status, answer.headers.get_content_type(), answer.read()
        except urllib.error.HTTPError as error:
            status, kind, data = error.code, error.headers.get_content_type(), error.read()
        return status, json.loads(data) if kind == 'application/json' else data

    def opened(self, path, password=WORD):
        status, said = self.ask('POST', path, dict(password=password))
        self.value = said.get('pass')
        return status, said


def walk(top):
    top = top / 'Free Video 隐私'        # as people have it: a space and other letters in the way
    for name in ('home', 'tmp', 'files/output', 'files/input/freevideo-image', 'files/user', 'files/models'):
        (top / name).mkdir(parents=True)
    words, seeds = 'a harbour nobody saw ' + secrets.token_hex(12), [secrets.token_bytes(48), secrets.token_bytes(48)]
    film, picture = b'\0\0\0\x18ftypisom' + seeds[0] * 120_000, png(seeds[1])
    run, name = secrets.token_hex(16), 'image-20270102-030405-01.png'
    identity, drawn = '2026-12-01/' + run, 'freevideo-image/' + name
    folder, images = top / 'files/output/FreeVideo' / identity, top / 'files/input/freevideo-image'
    folder.mkdir(parents=True)
    (folder / 'video.mp4').write_bytes(film)
    (folder / 'prompt.txt').write_text(words, encoding='utf-8')
    (folder / 'comfy-request.json').write_text(json.dumps(dict(status='finished', prompt=words)))
    (folder / 'video.request.json').write_text(json.dumps(dict(success=True, geometry=dict(width=832, height=480, seconds=5, fps=24, frames=121))))
    (images / name).write_bytes(picture)
    (images / 'image-records.json').write_text(json.dumps({name: dict(origin='generate', prompt=words)}))
    marks = [words.encode(), *(seed * 2 for seed in seeds)]

    def found(but=()):
        """Files that hold words, pieces or names of the two."""
        out = []
        for path in top.rglob('*'):
            if path.is_file() and path not in but:
                try:
                    data = path.read_bytes()
                except OSError as error:
                    data = b''
                    say('every file can be read', False, type(error).__name__)
                if any(mark in data for mark in marks) or run in str(path) or name in str(path) or run.encode() in data or name.encode() in data:
                    out.append(path.relative_to(top).as_posix())
        return sorted(out)

    service = Service(top)
    service.start()
    try:
        status, said = service.ask('GET', '/status')
        say('it can be used here', said.get('available') is True and said.get('made') is False, '' if said.get('available') else said)
        if not said.get('available'):
            return
        say('a short password is refused', service.opened('/make', 'abc')[0] == 400)
        say('a password is set', service.opened('/make')[0] == 200)
        before = found()
        say('the search finds both while they are ordinary works', len(before) >= 5, len(before))
        status, said = service.ask('GET', '/freevideo/image-gen', whole=True)
        status, said = service.ask('POST', '/in', dict(works=[identity, drawn]))
        say('a film and a picture are moved in', status == 200 and [(row.get('ok'), row.get('code')) for row in said.get('works', ())] == [(True, None)] * 2, '' if status == 200 and all(r.get('ok') and not r.get('code') for r in said['works']) else said)
        left = found()
        say('nothing of either is left in any file', not left, left or '0 files of %d' % sum(path.is_file() for path in top.rglob('*')))
        told = []
        for _ in range(2):
            service.ask('GET', '/status')
            told.append(service.clears)
        say('the browser is told once to let go of what it kept of them', told == ['"cache"', None], told)
        works = {work['kind']: work for work in service.ask('GET', '/works')[1]['works']}
        say('both are in the folder with their words', set(works) == {'film', 'picture'} and all(work['prompt'] == words for work in works.values()))
        address, size, right = works['film']['video'], len(film), True
        for first, last in ((0, 99), (size // 2, size // 2 + 2_000_000), (size - 70_000, size - 1), (1_048_570, 1_048_590), (size // 3, size // 3)):
            status, data = service.ask('GET', address, headers={'Range': 'bytes=%d-%d' % (first, last)}, whole=True)
            right = right and status == 206 and data == film[first:last + 1]
        say('the film is read from any place', right)
        say('the picture is shown as it is', service.ask('GET', works['picture']['picture'], whole=True)[1] == picture)
        service.ask('POST', '/lock')
        say('locked, its addresses give nothing', [service.ask('GET', works['film']['video'], whole=True)[0], service.ask('GET', works['picture']['thumb' if 'thumb' in works['picture'] else 'picture'], whole=True)[0], service.ask('GET', '/works')[0]] == [404, 404, 423])
        say('a wrong password is told apart', service.opened('/unlock', WRONG)[0] == 422)
        say('the right one opens it', service.opened('/unlock')[0] == 200 and len(service.ask('GET', '/works')[1]['works']) == 2)
        service.ended()
        say('ended by force while it was open, no file says anything', not (left := found()), left)
        service.value = None
        service.start()
        status, said = service.ask('GET', '/status')
        say('started again it is locked', said.get('locked') is True and 'count' not in said and service.ask('GET', '/works')[0] == 423)
        say('the password still opens it', service.opened('/unlock')[0] == 200)
        works = {work['kind']: work for work in service.ask('GET', '/works')[1]['works']}
        out = {kind: service.ask('POST', '/works/%s/out' % work['id'])[1].get('work') for kind, work in works.items()}
        same = lambda path, data: path.is_file() and hashlib.sha256(path.read_bytes()).digest() == hashlib.sha256(data).digest()
        say('both are moved out to where they were', out == dict(film=identity, picture=drawn), '' if out == dict(film=identity, picture=drawn) else out)
        say('byte for byte', same(folder / 'video.mp4', film) and same(images / name, picture))
        say('with their words', (folder / 'prompt.txt').read_text(encoding='utf-8') == words and json.loads((images / 'image-records.json').read_text(encoding='utf-8'))[name]['prompt'] == words)
        # Another program shows them while they are moved in: in whole, or left whole; never half of each.
        with open(folder / 'video.mp4', 'rb') as one, open(images / name, 'rb') as two:
            one.read(1000), two.read(1000)
            said = service.ask('POST', '/in', dict(works=[identity, drawn]))[1].get('works', [])
            inside = {work['kind'] for work in service.ask('GET', '/works')[1]['works']}
            for row, kind, path, data in zip(said, ('film', 'picture'), (folder / 'video.mp4', images / name), (film, picture)):
                whole = row.get('ok') is True and not row.get('code') and kind in inside and not path.exists()
                left = row.get('ok') is False and kind not in inside and same(path, data)
                say('a %s open elsewhere is moved whole or left whole' % kind, len(said) == 2 and (whole or left), 'moved' if whole else 'left: %s' % row.get('code') if left else row)
        again = [each for each, row in zip((identity, drawn), said) if not row.get('ok')]
        if again:
            said = service.ask('POST', '/in', dict(works=again))[1]['works']
            say('closed there, they are moved', all(row.get('ok') and not row.get('code') for row in said), said)
        say('nothing of either is left in any file then', not (left := found()), left)
        out = {work['kind']: service.ask('POST', '/works/%s/out' % work['id'])[1].get('work') for work in service.ask('GET', '/works')[1]['works']}
        say('and they come out again byte for byte', same(folder / 'video.mp4', film) and same(images / name, picture), '' if len(out) == 2 else out)
        say('the folder is given up', service.ask('POST', '/remove')[0] == 200 and service.ask('GET', '/status')[1].get('made') is False)
    finally:
        service.ended()


if __name__ == '__main__':
    place = Path(tempfile.mkdtemp(prefix='freevideo-walk-'))
    started = time.monotonic()
    print(sys.platform, sys.version.split()[0])
    try:
        walk(place)
    finally:
        shutil.rmtree(place, ignore_errors=True)
    print('%d wrong, %.1f s' % (len(bad), time.monotonic() - started))
    sys.exit(1 if bad else 0)
