"""Nothing listens at FreeVideo's own address: known at once on Windows too, where the system asks for two seconds."""
import http.server
import os
import socket
import threading
import time
import types
import unittest
from unittest.mock import patch

from freevideo_engine import comfy_launcher_runtime as runtime, loopback

QUICK = .8          # seconds; Windows itself takes two for one connection


def closed_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


class Answer(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"a": 1}')

    def log_message(self, *args):
        pass


class RefusedTests(unittest.TestCase):
    def test_a_start_knows_at_once_that_nothing_is_there(self):
        url = 'http://127.0.0.1:%d' % closed_port()
        began = time.monotonic()
        self.assertEqual(runtime.server_info(url), dict(status='offline', reason='refused'))
        self.assertLess(time.monotonic() - began, QUICK)
        began = time.monotonic()
        self.assertFalse(runtime.queue_busy(url))
        self.assertLess(time.monotonic() - began, QUICK)

    def test_what_answers_is_read_as_before(self):
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Answer)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for host in ('127.0.0.1', 'localhost'):
            self.assertEqual(runtime.get_json('http://%s:%d/x' % (host, server.server_port)), {'a': 1})

    def test_one_that_listens_and_says_nothing_is_still_waited_for(self):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            began = time.monotonic()
            with self.assertRaises(OSError) as raised:
                runtime.get_json('http://127.0.0.1:%d/' % listener.getsockname()[1], timeout=1)
            self.assertEqual(runtime.no_answer_reason(raised.exception), 'no_answer_in_time')
            self.assertGreater(time.monotonic() - began, .9)

    def test_no_certificate_of_the_system_is_read_for_it(self):
        with patch('ssl.SSLContext.load_default_certs', side_effect=AssertionError('read')), \
                patch('ssl.SSLContext.set_default_verify_paths', side_effect=AssertionError('read')):
            self.assertEqual(runtime.server_info('http://127.0.0.1:%d' % closed_port())['reason'], 'refused')
            with self.assertRaises(ValueError):
                loopback.opener().open('https://127.0.0.1:%d' % closed_port(), timeout=1)

    def windows(self, quick):
        """connect() as on Windows, where the system takes a word about asking again (`quick`) or, when it is an older one, does not."""
        self.enterContext(patch.object(loopback, 'os', types.SimpleNamespace(name='nt')))
        self.enterContext(patch.object(loopback, '_say_at_once', return_value=quick))

    def test_a_service_that_refuses_one_for_a_moment_is_asked_again(self):
        self.windows(True)
        port = closed_port()

        def listen(seconds):
            listener = socket.socket()
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(('127.0.0.1', port))
            listener.listen(1)
            self.addCleanup(listener.close)
        with patch.object(loopback, 'time', types.SimpleNamespace(sleep=listen)):
            loopback.connect(('127.0.0.1', port), timeout=2).close()

    def test_it_ends_after_as_many_tries_as_the_system_makes(self):
        self.windows(True)
        pauses = []
        with patch.object(loopback, 'time', types.SimpleNamespace(sleep=pauses.append)), self.assertRaises(ConnectionRefusedError):
            loopback.connect(('127.0.0.1', closed_port()), timeout=2)
        self.assertEqual(pauses, [loopback.PAUSE] * 2)

    def test_an_older_windows_that_asked_three_times_itself_is_not_asked_again(self):
        self.windows(False)
        with patch.object(loopback, 'time', types.SimpleNamespace(sleep=self.fail)), self.assertRaises(ConnectionRefusedError):
            loopback.connect(('127.0.0.1', closed_port()), timeout=2)

    def test_another_computer_is_reached_as_ever(self):
        self.windows(True)
        with patch.object(socket, 'create_connection', return_value='there') as create:
            self.assertEqual(loopback.connect(('192.0.2.1', 80), 3), 'there')
        create.assert_called_once_with(('192.0.2.1', 80), 3, None)

    @unittest.skipUnless(os.name == 'nt', 'what Windows does')
    def test_windows_takes_the_word(self):
        with socket.socket() as connection:
            self.assertTrue(loopback._say_at_once(connection))
        seconds = []
        for connect in (socket.create_connection, loopback.connect):
            began = time.monotonic()
            with self.assertRaises(ConnectionRefusedError):
                connect(('127.0.0.1', closed_port()), 10)
            seconds.append(round(time.monotonic() - began, 2))
        print('nothing listens: Windows alone %s s, asked our way %s s' % tuple(seconds), flush=True)
        self.assertLess(seconds[1], QUICK)


if __name__ == '__main__':
    unittest.main()
