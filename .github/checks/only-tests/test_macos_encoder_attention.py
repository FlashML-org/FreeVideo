from contextlib import redirect_stdout
import io
import json
import math
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import torch

from freevideo_engine import macos_encoder_attention as attention


def basic(q, k, v, heads, mask=None, *, skip_reshape=True, enable_gqa=False):
    batch, _, _, dim = q.shape
    if enable_gqa:
        k, v = (x.repeat_interleave(heads // x.shape[1], dim=1) for x in (k, v))
    q, k, v = (x.reshape(batch * heads, -1, dim) for x in (q, k, v))
    scores = torch.einsum('b i d, b j d -> b i j', q, k) * dim ** -.5
    if mask is not None:
        scores.add_(mask.reshape(1, -1, *mask.shape[-2:]).expand(batch, heads, -1, -1)
                    .reshape(-1, *mask.shape[-2:]))
    result = torch.einsum('b i j, b j d -> b i d', scores.softmax(-1), v)
    return result.reshape(batch, heads, -1, dim).transpose(1, 2).reshape(batch, -1, heads * dim)


def boundary(heads):
    return math.isqrt(attention.FULL_ATTENTION_MAX_BYTES // (heads * 4))


class EncoderNumericsTests(unittest.TestCase):
    def compare(self, device):
        generator = torch.Generator().manual_seed(174)
        with torch.no_grad():
            for heads, kv_heads, dim in ((16, 16, 72), (64, 8, 128)):
                for n in (17, 33):
                    q, k, v = [torch.randn(1, n, h, dim, generator=generator).to(device).transpose(1, 2)
                               for h in (heads, kv_heads, kv_heads)]
                    causal = torch.full((n, n), torch.finfo(q.dtype).min / 4, device=device).triu_(1)
                    padded = causal[None, None].clone()
                    padded[..., -3:] += torch.finfo(q.dtype).min / 4
                    masks = (None,) if kv_heads == heads else (causal, padded, padded.expand(1, heads, n, n),
                                                              padded[..., :1, :])
                    for mask in masks:
                        expected = basic(q, k, v, heads, mask, enable_gqa=kv_heads != heads)
                        before = [x.clone() for x in (q, k, v)]
                        if mask is not None:
                            old_mask = mask.clone()
                        for rows in (1, 7, n - 1, n):
                            calls = []
                            def record(q, k, v, h, **kwargs):
                                calls.append((q.shape[2], k.shape[2], h))
                                if kv_heads != heads:
                                    self.assertEqual(k.stride(1), 0)
                                    self.assertEqual(v.stride(1), 0)
                                    # Same flattening as attention_basic: still an allocation-free view.
                                    self.assertEqual(k.reshape(h, n, dim).data_ptr(), k.data_ptr())
                                return basic(q, k, v, h, **kwargs)
                            actual = attention.sliced_basic(q, k, v, heads, rows, record,
                                mask=mask, enable_gqa=kv_heads != heads)
                            torch.testing.assert_close(actual, expected, rtol=2e-5, atol=2e-6)
                            self.assertTrue(all(r <= rows and keys == n for r, keys, h in calls))
                            self.assertEqual(sum(r * h for r, _, h in calls), n * heads)
                        for x, old in zip((q, k, v), before):
                            self.assertTrue(torch.equal(x, old))
                        if mask is not None:
                            self.assertTrue(torch.equal(mask, old_mask))

    def test_cpu_numerics_gqa_masks_complete_keys_tail_and_input_immutability(self):
        with patch('torch.mps.synchronize') as sync:
            self.compare('cpu')
        sync.assert_not_called()

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_native_mps_numerics(self):
        from freevideo_engine.backends import get_backend
        backend = get_backend('mps')
        backend.configure_budget(2**30, reserve_bytes=2 * 2**30)
        try:
            self.compare('mps')
        finally:
            backend.synchronize()
            backend.empty_cache()

    def test_invalid_contract_and_gradients_fail(self):
        q = torch.zeros(1, 16, 3, 72)
        with self.assertRaisesRegex(RuntimeError, 'without gradients'):
            attention.sliced_basic(q, q, q, 16, 1, basic)
        with torch.no_grad():
            for bad in (q.half(), q.squeeze(0), q.expand(2, -1, -1, -1)):
                with self.assertRaises(ValueError):
                    attention.sliced_basic(bad, bad, bad, 16, 1, basic)
            with self.assertRaisesRegex(ValueError, 'additive'):
                attention.sliced_basic(q, q, q, 16, 1, basic, mask=torch.ones(3, 3, dtype=torch.bool))


class EncoderPlanTests(unittest.TestCase):
    def test_pool_scale_raises_both_limits(self):
        small = attention.plan(5201, 64, 128, 8)
        self.assertEqual(small['mode'], 'sliced')
        self.assertEqual(attention.plan(5201, 64, 128, 8, 10)['mode'], 'sliced')
        large = attention.plan(5201, 64, 128, 8, 11)
        self.assertEqual((large['mode'], large['query_rows']), ('full', 5201))
        self.assertGreater(attention.slice_plan(5201, 64, 128, 8, 8)['query_rows'],
                           attention.slice_plan(5201, 64, 128, 8)['query_rows'])
        self.assertEqual(attention.plan(5201, 64, 128, 8, 1), small)

    def test_bytes_threshold_and_explicit_working_bound(self):
        for heads, kv, dim in ((16, 16, 72), (64, 8, 128)):
            for n in (1, boundary(heads), boundary(heads) + 1, 2040, 2670, 3056, 4032):
                p = attention.plan(n, heads, dim, kv)
                self.assertEqual(p['full_matrix_bytes'], heads * n * n * 4)
                self.assertEqual(p['mode'], 'full' if p['full_matrix_bytes'] <= attention.FULL_ATTENTION_MAX_BYTES else 'sliced')
                if p['mode'] == 'full':
                    self.assertEqual(p['query_rows'], n)
                    self.assertEqual(p['head_groups'], 1)
                sliced = attention.slice_plan(n, heads, dim, kv)
                rows, groups = sliced['query_rows'], sliced['head_groups']
                estimate = n * heads * dim * 4 + 2 * (heads // groups) * rows * (n + dim) * 4
                self.assertEqual(sliced['slice_working_bytes'], estimate)
                self.assertLessEqual(estimate, attention.SLICE_WORKING_BYTES)
                self.assertGreaterEqual(rows, 1)
                if rows < (n + 1) // 2:
                    self.assertGreater(estimate + 2 * (heads // groups) * (n + dim) * 4,
                                       attention.SLICE_WORKING_BYTES)

    def test_both_constants_parameterize_plan_and_minimum_one_row(self):
        with patch.object(attention, 'FULL_ATTENTION_MAX_BYTES', 16 * 20**2 * 4), \
                patch.object(attention, 'SLICE_WORKING_BYTES', 1):
            self.assertEqual(attention.plan(20, 16, 72)['mode'], 'full')
            p = attention.plan(21, 16, 72)
            self.assertEqual(p['mode'], 'sliced')
            self.assertEqual(p['query_rows'], 1)
            self.assertGreater(p['minimum_slice_bytes'], attention.SLICE_WORKING_BYTES)


class EncoderHookTests(unittest.TestCase):
    """The hooks on the FreeVideo text encoder's attention layers, run on the CPU with the MPS check lifted."""

    def fixture(self):
        class Attention(torch.nn.Module):
            def __init__(self, heads, kv, dim):
                super().__init__()
                self.heads, self.kv_heads, self.head_dim = heads, kv, dim
                self.qkv = SimpleNamespace(out_features=3 * heads * dim)
                self.attention = None
        vision = [Attention(16, 16, 72), Attention(16, 16, 72)]
        language = [Attention(64, 8, 128), Attention(64, 8, 128)]
        model = SimpleNamespace(visual=SimpleNamespace(blocks=[SimpleNamespace(attn=m) for m in vision]),
                                model=SimpleNamespace(layers=[SimpleNamespace(self_attn=m) for m in language]))
        return vision, language, SimpleNamespace(module=model)

    def installed(self, pool_bytes=None):
        vision, language, encoder = self.fixture()
        stats, handles = attention.install(encoder, pool_bytes)
        self.addCleanup(lambda: [h.remove() for h in handles])
        patcher = patch.object(attention, 'require_mps')
        patcher.start()
        self.addCleanup(patcher.stop)
        return vision, language, stats, handles

    def tensors(self, heads, kv, n, dim=None, seed=3):
        generator = torch.Generator().manual_seed(seed)
        dim = dim or (72 if heads == 16 else 128)
        return [torch.randn(1, h, n, dim, generator=generator) for h in (heads, kv, kv)]

    def test_language_attention_matches_causal_attention_whole_and_sliced(self):
        from freevideo_engine.text_encoder.model import causal_attention
        vision, language, stats, _ = self.installed()
        q, k, v = self.tensors(64, 8, 33)
        expected = causal_attention(q, k, v)
        with torch.inference_mode(), redirect_stdout(io.StringIO()):
            torch.testing.assert_close(language[0].attention(q, k, v), expected, rtol=1e-4, atol=1e-5)
            with patch.object(attention, 'FULL_ATTENTION_MAX_BYTES', 1), patch.object(attention, 'SLICE_WORKING_BYTES', 1):
                torch.testing.assert_close(language[1].attention(q, k, v, None), expected, rtol=1e-4, atol=1e-5)
        self.assertEqual((stats['full_calls'], stats['sliced_calls']), (1, 1))

    def test_vision_attention_runs_each_segment_alone_whole_and_sliced(self):
        vision, language, stats, _ = self.installed()
        q, k, v = self.tensors(16, 16, 29)
        segments = [17, 12]
        expected = [torch.nn.functional.scaled_dot_product_attention(a, b, c) for a, b, c in
                    zip(q.split(segments, 2), k.split(segments, 2), v.split(segments, 2))]
        with torch.inference_mode(), redirect_stdout(io.StringIO()):
            for limit in (None, 1):
                with patch.object(attention, 'FULL_ATTENTION_MAX_BYTES', limit or attention.FULL_ATTENTION_MAX_BYTES):
                    actual = vision[0].attention(q, k, v, segments)
                self.assertEqual([part.shape for part in actual], [part.shape for part in expected])
                for part, reference in zip(actual, expected):
                    torch.testing.assert_close(part, reference, rtol=1e-4, atol=1e-5)
        self.assertEqual((stats['full_calls'], stats['sliced_calls']), (2, 2))

    def test_admitted_pool_controls_full_and_sliced_dispatch_and_statistics(self):
        for scale in (1, 2, 8, 11):
            with self.subTest(scale=scale):
                vision, language, stats, _ = self.installed(scale * 3 * 2**30)
                self.assertEqual(stats['pool_scale'], scale)
                self.assertEqual(stats['full_attention_max_bytes'], scale * 640 * 2**20)
                self.assertEqual(stats['slice_working_bytes'], scale * 256 * 2**20)
                with redirect_stdout(io.StringIO()), \
                        patch.object(attention, 'sliced_basic', return_value=Mock()) as run, \
                        patch.object(attention, 'attention_basic', return_value=Mock()), \
                        patch.object(attention, 'causal_mask'), \
                        patch('freevideo_engine.backends.mps.MPSBackend.memory_info',
                              side_effect=AssertionError('no per-call admission')):
                    for module, kind, tokens in ((vision[0], 'vision', 4032), (language[0], 'language', 5201)):
                        q = SimpleNamespace(shape=(1, module.heads, tokens, 72 if kind == 'vision' else 128),
                                            dtype=torch.float32, device=None)
                        k = SimpleNamespace(shape=(1, module.heads if kind == 'vision' else 8, tokens, q.shape[3]))
                        if kind == 'vision':
                            q.split = k.split = lambda *a, **kw: [q]
                            q.contiguous = lambda: q
                            module.attention(q, q, q, [tokens])
                        else:
                            module.attention(q, k, k)
                        full = (kind == 'vision' and scale >= 2) or scale >= 11
                        if not full:
                            rows = run.call_args.args[4]
                            self.assertGreaterEqual(rows, 1)
                            self.assertLess(rows, tokens)
                            group = module.heads if kind == 'vision' else module.heads // 8
                            working = tokens * module.heads * q.shape[3] * 4 + 2 * group * rows * (tokens + q.shape[3]) * 4
                            self.assertLessEqual(working, stats['slice_working_bytes'])
                            if kind == 'language' and scale == 8:
                                self.assertEqual(rows, 2601)
                    self.assertEqual([p['mode'] for p in stats['plans']],
                                     ['full' if scale >= 2 else 'sliced', 'full' if scale >= 11 else 'sliced'])
                    self.assertEqual(stats['full_calls'], int(scale >= 2) + int(scale >= 11))
                    self.assertEqual(stats['sliced_calls'], 2 - stats['full_calls'])

    def test_events_once_per_shape_and_hooks_removed(self):
        vision, language, stats, handles = self.installed()
        output = io.StringIO()
        q, k, v = self.tensors(64, 8, 9)
        with torch.inference_mode(), redirect_stdout(output):
            for module in language * 2:
                module.attention(q, k, v)
            vision[0].attention(*self.tensors(16, 16, 9), [9])
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([r['event'] for r in events], ['encoder_language_attention', 'encoder_vision_attention'])
        self.assertEqual(len(stats['plans']), 2)
        self.assertEqual(set(stats), {'full_calls', 'sliced_calls', 'slices', 'plans', 'full_attention_max_bytes',
                                     'slice_working_bytes', 'kernel', 'pool_scale'})
        for handle in handles:
            handle.remove()
        self.assertTrue(all(m.attention is None for m in vision + language))

    def test_the_causal_mask_is_built_once_per_shape_across_layers(self):
        vision, language, stats, _ = self.installed()
        q, k, v = self.tensors(64, 8, 9)
        with torch.inference_mode(), redirect_stdout(io.StringIO()), \
                patch.object(attention, 'causal_mask', wraps=attention.causal_mask) as build:
            for module in language * 3:
                module.attention(q, k, v)
            self.assertEqual(build.call_count, 1)
            language[0].attention(*(x[:, :, :5] for x in (q, k, v)))
            self.assertEqual(build.call_count, 2)

    def test_changed_threshold_is_respected(self):
        vision, language, stats, _ = self.installed()
        q, k, v = self.tensors(64, 8, 21)
        with torch.inference_mode(), redirect_stdout(io.StringIO()), \
                patch.object(attention, 'FULL_ATTENTION_MAX_BYTES', 64 * 20**2 * 4):
            language[0].attention(*(x[:, :, :20] for x in (q, k, v)))
            language[0].attention(q, k, v)
        self.assertEqual((stats['full_calls'], stats['sliced_calls']), (1, 1))

    def test_invalid_pool_leaves_attention_hooks_uninstalled(self):
        for pool in (0, -1, True, 3.5, '3'):
            vision, language, encoder = self.fixture()
            with self.subTest(pool=pool), self.assertRaisesRegex(ValueError, 'positive encoder pool'):
                attention.install(encoder, pool)
            self.assertTrue(all(m.attention is None for m in vision + language))

    def test_wrong_geometry_is_rejected_and_partial_install_failure_removes_every_hook(self):
        vision, language, encoder = self.fixture()
        language[0].kv_heads = 4
        with self.assertRaisesRegex(ValueError, 'pinned H3'):
            attention.install(encoder)
        language[0].kv_heads = 8

        class Failing(type(language[1])):
            def __setattr__(self, name, value):
                if name == 'attention' and value is not None:
                    raise RuntimeError('fixture')
                super().__setattr__(name, value)
        language[1].__class__ = Failing
        with self.assertRaisesRegex(RuntimeError, 'fixture'):
            attention.install(encoder)
        self.assertTrue(all(m.attention is None for m in vision + language))

    def test_basic_kernel_matches_scaled_dot_product_attention_with_grouped_keys(self):
        q, k, v = self.tensors(64, 8, 17)
        mask = attention.causal_mask(17, torch.float32, 'cpu')
        actual = attention.attention_basic(q, k, v, 64, mask, enable_gqa=True)
        expected = torch.nn.functional.scaled_dot_product_attention(q, k, v, is_causal=True, enable_gqa=True)
        torch.testing.assert_close(actual, expected.transpose(1, 2).reshape(1, 17, -1), rtol=1e-4, atol=1e-5)


if __name__ == '__main__':
    unittest.main()
