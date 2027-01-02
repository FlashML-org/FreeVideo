"""The page service loaded ahead (service_ready): it only loads, goes on with the line of a start, and ends when nobody is there for it."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from freevideo_engine import comfy_launcher_runtime as runtime, processes, route_groups, service_ready

ROOT = Path(__file__).resolve().parents[1]
WAITS = '''import json, os, sys
sys.path.insert(0, sys.argv[1])
from freevideo_engine import route_groups, service_ready, start_steps
route_groups.GROUPS = ()
service_ready.wait()
print('goes on with', os.environ['TOLD'], flush=True)
os.system('echo a child too')
print(repr(sys.stdin.read()), flush=True)'''


def ended(process, seconds=30):
    end = time.monotonic() + seconds
    while process.poll() is None and time.monotonic() < end:
        time.sleep(.05)
    return process.poll()


class WaitTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.command = [sys.executable, '-B', '-c', WAITS, str(ROOT)]
        self.env = dict(os.environ)

    def ready(self, command=None):
        made = service_ready.Ready(command or self.command, self.folder, self.env)
        self.addCleanup(made.end)
        return made

    def test_it_waits_and_goes_on_with_the_line_of_the_start(self):
        made, log = self.ready(), self.folder / 'comfy.log'
        log.write_bytes(b'the launcher wrote this\n')
        time.sleep(.5)
        self.assertIsNone(made.process.poll())
        self.assertEqual(log.read_bytes(), b'the launcher wrote this\n')
        process = made.take(self.command, self.folder, self.env, more={'TOLD': 'x'}, log=log)
        self.assertEqual(ended(process), 0)
        self.assertEqual(log.read_text().split('\n'), ['the launcher wrote this', 'goes on with x', 'a child too', "''", ''])
        self.assertIsNone(made.take(self.command, self.folder, self.env, more={}, log=log))         # once

    def test_what_it_starts_writes_where_that_of_an_ordinary_start_does(self):
        """Its output was changed while it ran: a process it starts later, as those that make a video, has the new one too, and no window."""
        child = 'import subprocess, sys\nsubprocess.run([sys.executable, "-c", "import sys; print(1); print(2, file=sys.stderr)"], creationflags=%d)\n' % getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        logs = [self.folder / 'ordinary.log', self.folder / 'ahead.log']
        with logs[0].open('wb') as log:
            self.assertEqual(processes.popen([sys.executable, '-B', '-c', child], cwd=self.folder, env=self.env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                             start_new_session=True, supervise=True).wait(60), 0)
        command = [*self.command[:3], WAITS.split("print('goes on")[0] + child, str(ROOT)]
        process = self.ready(command).take(command, self.folder, self.env, more={}, log=logs[1])
        self.assertEqual(ended(process, 60), 0)
        ordinary, ahead = (sorted(log.read_text().split()) for log in logs)
        print('a process started later writes: ordinary start %s, loaded ahead %s' % (ordinary, ahead), flush=True)
        self.assertEqual(ahead, ordinary)

    def test_it_ends_when_its_input_ends(self):
        made = self.ready()
        process = made.process
        process.stdin.close()
        self.assertEqual(ended(process), 0)

    def test_another_command_source_or_environment_is_not_this_one(self):
        for command, folder, env in ((self.command + ['--port', '2'], self.folder, self.env), (self.command, self.folder / 'x', self.env),
                                     (self.command, self.folder, dict(self.env, ONE='more'))):
            made = self.ready()
            process = made.process
            self.assertIsNone(made.take(command, folder, env, more={}, log=self.folder / 'log'))
            self.assertIsNotNone(ended(process))

    def test_not_when_the_source_was_written_again_meanwhile(self):
        """Another window put a newer one in its place: what was loaded is the old one."""
        made = self.ready()
        process = made.process
        (self.folder / 'launcher-source.json').write_text('{}', encoding='utf-8')
        self.assertIsNone(made.take(self.command, self.folder, self.env, more={}, log=self.folder / 'log'))
        self.assertIsNotNone(ended(process))

    def test_one_that_ended_by_itself_is_no_failure(self):
        made = self.ready([sys.executable, '-c', 'raise SystemExit(3)'])
        self.assertEqual(ended(made.process), 3)
        self.assertIsNone(made.take(self.command, self.folder, self.env, more={}, log=self.folder / 'log'))

    def test_every_group_is_loaded_and_none_is_registered(self):
        loaded = []
        with mock.patch('importlib.import_module', side_effect=lambda name: loaded.append(name)), \
                mock.patch.object(service_ready.sys, 'stdin', mock.Mock(buffer=mock.Mock(readline=lambda: b''))), \
                self.assertRaises(SystemExit):
            service_ready.wait()
        self.assertEqual(loaded, ['freevideo_engine.' + name for name in (*service_ready.OWN, *(name for name, _ in route_groups.GROUPS))])


class ControllerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.engine = Path(folder.name) / 'engine'
        self.engine.mkdir()
        self.controller = runtime.Controller(ROOT)
        self.controller.own_page_environment = False
        self.controller.selection = dict(ready=True, engine=str(self.engine), root=str(self.engine), source=str(ROOT), python=sys.executable,
                                         url='http://127.0.0.1:8190')
        self.controller.state = dict(status='ready')
        self.made = []
        patch = mock.patch.object(service_ready, 'Ready', side_effect=lambda *given: self.made.append(mock.Mock(given=given)) or self.made[-1])
        patch.start()
        self.addCleanup(patch.stop)

    def test_it_is_the_command_and_the_environment_of_the_start_itself(self):
        self.assertTrue(self.controller.service_ahead())
        self.assertFalse(self.controller.service_ahead())       # one is enough
        command, source, env = self.made[0].given
        view = runtime.launch_view.for_engine(str(self.engine))
        again = self.controller._service_start(self.controller.selection, sys.executable, runtime.urlsplit('http://127.0.0.1:8190'), view)
        self.assertEqual((command, env), again[:2])
        self.assertIn('freevideo_engine.page_service', command)
        for name in (runtime.START_TOKEN_ENV, 'FREEVIDEO_COMFY_LOG', 'FREEVIDEO_SERVICE_NOTE'):
            self.assertNotIn(name, env)

    def test_not_for_an_installation_with_something_left_to_do(self):
        def not_now(**patches):
            self.assertFalse(self.controller.service_ahead())
        for status in ('running', 'open', 'failed', 'idle', 'review'):
            self.controller.state = dict(status=status)
            not_now()
        self.controller.state = dict(status='ready')
        with mock.patch.object(runtime.package_updates, 'pending_at_start', return_value=True):
            not_now()
        with mock.patch.object(runtime.Controller, '_core_marked', return_value=True):
            not_now()
        self.controller.selection['ready'] = False
        not_now()
        self.assertEqual(self.made, [])

    def test_it_is_gone_before_anything_is_changed_and_when_the_launcher_closes(self):
        for operation in ('inspect', 'shortcut', 'stop_engine'):
            self.controller.state = dict(status='ready')
            self.assertTrue(self.controller.service_ahead())
            with mock.patch.object(runtime.Controller, '_' + operation, side_effect=lambda *given: self.made[-1].end.assert_called_once_with()):
                self.controller.run(operation)
                self.controller.thread.join()
            self.made[-1].end.assert_called_once_with()
            self.assertFalse(self.controller.state.get('error'))
        self.controller.state = dict(status='ready')
        self.assertTrue(self.controller.service_ahead())
        self.controller.close()
        self.made[-1].end.assert_called_once_with()
        self.assertFalse(self.controller.service_ahead())

    def test_a_press_keeps_it_for_the_start(self):
        self.assertTrue(self.controller.service_ahead())
        with mock.patch.object(runtime.Controller, '_launch'):
            self.controller.run('launch', {})
            self.controller.thread.join()
        self.made[-1].end.assert_not_called()

    def test_a_failure_is_only_no_gain(self):
        with mock.patch.object(service_ready, 'Ready', side_effect=OSError('no more processes')):
            self.assertFalse(self.controller.service_ahead())


if __name__ == '__main__':
    unittest.main()
