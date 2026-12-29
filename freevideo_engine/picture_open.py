"""The one place that opens a picture file. Only the formats FreeVideo reads are tried, whatever the file is called.

Pillow knows some forty formats; a file in any other one is refused as a file that is not a picture is. The order is the
order they are tried in."""

FORMATS = ('PNG', 'JPEG', 'WEBP', 'BMP', 'TIFF', 'GIF', 'AVIF')     # a phone's MPO is opened as JPEG
MOST_PIXELS = 2**28      # 268 million: a small file can unfold into any size; the photos of today's phones have 200 million
_SCALED = (0xC0, 0xC1, 0xC2)                                         # the JPEG kinds that decode at a reduced scale


def open_picture(source):
    """`PIL.Image.open` for the formats above: a path or a binary stream in, the same lazy picture out."""
    from PIL import Image
    if Image.MAX_IMAGE_PIXELS == 89478485:        # Pillow's own number; it refuses a picture of twice as many
        Image.MAX_IMAGE_PIXELS = MOST_PIXELS // 2
    image = Image.open(source, formats=FORMATS)
    if image.format in ('JPEG', 'MPO') and not _scales(image.fp):
        # Every other kind decodes at its own size only: asking for a smaller one is not taken.
        image.draft = lambda mode, size: None
    return image


def shown_size(path):
    """(width, height) of the picture at `path` as it is shown: a photo taken upright is higher than wide."""
    with open_picture(path) as picture:
        turned = picture.getexif().get(0x0112, 1) in (5, 6, 7, 8)
        return picture.size[::-1] if turned else picture.size


def _scales(stream):
    """Whether the JPEG at the start of `stream` is a kind that can be decoded smaller. Anything unusual: no."""
    if stream is None:
        return False
    place = stream.tell()
    try:
        stream.seek(0)
        if stream.read(2) != b'\xff\xd8':
            return False
        while True:
            mark = stream.read(4)
            if len(mark) < 4 or mark[0] != 0xFF:
                return False
            kind, length = mark[1], int.from_bytes(mark[2:], 'big')
            if kind in _SCALED:
                return True
            # Tables, notes and the restart interval stand before the frame; another frame kind or data does not.
            if length < 2 or not (kind in (0xC4, 0xDB, 0xDD, 0xFE) or 0xE0 <= kind <= 0xEF):
                return False
            stream.seek(length - 2, 1)
    finally:
        stream.seek(place)
