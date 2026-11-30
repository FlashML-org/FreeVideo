"""The weight files a model folder's checkpoint consists of. Standard library only."""
import json
from pathlib import Path

INDEX = 'diffusion_pytorch_model.safetensors.index.json'
SINGLE = 'diffusion_pytorch_model.safetensors'


def checkpoint_files(directory):
    """The .safetensors files of the checkpoint in `directory`, sorted.

    With an index, the files its weight_map names that are present; otherwise the single file of the conventional
    name. Any other .safetensors file in the folder (a copy, another model's weights) is not part of the checkpoint
    and is never read: one such file made every load fail, and no check of the listed files could see it. A folder
    with neither keeps every .safetensors file, as before.
    """
    directory = Path(directory)
    index = directory / INDEX
    if index.is_file():
        weight_map = json.loads(index.read_text(encoding='utf-8')).get('weight_map')
        names = set(weight_map.values()) if isinstance(weight_map, dict) else set()
        if not names or not all(isinstance(name, str) and name.endswith('.safetensors') and Path(name).name == name
                                for name in names):
            raise ValueError('The checkpoint index does not list its weight files: ' + str(index))
        return [directory / name for name in sorted(names) if (directory / name).is_file()]
    single = directory / SINGLE
    if single.is_file():
        return [single]
    return sorted(directory.glob('*.safetensors'))
