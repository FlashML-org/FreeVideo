"""MPS import ordering, strict sharing and native buffer ownership."""
import gc
import sys
import types
import unittest
from unittest.mock import Mock, patch

import torch

from freevideo_engine.backends.mps_mlx_attention import to_mlx, to_mlx_many, to_torch


class ImportTests(unittest.TestCase):
    def test_batch_prepares_every_copy_then_fences_once(self):
        events = []
        tensors = []
        for i in range(3):
            t = Mock(device=types.SimpleNamespace(type='mps'), requires_grad=False)
            t.is_contiguous.return_value = False
            t.contiguous.side_effect = lambda i=i: events.append(('prepare', i)) or i
            tensors.append(t)
        mx = types.ModuleType('mlx.core')
        mx.from_dlpack = Mock(side_effect=lambda v, **kw: events.append(('import', v)) or v)
        with patch.dict(sys.modules, {'mlx': types.ModuleType('mlx'), 'mlx.core': mx}), \
                patch.object(torch.mps, 'synchronize', side_effect=lambda: events.append('wait')), \
                torch.no_grad():
            self.assertEqual(to_mlx_many(iter(tensors)), (0,1,2))
            self.assertEqual(events, [('prepare',0),('prepare',1),('prepare',2),'wait',
                                      ('import',0),('import',1),('import',2)])
            events.clear()
            tensors[-1].requires_grad = True
            with self.assertRaisesRegex(ValueError, 'no-grad'):
                to_mlx_many(tensors)
            self.assertEqual(events, [])
            self.assertEqual(to_mlx_many(()), ())
            self.assertEqual(events, [])

    def test_prepare_then_wait_then_share_without_copy_fallback(self):
        events = []
        prepared = object()
        tensor = Mock(device=types.SimpleNamespace(type='mps'), requires_grad=False)
        tensor.is_contiguous.return_value = False
        tensor.contiguous.side_effect = lambda: events.append('prepare') or prepared
        mx = types.ModuleType('mlx.core')
        mx.from_dlpack = Mock(side_effect=lambda value, **kw: events.append('import') or value)
        with patch.dict(sys.modules, {'mlx': types.ModuleType('mlx'), 'mlx.core': mx}), \
                patch.object(torch.mps, 'synchronize', side_effect=lambda: events.append('wait')), \
                torch.no_grad():
            self.assertIs(to_mlx(tensor), prepared)
            self.assertEqual(events, ['prepare', 'wait', 'import'])
            mx.from_dlpack.assert_called_once_with(prepared, copy=False)
            mx.from_dlpack.side_effect = BufferError('cannot share')
            with self.assertRaisesRegex(BufferError, 'cannot share'):
                to_mlx(tensor)

    def test_autograd_inputs_are_rejected_before_preparation(self):
        tensor = Mock(device=types.SimpleNamespace(type='mps'), requires_grad=False)
        with patch.dict(sys.modules, {'mlx': types.ModuleType('mlx'), 'mlx.core': types.ModuleType('mlx.core')}):
            with torch.enable_grad(), self.assertRaisesRegex(ValueError, 'no-grad'):
                to_mlx(tensor)
            tensor.requires_grad = True
            with torch.no_grad(), self.assertRaisesRegex(ValueError, 'no-grad'):
                to_mlx(tensor)
        tensor.contiguous.assert_not_called()

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    @torch.no_grad()
    def test_native_alias_and_producer_lifetime_after_cache_clear(self):
        import mlx.core as mx
        for dtype in (torch.bfloat16, torch.float32):
            for form in ('contiguous', 'offset', 'strided'):
                with self.subTest(dtype=dtype, form=form):
                    base = (torch.arange(256*6*128) % 7).reshape(256,6,128).to('mps', dtype=dtype)
                    value = base if form == 'contiguous' else base[11:73] if form == 'offset' else base[::2,1:5:2]
                    expected = value.cpu()
                    imported = to_mlx(value)
                    self.assertTrue(torch.equal(to_torch(imported, 'mps').cpu(), expected))
                    del imported
                    prepared = value.contiguous()
                    shared = to_mlx(prepared)
                    mx.eval(shared)
                    mx.synchronize()
                    prepared.add_(1)
                    torch.mps.synchronize()
                    expected = prepared.cpu()
                    self.assertTrue(torch.equal(to_torch(shared, 'mps').cpu(), expected))
                    shape = prepared.shape
                    del prepared, value, base
                    mx.synchronize()
                    torch.mps.synchronize()
                    gc.collect()
                    mx.clear_cache()
                    torch.mps.empty_cache()
                    churn = [torch.full(shape, -5., device='mps', dtype=dtype) for _ in range(8)]
                    torch.mps.synchronize()
                    self.assertTrue(torch.equal(to_torch(shared, 'mps').cpu(), expected))
                    del churn, shared

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    @torch.no_grad()
    def test_native_windows_match_the_original_copy_import(self):
        import mlx.core as mx
        from freevideo_engine.backends import mps_mlx_attention as attention
        from freevideo_engine.macos_vdn import activate
        activate()
        from src.models.sequence_layout import SequenceLayout
        from src.models.softmax_attention import window_bounds

        def copied(tensor):
            prepared = tensor.contiguous()
            torch.mps.synchronize()
            return mx.array(torch.utils.dlpack.to_dlpack(prepared))

        layout = SequenceLayout(73,13,7,6,frame_height=2,frame_width=3,text_start=4,text_len=5)
        bounds = window_bounds(7,radius=1,chunk=3)
        generator = torch.Generator().manual_seed(780)
        for dtype in (torch.bfloat16, torch.float32):
            q, k, v = (torch.randn(73,3,128,generator=generator).to('mps',dtype=dtype) for _ in range(3))
            originals = tuple(t.cpu() for t in (q,k,v))
            for anchor in ('none','columns','rows','both'):
                for batch in (1<<20,64<<20):
                    with self.subTest(dtype=dtype, anchor=anchor, batch=batch):
                        policy = attention.MLXWindowAttention(batch_bytes=batch)
                        with patch.object(attention, 'to_mlx_many', lambda values: tuple(copied(t) for t in values)):
                            expected = policy(q,k,v,layout,bounds,128**-.5,anchor).cpu()
                        actual = policy(q,k,v,layout,bounds,128**-.5,anchor).cpu()
                        repeated = policy(q,k,v,layout,bounds,128**-.5,anchor).cpu()
                        self.assertTrue(torch.equal(actual,expected))
                        self.assertTrue(torch.equal(actual,repeated))
                        self.assertTrue(bool(actual.isfinite().all()))
                        self.assertEqual(policy.backend_calls['window_mlx'],3)
                        self.assertTrue(all(torch.equal(t.cpu(),old) for t,old in zip((q,k,v),originals)))

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    @torch.no_grad()
    def test_native_batch_matches_serial_import_with_pending_strided_copies(self):
        import mlx.core as mx
        for dtype in (torch.bfloat16, torch.float32):
            tensors = tuple((torch.arange(31*7*128).reshape(31,7,128).to('mps',dtype=dtype)
                             + i)[::2,1:5:2] for i in range(3))
            expected = tuple(t.cpu() for t in tensors)
            shared = to_mlx_many(tensors)
            del tensors
            gc.collect()
            torch.mps.empty_cache()
            for value, old in zip(shared, expected):
                self.assertTrue(torch.equal(to_torch(value, 'mps').cpu(), old))
            mx.synchronize()


if __name__ == '__main__':
    unittest.main()
