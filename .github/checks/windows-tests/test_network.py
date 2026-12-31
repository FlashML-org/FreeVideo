import contextlib
import hashlib
import http.server
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import subprocess
import threading
import time
import types
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from freevideo_engine import network



def bare_env():
    """No inherited settings; on Windows only SystemRoot, without which a child process cannot open a socket."""
    return {k: v for k, v in os.environ.items() if k.upper() == 'SYSTEMROOT'}

PAYLOAD = b'PK\x03\x04' + bytes(range(256)) * 2048
SMALL_PAYLOAD = b'{"config": "' + b'x' * 81 + b'"}\n'  # 96-byte metadata fixture


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.requests.append((self.path, dict(self.headers)))
        if self.path.startswith('/redirect-small'):
            self.send_response(307)
            self.send_header('Location', '/small')
            self.send_header('Content-Length', '4096')
            self.end_headers()
            try:
                self.wfile.write(b'Redirecting'.ljust(4096))
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            return
        if self.path.startswith('/oversized'):
            self.send_response(200)
            self.send_header('Content-Length', str(1024 * 1024 * 1024))
            self.end_headers()
            return
        if self.path.startswith('/redirect-other'):
            self.send_response(302)
            self.send_header('Location', 'http://localhost:%d/good' % self.server.server_port)
            self.end_headers()
            return
        if self.path.startswith('/missing'):
            self.send_error(404)
            return
        if self.path.startswith('/page'):
            # What a network's sign-in page or a block page answers in place of the file.
            page = b'<!DOCTYPE html><html><body>Sign in to this network</body></html>'
            self.send_response(200)
            self.send_header('Content-Type', 'text/html')
            self.send_header('Content-Length', str(len(page)))
            self.end_headers()
            self.wfile.write(page)
            return
        if self.path.startswith('/slow'):
            time.sleep(2)
        payload = (SMALL_PAYLOAD if self.path.startswith('/small') else
                   b'x' * len(PAYLOAD) if self.path.startswith('/wrong-hash') else
                   b'corrupt' if self.path.startswith('/corrupt') else getattr(self.server, 'payload', PAYLOAD))
        offset = int(self.headers.get('Range', 'bytes=0-').split('=')[1].split('-')[0])
        if self.path.startswith('/resume-full-body'):
            # A broken resume response claims the requested range, but sends
            # an entire file. curl's response-size cap does not include the
            # existing on-disk prefix.
            chunked = self.path.endswith('-chunked')
            if chunked:
                self.protocol_version = 'HTTP/1.1'
            self.send_response(200 if self.path.endswith('-200') else 206)
            self.send_header('Content-Range', 'bytes %d-%d/%d' % (offset, len(payload)-1, len(payload)))
            if chunked:
                self.send_header('Transfer-Encoding', 'chunked')
            else:
                self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            try:
                self.wfile.write(('%x\r\n' % (len(payload)-1)).encode() + payload[:-1] + b'\r\n' if chunked else payload[:-1])
                self.wfile.flush()
                time.sleep(1)
                self.wfile.write(b'1\r\n' + payload[-1:] + b'\r\n0\r\n\r\n' if chunked else payload[-1:])
            except OSError:
                pass
            return
        if self.path.startswith('/no-range'):
            offset = 0
        self.send_response(206 if offset else 200)
        if offset:
            self.send_header('Content-Range', 'bytes %d-%d/%d' % (offset, len(payload) - 1, len(payload)))
        self.send_header('Content-Length', str(len(payload) - offset))
        self.end_headers()
        try:
            if self.path.startswith('/flaky'):
                # A network that fails the first three requests to each address,
                # then recovers: every source gives up in the first round.
                seen = self.server.__dict__.setdefault('flaky_seen', {})
                seen[self.path] = seen.get(self.path, 0) + 1
                if seen[self.path] <= 3:
                    self.wfile.write(payload[offset:offset+4096])
                    self.wfile.flush()
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.connection.close()
                else:
                    self.wfile.write(payload[offset:])
            elif self.path.startswith('/drop') and not (self.path.startswith('/drop-once') and getattr(self.server, 'dropped', False)):
                self.server.dropped = True
                self.wfile.write(payload[offset:offset+4096])
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_RDWR)
                self.connection.close()
            elif self.path.startswith('/drip'):
                for start in range(offset, len(payload), 65536):
                    self.wfile.write(payload[start:start+65536])
                    self.wfile.flush()
                    time.sleep(.1)
            else:
                self.wfile.write(payload[offset:])
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass




def _quiet_env():
    env = {k: v for k, v in os.environ.items() if k.lower() not in ('http_proxy', 'https_proxy', 'all_proxy', 'no_proxy')}
    env['NO_PROXY'] = '*'
    return env


def _fetch_same_file(url, path, start, results):
    """One of two processes fetching the same file at the same moment (download lease test)."""
    try:
        start.wait(60)
        with contextlib.redirect_stdout(io.StringIO()):
            network.download([('only', url + '/drip')], Path(path), hashlib.sha256(PAYLOAD).hexdigest(),
                             size=len(PAYLOAD), env=_quiet_env(), network={'timeout_seconds': 5}, stall_seconds=5)
        results.put('ok')
    except BaseException as error:
        results.put('%s: %s' % (type(error).__name__, error))


def _take_lease_often(path, inside, most, guard, start, rounds):
    start.wait(60)
    for _ in range(rounds):
        with network.download_lease(Path(path)):
            with guard:
                inside.value += 1
                most.value = max(most.value, inside.value)
            time.sleep(.02)
            with guard:
                inside.value -= 1


def _hold_download_lease(path, held, release):
    with network.download_lease(Path(path)):
        held.set()
        release.wait(60)


def _fetch_alone(url, path, env):
    """An installer that is killed while its curl writes."""
    with contextlib.redirect_stdout(io.StringIO()):
        network.download([('only', url)], Path(path), hashlib.sha256(PAYLOAD).hexdigest(), size=len(PAYLOAD), env=env,
                         network={'timeout_seconds': 5}, stall_seconds=60)


# Stands for curl: writes the rest of the file bit by bit, says that it runs, and says when it was there with another one.
SLOW_CURL = """#!%s -I
import os, sys, time
if '--version' in sys.argv:
    print('curl 8.5.0'); raise SystemExit
sys.stdin.read()
size, args = %d, sys.argv
out, at = args[args.index('--output') + 1], int(args[args.index('--continue-at') + 1]) if '--continue-at' in args else 0
data = b'PK\\x03\\x04' + bytes(range(256)) * 2048
folder = os.path.dirname(sys.argv[0])
open(os.path.join(folder, 'ran-%%d-from-%%d' %% (os.getpid(), at)), 'x').close()
slow = not os.path.exists(os.path.join(folder, 'fast'))
with open(out, 'ab', buffering=0) as stream:
    while at < size:
        stream.write(data[at:at + 4096]); at += 4096
        time.sleep(.05 if slow else 0)
print('206', end='')
"""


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


class NetworkTests(unittest.TestCase):
    def test_package_failure_keeps_relative_setup_commands_and_redacts_absolute_paths(self):
        value = 'Run ./setup.sh or ../source-/setup.sh.\nFile "/home/alice/.private/setup.sh"\nC:\\Users\\alice\\setup.sh'
        detail, summary = network._package_failure(types.SimpleNamespace(stderr=value))
        self.assertEqual(summary, 'Run ./setup.sh or <PATH>/setup.sh.')
        self.assertIn(summary, detail)
        self.assertNotIn('alice', detail)
        self.assertEqual(detail.count('<PATH>'), 3)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'artifact.bin'
        self.env = {k: v for k, v in os.environ.items() if k.lower() not in ('http_proxy', 'https_proxy', 'all_proxy', 'no_proxy')}
        self.env['NO_PROXY'] = '*'
        self.silence = contextlib.redirect_stdout(io.StringIO())
        self.silence.__enter__()
        self.addCleanup(self.silence.__exit__, None, None, None)

    def download(self, candidates, **kwargs):
        network.download(candidates, self.path, hashlib.sha256(PAYLOAD).hexdigest(), size=len(PAYLOAD),
                         env=kwargs.pop('env', self.env), network={'timeout_seconds': .5}, stall_seconds=1, **kwargs)

    def test_dropped_transfer_resumes_on_next_mirror_without_restarting(self):
        with server() as (httpd, url):
            self.download([('first', url + '/drop'), ('backup', url + '/good')])
            self.assertEqual(self.path.read_bytes(), PAYLOAD)
            self.assertEqual(len(httpd.requests), 2)
            self.assertEqual(httpd.requests[1][1]['Range'], 'bytes=4096-')

    def test_model_transfer_ending_with_unclassified_exit_after_progress_retries_same_prefix(self):
        real, calls = network.curl_process, []
        def flaky(command, **kwargs):
            calls.append(command)
            if len(calls) > 1:
                return real(command, **kwargs)
            Path(command[command.index('--output') + 1]).write_bytes(PAYLOAD[:4096])
            return subprocess.Popen([sys.executable, '-c', 'import sys;sys.stdin.read();sys.stderr.write("curl: (1) boom");sys.exit(1)'],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        with server() as (httpd, url), patch.object(network, 'curl_process', flaky), \
                patch.object(network, 'RETRY_DELAYS', (0, 0)):
            self.download([('only', url + '/good')], category='image-models')
            self.assertEqual(self.path.read_bytes(), PAYLOAD)
            self.assertEqual(httpd.requests[-1][1]['Range'], 'bytes=4096-')
            self.assertEqual(len(calls), 2)

    def test_a_curl_that_ends_before_it_takes_its_address_is_judged_by_its_exit_code(self):
        """Handing it the address then fails: a broken pipe, on Windows an invalid argument. The next source is asked."""
        real = network.curl_process
        class Windows:
            closed = False
            def write(self, data):
                raise OSError(22, 'Invalid argument')
            def close(self):
                self.closed = True
        for pipe in (None, Windows):
            calls, events = [], []
            def gone(command, **kwargs):
                calls.append(command)
                if len(calls) > 1:
                    return real(command, **kwargs)
                process = subprocess.Popen([sys.executable, '-c', 'import sys; sys.exit(2)'],
                                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                process.wait()
                if pipe:
                    process.stdin.close()
                    process.stdin = pipe()
                return process
            with self.subTest(windows=bool(pipe)), server() as (httpd, url), patch.object(network, 'curl_process', gone):
                self.path.unlink(missing_ok=True)
                network.download([('first', url + '/good'), ('backup', url + '/good')], self.path, hashlib.sha256(PAYLOAD).hexdigest(),
                                 size=len(PAYLOAD), env=self.env, network=dict(timeout_seconds=.5, quiet=True, event_callback=events.append))
                self.assertEqual(self.path.read_bytes(), PAYLOAD)
                self.assertEqual([(e['source'], e['reason']) for e in events if e['action'] == 'fallback'], [('first', 'curl-2')])

    def test_missing_file_keeps_partial_for_next_source(self):
        partial = self.path.with_suffix('.bin.partial')
        partial.write_bytes(PAYLOAD[:4096])
        with server() as (httpd, url):
            self.download([('missing', url + '/missing'), ('backup', url + '/good')])
            self.assertEqual(self.path.read_bytes(), PAYLOAD)
            self.assertEqual(httpd.requests[-1][1]['Range'], 'bytes=4096-')
            self.assertFalse(list(self.path.parent.glob('*.resume-unavailable-*')))

    def test_every_source_failing_names_each_source_and_reason_without_local_paths(self):
        with server() as (httpd, url):
            with self.assertRaises(network.DownloadError) as caught:
                self.download([('first', url + '/missing'), ('second', url + '/missing-too')])
        error = caught.exception
        self.assertEqual(sorted(row['source'] for row in error.attempts), ['first', 'second'])
        self.assertIn('\nSources tried:\n', str(error))
        for name in ('first', 'second'):
            self.assertRegex(str(error), r'  - ' + name + r'/\w+ \(127\.0\.0\.1\): http, curl-22 \(HTTP 404\), ')
        self.assertNotIn(self.temp.name, str(error))
        self.assertNotIn(url, str(error))

    def test_overlong_resume_is_stopped_without_publishing_over_100_percent(self):
        partial = self.path.with_suffix('.bin.partial')
        observed, events = [], []
        for status in ('206', '200', 'chunked'):
            with self.subTest(status=status):
                self.path.unlink(missing_ok=True)
                partial.write_bytes(PAYLOAD[:len(PAYLOAD)//4])
                observed.clear()
                events.clear()
                endpoint = '/resume-full-body' + ('' if status == '206' else '-' + status)
                with server() as (_, url):
                    network.download([('broken', url + endpoint), ('backup', url + '/good')], self.path,
                        hashlib.sha256(PAYLOAD).hexdigest(), size=len(PAYLOAD), env=self.env,
                        progress=lambda done, total, speed: observed.append((done, total)),
                        network={'event_callback': events.append})
                self.assertEqual(self.path.read_bytes(), PAYLOAD)
                self.assertTrue(all(done <= total for done, total in observed), observed)
                self.assertTrue(any(e.get('reason') == 'response-size-exceeded' for e in events), events)
                # The right file is in place: the copy that was too long is gone, its event stays.
                self.assertEqual(list(self.path.parent.glob('*.oversized-response-*')), [])
                self.assertTrue(any(e.get('action') == 'failed-copy' and e.get('reason') == 'oversized-response' for e in events), events)
                self.assertTrue(any(e.get('action') == 'failed-copies-removed' for e in events), events)

    def test_resume_caps_remaining_response_and_keeps_prefix_when_headers_reject_it(self):
        payload = PAYLOAD * 4
        prefix = len(payload) // 4
        partial = self.path.with_suffix('.bin.partial')
        partial.write_bytes(payload[:prefix])
        events = []
        with server() as (httpd, url):
            httpd.payload = payload
            network.download([('broken', url + '/resume-full-body'), ('backup', url + '/good')], self.path,
                hashlib.sha256(payload).hexdigest(), size=len(payload), env=self.env,
                network={'event_callback': events.append})
        self.assertEqual(self.path.read_bytes(), payload)
        self.assertTrue(any(e.get('reason') == 'curl-63' for e in events), events)
        attempts = [e for e in events if e['action'] == 'attempt']
        self.assertEqual([e['resume_bytes'] for e in attempts], [prefix, prefix])
        self.assertTrue(all(e['method'] == 'curl' for e in attempts))

    def test_complete_corrupt_partial_is_retained_before_retry_and_hash_phase_is_explicit(self):
        partial = self.path.with_suffix('.bin.partial')
        partial.write_bytes(b'x' * len(PAYLOAD))
        events, hash_phases = [], []
        original = network.hash_file

        def digest(*args, **kwargs):
            hash_phases.append(events[-1]['action'])
            return original(*args, **kwargs)

        with server() as (httpd, url), patch.object(network, 'hash_file', side_effect=digest):
            network.download([('good', url + '/good')], self.path, hashlib.sha256(PAYLOAD).hexdigest(),
                size=len(PAYLOAD), env=self.env, network={'event_callback': events.append})
        self.assertEqual(self.path.read_bytes(), PAYLOAD)
        self.assertNotIn('Range', httpd.requests[0][1])
        self.assertEqual(hash_phases, ['verifying', 'verifying'])
        # The right file is in place, so the corrupt copy is gone; the event keeps its name, size and digest.
        self.assertEqual(list(self.path.parent.glob('*.hash-rejected-*')), [])
        copy = next(e for e in events if e.get('action') == 'failed-copy')
        self.assertEqual((copy['bytes'], copy['observed_digest']), (len(PAYLOAD), hashlib.sha256(b'x' * len(PAYLOAD)).hexdigest()))
        self.assertTrue(copy['copy'].startswith(self.path.name + '.partial.hash-rejected-') and '/' not in copy['copy'])

    def test_small_model_accepts_larger_redirect_body_and_resumes(self):
        self.assertEqual(len(SMALL_PAYLOAD), 96)
        with server() as (httpd, url):
            for offset in (0, 32):
                with self.subTest(resume_bytes=offset):
                    httpd.requests.clear()
                    if offset:
                        self.path.unlink(missing_ok=True)
                        self.path.with_suffix('.bin.partial').write_bytes(SMALL_PAYLOAD[:offset])
                    network.download([('hf-mirror', url + '/redirect-small')], self.path,
                        hashlib.sha256(SMALL_PAYLOAD).hexdigest(), size=len(SMALL_PAYLOAD), env=self.env)
                    self.assertEqual(self.path.read_bytes(), SMALL_PAYLOAD)
                    self.assertEqual(len(httpd.requests), 2)
                    if offset:
                        self.assertEqual(httpd.requests[-1][1]['Range'], 'bytes=32-')

    def test_small_model_still_rejects_wrong_final_size_before_fallback(self):
        with server() as (_, url):
            network.download([('bad', url + '/good'), ('backup', url + '/small')], self.path,
                hashlib.sha256(SMALL_PAYLOAD).hexdigest(), size=len(SMALL_PAYLOAD), env=self.env)
        self.assertEqual(self.path.read_bytes(), SMALL_PAYLOAD)
        self.assertEqual(list(self.path.parent.glob('*.hash-rejected-*')), [])

    def test_small_file_transfer_remains_bounded(self):
        events = []
        with server() as (httpd, url):
            network.download([('too-large', url + '/oversized'), ('backup', url + '/small')], self.path,
                hashlib.sha256(SMALL_PAYLOAD).hexdigest(), size=len(SMALL_PAYLOAD), env=self.env,
                network={'event_callback': events.append})
        self.assertEqual(len(httpd.requests), 2)
        self.assertEqual(self.path.read_bytes(), SMALL_PAYLOAD)
        self.assertTrue(any(r.get('reason') == 'curl-63' and r['http_status'] == '200' for r in events))

    def test_unresumable_mirror_restarts_but_retains_previous_bytes(self):
        partial = self.path.with_suffix('.bin.partial')
        partial.write_bytes(PAYLOAD[:4096])
        events = []
        with server() as (_, url):
            network.download([('no-range', url + '/no-range')], self.path, hashlib.sha256(PAYLOAD).hexdigest(), size=len(PAYLOAD),
                             env=self.env, network={'timeout_seconds': .5, 'event_callback': events.append}, stall_seconds=1)
        # The prefix the mirror could not continue was kept while the file started over...
        kept = [row for row in events if row.get('action') == 'failed-copy']
        self.assertEqual([(row['reason'], row['bytes']) for row in kept], [('resume-unavailable', 4096)])
        # ...and goes, like every failed copy, once the right file has passed its sha256.
        self.assertEqual([(row['action'], row['removed']) for row in events if row.get('action') == 'failed-copies-removed'],
                         [('failed-copies-removed', 1)])
        self.assertEqual(list(self.path.parent.glob('*.resume-unavailable-*')), [])
        self.assertEqual(self.path.read_bytes(), PAYLOAD)

    def test_corrupt_mirror_is_rejected_and_evidence_is_retained(self):
        with server() as (_, url):
            self.download([('bad', url + '/corrupt'), ('good', url + '/good')])
        self.assertEqual(self.path.read_bytes(), PAYLOAD)
        # The good mirror's file is in place: the corrupt copy is not kept.
        self.assertEqual(list(self.path.parent.glob('*.hash-rejected-*')), [])

    def test_stalled_transfer_falls_back_and_probe_has_deadline(self):
        with server() as (httpd, url):
            started = time.monotonic()
            with self.assertRaises(RuntimeError):
                network.sample(url + '/slow', .1, env=self.env)
            self.assertLess(time.monotonic() - started, 1)
            self.download([('stalled', url + '/slow'), ('good', url + '/good')])
            self.assertEqual(self.path.read_bytes(), PAYLOAD)
            self.assertEqual(len(httpd.requests), 3)

    def test_moving_but_slow_source_moves_to_the_faster_one_and_keeps_the_prefix(self):
        payload = b'PK\x03\x04' + os.urandom(8 * 2**20)
        expected = hashlib.sha256(payload).hexdigest()
        events = []
        plan = {'timeout_seconds': 2, 'event_callback': events.append}
        with server() as (httpd, url), \
                patch.object(network, 'SWITCH_AFTER_SECONDS', .6), patch.object(network, 'SWITCH_MIN_REMAINING_SECONDS', 1), \
                patch.object(network, 'SWITCH_MIN_SAVING_SECONDS', 1):
            httpd.payload = payload
            started = time.monotonic()
            network.download([('slow', url + '/drip'), ('fast', url + '/good')], self.path, expected, size=len(payload),
                             env=self.env, network=plan, category='image-models', stall_seconds=5, keep_partial=True)
            seconds = time.monotonic() - started
        self.assertEqual(self.path.read_bytes(), payload)
        self.assertLess(seconds, 8)  # the slow source alone needs ~13 s
        self.assertTrue(any(e.get('reason') == 'faster-source' for e in events))
        resumed = [r for r in httpd.requests if r[0].startswith('/good') and r[1].get('Range', 'bytes=0-') != 'bytes=0-']
        self.assertTrue(resumed)

    def test_comparable_sources_do_not_switch(self):
        payload = b'PK\x03\x04' + os.urandom(3 * 2**20)
        events = []
        with server() as (httpd, url), patch.object(network, 'SWITCH_AFTER_SECONDS', .3), \
                patch.object(network, 'SWITCH_MIN_REMAINING_SECONDS', 1), patch.object(network, 'SWITCH_MIN_SAVING_SECONDS', 1):
            httpd.payload = payload
            network.download([('first', url + '/good'), ('second', url + '/good2')], self.path,
                             hashlib.sha256(payload).hexdigest(), size=len(payload), env=self.env,
                             network={'timeout_seconds': 2, 'event_callback': events.append}, category='image-models')
        self.assertFalse(any(e.get('reason') == 'faster-source' for e in events))

    def test_body_speed_ranks_fast_delayed_source_above_slow_immediate_source(self):
        with server() as (httpd, url):
            httpd.payload = b'\x00' * 32 + b'x' * (8 * 2**20 - 32)
            # The old 256 KiB/whole-request calculation reverses the ranking.
            fast_data, fast_total = network.sample(url+'/slow', 4, env=self.env)
            slow_data, slow_total = network.sample(url+'/drip', 4, env=self.env)
            self.assertLess(len(fast_data)/fast_total, len(slow_data)/slow_total)
            prefix, fast = network.speed_sample(url+'/slow', 4, limit=8*2**20, duration=.6, env=self.env)
            _, slow = network.speed_sample(url+'/drip', 4, limit=8*2**20, duration=.6, env=self.env)
        self.assertLessEqual(len(prefix), 64*1024)
        self.assertGreater(fast['startup_seconds'], 1.5)
        self.assertTrue(fast['speed_measured'])
        self.assertTrue(slow['speed_measured'])
        self.assertGreater(fast['bytes_per_second'], 4*slow['bytes_per_second'])
        self.assertEqual(fast['bytes'], 8*2**20)
        self.assertEqual(slow['stop_reason'], 'time-limit')
        self.assertLess(slow['transfer_seconds'], 1.5)
        self.assertLess(slow['bytes'], 8*2**20)

    def test_speed_probe_distinguishes_tiny_sample_disconnect_and_startup_timeout(self):
        with server() as (httpd, url):
            _, small = network.speed_sample(url+'/small', .2, duration=.2, env=self.env)
            self.assertFalse(small['speed_measured'])
            self.assertIsNone(small['bytes_per_second'])
            with self.assertRaisesRegex(RuntimeError, 'curl 18'):
                network.speed_sample(url+'/drop', .2, duration=.2, env=self.env)
            tick = time.monotonic()
            with self.assertRaises(RuntimeError):
                network.speed_sample(url+'/slow', .2, duration=.2, env=self.env)
            self.assertLess(time.monotonic()-tick, 1.5)

    def test_exhausted_sources_are_bounded_and_valid_files_are_never_overwritten(self):
        with server() as (httpd, url):
            with self.assertRaises(RuntimeError):
                self.download([('missing', url + '/missing')])
            self.assertEqual(len(httpd.requests), 2)
        self.path.write_bytes(b'user-owned')
        with patch.object(network, 'curl_command', side_effect=AssertionError('must not download')):
            with self.assertRaises(ValueError):
                self.download([('good', 'https://unused')])
        self.assertEqual(self.path.read_bytes(), b'user-owned')

    def test_http_proxy_is_used_for_every_source_and_secrets_are_not_logged(self):
        with server() as (httpd, url):
            env = dict(self.env, HTTP_PROXY=url.replace('http://', 'http://user:secret@'), NO_PROXY='')
            self.download([('via-proxy', 'http://does-not-resolve.invalid/asset')], env=env)
            self.assertEqual(httpd.requests[0][0], 'http://does-not-resolve.invalid/asset')
            self.assertIn('Proxy-Authorization', httpd.requests[0][1])
            self.assertEqual(self.path.read_bytes(), PAYLOAD)
            self.assertNotIn('secret', self.silence._new_target.getvalue())
        normalized = network.proxy_environment({'ALL_PROXY': 'socks5h://localhost:1080', 'NO_PROXY': 'localhost'})
        self.assertEqual(normalized['all_proxy'], 'socks5h://localhost:1080')
        self.assertEqual(normalized['no_proxy'], 'localhost')

    def test_authorization_is_not_forwarded_to_a_redirected_host(self):
        with server() as (httpd, url):
            self.download([('official', url + '/redirect-other')], headers_for=lambda _: ['Authorization: Bearer private'])
            self.assertEqual(httpd.requests[0][1]['Authorization'], 'Bearer private')
            self.assertNotIn('Authorization', httpd.requests[1][1])

    def test_optional_token_is_only_used_by_official_hf_model_probes(self):
        package = Path(network.__file__).parent
        spec = json.loads((package/'dependencies.json').read_text())
        versions = json.loads((package/'bootstrap_versions.json').read_text())
        env = dict(HF_TOKEN='hf_SessionOnly123', HF_ENDPOINT='https://custom.example')
        for measure_speed in (False, True):
            result = (b'\x00'*32, {'seconds': .1}) if measure_speed else (b'\x00'*32, .1)
            with patch.object(network, 'speed_sample' if measure_speed else 'sample', return_value=result) as sample:
                for source in ('official', 'hf-mirror', 'modelscope', 'user'):
                    network.probe('vdn-models', source, spec, versions, 3, env, measure_speed=measure_speed)
                    headers = sample.call_args.kwargs.get('headers', ())
                    self.assertEqual(headers, ('Authorization: Bearer hf_SessionOnly123',) if source == 'official' else ())
        with server() as (httpd, url):
            # Keep Windows' SystemRoot/Winsock environment, as real probes do.
            # The fixture still disables proxies and exercises a different host.
            for sample in (network.sample, network.speed_sample):
                httpd.requests.clear()
                sample(url+'/redirect-other', env=self.env, headers=('Authorization: Bearer hf_SessionOnly123',))
                self.assertEqual(httpd.requests[0][1]['Authorization'], 'Bearer hf_SessionOnly123')
                self.assertNotIn('Authorization', httpd.requests[1][1])

    def test_actual_probe_speed_wins_without_location_lookup(self):
        package = Path(network.__file__).parent
        spec = json.loads((package / 'dependencies.json').read_text())
        versions = json.loads((package / 'bootstrap_versions.json').read_text())
        calls = []
        def probe(family, name, spec, versions, timeout, env, **kwargs):
            calls.append((family, name))
            if env.get('NO_PROXY') == '*':
                self.assertNotIn('https_proxy', env)
            else:
                self.assertEqual(env['https_proxy'], 'http://user:secret@proxy:8080')
            speed = 10 if name == 'official' else 1
            return {'id': name, 'ok': True, 'bytes_per_second': speed, 'seconds': 1 / speed}
        with patch.object(network, 'probe', side_effect=probe):
            result = network.plan(spec, versions, env={'HTTPS_PROXY': 'http://user:secret@proxy:8080'})
            self.assertTrue(all(rows[0]['id'] == 'official' for rows in result['sources'].values()))
            self.assertNotIn('secret', json.dumps(result))
            calls.clear()
            network.plan(spec, versions, mode='official', env={'HTTPS_PROXY': 'http://user:secret@proxy:8080'})
            self.assertTrue(all(name == 'official' for _, name in calls))

    def test_scoring_accounts_for_first_byte_speed_and_stalls_without_locale_bias(self):
        package = Path(network.__file__).parent
        spec = json.loads((package/'dependencies.json').read_text())
        versions = json.loads((package/'bootstrap_versions.json').read_text())
        observations = {
            'official': dict(ok=True, bytes_per_second=4*2**20, ttfb_seconds=.1),
            'hf-mirror': dict(ok=True, bytes_per_second=20*2**20, ttfb_seconds=1.),
            'modelscope': dict(ok=True, bytes_per_second=30*2**20, ttfb_seconds=.1, body_stalled=True),
        }
        def measured(family, name, *args, **kwargs):
            return dict(id=name, **observations[name])
        for locale in ('zh_CN.UTF-8', 'en_US.UTF-8'):
            with patch.object(network, 'probe', side_effect=measured), \
                    patch.object(network, 'sample', side_effect=AssertionError('No location lookup')):
                result = network.plan(spec, versions, model_only=True, env={'LANG':locale})
            self.assertEqual(network.ordered(result, 'edge-models'), ['hf-mirror','modelscope','official'])
            self.assertNotIn('region', result)
            self.assertNotIn('country', json.dumps(result))
            self.assertGreater(result['sources']['edge-models'][0]['score'], result['sources']['edge-models'][1]['score'])

    def test_speed_test_runs_in_parallel_and_ranks_real_measurements(self):
        package = Path(network.__file__).parent
        spec = json.loads((package/'dependencies.json').read_text())
        versions = json.loads((package/'bootstrap_versions.json').read_text())
        lock = threading.Lock()
        active, peak = [0], [0]
        progress = []
        def probe(family, name, *args, **kwargs):
            self.assertTrue(kwargs['measure_speed'])
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(.01)
            with lock:
                active[0] -= 1
            speed = 100 if name == 'official' else 10 if name == 'modelscope' else None
            return dict(id=name, ok=True, bytes_per_second=speed, speed_measured=speed is not None)
        with patch.object(network, 'probe', side_effect=probe):
            result = network.plan(spec, versions, env={}, model_only=True, measure_speed=True, progress=progress.append)
        self.assertGreater(peak[0], 1)
        self.assertLessEqual(peak[0], 8)
        self.assertNotIn('region', result)
        self.assertTrue(all(rows[0]['id'] == 'official' for rows in result['sources'].values()))
        self.assertEqual(progress[0]['done'], 0)
        self.assertEqual(progress[-1]['done'], progress[-1]['total'])
        self.assertEqual(progress[-1]['done'], sum(map(len, result['sources'].values())))

    def test_modelscope_uses_its_own_pin_and_rejects_unknown_revisions(self):
        package = Path(network.__file__).parent
        spec = json.loads((package / 'dependencies.json').read_text())
        rows = json.loads((package / 'model_files.json').read_text())
        plan = {'sources': {'vdn-models': [{'id': 'modelscope'}, {'id': 'hf-mirror'}, {'id': 'official'}],
                            'encoder-models': [{'id': 'modelscope'}, {'id': 'hf-mirror'}, {'id': 'official'}],
                            'models': [{'id': 'hf-mirror'}, {'id': 'official'}]}}
        vdn = next(r for r in rows if r['file'].endswith('default/adapter_config.json'))
        encoder = next(r for r in rows if r['repo'] == spec['models']['encoder_repo'])
        candidates = network.model_urls(plan, vdn, spec=spec)
        parts = urlsplit(candidates[0][1])
        self.assertEqual(parts.netloc, 'www.modelscope.cn')
        self.assertEqual(parts.path, '/api/v1/models/OpenVDN/vdn-minimax-h3/repo')
        self.assertEqual(parse_qs(parts.query), {'Revision': [spec['models']['vdn_modelscope']['revision']], 'FilePath': [vdn['file']]})
        self.assertNotEqual(spec['models']['vdn_modelscope']['revision'], vdn['revision'])
        self.assertIn('/resolve/' + vdn['revision'] + '/', candidates[1][1])
        self.assertEqual(network.model_family(encoder, spec), 'encoder-models')
        self.assertIn('modelscope', [name for name, _ in network.model_urls(plan, encoder, spec=spec)])
        for row in (dict(vdn, revision='different-revision'), dict(vdn, repo='another/repo')):
            self.assertEqual(network.model_family(row, spec), 'models')
            self.assertNotIn('modelscope', [name for name, _ in network.model_urls(plan, row, spec=spec)])
            with self.assertRaises(ValueError):
                network.model_url(row, 'modelscope', spec=spec)
        changed = json.loads(json.dumps(spec))
        changed['models']['vdn_revision'] = 'different-revision'
        self.assertEqual(network.model_family(dict(vdn, revision='different-revision'), changed), 'models')
        self.assertEqual([name for name, _ in network.model_urls(dict(plan, mode='official'), vdn)], ['official'])
        self.assertEqual([name for name, _ in network.model_urls({'sources': {'models': plan['sources']['models']}}, vdn)], ['hf-mirror', 'official'])
        self.assertEqual(network.model_url(vdn, 'user', {'HF_ENDPOINT': 'https://custom.invalid'}).split('/')[2], 'custom.invalid')

    def test_encoder_modelscope_mapping_is_exact_revision_and_file_with_ordered_sources(self):
        from freevideo_engine.download_settings import FAMILIES
        spec = json.loads((Path(network.__file__).parent / 'dependencies.json').read_text())
        settings = spec['models']
        row = next(r for r in json.loads((Path(network.__file__).parent / 'model_files.json').read_text())
                   if r['repo'] == settings['encoder_repo'])
        plan = {'sources': {'encoder-models': [{'id': 'modelscope'}, {'id': 'hf-mirror'}, {'id': 'official'}]}}
        mirror = network.modelscope_mapping(row, spec)
        self.assertEqual(mirror['family'], 'encoder-models')
        self.assertEqual(network.model_family(row, spec), 'encoder-models')
        self.assertIn('encoder-models', FAMILIES)
        self.assertEqual(network.ordered(plan, 'encoder-models'), ['modelscope', 'hf-mirror', 'official'])
        url = network.model_url(row, 'modelscope', spec=spec)
        parts = urlsplit(url)
        self.assertEqual(parts.netloc, 'www.modelscope.cn')
        self.assertEqual(parts.path, '/api/v1/models/' + mirror['repo'] + '/repo')
        self.assertEqual(parse_qs(parts.query), {'Revision': [mirror['revision']], 'FilePath': [mirror['file']]})
        sample = (80).to_bytes(8, 'little') + b'x' * 80
        with patch.object(network, 'sample', return_value=(sample, 1.)) as measured:
            result = network.probe('encoder-models', 'modelscope', spec, {}, 5, {})
        self.assertTrue(result['ok'])
        probe_query = parse_qs(urlsplit(measured.call_args.args[0]).query)
        self.assertEqual(probe_query, {'Revision': [mirror['revision']], 'FilePath': [mirror['probe_file']]})
        for invalid in (dict(row, revision='0' * 40), dict(row, file='other.safetensors'),
                        dict(row, repo='other/repo')):
            with self.assertRaisesRegex(ValueError, 'verified ModelScope'):
                network.model_url(invalid, 'modelscope', spec=spec)

    def test_encoder_modelscope_hash_failure_falls_back_to_hugging_face(self):
        spec = json.loads((Path(network.__file__).parent / 'dependencies.json').read_text())
        settings = spec['models']
        row = next(r for r in json.loads((Path(network.__file__).parent / 'model_files.json').read_text())
                   if r['repo'] == settings['encoder_repo'])
        plan = {'sources': {'encoder-models': [{'id': 'modelscope'}, {'id': 'official'}]}}
        expected = hashlib.sha256(PAYLOAD).hexdigest()
        with server() as (httpd, url), patch.dict(network.SOURCES['encoder-models'], modelscope=url + '/wrong-hash'), \
             patch.dict(network.SOURCES['models'], official=url + '/good'), patch.object(network, 'RETRY_DELAYS', (0, 0)):
            candidates = network.model_urls(plan, row, spec=spec)
            self.assertEqual([name for name, _ in candidates], ['modelscope', 'official'])
            self.assertEqual(network.model_family(row, spec), 'encoder-models')
            target = Path(self.temp.name) / 'encoder.safetensors'
            network.download(candidates, target, expected, size=len(PAYLOAD), network=plan,
                             category=network.model_family(row, spec), env=bare_env())
        self.assertEqual(target.read_bytes(), PAYLOAD)
        self.assertEqual(len(httpd.requests), 2)
        self.assertIn('/wrong-hash', httpd.requests[0][0])
        self.assertTrue(httpd.requests[1][0].startswith('/good'))

    def test_latent_upscaler_has_a_verified_modelscope_source_after_hugging_face_fails(self):
        package = Path(network.__file__).parent
        spec = json.loads((package / 'dependencies.json').read_text())
        row = next(r for r in json.loads((package / 'model_files.json').read_text()) if r.get('role') == 'latent_upscaler')
        mirror = network.modelscope_mapping(row, spec)
        self.assertEqual(mirror['family'], 'encoder-models')
        self.assertEqual(mirror['repo'], row['repo'])
        self.assertEqual(mirror['revision'], 'b04d484cfcd97fa0cea9887f922fd6196564b54d')
        self.assertEqual(network.model_family(row, spec), 'encoder-models')
        plan = {'sources': {'encoder-models': [{'id': 'hf-mirror'}, {'id': 'official'}, {'id': 'modelscope'}]}}
        self.assertEqual([name for name, _ in network.model_urls(plan, row, spec=spec)], ['hf-mirror', 'official', 'modelscope'])
        parts = urlsplit(network.model_url(row, 'modelscope', spec=spec))
        self.assertEqual(parts.path, '/api/v1/models/' + row['repo'] + '/repo')
        self.assertEqual(parse_qs(parts.query), {'Revision': [mirror['revision']], 'FilePath': [row['file']]})
        # A plan made before ModelScope support, an official-only choice, another revision or file: Hugging Face only.
        self.assertEqual([name for name, _ in network.model_urls({'sources': {'models': [{'id': 'official'}]}}, row, spec=spec)], ['official'])
        self.assertEqual([name for name, _ in network.model_urls(dict(plan, mode='official'), row, spec=spec)], ['official'])
        for invalid in (dict(row, revision='0' * 40), dict(row, file='other.safetensors')):
            self.assertIsNone(network.modelscope_mapping(invalid, spec))
            with self.assertRaisesRegex(ValueError, 'verified ModelScope'):
                network.model_url(invalid, 'modelscope', spec=spec)

    def test_latent_upscaler_falls_back_to_modelscope_and_rejects_a_wrong_hash(self):
        package = Path(network.__file__).parent
        spec = json.loads((package / 'dependencies.json').read_text())
        row = next(r for r in json.loads((package / 'model_files.json').read_text()) if r.get('role') == 'latent_upscaler')
        plan = {'sources': {'encoder-models': [{'id': 'official'}, {'id': 'modelscope'}]}}
        expected = hashlib.sha256(PAYLOAD).hexdigest()
        for ordinal, (second, wrong) in enumerate((('/good', False), ('/wrong-hash', True))):
            with server() as (httpd, url), patch.dict(network.SOURCES['models'], official=url + '/missing'), \
                 patch.dict(network.SOURCES['encoder-models'], modelscope=url + second), patch.object(network, 'RETRY_DELAYS', (0, 0)):
                candidates = network.model_urls(plan, row, spec=spec)
                target = Path(self.temp.name) / ('upscaler%d.safetensors' % ordinal)
                call = lambda: network.download(candidates, target, expected, size=len(PAYLOAD), network=plan,
                                                category=network.model_family(row, spec), env=bare_env())
                if wrong:
                    with self.assertRaises(Exception):
                        call()
                    self.assertFalse(target.exists())
                else:
                    call()
                    self.assertEqual(target.read_bytes(), PAYLOAD)
                    self.assertIn('/missing', httpd.requests[0][0])

    def test_modelscope_probe_reads_the_pinned_vdn_weight_through_the_proxy(self):
        package = Path(network.__file__).parent
        spec = json.loads((package / 'dependencies.json').read_text())
        versions = json.loads((package / 'bootstrap_versions.json').read_text())
        data = (80).to_bytes(8, 'little') + b' ' * 80
        env = {'HTTPS_PROXY': 'http://proxy:8080'}
        with patch.object(network, 'sample', return_value=(data, 1.)) as sample:
            result = network.probe('vdn-models', 'modelscope', spec, versions, 5, env)
            self.assertTrue(result['ok'])
            self.assertEqual(sample.call_args.kwargs['env'], env)
            query = parse_qs(urlsplit(sample.call_args.args[0]).query)
            self.assertEqual(query['FilePath'], [spec['models']['vdn_modelscope']['probe_file']])
            self.assertEqual(query['Revision'], [spec['models']['vdn_modelscope']['revision']])
        with patch.object(network, 'sample', return_value=(b'<html>not weights</html>', 1.)):
            self.assertFalse(network.probe('vdn-models', 'modelscope', spec, versions, 5, env)['ok'])

    def test_modelscope_failure_resumes_on_hf_without_a_token_leak_or_encoder_reranking(self):
        from freevideo_engine.provision import model_headers
        settings = network.model_spec()
        row = {'repo': settings['vdn_repo'], 'revision': settings['vdn_revision'], 'file': 'fixture.safetensors'}
        plan = {'sources': {'vdn-models': [{'id': 'modelscope'}, {'id': 'official'}],
                            'models': [{'id': 'hf-mirror'}, {'id': 'official'}]}}
        with server() as (httpd, url), patch.dict(network.SOURCES['vdn-models'], modelscope=url + '/drop'), \
             patch.dict(network.SOURCES['models'], official=url + '/good'), \
             patch.object(network, 'RETRY_DELAYS', (0, 0)), \
             patch.dict('sys.modules', {'huggingface_hub': types.SimpleNamespace(get_token=lambda: 'hf_private')}):
            network.download(network.model_urls(plan, row), self.path, hashlib.sha256(PAYLOAD).hexdigest(),
                size=len(PAYLOAD), env=self.env, network=plan, category=network.model_family(row), headers_for=model_headers)
        self.assertEqual(self.path.read_bytes(), PAYLOAD)
        self.assertEqual(len(httpd.requests), 2)
        self.assertIn('/api/v1/models/', httpd.requests[0][0])
        self.assertNotIn('Authorization', httpd.requests[0][1])
        self.assertTrue(all('Authorization' not in h for _, h in httpd.requests[:-1]))
        self.assertEqual(httpd.requests[-1][1]['Authorization'], 'Bearer hf_private')
        self.assertEqual(httpd.requests[-1][1]['Range'], 'bytes=4096-')
        self.assertEqual(network.ordered(plan, 'vdn-models'), ['official', 'modelscope'])
        self.assertEqual(network.ordered(plan, 'models'), ['hf-mirror', 'official'])

    def test_package_retry_keeps_cuda_index_and_does_not_mask_build_errors(self):
        plan = {'sources': {'torch-cu130-2.13.0': [{'id': 'nju'}, {'id': 'official'}]}}
        calls = []
        def run(env, name):
            calls.append((name, env))
            if name == 'nju':
                raise RuntimeError('No solution found: pinned wheel unavailable')
            return 'installed'
        original = {'HTTPS_PROXY': 'http://proxy:8080'}
        self.assertEqual(network.package_command(plan, 'torch-cu130-2.13.0', run, original), 'installed')
        self.assertEqual(len(calls), 2)
        self.assertEqual(network.ordered(plan, 'torch-cu130-2.13.0')[0], 'official')
        self.assertTrue(all(env['UV_DEFAULT_INDEX'].endswith('/cu130') and env['https_proxy'] == original['HTTPS_PROXY'] for _, env in calls))
        self.assertTrue(all(env['FREEVIDEO_PACKAGE_SOURCE'] == name for name, env in calls))
        self.assertTrue(all(env['FREEVIDEO_PACKAGE_ROUTE'] == 'inherited' for _, env in calls))
        self.assertEqual(original, {'HTTPS_PROXY': 'http://proxy:8080'})
        with self.assertRaisesRegex(RuntimeError, 'compiler'), patch.object(network, 'event'):
            network.package_command(plan, 'torch-cu130-2.13.0', lambda *_: (_ for _ in ()).throw(RuntimeError('compiler failed')))

    def test_package_failure_keeps_each_source_route_and_redacts_credentials(self):
        plan = {'sources': {'pypi': [{'id': 'official'}, {'id': 'tuna'}]}}
        events = []

        def run(environment, name):
            raise RuntimeError('download timed out at C:\\Users\\Alice\\FreeVideo\\cache.whl\n'
                               'HF_TOKEN=hf_private_value; proxy=https://user:password@example.test/simple')

        with patch.object(network, 'event', side_effect=lambda _network, **row: events.append(row)):
            with self.assertRaises(network.PackageSourcesError) as caught:
                network.package_command(plan, 'pypi', run)
        error = caught.exception
        self.assertEqual(len(error.attempts), 4)
        self.assertEqual([row['retry_mode'] for row in error.attempts], ['fast', 'fast', 'patient', 'patient'])
        self.assertEqual({row['source'] for row in error.attempts}, {'official', 'tuna'})
        encoded = json.dumps(error.attempts)
        self.assertNotIn('hf_private_value', encoded)
        self.assertNotIn('user:password', encoded)
        self.assertNotIn('C:\\Users\\Alice', encoded)
        self.assertIn('<PATH>/cache.whl', encoded)
        failed = [row for row in events if row['action'] == 'package-failed']
        self.assertEqual(len(failed), 4)
        self.assertTrue(all(row['detail'] for row in failed))

    def test_automatic_model_mirror_never_gets_hub_token(self):
        from freevideo_engine.provision import model_headers
        with patch.dict('sys.modules', {'huggingface_hub': types.SimpleNamespace(get_token=lambda: 'hf_private') }):
            self.assertEqual(model_headers('hf-mirror'), [])
            self.assertEqual(model_headers('modelscope'), [])
            self.assertEqual(model_headers('official'), ['Authorization: Bearer hf_private'])
            self.assertEqual(model_headers('user'), ['Authorization: Bearer hf_private'])

    def test_pinned_source_package_install_emits_serializable_completion_receipt(self):
        from freevideo_engine import install
        root = self.path.parent / 'vdn'
        with patch.object(install.network, 'clone'), patch.object(install, 'prepare_diffusers', return_value=root / 'diffusers'), \
             patch.object(install.subprocess, 'check_output', side_effect=['pinned\n', '']), \
             patch.object(install.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, stdout='installed')) as command, \
             patch.object(install.importlib.util, 'find_spec', return_value=True), \
             patch.object(install.network, 'installed_plan', return_value={}), \
             patch.dict(os.environ, {'FREEVIDEO_UV': '/fixture/uv'}):
            # Match the pinned head while keeping this test entirely local.
            spec = json.loads(Path(install.__file__).with_name('dependencies.json').read_text())
            with patch.object(install.subprocess, 'check_output', side_effect=[spec['vdn']['commit'], '']):
                install.install(root, packages=True)
            self.assertEqual(command.call_args.args[0][:2], ['/fixture/uv', 'pip'])
        receipt = json.loads(self.silence._new_target.getvalue().splitlines()[-1])
        self.assertIs(receipt['packages_installed'], True)

    def test_diffusers_comes_from_its_wheel_with_uv_and_with_pip(self):
        from freevideo_engine import install, prebuilt_wheels
        root = self.path.parent / 'vdn'
        spec = json.loads(Path(install.__file__).with_name('dependencies.json').read_text())
        for uv in (True, False):
            with self.subTest(uv=uv), patch.object(install.network, 'clone'), \
                 patch.object(install, 'prepare_diffusers', return_value=root / 'diffusers'), \
                 patch.object(install, 'data_root', return_value=self.path.parent), \
                 patch.object(install.subprocess, 'check_output', side_effect=[spec['vdn']['commit'], '']), \
                 patch.object(install.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, stdout='installed')) as command, \
                 patch.object(install.importlib.util, 'find_spec', return_value=True), patch.dict(os.environ, {'FREEVIDEO_UV': '/fixture/uv'}):
                if not uv:
                    os.environ.pop('FREEVIDEO_UV')
                install.install(root, packages=True)
                words = [str(part) for part in command.call_args.args[0]]
                wheel = prebuilt_wheels.diffusers(self.path.parent, uv=uv)
                self.assertEqual(words[-len(wheel):], wheel)
                self.assertNotIn('-e', words)
                self.assertNotIn(str(root / 'diffusers'), words)

    def test_user_sources_remain_ephemeral_and_curl_configuration_rejects_newlines(self):
        env = {'PIP_INDEX_URL': 'https://user:secret@example.test/simple'}
        self.assertEqual(network.source_url('pypi', 'user', env), env['PIP_INDEX_URL'])
        self.assertNotIn('secret', json.dumps({'id': 'user'}))
        with self.assertRaises(ValueError):
            network.curl_config('https://example.test/\ninsecure')


class TorchMirrorTests(unittest.TestCase):
    """The Nanjing mirror lacks metadata files it announces for the NVIDIA packages of Linux: PyPI is asked first for them."""
    FAMILY = 'torch-cu130-2.13.0'

    def environment(self, name='nju', pypi=('tuna', 'official'), inherited=(), *, on_windows=False, family=FAMILY):
        plan = {'sources': {family: [{'id': name}], 'pypi': [{'id': source} for source in pypi]}}
        with patch.object(network, 'windows', return_value=on_windows):
            return network.package_environment(plan, family, name, dict(inherited))

    def test_the_other_packages_come_from_the_pypi_index_that_answers_best(self):
        for first, other in (('tuna', 'official'), ('official', 'tuna')):
            with self.subTest(first=first):
                env = self.environment(pypi=(first, other), inherited={'UV_EXTRA_INDEX_URL': 'https://other.invalid'})
                self.assertEqual(env['UV_DEFAULT_INDEX'], 'https://mirrors.nju.edu.cn/pytorch/whl/cu130')
                self.assertEqual(env['UV_INDEX'], network.SOURCES['pypi'][first])
                self.assertEqual(env['UV_INDEX_STRATEGY'], 'unsafe-best-match')
                self.assertNotIn('UV_EXTRA_INDEX_URL', env)

    def test_the_persons_own_index_is_used_while_it_is_set(self):
        own = {'UV_DEFAULT_INDEX': 'https://packages.example.invalid/simple/'}
        env = self.environment(pypi=('user', 'tuna'), inherited=own)
        self.assertEqual(env['UV_INDEX'], 'https://packages.example.invalid/simple')
        self.assertEqual(env['UV_DEFAULT_INDEX'], 'https://mirrors.nju.edu.cn/pytorch/whl/cu130')
        self.assertEqual(self.environment(pypi=('user', 'tuna'))['UV_INDEX'], network.SOURCES['pypi']['tuna'])

    def test_the_other_sources_and_windows_keep_one_index(self):
        inherited = {'UV_INDEX': 'https://other.invalid'}
        rows = [self.environment(name, inherited=inherited) for name in ('official', 'sjtu')]
        rows += [self.environment(inherited=inherited, on_windows=True), self.environment('tuna', inherited=inherited, family='pypi')]
        for env in rows:
            self.assertNotIn('UV_INDEX', env)
            self.assertNotIn('UV_INDEX_STRATEGY', env)

    def test_the_constraints_name_the_cuda_build_of_every_pytorch_package(self):
        # With two indexes only the label keeps PyPI's build of the same version out.
        from freevideo_engine.environments import ENVIRONMENTS, constraints_file
        for system, names in (('Linux', ENVIRONMENTS), ('Windows', ('unified',))):
            for name in names:
                pins = constraints_file(name, system).read_text(encoding='utf-8').split()
                for package in ENVIRONMENTS[name]['torch']:
                    with self.subTest(system=system, environment=name, package=package):
                        self.assertIn(package + '+' + ENVIRONMENTS[name]['cuda'], pins)


class DownloadLeaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'table.safetensors'
        import multiprocessing
        self.context = multiprocessing.get_context('spawn')

    def test_two_processes_fetching_the_same_file_at_once_fetch_it_once_and_both_succeed(self):
        # Two GPUs of one installation sampling the same new schedule both fetch its table: they wrote one .partial
        # between them, so one renamed it away under the other (FileNotFoundError) or found it published already.
        with server() as (httpd, url):
            start, results = self.context.Barrier(2), self.context.Queue()
            workers = [self.context.Process(target=_fetch_same_file, args=(url, str(self.path), start, results))
                       for _ in range(2)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(120)
            outcomes = sorted(results.get(timeout=5) for _ in workers)
            fetched = [row for row in httpd.requests if str(row[0]).startswith('/drip')]
        self.assertEqual(outcomes, ['ok', 'ok'])
        self.assertEqual(self.path.read_bytes(), PAYLOAD)
        self.assertEqual(len(fetched), 1)
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), [self.path.name])

    def test_a_killed_holder_releases_the_lease_and_its_lock_file_does_not_block_the_next(self):
        held, release = self.context.Event(), self.context.Event()
        holder = self.context.Process(target=_hold_download_lease, args=(str(self.path), held, release))
        holder.start()
        self.assertTrue(held.wait(60))
        lock = self.path.parent / ('.' + self.path.name + '.download-lock')
        self.assertTrue(lock.is_file())
        waits = []

        def check():
            waits.append(1)
            if len(waits) == 3:
                holder.kill()  # the holder dies without releasing anything
            if len(waits) > 200:
                raise AssertionError('the lease of a killed holder was not released')

        with patch.object(network, 'DOWNLOAD_LEASE_POLL_SECONDS', .05), contextlib.redirect_stdout(io.StringIO()):
            started = time.monotonic()
            with network.download_lease(self.path, {'resource_check': check}):
                taken = time.monotonic() - started
        holder.join(30)
        self.assertGreaterEqual(len(waits), 3)
        self.assertLess(taken, 15)
        self.assertFalse(lock.exists())  # the killed holder's file was taken over and removed with the lease
        with network.download_lease(self.path):
            self.assertTrue(lock.is_file())
        self.assertFalse(lock.exists())

    def left_curl(self):
        """(its pid, the environment, the folder of the stand-in) once an installer was killed in the middle of a download."""
        import signal
        folder = Path(self.temp.name) / 'bin'
        folder.mkdir()
        (folder / 'curl').write_text(SLOW_CURL % (sys.executable, len(PAYLOAD)))
        (folder / 'curl').chmod(0o755)
        env = dict(_quiet_env(), PATH=str(folder) + os.pathsep + os.environ.get('PATH', ''))
        installer = self.context.Process(target=_fetch_alone, args=('https://127.0.0.1:9/x', str(self.path), env))
        installer.start()
        partial, until = self.path.with_name(self.path.name + '.partial'), time.monotonic() + 60
        while time.monotonic() < until and not (partial.exists() and partial.stat().st_size > 20000):
            time.sleep(.02)
        installer.kill()
        installer.join(30)
        pid = int(next(folder.glob('ran-*')).name.split('-')[1])

        def end():
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        self.addCleanup(end)
        return pid, env, folder

    @unittest.skipIf(os.name == 'nt', 'the stand-in for curl is a script')
    def test_what_a_killed_installer_left_writing_is_ended_and_its_bytes_are_gone_on_from(self):
        from freevideo_engine import processes
        pid, env, folder = self.left_curl()
        created = processes.started_at(pid, shared=True)
        self.assertTrue(processes.still_runs(pid, created))
        (folder / 'fast').touch()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            network.download([('only', 'https://127.0.0.1:9/x')], self.path, hashlib.sha256(PAYLOAD).hexdigest(), size=len(PAYLOAD),
                             env=env, network={'timeout_seconds': 5}, stall_seconds=60)
        self.assertFalse(processes.still_runs(pid, created))
        self.assertIn('ended-left-download', out.getvalue())
        self.assertEqual(self.path.read_bytes(), PAYLOAD)
        self.assertEqual(sorted(each.name for each in self.path.parent.iterdir()), ['bin', self.path.name])      # none too long
        ran = [int(each.name.split('-')[3]) for each in folder.glob('ran-*')]
        self.assertEqual(len(ran), 2)
        self.assertGreater(max(ran), 20000)         # from where the other one was

    def test_only_what_was_noted_here_for_one_that_is_gone_is_ended(self):
        from freevideo_engine import processes
        there = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        self.addCleanup(there.wait)
        self.addCleanup(there.kill)
        gone = subprocess.Popen([sys.executable, '-c', ''])
        gone.wait()
        lock = self.path.parent / ('.' + self.path.name + '.download-lock')
        writer = dict(pid=there.pid, created=processes.started_at(there.pid, shared=True))
        said = dict(computer=network._this_computer(), writer=writer, owner=dict(pid=gone.pid, created=1))
        self.assertFalse(network.end_writer(self.path))            # no lease
        for name, value in dict(
                nothing=b'', one=b'\0', text=b'\0what', number=b'\x003', other=json.dumps([1]).encode(),
                elsewhere=dict(said, computer='0' * 16), later=dict(said, writer=dict(writer, created=1)),
                unread=dict(said, writer=dict(writer, created=None)), words=dict(said, writer=dict(writer, pid='1')),
                held=dict(said, owner=dict(pid=os.getpid(), created=processes.started_at(os.getpid(), shared=True)))).items():
            with self.subTest(name):
                lock.write_bytes(value if isinstance(value, bytes) else b'\0' + json.dumps(value).encode())
                self.assertFalse(network.end_writer(self.path))
                self.assertIsNone(there.poll())
        lock.write_bytes(b'\0' + json.dumps(said).encode())
        self.assertTrue(network.end_writer(self.path))
        self.assertIsNotNone(there.wait(10))
        self.assertFalse(network.end_writer(self.path))            # it is gone already

    def test_the_writer_is_noted_in_the_lease_while_it_is_held_and_nowhere_without_one(self):
        network.note_writer(self.path, os.getpid())
        self.assertEqual(list(self.path.parent.iterdir()), [])
        lock = self.path.parent / ('.' + self.path.name + '.download-lock')
        with network.download_lease(self.path):
            for pid in (2**22 + 12345, os.getpid()):        # the first is longer
                network.note_writer(self.path, pid)
            with lock.open('rb', buffering=0) as stream:
                stream.seek(1)          # the first byte is the lock itself on Windows
                said = json.loads(stream.read(4096).partition(b'\n')[0])
            self.assertEqual((said['writer']['pid'], said['owner']['pid'], said['writer']), (os.getpid(), os.getpid(), said['owner']))
            self.assertIsNotNone(said['owner']['created'])
            self.assertFalse(network.end_writer(self.path))
        self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_a_disk_whose_file_numbers_never_compare_takes_the_lease_after_three_tries(self):
        # stat and fstat can disagree on a file's number (SMB mounted with noserverino, some FUSE); NFS also leaves a
        # renamed, still linked file. Up to three tries, each one cancellable, then the lock taken is the one there is.
        checks = []
        with patch('os.path.samestat', return_value=False), patch.object(network, 'windows', return_value=False), \
                patch.object(network, 'DOWNLOAD_LEASE_POLL_SECONDS', .05):
            with contextlib.redirect_stdout(io.StringIO()), network.download_lease(self.path, {'resource_check': lambda: checks.append(1)}):
                entered = True
        self.assertTrue(entered)
        self.assertEqual(len(checks), 2)

    def test_on_windows_file_numbers_that_do_not_compare_take_the_lease_at_once(self):
        checks = []
        with patch('os.path.samestat', return_value=False), patch.object(network, 'windows', return_value=True), \
                patch.object(network, 'DOWNLOAD_LEASE_POLL_SECONDS', .05):
            with contextlib.redirect_stdout(io.StringIO()), network.download_lease(self.path, {'resource_check': lambda: checks.append(1)}):
                entered = True
        self.assertTrue(entered)
        self.assertEqual(checks, [])

    def test_many_processes_taking_the_lease_in_quick_turns_never_hold_it_together(self):
        # Each holder removes the lock file as it lets go; a waiter that locked the removed file must take the new one,
        # never count itself the holder beside whoever holds the new one.
        for count in (2, 4, 8):
            with self.subTest(processes=count):
                inside, most, guard = self.context.Value('i', 0), self.context.Value('i', 0), self.context.Lock()
                start = self.context.Barrier(count)
                workers = [self.context.Process(target=_take_lease_often,
                                                args=(str(self.path), inside, most, guard, start, 15))
                           for _ in range(count)]
                for worker in workers:
                    worker.start()
                for worker in workers:
                    worker.join(240)
                self.assertEqual([worker.exitcode for worker in workers], [0] * count)
                self.assertEqual(most.value, 1)

    def test_a_cancelled_wait_for_another_download_stops_and_fetches_nothing(self):
        held, release = self.context.Event(), self.context.Event()
        holder = self.context.Process(target=_hold_download_lease, args=(str(self.path), held, release))
        holder.start()
        self.addCleanup(holder.join, 30)
        self.addCleanup(release.set)
        self.assertTrue(held.wait(60))

        def cancelled():
            raise InterruptedError('Stopped')

        with patch.object(network, 'DOWNLOAD_LEASE_POLL_SECONDS', .05), patch.object(network, '_download') as fetch, \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(InterruptedError):
            network.download([('only', 'http://127.0.0.1:9/x')], self.path, '0' * 64, network={'resource_check': cancelled})
        fetch.assert_not_called()

    def test_a_folder_where_no_lock_file_can_be_made_still_downloads(self):
        with patch('freevideo_engine.locking.runtime_lock', side_effect=PermissionError(13, 'denied')), \
                patch.object(network, '_download', return_value=None) as fetch:
            network.download([('only', 'http://127.0.0.1:9/x')], self.path, '0' * 64)
        fetch.assert_called_once()

    def test_a_launcher_update_takes_no_lease_and_leaves_no_lock_file(self):
        with patch.object(network, '_download', return_value=None):
            network.download([('only', 'http://127.0.0.1:9/x')], self.path, '0' * 64, category='launcher-update')
        self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_a_file_another_process_published_first_is_taken_when_its_bytes_are_the_same(self):
        from freevideo_engine import file_ops
        expected = hashlib.sha256(PAYLOAD).hexdigest()
        for there, fails in ((PAYLOAD, False), (b'x' * len(PAYLOAD), True)):
            with self.subTest(fails=fails):
                for item in self.path.parent.iterdir():
                    item.unlink()
                partial = self.path.with_suffix(self.path.suffix + '.partial')
                partial.write_bytes(PAYLOAD)
                real = file_ops.publish

                def first(source, destination, there=there):
                    Path(destination).write_bytes(there)  # the other process got there first
                    return real(source, destination)

                with patch.object(file_ops, 'publish', first), contextlib.redirect_stdout(io.StringIO()):
                    if fails:
                        with self.assertRaises(FileExistsError):
                            network.download_here([('only', 'http://127.0.0.1:9/x')], self.path, expected, size=len(PAYLOAD))
                    else:
                        network.download_here([('only', 'http://127.0.0.1:9/x')], self.path, expected, size=len(PAYLOAD))
                        self.assertEqual(self.path.read_bytes(), PAYLOAD)
                        self.assertFalse(partial.exists())


if __name__ == '__main__':
    unittest.main()
