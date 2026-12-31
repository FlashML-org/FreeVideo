"""H3 read through the usual whole weights and one change file is the published H3, byte for byte, and those stay as they are."""
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest

import torch
from safetensors.torch import load_file, save_file

from freevideo_engine import model_folder, shared_reading, weight_delta, weight_own
from freevideo_engine.media_request import digest
from freevideo_engine.weight_upgrade import FORMAT, HEAD, Damaged, official

ROOT, BLOCK = 'root.safetensors', 'blocks/00.safetensors'


def change_to(whole, published, files, path):
    """Write the one file that leads from the weight files in `whole` to those in `published`, as it is published for H3."""
    tensors = {}
    for file in files:
        before = {official(name): value for name, value in load_file(whole / file).items()}
        raw = (published / file).read_bytes()
        tensors[HEAD + file] = torch.frombuffer(bytearray(raw[8:8 + struct.unpack('<Q', raw[:8])[0]]), dtype=torch.uint8)
        for name, value in load_file(published / file).items():
            if value.dtype == torch.int8:
                if not torch.equal(value, before[name]):
                    tensors.update({'%s.%s' % (name, part): some for part, some in weight_delta.encode(value - before[name]).items()})
            elif not torch.equal(value, before[name]):
                tensors[name] = value
    path.parent.mkdir(parents=True, exist_ok=True)
    save_file(tensors, path, metadata=dict(format=FORMAT))
    return path


class WeightOwnTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.whole, self.published, self.folder = (self.root / name for name in ('whole', 'published', 'h3'))
        torch.manual_seed(1)
        self.tensors = {}
        for file, layer in ((ROOT, 'token_refiner.refiner_blocks.0'), (BLOCK, 'transformer_blocks.0')):
            before = {layer + '.attn.orig.to_k.weight_int8': torch.randint(-128, 128, (40, 30), dtype=torch.int8),
                      layer + '.ff.weight_int8': torch.randint(-128, 128, (9, 9), dtype=torch.int8),
                      layer + '.attn.orig.to_k.weight_scale': torch.rand(1, 40), layer + '.norm.weight': torch.rand(7).bfloat16(),
                      layer + '.attn.linear_attention.up.weight': torch.rand(9)}
            after = {official(name): value.clone() for name, value in before.items() if 'linear_attention' not in name}
            after[layer + '.attn.to_k.weight_int8'] += torch.where(torch.rand(40, 30) < .1, torch.randint(-3, 4, (40, 30)), 0).to(torch.int8)
            after[layer + '.attn.to_k.weight_scale'] *= 1.01
            self.tensors[file] = after
            for place, values, notice in ((self.whole, before, 'one'), (self.published, after, 'another notice')):
                (place / file).parent.mkdir(parents=True, exist_ok=True)
                save_file(values, place / file, metadata=dict(notice=notice))
        self.change = change_to(self.whole, self.published, self.tensors, self.root / 'up' / 'change.safetensors')
        self.hashes = {file: digest(self.whole / file) for file in self.tensors}
        self.manifest(self.hashes)
        self.folder.mkdir()
        model_folder.share(self.folder, self.whole, self.change, self.hashes, change_sha256=digest(self.change))

    def manifest(self, hashes):
        (self.whole / 'manifest.json').write_text(json.dumps(dict(groups=[dict(file=file, sha256=sha256) for file, sha256 in hashes.items()])))

    def test_every_tensor_is_the_published_one_and_nothing_else_is_named(self):
        before = {path: (path.stat().st_mtime_ns, digest(path)) for path in self.whole.rglob('*.safetensors')}
        places = shared_reading.Places(self.folder)
        for file, tensors in self.tensors.items():
            self.assertEqual(set(weight_own.layout(*places.of(file), file)), set(tensors))        # what only the whole one has is not read
            for name, value in tensors.items():
                self.assertTrue(torch.equal(places.tensor(file, name), value), name)
        self.assertEqual({path: (path.stat().st_mtime_ns, digest(path)) for path in self.whole.rglob('*.safetensors')}, before)
        self.assertEqual(sorted(path.name for path in self.whole.rglob('*') if path.is_file()), ['00.safetensors', 'manifest.json', 'root.safetensors'])

    def test_another_whole_file_is_refused_and_never_changed_into_noise(self):
        other = dict(load_file(self.whole / BLOCK))
        other['transformer_blocks.0.ff.weight_int8'] = other['transformer_blocks.0.ff.weight_int8'] + 1
        good = (self.whole / BLOCK).read_bytes()
        save_file(other, self.whole / BLOCK, metadata=dict(notice='one'))           # as many bytes as before
        self.assertEqual((self.whole / BLOCK).stat().st_size, len(good))
        for changed in (False, True):       # its manifest still says the old one, or knows the new one
            self.manifest(dict(self.hashes, **{BLOCK: digest(self.whole / BLOCK)}) if changed else self.hashes)
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, 'Incomplete prepared weights'):
                shared_reading.Places(self.folder).of(BLOCK)
        self.assertTrue(shared_reading.Places(self.folder).of(ROOT))
        (self.whole / BLOCK).write_bytes(good)              # written anew, and the same: read once, then known again
        self.manifest(self.hashes)
        self.assertEqual(shared_reading.Places(self.folder).of(BLOCK), [self.whole / BLOCK, self.change])
        self.assertEqual(model_folder.shared(self.folder)['files'][BLOCK]['written'], (self.whole / BLOCK).stat().st_mtime_ns)

    def test_a_change_that_is_gone_cut_or_another_one_is_refused(self):
        good = self.change.read_bytes()
        for name, bytes_ in (('gone', None), ('cut', good[:-9]), ('another', good[:-1] + bytes([good[-1] ^ 1]))):
            if bytes_ is None:
                self.change.unlink()
            else:
                self.change.write_bytes(bytes_)
            with self.subTest(name), self.assertRaisesRegex(ValueError, 'Incomplete prepared weights'):
                shared_reading.Places(self.folder).of(BLOCK)
        self.change.write_bytes(good)
        self.assertEqual(len(shared_reading.Places(self.folder).of(BLOCK)), 2)

    def test_a_change_for_weights_of_other_shapes_or_of_a_later_format_is_said(self):
        tensors = load_file(self.change)
        for name, more, message in (('format', dict(metadata=dict(format='a later one')), 'this version reads'),
                                    ('cut', None, 'Not a weight file')):
            path = self.root / (name + '.safetensors')
            save_file(tensors, path, **(more or {}))
            if more is None:
                path.write_bytes(path.read_bytes()[:20])
            with self.subTest(name), self.assertRaisesRegex(Damaged, message):
                weight_own.layout(self.whole / BLOCK, path, BLOCK)
        with self.assertRaisesRegex(Damaged, 'other weights'):
            weight_own.layout(self.whole / ROOT, self.change, BLOCK)
        with self.assertRaisesRegex(Damaged, 'does not reach'):
            weight_own.layout(self.whole / BLOCK, self.change, 'blocks/07.safetensors')

    def test_the_header_of_the_change_is_read_once_for_all_layers(self):
        weight_own._head.cache_clear()
        for _ in range(3):
            self.assertEqual(set(weight_own.own_changes(self.change, 'transformer_blocks.0.')), {'attn.to_k.weight_int8'})
        self.assertEqual(weight_own._head.cache_info().misses, 1)
        self.assertEqual(weight_own.changes_bytes(self.change, 'transformer_blocks.0.'),
                         sum(value.numel() * value.element_size() for value in weight_own.own_changes(self.change, 'transformer_blocks.0.')['attn.to_k.weight_int8'][0].values()))
        info = os.stat(self.change)
        os.utime(self.change, ns=(info.st_atime_ns, info.st_mtime_ns + 10**9))      # another one by its time
        weight_own.changes_bytes(self.change, '')
        self.assertEqual(weight_own._head.cache_info().misses, 2)


if __name__ == '__main__':
    unittest.main()
