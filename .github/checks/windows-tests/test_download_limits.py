"""The speed and the connections a person sets for downloads: followed by every download, also by one under way, which keeps its bytes."""
import contextlib
import hashlib
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from freevideo_engine import download_parts, download_settings, network
from freevideo_engine.monitoring import save
from tests.test_network import bare_env

ROOT = Path(__file__).resolve().parents[1]
MB = 10**6
NEAR = .15


class Source(http.server.BaseHTTPRequestHandler):
    """/good; /one-only answers 429 while another connection is open; /no-range gives the whole file whatever is asked; /slow gives
    200 KB a second; /release leads to an address of its own each time, which is good for a second."""
    protocol_version = 'HTTP/1.1'

    def log_message(self, *_):
        pass

    def do_GET(self):
        site, data = self.server, self.server.data
        away = '/signed/%f' % time.monotonic() if self.path == '/release' else None
        if away or self.path.startswith('/signed/') and time.monotonic() - float(self.path[8:]) > 1:
            site.led.append(302 if away else 403)
            self.send_response(site.led[-1])
            if away:
                self.send_header('Location', away)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        asked = re.fullmatch(r'bytes=(\d+)-(\d*)', self.headers.get('Range', ''))
        if self.path.startswith('/no-range'):
            asked = None
        first, last = (int(asked[1]), int(asked[2] or len(data) - 1)) if asked else (0, len(data) - 1)
        with site.mutex:
            site.now += 1
            alone = site.now == 1
            row = [self.path, first, last, 0]
            (site.looks if (first, last) == (0, 0) else site.asked).append(row)
            site.most = max(site.most, site.now)
        try:
            if self.path.startswith('/one-only') and not alone:
                self.send_response(429)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            self.send_response(206 if asked else 200)
            if asked:
                self.send_header('Content-Range', 'bytes %d-%d/%d' % (first, last, len(data)))
            self.send_header('Content-Length', str(last + 1 - first))
            self.end_headers()
            for at in range(first, last + 1, 2**14):
                self.wfile.write(data[at:min(at + 2**14, last + 1)])
                row[3] += min(2**14, last + 1 - at)
                site.last = time.monotonic()
                if at + 2**14 <= last and (site.pause or self.path.startswith('/slow')):      # none after the last: it is over for the other side
                    time.sleep(site.pause or 2**14 / 2e5)
        except OSError:
            self.close_connection = True
        finally:
            with site.mutex:
                site.now -= 1


@contextlib.contextmanager
def site(data, pause=0):
    class Server(http.server.ThreadingHTTPServer):
        request_queue_size = 64         # the usual five let some of many connections wait for a second

        def handle_error(self, *_):
            pass            # a connection that was left

        def server_bind(self):
            # Little waits on the way, so that what the other side has read is about what was sent.
            self.socket.setsockopt(__import__('socket').SOL_SOCKET, __import__('socket').SO_SNDBUF, 2**16)
            super().server_bind()
    server = Server(('127.0.0.1', 0), Source)
    server.data, server.pause, server.mutex, server.asked = data, pause, threading.Lock(), []
    server.now = server.most = 0
    server.looks = []        # whether it gives parts
    server.led = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server, 'http://127.0.0.1:%d' % server.server_port
    finally:
        server.shutdown()
        server.server_close()


class Case(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='FreeVideo limits 中文 ')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / 'models' / 'model.safetensors'
        self.path.parent.mkdir()
        self.partial = self.path.with_name(self.path.name + '.partial')
        self.events = []

    def set(self, **values):
        """Another window of FreeVideo changes the file."""
        value = dict(download_settings.read(self.root / 'download-settings.json'), **values)
        save(self.root / 'download-settings.json', {name: given for name, given in value.items() if given is not None})

    def network(self, **more):
        return dict(timeout_seconds=2, quiet=True, event_callback=self.events.append,
                    download_settings_path=str(self.root / 'download-settings.json'), **more)

    def fetch(self, *sources, data, path=None, progress=None, **more):
        options = dict(size=len(data), env=bare_env(), category='image-models', stall_seconds=5, keep_partial=True)
        options.update(more)
        started = time.monotonic()
        network.download(list(sources), path or self.path, hashlib.sha256(data).hexdigest(), progress, network=self.network(), **options)
        self.assertEqual((path or self.path).read_bytes(), data)
        return time.monotonic() - started

    def actions(self, name):
        return [row for row in self.events if row['action'] == name]

    def whole(self, size, seconds, wanted):
        """A whole file under a limit. curl may read what a second allows at once when it begins, and only then: a longer file has no more of it."""
        print('%s: %.2f MB in %.2f s at %.2f MB/s' % (self.id().rsplit('.', 1)[1], size / MB, seconds, wanted / MB), file=sys.stderr)
        self.assertLess(size, wanted * (seconds + 1) * 1.05)
        self.assertGreater(size, wanted * seconds * (1 - NEAR))

    def several(self, part=2**20):
        for name, value in (('FROM_BYTES', 2 * part), ('PART_BYTES', part)):
            patched = patch.object(download_parts, name, value)
            patched.start()
            self.addCleanup(patched.stop)

    def near(self, rate, wanted):
        print('%s: %.2f of %.2f MB/s' % (self.id().rsplit('.', 1)[1], rate / MB, wanted / MB), file=sys.stderr)
        self.assertLess(abs(rate / wanted - 1), NEAR, '%.2f MB/s instead of %.2f' % (rate / MB, wanted / MB))


class Numbers(Case):
    def test_only_what_cannot_be_is_refused_and_the_reason_is_given(self):
        from freevideo_engine import download_limits
        for field, value, reason in (('speed_limit', 0, 'not-above-zero'), ('speed_limit', -1, 'not-above-zero'), ('speed_limit', 'x', 'not-a-number'),
                                     ('speed_limit', float('nan'), 'not-a-number'), ('speed_limit', True, 'not-a-number'),
                                     ('connections', 0, 'not-above-zero'), ('connections', 2.5, 'not-whole'), ('connections', '4', 'not-a-number')):
            with self.subTest(field=field, value=value), self.assertRaises(download_settings.NotUsable) as refused:
                download_settings.set_numbers(self.root, **{field: value})
            self.assertEqual((refused.exception.field, refused.exception.reason), (field, reason))
        self.assertFalse((self.root / 'download-settings.json').exists())
        for field, value in (('speed_limit', .003), ('speed_limit', 10**9), ('speed_limit', 10**400), ('connections', 1), ('connections', 1000)):
            download_settings.set_numbers(self.root, **{field: value})
            self.assertEqual(download_settings.read(self.root / 'download-settings.json')[field], value)
            self.assertLessEqual(download_limits.asked(self.network()).rate, 2**62)

    def test_each_is_kept_by_itself_and_changes_nothing_else_in_the_file(self):
        before = download_settings.preference(self.root, 'modelscope')
        download_settings.set_numbers(self.root, speed_limit=2.5)
        download_settings.set_numbers(self.root, connections=8)
        kept = json.loads((self.root / 'download-settings.json').read_text(encoding='utf-8'))
        self.assertEqual(kept, dict(before, speed_limit=2.5, connections=8))         # switch_id too: no download takes it for another source
        download_settings.set_numbers(self.root, speed_limit=None)
        download_settings.set_numbers(self.root, connections=None)
        self.assertEqual(json.loads((self.root / 'download-settings.json').read_text(encoding='utf-8')), before)

    def test_the_time_a_download_will_take_is_told_by_the_limit(self):
        download_settings.record_speed(self.root, 400 * MB, 10)
        self.assertEqual(download_settings.observed_speed(self.root), 40 * MB)
        download_settings.set_numbers(self.root, speed_limit=2)
        self.assertEqual(download_settings.observed_speed(self.root), 2 * MB)
        download_settings.set_numbers(self.root, speed_limit=None)
        self.assertEqual(download_settings.observed_speed(self.root), 40 * MB)

    def test_the_setup_page_saves_a_number_without_choosing_a_source_and_is_told_what_is_wrong(self):
        from freevideo_engine.comfy_setup import Setup
        manager = SimpleNamespace(validate_root=lambda root: self.root, runner=SimpleNamespace(busy=False, token=''), selection=None,
                                  download_probe=download_settings.Probe(), source=None)
        manager.downloads = lambda root: Setup.downloads(manager, root)
        said = Setup.network_settings(manager, dict(root=str(self.root), speed_limit=3))
        self.assertEqual(said['preferences']['speed_limit'], 3)
        self.assertNotIn('number_wrong', said)
        self.assertNotIn('switch_id', said['preferences'])
        said = Setup.network_settings(manager, dict(root=str(self.root), connections=1.5))
        self.assertEqual(said['number_wrong'], dict(field='connections', reason='not-whole'))
        self.assertEqual(said['preferences']['speed_limit'], 3)
        self.assertIn('switch_id', Setup.network_settings(manager, dict(root=str(self.root), source='official'))['preferences'])


class NothingSet(Case):
    def test_curl_is_started_with_the_same_words_as_before_and_nothing_is_written(self):
        commands, given = [], []
        start, tell = network.curl_process, network.tell_curl
        self.several()
        small, large = os.urandom(300_000), os.urandom(3 * 2**20)
        usual = ['curl', '--config', '-', '--silent', '--show-error', '--no-location-trusted', '--location', '--max-redirs', '5', '--fail',
                 '--proto', '=https,http', '--proto-redir', '=https,http', '--connect-timeout', '2', '--user-agent', 'FreeVideo-Setup/1']
        with patch.object(network, 'curl_process', lambda command, **more: commands.append(list(command)) or start(command, **more)), \
                patch.object(network, 'tell_curl', lambda process, said: given.append(said.decode()) or tell(process, said)), \
                patch.object(network, 'curl_ca_arguments', lambda *_: []), patch.dict(os.environ, {}), \
                site(small) as (_, url), site(large) as (_, other):
            self.fetch(('official', url + '/good'), data=small, category='download', keep_partial=False)
            second = self.path.with_name('second.safetensors')
            self.fetch(('official', other + '/good'), data=large, path=second)
        direct = ['--proxy', '', '--noproxy', '*']
        plain = [[word for word in command if word not in direct or '--max-filesize' == word] for command in commands]
        self.assertEqual(plain[0][1:], usual[1:] + ['--output', str(self.partial), '--write-out', '%{http_code}', '--speed-limit', '1024',
                                                   '--speed-time', '5', '--max-filesize', str(2**20)])
        self.assertEqual(given[0], 'url = "%s/good"\n' % url)
        self.assertEqual(commands[1][1:], ['--silent', '--show-error', '--parallel', '--parallel-max', '4', '--fail-early', '--config', '-'])
        name = second.name + '.partial'
        block = re.sub(r'(?m)^(proxy|noproxy) = .*\n', '', given[1]).split('next\n')
        self.assertEqual(len(block), 3)
        self.assertEqual(block[1], 'url = "%s/good"\n' % other + 'no-location-trusted\nlocation\nmax-redirs = "5"\nfail\nproto = "=https,http"\n'
                         'proto-redir = "=https,http"\nconnect-timeout = "2"\nuser-agent = "FreeVideo-Setup/1"\nhttp1.1\nrange = "1048576-2097151"\n'
                         'output = "%s.at100000"\nmax-filesize = "1048576"\nwrite-out = "%%{http_code}\\n"\nspeed-limit = "1"\nspeed-time = "5"\n' % name)
        self.assertEqual([row['action'] for row in self.events], ['attempt', 'verifying', 'verified', 'attempt', 'verifying',
                                                                 *['verify-progress'] * len(self.actions('verify-progress')), 'verified'])
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), ['downloads.jsonl', 'models'])


class Speed(Case):
    maxDiff = None

    def test_one_connection_keeps_to_the_limit_and_is_not_remembered_as_slow(self):
        data = os.urandom(8 * MB)
        self.set(speed_limit=2)
        with site(data) as (_, url), patch.object(download_settings, 'SPEED_MIN_BYTES', 1):
            self.whole(len(data), self.fetch(('official', url + '/good'), data=data), 2 * MB)
        self.assertIsNone(download_settings._remembered(self.root))

    def test_all_connections_of_a_file_keep_to_it_together(self):
        self.several(4 * 2**20)
        data = os.urandom(32 * 2**20)
        self.set(speed_limit=8)
        with site(data) as (server, url):
            started = time.monotonic()
            self.fetch(('official', url + '/good'), data=data)
            self.whole(len(data), server.last - started, 8 * MB)        # without the time a busy disk takes to put the parts together and check them
            self.assertEqual(server.most, 4)

    def test_files_of_several_processes_keep_to_it_together(self):
        data = os.urandom(12 * MB)
        self.set(speed_limit=3)
        code = ('import sys, hashlib; from pathlib import Path; from freevideo_engine import network; from tests.test_network import bare_env\n'
                'network.download([("official", sys.argv[1])], Path(sys.argv[2]), sys.argv[3], network=dict(quiet=True, download_settings_path=sys.argv[4]),'
                ' size=int(sys.argv[5]), env=bare_env(), category="image-models")')
        with site(data) as (server, url):
            running = [subprocess.Popen([sys.executable, '-c', code, url + '/good', str(self.path.with_name(name)), hashlib.sha256(data).hexdigest(),
                                         str(self.root / 'download-settings.json'), str(len(data))], cwd=ROOT) for name in ('a', 'b')]
            files = [self.path.with_name(name + '.partial') for name in ('a', 'b')]
            while not all(path.exists() or path.with_suffix('').exists() for path in files):
                time.sleep(.02)
            time.sleep(1.5)         # until the first knows of the second
            size = lambda: sum(path.stat().st_size for each in files for path in (each, each.with_suffix('')) if path.exists())
            first, began = size(), time.monotonic()
            time.sleep(4)           # curl reads in steps of up to half a second
            self.near((size() - first) / (time.monotonic() - began), 3 * MB)
            self.assertEqual([process.wait(20) for process in running], [0, 0])

    def change(self, before, after, data, url, **more):
        """Sets `after` once two megabytes are there; (the bytes there, when) at each look."""
        self.set(**before)
        seen, changed = [], []
        def progress(done, total, rate):
            seen.append((done, time.monotonic()))
            if done >= 2 * MB and not changed:
                changed.append((done, time.monotonic()))
                self.set(**after)
        self.fetch(('official', url + '/good'), ('other', url + '/other'), data=data, progress=progress, **more)
        return seen, changed[0]

    def kept(self, server, done):
        """What was there when the numbers changed is asked of nobody again, and the source stays the same."""
        restarts = self.actions('limits-changed')
        self.assertTrue(restarts)
        self.assertEqual({row['source'] for row in self.events if 'source' in row} - {'local'}, {'official'})
        self.assertEqual([row['action'] for row in self.events if row['action'] in ('retry', 'fallback', 'route-retry', 'parts-ended')], [])
        self.assertGreaterEqual(restarts[0]['resume_bytes'], done)
        return restarts

    def test_a_limit_set_on_the_way_holds_within_seconds_and_keeps_what_is_there(self):
        for several in (False, True):
            with self.subTest(several=several):
                self.events.clear()
                self.path = self.path.with_name('several' if several else 'one')
                if several:
                    self.several(4 * 2**20)
                data = os.urandom(32 * 2**20)
                with site(data, pause=.0015 if not several else .006) as (server, url):
                    seen, (done, at) = self.change(dict(speed_limit=None), dict(speed_limit=4), data, url)
                    row = self.kept(server, done)[0]
                    later = [each for each in seen if each[1] > at + 1.5]
                    self.near((later[-1][0] - later[0][0]) / (later[-1][1] - later[0][1]), 4 * MB)
                    again = server.asked[[r[1] for r in server.asked].index(0) + 1:]
                    if not several:
                        self.assertEqual([r[1] for r in again], [row['resume_bytes']])
                    self.set(speed_limit=None)

    def test_a_limit_taken_away_or_raised_on_the_way_holds_within_seconds(self):
        data = os.urandom(30 * MB)
        with site(data) as (server, url):
            started = time.monotonic()
            _, (done, _) = self.change(dict(speed_limit=2), dict(speed_limit=None), data, url)
            self.kept(server, done)
            self.assertLess(time.monotonic() - started, 6)         # 15 s with the limit
            self.assertEqual(server.asked[1][1], self.actions('limits-changed')[0]['resume_bytes'])
        from freevideo_engine.download_notes import collect
        self.assertEqual([(row['end'], row.get('reason'), row.get('speed_limit')) for row in collect(self.root)],
                         [('left', 'limits-changed', 2), ('whole', None, None)])

    def test_an_address_that_led_to_one_good_for_a_moment_is_gone_on_with_from_its_own(self):
        """As sites that sign their files do. From the first byte on, where the site is asked first, and with some of the file here."""
        data = os.urandom(10 * MB)
        for held, checked in ((0, True), (MB, True), (0, False)):
            with self.subTest(held=held, checked=checked), site(data) as (server, url):
                self.events.clear()
                self.path.unlink(missing_ok=True)
                self.partial.write_bytes(data[:held])
                self.set(speed_limit=1)
                timer = threading.Timer(2.5, lambda: self.set(speed_limit=20))
                timer.start()
                seen = []
                taken = self.fetch(('official', url + '/release'), data=data, **(dict(validate_url=seen.append) if checked else {}))
                timer.join()
                self.assertLess(taken, 6)
                self.assertNotIn(403, server.led)
                self.assertEqual(len(self.actions('limits-changed')), 1)
                self.assertEqual([row for row in self.events if row.get('action') == 'fallback'], [])
                if checked:
                    self.assertTrue(all(any(path in one for one in seen) for path, *_ in server.asked + server.looks), 'an address was asked before it was checked')

    def test_what_a_download_left_behind_takes_no_share(self):
        from freevideo_engine import download_limits
        folder = self.root / download_limits.FOLDER
        folder.mkdir()
        self.set(speed_limit=10)
        for count, ahead in ((4, 86400), (4, -86400), (0, 0), (-4, 0)):
            with self.subTest(count=count, ahead=ahead):
                left = folder / 'left.json'
                left.write_text(json.dumps(dict(file='other', connections=count)))
                os.utime(left, (time.time() + ahead,) * 2)
                share = download_limits.Share(self.network(), 'model')
                share.tell(4)
                self.assertEqual((share.each(4), left.exists()), (10 * MB // 4, not ahead))
                share.leave()

    def test_a_limit_is_no_slow_source(self):
        data = os.urandom(4 * MB)
        self.set(speed_limit=.5)
        with site(data) as (server, url), patch.object(network, 'SWITCH_AFTER_SECONDS', 1), patch.object(network, 'SWITCH_MIN_REMAINING_SECONDS', 1), \
                patch.object(network, 'SWITCH_MIN_SAVING_SECONDS', .1), patch.object(network, 'speed_sample', side_effect=AssertionError('compared')):
            self.near(len(data) / self.fetch(('official', url + '/good'), ('other', url + '/other'), data=data, slow_seconds=1, low_speed_limit=MB), MB / 2)
        self.assertEqual({row[0] for row in server.asked}, {'/good'})
        self.assertEqual(len(server.asked), 1)

    def test_a_source_slower_than_the_limit_is_still_left(self):
        data = os.urandom(2 * MB)
        self.set(speed_limit=5)
        with site(data) as (server, url):
            self.fetch(('official', url + '/slow'), ('other', url + '/good'), data=data, slow_seconds=1, low_speed_limit=MB)
        self.assertEqual([row[0] for row in server.asked], ['/slow', '/good'])

    def test_a_very_small_limit_is_no_silence(self):
        data = os.urandom(40_000)
        self.set(speed_limit=.005)
        with site(data) as (server, url):
            self.near(len(data) / self.fetch(('official', url + '/good'), data=data, stall_seconds=1, category='download'), 5000)
        self.assertEqual(len(server.asked), 1)

    def test_a_source_that_cannot_go_on_is_not_left_and_the_report_says_so(self):
        from freevideo_engine.download_notes import collect
        data = os.urandom(8 * MB)
        with site(data, pause=.004) as (server, url):
            self.fetch(('official', url + '/no-range'), data=data, progress=lambda done, *_: done > MB and self.set(speed_limit=1))
        self.assertEqual(sum(row[3] > 2**20 for row in server.asked), 1)        # the file itself once
        self.assertEqual([(row['source'], row['end'], row['no_effect']) for row in collect(self.root)], [('official', 'whole', ['speed_limit'])])

    def test_without_curl_it_holds_as_well_and_follows_on_the_way(self):
        from freevideo_engine import python_fetch
        data, seen, once = os.urandom(7 * MB), [], []
        def progress(done, total, rate):
            seen.append((done, time.monotonic()))
            if done > 2 * MB and not once:
                once.append(len(seen))
                self.set(speed_limit=4)
        self.set(speed_limit=1)
        def no_curl(*_):
            raise network.CurlUnavailable('none', [])
        real = python_fetch.fetch
        with site(data) as (server, url), patch.object(network, 'curl_command', no_curl), \
                patch.object(python_fetch, 'fetch', lambda address, *a, **k: real(address.replace('https:', 'http:'), *a, **k)):
            self.fetch(('official', url.replace('http:', 'https:') + '/good'), data=data, progress=progress)
        slow, fast = seen[2:once[0]], [each for each in seen if each[1] > seen[once[0]][1] + .7]
        self.near((slow[-1][0] - slow[0][0]) / (slow[-1][1] - slow[0][1]), MB)
        self.near((fast[-1][0] - fast[0][0]) / (fast[-1][1] - fast[0][1]), 4 * MB)
        self.assertEqual(len(server.asked), 1)


class WithoutAPlan(Case):
    def test_a_download_whose_plan_names_no_file_of_settings_keeps_to_the_limit_of_this_installation(self):
        data = os.urandom(4 * MB)
        self.set(speed_limit=2)
        with site(data) as (_, url), patch.dict(os.environ, FREEVIDEO_HOME=str(self.root)):
            started = time.monotonic()
            network.download([('official', url + '/good')], self.path, hashlib.sha256(data).hexdigest(), None, network=dict(timeout_seconds=2, quiet=True),
                             size=len(data), env=bare_env(), category='frame-upscale')
            self.whole(len(data), time.monotonic() - started, 2 * MB)

    def test_a_lora_from_a_link_keeps_to_it_as_well_and_can_be_stopped_while_it_waits(self):
        from freevideo_engine import lora_add
        data, seen = os.urandom(4 * MB), []

        class Answer(io.BytesIO):
            def getheader(self, name):
                return {'Content-Length': str(len(data)), 'Content-Disposition': 'attachment; filename="style.safetensors"'}.get(name)
        opened = lambda *_: (Answer(data), io.BytesIO(), 'https://models.example.com/style.safetensors')
        self.set(speed_limit=2)
        with patch.dict(os.environ, FREEVIDEO_HOME=str(self.root)), patch.object(lora_add, '_open', opened):
            started = time.monotonic()
            file, name = lora_add.download('https://models.example.com/style.safetensors', self.root, seen.append, lambda: None)
            self.whole(len(data), time.monotonic() - started, 2 * MB)
            self.assertEqual((file.read_bytes(), name, seen[-1]['done']), (data, 'style.safetensors', len(data)))
            self.assertEqual(list((self.root / 'download-shares').glob('*.json')), [])
            self.set(speed_limit=.1)
            started = time.monotonic()
            def check():
                if time.monotonic() - started > 1:
                    raise InterruptedError()
            with self.assertRaises(InterruptedError):
                lora_add.download('https://models.example.com/style.safetensors', self.root, seen.append, check)
            self.assertLess(time.monotonic() - started, 3)


class ConnectionsOfAFile(Case):
    def setUp(self):
        super().setUp()
        self.several()

    def tries(self):
        return [row.get('connections', 1) for row in self.actions('attempt')]

    def test_the_number_is_followed_also_where_the_file_has_fewer_parts_of_the_usual_size(self):
        data = os.urandom(4 * 2**20)
        for number in (1, 3, 7):
            with self.subTest(number=number), site(data, pause=.01) as (server, url), patch.object(download_parts, 'SMALLEST_BYTES', 2**16, create=True):
                self.set(connections=number)
                self.fetch(('official', url + '/good'), data=data, path=self.path.with_name('of%d' % number))
                self.assertEqual(server.most, number)

    def test_no_more_are_begun_than_there_are_parts(self):
        from freevideo_engine import provider_resume
        for asked, parts, most in ((200, 6, 6), (10**9, 400, provider_resume.MOST_CONNECTIONS), (3, 6, 3)):
            begun, done, mutex = [], [], threading.Lock()
            class Counted(threading.Thread):
                def start(self):
                    begun.append(1)
                    super().start()
            def act(task):
                time.sleep(.05)
                with mutex:
                    done.append(task)
            with self.subTest(asked=asked), patch.object(provider_resume.threading, 'Thread', Counted):
                provider_resume.Connections(4, lambda: asked).run(act, range(parts))
            self.assertEqual((len(begun), sorted(done)), (most, list(range(parts))))

    def test_a_small_file_still_comes_over_one(self):
        data = os.urandom(MB)
        self.set(connections=8)
        with site(data) as (server, url):
            self.fetch(('official', url + '/good'), data=data)
        self.assertEqual(server.most, 1)

    def test_a_number_changed_on_the_way_is_followed_and_keeps_what_is_there(self):
        data, changed = os.urandom(24 * 2**20), []
        def progress(done, total, rate):
            if done > 4 * MB and not changed:
                changed.append(done)
                self.set(connections=6)
        with site(data, pause=.01) as (server, url):
            self.fetch(('official', url + '/good'), data=data, progress=progress)
            self.assertIn(server.most, range(6, 4 + 6 + 1))     # the source may not have seen yet that the four are gone
        self.assertEqual(self.tries(), [4, 6])
        self.assertGreaterEqual(self.actions('limits-changed')[0]['resume_bytes'], changed[0])
        self.assertEqual([row for row in self.events if row['action'] in ('retry', 'fallback', 'parts-ended')], [])

    def test_one_connection_asked_for_on_the_way_asks_for_nothing_twice(self):
        data, changed = os.urandom(16 * 2**20), []
        def progress(done, total, rate):
            if done > 4 * MB and not changed:
                changed.append(done)
                self.set(connections=1)
        with site(data, pause=.01) as (server, url):
            self.fetch(('official', url + '/good'), data=data, progress=progress)
            sent = sum(row[3] for row in server.asked)
        self.assertEqual(self.tries()[:2], [4, 1])
        self.assertEqual(set(self.tries()[1:]), {1})
        # What the four had brought beyond the first gap is used: only what was on its way when they ended came again.
        self.assertLess(sent, len(data) + 4 * 2**19)

    def test_many_connections_are_not_taken_for_parts_that_ran_too_far_ahead(self):
        data = os.urandom(24 * 2**20)
        self.set(connections=12)
        with site(data, pause=.01) as (server, url), patch.object(download_parts, 'AHEAD_BYTES', 4 * 2**20):
            self.fetch(('official', url + '/good'), data=data)
        self.assertEqual(self.tries(), [12])

    def test_a_source_that_takes_one_is_asked_over_one_and_the_report_says_which(self):
        from freevideo_engine.download_notes import collect
        data = os.urandom(6 * 2**20)
        self.set(connections=5)
        with site(data, pause=.01) as (server, url):
            self.fetch(('official', url + '/one-only'), data=data)
        self.assertEqual(self.tries(), [5, 1])
        self.assertEqual([(row['source'], row['end'], row.get('one_connection')) for row in collect(self.root)],
                         [('official', 'left', True), ('official', 'whole', None)])
        self.assertEqual(download_settings.read(self.root / 'download-settings.json')['connections'], 5)


def sdk_part(task):
    """What the SDK does for one part."""
    import requests
    path, callbacks, start, end, url, _, headers, _ = task
    with open('%s_%d_%d' % (path, start, end), 'ab') as out:
        headers = dict(headers or {}, Range='bytes=%d-%d' % (start + out.tell(), end))
        answer = sdk_part.get(url, stream=True, headers=headers)
        answer.raise_for_status()
        for chunk in answer.iter_content(chunk_size=2**20):
            out.write(chunk)


@unittest.skipUnless(importlib.util.find_spec('requests'), 'The model SDKs read with requests')
class SDKParts(Case):
    """The other way models come: Python reads the parts of a file, as many at once as the SDK does."""
    def parts(self, url, data, *, act=None, part=2**20, usual=4):
        import requests
        from freevideo_engine import download_limits, provider_resume, model_transfer
        share = download_limits.Share(self.network(), 'model.safetensors')
        refused = []
        connections = provider_resume.Connections(usual, lambda: share.asked().connections, refused.append)
        pace = download_limits.Pace(share, lambda: connections.running)
        seen, self.most = [], 0
        counted = SimpleNamespace(update=lambda amount, transfer: (seen.append((amount, time.monotonic())), act and act(sum(row[0] for row in seen))))
        def get(address, **more):
            answer = requests.get(address, **more)
            self.most = max(self.most, connections.running)
            connections.look(answer.status_code)
            return model_transfer.checked_range_response(answer, more['headers']['Range'], len(data), counted, pace)
        sdk_part.get = get
        module = SimpleNamespace(DOWNLOAD_PART_SIZE=part, DOWNLOAD_PARALLELS=usual, _download_part_with_retry=sdk_part)
        with patch.dict(os.environ, {'NO_PROXY': '*'}):
            provider_resume.ms_parallel(module, url, self.path, len(data), {}, None, [SimpleNamespace(end=lambda: None)], connections=connections)
        share.leave()
        self.assertEqual(self.path.read_bytes(), data)
        return seen, refused

    def test_the_limit_holds_and_follows_on_the_way_without_asking_again(self):
        data, once = os.urandom(12 * 2**20), []
        def act(done):
            if done > 4 * MB and not once:
                once.append(time.monotonic())
                self.set(speed_limit=5)
        self.set(speed_limit=2)
        with site(data) as (server, url):
            seen, _ = self.parts(url + '/good', data, act=act)
        for rows, rate in ((([row for row in seen if row[1] < once[0]]), 2 * MB), ([row for row in seen if row[1] > once[0] + .7], 5 * MB)):
            self.near(sum(row[0] for row in rows[1:]) / (rows[-1][1] - rows[0][1]), rate)
        self.assertEqual((len(server.asked), self.most), (12, 4))

    def test_the_number_of_connections_follows_on_the_way(self):
        data, once = os.urandom(24 * 2**20), []
        def act(done):
            if done > 4 * MB and not once:
                once.append(1)
                self.set(connections=7)
        with site(data, pause=.01) as (server, url):
            self.parts(url + '/good', data, act=act)
            self.assertEqual((len(server.asked), self.most), (24, 7))

    def test_a_source_that_takes_one_is_asked_for_one_part_at_a_time(self):
        data = os.urandom(4 * 2**20)
        self.set(connections=4)
        with site(data, pause=.004) as (_, url):
            _, refused = self.parts(url + '/one-only', data)
        self.assertEqual(refused, [429])

    @unittest.skipUnless(importlib.util.find_spec('modelscope_hub'), 'runs where the pinned ModelScope SDK is')
    def test_the_sdk_itself_keeps_to_the_limit(self):
        from freevideo_engine import model_transfer as transfer
        from modelscope_hub import _download, constants
        data, spec = os.urandom(12 * 2**20), network.model_spec()
        row = dict(repo=spec['vdn_repo'], revision=spec['vdn_revision'], file='weights/model.bin', bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        self.set(speed_limit=1.5)
        stage = self.root / 'stage'
        request = dict(row=row, source='modelscope', stage=str(stage), policy=transfer.policy(16 * transfer.GiB),
                       limits_path=str(self.root / 'download-settings.json'))
        with site(data) as (server, url), patch.dict(os.environ, {'NO_PROXY': '*'}), contextlib.redirect_stdout(io.StringIO()), \
                patch.multiple(_download, DOWNLOAD_PARALLEL_THRESHOLD=1, DOWNLOAD_PARALLELS=4, DOWNLOAD_PART_SIZE=2**20), \
                patch.multiple(constants, DOWNLOAD_PARALLELS=4, DOWNLOAD_PART_SIZE=2**20), patch.object(network, 'source_url', return_value=url):
            started = time.monotonic()
            self.assertEqual(transfer.sdk_worker(request), 0)
            self.near(len(data) / (time.monotonic() - started), 1.5 * MB)
        self.assertEqual((stage / row['file']).read_bytes(), data)
        self.assertEqual(sum('FilePath' in row[0] for row in server.asked), 12)


class Xet(Case):
    def setUp(self):
        super().setUp()
        self.data = os.urandom(3 * MB)
        self.row = dict(repo='MiniMaxAI/model', revision='a' * 40, file='model.bin', bytes=len(self.data), sha256=hashlib.sha256(self.data).hexdigest())

    def test_a_file_begun_while_a_number_is_set_comes_in_the_way_that_follows_it(self):
        from freevideo_engine import provider_resume
        self.set(speed_limit=1)
        target = self.root / 'stage' / 'model.bin'
        target.parent.mkdir()
        came = []
        module = SimpleNamespace(is_xet_available=lambda: True, xet_get=lambda *, incomplete_path, **_: came.append('xet') or incomplete_path.write_bytes(self.data))
        with site(self.data) as (_, url), contextlib.redirect_stdout(io.StringIO()), patch.dict(os.environ, bare_env()):
            for follow in (True, False):
                request = dict(row=self.row, stage=str(target.parent), source='official', limits_path=str(self.root / 'download-settings.json'),
                               **(dict(follow_limits=True) if follow else {}))
                started = time.monotonic()
                provider_resume.hf_download(request, module, lambda *_: None, incomplete_path=None, destination_path=target, url_to_download=url + '/good',
                                            headers={}, expected_size=len(self.data), filename='model.bin', force_download=False, etag=None, xet_file_data={})
                if follow:
                    self.whole(len(self.data), time.monotonic() - started, MB)
                    self.assertEqual(came, [])
                self.assertEqual(target.read_bytes(), self.data)
                target.unlink()
        self.assertEqual(came, ['xet'])

    def test_what_xet_has_begun_goes_on_and_is_noted_as_not_following(self):
        from freevideo_engine import model_transfer as transfer, processes
        worker = ('import json, time\n'
                  'def say(**row): print(json.dumps(dict(event="model_transfer", **row)), flush=True)\n'
                  'say(phase="backend", backend="hf-xet")\n'
                  'for done in range(1, 13):\n'
                  '    say(phase="download", done_bytes=done * 1000, total_bytes=99999, transfer_bytes=0, elapsed_seconds=done / 4); time.sleep(.25)\n'
                  'say(phase="failed", error_type="ValueError")')
        start = subprocess.Popen
        set_once = []
        def progress(done, *_, **__):
            if not set_once:
                set_once.append(self.set(speed_limit=2))
        with patch.object(processes, 'popen', lambda command, **more: start([sys.executable, '-c', worker], stdout=subprocess.PIPE, text=True)), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError, 'ValueError'):
            transfer.run_sdk('official', self.row, self.path, dict(root=str(self.root)), progress, self.network())
        self.assertEqual([(row['source'], row['method'], row['values']) for row in self.actions('limits-without-effect')],
                         [('official', 'hf-xet', ['speed_limit'])])


if __name__ == '__main__':
    unittest.main()
