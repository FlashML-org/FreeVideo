"""Shared display-time rule for retained previews and original-media exports."""
from fractions import Fraction
import struct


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


def display_frame(frame):
    """Bake the container's display rotation into pixels (PyAV does not autorotate)."""
    rotation = frame.rotation % 360
    if not rotation:
        return frame
    import av
    import numpy as np
    if rotation % 90 == 0:
        pixels = np.rot90(frame.to_ndarray(format='rgb24'), rotation // 90)
        return av.VideoFrame.from_ndarray(np.ascontiguousarray(pixels), format='rgb24')
    return av.VideoFrame.from_image(frame.to_image().rotate(rotation, expand=True))


def frame_not_after(timestamp, number, fps=24):
    """Whether a decoded source frame may be displayed at timeline frame number.

    Consume every frame satisfying this predicate, including duplicate PTS;
    keep the last consumed frame until the next one is due.
    """
    return timestamp <= Fraction(number, fps)


def last_frame_end(timestamp, frame, rate):
    """Use the decoded last-frame duration; average FPS can be wrong for VFR."""
    duration = getattr(frame, 'duration', 0)
    return timestamp + (duration * frame.time_base if duration and frame.time_base
                        else Fraction(1, 1) / rate)
