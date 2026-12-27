"""The first start's background engine install: what the page reads, and that it never starts twice."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from freevideo_engine import engine_install as ei, processes


def running(pid, created):
    """Whether that process still works (one that ended and that nobody has asked about yet does not)."""
    if sys.platform.startswith('linux'):
        try:
            stat = Path('/proc/%d/stat' % pid).read_text()
        except OSError:
            return False
        if stat[stat.rindex(')') + 2] == 'Z':
            return False
    return processes.started_at(pid, shared=True) == created


class EngineInstallTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.engine = Path(self.folder.name) / 'FreeVideo-engine'

    def write(self, name, value):
        path = self.engine / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding='utf-8')

    def test_a_folder_with_nothing_is_absent(self):
        self.assertEqual(ei.read(self.engine), dict(state='absent', step='', done=0, total=0, reason=None))

    def test_a_finished_installation_without_a_record_is_ready(self):
        self.write('machine.json', dict(ready=True))
        self.assertEqual(ei.read(self.engine)['state'], 'ready')

    def test_a_running_install_shows_the_step_the_installer_wrote(self):
        self.write('launcher/engine-install.json', dict(state='installing', pid=os.getpid()))
        self.write('launcher/engine-install-phase.json', dict(step='Install packages', done=3, total=9))
        self.assertEqual(ei.read(self.engine), dict(state='installing', step='Install packages', done=3, total=9, reason=None))

    def test_only_a_running_install_waits_for_the_network(self):
        self.write('launcher/engine-install-phase.json', dict(step='Install packages', done=3, total=9, offline=True))
        for pid, offline in ((os.getpid(), True), (2 ** 22 + 1, None)):
            self.write('launcher/engine-install.json', dict(state='installing', pid=pid))
            self.assertIs(ei.read(self.engine).get('offline'), offline)

    def test_an_install_whose_process_is_gone_is_failed_not_running(self):
        self.write('launcher/engine-install.json', dict(state='installing', pid=2 ** 22 + 1))
        value = ei.read(self.engine)
        self.assertEqual((value['state'], value['reason']), ('failed', 'stopped'))

    def test_a_number_that_now_belongs_to_another_program_is_not_a_running_install(self):
        # A power cut leaves the record; after the restart its number is another process's (here: this one's).
        self.write('launcher/engine-install.json', dict(state='installing', pid=os.getpid(), started='another', at=time.time()))
        self.assertEqual(ei.read(self.engine)['reason'], 'stopped')
        with mock.patch.object(ei.subprocess, 'Popen', return_value=running_child()) as popen:
            self.assertEqual(ei.start(self.engine)['state'], 'installing')
        popen.assert_called_once()
        # A record of an earlier version holds only the time it was written.
        self.write('launcher/engine-install.json', dict(state='installing', pid=os.getpid(), at=time.time() - 30 * 86400))
        self.assertEqual(ei.read(self.engine)['reason'], 'stopped')

    def test_a_clock_that_was_changed_does_not_end_a_running_install(self):
        ei._write(self.engine, 'installing', pid=os.getpid(), started=processes.started_at(os.getpid(), shared=True))
        path = ei.status_path(self.engine)
        record = json.loads(path.read_text(encoding='utf-8'))
        for at in (record['at'] - 30 * 86400, record['at'] + 30 * 86400):
            path.write_text(json.dumps(dict(record, at=at)), encoding='utf-8')
            self.assertEqual(ei.read(self.engine)['state'], 'installing')

    def test_a_start_time_that_cannot_be_read_does_not_end_a_running_install(self):
        ei._write(self.engine, 'installing', pid=os.getpid(), started=processes.started_at(os.getpid(), shared=True))
        with mock.patch.object(ei, '_known', (None, 0.)), mock.patch.object(processes, 'started_at', return_value=None):
            self.assertEqual(ei.read(self.engine)['state'], 'installing')

    def test_a_child_that_dies_before_it_writes_leaves_failed(self):
        with mock.patch.object(ei, 'LAUNCH', 'raise SystemExit(3)'):   # never the installer itself
            ei.start(self.engine, sys.executable, source=self.engine)
        until = time.monotonic() + 20
        while ei.read(self.engine)['state'] == 'installing' and time.monotonic() < until:
            time.sleep(.05)
        value = ei.read(self.engine)
        self.assertEqual((value['state'], value['reason']), ('failed', 'stopped'))

    def ended(self, launch, until=20):
        """Runs `launch` in the place of the installer and gives what the record says once it has ended."""
        with mock.patch.object(ei, 'LAUNCH', launch):
            ei.start(self.engine, sys.executable, source=Path(ei.__file__).resolve().parent.parent)
        until = time.monotonic() + until
        while 'exit_code' not in ei._ends(self.engine) and time.monotonic() < until:
            ei.read(self.engine)            # the page and the launcher ask all the while, and must not take the exit code
            time.sleep(.01)
        return ei._ends(self.engine)

    # Writes its own record as the installer does, and ends without another word.
    REPORTS = ('import os, sys; sys.path.insert(0, sys.argv[1]); from freevideo_engine import engine_install as ei, processes; '
               'print("> Preparing installation", flush=True); '
               'ei._write(sys.argv[2], "installing", pid=os.getpid(), started=processes.started_at(os.getpid(), shared=True)); ')

    def test_the_exit_code_of_an_install_that_ended_without_a_word_is_kept(self):
        row = self.ended(self.REPORTS + 'os._exit(77)')
        self.assertEqual(row['exit_code'], 77)
        self.assertEqual((ei.read(self.engine)['state'], ei.read(self.engine)['reason']), ('failed', 'stopped'))
        shown = '0x0000004D' if os.name == 'nt' else '77'
        self.assertRegex(ei.ending(self.engine)[0], r'^Installation process: exit code %s \(error exit\) after \d+ s$' % shown)

    def test_a_look_at_an_ended_install_leaves_its_exit_code(self):
        child = subprocess.Popen([sys.executable, '-c', 'raise SystemExit(7)'], stdout=subprocess.PIPE)
        child.stdout.read()         # it has ended, or is about to
        child.stdout.close()
        until = time.monotonic() + 20
        while ei._alive(child.pid) and time.monotonic() < until:
            time.sleep(.01)
        self.assertFalse(ei._alive(child.pid))
        self.assertEqual(child.wait(), 7)

    @unittest.skipIf(os.name == 'nt', 'POSIX signals')
    def test_an_install_the_system_ended_is_told_from_one_that_gave_up(self):
        self.ended(self.REPORTS + 'import signal; os.kill(os.getpid(), signal.SIGKILL)')
        self.assertRegex(ei.ending(self.engine)[0], r'exit code -9 \(killed by signal\) after \d+ s, not ended by FreeVideo$')

    def test_a_cancelled_install_is_told_from_one_that_something_else_ended(self):
        waits = self.REPORTS + 'import time; time.sleep(60)'
        with mock.patch.object(ei, 'LAUNCH', waits):
            ei.start(self.engine, sys.executable, source=Path(ei.__file__).resolve().parent.parent)
        self.assertTrue(ei.stop(self.engine))
        self.assertEqual(ei.ending(self.engine), [])        # cancelled: no failure to tell
        self.ended(self.REPORTS + 'os._exit(77)')
        now, before = ei.ending(self.engine)
        self.assertRegex(before, r'^Earlier installation process: ended by Cancel in FreeVideo after \d+ s')
        self.assertNotIn('by FreeVideo', now)               # it gave up by itself
        self.ended(self.REPORTS + 'os._exit(78)')
        self.assertEqual(ei.ending(self.engine)[2], before)

    def test_an_install_that_goes_on_after_a_cancel_was_not_ended_by_it(self):
        self.installer(run='a')
        self.write('launcher/engine-install-end.json', dict(run='a', at=time.time()))
        with mock.patch.object(ei, '_end', return_value=False):
            self.assertFalse(ei.stop(self.engine))
        self.assertIsNone(ei._ends(self.engine)['asked'])

    def test_a_run_that_is_started_again_does_not_hide_the_one_before(self):
        self.ended(self.REPORTS + 'os._exit(77)')
        self.ended(self.REPORTS + 'os._exit(78)')
        now, before = ei.ending(self.engine)
        self.assertIn('78' if os.name != 'nt' else '4E', now)
        self.assertTrue(before.startswith('Earlier installation process: exit code '), before)
        self.assertNotIn('Preparing', before)        # the card is chosen by this text's words
        for _ in range(ei.EARLIER_RUNS + 1):
            self.ended(self.REPORTS + 'os._exit(79)')
        self.assertEqual(len(ei.ending(self.engine)), 1 + ei.EARLIER_RUNS)

    def test_an_install_that_says_why_it_failed_has_no_more_to_tell(self):
        self.ended(self.REPORTS + 'ei._write(sys.argv[2], "failed", reason="exit_1"); os._exit(1)')
        self.assertEqual((ei.read(self.engine)['reason'], ei.ending(self.engine)), ('exit_1', []))

    def end(self, **row):
        self.write('launcher/engine-install.json', dict(state='installing', pid=2 ** 22 + 1, started=5, at=time.time(), run='a'))
        self.write('launcher/engine-install-end.json', dict(dict(run='a', at=time.time(), starter=[os.getpid(), None]), **row))
        return (ei.ending(self.engine) or [None])[0]

    def test_without_an_exit_code_it_says_what_went_with_the_install(self):
        self.assertEqual(self.end(), 'Installation process: no exit code')
        self.assertEqual(self.end(starter=[2 ** 22 + 1, 5]),
                         'Installation process: no exit code, the program that started it was closed too')
        self.assertEqual(self.end(at=1000.), 'Installation process: no exit code, the computer was restarted since it began')

    @unittest.skipIf(os.name == 'nt', 'reads the code as another system does')
    def test_a_closed_window_and_a_program_that_ends_others_are_not_freevideo(self):
        for code, outside in ((0xC000013A, True), (0xFFFFFFFF, True), (0xC0000005, False), (1, False), (77, False)):
            with self.subTest(code=hex(code)):
                self.assertEqual(self.end(exit_code=code, ended_at=time.time()).endswith(', not ended by FreeVideo'), outside)
                self.write('launcher/engine-install-end.json', dict(json.loads(ei.end_path(self.engine).read_text(encoding='utf-8')),
                                                                    earlier=[ei._how(dict(at=1., asked=41.)) + ', at step 5 of 14']))
                from freevideo_engine.failure_details import CUT_OFF, launcher_failure
                text = '\n'.join([CUT_OFF + ', during "Install components in parallel"', *ei.ending(self.engine)])
                self.assertIn('ended by Cancel in FreeVideo after 40 s, at step 5 of 14', text)
                self.assertEqual(launcher_failure(text)['kind'], 'setup-interrupted')      # these words choose no other card
        # One that could not leave the starter's job may have ended with it.
        self.assertNotIn('by FreeVideo', self.end(exit_code=0xC000013A, ended_at=time.time(), held=True))

    def test_the_end_of_another_run_is_not_told_as_this_ones(self):
        self.assertIsNone(self.end(run='b', exit_code=77))
        # The disk takes the record of the next run, and not how it ends.
        self.ended(self.REPORTS + 'os._exit(77)')
        kept = ei.save
        def full(path, value):
            if Path(path).name == 'engine-install-end.json':
                raise OSError(28, 'No space left on device')
            return kept(path, value)
        with mock.patch.object(ei, 'save', full), mock.patch.object(ei, 'LAUNCH', self.REPORTS + 'os._exit(78)'):
            ei.start(self.engine, sys.executable, source=Path(ei.__file__).resolve().parent.parent)
            until = time.monotonic() + 20
            while ei.read(self.engine)['state'] == 'installing' and time.monotonic() < until:
                time.sleep(.05)
        self.assertEqual((ei.read(self.engine)['reason'], ei.ending(self.engine)), ('stopped', []))

    def test_an_installation_that_was_cut_off_is_offered_to_go_on(self):
        self.end()
        self.assertTrue(ei.stopped(self.engine))
        self.write('launcher/engine-install.json', dict(state='failed', reason='exit_1'))
        self.assertFalse(ei.stopped(self.engine))

    def test_one_that_starts_while_another_holds_the_start_does_not_wait_long(self):
        from freevideo_engine.locking import runtime_lock
        ei.folder(self.engine).mkdir(parents=True)
        with runtime_lock(ei.folder(self.engine) / 'engine-install-start.lock', inherit=False), \
                mock.patch.object(ei.subprocess, 'Popen', return_value=running_child()):
            began = time.monotonic()
            self.assertEqual(ei.start(self.engine, 'python-x')['state'], 'installing')
        self.assertLess(time.monotonic() - began, 3)

    def test_the_launchers_own_libraries_are_not_handed_to_the_install(self):
        from contextlib import contextmanager
        from freevideo_engine import windows_ux
        inside = []
        @contextmanager
        def apart():
            inside.append(True)
            yield
            inside.pop()
        def popen(*_, **__):
            self.assertTrue(inside)
            return running_child()
        with mock.patch.object(windows_ux, 'external_python', apart), mock.patch.object(ei.subprocess, 'Popen', side_effect=popen) as begun:
            ei.start(self.engine, 'python-x')
        begun.assert_called_once()

    def test_the_end_of_an_earlier_run_is_not_written_to_the_next_ones(self):
        self.end(run='b')
        self.assertIsNone(ei._note_end(self.engine, 'a', exit_code=1))
        self.assertNotIn('exit_code', ei._ends(self.engine))
        gone = self.engine.parent / 'deleted'
        self.assertIsNone(ei._note_end(gone, 'a', exit_code=1))
        self.assertFalse(gone.exists())

    def test_an_install_that_records_its_end_between_two_looks_is_believed(self):
        self.write('launcher/engine-install.json', dict(state='installing', pid=2 ** 22 + 1, started=5, at=time.time()))
        def gone(value):
            ei._write(self.engine, 'failed', reason='exit_3')
            return False
        with mock.patch.object(ei, '_running', side_effect=gone):
            self.assertEqual(ei.read(self.engine)['reason'], 'exit_3')

    def test_two_that_start_it_at_once_start_it_once(self):
        begun, both = [], threading.Barrier(2)
        def popen(*_, **__):
            begun.append(1)
            time.sleep(.2)
            return running_child()
        def go():
            both.wait()
            ei.start(self.engine, 'python-x')
        with mock.patch.object(ei.subprocess, 'Popen', side_effect=popen):
            threads = [threading.Thread(target=go) for _ in range(2)]
            [each.start() for each in threads]
            [each.join() for each in threads]
        self.assertEqual(len(begun), 1)

    @unittest.skipIf(os.name == 'nt', 'with a stand-in for the system')
    def test_on_windows_the_install_leaves_the_job_of_the_page_that_starts_it_or_stays_where_that_is_refused(self):
        for refused in (False, True):
            flags = []
            def popen(*_, creationflags, **__):
                flags.append(creationflags)
                if refused and creationflags & 0x01000000:
                    raise PermissionError(13, 'Access is denied')
                return running_child()
            self.write('launcher/engine-install.json', dict(state='failed', reason='exit_1'))
            with mock.patch.object(ei, 'os', mock.Mock(wraps=os)) as system, mock.patch.object(ei.subprocess, 'Popen', side_effect=popen), \
                    mock.patch.object(ei, 'read', return_value=dict(state='failed')):
                system.name = 'nt'
                ei.start(self.engine, 'python-x')
            self.assertEqual([bool(each & 0x01000000) for each in flags], [True, False] if refused else [True])
            # A console nobody sees: with DETACHED_PROCESS (8) Windows ignores CREATE_NO_WINDOW, and a window opens.
            self.assertEqual({each & 0x08000008 for each in flags}, {0x08000000})
            self.assertEqual(ei._ends(self.engine).get('held', False), refused)

    def test_the_end_of_a_child_leaves_every_record_but_its_starters_alone(self):
        mine = dict(state='installing', pid=os.getpid(), at=1.)
        for other in (dict(state='failed', reason='exit_3', pid=None, at=2.), dict(mine, at=2.)):   # its own; the next start's
            self.write('launcher/engine-install.json', other)
            ei._watch(self.engine, mock.Mock(), mine)
            self.assertEqual(json.loads(ei.status_path(self.engine).read_text(encoding='utf-8')), other)

    def log(self, *lines):
        ei.folder(self.engine).mkdir(parents=True, exist_ok=True)
        ei.log_path(self.engine).write_text('\n'.join(lines) + '\n', encoding='utf-8')

    def test_a_failed_check_is_told_from_its_cause_not_from_the_end_of_the_report_it_printed(self):
        printed = ['{'] + ['  "file_%d.py": "abc",' % i for i in range(200)] + ['}']
        self.log(ei.RUN_STARTED, '[11/12] Test GPU acceleration', '[10/12] Setup failed', '',
                 'Setup failed: RuntimeError: Failed step: kernels (exit code 1)', 'Required path missing (cache): None', '',
                 'Full step output:', *printed, 'All files retained. Logs: /x')
        text = ei.failure_text(self.engine)
        self.assertTrue(text.startswith('Failed step: kernels (exit code 1)\nRequired path missing (cache): None\n'), text[:200])
        self.assertTrue(text.endswith('All files retained. Logs: /x'))
        self.assertIn('\n\nFull step output:\n{', text)   # The redaction reads the whole report there.

    def test_only_the_last_run_says_why_it_failed(self):
        self.log(ei.RUN_STARTED, 'Setup failed: OSError: the first run', ei.RUN_STARTED, '[2/12] Install components', 'killed')
        self.assertEqual(ei.failure_text(self.engine), '[2/12] Install components\nkilled')
        self.log('Setup failed: OSError: a run of an earlier version')
        self.assertEqual(ei.failure_text(self.engine), 'OSError: a run of an earlier version')
        ei.log_path(self.engine).unlink()
        self.assertEqual(ei.failure_text(self.engine), '')

    def test_a_run_marks_where_it_begins_in_the_log(self):
        self.log('Setup failed: OSError: the first run')
        with mock.patch.object(ei.subprocess, 'Popen', return_value=running_child()):
            ei.start(self.engine)
        self.assertEqual(ei.log_path(self.engine).read_text(encoding='utf-8').splitlines()[-1], ei.RUN_STARTED)
        self.assertEqual(ei.failure_text(self.engine), '')

    def test_a_step_that_printed_very_much_keeps_its_cause_and_its_end(self):
        self.log('Setup failed: RuntimeError: Failed step: x (exit code 1)', *('line %d' % i for i in range(9000)), 'the end')
        lines = ei.failure_text(self.engine).splitlines()
        self.assertLess(len(lines), ei.FAILURE_LINES + 2)
        self.assertEqual((lines[0], lines[-1]), ('Failed step: x (exit code 1)', 'the end'))

    def test_a_garbage_record_is_read_as_if_there_were_none(self):
        (self.engine / 'launcher').mkdir(parents=True)
        (self.engine / 'launcher/engine-install.json').write_text('{not json', encoding='utf-8')
        self.assertEqual(ei.read(self.engine)['state'], 'absent')

    def test_start_runs_one_detached_process_and_not_a_second_while_it_runs(self):
        fake = running_child()
        with mock.patch.object(ei.subprocess, 'Popen', return_value=fake) as popen:
            first = ei.start(self.engine, 'python-x')
            second = ei.start(self.engine, 'python-x')
        self.assertEqual((first['state'], second['state']), ('installing', 'installing'))
        self.assertEqual(popen.call_count, 1)
        command = popen.call_args.args[0]
        self.assertEqual(command[:2], ['python-x', '-I'])
        self.assertEqual(command[-2:], [str(ei.Path(ei.__file__).resolve().parent.parent), str(self.engine)])
        self.assertEqual(popen.call_args.kwargs['cwd'], command[-2])
        env = popen.call_args.kwargs['env']
        self.assertEqual(env['FREEVIDEO_HOME'], str(self.engine))
        self.assertTrue(env['FREEVIDEO_PHASE_FILE'].endswith('engine-install-phase.json'))
        self.assertTrue(popen.call_args.kwargs.get('start_new_session') or os.name == 'nt')

    def test_the_computers_own_python_settings_do_not_reach_the_install(self):
        foreign = dict(PYTHONHOME='/other/python', PYTHONPATH='/other/packages', UV_CONSTRAINT='x', UV_EXTRA_INDEX_URL='http://more',
                       PIP_TARGET='/other/target', FREEVIDEO_UI_EVENTS='1')
        own = dict(PIP_INDEX_URL='https://packages.example/simple', UV_PYTHON_INSTALL_MIRROR='https://python.example')      # where to download from
        with mock.patch.dict(os.environ, foreign, HTTPS_PROXY='http://127.0.0.1:7890', **own), \
                mock.patch.object(ei.subprocess, 'Popen', return_value=running_child()) as popen:
            ei.start(self.engine, 'python-x', source=self.engine)
        env = popen.call_args.kwargs['env']
        self.assertEqual({name: env[name] for name in foreign if name in env}, dict(PYTHONPATH=str(self.engine)))
        self.assertEqual({name: env.get(name) for name in own}, own)
        self.assertEqual((env['HTTPS_PROXY'], env['FREEVIDEO_HOME']), ('http://127.0.0.1:7890', str(self.engine)))

    def test_the_record_is_written_before_the_process_starts(self):
        seen = []
        def popen(*args, **kwargs):
            seen.append(ei.read(self.engine)['state'])
            return running_child(1)
        with mock.patch.object(ei.subprocess, 'Popen', side_effect=popen):
            ei.start(self.engine, 'python-x')
        self.assertEqual(seen, ['installing'])

    def test_a_process_that_cannot_start_leaves_failed(self):
        with mock.patch.object(ei.subprocess, 'Popen', side_effect=OSError('no')):
            with self.assertRaises(OSError):
                ei.start(self.engine, 'python-x')
        self.assertEqual(ei.read(self.engine)['reason'], 'not_started')

    def test_trouble_before_the_process_starts_leaves_failed_not_installing(self):
        full = OSError(28, 'No space left on device')
        with mock.patch.object(ei, 'log_path', return_value=self.engine / 'no such folder' / 'x.log'), self.assertRaises(OSError):
            ei.start(self.engine, 'python-x')
        self.assertEqual((ei.read(self.engine)['state'], ei.read(self.engine)['reason']), ('failed', 'not_started'))
        with mock.patch('freevideo_engine.comfy_environment.isolated_environment', side_effect=full), self.assertRaises(OSError):
            ei.start(self.engine, 'python-x')
        self.assertEqual((ei.read(self.engine)['state'], ei.read(self.engine)['reason']), ('failed', 'not_started'))
        # Not even that fits on the disk.
        with mock.patch('freevideo_engine.comfy_environment.isolated_environment', side_effect=full), \
                mock.patch.object(ei, 'save', side_effect=[None, None, full]), self.assertRaises(OSError):
            ei.start(self.engine, 'python-x')
        self.assertEqual(ei.read(self.engine)['state'], 'absent')

    def test_the_command_runs_the_module_from_the_source_folder_alone(self):
        import subprocess
        code = ei.LAUNCH.replace('raise SystemExit(run(sys.argv[2], sys.argv[3:]))', 'print(run.__module__)')
        out = subprocess.run([sys.executable, '-I', '-c', code, str(ei.Path(ei.__file__).resolve().parent.parent), 'x'],
                             cwd=self.engine.parent, capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), 'freevideo_engine.engine_install', out.stderr)

    def test_start_does_nothing_for_a_finished_installation(self):
        self.write('machine.json', dict(ready=True))
        with mock.patch.object(ei.subprocess, 'Popen') as popen:
            self.assertEqual(ei.start(self.engine)['state'], 'ready')
        popen.assert_not_called()

    def test_a_failed_install_can_be_started_again(self):
        self.write('launcher/engine-install.json', dict(state='failed', reason='exit_1'))
        with mock.patch.object(ei.subprocess, 'Popen', return_value=running_child()) as popen:
            self.assertEqual(ei.start(self.engine)['state'], 'installing')
        popen.assert_called_once()

    def installer(self, **over):
        """A process of its own that stands for the install, holds setup.lock, and has written itself into the record."""
        (self.engine / 'launcher').mkdir(parents=True, exist_ok=True)
        code = ('import sys, time; sys.path.insert(0, sys.argv[1]); from freevideo_engine.locking import runtime_lock\n'
                'with runtime_lock(sys.argv[2], inherit=False):\n    print("held", flush=True); time.sleep(60)')
        root = str(Path(ei.__file__).resolve().parent.parent)
        child = subprocess.Popen([sys.executable, '-c', code, root, str(self.engine / 'setup.lock')], stdout=subprocess.PIPE)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        self.assertEqual(child.stdout.readline().strip(), b'held')
        self.write('launcher/engine-install.json', dict(dict(
            state='installing', pid=child.pid, started=processes.started_at(child.pid, shared=True)), **over))
        return child

    def test_cancel_ends_the_install_and_leaves_no_failure(self):
        child = self.installer()
        self.assertTrue(ei.stop(self.engine))
        self.assertIsNotNone(child.wait(5))
        self.assertEqual(ei.read(self.engine), dict(state='absent', step='', done=0, total=0, reason=None))

    def test_an_install_goes_on_when_its_starter_closes_and_can_still_be_cancelled(self):
        """The starter is a program of its own here, in a job that ends what is in it (as the launcher holds the page service)."""
        source, beat = str(Path(ei.__file__).resolve().parent.parent), self.engine / 'beat'
        self.engine.mkdir(parents=True, exist_ok=True)
        python = sys.executable
        if os.name == 'nt':         # as on a user's computer: the small python.exe of a virtual environment
            subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(self.engine / 'venv')], check=True, timeout=120)
            python = str(self.engine / 'venv' / 'Scripts' / 'python.exe')
        work = self.REPORTS + ('import time\n'
                               'while True: open(os.path.join(sys.argv[2], "beat"), "ab").write(b"."); time.sleep(.1)')
        starter = ('import sys; sys.path.insert(0, sys.argv[1]); from freevideo_engine import engine_install as ei\n'
                   'ei._hold_children(); ei.LAUNCH = sys.argv[4]\n'
                   'ei.start(sys.argv[2], sys.argv[3], source=sys.argv[1]); print("begun", flush=True); sys.stdin.read()')
        parent = subprocess.Popen([sys.executable, '-c', starter, source, str(self.engine), python, work],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(parent.stdout.close)
        self.addCleanup(parent.stdin.close)
        self.addCleanup(parent.wait)
        self.addCleanup(parent.kill)
        self.addCleanup(lambda: ei.stop(self.engine))
        self.assertEqual(parent.stdout.readline().strip(), b'begun')

        def grows(seconds=20):
            before, until = beat.stat().st_size if beat.is_file() else 0, time.monotonic() + seconds
            while time.monotonic() < until:
                if beat.is_file() and beat.stat().st_size > before:
                    return True
                time.sleep(.05)
            return False
        self.assertTrue(grows())
        parent.kill()               # closed, however: its job ends with it
        parent.wait(10)
        time.sleep(1)
        self.assertTrue(grows(5), 'the install ended with its starter')
        self.assertEqual(ei.read(self.engine)['state'], 'installing')
        self.assertTrue(ei.stop(self.engine))
        self.assertFalse(grows(1.5), 'the install went on after Cancel')
        self.assertEqual(ei.read(self.engine)['state'], 'absent')

    def test_cancel_ends_a_download_the_install_started(self):
        # curl is a plain child (network.curl_process): it would go on writing to the file the next install continues.
        (self.engine / 'launcher').mkdir(parents=True, exist_ok=True)
        code = ('import sys, time; sys.path.insert(0, sys.argv[1]); from freevideo_engine import engine_install, network\n'
                'engine_install._hold_children()\n'
                'print(network.curl_process([sys.executable, "-c", "import time; time.sleep(60)"]).pid, flush=True); time.sleep(60)')
        flags = dict(creationflags=processes.APART & ~processes.OUT_OF_JOB) if os.name == 'nt' else dict(start_new_session=True)
        child = subprocess.Popen([sys.executable, '-c', code, str(Path(ei.__file__).resolve().parent.parent)],
                                 stdout=subprocess.PIPE, **flags)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        curl = int(child.stdout.readline())
        created = processes.started_at(curl, shared=True)
        self.addCleanup(ei._end, curl, created)
        self.assertIsNotNone(created)
        self.write('launcher/engine-install.json', dict(
            state='installing', pid=child.pid, started=processes.started_at(child.pid, shared=True)))
        self.assertTrue(ei.stop(self.engine))
        until = time.monotonic() + 10
        while running(curl, created) and time.monotonic() < until:
            time.sleep(.05)
        self.assertFalse(running(curl, created))

    @unittest.skipIf(os.name == 'nt', 'with a stand-in for the system: the test above uses the real one')
    def test_on_windows_the_install_and_what_it_starts_are_in_one_job(self):
        from freevideo_engine import win32
        job, lib = mock.Mock(), mock.Mock()
        self.addCleanup(setattr, ei, '_own_job', None)
        with mock.patch.object(ei, 'os', mock.Mock(wraps=os)) as system, mock.patch.object(win32, 'Job', return_value=job), \
                mock.patch.object(win32, 'kernel32', return_value=lib):
            system.name = 'nt'
            ei._hold_children()
            ei._hold_children()
        job.assign.assert_called_once_with(lib.GetCurrentProcess())
        job.close.assert_not_called()
        self.assertIs(ei._own_job, job)

    @unittest.skipIf(os.name == 'nt', 'with a stand-in for the system')
    def test_an_install_goes_on_where_the_system_refuses_a_job(self):
        from freevideo_engine import win32
        job = mock.Mock()
        job.assign.side_effect = PermissionError(13, 'Access is denied')
        with mock.patch.object(ei, 'os', mock.Mock(wraps=os)) as system, mock.patch.object(win32, 'Job', return_value=job), \
                mock.patch.object(win32, 'kernel32'), self.assertLogs(level='WARNING'):
            system.name = 'nt'
            ei._hold_children()
        job.close.assert_called_once_with()
        self.assertIsNone(ei._own_job)

    def test_a_page_that_asks_while_the_install_ends_never_sees_a_failure(self):
        self.installer()
        seen, end = [], ei._end
        def ending(*args):
            done = end(*args)
            seen.append(ei.read(self.engine)['state'])
            return done
        with mock.patch.object(ei, '_end', ending):
            self.assertTrue(ei.stop(self.engine))
        self.assertEqual(seen, ['absent'])

    def test_cancel_never_ends_the_program_that_wrote_the_first_record(self):
        # Until the install has written itself, the process id is the launcher's or the page service's.
        self.write('launcher/engine-install.json', dict(state='installing', pid=os.getpid()))
        with mock.patch.object(ei, '_end') as end:
            self.assertFalse(ei.stop(self.engine, wait=.2))
        end.assert_not_called()
        self.assertEqual(ei.read(self.engine)['state'], 'installing')
        own = processes.started_at(os.getpid(), shared=True)
        self.assertFalse(ei._end(os.getpid(), own))

    def test_a_process_that_was_given_the_id_later_is_left_alone(self):
        child = self.installer(started=1)
        self.assertTrue(ei.stop(self.engine, release=.2))
        self.assertIsNone(child.poll())

    def test_an_install_that_could_not_be_ended_stays_on_the_record(self):
        child = self.installer()
        with mock.patch.object(ei, '_end', return_value=False):
            self.assertFalse(ei.stop(self.engine))
        self.assertEqual(ei.read(self.engine)['state'], 'installing')
        self.assertIsNone(child.poll())

    def test_cancel_waits_until_the_folder_is_free(self):
        self.installer()
        self.assertTrue(ei.stop(self.engine))
        from freevideo_engine.locking import runtime_lock
        with runtime_lock(self.engine / 'setup.lock', inherit=False):
            pass

    def test_cancel_ends_the_install_on_a_full_drive(self):
        import errno
        child = self.installer()
        with mock.patch.object(ei, 'save', side_effect=OSError(errno.ENOSPC, 'No space left on device')):
            self.assertTrue(ei.stop(self.engine))
        self.assertIsNotNone(child.wait(5))
        self.assertEqual(ei.read(self.engine)['state'], 'absent')     # nothing left that a page would start again

    def test_a_folder_still_held_after_the_cancel_is_written_to_the_log(self):
        self.installer()
        with mock.patch.object(ei, '_released', return_value=False), self.assertLogs(level='WARNING') as log:
            self.assertTrue(ei.stop(self.engine))
        self.assertIn('still holds the folder', log.output[0])

    def test_an_install_that_finished_as_it_was_cancelled_is_ready(self):
        self.write('launcher/engine-install.json', dict(state='absent'))
        self.write('machine.json', dict(ready=True))
        self.assertEqual(ei.read(self.engine)['state'], 'ready')

    def test_the_install_writes_when_it_was_created(self):
        seen = []
        def main(*_):
            seen.append(ei._installer(self.engine))
            return 1
        with mock.patch('freevideo_engine.bootstrap.main', side_effect=main):
            ei.run(self.engine)
        self.assertEqual(seen, [(os.getpid(), processes.started_at(os.getpid(), shared=True))])

    def run_with(self, code, ready):
        with mock.patch('freevideo_engine.bootstrap.main', return_value=code) as main, \
                mock.patch.object(ei, 'installed', return_value=ready):
            result = ei.run(self.engine)
        return result, main, json.loads((self.engine / 'launcher/engine-install.json').read_text(encoding='utf-8'))

    def test_the_process_asks_for_the_engine_only_and_records_ready(self):
        result, main, record = self.run_with(0, True)
        arguments = main.call_args_list[0].args[0]
        self.assertEqual(arguments[arguments.index('--only') + 1], 'engine')
        self.assertIn('--no-launch', arguments)
        self.assertEqual((result, record['state']), (0, 'ready'))

    def registering(self, plan):
        calls = []
        def main(arguments):
            calls.append(arguments)
            if '--plan' in arguments:
                print(json.dumps(plan))
            return 0
        with mock.patch('freevideo_engine.bootstrap.main', side_effect=main), mock.patch.object(ei, 'installed', return_value=True):
            ei.run(self.engine)
        return calls

    def test_models_already_in_place_are_recorded_after_the_engine(self):
        calls = self.registering(dict(errors=[], model_download_bytes=0))
        self.assertEqual(len(calls), 3)
        self.assertNotIn('--only', calls[2])

    def test_a_plan_that_downloads_or_fails_leaves_the_engine_only_record(self):
        self.assertEqual(len(self.registering(dict(errors=[], model_download_bytes=5))), 2)
        self.assertEqual(len(self.registering(dict(errors=['x'], model_download_bytes=0))), 2)

    def test_a_setup_that_failed_is_recorded_with_its_exit_code(self):
        result, _, record = self.run_with(3, False)
        self.assertEqual((result, record['state'], record['reason']), (3, 'failed', 'exit_3'))

    def test_a_setup_that_ended_well_without_a_ready_record_is_failed(self):
        result, _, record = self.run_with(0, False)
        self.assertEqual((result, record['state'], record['reason']), (1, 'failed', 'setup_failed'))

    def test_the_installer_writes_each_step_to_the_phase_file_and_survives_an_unwritable_one(self):
        import io
        from freevideo_engine.terminal_ui import TerminalUI
        target = self.engine / 'launcher' / 'engine-install-phase.json'
        ui = TerminalUI('t', plain=True, stream=io.StringIO())
        with mock.patch.dict(os.environ, FREEVIDEO_PHASE_FILE=str(target)):
            ui.phase('Install packages', 2, 7)
            self.assertEqual({k: json.loads(target.read_text(encoding='utf-8'))[k] for k in ('step', 'done', 'total')},
                             dict(step='Install packages', done=2, total=7))
            with mock.patch.dict(os.environ, FREEVIDEO_PHASE_FILE=str(self.engine)):   # a folder: cannot be written
                ui.phase('Next', 3, 7)
        ui.phase('No file named', 4, 7)


def running_child(pid=None):
    """What Popen gives for an install that goes on."""
    return mock.Mock(pid=pid or os.getpid(), wait=threading.Event().wait)


@unittest.skipIf(os.name == 'nt', 'POSIX process table')
class KilledInstallTests(unittest.TestCase):
    def test_an_install_killed_by_the_system_is_shown_as_stopped(self):
        # The launcher that started it is its parent: uncollected, a killed install still answered as running.
        import signal
        with tempfile.TemporaryDirectory() as folder:
            child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
            ei._write(Path(folder), 'installing', pid=child.pid)
            self.assertEqual(ei.read(folder)['state'], 'installing')
            os.kill(child.pid, signal.SIGKILL)
            os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)   # it has ended and is not collected yet
            row = ei.read(folder)
            self.assertEqual((row['state'], row['reason']), ('failed', 'stopped'))
            child.wait()


if __name__ == '__main__':
    unittest.main()
