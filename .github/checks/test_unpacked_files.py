"""The files the one-file launcher unpacked for itself cannot be cleared away while it is open."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from freevideo_engine import unpacked_files as kept

ROOT = Path(kept.__file__).resolve().parents[1]


class Unpacked(unittest.TestCase):
    def setUp(self):
        keep = tempfile.TemporaryDirectory()
        self.addCleanup(keep.cleanup)
        self.place = Path(keep.name) / '_MEI123452'
        self.files = [self.place / name for name in ('base_library.zip', 'python312.dll', 'engine-source/freevideo_engine/a.py')]
        for path in self.files:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'x')
        held = patch.object(kept, '_held', [])
        held.start()
        self.addCleanup(held.stop)

    def frozen(self, place, name='nt'):
        """As the packaged launcher in this folder; Path stays that of this computer."""
        for one in (patch.object(sys, 'frozen', True, create=True), patch.object(sys, '_MEIPASS', str(place), create=True),
                    patch.object(kept, 'os', type('os', (), dict(name=name, walk=staticmethod(os.walk))))):
            one.start()
            self.addCleanup(one.stop)


class Which(Unpacked):
    def test_every_file_once_and_pythons_library_first(self):
        self.frozen(self.place)
        asked = []
        with patch.object(kept, 'hold', side_effect=asked.append):
            kept.keep().join(30)
        self.assertEqual(asked[0], self.files[0])
        self.assertEqual(sorted(asked), sorted(self.files))

    def test_nothing_where_the_files_stand_beside_the_program_or_on_another_system(self):
        beside = self.place.with_name('_internal')
        self.place.rename(beside)
        with patch.object(kept, 'hold', side_effect=AssertionError('held')):
            self.assertIsNone(kept.keep())          # not a packaged program at all
            self.frozen(beside)
            self.assertIsNone(kept.keep())
        self.frozen(self.place, name='posix')
        self.assertIsNone(kept.folder())

    def test_a_file_that_cannot_be_opened_does_not_stop_the_launcher(self):
        self.frozen(self.place)
        with patch.object(kept, 'hold', side_effect=OSError(5, 'denied')):
            self.assertIsNone(kept.keep())


@unittest.skipUnless(os.name == 'nt', 'what Windows refuses')
class Held(Unpacked):
    def release(self):
        from freevideo_engine.win32 import kernel32
        for handle in kept._held:
            kernel32().CloseHandle(handle)
        kept._held.clear()

    def test_it_can_be_read_and_copied_and_not_removed_or_renamed(self):
        self.addCleanup(self.release)
        self.frozen(self.place)
        kept.keep().join(30)
        self.assertEqual(len(kept._held), len(self.files))
        for path in self.files:
            with self.subTest(path.name):
                self.assertRaises(PermissionError, path.unlink)
                self.assertRaises(PermissionError, path.rename, path.with_name('other'))
                self.assertEqual(shutil.copyfile(path, self.place.with_name('copy')).read_bytes(), b'x')
        shutil.rmtree(self.place, ignore_errors=True)
        self.assertTrue(all(path.is_file() for path in self.files))

    def test_all_can_be_removed_when_the_launcher_has_ended_though_a_program_it_started_still_runs(self):
        code = ('import subprocess, sys; from pathlib import Path; from freevideo_engine import unpacked_files as kept\n'
                'sys.frozen, sys._MEIPASS = True, sys.argv[1]; kept.keep().join(30)\n'
                'other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], close_fds=False, stdout=subprocess.DEVNULL)\n'
                'print(len(kept._held), other.pid, flush=True); sys.stdin.read()')
        one = subprocess.Popen([sys.executable, '-c', code, str(self.place)], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        held, other = map(int, one.stdout.readline().split())
        self.addCleanup(subprocess.run, ['taskkill', '/F', '/PID', str(other)], capture_output=True)
        self.assertEqual(held, len(self.files))
        self.assertRaises(PermissionError, self.files[0].unlink)
        # Not communicate(): the other program may hold the same pipe, and that would wait for its end.
        self.addCleanup(one.stdout.close)
        one.stdin.close()
        one.wait(30)
        until = time.monotonic() + 10
        while self.place.exists() and time.monotonic() < until:
            shutil.rmtree(self.place, ignore_errors=True)
            time.sleep(.2)
        self.assertFalse(self.place.exists())
        from freevideo_engine.win32 import process_exited
        self.assertFalse(process_exited(other), 'the program it started ended too, so this says nothing about it')


if __name__ == '__main__':
    unittest.main()
