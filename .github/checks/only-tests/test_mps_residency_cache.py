"""Optional native weight retention preserves math, budgets and cleanup."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import torch
from safetensors.torch import save_file

from freevideo_engine.backends.mps_weights import LayerResidency


class RetainedLayerTests(unittest.TestCase):
    def fixture(self, folder, dtype=torch.float32):
        specs, expected = [], []
        for index in range(3):
            weight = (torch.arange(12).reshape(3, 4).float() / 64 + index / 8).to(dtype)
            bias = torch.arange(3).to(dtype) / 32
            path = Path(folder) / ('%d.safetensors' % index)
            save_file({'weight': weight, 'bias': bias}, path)
            module = torch.nn.Linear(4, 3, device='meta', dtype=dtype).eval().requires_grad_(False)
            specs.append((module, path, '', ()))
            expected.append((weight, bias))
        return specs, expected

    def backend(self):
        return SimpleNamespace(device='cpu', synchronize=Mock(), empty_cache=Mock(),
                               memory_info=Mock(return_value=(2**30, 2**30)))

    @torch.no_grad()
    def compare(self, device):
        for dtype in (torch.float32, torch.bfloat16):
            with self.subTest(dtype=dtype), tempfile.TemporaryDirectory() as folder:
                specs, expected = self.fixture(folder, dtype)
                backend = self.backend()
                if device == 'mps':
                    from freevideo_engine.backends import get_backend
                    backend = get_backend('mps')
                    backend.configure_budget(2 * 2**30, reserve_bytes=2 * 2**30)
                size = 15 * torch.empty((), dtype=dtype).element_size()
                x = torch.arange(68, device=device).reshape(17, 4).to(dtype) / 32
                expected = [torch.nn.functional.linear(x, w.to(device), b.to(device)) for w, b in expected]
                with LayerResidency(specs, {}, backend, resident_bytes=size,
                                    working_reserve_bytes=1024) as residency:
                    for _ in range(3):
                        for (module, *_), reference in zip(specs, expected):
                            torch.testing.assert_close(module(x), reference, rtol=0, atol=0)
                    self.assertEqual(residency.loads, 7)
                    self.assertEqual(residency.cache_hits, 2)
                    self.assertEqual(residency.retained, {0: size})
                    self.assertEqual(residency.peak_retained_bytes, size)
                    self.assertTrue(all(p.is_meta for module, *_ in specs[1:] for p in module.parameters()))
                self.assertEqual(residency.retained_bytes, 0)
                self.assertEqual(residency.retained, {})
                self.assertTrue(all(p.is_meta for module, *_ in specs for p in module.parameters()))

    def test_cpu_fixed_subset_preserves_outputs_and_avoids_cycle_thrashing(self):
        self.compare('cpu')

    @torch.no_grad()
    def test_queued_streaming_finishes_work_at_context_exit(self):
        with tempfile.TemporaryDirectory() as folder:
            specs, expected = self.fixture(folder)
            backend = self.backend()
            backend.memory_info.return_value = (4 * 2**30, 8 * 2**30)
            x = torch.ones(1, 4)
            with LayerResidency(specs, {}, backend, synchronize_layers=False,
                                release_cache_every_layer=False) as residency:
                for module, *_ in specs:
                    module(x)
                self.assertTrue(residency.pending_work)
                backend.synchronize.assert_not_called()
                backend.empty_cache.assert_not_called()
                self.assertTrue(all(p.is_meta for module, *_ in specs for p in module.parameters()))
            backend.synchronize.assert_called_once()
            backend.empty_cache.assert_called_once()
            self.assertFalse(residency.pending_work)
            residency.close()
            backend.synchronize.assert_called_once()
            self.assertIn('queued', residency.stats()['policy'])

    @torch.no_grad()
    def test_queued_streaming_preserves_completion_and_failure_fences(self):
        for fails in (False, True):
            with self.subTest(fails=fails), tempfile.TemporaryDirectory() as folder:
                specs, _ = self.fixture(folder)
                backend = self.backend()
                events = []
                backend.synchronize.side_effect = lambda: events.append('fence')
                progress = lambda index: events.append('completed')
                with LayerResidency(specs, {}, backend, progress=progress, synchronize_layers=False,
                                    release_cache_every_layer=False) as residency:
                    original_release = residency._release
                    def release(index):
                        events.append('release')
                        return original_release(index)
                    with patch.object(residency, '_release', side_effect=release):
                        if fails:
                            specs[0][0].forward = Mock(side_effect=RuntimeError('queued failure'))
                            with self.assertRaisesRegex(RuntimeError, 'queued failure'):
                                specs[0][0](torch.ones(1, 4))
                        else:
                            specs[0][0](torch.ones(1, 4))
                self.assertEqual(events, ['fence', 'release'] + ([] if fails else ['completed']))

    def test_queue_options_are_explicit_and_validated(self):
        for options in (dict(synchronize_layers=1), dict(release_cache_every_layer='no'),
                        dict(cache_floor_bytes=-1), dict(cache_floor_bytes=True)):
            with self.assertRaisesRegex(ValueError, 'fence/cache'):
                LayerResidency([], {}, self.backend(), **options)

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    @torch.no_grad()
    def test_native_queued_layers_keep_buffers_alive_until_completion(self):
        from freevideo_engine.backends import get_backend
        backend = get_backend('mps')
        backend.configure_budget(2 * 2**30, reserve_bytes=2 * 2**30)
        with tempfile.TemporaryDirectory() as folder:
            specs, expected = self.fixture(folder)
            x = torch.arange(68, device='mps').reshape(17, 4).float() / 32
            reference = [torch.nn.functional.linear(x, w.to('mps'), b.to('mps')) for w, b in expected]
            outputs = []
            with LayerResidency(specs, {}, backend, synchronize_layers=False,
                                release_cache_every_layer=False, cache_floor_bytes=0):
                for _ in range(3):
                    for module, *_ in specs:
                        outputs.append(module(x))
            for index, result in enumerate(outputs):
                self.assertTrue(torch.equal(result.cpu(), reference[index % len(specs)].cpu()))
            self.assertTrue(all(p.is_meta for module, *_ in specs for p in module.parameters()))

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_native_mps_fixed_subset_preserves_outputs(self):
        self.compare('mps')

    @torch.no_grad()
    def test_low_headroom_reclaims_before_next_layer_and_does_not_retain(self):
        with tempfile.TemporaryDirectory() as folder:
            specs, _ = self.fixture(folder)
            backend = self.backend()
            x = torch.ones(1, 4)
            with LayerResidency(specs, {}, backend, resident_bytes=120, working_reserve_bytes=1024) as residency:
                specs[0][0](x)
                specs[1][0](x)
                self.assertEqual(residency.retained_bytes, 120)
                backend.memory_info.return_value = (512, 2**30)
                specs[2][0](x)
                self.assertEqual(residency.evictions, 2)
                self.assertEqual(residency.retained_bytes, 0)
                self.assertTrue(all(p.is_meta for module, *_ in specs for p in module.parameters()))
                backend.memory_info.return_value = (2**30, 2**30)
                specs[0][0](x)
                self.assertEqual(residency.retained_bytes, 60)

    @torch.no_grad()
    def test_admission_margin_prevents_refilling_at_eviction_threshold(self):
        with tempfile.TemporaryDirectory() as folder:
            specs, _ = self.fixture(folder)
            backend = self.backend()
            x = torch.ones(1, 4)
            with LayerResidency(specs, {}, backend, resident_bytes=180, working_reserve_bytes=1024) as residency:
                specs[0][0](x)
                backend.memory_info.return_value = (1100, 2**30)
                for _ in range(3):
                    for module, *_ in specs:
                        module(x)
                self.assertEqual(residency.retained, {0: 60})
                self.assertEqual(residency.cache_hits, 3)
                self.assertEqual(residency.evictions, 0)
                self.assertEqual(residency.loads, 7)

    @torch.no_grad()
    def test_reclaim_returns_unused_driver_heaps_before_evicting_weights(self):
        with tempfile.TemporaryDirectory() as folder:
            specs, _ = self.fixture(folder)
            backend = self.backend()
            x = torch.ones(1, 4)
            with LayerResidency(specs, {}, backend, resident_bytes=60, working_reserve_bytes=1024) as residency:
                specs[0][0](x)
                backend.memory_info.return_value = (512, 2**30)
                def return_heaps():
                    backend.memory_info.return_value = (2**30, 2**30)
                backend.empty_cache.side_effect = return_heaps
                specs[0][0](x)
                self.assertEqual(residency.loads, 1)
                self.assertEqual(residency.cache_hits, 1)
                self.assertEqual(residency.evictions, 0)

    @torch.no_grad()
    def test_preload_selects_fixed_subset_and_never_refills_evicted_weights(self):
        with tempfile.TemporaryDirectory() as folder:
            specs, _ = self.fixture(folder)
            backend = self.backend()
            x = torch.ones(1, 4)
            with LayerResidency(specs, {}, backend, resident_bytes=120,
                                working_reserve_bytes=1024, preload=True) as residency:
                self.assertEqual(residency.loads, 2)
                self.assertEqual(residency.preloaded_layers, 2)
                for module, *_ in specs:
                    module(x)
                self.assertEqual(residency.cache_hits, 2)
                self.assertEqual(residency.loads, 3)
                backend.memory_info.return_value = (512, 2**30)
                specs[2][0](x)
                self.assertEqual(residency.retained_bytes, 0)
                backend.memory_info.return_value = (2**30, 2**30)
                for module, *_ in specs:
                    module(x)
                self.assertEqual(residency.retained_bytes, 0)
            self.assertTrue(all(p.is_meta for module, *_ in specs for p in module.parameters()))

    def test_preload_leaves_workspace_and_cleans_partial_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            specs, _ = self.fixture(folder)
            backend = self.backend()
            backend.memory_info.return_value = (1280, 2**30)
            with LayerResidency(specs, {}, backend, resident_bytes=120,
                                working_reserve_bytes=1024, preload=True) as residency:
                self.assertEqual(residency.loads, 0)
            backend.memory_info.return_value = (2**30, 2**30)
            from freevideo_engine.backends import mps_weights
            original = mps_weights._bind
            def bind(module, name, value):
                if module is specs[1][0] and name == 'weight' and not value.is_meta:
                    raise MemoryError('preload upload')
                return original(module, name, value)
            with self.assertRaisesRegex(MemoryError, 'preload upload'), patch.object(mps_weights, '_bind', bind):
                with LayerResidency(specs, {}, backend, resident_bytes=120,
                                    working_reserve_bytes=1024, preload=True):
                    self.fail('Partial preload must fail entry')
            self.assertTrue(all(p.is_meta for module, *_ in specs for p in module.parameters()))
            self.assertTrue(all(not module._forward_hooks and not module._forward_pre_hooks for module, *_ in specs))

    @torch.no_grad()
    def test_preloaded_hits_defer_fences_until_reclamation_or_exit(self):
        with tempfile.TemporaryDirectory() as folder:
            specs, expected = self.fixture(folder)
            backend = self.backend()
            x = torch.ones(1, 4)
            with LayerResidency(specs, {}, backend, resident_bytes=60,
                                working_reserve_bytes=1024, preload=True) as residency:
                backend.synchronize.reset_mock()
                backend.empty_cache.reset_mock()
                for _ in range(3):
                    torch.testing.assert_close(specs[0][0](x),
                        torch.nn.functional.linear(x, *expected[0]), rtol=0, atol=0)
                self.assertEqual(residency.deferred_cached_forwards, 3)
                backend.synchronize.assert_not_called()
                backend.empty_cache.assert_not_called()
                # Pressure fences queued work before any cached tensor release.
                backend.memory_info.return_value = (512, 2**30)
                events = []
                backend.synchronize.side_effect = lambda: events.append('fence')
                original_release = residency._release
                def release(index):
                    events.append('release')
                    return original_release(index)
                with patch.object(residency, '_release', side_effect=release):
                    specs[1][0](x)
                self.assertEqual(events[0], 'fence')
                self.assertGreater(events.index('release'), events.index('fence'))
                self.assertEqual(residency.retained, {})
            self.assertTrue(all(p.is_meta for module, *_ in specs for p in module.parameters()))

    @torch.no_grad()
    def test_preloaded_progress_and_exit_still_wait_for_completion(self):
        for progress_enabled in (False, True):
            with self.subTest(progress=progress_enabled), tempfile.TemporaryDirectory() as folder:
                specs, _ = self.fixture(folder)
                backend = self.backend()
                progress = Mock() if progress_enabled else None
                with LayerResidency(specs, {}, backend, progress=progress, resident_bytes=60,
                                    working_reserve_bytes=1024, preload=True) as residency:
                    backend.synchronize.reset_mock()
                    specs[0][0](torch.ones(1, 4))
                    self.assertEqual(residency.deferred_cached_forwards, int(not progress_enabled))
                    if progress_enabled:
                        backend.synchronize.assert_called_once()
                        progress.assert_called_once_with(0)
                    else:
                        backend.synchronize.assert_not_called()
                self.assertEqual(backend.synchronize.call_count, 2 if progress_enabled else 1)
                self.assertTrue(all(p.is_meta for module, *_ in specs for p in module.parameters()))

    @torch.no_grad()
    def test_preloaded_failed_forward_fences_before_release(self):
        with tempfile.TemporaryDirectory() as folder:
            specs, _ = self.fixture(folder)
            backend = self.backend()
            residency = LayerResidency(specs, {}, backend, resident_bytes=60,
                                       working_reserve_bytes=1024, preload=True)
            with self.assertRaisesRegex(RuntimeError, 'cached failure'):
                with residency:
                    specs[0][0](torch.ones(1, 4))
                    backend.synchronize.reset_mock()
                    def fail(value):
                        raise RuntimeError('cached failure')
                    specs[0][0].forward = fail
                    original_release = residency._release
                    def release(index):
                        backend.synchronize.assert_called()
                        return original_release(index)
                    with patch.object(residency, '_release', side_effect=release):
                        specs[0][0](torch.ones(1, 4))
            self.assertEqual(residency.deferred_cached_forwards, 1)
            self.assertEqual(residency.retained, {})
            self.assertTrue(all(p.is_meta for module, *_ in specs for p in module.parameters()))

    @torch.no_grad()
    def test_forward_failure_and_context_exit_release_retained_and_active_weights(self):
        for active_failure in (True, False):
            with self.subTest(active_failure=active_failure), tempfile.TemporaryDirectory() as folder:
                specs, _ = self.fixture(folder)
                backend = self.backend()
                residency = LayerResidency(specs, {}, backend, resident_bytes=120, working_reserve_bytes=1024)
                with self.assertRaisesRegex(RuntimeError, 'fixture failure'):
                    with residency:
                        specs[0][0](torch.ones(1, 4))
                        if active_failure:
                            specs[1][0].forward = Mock(side_effect=RuntimeError('fixture failure'))
                            specs[1][0](torch.ones(1, 4))
                        raise RuntimeError('fixture failure')
                self.assertEqual(residency.retained_bytes, 0)
                self.assertIsNone(residency.active)
                for module, *_ in specs:
                    self.assertTrue(all(p.is_meta for p in module.parameters()))
                    self.assertFalse(module._forward_hooks)
                    self.assertFalse(module._forward_pre_hooks)

    @torch.no_grad()
    def test_partial_load_failure_releases_previously_retained_layers(self):
        from freevideo_engine.backends import mps_weights
        with tempfile.TemporaryDirectory() as folder:
            specs, _ = self.fixture(folder)
            original = mps_weights._bind
            def bind(module, name, value):
                if module is specs[1][0] and name == 'weight' and not value.is_meta:
                    raise MemoryError('fixture upload')
                return original(module, name, value)
            residency = LayerResidency(specs, {}, self.backend(), resident_bytes=120, working_reserve_bytes=1024)
            with self.assertRaisesRegex(MemoryError, 'fixture upload'), patch.object(mps_weights, '_bind', bind):
                with residency:
                    specs[0][0](torch.ones(1, 4))
                    specs[1][0](torch.ones(1, 4))
            self.assertEqual(residency.retained, {})
            self.assertEqual(residency.retained_bytes, 0)
            self.assertTrue(all(p.is_meta for module, *_ in specs for p in module.parameters()))

    def test_invalid_retention_limits_fail_before_hooks(self):
        for limit, reserve in ((True, 1), (-1, 1), (1.5, 1), (1, 0), (1, True), (0, -1)):
            with self.subTest(limit=limit, reserve=reserve), self.assertRaises(ValueError):
                LayerResidency([], {}, self.backend(), resident_bytes=limit, working_reserve_bytes=reserve)

    @torch.no_grad()
    def test_zero_budget_keeps_original_loading_and_never_queries_headroom(self):
        with tempfile.TemporaryDirectory() as folder:
            specs, _ = self.fixture(folder)
            backend = self.backend()
            backend.memory_info.side_effect = AssertionError('No new policy on the original path')
            with LayerResidency(specs, {}, backend) as residency:
                for _ in range(2):
                    for module, *_ in specs:
                        module(torch.ones(1, 4))
                        self.assertTrue(all(p.is_meta for p in module.parameters()))
                self.assertEqual(residency.loads, 6)
                self.assertNotIn('resident_limit_bytes', residency.stats())


if __name__ == '__main__':
    unittest.main()
