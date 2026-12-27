"""Native Windows/NTFS checks, stdlib only; Python 3.12, long paths on OR off.

python -m unittest tests.test_runtime_alias_windows
All fixtures and alias locations are under this process's TEMP. No system
settings or production FV directory are modified.
"""
import ctypes
from concurrent.futures import ThreadPoolExecutor
import errno
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from freevideo_engine import runtime_alias as alias
from freevideo_engine.long_paths import extended, path_chars, plain


@unittest.skipUnless(os.name == 'nt', 'Native Windows junction checks')
class RuntimeAliasWindowsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        print('system_long_paths() =', alias.system_long_paths(), flush=True)

    def setUp(self):
        # TEMP is often spelled with an 8.3 name; the junction is named after the physical folder.
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix='fv-', dir=os.environ.get('TEMP'))))
        self.parents = [self.base / 'p' / 'FV', self.base / 'l' / 'FV']
        self.addCleanup(self.cleanup_fixture)
        self.enterContext(patch.object(alias._backend, 'locations', return_value=self.parents))
        self.enterContext(patch.dict(os.environ, {'FREEVIDEO_RUNTIME_ALIAS': '1'}))
        # TEMP often lies under a long user profile. Production's 40-character
        # reserve is tested in test_runtime_alias; only this fixture's reserve
        # is enlarged, so it need not touch C:\ProgramData\FV or a drive root.
        self.enterContext(patch.object(alias, 'ALIAS_ROOT_RESERVE', 259))
        self.assertLess(path_chars(self.parents[0] / ('a' * 16)), 259,
                        'TEMP must allow an ordinary alias below MAX_PATH')
        self.root = self.make_root('真实 安装')
        self.other = self.make_root('其他 安装')

    def cleanup_fixture(self):
        # Remove our fixture's reparse points without entering their targets,
        # then delete ordinary files using extended I/O (including long roots).
        base = Path(extended(self.base, windows=True))
        if not base.exists():
            return
        for directory, folders, files in os.walk(base, topdown=True, followlinks=False):
            for name in folders[:]:
                path = Path(directory) / name
                if alias.is_junction(path):
                    folders.remove(name)
                    os.rmdir(path)
            for name in files:
                path = Path(directory) / name
                if path.is_symlink():
                    path.unlink()
        shutil.rmtree(base)
        self.assertFalse(base.exists())

    def make_root(self, name, long=False):
        root = self.base / name
        if long:
            while path_chars(root) <= 310:
                root /= '中文 空格-' + 'x' * 35
        Path(extended(root, windows=True)).mkdir(parents=True)
        Path(extended(root / 'portable.json', windows=True)).write_text('{}', encoding='utf-8')
        Path(extended(root / 'keep.txt', windows=True)).write_text('保留文件', encoding='utf-8')
        return root

    def candidate(self, root=None, length=8):
        digest = hashlib.sha1(alias._normal(root or self.root).encode('utf-8')).hexdigest()
        return self.parents[0] / digest[:length]

    def junction(self, target, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = alias._backend.create(target, path)
        alias._backend.close(handle)

    def intact(self, root):
        self.assertEqual(Path(extended(root / 'keep.txt', windows=True)).read_text(encoding='utf-8'), '保留文件')
        self.assertTrue(Path(extended(root / 'portable.json', windows=True)).is_file())

    def test_long_unicode_target_ordinary_alias_read_and_drop(self):
        root = self.make_root('300以上 中文 空格', long=True)
        self.assertGreater(path_chars(root), 300)
        view = alias.runtime_view(root)
        self.assertEqual(view, self.candidate(root))
        self.assertFalse(str(view).startswith('\\\\?\\'))
        self.assertEqual((view / 'keep.txt').read_text(encoding='utf-8'), '保留文件')
        self.assertEqual(alias._backend.readlink(view), str(root))
        self.assertEqual(alias.real_path(view / 'keep.txt'), root / 'keep.txt')
        self.assertEqual(alias.runtime_view(root), view)
        alias.drop_view(root)
        self.assertFalse(os.path.lexists(view))
        self.assertTrue(view.parent.is_dir())
        self.intact(root)
        print('long_target_chars =', path_chars(root), '; ordinary alias read: PASS', flush=True)

    def test_reuse_changed_target_and_ordinary_collision(self):
        view = alias.runtime_view(self.root)
        self.assertEqual(alias.runtime_view(self.root), view)
        os.rmdir(view)
        self.junction(self.other, view)
        longer = alias.runtime_view(self.root)
        self.assertEqual(longer, self.candidate(length=12))
        self.assertTrue(alias._matches(view, self.other))
        alias.drop_view(self.root)
        self.assertTrue(alias.is_junction(view))
        os.rmdir(view)
        view.mkdir()
        (view / 'mine').write_text('mine')
        self.assertEqual(alias.runtime_view(self.root), longer)
        alias.drop_view(self.root)
        self.assertEqual((view / 'mine').read_text(), 'mine')
        self.intact(self.root)
        self.intact(self.other)

    def test_drop_preserves_same_target_non_digest_and_empty_parent(self):
        view = alias.runtime_view(self.root)
        foreign = view.parent / ('deadbeef' if view.name != 'deadbeef' else 'abcdef01')
        self.junction(self.root, foreign)
        alias.drop_view(self.root)
        self.assertFalse(os.path.lexists(view))
        self.assertTrue(alias.is_junction(foreign))
        self.intact(self.root)

    def test_delete_replaced_directory_or_foreign_junction_is_refused(self):
        view = alias.runtime_view(self.root)
        os.rmdir(view)
        view.mkdir()  # Even an empty ordinary directory is not ours to drop.
        alias.drop_view(self.root)
        self.assertTrue(view.is_dir())
        view.rmdir()
        self.junction(self.other, view)
        alias.drop_view(self.root)
        self.assertTrue(alias._matches(view, self.other))
        self.intact(self.root)
        self.intact(self.other)

    def test_exclusive_delete_handle_blocks_replacement_until_close(self):
        view = alias.runtime_view(self.root)
        api = alias._win_api()
        handle = api.open(view, alias._DELETE | alias._READ_ATTRIBUTES, share=0)
        try:
            with self.assertRaises(OSError):
                os.rmdir(view)
            self.assertTrue(alias._backend._delete_checked(handle, self.root))
        finally:
            api.CloseHandle(handle)
        self.assertFalse(os.path.lexists(view))
        self.intact(self.root)

    def test_same_target_case_and_short_name_identity(self):
        # The junction name is computed from the normal root; only its stored
        # target uses alternate spelling, as drop only visits that root's names.
        view = self.candidate()
        self.junction(Path(str(self.root).upper()), view)
        self.assertEqual(alias.runtime_view(self.root), view)
        alias.drop_view(self.root)
        getshort = ctypes.WinDLL('kernel32', use_last_error=True).GetShortPathNameW
        getshort.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
        getshort.restype = ctypes.c_uint32
        buffer = ctypes.create_unicode_buffer(32768)
        count = getshort(extended(self.root, windows=True), buffer, len(buffer))
        self.assertGreater(count, 0)
        short = Path(plain(buffer.value, windows=True))
        if alias._normal(short) != alias._normal(self.root):
            self.junction(short, view)
            self.assertTrue(alias._matches(view, self.root))
            self.assertEqual(alias.runtime_view(self.root), view)
            alias.drop_view(self.root)
            self.assertFalse(os.path.lexists(view))
            # A root given in its 8.3 spelling is the same installation: one name to create, the same one to drop.
            self.assertEqual(alias.runtime_view(short), view)
            alias.drop_view(short)
            self.assertFalse(os.path.lexists(view))
            print('8.3 identity: PASS', flush=True)
        else:
            print('8.3 spelling unavailable on this volume; case comparison: PASS', flush=True)
        self.intact(self.root)

    def test_set_failure_rolls_back_native_placeholder_and_verification_failure(self):
        api = alias._win_api()
        original = api.DeviceIoControl
        def fail_set(handle, code, *args):
            if code == alias._SET_REPARSE:
                raise OSError('Injected SET failure')
            return original(handle, code, *args)
        with patch.object(api, 'DeviceIoControl', side_effect=fail_set):
            with self.assertRaises(alias.AliasUnavailable):
                alias.runtime_view(self.root)
        for parent in self.parents:
            self.assertEqual(list(parent.iterdir()), [])
        with patch.object(alias._backend, 'stat', side_effect=OSError('Injected verification failure')):
            with self.assertRaises(alias.AliasUnavailable):
                alias.runtime_view(self.root)
        self.assertFalse(os.path.lexists(self.candidate()))
        self.intact(self.root)

    def test_create_refuses_nonempty_placeholder_before_setting_reparse_data(self):
        api = alias._win_api()
        view = self.candidate()
        view.parent.mkdir(parents=True)
        original = api.CreateDirectoryW
        def populate(path, security):
            result = original(path, security)
            if result:
                (Path(path) / 'user.txt').write_text('keep this directory')
            return result
        with patch.object(api, 'CreateDirectoryW', side_effect=populate), \
                patch.object(api, 'DeviceIoControl', wraps=api.DeviceIoControl) as write, \
                self.assertRaises(OSError) as raised:
            alias._backend.create(self.root, view)
        self.assertEqual(raised.exception.errno, errno.ENOTEMPTY)
        write.assert_not_called()
        self.assertFalse(alias.is_junction(view))
        self.assertEqual((view / 'user.txt').read_text(), 'keep this directory')
        self.intact(self.root)

    def test_redirected_parent_is_skipped_for_create_and_delete(self):
        parent = self.parents[0]
        self.junction(self.other, parent)
        view = alias.runtime_view(self.root)
        self.assertEqual(view.parent, self.parents[1])
        alias.drop_view(self.root)
        self.assertTrue(alias.is_junction(parent))
        self.intact(self.other)

    def test_held_parent_handle_blocks_rename_and_write_open(self):
        parent = self.parents[0]
        parent.mkdir(parents=True)
        api = alias._win_api()
        def write_open():
            handle = api.open(parent, alias._GENERIC_WRITE)
            api.CloseHandle(handle)
        write_open()  # This fixture permits writes before the guard.
        with alias._backend.parent(parent):
            with self.assertRaises(OSError):
                parent.rename(parent.with_name('moved-FV'))
            with self.assertRaises(OSError):
                write_open()
        write_open()

    def test_a_held_parent_for_writers_takes_renames_into_it_but_not_of_it(self):
        # A package import renames its staged files into folders it holds open;
        # Windows opens the target folder for write to do that.
        parent = self.parents[0] / 'pack'
        parent.mkdir(parents=True)
        staged = parent / 'file.importing'
        staged.write_text('one')
        with alias._backend.parent(parent):
            with self.assertRaises(OSError):
                staged.replace(parent / 'file')
        self.assertTrue(staged.exists())
        with alias._backend.parent(parent, writers=True):
            staged.replace(parent / 'file')
            with self.assertRaises(OSError):
                parent.rename(parent.with_name('moved'))
        self.assertEqual((parent / 'file').read_text(), 'one')
        parent.rename(parent.with_name('moved'))

    def test_the_package_guard_publishes_a_staged_file_into_a_pinned_folder(self):
        from freevideo_engine.monitoring import save
        from freevideo_engine.package_layout import DirectoryGuard
        folder = self.parents[0] / 'pack' / 'w'
        folder.mkdir(parents=True)
        with DirectoryGuard() as guard:
            guard.pin(folder.parent)
            guard.pin(folder)
            save(folder / 'import-verified.json', dict(package_id='x'))
            target = folder / 'a'
            with guard.parent(target, folder.parent) as check:
                (folder / 'a.importing').write_text('two')
                (folder / 'a.importing').replace(target)
                check()
            with self.assertRaises(OSError):
                folder.rename(folder.with_name('x'))
        self.assertEqual(target.read_text(), 'two')
        folder.rename(folder.with_name('x'))

    def test_two_native_processes_reuse_one_alias(self):
        code = '''import os, sys, time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from freevideo_engine import runtime_alias as a
barrier = Path(sys.argv[3])
api = a._win_api()
wait = api.WaitForSingleObject
coordinate = a._backend.coordinate
def waiting(*args):
    (barrier / (str(os.getpid()) + '.waiting')).write_text('waiting')
    return wait(*args)
@contextmanager
def held(root):
    with coordinate(root):
        (barrier / (str(os.getpid()) + '.held')).write_text('acquired')
        deadline = time.monotonic() + 20
        while not (barrier / 'release').exists():
            if time.monotonic() > deadline: raise TimeoutError('parent barrier')
            time.sleep(.01)
        yield
with patch.object(a._backend, 'locations', return_value=[Path(sys.argv[2])]), patch.object(a, 'ALIAS_ROOT_RESERVE', 259):
    with patch.object(api, 'WaitForSingleObject', waiting), patch.object(a._backend, 'coordinate', held):
        print('READY', flush=True)
        assert sys.stdin.readline().strip() == 'GO'
        print(a.runtime_view(sys.argv[1]), flush=True)
'''
        barrier = self.base / 'barrier'
        barrier.mkdir()
        env = dict(os.environ, FREEVIDEO_RUNTIME_ALIAS='1')
        jobs = [subprocess.Popen([sys.executable, '-X', 'utf8', '-B', '-c', code, str(self.root), str(self.parents[0]), str(barrier)],
                                 env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8')
                for _ in range(2)]
        pool = ThreadPoolExecutor(2)
        try:
            ready = [pool.submit(job.stdout.readline) for job in jobs]
            for message in ready:
                self.assertEqual(message.result(timeout=20).strip(), 'READY')
            for job in jobs:
                job.stdin.write('GO\n'); job.stdin.flush()
            deadline = time.monotonic() + 15
            while len(list(barrier.glob('*.waiting'))) != 2 or not list(barrier.glob('*.held')):
                self.assertLess(time.monotonic(), deadline, 'both native calls must reach the mutex barrier')
                time.sleep(.01)
            self.assertEqual(len(list(barrier.glob('*.held'))), 1, 'mutex must exclude the second process')
            (barrier / 'release').write_text('release')
            for job in jobs:
                output, errors = job.communicate(timeout=30)
                self.assertEqual(job.returncode, 0, errors)
                self.assertEqual(output.strip(), str(self.candidate()))
        finally:
            for job in jobs:
                if job.poll() is None:
                    job.kill()
                job.communicate()
            pool.shutdown(wait=True)
        self.assertEqual(list(self.parents[0].iterdir()), [self.candidate()])
        alias.drop_view(self.root)
        self.intact(self.root)

    def test_native_invalid_alias_inputs_retain_files_and_user_root_resolves(self):
        from freevideo_engine import version_cleanup as v, installation_cleanup as i, launcher_bridge as b, portable
        view = alias.runtime_view(self.root)
        victim = self.other / 'engine' / 'old' / 'precious'
        victim.parent.mkdir(parents=True)
        victim.write_bytes(b'owned')
        os.rmdir(view); self.junction(self.other, view)
        self.assertEqual(alias.real_path(view / 'engine'), view / 'engine')
        self.assertEqual(v.remove(view / 'engine' / 'old', view / 'engine', []), 0)
        self.assertEqual(i.scan(view / 'engine')['bytes'], 0)
        with self.assertRaises(alias.AliasUnavailable): portable.listing(view / 'engine')
        with self.assertRaises(OSError): b.create(view / 'engine')
        self.assertEqual(victim.read_bytes(), b'owned')
        os.rmdir(view); view.mkdir()
        own = view / 'engine' / 'old' / 'precious'; own.parent.mkdir(parents=True); own.write_bytes(b'owned')
        self.assertEqual(v.remove(own.parent, view / 'engine', []), 0)
        with self.assertRaises(OSError): b.create(view / 'engine')
        self.assertEqual(own.read_bytes(), b'owned')
        user = self.base / 'user-root'; self.junction(self.root, user)
        self.assertEqual(portable.listing(user), portable.listing(self.root))
        self.assertEqual(i.scan(user)['root'], plain(self.root))
        self.intact(self.root); self.intact(self.other)


if __name__ == '__main__':
    unittest.main()
