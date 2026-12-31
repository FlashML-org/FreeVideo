"""Normalize schema-validated job values; derive geometry, sampling and dependencies."""
import json
import logging
import math
import re
import secrets
from .. import video_request
from . import schema as contract
from .length import single_frame_limit

QUALITY, ASPECTS = contract.QUALITY, contract.ASPECTS
KINDS = tuple(contract.KINDS)
FRAMES = ('first', 'last')
# The keys of a media row the engine reads (comfy_assets.resolve_assets), beside file and role.
MEDIA_ROW_KEYS = ('early_steps', 'voice_only', 'use', 'range', 'depth', 'lines', 'sound', 'guide', 'keep_source_audio',
                  'cast', 'start')
# The node's value for the fastest level (fast_tier.MODES).
FAST_MODE = 'fast2'
MAX_SEED = contract.generate()['properties']['seed']['maximum']
JOB_ID = re.compile(contract.JOB['pattern'].strip('^$'))
LIBRARY_ID = re.compile(contract.SAVED['pattern'].strip('^$'))
SLUG = re.compile(contract.SLUG['pattern'].strip('^$'))


LEVEL_NOT_HERE = 'level_not_here'     # a page's request for a level that cannot be used now, though it could when it was shown


class SpecError(ValueError):
    def __init__(self, errors):
        self.errors = errors if isinstance(errors, list) else [errors]
        super().__init__('; '.join('%s: %s' % (e['path'] or '/', e['message']) for e in self.errors))


def fail(path, message, reason=None):
    raise SpecError(contract.diagnostic(path, message, None, reason=reason))


def import_name(name):
    """Timeline imports accept video/audio content, with no HTTP filesystem paths."""
    from ..comfy_assets import media_kind
    problems = contract.issues(contract.import_upload()['properties']['name'], name, '/name')
    if problems:
        raise SpecError(problems)
    try:
        if media_kind(name) not in ('video', 'audio'):
            raise ValueError
    except ValueError:
        error = SpecError(contract.diagnostic('/name', 'a supported video or audio filename', None))
        error.code = 'invalid_media'
        raise error from None
    return name


# Field checks for values no route schema describes: screenplays and filming records.
def _bool(value, path):
    if type(value) is not bool:
        fail(path, 'must be true or false')
    return value


def _int(value, path, low, high):
    if type(value) is not int or not low <= value <= high:
        fail(path, 'must be an integer from %d to %d' % (low, high))
    return value


def _number(value, path, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
            or not low <= value <= high:
        fail(path, 'must be a number from %g to %g' % (low, high))
    return float(value)


def _text(value, path, limit=None, *, empty=False):
    """limit None: words that go into a prompt, which has no length of its own."""
    if (not isinstance(value, str) or (not empty and not value.strip())
            or (limit is not None and len(value) > limit) or '\x00' in value):
        fail(path, ('must be a string' if empty else 'must be a non-empty string')
             + ('' if limit is None else ' of at most %d characters' % limit))
    return value


def check(value, *, local=False):
    """One job as submission accepts it: checked against the shared definition, then normalized.

    local=True admits local file paths, exactly as Jobs.submit does for in-process callers;
    the default is the stricter content-only boundary of external HTTP.
    """
    contract.validate(contract.job_schema.shared(local=local), value)
    return normalize(value)


def new_id():
    return 'j' + secrets.token_hex(6)


def media_item(value, path, *, image=False, frame_default=None, early=False, timed=False):
    if isinstance(value, str):
        value = {'file': value}
    value = dict(value) if isinstance(value, dict) else value
    if isinstance(value, dict) and frame_default is not None and any(k in value for k in ('from_job', 'library')):
        value.setdefault('frame', frame_default)
    errors = contract.issues(contract.media.shared(image, local=True, early=early, timed=timed), value, path)
    if errors:
        raise SpecError(errors)
    if 'file' in value and re.fullmatch(contract.CHAT_ATTACHMENT_NAME['pattern'], value['file']):
        value['file'] = 'freevideo/agent/assets/' + value['file']
    if 'use' in value or 'range' in value:
        audio_use(value, path)
    if any(key in value for key in ('depth', 'lines', 'sound', 'guide', 'keep_source_audio')):
        video_options(value, path)
    if 'start' in value:
        start_option(value, path)
    return value


def video_options(value, path):
    """depth, lines, sound, guide and keep_source_audio belong to a reference video; the engine checks the same when
    the video is made (comfy_assets.resolve_assets), this says so before the request waits in line."""
    from ..comfy_assets import media_kind
    source = value.get('file') or value.get('path')
    named = [key for key in ('depth', 'lines', 'sound', 'guide', 'keep_source_audio') if key in value]
    try:
        video = isinstance(source, str) and media_kind(source) == 'video'
    except ValueError:
        video = False
    if not video and any(key in value for key in ('file', 'path')):
        fail(path + '/' + named[0], 'only on a reference video file')
    if value.get('depth') is True and value.get('lines') is True:
        fail(path + '/lines', 'not together with depth')
    if value.get('guide') is True and ('early_steps' in value or value.get('voice_only') is True):
        fail(path + '/guide', 'not together with early_steps or voice_only')
    if value.get('voice_only') is True and value.get('sound') is False:
        fail(path + '/sound', 'not false on a voice-only video')
    if value.get('keep_source_audio') is True and value.get('guide') is not True:
        fail(path + '/keep_source_audio', 'only with guide')
    for key in ('depth', 'lines'):
        if value.get(key) is True and 'early_steps' in value:
            fail(path + '/early_steps', 'absent with %s (it guides the first three steps)' % key)


def start_option(value, path):
    """start belongs to a video or audio reference; 0 is the same request as leaving it out."""
    from ..comfy_assets import media_kind
    source = value.get('file') or value.get('path')
    if isinstance(source, str):
        try:
            timed = media_kind(source) in ('video', 'audio')
        except ValueError:
            timed = False
        if not timed:
            fail(path + '/start', 'only on a video or audio file')
    if value.get('use') == 'original':
        fail(path + '/start', 'absent with use "original" (its part is range)')
    if not value['start']:
        value.pop('start')


def audio_use(value, path):
    """use/range belong to an audio file. An explicit "reference" is the same request as leaving it out."""
    from ..comfy_assets import media_kind
    from ..original_audio import AudioUseError, fields
    source = value.get('file') or value.get('path')
    try:
        if not isinstance(source, str) or media_kind(source) != 'audio':
            raise AudioUseError('audio_use_invalid')
        options = fields(dict(kind='audio', **{k: value[k] for k in ('use', 'range') if k in value}))
    except AudioUseError as error:
        fail(path + ('/range' if error.code == 'audio_original_range' else '/use'), error.message_en, error.code)
    except ValueError:
        fail(path + '/use', 'use and range only go with an audio file', 'audio_use_invalid')
    for key in ('use', 'range'):
        value.pop(key, None)
    value.update(options)


CUT = re.compile(r'\[Shot\s+\d+\]\s*At\s+(\d{1,2}):(\d{1,2}(?:\.\d+)?)')


def cut_times(text):
    """Seconds of each "[Shot N] At MM:SS.mmm" cut in a prompt; none for a prompt taken from another job."""
    if not isinstance(text, str):
        return []
    return [int(minutes) * 60 + float(seconds) for minutes, seconds in CUT.findall(text)]


def dependencies(item):
    """Job ids a normalized spec reads from."""
    found = set(item.get('after', ()))
    def walk(value):
        if isinstance(value, dict):
            if isinstance(value.get('from_job'), str):
                found.add(value['from_job'])
            for key, child in value.items():
                if key != 'edit':
                    walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    walk({key: value for key, value in item.items() if key not in ('after', 'metadata')})
    return sorted(found)


def _common(value):
    return {k: value[k] for k in ('label', 'project', 'metadata', 'after') if k in value}


def canvas_size(value):
    if 'aspect' in value or 'megapixels' in value:
        a, b = map(int, value.get('aspect', '16:9').split(':'))
        total = value.get('megapixels', contract.generate.shared()['properties']['megapixels']['default']) * 1024 ** 2
        width = round(math.sqrt(total * a / b) / 32) * 32
        height = round(math.sqrt(total * b / a) / 32) * 32
        properties = contract.generate.shared()['properties']
        if any(contract.issues(properties[k], v) for k, v in (('width', width), ('height', height))):
            fail('/aspect', 'an aspect and megapixels producing dimensions within the width/height contract')
        return width, height
    properties = contract.generate.shared()['properties']
    return tuple(value.get(k, properties[k]['default']) for k in ('width', 'height'))


def said_as_made(name):
    """The fields that ask for one of the five as we made it, which is how a finished video was made: its name alone, unless the person
    changed that level since."""
    from .. import comfy_bridge, levels
    return dict(quality=name, **({'sampling': {}} if name in levels.changed(comfy_bridge.installation_root) else {}))


def own_level(value):
    """(what a level the person changed or saved says of this request, its id) (levels.numbers), or (None, None): steps of its own,
    a video that goes on from another, and the five as we made them. An empty `sampling` says the last, whatever was changed."""
    from .. import comfy_bridge, levels
    named = value.get('level')
    if named is not None and value.get('sampling'):
        fail('/sampling', 'absent with a level, which has steps of its own')
    if value.get('sampling') is not None or value.get('continue_from') and (named is None or named in levels.BUILT_IN):
        return None, None
    identity = named or value.get('quality', contract.generate.shared()['properties']['quality']['default'])
    try:
        found = levels.numbers(comfy_bridge.installation_root, identity, family=video_request.OWN)
    except levels.LevelError as error:
        return fail('/level', 'the id of a level of GET /freevideo/levels that this computer can use',
                    LEVEL_NOT_HERE if error.code == 'not_here' and value.get('level_must') else error.code)
    except Exception as error:          # noqa: BLE001 - a file that is held or cannot be read stops no video of the five
        logging.warning('[FreeVideo] The quality levels could not be read for a video (%s).', type(error).__name__)
        if identity not in levels.BUILT_IN or value.get('level_must'):
            return fail('/level', 'a level that can be read now', 'unavailable')
        return None, None
    if found and value.get('preview') and not found['request']['two_pass'] and identity in levels.BUILT_IN:
        return None, None               # a preview is the two-pass first pass
    return found, identity


def without_level(value, spec):
    """Notes in the request what was chosen for it and is not used: the level a person set aside for this video, or one of the five that
    they changed and that this computer cannot make now (levels.not_used). A page that says `level_must` is refused instead, to ask."""
    from .. import comfy_bridge, levels
    aside = (value.get('level_set_aside') or {}).get('level')
    if aside:
        said = levels.not_used(comfy_bridge.installation_root, aside)
    elif spec.get('level') or value.get('sampling') is not None or value.get('continue_from'):
        return
    else:
        name = value.get('level') or value['quality']
        said = levels.not_used(comfy_bridge.installation_root, name, 'this_video') if name in levels.changed(comfy_bridge.installation_root, family=video_request.OWN) else None
        if said and value.get('level_must') and said['why'] != 'this_video':
            fail('/level', 'a level this computer can use now', LEVEL_NOT_HERE)
    if said:
        spec['acceleration_not_used'] = said


def files_here(value, spec, port=None):
    """For a request that is about to wait: a level whose model or LoRA is not on this computer is refused to a page that says `level_must`;
    for whoever else asks it is made as recommended and noted, which its turn would do without a word (accel_use.settle)."""
    from .. import accel_use, comfy_bridge, levels
    if spec.get('kind') != 'generate' or not spec.get('level') or not spec.get('model_set') or value.get('continue_from'):
        return
    try:
        said = (levels.kept(comfy_bridge.installation_root, spec['model_set']) or {}).get('request') or {}
        here = accel_use.there(comfy_bridge.installation_root(), said.get('model'), said.get('model_lora') or '')
    except Exception as error:          # noqa: BLE001 - its turn looks again
        logging.warning('[FreeVideo] The files of a level could not be looked for (%s).', type(error).__name__)
        return
    if not here:
        if value.get('level_must'):
            fail('/level', 'a level whose files are on this computer', LEVEL_NOT_HERE)
        as_ours(spec, port, 'files')


def of_level(found, identity):
    """sampling() for a level's own numbers."""
    from .. import tiers
    said = found['request']
    two, cache, fast = said['two_pass'], said['step_cache'], said['fast_mode'] != 'none'
    cache, factor = None if cache == 'none' else cache, float(said['upscale_factor']) if two else 2
    any_first = two and said['base_steps'] != 8 and not said.get('model')       # a level's own two passes are made as they are
    quality = contract.FAST if fast else not said.get('model') and tiers.name_for(said['base_steps'], two, said['refine_steps'], cache, tiers.on_mac(), factor) or 'custom'
    return dict(quality=quality, level=identity, two_pass=two, base_steps=said['base_steps'], refine_steps=said['refine_steps'],
                **({'step_cache': cache} if cache else {}), **({'upscale_factor': factor} if factor != 2 else {}), **({'fast_mode': FAST_MODE} if fast else {}),
                **({'model_set': found['at']} if said.get('model') or said['attention'] or any_first else {}), **({'any_first': True} if any_first else {}))


def as_ours(spec, port=None, why='this_video', light=False):
    """Make a request with one of the five that the person changed as we made it: where what it was changed to cannot make this video
    and ours can, it is made all the same. `light`: at Light, whatever was asked for."""
    from .. import comfy_bridge, levels
    name = spec.get('level')
    said = levels.not_used(comfy_bridge.installation_root, name, why) if name else None
    if said:
        spec['acceleration_not_used'] = said
    for key in ('level', 'fast_mode', 'model_set', 'any_first', 'step_cache', 'upscale_factor', 'sampling_note'):
        spec.pop(key, None)
    spec.update(sampling({'quality': name if name in levels.BUILT_IN and not light else 'light'}, ours=True))      # one of the person's own has no other
    if port is not None:
        spec['single_max_frames'] = single_frame_limit({key: said for key, said in spec.items() if key != 'single_max_frames'}, port=port)


def in_parts(spec):
    """A saved or changed level of one pass for a video that is made in parts or goes on from another: the two passes its parts are made
    with, as at the page (comfy_continuation.part_steps), and the answer says how many steps those have."""
    from .. import accel_use, chosen_model, comfy_bridge, levels
    from ..comfy_continuation import part_steps
    made_for = second = None
    try:
        said = levels.numbers(comfy_bridge.installation_root, spec['level'], family=video_request.OWN)['request']
        found = said.get('model') and accel_use._installed(comfy_bridge.installation(standing=True)[1], said['model'], said.get('model_lora') or '')
        made_for = chosen_model.made_for(found[1]) if found else None
        second = chosen_model.second_pass(found[0], said['model'], said.get('model_lora') or '') if found else None
    except Exception as error:          # noqa: BLE001 - the engine says the steps again when the parts are made
        logging.warning('[FreeVideo] The model of a level could not be read (%s).', type(error).__name__)
    base, refine = part_steps(-1, 3, 'none', made_for, second)[:2]
    for key in ('step_cache', 'upscale_factor'):
        spec.pop(key, None)
    spec.update(two_pass=True, base_steps=base, refine_steps=refine, quality='custom',
                sampling_note='Parts of a long video and extended parts use %d + %d steps with "Faster second pass". '
                              'The level\'s own %d steps apply only to a single video.' % (base, refine, spec['base_steps']))


def _cannot_make(spec):
    """Why one of the five that the person changed cannot make this video as it is now (levels.NOT_USED); None: it can. One of a single
    pass makes a video in parts with the two passes of its acceleration (in_parts)."""
    from .jobs import fast_files_ready
    if spec['two_pass'] or not spec.get('fast_mode'):
        return None
    if not fast_files_ready():
        return 'files'
    try:
        fast_problems(spec)
    except SpecError:
        return 'this_video'
    return None


def sampling(value, ours=False):
    """The steps of a request, by its quality, its level or its own; `ours`: those of the quality as we made it."""
    from .. import tiers
    found, identity = (None, None) if ours else own_level(value)
    if found:
        return of_level(found, identity)
    if value.get('level') in (*QUALITY, contract.FAST):
        value = dict(value, quality=value['level'])
    mac = tiers.on_mac()
    quality = value.get('quality', contract.generate.shared()['properties']['quality']['default'])
    if quality == contract.FAST:
        # One pass of the adapter's steps (fast_tier.bridge_steps): steps of its own are refused.
        if value.get('sampling'):
            fail('/sampling', 'absent with quality "fast"', 'fast_sampling')
        from ..fast_tier import STEPS
        return dict(quality=quality, two_pass=False, base_steps=STEPS, refine_steps=tiers.REFINE_STEPS,
                    fast_mode=FAST_MODE)
    two, base, refine = QUALITY[quality]
    custom = value.get('sampling', {})
    if two and custom.get('two_pass') is False and 'base_steps' not in custom:
        # One pass always samples 20 steps unless the caller gives its own count.
        base = 20
    two, base, refine = custom.get('two_pass', two), custom.get('base_steps', base), custom.get('refine_steps', refine)
    note = model_set = None
    if two:
        from ..two_pass import one_pass_note
        # Only the 8-step first pass goes two-pass; any other count is one pass, said once in the answer.
        note = one_pass_note(base)
        if note:
            # Unless the set in use has a LoRA made for that count (accel_use).
            from .. import accel_use, comfy_bridge
            try:
                root = comfy_bridge.installation_root()
                model_set = accel_use.model_in_use(root, dict(base_steps=base, refine_steps=refine))
                left = model_set is None and accel_use.steps_of_a_set(root, base)
            except (OSError, ValueError):
                model_set, left = None, False
            if model_set:
                note = None
                if model_set.get('second') is not None and 'refine_steps' not in custom:
                    refine = model_set['request']['refine_steps']       # its LoRA names one, and the caller does not
            elif left:
                # Left from a set that is not in use any more: made as recommended, as it is when it is queued.
                note, base, refine = None, accel_use.RECOMMENDED['base_steps'], accel_use.RECOMMENDED['refine_steps']
        two = two and note is None
    # A level's step cache and upscale factor stay only with that level's own plan; custom sampling
    # runs every step and upscales 2x.
    own = QUALITY[quality] == (two, base, refine)
    cache = tiers.step_cache(quality, mac) if own else None
    factor = tiers.upscale_factor(quality, mac) if own and two else 2
    # Chosen ones win: the node takes any of them with any steps.
    if 'step_cache' in custom:
        cache = None if custom['step_cache'] == 'none' else custom['step_cache']
    if 'upscale_factor' in custom:
        factor = custom['upscale_factor'] if two else 2
    if custom:
        quality = tiers.name_for(base, two, refine, cache, mac, factor) or 'custom'
    return dict(quality=quality, two_pass=two, base_steps=base, refine_steps=refine,
                **({'step_cache': cache} if cache else {}), **({'upscale_factor': factor} if factor != 2 else {}),
                **({'sampling_note': note} if note else {}), **({'model_set': model_set['at']} if model_set else {}))


def generation_media(value):
    if not value:
        return {}
    result = {role: media_item(value[role], '/media/' + role, image=True) for role in FRAMES if value.get(role) is not None}
    if value.get('references'):
        result['references'] = [media_item(v, '/media/references/%d' % i, early=True) for i, v in enumerate(value['references'])]
        if sum(item.get('use') == 'original' for item in result['references']) > 1:
            from ..original_audio import MESSAGES
            fail('/media/references', MESSAGES['audio_original_multiple'][0])
    if value.get('middle'):
        result['middle'] = [media_item(v, '/media/middle/%d' % i, image=True, timed=True) for i, v in enumerate(value['middle'])]
    return result


def still_picture(item):
    """A reference that is one picture: a frame of a video, or a picture file."""
    if isinstance(item, str):
        item = {'file': item}
    if not isinstance(item, dict):
        return False
    if 'frame' in item:
        return True
    from ..comfy_assets import EXTENSIONS
    source = item.get('file') or item.get('path')
    return isinstance(source, str) and source.lower().endswith(tuple(EXTENSIONS['image']))


def task(media, continues=False):
    from ..continuation import references_supported
    from ..media_request import lone_middle
    if media.get('references') or references_supported() and (continues and any(media.get(key) for key in ('last', 'middle')) or lone_middle(media)):
        return 'ref2va'
    if 'first' in media and 'last' in media:
        return 'fl2va'
    return 'i2va' if 'first' in media else 'l2va' if 'last' in media else 't2va'


def ignored_settings(spec):
    """Settings the request names that this request does not use; the caller is told on submit and plan."""
    notes = []
    if spec.get('first_frame_reference') and any(
            item.get('use') == 'original' for item in (spec.get('media') or {}).get('references') or []):
        notes.append('first_frame_reference is ignored when an audio reference is used as it is: the first frame of '
                     'the video is not locked to a picture.')
    return notes


def reference_videos(spec):
    """The videos the request refers to for their picture (not for a frame, a voice or a soundtrack)."""
    from ..comfy_assets import media_kind

    def video(item):
        if item.get('voice_only') or item.get('use') == 'original' or item.get('frame') is not None:
            return False
        if 'library' in item or 'from_job' in item:
            return True
        try:
            return media_kind(item.get('file') or item.get('path') or '') == 'video'
        except ValueError:
            return False
    return [item for item in (spec.get('media') or {}).get('references') or [] if video(item)]


def plan_options(spec):
    """The length choices a request makes for chain_plan.plan: one generation however long (single), or the length
    of each part (block_seconds). Absent: the planner decides."""
    return {key: spec[key] for key in ('single', 'block_seconds') if key in spec}


def block_problems(spec):
    """A part length this device cannot make, or one too short to continue another, is named at /block_seconds
    (the planner's own refusal; other length refusals are the job store's, at /seconds)."""
    from ..chain_plan import PlanError, plan
    try:
        plan(spec['seconds'], max_frames=single_frame_limit(spec), continued=bool(spec.get('continue_from')),
             **plan_options(spec))
    except PlanError as error:
        if error.code in ('block_too_long', 'block_too_short'):
            fail('/block_seconds', 'a part length this device makes (%s)' % error, error.code)


def fast_problems(spec):
    """The fastest level runs one generation of a new video (fast_tier.bridge_steps refuses the rest when it starts)."""
    from ..chain_plan import PlanError, plan
    if spec['preview']:
        fail('/preview', 'false with quality "fast"', 'fast_preview')
    if spec.get('continue_from'):
        fail('/continue_from', 'absent with quality "fast"', 'fast_continue')
    try:
        single = plan(spec['seconds'], max_frames=single_frame_limit(spec), **plan_options(spec))['single']
    except PlanError:
        single = False
    if not single:
        fail('/seconds', 'a length made in one generation with quality "fast" (a video in parts uses another level)',
             'fast_parts')


def one_run(spec):
    """Whether a video is one plain run and no chain: a second pass, a larger copy, and any video of a model that is not H3."""
    return bool(spec.get('refine_from') or spec.get('video_model'))


def saved_length(canvas, spec):
    """Saved length: one generation keeps its aligned canvas; multiple blocks are joined to the planned
    whole seconds. A continuation saves only what it adds."""
    from ..chain_plan import PlanError, plan
    continued = bool(spec.get('continue_from'))
    try:
        planned = plan(spec['seconds'], max_frames=single_frame_limit(spec), continued=continued, **plan_options(spec))
    except PlanError:
        return canvas['frames'], canvas['seconds']
    if planned['single'] and not continued:
        return canvas['frames'], canvas['seconds']
    return planned['frames'], planned['frames'] / canvas['fps']


def normalize(value, *, port=None):
    # Local Python callers retain local media refs. HTTP validates its stricter
    # (content-only) schema first; the client adapts local refs before transport.
    contract.validate_job(value, local=True, page=True)
    kind = value.get('kind', 'generate')
    value = {k: v for k, v in value.items() if v is not None or k == 'seed'}
    original = value
    value = contract.defaults(contract.KINDS[kind].shared(local=True), value)
    result = dict(kind=kind, **_common(value))
    if kind == 'generate':
        result['force_regenerate'] = value['force_regenerate']
        enhance = original.get('freevideo_enhance')
        if isinstance(enhance, dict) and isinstance(enhance.get('body'), dict):
            result['freevideo_enhance'] = enhance
        if value.get('release_gpu_after'):
            result['release_gpu_after'] = True
        if value.get('refine_from'):
            ref = value['refine_from']
            result['refine_from'] = dict(ref) if isinstance(ref, dict) else {'from_job' if JOB_ID.fullmatch(ref) else 'library': ref}
            if 'upscale_to' in value:
                # A finished video made larger instead of a preview's second pass: its own request, larger.
                result['upscale_to'] = value['upscale_to']
        elif video_request.named(value):
            result.update(video_request.numbers(original), prompt=value['prompt'], seed_random=value['seed'] is None,
                          seed=secrets.randbelow(MAX_SEED + 1) if value['seed'] is None else value['seed'],
                          media=generation_media(value.get('media')))
            result['task'] = task(result['media'])
            if value['allow_empty_prompt']:
                result['allow_empty_prompt'] = True
            if not value['add_trigger_words']:
                result['add_trigger_words'] = False
            result['loras'] = [dict(name=row, strength=1.) if isinstance(row, str) else {'strength': 1., **row} for row in value['loras']]
        else:
            from ..geometry import geometry
            width, height = canvas_size(original)
            canvas = geometry(width, height, seconds=value['seconds'])
            result.update(prompt=value['prompt'], width=width, height=height, seconds=float(value['seconds']),
                          seed_random=value['seed'] is None,
                          seed=secrets.randbelow(MAX_SEED + 1) if value['seed'] is None else value['seed'],
                          preview=value['preview'], media=generation_media(value.get('media')), **sampling(value))
            without_level(value, result)
            result['task'] = task(result['media'], bool(value.get('continue_from')))
            if value.get('continue_from'):
                result['continue_from'] = dict(value['continue_from'])
            if value['first_frame_reference']:
                result['first_frame_reference'] = True
            if value['allow_empty_prompt']:
                result['allow_empty_prompt'] = True
            if value.get('single'):
                result['single'] = True
            if 'block_seconds' in value:
                result['block_seconds'] = value['block_seconds']
            if not value['add_trigger_words']:
                result['add_trigger_words'] = False
            if value.get('part_prompts'):
                result['part_prompts'] = list(value['part_prompts'])
            result['loras'] = [dict(name=row, strength=1.) if isinstance(row, str) else {'strength': 1., **row}
                               for row in value['loras']]
            if result['preview'] and value.get('level') and not result['two_pass']:
                fail('/preview', 'false with a level of one pass')
            if port is not None:
                result['single_max_frames'] = single_frame_limit(result, port=port)
            if result.get('fast_mode') and any(row.get('use') == 'original' for row in (result.get('media') or {}).get('references') or []):
                as_ours(result, port, light=True)   # one run of two steps cannot follow a sound used as it is (generate.py): Light, as for parts
            why = _cannot_make(result) if result.get('level') in (*QUALITY, contract.FAST) else None
            if why == 'files' and value.get('level_must'):
                fail('/level', 'a level whose files are on this computer', LEVEL_NOT_HERE)
            if why:
                as_ours(result, port, why)
            result['frames'], result['output_seconds'] = saved_length(canvas, result)
            if 'block_seconds' in result:
                block_problems(result)
            if result.get('fast_mode'):
                fast_problems(result)
    elif kind == 'assemble':
        result['clips'] = []
        for row in value['clips']:
            if isinstance(row, str):
                row = {'from_job' if JOB_ID.fullmatch(row) else 'library' if LIBRARY_ID.fullmatch(row) else 'file': row}
            result['clips'].append(dict(row))
        result.update({k: value[k] for k in ('transition', 'transition_seconds', 'width', 'height', 'audio', 'name') if k in value})
    elif kind == 'vlm':
        rows = value['questions'] if isinstance(value['questions'], list) else [value['questions']]
        result['questions'] = []
        for row in rows:
            row = {'text': row} if isinstance(row, str) else row
            item = dict(text=row['text'], images=[media_item(v, '/questions/images', image=True) for v in row.get('images', [])])
            if row.get('video'):
                video = row['video']
                item['frames'] = video.get('frames', 6) if isinstance(video, dict) else 6
                item['video'] = media_item({k: v for k, v in video.items() if k != 'frames'} if isinstance(video, dict) else video, '/questions/video')
            result['questions'].append(item)
        result.update({k: value[k] for k in ('format', 'max_tokens', 'system') if k in value})
    elif kind == 'image':
        from ..image_gen.loras import validate_selection
        loras = validate_selection(original.get('loras', []))
        if loras:
            result['loras'] = loras
        width, height = ((value['width'], value['height']) if 'width' in value else
                         contract.IMAGE_ASPECTS[value.get('aspect', '1:1')])
        result.update(prompt=value.get('prompt', ''), width=width, height=height,
                      images=[item if isinstance(item, str) else item['file'] for item in value.get('images', [])])
        # The size is final only when the model is: a shape without width and height is sized again for H3 Image.
        if 'width' not in value:
            result['aspect'] = value.get('aspect', '1:1')
        result.update({k: value[k] for k in ('model', 'tier') if k in value})
        if value.get('seed') is not None:
            result['seed'] = value['seed']
        if value.get('people'):
            result['people'] = [dict({k: person[k] for k in ('image', 'cast', 'name', 'facing') if k in person},
                                     x=person.get('x', .5), height=person.get('height', .62),
                                     framing=person.get('framing', 'full'),
                                     feet=person.get('feet', max(.9, person.get('height', .62))))
                                for person in value['people']]
            if value.get('scene_image'):
                result['scene_image'] = value['scene_image']
        if value.get('mask'):
            result['mask'] = value['mask']
        if value.get('expand'):
            result.pop('aspect', None)
            result['expand'] = dict(value['expand'])      # the picture's own size and these make the new one (image_gen/expand.py)
    elif kind == 'export':
        result.update(editor_project=value['editor_project'], revision=value['revision'])
    elif kind == 'listen':
        result.update(editor_project=value['editor_project'], revision=value['revision'], mode=value['mode'],
                      language=value.get('language', 'auto'), **{k: value[k] for k in ('lines', 'range') if k in value})
    elif kind == 'music':
        result.update(editor_project=value['editor_project'], revision=value['revision'], caption=value['caption'],
                      **{k: value[k] for k in ('seed', 'quiet') if k in value})
    elif kind == 'stems':
        result.update(editor_project=value['editor_project'], revision=value['revision'], clip_id=value['clip_id'],
                      lay=value.get('lay', True))
    elif kind == 'finish_sound':
        result.update(editor_project=value['editor_project'], revision=value['revision'],
                      keep_dialogue_volume=bool(value.get('keep_dialogue_volume', False)),
                      **({'music': dict(value['music'])} if 'music' in value else {}))
    elif kind == 'voice_lines':
        result.update(editor_project=value['editor_project'], revision=value['revision'], selection=dict(value['selection']),
                      language=value.get('language', 'auto'), separate_first=bool(value.get('separate_first', False)),
                      **({'script': [dict(entry) for entry in value['script']]} if value.get('script') else {}))
    elif kind == 'voice':
        result.update(editor_project=value['editor_project'], revision=value['revision'], selection=dict(value['selection']),
                      lines=[dict(line) for line in value['lines']], language=value.get('language', 'auto'),
                      voice=dict(value.get('voice') or {}), lay=value.get('lay', True),
                      **{k: value[k] for k in ('seed',) if k in value})
    elif kind == 'voice_say':
        result.update(editor_project=value['editor_project'], revision=value['revision'], text=value['text'],
                      voice=dict(reference=dict(value['voice']['reference'])), language=value.get('language', 'auto'),
                      **({'seconds': float(value['seconds'])} if 'seconds' in value else {}), **{k: value[k] for k in ('seed',) if k in value})
    elif kind == 'image_edit':
        result.update(image=value['image'], revision=value['revision'])
    else:
        result.update(text=value['text'], seconds=float(value['seconds']), media=generation_media(value.get('media')))
        if value.get('skills'):
            from ..prompt_vlm import skills
            try:
                skills.checked(value['skills'])
                result['skills'] = skills.usable(value['skills'])
            except ValueError:
                fail('/skills', 'at most %d writing styles, each a text of at most %d KB in UTF-8' % (skills.MOST, skills.BYTES // 1024),
                     'invalid_skills')
    result['depends_on'] = dependencies(result)
    return result


def asset_rows(media, file_of):
    """The Media node's rows for a normalized spec's media, in the order the engine numbers them. file_of(item, name)
    gives the input-relative file of one item (name: first, last, middle-01, reference-01, ...)."""
    rows = [dict(file=file_of(media[role], role), role=role) for role in ('first', 'last') if role in media]
    for index, item in enumerate(media.get('middle', []), 1):
        rows.append(dict(file=file_of(item, 'middle-%02d' % index), role='middle', seconds=item['at']))
    for index, item in enumerate(media.get('references', []), 1):
        rows.append(dict(file=file_of(item, 'reference-%02d' % index), role='reference',
                         **{key: item[key] for key in MEDIA_ROW_KEYS if key in item}))
    return rows


def upscale_factor(spec):
    """The learned upscale factor a generate spec is sampled with: its level's factor for two passes, a preview's too
    (it is that level's first pass); 2 for one pass. The job's graph and its plan both read it here."""
    return spec.get('upscale_factor', 2) if spec['two_pass'] else 2


def comfy_prompt(spec, node, *, prompt, assets, refine_from=''):
    """The ComfyUI API-format graph for one generate job; media are files in ComfyUI input."""
    from ..lora_triggers import apply_triggers
    if spec.get('add_trigger_words', True):
        prompt = apply_triggers(prompt, spec.get('loras', []))
    inputs = dict(text=prompt, width=spec['width'], height=spec['height'], seconds=spec['seconds'],
                  seed=spec['seed'], two_pass=spec['two_pass'], base_steps=spec['base_steps'],
                  refine_steps=spec['refine_steps'], force_regenerate=spec['force_regenerate'],
                  preview=spec['preview'], refine_from=refine_from)
    if spec.get('video_model'):
        inputs.update(video_model=spec['video_model'], fps=spec['fps'], video_options=spec['video_options'])
    if spec.get('first_frame_reference'):
        # Every part of the video carries it; the part that continues nothing ignores it.
        inputs['first_frame_reference'] = True
    if spec.get('step_cache'):
        inputs['step_cache'] = spec['step_cache']
    if upscale_factor(spec) != 2:
        inputs['upscale_factor'] = '%g' % upscale_factor(spec)
    if spec.get('model_set'):
        # Steps for the model of that set: made as recommended if it is not the one in use when this is queued.
        inputs.update(freevideo_level='acceleration', freevideo_set=spec['model_set'])
    if spec.get('acceleration_not_used'):
        inputs['freevideo_not_used'] = spec['acceleration_not_used']
    if spec.get('fast_mode'):
        inputs['fast_mode'] = spec['fast_mode']
    if spec.get('allow_empty_prompt'):
        inputs['allow_empty_prompt'] = True
    if 'freevideo_enhance' in spec:
        inputs['freevideo_enhance'] = spec['freevideo_enhance']
    graph = {node: {'class_type': 'FreeVideoGenerate', 'inputs': inputs,
                    '_meta': {'title': 'FreeVideo · ' + (spec.get('label') or 'Agent job')}}}
    if assets:
        graph[node + 'm'] = {'class_type': 'FreeVideoMedia', 'inputs': {'assets': json.dumps(assets)},
                             '_meta': {'title': 'FreeVideo · Media'}}
        inputs['media'] = [node + 'm', 0]
    if spec.get('loras'):
        graph[node + 'l'] = {'class_type': 'FreeVideoLoRAStack',
                             'inputs': {'adapters': json.dumps([dict(r, enabled=True) for r in spec['loras']
                                                               if r.get('enabled', True)])},
                             '_meta': {'title': 'FreeVideo · LoRAs'}}
        inputs['loras'] = [node + 'l', 0]
    return graph


def upscale_work_prompt(node, video, size):
    """A finished video made larger (size '', 'fast' or '4k'); the bridge reads the video's own request. The widget
    values only carry the request through the queue, as the panel's Upscale sends them."""
    inputs = dict(text='(upscales a finished video)', width=1344, height=768, seconds=10., seed=0, two_pass=True,
                  base_steps=8, refine_steps=3, force_regenerate=True, preview=False, refine_from='',
                  upscale_from=video, upscale_to=size)
    return {node: {'class_type': 'FreeVideoGenerate', 'inputs': inputs, '_meta': {'title': 'FreeVideo · Upscale'}}}


def upscale_prompt(node, preview_video):
    """A second pass of a finished preview; the bridge restores the preview's own request."""
    inputs = dict(text='(continues the preview request)', width=1344, height=768, seconds=10., seed=0,
                  two_pass=True, base_steps=8, refine_steps=3, force_regenerate=False, preview=False,
                  refine_from=preview_video)
    return {node: {'class_type': 'FreeVideoGenerate', 'inputs': inputs, '_meta': {'title': 'FreeVideo · Second pass'}}}


def from_comfy(source, *, resolve=None):
    """The reverse of comfy_prompt: a generate request from an old workflow or a video's tags (agent/spec_comfy.py)."""
    from .spec_comfy import from_comfy as read
    return read(source, resolve=resolve)
