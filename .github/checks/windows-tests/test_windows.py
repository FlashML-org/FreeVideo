"""Portable policy checks plus real Win32 lifecycle tests on Windows CI."""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import zipfile

from freevideo_engine import bootstrap, diagnostics, processes, win32
from freevideo_engine.environments import role_pythons
from freevideo_engine.hardware import Hardware, GiB
from freevideo_engine.locking import runtime_lock, LOCK_ENV
from freevideo_engine.monitoring import save
from freevideo_engine.policy import choose
from freevideo_engine.system import memory_complete, memory_peak
from tests.test_policy import hardware


SOURCE = Path(__file__).resolve().parents[1]


def fixture(directory):
    path = directory / 'hardware.json'
    snapshot = {'hardware': dict(hardware(vram=32).to_dict(), system='Windows'),
                'machine': 'AMD64', 'selected_gpu': {'driver_version': '590.0', 'uuid': 'GPU-fixture'},
                'compiler': None, 'git': None, 'cpu_threads': 8}
    save(path, snapshot)
    return path


class WindowsPolicyTests(unittest.TestCase):
    def test_launcher_opens_large_without_extending_beyond_the_work_area(self):
        from freevideo_engine import windows_ux
        for width, height in ((1920, 1040), (2560, 1400), (1366, 728), (640, 480)):
            with patch.object(windows_ux, 'work_area', return_value=(0, 0, width, height)):
                size = windows_ux.window_size(None)
            self.assertLessEqual(size[0], width-40); self.assertLessEqual(size[1], height-60)
            self.assertGreaterEqual(size[0], width*.8)
            self.assertGreaterEqual(size[1], height*.8)

    def test_process_exit_signal_distinguishes_running_dead_and_unknown_and_closes_handles(self):
        for result, expected in ((0, True), (0x102, False), (0xffffffff, None), (0x80, None),
                                 (OSError('query failed'), None)):
            lib = Mock()
            lib.OpenProcess.return_value = 123
            if isinstance(result, OSError):
                lib.WaitForSingleObject.side_effect = result
            else:
                lib.WaitForSingleObject.return_value = result
            with self.subTest(result=result), patch.object(win32, 'kernel32', return_value=lib):
                self.assertIs(win32.process_exited(456), expected)
            lib.OpenProcess.assert_called_once_with(0x100000, False, 456)
            lib.WaitForSingleObject.assert_called_once_with(123, 0)
            lib.CloseHandle.assert_called_once_with(123)
            lib.GetExitCodeProcess.assert_not_called()

    def test_process_query_permission_failure_is_not_proof_of_exit(self):
        with patch.object(win32, 'kernel32') as native:
            for pid in (0, -1, 2**32, True, 'unknown'):
                self.assertIsNone(win32.process_exited(pid))
            native.assert_not_called()
        for error, expected in ((87, True), (5, None), (6, None)):
            lib = Mock()
            lib.OpenProcess.return_value = 0
            with self.subTest(error=error), patch.object(win32, 'kernel32', return_value=lib), \
                 patch.object(win32.C, 'get_last_error', return_value=error, create=True):
                self.assertIs(win32.process_exited(456), expected)
            lib.WaitForSingleObject.assert_not_called()
            lib.CloseHandle.assert_not_called()

    def test_preflight_from_zero_plans_one_environment_and_no_git(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            args = argparse.Namespace(root=root / 'new install 中文', hardware_json=fixture(root),
                gpu=None, vram_gib=None, ram_gib=None, models=None, encoder_models=None, cache=None)
            with patch.object(bootstrap.shutil, 'disk_usage', return_value=shutil._ntuple_diskusage(2**42, 0, 2**42)):
                result = bootstrap.plan(args)
                # A version that names no package of the model code gets it from a checkout, for which Git is needed.
                with patch.object(bootstrap.model_code, 'package', return_value=None):
                    self.assertIn('MinGit', bootstrap.plan(args)['git_install'])
            self.assertFalse(args.root.exists())
            self.assertEqual(result['errors'], [])
            self.assertEqual(result['environment_count'], 1)
            self.assertIsNone(result['build'])
            self.assertTrue(result['git_install'].startswith('Not needed'), result['git_install'])
            self.assertIn('triton-windows', result['dependencies']['unified']['missing'])
            self.assertNotIn('triton', result['dependencies']['unified']['missing'])
            pythons = role_pythons(args.root, 'unified', 'Windows')
            self.assertEqual(pythons['engine'], pythons['encoder'])
            self.assertEqual(pythons['engine'].parts[-2:], ('Scripts', 'python.exe'))
            # Installing on a small GPU must not reject a 768p estimate before
            # the new bounded generation path has had a chance to execute.
            args.vram_gib = 6.1
            with patch.object(bootstrap.shutil, 'disk_usage', return_value=shutil._ntuple_diskusage(2**42, 0, 2**42)):
                limited = bootstrap.plan(args)
            self.assertEqual(limited['errors'], [])
            self.assertIsNone(limited['policy_estimate'])
            self.assertAlmostEqual(limited['installation_resources']['gpu_budget_bytes'] / GiB, 5.85)

    def test_windows_leaves_headroom_beyond_live_desktop_usage(self):
        item = Hardware.from_dict(dict(hardware(free=9, available=20).to_dict(), system='Windows'))
        policy = choose(item, available_backends={'sage2'})
        # Windows reserves 0.25 GiB beyond measured live availability.
        self.assertEqual(policy.gpu_budget_bytes, int(8.75 * GiB))
        self.assertLessEqual(policy.ram_budget_bytes, 18 * GiB)
        self.assertEqual(policy.ram_system_reserve_bytes, 2 * GiB)

    def status(self, physical, commit, total=64 * GiB):
        """Mirror the GlobalMemoryStatusEx contract, including total_bytes."""
        return dict(total_bytes=int(total), available_bytes=int(min(physical, commit)),
                    physical_available_bytes=int(physical), commit_available_bytes=int(commit))

    def test_private_commit_and_working_set_never_masquerade_as_pss(self):
        monitor = win32.ProcessMemory()
        rows = {1: dict(rss_bytes=10, private_commit_bytes=90, private_working_set_bytes=7,
                        start_tick=10, read_bytes=5, write_bytes=0, io_complete=True),
                2: dict(rss_bytes=30, private_commit_bytes=80, private_working_set_bytes=13,
                        start_tick=20, read_bytes=8, write_bytes=0, io_complete=True)}
        memory = self.status(200, 100)
        with patch.object(win32, 'processes', return_value={1: 0, 2: 1}), \
             patch.object(win32, 'process_memory', side_effect=lambda pid, **kw: rows[pid]), \
             patch.object(win32, 'memory_status', return_value=memory):
            row = monitor.sample(1)
        self.assertIsNone(row['pss_bytes'])
        self.assertEqual(row['rss_bytes'], 40)
        self.assertEqual(row['private_commit_bytes'], 170)
        # Both are reported, but neither one ever sets the RAM guard.
        self.assertEqual(row['private_working_set_bytes'], 20)
        self.assertEqual(row['guard_bytes'], 20)
        self.assertEqual(row['guard_metric'], 'tree private working set')
        self.assertTrue(memory_complete(monitor.result()))
        self.assertEqual(memory_peak(monitor.result()), 20)
        self.assertEqual(monitor.result()['process_tree_peak_private_commit_bytes'], 170)
        self.assertEqual(monitor.result()['process_tree_peak_rss_bytes'], 40)
        self.assertFalse(monitor.result()['process_tree_pss_complete'])
        self.assertEqual(monitor.result()['system_min_commit_available_bytes'], 100)

    def test_nonresident_gpu_commit_does_not_consume_the_ram_budget(self):
        """Regression: a 12 GiB GPU pushed private commit to 16.44 GiB against a
        14.49 GiB RAM budget while the working set stayed at 0.83 GiB and 16.30
        GiB of physical RAM remained free, failing every generate request."""
        monitor = win32.ProcessMemory()
        rows = {1: dict(rss_bytes=int(.83 * GiB), private_commit_bytes=int(16.44 * GiB),
                        private_working_set_bytes=int(.79 * GiB),
                        start_tick=10, read_bytes=0, write_bytes=0, io_complete=True)}
        memory = self.status(16.3 * GiB, 26.9 * GiB)
        with patch.object(win32, 'processes', return_value={1: 0}), \
             patch.object(win32, 'process_memory', side_effect=lambda pid, **kw: rows[pid]), \
             patch.object(win32, 'memory_status', return_value=memory):
            row = monitor.sample(1)
        budget = int(14.49 * GiB)
        self.assertLess(row['guard_bytes'], budget)
        self.assertGreater(row['private_commit_bytes'], budget)
        self.assertGreater(row['system_available_bytes'], 2 * GiB)

    def test_resident_mapped_model_file_does_not_consume_the_ram_budget(self):
        """Regression: faulting in the 14.61 GiB encoder took the working set to
        16.35 GiB against a 16.11 GiB budget. Clean mapped pages are reclaimable
        and grew with free RAM, so the working set tracked availability rather
        than demand and the encoder never fit any budget."""
        monitor = win32.ProcessMemory()
        rows = {1: dict(rss_bytes=int(16.35 * GiB), private_commit_bytes=int(26.78 * GiB),
                        private_working_set_bytes=int(2.1 * GiB),
                        start_tick=10, read_bytes=0, write_bytes=0, io_complete=True)}
        memory = self.status(2.83 * GiB, 17.01 * GiB)
        with patch.object(win32, 'processes', return_value={1: 0}), \
             patch.object(win32, 'process_memory', side_effect=lambda pid, **kw: rows[pid]), \
             patch.object(win32, 'memory_status', return_value=memory):
            row = monitor.sample(1)
        budget = int(16.11 * GiB)
        self.assertLess(row['guard_bytes'], budget)
        self.assertGreater(row['rss_bytes'], budget)
        self.assertGreater(row['private_commit_bytes'], budget)
        # The 14.25 GiB of resident non-private pages are clean mapped weight
        # pages. Crediting them keeps the request clear of the 2 GiB floor that
        # raw availability would have tripped.
        self.assertEqual(row['reclaimable_mapped_bytes'], int(16.35 * GiB) - int(2.1 * GiB))
        self.assertGreater(row['effective_available_bytes'], 16 * GiB)
        self.assertLess(row['system_available_bytes'], 3 * GiB)

    def test_recycled_parent_pid_excludes_old_branches_before_memory_queries_and_allows_timeout(self):
        from freevideo_engine import testing
        # PID 1 was just reused. Its apparent child 3 belongs to the previous
        # owner; even 3's newer descendants must not enter the current tree.
        # PID 6 predates its immediate parent, but not the request root.
        parents = {1: 0, 2: 1, 3: 1, 4: 3, 5: 2, 6: 2, 7: 6, 8: 2}
        started = {1: 100, 2: 110, 3: 10, 4: 120, 5: 120, 6: 105, 7: 125, 8: 110}
        lib, api = Mock(), Mock()
        lib.OpenProcess.side_effect = lambda access, inherit, pid: pid
        lib.WaitForSingleObject.return_value = 0x102
        def times(handle, creation, *unused):
            creation._obj.value = started[handle]
            return True
        def counters(handle, value, size):
            if handle in (3, 4, 6, 7):
                raise PermissionError('unrelated system process')
            value._obj.working_set = 100
            value._obj.private_usage = 90
            return True
        lib.GetProcessTimes.side_effect = times
        def exit_code(handle, value):
            value._obj.value = 259
            return True
        lib.GetExitCodeProcess.side_effect = exit_code
        api.GetProcessMemoryInfo.side_effect = counters
        monitor = win32.ProcessMemory()
        with patch.object(win32, 'kernel32', return_value=lib), \
             patch.object(win32, 'psapi', return_value=api), \
             patch.object(win32, 'private_working_set', return_value=80), \
             patch.object(win32, 'processes', return_value=parents), \
             patch.object(win32, 'memory_status', return_value=self.status(1000, 1000)):
            row = monitor.sample(1)
            self.assertEqual(row['processes'], 4)
            self.assertEqual(row['guard_bytes'], 320)
            self.assertEqual(row['rss_bytes'], 400)
            self.assertTrue(memory_complete(monitor.result()))
            self.assertEqual([item['pid'] for item in row['excluded_processes']], [3, 6])
            self.assertEqual([call.args[0] for call in api.GetProcessMemoryInfo.call_args_list], [1, 2, 5, 8])
            self.assertEqual(lib.CloseHandle.call_count, 6)
            self.assertTrue(all(call.args[0] == 0x101000 for call in lib.OpenProcess.call_args_list))
            # Exercise the actual guard ordering: a stale branch cannot change
            # this CPU-only request's timeout into ram_monitor_failed.
            worker = Mock(pid=1, returncode=-1)
            worker.poll.return_value = None
            with tempfile.TemporaryDirectory() as directory, \
                 patch.object(testing, 'ProcessMemory', return_value=monitor), \
                 patch.object(testing.processes, 'popen', return_value=worker), \
                 patch.object(testing, 'stop_tree') as stop:
                result = testing.run_process(['cpu-fixture'], Path(directory), {}, '0',
                    timeout=0, minimum_ram=0, sample_gpu=False)
                self.assertEqual(result['status'], 'timeout', result)
                stop.assert_called_once_with(worker)
                self.assertEqual(json.loads((Path(directory)/'ram.jsonl').read_text())['guard_bytes'], 320)
            # The real intermediate exits during sampling but its descendants
            # are still live. Keep its creation time when validating their PIDs.
            lib.WaitForSingleObject.side_effect = lambda handle, timeout: 0 if handle == 2 else 0x102
            row = win32.ProcessMemory().sample(1)
            self.assertEqual(row['processes'], 3)
            self.assertEqual(row['guard_bytes'], 240)
            self.assertEqual([item['pid'] for item in row['excluded_processes']], [3, 6])

    def test_memory_query_exit_race_uses_the_same_handle_and_keeps_live_errors(self):
        for exit_signal, expected in ((0, None), (0x102, OSError), (0xffffffff, OSError)):
            lib, api = Mock(), Mock()
            lib.OpenProcess.return_value = 123
            lib.WaitForSingleObject.side_effect = [0x102, exit_signal]
            api.GetProcessMemoryInfo.side_effect = PermissionError('query raced with exit')
            with self.subTest(signal=exit_signal), patch.object(win32, 'kernel32', return_value=lib), \
                 patch.object(win32, 'psapi', return_value=api):
                if expected is None:
                    self.assertIsNone(win32.process_memory(456))
                else:
                    with self.assertRaisesRegex(expected, 'query raced with exit'):
                        win32.process_memory(456)
            self.assertEqual([call.args for call in lib.WaitForSingleObject.call_args_list], [(123, 0), (123, 0)])
            lib.CloseHandle.assert_called_once_with(123)

    def test_failed_open_only_ignores_a_confirmed_exit_even_if_pid_is_still_listed(self):
        for exited in (False, None, True):
            monitor = win32.ProcessMemory()
            with self.subTest(exited=exited), \
                 patch.object(win32, 'processes', return_value={1: 0}), \
                 patch.object(win32, 'process_memory', side_effect=PermissionError('denied')), \
                 patch.object(win32, 'process_exited', return_value=exited), \
                 patch.object(win32, 'memory_status', return_value=self.status(1, 1)):
                row = monitor.sample(1)
            self.assertEqual(memory_complete(monitor.result()), exited is True)
            if exited is True:
                self.assertEqual(row['guard_bytes'], 0)
                self.assertEqual(row['unreadable_memory_pids'], [])
            else:
                self.assertIsNone(row['guard_bytes'])
                self.assertEqual(row['reclaimable_mapped_bytes'], 0)
                self.assertEqual(monitor.result()['process_tree_memory_errors'], [dict(
                    pid=1, parent_pid=0, error='denied', winerror=None, exited=exited)])

    def test_inaccessible_descendant_is_excluded_and_its_children_still_count(self):
        """Regression: four descendants refused even SYNCHRONIZE and limited
        query (WinError 5) 38 s into a request; the incomplete sample aborted
        the generation although the worker itself was readable."""
        rows = {1: dict(rss_bytes=10, private_commit_bytes=20, private_working_set_bytes=7,
                        start_tick=100, read_bytes=0, write_bytes=0, io_complete=True),
                3: dict(rss_bytes=30, private_commit_bytes=40, private_working_set_bytes=13,
                        start_tick=120, read_bytes=0, write_bytes=0, io_complete=True)}
        calls = []
        def query(pid, parent_start_tick=None):
            calls.append((pid, parent_start_tick))
            if pid == 2:
                raise win32.InaccessibleProcess(5, 'Access is denied.', None, 5)
            return rows[pid]
        monitor = win32.ProcessMemory()
        with patch.object(win32, 'processes', return_value={1: 0, 2: 1, 3: 2}), \
             patch.object(win32, 'process_memory', side_effect=query), \
             patch.object(win32, 'process_names', return_value={2: 'WerFault.exe'}), \
             patch.object(win32, 'memory_status', return_value=self.status(1000, 1000)):
            row = monitor.sample(1)
        self.assertTrue(memory_complete(monitor.result()))
        self.assertEqual(row['guard_bytes'], 20)
        self.assertEqual(row['unreadable_memory_pids'], [])
        self.assertEqual([(item['pid'], item['exe'], item['reason']) for item in row['excluded_processes']],
                         [(2, 'WerFault.exe', 'inaccessible')])
        # Its child is validated against the nearest readable ancestor.
        self.assertEqual(calls, [(1, None), (2, 100), (3, 100)])

    def test_resident_worker_counts_only_this_requests_transfers(self):
        """Regression: per-request reports summed a resident worker's lifetime
        counters, e.g. 165 GB of "encoding" reads carried over from a 20 s request."""
        monitor = win32.ProcessMemory()
        resident = dict(rss_bytes=10, private_commit_bytes=20, private_working_set_bytes=7,
                        start_tick=monitor.started_tick - 10**9, read_bytes=165 * 10**9,
                        write_bytes=5 * 10**9, io_complete=True)
        child = dict(resident, start_tick=monitor.started_tick + 10**7, read_bytes=2 * 10**9, write_bytes=0)
        def sample(rows):
            with patch.object(win32, 'processes', return_value={1: 0, 2: 1}), \
                 patch.object(win32, 'process_memory', side_effect=lambda pid, parent_start_tick=None: rows[pid]), \
                 patch.object(win32, 'memory_status', return_value=self.status(1000, 1000)):
                monitor.sample(1)
        sample({1: resident, 2: child})
        self.assertEqual(monitor.result()['process_tree_disk_read_bytes'], 2 * 10**9)
        sample({1: dict(resident, read_bytes=166 * 10**9, write_bytes=5 * 10**9 + 7),
                2: dict(child, read_bytes=3 * 10**9)})
        result = monitor.result()
        self.assertEqual((result['process_tree_disk_read_bytes'], result['process_tree_disk_write_bytes']),
                         (4 * 10**9, 7))
        self.assertEqual(result['process_tree_io_version'], 4)

    def test_inaccessible_worker_root_keeps_the_sample_incomplete(self):
        monitor = win32.ProcessMemory()
        with patch.object(win32, 'processes', return_value={1: 0}), \
             patch.object(win32, 'process_memory', side_effect=win32.InaccessibleProcess(5, 'Access is denied.', None, 5)), \
             patch.object(win32, 'process_names', return_value={1: 'python.exe'}), \
             patch.object(win32, 'memory_status', return_value=self.status(1000, 1000)):
            row = monitor.sample(1)
        self.assertFalse(memory_complete(monitor.result()))
        self.assertIsNone(row['guard_bytes'])
        self.assertEqual([(item['pid'], item['exe']) for item in row['memory_read_errors']], [(1, 'python.exe')])

    def test_denied_synchronize_falls_back_to_limited_query_and_exit_code(self):
        for exit_code, exited in ((259, False), (0, True)):
            lib, api = Mock(), Mock()
            lib.OpenProcess.side_effect = [0, 77]
            def times(handle, creation, *unused):
                creation._obj.value = 150
                return True
            def code(handle, value):
                value._obj.value = exit_code
                return True
            lib.GetProcessTimes.side_effect = times
            lib.GetExitCodeProcess.side_effect = code
            lib.GetProcessIoCounters.return_value = True
            def counters(handle, value, size):
                value._obj.working_set = 100
                value._obj.private_usage = 90
                return True
            api.GetProcessMemoryInfo.side_effect = counters
            with self.subTest(exit_code=exit_code), patch.object(win32, 'kernel32', return_value=lib), \
                 patch.object(win32, 'psapi', return_value=api), \
                 patch.object(win32, 'private_working_set', return_value=80), \
                 patch.object(win32.C, 'get_last_error', return_value=5, create=True):
                row = win32.process_memory(456, parent_start_tick=100)
            self.assertEqual([call.args for call in lib.OpenProcess.call_args_list], [(0x101000, False, 456), (0x1000, False, 456)])
            lib.WaitForSingleObject.assert_not_called()
            if exited:
                self.assertEqual(row, {'start_tick': 150, 'exited': True})
            else:
                self.assertEqual((row['private_working_set_bytes'], row['rss_bytes']), (80, 100))
            lib.CloseHandle.assert_called_once_with(77)
        lib = Mock()
        lib.OpenProcess.return_value = 0
        with patch.object(win32, 'kernel32', return_value=lib), patch.object(win32.C, 'get_last_error', return_value=5, create=True):
            with self.assertRaises(win32.InaccessibleProcess):
                win32.process_memory(456)

    def test_setup_distinguishes_working_set_from_commit_exhaustion(self):
        row = dict(rss_bytes=6.6*GiB, private_commit_bytes=63.6*GiB,
                   guard_bytes=63.6*GiB, system_available_bytes=1.1*GiB,
                   system_physical_available_bytes=14.8*GiB,
                   system_commit_available_bytes=1.1*GiB)
        for verbose in (False, True):
            message = bootstrap.setup_memory_status(row, verbose)
            self.assertIn('RAM 6.6 GiB', message)
            self.assertIn('Commit 63.6 GiB', message)
            self.assertIn('Free RAM 14.8 GiB · Free Commit 1.1 GiB', message)
            from freevideo_engine.failure_details import redacted_launcher_error
            self.assertIn('Free RAM 14.8 GiB · Free Commit 1.1 GiB', redacted_launcher_error(message))
            self.assertNotIn('RAM 63.6', message)
            self.assertNotIn('PSS', message)

    def test_windows_zip_rejects_traversal_and_alternate_data_streams(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in ('../escape', 'safe:stream', 'C:/escape', r'..\escape'):
                with zipfile.ZipFile(root / 'asset.zip', 'w') as archive:
                    archive.writestr(name, 'bad')
                with self.subTest(name=name), self.assertRaises(ValueError):
                    bootstrap.unpack(root / 'asset.zip', root / 'extract')
                self.assertFalse((root / 'escape').exists())

    def test_powershell_log_encoding_is_readable_and_redacted(self):
        cleaned = diagnostics.Redactor().data('CUDA DLL error\nHF_TOKEN=private-value'.encode('utf-16'), '.log').decode('utf-8')
        self.assertIn('CUDA DLL error', cleaned)
        self.assertIn('<REDACTED>', cleaned)
        self.assertNotIn('private-value', cleaned)

    def test_windows_full_bench_refuses_linux_limit_before_gpu_work(self):
        from freevideo_engine import benchmark
        with patch.object(benchmark, 'windows', return_value=True), patch.object(benchmark, 'detect') as detect, \
             contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            benchmark.main(['--cache', '.', '--conditioning', 'unused', '--out', 'unused', '--mode', 'full', '--require-ram-limit'])
        detect.assert_not_called()


class UvFileArgumentTests(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.gettempdir()).resolve()
        self.uv = base / 'FreeVideo-engine' / 'tools' / ('uv.exe' if os.name == 'nt' else 'uv')
        self.folder = base / 'Comfy UI' / 'FreeVideo-engine' / 'launcher' / 'source' / 'constraints'
        self.python = base / 'Comfy UI' / 'FreeVideo-engine' / 'envs' / 'unified' / 'python.exe'

    def test_constraints_in_a_folder_with_spaces_are_named_from_that_folder(self):
        # uv splits `-c` values on spaces even inside one quoted argument; the
        # user's install stopped at unified-torch with "File not found: ...\Comfy".
        from freevideo_engine.environments import uv_file_arguments
        command = [self.uv, 'pip', 'install', '--python', self.python, 'torch==2.13.0',
                   '-c', self.folder / 'windows-unified.txt', '--build-constraint=' + str(self.folder / 'build.txt')]
        result, cwd = uv_file_arguments(command, cwd='/elsewhere')
        self.assertEqual(cwd, str(self.folder))
        self.assertEqual(result[:-3], [str(item) for item in command[:-3]])
        self.assertEqual(result[-3:], ['-c', 'windows-unified.txt', '--build-constraint=build.txt'])

    def test_other_commands_and_paths_without_spaces_are_unchanged(self):
        from freevideo_engine.environments import uv_file_arguments
        plain = Path(tempfile.gettempdir()).resolve() / 'FreeVideo' / 'constraints' / 'windows-unified.txt'
        for command in ([self.uv, 'pip', 'install', '--python', self.python, 'six', '-c', plain],
                        [self.uv, 'pip', 'install', '-r', self.folder / 'encoder-runtime.txt', '-e', self.folder.parent],
                        [self.uv, 'run', 'python', '-c', 'print("a b")'],
                        [self.python, '-c', 'print("a b")', '-c', self.folder / 'windows-unified.txt']):
            self.assertEqual(uv_file_arguments(command, cwd='/elsewhere'), ([str(item) for item in command], '/elsewhere'))


class ImageWorkerStdinTests(unittest.TestCase):
    def test_worker_still_serves_from_stdin_when_the_private_handle_fails(self):
        from freevideo_engine.image_gen import worker
        error = io.StringIO()
        with patch.object(worker.os, 'name', 'nt'), patch.object(sys, 'argv', ['worker', 'pack']), \
                patch.object(win32, 'private_stdin', side_effect=OSError(6, 'The handle is invalid')), \
                patch.object(worker, 'serve') as serve, contextlib.redirect_stderr(error):
            self.assertEqual(worker.main(), 0)
        self.assertIsNone(serve.call_args.kwargs['stream'])
        self.assertIn('private stdin unavailable', error.getvalue())


class SuspendedStartTests(unittest.TestCase):
    """A process made suspended that already holds threads of other programs is started all the same."""

    class Kernel:
        """The thread calls of kernel32 over a list of (thread, process, created); `created` None cannot be read."""
        def __init__(self, threads):
            self.threads, self.resumed, self.open, self.place = threads, [], 0, 0
            self.holds = {row[0]: 1 for row in threads}

        def CreateToolhelp32Snapshot(self, what, pid):
            self.open += 1
            return 1

        def Thread32First(self, snapshot, entry):
            self.place = 0
            return self.Thread32Next(snapshot, entry)

        def Thread32Next(self, snapshot, entry):
            if self.place >= len(self.threads):
                return 0
            entry._obj.tid, entry._obj.pid = self.threads[self.place][:2]
            self.place += 1
            return 1

        def OpenThread(self, rights, inherit, tid):
            created = {row[0]: row[2] for row in self.threads}[tid]
            if rights == 0x0800 and created is None:
                return 0
            self.open += 1
            return tid

        def GetThreadTimes(self, thread, created, *others):
            created._obj.value = {row[0]: row[2] for row in self.threads}[thread]
            return 1

        def ResumeThread(self, thread):
            self.resumed.append(thread)
            before = self.holds[thread]
            self.holds[thread] = max(0, before - 1)
            return before

        def SuspendThread(self, thread):
            self.holds[thread] += 1
            return self.holds[thread] - 1

        def CloseHandle(self, handle):
            self.open -= 1
            return 1

    def resume(self, threads):
        kernel = self.Kernel(threads)
        with patch.object(win32, 'kernel32', return_value=kernel):
            count, others = win32.resume_suspended(7)
        self.assertEqual((kernel.open, others), (0, 0))
        return count, kernel.resumed

    def test_the_only_thread_is_resumed(self):
        self.assertEqual(self.resume([(5, 3, 1), (11, 7, 100), (6, 3, 2)]), (1, [11]))

    def test_only_the_first_made_of_several_is_resumed(self):
        # Seen on a computer: five threads, four of them not ours.
        self.assertEqual(self.resume([(12, 7, 130), (13, 7, 120), (11, 7, 100), (2, 3, 1), (14, 7, 140), (15, 7, 150)]), (5, [11]))

    def test_one_clock_reading_for_all_means_the_first_listed(self):
        self.assertEqual(self.resume([(19, 7, 100), (12, 7, 100), (13, 7, 100)]), (3, [19]))

    def test_a_thread_that_cannot_be_read_does_not_stop_the_start(self):
        self.assertEqual(self.resume([(12, 7, None), (11, 7, 100), (13, 7, 120)]), (3, [11]))
        self.assertEqual(self.resume([(11, 7, None), (12, 7, None)]), (2, [11]))

    def test_no_thread_at_all_is_an_error(self):
        with self.assertRaisesRegex(OSError, 'No thread was found in the new process 7'):
            self.resume([(5, 3, 1)])

    def test_what_another_program_holds_stays_held(self):
        for holds in (2, 4):
            kernel = self.Kernel([(11, 7, 100)])
            kernel.holds[11] = holds
            with patch.object(win32, 'kernel32', return_value=kernel):
                self.assertEqual(win32.resume_suspended(7), (1, holds - 1))
            self.assertEqual((kernel.holds[11], kernel.resumed, kernel.open), (holds - 1, [11], 0))

    def test_held_threads_are_counted_and_left_as_they_were(self):
        kernel = self.Kernel([(11, 7, 100), (12, 7, 101), (13, 8, 102)])
        kernel.holds = {11: 2, 12: 0, 13: 1}
        with patch.object(win32, 'kernel32', return_value=kernel):
            self.assertEqual(win32.held_threads(7), (2, 1))
        self.assertEqual((kernel.holds, kernel.open), ({11: 2, 12: 0, 13: 1}, 0))

    def test_the_note_is_text_or_nothing(self):
        self.assertEqual(processes.start_note(Mock()), '')
        self.assertEqual(processes.start_note(None), '')
        self.assertEqual(processes.start_note(Mock(start_note='five threads')), 'five threads')


def put_threads_in(process, count):
    """What an overlay or security software does to a new process: `count` threads of its own, here never resumed."""
    import ctypes
    lib = ctypes.WinDLL('kernel32', use_last_error=True)
    lib.GetModuleHandleW.restype, lib.GetModuleHandleW.argtypes = ctypes.c_void_p, [ctypes.c_wchar_p]
    lib.GetProcAddress.restype, lib.GetProcAddress.argtypes = ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_char_p]
    lib.CreateRemoteThread.restype = ctypes.c_void_p
    lib.CreateRemoteThread.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p,
                                       ctypes.c_uint32, ctypes.c_void_p]
    lib.CloseHandle.argtypes = [ctypes.c_void_p]
    # ntdll is the one library a process that has not run yet holds, at the same address in every process.
    start = lib.GetProcAddress(lib.GetModuleHandleW('ntdll.dll'), b'RtlExitUserThread')
    for _ in range(count):
        thread = lib.CreateRemoteThread(int(process), None, 0, start, None, processes.CREATE_SUSPENDED, None)
        if not thread:
            raise ctypes.WinError(ctypes.get_last_error())
        lib.CloseHandle(thread)


def put_hold_on(process, call='NtSuspendProcess'):
    """Another program that holds a new process while it looks into it; it lets go with 'NtResumeProcess'."""
    import ctypes
    call = getattr(ctypes.WinDLL('ntdll'), call)
    call.argtypes = [ctypes.c_void_p]
    status = call(int(process))
    if status:
        raise OSError('%s: %#x' % (call.__name__, status & 0xffffffff))


@unittest.skipUnless(os.name == 'nt', 'Requires the real Windows kernel; Linux containers cannot validate this')
class WindowsNativeTests(unittest.TestCase):
    def test_frozen_launcher_starts_a_worker_that_holds_threads_of_another_program(self):
        assign = win32.Job.assign
        def assigned(job, handle):
            assign(job, handle)
            put_threads_in(handle, 4)
        with patch.object(sys, 'frozen', True, create=True), patch.object(win32.Job, 'assign', assigned):
            child = processes.popen([sys.executable, '-c', 'print("ran")'], env=self.env, stdout=subprocess.PIPE, text=True)
        try:
            self.assertIn('had 5 threads before it ran: another program put 4 in', processes.start_note(child))
            self.assertEqual(child.communicate(timeout=60)[0].strip(), 'ran')
            self.assertEqual(child.returncode, 0)
        finally:
            child.kill()
            child.wait(timeout=10)

    def test_frozen_launcher_leaves_a_worker_held_that_another_program_holds(self):
        from freevideo_engine import start_steps
        assign = win32.Job.assign

        def assigned(job, handle):
            assign(job, handle)
            put_hold_on(handle)
        with patch.object(sys, 'frozen', True, create=True), patch.object(win32.Job, 'assign', assigned):
            child = processes.popen([sys.executable, '-c', 'print("ran")'], env=self.env, stdout=subprocess.PIPE, text=True)
        try:
            self.assertIn('Another program held the new process', processes.start_note(child))
            with self.assertRaises(subprocess.TimeoutExpired):
                subprocess.Popen.wait(child, timeout=2)
            self.assertEqual(win32.held_threads(child.pid), (1, 1))
            self.assertIn('The whole process is suspended', start_steps.held(child))
            put_hold_on(child._handle, 'NtResumeProcess')
            self.assertEqual(child.communicate(timeout=60)[0].strip(), 'ran')
        finally:
            child.kill()
            child.wait(timeout=10)

    def test_the_job_tells_the_processor_time_of_all_it_holds(self):
        code = 'import time; end = time.process_time() + 1.5\nwhile time.process_time() < end: pass\nprint("spent", flush=True); time.sleep(60)'
        child = processes.popen([sys.executable, '-c', code], env=self.env, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), 'spent')
            spent, count = child.job.used()
            self.assertTrue(1.4 < spent < 30, spent)
            self.assertGreaterEqual(count, 1)
            time.sleep(1)
            before = child.job.progress()       # asleep now: nothing moves
            time.sleep(2)
            after = child.job.progress()
            self.assertEqual(before[2], after[2])
            self.assertLess(after[0] - before[0], .1)
            self.assertLess(after[1] - before[1], 256)
            self.assertGreater(before[1], 256)      # what Python fetched and read to start is in it
            self.assertGreater(before[2][0], 0)
        finally:
            child.kill()
            child.wait(timeout=10)
            child.stdout.close()

    def test_private_stdin_lets_numpy_load_while_a_thread_waits_for_the_next_request(self):
        # The image worker reads requests on a thread; with the read pending on
        # the standard-input pipe, importing numpy waited for the parent's next line.
        import queue
        import threading
        try:
            import numpy  # noqa: F401
        except ImportError:
            self.skipTest('numpy is not installed')
        code = ('import sys, threading, time; sys.path.insert(0, sys.argv[1]); '
                'from freevideo_engine.win32 import private_stdin; stream = private_stdin(); '
                'lines = []; reader = threading.Thread(target=lambda: lines.append(stream.readline()), daemon=True); '
                'reader.start(); time.sleep(.5); import numpy; print("imported", flush=True); '
                'reader.join(30); print("read " + lines[0].strip(), sys.stdin.read() == "", flush=True)')
        child = subprocess.Popen([sys.executable, '-c', code, str(SOURCE)], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8',
                                 env=dict(os.environ, PYTHONIOENCODING='utf-8'))
        lines = queue.Queue()
        threading.Thread(target=lambda: [lines.put(line) for line in child.stdout], daemon=True).start()
        try:
            self.assertEqual(lines.get(timeout=60), 'imported\n')
            child.stdin.write('中文 request\n')
            child.stdin.flush()
            self.assertEqual(lines.get(timeout=30), 'read 中文 request True\n')
            self.assertEqual(child.wait(timeout=30), 0)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()

    def test_frozen_job_gate_delivers_short_input_before_eof_and_can_exit_with_stdin_open(self):
        # A pump backed by a buffered FileStream can hold a short write until
        # EOF. The real worker must receive it while the controller keeps stdin
        # open, and exiting the worker must not wait for that controller's EOF.
        import queue
        import threading
        code = ('import sys; sys.stdout.buffer.write(b"ready\\n"); sys.stdout.buffer.flush(); '
                'line=sys.stdin.buffer.readline(); sys.stdout.buffer.write(line); '
                'sys.stdout.buffer.flush(); sys.exit(7)')
        with patch.object(sys, 'frozen', True, create=True):
            child = processes.popen([sys.executable, '-c', code], env=self.env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        lines = queue.Queue()
        def read_lines():
            for line in child.stdout:
                lines.put(line)
        reader = threading.Thread(target=read_lines, daemon=True)
        reader.start()
        try:
            self.assertEqual(lines.get(timeout=30), b'ready\n')
            payload = '中文 short input\n'.encode('utf-8')
            child.stdin.write(payload)
            child.stdin.flush()
            self.assertEqual(lines.get(timeout=5), payload)
            self.assertEqual(child.wait(timeout=5), 7)
            self.assertEqual(child.stderr.read(), b'')
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            child.stdin.close()
            reader.join(timeout=5)
            child.stdout.close()
            child.stderr.close()

    def test_frozen_job_gate_preserves_stdin_eof_output_and_worker_exit_code(self):
        code = ('import sys; data=sys.stdin.buffer.read(); sys.stdout.buffer.write(data); '
                'sys.stderr.buffer.write(b"retained error\\n"); sys.exit(7)')
        # Include empty stdin and bytes larger than a pipe buffer. An intentional
        # BOM belongs to the payload: fixing the gate must not strip user bytes.
        for payload in ('中文 input "quoted"\n', b'', b'\xef\xbb\xbf' + bytes(range(256)) * 512):
            with self.subTest(size=len(payload), text=isinstance(payload, str)), \
                    patch.object(sys, 'frozen', True, create=True):
                options = dict(text=True, encoding='utf-8') if isinstance(payload, str) else {}
                result = processes.run([sys.executable, '-c', code], env=self.env,
                    capture_output=True, input=payload, timeout=15, **options)
                self.assertEqual(result.returncode, 7, repr(result.stderr))
                self.assertEqual(result.stdout, payload)
                expected_error = 'retained error\n' if options else b'retained error\n'
                self.assertEqual(result.stderr, expected_error)

    def test_work_that_outlives_its_window_opens_none_of_its_own(self):
        """The first installation and the model download run in a virtual environment, whose python.exe starts the real one.
        A console window that shows there is empty, and closing it ends the work."""
        from freevideo_engine import engine_install, model_downloader
        subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(self.root / 'venv')], check=True, timeout=120)
        python, source, seen = self.root / 'venv' / 'Scripts' / 'python.exe', self.root / 'source', self.root / 'seen.json'
        # A console that nobody sees may have no window at all, so only one that shows is asked for: its own, and that of a
        # program it starts as it would start git or uv.
        shows = ('import ctypes\n'
                 'def shows():\n'
                 '    k = ctypes.windll.kernel32; k.GetConsoleWindow.restype = ctypes.c_void_p; w = k.GetConsoleWindow()\n'
                 '    return bool(w and ctypes.windll.user32.IsWindowVisible(ctypes.c_void_p(w)))\n')
        look = (shows + 'import json, os, subprocess, sys\n'
                'def run(folder, extra=()):\n'
                '    helper = subprocess.run([sys.executable, "-c", ' + repr(shows + 'print(shows())') + '], stdin=subprocess.DEVNULL,\n'
                '                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20).stdout.decode().strip()\n'
                '    row = dict(visible=shows(), helper=helper)\n'
                '    path = os.path.join(folder, "seen.json")\n'
                '    open(path + ".new", "w").write(json.dumps(row)); os.replace(path + ".new", path)\n')
        (source / 'freevideo_engine').mkdir(parents=True)
        (source / 'freevideo_engine' / '__init__.py').write_text('', encoding='utf-8')
        (source / 'freevideo_engine' / 'engine_install.py').write_text(look, encoding='utf-8')

        def result():
            until = time.monotonic() + 30
            while not seen.is_file() and time.monotonic() < until:
                time.sleep(.05)
            row = json.loads(seen.read_text(encoding='utf-8'))
            seen.unlink()
            return row

        def started(**options):
            child = subprocess.Popen([str(python), '-c', look + 'run(sys.argv[1])', str(self.root)],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)
            child.wait(timeout=30)
            return result()

        # Seen from here at all? A computer that shows consoles in Windows Terminal reports none of them as visible.
        if not started(creationflags=subprocess.DETACHED_PROCESS)['visible']:
            self.skipTest('a console window cannot be recognised on this computer')
        try:
            row = started(**model_downloader.detached_options())
        except PermissionError:         # the job of the test run lets nothing out
            row = started(creationflags=processes.APART & ~processes.OUT_OF_JOB)
        self.assertEqual(row, dict(visible=False, helper='False'), 'the model download')
        try:
            engine_install.start(self.root, str(python), source=source)
            self.assertEqual(result(), dict(visible=False, helper='False'), 'the first installation')
        finally:
            # It waits for that process, then writes into the same folder how it ended.
            for thread in threading.enumerate():
                if thread.name == 'freevideo-engine-install':
                    thread.join(30)
                    self.assertFalse(thread.is_alive(), 'the installation has not ended')
            self.let_go(engine_install.log_path(self.root), python)

    def let_go(self, log, program):
        """Until what was started has ended: it outlives its answer for a moment, and Windows removes no file that is open or runs."""
        until = time.monotonic() + 30
        while True:
            try:
                if log.exists():
                    log.replace(log.with_name(log.name + '.free'))      # refused while anybody writes there
                with program.open('r+b'):                               # refused while it runs
                    return
            except PermissionError:
                if time.monotonic() > until:
                    raise
                time.sleep(.05)

    def test_the_former_way_to_start_such_work_is_red_in_the_case_before(self):
        """It had no console at all, and the real Python behind the environment's python.exe got a window of its own."""
        former = processes.OUT_OF_JOB | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        with patch.object(processes, 'APART', former), self.assertRaises(AssertionError) as red:
            self.test_work_that_outlives_its_window_opens_none_of_its_own()
        self.assertIn("'visible': True", str(red.exception))
        print('red as it should be:', str(red.exception).splitlines()[0])

    def test_gui_launched_workers_and_their_helpers_never_show_console_windows(self):
        arguments = ['', 'a "quoted" value', '中文 path\\', 'line1\nline2', '$literal; & data']
        probe = ('import ctypes,json,sys,os; k=ctypes.windll.kernel32; k.GetConsoleWindow.restype=ctypes.c_void_p; '
                 'w=k.GetConsoleWindow(); print(json.dumps(dict(console=bool(w),'
                 'visible=bool(w and ctypes.windll.user32.IsWindowVisible(ctypes.c_void_p(w))),'
                 'arguments=sys.argv[1:],command_env="FREEVIDEO_WINDOWS_CHILD_COMMAND" in os.environ)),flush=True); '
                 'print("helper stderr",file=sys.stderr,flush=True)')
        worker = (probe + '; import subprocess; subprocess.run([sys.executable,"-c",' + repr(probe) +
                  ']+sys.argv[1:],check=True,stdin=subprocess.DEVNULL,stdout=sys.stdout,stderr=sys.stderr)')
        for mode in ('comfy', 'managed', 'frozen'):
            code = ('import sys,subprocess; from freevideo_engine import processes; '
                    'from freevideo_engine.windows_ux import hidden_console; '
                    'command=[sys.executable,"-c",' + repr(worker) + ']+' + repr(arguments) + '; '
                    'streams=dict(stdin=subprocess.DEVNULL,stdout=sys.stdout,stderr=sys.stderr); ')
            if mode == 'comfy':
                code += 'p=subprocess.Popen(command,creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,**hidden_console(),**streams); '
            else:
                if mode == 'frozen': code += 'sys.frozen=True; '
                code += 'p=processes.popen(command,**streams); '
            code += 'raise SystemExit(p.wait(timeout=15))'
            with self.subTest(mode=mode):
                # Emulate a GUI with no console, without importing any GPU modules.
                result = subprocess.run([sys.executable, '-c', code], env=self.env,
                    capture_output=True, text=True, timeout=25, creationflags=subprocess.DETACHED_PROCESS)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                rows = [json.loads(line) for line in result.stdout.splitlines() if line.startswith('{')]
                self.assertEqual(len(rows), 2, result.stdout)
                self.assertTrue(all(not row['visible'] for row in rows), rows)
                self.assertEqual([row['arguments'] for row in rows], [arguments, arguments])
                self.assertFalse(any(row['command_env'] for row in rows))
                self.assertEqual(result.stderr.count('helper stderr'), 2, result.stderr)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='FreeVideo test 中文 ')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.env = dict(os.environ, PYTHONPATH=str(SOURCE), PYTHONUTF8='1', PYTHONIOENCODING='utf-8',
                        FREEVIDEO_LOCK_PATH=str(self.root / 'engine.lock'))
        self.env.pop(LOCK_ENV, None)
        self.env.pop(processes.HANDLE_ENV, None)

    def wait_file(self, path, seconds=10):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if path.exists() and path.stat().st_size:
                return path.read_text(encoding='utf-8')
            time.sleep(.05)
        self.fail('Worker did not create ' + str(path))

    def assert_dead(self, pid):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if win32.process_memory(pid) is None:
                return
            time.sleep(.05)
        self.fail('Worker still alive: ' + str(pid))

    def test_real_memory_and_atomic_reports_in_unicode_directory(self):
        memory = win32.memory_status()
        self.assertGreater(memory['total_bytes'], GiB)
        self.assertLessEqual(memory['available_bytes'], memory['physical_available_bytes'])
        self.assertLessEqual(memory['available_bytes'], memory['commit_available_bytes'])
        monitor = win32.ProcessMemory()
        row = monitor.sample(os.getpid())
        self.assertGreater(row['guard_bytes'], 0)
        # Resident private bytes cannot exceed the working set, which also
        # holds mapped pages, nor the commit that backs them.
        self.assertLessEqual(row['private_working_set_bytes'], row['rss_bytes'])
        self.assertLessEqual(row['private_working_set_bytes'], row['private_commit_bytes'])
        self.assertTrue(memory_complete(monitor.result()))
        target = self.root / '报告.json'
        for number in (1, 2):
            save(target, {'value': number, 'prompt': '一只猫'})
            self.assertEqual(json.loads(diagnostics.read_bounded(target)[0])['value'], number)

    def test_missing_private_working_set_stops_instead_of_falling_back(self):
        """A kernel that cannot report resident private bytes must stop the work
        rather than fall back to a counter that misreads VRAM or mapped files."""
        with patch.object(win32, 'private_working_set', return_value=None), \
             self.assertRaises(OSError):
            win32.process_memory(os.getpid())
        monitor = win32.ProcessMemory()
        with patch.object(win32, 'private_working_set', return_value=None):
            self.assertIsNone(monitor.sample(os.getpid())['guard_bytes'])
        self.assertFalse(memory_complete(monitor.result()))

    def test_runtime_lease_is_inherited_and_child_cannot_unlock_parent(self):
        code = ('from freevideo_engine.locking import runtime_lock; '
                'context=runtime_lock(); context.__enter__(); context.__exit__(None,None,None); print("lease ok")')
        with runtime_lock(self.root / 'engine.lock') as descriptor:
            child = processes.run([sys.executable, '-c', code], env=self.env,
                                  pass_fds=(descriptor,), capture_output=True, text=True, timeout=10)
            self.assertEqual(child.returncode, 0, child.stderr)
            self.assertIn('lease ok', child.stdout)
            competitor = processes.run([sys.executable, '-c', code], env=self.env, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(competitor.returncode, 0)
            self.assertIn('BlockingIOError', competitor.stderr)
        result = processes.run([sys.executable, '-c', code], env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_wrong_inherited_lease_is_rejected(self):
        wrong = dict(self.env, FREEVIDEO_LOCK_PATH=str(self.root / 'other.lock'))
        (self.root / 'other.lock').touch()
        code = 'from freevideo_engine.locking import runtime_lock; runtime_lock().__enter__()'
        with runtime_lock(self.root / 'engine.lock') as descriptor:
            result = processes.run([sys.executable, '-c', code], env=wrong, pass_fds=(descriptor,), capture_output=True, text=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('does not match', result.stderr)

    def test_job_kills_grandchild_even_if_it_starts_new_process_group(self):
        marker = self.root / 'grandchild.pid'
        code = ('import subprocess,sys,pathlib,time; '
                'p=subprocess.Popen([sys.executable,"-c","import time; time.sleep(120)"], creationflags=subprocess.CREATE_NEW_PROCESS_GROUP); '
                'pathlib.Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(120)')
        child = processes.popen([sys.executable, '-c', code, str(marker)], env=self.env)
        try:
            pid = int(self.wait_file(marker))
        finally:
            child.kill()
            child.wait(timeout=10)
        self.assert_dead(pid)

    def test_frozen_launcher_starts_the_worker_itself_inside_its_job(self):
        """No host process: Defender flagged the unsigned one-file EXE that started a
        hidden powershell -ExecutionPolicy Bypass gate (Trojan:Script/Wacatac.B!ml)."""
        import ctypes
        marker = self.root / 'frozen-worker.json'
        code = ('import json,os,subprocess,sys,pathlib,time; '
                'p=subprocess.Popen([sys.executable,"-c","import time; time.sleep(120)"], '
                'creationflags=subprocess.CREATE_NEW_PROCESS_GROUP); '
                'pathlib.Path(sys.argv[1]).write_text(json.dumps(dict(parent=os.getppid(), grandchild=p.pid))); '
                'time.sleep(120)')
        with patch.object(sys, 'frozen', True, create=True):
            child = processes.popen([sys.executable, '-c', code, str(marker)], env=self.env)
        try:
            row = json.loads(self.wait_file(marker))
            self.assertNotEqual(win32.process_names().get(child.pid, '').lower(), 'powershell.exe')
            # A venv's python.exe is a redirector; the interpreter may be its child.
            self.assertIn(row['parent'], (os.getpid(), child.pid))
            member = ctypes.c_int()
            check = ctypes.WinDLL('kernel32', use_last_error=True).IsProcessInJob
            check.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
            self.assertTrue(check(int(child._handle), child.job.handle, ctypes.byref(member)))
            self.assertTrue(member.value)
        finally:
            child.kill()
            child.wait(timeout=10)
        self.assert_dead(row['grandchild'])
        self.assertFalse((SOURCE / 'freevideo_engine/windows_process_host.ps1').exists())

    def test_controller_death_closes_job_and_stops_worker(self):
        marker = self.root / 'worker.pid'
        code = ('import sys,time,pathlib; from freevideo_engine import processes; '
                'p=processes.popen([sys.executable,"-c","import time; time.sleep(120)"]); '
                'pathlib.Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(120)')
        controller = subprocess.Popen([sys.executable, '-c', code, str(marker)], env=self.env)
        try:
            pid = int(self.wait_file(marker))
        finally:
            controller.kill()
            controller.wait(timeout=10)
        self.assert_dead(pid)

    def test_timeout_leaves_failure_log_and_stops_children(self):
        from freevideo_engine.testing import run_process
        marker = self.root / 'timed.pid'
        code = ('import pathlib,os,sys,time; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); '
                'print("before timeout", flush=True); time.sleep(120)')
        result = run_process([sys.executable, '-c', code, str(marker)], self.root, self.env, '0',
                             timeout=1, minimum_ram=0, sample_gpu=False)
        self.assertEqual(result['status'], 'timeout', dict(result,
            samples=(self.root / 'ram.jsonl').read_text(encoding='utf-8')))
        self.assertIn('before timeout', (self.root / 'run.log').read_text(encoding='utf-8'))
        self.assertTrue((self.root / 'ram.jsonl').stat().st_size)
        self.assert_dead(int(marker.read_text()))

    def test_diagnostics_works_after_failed_install_and_excludes_junctions(self):
        run = self.root / 'test-runs/failed'
        run.mkdir(parents=True)
        target = self.root / 'private'
        target.mkdir()
        (target / 'secret.log').write_text('private junction data', encoding='utf-8')
        subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(run / 'linked'), str(target)],
                       check=True, capture_output=True)
        save(self.root / 'machine.json', {'ready': False})
        (run / 'run.log').write_text('CUDA DLL load failed', encoding='utf-8')
        output = self.root / 'diagnostics.zip'
        with patch.object(diagnostics.subprocess, 'run', side_effect=FileNotFoundError('no GPU')):
            diagnostics.collect(self.root, self.root / 'machine.json', None, output)
        with zipfile.ZipFile(output) as archive:
            self.assertIn('current/windows.json', archive.namelist())
            self.assertNotIn('run/linked/secret.log', archive.namelist())
            self.assertTrue(all('\\' not in name for name in archive.namelist()))
            self.assertIn(b'CUDA DLL load failed', archive.read('run/run.log'))
        # Remove only the test-created junction, never its target contents.
        (run / 'linked').rmdir()


if __name__ == '__main__':
    unittest.main()
