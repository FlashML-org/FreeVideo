"""A model that is fetched beside the installation's own, cut off for real: the process is ended from outside, the connection goes away and
comes back, and what a power cut leaves of a file. Real processes, the real downloader and a server on this computer."""
import contextlib
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

SOURCE = Path(__file__).resolve().parents[1]
BIG = 'base/cache/blocks/00.safetensors'
FILES = {'base/LICENSE': b'terms', 'base/cache/manifest.json': b'{}', BIG: random.Random(1).randbytes(24 * 2**20),
         'eight/change.safetensors': random.Random(2).randbytes(2**20)}
SPEC = dict(repo='owner/name', revision='a' * 40, modelscope=None, models=dict(second=dict(cache='cache', packages={
    name: dict(about, folder=name, files=[dict(file=file.partition('/')[2], bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
                                          for file, data in FILES.items() if file.startswith(name + '/')])
    for name, about in (('base', {}), ('eight', dict(lora=dict(change='change.safetensors', shifts=[6, 3]))))})))
# What the acceleration page's download does, in a process of its own: only the address and the catalogue are ours.
FETCH = '''
import json, sys
from freevideo_engine import beside_install, download_parts, network
root, address, spec, several = sys.argv[1:]
if several:
    download_parts.FROM_BYTES, download_parts.PART_BYTES = 8 * 2**20, 2**20
network.SOURCES['models']['official'] = address
network.told[0] = lambda away: print('WAITS', away, flush=True)
said = [0]
def progress(done, total):
    if done > said[0]:
        said[0] = done
        print(done, flush=True)
try:
    beside_install.install(root, 'second', ['eight'], spec=json.load(open(spec, encoding='utf-8')), progress=progress)
except beside_install.Stopped as error:
    print('STOPPED', error.reason, flush=True)
    sys.exit(3)
print('DONE', flush=True)
'''


class Host:
    """The place the files are fetched from: slow when it is told to be, and away while it is `gone`. While it is slow it gives
    the large file only up to `hold`, so an end from outside, however late it comes, is in the middle of that file."""
    def __init__(self):
        self.asked, self.slow, self.port, self.http, self.sockets, self.hold = [], True, 0, None, set(), 10 * 2**20

    def start(self):
        host = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                data = FILES[self.path.split('/resolve/' + SPEC['revision'] + '/')[1]]
                span = self.headers.get('Range')
                first, _, last = span.removeprefix('bytes=').partition('-') if span else ('0', '', '')
                begin, end = int(first), min(int(last or len(data)) + 1, len(data)) if span else len(data)
                host.asked.append((self.path.partition(SPEC['revision'] + '/')[2], begin))
                self.send_response(206 if span else 200)
                if span:
                    self.send_header('Content-Range', 'bytes %d-%d/%d' % (begin, end - 1, len(data)))
                self.send_header('Content-Length', str(end - begin))
                self.end_headers()
                host.sockets.add(self.connection)
                try:
                    for at in range(begin, end, 2**18):
                        while host.slow and len(data) > 2**21 and at >= host.hold:
                            time.sleep(.02)
                        self.wfile.write(data[at:min(end, at + 2**18)])
                        if host.slow and len(data) > 2**21:
                            time.sleep(.1)          # about 2.5 MB a second
                except OSError:
                    pass
                finally:
                    host.sockets.discard(self.connection)

            def log_message(self, *_):
                pass

        self.http = ThreadingHTTPServer(('127.0.0.1', self.port), Handler)
        self.http.daemon_threads, self.port = True, self.http.server_port
        threading.Thread(target=self.http.serve_forever, kwargs=dict(poll_interval=.05), daemon=True).start()

    def stop(self):
        if self.http:
            self.http.shutdown()
            self.http.server_close()
            for connection in list(self.sockets):
                try:
                    connection.shutdown(2)
                except OSError:
                    pass
            self.http = None


class Cut(unittest.TestCase):
    several = ''        # over one connection

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='fv cut 模型 ', ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / '安装 one'
        self.root.mkdir()
        (self.root / 'machine.json').write_text(json.dumps(dict(root=str(self.root), cache=str(self.root / 'own'))), encoding='utf-8')
        self.spec, self.script = Path(folder.name) / 'catalogue.json', Path(folder.name) / 'fetch.py'
        self.spec.write_text(json.dumps(SPEC), encoding='utf-8')
        self.script.write_text(FETCH, encoding='utf-8')
        self.host = Host()
        self.host.start()
        self.addCleanup(self.host.stop)
        self.env = {name: value for name, value in os.environ.items()
                    if name.lower() not in ('http_proxy', 'https_proxy', 'all_proxy', 'no_proxy', 'freevideo_network_plan')}
        self.env.update(NO_PROXY='*', PYTHONPATH=str(SOURCE), PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')

    @contextmanager
    def fetching(self):
        process = subprocess.Popen([sys.executable, str(self.script), str(self.root), 'http://127.0.0.1:%d' % self.host.port, str(self.spec), self.several],
                                   cwd=self.root, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding='utf-8',
                                   start_new_session=True)
        try:
            yield process
        finally:
            self.end(process)
            process.stdout.close()

    @staticmethod
    def end(process):
        """It and all that it started, at once and without a word, as when the power goes."""
        if os.name == 'nt':
            subprocess.run(['taskkill', '/pid', str(process.pid), '/t', '/f'], capture_output=True)
        else:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
        process.wait(30)

    def partial(self):
        return next(iter(self.root.rglob('00.safetensors.partial')), None)

    def until_half(self, process, count=6 * 2**20):
        """Until several megabytes of the large file are on the disk, and the small ones before it are whole."""
        self.host.hold, end = count + 4 * 2**20, time.monotonic() + 60
        while not ((found := self.partial()) and found.stat().st_size > count):
            self.assertIsNone(process.poll(), 'it ended by itself: ' + (process.stdout.read() if process.poll() is not None else ''))
            self.assertLess(time.monotonic(), end, 'the download did not get going')
            time.sleep(.05)

    def named(self):
        return (json.loads((self.root / 'machine.json').read_text(encoding='utf-8')).get('models') or {}).get('second')

    def finishes(self):
        self.host.hold = len(FILES[BIG])
        with self.fetching() as process:
            said, _ = process.communicate(timeout=120)
        self.assertTrue(said.rstrip().endswith('DONE'), said[-1500:])

    def whole(self):
        entry = self.named()
        cache = Path(entry['cache'])
        self.assertEqual((cache / 'blocks/00.safetensors').read_bytes(), FILES[BIG])
        self.assertEqual(Path(entry['loras']['eight']['change']).read_bytes(), FILES['eight/change.safetensors'])
        self.assertEqual([path.name for path in self.root.rglob('*.partial*')], [])

    def cut(self, alone=False):
        """Ended in the middle of the large file: with all that it started, or `alone`, as one row of the task manager. How many
        requests there were until then."""
        with self.fetching() as process:
            self.until_half(process)
            if alone:
                process.kill()
                process.wait(30)
            else:
                self.end(process)
            self.assertIsNone(self.named(), 'half a model is named')
            self.assertIsNotNone(self.partial(), 'the large file was whole already')
            before = len(self.host.asked)
            if alone:
                self.finishes()
        self.host.slow = False
        return before

    def test_ended_from_outside_it_goes_on_from_the_same_byte(self):
        before = self.cut()
        self.finishes()
        asked = self.host.asked[before:]
        self.assertEqual(sorted({file for file, _ in asked}), [BIG, 'eight/change.safetensors'], 'a file that was whole was fetched again')
        self.assertTrue(all(begin > 6 * 2**20 - 1 for file, begin in asked if file == BIG), asked)
        self.whole()

    def test_started_again_while_what_the_ended_one_started_still_writes(self):
        self.cut(alone=True)
        self.whole()
        self.assertEqual(self.host.asked.count((BIG, 0)), 1, 'it began again')

    def test_ended_alone_twice_and_started_again_each_time(self):
        with self.fetching() as first:
            self.until_half(first)
            first.kill()
            first.wait(30)
            with self.fetching() as second:
                have = self.partial().stat().st_size
                self.until_half(second, have + 3 * 2**20)
                second.kill()
                second.wait(30)
                self.finishes()
        self.whole()
        self.assertEqual(self.host.asked.count((BIG, 0)), 1, 'it began again')

    def test_the_connection_goes_away_and_comes_back_and_the_same_process_ends_well(self):
        with self.fetching() as process:
            self.until_half(process)
            self.host.stop()
            time.sleep(4)
            self.assertIsNone(process.poll(), 'it gave up as the connection went')
            self.host.slow, before = False, len(self.host.asked)
            self.host.start()
            said, _ = process.communicate(timeout=120)
        self.assertTrue(said.rstrip().endswith('DONE'), said[-1500:])
        self.assertGreater(self.host.asked[before][1], 6 * 2**20 - 1, 'it began again')
        self.whole()

    def test_an_end_that_never_reached_the_disk_is_found_and_the_file_is_fetched_again(self):
        """After a power cut a file can have its length and nothing but zeros at its end."""
        self.cut()
        found = self.partial()
        with found.open('r+b') as file:
            file.seek(-2**20, 2)
            file.write(bytes(2**20))
        self.finishes()
        self.whole()

    def test_without_a_connection_it_waits_names_nothing_and_goes_on_by_itself(self):
        self.cut()
        self.host.stop()
        size = self.partial().stat().st_size
        with self.fetching() as process:
            for line in process.stdout:
                if line.startswith('WAITS'):
                    break
            self.assertIsNone(process.poll(), 'it gave up')
            self.assertIsNone(self.named())
            self.assertGreaterEqual(self.partial().stat().st_size, size)
            self.host.start()
            said, _ = process.communicate(timeout=120)
        self.assertTrue(said.rstrip().endswith('DONE'), said[-1500:])
        self.whole()


class CutInParts(Cut):
    """The same with the large file over several connections."""
    several = 'yes'

    def test_it_does_come_over_several_connections(self):
        self.cut()
        self.assertGreater(len([1 for file, _ in self.host.asked if file == BIG]), 5)


if __name__ == '__main__':
    unittest.main()
