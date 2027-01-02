"""Redraw or remove a selected area of one video part (Redraw area in the edit view).

The request names the part's video, which of its frames the part shows, the frame the selection was drawn on and its
shapes in 0-1 coordinates of the picture. Those frames are read at the canvas, encoded, and sampled once at full size with every unselected latent
cell held on the original (video_mask). The drawn pictures are laid over the original's inside the feathered
selection only, so every pixel outside it is the original's, and the original's own sound packets are kept. Frames
the part does not show stay as they are: the finished video still has room to make the part longer (SPARE each way).
Removing draws the selection with a fixed prompt of the engine's own; the user writes nothing.
"""
import json
import math
from pathlib import Path

import numpy as np

from . import picture_size, shared_file, video_colour

REMOVE_PROMPT = ('The same scene with nothing in that place: only the background and surroundings that were '
                 'behind it, continuous with the rest of the picture, as if the thing had never been there.')
SPARE = 240              # frames kept before and after the part of a longer video, at most: 10 s
NO_POINTS = 'Point selection cannot be used on a video yet; draw a rectangle.'
EMPTY = 'The selection is empty.'
SHAPE_KINDS = ('rect', 'point')


def shapes_of(shapes):
    """The rectangles and points of a selection, checked: places as shares of the picture, a rectangle clipped to it."""
    if not isinstance(shapes, list) or not shapes:
        raise ValueError(EMPTY)
    checked = []
    for shape in shapes:
        if not isinstance(shape, dict) or shape.get('kind') not in SHAPE_KINDS:
            raise ValueError('A selection shape must be a rectangle or a point')
        keys = ('x', 'y', 'w', 'h') if shape['kind'] == 'rect' else ('x', 'y')
        numbers = [shape.get(key) for key in keys]
        if not all(isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n) for n in numbers):
            raise ValueError('A selection shape needs numbers between 0 and 1')
        row = dict(kind=shape['kind'], subtract=bool(shape.get('subtract', False)), **dict(zip(keys, map(float, numbers))))
        if shape['kind'] == 'rect':
            # Clipped to the picture; a rectangle drawn past an edge keeps its part inside.
            x0, y0 = max(0., row['x']), max(0., row['y'])
            x1, y1 = min(1., row['x'] + row['w']), min(1., row['y'] + row['h'])
            if row['w'] < 0 or row['h'] < 0:
                raise ValueError('A selection rectangle needs a positive size')
            row.update(x=x0, y=y0, w=max(0., x1 - x0), h=max(0., y1 - y0))
        elif not (0 <= row['x'] <= 1 and 0 <= row['y'] <= 1):
            raise ValueError('A selection point must lie on the picture')
        checked.append(row)
    if all(row['subtract'] for row in checked):
        raise ValueError(EMPTY)
    return checked


def parse(value):
    """The request's region as a checked dict: clip (absolute path), frame, remove, shapes."""
    if isinstance(value, (str, bytes)):
        try:
            value = json.loads(value)
        except ValueError as error:
            raise ValueError('The selection could not be read') from error
    if not isinstance(value, dict):
        raise ValueError('The selection could not be read')
    clip = value.get('clip')
    if not isinstance(clip, str) or not clip or not Path(clip).is_absolute():
        raise ValueError('The part to redraw must be given by its absolute path')
    if 'state' in value:
        # The area and what is in it at the start come as a file somebody prepared (video_state).
        from .video_state import region
        return region(value)
    frame = value.get('frame', 0)
    if type(frame) is not int or frame < 0:
        raise ValueError('The selection frame must be a whole number')
    remove = value.get('remove', False)
    if not isinstance(remove, bool):
        raise ValueError('remove must be true or false')
    checked = shapes_of(value.get('shapes'))
    # How far a removal starts from the filled-in picture (0 = drawn from noise); the edit view does not send it.
    start = value.get('start', REMOVE_START)
    if not isinstance(start, (int, float)) or isinstance(start, bool) or not 0 <= start < 1:
        raise ValueError('start must be at least 0 and below 1')
    return dict(clip=clip, frame=frame, remove=remove, shapes=checked, start=float(start), **span_of(value))


def span_of(value):
    """Which frames of the video the part shows, and where its sound begins, as far as the request says so."""
    span = {}
    if value.get('sound') is not None:
        if type(value['sound']) is not int or value['sound'] < 0:
            raise ValueError('The sound of the part must be a whole number of samples')
        span['sound'] = value['sound']
    if value.get('first') is not None or value.get('count') is not None:
        first, count = value.get('first', 0), value.get('count')
        if type(first) is not int or first < 0 or type(count) is not int or count < 1:
            raise ValueError('The frames to redraw must be whole numbers')
        span.update(first=first, count=count)
    return span


def kept_from(first):
    """The first frame of the video the finished one keeps, for a part that starts at `first`. The sound is kept in whole
    packets of 1024 samples at 32000 a second, which begin with a frame every 96 frames."""
    return max(0, first - SPARE) // 96 * 96


def seams(region):
    """Where the part begins in the finished video: its frame and its sound sample (32000 a second). `sound`: the sample it
    begins with in the video redrawn, where that is not its first frame's (a part that went on from another)."""
    first = region.get('first', 0)
    start = kept_from(first)
    sound = region.get('sound', round(first * 32000 / 24))
    return dict(skip_frames=first - start, skip_audio_samples=max(0, sound - start * 32000 // 24))


def _rect_mask(size, shape):
    from PIL import Image, ImageDraw
    width, height = size
    mask = Image.new('L', size, 0)
    x0, y0 = round(shape['x'] * width), round(shape['y'] * height)
    x1, y1 = round((shape['x'] + shape['w']) * width), round((shape['y'] + shape['h']) * height)
    if x1 > x0 and y1 > y0:
        ImageDraw.Draw(mask).rectangle((x0, y0, x1 - 1, y1 - 1), fill=255)
    return mask


def frame_masks(region, frames, size, *, pictures=None, tracker=None):
    """One L mask (255 = redraw) per picture frame at `size` (width, height).

    Rectangles hold for the whole part. Points are followed through the part by `tracker(pictures, prompts)`
    ([T, H, W] bool for one object; gap-02c), which the caller supplies with the part's pictures.
    """
    from PIL import Image
    from .image_gen import region_edit
    rects = [shape for shape in region['shapes'] if shape['kind'] == 'rect']
    points = [shape for shape in region['shapes'] if shape['kind'] == 'point']
    added = [_rect_mask(size, shape) for shape in rects if not shape['subtract']]
    removed = [_rect_mask(size, shape) for shape in rects if shape['subtract']]
    tracked = None
    if points:
        if tracker is None:
            raise ValueError(NO_POINTS)
        prompt = dict(frame=min(max(0, region['frame'] - region.get('first', 0)), frames - 1),
                      points=[(p['x'] * size[0], p['y'] * size[1]) for p in points],
                      labels=[0 if p['subtract'] else 1 for p in points])
        tracked = np.asarray(tracker(pictures, [prompt]), dtype=bool)
        if tracked.shape[0] != frames:
            raise ValueError('The followed selection does not cover the part')
    still = region_edit.combine_masks(size, added, removed) if added else None
    masks = []
    for index in range(frames):
        if tracked is None:
            masks.append(still)
            continue
        moving = Image.fromarray(tracked[index].astype(np.uint8) * 255, 'L').resize(size, Image.Resampling.NEAREST)
        masks.append(region_edit.combine_masks(size, [moving, *([still] if still is not None else [])], removed))
    if all(region_edit.selection_is_empty(mask) for mask in masks):
        raise ValueError(EMPTY)
    return masks


def _span(region, total):
    """(first, count) of the part in a file of `total` frames: all of it where the request names none."""
    first = region.get('first', 0)
    if first >= total:
        raise ValueError('The part to redraw is not in the video')
    return first, min(region.get('count', total), total - first)


def _drawn(count):
    """The frame count the model draws for a part of `count` frames: its shortest video at least, in one pass."""
    from .geometry import aligned_frames
    from .redo_audio import MIN_FRAMES
    return aligned_frames(max(count, MIN_FRAMES))


def probe(region):
    """The part's length in 24 fps frames and the frame count the model draws for it (one pass)."""
    from .redo_audio import length
    count = _span(region, length(region['clip']))[1]
    return count, _drawn(count)


def read(region, canvas):
    """The part's pictures at the canvas as one array (frames drawn, H, W, 3), its length, and the file's (`total`)."""
    from . import redo_audio
    clip = redo_audio.opened(region['clip'], canvas)
    first, count = _span(region, clip['frames'])
    drawn = _drawn(count)
    pictures = next(iter(redo_audio.passes(region['clip'], canvas, clip['rate'], drawn, [first])))
    return dict(frames=count, total=clip['frames'], source=clip['source'], pictures=pictures)


# Removing starts the selection from keyframes the image model cleaned (region_clean), not from noise: the
# sampler holds the selected cells on that picture until this share of the way to clean, then finishes them
# with the part's own motion and light (0 = from noise). The video clock is shifted (shift 12): a clean share
# of 0.077 is reached after about half of the steps.
REMOVE_START = 0.077


def _blocks(values, scale):
    """(H, W, ...) averaged over scale x scale blocks (edges padded)."""
    h, w = -(-values.shape[0] // scale) * scale, -(-values.shape[1] // scale) * scale
    pad = [(0, h - values.shape[0]), (0, w - values.shape[1])] + [(0, 0)] * (values.ndim - 2)
    values = np.pad(values, pad, mode='edge')
    return values.reshape(h // scale, scale, w // scale, scale, *values.shape[2:]).mean((1, 3))


def _fill(picture, hole, scales=(16, 8, 4), iterations=120):
    """`picture` (H, W, 3) with the `hole` pixels filled smoothly from the colours around them (a coarse-to-fine
    harmonic fill: each hole cell becomes the mean of its neighbours), without new detail."""
    from PIL import Image
    filled = None
    for scale in scales:
        values = _blocks(picture.astype(np.float32), scale)
        open_ = _blocks(hole.astype(np.float32), scale) > 0
        if filled is None:
            values[open_] = values[~open_].mean(0) if (~open_).any() else 128
        else:
            up = np.stack([np.asarray(picture_size.resize(Image.fromarray(filled[..., c]), open_.shape[::-1], Image.Resampling.BILINEAR))
                           for c in range(3)], -1)
            values[open_] = up[open_]
        for _ in range(iterations):
            padded = np.pad(values, ((1, 1), (1, 1), (0, 0)), mode='edge')
            mean = (padded[:-2, 1:-1] + padded[2:, 1:-1] + padded[1:-1, :-2] + padded[1:-1, 2:]) / 4
            values[open_] = mean[open_]
        filled = values
    size = (picture.shape[1], picture.shape[0])
    big = np.stack([np.asarray(picture_size.resize(
        Image.fromarray(filled[..., c]), (filled.shape[1] * scales[-1], filled.shape[0] * scales[-1]), Image.Resampling.BILINEAR))
        for c in range(3)], -1)[:size[1], :size[0]]
    out = picture.astype(np.float32).copy()
    out[hole] = big[hole]
    return np.clip(out + .5, 0, 255).astype(np.uint8)


def _dilate(mask, radius):
    """`mask` grown by `radius` px in a square (numpy only)."""
    out = mask
    for axis in (0, 1):
        padded = np.pad(out, [(radius, radius) if a == axis else (0, 0) for a in (0, 1)])
        n = out.shape[axis]
        out = np.logical_or.reduce([np.take(padded, range(k, k + n), axis=axis) for k in range(2 * radius + 1)])
    return out


def keyframes(count, every=26):
    """Sorted unique frame indices of a `count`-frame clip: both ends and evenly spaced ones between, at most
    `every` frames apart."""
    if count <= 0:
        raise ValueError('The clip has no frames')
    if every < 1:
        raise ValueError('every must be at least 1')
    segments = max(1, -(-(count - 1) // every))
    return sorted({int(round(i * (count - 1) / segments)) for i in range(segments + 1)})


def _from_keyframes(picture, hole, clean, index, ring):
    marks = sorted(clean)
    before = [m for m in marks if m <= index]
    after = [m for m in marks if m >= index]
    lo = before[-1] if before else after[0]
    hi = after[0] if after else before[-1]
    weight = 0. if hi == lo else (index - lo) / (hi - lo)
    blended = clean[lo].astype(np.float32) * (1 - weight) + clean[hi].astype(np.float32) * weight
    shift = np.zeros(3, np.float32)
    if ring.any():
        shift = picture[ring].astype(np.float32).mean(0) - blended[ring].mean(0)
    out = picture.copy()
    out[hole] = np.clip(np.floor(blended[hole] + shift + .5), 0, 255).astype(np.uint8)
    return out


# Removing takes more than the selected thing: its contact shadow and reflection fall below and beside it, and a
# selection the shape of the thing gets that shape filled in again by the image model (a ball becomes a bun).
# Each frame's selection becomes its bounding box grown by these shares of its size (left/right, top, bottom).
REMOVE_SIDES, REMOVE_TOP, REMOVE_BOTTOM = .25, .15, .45


def kept_area(region, size):
    """One L mask (255 = kept) of the subtract rectangles at `size` (width, height), or None without any."""
    from PIL import ImageChops
    rects = [_rect_mask(size, s) for s in region['shapes'] if s['kind'] == 'rect' and s['subtract']]
    if not rects:
        return None
    out = rects[0]
    for rect in rects[1:]:
        out = ImageChops.lighter(out, rect)
    return out


def removal_masks(masks, kept=None):
    """Each frame's selection as its grown bounding box (L images like frame_masks, 255 = selected); an empty
    frame stays empty."""
    from PIL import Image
    out = []
    for mask in masks:
        mask = np.asarray(mask)
        selected = mask >= 128 if mask.dtype != bool else mask
        box = np.zeros(selected.shape, np.uint8)
        rows, columns = np.nonzero(selected)
        if rows.size:
            height, width = selected.shape
            top, bottom, left, right = rows.min(), rows.max() + 1, columns.min(), columns.max() + 1
            tall, wide = bottom - top, right - left
            box[max(0, int(top - REMOVE_TOP * tall) - 8):min(height, int(bottom + REMOVE_BOTTOM * tall) + 8),
                max(0, int(left - REMOVE_SIDES * wide) - 8):min(width, int(right + REMOVE_SIDES * wide) + 8)] = 255
        if kept is not None:
            box[np.asarray(kept) >= 128] = 0      # the cut-out areas stay the original
        out.append(Image.fromarray(box, mode='L'))
    return out


def prefill(pictures, masks, grow=8, clean=None):
    """The part's pictures with each frame's selection (grown by `grow` px, so the edge of the thing goes too)
    filled from around it: the start of a removal. With `clean` ({frame: cleaned picture}) the hole is taken from
    the two nearest cleaned keyframes, blended by time and shifted to the frame's own brightness around the hole."""
    if clean is not None:
        if not clean:
            raise ValueError('clean needs at least one picture')
        clean = {int(k): np.asarray(v) for k, v in clean.items()}
        for value in clean.values():
            if value.shape != pictures.shape[1:]:
                raise ValueError('A cleaned picture must have the shape of the frames')
    out = np.empty_like(pictures)
    for index, picture in enumerate(pictures):
        hole = np.asarray(masks[min(index, len(masks) - 1)], dtype=np.uint8) >= 128
        if grow:
            hole = _dilate(hole, grow)
        if not hole.any():
            out[index] = picture
        elif clean is None:
            out[index] = _fill(picture, hole)
        else:
            ring = _dilate(hole, 4) & ~hole
            out[index] = _from_keyframes(picture, hole, clean, index, ring)
    return out


def sampler_data(latent, masks, width, height, *, start=None, start_from=REMOVE_START):
    """video_mask's input: the original latent held outside the selection; the sound is drawn and not used.
    With `start` (the pre-filled part's latent) the selection is finished from it rather than drawn from noise."""
    from .video_mask import token_mask
    cells = token_mask(masks, latent.shape[2], width, height)
    data = dict(video=latent, video_mask=cells, audio=None, audio_mask='keep')
    if start is not None:
        data.update(start_video=start, start_from=float(start_from))
    return data, float(cells.mean())


def _pictures(path):
    import av
    from .continuation_tail import _picture
    with av.open(str(path)) as container:
        for frame in video_colour.frames(container):
            yield _picture(frame, container.streams.video[0].sample_aspect_ratio)


def _around(region, clip):
    """The original's pictures the finished video has before and after the part, at the part's size: two iterators."""
    from . import redo_audio
    first, count = _span(region, clip['total'])
    start, end = kept_from(first), min(clip['total'], first + count + SPARE)
    height, width = clip['pictures'].shape[1:3]

    def pictures(begin, stop):
        if stop > begin:
            canvas = dict(width=width, height=height)
            for one in redo_audio.passes(region['clip'], canvas, clip['source']['fps'], 1, range(begin, stop)):
                yield one[0]
    return pictures(start, first), pictures(first + count, end), start, end


def _sound_between(reader, stream, start, end):
    """The original's sound packets of the frames kept, as they are, from the start of the finished video."""
    whole = start == 0 and end is None
    shift = 0 if whole else round(start / 24 / stream.time_base)
    stop = None if end is None else end / 24 / stream.time_base
    for packet in reader.demux(stream):
        if packet.dts is None or not packet.size:
            continue
        if not whole:
            if start and packet.pts < shift or stop is not None and packet.pts >= stop:
                continue
            packet.pts, packet.dts = packet.pts - shift, packet.dts - shift
        yield packet


def compose(drawn, region, clip, masks, output, kept=None):
    """The finished video at 24 fps: drawn pictures inside each feathered selection over the original's for the part
    (`clip`, as read), the frames around it and the original's sound packets as they are. `drawn` is the decoded sample
    (an MP4)."""
    import av
    from fractions import Fraction
    from PIL import Image
    from . import video_threads
    from .comfy_metadata import _copy_stream
    from .continuation_tail import FPS
    from .video_mask import paste_back
    output = Path(output)
    pictures, total = clip['pictures'], clip['frames']
    height, width = pictures.shape[1:3]
    before, after, start, end = _around(region, clip)
    temporary = output.with_name(output.stem + '.part.mp4')
    count = written = 0
    with av.open(region['clip']) as reader, \
            av.open(str(temporary), 'w', format='mp4', options={'movflags': 'use_metadata_tags+faststart'}) as writer:
        stream = video_colour.written(writer.add_stream('libx264', rate=FPS))
        stream.width, stream.height, stream.pix_fmt = width, height, 'yuv420p'
        # The kept area is encoded a second time; a finer quality than a new video's keeps it close to the original.
        stream.options = {'crf': '16'}
        video_threads.pin(stream)      # after the options: it adds to them
        sound = reader.streams.audio[0] if reader.streams.audio else None
        sound_out = _copy_stream(writer, sound) if sound is not None else None

        def write(picture):
            nonlocal written
            frame = av.VideoFrame.from_image(picture)
            frame.pts, frame.time_base = written, Fraction(1, FPS)
            for packet in stream.encode(frame):
                writer.mux(packet)
            written += 1

        for picture in before:
            write(Image.fromarray(picture))
        for index, made in enumerate(_pictures(drawn)):
            if index >= total:
                break
            original = Image.fromarray(pictures[index])
            made = made if made.size == original.size else picture_size.resize(made, original.size, Image.Resampling.LANCZOS)
            pasted = paste_back([original], [made], [masks[index]])[0]
            if kept is not None:
                # The cut-out areas are the original's pixels, hard.
                keep = np.asarray(kept) >= 128
                array = np.array(pasted)
                array[keep] = pictures[index][keep]
                pasted = Image.fromarray(array)
            write(pasted)
            count += 1
        for picture in after:
            write(Image.fromarray(picture))
        for packet in stream.encode(None):
            writer.mux(packet)
        if sound_out is not None:
            for packet in _sound_between(reader, sound, start, end if end < clip['total'] else None):
                packet.stream = sound_out
                writer.mux(packet)
    if count != total:
        temporary.unlink(missing_ok=True)
        raise ValueError('The drawn part is shorter than the original')
    shared_file.replace(temporary, output)
    return dict(frames=written, sound_kept=sound_out is not None)
