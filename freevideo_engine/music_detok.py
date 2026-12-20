"""The music model's detokenizer and tokenizer in a file of their own, as published (F32).

The release's last shard (model-00004-of-00004.safetensors, 4.99 GB) holds the decoder and the encoder, which the
engine takes from the official BF16 copy instead, and the audio detokenizer and tokenizer (0.84 GB), the only part it
reads. The file written here has only those 60 tensors, their bytes exactly as published (no rounding, so every
platform computes with the values it always did), in name order with a fixed header: the same bytes wherever it is
made, so the published SHA-256 holds for a copy made on this computer from the shard.
Under the model's licence the metadata says the file was modified and how.
"""
import hashlib
import json
import os
from pathlib import Path

SUFFIX = '.detokenizer.safetensors'
PREFIXES = ('detokenizer.', 'tokenizer.')
MODIFIED = 'Modified by FreeVideo: only the detokenizer and tokenizer tensors of the release shard, bytes unchanged.'
_CHUNK = 64 << 20


def detok_name(shard):
    """The single-file name beside the release shard (model-00004-of-00004.safetensors)."""
    shard = Path(shard)
    if not shard.name.endswith('.safetensors') or shard.name.endswith(SUFFIX):
        raise ValueError('Not a release shard: ' + str(shard))
    return shard.with_name(shard.name[:-len('.safetensors')] + SUFFIX)


def _header(path):
    with open(path, 'rb') as file:
        length = int.from_bytes(file.read(8), 'little')
        if not 2 <= length <= 100 << 20:
            raise ValueError('Not a safetensors file: ' + str(path))
        return json.loads(file.read(length)), 8 + length


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as file:
        while chunk := file.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def plan(source):
    """The file's header for release shard `source`, and per tensor (name, source offset, bytes)."""
    header, base = _header(source)
    source_metadata = header.pop('__metadata__', None) or {}
    tensors, rows, offset = {}, [], 0
    for name in sorted(header):
        if not name.startswith(PREFIXES):
            continue
        entry = header[name]
        begin, end = entry['data_offsets']
        tensors[name] = {'dtype': entry['dtype'], 'shape': entry['shape'], 'data_offsets': [offset, offset + end - begin]}
        rows.append((name, base + begin, end - begin))
        offset += end - begin
    if not rows:
        raise ValueError('The shard holds no detokenizer or tokenizer tensors: ' + str(source))
    metadata = {key: value for key, value in source_metadata.items() if isinstance(value, str)}
    metadata.update(freevideo_modified=MODIFIED, freevideo_source_name=Path(source).name)
    text = json.dumps({'__metadata__': dict(sorted(metadata.items())), **tensors}, separators=(',', ':'),
                      ensure_ascii=True).encode()
    text += b' ' * (-len(text) % 8)
    return text, rows


def convert_shard(source, destination=None, *, expected_sha256=None):
    """Write the single file of release shard `source`, one chunk at a time; return its SHA-256.

    Written to a temporary file, flushed to disk, checked against `expected_sha256` when given, then renamed into place:
    a reader never sees half a file. A mismatch removes the temporary file and raises ValueError."""
    source = Path(source)
    destination = Path(destination) if destination is not None else detok_name(source)
    header, rows = plan(source)
    temporary = destination.with_name(destination.name + '.partial')
    digest = hashlib.sha256()
    try:
        with open(source, 'rb') as reader, open(temporary, 'wb') as writer:
            def write(data):
                digest.update(data)
                writer.write(data)
            write(len(header).to_bytes(8, 'little'))
            write(header)
            for name, offset, length in rows:
                reader.seek(offset)
                for begin in range(0, length, _CHUNK):
                    write(reader.read(min(_CHUNK, length - begin)))
            writer.flush()
            os.fsync(writer.fileno())
        result = digest.hexdigest()
        if expected_sha256 is not None and result != expected_sha256:
            raise ValueError('The music detokenizer file differs from the published one: ' + destination.name)
        os.replace(temporary, destination)
        return result
    finally:
        if temporary.exists():
            temporary.unlink()


def _remove(source, remove_source):
    if remove_source is True:
        source.unlink()
    elif callable(remove_source):
        remove_source(source)


def upgrade(directory, shard, expected_sha256, *, remove_source=False):
    """Make the single file of `shard` in `directory` when it is not there, then remove the shard.

    One extraction, checked against the published SHA-256; a result that differs leaves the shard in place and is
    reported in `differs` for the caller to download the published file instead. An interrupted run leaves no file.
    `remove_source(path)` removes the shard once the file is in place, if it may (an installation passes
    storage.release_owned: a --models folder of the user's own keeps its files); True removes unconditionally."""
    source = Path(directory) / shard
    target = detok_name(source)
    if target.is_file():
        if source.is_file():
            # The shard goes only once the file that stands for it is the published one (it may be a leftover).
            try:
                same = sha256(target) == expected_sha256
            except OSError:
                same = False
            if not same:
                return dict(converted=[], differs=[target.name])
            _remove(source, remove_source)
        return dict(converted=[], differs=[])
    if not source.is_file():
        return dict(converted=[], differs=[])
    try:
        convert_shard(source, target, expected_sha256=expected_sha256)
    except (ValueError, OSError):
        return dict(converted=[], differs=[target.name])        # no room or a read error: the caller downloads instead
    _remove(source, remove_source)
    return dict(converted=[target.name], differs=[])


def main(argv=None):
    """python -m freevideo_engine.music_detok <release shard> [output file]: write the file, print its SHA-256 and size."""
    import argparse
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument('shard')
    parser.add_argument('output', nargs='?')
    args = parser.parse_args(argv)
    destination = Path(args.output) if args.output else detok_name(args.shard)
    result = convert_shard(args.shard, destination)
    print(json.dumps(dict(file=str(destination), sha256=result, bytes=destination.stat().st_size)))


if __name__ == '__main__':
    main()
