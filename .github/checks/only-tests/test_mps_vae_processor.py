"""Keep decoder projections/normalization exact; validate fused attention separately."""
import gc
import json
import unittest
from unittest.mock import patch

import torch

from freevideo_engine.backends import mps_vae


def sdpa(query, key, value):
    return torch.nn.functional.scaled_dot_product_attention(
        query.transpose(1, 2), key.transpose(1, 2), value.transpose(1, 2)
    ).transpose(1, 2)


class DecoderProcessorContractTests(unittest.TestCase):
    @torch.no_grad()
    def test_only_attention_dispatch_changes(self):
        from diffusers.models.autoencoders import autoencoder_kl_minimax_h3 as upstream

        generator = torch.Generator(device='cpu').manual_seed(2026100421)
        for dtype in (torch.float16, torch.bfloat16, torch.float32):
            for bias in (False, True):
                for rotary_dim in (0, 8, 16):
                    with self.subTest(dtype=dtype, bias=bias, rotary_dim=rotary_dim):
                        attn = upstream.MiniMaxH3VideoAttention(64, 4, 16, bias=bias).to(dtype)
                        for parameter in attn.parameters():
                            parameter.copy_(torch.randn(parameter.shape, generator=generator) * .05)
                        x = torch.randn(2, 19, 128, generator=generator).to(dtype)[..., ::2]
                        original_x = x.clone()
                        weights = {key: value.clone() for key, value in attn.state_dict().items()}
                        angle = torch.randn(1, 19, 1, rotary_dim, generator=generator)
                        rotary = (angle.cos(), angle.sin()) if rotary_dim else None
                        captured = []

                        def compute(q, k, v, **kwargs):
                            captured.append(tuple(value.clone() for value in (q, k, v)))
                            return sdpa(q, k, v)

                        with patch.object(upstream, 'dispatch_attention_fn', side_effect=compute) as original:
                            expected = upstream.MiniMaxH3VideoAttnProcessor()(attn, x, rotary)
                        with patch.object(mps_vae, 'mlx_attention', side_effect=compute) as fused:
                            actual = mps_vae.MLXAttentionProcessor()(attn, x, rotary)
                        self.assertEqual(original.call_count, 1)
                        self.assertEqual(fused.call_count, 1)
                        self.assertIsNone(original.call_args.kwargs['attn_mask'])
                        for reference, candidate in zip(*captured):
                            self.assertEqual(reference.dtype, candidate.dtype)
                            self.assertTrue(torch.equal(reference, candidate))
                        self.assertTrue(torch.equal(actual, expected))
                        self.assertTrue(torch.equal(x, original_x))
                        for key, value in attn.state_dict().items():
                            self.assertTrue(torch.equal(value, weights[key]), key)


@unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS and MLX required')
class NativeDecoderAttentionTests(unittest.TestCase):
    def setUp(self):
        import mlx.core as mx
        from freevideo_engine.backends import get_backend

        # Other native tests intentionally set smaller process-wide limits.
        # Each decoder test owns its bounded allowance and drops dead mock cycles.
        gc.collect()
        mx.synchronize()
        torch.mps.synchronize()
        mx.clear_cache()
        torch.mps.empty_cache()
        get_backend('mps').configure_budget(3 * 2**30, reserve_bytes=2 * 2**30)

    def tearDown(self):
        import mlx.core as mx

        gc.collect()
        mx.synchronize()
        torch.mps.synchronize()
        mx.clear_cache()
        torch.mps.empty_cache()

    @torch.no_grad()
    def test_shared_import_matches_original_copy_for_decoder_tile_batches(self):
        import mlx.core as mx
        from freevideo_engine.backends import mps_mlx_attention

        def copied(values):
            prepared = tuple(value.contiguous() for value in values)
            torch.mps.synchronize()
            return tuple(mx.array(torch.utils.dlpack.to_dlpack(value)) for value in prepared)

        generator = torch.Generator().manual_seed(2026100541)
        for dtype in (torch.float16, torch.bfloat16, torch.float32):
            for batch, rows, heads in ((1, 453, 32), (4, 453, 32), (2, 37, 4)):
                for strided in (False, True):
                    with self.subTest(dtype=dtype, batch=batch, rows=rows, heads=heads, strided=strided):
                        inputs = tuple(torch.randn(batch, rows + 2, heads, 128, generator=generator)
                                       .to('mps', dtype=dtype)[:, 1:-1, :, ::2] for _ in range(3))
                        if not strided:
                            inputs = tuple(value.contiguous() for value in inputs)
                        originals = tuple(value.cpu() for value in inputs)
                        with patch.object(mps_mlx_attention, 'to_mlx_many', copied):
                            expected = mps_vae.mlx_attention(*inputs).cpu()
                        actual = mps_vae.mlx_attention(*inputs).cpu()
                        self.assertTrue(torch.equal(actual.view(torch.uint8), expected.view(torch.uint8)))
                        self.assertTrue(bool(actual.isfinite().all()))
                        for before, after in zip(originals, inputs):
                            self.assertTrue(torch.equal(before, after.cpu()))

    @torch.no_grad()
    def test_tile_and_offset_inputs_against_float64_reference(self):
        # Run only under the native test supervisor and its exclusive device lease.
        import mlx.core as mx
        generator = torch.Generator(device='cpu').manual_seed(2026100422)
        for dtype, limit in ((torch.float16, .002), (torch.bfloat16, .006)):
            for batch, sequence, heads in ((1, 453, 32), (2, 37, 4)):
                with self.subTest(dtype=dtype, batch=batch, sequence=sequence, heads=heads):
                    # Offset, noncontiguous inputs also exercise the import preparation.
                    storage = [torch.randn(batch, sequence + 2, heads, 128, generator=generator)
                               .to(dtype) for _ in range(3)]
                    host = [value[:, 1:-1, :, ::2] for value in storage]
                    device = [value.to('mps')[:, 1:-1, :, ::2] for value in storage]
                    self.assertTrue(all(not value.is_contiguous() and value.storage_offset() > 0
                                        for value in device))
                    reference = sdpa(*(value.double() for value in host))
                    with patch.object(mx.fast, 'scaled_dot_product_attention',
                                      wraps=mx.fast.scaled_dot_product_attention) as kernel:
                        actual = mps_vae.mlx_attention(*device)
                        repeated = mps_vae.mlx_attention(*device)
                        torch.mps.synchronize()
                    self.assertEqual(kernel.call_count, 2)
                    self.assertEqual(actual.device.type, 'mps')
                    self.assertEqual(actual.dtype, dtype)
                    actual_host = actual.cpu()
                    self.assertTrue(torch.isfinite(actual_host).all())
                    self.assertTrue(torch.equal(actual_host, repeated.cpu()))
                    error = float((actual_host.double() - reference).norm() / reference.norm())
                    print(json.dumps(dict(event='decoder_attention_reference', shape=list(actual.shape),
                        dtype=str(dtype), relative_rmse=error, relative_rmse_limit=limit,
                        max_abs=float((actual_host.double() - reference).abs().max()),
                        mlx_calls=kernel.call_count, repeat_exact=True)), flush=True)
                    self.assertLess(error, limit)
                    for before, after in zip(host, device):
                        self.assertTrue(torch.equal(before, after.cpu()))


if __name__ == '__main__':
    unittest.main()
