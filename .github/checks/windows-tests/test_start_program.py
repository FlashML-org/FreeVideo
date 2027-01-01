"""The small program behind FreeVideo's icon."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from freevideo_engine import desktop_shortcut, start_program, version_cleanup
from freevideo_engine.long_paths import plain

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / 'scripts/start_window/start.c').read_text(encoding='utf-8')
SMALL, LARGE = b'the small program', b'FreeVideo.exe itself'


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Case(unittest.TestCase):
    runs = True

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home = self.root / 'engine/launcher'
        self.small, self.program = (self.home / 'application' / sha(data) / 'FreeVideo.exe' for data in (SMALL, LARGE))
        note = self.root / 'note.json'
        note.write_text(json.dumps(dict(sha256=sha(SMALL), bytes=len(SMALL), tag='v1', name='start.exe')), encoding='utf-8')
        self.put(self.program, LARGE)
        self.identity(self.program, '0.9.0')
        self.download = self.put(self.root / 'Downloads/FreeVideo.exe', LARGE)
        for change in (patch.object(start_program, 'windows', return_value=True), patch.object(start_program, 'NOTE', note), patch.object(start_program, '_log'), patch.object(start_program.time, 'sleep'),
                       patch.object(start_program, '_runs', side_effect=lambda small: self.runs),
                       patch.object(start_program, '_begun', []), patch.object(sys, 'frozen', True, create=True),
                       patch.object(sys, 'executable', str(self.download))):
            change.start()
            self.addCleanup(change.stop)

    def put(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def identity(self, program, version):
        self.put(program.parent / 'launcher-build.json', json.dumps(dict(product_version=version)).encode())

    def fetched(self, data=SMALL):
        def fetch(candidates, target, digest, size, report, root, operation, *, cancelled):
            self.asked = candidates
            target.write_bytes(data)
        return patch('freevideo_engine.launcher_update.fetch', fetch)

    def ran(self):
        """It is there and ran once, as after a whole session of FreeVideo."""
        self.put(self.small, SMALL)
        start_program._note(self.home, 'ok')


class Icon(Case):
    def test_it_starts_freevideo_itself_until_the_small_program_is_there(self):
        self.assertEqual(start_program.front(self.program), self.program)
        self.assertFalse((self.home / 'opened').exists())
        self.put(self.small, SMALL)
        self.assertEqual(start_program.front(self.program), self.program)       # nobody knows yet whether it may run
        start_program._note(self.home, 'ok')
        self.assertEqual(start_program.front(self.program), self.small)
        self.assertEqual((self.home / 'opened/program.txt').read_text(encoding='utf-8'), sha(LARGE) + '\n')
        self.assertEqual(start_program.behind(self.small), self.program)
        self.assertIsNone(start_program.behind(self.program))

    def test_by_what_lies_beside_it_an_older_freevideo_knows_that_the_icon_is_newer(self):
        self.ran()
        for version in ('0.9.0', '0.9.1'):
            self.identity(self.program, version)
            start_program.front(self.program)
            self.assertEqual(desktop_shortcut.read_build(self.small.parent / 'launcher-build.json').get('product_version'),
                             desktop_shortcut.read_build(self.program.parent / 'launcher-build.json').get('product_version'))
            self.assertEqual(json.loads((self.small.parent / 'launcher-build.json').read_text())['product_version'], version)

    def test_a_download_and_a_portable_copy_keep_their_own_icon(self):
        for program in (self.download, self.root / 'Portable/FreeVideo.exe', self.home / 'application/other/FreeVideo.exe'):
            self.assertEqual(start_program.front(program), program)
            self.assertIsNone(start_program.home_of(program))

    def test_a_disk_that_cannot_be_written_leaves_the_icon_as_it_was(self):
        self.ran()
        with patch.object(start_program, '_write', side_effect=PermissionError(13, 'no')):
            self.assertEqual(start_program.front(self.program), self.program)

    def test_no_small_program_was_made_for_this_freevideo(self):
        for text in ('{}', 'x', '[]', json.dumps(dict(sha256='', bytes=1, tag='v1', name='a'))):
            start_program.NOTE.write_text(text, encoding='utf-8')
            self.assertIsNone(start_program.given())
            self.assertFalse(start_program.get(self.home))


class Fetched(Case):
    def test_it_is_checked_and_then_there_as_a_whole(self):
        with self.fetched():
            self.assertTrue(start_program.get(self.home))
        self.assertEqual(self.small.read_bytes(), SMALL)
        self.assertEqual({name: url.endswith('/v1/start.exe') for name, url in self.asked}, dict(github=True, mirror=True))
        self.assertEqual([path.name for path in (self.home / 'opened').iterdir()], [start_program.TRIED])
        with patch('freevideo_engine.launcher_update.fetch', side_effect=AssertionError('fetched again')):
            self.assertTrue(start_program.get(self.home))

    def test_another_file_or_none_changes_nothing(self):
        with self.fetched(b'x'):
            self.assertFalse(start_program.get(self.home))
        with patch('freevideo_engine.launcher_update.fetch', side_effect=OSError('no network')):
            self.assertFalse(start_program.get(self.home))
        self.assertFalse(self.small.parent.exists())
        self.assertEqual(list((self.home / 'opened').iterdir()), [])

    def test_after_one_session_the_icon_may_take_it(self):
        with self.fetched():
            self.assertTrue(start_program.get(self.home))
        self.assertEqual(start_program.front(self.program), self.small)


class TakenAway(Case):
    """An icon whose program is gone starts nothing: a protection program may take the small one away at any time."""

    def never_again(self):
        self.assertEqual(start_program.front(self.program), self.program)
        with patch('freevideo_engine.launcher_update.fetch', side_effect=AssertionError('brought again')):
            self.assertFalse(start_program.get(self.home))
        self.assertEqual(start_program.front(self.program), self.program)
        self.assertIsNone(start_program.beside(self.program))
        self.assertTrue(self.program.is_file())

    def test_one_that_may_not_run_is_never_behind_the_icon(self):
        self.runs = False
        with self.fetched():
            self.assertFalse(start_program.get(self.home))
        self.never_again()

    def test_gone_between_two_openings_or_changed(self):
        for change in (self.small.unlink, lambda: self.small.write_bytes(SMALL[:-1] + b'?')):
            self.ran()
            self.assertEqual(start_program.front(self.program), self.small)
            change()
            self.never_again()

    def icons(self, *names):
        """Icons that start the small program now, as Windows would tell of them; what is written to them is kept."""
        self.links = {name: str(self.small) for name in names}

        def instead(path, before, target):
            self.assertEqual(before, self.links[path])
            if self.refused:
                self.refused -= 1
                raise PermissionError(13, 'the folder is being synchronized')
            self.links[path] = str(target)
        for change in (patch.object(version_cleanup, 'freevideo_links', side_effect=lambda strict=True: dict(self.links)),
                       patch.object(desktop_shortcut, 'start_instead', side_effect=instead)):
            change.start()
            self.addCleanup(change.stop)
    refused = 0

    def again(self):
        self.written = getattr(self, 'written', 0) + 1
        if 'desktop' in self.links:
            self.links['desktop'] = str(start_program.front(self.program))

    def test_gone_while_freevideo_is_open_the_icon_is_written_at_once(self):
        self.ran()
        self.icons('desktop', 'taskbar')
        self.links['mine'] = str(self.root / 'another/FreeVideo.exe')
        looks = []

        def wait(seconds):
            looks.append(seconds)
            if len(looks) == 3:
                self.assertFalse(hasattr(self, 'written'))
                self.small.unlink()
        start_program.watch(self.home, self.program, self.again, wait)
        self.assertEqual(looks, [start_program.LOOK] * 3)
        self.assertEqual((self.links, self.written), (dict(desktop=str(self.program), taskbar=str(self.program), mine=str(self.root / 'another/FreeVideo.exe')), 1))

    def opened(self):
        """What a start of FreeVideo.exe does beside its window."""
        with patch.object(desktop_shortcut, 'launcher_target', return_value=(self.program, [], self.program)), \
                patch('freevideo_engine.launcher_update.fetch', side_effect=AssertionError('brought again')):
            start_program.later(None, None, self.again).join()

    def test_gone_between_the_icon_and_the_first_look(self):
        self.ran()
        self.icons('desktop')
        self.assertEqual(start_program.front(self.program), self.small)
        self.small.unlink()
        self.opened()
        self.assertEqual((self.links, self.written), (dict(desktop=str(self.program)), 1))

    def test_one_opening_mends_a_pinned_copy_even_of_an_earlier_small_program(self):
        self.ran()
        self.icons('taskbar')
        start_program.NOTE.write_text(json.dumps(dict(sha256=sha(b'next'), bytes=4, tag='v2', name='start.exe')), encoding='utf-8')
        start_program._note(self.home, 'gone')
        self.assertEqual(start_program._tried(self.home), {sha(SMALL): 'ok', sha(b'next'): 'gone'})
        self.opened()
        self.assertEqual(self.links, dict(taskbar=str(self.small)))         # it is there and works
        self.small.unlink()
        start_program._begun.clear()
        self.opened()
        self.assertEqual(self.links, dict(taskbar=str(self.program)))

    def test_gone_with_its_folder_or_with_all_that_was_kept(self):
        for lost in (self.small.parent, self.home / 'opened'):
            with self.subTest(lost=lost.name):
                self.put(self.small, SMALL)
                self.ran()
                self.icons('desktop', 'taskbar')
                shutil.rmtree(lost)
                self.small.unlink(missing_ok=True)
                with patch.object(start_program, '_fetched', return_value=False):
                    start_program.get(self.home)
                    start_program.watch(self.home, self.program, self.again, lambda seconds: self.fail('looked again'))
                self.assertEqual(self.links, dict(desktop=str(self.program), taskbar=str(self.program)))

    def test_one_look_that_fails_is_not_the_last(self):
        self.ran()
        self.icons('taskbar')
        self.small.unlink()
        answers = [ValueError('The folder could not be read'), OSError(5, 'COM')]

        def links(strict=True):
            if answers:
                raise answers.pop(0)
            return dict(self.links)
        looks = []
        with patch.object(version_cleanup, 'freevideo_links', side_effect=links):
            start_program.watch(self.home, self.program, self.again, looks.append)
        self.assertEqual((self.links, len(looks)), (dict(taskbar=str(self.program)), 2))

    def test_the_same_path_however_windows_writes_it(self):
        self.assertTrue(desktop_shortcut.same_file_name(self.small, str(self.small)))
        with patch.dict(os.environ, FV_TRIAL=str(self.small.parent)):
            self.assertTrue(desktop_shortcut.same_file_name(os.path.join('$FV_TRIAL', self.small.name), self.small))
        self.assertFalse(desktop_shortcut.same_file_name(self.program, self.small))

    def test_an_icon_that_cannot_be_written_now_is_tried_again(self):
        self.ran()
        self.icons('taskbar')
        self.small.unlink()
        for self.refused, left in ((2, str(self.program)), (1000, str(self.small))):
            self.links['taskbar'] = str(self.small)
            start_program._note(self.home, 'ok')
            looks = []
            start_program.watch(self.home, self.program, self.again, looks.append)
            self.assertEqual((self.links['taskbar'], len(looks)), (left, 2 if left == str(self.program) else start_program.TRIES - 1))

    def test_only_the_very_file_is_started(self):
        self.put(self.small, b'Z' * len(SMALL))
        with patch.object(start_program, '_runs', side_effect=lambda small: self.assertEqual(Path(small).read_bytes(), SMALL) or True), self.fetched():
            self.assertTrue(start_program.get(self.home))
        self.assertEqual(self.small.read_bytes(), SMALL)

    def test_cleared_away_by_an_older_freevideo_it_may_come_again(self):
        self.ran()
        shutil.rmtree(self.small.parent)
        self.assertEqual(start_program.front(self.program), self.program)
        with self.fetched():
            self.assertTrue(start_program.get(self.home))
        self.assertEqual(start_program.front(self.program), self.small)

    def test_one_that_cannot_be_read_for_a_moment_is_not_gone(self):
        self.ran()
        found = [None, None, self.small]
        with patch.object(start_program, 'starter', side_effect=lambda home, whole=False: found.pop(0)):
            self.assertFalse(start_program.missing(self.home))
        self.assertEqual(start_program.tried(self.home), 'ok')

    def test_only_the_desktop_depends_on_it(self):
        self.ran()
        placed = []

        def place(folder, entry, target, arguments, icon):
            placed.append((folder, Path(target), Path(icon)))
            return dict(status='created', path=str(folder), target=str(target), sha256='')
        engine = self.home.parent
        with patch.object(desktop_shortcut, 'windows', return_value=True), patch('freevideo_engine.launcher_update.current_build', return_value=None), \
                patch.object(desktop_shortcut, 'launcher_target', return_value=(self.program, [], self.program)), patch.object(desktop_shortcut, '_register_links') as links, \
                patch.object(desktop_shortcut, 'start_menu_directory', return_value='menu'), patch.object(desktop_shortcut, 'desktop_directory', return_value='desktop'), \
                patch.object(desktop_shortcut, '_place', side_effect=place):
            desktop_shortcut.create(engine, ROOT)
            self.assertEqual(placed, [('menu', self.program, self.program), ('desktop', self.small, self.small)])
            self.small.unlink()
            desktop_shortcut.create(engine, ROOT)
        self.assertEqual(placed[2:], [('menu', self.program, self.program), ('desktop', self.program, self.program)])
        self.assertEqual({Path(call.args[0]) for call in links.call_args_list}, {self.program})


class Cleanup(Case):
    def test_the_program_behind_an_icon_that_has_gone_is_used(self):
        self.ran()
        start_program.front(self.program)
        self.small.unlink()
        self.put(self.home / 'desktop-shortcut.json', json.dumps(dict(target=str(self.small))).encode())
        self.assertEqual({Path(plain(path)) for path in version_cleanup.recorded_targets(self.home.parent)}, {self.program})

    def test_the_program_behind_an_icon_is_used_too(self):
        self.ran()
        start_program.front(self.program)
        old = self.put(self.home / 'application' / sha(b'old') / 'FreeVideo.exe', b'old')
        self.put(self.home / 'desktop-shortcut.json', json.dumps(dict(target=str(self.small))).encode())
        targets = {Path(plain(path)) for path in version_cleanup.recorded_targets(self.home.parent)}
        self.assertEqual(targets, {self.small, self.program})
        found = version_cleanup.applications(self.home / 'application', self.home.parent, {path.parent for path in targets})
        self.assertEqual([path.resolve() for path in found], [old.parent])

    def test_one_that_waits_for_the_icon_stays(self):
        self.ran()
        self.put(self.home / 'desktop-shortcut.json', json.dumps(dict(target=str(self.program))).encode())
        self.assertEqual({Path(plain(path)) for path in version_cleanup.recorded_targets(self.home.parent)}, {self.small, self.program})


class Source(unittest.TestCase):
    def test_both_sides_name_the_same_files(self):
        for name in (start_program.NAME, start_program.HOME, start_program.EXE):
            self.assertIn(name, SOURCE)
        self.assertIn('L"%s"' % start_program.ASKS, SOURCE)

    def test_freevideo_unpacks_its_own_files_whatever_started_the_icon(self):
        body = SOURCE[SOURCE.index('static int start('):]
        self.assertLess(body.index('L"PYINSTALLER_RESET_ENVIRONMENT", L"1"'), body.index('CreateProcessW('))


if __name__ == '__main__':
    unittest.main()
