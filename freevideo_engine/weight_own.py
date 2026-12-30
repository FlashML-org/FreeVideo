"""Weights read from two files: the whole weight files this installation has, and one file with what makes another model of them.

Two INT8 models made from one published model are nearly the same bytes. The usual weights hold MiniMax H3 with an
acceleration trained into it; the change file (`upgrade` in beside_models.json) leads back to H3 itself, which is what
the other accelerations were made for. It has
  NAME            a tensor of H3 that the whole weights have with another value, whole (scales, a layer around the blocks)
  NAME.code, .at, .by   an INT8 tensor that is a little different: what to add to it (weight_delta.encode)
  head/FILE       the header of H3's own weight file
All else is taken from the whole file as it lies (`official` has the names there); what only that one has, its own
attention, is not read. Nothing is written: the whole files stay as they are, and whoever needs only them never opens
the change. INT8 wraps, so what comes out are the very bytes of the published H3, whatever is added to them afterwards.
"""
from functools import lru_cache
import json
import os
import struct

import torch

from .long_paths import io_path
from .weight_delta import starts
from .weight_upgrade import FORMAT, HEAD, Damaged, official

PARTS = {'code': 'U8', 'at': 'I32', 'by': 'I8'}
KINDS = {'U8': torch.uint8, 'I32': torch.int32, 'I8': torch.int8}


@lru_cache(8)
def _head(path, size, written, identity):
    """(about its tensors, metadata, where they begin), not to be changed; once for a file as it is: every layer asks for that of the change."""
    try:
        with io_path(path).open('rb') as stream:
            length = struct.unpack('<Q', stream.read(8))[0]
            if length > size:
                raise ValueError(length)
            about = json.loads(stream.read(length))
        return about, about.pop('__metadata__', {}), 8 + length
    except (struct.error, ValueError, AttributeError, TypeError) as error:
        raise Damaged('Not a weight file: ' + io_path(path).name) from error


class Weights:
    """A safetensors file read as asked, not mapped: Windows replaces no file that is still mapped somewhere."""

    def __init__(self, path):
        self.stream = io_path(path).open('rb')
        try:
            info = os.fstat(self.stream.fileno())
            self.about, self.metadata, self.start = _head(str(path), info.st_size, info.st_mtime_ns, info.st_ino)
        except BaseException:
            self.stream.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.stream.close()

    def raw(self, name):
        if name not in self.about:
            raise Damaged('A weight file lacks ' + name)
        begin, end = self.about[name]['data_offsets']
        self.stream.seek(self.start + begin)
        data = bytearray(end - begin)
        if self.stream.readinto(data) != end - begin:
            raise Damaged('A weight file is cut short')
        return data

    def new_head(self, file):
        """{name: dtype, shape, data_offsets} of the weight file that comes out for `file`."""
        if (self.metadata or {}).get('format') != FORMAT:
            raise Damaged('Not a change of prepared weights this version reads')
        try:
            head = json.loads(self.raw(HEAD + file))
            head.pop('__metadata__', None)
            if all({'dtype', 'shape', 'data_offsets'} <= row.keys() for row in head.values()):
                return head
        except (ValueError, AttributeError):
            pass
        raise Damaged('The change does not reach ' + file)

    def change(self, name):
        return {part: torch.frombuffer(self.raw(key), dtype=KINDS[kind]) for part, kind in PARTS.items()
                if (key := '%s.%s' % (name, part)) in self.about}


def layout(whole, change, file):
    """{name in H3's weight file: (path, name there)} for a file read from two; an INT8 tensor the change has parts for still
    needs them added (own_changes). `whole`, `change`: the two files."""
    with Weights(whole) as here, Weights(change) as mine:
        head, there = mine.new_head(file), {official(name): name for name in here.about}
        found = {name: (change, name) if name in mine.about else (whole, there.get(name)) for name in head}
        for name, (path, called) in found.items():
            about = (mine if path == change else here).about.get(called)
            if about is None or (about['dtype'], about['shape']) != (head[name]['dtype'], head[name]['shape']):
                raise Damaged('This change belongs to other weights: ' + name)
    return found


def _changed(mine, prefix, names=None):
    """[(name of an INT8 tensor, name of one part of its change)]."""
    return [(name, key) for key in mine.about for name, _, part in [key.rpartition('.')]
            if part in PARTS and key.startswith(prefix) and (names is None or name in names)]


def changes_bytes(change, prefix):
    """What own_changes holds in memory for this prefix."""
    with Weights(change) as mine:
        return sum(end - begin for _, key in _changed(mine, prefix) for begin, end in [mine.about[key]['data_offsets']])


def own_changes(change, prefix='', *, names=None, begun=None):
    """{name without `prefix`: (parts, begins)} of the changes of INT8 tensors under `prefix`, or only of these `names`: the
    file has those of all layers. `begun`: the begins that are known from before, by the names returned."""
    with Weights(change) as mine:
        parts = {name[len(prefix):]: mine.change(name) for name in sorted({name for name, _ in _changed(mine, prefix, names)})}
    begun = begun or {}
    return {name: (value, begun[name] if name in begun else starts(value['code']) if 'code' in value else []) for name, value in parts.items()}
