import errno
import json
import hashlib
import os
from pathlib import Path
import tempfile
import shutil
import subprocess
import types
import io
import queue
import sys
from functools import lru_cache
import unittest

from tests.long_path_test_support import (posix_windows_simulation, baseline_source, baseline_tree,
    check_fake_failure_isolation, check_windows_simulation_skips, check_optional_baselines, without_lan_additions)
import zipfile
from unittest.mock import patch, Mock

from freevideo_engine import long_paths as paths
from freevideo_engine.offline_errors import guidance, write_reason
from freevideo_engine.package_paths import check_package_paths, runtime_budget


@lru_cache(None)
def baseline_module(name, revision='3ce2199e'):
    """Execute the reviewed baseline's actual source for behavior comparisons."""
    source = baseline_source(Path(__file__).resolve().parents[1], name, revision)
    module = types.ModuleType('freevideo_engine._long_path_baseline_' + name)
    module.__package__ = 'freevideo_engine'
    module.__file__ = str(Path(__file__).resolve().parents[1] / 'freevideo_engine' / (name + '.py'))
    # Old revisions import comfy_source, which this tree no longer has; the behaviors compared here do not use it.
    stub = types.ModuleType('freevideo_engine.comfy_source')
    stub.RECEIPT, stub.SOURCE_DISK_BYTES = 'source.json', 0
    stub.new_layout = stub.validate_target = lambda *arguments, **keywords: None
    # The baseline also imports the ComfyUI library path list, which portable no longer defines; it is unused here.
    from freevideo_engine import portable
    with patch.dict(sys.modules, {"freevideo_engine.comfy_source": stub}), \
            patch.object(portable, 'ENCODER_LIBRARY', (), create=True):
        exec(compile(source, module.__file__, 'exec'), module.__dict__)
    return module


def baseline_result(script, *arguments):
    """Run a complete 3ce2199e tree in a fresh isolated Python process."""
    repository = Path(__file__).resolve().parents[1]
    with baseline_tree(repository) as tree:
        result = subprocess.run([sys.executable, '-I', '-B', '-c',
                                 'import sys; sys.path.insert(0, sys.argv[1]); exec(sys.argv[2])',
                                 str(tree), script, *(str(value) for value in arguments)],
                                check=True, capture_output=True, text=True)
        return json.loads(result.stdout)


class LongPathTests(unittest.TestCase):
    def test_plain_text_unc_case_and_escaped_error_preserve_filename_details(self):
        with patch.object(paths, 'is_windows', return_value=True):
            for token in ('UNC', 'unc', 'UnC'):
                ordinary = r'\\server\Share\中文 空格\file'
                prefixed = '\\\\?\\' + token + ordinary[1:]
                for wrap in (str, repr, json.dumps):
                    with self.subTest(token=token, wrap=wrap.__name__):
                        self.assertEqual(paths.plain_text(wrap(prefixed)), wrap(ordinary))
                message = '[Errno 5] system message: %r -> %r' % (prefixed, r'\\?\C:\second')
                expected = '[Errno 5] system message: %r -> %r' % (ordinary, r'C:\second')
                self.assertEqual(paths.plain_text(message), expected)
                self.assertEqual(paths.plain_text(json.dumps(message)), json.dumps(expected))
            for tail in (r'\server\share\file', r'\\server\\share\\file'):
                ordinary = '\\\\' + tail
                prefixed = paths.UNC_PREFIX + tail
                for wrap in (str, repr, json.dumps):
                    self.assertEqual(paths.plain_text(wrap(prefixed)), wrap(ordinary))
            self.assertEqual(paths.plain_text(paths.PREFIX + r'\C:\folder\\file'), r'\C:\folder\\file')

    def test_path_chars_accepts_every_surrogate_code_unit(self):
        check_fake_failure_isolation(self)
        check_windows_simulation_skips(self)
        check_optional_baselines(self, Path(__file__).resolve().parents[1])
        for value in ('', '\0', '\udcff', '\ud800\udfff', '中文😀\udcff',
                      ''.join(chr(code) for code in range(0xd800, 0xe000))):
            with self.subTest(value=repr(value)):
                self.assertEqual(paths.path_chars(value), sum(2 if ord(char) > 0xffff else 1 for char in value))

    def test_write_reason_counts_paths_only_for_windows_missing_heuristic(self):
        from freevideo_engine import offline_errors
        filename = '/valid-byte-\udcff/' + 'a' * 300
        with patch.object(offline_errors, 'path_chars', side_effect=UnicodeEncodeError('utf-16', '\udcff', 0, 1, 'fixture')) as count:
            for win in (False, True):
                for code, expected in ((errno.ENOSPC, 'disk'), (errno.EACCES, 'permission'),
                                       (errno.ENAMETOOLONG, 'path'), (errno.EIO, 'read')):
                    self.assertEqual(write_reason(OSError(code, 'original', filename), windows=win), expected)
                for code, expected in ((5, 'permission'), (112, 'disk'), (206, 'path'), (123, 'other')):
                    error = OSError(errno.ENOENT, 'original', filename)
                    error.winerror = code
                    self.assertEqual(write_reason(error, windows=win), expected)
            self.assertEqual(write_reason(OSError(errno.ENOENT, 'missing', filename), windows=False), 'missing')
            count.assert_not_called()
            self.assertEqual(write_reason(OSError(errno.ENOENT, 'missing', filename), windows=True), 'missing')
            self.assertEqual(count.call_count, 1)
        self.assertEqual(write_reason(OSError(errno.ENOSPC, 'full', filename), windows=False), 'disk')

    def test_runner_stdout_and_structured_progress_only_strip_windows_prefixes(self):
        from freevideo_engine import desktop_runtime as desktop
        prefixed = r'\\?\UNC\server\share\中文 空格\first'
        second = r'\\?\C:\folder\second'
        ordinary = r'\\server\share\中文 空格\first'
        def messages(first, last):
            error = str(OSError(errno.EACCES, 'original OS message', first, None, last))
            failure = dict(event='freevideo_ui', kind='failure', error=error, path=first,
                           paths=[last, dict(filename=first)], errno=errno.EACCES)
            local = dict(event='local_model_progress', phase='copy', file=first, done=1, total=2)
            prepared = dict(event='freevideo_ui', kind='progress', path=last, detail=error)
            return error + '\r\n' + json.dumps(failure) + '\n' + json.dumps(local) + '\n', failure, prepared
        raw, failure, prepared = messages(prefixed, second)
        clean, clean_failure, clean_prepared = messages(ordinary, r'C:\folder\second')
        for win in (False, True):
            with self.subTest(windows=win), tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                events = queue.Queue()
                runner = desktop.Runner(base, events, base / 'logs')
                child = Mock(stdout=io.StringIO(raw))
                child.wait.return_value = 1
                def prepare(action, root, env, progress):
                    progress(prepared)
                    return env
                with patch.object(paths, 'is_windows', return_value=win), \
                        patch.object(desktop.processes, 'popen', return_value=child), \
                        patch.object(runner, 'prepare', side_effect=prepare):
                    runner._run_awake('check', base, ['check'])
                rows = list(events.queue)
                expected_prepared = clean_prepared if win else prepared
                expected_failure = clean_failure if win else failure
                expected = json.dumps(expected_prepared) + '\n' + (clean if win else raw)
                done = next(row for kind, row in rows if kind == 'done')
                self.assertEqual(done['output'], expected)
                self.assertEqual(done['error'], expected_failure['error'])
                self.assertEqual((Path(done['log']) / 'launcher.log').read_bytes(), expected.replace('\n', os.linesep).encode('utf-8'))
                self.assertEqual(''.join(row for kind, row in rows if kind == 'log'), expected)
                progress = [row for kind, row in rows if kind == 'progress']
                self.assertEqual(progress[:2], [expected_prepared, expected_failure])
                self.assertEqual(progress[2]['name'], ordinary if win else prefixed)
                self.assertEqual(done['status'], 'failed')
                self.assertEqual(done['returncode'], 1)

    def test_publish_target_appearing_after_exists_keeps_both_contents(self):
        from freevideo_engine import file_ops
        with tempfile.TemporaryDirectory() as folder:
            source, target = Path(folder) / 'stage', Path(folder) / 'final'
            source.write_bytes(b'new download')
            original_exists = Path.exists
            checked = []
            def exists(path):
                result = original_exists(path)
                # The publisher may name the target in its extended spelling.
                if Path(paths.plain(path)) == target and not result:
                    checked.append(Path(paths.plain(path)))
                    target.write_bytes(b'competing download')
                return result
            def windows_rename(path, destination):
                # Model Windows rename's exclusive destination semantics using
                # real files on Linux. Path.replace stays real for the mutation.
                os.link(path, destination)
                path.unlink()
            with patch.object(Path, 'exists', exists), patch.object(Path, 'rename', windows_rename):
                with self.assertRaises(FileExistsError, msg='publication must refuse a target appearing after exists()'):
                    file_ops.publish(source, target)
            self.assertEqual(checked, [target])
            self.assertEqual(source.read_bytes(), b'new download')
            self.assertEqual(target.read_bytes(), b'competing download')

    def test_plain_data_preserves_baseline_settings_input_types(self):
        from freevideo_engine.launcher_settings import sanitize
        value = dict(model_dirs=('C:\\models',), offline_models=('C:\\pack',))
        baseline = baseline_module('launcher_settings').sanitize(value)
        for windows in (False, True):
            with self.subTest(windows=windows), patch.object(paths, 'is_windows', return_value=windows):
                self.assertEqual(paths.plain_data(value), value)
                self.assertEqual(sanitize(value), baseline)
        with patch.object(paths, 'is_windows', return_value=True):
            self.assertEqual(paths.plain_data(('\\\\?\\C:\\file',)), ('C:\\file',))

    def test_windows_sqlite_read_uri_keeps_extended_filename_and_readonly_mode(self):
        from freevideo_engine.compatibility import _read_uri
        from urllib.parse import urlsplit, unquote
        for path in ('C:\\中文 空格\\compatibility.sqlite3', '\\\\server\\share\\compatibility.sqlite3'):
            uri = urlsplit(_read_uri(path, windows=True))
            self.assertEqual(uri.netloc, '')
            self.assertEqual(unquote(uri.path), paths.extended(path, windows=True))
            self.assertEqual(uri.query, 'mode=ro')

    def test_the_canvases_and_the_timings_are_read_from_a_network_folder(self):
        # On a Windows share as_uri() names the server as the address's host, which SQLite refuses.
        import contextlib
        import platform
        import sqlite3
        from freevideo_engine import canvas_store, comfy_bridge, compatibility
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.addCleanup(os.chdir, os.getcwd())
            os.chdir(root)              # the extended name is an ordinary relative file name here
            store = canvas_store.CanvasStore(root / 'canvas.db')
            store.create(title='One', document=dict(cards=[dict(id='a', type='text', text='kept words', rect=dict(x=0, y=0, w=9, h=9))]))
            store.close()
            shape, seconds = dict(width=1344, height=768, frames=243), dict(load_seconds=30., sample_seconds=720., decode_save_seconds=180.)
            with contextlib.closing(sqlite3.connect(root / 'resource-history.sqlite3')) as db, db:
                db.execute('CREATE TABLE attempts (started REAL, state TEXT, identity_json TEXT, geometry_json TEXT, observation_json TEXT)')
                db.execute("INSERT INTO attempts VALUES (0, 'success', ?, ?, ?)", (json.dumps(dict(gpu=dict(uuid='GPU-1'), system=platform.system())),
                           json.dumps(shape), json.dumps(dict(full_request=True, validated=True, stage_seconds=seconds))))
            share = lambda name: '\\\\?\\UNC\\server\\share\\' + name
            for name in ('canvas.db', 'resource-history.sqlite3'):
                (root / name).with_name(share(name)).write_bytes((root / name).read_bytes())
            with patch.object(Path, 'as_uri', lambda path: 'file://server/share/' + path.name), \
                    patch.object(compatibility, 'io_path', lambda path, windows=None: Path(share(Path(path).name))):
                self.assertIn('kept words', ''.join(canvas_store.held_texts(root / 'canvas.db')))
                self.assertTrue(comfy_bridge.progress_history_forecast(root, dict(gpu_uuid='GPU-1'), shape))

    @posix_windows_simulation
    def test_existing_cache_scan_and_clean_use_extended_io_and_plain_plan(self):
        from tests.fake_long_paths import ExtendedFilesystem
        from freevideo_engine import installation_cleanup as cleanup
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)/'engine'
            wheel = root/'downloads/torch-wheels/fixture.whl'
            wheel.parent.mkdir(parents=True)
            wheel.write_bytes(b'abc')
            with ExtendedFilesystem(root) as filesystem, \
                    patch('freevideo_engine.torch_download.catalog', return_value=[dict(filename='fixture.whl', bytes=3)]):
                plan = cleanup.scan(root)
                self.assertEqual(plan['bytes'], 3)
                self.assertNotIn(filesystem.prefix, str(plan))
                self.assertEqual(cleanup.clean(plan), dict(released_bytes=3, skipped=0))
            self.assertFalse(wheel.exists())

    @posix_windows_simulation
    def test_online_selection_frozen_defaults_and_runner_boundaries_are_plain(self):
        from tests.fake_long_paths import ExtendedFilesystem
        from freevideo_engine import desktop_runtime as desktop, comfy_launcher_runtime as runtime
        from freevideo_engine.comfy_setup import SetupRunner
        repository = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            extraction = base/'extraction'
            extraction.mkdir()
            (extraction/'engine-source').symlink_to(repository, target_is_directory=True)
            engine = base/'install/FreeVideo-engine'
            engine.mkdir(parents=True)
            comfy = base/'install/ComfyUI'
            comfy.mkdir()
            setup = Mock()
            setup.status.return_value = dict(plan={})
            controller = runtime.Controller(repository)
            with ExtendedFilesystem(base) as filesystem, \
                    patch.object(runtime, 'Setup', return_value=setup), \
                    patch.object(runtime, 'installation', side_effect=ValueError('unfinished')), \
                    patch.object(controller, '_wait_setup', return_value=dict(plan={})), \
                    patch.object(sys, 'frozen', True, create=True), \
                    patch('freevideo_engine.linux_bundle.frozen_linux', return_value=False), \
                    patch('freevideo_engine.comfy_environment.with_private_compiler'), \
                    patch.object(sys, '_MEIPASS', str(extraction), create=True), \
                    patch.object(desktop, 'launcher_root', return_value=base/'frozen'):
                controller._inspect(dict(comfy=str(comfy), engine=str(engine), model_dirs=[str(comfy)]))
                source = Path(controller.selection['source'])
                self.assertNotIn(filesystem.prefix, str(controller.selection))
                self.assertNotIn('\\\\?\\', str(controller.selection))
                setup.inspect.assert_called_once()
                self.assertEqual(setup.inspect.call_args.args[0]['extra_libraries'], [str(comfy)])
                frozen = desktop.materialize_source()
                self.assertEqual(desktop.materialize_source(), frozen)
                self.assertNotIn(filesystem.prefix, str(frozen))
                self.assertTrue(desktop.matching_source(repository, source))
                events = queue.Queue()
                runner = SetupRunner(source, events, base/'logs')
                windows_command = desktop.Runner(source, events).command(engine, ['check'])
                self.assertIn('-File', windows_command)
                self.assertNotIn(filesystem.prefix, str(windows_command))
                self.assertNotIn('\\\\?\\', str(windows_command))
                child = Mock(stdout=io.StringIO(''))
                child.wait.return_value = 0
                with patch.object(desktop.processes, 'popen', return_value=child) as popen:
                    runner._run_awake('check', engine, ['check'])
                popen.assert_called_once()
                argv, kwargs = popen.call_args.args[0], popen.call_args.kwargs
                for boundary in (argv, kwargs['cwd'], kwargs['env']):
                    self.assertNotIn(filesystem.prefix, str(boundary))
                    self.assertNotIn('\\\\?\\', str(boundary))
                self.assertEqual(kwargs['env']['PYTHONPATH'], str(source))
                self.assertEqual(kwargs['env']['FREEVIDEO_HOME'], str(engine))
                rows = []
                while not events.empty():
                    rows.append(events.get())
                self.assertNotIn(filesystem.prefix, str(rows))

    def test_drive_unc_unicode_spaces_and_normalization_roundtrip(self):
        for ordinary, extended in (
                ('C:/中文 空格/a/../file.bin', '\\\\?\\C:\\中文 空格\\file.bin'),
                ('\\\\server\\share\\中文 空格\\file.bin', '\\\\?\\UNC\\server\\share\\中文 空格\\file.bin')):
            self.assertEqual(paths.extended(ordinary, windows=True), extended)
            self.assertEqual(paths.extended(extended, windows=True), extended)
            self.assertEqual(paths.extended(paths.plain(extended, windows=True), windows=True), extended)
            self.assertNotIn('\\..\\', extended)
        self.assertEqual(paths.plain('C:\\plain', windows=True), 'C:\\plain')

    def test_device_namespaces_are_refused(self):
        for name in ('\\\\.\\pipe\\name', '\\\\?\\GLOBALROOT\\Device'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                paths.extended(name, windows=True)

    def test_real_windows_io_path_and_win32_spelling_exceptions(self):
        for ordinary in ('C:\\中文 空格\\file', '\\\\server\\share\\file'):
            with self.subTest(path=ordinary):
                expected = paths.extended(ordinary, windows=True)
                self.assertEqual(str(paths.io_path(ordinary, windows=True)), expected)
                self.assertEqual(str(paths.io_path(expected, windows=True)), expected)
        for name in ('file', 'C:foo', '\\rooted', '../file', '~not_a_real_user.zip',
                     'C:\\FV.\\file', 'C:\\FV \\file', 'C:\\CON\\file',
                     'C:\\NUL.txt', 'C:\\COM1.bin', 'C:\\lpt9.data',
                     '\\\\server\\share\\AUX.log', 'C:\\COM¹.txt'):
            with self.subTest(path=name):
                self.assertEqual(paths.extended(name, windows=True), name)
                self.assertEqual(paths.io_path(name, windows=True), Path(name))
        self.assertEqual(str(paths.io_path('\\\\?\\C:\\FV.\\file', windows=True)),
                         '\\\\?\\C:\\FV.\\file')

    def test_non_windows_spelling_is_unchanged(self):
        for name in ('../relative', '/中文 空格/file', '\\\\?\\C:\\file'):
            self.assertEqual(paths.extended(name, windows=False), name)
            self.assertEqual(paths.plain(name, windows=False), name)
        for name in ('~not_a_real_user.zip', '~/literal', '../relative'):
            self.assertEqual(paths.io_path(name, windows=False), Path(name))

    def test_publish_converts_ordinary_inputs_with_real_windows_io_path(self):
        from freevideo_engine import file_ops
        source, target = 'C:\\中文 安装\\stage', 'C:\\中文 安装\\final'
        with patch.object(paths, 'is_windows', return_value=True), \
                patch.object(Path, 'exists', return_value=False), \
                patch.object(Path, 'is_symlink', return_value=False), \
                patch.object(Path, 'rename') as rename:
            file_ops.publish(source, target)
        self.assertEqual(rename.call_args.args, (paths.io_path(target, windows=True),))

    def test_json_writer_strips_absolute_keys_and_values_and_keeps_staging_name(self):
        from freevideo_engine import monitoring
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'ledger.json'
            original = monitoring.tempfile.NamedTemporaryFile
            with patch.object(paths, 'is_windows', return_value=True), \
                    patch.object(monitoring.tempfile, 'NamedTemporaryFile', wraps=original) as temporary:
                monitoring.save(target, {'\\\\?\\C:\\file': ['\\\\?\\UNC\\server\\share\\file']})
            raw = target.read_text()
            self.assertNotIn('\\\\?\\', raw)
            self.assertNotIn('\\\\\\\\?\\\\', raw)
            self.assertEqual(json.loads(raw), {'C:\\file': ['\\\\server\\share\\file']})
            self.assertEqual(temporary.call_args.kwargs['prefix'], 'ledger.json.')
            self.assertEqual(temporary.call_args.kwargs['suffix'], '.tmp')

    def test_config_keys_values_and_error_text_do_not_expose_prefix(self):
        with patch.object(paths, 'is_windows', return_value=True):
            value = {'\\\\?\\C:\\file': ['\\\\?\\UNC\\server\\share\\file']}
            self.assertEqual(paths.plain_data(value), {'C:\\file': ['\\\\server\\share\\file']})
            error = OSError(errno.ENOENT, 'missing', '\\\\?\\C:\\中文 空格\\file')
            self.assertNotIn('?', paths.plain_text(error))
            self.assertIn('[Errno 2]', paths.plain_text(error))

    def test_os_error_reason_boundary_and_bilingual_copy(self):
        for code, reason in ((errno.EACCES, 'permission'), (errno.ENOSPC, 'disk'),
                             (errno.ENAMETOOLONG, 'path'), (errno.EIO, 'read'), (errno.EBUSY, 'in-use'),
                             (errno.EINVAL, 'other')):
            self.assertEqual(write_reason(OSError(code, 'raw OS error'), windows=True), reason)
            for zh in (False, True):
                self.assertTrue(guidance(reason, zh))
                self.assertNotIn('[Errno', guidance(reason, zh))
        for size, reason in ((247, 'missing'), (248, 'path'), (300, 'path')):
            error = OSError(errno.ENOENT, 'missing', 'C:\\' + 'a' * (size - 3))
            self.assertEqual(write_reason(error, windows=True), reason)
            self.assertEqual(write_reason(error, windows=False), 'missing')
        error = OSError(errno.ENOENT, 'missing', '\\\\?\\C:\\' + 'a' * 245)
        self.assertEqual(write_reason(error, windows=True), 'path')

    def test_import_failure_copy_is_the_reviewed_wording(self):
        from freevideo_engine.offline_errors import guidance
        self.assertEqual(guidance('permission', True), '离线包未能导入：当前账户没有所选文件夹的写入权限。请换一个文件夹再导入。')
        self.assertEqual(guidance('disk', False), 'The offline package could not be imported: the drive is full. '
                         'Free up space or choose a folder on another drive, then import again.')
        self.assertEqual(guidance('other', True), '离线包未能导入。请换一个文件夹再导入。')
        self.assertEqual(guidance('other', False), 'The offline package could not be imported. Choose another folder and import again.')
        self.assertEqual(guidance('path', True, windows=True),
                         '离线包未能导入：所选文件夹的路径太长，部分文件无法保存。请换一个路径更短的文件夹再导入，例如 D:\\FreeVideo。')
        self.assertEqual(guidance('path', True, windows=False),
                         '离线包未能导入：所选文件夹的路径太长，部分文件无法保存。请换一个路径更短的文件夹再导入。')
        self.assertEqual(guidance('path', False, windows=True),
                         'The offline package could not be imported: the path of the chosen folder is too long to save some of '
                         'the files. Choose a folder with a shorter path, such as D:\\FreeVideo, and import again.')
        self.assertEqual(guidance('path', False, windows=False),
                         'The offline package could not be imported: the path of the chosen folder is too long to save some of '
                         'the files. Choose a folder with a shorter path and import again.')
        for reason in ('permission', 'disk', 'path', 'in-use', 'missing', 'read', 'other', 'import-title'):
            for windows in (True, False):
                text = guidance(reason, False, windows=windows)
                self.assertFalse(set(text) & set('’‘“”'), text)
                self.assertNotIn('%s', text)

    def test_winerror_precedes_errno_and_missing_path_heuristic(self):
        # A missing file that a long path does not explain is reported as missing (moved, deleted, disconnected).
        for winerror, size, reason in ((206, 20, 'path'), (2, 247, 'missing'),
                (3, 247, 'missing'), (2, 248, 'path'), (3, 248, 'path'),
                (5, 300, 'permission'), (112, 300, 'disk'), (123, 300, 'other'),
                (32, 300, 'in-use'), (23, 300, 'read')):
            error = OSError(errno.ENAMETOOLONG, 'raw detail', 'C:\\' + 'a' * (size - 3))
            error.winerror = winerror
            self.assertEqual(write_reason(error, windows=True), reason)

    def test_runtime_budget_can_receive_alias_length(self):
        packages = [dict(kind='runtime', configuration=dict(comfy='ComfyUI'),
                         files=[dict(path='ComfyUI/comfy/long.py')]),
                    dict(kind='models', files=[dict(path='models/encoder/file')])]
        real = runtime_budget(packages, 240)
        alias = runtime_budget(packages, 40)
        self.assertTrue(real['exceeds_limit'])
        self.assertFalse(alias['exceeds_limit'])
        self.assertEqual(real['longest_path_chars'] - alias['longest_path_chars'], 200)
        self.assertEqual(real['longest'][0]['path'], 'ComfyUI/comfy/long.py')

    def test_packaging_budget_pass_failure_and_utf16_units(self):
        self.assertEqual(check_package_paths(['a' * 198])[0]['chars'], 198)
        self.assertEqual(check_package_paths(['a' * 218])[0]['chars'], 218)
        with self.assertRaisesRegex(ValueError, '219:'):
            check_package_paths(['a' * 219, 'short'])
        with self.assertRaisesRegex(ValueError, '220:'):
            check_package_paths(['😀' * 110])


@posix_windows_simulation
class LauncherSelfIOTests(unittest.TestCase):
    """Four launcher-owned entries: real old functions fail, new entries convert.

    This checks function-local I/O arguments, not a whole-baseline runtime.
    ExtendedFilesystem still exercises the real io_path conversion.
    """

    def setUp(self):
        from freevideo_engine import comfy_launcher_runtime, desktop_shortcut
        self.runtime = comfy_launcher_runtime
        self.shortcut = desktop_shortcut
        temporary = tempfile.TemporaryDirectory(prefix='launcher-self-io-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.deep = self.base
        while len(str(self.deep)) <= 300:
            self.deep /= 'long-' + 'x' * 60
        self.assertGreater(len(str(self.deep)), 300)

    def filesystem(self, root, *, strict_resolve=False):
        from tests.fake_long_paths import ExtendedFilesystem

        class LimitedFilesystem(ExtendedFilesystem):
            def mapped(self, value, operation):
                if hasattr(value, 'entry') and hasattr(value, 'path'):
                    value = value.path  # shutil also accepts the fake scandir entry.
                if isinstance(value, (str, bytes, os.PathLike)):
                    raw = os.fsdecode(value)
                    if raw.startswith(self.protected) and not raw.startswith(self.prefix):
                        self.calls.append((operation, raw))
                        if strict_resolve and operation in ('lstat', 'readlink'):
                            raise AssertionError('Unprefixed resolve: ' + raw)
                        # Path.is_file/is_dir suppress this error just as on Windows.
                        raise OSError(errno.ENAMETOOLONG, 'Simulated Win32 long path', raw)
                return super().mapped(value, operation)

            def _install(self):
                super()._install()
                # copy2/copytree's Linux metadata APIs are outside the original
                # fake backend; map them without replacing the copy operations.
                for name in ('utime', 'chmod', 'listxattr', 'getxattr', 'setxattr'):
                    if hasattr(os, name):
                        original = getattr(os, name)
                        def wrapper(path, *args, _original=original, _name=name, **kwargs):
                            return _original(self.mapped(path, _name), *args, **kwargs)
                        self.stack.enter_context(patch.object(os, name, wrapper))
                return self

        return LimitedFilesystem(root)

    def fixture(self, root):
        comfy = root / 'ComfyUI'
        node = comfy / 'custom_nodes/FreeVideo'
        node.mkdir(parents=True)
        for name in ('main.py', 'folder_paths.py'):
            (comfy / name).write_text('# user file\n', encoding='utf-8')
        (comfy / 'comfy_api/latest').mkdir(parents=True)
        python = root / 'python/python.exe'
        python.parent.mkdir()
        python.write_bytes(b'python')
        engine = root / 'engine'
        log = engine / 'launcher/comfy-runs/run/console.log'
        log.parent.mkdir(parents=True)
        log.write_text('console\n', encoding='utf-8')
        source = engine / 'launcher/source/installed'
        (source / 'freevideo_engine').mkdir(parents=True)
        (source / 'freevideo_engine/comfy_nodes.py').write_text('# node\n', encoding='utf-8')
        (source / 'freevideo_engine/bootstrap.py').write_text('# setup\n', encoding='utf-8')
        (source / '__init__.py').write_text('# source\n', encoding='utf-8')
        entry = b'# managed loader\n'
        (node / '__init__.py').write_bytes(entry)
        (node / 'freevideo-launcher.json').write_text(json.dumps(dict(
            protocol=self.runtime.PROTOCOL, source=str(source), engine_root=str(engine),
            entry_sha256=hashlib.sha256(entry).hexdigest())), encoding='utf-8')
        return dict(root=str(comfy), engine=str(engine), source=str(source), python=str(python)), log

    def assert_plain(self, *values):
        for value in values:
            self.assertNotIn('/__extended__', str(value))
            self.assertNotIn('\\\\?\\', str(value))

    def restore_with(self, module, record):
        controller = module.Controller(record['source'])
        from freevideo_engine import desktop_runtime
        with patch.object(module, 'installation', return_value=(Path(record['engine']), {})) as installation, \
                patch.object(desktop_runtime, 'matching_source', return_value=True), \
                patch.object(sys, 'frozen', False, create=True):
            result = controller.restore(dict(installation=record))
        return result, controller, installation.call_args

    def test_the_folders_of_an_installation_under_a_long_root_are_found_and_returned_plain(self):
        from freevideo_engine import installed_files
        record, _ = self.fixture(self.deep)
        (self.deep / 'FreeVideo-engine').mkdir()
        with self.filesystem(self.deep):
            found, (files, engine) = installed_files.existing(self.deep), installed_files.chosen(str(self.deep))
        self.assertEqual([str(p) for p in (found, files, engine)],
                         [record['root'], record['root'], str(self.deep / 'FreeVideo-engine')])

    def test_attach_console_long_root_old_fails_new_writes_plain(self):
        record, log = self.fixture(self.deep)
        old = baseline_module('comfy_launcher_runtime', 'a1c5c3c9').Controller(record['source'])
        new = self.runtime.Controller(record['source'])
        old.selection = new.selection = record
        with self.filesystem(self.deep, strict_resolve=True):
            with self.assertRaises(AssertionError):
                old.attach_console(dict(console_log=str(log)))
            self.assertIsNone(new.attach_console(dict(console_log=str(log))))
            sources = new.terminal_sources()
            # Reopening must read the same real log with the saved relative name.
            reopened = self.runtime.Controller(record['source'])
            reopened.restore_terminal(record['engine'])
            self.assertEqual(reopened.server_log, log)
        text = (Path(record['engine']) / 'launcher/comfy-console.json').read_text(encoding='utf-8')
        self.assertEqual(json.loads(text), dict(log='comfy-runs/run/console.log'))
        self.assertEqual(new.server_log, log)
        self.assert_plain(new.server_log, sources, text)
        outside = self.base / 'outside.log'
        outside.write_text('user file', encoding='utf-8')
        with self.filesystem(self.deep), self.assertRaises(ValueError):
            new.attach_console(dict(console_log=str(outside)))
        self.assertEqual(outside.read_text(encoding='utf-8'), 'user file')

    def test_restore_long_root_old_false_new_ready_with_plain_boundaries(self):
        record, _ = self.fixture(self.deep)
        old = baseline_module('comfy_launcher_runtime', 'a1c5c3c9')
        with self.filesystem(self.deep):
            self.assertFalse(self.restore_with(old, record)[0])
            result, controller, call = self.restore_with(self.runtime, record)
        self.assertTrue(result)
        self.assertEqual(controller.state['status'], 'ready')
        self.assertEqual(call.args, (Path(record['source']), {'FREEVIDEO_HOME': record['engine']}))
        self.assert_plain(controller.selection, controller.state, call)
        (Path(record['source']) / 'freevideo_engine/bootstrap.py').unlink()
        with self.filesystem(self.deep):
            self.assertFalse(self.restore_with(self.runtime, record)[0])

    def launcher_copy(self, module, root, *, fail=False):
        from freevideo_engine import launcher_update
        executable = root / 'distribution/FreeVideo.exe'
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.write_bytes(b'launcher')
        internal = executable.parent / '_internal'
        internal.mkdir(exist_ok=True)
        (internal / 'payload.txt').write_text('payload\n', encoding='utf-8')
        parent = root / 'launcher/application'
        # The real copies_folder chooses FREEVIDEO_LAUNCHER_HOME for deep roots.
        from freevideo_engine import desktop_runtime
        with patch.object(sys, 'frozen', True, create=True), patch.object(sys, 'executable', str(executable)), \
                patch.object(desktop_runtime, 'launcher_root', return_value=root / 'launcher'), \
                patch.object(launcher_update, 'current_build', return_value={'packaging': 'onedir'}):
            if fail:
                with patch.object(module.shutil, 'copytree', side_effect=OSError(errno.ENOSPC, 'full')):
                    with self.assertRaises(OSError):
                        module.launcher_target(root / 'engine', root)
                return parent
            first = module.launcher_target(root / 'engine', root)
            self.assertEqual(module.launcher_target(root / 'engine', root), first)
            return first

    def test_launcher_copy_long_root_old_fails_new_copies_renames_and_cleans_plain(self):
        old = baseline_module('desktop_shortcut', 'a1c5c3c9')
        # Construct source outside the guard; the existing fake backend maps all
        # descendant copytree operations, while forbidding ordinary long I/O.
        self.launcher_copy(self.shortcut, self.deep)
        shutil.rmtree(self.deep / 'launcher/application')
        from freevideo_engine import launcher_update, desktop_runtime
        executable = self.deep / 'distribution/FreeVideo.exe'
        with self.filesystem(self.deep) as filesystem, \
                patch.object(self.shortcut, 'plain', filesystem.plain), \
                patch.object(sys, 'frozen', True, create=True), patch.object(sys, 'executable', str(executable)), \
                patch.object(desktop_runtime, 'launcher_root', return_value=self.deep / 'launcher'), \
                patch.object(launcher_update, 'current_build', return_value={'packaging': 'onedir'}):
            with self.assertRaises(OSError):
                old.launcher_target(self.deep / 'engine', self.deep)
            result = self.shortcut.launcher_target(self.deep / 'engine', self.deep)
            self.assertEqual(self.shortcut.launcher_target(self.deep / 'engine', self.deep), result)
            # A copy interruption exercises the unchanged finally/rmtree rule.
            target = paths.io_path(result[0])
            target.write_bytes(b'unreadable old launcher')
            with patch.object(self.shortcut.shutil, 'copytree', side_effect=OSError(errno.ENOSPC, 'full')):
                with self.assertRaises(OSError):
                    self.shortcut.launcher_target(self.deep / 'engine', self.deep)
            repaired = self.shortcut.launcher_target(self.deep / 'engine', self.deep)
            self.assertNotEqual(repaired[0], result[0])  # Existing bad copy stays; original collision rule.
            desktop, menu = self.base / 'Desktop', self.base / 'Programs'
            desktop.mkdir(); menu.mkdir()
            def write_link(path, target, arguments, working_directory, icon):
                self.assert_plain(target, arguments, working_directory, icon)
                path.write_text(json.dumps(dict(target=str(target), arguments=arguments,
                    working_directory=str(working_directory), icon=str(icon))), encoding='utf-8')
            with patch.object(self.shortcut, 'windows', return_value=True), \
                    patch.object(self.shortcut, 'desktop_directory', return_value=desktop), \
                    patch.object(self.shortcut, 'start_menu_directory', return_value=menu), \
                    patch.object(self.shortcut, 'read_link_targets', return_value={}), \
                    patch.object(self.shortcut, 'write_link', side_effect=write_link):
                link = self.shortcut.create(self.deep / 'engine', self.deep)
        self.assert_plain(result, repaired, link, (desktop / 'FreeVideo.lnk').read_text(encoding='utf-8'),
                          (self.deep / 'engine/launcher/desktop-shortcut.json').read_text(encoding='utf-8'))
        self.assertEqual((result[0].parent / '_internal/payload.txt').read_text(encoding='utf-8'), 'payload\n')
        self.assertFalse(list((self.deep / 'launcher/application').glob('launcher-*')))
        operations = {op for op, value in filesystem.calls if value.startswith(filesystem.prefix)}
        self.assertTrue({'open', 'stat', 'scandir', 'mkdir', 'rename', 'rmdir'} <= operations, operations)
        self.assertIn('unlink', {op for op, _ in filesystem.calls})  # rmtree uses dir_fd-relative leaves on Linux.

    def compare_calls(self, operation):
        # Real baseline functions, same fixture and UUID, real filesystem calls.
        # Non-Windows bytes (including surrogateescape) and short spelling stay
        # unchanged. Extended Windows conversion itself has separate tests.
        for name, windows in (('short', False), ('non-windows-\udcff', False), ('short-windows', True)):
            with self.subTest(path=name), patch.object(paths, 'is_windows', return_value=False):
                root = self.base / name
                record, log = self.fixture(root)
                results = []
                for module in (baseline_module('desktop_shortcut', 'a7b83731') if operation == 'copy' else baseline_module('comfy_launcher_runtime'),
                               self.shortcut if operation == 'copy' else self.runtime):
                    original_scandir = os.scandir
                    with self.filesystem(self.base / 'never-accessed') as filesystem, \
                            patch.object(paths, 'is_windows', return_value=windows), \
                            patch.object(module, 'plain', filesystem.plain, create=True), \
                            patch.object(os, 'scandir', side_effect=lambda path: original_scandir(filesystem.mapped(path, 'scandir'))), \
                            patch.object(tempfile, '_get_candidate_names', side_effect=lambda: iter(['fixedname'])):
                        if operation == 'attach':
                            controller = module.Controller(record['source'])
                            controller.selection = record
                            result = (controller.attach_console(dict(console_log=str(log))), controller.server_log)
                        else:
                            # How a program's digest is come by is the new module's own (test_comfy_launcher); all else is compared.
                            with patch.object(module.uuid, 'uuid4', return_value=types.SimpleNamespace(hex='0' * 32)), \
                                    patch.object(module, 'program_digest', lambda engine, path, keep=True: module.digest(path), create=True):
                                result = self.launcher_copy(module, root)
                        calls = [(op, filesystem.plain(value) if windows else value)
                                 for op, value in filesystem.calls if filesystem.plain(value).startswith(str(root))]
                    after = {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()}
                    results.append((result, calls, after))
                    if operation == 'attach':
                        (Path(record['engine']) / 'launcher/comfy-console.json').unlink()
                    elif operation == 'copy':
                        shutil.rmtree(root / 'engine/launcher/application')
                        shutil.rmtree(root / 'distribution')
                self.assertEqual(results[0], without_lan_additions(results[1], results[0]))

    def test_attach_console_non_windows_and_short_io_matches_3ce2199e(self):
        self.compare_calls('attach')

    def test_launcher_copy_non_windows_and_short_io_matches_a7b83731(self):
        self.compare_calls('copy')

    def test_self_io_errors_keep_codes_and_plain_windows_details_only(self):
        from freevideo_engine import installed_files
        controller = self.runtime.Controller(self.base)
        controller.selection = {'engine': str(self.deep / 'engine')}
        first, second = r'\\?\C:\用户\first', r'\\?\UNC\server\share\second'
        for windows in (False, True):
            for module, call in ((installed_files, lambda: installed_files.existing(self.deep)),
                                 (self.runtime, lambda: controller.attach_console({'console_log': str(self.deep / 'console.log')})),
                                 (self.shortcut, lambda: self.shortcut.launcher_target(self.deep, self.base))):
                for kind in ('os', 'value'):
                    with self.subTest(windows=windows, entry=call, kind=kind):
                        error = (OSError(errno.EACCES, 'access: ' + repr(first), first, None, second)
                                 if kind == 'os' else ValueError('outside: ' + repr(first)))
                        original = str(error), error.args
                        if kind == 'os':
                            error.winerror = 5
                        with patch.object(paths, 'is_windows', return_value=windows), \
                                patch.object(module, 'resolved', side_effect=error), \
                                patch.object(sys, 'frozen', True, create=True):
                            with self.assertRaises(type(error)) as caught:
                                call()
                        self.assertIs(caught.exception, error)
                        if windows:
                            self.assert_plain(str(error), error.args)
                            if kind == 'os':
                                self.assertEqual((error.errno, error.winerror, error.filename, error.filename2),
                                    (errno.EACCES, 5, r'C:\用户\first', r'\\server\share\second'))
                        else:
                            self.assertEqual((str(error), error.args), original)


class LongPathProcessTests(unittest.TestCase):
    """A process started from a runtime's short folder has Windows accept its real, long paths."""

    def setUp(self):
        from unittest.mock import patch
        from freevideo_engine import long_paths
        self.long_paths, self.patch = long_paths, patch
        forgotten = patch.object(long_paths, '_system_setting', None)
        forgotten.start()
        self.addCleanup(forgotten.stop)
        import ctypes
        self.unchanged = ctypes.CDLL.__init__

    def windows_library(self, field=0x04):
        """ntdll as the mark uses it: the answer is bit 7 of the byte the process keeps."""
        import ctypes
        block = (ctypes.c_ubyte * 8)()
        block[3] = field

        class Function:
            argtypes = restype = None

            def __init__(self, action):
                self.action = action

            def __call__(self):
                return self.action()
        library = types.SimpleNamespace(RtlGetCurrentPeb=Function(lambda: ctypes.addressof(block)),
                                        RtlAreLongPathsEnabled=Function(lambda: block[3] >> 7))
        return block, library

    def test_the_mark_name_is_the_one_children_are_started_with(self):
        from freevideo_engine import launch_view
        self.assertEqual(self.long_paths.VIEW_ENV, launch_view.VIEW_ENV)

    def test_every_windows_process_is_marked_and_only_one_from_a_short_folder_loads_through_it(self):
        for windows, marked, expected in ((False, True, (0, 0)), (True, False, (1, 0)), (False, False, (0, 0)), (True, True, (1, 1))):
            environment = {self.long_paths.VIEW_ENV: 'C:\\short|D:\\real'} if marked else {}
            with self.subTest(windows=windows, marked=marked), \
                 self.patch.object(self.long_paths, 'is_windows', return_value=windows), \
                 self.patch.dict(os.environ, environment), \
                 self.patch.object(self.long_paths, 'libraries_through_the_view') as through, \
                 self.patch.object(self.long_paths, 'long_path_process') as mark:
                if not marked:
                    os.environ.pop(self.long_paths.VIEW_ENV, None)
                self.long_paths.start_process()
                self.assertEqual((mark.call_count, through.call_count), expected)

    def test_importing_the_package_runs_the_start(self):
        code = ('from unittest.mock import patch\n'
                'import freevideo_engine.long_paths as lp\n'
                'import importlib, freevideo_engine\n'
                'with patch.object(lp, "start_process") as start:\n'
                '    importlib.reload(freevideo_engine)\n'
                'print(start.call_count)\n')
        root = Path(__file__).resolve().parents[1]
        done = subprocess.run([sys.executable, '-B', '-c', code], cwd=root, capture_output=True, text=True)
        self.assertEqual(done.stdout.strip(), '1', done.stderr[-400:])

    def test_a_library_under_the_real_folder_is_loaded_through_the_short_one(self):
        import ctypes
        loaded = []

        def recorded(library, name, *arguments, **options):
            loaded.append((name, arguments, options))
        real, short = os.path.abspath('real-folder'), os.path.abspath('short')
        inside = os.path.join(real, 'python', 'Lib', 'site-packages', 'package', '_C.pyd')
        with self.patch.object(ctypes.CDLL, '__init__', recorded), \
             self.patch.dict(os.environ, {self.long_paths.VIEW_ENV: short + '|' + real}):
            self.long_paths.libraries_through_the_view()
            self.long_paths.libraries_through_the_view()  # Once is enough; a second call adds nothing.
            ctypes.CDLL(inside)
            ctypes.CDLL(Path(inside), 3, use_errno=True)
            for other in ('kernel32', os.path.abspath('elsewhere/_C.pyd'), short + os.sep + 'a.dll', None):
                ctypes.CDLL(other)
        through = os.path.join(short, 'python', 'Lib', 'site-packages', 'package', '_C.pyd')
        self.assertEqual(loaded[:2], [(through, (), {}), (through, (3,), {'use_errno': True})])
        self.assertEqual([name for name, _, _ in loaded[2:]],
                         ['kernel32', os.path.abspath('elsewhere/_C.pyd'), short + os.sep + 'a.dll', None])
        self.assertIs(ctypes.CDLL.__init__, self.unchanged)

    def test_a_process_without_a_short_folder_loads_libraries_as_before(self):
        import ctypes
        with self.patch.dict(os.environ):
            os.environ.pop(self.long_paths.VIEW_ENV, None)
            self.long_paths.libraries_through_the_view()
            self.assertIs(ctypes.CDLL.__init__, self.unchanged)

    @unittest.skipIf(os.name == 'nt', 'on Windows the call really marks this process')
    def test_elsewhere_nothing_is_touched(self):
        self.assertFalse(self.long_paths.long_path_process())
        self.assertIsNone(self.long_paths.system_setting())
        self.assertFalse(self.long_paths.long_paths_unavailable())

    def test_a_windows_without_the_calls_is_left_as_it_is(self):
        import ctypes
        for failure in (AttributeError('no such call'), OSError('no library')):
            with self.subTest(failure=failure), self.patch.object(self.long_paths, 'is_windows', return_value=True), \
                 self.patch.object(ctypes, 'WinDLL', side_effect=failure, create=True), \
                 self.patch.dict(os.environ, {self.long_paths.VIEW_ENV: 'C:\\short|D:\\real'}):
                self.assertFalse(self.long_paths.long_path_process())
                self.assertTrue(self.long_paths.long_paths_unavailable())

    def test_the_mark_changes_the_answer_and_keeps_what_the_system_said(self):
        import ctypes
        from freevideo_engine import runtime_alias
        block, library = self.windows_library()
        with self.patch.object(self.long_paths, 'is_windows', return_value=True), \
             self.patch.object(ctypes, 'WinDLL', return_value=library, create=True):
            self.assertTrue(self.long_paths.long_path_process())
            self.assertEqual(block[3], 0x84)  # The other bits of the field stay.
            self.assertIs(self.long_paths.system_setting(), False)
            # Again: the first answer is the system's, not this process's own.
            self.assertTrue(self.long_paths.long_path_process())
            self.assertIs(self.long_paths.system_setting(), False)
            # Whether a runtime needs its short folder is still decided by the system's answer.
            self.assertIs(runtime_alias._rtl_long_paths(), False)
            with self.patch.dict(os.environ, {self.long_paths.VIEW_ENV: 'C:\\short|D:\\real'}):
                self.assertFalse(self.long_paths.long_paths_unavailable())

    def test_a_system_that_accepts_long_paths_is_remembered_as_such(self):
        import ctypes
        block, library = self.windows_library(0x84)
        with self.patch.object(self.long_paths, 'is_windows', return_value=True), \
             self.patch.object(ctypes, 'WinDLL', return_value=library, create=True):
            self.assertTrue(self.long_paths.long_path_process())
            self.assertIs(self.long_paths.system_setting(), True)
            self.assertEqual(block[3], 0x84)
