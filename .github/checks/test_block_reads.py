"""The two ways of reading weight blocks on a real drive: around the system's cache, and through it."""
import ctypes
from contextlib import ExitStack
import errno
import os
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch


class Blocks(unittest.TestCase):
    pieces = 1          # how many read pieces the long tensor of the block takes

    def setUp(self):
        import torch
        from safetensors.torch import save_file
        from freevideo_engine import streamed_weights
        self.torch, self.module = torch, streamed_weights
        folder = tempfile.TemporaryDirectory(prefix='FreeVideo 直读 ', dir=os.environ.get('FREEVIDEO_TEST_DRIVE'))
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'block.safetensors'
        noise = torch.Generator().manual_seed(3)
        # One tensor longer than a piece, small ones of odd sizes beside it, and an end that is no whole sector.
        self.weights = {'0.big': torch.randint(-128, 127, (self.pieces * streamed_weights._READ_PIECE + 12345,), dtype=torch.int8, generator=noise),
                        '0.scale': torch.randn(333, generator=noise), '0.norm': torch.randn(77, generator=noise).to(torch.bfloat16),
                        '0.empty': torch.empty(0), '0.tail': torch.randint(-128, 127, (5001,), dtype=torch.int8, generator=noise)}
        save_file(self.weights, str(self.path))
        self.layout, sizes = [], {}
        for key, value in self.weights.items():
            at = sizes.get(value.dtype, 5)
            self.layout.append((None, key[2:], value.dtype, at, value.numel(), tuple(value.shape)))
            sizes[value.dtype] = at + value.numel()
        self.planes = {dtype: torch.zeros(count + 5, dtype=dtype) for dtype, count in sizes.items()}

    def source(self, **options):
        return self.module.SafetensorLayers([self.path], ['0.'], **{'host_views': True, 'beside_compute': True, **options})

    def staged(self, source, available, cached=False):
        for plane in self.planes.values():
            plane.zero_()
        with patch('freevideo_engine.system.system_memory', return_value=dict(available_bytes=available)), \
                patch.object(self.module, '_in_memory', return_value=cached):
            self.assertTrue(source.stage_into(0, self.layout, self.planes))
        for _, key, dtype, at, count, _ in self.layout:
            self.assertTrue(self.torch.equal(self.planes[dtype][at:at + count], self.weights['0.' + key].reshape(-1)), key)
        for plane in self.planes.values():
            self.assertFalse(bool(plane[:5].any()) or bool(plane[-5:].any()))


@unittest.skipUnless(os.name == 'nt', 'The real calls of Windows')
class OnWindows(Blocks):
    pieces = 32         # 256 MB: the clock of Windows moves in 16 ms, and a small block is read within one step of it

    def test_the_faster_way_is_found_out_with_the_reads_themselves(self):
        from freevideo_engine import read_choice
        with patch.dict(os.environ, FREEVIDEO_BLOCK_READS=''), patch.dict(read_choice._known, clear=True):
            source = self.source()
            with patch.object(self.module.SafetensorLayers, '_keeps_cached', return_value=False):
                for _ in range(12):
                    self.staged(source, 0)
        report = source.read_choice.report()
        print('reads of this drive:', report)
        self.assertIsNotNone(source.read_choice.chosen, report)

    def test_probed_and_the_same_bytes_while_memory_gets_tight_and_free_again(self):
        """With FV_TEST_SQUEEZE_MEMORY set, the middle phase really leaves this computer about 3 GB free."""
        from freevideo_engine import read_choice
        from freevideo_engine.system import system_memory
        with patch.dict(os.environ, FREEVIDEO_BLOCK_READS=''), patch.dict(read_choice._known, clear=True):
            source = self.source()
            with patch.object(self.module.SafetensorLayers, '_keeps_cached', return_value=False):
                for _ in range(12):
                    self.staged(source, 0)
                choice = source.read_choice
                self.assertIsNotNone(choice.chosen, choice.report())
                for phase in ('free', 'tight', 'free'):
                    held = None
                    if phase == 'tight' and os.environ.get('FV_TEST_SQUEEZE_MEMORY'):
                        held = bytearray(max(0, system_memory()['available_bytes'] - 3 * 2 ** 30))
                        held[::4096] = bytes([1]) * len(range(0, len(held), 4096))     # every page really taken
                    before = dict(choice.reads)
                    for _ in range(3 * read_choice.EVERY):
                        self.staged(source, 0)                                          # compares every byte
                    print(phase, 'squeezed' if held else '', choice.report())
                    del held
                    self.assertTrue(source.around_cache)
                    for way in (True, False):
                        self.assertGreater(choice.reads[way], before[way], (phase, choice.report()))

    def test_a_block_read_around_the_cache_has_the_bytes_of_the_file(self):
        source = self.source()
        with patch.object(self.module.SafetensorLayers, '_keeps_cached', return_value=False), \
                patch.object(self.module, 'open_file', side_effect=self.module.open_file) as opened:
            self.staged(source, 0)
        self.assertTrue(opened.called and all(call.args[1] for call in opened.call_args_list))
        self.assertTrue(source.around_cache)


if __name__ == '__main__':
    unittest.main()
