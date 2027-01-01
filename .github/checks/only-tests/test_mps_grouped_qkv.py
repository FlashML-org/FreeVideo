"""Grouped projection arithmetic; native execution is checked separately."""
from functools import partial
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

import torch

from freevideo_engine.backends import mps_delta, mps_features, mps_qk
from freevideo_engine.backends.mps_attention import install_hybrid
from freevideo_engine.backends.mps_grouped_qkv import install
from freevideo_engine.lora_online import apply as apply_lora
from freevideo_engine.macos_vdn import prepare


class GroupedQKVTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = os.environ.get('FREEVIDEO_VDN_ROOT')
        if not source or not Path(source, 'src/models/hybrid_attention.py').is_file():
            raise unittest.SkipTest('A clean pinned FREEVIDEO_VDN_ROOT is required')
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        overlay = str(prepare(source, folder.name))
        sys.path.insert(0, overlay)
        cls.addClassCleanup(lambda: sys.path.remove(overlay))
        from src.models.hybrid_attention import HybridAttention
        from diffusers.models.transformers.transformer_minimax_h3 import MiniMaxH3Attention
        cls.hybrid, cls.attention = HybridAttention, MiniMaxH3Attention

    def module(self, **options):
        return self.hybrid(self.attention(64, 5, 128), 64,
                           short_conv=('k', 'v'), softmax_impl='ref', **options)

    def test_validation_finishes_before_binding_any_module(self):
        first, second = self.module(), self.module()
        original = first._hybrid_forward
        model = torch.nn.ModuleList([first, second])
        second.orig.to_k = torch.nn.Identity()
        with self.assertRaisesRegex(TypeError, 'Linear'):
            install(model, Mock())
        self.assertEqual(first._hybrid_forward, original)
        second.orig.to_k = torch.nn.Linear(64, 639)
        with self.assertRaisesRegex(ValueError, 'width'):
            install(model, Mock())
        self.assertEqual(first._hybrid_forward, original)
        for option in ({'head_chunk': True}, {'head_chunk': 0}, {'row_chunk': 1.5}):
            with self.assertRaisesRegex(ValueError, 'integer'):
                install(first, Mock(), **option)
        with self.assertRaisesRegex(ValueError, 'at least one'):
            install(torch.nn.Identity(), Mock())

    def test_forward_rejects_training_and_other_inference_implementations(self):
        module = self.module().eval()
        install(module, Mock())
        with self.assertRaisesRegex(RuntimeError, 'inference'):
            module._hybrid_forward(None, None)
        for name in ('training', 'inference_mode', 'hybrid_inference_mode'):
            with self.subTest(flag=name):
                setattr(module, name, True)
                with torch.no_grad(), self.assertRaisesRegex(RuntimeError, 'inference'):
                    module._hybrid_forward(None, None)
                setattr(module, name, False)

    @torch.no_grad()
    def test_the_row_readout_adds_what_the_full_readout_adds(self):
        from src.models.sequence_layout import SequenceLayout
        from src.models.softmax_attention import window_softmax_reference
        from freevideo_engine.backends import mps_grouped_qkv
        # The 45 rows: 3 of text, then 7 frames of 6 rows.
        for dtype, tolerance in ((torch.float32, 2e-5), (torch.bfloat16, .008)):
            for anchors in ('none', 'both'):
                for text in (False, True):
                    for rows in (6, 13, 1024):
                        with self.subTest(dtype=dtype, anchors=anchors, text=text, rows=rows), \
                                patch.object(mps_grouped_qkv, 'READOUT_ROWS', rows):
                            torch.manual_seed(778)
                            module = self.module(radius=1, anchor_frames=anchors, enable_softmax_gate=True, enable_text_state=text)
                            module.to(dtype=dtype).eval().requires_grad_(False)
                            module.layout = SequenceLayout(45, 3, 7, 6, frame_height=2, frame_width=3, text_start=0, text_len=2)
                            x = torch.randn(1, 45, 64).to(dtype)
                            angles = torch.randn(45, 96)
                            rope = angles.cos(), angles.sin()
                            attention = Mock(side_effect=window_softmax_reference)
                            install(module, attention, head_chunk=2, row_chunk=5)
                            expected = module(x, rope)
                            policy = install(module, attention, head_chunk=2, row_chunk=5, row_readout=True)
                            actual = module(x, rope)
                            relative = float((actual.float() - expected.float()).square().mean().sqrt()
                                             / expected.float().square().mean().sqrt())
                            self.assertLess(relative, tolerance)
                            frames, each = 5 if anchors == 'both' else 7, max(1, rows // 6)
                            self.assertEqual(policy['row_readouts'], -(-frames // each))
        # A query convolved over the frames keeps the full readout.
        module = self.hybrid(self.attention(64, 5, 128), 64, short_conv=('q', 'k', 'v'), softmax_impl='ref', radius=1)
        module.eval().requires_grad_(False)
        module.layout = SequenceLayout(45, 3, 7, 6, frame_height=2, frame_width=3, text_start=0, text_len=2)
        policy = install(module, Mock(side_effect=window_softmax_reference), head_chunk=2, row_chunk=5, row_readout=True)
        module(torch.randn(1, 45, 64), None)
        self.assertEqual(policy['row_readouts'], 0)
        with self.assertRaisesRegex(ValueError, 'explicitly'):
            install(module, Mock(), row_readout=1)

    @torch.no_grad()
    def compare(self, device):
        from src.models.sequence_layout import SequenceLayout
        from src.models.softmax_attention import window_softmax_reference
        for dtype in (torch.float32, torch.bfloat16):
            for lora in (False, True):
                for anchors, radius, gate, text in (
                        ('none', 1, True, True), ('both', 1, True, True),
                        ('columns', 1, False, False), ('rows', 1, True, False),
                        ('none', 20, True, True), ('none', None, True, True)):
                    with self.subTest(device=device, dtype=dtype, lora=lora,
                                      anchors=anchors, radius=radius):
                        torch.manual_seed(778)
                        module = self.module(radius=radius or 1, anchor_frames=anchors,
                                             enable_softmax_gate=gate, enable_text_state=text)
                        if lora:
                            for projection in (module.orig.to_q, module.orig.to_k, module.orig.to_v):
                                factor = torch.nn.Module()
                                factor.register_buffer('a', torch.randn(3, 64) / 32)
                                factor.register_buffer('b', torch.randn(640, 3) / 32)
                                factor.scale = -.75
                                projection.add_module('_freevideo_lora', torch.nn.ModuleList([factor]))
                                original = projection.forward
                                def forward(owner, value, old=original):
                                    return apply_lora(owner, value, old(value))
                                projection.forward = types.MethodType(forward, projection)
                        module.to(device=device, dtype=dtype).eval().requires_grad_(False)
                        module.layout = None if radius is None else SequenceLayout(
                            45, 3, 7, 6, frame_height=2, frame_width=3, text_start=0, text_len=2)
                        x = torch.randn(1, 45, 64).to(device=device, dtype=dtype)
                        saved = x.clone()
                        angles = torch.randn(45, 96).to(device)
                        rope = None if radius == 20 else (angles.cos(), angles.sin())
                        stats = dict(delta={}, features={}, qk={})
                        mps_delta.install(module, stats=stats['delta'])
                        mps_features.install(module, stats=stats['features'])
                        qk = partial(mps_qk.prepare_qk, stats=stats['qk'])
                        def attention():
                            if device == 'mps':
                                from freevideo_engine.backends.mps_mlx_attention import MLXWindowAttention
                                return MLXWindowAttention(batch_bytes=64 * 2**20)
                            return Mock(side_effect=window_softmax_reference)
                        weights = {name: value.clone() for name, value in module.state_dict().items()}
                        with patch.object(torch, 'compile', side_effect=AssertionError('compiler')):
                            install_hybrid(module, attention(), head_chunk=2, row_chunk=13, qk_prepare=qk)
                            expected = module(x, rope).cpu()
                            previous = {key: dict(value) for key, value in stats.items()}
                            window = attention()
                            policy = install(module, window, head_chunk=2, row_chunk=13, qk_prepare=qk)
                            actual = module(x, rope).cpu()
                            repeated = module(x, rope).cpu()
                        self.assertTrue(bool(actual.isfinite().all()))
                        self.assertTrue(torch.equal(actual, repeated))
                        self.assertTrue(torch.equal(x, saved))
                        self.assertTrue(all(torch.equal(value, weights[name])
                                            for name, value in module.state_dict().items()))
                        relative = float((actual.float() - expected.float()).square().mean().sqrt()
                                         / expected.float().square().mean().sqrt().clamp_min(1e-10))
                        self.assertLess(relative, .008 if dtype == torch.bfloat16 else 2e-5)
                        self.assertLessEqual(policy['largest_projected_elements'], 45 * 2 * 128)
                        self.assertEqual(policy['branches'], 1)
                        if device == 'mps' and dtype == torch.bfloat16:
                            self.assertGreater(stats['qk'].get('metal_calls', 0),
                                               previous['qk'].get('metal_calls', 0))
                            if radius not in (None, 20):
                                self.assertGreater(stats['features'].get('metal_calls', 0),
                                                   previous['features'].get('metal_calls', 0))
                                self.assertGreater(window.backend_calls.get('window_mlx', 0), 0)

    def test_cpu_arithmetic_and_lora(self):
        self.compare('cpu')

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_native_arithmetic_and_lora(self):
        from freevideo_engine.backends import get_backend
        get_backend('mps').configure_budget(2 * 2**30, reserve_bytes=2 * 2**30)
        self.compare('mps')


if __name__ == '__main__':
    torch.set_num_threads(2)
    unittest.main(verbosity=2)
