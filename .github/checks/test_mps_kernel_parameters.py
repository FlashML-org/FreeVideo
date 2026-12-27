"""Inline Metal constants must match the former tensor-backed parameter ABI."""
import unittest

import torch


@unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
class NativeParameterTests(unittest.TestCase):
    @torch.no_grad()
    def test_qk_inline_constants_are_byte_exact(self):
        from freevideo_engine.backends import mps_qk
        torch.manual_seed(538)
        value=torch.randn(137,5,128,dtype=torch.bfloat16,device='mps')[:,1:4]
        for epsilon in (None,1e-6):
            norm=torch.nn.RMSNorm(128,eps=epsilon).to('mps',torch.bfloat16)
            angles=torch.randn(137,96,device='mps')
            for rope in (None,(angles.cos(),angles.sin())):
                actual=mps_qk.norm_rope(value,norm,rope)
                if rope is None: cos=sin=value.new_zeros(1);rotary=0
                else: cos,sin=(t.bfloat16().contiguous() for t in rope);rotary=96
                dims=torch.tensor([137,3,128,rotary,value.stride(0),value.stride(1)],device='mps',dtype=torch.int32)
                eps=torch.tensor([epsilon if epsilon is not None else torch.finfo(torch.float32).eps],device='mps')
                expected=torch.empty_like(actual)
                mps_qk._library().norm_rope(expected,value,norm.weight,cos,sin,dims,eps,threads=137*3*128,group_size=128)
                self.assertTrue(torch.equal(actual.cpu().view(torch.uint8),expected.cpu().view(torch.uint8)))

    @torch.no_grad()
    def test_feature_inline_constants_are_byte_exact(self):
        from freevideo_engine.backends import mps_features
        torch.manual_seed(539)
        x=torch.randn(7,13,512,device='mps',dtype=torch.bfloat16)
        for l2norm in (False,True):
            for weight in (None,torch.randn(512,5,device='mps',dtype=torch.bfloat16)):
                actual=mps_features.conv_silu_norm(x,weight,head_dim=128,l2norm=l2norm)
                dims=torch.tensor([7,13,512,0 if weight is None else 5,int(l2norm),128],device='mps',dtype=torch.int32)
                reference_weight=x.new_zeros(1) if weight is None else weight
                expected=torch.empty_like(actual)
                mps_features._library().conv_silu_norm(expected,x,reference_weight,dims,threads=x.numel(),group_size=128)
                self.assertTrue(torch.equal(actual.cpu().view(torch.uint8),expected.cpu().view(torch.uint8)))


if __name__=='__main__':
    unittest.main(verbosity=2)
