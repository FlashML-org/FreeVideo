"""File-backed ComfyUI media bundles; no tensor or model imports."""
import json
import math
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
from . import launcher_bridge
from .comfy_continuation import optional_text
from .monitoring import power_limited, thermal_slowdown, shared_gpu_note, worker_gpu
from .paths import data_root
from .support_report import encoder_sizes, virtual_memory_short


def saved_video(output, output_directory):
    """Name the saved file for ComfyUI's preview/history; the file is never copied or rewritten."""
    output = Path(output).resolve()
    relative = output.relative_to(Path(output_directory).resolve())
    if not output.is_file():
        raise FileNotFoundError(output)
    # ComfyUI adds executed outputs to its assets itself, and only while the user has assets on;
    # FreeVideo never writes to the asset database, so an off switch stays off.
    return dict(filename=relative.name, subfolder=relative.parent.as_posix(), type='output')


EXTENSIONS = {
    'image': {'.png', '.jpg', '.jpeg', '.webp', '.bmp', '.tif', '.tiff'},
    'video': {'.mp4', '.mov', '.webm', '.mkv', '.m4v'},
    'audio': {'.wav', '.mp3', '.flac', '.ogg', '.m4a', '.aac', '.opus'},
}
ROLES = ('first', 'last', 'middle', 'reference')  # what a media row may be used as (resolve_assets)
REFERENCE_INPUTS = ('reference', *(f'reference_{i}' for i in range(2, 9)))


def listed_lora(name, names):
    """The file of the LoRA list that `name` means, None when it is not there. ComfyUI on Windows lists a file in a
    subfolder as people\\face.safetensors and FreeVideo as people/face.safetensors: a request saved with one still finds
    the file by the other."""
    if name in names:
        return name
    same = name.replace('\\', '/')
    return next((row for row in names if row.replace('\\', '/') == same), None)


def resolve_loras(serialized, names, resolve, previous=None):
    """Resolve a UI stack through Comfy's registered libraries, never raw paths."""
    serialized = optional_text(serialized, '[]')
    if not isinstance(serialized, str) or len(serialized) > 128 * 1024:
        raise ValueError('Invalid LoRA selection')
    rows = json.loads(serialized)
    result = list(previous or [])
    if not isinstance(rows, list):
        raise ValueError('Invalid LoRA selection')
    available = set(names)
    for row in rows:
        if not isinstance(row, dict) or set(row) - {'name', 'strength', 'enabled'}:
            raise ValueError('Invalid LoRA item')
        if type(row.get('enabled', True)) is not bool:
            raise ValueError('LoRA enabled must be a boolean')
        if not row.get('enabled', True):
            continue
        name, strength = row.get('name'), row.get('strength', 1.)
        if (isinstance(strength, bool) or not isinstance(strength, (int, float))
                or not math.isfinite(strength) or not -100 <= strength <= 100):
            raise ValueError('LoRA strength must be a finite number between -100 and 100')
        if not isinstance(name, str) or not name:
            raise ValueError('Select an available safetensors LoRA from your ComfyUI model folders')
        shown = ''.join(c for c in name if c.isprintable())[:200]
        if not name.lower().endswith('.safetensors'):
            raise ValueError(f'The LoRA "{shown}" is not a .safetensors file')
        found = listed_lora(name, available)
        if found is None:
            raise ValueError(f'The LoRA "{shown}" is not in your ComfyUI loras folders')
        if strength != 0:
            result.append({'path': str(Path(resolve(found)).resolve()), 'strength': strength})
    return result


def media_kind(filename):
    suffix = Path(filename).suffix.lower()
    for kind, extensions in EXTENSIONS.items():
        if suffix in extensions:
            return kind
    raise ValueError('Choose a supported image, video or audio file')


def media_kind_of(path):
    """The kind of an existing file: the extension, except that a video container without a picture
    stream but with sound (an audio-only mp4) is audio. An unreadable file keeps its extension's kind."""
    kind = media_kind(Path(path).name)
    if kind != 'video':
        return kind
    try:
        import av
        import av.stream
        attached = getattr(getattr(av.stream, 'Disposition', None), 'attached_pic', 0)
        with av.open(str(path)) as container:
            if (container.streams.audio
                    and all(attached and stream.disposition & attached for stream in container.streams.video)):
                return 'audio'
    except Exception:
        pass
    return kind


def resolve_assets(serialized, input_directory, sound_asked=False):
    """`sound_asked`: a reference video whose own sound was asked for keeps that; a model that always uses it (H3) is not told."""
    serialized = optional_text(serialized, '[]')
    if not isinstance(serialized, str) or len(serialized) > 128 * 1024:
        raise ValueError('Invalid media selection')
    rows = json.loads(serialized)
    from .media_request import MAX_LISTED, MAX_REFERENCES
    if not isinstance(rows, list) or len(rows) > MAX_LISTED:
        raise ValueError('Use at most %d media items, those switched off included' % MAX_LISTED)
    # A card that is switched off takes no part in the request, so it does not count; neither does a first, last or middle frame.
    if sum(not isinstance(row, dict) or row.get('enabled', True) is not False and row.get('role') not in ('first', 'last', 'middle')
           for row in rows) > MAX_REFERENCES:
        raise ValueError('Use at most %d media items' % MAX_REFERENCES)
    root = Path(input_directory).resolve()
    result = {}
    for row in rows:
        # What a person called a reference (app/src/studio/media/refName.ts) is for the page alone: a workflow saved with one still runs.
        if isinstance(row, dict) and isinstance(row.get('label'), str):
            row = {name: value for name, value in row.items() if name != 'label'}
        if not isinstance(row, dict) or set(row) - {'file', 'role', 'enabled', 'cast', 'early_steps', 'sound', 'guide', 'voice_only', 'keep_source_audio', 'depth', 'lines',
                                                    'use', 'range', 'segment', 'seconds', 'start'}:
            raise ValueError('Invalid media item')
        if 'seconds' in row and (row.get('role') != 'middle' or type(row['seconds']) not in (int, float)
                                 or not math.isfinite(row['seconds']) or row['seconds'] <= 0):
            raise ValueError('seconds is a positive time on a middle frame')
        # Depth only and lines only: what of a reference video the model follows (one of them at most).
        for key in ('depth', 'lines'):
            if key in row:
                if type(row[key]) is not bool:
                    raise ValueError('Media %s must be a boolean' % key)
                if (row.get('role') != 'reference' or not isinstance(row.get('file'), str)
                        or media_kind(row['file']) != 'video'):
                    raise ValueError('%s is only allowed on video references' % key)
        if row.get('depth') is True and row.get('lines') is True:
            raise ValueError('Choose depth only or lines only, not both')
        # The character an @ mention added the row for; a continued part keeps one picture per character.
        if 'cast' in row and (set(row['cast'] if isinstance(row['cast'], dict) else ('?',)) not in ({'id'}, {'id', 'setting'}, {'id', 'prop'})
                              or not isinstance(row['cast']['id'], str) or not 0 < len(row['cast']['id']) <= 128
                              or row['cast'].get('setting', True) is not True or row['cast'].get('prop', True) is not True):
            raise ValueError('Invalid media item')
        if type(row.get('enabled', True)) is not bool:
            raise ValueError('Media enabled must be a boolean')
        if not row.get('enabled', True):
            continue
        name, role = row.get('file'), row.get('role')
        if (not isinstance(name, str) or not name or '\x00' in name or '\\' in name
                or PurePosixPath(name).is_absolute() or PureWindowsPath(name).drive
                or '..' in PurePosixPath(name).parts or ':' in name):
            raise ValueError('Media must be a relative file inside the input folder')
        path = (root / name).resolve()
        try:
            path.relative_to(root)
        except ValueError:
            raise ValueError('Media link points outside the input folder') from None
        if not path.is_file():
            raise ValueError('Upload or select the missing media file: ' + name)
        kind = media_kind_of(path)
        from .original_audio import fields
        audio_fields = fields(dict(row, kind=kind))
        if role in ('first', 'last'):
            if kind != 'image':
                raise ValueError('First and last frames must be images')
            if role in result:
                raise ValueError('Select only one ' + role + ' frame')
            result[role] = str(path)
        elif role == 'reference':
            reference = {'kind': kind, 'path': str(path), **audio_fields}
            if row.get('depth') is True:
                reference.update(depth=True, early_steps=3)
            elif row.get('lines') is True:
                reference.update(lines=True, early_steps=3)
            if cast_id(row) is not None:
                reference['cast'] = cast_id(row)   # dropped before the engine request (comfy_media._plain)
                if is_setting(row):
                    reference['scene'] = True
                if is_prop(row):
                    reference['prop'] = True
            if 'early_steps' in row:
                from .media_request import validate_early_steps
                validate_early_steps(dict(row, kind=kind))
                reference['early_steps'] = row['early_steps']
            if 'sound' in row:
                from .media_request import validate_sound
                validate_sound(dict(row, kind=kind))
                if not row['sound'] or sound_asked:
                    reference['sound'] = row['sound']
            if 'guide' in row:
                from .media_request import validate_guide
                validate_guide(dict(row, kind=kind))
                if row['guide']:
                    reference['guide'] = True
            if 'voice_only' in row:
                from .media_request import validate_voice_only
                validate_voice_only(dict(row, kind=kind))
                if row['voice_only']:
                    reference['voice_only'] = True
            if 'keep_source_audio' in row:
                from .media_request import validate_keep_source_audio
                validate_keep_source_audio(dict(row, kind=kind), path)
                if row['keep_source_audio']:
                    reference['keep_source_audio'] = True
            if 'start' in row:
                from .media_request import validate_start
                validate_start(dict(row, kind=kind))
                if row['start']:
                    reference['start'] = row['start']
            result.setdefault('references', []).append(reference)
        elif role == 'middle':
            if kind != 'image':
                raise ValueError('Middle frames must be images')
            if 'seconds' not in row:
                raise ValueError('Set the time of each middle frame in seconds')
            result.setdefault('middle', []).append({'path': str(path), 'seconds': row['seconds']})
        else:
            raise ValueError('Media role must be first, last, middle or reference')
    from .original_audio import original
    original(result)
    # Mixing keyframes and references is checked when the video is made (comfy_media.export):
    # a part that continues a video uses its keyframes as pictures.
    return result


def continued_assets(serialized, voice=False, sounds=()):
    """The panel rows a continued part uses: every enabled image reference in panel order, on NVIDIA the reference videos too
    and the last and middle frames that fall in it (part_assets).

    Its other frames and sounds stay in the panel for parts that start fresh, but never reach a continued part's checks.
    The exceptions are a sound used as is, of which every part plays its own range (original_audio_chain.block_prompt),
    and with voice the reference sound; or `sounds`, the rows of those the part is given: one alone goes last."""
    try:
        rows = json.loads(serialized)
    except (TypeError, ValueError):
        return '[]'
    from .continuation import references_supported
    videos = references_supported()
    pictures, original = [], []
    for row in rows if isinstance(rows, list) else ():
        if videos and isinstance(row, dict) and row.get('enabled', True) is True and row.get('role') in ('last', 'middle'):
            pictures.append(row)
        if (isinstance(row, dict) and row.get('enabled', True) is True and row.get('role') == 'reference'
                and isinstance(row.get('file'), str)):
            if row.get('use') == 'original':
                original.append(dict(file=row['file'], role='reference', use='original'))
                continue
            try:
                kind = media_kind(row['file'])
            except ValueError:
                kind = None
            if kind == 'image':
                pictures.append(_kept_row(row))
            elif kind == 'video' and videos and not row.get('voice_only') or len(sounds) > 1 and row in sounds:
                pictures.append(row)   # with its own switches: which stretch, its sound, how many steps
    return json.dumps(pictures + original + ([row for row in sounds if not row.get('socket')] if len(sounds) == 1
                                             else voices(serialized) if voice else []))


def _plays_along(row, begin, seconds):
    """A reference clip the video follows moment by moment, for the part that shows `seconds` from `begin` on: that stretch
    of it, or None when the clip has no more left for the whole part (a shorter one would be read from too early)."""
    import av
    from . import host
    from .continuation import OVERLAP_FRAMES
    from .media_encoding import clip_seconds
    if not row.get('guide'):    # of a guide clip the engine reads those itself (continuation.place_guides)
        # The part is made from the last pictures of the one before it on, which the clip shows as well.
        begin, seconds = begin - OVERLAP_FRAMES / 24, seconds + OVERLAP_FRAMES / 24
    start = (row.get('start') or 0) + begin
    try:
        with av.open(str(Path(host.folders().get_input_directory()) / row['file'])) as clip:
            length = clip_seconds(clip, clip.streams.video[0])
    except (ImportError, OSError, IndexError):
        return None
    return dict(row, start=round(start, 3)) if length is not None and length - start > seconds - .25 else None


def part_assets(serialized, begin, seconds, *, final=True, hidden=0):
    """The panel rows of the part of a video that shows `seconds` from `begin` on: a clip turned into depth or lines, or followed
    frame for frame, plays on from part to part, a middle frame is in the part that shows its time and the last frame in the
    `final` one; every other row is the same in all of them. `hidden`: the frames at the end of the final part that the joined
    video leaves out."""
    try:
        rows = json.loads(serialized)
    except (TypeError, ValueError):
        return serialized

    shown = seconds - hidden / 24

    def of_part(row):
        if not isinstance(row, dict):
            return row
        if row.get('role') == 'last':
            if final and hidden and row.get('enabled', True) is True:
                # The end of the video is before the end of the part: a still on the last frame that is shown.
                return dict(row, role='middle', seconds=round(shown - 1 / 24, 3))
            return row if final else None
        if row.get('role') == 'middle' and type(row.get('seconds')) in (int, float):
            at = row['seconds'] - begin
            if not 0 <= at < seconds:
                return None if at < 0 or not final else row     # past the end of the video: the request's own check says so
            # Not on the very first or last frame of a part: the one is held by the video before it, the other by a last frame.
            return dict(row, seconds=round(min(max(at, 1 / 24), shown - 2 / 24), 3)) if begin or not final else row
        return _plays_along(row, begin, seconds) if begin and any(row.get(key) for key in ('depth', 'lines', 'guide')) else row
    if not isinstance(rows, list):
        return serialized
    parts = [(row, of_part(row)) for row in rows]
    if begin or not final:
        parts = _frames_apart(parts, round(shown * 24) - 2)
    kept = [row for _, row in parts if row is not None]
    return serialized if kept == rows else json.dumps(kept)


def _frames_apart(parts, last):
    """Middle frames moved off the ends of a part may meet there: each keeps a frame of its own, in the order of their times,
    from 1 to `last`. `parts`: (row of the whole video, row of this part or None)."""
    frames = {index: round(row['seconds'] * 24) for index, (whole, row) in enumerate(parts) if isinstance(row, dict) and row is not whole
              and whole.get('role') == 'middle' and row.get('enabled', True) is True and type(row.get('seconds')) in (int, float)}
    order, placed = sorted(frames, key=lambda index: parts[index][0]['seconds']), dict(frames)
    for before, index in zip(order, order[1:]):
        placed[index] = max(placed[index], placed[before] + 1)
    for index, limit in zip(reversed(order), range(last, 0, -1)):
        placed[index] = min(placed[index], limit)
    return [(whole, dict(row, seconds=round(placed[index] / 24, 3))) if index in frames and placed[index] != frames[index]
            else (whole, row) for index, (whole, row) in enumerate(parts)]


def references_in_use(serialized):
    """The panel's enabled reference rows, in the order sent."""
    try:
        rows = json.loads(serialized)
    except (TypeError, ValueError):
        return []
    return [row for row in rows if isinstance(row, dict) and row.get('enabled', True) is True and row.get('role') == 'reference'
            and isinstance(row.get('file'), str)] if isinstance(rows, list) else []


def voices(serialized):
    """The panel's enabled sound references, apart from a sound used as is."""
    try:
        rows = json.loads(serialized)
    except (TypeError, ValueError):
        return []
    found = []
    for row in rows if isinstance(rows, list) else ():
        if (isinstance(row, dict) and row.get('enabled', True) is True and row.get('role') == 'reference'
                and isinstance(row.get('file'), str) and row.get('use') != 'original'):
            try:
                if media_kind(row['file']) == 'audio':
                    found.append(row)
            except ValueError:
                pass
    return found


def without_voices(serialized):
    """The panel without its sound references, for a part that speaks no line; the same text when it has none."""
    sounds = voices(serialized)
    return json.dumps([row for row in json.loads(serialized) if row not in sounds]) if sounds else serialized


def cast_id(row):
    """The character a panel row belongs to (the media list marks rows added by an @ mention), else None."""
    cast = row.get('cast') if isinstance(row, dict) else None
    value = cast.get('id') if isinstance(cast, dict) else None
    return value if isinstance(value, (str, int)) and not isinstance(value, bool) else None


def is_setting(row):
    """Whether a panel row carries the picture of a setting card (an @ mention of a scene)."""
    cast = row.get('cast') if isinstance(row, dict) else None
    return cast_id(row) is not None and cast.get('setting') is True


def is_prop(row):
    """Whether a panel row carries the picture of a prop card (an @ mention of a prop)."""
    cast = row.get('cast') if isinstance(row, dict) else None
    return cast_id(row) is not None and cast.get('prop') is True


def _kept_row(row):
    kept = dict(file=row['file'], role='reference')
    if cast_id(row) is not None:
        kept['cast'] = dict(id=cast_id(row), **({'setting': True} if is_setting(row) else {'prop': True} if is_prop(row) else {}))
    return kept


def connect_assets(assets, *, first=None, last=None, reference=None, reference_audio=None, audio_use='reference',
                   **images):
    """Keep connected IMAGE/AUDIO values native until request input export."""
    result = dict(assets)
    if set(images) - set(REFERENCE_INPUTS[1:]):
        raise TypeError('Unknown reference image input')
    images = dict(reference=reference, **images)
    from .original_audio import fields, only_sound, original
    audio_fields = fields(dict(kind='audio', use=audio_use))
    if audio_fields and reference_audio is None:
        # The node's setting is for connected audio. With nothing connected it repeats a card's own choice, or makes it for
        # the only sound in the panel.
        if original(result) is None:
            at = only_sound(result.get('references', []))
            if at is None:
                raise ValueError('Connect audio before selecting Use as is')
            result['references'] = [dict(row, **audio_fields) if index == at else row for index, row in enumerate(result['references'])]
        audio_fields = {}
    original(dict(references=[*result.get('references', []), *([dict(kind='audio', **audio_fields)]
                  if reference_audio is not None else [])]))
    connected = {name: value for name, value in (('first', first), ('last', last),
                 *((name, images.get(name)) for name in REFERENCE_INPUTS), ('reference_audio', reference_audio))
                 if value is not None}
    for name in ('first', 'last'):
        if name in result and name in connected:
            raise ValueError('Choose the connected ' + name + ' frame or the uploaded one; disable the duplicate')
    count = len(result.get('references', [])) + int(reference_audio is not None)
    for value in images.values():
        if value is not None:
            shape = getattr(value, 'shape', ())
            count += int(shape[0]) if len(shape) == 4 else 1
    if count > 32:
        raise ValueError(f'There are {count} references and the limit is 32. '
                         'For a long image batch, connect a clip to the Reference node\'s video input; a clip counts as one reference.')
    if connected:
        result['_connected'] = connected
        if audio_fields:
            result['_audio_use'] = 'original'
    return result


def sampling_plan(report):
    """The report's sampling plan, with the step cache its first pass used (names High and Max)."""
    from .effort_forecast import report_step_cache
    plan, cache = report.get('sampling_plan'), report_step_cache(report)
    return dict(plan, step_cache=cache) if isinstance(plan, dict) and cache else plan


def output_summary(report, relative_video):
    video = report.get('video', {})
    encoding = report.get('encoding', {})
    ram = report.get('resources', {}).get('ram', {})
    encoding_ram = report.get('encoding_resources', {}).get('ram', {})
    metric = ram.get('ram_guard_metric')
    values = [r.get('process_tree_peak_guard_bytes') for r in (ram, encoding_ram)
              if r.get('ram_guard_metric') == metric]
    values = [v for v in values if isinstance(v, (int, float)) and v >= 0]
    gpu_values = [phase.get('torch_peak_reserved_bytes') for phase in (video, encoding)]
    gpu_values = [v for v in gpu_values if isinstance(v, (int, float)) and v >= 0]
    result = dict(sample_seconds=video.get('sample_seconds'), request_seconds=report.get('request_seconds'),
                vram_peak_bytes=max(gpu_values) if gpu_values else None,
                ram_peak_bytes=max(values) if values else None, ram_metric=metric,
                conditioning_cache_hit=report.get('encoding', {}).get('cache_hit', False),
                gpu_budget_bytes=report.get('profile', {}).get('policy', {}).get('gpu_budget_bytes'),
                gpu_total_bytes=report.get('profile', {}).get('policy', {}).get('hardware', {}).get('vram_total'),
                # A small size is sampled larger and scaled back; people see the size they asked for.
                geometry=dict(report.get('geometry', {}), **(report.get('output_size') or {})),
                sampling_plan=sampling_plan(report),
                low_memory=bool(report.get('low_memory_mode')),
                compatible_mode=report.get('compat_route') == 'no-local-build',
                # The page's advice is to leave the page file to Windows: said where that was not so already.
                virtual_memory=(virtual_memory_short(video, report.get('resource_planning')) or dict(managed=True))['managed'] is False,
                thermal=thermal_slowdown(worker_gpu(report)),
                power_limit=power_limited(worker_gpu(report)),
                shared_gpu=shared_gpu_note(worker_gpu(report)),
                reference_trims=report.get('encoding', {}).get('reference_trims') or [],
                preview=bool(report.get('preview')), upscaled_preview=bool(report.get('upscaled_preview')),
                video=relative_video.as_posix(), report=relative_video.with_suffix(
                    '.debug.json' if report.get('diagnostic_file') == relative_video.with_suffix('.debug.json').name
                    else '.request.json').as_posix())
    if isinstance(report.get('video_model'), dict) and isinstance(report['video_model'].get('id'), str):
        result['video_model'] = report['video_model']['id'][:80]        # made by a model of its own (video_part)
    if report.get('keep_source_audio_failed'):
        result['keep_source_audio_failed'] = True
    if type(report.get('output_frames')) is int and report['output_frames'] > 0:
        # Resource reports keep the generated canvas; result cards show only saved frames.
        result['geometry'].update(frames=report['output_frames'],
                                  seconds=report['output_frames'] / (result['geometry'].get('fps') or 24))
    if video.get('original_audio'):
        result['original_audio'] = {k: v for k, v in video['original_audio'].items() if k != 'path'}
    checkpoint = encoding.get('checkpoint') or {}
    sizes = checkpoint.get('bytes'), checkpoint.get('expected_bytes')
    # Reports are read back from disk; a malformed one gets no notice rather than failing the library.
    if checkpoint.get('tested_size') is False and all(
            isinstance(value, int) and not isinstance(value, bool) and value >= 0 for value in sizes):
        try:
            # Match bootstrap.offline_installation.
            offline_installation = (data_root().parent / 'portable.json').is_file()
        except OSError:
            offline_installation = False
        result['encoder_file'] = dict(bytes=checkpoint['bytes'], expected_bytes=checkpoint['expected_bytes'],
                                      sizes=list(encoder_sizes(checkpoint['bytes'], checkpoint['expected_bytes'])),
                                      offline_installation=offline_installation, launcher=bool(os.environ.get(launcher_bridge.ENV)))
        if offline_installation and isinstance(encoding.get('encoder'), str):
            result['encoder_file']['path'] = encoding['encoder']
    if report.get('preview'):
        result['preview_geometry'] = report['preview'].get('geometry')
    if report.get('device_backend') == 'mps':
        policy = report.get('profile', {}).get('policy', {})
        hardware = report.get('runtime_hardware', {})
        # RSS is a process observation, not total unified or Metal memory. MPS
        # exposes current allocations but no allocator peak; never relabel it.
        result.update(device_backend='mps', memory_model='unified',
            unified_total_bytes=hardware.get('ram_total'),
            unified_reserve_bytes=policy.get('reserve_bytes'),
            vram_peak_bytes=None, gpu_budget_bytes=None, gpu_total_bytes=None)
    continuation = report.get('continuation')
    if isinstance(continuation, dict):
        # Only chain counters, never retained source paths or conditioning.
        counters = {key: continuation[key] for key in
                    ('overlap_frames', 'new_frames', 'frame_origin', 'audio_origin', 'segment', 'audio_lead_in_samples')
                    if type(continuation.get(key)) is int}
        if counters:
            if 'overlap_frames' in counters and 'new_frames' in counters:
                counters['requested_frames'] = counters['overlap_frames'] + counters['new_frames']
            result['continuation'] = counters
    return result
