"""Native Comfy sockets -> retained local files, without model duplication."""
import logging
from pathlib import Path
from .comfy_assets import REFERENCE_INPUTS
from .media_request import MAX_REFERENCES, validate_early_steps


def _image(value, path):
    import torch
    from PIL import Image
    if not isinstance(value, torch.Tensor) or value.ndim != 4 or value.shape[0] != 1 or value.shape[-1] not in (3, 4):
        raise ValueError('Connect one RGB IMAGE per keyframe/reference; select a frame from a batch first')
    if not bool(torch.isfinite(value).all()):
        raise ValueError('Input image contains nonfinite pixels')
    image = (value[0, ..., :3].detach().to('cpu').clamp(0, 1) * 255).round().to(torch.uint8).numpy()
    Image.fromarray(image).save(path, format='PNG')


def _audio(value, path):
    import av
    import numpy as np
    import torch
    from fractions import Fraction
    if not isinstance(value, dict):
        raise ValueError('Expected a finite mono/stereo Comfy AUDIO input')
    waveform, rate = value.get('waveform'), value.get('sample_rate')
    if (not isinstance(waveform, torch.Tensor) or waveform.ndim != 3 or waveform.shape[0] != 1
            or not waveform.is_floating_point() or waveform.shape[-1] == 0
            or waveform.shape[1] not in (1, 2) or type(rate) is not int or not 8000 <= rate <= 192000
            or not bool(torch.isfinite(waveform).all())):
        raise ValueError('Expected a finite mono/stereo Comfy AUDIO input')
    samples = waveform[0].detach().float().cpu().contiguous().numpy()
    layout = 'mono' if len(samples) == 1 else 'stereo'
    with av.open(str(path), 'w', format='wav') as container:
        stream = container.add_stream('pcm_f32le', rate=rate)
        stream.layout = layout
        for offset in range(0, samples.shape[1], 65536):
            # WAV packed float preserves the input's float32 values.
            packed = np.ascontiguousarray(samples[:, offset:offset + 65536].T.reshape(1, -1))
            frame = av.AudioFrame.from_ndarray(packed, format='flt', layout=layout)
            frame.sample_rate, frame.pts, frame.time_base = rate, offset, Fraction(1, rate)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)


def continued(exported, notes=None, voice=False):
    """What a continued part keeps of exported inputs: its pictures, on NVIDIA its reference videos too, and the LoRAs.

    It starts from the footage, so a first frame image becomes one more picture after the reference
    pictures, and on the Mac the last one too; on NVIDIA a last and middle frames keep their place in the part; pre-encoded conditioning, other clips and sound are left out, except a sound used
    as is, which every part plays its own range of. Frame images only take the room the reference
    limit leaves: one that does not fit is left out. notes gets a line for each thing used or left
    out; voice says the opening voice was asked for, which also needs room. A part asked for a voice keeps
    the one reference sound it still carries: the voice it speaks with (chain_runner.voice_part)."""
    media = (exported or {}).get('media') or {}
    kept = {key: value for key, value in media.items()
            if key not in ('first', 'last', 'middle', 'references', 'conditioning_info')}
    from .continuation import references_supported
    original = [row for row in media.get('references', []) if row.get('kind') == 'audio' and row.get('use') == 'original']
    videos = references_supported()
    sounds = [row for row in media.get('references', []) if row.get('kind') == 'audio' and row not in original]
    # The voice of a part goes last; other sounds stay where they are. Beside a sound used as is none is heard.
    one = voice and len(sounds) == 1
    pictures = [row for row in media.get('references', []) if row.get('kind') == 'image'
                or videos and (row.get('kind') == 'video' and not (original and row.get('voice_only'))
                                                        or not original and not one and row in sounds)]
    keyframes = [name for name in ('first', 'last') if media.get(name)]
    room = max(0, MAX_REFERENCES - len(pictures) - len(original))
    keyframes, left = keyframes[:room], keyframes[room:]
    placed = {}
    if videos:
        if 'last' in keyframes:
            keyframes.remove('last')
            placed['last'] = media['last']
        middle = (media.get('middle') or [])[:max(0, room - len(keyframes) - len(placed))]
        if middle:
            placed['middle'] = middle
        kept.update(placed)
    taken = len(placed.get('middle', ())) + ('last' in placed)
    # After the last picture, so the pictures and the videos both keep their numbers.
    place = 1 + max((index for index, row in enumerate(pictures) if row['kind'] == 'image'), default=-1)
    candidates = [_plain(row) for row in pictures]
    candidates[place:place] = [{'kind': 'image', 'path': media[name]} for name in keyframes]
    spoken = [_plain(row) for row in sounds] if one and not original and len(candidates) + taken < MAX_REFERENCES else []
    if candidates or original or spoken:
        kept['references'] = candidates + original + spoken
    lines = [continued_note(keyframes)]
    if left:
        lines.append('The limit is %d references, so the %s frame%s not used.' % (
            MAX_REFERENCES, ' and '.join(left), 's are' if len(left) > 1 else ' is'))
    if len(placed.get('middle', ())) < len(media.get('middle') or []) and videos:
        lines.append('The limit is %d references, so not all middle frames are used.' % MAX_REFERENCES)
    if voice and not original and len(candidates) + taken >= MAX_REFERENCES:
        lines.append('The limit is %d references, so Voice reference is not used.' % MAX_REFERENCES)
    if media.get('middle') and not videos:
        lines.append('A continued part does not use middle frames.')
    if videos and original and any(row in sounds or row.get('voice_only') for row in media.get('references', [])):
        from .continued_voice import BESIDE
        lines.append(BESIDE)
    if not videos and any(row not in pictures and row not in original and not (spoken and row in sounds)
                          for row in media.get('references', [])) \
            or media.get('conditioning_info') \
            or (exported or {}).get('conditioning'):
        lines.append('A continued part does not use pre-encoded inputs.' if videos else
                     'A continued part uses picture references%s only. %s and pre-encoded inputs are skipped.' % (
                         (' and one voice', 'Other video, audio') if spoken else ('', 'Video, audio')))
    for line in filter(None, lines):
        logging.info('[FreeVideo] %s', line)
        if notes is not None:
            notes.append(line)
    return {'media': kept} if len(kept) > 1 else {}


def _plain(row):
    """A reference row without the panel's character or scene mark, which the engine's request does not carry."""
    return {key: value for key, value in row.items() if key not in ('cast', 'scene', 'prop')}


def continued_note(keyframes):
    """One line for a continued part whose keyframes became pictures."""
    if not keyframes:
        return None
    return 'Continuing the previous video. The %s frame%s used as %s.' % (
        ' and '.join(keyframes), 's are' if len(keyframes) > 1 else ' is',
        'references' if len(keyframes) > 1 else 'a reference')


def _middle(rows, canvas, *, has_first, has_last, continuing=False):
    """The panel's middle frames at seconds, as the engine's request names them: at a frame number. `continuing`: counted from
    the first new frame of a part that goes on from a video. Only a Mac needs a first and a last frame beside them."""
    from .continuation import OVERLAP_FRAMES, references_supported
    free = references_supported()
    continuing = continuing and free
    if not (has_first and has_last) and not free:
        raise ValueError('Middle frames need both a first frame and a last frame')
    fps, frames = canvas.get('fps', 24), canvas['frames'] - (OVERLAP_FRAMES if continuing else 0)
    result = [{'path': row['path'], 'frame': round(row['seconds'] * fps)} for row in rows]
    for row, source in zip(result, rows):
        if not 1 <= row['frame'] <= frames - 2:
            raise ValueError('A middle frame at %g s is outside the video; use %.2f to %.2f seconds'
                             % (source['seconds'], 1 / fps, (frames - 2) / fps))
    return result


def export(run, canvas, *, first=None, last=None, references=None, loras=None, conditioning=None, assets=None,
           continuing=False):
    """continuing: the request continues a video, so keyframes and references may be mixed (see continued)."""
    media = {'version': 1}
    if assets:
        if conditioning is not None or first is not None or last is not None or references:
            raise ValueError('Use the Media panel or direct media/conditioning sockets; disable duplicate inputs')
        connected = assets.get('_connected', {})
        media.update({key: value for key, value in assets.items() if key not in ('_connected', '_audio_use')})
        first, last = connected.get('first'), connected.get('last')
        references = []
        for name in REFERENCE_INPUTS:
            value = connected.get(name)
            if value is None:
                continue
            shape = getattr(value, 'shape', ())
            frames = (value[index:index + 1] for index in range(shape[0])) if len(shape) == 4 and shape[0] > 1 else [value]
            references.extend({'kind': 'image', 'value': frame} for frame in frames)
        if connected.get('reference_audio') is not None:
            references.append({'kind': 'audio', 'value': connected['reference_audio']})
        if assets.get('_audio_use') == 'original':
            next(row for row in references if row['kind'] == 'audio')['use'] = 'original'
    if conditioning is not None and (first is not None or last is not None or references):
        raise ValueError('Preencoded conditioning already includes media; do not connect a second set')
    if media.get('middle'):
        media['middle'] = _middle(media['middle'], canvas, has_first=first is not None or 'first' in media,
                                  has_last=last is not None or 'last' in media, continuing=continuing)
    # Keyframes next to references become still guides when the request is read (media_request.keyframes_as_guides).
    result = {}
    run = Path(run)
    for anchor, value in (('first', first), ('last', last)):
        if value is not None:
            path = run / (anchor + '.png')
            _image(value, path)
            media[anchor] = str(path)
    if references:
        media['references'] = list(media.get('references', []))
        for index, reference in enumerate(references):
            kind, value = reference['kind'], reference['value']
            if 'early_steps' in reference:
                validate_early_steps(reference)
            path = run / ('reference-%02d' % index)
            if kind == 'image':
                path = path.with_suffix('.png')
                _image(value, path)
            elif kind == 'video':
                # A clip longer than the generated video is shortened, and reported, by media encoding.
                path = path.with_suffix('.mp4')
                # Native save_to honors crops/trims and remuxes compatible file
                # inputs without expanding all frames into host float tensors.
                value.save_to(str(path))
            elif kind == 'audio':
                path = path.with_suffix('.wav')
                _audio(value, path)
            else:
                raise ValueError('Unknown reference type')
            from .original_audio import fields
            row = {'kind': kind, 'path': str(path), **fields(reference)}
            if 'early_steps' in reference:
                row['early_steps'] = reference['early_steps']
            media['references'].append(row)
    if loras:
        media['loras'] = [dict(row) for row in loras]
    if conditioning is not None:
        import torch
        from .media_conditioning import from_comfy
        value, info = from_comfy(conditioning, canvas['width'], canvas['height'], canvas['frames'])
        path = run / 'input-conditioning.pt'
        torch.save(value, path)
        media['conditioning_info'] = info
        result['conditioning'] = str(path)
    if not continuing and media.get('references'):
        media['references'] = [_plain(row) for row in media['references']]
    if len(media) > 1:
        from .original_audio import original
        original(media)
        result['media'] = media
    return result
