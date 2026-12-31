"""Which video model the person makes videos with: one for all pages, the launcher and the five quality levels.

What each model is stands in video_models; its levels are its own (accel_sets, one file for each), so that going to another one and back changes nothing of
either. A name that is not known here, one of a newer version perhaps, counts as the usual model and stays in the file.
"""
import functools
import json
from pathlib import Path

from .long_paths import io_path
from .schemes import read

FILE = 'video-model.json'
OWN = read.OWN


@functools.lru_cache(maxsize=1)
def _families():
    return tuple(read.families())


@functools.lru_cache(maxsize=None)
def data_of(family):
    """The pieces of a model as they are shipped (schemes.read.load), read once. Nobody changes them."""
    return read.load(family=family)


@functools.lru_cache(maxsize=None)
def piece_of(family):
    """The id of the piece its page shows for a model."""
    data = data_of(family)
    first = data['rows'][0]['stack']['model'][0] if data['rows'] else None
    return first or next(identity for identity, piece in data['pieces'].items() if 'model' in piece['slots'])


def usable(machine):
    """The models this computer can run, as `machine` (schemes.resolve) says; the usual one always is one."""
    from .schemes import resolve
    return [family for family in _families() if family == OWN or resolve.usable(data_of(family), piece_of(family), machine) is None]


def current(root, installed=False):
    """The model in use; the usual one where nothing was chosen, or it cannot be read now. `installed`: only one a video can be
    made with now, for what makes one without a page to say what is missing."""
    from .accel_use import shown
    if not shown():
        return OWN
    try:
        value = json.loads(io_path(Path(root) / FILE).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return OWN
    name = value.get('model') if isinstance(value, dict) else None
    if name not in _families() or name == OWN:
        return OWN
    return name if not installed or here(root, name) else OWN


def here(root, family):
    """Whether a video can be made with it now."""
    from . import video_models
    return video_models.installed(root, video_models.row(family))


def choose(root, family):
    """Makes videos with this model from now on, also while its files are still to come. ValueError: there is none of that name.
    OSError: it was not kept."""
    if family not in _families():
        raise ValueError('There is no such video model')
    if family != current(root):
        from .monitoring import save
        save(Path(root) / FILE, dict(model=family), plain_paths=False, durable=True)
    return family


def of_request(inputs):
    """The model a request names (`video_model`); one that names none is made with the usual one."""
    name = inputs.get('video_model') if isinstance(inputs, dict) else None
    return name if isinstance(name, str) and name else OWN
