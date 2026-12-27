"""Native Windows launcher I/O. No network, aliases, Qt, or GPU required."""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, patch

from freevideo_engine import long_paths as lp, launcher_update as update
from tests.test_long_paths_portable import PortableFixture, ErrorBehavior, update_transfer


def no_network(test):
    """Any name lookup, connection or curl start is refused and fails the test afterwards, even where the code under test
    turns the refusal into an ordinary download error: these tests run on a real notebook, which must not reach the
    internet. Downloads go through curl (network.curl_process), so the sockets alone would not catch them."""
    import socket
    from freevideo_engine import network
    attempts = []
    def refuse(*args, **kwargs):
        attempts.append(args[:1])
        raise OSError('network refused by the test')
    stack = ExitStack()
    stack.enter_context(patch.object(socket, 'getaddrinfo', side_effect=refuse))
    stack.enter_context(patch.object(socket, 'create_connection', side_effect=refuse))
    stack.enter_context(patch.object(socket.socket, 'connect', side_effect=refuse))
    stack.enter_context(patch.object(network, 'curl_process', side_effect=refuse))
    test.addCleanup(lambda: test.assertEqual(attempts, [], 'the test tried to reach the network'))
    return stack


@unittest.skipUnless(os.name == 'nt', '需要真 Windows 原生文件系统')
class NativePortableIOTests(PortableFixture, unittest.TestCase):
    def test_plain_open_fails_when_system_long_paths_are_disabled(self):
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                           r'SYSTEM\CurrentControlSet\Control\FileSystem') as key:
            try:
                enabled = winreg.QueryValueEx(key, 'LongPathsEnabled')[0] == 1
            except FileNotFoundError:
                enabled = False
        path = self.home/'native-check.txt'
        self.put(path, '原生 中文 content')
        self.assertEqual(lp.io_path(path).read_text(encoding='utf-8'), '原生 中文 content')
        # Every process of FreeVideo's own accepts such a path; another program is refused where the system limits it.
        with open(path, encoding='utf-8') as stream:
            self.assertEqual(stream.read(), '原生 中文 content')
        if not enabled:
            other = subprocess.run([sys.executable, '-I', '-c', 'import sys; open(sys.argv[1])', str(path)], capture_output=True, text=True,
                                   encoding='utf-8', errors='replace')
            self.assertIn('FileNotFoundError', other.stderr)
        # Enabled hosts still execute every extended I/O test below.

    def test_l01_real_download_hash_stat_replace_and_cleanup(self):
        rows = []
        self.enterContext(no_network(self))
        # The launcher fetches through the engine's network.download; the fixture's bytes arrive there, with progress.
        def transfer(candidates, path, expected, progress=None, **kwargs):
            self.assertEqual(hashlib.sha256(self.binary).hexdigest(), expected)
            lp.io_path(path).write_bytes(self.binary)
            progress(len(self.binary), len(self.binary), float(len(self.binary)))
        network = self.enterContext(patch.object(update.network, 'download', side_effect=transfer))
        self.enterContext(patch.object(update.disk_space, 'free_bytes', return_value=2**30))
        target = update.download(self.candidate, self.home, progress=rows.append)
        self.assertEqual(network.call_count, 1)
        self.assertEqual(target, self.target)
        self.assert_plain(target)
        self.assertEqual(lp.io_path(target).read_bytes(), self.binary)
        self.assertEqual(update.checksum(target), self.candidate['asset']['sha256'])
        self.assertTrue(update.verified(target, self.candidate['asset']))
        self.assertFalse(list(lp.io_path(target.parent).glob('*.partial')))
        self.assertTrue(rows)

    def test_l01_real_failed_download_only_removes_its_stage(self):
        self.put(self.target.parent/'other.partial', b'keep')
        self.enterContext(no_network(self))
        network = self.enterContext(update_transfer(update, b'bad'))
        self.enterContext(patch.object(update.disk_space, 'free_bytes', return_value=2**30))
        # A download that fails its checksum is reported as an invalid update (UpdateUnavailable is an OSError).
        with self.assertRaises(update.UpdateUnavailable) as caught:
            update.download(self.candidate, self.home)
        self.assertEqual(network.call_count, 1)
        self.assert_plain(caught.exception)
        self.assertEqual([p.name for p in lp.io_path(self.target.parent).glob('*.partial')], ['other.partial'])

    def test_l02_real_receipt_and_exe_validation_fake_spawn_plain_boundary(self):
        self.put(self.target, self.binary)
        self.put(self.home/'updates/active.json', dict(approved=True, candidate=self.candidate))
        popen = self.enterContext(patch.object(update.subprocess, 'Popen'))
        self.assertTrue(update.forward_approved(self.current, self.home))
        self.assertEqual(popen.call_args.args[0], [str(self.target)])
        self.assert_plain(popen.call_args)
        self.assert_plain(lp.io_path(self.home/'updates/active.json').read_text())
        # Real CreateProcess of a deep EXE remains the other task's boundary.

    def test_l03_real_active_handoff_stat_and_resumed_marker(self):
        self.put(self.home/'updates/active.json', dict(approved=True, candidate=self.candidate))
        self.put(self.home/'updates/handoff.json', dict(revision='2'*40, source='browser', at=time.time()))
        self.assertEqual(update.resumed_update(self.candidate, self.home), dict(source='browser', pages=True))
        self.assertIsNone(update.resumed_update(self.candidate, self.home))
        self.assert_plain(lp.io_path(self.home/'updates/resumed.json').read_text())

    def test_l04_real_cached_available_and_legacy_required(self):
        for name in ('available.json', 'required.json'):
            self.put(self.home/'updates'/name, self.candidate)
            client = update.UpdateClient(self.current, self.home, token='')
            self.assertEqual(client.root, self.home)
            self.assertEqual(client.available, self.candidate)
            self.assert_plain(client.root)
            lp.io_path(self.home/'updates'/name).unlink()

    def test_l07_real_settings_json_read(self):
        from freevideo_engine import desktop
        self.put(self.home/'settings.json', dict(language='zh', root=str(self.root/'选择'), reuse_models='existing'))
        self.assertEqual(self.desktop_settings(desktop), dict(language='zh', root=str(self.root/'选择'), reuse='existing'))

    def test_l08_real_desktop_callback_error_log(self):
        from freevideo_engine import desktop
        self.callback(desktop, desktop=True)

    def test_sampling_installed_real_manifest_files_and_stat_match_short_root(self):
        from freevideo_engine import sampling_assets as sampling
        machine, table = self.sampling_fixture(self.root)
        short_machine, _ = self.sampling_fixture(self.short)
        self.enterContext(patch.object(sampling, 'tables', return_value=[table]))
        for case in (machine, short_machine):
            self.assertTrue(sampling.usable_with(case['cache']))
            self.assertFalse(sampling.installed(case))
        for root in (self.root, self.short):
            self.put(root/'models/sampling-cache/table/00.bin', b'abc')
        for case in (machine, short_machine):
            self.assertTrue(sampling.installed(case))
        self.assert_plain(machine)


@unittest.skipUnless(os.name == 'nt', '需要真 Windows 的异常路径类型')
class NativePlainErrorTests(ErrorBehavior, unittest.TestCase):
    pass


if __name__ == '__main__':
    unittest.main()
