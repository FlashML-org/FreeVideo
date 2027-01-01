"""The one place that opens a picture file. Only the formats FreeVideo reads are tried, whatever the file is called.

Pillow knows some forty formats; a file in any other one is refused as a file that is not a picture is. The order is the
order they are tried in."""

FORMATS = ('PNG', 'JPEG', 'WEBP', 'BMP', 'TIFF', 'GIF', 'AVIF')     # a phone's MPO is opened as JPEG
MOST_PIXELS = 2**28      # 268 million: a small file can unfold into any size; the photos of today's phones have 200 million
_SCALED = (0xC0, 0xC1, 0xC2)                                         # the JPEG kinds that decode at a reduced scale


def open_picture(source):
    """`PIL.Image.open` for the formats above: a path or a binary stream in, the same lazy picture out."""
    image = open_stored(source)
    return _eight_bits(image) if image.mode.startswith('I;16') else image


def open_stored(source, formats=FORMATS):
    """The same with a picture of 16-bit greys left as it is stored, for a caller that tells them apart. `formats`: fewer of them."""
    from PIL import Image
    if Image.MAX_IMAGE_PIXELS == 89478485:        # Pillow's own number; it refuses a picture of twice as many
        Image.MAX_IMAGE_PIXELS = MOST_PIXELS // 2
    image = Image.open(source, formats=formats)
    if image.format in ('JPEG', 'MPO') and not _scales(image.fp):
        # Every other kind decodes at its own size only: asking for a smaller one is not taken.
        image.draft = lambda mode, size: None
    return image


def _eight_bits(image):
    """A picture of 16-bit greys (a scan, a depth map) in the 256 greys it is shown with. Pillow turns every value above 255
    into white where such a picture is made RGB."""
    with image:
        wide = image if image.mode == 'I;16' else image.convert('I')      # the other byte order cannot be scaled as it is
        grey = wide.point(lambda value: value * (1 / 257) + .5).convert('L')
        grey.info, grey.format = {key: value for key, value in image.info.items() if key != 'transparency'}, image.format
        grey.getexif().update(image.getexif())
    return grey


def shown_size(path):
    """(width, height) of the picture at `path` as it is shown: a photo taken upright is higher than wide."""
    with open_picture(path) as picture:
        # Pillow may tell a TIFF's size as it is shown already; its own tags say how it is stored, as `size` does for the other kinds.
        width, height = (picture.tag_v2[256], picture.tag_v2[257]) if picture.format == 'TIFF' else picture.size
        return (height, width) if picture.getexif().get(0x0112, 1) in (5, 6, 7, 8) else (width, height)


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
