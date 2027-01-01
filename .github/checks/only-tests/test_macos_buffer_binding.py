"""CPU lifecycle contracts for the native engine's buffer policy binding."""
import types
import unittest
from unittest.mock import Mock, patch

import torch

from freevideo_engine.macos_runtime import Engine


COUNTERS = ('block_calls', 'post_chunks', 'modulation_chunks', 'ff_chunks')


class BufferBindingTests(unittest.TestCase):
    def engine(self):
        value = Engine.__new__(Engine)
        block = types.SimpleNamespace(forward=object(), ff=types.SimpleNamespace(forward=object()))
        value.model = types.SimpleNamespace(transformer_blocks=[block])
        value._block_originals = [(block, block.forward)]
        value.attention, value.qk_prepare = object(), object()
        value.block_policy = None
        value.hybrid_policy = {'original': True}
        return value, block

    def test_default_binding_uses_the_original_hybrid_path(self):
        engine, block = self.engine()
        original = block.forward
        with patch('freevideo_engine.backends.mps_attention.install_hybrid', return_value={'normal': True}) as normal, \
                patch('freevideo_engine.backends.mps_blocks.install') as owned, \
                patch('freevideo_engine.backends.mps_grouped_qkv.install') as grouped:
            engine._bind_attention(head_chunk=14, row_chunk=4096, ff_chunk=4096)
        normal.assert_called_once_with(engine.model, engine.attention,
            head_chunk=14, row_chunk=4096, qk_prepare=engine.qk_prepare)
        owned.assert_not_called()
        grouped.assert_not_called()
        self.assertEqual(engine.hybrid_policy, {'normal': True})
        self.assertIsNone(engine._block_metrics())
        self.assertIs(block.forward, original)

    def test_fast_modulation_binding_is_local_and_restored_when_disabled(self):
        engine, block = self.engine()
        original = block.forward
        engine.fused_modulation = True
        engine.kernel_stats, engine.kernels = {}, {}
        counts = dict(modulation_calls=0, residual_calls=0)
        def bind(model):
            block.forward = object()
            return counts
        with patch('freevideo_engine.backends.mps_attention.install_hybrid'), \
                patch('freevideo_engine.backends.mps_modulation.install', side_effect=bind) as install:
            engine._bind_attention(head_chunk=14,row_chunk=1024,ff_chunk=1024)
            install.assert_called_once_with(engine.model)
            self.assertIs(engine.modulation_policy,counts)
            self.assertIs(engine.kernel_stats['modulation'],counts)
            self.assertIsNot(block.forward,original)
            engine.fused_modulation = False
            engine._bind_attention(head_chunk=14,row_chunk=1024,ff_chunk=1024)
        self.assertIs(block.forward,original)
        self.assertIsNone(engine.modulation_policy)
        self.assertNotIn('modulation',engine.kernel_stats)
        self.assertNotIn('modulation',engine.kernels)

    def test_validation_failure_leaves_attention_and_block_binding_unchanged(self):
        engine, block = self.engine()
        original = block.forward
        with patch('freevideo_engine.backends.mps_blocks.validate', side_effect=ValueError('row chunk')), \
                patch('freevideo_engine.backends.mps_grouped_qkv.install') as grouped, \
                patch('freevideo_engine.backends.mps_blocks.install') as owned:
            with self.assertRaisesRegex(ValueError, 'row chunk'):
                engine._bind_attention(head_chunk=4, row_chunk=256, ff_chunk=256, bounded=True)
        grouped.assert_not_called()
        owned.assert_not_called()
        self.assertIs(block.forward, original)
        self.assertEqual(engine.hybrid_policy, {'original': True})
        self.assertIsNone(engine.block_policy)
        for value in (None, 1, 'auto'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'explicitly'):
                engine._bind_attention(head_chunk=4, row_chunk=256, ff_chunk=256, bounded=value)

    def test_repeated_binding_resets_counts_and_restores_original_block(self):
        engine, block = self.engine()
        original, ff = block.forward, block.ff.forward
        calls = []
        def validate(*args, **kwargs):
            calls.append(('validate', kwargs))
        def grouped(*args, **kwargs):
            calls.append(('grouped', kwargs))
            return {'grouped': True, **kwargs}
        def owned(*args, **kwargs):
            calls.append(('owned', kwargs))
            block.forward = object()
            return dict(implementation='owned', blocks=1, row_chunk=kwargs['row_chunk'],
                        ff_chunk=kwargs['ff_chunk'], **dict.fromkeys(COUNTERS, 0))
        with patch('freevideo_engine.backends.mps_blocks.validate', side_effect=validate), \
                patch('freevideo_engine.backends.mps_grouped_qkv.install', side_effect=grouped), \
                patch('freevideo_engine.backends.mps_blocks.install', side_effect=owned), \
                patch('freevideo_engine.backends.mps_attention.install_hybrid', return_value={'normal': True}):
            for chunk in (256, 1024, 256):
                engine._bind_attention(head_chunk=4, row_chunk=chunk, ff_chunk=chunk, bounded=True)
                self.assertEqual([name for name, _ in calls[-3:]], ['validate', 'grouped', 'owned'])
                self.assertIsNot(block.forward, original)
                self.assertIs(block.ff.forward, ff)
                self.assertEqual(engine.block_policy['ff_chunk'], chunk)
                self.assertEqual(engine.block_policy['block_calls'], 0)
                engine.block_policy['block_calls'] = 400
            engine._bind_attention(head_chunk=56, row_chunk=4096, ff_chunk=4096, bounded=False)
        self.assertIs(block.forward, original)
        self.assertIsNone(engine.block_policy)
        self.assertEqual(engine.hybrid_policy, {'normal': True})

    def test_phase_counters_do_not_accumulate_between_samples(self):
        engine, _ = self.engine()
        engine.block_policy = dict(implementation='owned', blocks=50,
                                   largest_ff_input_elements=256 * 5376, **dict.fromkeys(COUNTERS, 400))
        before = engine._block_metrics()
        for name in COUNTERS:
            engine.block_policy[name] += 100
        measured = engine._block_metrics(before)
        self.assertEqual([measured[name] for name in COUNTERS], [100] * 4)
        self.assertEqual([before[name] for name in COUNTERS], [400] * 4)
        self.assertEqual([engine.block_policy[name] for name in COUNTERS], [500] * 4)
        self.assertEqual(measured['blocks'], 50)
        self.assertEqual(measured['largest_ff_input_elements'], 256 * 5376)

    def test_planner_routes_its_boolean_choice_with_matching_ff_partition(self):
        from freevideo_engine.geometry import geometry
        engine, block = self.engine()
        engine.backend = Mock()
        engine._ff_originals = [(block.ff, block.ff.forward)]
        engine.attention = types.SimpleNamespace(window_batch=0, batch_bytes=0)
        engine.policy = {'effective_allocator_limit_bytes': 8 * 2**30}
        engine.plan_compute = True
        plan = dict(head_chunk=4, attention_chunk=256, ff_chunk=256, window_batch=64,
                    attention_batch_bytes=128 * 2**20, resident_bytes=0, bounded_buffers=True)
        with patch('freevideo_engine.macos_compute.plan', return_value=plan), \
                patch('freevideo_engine.macos_compute.sequence_tokens', return_value={'total': 919}), \
                patch('freevideo_engine.backends.mps_linear.install'), \
                patch.object(engine, '_bind_attention') as bind:
            engine._plan_compute(geometry(512, 512, frames=39), 21)
        engine.backend.install_chunked_ff.assert_called_once_with(block.ff, 256)
        bind.assert_called_once_with(head_chunk=4, row_chunk=256, ff_chunk=256, bounded=True)
        self.assertIs(block.ff.forward, engine._ff_originals[0][1])


class BufferBindingArithmeticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Share only the pinned VDN overlay fixture; do not duplicate its tests.
        from tests.test_mps_grouped_qkv import GroupedQKVTests
        GroupedQKVTests.setUpClass.__func__(cls)

    @torch.no_grad()
    def compare(self, device):
        from functools import partial
        from diffusers.models.transformers.transformer_minimax_h3 import MiniMaxH3TransformerBlock
        from src.models.sequence_layout import SequenceLayout
        from src.models.softmax_attention import window_softmax_reference
        from freevideo_engine.backends.mps import MPSBackend
        from freevideo_engine.backends import mps_delta, mps_features, mps_qk
        from freevideo_engine.backends.mps_grouped_qkv import install as install_grouped
        from freevideo_engine.backends.mps_linear import install as install_linear
        for dtype in (torch.float32, torch.bfloat16):
            with self.subTest(device=device, dtype=dtype):
                torch.manual_seed(992)
                block = MiniMaxH3TransformerBlock(64, 5, 128, 128, 16, 1e-6, 1e-6)
                block.attn = self.hybrid(block.attn, 64, short_conv=('k', 'v'), softmax_impl='ref')
                block.attn.layout = SequenceLayout(45, 3, 7, 6, frame_height=2,
                                                    frame_width=3, text_start=0, text_len=2)
                block.to(device=device, dtype=dtype).eval().requires_grad_(False)
                model = torch.nn.Module()
                model.transformer_blocks = torch.nn.ModuleList([block])
                engine = Engine.__new__(Engine)
                engine.model, engine.block_policy = model, None
                engine._block_originals = [(block, block.forward)]
                if device == 'mps':
                    from freevideo_engine.backends.mps_mlx_attention import MLXWindowAttention
                    engine.attention = MLXWindowAttention(batch_bytes=64 * 2**20)
                else:
                    engine.attention = Mock(side_effect=window_softmax_reference)
                stats = dict(delta={}, features={}, qk={})
                mps_delta.install(model, stats=stats['delta'])
                mps_features.install(model, stats=stats['features'])
                engine.qk_prepare = partial(mps_qk.prepare_qk, stats=stats['qk'])
                x = torch.randn(1, 45, 64, dtype=dtype).to(device)
                temb = torch.randn(6, 16, dtype=dtype).to(device)
                indices = (torch.arange(45) % 6).to(device)
                angles = torch.randn(45, 96).to(device)
                rope = (angles.cos(), angles.sin())
                inputs = (x, temb, indices, *rope)
                originals = [value.clone() for value in inputs]
                weights = {key: value.clone() for key, value in model.state_dict().items()}
                backend, original_ff = MPSBackend(torch_module=torch), block.ff.forward
                for heads, rows, ff_rows in ((2, 13, 7), (1, 7, 7), (2, 13, 7)):
                    block.ff.forward = original_ff
                    backend.install_chunked_ff(block.ff, ff_rows)
                    install_linear(model, head_chunk=heads, gate_chunk=rows)
                    options = dict(head_chunk=heads, row_chunk=rows, ff_chunk=ff_rows)
                    engine._bind_attention(**options)
                    reference = block(x, temb, indices, rope).cpu()
                    install_grouped(model, engine.attention, head_chunk=heads,
                                    row_chunk=rows, qk_prepare=engine.qk_prepare)
                    grouped = block(x, temb, indices, rope).cpu()
                    engine._bind_attention(**options, bounded=True)
                    actual = block(x, temb, indices, rope).cpu()
                    repeated = block(x, temb, indices, rope).cpu()
                    self.assertTrue(torch.equal(actual, grouped))
                    self.assertTrue(torch.equal(actual, repeated))
                    self.assertEqual(engine._block_metrics()['block_calls'], 2)
                    self.assertTrue(bool(actual.isfinite().all()))
                    engine._bind_attention(**options)
                    self.assertTrue(torch.equal(block(x, temb, indices, rope).cpu(), reference))
                    self.assertIsNone(engine._block_metrics())
                    self.assertTrue(all(torch.equal(value, old) for value, old in zip(inputs, originals)))
                    self.assertTrue(all(torch.equal(value, weights[key]) for key, value in model.state_dict().items()))
                if device == 'mps' and dtype == torch.bfloat16:
                    self.assertGreater(stats['qk'].get('metal_calls', 0), 0)
                    self.assertGreater(stats['features'].get('metal_calls', 0), 0)
                    self.assertGreater(engine.attention.backend_calls.get('window_mlx', 0), 0)

    def test_cpu_phase_switching_and_restoration(self):
        self.compare('cpu')

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_native_phase_switching_and_restoration(self):
        from freevideo_engine.backends import get_backend
        get_backend('mps').configure_budget(2 * 2**30, reserve_bytes=2 * 2**30)
        self.compare('mps')


if __name__ == '__main__':
    unittest.main(verbosity=2)
