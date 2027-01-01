"""An environment that Windows does not let setup delete is moved out of the way, and what is still held goes at a later start."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from freevideo_engine import environment_aside, network, version_cleanup

REFUSED = ('Failed step: unified-venv-tuna (exit code 2)\nerror: Failed to create virtual environment\n'
           '  Caused by: failed to remove directory `C:\\FV\\envs\\unified\\Scripts`: Access is denied. (os error 5)')


class Aside(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.folder = self.root / 'envs' / 'unified'
        for name in ('Scripts/python.exe', 'Scripts/pip.exe', 'Lib/site-packages/pip/a.py', 'pyvenv.cfg'):
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name, encoding='utf-8')

    def left(self):
        return sorted(path.relative_to(self.root / 'envs').as_posix() for path in (self.root / 'envs').rglob('*') if path.is_file())

    def windows(self, *running, open_elsewhere=(), kept=()):
        """Renames and deletions as Windows does them: `running` programs' files can be renamed and not deleted, those open
        elsewhere neither, and no folder can be renamed with one of them in it. A `kept` folder is open itself."""
        rename, unlink, rmdir = os.rename, os.unlink, os.rmdir

        def held(path, names):
            return [name for name in names if Path(path).name == name or Path(path).is_dir() and any(Path(path).rglob(name))]

        def refuse(path):
            raise PermissionError(13, 'Access is denied', str(path))

        def renamed(source, target, **more):
            if held(source, open_elsewhere) or held(source, kept) or Path(source).is_dir() and held(source, running):
                refuse(source)
            rename(source, target, **more)

        def deleted(path, *a, **more):
            if Path(path).name in (*running, *open_elsewhere):
                refuse(path)
            unlink(path, *a, **more)

        def folder_deleted(path, *a, **more):
            if Path(path).name in kept:
                refuse(path)
            rmdir(path, *a, **more)
        for name, does in (('rename', renamed), ('unlink', deleted), ('rmdir', folder_deleted)):
            changed = patch.object(os, name, does)
            changed.start()
            self.addCleanup(changed.stop)

    def test_the_words_of_the_package_tool_are_told_from_a_failed_download(self):
        for code in (5, 32, 145):
            text = REFUSED.replace('error 5', 'error %d' % code)
            self.assertTrue(environment_aside.not_cleared(text), code)
            self.assertFalse(network.retryable(text + '\nproxy connection timed out'), code)
        for text in ('failed to copy file from python.exe: (os error 32)', 'Failed to run `python.exe`\n  Caused by: denied (os error 5)',
                     'failed to remove directory `x`: not found (os error 3)', ''):
            self.assertFalse(environment_aside.not_cleared(text), text)
        self.assertTrue(network.retryable('connection timed out'))

    def test_a_folder_nothing_holds_goes_whole(self):
        environment_aside.set_aside(self.folder)
        self.assertEqual((self.folder.exists(), self.left()), (False, []))

    def test_with_a_running_program_in_it_the_folder_goes_and_the_program_waits_for_a_later_start(self):
        self.windows('python.exe')
        environment_aside.set_aside(self.folder)
        self.assertFalse(self.folder.exists())
        left, = self.left()
        self.assertRegex(left, r'^unified\.retired-[0-9a-f]{8}/Scripts/python\.exe$')
        patch.stopall()
        self.folder.mkdir()             # the new one stays
        version_cleanup.finish_retired(self.root / 'envs', self.root, environment_aside.NAMES)
        self.assertEqual((self.left(), self.folder.is_dir(), len(list((self.root / 'envs').iterdir()))), ([], True, 1))

    def test_a_folder_a_program_has_open_stays_empty(self):
        self.windows(kept=('Scripts',))
        environment_aside.set_aside(self.folder)
        self.assertEqual([path.name for path in self.folder.iterdir()], ['Scripts'])
        self.assertEqual(self.left(), [])

    def test_a_file_that_may_not_be_moved_is_named(self):
        self.windows(open_elsewhere=('pip.exe',))
        with self.assertRaises(OSError) as caught:
            environment_aside.set_aside(self.folder)
        self.assertEqual(Path(caught.exception.filename).name, 'pip.exe')
        self.assertTrue((self.folder / 'Scripts' / 'pip.exe').is_file())

    @unittest.skipUnless(hasattr(os, 'symlink') and os.name != 'nt', 'a link needs rights on Windows')
    def test_a_link_is_moved_and_never_entered(self):
        outside = self.root / 'mine'
        outside.mkdir()
        (outside / 'film.mp4').write_text('film', encoding='utf-8')
        (self.folder / 'Scripts' / 'link').symlink_to(outside, target_is_directory=True)
        self.windows('python.exe', open_elsewhere=('link',))        # the link itself may not be moved
        with self.assertRaises(OSError) as caught:
            environment_aside.set_aside(self.folder)
        self.assertEqual(Path(caught.exception.filename).name, 'link')
        self.assertEqual((outside / 'film.mp4').read_text(encoding='utf-8'), 'film')
        patch.stopall()
        environment_aside.set_aside(self.folder)
        self.assertEqual((outside / 'film.mp4').read_text(encoding='utf-8'), 'film')
        self.assertFalse(self.folder.exists())

    @unittest.skipUnless(os.name == 'nt', 'what Windows really does')
    def test_on_windows_with_a_python_of_the_environment_running(self):
        folder = self.root / 'envs' / 'engine'
        subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(folder)], check=True)
        running = subprocess.Popen([str(folder / 'Scripts' / 'python.exe'), '-I', '-c', "print('up', flush=True); input()"],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(running.stdout.readline().strip(), 'up')
            with self.assertRaises(OSError, msg='this system deletes a running program'):
                os.unlink(folder / 'Scripts' / 'python.exe')
            environment_aside.set_aside(folder)
            self.assertFalse((folder / 'Scripts' / 'python.exe').exists())
            subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(folder)], check=True)
            self.assertIsNone(running.poll())
        finally:
            running.communicate('\n', timeout=30)
        version_cleanup.finish_retired(self.root / 'envs', self.root, environment_aside.NAMES)
        self.assertEqual(sorted(path.name for path in (self.root / 'envs').iterdir()), ['engine', 'unified'])


if __name__ == '__main__':
    unittest.main()
