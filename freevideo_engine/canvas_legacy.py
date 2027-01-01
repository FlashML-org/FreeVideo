"""An old video or picture dropped on the canvas, read only.

A video or picture FreeVideo made keeps its settings (restore.py). Dropped on the canvas it becomes a shot card with
those settings whose current version is the video itself; a file without settings becomes a media card.
"""
from __future__ import annotations

from pathlib import Path

from . import accel_again, restore, video_request
from .canvas_box import card_size
from .canvas_store import COORDINATE, MAX_SAMPLE, NATURAL_MAX   # the largest range end and card.natural side the store keeps
from .agent import spec_comfy
from .picture_open import open_picture

PREFIX = '/freevideo/canvas/v1/legacy'
# The gap of the canvas's own automatic layout. Each card is placed and stored at the size the page draws it
# (canvas_box: a shot in its frame, an imported file 168 wide and as high as its own frame makes it); the files'
# column stands two gaps left of its shot.
GAP = 24
MEDIA_W = card_size(dict(type='media'))['w']
AUDIO = {'.wav', '.mp3', '.flac', '.ogg', '.m4a', '.aac', '.opus'}
VIDEO = {'.mp4', '.mov', '.webm', '.mkv', '.m4v'}


class LegacyError(Exception):
    """A refused request: an HTTP status and a code the page words."""

    def __init__(self, code, status=400):
        super().__init__(code)
        self.code, self.status = code, status


def _kind(file):
    suffix = Path(file).suffix.lower()
    return 'audio' if suffix in AUDIO else 'video' if suffix in VIDEO else 'image'


def pixel_size(path):
    """(width, height) in pixels of a picture or a video, as the page reads a file it is given (a picture's bitmap, a
    video's frame), from the file's header only; None for a sound or a file that cannot be read."""
    kind = _kind(str(path))
    try:
        if kind == 'image':
            with open_picture(path) as picture:   # reads the header; the pixels are never decoded
                width, height = picture.size
                # A camera's turn (EXIF orientation 5 to 8) is applied by the page as by the browser: sides swap.
                if picture.getexif().get(0x0112) in (5, 6, 7, 8):
                    width, height = height, width
        elif kind == 'video':
            import av
            from .editor_frames import shown_size
            with av.open(str(path)) as container:
                stream = next(iter(container.streams.video), None)
                if stream is None:
                    return None
                # A phone's upright video is stored on its side with a turn to show it by (the display matrix):
                # the page's videoWidth is the turned frame, its pixels square.
                frame = next(container.decode(stream), None)
                width, height = (shown_size(frame, stream.sample_aspect_ratio) if frame is not None
                                 else (stream.codec_context.width, stream.codec_context.height))
        else:
            return None
    except Exception:  # noqa: BLE001 - a file that cannot be read keeps the page's default size
        return None
    return (width, height) if type(width) is int and type(height) is int and width > 0 and height > 0 else None


def media_card(identity, ref, title, x, y, size=None):
    """An imported file's card: its pixel size, when known, as its natural size (card.natural, read only, as the page
    writes it; never settings.width/height, which a generation would ask for), and the size the page draws it at."""
    card = dict(id=identity, type='media', ref=ref, title=title)
    if size and max(size) <= NATURAL_MAX:   # the canvas store keeps sides up to NATURAL_MAX; larger, the default size
        card['natural'] = dict(width=size[0], height=size[1])
    card['rect'] = dict(x=x, y=y, **card_size(card))
    return card


def card_settings(request):
    """A shot card's settings from a generate request (app/API.md "Cards"), losing nothing the request held.

    The canvas's own fields first (prompt, quality, seconds, aspect, seed, pass); what a canvas card has no field of
    its own for (the exact size, custom steps, LoRAs, a frame reference) is kept beside them under the request's own
    names, so running the card asks for what the old run asked for."""
    settings = dict(prompt=request.get('prompt', ''), seconds=request['seconds'], seed=request.get('seed'),
                    width=request['width'], height=request['height'], aspect=aspect(request['width'], request['height']))
    if settings['seed'] is None:        # a download with its settings names none
        settings.pop('seed')
    sampling = request.get('sampling')
    if request.get('quality'):
        settings['quality'] = request['quality']
        # The fastest level is one pass and no step plan of QUALITY (agent/schema FAST).
        two_pass = request['quality'] != spec_comfy.contract.FAST and spec_comfy.QUALITY[request['quality']][0]
    elif sampling is None:              # steps of no level: the card's usual ones
        return settings
    else:
        settings['sampling'] = dict(sampling)
        two_pass = bool(sampling.get('two_pass'))
    settings['pass'] = 'preview' if request.get('preview') else 'on' if two_pass else 'off'
    for name in ('loras', 'first_frame_reference', 'force_regenerate', 'single', 'block_seconds'):
        if request.get(name):
            settings[name] = request[name]
    return settings


def aspect(width, height):
    """The canvas's aspect name for a size: the one whose ratio is nearest (sizes are rounded to the model's step)."""
    ratio = width / height if height else 1
    return min(spec_comfy.contract.ASPECTS, key=lambda name: abs(spec_comfy.contract.ASPECTS[name][0]
                                                                 / spec_comfy.contract.ASPECTS[name][1] - ratio))


def _start(item):
    """The link field of where a reference's used part begins; from the beginning is not written."""
    value = item.get('start')
    return {'start': value} if type(value) in (int, float) and 0 < value <= COORDINATE else {}


def _reference_link(item):
    """The use of one reference's link and the link fields its settings become."""
    # A video that gives only its voice is a sound, as the canvas links it.
    if _kind(item.get('file', '')) == 'audio' or item.get('voice_only') is True:
        extra = {'mode': 'original' if item.get('use') == 'original' else 'reference'}
        if item.get('voice_only'):
            extra['voice_only'] = True
        part = item.get('range')
        if (extra['mode'] == 'original' and isinstance(part, dict) and set(part) == {'start_sample', 'end_sample'}
                and all(type(v) is int and 0 <= v <= MAX_SAMPLE for v in part.values())
                and part['end_sample'] > part['start_sample']):
            extra['range'] = dict(part)
        if extra['mode'] != 'original':
            extra.update(_start(item))
        return 'sound', extra
    extra = {key: True for key in ('depth', 'lines') if item.get(key) is True}
    if type(item.get('early_steps')) is int and item['early_steps'] >= 1:
        extra['early_steps'] = item['early_steps']
    if item.get('sound') is False:
        extra['sound'] = False
    if _kind(item.get('file', '')) == 'video' or item.get('library'):
        extra.update(_start(item))
    return 'reference', extra


def _media_cards(request, shot, column, top, size_of=None):
    """Media cards for the files a request names, each linked to the shot with the use the request gave it, one under
    another from `top`, GAP apart. size_of(file) is a file's pixel size, or None."""
    media = request.get('media') or {}
    rows = []
    for role in ('first', 'last'):
        if isinstance(media.get(role), dict):
            rows.append((media[role], role, {}))
    for item in media.get('middle') or []:
        rows.append((item, 'middle', {'at': item.get('at', 0)}))
    for item in media.get('references') or []:
        rows.append((item, *_reference_link(item)))
    cards, links, order = [], [], {}
    y = top
    for index, (item, use, extra) in enumerate(rows):
        file, work = item.get('file'), item.get('library')
        if isinstance(work, str) and work:
            ref, title, size = 'work:' + work, work.split('/')[-1][:12] + '.mp4', None
        elif isinstance(file, str) and file:
            ref, title, size = 'input:' + file, Path(file).name[:200], size_of(file) if size_of else None
        else:
            continue
        identity = f'{shot}m{index + 1}'
        cards.append(media_card(identity, ref, title, column, y, size))
        # The column's right edge is the same for every file; a sound is wider than a picture and reaches further left.
        cards[-1]['rect']['x'] = column + MEDIA_W - cards[-1]['rect']['w']
        y += cards[-1]['rect']['h'] + GAP
        order[use] = order.get(use, -1) + 1
        links.append(dict(id=f'{shot}l{index + 1}', use=use, order=order[use], **{'from': dict(card=identity, port='out')},
                          to=dict(card=shot, port=use), **extra))
    return cards, links


# Old videos ----------------------------------------------------------------------------------------------------
def video_draft(answer, *, ref, name, size_of=None, size=None, made=None):
    """The card for a dropped file, from restore's answer. A video with settings is a shot card whose current
    version is that video; a picture with settings is a shot card with those settings; anything else is a media
    card of the file, with the reason it could not be restored. size_of(file) is the pixel size of a file the request
    names, size the dropped file's own; None when not known."""
    title = Path(name).name[:200]
    if answer.get('state') == 'ready' and isinstance(answer.get('request'), dict):
        picture = answer.get('source') == 'png'
        settings = video_request.as_card(accel_again.on_card(card_settings(answer['request']), made or {}), answer['request'])
        card = dict(id='s1', type='shot', title=title, rect=dict(x=0, y=0, **card_size(dict(type='shot', settings=settings))),
                    settings=settings,
                    legacy=dict(source='png' if picture else 'mp4', file=title, from_comfy_version=answer.get('version'),
                                notes=answer.get('notes') or []))
        if not picture:
            card.update(versions=[dict(id='v1', ref=ref)], current='v1')
        media_cards, media_links = _media_cards(answer['request'], 's1', -(MEDIA_W + GAP * 2), 0, size_of)
        return dict(state='ready', cards=[card, *media_cards], links=media_links, missing=answer.get('missing') or [])
    card = media_card('m1', ref, title, 0, 0, size)
    value = dict(state=answer.get('state') or 'unreadable', cards=[card], links=[], missing=[])
    if answer.get('reason'):
        value['reason'] = answer['reason']
    if answer.get('open_in_comfy'):
        value['nodes'] = answer['open_in_comfy']
    return value


class Legacy:
    """Reads the files of an input and an output folder."""

    def __init__(self, *, input_root, output_root):
        self.input_root, self.output_root = input_root, output_root

    def _size_of(self, file):
        """The pixel size of a file in the input folder, or None."""
        path = restore.inside(self.input_root, file) if self.input_root else None
        return pixel_size(path) if path is not None and path.is_file() else None

    def restore(self, *, file=None, work=None):
        """The card for an old file dropped on the canvas: {file} an upload in the input folder, {work} a library work."""
        if (file is None) == (work is None):
            raise LegacyError('invalid')
        if file is not None:
            if not isinstance(file, str) or self.input_root is None:
                raise LegacyError('not_found', 404)
            path = restore.inside(self.input_root, file)
            if path is None or not path.is_file():
                raise LegacyError('not_found', 404)
            relative = path.relative_to(Path(self.input_root).resolve()).as_posix()
            answer = restore.restore_file(path, input_root=self.input_root)
            look = answer.get('state') == 'unreadable' or answer.get('settings_only')     # our own copy knows more
            work = restore.same_work(path, self.output_root) if look and self.output_root else None
            if work is not None:
                # A video of this library, downloaded or taken from its folder: the card is that work, as dragged from the library.
                return dict(self.restore(work=work), work=work)
            return video_draft(answer, ref='input:' + relative, name=path.name, size_of=self._size_of,
                               size=None if answer.get('state') == 'ready' else pixel_size(path))
        if not isinstance(work, str) or not restore.WORK.match(work) or self.output_root is None:
            raise LegacyError('not_found', 404)
        answer = restore.restore_work(work, output_root=self.output_root, input_root=self.input_root)
        return video_draft(answer, ref='work:' + work, name=work.split('/')[-1][:12] + '.mp4', size_of=self._size_of,
                           made=accel_again.of_work(self.output_root, work))


def register(server=None, *, legacy=None):
    """POST /legacy/restore {file} | {work} -> {state, cards, links, missing, reason?, nodes?}, beside the canvas routes
    and with their guard; does nothing when those are off."""
    import asyncio
    from . import host
    if server is None:
        server = host.server()
    canvases = getattr(server, '_freevideo_canvas', None)
    if canvases is None or getattr(server, '_freevideo_canvas_legacy', None) is not None:
        return getattr(server, '_freevideo_canvas_legacy', None)
    if legacy is None:
        folder_paths = host.folders()
        legacy = Legacy(input_root=folder_paths.get_input_directory(), output_root=folder_paths.get_output_directory())
    server._freevideo_canvas_legacy = legacy

    async def dropped(request, body):
        body = body or {}
        try:
            return canvases.reply(await asyncio.to_thread(legacy.restore, file=body.get('file'), work=body.get('work')))
        except LegacyError as error:
            return canvases.reply(dict(error=error.code), error.status)

    canvases.routes.post(PREFIX + '/restore')(canvases.guarded(True)(dropped))
    return legacy
