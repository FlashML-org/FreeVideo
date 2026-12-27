"""Grouped Q/K/V projections on int8 layers equal those columns of the full product."""
import unittest

import torch


def native():
    if not torch.backends.mps.is_available():
        return False
    from freevideo_engine.backends import mps_int8
    return mps_int8.available()


@unittest.skipUnless(native(), 'Native MPS int8 kernels required')
class Int8ChannelProjectionTests(unittest.TestCase):
    def layer(self, *, storage, bias):
        from freevideo_engine.backends import mps_int8
        torch.manual_seed(1)
        model = torch.nn.Sequential(torch.nn.Linear(5376, 1024, bias=bias)).to('mps', torch.bfloat16).eval()
        weight, values = model[0].weight.detach().clone(), None if not bias else model[0].bias.detach().clone()
        if storage == 'int8':
            mps_int8.install(model, storage='int8', int8_linears={'0': dict(convrot_group=mps_int8.CONVROT_GROUP)})
            quantized, scales = mps_int8.quantize_weight(weight)
            model[0].weight = torch.nn.Parameter(quantized, requires_grad=False)
            model[0].weight_scale = scales
            if bias:
                model[0].bias = torch.nn.Parameter(values, requires_grad=False)
        else:
            mps_int8.install(model)
        return model[0]

    def test_channel_slices_equal_the_full_product_bit_for_bit(self):
        x = torch.randn(300, 5376, device='mps', dtype=torch.bfloat16)
        for storage in ('int8', 'quantize-on-load'):
            for bias in (False, True):
                with self.subTest(storage=storage, bias=bias), torch.no_grad():
                    linear = self.layer(storage=storage, bias=bias)
                    full = linear(x)
                    for channels in (slice(0, 512), slice(512, 1024), slice(256, 768)):
                        part = linear._freevideo_project_channels(x, channels)
                        self.assertEqual(part.shape, (300, channels.stop - channels.start))
                        self.assertTrue(torch.equal(part, full[:, channels]))
                    # Q/K/V of one block share the input quantization.
                    self.assertTrue(torch.equal(linear._freevideo_project_channels(x.view(1, 300, 5376), slice(0, 512)),
                                                full[:, :512].view(1, 300, 512)))


if __name__ == '__main__':
    unittest.main(verbosity=2)
