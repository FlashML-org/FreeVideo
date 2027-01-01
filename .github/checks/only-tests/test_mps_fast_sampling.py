"""CPU checks of the native Mac fast-sampling paths: window plan, inverse, partitions."""
import builtins
import importlib.util
import types
import unittest
from unittest.mock import patch

import torch

from freevideo_engine import macos_compute
from freevideo_engine.backends import mps_delta
from freevideo_engine.backends.mps_mlx_attention import plan_ranges

GiB = 2**30


def rows(ranges):
    return torch.cat([torch.arange(a, b) for a, b in ranges]) if ranges else torch.empty(0, dtype=torch.long)


class WindowPlanTests(unittest.TestCase):
    def test_ranges_reproduce_the_decomposed_plan_exactly(self):
        from freevideo_engine.paths import add_vdn
        try:
            add_vdn()
            from src.models.softmax_attention.decomposed import _Plan
            from src.models.softmax_attention.window import window_bounds
        except (ImportError, RuntimeError) as error:
            self.skipTest('VDN source unavailable: ' + str(error))
        for frames, per_frame, text, tail in ((72, 252, 831, 0), (18, 300, 500, 40), (5, 100, 77, 0)):
            for radius, chunk in ((1, 5), (4, 0), (40, 0)):
                for anchor in ('none', 'columns', 'rows', 'both'):
                    with self.subTest(frames=frames, radius=radius, chunk=chunk, anchor=anchor):
                        layout = types.SimpleNamespace(seq_len=text + frames * per_frame + tail,
                            num_frames=frames, tokens_per_frame=per_frame, video_start=text,
                            video_end=text + frames * per_frame)
                        bounds = window_bounds(frames, radius, chunk)
                        plan = _Plan(layout, bounds, anchor, 'cpu')
                        dense, windows = plan_ranges(layout, bounds, anchor)
                        self.assertTrue(torch.equal(rows(dense), plan.dense_q))
                        if windows:
                            self.assertTrue(torch.equal(torch.cat([rows([q]) for q, _ in windows]), plan.win_q))
                            self.assertTrue(torch.equal(torch.cat([rows(list(k)) for _, k in windows]), plan.kv_gather))

    def test_incomplete_coverage_is_refused(self):
        # Frames span 100..500 but the video range claims 100..600: rows 500..600 belong to nothing.
        layout = types.SimpleNamespace(seq_len=1000, num_frames=4, tokens_per_frame=100, video_start=100, video_end=600)
        with self.assertRaisesRegex(ValueError, 'covers'):
            plan_ranges(layout, [(0, 0)] * 4, 'none')


class NewtonInverseTests(unittest.TestCase):
    def test_chunks_share_one_bound_and_match_the_exact_inverse(self):
        A = torch.eye(8).expand(7, 8, 8).clone() * torch.tensor([.1, 1., 3., 8., 20., 50., 100.])[:, None, None]
        with patch.object(mps_delta, '_inverse_spd', wraps=mps_delta._inverse_spd) as inverse:
            got = mps_delta.inverse_spd(A, chunk=2)
        self.assertEqual(len(inverse.call_args_list), 4)
        # One bound for every chunk: the largest min(trace, Frobenius norm), here
        # 100 * sqrt(8) for 100 I rather than its trace 800.
        bound = float(torch.minimum(torch.diagonal(A, dim1=-2, dim2=-1).sum(-1), A.square().sum((-2, -1)).sqrt()).max())
        self.assertAlmostEqual(bound, 800 ** .5 * 10, places=3)
        self.assertEqual([call.args[1] for call in inverse.call_args_list], [bound] * 4)
        torch.testing.assert_close(got, torch.linalg.inv(A + torch.eye(8)), rtol=1e-5, atol=1e-7)

    def test_nonfinite_residual_from_any_chunk_is_rejected(self):
        original = mps_delta._inverse_spd
        count = 0
        def corrupt_second(*args, **kwargs):
            nonlocal count
            count += 1
            result, residual = original(*args, **kwargs)
            return result, torch.full_like(residual, float('nan')) if count == 2 else residual
        with patch.object(mps_delta, '_inverse_spd', side_effect=corrupt_second):
            with self.assertRaisesRegex(FloatingPointError, 'converge'):
                mps_delta.inverse_spd(torch.eye(4).expand(5, 4, 4), chunk=2)

    def test_matches_the_exact_inverse_for_correlated_normalized_keys(self):
        torch.manual_seed(0)
        for tokens in (252, 1008):
            base, mix = torch.randn(6, 3, 4, 32), torch.randn(6, 3, tokens, 4)
            keys = torch.nn.functional.normalize(mix @ base + .3 * torch.randn(6, 3, tokens, 32), dim=-1)
            beta = torch.sigmoid(torch.randn(6, 3, tokens))
            A = (keys * beta.unsqueeze(-1)).transpose(-1, -2) @ keys
            A = .5 * (A + A.transpose(-1, -2))
            exact = torch.linalg.inv(A + torch.eye(32))
            got = mps_delta.inverse_spd(A)
            self.assertLess(float((got - exact).norm() / exact.norm()), 1e-5)

    def test_iteration_bound_grows_with_the_trace_and_divergence_is_refused(self):
        self.assertLess(mps_delta.iterations_for(10), mps_delta.iterations_for(1000))
        with self.assertRaises(FloatingPointError):
            mps_delta.inverse_spd(torch.full((1, 4, 4), float('nan')))

    def test_unconverged_inverse_uses_the_exact_factor(self):
        import types
        calls = []
        def exact(owner, alpha, A, B):
            calls.append(owner)
            return 'transition', 'injection'
        module = types.ModuleType('src.models.linear_attention.delta_rule')
        module.VdnDelta = types.SimpleNamespace(factor_apply=exact)
        owner = object()
        stats = {}
        with patch.dict('sys.modules', {'src.models.linear_attention.delta_rule': module}), \
                patch.object(mps_delta, 'SMALL_BATCH', 0), \
                patch.object(mps_delta, 'inverse_spd', side_effect=FloatingPointError('no')):
            result = mps_delta.factor_apply(owner, torch.ones(1, 2), torch.zeros(1, 2, 2), torch.zeros(1, 2, 2), stats=stats)
        self.assertEqual(result, ('transition', 'injection'))
        self.assertEqual(calls, [owner])
        self.assertEqual(stats, {'cholesky_residual_calls': 1})

    def test_factor_apply_keeps_the_delta_rule_contract(self):
        import types
        module = types.ModuleType('src.models.linear_attention.delta_rule')
        module.VdnDelta = types.SimpleNamespace(factor_apply=lambda *args: self.fail('Unexpected exact factor'))
        self._delta_module = patch.dict('sys.modules', {'src.models.linear_attention.delta_rule': module})
        self._delta_module.start()
        self.addCleanup(self._delta_module.stop)
        A = torch.eye(8).expand(2, 8, 8) * 3
        B = torch.ones(2, 8, 8)
        alpha = torch.full((2, 8), .5)
        stats = {}
        with patch.object(mps_delta, 'SMALL_BATCH', 0):
            transition, injection = mps_delta.factor_apply(None, alpha, A, B, stats=stats)
        self.assertTrue(torch.allclose(transition, torch.eye(8) * .5 / 4, atol=1e-6))
        self.assertTrue(torch.allclose(injection, B / 4, atol=1e-6))
        self.assertEqual(stats, {'newton_calls': 1})

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_native_inverse_spans_chunks_with_different_spectral_bounds(self):
        from freevideo_engine.backends import get_backend
        get_backend('mps').configure_budget(2 * GiB, reserve_bytes=2 * GiB)
        generator = torch.Generator(device='cpu').manual_seed(2026100407)
        with torch.no_grad():
            # Full first passes use 72 x 56 = 4032 matrices, unlike the short
            # request's 12 x 56 = 672. Cross multiple production-sized chunks,
            # with a short final chunk and different bounds in every chunk.
            keys = torch.nn.functional.normalize(
                torch.randn(2051, 16, 128, generator=generator), dim=-1)
            scales = torch.cat((torch.full((1024,), 4.), torch.full((1024,), 252.),
                                torch.full((3,), 1008.))) / 16.
            source = (keys.transpose(-1, -2) @ keys) * scales[:, None, None]
            del keys
            device_source = source.to('mps')
            with patch.object(mps_delta, '_inverse_spd', wraps=mps_delta._inverse_spd) as chunks:
                actual = mps_delta.inverse_spd(device_source).cpu()
            self.assertEqual([call.args[0].shape[0] for call in chunks.call_args_list], [1024, 1024, 3])
            self.assertEqual(len({call.args[1] for call in chunks.call_args_list}), 1)
            self.assertTrue(bool(actual.isfinite().all()))
            # Compare each returned chunk against an independent CPU FP32
            # inverse, so the numerical reference does not use the MPS kernel.
            eye = torch.eye(128)
            errors = []
            for begin, end in ((0, 1024), (1024, 2048), (2048, 2051)):
                matrix = source[begin:end] + eye
                expected = torch.linalg.inv(matrix)
                result = actual[begin:end]
                relative = float((result - expected).norm() / expected.norm())
                residual = float((matrix @ result - eye).abs().max())
                self.assertLess(relative, 2e-5)  # Existing native factor tolerance; no video-quality claim.
                self.assertLessEqual(residual, 1e-3)
                errors.append(dict(begin=begin, end=end, relative_rmse=relative, residual=residual))
            print(dict(operation='native_inverse_multiple_chunks', chunks=errors), flush=True)


class ComputePlanTests(unittest.TestCase):
    def test_actual_packed_rows_match_pinned_text_keyframe_and_reference_layouts(self):
        from freevideo_engine.geometry import geometry
        from diffusers.modular_pipelines.minimax_h3.before_denoise import (
            MiniMaxH3PrepareLayoutStep, MiniMaxH3Ref2VAPrepareLayoutStep)
        from diffusers.modular_pipelines.minimax_h3.modular_pipeline import (
            MINIMAX_H3_AUDIO_CHANNELS, MINIMAX_H3_AUDIO_TAG, MINIMAX_H3_VIDEO_TAG, audio_latent_num_frames)
        for frames, text_rows in ((39, 17), (243, 1500), (243, 4000)):
            canvas = geometry(512, 512, frames=frames)
            tags = torch.ones(text_rows, dtype=torch.long)
            common = (canvas['latent_frames'], 32, 32, audio_latent_num_frames(canvas['frames']),
                      (1, 2, 2), MINIMAX_H3_AUDIO_CHANNELS, MINIMAX_H3_AUDIO_TAG, MINIMAX_H3_VIDEO_TAG)
            for anchors in ((), ('first',), ('first', 'last')):
                layout = MiniMaxH3PrepareLayoutStep.build_packed_sequence(tags, *common, keyframe_anchors=anchors)
                rows = macos_compute.sequence_tokens(dict(canvas, reference_video_tokens=len(anchors) * 256), text_rows)
                self.assertEqual(rows['total'], layout[0].shape[0])
                self.assertEqual(rows['text'], text_rows)
            visual, audio = torch.zeros(1, 24, 2, 16, 16), torch.zeros(14, 32)
            refs = [types.SimpleNamespace(kind='video', has_audio=True)]
            layout = MiniMaxH3Ref2VAPrepareLayoutStep.build_ref2va_packed_sequence(tags, refs, [visual], [audio], *common)
            rows = macos_compute.sequence_tokens(dict(canvas, reference_video_tokens=128,
                                                      reference_audio_tokens=14), text_rows)
            self.assertEqual(rows['total'], layout[0].shape[0])

    def test_partitions_follow_tokens_and_unified_memory(self):
        first, full = 18975, 73407
        small = macos_compute.plan(10 * GiB, first)
        self.assertEqual(small['head_chunk'], 56)
        tight = macos_compute.plan(int(10.5 * GiB), full)
        self.assertIn(tight['head_chunk'], (4, 8))
        self.assertEqual(tight['retained_layers'], 0)
        large = macos_compute.plan(100 * GiB, full)
        self.assertEqual(large['head_chunk'], 56)
        self.assertEqual(large['retained_layers'], 50)
        # A 24 GiB Mac's first pass keeps headroom instead of filling it with layers.
        self.assertLessEqual(macos_compute.plan(13 * GiB, first)['retained_layers'], 4)
        self.assertEqual(macos_compute.plan(200 * GiB, first)['retained_layers'], 50)
        for budget in (6, 10, 16, 24, 48, 96):
            plan = macos_compute.plan(budget * GiB, full)
            self.assertLessEqual(plan['estimated_working_bytes'] + plan['resident_bytes'],
                                 max(budget * GiB, plan['estimated_working_bytes']))

    def test_invalid_inputs_are_refused(self):
        for budget, tokens in ((0, 10), (GiB, 0), (1.5, 10)):
            with self.assertRaises(ValueError):
                macos_compute.plan(budget, tokens)

    def test_large_admitted_budgets_expand_groups_and_weight_residency(self):
        # These are effective allocator budgets, not claims about the amount
        # available on a physical Mac of the same marketed memory size.
        for rows in (18975, 73407):
            previous_heads = previous_retained = 0
            for budget in (24, 48, 96, 192):
                value = macos_compute.plan(budget * GiB, rows)
                self.assertTrue(value['fits'])
                self.assertGreaterEqual(value['head_chunk'], previous_heads)
                self.assertGreaterEqual(value['retained_layers'], previous_retained)
                self.assertLessEqual(value['head_chunk'], macos_compute.HEADS)
                self.assertLessEqual(value['retained_layers'], 50)
                accounted = (value['estimated_working_bytes'] + value['resident_bytes']
                    + macos_compute.LAYER_BYTES + macos_compute.PREFETCH_BYTES
                    + GiB + macos_compute.RETENTION_HEADROOM)
                self.assertLessEqual(accounted, budget * GiB)
                previous_heads, previous_retained = value['head_chunk'], value['retained_layers']
            self.assertEqual((previous_heads, previous_retained), (56, 50))

    def test_large_machine_still_honors_small_live_or_manual_allowances(self):
        from freevideo_engine.backends.mps import allocator_ceiling
        for available, manual, expected in ((128, 12, 12), (8, None, 6), (128, None, 126)):
            admitted = allocator_ceiling(254 * GiB, 192 * GiB, 256 * GiB,
                available * GiB, 0, 2 * GiB, explicit=manual * GiB if manual else None)
            self.assertEqual(admitted['allocator_limit_bytes'], expected * GiB)
            actual = macos_compute.plan(admitted['allocator_limit_bytes'], 73407)
            self.assertEqual(actual, macos_compute.plan(expected * GiB, 73407))


class StageComputeTests(unittest.TestCase):
    def test_explicit_reference_partitions_and_torch_fallback(self):
        from freevideo_engine import macos_stages
        resource = dict(allocator_capacity_bytes=20 * GiB, reserve_bytes=2 * GiB)
        canvas = dict(width=672, height=384, frames=243)
        self.assertEqual(macos_stages.stage_compute(dict(resource, compute_plan=False), canvas), {})
        real_import = builtins.__import__
        def no_mlx(name, *args, **kwargs):
            if name.startswith('mlx'):
                raise ImportError('mlx is absent')
            return real_import(name, *args, **kwargs)
        with patch('freevideo_engine.system.system_memory', return_value=dict(available_bytes=16 * GiB)), \
                patch('builtins.__import__', side_effect=no_mlx):
            result = macos_stages.stage_compute(resource, canvas)
        self.assertEqual(result['attention_impl'], 'torch')
        self.assertTrue(result['fast_kernels'])
        self.assertEqual(result['budget_bytes'], 14 * GiB)


if __name__ == '__main__':
    unittest.main()
