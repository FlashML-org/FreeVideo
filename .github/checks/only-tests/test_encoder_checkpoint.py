"""CPU/native Windows coverage for the 14.6 GiB encoder COW commit regression."""
import gc
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import types
import unittest
import weakref
from unittest.mock import Mock, patch

from freevideo_engine import encoder_checkpoint as checkpoint
from freevideo_engine import encode_worker


class EncoderLookupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.name = 'encoder.safetensors'
        (self.root / 'model_files.json').write_text(json.dumps([
            dict(file='text_encoders/' + self.name, bytes=16)]), encoding='utf-8')
        package = patch.object(checkpoint, 'PACKAGE', self.root)
        package.start()
        self.addCleanup(package.stop)
        self.first, self.second = self.root / 'comfy' / 'models' / 'text_encoders', self.root / 'freevideo'
        self.first.mkdir(parents=True)
        self.second.mkdir()
        self.folders = types.SimpleNamespace(
            models_dir=str(self.first.parent),
            get_folder_paths=Mock(return_value=[str(self.first), str(self.second)]),
            get_full_path_or_raise=Mock(return_value=str(self.first / self.name)))
        self.state = 'read_only_mmap' if sys.platform == 'win32' else 'native_mmap'

    def test_prefers_tested_size_over_earlier_copy(self):
        (self.first / self.name).write_bytes(b'x' * 32)
        (self.second / self.name).write_bytes(b'x' * 16)
        path, receipt = encode_worker.resolve_encoder(self.folders, self.name)
        self.assertEqual(path, os.path.realpath(self.second / self.name))
        self.assertEqual(receipt, dict(state=self.state, bytes=16, expected_bytes=16,
                                      tested_size=True, mismatched_copies=1))
        self.folders.get_folder_paths.assert_called_once_with('text_encoders')
        self.folders.get_full_path_or_raise.assert_not_called()

    def test_falls_back_to_native_order_when_no_size_matches(self):
        (self.first / self.name).write_bytes(b'x' * 32)
        (self.second / self.name).write_bytes(b'x' * 24)
        path, receipt = encode_worker.resolve_encoder(self.folders, self.name)
        self.assertEqual(path, str(self.first / self.name))
        self.assertEqual(receipt, dict(state=self.state, bytes=32, expected_bytes=16,
                                      tested_size=False, mismatched_copies=1))
        self.folders.get_full_path_or_raise.assert_called_once_with('text_encoders', self.name)

    def test_unlisted_encoder_keeps_native_lookup_and_checkpoint_fields(self):
        name = 'custom.safetensors'
        (self.first / name).write_bytes(b'x' * 32)
        (self.second / name).write_bytes(b'x' * 16)
        self.folders.get_full_path_or_raise.return_value = str(self.first / name)
        path, receipt = encode_worker.resolve_encoder(self.folders, name)
        self.assertEqual(path, str(self.first / name))
        self.assertEqual(receipt, dict(state=self.state, bytes=32))
        self.folders.get_full_path_or_raise.assert_called_once_with('text_encoders', name)
        self.folders.get_folder_paths.assert_not_called()

    def test_real_paths_count_each_mismatched_copy_once(self):
        (self.first / self.name).write_bytes(b'x' * 32)
        (self.second / self.name).write_bytes(b'x' * 16)
        alias = self.root / 'alias'
        try:
            alias.symlink_to(self.first, target_is_directory=True)
        except OSError:
            self.skipTest('Directory symlinks unavailable')
        self.folders.get_folder_paths.return_value = [str(self.first), str(alias), str(self.first), str(self.second)]
        path, receipt = encode_worker.resolve_encoder(self.folders, self.name)
        self.assertEqual(path, os.path.realpath(self.second / self.name))
        self.assertTrue(receipt['tested_size'])
        self.assertEqual(receipt['mismatched_copies'], 1)

    def test_first_matching_copy_keeps_search_order_without_models_dir(self):
        del self.folders.models_dir
        (self.first / self.name).write_bytes(b'x' * 16)
        (self.second / self.name).write_bytes(b'x' * 16)
        path, receipt = encode_worker.resolve_encoder(self.folders, self.name)
        self.assertEqual(path, os.path.realpath(self.first / self.name))
        self.assertEqual(receipt, dict(state=self.state, bytes=16, expected_bytes=16, tested_size=True))
        self.folders.get_full_path_or_raise.assert_not_called()

    def test_prefers_freevideo_when_both_copies_have_tested_size(self):
        (self.first / self.name).write_bytes(b'x' * 16)
        (self.second / self.name).write_bytes(b'x' * 16)
        path, receipt = encode_worker.resolve_encoder(self.folders, self.name)
        self.assertEqual(path, os.path.realpath(self.second / self.name))
        self.assertEqual(receipt, dict(state=self.state, bytes=16, expected_bytes=16, tested_size=True))
        self.folders.get_full_path_or_raise.assert_not_called()

    def test_mismatched_freevideo_copy_keeps_remaining_native_order(self):
        third = self.first.parent / 'other'
        third.mkdir()
        (self.first / self.name).write_bytes(b'x' * 16)
        (self.second / self.name).write_bytes(b'x' * 32)
        (third / self.name).write_bytes(b'x' * 16)
        self.folders.get_folder_paths.return_value.append(str(third))
        path, receipt = encode_worker.resolve_encoder(self.folders, self.name)
        self.assertEqual(path, os.path.realpath(self.first / self.name))
        self.assertEqual(receipt, dict(state=self.state, bytes=16, expected_bytes=16,
                                      tested_size=True, mismatched_copies=1))

    def test_freevideo_directories_keep_search_order_with_similar_model_prefix(self):
        third = self.first.parent.with_name('models-extra')
        third.mkdir()
        for folder in (self.first, self.second, third):
            (folder / self.name).write_bytes(b'x' * 16)
        self.folders.get_folder_paths.return_value = [str(self.first), str(third), str(self.second)]
        path, receipt = encode_worker.resolve_encoder(self.folders, self.name)
        self.assertEqual(path, os.path.realpath(third / self.name))
        self.assertTrue(receipt['tested_size'])

    def test_symlink_to_bundled_directory_keeps_freevideo_priority(self):
        (self.first / self.name).write_bytes(b'x' * 16)
        (self.second / self.name).write_bytes(b'x' * 16)
        alias = self.root / 'alias'
        try:
            alias.symlink_to(self.first, target_is_directory=True)
        except OSError:
            self.skipTest('Directory symlinks unavailable')
        self.folders.get_folder_paths.return_value = [str(alias), str(self.second)]
        path, receipt = encode_worker.resolve_encoder(self.folders, self.name)
        self.assertEqual(path, os.path.realpath(self.second / self.name))
        self.assertTrue(receipt['tested_size'])

    def test_worker_keeps_freevideo_priority_across_repeated_encoding(self):
        (self.first / self.name).write_bytes(b'x' * 16)
        (self.second / self.name).write_bytes(b'x' * 16)
        # The worker reads FreeVideo's own path file (JSON text, or YAML) on every request; the bundled models
        # folder (under the library root) is the fallback the file's folders must keep outranking.
        section = {'freevideo': {'base_path': str(self.root), 'text_encoders': 'freevideo/\n'}}
        formats = {'json': json.dumps(section),
                   'yaml': 'freevideo:\n  base_path: %s\n  text_encoders: |\n    freevideo/\n' % self.root}
        for configured, fmt in ((True, 'json'), (True, 'yaml'), (False, None)):
            with self.subTest(model_paths=configured, format=fmt):
                request = dict(prompt='fixture', encoder=self.name)
                if configured:
                    paths_file = self.root / ('encoder-paths.' + fmt)
                    paths_file.write_text(formats[fmt], encoding='utf-8')
                    request['model_paths'] = str(paths_file)
                modules = {'torch': Mock(spec=['set_num_threads', 'set_grad_enabled', 'device']),
                           'freevideo_engine.conditioning': types.SimpleNamespace(to_cache=Mock())}
                args = types.SimpleNamespace(comfy_root=self.root / 'comfy', check_library=False)
                with patch.dict(sys.modules, modules), patch.object(sys, 'argv', []), \
                        patch.object(sys, 'path', list(sys.path)), \
                        patch('freevideo_engine.text_encoder.load',
                              side_effect=RuntimeError('stop before model loading')) as load:
                    for attempt in range(2):
                        with self.subTest(attempt=attempt):
                            trace = types.SimpleNamespace(data={}, stage=Mock())
                            with self.assertRaisesRegex(RuntimeError, 'stop before model loading'):
                                encode_worker._encode(args, request, None, trace)
                            selected = self.second if configured else self.first
                            self.assertEqual(load.call_args.args[0], os.path.realpath(selected / self.name))
                            self.assertTrue(trace.data['checkpoint']['tested_size'])
                    self.assertEqual(load.call_count, 2)

    def test_missing_and_non_file_candidates_are_skipped(self):
        (self.first / self.name).mkdir()
        (self.second / self.name).write_bytes(b'x' * 16)
        self.folders.get_folder_paths.return_value.insert(0, str(self.root / 'missing'))
        path, receipt = encode_worker.resolve_encoder(self.folders, self.name)
        self.assertEqual(path, os.path.realpath(self.second / self.name))
        self.assertEqual(receipt, dict(state=self.state, bytes=16, expected_bytes=16, tested_size=True))

    def test_preflight_reuses_worker_lookup_and_never_reads_weights(self):
        (self.first / self.name).write_bytes(b'x' * 16)
        (self.second / self.name).write_bytes(b'x' * 16)
        paths_file = self.root / 'paths.yaml'
        paths_file.write_text(json.dumps({'freevideo': {'base_path': str(self.root), 'text_encoders': 'freevideo/'}}),
                              encoding='utf-8')
        library = self.root / 'comfy'
        original_open = Path.open
        opened = []
        def metadata_only(path, *args, **kwargs):
            # Only the catalogue and the worker's path file may be read; never a checkpoint.
            opened.append(path.name)
            self.assertIn(path.name, ('model_files.json', 'paths.yaml'))
            return original_open(path, *args, **kwargs)
        before = list(sys.path)
        with patch.object(Path, 'open', metadata_only):
            result = checkpoint.preflight_encoder(library, self.name, paths_file)
        self.assertEqual(sys.path, before)
        self.assertIn('model_files.json', opened)
        self.assertIn('paths.yaml', opened)
        from freevideo_engine.encoder_paths import folders_for
        self.assertEqual(result, encode_worker.resolve_encoder(folders_for(library, paths_file), self.name))
        self.assertEqual(result[0], os.path.realpath(self.second / self.name))
        self.assertTrue(result[1]['tested_size'])

    def test_preflight_missing_encoder_names_the_file_and_repair_and_restores_import_path(self):
        before = list(sys.path)
        with self.assertRaises(FileNotFoundError) as raised:
            checkpoint.preflight_encoder(self.root / 'comfy', self.name)
        self.assertIn('ENCODER_MODEL_MISSING:', str(raised.exception))
        self.assertIn(self.name, str(raised.exception))
        self.assertIn('请修复安装', str(raised.exception))
        self.assertEqual(sys.path, before)

    def test_missing_encoder_preserves_native_error(self):
        self.folders.get_full_path_or_raise.side_effect = FileNotFoundError('missing encoder')
        for name in (self.name, 'custom.safetensors'):
            with self.subTest(name=name), self.assertRaisesRegex(FileNotFoundError, 'missing encoder'):
                encode_worker.resolve_encoder(self.folders, name)

    def test_unstatable_candidate_does_not_hide_a_tested_copy(self):
        (self.first / self.name).write_bytes(b'x' * 16)
        (self.second / self.name).write_bytes(b'x' * 16)
        original_stat = Path.stat

        def stat_candidate(path, *args, **kwargs):
            if path == self.second / self.name:
                raise PermissionError('fixture inaccessible candidate')
            return original_stat(path, *args, **kwargs)

        with patch.object(Path, 'stat', stat_candidate):
            path, receipt = encode_worker.resolve_encoder(self.folders, self.name)
        self.assertEqual(path, os.path.realpath(self.first / self.name))
        self.assertTrue(receipt['tested_size'])
        self.folders.get_full_path_or_raise.assert_not_called()

    def test_separate_windows_drives_preserve_external_folder_priority(self):
        (self.first / self.name).write_bytes(b'x' * 16)
        (self.second / self.name).write_bytes(b'x' * 16)
        original_commonpath = os.path.commonpath

        def commonpath(paths):
            if paths[1] == os.path.normcase(os.path.realpath(self.second)):
                raise ValueError("Paths don't have the same drive")
            return original_commonpath(paths)

        with patch.object(os.path, 'commonpath', side_effect=commonpath):
            path, receipt = encode_worker.resolve_encoder(self.folders, self.name)
        self.assertEqual(path, os.path.realpath(self.second / self.name))
        self.assertTrue(receipt['tested_size'])
        self.folders.get_full_path_or_raise.assert_not_called()


class EncoderCheckpointControlTests(unittest.TestCase):
    def test_import_is_torch_free(self):
        subprocess.run([sys.executable, '-c',
            'import freevideo_engine.encoder_checkpoint,sys; assert "torch" not in sys.modules'],
            cwd=Path(__file__).parents[1], check=True)


class EncoderPageReleaseTests(unittest.TestCase):
    def test_release_uses_the_mapping_and_keeps_tensors_readable(self):
        """fadvise cannot drop a page a tensor maps; madvise on the map can.

        Advising the file moved a consumed 14.61 GiB checkpoint's resident
        total by 0.00 GiB at three GPU budgets, because the pages are mapped
        for as long as a tensor points into them. Advising the mapping moved
        it from 7.82 to 2.33 GiB at a 6.45 GiB budget. The pages refault from
        an immutable read-only file, so every tensor still reads correctly.
        """
        import mmap
        # Exercise the unsupported-platform contract on Linux CI too. Windows
        # has no mmap.madvise; the production no-op deliberately returns None.
        for api in (mmap, types.SimpleNamespace(mmap=mmap.mmap)):
            supported = hasattr(api.mmap, 'madvise') and hasattr(api, 'MADV_DONTNEED')
            with self.subTest(advice_available=supported), tempfile.TemporaryDirectory() as directory, \
                    patch.object(checkpoint, 'mmap', api), patch.dict(checkpoint.MAPPINGS, clear=True):
                path = Path(directory) / 'weights.bin'
                path.write_bytes(bytes(range(256)) * 64)
                key = os.path.realpath(path)
                with path.open('rb') as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as mapping:
                    checkpoint.MAPPINGS[key] = [weakref.ref(mapping)]
                    released = checkpoint.release_mapped_pages([str(path)])
                    if supported:
                        self.assertEqual(released['errors'], [])
                        self.assertEqual(released['advised_bytes'], len(mapping))
                    else:
                        self.assertIsNone(released)
                    # Advising or doing nothing must both preserve the bytes.
                    self.assertEqual(mapping[:256], bytes(range(256)))
                # Context managers close the mapping even when an assertion
                # fails; Windows must never mask that failure with WinError 32.
                self.assertTrue(mapping.closed)
                self.assertIsNone(checkpoint.release_mapped_pages([str(path)]))
                if supported:
                    self.assertEqual(checkpoint.MAPPINGS[key], [])
                self.assertIsNone(checkpoint.release_mapped_pages(['/nonexistent']))
                path.unlink()


@unittest.skipUnless(importlib.util.find_spec('torch'), 'CPU tensor runtime required')
class EncoderCheckpointTensorTests(unittest.TestCase):
    def setUp(self):
        import torch
        self.torch = torch
        self.dtypes = {'BF16': torch.bfloat16, 'F32': torch.float32, 'I8': torch.int8,
                       'U8': torch.uint8, 'F8_E4M3': torch.float8_e4m3fn}
        temp = tempfile.TemporaryDirectory(prefix='FreeVideo encoder 中文 ')
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)/'encoder.safetensors'

    def write(self, header, data):
        raw = json.dumps(header).encode()
        raw += b' ' * (-len(raw) % 8)
        self.path.write_bytes(struct.pack('<Q', len(raw))+raw+data)

    def test_bytes_metadata_and_mapping_lifetime_survive_model_parameters_and_views(self):
        from safetensors.torch import save_file, load_file
        torch = self.torch
        tensors = dict(weight=torch.arange(24, dtype=torch.float32).reshape(4,6).to(torch.bfloat16),
            packed=torch.arange(128, dtype=torch.uint8), signed=torch.arange(-20,20,dtype=torch.int8),
            scale=torch.arange(8,dtype=torch.float32).to(torch.float8_e4m3fn),
            scalar=torch.tensor(2.), empty=torch.empty((0,3)))
        save_file(tensors, self.path, metadata={'quantization': 'NVFP4', 'text': '中文'})
        original = self.path.read_bytes()
        reference = load_file(str(self.path))
        mappings = []
        native_mmap = checkpoint.mmap.mmap
        def track_mapping(*args, **kwargs):
            mapping = native_mmap(*args, **kwargs)
            mappings.append(weakref.ref(mapping))
            return mapping
        with patch.object(checkpoint.mmap, 'mmap', side_effect=track_mapping):
            actual, metadata = checkpoint.read_only_state_dict(self.path, self.dtypes)
        self.assertEqual(len(mappings), 1)
        self.assertEqual(metadata, {'quantization': 'NVFP4', 'text': '中文'})
        for k in tensors:
            self.assertEqual(actual[k].shape, reference[k].shape)
            self.assertEqual(actual[k].dtype, reference[k].dtype)
            self.assertTrue(torch.equal(actual[k].reshape(-1).view(torch.uint8), reference[k].reshape(-1).view(torch.uint8)))
        layer = torch.nn.Linear(6,4,bias=False,device='meta',dtype=torch.bfloat16)
        layer.load_state_dict({'weight': actual['weight']}, assign=True)
        view = layer.weight[:, :2]
        del actual, reference
        gc.collect()
        self.assertIsNotNone(mappings[0](), 'Parameters and views must retain their backing mapping')
        self.assertTrue(torch.equal(layer(torch.ones(1,6,dtype=torch.bfloat16)), tensors['weight'].sum(dim=1)[None]))
        copy = view.clone(); copy.zero_()
        self.assertTrue(torch.equal(view, tensors['weight'][:, :2]))
        self.assertEqual(self.path.read_bytes(), original)
        del layer, view
        gc.collect()
        # clone() owns its bytes but still retains the Parameter through its
        # autograd graph. It is a live mapping owner, even after the layer/view
        # variables are gone. Release it before checking Windows file deletion.
        self.assertIsNotNone(copy.grad_fn)
        self.assertIsNotNone(mappings[0](), 'A live autograd graph must retain its source weights')
        del copy
        gc.collect()
        self.assertIsNone(mappings[0](), 'The last tensor owner must release the mapping on every OS')
        self.path.unlink()  # Windows catches leaked mappings/handles.

    def test_corrupt_shape_offsets_duplicates_and_truncation_fail_before_mapping(self):
        cases = [({'a': {'dtype':'U8','shape':[3],'data_offsets':[0,2]}}, b'xx'),
                 ({'a': {'dtype':'U8','shape':[1],'data_offsets':[1,2]}}, b'xx'),
                 ({'a': {'dtype':'U8','shape':[3],'data_offsets':[0,3]}}, b'xx'),
                 ({'a': {'dtype':'U8','shape':[1],'data_offsets':[0,1]},
                   'b': {'dtype':'U8','shape':[1],'data_offsets':[0,1]}}, b'x')]
        with patch.object(checkpoint.mmap, 'mmap') as mapping:
            for header, data in cases:
                self.write(header, data)
                with self.assertRaises(ValueError): checkpoint.read_only_state_dict(self.path, self.dtypes)
            raw = b'{"a":{},"a":{}}'
            self.path.write_bytes(struct.pack('<Q',len(raw))+raw)
            with self.assertRaises(ValueError): checkpoint.read_only_state_dict(self.path,self.dtypes)
            mapping.assert_not_called()

    @unittest.skipUnless(os.name == 'nt', 'Windows commit accounting requires native Windows')
    def test_readonly_mapping_does_not_charge_checkpoint_size_to_windows_commit(self):
        from freevideo_engine.win32 import process_memory
        size = 64*1024**2
        header = json.dumps({'weights': {'dtype':'U8','shape':[size],'data_offsets':[0,size]}}).encode()
        header += b' '*(-len(header)%8)
        with self.path.open('wb') as stream:
            stream.write(struct.pack('<Q',len(header))+header)
            stream.truncate(8+len(header)+size)
        before = process_memory(os.getpid())['private_commit_bytes']
        weights, _ = checkpoint.read_only_state_dict(self.path, self.dtypes)
        after = process_memory(os.getpid())['private_commit_bytes']
        self.assertLess(after-before, size//2)
        self.assertEqual(weights['weights'].numel(),size)
        del weights
        gc.collect()
        self.path.unlink()
