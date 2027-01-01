"""Mac packaging/control-plane contracts; native app execution is separate."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import sys

from freevideo_engine import launcher_update as updates
from freevideo_engine.comfy_setup import SetupRunner


class MacLauncherTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'darwin', 'Native Mac socket lifecycle')
    def test_native_port_check_reopens_time_wait_but_rejects_listener(self):
        """A port something listens on is passed over for the next one; a port whose last connection has only just ended is taken again."""
        import socket
        from freevideo_engine.comfy_launcher_runtime import Controller, bind_check
        source = Path(__file__).resolve().parents[1]
        controller = Controller(source)

        class PortChosen(Exception):
            pass

        def opened_at():
            controller.selection = dict(ready=True, root=folder, engine=folder, source=str(source), python=None,
                                        url='http://127.0.0.1:%d' % address[1])
            # The Python of the page comes after the port: nothing is prepared or started by this test.
            with self.assertRaises(PortChosen):
                controller._connect()
            return int(controller.selection['url'].rpartition(':')[2])
        with tempfile.TemporaryDirectory() as folder, socket.socket() as server:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind(('127.0.0.1', 0)); server.listen()
            address = server.getsockname()
            with patch.object(controller, 'ensure_shortcut'), patch.object(controller, '_page_python', side_effect=PortChosen), \
                    patch('freevideo_engine.comfy_launcher_runtime.server_info', return_value={'status': 'offline'}):
                with self.assertRaises(OSError):
                    bind_check(*address)
                self.assertGreater(opened_at(), address[1])
                with socket.socket() as client:
                    client.settimeout(20); server.settimeout(20)
                    client.connect(address)
                    while True:             # the launcher looked whether something answers here: its connections come first
                        accepted, peer = server.accept()
                        if peer == client.getsockname():
                            break
                        accepted.close()
                    accepted.shutdown(socket.SHUT_WR)
                    client.recv(1)
                    accepted.close()
                server.close()
                self.assertEqual(opened_at(), address[1])

    def setUp(self):
        self.current = dict(schema=1, repository=updates.REPOSITORY, channel=updates.MAC_CHANNEL,
                            revision='1' * 64, built_at=100, version='2026.10.4.100',
                            target='macos-arm64', packaging='app')
        self.candidate = dict(self.current, revision='2' * 64, built_at=200,
                              asset=dict(id=42, bytes=100, sha256='a' * 64))

    def test_mac_build_identity_is_explicit(self):
        self.assertEqual(updates.build_identity(self.current), self.current)
        for fields in (dict(target='windows-x86_64'), dict(channel=updates.CHANNEL),
                       dict(target='macos-x86_64'), dict(packaging='onedir')):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                updates.build_identity(dict(self.current, **fields))

    def test_windows_release_cannot_become_mac_update(self):
        windows = dict(self.candidate, channel=updates.CHANNEL)
        windows.pop('target'); windows.pop('packaging')
        self.assertFalse(updates.newer(windows, self.current))
        self.assertFalse(updates.newer(self.candidate, windows))
        self.assertTrue(updates.newer(self.candidate, self.current))
        with patch.object(updates, 'latest_release', return_value=windows):
            self.assertIsNone(updates.check(self.current))

    def test_mac_fetches_only_its_release_and_disk_image(self):
        # The signed mirror is asked for the Mac manifest as well; here it is unreachable.
        unreachable = patch.object(updates, '_mirror_release', side_effect=OSError('mirror unreachable'))
        with unreachable as mirror, patch.object(updates, '_json', return_value=self.candidate) as fetch:
            self.assertEqual(updates.check(self.current), self.candidate)
        mirror.assert_called_once_with(updates.MAC_CHANNEL, 'stable')
        self.assertEqual([c.args[0] for c in fetch.call_args_list],
                         [updates.RELEASE_PAGE + '/download/update-macos.json'])
        missing = updates.urllib.error.HTTPError(updates.RELEASE_PAGE, 404, 'Not Found', {}, None)
        with unreachable, patch.object(updates, '_json', side_effect=[missing, dict(self.candidate)]) as fetch:
            found = updates.check(self.current)
        self.assertEqual(found['asset']['url'], updates.asset_url(updates.MAC_CHANNEL, 'FreeVideo-Mac-arm64.dmg'))
        self.assertEqual(fetch.call_args_list[1].args[0], updates.asset_url(updates.MAC_CHANNEL, 'update.json'))
        release = dict(tag_name='v0.4.0', draft=False, prerelease=False, assets=[
            dict(name='update-windows.json', id=41), dict(name='FreeVideo.exe', id=43, size=50),
            dict(name='update-macos.json', id=44), dict(name='FreeVideo-Mac-arm64.dmg', id=42, size=100)])
        with patch.object(updates, '_json', side_effect=[release, self.candidate]) as fetch:
            self.assertEqual(updates._api_latest_release('', updates.MAC_CHANNEL, 'stable')['revision'],
                             self.candidate['revision'])
        self.assertEqual([c.args[0] for c in fetch.call_args_list],
                         [updates.API + '/releases/latest', updates.API + '/releases/assets/44'])
        legacy = dict(tag_name=updates.MAC_CHANNEL, draft=False, prerelease=True, assets=[
            dict(name='update.json', id=45), dict(name='FreeVideo-Mac-arm64.dmg', id=42, size=100)])
        missing = updates.urllib.error.HTTPError(updates.API + '/releases/latest', 404, 'Not Found', {}, None)
        with patch.object(updates, '_json', side_effect=[missing, legacy, self.candidate]) as fetch:
            self.assertEqual(updates._api_latest_release('', updates.MAC_CHANNEL, 'stable')['revision'],
                             self.candidate['revision'])
        self.assertEqual(fetch.call_args_list[1].args[0], updates.API + '/releases/tags/macos-preview')
        self.assertEqual(updates.executable_path('/tmp', self.candidate).name, 'FreeVideo-Mac-arm64.dmg')

    def test_mac_helper_uses_bundled_interpreter_before_external_python_exists(self):
        runner = SetupRunner(Path('/source 中文'), None)
        with patch('sys.platform', 'darwin'), patch('sys.frozen', True, create=True), \
                patch('sys.executable', '/Applications/FreeVideo.app/Contents/MacOS/FreeVideo'):
            self.assertEqual(runner.command(Path('/install 中文'), ['setup', '--plan']), [
                '/Applications/FreeVideo.app/Contents/MacOS/FreeVideo', '--managed', '/source 中文',
                '--root', '/install 中文', 'setup', '--plan'])

    def test_mac_state_is_outside_app_bundle(self):
        from freevideo_engine.desktop_runtime import launcher_root
        with patch('sys.platform', 'darwin'), patch.dict(os.environ, {}, clear=True), \
                patch.object(Path, 'home', return_value=Path('/Users/example')):
            self.assertEqual(launcher_root(), Path('/Users/example/Library/Application Support/FreeVideo/launcher'))

    def test_mac_updates_use_mac_download_page(self):
        from freevideo_engine.launcher_session import Session
        from unittest.mock import Mock
        owner = Session.__new__(Session)
        owner.closing = False
        owner.updater = Mock(busy=False, current=self.current, state=dict(status='available', candidate=self.candidate))
        owner.controller = owner.importer = owner.cleaner = Mock(busy=False)
        with patch('freevideo_engine.windows_ux.open_browser') as opened:
            owner.update()
        opened.assert_called_once_with('https://github.com/FlashML-org/FreeVideo/releases/latest')
        owner.updater.run.assert_not_called()
        owner.engine_update_pending = Mock(return_value=False)
        owner.installed_version = Mock(return_value=None)
        self.assertTrue(owner.update_view()['manual'])
        self.assertEqual(owner.update_view()['channel'], 'macos-preview')

    def test_browser_without_launcher_checks_only_the_mac_channel(self):
        from freevideo_engine.comfy_updates import UpdateStatus
        status = UpdateStatus(self.current)
        with patch.object(updates, 'latest_release', return_value=self.candidate) as fetch:
            status._check()
        fetch.assert_called_once_with(channel='macos-preview', track='stable')
        self.assertEqual(status.state['status'], 'available')
        self.assertEqual(status.state['channel'], 'macos-preview')
        status = UpdateStatus(self.current)
        windows = dict(self.candidate, channel=updates.CHANNEL, target='windows-x86_64')
        with patch.object(updates, 'latest_release', return_value=windows):
            status._check()
        self.assertEqual(status.state['status'], 'unavailable')
        self.assertIsNone(status.state['available'])

    def test_mac_rejects_windows_runtime_before_extracting_any_payload(self):
        from freevideo_engine.offline_packages import inspect_archive, PREFIX
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / 'runtime.zip'
            with zipfile.ZipFile(archive, 'w') as output:
                output.writestr(PREFIX + 'runtime.json', json.dumps(dict(schema_version=2)))
            with patch('sys.platform', 'darwin'), self.assertRaisesRegex(ValueError, 'Windows'):
                inspect_archive(archive)

    def test_mac_guidance_selects_shared_models_and_automatic_native_runtime(self):
        from freevideo_engine.model_guidance import package_instructions, video_instructions
        with patch('sys.platform', 'darwin'):
            for new in (False, True):
                self.assertIn('four model packs', package_instructions(new))
                self.assertIn('automatically', package_instructions(new))
                self.assertIn('无需下载 Windows', package_instructions(new, True))
                self.assertNotIn('RTX 50', package_instructions(new))
            self.assertIn('For Mac', video_instructions())
            self.assertIn('Mac', video_instructions(True))
        with patch('sys.platform', 'linux'):
            # The Windows Environment package carries a Windows runtime; Linux installs its own.
            self.assertIn('Linux environment automatically', package_instructions(True))
            self.assertIn('无需下载 Windows', package_instructions(True, True))
        for platform in ('win32',):
            with patch('sys.platform', platform):
                self.assertEqual(package_instructions(False),
                    'Get the four model packs "3_FreeVideo-视频与音频解码器.zip", "4_FreeVideo-视频模型.zip", '
                    '"5_FreeVideo-文本编码器.zip" and "6_FreeVideo-采样缓存.zip". "7_FreeVideo-音频参考缓存.zip" is optional, '
                    'for audio references.')
                self.assertEqual(package_instructions(True, True),
                    '下载「3_FreeVideo-视频与音频解码器.zip」「4_FreeVideo-视频模型.zip」「5_FreeVideo-文本编码器.zip」'
                    '「6_FreeVideo-采样缓存.zip」四个模型包；「7_FreeVideo-音频参考缓存.zip」可选，用音频做参考时才需要。'
                    '\n全新安装还需从魔搭下载「FreeVideo-运行环境.zip」。')
                self.assertEqual(video_instructions(),
                    'Choose your GPU variant on the model page and keep its folder structure.')

    def test_native_setup_restores_automatic_environment_and_keeps_model_packages(self):
        from freevideo_engine.launcher_session import Session
        from freevideo_engine.launcher_settings import Store
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = Store(root / 'state', documents=root / 'documents')
            store.write(dict(environment_method='manual', offline_runtime='windows.zip',
                             model_method='manual', offline_models=['models.zip']), 'en')
            controller = Mock(state={'status': 'idle'}, busy=False, selection=None, section=None)
            controller.restore.return_value = False
            controller.terminal_sources.return_value = []
            with patch('sys.platform', 'darwin'):
                session = Session(Path(__file__).resolve().parents[1], store=store,
                                  controller=controller, smoke=True)
                self.assertEqual(session.form['environment_method'], 'auto')
                self.assertEqual(session.form['offline_runtime'], '')
                self.assertEqual(session.form['offline_models'], ['models.zip'])
                self.assertFalse(session.snapshot()['offline']['runtime_supported'])
                with self.assertRaisesRegex(ValueError, 'Mac environment'):
                    session.edit('environment_method', 'manual')
                session.edit('model_method', 'manual')

    def test_mac_model_import_rejects_wrong_variant_before_payload_work(self):
        from freevideo_engine.offline_packages import inspect_archive, PREFIX
        with tempfile.TemporaryDirectory() as folder:
            for variant in ('common', 'rowwise', 'per_tensor', 'int8_convrot'):
                archive = Path(folder) / (variant + '.zip')
                value = dict(schema_version=1, kind='models', variant=variant,
                             files=[dict(path='models/example', bytes=1, sha256='a'*64)])
                with zipfile.ZipFile(archive, 'w') as output:
                    output.writestr(PREFIX + 'offline-package.json', json.dumps(value))
                    output.writestr(PREFIX + 'models/example', b'x')
                with patch('sys.platform', 'darwin'):
                    # Macs run the int8 model; the FP8 packs serve Windows workstation cards.
                    if variant in ('rowwise', 'per_tensor'):
                        with self.assertRaisesRegex(ValueError, '视频模型'):
                            inspect_archive(archive)
                    else:
                        self.assertEqual(inspect_archive(archive)['variant'], variant)
                with patch('sys.platform', 'win32'):
                    self.assertEqual(inspect_archive(archive)['variant'], variant)


if __name__ == '__main__':
    unittest.main()
