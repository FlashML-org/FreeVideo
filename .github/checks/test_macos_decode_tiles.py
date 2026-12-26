"""Original decoder equations and request-local layer ownership on CPU / MPS."""
import contextlib
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import torch
from safetensors.torch import save_file
from diffusers.models.autoencoders.autoencoder_kl_minimax_h3 import (
    AutoencoderKLMiniMaxH3, MiniMaxH3VideoViTDecoder3d)

from freevideo_engine.backends.mps_weights import LayerResidency, release_group
from freevideo_engine.macos_decode_tiles import TileDecoder, decode_clip


class TinyVAE(torch.nn.Module):
    _split_tiles = AutoencoderKLMiniMaxH3._split_tiles
    _stitch_tiles = AutoencoderKLMiniMaxH3._stitch_tiles
    _blend = AutoencoderKLMiniMaxH3._blend
    _decode_clip = AutoencoderKLMiniMaxH3._decode_clip

    def __init__(self):
        super().__init__()
        self.use_tiling = True
        self.spatial_compression_ratio = 2
        self.tile_sample_min_height = self.tile_sample_min_width = 8
        self.tile_sample_min_overlap_height = self.tile_sample_min_overlap_width = 2
        self.post_quant_conv = torch.nn.Conv3d(4, 4, 1)
        self.decoder = MiniMaxH3VideoViTDecoder3d(in_channels=4, out_channels=3,
            patch_size=2, patch_size_t=2, num_layers=3, num_attention_heads=2,
            attention_head_dim=32, num_register_tokens=2)
        with torch.no_grad():
            for block in self.decoder.transformer_blocks:
                block.scale1.normal_(mean=.3, std=.1)
                block.scale2.normal_(mean=.3, std=.1)
        self.eval().requires_grad_(False)


class DecodeTilesTests(unittest.TestCase):
    @torch.no_grad()
    def test_equations_preserve_original_shapes_precision_and_stitching(self):
        torch.manual_seed(1781)
        vae = TinyVAE()
        for shape in ((1, 4, 2, 3, 3), (1, 4, 3, 8, 9), (2, 4, 2, 5, 7)):
            z = torch.randn(shape)
            for dtype in (torch.float32, torch.bfloat16):
                with (torch.autocast('cpu', dtype=dtype, cache_enabled=False)
                      if dtype != torch.float32 else contextlib.nullcontext()):
                    expected = vae._decode_clip(z)
                    for group in (1, 2, 4, 7):
                        calls, batches = [], []
                        def apply(index, block, states):
                            calls.append((index, len(states)))
                            batches.extend(s['hidden'].shape[0] for s in states)
                            return [block(s['hidden'], s['rotary']) for s in states]
                        actual = decode_clip(vae, z, apply, group_tiles=group)
                        self.assertTrue(torch.equal(actual, expected), (shape, dtype, group))
                        self.assertTrue(all(batch == shape[0] for batch in batches))
                        self.assertTrue(all(1 <= count <= group for _, count in calls))
                        self.assertEqual([i for i, _ in calls], list(range(3)) * (len(calls) // 3))

    def test_invalid_groups_and_training_are_rejected(self):
        vae, z = TinyVAE(), torch.randn(1, 4, 2, 3, 3)
        with self.assertRaisesRegex(ValueError, 'inference'):
            decode_clip(vae, z, Mock(), group_tiles=4)
        with torch.no_grad():
            for group in (0, True, -1, 1.5):
                with self.assertRaises(ValueError):
                    decode_clip(vae, z, Mock(), group_tiles=group)
            with self.assertRaisesRegex(ValueError, 'lost a tile'):
                decode_clip(vae, z, lambda *a: [], group_tiles=2)
            vae.decoder.gradient_checkpointing = True
            with self.assertRaisesRegex(ValueError, 'inference'):
                decode_clip(vae, z, Mock(), group_tiles=4)

    @torch.no_grad()
    def compare_residency(self, device, *, pressure=False):
        torch.manual_seed(1782)
        with tempfile.TemporaryDirectory() as folder:
            vae = TinyVAE().to(device)
            z = torch.randn(1, 4, 2, 7, 9, device=device)
            backend = SimpleNamespace(device=device, synchronize=Mock(), empty_cache=Mock(),
                memory_info=lambda: ((1 if pressure else 8) * 2**30, 8 * 2**30))
            if device == 'mps':
                from freevideo_engine.backends import get_backend
                backend = get_backend('mps')
                backend.configure_budget(4 * 2**30, reserve_bytes=2 * 2**30)
            else:
                backend.make_offloader = lambda specs, **kw: LayerResidency(specs, backend=backend, **kw)
            original_method = vae._decode_clip.__func__
            with torch.autocast(device, dtype=torch.float16, cache_enabled=False):
                expected = vae._decode_clip(z)
                specs = []
                for index, block in enumerate(vae.decoder.transformer_blocks):
                    path = Path(folder) / f'block-{index}.safetensors'
                    save_file({k: v.cpu() for k, v in block.state_dict().items()}, path)
                    specs.append((block, path, '', ()))
                    release_group(block)
                loads = []
                for group in (1, 2, 4):
                    owner = TileDecoder(vae, backend, specs, group_tiles=group)
                    with self.assertRaisesRegex(RuntimeError, 'active request'):
                        owner._decode_clip(z)
                    with owner:
                        self.assertEqual(owner.spatial_compression_ratio, vae.spatial_compression_ratio)
                        actual = owner._decode_clip(z)
                        self.assertTrue(torch.equal(actual, expected), (device, group))
                        with self.assertRaisesRegex(RuntimeError, 'one request'):
                            owner.__enter__()
                    loads.append(owner.stats()['layer_loads'])
                    self.assertIsNone(owner.vae)
                    self.assertEqual(owner.specs, [])
                    self.assertIs(vae._decode_clip.__func__, original_method)
                    self.assertNotIn('_decode_clip', vae.__dict__)
                    self.assertTrue(all(p.is_meta for b in vae.decoder.transformer_blocks for p in b.parameters()))
                    self.assertTrue(all(not b._forward_pre_hooks and not b._forward_hooks
                                        for b in vae.decoder.transformer_blocks))
                self.assertEqual(loads, [18, 9, 6])
                owner = TileDecoder(vae, backend, specs)
                guard_calls = []
                with self.assertRaisesRegex(RuntimeError, 'injected'), owner:
                    def fail(*unused):
                        guard_calls.append(True)
                        if len(guard_calls) == 2:
                            raise RuntimeError('injected pressure on second tile')
                    hook = specs[0][0].register_forward_pre_hook(fail)
                    try:
                        owner._decode_clip(z)
                    finally:
                        hook.remove()
                self.assertIsNone(owner.vae)
                self.assertEqual(len(guard_calls), 2)
                self.assertEqual(owner.stats()['tile_forwards'], 1)
                self.assertTrue(all(p.is_meta for p in specs[0][0].parameters()))
                self.assertTrue(all(not b._forward_pre_hooks and not b._forward_hooks
                                    for b in vae.decoder.transformer_blocks))
                from freevideo_engine import macos_decode_tiles as tiles
                original_load = tiles.load_group
                def failed_read(*args, **kwargs):
                    original_load(*args, **kwargs)
                    raise OSError('injected weight read failure')
                owner = TileDecoder(vae, backend, specs)
                with patch.object(tiles, 'load_group', side_effect=failed_read), \
                        self.assertRaisesRegex(OSError, 'injected weight read'), owner:
                    owner._decode_clip(z)
                self.assertIsNone(owner.vae)
                self.assertTrue(all(p.is_meta for p in specs[0][0].parameters()))

    def test_cpu_real_files_exact_output_and_failure_cleanup(self):
        self.compare_residency('cpu')

    def test_cpu_one_active_layer_does_not_depend_on_optional_cache_admission(self):
        self.compare_residency('cpu', pressure=True)

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_native_real_files_exact_output_and_failure_cleanup(self):
        self.compare_residency('mps')

    def test_wrapper_validates_scope_before_any_weight_load(self):
        vae = TinyVAE()
        for group in (0, 5, True, 1.5):
            with self.assertRaises(ValueError):
                TileDecoder(vae, Mock(), [], group_tiles=group)
        vae.use_tiling = False
        with self.assertRaisesRegex(ValueError, 'tiled decoder'):
            TileDecoder(vae, Mock(), [])

    @torch.no_grad()
    def test_nonfinite_pixels_fail_before_stitching(self):
        vae, z = TinyVAE(), torch.randn(1, 4, 2, 3, 3)
        def corrupt(index, block, states):
            return [torch.full_like(s['hidden'], float('nan')) for s in states]
        with self.assertRaisesRegex(ValueError, 'nonfinite'):
            decode_clip(vae, z, corrupt, group_tiles=4)

    @torch.no_grad()
    def test_untiled_equations_still_use_original_decoder(self):
        vae, z = TinyVAE(), torch.randn(1, 4, 2, 3, 3)
        vae.use_tiling = False
        apply = Mock()
        self.assertTrue(torch.equal(decode_clip(vae, z, apply, group_tiles=4), vae._decode_clip(z)))
        apply.assert_not_called()


if __name__ == '__main__':
    unittest.main()
