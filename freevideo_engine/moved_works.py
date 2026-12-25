"""A finished video found again after the folder of creations was moved or renamed.

A run records absolute paths. The place of a work under that folder (FreeVideo/<date>/<id>/video.mp4) stays the same
wherever the folder goes, so a saved path is compared by that place, and the paths a record names under the old folder
are read under the present one.
"""
from pathlib import Path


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


def here(value, saved, video):
    """`value` (a record of this video) with each path under the folder it was made in read under the present folder.
    `saved` is the video's own path in that record. Only a path to something that is there, inside the present
    folder, is changed; everything else stays as it was written."""
    old, new = _split(saved), _split(video)
    if old is None or new is None or old[1] != new[1] or old[0] == new[0]:
        return value
    before, root = old[0].replace('\\', '/') + '/', Path(new[0]).resolve()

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
