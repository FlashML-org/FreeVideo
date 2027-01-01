"""CPU arithmetic/lifetime controls; native MPS comparisons are separate."""
import types
import unittest

import torch

from freevideo_engine.backends.mps_blocks import install, post_into_branch, modulate_owned, feed_forward_owned

class BufferTests(unittest.TestCase):
    device = 'cpu'


class ResidualTests(BufferTests):
    @torch.no_grad()
    def test_exact_post_preserves_residual_and_modulation(self):
        for dtype in (torch.float32, torch.bfloat16):
            for batch in (1, 2):
                for chunk in (1, 7, 40):
                    with self.subTest(dtype=dtype, batch=batch, chunk=chunk):
                        torch.manual_seed(719)
                        residual = torch.randn(batch, 39, 64, dtype=dtype).to(self.device)
                        gate = torch.randn(6, 64, dtype=dtype).to(self.device)
                        indices = (torch.arange(39) % 6).to(self.device)
                        # A view exercises owned strided output buffers.
                        branch = torch.randn(batch, 39, 128, dtype=dtype).to(self.device)[..., ::2]
                        originals = [t.clone() for t in (residual, gate, indices)]
                        expected = residual + gate.index_select(0, indices) * branch
                        stats = {}
                        output = post_into_branch(residual, gate, indices, branch, chunk, stats=stats)
                        self.assertIs(output, branch)
                        self.assertTrue(torch.equal(output, expected))
                        self.assertLessEqual(stats['largest_selected_gate_elements'], min(chunk, 39) * 64)
                        for current, old in zip((residual, gate, indices), originals):
                            self.assertTrue(torch.equal(current, old))

    @torch.no_grad()
    def test_alias_and_mixed_dtype_rejected_before_mutation(self):
        x = torch.randn(1, 9, 8).to(self.device)
        original = x.clone()
        gate, index = torch.ones(2, 8).to(self.device), (torch.arange(9) % 2).to(self.device)
        with self.assertRaisesRegex(ValueError, 'alias'):
            post_into_branch(x, gate, index, x, 4)
        with self.assertRaisesRegex(ValueError, 'dtype'):
            post_into_branch(x, gate.bfloat16(), index, torch.zeros_like(x), 4)
        self.assertTrue(torch.equal(x, original))

    def test_grad_and_chunk_validation(self):
        x = torch.zeros(1, 3, 8)
        with self.assertRaisesRegex(RuntimeError, 'autograd'):
            post_into_branch(x, torch.ones(1, 8), torch.zeros(3, dtype=torch.long), x.clone(), 2)
        with torch.no_grad(), self.assertRaisesRegex(ValueError, 'chunk'):
            post_into_branch(x, torch.ones(1, 8), torch.zeros(3, dtype=torch.long), x.clone(), 0)


class BlockTests(BufferTests):
    def test_forward_rechecks_inference_mode_before_computation(self):
        from diffusers.models.transformers.transformer_minimax_h3 import MiniMaxH3TransformerBlock
        from freevideo_engine.backends.mps import MPSBackend
        block = MiniMaxH3TransformerBlock(64, 2, 32, 128, 16, 1e-6, 1e-6).eval()
        MPSBackend(torch_module=torch).install_chunked_ff(block.ff, 7)
        install(types.SimpleNamespace(transformer_blocks=[block]), ff_chunk=7)
        with self.assertRaisesRegex(RuntimeError, 'autograd'):
            block(None, None, None, None)
        block.train()
        with torch.no_grad(), self.assertRaisesRegex(RuntimeError, 'evaluation'):
            block(None, None, None, None)

    def test_install_validates_all_blocks_before_changing_any_forward(self):
        from diffusers.models.transformers.transformer_minimax_h3 import MiniMaxH3TransformerBlock
        from freevideo_engine.backends.mps import MPSBackend
        block = MiniMaxH3TransformerBlock(64, 2, 32, 128, 16, 1e-6, 1e-6).eval()
        original = block.forward
        engine = types.SimpleNamespace(transformer_blocks=[block])
        with self.assertRaisesRegex(ValueError, 'row chunk'):
            install(engine, ff_chunk=7)
        MPSBackend(torch_module=torch).install_chunked_ff(block.ff, 7)
        with self.assertRaisesRegex(ValueError, 'row chunk'):
            install(engine, ff_chunk=8)
        block.train()
        with self.assertRaisesRegex(ValueError, 'evaluation'):
            install(engine, ff_chunk=7)
        block.eval()
        engine.transformer_blocks.append(torch.nn.Identity())
        with self.assertRaisesRegex(TypeError, 'pinned'):
            install(engine, ff_chunk=7)
        self.assertEqual(block.forward, original)
        with self.assertRaisesRegex(ValueError, 'at least one'):
            install(types.SimpleNamespace(transformer_blocks=[]))

    @torch.no_grad()
    def test_exact_whole_block_and_repeated_inputs(self):
        from diffusers.models.transformers.transformer_minimax_h3 import MiniMaxH3TransformerBlock
        class Attention(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.projection = torch.nn.Linear(64, 64, bias=False)
            def forward(self, value, rotary, mask):
                return self.projection(value)
        for dtype in (torch.float32, torch.bfloat16):
            for chunk in (1, 7, 40):
                with self.subTest(dtype=dtype, chunk=chunk):
                    torch.manual_seed(992)
                    block = MiniMaxH3TransformerBlock(64, 2, 32, 128, 16, 1e-6, 1e-6)
                    block.attn = Attention()
                    block.to(device=self.device, dtype=dtype).eval().requires_grad_(False)
                    x = torch.randn(1, 39, 64, dtype=dtype).to(self.device)
                    temb = torch.randn(6, 16, dtype=dtype).to(self.device)
                    indices = (torch.arange(39) % 6).to(self.device)
                    before = x.clone()
                    weights = {k: v.clone() for k, v in block.state_dict().items()}
                    from freevideo_engine.backends.mps import MPSBackend
                    MPSBackend(torch_module=torch).install_chunked_ff(block.ff, 7)
                    expected = block(x, temb, indices, None)
                    policy = install(types.SimpleNamespace(transformer_blocks=[block]), row_chunk=chunk, ff_chunk=7)
                    output = block(x, temb, indices, None)
                    self.assertTrue(torch.equal(output, expected))
                    self.assertTrue(torch.equal(block(x, temb, indices, None), expected))
                    self.assertTrue(torch.equal(x, before))
                    self.assertTrue(all(torch.equal(v, weights[k]) for k,v in block.state_dict().items()))
                    self.assertEqual(policy['block_calls'], 2)


class ModulationTests(BufferTests):
    @torch.no_grad()
    def test_exact_modulation_preserves_sources_and_separate_rounding(self):
        for dtype in (torch.float32, torch.bfloat16):
            for batch in (1, 2):
                for chunk in (1, 7, 40):
                    with self.subTest(dtype=dtype, batch=batch, chunk=chunk):
                        torch.manual_seed(230)
                        value = torch.randn(batch, 39, 64, dtype=dtype).to(self.device)
                        scale, shift = [torch.randn(6, 64, dtype=dtype).to(self.device) for _ in range(2)]
                        indices = (torch.arange(39) % 6).to(self.device)
                        originals = [x.clone() for x in (scale, shift, indices)]
                        expected = value * (1.0 + scale.index_select(0, indices)) + shift.index_select(0, indices)
                        stats = {}
                        self.assertIs(modulate_owned(value, scale, shift, indices, chunk, stats=stats), value)
                        self.assertTrue(torch.equal(value, expected))
                        self.assertLessEqual(stats['largest_selected_modulation_elements'], min(chunk,39)*64)
                        for current, old in zip((scale,shift,indices),originals):
                            self.assertTrue(torch.equal(current,old))

    @torch.no_grad()
    def test_alias_dtype_geometry_rejected_before_mutation(self):
        value = torch.randn(1, 9, 8).to(self.device)
        scale, shift = [torch.randn(2,8).to(self.device) for _ in range(2)]
        indices = (torch.arange(9) % 2).to(self.device)
        before = value.clone()
        with self.assertRaisesRegex(ValueError, 'alias'):
            modulate_owned(value,scale,shift,indices,4,live=(value,))
        with self.assertRaisesRegex(ValueError, 'dtype'):
            modulate_owned(value,scale.bfloat16(),shift,indices,4)
        with self.assertRaisesRegex(ValueError, 'contiguous'):
            modulate_owned(value[...,::2],scale[:,:4],shift[:,:4],indices,4)
        self.assertTrue(torch.equal(value,before))

    def test_modulation_grad_and_chunk_guards(self):
        value = torch.zeros(1,3,8)
        scale,shift = torch.ones(1,8),torch.zeros(1,8)
        indices = torch.zeros(3,dtype=torch.long)
        with self.assertRaisesRegex(RuntimeError, 'autograd'):
            modulate_owned(value,scale,shift,indices,2)
        with torch.no_grad(), self.assertRaisesRegex(ValueError, 'chunk'):
            modulate_owned(value,scale,shift,indices,0)


class FeedForwardTests(BufferTests):
    @torch.no_grad()
    def test_same_row_shapes_exact_with_reused_input(self):
        from freevideo_engine.backends.mps import MPSBackend
        from diffusers.models.attention import FeedForward
        for dtype in (torch.float32, torch.bfloat16):
            for batch in (1, 2):
                for chunk in (1, 7, 40):
                    with self.subTest(dtype=dtype, batch=batch, chunk=chunk):
                        torch.manual_seed(232)
                        ff = FeedForward(64, inner_dim=128, activation_fn='swiglu', bias=False)
                        ff.to(device=self.device, dtype=dtype).eval().requires_grad_(False)
                        MPSBackend(torch_module=torch).install_chunked_ff(ff, chunk)
                        value = torch.randn(batch,39,64,dtype=dtype).to(self.device)
                        expected = ff(value)
                        original_weights = {k:v.clone() for k,v in ff.state_dict().items()}
                        seen=[]
                        handle=ff.net[0].register_forward_pre_hook(lambda module, args: seen.append(tuple(args[0].shape)))
                        stats={}
                        output=feed_forward_owned(value,ff,chunk,stats=stats)
                        handle.remove()
                        self.assertIs(output,value)
                        self.assertTrue(torch.equal(output,expected))
                        self.assertEqual(seen,[(batch,min(chunk,39-i),64) for i in range(0,39,chunk)])
                        self.assertEqual(stats['ff_chunks'],len(seen))
                        self.assertLessEqual(stats['largest_ff_input_elements'],batch*min(chunk,39)*64)
                        self.assertTrue(all(torch.equal(v,original_weights[k]) for k,v in ff.state_dict().items()))

    @torch.no_grad()
    def test_reject_alias_and_changed_outputs(self):
        value=torch.zeros(1,3,8).to(self.device)
        before=value.clone()
        for forward in (lambda x:x[..., :4],lambda x:x.bfloat16()):
            with self.assertRaisesRegex(ValueError,'geometry'):
                feed_forward_owned(value,forward,2)
        with self.assertRaisesRegex(ValueError,'alias'):
            feed_forward_owned(value,lambda x:x,2,live=(value,))
        with self.assertRaisesRegex(ValueError,'contiguous'):
            feed_forward_owned(value[...,::2],lambda x:x,2)
        self.assertTrue(torch.equal(value,before))

    def test_grad_and_chunk_guards(self):
        value=torch.zeros(1,3,8)
        with self.assertRaisesRegex(RuntimeError,'autograd'):
            feed_forward_owned(value,lambda x:x,2)
        with torch.no_grad(),self.assertRaisesRegex(ValueError,'chunk'):
            feed_forward_owned(value,lambda x:x,0)


@unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
class NativeBufferTests(unittest.TestCase):
    def test_native_arithmetic_and_ownership(self):
        from freevideo_engine.backends import get_backend
        get_backend('mps').configure_budget(2 * 2**30, reserve_bytes=2 * 2**30)
        cases = (
            (ResidualTests, 'test_exact_post_preserves_residual_and_modulation'),
            (ModulationTests, 'test_exact_modulation_preserves_sources_and_separate_rounding'),
            (FeedForwardTests, 'test_same_row_shapes_exact_with_reused_input'),
            (BlockTests, 'test_exact_whole_block_and_repeated_inputs'),
        )
        for cls, name in cases:
            with self.subTest(operation=name):
                case = cls(name)
                case.device = 'mps'
                getattr(case, name)()
                torch.mps.synchronize()
                torch.mps.empty_cache()


if __name__ == '__main__':
    torch.set_num_threads(2)
    unittest.main(verbosity=2)
