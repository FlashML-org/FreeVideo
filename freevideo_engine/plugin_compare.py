"""How close a port's result is to the original's: two pictures, two videos or two sounds of the same input and settings
(internal; plugins are private for now).

  python -m freevideo_engine.plugin_compare <original> <port> [--out DIR]

Prints one JSON object: {result, kind, ..., notes, shot?} or {error, fix}.
- result: identical (every value the same), very_close (no difference to be seen or heard), close, or different.
- Pictures and videos: same_percent of the values, the largest and the mean difference (of 255), psnr in dB, brightness and
  fine_detail of [original, port], and even_psnr, the psnr once each 16 x 16 square is averaged: random grain with other
  random numbers goes away there, a shift in colour or place stays.
- Sounds, and the sound of videos: not_numbers, how many samples of [original, port] are NaN or infinite (always different),
  only when there are any; snr in dB, the largest difference (full scale is 1), loudness in dB of both, and
  shift_ms, how much later the port's sound is; the other numbers are taken with that shift undone.
- shot: original, port and their difference made brighter, side by side (a video at the frame that differs most).
Only reads the two files. They may come from anywhere, so only plain media files are opened (no playlists, no addresses).
"""
import argparse
import itertools
import json
import math
import sys
import tempfile
import time
from pathlib import Path

PICTURES = ('.png', '.jpg', '.jpeg', '.webp', '.bmp', '.tif', '.tiff')
FORMATS = 'mov,mp4,matroska,webm,avi,mpegts,wav,mp3,flac,ogg,aac,aiff,gif'
FRAMES = 120           # frames of a video looked at, spread evenly
SECONDS = 200          # after this the rest of a video is left out
SOUND_SECONDS = 600
SHIFT_SECONDS = 1      # a sound is looked for this much earlier or later
SHOT_HEIGHT = 360
VERY, CLOSE = 45, 35             # dB of a picture
VERY_SOUND, CLOSE_SOUND = 40, 25


class Failed(Exception):
    def __init__(self, error, fix):
        super().__init__(error)
        self.answer = dict(error=error, fix=fix)


def _open(path):
    import av
    try:
        return av.open(str(path), options=dict(format_whitelist=FORMATS, protocol_whitelist='file'))
    except (OSError, ValueError, av.error.FFmpegError):
        raise Failed('%s cannot be read as a picture, a video or a sound' % Path(path).name, 'give the file the node wrote') from None


def _kind(path):
    if path.suffix.lower() in PICTURES:
        return 'picture'
    with _open(path) as container:
        for stream in container.streams.video[:1]:
            if not stream.disposition & type(stream.disposition).attached_pic:       # a sound file's cover is no video
                return 'video'
        if container.streams.audio:
            return 'sound'
    raise Failed('%s holds no picture and no sound' % path.name, 'give the file the node wrote')


def _db(signal, error):
    return None if error == 0 else round(10 * math.log10(max(signal, 1e-20) / error), 1)


class _Pixels:
    """Adds up the differences of pairs of pictures (arrays of height, width, 3)."""

    def __init__(self):
        self.count = self.same = self.largest = 0
        self.total = self.squares = self.even = 0.
        self.pictures = 0
        self.levels, self.detail = [0., 0.], [0., 0.]
        self.worst = None

    def add(self, original, port):
        import numpy
        a, b = original.astype(numpy.int16), port.astype(numpy.int16)
        difference = numpy.abs(a - b)
        squares = float((difference.astype(numpy.float32) ** 2).mean())
        self.count += difference.size
        self.same += int((difference == 0).sum())
        self.largest = max(self.largest, int(difference.max()))
        self.total += float(difference.mean())
        self.squares += squares
        self.pictures += 1
        self.even += float(((_even(a) - _even(b)) ** 2).mean())
        for index, picture in enumerate((a, b)):
            self.levels[index] += float(picture.mean())
            self.detail[index] += _detail(picture)
        if self.worst is None or squares > self.worst[0]:
            self.worst = (squares, original, port)

    def told(self):
        n = self.pictures
        return dict(same_percent=math.floor(self.same / self.count * 1e4) / 100, largest=self.largest, mean=round(self.total / n, 3),
                    psnr=_db(255 ** 2, self.squares / n), even_psnr=_db(255 ** 2, self.even / n),
                    brightness=[round(value / n, 1) for value in self.levels], fine_detail=[round(value / n, 2) for value in self.detail])


def _even(picture):
    """The mean of each 16 x 16 square (what is left over at the right and the bottom is not looked at)."""
    import numpy
    side = min(16, picture.shape[0], picture.shape[1])
    height, width = picture.shape[0] // side, picture.shape[1] // side
    return picture[:height * side, :width * side].reshape(height, side, width, side, -1).mean((1, 3), dtype=numpy.float64)


def _detail(picture):
    """How strong the finest detail is: grain, noise, sharpening."""
    if min(picture.shape[:2]) < 2:
        return 0.
    return float((picture[1:, 1:] - picture[:-1, 1:] - picture[1:, :-1] + picture[:-1, :-1]).std() / 2)


def _picture(path):
    import numpy
    from PIL import Image, ImageOps
    from .plugin_upright import open_picture
    try:
        with open_picture(path) as opened:
            image = ImageOps.exif_transpose(opened)
            alpha = numpy.asarray(image.convert('RGBA').getchannel('A')) if 'A' in image.getbands() or 'transparency' in image.info else None
            return numpy.asarray(image.convert('RGB')), alpha
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise Failed('%s cannot be read as a picture' % path.name, 'give the file the node wrote') from None


def _fitted(port, original):
    import numpy
    from PIL import Image
    return numpy.asarray(Image.fromarray(port).resize((original.shape[1], original.shape[0]), Image.LANCZOS))


def _size(picture):
    return [picture.shape[1], picture.shape[0]]


def _shot(worst, out):
    """(the picture's path, how many times brighter the difference is shown)"""
    import numpy
    from PIL import Image
    _, original, port = worst
    difference = numpy.abs(original.astype(numpy.int16) - port.astype(numpy.int16))
    # By what nearly all of it stays under: one stray pixel would leave the rest black.
    times = max(1, min(64, int(255 / max(1., float(numpy.percentile(difference, 99.9))))))
    pictures = [Image.fromarray(array.astype('uint8')) for array in (original, port, (difference * times).clip(0, 255))]
    height = min(SHOT_HEIGHT, pictures[0].height)
    width = max(1, round(pictures[0].width * height / pictures[0].height))
    sheet = Image.new('RGB', (width * 3 + 16, height), (128, 128, 128))
    for index, picture in enumerate(pictures):
        sheet.paste(picture.resize((width, height)), (index * (width + 8), 0))
    path = out / 'compare.png'
    sheet.save(path)
    return str(path), times


def _pictures(original, port):
    (a, a_alpha), (b, b_alpha) = _picture(original), _picture(port)
    answer, notes, pixels = dict(size=[_size(a), _size(b)]), [], _Pixels()
    whole = a.shape == b.shape
    pixels.add(a, b if whole else _fitted(b, a))
    if (a_alpha is None) != (b_alpha is None) and not all(alpha is None or (alpha == 255).all() for alpha in (a_alpha, b_alpha)):
        notes.append('only one of the two has transparent parts')
        whole = False
    elif a_alpha is not None and b_alpha is not None and a_alpha.shape == b_alpha.shape:
        apart = _Pixels()
        apart.add(a_alpha[..., None], b_alpha[..., None])
        answer['transparency'] = {key: value for key, value in apart.told().items() if key in ('same_percent', 'largest', 'psnr')}
    return answer, notes, pixels, whole


def _upright(frame):
    """The frame as an array, turned the way players show it."""
    import numpy
    from . import video_colour
    return numpy.rot90(video_colour.rgb(frame).to_ndarray(), round((getattr(frame, 'rotation', 0) or 0) / 90) % 4)


def _same(a, b):
    """Whether two decoded frames hold the same bytes (without turning them into colours)."""
    return a.format.name == b.format.name and (a.width, a.height) == (b.width, b.height) \
        and all(bytes(one) == bytes(two) for one, two in zip(a.planes, b.planes))


def _videos(original, port):
    from . import video_colour
    pixels, counts, whole, sizes, began, cut = _Pixels(), [0, 0], True, None, time.monotonic(), False
    with video_colour.many_frames(), _open(original) as first, _open(port) as second:
        streams = [container.streams.video[0] for container in (first, second)]
        for stream in streams:
            stream.thread_type = 'AUTO'
        rates = [round(float(stream.average_rate or 0), 3) for stream in streams]
        step = max(1, math.ceil((streams[0].frames or 0) / FRAMES))
        for index, pair in enumerate(itertools.zip_longest(*map(video_colour.frames, (first, second), streams))):
            for side, frame in enumerate(pair):
                counts[side] += frame is not None
            if None in pair or (index % step and (pixels.squares or _same(*pair))):
                continue        # between the frames looked at, one that differs is still seen while none has: identical is all of them
            if time.monotonic() - began > SECONDS:
                cut = True
                break
            a, b = map(_upright, pair)
            sizes = sizes or [_size(a), _size(b)]
            if a.shape != b.shape:
                whole, b = False, _fitted(b, a)
            pixels.add(a, b)
    if not pixels.pictures:
        raise Failed('one of the two videos has no frame', 'give the file the node wrote')
    notes = []
    if cut:
        notes.append('only the first %d frames were compared: the videos are long' % counts[0])
    elif counts[0] != counts[1]:
        whole = False
        notes.append('the port has %d frames, the original %d; they were compared frame by frame from the start' % (counts[1], counts[0]))
    if rates[0] != rates[1]:
        whole = False
        notes.append('the frame rates differ')
    return dict(size=sizes, frames=counts if not cut else None, fps=rates, compared=pixels.pictures), notes, pixels, whole


def _sound(path):
    """(samples as [channels, length] of at most two channels, their rate), or None without a sound."""
    import av
    import numpy
    with _open(path) as container:
        if not container.streams.audio:
            return None
        stream = container.streams.audio[0]
        rate, channels = stream.rate, min(2, stream.channels or 1)
        resampler, parts, length = av.AudioResampler(format='fltp', layout='stereo' if channels == 2 else 'mono', rate=rate), [], 0
        for frame in container.decode(stream):
            for part in resampler.resample(frame):
                parts.append(part.to_ndarray())
                length += parts[-1].shape[1]
            if length >= SOUND_SECONDS * rate:
                break
        parts += [part.to_ndarray() for part in resampler.resample(None)]
    return (numpy.concatenate(parts, 1)[:, :SOUND_SECONDS * rate], rate) if parts else None


def _shift(a, b, rate):
    """By how many samples b is later than a: where the two fit best, at most SHIFT_SECONDS either way."""
    import numpy
    length = min(a.shape[1], b.shape[1], 30 * rate)
    if length < 2 or not a[:, :length].any() or not b[:, :length].any():
        return 0
    size = 1 << (2 * length - 1).bit_length()
    fit = numpy.fft.irfft(numpy.conj(numpy.fft.rfft(a[:, :length].mean(0), size)) * numpy.fft.rfft(b[:, :length].mean(0), size), size)
    reach = min(length - 1, SHIFT_SECONDS * rate)
    near = numpy.concatenate([fit[-reach:], fit[:reach + 1]])
    best = int(near.argmax())
    # Not a shift unless it fits clearly better than none: a steady tone fits again after each of its waves.
    return best - reach if near[best] > near[reach] + .02 * abs(near[best]) else 0


def _sounds(one, two):
    import numpy
    (a, rate), (b, other) = one, two
    notes, whole = [], a.shape == b.shape and rate == other
    # A program that divides by nothing writes samples that are no numbers. They count as silence below, so that the rest
    # still has its numbers, and the result is `different` whatever those say.
    broken = [int((~numpy.isfinite(side)).sum()) for side in (a, b)]
    for name, count in zip(('original', 'port'), broken):
        if count:
            notes.append('%d samples of the %s\'s sound are not numbers (NaN or infinite); they are taken as silence here' % (count, name))
    a, b = (numpy.nan_to_num(side, nan=0., posinf=0., neginf=0.) for side in (a, b))
    lengths = [round(a.shape[1] / rate, 3), round(b.shape[1] / other, 3)]
    if rate != other:
        notes.append('the sample rates differ (%d and %d)' % (rate, other))
        at = numpy.arange(int(b.shape[1] * rate / other)) * (other / rate)
        b = numpy.stack([numpy.interp(at, numpy.arange(b.shape[1]), channel) for channel in b])
    if len(a) != len(b):
        notes.append('one is mono and the other stereo; compared as mono')
        a, b = a.mean(0, keepdims=True), b.mean(0, keepdims=True)
    late = _shift(a, b, rate)
    a, b = a[:, max(0, -late):], b[:, max(0, late):]
    length = min(a.shape[1], b.shape[1])
    a, b = a[:, :length].astype('float64'), b[:, :length].astype('float64')
    if not length:
        raise Failed('one of the two sounds is empty', 'give the file the node wrote')
    difference = numpy.abs(a - b)
    loud = [_db(float((side ** 2).mean()), 1) if side.any() else None for side in (a, b)]
    if late:
        whole = False
    return dict(seconds=lengths, not_numbers=broken if any(broken) else None, same_percent=math.floor(float((difference == 0).mean()) * 1e4) / 100, largest=round(float(difference.max()), 5),
                snr=_db(float((a ** 2).mean()), float((difference ** 2).mean())), loudness=loud, shift_ms=round(late / rate * 1000, 1)), notes, whole


def _word(level, whole, very, close):
    """The result for `level` dB (None: no difference at all)."""
    if level is None:
        return 'identical' if whole else 'close'
    return 'different' if level < close else 'very_close' if level >= very and whole else 'close'


RESULTS = ('identical', 'very_close', 'close', 'different')


def compare(original, port, out=None):
    original, port = Path(original).expanduser(), Path(port).expanduser()
    for path in (original, port):
        if not path.is_file():
            raise Failed('there is no file %s' % path.name, 'give the full path of the two result files')
    kinds = _kind(original), _kind(port)
    if kinds[0] != kinds[1]:
        raise Failed('one is a %s and the other a %s' % kinds, 'compare two results of the same kind')
    kind, answer, notes = kinds[0], dict(result=None, kind=kinds[0]), []
    result = 'identical'
    if kind != 'sound':
        told, notes, pixels, whole = (_pictures if kind == 'picture' else _videos)(original, port)
        numbers = pixels.told()
        answer.update(told, **numbers)
        result = _word(numbers['psnr'], whole, VERY, CLOSE)
        if 'transparency' in told:
            result = max(result, _word(told['transparency']['psnr'], whole, VERY, CLOSE), key=RESULTS.index)
        if told['size'][0] != told['size'][1]:
            notes.append('the sizes differ; the port was fitted to the original\'s size for the numbers')
        even, detail = numbers['even_psnr'], numbers['fine_detail']
        if result != 'identical' and numbers['psnr'] is not None and numbers['psnr'] < VERY and (even is None or even >= VERY) \
                and abs(detail[0] - detail[1]) <= .05 * max(detail):
            notes.append('only the finest detail differs and it is as strong in both: random grain made from other random numbers looks like this')
        if out is None:
            from .plugin_try import clear_old_tries
            clear_old_tries()
        out = Path(out) if out else Path(tempfile.mkdtemp(prefix='fv-plugin-try-'))      # goes with the tries (plugin_try)
        out.mkdir(parents=True, exist_ok=True)
        answer['shot'], times = _shot(pixels.worst, out)
        answer['shot_shows'] = 'original, port, their difference x%d' % times
    if kind != 'picture':
        sounds = _sound(original), _sound(port)
        if None not in sounds:
            told, more, whole = _sounds(*sounds)
            heard = 'different' if told['not_numbers'] else _word(told['snr'], whole, VERY_SOUND, CLOSE_SOUND)
            told = {key: value for key, value in told.items() if key != 'not_numbers' or value}
            if told['shift_ms']:
                more.append('the port\'s sound comes %s ms %s' % (abs(told['shift_ms']), 'later' if told['shift_ms'] > 0 else 'earlier'))
            answer.update(told if kind == 'sound' else dict(sound=dict(told, result=heard)))
            notes += more
            result = max(result, heard, key=RESULTS.index)
        elif sounds != (None, None):
            notes.append('only the %s has sound' % ('original' if sounds[0] else 'port'))
            result = max(result, 'close', key=RESULTS.index)
    answer['result'] = result
    answer['notes'] = notes
    return {key: value for key, value in answer.items() if value is not None or key in ('psnr', 'even_psnr', 'snr')}


def main(argv=None):
    parser = argparse.ArgumentParser(prog='plugin_compare')
    parser.add_argument('original')
    parser.add_argument('port')
    parser.add_argument('--out')
    args = parser.parse_args(argv)
    import av
    try:
        answer = compare(args.original, args.port, args.out)
    except Failed as failed:
        answer = failed.answer
    except av.error.FFmpegError:        # it opened, and part of it cannot be decoded
        answer = dict(error='one of the two files is damaged', fix='run the node again and give the file it wrote')
    print(json.dumps(answer, ensure_ascii=False), flush=True)
    return 1 if 'error' in answer else 0


if __name__ == '__main__':
    sys.exit(main())
