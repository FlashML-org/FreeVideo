"""The launcher's window is there soon: Qt compiles it beside Python's own start, and no file of it is so large that this takes long."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from freevideo_engine import modern_launcher
from tests.launcher_text import FOLDER

try:
    import PySide6
except ImportError:
    PySide6 = None


class Files(unittest.TestCase):
    def test_no_file_of_the_window_is_large(self):
        # The time Qt takes grows much faster than the size: one file of 380 KB took it two seconds, the same text in nine files half a second.
        for path in FOLDER.glob('*.qml'):
            self.assertLess(path.stat().st_size, 215_000, path.name + ': put a part of it in a file of its own')


@unittest.skipUnless(PySide6, 'PySide6 is installed where launchers are made and tested')
class Ahead(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for change in (patch.dict(os.environ, FREEVIDEO_LAUNCHER_HOME=folder.name, FREEVIDEO_DOCUMENTS_HOME=folder.name, QT_QPA_PLATFORM='offscreen', QML_DISABLE_DISK_CACHE='1'),):
            change.start()
            self.addCleanup(change.stop)
        from freevideo_engine.launcher_session import Session
        from freevideo_engine.launcher_settings import Store
        self.session = Session(store=Store(Path(folder.name)))
        self.addCleanup(self.session.close)

    def opened(self, ahead):
        self.app, engine, window, bridge = modern_launcher.create_ui(self.session, ahead=ahead)
        self.addCleanup(bridge.shutdown)
        return engine, window

    def test_the_window_is_the_one_that_was_compiled_ahead(self):
        ahead = modern_launcher.window_ahead()
        engine = ahead[0]
        used, window = self.opened(ahead)
        self.assertIs(used, engine)
        self.assertEqual(ahead, [])             # nothing of it is left to end after the engine
        self.assertTrue(window.isVisible())

    def test_a_start_that_ends_before_the_window_ends_cleanly(self):
        # A folder that cannot be used, or an error while the session is made: Qt is still at work on the window then.
        for end in ("raise SystemExit(7)", "raise ValueError('no session')"):
            code = ('import sys\nfrom freevideo_engine import modern_launcher\ndef start():\n    ahead = modern_launcher.window_ahead()\n    '
                    + end + '\nstart()\n')
            done = subprocess.run([sys.executable, '-c', code], cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 7 if 'Exit' in end else 1, done.stderr[-600:])

    def test_what_qt_compiled_is_found_again_at_the_next_start(self):
        # Kept in a folder named after the program: the name has to be there before the first file is loaded.
        code = ("import sys\nfrom freevideo_engine import modern_launcher\nahead = modern_launcher.window_ahead()\n"
                "from PySide6.QtCore import QCoreApplication as app\nprint(app.organizationName(), app.applicationName())\n")
        done = subprocess.run([sys.executable, '-c', code], cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, 'FreeVideo FreeVideo'), done.stderr[-600:])

    def test_a_window_that_was_not_compiled_ahead_opens_as_well(self):
        _, window = self.opened(None)
        self.assertTrue(window.isVisible())


if __name__ == '__main__':
    unittest.main()
