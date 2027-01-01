"""One way of writing colour into every video FreeVideo makes: BT.709 numbers, and marks that say so.

A video file holds brightness and two colour differences, and the numbers that turn them back into red, green and blue
are either BT.601's or BT.709's. Files used to be written with BT.601's and without a word about it, while players take
an unmarked HD file for BT.709: a saturated red or green was shown up to 34 of 255 off. A file without marks that
FreeVideo made is therefore BT.601, and that is also how swscale reads one.
"""
import threading
from contextlib import contextmanager

BT709, UNSAID, BT601 = 1, 2, 5  # AVColorSpace: the matrix
LIMITED, FULL = 1, 2            # AVColorRange
MARKS = (BT709, 1, 1, LIMITED)  # matrix, primaries, transfer, range
RGB = (0, 1, 1, FULL)           # of a file that keeps red, green and blue as they are
STRIP = 32                      # rows of colour converted at a time


def marks(context):
    """What a stream's codec context says of its colours: (matrix, primaries, transfer, range); 2, 2, 2, 0 says nothing."""
    return tuple(int(value) for value in (context.colorspace, context.color_primaries, context.color_trc, context.color_range))


def mark(stream, values=MARKS):
    """Have an output stream say these colours (before its first frame)."""
    context = stream.codec_context
    context.colorspace, context.color_primaries, context.color_trc, context.color_range = values
    return stream


def matrix(frame):
    return BT709 if int(frame.colorspace) == BT709 else BT601


def _between(source, to):
    """The 3 x 3 numbers that take (Y, Cb, Cr) of one matrix to the other's, black and grey at 0, in limited-range steps."""
    import numpy as np
    def numbers(which):
        red, blue = (.2126, .0722) if which == BT709 else (.299, .114)
        light = np.array([red, 1 - red - blue, blue])
        rows = np.stack([light, (np.array([0, 0, 1]) - light) / (2 * (1 - blue)), (np.array([1, 0, 0]) - light) / (2 * (1 - red))])
        return rows * np.array([[219], [224], [224]])
    return (numbers(to) @ np.linalg.inv(numbers(source))).astype(np.float32)


def _rematrixed(frame, source, to):
    """A limited-range yuv420p frame with the other matrix's numbers. Computed here in one step: swscale goes through
    RGB and cuts each value off, which left the picture up to 7 of 255 darker."""
    import av
    import numpy as np
    height, width = frame.height, frame.width
    down, across = (height + 1) // 2, (width + 1) // 2
    planes = [np.frombuffer(plane, np.uint8).reshape(plane.height, plane.line_size)[:rows, :columns]
              for plane, rows, columns in zip(frame.planes, (height, down, down), (width, across, across))]
    rows = _between(source, to)
    result = av.VideoFrame(width, height, 'yuv420p')
    out = [np.zeros((plane.height, plane.line_size), np.uint8) for plane in result.planes]
    # In strips that stay in the processor's cache: a whole 4K frame at once took over ten times as long.
    for top in range(0, down, STRIP):
        blue, red = (plane[top:top + STRIP].astype(np.float32) - 128 for plane in planes[1:])
        light = planes[0][2 * top:2 * (top + STRIP)]
        more = np.repeat(np.repeat(rows[0, 1] * blue + rows[0, 2] * red, 2, 0), 2, 1)[:light.shape[0], :width]
        out[0][2 * top:2 * top + light.shape[0], :width] = np.clip(light + more + .5, 16, 235)
        for plane, row in zip(out[1:], rows[1:]):
            plane[top:top + STRIP, :across] = np.clip(row[1] * blue + row[2] * red + 128 + .5, 16, 240)
    for plane, value in zip(result.planes, out):
        plane.update(value)
    return result


def converted(frame, format, to=BT709, width=None, height=None):
    """The frame as the YUV `format` with the numbers of matrix `to`, limited range, at `width` x `height` (its own size
    when not given). The frame itself when it already is all that."""
    size = width or frame.width, height or frame.height
    result, source = frame, to
    if frame.format.is_rgb:
        result = frame.reformat(*size, format, dst_colorspace=to, dst_color_range=LIMITED)
    else:
        source, full = matrix(frame), int(frame.color_range) == FULL
        middle = 'yuv420p' if source != to else format
        if full or (frame.width, frame.height, frame.format.name) != (*size, middle):
            result = frame.reformat(*size, middle, src_colorspace=source, dst_colorspace=source,
                                    src_color_range=FULL if full else LIMITED, dst_color_range=LIMITED)
        if source != to:
            result = _rematrixed(result, source, to)
            if format != middle:
                result = result.reformat(format=format, src_colorspace=to, dst_colorspace=to, src_color_range=LIMITED, dst_color_range=LIMITED)
        elif result is frame:
            if (int(frame.colorspace), int(frame.color_range)) != (to, LIMITED):
                frame.colorspace, frame.color_range = to, LIMITED
            return frame
    result.colorspace, result.color_range = to, LIMITED
    result.pts, result.pict_type = frame.pts, frame.pict_type
    if frame.time_base:
        result.time_base = frame.time_base
    return result


class _Written:
    """An output stream that takes frames as they come and writes them in BT.709."""

    def __init__(self, stream):
        object.__setattr__(self, '_stream', stream)

    def encode(self, *frame):
        if not frame or frame[0] is None:
            return self._stream.encode(*frame)      # the end of the stream, asked for as the caller asked
        return self._stream.encode(converted(frame[0], self._stream.pix_fmt))

    def __getattr__(self, name):
        return getattr(self._stream, name)

    def __setattr__(self, name, value):
        setattr(self._stream, name, value)


def written(stream):
    """An output video stream, marked, whose frames are converted as they are encoded. Every encoder of a video a person
    gets goes through this one."""
    return _Written(mark(stream))


_READ = {}      # what files without marks are read as, by path, time and size
_HELD = threading.local()       # the converters of a thread inside many_frames, by what they convert


def _own_note(path):
    """Whether the file holds the note libx264 and libx265 leave, as every video made here has."""
    import av
    try:
        with av.open(path) as container:
            packet = next(container.demux(video=0), None)       # libx264's note; libx265's is in the stream's header
            head = (bytes(packet)[:4096] if packet is not None and packet.size else b'') + bytes(
                container.streams.video[0].codec_context.extradata or b'')
    except (av.FFmpegError, OSError):
        return False
    return b'x264 - core' in head or b'x265 (build' in head


def unmarked(container):
    """The matrix to read a file's pictures with when it does not name one: BT.601 for a video made here before the marks
    (a work's folder, or the encoder's note, which a renamed copy keeps), else what players take: BT.709 for HD."""
    from pathlib import Path
    stream = container.streams.video[0]
    if min(stream.width or 0, stream.height or 0) < 720:
        return BT601
    path = Path(container.name)
    try:
        stat = path.stat()
    except OSError:             # not read from a file
        return BT601
    key = str(path), stat.st_mtime_ns, stat.st_size
    known = _READ.get(key)
    if known is None:
        own = any((path.parent / name).is_file() for name in ('video.request.json', 'video.debug.json')) or _own_note(str(path))
        known = BT601 if own else BT709
        if len(_READ) >= 256:
            _READ.clear()       # another thread may be reading here: only what is held is answered
        _READ[key] = known
    return known


def rgb(frame, format='rgb24', *, width=None, height=None, interpolation='BILINEAR'):
    """The frame in red, green and blue (an RGB frame of `format`), at `width` x `height` (its own size when not given).

    Every picture that is read out of a video goes through here. Left to its shortest way, the library cuts the fraction
    of each value off: a coloured picture comes back 1 to 1.5 of 255 darker, and again each time it is written and read.
    Both of these together round instead; either alone does not."""
    from av.video.reformatter import Interpolation
    if frame.format.is_rgb:
        return frame.reformat(width or frame.width, height or frame.height, format, interpolation=interpolation)
    for name in ('ACCURATE_RND', 'FULL_CHR_H_INT'):
        interpolation = Interpolation[interpolation] if isinstance(interpolation, str) else interpolation
        interpolation |= getattr(Interpolation, name, 0)
    held, size = getattr(_HELD, 'converters', None), (width or frame.width, height or frame.height)
    if held is None:
        return frame.reformat(*size, format, interpolation=interpolation)
    # One per kind of colours: whether a converter makes its tables again when the colours change is up to the library.
    kind = (frame.format.name, frame.width, frame.height, int(frame.colorspace), int(frame.color_range),
            int(getattr(frame, 'color_primaries', 0) or 0), int(getattr(frame, 'color_trc', 0) or 0), *size, format, int(interpolation))
    if kind not in held:
        if len(held) >= 4:      # two films in a transition, and a picture over them
            held.clear()
        from av.video.reformatter import VideoReformatter
        held[kind] = VideoReformatter()
    return held[kind].reformat(frame, *size, format, interpolation=interpolation)


@contextmanager
def many_frames():
    """For work that reads a film from end to end: until it is done, this thread converts pictures of one kind with one
    converter. A new one for each frame makes its tables again, which takes as long as converting. They are let go at the
    end, since each has threads of its own: a page's thread that kept them would have more with every size it has read."""
    if getattr(_HELD, 'converters', None) is not None:
        yield
        return
    _HELD.converters = {}
    try:
        yield
    finally:
        _HELD.converters = None


def told(container, frame):
    """A decoded frame, told the matrix it is to be read with when its file names none. The file is never changed."""
    if frame is not None and int(frame.colorspace) == UNSAID and not frame.format.is_rgb and unmarked(container) == BT709:
        frame.colorspace = BT709
    return frame


def frames(container, stream=None):
    """container.decode for the pictures of a video, each told how to be read."""
    for frame in container.decode(stream if stream is not None else container.streams.video[0]):
        yield told(container, frame)
