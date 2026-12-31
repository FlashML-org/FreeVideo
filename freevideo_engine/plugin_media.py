"""What a picture or a video of a plugin carries besides what is seen and heard: where and when it was taken, the device, a
second picture. bare(data) gives the file without it.

A list of what may stay, never of what has to go: every part of the file is looked at, and one that is not needed to show it
goes. A file whose structure is not understood to its end is Unclear, and is not published. Nothing is encoded again, except a
picture that was held sideways: that is written in the note that goes. A video is put into a new file: its picture and its first
sound, and nothing that only lay beside them.
"""
from __future__ import annotations

import base64
import io
import re
import struct
import zlib
from urllib.parse import unquote


class Unclear(Exception):
    """Not a picture or video that can be read to its end, or one with parts that cannot be taken out."""


def bare(name, data):
    """The bytes to publish. The same bytes when there was nothing to take out."""
    try:
        return _boxed(_film(data)) if name.lower().endswith('.mp4') else _picture(data)
    except Unclear:
        raise
    except Exception as error:   # noqa: BLE001 - whatever is wrong with it, it cannot be checked
        raise Unclear('it cannot be read') from error


# A picture or a video written as letters (base64) within a page, a style or code, known by how each kind begins; also over several
# lines (or with \n written for each), with \/ for / as some write JSON, and with - and _ for + and /.
_LETTER = r'(?:[A-Za-z0-9+_-]|\\?/)'
_WITHIN = re.compile(r'(?:iVBORw0KGgo|(?:(?<![A-Za-z0-9+/_-])|(?<=\\[nrt]))(?:\\?/9j\\?/|_9j_|UklGR|AAAA[A-Za-z0-9+/_-][GWm2]Z0eXB))%s{24,}'
                     r'(?:(?:(?:\\r)?\\n|\\?\r?\n)[ \t]*(?:[A-Za-z0-9+]|\\?/)+)*={0,2}' % _LETTER)
_LINE = re.compile(r'(?:\\r)?\\n|\\?\r?\n')
# Other ways to write one, which nothing here reads: as a data address of another kind, in numbers, or with its letters disguised.
_ADDRESS = re.compile(r'data:(image|video)/([\w.+-]+)((?:;[\w=.+-]+)*),', re.I)
_ONE = r'(?:0x|\\x|%%)%s[\s,]*'
_NUMBERS = re.compile('|'.join((
    r'(?<![0-9a-f])(?:ffd8ff|89504e470d0a1a0a|52494646[0-9a-f]{8}57454250)[0-9a-f]{200}',
    ''.join(_ONE % one for one in ('ff', 'd8', 'ff')) + r'(?:(?:0x|\\x)[0-9a-f]{1,2}[\s,]*){100}', ''.join(_ONE % one for one in ('89', '50', '4e', '47')) + r'(?:(?:0x|\\x)[0-9a-f]{1,2}[\s,]*){100}',
    r'(?<!\d)(?:255,\s*216,\s*255|137,\s*80,\s*78,\s*71)(?:,\s*\d{1,3}){100}')), re.I)
SMALL = 300     # letters: a dot or a line, no photo
MOST_TURNS = 50


def _written(text):
    """(start, end, letters, bytes) of each picture and video written in a text."""
    match = _WITHIN.search(text)
    while match:
        lines, ends, at = [], [], match.start()
        for line in _LINE.split(match[0]):
            at = text.index(line, at) + len(line)
            if lines and _WITHIN.match(line.lstrip()):        # the next one begins here
                break
            lines.append(re.sub(r'[\\\s]', '', line))
            ends.append(at)
        # What follows on lines of their own may be words: it ends where it is whole, and that is where a line is of another length.
        turns = [n for n in range(1, len(lines) + 1) if n == len(lines) or len(lines[n]) != len(lines[n - 1])]
        short = next((n for n in range(2, len(lines) + 1) if len(lines[n - 1]) < len(lines[1])), len(lines))
        for count in [*turns[:MOST_TURNS], short]:
            letters = ''.join(lines[:count])
            data = _letters(letters)
            if _whole(data):
                break
        yield match.start(), ends[count - 1], letters, data
        match = _WITHIN.search(text, ends[count - 1])


def _letters(written):
    plain = written.rstrip('=').replace('-', '+').replace('_', '/')
    return base64.b64decode(plain + '=' * (-len(plain) % 4)) if len(plain) % 4 != 1 else b''


def _whole(data):
    if data[4:8] == b'ftyp':
        at = 0
        while 0 <= at < len(data):
            size = int.from_bytes(data[at:at + 4], 'big')
            size = int.from_bytes(data[at + 8:at + 16], 'big') if size == 1 else size
            at = at + size if size >= 8 else -1
        return at == len(data)
    return data.endswith((b'IEND\xaeB`\x82', b'\xff\xd9')) or data[:4] == b'RIFF' and struct.unpack('<I', data[4:8])[0] + 8 == len(data)


def bare_within(text):
    """(text, how many pictures and videos are written in it, how many of them had something taken out). Unclear as bare: one is
    not read to its end, such as one put together from pieces, or is written in a way that is not read here."""
    out, at, noted, held = [], 0, 0, 0
    for start, end, letters, data in _written(text):
        clean = bare('.mp4' if data[4:8] == b'ftyp' else '', data)
        held += 1
        if clean != data:
            noted += 1
            write = base64.urlsafe_b64encode if '-' in letters or '_' in letters else base64.b64encode
            out += text[at:start], write(clean).decode('ascii')
            at = end
    _all_read(text)
    return ''.join([*out, text[at:]]), held, noted


def _all_read(text):
    """Unclear when a picture or a video is written in it in a way _written does not see."""
    if _NUMBERS.search(text):
        raise Unclear('a picture written in numbers')
    for match in _ADDRESS.finditer(text):
        rest = re.compile(r'[^\s"\'`)<>]*').match(text, match.end())[0]
        if match[2].lower().startswith('svg'):
            if ';base64' in match[3].lower():
                try:
                    drawn = base64.b64decode(re.sub(r'\\', '', unquote(rest)) + '===').decode('utf-8')
                except ValueError as error:
                    raise Unclear('it cannot be read') from error
                if bare_within(drawn)[1]:
                    raise Unclear('a picture within a drawing within a text')
        elif len(rest) > SMALL and not _WITHIN.match(text, match.end()):
            raise Unclear('a picture of another kind')
    if re.search(r'%2f|\\u002f|\\x2f|%2b|\\u002b|\\x2b|\\u003d', text, re.I):
        plain = re.sub(r'\\u00([0-7][0-9a-f])|\\x([0-7][0-9a-f])|%([0-7][0-9a-f])', lambda m: chr(int(m[1] or m[2] or m[3], 16)), text, flags=re.I)
        if [row[3] for row in _written(plain)] != [row[3] for row in _written(text)]:
            raise Unclear('a picture with its letters disguised')


def shown(name, data):
    """[{type, data, width, height}] of the pictures and videos in a file as it goes out (bare, or bare_within): the file itself, and each
    one written in its text. For a person to look at; the size is None for one that does not say it."""
    try:
        text = None if b'\0' in data else data.decode('utf-8')
    except UnicodeDecodeError:
        text = None
    if text is None:
        return [dict(zip(('width', 'height'), _size(data)), type=_type(data), data=data)]
    drawn = [dict(zip(('width', 'height'), _drawn(text)), type='image/svg+xml', data=data)] if name.lower().endswith('.svg') else []
    return drawn + [dict(zip(('width', 'height'), _size(one)), type=_type(one), data=one) for _, _, _, one in _written(text)]


def _drawn(text):
    """The proportions of a drawing; it has no size of its own."""
    root = re.search(r'<svg\b[^>]*>', text)
    box = root and re.search(r'\bviewBox\s*=\s*["\']\s*[-\d.e]+[\s,]+[-\d.e]+[\s,]+([\d.]+)[\s,]+([\d.]+)', root[0])
    sides = box.groups() if box else [side and side[1] for side in (root and re.search(r'\b%s\s*=\s*["\']\s*([\d.]+)(?:px)?\s*["\']' % one, root[0]) for one in ('width', 'height'))]
    try:
        wide, high = (float(side) for side in sides)
        most = max(wide, high)
        return (max(1, round(1000 * wide / most)), max(1, round(1000 * high / most))) if min(wide, high) > 0 else (1000, 1000)
    except (TypeError, ValueError, OverflowError):
        return 1000, 1000


def _type(data):
    return 'video/mp4' if data[4:8] == b'ftyp' else 'image/png' if data[:4] == b'\x89PNG' else 'image/webp' if data[:4] == b'RIFF' else 'image/jpeg'


def _size(data):
    try:
        if data[4:8] == b'ftyp':
            import av
            with av.open(io.BytesIO(data)) as film:
                picture = film.streams.video[0]
                wide, high, turn = picture.width, picture.height, 0
                for frame in film.decode(picture):
                    turn = getattr(frame, 'rotation', 0) or 0
                    break
                return (high, wide) if turn % 180 else (wide, high)
        from .picture_open import open_stored
        with open_stored(io.BytesIO(data), ('JPEG', 'PNG', 'WEBP')) as image:
            return image.size
    except Exception:   # noqa: BLE001 - it is still listed, by its name
        return None, None


# ---------------------------------------------------------------- pictures

def _picture(data):
    from PIL import Image
    from .picture_open import open_stored
    # A phone's .jpg with a second picture in it is "MPO" to Pillow; only its first picture is taken.
    with open_stored(io.BytesIO(data), ('JPEG', 'PNG', 'WEBP')) as image:
        kind = 'JPEG' if image.format == 'MPO' else image.format
        moves = kind != 'JPEG' and getattr(image, 'n_frames', 1) > 1
        image.load()
        turn = _TURNED.get(_held(image.info.get('exif')))
        if turn is not None and not moves:
            out = io.BytesIO()
            how = dict(lossless=True) if data[12:16] == b'VP8L' or b'VP8L' in data[:64] else dict(quality=95)
            image.transpose(Image.Transpose(turn)).save(out, format=kind, **(how if kind != 'PNG' else {}), exif=b'', icc_profile=image.info.get('icc_profile'))
            data = out.getvalue()
        elif not moves:
            data = _covered(image, data)
    return dict(JPEG=_jpeg, PNG=_png, WEBP=_webp)[kind](data)


def _covered(image, data):
    """A cut-out keeps the colours of what was cut away under what is seen through. Written again without them when there are any."""
    if image.format not in ('PNG', 'WEBP') or image.mode not in ('RGBA', 'LA') or image.format == 'WEBP' and b'VP8L' not in data[:64]:
        return data
    from PIL import Image, ImageStat
    through = image.getchannel('A').point(lambda one: 0 if one else 255)
    if through.getbbox() is None or all(low == high for low, high in ImageStat.Stat(image, through).extrema[:-1]):
        return data
    out = io.BytesIO()
    image.paste((0,) * len(image.getbands()), mask=through)
    image.save(out, format=image.format, **(dict(lossless=True) if image.format == 'WEBP' else {}), exif=b'', icc_profile=image.info.get('icc_profile'))
    return out.getvalue()


_TURNED = {2: 0, 3: 3, 4: 1, 5: 5, 6: 4, 7: 6, 8: 2}      # the way it was held -> Image.Transpose, as ImageOps.exif_transpose has it


def _held(exif):
    """From the note a browser reads too; Pillow also believes an XMP one, and would turn a picture nobody sees turned."""
    from PIL import Image
    if not exif:
        return 1
    note = Image.Exif()
    try:
        note.load(exif)
        return note.get(0x0112, 1)
    except Exception:   # noqa: BLE001 - a note that cannot be read turns nothing, and goes
        return 1


# ---------------------------------------------------------------- colours

ICC_KEPT = (b'rXYZ', b'gXYZ', b'bXYZ', b'wtpt', b'bkpt', b'chad', b'rTRC', b'gTRC', b'bTRC', b'kTRC', b'gamt', b'cicp',
            b'A2B0', b'A2B1', b'A2B2', b'A2B3', b'B2A0', b'B2A1', b'B2A2', b'B2A3', b'D2B0', b'D2B1', b'D2B2', b'D2B3', b'B2D0', b'B2D1', b'B2D2', b'B2D3')


def _colours(profile):
    """A colour profile with what turns its numbers into colours. A screenshot carries the screen's own, with the screen's name
    and serial number and the time it was made."""
    count = struct.unpack('>I', profile[128:132])[0]
    if profile[36:40] != b'acsp' or count > 200:
        raise Unclear('a colour profile that cannot be read')
    parts = {}
    for at in range(132, 132 + 12 * count, 12):
        name, start, size = struct.unpack('>4sII', profile[at:at + 12])
        if start + size > len(profile):
            raise Unclear('a colour profile that cannot be read')
        if name in ICC_KEPT:
            parts[name] = profile[start:start + size]
    said = b'colours'
    if profile[8] >= 4:
        parts[b'desc'] = parts[b'cprt'] = struct.pack('>4sIII2s2sII', b'mluc', 0, 1, 12, b'en', b'US', 2 * len(said), 28) + said.decode().encode('utf-16-be')
    else:
        parts[b'desc'] = struct.pack('>4sII', b'desc', 0, len(said) + 1) + said + bytes(1 + 4 + 4 + 2 + 1 + 67)
        parts[b'cprt'] = b'text' + bytes(4) + said + b'\0'
    table, body, places = struct.pack('>I', len(parts)), b'', {}
    for name, part in sorted(parts.items()):
        if part not in places:      # the same curve for red, green and blue is held once
            places[part] = 132 + 12 * len(parts) + len(body)
            body += part + bytes(-len(part) % 4)
        table += struct.pack('>4sII', name, places[part], len(part))
    head = bytearray(profile[:128])
    head[0:4] = struct.pack('>I', 132 + 12 * len(parts) + len(body))
    for start, stop in ((4, 8), (24, 36), (40, 44), (48, 56), (80, 128)):      # program, time, system, device, maker, its own number
        head[start:stop] = bytes(stop - start)
    return bytes(head) + table + body


def _jpeg(data):
    out, at, profile = [data[:2]], 2, {}
    while True:
        while data[at:at + 2] == b'\xff\xff':
            at += 1
        if data[at:at + 1] != b'\xff' or at + 2 > len(data):
            raise Unclear('not a JPEG to its end')
        mark = data[at + 1]
        if mark == 0xd9:       # what follows the end is another picture, or a phone's short video
            if profile:
                whole = _colours(b''.join(profile[n] for n in sorted(profile)))
                rows = [whole[n:n + 65519] for n in range(0, len(whole), 65519)]
                first = 2 if out[1:] and out[1][:2] == b'\xff\xe0' else 1
                out[first:first] = [b'\xff\xe2' + struct.pack('>H', len(row) + 16) + b'ICC_PROFILE\0' + bytes([n, len(rows)]) + row for n, row in enumerate(rows, 1)]
            return b''.join(out) + b'\xff\xd9'
        size = struct.unpack('>H', data[at + 2:at + 4])[0]
        part, end = data[at + 4:at + 2 + size], at + 2 + size
        if size < 2 or end > len(data):
            raise Unclear('not a JPEG to its end')
        if mark == 0xe0 and part.startswith(b'JFIF\0') and len(part) >= 14:
            out.append(b'\xff\xe0\0\x10' + part[:12] + b'\0\0')       # without the small picture it may hold
        elif mark == 0xe2 and part.startswith(b'ICC_PROFILE\0'):
            profile[part[12]] = part[14:]
        elif mark == 0xee and part.startswith(b'Adobe') and len(part) >= 12:
            out.append(b'\xff\xee\0\x0e' + part[:12])
        elif 0xc0 <= mark <= 0xcf and mark != 0xc8 or mark in (0xda, 0xdb, 0xdc, 0xdd):
            out.append(data[at:end])
        at = end
        if mark == 0xda:       # the picture itself, up to the next mark that is not part of it
            while True:
                at = data.find(b'\xff', at)
                if at < 0 or at + 1 >= len(data):
                    raise Unclear('not a JPEG to its end')
                if data[at + 1] == 0 or 0xd0 <= data[at + 1] <= 0xd7:
                    at += 2
                    continue
                break
            out.append(data[end:at])


PNG_KEPT = (b'IHDR', b'PLTE', b'IDAT', b'IEND', b'tRNS', b'cHRM', b'gAMA', b'iCCP', b'sBIT', b'sRGB', b'cICP', b'bKGD', b'pHYs', b'acTL', b'fcTL', b'fdAT')


def _png(data):
    out, at, moves, framed = [data[:8]], 8, False, False
    while at + 12 <= len(data):
        size, kind = struct.unpack('>I4s', data[at:at + 8])
        end = at + 12 + size
        if end > len(data):
            break
        moves, framed = moves or kind == b'acTL', framed or kind == b'fcTL'
        if kind == b'IDAT' and moves and not framed:
            raise Unclear('a picture that moves, with another one nobody sees')
        if kind == b'iCCP':
            unpack = zlib.decompressobj()
            profile = unpack.decompress(data[at + 8:end - 4].split(b'\0', 1)[1][1:], 1 << 24)
            part = b'colours\0\0' + zlib.compress(_colours(profile))
            out.append(struct.pack('>I', len(part)) + kind + part + struct.pack('>I', zlib.crc32(kind + part)))
        elif kind in PNG_KEPT:
            out.append(data[at:end])
        if kind == b'IEND':
            return b''.join(out)
        at = end
    raise Unclear('not a PNG to its end')


WEBP_KEPT = (b'VP8 ', b'VP8L', b'VP8X', b'ALPH', b'ANIM', b'ANMF', b'ICCP')


def _webp(data):
    whole = 8 + struct.unpack('<I', data[4:8])[0]
    if whole > len(data) + 1:
        raise Unclear('not a WebP to its end')
    parts = _riff(data[12:whole])
    return data[:4] + struct.pack('<I', len(parts) + 4) + b'WEBP' + parts


def _riff(data):
    out, at = [], 0
    while at < len(data):
        if at + 8 > len(data):
            raise Unclear('not a WebP to its end')
        kind, size = struct.unpack('<4sI', data[at:at + 8])
        part = data[at + 8:at + 8 + size]
        if len(part) != size:
            raise Unclear('not a WebP to its end')
        if kind == b'VP8X':
            part = bytes([part[0] & ~0x0c]) + part[1:]      # says that a note about the picture follows: none does now
        elif kind == b'ANMF':
            part = part[:16] + _riff(part[16:])
        elif kind == b'ICCP':
            part = _colours(part)
        if kind in WEBP_KEPT:
            out.append(struct.pack('<4sI', kind, len(part)) + part + b'\0' * (len(part) % 2))
        at += 8 + size + size % 2
    return b''.join(out)


# ---------------------------------------------------------------- video

# {box: what may be in it}. A box is emptied where it stands, so that every place the file points to stays right.
HELD = {
    b'moov': (b'mvhd', b'trak', b'mvex', b'iods'),
    b'trak': (b'tkhd', b'edts', b'mdia', b'tref'),
    b'mdia': (b'mdhd', b'hdlr', b'elng', b'minf'),
    b'minf': (b'vmhd', b'smhd', b'dinf', b'stbl', b'hdlr'),
    b'stbl': (b'stsd', b'stts', b'ctts', b'cslg', b'stsc', b'stsz', b'stz2', b'stco', b'co64', b'stss', b'stps', b'sdtp', b'sgpd', b'sbgp'),
    b'moof': (b'mfhd', b'traf'),
    b'traf': (b'tfhd', b'tfdt', b'trun', b'sdtp', b'sgpd', b'sbgp'),
}
TOP = (b'ftyp', b'styp', b'moov', b'moof', b'mdat', b'sidx', b'mfra')
NOTES = (b'udta', b'meta', b'uuid', b'free', b'skip', b'wide')
TIMES = (b'mvhd', b'tkhd', b'mdhd')


HIDDEN = .2     # seconds cut off but still in the file; a few frames before the first are how some encoders work


def _film(data):
    """The picture and the first sound of a video in a new file, as they were encoded: no other track, nothing that lay
    between them. A note a camera wrote into the picture itself goes too."""
    import av
    import os
    import tempfile
    hidden = 0
    with tempfile.TemporaryDirectory(prefix='freevideo-plugin-') as folder:
        path = os.path.join(folder, 'a.mp4')
        with av.open(io.BytesIO(data), format='mp4') as source, \
                av.open(path, 'w', format='mp4', options=dict(movflags='+faststart', fflags='+bitexact')) as target:
            pictures = [stream for stream in source.streams.video if not int(stream.disposition) & int(av.stream.Disposition.attached_pic)]
            if not pictures:
                raise Unclear('no video in it')
            streams = {stream.index: target.add_stream_from_template(stream) for stream in (pictures[0], *source.streams.audio[:1])}
            length = _length_bytes(pictures[0].codec_context)
            unseen = {index: [] for index in streams}       # not shown or heard; they go along only where what follows needs them
            for packet in source.demux(*(source.streams[index] for index in streams)):
                if packet.dts is None:
                    continue
                index, picture = packet.stream.index, packet.stream is pictures[0]
                if packet.is_discard:
                    unseen[index] = [*(unseen[index] if picture else ()), packet]
                    continue
                for each in (*unseen[index], packet):
                    if picture and each is not packet:
                        hidden += float((each.duration or 0) * each.time_base)
                        if hidden > HIDDEN:
                            raise Unclear('what was cut off is still in it')
                    if picture and length:
                        each = _without_words(av, each, length)
                    each.stream = streams[index]
                    target.mux(each)
                unseen[index] = []
        with open(path, 'rb') as stream:
            return stream.read()


def _length_bytes(codec):
    """(bytes of the length before each piece of a picture, 'h264' or 'hevc'); None for a codec without such pieces."""
    if codec.name not in ('h264', 'hevc'):
        return None
    said = codec.extradata or b''
    if said[:1] != b'\1' or len(said) < 23 and codec.name == 'hevc':
        raise Unclear('a picture that is not written as in an MP4')
    return (said[4] & 3) + 1 if codec.name == 'h264' else (said[21] & 3) + 1, codec.name


# What an SEI may say here: about the buffer, where decoding can begin, how the picture stands, its colours. Not the ones
# anyone writes what they like into (4, 5), nor the clock (1, 136).
SEI_KEPT = {0, 6, 45, 47, 129, 130, 137, 144, 147}


def _sei(piece, codec):
    return piece[:1] and (piece[0] & 31 == 6 if codec == 'h264' else piece[0] >> 1 & 63 in (39, 40))


def _speaks(piece, codec):
    """Whether an SEI holds more than SEI_KEPT."""
    body = piece[1 if codec == 'h264' else 2:].replace(b'\0\0\3', b'\0\0')
    at = 0
    while at < len(body) and body[at:].rstrip(b'\0') != b'\x80':
        said = []
        for _ in range(2):
            value = 0
            while body[at] == 255:
                value, at = value + 255, at + 1
            said.append(value + body[at])
            at += 1
        if said[0] not in SEI_KEPT:
            return True
        at += said[1]
    return False


def _without_words(av, packet, length):
    size, codec = length
    data, out, at, went = bytes(packet), [], 0, False
    while at < len(data):
        end = at + size + int.from_bytes(data[at:at + size], 'big')
        if end > len(data):
            raise Unclear('a picture that cannot be read')
        piece = data[at + size:end]
        if _sei(piece, codec) and _speaks(piece, codec):
            went = True
        else:
            out.append(data[at:end])
        at = end
    if not went:
        return packet
    bare = av.Packet(b''.join(out))
    bare.pts, bare.dts, bare.duration, bare.time_base, bare.is_keyframe = packet.pts, packet.dts, packet.duration, packet.time_base, packet.is_keyframe
    return bare


def _boxed(data):
    out = bytearray(data)
    kinds = []
    _boxes(out, 0, len(out), None, kinds)
    # A phone or a camera writes where it was in a track of its own, whose pieces lie among the picture and the sound.
    if b'vide' not in kinds or not set(kinds) <= {b'vide', b'soun'}:
        raise Unclear('a track that is neither picture nor sound')
    return bytes(out)


def _boxes(out, at, end, inside, kinds):
    while at < end:
        if at + 8 > end:
            raise Unclear('not an MP4 to its end')
        size, kind = struct.unpack('>I4s', out[at:at + 8])
        head = 8
        if size == 1 and at + 16 <= end:
            size, head = struct.unpack('>Q', out[at + 8:at + 16])[0], 16
        elif size == 0 and inside is None:
            size = end - at
        if size < head or at + size > end:
            raise Unclear('not an MP4 to its end')
        start, stop = at + head, at + size
        if kind in NOTES or bytes(kind[:1]) == b'\xa9':
            out[at + 4:at + 8] = b'free'
            out[start:stop] = bytes(stop - start)
        elif kind not in (TOP if inside is None else HELD[inside]):
            raise Unclear('a part that is not known: %r' % bytes(kind))
        elif kind in HELD:
            _boxes(out, start, stop, bytes(kind), kinds)
        elif kind in TIMES:
            long = out[start:start + 1] == b'\1'
            if stop - start < (32 if long else 20):
                raise Unclear('not an MP4 to its end')
            out[start + 4:start + (20 if long else 12)] = bytes(16 if long else 8)
        elif kind == b'hdlr' and inside == b'mdia':
            if stop - start < 24:
                raise Unclear('not an MP4 to its end')
            kinds.append(bytes(out[start + 8:start + 12]))
            out[start + 12:stop] = bytes(stop - start - 12)       # its maker and its name: some write the device there
        elif kind == b'stsd' and kinds[-1:] == [b'vide']:
            _codec(out, start + 8, stop)
        at = stop


SAID = (b'avcC', b'hvcC', b'av1C', b'vpcC', b'esds', b'btrt', b'pasp', b'clap', b'fiel', b'colr', b'clli', b'mdcv', b'dvcC', b'dvvC', b'SmDm', b'CoLL')


def _codec(out, at, end):
    """How the picture is encoded: without the name of what encoded it."""
    while at + 86 <= end:
        stop = at + struct.unpack('>I', out[at:at + 4])[0]
        if stop > end or stop < at + 86:
            raise Unclear('not an MP4 to its end')
        out[at + 50:at + 82] = bytes(32)
        inner = at + 86
        while inner + 8 <= stop:
            size, kind = struct.unpack('>I4s', out[inner:inner + 8])
            if size < 8 or inner + size > stop:
                raise Unclear('not an MP4 to its end')
            if kind not in SAID or kind == b'colr' and out[inner + 8:inner + 12] not in (b'nclx', b'nclc'):
                out[inner + 4:inner + 8] = b'free'
                out[inner + 8:inner + size] = bytes(size - 8)
            elif kind == b'hvcC':
                _hvcc(out, inner + 8, inner + size)
            inner += size
        at = stop


def _hvcc(out, start, stop):
    """An SEI may stand here too: written over with one that says nothing, as long as it was."""
    at = start + 23
    for _ in range(out[start + 22]):
        kind, count = out[at] & 63, int.from_bytes(out[at + 1:at + 3], 'big')
        at += 3
        for _ in range(count):
            size = int.from_bytes(out[at:at + 2], 'big')
            at += 2
            if at + size > stop:
                raise Unclear('a picture that cannot be read')
            if kind in (39, 40) and size > 5:
                full, last = divmod(size - 5, 256)                  # without its two first bytes, the kind, the last of the length and the end
                spare = last == 255                                 # a length nothing has exactly
                last -= spare
                out[at + 2:at + size] = b'\3' + b'\xff' * full + bytes([last]) + b'\xff' * (255 * full + last) + b'\x80' + bytes(spare)
            at += size
