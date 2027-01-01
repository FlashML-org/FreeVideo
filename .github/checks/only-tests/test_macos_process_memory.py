import ctypes
import errno
import mmap
import os
import sys
import unittest
from unittest.mock import Mock, patch

import psutil
from freevideo_engine.macos_process_memory import ProcessMemory
from freevideo_engine.macos_memory import ResourceUsage, process_footprint


class MacProcessMemoryTests(unittest.TestCase):
    def process(self, pid, rss, **options):
        return Mock(pid=pid, **{'memory_info.return_value': Mock(rss=rss),
            'children.return_value': [], 'is_running.return_value': True,
            'status.return_value': psutil.STATUS_RUNNING, **options})

    def sample(self, processes, available=1000):
        root = self.process(1, 100, **{'children.return_value': processes})
        observer = ProcessMemory()
        with patch.object(psutil, 'Process', return_value=root), \
                patch('freevideo_engine.macos_process_memory.process_footprint', side_effect=lambda pid: pid * 1000), \
                patch('freevideo_engine.macos_process_memory.memory_status',
                      return_value=dict(available_bytes=available, total_bytes=2000)):
            row = observer.sample(1)
        return row, observer.result()

    def test_kernel_charge_is_counted_once_per_pid_without_adding_rss_or_gpu(self):
        child = self.process(2, 300)
        row, result = self.sample([child, child])
        self.assertEqual(row['rss_bytes'], 400)
        self.assertEqual(row['guard_bytes'], 3000)
        self.assertEqual(row['phys_footprint_bytes'], 3000)
        self.assertEqual(row['guard_metric'], 'phys_footprint')
        self.assertEqual(result['process_tree_peak_rss_bytes'], 400)
        self.assertEqual(result['process_tree_peak_guard_bytes'], 3000)
        self.assertEqual(row['processes'], 2)
        self.assertIsNone(row['pss_bytes'])
        self.assertIsNone(row['system_commit_available_bytes'])
        self.assertEqual(row['inference_available_bytes'], 1000)
        self.assertTrue(result['process_tree_guard_complete'])
        self.assertNotIn('ram_within_budget', result)

    def test_unreadable_live_child_invalidates_guard_but_retains_system_sample(self):
        child = self.process(2, 300)
        child.memory_info.side_effect = psutil.AccessDenied(2)
        row, result = self.sample([child])
        self.assertIsNone(row['guard_bytes'])
        self.assertEqual(row['rss_bytes'], 100)
        self.assertEqual(row['unreadable_memory_pids'], [2])
        self.assertEqual(row['system_available_bytes'], 1000)
        self.assertFalse(result['process_tree_guard_complete'])

    def test_exited_reused_and_zombie_children_own_no_sampled_memory(self):
        exited = self.process(2, 300)
        exited.memory_info.side_effect = psutil.NoSuchProcess(2)
        reused = self.process(3, 500, **{'is_running.return_value': False})
        zombie = self.process(4, 700, **{'status.return_value': psutil.STATUS_ZOMBIE})
        row, _ = self.sample([exited, reused, zombie])
        self.assertEqual(row['guard_bytes'], 1000)
        self.assertEqual(row['processes'], 1)

    def test_descendant_enumeration_failure_is_not_a_complete_tree(self):
        root = self.process(1, 100)
        root.children.side_effect = psutil.AccessDenied(1)
        with patch.object(psutil, 'Process', return_value=root), \
                patch('freevideo_engine.macos_process_memory.process_footprint', return_value=1000), \
                patch('freevideo_engine.macos_process_memory.memory_status',
                      return_value=dict(available_bytes=1000)):
            row = ProcessMemory().sample(1)
        self.assertIsNone(row['guard_bytes'])
        self.assertEqual(row['unreadable_memory_pids'], [1])

    def test_missing_kernel_charge_does_not_fall_back_to_small_rss(self):
        root = self.process(1, 100)
        with patch.object(psutil, 'Process', return_value=root), \
                patch('freevideo_engine.macos_process_memory.process_footprint', side_effect=PermissionError(errno.EPERM, 'denied')), \
                patch('freevideo_engine.macos_process_memory.memory_status', return_value=dict(available_bytes=1000)):
            observer = ProcessMemory()
            row = observer.sample(1)
        self.assertIsNone(row['guard_bytes'])
        self.assertEqual(row['rss_bytes'], 100)
        self.assertEqual(row['unreadable_memory_pids'], [1])
        self.assertFalse(observer.result()['process_tree_guard_complete'])

    def test_exit_during_native_query_is_not_a_live_unreadable_process(self):
        root = self.process(1, 100)
        with patch.object(psutil, 'Process', return_value=root), \
                patch('freevideo_engine.macos_process_memory.process_footprint', side_effect=ProcessLookupError(errno.ESRCH, 'exited')), \
                patch('freevideo_engine.macos_process_memory.memory_status', return_value=dict(available_bytes=1000)):
            row = ProcessMemory().sample(1)
        self.assertEqual(row['guard_bytes'], 0)
        self.assertEqual(row['processes'], 0)
        self.assertEqual(row['unreadable_memory_pids'], [])

    def test_manual_limit_uses_footprint_and_automatic_mode_keeps_system_headroom(self):
        from freevideo_engine.system import inference_pressure
        row, _ = self.sample([self.process(2, 300)], available=1000)
        manual = inference_pressure(row, 2000, 100, budget_is_estimate=False)
        self.assertEqual(manual['working_bytes'], 3000)
        self.assertIn('working_memory_budget', manual['enforced_reasons'])
        automatic = inference_pressure(row, 2000, 100, budget_is_estimate=True)
        self.assertEqual(automatic['enforced_reasons'], [])

    def test_zero_headroom_cannot_disappear_in_later_samples(self):
        observer = ProcessMemory()
        with patch.object(psutil, 'Process', side_effect=psutil.NoSuchProcess(1)), \
                patch('freevideo_engine.macos_process_memory.memory_status',
                      side_effect=[dict(available_bytes=0), dict(available_bytes=1000)]):
            self.assertEqual(observer.sample(1)['guard_bytes'], 0)
            observer.sample(1)
        self.assertEqual(observer.result()['system_min_available_bytes'], 0)

    def test_dispatch_is_mac_only(self):
        from freevideo_engine.ram import ProcessMemory as SharedMemory
        with patch('sys.platform', 'darwin'), patch('freevideo_engine.ram.windows', return_value=False):
            self.assertIsInstance(SharedMemory().macos, ProcessMemory)
        with patch('sys.platform', 'linux'), patch('freevideo_engine.ram.windows', return_value=False), \
                patch('freevideo_engine.macos_process_memory.ProcessMemory') as native:
            self.assertIsNone(SharedMemory().macos)
            native.assert_not_called()


class NativeFootprintTests(unittest.TestCase):
    def test_stable_abi_and_error_translation(self):
        self.assertEqual(ctypes.sizeof(ResourceUsage), 96)
        self.assertEqual(ResourceUsage.phys_footprint.offset, 72)
        def read(pid, flavor, destination):
            self.assertEqual((pid, flavor), (123, 0))
            ctypes.cast(destination, ctypes.POINTER(ResourceUsage)).contents.phys_footprint = 54321
            return 0
        with patch('freevideo_engine.macos_memory._process_library', return_value=Mock(proc_pid_rusage=read)):
            self.assertEqual(process_footprint(123), 54321)
        with patch('freevideo_engine.macos_memory._process_library') as library:
            library.return_value.proc_pid_rusage.return_value = -1
            for code, kind in ((errno.EPERM, PermissionError), (errno.ESRCH, ProcessLookupError)):
                with patch('ctypes.get_errno', return_value=code), self.assertRaises(kind):
                    process_footprint(123)
        for pid in (0, -1, True, '1'):
            with self.assertRaises(ValueError):
                process_footprint(pid)

    @unittest.skipUnless(sys.platform == 'darwin', 'Native Mac process accounting')
    def test_native_counter_observes_owned_memory_without_gpu_imports(self):
        before = process_footprint(os.getpid())
        self.assertGreater(before, 0)
        # A malloc allocation can reuse already charged arenas after earlier
        # tensor tests. Fresh private pages establish a new owned charge.
        with mmap.mmap(-1, 32 * 2**20, flags=mmap.MAP_PRIVATE | mmap.MAP_ANON) as owned:
            for offset in range(0, len(owned), mmap.PAGESIZE):
                owned[offset] = ord('q')
            after = process_footprint(os.getpid())
            self.assertGreaterEqual(after - before, 16 * 2**20)
            observer = ProcessMemory()
            sample = observer.sample(os.getpid())
            self.assertEqual(sample['guard_metric'], 'phys_footprint')
            self.assertGreater(sample['guard_bytes'], 0)
            self.assertGreater(sample['rss_bytes'], 0)
            self.assertEqual(owned[0], ord('q'))


if __name__ == '__main__':
    unittest.main()
