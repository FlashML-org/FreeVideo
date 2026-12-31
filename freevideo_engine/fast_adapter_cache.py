"""The fastest mode adapter's matrices as they come out of the INT8 ConvRot file, kept on disk after the first time.

Every Engine load turned 12 int8 matrices (2.2 GB of float16) back with a per-row scale and a group-256 rotation
(fast_tier_runtime.adapter_tensors): seconds of CPU on every fast video. The result depends only on the adapter file,
the code that does the turning and the Torch version, so it is written once and read afterwards.

One file per key in <data root>/derived-cache/fast-adapter, named by that key (adapter sha256, the source of the
conversion, Torch version). Its receipt (size, modification time, sha256 of the file) is beside it: a file whose size
and time match the receipt is read as is, any other is hashed first, and one that fails is turned again and replaced.
Writing goes to a .partial file, is flushed and renamed, and happens on a thread after the matrices are in use; it is
skipped when less than the file's size plus 8 GB is free. Files of any other key are removed when a new one is written.
"""
import hashlib
import json
import os
from pathlib import Path
import threading

import torch

from .tensor_io import open_tensors

FOLDER = ('derived-cache', 'fast-adapter')
MARGIN = 8 * 1024 ** 3
_NAME = 'adapter-'


def folder():
    from .paths import data_root
    return data_root().joinpath(*FOLDER)


def key(adapter_sha256, functions, adapter_path=None):
    """Identity of what the conversion would produce: the adapter (its expected sha256 and, when given, the size and
    modification time of the file actually on disk, so a replaced or repaired file is turned again), the code that
    converts it and the Torch version. None when the source cannot be read (a packaged build): nothing is kept then."""
    import inspect
    try:
        source = ''.join(inspect.getsource(function) for function in functions)
        info = Path(adapter_path).stat() if adapter_path is not None else None
    except (OSError, TypeError):
        return None
    stamp = f'{info.st_size}:{info.st_mtime_ns}' if info is not None else ''
    return hashlib.sha256('\n'.join((adapter_sha256, stamp, source, torch.__version__)).encode()).hexdigest()[:32]


def _hash(path):
    value = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(8 << 20), b''):
            value.update(block)
    return value.hexdigest()


def place(name_key, base=None):
    """The file kept for this key, or None when there is none or it fails its check."""
    base = base or folder()
    path, receipt_path = base / f'{_NAME}{name_key}.safetensors', base / f'{_NAME}{name_key}.json'
    try:
        receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
        info = path.stat()
        if receipt.get('key') != name_key or receipt.get('size') != info.st_size:
            return None
        if receipt.get('mtime_ns') != info.st_mtime_ns and _hash(path) != receipt.get('sha256'):
            return None
        with open_tensors(path) as source:
            return path if sorted(source.keys()) == sorted(receipt.get('names') or []) else None
    except Exception:  # a damaged file (safetensors' own error included) is simply not used
        return None


def read(name_key, base=None):
    """{name: tensor} kept for this key, or {} when there is none or it fails its check."""
    path = place(name_key, base)
    if path is None:
        return {}
    try:
        with open_tensors(path) as source:
            return {name: source.get_tensor(name) for name in source.keys()}
    except Exception:
        return {}


def write(name_key, tensors, base=None, layout=None):
    """Write the tensors for this key; True when the file and its receipt are in place. Never raises.
    layout: tensors without values of the same shapes, where each of `tensors` is only made as it is asked for."""
    base = base or folder()
    try:
        import shutil
        header, offset = {}, 0
        for name in sorted(tensors):
            value = (layout or tensors)[name]
            size = value.numel() * value.element_size()
            header[name] = dict(dtype={torch.float16: 'F16', torch.bfloat16: 'BF16', torch.float32: 'F32'}[value.dtype],
                                shape=list(value.shape), data_offsets=[offset, offset + size])
            offset += size
        text = json.dumps(header, separators=(',', ':')).encode()
        text += b' ' * (-len(text) % 8)
        total = 8 + len(text) + offset
        base.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(base).free < total + MARGIN:
            return False
        path, partial = base / f'{_NAME}{name_key}.safetensors', base / f'{_NAME}{name_key}.safetensors.partial'
        digest = hashlib.sha256()
        with open(partial, 'wb') as stream:
            for piece in (len(text).to_bytes(8, 'little'), text):
                stream.write(piece)
                digest.update(piece)
            for name in sorted(tensors):
                data = tensors[name].contiguous().view(torch.uint8).numpy().data
                stream.write(data)
                digest.update(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(partial, path)
        info = path.stat()
        receipt = dict(key=name_key, size=info.st_size, mtime_ns=info.st_mtime_ns, sha256=digest.hexdigest(),
                       names=sorted(tensors))
        temporary = base / f'{_NAME}{name_key}.json.partial'
        temporary.write_text(json.dumps(receipt), encoding='utf-8')
        os.replace(temporary, base / f'{_NAME}{name_key}.json')
        for other in base.glob(f'{_NAME}*'):
            if not other.name.startswith(f'{_NAME}{name_key}.'):
                try:
                    other.unlink()
                except OSError:
                    pass
        return True
    except Exception:
        return False


def write_later(name_key, tensors, base=None):
    """write() on a thread, so the first step does not wait for the disk."""
    thread = threading.Thread(target=write, args=(name_key, dict(tensors), base), name='fast-adapter-cache', daemon=True)
    thread.start()
    return thread
