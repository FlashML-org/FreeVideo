"""Look at cards: what the assistant sees of up to four cards' pictures and videos.

Only a card's current version is shown, found through the canvas's own references (never a path the caller names), as
one labelled sheet of up to eight frames for a video and one picture for a picture. Nothing is written to the canvas.
Registered with the other additions in canvas_more.py.
"""
from __future__ import annotations

import base64
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from ..picture_open import open_picture

LOOK_MOST = 4
FRAMES_MOST = 8
PICTURE_SIDE = 1280


def roots():
    """(output folder, input folder) of the library and the inputs; replaced by tests."""
    from .. import host
    folders = host.folders()
    return Path(folders.get_output_directory()), Path(folders.get_input_directory())


def _inside(base, path):
    try:
        path.resolve().relative_to(base.resolve())
        return path.is_file()
    except (OSError, ValueError):
        return False


def current_ref(card):
    """The reference of what the card shows: its current version's, else the card's own (a work dropped from the
    library, material of an older project), as the page reads it; None while it has neither."""
    version = next((v for v in card.get('versions') or () if v.get('id') == card.get('current')), None)
    ref = (version or {}).get('ref') or card.get('ref')
    return ref if isinstance(ref, str) else None


def file_of(ref, view, output_root, input_root):
    """(path, 'video' | 'picture') of a version's reference, else (None, reason). The path always lies in the library's
    or the inputs' folder, whatever the reference or the view says."""
    from .. import canvas_join, canvas_objects, video_concat
    try:
        kind, identity = canvas_objects.parse(ref)
    except canvas_objects.ObjectError:
        return None, 'not_a_picture'
    if kind == 'cast':
        return None, 'not_a_picture'
    if kind == 'image':
        path = input_root / canvas_objects.IMAGE_FOLDER / identity
        return (path, 'picture') if _inside(input_root, path) else (None, 'missing')
    if kind == 'input':
        path = input_root / identity
        if not _inside(input_root, path):
            return None, 'missing'
        shown = canvas_objects.INPUT_KINDS.get(path.suffix.lower().lstrip('.'))
        return (path, 'picture') if shown == 'image' else (path, 'video') if shown == 'video' else (None, 'not_a_picture')
    if (view or {}).get('state') not in (None, 'done'):
        return None, 'not_made_yet'
    if kind == 'job' and (view or {}).get('kind') == 'image':
        # A finished picture job: the view names its file in the inputs by the page's own address.
        asked = parse_qs(urlparse((view or {}).get('image') or '').query)
        name, folder = (asked.get('filename') or [''])[0], (asked.get('subfolder') or [''])[0]
        path = input_root / folder / name
        return (path, 'picture') if asked.get('type') == ['input'] and _inside(input_root, path) and canvas_objects.INPUT_KINDS.get(path.suffix.lower().lstrip('.')) == 'image' else (None, 'missing')
    source = canvas_join.source_of(ref, view)
    if source is None:
        return None, 'not_made_yet'
    try:
        path = video_concat._resolve(0, source, output_root, input_root)[0]
    except video_concat.ConcatError:
        return None, 'missing'
    return path, 'video'


def sheet_of(path, kind, frames):
    """{kind, frames, image: {mimeType, data}}: a video's labelled sheet of frames, or a picture at most PICTURE_SIDE wide."""
    from . import media
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / 'look.jpg'
        if kind == 'video':
            made = media.contact_sheet(path, target, count=frames, columns=min(4, frames))
            shown = [round(row['seconds'], 3) for row in made['frames']]
        else:
            from PIL import Image, ImageOps
            with open_picture(path) as picture:
                picture = ImageOps.exif_transpose(picture).convert('RGB')
                picture.thumbnail((PICTURE_SIDE, PICTURE_SIDE), Image.Resampling.LANCZOS)
                picture.save(target, format='JPEG', quality=88)
            shown = []
        return dict(kind=kind, frames=shown, image=dict(mimeType='image/jpeg', data=base64.b64encode(target.read_bytes()).decode()))


def as_picture(answer, side=1024):
    """The JPEG of everything in look()'s answer, one card under another in the order asked for; None when nothing was seen.
    What an assistant connected over plain HTTP asks for (Accept: image/jpeg): a file it can open, not text to unpack."""
    import io
    from PIL import Image
    pictures = []
    for row in answer['cards']:
        with open_picture(io.BytesIO(base64.b64decode(row['image']['data']))) as picture:
            picture = picture.convert('RGB')
            picture.thumbnail((side, side), Image.Resampling.LANCZOS)
            pictures.append(picture)
    if not pictures:
        return None
    whole = Image.new('RGB', (max(p.width for p in pictures), sum(p.height for p in pictures) + 12 * (len(pictures) - 1)), 'white')
    y = 0
    for picture in pictures:
        whole.paste(picture, (0, y))
        y += picture.height + 12
    out = io.BytesIO()
    whole.save(out, format='JPEG', quality=88)
    return out.getvalue()


def look(ops, canvas, cards, frames=FRAMES_MOST):
    """What the assistant sees of `cards`: {revision, cards: [{card, kind, frames, image}], skipped: [{card, reason}]}.
    Every card is asked for on its own; one that has nothing to show is skipped with the reason, the others still come."""
    from ..canvas_store import CanvasError
    found = ops.document(canvas)
    document = found['document']
    if not isinstance(cards, list) or not cards or len(cards) > LOOK_MOST or len(set(map(str, cards))) != len(cards):
        raise CanvasError('invalid', 'one to %d cards, each once' % LOOK_MOST, path='/cards')
    if any(not isinstance(card, str) or card not in document['cards'] for card in cards):
        raise CanvasError('invalid', 'cards on this canvas', path='/cards')
    frames = FRAMES_MOST if frames is None else frames
    if isinstance(frames, bool) or not isinstance(frames, int) or not 1 <= frames <= FRAMES_MOST:
        raise CanvasError('invalid', 'a number of frames from 1 to %d' % FRAMES_MOST, path='/frames')
    output_root, input_root = roots()
    refs = {card: current_ref(document['cards'][card]) for card in cards}
    views = (ops.canvases.resolve({ref for ref in refs.values() if ref}) or {}) if any(refs.values()) else {}
    seen, skipped = [], []
    for card in cards:
        ref = refs[card]
        if ref is None:
            skipped.append(dict(card=card, reason='nothing_to_see'))
            continue
        path, kind = file_of(ref, views.get(ref), output_root, input_root)
        if path is None:
            skipped.append(dict(card=card, reason=kind))
            continue
        try:
            seen.append(dict(card=card, **sheet_of(path, kind, frames)))
        except Exception:
            skipped.append(dict(card=card, reason='unreadable'))
    return dict(revision=found['revision'], cards=seen, skipped=skipped)
