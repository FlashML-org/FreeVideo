import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import torch

from freevideo_engine.backends.mps_linear import install
from freevideo_engine.macos_vdn import prepare


class MPSProjectionTests(unittest.TestCase):
    def compare_frame_mean(self, device):
        from freevideo_engine.backends.mps_linear import frame_mean
        for dtype in (torch.float32, torch.bfloat16):
            torch.manual_seed(171)
            # More than 32 MiB in FP32: ensure multiple batches and a tail.
            frames, tokens, channels = 9, 513, 2048
            value = torch.randn(frames * tokens, channels).to(device=device, dtype=dtype)
            with torch.no_grad():
                expected = value.view(frames, tokens, channels).mean(1, dtype=torch.float32)
                with patch.object(torch, 'mean', wraps=torch.mean) as mean:
                    actual = frame_mean(value, frames, tokens)
                self.assertGreater(len(mean.call_args_list), 1)
                self.assertEqual(sum(c.args[0].shape[0] for c in mean.call_args_list), frames)
                for call in mean.call_args_list:
                    self.assertEqual(call.args[0].shape[1:], (tokens, channels))
                    self.assertLessEqual(call.args[0].numel() * 4, 32 * 2**20)
                    self.assertEqual(call.kwargs, dict(dim=1, dtype=torch.float32))
                error = (actual - expected).abs().max().item()
                print(dict(operation='frame_mean', device=device, dtype=str(dtype),
                           max_abs=error, equal=torch.equal(actual, expected)), flush=True)
                torch.testing.assert_close(actual, expected, rtol=2e-5, atol=2e-6)

    def test_frame_mean_cpu(self):
        self.compare_frame_mean('cpu')

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_frame_mean_mps(self):
        import gc
        from freevideo_engine.backends import get_backend
        # This comparison also executes the original unbounded FP32 reduction;
        # its MPS reduction workspace exceeded the 1 GiB component-test cap.
        gc.collect()
        backend = get_backend('mps')
        backend.empty_cache()
        backend.configure_budget(2 * 2**30, reserve_bytes=2 * 2**30)
        self.compare_frame_mean('mps')

    def compare_projection(self, device):
        from freevideo_engine.backends.mps_attention import project_rows
        for dtype in (torch.float32, torch.bfloat16):
            for channels in (48, 64, 80):
                torch.manual_seed(155)
                layer = torch.nn.Linear(64, channels).to(device=device, dtype=dtype).eval()
                value = torch.randn(45, 64).to(device=device, dtype=dtype)
                original = value.clone()
                with torch.no_grad():
                    expected = layer(value)
                    with patch.object(layer, 'forward', wraps=layer.forward) as call:
                        actual = project_rows(value, layer, chunk=13, dtype=dtype, reuse=True)
                    self.assertEqual([c.args[0].shape[0] for c in call.call_args_list], [13, 13, 13, 6])
                    self.assertEqual(actual.data_ptr() == value.data_ptr(), channels <= 64)
                    if channels > 64:
                        self.assertTrue(torch.equal(value, original))
                    elif channels < 64:
                        self.assertTrue(torch.equal(value[:, channels:], original[:, channels:]))
                        self.assertEqual(actual.stride(), value.stride())
                    error = (actual.float() - expected.float()).abs().max().item()
                    print(dict(operation='row_projection', device=device, dtype=str(dtype),
                               channels=channels, equal=torch.equal(actual, expected), max_abs=error), flush=True)
                    torch.testing.assert_close(actual, expected, rtol=.008 if dtype == torch.bfloat16 else 2e-5,
                                               atol=.008 if dtype == torch.bfloat16 else 2e-6)
                    # Casting requires separate output; consuming FP32 storage
                    # must not silently change its dtype or overwrite its values.
                    mixed = original.float()
                    copy = mixed.clone()
                    converted = project_rows(mixed, layer, chunk=13, dtype=dtype)
                    self.assertEqual(converted.dtype, dtype)
                    self.assertTrue(torch.equal(mixed, copy))

    def test_projection_cpu(self):
        self.compare_projection('cpu')

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_projection_mps(self):
        import gc
        from freevideo_engine.backends import get_backend
        # The cases before it leave their reduction workspace behind in this process (test_frame_mean_mps).
        gc.collect()
        backend = get_backend('mps')
        backend.empty_cache()
        print(dict(operation='row_projection', held_bytes=torch.mps.current_allocated_memory(), driver_bytes=torch.mps.driver_allocated_memory()), flush=True)
        backend.configure_budget(2 * 2**30, reserve_bytes=2 * 2**30)
        self.compare_projection('mps')

    def test_projection_guards(self):
        from freevideo_engine.backends.mps_attention import project_rows
        value, layer = torch.ones(2, 4), torch.nn.Linear(4, 4)
        with self.assertRaisesRegex(RuntimeError, 'without autograd'):
            project_rows(value, layer, chunk=1, dtype=torch.float32)
        with torch.no_grad():
            for chunk in (0, -1, True, 1.5):
                with self.assertRaises(ValueError):
                    project_rows(value, layer, chunk=chunk, dtype=torch.float32)


class MPSLinearTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = os.environ.get('FREEVIDEO_VDN_ROOT')
        if not source or not Path(source, 'src/models/linear_attention/branch.py').is_file():
            raise unittest.SkipTest('A clean pinned FREEVIDEO_VDN_ROOT is required')
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        overlay = str(prepare(source, cls.folder.name))
        sys.path.insert(0, overlay)
        cls.addClassCleanup(lambda: sys.path.remove(overlay))
        from src.models.linear_attention.branch import BidirectionalLinearBranch
        cls.branch_class = BidirectionalLinearBranch

    def test_delta_binding_is_local_idempotent_and_preserves_other_rules(self):
        from freevideo_engine.backends import mps_delta
        from src.models.linear_attention.delta_rule import VdnDelta, VdnScaledDelta, SanaDelta
        original = VdnDelta.factor_apply
        method = self.branch_class._delta_backend
        branch = self.branch_class(16, 2, 8, delta_rule='vdn_solve')
        untouched = self.branch_class(16, 2, 8, delta_rule='vdn_solve')
        stats = {}
        mps_delta.install(branch, stats=stats)
        bound = branch._delta_backend
        mps_delta.install(branch, stats=stats)
        self.assertEqual(branch._delta_backend, bound)
        self.assertIs(self.branch_class._delta_backend, method)
        self.assertIs(VdnDelta.factor_apply, original)
        self.assertIs(untouched._delta_backend('backend', 4).factor_apply.__func__, original)
        for name in ('backend', 'text_backend'):
            fast = branch._delta_backend(name, 4)
            self.assertEqual(fast._freevideo_cholesky.__func__, original)
            alpha, A, B = torch.ones(2, 8), torch.eye(8).expand(2, 8, 8), torch.ones(2, 8, 8)
            with torch.no_grad(), patch.object(mps_delta, 'inverse_spd', side_effect=AssertionError('CPU unchanged')):
                result = fast.factor_apply(alpha, A, B)
                expected = original(fast, alpha, A, B)
            self.assertTrue(all(torch.equal(a, b) for a, b in zip(result, expected)))
            self.assertIs(branch._delta_backend(name, 4), fast)
            self.assertIsNot(branch._delta_backend(name, 5), fast)
        self.assertEqual(stats, {'reference_calls': 2})
        for rule, cls in (('vdn_scaled', VdnScaledDelta), ('sana_scaled', SanaDelta)):
            branch.delta_rule = rule
            backend = branch._delta_backend('backend', 4)
            self.assertIs(type(backend), cls)
            self.assertFalse(hasattr(backend, '_freevideo_cholesky'))
            self.assertIs(backend.factor_apply.__func__, cls.factor_apply)

    def test_feature_binding_keeps_original_call_contract_on_reference_inputs(self):
        from freevideo_engine.backends import mps_features
        original = self.branch_class._feature_one
        branch = self.branch_class(16, 2, 8, delta_rule='vdn_solve')
        untouched = self.branch_class(16, 2, 8, delta_rule='vdn_solve')
        stats = {}
        mps_features.install(branch, stats=stats)
        bound = branch._feature_one
        mps_features.install(branch, stats=stats)
        self.assertEqual(branch._feature_one, bound)
        self.assertIs(self.branch_class._feature_one, original)
        self.assertIs(untouched._feature_one.__func__, original)
        value = torch.randn(4, 2, 8)
        with patch.object(branch, '_freevideo_eager_feature_one', return_value=value) as reference:
            result = branch._feature_one(value, 'k', 2, (1, 2), use_conv=False,
                                         inference=True, fhsd='layout', heads=slice(0, 2))
        reference.assert_called_once_with(value, 'k', 2, (1, 2), use_conv=False,
                                          inference=True, fhsd='layout', heads=slice(0, 2))
        self.assertIs(result, value)
        self.assertEqual(stats, {'reference_calls': 1})

    def test_qk_selector_does_not_replace_reference_function(self):
        from freevideo_engine.backends import mps_attention, mps_qk
        original = mps_attention.prepare_qk
        value = torch.randn(5, 2, 8)
        norm = torch.nn.RMSNorm(8)
        stats = {}
        with torch.no_grad():
            actual = mps_qk.prepare_qk(value, norm, None, 2, stats=stats)
            expected = original(value, norm, None, 2)
        self.assertTrue(torch.equal(actual, expected))
        self.assertIs(mps_attention.prepare_qk, original)
        self.assertEqual(stats, {'reference_calls': 1})

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_instance_fast_kernels_execute_on_native_mps(self):
        from freevideo_engine.backends import get_backend, mps_attention, mps_delta, mps_features, mps_qk
        get_backend('mps').configure_budget(2 * 2**30, reserve_bytes=2 * 2**30)
        if not mps_features.available() or not mps_qk.available():
            self.skipTest('Native Metal BF16 shader compiler required')
        torch.manual_seed(158)
        stats = dict(qk={}, features={}, delta={})
        with torch.no_grad():
            # Real BF16 shader dispatch, including a strided head slice and RoPE.
            value = torch.randn(23, 4, 128, dtype=torch.bfloat16, device='mps')[:, 1:3]
            norm = torch.nn.RMSNorm(128).to(device='mps', dtype=torch.bfloat16)
            angles = torch.randn(23, 96, device='mps')
            rope = (angles.cos(), angles.sin())
            expected = mps_attention.prepare_qk(value, norm, rope, 7)
            actual = mps_qk.prepare_qk(value, norm, rope, 7, stats=stats['qk'])
            relative = (actual.float() - expected.float()).norm() / expected.float().norm()
            self.assertLess(float(relative), .008)  # Component check; no video-quality claim.
            branch = self.branch_class(16, 4, 128, delta_rule='vdn_solve', short_conv=('q', 'k', 'v'))
            branch.to(device='mps', dtype=torch.bfloat16).eval().requires_grad_(False)
            reference_feature = branch._feature_one
            mps_features.install(branch, stats=stats['features'])
            features = torch.randn(5 * 6, 2, 128, dtype=torch.bfloat16, device='mps')
            for projection in ('q', 'k', 'v'):
                expected = reference_feature(features, projection, 5, (2, 3), heads=slice(1, 3))
                actual = branch._feature_one(features, projection, 5, (2, 3), heads=slice(1, 3))
                relative = (actual.float() - expected.float()).norm() / expected.float().norm()
                self.assertLess(float(relative), .008)
            # Cross the small-batch threshold, preserving the original exact factor.
            mps_delta.install(branch, stats=stats['delta'])
            backend = branch._delta_backend('backend', 6)
            keys = torch.nn.functional.normalize(torch.randn(512, 8, 128, device='mps'), dim=-1)
            A = keys.transpose(-1, -2) @ keys
            B = torch.randn_like(A)
            alpha = torch.rand(512, 128, device='mps')
            expected = backend._freevideo_cholesky(alpha, A, B)
            actual = backend.factor_apply(alpha, A, B)
            for result, reference in zip(actual, expected):
                relative = (result - reference).norm() / reference.norm()
                self.assertLess(float(relative), 2e-5)
            backend.factor_apply(alpha[:1], A[:1], B[:1])
        self.assertEqual(stats['qk'], {'metal_calls': 1})
        self.assertEqual(stats['features'], {'metal_calls': 3})
        self.assertEqual(stats['delta'], {'newton_calls': 1, 'cholesky_small_batch_calls': 1})
        print(dict(operation='instance_native_kernels', calls=stats), flush=True)


    def compare(self, device, dtype, *, conv=('k', 'v'), anchors=False, text=True, bridge='alpha'):
        torch.manual_seed(123)
        frames, per_frame, heads, dim, hidden = 7, 6, 5, 16, 48
        branch = self.branch_class(hidden, heads, dim, short_conv=conv, bridge=bridge)
        branch = branch.to(device=device, dtype=dtype).eval().requires_grad_(False)
        xv = torch.randn(frames * per_frame, hidden).to(device=device, dtype=dtype)
        qkv = tuple(torch.randn(frames * per_frame, heads, dim).to(device=device, dtype=dtype)
                    for _ in range(3))
        kwargs = dict(frame_size=(2, 3), skip_ends=anchors)
        if text:
            kwargs.update(text_x=torch.randn(11, hidden).to(device=device, dtype=dtype),
                          text_qkv_raw=tuple(torch.randn(11, heads, dim).to(device=device, dtype=dtype)
                                             for _ in range(3)))
        bounds = [(max(0, f - 1), min(frames - 1, f + 1)) for f in range(frames)]
        with torch.no_grad(), patch.object(torch, 'compile', side_effect=AssertionError('No fused compiler')):
            expected = branch(xv, frames, per_frame, bounds, qkv, **kwargs).cpu()
            policy = install(branch, head_chunk=2, gate_chunk=13)
            actual = branch(xv, frames, per_frame, bounds, qkv, **kwargs).cpu()
            repeated = branch(xv, frames, per_frame, bounds, qkv, **kwargs).cpu()
        self.assertEqual(policy['branches'], 1)
        self.assertTrue(torch.isfinite(actual).all())
        self.assertTrue(torch.equal(actual, repeated))
        # Component tolerance only, not a full-video quality threshold. Splitting
        # independent batches can select different convolution/GEMM rounding.
        error = (actual.float() - expected.float()).square().mean().sqrt()
        relative = error / expected.float().square().mean().sqrt().clamp_min(1e-10)
        print(dict(device=device, dtype=str(dtype), conv=conv, anchors=anchors, text=text,
                   bridge=bridge, relative_rmse=relative.item(), equal=torch.equal(actual, expected)), flush=True)
        self.assertLess(relative.item(), .008 if dtype == torch.bfloat16 else 2e-5)
        if anchors:
            self.assertEqual(actual[:per_frame].count_nonzero(), 0)
            self.assertEqual(actual[-per_frame:].count_nonzero(), 0)

    def test_eager_reference_cpu(self):
        for dtype in (torch.float32, torch.bfloat16):
            for anchors, text, bridge, conv in ((False, True, 'alpha', ('k', 'v')),
                    (True, True, 'alpha', ('q', 'k', 'v')), (False, False, 'none', ())):
                with self.subTest(dtype=dtype, anchors=anchors, text=text):
                    self.compare('cpu', dtype, conv=conv, anchors=anchors, text=text, bridge=bridge)

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_eager_reference_mps(self):
        from freevideo_engine.backends import get_backend
        get_backend('mps').configure_budget(2**30, reserve_bytes=2 * 2**30)
        for dtype in (torch.float32, torch.bfloat16):
            for anchors, text, bridge, conv in ((False, True, 'alpha', ('k', 'v')),
                    (True, True, 'alpha', ('q', 'k', 'v')), (False, False, 'none', ())):
                with self.subTest(dtype=dtype, anchors=anchors, text=text):
                    self.compare('mps', dtype, conv=conv, anchors=anchors, text=text, bridge=bridge)

    def test_inference_guard_and_configuration(self):
        branch = self.branch_class(16, 3, 8)
        for value in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                install(branch, head_chunk=value)
            with self.assertRaises(ValueError):
                install(branch, gate_chunk=value)
        install(branch)
        with self.assertRaisesRegex(RuntimeError, 'without autograd'):
            branch._readout(torch.ones(2, 16), 1, 2, [(0, 0)], ())
        with torch.no_grad():
            out = branch(torch.ones(2, 16), 2, 1, [(0, 1)] * 2,
                         tuple(torch.ones(2, 3, 8) for _ in range(3)), skip_ends=True)
        self.assertEqual(out.count_nonzero(), 0)

    def test_binding_is_local_and_intermediates_are_bounded(self):
        branch = self.branch_class(16, 5, 8, short_conv=('k', 'v')).eval().requires_grad_(False)
        untouched = self.branch_class(16, 5, 8)
        original = untouched._readout.__func__
        weights = {name: value.clone() for name, value in branch.state_dict().items()}
        install(branch, head_chunk=2, gate_chunk=3)
        self.assertIs(untouched._readout.__func__, original)
        with torch.no_grad(), patch.object(branch, '_feature_one', wraps=branch._feature_one) as feature, \
                patch.object(branch.output_gate, 'forward', wraps=branch.output_gate.forward) as gate:
            xv = torch.randn(20, 16)
            qkv = tuple(torch.randn(20, 5, 8) for _ in range(3))
            branch(xv, 5, 4, [(max(0, f-1), min(4, f+1)) for f in range(5)],
                   qkv, frame_size=(2, 2))
        self.assertEqual(len(feature.call_args_list), 9)
        self.assertTrue(all(call.args[0].shape[1] <= 2 for call in feature.call_args_list))
        self.assertEqual([call.args[0].shape[0] for call in gate.call_args_list], [3]*6+[2])
        for name, value in branch.state_dict().items():
            self.assertTrue(torch.equal(value, weights[name]))

    def compare_consumed_qkv(self, device):
        from freevideo_engine.backends.mps_linear import consume_qkv
        for dtype in (torch.float32, torch.bfloat16):
            for frames, anchors in ((5, False), (5, True), (2, True)):
                torch.manual_seed(119)
                branch = self.branch_class(16, 5, 8, short_conv=('k', 'v')).to(
                    device=device, dtype=dtype).eval().requires_grad_(False)
                install(branch, head_chunk=2, gate_chunk=3)
                x = torch.randn(frames * 4, 16).to(device=device, dtype=dtype)
                qkv = tuple(torch.randn(frames * 4, 5, 8).to(device=device, dtype=dtype) for _ in range(3))
                saved = tuple(t.clone() for t in qkv)
                text = torch.randn(3, 16).to(device=device, dtype=dtype)
                text_qkv = tuple(torch.randn(3, 5, 8).to(device=device, dtype=dtype) for _ in range(3))
                bounds = [(max(0, f - 1), min(frames - 1, f + 1)) for f in range(frames)]
                kwargs = dict(frame_size=(2, 2), skip_ends=anchors, text_x=text, text_qkv_raw=text_qkv)
                with torch.no_grad():
                    expected = branch(x, frames, 4, bounds, qkv, **kwargs)
                    actual = consume_qkv(branch, x, frames, 4, bounds, qkv,
                                         head_chunk=2, gate_chunk=3, **kwargs)
                self.assertEqual(actual.data_ptr(), qkv[0].data_ptr())
                self.assertTrue(torch.equal(actual, expected))
                self.assertTrue(torch.equal(qkv[1], saved[1]))
                self.assertTrue(torch.equal(qkv[2], saved[2]))

    def test_consumed_qkv_cpu(self):
        self.compare_consumed_qkv('cpu')

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_consumed_qkv_mps(self):
        from freevideo_engine.backends import get_backend
        get_backend('mps').configure_budget(2**30, reserve_bytes=2 * 2**30)
        self.compare_consumed_qkv('mps')

    def compare_frame_statistics(self, device):
        from freevideo_engine.backends.mps_linear import frame_statistics
        from src.models.linear_attention.scan import frame_statistics as reference
        for dtype in (torch.float32, torch.bfloat16):
            torch.manual_seed(615)
            frames, tokens, heads, dim = 23, 257, 4, 128
            # The actual call receives these noncontiguous frame/head views.
            key = torch.randn(frames, tokens, heads, dim).to(device=device, dtype=dtype).permute(0, 2, 1, 3)
            value = torch.randn(frames, tokens, heads, dim).to(device=device, dtype=dtype).permute(0, 2, 1, 3)
            beta = torch.rand(frames, heads, tokens).to(device=device, dtype=dtype)
            for a_fp32 in (True, False):
                with torch.no_grad():
                    expected = reference(key, value, beta, a_fp32=a_fp32)
                    with patch('src.models.linear_attention.scan.frame_statistics', wraps=reference) as original:
                        actual = frame_statistics(key, value, beta, a_fp32=a_fp32)
                    self.assertGreater(len(original.call_args_list), 1)
                    self.assertEqual(sum(c.args[0].shape[0] for c in original.call_args_list), frames)
                    for call in original.call_args_list:
                        self.assertEqual(call.args[0].shape[1:], (heads, tokens, dim))
                        self.assertEqual(call.kwargs, dict(a_fp32=a_fp32))
                    for a, b in zip(actual, expected):
                        error = (a - b).abs().max().item()
                        print(dict(operation='frame_statistics', device=device, dtype=str(dtype),
                                   a_fp32=a_fp32, max_abs=error, equal=torch.equal(a, b)), flush=True)
                        torch.testing.assert_close(a, b, rtol=2e-5, atol=2e-5)

    def test_frame_statistics_cpu(self):
        self.compare_frame_statistics('cpu')

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_frame_statistics_mps(self):
        import gc
        from freevideo_engine.backends import get_backend
        gc.collect()
        backend = get_backend('mps')
        backend.empty_cache()
        backend.configure_budget(2 * 2**30, reserve_bytes=2 * 2**30)
        self.compare_frame_statistics('mps')

    def compare_hybrid(self, device, dtype):
        from src.models.hybrid_attention import HybridAttention
        from src.models.sequence_layout import SequenceLayout
        from src.models.softmax_attention import window_softmax_reference
        from diffusers.models.transformers.transformer_minimax_h3 import MiniMaxH3Attention
        from freevideo_engine.backends.mps_attention import install_hybrid
        torch.manual_seed(778)
        for anchors, radius, gate, text in (('none', 1, True, True), ('both', 1, True, True),
                ('columns', 1, False, False), ('rows', 1, True, False), ('none', 20, True, True),
                ('none', None, True, True)):
            module = HybridAttention(MiniMaxH3Attention(64, 5, 128), 64, radius=radius or 1,
                anchor_frames=anchors, enable_softmax_gate=gate, enable_text_state=text,
                short_conv=('k', 'v'), softmax_impl='ref')
            module = module.to(device=device, dtype=dtype).eval().requires_grad_(False)
            module.layout = None if radius is None else SequenceLayout(45, 3, 7, 6,
                frame_height=2, frame_width=3, text_start=0, text_len=2)
            x = torch.randn(1, 45, 64).to(device=device, dtype=dtype)
            angles = torch.randn(45, 96).to(device)
            rope = None if radius == 20 else (angles.cos(), angles.sin())
            original = module._hybrid_forward
            weights = {name: value.clone() for name, value in module.state_dict().items()}
            with torch.no_grad(), patch.object(torch, 'compile', side_effect=AssertionError('compiler')):
                expected = module(x, rope).cpu()
                attention = Mock(side_effect=window_softmax_reference)
                installed = install_hybrid(module, attention, head_chunk=2, row_chunk=13)
                self.assertEqual(installed['branches'], 1)
                actual = module(x, rope).cpu()
                self.assertTrue(torch.equal(actual, module(x, rope).cpu()))
            self.assertEqual(module._qkv.__func__, HybridAttention._qkv)
            self.assertEqual(original.__func__, HybridAttention._hybrid_forward)
            if radius == 1:
                self.assertTrue(attention.call_args_list)
                self.assertTrue(all(call.args[0].shape[1] <= 2 for call in attention.call_args_list))
            else:
                attention.assert_not_called()
            for name, value in module.state_dict().items():
                self.assertTrue(torch.equal(value, weights[name]))
            error = (actual.float()-expected.float()).square().mean().sqrt()
            relative = error/expected.float().square().mean().sqrt().clamp_min(1e-10)
            print(dict(operation='hybrid_heads', device=device, dtype=str(dtype), anchors=anchors,
                radius=radius, relative_rmse=relative.item(), equal=torch.equal(actual, expected)), flush=True)
            self.assertTrue(torch.isfinite(actual).all())
            self.assertLess(relative.item(), .008 if dtype == torch.bfloat16 else 2e-5)
        with self.assertRaisesRegex(RuntimeError, 'no-grad'):
            module(x, rope)
        for field in ('head_chunk', 'row_chunk'):
            for value in (0, True, 1.5):
                with self.assertRaises(ValueError):
                    install_hybrid(module, attention, **{field: value})

    def test_hybrid_reference_cpu(self):
        for dtype in (torch.float32, torch.bfloat16):
            self.compare_hybrid('cpu', dtype)

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_hybrid_reference_mps(self):
        from freevideo_engine.backends import get_backend
        get_backend('mps').configure_budget(2**30, reserve_bytes=2 * 2**30)
        for dtype in (torch.float32, torch.bfloat16):
            self.compare_hybrid('mps', dtype)


if __name__ == '__main__':
    unittest.main()
