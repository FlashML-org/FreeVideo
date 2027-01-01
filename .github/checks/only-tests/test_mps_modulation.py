"""Arithmetic controls plus native Metal exact-rounding comparisons."""
import types
import unittest
from unittest.mock import patch

import torch

from freevideo_engine.backends import mps_modulation as fused


class ModulationTests(unittest.TestCase):
    device = 'cpu'

    @torch.no_grad()
    def test_exact_arithmetic_and_inputs_retained(self):
        torch.manual_seed(532)
        for dtype in (torch.float32, torch.bfloat16):
            for batch in (1, 2):
                for rows, width in ((39, 64), (129, 127), (31, 5376)):
                    with self.subTest(dtype=dtype, batch=batch, rows=rows, width=width):
                        x, branch = [torch.randn(batch, rows, width).to(self.device,dtype) for _ in range(2)]
                        # Strided tables match views returned by AdaLN's chunk.
                        table = torch.randn(6, width*3).to(self.device,dtype)
                        scale, shift, gate = table.chunk(3,-1)
                        index = (torch.arange(rows)%6).to(self.device)
                        saved = [t.clone() for t in (x, branch, table, index)]
                        stats = {}
                        expected = x * (1.0+scale.index_select(0,index)) + shift.index_select(0,index)
                        actual = fused.modulate(x,scale,shift,index,stats=stats)
                        self.assertTrue(torch.equal(actual, expected))
                        expected = x + gate.index_select(0,index) * branch
                        actual = fused.residual_add(x,gate,index,branch,stats=stats)
                        self.assertTrue(torch.equal(actual, expected))
                        self.assertTrue(all(torch.equal(t,old) for t,old in zip((x,branch,table,index),saved)))
                        self.assertNotEqual(actual.data_ptr(), branch.data_ptr())
                        self.assertNotEqual(actual.data_ptr(), x.data_ptr())
                        if self.device == 'mps':
                            self.assertEqual(stats, {'modulation_calls':1, 'residual_calls':1})

    def test_autograd_and_noncontiguous_inputs_use_original_arithmetic(self):
        x = torch.randn(2,9,8,requires_grad=True)
        table = torch.randn(3,8,requires_grad=True)
        index = torch.arange(9)%3
        with patch.object(fused, '_library', side_effect=AssertionError('No Metal on CPU')):
            result = fused.modulate(x,table,table,index)
            result.sum().backward()
            self.assertIsNotNone(x.grad)
            self.assertIsNotNone(table.grad)
            view=x[...,::2]
            self.assertTrue(torch.equal(fused.residual_add(view,table[:,::2],index,view),
                                       view+table[:,::2].index_select(0,index)*view))

    def test_checked_scalar_indices_preserve_validation(self):
        table=torch.empty(6,8)
        for dtype in (torch.int32,torch.int64):
            index=torch.tensor([5,0,3,5],dtype=dtype)
            self.assertTrue(torch.equal(fused._checked_indices(table,index),index.long()))
        for index in (torch.tensor([-1]),torch.tensor([6]),torch.tensor([.5])):
            with self.assertRaises((IndexError,RuntimeError)):
                fused._checked_indices(table,index)

    @torch.no_grad()
    def test_strided_offset_and_broadcast_tables(self):
        for dtype in (torch.bfloat16,torch.float32):
            x=torch.randn(2,13,64).to(self.device,dtype)
            index=(torch.arange(26,dtype=torch.int32)%6)[::2].to(self.device)
            table=torch.randn(6,128).to(self.device,dtype)
            scale,shift=table[:,1::2],table[:,:64].clone().transpose(0,1).contiguous().transpose(0,1)
            gate=table[:1,::2].expand(6,-1)
            expected=x*(1.0+scale.index_select(0,index))+shift.index_select(0,index)
            self.assertTrue(torch.equal(fused.modulate(x,scale,shift,index),expected))
            self.assertTrue(torch.equal(fused.residual_add(x,gate,index,x),x+gate.index_select(0,index)*x))

    @torch.no_grad()
    def test_float32_operations_do_not_contract_to_fma(self):
        # (1 + 2^-23) * (1 - 2^-23) rounds to1 in FP32 before adding -1.
        value=torch.full((1,3,8),1+2**-23,device=self.device)
        gate=torch.full((1,8),1-2**-23,device=self.device)
        residual=-torch.ones_like(value)
        index=torch.zeros(3,dtype=torch.long,device=self.device)
        expected=residual+gate.index_select(0,index)*value
        actual=fused.residual_add(residual,gate,index,value)
        self.assertTrue(torch.equal(actual,expected))
        self.assertTrue(torch.equal(actual,torch.zeros_like(actual)))

    @torch.no_grad()
    def test_mixed_residual_dtypes_preserve_intermediate_promotion(self):
        from itertools import product
        for rd,gd,bd in product((torch.bfloat16,torch.float32),repeat=3):
            with self.subTest(residual=rd,gate=gd,branch=bd):
                residual=torch.randn(2,39,128).to(self.device,rd)
                gate=torch.randn(6,128).to(self.device,gd)
                branch=torch.randn(2,39,128).to(self.device,bd)
                index=(torch.arange(39)%6).to(self.device)
                expected=residual+gate.index_select(0,index)*branch
                stats={}
                actual=fused.residual_add(residual,gate,index,branch,stats=stats)
                self.assertEqual(actual.dtype,expected.dtype)
                self.assertTrue(torch.equal(actual,expected))
                if self.device=='mps': self.assertEqual(stats,{'residual_calls':1})

    @torch.no_grad()
    def test_exact_block(self):
        from diffusers.models.transformers.transformer_minimax_h3 import MiniMaxH3TransformerBlock
        from freevideo_engine.backends.mps import MPSBackend
        class Attention(torch.nn.Module):
            def forward(self, x, rotary, mask):
                return x * .5
        for dtype in (torch.bfloat16, torch.float32):
            torch.manual_seed(533)
            block = MiniMaxH3TransformerBlock(64,2,32,128,16,1e-6,1e-6).eval()
            block.attn=Attention()
            block.to(self.device,dtype)
            MPSBackend(torch_module=torch).install_chunked_ff(block.ff,7)
            x=torch.randn(1,39,64).to(self.device,dtype)
            temb=torch.randn(6,16).to(self.device,dtype)
            index=(torch.arange(39)%6).to(self.device)
            expected=block(x,temb,index,None)
            stats=fused.install(types.SimpleNamespace(transformer_blocks=[block]))
            self.assertTrue(torch.equal(block(x,temb,index,None),expected))
            self.assertTrue(torch.equal(block(x,temb,index,None),expected))
            if self.device == 'mps':
                self.assertEqual(stats['modulation_calls'],4)
                self.assertEqual(stats['residual_calls'],4)

    def test_invalid_model_is_not_partially_modified(self):
        with self.assertRaisesRegex(TypeError,'pinned'):
            fused.install(types.SimpleNamespace(transformer_blocks=[]))
        with self.assertRaisesRegex(TypeError,'pinned'):
            fused.install(types.SimpleNamespace(transformer_blocks=[torch.nn.Identity()]))


@unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
class NativeModulationTests(unittest.TestCase):
    def test_native_exact(self):
        self.assertIsNotNone(fused._library())
        for name in ('test_exact_arithmetic_and_inputs_retained','test_exact_block',
                     'test_strided_offset_and_broadcast_tables','test_float32_operations_do_not_contract_to_fma',
                     'test_mixed_residual_dtypes_preserve_intermediate_promotion'):
            case=ModulationTests(name)
            case.device='mps'
            getattr(case,name)()
        torch.mps.synchronize()


if __name__ == '__main__':
    torch.set_num_threads(2)
    unittest.main(verbosity=2)
