"""Scheduling-only input-VAE bounds, with native MPS numerical controls."""
import unittest
from unittest.mock import patch

import torch

from freevideo_engine.backends.mps_vae_encode import bounded_encoder


class EncoderLifetimeTests(unittest.TestCase):
    def model(self):
        # Include a subclass as used by the pinned H3 causal convolutions.
        class Conv(torch.nn.Conv3d):
            pass
        return torch.nn.Sequential(Conv(3, 8, 3, padding=1), torch.nn.SiLU(),
            torch.nn.GroupNorm(2, 8), Conv(8, 4, 3, padding=1)).eval().requires_grad_(False)

    def test_same_cpu_operators_with_mocked_native_fences_and_removed_hooks(self):
        model = self.model()
        x = torch.randn(1, 3, 3, 12, 16)
        with torch.no_grad(), patch('torch.mps.synchronize') as sync, patch('torch.mps.empty_cache') as empty:
            expected = model(x)
            with bounded_encoder(model) as stats:
                actual = model(x)
                self.assertEqual(stats['convolution_completions'], 2)
                self.assertEqual(stats['convolution_modules'], 2)
            torch.testing.assert_close(actual, expected, rtol=0, atol=0)
            self.assertEqual(sync.call_count, 2)
            self.assertEqual(empty.call_count, 2)
            self.assertTrue(all(not m._forward_hooks for m in model.modules()))
            model(x)
            self.assertEqual(sync.call_count, 2)

    def test_failure_removes_only_our_hooks_and_propagates(self):
        model = self.model()
        other = model[0].register_forward_hook(lambda *args: None)
        with torch.no_grad(), patch('torch.mps.synchronize', side_effect=RuntimeError('fence failed')), \
                patch('torch.mps.empty_cache') as empty:
            with self.assertRaisesRegex(RuntimeError, 'fence failed'):
                with bounded_encoder(model):
                    model(torch.randn(1, 3, 2, 8, 8))
            empty.assert_not_called()
        self.assertEqual(len(model[0]._forward_hooks), 1)
        self.assertFalse(model[3]._forward_hooks)
        other.remove()

    def test_rejects_training_and_unknown_model_before_hooks(self):
        model = self.model()
        with self.assertRaisesRegex(RuntimeError, 'requires inference'):
            with bounded_encoder(model):
                pass
        with torch.no_grad(), self.assertRaisesRegex(ValueError, 'convolution modules'):
            with bounded_encoder(torch.nn.Identity()):
                pass
        self.assertTrue(all(not m._forward_hooks for m in model.modules()))

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_native_mps_convolution_results_are_exact(self):
        from freevideo_engine.backends import get_backend
        backend = get_backend('mps')
        backend.configure_budget(2 * 2**30, reserve_bytes=2 * 2**30)
        model = self.model().to('mps')
        with torch.no_grad():
            for shape in ((1, 3, 1, 16, 16), (1, 3, 5, 12, 16), (2, 3, 3, 8, 8)):
                x = torch.randn(shape).to('mps')
                expected = model(x).cpu()
                with bounded_encoder(model):
                    actual = model(x).cpu()
                self.assertTrue(torch.isfinite(actual).all())
                torch.testing.assert_close(actual, expected, rtol=0, atol=0)
        self.assertTrue(all(not m._forward_hooks for m in model.modules()))


def tiny_vae():
    from diffusers import AutoencoderKLMiniMaxH3
    torch.manual_seed(7)
    model = AutoencoderKLMiniMaxH3(in_channels=3, out_channels=3, latent_channels=4, block_out_channels=[16, 32, 32],
        layers_per_block=2, spatial_downsample_factors=[2, 2, 1], temporal_downsample_factors=[1, 2, 1],
        norm_num_groups=8, decoder_num_layers=1, decoder_num_attention_heads=2, decoder_attention_head_dim=8,
        decoder_num_register_tokens=1, decoder_ffn_mult=1, clip_length=17, token_drop=3,
        latents_mean=[0.] * 4, latents_std=[1.] * 4)
    model.decoder = None
    model.post_quant_conv = None
    return model.eval().requires_grad_(False)


class LeanEncoderTests(unittest.TestCase):
    """The tile encoder with fewer live tensors computes the same values."""

    def setUp(self):
        try:
            self.model = tiny_vae()
        except ImportError:
            self.skipTest('diffusers is not installed')
        self.x = torch.randn(1, 3, 17, 24, 40)

    def encode(self, **settings):
        with torch.no_grad(), patch('torch.mps.synchronize'), patch('torch.mps.empty_cache'):
            expected = self.model._encode_clip(self.x)
            with bounded_encoder(self.model, device='cpu') as stats:
                stats.update(settings)
                actual = self.model._encode_clip(self.x)
        return expected, actual, stats

    def test_values_are_bitwise_equal_and_forwards_are_removed(self):
        for settings in ({}, {'residual_offload': True}):
            expected, actual, stats = self.encode(**settings)
            self.assertTrue(torch.equal(actual, expected), settings)
            self.assertEqual(stats['lean_resnet_blocks'], 6)
            self.assertTrue(all('forward' not in m.__dict__ for m in self.model.modules()))
            self.assertTrue(all(not m._forward_hooks and not m._forward_pre_hooks for m in self.model.modules()))

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_native_mps_values_are_bitwise_equal(self):
        from freevideo_engine.backends import get_backend
        get_backend('mps').configure_budget(2 * 2**30, reserve_bytes=2 * 2**30)
        host, x = tiny_vae(), self.x.to('mps')
        with torch.no_grad():
            expected = self.model.to('mps')._encode_clip(x).cpu()
            for settings in ({}, {'residual_offload': True}):
                with bounded_encoder(host, device='mps') as stats:
                    stats.update(settings)
                    actual = host._encode_clip(x).cpu()
                self.assertTrue(torch.isfinite(actual).all())
                torch.testing.assert_close(actual, expected, rtol=0, atol=0)

    def test_each_stage_uploads_its_weights_and_returns_the_host_copies(self):
        before = {n: p.data.data_ptr() for n, p in self.model.named_parameters()}
        _, _, stats = self.encode()
        self.assertEqual(stats['staged_weight_bytes'], sum(p.numel() * 4 for p in self.model.parameters()))
        for name, parameter in self.model.named_parameters():
            self.assertEqual(parameter.data.data_ptr(), before[name])

    def test_failure_returns_host_weights_and_removes_the_overrides(self):
        before = {n: p.data.data_ptr() for n, p in self.model.named_parameters()}
        with torch.no_grad(), patch('torch.mps.synchronize'), patch('torch.mps.empty_cache'), \
                patch.object(torch.nn.Conv3d, 'forward', side_effect=RuntimeError('boom')):
            with self.assertRaisesRegex(RuntimeError, 'boom'):
                with bounded_encoder(self.model, device='cpu'):
                    self.model._encode_clip(self.x)
        for name, parameter in self.model.named_parameters():
            self.assertEqual(parameter.data.data_ptr(), before[name])
        self.assertTrue(all('forward' not in m.__dict__ and not m._forward_pre_hooks for m in self.model.modules()))

    def test_retry_after_a_failed_stage_keeps_the_host_copies(self):
        # A copy on a "device" is a clone, so a stage left uploaded by a failed
        # attempt is distinguishable from its host copy.
        original_to, original_forward = torch.Tensor.to, torch.nn.Conv3d.forward
        def to(tensor, *args, **kwargs):
            if args and args[0] == 'fake':
                return tensor.clone()
            return original_to(tensor, *args, **kwargs)
        calls = []
        def forward(conv, value):
            calls.append(1)
            if len(calls) == 9:
                raise RuntimeError('MPS backend out of memory')
            return original_forward(conv, value)
        before = {n: p.data.data_ptr() for n, p in self.model.named_parameters()}
        with torch.no_grad(), patch('torch.mps.synchronize'), patch('torch.mps.empty_cache'), \
                patch.object(torch.Tensor, 'to', new=to), patch.object(torch.nn.Conv3d, 'forward', new=forward):
            expected = self.model._encode_clip(self.x)
            calls.clear()
            with bounded_encoder(self.model, device='fake') as stats:
                with self.assertRaisesRegex(RuntimeError, 'out of memory'):
                    self.model._encode_clip(self.x)
                stats['residual_offload'] = True
                actual = self.model._encode_clip(self.x)
        self.assertTrue(torch.equal(actual, expected))
        for name, parameter in self.model.named_parameters():
            self.assertEqual(parameter.data.data_ptr(), before[name], name)

    def test_unpinned_structure_puts_the_whole_model_on_the_device(self):
        plain = torch.nn.Sequential(torch.nn.Conv3d(3, 4, 3, padding=1))
        with torch.no_grad(), patch('torch.mps.synchronize'), patch('torch.mps.empty_cache'), \
                patch.object(plain, 'to') as moved:
            with bounded_encoder(plain, device='mps'):
                pass
        moved.assert_called_once_with('mps')
        # The pinned structure with a weight outside every stage cannot be staged.
        self.model.extra = torch.nn.Parameter(torch.zeros(2), requires_grad=False)
        with torch.no_grad(), patch('torch.mps.synchronize'), patch('torch.mps.empty_cache'), \
                patch.object(self.model, 'to') as moved:
            with bounded_encoder(self.model, device='mps') as stats:
                pass
        moved.assert_called_once_with('mps')
        self.assertEqual(stats['staged_weight_bytes'], 0)

    def test_unexpected_structure_keeps_only_the_fences(self):
        model = torch.nn.Sequential(torch.nn.Conv3d(3, 4, 3, padding=1))
        with torch.no_grad(), patch('torch.mps.synchronize'), patch('torch.mps.empty_cache'):
            with bounded_encoder(model, device='cpu') as stats:
                model(torch.randn(1, 3, 2, 4, 4))
        self.assertEqual((stats['lean_resnet_blocks'], stats['staged_weight_bytes']), (0, 0))


class HostMemoryRetryTests(unittest.TestCase):
    def test_one_retry_after_mps_exhaustion_with_the_offload_switch_set(self):
        from freevideo_engine.media_encoding import _retry_in_host_memory
        memory, calls = {}, []
        def encode():
            calls.append(dict(memory))
            if len(calls) == 1:
                raise RuntimeError('MPS backend out of memory (MPS allocated: 2.16 GiB, max allowed: 2.39 GiB).')
            return 'latent'
        with patch('torch.mps.empty_cache') as empty:
            self.assertEqual(_retry_in_host_memory(memory, encode), 'latent')
        self.assertEqual(calls, [{}, memory])
        self.assertTrue(memory['residual_offload'])
        self.assertIn('MPS backend out of memory', memory['memory_retry'])
        empty.assert_called_once()

    def test_other_errors_second_exhaustion_and_cuda_are_not_retried(self):
        from freevideo_engine.media_encoding import _retry_in_host_memory
        calls = []
        def fail(message):
            def encode():
                calls.append(message)
                raise RuntimeError(message)
            return encode
        with self.assertRaisesRegex(RuntimeError, 'other'):
            _retry_in_host_memory({}, fail('other'))
        with patch('torch.mps.empty_cache'), self.assertRaisesRegex(RuntimeError, 'MPS backend out of memory'):
            _retry_in_host_memory({}, fail('MPS backend out of memory'))
        self.assertEqual(calls, ['other', 'MPS backend out of memory', 'MPS backend out of memory'])
        calls.clear()
        with self.assertRaisesRegex(RuntimeError, 'MPS backend out of memory'):
            _retry_in_host_memory(None, fail('MPS backend out of memory'))
        self.assertEqual(len(calls), 1)


if __name__ == '__main__':
    unittest.main()


class NonFiniteTileTests(unittest.TestCase):
    """A tile with non-finite values is recomputed at once instead of failing after the last tile."""

    def setUp(self):
        try:
            self.model = tiny_vae()
        except ImportError:
            self.skipTest('diffusers is not installed')
        self.model.enable_tiling(tile_sample_min_height=24, tile_sample_min_width=24,
                                 tile_sample_min_overlap_height=8, tile_sample_min_overlap_width=8)
        self.x = torch.randn(1, 3, 17, 24, 40)
        self.conv_out = self.model.encoder.conv_out
        self.before = {n: p.data.data_ptr() for n, p in self.model.named_parameters()}

    def run_clip(self, fault, device='cpu'):
        """Encode with `fault(call_index, conv)` deciding which conv_out calls return NaN."""
        calls = []
        def faulty(conv, value):
            out = type(conv).forward(conv, value)
            calls.append(1)
            return out * float('nan') if fault(len(calls), conv) else out
        original_to = torch.Tensor.to
        def to(tensor, *args, **kwargs):
            return tensor.clone() if args and args[0] == 'fake' else original_to(tensor, *args, **kwargs)
        with torch.no_grad(), patch('torch.mps.synchronize'), patch('torch.mps.empty_cache'), \
                patch.object(torch.Tensor, 'to', new=to):
            expected = self.model._encode_clip(self.x)
            self.conv_out.forward = lambda value: faulty(self.conv_out, value)
            try:
                with bounded_encoder(self.model, device=device) as stats:
                    try:
                        actual = self.model._encode_clip(self.x)
                    except RuntimeError as error:
                        actual = error
            finally:
                self.conv_out.__dict__.pop('forward', None)
        return expected, actual, stats

    def assert_clean(self):
        for name, parameter in self.model.named_parameters():
            self.assertEqual(parameter.data.data_ptr(), self.before[name], name)
        self.assertTrue(all('forward' not in m.__dict__ and not m._forward_hooks and not m._forward_pre_hooks
                            for m in self.model.modules()))

    def test_healthy_tiles_are_unchanged_and_counted_as_zero(self):
        expected, actual, stats = self.run_clip(lambda call, conv: False)
        self.assertTrue(torch.equal(actual, expected))
        self.assertEqual((stats['nonfinite_tiles'], stats['nonfinite_recoveries']), (0, {}))
        self.assert_clean()

    def test_a_transient_fault_is_recovered_by_repeating_the_tile(self):
        expected, actual, stats = self.run_clip(lambda call, conv: call == 2)
        self.assertTrue(torch.equal(actual, expected))
        self.assertEqual(stats['nonfinite_tiles'], 1)
        self.assertEqual(stats['nonfinite_recoveries'], {'device-retry': 1})
        self.assertEqual(stats['nonfinite_first_tile']['index'], 2)
        self.assert_clean()

    def test_a_fault_of_the_lean_operators_falls_back_to_the_original_ones_for_later_tiles(self):
        def poison(norm, box):
            return poison.original(norm, box) * float('nan')
        from freevideo_engine.backends import mps_vae_encode as module
        poison.original = module._norm_silu
        with patch.object(module, '_norm_silu', new=poison):
            expected, actual, stats = self.run_clip(lambda call, conv: False)
        self.assertTrue(torch.equal(actual, expected))
        self.assertEqual(stats['nonfinite_tiles'], 1)
        self.assertEqual(stats['nonfinite_recoveries'], {'plain': 1})
        self.assert_clean()

    def test_a_device_fault_is_rescued_on_the_cpu_with_the_same_weights(self):
        host = {n: p.data.data_ptr() for n, p in self.model.named_parameters()}
        faulty_on_device = lambda call, conv: conv.weight.data_ptr() != host['encoder.conv_out.weight']
        expected, actual, stats = self.run_clip(faulty_on_device, device='fake')
        self.assertTrue(torch.equal(actual, expected))
        self.assertEqual(stats['nonfinite_tiles'], 2)
        self.assertEqual(stats['nonfinite_recoveries'], {'cpu': 2})
        self.assertEqual(stats['cpu_tiles'], 2)
        self.assert_clean()

    def test_a_tile_that_no_level_fixes_stops_the_encode_with_a_clear_error(self):
        _, actual, stats = self.run_clip(lambda call, conv: True)
        self.assertIsInstance(actual, RuntimeError)
        self.assertIn('non-finite values for tile 1', str(actual))
        self.assertEqual(stats['nonfinite_tiles'], 1)
        self.assert_clean()

    def test_cpu_rescues_are_bounded(self):
        from freevideo_engine.backends import mps_vae_encode as module
        host = {n: p.data.data_ptr() for n, p in self.model.named_parameters()}
        faulty_on_device = lambda call, conv: conv.weight.data_ptr() != host['encoder.conv_out.weight']
        with patch.object(module, 'CPU_TILE_LIMIT', 1):
            _, actual, stats = self.run_clip(faulty_on_device, device='fake')
        self.assertIsInstance(actual, RuntimeError)
        self.assertEqual(stats['cpu_tiles'], 1)
        self.assert_clean()

    def test_an_exception_during_the_cpu_rescue_restores_everything(self):
        host = {n: p.data.data_ptr() for n, p in self.model.named_parameters()}
        original = torch.nn.GroupNorm.forward
        def broken(norm, value):
            if broken.armed and value.device.type == 'cpu':
                raise RuntimeError('cpu level failed')
            return original(norm, value)
        broken.armed = False
        def fault(call, conv):
            bad = conv.weight.data_ptr() != host['encoder.conv_out.weight']
            broken.armed = broken.armed or bad  # from the first device fault on, the CPU level breaks
            return bad
        with patch.object(torch.nn.GroupNorm, 'forward', new=broken):
            _, actual, _ = self.run_clip(fault, device='fake')
        self.assertIsInstance(actual, RuntimeError)
        self.assertIn('cpu level failed', str(actual))
        self.assert_clean()

    def test_cpu_stages_are_not_counted_as_uploaded_weights(self):
        host = {n: p.data.data_ptr() for n, p in self.model.named_parameters()}
        faulty_on_device = lambda call, conv: conv.weight.data_ptr() != host['encoder.conv_out.weight']
        _, _, stats = self.run_clip(faulty_on_device, device='fake')
        # Two tiles: the encoder stages upload three times (attempt, repeat, original operators), quant_conv once; the CPU rescue adds nothing.
        encoder = sum(p.numel() * 4 for p in self.model.encoder.parameters())
        quant = sum(p.numel() * 4 for p in self.model.quant_conv.parameters())
        self.assertEqual(stats['staged_weight_bytes'], 2 * (3 * encoder + quant))

    def test_unpinned_encoder_has_no_plain_level(self):
        class Plain(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.encoder = torch.nn.Sequential(torch.nn.Conv3d(3, 4, 3, padding=1))
        model = Plain()
        with torch.no_grad(), patch('torch.mps.synchronize'), patch('torch.mps.empty_cache'):
            with bounded_encoder(model, device='cpu'):
                model.encoder.forward = model.encoder.forward  # no-op: the guard wraps this forward
                with patch.object(torch.Tensor, 'isfinite', lambda self: torch.zeros(1, dtype=torch.bool)):
                    with self.assertRaisesRegex(RuntimeError, r'\(device-retry\)'):
                        model.encoder(torch.randn(1, 3, 2, 4, 4))
