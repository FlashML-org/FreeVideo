"""A plugin's node that edits a video or a picture: where it is offered, and what a person chose on the picture and on the time
line, made into what its `run` reads.

The author declares `kind`, `places` and inputs of the types mask, range and move of the video; the pages draw everything. A page
sends places as shares of the picture (0 to 1) and times as seconds of the video that is given."""
import math
import zlib
from contextlib import suppress
from pathlib import Path

from . import picture_size, video_colour, video_threads

EDITS = {'video-edit': 'video', 'image-edit': 'image'}
PLACES = dict(video=('clip-editor', 'work-menu', 'canvas'), image=('work-menu', 'canvas'))
PICKS = ('range', 'move')          # chosen on the video itself: neither a file that is linked in nor a setting
FPS = 24                           # the frames a range is counted in, the video models'
SHAPES = 200                       # of one selection
FOLLOWED = 1024                    # px, the longer side of the pictures a chosen thing is followed on


def painted(port):
    """Whether the input is a selection on a video: a mask of it, or a thing to be moved."""
    return port['type'] == 'move' or port['type'] == 'mask' and port.get('over') == 'video'


def placed(kind, places, inputs, outputs):
    """The places a node of this kind is offered in, once it is one: ValueError says what is missing. The canvas has its card anyway."""
    if kind is None:
        if places is not None:
            raise ValueError('places is for a node with a kind (%s)' % ' or '.join(EDITS))
        return None
    if kind not in EDITS:
        raise ValueError('kind is %s, or not written' % ' or '.join(EDITS))
    media, allowed = EDITS[kind], PLACES[EDITS[kind]]
    if edited(kind, inputs) is None:
        raise ValueError('a %s needs one %s input that is not optional: what is edited' % (kind, media))
    besides = [port['name'] for port in inputs if port['type'] in ('image', 'video', 'audio') and port['name'] != edited(kind, inputs)
               and not port.get('optional') and (port.get('many') or {}).get('min') != 0]
    if besides:
        raise ValueError('port %s: in a %s only what is edited is always given; make this one optional, or many with min 0' % (besides[0], kind))
    if any(port['type'] == 'file' and 'when' not in port for port in inputs):
        raise ValueError('a %s takes no file it cannot run without' % kind)
    main = next((port for port in outputs if port.get('main')), None)
    if main is None or main['type'] != media or 'many' in main or 'guide' in main:
        raise ValueError('the main output of a %s is one %s' % (kind, media))
    for types, name in ((('mask', 'move'), 'mask or move'), (('range',), 'range')):
        if sum(port['type'] in types for port in inputs) > 1:
            raise ValueError('a %s has one %s input' % (kind, name))
    if places is None:
        return list(allowed)
    if not isinstance(places, (list, tuple)) or not places or not set(map(str, places)) <= set(allowed):
        raise ValueError('places is a list of %s, for a %s' % (', '.join(allowed), kind))
    return [place for place in allowed if place in places]


def edited(kind, inputs):
    """The name of the input that is edited, or None."""
    found = [port['name'] for port in inputs if port['type'] == EDITS.get(kind) and 'many' not in port and not port.get('optional')]
    return found[0] if len(found) == 1 else None


def _number(value, least=-math.inf, most=math.inf):
    if type(value) not in (int, float) or not math.isfinite(value) or not least <= value <= most:
        raise ValueError('bad_value')
    return float(value)


def read(port, value):
    """What a page sent for a mask of a video, a move or a range, checked; None for nothing chosen. ValueError('bad_value')."""
    from . import region_video
    if value is None or value == '':
        return None
    if not isinstance(value, dict):
        raise ValueError('bad_value')
    if port['type'] == 'range':
        begins, ends = _number(value.get('from', 0), 0), value.get('to')
        ends = None if ends is None else _number(ends, 0)
        if ends is not None and ends <= begins:
            raise ValueError('bad_value')
        if 'longest' in port and (ends is None or ends - begins > port['longest'] + 1 / FPS):      # a handle stops at a frame
            raise ValueError('bad_value')
        return {'from': begins, 'to': ends}
    shapes = value.get('shapes')
    if not shapes:
        return None
    if not isinstance(shapes, list) or len(shapes) > SHAPES:
        raise ValueError('bad_value')
    try:
        found = dict(at=_number(value.get('at', 0), 0), shapes=region_video.shapes_of(shapes))
    except ValueError as error:
        if str(error) == region_video.EMPTY:
            return None
        raise ValueError('bad_value') from None
    # What FreeVideo found (plugin_finds): the thing in the rectangle is followed.
    for shape, sent in zip(found['shapes'], shapes):
        if shape['kind'] == 'rect' and not shape['subtract'] and sent.get('follow') is True:
            shape['follow'] = True
    # A press that was not dragged, or a rectangle outside the picture, chooses nothing.
    found['shapes'] = [shape for shape in found['shapes'] if shape['kind'] != 'rect' or shape['w'] > 0 and shape['h'] > 0]
    if all(shape['subtract'] for shape in found['shapes']):
        return None
    if port['type'] == 'move':
        found.update(dx=_number(value.get('dx'), -1, 1), dy=_number(value.get('dy'), -1, 1))
        if not (found['dx'] or found['dy'] or port.get('stay')):
            return None
    return found


def span(port, value, clip):
    """What `run` reads of a range: seconds, and frames as the video models count them. Nothing chosen is the whole clip, or as much
    of it from its beginning as the node takes; never more than there is."""
    whole = length(clip)
    begins, ends = (value['from'], value['to']) if value else (0., None)
    begins = min(begins, max(0., whole - 1 / FPS))
    ends = min([whole] + ([] if ends is None else [ends]) + ([begins + port['longest']] if 'longest' in port else []))
    first = round(begins * FPS)
    return dict(start=begins, end=ends, first=first, count=max(1, round(ends * FPS) - first))


def part(value, resolve):
    """A part of a video in the edit view, given as what is edited: {part: its file, first, count, sound}, frames of FPS a second as in
    region_video.parse, and the sample its sound begins at (32000 a second) where that is not where the pictures begin. `resolve` finds the file, or raises ValueError. ValueError('bad_value') for anything else."""
    if not isinstance(value, dict) or not {'part', 'first', 'count'} <= set(value) <= {'part', 'first', 'count', 'sound'} \
            or not all(type(value[name]) is int and value[name] >= 0 for name in set(value) - {'part'}) or value['count'] < 1:
        raise ValueError('bad_value')
    try:
        path = resolve(value['part'])
    except (OSError, ValueError):
        path = None
    if path is None:
        raise ValueError('bad_value')
    return dict(value, part=str(path))


def cut(path, value, folder):
    """The part alone, in a file of its own: its pictures without loss at their own times, its sound as it is stored. Pictures in a
    format H.264 does not hold become 4:2:0."""
    import av
    from .plugin_upright import open_media, sound_into
    long, begins = value['count'] / FPS, dict(video=value['first'] / FPS)
    begins['audio'] = value['sound'] / 32000 if 'sound' in value else begins['video']      # a part that was gone on from: the two begin apart
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    target, seen = folder / (Path(path).stem + '.mp4'), 0
    with open_media(path) as source, av.open(str(target), 'w') as output:
        video, sound = source.streams.video[0], source.streams.audio[0] if source.streams.audio else None
        video.thread_type = 'AUTO'
        zero, said = float((video.start_time or 0) * video.time_base), video.codec_context
        held = {one.name for one in av.codec.Codec('libx264', 'w').video_formats or ()}
        stream = video_colour.mark(video_threads.pin(output.add_stream('libx264', rate=video.average_rate or FPS, options=dict(qp='0', preset='ultrafast'))), video_colour.marks(said))
        stream.width, stream.height, stream.pix_fmt = said.width, said.height, said.pix_fmt if said.pix_fmt in held else 'yuv420p'
        stream.codec_context.time_base = video.time_base
        write_sound = sound_into(output, sound)
        shift = {one.index: round((zero + begins[one.type]) / one.time_base) for one in (video, sound) if one is not None}
        if min(begins.values()) > 1:
            source.seek(int((zero + min(begins.values())) * av.time_base))
        for packet in source.demux([one for one in (video, sound) if one is not None]):
            start = begins[packet.stream.type]
            inside = lambda time: time is not None and start - 1e-3 <= float(time * packet.time_base) - zero < start + long - 1e-3
            if packet.stream is video:
                for frame in packet.decode():
                    if inside(frame.pts):
                        frame.pict_type, frame.pts, seen = 0, frame.pts - shift[video.index], seen + 1
                        output.mux(stream.encode(frame))
            elif not packet.size:
                write_sound(packet)
            elif inside(packet.pts):
                packet.pts, packet.dts = packet.pts - shift[sound.index], packet.pts - shift[sound.index]
                write_sound(packet)
        output.mux(stream.encode())
    if not seen:
        raise ValueError('not_media')
    return str(target)


def _times(path):
    """(width, height, [pts of each frame], time base) of a video that is upright already."""
    from .plugin_upright import open_media
    with open_media(path) as source:
        video, times = source.streams.video[0], []
        video.thread_type, size = 'AUTO', None
        for frame in source.decode(video):
            times.append(frame.pts)
            size = size or (frame.width, frame.height)
        if not times or None in times:
            raise ValueError('not_media')
        return *size, times, video.time_base


def length(path):
    """The seconds a video lasts, its last picture's own time counted."""
    _, _, times, unit = _times(path)
    steps = sorted(after - before for before, after in zip(times, times[1:]))
    return float((times[-1] - times[0]) * unit) + (float(steps[len(steps) // 2] * unit) if steps else 1 / FPS)


def _followed(path, times, unit, value, part, tracker, folder):
    """`found(frame)`: [h, w] bool of the thing the points are on, through the frames of `part`, looked at in small; None outside it.
    The pictures lie in a file in `folder` while they are followed, and the masks are kept small: a long video fits any memory."""
    import numpy as np
    from .plugin_upright import open_media
    store, numbers, shape, masks = folder / 'pictures.raw', [], None, {}
    with open_media(path) as source, open(store, 'wb') as pictures:
        for number, frame in enumerate(source.decode(source.streams.video[0])):
            if number > part[-1]:
                break
            if number < part[0]:
                continue
            scale = min(1., FOLLOWED / max(frame.width, frame.height))
            picture = video_colour.rgb(frame, width=max(2, round(frame.width * scale)), height=max(2, round(frame.height * scale))).to_ndarray()
            shape = picture.shape
            pictures.write(np.ascontiguousarray(picture).data)       # written, not mapped: a full disk is an error here, not a crash
            numbers.append(number)
    height, width = shape[:2]
    seconds = [float((times[number] - times[0]) * unit) for number in numbers]
    points = [shape for shape in value['shapes'] if shape['kind'] == 'point']
    boxes = [shape for shape in value['shapes'] if shape.get('follow')]
    at = min(range(len(seconds)), key=lambda index: abs(seconds[index] - value['at']))
    clicked = ([(point['x'] * width, point['y'] * height) for point in points], [0 if point['subtract'] else 1 for point in points])
    # One thing at a time: a box as its two corners, labelled as the model knows them, and what was clicked with the first.
    prompts = [dict(frame=at, points=[(box['x'] * width, box['y'] * height), (min((box['x'] + box['w']) * width, width - 1), min((box['y'] + box['h']) * height, height - 1))]
                    + (clicked[0] if number == 0 else []), labels=[2, 3] + (clicked[1] if number == 0 else [])) for number, box in enumerate(boxes)] \
        or [dict(frame=at, points=clicked[0], labels=clicked[1])]

    def keep(index, mask):
        before = masks.get(numbers[index])
        bits = np.packbits(np.asarray(mask, dtype=bool))
        masks[numbers[index]] = zlib.compress((bits if before is None else bits | np.frombuffer(zlib.decompress(before), np.uint8)).tobytes(), 1)
    try:
        for prompt in prompts:
            tracker(np.memmap(store, np.uint8, 'r', shape=(len(numbers), *shape)), [prompt], keep)
    finally:
        with suppress(OSError):       # Windows, while an error still holds it: it goes with the folder of the run
            store.unlink()

    def found(number):
        if number not in masks:
            return None
        return np.unpackbits(np.frombuffer(zlib.decompress(masks[number]), np.uint8), count=height * width).reshape(height, width).astype(bool)
    return found


def _write(path, size, times, unit, picture):
    """A grey video without loss, a frame for each of the video's, at the same times: `picture(number)` is an L image."""
    import av
    with av.open(str(path), 'w', format='matroska') as output:
        stream = output.add_stream('ffv1', rate=FPS)
        stream.width, stream.height, stream.pix_fmt = *size, 'gray'
        stream.time_base = stream.codec_context.time_base = unit
        for number, time in enumerate(times):
            frame = av.VideoFrame.from_image(picture(number)).reformat(format='gray')
            frame.pts, frame.time_base = time - times[0], unit
            output.mux(stream.encode(frame))
        output.mux(stream.encode())


def selection(port, value, clip, folder, *, within=None, tracker=None):
    """What `run` reads of a selection on `clip`: the path of a grey video, white where chosen, as large as the clip and with its
    frames; for a move {from, to, dx, dy}, two of those and how far in pixels. A rectangle stays where it is, the thing under a
    point is followed; outside `within` (a range) nothing is followed. None: nothing was chosen, or nothing found."""
    import numpy as np
    from PIL import Image
    from . import region_video
    from .image_gen import region_edit
    width, height, times, unit = _times(clip)
    size, rects = (width, height), [shape for shape in value['shapes'] if shape['kind'] == 'rect' and not shape.get('follow')]
    added, removed = ([region_video._rect_mask(size, shape) for shape in rects if shape['subtract'] is taken] for taken in (False, True))
    begins, ends = (within['from'], within['to']) if within else (0., None)
    seconds = [float((time - times[0]) * unit) for time in times]
    part = [number for number, second in enumerate(seconds) if second >= begins - 1e-3 and (ends is None or second < ends - 1e-3)]
    if not part:
        return None
    follow = any(shape.get('follow') or shape['kind'] == 'point' and not shape['subtract'] for shape in value['shapes'])
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    found = _followed(clip, times, unit, value, part, tracker, folder) if follow else lambda number: None
    empty, seen = Image.new('L', size, 0), [False]

    def combine(masks):
        made = region_edit.combine_masks(size, masks, removed)
        seen[0] = seen[0] or not region_edit.selection_is_empty(made)
        return made
    still = combine(added) if added else empty

    def picture(number):
        thing = found(number)
        if thing is None:
            return still
        thing = Image.fromarray(thing.astype(np.uint8) * 255, 'L').resize(size, Image.Resampling.NEAREST)
        return combine([thing, *added])
    target = folder / 'area.mkv'
    _write(target, size, times, unit, picture)
    if not seen[0]:
        return None
    if port['type'] == 'mask':
        return str(target)
    dx, dy = round(value['dx'] * width), round(value['dy'] * height)
    if not (dx or dy):      # marked, and left where it is
        return {'from': str(target), 'to': str(target), 'dx': 0, 'dy': 0}

    def moved(number):
        # Shifted, never round the edge: what leaves the picture is gone.
        made = Image.new('L', size, 0)
        made.paste(picture(number), (dx, dy))
        return made
    there = folder / 'there.mkv'
    _write(there, size, times, unit, moved)
    return {'from': str(target), 'to': str(there), 'dx': dx, 'dy': dy}


class Unlike(ValueError):
    """A mask that is linked in is not of the video: `code`, and what to say with it."""
    def __init__(self, code, **more):
        super().__init__(code)
        self.code, self.more = code, more


def linked(path, clip, folder):
    """A mask video another node made, as `run` reads one that was chosen here: grey, as large as the clip, a frame for each of
    its frames, the nearest in time. One of another shape is refused and never stretched (`mask_size`), one that is more than a
    frame longer or shorter is not of this video (`bad_value`)."""
    from PIL import Image
    from .plugin_upright import open_media
    width, height, times, unit = _times(clip)
    wide, high, others, other = _times(path)
    if abs(wide * height / high - width) > 2 * max(1, height / high):
        raise Unlike('mask_size', mask=(wide, high), image=(width, height))
    seconds, moments = ([float((time - rows[0]) * base) for time in rows] for rows, base in ((times, unit), (others, other)))
    if abs(seconds[-1] - moments[-1]) > 1.5 / FPS:
        raise Unlike('bad_value')
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    target, at, picture = folder / 'area.mkv', -1, None
    with open_media(path) as source:
        coming = source.decode(source.streams.video[0])

        def nearest(number):
            nonlocal at, picture
            wanted = max(at, 0)
            while wanted + 1 < len(moments) and abs(moments[wanted + 1] - seconds[number]) <= abs(moments[wanted] - seconds[number]):
                wanted += 1
            if wanted > at:
                while at < wanted:
                    frame, at = next(coming), at + 1
                picture = Image.fromarray(video_colour.rgb(frame).to_ndarray()).convert('L')
                if picture.size != (width, height):
                    picture = picture_size.resize(picture, (width, height), Image.Resampling.BILINEAR)
            return picture
        _write(target, (width, height), times, unit, nearest)
    return str(target)


def changed(kind, given, made):
    """What an edit may not change of what it was given, in words for its author; None where it is as large and as long."""
    if EDITS.get(kind) != 'video':
        return None
    (width, height, times, unit), (wide, high, others, other) = _times(given), _times(made)
    if (width, height) != (wide, high):
        return 'the video came back as %d x %d and was given as %d x %d' % (wide, high, width, height)
    long, now = (float((rows[-1] - rows[0]) * base) for rows, base in ((times, unit), (others, other)))
    if abs(long - now) > 1.5 / FPS:
        return 'the video came back %.2f seconds long and was given with %.2f' % (now, long)
    return None
