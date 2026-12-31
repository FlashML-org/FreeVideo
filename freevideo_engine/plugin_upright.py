"""A picture or video handed to a plugin's node, as a person sees it.

A phone keeps an upright picture lying on its side, with a note on how to turn it (some are mirrored, or have pixels that
are not square), and may record HDR, which read as an ordinary video is grey and pale. In the dark it takes fewer frames a
second, and a recording of a screen takes one when something moves. A program that reads the pixels and not the notes, or
counts the frames and not their times, gives back a result on its side, without its colours or out of step with its sound,
and most do. So the node gets a copy of such a file as it is shown; any other file is given as it is. A file that cannot be copied
so is given as it is too: the node says what is wrong with it.
"""
from fractions import Fraction
from pathlib import Path

from . import video_colour
from .disk_space import ran_out
from .editor_frames import orientation, shown_size
from .hdr_frames import is_hdr, sdr

ORIENTATION = 0x0112
MATRIX = {1: 'bt709', 5: 'bt470', 6: 'smpte170m', 9: 'bt2020'}      # a frame's colorspace (H.273), as the scale filter calls it
RATES = [Fraction(rate) for rate in (1, 5, 10, 12, 15, 20, 24, 25, 30, 50, 60, 120, 240)] + [Fraction(rate, 1001) for rate in (24000, 30000, 60000)]
SIDE_MOST = 8192     # a file may say its pixels are 64 times as wide as high; no copy is made larger than this
# The containers a picture, a video or a sound comes in. Without this list a playlist renamed to .mp4 opens too, and
# brings in other files of its folder.
MEDIA_FORMATS = 'mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mp3,wav,flac,ogg,aac'


def open_media(path):
    """av.open for a file a person gave: only the formats above."""
    import av
    return av.open(str(path), options={'format_whitelist': MEDIA_FORMATS})


# The picture formats taken. A file's name does not say what it is, and some of what PIL reads by content runs another
# program to do it (PostScript).
PICTURE_FORMATS = ('PNG', 'JPEG', 'WEBP', 'BMP', 'TIFF')


def open_picture(path):
    """A picture file a person gave: only the formats above, a grey one of 16 bits as it is stored (eight_bits)."""
    from .picture_open import open_stored
    return open_stored(path, PICTURE_FORMATS)


def upright(kind, path, folder, say=None):
    """`path` itself, or a turned copy of it in `folder` (of a grey picture of 16 bits, one of 8, which every program reads alike). say(fraction): how far the copy of a video is, which takes minutes for a long one."""
    try:
        made = _picture(Path(path), Path(folder)) if kind == 'image' else _video(Path(path), Path(folder), say) if kind == 'video' else None
        return str(made or path)
    except Exception as error:   # noqa: BLE001 - whatever is wrong with the file is the node's to say, as before
        if isinstance(error, MemoryError) or ran_out(error):
            raise       # nothing is wrong with the file, and the node would give back a result on its side
        return str(path)


def eight_bits(picture):
    """A grey picture of 16 bits a pixel with 8: converted as it is, all of it above 255 would be white."""
    return picture.convert('I').point(lambda value: value / 257).convert('L') if picture.mode.startswith('I') else picture


def _picture(path, folder):
    from PIL import ImageOps
    with open_picture(path) as picture:
        # MPO: a phone's photo with one more picture in its file (a preview, the HDR part), not one that moves.
        moves = getattr(picture, 'n_frames', 1) > 1 and picture.format != 'MPO'
        if picture.getexif().get(ORIENTATION, 1) in (0, 1) and not picture.mode.startswith('I') or moves:
            return None
        turned, profile = eight_bits(ImageOps.exif_transpose(picture)), picture.info.get('icc_profile')
        if turned.mode in ('CMYK', 'YCbCr', 'LAB', 'F'):      # a PNG does not hold those, nor their profile
            turned, profile = turned.convert('RGB'), None
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / (path.stem + '.png')
        turned.save(target, compress_level=1, icc_profile=profile)
    return target


def _video(path, folder, say=None):
    import av
    # Looked at by itself: gone back to its start after this, a file whose sound begins before its picture would be read from its picture on.
    with open_media(path) as source:
        video = source.streams.video[0]
        first, rate = next(video_colour.frames(source, video)), _even_rate(path)
        if rate is None and not is_hdr(first) and not any(orientation(first)) and (video.sample_aspect_ratio or 1) == 1:
            return None
        if max(shown_size(first, video.sample_aspect_ratio)) > SIDE_MOST:
            return None
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / (path.stem + '.mp4')
    with open_media(path) as source, av.open(str(target), 'w') as output:
        _copy(av, source, source.streams.video[0], first, output, rate, say)
    return target


def first_frame(path):
    """The first picture of a video, read by itself: see _video."""
    with open_media(path) as source:
        return next(video_colour.frames(source))


def onward():
    """A function that gives a frame's time, or the next one where a file gives two frames the same time, or none: they cannot be written so."""
    last = [None]

    def at(frame):
        if last[0] is None:
            last[0] = frame.pts or 0
        else:
            last[0] = max(last[0] + 1, last[0] + 1 if frame.pts is None else frame.pts)
        return last[0]
    return at


MP4_SOUNDS = ('aac', 'mp3', 'opus', 'flac', 'ac3', 'eac3', 'alac')      # what players read from an MP4
AAC_RATES = (96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000)


def evenly(track):
    """A function that gives the frames of a packet of the sound `track`: none for a damaged one, which is a click and not the end of
    the sound, and all as the first one is, so that a file that changes on its way goes on. Times stay the track's own."""
    import av
    first = turned = None

    def frames(packet):
        nonlocal first, turned
        try:
            read = packet.decode()
        except av.FFmpegError:
            return
        for frame in read:
            shape = frame.format.name, frame.layout.name, frame.sample_rate
            first = first or shape
            if shape == first:
                yield frame
                continue
            if turned is None or turned[0] != shape:
                turned = shape, av.AudioResampler(format=first[0], layout=first[1], rate=first[2])
            for made in turned[1].resample(frame):
                if made.pts is not None:
                    made.pts, made.time_base = round(made.pts * made.time_base / track.time_base), track.time_base
                yield made
    return frames


def sound_into(output, sound):
    """A function that puts each packet of the stream `sound` (None: the video has none) into `output`, an MP4, the empty one
    that ends it too: as it is, or encoded again as AAC where an MP4 does not hold it (the PCM of a camera or a screen
    recording, an old phone's). One this computer cannot read is left out, and the video comes without sound."""
    import av
    codec = sound.codec_context if sound is not None else None
    if codec is None:
        return lambda packet: None
    if codec.codec.canonical_name in MP4_SOUNDS:
        copied = output.add_stream_from_template(sound)

        def copy(packet):
            if packet.dts is not None:
                packet.stream = copied
                output.mux(packet)
        return copy
    rate, layout = sound.rate if sound.rate in AAC_RATES else 48000, 'mono' if codec.channels == 1 else 'stereo'
    made, graph, at, frames = output.add_stream('aac', rate=rate, layout=layout), None, None, evenly(sound)
    made.bit_rate = 96000 if codec.channels == 1 else 192000

    def pull():
        nonlocal at
        while True:
            try:
                frame = graph.pull()
            except (av.BlockingIOError, av.EOFError):
                return
            at = frame.pts or 0 if at is None else at
            frame.pts = at
            at += frame.samples
            output.mux(made.encode(frame))

    def encode(packet):
        nonlocal graph
        for frame in frames(packet):
            if graph is None:
                graph = av.filter.Graph()
                # async: silence where the sound breaks off, so that what follows stays with its picture
                steps = [graph.add_abuffer(template=sound), graph.add('aresample', f'{rate}:async=1:min_hard_comp=0.05'),
                         graph.add('aformat', f'sample_fmts=fltp:sample_rates={rate}:channel_layouts={layout}'), graph.add('abuffersink')]
                for one, other in zip(steps, steps[1:]):
                    one.link_to(other)
                graph.configure()
            graph.push(frame)
            pull()
        if not packet.size:
            if graph is not None:
                graph.push(None)
                pull()
            output.mux(made.encode())
    return encode


def _even_rate(path):
    """The frames a second to give a video whose own come unevenly, so that a frame counted at its average rate would be
    shown more than a frame too early or late; None for the others."""
    with open_media(path) as source:
        video = source.streams.video[0]
        times, unit = sorted(packet.pts for packet in source.demux(video) if packet.pts is not None), video.time_base
    if len(times) < 3 or times[-1] <= times[0]:
        return None
    step = (times[-1] - times[0]) / (len(times) - 1)
    if max(abs(time - times[0] - number * step) for number, time in enumerate(times)) <= step:
        return None
    gaps = sorted(after - before for before, after in zip(times, times[1:]) if after > before)
    usual, fastest = (min(RATES, key=lambda rate: abs(rate - 1 / (gaps[len(gaps) // share] * unit))) for share in (10, 50))
    return max(usual, min(fastest, Fraction(60)))      # a recording of a screen that stands still for minutes and then moves


def _copy(av, source, video, first, output, rate=None, say=None):
    from . import video_threads
    lying, upside, mirrored = orientation(first)
    width, height = [max(2, side - side % 2) for side in shown_size(first, video.sample_aspect_ratio)]
    hdr = is_hdr(first)
    full = first.color_range == 2 and not hdr
    levels = ':in_range=pc:out_range=tv' if full else ''      # as every video here is saved
    # The buffer does not say which colours the numbers mean, and unsaid they are turned into BT.601's.
    matrix = MATRIX.get(1 if hdr else first.colorspace)
    levels += matrix and f':in_color_matrix={matrix}:out_color_matrix={matrix}' or ''
    graph = av.filter.Graph()
    if hdr:
        plain = sdr(first)      # its size is even
        steps = [graph.add_buffer(width=plain.width, height=plain.height, format=plain.format, time_base=video.time_base)]
    else:
        steps = [graph.add_buffer(template=video)]
    if lying:
        steps.append(graph.add('transpose', 'cclock_flip'))      # rows and columns swapped, nothing else
    steps += [graph.add(name) for name, wanted in (('vflip', upside), ('hflip', mirrored)) if wanted]
    steps += [graph.add('scale', f'{width}:{height}{levels}'), graph.add('setsar', '1'), graph.add('format', 'yuv420p')]
    steps += [graph.add('fps', f'{rate}')] if rate else []
    steps.append(graph.add('buffersink'))
    for one, other in zip(steps, steps[1:]):
        one.link_to(other)
    graph.configure()
    # Nearly without loss: the plugin encodes it once more. Without a new rate the frames keep their own times, as a phone's differ a little.
    # The copy keeps the video's own colours and says which they are; what a plugin makes of it is BT.709, as every video here.
    said = video.codec_context
    colours = video_colour.MARKS if hdr else (int(first.colorspace) if matrix else video_colour.UNSAID, int(said.color_primaries), int(said.color_trc),
                                              video_colour.LIMITED if full else int(said.color_range))
    stream = video_threads.pin(video_colour.mark(output.add_stream('libx264', rate=rate or video.average_rate or 24, options=dict(crf='12', preset='veryfast')), colours))
    stream.width, stream.height = width, height
    stream.pix_fmt, stream.codec_context.time_base = 'yuv420p', 1 / rate if rate else video.time_base
    sound = source.streams.audio[0] if source.streams.audio else None
    write_sound, at = sound_into(output, sound), onward()
    long, begins = (source.duration or 0) / av.time_base, first.pts or 0

    def write(frame):
        graph.push(sdr(frame) if hdr and frame is not None else frame)
        while True:
            try:
                turned = graph.pull()
            except (av.BlockingIOError, av.EOFError):
                return
            turned.pict_type, turned.pts = 0, at(turned)
            output.mux(stream.encode(turned))
    for packet in source.demux([one for one in (video, sound) if one is not None]):
        if packet.stream is video:
            for frame in packet.decode():
                write(frame)
                if say and long and frame.pts is not None:
                    say(float((frame.pts - begins) * video.time_base) / long)
        else:
            write_sound(packet)
    write(None)
    output.mux(stream.encode())
