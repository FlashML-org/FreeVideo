"""The folders of this computer, one level at a time, for a person who chooses one in a page on it: a browser cannot open the system's own
window for that. Only names of folders, never of files; nothing behind a link, and nothing is made or read."""
import os
from pathlib import Path

from .long_paths import io_path, plain
from .runtime_alias import is_junction


def _hidden(entry):
    """What the system's own window does not show either."""
    if entry.name.startswith(('.', '$')):
        return True
    try:
        return bool(getattr(entry.stat(follow_symlinks=False), 'st_file_attributes', 0) & 0x6)         # hidden, system
    except OSError:
        return True


def look(path=''):
    """{path, up, rows: [{name, path}]}: the disks ('' as `path`), or the folders in one. `up`: what Back opens, None at the disks.
    ValueError: no folder of this computer; OSError: it cannot be read."""
    from . import disk_space
    if not path:
        return dict(path='', up=None, rows=[dict(name=disk['name'], path=disk['mount'])
                                            for disk in disk_space.volumes() if not disk.get('disconnected')])
    if not os.path.isabs(path) or '\0' in path:
        raise ValueError('Invalid folder')
    place = Path(os.path.normpath(path))
    while not os.path.isdir(io_path(place)) and place != place.parent:          # typed and not there yet: the nearest one that is
        place = place.parent
    with os.scandir(io_path(place)) as entries:
        names = [entry.name for entry in entries if entry.is_dir(follow_symlinks=False) and not is_junction(entry.path) and not _hidden(entry)]
    top = place == place.parent or os.path.ismount(io_path(place))
    return dict(path=plain(place), up='' if top else plain(place.parent), rows=[dict(name=name, path=plain(place / name)) for name in sorted(names, key=str.casefold)])
