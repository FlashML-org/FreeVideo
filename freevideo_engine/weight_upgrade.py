"""The prepared weights of another version, made from the ones that are on the drive and a small file, instead of downloaded.

The file holds what differs (written as in weight_delta) and the header of every new weight file, so what is made is, byte
for byte, the file a download would bring: each one is accepted by the same SHA-256.

The old weights are only read. A new file is written beside its place and moved there when its hash is right, so a stop or
a power cut leaves whole files or none; the next call keeps the whole ones. Tensors only the old weights have are left out.
"""
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import struct

import torch

from .locking import runtime_lock
from .long_paths import io_path
from .shared_file import replace
from .weight_delta import LayerChange, starts

FORMAT = 'freevideo-int8-upgrade-1'
HEAD = 'head/'


class Damaged(ValueError):
    """What came out is not the published file: the old weights or the change are not the ones this was made for."""


def official(name):
    """The name of a tensor of the published model; the usual prepared weights keep the published attention inside theirs."""
    return name.replace('.attn.orig.', '.attn.')


def upgrade(old, change, groups, out, *, progress=None):
    """Make the weight files `groups` (rows of the new manifest: file, bytes, sha256) in the folder `out`.

    Returns how many were made; whole files that are there already are kept. `progress(done, total)`: bytes; what it
    raises stops the work. BlockingIOError: another process is making files in this folder."""
    from safetensors import safe_open
    old, out, total = Path(old), Path(out), sum(row['bytes'] for row in groups)
    made = done = 0
    io_path(out).mkdir(parents=True, exist_ok=True)
    with runtime_lock(io_path(out / 'upgrade.lock'), inherit=False), \
            safe_open(str(io_path(change)), framework='pt', device='cpu') as opened:
        if (opened.metadata() or {}).get('format') != FORMAT:
            raise ValueError('Not a change of prepared weights this version reads')
        keys = set(opened.keys())
        for row in groups:
            target = io_path(out / row['file'])
            if not _is(target, row):
                target.parent.mkdir(parents=True, exist_ok=True)
                part = target.with_name(target.name + '.part')
                try:
                    _write(io_path(old / row['file']), opened, keys, row, part)
                    replace(part, target)       # patiently: a virus scanner holds a new file for a moment
                finally:
                    with suppress(OSError):     # what is left is written over by the next call
                        part.unlink(missing_ok=True)
                made += 1
            done += row['bytes']
            if progress is not None:
                progress(done, total)
    return made


def _is(path, row):
    if not path.is_file() or path.stat().st_size != row['bytes']:
        return False
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() == row['sha256']


def _write(old, change, keys, row, part):
    from safetensors import safe_open
    if HEAD + row['file'] not in keys:
        raise Damaged('The change does not reach ' + row['file'])
    head = change.get_tensor(HEAD + row['file']).numpy().tobytes()
    tensors = {name: value for name, value in json.loads(head).items() if name != '__metadata__'}
    size, digest = struct.pack('<Q', len(head)), hashlib.sha256()
    with safe_open(str(old), framework='pt', device='cpu') as source, part.open('wb') as stream:
        own = {official(name): name for name in source.keys()}

        def put(data):
            digest.update(data)
            stream.write(data)
        put(size)
        put(head)
        place = 0
        for name, about in sorted(tensors.items(), key=lambda item: item[1]['data_offsets']):
            begin, end = about['data_offsets']
            data = _tensor(source, own, change, keys, name).contiguous().view(-1).view(torch.uint8).numpy()
            if begin != place or data.nbytes != end - begin:
                raise Damaged('Another tensor than expected: ' + name)
            put(data)
            place = end
        stream.flush()
        os.fsync(stream.fileno())
    if part.stat().st_size != row['bytes'] or digest.hexdigest() != row['sha256']:
        raise Damaged('The new weights are not the published ones: ' + row['file'])


def _tensor(source, own, change, keys, name):
    if name in keys:
        return change.get_tensor(name)
    if name not in own:
        raise Damaged('The old weights do not have ' + name)
    value = source.get_tensor(own[name])
    parts = {part: change.get_tensor(name + '.' + part) for part in ('code', 'at', 'by') if name + '.' + part in keys}
    if parts:
        value = value.clone()       # what was read may be the old file itself, mapped
        try:
            LayerChange({name: (parts, starts(parts['code']) if 'code' in parts else [])}, {}).put({name: value.view(-1)})
        except ValueError as error:
            raise Damaged(str(error)) from error
    return value
