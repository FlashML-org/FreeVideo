"""A pack task whose lease another task holds waits for it instead of failing (#1478), and a lease file Windows
refuses to open mends itself (read-only) or counts as busy (open in another program)."""
import errno
import os
from pathlib import Path
import stat
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from freevideo_engine import locking
from freevideo_engine.image_gen import image_pack as pack
from freevideo_engine.locking import runtime_lock


def wait_for(predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(.01)
    raise AssertionError('timed out')


class PackLeaseWaitTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='fv-pack-wait-'))
        self.addCleanup(__import__('shutil').rmtree, self.root, True)
        self.lease = pack.base(self.root) / 'pack.lock'
        self.lease.parent.mkdir(parents=True, exist_ok=True)
        poll = patch.object(pack, 'SETUP_POLL_SECONDS', .05)
        poll.start()
        self.addCleanup(poll.stop)

    def finish(self, installer):
        wait_for(lambda: not installer.busy, 20)
        return installer.state()

    def test_a_check_waits_for_the_task_that_holds_the_pack_and_then_runs(self):
        installer = pack.Installer(self.root)
        seen = []
        with runtime_lock(self.lease, inherit=False):
            installer.start('verify')
            wait_for(lambda: installer.state()['state'] == 'paused_for_generation')
            seen.append(installer.state())
            time.sleep(.3)
            self.assertTrue(installer.busy)
        value = self.finish(installer)
        self.assertEqual((seen[0]['reason'], seen[0]['waiting_for']), ('busy_setup', 'pack'))
        # It ran once the pack was free: the empty pack is an answer (needs repair), not "busy".
        self.assertEqual(value['state'], 'failed')
        self.assertNotEqual(value['reason'], 'busy')

    def test_a_cancel_ends_the_wait_at_once(self):
        installer = pack.Installer(self.root)
        with runtime_lock(self.lease, inherit=False):
            installer.start('verify')
            wait_for(lambda: installer.state()['state'] == 'paused_for_generation')
            began = time.monotonic()
            installer.cancel()
            value = self.finish(installer)
        self.assertEqual(value['state'], 'cancelled')
        self.assertLess(time.monotonic() - began, 2)

    def test_the_wait_has_a_limit_and_then_says_busy(self):
        installer = pack.Installer(self.root)
        with patch.object(pack, 'SETUP_WAIT_SECONDS', .4), runtime_lock(self.lease, inherit=False):
            installer.start('verify')
            value = self.finish(installer)
        self.assertEqual((value['state'], value['reason']), ('failed', 'busy'))

    def test_a_setup_holder_is_named_and_the_check_goes_on_after_it(self):
        engine = self.root / 'engine'
        engine.mkdir()
        installer = pack.Installer(self.root, engine_root=engine)
        # Nothing is downloaded: the transfer after the wait is refused at once.
        with patch.object(pack.network, 'download', side_effect=InterruptedError('cancelled')) as download:
            with runtime_lock(engine / 'setup.lock', inherit=False):
                installer.start()
                wait_for(lambda: installer.state()['state'] == 'paused_for_generation')
                self.assertEqual(installer.state()['waiting_for'], 'setup')
            value = self.finish(installer)
        self.assertIsNone(value.get('waiting_for'))
        self.assertNotEqual(value.get('reason'), 'busy_setup')

    def test_a_running_video_is_answered_at_once_not_waited_for(self):
        engine = self.root / 'engine'
        engine.mkdir()
        installer = pack.Installer(self.root, engine_root=engine)
        with runtime_lock(engine / 'engine.lock', inherit=False):
            installer.start('repair')
            value = self.finish(installer)
        self.assertEqual((value['state'], value['reason']), ('failed', 'busy_engine'))

    def test_a_direct_call_still_ends_in_busy_after_the_short_wait(self):
        with runtime_lock(self.lease, inherit=False):
            began = time.monotonic()
            with self.assertRaises(BlockingIOError):
                pack.verify(self.root)
        self.assertLess(time.monotonic() - began, pack.LEASE_WAIT_SECONDS + 2)

    def test_a_task_in_another_thread_does_not_borrow_the_waiter(self):
        installer = pack.Installer(self.root)
        errors = []
        with runtime_lock(self.lease, inherit=False):
            installer.start('verify')
            wait_for(lambda: installer.state()['state'] == 'paused_for_generation')

            def direct():
                try:
                    pack.verify(self.root)
                except BlockingIOError as error:
                    errors.append(error)
            other = threading.Thread(target=direct)
            other.start()
            other.join(pack.LEASE_WAIT_SECONDS + 3)
            installer.cancel()
        self.finish(installer)
        self.assertEqual(len(errors), 1)


class LeaseFileOpenTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix='fv-lease-open-'))
        self.addCleanup(__import__('shutil').rmtree, self.folder, True)
        self.path = self.folder / 'pack.lock'

    def test_elsewhere_the_open_is_unchanged(self):
        with patch.object(locking, 'windows', return_value=False), \
                patch.object(Path, 'open', side_effect=PermissionError(errno.EACCES, 'denied')):
            with self.assertRaises(PermissionError):
                locking.open_lease_file(self.path)

    def test_windows_file_open_in_another_program_is_busy(self):
        refused = PermissionError(errno.EACCES, 'The process cannot access the file')
        with patch.object(locking, 'windows', return_value=True), patch.object(Path, 'open', side_effect=refused), \
                patch.object(locking, 'windows_open_error', return_value=32):
            with self.assertRaises(BlockingIOError) as caught:
                locking.open_lease_file(self.path)
        self.assertEqual(Path(caught.exception.busy_lock_path), self.path)

    @unittest.skipIf(os.name != 'posix' or os.geteuid() == 0, 'needs a non-root POSIX user to be refused')
    def test_windows_read_only_file_gets_write_permission_back(self):
        self.path.write_bytes(b'\0')
        self.path.chmod(stat.S_IREAD)
        with patch.object(locking, 'windows', return_value=True):
            with locking.open_lease_file(self.path) as stream:
                self.assertTrue(stream.writable())
        self.assertTrue(self.path.stat().st_mode & stat.S_IWRITE)

    def test_windows_refusal_of_a_writable_file_is_raised(self):
        self.path.write_bytes(b'\0')
        with patch.object(locking, 'windows', return_value=True), \
                patch.object(Path, 'open', side_effect=PermissionError(errno.EACCES, 'denied')), \
                patch.object(locking, 'windows_open_error', return_value=5):
            with self.assertRaises(PermissionError):
                locking.open_lease_file(self.path)

    def test_a_waiting_lock_also_waits_for_a_file_open_in_another_program(self):
        calls = []

        def opened(path, shared=False):
            calls.append(path)
            if len(calls) < 3:
                busy = BlockingIOError('busy')
                busy.busy_lock_path = path
                raise busy
            return open(path, 'a+b')
        with patch.object(locking, 'open_lease_file', side_effect=opened):
            with runtime_lock(self.path, inherit=False, wait_seconds=2):
                pass
        self.assertEqual(len(calls), 3)
        with patch.object(locking, 'open_lease_file', side_effect=BlockingIOError('busy')):
            with self.assertRaises(BlockingIOError):
                with runtime_lock(self.path, inherit=False):
                    pass

    @unittest.skipUnless(os.name == 'nt', 'real Windows sharing')
    def test_real_windows_file_open_without_sharing_is_busy(self):
        import ctypes
        self.path.write_bytes(b'\0')
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.CreateFileW.restype = ctypes.c_void_p
        handle = kernel32.CreateFileW(str(self.path), 0x80000000, 0, None, 3, 0x80, None)
        self.addCleanup(kernel32.CloseHandle, ctypes.c_void_p(handle))
        with self.assertRaises(BlockingIOError):
            locking.open_lease_file(self.path)


if __name__ == '__main__':
    unittest.main()
