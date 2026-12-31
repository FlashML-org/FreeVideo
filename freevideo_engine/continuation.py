"""Fixed prefix context on the existing two-pass text sampler's clocks."""
from contextlib import contextmanager
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
from . import picture_size
from .picture_open import open_picture

from . import video_colour

OVERLAP_FRAMES = 22
LATENT_FRAMES = 7
LEAD_IN_TICKS = 15
LEAD_IN_SAMPLES = LEAD_IN_TICKS * 800
LEAD_IN_FADE = 240
LEAD_IN_RATE = 32000
CLEAN_T = 1.
AUDIO_CONTEXT_DEFAULT = 'clean'
ADALN_TASK = 'ref2va_audio'
ANCHOR_ADALN_TASK = 'ref2va_av'  # visual reference clock + CLEAN_T (no reference audio)
# Told to the model when the first frame of the whole film is its reference picture.
FIRST_FRAME_NOTE = ('The reference image is the very first frame of this whole film: keep the same person, clothing, '
                    'location, framing and colour tone as in that image throughout.')
FIRST_FRAME_MAX_BYTES = 8 * 1024 * 1024
FIRST_FRAME_MAX_SIDE = 16384  # geometry.LONGEST_SIDE
FIRST_SOUND_MAX_BYTES = 4 * 1024 * 1024
FIRST_SOUND_SECONDS = 6
# The picture the model is given is half the side of the film's first frame, but not under this
# on its short side: on a real six-part chain it held framing and colour as well as the full
# picture for a third of the extra sampling time. Smaller pictures are not tested.
FIRST_FRAME_REFERENCE_SHORT = 384
VERSION = 1

MISSING = 'The previous video lacks the data needed to extend it. Generate it again with this version of FreeVideo.'
SIZE_MISMATCH = 'Use the same aspect ratio as the previous video.'
# Every refusal starts with UNSUPPORTED, then says what to change.
UNSUPPORTED = 'Extend from video cannot be used with these settings.'
UNSUPPORTED_DEVICE = UNSUPPORTED + ' Extending a video needs an NVIDIA GPU or a Mac. To make a new video, clear "Extend from video".'
UNSUPPORTED_PASSES = UNSUPPORTED + ' Turn on "Faster second pass" and turn off the first-pass preview.'
UNSUPPORTED_REFINE = UNSUPPORTED + ' Clear either "Second pass of preview" or "Extend from video".'
UNSUPPORTED_MEDIA = UNSUPPORTED + ' Use images as references, and remove video, audio and pre-encoded inputs.'
INVALID_FRAMES = 'Frame count must be 5 + 17n and at least 39 (39, 56, 73, 90, ...).'
INVALID_FILE = 'Choose an existing MP4 video using its absolute path.'


def validate_audio_context(value):
    if value not in ('clean', 'renoise'):
        raise ValueError('FREEVIDEO_CONTINUATION_AUDIO must be clean or renoise')
    return value


def audio_context():
    """Resolve once at engine admission, then carry the value in the request."""
    return validate_audio_context(os.environ.get('FREEVIDEO_CONTINUATION_AUDIO', AUDIO_CONTEXT_DEFAULT))


def _machine_backend():
    from .paths import data_root
    try:
        machine = json.loads((data_root() / 'machine.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        machine = {}
    if not isinstance(machine, dict):
        machine = {}
    return machine.get('device_backend', 'cuda')


def supported():
    """Platform capability, without loading Torch or probing a GPU."""
    if _machine_backend() not in ('cuda', 'mps'):
        return False, 'unsupported_device'
    return True, None


def previews_supported(backend=None):
    """A continued part can stop at its first pass and be finished from it, or be made in one pass: NVIDIA only."""
    return (backend or _machine_backend()) == 'cuda'


# Whether a video that goes on from another may be made at the levels of one pass (High, Max) everywhere it is asked for: the
# pages, the canvas and the Agent. False holds such a video to two passes of 8 + 3 steps, as on a Mac.
EVERY_LEVEL = True


def every_level():
    """Whether one video that continues another may be made in one pass here. Each part of a video made in parts, and one at the
    fastest level, are not among them."""
    return EVERY_LEVEL and previews_supported()


def validate_frames(frames):
    """A canvas that was already made must be on the model's grid and long enough for a part."""
    if type(frames) is not int or frames < 39 or (frames - 5) % 17:
        raise ValueError(INVALID_FRAMES)


def part_frames(frames):
    """The count a request asks for, checked to be a positive integer and returned as given.

    A count off the grid or below the shortest part is not refused: geometry(shortest=True) makes the
    canvas with the next count the model makes, and reports both numbers (requested_frames, frames).
    """
    if type(frames) is not int or frames < 1:
        raise ValueError('Frame count must be a positive integer.')
    return frames


def used_frames(frames):
    """The count of frames the video will have for a requested count."""
    from .geometry import SHORTEST_FRAMES, aligned_frames
    return aligned_frames(max(part_frames(frames), SHORTEST_FRAMES))


def references_supported(backend=None):
    """A continued part takes the references a new video takes: NVIDIA only. The Mac engine takes pictures and one sound."""
    return (backend or _machine_backend()) == 'cuda'


def place_guides(media, frames, hidden=0):
    """The media with each still on its frame of the sampled part, whose first frames are the previous video's: a request
    counts from the first new frame. The last frame is the last one shown, before a hidden tail. A guide clip covers the
    whole part, so it is told how many frames come before its first one (media_encoding.prepare)."""
    from .media_request import LAST
    rows = media.get('references') or []
    if not any(row.get('guide') for row in rows):
        return media
    return dict(media, references=[
        row if not row.get('guide') else dict(row, lead=OVERLAP_FRAMES) if row['kind'] == 'video' else
        dict(row, guide_index=frames - 1 - hidden if row['guide_index'] == LAST else row['guide_index'] + OVERLAP_FRAMES)
        for row in rows])


def with_sound(media, row):
    """The media with the sound a part speaks with: the last reference, before the frames and the clip at places of their own."""
    rows = media.get('references') or []
    return dict(media, version=1, references=[*(other for other in rows if not other.get('guide')), row,
                                              *(other for other in rows if other.get('guide'))])


def shows(media):
    """Whether the model sees anything of the media of a continued part: its sampling tables follow that."""
    media = media or {}
    return any(media.get(key) for key in ('first', 'last', 'middle')) or senses(media.get('references'))[0]


def senses(references):
    """(seen, heard): whether these reference rows show the model anything, and whether one of them is a sound.

    A reference video is seen; whether it has a sound too is known once it is encoded. One taken for its voice alone is only
    heard, one the first step already leaves out is neither, and a sound used as is is the part's own, not a reference."""
    rows = [row for row in references or [] if row.get('use') != 'original' and row.get('early_steps') != 0]
    seen = [row['kind'] in ('image', 'video') and not row.get('voice_only') for row in rows]
    return any(seen), not all(seen)


def validate_route(*, task='t2va', two_pass=True, preview=False, refine_from=None,
                   media=None, backend=None, anchor=False, sound=False, original_audio=False):
    """anchor: the part also takes references the model sees (pictures, videos, or an explicit anchor);
    sound: it takes a sound to listen to, its own or the film's opening sound;
    original_audio: the part's sound is one audio clip used as is, apart from the references."""
    media = media or {}
    references = media.get('references')
    if original_audio:
        from .original_audio import original
        kept = original(media) if isinstance(references, list) else None
        if references and kept is None:
            raise ValueError(UNSUPPORTED_MEDIA)
        # The clip used as is is the part's own sound, not a reference; it takes no voice reference.
        references = [row for row in references if row is not kept] if references else references
    kinds = ([row.get('kind') if isinstance(row, dict) else None for row in references]
             if isinstance(references, list) else None)
    valid_reference = (kinds is not None and kinds.count('image') + kinds.count('audio') == len(kinds)
                       and (anchor or not kinds.count('image'))
                       and kinds.count('audio') == (1 if sound else 0))
    valid_task = task == ('ref2va' if anchor else 't2va')
    if sound:
        valid_task = valid_reference and task in (('ref2va', 'ref2va_av') if anchor else ('t2va', 'ref2va', 'ref2va_audio'))
    if original_audio:
        valid_task = not sound and task in (('ref2va', 'ref2va_av') if anchor else ('t2va', 'ref2va', 'ref2va_audio', 'ref2va_av'))
    framed = any(media.get(key) for key in ('first', 'last', 'middle'))
    if references_supported(backend):
        # What the rows are decides the sampling tables, so it must be what the part is planned with.
        # A first, last or middle frame is a still on its own place of the part once the request is read (place_guides).
        valid_reference = ((kinds is not None or framed) and all(kind in ('image', 'video', 'audio') for kind in kinds or [])
                           and shows(dict(media, references=references)) == anchor)
        heard = valid_reference and senses(references)[1]
        valid_task = (valid_reference or not sound) and task in (
            # A reference video's own sound is found when it is encoded.
            ('ref2va', 'ref2va_av') if anchor else
            ('t2va', 'ref2va', 'ref2va_audio', 'ref2va_av') if original_audio else
            ('t2va', 'ref2va', 'ref2va_audio') if heard else ('t2va',))
    if not supported()[0] or backend not in (None, 'cuda', 'mps'):
        raise ValueError(UNSUPPORTED_DEVICE)
    if refine_from and not previews_supported(backend):
        raise ValueError(UNSUPPORTED_REFINE)
    # One pass goes on from the ending at the final size alone; a preview and its second pass are two by nature.
    if ((preview or not two_pass) and not previews_supported(backend)) or (not two_pass and (preview or refine_from)):
        raise ValueError(UNSUPPORTED_PASSES)
    # On the Mac keyframes reach a continued part as pictures (comfy_media.continued); here they are a request error.
    if (not valid_task or media.get('conditioning_info')
            or not references_supported(backend) and any(media.get(key) for key in ('first', 'last'))
            or ((references or framed and references_supported(backend)) and not valid_reference)):
        raise ValueError(UNSUPPORTED_MEDIA)


def check_encoded(rows, anchor):
    """A continued part's encoded references must be the kind it was planned with: the sampling tables follow it."""
    if any(row['kind'] in ('image', 'video') for row in rows) != anchor:
        raise ValueError('The encoded images, videos or reference audio are not the kind this part was planned with')

def encoded_references(conditions, task, anchor):
    """Check a continued part's encoded references: its pictures, then the engine's sound. True when the sound is there."""
    rows = conditions or []
    images = [row for row in rows if row['kind'] == 'image' and row.get('audio_latent') is None]
    sound = (task == ('ref2va_av' if anchor else 'ref2va_audio') and len(rows) == len(images) + 1
             and rows[-1]['kind'] == 'audio' and rows[-1].get('audio_latent') is not None)
    if not rows or anchor != bool(images) or len(images) + sound != len(rows):
        raise ValueError('Extending takes images, followed only by its own sound')
    return sound


def continuation_pictures(media):
    """The pictures a continued part takes: every image reference, as a part that starts fresh; no other media."""
    references = media.get('references') or []
    # A frame given beside references is a picture at a place of its own by now (media_request.keyframes_as_guides).
    pictures = [row for row in references if row.get('kind') == 'image' and not row.get('guide')]
    if len(pictures) != len(references):
        raise ValueError(UNSUPPORTED_MEDIA)
    return pictures


def sounds_named(prompt):
    """(whether the prompt says whose voice a reference sound is, whether it names one for anything else)."""
    from .chain_store import VOICE_TAG
    from .continued_voice import NAMED
    return bool(VOICE_TAG.search(prompt or '')), bool(NAMED.search(VOICE_TAG.sub('', prompt or '')))


def given_voice(media, wanted, prompt=None):
    """The media without the one reference sound a continued part brings to speak with, and that sound (else None).

    It takes the place of the film's opening sound, which holds no voice when the first part speaks no line. A sound the
    prompt names for something else is a reference like any other."""
    if wanted and prompt is not None and sounds_named(prompt) == (False, True):
        return media, None
    references = media.get('references') or []
    sounds = [row for row in references if row.get('kind') == 'audio' and row.get('use') != 'original']
    if not wanted or len(sounds) != 1:
        return media, None
    rest = [row for row in references if row is not sounds[0]]
    kept = {key: value for key, value in media.items() if key != 'references'}
    return (dict(kept, references=rest) if rest else kept), sounds[0]


def anchor_media(media, path, *, beside=False):
    """Add exactly one explicit global first-frame reference through the media encoder.

    beside: the part takes other references too. The picture follows the pictures among them, which keep their numbers."""
    if any(media.get(key) for key in ('first', 'last', 'conditioning_info', *(() if beside else ('references',)))):
        raise ValueError('--continue-anchor cannot be combined with other media conditioning')
    from .media_request import digest
    source = Path(path).expanduser().resolve(strict=True)
    if not source.is_file() or not source.stat().st_size:
        raise ValueError('--continue-anchor requires a nonempty image file')
    rows = list(media.get('references') or [])
    place = 1 + max((index for index, row in enumerate(rows) if row['kind'] == 'image' and not row.get('guide')), default=-1)
    rows.insert(place, dict(kind='image', path=str(source), sha256=digest(source), bytes=source.stat().st_size))
    return dict(media, version=1, references=rows)


def first_frame_prompt(text):
    """The prompt with the note about the reference picture, inside the picture's own field when it has fields."""
    import re
    field = re.search(r'(?m)^[ \t]*integrated_multimodal_description[ \t]*:[ \t]*', text)
    position = field.end() if field else 0
    return text[:position] + FIRST_FRAME_NOTE + ' ' + text[position:]


def first_frame_png(video_path):
    """The first picture of a finished video."""
    import io
    import av
    with av.open(str(video_path)) as container:
        image = video_colour.rgb(next(video_colour.frames(container))).to_image()
    target = io.BytesIO()
    image.convert('RGB').save(target, format='PNG')
    return target.getvalue()


def pack_first_frame(raw):
    """A PNG as continuation record metadata; every continuation of the film carries the same value."""
    import io
    from PIL import Image
    if not isinstance(raw, bytes) or not raw.startswith(b'\x89PNG\r\n\x1a\n') or len(raw) > FIRST_FRAME_MAX_BYTES:
        raise ValueError('Invalid first frame')
    try:
        with open_picture(io.BytesIO(raw)) as image:
            width, height = image.size
            if not (32 <= width <= FIRST_FRAME_MAX_SIDE and 32 <= height <= FIRST_FRAME_MAX_SIDE):
                raise ValueError('Invalid first frame size')
            image.load()  # A cut-off file opens; it does not decode.
    except (OSError, SyntaxError, Image.DecompressionBombError):
        raise ValueError('Invalid first frame') from None
    return dict(format='png', width=width, height=height, data=base64.b64encode(raw).decode('ascii'))


def unpack_first_frame(value):
    """The PNG a record carries, checked again: a record is a file anyone can replace."""
    try:
        if value['format'] != 'png' or len(value['data']) > (FIRST_FRAME_MAX_BYTES + 2) // 3 * 4:
            raise ValueError('Invalid first frame')
        raw = base64.b64decode(value['data'], validate=True)
        if pack_first_frame(raw) != value:
            raise ValueError('Invalid first frame')
        return raw
    except (KeyError, TypeError, ValueError, OSError):
        raise ValueError('Invalid first frame') from None


def first_frame_reference(raw):
    """(PNG bytes, width, height) of the reference picture made from a kept first frame."""
    import io
    from PIL import Image
    with open_picture(io.BytesIO(raw)) as image:
        width, height = image.size
        scale = max(.5, FIRST_FRAME_REFERENCE_SHORT / min(width, height))
        if scale >= 1:
            return raw, width, height
        small = picture_size.resize(image.convert('RGB'), (round(width * scale), round(height * scale)), Image.LANCZOS)
    target = io.BytesIO()
    small.save(target, format='PNG')
    return target.getvalue(), small.width, small.height


def chain_first_frame(request, video_path=None):
    """The first frame of the whole film `request` continues, as record metadata; None when nothing has it.

    A continued video's record carries it from its own source. The first part of a film never
    stored one: its saved video starts with that frame. A continued part made before records
    carried the frame has no way back to it. Anything that keeps it from being read is a ValueError,
    so every caller falls back the same way.
    """
    try:
        return _chain_first_frame(request, video_path)
    except (ValueError, MemoryError):
        raise
    except Exception:
        raise ValueError('Invalid first frame') from None


def chain_first_frame_picture(request, video_path=None):
    """(PNG bytes, width, height) of the picture a continuation of `request` is given; None when nothing
    has the film's first frame. The bridge and the engine both decide with this, so they cannot disagree."""
    try:
        kept = chain_first_frame(request, video_path)
        return None if kept is None else first_frame_reference(unpack_first_frame(kept))
    except (ValueError, MemoryError):
        raise
    except Exception:
        raise ValueError('Invalid first frame') from None


def _chain_first_frame(request, video_path):
    metadata = _snapshot_value(request)['metadata']
    if metadata.get('first_frame') is not None:
        unpack_first_frame(metadata['first_frame'])
        return metadata['first_frame']
    if metadata['chain']['segment'] != 1 or video_path is None:
        return None
    from .continuation_store import video_id
    if video_id(video_path) != request.get('source_id'):
        raise ValueError(MISSING)
    return pack_first_frame(first_frame_png(video_path))


def pack_first_sound(raw):
    """A bounded stereo PCM16 WAV, starting at the film's first audio sample."""
    import io
    import wave
    try:
        if not isinstance(raw, bytes) or len(raw) > FIRST_SOUND_MAX_BYTES:
            raise ValueError('Invalid first sound')
        with wave.open(io.BytesIO(raw), 'rb') as source:
            rate, samples = source.getframerate(), source.getnframes()
            if (source.getnchannels() != 2 or source.getsampwidth() != 2 or source.getcomptype() != 'NONE'
                    or rate <= 0 or not 0 < samples <= round(FIRST_SOUND_SECONDS * rate)
                    or len(source.readframes(samples + 1)) != samples * 4):
                raise ValueError('Invalid first sound')
        return dict(format='wav', rate=rate, data=base64.b64encode(raw).decode('ascii'))
    except (ValueError, EOFError, wave.Error, OSError):
        raise ValueError('Invalid first sound') from None


def unpack_first_sound(value):
    """Recheck the record's WAV, including its declared rate and decoded size."""
    try:
        if (value['format'] != 'wav' or type(value['rate']) is not int
                or not isinstance(value['data'], str)
                or len(value['data']) > (FIRST_SOUND_MAX_BYTES + 2) // 3 * 4):
            raise ValueError('Invalid first sound')
        raw = base64.b64decode(value['data'], validate=True)
        if pack_first_sound(raw) != value:
            raise ValueError('Invalid first sound')
        return raw
    except (KeyError, TypeError, ValueError, OSError):
        raise ValueError('Invalid first sound') from None


def first_sound_wav(video_path):
    """Decode at most six seconds, at the source rate; duplicate mono without changing its gain."""
    import io
    import wave
    import av
    with av.open(str(video_path)) as container:
        stream = container.streams.audio[0]
        rate = stream.codec_context.sample_rate
        if rate <= 0:
            raise ValueError('Invalid first sound')
        # Read one sample past the size limit to reject an oversized opening, while still
        # accepting a short high-rate source whose actual WAV fits within the bound.
        limit = (FIRST_SOUND_MAX_BYTES - 44) // 4
        count = min(round(FIRST_SOUND_SECONDS * rate), limit + 1)
        saved = 0
        mono = len(stream.codec_context.layout.channels) == 1
        resampler = av.AudioResampler(format='s16', layout='mono' if mono else 'stereo', rate=rate)
        chunks = []
        def keep(frame):
            nonlocal count, saved
            samples = frame.to_ndarray().reshape(-1, 1 if mono else 2)[:count]
            if mono:
                samples = samples.repeat(2, axis=1)
            chunks.append(samples.astype('<i2', copy=False).tobytes())
            count -= len(samples)
            saved += len(samples)
            if saved > limit:
                raise ValueError('Invalid first sound')
        for frame in container.decode(stream):
            for converted in resampler.resample(frame):
                keep(converted)
            if count == 0:
                break
        if count:
            for converted in resampler.resample(None):
                keep(converted)
    target = io.BytesIO()
    with wave.open(target, 'wb') as output:
        output.setparams((2, 2, rate, 0, 'NONE', 'not compressed'))
        output.writeframes(b''.join(chunks))
    return target.getvalue()


def chain_first_sound(request, video_path=None):
    """Carry the opening sound unchanged; only the first part may supply it from its own file."""
    try:
        metadata = _snapshot_value(request)['metadata']
        if metadata.get('first_sound') is not None:
            unpack_first_sound(metadata['first_sound'])
            return metadata['first_sound']
        if metadata['chain']['segment'] != 1 or video_path is None:
            return None
        from .continuation_store import video_id
        if video_id(video_path) != request.get('source_id'):
            raise ValueError(MISSING)
        return pack_first_sound(first_sound_wav(video_path))
    except (ValueError, MemoryError):
        raise
    except Exception:
        raise ValueError('Invalid first sound') from None


def validate_path(video_path):
    path = Path(video_path)
    if not path.is_absolute() or path.suffix.lower() != '.mp4' or not path.is_file():
        raise ValueError(INVALID_FILE)
    return path


def audio_origin(frame):
    return int(round(frame * 40 / 24))


def identity(manifest):
    """Only weights and the persisted context contract determine compatibility."""
    dependencies = json.loads(Path(__file__).with_name('dependencies.json').read_text(encoding='utf-8'))
    weights = dict(groups=sorted((row['group'], row['sha256']) for row in manifest['groups']),
        online_lora={key: spec['modules'] for key, spec in manifest.get('online_lora', {}).get('blocks', {}).items()})
    if manifest.get('weight_delta'):    # weight_delta.beside: the same prepared weights with an acceleration LoRA are others
        weights['weight_delta'] = manifest['weight_delta']
    weights = hashlib.sha256(json.dumps(weights, sort_keys=True).encode('utf-8')).hexdigest()
    return dict(version=VERSION, weights=weights, precision=manifest.get('precision'),
                vdn=dependencies['vdn']['commit'], diffusers=dependencies['diffusers']['patched_tree'],
                models=dependencies['models']['vdn_revision'])


def prepare(video_path, canvas, manifest=None, sampling_plan=None, *, directory=None):
    from .continuation_store import load
    from safetensors.numpy import save
    value = load(validate_path(video_path), directory=directory)
    if value is None:
        raise ValueError(MISSING)
    from .continuation_store import TAG
    metadata = dict(value['metadata'], source_id=value['id'])
    metadata.pop('audio_lead_in', None)
    if 'storage_max_abs_error' in metadata:
        metadata['storage_max_abs_error'] = {key: error for key, error in
            metadata['storage_max_abs_error'].items() if key != 'audio_lead_in'}
    # Freeze the accepted record as immutable bytes. Only the caller's run
    # directory owns a persisted copy; store retention never reaches it.
    raw = save({key: value[key] for key in ('video_lo', 'video_hi', 'audio')},
               metadata={TAG: json.dumps(metadata, sort_keys=True)})
    request = dict(snapshot_data=base64.b64encode(raw).decode('ascii'),
                   snapshot_sha256=hashlib.sha256(raw).hexdigest(), source_id=value['id'])
    return _prepare_snapshot(request, value, canvas, manifest, sampling_plan)


def _prepare_snapshot(request, value, canvas, manifest=None, sampling_plan=None):
    validate_frames(canvas['frames'])
    metadata = value['metadata']
    # A record of another size is set aside like a missing one: the previous video's own ending is
    # encoded instead, which scales the same shape and refuses another one.
    if any(metadata['geometry'][key] != canvas[key] for key in ('width', 'height')):
        raise ValueError(MISSING)
    if manifest is not None and metadata['identity'] != identity(manifest):
        raise ValueError(MISSING)
    # A single pass reads the ending at the final size only (load), whatever first pass the previous video had.
    if sampling_plan is not None and sampling_plan.get('enabled', True) and metadata['first_canvas'] != {
            key: sampling_plan['first'][key] for key in ('width', 'height')}:
        raise ValueError(MISSING)
    chain = metadata['chain']
    origin = chain['frame_origin'] + metadata['geometry']['frames'] - OVERLAP_FRAMES
    ticks = value['audio'].shape[2]
    return dict(request, overlap_frames=OVERLAP_FRAMES, new_frames=canvas['frames'] - OVERLAP_FRAMES,
                frame_origin=origin, audio_origin=audio_origin(origin), segment=chain['segment'] + 1,
                audio_latents=ticks)


def _snapshot_bytes(request):
    from .continuation_store import MAX_BYTES
    try:
        if 'snapshot_data' in request:
            if len(request['snapshot_data']) > (MAX_BYTES + 2) // 3 * 4:
                raise ValueError(MISSING)
            raw = base64.b64decode(request['snapshot_data'], validate=True)
        else:
            with Path(request['snapshot']).open('rb') as source:
                raw = source.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES or hashlib.sha256(raw).hexdigest() != request['snapshot_sha256']:
            raise ValueError(MISSING)
        return raw
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError(MISSING) from None


def _snapshot_value(request):
    from .continuation_store import read_bytes
    from safetensors import SafetensorError
    try:
        return read_bytes(_snapshot_bytes(request))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, SafetensorError):
        raise ValueError(MISSING) from None


def persist_snapshot(request, path):
    """Publish one exact, read-only copy for the managed CLI and all retries."""
    raw = _snapshot_bytes(request)
    path = Path(path)
    with path.open('xb') as target:
        target.write(raw)
    path.chmod(0o400)
    return dict({key: value for key, value in request.items() if key != 'snapshot_data'},
                snapshot=str(path.resolve()))


def remove_snapshot(path):
    """Remove a copy persist_snapshot wrote. It is read-only, which on Windows also forbids removing it: it is made
    writable first. A missing copy is fine."""
    import stat
    path = Path(path)
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    except FileNotFoundError:
        return
    path.unlink(missing_ok=True)


def restore_snapshot(path, digest, canvas):
    request = dict(snapshot=str(Path(path).resolve()), snapshot_sha256=digest)
    value = _snapshot_value(request)
    from .continuation_store import _path
    source_id = value['metadata'].get('source_id')
    try:
        _path(source_id)  # Validate the content identifier, without reading storage.
    except ValueError:
        raise ValueError(MISSING) from None
    return _prepare_snapshot(dict(request, source_id=source_id), value, canvas)


def validate_snapshot(request, canvas, manifest=None, sampling_plan=None):
    """Later admission checks inspect the accepted snapshot, never the store."""
    return _prepare_snapshot(request, _snapshot_value(request), canvas, manifest, sampling_plan)


def summary(request, *, hide_tail_frames=0):
    result = dict({key: request[key] for key in ('overlap_frames', 'new_frames', 'frame_origin', 'audio_origin', 'segment')},
                  audio_lead_in_samples=request.get('audio_lead_in_samples', 0))
    if hide_tail_frames:
        result['new_frames'] -= validate_hide_tail(hide_tail_frames)
    return result


def load(request, stage):
    import torch
    value = _snapshot_value(request)
    # Each pass receives writable tensors of its own; sampling cannot mutate
    # the immutable snapshot used by the next pass or retry.
    return dict(**({'video_only': True} if request.get('video_only') else {}),
                audio_context=validate_audio_context(request.get('audio_context', AUDIO_CONTEXT_DEFAULT)),
                **({'anchor': request['anchor']} if request.get('anchor') else {}),
                video=torch.from_numpy(value['video_lo' if stage == 'first' else 'video_hi'].copy()),
                audio=torch.from_numpy(value['audio'].copy()))


# Dialogue parts settle into an ending over their last ~1.5 s. Hiding 34 frames also hid the pose reset, but the model
# kept talking through the longer hidden tail and the next part opened with stray speech; 17 frames keep the seam
# level steps as low with far less of it.
HIDE_TAIL_FRAMES = 17


def validate_hide_tail(frames):
    # 34 stays valid for continuations recorded by earlier versions.
    if type(frames) is not int or frames not in (0, 17, 34):
        raise ValueError('Hidden tail must be 0, 17 or 34 frames')
    return frames


def tail(video, *, hide_tail_frames=0):
    # clone avoids keeping the entire clip's storage behind a small view.
    hidden = validate_hide_tail(hide_tail_frames) // 17 * 5
    if hidden:
        return video[:, :, -hidden - LATENT_FRAMES:-hidden].detach().cpu().clone()
    return video[:, :, -LATENT_FRAMES:].detach().cpu().clone()


def tail_data(first, video, audio, canvas, sampling_plan, manifest, request=None, *, hide_tail_frames=0):
    chain = ({key: request[key] for key in ('segment', 'frame_origin', 'audio_origin')} if request
             else dict(segment=1, frame_origin=0, audio_origin=0))
    kept = canvas['frames'] - validate_hide_tail(hide_tail_frames)
    start = audio_origin(chain['frame_origin'] + kept - OVERLAP_FRAMES) - chain['audio_origin']
    end = round(kept * 40 / 24) if hide_tail_frames else audio.shape[2]
    return dict(video_lo=first, video_hi=tail(video, hide_tail_frames=hide_tail_frames),
                audio=audio[:, :, start:end].detach().cpu().clone(),
                metadata=dict(identity=identity(manifest), geometry=dict(width=canvas['width'], height=canvas['height'], frames=kept),
                    first_canvas={key: sampling_plan['first'][key] for key in ('width', 'height')}, chain=chain,
                    **({'source_id': request['source_id']} if request and 'source_id' in request else {})))


def capture_audio_lead_in(audio, request, sample_rate):
    """Copy only the seam context from decoded channel-first audio, before trimming."""
    if request is None or sample_rate != LEAD_IN_RATE:
        return None
    ticks = request.get('audio_latents')
    if type(ticks) is not int or ticks < LEAD_IN_TICKS:
        return None
    end = ticks * 800
    if audio.ndim != 2 or audio.shape[0] != 2 or audio.shape[1] < end + LEAD_IN_FADE:
        return None
    import numpy as np
    value = audio[:, end - LEAD_IN_SAMPLES:end + LEAD_IN_FADE]
    if hasattr(value, 'detach'):
        value = value.detach().float().cpu().numpy()
    return np.array(value.T, dtype=np.float32, order='C', copy=True)


def trim_output(frames, audio, request):
    if request is None:
        return frames, audio
    return frames[OVERLAP_FRAMES:], audio[:, request['audio_latents'] * 800:]


class Prefix:
    """Own one pass's small context; no changes to the sampler or its RNG.

    The pre-hook runs before ScheduleCursor and before offload hooks. The
    existing step callback restores the in-place video buffer after Euler's
    update. Audio is either kept clean or re-noised at each call, and restored
    on return. Only re-noising owns an independent RNG.
    """
    def __init__(self, transformer, data, seed, device, *, video_offset=0, audio_offset=0, made=None):
        import torch
        from diffusers.modular_pipelines.minimax_h3.before_denoise import patchify_video_latents
        self.audio_context = validate_audio_context(data.get('audio_context', AUDIO_CONTEXT_DEFAULT))
        if type(video_offset) is not int or video_offset < 0:
            raise ValueError('Invalid continuation reference row offset')
        self.video_offset = video_offset
        if type(audio_offset) is not int or audio_offset < 0:
            raise ValueError('Invalid continuation reference row offset')
        self.audio_offset = audio_offset
        # (video, audio) rows of the whole part, where references leave during a pass: what is left before them moves then.
        self.made = made
        self.video_only = data.get('video_only', False)
        self.video = data['video'].to(device=device, dtype=torch.float32)
        self.audio = data['audio'].to(device=device, dtype=torch.float32)
        if (self.video.ndim != 5 or self.video.shape[:3] != (1, transformer.config.in_channels, LATENT_FRAMES)
                or self.audio.ndim != 3 or self.audio.shape[:2] != (2, 32)):
            raise ValueError(MISSING)
        self.video_rows = patchify_video_latents(self.video, tuple(transformer.config.patch_size))
        self.audio_rows = self.audio.permute(0, 2, 1).reshape(-1, 32).contiguous()
        if not self.video_only and self.audio_context == 'renoise':
            generator = torch.Generator(device).manual_seed((seed + 1) % (1 << 64))
            self.noise = torch.randn(self.audio_rows.shape, generator=generator, device=device, dtype=torch.float32)
            from diffusers import MiniMaxH3Scheduler
            self.scheduler = MiniMaxH3Scheduler(shift=3.)
        self.current_video = None

    def before(self, model, args, kwargs):
        import torch
        video, audio = kwargs['hidden_states'][0], kwargs['audio_hidden_states'][0]
        count, ticks = self.video_rows.shape[0], self.audio.shape[2]
        if self.made is not None:
            self.video_offset, self.audio_offset = video.shape[0] - self.made[0], audio.shape[0] - self.made[1]
        generated = audio.shape[0] - self.audio_offset
        if video.shape[0] <= self.video_offset + count or not self.video_only and generated // 2 < ticks:
            raise ValueError(MISSING)
        self.current_video = video
        self.restore_video()
        cache = getattr(model, '_freevideo_step_cache', None)
        if cache is not None:
            # The rows this part makes: a step cache judges by them, not by the previous video's, which never move.
            sound = (torch.arange(audio.shape[0], device=audio.device) if self.video_only else
                     torch.cat([torch.arange(ticks, generated // 2, device=audio.device) + self.audio_offset
                                + channel * (generated // 2) for channel in range(2)]))
            cache.made = (torch.arange(self.video_offset + count, video.shape[0], device=video.device), sound)
        audio_rows = torch.cat([torch.arange(ticks, device=audio.device) + self.audio_offset + channel * (generated // 2)
                                for channel in range(2)])
        row_times = kwargs['timestep'][kwargs['timestep_indices']].clone()
        if self.video_only:
            pass  # The new segment owns the entire clean original-audio lane.
        elif self.audio_context == 'clean':
            audio[audio_rows] = self.audio_rows
            row_times[kwargs['audio_indices'][audio_rows]] = CLEAN_T
        else:
            # The first generated row: a voice reference ahead of it stays clean.
            audio_t = row_times[kwargs['audio_indices'][self.audio_offset]]
            # scale_noise uses H3's clean-at-one convention, not a standard DDPM clock.
            audio[audio_rows] = self.scheduler.scale_noise(self.audio_rows, audio_t, self.noise)
        row_times[kwargs['video_indices'][self.video_offset:self.video_offset + count]] = CLEAN_T
        if self.video_only or self.made is not None:
            # Original audio deliberately retains the unused audio clock for
            # the modulation cache, and references that left keep theirs.
            # Preserve that bank when pinning picture rows.
            kwargs['timestep'] = torch.unique(torch.cat((kwargs['timestep'], row_times)), sorted=True)
            kwargs['timestep_indices'] = torch.searchsorted(kwargs['timestep'], row_times)
        else:
            kwargs['timestep'], kwargs['timestep_indices'] = torch.unique(row_times, sorted=True, return_inverse=True)
        return args, kwargs

    def restore_video(self):
        if self.current_video is not None:
            self.current_video[self.video_offset:self.video_offset + self.video_rows.shape[0]] = self.video_rows

    def finish(self, video, audio):
        video[:, :, :LATENT_FRAMES] = self.video
        if not self.video_only:
            audio[:, :, :self.audio.shape[2]] = self.audio
        return video, audio


@contextmanager
def sampling(transformer, data, seed, device, *, video_offset=0, audio_offset=0, made=None):
    if data is None:
        yield None
        return
    # Keep the legacy constructor call identical for existing continuations.
    prefix = Prefix(transformer, data, seed, device, **({'video_offset': video_offset} if video_offset else {}),
                    **({'audio_offset': audio_offset} if audio_offset else {}), **({'made': made} if made else {}))
    handle = transformer.register_forward_pre_hook(prefix.before, with_kwargs=True, prepend=True)
    try:
        yield prefix
    finally:
        handle.remove()
        prefix.current_video = None
