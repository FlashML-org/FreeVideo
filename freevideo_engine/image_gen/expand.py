"""A picture made larger: more is painted around it, and the picture itself stays, pixel for pixel.

How much is added at each side is given in the picture's own pixels, and makes the frame the picture stands in. The model is shown the frame with grey
where nothing is yet and paints the whole of it, at a size it is good at. What it painted is then laid around the picture:
it is off by a few pixels where the picture stands, so that is measured and evened out, and so are the colours along the
picture's edge. Whatever size the model painted at, the picture keeps its own.

Here is what a request comes to, with nothing that needs numpy or Pillow: the service reads this file as it starts, and
pages without either do too. The pixels are in expand_paint.py, for the worker that has the model.
"""

from ..picture_open import MOST_PIXELS      # a picture larger than that could not be opened here again

SIDES = ('left', 'top', 'right', 'bottom')
WORDS = ('Outpaint the image: replace the solid gray areas with a seamless continuation of the scene, '
         'keeping the existing picture unchanged.')
SHOWS = ' In the new areas: %s'
STEP, LEAST = 32, 256
LEAST_PIXELS = 1024 * 1024      # a small frame is painted at this size and made smaller: the model paints little ones badly
# The largest it is painted at first; what is larger is enlarged. Left grey or flat, of ten pictures each: one at 1.05 MP,
# three at 1.57, five at 2.1, and seven of twenty at the model's own 4.3 MP even after a second try. At 2.1 MP the new parts are
# clearly finer than at 1.05, so that is tried first and LEAST_PIXELS after it (expand_paint.paint).
MOST_PAINTED = 2 ** 21
STAGE = 4                       # a frame of more than so many times the picture is painted in more than one go
LONGEST = 16                    # times its short side: no strip the model cannot be shown
NOTHING_PAINTED = 'expand_unpainted'


def frame_for(value, size):
    """The frame for a picture of ``size`` with {left, top, right, bottom} more pixels at its sides, as {width, height, x, y}:
    x and y are the picture's upper left corner in it. ValueError."""
    if not isinstance(value, dict) or set(value) != set(SIDES) or any(type(v) is not int for v in value.values()):
        raise ValueError('invalid_request')
    if min(value.values()) < 0 or not any(value.values()):
        raise ValueError('invalid_dimensions')
    width, height = size[0] + value['left'] + value['right'], size[1] + value['top'] + value['bottom']
    if width * height > MOST_PIXELS or max(width, height) > LONGEST * min(width, height):
        raise ValueError('invalid_dimensions')
    return dict(width=width, height=height, x=value['left'], y=value['top'])


def words(prompt):
    said = (prompt or '').strip()
    return WORDS + (SHOWS % said if said else '')


def canvas(frame, most):
    """The size to paint a frame at: its own when it is between LEAST_PIXELS and ``most`` pixels, else its shape at the nearer."""
    width, height = frame
    scale = (min(max(width * height, LEAST_PIXELS), most) / (width * height)) ** .5
    scale = max(scale, LEAST / min(width, height))
    sides = [max(LEAST, round(side * scale / STEP) * STEP) for side in frame]
    if sides[0] * sides[1] > most:      # both were rounded up
        sides = [max(LEAST, int(side * scale / STEP) * STEP) for side in frame]
    return tuple(sides)


def stages(frame, picture):
    """The frames to paint one after the other, the last one ``frame`` itself, each around what the one before gave. Around a
    picture that fills little of its frame the model paints nothing, or the picture as one that hangs there."""
    (w, h), width, height = picture, frame['width'], frame['height']
    count = 1
    while width * height > STAGE ** count * w * h:
        count += 1
    out, x, y = [], 0, 0
    for k in range(1, count):
        want, low, high = w * h * (width * height / (w * h)) ** (k / count), 0., 1.
        for _ in range(30):
            part = (low + high) / 2
            low, high = (part, high) if (w + part * (width - w)) * (h + part * (height - h)) < want else (low, part)
        left, top = round(low * frame['x']), round(low * frame['y'])
        out.append(dict(width=w + left + round(low * (width - w - frame['x'])), height=h + top + round(low * (height - h - frame['y'])),
                        x=left - x, y=top - y))
        x, y = left, top
    return [*out, dict(frame, x=frame['x'] - x, y=frame['y'] - y)]


def place(frame, picture, made):
    """Where the picture stands on the canvas: whole pixels, as (left, top, right, bottom)."""
    kx, ky = made[0] / frame['width'], made[1] / frame['height']
    left, top = round(frame['x'] * kx), round(frame['y'] * ky)
    return left, top, max(left + 1, round((frame['x'] + picture[0]) * kx)), max(top + 1, round((frame['y'] + picture[1]) * ky))
