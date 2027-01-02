"""A large file comes over several connections; the unfinished file stays one that any version, and one connection, can go on from."""
import contextlib
import errno
import hashlib
import http.server
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from freevideo_engine import download_parts, network, shared_file
from freevideo_engine.long_paths import io_path, plain as network_plain
from tests.test_network import bare_env

PART = 2**16


class Source(http.server.BaseHTTPRequestHandler):
    """/good, /slow; /no-range answers with the whole file; /one-only takes one connection at a time (429); /late the same, and counts
    one for a second after it has ended; /breaks ends in the middle;
    /closes says nothing; /nothing is well and sends nothing; /cut breaks off all that runs once `path_open` is false, until `cut` says that this is over; /stutters breaks off in the middle of every sixth answer; /page answers each part with a page of its own."""
    protocol_version = 'HTTP/1.1'

    def log_message(self, *_):
        pass

    def do_GET(self):
        site, data = self.server, self.server.data
        asked = re.fullmatch(r'bytes=(\d+)-(\d*)', self.headers.get('Range', ''))
        first, last = (int(asked[1]), int(asked[2] or len(data) - 1)) if asked and not self.path.startswith('/no-range') else (0, len(data) - 1)
        with site.mutex:
            site.now += 1
            site.most = max(site.most, site.now)
            site.asked.append((self.path, first, last))
            alone, turn = site.now == 1, len(site.asked) - 1
        try:
            if self.path.startswith('/closes'):
                self.close_connection = True
                return
            if self.path.startswith(('/one-only', '/late')) and not alone:
                self.send_response(429)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            if self.path.startswith('/nothing'):
                self.send_response(202)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            if self.path.startswith('/page'):
                body = b'<html>sign in to this network</html>'
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = data[first:last + 1]
            self.send_response(200 if self.path.startswith('/no-range') or not asked else 206)
            if asked and not self.path.startswith('/no-range'):
                self.send_header('Content-Range', 'bytes %d-%d/%d' % (first, last, len(data)))
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            for at in range(0, len(body), 2**14):
                if self.path.startswith('/breaks') and site.sent >= len(data) // 2:
                    self.close_connection = True
                    return
                if self.path.startswith('/cut') and not site.path_open and not site.cut:
                    self.close_connection = True
                    return
                if self.path.startswith('/stutters') and turn % 6 == 5 and at >= len(body) // 2:
                    self.close_connection = True
                    return
                self.wfile.write(body[at:at + 2**14])
                with site.mutex:
                    site.sent += len(body[at:at + 2**14])
                time.sleep(site.pause * (site.slower if first in site.slow_at else 1))
        except OSError:
            self.close_connection = True
        finally:
            if self.path.startswith('/late'):
                time.sleep(1)
            with site.mutex:
                site.now -= 1


@contextlib.contextmanager
def site(data, pause=.004):
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Source)
    server.data, server.pause, server.mutex = data, pause, threading.Lock()
    server.now = server.most = server.sent = 0
    server.asked, server.path_open, server.cut = [], True, False
    server.slow_at, server.slower = (), 12       # the parts that begin there come so much slower
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, 'http://127.0.0.1:%d' % server.server_port
    finally:
        server.shutdown()
        server.server_close()


class Stop(Exception):
    pass


class SeveralConnections(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name) / ('models und 模型' if os.name == 'nt' else 'mod"els und 模型')      # no quotes in a name on Windows
        self.folder.mkdir()
        self.path = self.folder / 'model.safetensors'
        self.partial = self.folder / 'model.safetensors.partial'
        self.data = os.urandom(20 * PART + 777)
        self.events = []
        for name, value in (('FROM_BYTES', 4 * PART), ('PART_BYTES', PART)):
            patched = patch.object(download_parts, name, value)
            patched.start()
            self.addCleanup(patched.stop)

    def fetch(self, *sources, progress=None, data=None, **more):
        data = self.data if data is None else data
        options = dict(size=len(data), env=bare_env(), category='image-models', stall_seconds=3, keep_partial=True)
        options.update({key: more.pop(key) for key in ('category', 'cycles', 'slow_seconds', 'low_speed_limit', 'patient', 'wait_out') if key in more})
        network.download(list(sources), self.path, hashlib.sha256(data).hexdigest(), progress,
                         network=dict(timeout_seconds=2, quiet=True, event_callback=self.events.append, **more), **options)

    def left(self):
        # the record of the source stays beside a model as it does with one connection
        return sorted(path.name for path in self.folder.iterdir() if not path.name.endswith('.source.json'))

    def tries(self):
        return [(row['source'], row.get('connections', 1)) for row in self.events if row['action'] == 'attempt']

    def test_the_file_comes_over_four_connections_and_nothing_stays_beside_it(self):
        seen = []
        with site(self.data) as (server, url):
            self.fetch(('modelscope', url + '/good'), progress=lambda done, *_: seen.append(done))
        self.assertEqual(self.path.read_bytes(), self.data)
        self.assertEqual((server.most, self.tries(), server.sent), (4, [('modelscope', 4)], len(self.data)))
        self.assertEqual(self.left(), ['model.safetensors'])
        self.assertEqual(seen, sorted(seen))

    def test_two_connections_each_where_several_files_come_at_once_and_one_for_a_small_file(self):
        with site(self.data) as (server, url):
            self.fetch(('modelscope', url + '/good'), side_by_side=True)
            self.assertEqual((server.most, self.path.read_bytes() == self.data), (2, True))
        self.path.unlink()
        small = self.data[:3 * PART]
        with site(small) as (server, url):
            self.fetch(('modelscope', url + '/good'), data=small)
        self.assertEqual((server.most, self.path.read_bytes() == small), (1, True))

    def test_a_source_that_gives_no_parts_or_only_one_connection_gives_it_over_one(self):
        for place in ('/no-range', '/one-only', '/late'):
            with self.subTest(place):
                self.events.clear()
                self.path.unlink(missing_ok=True)
                with site(self.data) as (server, url):
                    self.fetch(('modelscope', url + place), ('official', url + '/good'))
                self.assertEqual(self.path.read_bytes(), self.data)
                self.assertEqual(self.tries(), [('modelscope', 4), ('modelscope', 1)])       # and no other source is asked
                self.assertEqual(self.left(), ['model.safetensors'])

    def test_stopped_while_a_source_lets_its_connections_go(self):
        def check():
            if any(event.get('action') == 'connections-let-go' for event in self.events):
                raise Stop
        with site(self.data) as (server, url), patch.object(download_parts, 'LET_GO_SECONDS', 30):
            began = time.monotonic()
            with self.assertRaises(Stop):
                self.fetch(('modelscope', url + '/late'), resource_check=check)
            self.assertLess(time.monotonic() - began, 10)

    def test_stopped_and_gone_on_with(self):
        def stop(done, *_):
            if done > 6 * PART:
                raise Stop
        with site(self.data, pause=.05) as (server, url):
            with self.assertRaises(Stop):
                self.fetch(('modelscope', url + '/good'), progress=stop)
            time.sleep(.2)
            sent, have = server.sent, self.partial.read_bytes()
            self.assertTrue(have and self.data.startswith(have))          # a beginning without a gap: any version goes on from it
            self.assertEqual(self.left(), ['model.safetensors.partial'])        # nothing that others would not know of
            self.fetch(('modelscope', url + '/good'))
            self.assertEqual(self.path.read_bytes(), self.data)
            self.assertLess(server.sent, len(self.data) + 6 * PART)       # of what had come only the parts ahead are fetched again
        self.assertEqual(self.left(), ['model.safetensors'])
        self.assertGreater(sent, 6 * PART)
        self.assertGreater(len(have), PART)

    def test_an_unfinished_file_of_an_earlier_version_is_gone_on_with(self):
        self.partial.write_bytes(self.data[:5 * PART + 123])
        with site(self.data) as (server, url):
            self.fetch(('modelscope', url + '/good'))
        self.assertEqual((self.path.read_bytes() == self.data, server.sent), (True, len(self.data) - 5 * PART - 123))
        self.assertEqual(min(first for _, first, _ in server.asked), 5 * PART + 123)

    def test_one_connection_goes_on_from_what_several_left(self):
        with site(self.data, pause=.05) as (server, url):
            with self.assertRaises(Stop):
                self.fetch(('modelscope', url + '/good'), progress=self.stops_at(6 * PART))
            with patch.object(download_parts, 'FROM_BYTES', 2**40):
                self.fetch(('modelscope', url + '/good'))
        self.assertEqual((self.path.read_bytes(), self.left()), (self.data, ['model.safetensors']))

    @staticmethod
    def stops_at(count):
        def stop(done, *_):
            if done > count:
                raise Stop
        return stop

    def test_the_next_source_goes_on_where_one_broke_off(self):
        with site(self.data) as (server, url):
            self.fetch(('hf-mirror', url + '/breaks'), ('modelscope', url + '/good'))
            self.assertEqual(self.path.read_bytes(), self.data)
            self.assertLess(server.sent, len(self.data) + 4 * PART)
        self.assertEqual(self.tries()[-1], ('modelscope', 4))
        self.assertEqual(self.left(), ['model.safetensors'])

    def test_a_line_that_breaks_off_again_and_again_keeps_its_connections_and_what_has_come(self):
        with site(self.data) as (server, url):
            self.fetch(('modelscope', url + '/stutters'), cycles=1)
        self.assertEqual(self.path.read_bytes(), self.data)
        self.assertGreater(len(self.tries()), 2)
        few = [row['resume_bytes'] for row in self.events if row['action'] == 'attempt' and row.get('connections') != 4]
        self.assertTrue(all(len(self.data) - at <= PART for at in few), (few, len(self.data)))        # one connection for the last bit only
        have = [row['resume_bytes'] for row in self.events if row['action'] == 'attempt']
        self.assertTrue(all(later - earlier > 0 for earlier, later in zip(have, have[1:])), have)      # what has come stays

    def test_connections_that_break_off_at_once_give_way_to_one(self):
        with site(self.data) as (server, url):
            self.fetch(('hf-mirror', url + '/closes'), ('modelscope', url + '/good'))
        self.assertEqual(self.path.read_bytes(), self.data)
        self.assertEqual(self.tries(), [('hf-mirror', 4), ('hf-mirror', 4), ('hf-mirror', 1), ('modelscope', 4)])

    @unittest.skipIf(os.name == 'nt', 'A shell stands in for the curl that finds no network')
    def test_no_network_for_a_minute_keeps_the_parts_that_lie_ahead(self):
        # A minute of a real computer without a network: each curl ends at once, for its name server or the source is not there.
        # With a source in front that never answers as well: one that is asked over one connection by then.
        real = network.curl_process
        for code, blocked in ((6, False), (7, False), (28, False), (5, False), (7, True), (28, True)):
            with self.subTest(code=code, blocked=blocked), site(self.data, pause=.02) as (server, url):
                server.slow_at = (4 * PART,)
                self.events.clear()
                self.path.unlink(missing_ok=True)
                state = dict(left=9, ahead=None)

                def cut(command, **options):
                    away = ['sh', '-c', 'cat > /dev/null; printf "000\\n000\\n"; exit %d' % code]
                    if server.sent < 6 * PART or not state['left']:
                        return real(away if blocked and self.tries()[-1][0] == 'official' else command, **options)
                    state['left'] -= 1
                    server.cut = True
                    ahead = {start: count for start, count, _ in download_parts.pieces(self.partial)}
                    if state['ahead'] is None:
                        state['ahead'] = ahead
                    self.assertEqual(ahead, state['ahead'], 'a part went while there was no network')
                    return real(away, **options)

                def leaves(done, *_):
                    if server.sent >= 6 * PART and server.path_open:
                        server.path_open = False            # what runs breaks off
                server.path_open = True
                with patch.object(network, 'curl_process', cut), patch.object(network, 'PATIENT_WAITS', (.01,)), \
                        patch.object(network, 'RETRY_DELAYS', (.01,)), patch.object(network, 'outage_goes_on', return_value=True):
                    sources = [('modelscope', url + '/cut'), ('official', url + '/cut')]
                    self.fetch(*(reversed(sources) if blocked else sources), progress=leaves, patient=True, wait_out=True, cycles=4)
                self.assertEqual(self.path.read_bytes(), self.data)
                self.assertEqual(state['left'], 0)
                self.assertTrue(state['ahead'], 'nothing lay ahead: this shows nothing')
                self.assertEqual({count for source, count in self.tries()[:-1] if not (blocked and source == 'official')}, {4}, 'several connections all the way')
                again = server.sent - len(self.data)
                self.assertLess(again, 2 * PART, 'what lay ahead was fetched again')
                self.assertEqual(self.left(), ['model.safetensors'])

    @unittest.skipIf(os.name == 'nt', 'A shell stands in for the curl that is turned away')
    def test_a_source_that_turns_several_connections_away_is_asked_over_one(self):
        real = network.curl_process

        def one_only(command, **options):
            return real(['sh', '-c', 'cat > /dev/null; exit 7'] if '--parallel' in command else command, **options)
        with site(self.data) as (server, url), patch.object(network, 'curl_process', one_only):
            self.fetch(('modelscope', url + '/good'))
        self.assertEqual(self.path.read_bytes(), self.data)
        # Some parts over one connection, then several once more: after that it is the source, and it is asked over one to the end.
        self.assertEqual([count for _, count in self.tries()], [4, 4, 1, 4, 4, 1])
        self.assertEqual(server.sent, len(self.data))

    @unittest.skipIf(os.name == 'nt', 'A shell stands in for the curl that finds no network')
    def test_several_connections_are_back_after_a_file_began_without_a_network(self):
        real = network.curl_process
        for away in (2, 3, 4, 5, 6):
            with self.subTest(away=away), site(self.data) as (server, url):
                self.events.clear()
                self.path.unlink(missing_ok=True)

                def later(command, **options):
                    return real(['sh', '-c', 'cat > /dev/null; printf "000\\n"; exit 7'] if len(self.tries()) <= away else command, **options)
                with patch.object(network, 'curl_process', later), patch.object(network, 'PATIENT_WAITS', (.01,)), \
                        patch.object(network, 'RETRY_DELAYS', (.01,)), patch.object(network, 'outage_goes_on', return_value=True):
                    self.fetch(('modelscope', url + '/good'), patient=True, wait_out=True, cycles=4)
                self.assertEqual((self.path.read_bytes() == self.data, server.most, self.tries()[-1][1], server.sent), (True, 4, 4, len(self.data)))

    def test_one_connection_fills_the_gaps_before_what_lies_ahead(self):
        for place in ('/one-only', '/no-range'):
            with self.subTest(place):
                self.events.clear()
                self.path.unlink(missing_ok=True)
                self.partial.write_bytes(self.data[:2 * PART + 5])
                for start, count in ((4 * PART, PART), (7 * PART, 100)):
                    (self.folder / (self.partial.name + '.at%x' % start)).write_bytes(self.data[start:start + count])
                with site(self.data) as (server, url):
                    self.fetch(('modelscope', url + place), ('official', url + '/good'), allow_model_restart=True)
                self.assertEqual((self.path.read_bytes() == self.data, self.left()), (True, ['model.safetensors']))
                if place == '/one-only':
                    self.assertLess(server.sent, len(self.data) - 2 * PART - 5 - PART - 100 + 2**14 * 4)      # nothing twice

    def test_what_lies_ahead_of_a_slow_part_stays_small(self):
        most, real = [], download_parts.Parts.held

        def held(parts):
            done = real(parts)
            most.append(parts.ahead)
            return done
        for limit in (4 * PART, 2**40):
            with self.subTest(limit=limit), patch.object(download_parts, 'AHEAD_BYTES', limit), patch.object(download_parts.Parts, 'held', held), \
                    site(self.data, pause=.06) as (server, url):
                server.slow_at, server.slower = (2 * PART,), 12
                self.events.clear()
                self.path.unlink(missing_ok=True)
                most.clear()
                self.fetch(('modelscope', url + '/good'))
                self.assertEqual((self.path.read_bytes() == self.data, self.left()), (True, ['model.safetensors']))
                self.assertLess(server.sent, len(self.data) + 2 * PART)
                (self.assertLess if limit < 2**40 else self.assertGreater)(max(most), 9 * PART)
                self.assertEqual({count for _, count in self.tries()[:-1]} | {4}, {4})

    def test_a_page_in_place_of_the_parts_never_gets_into_what_is_there(self):
        for begun in (0, 5 * PART + 9):
            with self.subTest(begun):
                self.path.unlink(missing_ok=True)
                if begun:
                    self.partial.write_bytes(self.data[:begun])
                with site(self.data) as (server, url):
                    self.fetch(('hf-mirror', url + '/page'), ('modelscope', url + '/good'))
                self.assertEqual((self.path.read_bytes() == self.data, server.sent), (True, len(self.data) - begun))

    def test_an_answer_with_nothing_in_it_is_no_file(self):
        for begun in (0, 5 * PART + 9):
            with self.subTest(begun), site(self.data) as (server, url):
                self.path.unlink(missing_ok=True)
                if begun:
                    self.partial.write_bytes(self.data[:begun])
                self.fetch(('hf-mirror', url + '/nothing'), ('modelscope', url + '/good'))
                self.assertEqual((self.path.read_bytes() == self.data, server.sent), (True, len(self.data) - begun))

    def test_a_full_disk_while_a_part_is_put_in_place_is_said_and_gone_on_from(self):
        real, turns = download_parts.shutil.copyfileobj, []

        def full(source, output, *rest):
            turns.append(1)
            if len(turns) == 4:
                output.write(source.read(1000))
                raise OSError(errno.ENOSPC, 'No space left on device')
            return real(source, output, *rest)
        with site(self.data, pause=.05) as (server, url):
            with patch.object(download_parts.shutil, 'copyfileobj', full), self.assertRaises(OSError) as caught:
                self.fetch(('modelscope', url + '/good'))
            self.assertEqual(caught.exception.errno, errno.ENOSPC)
            have = self.partial.read_bytes()
            self.assertTrue(len(have) > 3 * PART and self.data.startswith(have))
            self.assertEqual(self.left(), ['model.safetensors.partial'])
            self.fetch(('modelscope', url + '/good'))
        self.assertEqual(self.path.read_bytes(), self.data)

    def test_a_program_that_looks_at_each_new_part_holds_nothing_up_for_good(self):
        """Windows: what was written a moment ago is refused while an antivirus looks at it, be it the part or the file it goes into."""
        refused, usual = set(), Path.open

        def opened(path, mode='r', *args, **kwargs):
            key = path.name, mode
            if (mode == 'rb' and '.at' in path.name or mode == 'ab') and key not in refused:
                refused.add(key)
                raise PermissionError(errno.EACCES, 'Permission denied', str(path))
            return usual(path, mode, *args, **kwargs)
        with patch.object(shared_file, 'windows', return_value=True), patch.object(shared_file, 'WAIT_SECONDS', .01), patch.object(Path, 'open', opened), \
                site(self.data) as (_, url):
            self.fetch(('modelscope', url + '/good'))
        self.assertGreater(len(refused), 2)
        self.assertEqual((self.path.read_bytes() == self.data, self.left()), (True, ['model.safetensors']))

    def test_two_large_files_at_once_share_the_connections(self):
        with site(self.data, pause=.02) as (server, url):
            others = Path(self.folder) / 'other.safetensors'
            digest = hashlib.sha256(self.data).hexdigest()
            row = dict(size=len(self.data), env=bare_env(), category='image-models', keep_partial=True)
            second = threading.Thread(target=lambda: network.download([('modelscope', url + '/good')], others, digest,
                                                                      network=dict(quiet=True, event_callback=self.events.append), **row))
            with patch.object(download_parts, '_running', {'another'}):
                second.start()
                self.fetch(('modelscope', url + '/good'))
                second.join()
        self.assertEqual((server.most, others.read_bytes() == self.data), (4, True))

    def test_wrong_bytes_leave_no_parts(self):
        with site(b'x' * len(self.data)) as (_, bad), site(self.data) as (_, good):
            self.fetch(('hf-mirror', bad + '/good'), ('modelscope', good + '/good'))
        self.assertEqual(self.path.read_bytes(), self.data)
        self.assertFalse([name for name in self.left() if download_parts.NAMES.search(name)])

    @unittest.skipIf(os.name == 'nt', 'the end of a process by a signal')
    def test_killed_and_gone_on_with(self):
        script = ('import sys,hashlib\nfrom freevideo_engine import download_parts, network\n'
                  'download_parts.FROM_BYTES, download_parts.PART_BYTES = %d, %d\n'
                  'network.download([("modelscope", sys.argv[1])], sys.argv[2], sys.argv[3], size=%d, category="image-models", keep_partial=True, network=dict(quiet=True))\n'
                  % (4 * PART, PART, len(self.data)))
        with site(self.data, pause=.03) as (server, url):
            child = subprocess.Popen([sys.executable, '-c', script, url + '/good', str(self.path), hashlib.sha256(self.data).hexdigest()],
                                     cwd=Path(__file__).resolve().parents[1], env={**bare_env(), 'PYTHONPATH': str(Path(__file__).resolve().parents[1])})
            until = time.monotonic() + 20
            while server.sent < 7 * PART and time.monotonic() < until:
                time.sleep(.01)
            child.send_signal(signal.SIGKILL)
            child.wait()
            self.fetch(('modelscope', url + '/good'))
            self.assertEqual(self.path.read_bytes(), self.data)
            self.assertLess(server.sent, len(self.data) + 5 * PART)
        self.assertEqual(self.left(), ['model.safetensors'])
        self.assertTrue([row for row in self.events if row['action'] == 'ended-left-download'])

    def test_where_several_connections_cannot_start_one_does_it_and_curl_is_not_given_up(self):
        started = []

        def curl(command, **kwargs):
            started.append('--parallel' in command)
            if started[-1]:
                self.assertEqual(kwargs['cwd'], str(self.path.parent))
                raise network.CurlUnavailable('[CURL_START_FAILED] curl could not start', [dict(origin='start', status='CURL_START_FAILED')])
            return real(command, **kwargs)
        real = network.curl_process
        with site(self.data) as (server, url), patch.object(network, 'curl_process', side_effect=curl), \
                patch('freevideo_engine.python_fetch.fetch', side_effect=AssertionError('not with Python')):
            self.fetch(('modelscope', url + '/good'))
        self.assertEqual((self.path.read_bytes() == self.data, started, self.tries()), (True, [True, False], [('modelscope', 4), ('modelscope', 1)]))
        self.assertEqual([row.get('reason') for row in self.events if row['action'] == 'parts-ended'], ['not-started'])
        self.assertNotIn('curl-unavailable', [row['action'] for row in self.events])
        self.assertEqual(download_parts._running, set())

    def test_a_site_is_not_asked_more_often_than_it_allows(self):
        with patch.object(download_parts, 'PART_BYTES', 16 * 2**20):
            asked = lambda size: len(download_parts.missing(self.partial, size))
            self.assertEqual((asked(200 * 2**20), asked(2**30)), (13, 32))
            # Everything there is, 48 GB, whether it lies in one file or in many: half of the 3000 a site gives one address in five minutes.
            for each in (48 * 10**9, 5 * 10**9, 400 * 10**6, 2**28):
                self.assertLess(asked(each) * (48 * 10**9 // each), 1600)
            rows = download_parts.missing(self.partial, 2**30 + 5)
            self.assertEqual((rows[0], rows[-1], sum(count for _, count in rows)), ((0, 2**25), (2**30, 5), 2**30 + 5))

    def test_a_folder_deeper_than_windows_starts_a_program_in(self):
        deep = io_path(self.folder.joinpath(*['很深的文件夹 deep' * 3] * 8))
        deep.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, io_path(self.folder), ignore_errors=True)       # Windows deletes it by its long name only
        self.path = deep / 'model.safetensors'
        real, started = network.curl_process, []

        def curl(command, **kwargs):
            started.append(str(kwargs.get('cwd')))
            return real(command, **kwargs)
        with site(self.data) as (server, url), patch.object(network, 'curl_process', curl), \
                patch('freevideo_engine.python_fetch.fetch', side_effect=AssertionError('not with Python')):
            self.fetch(('modelscope', url + '/good'))
        # Windows: network._download fetches it in a place with a short name, where several connections work as anywhere.
        self.assertEqual((self.path.read_bytes() == self.data, self.tries()), (True, [('modelscope', 4)]))
        self.assertEqual(sorted(path.name for path in deep.iterdir() if not path.name.endswith('.source.json')), ['model.safetensors'])
        if os.name == 'nt':
            self.assertLess(max(map(len, started)), 240, started)

    def test_a_folder_windows_starts_nothing_in_is_fetched_over_one_connection(self):
        prefix = '\\\\?\\'
        with patch.object(download_parts, 'is_windows', return_value=True), patch.object(download_parts, 'pieces', return_value=[]):
            for value, connections in (('C:\\models', 4), (prefix + 'C:\\models', 4), (prefix + 'C:\\' + 'a' * 300, 1), ('C:\\' + 'a' * 240, 1)):
                partial = SimpleNamespace(name='big.partial', parent=value, exists=lambda: False)
                with self.subTest(value=value[:12], long=len(value)), patch.object(download_parts, 'plain', lambda path: network_plain(path, windows=True)):
                    self.assertEqual(download_parts.wanted(partial, 10**9, {}), connections)
                    self.assertFalse(download_parts.folder(partial).startswith(prefix))

    def test_a_curl_that_does_not_know_several_connections_is_used_as_before(self):
        real = network.curl_process

        def old(command, **kwargs):
            if '--parallel' in command:
                command = [command[0], '--no-such-option']
            return real(command, **kwargs)
        with site(self.data) as (server, url), patch.object(network, 'curl_process', old):
            self.fetch(('modelscope', url + '/good'))
        self.assertEqual((self.path.read_bytes() == self.data, server.most, self.tries()), (True, 1, [('modelscope', 4), ('modelscope', 1)]))


if __name__ == '__main__':
    unittest.main()
