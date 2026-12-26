"""Prepared weights kept as what only they have, beside a base whose files they share.

Two INT8 models made from one published model are nearly the same bytes twice. For each weight file of the one, `make` writes
a small file with what the base file does not have:
  NAME            a tensor of its own, whole: a layer the base lacks, or a value other than the base's
  change/NAME.*   an INT8 tensor of the base that is a little different here: what to add to it (weight_delta.encode)
  head/FILE       the header of the weight file itself
Everything else is read from the base (`official` has the name there). The small file is the same, byte for byte, wherever it
is made, so it is published and checked like any other model file, and downloaded where the whole weights are not there.
`restore` makes the whole weight file again, the very bytes that were published.
"""
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import struct

import torch

from .long_paths import io_path
from .monitoring import on_disk
from .shared_file import replace
from .weight_delta import add, encode, furthest, starts
from .weight_upgrade import HEAD, Damaged, official

FORMAT, CHANGE = 'freevideo-int8-own-1', 'change/'
PARTS = {'code': 'U8', 'at': 'I32', 'by': 'I8'}
# In the header of each small file; a word changed here makes other files than the published ones.
NOTES = dict(freevideo_license='MiniMax H3 Community License Agreement; see LICENSE and NOTICE',
             freevideo_source='OpenVDN/vdn-minimax-h3 751739ee5b9e3ac802dca5d5111075fdaeb47885, a derivative of MiniMax H3',
             freevideo_modification='Modified by FreeVideo: converted to INT8, and of that only what differs from the base weights whose '
                                    'SHA-256 is named here. See LICENSE and NOTICE.')
KINDS = {'U8': torch.uint8, 'I32': torch.int32, 'I8': torch.int8}


class Weights:
    """A safetensors file read as asked, not mapped: Windows replaces no file that is still mapped somewhere."""

    def __init__(self, path):
        self.stream = io_path(path).open('rb')
        try:
            size = struct.unpack('<Q', self.stream.read(8))[0]
            if size > os.fstat(self.stream.fileno()).st_size:
                raise ValueError(size)
            self.head = self.stream.read(size)
            self.about = json.loads(self.head)
            self.metadata, self.start = self.about.pop('__metadata__', {}), 8 + size
        except (struct.error, ValueError, AttributeError, TypeError) as error:
            self.stream.close()
            raise Damaged('Not a weight file: ' + Path(path).name) from error
        except BaseException:
            self.stream.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.stream.close()

    def names(self):
        """In the order of the file."""
        return sorted(self.about, key=lambda name: self.about[name]['data_offsets'])

    def raw(self, name):
        if name not in self.about:
            raise Damaged('A weight file lacks ' + name)
        begin, end = self.about[name]['data_offsets']
        self.stream.seek(self.start + begin)
        data = bytearray(end - begin)
        if self.stream.readinto(data) != end - begin:
            raise Damaged('A weight file is cut short')
        return data

    def whole_head(self, file):
        """{name: dtype, shape, data_offsets} of the weight file this small one stands for."""
        if self.metadata.get('format') != FORMAT:
            raise Damaged('Not what this version keeps: ' + file)
        try:
            head = json.loads(self.raw(HEAD + file))
            head.pop('__metadata__', None)
            if all({'dtype', 'shape', 'data_offsets'} <= row.keys() for row in head.values()):
                return head
        except (ValueError, AttributeError):
            pass
        raise Damaged('The header it keeps is damaged: ' + file)

    def change(self, name):
        return {part: torch.frombuffer(self.raw(key), dtype=KINDS[kind]) for part, kind in PARTS.items()
                if (key := '%s%s.%s' % (CHANGE, name, part)) in self.about}


def make(whole, base, file, target, *, base_sha256):
    """Write the small file of the weight file `whole` / `file` against `base` / `file` to `target`; its (bytes, sha256).
    `base_sha256`: of the base file, which the small one names."""
    with Weights(Path(whole) / file) as own, Weights(Path(base) / file) as shared:
        found = [(HEAD + file, 'U8', [len(own.head)], own.head)]
        for name in own.names():
            about, other = own.about[name], shared.about.get(official(name))
            data = own.raw(name)
            if other is not None and (other['dtype'], other['shape']) == (about['dtype'], about['shape']):
                there = shared.raw(official(name))
                if data == there:
                    continue
                if about['dtype'] == 'I8':
                    parts = encode(torch.frombuffer(data, dtype=torch.int8) - torch.frombuffer(there, dtype=torch.int8))
                    if sum(value.nbytes for value in parts.values()) < len(data):
                        found += [('%s%s.%s' % (CHANGE, name, part), PARTS[part], list(parts[part].shape), parts[part].numpy().tobytes())
                                  for part in PARTS if part in parts]
                        continue
            found.append((name, about['dtype'], about['shape'], bytes(data)))
    # Numbers of four bytes first and single bytes last, so that each lies at a multiple of its size. The header is written
    # here: safetensors' own save puts the metadata in another order each time.
    width = {'I32': 4, 'F32': 4, 'BF16': 2, 'F16': 2}
    found.sort(key=lambda row: (-width.get(row[1], 1), row[0]))
    head, at = {'__metadata__': dict(sorted(dict(NOTES, format=FORMAT, base=base_sha256).items()))}, 0
    for name, kind, shape, data in found:
        head[name] = dict(dtype=kind, shape=shape, data_offsets=[at, at + len(data)])
        at += len(data)
    return _write(target, _spelled(head), (row[3] for row in found))


def tensors(base, own, file):
    """The weight file's tensors in its order: (name, dtype, shape, bytes)."""
    with Weights(Path(base) / file) as shared, Weights(Path(own) / file) as mine:
        head = mine.whole_head(file)
        for name in sorted(head, key=lambda name: head[name]['data_offsets']):
            about = head[name]
            data = mine.raw(name) if name in mine.about else shared.raw(official(name))
            parts = mine.change(name)
            if parts:
                value, begins = torch.frombuffer(data, dtype=torch.int8), starts(parts['code']) if 'code' in parts else []
                try:
                    if furthest(parts, begins) >= len(value):
                        raise ValueError(name)
                except ValueError as error:
                    raise Damaged('This change belongs to other weights: ' + name) from error
                add(value, parts, begins)
            if len(data) != about['data_offsets'][1] - about['data_offsets'][0]:
                raise Damaged('Another tensor than expected: ' + name)
            yield name, about['dtype'], about['shape'], data


def layout(base, own, file):
    """{name in the weight file: (path, name there)} for a file read from two; an INT8 tensor whose `change/` parts the small
    file has still needs them added (own_changes)."""
    base, own = Path(base), Path(own)
    with Weights(base) as shared, Weights(own) as mine:
        head = mine.whole_head(file)
        found = {name: (own, name) if name in mine.about else (base, official(name)) for name in head}
        for name, (path, there) in found.items():
            about = (mine if path == own else shared).about.get(there)
            if about is None or (about['dtype'], about['shape']) != (head[name]['dtype'], head[name]['shape']):
                raise Damaged('This change belongs to other weights: ' + name)
    return found


def own_changes(own, prefix=''):
    """{name without `prefix`: (parts, begins)} of the small file's changes of INT8 tensors under `prefix`."""
    with Weights(own) as mine:
        names = {key[len(CHANGE):].rpartition('.')[0] for key in mine.about if key.startswith(CHANGE + prefix)}
        parts = {name[len(prefix):]: mine.change(name) for name in sorted(names)}
    return {name: (value, starts(value['code']) if 'code' in value else []) for name, value in parts.items()}


def restore(base, own, row, target):
    """The whole weight file (`row`: file, bytes, sha256, as its manifest has it) from the base and the small one."""
    with Weights(Path(own) / row['file']) as mine:
        head = bytes(mine.raw(HEAD + row['file']))
    size, digest = _write(target, head, (data for *_, data in tensors(base, own, row['file'])), row=row)
    return size, digest


def _spelled(head):
    text = json.dumps(head, separators=(',', ':')).encode()
    return text + b' ' * (-len(text) % 8)


def _write(target, head, pieces, row=None):
    """A whole file under its name, or none."""
    target = io_path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    part, digest, size = target.with_name(target.name + '.part'), hashlib.sha256(), 0
    try:
        with part.open('wb') as stream:
            def put(data):
                nonlocal size
                digest.update(data)
                stream.write(data)
                size += len(data)
            put(struct.pack('<Q', len(head)))
            put(head)
            for data in pieces:
                put(data)
            stream.flush()
            os.fsync(stream.fileno())
        if row is not None and (size, digest.hexdigest()) != (row['bytes'], row['sha256']):
            raise Damaged('The weights could not be made again: ' + row['file'])
        replace(part, target)       # patiently: a virus scanner holds a new file for a moment
        on_disk(target)             # its name too: the file it stands for may be removed after this
    finally:
        with suppress(OSError):
            part.unlink(missing_ok=True)
    return size, digest.hexdigest()
