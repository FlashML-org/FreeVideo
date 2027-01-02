from types import ModuleType, SimpleNamespace
import os
import sys
import unittest
from unittest.mock import Mock, patch

import torch

from freevideo_engine.macos_encoder import install_weight_reader, nvfp4_weight
from freevideo_engine.text_encoder.formats import to_blocked
from freevideo_engine.backends.mps_nvfp4 import decode_weight


class MacEncoderWeightTests(unittest.TestCase):
    def test_weight_reader_forwards_pool_to_projection_and_mlp_installer(self):
        from freevideo_engine.text_encoder.layers import DenseLinear, NVFP4Linear
        for pool in (None, 3 * 2**30, 100 * 2**30):
            with self.subTest(pool=pool):
                linear = DenseLinear(2, 3, bias=True)
                layers = [torch.nn.Module() for _ in range(50)]
                stage = torch.nn.Module()
                stage.model = SimpleNamespace(layers=layers)
                stage.visual = SimpleNamespace(patch_embed=SimpleNamespace())
                stage.add_module('linear', linear)
                encoder = SimpleNamespace(module=stage)
                slice_handle, backend, decoder = Mock(), Mock(), Mock()
                with patch('freevideo_engine.macos_encoder_linear.install', return_value=({}, [slice_handle])) as install:
                    stats, restores, handles = install_weight_reader(
                        encoder, backend, 'synthetic-checkpoint', decoder=decoder, pool_bytes=pool)
                try:
                    self.assertEqual(install.call_args.args, ([linear], layers))
                    self.assertEqual(install.call_args.kwargs['pool_bytes'], pool)
                    self.assertIs(install.call_args.kwargs['backend'], backend)
                    self.assertIs(install.call_args.kwargs['decoder'], decoder)
                    self.assertIs(install.call_args.kwargs['quantized_type'], NVFP4Linear)
                    self.assertIs(install.call_args.kwargs['reader_stats'], stats)
                    self.assertIn(slice_handle, handles)
                    self.assertIn('forward', linear.__dict__)
                    # The reader's layers read their weights from host memory: streaming must leave them.
                    self.assertTrue(linear.weight.stay_on_host and linear.bias.stay_on_host)
                finally:
                    for handle in handles:
                        handle.remove()
                    for module, original in restores:
                        if original is None:
                            module.__dict__.pop('forward', None)
                        else:
                            module.forward = original
                self.assertTrue(all(not layer._forward_hooks for layer in layers))
                self.assertNotIn('forward', linear.__dict__)
                self.assertNotIn('forward', stage.visual.patch_embed.__dict__)
                self.assertFalse(hasattr(linear.weight, 'stay_on_host'))

    def test_reader_linear_matches_the_layer_on_the_host_with_and_without_awq(self):
        """The reader's projection is the layer's arithmetic (AWQ factor, decode, product); here with the CPU as device."""
        from freevideo_engine.text_encoder.layers import NVFP4Linear
        from freevideo_engine.macos_encoder_linear import nvfp4_source
        torch.manual_seed(5)
        for awq in (False, True):
            with self.subTest(awq=awq):
                layer = NVFP4Linear(64, 128, awq=awq)
                layer.weight.data = torch.randint(0, 256, tuple(layer.weight.shape), dtype=torch.uint8)
                scales = (torch.rand(128, 4) + .5).to(torch.float8_e4m3fn)
                layer.weight_scale.data = to_blocked(scales).reshape(128, 4)
                layer.weight_scale_2.data = torch.tensor(.02)
                if awq:
                    layer.pre_quant_scale.data = (torch.rand(64) + .5).to(torch.bfloat16)
                x = torch.randn(1, 5, 64)
                expected = layer(x)
                source = nvfp4_source(layer)
                reference = nvfp4_weight(source, torch.float32, 'cpu', rows=32)
                x2 = x * layer.pre_quant_scale.data.to(x.dtype) if awq else x
                # FreeVideo's own layer (d9b06d4f52 left comfy_kitchen) multiplies the scales in another order than the product of the
                # decoded weight: the two agree to float32 rounding (measured here: at most 2e-7 absolute, 6e-6 relative), no more.
                torch.testing.assert_close(torch.nn.functional.linear(x2, reference), expected, rtol=1e-4, atol=1e-6)

    def test_all_e2m1_codes_row_chunks_and_blocked_scales(self):
        for rows, columns in ((128, 64), (144, 96)):
            with self.subTest(shape=(rows, columns)):
                packed = torch.arange(rows * columns // 2).remainder(256).to(torch.uint8).reshape(rows, -1)
                scales = torch.linspace(.01, 3., rows * columns // 16).reshape(rows, -1).to(torch.float8_e4m3fn)
                scale = torch.tensor(.0379)
                params = SimpleNamespace(block_scale=to_blocked(scales), scale=scale,
                                         orig_shape=(rows, columns), transposed=False)
                source = SimpleNamespace(_qdata=packed, _params=params)
                lut = torch.tensor([0., .5, 1., 1.5, 2., 3., 4., 6., -0., -.5, -1., -1.5, -2., -3., -4., -6.])
                indices = torch.stack((packed >> 4, packed & 15), dim=-1).long()
                reference = lut[indices].reshape(rows, -1, 16) * scales.float()[:, :, None]
                reference = (reference * scale).reshape(rows, columns)
                for dtype in (torch.float32, torch.bfloat16):
                    result = nvfp4_weight(source, dtype, 'cpu', rows=17)
                    torch.testing.assert_close(result, reference.to(dtype), rtol=0, atol=0)

    def test_invalid_storage_is_rejected(self):
        weight = SimpleNamespace(_qdata=torch.zeros(3, 5, dtype=torch.uint8),
            _params=SimpleNamespace(transposed=False, scale=torch.ones(1)))
        with self.assertRaisesRegex(ValueError, 'scale geometry'):
            nvfp4_weight(weight, torch.float32, 'cpu')
        with self.assertRaisesRegex(ValueError, 'positive row'):
            nvfp4_weight(weight, torch.float32, 'cpu', rows=0)

    def source(self, rows=144, columns=96, original=None, scale=.0379):
        packed = torch.arange(rows * columns // 2).remainder(256).to(torch.uint8).reshape(rows, -1)
        blocks = torch.arange(rows * columns // 16).remainder(127).to(torch.uint8).view(
            torch.float8_e4m3fn).reshape(rows, -1)
        return SimpleNamespace(_qdata=packed, _params=SimpleNamespace(
            block_scale=to_blocked(blocks), scale=torch.tensor(scale),
            orig_shape=original or (rows, columns), transposed=False))

    def test_metal_rejects_invalid_layout_before_gpu_work(self):
        with patch('freevideo_engine.backends.mps_nvfp4._kernel') as kernel:
            for dtype, device in ((torch.bfloat16, 'mps'), (torch.float32, 'cpu')):
                with self.assertRaisesRegex(ValueError, 'FP32 output on MPS'):
                    decode_weight(self.source(), dtype, device)
            for value in ('1', ''):
                with patch.dict(os.environ, PYTORCH_MPS_FAST_MATH=value), self.assertRaisesRegex(ValueError, 'FAST_MATH'):
                    decode_weight(self.source(), torch.float32, 'mps')
            with patch.dict(os.environ, PYTORCH_MPS_FAST_MATH='0'):
                for change in ('transpose', 'noncontiguous', 'shape', 'scale', 'columns'):
                    source = self.source()
                    if change == 'transpose':
                        source._params.transposed = True
                    elif change == 'noncontiguous':
                        source._qdata = source._qdata.T
                    elif change == 'shape':
                        source._params.orig_shape = (145, 96)
                    elif change == 'scale':
                        source._params.scale = torch.ones(2)
                    else:
                        source._qdata = torch.zeros(144, 7, dtype=torch.uint8)
                    with self.subTest(change=change), self.assertRaises(ValueError):
                        decode_weight(source, torch.float32, 'mps')
            kernel.assert_not_called()

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_metal_decoding_matches_reference_bits_and_padded_views(self):
        from freevideo_engine.backends import get_backend
        backend = get_backend('mps')
        backend.configure_budget(2**30, reserve_bytes=2 * 2**30)
        with torch.no_grad(), patch.dict(os.environ, PYTORCH_MPS_FAST_MATH='0'):
            for rows, columns, original in ((128, 64, None), (144, 96, None), (144, 96, (139, 91))):
                for scale in (.0379, 1., 1.234567, 1e-8):
                    with self.subTest(shape=(rows, columns), original=original, scale=scale):
                        source = self.source(rows, columns, original, scale)
                        reference = nvfp4_weight(source, torch.float32, 'cpu', rows=17)
                        result = decode_weight(source, torch.float32, 'mps')
                        self.assertEqual(result.stride(), reference.stride())
                        actual = result.cpu()
                        self.assertTrue(torch.equal(actual.contiguous().view(torch.uint8),
                                                    reference.contiguous().view(torch.uint8)))
                        self.assertTrue(torch.isfinite(actual).all())
                        for start in range(0, reference.shape[0], 73):
                            stop = min(start + 73, reference.shape[0])
                            slab = decode_weight(source, torch.float32, 'mps', row_range=(start, stop))
                            self.assertEqual(slab.untyped_storage().nbytes(), (stop - start) * columns * 4)
                            self.assertTrue(torch.equal(slab.cpu().contiguous().view(torch.uint8),
                                                        reference[start:stop].contiguous().view(torch.uint8)))
                            del slab
                        del result, actual
            backend.synchronize()
            backend.empty_cache()


if __name__ == '__main__':
    unittest.main()


class RealQuantizedLayer(unittest.TestCase):
    """#1525: the reader runs on FreeVideo's own NVFP4 layer, which has no bias attribute at all (not a bias of None)."""

    def run_layer(self, available):
        """The layer's forward with the system's available memory read as `available` (GiB, one per reading)."""
        from freevideo_engine.text_encoder.layers import NVFP4Linear
        layer = NVFP4Linear(128, 128)
        stage = torch.nn.Module()
        stage.model = SimpleNamespace(layers=[torch.nn.Module() for _ in range(50)])
        stage.visual = SimpleNamespace(patch_embed=SimpleNamespace())
        stage.add_module('linear', layer)
        backend = Mock(cached_bytes=Mock(return_value=0))
        x = SimpleNamespace(device=SimpleNamespace(type='mps'), dtype=torch.float32)
        with patch('freevideo_engine.macos_encoder_linear.install', return_value=({}, [])), \
                patch('freevideo_engine.system.system_memory', side_effect=[{'available_bytes': int(v * 2**30)} for v in available]), \
                patch('freevideo_engine.encoder_checkpoint.release_mapped_pages'), \
                patch('torch.nn.functional.linear', return_value='out'):
            install_weight_reader(SimpleNamespace(module=stage), backend, 'checkpoint', decoder=Mock(return_value=torch.zeros(128, 128)))
            return layer(x), backend

    def test_kept_buffers_go_back_before_the_memory_floor_is_judged(self):
        output, backend = self.run_layer([.9, 1.2, 8])
        self.assertEqual((output, backend.empty_cache.call_count), ('out', 1))
        with self.assertRaisesRegex(MemoryError, '1 GiB physical RAM emergency floor'):
            self.run_layer([.9, .9])
        self.assertEqual(self.run_layer([8, 8])[1].empty_cache.call_count, 0)

    def test_the_whole_weight_reader_runs_a_layer_without_a_bias(self):
        from freevideo_engine.text_encoder.layers import NVFP4Linear
        layer = NVFP4Linear(128, 128)
        self.assertFalse(hasattr(layer, 'bias'))
        stage = torch.nn.Module()
        stage.model = SimpleNamespace(layers=[torch.nn.Module() for _ in range(50)])
        stage.visual = SimpleNamespace(patch_embed=SimpleNamespace())
        stage.add_module('linear', layer)
        decoder = Mock(return_value=torch.zeros(128, 128))
        x = SimpleNamespace(device=SimpleNamespace(type='mps'), dtype=torch.float32)
        with patch('freevideo_engine.macos_encoder_linear.install', return_value=({}, [])), \
                patch('freevideo_engine.system.system_memory', return_value={'available_bytes': 64 * 2**30}), \
                patch('freevideo_engine.encoder_checkpoint.release_mapped_pages'), \
                patch('torch.nn.functional.linear', return_value='out') as product:
            backend = Mock(cached_bytes=Mock(return_value=0))
            stats, restores, handles = install_weight_reader(SimpleNamespace(module=stage), backend, 'checkpoint',
                                                             decoder=decoder)
            try:
                self.assertEqual(layer(x), 'out')
            finally:
                for handle in handles:
                    handle.remove()
                for module, original in restores:
                    module.__dict__.pop('forward', None) if original is None else setattr(module, 'forward', original)
        self.assertIsNone(product.call_args.args[2])
        self.assertEqual(stats['linear_calls'], 1)
