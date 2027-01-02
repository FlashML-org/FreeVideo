"""The deployed source's own bytecode: written once, after the page is open, and never a reason to run other code."""
import errno
import hashlib
import importlib.util
import json
import marshal
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from freevideo_engine import comfy_launcher_runtime as launcher, desktop_runtime, engine_bytecode, processes, source_bytecode, startup_work, version_cleanup
from freevideo_engine.tasks.activity import Activity

FILES = {'freevideo_engine/__init__.py': '', 'freevideo_engine/one.py': "VALUE = 'one'\n",
         'freevideo_engine/tasks/__init__.py': '', 'freevideo_engine/tasks/two.py': "VALUE = 'two'\n",
         'freevideo_source_bootstrap.py': "VALUE = 'top'\n", 'scripts/windows_app.py': "VALUE = 'script'\n",
         'web/index.html': '<html></html>'}
HEADER = 16


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        # In this process the priority could not be raised again.
        self.enterContext(patch('freevideo_engine.precompile.lower_priority'))

    def deployed(self, files=FILES, parent='engine/launcher/source', name='2026.12.22.1-%s'):
        rows = {relative: hashlib.sha256(text.encode()).hexdigest() for relative, text in files.items()}
        identity = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:16]
        folder = self.root / parent / (name % identity if '%' in name else name)
        for relative, text in files.items():
            (folder / relative).parent.mkdir(parents=True, exist_ok=True)
            (folder / relative).write_bytes(text.encode())
        (folder / 'launcher-source.json').write_text(json.dumps(dict(version='2026.12.22.1', sha256=rows)), encoding='utf-8')
        return folder

    def damage(self, folder, change, name='freevideo_engine/one.py'):
        path = source_bytecode.compiled(folder / name)
        path.write_bytes(change(path.read_bytes()))

    def files(self):
        return {path.relative_to(self.root).as_posix(): (path.stat().st_mtime_ns, path.stat().st_ino)
                for path in self.root.rglob('*') if path.is_file()}

    def value(self, folder, module='freevideo_engine.one'):
        """What a new process started as FreeVideo starts its own reads from a module."""
        done = subprocess.run([sys.executable, '-I', '-B', '-c',
                               'import importlib, sys; sys.path.insert(0, sys.argv[1]); '
                               'print(importlib.import_module(sys.argv[2]).VALUE)', str(folder), module],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def child(self, folder):
        process = subprocess.Popen(processes.module_command('freevideo_engine.source_bytecode', folder),
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def assertWhole(self, folder):
        """Every file under a name Python reads holds its module's bytecode, and nothing but .pyc was left."""
        for path in folder.rglob('__pycache__/*'):
            self.assertEqual(path.suffix, '.pyc')
            if '.part-' not in path.name:
                data = path.read_bytes()
                source = path.parent.parent / (path.name.split('.')[0] + '.py')
                self.assertEqual(data[8:HEADER], importlib.util.source_hash(source.read_bytes()))
                marshal.loads(data[HEADER:])


class CompileTests(Case):
    def test_a_later_start_reads_what_was_written(self):
        folder = self.deployed()
        self.assertEqual(source_bytecode.main(folder), 0)
        path = source_bytecode.compiled(folder / 'freevideo_engine/one.py')
        path.write_bytes(path.read_bytes()[:HEADER] + marshal.dumps(compile("VALUE = 'read'", 'one.py', 'exec')))
        self.assertEqual(self.value(folder), 'read')

    def test_a_module_replaced_with_the_same_size_and_time_runs_as_it_is_now(self):
        folder = self.deployed()
        source_bytecode.main(folder)
        path = folder / 'freevideo_engine/one.py'
        before = path.stat()
        path.write_bytes(b"VALUE = 'new'\n")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual((path.stat().st_size, path.stat().st_mtime_ns), (before.st_size, before.st_mtime_ns))
        self.assertEqual(self.value(folder), 'new')

    def test_a_second_run_writes_nothing_and_starts_no_process(self):
        folder = self.deployed()
        source_bytecode.main(folder)
        before = self.files()
        self.assertEqual(source_bytecode.main(folder), 0)
        with patch.object(processes, 'popen') as popen:
            self.assertFalse(source_bytecode.compile_when_quiet(folder, lambda: False, delay=0))
        popen.assert_not_called()
        self.assertEqual(self.files(), before)

    def test_a_file_put_back_is_compiled_again_and_the_others_are_not(self):
        folder = self.deployed()
        source_bytecode.main(folder)
        before = self.files()
        path = folder / 'freevideo_engine/one.py'
        os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 10**9))
        source_bytecode.main(folder)
        after = self.files()
        changed = {name for name in after if after[name] != before.get(name)}
        self.assertEqual(changed, {item.relative_to(self.root).as_posix() for item in (path, source_bytecode.compiled(path))})

    def test_only_the_bytecode_of_the_recorded_modules_is_written(self):
        folder = self.deployed()
        (folder / 'freevideo_engine/mine.py').write_text('VALUE = 1\n')
        before = self.files()
        source_bytecode.main(folder)
        after = self.files()
        self.assertEqual({name: after[name] for name in before}, before)
        expected = {source_bytecode.compiled(folder / name).relative_to(self.root).as_posix()
                    for name in FILES if name.endswith('.py') and not name.startswith('scripts/')}
        self.assertEqual(set(after) - set(before), expected)

    def test_other_folders_are_left_alone(self):
        app = 'FreeVideo.app/Contents/Resources'
        for parent, name in (('checkouts', 'FreeVideo'), (app, 'engine-source'), ('launcher/source-overlay', '0.7.8-%s'),
                             ('envs/page/site-packages', 'packages-%s')):
            with self.subTest(parent):
                self.assertEqual(source_bytecode.modules(self.deployed(parent=parent, name=name)), [])
        folder = self.deployed()
        (folder / 'launcher-source.json').unlink()
        self.assertEqual(source_bytecode.modules(folder), [])

    def test_a_record_cannot_name_a_module_outside_its_folder(self):
        (self.root / 'engine/launcher').mkdir(parents=True)
        (self.root / 'engine/launcher/other.py').write_text('')
        folder = self.deployed()
        record = folder / 'launcher-source.json'
        rows = json.loads(record.read_text())['sha256']
        record.write_text(json.dumps(dict(sha256=dict(rows, **{'freevideo_engine/../../../other.py': 'x'}))))
        self.assertFalse([path for path in source_bytecode.modules(folder) if path.name == 'other.py'])


class NowTests(Case):
    """The last step of an installation or an update."""
    CODE = Path(source_bytecode.__file__).parents[1]

    def test_the_first_start_after_it_reads_what_was_written(self):
        folder = self.deployed()
        self.assertTrue(source_bytecode.compile_now(folder, sys.executable, code=self.CODE))
        self.assertTrue(all(map(source_bytecode.current, source_bytecode.modules(folder))))
        self.assertWhole(folder)
        with patch.object(processes, 'popen') as popen:
            self.assertTrue(source_bytecode.compile_now(folder, sys.executable))
        popen.assert_not_called()

    def test_one_that_takes_too_long_or_is_cancelled_is_ended_and_the_rest_follows_later(self):
        folder = self.deployed()
        for options in (dict(limit=0), dict(cancelled=lambda: True)):
            started, real = [], processes.popen
            with patch.object(processes, 'popen', side_effect=lambda *a, **k: started.append(real(*a, **k)) or started[-1]):
                self.assertFalse(source_bytecode.compile_now(folder, sys.executable, code=self.CODE, **options))
            self.assertTrue(started and all(process.poll() is not None for process in started))
        self.assertWhole(folder)
        self.assertEqual(source_bytecode.main(folder), 0)
        self.assertTrue(all(map(source_bytecode.current, source_bytecode.modules(folder))))

    def test_a_python_that_does_not_start_leaves_the_installation_as_it_is(self):
        folder = self.deployed()
        before = self.files()
        self.assertFalse(source_bytecode.compile_now(folder, str(self.root / 'no-python')))
        self.assertEqual(self.files(), before)


class FailureTests(Case):
    def many(self):
        body = ''.join('def f%d(a, b):\n    return [a * %d + b for a in range(b)]\n' % (n, n) for n in range(150))
        return self.deployed(dict(FILES, **{'freevideo_engine/m%03d.py' % n: body for n in range(150)}))

    def test_killed_half_way_leaves_whole_files_and_the_next_run_does_the_rest(self):
        folder = self.many()
        process = self.child(folder)
        first = source_bytecode.compiled(source_bytecode.modules(folder)[3])
        until = time.monotonic() + 60
        while not first.exists() and time.monotonic() < until:
            time.sleep(.002)
        process.kill()
        process.wait()
        self.assertTrue(first.exists())
        self.assertFalse(all(map(source_bytecode.current, source_bytecode.modules(folder))), 'It ended before it was stopped')
        self.assertWhole(folder)
        self.assertEqual(self.value(folder), 'one')
        # What a run stopped while writing leaves: gone after the next one, and no reason to keep an old version.
        waiting = next(path for path in source_bytecode.modules(folder) if not source_bytecode.current(path))
        left = source_bytecode.compiled(waiting).with_name(source_bytecode.compiled(waiting).stem + '.part-0123abcd.pyc')
        left.parent.mkdir(exist_ok=True)
        left.write_bytes(b'half')
        self.assertTrue(version_cleanup.unchanged_source(folder))
        self.assertEqual(source_bytecode.main(folder), 0)
        self.assertTrue(all(map(source_bytecode.current, source_bytecode.modules(folder))))
        self.assertEqual([path.name for path in folder.rglob('*.part-*')], [])
        self.assertWhole(folder)

    def test_two_at_once_leave_whole_files(self):
        folder = self.many()
        for process in [self.child(folder), self.child(folder)]:
            process.wait(120)
        self.assertWhole(folder)
        source_bytecode.main(folder)
        self.assertTrue(all(map(source_bytecode.current, source_bytecode.modules(folder))))
        self.assertEqual(self.value(folder), 'one')

    @unittest.skipIf(os.name == 'nt' or hasattr(os, 'geteuid') and os.geteuid() == 0, 'this user can write anywhere')
    def test_a_read_only_folder_stays_as_it_is_and_opens(self):
        folder = self.deployed()
        before = self.files()
        places = [folder, *(path for path in folder.rglob('*') if path.is_dir())]
        for path in places:
            path.chmod(0o555)
        try:
            self.assertEqual(source_bytecode.main(folder), 1)
            self.assertEqual(self.files(), before)
            self.assertEqual(self.value(folder), 'one')
        finally:
            for path in places:
                path.chmod(0o755)

    def test_a_full_disk_ends_it_after_a_few_modules_and_leaves_nothing(self):
        folder = self.deployed()
        full = Mock(side_effect=OSError(errno.ENOSPC, 'No space left on device'))
        with patch.object(source_bytecode.os, 'fsync', full):
            self.assertEqual(source_bytecode.main(folder), 1)
        self.assertEqual(full.call_count, source_bytecode.FAILURES)
        self.assertEqual(list(folder.rglob('*.pyc')), [])
        self.assertEqual(self.value(folder), 'one')


class AcceptedTests(Case):
    def test_the_damage_check_the_next_update_and_the_clean_up_accept_a_compiled_folder(self):
        # A folder as materialize_source writes it, and the same files again: it is reused, not written beside.
        bundle = self.root / 'bundle'
        for name, text in FILES.items():
            (bundle / name).parent.mkdir(parents=True, exist_ok=True)
            (bundle / name).write_text(text, encoding='utf-8')
        self.enterContext(patch.object(desktop_runtime, 'source_files', lambda root: sorted(
            path for path in Path(root).rglob('*') if path.is_file() and path.suffix != '.pyc' and path.name != 'launcher-source.json')))
        folder = desktop_runtime.materialize_source(bundle, self.root / 'engine/launcher/source')
        self.assertEqual(source_bytecode.main(folder), 0)
        self.assertTrue(source_bytecode.current(folder / 'freevideo_engine/one.py'))
        self.assertFalse(desktop_runtime.source_damaged(folder))
        self.assertTrue(desktop_runtime.compare_source(bundle, folder))
        self.assertTrue(version_cleanup.unchanged_source(folder))
        self.assertEqual(desktop_runtime.materialize_source(bundle, folder.parent), folder)

    def test_bytecode_is_no_source_file_of_a_deployment_or_an_update(self):
        for name in ('pyproject.toml', 'freevideo_engine/one.py', 'freevideo_engine/__pycache__/one.cpython-312.pyc'):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text('')
        self.assertFalse([path for path in desktop_runtime.source_files(self.root) if path.suffix == '.pyc'])


class RemoveTests(Case):
    def test_only_what_was_compiled_from_the_recorded_modules_goes(self):
        folder = self.deployed()
        source_bytecode.main(folder)
        ours = {path.relative_to(self.root).as_posix() for path in folder.rglob('*.pyc')}
        cache = folder / 'freevideo_engine/__pycache__'
        for name in ('one.cpython-313.pyc', 'one.cpython-312.part-0123abcd.pyc'):
            (cache / name).write_bytes(b'x')
        for name in ('mine.cpython-312.pyc', 'one.txt'):
            (cache / name).write_bytes(b'x')
        other = folder / 'web/__pycache__/one.cpython-312.pyc'
        other.parent.mkdir()
        other.write_bytes(b'x')
        before = set(self.files())
        self.assertEqual(source_bytecode.remove(folder), len(ours) + 2)
        self.assertEqual(before - set(self.files()), ours | {(cache / name).relative_to(self.root).as_posix() for name in (
            'one.cpython-313.pyc', 'one.cpython-312.part-0123abcd.pyc')})
        self.assertEqual(source_bytecode.remove(folder), 0)

    def test_a_checkout_an_environment_and_an_app_keep_theirs(self):
        for parent, name in (('checkouts', 'FreeVideo'), ('envs/page/site-packages', 'packages-%s'),
                             ('FreeVideo.app/Contents/Resources', 'engine-source')):
            with self.subTest(parent):
                kept = self.deployed(parent=parent, name=name) / 'freevideo_engine/__pycache__/one.cpython-312.pyc'
                kept.parent.mkdir()
                kept.write_bytes(b'x')
                self.assertEqual(source_bytecode.remove(kept.parents[2]), 0)
                self.assertTrue(kept.exists())

    @unittest.skipIf(os.name == 'nt', 'a link needs a privilege there')
    def test_a_folder_that_leads_elsewhere_is_not_followed(self):
        folder = self.deployed()
        elsewhere = self.root / 'elsewhere/one.cpython-312.pyc'
        elsewhere.parent.mkdir()
        elsewhere.write_bytes(b'x')
        (folder / 'freevideo_engine/__pycache__').symlink_to(elsewhere.parent)
        self.assertEqual(source_bytecode.remove(folder), 0)
        self.assertTrue(elsewhere.exists())

    @unittest.skipIf(os.name == 'nt' or hasattr(os, 'geteuid') and os.geteuid() == 0, 'this user can write anywhere')
    def test_files_that_cannot_be_deleted_count_as_none(self):
        folder = self.deployed()
        source_bytecode.main(folder)
        places = list(folder.rglob('__pycache__'))
        for path in places:
            path.chmod(0o555)
        try:
            self.assertEqual(source_bytecode.remove(folder), 0)
        finally:
            for path in places:
                path.chmod(0o755)


PAGE = """import os, pathlib, time
from .one import VALUE
pathlib.Path(os.environ['PAGE_OPENED']).write_text(VALUE)
time.sleep(100)
"""


class StartAgainTests(Case):
    """The launcher's own start of a real process, whose page is a few lines."""
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, FREEVIDEO_PAGE_ENVIRONMENT='off'))
        self.opened = self.root / 'opened'

    def controller(self, files=()):
        self.source = self.deployed(dict(FILES, **{'freevideo_engine/page_service.py': PAGE}, **dict(files)))
        self.assertEqual(source_bytecode.main(self.source), 0)
        self.engine, comfy = self.root / 'engine', self.root / 'FreeVideo-files'
        comfy.mkdir()
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        controller = launcher.Controller(self.source, child_environment=lambda: dict(os.environ, PAGE_OPENED=str(self.opened)))
        controller.selection = dict(root=str(comfy), engine=str(self.engine), source=str(self.source), ready=True,
                                    url='http://127.0.0.1:%d' % port, python=sys.executable)
        answer = dict(status='freevideo', comfy_root=str(comfy), engine_root=str(self.engine), source=str(self.source))
        self.enterContext(patch.object(launcher, 'server_info',
                                       lambda *_, **__: answer if self.opened.exists() else dict(status='offline')))
        self.enterContext(patch.object(controller, 'ensure_shortcut'))
        self.addCleanup(lambda: controller.server and controller.server.poll() is None and processes.stop(controller.server, grace=6))
        return controller

    def starts(self):
        return len(list((self.engine / 'launcher/comfy-runs').iterdir()))

    def bytecode(self):
        return list(self.source.rglob('*.pyc'))

    def test_a_damaged_compiled_module_opens_at_the_second_start(self):
        abort = marshal.dumps(compile('import os; os.abort()', 'one.py', 'exec'))
        for name, change in (('one byte', lambda data: data[:HEADER] + b'\xff' + data[HEADER + 1:]),
                             ('cut in half', lambda data: data[:HEADER + (len(data) - HEADER) // 2]),
                             ('ends the process', lambda data: data[:HEADER] + abort)):
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                self.root = Path(folder).resolve()
                self.opened = self.root / 'opened'
                controller = self.controller()
                self.damage(self.source, change)
                try:
                    controller._connect_pages()
                    self.assertEqual((controller.state['status'], self.starts()), ('open', 2))
                    self.assertEqual(self.opened.read_text(), 'one')
                    self.assertEqual(self.bytecode(), [])
                finally:
                    processes.stop(controller.server, grace=6)

    def test_a_damaged_library_opens_at_the_second_start_and_after_a_power_cut_at_the_first(self):
        for name, stopped, starts in (('damaged', False, 2), ('the computer stopped', True, 1)):
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                self.root = Path(folder).resolve()
                self.opened = self.root / 'opened'
                packages = self.root / 'engine/envs/unified/lib/python3/site-packages'
                packages.mkdir(parents=True)
                (packages / 'a_library.py').write_text("VALUE = 'the library'\n")
                with patch('freevideo_engine.precompile.lower_priority'):
                    self.assertEqual(engine_bytecode.main(str(self.root / 'engine')), 0)
                compiled = source_bytecode.compiled(packages / 'a_library.py')
                data = compiled.read_bytes()
                compiled.write_bytes(data[:HEADER + (len(data) - HEADER) // 2])
                controller = self.controller({'freevideo_engine/one.py': 'import sys\nsys.path.insert(0, %r)\nfrom a_library import VALUE\n' % str(packages)})
                written = engine_bytecode.read(self.engine)['written']
                try:
                    with patch('psutil.boot_time', return_value=written + (30 if stopped else -9000)):
                        controller._connect_pages()
                    self.assertEqual((controller.state['status'], self.starts()), ('open', starts))
                    self.assertEqual(self.opened.read_text(), 'the library')
                    self.assertFalse(compiled.exists())
                finally:
                    processes.stop(controller.server, grace=6)

    def test_a_damaged_module_of_the_source_goes_its_own_way_without_one_more_start(self):
        controller = self.controller()
        (self.source / 'freevideo_engine/one.py').write_text('VALUE = (', encoding='utf-8')
        with self.assertRaises(launcher.BrokenCodeExit):
            controller._connect_pages()
        self.assertEqual(self.starts(), 1)

    def test_a_start_that_fails_without_its_compiled_modules_too_is_the_last(self):
        controller = self.controller({'freevideo_engine/one.py': "raise RuntimeError('the reason')\n"})
        with self.assertRaisesRegex(RuntimeError, 'the reason'):
            controller._connect_pages()
        self.assertEqual((self.starts(), self.bytecode()), (2, []))
        with self.assertRaisesRegex(RuntimeError, 'the reason'):   # nothing compiled is there now: one start, as ever
            controller._connect_pages()
        self.assertEqual(self.starts(), 3)

    def test_compiled_modules_that_come_back_do_not_make_a_third_start(self):
        controller = self.controller({'freevideo_engine/one.py': "raise RuntimeError('the reason')\n"})
        with patch.object(source_bytecode, 'remove', return_value=1) as remove, self.assertRaisesRegex(RuntimeError, 'the reason'):
            controller._connect_pages()
        self.assertEqual((self.starts(), remove.call_count), (2, 1))


class RepairTests(Case):
    def test_repair_deletes_them_before_anything_runs_the_source_and_a_check_keeps_them(self):
        class Reached(Exception):
            pass
        for repair in (True, False):
            with self.subTest(repair=repair):
                folder = self.deployed()
                source_bytecode.main(folder)
                seen = []

                def setup(source, *_):
                    seen.append(len(list(folder.rglob('*.pyc'))))
                    if source == folder:
                        raise Reached
                    return Mock()
                controller = launcher.Controller(self.deployed(parent='launcher/source'))
                with patch.object(launcher, 'materialize_source', return_value=folder), \
                        patch.object(launcher, 'Setup', setup), self.assertRaises(Reached):
                    controller._inspect(dict(new_comfy=True, destination=str(self.root / 'new'), repair=repair))
                self.assertEqual(seen, [5, 0 if repair else 5])


class QuietTests(Case):
    def test_it_waits_for_quiet_and_compiles_in_a_process_of_its_own(self):
        folder = self.deployed()
        seen = iter([True, True])
        busy = Mock(side_effect=lambda: next(seen, False))
        self.assertTrue(source_bytecode.compile_when_quiet(folder, busy, delay=.05))
        self.assertGreater(busy.call_count, 2)
        self.assertTrue(all(map(source_bytecode.current, source_bytecode.modules(folder))))

    def test_it_gives_way_to_a_video_and_goes_on_after_it(self):
        register = Activity()
        started = []

        def popen(command, **options):
            process = Mock()
            process.poll.side_effect = [None, 0] if started else lambda: None
            started.append(process)
            if len(started) == 1:
                token = register.begin('video')
                stopped.side_effect = lambda *_, **__: register.end(token)
            return process
        with patch.object(processes, 'popen', popen), patch.object(processes, 'stop') as stopped, \
                patch('freevideo_engine.tasks.activity.ACTIVITY', register), patch.object(source_bytecode, 'POLL', .01):
            self.assertTrue(source_bytecode.compile_when_quiet(self.deployed(), startup_work.busy, delay=.02))
        stopped.assert_called_once_with(started[0], grace=source_bytecode.STOP_GRACE)
        self.assertEqual(len(started), 2)

    def test_it_is_gone_before_packages_are_replaced_and_starts_again_after_that(self):
        started, installing, ends = [], [False], threading.Event()

        def popen(command, **options):
            process = Mock()
            process.poll.side_effect = lambda: 0 if ends.is_set() or process.stopped else None
            process.stopped = False
            started.append((process, installing[0]))
            return process
        with patch.object(processes, 'popen', popen), patch.object(source_bytecode, 'POLL', .01), \
                patch.object(processes, 'stop', side_effect=lambda process, grace: setattr(process, 'stopped', True)) as stopped:
            self.addCleanup(setattr, source_bytecode._Now, 'held', staticmethod(lambda: False))
            work = threading.Thread(target=source_bytecode.run_when_quiet, args=(lambda: popen(()), lambda: False), kwargs=dict(delay=.05))
            work.start()
            self.addCleanup(work.join)
            self.addCleanup(ends.set)
            self.wait(lambda: started)
            source_bytecode.give_way(lambda: installing[0])
            installing[0] = True
            self.assertTrue(started[0][0].stopped)          # when it returns, not some time after it
            time.sleep(.4)
            self.assertEqual(len(started), 1)
            installing[0] = False
            self.wait(lambda: len(started) == 2)
            ends.set()
            work.join(10)
        self.assertFalse(work.is_alive())
        self.assertEqual((len(started), started[1][1], stopped.call_count), (2, False, 1))

    def wait(self, done):
        end = time.monotonic() + 10
        while not done():
            self.assertLess(time.monotonic(), end)
            time.sleep(.01)

    def test_the_page_starts_it_and_a_failure_is_silent(self):
        with patch.object(source_bytecode, 'compile_when_quiet', side_effect=OSError('no process')) as compile_, \
                patch.object(startup_work, 'video_ready', lambda: True), \
                patch.object(startup_work.comfy_bridge, 'installation', side_effect=RuntimeError('no engine')):
            startup_work.compiled_modules()
        compile_.assert_called_once_with(startup_work.comfy_bridge.source_root(), startup_work.busy)


if __name__ == '__main__':
    unittest.main()
