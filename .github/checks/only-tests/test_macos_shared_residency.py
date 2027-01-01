"""Cross-pass ownership with real checkpoint I/O and miniature CPU/MPS layers.

The samplers/upscaler are controlled fixtures. These checks do not establish
full H3 capacity, video quality or large-memory Mac throughput.
"""
from contextlib import contextmanager
import inspect
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import torch
from safetensors.torch import save_file

from freevideo_engine.backends.mps_weights import LayerResidency
from freevideo_engine.macos_runtime import Engine

# The request's passes: 8 first-pass steps, then the default second pass
# (3 independent refinement steps since the quality levels; it was 2 before).
BASE = 8
REFINE = inspect.signature(Engine.generate).parameters['refine_steps'].default


class SharedSamplingTests(unittest.TestCase):
    def fixture(self, folder, *, device='cpu', count=3, retained=None, dtype=torch.bfloat16):
        engine = Engine.__new__(Engine)
        engine.closed, engine.budget_ceiling_bytes = False, None
        engine.steps, engine.task, engine.canvas = 8, 't2va', None
        engine.base = Path(folder)
        engine.plan_compute, engine.block_policy = False, None
        engine._ff_originals, engine._block_originals = [], []
        engine.model = torch.nn.Module()
        engine.model.context_embedder = torch.nn.Identity()
        engine.model.token_refiner = torch.nn.Identity()
        engine.model.transformer_blocks = torch.nn.ModuleList()
        engine.specs, engine.linears = [], {}
        for index in range(count):
            weight = (torch.eye(4) + torch.ones(4, 4) * (index + 1) / 8192).to(dtype)
            bias = torch.full((4,), index / 8192, dtype=dtype)
            path = Path(folder) / ('layer-%d.safetensors' % index)
            save_file(dict(weight=weight, bias=bias), path)
            layer = torch.nn.Linear(4, 4, device='meta', dtype=dtype).eval().requires_grad_(False)
            engine.model.transformer_blocks.append(layer)
            engine.specs.append((layer, path, '', ()))
        if device == 'mps':
            from freevideo_engine.backends import get_backend
            backend = get_backend('mps')
            engine.policy = backend.configure_budget(2 * 2**30, reserve_bytes=2 * 2**30)
        else:
            backend = SimpleNamespace(device='cpu', synchronize=Mock(), empty_cache=Mock(),
                memory_info=Mock(return_value=(2**30, 2**30)), memory_stats=Mock(return_value={}))
            engine.policy = dict(effective_allocator_limit_bytes=2 * 2**30)
        engine.offloaders = []
        def make(specs, **options):
            residency = LayerResidency(specs, backend=backend, **options)
            engine.offloaders.append(residency)
            return residency
        backend.make_offloader = make
        engine.backend = backend
        engine.weight_decoder, engine.weight_decoder_name = None, 'cpu'
        engine.linear_compute = 'bf16'
        engine.layer_bytes = 20 * torch.empty((), dtype=dtype).element_size()
        engine.resident_bytes = (count if retained is None else retained) * engine.layer_bytes
        engine.reserve_bytes = 1 << 20
        engine.allocator_limits = [engine.policy['effective_allocator_limit_bytes']]
        engine.attention = SimpleNamespace(backend_calls={'mps': 0}, stats={})
        engine.cursor = Mock()
        engine.load_seconds = 0
        engine.linear_policy, engine.hybrid_policy, engine.kernels, engine.kernel_stats = {}, {}, {}, {}
        engine.residency = None
        return engine

    @contextmanager
    def samplers(self, engine, *, boundary=None, fail_phase=None):
        device = engine.backend.device
        dtype = engine.specs[0][0].weight.dtype
        def sample(model, prompt, tags, frames, steps, seed, requested_device,
                   *, step_seconds, initial_latents=None, refine_steps=None, refine_schedule=None):
            self.assertEqual(requested_device, device)
            refining = initial_latents is not None
            x = (initial_latents[0].to(device) if refining else
                 torch.arange(4, device=device).reshape(1, 4).to(dtype) / 8)
            audio = initial_latents[1].to(device) if refining else x.clone()
            for step in range(refine_steps if refining else steps):
                for index, layer in enumerate(model.transformer_blocks):
                    x = layer(x)
                    if refining and step == 0 and index == 0 and fail_phase is not None:
                        raise fail_phase
                engine.backend.synchronize()
                step_seconds.append(.001)
            return x, audio
        def lift(video, *args, **kwargs):
            if boundary is not None:
                boundary()
            return video.clone(), {'fixture': True}
        import contextlib
        with patch('freevideo_engine.refine_schedule.modulation', side_effect=lambda *a: contextlib.nullcontext(None)), \
                patch('freevideo_engine.macos_runtime.load_conditioning', return_value=(
                torch.ones(1, 4, device=device, dtype=dtype), torch.ones(1, dtype=torch.long), None)), \
                patch('src.inference.render.generate_latents', sample), \
                patch('freevideo_engine.refine.generate_latents', sample), \
                patch('freevideo_engine.macos_runtime.upscale_latents', lift), \
                patch('freevideo_engine.system.system_memory', return_value={'available_bytes': 8 * 2**30}):
            yield

    def run_request(self, engine, **options):
        # A small canvas samples two passes only as the staged (preview, upscale) flow.
        options.setdefault('staged', True)
        return engine.generate('fixture', 73, width=512, height=512, frames=39, **options)

    def assert_released(self, engine):
        self.assertIsNone(getattr(engine, '_shared_residency', None))
        self.assertFalse(getattr(engine, '_reuse_sampling_weights', False))
        self.assertIsNone(engine.residency)
        for module, *_ in engine.specs:
            self.assertTrue(all(value.is_meta for value in module.parameters()))
            self.assertFalse(module._forward_hooks)
            self.assertFalse(module._forward_pre_hooks)
        self.assertFalse(hasattr(engine.model, '_freevideo_refined_text'))
        for residency in engine.offloaders:
            self.assertFalse(residency.handles)
            self.assertEqual(residency.retained_bytes, 0)
            self.assertIsNone(residency.active)
            self.assertIsNone(residency._prefetcher)
            self.assertIsNone(residency._readers)

    def compare(self, device, count=50):
        for dtype in (torch.float32, torch.bfloat16):
            with self.subTest(device=device, dtype=dtype), tempfile.TemporaryDirectory() as folder:
                engine = self.fixture(folder, device=device, count=count, dtype=dtype)
                with self.samplers(engine):
                    baseline = self.run_request(engine)
                self.assert_released(engine)
                def retained():
                    self.assertEqual(len(engine._shared_residency.retained), count)
                    self.assertTrue(all(not p.is_meta for p in engine.model.transformer_blocks.parameters()))
                # Consecutive requests must create fresh ownership without nesting hooks.
                for _ in range(2):
                    with self.samplers(engine, boundary=retained):
                        result = self.run_request(engine, reuse_weights=True)
                    self.assert_released(engine)
                    self.assertTrue(torch.equal(result[0], baseline[0]))
                    self.assertTrue(torch.equal(result[1], baseline[1]))
                    first, second = result[2]['sampling_passes']
                    self.assertEqual(first['residency']['layer_loads'], count)
                    self.assertEqual(second['residency']['layer_loads'], 0)
                    self.assertEqual(second['residency']['retained_layer_hits'], REFINE * count)
                    shared = result[2]['shared_sampling_residency']
                    self.assertEqual(shared['layer_loads'], count)
                    # Every step after the first load is a hit: 7 first-pass steps and the second pass.
                    self.assertEqual(shared['retained_layer_hits'], (BASE - 1 + REFINE) * count)
                self.assertEqual(sum(row['residency']['layer_loads'] for row in baseline[2]['sampling_passes']),
                                 2 * count)
                self.assertNotIn('shared_sampling_residency', baseline[2])

    def test_full_retention_loads_fifty_layers_once_across_both_passes(self):
        self.compare('cpu')

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_native_shared_weights_preserve_outputs_and_cleanup(self):
        self.compare('mps')

    def test_partial_retention_preserves_streamed_layers_across_boundary(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = self.fixture(folder, retained=2)
            with self.samplers(engine):
                baseline = self.run_request(engine)
                result = self.run_request(engine, reuse_weights=True)
            self.assertTrue(torch.equal(result[0], baseline[0]))
            first, second = result[2]['sampling_passes']
            # Two layers stay loaded across the boundary; the third streams every step.
            self.assertEqual(first['residency']['layer_loads'], 2 + BASE)
            self.assertEqual(second['residency']['layer_loads'], REFINE)
            self.assertEqual(result[2]['shared_sampling_residency']['layer_loads'], 2 + BASE + REFINE)
            self.assert_released(engine)

    def test_shrinking_to_zero_reclaims_and_keeps_lifetime_counters(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = self.fixture(folder)
            with self.samplers(engine):
                baseline = self.run_request(engine)
            def shrink():
                engine.resident_bytes = 0
            with self.samplers(engine, boundary=shrink):
                result = self.run_request(engine, reuse_weights=True)
            self.assertTrue(torch.equal(result[0], baseline[0]))
            first, second = result[2]['sampling_passes']
            self.assertEqual(first['residency']['layer_loads'], 3)
            self.assertEqual(second['residency']['layer_loads'], 3 * REFINE)
            self.assertEqual(second['residency']['retained_layer_evictions'], 3)
            self.assertEqual(second['residency']['retained_layer_hits'], 0)
            self.assertEqual(result[2]['shared_sampling_residency']['layer_loads'], 3 + 3 * REFINE)
            self.assert_released(engine)

    def test_live_pressure_reclaims_even_without_changing_requested_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = self.fixture(folder)
            def pressure():
                engine.backend.memory_info.return_value = (512, 2**30)
            with self.samplers(engine, boundary=pressure):
                result = self.run_request(engine, reuse_weights=True)
            second = result[2]['sampling_passes'][1]['residency']
            self.assertEqual(second['layer_loads'], 3 * REFINE)
            self.assertEqual(second['retained_layer_evictions'], 3)
            self.assert_released(engine)

    def test_failure_and_cancellation_release_at_every_phase_boundary(self):
        for site in ('saved', 'upscale', 'refine'):
            for error in (RuntimeError('owned failure'), KeyboardInterrupt('owned cancellation')):
                with self.subTest(site=site, error=type(error).__name__), tempfile.TemporaryDirectory() as folder:
                    engine = self.fixture(folder)
                    def fail(*args):
                        raise error
                    with self.samplers(engine, boundary=fail if site == 'upscale' else None,
                            fail_phase=error if site == 'refine' else None), self.assertRaises(type(error)):
                        self.run_request(engine, reuse_weights=True,
                                         first_pass_saved=fail if site == 'saved' else None)
                    self.assert_released(engine)
                    with self.samplers(engine):
                        self.run_request(engine, reuse_weights=True)
                    self.assert_released(engine)

    def test_zero_retention_does_not_change_arithmetic_or_load_count(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = self.fixture(folder, retained=0)
            with self.samplers(engine):
                baseline = self.run_request(engine)
                result = self.run_request(engine, reuse_weights=True)
            self.assertTrue(torch.equal(result[0], baseline[0]))
            self.assertEqual(result[2]['shared_sampling_residency']['layer_loads'], 3 * (BASE + REFINE))
            self.assert_released(engine)

    def test_prefetch_pool_spans_passes_and_closes_at_request_end(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = self.fixture(folder, retained=1)
            engine.kernels = {'delta_rule': True}
            engine.backend.memory_info.return_value = (8 * 2**30, 8 * 2**30)
            def retained():
                self.assertIsNotNone(engine._shared_residency._prefetcher)
            with self.samplers(engine, boundary=retained):
                result = self.run_request(engine, reuse_weights=True)
            first, second = result[2]['sampling_passes']
            # Two streamed layers per step; only the very first read is not prefetched.
            self.assertEqual(first['residency']['prefetch']['hits'], 2 * BASE + 1)
            self.assertEqual(second['residency']['prefetch']['hits'], 2 * REFINE)
            self.assertEqual(result[2]['shared_sampling_residency']['prefetch']['hits'], 2 * (BASE + REFINE) + 1)
            self.assert_released(engine)

    def test_overlapping_generate_is_rejected_for_both_option_values(self):
        for nested_reuse in (False, True):
            with self.subTest(reuse=nested_reuse), tempfile.TemporaryDirectory() as folder:
                engine = self.fixture(folder)
                def nested():
                    self.run_request(engine, reuse_weights=nested_reuse)
                with self.samplers(engine, boundary=nested), self.assertRaisesRegex(RuntimeError, 'overlap'):
                    self.run_request(engine, reuse_weights=True)
                self.assert_released(engine)

    def test_non_boolean_option_fails_before_sampling(self):
        engine = Engine.__new__(Engine)
        for value in (1, None, 'auto'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'explicitly'):
                self.run_request(engine, reuse_weights=value)

    def test_physical_guard_precedes_retained_weight_hooks_in_second_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = self.fixture(folder)
            before = {}
            def pressure():
                before.update(engine._shared_residency.stats())
                memory.return_value = {'available_bytes': 512 << 20}
            with self.samplers(engine, boundary=pressure), \
                    patch('freevideo_engine.system.system_memory',
                          return_value={'available_bytes': 8 * 2**30}) as memory, \
                    self.assertRaisesRegex(MemoryError, 'physical RAM emergency floor'):
                self.run_request(engine, reuse_weights=True)
            self.assertEqual(engine._shared_residency_final['retained_layer_hits'], before['retained_layer_hits'])
            self.assert_released(engine)

    def test_close_retains_ownership_when_cleanup_fails_and_can_retry(self):
        engine = Engine.__new__(Engine)
        shared = Mock()
        shared.stats.return_value = {'layer_loads': 50}
        shared.close.side_effect = [RuntimeError('fence failure'), None]
        engine._shared_residency = shared
        with self.assertRaisesRegex(RuntimeError, 'fence failure'):
            engine._release_shared_weights()
        self.assertIs(engine._shared_residency, shared)
        engine._release_shared_weights()
        self.assertIsNone(engine._shared_residency)
        self.assertEqual(shared.close.call_count, 2)

    def test_changed_checkpoint_context_is_rejected_and_cleaned(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = self.fixture(folder)
            def change():
                module, path, prefix, exclude = engine.specs[-1]
                engine.specs[-1] = (module, path.with_name('different.safetensors'), prefix, exclude)
            with self.samplers(engine, boundary=change), self.assertRaisesRegex(RuntimeError, 'same model'):
                self.run_request(engine, reuse_weights=True)
            self.assert_released(engine)

    def test_single_pass_shared_context_releases_before_return(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = self.fixture(folder)
            with self.samplers(engine):
                result = self.run_request(engine, two_pass=False, reuse_weights=True)
            self.assertEqual(result[2]['shared_sampling_residency']['layer_loads'], 3)
            self.assert_released(engine)


class ResizeResidencyTests(unittest.TestCase):
    @torch.no_grad()
    def test_boundary_resize_fences_before_eviction_and_can_grow_again(self):
        fixture = SharedSamplingTests()
        with tempfile.TemporaryDirectory() as folder:
            engine = fixture.fixture(folder)
            with LayerResidency(engine.specs, {}, engine.backend,
                    resident_bytes=engine.resident_bytes, working_reserve_bytes=1024,
                    synchronize_layers=False) as residency:
                x = torch.ones(1, 4, dtype=torch.bfloat16)
                for module, *_ in engine.specs:
                    module(x)
                events = []
                engine.backend.synchronize.side_effect = lambda: events.append('fence')
                release = residency._release
                def release_recorded(index):
                    events.append('release')
                    return release(index)
                with patch.object(residency, '_release', release_recorded):
                    residency.reconfigure(resident_bytes=engine.layer_bytes, working_reserve_bytes=2048)
                self.assertEqual(events, ['fence', 'release', 'release'])
                self.assertEqual(residency.retained_bytes, engine.layer_bytes)
                residency.reconfigure(resident_bytes=engine.resident_bytes, working_reserve_bytes=1024)
                for module, *_ in engine.specs:
                    module(x)
                self.assertEqual(residency.loads, 5)
                self.assertEqual(residency.retained_bytes, engine.resident_bytes)

    def test_invalid_resize_and_active_forward_do_not_mutate_limits(self):
        backend = SimpleNamespace()
        residency = LayerResidency([], {}, backend, resident_bytes=10, working_reserve_bytes=20)
        for limit, reserve in ((True, 1), (-1, 1), (1.5, 1), (1, 0), (1, True), (0, -1)):
            with self.subTest(limit=limit, reserve=reserve), self.assertRaises(ValueError):
                residency.reconfigure(resident_bytes=limit, working_reserve_bytes=reserve)
            self.assertEqual((residency.resident_limit, residency.working_reserve), (10, 20))
        residency.active = 0
        with self.assertRaisesRegex(RuntimeError, 'during a layer forward'):
            residency.reconfigure(resident_bytes=0, working_reserve_bytes=0)
        self.assertEqual((residency.resident_limit, residency.working_reserve), (10, 20))


if __name__ == '__main__':
    unittest.main()
