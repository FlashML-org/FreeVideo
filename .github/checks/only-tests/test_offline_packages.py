"""Exercise actual ZIP imports and launcher reuse without downloads or a GPU."""
import hashlib
import errno
import json
import os
import shutil
from pathlib import Path
import sys
import tempfile
import unittest

from tests.long_path_test_support import posix_windows_simulation, host_is_windows
from unittest.mock import patch, Mock, PropertyMock
import zipfile
import zlib

from freevideo_engine import offline_packages as packs
from freevideo_engine.long_paths import io_path, plain
from freevideo_engine import model_repair
from freevideo_engine.launcher_session import Session
from freevideo_engine.launcher_settings import Store

ROOT = Path(__file__).resolve().parents[1]


# Macs take only int8 model packages (offline_packages.inspect_archive); other hosts keep the FP8 fixture.
VARIANT = 'int8_convrot' if sys.platform == 'darwin' else 'rowwise'


class OfflinePackageTests(unittest.TestCase):
    def test_a_folder_on_a_drive_that_is_gone_ends_with_a_reason(self):
        with patch.object(packs.Path, 'exists', return_value=False), patch.object(packs.disk_space, 'free_bytes', side_effect=FileNotFoundError('E:')) as asked:
            with self.assertRaises(FileNotFoundError):
                packs.room(Path('/gone/FreeVideo'), 1)
        asked.assert_called_once()

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_runtime_assembles_model_zip_with_renamed_library_files_by_content(self):
        from freevideo_engine import local_models
        runtime, _, model = self.components()
        root = Path(packs.import_archive(runtime, self.root / 'install')['root'])
        gpu = packs.import_archive(model, self.root / 'install')['root']
        library = self.root / 'library' / 'nested'; library.mkdir(parents=True)
        (library / 'renamed-config').write_bytes(b'{}')
        source = library / 'renamed-encoder'; source.write_bytes(b'encoder')
        # Different bytes of the right size must not be mistaken for a model.
        (library / 'weights.bin').write_bytes(b'X' * len(b'encoder'))
        with patch('freevideo_engine.model_transfer.download', side_effect=AssertionError('no download')):
            ready = packs.assemble(root, [gpu], ROOT, model_dirs=[str(library.parent)])
        target = ready / 'models/encoder/weights.bin'
        self.assertEqual(target.read_bytes(), b'encoder')
        if local_models.can_link(source, target.parent):
            self.assertTrue(os.path.samefile(source, target))
        self.assertEqual((library / 'weights.bin').read_bytes(), b'X' * len(b'encoder'))
        self.assertIn('models/encoder/weights.bin', packs.installed_models(root)[1])

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_runtime_library_copies_when_linking_is_unavailable(self):
        runtime, _, model = self.components()
        root = Path(packs.import_archive(runtime, self.root / 'install')['root'])
        gpu = packs.import_archive(model, self.root / 'install')['root']
        library = self.root / 'library'; library.mkdir()
        (library / 'a').write_bytes(b'{}'); (library / 'b').write_bytes(b'encoder')
        with patch('freevideo_engine.local_models.can_link', return_value=False):
            packs.assemble(root, [gpu], ROOT, model_dirs=[str(library)])
        self.assertEqual((root / 'models/encoder/weights.bin').read_bytes(), b'encoder')
        self.assertFalse(os.path.samefile(library / 'b', root / 'models/encoder/weights.bin'))

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_runtime_library_rejects_same_size_wrong_content_and_keeps_existing_models(self):
        runtime, _, model = self.components()
        root = Path(packs.import_archive(runtime, self.root / 'install')['root'])
        gpu = packs.import_archive(model, self.root / 'install')['root']
        library = self.root / 'library'; library.mkdir()
        (library / 'a').write_bytes(b'{}'); (library / 'b').write_bytes(b'XXXXXXX')
        with self.assertRaisesRegex(packs.MissingModels, '缺少文件'):
            packs.assemble(root, [gpu], ROOT, model_dirs=[str(library)])
        self.assertFalse((root / 'models/encoder/weights.bin').exists())
        (library / 'b').write_bytes(b'encoder')
        target = root / 'models/encoder/weights.bin'
        target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(b'changed')
        with self.assertRaises(packs.ReviewRequired) as review:
            packs.assemble(root, [gpu], ROOT, model_dirs=[str(library)])
        self.assertEqual(target.read_bytes(), b'changed')
        self.assertEqual((library / 'b').read_bytes(), b'encoder')
        packs.assemble(root, [gpu], ROOT, model_dirs=[str(library)], reviewed=review.exception.replace_models)
        self.assertEqual(target.read_bytes(), b'encoder')
        self.assertEqual(target.with_name(review.exception.replace_models[0]['keep_as']).read_bytes(), b'changed')
        self.assertEqual((library / 'b').read_bytes(), b'encoder')

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_installed_runtime_models_take_priority_over_external_libraries(self):
        rows = [packs.import_archive(p, self.root / 'install') for p in self.components()]
        root = packs.assemble(rows[0]['root'], [r['root'] for r in rows[1:]], ROOT)
        target = root / 'models/encoder/weights.bin'
        before = target.stat()
        # Re-import in place, then keep installed model receipts ahead of libraries.
        packs.import_archive(self.root / '环境.zip', self.root / 'install')
        with patch('freevideo_engine.local_models.scan_many', side_effect=AssertionError('installed first')):
            packs.assemble(root, [], ROOT, model_dirs=[str(self.root / 'unavailable')])
        self.assertEqual((target.stat().st_ino, target.stat().st_mtime_ns), (before.st_ino, before.st_mtime_ns))

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_directory_only_runtime_check_stays_offline_and_auto_fills_missing_packages(self):
        runtime, common, _ = self.components()
        root = Path(packs.import_archive(runtime, self.root / 'install')['root'])
        library = self.root / 'library'; library.mkdir()
        importer = packs.Importer()
        with patch.object(packs, 'download', return_value=root) as download:
            importer.prepare(root, [], ROOT, model_dirs=[str(library)])
            importer.thread.join(15)
            self.assertEqual(importer.state['status'], 'prepared', importer.state)
            self.assertTrue(download.call_args.kwargs['local_only'])
            self.assertFalse(download.call_args.args[2])  # Offline setup does not request all quality-level tables.
            self.assertEqual(download.call_args.kwargs['model_dirs'], [str(library)])
        package = packs.import_archive(common, self.root / 'install')['root']
        with patch.object(packs, 'download', return_value=root) as download:
            importer.prepare(root, [package], ROOT, model_dirs=[str(library)], download_missing=True, sampling_caches=False)
            importer.thread.join(15)
            self.assertFalse(download.call_args.kwargs['local_only'])
            self.assertIn(str(Path(package) / 'models'), download.call_args.kwargs['model_dirs'])
            self.assertEqual(download.call_args.args[2], False)
        with patch.object(packs, 'assemble', side_effect=ValueError('different models')), \
                patch.object(packs, 'download') as download:
            importer.prepare(root, [package], ROOT, model_dirs=[str(library)], download_missing=True)
            importer.thread.join(15)
            self.assertEqual(importer.state['status'], 'error')
            download.assert_not_called()

    def test_importer_nul_destination_finishes_with_original_error(self):
        archive = self.archive('模型.zip', {'models/a': b'A'})
        importer = packs.Importer()
        destination = str(self.root / 'invalid') + '\0destination'
        # Ask the host for the original invalid-name error (Windows may reject
        # this namespace before POSIX's embedded-null-byte check).
        with self.assertRaises((OSError, ValueError)) as original:
            packs.resolved(destination)
        detail = packs.plain_text(original.exception)
        with patch('threading.excepthook') as uncaught, patch.object(packs.logging, 'getLogger') as logger:
            importer.start([archive], destination)
            importer.thread.join(15)
        self.assertFalse(importer.busy)
        uncaught.assert_not_called()
        self.assertEqual(importer.state['status'], 'error')
        self.assertIn(detail, importer.state['error'])
        self.assertEqual(detail, importer.state['path_budget']['error'])
        logger.return_value.error.assert_called_once()

    def test_failure_record_swallows_its_ordinary_errors(self):
        error = OSError(errno.ENOSPC, 'original full disk', '/valid-byte-\udcff')
        for field in ('io_path', 'plain_text', 'write_reason'):
            with self.subTest(field=field), patch.object(packs, field, side_effect=ValueError('recording failed')), \
                    patch.object(packs.logging, 'getLogger', side_effect=RuntimeError('logger failed')):
                record = packs.failure_record(error, self.root)
                self.assertEqual(record, {} if field == 'write_reason' else dict(write_reasons=['disk']))
        from freevideo_engine import long_paths
        for root in (r'\\.\pipe\name', r'\\?\GLOBALROOT\Device'):
            with self.subTest(root=root), patch.object(long_paths, 'is_windows', return_value=True), \
                    patch.object(packs.logging, 'getLogger'):
                self.assertEqual(packs.failure_record(error, root), dict(write_reasons=['disk']))

    def test_importer_workers_keep_original_failure_when_recording_fails(self):
        archive = self.archive('模型.zip', {'models/a': b'A'})
        from freevideo_engine import long_paths
        # The namespace root is a relative name off Windows: anything made for it lands in the test's own folder.
        previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        for action, worker in (('start', 'archive_plan'), ('prepare', 'assemble'), ('download', 'download')):
            for failure in ('unwritable', 'encoding', 'namespace', 'record'):
                with self.subTest(action=action, failure=failure):
                    root = self.root / (action + '-' + failure)
                    if failure == 'namespace':
                        root = r'\\?\GLOBALROOT\Device'
                    original = OSError(errno.ENOSPC, 'original OS failure' + (' \udcff' if failure == 'encoding' else ''))
                    importer = packs.Importer()
                    mkdir = Path.mkdir
                    def guarded_mkdir(path, *args, **kwargs):
                        if failure == 'unwritable':
                            raise PermissionError(errno.EACCES, 'log directory is read-only', str(path))
                        return mkdir(path, *args, **kwargs)
                    from contextlib import ExitStack
                    with ExitStack() as stack:
                        uncaught = stack.enter_context(patch('threading.excepthook'))
                        stack.enter_context(patch.object(packs, worker, side_effect=original))
                        stack.enter_context(patch.object(Path, 'mkdir', guarded_mkdir))
                        stack.enter_context(patch.object(packs.logging, 'getLogger'))
                        stack.enter_context(patch.object(long_paths, 'is_windows', return_value=failure == 'namespace'))
                        if failure == 'record':
                            stack.enter_context(patch.object(packs, 'failure_record', side_effect=ValueError('recording failed')))
                        if action == 'start':
                            importer.start([archive], root)
                        elif action == 'prepare':
                            importer.prepare(root, [], ROOT)
                        else:
                            importer.download(root, ROOT, False)
                        importer.thread.join(15)
                    self.assertFalse(importer.busy)
                    uncaught.assert_not_called()
                    self.assertEqual(importer.state['status'], 'error')
                    self.assertIn(str(original), importer.state['error'])
                    self.assertNotIn('recording failed', importer.state['error'])

    def test_importer_final_guard_handles_failures_outside_package_catches(self):
        importer = packs.Importer()
        def paths():
            raise ValueError('original iteration failure')
            yield
        with patch('threading.excepthook') as uncaught, \
                patch.object(packs, 'failure_record', side_effect=ValueError('recording failed')):
            importer.start(paths(), self.root)
            importer.thread.join(15)
        self.assertFalse(importer.busy)
        uncaught.assert_not_called()
        self.assertEqual(importer.state['status'], 'error')
        self.assertEqual(importer.state['error'], 'original iteration failure')

    def test_failed_budget_keeps_plans_and_does_not_fail_import(self):
        archive = self.archive('模型.zip', {'models/a': b'A'})
        importer = packs.Importer()
        with patch.object(packs, 'import_budget', side_effect=ValueError('budget data unavailable')), \
                patch('threading.excepthook') as uncaught:
            importer.start([archive], self.root / 'install')
            importer.thread.join(15)
        self.assertFalse(importer.busy)
        uncaught.assert_not_called()
        self.assertEqual(importer.state['status'], 'complete')
        self.assertEqual(len(importer.state['packages']), 1)
        self.assertEqual(importer.state['path_budget'], dict(error='budget data unavailable'))
        self.assertEqual((Path(importer.state['packages'][0]['root']) / 'models/a').read_bytes(), b'A')

    @unittest.skipUnless(sys.platform.startswith('linux'), 'POSIX raw byte directory reproduction')
    def test_posix_byte_directory_import_matches_complete_3ce2199e(self):
        from tests.test_long_paths import baseline_result
        archive = self.archive('模型.zip', {'models/a': b'A'})
        destination = Path(os.fsdecode(os.fsencode(self.root) + b'/byte-\xff'))
        baseline = baseline_result("""
import json, shutil, threading
from pathlib import Path
from freevideo_engine.offline_packages import Importer
uncaught = []
threading.excepthook = lambda args: uncaught.append(str(args.exc_value))
importer = Importer()
destination = Path(sys.argv[4])
importer.start([sys.argv[3]], destination)
importer.thread.join(15)
print(json.dumps(dict(status=importer.state['status'], packages=len(importer.state['packages']),
    payload=(Path(importer.state['packages'][0]['root']) / 'models/a').read_bytes().hex(),
    busy=importer.busy, uncaught=uncaught)))
shutil.rmtree(destination)
""", archive, destination)
        importer = packs.Importer()
        with patch('threading.excepthook') as uncaught:
            importer.start([archive], destination)
            importer.thread.join(15)
        uncaught.assert_not_called()
        result = dict(status=importer.state['status'], packages=len(importer.state['packages']),
                      payload=(Path(importer.state['packages'][0]['root']) / 'models/a').read_bytes().hex(),
                      busy=importer.busy, uncaught=[])
        self.assertEqual(result, baseline)
        self.assertEqual(result, dict(status='complete', packages=1, payload='41', busy=False, uncaught=[]))
        self.assertEqual(packs.write_reason(OSError(errno.ENOSPC, 'full', str(destination)), windows=False), 'disk')

    def test_literal_tilde_zip_keeps_non_windows_path_semantics(self):
        archive = self.archive('~not_a_real_user.zip', {'models/a': b'A'})
        with patch.object(packs, 'io_path', wraps=packs.io_path), \
                patch('freevideo_engine.long_paths.is_windows', return_value=False):
            previous = os.getcwd()
            try:
                os.chdir(self.root)
                self.assertEqual(packs.inspect_archive(archive.name)['kind'], 'models')
            finally:
                os.chdir(previous)

    @posix_windows_simulation
    def test_import_names_overwrites_and_leftovers_match_3ce2199e(self):
        from tests.test_long_paths import baseline_module
        from tests.fake_long_paths import ExtendedFilesystem
        baseline = baseline_module('offline_packages')
        contents = {'models/first-long-model.bin': b'first', 'models/second-long-model.bin': b'second'}
        archive = self.archive('模型.zip', contents)
        snapshots = []
        for module, label in ((baseline, 'baseline'), (packs, 'current')):
            destination = self.root/label
            value = module.inspect_archive(archive)
            root = destination/'.freevideo-packages'/value['id']/'FreeVideo-Windows'
            (root/'models').mkdir(parents=True)
            # Baseline overwrites its own .importing spelling, leaves unrelated
            # short-looking files, and leaves neighbors of already complete files.
            for relative in contents:
                (root/(relative + '.importing')).write_bytes(b'preexisting')
            (root/'models/~123456789abc.importing').write_bytes(b'user data')
            stopped = [False]
            def progress(**event):
                if event['done'] > len(b'first'):
                    stopped[0] = True
            from contextlib import nullcontext
            with (ExtendedFilesystem(destination) if module is packs else nullcontext()):
                with self.assertRaises(InterruptedError):
                    module.import_archive(archive, destination, progress, lambda: stopped[0])
            def files():
                return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob('*') if p.is_file()}
            interrupted = files()
            first = root/'models/first-long-model.bin'
            timestamp = first.stat().st_mtime_ns
            (first.with_name(first.name + '.importing')).write_bytes(b'neighbor')
            with (ExtendedFilesystem(destination) if module is packs else nullcontext()):
                module.import_archive(archive, destination)
                module.import_archive(archive, destination)
            self.assertEqual(first.stat().st_mtime_ns, timestamp)
            completed = files()
            completed.pop(packs.VERIFIED)  # Timestamps vary between fixtures.
            snapshots.append((interrupted, completed))
        self.assertEqual(*snapshots)
        self.assertEqual(snapshots[0][0]['models/second-long-model.bin.importing'], b'second')
        self.assertEqual(snapshots[0][1]['models/first-long-model.bin.importing'], b'neighbor')
        self.assertEqual(snapshots[0][1]['models/~123456789abc.importing'], b'user data')

    def test_seventeen_short_names_and_existing_ancestor_directory_import(self):
        contents = {'models/a%02d' % n: bytes([n]) for n in range(17)}
        contents.update({'models/0/z': b'Z', 'models/a': b'A'})
        archive = self.archive('短名.zip', contents)
        value = packs.inspect_archive(archive)
        root = self.root/'install/.freevideo-packages'/value['id']/'FreeVideo-Windows'
        (root/'models/0').mkdir(parents=True)
        packs.import_archive(archive, self.root/'install')
        for name, data in contents.items():
            self.assertEqual((root/name).read_bytes(), data)

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime fixture')
    @unittest.skipIf(host_is_windows(), 'POSIX symlink-loop errors; Windows symlinks require privileges')
    def test_budget_symlink_loop_finishes_with_error_record_and_can_retry(self):
        archive = self.archive('模型.zip', {'models/a': b'A'})
        loop = self.root/'loop'
        loop.symlink_to(loop, target_is_directory=True)
        importer = packs.Importer()
        with self.assertLogs(packs.__name__, level='ERROR') as log, patch('threading.excepthook') as uncaught, \
                patch.object(packs, 'failure_record', wraps=packs.failure_record) as record:
            importer.start([archive], loop)
            importer.thread.join(15)
        self.assertFalse(importer.busy)
        uncaught.assert_not_called()
        record.assert_called_once()
        self.assertEqual(importer.state['status'], 'error')
        self.assertIn('loop', importer.state['error'])
        self.assertIn('loop', log.output[0])
        loop.unlink()
        loop.mkdir()
        importer.start([archive], loop)
        importer.thread.join(15)
        self.assertEqual(importer.state['status'], 'complete')

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime fixture')
    @posix_windows_simulation
    def test_separate_connect_after_import_and_assembly_uses_extended_io(self):
        from tests.fake_long_paths import ExtendedFilesystem
        from freevideo_engine import portable, comfy_launcher_runtime as runtime
        archives = self.components()
        destination = self.root/'extended-install'
        rows = [packs.import_archive(path, destination) for path in archives]
        root = packs.assemble(rows[0]['root'], [row['root'] for row in rows[1:]], ROOT)
        value = portable.manifest(root)
        source = root/value['source']
        engine = root/'engine'
        machine = dict(source=str(source), root=str(engine), python=str(root/value['python']), gpu_uuid='GPU-test')
        retained = []
        def connected(controller):
            controller.state = dict(status='open', url='http://127.0.0.1:8188')
        with ExtendedFilesystem(destination) as filesystem, patch.object(runtime.Controller, '_connect', connected):
            portable.connect(root, value, machine, on_controller=retained.append)
            self.assertNotIn(filesystem.prefix, str(retained[0].selection))
            self.assertNotIn('\\\\?\\', str(retained[0].selection))
            self.assertNotIn(filesystem.prefix, str(retained[0].terminal_sources()))
        for path in (source/'comfyui.json', engine/'launcher/installation.json'):
            self.assertNotIn(filesystem.prefix, path.read_text())
        self.assertTrue((engine/'.gitignore').exists())

    @posix_windows_simulation
    def test_session_ready_compatibility_and_diagnostics_read_ordinary_deep_inputs(self):
        import time
        from tests.fake_long_paths import ExtendedFilesystem
        from freevideo_engine import diagnostics
        session, controller = self.session()
        engine = self.root/'install/engine'
        engine.mkdir(parents=True)
        session.form['engine'] = str(engine)
        (engine/'machine.json').write_text('{"ready": true, "gpu_uuid": "GPU-test"}')
        logs = engine/'launcher/host-runs/run'
        logs.mkdir(parents=True)
        log = logs/'launcher.log'
        log.write_text('retained diagnostic detail')
        controller.terminal_sources.return_value = [('test', str(log))]
        output = engine/'report.zip'
        with ExtendedFilesystem(self.root/'install') as filesystem, \
                patch.object(diagnostics.subprocess, 'run', return_value=Mock(returncode=0, stdout='', stderr='')), \
                patch.object(diagnostics, 'nvidia_smi', return_value='nvidia-smi'), \
                patch.object(diagnostics, 'collect', wraps=diagnostics.collect) as collect:
            self.assertTrue(session._installation_ready())
            session.inspect_compatibility()
            self.assertTrue(session.compatibility['available'])
            from freevideo_engine.compatibility import Store as CompatibilityStore, installed_identity
            state = CompatibilityStore(engine).set(installed_identity(engine), 1, False)
            session.inspect_compatibility()
            self.assertEqual(session.compatibility['level'], state['level'])
            self.assertFalse(session.compatibility['automatic'])
            session.export_report(output)
            deadline = time.monotonic() + 15
            while session.report['status'] == 'running' and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(session.report['status'], 'complete', session.report)
            collect.assert_called_once()
            self.assertNotIn(filesystem.prefix, str(session.report))
        with zipfile.ZipFile(output) as archive:
            self.assertIn('installation/machine.json', archive.namelist())
            self.assertIn('retained diagnostic detail', archive.read('launcher/selected-0.log').decode())
            self.assertNotIn(filesystem.prefix, archive.read('manifest.json').decode())

    def test_failed_import_retry_keeps_checked_files_and_original_error_log(self):
        import errno
        archive = self.archive('模型.zip', {'models/first.bin': b'first', 'models/second.bin': b'second'})
        importer = packs.Importer()
        rename = packs.model_repair.rename_noreplace
        def fail_second(path, target):
            if Path(target).name == 'second.bin':
                raise OSError(errno.ENOSPC, 'original full disk detail', str(target))
            return rename(path, target)
        with patch.object(packs.model_repair, 'rename_noreplace', fail_second):
            importer.start([archive], self.root/'install')
            importer.thread.join(15)
        self.assertEqual(importer.state['status'], 'error')
        self.assertEqual(importer.state['write_reasons'], ['disk'])
        self.assertIn('[Errno 28]', importer.state['error'])
        self.assertIn('original full disk detail', (self.root/'install/.freevideo-packages/import-errors.log').read_text())
        value = packs.inspect_archive(archive)
        first = self.root/'install/.fv'/value['id'][:8]/'w/models/first.bin'
        timestamp = first.stat().st_mtime_ns
        # The identity receipt exists before payload writes, but no completed
        # file stamps are committed until the import finishes.
        self.assertEqual(packs.stamps(first.parents[1]), dict(package_id=value['id']))
        importer.start([archive], self.root/'install')
        importer.thread.join(15)
        self.assertEqual(importer.state['status'], 'complete')
        self.assertEqual(first.stat().st_mtime_ns, timestamp)

    def test_batch_budget_precedes_first_extraction_and_does_not_block(self):
        runtime, common, model = self.components()
        destination = self.root/('中文' * 35)/('中文' * 35)/('中文' * 35)
        events = []
        original_inspect, original_extract = packs.inspect_archive, packs.extract_archive
        def inspect(path):
            events.append(('inspect', Path(path).name))
            return original_inspect(path)
        def extract(plan, *args, **kwargs):
            events.append(('extract', plan['path'].name))
            return original_extract(plan, *args, **kwargs)
        importer = packs.Importer()
        with patch.object(packs, 'inspect_archive', inspect), patch.object(packs, 'extract_archive', extract):
            importer.start([runtime, common, model], destination)
            importer.thread.join(15)
        self.assertEqual([kind for kind, _ in events[:4]], ['inspect', 'inspect', 'inspect', 'extract'])
        self.assertTrue(importer.state['path_budget']['exceeds_limit'])
        self.assertEqual(importer.state['status'], 'complete')

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime fixture')
    @posix_windows_simulation
    # The private compiler is only used on Linux and Mac; this test runs the Windows long-path flow.
    @patch('freevideo_engine.comfy_environment.with_private_compiler', new=lambda root, env: env)
    def test_prefixed_import_assembly_verify_config_cleanup_and_publish(self):
        from tests.fake_long_paths import ExtendedFilesystem
        from freevideo_engine import portable, package_cleanup, file_ops
        from freevideo_engine.monitoring import save
        from freevideo_engine.hardware import Hardware, GiB
        runtime, common, model = self.components()
        destination = self.root/'install'
        with ExtendedFilesystem(destination) as filesystem:
            rows = [packs.import_archive(path, destination) for path in (runtime, common, model)]
            root = packs.assemble(rows[0]['root'], [r['root'] for r in rows[1:]], ROOT)
            prefixed = filesystem.io_path(root)
            value = portable.manifest(prefixed)
            portable.verify(prefixed, value)
            from freevideo_engine.local_models import library_roots
            self.assertEqual(library_roots([str(prefixed/'models')]), [str(root/'models')])
            self.assertNotIn(filesystem.prefix, str(portable.environment(prefixed, value, {})))
            from freevideo_engine.launcher_terminal import Tail
            log = prefixed/'engine/import-test.log'
            log.write_text('retained OS detail\n')
            tail = Tail()
            tail.select(filesystem.plain(log))
            self.assertIn('retained OS detail', tail.read(final=True))
            tail.clear()
            hardware = Hardware('RTX 4080 Laptop', (8, 9), 12*GiB, 10*GiB, 32*GiB, 20*GiB,
                                system='Windows', gpu_uuid='test-gpu')
            machine = portable.configuration(prefixed, value, hardware)
            save(prefixed/'engine/machine.json', machine)
            save(prefixed/'engine/encoder-paths.yaml', {'freevideo': {'base_path': machine['encoder_model_root']}})
            store = Store(self.root/'launcher')
            store.write({'offline_runtime': str(prefixed)}, 'zh')
            self.assertNotIn(filesystem.prefix, str(store.read()))
            for name in ('portable.json', 'engine/machine.json', 'engine/encoder-paths.yaml'):
                self.assertNotIn(filesystem.prefix, (prefixed/name).read_text())
            final = prefixed/'models/encoder/weights.bin'
            partial = final.with_name('staging')
            partial.write_bytes(b'new')
            with self.assertRaises(FileExistsError):
                file_ops.publish(partial, final)
            self.assertTrue(partial.exists())
            records = [dict(path=r['archive'], root=r['root'], kind=r['kind'],
                            bytes=r['archive_bytes'], mtime_ns=r['archive_mtime_ns']) for r in rows]
            offer = package_cleanup.archives(records, prefixed/'engine')
            self.assertEqual(len(offer['paths']), 3)
            result = package_cleanup.run(prefixed/'engine', running=[])
            self.assertNotIn(filesystem.prefix, str(result))
            self.assertTrue((prefixed/'runtime.json').exists())
            freed, removed, failed = package_cleanup.delete_archives(records, prefixed/'engine')
            self.assertEqual(len(removed), 3)
            self.assertGreater(freed, 0)
        operations = {op for op, name in filesystem.calls if name.startswith(filesystem.prefix)}
        self.assertTrue({'open', 'stat', 'scandir', 'mkdir', 'link', 'replace', 'unlink', 'rename'} <= operations)

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='FreeVideo 离线 ')
        self.addCleanup(directory.cleanup)
        # An import can go deeper than the system's path limit, where an ordinary removal cannot reach.
        self.addCleanup(lambda: [shutil.rmtree(child, ignore_errors=True) for child in io_path(directory.name).iterdir()])
        self.root = Path(directory.name)
        env = patch.dict(os.environ, FREEVIDEO_DOCUMENTS_HOME=str(self.root/'Documents'), FREEVIDEO_HOME='')
        env.start(); self.addCleanup(env.stop)
        # The Environment package flow is Windows'; Linux and Mac prepare their runtime themselves.
        runtime = patch('freevideo_engine.launcher_session.runtime_packages_supported', return_value=True)
        runtime.start(); self.addCleanup(runtime.stop)

    def archive(self, name, contents, *, variant='common', config=None, extra=None, identity=None):
        rows = [dict(path=key, bytes=len(value), sha256=hashlib.sha256(value).hexdigest())
                for key, value in contents.items()]
        if config is None:
            marker = 'offline-package.json'
            value = dict(schema_version=1, kind='models', variant=variant, files=rows)
        else:
            marker = 'runtime.json'
            value = dict(schema_version=2, files=rows, configuration=config,
                         **(identity or dict(dependency_id=packs.dependency_id(), runtime_id=packs.runtime_id())))
        out = self.root / name
        with zipfile.ZipFile(out, 'w') as z:
            for key, body in dict(contents, **{marker: json.dumps(value).encode()}, **(extra or {})).items():
                z.writestr(packs.PREFIX + key, body)
        return out

    def components(self, identity=None):
        common = {'models/base/config.json': b'{}', 'models/encoder/weights.bin': b'encoder'}
        model = {'models/edge/rowwise/cache/manifest.json': b'{}', 'models/edge/weights.bin': b'weights'}
        rows = [dict(path=key, bytes=len(value), sha256=hashlib.sha256(value).hexdigest())
                for key, value in dict(common, **model).items()]
        model['models/model-pack.json'] = json.dumps(dict(schema_version=1, variant=VARIANT, files=rows)).encode()
        config = dict(python='python/python.exe', comfy='ComfyUI', vdn='engine/vendor/vdn',
                      model_root='models/base', encoder_root='models/encoder')
        runtime = self.archive('环境.zip', {'python/python.exe': b'not executable',
            'ComfyUI/main.py': b'# fixture', 'ComfyUI/folder_paths.py': b'',
            'ComfyUI/comfy/sd.py': b'# encoder library', 'ComfyUI/utils/extra_config.py': b'# paths',
            'engine/vendor/vdn/config.py': b''}, config=config, identity=identity)
        return runtime, self.archive('公用.zip', common), self.archive('显卡.zip', model, variant=VARIANT)

    def session(self):
        controller = Mock(busy=False, state={}, selection=None, section=None)
        controller.restore.return_value = False
        controller.terminal_sources.return_value = []
        s = Session(ROOT, controller=controller, store=Store(self.root/'launcher'), smoke=True)
        s.edit('destination', str(self.root/'install'))
        return s, controller

    def assembled_release(self):
        from freevideo_engine.desktop_runtime import materialize_source
        from freevideo_engine.monitoring import save
        source = materialize_source(ROOT, self.root / 'launcher-source')
        save(source / 'freevideo_engine/build-identity.json', dict(product_version='0.3.25', built_at=200))
        rows = [packs.import_archive(p, self.root / 'install') for p in self.components()]
        models = [r['root'] for r in rows[1:]]
        runtime = packs.assemble(rows[0]['root'], models, source)
        model = json.loads((Path(models[1]) / 'models/model-pack.json').read_text())
        return runtime, models, source, model

    def files_snapshot(self, root):
        # An assembled runtime can reach below the system's path limit.
        root = io_path(root)
        return {p.relative_to(root).as_posix(): (p.read_bytes() if p.is_file() else None, p.stat().st_mtime_ns)
                for p in root.rglob('*')}

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_older_launcher_cannot_rebind_finish_assemble_or_download_and_changes_no_files(self):
        from freevideo_engine.comfy_launcher_runtime import OlderLauncher
        from freevideo_engine.monitoring import save
        runtime, models, source, model = self.assembled_release()
        config = packs.runtime_config(runtime)
        save(source / 'freevideo_engine/build-identity.json', dict(product_version='0.3.24', built_at=100))
        # Make a model absent, so an unguarded assemble would copy it before finish rejects the launcher.
        (runtime / 'models/encoder/weights.bin').unlink()
        before = self.files_snapshot(self.root)
        actions = [lambda: packs.finish(runtime, config, model, source), lambda: packs.rebind(runtime, source),
                   lambda: packs.assemble(runtime, models, source), lambda: packs.download(runtime, source, False)]
        for action in actions:
            with self.subTest(action=actions.index(action)), \
                    patch('freevideo_engine.desktop_runtime.materialize_source') as copy, \
                    patch('freevideo_engine.processes.popen') as process:
                with self.assertRaises(OlderLauncher):
                    action()
                copy.assert_not_called(); process.assert_not_called()
                self.assertEqual(self.files_snapshot(self.root), before)

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_finish_and_rebind_allow_same_newer_unstamped_and_missing_sources(self):
        from freevideo_engine.monitoring import save
        runtime, _, source, model = self.assembled_release()
        config = packs.runtime_config(runtime)
        stamp = 'freevideo_engine/build-identity.json'
        for operation in ('finish', 'rebind'):
            for identity in (dict(product_version='0.3.25', built_at=200),
                             dict(product_version='0.3.25', built_at=201),
                             dict(product_version='0.3.26', built_at=50), None):
                with self.subTest(operation=operation, identity=identity):
                    value = json.loads((runtime / 'portable.json').read_text())
                    installed = packs.inside(runtime, value['source'])
                    save(installed / stamp, dict(product_version='0.3.25', built_at=200))
                    if identity is None:
                        (source / stamp).unlink(missing_ok=True)
                    else:
                        save(source / stamp, identity)
                    code = (packs.rebind(runtime, source) if operation == 'rebind' else
                            packs.finish(runtime, config, model, source))
                    self.assertTrue(code.is_dir())
                    value = json.loads((runtime / 'portable.json').read_text())
                    bound = packs.inside(runtime, value['source'])
                    from freevideo_engine.desktop_runtime import source_release
                    self.assertEqual(source_release(bound), identity or {})
            # A missing installed stamp or missing directory cannot establish a downgrade.
            for existing in ('unstamped', 'missing'):
                with self.subTest(operation=operation, existing=existing):
                    value = json.loads((runtime / 'portable.json').read_text())
                    installed = packs.inside(runtime, value['source'])
                    (installed / stamp).unlink(missing_ok=True)
                    if existing == 'missing':
                        save(runtime / 'portable.json', dict(value, source='missing-source'))
                    save(source / stamp, dict(product_version='0.3.24', built_at=100))
                    if operation == 'rebind':
                        packs.rebind(runtime, source)
                    else:
                        packs.finish(runtime, config, model, source)

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_offline_downgrade_reaches_localized_session_card_without_raw_progress_detail(self):
        from freevideo_engine.monitoring import save
        from freevideo_engine.failure_details import launcher_failure
        runtime, models, source, _ = self.assembled_release()
        save(source / 'freevideo_engine/build-identity.json', dict(product_version='0.3.24', built_at=100))
        session, _ = self.session()
        self.addCleanup(session.close)
        before = self.files_snapshot(runtime)
        for action in ('prepare', 'download'):
            if action == 'prepare':
                session.importer.prepare(runtime, models, source)
            else:
                session.importer.download(runtime, source, False)
            session.importer.thread.join(15)
            self.assertFalse(session.importer.busy)
            session.tick()
            for language in ('zh-CN', 'en'):
                session.language = language
                snapshot = session.snapshot()
                with self.subTest(action=action, language=language):
                    self.assertEqual(snapshot['offline']['status'], 'error')
                    self.assertEqual(snapshot['offline']['detail'], '')
                    self.assertEqual(snapshot['failure']['kind'], 'older-launcher')
                    self.assertEqual(snapshot['failure'], launcher_failure(snapshot['error'], zh=language.startswith('zh')))
                    self.assertNotIn('nothing was changed', snapshot['failure']['detail'])
            self.assertEqual(self.files_snapshot(runtime), before)

    def imported_components(self):
        archives = self.components()
        rows = [packs.import_archive(path, self.root/'install') for path in archives]
        return Path(rows[0]['root']), [row['root'] for row in rows[1:]], archives

    def files(self):
        return {str(p.relative_to(self.root)): (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.root.rglob('*') if p.is_file()}

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_assembly_review_is_read_only_and_detects_size_and_digest_but_skips_hardlinks(self):
        runtime, models, _ = self.imported_components()
        wrong_size = runtime/'models/encoder/weights.bin'
        wrong_hash = runtime/'models/base/config.json'
        same = runtime/'models/edge/weights.bin'
        for path in (wrong_size, wrong_hash, same):
            path.parent.mkdir(parents=True, exist_ok=True)
        wrong_size.write_bytes(b'old encoder')
        wrong_hash.write_bytes(b'[]')
        os.link(Path(models[1])/'models/edge/weights.bin', same)
        before = self.files()
        with self.assertRaises(packs.ReviewRequired) as result:
            packs.assemble(runtime, models, ROOT)
        rows = result.exception.replace_models
        self.assertEqual({plain(row['path']) for row in rows}, {str(wrong_size), str(wrong_hash)})
        for row in rows:
            self.assertEqual(set(row), {'path', 'bytes', 'mtime_ns', 'st_dev', 'st_ino', 'parent_realpath',
                                       'expected_bytes', 'file', 'keep_as'})
        self.assertEqual(self.files(), before)
        self.assertFalse((runtime/'portable.json').exists())

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_confirmation_must_match_the_entire_current_list_before_any_rename(self):
        runtime, models, _ = self.imported_components()
        target = runtime/'models/encoder/weights.bin'
        target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(b'old')
        rows = sorted(packs.assembly_plan(runtime, models)['replace_models'], key=lambda row: row['path'])
        for approved in ([], rows + [dict(rows[0], path=str(target.with_name('extra.bin')))],
                         [dict(rows[0], expected_bytes=99)]):
            with self.subTest(approved=approved), self.assertRaisesRegex(ValueError, model_repair.CHANGED):
                packs.assemble(runtime, models, ROOT, reviewed=approved)
            self.assertEqual(target.read_bytes(), b'old')
            self.assertFalse(list(runtime.rglob('*.replaced-*')))
        target.write_bytes(b'new size')
        with self.assertRaisesRegex(ValueError, model_repair.CHANGED):
            packs.assemble(runtime, models, ROOT, reviewed=rows)
        self.assertFalse(list(runtime.rglob('*.replaced-*')))

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    @posix_windows_simulation
    def test_replacement_review_and_keep_work_on_prefixed_paths_and_show_plain_ones(self):
        from tests.fake_long_paths import ExtendedFilesystem
        destination = self.root/'install'
        with ExtendedFilesystem(destination) as filesystem:
            runtime, models, archives = self.imported_components()
            cached = io_path(models[0])/'models/encoder/weights.bin'
            cached.write_bytes(b'longer changed file')
            importer = packs.Importer()
            importer.start([archives[1]], destination); importer.thread.join(15)
            self.assertEqual(importer.state['status'], 'review', importer.state)
            self.assertEqual(importer.state['replace_models'][0]['location'], 'cache')
            self.assertNotIn(filesystem.prefix, str(importer.state['replace_models_text']))
            approved = importer.state['replace_models'][0]
            importer.confirm(); importer.thread.join(15)
            self.assertEqual(importer.state['status'], 'complete', importer.state)
            self.assertEqual(cached.read_bytes(), b'encoder')
            kept = cached.with_name(approved['keep_as'])
            self.assertEqual(kept.read_bytes(), b'longer changed file')
            target = io_path(runtime)/'models/encoder/weights.bin'
            target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(b'original')
            importer = packs.Importer()
            importer.prepare(runtime, models, ROOT); importer.thread.join(15)
            self.assertEqual(importer.state['status'], 'review', importer.state)
            self.assertNotIn(filesystem.prefix, str(importer.state['replace_models_text']))
            approved = importer.state['replace_models'][0]
            importer.confirm(); importer.thread.join(15)
            self.assertEqual(importer.state['status'], 'prepared', importer.state)
            self.assertNotIn(filesystem.prefix, importer.state['ready_root'])
            self.assertEqual(target.read_bytes(), b'encoder')
            kept = target.with_name(approved['keep_as'])
            self.assertEqual(kept.read_bytes(), b'original')

    def test_confirmed_assembly_keeps_original_and_cleanup_leaves_it(self):
        from freevideo_engine import package_cleanup
        runtime, models, _ = self.imported_components()
        target = runtime/'models/encoder/weights.bin'
        target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(b'original')
        importer = packs.Importer()
        importer.prepare(runtime, models, ROOT); importer.thread.join(120)
        self.assertFalse(importer.thread.is_alive(), 'Preparing did not finish within 2 minutes')
        self.assertEqual(importer.state['status'], 'review')
        approved = importer.state['replace_models'][0]
        for lang in ('en', 'zh'):
            self.assertEqual(importer.state['replace_models_text'][lang],
                             model_repair.review_lines([approved], zh=lang == 'zh', offline=True))
        importer.confirm(); importer.thread.join(120)
        self.assertFalse(importer.thread.is_alive(), 'Assembly did not finish within 2 minutes')
        self.assertEqual(importer.state['status'], 'prepared', importer.state)
        self.assertEqual(target.read_bytes(), b'encoder')
        kept = target.with_name(approved['keep_as'])
        self.assertEqual(kept.read_bytes(), b'original')
        package_cleanup.run(runtime/'engine')
        self.assertEqual(kept.read_bytes(), b'original')

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_file_replaced_just_before_retaining_stops_without_renaming(self):
        runtime, models, _ = self.imported_components()
        target = runtime/'models/encoder/weights.bin'
        target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(b'original')
        rows = packs.assembly_plan(runtime, models)['replace_models']
        def progress(**event):
            if event['detail'].startswith(model_repair.PROGRESS[0]):
                target.unlink(); target.write_bytes(b'new file')
        with self.assertRaisesRegex(ValueError, model_repair.FILE_CHANGED):
            packs.assemble(runtime, models, ROOT, progress, reviewed=rows)
        self.assertEqual(target.read_bytes(), b'new file')
        self.assertFalse(list(runtime.rglob('*.replaced-*')))

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    @posix_windows_simulation
    def test_write_failing_after_a_model_was_set_aside_puts_the_original_back(self):
        import errno
        runtime, models, _ = self.imported_components()
        target = runtime/'models/encoder/weights.bin'
        target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(b'original')
        rows = packs.assembly_plan(runtime, models)['replace_models']
        def failing(source, destination, progress):
            destination.write_bytes(b'half')  # A staged copy that ran out of space.
            raise OSError(errno.ENOSPC, 'No space left on device')
        with unittest.mock.patch.object(packs.os, 'link', side_effect=OSError(errno.EXDEV, 'another disk')), \
                unittest.mock.patch.object(packs, 'copy_progress', failing):
            with self.assertRaises(OSError):
                packs.assemble(runtime, models, ROOT, reviewed=rows)
        self.assertEqual(target.read_bytes(), b'original')
        self.assertFalse(list(runtime.rglob('*.replaced-*')))

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    @posix_windows_simulation
    def test_pausing_after_the_confirmation_stops_before_any_model_is_set_aside(self):
        runtime, models, _ = self.imported_components()
        target = runtime/'models/encoder/weights.bin'
        target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(b'original')
        rows = packs.assembly_plan(runtime, models)['replace_models']
        with self.assertRaises(InterruptedError):
            packs.assemble(runtime, models, ROOT, reviewed=rows, cancelled=lambda: True)
        self.assertEqual(target.read_bytes(), b'original')
        self.assertFalse(list(runtime.rglob('*.replaced-*')))
        self.assertFalse((runtime/'portable.json').exists())

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    @posix_windows_simulation
    def test_rollback_never_removes_a_file_it_did_not_create(self):
        runtime, models, _ = self.imported_components()
        target = runtime/'models/encoder/weights.bin'
        target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(b'original')
        rows = packs.assembly_plan(runtime, models)['replace_models']
        real = packs.place_model
        def failing(item, here, progress):
            if item[-1] != target:
                return real(item, here, progress)
            item[-1].write_bytes(b'someone else')  # Arrived between the rename and the placement.
            raise ValueError(model_repair.FILE_CHANGED)
        with unittest.mock.patch.object(packs, 'place_model', failing):
            with self.assertRaises(ValueError):
                packs.assemble(runtime, models, ROOT, reviewed=rows)
        self.assertEqual(target.read_bytes(), b'someone else')
        kept = list(runtime.rglob('*.replaced-*'))
        self.assertEqual([path.read_bytes() for path in kept], [b'original'])

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    @posix_windows_simulation
    def test_records_and_models_go_back_together_when_the_last_record_cannot_be_written(self):
        import errno
        runtime, models, _ = self.imported_components()
        target = runtime/'models/encoder/weights.bin'
        target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(b'user changed')
        (runtime/'engine').mkdir(exist_ok=True)
        records = {'portable.json': b'{"previous": "records"}', 'engine/portable-verified.json': b'{"previous": 1}'}
        for name, data in records.items():
            (runtime/name).write_bytes(data)
        rows = packs.assembly_plan(runtime, models)['replace_models']
        real = packs.save
        def failing(path, value, *args, **kwargs):
            if Path(path).name == 'portable-verified.json':
                raise OSError(errno.ENOSPC, 'No space left on device')
            return real(path, value, *args, **kwargs)
        with unittest.mock.patch.object(packs, 'save', failing):
            with self.assertRaises(OSError):
                packs.assemble(runtime, models, ROOT, reviewed=rows)
        self.assertEqual(target.read_bytes(), b'user changed')
        self.assertEqual({name: (runtime/name).read_bytes() for name in records}, records)
        self.assertFalse(list(runtime.rglob('*.replaced-*')))

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    @posix_windows_simulation
    def test_pause_during_the_keep_notice_stops_before_the_first_rename(self):
        runtime, models, _ = self.imported_components()
        target = runtime/'models/encoder/weights.bin'
        target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(b'original')
        rows = packs.assembly_plan(runtime, models)['replace_models']
        paused = []
        def progress(**event):
            if event.get('detail', '').startswith(model_repair.PROGRESS[0]):
                paused.append(True)
        with self.assertRaises(InterruptedError):
            packs.assemble(runtime, models, ROOT, progress, reviewed=rows, cancelled=lambda: len(paused) > 0)
        self.assertEqual(target.read_bytes(), b'original')
        self.assertFalse(list(runtime.rglob('*.replaced-*')))

    def test_paused_cache_import_does_not_set_the_old_file_aside(self):
        path = self.archive('cache.zip', {'models/encoder/a.bin': b'valid'})
        imported = packs.import_archive(path, self.root/'install')
        target = Path(imported['root'])/'models/encoder/a.bin'; target.write_bytes(b'original')
        rows = packs.archive_plan(path, self.root/'install')['replace_models']
        with self.assertRaises(InterruptedError):
            packs.import_archive(path, self.root/'install', reviewed=rows, cancelled=lambda: True)
        self.assertEqual(target.read_bytes(), b'original')
        self.assertFalse(list(target.parent.glob('*.replaced-*')))

    def test_cache_review_preflights_the_whole_batch_then_retains_and_reextracts(self):
        from freevideo_engine import package_cleanup
        for content in (b'longer changed file', b'WRONG'):
            with self.subTest(content=content):
                path = self.archive('cache.zip', {'models/encoder/a.bin': b'valid'})
                fresh = self.archive('fresh.zip', {'models/base/new.bin': b'new'})
                imported = packs.import_archive(path, self.root/'install')
                target = Path(imported['root'])/'models/encoder/a.bin'
                target.write_bytes(content)
                before = self.files()
                importer = packs.Importer()
                importer.start([fresh, path], self.root/'install'); importer.thread.join(15)
                self.assertEqual(importer.state['status'], 'review', importer.state)
                self.assertEqual(self.files(), before)
                rows = importer.state['replace_models']
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['location'], 'cache')
                importer.confirm(); importer.thread.join(15)
                self.assertEqual(importer.state['status'], 'complete', importer.state)
                self.assertEqual(target.read_bytes(), b'valid')
                kept = target.with_name(rows[0]['keep_as'])
                self.assertEqual(kept.read_bytes(), content)
                pack = Path(imported['root']).parent
                self.assertIsNone(package_cleanup.discard(pack, pack.parent))
                self.assertEqual(kept.read_bytes(), content)

    def test_batch_checks_room_again_before_each_package_is_extracted(self):
        first = self.archive('first.zip', {'models/base/a.bin': b'x' * 1000})
        second = self.archive('second.zip', {'models/base/b.bin': b'y' * 1000})
        # Both fit when checked up front; the second no longer fits once the first is in.
        free = iter([10**12, 10**12, 10**12, 0])
        with patch.object(packs.disk_space, 'free_bytes', side_effect=lambda path: next(free)):
            importer = packs.Importer()
            importer.start([first, second], self.root/'install'); importer.thread.join(15)
        self.assertEqual(importer.state['status'], 'error', importer.state)
        self.assertIn('磁盘空间不足', importer.state['error'])
        self.assertEqual([row['name'] for row in importer.state['packages']], ['first.zip'])

    def test_changed_cache_plan_is_rejected_before_extracting_or_retaining(self):
        path = self.archive('cache.zip', {'models/encoder/a.bin': b'valid'})
        imported = packs.import_archive(path, self.root/'install')
        target = Path(imported['root'])/'models/encoder/a.bin'; target.write_bytes(b'wrong size')
        rows = sorted(packs.archive_plan(path, self.root/'install')['replace_models'], key=lambda row: row['path'])
        for reviewed in ([], rows + [dict(rows[0], path=str(target.with_name('extra')))]):
            with self.assertRaisesRegex(ValueError, model_repair.CHANGED):
                packs.import_archive(path, self.root/'install', reviewed=reviewed)
        target.write_bytes(b'changed again')
        with self.assertRaisesRegex(ValueError, model_repair.CHANGED):
            packs.import_archive(path, self.root/'install', reviewed=rows)
        self.assertFalse(list(target.parent.glob('*.replaced-*')))

    def test_cache_replaced_just_before_retaining_stops_and_keeps_the_newcomer(self):
        path = self.archive('cache.zip', {'models/encoder/a.bin': b'valid'})
        imported = packs.import_archive(path, self.root/'install')
        target = Path(imported['root'])/'models/encoder/a.bin'; target.write_bytes(b'original')
        rows = packs.archive_plan(path, self.root/'install')['replace_models']
        def progress(**event):
            if event['detail'].startswith(model_repair.PROGRESS[0]):
                target.unlink(); target.write_bytes(b'newcomer')
        with self.assertRaisesRegex(ValueError, model_repair.FILE_CHANGED):
            packs.import_archive(path, self.root/'install', progress, reviewed=rows)
        self.assertEqual(target.read_bytes(), b'newcomer')
        self.assertFalse(list(target.parent.glob('*.replaced-*')))

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_optional_sampling_table_uses_the_same_review_and_keep_flow(self):
        runtime, models, _ = self.imported_components()
        name = packs.OPTIONAL_PREFIX + 'audio/table.bin'
        archive = self.archive('optional.zip', {name: b'table'})
        cache = packs.import_archive(archive, self.root/'install')['root']
        target = runtime/name; target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(b'WRONG TABLE')
        before = self.files()
        with self.assertRaises(packs.ReviewRequired) as review:
            packs.assemble(runtime, models+[cache], ROOT)
        self.assertEqual(self.files(), before)
        self.assertEqual(plain(review.exception.replace_models[0]['path']), str(target))
        packs.assemble(runtime, models+[cache], ROOT, reviewed=review.exception.replace_models)
        self.assertEqual(target.read_bytes(), b'table')
        self.assertEqual(target.with_name(review.exception.replace_models[0]['keep_as']).read_bytes(), b'WRONG TABLE')

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_environment_cache_changes_still_fail_without_offering_model_replacement(self):
        runtime, _, _ = self.components()
        imported = packs.import_archive(runtime, self.root/'install')
        target = Path(imported['root'])/'python/python.exe'; target.write_bytes(b'wrong runtime')
        before = self.files()
        with self.assertRaisesRegex(ValueError, '已有导入文件已改变，未覆盖'):
            packs.import_archive(runtime, self.root/'install')
        self.assertEqual(self.files(), before)

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_session_uses_offline_review_and_resumes_only_after_consent(self):
        runtime, models, _ = self.imported_components()
        target = runtime/'models/encoder/weights.bin'
        target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(b'original')
        s, controller = self.session()
        s.form.update(offline_runtime=str(runtime), offline_models=models, environment_method='manual', model_method='manual')
        s.page = 'models'; s.action('primary'); s.importer.thread.join(15); s.tick()
        self.assertEqual((s.page, s.snapshot()['status']), ('progress', 'review'))
        self.assertEqual(len(s.snapshot()['review']['replace_models']), 1)
        s.action('primary', False)  # The button is disabled until accepted; nothing runs, nothing is raised.
        self.assertEqual(s.snapshot()['status'], 'review')
        self.assertEqual(s.error, '')
        self.assertEqual(target.read_bytes(), b'original')
        with patch.object(s, 'activate_offline') as activate:
            s.action('primary', True); s.importer.thread.join(15); s.tick()
            activate.assert_called_once_with(str(runtime))
        controller.run.assert_not_called()
        s.close()

    def test_session_cache_confirmation_returns_to_the_import_page(self):
        path = self.archive('cache.zip', {'models/encoder/a.bin': b'valid'})
        s, _ = self.session()
        s.page = 'models'; s.import_packages([str(path)]); s.importer.thread.join(15); s.tick()
        target = Path(s.form['offline_models'][0])/'models/encoder/a.bin'; target.write_bytes(b'wrong')
        s.import_packages([str(path)]); s.importer.thread.join(15); s.tick()
        self.assertEqual((s.page, s.snapshot()['status']), ('progress', 'review'))
        s.action('primary', True); s.importer.thread.join(15); s.tick()
        self.assertEqual(s.page, 'models')
        self.assertEqual(target.read_bytes(), b'valid')
        self.assertEqual(len(s.form['offline_models']), 1)
        s.close()

    def test_editing_settings_discards_offline_review_and_never_executes_the_old_plan(self):
        path = self.archive('cache.zip', {'models/encoder/a.bin': b'valid'})
        s, _ = self.session()
        s.import_packages([str(path)]); s.importer.thread.join(15); s.tick()
        target = Path(s.form['offline_models'][0])/'models/encoder/a.bin'; target.write_bytes(b'wrong')
        s.import_packages([str(path)]); s.importer.thread.join(15); s.tick()
        self.assertEqual(s.snapshot()['status'], 'review')
        s.edit('destination', str(self.root/'different'))
        self.assertEqual(s.importer.state['status'], 'idle')
        self.assertIsNone(s.importer.pending)
        self.assertEqual(target.read_bytes(), b'wrong')
        self.assertFalse(list(target.parent.glob('*.replaced-*')))
        s.close()

    def test_this_version_is_a_runtime_the_offline_installations_are_known_for(self):
        """Any word more in bootstrap_versions.json, dependencies.json or the constraints is another runtime: then no offline
        package fits and no offline installation gets the update. When a package really changed, both tables get the new one."""
        self.assertIn(packs.runtime_id(), packs.SERVING_RUNTIMES)

    def test_runtime_identity_ignores_model_rows_but_not_runtime_pins(self):
        tree = self.root/'tree'
        for name in ('freevideo_engine/dependencies.json', 'freevideo_engine/bootstrap_versions.json',
                     'constraints/windows-portable.txt'):
            (tree/name).parent.mkdir(parents=True, exist_ok=True)
            (tree/name).write_bytes((ROOT/name).read_bytes())
        with patch.object(packs, '__file__', str(tree/'freevideo_engine/offline_packages.py')):
            runtime, dependency = packs.runtime_id(), packs.dependency_id()
            path = tree/'freevideo_engine/dependencies.json'
            value = json.loads(path.read_text(encoding='utf-8'))
            value['models']['added_table'] = dict(repo='fixture', revision='new')
            path.write_text(json.dumps(value, indent=2), encoding='utf-8')
            self.assertNotEqual(packs.dependency_id(), dependency)
            self.assertEqual(packs.runtime_id(), runtime)
            constraints = tree/'constraints/windows-portable.txt'
            constraints.write_text(constraints.read_text(encoding='utf-8') + 'extra-package==1.0\n', encoding='utf-8')
            self.assertNotEqual(packs.runtime_id(), runtime)

    def test_the_environment_zip_already_shared_still_fits(self):
        # The Environment ZIP once shared on the Quark share came with the 0.3.5 bundle; earlier ZIPs predate the
        # reference-audio model row that made the whole-file check refuse them.
        shared = 'ea87a269c0fafa5446d9d1c501c5accc3f1f1f6970ad6fa5d6d725fde33a9593'
        earlier = 'f8f960e68e4c6caac38ded62c87133097dc39e726e0918352460a5ae81397378'
        for identity in (shared, earlier):
            receipt = dict(schema_version=2, dependency_id=identity)
            legacy = packs.EARLIER_RUNTIMES[identity]
            with patch.object(packs, 'runtime_id', return_value=legacy):
                self.assertTrue(packs.runtime_fits(receipt))
            # New node packages change the runtime: its older ZIP must keep its own identity.
            with patch.object(packs, 'runtime_id', return_value='0' * 64):
                self.assertEqual(packs.runtime_fits(receipt), '0' * 64 == legacy)
            # The one made before the PyAV update is accepted on purpose, by the current runtime id.
            self.assertEqual(packs.runtime_fits(receipt), legacy in (packs.runtime_id(),
                                                                     *packs.ACCEPTED_RUNTIMES.get(packs.runtime_id(), ())))
        self.assertTrue(packs.runtime_fits(dict(schema_version=2, dependency_id=packs.dependency_id(),
                                               runtime_id=packs.runtime_id())))
        self.assertFalse(packs.runtime_fits(dict(schema_version=2, dependency_id='0'*64)))
        self.assertFalse(packs.runtime_fits(dict(schema_version=1, runtime_id=packs.runtime_id())))

    def test_constraint_files_keep_lf_on_every_checkout(self):
        # dependency_id() hashes these files byte for byte: a CRLF checkout on Windows
        # would give another id than the one earlier Environment ZIPs recorded.
        attributes = Path(packs.__file__).resolve().parents[1] / '.gitattributes'
        if not attributes.is_file():
            self.skipTest('not a git checkout')
        self.assertIn('constraints/*.txt text eol=lf', attributes.read_text(encoding='utf-8').splitlines())

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_an_earlier_environment_zip_imports_and_assembles(self):
        shared = 'f8f960e68e4c6caac38ded62c87133097dc39e726e0918352460a5ae81397378'
        with patch.object(packs, 'runtime_id', return_value=packs.EARLIER_RUNTIMES[shared]):
            runtime, common, model = self.components(identity=dict(dependency_id=shared))
            rows = [packs.import_archive(p, self.root/'install') for p in (runtime, common, model)]
            root = packs.assemble(rows[0]['root'], [r['root'] for r in rows[1:]], ROOT)
        self.assertEqual((root/'models/encoder/weights.bin').read_bytes(), b'encoder')

    @unittest.skipIf(sys.platform == 'darwin', 'Windows portable runtime is not supported on Mac')
    def test_an_environment_zip_for_another_runtime_is_skipped_and_the_rest_installs_automatically(self):
        runtime, common, model = self.components(identity=dict(dependency_id='0'*64, runtime_id='1'*64))
        with self.assertRaises(packs.RuntimeMismatch):
            packs.import_archive(runtime, self.root/'install')
        s, controller = self.session()
        s.edit('environment_method', 'manual')
        s.import_packages([str(runtime), str(common), str(model)])
        s.importer.thread.join(15); s.tick()
        self.assertEqual(s.importer.state['status'], 'complete', s.error)
        self.assertEqual(s.error, '')
        self.assertEqual(s.form['environment_method'], 'auto')
        self.assertFalse(s.form['offline_runtime'])
        self.assertEqual(s.form['model_method'], 'manual')
        self.assertEqual(len(s.form['model_dirs']), 2)
        self.assertIn('自动安装', s.snapshot()['offline']['detail'])
        s.action('primary')
        self.assertEqual(s.page, 'models')
        with patch.object(s.importer, 'prepare') as assemble:
            s.action('primary')
        assemble.assert_not_called()
        controller.run.assert_called_once_with('inspect', dict(s.form, token='', sampling_caches=False))
        s.close()

    @unittest.skipIf(sys.platform == 'darwin', 'Windows portable runtime is not supported on Mac')
    def test_an_imported_runtime_that_no_longer_fits_after_an_update_falls_back_to_automatic(self):
        runtime, common, model = self.components()
        s, controller = self.session()
        s.edit('environment_method', 'manual')
        s.import_packages([str(runtime), str(common), str(model)])
        s.importer.thread.join(15); s.tick()
        self.assertTrue(s.form['offline_runtime'])
        s.page = 'models'
        with patch.object(packs, 'runtime_id', return_value='2'*64):
            s.action('primary')
            s.importer.thread.join(15); s.tick()
        self.assertEqual(s.form['environment_method'], 'auto')
        self.assertFalse(s.form['offline_runtime'])
        self.assertEqual(len(s.form['model_dirs']), 2)
        self.assertEqual(s.page, 'models', s.error)
        s.action('primary')
        controller.run.assert_called_once_with('inspect', dict(s.form, token='', sampling_caches=False))
        s.close()

    def test_one_bad_zip_does_not_stop_the_others(self):
        bad = self.archive('坏.zip', {'models/../escape': b'bad'})
        good = self.archive('公用.zip', {'models/a.bin': b'valid'})
        s, _ = self.session()
        s.import_packages([str(bad), str(good)])
        s.importer.thread.join(15); s.tick()
        self.assertEqual(s.importer.state['status'], 'error')
        self.assertIn('坏.zip', s.error)
        self.assertEqual(len(s.form['model_dirs']), 1)
        s.close()

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_import_resume_combine_and_reuse_current_engine_without_running_archive_code(self):
        runtime, common, model = self.components()
        progress = []
        rows = [packs.import_archive(p, self.root/'install', lambda **r: progress.append(r))
                for p in (runtime, common, model)]
        self.assertEqual(packs.import_archive(common, self.root/'install'), rows[1])
        root = packs.assemble(rows[0]['root'], [r['root'] for r in rows[1:]], ROOT)
        from freevideo_engine.portable import manifest, verify
        value = manifest(root)
        verify(root, value)
        self.assertEqual(value['variant'], 'rowwise')
        self.assertTrue(io_path(root/value['source']/'freevideo_engine/modern_launcher.py').is_file())
        self.assertEqual((root/'models/encoder/weights.bin').read_bytes(), b'encoder')
        self.assertFalse((root/'FreeVideo.exe').exists())
        # The first event names the ZIP before its size is read; every later one counts bytes.
        self.assertIsNone(progress[0]['total'])
        self.assertTrue(all(r['done'] <= r['total'] for r in progress[1:] if r['total'] is not None))
        # Once assembled, a cleaned or omitted component still counts through
        # the installation ledger; selecting its ZIP again is unnecessary.
        from freevideo_engine import network
        with patch.object(network, 'hash_file', side_effect=AssertionError('installed models are unchanged')):
            self.assertEqual(packs.assemble(rows[0]['root'], [rows[2]['root']], ROOT), root)
        # A file no package brings and the installation no longer holds is still named.
        (root/'models/encoder/weights.bin').unlink()
        with self.assertRaisesRegex(ValueError, '缺少文件'):
            packs.assemble(rows[0]['root'], [rows[2]['root']], ROOT)

    def assembled_and_cleaned(self):
        """An assembled installation after its first start: package folders removed, files verified."""
        import shutil
        from freevideo_engine.portable import manifest, verify
        runtime, common, model = self.components()
        rows = [packs.import_archive(p, self.root/'install') for p in (runtime, common, model)]
        root = packs.assemble(rows[0]['root'], [r['root'] for r in rows[1:]], ROOT)
        verify(root, manifest(root))
        # Package cleanup removes each package's own folder once the installation holds its files.
        for row in rows[1:]:
            shutil.rmtree(Path(row['root']).parent)
        return root, common, [r['root'] for r in rows[1:]]

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_importing_one_package_again_after_cleanup_repairs_only_its_changed_file(self):
        from freevideo_engine.portable import manifest, verify
        root, common, saved = self.assembled_and_cleaned()
        weights = root/'models/edge/weights.bin'; inode = weights.stat().st_ino
        encoder = root/'models/encoder/weights.bin'
        encoder.unlink(); encoder.write_bytes(b'a different encoder')
        again = packs.import_archive(common, self.root/'install')
        # The launcher still lists the removed folders; only the re-imported one exists.
        models = saved + ([again['root']] if again['root'] not in saved else [])
        # A file the receipt no longer vouches for is read once; a different one is
        # kept and reviewed, never written over, even when the inventory names its path.
        with self.assertRaises(packs.ReviewRequired) as review:
            packs.assemble(Path(root), models, ROOT)
        self.assertEqual([Path(plain(row['path'])) for row in review.exception.replace_models], [encoder])
        packs.assemble(Path(root), models, ROOT, reviewed=review.exception.replace_models)
        self.assertEqual(encoder.read_bytes(), b'encoder')
        self.assertEqual([path.read_bytes() for path in encoder.parent.glob('weights.bin.replaced-*')],
                         [b'a different encoder'])
        self.assertEqual(weights.stat().st_ino, inode)  # other models stay as installed
        value = manifest(root)
        verify(root, value)
        self.assertEqual({row['path'] for row in value['files'] if row['path'].startswith('models/')},
                         {'models/base/config.json', 'models/encoder/weights.bin',
                          'models/edge/rowwise/cache/manifest.json', 'models/edge/weights.bin'})

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_importing_again_after_cleanup_with_nothing_different_changes_nothing(self):
        root, common, saved = self.assembled_and_cleaned()
        before = {path: path.stat().st_ino for path in Path(root, 'models').rglob('*') if path.is_file()}
        again = packs.import_archive(common, self.root/'install')
        packs.assemble(Path(root), [again['root']], ROOT)
        self.assertEqual({path: path.stat().st_ino for path in Path(root, 'models').rglob('*') if path.is_file()}, before)
        # A file the installation no longer holds and no package brings is named.
        (Path(root)/'models/edge/weights.bin').unlink()
        with self.assertRaisesRegex(ValueError, '还需导入「视频模型」包'):
            packs.assemble(Path(root), [again['root']], ROOT)

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_an_assembled_offline_installation_imports_next_to_its_environment_and_reviews(self):
        root, common, saved = self.assembled_and_cleaned()
        s, controller = self.session()
        # After its first start the setup form names the installation's ComfyUI as an existing one.
        s.form.update(new_comfy=False, comfy=str(Path(root)/'ComfyUI'), engine=str(Path(root)/'engine'),
                      environment_method='manual', model_method='manual', offline_runtime=str(root),
                      offline_models=list(saved))
        self.assertEqual(s.offline_installation(), Path(root).resolve())
        with patch.object(s.importer, 'start') as start:
            s.import_packages([str(common)])
        self.assertEqual(start.call_args.args[1], (self.root/'install').resolve())  # never inside the installation
        s.page = 'models'
        with patch.object(s.importer, 'prepare') as prepare:
            s.action('primary')
        prepare.assert_called_once_with(str(root), list(saved), s.source)
        controller.run.assert_not_called()
        # Another engine than the installation's own keeps the usual setup path.
        s.form['engine'] = str(self.root/'elsewhere'/'FreeVideo-engine')
        self.assertIsNone(s.offline_installation())
        s.close()

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_an_installation_made_from_an_earlier_environment_still_takes_models(self):
        root, common, saved = self.assembled_and_cleaned()
        again = packs.import_archive(common, self.root/'install')
        was = packs.runtime_id()
        with patch.object(packs, 'runtime_id', return_value='1' * 64), patch.dict(packs.ACCEPTED_RUNTIMES, clear=True):
            with patch.dict(packs.SERVING_RUNTIMES, {'1' * 64: (was,)}, clear=True):
                self.assertEqual(packs.assembly_plan(root, [again['root']])['placements'], [])
                portable = root/'portable.json'
                kept = portable.read_bytes()
                portable.unlink()           # a new import, not an installation in use: only this version's own
                with self.assertRaises(packs.RuntimeMismatch):
                    packs.assembly_plan(root, [again['root']])
                portable.write_bytes(kept)
            with patch.dict(packs.SERVING_RUNTIMES, clear=True), self.assertRaises(packs.RuntimeMismatch):
                packs.assembly_plan(root, [again['root']])

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_reimport_trusts_unchanged_installed_models_and_counts_their_bytes(self):
        from freevideo_engine import network
        root, common, _ = self.assembled_and_cleaned()
        again = packs.import_archive(common, self.root/'install')
        events = []
        with patch.object(network, 'hash_file', wraps=network.hash_file) as hashed:
            plan = packs.assembly_plan(root, [again['root']], lambda **event: events.append(event))
        self.assertEqual(plan['placements'], [])
        self.assertEqual(plan['replace_models'], [])
        self.assertEqual(events[-1]['done'], sum(row['bytes'] for row in plan['model']['files']))
        self.assertEqual(events[-1]['done'], events[-1]['total'])
        self.assertTrue(all(0 <= event['done'] <= event['total'] for event in events))
        self.assertFalse(any(Path(call.args[0]).is_relative_to(root/'models/edge')
                             for call in hashed.call_args_list))

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_reimport_does_not_trust_installed_models_without_a_matching_verification_record(self):
        from freevideo_engine import network
        root, common, _ = self.assembled_and_cleaned()
        again = packs.import_archive(common, self.root/'install')
        ledger = root/'engine/portable-verified.json'
        original = json.loads(ledger.read_text(encoding='utf-8'))
        name = 'models/edge/weights.bin'
        record = original[name]
        cases = {'missing': None, 'invalid-json': '{', 'not-a-dict': '[]',
                 'missing-entry': json.dumps({}), 'invalid-entry': json.dumps({name: []})}
        for field, value in (('sha256', '0'*64), ('bytes', record['bytes']+1),
                             ('mtime_ns', record['mtime_ns']+1)):
            cases[field] = json.dumps(dict(original, **{name: dict(record, **{field: value})}))
        for case, body in cases.items():
            with self.subTest(case=case):
                if body is None:
                    ledger.unlink(missing_ok=True)
                else:
                    ledger.write_text(body, encoding='utf-8')
                before = self.files()
                # A missing record is no evidence, and no installed payload is read to make up for it.
                with patch.object(network, 'hash_file', side_effect=AssertionError('no payload read')):
                    with self.assertRaisesRegex(ValueError, '还需导入「视频模型」包，缺少文件：models/'):
                        packs.assembly_plan(root, [again['root']])
                self.assertEqual(self.files(), before)  # planning never rewrites the ledger

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_reimport_refuses_missing_or_corrupt_unprovided_models_without_writing(self):
        root, common, _ = self.assembled_and_cleaned()
        again = packs.import_archive(common, self.root/'install')
        weights = root/'models/edge/weights.bin'
        initial = weights.stat()
        for content in (None, b'WEIGHTS', b'longer incorrect weights'):
            with self.subTest(content=content):
                weights.unlink(missing_ok=True)
                if content is not None:
                    weights.write_bytes(content)
                    os.utime(weights, ns=(initial.st_atime_ns, initial.st_mtime_ns+10**9))
                before = self.files()
                with self.assertRaisesRegex(ValueError, '还需导入「视频模型」包，缺少文件：models/edge/weights.bin'):
                    packs.assemble(root, [again['root']], ROOT)
                self.assertEqual(self.files(), before)
                self.assertFalse(list(root.rglob('*.replaced-*')))

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_installed_inventory_keeps_only_model_rows_and_the_installed_variant(self):
        root, _, _ = self.assembled_and_cleaned()
        found, verified = packs.installed_models(root)
        self.assertEqual(found['variant'], VARIANT)
        self.assertEqual({row['path'] for row in found['files']},
                         {'models/base/config.json', 'models/encoder/weights.bin',
                          'models/edge/rowwise/cache/manifest.json', 'models/edge/weights.bin'})
        self.assertEqual(set(verified), {row['path'] for row in found['files']})
        # An inventory with a row that is not a file record is refused as a whole.
        value = json.loads((root/'portable.json').read_text(encoding='utf-8'))
        value['files'] += ['invalid row']
        (root/'portable.json').write_text(json.dumps(value), encoding='utf-8')
        self.assertEqual(packs.installed_models(root), (None, {}))

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_reimport_without_a_usable_installed_inventory_still_requests_the_video_pack(self):
        runtime, _, _ = self.imported_components()
        marker = runtime/'portable.json'
        for body in (None, '{', '[]', '{}', json.dumps(dict(variant=VARIANT, files=[])),
                     json.dumps(dict(variant=1, files=[dict(path='models/a.bin')]))):
            with self.subTest(body=body):
                if body is None:
                    marker.unlink(missing_ok=True)
                else:
                    marker.write_text(body, encoding='utf-8')
                before = self.files()
                with self.assertRaisesRegex(ValueError, '还需导入「视频模型」包。'):
                    packs.assembly_plan(runtime, [])
                self.assertEqual(self.files(), before)

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_reimport_validates_paths_and_duplicates_in_the_installed_inventory(self):
        root, _, _ = self.assembled_and_cleaned()
        marker = root/'portable.json'
        value = json.loads(marker.read_text(encoding='utf-8'))
        model = next(row for row in value['files'] if row['path'].startswith('models/'))
        for extra in (dict(model, path='models/../escape'), dict(model), dict(model, path='models/AUX.txt')):
            with self.subTest(path=extra['path']):
                marker.write_text(json.dumps(dict(value, files=value['files']+[extra])), encoding='utf-8')
                before = self.files()
                with self.assertRaisesRegex(ValueError, '还需导入「视频模型」包。'):
                    packs.assembly_plan(root, [])
                self.assertEqual(self.files(), before)

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_optional_sampling_table_reassembles_after_pruning_and_reimporting_all_packages(self):
        from freevideo_engine import package_cleanup
        from tests.test_short_package_layout import ShortPackageLayoutTests
        name = packs.OPTIONAL_PREFIX + 'step-11.bin'
        content = b'optional-table'
        archives = (*self.components(), self.archive('optional.zip', {name: content}))
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                destination = self.root / ('legacy-install' if legacy else 'install')
                if legacy:
                    for archive in archives:
                        ShortPackageLayoutTests.legacy(self, archive, destination)
                rows = [packs.import_archive(archive, destination) for archive in archives]
                models = [row['root'] for row in rows[1:]]
                runtime = packs.assemble(rows[0]['root'], models, ROOT)
                self.assertEqual((runtime / name).read_bytes(), content)
                self.assertNotIn(name, {row['path'] for row in
                                      packs.installed_models(runtime)[0]['files']})

                # Use the real installed-file index and remove every model package layer.
                cleaned = package_cleanup.prune_packages(runtime / 'engine', running=[])
                self.assertEqual(len(cleaned['removed']), len(models))
                self.assertTrue(all(not Path(root).exists() for root in models))
                self.assertTrue(runtime.is_dir())
                self.assertEqual((runtime / name).read_bytes(), content)

                again = [packs.import_archive(archive, destination) for archive in archives]
                table_package = Path(again[-1]['root'])
                self.assertFalse((table_package / name).exists())
                self.assertEqual(packs.stamps(table_package)['installed_files'][name], str(runtime))
                result = packs.assemble(again[0]['root'], [row['root'] for row in again[1:]], ROOT)
                self.assertEqual(result, runtime)
                self.assertEqual((runtime / name).read_bytes(), content)
                installed, ready = packs.installed_models(runtime)
                self.assertIn(name, ready)
                self.assertIn(name, {row['path'] for row in installed['available_files']})
                self.assertNotIn(name, {row['path'] for row in installed['files']})

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_reimport_keeps_verified_sampling_tables_and_skips_unavailable_optional_tables(self):
        root, _, _ = self.assembled_and_cleaned()
        name = packs.OPTIONAL_PREFIX+'audio/table.bin'
        table = root/name
        table.parent.mkdir(parents=True, exist_ok=True); table.write_bytes(b'table')
        ledger = root/'engine/portable-verified.json'
        value = json.loads(ledger.read_text(encoding='utf-8'))
        stat = table.stat()
        value[name] = dict(bytes=5, mtime_ns=stat.st_mtime_ns, sha256=hashlib.sha256(b'table').hexdigest())
        ledger.write_text(json.dumps(value), encoding='utf-8')
        for content in (b'table', b'WRONG', None):
            with self.subTest(content=content):
                table.unlink(missing_ok=True)
                if content is not None:
                    table.write_bytes(content)
                    if content == b'table':
                        os.utime(table, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                events = []
                before = self.files()
                plan = packs.assembly_plan(root, [], lambda **event: events.append(event))
                # A table is kept only while its ledger record still matches; otherwise the
                # engine fetches it when a request needs it, and the import is not refused.
                self.assertEqual(name in plan['optional'], content == b'table')
                self.assertEqual(events[-1]['done'], events[-1]['total'])
                self.assertEqual(self.files(), before)

    def test_offline_installation_identification_handles_stale_roots_and_path_errors(self):
        session, _ = self.session()
        self.addCleanup(session.close)
        runtime = self.root/'runtime'
        runtime.mkdir(); marker = runtime/'portable.json'
        session.form.update(new_comfy=False, engine=str(runtime/'engine'))
        self.assertIsNone(session.offline_installation())
        session.form['offline_runtime'] = str(runtime)
        self.assertIsNone(session.offline_installation())
        marker.write_text('{}', encoding='utf-8')
        self.assertEqual(session.offline_installation(), runtime.resolve())
        for error in (OSError('unavailable path'), ValueError('no selected installation')):
            with self.subTest(error=type(error).__name__), patch.object(session, 'engine_root', side_effect=error):
                self.assertIsNone(session.offline_installation())
        session.form['engine'] = str(self.root/'runtime-other'/'engine')
        self.assertIsNone(session.offline_installation())

    def test_import_destination_preserves_regular_setup_and_custom_offline_locations(self):
        session, _ = self.session()
        self.addCleanup(session.close)
        runtime = self.root/'custom-runtime'
        runtime.mkdir(); (runtime/'portable.json').write_text('{}', encoding='utf-8')
        # Destinations are resolved paths (Windows temporary folders may be 8.3 short names).
        cases = [(False, str(runtime/'engine'), str(runtime), runtime.resolve()),
                 (False, str(self.root/'online'/'engine'), str(runtime), (self.root/'online').resolve()),
                 (True, '', '', (self.root/'install').resolve())]
        for new_comfy, engine, offline_runtime, destination in cases:
            with self.subTest(new_comfy=new_comfy, engine=engine):
                session.form.update(new_comfy=new_comfy, engine=engine, offline_runtime=offline_runtime)
                with patch.object(session.importer, 'start') as start:
                    session.import_packages(['model.zip'])
                start.assert_called_once_with(['model.zip'], destination)
                self.assertEqual(session.import_retry, ('import', ['model.zip'], destination))

    def test_existing_models_step_assembles_only_the_selected_manual_offline_installation(self):
        session, controller = self.session()
        self.addCleanup(session.close)
        runtime = self.root/'runtime'
        runtime.mkdir(); marker = runtime/'portable.json'
        session.form.update(new_comfy=False, model_method='manual', offline_models=['imported-models'])
        cases = [('selected', str(runtime/'engine'), str(runtime), 'manual', True, True),
                 ('other-engine', str(self.root/'online'/'engine'), str(runtime), 'manual', True, False),
                 ('not-assembled', str(runtime/'engine'), str(runtime), 'manual', False, False),
                 ('online-method', str(runtime/'engine'), str(runtime), 'auto', True, False),
                 ('no-runtime', str(runtime/'engine'), '', 'manual', True, False)]
        for case, engine, offline_runtime, method, assembled, expected in cases:
            with self.subTest(case=case):
                marker.unlink(missing_ok=True)
                if assembled:
                    marker.write_text('{}', encoding='utf-8')
                session.form.update(engine=engine, offline_runtime=offline_runtime, environment_method=method)
                session.page = 'models'; controller.run.reset_mock()
                with patch.object(session.importer, 'prepare') as prepare:
                    session.action('primary')
                if expected:
                    prepare.assert_called_once_with(str(runtime), ['imported-models'], session.source)
                    controller.run.assert_not_called()
                    self.assertEqual(session.import_retry, ('prepare',))
                else:
                    prepare.assert_not_called()
                    controller.run.assert_called_once_with('inspect', dict(session.form, token=session.token, sampling_caches=False))

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_reimport_does_not_certify_an_unprovided_model_changed_after_planning(self):
        root, common, _ = self.assembled_and_cleaned()
        again = packs.import_archive(common, self.root/'install')
        weights = root/'models/edge/weights.bin'
        original_time = weights.stat().st_mtime_ns
        ledger = root/'engine/portable-verified.json'
        original_ledger = ledger.read_bytes()
        changed = []
        def progress(**event):
            if event.get('total') and event.get('done') == event['total'] and not changed:
                weights.write_bytes(b'WEIGHTS')
                os.utime(weights, ns=(original_time+10**9, original_time+10**9))
                changed.append(True)
        try:
            packs.assemble(root, [again['root']], ROOT, progress)
        except (ValueError, OSError):
            if not changed:
                self.assertEqual(ledger.read_bytes(), original_ledger)
                return  # The baseline refuses the incomplete package set before any reuse.
            # Refusing a changed plan is safe; invalidating its trusted stamp is safe too.
        self.assertEqual(changed, [True])
        self.assertEqual(weights.read_bytes(), b'WEIGHTS')
        record = json.loads(ledger.read_text(encoding='utf-8')).get(
            'models/edge/weights.bin')
        self.assertNotEqual(record, dict(bytes=weights.stat().st_size, mtime_ns=weights.stat().st_mtime_ns,
                                        sha256=hashlib.sha256(b'weights').hexdigest()),
                            'An unverified concurrent change must not be recorded as the tested weights')

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_offline_review_names_the_replaced_group_and_the_groups_that_stay(self):
        root, common, saved = self.assembled_and_cleaned()
        s, controller = self.session()
        s.form.update(new_comfy=False, comfy=str(Path(root)/'ComfyUI'), engine=str(Path(root)/'engine'),
                      environment_method='manual', model_method='manual', offline_runtime=str(root),
                      offline_models=list(saved), sampling_caches=True)
        replaced = dict(path=str(Path(root)/'models/encoder/weights.bin'), file='weights.bin', bytes=5,
                        expected_bytes=7, keep_as='weights.bin.replaced-20261010')
        s.importer.state = dict(status='review', replace_models=[replaced])
        for zh, expected in ((True, {'video': '已安装，无需改动', 'text': '换成离线包里的版本', 'decoder': '已安装，无需改动'}),
                             (False, {'video': 'Installed; no change needed', 'text': 'Will be replaced with the version from the offline package',
                                      'decoder': 'Installed; no change needed'})):
            s.language = 'zh' if zh else 'en'
            models = s.snapshot()['models']
            # No sampling row: nothing of it changes, and offline review has no plan to count it.
            self.assertEqual({row['id']: row['detail'] for row in models}, expected)
            self.assertTrue(all(row['links'] is False for row in models))  # no download links offline
        s.close()

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_four_int8_packs_assemble_with_the_int8_cache_and_name_a_missing_pack(self):
        video = {'models/edge/int8-convrot/cache/manifest.json': b'{}', 'models/edge/int8-convrot/cache/blocks/00.safetensors': b'w',
                 'models/base/config.json': b'{}'}
        text = {'models/encoder/text_encoders/encoder.safetensors': b'encoder',
                'models/base/latent_upscaler/upscaler.safetensors': b'upscaler'}
        decoder = {'models/base/h3-base/vae/diffusion_pytorch_model.safetensors': b'decoder'}
        sampling = {'models/base/sampling-cache/adaln-tables-v2-0123456789abcdef01234567/00.safetensors': b'table'}
        rows = [dict(path=key, bytes=len(value), sha256=hashlib.sha256(value).hexdigest())
                for key, value in dict(video, **text, **decoder, **sampling).items()]
        video['models/model-pack.json'] = json.dumps(dict(schema_version=1, variant='int8_convrot', files=rows)).encode()
        runtime, _, _ = self.components()
        archives = [runtime, self.archive('视频模型.zip', video, variant='int8_convrot'),
                    self.archive('文本编码器.zip', text), self.archive('解码器.zip', decoder),
                    self.archive('采样缓存.zip', sampling)]
        imported = [packs.import_archive(p, self.root/'install') for p in archives]
        self.assertEqual([r['variant'] for r in imported[1:]], ['int8_convrot', 'common', 'common', 'common'])
        # Forgetting a pack names it.
        with self.assertRaisesRegex(ValueError, r'提示词模型（FreeVideo-文本编码器\.zip）'):
            packs.assemble(imported[0]['root'], [imported[1]['root']], ROOT)
        with self.assertRaisesRegex(ValueError, '「视频与音频解码器」'):
            packs.assemble(imported[0]['root'], [r['root'] for r in imported[1:3]], ROOT)
        from freevideo_engine.portable import manifest, verify
        root = packs.assemble(imported[0]['root'], [r['root'] for r in imported[1:4]], ROOT)
        self.assertFalse(any('sampling-cache' in r['path'] for r in manifest(root)['files']))
        self.assertFalse(any((root/path).exists() for path in sampling))
        verify(root, manifest(root))
        root = packs.assemble(imported[0]['root'], [r['root'] for r in imported[1:]], ROOT)
        from freevideo_engine.portable import manifest
        value = manifest(root)
        self.assertTrue(set(sampling) <= {r['path'] for r in value['files']})
        verify(root, value)
        self.assertEqual((value['variant'], value['cache']), ('int8_convrot', 'models/edge/int8-convrot/cache'))
        # The tables and the upscaler land in the model root the engine reads.
        self.assertEqual((root/'models/base/sampling-cache/adaln-tables-v2-0123456789abcdef01234567/00.safetensors').read_bytes(), b'table')
        self.assertEqual((root/'models/base/latent_upscaler/upscaler.safetensors').read_bytes(), b'upscaler')

    @unittest.skipIf(sys.platform == 'darwin', 'Imports the Windows runtime package, which Mac refuses')
    def test_the_optional_audio_pack_adds_its_tables_and_is_never_required(self):
        video = {'models/edge/int8-convrot/cache/manifest.json': b'{}', 'models/base/config.json': b'{}'}
        preset = 'models/base/sampling-cache/adaln-tables-v2-00000000000000000000000a/00.safetensors'
        audio = 'models/base/sampling-cache/adaln-tables-v2-00000000000000000000000b/00.safetensors'
        sampling = {preset: b'preset'}
        rows = [dict(path=key, bytes=len(value), sha256=hashlib.sha256(value).hexdigest())
                for key, value in dict(video, **sampling).items()]
        video['models/model-pack.json'] = json.dumps(dict(schema_version=1, variant='int8_convrot', files=rows)).encode()
        runtime, _, _ = self.components()
        imported = [packs.import_archive(p, self.root/'install') for p in
                    (runtime, self.archive('视频模型.zip', video, variant='int8_convrot'),
                     self.archive('采样缓存.zip', sampling), self.archive('音频参考缓存.zip', {audio: b'audio'}))]
        # Without the audio pack the installation is complete; the engine fetches on demand.
        without = packs.assemble(imported[0]['root'], [r['root'] for r in imported[1:3]], ROOT)
        self.assertFalse((without/audio).exists())
        root = packs.assemble(imported[0]['root'], [r['root'] for r in imported[1:]], ROOT)
        self.assertEqual((root/audio).read_bytes(), b'audio')
        from freevideo_engine.portable import manifest
        # It is not part of the inventory a portable start verifies.
        self.assertNotIn(audio, {r['path'] for r in manifest(root)['files']})
        # A changed copy is left out rather than linked.
        damaged = Path(imported[3]['root'])/audio
        (root/audio).unlink(); damaged.write_bytes(b'AUDIO')
        packs.assemble(imported[0]['root'], [r['root'] for r in imported[1:]], ROOT)
        self.assertFalse((root/audio).exists())

    def test_macs_take_the_int8_and_shared_packs_but_not_fp8_packs(self):
        int8 = self.archive('视频模型.zip', {'models/edge/int8-convrot/cache/manifest.json': b'{}'}, variant='int8_convrot')
        common = self.archive('文本编码器.zip', {'models/encoder/weights.bin': b'encoder'})
        fp8 = self.archive('显卡.zip', {'models/edge/rowwise/cache/manifest.json': b'{}'}, variant='rowwise')
        with patch.object(sys, 'platform', 'darwin'):
            self.assertEqual(packs.inspect_archive(int8)['variant'], 'int8_convrot')
            self.assertEqual(packs.inspect_archive(common)['variant'], 'common')
            with self.assertRaisesRegex(ValueError, '视频模型'):
                packs.inspect_archive(fp8)

    def test_bad_paths_links_extra_code_and_changed_content_are_rejected(self):
        good = self.archive('有效.zip', {'models/a.bin': b'valid'})
        row = packs.import_archive(good, self.root/'install')
        imported = Path(row['root'])/'models/a.bin'
        imported.write_bytes(b'changed')
        with self.assertRaises(packs.ReviewRequired):
            packs.import_archive(good, self.root/'install')
        self.assertEqual(imported.read_bytes(), b'changed')
        for i, name in enumerate(('../escape', 'models/AUX.txt', 'models/file.', 'C:/escape')):
            with self.subTest(name=name):
                bad = self.archive('bad%d.zip' % i, {name: b'bad'})
                with self.assertRaises(ValueError):
                    packs.import_archive(bad, self.root/'install')
        bad = self.archive('code.zip', {'models/a.bin': b'valid'}, extra={'run.py': b'raise Exception()'})
        with self.assertRaisesRegex(ValueError, 'Unexpected'):
            packs.inspect_archive(bad)
        with zipfile.ZipFile(good) as z:
            manifest = z.read(packs.PREFIX+'offline-package.json')
        link = self.root/'link.zip'
        with zipfile.ZipFile(link, 'w') as z:
            z.writestr(packs.PREFIX+'offline-package.json', manifest)
            info = zipfile.ZipInfo(packs.PREFIX+'models/a.bin')
            info.external_attr = 0o120777 << 16
            z.writestr(info, b'valid')
        with self.assertRaisesRegex(ValueError, 'links'):
            packs.inspect_archive(link)

    @unittest.skipIf(sys.platform == 'darwin', 'Windows portable runtime is not supported on Mac')
    def test_model_drag_feeds_reuse_and_runtime_install_requires_consent(self):
        runtime, common, model = self.components()
        controller = Mock(busy=False, state={}, selection=None, section=None)
        controller.restore.return_value = False
        controller.terminal_sources.return_value = []
        s = Session(ROOT, controller=controller, store=Store(self.root/'launcher'), smoke=True)
        s.edit('destination', str(self.root/'install'))
        self.assertEqual(s.form['environment_method'], 'auto')
        # The environment alone would be installed at once (test_offline_environment_alone); model ZIPs keep step two.
        s.edit('environment_method', 'manual')
        with self.assertRaisesRegex(ValueError, 'Environment ZIP|运行环境包'):
            s.action('primary')
        s.import_packages([str(runtime)])
        s.importer.thread.join(15); s.tick()
        s.import_packages([str(common), str(model)])
        s.importer.thread.join(15); s.tick()
        s.action('primary')
        self.assertEqual(s.page, 'models')
        self.assertEqual(s.importer.state['status'], 'complete', s.error)
        self.assertEqual(len(s.form['model_dirs']), 2)
        self.assertTrue(s.form['offline_runtime'])
        self.assertEqual(s.form['model_method'], 'manual')
        # Only an explicit change of environment method leaves offline setup.
        # Imported packages and model search roots remain reusable.
        s.edit('environment_method', 'auto')
        s.edit('model_method', 'auto')
        s.page = 'models'
        with patch.object(s.importer, 'prepare') as prepare:
            s.action('primary')
            prepare.assert_not_called()
        controller.run.assert_called_once_with('inspect', dict(s.form, token=''))
        self.assertEqual(len(s.form['model_dirs']), 2)
        self.assertTrue(Path(s.form['offline_runtime']).is_dir())
        s.edit('environment_method', 'manual')
        # Even a stale model preference must not silently ignore the runtime.
        s.page = 'models'; s.action('primary')
        s.importer.thread.join(15); s.tick()
        self.assertEqual(s.page, 'launcher', s.error)
        self.assertTrue(s.snapshot()['needs_consent'])
        with patch.object(s.controller, 'run') as run:
            with self.assertRaises(ValueError):
                s.action('primary', False)
            run.assert_not_called()
            s.action('primary', True)
            run.assert_called_once_with('launch', {'url': s.form['url'], 'lan_access': False})
        reopened = Session(ROOT, store=Store(self.root/'launcher'), smoke=True)
        self.assertEqual(reopened.page, 'launcher')
        self.assertFalse(reopened.snapshot()['needs_consent'])
        reopened.close(); s.close()

    def test_each_imported_zip_is_recorded_so_it_can_be_offered_for_deletion_later(self):
        _, common, model = self.components()
        s, _ = self.session()
        s.import_packages([str(common), str(model)])
        s.importer.thread.join(15); s.tick()
        self.assertEqual(s.importer.state['status'], 'complete', s.error)
        records = {Path(r['path']).name: r for r in s.form['imported_archives']}
        self.assertEqual(set(records), {common.name, model.name})
        for archive in (common, model):
            row = records[archive.name]
            self.assertEqual((row['bytes'], row['mtime_ns']), (archive.stat().st_size, archive.stat().st_mtime_ns))
            self.assertTrue((Path(row['root']) / 'offline-package.json').is_file())
        # Importing the same ZIP again keeps one record for it.
        s.import_packages([str(common)])
        s.importer.thread.join(15); s.tick()
        self.assertEqual(sorted(Path(r['path']).name for r in s.form['imported_archives']), sorted([common.name, model.name]))
        s.close()

    def test_model_only_imports_resume_and_continue_with_native_installer(self):
        _, common, model = self.components()
        controller = Mock(busy=False, state={}, selection=None, section=None)
        controller.restore.return_value = False
        controller.terminal_sources.return_value = []
        s = Session(ROOT, controller=controller, store=Store(self.root/'launcher'), smoke=True)
        s.edit('destination', str(self.root/'install'))
        for _ in range(2):
            s.import_packages([str(common), str(model)])
            s.importer.thread.join(15); s.tick()
            self.assertEqual(s.importer.state['status'], 'complete', s.error)
            self.assertEqual(len(s.form['model_dirs']), 2)
            self.assertFalse(s.form['offline_runtime'])
            self.assertEqual(s.form['model_method'], 'manual')
        for folder in s.form['model_dirs']:
            self.assertTrue(Path(folder).is_dir())
        s.page = 'models'
        with patch.object(s.importer, 'prepare') as assemble:
            s.action('primary')
        assemble.assert_not_called()
        controller.run.assert_called_once_with('inspect', dict(s.form, token='', sampling_caches=False))
        s.close()

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_checking_packages_reports_progress_and_trusts_files_the_import_hashed(self):
        runtime, common, model = self.components()
        rows = [packs.import_archive(p, self.root/'install') for p in (runtime, common, model)]
        for row in rows:
            self.assertTrue((Path(row['root'])/packs.VERIFIED).is_file())
        events = []
        from freevideo_engine import network
        with patch.object(network, 'hash_file', side_effect=AssertionError('already verified at import')):
            root = packs.assemble(rows[0]['root'], [r['root'] for r in rows[1:]], ROOT, lambda **e: events.append(e))
            # Importing the same ZIP again checks the files it left, without hashing them.
            packs.import_archive(common, self.root/'install')
        self.assertEqual(events[-1]['done'], events[-1]['total'])
        self.assertTrue(all(e['detail'] == '检查离线包' for e in events))
        self.assertEqual((root/'models/encoder/weights.bin').read_bytes(), b'encoder')
        # A file changed after the import is hashed again and refused.
        changed = Path(rows[1]['root'])/'models/encoder/weights.bin'
        os.unlink(root/'models/encoder/weights.bin')
        changed.write_bytes(b'ENCODER')
        (root/'portable.json').unlink()
        with self.assertRaisesRegex(ValueError, '缺少文件'):
            packs.assemble(rows[0]['root'], [r['root'] for r in rows[1:]], ROOT)

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_legacy_import_is_verified_once_and_the_guide_stops_asking_for_the_runtime(self):
        runtime, common, model = self.components()
        first = packs.import_archive(runtime, self.root/'install')
        # As imported by a launcher before the verified record existed.
        (Path(first['root'])/packs.VERIFIED).unlink()
        from freevideo_engine import network
        events = []
        with patch.object(network, 'hash_file', wraps=network.hash_file) as hashed:
            again = packs.import_archive(runtime, self.root/'install', lambda **e: events.append(e))
            checked = hashed.call_count
            self.assertEqual(checked, len(packs.inspect_archive(runtime)['files']))
            packs.import_archive(runtime, self.root/'install')
            self.assertEqual(hashed.call_count, checked)
        self.assertEqual(again, first)
        self.assertEqual(events[-1]['done'], events[-1]['total'])
        self.assertTrue((Path(first['root'])/packs.VERIFIED).is_file())
        s, _ = self.session()
        s.edit('environment_method', 'manual')
        def guide():
            # The Windows guide: only there does the Environment package apply.
            with patch('freevideo_engine.model_guidance.sys.platform', 'win32'):
                return s.snapshot()['offline']['guide']
        self.assertTrue('Environment' in guide() or '运行环境' in guide())
        s.import_packages([str(runtime)])
        s.importer.thread.join(15); s.tick()
        self.assertTrue(s.form['offline_runtime'])
        self.assertFalse('Environment' in guide() or '运行环境' in guide())
        s.clear_runtime()
        s.edit('environment_method', 'auto')
        self.assertFalse('Environment' in guide() or '运行环境' in guide())
        s.close()

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_the_first_start_reuses_what_import_and_assembly_verified(self):
        runtime, common, model = self.components()
        rows = [packs.import_archive(p, self.root/'install') for p in (runtime, common, model)]
        root = packs.assemble(rows[0]['root'], [r['root'] for r in rows[1:]], ROOT)
        from freevideo_engine import network
        from freevideo_engine.portable import manifest, verify
        import time
        time.sleep(1.1)  # The start trusts only settled files.
        with patch.object(network, 'hash_file', side_effect=AssertionError('verified at import')):
            verify(root, manifest(root))
            # A ledger an earlier launcher wrote, with its extra identity fields, still counts.
            ledger = root/'engine/portable-verified.json'
            value = json.loads(ledger.read_text(encoding='utf-8'))
            ledger.write_text(json.dumps({k: dict(v, inode=1, change_time_ns=2) for k, v in value.items()}), encoding='utf-8')
            verify(root, manifest(root))
        # A file changed afterwards is read again and refused.
        (root/'ComfyUI/main.py').write_bytes(b'# fixturE')
        time.sleep(1.1)
        with self.assertRaisesRegex(ValueError, 'failed verification'):
            verify(root, manifest(root))

    def test_a_damaged_zip_is_refused_by_its_own_checksums_and_nothing_is_hashed(self):
        good = self.archive('公用.zip', {'models/a.bin': b'valid content'})
        damaged = self.root / '损坏.zip'
        raw = bytearray(good.read_bytes())
        at = raw.index(b'valid content')
        raw[at] ^= 0xff
        damaged.write_bytes(bytes(raw))
        from freevideo_engine import network
        with patch.object(network, 'hash_file', side_effect=AssertionError('no hashing on import')):
            with self.assertRaisesRegex(ValueError, '损坏'):
                packs.import_archive(damaged, self.root/'install')
            row = packs.import_archive(good, self.root/'install')
        self.assertEqual((Path(row['root'])/'models/a.bin').read_bytes(), b'valid content')
        self.assertFalse(list(Path(row['root']).rglob('*.importing')))

    def compressed_archive(self, name='压缩.zip'):
        body = os.urandom(300_000)  # incompressible, so deflate keeps it in stored blocks
        rows = [dict(path='models/a.bin', bytes=len(body), sha256=hashlib.sha256(body).hexdigest())]
        marker = json.dumps(dict(schema_version=1, kind='models', variant='common', files=rows)).encode()
        out = self.root / name
        with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
            z.writestr(packs.PREFIX + 'offline-package.json', marker)
            z.writestr(packs.PREFIX + 'models/a.bin', body)
        return out, body

    def test_a_broken_compressed_stream_is_reported_as_a_damaged_package_not_as_a_zlib_message(self):
        good, body = self.compressed_archive()
        with zipfile.ZipFile(good) as z:
            info = z.getinfo(packs.PREFIX + 'models/a.bin')
        damaged = self.root / '压缩损坏.zip'
        raw = bytearray(good.read_bytes())
        start = info.header_offset + 30 + len(info.filename.encode('utf-8'))
        raw[start] = 0xff  # block type 3 does not exist: zlib "Error -3 while decompressing data"
        damaged.write_bytes(bytes(raw))
        with self.assertRaises(zlib.error):
            with zipfile.ZipFile(damaged) as z:
                z.read(packs.PREFIX + 'models/a.bin')
        with self.assertRaisesRegex(ValueError, '离线包已损坏，请重新下载：压缩损坏.zip') as caught:
            packs.import_archive(damaged, self.root/'install')
        self.assertNotIn('Error -3', str(caught.exception))
        # The same install folder accepts the intact file afterwards.
        row = packs.import_archive(good, self.root/'install')
        self.assertEqual((Path(row['root'])/'models/a.bin').read_bytes(), body)

    def test_a_file_that_is_no_zip_is_not_called_a_damaged_package(self):
        good, _ = self.compressed_archive()
        program, renamed, page = self.root/'FreeVideo (1).exe', self.root/'包.bin', self.root/'包.zip'
        program.write_bytes(b'MZ' + bytes(4096)); renamed.write_bytes(good.read_bytes()[:150_000]); page.write_bytes(b'<html>')
        with self.assertRaisesRegex(ValueError, 'The file is not a FreeVideo offline package'):
            packs.inspect_archive(program)
        for cut in (renamed, page):         # begun as a ZIP, or named like one: a download that went wrong
            with self.assertRaisesRegex(ValueError, '离线包已损坏，请重新下载：' + cut.name):
                packs.inspect_archive(cut)
        self.assertEqual([packs.is_launcher(name) for name in ('FreeVideo (1).exe', 'freevideo.EXE', 'FreeVideo-Linux-x86_64.AppImage',
                                                               'FreeVideo-macOS.dmg', 'FreeVideo-models.zip', 'other.exe')],
                         [True] * 4 + [False] * 2)

    def test_a_package_cut_off_inside_a_member_or_in_its_directory_is_reported_as_damaged(self):
        good, _ = self.compressed_archive()
        with patch.object(zipfile.ZipExtFile, 'read', side_effect=EOFError('Compressed file ended before the end-of-stream marker was reached')):
            with self.assertRaisesRegex(ValueError, '离线包已损坏，请重新下载：压缩.zip'):
                packs.import_archive(good, self.root/'install')
        cut = self.root / '截断.zip'
        cut.write_bytes(good.read_bytes()[:150_000])
        for call in (packs.inspect_archive, lambda p: packs.import_archive(p, self.root/'install2')):
            with self.assertRaisesRegex(ValueError, '离线包已损坏，请重新下载：截断.zip'):
                call(cut)

    @unittest.skipIf(sys.platform == 'darwin', 'Windows runtime assembly is not a Mac installation')
    def test_an_imported_environment_can_download_its_models_instead(self):
        runtime, _, _ = self.components()
        imported = packs.import_archive(runtime, self.root/'install')
        root = Path(imported['root'])
        files = {'models/base/config.json': b'{}', 'models/encoder/text_encoders/encoder.safetensors': b'encoder',
                 'models/edge/int8-convrot/cache/blocks/00.safetensors': b'weights'}
        rows = [dict(path=k, bytes=len(v), sha256=hashlib.sha256(v).hexdigest()) for k, v in files.items()]
        commands = []

        class Child:
            # The installation's Python running the installer's downloader.
            def __init__(self, command, **kwargs):
                commands.append((command, kwargs['env']))
                for name, body in files.items():
                    (root/name).parent.mkdir(parents=True, exist_ok=True); (root/name).write_bytes(body)
                out = Path(command[command.index('--out') + 1])
                out.write_text(json.dumps(dict(variant='int8_convrot', files=rows)), encoding='utf-8')
                groups = lambda done: json.dumps(dict(event='model_groups', groups=[dict(total_bytes=24, downloaded_bytes=done)]))
                lines = [groups(0) + '\n', 'plain log line\n', groups(24) + '\n']
                self.stdout = type('Out', (), {'__iter__': lambda _: iter(lines), 'close': lambda _: None})()
            def poll(self): return 0
            def wait(self): return 0

        events = []
        from freevideo_engine import processes
        library = self.root / 'library'; library.mkdir()
        with patch.object(processes, 'popen', Child):
            ready = packs.download(root, ROOT, True, lambda **e: events.append(e), model_dirs=[str(library)])
        command, env = commands[0]
        self.assertEqual(command[1:4], ['-B', '-m', 'freevideo_engine.portable_models'])
        self.assertIn('--sampling-caches', command)
        self.assertIn('--reuse-models-manifest', command)
        libraries = Path(command[command.index('--reuse-models-manifest') + 1])
        self.assertEqual(json.loads(libraries.read_text(encoding='utf-8')), dict(version=1, roots=[str(library)]))
        self.assertNotIn('HF_HUB_OFFLINE', env)
        self.assertEqual((events[-1]['done'], events[-1]['total']), (24, 24))
        from freevideo_engine.portable import manifest, verify
        value = manifest(ready)
        self.assertEqual(value['variant'], 'int8_convrot')
        self.assertTrue({r['path'] for r in rows} <= {r['path'] for r in value['files']})
        import time
        time.sleep(1.1)
        from freevideo_engine import network
        with patch.object(network, 'hash_file', side_effect=AssertionError('verified by the downloader')):
            verify(ready, value)

    @unittest.skipIf(sys.platform == 'darwin', 'Imports the Windows runtime package, which Mac refuses')
    def test_the_models_step_downloads_when_automatic_is_chosen_with_an_imported_environment(self):
        runtime, common, model = self.components()
        s, _ = self.session()
        s.edit('environment_method', 'manual')
        s.import_packages([str(runtime)])
        s.importer.thread.join(15); s.tick()
        self.assertTrue(s.form['offline_runtime'])
        s.page = 'models'
        s.edit('model_method', 'auto')
        with patch.object(s.importer, 'download') as download, patch.object(s.importer, 'prepare') as prepare:
            s.action('primary')
        download.assert_called_once_with(s.form['offline_runtime'], s.source, False)
        prepare.assert_not_called()
        s.edit('model_method', 'manual')
        with patch.object(s.importer, 'download') as download, patch.object(s.importer, 'prepare') as prepare:
            s.action('primary')
        prepare.assert_called_once()
        download.assert_not_called()
        # Imported model packages are used even with automatic chosen.
        s.import_packages([str(common), str(model)])
        s.importer.thread.join(15); s.tick()
        s.page = 'models'
        s.edit('model_method', 'auto')
        with patch.object(s.importer, 'download') as download, patch.object(s.importer, 'prepare') as prepare:
            s.action('primary')
        prepare.assert_called_once()
        self.assertEqual(prepare.call_args.kwargs['model_dirs'], s.form['model_dirs'])
        self.assertTrue(prepare.call_args.kwargs['download_missing'])
        download.assert_not_called()
        s.close()

    def test_the_working_card_follows_the_offline_import(self):
        s, _ = self.session()
        with patch.object(type(s.importer), 'busy', new_callable=PropertyMock, return_value=True):
            for language, name in (('en', 'Runtime components'), ('zh', '运行组件')):
                with self.subTest(language=language):
                    s.language = language
                    s.importer.state = dict(status='running', done=3 * 2**30, total=4 * 2**30,
                                            detail='4_FreeVideo-视频模型.zip', index=2, count=6, packages=[])
                    view = s.snapshot()
                    self.assertTrue(view['working'])
                    overall = view['overall']
                    self.assertEqual((overall['done'], overall['total']), (3 * 2**30, 4 * 2**30))
                    self.assertIn('2/6', overall['label'])
                    self.assertIn(name, overall['label'])
                    self.assertNotIn('4_FreeVideo-视频模型.zip', overall['label'])
                    s.importer.state = dict(status='preparing', done=1, total=2, detail='检查离线包', packages=[])
                    self.assertIn('检查离线包' if language == 'zh' else 'Checking offline packages', s.snapshot()['overall']['label'])
        s.close()

    def test_cancelled_import_does_not_register_a_ready_package(self):
        path = self.archive('公用.zip', {'models/a.bin': b'valid'})
        with self.assertRaises(InterruptedError):
            packs.import_archive(path, self.root/'install', cancelled=lambda: True)
        self.assertFalse(list((self.root/'install').rglob('offline-package.json')))


if __name__ == '__main__':
    unittest.main()


class PortableModelsTests(unittest.TestCase):
    def test_runtime_downloader_reuses_content_and_fetches_only_missing_files(self):
        from contextlib import ExitStack
        from freevideo_engine import portable_models, provision, network, model_transfer
        from freevideo_engine.hardware import Hardware
        GiB = 2**30
        hardware = Hardware('NVIDIA GeForce RTX 4070', (8, 9), 12*GiB, 10*GiB, 32*GiB, 20*GiB,
                            system='Windows', gpu_uuid='fixture')
        bodies = {'config.json': b'{"ok":1}', 'encoder.bin': b'encoder'}
        rows = [dict(repo='OpenVDN/test' if name == 'config.json' else 'encoder/test', file=name,
                     bytes=len(body), **(dict(git_blob=hashlib.sha1(b'blob ' + str(len(body)).encode() + b'\0' + body).hexdigest())
                                       if name == 'config.json' else dict(sha256=hashlib.sha256(body).hexdigest())))
                for name, body in bodies.items()]
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            runtime = Path(directory) / 'runtime'; (runtime / 'engine').mkdir(parents=True)
            library = Path(directory) / 'old' / 'nested'; library.mkdir(parents=True)
            config = library / 'arbitrary-name'; config.write_bytes(bodies['config.json'])
            (library / 'encoder.bin').write_bytes(b'XXXXXXX')
            prepared = dict(directory=str(runtime / 'models/edge'), cache=str(runtime / 'models/edge/cache'), scale_granularity='rowwise')
            stack.enter_context(patch.object(portable_models, 'selection', return_value=prepared))
            stack.enter_context(patch('freevideo_engine.bootstrap.installation_model_files', return_value=rows))
            stack.enter_context(patch.object(provision, 'installation_model_files', return_value=rows))
            stack.enter_context(patch('freevideo_engine.prepared_model.files', return_value=[]))
            stack.enter_context(patch('freevideo_engine.sampling_assets.install_files', return_value=[]))
            planner = stack.enter_context(patch.object(network, 'plan', return_value={}))
            downloads = []
            def fetch(row, target, *args):
                downloads.append(row['file'])
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(bodies[row['file']])
            stack.enter_context(patch.object(model_transfer, 'download', side_effect=fetch))
            value = portable_models.plan(runtime, hardware, False, model_dirs=[str(library.parent)])
            self.assertFalse(planner.call_args.kwargs['offline'])
            provision.models(value)
            self.assertEqual(downloads, ['encoder.bin'])
            self.assertEqual((runtime / 'models/base/config.json').read_bytes(), bodies['config.json'])
            self.assertEqual((library / 'encoder.bin').read_bytes(), b'XXXXXXX')
            # Complete content, even renamed and from another release, needs no network.
            other = Path(directory) / 'new'; (other / 'engine').mkdir(parents=True)
            (library / 'renamed-encoder').write_bytes(bodies['encoder.bin'])
            prepared['directory'] = str(other / 'models/edge')
            planner.reset_mock(); downloads.clear()
            value = portable_models.plan(other, hardware, False, model_dirs=[str(library.parent)], local_only=True)
            self.assertTrue(planner.call_args.kwargs['offline'])
            provision.models(value)
            self.assertEqual(downloads, [])
            result = portable_models.inventory(other, value)
            self.assertEqual({r['path'] for r in result['files']}, {'models/base/config.json', 'models/encoder/encoder.bin'})
            # Installed targets take precedence: a missing old library needn't be scanned.
            with patch('freevideo_engine.local_models.scan_many', side_effect=AssertionError('installed first')):
                portable_models.plan(other, hardware, False, model_dirs=[str(Path(directory) / 'deleted')])
            # Missing manual models fail before connectivity planning or downloading.
            empty = Path(directory) / 'empty'; (empty / 'engine').mkdir(parents=True)
            planner.reset_mock()
            with self.assertRaisesRegex(ValueError, '缺少文件'):
                portable_models.plan(empty, hardware, False, model_dirs=[], local_only=True)
            planner.assert_not_called()

    def test_runtime_model_cli_passes_library_manifest_to_reuse_plan(self):
        from freevideo_engine import portable_models
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            library = root / 'library'; library.mkdir()
            manifest = root / 'libraries.json'
            manifest.write_text(json.dumps(dict(version=1, roots=[str(library)])), encoding='utf-8')
            value = dict(local_models={'matches': {}})
            with patch('freevideo_engine.hardware.detect', return_value='hardware'), \
                    patch.object(portable_models, 'plan', return_value=value) as plan, \
                    patch('freevideo_engine.provision.models') as models, \
                    patch.object(portable_models, 'inventory', return_value={}) as inventory:
                portable_models.main(['--root', str(root), '--out', str(root / 'out.json'),
                                      '--reuse-models-manifest', str(manifest), '--local-only'])
            plan.assert_called_once_with(root, 'hardware', False, model_dirs=[str(library.resolve())], local_only=True)
            models.assert_called_once_with(value)
            inventory.assert_called_once_with(root, value)

    def test_downloads_fill_the_same_folders_and_inventory_as_the_model_packages(self):
        from freevideo_engine import portable_models, network
        from freevideo_engine.hardware import Hardware
        from scripts.quark_delivery import catalogs, required_rows
        GiB = 2**30
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / 'FreeVideo-Windows'
            geforce = Hardware('NVIDIA GeForce RTX 4070', (8, 9), 12*GiB, 10*GiB, 32*GiB, 20*GiB, system='Windows', gpu_uuid='g')
            pro = Hardware('NVIDIA RTX PRO 6000 Blackwell', (12, 0), 96*GiB, 90*GiB, 128*GiB, 100*GiB, system='Windows', gpu_uuid='g')
            self.assertEqual(portable_models.selection(runtime, geforce)['scale_granularity'], 'int8_convrot')
            self.assertEqual(portable_models.selection(runtime, pro)['scale_granularity'], 'per_tensor')
            value = dict(model_dir=str(runtime/'models/base'), encoder_dir=str(runtime/'models/encoder'),
                         prepared_model=portable_models.selection(runtime, geforce), sampling_caches=True)
            with patch.object(network, 'hash_file', return_value='a'*64):
                downloaded = portable_models.inventory(runtime, value)
        packaged = {row['path'] for row in required_rows(catalogs()['int8_convrot'])}
        self.assertEqual(downloaded['variant'], 'int8_convrot')
        self.assertEqual({row['path'] for row in downloaded['files']}, packaged)
