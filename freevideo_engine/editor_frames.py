"""Shared display-time rule for retained previews and original-media exports."""
from fractions import Fraction
import struct

from . import video_colour
from .hdr_frames import is_hdr, sdr


def picture_stream(container):
    """The file's first video stream, or None. The cover kept in a music file is told as one too: it is not a video."""
    import av.stream
    attached = getattr(getattr(av.stream, 'Disposition', None), 'attached_pic', 0)     # an older PyAV cannot tell
    return next((stream for stream in container.streams.video if not (attached and stream.disposition & attached)), None)


def orientation(frame):
    """(rows and columns swapped, then rows reversed, then columns reversed): what a player does to a saved picture to
    show it upright. From the file's own matrix, which also says mirrored; `frame.rotation` cannot."""
    data = frame.side_data.get('DISPLAYMATRIX')
    if data is None:
        return False, False, False
    a, b, _, c, d = struct.unpack('=9i', bytes(data))[:5]
    if abs(b) + abs(c) > abs(a) + abs(d):
        return True, b < 0, c < 0
    return False, d < 0, a < 0


def shown_size(frame, pixel=None):
    """The width and height a frame is shown in: upright, its pixels square (`pixel`: the stream's sample aspect ratio)."""
    width, height = frame.width, frame.height
    if pixel and pixel > 1:
        width = round(width * pixel)
    elif pixel and pixel > 0:
        height = round(height / pixel)
    return (height, width) if orientation(frame)[0] else (width, height)


def shown_mark(path):
    """What a player changes in a video's saved pictures (turned, mirrored, pixels made square, HDR, read as
    BT.709 without a mark), or None for a video
    shown as it is saved, or one that cannot be read. For keys of what was made from the pictures."""
    import av
    try:
        with av.open(str(path)) as container:
            stream = container.streams.video[0]
            frame = next(container.decode(stream))
            turn, pixel, hdr = orientation(frame), stream.sample_aspect_ratio, is_hdr(frame)
            read = frame.colorspace != video_colour.told(container, frame).colorspace     # an unmarked file read as BT.709
    except (av.FFmpegError, IndexError, StopIteration, OSError):
        return None
    square = not pixel or pixel == 1
    return None if square and not any(turn) and not hdr and not read else [
        *map(int, turn), '1' if square else str(pixel), *['hdr'] * hdr, *['bt709'] * read]


def turned(pixels, frame):
    """`pixels` (rows, columns, ...) of `frame` turned as a player shows them; the array itself when nothing is to be done."""
    lying, upside, mirrored = orientation(frame)
    if lying:
        pixels = pixels.swapaxes(0, 1)
    if upside or mirrored:
        pixels = pixels[::-1 if upside else 1, ::-1 if mirrored else 1]
    return pixels


def shown_pixels(frame, pixel=None, *, size=None, format='rgb24', **options):
    """The frame as a player shows it, as an array: upright, its pixels square, HDR as an ordinary screen shows it; or
    fitted to `size` (width, height). An ordinary frame with nothing to turn is converted once (video_colour.rgb)."""
    import numpy as np
    width, height = size or shown_size(frame, pixel)
    if orientation(frame)[0]:
        width, height = height, width
    ordinary = sdr(frame, width, height)
    return np.ascontiguousarray(turned(video_colour.rgb(ordinary, format, width=width, height=height, **options).to_ndarray(), frame))


def display_frame(frame, pixel=None, *, size=None):
    """Bake the container's display rotation into pixels (PyAV does not autorotate), make the pixels square, and HDR ordinary.
    `size` (width, height), when known: what the picture will be drawn in. A larger HDR one comes back in it, since its
    colours take six times as long at 4K; an ordinary one is never made smaller here."""
    import av
    if frame.rotation % 90:
        return av.VideoFrame.from_image(video_colour.rgb(sdr(frame)).to_image().rotate(frame.rotation, expand=True))
    if not is_hdr(frame) and not any(orientation(frame)) and shown_size(frame, pixel) == (frame.width, frame.height):
        return frame
    if not is_hdr(frame) or size and any(drawn > own for drawn, own in zip(size, shown_size(frame, pixel))):
        size = None
    return av.VideoFrame.from_ndarray(shown_pixels(frame, pixel, size=size), format='rgb24')


def frame_not_after(timestamp, number, fps=24):
    """Whether a decoded source frame may be displayed at timeline frame number.

    Consume every frame satisfying this predicate, including duplicate PTS;
    keep the last consumed frame until the next one is due. Matroska and FLV
    keep whole milliseconds, and the start taken off a time is rounded too: up
    to one late is that frame's own time, or a third of a 24 fps film shows
    the frame before it again.
    """
    return timestamp <= Fraction(number, fps) + Fraction(1, 1000)


def last_frame_end(timestamp, frame, rate):
    """Use the decoded last-frame duration; average FPS can be wrong for VFR."""
    duration = getattr(frame, 'duration', 0)
    return timestamp + (duration * frame.time_base if duration and frame.time_base
                        else Fraction(1, 1) / rate)


def readable_frames(container, stream):
    """The frames of a stream, damage passed over as the import's preview does it: a packet the decoder refuses is
    skipped, and a file that cannot be read any further ends there."""
    import av
    packets = container.demux(stream)
    while True:
        try:
            packet = next(packets)
        except (StopIteration, av.error.InvalidDataError):
            return
        try:
            frames = packet.decode()
        except av.error.InvalidDataError:
            continue
        yield from frames


def sound_place(stamp, due, rate):
    """Where a piece of sound goes, in samples: right after the one before (`due`) unless its own time says a real gap or
    overlap. Matroska keeps whole milliseconds only: every piece placed by its own time leaves a hole or an overlap of
    some samples at each, heard as a buzz."""
    return due if due is not None and abs(stamp - due) <= rate // 50 else stamp
