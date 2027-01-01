"""A video that is made ends, although one of its processes never exits: real processes, stopped the way each system does it.

The source's own cases stand in for the stop. Here a process says that the video is made, starts another one, keeps files open and stays;
afterwards nothing of it may be left: no process, no open file, no lease.   python unit_check.py <source> test_films_end.Ends"""
import ast
import contextlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import psutil

from freevideo_engine import comfy_bridge, generate, processes

# What it is told, one JSON object: `says` (the report and what goes into it), `keep` (a file it keeps open), `deaf` (it takes no notice of
# being asked to stop), `inner` (what a process below it is told), `stay` (seconds until it exits by itself), `pids` (where it notes itself).
WORKER = r'''
import json, os, signal, subprocess, sys, time
from pathlib import Path
told = json.loads(Path(sys.argv[sys.argv.index('--request') + 1]).read_text(encoding='utf-8'))
if told.get('deaf'):
    signal.signal(getattr(signal, 'SIGBREAK', signal.SIGTERM), signal.SIG_IGN)
kept = open(told['keep'], 'wb'); kept.write(b'v' * 1000); kept.flush()
def note(pid):
    with open(told['pids'], 'a') as out: out.write(str(pid) + '\n')
note(os.getpid())
sleeper = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
note(sleeper.pid)
if told.get('stay') is not None:
    sleeper.kill(); sleeper.wait()
if told.get('inner'):                    # as the process of a request starts its engine
    sys.path.insert(0, told['source'])
    from freevideo_engine import processes
    below = processes.popen([sys.executable, __file__, '--request', told['inner']], pass_fds=processes.descriptors(), env=dict(os.environ),
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    note(below.pid)
    while not Path(told['ready']).exists(): time.sleep(.05)
for path, value in told['says'].items():
    made = Path(path + '.part'); made.write_text(json.dumps(value), encoding='utf-8'); os.replace(made, path)
print('said', flush=True)
time.sleep(300 if told.get('stay') is None else told['stay'])
'''


class Ends(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='films end ')
        self.addCleanup(temporary.cleanup)      # on Windows this fails too where a file is still open
        self.root = Path(temporary.name)
        self.script = self.root / 'worker.py'
        self.script.write_text(WORKER, encoding='utf-8')
        self.source = Path(generate.__file__).resolve().parents[1]
        self.pids = self.root / 'pids'
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        self.lease = self.root / 'lease.lock'
        self.addCleanup(self.end_all)

    def noted(self):
        return [int(line) for line in self.pids.read_text().split()] if self.pids.exists() else []

    def end_all(self):
        for pid in self.noted():
            with contextlib.suppress(psutil.Error):
                found = psutil.Process(pid)
                if str(self.root) in ' '.join(found.cmdline()) or 'time.sleep(300)' in ' '.join(found.cmdline()):
                    found.kill()

    def told(self, name, **more):
        request = self.root / (name + '.json')
        request.write_text(json.dumps(dict(dict(keep=str(self.root / (name + '.mp4')), pids=str(self.pids), source=str(self.source), says={}), **more)), encoding='utf-8')
        return request

    def nothing_left(self, count, *kept):
        pids = self.noted()
        self.assertEqual(len(pids), count, 'not every process started')
        ends = time.monotonic() + 5
        def left():
            found = []
            for pid in pids:
                with contextlib.suppress(psutil.Error):
                    if psutil.Process(pid).status() != psutil.STATUS_ZOMBIE:
                        found.append(pid)
            return found
        while left() and time.monotonic() < ends:
            time.sleep(.1)
        self.assertEqual(left(), [], 'still running')
        for path in kept:
            self.assertEqual(path.read_bytes(), b'v' * 1000)
            path.replace(path.with_suffix('.moved'))         # Windows refuses this while any process has it open

    def child(self, request, grace, **more):
        """generate.child with a real lease handed down; what it printed, its telemetry and the seconds it took."""
        said, started = io.StringIO(), time.monotonic()
        descriptor = os.open(self.lease, os.O_RDWR | os.O_CREAT)
        try:
            with patch.object(generate, 'FINISHED_WORKER_GRACE_SECONDS', grace), contextlib.redirect_stdout(said):
                telemetry = generate.child([sys.executable, str(self.script), '--request', str(request)], self.env, descriptor, self.root / 'worker.log', **more)
        finally:
            os.close(descriptor)
        return said.getvalue(), telemetry, time.monotonic() - started

    def ended(self, deaf, grace=processes.NEW_SECONDS + .5):       # by then it is no longer one that was only just started
        report = self.root / 'video.engine.json'
        request = self.told('video', deaf=deaf, says={str(report): dict(success=True, phase='complete')})
        said, telemetry, seconds = self.child(request, grace, metrics=report)
        print('deaf' if deaf else 'listens', 'ended after %.1f s' % seconds, telemetry.get('worker_stop_error', ''), flush=True)
        self.assertGreaterEqual(telemetry['worker_unresponsive_after_success_seconds'], grace)
        self.assertNotIn('worker_exit', telemetry)
        self.assertNotIn('worker_stop_error', telemetry)
        self.assertIn('worker_ended_after_success', said)
        self.assertLess(seconds, 40)
        self.nothing_left(2, self.root / 'video.mp4')
        self.lease.unlink()                                 # nobody below still holds the lease that was handed down
        return seconds

    def test_an_engine_that_stays_after_its_video_is_ended_with_all_it_started(self):
        self.ended(False)

    def test_one_that_takes_no_notice_is_ended_too(self):
        self.assertGreater(self.ended(True), processes.NEW_SECONDS + 9)       # it was asked first, and given its ten seconds

    def test_one_that_was_only_just_started_is_ended_at_once_on_windows(self):
        seconds = self.ended(True, 1.)
        self.assertLess(seconds, 6) if os.name == 'nt' else self.assertGreater(seconds, 9)

    def test_one_that_needs_a_moment_is_left_to_it(self):
        report = self.root / 'video.engine.json'
        said, telemetry, seconds = self.child(self.told('video', stay=2, says={str(report): dict(success=True)}), 30., metrics=report)
        self.assertNotIn('worker_unresponsive_after_success_seconds', telemetry)
        self.assertNotIn('worker_ended_after_success', said)
        self.nothing_left(2, self.root / 'video.mp4')

    def test_a_request_that_stays_is_ended_with_the_engine_below_it(self):
        """What the page's service does: it watches the report of the request and ends that process, which has started the engine's."""
        output, ready = self.root / 'film.mp4', self.root / 'ready.json'
        inner = self.told('engine', says={str(ready): {}})
        request = self.told('film', inner=str(inner), ready=str(ready), says={str(output.with_suffix('.request.json')): dict(success=True, request_seconds=1)})
        watch = comfy_bridge.MadeWatch(output)
        descriptor = os.open(self.lease, os.O_RDWR | os.O_CREAT)
        try:
            with patch.object(comfy_bridge, 'MADE_GRACE_SECONDS', 1.), (self.root / 'generate.log').open('wb') as log:
                process = processes.popen([sys.executable, str(self.script), '--request', str(request)], env=self.env, cwd=self.root, stdin=subprocess.DEVNULL,
                                          stdout=log, stderr=subprocess.STDOUT, start_new_session=True, supervise=True, pass_fds=(descriptor,))
                ends, waited = time.monotonic() + 60, None
                while process.poll() is None and waited is None and time.monotonic() < ends:
                    waited = watch.overdue()
                    time.sleep(.1)
                started = time.monotonic()
                processes.stop(process)
        finally:
            os.close(descriptor)
        print('the whole request ended in %.1f s' % (time.monotonic() - started), flush=True)
        self.assertIsNotNone(waited, (self.root / 'generate.log').read_text(errors='replace'))
        self.assertGreaterEqual(waited, 1.)
        self.nothing_left(5, output, self.root / 'engine.mp4')
        self.lease.unlink()

    def test_the_service_ends_it_with_the_same_two_calls(self):
        """The case above leaves out the rest of the service: this one says so when the service no longer does it that way."""
        code = ast.unparse(ast.parse(Path(comfy_bridge.__file__).read_text(encoding='utf-8')))
        for words in ('MadeWatch(output)', 'made.overdue()', 'processes.stop(process)', 'supervise=True, pass_fds=held'):
            self.assertIn(words, code)


if __name__ == '__main__':
    unittest.main()
