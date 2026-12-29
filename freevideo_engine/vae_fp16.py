"""The video VAE stored as computed: Linear weights in FP16, everything else as published (FP32).

The decoder computes with FP16 Linear weights wherever the Linear cache is on (Linux, Windows Ampere and newer), so
the published FP32 values were rounded to FP16 at every load. Each FP32 shard `<name>.safetensors` has an FP16 shard
`<name>.fp16.safetensors` beside it with the same tensors: `nn.Linear` parameters rounded to FP16 once, every other
tensor (the encoder, convolutions, normalization, scales) byte for byte as published. Loading it gives those machines
the same values as before, bit for bit: FP16 -> FP32 -> FP16 is exact. Machines that compute in FP32 (Mac, older
Windows GPUs) take the FP16 values back to FP32, so their Linear weights carry one FP16 rounding.

The FP16 shard is the same bytes wherever it is made: tensors in name order, the header written as below, the source
shard's name in its metadata. An installation converts its FP32 shards in place instead of downloading (`upgrade`),
checks each result against the published SHA-256, and removes an FP32 shard only after its FP16 shard is in place.
MiniMax H3 Community License, section III.2: the metadata states that the file was modified, and how.
"""
import hashlib
import json
import os
import re
from pathlib import Path

SUFFIX = '.fp16.safetensors'
MODIFIED = 'Modified by FreeVideo: nn.Linear parameters stored as FP16 (round to nearest even); other tensors unchanged.'
_SIZES = {'F64': 8, 'F32': 4, 'F16': 2, 'BF16': 2}
_CHUNK = 64 << 20
_LINEAR = re.compile(r'decoder\.(proj_in|proj_out|transformer_blocks\.\d+\.(attn\.to_[qkv]|attn\.to_out\.0|ff\.net\.0\.proj|ff\.net\.2))\.(weight|bias)')


def fp16_name(path):
    """The FP16 shard beside an FP32 shard path."""
    path = Path(path)
    if not path.name.endswith('.safetensors') or path.name.endswith(SUFFIX):
        raise ValueError('Not an FP32 checkpoint shard: ' + str(path))
    return path.with_name(path.name[:-len('.safetensors')] + SUFFIX)


def linear_parameters(directory):
    """Checkpoint names of every nn.Linear parameter of the video VAE in `directory`, told by the names in its FP32 shards.

    Without the model's code: where the environment is made again, the models come before the package that has it. A name
    this rule got wrong would give other bytes, which `convert_shard` refuses by the published SHA-256."""
    from .checkpoint_files import published_files
    names = set()
    for shard in published_files(Path(directory)):
        if not shard.is_file():
            continue
        try:
            names.update(name for name in _header(shard)[0] if _LINEAR.fullmatch(name))
        except ValueError:      # its header cannot be read: `upgrade` reports this one alone, the others are converted
            continue
    return frozenset(names)


def _header(path):
    with open(path, 'rb') as file:
        length = int.from_bytes(file.read(8), 'little')
        if not 2 <= length <= 100 << 20:
            raise ValueError('Not a safetensors file: ' + str(path))
        header = json.loads(file.read(length))
    return header, 8 + length


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as file:
        while chunk := file.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def plan(source, linear):
    """The FP16 shard's header for FP32 shard `source`, and per tensor (name, source offset, bytes, convert)."""
    header, base = _header(source)
    source_metadata = header.pop('__metadata__', None) or {}
    tensors, rows, offset = {}, [], 0
    for name in sorted(header):
        entry = header[name]
        stored, shape = entry['dtype'], entry['shape']
        begin, end = entry['data_offsets']
        if stored not in _SIZES:
            raise ValueError('VAE weight is not floating point: ' + name)
        if name in linear and stored == 'BF16':
            raise ValueError('BF16 VAE Linear weights are not converted: ' + name)
        convert = name in linear and stored != 'F16'
        dtype = 'F16' if name in linear else stored
        count = (end - begin) // _SIZES[stored]
        size = count * _SIZES[dtype]
        tensors[name] = {'dtype': dtype, 'shape': shape, 'data_offsets': [offset, offset + size]}
        rows.append((name, base + begin, end - begin, stored if convert else None))
        offset += size
    metadata = {key: value for key, value in source_metadata.items() if isinstance(value, str)}
    metadata.update(freevideo_modified=MODIFIED, freevideo_source_name=Path(source).name)
    text = json.dumps({'__metadata__': dict(sorted(metadata.items())), **tensors}, separators=(',', ':'),
                      ensure_ascii=True).encode()
    text += b' ' * (-len(text) % 8)
    return text, rows


def convert_shard(source, destination=None, *, linear, expected_sha256=None):
    """Write the FP16 shard of FP32 shard `source`, one tensor at a time; return its SHA-256.

    The result is written to a temporary file, flushed to disk, checked against `expected_sha256` when given, then
    renamed into place: a reader never sees half a shard. A mismatch removes the temporary file and raises ValueError.
    """
    import numpy as np
    source = Path(source)
    destination = Path(destination) if destination is not None else fp16_name(source)
    header, rows = plan(source, linear)
    temporary = destination.with_name(destination.name + '.partial')
    digest = hashlib.sha256()
    try:
        with open(source, 'rb') as reader, open(temporary, 'wb') as writer:
            def write(data):
                digest.update(data)
                writer.write(data)
            write(len(header).to_bytes(8, 'little'))
            write(header)
            for name, offset, length, stored in rows:
                reader.seek(offset)
                for begin in range(0, length, _CHUNK):
                    data = reader.read(min(_CHUNK, length - begin))
                    if stored is not None:
                        values = np.frombuffer(data, dtype={'F32': '<f4', 'F64': '<f8'}[stored])
                        if stored == 'F64':
                            # The published loader rounds through FP32 first.
                            values = values.astype('<f4')
                        data = values.astype('<f2').tobytes()
                    write(data)
            writer.flush()
            os.fsync(writer.fileno())
        result = digest.hexdigest()
        if expected_sha256 is not None and result != expected_sha256:
            raise ValueError('FP16 VAE shard differs from the published one: ' + destination.name)
        os.replace(temporary, destination)
        return result
    finally:
        if temporary.exists():
            temporary.unlink()


def upgrade(directory, expected, *, remove_source=False):
    """Convert each FP32 shard of `directory` that has no FP16 shard yet; return the shards done.

    `remove_source(path)` removes an FP32 shard once its FP16 shard is in place, if it may, and says whether it did:
    an installation passes storage.release_owned, so a model folder of the user's own (--models elsewhere) keeps its
    files. True removes unconditionally (tools, tests); the default keeps every FP32 shard.

    `expected` maps each FP16 shard's file name to its published SHA-256. One shard at a time, so at most one shard's
    FP16 copy is on disk beside the FP32 files; an interrupted upgrade resumes at the next shard. A shard whose result
    differs is left as FP32 and reported, for the caller to download the published one instead.
    """
    from .checkpoint_files import published_files
    directory = Path(directory)
    linear = None
    done, differs = [], []
    for source in published_files(directory):
        target = fp16_name(source)
        if target.is_file():
            if source.is_file():
                _remove(source, remove_source)
            continue
        if not source.is_file():
            continue
        if linear is None:
            linear = linear_parameters(directory)
        try:
            convert_shard(source, target, linear=linear, expected_sha256=expected.get(target.name))
        except ValueError:
            differs.append(target.name)
            continue
        done.append(target.name)
        _remove(source, remove_source)
    return dict(converted=done, differs=differs)


def _remove(source, remove_source):
    if remove_source is True:
        source.unlink()
    elif callable(remove_source):
        remove_source(source)
