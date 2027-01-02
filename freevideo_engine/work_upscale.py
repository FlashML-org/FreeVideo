"""Upscaling a finished video by one 1.5x step (any frame rate: its pictures go onto the model's 24 fps clock).

The video's own frames, encoded by the video VAE, take the place of a first
pass: the learned latent upscale and three light refinement steps follow
(refine_schedule.UPSCALE), and the original sound is copied as is (the
"Use as is" audio path). Torch is imported only where frames are encoded.
"""
import hashlib
import json
import sys
from fractions import Fraction
from pathlib import Path

FACTOR = 1.5
# What one step runs, whatever the request's own settings say (comfy_bridge applies it). The page reads the frames
# this computer admits for an upscale from the quality level with these steps (web/upscale_offer.js UPSCALE_PLAN).
PLAN = dict(two_pass=True, base_steps=8, refine_steps=3, step_cache=None, upscale_factor=FACTOR)
from . import video_colour
from .frame_upscale import NotUpscalable, UPLOADED, packet_times, rate_of, work_request as frame_work_request
from .moved_works import same_work
from .request_paths import on_network


SHORTEST_FRAMES = 39  # the detailed step's shortest clip on its 24 fps clock (original_audio.canvas_for)


class ShortSound(ValueError):
    """The video's sound ends more than a picture before its pictures do."""


def size(width, height):
    """The upscaled size, or None: both sides must be multiples of 64 so the larger
    size stays on the 32-pixel grid with the same shape."""
    if any(type(n) is not int or n <= 0 or n % 64 for n in (width, height)):
        return None
    return width * 3 // 2, height * 3 // 2


def work_request(output_directory, relative):
    """A finished, non-preview FreeVideo work in this output folder: (video, saved state). One step needs the
    prompt and seed saved with the work, so a video without a saved request is refused."""
    if not isinstance(relative, str) or not relative.strip() or on_network(relative):
        raise NotUpscalable('outside')
    if relative.endswith(UPLOADED):
        raise NotUpscalable('no_request')       # a video the person brought in was made from no request
    output_root = Path(output_directory).resolve()
    video = (output_root / relative).resolve()
    try:
        video.relative_to(output_root / 'FreeVideo')
    except ValueError:
        raise NotUpscalable('outside') from None
    if not video.is_file():
        raise NotUpscalable('missing')
    path = video.parent / 'comfy-request.json'
    try:
        state = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
    except (OSError, ValueError):
        state = {}
    geometry = state.get('geometry') if isinstance(state, dict) else None
    if (not isinstance(state, dict) or not isinstance(geometry, dict) or type(state.get('seed')) is not int
            or not same_work(state.get('output'), video)):
        raise NotUpscalable('no_request')
    if state.get('status') != 'complete':
        raise NotUpscalable('unfinished')
    if state.get('preview'):
        raise NotUpscalable('preview')
    if size(geometry.get('width'), geometry.get('height')) is None:
        raise NotUpscalable('size_step')
    return video, state


def _digest(path):
    value = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            value.update(block)
    return value.hexdigest()


def resample(times):
    """(picture count, picks) on the model's own 24 fps clock for pictures shown at `times`: picks[k] is the index
    of the picture (in order of time) shown at tick k, the one nearest to it. A video that keeps 24 fps exactly,
    or whose pictures carry no times, is used picture for picture (picks None). Any other rate or a rate that
    varies is read off the pictures' own times, so the result lasts as long as the video and its sound."""
    if not times or any(value is None for value in times):
        return len(times), None
    ordered = sorted(times)
    if len(ordered) == 1:
        return 1, None
    rate, even = rate_of(ordered)
    if even and abs(rate / 24 - 1) < 1e-4:
        return len(ordered), None
    from bisect import bisect_left
    spacing = (ordered[-1] - ordered[0]) / (len(ordered) - 1)
    count = max(1, int((ordered[-1] - ordered[0] + spacing) * 24 + Fraction(1, 2)))
    picks = []
    for tick in range(count):
        when = ordered[0] + Fraction(tick, 24)
        at = bisect_left(ordered, when)
        picks.append(at if at == 0 or (at < len(ordered) and ordered[at] - when < when - ordered[at - 1]) else at - 1)
    return count, picks


def source(path):
    """Inspect a finished MP4: one picture stream whose sides are multiples of 64, and a sound track
    (copied as is). Any frame rate is taken: the pictures are put on the model's 24 fps clock by their own
    times (resample), so the frame count returned is that clock's. Returns its identity and size."""
    import av
    path = Path(path).expanduser().resolve()
    if path.suffix.lower() != '.mp4' or not path.is_file():
        raise NotUpscalable('missing')
    try:
        with av.open(str(path)) as container:
            if len(container.streams.video) != 1 or not container.streams.audio:
                raise NotUpscalable('streams')
            stream = container.streams.video[0]
            width, height = stream.codec_context.width, stream.codec_context.height
            times = packet_times(container, stream)
            frames = len(times)
    except (av.error.FFmpegError, OSError) as error:
        raise NotUpscalable('missing') from error
    if frames <= 0:
        raise NotUpscalable('missing')
    frames, _ = resample(times)
    if size(width, height) is None:
        raise NotUpscalable('size_step')
    return dict(output=str(path), sha256=_digest(path), bytes=path.stat().st_size,
                width=width, height=height, frames=frames, fps=24,
                source_frames=len(times))


def audio_row(source_info):
    """The video's own sound, used as is and cut where its pictures end: an encoder pads
    the last sound packet, which would otherwise add a block of repeated frames."""
    from .original_audio import inspect
    row = dict(path=source_info['output'], sha256=source_info['sha256'], bytes=source_info['bytes'],
               kind='audio', use='original')
    info = inspect(row)
    end = min(info['end_sample'], source_info['frames'] * info['sample_rate'] // 24)
    if end * 24 < (source_info['frames'] - 1) * info['sample_rate']:
        raise ShortSound("The video's sound is shorter than its pictures; it cannot be upscaled")
    return dict(row, range=dict(start_sample=0, end_sample=end))


# Why the detailed step cannot be made of a video that the quick 1.5x frame-wise size (frame_upscale) can still make.
# Each is the whole line shown for that reason, in English and Chinese (whole sentences, so each language is translated as one).
FRAME_ROUTE = dict(
    no_request=('This video cannot use the detailed upscale, so it uses the quick one: it has no saved prompt and seed.', '这段视频不能用精细放大，已改用快速放大：它没有保存提示词和种子。'),
    size_step=('This video cannot use the detailed upscale, so it uses the quick one: its width or height is not a multiple of 64.', '这段视频不能用精细放大，已改用快速放大：它的宽或高不是 64 的倍数。'),
    clip_short=('This video cannot use the detailed upscale, so it uses the quick one: it is too short.', '这段视频不能用精细放大，已改用快速放大：它的时长太短。'),
    sound_short=('This video cannot use the detailed upscale, so it uses the quick one: its sound ends before its pictures.', '这段视频不能用精细放大，已改用快速放大：它的声音比画面先结束。'),
    mac=('"Upscale with added detail" is not available on Mac yet, so "Quick upscale" was used.', 'Mac 上暂不支持“放大并补出细节”，已改用“快速放大”。'))


def frame_route_instead(output_directory, relative):
    """One of FRAME_ROUTE's codes when the detailed step cannot be made of this video for that reason alone and the quick
    size can be made of it, else None (the detailed step can, or cannot for another reason, or the quick size cannot
    either: the detailed step's own refusal stands, as the page shows it)."""
    try:
        video, _ = work_request(output_directory, relative)
        info = source(video)
        if sys.platform == 'darwin':
            return _quick(output_directory, relative, 'mac')
        if info['frames'] < SHORTEST_FRAMES:
            # Asked of the pictures: their sound is short for the same reason, or padded past the limit by its encoder.
            code = 'clip_short'
        else:
            audio_row(info)
            return None
    except NotUpscalable as error:
        code = error.code if error.code in FRAME_ROUTE else None
    except ShortSound:
        code = 'sound_short'
    except ValueError as error:
        # The sound is under the shortest clip (original_audio's own limit): the same case, found a step earlier.
        code = 'sound_short' if getattr(error, 'code', None) == 'audio_original_short' else None
    return _quick(output_directory, relative, code)


def _quick(output_directory, relative, code):
    """`code` where the quick size can be made of this video, else None."""
    if code is None:
        return None
    if relative.endswith(UPLOADED):
        return code         # what the quick size cannot make larger either, it says itself when it opens the file
    try:
        frame_work_request(output_directory, relative, 'fast')
    except NotUpscalable:
        return None
    return code


def route(output_directory, upscale_from, upscale_to):
    """(upscale_to, reason): 'fast' with the reason code when an upscale asked for the detailed step is made the quick size
    instead, else upscale_to as it is and None. Only a request for the detailed step (neither 4k nor fast) is changed."""
    if not upscale_from or upscale_to in ('4k', 'fast'):
        return upscale_to, None
    reason = frame_route_instead(output_directory, upscale_from)
    return ('fast', reason) if reason else (upscale_to, None)


# What a request may say of the video's own sound: the file, how it is used and the range it was cut to.
_OWN_SOUND_FIELDS = {'path', 'sha256', 'bytes', 'kind', 'use', 'range'}


def _is_own_sound(value, row):
    """Whether a request's row names the video's own sound: the same file (by its identity on disk, so a drive letter's
    case, a short name or a long-path prefix does not matter, and by its checksum), used as it is. Its range is not
    compared: the one this engine computes (audio_row) is the one used, and another PyAV's decoder may count a few
    samples differently, which is the same sound."""
    import os
    if (not isinstance(value, dict) or set(value) - _OWN_SOUND_FIELDS or value.get('kind', 'audio') != 'audio'
            or value.get('use') != 'original' or value.get('sha256') != row['sha256']):
        return False
    try:
        return os.path.samefile(value['path'], row['path'])
    except (KeyError, TypeError, ValueError, OSError):
        return False


def media(requested, source_info):
    """The request's media: only the video's own sound (audio_row)."""
    row = audio_row(source_info)
    rows = (requested or {}).get('references') or []
    if (requested or {}).get('loras') or any(not _is_own_sound(value, row) for value in rows):
        raise ValueError('An upscale of a finished video takes no other inputs')
    return {'version': 1, 'references': [row], 'loras': []}


def request(value):
    """The --media file for media(): its rows as a request gives them. media_request.read adds each file's sha256
    and size itself and refuses them in a request; read back, the rows are media()'s again, which media() checks."""
    return dict(value, references=[{k: v for k, v in row.items() if k not in ('sha256', 'bytes')}
                                   for row in value['references']])


def check(source_info, canvas, sampling_plan):
    """The request samples exactly this video's frames at 1.5x its size."""
    first = sampling_plan.get('first') or {}
    from .geometry import geometry
    from .refine_schedule import UPSCALE
    if (sampling_plan.get('refine_schedule') != UPSCALE or sampling_plan.get('scale') != FACTOR
            or (first.get('width'), first.get('height')) != (source_info['width'], source_info['height'])
            or (canvas['width'], canvas['height']) != size(source_info['width'], source_info['height'])
            or canvas.get('requested_frames') != source_info['frames']
            or canvas['frames'] != geometry(frames=source_info['frames'])['frames']):
        raise ValueError('The upscale request does not match the video it upscales')


def _picks(path):
    """resample's picks for this file's pictures."""
    import av
    with av.open(str(path)) as container:
        return resample(packet_times(container, container.streams.video[0]))[1]


@video_colour.many_frames()
def _frames(path, width, height, count, picks=None):
    """All frames as RGB uint8, the last one repeated up to the aligned count. `picks` (resample) names the picture
    each of the first frames shows; None takes the pictures in order."""
    import av
    import numpy as np
    pixels = np.empty((count, height, width, 3), dtype=np.uint8)
    wanted = {}
    for tick, at in enumerate(picks if picks is not None else range(count)):
        if tick < count:
            wanted.setdefault(at, []).append(tick)
    index = shown = 0
    last = max(wanted, default=-1)
    with av.open(str(path)) as container:
        for frame in video_colour.frames(container):
            if index > last:
                break
            if index in wanted:
                image = video_colour.rgb(frame).to_ndarray()
                if image.shape != (height, width, 3):
                    raise ValueError('The video changed size; it cannot be upscaled')
                for tick in wanted[index]:
                    pixels[tick] = image
                    shown = max(shown, tick + 1)
            index += 1
    if not shown:
        raise NotUpscalable('missing')
    pixels[shown:] = pixels[shown - 1]
    return pixels, shown


def _first_frames(path, width, height, count):
    """The first pass's frames: each tick of the 24 fps clock shows the picture resample picks for it."""
    return _frames(path, width, height, count, _picks(path))


def first_pass(request, torch, *, base, progress=None):
    """Encode the finished video as the request's first pass on the CPU.

    Returns (video latents, audio latents, first-pass record, receipt). The audio
    latents are the clean "Use as is" track from the request's conditioning, so
    the sound is never resampled by the model.
    """
    import time
    info = request['upscale_source']
    path = Path(info['output'])
    if path.stat().st_size != info['bytes'] or _digest(path) != info['sha256']:
        raise ValueError('The video changed after it was chosen; choose it again to upscale')
    first = request['sampling_plan']['first']
    width, height, frames = first['width'], first['height'], first['frames']
    if (width, height) != (info['width'], info['height']):
        raise ValueError('The upscale request does not match the video it upscales')
    started = time.perf_counter()
    pixels, used = _first_frames(path, width, height, frames)
    from .vae_weights import load_video_encoder
    from .media_encoding import encode_visual_in_room
    vae, _ = load_video_encoder(base)
    try:
        if hasattr(torch, 'cuda') and torch.cuda.is_available():
            torch.cuda.reset_peak_memory_stats()
        video = encode_visual_in_room(vae, pixels, posterior='mode', progress=progress)
        peak = torch.cuda.max_memory_allocated() if torch.cuda.is_available() else 0
    finally:
        del vae
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    del pixels
    from .fixed_track import split
    value = torch.load(request['conditioning'], map_location='cpu', weights_only=True)
    _, fixed = split(list(value.get('references') or []), frames, 'cpu')
    del value
    if fixed is None:
        raise ValueError('An upscale copies the video\'s own sound; it was not in the request')
    ticks = fixed.shape[0] // 2
    audio = fixed.reshape(2, ticks, 32).permute(0, 2, 1).contiguous()
    expected = (1, 24, (frames - 5) // 17 * 5 + 2, height // 16, width // 16)
    if tuple(video.shape) != expected or not bool(torch.isfinite(video).all()):
        raise ValueError('The encoded video does not match the planned first pass')
    seconds = time.perf_counter() - started
    record = dict(source='finished_video', step_seconds=[], sample_seconds=seconds, encode_seconds=seconds,
                  frames_read=used, torch_peak_allocated_bytes=peak, torch_peak_reserved_bytes=peak)
    receipt = dict(first_pass_reused=False, first_pass_source='finished_video',
                   first_pass_source_output=info['output'], upscale_source_sha256=info['sha256'])
    return video, audio, record, receipt
