import contextlib
import io
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import torch

from freevideo_engine import macos_encoder_linear as product
from freevideo_engine.macos_encoder import nvfp4_weight
from tests import test_macos_encoder as weight_tests


class EncoderLinearTests(unittest.TestCase):
    def test_pool_scale_boundaries_and_invalid_inputs(self):
        gib = 2**30
        for pool, expected in ((None, 1), (1, 1), (3 * gib - 1, 1), (3 * gib, 1),
                               (6 * gib - 1, 1), (6 * gib, 2), (100 * gib, 33)):
            with self.subTest(pool=pool):
                self.assertEqual(product.pool_scale(pool), expected)
        for pool in (0, -1, True, False, 3.0, float('inf'), float('nan'), '3'):
            with self.subTest(pool=pool), self.assertRaisesRegex(ValueError, 'positive encoder pool'):
                product.pool_scale(pool)

    def test_scaled_projection_hook_executes_row_floor_and_restores_after_failure(self):
        for scale in (1, 3, 4):
            with self.subTest(scale=scale), contextlib.redirect_stdout(io.StringIO()), \
                    patch.object(product, 'FULL_LINEAR_MAX_BYTES', 128 * 2**10), \
                    patch.object(product, 'LINEAR_WORKING_BYTES', 128 * 2**10):
                module = torch.nn.Linear(17, 600)
                original = Mock(return_value=object())
                module.forward = original
                backend, guard, release = Mock(), Mock(), Mock()
                stats, handles = product.install([module], [], decoder=Mock(), quantized_type=(),
                    backend=backend, guard=guard, release=release, reader_stats={},
                    pool_bytes=scale * 3 * 2**30)
                try:
                    x = SimpleNamespace(shape=(1, 200, 17), dtype=torch.float32,
                                        device=SimpleNamespace(type='mps'), element_size=lambda: 4)
                    with patch.object(product, 'sliced_linear', side_effect=RuntimeError('fixture slice failure')) as run:
                        if scale < 4:
                            with self.assertRaisesRegex(RuntimeError, 'fixture slice failure'):
                                module(x)
                            self.assertEqual(run.call_args.args[:3], (x, 600, 256))
                            original.assert_not_called()
                            guard.assert_called_once()
                        else:
                            self.assertIs(module(x), original.return_value)
                            original.assert_called_once_with(x)
                            run.assert_not_called()
                            guard.assert_not_called()
                    self.assertEqual(stats['pool_scale'], scale)
                    self.assertEqual(stats['full_linear_max_bytes'], scale * 128 * 2**10)
                    self.assertEqual(stats['linear_working_bytes'], scale * 128 * 2**10)
                finally:
                    for handle in handles:
                        handle.remove()
                self.assertIs(module.forward, original)
                self.assertFalse(module._forward_pre_hooks)
                self.assertFalse(module._forward_hooks)

    def test_row_floor_numerics_keep_tail_and_complete_input_dot_products(self):
        with torch.inference_mode(), patch.object(product, 'LINEAR_WORKING_BYTES', 1), \
                patch.object(product, 'FULL_LINEAR_MAX_BYTES', 1):
            generator = torch.Generator().manual_seed(394)
            x = torch.randn(1, 5, 17, generator=generator)
            w, b = torch.randn(600, 17, generator=generator), torch.randn(600, generator=generator)
            selected = product.linear_plan(5, 17, 600)
            self.assertEqual((selected['mode'], selected['output_rows']), ('sliced', 256))
            load = Mock(side_effect=lambda start, stop: w[start:stop])
            actual = product.sliced_linear(x, 600, selected['output_rows'], load, b)
            torch.testing.assert_close(actual, torch.nn.functional.linear(x, w, b))
            self.assertEqual([c.args for c in load.call_args_list], [(0, 256), (256, 512), (512, 600)])

    def test_scaled_mlp_hook_runs_native_or_sliced_and_restores_on_error(self):
        class MLP(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.down_proj = torch.nn.Linear(12, 8)
                self.calls = []
                self.fail = False
            def forward(self, x):
                self.calls.append(x.shape[1])
                if self.fail:
                    raise RuntimeError('fixture MLP failure')
                return x * 2
        class Layer(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.mlp = MLP()
            def forward(self, x):
                return self.mlp(x)
        for scale, expected_rows in ((1, [2] * 9 + [1]), (2, [8, 8, 3]), (4, [19])):
            with self.subTest(scale=scale), torch.inference_mode(), contextlib.redirect_stdout(io.StringIO()), \
                    patch.object(product, 'MLP_WORKING_BYTES', 1200):
                layer, backend = Layer(), Mock()
                stats, handles = product.install([], [layer], decoder=Mock(), quantized_type=(),
                    backend=backend, guard=Mock(), release=Mock(), reader_stats={}, pool_bytes=scale * 3 * 2**30)
                try:
                    x = torch.arange(19 * 8).reshape(1, 19, 8).float()
                    torch.testing.assert_close(layer(x), x * 2, rtol=0, atol=0)
                    self.assertEqual(layer.mlp.calls, expected_rows)
                    self.assertEqual(stats['mlp_working_bytes'], 1200 * scale)
                    self.assertEqual(stats['mlp_sliced_calls'], int(scale < 4))
                    self.assertNotIn('forward', layer.mlp.__dict__)
                    layer.mlp.fail = True
                    backend.empty_cache.reset_mock()
                    with self.assertRaisesRegex(RuntimeError, 'fixture MLP failure'):
                        layer(x)
                    self.assertNotIn('forward', layer.mlp.__dict__)
                    self.assertEqual(backend.empty_cache.call_count, int(scale < 4))
                finally:
                    for handle in handles:
                        handle.remove()
                self.assertFalse(layer._forward_pre_hooks)
                self.assertFalse(layer._forward_hooks)

    def test_buffers_are_kept_for_the_next_slice_unless_they_are_many_or_memory_is_short(self):
        mib, gib = 2**20, 2**30
        for cached, pool, available, given_back in ((0, 1, 8 * gib, 0), (256 * mib, 1, 8 * gib, 0), (256 * mib + 1, 1, 8 * gib, 1),
                                                    (512 * mib, 2, 8 * gib, 0), (512 * mib + 1, 2, 8 * gib, 1),
                                                    (128 * mib, 1, 2 * gib, 0), (128 * mib, 1, 2 * gib - 1, 1), (0, 1, gib, 1)):
            with self.subTest(cached=cached, pool=pool, available=available):
                backend = Mock(cached_bytes=Mock(return_value=cached))
                product.buffer_release(backend, pool, lambda: available)()
                self.assertEqual(backend.empty_cache.call_count, given_back)
        stats = {}
        backend = Mock(cached_bytes=Mock(side_effect=[0, gib, 0]))
        release = product.buffer_release(backend, 1, lambda: 8 * gib, stats)
        for _ in range(3):
            release()
        self.assertEqual(stats, dict(buffer_releases=3, buffers_given_back=1))

    def test_a_sliced_mlp_uses_the_given_release_after_every_slice(self):
        class MLP(torch.nn.Module):
            up_proj = down_proj = SimpleNamespace(in_features=8, out_features=8)
            def forward(self, x):
                return x * 2
        class Layer(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.mlp = MLP()
            def forward(self, x):
                return self.mlp(x)
        backend, give = Mock(), Mock()
        with torch.inference_mode(), contextlib.redirect_stdout(io.StringIO()), patch.object(product, 'MLP_WORKING_BYTES', 1200):
            layer = Layer()
            stats, handles = product.install([], [layer], decoder=Mock(), quantized_type=(), backend=backend, guard=Mock(),
                                             release=Mock(), reader_stats={}, release_buffers=give)
            try:
                x = torch.arange(19 * 8).reshape(1, 19, 8).float()
                self.assertTrue(torch.equal(layer(x), x * 2))
            finally:
                for handle in handles:
                    handle.remove()
        self.assertEqual(give.call_count, stats['mlp_slices'])
        self.assertGreater(stats['mlp_slices'], 1)
        backend.empty_cache.assert_not_called()

    def test_linear_threshold_and_budget(self):
        # 1024 rows * (4096 weight + 4096 output) * 4 = 32 MiB.
        limit = 32 * 2**20
        with patch.object(product, 'FULL_LINEAR_MAX_BYTES', limit):
            self.assertEqual(product.linear_plan(4096, 4096, 1024)['mode'], 'full')
            self.assertEqual(product.linear_plan(4097, 4096, 1024)['mode'], 'sliced')
        for n in (3055, 3065):
            mp = product.mlp_plan(n, 5120, 25600)
            self.assertEqual(mp['mode'], 'sliced')
            self.assertLessEqual(mp['slice_activation_bytes'], product.MLP_WORKING_BYTES)
            for i, o in ((5120, 25600), (25600, 5120)):
                lp = product.linear_plan(mp['token_rows'], i, o, packed_columns=i)
                self.assertEqual(lp['mode'], 'sliced')
                self.assertLessEqual(lp['slice_working_bytes'], product.LINEAR_WORKING_BYTES)
        with patch.object(product, 'MLP_WORKING_BYTES', 1000):
            self.assertEqual(product.mlp_plan(10, 2, 7)['mode'], 'full')
            self.assertEqual(product.mlp_plan(11, 2, 7)['mode'], 'sliced')

    def test_oversized_output_keeps_a_row_floor_and_pool_scales_limits(self):
        # Five reference images: 5201 language tokens, 5120 -> 8192 projection.
        kwargs = dict(packed_columns=5120, packed_rows=8192)
        small = product.linear_plan(5201, 5120, 8192, **kwargs)
        self.assertEqual(small['mode'], 'sliced')
        self.assertEqual(small['output_rows'], product.MIN_SLICE_ROWS)
        self.assertGreater(small['slice_working_bytes'], product.LINEAR_WORKING_BYTES)
        self.assertEqual(product.linear_plan(5201, 5120, 12, packed_columns=5120)['output_rows'], 12)
        self.assertEqual(product.pool_scale(None), 1)
        self.assertEqual(product.pool_scale(2 * 2**30), 1)
        self.assertEqual(product.pool_scale(15 * 2**30), 5)
        with self.assertRaises(ValueError):
            product.pool_scale(0)
        scaled = product.linear_plan(5201, 5120, 8192, pool=product.pool_scale(15 * 2**30), **kwargs)
        self.assertEqual(scaled['mode'], 'full')
        self.assertEqual(product.mlp_plan(5201, 5120, 25600)['mode'], 'sliced')
        self.assertEqual(product.mlp_plan(5201, 5120, 25600, pool=8)['mode'], 'full')
        # The pool-1 plan is exactly the plan of the 3 GiB trial pool.
        self.assertEqual(product.mlp_plan(3055, 5120, 25600, pool=1), product.mlp_plan(3055, 5120, 25600))

    def test_linear_rows_bias_noncontiguous_input_and_tail(self):
        with torch.inference_mode():
            for dtype in (torch.float32, torch.bfloat16):
                torch.manual_seed(174)
                x = torch.randn(2, 15, 34, dtype=dtype)[..., ::2]
                w, b = torch.randn(23, 17, dtype=dtype), torch.randn(23, dtype=dtype)
                calls, sync, release = [], Mock(), Mock()
                def load(start, stop):
                    calls.append((start, stop))
                    return w[start:stop]
                actual = product.sliced_linear(x, 23, 7, load, b, synchronize=sync, release=release)
                expected = torch.nn.functional.linear(x, w, b)
                torch.testing.assert_close(actual, expected)
                self.assertEqual(calls, [(0, 7), (7, 14), (14, 21), (21, 23)])
                self.assertEqual(sync.call_count, 4)
                self.assertEqual(release.call_count, 4)

    def test_nvfp4_ranges_cross_scale_tiles_and_padding(self):
        source = weight_tests.MacEncoderWeightTests().source(272, 96, (269, 91))
        with torch.inference_mode():
            for dtype in (torch.float32, torch.bfloat16):
                expected = nvfp4_weight(source, dtype, 'cpu')
                actual = torch.cat([nvfp4_weight(source, dtype, 'cpu', rows=13,
                                   row_range=(s, min(s + 73, 269))) for s in range(0, 269, 73)])
                torch.testing.assert_close(actual, expected, rtol=0, atol=0)
                x = torch.randn(1, 31, 91, dtype=dtype)
                actual = product.sliced_linear(x, 269, 73, lambda a, b:
                    nvfp4_weight(source, dtype, 'cpu', row_range=(a, b)))
                torch.testing.assert_close(actual, torch.nn.functional.linear(x, expected))
            for pair in ((-1, 3), (0, 270), (2, 2)):
                with self.assertRaisesRegex(ValueError, 'row range'):
                    nvfp4_weight(source, torch.float32, 'cpu', row_range=pair)

    def test_mlp_calls_original_per_token_chunk(self):
        with torch.inference_mode():
            torch.manual_seed(174)
            x = torch.randn(1, 17, 8)
            gate, up, down = torch.randn(12, 8), torch.randn(12, 8), torch.randn(8, 12)
            def original(x):
                return torch.nn.functional.linear(torch.nn.functional.silu(
                    torch.nn.functional.linear(x, gate)) * torch.nn.functional.linear(x, up), down)
            calls = Mock(side_effect=original)
            actual = product.sliced_mlp(x, 6, calls)
            torch.testing.assert_close(actual, original(x))
            self.assertEqual([c.args[0].shape[1] for c in calls.call_args_list], [6, 6, 5])

    def test_small_function_identity_and_large_restoration(self):
        Linear = torch.nn.Linear

        class MLP(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.gate_proj, self.up_proj, self.down_proj = Linear(8, 12), Linear(8, 12), Linear(12, 8)
            def forward(self, x):
                return self.down_proj(torch.nn.functional.silu(self.gate_proj(x)) * self.up_proj(x))
        class Layer(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.mlp = MLP()
            def forward(self, x):
                return self.mlp(x)
        layer = Layer()
        linears = [layer.mlp.gate_proj, layer.mlp.up_proj, layer.mlp.down_proj]
        # Simulate the installed instance reader, keeping identity.
        for linear in linears:
            linear.forward = linear.forward
        original = [m.forward for m in linears]
        forward = layer.mlp.forward.__func__
        backend = SimpleNamespace(synchronize=Mock(), empty_cache=Mock())
        with contextlib.redirect_stdout(io.StringIO()), torch.inference_mode():
            stats, handles = product.install(linears, [layer], decoder=Mock(), quantized_type=(),
                backend=backend, guard=Mock(), release=Mock(), reader_stats={})
            x = torch.randn(1, 19, 8)
            expected = layer(x)
            self.assertEqual(stats['linear_sliced_calls'], 0)
            self.assertNotIn('forward', layer.mlp.__dict__)
            # Force ONLY token slicing; the native CPU linear remains unchanged.
            with patch.object(product, 'MLP_WORKING_BYTES', 1200):
                actual = layer(x)
            torch.testing.assert_close(actual, expected)
            self.assertGreater(stats['mlp_slices'], 1)
            self.assertNotIn('forward', layer.mlp.__dict__)
            self.assertIs(layer.mlp.forward.__func__, forward)
            # Large projection selector changes the instance reader, then restores
            # it even if the outer module fails (as on an allocator exception).
            with patch.object(product, 'FULL_LINEAR_MAX_BYTES', 1):
                with self.assertRaisesRegex(ValueError, 'FP32 operations on MPS'):
                    linears[0](x)
            for handle in handles:
                handle.remove()
            for m, old in zip(linears, original):
                self.assertIs(m.forward, old)
            self.assertFalse(layer._forward_pre_hooks)
            self.assertFalse(linears[0]._forward_pre_hooks)

    def test_inference_guards_and_cleanup_on_failure(self):
        x = torch.ones(1, 3, 8)
        with torch.enable_grad(), self.assertRaisesRegex(RuntimeError, 'without gradients'):
            product.sliced_linear(x, 9, 4, Mock())
        with torch.enable_grad(), self.assertRaisesRegex(RuntimeError, 'without gradients'):
            product.sliced_mlp(x, 2, Mock())
        cleanup = Mock()
        with torch.inference_mode(), self.assertRaisesRegex(RuntimeError, 'decoder failed'):
            product.sliced_linear(x, 9, 4, Mock(side_effect=RuntimeError('decoder failed')), release=cleanup)
        cleanup.assert_called_once()

    def test_partial_install_removes_already_registered_hooks(self):
        module = torch.nn.Linear(8, 12)
        original = Mock()
        module.forward = original
        layer = torch.nn.Module()
        layer.mlp = torch.nn.Module()
        with patch.object(layer, 'register_forward_pre_hook', side_effect=RuntimeError('fixture')), \
                self.assertRaisesRegex(RuntimeError, 'fixture'):
            product.install([module], [layer], decoder=Mock(), quantized_type=(), backend=Mock(),
                            guard=Mock(), release=Mock(), reader_stats={})
        self.assertFalse(module._forward_pre_hooks)
        self.assertIs(module.forward, original)


if __name__ == '__main__':
    unittest.main()


class LayersWithoutBias(unittest.TestCase):
    """#1525: the encoder's NVFP4 layers have no bias attribute; every Mac encode read module.bias and stopped."""

    def test_a_quantized_layer_without_a_bias_attribute_has_none(self):
        from freevideo_engine.text_encoder.layers import NVFP4Linear
        layer = NVFP4Linear(128, 128)
        self.assertFalse(hasattr(layer, 'bias'))
        self.assertIsNone(product.linear_bias(layer))
        self.assertIsNone(product.linear_bias(layer, 'cpu', torch.float32))

    def test_a_layer_with_a_bias_gives_it_on_the_device_and_dtype_asked(self):
        layer = torch.nn.Linear(4, 3)
        bias = product.linear_bias(layer, 'cpu', torch.float64)
        self.assertEqual(bias.dtype, torch.float64)
        torch.testing.assert_close(bias, layer.bias.data.double())
        self.assertEqual(product.linear_bias(layer).data_ptr(), layer.bias.data_ptr())   # no copy when nothing is asked
        self.assertIsNone(product.linear_bias(torch.nn.Linear(4, 3, bias=False)))


class RealQuantizedSlices(unittest.TestCase):
    """#1525: the sliced product on FreeVideo's own NVFP4 layer, which has no bias attribute (the fixtures above use
    plain linears with quantized_type=())."""

    def test_a_sliced_layer_without_a_bias_attribute_passes_none(self):
        from freevideo_engine.text_encoder.layers import NVFP4Linear
        layer = NVFP4Linear(128, 640)
        self.assertFalse(hasattr(layer, 'bias'))
        layer.forward = Mock()
        with contextlib.redirect_stdout(io.StringIO()), \
                patch.object(product, 'FULL_LINEAR_MAX_BYTES', 1024), patch.object(product, 'LINEAR_WORKING_BYTES', 128 * 2**10):
            stats, handles = product.install([layer], [], decoder=Mock(), quantized_type=NVFP4Linear, backend=Mock(),
                                             guard=Mock(), release=Mock(), pool_bytes=3 * 2**30,
                                             reader_stats=dict(linear_calls=0, weight_decode_seconds=0., largest_weight_bytes=0))
            try:
                x = SimpleNamespace(shape=(1, 200, 128), dtype=torch.float32,
                                    device=SimpleNamespace(type='mps'), element_size=lambda: 4)
                with patch.object(product, 'sliced_linear', return_value='out') as run:
                    self.assertEqual(layer(x), 'out')
            finally:
                for handle in handles:
                    handle.remove()
        self.assertIsNone(run.call_args.args[4])
