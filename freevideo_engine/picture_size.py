"""The one place that makes a picture larger or smaller where the result goes into a film, a new picture or a model.

A picture is resized along its width and along its height, and every pixel is rounded in between, so the order shows in the last
digit of the result. Pillow does the width first up to version 12 and chooses by the work it costs from 13 on. The order is fixed
here to the one it always was: the same picture gives the same film whatever version of Pillow is installed."""
import math


def resize(image, size, resample=None, box=None):
    """`image.resize(size, resample, box)` with the width first, as Pillow 12 does it. Without `resample`: bicubic."""
    from PIL import Image
    how = Image.Resampling
    resample = how.BICUBIC if resample is None else resample
    size, whole = tuple(size), (0, 0, *image.size)
    box = whole if box is None else tuple(box)
    if resample == how.NEAREST or image.mode in ('1', 'P') or image.size == size and box == whole:
        return image.resize(size, resample, box)      # nothing is rounded in between
    if image.mode in ('LA', 'RGBA'):        # colours weighed by their opacity, once for both directions
        return resize(image.convert({'LA': 'La', 'RGBA': 'RGBa'}[image.mode]), size, resample, box).convert(image.mode)
    (width, height), (left, top, right, bottom) = image.size, box
    if height > width * 100 and size[1] < height:       # a strip: Pillow 12 does these the other way round
        return image.resize((width, size[1]), resample, (0, top, width, bottom)).resize(size, resample, (left, 0, right, size[1]))
    return image.resize((size[0], height), resample, (left, 0, right, height)).resize(size, resample, (0, top, size[0], bottom))


def fit(image, size, resample=None):
    """`ImageOps.fit`: the middle of the picture, cropped to the shape of `size` and brought to it."""
    (width, height), shape = image.size, size[0] / size[1]
    if width / height == shape:
        wide, high = width, height
    elif width / height > shape:
        wide, high = shape * height, height
    else:
        wide, high = width, width / shape
    left, top = (width - wide) * .5, (height - high) * .5
    return resize(image, size, resample, (left, top, left + wide, top + high))


def contain(image, size, resample=None):
    """`ImageOps.contain`: the whole picture, as large as `size` lets it be."""
    (width, height), shape = image.size, size[0] / size[1]
    if width / height > shape:
        size = size[0], round(height / width * size[0])
    elif width / height < shape:
        size = round(width / height * size[1]), size[1]
    return resize(image, size, resample)


def within(image, side, resample=None):
    """The whole picture, no side longer than `side`, never larger than it was."""
    return image if max(image.size) <= side else contain(image, (side, side), resample)


def shrink(image, side):
    """`image.thumbnail((side, side))` of a decoded RGB picture, as a new one: no side longer than `side`, never larger than it was.
    One with transparency or a palette is converted first by the caller; as it is, it would come out otherwise than there."""
    width, height = image.size
    if width <= side and height <= side:
        return image
    shape = width / height

    def nearest(number, off):
        return max(min(math.floor(number), math.ceil(number), key=off), 1)
    if shape <= 1:
        size = nearest(side * shape, lambda n: abs(shape - n / side)), side
    else:
        size = side, nearest(side / shape, lambda n: 0 if n == 0 else abs(shape - side / n))
    # First by whole numbers down to twice the size, as Pillow does it for speed.
    factors = int(width / size[0] / 2.) or 1, int(height / size[1] / 2.) or 1
    if factors == (1, 1):
        return resize(image, size)
    small = image.reduce(factors)
    return resize(small, size, None, (0, 0, width / factors[0], height / factors[1]))
