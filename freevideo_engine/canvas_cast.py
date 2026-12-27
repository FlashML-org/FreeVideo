"""What a card of a scene or a prop keeps of the one in the library it shows: which of the two it is, and its picture's own
size, so that it is drawn in that shape (canvas_box) and no picture of a place is cut to a person's. A character's card has one
size, and one placed before this keeps the size it has: nothing on a canvas moves by itself."""
import functools

from .canvas_store import NATURAL_MAX


@functools.lru_cache(maxsize=512)
def _size(path, modified, length):
    from .canvas_legacy import pixel_size
    return pixel_size(path)


def frame(picture, root=None):
    """(width, height) of a library picture (a media view: its `file` in the input folder) as it is shown, or None."""
    from pathlib import Path
    from . import request_paths
    name = (picture or {}).get('file')
    if not isinstance(name, str) or not request_paths.relative(name):
        return None
    try:
        if root is None:
            from . import host
            root = host.folders().get_input_directory()
        path = Path(root) / name
        if path.is_symlink() or not path.is_file():
            return None
        info = path.stat()
        found = _size(str(path), info.st_mtime_ns, info.st_size)
    except Exception:  # noqa: BLE001 - a size that cannot be read never holds up a card
        return None
    return found if found and max(found) <= NATURAL_MAX else None


def look(row):
    """{settings, natural} for the card of a library row (a list row, or the card itself); {} for a character."""
    if not isinstance(row, dict) or row.get('kind') not in ('setting', 'prop'):
        return {}
    if isinstance(row.get('images'), list):
        from .agent.cast import full_view
        size = frame(full_view(row))
    else:
        size = frame(row.get('thumbnail'))
    return dict(settings=dict(cast_kind=row['kind']), **(dict(natural=dict(width=size[0], height=size[1])) if size else {}))
