"""A person's own address for model files: what is taken as one, that it is asked first and trusted with nothing."""
import contextlib
import hashlib
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import unittest
from unittest.mock import patch

from freevideo_engine import device_rights, download_mirror, download_settings, model_transfer, network
from freevideo_engine.monitoring import save
from tests.test_network import bare_env

COMMIT = 'a' * 40
MINE = 'https://models.example.org/hub'
SIGNED = 'https://me:word' + '@example.org'          # with a name and a password
SHARED = 'http://100.' + '100.1.2'          # of the addresses a private network may use (RFC 6598)
PLAIN = {'sources': {'models': [{'id': 'official'}, {'id': 'hf-mirror'}]}}


@contextlib.contextmanager
def site(data):
    """Gives `data` at every address, in parts too, and keeps what it was asked with."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.server.asked.append((self.path, {name.lower(): value for name, value in self.headers.items()}))
            found = re.fullmatch(r'bytes=(\d+)-(\d*)', self.headers.get('Range', ''))
            first, last = (int(found[1]), int(found[2] or len(data) - 1)) if found else (0, len(data) - 1)
            self.send_response(206 if found else 200)
            if found:
                self.send_header('Content-Range', 'bytes %d-%d/%d' % (first, last, len(data)))
            self.send_header('Content-Length', str(last + 1 - first))
            self.end_headers()
            with contextlib.suppress(OSError):
                self.wfile.write(data[first:last + 1])
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.asked = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server, 'http://127.0.0.1:%d' % server.server_port
    finally:
        server.shutdown()
        server.server_close()


class AddressTests(unittest.TestCase):
    def test_what_is_an_address(self):
        for given, kept in {
                '': '', None: '', '  ': '', MINE: MINE, ' ' + MINE + '// ': MINE, 'https://10.0.0.5:8443': 'https://10.0.0.5:8443',
                'http://localhost:9000/': 'http://localhost:9000', 'http://192.168.1.4/hf': 'http://192.168.1.4/hf',
                'http://[::1]:80': 'http://[::1]:80', 'http://nas.local': 'http://nas.local', 'http://nas:8080': 'http://nas:8080', SHARED: SHARED}.items():
            with self.subTest(given):
                self.assertEqual(download_mirror.checked(given), kept)
        for given, reason in {
                'models.example.org': 'not_an_address', 'ftp://models.example.org': 'not_an_address', 'file:///models': 'not_an_address',
                'https://': 'not_an_address', 'https://a b.org': 'not_an_address', 'https://a.org\nheader = "X: y"': 'not_an_address',
                'https://a.org"': 'not_an_address', 'https://a.org\\b': 'not_an_address', 'https://a.org:port': 'not_an_address',
                'https://[::1': 'not_an_address', 'https://a.org/' + 'x' * 2000: 'not_an_address',
                'http://models.example.org': 'needs_https', 'http://8.8.8.8': 'needs_https', 'http://134744072': 'needs_https', 'http://0x8080808': 'needs_https', 'http://0.0.0.0': 'needs_https',
                'http://localhost.example.org': 'needs_https',
                SIGNED: 'more_than_an_address', 'https://me' + '@example.org': 'more_than_an_address',
                'https://a.org/?key=1': 'more_than_an_address', 'https://a.org/#x': 'more_than_an_address'}.items():
            with self.subTest(given), self.assertRaises(download_mirror.Refused) as caught:
                download_mirror.checked(given)
            self.assertEqual(caught.exception.reason, reason, given)
            self.assertNotIn('word', str(caught.exception).replace('password', ''))

    def test_it_is_kept_beside_the_source_and_taken_away_again(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'download-settings.json'
            first = download_settings.preference(root, 'hf-mirror')
            second = download_settings.preference(root, mirror=MINE + '/')
            self.assertEqual((second['mirror'], second['source']), (MINE, 'hf-mirror'))
            self.assertNotEqual(first['switch_id'], second['switch_id'], 'a download under way takes it up')
            with self.assertRaises(ValueError):
                download_settings.preference(root, mirror='http://models.example.org')
            self.assertEqual(download_settings.read(path)['mirror'], MINE)
            self.assertEqual(download_settings.preference(root, 'auto')['mirror'], MINE, 'another choice leaves it')
            self.assertNotIn('mirror', download_settings.preference(root, mirror=''))
            save(path, dict(mirror=SIGNED))        # not from here
            self.assertEqual(download_mirror.address(download_settings.read(path)), '')

    def test_another_device_does_not_see_it(self):
        value = dict(discovery=dict(downloads=dict(preferences=dict(source='auto', mirror=MINE), proxy_address='', mirror_said='away')), task={})
        seen = device_rights.setup_view(value)
        self.assertNotIn('example.org', json.dumps(seen))
        self.assertEqual(seen['discovery']['downloads'], dict(preferences=dict(source='auto')))
        self.assertEqual(value['discovery']['downloads']['preferences']['mirror'], MINE)


class ReportTests(unittest.TestCase):
    def said(self, address):
        host = address.partition('//')[2].partition('/')[0].partition(':')[0]
        return ('curl: (6) Could not resolve host: ' + host, 'curl: (7) Failed to connect to %s port 443 after 3 ms: refused' % host,
                'curl: (28) Connection to %s timed out' % host, 'curl: (60) SSL: no alternative certificate subject name matches target host name \'%s\'' % host,
                "HTTPSConnectionPool(host='%s', port=443): Max retries exceeded with url: /hub/owner/x" % host,
                "hostname '%s' doesn't match 'other'" % host, "certificate is not valid for '%s'." % host.upper(),
                'GET ' + address + '/owner/model/resolve/a/w failed', 'https://' + host + '/owner/model/resolve/main/w', 'asked ' + host + ':8443.')

    def test_a_report_names_none_that_is_or_was_here(self):
        from freevideo_engine.diagnostics import Redactor
        with tempfile.TemporaryDirectory() as root:
            addresses = ('https://models.example.org/hub', 'http://nas:8080', 'http://10.1.2.3/hub', 'https://m\u00fcller.example.net')
            for address in addresses:
                download_settings.preference(root, mirror=address)
            download_settings.preference(root, mirror='')
            self.assertNotIn('mirror', download_settings.read(Path(root) / 'download-settings.json'))
            redactor = Redactor()
            for address in addresses:
                for said in self.said(address):
                    with self.subTest(said):
                        self.assertNotRegex(redactor.text(said).lower(), r'example|\bnas\b|10\.1\.2|/hub')
            self.assertNotIn('xn--', redactor.text('Could not resolve host: xn--mller-kva.example.net'))
            self.assertNotIn('example', model_transfer.safe_log('Could not resolve host: models.example.org'))
            for kept in ('curl: (6) Could not resolve host: huggingface.co', 'nasty models-nas.txt', 'https://huggingface.co/x'):
                self.assertEqual(redactor.text(kept).split('/')[0], kept.split('/')[0])


class DownloadTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='FreeVideo 镜像 ')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.data = bytes(range(256)) * 5000
        self.row = dict(repo='owner/model', revision=COMMIT, file='part/weights.safetensors', bytes=len(self.data),
                        sha256=hashlib.sha256(self.data).hexdigest())
        self.events = []
        self.plan = dict(PLAIN, download_settings_path=str(self.root / 'download-settings.json'), event_callback=self.events.append)
        self.path = self.root / 'models' / 'weights.safetensors'
        self.path.parent.mkdir()

    def rows(self, row=None, plan=None, **more):
        return network.model_urls(dict(plan or self.plan, **more), row or self.row, {})

    def test_it_comes_first_in_the_layout_of_hugging_face(self):
        usual = self.rows()
        download_settings.preference(self.root, 'hf-mirror')
        picked = self.rows()
        download_settings.preference(self.root, mirror=MINE)
        found = self.rows()
        self.assertEqual(found[0], ('mirror', MINE + '/owner/model/resolve/' + COMMIT + '/part/weights.safetensors'))
        self.assertEqual(found[1:], picked)
        image = dict(self.row, family='image', sources=[
            dict(id='modelscope', url='https://www.modelscope.cn/models/a/b/resolve/master/w'),
            dict(id='official', url='https://huggingface.co/c/d/resolve/%s/w' % COMMIT)])
        self.assertEqual(self.rows(image)[0], ('mirror', MINE + '/c/d/resolve/' + COMMIT + '/w'))
        # Asked only where the person's choices count, and never for a file that needs a sign-in.
        self.assertEqual([name for name, _ in self.rows(mode='official')], ['official'])
        self.assertEqual([name for name, _ in self.rows(dict(self.row, official_only=True))], ['official'])
        self.assertEqual(self.rows(plan=PLAIN), usual)
        # A file that only ModelScope or GitHub has keeps its sources.
        alone = dict(image, sources=image['sources'][:1])
        self.assertEqual([name for name, _ in self.rows(alone)], ['modelscope'])

    def environment(self):
        """No inherited settings, and the launcher's folder a new one: with nothing set Windows names no home folder, and elsewhere it would be the one of this computer."""
        return dict(bare_env(), FREEVIDEO_LAUNCHER_HOME=str(self.root / 'launcher'))

    def fetch(self, *others):
        """Downloads the file with curl from the person's address and then `others`. -> the source it came from."""
        first = self.rows()[0]
        self.assertEqual(first[0], 'mirror')
        network.download([first, *others], self.path, self.row['sha256'], lambda *a, **k: None, network=self.plan, size=self.row['bytes'],
                         category='models', headers_for=lambda name: ['Authorization: Bearer made-up'] if name in ('official', 'user') else [])
        self.assertEqual(self.path.read_bytes(), self.data)
        return next(row['source'] for row in reversed(self.events) if row['action'] == 'verified')

    def test_its_file_is_checked_and_no_sign_in_is_sent(self):
        with patch.dict(os.environ, self.environment(), clear=True), patch.object(network, 'RETRY_DELAYS', (0, 0)), \
                site(self.data) as (mine, here), site(self.data) as (other, there):
            download_settings.preference(self.root, mirror=here)
            self.assertEqual(self.fetch(('official', there + '/w')), 'mirror')
            self.assertTrue(mine.asked)
            self.assertEqual({path for path, _ in mine.asked}, {'/owner/model/resolve/' + COMMIT + '/part/weights.safetensors'})
            self.assertFalse([headers for _, headers in mine.asked if 'authorization' in headers or 'cookie' in headers])
            self.assertFalse(other.asked)

    def test_another_file_or_no_answer_goes_on_with_the_usual_sources(self):
        with patch.dict(os.environ, self.environment(), clear=True), patch.object(network, 'RETRY_DELAYS', (0, 0)), site(self.data) as (_, there):
            with site(bytes(len(self.data))) as (mine, here):
                download_settings.preference(self.root, mirror=here)
                self.assertEqual(self.fetch(('official', there + '/w')), 'official')
                self.assertTrue(mine.asked)
            self.assertEqual(download_mirror.last(self.root), 'other_file')
            self.path.unlink()
            self.events.clear()
            self.assertEqual(self.fetch(('official', there + '/w')), 'official')        # its server is gone now
            self.assertEqual(download_mirror.last(self.root), 'away')
            download_settings.preference(self.root, mirror=there)
            self.assertEqual(download_mirror.last(self.root), '', 'that was said of the one before')
            download_mirror.keep(self.root, 'away')
            self.path.unlink()
            self.events.clear()
            self.assertEqual(self.fetch(), 'mirror')
            self.assertEqual(download_mirror.last(self.root), '')

    def test_the_process_for_one_file_gets_the_address_and_no_sign_in(self):
        policy = model_transfer.policy(16 * model_transfer.GiB)
        environ = dict(HF_TOKEN='made-up', FREEVIDEO_MODEL_MIRROR='https://old.example.org')
        env = model_transfer.worker_environment('mirror', self.root, policy, environ, MINE)
        self.assertEqual(env[download_mirror.VARIABLE], MINE)
        self.assertNotIn('made-up', env.values())
        self.assertEqual(network.model_url(self.row, 'mirror', env), MINE + '/owner/model/resolve/' + COMMIT + '/part/weights.safetensors')
        self.assertNotIn(download_mirror.VARIABLE, model_transfer.worker_environment('official', self.root, policy, environ, MINE))

    @unittest.skipUnless(importlib.util.find_spec('modelscope_hub'), 'needs the engine environment')
    def test_a_large_file_comes_from_it_in_parts(self):
        row = dict(self.row, file='weights.safetensors')
        (self.root / 'reports').mkdir()
        plan = dict(root=str(self.root), installation_resources=dict(ram_budget_bytes=16 * model_transfer.GiB),
                    network=dict(self.plan, events_path=str(self.root / 'reports' / 'events.jsonl')))
        with patch.dict(os.environ, dict(self.environment(), HF_TOKEN='made-up'), clear=True), patch.object(model_transfer, 'MIN_SDK_BYTES', 1), \
                site(self.data) as (mine, here):
            download_settings.preference(self.root, 'hf-mirror', mirror=here)
            with contextlib.redirect_stdout(io.StringIO()):
                model_transfer.download(row, self.path, plan, lambda *a, **k: None, lambda name: [])
        self.assertEqual(self.path.read_bytes(), self.data)
        self.assertTrue(mine.asked)
        self.assertFalse([headers for _, headers in mine.asked if 'authorization' in headers])
        kept = '\n'.join(file.read_text(encoding='utf-8', errors='replace') for file in (self.root / 'reports').rglob('*') if file.is_file())
        self.assertNotIn(here, kept, 'the address is not written beside the log')
        self.assertIn('"mirror"', kept)


if __name__ == '__main__':
    unittest.main()
