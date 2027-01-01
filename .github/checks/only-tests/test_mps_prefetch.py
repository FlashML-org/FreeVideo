"""Read-ahead of streamed layers keeps tensors, binding and cleanup unchanged."""
from concurrent.futures import Future, ThreadPoolExecutor, wait
import json
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import torch
from safetensors.torch import load_file, save_file

from freevideo_engine.backends import mps_weights
from freevideo_engine.backends.mps_weights import HostTensors, LayerResidency, load_group


class HostTensorTests(unittest.TestCase):
    def test_parallel_chunks_reproduce_every_tensor_including_unaligned_offsets(self):
        values = {'a_odd': torch.arange(7, dtype=torch.uint8),          # leaves the next offset unaligned
                  'b_scale': torch.linspace(-1, 1, 33),
                  'c_weight': torch.randn(65, 31).to(torch.float8_e4m3fn),
                  'd_norm': torch.randn(129).bfloat16(),
                  'e_index': torch.arange(5, dtype=torch.int64)}
        with tempfile.TemporaryDirectory() as folder, ThreadPoolExecutor(3) as pool:
            path = Path(folder) / 'layer.safetensors'
            save_file(values, path)
            reference = load_file(path)
            for kwargs in (dict(), dict(pool=pool, chunk=64)):
                with self.subTest(**{k: str(v) for k, v in kwargs.items()}):
                    handle = HostTensors(path, **kwargs)
                    self.assertEqual(sorted(handle.keys()), sorted(values))
                    for key, expected in reference.items():
                        actual = handle.get_tensor(key)
                        self.assertEqual(actual.dtype, expected.dtype)
                        self.assertEqual(actual.shape, expected.shape)
                        self.assertTrue(torch.equal(actual.view(torch.uint8), expected.view(torch.uint8)))

    def test_handles_must_match_the_shards(self):
        module = torch.nn.Linear(4, 3, device='meta')
        with self.assertRaisesRegex(ValueError, 'one handle per shard'):
            load_group(module, ['a', 'b'], {}, device='cpu', handles=[object()])

    def test_corrupt_offsets_are_rejected_before_allocating_a_host_buffer(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'corrupt.safetensors'
            header = json.dumps({'a': dict(dtype='F32', shape=[2], data_offsets=[0, 8]),
                                 'b': dict(dtype='F32', shape=[2], data_offsets=[0, 8])}).encode()
            path.write_bytes(struct.pack('<Q', len(header)) + header + bytes(8))
            with patch.object(torch, 'empty') as allocate:
                with self.assertRaises(Exception):
                    HostTensors(path)
                allocate.assert_not_called()

    def test_buffer_limit_and_invalid_chunks_are_rejected_before_allocation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'layer.safetensors'
            save_file({'x': torch.zeros(100)}, path)
            for options in (dict(max_bytes=399), dict(max_bytes=0), dict(chunk=0), dict(chunk=True)):
                with self.subTest(options=options), patch.object(torch, 'empty') as allocate:
                    with self.assertRaises(ValueError):
                        HostTensors(path, **options)
                    allocate.assert_not_called()

    def test_failed_chunk_joins_all_submitted_reads_before_propagating(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'layer.safetensors'
            save_file({'x': torch.zeros(4)}, path)
            failed, completed = Future(), Future()
            failed.set_exception(OSError('read failed'))
            completed.set_result(None)
            pool = SimpleNamespace(submit=Mock(side_effect=[failed, completed]))
            with patch.object(mps_weights, 'wait', wraps=wait) as join:
                with self.assertRaisesRegex(OSError, 'read failed'):
                    HostTensors(path, pool=pool, chunk=8)
                join.assert_called_once_with([failed, completed])


class PrefetchTests(unittest.TestCase):
    def fixture(self, folder, count=4):
        specs, expected = [], []
        for index in range(count):
            weight = torch.arange(12).reshape(3, 4).float() / 64 + index / 8
            bias = torch.arange(3).float() / 32 - index
            path = Path(folder) / ('%d.safetensors' % index)
            save_file({'weight': weight, 'bias': bias}, path)
            module = torch.nn.Linear(4, 3, device='meta').eval().requires_grad_(False)
            specs.append((module, path, '', ()))
            expected.append((weight, bias))
        return specs, expected

    def backend(self):
        return SimpleNamespace(device='cpu', synchronize=Mock(), empty_cache=Mock(),
                               memory_info=Mock(return_value=(2**30, 2**30)))

    @torch.no_grad()
    def run_cycles(self, specs, expected, **options):
        x = torch.arange(20).reshape(5, 4).float() / 16
        with LayerResidency(specs, {}, self.backend(), prefetch=True, prefetch_threads=2,
                            **options) as residency:
            for _ in range(3):
                for (module, *_), (weight, bias) in zip(specs, expected):
                    torch.testing.assert_close(module(x), torch.nn.functional.linear(x, weight, bias),
                                               rtol=0, atol=0)
            stats = residency.stats()
        self.assertIsNone(residency._prefetcher)
        self.assertIsNone(residency._pending)
        self.assertTrue(all(p.is_meta for module, *_ in specs for p in module.parameters()))
        return residency, stats

    def test_every_streamed_load_after_the_first_cycle_start_is_prefetched(self):
        with tempfile.TemporaryDirectory() as folder:
            specs, expected = self.fixture(folder)
            residency, stats = self.run_cycles(specs, expected)
            self.assertEqual(residency.loads, 12)
            # The read of layer 0 starts when the context opens.
            self.assertEqual((stats['prefetch']['hits'], stats['prefetch']['misses']), (12, 0))

    def test_retained_layers_are_skipped_by_the_read_ahead(self):
        with tempfile.TemporaryDirectory() as folder:
            specs, expected = self.fixture(folder)
            size = 15 * 4
            residency, stats = self.run_cycles(specs, expected, resident_bytes=size,
                                               working_reserve_bytes=1024)
            self.assertEqual(residency.cache_hits, 2)
            self.assertEqual(residency.loads, 10)
            self.assertEqual(stats['prefetch']['misses'], 0)

    def test_failed_reads_fall_back_to_the_safetensors_reader(self):
        with tempfile.TemporaryDirectory() as folder:
            specs, expected = self.fixture(folder)
            with patch.object(mps_weights, 'HostTensors', side_effect=ValueError('unmapped dtype')):
                residency, stats = self.run_cycles(specs, expected)
            self.assertEqual(residency.loads, 12)
            self.assertEqual(stats['prefetch']['hits'], 0)

    def test_prefetch_is_refused_for_the_decoder_preload_path(self):
        with self.assertRaises(ValueError):
            LayerResidency([], {}, self.backend(), prefetch=True, preload=True,
                           resident_bytes=1, working_reserve_bytes=1)

    def test_low_headroom_uses_bounded_tensor_reads_without_a_prefetch_buffer(self):
        with tempfile.TemporaryDirectory() as folder:
            specs, expected = self.fixture(folder)
            backend = self.backend()
            backend.memory_info.return_value = (1, 2**30)
            with patch.object(self, 'backend', return_value=backend), \
                    patch.object(mps_weights, 'HostTensors') as prefetch:
                residency, stats = self.run_cycles(specs, expected)
            prefetch.assert_not_called()
            self.assertEqual(residency.loads, 12)
            self.assertEqual(stats['prefetch']['hits'], 0)

    def test_multishard_total_is_bounded_before_either_shard_is_prefetched(self):
        with tempfile.TemporaryDirectory() as folder:
            specs, expected = self.fixture(folder)
            total = 0
            for index, ((module, *_), (weight, bias)) in enumerate(zip(specs, expected)):
                paths = [Path(folder) / f'{index}-{name}.safetensors' for name in ('weight', 'bias')]
                save_file({'weight': weight}, paths[0])
                save_file({'bias': bias}, paths[1])
                specs[index] = (module, paths, '', ())
                total = sum(p.stat().st_size for p in paths)
                self.assertLess(max(p.stat().st_size for p in paths), total - 1)
            with patch.object(mps_weights, 'HostTensors') as prefetch:
                residency, stats = self.run_cycles(specs, expected, prefetch_bytes=total - 1)
            prefetch.assert_not_called()
            self.assertEqual(residency.loads, 12)
            self.assertEqual(stats['prefetch']['hits'], 0)

    def test_prefetch_limit_must_be_a_positive_integer(self):
        for value in (0, -1, True, 1.5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                LayerResidency([], {}, self.backend(), prefetch=True, prefetch_bytes=value)

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    @torch.no_grad()
    def test_native_device_copy_survives_reuse_of_the_host_buffer(self):
        with tempfile.TemporaryDirectory() as folder:
            specs, expected = self.fixture(folder, count=1)
            module, path, *_ = specs[0]
            with HostTensors(path) as handle:
                load_group(module, path, {}, handles=[handle], device='mps')
                handle.buffer.zero_()
            x = torch.arange(20).reshape(5, 4).float().to('mps') / 16
            weight, bias = (value.to('mps') for value in expected[0])
            torch.testing.assert_close(module(x), torch.nn.functional.linear(x, weight, bias),
                                       rtol=0, atol=0)
            torch.mps.synchronize()

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    @torch.no_grad()
    def test_native_fp8_decode_survives_reuse_of_the_host_buffer(self):
        from freevideo_engine.backends.mps_fp8 import decode_weight
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'fp8.safetensors'
            weight = torch.arange(12).reshape(3, 4).to(torch.float8_e4m3fn)
            scale = torch.tensor([.1, .2, .3]).reshape(3, 1)
            wrapped = torch.nn.Sequential(torch.nn.Linear(4, 3, bias=False, device='meta'))
            save_file({'0.weight_fp8': weight, '0.weight_scale': scale}, path)
            metadata = {'0': dict(input_dtype='bfloat16', weight_shape=[3, 4], scale_shape=[3, 1])}
            handle = HostTensors(path)
            load_group(wrapped, path, metadata, handles=[handle], device='mps', decoder=decode_weight)
            handle.buffer.zero_()
            expected = mps_weights.decode_weight(weight, scale)
            self.assertTrue(torch.equal(wrapped[0].weight.cpu().view(torch.uint8), expected.view(torch.uint8)))


if __name__ == '__main__':
    unittest.main()
