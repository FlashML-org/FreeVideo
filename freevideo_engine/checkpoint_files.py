"""The weight files a model folder's checkpoint consists of. Standard library only."""
import json
from pathlib import Path

INDEX = 'diffusion_pytorch_model.safetensors.index.json'
SINGLE = 'diffusion_pytorch_model.safetensors'


FP16_SUFFIX = '.fp16.safetensors'  # vae_fp16: a shard stored as it is computed, read in place of the published one


def published_files(directory):
    """The checkpoint's files as the index names them, present or not (no index: those checkpoint_files finds)."""
    directory = Path(directory)
    index = directory / INDEX
    if not index.is_file():
        return [path for path in checkpoint_files(directory) if not path.name.endswith(FP16_SUFFIX)]
    return [directory / name for name in _indexed(index)]


def _indexed(index):
    weight_map = json.loads(index.read_text(encoding='utf-8')).get('weight_map')
    names = set(weight_map.values()) if isinstance(weight_map, dict) else set()
    if not names or not all(isinstance(name, str) and name.endswith('.safetensors') and Path(name).name == name
                            for name in names):
        raise ValueError('The checkpoint index does not list its weight files: ' + str(index))
    return sorted(names)


def _stored(path):
    """`path`, or its FP16 shard when that is present (vae_fp16)."""
    fp16 = path.with_name(path.name[:-len('.safetensors')] + FP16_SUFFIX)
    return fp16 if fp16.is_file() else path


def checkpoint_files(directory):
    """The .safetensors files of the checkpoint in `directory`, sorted.

    With an index, the files its weight_map names that are present; otherwise the single file of the conventional
    name. Any other .safetensors file in the folder (a copy, another model's weights) is not part of the checkpoint
    and is never read: one such file made every load fail, and no check of the listed files could see it. A folder
    with neither keeps every .safetensors file, as before. A listed shard whose FP16 copy is present
    (`<name>.fp16.safetensors`, see vae_fp16) is read from that copy: it holds the same tensors.
    """
    directory = Path(directory)
    index = directory / INDEX
    if index.is_file():
        stored = [_stored(directory / name) for name in _indexed(index)]
        return [path for path in stored if path.is_file()]
    single = directory / SINGLE
    if single.is_file():
        return [single]
    return sorted(directory.glob('*.safetensors'))
