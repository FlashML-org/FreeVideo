"""What a request's reference files are, as the planner counts them (capabilities.normalize_references): how long a video one run
makes follows from it, and the engine itself knows only once the files are encoded, minutes into the job."""
import math
import os
from functools import lru_cache

MOST_SECONDS = 15   # what the engine reads of one reference (capabilities._material)
WHOLE_SOUND = 30    # the longest sound used as it is that one run takes (original_audio.MAX_SECONDS)


@lru_cache(maxsize=256)
def _read(path, size, changed):
    from .media import inspect
    return inspect(path)


def _file(port, item):
    path = (port.input_path(item['file']) if 'file' in item else port.library_video(item['library']) if 'library' in item
            else port.output_path(item['output']) if 'output' in item else item['path'])
    found = os.stat(path)
    return _read(str(path), found.st_size, found.st_mtime_ns)


def _seconds(length, start=0, most=MOST_SECONDS):
    # Whole seconds, rounded up: cards with clips of about the same length share one answer of the planner.
    return max(2, min(most, math.ceil(length - (start or 0))))


def _row(port, item):
    from .spec import still_picture
    if still_picture(item):
        return dict(kind='image', unsized=True)     # a picture is made to the video's size, whatever its own
    found = _file(port, item)
    if item.get('use') == 'original':
        return dict(kind='audio', seconds=_seconds(found['seconds'], most=WHOLE_SOUND), use='original')
    start = item.get('start')
    if found['kind'] == 'audio' or item.get('voice_only'):
        return dict(kind='audio', seconds=_seconds(found['seconds'], start))
    row = dict(kind='video', width=found['width'], height=found['height'], seconds=_seconds(found['seconds'], start))
    if found['has_audio'] and item.get('sound') is not False and not item.get('guide'):     # a guide is seen only (media_encoding)
        row['audio_seconds'] = row['seconds']
    return row


STILL = dict(kind='image', guide=True)


def layout(port, spec):
    """(task, rows) of a request with references or with frames that become still guides. None for any other, which the planner
    counts by its task, and where a file cannot be read yet (one another job makes): the planner then counts one picture, as
    before, so nothing is refused for a length nobody has read."""
    from ..continuation import references_supported
    from ..media_request import lone_middle
    media = spec.get('media') or {}
    stills = [STILL] * (sum(media.get(role) is not None for role in ('first', 'last')) + len(media.get('middle') or []))
    if not media.get('references'):
        guides = references_supported() and media.get('middle') and (spec.get('continue_from') or lone_middle(media))
        return ('ref2va', stills) if guides else None
    files = getattr(port, 'port', port)     # a submit asks through a source of its own that has the planner only (jobs._Submitting)
    try:
        rows = [_row(files, item) for item in media['references']]
    except Exception:  # noqa: BLE001 - a file that cannot be read is named by the request's own checks
        return None
    rows += stills
    visual = any(row['kind'] != 'audio' for row in rows)
    audio = any(row['kind'] == 'audio' or 'audio_seconds' in row for row in rows)
    rows.sort(key=lambda row: sorted((key, str(value)) for key, value in row.items()))
    return 'ref2va_av' if visual and audio else 'ref2va' if visual else 'ref2va_audio', rows


def parted(spec):
    """(task, rows) of the fullest part of a new video in parts with middle frames between a first and a last one, None for any
    other: keyframes in one video, they become still guides in its parts, none of which has both ends (part_assets)."""
    from ..continuation import references_supported
    from ..media_request import lone_middle
    media = spec.get('media') or {}
    if (not media.get('middle') or media.get('references') or spec.get('continue_from') or lone_middle(media)
            or not references_supported()):
        return None
    return 'ref2va', [STILL] * (1 + len(media['middle']))
