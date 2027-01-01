"""Native adapter factors use the same bounded residency as base weights."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import torch
from safetensors.torch import save_file

from freevideo_engine.backends.mps_weights import attach_lora, LayerResidency
from freevideo_engine.lora_online_cache import prepare
from freevideo_engine.media_request import digest
from freevideo_engine.model_folder import find


class Block(torch.nn.Module):
    def __init__(self, dtype):
        super().__init__()
        self.proj = torch.nn.Linear(4, 3, bias=False, dtype=dtype, device='meta')

    def forward(self, value):
        return self.proj(value)


class MPSLoRATests(unittest.TestCase):
    def fixture(self, root, *, refiner=False, dtype=torch.bfloat16, fp8=False):
        prefix = 'token_refiner.refiner_blocks.0.' if refiner else 'transformer_blocks.0.'
        name = prefix + 'proj'
        index = 'root' if refiner else 0
        label = 'root' if refiner else 'blocks/00'
        cache = root / 'base'
        file = cache / (label + '.safetensors')
        file.parent.mkdir(parents=True)
        weight = (torch.arange(12).reshape(3, 4) / 16).to(dtype)
        tensors = {name + '.weight': weight}
        if fp8:
            self.assertEqual(dtype, torch.bfloat16)
            tensors = {name + '.weight_fp8': weight.to(torch.float8_e4m3fn),
                       name + '.weight_scale': torch.ones(3)}
        save_file(tensors, file)
        manifest = dict(precision='fp8', total_bytes=file.stat().st_size,
            linears={name: dict(weight_shape=[3, 4], scale_shape=[3],
                               input_dtype=str(dtype).removeprefix('torch.'))},
            groups=[dict(group=label, file=label + '.safetensors', bytes=file.stat().st_size, sha256=digest(file))])
        (cache / 'manifest.json').write_text(json.dumps(manifest))
        a = torch.tensor([[1., -2., 3., 1.], [-1., 2., 0., 1.]], dtype=dtype)
        b = torch.tensor([[1., -1.], [2., .5], [-2., 1.]], dtype=dtype)
        adapter = root / 'adapter.safetensors'
        save_file({name + '.lora_A.weight': a, name + '.lora_B.weight': b}, adapter)
        row = dict(path=str(adapter), sha256=digest(adapter), bytes=adapter.stat().st_size)
        path, report = prepare(cache, [dict(row, strength=.5), dict(row, strength=-.25)])
        self.assertEqual(report['mode'], 'online')
        manifest = json.loads((path / 'manifest.json').read_text())
        block = Block(dtype).eval().requires_grad_(False)
        owner = block
        if refiner:
            owner = torch.nn.Module()
            owner.token_refiner = torch.nn.Module()
            owner.token_refiner.refiner_blocks = torch.nn.ModuleList([block])
        return owner, block, index, path, manifest, prefix, label, weight, a, b

    def compare(self, device):
        from freevideo_engine.backends import get_backend
        for refiner in (False, True):
            for dtype, fp8 in ((torch.float32, False), (torch.bfloat16, False), (torch.bfloat16, True)):
                with self.subTest(refiner=refiner, dtype=dtype, fp8=fp8), tempfile.TemporaryDirectory() as folder:
                    owner, block, index, cache, manifest, prefix, label, weight, a, b = self.fixture(
                        Path(folder), refiner=refiner, dtype=dtype, fp8=fp8)
                    # Attaching only reads the bounded header; factor payloads
                    # are fetched later by the real per-layer loader.
                    with patch('freevideo_engine.backends.mps_weights.open_tensors',
                               side_effect=AssertionError('No eager factor read')):
                        sidecar = attach_lora(owner, index, cache, manifest)
                    self.assertTrue(all(t.is_meta for t in block.buffers()))
                    backend = get_backend('mps') if device == 'mps' else SimpleNamespace(
                        device='cpu', synchronize=Mock(), empty_cache=Mock())
                    decoder = None
                    if device == 'mps' and fp8:
                        from freevideo_engine.backends.mps_fp8 import decode_weight
                        decoder = decode_weight
                    x = (torch.arange(529 * 4).reshape(529, 4).float() / 1024).to(device=device, dtype=dtype)
                    weight, a, b = (v.to(device) for v in (weight, a, b))
                    with torch.no_grad():
                        expected = torch.nn.functional.linear(x, weight)
                        # Both changes are summed before they are added, relative to the larger strength (.5, -.25).
                        both = torch.cat([a, a * -.5]), torch.cat([b, b], dim=1)
                        for start in range(0, len(x), 512):
                            expected[start:start + 512].add_(torch.nn.functional.linear(
                                torch.nn.functional.linear(x[start:start + 512], both[0]), both[1]), alpha=.5)
                        with LayerResidency([(block, [find(cache, manifest) / (label + '.safetensors'), sidecar], prefix, ())],
                                            manifest['linears'], backend, decoder=decoder) as residency:
                            for _ in range(2):
                                actual = block(x)
                                torch.testing.assert_close(actual, expected, rtol=0, atol=0)
                                self.assertTrue(all(v.is_meta for v in list(block.parameters()) + list(block.buffers())))
                            self.assertEqual(residency.stats()['layer_loads'], 2)
                            self.assertEqual(residency.stats()['largest_layer_bytes'],
                                (weight.numel() + 2 * (a.numel() + b.numel())) * weight.element_size())
                    self.assertFalse(block._forward_hooks)

    def test_reference_and_residency_cpu(self):
        self.compare('cpu')

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_reference_and_residency_mps(self):
        from freevideo_engine.backends import get_backend
        get_backend('mps').configure_budget(2**30, reserve_bytes=2 * 2**30)
        self.compare('mps')

    @torch.no_grad()
    def test_a_matrix_the_fastest_mode_replaces_after_its_lora_is_attached_runs_alone(self):
        from freevideo_engine.fast_tier_runtime import ReplacedLinear
        with tempfile.TemporaryDirectory() as folder:
            owner, block, index, cache, manifest, prefix, label, *_ = self.fixture(Path(folder))
            sidecar = attach_lora(owner, index, cache, manifest)
            matrix = torch.arange(12).reshape(3, 4).to(torch.bfloat16)
            block.proj = ReplacedLinear(matrix)
            backend = SimpleNamespace(device='cpu', synchronize=Mock(), empty_cache=Mock())
            value = torch.ones(2, 4, dtype=torch.bfloat16)
            with LayerResidency([(block, [find(cache, manifest) / (label + '.safetensors'), sidecar], prefix, ('proj.',))],
                                manifest['linears'], backend):
                torch.testing.assert_close(block(value), torch.nn.functional.linear(value, matrix), rtol=0, atol=0)

    @torch.no_grad()
    def test_failed_forward_releases_base_and_adapter_buffers(self):
        with tempfile.TemporaryDirectory() as folder:
            owner, block, index, cache, manifest, prefix, label, *_ = self.fixture(Path(folder))
            sidecar = attach_lora(owner, index, cache, manifest)
            backend = SimpleNamespace(device='cpu', synchronize=Mock(), empty_cache=Mock())
            block.forward = Mock(side_effect=RuntimeError('injected'))
            with LayerResidency([(block, [find(cache, manifest) / (label + '.safetensors'), sidecar], prefix, ())],
                                manifest['linears'], backend) as residency:
                with self.assertRaisesRegex(RuntimeError, 'injected'):
                    block(torch.ones(1, 4, dtype=torch.bfloat16))
                self.assertIsNone(residency.active)
                self.assertTrue(all(v.is_meta for v in list(block.parameters()) + list(block.buffers())))

    @torch.no_grad()
    def test_partial_factor_load_failure_releases_already_loaded_tensors(self):
        from freevideo_engine.backends import mps_weights
        with tempfile.TemporaryDirectory() as folder:
            owner, block, index, cache, manifest, prefix, label, *_ = self.fixture(Path(folder))
            sidecar = attach_lora(owner, index, cache, manifest)
            backend = SimpleNamespace(device='cpu', synchronize=Mock(), empty_cache=Mock())
            original, loaded = mps_weights._bind, []
            def bind(module, name, value):
                if not value.is_meta:
                    if name.endswith('.b'):
                        raise MemoryError('factor upload')
                    loaded.append(name)
                return original(module, name, value)
            with patch.object(mps_weights, '_bind', side_effect=bind), \
                    LayerResidency([(block, [find(cache, manifest) / (label + '.safetensors'), sidecar], prefix, ())],
                                   manifest['linears'], backend) as residency:
                with self.assertRaisesRegex(MemoryError, 'factor upload'):
                    block(torch.ones(1, 4, dtype=torch.bfloat16))
                self.assertTrue(loaded)
                self.assertIsNone(residency.active)
                self.assertEqual(residency.loads, 0)
                self.assertTrue(all(v.is_meta for v in list(block.parameters()) + list(block.buffers())))
            self.assertFalse(block._forward_hooks)
            self.assertFalse(block._forward_pre_hooks)

    def test_extra_or_missing_factors_fail_without_partial_binding(self):
        from freevideo_engine.tensor_io import open_tensors
        for extra in (False, True):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as folder:
                owner, block, index, cache, manifest, *_ = self.fixture(Path(folder))
                spec = manifest['online_lora']['blocks'][str(index)]
                path = cache / spec['file']
                with open_tensors(path) as source:
                    values = {name: source.get_tensor(name).clone() for name in source.keys()}
                if extra:
                    values['unexpected'] = torch.ones(1)
                else:
                    values.pop(next(iter(values)))
                save_file(values, path)
                next(r for r in manifest['groups'] if r['file'] == spec['file'])['bytes'] = path.stat().st_size
                with self.assertRaisesRegex(ValueError, 'Native LoRA factor'):
                    attach_lora(owner, index, cache, manifest)
                self.assertFalse(hasattr(block.proj, '_freevideo_lora'))

    def test_no_adapter_keeps_forward_and_storage_unchanged(self):
        block = Block(torch.bfloat16)
        original = block.proj.forward.__func__
        self.assertIsNone(attach_lora(block, 0, Path('/unused'), {}))
        self.assertIs(block.proj.forward.__func__, original)
        self.assertFalse(list(block.buffers()))

    def test_invalid_rank_or_scale_fails_before_binding(self):
        for key, value in (('rank', 3), ('scale', float('nan'))):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as folder:
                owner, block, index, cache, manifest, *_ = self.fixture(Path(folder))
                spec = manifest['online_lora']['blocks'][str(index)]
                next(iter(spec['modules'].values()))[0][key] = value
                with self.assertRaisesRegex(ValueError, 'Native LoRA|native LoRA'):
                    attach_lora(owner, index, cache, manifest)
                self.assertFalse(hasattr(block.proj, '_freevideo_lora'))


if __name__ == '__main__':
    unittest.main()
