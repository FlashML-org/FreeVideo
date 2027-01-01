"""Portable launcher I/O: restricted Win32 simulation, e6658457 comparisons.

The native companion runs the same entry points on Windows without this mapper.
All resources and temporary roots are small and use the system temp directory.
"""
from contextlib import ExitStack
import errno
from functools import lru_cache
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

from freevideo_engine import long_paths as lp, launcher_update as update
from tests.fake_long_paths import ExtendedFilesystem

REPO = Path(__file__).resolve().parents[1]
OLD = 'e6658457'


@lru_cache(None)
def old_module(name):
    result = subprocess.run(['git', 'show', OLD + ':freevideo_engine/' + name + '.py'],
                            cwd=REPO, capture_output=True)
    if result.returncode:
        raise unittest.SkipTest('浅克隆中没有 e6658457；跳过旧模块对照')
    module = types.ModuleType('freevideo_engine._portable_old_' + name)
    module.__package__ = 'freevideo_engine'
    module.__file__ = str(REPO / 'freevideo_engine' / (name + '.py'))
    exec(compile(result.stdout, module.__file__, 'exec'), module.__dict__)
    return module


def update_transfer(module, payload):
    # The historical module uses urllib; current launchers delegate package I/O
    # to the shared engine. Keep the path/byte parity assertions on both sides.
    if not hasattr(module, 'network'):
        return patch.object(module, 'open_download', return_value=io.BytesIO(payload))
    def transfer(candidates, path, expected, progress=None, **kwargs):
        if hashlib.sha256(payload).hexdigest() != expected:
            error = module.network.DownloadError('fixture integrity failure')
            error.integrity = True
            raise error
        lp.io_path(path).write_bytes(payload)
    return patch.object(module.network, 'download', side_effect=transfer)


class RestrictedWindows(ExtendedFilesystem):
    def mapped(self, value, operation):
        if isinstance(value, (str, bytes, os.PathLike)):
            raw = os.fsdecode(value)
            if raw.startswith(self.protected) and len(raw) > 259:
                self.calls.append((operation, raw))
                error = OSError(errno.ENOENT if operation in ('stat', 'lstat') else errno.ENAMETOOLONG,
                                'Simulated Win32 path limit', raw)
                error.winerror = 206
                raise error
        return super().mapped(value, operation)

    def install(self, test, module):
        # Register the stack BEFORE any patch is started, including __enter__.
        test.enterContext(self.stack)
        super().__enter__()
        strip, text = lp.plain, lp.plain_text
        def plain(value, **kwargs):
            return strip(value, **kwargs)
        def plain_text(value):
            return text(value).replace(self.prefix, '')
        for item in [lp, module, *[m for n, m in list(sys.modules.items())
                                 if n.startswith('freevideo_engine.') and m is not None]]:
            for name, function in (('plain', plain), ('plain_text', plain_text)):
                if hasattr(item, name):
                    test.enterContext(patch.object(item, name, function))
        resolve = Path.resolve
        def resolving(path, *args, **kwargs):
            raw = str(path)
            if raw.startswith(self.protected) and len(raw) > 259:
                self.calls.append(('resolve', raw))
                raise OSError(errno.ENAMETOOLONG, 'Simulated Win32 resolve', raw)
            return resolve(path, *args, **kwargs)
        test.enterContext(patch.object(Path, 'resolve', resolving))
        return self


class Var:
    def __init__(self, *args, value=None, **kwargs):
        self.value = value
    def get(self):
        return self.value
    def set(self, value):
        self.value = value


class StopUI(RuntimeError):
    pass


class PortableFixture:
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='freevideo-io3-')
        self.addCleanup(self.temp.cleanup)
        # The launcher resolves its folder, and TEMP may be spelled with an 8.3 name.
        base = Path(os.path.realpath(self.temp.name))
        self.short = base / 'short'
        top = self.root = base / '安装位置 中文 空格'
        # Length does not depend on tempfile's path; each component fits NTFS.
        for index in range(5):
            self.root /= str(index) + '-' + '层目录abc ' * 10 + 'x'
        self.assertGreater(lp.path_chars(self.root), 300)
        lp.io_path(self.root).mkdir(parents=True)
        # Every level is removed this way: an ordinary removal cannot reach below the system limit.
        self.addCleanup(lambda: shutil.rmtree(lp.io_path(top), ignore_errors=True))
        self.home = self.root / 'engine/launcher'
        self.binary = b'MZ\x00portable update fixture'
        self.current = dict(schema=1, repository=update.REPOSITORY, channel=update.CHANNEL,
                            revision='1'*40, built_at=100, version='0.3.23')
        self.candidate = dict(self.current, revision='2'*40, built_at=200,
                              asset=dict(id=123, bytes=len(self.binary),
                                         sha256=hashlib.sha256(self.binary).hexdigest()))
        self.target = self.home / 'updates' / self.candidate['asset']['sha256'] / 'FreeVideo.exe'
        self.package = self.root / 'package/freevideo_engine'
        self.put(self.package / 'build-version.txt', 'test-stamp')
        for name in ('dependencies.json', 'bootstrap_versions.json', 'model_files.json',
                     'prepared_models.json', 'torch_downloads.json', 'release_notes.json',
                     'test_prompts.json', 'model_shares.json'):
            source = REPO / 'freevideo_engine' / name
            if source.is_file():
                self.put(self.package / name, source.read_bytes())
        self.put(self.package / 'assets/fonts/test.otf', b'font-fixture')
        self.enterContext(patch.dict(os.environ, FREEVIDEO_LAUNCHER_HOME=str(self.home)))

    def put(self, path, value):
        path = lp.io_path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(value, bytes):
            path.write_bytes(value)
        else:
            path.write_text(value if isinstance(value, str) else json.dumps(value), encoding='utf-8')

    def assert_plain(self, value):
        text = repr(value)
        for prefix in (lp.PREFIX, repr(lp.PREFIX)[1:-1], ExtendedFilesystem.prefix):
            self.assertNotIn(prefix, text)

    def simulate(self, module):
        stack = self.enterContext(ExitStack())
        # Give a nested test-like owner to enterContext; all patches unwind on
        # leaving this scenario, even if installation or an assertion fails.
        owner = types.SimpleNamespace(enterContext=stack.enter_context)
        return stack, RestrictedWindows(self.root).install(owner, module)

    def desktop_settings(self, module):
        tk = types.ModuleType('tkinter')
        tk.StringVar = tk.BooleanVar = Var
        tk.ttk = Mock()
        self.enterContext(patch.dict(sys.modules, {'tkinter': tk}))
        window = Mock()
        window.title.side_effect = StopUI('stop after actual settings read')
        app = module.Desktop.__new__(module.Desktop)
        with self.assertRaises(StopUI):
            module.Desktop.__init__(app, window, source=REPO)
        return dict(language='zh' if app.zh else 'en', root=app.install_path.get(), reuse=app.reuse_path.get())

    def callback(self, module, desktop=False):
        value = ValueError(lp.PREFIX + 'C:\\安装位置 中文\\bad')
        if desktop:
            messagebox = Mock()
            self.enterContext(patch.dict(sys.modules, {'tkinter.messagebox': messagebox}))
            # import-from uses tkinter's attribute when Tk was already imported.
            import tkinter
            self.enterContext(patch.object(tkinter, 'messagebox', messagebox, create=True))
            app = types.SimpleNamespace(window=Mock(), append_log=Mock())
            module.Desktop.callback_error(app, type(value), value, None)
            self.assert_plain(messagebox.showerror.call_args)
            self.assert_plain(app.append_log.call_args)
            pattern = 'error-*.log'
        files = list(lp.io_path(self.home / 'errors').glob(pattern))
        self.assertTrue(files)
        self.assert_plain(files[-1].read_text(encoding='utf-8'))
        return True

    def sampling_fixture(self, root):
        from freevideo_engine import adaln_assets as assets
        manifest = dict(groups=[dict(group='root', sha256='a'*64)])
        weights = assets.weight_identity(manifest)
        table = dict(directory='table', identity=dict(weights=weights, timesteps=[[0.]]),
                     download=dict(repo='local/fixture', revision='a'*40, prefix='presets'),
                     files=[dict(file='table/00.bin', bytes=3)])
        machine = dict(cache=str(root/'cache'), model_root=str(root/'models'))
        self.put(root/'cache/manifest.json', manifest)
        return machine, table


@unittest.skipIf(os.name == 'nt', '在 POSIX 上模拟 Windows；真 Windows 由 *_windows.py 覆盖')
class PortableIOTests(PortableFixture, unittest.TestCase):
    def pair(self, name, scenario, expected):
        old = old_module(name)
        with self.simulate(old)[0]:
            try:
                before = scenario(old)
            except (OSError, ValueError, AssertionError) as error:
                before = dict(failure=type(error).__name__)
        self.assertNotEqual(before, expected, 'e6658457 must fail or reach the wrong conclusion')
        module = importlib.import_module('freevideo_engine.' + name)
        with self.simulate(module)[0]:
            after = scenario(module)
            self.assertEqual(after, expected)
            self.assert_plain(after)
        return after

    def test_l01_checksum(self):
        self.put(self.target, self.binary)
        self.pair('launcher_update', lambda m: m.checksum(self.target), self.candidate['asset']['sha256'])

    def test_l01_verified_stat_and_hash(self):
        self.put(self.target, self.binary)
        self.pair('launcher_update', lambda m: m.verified(self.target, self.candidate['asset']), True)

    def test_l01_executable_path_resolve(self):
        self.pair('launcher_update', lambda m: m.executable_path(self.home, self.candidate), self.target)

    def test_l01_download_mkdir_stage_replace_cleanup_and_cache_hit(self):
        def scenario(m):
            with self.enterContext(ExitStack()) as stack:
                network = stack.enter_context(update_transfer(m, self.binary))
                stack.enter_context(patch.object(m.disk_space, 'free_bytes', return_value=2**30))
                result = m.download(self.candidate, self.home)
                self.assertEqual(lp.io_path(result).read_bytes(), self.binary)
                self.assertFalse(list(lp.io_path(result.parent).glob('*.partial')))
                self.assertEqual(m.download(self.candidate, self.home), result)
                self.assertEqual(network.call_count, 1)
                return result
        self.pair('launcher_update', scenario, self.target)

    def test_l01_failed_download_removes_only_its_stage_and_keeps_error_plain(self):
        self.put(self.target.parent/'other.partial', b'preserve')
        def scenario(m):
            with self.enterContext(ExitStack()) as stack:
                stack.enter_context(update_transfer(m, b'bad'))
                stack.enter_context(patch.object(m.disk_space, 'free_bytes', return_value=2**30))
                try:
                    m.download(self.candidate, self.home)
                except (ValueError, update.UpdateUnavailable) as error:
                    self.assert_plain(error)
                    self.assertEqual([p.name for p in lp.io_path(self.target.parent).glob('*.partial')], ['other.partial'])
                    return True
                return False
        self.pair('launcher_update', scenario, True)

    def test_l01_launch_validation_env_and_receipt_stay_plain(self):
        self.put(self.target, self.binary)
        def scenario(m):
            popen = Mock(return_value='process')
            result = m.launch_download(self.candidate, self.home, popen=popen)
            self.assert_plain(popen.call_args)
            self.assertEqual(popen.call_args.args[0], [str(self.target)])
            self.assertEqual(popen.call_args.kwargs['env']['FREEVIDEO_LAUNCHER_HOME'], str(self.home))
            self.assert_plain((lp.io_path(self.home)/'updates/active.json').read_text())
            return result
        self.pair('launcher_update', scenario, 'process')

    def test_l02_forward_reads_receipt_resolves_and_verifies(self):
        self.put(self.target, self.binary)
        self.put(self.home/'updates/active.json', dict(approved=True, candidate=self.candidate))
        def scenario(m):
            with self.enterContext(ExitStack()) as stack:
                popen = stack.enter_context(patch.object(m.subprocess, 'Popen'))
                result = m.forward_approved(self.current, self.home)
                if result:
                    self.assert_plain(popen.call_args)
                return result
        self.pair('launcher_update', scenario, True)

    def test_l03_resume_active_stat_handoff_and_marker(self):
        self.put(self.home/'updates/active.json', dict(approved=True, candidate=self.candidate))
        import time
        self.put(self.home/'updates/handoff.json', dict(revision='2'*40, source='browser', at=time.time(), pages=True))
        expected = dict(source='browser', pages=True)
        self.pair('launcher_update', lambda m: m.resumed_update(self.candidate, self.home), expected)
        self.assert_plain(lp.io_path(self.home/'updates/resumed.json').read_text())
        with self.simulate(update)[0]:
            self.assertIsNone(update.resumed_update(self.candidate, self.home))

    def test_l04_client_root_resolve(self):
        self.pair('launcher_update', lambda m: m.UpdateClient(self.current, self.home, token='').root, self.home)

    def test_l04_cached_available_and_legacy_required(self):
        for name in ('available.json', 'required.json'):
            with self.subTest(name=name):
                self.put(self.home/'updates'/name, self.candidate)
                self.pair('launcher_update', lambda m: m.UpdateClient(self.current, self.home, token='').available, self.candidate)
                lp.io_path(self.home/'updates'/name).unlink()

    def test_l07_desktop_settings_read(self):
        self.put(self.home/'settings.json', dict(language='zh', root=str(self.root/'选择'), reuse_models='existing'))
        expected = dict(language='zh', root=str(self.root/'选择'), reuse='existing')
        self.pair('desktop', self.desktop_settings, expected)

    def test_l08_desktop_callback_error_mkdir_write_and_dialog(self):
        self.pair('desktop', lambda m: self.callback(m, desktop=True), True)

    def test_sampling_missing_complete_and_wrong_size_match_short_root(self):
        from freevideo_engine import sampling_assets as sampling
        machine, table = self.sampling_fixture(self.root)
        short_machine, _ = self.sampling_fixture(self.short)
        self.enterContext(patch.object(sampling, 'tables', return_value=[table]))
        old = old_module('sampling_assets')
        self.enterContext(patch.object(old, 'tables', return_value=[table]))
        self.assertFalse(sampling.installed(short_machine))
        with self.simulate(old)[0]:
            self.assertFalse(old.usable_with(machine['cache']))
            self.assertTrue(old.installed(machine))  # The review's wrong conclusion.
        with self.simulate(sampling)[0]:
            self.assertTrue(sampling.usable_with(machine['cache']))
            self.assertFalse(sampling.installed(machine))
        for root in (self.root, self.short):
            self.put(root/'models/sampling-cache/table/00.bin', b'abc')
        with self.simulate(sampling)[0]:
            self.assertTrue(sampling.installed(machine))
        self.assertTrue(sampling.installed(short_machine))
        self.put(self.root/'models/sampling-cache/table/00.bin', b'wrong size')
        self.put(self.short/'models/sampling-cache/table/00.bin', b'wrong size')
        with self.simulate(sampling)[0]:
            self.assertFalse(sampling.installed(machine))
        self.assertFalse(sampling.installed(short_machine))
        self.assert_plain(machine)

    def test_actual_portable_session_has_no_self_updater_or_forwarding(self):
        from freevideo_engine import portable_launcher, launcher_session, modern_launcher
        controller = Mock(source=REPO, busy=False, selection=None, state={})
        controller.restore.return_value = False
        self.enterContext(patch.object(portable_launcher, 'PortableController', return_value=controller))
        self.enterContext(patch.object(portable_launcher.portable, 'manifest', return_value={}))
        self.enterContext(patch.object(portable_launcher.portable, 'environment', return_value={}))
        self.enterContext(patch.object(launcher_session.Session, 'inspect_compatibility'))
        build = self.enterContext(patch.object(update, 'current_build', return_value=self.current))
        client = self.enterContext(patch.object(update, 'UpdateClient'))
        with self.simulate(portable_launcher)[0]:
            session = portable_launcher.portable_session(self.root)
            self.assertFalse(session.smoke)
            self.assertIsNone(session.updater)
            self.assertEqual(os.environ['FREEVIDEO_LAUNCHER_HOME'], str(self.home))
        build.assert_not_called()
        client.assert_not_called()
        forward = self.enterContext(patch.object(update, 'forward_approved'))
        self.enterContext(patch.object(sys, 'argv', ['FreeVideo.exe']))
        self.enterContext(patch.object(sys, 'frozen', False, create=True))
        ui = self.enterContext(patch.object(modern_launcher, 'create_ui', return_value=(Mock(), Mock(), Mock(), Mock())))
        # The window itself is not part of this: neither what Qt prepares for it nor what listens once it is there.
        ahead = self.enterContext(patch.object(modern_launcher, 'window_ahead')).return_value
        for name in ('watch_opened_links', 'after_first_picture'):
            self.enterContext(patch.object(modern_launcher, name))
        modern_launcher.main(session)
        ui.assert_called_once_with(session, instance=None, ahead=ahead)
        forward.assert_not_called()
        client.assert_not_called()

    def resource_pair(self, name, scenario, expected):
        def relocated(m):
            with self.enterContext(ExitStack()) as stack:
                stack.enter_context(patch.object(m, '__file__', str(self.package/(name+'.py'))))
                return scenario(m)
        return self.pair(name, relocated, expected)

    def test_l11_frozen_build_resource(self):
        self.put(self.package/'launcher-build.json', self.current)
        self.enterContext(patch.object(sys, 'frozen', True, create=True))
        self.enterContext(patch.object(sys, '_MEIPASS', str(self.package), create=True))
        self.pair('launcher_update', lambda m: m.current_build(), self.current)

    def test_l12_package_version_resource(self):
        old = old_module('__init__')
        def version(m):
            # Execute the real top-level reader again with a relocated __file__.
            source = subprocess.check_output(['git', 'show', OLD+':freevideo_engine/__init__.py'], cwd=REPO) \
                if m is old else (REPO/'freevideo_engine/__init__.py').read_bytes()
            namespace = dict(__file__=str(self.package/'__init__.py'), __package__='freevideo_engine')
            exec(compile(source, namespace['__file__'], 'exec'), namespace)
            return namespace['__version__']
        self.pair('__init__', version, 'test-stamp')

    def test_l14_prepared_catalog_resource(self):
        from freevideo_engine import prepared_model
        expected = prepared_model.catalog()
        def scenario(m):
            with self.enterContext(ExitStack()) as stack:
                stack.enter_context(patch.object(m, 'CATALOG', self.package/'prepared_models.json'))
                return m.catalog()
        self.pair('prepared_model', scenario, expected)

    def test_l15_torch_catalog_resource(self):
        from freevideo_engine import torch_download
        self.resource_pair('torch_download', lambda m: m.catalog(), torch_download.catalog())

    def test_l16_probe_manifest_and_versions_resources(self):
        from freevideo_engine import network
        self.enterContext(patch.object(network, 'plan', return_value=dict(sources={})))
        def scenario(m):
            probe = m.Probe()
            probe.start(self.home)
            probe.thread.join(5)
            self.assertFalse(probe.thread.is_alive())
            self.assert_plain(probe.snapshot())
            return probe.snapshot()['status']
        self.resource_pair('download_settings', scenario, 'complete')

    def test_l17_notes_identity_and_version_resources(self):
        from freevideo_engine import release_notes
        self.pair('release_notes', lambda m: m.catalog(self.package), release_notes.catalog())
        self.put(self.package/'build-identity.json', self.current)
        self.pair('release_notes', lambda m: m.installed_details(self.package), release_notes.public_details(self.current))
        lp.io_path(self.package/'build-identity.json').unlink()
        self.pair('release_notes', lambda m: m.installed_details(self.package), dict(version='test-stamp'))

    def test_l18_guidance_and_cloud_resources(self):
        from freevideo_engine import model_guidance
        self.resource_pair('model_guidance', lambda m: m.links(), model_guidance.links())
        row = dict(publisher_approved=True, url='https://pan.quark.cn/s/local-fixture')
        self.put(self.package/'model_shares.json', dict(models=[row]))
        self.resource_pair('model_guidance', lambda m: m.cloud_models(), [row])

    def test_l19_sampling_catalog_resource(self):
        from freevideo_engine import prepared_model, sampling_assets
        expected = sampling_assets.tables()
        self.enterContext(patch.object(prepared_model, 'CATALOG', self.package/'prepared_models.json'))
        self.pair('sampling_assets', lambda m: m.tables(), expected)

    def test_l20_upgrade_budget_resource(self):
        from freevideo_engine import bootstrap, install_tuning, prepared_model, sampling_assets
        self.enterContext(patch.object(bootstrap, 'PACKAGE', self.package))
        # Empty rows isolate the catalog read; no model import/download/GPU.
        self.enterContext(patch.object(install_tuning, 'required_models', return_value=[]))
        self.enterContext(patch.object(prepared_model, 'files', return_value=[]))
        self.enterContext(patch.object(sampling_assets, 'install_files', return_value=[]))
        machine = dict(ready=True, model_root=str(self.root/'models'), encoder_model_root=str(self.root/'encoder'))
        self.pair('model_upgrade', lambda m: m.setup_download(self.root, machine, dict(directory='cache')), 0)

    def test_l21_network_model_spec_resource(self):
        from freevideo_engine import network
        self.resource_pair('network', lambda m: m.model_spec(), network.model_spec())

    def test_l22_font_enumeration_keeps_qt_path_plain(self):
        # Run create_ui through the actual glob; stop before building any UI.
        names = {'QtCore': ('QEvent','QObject','Property','QTimer','QUrl','Signal','Slot','Qt'),
                 'QtGui': ('QFont','QFontDatabase'), 'QtWidgets': ('QApplication','QFileDialog'),
                 'QtQml': ('QQmlApplicationEngine',), 'QtQuick': ('QQuickWindow','QSGRendererInterface'),
                 'QtQuickControls2': ('QQuickStyle',)}
        mocks = {}
        for name, attrs in names.items():
            module = types.ModuleType('PySide6.'+name)
            for attr in attrs:
                setattr(module, attr, Mock())
            mocks[module.__name__] = module
        self.enterContext(patch.dict(sys.modules, mocks))
        from freevideo_engine import windows_ux
        self.enterContext(patch.object(windows_ux, 'taskbar_identity'))
        seen = []
        fontdb = mocks['PySide6.QtGui'].QFontDatabase
        fontdb.addApplicationFont.side_effect = lambda path: seen.append(path) or 1
        fontdb.applicationFontFamilies.return_value = []
        # The first font call after the scan stops the UI: e6658457 sets the families, the current launcher registers each
        # language's order under a name of its own and then sets that one family (so it never reaches the icon).
        mocks['PySide6.QtGui'].QFont.return_value.setFamilies.side_effect = StopUI('after font scan')
        mocks['PySide6.QtGui'].QFont.return_value.setFamily.side_effect = StopUI('after font scan')
        def scenario(m):
            seen.clear()
            with self.assertRaises(StopUI):
                m.create_ui(Mock())
            self.assert_plain(seen)
            return seen.copy()
        self.resource_pair('modern_launcher', scenario, [str(self.package/'assets/fonts/test.otf')])


@unittest.skipIf(os.name == 'nt', '非 Windows 逐字节兼容性；Windows 由原生文件覆盖')
class NonWindowsParityTests(PortableFixture, unittest.TestCase):
    def test_update_paths_download_bytes_and_errors_match_e6658457(self):
        old = old_module('launcher_update')
        for module in (old, update):
            self.assertEqual(module.executable_path(self.home, self.candidate), self.target)
            with self.enterContext(ExitStack()) as stack:
                stack.enter_context(update_transfer(module, self.binary))
                stack.enter_context(patch.object(module.disk_space, 'free_bytes', return_value=2**30))
                result = module.download(self.candidate, self.home)
                self.assertEqual(os.fsencode(result), os.fsencode(self.target))
                self.assertEqual(result.read_bytes(), self.binary)
                self.assertTrue(module.verified(result, self.candidate['asset']))
            self.target.unlink()
        literal = Path('relative-' + chr(0xdcff))
        self.assertEqual(os.fsencode(lp.io_path(literal)), os.fsencode(literal))
        self.assertEqual(os.fsencode(lp.plain(literal)), os.fsencode(literal))

    def test_callback_settings_and_resources_match_e6658457(self):
        from freevideo_engine import beside_install, desktop, prepared_model
        self.put(self.home/'settings.json', dict(language='zh', root=str(self.root), reuse_models='literal'))
        self.assertEqual(self.desktop_settings(old_module('desktop')), self.desktop_settings(desktop))
        # Models that came later stand after those it had, and are marked: the rest is as it was.
        known, now = old_module('prepared_model').catalog(), prepared_model.catalog()
        added = {name: now['variants'].pop(name) for name in list(now['variants']) if name not in known['variants']}
        self.assertEqual(known, now)
        self.assertTrue(all(variant.get('beside') for variant in added.values()))
        self.assertEqual(set(added), set(beside_install.catalog()['models']) if beside_install.catalog()['repo'] else set())


class ErrorBehavior:
    def raise_same(self, error):
        @lp.plain_errors
        def fail():
            raise error
        try:
            fail()
        except BaseException as caught:
            self.assertIs(caught, error)
            return caught
        self.fail('did not raise')

    def test_oserror_identity_errno_winerror_and_fields(self):
        self.enterContext(patch.object(lp, 'is_windows', return_value=True))
        error = OSError(2, 'missing '+lp.PREFIX+'C:\\文件', lp.PREFIX+'C:\\文件')
        error.filename2 = lp.UNC_PREFIX+'server\\share\\文件'
        error.winerror = 3
        kind = type(error)
        self.raise_same(error)
        self.assertIs(type(error), kind)
        self.assertEqual((error.errno, error.winerror), (2, 3))
        self.assertEqual(error.filename, 'C:\\文件')
        self.assertEqual(error.filename2, '\\\\server\\share\\文件')
        self.assertNotIn(lp.PREFIX, str(error))

    def test_path_nested_args_and_notes(self):
        self.enterContext(patch.object(lp, 'is_windows', return_value=True))
        error = ValueError(Path(lp.PREFIX+'C:\\文件'), ([lp.PREFIX+'C:\\a', (lp.UNC_PREFIX+'server\\share\\b',)], 17))
        error.add_note('note '+lp.PREFIX+'C:\\文件')
        self.raise_same(error)
        self.assertIsInstance(error.args[0], Path)
        self.assertEqual(os.fspath(error.args[0]), 'C:\\文件')
        self.assertEqual(error.args[1], (['C:\\a', ('\\\\server\\share\\b',)], 17))
        self.assertEqual(error.__notes__, ['note C:\\文件'])

    def test_readonly_and_hostile_properties_never_replace_error(self):
        self.enterContext(patch.object(lp, 'is_windows', return_value=True))
        class ReadOnly(RuntimeError):
            @property
            def filename(self):
                return lp.PREFIX+'C:\\readonly'
            @property
            def strerror(self):
                raise RuntimeError('hostile getter')
            def __setattr__(self, name, value):
                if name == '__notes__':
                    raise KeyboardInterrupt('hostile setter')
                super().__setattr__(name, value)
        cause = ReadOnly(lp.PREFIX+'C:\\cause')
        error = ValueError(lp.PREFIX+'C:\\outer')
        error.__cause__ = cause
        self.raise_same(error)
        self.assertEqual(error.args, ('C:\\outer',))
        self.assertEqual(cause.args, ('C:\\cause',))
        self.assertIs(error.__cause__, cause)
        # Exercise the hostile setter with an existing note field.
        cause.__dict__['__notes__'] = [lp.PREFIX+'C:\\note']
        self.raise_same(cause)

    def test_shared_causes_context_cycles_terminate_and_keep_links(self):
        self.enterContext(patch.object(lp, 'is_windows', return_value=True))
        shared = OSError(5, lp.PREFIX+'C:\\shared')
        outer = ValueError(lp.PREFIX+'C:\\outer')
        middle = RuntimeError(lp.PREFIX+'C:\\middle')
        outer.__cause__, outer.__context__ = shared, middle
        middle.__cause__, middle.__context__ = shared, outer
        shared.__cause__ = outer
        self.raise_same(outer)
        self.assertIs(outer.__cause__, middle.__cause__)
        self.assertIs(shared.__cause__, outer)
        self.assertIs(middle.__context__, outer)
        self.assertEqual(shared.errno, 5)
        for error in (outer, middle, shared):
            self.assertNotIn(lp.PREFIX, str(error))

    def test_non_windows_does_not_read_or_assign_fields(self):
        self.enterContext(patch.object(lp, 'is_windows', return_value=False))
        touched = []
        class Watch(ValueError):
            def __setattr__(self, name, value):
                touched.append(('write', name))
                raise AssertionError('non-Windows assigned '+name)
            @property
            def filename(self):
                touched.append(('read', 'filename'))
                raise AssertionError('non-Windows read filename')
        error = Watch(Path(lp.PREFIX+'C:\\文件'), [lp.PREFIX+'C:\\nested'])
        args = error.args
        notes = [lp.PREFIX+'C:\\note']
        error.__dict__['__notes__'] = notes
        self.raise_same(error)
        self.assertIs(error.args, args)
        self.assertIs(error.__notes__, notes)
        self.assertEqual(touched, [])


@unittest.skipIf(os.name == 'nt', '在 POSIX 上模拟 Windows；真 Windows 由 *_windows.py 覆盖')
class PlainErrorTests(ErrorBehavior, unittest.TestCase):
    def test_old_cleaner_masks_readonly_cause_and_leaves_path_args(self):
        old = old_module('long_paths')
        self.enterContext(patch.object(old, 'is_windows', return_value=True))
        class ReadOnly(RuntimeError):
            @property
            def filename(self):
                return lp.PREFIX+'C:\\file'
        error = ValueError('outer')
        error.__cause__ = ReadOnly('cause')
        @old.plain_errors
        def fail():
            raise error
        with self.assertRaises(AttributeError):
            fail()
        error = ValueError(Path(lp.PREFIX+'C:\\file'))
        @old.plain_errors
        def path_error():
            raise error
        with self.assertRaises(ValueError) as caught:
            path_error()
        self.assertIn(lp.PREFIX, str(caught.exception))

    def test_three_manual_cleaners_identity_and_nonwindows_no_assignments(self):
        from freevideo_engine import comfy_launcher_runtime as runtime, desktop_shortcut as shortcut, installed_files
        for windows in (False, True):
            for entry in ('folder', 'console', 'shortcut'):
                with self.subTest(windows=windows, entry=entry), self.enterContext(ExitStack()) as stack:
                    stack.enter_context(patch.object(lp, 'is_windows', return_value=windows))
                    class ReadOnly(OSError):
                        @property
                        def filename(self):
                            return lp.PREFIX+'C:\\read-only'
                        def __setattr__(self, name, value):
                            if name == 'args' and not windows:
                                raise AssertionError('non-Windows assigned args')
                            super().__setattr__(name, value)
                    error = ReadOnly(2, lp.PREFIX+'C:\\problem')
                    error.winerror = 206
                    args = error.args
                    module = dict(shortcut=shortcut, console=runtime, folder=installed_files)[entry]
                    stack.enter_context(patch.object(module, 'resolved', side_effect=error))
                    if entry == 'shortcut':
                        stack.enter_context(patch.object(sys, 'frozen', True, create=True))
                    try:
                        if entry == 'folder':
                            installed_files.chosen('input')
                        elif entry == 'console':
                            controller = runtime.Controller.__new__(runtime.Controller)
                            controller.selection = dict(engine='input')
                            controller.attach_console(dict(console_log='input/log'))
                        else:
                            shortcut.launcher_target('engine', 'source')
                    except BaseException as caught:
                        self.assertIs(caught, error)
                    else:
                        self.fail('did not raise')
                    self.assertEqual((error.errno, error.winerror), (2, 206))
                    if windows:
                        self.assertNotIn(lp.PREFIX, str(error.args))
                    else:
                        self.assertIs(error.args, args)


@unittest.skipIf(os.name == 'nt', 'POSIX Windows simulation; run native long-path companions on Windows')
class MainAdvanceIOTests(PortableFixture, unittest.TestCase):
    """New a7b83731 entry points run on the existing >300-character fixture."""

    def assert_plain(self, *values):
        return super().assert_plain(values)

    def source(self, name, built_at=200):
        from freevideo_engine import desktop_runtime
        source = self.root / name
        for path in desktop_runtime.source_files(source):
            self.put(path, '# fixture\n')
        self.put(source / 'freevideo_engine/__init__.py', "__version__ = '0.3.26'\n")
        self.put(source / 'freevideo_engine/build-identity.json',
                 dict(self.current, product_version='0.3.26', built_at=built_at))
        return source

    def offline_fixture(self):
        from freevideo_engine import offline_packages
        old, new = self.source('engine/launcher/source/old', 100), self.source('launcher-source', 200)
        value = dict(schema_version=1, variant='rowwise', source_commit='old',
                     source=old.relative_to(self.root).as_posix(), python='python/python.exe',
                     comfy='ComfyUI', vdn='engine/vendor/vdn', model_root='models/base',
                     encoder_root='models/encoder', cache='models/edge/rowwise/cache', files=[])
        self.put(self.root / 'python/python.exe', b'python-fixture')
        self.put(self.root / 'portable.json', value)
        self.put(self.root / 'runtime.json', dict(schema_version=2, runtime_id=offline_packages.runtime_id()))
        return old, new, value

    def binding_fixture(self):
        old, new = self.source('old-code', 100), self.source('new-code', 200)
        python = self.root / 'engine/envs/unified/Scripts/python.exe'
        record = python.parent.parent / 'Lib/site-packages/freevideo_engine-0.3.dist-info/direct_url.json'
        self.put(python, b'python')
        self.put(record, dict(url=old.as_uri(), dir_info=dict(editable=True)))
        self.put(self.root / 'engine/tools/uv.exe', b'uv')
        machine = dict(python=str(python), comfy_python=str(python), source=str(old),
                       engine_version='0.3.25', system='Windows')
        self.put(self.root / 'engine/machine.json', machine)
        return old, new, python, record, machine

    def test_m01_release_and_launcher_stamp_cache(self):
        from freevideo_engine import desktop_runtime, desktop_shortcut, launcher_session
        source = self.source('source')
        stamp = source / 'freevideo_engine/build-identity.json'
        with self.simulate(desktop_runtime)[0]:
            expected = dict(product_version='0.3.26', built_at=200, version=self.current['version'])
            self.assertEqual(desktop_runtime.source_release(source), expected)
            first = launcher_session.Session.stamped(source, None)
            self.assertIs(launcher_session.Session.stamped(source, first), first)
            self.put(stamp, dict(self.current, product_version='0.3.26', built_at=300))
            second = launcher_session.Session.stamped(source, first)
            self.assertEqual(second[1]['built_at'], 300)
            self.assertNotEqual(first[0], second[0])
            self.assertEqual(desktop_shortcut.read_build(stamp)['built_at'], 300)
            self.assert_plain(first, second)

    def test_m02_local_licenses_title_notices_and_plain_links(self):
        from freevideo_engine import component_licenses as licenses
        texts = self.root / 'launcher-source/freevideo_engine/licenses/runtime'
        for name in ('NVIDIA-CUDA-EULA.txt', 'NVIDIA-cuDNN-SLA.txt', 'Intel-EULA-Developer-Tools.txt', licenses.NOTICES):
            self.put(texts / name, 'license fixture')
        self.put(self.root / 'models/edge/LICENSE', licenses.MODEL_TITLE + '\nfixture')
        self.put(self.root / 'models/base/LICENSE', 'unrelated license')
        value = dict(files=[dict(path=p) for p in ('cudart.dll', 'cudnn.dll', 'libiomp5.dll')])
        with self.simulate(licenses)[0], patch.object(licenses, 'TEXTS', texts):
            rows = licenses.bundle(self.root, value)
            self.assertEqual([r['key'] for r in rows], ['model', 'encoder', 'cuda', 'cudnn', 'intel', 'notices'])
            self.assertEqual(rows[0]['link'], str(self.root / 'models/edge/LICENSE'))
            for row in rows:
                self.assertTrue(licenses.file_exists(Path(row['link'])))
            self.assert_plain(rows)
            self.put(self.root / 'models/edge/LICENSE', 'another license')
            self.assertEqual(licenses.bundle(self.root, value)[0]['link'], licenses.MODEL_URL)

    def test_m03_real_distribution_detection(self):
        from freevideo_engine import comfy_launcher_runtime as runtime, runtime_libraries as libraries
        python = self.root / 'engine/envs/comfyui-key/Scripts/python.exe'
        site = python.parent.parent / 'Lib/site-packages'
        self.put(python, b'python')
        self.put(site / 'fixture_pkg-1.dist-info/METADATA', 'Name: fixture-pkg\nVersion: 1\n')
        self.put(site / 'fixture_pkg-1.dist-info/RECORD', 'fixture_pkg/data.bin,,3\nfixture_pkg/missing.bin,,1\n')
        self.put(site / 'fixture_pkg/data.bin', b'abc')
        with self.simulate(libraries)[0]:
            self.assertEqual(libraries.incomplete(python), ['fixture-pkg'])
            self.put(site / 'fixture_pkg/missing.bin', b'x')
            self.assertEqual(libraries.incomplete(python), [])
            self.put(site / 'fixture_pkg/data.bin', b'wrong-size')
            self.assertEqual(libraries.incomplete(python), ['fixture-pkg'])
            self.assertEqual(libraries.site_for(python), site)

    def test_m03b_cudnn_files_below_the_path_limit_are_read_and_hashed(self):
        import base64, hashlib
        from freevideo_engine import runtime_libraries as libraries
        data = b'cudnn fixture bytes'
        digest = 'sha256=' + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()
        name = 'cudnn_engines_runtime_compiled64_9.dll'
        site = self.root / 'engine/envs/comfyui-key/Lib/site-packages'
        python = site.parent.parent / 'Scripts/python.exe'
        self.put(python, b'python')
        self.put(site / 'torch-1.dist-info/METADATA', 'Name: torch\nVersion: 1\n')
        self.put(site / 'torch-1.dist-info/RECORD', 'torch/lib/%s,%s,%d\n' % (name, digest, len(data)))
        self.put(site / 'torch/lib' / name, data)
        self.assertGreater(len(str(site / 'torch/lib' / name)), 259)
        with self.simulate(libraries)[0]:
            found = libraries.check(site)
            self.assertEqual((found['checked'], found['changed'], found['unreadable']), (1, [], []))
            self.assertEqual(libraries.damaged(python), [])
            self.assertEqual(libraries.incomplete(python), [])
            self.assertEqual(libraries.installed_bytes(python, 'torch'), len(data))
            self.put(site / 'torch/lib' / name, b'another build of it')
            self.assertEqual(libraries.damaged(python), ['torch'])
            lp.io_path(site / 'torch/lib' / name).unlink()
            self.assertEqual(libraries.damaged(python), ['torch'])
            self.assertEqual(libraries.incomplete(python), ['torch'])

    def test_m04_offline_update_and_failed_start_restore_plain_source(self):
        from freevideo_engine import offline_packages, portable_launcher, portable
        old, new, value = self.offline_fixture()
        original_error = RuntimeError('failed start fixture')
        with self.simulate(offline_packages)[0]:
            controller = portable_launcher.PortableController(self.root, bundled=new)
            try:
                self.assertTrue(controller.engine_outdated())
                controller._inspect({})
                with patch.object(controller, '_launch', side_effect=original_error):
                    with self.assertRaises(RuntimeError) as caught:
                        controller._install(True)
                self.assertIs(caught.exception, original_error)
                self.assertEqual(portable.manifest(self.root), value)
                self.assertEqual(controller.source, old)
                self.assert_plain(controller.source, controller.selection, controller.state)
                self.assertTrue(controller.engine_outdated())
                code = offline_packages.rebind(self.root, new)
                self.assert_plain(code)
                self.assertEqual(portable.manifest(self.root)['source'], code.relative_to(self.root).as_posix())
                controller.bundle = portable.manifest(self.root)
                controller.source = code
                self.assertFalse(controller.engine_outdated())
            finally:
                controller.close()

    def test_m05_bound_metadata_switch_and_rollback_on_deep_paths(self):
        from freevideo_engine import engine_binding as binding, version_cleanup
        old, new, python, record, machine = self.binding_fixture()
        calls = []
        imported = [old]
        fail = [False]
        def run(command, **kwargs):
            self.assert_plain(command, kwargs)
            calls.append((command, kwargs))
            if command[0].endswith('uv.exe'):
                imported[0] = Path(command[-1])
                self.put(record, dict(url=imported[0].as_uri(), dir_info=dict(editable=True)))
                return subprocess.CompletedProcess(command, 0, '', '')
            failed = fail[0] and imported[0] == new
            return subprocess.CompletedProcess(command, int(failed),
                str(imported[0] / 'freevideo_engine/__init__.py') + '\n', 'fixture')
        with self.simulate(binding)[0]:
            self.assertEqual(binding.editable_source(record), old)
            self.assertEqual(binding.bound_source(python), old)
            self.assertEqual(version_cleanup.editable_sources(self.root / 'engine'), {str(old)})
            result = binding.rebind(self.root / 'engine', machine, new, run=run)
            self.assertEqual(result['source'], str(new))
            self.assertEqual(binding.bound_source(python), new)
            self.assertEqual(binding.pending(result, new), [])
            self.assert_plain(result, lp.io_path(self.root / 'engine/machine.json').read_text())
            binding.rebind(self.root / 'engine', result, old, run=run)
            before = lp.io_path(self.root / 'engine/machine.json').read_bytes()
            fail[0] = True
            with self.assertRaisesRegex(RuntimeError, 'Editable verification failed') as caught:
                binding.rebind(self.root / 'engine', machine, new, run=run)
            self.assert_plain(str(caught.exception), str(caught.exception.__cause__))
            self.assertEqual(binding.bound_source(python), old)
            self.assertEqual(lp.io_path(self.root / 'engine/machine.json').read_bytes(), before)
            self.assertTrue(calls)

    def test_m06_new_update_entries_authenticate_before_any_mutation(self):
        from freevideo_engine import engine_binding as binding, offline_packages, runtime_alias
        old, new, value = self.offline_fixture()
        for module, args in ((binding, (self.root / 'engine', {}, new)), (offline_packages, (self.root, new))):
            with self.subTest(module=module.__name__), self.simulate(module)[0]:
                before = lp.io_path(self.root / 'portable.json').read_bytes()
                with patch.object(module, 'checked_real_path', side_effect=runtime_alias.AliasUnavailable('invalid')) as authenticate:
                    with self.assertRaises(runtime_alias.AliasUnavailable):
                        module.rebind(*args)
                    authenticate.assert_called_once_with(args[0])
                self.assertEqual(lp.io_path(self.root / 'portable.json').read_bytes(), before)

    def test_m07_editable_workers_use_existing_view_and_default_process_runner(self):
        from freevideo_engine import engine_binding as binding, launch_view, processes
        old, new, python, record, machine = self.binding_fixture()
        view = launch_view.View(self.root, self.short)
        def bind(uv, executable, source, run, kept=False):
            run([str(uv), '--python', str(executable), '-e', str(source)], timeout=1)
        with self.simulate(binding)[0], patch.object(binding, 'windows', return_value=True), \
                patch.object(launch_view, 'for_engine', return_value=view), \
                patch.object(binding, '_bind', side_effect=bind), patch.object(processes, 'run') as run:
            result = binding.rebind(self.root / 'engine', machine, new)
            command = run.call_args.args[0]
            self.assertEqual(command, [str(self.short / 'engine/tools/uv.exe'), '--python',
                str(self.short / python.relative_to(self.root)), '-e', str(self.short / 'new-code')])
            self.assertEqual(launch_view.current(run.call_args.kwargs['env']), view)
            self.assert_plain(result, command, run.call_args.kwargs)

    def test_m08_model_identity_realpath_keeps_prefix_out_of_records(self):
        from freevideo_engine import model_repair as repair
        target = self.root / 'models/changed.bin'
        self.put(target, b'changed')
        self.short.symlink_to(self.root, target_is_directory=True)
        with self.simulate(repair)[0], patch.object(repair.os.path, 'realpath',
                return_value=lp.PREFIX + r'C:\installation\models'):
            identity = repair.identity(lp.io_path(target))
            self.assertEqual(identity['parent_realpath'], r'C:\installation\models')
            self.assert_plain(identity)
            repair.record(self.short, self.short / 'models/changed.bin', dict(sha256='a' * 64), identity)
            # The engine caller normally sees its alias; the identity itself must stay ordinary.
            self.assert_plain(repair.read(self.short))

    def test_m09_license_viewer_uses_alias_and_plain_shell_arguments(self):
        import subprocess
        from freevideo_engine import windows_ux as ux, launch_view
        from freevideo_engine.runtime_alias import AliasUnavailable
        view = launch_view.View(self.root, self.short)
        path = self.root / 'models/base/LICENSE'
        with self.simulate(ux)[0], patch.object(ux, 'windows', return_value=True), \
                patch.object(launch_view, 'for_engine', return_value=view) as chosen, \
                patch.object(subprocess, 'Popen') as popen, patch.object(os, 'startfile', create=True) as start:
            self.assertTrue(ux.open_text(lp.io_path(path), engine=self.root / 'engine'))
            # As on main: the viewer is started with the path alone.
            popen.assert_called_once_with(['notepad.exe', str(self.short / 'models/base/LICENSE')])
            chosen.assert_called_once_with(self.root / 'engine')
            self.assertTrue(ux.open_text(lp.io_path(path.with_suffix('.txt')), engine=self.root / 'engine'))
            start.assert_called_once_with(str(self.short / 'models/base/LICENSE.txt'))
            self.assert_plain(popen.call_args, start.call_args)
            # A text outside that installation, and an installation without a short folder, keep the path as given.
            popen.reset_mock()
            other = self.short.parent / 'elsewhere' / 'LICENSE'
            self.assertTrue(ux.open_text(other, engine=self.root / 'engine'))
            popen.assert_called_once_with(['notepad.exe', str(other)])
            popen.reset_mock()
            chosen.side_effect = AliasUnavailable('location')
            self.assertTrue(ux.open_text(lp.io_path(path), engine=self.root / 'engine'))
            popen.assert_called_once_with(['notepad.exe', str(path)])
            popen.reset_mock()
            chosen.reset_mock(side_effect=True)
            with patch.object(launch_view, 'current', return_value=None) as inherited:
                self.assertTrue(ux.open_text(path))
            chosen.assert_not_called(); inherited.assert_called_once_with()
            popen.assert_called_once_with(['notepad.exe', str(path)])

    def test_m10_launcher_update_reads_machine_with_extended_io(self):
        self.enterContext(patch('freevideo_engine.comfy_launcher_runtime.pictures_left', return_value=0))      # no real address is asked
        from freevideo_engine import comfy_launcher_runtime as runtime, engine_binding as binding
        old, new, python, record, machine = self.binding_fixture()
        self.put(self.root / 'engine/machine.json', dict(machine, source=str(new)))
        controller = runtime.Controller(new)
        controller.selection = dict(root=str(self.root / 'ComfyUI'), engine=str(self.root / 'engine'),
            source=str(new), python=str(python), url='http://127.0.0.1:8188', ready=True, separate=False)
        try:
            with self.simulate(runtime)[0], patch.object(runtime, 'deploy', return_value={}), \
                    patch.object(runtime, 'queue_busy', return_value=False), \
                    patch.object(controller, '_stop_server_for_setup'), patch.object(controller, '_connect'), \
                    patch.object(controller, 'ensure_shortcut'), patch.object(binding, '_bind'):
                controller._install(True)
                self.assertEqual(json.loads(lp.io_path(self.root / 'engine/machine.json').read_text())['source'], str(new))
                self.assert_plain(controller.state, controller.selection)
        finally:
            controller.close()

    def test_m11_resolved_requirement_path_is_safe_for_following_reads(self):
        from freevideo_engine import runtime_libraries as libraries
        requirement = self.root / 'ComfyUI/requirements.txt'
        self.put(requirement, '-r nested.txt\nfixture-pkg\n')
        self.put(requirement.with_name('nested.txt'), 'another-pkg>=1\n')
        with self.simulate(libraries)[0]:
            self.assertEqual(libraries._requirement_rows(requirement), ['fixture-pkg', 'another-pkg>=1'])



if __name__ == '__main__':
    unittest.main()
