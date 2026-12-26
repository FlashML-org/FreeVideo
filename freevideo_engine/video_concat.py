"""Join several videos, in the order given, into one new creation.

A source is a creation of the library ({'work': 'FreeVideo/<day>/<id>/video.mp4'}, or the identity '<day>/<id>') or an
uploaded clip ({'upload': 'freevideo/<hash>/media.mp4'}, the "file" the upload route answered). Clips that differ
are made alike first, and the whole is encoded once, so the result has one picture size, one frame rate and one
sound format from the first frame to the last. Clips whose pictures were all encoded with the same settings, as the
videos of one size and length made here are, keep their pictures as they are: nothing is encoded again but the sound.

- Picture size: the first clip's, unless width and height are given. A clip of another shape is scaled to fit inside
  it with its proportions kept, never stretched or cut; the room left is filled by the same picture, enlarged, blurred
  and darkened, as the editor's export fills it.
- Frame rate: the first clip's, unless fps is given. Frames are dropped or repeated by their times; each clip keeps its
  own length (to within half a frame).
- Sound: 48 kHz stereo AAC. Every clip's sound is made exactly as long as its picture (cut, or silence added at the
  end), so the sound stays in step at every join. A clip without sound is silent in its place; when no clip has
  sound, the result has none.

The result is saved the way every creation is: FreeVideo/<day>/<id>/video.mp4 with its video.request.json, which says
where it came from in "concat" (each source: kind, what it was called, and its own size, rate, length and whether it had
sound; then what they were made into). Nothing is changed or removed in a source.
"""
from contextlib import contextmanager
from datetime import datetime
from fractions import Fraction
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
import uuid

from . import video_threads
from .editor_frames import orientation, shown_size
from .editor_picture import BED_BLUR, BED_LIGHT, BED_PART
from .hdr_frames import is_hdr, sdr
from .keep_awake import awake_for
from .request_paths import on_network

MIN_SOURCES = 2
MAX_SOURCES = 64
MIN_SIDE, MAX_SIDE = 16, 8192
MAX_FPS = 120
# The page's own id of a join (register: its progress and its stop).
JOB_ID = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
SOUND_RATE = 48000
SOUND_LAYOUT = 'stereo'


ONE_AT_A_TIME = threading.Lock()     # joining decodes and encodes every frame: one at a time on this computer


class ConcatError(ValueError):
    """The request cannot be made into a video; `code` names why, `index` the source it is about when there is one."""

    def __init__(self, message, code, index=None):
        super().__init__(message)
        self.code, self.index = code, index


class ConcatCancelled(InterruptedError):
    pass


@contextmanager
def my_turn(stopped):
    """Hold ONE_AT_A_TIME; ConcatCancelled as soon as stopped() while another join has it."""
    while not ONE_AT_A_TIME.acquire(timeout=.25):
        if stopped():
            raise ConcatCancelled('Joining was stopped')
    try:
        yield
    finally:
        ONE_AT_A_TIME.release()


def _check(cancelled):
    if cancelled is not None and cancelled():
        raise ConcatCancelled('Joining was stopped')


# ---------------------------------------------------------------- the sources

def _inside(root, path):
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _resolve(index, source, output_root, input_root):
    """(path, kind, reference, identity) of one source, or ConcatError."""
    if not isinstance(source, dict) or len(source) != 1 or next(iter(source)) not in ('work', 'upload'):
        raise ConcatError('Source %d must be {"work": ...} or {"upload": ...}' % (index + 1), 'invalid', index)
    kind, value = next(iter(source.items()))
    if not isinstance(value, str) or not value.strip() or '\x00' in value:
        raise ConcatError('Source %d names no file' % (index + 1), 'invalid', index)
    value = value.strip().replace('\\', '/')
    if on_network(value):
        raise ConcatError('Source %d names no file' % (index + 1), 'invalid', index)
    if kind == 'work':
        relative = Path(value)
        if not value.startswith('FreeVideo/'):
            relative = Path('FreeVideo') / value / 'video.mp4' if value.count('/') == 1 else relative
        base = (output_root / 'FreeVideo').resolve()
        path = (output_root / relative).resolve()
        if not _inside(base, path) or path.name != 'video.mp4' or len(path.relative_to(base).parts) != 3:
            raise ConcatError('Source %d is not a creation of the library' % (index + 1), 'not_a_work', index)
        if not path.is_file():
            raise ConcatError('Source %d is missing' % (index + 1), 'missing', index)
        try:
            from .comfy_library import finished
            report = json.loads(path.with_suffix('.request.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            report = None
        if not finished(report):
            raise ConcatError('Source %d is not a finished creation' % (index + 1), 'unfinished', index)
        parts = path.relative_to(base).parts
        return path, 'work', path.relative_to(output_root.resolve()).as_posix(), '/'.join(parts[:2])
    base = (input_root / 'freevideo').resolve()
    path = (input_root / value).resolve()
    if not _inside(base, path) or path == base:
        raise ConcatError('Source %d is not an uploaded clip' % (index + 1), 'not_an_upload', index)
    if not path.is_file():
        raise ConcatError('Source %d is missing' % (index + 1), 'missing', index)
    return path, 'upload', path.relative_to(input_root.resolve()).as_posix(), None


def _probe(index, path):
    """What a source is: width, height (as it is shown), fps (a Fraction), seconds, whether it has sound."""
    import av
    try:
        with av.open(str(path)) as container:
            if not container.streams.video:
                raise ConcatError('Source %d has no picture' % (index + 1), 'no_video', index)
            video = container.streams.video[0]
            rate = video.average_rate or video.guessed_rate
            if not rate or video.width <= 0 or video.height <= 0:
                raise ConcatError('Source %d is not a readable video' % (index + 1), 'unreadable', index)
            if video.duration is not None:
                seconds = float(video.duration * video.time_base)
            elif container.duration:
                seconds = container.duration / av.time_base
            else:
                seconds = (video.frames or 0) / float(rate)
            audio, frame = bool(container.streams.audio), next(container.decode(video), None)
            width, height = shown_size(frame, video.sample_aspect_ratio) if frame else (video.width, video.height)
            return dict(width=width, height=height, fps=Fraction(rate).limit_denominator(1001), seconds=seconds, audio=audio)
    except ConcatError:
        raise
    except Exception as error:
        raise ConcatError('Source %d could not be read' % (index + 1), 'unreadable', index) from error


def _even(value):
    return max(2, int(value) // 2 * 2)


def _target(infos, width, height, fps):
    first = infos[0]
    for name, value in (('width', width), ('height', height)):
        if value is not None and (type(value) is not int or not MIN_SIDE <= value <= MAX_SIDE):
            raise ConcatError('%s must be a whole number from %d to %d' % (name, MIN_SIDE, MAX_SIDE), 'invalid_size')
    if (width is None) != (height is None):
        raise ConcatError('Give both width and height, or neither', 'invalid_size')
    if fps is not None and (isinstance(fps, bool) or not isinstance(fps, (int, float)) or not 1 <= fps <= MAX_FPS):
        raise ConcatError('fps must be from 1 to %d' % MAX_FPS, 'invalid_fps')
    size = (_even(width), _even(height)) if width is not None else (_even(first['width']), _even(first['height']))
    rate = Fraction(fps).limit_denominator(1001) if fps is not None else first['fps']
    return size[0], size[1], rate


# ---------------------------------------------------------------- the picture

def _bed(picture, width, height, level):
    """One plane of the bed: `picture` covering width x height from its middle, blurred and darkened towards `level`
    (the plane's black or grey), so the colours are never converted."""
    import numpy as np
    from PIL import Image, ImageFilter
    from . import picture_size
    small = (-(-width // BED_PART), -(-height // BED_PART))
    own_h, own_w = picture.shape
    ratio = max(small[0] / own_w, small[1] / own_h)
    w, h = min(own_w, small[0] / ratio), min(own_h, small[1] / ratio)
    box = ((own_w - w) / 2, (own_h - h) / 2, (own_w + w) / 2, (own_h + h) / 2)
    bed = picture_size.resize(Image.fromarray(np.ascontiguousarray(picture)), small, Image.Resampling.BILINEAR, box=box)
    radius = min(width, height) / BED_BLUR * min(small[0] / width, small[1] / height)
    bed = bed.filter(ImageFilter.GaussianBlur(radius))
    bed = bed.point([round(level + (value - level) * BED_LIGHT) for value in range(256)])
    return np.asarray(picture_size.resize(bed, (width, height), Image.Resampling.BILINEAR))


def _letterbox(frame, width, height, pixel=None):
    """`frame`, upright and with square pixels (`pixel`: the width of one to its height), fitted inside width x height,
    proportions kept, the rest filled by its own bed (yuv420p)."""
    import av
    import numpy as np
    lying, upside, mirrored = turned = orientation(frame)
    own_w, own_h = shown_size(frame, pixel)
    # Full-range colour (some phones and cameras) is brought to the range every video here is saved in.
    levels = dict(src_color_range=2, dst_color_range=1) if frame.color_range == 2 and not is_hdr(frame) else {}
    scale = min(width / own_w, height / own_h)
    inner_w, inner_h = min(_even(round(own_w * scale)), width), min(_even(round(own_h * scale)), height)
    if (inner_w, inner_h) == (width, height) and not any(turned):
        return sdr(frame, width, height).reformat(width=width, height=height, format='yuv420p', **levels)
    size = (inner_h, inner_w) if lying else (inner_w, inner_h)
    small = sdr(frame, *size).reformat(width=size[0], height=size[1], format='yuv420p', **levels)
    whole = av.VideoFrame(width, height, 'yuv420p')
    left, top = (width - inner_w) // 2 // 2 * 2, (height - inner_h) // 2 // 2 * 2
    # Each plane by its own rows and row length: U and V are half as wide and half as high as Y, and FFmpeg pads the rows.
    for source, target, part, level in zip(small.planes, whole.planes, (1, 2, 2), (16, 128, 128)):
        rows = np.frombuffer(target, np.uint8).reshape(-1, target.line_size)
        w, h, x, y = inner_w // part, inner_h // part, left // part, top // part
        picture = np.frombuffer(source, np.uint8).reshape(-1, source.line_size)[:w if lying else h, :h if lying else w]
        picture = (picture.T if lying else picture)[::-1 if upside else 1, ::-1 if mirrored else 1]
        if (w, h) != (width // part, height // part):
            rows[:height // part, :width // part] = _bed(picture, width // part, height // part, level)
        rows[y:y + h, x:x + w] = picture
    return whole


def _pictures(path, width, height, rate, seconds, cancelled):
    """Yield the clip's frames made into width x height at `rate`, dropped or repeated by their times, as many as
    its own length asks for (the last frame lasts to the end)."""
    import av
    total = max(1, round(seconds * float(rate)))
    step = 1 / float(rate)
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        stream.thread_type = 'AUTO'
        source_step = 1 / float(stream.average_rate or stream.guessed_rate or rate)
        start = float(stream.start_time * stream.time_base) if stream.start_time else 0.0
        held, next_out, previous = None, 0, None
        for frame in container.decode(stream):
            _check(cancelled)
            moment = float(frame.pts * stream.time_base) - start if frame.pts is not None else (
                previous + source_step if previous is not None else 0.0)
            moment = max(moment, previous if previous is not None else 0.0)
            previous = moment
            while held is not None and next_out < total and next_out * step < moment - 1e-9:
                yield held
                next_out += 1
            held = _letterbox(frame, width, height, stream.sample_aspect_ratio)
        while held is not None and next_out < total:
            yield held
            next_out += 1


def _copied(container):
    """The picture stream of an open clip, and its packets as they are stored."""
    stream = container.streams.video[0]
    return stream, (packet for packet in container.demux(stream) if packet.dts is not None)


def _alike(found, infos, width, height, rate, cancelled):
    """Whether the clips' pictures can follow one another as they are stored: H.264 encoded with the same settings, at
    the size and rate asked for, shown upright, each beginning with a whole picture and going on evenly to its end."""
    import av
    same, ended = None, None
    for (path, *_), info in zip(found, infos):
        _check(cancelled)
        with av.open(str(path)) as container:
            stream, packets = _copied(container)
            codec = stream.codec_context
            if (codec.name != 'h264' or not codec.extradata or codec.pix_fmt != 'yuv420p' or info['fps'] != rate
                    or (stream.width, stream.height) != (width, height) or stream.start_time
                    or stream.sample_aspect_ratio not in (None, 0, 1)):
                return False
            settings = (bytes(codec.extradata), stream.time_base, codec.color_range, codec.colorspace,
                        codec.color_primaries, codec.color_trc)
            if same is None:
                same = settings
            step = 1 / rate / stream.time_base
            if settings != same or step.denominator != 1:
                return False
            times, whole = [], None
            for packet in packets:
                if whole is None:
                    whole = packet.is_keyframe and packet.pts == 0
                # Stored in rising order, over the joins too: `ended` is the last one before, counted from this clip's start.
                if packet.pts is None or not whole or ended is not None and packet.dts <= ended:
                    return False
                times.append(packet.pts)
                ended = packet.dts
            if (len(times) != max(1, round(info['seconds'] * float(rate)))
                    or sorted(times) != [number * int(step) for number in range(len(times))]):
                return False
            ended -= len(times) * int(step)
        with av.open(str(path)) as container:
            # Stored turned or mirrored, in full-range colour or HDR, as phones do: made like the others only by encoding.
            shown = next(container.decode(container.streams.video[0]), None)
            if shown is None or any(orientation(shown)) or shown.color_range == 2 or is_hdr(shown):
                return False
    return True


# ---------------------------------------------------------------- the sound

def _sound(path, samples, cancelled):
    """Yield 48 kHz stereo float planar frames: exactly `samples` samples of the clip's sound, silence for what it lacks."""
    import av
    import numpy as np
    given = 0
    if path is not None:
        with av.open(str(path)) as container:
            if container.streams.audio:
                # One channel goes to both sides as loud as it is; the library's own way to stereo makes it 3 dB quieter.
                one = container.streams.audio[0].codec_context.channels == 1
                resampler = av.AudioResampler(format='fltp', layout='mono' if one else SOUND_LAYOUT, rate=SOUND_RATE)
                for frame in container.decode(container.streams.audio[0]):
                    _check(cancelled)
                    for part in resampler.resample(frame):
                        take = min(part.samples, samples - given)
                        if take <= 0:
                            break
                        array = part.to_ndarray()[:, :take]
                        yield np.repeat(array, 2, 0) if one else array
                        given += take
                    if given >= samples:
                        break
                if given < samples:
                    for part in resampler.resample(None):
                        take = min(part.samples, samples - given)
                        if take <= 0:
                            break
                        array = part.to_ndarray()[:, :take]
                        yield np.repeat(array, 2, 0) if one else array
                        given += take
    while given < samples:
        take = min(SOUND_RATE, samples - given)
        yield np.zeros((2, take), np.float32)
        given += take


# ---------------------------------------------------------------- the join

def concat_videos(sources, *, output_root=None, input_root=None, width=None, height=None, fps=None, cancelled=None,
                  progress=None):
    """Join `sources` into a new creation; return {'id', 'output', 'geometry', 'concat'}.

    cancelled: a function that says whether to stop (raises ConcatCancelled; nothing is left behind).
    progress: called as progress(frames_written, frames_expected)."""
    started = time.monotonic()
    if output_root is None or input_root is None:
        from . import host
        folders = host.folders()
        output_root = folders.get_output_directory() if output_root is None else output_root
        input_root = folders.get_input_directory() if input_root is None else input_root
    output_root, input_root = Path(output_root).resolve(), Path(input_root).resolve()
    if not isinstance(sources, (list, tuple)) or not MIN_SOURCES <= len(sources) <= MAX_SOURCES:
        raise ConcatError('Give from %d to %d videos' % (MIN_SOURCES, MAX_SOURCES), 'count')
    found = [_resolve(index, source, output_root, input_root) for index, source in enumerate(sources)]
    infos = [_probe(index, item[0]) for index, item in enumerate(found)]
    out_width, out_height, rate = _target(infos, width, height, fps)
    expected = sum(max(1, round(info['seconds'] * float(rate))) for info in infos)
    with_sound = any(info['audio'] for info in infos)

    folder = output_root / 'FreeVideo' / datetime.now().strftime('%Y-%m-%d') / uuid.uuid4().hex
    target = folder / 'video.mp4'
    report_path = target.with_suffix('.request.json')
    temporary = report_path.with_name(report_path.name + '.' + uuid.uuid4().hex[:8] + '.tmp')
    new_day = not folder.parent.exists()
    try:
        folder.mkdir(parents=True)
        written, lengths = _write(found, infos, target, out_width, out_height, rate, with_sound, cancelled, progress, expected)
        seconds = written / float(rate)
        concat = dict(
            action='concat',
            sources=[dict(kind=kind, ref=reference, work=identity, width=info['width'], height=info['height'],
                          fps=float(info['fps']), seconds=round(info['seconds'], 3), audio=info['audio'],
                          frames=length)
                     for (path, kind, reference, identity), info, length in zip(found, infos, lengths)],
            width=out_width, height=out_height, fps=float(rate), frames=written,
            sound=dict(rate=SOUND_RATE, channels=2) if with_sound else None)
        report = dict(success=True, geometry=dict(width=out_width, height=out_height, frames=written, fps=float(rate),
                                                  seconds=seconds),
                      request_seconds=round(time.monotonic() - started, 3), video={}, encoding={}, concat=concat)
        with temporary.open('w', encoding='utf-8') as stream:
            json.dump(report, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        _check(cancelled)
        os.replace(temporary, report_path)
    except BaseException:
        for name in ('video.mp4', 'video.request.json'):
            (folder / name).unlink(missing_ok=True)
        for leftover in (folder, folder.parent) if new_day else (folder,):
            try:
                leftover.rmdir()
            except OSError:
                pass
        raise
    finally:
        temporary.unlink(missing_ok=True)
    relative = target.relative_to(output_root)
    return dict(id='/'.join(relative.parts[1:3]), output=relative.as_posix(), geometry=report['geometry'], concat=concat)


def _write(found, infos, target, width, height, rate, with_sound, cancelled, progress, expected):
    """Write every source, in order, into `target`; (frames written, frames each source gave)."""
    import av
    from av.audio.frame import AudioFrame
    copied = _alike(found, infos, width, height, rate, cancelled)
    lengths = []
    written = 0
    sound_written = 0
    with av.open(str(target), 'w', format='mp4', options={'movflags': 'faststart'}) as output:
        if copied:
            with av.open(str(found[0][0])) as container:
                first = container.streams.video[0]
                picture = output.add_stream_from_template(first)
                picture.time_base = first.time_base
        else:
            picture = video_threads.pin(output.add_stream('libx264', rate=rate))
            picture.width, picture.height, picture.pix_fmt = width, height, 'yuv420p'
            picture.time_base = 1 / rate
        audio = None
        if with_sound:
            audio = output.add_stream('aac', rate=SOUND_RATE)
            audio.layout = SOUND_LAYOUT
        for path, kind, reference, identity in found:
            count = 0
            if copied:
                with av.open(str(path)) as container:
                    stream, packets = _copied(container)
                    offset = int(written / rate / stream.time_base)
                    for packet in packets:
                        _check(cancelled)
                        packet.pts, packet.dts, packet.stream = packet.pts + offset, packet.dts + offset, picture
                        output.mux(packet)
                        count += 1
                written += count
                if progress is not None:
                    progress(written, max(expected, written))
                frames = ()
            else:
                frames = _pictures(path, width, height, rate, infos[len(lengths)]['seconds'], cancelled)
            for frame in frames:
                _check(cancelled)
                frame.pts, frame.time_base = written, 1 / rate
                frame.pict_type = av.video.frame.PictureType.NONE
                for packet in picture.encode(frame):
                    output.mux(packet)
                written += 1
                count += 1
                if progress is not None and written % 12 == 0:
                    progress(written, max(expected, written))
            lengths.append(count)
            if audio is not None:
                # This clip's sound ends where its picture ends: the join sits on the same sample for both.
                wanted = round(written * SOUND_RATE / float(rate)) - sound_written
                for array in _sound(path if infos[len(lengths) - 1]['audio'] else None, wanted, cancelled):
                    _check(cancelled)
                    frame = AudioFrame.from_ndarray(array, format='fltp', layout=SOUND_LAYOUT)
                    frame.sample_rate, frame.pts, frame.time_base = SOUND_RATE, sound_written, Fraction(1, SOUND_RATE)
                    for packet in audio.encode(frame):
                        output.mux(packet)
                    sound_written += array.shape[1]
        if not copied:
            for packet in picture.encode(None):
                output.mux(packet)
        if audio is not None:
            for packet in audio.encode(None):
                output.mux(packet)
    if not written:
        raise ConcatError('The videos have no picture to join', 'empty')
    if progress is not None:
        progress(written, written)
    return written, lengths


# ---------------------------------------------------------------- the route

def register():
    """POST /freevideo/video/concat {"sources": [{"work": ...} | {"upload": ...}, ...], "width"?, "height"?, "fps"?, "job"?}
    answers concat_videos' result; a refused request answers 400 {"error", "code", "index"?}. One join runs at a time.
    With a `job` (the page's own id, 1 to 64 of A-Z a-z 0-9 _ -), GET /freevideo/video/concat/progress?job= answers
    {"state": "waiting"|"running"|"none", "written", "expected"} (frames) while it waits or runs, and
    POST /freevideo/video/concat/stop {"job"} stops it, waiting or running ({"stopped": true}; one not known or ended:
    {"stopped": false}); the stopped join answers 409 {"code": "stopped"} and leaves nothing behind. A job id already
    waiting or running is refused with 409 {"code": "busy"}; a job is forgotten when its join ends, however it ends."""
    import asyncio
    from aiohttp import web
    from . import host
    server = host.server()
    if server is None or getattr(server, '_freevideo_concat_registered', False):
        return
    server._freevideo_concat_registered = True
    # job id -> {'state', 'written', 'expected', 'stop': threading.Event}; guarded by `table`.
    jobs, table = {}, threading.Lock()

    def run(body, entry):
        stop = entry['stop'] if entry is not None else None

        def progress(written, expected):
            entry.update(written=int(written), expected=int(expected))
        with my_turn(lambda: stop is not None and stop.is_set()):
            if stop is not None and stop.is_set():
                raise ConcatCancelled('Joining was stopped')
            if entry is not None:
                entry['state'] = 'running'
            return concat_videos(body.get('sources'), width=body.get('width'), height=body.get('height'), fps=body.get('fps'),
                                 cancelled=stop.is_set if stop is not None else None, progress=progress if entry is not None else None)

    @server.routes.post('/freevideo/video/concat')
    async def concat(request):
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return web.json_response(dict(error='Send a JSON object', code='invalid'), status=400)
        job = body.get('job')
        if job is not None and not (isinstance(job, str) and JOB_ID.match(job)):
            return web.json_response(dict(error='A job is 1 to 64 of A-Z a-z 0-9 _ -', code='invalid'), status=400)
        entry = None
        if job is not None:
            with table:
                if job in jobs:
                    return web.json_response(dict(error='This job is already waiting or running', code='busy'), status=409)
                entry = jobs[job] = dict(state='waiting', written=0, expected=0, stop=threading.Event())
        try:
            return web.json_response(await asyncio.to_thread(awake_for('join', run), body, entry))
        except ConcatCancelled:
            return web.json_response(dict(error='Joining was stopped', code='stopped'), status=409)
        except ConcatError as error:
            answer = dict(error=str(error), code=error.code)
            if error.index is not None:
                answer['index'] = error.index
            return web.json_response(answer, status=400)
        except OSError as error:
            logging.exception('[FreeVideo] Joining videos failed')
            from .known_reasons import file_answer
            return web.json_response(dict(error='The videos could not be joined', code='failed', **file_answer(error)), status=500)
        finally:
            if job is not None:
                with table:
                    jobs.pop(job, None)

    @server.routes.get('/freevideo/video/concat/progress')
    async def concat_progress(request):
        with table:
            entry = jobs.get(request.query.get('job', ''))
            state = dict(state=entry['state'], written=entry['written'], expected=entry['expected']) if entry else dict(state='none', written=0, expected=0)
        return web.json_response(state)

    @server.routes.post('/freevideo/video/concat/stop')
    async def concat_stop(request):
        try:
            body = await request.json()
        except ValueError:
            body = None
        job = body.get('job') if isinstance(body, dict) else None
        with table:
            entry = jobs.get(job) if isinstance(job, str) else None
            if entry is not None:
                entry['stop'].set()
        return web.json_response(dict(stopped=entry is not None))
