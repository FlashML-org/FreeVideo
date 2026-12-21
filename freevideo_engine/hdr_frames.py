"""HDR video (HLG and PQ, as phones record it) shown on an ordinary screen.

An HDR frame read as if it were ordinary looks grey and pale. Here its light is worked out from the signal (BT.2100)
for a screen whose white is 203 nits (BT.2408), and the result is an 8-bit BT.709 frame. This is what Apple's own
conversion does, and where tests/test_hdr_frames.py takes its numbers from. HLG says how to be shown on any screen,
so all of it fits. PQ says the light itself, up to far more than such a screen has: from half of white on it is eased in.
The maths is done once per curve, into a table over brightness and the two colour values; each frame is then looked up
in it, the colour values interpolated. A Dolby Vision clip of a phone (profile 8.4) carries an HLG picture and is
read as that.
"""
from concurrent.futures import ThreadPoolExecutor
import functools

PQ, HLG = 16, 18          # the transfer of a frame (H.273)
WHITE = 203.              # nits: the white of an ordinary picture (BT.2408)
HLG_GAMMA = .909          # BT.2100's system gamma for a screen that bright: 1.2 + .42 log10(203 / 1000)
KNEE, PQ_PEAK = .54, 1000 / WHITE   # of white: PQ light is kept as it is up to the knee, and reaches white at the peak
STRIPS = 4


def is_hdr(frame):
    transfer = getattr(frame, 'color_trc', None)
    return getattr(transfer, 'value', transfer) in (PQ, HLG)


def _light(signal, transfer):
    """R'G'B' (BT.2020, 0..1) -> light on the screen, 1 its white. HLG is made brighter by the brightness of the three
    together: each by its own would change the colours."""
    import numpy as np
    if transfer == PQ:
        power = signal ** (1 / 78.84375)
        return 10000 / WHITE * (np.maximum(power - .8359375, 0) / (18.8515625 - 18.6875 * power)) ** (1 / .1593017578125)
    scene = np.where(signal <= .5, signal ** 2 / 3, (np.exp((signal - .55991073) / .17883277) + .28466892) / 12)
    luminance = scene @ np.array([.2627, .678, .0593], np.float32)
    return np.maximum(luminance, 1e-6)[..., None] ** (HLG_GAMMA - 1) * scene


def _soften(light):
    """Kept up to the knee, then a shoulder that reaches 1 at the peak."""
    import numpy as np
    room, most = 1 - KNEE, (PQ_PEAK - KNEE) / (1 - KNEE)
    over = np.maximum(light - KNEE, 0) / room
    return np.where(light > KNEE, np.minimum(KNEE + room * over * (1 + over / most ** 2) / (1 + over), 1), light)


@functools.lru_cache(maxsize=2)
def _tables(transfer):
    """Y, U and V of the ordinary picture (x 64) by 10-bit Y / 4, U / 16 and V / 16; grey falls on a point of the table."""
    import numpy as np
    y, u, v = np.meshgrid((np.arange(256, dtype=np.float32) * 4 - 64) / 876, (np.arange(64, dtype=np.float32) * 16 - 512) / 896,
                          (np.arange(64, dtype=np.float32) * 16 - 512) / 896, indexing='ij')
    red, blue = y + 1.4746 * v, y + 1.8814 * u
    signal = np.clip(np.stack([red, (y - .2627 * red - .0593 * blue) / .678, blue], -1), 0, 1)
    light = _light(signal, transfer)
    if transfer == PQ:
        top = light.max(-1, keepdims=True)
        # Half of it keeps the hue, half lets bright colours grow pale, as film does.
        light = (light * (_soften(top) / np.maximum(top, 1e-9)) + _soften(light)) / 2
    to_709 = np.array([[1.6605, -.5876, -.0728], [-.1246, 1.1329, -.0083], [-.0182, -.1006, 1.1187]], np.float32)
    shown = np.clip(light @ to_709.T, 0, 1) ** (1 / 2.4)
    luma = shown @ np.array([.2126, .7152, .0722], np.float32)
    planes = 16 + 219 * luma, 128 + 224 * (shown[..., 2] - luma) / 1.8556, 128 + 224 * (shown[..., 0] - luma) / 1.5748
    return tuple((np.clip(plane, 0, 255) * 64).astype(np.uint16).ravel() for plane in planes)


def sdr(frame, width=None, height=None):
    """The frame as an ordinary 8-bit BT.709 one; a frame that is not HDR comes back as it is.

    Told the size it will be used in, a larger frame is made smaller first. The size that comes back is even, near that
    one: the caller still asks for its own. The mark to turn the picture by is not carried over.
    """
    if not is_hdr(frame):
        return frame
    import av
    import numpy as np
    transfer = getattr(frame.color_trc, 'value', frame.color_trc)
    width, height = (max(2, (min(side or whole, whole) + 1) // 2 * 2) for side, whole in ((width, frame.width), (height, frame.height)))
    small = frame.reformat(width=width, height=height, format='yuv420p10le', dst_color_range=1)
    whole = av.VideoFrame(width, height, 'yuv420p')
    whole.pts = frame.pts
    if frame.time_base is not None:
        whole.time_base = frame.time_base
    whole.colorspace, whole.color_range = 1, 1
    tables = _tables(transfer)
    sides = ((height, width), (height // 2, width // 2), (height // 2, width // 2))
    luma, *colour = (np.frombuffer(plane, np.uint16).reshape(-1, plane.line_size // 2)[:h, :w] for plane, (h, w) in zip(small.planes, sides))
    made = [np.frombuffer(plane, np.uint8).reshape(-1, plane.line_size)[:h, :w] for plane, (h, w) in zip(whole.planes, sides)]

    def strip(first, last):
        rows = luma[2 * first:2 * last]
        corner, weight = [], []
        for plane in colour:
            value = plane[first:last]
            low = np.minimum(value >> 4, 62).astype(np.int32)
            corner.append(low)
            weight.append((value - (low << 4)).astype(np.uint32))
        (u, v), (u_part, v_part) = corner, weight
        mean = np.minimum((rows[::2, ::2].astype(np.int32) + rows[1::2, ::2] + rows[::2, 1::2] + rows[1::2, 1::2] + 8) >> 4, 255) << 12
        at = mean | u << 6 | v
        corners = ((at, (16 - u_part) * (16 - v_part)), (at + 1, (16 - u_part) * v_part),
                   (at + 64, u_part * (16 - v_part)), (at + 65, u_part * v_part))

        def between(table):
            return sum(table.take(where) * part for where, part in corners)
        made[1][first:last], made[2][first:last] = ((between(table) + 8192) >> 14 for table in tables[1:])
        # Brightness has four times the points: each from its nearest colour, put right by what the four share.
        nearest = (u + (u_part >= 8)) << 6 | v + (v_part >= 8)
        right = (between(tables[0]) >> 8).astype(np.int32) - tables[0].take(mean | nearest)
        spread = [np.repeat(np.repeat(value, 2, 0), 2, 1) for value in (nearest, right)]
        bright = tables[0].take(np.minimum((rows + 2) >> 2, 255).astype(np.int32) << 12 | spread[0]) + spread[1]
        made[0][2 * first:2 * last] = np.clip((bright + 32) >> 6, 0, 255)

    cuts = [height // 2 * number // STRIPS for number in range(STRIPS + 1)]
    with ThreadPoolExecutor(STRIPS) as pool:
        list(pool.map(strip, cuts[:-1], cuts[1:]))
    return whole
