"""Explicit VAE Linear storage caching preserves its FP16 autocast recipe."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import torch
from safetensors.torch import save_file

from freevideo_engine.backends.mps_weights import LayerResidency


class Block(torch.nn.Module):
    def __init__(self, device='cpu'):
        super().__init__()
        self.projection = torch.nn.Linear(32, 64, device=device)
        self.norm = torch.nn.LayerNorm(64, device=device)
        self.scale = torch.nn.Parameter(torch.ones(64, device=device))

    def forward(self, x):
        return self.norm(self.projection(x).float()) * self.scale


class VAEComputeCacheTests(unittest.TestCase):
    @torch.no_grad()
    def compare(self, device, retain, preload=False):
        with tempfile.TemporaryDirectory() as folder:
            torch.manual_seed(1729)
            original = Block().eval().requires_grad_(False)
            source = Path(folder) / 'vae.safetensors'
            save_file(original.state_dict(), source)
            original.to(device)
            unloaded = Block('meta').eval().requires_grad_(False)
            backend = SimpleNamespace(device=device, synchronize=Mock(), empty_cache=Mock(),
                                      memory_info=Mock(return_value=(2**30, 2**30)))
            if device == 'mps':
                from freevideo_engine.backends import get_backend
                backend = get_backend('mps')
                backend.configure_budget(2 * 2**30, reserve_bytes=2 * 2**30)
            value = torch.randn(2, 31, 32, device=device)
            with torch.autocast(device_type=device, dtype=torch.float16, cache_enabled=False):
                expected = original(value)
                with LayerResidency([(unloaded, source, '', ())], {}, backend,
                        resident_bytes=2**20 if retain else 0, working_reserve_bytes=2**20,
                        linear_dtype=torch.float16, preload=preload) as residency:
                    for _ in range(3):
                        actual = unloaded(value)
                        self.assertEqual(actual.dtype, torch.float32)
                        torch.testing.assert_close(actual, expected, rtol=0, atol=0)
                        self.assertEqual(unloaded.projection.weight.dtype, torch.float16)
                        self.assertEqual(unloaded.projection.bias.dtype, torch.float16)
                        self.assertEqual(unloaded.norm.weight.dtype, torch.float32)
                        self.assertEqual(unloaded.scale.dtype, torch.float32)
                    self.assertEqual(residency.loads, 1 if retain else 3)
                    self.assertEqual(residency.cache_hits, (3 if preload else 2) if retain else 0)
                    size = sum(p.numel() * (2 if n.startswith('projection.') else 4)
                               for n, p in original.named_parameters())
                    self.assertEqual(residency.peak_layer_bytes, size)
            self.assertTrue(all(p.is_meta for p in unloaded.parameters()))

    def test_cpu_streamed_and_retained_cache_matches_original_autocast(self):
        for retain in (False, True):
            with self.subTest(retain=retain):
                self.compare('cpu', retain)

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_native_streamed_and_retained_cache_matches_original_autocast(self):
        for retain in (False, True):
            with self.subTest(retain=retain):
                self.compare('mps', retain)

    def test_cpu_preloaded_cache_matches_original_autocast(self):
        self.compare('cpu', True, preload=True)

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_native_preloaded_cache_matches_original_autocast(self):
        self.compare('mps', True, preload=True)

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    @torch.no_grad()
    def test_native_preloaded_forwards_complete_after_context_releases_weights(self):
        from freevideo_engine.backends import get_backend
        with tempfile.TemporaryDirectory() as folder:
            torch.manual_seed(2468)
            original = Block().eval().requires_grad_(False)
            source = Path(folder) / 'vae.safetensors'
            save_file(original.state_dict(), source)
            original.to('mps')
            unloaded = Block('meta').eval().requires_grad_(False)
            backend = get_backend('mps')
            backend.configure_budget(2 * 2**30, reserve_bytes=2 * 2**30)
            inputs = [torch.randn(2, 31, 32, device='mps') for _ in range(5)]
            with torch.autocast(device_type='mps', dtype=torch.float16, cache_enabled=False):
                expected = [original(value) for value in inputs]
                with LayerResidency([(unloaded, source, '', ())], {}, backend,
                        resident_bytes=2**20, working_reserve_bytes=2**20,
                        linear_dtype=torch.float16, preload=True) as residency:
                    actual = [unloaded(value) for value in inputs]
                    self.assertEqual(residency.deferred_cached_forwards, len(inputs))
            self.assertTrue(all(p.is_meta for p in unloaded.parameters()))
            for value, reference in zip(actual, expected):
                torch.testing.assert_close(value, reference, rtol=0, atol=0)

    def test_other_dtypes_and_fp8_policy_fail_before_hooks(self):
        for dtype, linears in ((torch.float32, {}), (torch.bfloat16, {}),
                               (torch.float16, {'projection': {}})):
            with self.subTest(dtype=dtype, linears=linears), self.assertRaises(ValueError):
                LayerResidency([], linears, None, linear_dtype=dtype)


if __name__ == '__main__':
    unittest.main()
