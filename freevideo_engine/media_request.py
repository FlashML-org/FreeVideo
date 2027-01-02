"""Small, Torch-free media/adapter request contract shared by CLI and ComfyUI."""
import hashlib
import json
import math
from pathlib import Path


MAX_REFERENCES = 32  # reference rows one request may hold
MAX_LISTED = 256  # cards a media list may hold, those switched off included
TASKS = ('t2va', 'i2va', 'l2va', 'fl2va', 'ref2va', 'ref2va_audio', 'ref2va_av')


def digest(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def read(path, *, continues=False):
    """continues: the video goes on from another, so its frames are stills at places of their own, never its keyframe layout."""
    if path is None:
        return {}
    path = Path(path).resolve()
    if path.stat().st_size > 1024 * 1024:
        raise ValueError('Media request JSON exceeds 1 MiB')
    value = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(value, dict) or value.get('version') != 1:
        raise ValueError('Expected a version 1 FreeVideo media request')
    if 'early_steps' in value:
        raise ValueError('early_steps is only allowed on video references')
    if set(value) - {'version', 'first', 'last', 'middle', 'references', 'loras', 'conditioning_info'}:
        raise ValueError('Unknown media request fields')
    result = {'version': 1}
    def file_info(name, hashed=digest):
        if not isinstance(name, str) or not name:
            raise ValueError('Expected a media/LoRA file path')
        source = Path(name).expanduser()
        if not source.is_absolute():
            source = path.parent / source
        source = source.resolve(strict=True)
        if not source.is_file() or not source.stat().st_size:
            raise ValueError('Input file is empty or not a file: ' + str(source))
        return {'path': str(source), 'sha256': hashed(source), 'bytes': source.stat().st_size}
    for anchor in ('first', 'last'):
        if value.get(anchor):
            result[anchor] = file_info(value[anchor])
    middle = value.get('middle')
    if middle:
        # Still keyframes, each at an in-clip frame number of its own: that is the only end to how many there can
        # be. The Mac engine has them between a first and a last frame only.
        import sys
        if sys.platform == 'darwin' and not continues and not (value.get('first') and value.get('last')):
            raise ValueError('Middle keyframes need both a first and a last frame')
        if not isinstance(middle, list):
            raise ValueError('Invalid middle')
        rows = []
        for entry in middle:
            if not isinstance(entry, dict) or set(entry) != {'path', 'frame'}:
                raise ValueError('A middle keyframe needs a path and a frame')
            if type(entry['frame']) is not int or entry['frame'] < 1:
                raise ValueError('A middle keyframe frame must be an integer of at least 1')
            rows.append(dict(file_info(entry['path']), frame=entry['frame']))
        rows.sort(key=lambda row: row['frame'])
        if any(a['frame'] == b['frame'] for a, b in zip(rows, rows[1:])):
            raise ValueError('Two middle keyframes cannot share a frame')
        result['middle'] = rows
    for field in ('references', 'loras'):
        entries = value.get(field)
        if entries is None:
            entries = []
        if not isinstance(entries, list):
            raise ValueError('Invalid ' + field)
        if field == 'references' and len(entries) > MAX_REFERENCES:   # LoRAs have no limit of their own
            raise ValueError('At most %d %s per request' % (MAX_REFERENCES, field))
        result[field] = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError('Invalid ' + field + ' entry')
            if field != 'references' and 'early_steps' in entry:
                raise ValueError('early_steps is only allowed on video references')
            allowed = ({'path', 'kind', 'early_steps', 'sound', 'guide', 'voice_only', 'keep_source_audio', 'use', 'range', 'segment', 'start'} if field == 'references'
                       else {'path', 'strength', 'alpha'})
            if set(entry) - allowed:
                raise ValueError('Unknown ' + field + ' fields')
            # A LoRA is read whole once, not at every request that names it: a long list is many GB.
            row = file_info(entry.get('path'), digest if field == 'references' else digest_receipt)
            if field == 'references':
                if entry.get('kind') not in ('image', 'video', 'audio'):
                    raise ValueError('Reference kind must be image, video or audio')
                row['kind'] = entry['kind']
                if 'early_steps' in entry:
                    validate_early_steps(entry)
                    row['early_steps'] = entry['early_steps']
                if 'sound' in entry:
                    validate_sound(entry)
                    if not entry['sound']:
                        row['sound'] = False
                if 'guide' in entry:
                    validate_guide(entry)
                    # A false marker is not stored, so requests without a guide
                    # keep exactly the same rows and cache key as before.
                    if entry['guide']:
                        row['guide'] = True
                if 'voice_only' in entry:
                    validate_voice_only(entry)
                    if entry['voice_only']:
                        row['voice_only'] = True
                if 'keep_source_audio' in entry:
                    validate_keep_source_audio(entry, row['path'])
                    if entry['keep_source_audio']:
                        row['keep_source_audio'] = True
                from .original_audio import fields
                row.update(fields(entry))
                if 'start' in entry:
                    validate_start(entry)
                    # 0 is the beginning, as before this field existed: not stored, same rows and cache key.
                    if round(float(entry['start']), 3):
                        row['start'] = round(float(entry['start']), 3)
            else:
                if Path(row['path']).suffix.lower() != '.safetensors':
                    raise ValueError('LoRA requires safetensors; pickle adapters are not loaded')
                for name, default in (('strength', 1.), ('alpha', None)):
                    number = entry.get(name, default)
                    if (number is None and name == 'strength') or (number is not None and
                            (isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(number))):
                        raise ValueError('LoRA ' + name + ' must be finite')
                    row[name] = number
            result[field].append(row)
    from .original_audio import original
    original(result)
    if result['references'] and any(result.get(k) for k in ('first', 'last')) or continues and any(
            result.get(k) for k in ('first', 'last', 'middle')) or lone_middle(result):
        keyframes_as_guides(result)
    guides = [row for row in result['references'] if row.get('guide') and row['kind'] == 'video']
    if len(guides) > 1:
        raise ValueError('At most one guide clip per request')
    # The packed layout needs the guide after the other references.
    result['references'].sort(key=lambda row: bool(row.get('guide')))
    if value.get('conditioning_info') is not None:
        info = value['conditioning_info']
        if not isinstance(info, dict) or info.get('task') not in TASKS:
            raise ValueError('Invalid preencoded conditioning information')
        result['conditioning_info'] = info
    return result


def lone_middle(media):
    """Whether middle frames come without a first or a last one, which the keyframe layout puts them between."""
    return bool(media.get('middle')) and not (media.get('first') and media.get('last'))


def keyframes_as_guides(result):
    """First, last and middle frames next to references, and middle ones without both ends, become still guides at their frame.

    A reference request has no keyframe anchors; like the native AddGuide node, each keyframe is
    packed as a one-frame guide on the generated clip's own time origin, after the references.
    The last frame's index depends on the length, so it is resolved when the media are encoded.
    The Mac engine has no guide layout and keeps refusing the mix.
    """
    import sys
    if sys.platform == 'darwin':
        raise ValueError('Reference and first/last keyframe layouts cannot be mixed in one request on this Mac; '
                         'keep one of the two')
    rows = [('first', result.pop('first', None), 0)] + \
        [('middle', row, row['frame']) for row in result.pop('middle', [])] + [('last', result.pop('last', None), LAST)]
    for keyframe, row, index in rows:
        if row:
            info = {k: v for k, v in row.items() if k != 'frame'}
            result['references'].append(dict(info, kind='image', guide=True, guide_index=index, keyframe=keyframe))


# The guide index of a last frame next to references, resolved to frames - 1 once the length is known.
LAST = 'last'


def guide_index(row, frames):
    """The frame a still guide sits on."""
    return frames - 1 if row.get('guide_index') == LAST else row.get('guide_index', 0)


def validate_middle(media, frames):
    """Each middle keyframe sits strictly between the first frame (0) and the last (frames - 1)."""
    middle = media.get('middle', []) + [dict(row, frame=row['guide_index']) for row in media.get('references', [])
                                        if row.get('keyframe') == 'middle']
    for row in middle:
        if not 1 <= row['frame'] <= frames - 2:
            raise ValueError('Middle keyframe frame %d is outside the %d-frame video; use 1 to %d'
                             % (row['frame'], frames, frames - 2))


def task_for(media):
    if media.get('conditioning_info'):
        return media['conditioning_info']['task']
    if any(row.get('early_steps') != 0 for row in media.get('references', [])) or lone_middle(media):
        return 'ref2va'
    if media.get('first') and media.get('last'):
        return 'fl2va'
    return 'i2va' if media.get('first') else 'l2va' if media.get('last') else 't2va'


def validate_early_steps(row):
    if row.get('kind') != 'video':
        raise ValueError('early_steps is only allowed on video references')
    if type(row['early_steps']) is not int or row['early_steps'] < 0:
        raise ValueError('Video reference early_steps must be an integer >= 0')


def validate_sound(row):
    if row.get('kind') != 'video':
        raise ValueError('sound is only allowed on video references')
    if type(row['sound']) is not bool:
        raise ValueError('Video reference sound must be true or false')


def validate_guide(row):
    """A guide is a video reference that shares the generated clip's time origin.

    It is encoded like a silent video reference, so it cannot carry its own
    audio or a delayed start.
    """
    if row.get('kind') != 'video':
        raise ValueError('guide is only allowed on video references')
    if type(row['guide']) is not bool:
        raise ValueError('Video reference guide must be true or false')
    if row['guide'] and 'early_steps' in row:
        raise ValueError('A guide clip cannot use early_steps')


def validate_voice_only(row):
    """A voice-only video supplies only its sound track, read as an audio reference; its picture is not encoded."""
    if row.get('kind') != 'video':
        raise ValueError('voice_only is only allowed on video references')
    if type(row['voice_only']) is not bool:
        raise ValueError('Video reference voice_only must be true or false')
    if row['voice_only'] and (row.get('guide') or row.get('sound') is False or 'early_steps' in row):
        raise ValueError('A voice-only clip cannot be a guide, silent or use early_steps')


def validate_keep_source_audio(row, path):
    """Keeping the guide's sound needs a guide clip that has an audio stream."""
    if type(row['keep_source_audio']) is not bool:
        raise ValueError('keep_source_audio must be true or false')
    if not row['keep_source_audio']:
        return
    if row.get('guide') is not True:
        raise ValueError('keep_source_audio is only allowed on a guide clip')
    from .guide_audio import has_audio
    if not has_audio(path):
        raise ValueError('keep_source_audio needs a guide clip with an audio stream')


def validate_start(row):
    """The second of a video or audio reference its used stretch begins at."""
    value = row['start']
    if row.get('kind') not in ('video', 'audio'):
        raise ValueError('start is only allowed on video and audio references')
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1e9:
        raise ValueError('Reference start must be a number of seconds, 0 or more')
    if row.get('use') == 'original':
        raise ValueError('Audio used as the soundtrack takes its part from range, not start')


def reference_stages(media):
    """Active references at each boundary; zero-step inputs never reach an encoder."""
    refs = media.get('references', [])
    for row in refs:
        if 'early_steps' in row:
            validate_early_steps(row)
    boundaries = sorted({0} | {row['early_steps'] for row in refs if 'early_steps' in row})
    return [(step, dict(media, references=[row for row in refs
             if 'early_steps' not in row or step < row['early_steps']])) for step in boundaries]


def cache_key(prompt, media, canvas, first_pass=None, second=None):
    if second is not None:      # both prompts are encoded into one file (generate: region['state']['was'])
        return 'two prompts:' + json.dumps([cache_key(prompt, media, canvas, first_pass), second], ensure_ascii=False)
    # LoRA affects the denoiser, not the encoder. Paths do not identify content.
    if not any(media.get(k) for k in ('first', 'last', 'references')):
        return prompt
    identity = {'version': 1, 'prompt': prompt, 'task': task_for(media),
                'width': canvas['width'], 'height': canvas['height'], 'frames': canvas['frames']}
    if first_pass and (media.get('first') or media.get('last')):
        identity['first_pass'] = first_pass   # keyframes are encoded for that size as well (keyframes.first_pass_size)
    for key in ('first', 'last', 'middle', 'references'):
        value = media.get(key)
        if value:
            identity[key] = [{k: v for k, v in row.items() if k not in ('path', 'keep_source_audio')}
                             for row in value] if isinstance(value, list) else value['sha256']
            if key == 'references':
                from .original_audio import identity as audio_identity
                from .editor_frames import shown_mark
                from .footage import sound_late
                for row, source in zip(identity[key], value):
                    if row.get('original_audio'):
                        row['original_audio'] = audio_identity(row['original_audio'])
                    if row.get('kind') == 'video' and not row.get('voice_only') and source.get('path'):
                        # Its pictures were once read a little darker than they are (video_colour.rgb): what was encoded
                        # of those is not used with these.
                        row['read'] = 'rounded'
                        # Such a video was once encoded as it is saved, lying on its side: that encoding is not used again.
                        shown = shown_mark(source['path'])
                        if shown:
                            row['shown'] = shown
                        # The same for sound that does not begin with the picture, once put at its beginning.
                        late = sound_late(source['path']) if row.get('sound') is not False and not row.get('guide') else 0
                        if late:
                            row['sound_late'] = round(late, 3)
    return 'multimodal:' + json.dumps(identity, sort_keys=True, ensure_ascii=False)


def digest_receipt(path):
    from .hash_receipt import digest as receipted
    return receipted(path)


def _receipted_adapter(path, row):
    """The fastest mode's adapter, as fast_pack received it (its exact receipt): not hashed again."""
    try:
        from . import fast_pack
        return bool(fast_pack.verified(path, row['sha256']))
    except Exception:
        return False


def verify_files(media):
    rows = [media[k] for k in ('first', 'last') if media.get(k)]
    rows += media.get('middle', [])
    rows += media.get('references', []) + media.get('loras', [])
    loras = {id(row) for row in media.get('loras', [])}
    for row in rows:
        path = Path(row['path'])
        if path.stat().st_size != row['bytes']:
            raise ValueError('Input changed after inspection: ' + str(path))
        # A LoRA is the same file request after request: its SHA-256 is worked out once (hash_receipt), and the fastest
        # mode's adapter is the file fast_pack already verified. Pictures and clips are small and new each time.
        if id(row) in loras and (_receipted_adapter(path, row) or digest_receipt(path) == row['sha256']):
            continue
        if id(row) not in loras and digest(path) == row['sha256']:
            continue
        raise ValueError('Input changed after inspection: ' + str(path))
