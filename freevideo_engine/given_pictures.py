"""What a work keeps of the pictures, clips and sounds the model was given, so that "it used another picture" can be told
from the work itself: a place alone may hold another picture later.

record: for the work's own request file, on this computer. compare: for a diagnostic report, fixed words only, never a
file's name or its SHA-256.
"""
from pathlib import Path

PICTURES = 8            # looked at for a report
PICTURE_BYTES = 64 * 1024 ** 2


def _rows(media):
    for role in ('first', 'last'):
        if media.get(role):
            yield role, media[role]
    for role, key in (('middle', 'middle'), ('reference', 'references')):
        for row in media.get(key) or ():
            yield role, row


def record(media):
    """[{role, kind, path, sha256, bytes}] of a request that has been read (media_request.read), in the order the model gets them."""
    return [dict(role=role, kind=row.get('kind') or 'image', path=row['path'], sha256=row['sha256'],
                 bytes=row['bytes'])
            for role, row in _rows(media or {}) if isinstance(row, dict) and row.get('sha256') and row.get('path')]


def compare(request, folder):
    """[{role, state, listed}] for the pictures of a saved work. `state`: whether the file still holds the picture that was
    given (same, changed, gone; released: the first part's opening picture, taken for this work and removed once it was
    finished). `listed`: whether the work's own media list names that file (yes, no; None: it keeps no
    list, or FreeVideo made the picture itself, which no list names: the frame a part goes on from, one handed over by
    another node, an edited copy)."""
    from .comfy_library import _media_lists, _request_media, _saved_json
    from .media_request import digest
    rows = [row for row in request.get('given_media') or () if isinstance(row, dict) and row.get('kind') == 'image'
            and isinstance(row.get('path'), str)][:PICTURES]
    if not rows:
        return []
    folder = Path(folder).resolve()
    workflow = _saved_json(folder / 'workflow.json', folder)
    lists = _media_lists(workflow) or _request_media(workflow)
    names = None if not lists else {row['file'] for each in lists for row in each
                                    if row.get('enabled', True) is not False and isinstance(row.get('file'), str)}
    found = []
    for row in rows:
        place, listed = Path(row['path']), None
        try:
            size = place.stat().st_size
            state = 'same' if size == row.get('bytes') and size <= PICTURE_BYTES and digest(place) == row.get('sha256') else 'changed'
        except OSError:
            taken = place.name in ('video.first-frame.png', 'first-frame.png') and place.is_relative_to(folder)
            state = 'released' if taken else 'gone'
        if names is not None:
            own = place.is_relative_to(folder.parents[1]) or '/freevideo/agent/' in place.as_posix()
            listed = 'yes' if any(place.as_posix().endswith('/' + name) for name in names) else None if own else 'no'
        found.append(dict(role=row.get('role'), state=state, listed=listed))
    return found
