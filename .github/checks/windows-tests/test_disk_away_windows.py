"""tests/test_disk_away.py on a real Windows: a drive letter that is there, is taken away, and comes back (`subst`)."""
import os
from pathlib import Path
import string
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from freevideo_engine import comfy_launcher_runtime as runtime, disk_space, installed_files
from freevideo_engine.failure_details import launcher_failure, redacted_launcher_error
from freevideo_engine.launcher_session import Session
from freevideo_engine.launcher_settings import Store

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform == 'win32', 'A drive letter needs Windows')
class DriveTakenAway(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='FreeVideo drive 中文 ')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / 'drive').mkdir()
        self.drive = next(letter + ':' for letter in reversed(string.ascii_uppercase) if not os.path.exists(letter + ':\\'))
        self.enterContext(patch.dict(os.environ, FREEVIDEO_HOME=''))

    def connect(self):
        subprocess.run(['subst', self.drive, str(self.root / 'drive')], check=True)
        self.addCleanup(subprocess.run, ['subst', self.drive, '/d'], capture_output=True)

    def disconnect(self):
        subprocess.run(['subst', self.drive, '/d'], check=True)

    def test_the_drive_is_told_only_while_it_is_not_there(self):
        folder = self.drive + '\\FreeVideo\\FreeVideo-engine'
        self.connect()
        self.assertEqual((disk_space.away(folder), installed_files.location_problem(folder)), ('', ''))
        self.disconnect()
        self.assertEqual((disk_space.away(folder), installed_files.location_problem(folder)), (self.drive, 'away'))
        with self.assertRaises(OSError) as raised:
            Path(folder).mkdir(parents=True)
        for text in (str(raised.exception), redacted_launcher_error(raised.exception)):
            failure = launcher_failure(text)
            self.assertEqual((failure['kind'], failure.get('disk')), ('disk-missing', self.drive), text)

    def test_the_launcher_opened_without_the_drive_names_it_and_makes_nothing(self):
        folder = self.drive + '\\FreeVideo'
        installed = dict(root=folder + '\\FreeVideo', engine=folder + '\\FreeVideo-engine', source=str(ROOT), python=sys.executable, ready=True,
                         url='http://127.0.0.1:8188')
        store = Store(self.root / 'settings', documents=self.root / 'documents')
        store.write(dict(new_comfy=True, destination=folder), 'en', installed)
        controller = runtime.Controller(ROOT)
        session = Session(ROOT, controller=controller, store=store, smoke=True)
        self.addCleanup(session.close)
        self.assertEqual((session.page, session.action_notice), ('comfy', 'installation_unavailable'))
        self.assertEqual(session.location_problem(now=True), '"%s" is not connected. Connect it to continue.' % self.drive)
        with self.assertRaisesRegex(ValueError, 'is on a disk that is not connected') as raised:
            controller._first_use(dict(destination=folder))
        self.assertEqual(launcher_failure(str(raised.exception))['disk'], self.drive)
        self.connect()
        self.assertEqual(session.location_problem(now=True), '')
        self.assertEqual(list((self.root / 'drive').iterdir()), [])


if __name__ == '__main__':
    unittest.main()
