"""Stopping a process that was only just started: on Windows without the stop signal, which would reach Python while it is still loading."""
import contextlib
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import psutil

from freevideo_engine import processes, resident_process

SOURCE = Path(__file__).resolve().parents[1]


@contextlib.contextmanager
def signals():
    """The signals that processes are really sent on Windows; None elsewhere, where they go another way."""
    if os.name != 'nt':
        yield None
        return
    sent, real = [], processes.WindowsPopen.send_signal
    with mock.patch.object(processes.WindowsPopen, 'send_signal', lambda process, number: sent.append(number) or real(process, number)):
        yield sent


class Fake:
    """What stop() does to a Windows process."""
    pid = 7

    def __init__(self, age=None):
        self.did = []
        if age is not None:
            self.began = time.monotonic() - age

    def poll(self):
        return None

    def send_signal(self, number):
        self.did.append('signal')

    def wait(self, timeout=None):
        self.did.append('wait')

    def end_all(self):
        self.did.append('ended')


class Stopping(unittest.TestCase):
    def test_a_new_process_gets_no_signal_on_windows(self):
        for name, process, more, did in (('new', Fake(.01), {}, ['ended']), ('at work', Fake(processes.NEW_SECONDS + 1), {}, ['signal', 'wait']),
                                         ('not from popen', Fake(), {}, ['signal', 'wait']),
                                         ('slow to come up', Fake(processes.NEW_SECONDS + 50), dict(at_work=False), ['ended']),
                                         ('up already', Fake(.01), dict(at_work=True), ['signal', 'wait'])):
            with self.subTest(name), mock.patch.object(processes, 'windows', lambda: True), mock.patch.object(sys, 'platform', 'win32'), \
                    mock.patch.object(processes.signal, 'CTRL_BREAK_EVENT', 1, create=True):
                processes.stop(process, **more)
                self.assertEqual(process.did, did)

    @unittest.skipIf(os.name == 'nt', 'the signals of other systems')
    def test_elsewhere_a_new_process_is_asked_as_before(self):
        with mock.patch.object(sys, 'platform', 'linux'), mock.patch.object(processes.os, 'killpg') as asked:
            process = Fake(.01)
            processes.stop(process, at_work=False)
        asked.assert_called_once_with(7, processes.signal.SIGTERM)
        self.assertEqual(process.did, ['wait'])

    def test_really_started_and_stopped_at_once(self):
        """With what it started itself, and well before the time that one at work is given."""
        for pause in (0, .02, .1, .3):
            with self.subTest(pause=pause):
                process = processes.popen([sys.executable, '-c', 'import subprocess,sys; subprocess.run([sys.executable, "-c", "import time; time.sleep(60)"])'],
                                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, supervise=True)
                time.sleep(pause)
                try:
                    tree = [each for each in (psutil.Process(process.pid), *psutil.Process(process.pid).children(recursive=True))]
                except psutil.NoSuchProcess:
                    tree = []
                began = time.monotonic()
                with signals() as sent:
                    processes.stop(process)
                self.assertFalse(sent)
                self.assertLess(time.monotonic() - began, 8)
                self.assertIsNotNone(process.poll())
                self.assertEqual(psutil.wait_procs(tree, timeout=5)[1], [])


class Setup(unittest.TestCase):
    def test_setup_that_has_said_something_is_asked_to_end(self):
        """It says that the installation is not ready before it changes it, and takes that back when it is asked to end."""
        from freevideo_engine.desktop_runtime import Runner
        for says, at_work in (('', None), ('print("the plan", flush=True); ', True)):
            events, asked, real = queue.Queue(), [], processes.stop
            with self.subTest(says=says), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
                runner = Runner(SOURCE, events, Path(folder) / 'runs')
                runner.command = lambda root, arguments: [sys.executable, '-c', says + 'import time; time.sleep(60)']
                with mock.patch.object(processes, 'stop', lambda process, *rest, **more: asked.append(more) or real(process, *rest, **more)):
                    runner.start('install', Path(folder), [])
                    until = time.monotonic() + 20
                    while time.monotonic() < until and (runner.process is None or says and not runner.heard):
                        time.sleep(.01)
                    runner.cancel()
                    runner.thread.join(20)
                self.assertFalse(runner.busy)
                self.assertEqual(asked[0], dict(at_work=at_work))


class Worker(unittest.TestCase):
    """The worker that is made ready while the Create page is open."""
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root, self.owner = Path(folder.name).resolve(), resident_process.SessionOwner()
        patch = mock.patch('freevideo_engine.triton_compat.environment', side_effect=lambda root, env: dict(env))
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.owner.close)

    def start(self, stop):
        return self.owner.start(self.root, SOURCE, sys.executable, dict(os.environ, CUDA_VISIBLE_DEVICES=''), stop=stop)

    def test_no_process_is_made_once_the_page_was_left(self):
        stop = threading.Event()
        stop.set()
        with mock.patch.object(processes, 'popen') as made, self.assertRaises(resident_process.StartStopped):
            self.start(stop)
        made.assert_not_called()
        self.assertIsNone(self.owner.process)
        self.assertEqual(list((self.root / 'sessions').iterdir()), [], 'nothing of it stays on the disk either')

    def test_one_that_never_said_it_is_ready_is_ended_as_not_at_work(self):
        for ready in (False, True):
            child, stop = mock.Mock(), threading.Event()
            child.poll.return_value = None
            with self.subTest(ready=ready), mock.patch.object(processes, 'stop') as stopped:
                with mock.patch.object(processes, 'popen', side_effect=lambda *_, **__: stop.set() or child), self.assertRaises(resident_process.StartStopped):
                    self.start(stop)
                if ready:
                    stopped.reset_mock()
                    self.owner.process = child
                    self.owner.endpoint.with_name('ready.json').write_text('{}')
                    self.owner.close()
                stopped.assert_called_once_with(child, grace=2, at_work=ready)
                self.assertIsNone(self.owner.process)

    def test_the_page_is_left_right_after_it_was_opened(self):
        """Really started, and stopped while the process is made or comes up; what is left behind runs no longer."""
        real, made = processes.popen, []

        def popen(*rest, **more):
            made.append(real(*rest, **more))
            return made[-1]
        for pause in (0, .01, .04):         # it is not ready yet by then
            stop = threading.Event()
            with self.subTest(pause=pause), mock.patch.object(processes, 'popen', popen):
                made.clear()

                def leave():
                    while not made:
                        time.sleep(.001)
                    time.sleep(pause)
                    stop.set()
                threading.Thread(target=leave, daemon=True).start()
                began = time.monotonic()
                with signals() as sent, self.assertRaises(resident_process.StartStopped):
                    self.start(stop)
                self.assertFalse(sent)
                self.assertLess(time.monotonic() - began, 15)
                self.assertEqual(len(made), 1)
                self.assertIsNotNone(made[0].poll())
                self.assertIsNone(self.owner.process)

    def test_a_worker_that_is_up_is_asked_to_end(self):
        self.start(None)
        process = self.owner.process
        with signals() as sent:
            self.owner.close()
        if sent is not None:
            self.assertEqual(sent, [processes.signal.CTRL_BREAK_EVENT])
        self.assertIsNotNone(process.poll())


if __name__ == '__main__':
    unittest.main()
