"""A model folder deeper than curl can name on Windows, with the computer's own curl and a real junction. It needs no internet and
no graphics card: the server is in here. The two cases of tests/test_deep_download_windows.py, plus one that nothing is left behind.

    python unit_check.py <source> test_deep_download"""
import contextlib
import hashlib
import http.server
import io
import os
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch

from freevideo_engine import network, runtime_alias
from freevideo_engine.long_paths import extended, path_chars

PAYLOAD = b'PK\x03\x04' + bytes(range(256)) * 2048


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.requests.append((self.path, dict(self.headers)))
        start = int(self.headers.get('Range', 'bytes=0-').split('=')[1].split('-')[0])
        self.send_response(206 if start else 200)
        if start:
            self.send_header('Content-Range', 'bytes %d-%d/%d' % (start, len(PAYLOAD) - 1, len(PAYLOAD)))
        self.send_header('Content-Length', str(len(PAYLOAD) - start))
        self.end_headers()
        with contextlib.suppress(OSError):
            self.wfile.write(PAYLOAD[start:start + 4096] if self.path.startswith('/drop') else PAYLOAD[start:])


@contextlib.contextmanager
def server():
    httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    httpd.requests = []
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd, 'http://127.0.0.1:%d' % httpd.server_port
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


class Elsewhere:
    """`os`, but every folder outside the test's own is said to be on another disk; whatever else a stat has stays as Windows gave it."""
    def __getattr__(self, name):
        return getattr(os, name)

    def stat(self, path, *args, **options):
        found = os.stat(path, *args, **options)
        return found if 'fv-dl-' in str(path) else Moved(found)


class Moved:
    def __init__(self, found):
        self.found, self.st_dev = found, found.st_dev + 1

    def __getattr__(self, name):
        return getattr(self.found, name)


@unittest.skipUnless(os.name == 'nt' or os.environ.get('FV_DEEP_ANYWHERE'), 'Native Windows path limits')
class DeepDownload(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix='fv-dl-'))
        self.addCleanup(shutil.rmtree, extended(self.base), True)
        self.folder = self.base / '模型 models'
        while path_chars(self.folder) < 270:
            self.folder /= '很深的 文件夹'
        self.addCleanup(runtime_alias.drop_view, self.folder)
        self.env = {k: v for k, v in os.environ.items() if k.lower() not in ('http_proxy', 'https_proxy', 'all_proxy', 'no_proxy')}
        self.env['NO_PROXY'] = '*'
        self.enterContext(patch.object(network, 'RETRY_DELAYS', (0, 0)))

    def names(self):
        return sorted(os.listdir(extended(self.folder)))

    def fetch(self, url):
        with contextlib.redirect_stdout(io.StringIO()):
            network.download([('only', url)], self.folder / 'model.safetensors', hashlib.sha256(PAYLOAD).hexdigest(),
                             size=len(PAYLOAD), env=self.env, category='models', network=dict(quiet=True))

    def whole(self):
        with open(extended(self.folder / 'model.safetensors'), 'rb') as stream:
            self.assertEqual(stream.read(), PAYLOAD)
        self.assertNotIn('model.safetensors.partial', self.names())

    def test_a_download_cut_short_stays_in_its_folder_and_goes_on_there(self):
        with patch.object(network, 'git_scratch_folder', side_effect=AssertionError('The file left its folder')), server() as (httpd, url):
            with self.assertRaises(RuntimeError):
                self.fetch(url + '/drop')
            self.assertIn('model.safetensors.partial', self.names())
            kept, before = os.stat(extended(self.folder / 'model.safetensors.partial')).st_size, len(httpd.requests)
            self.assertGreater(kept, 0)
            self.fetch(url + '/good')
            self.assertEqual(httpd.requests[before][1]['Range'], 'bytes=%d-' % kept)
        self.whole()

    def test_without_a_short_name_the_file_comes_back_from_the_short_folder(self):
        made, real = [], network.git_scratch_folder

        def scratch(*args, **options):
            made.append(real(*args, **options))
            return made[-1]
        with patch.object(runtime_alias, 'folder_view', return_value=None), patch.object(network, 'git_scratch_folder', scratch), server() as (httpd, url):
            self.fetch(url + '/good')
        self.whole()
        self.assertTrue(made and made[0], 'the short folder was not used')
        self.assertFalse(Path(made[0]).exists(), 'the short folder was left behind')

    def test_a_disk_without_room_for_it_is_said_before_anything_is_fetched(self):
        # The same disk is not measured twice, so another one is made believe.
        with patch.object(runtime_alias, 'folder_view', return_value=None), server() as (httpd, url):
            with patch.object(network, 'os', Elsewhere()), patch.object(network.shutil, 'disk_usage', return_value=shutil._ntuple_diskusage(1, 1, 0)):
                with self.assertRaises(OSError) as error:
                    self.fetch(url + '/good')
            self.assertEqual(error.exception.errno, 28)
            self.assertEqual(httpd.requests, [])


if __name__ == '__main__':
    unittest.main()
