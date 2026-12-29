"""A finished video found again after the folder of creations was moved or renamed.

A run records absolute paths. The place of a work under that folder (FreeVideo/<date>/<id>/video.mp4) stays the same
wherever the folder goes, so a saved path is compared by that place, and the paths a record names under the old folder
are read under the present one.
"""
from pathlib import Path

from .installed_files import FOLDER


def _split(path):
    """(the folder that holds FreeVideo, the place below it with '/'), or None for a path that has no such place."""
    if not isinstance(path, (str, Path)):
        return None
    path = str(path)
    at = path.replace('\\', '/').rfind('/FreeVideo/')
    if at < 0:
        return None
    place = path[at + 1:].replace('\\', '/')
    return None if '..' in place.split('/') else (path[:at], place)


def same_work(saved, video):
    """Whether the path a record saved is this video: the same file, or the same place under the folder of creations."""
    if not isinstance(saved, str) or not saved:
        return False
    if Path(saved).resolve() == Path(video).resolve():
        return True
    old, new = _split(saved), _split(video)
    return old is not None and new is not None and old[1] == new[1]


def work(saved, root):
    """Where the work a record names by this path lies under the present folder of creations; None when it names none."""
    found = _split(saved)
    return None if found is None else Path(root) / found[1]


def here(value, saved, video):
    """`value` (a record of this video) with each path under the folder it was made in read under the present folder.
    `saved` is the video's own path in that record. Only a path to something that is there, inside the present
    folder, is changed; everything else stays as it was written."""
    old, new = _split(saved), _split(video)
    if old is None or new is None or old[1] != new[1] or old[0] == new[0]:
        return value
    return _moved(value, old[0], new[0])


def along(value, was, now):
    """`value` with each path under `was`, the installation a record was written in, read under the present one: a LoRA
    in its model folder moved along with it. So did what stands beside it: the files folder with the LoRAs and pictures
    people keep (FreeVideo-files, ComfyUI in older installations), or, where the installation is in a person's own
    ComfyUI, that one's models and input. As in `here`, only a path to something that is there is changed."""
    if not isinstance(was, str) or not was or Path(was) == Path(now):
        return value
    was, now = was.rstrip('\\/'), Path(now)
    folders, beside = [(was, now)], was.replace('\\', '/').rpartition('/')[0]
    if beside:
        folders += [(beside + '/' + old, now.parent / new) for old, new in (
            (FOLDER, FOLDER), ('ComfyUI', 'ComfyUI'), ('ComfyUI', FOLDER), ('models', 'models'), ('input', 'input'))]
    for old, new in folders:
        value = _moved(value, old, new)
    return value


def _moved(value, was, now):
    before, root = was.replace('\\', '/') + '/', Path(now).resolve()

    def move(item):
        if isinstance(item, dict):
            return {key: move(part) for key, part in item.items()}
        if isinstance(item, list):
            return [move(part) for part in item]
        if not isinstance(item, str) or not item.replace('\\', '/').startswith(before):
            return item
        try:
            path = root.joinpath(*item[len(before):].replace('\\', '/').split('/')).resolve()
            path.relative_to(root)
            return str(path) if path.exists() else item
        except (OSError, ValueError):
            return item
    return move(value)
