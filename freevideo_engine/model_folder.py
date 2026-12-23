"""Where the files of a prepared video model lie when a LoRA is used beside it.

A LoRA folder holds the adapter's own factors and a manifest. The model's weights stay where they are: the manifest names
that folder (relative to its own, so an installation can be moved) and the digest of the manifest found there. Nothing of
the model is linked or copied, so a LoRA costs its own size on every volume.
"""
import hashlib
import json
import os
from pathlib import Path

from .long_paths import io_path

KEY = 'model_folder'
OWN = 'lora/'       # the files of a LoRA folder itself, all others are the model's


def entry(output, cache, manifest_sha256):
    """What the manifest of the LoRA folder `output` says about the model in `cache`."""
    output, cache = Path(output).resolve(), Path(cache).resolve()
    try:
        place = Path(os.path.relpath(cache, output)).as_posix()
    except ValueError:      # another drive on Windows
        place = str(cache)
    return dict(path=place, manifest_sha256=manifest_sha256)


def find(cache, manifest):
    """The folder with the model's weights: `cache` itself, or the one the LoRA folder `cache` was made for.

    A folder that is gone, or holds another model by now, is an error: the factors fit only the weights they were made for."""
    said = manifest.get(KEY)
    if said is None:
        return Path(cache)
    from .media_request import digest
    place = Path(os.path.normpath(os.path.join(os.path.abspath(cache), said['path'])))
    if digest(io_path(place / 'manifest.json')) != said['manifest_sha256']:
        raise ValueError('The video model changed after this LoRA was prepared')
    return place


def file(cache, model, name):
    """A file the manifest in `cache` lists; `model` is what find() returned for it."""
    return Path(cache if name.startswith(OWN) else model) / name


def manifest_digest(cache):
    """The digest a kept first pass, kept steps and kept latents know their model by: that of the manifest in `cache`.

    A LoRA folder is made again when it was not among the last used, or was removed by hand. The model and the factors are
    the same then, only what its manifest noted about the files (times, ids) is new, so that is left out: the second pass
    of an earlier preview goes on from its first instead of making it once more."""
    from .media_request import digest
    path = io_path(Path(cache) / 'manifest.json')
    raw = path.read_bytes()
    if b'"%s"' % KEY.encode() in raw:
        value = json.loads(raw)
        if value.get(KEY) is not None:
            value.pop('lora_file_stamps', None)
            return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
    return digest(path)
