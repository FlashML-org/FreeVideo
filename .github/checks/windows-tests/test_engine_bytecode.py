"""The libraries of an installation are compiled once, and what is compiled is never another version's."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

from freevideo_engine import engine_bytecode, source_bytecode, startup_work

SITE = 'envs/unified/lib/python3/site-packages'


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.module('lib_a.py', 'VALUE = 1\n')
        self.module('pack/__init__.py', '')
        self.module('pack/part.py', 'VALUE = 2\n')
        (self.root / SITE / 'lib_a-1.0.dist-info').mkdir()

    def module(self, name, text):
        path = self.root / SITE / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def run_main(self, *arguments):
        with patch('freevideo_engine.precompile.lower_priority', os.getpid):       # on Windows it is sent to other processes, which a mock cannot be
            return engine_bytecode.main(str(self.root), *arguments)

    def value(self, name='lib_a', *, verbose=False):
        """What a new Python reads, started as the engine is."""
        code = 'import importlib,sys;print(importlib.import_module(sys.argv[1]).VALUE)'
        done = subprocess.run([sys.executable, '-B', *(['-v'] if verbose else []), '-c', code, name], text=True, capture_output=True,
                              env=dict(os.environ, PYTHONPATH=str(self.root / SITE)), check=True)
        return done.stderr if verbose else done.stdout.strip()


class CompiledTest(Base):
    def test_a_new_process_reads_what_was_compiled(self):
        self.assertIn('code object from', self.value(verbose=True))
        self.assertEqual(self.run_main(), 0)
        said = self.value(verbose=True)
        self.assertIn('matches', said)
        self.assertNotIn("code object from '%s'" % (self.root / SITE / 'lib_a.py'), said)
        self.assertEqual(self.value('pack.part'), '2')

    def test_a_replaced_package_runs_as_it_is_now(self):
        self.run_main()
        path = self.root / SITE / 'lib_a.py'
        path.write_text('VALUE = 3\n')      # the same size, a new time, as an installer leaves it
        os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 5))
        self.assertEqual(self.value(), '3')
        self.assertFalse(engine_bytecode.current(path))

    def test_a_source_replaced_while_it_is_compiled_leaves_nothing(self):
        path = self.root / SITE / 'lib_a.py'
        put = source_bytecode.put

        def replaced(target, data, **options):
            put(target, data, **options)
            path.write_text('VALUE = 40\n')
        with patch.object(source_bytecode, 'put', replaced):
            engine_bytecode.compile_file(path)
        self.assertFalse(source_bytecode.compiled(path).exists())

    def test_a_file_python_compiled_itself_is_left_as_it_is(self):
        import py_compile
        path = self.root / SITE / 'lib_a.py'
        for mode in (py_compile.PycInvalidationMode.TIMESTAMP, py_compile.PycInvalidationMode.CHECKED_HASH,
                     py_compile.PycInvalidationMode.UNCHECKED_HASH):
            made = Path(py_compile.compile(str(path), invalidation_mode=mode))
            before = made.stat().st_mtime_ns, made.stat().st_ino
            self.assertTrue(engine_bytecode.current(path), mode)
            self.run_main()
            self.assertEqual((made.stat().st_mtime_ns, made.stat().st_ino), before)

    def test_ours_is_what_python_itself_writes(self):
        import py_compile
        path = self.root / SITE / 'lib_a.py'
        engine_bytecode.compile_file(path)
        ours = source_bytecode.compiled(path).read_bytes()
        py_compile.compile(str(path))
        self.assertEqual(ours, source_bytecode.compiled(path).read_bytes())


class WhenTest(Base):
    def test_nothing_is_owed_after_it_and_a_changed_package_is_owed_again(self):
        self.assertTrue(engine_bytecode.owed(self.root))
        self.run_main()
        self.assertFalse(engine_bytecode.owed(self.root))
        (self.root / SITE / 'lib_a-1.0.dist-info').rename(self.root / SITE / 'lib_a-1.1.dist-info')
        self.assertTrue(engine_bytecode.owed(self.root))

    def test_only_what_changed_is_compiled_again(self):
        self.run_main()
        self.assertEqual(engine_bytecode.read(self.root)['made'], 3)
        (self.root / SITE / 'lib_a.py').write_text('VALUE = 30\n')
        (self.root / SITE / 'lib_a-1.0.dist-info').rename(self.root / SITE / 'lib_a-1.1.dist-info')
        self.run_main()
        self.assertEqual(engine_bytecode.read(self.root)['made'], 1)
        self.assertEqual(self.value(), '30')
        self.assertFalse(engine_bytecode.owed(self.root))

    def test_a_package_that_comes_while_it_runs_is_owed(self):
        put = source_bytecode.put

        def meanwhile(target, data, **options):
            put(target, data, **options)
            (self.root / SITE / 'new-1.0.dist-info').mkdir(exist_ok=True)
        with patch.object(source_bytecode, 'put', meanwhile):
            self.run_main()
        self.assertTrue(engine_bytecode.owed(self.root))

    def test_what_was_written_when_the_computer_stopped_is_written_again(self):
        now = time.time()
        for started, running, again in ((now - 9000, False, False), (now - 9000, True, False),       # it ran on, also when only the writing was ended
                                        (now + 100, False, True), (now + 9000, False, False),       # switched off soon after it, or later
                                        (now + 9000, True, True)):                                  # in the middle of it, whenever it is on again
            with self.subTest(started=started - now, running=running):
                self.run_main()
                engine_bytecode.write(self.root, dict(engine_bytecode.read(self.root), written=now, running=running))
                torn = source_bytecode.compiled(self.root / SITE / 'lib_a.py')
                torn.write_bytes(torn.read_bytes()[:20])
                self.assertTrue(engine_bytecode.current(self.root / SITE / 'lib_a.py'))        # its start is whole
                with patch('psutil.boot_time', return_value=started), patch.object(source_bytecode, 'run_when_quiet') as later:
                    engine_bytecode.compile_when_quiet(self.root, 'python', lambda: False, environment=dict, cwd='.')
                self.assertEqual((torn.exists(), later.called), (not again, again))
                if again:
                    self.assertEqual(self.value(), '1')
                engine_bytecode.remove(self.root)

    def test_a_file_that_is_no_python_of_this_version_is_passed_over(self):
        self.module('pack/other.py', 'print "for an older Python"\n')
        self.assertEqual(self.run_main(), 0)
        self.assertFalse(engine_bytecode.owed(self.root))

    def test_a_folder_that_cannot_be_written_is_tried_three_times_and_no_more(self):
        with patch.object(source_bytecode, 'put', side_effect=PermissionError('read only')):
            for _ in range(engine_bytecode.TRIES):
                self.assertTrue(engine_bytecode.owed(self.root))
                self.assertEqual(self.run_main(), 1)
        self.assertFalse(engine_bytecode.owed(self.root))
        self.assertEqual(self.value(), '1')

    def test_a_nearly_full_disk_is_left_alone(self):
        with patch.object(engine_bytecode.shutil, 'disk_usage', return_value=types.SimpleNamespace(free=2**30)):
            self.assertEqual(self.run_main(), 0)
        self.assertEqual(list(self.root.rglob('*.pyc')), [])
        self.assertFalse((self.root / engine_bytecode.LIST).exists())


class PlacesTest(Base):
    def test_everything_a_process_can_load_is_compiled_and_nothing_else(self):
        for name in ('vendor/model/src/x.py', 'python/cpython-3/lib/python3/abc.py', 'models/x.py', 'launcher/source/a/x.py', SITE + '/pack/tests/test_x.py'):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('VALUE = 1\n')
        self.run_main('2')         # two processes
        compiled = {path.parents[1].relative_to(self.root).as_posix() + '/' + path.name.split('.')[0] for path in self.root.rglob('*.pyc')}
        self.assertEqual(compiled, {SITE + '/lib_a', SITE + '/pack/__init__', SITE + '/pack/part', 'vendor/model/src/x', 'python/cpython-3/lib/python3/abc'})

    def test_a_link_is_not_followed(self):
        with tempfile.TemporaryDirectory() as elsewhere:
            (Path(elsewhere) / 'mine.py').write_text('VALUE = 1\n')
            (Path(elsewhere) / '__pycache__').mkdir()
            (Path(elsewhere) / '__pycache__/mine.pyc').write_bytes(b'x')
            (self.root / SITE / 'linked').symlink_to(elsewhere, target_is_directory=True)
            (self.root / 'vendor').symlink_to(elsewhere, target_is_directory=True)
            self.run_main()
            engine_bytecode.remove(self.root)
            self.assertEqual(sorted(path.name for path in Path(elsewhere).rglob('*')), ['__pycache__', 'mine.py', 'mine.pyc'])

    def test_a_repair_deletes_all_of_them_and_the_next_start_works(self):
        self.run_main()
        source_bytecode.compiled(self.root / SITE / 'lib_a.py').with_name('lib_a.cpython-399.pyc').write_bytes(b'x')
        self.assertEqual(engine_bytecode.remove(self.root), 4)
        self.assertEqual(self.value(), '1')
        self.assertTrue(engine_bytecode.owed(self.root))

    def test_one_that_cannot_be_deleted_is_left_and_nothing_is_raised(self):
        self.run_main()
        with patch.object(Path, 'unlink', side_effect=PermissionError('in use')):
            with self.assertRaises(PermissionError):
                (self.root / 'x').unlink()
            self.assertEqual(engine_bytecode.remove(self.root), 0)


class StartTest(Base):
    def test_the_child_writes_nothing_by_itself(self):
        started = []
        with patch.object(source_bytecode, 'run_when_quiet', lambda start, busy, delay: start()), \
                patch.object(engine_bytecode.processes, 'popen', lambda command, **options: started.append((command, options))):
            engine_bytecode.compile_when_quiet(self.root, 'python', lambda: False, environment=dict, cwd='.')
        (command, _), = started
        self.assertIn('-B', command)
        self.assertEqual(command[-1], str(self.root))

    def test_the_page_waits_for_the_engine_and_a_failure_is_silent(self):
        ready, waits = iter([False, False, True]), []
        with patch.object(source_bytecode, 'compile_when_quiet', side_effect=OSError('no process')), \
                patch.object(startup_work, 'video_ready', lambda: next(ready)), \
                patch.object(startup_work.comfy_bridge, 'installation', lambda: (self.root, dict(python='python'))), \
                patch.object(engine_bytecode, 'compile_when_quiet', side_effect=RuntimeError('no')) as compile_:
            startup_work.compiled_modules(wait=waits.append)
        self.assertEqual(waits, [startup_work.INSTALL_POLL] * 2)
        self.assertEqual(compile_.call_args.args[:3], (self.root, 'python', startup_work.busy))


class InstallationTest(Base):
    def installer(self):
        from freevideo_engine.bootstrap import Installer
        one = Installer.__new__(Installer)
        one.pythons, one.root, one.cancel = dict(engine=sys.executable), self.root, threading.Event()
        one.env = dict(os.environ, PYTHONPATH=str(Path(engine_bytecode.__file__).parents[1]))
        self.addCleanup(one.stop_compiling)
        return one

    def test_an_installation_leaves_nothing_to_compile(self):
        one = self.installer()
        one.compile_libraries()
        one.stop_compiling(wait=60)
        self.assertEqual(one.compiling.poll(), 0)
        self.assertFalse(engine_bytecode.owed(self.root))

    def test_one_that_is_stopped_or_failed_leaves_no_process(self):
        one = self.installer()
        one.stop_compiling()        # it had not begun
        one.compile_libraries()
        one.cancel.set()
        one.stop_compiling(wait=60)
        self.assertIsNotNone(one.compiling.poll())

    def test_a_process_that_does_not_start_changes_nothing_else(self):
        one = self.installer()
        with patch('freevideo_engine.processes.popen', side_effect=OSError('blocked')):
            one.compile_libraries()
        one.stop_compiling(wait=60)
        self.assertIs(one.compiling, False)


if __name__ == '__main__':
    unittest.main()
