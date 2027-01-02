"""The notes of how each opening of the launcher went, and what the report shows of them."""
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from freevideo_engine import launcher_opens as opens


class LauncherOpensTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(opens._opening.clear)
        self.root = Path(folder.name) / 'launcher'
        self.now = 1_800_000_000.0
        clock = patch.object(opens.time, 'time', lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def open(self, asked=4.0, **said):
        with patch.object(opens, '_asked_at', return_value=None if asked is None else self.now - asked):
            opens.begin(self.root, '1.2.3')
        for name, value in said.items():
            self.now += 3
            opens.note(**{name: value})

    def test_a_window_is_noted_with_the_seconds_since_the_click(self):
        self.open(result='window', front=True)
        row, = opens.last(self.root)
        self.assertEqual((row['counted_from'], row['program'], row['result'], row['seconds'], row['front'], row['version']),
                         ('click', 4.0, 'window', 7.0, True, '1.2.3'))
        self.assertEqual(row['at'], '2027-01-15T07:59:56Z')

    def test_the_window_says_when_each_part_of_the_way_was_over(self):
        for started, first in ((self.now - 3.5, {'process': .5}), (0, {})):
            with patch.object(opens, '_started_at', return_value=started), patch('freevideo_engine.launcher_code.BEGAN', self.now - 3):
                self.open()
            self.now += .25
            opens.step('modules')
            opens.note(after_update=False)
            opens.note(result='window')
            self.assertEqual(opens.last(self.root)[0]['steps'], dict(first, code=1.0, begun=4.0, modules=4.25))
            self.now += 3.5 - 3.75
        opens._opening.clear()
        opens.step('modules')           # a window without an opening, as in a test of it
        self.assertEqual(opens._opening, {})

    def test_a_start_that_showed_nothing_says_so_and_the_next_one_is_its_own_row(self):
        self.open()
        self.now += 60
        self.open(asked=None, result='already_open')
        later, first = opens.last(self.root)
        self.assertEqual((first['result'], first.get('seconds')), ('no_window', None))
        self.assertEqual((later['result'], later['seconds'], later['counted_from']), ('already_open', 3.0, 'program'))

    def test_the_file_stays_small_and_a_broken_line_costs_only_itself(self):
        for _ in range(400):
            self.open(result='window')
        path = self.root / opens.FILE
        self.assertLess(path.stat().st_size, opens.LONGEST + 1000)
        with path.open('a') as stream:
            stream.write('{half\n[]\n{"id": ["x"], "result": "window"}\n{"id": "unknown", "result": "window"}\n')
        self.assertEqual([row['result'] for row in opens.last(self.root)], ['window'] * 10)
        self.assertEqual([entry.name for entry in self.root.iterdir()], [opens.FILE])

    def test_a_folder_that_takes_no_file_stops_nothing(self):
        self.root.parent.joinpath('launcher').write_text('a file')
        self.open(result='window')
        self.assertEqual(opens.last(self.root), [])

    def test_nothing_is_noted_without_a_beginning(self):
        opens._opening.clear()
        opens.note(result='window')
        self.assertFalse(self.root.exists())

    def test_the_click_is_when_the_unpacking_program_began(self):
        ticks = {10: opens.EPOCH + 100 * 10**7, 9: opens.EPOCH + 94 * 10**7}
        win32 = types.SimpleNamespace(process_start_tick=ticks.get)
        with patch.object(sys, 'platform', 'win32'), patch.dict(sys.modules, {'freevideo_engine.win32': win32}), \
                patch('freevideo_engine.win32', win32, create=True), patch.object(opens.os, 'getpid', return_value=10), \
                patch.object(opens.os, 'getppid', return_value=9), patch.object(sys, 'executable', '/apps/FreeVideo.exe'):
            with patch.object(sys, '_MEIPASS', '/temp/_MEI1', create=True):
                self.assertEqual(opens._asked_at(), 94)
                ticks[9] = opens.EPOCH + 101 * 10**7       # the number went to a later program
                self.assertIsNone(opens._asked_at())
                ticks[9] = None
                self.assertIsNone(opens._asked_at())
            ticks[9] = opens.EPOCH + 94 * 10**7
            with patch.object(sys, '_MEIPASS', '/apps/_internal', create=True):     # a folder: nothing is unpacked
                self.assertEqual(opens._asked_at(), 100)
            ticks[10] = None
            self.assertIsNone(opens._asked_at())

    def test_the_report_carries_them(self):
        import zipfile
        from freevideo_engine import diagnostics
        self.open(result='window')
        folder = self.root.parent
        with patch.dict('os.environ', {'FREEVIDEO_LAUNCHER_HOME': str(self.root)}), \
                patch.object(diagnostics.execution_paths, 'run', return_value=types.SimpleNamespace(returncode=0, stdout='', stderr='')):
            diagnostics.collect(None, None, None, folder / 'report.zip')
        with zipfile.ZipFile(folder / 'report.zip') as archive:
            rows = json.loads(archive.read('launcher/opens.json'))
        self.assertEqual([(row['result'], row['seconds']) for row in rows], [('window', 7.0)])


if __name__ == '__main__':
    unittest.main()
