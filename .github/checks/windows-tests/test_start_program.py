"""The small program behind FreeVideo's icon, and the unpacked files that are kept for the next start."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zlib
from unittest.mock import patch

from freevideo_engine import desktop_shortcut, start_program, startup_error, version_cleanup
from freevideo_engine.long_paths import plain

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / 'scripts/start_window/start.c').read_text(encoding='utf-8')


def archive(files, links=()):
    """A FreeVideo.exe as PyInstaller writes it: its files, and its own list of them at the end."""
    data, table = b'', b''
    rows = [(name, body, b'b') for name, body in files] + [('windows_app', b'code', b's'), ('PYZ.pyz', b'modules', b'z')]
    for name, body, kind in rows + [('_freevideo-data-links.json', json.dumps([dict(path=path, source=source) for path, source in links]).encode(), b'b')]:
        packed, name = zlib.compress(body), name.encode() + b'\0'
        name += b'\0' * (-(18 + len(name)) % 16)
        table += struct.pack('!IIIIBc', 18 + len(name), len(data), len(packed), len(body), 1, kind) + name
        data += packed
    return b'MZ the loader' + data + table + struct.pack('!8sIIII64s', b'MEI\014\013\012\013\016', len(data) + len(table) + 88, len(data), len(table), 312, b'python312.dll')


FILES = (('base_library.zip', b'1'), ('PySide6\\qml\\Main.qml', b'22'), ('freevideo_engine\\文.txt', b''))
LINKS = (('constraints/engine.txt', 'PySide6/qml/Main.qml'),)
SMALL, LARGE = b'the small program', archive(FILES, LINKS) + b'a signature'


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
        self.unpacked = self.root / 'Temp/_MEI0000123abc'
        for name, data in (*FILES, ('constraints/engine.txt', b'22'), ('_freevideo-data-links.json', json.dumps([dict(path=path, source=source) for path, source in LINKS]).encode())):
            self.put(self.unpacked / name.replace('\\', '/'), data)
        for change in (patch.object(start_program, 'windows', return_value=True), patch.object(start_program, 'NOTE', note), patch.object(start_program, '_log'), patch.object(start_program.time, 'sleep'),
                       patch.object(start_program, '_runs', side_effect=lambda small: self.runs),
                       patch.object(start_program, '_begun', []), patch.object(sys, 'frozen', True, create=True),
                       patch.object(sys, '_MEIPASS', str(self.unpacked), create=True), patch.object(sys, 'executable', str(self.download))):
            change.start()
            self.addCleanup(change.stop)
        started, made_up = subprocess.Popen, []
        self.addCleanup(lambda: self.assertEqual(made_up, [], 'a made-up FreeVideo.exe was started'))         # said at the end: FreeVideo goes on after an error here

        def start(command, *arguments, **options):
            if 'FreeVideo' in str(command):         # it is made up, and Windows may ask about it in a box that nobody answers
                made_up.append(str(command))
                raise OSError('not started')
            return started(command, *arguments, **options)
        for change in (patch.object(subprocess, 'Popen', start), patch.object(start_program.open_anew, '__defaults__', (start,))):
            change.start()
            self.addCleanup(change.stop)
        if sys.platform == 'win32':         # shown() changes it for the whole process
            import ctypes
            kernel = ctypes.windll.kernel32
            self.addCleanup(kernel.SetErrorMode, kernel.GetErrorMode())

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

    def kept(self):
        return self.home / 'opened' / sha(LARGE)[:16]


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

    def test_it_comes_into_a_folder_that_was_left_without_it(self):
        self.small.parent.mkdir(parents=True)           # a protection program took it away while it was tried
        with self.fetched(), patch.object(Path, 'rename', side_effect=FileExistsError(17, 'Windows renames nothing onto a folder')):
            self.assertTrue(start_program.get(self.home))
        self.assertEqual(self.small.read_bytes(), SMALL)

    def test_another_file_or_none_changes_nothing(self):
        with self.fetched(b'x'):
            self.assertFalse(start_program.get(self.home))
        with patch('freevideo_engine.launcher_update.fetch', side_effect=OSError('no network')):
            self.assertFalse(start_program.get(self.home))
        self.assertFalse(self.small.parent.exists())
        self.assertEqual(list((self.home / 'opened').iterdir()), [])

    def test_after_one_session_the_icon_may_take_it(self):
        with self.fetched():
            self.assertTrue(start_program.ready(self.program))
            start_program.settle(self.program)
        self.assertTrue((self.kept() / 'files.txt').is_file())
        self.assertEqual(start_program.front(self.program), self.small)


class TakenAway(Case):
    """An icon whose program is gone starts nothing: a protection program may take the small one away at any time."""

    def never_again(self):
        self.assertEqual(start_program.front(self.program), self.program)
        with patch('freevideo_engine.launcher_update.fetch', side_effect=AssertionError('brought again')):
            self.assertFalse(start_program.ready(self.program))
        self.assertEqual(start_program.front(self.program), self.program)
        self.assertIsNone(start_program.beside(self.program))
        self.assertTrue(self.program.is_file())

    def test_one_that_may_not_run_is_never_behind_the_icon(self):
        self.runs = False
        with self.fetched():
            self.assertFalse(start_program.ready(self.program))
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
                    start_program.ready(self.program)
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
            self.assertTrue(start_program.ready(self.program))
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


class Kept(Case):
    def setUp(self):
        super().setUp()
        self.put(self.small, SMALL)

    def test_every_file_and_the_list_last(self):
        self.assertTrue(start_program.keep(self.program))
        rows = (self.kept() / 'files.txt').read_text(encoding='utf-8').splitlines()
        self.assertEqual(rows[0:1] + rows[2:], ['2\tPySide6\\qml\\Main.qml', '1\tbase_library.zip', '2\tconstraints\\engine.txt', '0\tfreevideo_engine\\文.txt', 'all\t5'])
        files = self.kept() / '_MEI00000000'
        self.assertTrue(os.path.samefile(files / 'base_library.zip', self.unpacked / 'base_library.zip'))
        shutil.rmtree(self.unpacked)        # as the first process does in the end
        self.assertEqual((files / 'PySide6/qml/Main.qml').read_bytes(), b'22')
        self.assertEqual([path.name for path in (self.home / 'opened').iterdir()], [self.kept().name])

    def test_what_was_taken_away_or_changed_before_it_was_kept_is_not_kept(self):
        one = self.unpacked / 'constraints/engine.txt'
        for change in (one.unlink, lambda: self.put(one, b'xx'), lambda: self.put(one, b'222')):
            change()
            self.assertFalse(start_program.keep(self.program))
            self.assertEqual(list((self.home / 'opened').iterdir()), [])
        self.put(one, b'22')
        self.put(self.unpacked / 'written later.txt', b'by something else')           # it does not belong to them and is left behind
        self.assertTrue(start_program.keep(self.program))
        self.assertFalse((self.kept() / '_MEI00000000/written later.txt').exists())

    def test_kept_files_that_are_not_whole_any_more_are_made_anew(self):
        start_program.keep(self.program)
        gone, extra = self.kept() / '_MEI00000000/base_library.zip', self.kept() / '_MEI00000000/version.dll'
        gone.unlink()
        extra.write_bytes(b'not ours')
        self.assertTrue(start_program.keep(self.program))
        self.assertTrue(gone.is_file() and not extra.exists() and start_program.complete(self.kept()))

    def test_on_another_drive_they_are_copied_while_there_is_room(self):
        with patch.object(os, 'link', side_effect=OSError(18, 'another drive')):
            with patch.object(shutil, 'disk_usage', return_value=type('Usage', (), dict(free=start_program.SPARE))):
                self.assertFalse(start_program.keep(self.program))
            self.assertEqual(list((self.home / 'opened').iterdir()), [])
            self.assertTrue(start_program.keep(self.program))
        self.assertFalse(os.path.samefile(self.kept() / '_MEI00000000/base_library.zip', self.unpacked / 'base_library.zip'))

    def free(self, value):
        return patch.object(shutil, 'disk_usage', return_value=type('Usage', (), dict(free=value)))

    def test_a_drive_that_is_nearly_full_keeps_none_and_gets_back_what_was_kept(self):
        with self.free(start_program.SPARE + 4):           # second names take the room of the first ones once those have gone
            self.assertFalse(start_program.keep(self.program))
        self.assertEqual(list((self.home / 'opened').iterdir()), [])
        self.assertTrue(start_program.keep(self.program))
        with self.with_kept(), self.free(start_program.SPARE - 1):
            start_program.compare(self.home)                # this very FreeVideo has them open
            self.assertTrue((self.kept() / '_MEI00000000').is_dir() and not (self.kept() / 'files.txt').exists())
            os.utime(self.kept(), (time.time() - 2 * 86400,) * 2)
            start_program.tidy(self.home)
            self.assertTrue(self.kept().is_dir())
        start_program.tidy(self.home)
        self.assertFalse(self.kept().exists())
        self.assertTrue(start_program.keep(self.program))
        with self.free(start_program.SPARE - 1):
            start_program.compare(self.home)
        self.assertFalse(self.kept().exists())

    def test_a_folder_too_deep_for_freevideo_itself_keeps_none_and_hands_none_over(self):
        start_program.keep(self.program)
        longest = max(len(plain(path)) for path in (self.kept() / '_MEI00000000').rglob('*') if path.is_file())
        with patch.object(start_program, '_administrator', return_value=False):
            with patch.object(start_program, 'LONGEST', longest + 1):
                self.assertIn('_PYI_ARCHIVE_FILE', start_program.environment(self.program, {}))
            with patch.object(start_program, 'LONGEST', longest):
                self.assertEqual(start_program.environment(self.program, {}), dict(PYINSTALLER_RESET_ENVIRONMENT='1'))
                self.assertFalse(start_program.keep(self.program))
        self.assertIn('>= MAX_PATH', SOURCE)
        self.assertEqual(start_program.LONGEST, 260)

    def test_what_another_freevideo_kept_meanwhile_stays(self):
        start_program.keep(self.program)
        listed, real, asked = self.kept() / 'files.txt', start_program.complete, []
        before = listed.stat().st_ino

        def complete(place):
            asked.append(place)
            return len(asked) > 1 and real(place)
        with patch.object(start_program, 'complete', complete):
            self.assertTrue(start_program.keep(self.program))
        self.assertEqual((listed.stat().st_ino, len(list((self.home / 'opened').iterdir()))), (before, 1))

    def test_those_a_freevideo_uses_stay_though_its_program_has_gone(self):
        start_program.keep(self.program)
        library, opened = self.put(self.kept() / '_MEI00000000/python312.dll', b'loaded'), Path.open
        shutil.rmtree(self.program.parent)

        def loaded(path, mode='r', *more, **options):
            if path.name == library.name and '+' in mode:
                raise PermissionError(13, 'loaded')
            return opened(path, mode, *more, **options)
        with patch.object(Path, 'open', loaded):
            start_program.tidy(self.home)
            self.assertTrue(library.is_file() and (self.kept() / '_MEI00000000/base_library.zip').is_file())
        start_program.tidy(self.home)
        self.assertFalse(self.kept().exists())

    def test_those_of_another_person_are_left_alone(self):
        start_program.keep(self.program)
        before, opened = sorted(self.kept().rglob('*')), Path.open

        def refused(path, mode='r', *more, **options):
            if '_MEI00000000' in path.parts:
                raise PermissionError(13, 'not yours')
            return opened(path, mode, *more, **options)
        with patch.object(Path, 'open', refused), patch.object(start_program, '_administrator', return_value=False):
            self.assertEqual(start_program.environment(self.program, {}), dict(PYINSTALLER_RESET_ENVIRONMENT='1'))
            self.assertFalse(start_program.keep(self.program))
        self.assertEqual(sorted(self.kept().rglob('*')), before)

    def test_two_people_who_open_it_by_turns_take_nothing_from_each_other(self):
        """One installation has one place for them, whoever opens it: the second person uses the first one's or, where Windows does not
        let them read those, unpacks as before."""
        opened = Path.open

        def refused(path, mode='r', *more, **options):
            if '_MEI00000000' in path.parts:
                raise PermissionError(13, 'not yours')
            return opened(path, mode, *more, **options)

        def seen():
            return {path: (path.stat().st_ino, path.stat().st_size) for path in sorted((self.home / 'opened').rglob('*'))}

        def open_once():
            env = start_program.environment(self.program, {})
            kept = start_program.keep(self.program)
            days = time.time() - 3 * 86400
            os.utime(self.kept() / 'sums.txt', (days, days))        # and every opening is on another day
            os.utime(self.kept(), (days, days))
            start_program.compare(self.home)
            start_program.tidy(self.home)
            return kept, '_PYI_APPLICATION_HOME_DIR' in env
        self.assertTrue(start_program.keep(self.program))
        before = seen()
        with patch.object(start_program, '_administrator', return_value=False):
            for readable in (True, False):
                for _ in range(3):
                    self.assertEqual(open_once(), (True, True))                 # the first person
                    if readable:
                        self.assertEqual(open_once(), (True, True))             # the second one
                    else:
                        with patch.object(Path, 'open', refused):
                            self.assertEqual(open_once(), (False, False))
                    self.assertEqual(seen(), before)

    def test_a_full_drive_at_the_second_person_s_takes_no_file_of_the_first_one(self):
        self.assertTrue(start_program.keep(self.program))
        self.put(self.kept() / '_MEI00000000/python312.dll', b'theirs')
        files, opened = sorted((self.kept() / '_MEI00000000').rglob('*')), Path.open

        def refused(path, mode='r', *more, **options):
            if '_MEI00000000' in path.parts:
                raise PermissionError(13, 'not yours')
            return opened(path, mode, *more, **options)
        with patch.object(Path, 'open', refused), patch.object(shutil, 'disk_usage', return_value=type('Usage', (), dict(free=start_program.SPARE - 1))):
            start_program.compare(self.home)
            start_program.tidy(self.home)
        self.assertEqual(sorted((self.kept() / '_MEI00000000').rglob('*')), files)
        self.assertFalse(start_program.complete(self.kept()))           # the first person's next opening unpacks and keeps anew
        self.assertTrue(start_program.keep(self.program) and start_program.complete(self.kept()))

    def test_each_person_with_an_installation_has_files_of_their_own(self):
        other = self.root / 'other/launcher'
        theirs = self.put(other / 'application' / sha(LARGE) / 'FreeVideo.exe', LARGE)
        self.put(other / 'application' / sha(SMALL) / 'FreeVideo.exe', SMALL)
        self.assertTrue(start_program.keep(self.program) and start_program.keep(theirs))
        place = other / 'opened' / sha(LARGE)[:16]
        self.assertTrue(start_program.complete(place) and start_program.complete(self.kept()))
        shutil.rmtree(self.program.parent)
        start_program.tidy(self.home)
        self.assertEqual((self.kept().exists(), start_program.complete(place)), (False, True))

    def test_only_those_of_the_program_the_icon_opens(self):
        self.download.write_bytes(b'another version')
        self.assertFalse(start_program.keep(self.program))
        self.assertFalse(self.kept().exists())

    def test_nothing_without_the_small_program_or_when_kept_files_are_in_use(self):
        with patch.object(sys, '_MEIPASS', str(self.kept() / '_MEI00000000')):
            self.assertFalse(start_program.keep(self.program))
        self.small.unlink()
        self.assertFalse(start_program.keep(self.program))

    def test_a_start_that_failed_with_them_lets_the_next_one_unpack(self):
        start_program.keep(self.program)
        startup_error.unpack_again()        # this one unpacked its own
        self.assertTrue((self.kept() / 'files.txt').is_file())
        with patch.object(sys, '_MEIPASS', str(self.kept() / '_MEI00000000')), patch.object(start_program.subprocess, 'Popen') as popen, \
                patch.object(start_program.open_anew, '__defaults__', (popen,)):
            self.assertTrue(startup_error.unpack_again())
        popen.assert_called_once()
        self.assertEqual(popen.call_args.args[0][0], str(self.download))
        self.assertFalse((self.kept() / 'files.txt').exists())
        self.assertTrue(start_program.keep(self.program))       # and that one keeps them anew
        self.assertEqual(len(list((self.home / 'opened').iterdir())), 1)

    def test_what_is_kept_goes_with_its_program_and_halves_after_a_day(self):
        start_program.keep(self.program)
        gone, new, old = (self.home / 'opened' / name for name in ('0' * 16, sha(LARGE)[:16] + '.' + '1' * 32, sha(LARGE)[:16] + '.' + '2' * 32))
        for folder in (gone, new, old):
            self.put(folder / '_MEI00000000/a', b'a')
        os.utime(old, (time.time() - 2 * 86400,) * 2)
        other = self.put(self.home / 'opened/mine/a', b'a')
        start_program.tidy(self.home)
        self.assertEqual([path.exists() for path in (self.kept(), gone, new, old, other)], [True, False, True, False, True])

    def with_kept(self, **more):
        """A start that uses the kept files."""
        return patch.multiple(sys, _MEIPASS=str(self.kept() / '_MEI00000000'), executable=str(self.program), argv=[str(self.program), 'freevideo://x'], **more)

    def test_opened_again_it_takes_them_where_they_are_whole(self):
        start_program.keep(self.program)
        env = dict(A='1', _PYI_ARCHIVE_FILE='old', PYINSTALLER_RESET_ENVIRONMENT='1', FREEVIDEO_START_WAITS='1')
        its_own, files = dict(A='1', PYINSTALLER_RESET_ENVIRONMENT='1'), self.kept() / '_MEI00000000'
        with patch.object(start_program, '_administrator', return_value=True):
            self.assertEqual(start_program.environment(self.program, env), its_own)
        with patch.object(start_program, '_administrator', return_value=False):
            self.assertEqual(start_program.environment(self.program, env), dict(A='1', _PYI_ARCHIVE_FILE=str(self.program), _PYI_APPLICATION_HOME_DIR=str(files), _PYI_PARENT_PROCESS_LEVEL='0'))
            self.assertEqual(start_program.environment(self.download, env), its_own)
            extra = self.put(files / 'PySide6/version.dll', b'not ours')
            self.assertEqual(start_program.environment(self.program, env), its_own)
            extra.unlink()
            self.put(files / 'base_library.zip', b'123')
            self.assertEqual(start_program.environment(self.program, env), its_own)
            self.put(files / 'base_library.zip', b'1')
            self.assertIn('_PYI_ARCHIVE_FILE', start_program.environment(self.program, env))
            (files / 'PySide6/qml/Main.qml').unlink()
            self.assertEqual(start_program.environment(self.program, env), its_own)
        with patch.object(start_program, 'windows', return_value=False):
            self.assertEqual(start_program.environment(self.program, env), its_own)

    def test_a_failure_with_them_is_not_shown_but_freevideo_opens_from_the_same_click(self):
        for waits in (True, False):
            with self.subTest(waits=waits), tempfile.TemporaryDirectory() as folder, patch.object(start_program, '_shown', []), patch.object(sys, 'stderr', None), \
                    patch.dict(os.environ, {'FREEVIDEO_START_WAITS': '1'} if waits else {}), patch.object(startup_error, 'in_start_window', return_value=True) as said, \
                    patch.object(start_program.subprocess, 'Popen') as popen, patch.object(start_program.open_anew, '__defaults__', (popen,)):
                if not waits:
                    os.environ.pop('FREEVIDEO_START_WAITS', None)
                self.assertTrue(start_program.keep(self.program))
                with self.with_kept(), patch.object(sys, 'platform', 'win32'):
                    try:
                        raise ImportError('a file with other content')
                    except ImportError:
                        path = startup_error.report(folder)
                self.assertTrue(Path(path).is_file())           # it is written down all the same
                said.assert_not_called()
                self.assertFalse((self.kept() / 'files.txt').exists())
                self.assertEqual(popen.call_count, 0 if waits else 1)        # the small program does it where it waits
                if not waits:
                    self.assertEqual(popen.call_args.args[0], [str(self.program), 'freevideo://x'])
                    self.assertEqual(popen.call_args.kwargs['env']['PYINSTALLER_RESET_ENVIRONMENT'], '1')

    def test_a_failure_of_an_open_window_or_with_its_own_files_is_shown(self):
        for with_kept in (True, False):
            with self.subTest(with_kept=with_kept), tempfile.TemporaryDirectory() as folder, patch.object(start_program, '_shown', []), patch.object(sys, 'stderr', None), \
                    patch.dict(os.environ, FREEVIDEO_START_WAITS='1'), patch.object(startup_error, 'in_start_window', return_value=True) as said, patch.object(sys, 'platform', 'win32'):
                self.assertTrue(start_program.keep(self.program))
                with self.with_kept() if with_kept else patch.object(sys, 'argv', ['x']):
                    if with_kept:
                        start_program.shown()
                        self.assertNotIn('FREEVIDEO_START_WAITS', os.environ)        # what is started later does not get it
                    startup_error.report(folder, 'what went wrong')
                said.assert_called_once()
                self.assertTrue((self.kept() / 'files.txt').is_file())

    def test_they_are_read_once_a_day_and_a_changed_one_ends_their_use(self):
        start_program.keep(self.program)
        listed, sums, one = self.kept() / 'files.txt', self.kept() / 'sums.txt', self.kept() / '_MEI00000000/base_library.zip'
        self.assertIn(sha(b'1') + '\tbase_library.zip', sums.read_text(encoding='utf-8').splitlines())
        one.unlink()
        one.write_bytes(b'x')               # of the same size
        start_program.compare(self.home)
        self.assertTrue(listed.is_file())           # they were compared when they were kept
        yesterday = time.time() - 2 * 86400
        os.utime(sums, (yesterday,) * 2)
        with patch.object(desktop_shortcut, 'digest', side_effect=PermissionError(13, 'in use')):
            start_program.compare(self.home)
        self.assertTrue(listed.is_file())
        start_program.compare(self.home)
        self.assertFalse(listed.exists())
        self.assertTrue(start_program.keep(self.program))
        os.utime(sums, (yesterday,) * 2)
        start_program.compare(self.home)
        self.assertTrue(listed.is_file() and sums.stat().st_mtime > yesterday + 86400)

    def test_they_are_made_once_freevideo_is_calm(self):
        with patch.object(start_program.threading, 'Timer') as timer, patch.object(start_program, 'watch'), patch.object(start_program, 'get', return_value=True), \
                patch.object(desktop_shortcut, 'launcher_target', return_value=(self.program, [], None)):
            start_program.later(self.root / 'engine', ROOT, None).join(20)
            self.assertFalse(self.kept().exists())
            seconds, work, arguments = timer.call_args.args
            self.assertEqual((seconds, timer.return_value.daemon), (start_program.CALM, True))
            work(*arguments)
        self.assertTrue(start_program.complete(self.kept()))

    def test_kept_files_need_not_be_held_open(self):
        from freevideo_engine import unpacked_files
        start_program.keep(self.program)
        with patch.object(unpacked_files.os, 'name', os.name):
            self.assertIsNotNone(start_program.__dict__['used'])
            self.assertIsNone(start_program.used())
            with self.with_kept():
                self.assertEqual(Path(plain(start_program.used())), self.kept())


class Links(Case):
    """Nothing is removed through a link or a junction, nor anything this module did not make."""

    def setUp(self):
        super().setUp()
        self.theirs = self.put(self.root / 'mine/0123456789abcdef/files.txt', b'x')

    def link(self, target, path):
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(target), str(path))      # what a person who moved a folder has
        else:
            os.symlink(target, path)

    def test_through_no_link_at_any_level(self):
        self.link(self.theirs.parent.parent, self.home / 'opened')
        start_program.tidy(self.home)
        self.assertTrue(self.theirs.is_file())
        (self.home / 'opened').unlink()
        (self.home / 'opened').mkdir()
        self.link(self.theirs.parent, self.home / 'opened/0123456789abcdef')
        start_program.tidy(self.home)
        self.assertTrue(self.theirs.is_file())
        self.put(self.home / 'opened/fedcba9876543210/files.txt', b'')
        os.rename(self.home / 'application', self.root / 'apps')
        self.link(self.root / 'apps', self.home / 'application')
        start_program.tidy(self.home)
        self.assertTrue((self.home / 'opened/fedcba9876543210').is_dir())

    def test_a_file_that_is_not_ours_keeps_its_folder(self):
        film = self.put(self.home / 'opened/0123456789abcdef/film.mp4', b'x')
        start_program.tidy(self.home)
        self.assertTrue(film.is_file())
        film.unlink()
        start_program.tidy(self.home)
        self.assertFalse(film.parent.exists())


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


class Updated(Case):
    """A downloaded version is unpacked while the one before it is still open."""
    def setUp(self):
        super().setUp()
        shutil.rmtree(self.program.parent)          # it has not been put in `application` yet
        self.ran()
        self.program = self.put(self.home / 'updates' / sha(LARGE) / 'FreeVideo.exe', LARGE)

    def test_all_that_it_would_unpack_is_there_and_it_is_opened_with_that(self):
        env = dict(A='1')
        with patch.object(start_program, '_administrator', return_value=False):
            self.assertNotIn('_PYI_ARCHIVE_FILE', start_program.environment(self.program, env))
            self.assertTrue(start_program.unpack(self.program))
            opened = start_program.environment(self.program, env)
        self.assertEqual((opened['_PYI_ARCHIVE_FILE'], opened['_PYI_APPLICATION_HOME_DIR']), (str(self.program), plain(self.kept() / '_MEI00000000')))
        made = {path.relative_to(self.kept() / '_MEI00000000').as_posix(): path.read_bytes() for path in (self.kept() / '_MEI00000000').rglob('*') if path.is_file()}
        self.assertEqual(made, {path.relative_to(self.unpacked).as_posix(): path.read_bytes() for path in self.unpacked.rglob('*') if path.is_file()})
        lists = [(self.kept() / name).read_text(encoding='utf-8') for name in ('files.txt', 'sums.txt')]
        shutil.rmtree(self.kept())
        self.put(self.home / 'application' / sha(LARGE) / 'FreeVideo.exe', LARGE)
        self.assertTrue(start_program.keep(self.home / 'application' / sha(LARGE) / 'FreeVideo.exe'))         # as a start keeps them
        self.assertEqual(lists, [(self.kept() / name).read_text(encoding='utf-8') for name in ('files.txt', 'sums.txt')])

    def test_what_is_there_already_is_not_made_again(self):
        self.assertTrue(start_program.unpack(self.program))
        with patch.object(start_program, 'contents', side_effect=AssertionError('read again')):
            self.assertTrue(start_program.unpack(self.program))

    def test_tidying_leaves_them_as_long_as_the_download_is_there(self):
        self.assertTrue(start_program.unpack(self.program))
        start_program.tidy(self.home)
        self.assertTrue(start_program.complete(self.kept()))
        shutil.rmtree(self.program.parent)
        start_program.tidy(self.home)
        self.assertFalse(self.kept().exists())

    def test_where_it_cannot_be_done_nothing_is_left_and_the_version_unpacks_its_own(self):
        import threading
        from types import SimpleNamespace
        stopped = threading.Event()
        stopped.set()
        up, top, top_too, drive = (archive(((name, b'1'),)) for name in ('..\\..\\harm.dll', '/harm.dll', '\\harm.dll', 'C:harm.dll'))
        for why, change, cancel in (('stopped', None, stopped),
                                    ('a full drive', patch.object(start_program.shutil, 'disk_usage', return_value=SimpleNamespace(free=start_program.SPARE)), None),
                                    ('not written', patch.object(Path, 'write_bytes', side_effect=OSError(28, 'full')), None),
                                    ('a damaged file', LARGE[:20] + bytes(20) + LARGE[40:], None), ('above the folder', up, None),
                                    ('at the top of the drive', top, None), ('at the top, written otherwise', top_too, None), ('on a drive', drive, None)):
            with self.subTest(why=why):
                if isinstance(change, bytes):
                    self.program.write_bytes(change)
                    change = None
                with change or patch.object(start_program, 'COOKIE', start_program.COOKIE):
                    self.assertFalse(start_program.unpack(self.program, cancel))
                self.assertEqual([path.name for path in (self.home / 'opened').iterdir() if path.is_dir()], [])
                self.assertFalse((self.home / 'harm.dll').exists() or (self.home / 'opened/harm.dll').exists())
                self.assertIn('PYINSTALLER_RESET_ENVIRONMENT', start_program.environment(self.program, {}))

    def test_while_a_video_is_being_made_it_takes_a_quarter_of_the_time(self):
        for making, expected in ((None, 0), (lambda: False, 0), (lambda: True, 12)):
            now, slept = [100.], []
            clock = patch.object(start_program.time, 'monotonic', lambda: now[0])
            with self.subTest(expected=expected), clock, patch.object(start_program.time, 'sleep', side_effect=lambda seconds: (slept.append(seconds), now.__setitem__(0, now[0] + seconds))):
                between = start_program._pace(making)
                for _ in range(41):
                    between()
                    now[0] += .1            # one file
                self.assertAlmostEqual(sum(slept), expected, delta=.01)
        answers = iter((True, False))
        with patch.object(start_program.time, 'monotonic', lambda: now[0]), patch.object(start_program.time, 'sleep') as sleep:
            between = start_program._pace(lambda: next(answers))         # the video is done meanwhile: at full speed again
            for _ in range(4):
                between()
                now[0] += 1
            self.assertEqual(sleep.call_count, 2)

    def test_only_for_an_installation_whose_icon_opens_them(self):
        self.small.unlink()
        self.assertFalse(start_program.unpack(self.program))
        for program in (self.download, self.home / 'updates/other/FreeVideo.exe', self.program.with_name('FreeVideo-Windows-arm64.exe')):
            self.assertFalse(start_program.unpack(program))
        self.assertFalse(self.kept().exists())


class Source(unittest.TestCase):
    def test_both_sides_name_the_same_files(self):
        for name in (start_program.NAME, start_program.LIST, start_program.HOME, start_program.KEPT, start_program.EXE, start_program.WAITS, *start_program.FIRST):
            self.assertIn(name, SOURCE)
        self.assertIn('all\\t', SOURCE)
        self.assertIn('L"%s"' % start_program.ASKS, SOURCE)
        self.assertEqual(len(start_program.KEPT), 12)        # as the program that unpacks wants it: _MEI and eight hexadecimal digits
        self.assertRegex(start_program.KEPT, r'^_MEI[0-9a-f]{8}$')

    def test_an_administrators_start_never_uses_kept_files(self):
        body = SOURCE[SOURCE.index('static int find_kept'):]
        self.assertLess(body.index('if (administrator()) return 0;'), body.index('read_all('))

    def test_what_it_hands_over_is_what_this_pyinstaller_reads(self):
        pinned = re.search(r'^pyinstaller==(\S+)', (ROOT / 'constraints/windows-launcher.txt').read_text(encoding='utf-8'), re.M | re.I)[1]
        self.assertIn('PyInstaller ' + pinned, SOURCE)       # another one: read its pyi_main.c again and open the real program

    def test_one_that_was_downloaded_by_hand_says_what_to_download(self):
        """It stands in the list of a release beside FreeVideo.exe. Opened from anywhere but an installation it looks for nothing there."""
        body = SOURCE[SOURCE.index('int WINAPI wWinMain'):]
        self.assertRegex(body, r'if \(!installed\(\) \|\| !find_program\(\)\) \{\s+fv_start_end\(1, installed\(\) \? FV_MISSING : FV_ALONE\);')
        window = (ROOT / 'scripts/start_window/start_window.c').read_text(encoding='utf-8')
        self.assertIn('why == FV_ALONE ? ALONE', window)
        self.assertIn('ids[i] == KEY_RETRY ? my.cause != OTHER && my.cause != ALONE', window)          # trying again changes nothing
        self.assertIn('word(my.cause == ALONE ? DOWNLOAD : NOT_OPENED)', window)        # it is no failure
        self.assertIn('my.cause == ALONE ? RELEASES', window)
        self.assertIn('ids[i] == KEY_EXPORT ? my.file[0] != 0 && my.cause != ALONE', window)         # and there is nothing to report

    def test_how_it_was_begun_itself_is_not_handed_on(self):
        """What Windows says of a process that has named itself for the taskbar, its small window does, breaks the next one that names itself."""
        body = re.sub(r'/\*.*?\*/', '', SOURCE[SOURCE.index('static int start('):SOURCE.index('int WINAPI wWinMain')], flags=re.S)
        self.assertEqual(re.findall(r'GetStartupInfoW\(&(\w+)\)', body), ['mine'])
        self.assertEqual(re.findall(r'how\.(\w+) = ([^;]+);', body), [('cb', 'sizeof(how)'), ('dwFlags', 'mine.dwFlags & STARTF_USESHOWWINDOW'), ('wShowWindow', 'mine.wShowWindow')])
        self.assertLess(body.index('ZeroMemory(&how'), body.index('how.cb'))

    def test_windows_says_nothing_of_a_spoiled_library_where_the_program_is_started_once_more(self):
        """Its box is none of the program's: it would stay, and the program wait behind it, while nobody looks for it."""
        body = re.sub(r'/\*.*?\*/', '', SOURCE[SOURCE.index('static int start('):SOURCE.index('int WINAPI wWinMain')], flags=re.S)
        self.assertIn('int again = with_kept && fv_start_waits();', body)
        before, after = body.split('CreateProcessW(')
        self.assertRegex(before, r'if \(again\) \{[^}]*SetErrorMode\(errors \| SEM_FAILCRITICALERRORS\);')
        self.assertIn('if (again) SetErrorMode(errors);', after)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows alone has it')
    def test_windows_speaks_again_once_the_window_is_there(self):
        import ctypes
        kernel = ctypes.windll.kernel32
        before = kernel.GetErrorMode()
        self.addCleanup(kernel.SetErrorMode, before)
        for waits, left in (('1', 0), (None, 1)):        # begun by someone else, what that one said of it stays
            with self.subTest(waits=waits), patch.object(start_program, '_shown', []), patch.dict(os.environ):
                os.environ.pop(start_program.WAITS, None)
                if waits:
                    os.environ[start_program.WAITS] = waits
                kernel.SetErrorMode(before | 1)
                start_program.shown()
                self.assertEqual(kernel.GetErrorMode() & 1, left)

    def test_only_rights_that_were_asked_for_make_an_administrators_start(self):
        import ctypes
        from types import SimpleNamespace
        for kind, told, expected in ((1, 1, False), (2, 1, True), (3, 1, False), (1, 0, True)):          # never asked, asked and given, not given, unknown
            def information(token, what, value, size, needed):
                value._obj.value = kind
                return told
            with self.subTest(kind=kind, told=told), patch.object(ctypes, 'windll', SimpleNamespace(advapi32=SimpleNamespace(GetTokenInformation=information)), create=True):
                self.assertIs(start_program._administrator(), expected)


if __name__ == '__main__':
    unittest.main()
