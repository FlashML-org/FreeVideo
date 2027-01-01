"""Windows alias policy/effects with an injected symlink backend on Linux.

These are not native junction tests. See ../report.md for the required Windows
checks, including long-path policy disabled and a root beyond MAX_PATH.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
import builtins
import ctypes
import errno
import hashlib
import io
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest

from tests.long_path_test_support import posix_windows_simulation, baseline_tree
from unittest.mock import Mock, patch

from freevideo_engine import runtime_alias as alias


class FakeBackend(alias._Backend):
    def __init__(self, base):
        # Physical locations stay in the system temporary directory. The
        # fixture accounts for that directory's length in its alias reserve.
        self.parents = [base / 'p' / 'FV', base / 'l' / 'FV']
        self.enabled = False
        self.on_windows = True
        self.code_page = 65001
        self.created = []
        self.removed = []
        self.blocked = set()
        self.remote = set()
        self.lock = threading.RLock()
        self.before_dispose = None
        self.fail_set = False

    def windows(self):
        return self.on_windows

    def long_paths(self):
        return self.enabled

    def ansi_path(self, path):
        try:
            str(path).encode('cp%d' % self.code_page, errors='strict')
        except UnicodeEncodeError:
            return False
        return True

    def locations(self):
        return self.parents

    def io(self, path):
        return alias.io_path(path)

    def local_drive(self, path):
        # Folders listed in remote stand for a network or optical drive.
        return not any(path == place or place in path.parents for place in self.remote)

    def mkdir(self, path):
        if path in self.blocked:
            raise PermissionError(errno.EACCES, 'Location denied', str(path))
        super().mkdir(path)

    def create(self, root, view):
        # Model the native placeholder and its held handle, not just an atomic
        # symlink. A failed SET cleans only that held object.
        view.mkdir()
        handle = self.open_handle(view)
        if self.fail_set:
            self.remove_created(handle, root)
            raise OSError(errno.EIO, 'SET_REPARSE_POINT failed')
        view.rmdir()
        view.symlink_to(root, target_is_directory=True)
        handle = self.open_handle(view)
        self.created.append(view)
        return handle

    @contextmanager
    def coordinate(self, root):
        with self.lock:
            yield

    @contextmanager
    def parent(self, path, writers=False):
        if path.is_symlink() or not path.is_dir():
            raise FileExistsError(errno.EEXIST, 'Parent unavailable')
        yield

    def validate_root(self, root):
        root = self.io(root)
        if root.is_symlink() or not root.is_dir():
            raise NotADirectoryError(errno.ENOTDIR, 'Not an ordinary root')

    def readlink(self, path):
        return os.readlink(path)

    def identity(self, path, follow=True):
        info = Path(path).stat() if follow else Path(path).lstat()
        return info.st_dev, info.st_ino

    def open_handle(self, path):
        info = path.lstat()
        return SimpleNamespace(path=path, id=(info.st_dev, info.st_ino),
                               target=os.readlink(path) if path.is_symlink() else None)

    def target(self, handle):
        return handle.target

    def close(self, handle):
        pass

    def junction(self, path):
        # Do not stat the target, so dangling links model dangling junctions.
        return stat.S_ISLNK(os.lstat(path).st_mode)

    def dispose(self, handle):
        if self.before_dispose:
            self.before_dispose(handle)
        # Simulate deleting the pinned object after a rename/replacement. The
        # new object at handle.path is never removed, even with the same target.
        for path in handle.path.parent.iterdir():
            info = path.lstat()
            if (info.st_dev, info.st_ino) == handle.id:
                self.removed.append(path)
                path.unlink() if path.is_symlink() else path.rmdir()
                return True
        return False

    def remove_created(self, handle, root):
        if handle.target is None or alias._same_target(handle.target, root):
            return self.dispose(handle)
        return False

    def remove(self, path, root):
        with self.parent(path.parent):
            handle = self.open_handle(path)
            if handle.target is not None and alias._same_target(handle.target, root):
                return self.dispose(handle)
        return False


@posix_windows_simulation
class AliasFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='a-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = (self.base / 'real').absolute()
        self.root.mkdir()
        (self.root / 'portable.json').write_text(json.dumps({'files': [{'path': 'python/python.exe'}]}))
        (self.root / 'keep.txt').write_text('keep')
        self.backend = FakeBackend(self.base)
        self.enterContext(patch.object(alias, 'ALIAS_ROOT_RESERVE',
                                     40 + alias.path_chars(self.base)))
        self.enterContext(patch.object(alias, '_backend', self.backend))
        self.enterContext(patch.dict(os.environ, {'FREEVIDEO_RUNTIME_ALIAS': '1'}))
        alias.system_long_paths.cache_clear()
        alias._manifest_longest.cache_clear()
        self.addCleanup(alias.system_long_paths.cache_clear)
        self.addCleanup(alias._manifest_longest.cache_clear)

    def view_name(self, length=8, location=0):
        identity = hashlib.sha1(alias._normal(self.root).encode()).hexdigest()
        return self.backend.parents[location] / identity[:length]

    def link(self, path, target=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target or self.root, target_is_directory=True)
        return path

    def external(self):
        folder = (self.base / 'external').absolute()
        folder.mkdir(exist_ok=True)
        (folder / 'precious.txt').write_text('external data')
        return folder

    def assert_external_intact(self, folder):
        self.assertEqual((folder / 'precious.txt').read_text(), 'external data')


class NativeApiStub:
    """Handle references to objects, independent of the name's current object."""
    def __init__(self, root, view):
        self.root, self.view = root, view
        self.objects = {self.key(root): SimpleNamespace(attributes=0x10),
                        self.key(view.parent): SimpleNamespace(attributes=0x10)}
        self.opens, self.closed, self.disposed = [], [], []
        self.fail_set = False
        self.on_target = None
        self.empty_checks = []

    def key(self, path):
        return nt_normal(path)

    def check(self, result):
        if not result:
            raise OSError(errno.ENOTSUP, 'Injected native failure')
        return result

    def open(self, path, access=alias._READ_ATTRIBUTES, share=7, reparse=True):
        self.opens.append((str(path), access, share, reparse))
        obj = self.objects.get(self.key(path))
        if obj is None:
            raise FileNotFoundError
        return obj

    def info(self, handle):
        return handle

    def empty(self, handle):
        self.empty_checks.append(handle)
        return not getattr(handle, 'entries', [])

    def CreateDirectoryW(self, path, security):
        if self.key(path) in self.objects:
            return 0
        self.objects[self.key(path)] = SimpleNamespace(attributes=0x10)
        return 1

    def DeviceIoControl(self, handle, code, buffer, size, output, output_size, count, overlapped):
        assert code == alias._SET_REPARSE
        assert self.empty_checks[-1] is handle
        if self.fail_set:
            return 0
        handle.target = alias._mount_target(ctypes.string_at(buffer, size))
        handle.attributes |= 0x400
        return 1

    def target(self, handle):
        target = handle.target
        if self.on_target:
            self.on_target(handle)
        return target

    def dispose(self, handle):
        self.disposed.append(handle)
        for key, obj in list(self.objects.items()):
            if obj is handle:
                del self.objects[key]

    def CloseHandle(self, handle):
        self.closed.append(handle)


def nt_normal(path):
    import ntpath
    return ntpath.normcase(ntpath.normpath(alias.plain(path, windows=True)))


class NativeBackendContractTests(unittest.TestCase):
    def setUp(self):
        self.root = PureWindowsPath('C:\\' + '\\'.join(['中文 空格' + 'x' * 50] * 6))
        self.view = PureWindowsPath('C:\\FV\\12345678')
        self.api = NativeApiStub(self.root, self.view)
        self.enterContext(patch.object(alias, '_win_api', return_value=self.api))
        self.backend = alias._Backend()

    def test_native_create_uses_extended_root_and_short_alias_without_winapi(self):
        with patch.dict('sys.modules', {'_winapi': None}):
            handle = self.backend.create(self.root, self.view)
        self.assertEqual(handle.target, str(self.root))
        root_open = self.api.opens[0]
        self.assertEqual(root_open[0], alias.extended(self.root, windows=True))
        view_open = self.api.opens[-1]
        self.assertEqual(view_open, (str(self.view), alias._GENERIC_WRITE | alias._DELETE | alias._READ_ATTRIBUTES | alias._LIST_DIRECTORY, 1, True))
        self.assertIs(self.api.empty_checks[-1], handle)
        self.assertNotIn(handle, self.api.closed)
        self.backend.close(handle)
        self.assertIs(self.api.closed[-1], handle)

    def test_native_set_failure_disposes_same_held_plain_directory(self):
        self.api.fail_set = True
        with self.assertRaises(OSError):
            self.backend.create(self.root, self.view)
        self.assertNotIn(self.api.key(self.view), self.api.objects)
        self.assertEqual(len(self.api.disposed), 1)
        self.assertIn(self.api.disposed[0], self.api.closed)

    def test_native_initial_open_failure_never_deletes_unheld_path(self):
        original = self.api.open
        def fail(path, *args, **kwargs):
            if self.api.key(path) == self.api.key(self.view):
                raise PermissionError(errno.EACCES, 'Initial alias open denied')
            return original(path, *args, **kwargs)
        with patch.object(self.api, 'open', side_effect=fail), self.assertRaises(PermissionError) as raised:
            self.backend.create(self.root, self.view)
        self.assertIn(self.api.key(self.view), self.api.objects)
        self.assertFalse(self.api.disposed)
        self.assertIn('No alias handle', raised.exception.__notes__[0])

    def test_native_preopen_same_target_replacement_is_retained(self):
        original = self.api.CreateDirectoryW
        replacement = SimpleNamespace(attributes=0x410, target=str(self.root))
        def swap(path, security):
            result = original(path, security)
            self.api.objects[self.api.key(path)] = replacement
            return result
        with patch.object(self.api, 'CreateDirectoryW', side_effect=swap), self.assertRaises(OSError):
            self.backend.create(self.root, self.view)
        self.assertIs(self.api.objects[self.api.key(self.view)], replacement)
        self.assertFalse(self.api.disposed)

    def test_native_preopen_nonempty_replacement_is_retained_without_set(self):
        original = self.api.CreateDirectoryW
        replacement = SimpleNamespace(attributes=0x10, entries=['user.txt'])
        def swap(path, security):
            result = original(path, security)
            self.api.objects[self.api.key(path)] = replacement
            return result
        with patch.object(self.api, 'CreateDirectoryW', side_effect=swap), \
                patch.object(self.api, 'DeviceIoControl', wraps=self.api.DeviceIoControl) as write, \
                self.assertRaises(OSError) as raised:
            self.backend.create(self.root, self.view)
        self.assertEqual(raised.exception.errno, errno.ENOTEMPTY)
        self.assertIs(self.api.objects[self.api.key(self.view)], replacement)
        self.assertIs(self.api.empty_checks[-1], replacement)
        self.assertIn(replacement, self.api.closed)
        self.assertFalse(self.api.disposed)
        write.assert_not_called()

    def test_native_rejects_nondirectory_and_reparse_before_enumerating_or_set(self):
        original = self.api.CreateDirectoryW
        for attributes in (0, 0x410):
            self.api.objects.pop(self.api.key(self.view), None)
            replacement = SimpleNamespace(attributes=attributes)
            def swap(path, security):
                result = original(path, security)
                self.api.objects[self.api.key(path)] = replacement
                return result
            with self.subTest(attributes=attributes), \
                    patch.object(self.api, 'CreateDirectoryW', side_effect=swap), \
                    patch.object(self.api, 'DeviceIoControl', wraps=self.api.DeviceIoControl) as write, \
                    self.assertRaises(OSError):
                self.backend.create(self.root, self.view)
            self.assertFalse(self.api.empty_checks)
            self.assertFalse(self.api.disposed)
            self.assertIs(self.api.objects[self.api.key(self.view)], replacement)
            write.assert_not_called()

    def test_native_empty_query_failure_retains_held_directory_without_set(self):
        with patch.object(self.api, 'empty', side_effect=PermissionError(errno.EACCES, 'Cannot enumerate')), \
                patch.object(self.api, 'DeviceIoControl', wraps=self.api.DeviceIoControl) as write, \
                self.assertRaises(PermissionError):
            self.backend.create(self.root, self.view)
        self.assertIn(self.api.key(self.view), self.api.objects)
        self.assertFalse(self.api.disposed)
        self.assertIn(self.api.objects[self.api.key(self.view)], self.api.closed)
        write.assert_not_called()

    def test_native_delete_checks_and_disposes_same_exclusive_handle(self):
        handle = self.backend.create(self.root, self.view)
        self.backend.close(handle)
        replacement = SimpleNamespace(attributes=0x10)
        self.api.on_target = lambda held: self.api.objects.__setitem__(self.api.key(self.view), replacement)
        self.assertTrue(self.backend.remove(self.view, self.root))
        self.assertIs(self.api.disposed[-1], handle)
        self.assertIs(self.api.objects[self.api.key(self.view)], replacement)
        self.assertEqual(self.api.opens[-1][1:], (alias._DELETE | alias._READ_ATTRIBUTES, 0, True))

    def test_native_delete_refuses_ordinary_or_wrong_target_objects(self):
        self.api.objects[self.api.key(self.view)] = SimpleNamespace(attributes=0x10)
        self.assertFalse(self.backend.remove(self.view, self.root))
        self.api.objects[self.api.key(self.view)] = SimpleNamespace(attributes=0x410, target='C:\\other')
        with patch.object(alias, '_same_target', return_value=False):
            self.assertFalse(self.backend.remove(self.view, self.root))
        self.assertFalse(self.api.disposed)

    def test_native_parent_reparse_is_rechecked_for_create_and_delete(self):
        self.api.objects[self.api.key(self.view.parent)].attributes |= 0x400
        for operation in (self.backend.create, lambda root, view: self.backend.remove(view, root)):
            with self.assertRaises(FileExistsError):
                operation(self.root, self.view)
        self.assertNotIn(self.api.key(self.view), self.api.objects)
        self.assertFalse(self.api.disposed)
        self.assertEqual(self.api.opens[-1][1:], (alias._READ_ATTRIBUTES | alias._LIST_DIRECTORY, 1, True))

    def test_native_root_reparse_is_rejected_before_creating_alias(self):
        self.api.objects[self.api.key(self.root)].attributes |= 0x400
        with self.assertRaises(OSError):
            self.backend.create(self.root, self.view)
        self.assertNotIn(self.api.key(self.view), self.api.objects)

    def test_native_unc_root_is_unavailable_before_any_io(self):
        with self.assertRaises(alias.AliasUnavailable) as raised:
            self.backend.validate_root(PureWindowsPath('\\\\server\\share\\root'))
        self.assertEqual(raised.exception.reason, 'filesystem')
        self.assertFalse(self.api.opens)


class NativeDirectoryEnumerationTests(unittest.TestCase):
    def entry(self, name, following=0):
        encoded = name.encode('utf-16-le')
        return struct.pack('<II6qIII', following, 0, *([0] * 6), 0, len(encoded), 0) + encoded

    def query(self, pages, error=alias._NO_MORE_FILES):
        api = alias._WinAPI.__new__(alias._WinAPI)
        handle = object()
        kinds = []
        pages = iter(pages)
        def read(held, kind, buffer, size):
            self.assertIs(held, handle)
            kinds.append(kind)
            page = next(pages, None)
            if page is None:
                return 0
            ctypes.memmove(buffer, page, len(page))
            return 1
        api.GetFileInformationByHandleEx = read
        self.enterContext(patch.object(ctypes, 'get_last_error', return_value=error, create=True))
        self.enterContext(patch.object(ctypes, 'WinError', side_effect=lambda code: OSError(code, 'Native error'), create=True))
        return api, handle, kinds

    def test_empty_handle_enumeration_ignores_dot_entries_and_continues_pages(self):
        first = self.entry('.', following=72).ljust(72, b'\0') + self.entry('..')
        api, handle, kinds = self.query([first, self.entry('.')])
        self.assertTrue(api.empty(handle))
        self.assertEqual(kinds, [15, 14, 14])

    def test_empty_handle_enumeration_rejects_any_file_or_directory(self):
        for name in ('user.txt', 'subdirectory'):
            with self.subTest(name=name):
                api, handle, kinds = self.query([self.entry(name)])
                self.assertFalse(api.empty(handle))
                self.assertEqual(kinds, [15])

    def test_empty_handle_query_failure_is_not_empty(self):
        api, handle, _ = self.query([], error=5)
        with self.assertRaises(OSError):
            api.empty(handle)

    def test_empty_handle_malformed_records_are_not_empty(self):
        bad_length = struct.pack('<II6qIII', 0, 0, *([0] * 6), 0, 1, 0) + b'.'
        for page in (bad_length, self.entry('.', following=8), self.entry('.', following=32768)):
            with self.subTest(page=page):
                api, handle, _ = self.query([page])
                with self.assertRaises(OSError):
                    api.empty(handle)


class RuntimeAliasTests(AliasFixture):
    def test_non_windows_all_functions_are_harmless_even_with_force_on(self):
        self.backend.on_windows = False
        self.assertTrue(alias.system_long_paths())
        self.assertFalse(alias.needs_view(self.root, 10000))
        self.assertEqual(alias.runtime_view(Path('relative')), Path('relative'))
        self.assertEqual(alias.real_path(self.root), self.root)
        link = self.link(self.view_name())
        self.assertFalse(alias.is_view(link))
        self.assertFalse(alias.is_junction(link))
        alias.drop_view(self.root)
        self.assertTrue(link.is_symlink())
        self.assertFalse(self.backend.created)

    def test_linux_and_macos_paths_have_no_io_or_native_effects(self):
        self.backend.on_windows = False
        with patch.object(alias, '_win_api', side_effect=AssertionError('No Win32 on non-Windows')), \
                patch.object(self.backend, 'locations', side_effect=AssertionError('No alias I/O')), \
                patch.object(self.backend, 'identity', side_effect=AssertionError('No stat')):
            for root in ('relative/../same', '\\\\?\\C:\\same', '/ordinary/missing'):
                self.assertEqual(alias.runtime_view(root), Path(root))
                self.assertEqual(alias.real_path(root), Path(root))
                self.assertEqual(alias.checked_real_path(root), Path(root))
                self.assertFalse(alias.is_view(root))
                self.assertFalse(alias.is_junction(root))
                self.assertFalse(alias.needs_view(root, 100000))
                alias.drop_view(root)
            self.assertTrue(alias.system_long_paths())

    def test_force_off_and_short_path_return_original_path(self):
        with patch.dict(os.environ, {'FREEVIDEO_RUNTIME_ALIAS': '0'}):
            self.assertFalse(alias.needs_view(self.root, 10000))
            self.assertEqual(alias.runtime_view('relative', 10000), Path('relative').resolve())
        with patch.dict(os.environ, {'FREEVIDEO_RUNTIME_ALIAS': ''}):
            self.assertFalse(alias.needs_view(self.root, 0))
            self.assertEqual(alias.runtime_view(self.root, 0), self.root)
        self.assertFalse(self.backend.created)

    def test_a_deep_runtime_needs_its_view_with_the_systems_long_paths_on_as_with_them_off(self):
        # Starting a program and loading a library keep the limit whatever the system's setting.
        with patch.dict(os.environ, {'FREEVIDEO_RUNTIME_ALIAS': ''}):
            for enabled in (False, True):
                with self.subTest(enabled=enabled):
                    self.backend.enabled = enabled
                    alias.system_long_paths.cache_clear()
                    self.assertEqual(alias.system_long_paths(), enabled)
                    self.assertTrue(alias.needs_view(self.root, 10000))
                    self.assertFalse(alias.needs_view(self.root, 0))

    def test_a_short_root_needs_a_view_when_the_system_code_page_cannot_spell_it(self):
        rows = ((1252, '中文子文件夹', True), (936, '中文子文件夹', False),
                (1252, 'Íñigo', False), (1252, 'Русский', True), (1251, 'Русский', False),
                (1252, 'plain', False), (936, 'plain', False), (1251, 'plain', False),
                (65001, '中文子文件夹', False), (65001, 'Русский', False))
        with patch.dict(os.environ, FREEVIDEO_RUNTIME_ALIAS=''):
            for enabled in (False, True):
                self.backend.enabled = enabled
                alias.system_long_paths.cache_clear()
                for code_page, name, expected in rows:
                    self.backend.code_page = code_page
                    root = self.root / name
                    with self.subTest(enabled=enabled, code_page=code_page, name=name):
                        self.assertFalse(alias.path_chars(root) + 1 + 40 > alias.WINDOWS_PATH_LIMIT)
                        self.assertEqual(alias.needs_view(root, 0), expected)
                        with patch.object(alias, '_longest', return_value=0):
                            self.assertEqual(alias.needs_view(root), expected)

    def test_unspellable_root_keeps_override_and_non_windows_precedence(self):
        self.backend.code_page = 1252
        root = self.root / '中文子文件夹'
        with patch.object(self.backend, 'ansi_path', side_effect=AssertionError('No encoding check')):
            for override, expected in (('0', False), ('1', True)):
                with patch.dict(os.environ, FREEVIDEO_RUNTIME_ALIAS=override):
                    self.assertEqual(alias.needs_view(root, 10000), expected)
            self.backend.on_windows = False
            for override in ('', '0', '1'):
                with patch.dict(os.environ, FREEVIDEO_RUNTIME_ALIAS=override):
                    self.assertFalse(alias.needs_view(root, 10000))

    def test_ansi_spelling_uses_the_same_resolved_root_as_the_length_rule(self):
        self.backend.code_page = 1252
        chinese = self.root / '中文子文件夹'
        chinese.mkdir()
        spelled = self.link(self.base / 'spelled', chinese)
        unspellable = self.link(self.base / '中文入口', self.root)
        with patch.dict(os.environ, FREEVIDEO_RUNTIME_ALIAS=''):
            self.assertTrue(alias.needs_view(spelled, 0))
            self.assertFalse(alias.needs_view(unspellable, 0))

    def test_a_deep_unspellable_root_still_needs_a_view(self):
        root = self.root / '中文子文件夹' / ('d' * 120) / ('e' * 120)
        self.assertGreater(alias.path_chars(root), alias.WINDOWS_PATH_LIMIT)
        with patch.dict(os.environ, FREEVIDEO_RUNTIME_ALIAS=''):
            for code_page in (1252, 65001):
                self.backend.code_page = code_page
                self.assertTrue(alias.needs_view(root, 0))

    def test_native_ansi_check_forbids_best_fit_and_reports_substitution_without_io(self):
        api = Mock(GetACP=Mock(return_value=1252))
        api.check.side_effect = lambda result: result
        for replaced in (False, True):
            def convert(*arguments):
                self.assertEqual(arguments[:7], (1252, 0x400, r'C:\中文子文件夹', -1, None, 0, None))
                arguments[7]._obj.value = replaced
                return 12
            api.WideCharToMultiByte.side_effect = convert
            with self.subTest(replaced=replaced), patch.object(alias, '_win_api', return_value=api), \
                    patch.object(Path, 'stat', side_effect=AssertionError('No stat')), \
                    patch.object(builtins, 'open', side_effect=AssertionError('No file read')):
                self.assertEqual(alias._Backend().ansi_path(r'C:\中文子文件夹'), not replaced)

    def test_a_code_page_check_that_fails_leaves_the_length_to_decide(self):
        for failure in (OSError(87, 'The parameter is incorrect'), AttributeError('GetACP'), ctypes.ArgumentError()):
            api = Mock(GetACP=Mock(return_value=1252))
            api.check.side_effect = failure
            with self.subTest(failure=failure), patch.object(alias, '_win_api', return_value=api):
                self.assertTrue(alias._Backend().ansi_path(r'C:\中文子文件夹'))
        with patch.object(alias, '_win_api', side_effect=OSError('kernel32')):
            self.assertTrue(alias._Backend().ansi_path(r'C:\中文子文件夹'))

    def test_native_utf8_code_page_needs_no_conversion(self):
        api = Mock(GetACP=Mock(return_value=65001))
        with patch.object(alias, '_win_api', return_value=api):
            self.assertTrue(alias._Backend().ansi_path(r'C:\中文子文件夹\Русский'))
        api.WideCharToMultiByte.assert_not_called()

    def test_plain_spelling_when_no_alias_needed(self):
        with patch.dict(os.environ, {'FREEVIDEO_RUNTIME_ALIAS': '0'}):
            with patch.object(alias, 'resolved', return_value=Path('C:\\install')):
                self.assertEqual(alias.runtime_view('\\\\?\\C:\\install'), Path('C:\\install'))
            with patch.object(alias, 'resolved', return_value=Path('\\\\server\\share')):
                self.assertEqual(alias.runtime_view('\\\\?\\UNC\\server\\share'), Path('\\\\server\\share'))

    def test_budget_boundary_and_utf16_characters(self):
        with patch.dict(os.environ, {'FREEVIDEO_RUNTIME_ALIAS': ''}):
            room = 259 - alias.path_chars(self.root) - 1 - 40
            self.assertFalse(alias.needs_view(self.root, room))
            self.assertTrue(alias.needs_view(self.root, room + 1))
            emoji_root = self.root / ('😀' * 10)
            self.assertEqual(alias.path_chars(emoji_root), alias.path_chars(self.root) + 21)
            self.assertTrue(alias.needs_view(emoji_root, room))

    def test_system_policy_cached(self):
        self.backend.long_paths = Mock(return_value=False)
        self.assertFalse(alias.system_long_paths())
        self.assertFalse(alias.system_long_paths())
        self.backend.long_paths.assert_called_once()

    def test_native_policy_prefers_rtl_even_when_it_returns_false(self):
        with patch.object(alias, '_rtl_long_paths', return_value=False) as rtl, \
                patch.object(alias, '_registry_long_paths', return_value=True) as registry:
            self.assertFalse(alias._Backend().long_paths())
        rtl.assert_called_once()
        registry.assert_not_called()

    def test_native_policy_registry_fallback_and_fail_closed(self):
        with patch.object(alias, '_rtl_long_paths', side_effect=AttributeError), \
                patch.object(alias, '_registry_long_paths', return_value=True):
            self.assertTrue(alias._Backend().long_paths())
        with patch.object(alias, '_rtl_long_paths', side_effect=OSError), \
                patch.object(alias, '_registry_long_paths', side_effect=PermissionError):
            self.assertFalse(alias._Backend().long_paths())

    def test_native_locations_use_only_absolute_configured_paths(self):
        with patch.dict(os.environ, {'ProgramData': str(self.root), 'LOCALAPPDATA': str(self.root / 'local')}):
            self.assertEqual(alias._Backend().locations(), [self.root / 'FV', self.root / 'local' / 'FV'])
        with patch.dict(os.environ, {'ProgramData': '', 'LOCALAPPDATA': 'relative'}):
            self.assertEqual(alias._Backend().locations(), [])

    def test_native_backend_recognizes_directory_reparse_tags_only(self):
        for tag, attributes, expected in (
                (0xA0000003, 0x10, True), (0xA000000C, 0x10, True),
                (0xA000000C, 0, False), (0, 0x10, False)):
            with self.subTest(tag=tag, attributes=attributes), patch('os.lstat',
                    return_value=SimpleNamespace(st_reparse_tag=tag, st_file_attributes=attributes)), \
                    patch.multiple(stat, IO_REPARSE_TAG_MOUNT_POINT=0xA0000003,
                                   IO_REPARSE_TAG_SYMLINK=0xA000000C,
                                   FILE_ATTRIBUTE_DIRECTORY=0x10, create=True):
                self.assertEqual(alias._Backend().junction(self.root), expected)

    def test_mount_buffer_accepts_long_unicode_target_and_has_native_layout(self):
        root = 'C:\\' + '\\'.join(['中文 空格' + 'x' * 50] * 6)
        self.assertGreater(alias.path_chars(root), 300)
        data = alias._mount_buffer(root)
        self.assertEqual(alias._mount_target(data), root)
        tag, size, _, offset, length, print_offset, print_length = struct.unpack_from('<IHHHHHH', data)
        self.assertEqual(tag, 0xA0000003)
        self.assertEqual(size + 8, len(data))
        self.assertEqual(data[16:16 + length].decode('utf-16-le'), '\\??\\' + root)
        self.assertEqual(data[16 + print_offset:16 + print_offset + print_length].decode('utf-16-le'), root)
        self.assertEqual(ctypes.sizeof(alias._FileInformation), 52)
        self.assertEqual(ctypes.sizeof(alias._FileId), 24)
        self.assertEqual(ctypes.sizeof(alias._Disposition), 1)

    def test_mount_buffer_rejects_unc_and_oversize_before_creation(self):
        for root in ('\\\\server\\share\\root', 'C:\\' + 'x' * 5000):
            with self.subTest(root=root[:30]), self.assertRaises(alias.AliasUnavailable) as raised:
                alias._mount_buffer(root)
            self.assertEqual(raised.exception.reason, 'filesystem')

    def test_mount_parser_rejects_wrong_tag_and_invalid_lengths(self):
        data = alias._mount_buffer('C:\\Runtime')
        for bad in (b'', data[:15], struct.pack('<I', 0xA000000C) + data[4:],
                    data[:4] + b'\xff\xff' + data[6:], data[:8] + b'\xff\xff' + data[10:]):
            with self.subTest(bad=bad[:16]), self.assertRaises(OSError):
                alias._mount_target(bad)

    def test_manifest_cache_keys_include_path_mtime_and_size(self):
        manifest = self.root / 'portable.json'
        with patch.dict(os.environ, {'FREEVIDEO_RUNTIME_ALIAS': ''}), \
                patch.object(Path, 'read_text', autospec=True, wraps=None) as read:
            longest = max(198, alias.WINDOWS_PATH_LIMIT - alias.path_chars(self.root) - alias.RESERVE)
            read.return_value = json.dumps({'files': [{'path': 'x' * longest}]})
            self.assertTrue(alias.needs_view(self.root))
            self.assertTrue(alias.needs_view(self.root))
            self.assertEqual(read.call_count, 1)
            os.utime(manifest, ns=(1, 1))
            alias.needs_view(self.root)
            self.assertEqual(read.call_count, 2)
            manifest.write_text('longer manifest content')
            os.utime(manifest, ns=(1, 1))
            alias.needs_view(self.root)
            self.assertEqual(read.call_count, 3)
            other = self.root / 'other'
            other.mkdir()
            (other / 'portable.json').write_bytes(manifest.read_bytes())
            os.utime(other / 'portable.json', ns=(1, 1))
            alias.needs_view(other)
            self.assertEqual(read.call_count, 4)

    def test_with_the_systems_long_paths_off_a_packages_licence_texts_do_not_count(self):
        manifest = self.root / 'portable.json'
        room = alias.WINDOWS_PATH_LIMIT - alias.path_chars(self.root) - 1
        licence = 'python/Lib/site-packages/torch-2.13.0+cu130.dist-info/licenses/third_party/'

        def listed(*names):
            manifest.write_text(json.dumps({'files': [{'path': name} for name in names]}))
            alias._manifest_longest.cache_clear()
        with patch.dict(os.environ, {'FREEVIDEO_RUNTIME_ALIAS': ''}):
            self.assertFalse(alias.system_long_paths())
            for spelled in (licence, licence.replace('/', '\\'), licence.upper()):
                with self.subTest(spelled=spelled):
                    listed(spelled + 'x' * room, 'python/python.exe')
                    self.assertFalse(alias.needs_view(self.root))
            # Any other file counts, with the margin for what the installation makes.
            listed(licence + 'x' * room, 'python/python.exe', 'engine/' + 'm' * (room - alias.RESERVE - 10) + '.py')
            self.assertFalse(alias.needs_view(self.root))
            listed(licence + 'x' * room, 'python/python.exe', 'engine/' + 'm' * (room - alias.RESERVE - 9) + '.py')
            self.assertTrue(alias.needs_view(self.root))
            listed('licenses/' + 'x' * room, 'python/python.exe')
            self.assertTrue(alias.needs_view(self.root))

    def test_with_the_systems_long_paths_on_only_programs_and_libraries_decide(self):
        manifest = self.root / 'portable.json'
        room = alias.WINDOWS_PATH_LIMIT - alias.path_chars(self.root) - 1

        def listed(*names):
            manifest.write_text(json.dumps({'files': [{'path': name} for name in names]}))
            alias._manifest_longest.cache_clear()
        with patch.dict(os.environ, {'FREEVIDEO_RUNTIME_ALIAS': ''}):
            # A licence text far beyond the limit, programs and libraries within it.
            listed('licenses/' + 'x' * room, 'python/python.exe', 'python/Lib/site-packages/torch/lib/c10.DLL')
            for enabled, expected in ((False, True), (True, False)):
                with self.subTest(enabled=enabled):
                    self.backend.enabled = enabled
                    alias.system_long_paths.cache_clear()
                    self.assertEqual(alias.needs_view(self.root), expected)
            # One library at the limit, then one character beyond it; no margin is kept here.
            for suffix in ('.dll', '.pyd', '.exe'):
                with self.subTest(suffix=suffix):
                    listed('python/python.exe', 'y' * (room - len(suffix)) + suffix)
                    self.assertFalse(alias.needs_view(self.root))
                    listed('python/python.exe', 'y' * (room - len(suffix) + 1) + suffix)
                    self.assertTrue(alias.needs_view(self.root))
            # A runtime that lists neither is not held back by its other files.
            listed('licenses/' + 'x' * room)
            self.assertFalse(alias.needs_view(self.root))
            manifest.write_text('{')
            alias._manifest_longest.cache_clear()
            self.assertEqual(alias.needs_view(self.root),
                             alias.path_chars(self.root) + 1 + 198 > alias.WINDOWS_PATH_LIMIT)

    def test_missing_unreadable_or_malformed_manifest_uses_198(self):
        manifest = self.root / 'portable.json'
        manifest.unlink()
        self.assertEqual(alias._longest(self.root), 198)
        for data in ('{', '{}', '{"files": []}', '{"files": [{"path": null}]}'):
            with self.subTest(data=data):
                alias._manifest_longest.cache_clear()
                manifest.write_text(data)
                self.assertEqual(alias._longest(self.root), 198)
        with patch.object(Path, 'read_text', side_effect=PermissionError):
            alias._manifest_longest.cache_clear()
            self.assertEqual(alias._longest(self.root), 198)

    def test_manifest_longest_is_measured_not_always_fallback(self):
        (self.root / 'portable.json').write_text(json.dumps({'files': [{'path': 'short'}, {'path': '😀' * 22}]}))
        self.assertEqual(alias._longest(self.root), 44)

    def test_create_reuse_and_rebuild(self):
        view = alias.runtime_view(self.root)
        self.assertEqual(view, self.view_name())
        self.assertEqual((view / 'keep.txt').read_text(), 'keep')
        self.assertEqual(alias.runtime_view(self.root), view)
        self.assertEqual(len(self.backend.created), 1)
        view.unlink()
        self.assertEqual(alias.runtime_view(self.root), view)
        self.assertEqual(len(self.backend.created), 2)

    def test_reuse_does_not_require_creating_in_existing_parent(self):
        view = alias.runtime_view(self.root)
        self.backend.blocked.add(view.parent)
        self.assertEqual(alias.runtime_view(self.root), view)

    def test_matching_link_normalizes_prefix_case_and_trailing_separator(self):
        view = self.link(self.view_name())
        target = '\\\\?\\' + str(self.root).upper() + '\\'
        # POSIX cannot open the uppercase spelling; model Windows' ordinary target.
        with patch.object(self.backend, 'readlink', return_value=target), \
                patch.object(self.backend, 'validate_root'):
            self.assertEqual(alias.runtime_view(self.root), view)
        self.assertFalse(self.backend.created)

    def test_identity_comparison_recognizes_alternate_target_spelling(self):
        view = self.link(self.view_name())
        alternate = self.root.with_name('RUNTIM~1')
        with patch.object(self.backend, 'readlink', return_value=str(alternate)), \
                patch.object(self.backend, 'validate_root'), \
                patch.object(alias, 'resolved', return_value=self.root), \
                patch.object(self.backend, 'identity', return_value=(7, 123)) as identity:
            self.assertEqual(alias.runtime_view(self.root), view)
            self.assertEqual(identity.call_count, 6)  # Digest authentication, reuse and verification.
        with patch.object(self.backend, 'identity', side_effect=PermissionError):
            self.assertFalse(alias._same_target(alternate, self.root))

    def test_real_path_preserves_non_view_extended_input_and_read_failure(self):
        original = Path('\\\\?\\C:\\ordinary\\missing')
        self.assertEqual(alias.real_path(original), original)
        view = self.link(self.view_name())
        with patch.object(self.backend, 'readlink', side_effect=OSError):
            self.assertEqual(alias.real_path(view / 'missing'), view / 'missing')

    def test_prefixed_windows_locations_and_runtime_return_are_plain(self):
        with patch.object(alias, 'Path', PureWindowsPath), patch.dict(os.environ, {
                'ProgramData': '\\\\?\\C:\\P', 'LOCALAPPDATA': '\\\\?\\C:\\L'}):
            parents = alias._Backend().locations()
            self.assertEqual(parents, [PureWindowsPath('C:\\P\\FV'), PureWindowsPath('C:\\L\\FV')])
        ordinary_parent = self.backend.parents[0]
        self.backend.parents = [Path('\\\\?\\' + str(parent)) for parent in self.backend.parents]
        view = alias.runtime_view(self.root)
        self.assertFalse(str(view).startswith('\\\\?\\'))
        self.assertEqual(view.parent, ordinary_parent)

    def test_changed_target_uses_longer_digest_and_preserves_old_link(self):
        other = self.external()
        occupied = self.link(self.view_name(), other)
        self.assertEqual(alias.runtime_view(self.root), self.view_name(12))
        self.assertEqual(os.readlink(occupied), str(other))
        self.assert_external_intact(other)

    def test_occupied_directory_file_and_wrong_link_are_never_modified(self):
        occupied = self.view_name()
        occupied.mkdir(parents=True)
        (occupied / 'mine').write_text('mine')
        file = self.view_name(12)
        file.write_text('occupied file')
        self.assertEqual(alias.runtime_view(self.root), self.view_name(16))
        self.assertEqual((occupied / 'mine').read_text(), 'mine')
        self.assertEqual(file.read_text(), 'occupied file')

    def test_all_digest_lengths_occupied_fall_back_to_local(self):
        for length in (8, 12, 16):
            self.view_name(length).mkdir(parents=True, exist_ok=True)
        self.assertEqual(alias.runtime_view(self.root), self.view_name(location=1))

    def test_programdata_denied_falls_back_to_local(self):
        self.backend.blocked.add(self.backend.parents[0])
        self.assertEqual(alias.runtime_view(self.root), self.view_name(location=1))

    def test_both_locations_denied_preserves_original_error(self):
        self.backend.blocked.update(self.backend.parents)
        with self.assertRaises(alias.AliasUnavailable) as raised:
            alias.runtime_view(self.root)
        self.assertIsInstance(raised.exception, OSError)
        self.assertEqual(raised.exception.reason, 'location')
        self.assertIsInstance(raised.exception.original_error, PermissionError)
        self.assertIs(raised.exception.__cause__, raised.exception.original_error)

    def test_no_short_folder_runs_as_it_is_where_programs_start(self):
        manifest = self.root / 'portable.json'
        room = alias.WINDOWS_PATH_LIMIT - alias.path_chars(self.root) - 1

        def listed(*names):
            manifest.write_text(json.dumps({'files': [{'path': name} for name in names]}))
            alias._manifest_longest.cache_clear()
        self.backend.blocked.update(self.backend.parents)
        with patch.dict(os.environ, {'FREEVIDEO_RUNTIME_ALIAS': ''}):
            for enabled in (False, True):
                with self.subTest(enabled=enabled):
                    self.backend.enabled = enabled
                    alias.system_long_paths.cache_clear()
                    # A library beyond the limit asks for the short folder, which cannot be made.
                    listed('python/python.exe', 'y' * room + '.pyd')
                    self.assertTrue(alias.needs_view(self.root))
                    self.assertEqual(alias.runtime_view(self.root), self.root)
                    # A program beyond the limit starts nowhere but from a short folder.
                    listed('python/python.exe', 'y' * room + '.exe')
                    with self.assertRaises(alias.AliasUnavailable) as raised:
                        alias.runtime_view(self.root)
                    self.assertEqual(raised.exception.reason, 'location')
                    # Forced on, the failure is always reported.
                    listed('python/python.exe', 'y' * room + '.pyd')
                    with patch.dict(os.environ, {'FREEVIDEO_RUNTIME_ALIAS': '1'}), \
                            self.assertRaises(alias.AliasUnavailable):
                        alias.runtime_view(self.root)
        self.assertEqual(list(self.backend.parents[0].glob('*')) if self.backend.parents[0].is_dir() else [], [])

    def test_unsupported_filesystem_reason(self):
        with patch.object(self.backend, 'create', side_effect=OSError(errno.ENOTSUP, 'No reparse points')):
            with self.assertRaises(alias.AliasUnavailable) as raised:
                alias.runtime_view(self.root)
        self.assertEqual(raised.exception.reason, 'filesystem')

    def test_overlong_alias_locations_fail_or_fall_back(self):
        self.backend.parents[0] = self.base / ('x' * 41) / 'FV'
        self.assertEqual(alias.runtime_view(self.root), self.view_name(location=1))
        self.backend.parents[1] = self.base / ('y' * 41) / 'FV'
        with self.assertRaises(alias.AliasUnavailable) as raised:
            alias.runtime_view(self.root)
        self.assertEqual(raised.exception.reason, 'location')
        self.assertEqual(raised.exception.original_error.errno, errno.ENAMETOOLONG)

    def test_missing_locations(self):
        self.backend.parents = []
        with self.assertRaises(alias.AliasUnavailable) as raised:
            alias.runtime_view(self.root)
        self.assertEqual(raised.exception.reason, 'location')

    def test_redirected_parent_never_written_through_or_deleted(self):
        outside = self.external()
        self.link(self.backend.parents[0], outside)
        self.assertEqual(alias.runtime_view(self.root), self.view_name(location=1))
        alias.drop_view(self.root)
        self.assert_external_intact(outside)
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ['precious.txt'])
        self.assertTrue(self.backend.parents[0].is_symlink())

    def test_parent_replaced_before_creation_guard_falls_back_without_external_write(self):
        outside = self.external()
        parent = self.backend.parents[0]
        original = self.backend.parent
        def swap(path):
            if path == parent and not parent.is_symlink():
                parent.rename(parent.with_name('old-FV'))
                parent.symlink_to(outside, target_is_directory=True)
            return original(path)
        with patch.object(self.backend, 'parent', side_effect=swap):
            self.assertEqual(alias.runtime_view(self.root), self.view_name(location=1))
        self.assertEqual([path.name for path in outside.iterdir()], ['precious.txt'])

    def test_missing_or_file_root_is_rejected_before_creation(self):
        for root in (self.root / 'absent', self.root / 'keep.txt'):
            with self.subTest(root=root), self.assertRaises(alias.AliasUnavailable):
                alias.runtime_view(root)
        self.assertFalse(self.backend.created)

    def test_runtime_without_portable_json_verifies_known_file(self):
        (self.root / 'portable.json').unlink()
        self.assertEqual((alias.runtime_view(self.root) / 'keep.txt').read_text(), 'keep')

    def test_empty_root_has_no_probe_and_creates_nothing(self):
        empty = self.root / 'empty'
        empty.mkdir()
        with self.assertRaises(alias.AliasUnavailable):
            alias.runtime_view(empty)
        self.assertFalse(self.backend.created)

    def test_failed_create_rereads_concurrent_winner(self):
        original = self.backend.create
        def concurrent(root, view):
            original(root, view)
            raise FileExistsError(errno.EEXIST, 'Another launcher created it')
        with patch.object(self.backend, 'create', side_effect=concurrent):
            self.assertEqual(alias.runtime_view(self.root), self.view_name())
        self.assertEqual(len(self.backend.created), 1)

    def test_create_set_failure_removes_held_placeholder(self):
        self.backend.fail_set = True
        with self.assertRaises(alias.AliasUnavailable):
            alias.runtime_view(self.root)
        for parent in self.backend.parents:
            self.assertTrue(parent.is_dir())
            self.assertEqual(list(parent.iterdir()), [])

    def test_long_target_can_be_created_with_fake_backend(self):
        root = self.root
        while alias.path_chars(root) <= 300:  # Whatever the length of the temporary folder.
            root /= '中文 空格' + 'x' * 35
        root.mkdir(parents=True)
        (root / 'portable.json').write_text('{}')
        (root / 'keep.txt').write_text('long root')
        self.assertGreater(alias.path_chars(root), 300)
        view = alias.runtime_view(root)
        self.assertEqual((view / 'keep.txt').read_text(), 'long root')
        alias.drop_view(root)
        self.assertEqual((root / 'keep.txt').read_text(), 'long root')

    def test_drop_deletes_held_object_after_replacement_never_new_directory_or_link(self):
        outside = self.external()
        for target in (None, outside, self.root):
            with self.subTest(target=target):
                view = alias.runtime_view(self.root)
                old = view.with_name('held-object')
                def swap(handle):
                    view.rename(old)
                    view.symlink_to(target, target_is_directory=True) if target else view.mkdir()
                self.backend.before_dispose = swap
                alias.drop_view(self.root)
                self.backend.before_dispose = None
                self.assertTrue(os.path.lexists(view))
                self.assertFalse(os.path.lexists(old))
                view.unlink() if view.is_symlink() else view.rmdir()
        self.assert_external_intact(outside)
        self.assertEqual((self.root / 'keep.txt').read_text(), 'keep')

    def test_verification_rollback_uses_created_handle_after_same_target_replacement(self):
        original = self.backend.stat
        view, old = self.view_name(), self.view_name().with_name('held-object')
        def fail(path):
            if path.name == 'portable.json':
                view.rename(old)
                view.symlink_to(self.root, target_is_directory=True)
                raise OSError(errno.EIO, 'Probe failed after replacement')
            return original(path)
        with patch.object(self.backend, 'stat', side_effect=fail), self.assertRaises(alias.AliasUnavailable):
            alias.runtime_view(self.root)
        self.assertTrue(view.is_symlink())
        self.assertFalse(old.exists())

    def test_drop_preserves_non_digest_same_target_junction_without_enumerating(self):
        foreign = self.link(self.backend.parents[0] / 'deadbeef')
        self.assertNotIn(foreign, alias._candidates(self.root, foreign.parent))
        self.link(self.view_name())
        with patch.object(Path, 'iterdir', side_effect=AssertionError('drop must not enumerate FV')), \
                patch.object(self.backend, 'dispose', side_effect=lambda handle:
                             handle.path.unlink()):
            alias.drop_view(self.root)
        self.assertTrue(foreign.is_symlink())

    def test_drop_rechecks_parent_and_terminal_type_before_opening_for_delete(self):
        outside = self.external()
        view = alias.runtime_view(self.root)
        view.unlink()
        view.mkdir()
        alias.drop_view(self.root)
        self.assertTrue(view.is_dir())
        view.rmdir()
        self.link(view, outside)
        alias.drop_view(self.root)
        self.assertEqual(os.readlink(view), str(outside))
        view.unlink()
        parent = view.parent
        parent.rmdir()
        self.link(parent, outside)
        occupied = outside / view.name
        occupied.mkdir()
        alias.drop_view(self.root)
        self.assertTrue(occupied.is_dir())

    def test_two_callers_concurrently_create_same_view(self):
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(alias.runtime_view, self.root) for _ in range(2)]
            results = [job.result(timeout=10) for job in jobs]
        self.assertEqual(results, [self.view_name(), self.view_name()])
        self.assertEqual(len(self.backend.created), 1)

    def test_verification_failure_rolls_back_only_new_junction(self):
        original = self.backend.stat
        def stat_file(path):
            if path.name == 'portable.json':
                raise OSError(errno.EIO, 'Alias cannot access file')
            return original(path)
        with patch.object(self.backend, 'stat', side_effect=stat_file):
            with self.assertRaises(alias.AliasUnavailable) as raised:
                alias.runtime_view(self.root)
        self.assertEqual(raised.exception.reason, 'other')
        self.assertFalse(self.view_name().is_symlink())
        self.assertEqual(self.backend.removed, [self.view_name()])
        self.assertEqual((self.root / 'keep.txt').read_text(), 'keep')

    def test_verification_failure_keeps_preexisting_junction(self):
        view = self.link(self.view_name())
        original = self.backend.stat
        with patch.object(self.backend, 'stat', side_effect=lambda p:
                          (_ for _ in ()).throw(OSError(errno.EIO, 'Denied'))
                          if p.name == 'portable.json' else original(p)):
            with self.assertRaises(alias.AliasUnavailable):
                alias.runtime_view(self.root)
        self.assertTrue(view.is_symlink())
        self.assertFalse(self.backend.removed)

    def test_real_path_roundtrip_and_view_membership_without_resolving(self):
        view = alias.runtime_view(self.root)
        with patch.object(Path, 'resolve', side_effect=AssertionError('Must not resolve')), \
                patch('os.path.realpath', side_effect=AssertionError('Must not realpath')):
            self.assertEqual(alias.real_path(view), self.root)
            self.assertEqual(alias.real_path(view / 'missing' / ('a' * 240)), self.root / 'missing' / ('a' * 240))
            self.assertEqual(alias.real_path(self.root / 'keep.txt'), self.root / 'keep.txt')
            self.assertTrue(alias.is_view(view))
            self.assertFalse(alias.is_view(view / 'keep.txt'))
            unrelated = self.link(self.base / 'outside-view')
            self.assertTrue(alias.is_junction(unrelated))
            self.assertFalse(alias.is_view(unrelated))
            invalid = self.link(self.backend.parents[0] / 'human-name')
            self.assertFalse(alias.is_view(invalid))
            ordinary = self.backend.parents[0] / ('a' * 8)
            ordinary.mkdir()
            self.assertFalse(alias.is_view(ordinary))

    def test_missing_target_is_invalid_but_drop_still_removes_dangling_view(self):
        view = alias.runtime_view(self.root)
        relocated = self.root.with_name('moved')
        self.root.rename(relocated)
        try:
            self.assertEqual(alias.real_path(view / 'missing'), view / 'missing')
            self.assertFalse(alias.is_view(view))
            with self.assertRaises(alias.AliasUnavailable):
                alias.checked_real_path(view / 'missing')
            alias.drop_view(self.root)
            self.assertFalse(view.is_symlink())
        finally:
            relocated.rename(self.root)

    def test_real_path_does_not_translate_paths_lexically_outside_alias(self):
        view = alias.runtime_view(self.root)
        outside = view / '..' / 'ordinary'
        self.assertEqual(alias.real_path(outside), outside)

    def test_drop_removes_all_matching_junctions_only_never_rmtree(self):
        for length in (8, 12, 16):
            self.link(self.view_name(length))
        self.link(self.view_name(location=1))
        outside = self.external()
        other = self.link(self.backend.parents[0] / ('f' * 8), outside)
        ordinary = self.backend.parents[0] / ('e' * 8)
        ordinary.mkdir()
        (ordinary / 'mine').write_text('mine')
        with patch.object(shutil, 'rmtree', side_effect=AssertionError('Never recurse')):
            alias.drop_view(self.root)
            alias.drop_view(self.root)
        self.assertTrue(other.is_symlink())
        self.assertEqual((ordinary / 'mine').read_text(), 'mine')
        self.assert_external_intact(outside)
        self.assertEqual((self.root / 'keep.txt').read_text(), 'keep')
        self.assertEqual((self.root / 'portable.json').read_text(), json.dumps({'files': [{'path': 'python/python.exe'}]}))
        self.assertTrue(self.backend.parents[1].is_dir())

    def gone_root(self, below=('holder',)):
        folder = self.base.joinpath(*below, 'gone').absolute()
        folder.mkdir(parents=True)
        identity = hashlib.sha1(alias._normal(folder).encode()).hexdigest()
        view = self.link(self.backend.parents[0] / identity[:8], folder)
        folder.rmdir()
        return folder, view

    def test_a_folder_of_files_gets_a_short_name_whatever_it_holds(self):
        folder = self.base / 'models' / 'deep'
        folder.mkdir(parents=True)
        view = alias.folder_view(folder)
        self.assertEqual(view.parent, self.backend.parents[0])
        self.assertTrue(view.samefile(folder))
        (view / 'model.bin').write_bytes(b'x')
        self.assertEqual((folder / 'model.bin').read_bytes(), b'x')
        self.assertEqual(alias.folder_view(folder), view)
        self.assertEqual(self.backend.created, [view])
        self.assertEqual(alias.reclaim_views(), 0)
        shutil.rmtree(folder)
        self.assertEqual(alias.reclaim_views(), 1)

    def test_a_folder_has_no_short_name_where_none_can_be_made(self):
        folder = self.base / 'models'
        folder.mkdir()
        self.assertIsNone(alias.folder_view(self.base / 'missing'))
        with patch.dict(os.environ, FREEVIDEO_RUNTIME_ALIAS='0'):
            self.assertIsNone(alias.folder_view(folder))
        self.backend.blocked = set(self.backend.parents)
        self.assertIsNone(alias.folder_view(folder))
        self.backend.blocked = set()
        with patch.object(self.backend, 'create', side_effect=OSError(errno.EINVAL, 'A network folder')):
            self.assertIsNone(alias.folder_view(folder))
        self.backend.on_windows = False
        self.assertIsNone(alias.folder_view(folder))

    def test_reclaim_removes_only_our_views_whose_folder_is_gone(self):
        folder, orphan = self.gone_root()
        live = alias.runtime_view(self.root)
        outside = self.external()
        foreign = self.link(self.backend.parents[0] / ('f' * 8), outside)
        misnamed = self.link(self.backend.parents[0] / ('e' * 8), self.base / 'missing')
        ordinary = self.backend.parents[0] / ('d' * 8)
        ordinary.mkdir()
        (ordinary / 'mine').write_text('mine')
        with patch.object(shutil, 'rmtree', side_effect=AssertionError('Never recurse')):
            self.assertEqual(alias.reclaim_views(), 1)
        self.assertFalse(os.path.lexists(orphan))
        self.assertTrue(live.is_symlink())
        self.assertTrue(foreign.is_symlink())
        self.assertTrue(misnamed.is_symlink())
        self.assertEqual((ordinary / 'mine').read_text(), 'mine')
        self.assert_external_intact(outside)
        self.assertEqual((self.root / 'keep.txt').read_text(), 'keep')

    def test_reclaim_removes_a_view_whose_whole_tree_was_deleted(self):
        # Setup's temporary folders and a user's old installation folder are removed with everything above them.
        folder, orphan = self.gone_root(below=('tree', 'a', 'b'))
        shutil.rmtree(self.base / 'tree')
        self.assertEqual(alias.reclaim_views(), 1)
        self.assertFalse(os.path.lexists(orphan))

    def test_reclaim_keeps_a_view_whose_nearest_folder_is_a_redirect(self):
        folder, orphan = self.gone_root(below=('tree', 'holder'))
        shutil.rmtree(self.base / 'tree')
        elsewhere = (self.base / 'elsewhere').absolute()
        elsewhere.mkdir()
        for target in (self.base / 'nowhere', elsewhere):
            self.link(self.base / 'tree', target)
            try:
                self.assertEqual(alias.reclaim_views(), 0)
            finally:
                (self.base / 'tree').unlink()
            self.assertTrue(orphan.is_symlink())
        self.assertEqual(alias.reclaim_views(), 1)

    def test_reclaim_keeps_a_view_when_its_nearest_folder_cannot_be_read(self):
        if hasattr(os, 'geteuid') and os.geteuid() == 0:
            self.skipTest('permissions do not apply to root')
        folder, orphan = self.gone_root(below=('locked', 'holder'))
        folder.parent.rmdir()
        (self.base / 'locked').chmod(0)
        try:
            self.assertEqual(alias.reclaim_views(), 0)
        finally:
            (self.base / 'locked').chmod(0o700)
        self.assertTrue(orphan.is_symlink())
        self.assertEqual(alias.reclaim_views(), 1)

    def test_reclaim_keeps_a_view_whose_folder_is_off_a_local_drive(self):
        folder, orphan = self.gone_root()
        self.backend.remote.add(self.base / 'holder')
        self.assertEqual(alias.reclaim_views(), 0)
        self.assertTrue(orphan.is_symlink())
        self.backend.remote.clear()
        self.assertEqual(alias.reclaim_views(), 1)

    def test_probe_keeps_a_view_when_nearest_folder_is_not_listable(self):
        if hasattr(os, 'geteuid') and os.geteuid() == 0:
            self.skipTest('permissions do not apply to root')
        folder, orphan = self.gone_root(below=('locked',))
        (self.base / 'locked').chmod(0o100)
        try:
            self.assertEqual(alias.reclaim_views(), 0)
        finally:
            (self.base / 'locked').chmod(0o700)
        self.assertTrue(orphan.is_symlink())

    def test_probe_keeps_a_view_when_no_ancestor_exists(self):
        folder, orphan = self.gone_root()
        real = self.backend.io

        class Nowhere:
            def __init__(self, path):
                self.path = path
            def __fspath__(self):
                return str(self.path)
            def lstat(self):
                raise FileNotFoundError(errno.ENOENT, 'drive absent')

        self.backend.io = lambda path: Nowhere(path) if path in (folder, *folder.parents) else real(path)
        try:
            self.assertEqual(alias.reclaim_views(), 0)
        finally:
            self.backend.io = real
        self.assertTrue(orphan.is_symlink())

    def test_reclaim_keeps_a_view_whose_folder_returns_before_the_lock_is_held(self):
        folder, orphan = self.gone_root()
        locked = []
        plain_coordinate = self.backend.coordinate

        @contextmanager
        def reinstalled(root):
            # Another process reinstalls the folder while this one waits for the lock.
            folder.mkdir()
            with plain_coordinate(root):
                locked.append(root)
                yield

        with patch.object(self.backend, 'coordinate', side_effect=reinstalled):
            self.assertEqual(alias.reclaim_views(), 0)
        self.assertEqual(locked, [folder])
        self.assertTrue(orphan.is_symlink())
        self.assertTrue(folder.is_dir())

    def test_reclaim_does_nothing_off_windows(self):
        folder, orphan = self.gone_root()
        self.backend.on_windows = False
        self.assertEqual(alias.reclaim_views(), 0)
        self.backend.on_windows = True
        self.assertTrue(orphan.is_symlink())

    def test_first_view_of_a_process_reclaims_orphans_and_a_failure_never_blocks_it(self):
        folder, orphan = self.gone_root()
        alias._reclaim_once.cache_clear()
        view = alias.runtime_view(self.root)
        self.assertTrue(view.is_symlink())
        self.assertFalse(os.path.lexists(orphan))
        folder, orphan = self.gone_root()
        alias._reclaim_once.cache_clear()
        with patch.object(alias, 'reclaim_views', side_effect=RuntimeError('boom')):
            self.assertEqual(alias.runtime_view(self.root), view)

    def test_a_short_name_for_a_folder_of_files_reclaims_orphans_too(self):
        # An installation in a short place never asks for a runtime's view: its deep model folders' short names go here.
        first, second = self.base / 'models-1', self.base / 'models-2'
        first.mkdir()
        orphan = alias.folder_view(first)
        shutil.rmtree(first)
        second.mkdir()
        alias._reclaim_once.cache_clear()
        view = alias.folder_view(second)
        self.assertTrue(view.is_symlink())
        self.assertFalse(os.path.lexists(orphan))
        alias._reclaim_once.cache_clear()
        with patch.object(alias, 'reclaim_views', side_effect=RuntimeError('boom')):
            self.assertEqual(alias.folder_view(second), view)

    def test_drop_keeps_empty_parents_and_missing_aliases(self):
        alias.drop_view(self.root)
        alias.runtime_view(self.root)
        alias.drop_view(self.root)
        self.assertTrue(self.backend.parents[0].is_dir())
        self.assertTrue(self.root.is_dir())

    def test_drop_parent_occupied_by_file_is_a_harmless_noop(self):
        parent = self.backend.parents[0]
        parent.parent.mkdir(parents=True)
        parent.write_text('not an alias directory')
        alias.drop_view(self.root)
        self.assertEqual(parent.read_text(), 'not an alias directory')
        self.assertTrue(self.root.is_dir())

    def test_view_membership_and_translation_accept_uppercase_digest_spelling(self):
        view = self.view_name().with_name(self.view_name().name.upper())
        view.parent.mkdir(parents=True)
        with patch.object(self.backend, 'junction', side_effect=lambda path: path.name == view.name), \
                patch.object(self.backend, 'readlink', return_value=str(self.root)):
            self.assertTrue(alias.is_view(view))
            self.assertEqual(alias.real_path(view / 'missing'), self.root / 'missing')


ROOT_MATRIX_SCRIPT = r'''
import hashlib, json, os, stat, tempfile
from pathlib import Path
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch
from freevideo_engine import installation_cleanup as i, launcher_bridge as b, version_cleanup as v
from freevideo_engine import package_cleanup as p, storage as s, portable, torch_download
from freevideo_engine.launcher_session import Session
from freevideo_engine import hardware
try:
    from freevideo_engine import runtime_alias as a
except ImportError:
    a = None
assert str(Path(i.__file__).resolve()).startswith(str(Path(sys.argv[1]).resolve()))
win = sys.argv[3] == 'windows'
names = ('scan', 'Cleaner.start', 'local_path', 'remove', 'discard', 'cache_bytes', 'listing',
         'verify', 'managed_model', 'compact_sources', 'tree_bytes', 'unique_bytes', 'plain_tree',
         'unchanged_source', 'bridge.create', 'Session.cleanup_downloads', 'portable.initialize')
groups = ('plain', 'root-link', 'ancestor-link', 'internal-link')
result = {}
with tempfile.TemporaryDirectory(prefix='af2-matrix-') as temp, ExitStack() as stack:
    base = Path(temp)
    stack.enter_context(patch.object(v, 'windows', return_value=win, create=True))
    stack.enter_context(patch.object(p, 'windows', return_value=win, create=True))
    if a is not None:
        stack.enter_context(patch.object(a._backend, 'windows', return_value=win))
        stack.enter_context(patch.object(a._backend, 'locations', return_value=[]))
        stack.enter_context(patch.object(a._backend, 'junction', side_effect=lambda path: stat.S_ISLNK(os.lstat(path).st_mode)))
    stack.enter_context(patch.object(torch_download, 'catalog', return_value=[{'filename': 'fixture.whl', 'bytes': 5}]))
    for group in groups:
        result[group] = {}
        for number, name in enumerate(names):
            place = base / group / str(number); physical = place / 'physical'
            physical.mkdir(parents=True)
            outside = place / 'outside'; outside.mkdir(); (outside / 'KEEP').write_bytes(b'outside')
            chosen = physical
            if group == 'root-link':
                chosen = place / 'chosen'; chosen.symlink_to(physical, target_is_directory=True)
            elif group == 'ancestor-link':
                ancestor = place / 'ancestor'; ancestor.symlink_to(place, target_is_directory=True)
                chosen = ancestor / 'physical'
            if group == 'internal-link':
                (physical / 'redirect').symlink_to(outside, target_is_directory=True)
            def put(relative, data=b'owned'):
                path = physical / relative; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(data); return path
            def scan_files():
                relative = ('uv.exe' if os.name == 'nt' else 'uv' if sys.platform == 'darwin' else 'uv-x86_64-unknown-linux-gnu/uv')
                put('tools/' + relative, b'uv'); put('downloads/uv-cache/payload'); put('downloads/torch-wheels/fixture.whl')
            def cleaner(selected):
                worker = i.Cleaner(); worker.start(selected); worker.thread.join(10)
                return [worker.state['status'], worker.state['bytes'], worker.plan['root'] == str(physical)]
            try:
                if name == 'scan':
                    scan_files(); plan = i.scan(chosen); value = [plan['bytes'], plan['root'] == str(physical)]
                elif name == 'Cleaner.start':
                    scan_files(); value = cleaner(chosen)
                elif name in ('local_path', 'remove', 'discard'):
                    put('old/payload')
                    if name == 'local_path': value = i.local_path(chosen, chosen / 'old')
                    elif name == 'remove': value = [v.remove(chosen / 'old', chosen, []), (physical / 'old/payload').exists()]
                    else: value = [p.discard(chosen / 'old', chosen, []), (physical / 'old/payload').exists()]
                elif name in ('cache_bytes', 'tree_bytes', 'unique_bytes', 'plain_tree', 'listing'):
                    put('payload')
                    if name == 'listing': value = {k: row[0] for k, row in portable.listing(chosen).items()}
                    else: value = {'cache_bytes': i.cache_bytes, 'tree_bytes': v.tree_bytes, 'unique_bytes': p.unique_bytes, 'plain_tree': v.plain_tree}[name](chosen)
                elif name in ('verify', 'portable.initialize'):
                    put('payload')
                    spec = dict(schema_version=1, variant='rowwise', files=[dict(path='payload', bytes=5, sha256=hashlib.sha256(b'owned').hexdigest())],
                                python='python/python.exe', source='source', comfy='ComfyUI', vdn='vdn', model_root='models', encoder_root='models/encoder', cache='cache')
                    if name == 'verify':
                        portable.verify(chosen, spec); value = ['verified', (physical / 'engine/portable-verified.json').exists()]
                    else:
                        put('portable.json', json.dumps(spec).encode())
                        with patch.object(hardware, 'detect', side_effect=RuntimeError('REACHED_GPU_AFTER_REAL_VERIFY')):
                            portable.initialize(chosen)
                elif name == 'unchanged_source':
                    put('payload'); put('launcher-source.json', json.dumps({'sha256': {'payload': hashlib.sha256(b'owned').hexdigest()}}).encode())
                    value = v.unchanged_source(chosen)
                elif name in ('managed_model', 'compact_sources'):
                    file = 'h3-base/transformer/a.safetensors'; model = put('models/' + file)
                    row = dict(file=file, bytes=5, sha256=hashlib.sha256(b'owned').hexdigest())
                    if name == 'managed_model': value = s.managed_model(chosen, model)
                    else:
                        s.record_download(physical, model, row)
                        report = s.compact_sources(dict(root=chosen, model_dir=chosen / 'models'), [row], place / 'report.json')
                        value = [report['released_bytes'], model.exists()]
                elif name == 'bridge.create':
                    old = put('bridge/old/payload'); os.utime(old.parent, (1, 1))
                    session = b.create(chosen); value = [session.resolve().parent == physical / 'bridge', old.exists()]
                    b.remove(session)
                elif name == 'Session.cleanup_downloads':
                    scan_files()
                    session = Session.__new__(Session)
                    session.controller = Mock(busy=False, selection=None); session.importer = Mock(busy=False); session.upgrade = Mock(active=False)
                    session.closing = False; session.model_switch = None; session.image_installer = None
                    session.updater = None; session.cleaner = i.Cleaner(); session.engine_root = lambda: chosen.resolve()
                    session.cleanup_downloads(); session.cleaner.thread.join(10)
                    value = [session.cleaner.state['status'], session.cleaner.state['bytes']]
            except Exception as error:
                value = ['error', type(error).__name__]
                if str(error) == 'REACHED_GPU_AFTER_REAL_VERIFY': value = str(error)
            result[group][name] = value
            assert (outside / 'KEEP').read_bytes() == b'outside'
print(json.dumps(result, sort_keys=True))
'''


@posix_windows_simulation
class CompleteRootComparisonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repository = Path(__file__).resolve().parents[1]
        cls.baseline = cls.enterClassContext(baseline_tree(cls.repository))

    def matrix(self, tree, platform):
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        output = subprocess.run([sys.executable, '-I', '-B', '-c',
            'import sys; sys.path.insert(0, sys.argv[1]); exec(sys.argv[2])', str(tree), ROOT_MATRIX_SCRIPT,
            platform, str(self.repository.parent)], env=env, cwd=tree, capture_output=True, text=True, check=True)
        return json.loads(output.stdout)

    def test_windows_user_root_and_ancestor_seventeen_entries_match_complete_release(self):
        baseline, current = self.matrix(self.baseline, 'windows'), self.matrix(self.repository, 'windows')
        for group in ('plain', 'root-link', 'ancestor-link'):
            for name in baseline[group]:
                with self.subTest(group=group, entry=name):
                    self.assertEqual(current[group][name], baseline[group][name])
                    self.assertFalse(isinstance(current[group][name], list) and current[group][name][0] == 'error',
                                     'Ordinary/user roots must execute successfully, not agree on fixture errors')
        self.assertEqual(current['root-link']['scan'], [10, True])
        self.assertEqual(current['root-link']['compact_sources'], [5, False])
        self.assertEqual(current['root-link']['portable.initialize'], 'REACHED_GPU_AFTER_REAL_VERIFY')
        self.assertEqual(current['root-link']['Session.cleanup_downloads'], ['ready', 10])

    def test_non_windows_four_groups_seventeen_entries_match_complete_release(self):
        baseline, current = self.matrix(self.baseline, 'posix'), self.matrix(self.repository, 'posix')
        for group, entries in baseline.items():
            for name in entries:
                with self.subTest(group=group, entry=name):
                    self.assertEqual(current[group][name], baseline[group][name])
        self.assertEqual(current['root-link']['Session.cleanup_downloads'], ['ready', 10])

    def test_offline_assembly_user_junction_prepares_like_complete_release(self):
        from tests.test_offline_packages import OfflinePackageTests
        with tempfile.TemporaryDirectory(prefix='af2-packages-') as temp:
            fixture = OfflinePackageTests()
            fixture.root = Path(temp)
            script = r'''
import json, os, stat, tempfile
from pathlib import Path
from unittest.mock import patch
from contextlib import ExitStack
from freevideo_engine import offline_packages as p
try:
    from freevideo_engine import runtime_alias as a
except ImportError:
    a = None
with tempfile.TemporaryDirectory(prefix='assembly-') as temp, ExitStack() as stack:
    if a is not None:
        stack.enter_context(patch.object(a._backend, 'windows', return_value=True))
        stack.enter_context(patch.object(a._backend, 'locations', return_value=[]))
        stack.enter_context(patch.object(a._backend, 'junction', side_effect=lambda path: stat.S_ISLNK(os.lstat(path).st_mode)))
    rows = [p.import_archive(path, Path(temp) / 'install') for path in sys.argv[4:7]]
    chosen = Path(temp) / 'chosen'
    chosen.symlink_to(rows[0]['root'], target_is_directory=True)
    importer = p.Importer(); importer.prepare(chosen, [r['root'] for r in rows[1:]], Path(sys.argv[1]))
    importer.thread.join(15)
    print(json.dumps(dict(status=importer.state['status'], busy=importer.busy, error=importer.state.get('error', ''))))
'''
            def run(tree):
                # Each release receives a runtime receipt matching its pinned packages.
                identity = subprocess.run([sys.executable, '-I', '-B', '-c',
                    'import sys,json; sys.path.insert(0,sys.argv[1]); '
                    'from freevideo_engine import offline_packages as p; '
                    'print(json.dumps(dict(dependency_id=p.dependency_id(),runtime_id=p.runtime_id())))',
                    str(tree)], cwd=tree, capture_output=True, text=True, check=True)
                archives = fixture.components(identity=json.loads(identity.stdout))
                output = subprocess.run([sys.executable, '-I', '-B', '-c',
                    'import sys; sys.path.insert(0, sys.argv[1]); exec(sys.argv[2])', str(tree), script,
                    temp, *(str(path) for path in archives)], cwd=tree,
                    env={k: v for k, v in os.environ.items() if not k.startswith('GIT_')},
                    capture_output=True, text=True, check=True)
                return json.loads(output.stdout)
            baseline, current = run(self.baseline), run(self.repository)
            self.assertEqual(current, baseline)
            self.assertEqual(current, dict(status='prepared', busy=False, error=''))


class UserRootSessionTests(AliasFixture):
    def test_session_init_accepts_freevideo_launcher_home_user_junction(self):
        from freevideo_engine import launcher_session as session, launcher_bridge
        from freevideo_engine.launcher_settings import Store
        chosen = self.link(self.base / 'user-launcher')
        controller = Mock(busy=False, state={}, selection=None)
        controller.restore.return_value = False
        with patch.dict(os.environ, FREEVIDEO_LAUNCHER_HOME=str(chosen)), \
                patch.object(session, 'Controller', return_value=controller), \
                patch.object(session, 'runtime_packages_supported', return_value=True), \
                patch.object(session.Session, 'inspect_compatibility'), \
                patch('freevideo_engine.launcher_update.current_build', return_value=None):
            instance = session.Session(Path(__file__).resolve().parents[1], store=Store(self.base / 'store'))
        self.assertIsNotNone(instance.bridge)
        self.assertEqual(instance.bridge.parent, chosen / 'bridge')
        launcher_bridge.remove(instance.bridge)

    def test_session_init_catches_invalid_alias_as_oserror(self):
        from freevideo_engine import launcher_session as session
        from freevideo_engine.launcher_settings import Store
        view = alias.runtime_view(self.root)
        view.unlink(); view.mkdir()
        controller = Mock(busy=False, state={}, selection=None)
        controller.restore.return_value = False
        with patch.dict(os.environ, FREEVIDEO_LAUNCHER_HOME=str(view)), \
                patch.object(session, 'Controller', return_value=controller), \
                patch.object(session, 'runtime_packages_supported', return_value=True), \
                patch.object(session.Session, 'inspect_compatibility'), \
                patch('freevideo_engine.launcher_update.current_build', return_value=None):
            instance = session.Session(Path(__file__).resolve().parents[1], store=Store(self.base / 'store'))
        self.assertIsNone(instance.bridge)
        self.assertEqual(list(view.iterdir()), [])


class InvalidAliasInputTests(AliasFixture):
    def entries(self, root):
        from freevideo_engine import installation_cleanup as i, launcher_bridge as b, version_cleanup as v
        from freevideo_engine import package_cleanup as p, storage as s, portable, comfy_library as c
        old = root / 'old'
        plan = dict(root=str(root), cache=None, wheels=[])
        return {
            'real_path': lambda: alias.real_path(root),
            'is_view': lambda: alias.is_view(root.parent),
            'checked_real_path': lambda: alias.checked_real_path(root),
            'local_path': lambda: i.local_path(root, old),
            'cache_bytes': lambda: i.cache_bytes(root),
            'uv_path': lambda: i.uv_path(root),
            'scan': lambda: i.scan(root),
            'clean': lambda: i.clean(plan),
            'Cleaner.start': lambda: i.Cleaner().start(root),
            'bridge.create': lambda: b.create(root),
            'bridge.remove': lambda: b.remove(root / 'bridge' / 'old'),
            'bridge.write_status': lambda: b.write_status(root / 'bridge' / 'old', {}),
            'bridge.read_status': lambda: b.read_status(root / 'bridge' / 'old'),
            'bridge.request': lambda: b.request(root / 'bridge' / 'old'),
            'bridge.take_request': lambda: b.take_request(root / 'bridge' / 'old'),
            'version.remove': lambda: v.remove(old, root, running=[]),
            'version.tree_bytes': lambda: v.tree_bytes(root),
            'version.digest': lambda: v.digest(old / 'precious'),
            'version.plain_tree': lambda: v.plain_tree(root),
            'version.unchanged_source': lambda: v.unchanged_source(root),
            'version.sources': lambda: v.sources(root, root, set(), '2026.10.2.1-1234567812345678'),
            'version.downloads': lambda: v.downloads(root, root, set()),
            'version.applications': lambda: v.applications(root, root, set()),
            'version.environments': lambda: v.environments(root, root),
            'version.finish_retired': lambda: v.finish_retired(root, root, re.compile('old')),
            'version.editable_sources': lambda: v.editable_sources(root),
            'version.torch_wheels': lambda: v.torch_wheels(root, []),
            'version.approved_digests': lambda: v.approved_digests(root),
            'version.run': lambda: v.run(engine=root, launcher_root=root),
            'package.discard': lambda: p.discard(old, root, running=[]),
            'package.unique_bytes': lambda: p.unique_bytes(root),
            'package.packages': lambda: list(p.packages(root)),
            'package.package_roots': lambda: p.package_roots(root),
            'package.runtime_root': lambda: p.runtime_root(root),
            'package.verified_files': lambda: p.verified_files(root),
            'package.load': lambda: p.load(root / 'receipt.json'),
            'package.installed_at': lambda: p.installed_at(root),
            'package.inside': lambda: p.inside(old, root),
            'package.prune_packages': lambda: p.prune_packages(root),
            'package.prune_downloads': lambda: p.prune_downloads(root),
            'package.copied_models': lambda: p.copied_models(root),
            'package.copy_reason': lambda: p.copy_reason(root),
            'package.run': lambda: p.run(root),
            'package.archive_unchanged': lambda: p.archive_unchanged({'path': str(root / 'receipt.json')}),
            'package.archive_rows': lambda: p.archive_rows({'root': str(root), 'path': str(root / 'receipt.json')}),
            'package.archives': lambda: p.archives([], root),
            'package.delete_archives': lambda: p.delete_archives([], root),
            'storage.fingerprint': lambda: s.fingerprint(old / 'precious'),
            'storage.managed_model': lambda: s.managed_model(root, root / 'models' / 'h3-base/transformer/a.safetensors'),
            'storage.ownership': lambda: s.ownership(root),
            'storage.record_download': lambda: s.record_download(root, root / 'models/a', {'file': 'h3-base/transformer/a.safetensors'}),
            'storage.compact_sources': lambda: s.compact_sources(dict(root=root, model_dir=root / 'models'), [], root / 'report.json'),
            'portable.listing': lambda: portable.listing(root),
            'portable.verify': lambda: portable.verify(root, {'files': []}),
            'comfy._foreign': lambda: c._foreign(old),
            'comfy._remove': lambda: c._remove(old),
            'comfy.release_decoded': lambda: c.release_decoded(old),
            'comfy.release_later': lambda: c.release_later(root),
            'comfy.release_earlier': lambda: c.release_earlier(root),
            'comfy.delete_video': lambda: c.delete_video(root, '2026-10-10/120000-1234abcd'),
            'needs_view': lambda: alias.needs_view(root),
            'runtime_view': lambda: alias.runtime_view(root),
        }

    def check_invalid(self, kind):
        target = self.external()
        view = alias.runtime_view(self.root)
        if kind == 'wrong-target':
            view.unlink(); self.link(view, target)
        elif kind == 'ordinary':
            view.unlink(); view.mkdir(); target = view.absolute()
        elif kind == 'redirected-FV':
            view.unlink(); view.parent.rmdir(); self.link(view.parent, target)
            target = target / view.name
            target.mkdir()
        elif kind in ('read-failure', 'directory-symlink'):
            target = self.root
            message = 'GET denied' if kind == 'read-failure' else 'Not a mount point'
            self.enterContext(patch.object(self.backend, 'readlink', side_effect=OSError(message)))
        else:
            raise AssertionError(kind)
        engine = target / 'engine'
        for name in ('old/precious', 'bridge/old/precious', 'bridge/old/request.json',
                     'models/h3-base/transformer/a.safetensors', 'receipt.json', 'portable.json'):
            file = engine / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b'owned')
        os.utime(engine / 'bridge/old', (1, 1))
        before = {str(p.relative_to(target)): p.read_bytes() for p in target.rglob('*') if p.is_file()}
        directories = {str(p.relative_to(target)) for p in target.rglob('*') if p.is_dir()}
        supplied = view / 'engine'
        resolve = Path.resolve
        def guarded_resolve(path, *args, **kwargs):
            if alias._view_root(path) is not None or path == engine:
                raise AssertionError('invalid alias must stop before resolving its input')
            return resolve(path, *args, **kwargs)  # Only the target's spelling, during authentication.
        def forbidden_io(path):
            if not isinstance(path, (str, bytes, os.PathLike)):
                return False
            path = Path(os.fsdecode(path)).absolute()
            return ((path != view.absolute() and path.is_relative_to(view.absolute()))
                    or path.is_relative_to(engine))
        for name, operation in self.entries(supplied).items():
            with self.subTest(kind=kind, entry=name), ExitStack() as guard:
                guard.enter_context(patch.object(Path, 'resolve', guarded_resolve))
                # Authentication may inspect FV, the junction, and T itself.
                # No API may read/write/enumerate any unauthenticated descendant.
                for owner, method, count in ((builtins, 'open', 1), (io, 'open', 1),
                        *((os, method, 2 if method in ('rename', 'replace') else 1)
                          for method in ('stat', 'lstat', 'scandir', 'mkdir', 'open', 'rename', 'replace', 'unlink', 'rmdir'))):
                    original = getattr(owner, method)
                    def checked_io(*args, _original=original, _count=count, **kwargs):
                        if any(forbidden_io(path) for path in args[:_count]):
                            raise AssertionError('Unauthenticated descendant I/O: ' + name)
                        return _original(*args, **kwargs)
                    guard.enter_context(patch.object(owner, method, checked_io))
                try:
                    result = operation()
                except (OSError, ValueError) as error:
                    result = type(error).__name__
                    if name == 'bridge.create':
                        self.assertIsInstance(error, OSError)  # Session catches only OSError.
                else:
                    if name == 'bridge.create':
                        self.fail('Invalid bridge root must raise OSError')
                if name == 'real_path':
                    self.assertEqual(result, supplied)
                elif name == 'is_view':
                    self.assertFalse(result)
                elif kind == 'ordinary':
                    # The supplied path is already the absolute occupant's
                    # name. It may be echoed in an unchanged plan/error, but
                    # must never be translated to the authenticated runtime.
                    self.assertNotIn(str(self.root), str(result))
                else:
                    self.assertNotIn(str(target), str(result))
            self.assertEqual(before, {str(p.relative_to(target)): p.read_bytes() for p in target.rglob('*') if p.is_file()}, name)
            self.assertEqual(directories, {str(p.relative_to(target)) for p in target.rglob('*') if p.is_dir()}, name)
        self.assertEqual((self.root / 'keep.txt').read_text(), 'keep')

    def test_wrong_target_all_entries_retain_bytes_and_never_resolve(self):
        self.check_invalid('wrong-target')

    def test_ordinary_occupant_all_entries_retain_bytes_and_never_resolve(self):
        self.check_invalid('ordinary')

    def test_redirected_fv_all_entries_retain_bytes_and_never_resolve(self):
        self.check_invalid('redirected-FV')

    def test_read_failure_all_entries_retain_bytes_and_never_resolve(self):
        self.check_invalid('read-failure')

    def test_directory_symlink_all_entries_retain_bytes_and_never_resolve(self):
        self.check_invalid('directory-symlink')

    def test_lexical_membership_does_not_consult_disk(self):
        path = self.view_name() / 'engine'
        with patch.object(self.backend, 'junction', side_effect=AssertionError('lexical only')), \
                patch.object(Path, 'lstat', side_effect=AssertionError('lexical only')):
            self.assertEqual(alias._view_root(path), self.view_name().absolute())

    def test_alias_target_must_be_existing_ordinary_directory(self):
        view = alias.runtime_view(self.root)
        moved = self.root.with_name('physical')
        self.root.rename(moved)
        self.root.symlink_to(moved, target_is_directory=True)
        self.assertEqual(alias.real_path(view / 'engine'), view / 'engine')
        with self.assertRaises(alias.AliasUnavailable) as raised:
            alias.checked_real_path(view / 'engine')
        self.assertEqual(raised.exception.reason, 'invalid')

    def test_short_stored_target_authenticates_by_physical_identity_and_digest(self):
        view = alias.runtime_view(self.root)
        short = self.root.with_name('REAL~1')
        with patch.object(self.backend, 'readlink', return_value=str(short)), \
                patch.object(self.backend, 'validate_root'), \
                patch.object(alias, 'resolved', return_value=self.root), \
                patch.object(self.backend, 'identity', return_value=(7, 123)):
            self.assertEqual(alias.checked_real_path(view / 'engine'), short / 'engine')
            self.assertTrue(alias.is_view(view))
        with patch.object(self.backend, 'readlink', return_value=str(short)), \
                patch.object(self.backend, 'validate_root'), \
                patch.object(alias, 'resolved', return_value=self.root), \
                patch.object(self.backend, 'identity', side_effect=OSError):
            with self.assertRaises(alias.AliasUnavailable):
                alias.checked_real_path(view / 'engine')

    def test_storage_authenticated_short_target_keeps_physical_ownership_paths(self):
        from freevideo_engine import storage, installation_cleanup as installation
        engine = self.root / 'engine'
        model = engine / 'models/h3-base/transformer/a.safetensors'
        model.parent.mkdir(parents=True)
        model.write_bytes(b'owned')
        view = alias.runtime_view(self.root)
        short = self.root.with_name('REAL~1')
        row = dict(file='h3-base/transformer/a.safetensors', bytes=5, sha256=hashlib.sha256(b'owned').hexdigest())
        with patch.object(self.backend, 'readlink', return_value=str(short)), \
                patch.object(self.backend, 'validate_root'), \
                patch.object(alias, 'resolved', return_value=self.root), \
                patch.object(self.backend, 'identity', return_value=(7, 123)), \
                patch.object(installation, 'resolved', return_value=engine):
            self.assertTrue(storage.managed_model(view / 'engine', view / 'engine/models' / row['file']))
            storage.record_download(view / 'engine', view / 'engine/models' / row['file'], row)
        ledger = json.loads((engine / '.freevideo/downloaded-models.json').read_text())
        self.assertEqual(ledger['root'], str(engine))
        self.assertEqual(list(ledger['files']), [str(model)])

    def test_user_root_alias_creation_uses_one_physical_target(self):
        selected = self.link(self.base / 'user-root')
        view = alias.runtime_view(selected)
        self.assertEqual(view, self.view_name())
        self.assertEqual(os.readlink(view), str(self.root))
        with patch.dict(os.environ, FREEVIDEO_RUNTIME_ALIAS=''):
            self.assertEqual(alias.needs_view(selected, 100), alias.needs_view(self.root, 100))

    def test_drop_through_the_user_root_removes_the_view_named_after_the_physical_folder(self):
        selected = self.link(self.base / 'user-root')
        view = alias.runtime_view(selected)
        alias.drop_view(selected)
        self.assertFalse(os.path.lexists(view))
        self.assertTrue(os.path.lexists(selected))
        self.assertEqual((self.root / 'keep.txt').read_text(), 'keep')

    def test_digest_collision_authenticates_both_and_drop_keeps_other_installation(self):
        other = self.external()
        expected = alias._normal(self.root).encode()
        def collision(data):
            return SimpleNamespace(hexdigest=lambda: '12345678' + ('a' if data == expected else 'b') * 32)
        with patch.object(alias.hashlib, 'sha1', side_effect=collision):
            first, second = alias.runtime_view(self.root), alias.runtime_view(other)
            self.assertEqual(first.name, '12345678')
            self.assertEqual(second.name, '12345678bbbb')
            self.assertTrue(alias.is_view(first)); self.assertTrue(alias.is_view(second))
            self.assertEqual(alias.checked_real_path(first / 'engine'), self.root / 'engine')
            self.assertEqual(alias.checked_real_path(second / 'engine'), other / 'engine')
            alias.drop_view(self.root)
            self.assertFalse(first.is_symlink())
            self.assertTrue(second.is_symlink())
        self.assertEqual((self.root / 'keep.txt').read_text(), 'keep')
        self.assert_external_intact(other)

    def test_invalid_secondary_inputs_stop_before_resolving_selected_root(self):
        from freevideo_engine import installation_cleanup as i, version_cleanup as v, package_cleanup as p, storage as s
        view = alias.runtime_view(self.root)
        view.unlink(); view.mkdir()
        invalid = view / 'engine'
        calls = (
            lambda: i.local_path(self.root, invalid),
            lambda: i.clean(dict(root=self.root, cache=None, wheels=[dict(path=invalid)])),
            lambda: i.clean(dict(root=self.root, cache=dict(path=invalid), wheels=[])),
            lambda: v.sources(invalid, self.root, set(), '2026.10.2.1-1234567812345678'),
            lambda: v.environments(self.root, invalid),
            lambda: v.torch_wheels(self.root, [invalid]),
            lambda: v.run(engine=self.root, comfy_root=invalid),
            lambda: p.package_roots(self.root, invalid),
            lambda: p.prune_packages(self.root, invalid),
            lambda: p.run(self.root, invalid),
            lambda: s.managed_model(self.root, invalid),
            lambda: s.compact_sources(dict(root=self.root, model_dir=invalid), [], self.root / 'report.json'),
            lambda: s.compact_sources(dict(root=self.root, model_dir=self.root / 'models'), [], invalid / 'report.json'),
        )
        for index, call in enumerate(calls):
            with self.subTest(entry=index), patch.object(Path, 'resolve', side_effect=AssertionError('authenticate all inputs first')):
                try:
                    call()
                except alias.AliasUnavailable:
                    pass  # clean intentionally reports its existing OSError contract.
        self.assertFalse((self.root / 'report.json').exists())
        self.assertEqual(list(view.iterdir()), [])


class WinBindingContractTests(unittest.TestCase):
    """Execute production bindings/mutex on Linux, with typed DLL call stubs."""
    HIGH = 0x123456789abcdef0

    def api(self):
        class Function:
            def __init__(self, result=1):
                self.result, self.calls = result, []

            def __call__(self, *args):
                self.calls.append(args)
                if isinstance(self.result, BaseException):
                    raise self.result
                return self.restype(self.result).value
        names = ('GetACP', 'WideCharToMultiByte', 'CreateDirectoryW', 'CreateFileW', 'CloseHandle', 'DeviceIoControl',
                 'GetFileInformationByHandle', 'GetFileInformationByHandleEx',
                 'SetFileInformationByHandle', 'CreateMutexW', 'WaitForSingleObject', 'ReleaseMutex', 'GetDriveTypeW')
        dll = SimpleNamespace(**{name: Function() for name in names})
        dll.CreateFileW.result = dll.CreateMutexW.result = self.HIGH
        with patch.object(ctypes, 'WinDLL', return_value=dll, create=True) as load:
            api = alias._WinAPI()
        load.assert_called_once_with('kernel32', use_last_error=True)
        return api

    def test_production_prototypes_and_pointer_width(self):
        api = self.api()
        H, D, B, P, W = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int32, ctypes.c_void_p, ctypes.c_wchar_p
        expected = {
            'GetACP': ([], D),
            'WideCharToMultiByte': ([D, D, W, ctypes.c_int, P, ctypes.c_int, P, ctypes.POINTER(B)], ctypes.c_int),
            'CreateDirectoryW': ([W, P], B),
            'CreateFileW': ([W, D, D, P, D, D, H], H),
            'CloseHandle': ([H], B),
            'DeviceIoControl': ([H, D, P, D, P, D, ctypes.POINTER(D), P], B),
            'GetFileInformationByHandle': ([H, ctypes.POINTER(alias._FileInformation)], B),
            'GetFileInformationByHandleEx': ([H, ctypes.c_int, P, D], B),
            'SetFileInformationByHandle': ([H, ctypes.c_int, P, D], B),
            'CreateMutexW': ([P, B, W], H),
            'WaitForSingleObject': ([H, D], D),
            'ReleaseMutex': ([H], B),
            'GetDriveTypeW': ([W], D),
        }
        self.assertEqual(ctypes.sizeof(alias._HANDLE), ctypes.sizeof(ctypes.c_void_p))
        for name, declaration in expected.items():
            with self.subTest(function=name):
                function = getattr(api, name)
                self.assertEqual((function.argtypes, function.restype), declaration)
        self.assertEqual(api.open('C:\\root'), self.HIGH)
        self.assertEqual(api.CreateMutexW(None, False, 'Local\\test'), self.HIGH)
        api.CloseHandle(self.HIGH)
        self.assertEqual(api.CloseHandle.calls, [(self.HIGH,)])

    def test_local_drive_is_a_fixed_or_removable_drive_only(self):
        api = self.api()
        backend = alias._Backend()
        with patch.object(alias, '_win_api', return_value=api):
            # 0 unknown, 1 no root, 2 removable, 3 fixed, 4 network, 5 optical, 6 RAM.
            for kind, local in ((0, False), (1, False), (2, True), (3, True), (4, False), (5, False), (6, False)):
                api.GetDriveTypeW.result = kind
                self.assertEqual(backend.local_drive(PureWindowsPath('D:\\fv-build\\jobs\\x')), local, kind)
            api.GetDriveTypeW.result = OSError(5, 'denied')
            self.assertFalse(backend.local_drive(PureWindowsPath('D:\\x')))
        self.assertEqual(api.GetDriveTypeW.calls[0], ('D:\\',))

    def test_invalid_handle_and_saved_last_error_contract(self):
        api = self.api()
        api.CreateFileW.result = ctypes.c_void_p(-1).value
        with patch.object(ctypes, 'get_last_error', return_value=123, create=True) as last, \
                patch.object(ctypes, 'WinError', side_effect=lambda n: OSError(n, 'saved error'), create=True) as error:
            with self.assertRaises(OSError) as raised:
                api.open('C:\\root')
            self.assertEqual(raised.exception.errno, 123)
            error.assert_called_once_with(123)
            last.assert_called_once_with()
            last.reset_mock(); error.reset_mock()
            with self.assertRaises(OSError):
                api.check(0)
            error.assert_called_once_with(123)
            last.assert_called_once_with()
            last.reset_mock()
            self.assertEqual(api.check(self.HIGH), self.HIGH)
            last.assert_not_called()
        # NULL is the mutex failure sentinel, not INVALID_HANDLE_VALUE.
        api.CreateMutexW.result = 0
        with patch.object(alias, '_win_api', return_value=api), \
                patch.object(ctypes, 'get_last_error', return_value=5, create=True), \
                patch.object(ctypes, 'WinError', side_effect=lambda n: OSError(n, 'mutex failed'), create=True):
            with self.assertRaises(OSError):
                with alias._Backend().coordinate('C:\\root'):
                    self.fail('NULL mutex must not enter')
        self.assertEqual(api.CloseHandle.calls, [])

    def test_coordinate_success_abandoned_timeout_failed_and_exception_cleanup(self):
        for wait, body_error in ((0, False), (0x80, False), (0, True), (0x80, True),
                                 (0x102, False), (0xffffffff, False), (OSError(9, 'wait raised'), False)):
            with self.subTest(wait=wait, body_error=body_error):
                api = self.api()
                api.WaitForSingleObject.result = wait
                entered = []
                with patch.object(alias, '_win_api', return_value=api), \
                        patch.object(ctypes, 'get_last_error', return_value=6, create=True), \
                        patch.object(ctypes, 'WinError', side_effect=lambda n: OSError(n, 'wait failed'), create=True):
                    try:
                        with alias._Backend().coordinate('C:\\root'):
                            entered.append(True)
                            if body_error:
                                raise RuntimeError('body failed')
                    except (OSError, RuntimeError) as error:
                        if wait == 0x102:
                            self.assertEqual(error.errno, errno.EBUSY)
                        elif wait == 0xffffffff:
                            self.assertEqual(error.errno, 6)
                        elif body_error:
                            self.assertIsInstance(error, RuntimeError)
                        elif isinstance(wait, BaseException):
                            self.assertIs(error, wait)
                        else:
                            raise
                acquired = wait in (0, 0x80)
                self.assertEqual(entered, [True] if acquired else [])
                self.assertEqual(api.ReleaseMutex.calls, [(self.HIGH,)] if acquired else [])
                self.assertEqual(api.CloseHandle.calls, [(self.HIGH,)])
                self.assertEqual(api.WaitForSingleObject.calls, [(self.HIGH, 10000)])
                name = api.CreateMutexW.calls[0][2]
                self.assertRegex(name, r'^Local\\FreeVideo\.RuntimeAlias\.[0-9a-f]{40}$')


class CleanupJunctionTests(AliasFixture):
    def setUp(self):
        super().setUp()
        for name in ('package_cleanup', 'version_cleanup'):
            self.enterContext(patch('freevideo_engine.' + name + '.windows', return_value=True))

    def long_runtime(self):
        target = self.base.absolute()
        for _ in range(6):
            target /= '中文 长目录 ' + 'x' * 40
        target.parent.mkdir(parents=True)
        self.root.rename(target)
        self.root = target
        self.assertGreater(alias.path_chars(self.root), 300)
        return alias.runtime_view(self.root)

    def test_alias_and_extended_io_cleanup_uses_real_long_root_and_plain_results(self):
        from freevideo_engine import installation_cleanup as installation, package_cleanup as package
        from tests.fake_long_paths import ExtendedFilesystem
        view = self.long_runtime()
        engine = self.root / 'engine'
        wheel = engine / 'downloads' / 'torch-wheels' / 'fixture.whl'
        wheel.parent.mkdir(parents=True)
        wheel.write_bytes(b'owned')
        outside = self.external()
        redirected = self.link(wheel.parent / 'external', outside)
        model = engine / 'models' / 'model.bin'
        model.parent.mkdir()
        model.write_bytes(b'installed')
        digest = 'a' * 64
        stage = model.parent / package.STAGES / (digest[:16] + '-official')
        stage.mkdir(parents=True)
        (stage / 'part').write_bytes(b'partial')
        external_stage = self.link(stage.parent / (digest[:16] + '-external'), outside)
        rows = [dict(filename='fixture.whl', bytes=5),
                dict(filename='external/precious.txt', bytes=len(b'external data'))]
        with ExtendedFilesystem(self.root) as filesystem, \
                patch('freevideo_engine.torch_download.catalog', return_value=rows):
            plan = installation.scan(view / 'engine')
            self.assertEqual(plan['root'], str(engine))
            self.assertEqual([row['path'] for row in plan['wheels']], [str(wheel)])
            self.assertEqual(plan['bytes'], 5)
            supplied = dict(plan, root=str(view / 'engine'),
                            wheels=[dict(plan['wheels'][0], path=str(view / 'engine' / wheel.relative_to(engine)))])
            self.assertEqual(installation.clean(supplied), dict(released_bytes=5, skipped=0))
            result = package.prune_downloads(view / 'engine',
                                             index={digest: [view / 'engine' / model.relative_to(engine)]}, running=[])
            self.assertEqual(result['released_bytes'], 7)
            self.assertEqual([row['path'] for row in result['removed']], [str(stage)])
            self.assertEqual([row['path'] for row in result['kept']], [str(external_stage)])
            self.assertNotIn(filesystem.prefix, str(plan) + str(result))
            self.assertNotIn(str(view), str(plan) + str(result))
            self.assertTrue(any(path.startswith(filesystem.prefix + str(engine)) for _, path in filesystem.calls))
        self.assertFalse(wheel.exists())
        self.assertFalse(stage.exists())
        self.assertTrue(redirected.is_symlink())
        self.assertTrue(external_stage.is_symlink())
        self.assert_external_intact(outside)

    def test_alias_and_extended_io_version_helpers_keep_plain_candidate_paths(self):
        from freevideo_engine import version_cleanup as version
        from tests.fake_long_paths import ExtendedFilesystem
        view = self.long_runtime()
        engine = self.root / 'engine'
        old = engine / 'source' / ('2026.10.1.1-' + 'a' * 16)
        old.mkdir(parents=True)
        data = b'owned source'
        (old / 'module.py').write_bytes(data)
        (old / 'launcher-source.json').write_text(json.dumps({'sha256': {'module.py': hashlib.sha256(data).hexdigest()}}))
        size = sum(path.stat().st_size for path in old.iterdir())
        outside = self.external()
        self.link(old.parent / ('2026.9.1.1-' + 'b' * 16), outside)
        current = old.with_name('2026.10.10.1-' + 'c' * 16)
        with ExtendedFilesystem(self.root) as filesystem:
            supplied = view / 'engine' / 'source'
            self.assertEqual(version.tree_bytes(supplied / old.name), size)
            self.assertEqual(version.sources(supplied, view / 'engine', set(), current), [old])
            self.assertEqual(version.remove(supplied / old.name, view / 'engine', running=[]), size)
            self.assertNotIn(filesystem.prefix, str(version.sources(supplied, view / 'engine', set(), current)))
        self.assertFalse(old.exists())
        self.assert_external_intact(outside)

    def test_alias_and_extended_io_storage_preserves_plain_ownership_and_report(self):
        from freevideo_engine import storage
        from tests.fake_long_paths import ExtendedFilesystem
        view = self.long_runtime()
        engine = self.root / 'engine'
        model_dir = engine / 'models'
        model = model_dir / 'h3-base/transformer/owned.safetensors'
        model.parent.mkdir(parents=True)
        model.write_bytes(b'owned')
        row = dict(file='h3-base/transformer/owned.safetensors', bytes=5,
                   sha256=hashlib.sha256(b'owned').hexdigest(), git_blob=None)
        report = engine / 'report.json'
        with ExtendedFilesystem(self.root) as filesystem:
            supplied_model = view / 'engine' / 'models' / row['file']
            storage.record_download(view / 'engine', supplied_model, row)
            ledger, files = storage.ownership(view / 'engine')
            self.assertEqual(ledger, engine / '.freevideo/downloaded-models.json')
            self.assertEqual(list(files), [str(model)])
            result = storage.compact_sources(dict(root=str(view / 'engine'), model_dir=str(view / 'engine' / 'models')),
                                             [row], view / 'engine' / 'report.json')
            self.assertEqual(result['released_bytes'], 5)
            self.assertEqual(result['deleted'][0]['file'], str(model))
            self.assertNotIn(filesystem.prefix, str(result))
            self.assertNotIn(str(view), str(result))
        self.assertFalse(model.exists())
        self.assertEqual(json.loads(report.read_text())['deleted'][0]['file'], str(model))
        self.assertEqual(json.loads(ledger.read_text())['root'], str(engine))

    def test_alias_and_extended_io_bridge_reads_requests_and_returns_plain_session(self):
        from freevideo_engine import launcher_bridge as bridge
        from tests.fake_long_paths import ExtendedFilesystem
        view = self.long_runtime()
        engine = self.root / 'engine'
        old = engine / 'bridge/old'
        old.mkdir(parents=True)
        (old / 'owned').write_text('old')
        os.utime(old, (1, 1))
        with ExtendedFilesystem(self.root):
            session = bridge.create(view / 'engine')
            self.assertEqual(session.parent, engine / 'bridge')
            supplied = view / 'engine/bridge' / session.name
            bridge.write_status(supplied, dict(state='ready'))
            self.assertEqual(bridge.read_status(supplied)['state'], 'ready')
            bridge.request(supplied)
            self.assertEqual(bridge.take_request(supplied)['action'], 'update')
            self.assertIsNone(bridge.take_request(supplied))
            bridge.remove(supplied)
        self.assertFalse(old.exists())
        self.assertFalse(session.exists())

    def test_prefixed_io_paths_still_identify_directory_junctions(self):
        from tests.fake_long_paths import ExtendedFilesystem
        outside = self.external()
        redirected = self.link(self.root / 'redirected', outside)
        with ExtendedFilesystem(self.root) as filesystem:
            self.assertTrue(alias.is_junction(filesystem.io_path(redirected)))
            self.assertFalse(alias.is_junction(filesystem.io_path(self.root)))
        self.assert_external_intact(outside)

    def test_package_discard_retains_directory_containing_external_junction(self):
        from freevideo_engine.package_cleanup import discard
        outside = self.external()
        pack = self.root / 'pack'
        pack.mkdir()
        self.link(pack / 'redirect', outside)
        self.assertIsNone(discard(pack, self.root, running=[]))
        self.assertTrue(pack.exists())
        self.assert_external_intact(outside)

    def test_package_byte_count_resolves_selected_root_and_skips_internal_junction(self):
        from freevideo_engine.package_cleanup import unique_bytes
        outside = self.external()
        folder = self.root / 'package'
        folder.mkdir()
        (folder / 'part').write_bytes(b'part')
        view = self.link(folder / 'redirect', outside)
        self.assertEqual(unique_bytes(view), unique_bytes(outside))
        original = os.lstat
        def guarded(path, *args, **kwargs):
            if Path(path).name == 'precious.txt':
                raise AssertionError('Count entered an external junction')
            return original(path, *args, **kwargs)
        with patch('os.path.islink', return_value=False), patch('os.lstat', side_effect=guarded):
            self.assertEqual(unique_bytes(folder), 4)
        self.assert_external_intact(outside)

    def test_package_discovery_never_reads_redirected_holder_package_or_inner(self):
        from freevideo_engine import package_cleanup as cleanup
        outside = self.external()
        (outside / 'FreeVideo-Windows').mkdir()
        self.link(self.root / cleanup.PACKAGES, outside)
        self.assertEqual(cleanup.package_roots(self.root / 'engine'), [])
        (self.root / cleanup.PACKAGES).unlink()
        holder = self.root / cleanup.PACKAGES
        self.link(holder / 'redirected-package', outside)
        pack = holder / 'ordinary'
        pack.mkdir()
        self.link(pack / cleanup.INNER, outside)
        with patch.object(cleanup, 'load', side_effect=AssertionError('Must not read external marker')):
            self.assertEqual(list(cleanup.packages(holder)), [])
        self.assert_external_intact(outside)

    def test_download_prune_skips_redirected_staging_holder(self):
        from freevideo_engine import package_cleanup as cleanup
        outside = self.external()
        digest = 'a' * 64
        stage = outside / (digest[:16] + '-official')
        stage.mkdir()
        (stage / 'part').write_text('partial')
        models = self.root / 'models'
        models.mkdir()
        target = models / 'model.bin'
        target.write_text('installed')
        self.link(models / cleanup.STAGES, outside)
        result = cleanup.prune_downloads(self.root / 'engine', index={digest: [target]}, running=[])
        self.assertEqual(result['removed'], [])
        self.assertEqual((stage / 'part').read_text(), 'partial')
        self.assert_external_intact(outside)

    def test_download_prune_skips_redirected_sibling_directory(self):
        from freevideo_engine import package_cleanup as cleanup
        outside = self.external()
        (outside / 'model.bin').write_text('model')
        (outside / 'model.bin.partial.hash-rejected-12345678').write_text('partial')
        models = self.link(self.root / 'models', outside)
        result = cleanup.prune_downloads(self.root / 'engine', index={'a' * 64: [models / 'model.bin']}, running=[])
        self.assertEqual(result['removed'], [])
        self.assertEqual((outside / 'model.bin.partial.hash-rejected-12345678').read_text(), 'partial')
        self.assert_external_intact(outside)

    def test_installation_cleanup_resolves_user_selected_root(self):
        from freevideo_engine import installation_cleanup as cleanup
        outside = self.external()
        root = self.link(self.root / 'installation', outside)
        self.assertTrue(cleanup.local_path(root, root / 'precious.txt'))
        self.assertEqual(cleanup.scan(root)['bytes'], 0)
        worker = cleanup.Cleaner()
        worker.start(root)
        worker.thread.join(5)
        self.assertEqual(worker.state['status'], 'ready')
        self.assert_external_intact(outside)

    def test_installation_cache_user_root_resolves_and_internal_junction_is_rejected(self):
        from freevideo_engine.installation_cleanup import cache_bytes
        outside = self.external()
        linked = self.link(self.root / 'cache-view', outside)
        self.assertEqual(cache_bytes(linked), cache_bytes(outside))
        cache = self.root / 'cache'
        cache.mkdir()
        self.link(cache / 'redirect', outside)
        with self.assertRaises(ValueError):
            cache_bytes(cache)
        self.assert_external_intact(outside)

    def test_version_user_root_resolves_and_internal_junction_is_pruned(self):
        from freevideo_engine import version_cleanup as cleanup
        outside = self.external()
        linked = self.link(self.root / 'version', outside)
        self.assertEqual(cleanup.tree_bytes(linked), cleanup.tree_bytes(outside))
        self.assertTrue(cleanup.plain_tree(linked))
        self.assertEqual(cleanup.remove(linked, self.root, running=[]), 0)
        parent = self.root / 'versions'
        parent.mkdir()
        (parent / 'file').write_bytes(b'version')
        self.link(parent / 'redirect', outside)
        original = os.lstat
        def guarded(path, *args, **kwargs):
            if Path(path).name == 'precious.txt':
                raise AssertionError('Count entered an external junction')
            return original(path, *args, **kwargs)
        with patch('os.path.islink', return_value=False), patch('os.lstat', side_effect=guarded):
            self.assertEqual(cleanup.tree_bytes(parent), 7)
        self.assertEqual(cleanup.remove(parent, self.root, running=[]), 0)
        self.assert_external_intact(outside)

    def test_retired_version_cleanup_refuses_nested_external_junction(self):
        from freevideo_engine import version_cleanup as cleanup
        outside = self.external()
        retired = self.root / 'old.retired-12345678'
        retired.mkdir()
        self.link(retired / 'redirect', outside)
        self.assertEqual(cleanup.finish_retired(self.root, self.root, re.compile('old')), 0)
        self.assertTrue(retired.is_dir())
        self.assert_external_intact(outside)

    def test_retired_name_that_is_itself_a_redirect_is_never_handed_to_removal(self):
        from freevideo_engine import version_cleanup as cleanup
        kept = self.root / 'kept'
        kept.mkdir()
        (kept / 'model.bin').write_bytes(b'owned')
        retired = self.link(self.root / 'old.retired-12345678', kept)
        with patch.object(cleanup.shutil, 'rmtree') as remove:
            self.assertEqual(cleanup.finish_retired(self.root, self.root, re.compile('old')), 0)
        remove.assert_not_called()
        self.assertTrue(retired.is_symlink())
        self.assertEqual((kept / 'model.bin').read_bytes(), b'owned')

    def test_retired_ordinary_unreadable_tree_kept_by_main_plain_tree_guard(self):
        from freevideo_engine import version_cleanup as cleanup
        retired = self.root / 'old.retired-12345678'
        retired.mkdir()
        sibling = retired / 'ordinary'
        sibling.write_text('owned')
        unreadable = retired / 'unreadable'
        unreadable.mkdir()
        def walk(path, *args, onerror=None, **kwargs):
            yield str(retired), ['unreadable'], ['ordinary']
            if onerror:
                onerror(PermissionError('ACL enumeration denied'))
        with patch.object(cleanup.os, 'walk', side_effect=walk), \
                patch.object(cleanup.shutil, 'rmtree', side_effect=lambda *args, **kwargs: sibling.unlink()) as remove:
            self.assertEqual(cleanup.finish_retired(self.root, self.root, re.compile('old')), 0)
        remove.assert_not_called()
        self.assertEqual(sibling.read_text(), 'owned')
        self.assertTrue(unreadable.is_dir())

    def test_installation_scan_and_cleaner_translate_alias_before_checks_and_resolve(self):
        from freevideo_engine import installation_cleanup as cleanup
        engine = self.root / 'engine'
        engine.mkdir()
        view = alias.runtime_view(self.root)
        self.assertEqual(cleanup.scan(view / 'engine'), cleanup.scan(engine))
        cleaner = cleanup.Cleaner()
        with patch.object(cleanup, 'scan', wraps=cleanup.scan) as scan:
            cleaner.start(view / 'engine')
            cleaner.thread.join(5)
        scan.assert_called_once_with(str(engine.resolve()))
        self.assertEqual(cleaner.plan['root'], str(engine.resolve()))

    def test_bridge_create_and_remove_use_real_inputs_under_alias_ancestor(self):
        from freevideo_engine import launcher_bridge as cleanup
        engine = self.root / 'engine'
        old = engine / 'bridge' / 'old'
        old.mkdir(parents=True)
        (old / 'owned').write_text('old session')
        os.utime(old, (1, 1))
        view = alias.runtime_view(self.root)
        session = cleanup.create(view / 'engine')
        self.assertEqual(session.parent, engine / 'bridge')
        self.assertFalse(old.exists())  # Authorized cleanup now uses the real boundary.
        cleanup.remove(view / 'engine' / 'bridge' / session.name)
        self.assertFalse(session.exists())

    def test_version_remove_and_statistics_translate_alias_before_authorization(self):
        from freevideo_engine import version_cleanup as cleanup
        engine = self.root / 'engine'
        version = engine / 'old-version'
        version.mkdir(parents=True)
        (version / 'owned').write_bytes(b'owned')
        view = alias.runtime_view(self.root)
        self.assertEqual(cleanup.tree_bytes(view / 'engine' / 'old-version'), 5)
        with patch.object(cleanup.os, 'rename', wraps=os.rename) as rename:
            self.assertEqual(cleanup.remove(view / 'engine' / 'old-version', view / 'engine', running=[]), 5)
        self.assertEqual(rename.call_args.args[0], version)
        self.assertFalse(version.exists())

    def test_alias_process_references_still_protect_real_cleanup_candidates(self):
        from freevideo_engine import version_cleanup as version, package_cleanup as package
        old = self.root / 'engine' / 'old-version'
        old.mkdir(parents=True)
        (old / 'owned').write_bytes(b'owned')
        view = alias.runtime_view(self.root)
        supplied = view / 'engine' / 'old-version'
        for reference in (str(supplied / 'owned'), '--root=' + str(supplied)):
            with self.subTest(reference=reference):
                self.assertEqual(version.remove(supplied, view / 'engine', running=[reference]), 0)
                self.assertIsNone(package.discard(supplied, view / 'engine', running=[reference]))
        self.assertTrue(old.exists())

    def test_storage_alias_inputs_rebuild_real_ownership_boundary(self):
        from freevideo_engine import storage
        # Exercise the existing receipt/hash deletion tests separately in the
        # suite; here assert normalization happens before boundary checks.
        model = self.root / 'engine' / 'models' / 'owned.bin'
        model.parent.mkdir(parents=True)
        model.write_bytes(b'owned')
        view = alias.runtime_view(self.root)
        self.assertTrue(storage.managed_model(view / 'engine', view / 'engine' / 'models' / 'owned.bin'))
        plan = dict(root=str(view / 'engine'), model_dir=str(view / 'engine' / 'models'), storage='expanded')
        report = self.root / 'report.json'
        with patch.object(storage, 'is_junction', wraps=storage.is_junction) as check:
            storage.compact_sources(plan, [], report)
        self.assertEqual(check.call_args_list[0].args[0], model.parent)
        self.assertEqual(plan['root'], str(view / 'engine'))

    def test_portable_listing_translates_alias_before_enumeration(self):
        from freevideo_engine import portable
        view = alias.runtime_view(self.root)
        engine = self.root / 'engine'
        engine.mkdir()
        (engine / 'owned').write_bytes(b'owned')
        with patch.object(portable.os, 'scandir', wraps=os.scandir) as scan:
            listing = portable.listing(view / 'engine')
        self.assertEqual(listing, portable.listing(engine))
        self.assertEqual(Path(scan.call_args_list[0].args[0]), engine)

    def test_package_discard_and_statistics_translate_alias_before_authorization(self):
        from freevideo_engine import package_cleanup as cleanup
        pack = self.root / 'engine' / 'package'
        pack.mkdir(parents=True)
        (pack / 'owned').write_bytes(b'owned')
        view = alias.runtime_view(self.root)
        supplied = view / 'engine' / 'package'
        self.assertEqual(cleanup.unique_bytes(supplied), 5)
        with patch.object(cleanup.os, 'rename', wraps=os.rename) as rename:
            self.assertEqual(cleanup.discard(supplied, view / 'engine', running=[]), 5)
        self.assertEqual(rename.call_args.args[0], pack)
        self.assertFalse(pack.exists())

    def test_non_alias_junction_ancestor_keeps_baseline_cleanup_behavior(self):
        from freevideo_engine import installation_cleanup as installation, launcher_bridge, version_cleanup
        ancestor = self.link(self.base / 'user-redirect')
        engine = self.root / 'engine'
        old = engine / 'old-version'
        old.mkdir(parents=True)
        (old / 'owned').write_bytes(b'owned')
        supplied = ancestor / 'engine'
        self.assertEqual(installation.scan(supplied), installation.scan(engine))
        session = launcher_bridge.create(supplied)
        launcher_bridge.remove(session)
        self.assertFalse(session.exists())
        self.assertEqual(version_cleanup.remove(supplied / 'old-version', supplied, running=[]), 5)
        self.assertFalse(old.exists())

    def test_source_verification_does_not_hash_through_junction(self):
        from freevideo_engine import version_cleanup as cleanup
        outside = self.external()
        source = self.root / 'source'
        source.mkdir()
        self.link(source / 'redirect', outside)
        (source / 'launcher-source.json').write_text(json.dumps({'sha256': {'ordinary': 'unused'}}))
        (source / 'ordinary').write_text('owned')
        with patch.object(cleanup, 'digest', side_effect=AssertionError('No external hashing')):
            self.assertFalse(cleanup.unchanged_source(source))
        self.assert_external_intact(outside)

    def test_source_unreadable_untracked_directory_keeps_baseline_hash_result(self):
        from freevideo_engine import version_cleanup as cleanup
        source = self.root / 'source'
        source.mkdir()
        (source / 'ordinary').write_bytes(b'owned')
        (source / 'unreadable').mkdir()
        digest = hashlib.sha256(b'owned').hexdigest()
        (source / 'launcher-source.json').write_text(json.dumps({'sha256': {'ordinary': digest}}))
        def walk(path, *args, onerror=None, **kwargs):
            yield str(source), ['unreadable'], ['ordinary', 'launcher-source.json']
            if onerror:
                onerror(PermissionError('ACL enumeration denied'))
        with patch.object(cleanup.os, 'walk', side_effect=walk):
            self.assertTrue(cleanup.unchanged_source(source))

    def test_version_discovery_does_not_inspect_junction_candidates(self):
        from freevideo_engine import version_cleanup as cleanup
        outside = self.external()
        parent = self.root / 'versions'
        source = self.link(parent / '2026.10.1.1-1234567812345678', outside)
        download = self.link(parent / ('a' * 64), outside)
        # Native directory junctions are not symbolic links to pathlib.
        with patch.object(Path, 'is_symlink', return_value=False):
            self.assertEqual(cleanup.sources(parent, self.root, set(), '2026.10.2.1-1234567812345678'), [])
            self.assertEqual(cleanup.downloads(parent, self.root, set()), [])
            self.assertEqual(cleanup.applications(parent, self.root, set()), [])
        engine = self.root / 'engine'
        current = engine / 'envs' / 'current'
        current.mkdir(parents=True)
        (current / 'freevideo-host.json').write_text('{"comfy": "same"}')
        self.link(engine / 'envs' / 'comfyui-1234567812345678', outside)
        with patch.object(Path, 'is_symlink', return_value=False):
            self.assertEqual(cleanup.environments(engine, current), [])
        self.assertTrue(source.is_symlink())
        self.assertTrue(download.is_symlink())
        self.assert_external_intact(outside)

    def test_storage_dedup_resolves_user_installation_root(self):
        from freevideo_engine.storage import managed_model, compact_sources
        outside = self.external()
        model = outside / 'models' / 'video.bin'
        model.parent.mkdir()
        model.write_text('model data')
        view = self.link(self.root / 'installation', outside)
        self.assertFalse(managed_model(view, view / 'models' / 'video.bin'))
        result = compact_sources({'root': str(view), 'model_dir': str(view / 'models')}, [], self.root / 'storage.json')
        self.assertEqual(result['released_bytes'], 0)
        self.assertEqual(result['deleted'], [])
        self.assertEqual(result['retained'], [])
        self.assertTrue(managed_model(view, model))
        self.assertEqual(model.read_text(), 'model data')
        self.assert_external_intact(outside)

    def test_storage_dedup_refuses_redirected_model_directory_before_resolving(self):
        from freevideo_engine.storage import compact_sources
        outside = self.external()
        models = self.link(self.root / 'models', outside)
        result = compact_sources({'root': str(self.root), 'model_dir': str(models)}, [], self.root / 'storage.json')
        self.assertEqual(result['released_bytes'], 0)
        self.assertEqual(result['deleted'], [])
        self.assert_external_intact(outside)

    def test_storage_independent_model_root_must_resolve_inside_models_and_reject_internal_redirect(self):
        from freevideo_engine import storage
        models = self.root / 'models'
        models.mkdir()
        owned = models / 'h3-base/transformer/a.safetensors'
        owned.parent.mkdir(parents=True)
        owned.write_bytes(b'owned')
        row = dict(file='h3-base/transformer/a.safetensors', bytes=5, sha256=hashlib.sha256(b'owned').hexdigest())
        storage.record_download(self.root, owned, row)
        outside = self.external()
        selected = self.link(self.base / 'selected-models', outside)
        rejected = storage.compact_sources(dict(root=self.root, model_dir=selected), [row], self.root / 'report.json')
        self.assertEqual(rejected['released_bytes'], 0)
        self.assertTrue(rejected['retained'])
        redirected = self.link(models / 'internal', models)
        rejected = storage.compact_sources(dict(root=self.root, model_dir=redirected), [row], self.root / 'report.json')
        self.assertEqual(rejected['released_bytes'], 0)
        self.assertTrue(rejected['retained'])
        selected.unlink(); self.link(selected, models)
        accepted = storage.compact_sources(dict(root=self.root, model_dir=selected), [row], self.root / 'report.json')
        self.assertEqual(accepted['released_bytes'], 5)
        self.assertFalse(owned.exists())
        self.assert_external_intact(outside)

    def test_delete_candidates_and_retired_parent_junctions_are_not_entered(self):
        from freevideo_engine import version_cleanup as v, package_cleanup as p
        outside = self.external()
        candidate = self.link(self.root / 'old', outside)
        with patch.object(v, 'plain_tree', side_effect=AssertionError('candidate must stop before walk')), \
                patch.object(p, 'unique_bytes', side_effect=AssertionError('candidate must stop before count')):
            self.assertEqual(v.remove(candidate, self.root, []), 0)
            self.assertIsNone(p.discard(candidate, self.root, []))
        parent = self.link(self.root / 'retired', outside)
        with patch.object(Path, 'glob', side_effect=AssertionError('redirected child must not be enumerated')):
            self.assertEqual(v.finish_retired(parent, self.root, re.compile('old')), 0)
        self.assert_external_intact(outside)

    def test_launcher_session_bridge_cleanup_retains_junctions(self):
        from freevideo_engine import launcher_bridge as cleanup
        outside = self.external()
        linked = self.link(self.root / 'bridge' / 'old', outside)
        os.utime(outside, (1, 1))
        cleanup.create(self.root)
        cleanup.remove(linked)
        self.assertTrue(linked.is_symlink())
        self.assert_external_intact(outside)

    def test_launcher_bridge_refuses_internal_bridge_but_accepts_user_root(self):
        from freevideo_engine import launcher_bridge as cleanup
        outside = self.external()
        bridge = self.link(self.root / 'bridge', outside)
        with self.assertRaises(ValueError):
            cleanup.create(self.root)
        cleanup.remove(bridge / 'subdir')
        root = self.link(self.root / 'linked-installation', outside)
        session = cleanup.create(root)
        self.assertEqual(session.parent, root / 'bridge')
        cleanup.remove(session)
        self.assert_external_intact(outside)

    def test_portable_listing_already_refuses_external_directory_links(self):
        from freevideo_engine.portable import listing
        outside = self.external()
        self.link(self.root / 'redirect', outside)
        with self.assertRaises(ValueError):
            listing(self.root)
        self.assert_external_intact(outside)

    def test_portable_listing_resolves_user_root(self):
        from freevideo_engine.portable import listing
        outside = self.external()
        root = self.link(self.root / 'bundle', outside)
        self.assertEqual(listing(root), listing(outside))
        self.assert_external_intact(outside)

    def test_bootstrap_unpack_cleanup_leaves_previous_junction_target_intact(self):
        from freevideo_engine import bootstrap
        outside = self.external()
        destination = self.root / 'tools'
        self.link(destination / 'uv', outside)
        def unpack(archive, stage):
            (stage / 'uv').mkdir()
            (stage / 'uv' / 'tool').write_text('new')
        with patch.object(bootstrap, 'unpack', side_effect=unpack):
            bootstrap.unpack_folder(self.root / 'dummy.zip', destination, 'uv')
        self.assertFalse((destination / 'uv').is_symlink())
        self.assertEqual((destination / 'uv' / 'tool').read_text(), 'new')
        self.assert_external_intact(outside)

    def test_creation_cleanup_inventory_never_walks_into_external_junction(self):
        from freevideo_engine import comfy_library as cleanup
        outside = self.external()
        folder = self.root / 'run'
        self.link(folder / 'video.artifacts' / 'redirect', outside)
        original = cleanup._plain
        def no_external_stat(path):
            if Path(path).name == 'precious.txt':
                raise AssertionError('Inventory walked through an external junction')
            return original(path)
        # os.walk only tests islink; False models a Windows directory junction.
        with patch('os.path.islink', return_value=False), \
                patch.object(cleanup, '_plain', side_effect=no_external_stat):
            self.assertEqual(cleanup._foreign(folder), ['video.artifacts/redirect'])
        self.assert_external_intact(outside)

    def test_comfy_ordinary_tree_keeps_baseline_bottomup_sibling_order(self):
        from freevideo_engine import comfy_library as cleanup
        folder = self.root / 'ordinary-run'
        for relative in ('first/nested/a', 'first/b', 'second/c', 'root'):
            path = folder / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'owned')
        expected = []
        for parent, folders, files in os.walk(folder, topdown=False):
            expected += [('unlink', str(Path(parent) / name)) for name in files]
            expected += [('rmdir', str(Path(parent) / name)) for name in folders]
        expected.append(('rmdir', str(folder)))
        actual = []
        unlink, rmdir = Path.unlink, Path.rmdir
        def record_unlink(path, *args, **kwargs):
            actual.append(('unlink', str(path)))
            return unlink(path, *args, **kwargs)
        def record_rmdir(path, *args, **kwargs):
            actual.append(('rmdir', str(path)))
            return rmdir(path, *args, **kwargs)
        with patch.object(cleanup, 'windows', return_value=True), \
                patch.object(Path, 'unlink', record_unlink), patch.object(Path, 'rmdir', record_rmdir):
            self.assertEqual(cleanup._remove(folder), (20, []))
        self.assertEqual(actual, expected)

    def test_retired_creation_cleanup_keeps_external_junction_root_and_contents(self):
        from freevideo_engine import comfy_library as cleanup
        outside = self.external()
        folder = self.root / 'retired-run'
        linked = self.link(folder / 'video.artifacts' / 'redirect', outside)
        (folder / 'video.mp4').write_bytes(b'owned video')
        with patch.object(cleanup, 'windows', return_value=True), patch('os.path.islink', return_value=False):
            self.assertEqual(cleanup._remove(linked)[0], 0)
            freed, left = cleanup._remove(folder)
        self.assertEqual(freed, len(b'owned video'))
        self.assertIn(str(linked), left)
        self.assertTrue(linked.is_symlink())
        self.assert_external_intact(outside)


if __name__ == '__main__':
    unittest.main()
