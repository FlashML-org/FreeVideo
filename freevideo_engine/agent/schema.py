"""The sole request contract for runtime, OpenAPI, MCP and CLI (stdlib only).

spec.py only normalizes validated values and derives geometry/dependencies.
Transport-only arguments (local paths, output files, client waits) live here too.
"""
from copy import deepcopy
import functools
import json
import math
import re

from . import API_VERSION, device_routes
from .. import tiers
from .reference_layout import MOST_SECONDS
from ..chain_plan import MAX_PARTS, MAX_SECONDS, SHORTEST_BLOCK
from ..geometry import LONGEST_SIDE

S = 'https://json-schema.org/draft/2020-12/schema'
PREFIX = '/freevideo/agent/v1'
# (two_pass, base_steps, refine_steps) of each level on this platform; the step
# cache a level adds is tiers.step_cache(name, mac) (high and max use easycache-av),
# its two-pass upscale factor tiers.upscale_factor(name, mac) (medium samples a larger first pass).
QUALITY = {name: tiers.plan(name, mac=tiers.on_mac()) for name in tiers.TIERS}
# The fastest level is not a step plan of tiers: an additional two-step model runs it (fast_tier).
FAST = 'fast'
# Free sampling choices of the node (generation.STEP_CACHE_OPTIONS, two_pass.SCALES), named as the node names them.
STEP_CACHES = ('none', 'easycache-av', 'fbcache')
UPSCALE_FACTORS = (2, 1.5, 1.2)
# Making a finished video larger (upscale_to): the detailed 1.5x step, the quick 1.5x size, the 4K size.
UPSCALE_SIZES = ('', 'fast', '4k')
ASPECTS = {'16:9': (16, 9), '9:16': (9, 16), '1:1': (1, 1), '4:3': (4, 3), '3:4': (3, 4),
           '21:9': (21, 9), '2:3': (2, 3), '3:2': (3, 2)}
# The shapes a picture request names, each at Qwen-Image's size (image_model.size); the job sizes it again for its model.
IMAGE_ASPECTS = {'1:1': (1024, 1024), '16:9': (1376, 768), '9:16': (768, 1376),
                 '4:3': (1184, 896), '3:4': (896, 1184)}
MAX_JSON_UPLOAD_BYTES = 96 * 1024 ** 2
MAX_BODY_BYTES = 1024 * 1024
MAX_CHAT_ATTACHMENT_BYTES = 2 * 1024 ** 3        # one still picture; what it may be is bounded by its pixels
# Pictures a kept message may hold, and as many as one takes: 0.7.15 reads this many. A version that meets a line of the
# conversation it does not know drops it and every line after it, so more than this has to be read a version earlier.
CHAT_ATTACHMENTS_READ = MAX_CHAT_ATTACHMENTS = 256
# Jobs one submission may make, takes included: a whole batch of the creation panel.
MAX_BATCH = 10000               # jobs of one request: only so that a slip of a program (takes=10**9) does not fill the memory
LISTED = 10000                  # films, or cards of the cast library, in one answer: whoever has more than the first page asks for all of them


def _inputs():
    """What request schemas are built from besides their arguments and fixed module text: the levels of this
    platform and the limits a test may patch on this module. Part of every cache key, so a changed input builds anew."""
    return (repr(sorted(QUALITY.items())), FAST, STEP_CACHES, UPSCALE_FACTORS, UPSCALE_SIZES, MAX_BATCH,
            MAX_SECONDS, MAX_PARTS, SHORTEST_BLOCK, MAX_JSON_UPLOAD_BYTES)


def cached(build):
    """Build a request schema once per arguments and inputs.

    Calling the function returns a deep copy, so no caller can change what another one gets (tool schemas, OpenAPI,
    capabilities edit theirs). .shared(...) returns the kept schema itself, for validation and other reading that
    never changes it: checking a request no longer builds its schema again for every job. .build(...) builds anew."""
    kept = {}

    def shared(*args, **kwargs):
        try:
            key = (args, tuple(sorted(kwargs.items())), _inputs())
            hash(key)
        except TypeError:
            return build(*args, **kwargs)
        found = kept.get(key)
        if found is None:
            found = kept.setdefault(key, build(*args, **kwargs))
        return found

    @functools.wraps(build)
    def copied(*args, **kwargs):
        return deepcopy(shared(*args, **kwargs))
    copied.shared, copied.build, copied.kept = shared, build, kept
    return copied


def obj(properties=None, required=(), **kw):
    return dict(type='object', additionalProperties=False, properties=properties or {},
                **({'required': list(required)} if required else {}), **kw)


NOT_BLANK = r'^(?=[\s\S]*\S)[^\x00]*$'


def string(limit=1024, **kw):
    """limit None: words that go into a prompt, which has no length of its own."""
    return dict(type='string', minLength=1, **({} if limit is None else {'maxLength': limit}),
                **({'pattern': NOT_BLANK} if 'pattern' not in kw else {}), **kw)


def written(**kw):
    """Words the user writes, such as a name or a description: of any length, not blank."""
    return dict(type='string', minLength=1, pattern=NOT_BLANK, **kw)


def number(low, high=None, *, integer=False, **kw):
    return dict(type='integer' if integer else 'number', minimum=low,
                **({'maximum': high} if high is not None else {}), **kw)


def array(items, low=0, high=32, **kw):
    """`high` None: as many as the request's text holds (MAX_BODY_BYTES)."""
    return dict(type='array', items=items, minItems=low, **({} if high is None else {'maxItems': high}), **kw)


def enum(values, **kw):
    return dict(type='string', enum=list(values), **kw)


JOB = string(13, pattern=r'^j[0-9a-f]{12}$')
SESSION = string(13, pattern=r'^s[0-9a-f]{12}$')
# What an agent may say it is doing before it answers. The page owns the words for each key.
STAGES = ('reading', 'scripting', 'storyboarding', 'prompting', 'checking', 'assembling')
STAGE = enum(STAGES, description='The stage of your answer. The page shows its own wording for it.')
PRODUCTION = string(13, pattern=r'^d[0-9a-f]{12}$')
CAST = string(13, pattern=r'^c[0-9a-f]{12}$')
PROJECT = string(34, pattern=r'^e-[0-9a-f]{32}$')
CLIP = string(10, pattern=r'^c[1-9]\d{0,8}$')
EDITOR_FRAME = number(0, 10**7, integer=True, description='Whole timeline frames at 24 fps.')
EDITOR_SOURCE = string(1034, pattern=r'^(?:work:\d{4}-\d{2}-\d{2}/[0-9a-f]{32}|generated:(?!/)(?!.*(?:\\|:))(?!\.{1,2}/|.*/\.{1,2}/)(?!\.editor/|.*/\.editor/)(?!.*//)[^\x00-\x1f]+\.[mM][pP]4|import:[A-Za-z0-9_-]{1,80})$')
SAVED = string(43, pattern=r'^\d{4}-\d{2}-\d{2}/[0-9a-f]{32}$')
SLUG = string(64, pattern=r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
# `ref` and `session` are explained in full once (mcp.ARGUMENTS: the MCP instructions and the /connect text; and
# docs/AGENTS.md), and the tools' schemas carry no line about them: a client sends every tool's schema with every
# request, so a line in each is paid for in every request (tests/test_agent_mcp.py pins both).
REF = string(128, pattern=r'^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$')
FILE = string(1024, pattern=r'^(?!/)(?!.*(?:\\|:))(?!.*(?:^|/)\.\.(?:/|$)).+$')
# Any MP4 in ComfyUI's output folder, relative to it (a video the library does not list, such as a part).
LONGEST_FILE = 86400  # seconds into a file of the user's: a day, as for FRAME below
OUTPUT_VIDEO = dict(FILE, pattern=FILE['pattern'][:-1] + r'\.[mM][pP]4$')
FRAME = {'oneOf': [enum(('first', 'last')), number(0, 86400)]}  # Seconds into the video; the bound keeps it a float.
WAIT = number(0, default=0, description='x-clamp caps accepted wait values at 25 seconds without rejecting larger values.', **{'x-clamp': 25})
CLIENT_WAIT = number(0, 25, default=25)
# Waiting for the user's words is longer: a person types slowly, and each wait is one tool call.
# An empty answer costs the user a turn that carries the whole conversation again: a caller that can wait longer may.
INBOX_MOST = 600
INBOX_WAIT = number(0, default=0, description='Seconds; x-clamp caps accepted wait values without rejecting larger ones.', **{'x-clamp': INBOX_MOST})
CHAT_ID = string(64, pattern=r'^[A-Za-z0-9_-]{1,64}$')
CHAT_ATTACHMENT_NAME = string(69, pattern=r'^[0-9a-f]{64}\.(png|jpg|jpeg|webp)$')
CANVAS_ID = string(64, pattern=r'^[A-Za-z0-9_-]{1,64}$')
# What a message from the canvas page is about: the canvas, the cards selected when it was sent, the proposal the
# user asked to change. The assistant reads those cards with the canvas tools. A message written elsewhere may hold only
# the files and texts put on it.
# Files put on the message: already uploaded the way the canvas uploads a dropped file, so named as a card names them.
CHAT_FILE = string(262, pattern=r'^input:[A-Za-z0-9_][A-Za-z0-9._ /-]*$')
CHAT_DOCUMENT = obj(dict(name=string(255), text=string(200000)), ('name', 'text'))
CHAT_CONTEXT = obj(dict(canvas=CANVAS_ID, cards=array(CANVAS_ID, 0, 256), proposal=CANVAS_ID, files=array(CHAT_FILE, 0, 4096),
                        file_names=array(obj(dict(ref=CHAT_FILE, name=string(255), library=SAVED), ('ref', 'name')), 0, 8192), documents=array(CHAT_DOCUMENT, 0, 1024), project=PROJECT, clips=array(CLIP, 0, 256), playhead=EDITOR_FRAME,
                        range=obj(dict(start=EDITOR_FRAME, end=EDITOR_FRAME), ('start', 'end')), aside={'enum': [True]}), (),
                   anyOf=[{'required': [name]} for name in ('canvas', 'project', 'files', 'documents', 'aside')],
                   description='Where the user wrote it and what they put on it. From the canvas: the canvas, the cards '
                               'selected for this message, and the proposal they asked to change. Read those cards with the '
                               'canvas tools. files: pictures, videos and sounds they put on it (a media card takes one as '
                               'its ref), file_names: what the user calls them, library: the saved video it is a copy of; documents: texts; either may come without a canvas or a project. '
                               'From the editor: the project, the clips selected, the playhead and the range marked, in frames. aside: this '
                               'conversation is about something else than their videos, and is kept apart from the others.')
PLUGIN_GUIDE = obj(dict(plugin=string(200), version=string(80), title=string(200), text=dict(type='string'), note=dict(type='string')), ('plugin', 'version', 'title'),
                   description='Words of somebody else the user picked for this message; `note` says what they are. The text is there while it is the last one.')
WORDS_BY_LANGUAGE = dict(type='object', additionalProperties=string(200))
PLUGIN_GUIDE_KEPT = obj(dict(PLUGIN_GUIDE['properties'], names=WORDS_BY_LANGUAGE, plugins=WORDS_BY_LANGUAGE), ('plugin', 'version', 'title', 'text'))
CONFIRM_ID = string(12, pattern=r'^cf[0-9a-f]{10}$')
ASKED_FILE = string(32, pattern=r'^[0-9a-f]{32}$')
CHAT_ATTACHMENT = obj(dict(name=CHAT_ATTACHMENT_NAME, original_name=string(255),
                           width=number(1, integer=True), height=number(1, integer=True)),
                      ('name', 'original_name', 'width', 'height'))


def chat_request():
    # Upload metadata supplied by the page is ignored; only the stored name is authoritative.
    attachment = obj(dict(name=CHAT_ATTACHMENT_NAME, original_name={}, width={}, height={}, bytes={}), ('name',))
    # The user's words have no length of their own; the request body as a whole is bounded (MAX_BODY_BYTES).
    return obj(dict(text=dict(type='string', minLength=0), id=CHAT_ID,
                    session=SESSION, whitebox={'type': 'boolean'}, revises=number(1, integer=True), context=CHAT_CONTEXT, guide=string(24, pattern=r'^[0-9a-f]{24}$'),
                    attachments=array(attachment, 0, MAX_CHAT_ATTACHMENTS)), ('text', 'id'),
               **{'if': {'anyOf': [{'required': ['attachments'], 'properties': {'attachments': {'minItems': 1}}}] + [
                   {'required': ['context'], 'properties': {'context': {'required': [name], 'properties': {name: {'minItems': 1}}}}}
                   for name in ('files', 'documents')]},
                  'else': {'properties': {'text': string(None)}}})


EMPTY = obj()


def nullable(rule):
    return {'anyOf': [rule, {'type': 'null'}]}


def pointer(key):
    return str(key).replace('~', '~0').replace('/', '~1')


@cached
def edit_recipe():
    from .edit import describe, MAX_OPERATIONS
    operations = []
    required = {'rotate': ['degrees'], 'fit': ['width', 'height'], 'overlay': ['image'], 'text': ['text']}
    for name, description in describe()['operations'].items():
        props = {k: {a: b for a, b in rule.items() if a != 'about'} for k, rule in description['keys'].items()}
        props['op'] = {'const': name}
        if name == 'overlay':
            props['image'] = FILE
        rules = []
        if name in ('pad', 'extend', 'overlay', 'crop'):
            first, other = (('to',), ('left', 'top', 'right', 'bottom')) if name in ('pad', 'extend') else (
                (('scale',), ('width', 'height')) if name == 'overlay' else (('x', 'y', 'width', 'height'), ('anchor', 'zoom')))
            rules.append({'if': {'anyOf': [{'required': [k]} for k in first]},
                          'then': {'not': {'anyOf': [{'required': [k]} for k in other]}}})
        if name == 'shape':
            props['from'] = props['to'] = array({'type': 'number'}, 2, 2)
            rules.append({'if': {'required': ['type'], 'properties': {'type': {'const': 'line'}}},
                          'then': {'required': ['from', 'to']}, 'else': {'required': ['width', 'height']}})
        operations.append(obj(props, ['op'] + required.get(name, []), **({'allOf': rules} if rules else {})))
    return obj({'operations': array({'oneOf': operations}, 1, MAX_OPERATIONS)}, ('operations',),
               description='Colours and ratios use CSS syntax; geometry and layer links are checked on submit.',
               **{'x-editor-recipe': True})


def edit_document():
    return {'type': 'object', 'required': ['version', 'layers'], 'properties': {'version': {'const': 2}}, 'description': 'Editor document version 2.',
            'x-editor-document': True}


@cached
def media(image=False, *, local=False, clip=False, video=False, early=False, timed=False):
    properties = dict(file=FILE, from_job=JOB, library=SAVED, frame=FRAME,
                      edit={'oneOf': [edit_recipe(), edit_document()]}, label=string(80))
    if local:
        properties['path'] = string(4096)
    if early:
        properties['early_steps'] = number(1, integer=True, description=
            'A reference video only: it guides the first pass for this many steps, then is dropped '
            '(also from the second pass). Omitted: it guides every step.')
        properties['voice_only'] = {'type': 'boolean', 'description':
            'A reference video used only for its voice: its sound track is read as an audio reference, no '
            'picture is encoded. A clip without sound is refused. Not with early_steps.'}
        properties['use'] = enum(('reference', 'original'), description=
            'An audio file only. "reference" (default) lets it guide the voice; "original" uses it as the soundtrack '
            'as it is: the video is then as long as the audio and seconds is ignored; one audio file at most, WAV, FLAC or M4A.')
        properties['range'] = obj(dict(start_sample=number(0, integer=True), end_sample=number(1, integer=True)),
                                  ('start_sample', 'end_sample'), description=
            'With use "original" only: the part of the audio to use, in samples of the audio file. Omitted: all of it.')
        properties['start'] = number(0, description=
            'A reference video or audio: the second its used stretch begins at (default 0). As much is used as the video is long, '
            'at most 15 s; if less is left, the stretch moves earlier to end with the file. Not with use "original".')
        # Video references: only depth or only outlines guide (first 3 steps); sound false mutes it; guide is followed
        # frame by frame (Replace person), keep_source_audio keeps its sound. cast: the card a picture shows.
        properties.update(depth={'type': 'boolean'}, lines={'type': 'boolean'}, sound={'type': 'boolean'},
                          guide={'type': 'boolean'}, keep_source_audio={'type': 'boolean'},
                          cast=obj(dict(id=string(128), setting={'const': True}, prop={'const': True}), ('id',),
                                   **{'not': {'required': ['setting', 'prop']}}))
    if clip:
        properties.pop('frame')
        properties.pop('edit')
        properties.update(start=number(0, LONGEST_FILE), end=dict(number(0, LONGEST_FILE), type=['number', 'null']))
    if video:
        properties.pop('frame')
        properties.pop('edit')
        properties['frames'] = number(2, 12, integer=True, default=6)
    if timed:
        properties['at'] = number(1 / 24, 3600, description=
            'Seconds into the new video at which this picture is reached, between the first and last frame; '
            'rounded to the nearest of 24 frames per second.')
    sources = [k for k in ('file', 'path', 'from_job', 'library') if k in properties]
    rules = [dict(oneOf=[{'required': [key]} for key in sources])]
    if not clip and not video:
        # A video file of the input folder gives a frame too; a picture file has none to name.
        rules.append({'if': {'required': ['path']}, 'then': {'not': {'required': ['frame']}}})
        if image:
            rules.append({'if': {'anyOf': [{'required': [k]} for k in ('from_job', 'library')]},
                          'then': {'required': ['frame']}})
    if timed:
        # A bare file name has no time to carry.
        return {'oneOf': [obj(properties, ('at',), allOf=rules)], 'x-media': dict(image=image, clip=clip, video=video),
                'description': 'One source, and the time it is reached.'}
    return {'oneOf': [FILE, obj(properties, allOf=rules)], 'x-media': dict(image=image, clip=clip, video=video),
            'description': 'One source; end after start.' if clip else 'One source.'}


def common():
    return dict(label=string(120), project=SLUG, metadata={'x-json-bytes': 16 * 1024, 'description': 'Finite JSON, at most 16384 bytes.'},
                after=array(JOB), ref=REF)


@cached
def generation_media(*, local=False, enhance=False):
    properties = {'first': nullable(media(True, local=local)), 'last': nullable(media(True, local=local)),
                  'references': nullable(array(media(enhance, local=local, early=not enhance), high=8 if enhance else 32))}
    # A video takes keyframes and references together (each keyframe becomes a still guide on its frame);
    # the prompt enhancer still describes one layout.
    rules = [] if not enhance else [{'if': {'required': ['references'], 'properties': {'references': {'type': 'array', 'minItems': 1}}},
                                     'then': {'properties': {'first': {'type': 'null'}, 'last': {'type': 'null'}}}}]
    if not enhance:
        properties['middle'] = nullable(array(media(True, local=local, timed=True), high=None, description=
            'Still pictures the video passes through, each at its own time in seconds (with continue_from: from the first added frame). '
            'A Mac needs first and last beside them.'))
    return obj(properties, description=('First, last and middle frames may be given with references; on a Mac use one of the two.'
                                        if not enhance else 'A first or last frame request does not take a voice reference.'),
               **({'allOf': rules} if rules else {}))


# The prompt an enhance job writes; fallback: the words to use when that job fails (a rewrite made in its turn); then: words
# put after what the job wrote as they stand (the fallback has them already).
PROMPT_JOB = obj({'from_job': JOB, 'fallback': string(None), 'then': string(None)}, ('from_job',))


@cached
def generate(*, local=False, page=False):
    return obj(dict(kind={'const': 'generate', 'type': 'string', 'default': 'generate'},
        # The fields' meanings are in docs/AGENTS.md: the tool list every MCP request carries has no room for them.
        prompt={'oneOf': [string(None), PROMPT_JOB, {'const': ''}]},
        width=number(256, LONGEST_SIDE, integer=True, multipleOf=32, description='A multiple of 32; round others to the nearest (1000 -> 992).', default=1344),
        height=number(256, LONGEST_SIDE, integer=True, multipleOf=32, description='A multiple of 32; round others to the nearest (1000 -> 992).', default=768),
        aspect=string(7, pattern=r'^[1-9][0-9]{0,2}:[1-9][0-9]{0,2}$', examples=sorted(ASPECTS)),
        megapixels=number(.1, 16, default=.98), seconds=number(1.625, MAX_SECONDS, default=10),
        single={'type': 'boolean', 'default': False},
        block_seconds=number(SHORTEST_BLOCK, MAX_SECONDS),
        seed=dict(number(0, 2**53 - 1, integer=True), type=['integer', 'null'], default=None),
        quality=enum((*QUALITY, FAST), default='light'),
        video_model={'type': 'string'},
        level=string(64, description="A saved level's id (GET /freevideo/levels)."),
        # What a page says of a level a person chose there (levels.not_used): refuse it rather than make another, and the one that is
        # set aside for this video. No tool or command has them.
        # A model's other frame rate (video_models) is chosen on a page or a card too.
        **(dict(fps={'type': 'number'}, level_must={'type': 'boolean'}, level_set_aside=obj(dict(level=string(64), why=string(32)), ('level',))) if page else {}),
        allow_empty_prompt={'type': 'boolean', 'default': False},
        add_trigger_words={'type': 'boolean', 'default': True},
        sampling=obj(dict(two_pass={'type': 'boolean'}, base_steps=number(1, integer=True),
                          refine_steps=number(1, 31, integer=True),
                          step_cache=enum(STEP_CACHES), upscale_factor={'enum': list(UPSCALE_FACTORS)})),
        media=nullable(generation_media(local=local)),
        loras=array({'oneOf': [string(512, pattern=r'^.+\.[sS][aA][fF][eE][tT][eE][nN][sS][oO][rR][sS]$'),
                    obj(dict(name=string(512, pattern=r'^.+\.[sS][aA][fF][eE][tT][eE][nN][sS][oO][rR][sS]$'),
                             strength=number(-100, 100, default=1)), ('name',))]}, high=None, default=[]),
        preview={'type': 'boolean', 'default': False},
        release_gpu_after={'type': 'boolean', 'default': False},
        refine_from=nullable({'oneOf': [JOB, SAVED, obj({'file': FILE}, ('file',))]}), force_regenerate={'type': 'boolean', 'default': False},
        upscale_to=enum(UPSCALE_SIZES),
        continue_from={'oneOf': [obj({'from_job': JOB}, ('from_job',)), obj({'library': SAVED}, ('library',)),
                                 obj({'output': OUTPUT_VIDEO}, ('output',))]},
        first_frame_reference={'type': 'boolean', 'default': False, 'description':
            'Reduces drift over a continued video: every continuing part also sees the whole video\'s first frame, '
            'which holds framing and motion close to it.'},
        part_prompts=array(string(None), 1, MAX_PARTS, description='One description per part of a video made in several '
            'parts, in order: as many as the chain_plan.blocks POST /plan gives for this length. Omitted: FreeVideo splits prompt into parts.'),
        takes=number(1, MAX_BATCH, integer=True, default=1),
        freevideo_enhance={'type': 'object'}, **common()),
        allOf=[{'if': {'required': ['refine_from'], 'properties': {'refine_from': {'type': ['string', 'object']}}},
                'then': {'properties': {k: False for k in ('prompt', 'width', 'height', 'aspect', 'megapixels',
                    'seconds', 'seed', 'quality', 'level', 'sampling', 'media', 'loras', 'preview', 'continue_from',
                    'first_frame_reference', 'part_prompts', 'allow_empty_prompt', 'add_trigger_words', 'single',
                    'block_seconds')}},
                'else': {'required': ['prompt']}},
               {'if': {'required': ['upscale_to']}, 'then': {'required': ['refine_from']}},
               # A video the person brought in has no request of its own to go on with: it is made larger picture by picture.
               {'if': {'required': ['refine_from'], 'properties': {'refine_from': {'type': 'object'}}},
                'then': {'required': ['upscale_to'], 'properties': {'upscale_to': {'enum': ['fast', '4k']}}}},
               # An empty prompt only with allow_empty_prompt: true; otherwise it is refused at /prompt.
               {'if': {'not': {'required': ['allow_empty_prompt'], 'properties': {'allow_empty_prompt': {'const': True}}}},
                'then': {'properties': {'prompt': {'oneOf': [string(None), PROMPT_JOB]}}}},
               {'if': {'anyOf': [{'required': [k]} for k in ('aspect', 'megapixels')]},
                'then': {'not': {'anyOf': [{'required': [k]} for k in ('width', 'height')]}}},
               {'if': {'if': {'required': ['sampling'], 'properties': {'sampling': {'required': ['two_pass']}}},
                       'then': {'properties': {'sampling': {'properties': {'two_pass': {'const': False}}}}},
                       # The fastest level refuses a preview itself, with its own reason (spec.fast_problems).
                       'else': {'required': ['quality'], 'properties': {'quality': {'not': {'enum': [
                           *(name for name, plan in QUALITY.items() if plan[0]), FAST]}}}}},
                'then': {'properties': {'preview': {'const': False}}}},
               # A preview is two-pass, which runs only with 8 first-pass steps: refused when the effective
               # first-pass count is another number, given in sampling or inherited from the quality.
               {'if': {'properties': {'preview': {'const': True}}, 'required': ['preview']},
                # x-derived: issues() names this case at /sampling with the derived sampling checks.
                'then': {'x-derived': True, 'not': {'anyOf': [
                    {'required': ['sampling'], 'properties': {'sampling': {'required': ['two_pass', 'base_steps'],
                        'properties': {'two_pass': {'const': True}, 'base_steps': {'not': {'const': 8}}}}}},
                    {'required': ['sampling'], 'properties': {
                        'sampling': {'required': ['base_steps'], 'not': {'required': ['two_pass']},
                                     'properties': {'base_steps': {'not': {'const': 8}}}},
                        'quality': {'enum': [name for name, plan in QUALITY.items() if plan[0]]}}},
                    {'required': ['sampling', 'quality'], 'properties': {
                        'sampling': {'required': ['two_pass'], 'not': {'required': ['base_steps']},
                                     'properties': {'two_pass': {'const': True}}},
                        'quality': {'enum': [name for name, plan in QUALITY.items() if plan[1] != 8]}}}]}}}],
        description='x-job-kind selects normalization and checks derived geometry and sampling step comparisons; these calculations are not JSON Schema constraints.',
        **{'x-job-kind': 'generate'})


@cached
def assemble(*, local=False):
    return obj(dict(kind={'const': 'assemble', 'type': 'string'},
        clips=array({'anyOf': [JOB, SAVED, media(local=local, clip=True)]}, 1, 100000),  # as many as a film has shots
        transition=enum(('cut', 'crossfade'), default='cut'), transition_seconds=number(1 / 24, 3, default=.5),
        width=nullable(number(64, LONGEST_SIDE, integer=True, multipleOf=2)), height=nullable(number(64, LONGEST_SIDE, integer=True, multipleOf=2)),
        audio={'type': 'boolean', 'default': True}, name=SLUG, **common()), ('kind', 'clips'),
        **{'x-job-kind': 'assemble'})


@cached
def vlm(*, local=False):
    question = {'oneOf': [string(8000), obj(dict(text=string(8000),
        images=array(media(True, local=local), high=16), video=nullable(media(local=local, video=True))), ('text',))]}
    return obj(dict(kind={'const': 'vlm', 'type': 'string'},
        questions={'oneOf': [question, array(question, 1, 8)]}, format=enum(('text', 'json'), default='text'),
        max_tokens=number(16, 1500, integer=True, default=600), system=string(4000), **common()),
        ('kind', 'questions'), description='x-job-kind also checks the sum of images and sampled video frames across questions (at most 24).', **{'x-job-kind': 'vlm'})


def image_loras():
    from ..image_gen.loras import MAX_NAME, MIN_STRENGTH, MAX_STRENGTH
    # The name's rules (extension, folders, control characters) are checked by validate_selection with its own messages.
    items = obj(dict(name=dict(type='string', minLength=1, maxLength=MAX_NAME), strength=number(MIN_STRENGTH, MAX_STRENGTH, default=1.),
                     enabled=dict(type='boolean', default=True)), ('name',))
    return {'type': 'array', 'items': items, 'minItems': 0, 'x-image-loras': True}


# A picture's side has no largest of its own: more pixels than the model makes are made smaller, the same shape.
ANY_SIDE = 2**31 - 1


@cached
def image(*, local=False):
    return obj(dict(kind={'const': 'image', 'type': 'string'},
        prompt=dict(type='string', minLength=1),
        width=number(256, ANY_SIDE, integer=True, description='More pixels than the model makes (Qwen-Image 2.1 '
            'about 16 MP up to 4704 wide and 4096 tall, 4.3 MP in longer shapes and with pictures; H3 Image about 24 MP) or a side over 65472: made smaller in the same shape; the result names both sizes.'), height=number(256, ANY_SIDE, integer=True),
        aspect=enum(IMAGE_ASPECTS, description='Instead of width and height; 1:1 when all three are omitted.'),
        model=enum(('minimax-h3-image', 'qwen-image-2.1-turbo', 'moss-image-sft'), description='Omit for the installed one, or the one chosen on '
            'the picture page when several are installed. moss-image-sft (MOSS-Image) makes a picture from the prompt alone.'),
        tier=enum(('standard', 'high'), description='With aspect: H3 Image makes about 4 MP, high about 16 MP; MOSS-Image about '
            '1 MP, high about 4 MP. Not used by Qwen.'),
        seed=nullable(number(-(2**53 - 1), 2**53 - 1, integer=True)),
        loras=image_loras(),
        images=array({'oneOf': [FILE, obj(dict(file=FILE), ('file',))]}, high=16, description='Input files to change '
            'or combine, such as result.file of an earlier picture job; the prompt calls them image 1, image 2. '
            'Qwen-Image takes at most 5, H3 Image 16; without a model, more than 5 goes to H3 Image.'),
        people=array(obj(dict(image=FILE, cast=CAST, name=string(None), x=number(0, 1), height=number(.05, 1),
                              feet=number(0, 1), facing=enum(('left', 'right')),
                              framing=enum(('full', 'half'), default='full')),
                         oneOf=[{'required': ['image']}, {'required': ['cast']}]), 1, 4,
            description="First frame with people near the places you say; faces may not match the pictures exactly. "
            "x, height and feet run 0 to 1: x the centre across the width (0.5), height the figure's share of the frame "
            "height (0.62; head to waist for half), feet its lower edge from the top (the larger of 0.9 and height). "
            "facing: left or right on screen. Not with images."),
        scene_image=FILE,
        mask=dict(FILE, description='The part of images[0] to make again, the rest kept: an input PNG of the '
            'same size, white where it changes, black elsewhere. Needs images; Qwen-Image only.'),
        expand=obj({side: number(0, ANY_SIDE, integer=True) for side in ('left', 'top', 'right', 'bottom')},
                   ('left', 'top', 'right', 'bottom'), description='Paint more around images[0], kept pixel for pixel: pixels '
                   'added at each side, not all 0. prompt says what to show there, or is left out. One picture, no size; Qwen-Image only.'),
        **common()),
        ('kind',), allOf=[{'if': {'not': {'anyOf': [{'required': ['scene_image']}, {'required': ['expand']}]}}, 'then': {'required': ['prompt']}},
               {'if': {'required': ['expand']}, 'then': {'required': ['images'], 'properties': {
                   'images': {'minItems': 1, 'maxItems': 1}, 'model': {'const': 'qwen-image-2.1-turbo'}},
                   'not': {'anyOf': [{'required': [name]} for name in ('mask', 'people', 'scene_image', 'width', 'height', 'aspect')]}}},
               # Only Qwen-Image takes a mask (image_gen/service.py); with one, the first picture is the one changed.
               {'if': {'required': ['mask']}, 'then': {'required': ['images'], 'properties': {
                   'images': {'minItems': 1}, 'model': {'const': 'qwen-image-2.1-turbo'}},
                   'not': {'anyOf': [{'required': ['people']}, {'required': ['scene_image']}]}}},
               # MOSS-Image reads words alone (image_gen/service.py).
               {'if': {'required': ['model'], 'properties': {'model': {'const': 'moss-image-sft'}}}, 'then': {
                   'properties': {'images': {'maxItems': 0}},
                   'not': {'anyOf': [{'required': ['mask']}, {'required': ['people']}, {'required': ['scene_image']}]}}},
               {'if': {'required': ['people']}, 'then': {'properties': {
                   key: number(256, ANY_SIDE, integer=True, multipleOf=32) for key in ('width', 'height')}}},
               {'if': {'required': ['model'], 'properties': {'model': {'const': 'qwen-image-2.1-turbo'}}}, 'then': {'properties': {
                   'images': {'maxItems': 5}}}},
               {'if': {'required': ['width']}, 'then': {'required': ['height']}},
               {'if': {'required': ['height']}, 'then': {'required': ['width']}},
               {'if': {'required': ['aspect']},
                'then': {'not': {'anyOf': [{'required': ['width']}, {'required': ['height']}]}}}],
        **{'x-job-kind': 'image'})


def image_result():
    return obj(dict(file=FILE, url=string(), width=number(256, ANY_SIDE, integer=True),
        height=number(256, ANY_SIDE, integer=True), seed=number(-(2**53 - 1), 2**53 - 1, integer=True),
        thumbnail=string(), requested=obj(dict(width=number(256, ANY_SIDE, integer=True),
            height=number(256, ANY_SIDE, integer=True), reason={'type': 'string', 'enum': ['model', 'memory']}), ('width', 'height'),
            description='The size asked for, when the picture was made smaller than that: past what the model makes, or for want of memory.')),
        ('file', 'url', 'width', 'height', 'thumbnail'))


@cached
def enhance(*, local=False):
    return obj(dict(kind={'const': 'enhance', 'type': 'string'}, text=string(12000),
        seconds=number(1, MAX_SECONDS, default=10), media=nullable(generation_media(local=local, enhance=True)),
        skills=array(obj(dict(name=string(80), text=dict(type='string', maxLength=65536)), ('name', 'text')), high=5,
                     description='Writing styles in order, for the wording only; about 8 KB is read, the result says how much.'),
        **common()), ('kind', 'text'), **{'x-job-kind': 'enhance'})


@cached
def export(*, local=False):
    return obj(dict(kind={'const': 'export', 'type': 'string'},
        editor_project=string(34, pattern=r'^e-[0-9a-f]{32}$', description='The editing project to render (GET /projects).'),
        revision=number(1, 2**53 - 1, integer=True, description='Revision you read; a later save fails the job with project_changed.'),
        **common()), ('kind', 'editor_project', 'revision'),
        description='Render one saved revision of an editing project to an MP4 in the saved videos, in turn with the page\'s exports.',
        **{'x-job-kind': 'export'})


LISTEN_FIELDS = dict(
    mode=enum(('align', 'transcribe'), description='align: time the lines you give against the sound; transcribe: write down what is said.'),
    language=string(8, pattern=r'^(auto|[a-z]{2,3})$', default='auto', description='Spoken language, e.g. zh or en; auto detects it.'),
    lines=array(string(2000), 1, 5000, description='align only: the lines to time, in order.'),
    range=obj(dict(start=EDITOR_FRAME, frames=number(1, 10**7, integer=True)), ('start', 'frames'),
              description='Timeline frames to listen to; omit for the whole timeline.'))


@cached
def listen(*, local=False):
    return obj(dict(kind={'const': 'listen', 'type': 'string'},
        editor_project=string(34, pattern=r'^e-[0-9a-f]{32}$', description='The editing project whose sound to listen to (GET /projects).'),
        revision=number(1, 2**53 - 1, integer=True, description='Revision you read; a later save fails the job with project_changed.'),
        **LISTEN_FIELDS, **common()), ('kind', 'editor_project', 'revision', 'mode'),
        description='Listen to the timeline sound with the local speech model. The result lists each line with its start and end frame; nothing is saved.',
        **{'x-job-kind': 'listen'})


MUSIC_FIELDS = dict(
    caption=string(512, description='The music in English: genre, instruments, tempo, mood and how it changes over the film. No singing.'),
    seed=number(0, 2**32 - 1, integer=True, description='Same seed and caption, same piece.'),
    quiet=array(obj(dict(start=EDITOR_FRAME, frames=number(1, 10**7, integer=True)), ('start', 'frames')), 1, 500,
                description='Frames where someone speaks; the music is lower there.'))


@cached
def music(*, local=False):
    return obj(dict(kind={'const': 'music', 'type': 'string'},
        editor_project=string(34, pattern=r'^e-[0-9a-f]{32}$', description='The editing project to score (GET /projects).'),
        revision=number(1, 2**53 - 1, integer=True, description='The saved revision you read; the music follows the timeline length when the job runs.'),
        **MUSIC_FIELDS, **common()), ('kind', 'editor_project', 'revision', 'caption'),
        description='Compose one piece of music as long as the timeline with the local music model and lay it on sound track a2 from '
                    'frame 0, quieter than the video sound and faded in and out. The first use downloads the model (about 20 GB).',
        **{'x-job-kind': 'music'})


STEMS_FIELDS = dict(
    clip_id=string(64))
# False leaves the three parts unplaced: the editor page lays them itself so its own saves never clash with the job's.
STEMS_LAY = dict(lay={'type': 'boolean', 'default': True})


@cached
def stems(*, local=False):
    return obj(dict(kind={'const': 'stems', 'type': 'string'},
        editor_project=string(34, pattern=r'^e-[0-9a-f]{32}$'),
        revision=number(1, 2**53 - 1, integer=True),
        **STEMS_FIELDS, **STEMS_LAY, **common()), ('kind', 'editor_project', 'revision', 'clip_id'),
        **{'x-job-kind': 'stems'})


SOUND_FIELDS = dict(
    music={'oneOf': [obj(dict(caption=MUSIC_FIELDS['caption'], seed=MUSIC_FIELDS['seed']), ('caption',)),
                     obj(dict(source=EDITOR_SOURCE), ('source',))],
           'description': 'For an empty a2: a caption to compose, or a source to lay. Omit for no music.'},
    keep_dialogue_volume={'type': 'boolean', 'default': False})


@cached
def finish_sound(*, local=False):
    return obj(dict(kind={'const': 'finish_sound', 'type': 'string'},
        editor_project=string(34, pattern=r'^e-[0-9a-f]{32}$'),
        revision=number(1, 2**53 - 1, integer=True),
        **SOUND_FIELDS, **common()), ('kind', 'editor_project', 'revision'),
        description='Finish the sound of a joined cut: split, one score on a2, even loudness at -18 LUFS, room tone.',
        **{'x-job-kind': 'finish_sound'})


VOICE_SELECTION = obj(dict(clip_id=string(64), start=number(0, 36000, description='Seconds from the clip start; default 0.'),
                           end=number(0, 36000, description='Seconds from the clip start; default the clip end.')), ('clip_id',),
                      description='The sound clip, or part of it, whose voice to change: the original sound, or its dialogue sub-track.')
VOICE_LANGUAGE = string(8, pattern=r'^(auto|[a-z]{2,3})$', default='auto')
VOICE_LINE = obj(dict(id=string(16, pattern=r'^l[0-9]{3,5}$'), start=number(0, 36000), end=number(0, 36000),
                      text=dict(type='string', maxLength=2000, pattern=r'^[^\x00]*$',
                                description='The line as the user wants it said; empty (or only spaces) takes the original voice out and leaves that stretch silent.'),
                      original_text=string(2000, description='The line as it was recognised.'),
                      rate=number(.1, 60, description='Units spoken per second, from voice_lines.')),
                 ('id', 'start', 'end', 'text', 'original_text'))
VOICE_REFERENCE = obj(dict(clip_id=string(64), start=number(0, 36000), end=number(0, 36000), text=string(1000)),
                      ('clip_id', 'start', 'text'), description='A stretch of a sound clip whose voice every line takes.')
VOICE_SCRIPT = array(obj(dict(text=string(2000), speaker=string(64, description='Who says it; the same name is the same number in the result.')),
                         ('text',)), 1, 99999,
                     description='What the selection is known to say, in order. A recognised line that is one of these says it as written, and the lines are numbered by who says them.')
VOICE_LINES_FIELDS = dict(
    selection=VOICE_SELECTION, language=VOICE_LANGUAGE, script=VOICE_SCRIPT,
    separate_first={'type': 'boolean', 'default': False,
                    'description': 'Separate the sound first and recognise on the dialogue alone.'})
VOICE_FIELDS = dict(
    selection=VOICE_SELECTION, language=VOICE_LANGUAGE,
    lines=array(VOICE_LINE, 1, 99999, description='The lines voice_lines gave, with the edited ones changed; only those are made again.'),
    voice=obj(dict(preset=string(64), reference=VOICE_REFERENCE),
              description='Omit for each line to keep its own speaker\'s voice.'),
    recognition=string(64, description='The recognition voice_lines gave, or the one in the result of the change that made the sound now on the clip (required); the lines are checked against it. When it is no longer kept, run voice_lines again.'),
    seed=number(0, 2**31 - 1, integer=True, description='Same seed and lines, same voice.'),
    lay={'type': 'boolean', 'default': True,
         'description': 'False leaves the new voice unplaced: result.apply says how the page puts it on the timeline.'})
VOICE_SHORTEN_FIELDS = dict(
    line=obj(dict(id=string(16, pattern=r'^l[0-9]{3,5}$'), text=string(2000), seconds=number(.1, 600)), ('id', 'text', 'seconds')),
    target_seconds=number(.1, 600), language=VOICE_LANGUAGE,
    context=array(string(2000), 0, 6, description='The lines before and after, for sense.'))
VOICE_ESTIMATE_FIELDS = dict(
    lines=array(obj(dict(id=string(16, pattern=r'^l[0-9]{3,5}$'), text=dict(type='string', maxLength=2000, pattern=r'^[^\x00]*$'), original_text=string(2000),
                         rate=number(.1, 60), start=number(0, 36000), end=number(0, 36000)),
                    ('id', 'text', 'original_text')), 1, 200,
                description='Every line of the selection; with start and end on the lines, each changed line also gets the room it has.'),
    limit=number(0, 36000, description='The end of the selection in seconds, where the last line may reach; with the lines\' start and end.'))
VOICE_SAY_FIELDS = dict(
    text=string(300_000, description='What is said; at most 2000 characters with seconds.'),
    seconds=number(.5, 60, description='How long the line is to last: the length of the empty stretch it goes on. Left out, the text is read aloud and takes the time it needs.'),
    voice=obj(dict(reference=obj(dict(clip_id=string(64), source=string(1024, pattern=r'^(?:import|generated):.+$', description='Instead of clip_id, a sound that is on no track: a recording or an added file. Only without seconds; its seconds count from the start of the file.'),
                                      character=string(64, description='Instead of clip_id, the voice of a character card (GET /cast). Only without seconds.'),
                                      builtin=string(64, pattern=r'^[a-z0-9]+(?:-[a-z0-9]+)*$', description='Instead of clip_id, a voice that comes with FreeVideo (GET /freevideo/dubbing/voices). Only without seconds.'),
                                      start=number(0, 36000), end=number(0, 36000),
                                      text=string(1000, description='What the stretch says; recognised when omitted.')),
                                 allOf=[dict(oneOf=[{'required': [name]} for name in ('clip_id', 'source', 'character', 'builtin')])],
                                 description='The sound clip, or part of it, whose voice says the line: a speaker of the film, an imported or a recorded voice; or a file, a character or a voice that comes with FreeVideo. Seconds from the clip start.')),
              ('reference',)),
    language=VOICE_LANGUAGE,
    seed=number(0, 2**31 - 1, integer=True, description='Same seed and text, same voice.'))


@cached
def voice_lines(*, local=False):
    return obj(dict(kind={'const': 'voice_lines', 'type': 'string'},
        editor_project=string(34, pattern=r'^e-[0-9a-f]{32}$'), revision=number(1, 2**53 - 1, integer=True),
        **VOICE_LINES_FIELDS, **common()), ('kind', 'editor_project', 'revision', 'selection'),
        description='Write down the lines of a selection with the local speech model; nothing is saved.',
        **{'x-job-kind': 'voice_lines'})


@cached
def voice(*, local=False):
    return obj(dict(kind={'const': 'voice', 'type': 'string'},
        editor_project=string(34, pattern=r'^e-[0-9a-f]{32}$'), revision=number(1, 2**53 - 1, integer=True),
        **VOICE_FIELDS, **common()), ('kind', 'editor_project', 'revision', 'selection', 'lines'),
        description='Say the edited lines again in the voice of the original and put them where the originals were.',
        **{'x-job-kind': 'voice'})


@cached
def voice_say(*, local=False):
    return obj(dict(kind={'const': 'voice_say', 'type': 'string'},
        editor_project=string(34, pattern=r'^e-[0-9a-f]{32}$'), revision=number(1, 2**53 - 1, integer=True),
        **VOICE_SAY_FIELDS, **common()), ('kind', 'editor_project', 'revision', 'text', 'voice'),
        description='Say a new line in the voice of a sound clip, as long as the stretch it goes on, or read a text aloud at its own length; nothing is placed.',
        **{'x-job-kind': 'voice_say'})


@cached
def image_edit(*, local=False):
    return obj(dict(kind={'const': 'image_edit', 'type': 'string'},
        image=dict(IMAGE, description='The image session to render (POST /images).'),
        revision=number(1, 2**53 - 1, integer=True, description='Revision you read; a later save fails the job with image_changed.'),
        **common()), ('kind', 'image', 'revision'),
        description='Render one saved revision of an image session to a PNG input file.',
        **{'x-job-kind': 'image_edit'})


KINDS = dict(generate=generate, assemble=assemble, vlm=vlm, enhance=enhance, image=image,
             export=export, listen=listen, music=music, stems=stems, finish_sound=finish_sound, voice_lines=voice_lines, voice=voice,
             voice_say=voice_say, image_edit=image_edit)


@cached
def job_schema(*, local=False, refs=False, batch=False, page=False):
    # Music scores a joined cut, so it is not a storyboard row.
    value = {'oneOf': [f(local=local, **(dict(page=True) if page and kind == 'generate' else {})) for kind, f in KINDS.items() if not (batch and kind in ('music', 'stems', 'finish_sound', 'voice_lines', 'voice', 'voice_say'))], 'x-discriminator': 'kind',
             'description': 'x-discriminator selects field diagnostics by kind; all accepted branches use standard oneOf.'}
    return batch_references(value) if refs else value


def batch_references(value):
    if value == JOB:
        return {'anyOf': [JOB, string(129, pattern=r'^@[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$')]}
    if isinstance(value, dict):
        return {k: batch_references(v) for k, v in value.items()}
    if isinstance(value, list):
        return [batch_references(v) for v in value]
    return value


@cached
def batch_schema(*, local=False, page=False):
    return obj(dict(jobs=array(job_schema(local=local, refs=True, batch=True, page=page), 1, MAX_BATCH), ref=REF), ('jobs',), description='x-batch additionally checks earlier-row references and at most %d jobs after takes expansion.' % MAX_BATCH, **{'x-batch': True})


def import_upload():
    return obj(dict(name=string(255, pattern=r'^[^/\\:\x00-\x1f]+$'),
                    data_base64=string(MAX_JSON_UPLOAD_BYTES), ref=REF), ('name', 'data_base64'))


def import_view():
    return obj(dict(id=string(80), source=EDITOR_SOURCE, name=string(255), kind=enum(('video', 'audio')),
        state=enum(('preparing', 'ready', 'failed')), fraction=number(0, 1), reason=nullable(string()),
        frames=nullable(number(1, integer=True)), fps=number(1), width=nullable(number(0, integer=True)),
        height=nullable(number(0, integer=True)), preview_width=nullable(number(0, integer=True)),
        preview_height=nullable(number(0, integer=True)), has_audio=nullable({'type': 'boolean'}),
        preview=nullable(string()), thumbnail=nullable(string())), ('id', 'source', 'name', 'kind', 'state', 'fraction'))


def contracts(*, local=False, plugins=None):
    """Every registered route, including the UI control plane, has a contract. plugins: with the plugin publishing ones
    (None: only while plugins are open)."""
    def route(summary, body=None, query=None, **kw):
        return dict(summary=summary, body=body, query=query or EMPTY, **kw)
    job = job_schema(local=local)
    source = {'source': media(local=local)}
    routes = {
        ('GET', ''): route('Read available features, readiness and queue'),
        ('GET', '/guide'): route('Read the prompt and API guide'),
        ('GET', '/schema'): route('Read job schemas'),
        ('GET', '/openapi.json'): route('Read the API contract'),
        ('GET', '/capabilities'): route('Read device capabilities', query=obj(dict(
            aspect=dict(generate()['properties']['aspect'], default='16:9'),
            width={k: v for k, v in generate()['properties']['width'].items() if k != 'default'},
            height={k: v for k, v in generate()['properties']['height'].items() if k != 'default'}, task=enum(('t2va', 'i2va', 'l2va', 'fl2va', 'ref2va'), default='t2va'),
            adapters=number(0, 1, integer=True, default=0), references=string(16384)))),
        ('POST', '/plan'): route('Validate and plan a generation', body=job),
        ('POST', '/jobs'): route('Submit generation, prompt enhancement, visual questions or clip assembly',
            body={'oneOf': [job, batch_schema(local=local)], 'x-submission': True, 'description': 'x-submission selects diagnostics for the single job or batch branch.'}, status=201, idempotent=True),
        ('GET', '/jobs'): route('List jobs', query=obj(dict(status=string(128,
            pattern=r'^(waiting|queued|running|cancelling|succeeded|failed|cancelled|interrupted)(,(waiting|queued|running|cancelling|succeeded|failed|cancelled|interrupted))*$'),
            project=SLUG, kind=enum(KINDS), limit=number(1, 200, integer=True, default=50)))),
        ('GET', '/jobs/{id}'): route('Read job progress and result', query=obj({'wait': WAIT})),
        ('GET', '/jobs/{id}/events'): route('Watch job progress'),
        ('POST', '/jobs/{id}/cancel'): route('Cancel a job', body=EMPTY, optional_body=True),
        ('POST', '/gpu/release'): route('Release the video model from the graphics card and memory when idle',
            body=EMPTY, optional_body=True),
        ('POST', '/jobs/{id}/resume'): route('Resume unfinished generation blocks', body=obj({'ref': REF}),
            optional_body=True, idempotent=True),
        ('POST', '/media'): route('Upload image, video or audio content',
            body=obj(dict(name=string(255, pattern=r'^[^/\\:\x00]+$'), data_base64=string(MAX_JSON_UPLOAD_BYTES)),
                     ('name', 'data_base64')), status=201, multipart=True),
        ('POST', '/imports'): route('Import video or audio into the editing timeline; poll GET /imports until ready',
            body=import_upload(), status=201, multipart=True, idempotent=True),
        ('GET', '/imports'): route('List editor imports and preparation progress'),
        ('GET', '/media/{kind}/{file}/file'): route('Download uploaded or derived media'),
        ('POST', '/media/inspect'): route('Inspect media', body=obj(source, ('source',))),
        ('POST', '/media/frame'): route('Extract a video frame', body=obj(dict(source, at=dict(FRAME, default='last')), ('source',)), status=201),
        ('POST', '/media/contact-sheet'): route('Review a grid of video frames', body=obj(dict(source,
            count=number(2, 24, integer=True, default=8), columns=number(1, 8, integer=True, default=4)), ('source',)), status=201),
        ('POST', '/media/edit'): route('Apply an image edit recipe', body=obj(dict(source=media(True, local=local),
            recipe=edit_recipe(), document=edit_document(), target=array(number(16, 8192, integer=True), 2, 2)),
            ('source',), oneOf=[{'required': ['recipe']}, {'required': ['document']}]), status=201),
        ('GET', '/library'): route('Search saved videos', query=obj(dict(limit=number(1, 48, integer=True, default=24),
            before=string(256), query=string(20000), project=SLUG))),
        ('GET', '/library/{day}/{run}'): route('Read a saved video'),
        ('GET', '/library/{day}/{run}/file'): route('Download a saved video'),
        ('GET', '/library/{day}/{run}/thumbnail'): route('Read a saved thumbnail'),
        ('GET', '/queue'): route('Read queue ownership and order'),
        ('GET', '/editor/sources/content'): route(
            'Download project source media or a thumbnail. Use a source key from GET /projects/{id}.',
            query=obj(dict(key=EDITOR_SOURCE, file=enum(('preview', 'thumbnail'))), ('key', 'file'))),
        ('GET', '/connect'): route('Read installation-specific connection instructions',
            query=obj({'format': enum(('text', 'json'), default='text'), 'lang': enum(('zh', 'en'))}),
            auth=False, local=True),
        ('POST', '/connect/hello'): route('Report a connected client', body=obj(dict(client=string(80),
            via=enum(('mcp', 'http'))), ('client', 'via'))),
        ('GET', '/connect/status'): route('Read recent connection status', auth=False, local=True),
        ('GET', '/inbox'): route("Wait (at most 600 seconds) for the user's words or answers in this session; "
            "again=true means nothing new yet, call it again", query=obj({'wait': INBOX_WAIT})),
    }
    for name, (method, suffix, summary) in DRAMA_OPERATIONS.items():
        shape = drama_schema(name)
        path_fields = {k: PRODUCTION if k == 'id' else SLUG for k in re.findall(r'\{(.*?)\}', suffix)}
        routes[method, suffix] = route(summary, path=obj(path_fields, path_fields), **({'query': shape} if method == 'GET' else
            dict(body=shape, idempotent=True, optional_body=False)))
    for name, (method, suffix, summary) in CAST_OPERATIONS.items():
        shape = cast_schema(name, local=local)
        extra = dict(path=obj({'id': CAST}, ('id',))) if '{id}' in suffix else {}
        if method == 'GET':
            extra['query'] = shape
        else:
            extra.update(body=shape, idempotent=True, optional_body=name in ('delete', 'generate'),
                         **({'status': 201} if name in ('create', 'generate') else {}))
        routes[method, suffix] = route(summary, **extra)
        # The library page edits cards as the user: no token, page session for writes.
        routes[method, '/freevideo/agent' + suffix] = route('Studio cast library: ' + summary[0].lower() + summary[1:],
            auth=False, local=True, **extra)
    routes['POST', '/freevideo/agent/cast/{id}/duplicate'] = route('Studio cast library: the same card once more, right after its own.', auth=False, local=True,
        status=201, path=obj({'id': CAST}, ('id',)), body=obj({}), idempotent=True, optional_body=True)
    for name, (method, suffix, summary) in PROJECT_OPERATIONS.items():
        shape = project_schema(name)
        extra = dict(path=obj({'id': PROJECT}, ('id',))) if '{id}' in suffix else {}
        if method == 'GET':
            extra['query'] = shape
        else:
            extra.update(body=shape, idempotent=True, **({'status': 201} if name in ('create', 'generate', 'export', 'listen', 'music', 'stems', 'finish_sound', 'voice_lines', 'voice_replace', 'voice_say') else {}))
        routes[method, suffix] = route(summary, **extra)
    routes['GET', '/projects/{id}/footage'] = route('Look over everything on a timeline before cutting it: what is said and said again, pauses, picture changes, '
        'black, still and shaky parts, in timeline frames. Repeat with wait while state is looking.',
        path=obj({'id': PROJECT}, ('id',)), query=obj(dict(wait=number(0, 60, default=0, description='Seconds to wait for files still being read.'))))
    routes['GET', '/projects/{id}/sheet'] = route('See the timeline as the finished film shows it: one JPEG of moments with their frame and clip.',
        path=obj({'id': PROJECT}, ('id',)), query=obj(dict(start=EDITOR_FRAME, end=EDITOR_FRAME, count=number(1, 24, integer=True, default=12))))
    routes['GET', '/canvases/{id}/how'] = route('How to work on this canvas for its user', path=obj({'id': canvas_id()}, ('id',)))
    for name, (method, suffix, summary) in CANVAS_OPERATIONS.items():
        shape = canvas_schema(name)
        extra = dict(path=obj({'id': canvas_id()}, ('id',))) if '{id}' in suffix else {}
        if method == 'GET':
            extra['query'] = shape
        else:
            extra.update(body=shape, idempotent=True, **({'status': 201} if name in CANVAS_CREATED else {}))
        routes[method, suffix] = route(summary, **extra)
    for name, (method, suffix, summary) in WHITEBOX_OPERATIONS.items():
        extra = dict(path=obj({'id': WHITEBOX}, ('id',))) if '{id}' in suffix else {}
        if method == 'GET':
            extra['query'] = whitebox_schema(name)
        else:
            extra.update(body=whitebox_schema(name), status=201)
        routes[method, suffix] = route(summary, **extra)
    if plugins if plugins is not None else plugin_publishing_enabled():
        routes['GET', '/plugins/asked-from'] = route('Whether the user last spoke from another device')
        for name, (method, suffix, summary) in PLUGIN_PUBLISH_OPERATIONS.items():
            extra = dict(path=obj({'owner': PLUGIN_OWNER, 'name': PLUGIN_NAME}, ('owner', 'name'))) if '{owner}' in suffix else {}
            if method == 'GET':
                extra['query'] = plugin_publish_schema(name)
            else:
                extra.update(body=plugin_publish_schema(name), **({'status': 201} if name in ('publish', 'update') else {}))
            routes[method, suffix] = route(summary, **extra)
        routes['GET', '/plugins/publishing/login'] = route('The waiting GitHub sign-in for the sign-in card')
        routes['GET', '/plugins/publishing/preview'] = route('What a publishing confirmation asks about, for its card',
            query=obj({'digest': string(64, pattern=r'^[0-9a-f]{64}$')}, ('digest',)))
    for name, (method, suffix, summary) in IMAGE_OPERATIONS.items():
        shape = image_schema(name)
        extra = dict(path=obj({'id': IMAGE}, ('id',))) if '{id}' in suffix else {}
        if method == 'GET':
            extra['query'] = shape
        else:
            extra.update(body=shape, idempotent=True, **({'status': 201} if name in ('create', 'render') else {}))
        routes[method, suffix] = route(summary, **extra)
    for name in ('pause', 'resume'):
        routes['POST', '/freevideo/agent/drama/{id}/' + name] = route(
            'Only the user may stop or continue a film (local Studio control)',
            body=obj({'ref': REF}), path=obj({'id': PRODUCTION}, ('id',)), auth=False, local=True, idempotent=True)
    for suffix, method, body in (('', 'GET', None), ('/session', 'GET', None), ('/activity', 'GET', None),
            ('/activity/cancel', 'POST', obj({'id': JOB}, ('id',))), ('/activity/resume', 'POST', obj({'id': JOB}, ('id',))),
            ('/connect', 'GET', None),
            ('/connect/reset', 'POST', EMPTY), ('/connect/disconnect', 'POST', EMPTY),
            ('/connect/other', 'GET', None), ('/connect/other', 'POST', EMPTY), ('/chat', 'GET', None), ('/chat/now', 'GET', None),
            ('/chat/video', 'GET', None), ('/chat/list', 'GET', None), ('/chat/guides', 'GET', None), ('/chat/new', 'POST', EMPTY),
            ('/chat/delete', 'POST', obj({'session': SESSION, 'stop': {'type': 'boolean'}}, ('session',))),
            ('/chat/rename', 'POST', obj({'session': SESSION, 'title': {'type': 'string'}}, ('session', 'title'))),
            ('/chat', 'POST', chat_request()),
            ('/files/asked', 'GET', None), ('/card-tasks', 'GET', None),
            ('/files/asked', 'POST', obj({'id': ASKED_FILE, 'allow': {'type': 'boolean'}}, ('id', 'allow'))),
            ('/chat/abandon', 'POST', obj({'session': SESSION})), ('/chat/stop', 'POST', obj({'session': SESSION}, ('session',))),
            ('/chat/confirm', 'POST', obj({'id': CONFIRM_ID, 'approve': {'type': 'boolean'},
                                           'session': SESSION}, ('id', 'approve')))):
        routes[(method, '/freevideo/agent' + suffix)] = route('Studio Agent controls', body=body, auth=False, local=True)
    for suffix, summary in (('/delete', 'The page moves several cards to Recently deleted'), ('/restore', 'The page restores cards from Recently deleted'),
                            ('/purge', 'The page deletes cards in Recently deleted for good')):
        routes['POST', '/freevideo/agent/cast' + suffix] = route(summary, body=obj({'ids': array(CAST, 1, 500)}, ('ids',)), auth=False, local=True)
    routes['GET', '/freevideo/agent/cast/deleted'] = route('The cards in Recently deleted, for the page', auth=False, local=True)
    routes['GET', '/freevideo/agent/cast/deleted/picture'] = route('The small picture of a card in Recently deleted, for the page',
        query=obj({'id': CAST}, ('id',)), auth=False, local=True)
    # These existing ComfyUI handlers are registered outside the Agent dispatcher.
    # /chain is a creation POST; monitoring reads /chains and /chain/{id}.
    for suffix in ('/freevideo/progress', '/freevideo/chains', '/freevideo/chain/{id}'):
        routes['GET', suffix] = route('Read generation monitoring', auth=False, lan=True, external=True,
            query=obj({'client_id': string()}) if suffix != '/freevideo/progress' else EMPTY,
            **({'path': obj({'id': string()}, ('id',))} if '{id}' in suffix else {}))
    routes['GET', '/freevideo/agent/activity']['query'] = obj({'cursor': string(80)})
    routes['POST', '/freevideo/agent/chat/attach'] = route(
        'Upload one chat reference image as raw bytes (at most 10 MiB); requires a page cookie and CSRF.',
        query=obj({'name': string(255, pattern=r'^[^/\\:\x00-\x1f]+$')}, ('name',)),
        auth=False, local=True, raw_body=True, status=201)
    routes['GET', '/freevideo/agent/chat/attachment'] = route(
        'Read a saved chat image using the page cookie.', query=obj({'name': CHAT_ATTACHMENT_NAME}, ('name',)),
        auth=False, local=True, page_cookie=True)
    routes['POST', '/freevideo/agent/chat/attachment/release'] = route(
        'Remove a chat image the page uploaded and then took out before sending, when no conversation, job, card or '
        'open page names it; requires a page cookie and CSRF.', body=obj({'name': CHAT_ATTACHMENT_NAME}, ('name',)),
        auth=False, local=True)
    routes['GET', '/freevideo/agent/files/asked/{id}/{part}'] = route(
        'What the person at this computer is shown of a file an assistant asks for, using the page cookie.',
        path=obj({'id': ASKED_FILE, 'part': enum(('picture', 'sound'))}, ('id', 'part')), auth=False, local=True, page_cookie=True)
    routes['GET', '/freevideo/agent/card-tasks']['page_cookie'] = True
    routes['GET', '/freevideo/agent/files/asked']['page_cookie'] = True     # a page's reading says that somebody looks
    routes['GET', '/freevideo/agent/chat']['query'] = obj({'after': number(0, integer=True), 'session': SESSION})
    routes['GET', '/freevideo/agent/chat/video']['query'] = obj({'id': string(43, pattern=r'^[0-9]{4}-[0-9]{2}-[0-9]{2}/[0-9a-f]{32}$'),
                                                                 'save': enum(('1',))}, ('id',))
    for method, suffix, summary, extra in (
            ('GET', '/next', 'The page asks for a white-model scene to render', {}),
            ('GET', '/presets', 'The ready-made white-model scenes the page can try', {}),
            # The page follows the scene it started (Whitebox button, ready-made scenes) with its page cookie, as an
            # assistant reads /v1/whitebox/{id} with its token: without this the page's read found no route (404).
            ('GET', '/{id}', 'The page reads a white-model scene: waiting, rendering, ready (work) or failed (error); requires a page cookie',
             dict(path=obj({'id': WHITEBOX}, ('id',)), page_cookie=True)),
            ('POST', '/try', 'The page renders one ready-made white-model scene, named (preset) or picked by the built-in AI for a shot (shot); no model writes code',
             dict(body=obj(dict(preset=string(32, pattern=r'^[a-z0-9-]{1,32}$'), shot=string(4000), session=SESSION)))),
            ('POST', '/{id}/video', 'The page sends the rendered white-model video (the raw mp4 body)',
             dict(path=obj({'id': WHITEBOX}, ('id',)))),
            ('POST', '/{id}/failed', 'The page reports that a white-model scene could not be rendered',
             dict(path=obj({'id': WHITEBOX}, ('id',)), body=obj(dict(message=string(500)), ('message',))))):
        routes[method, '/freevideo/agent/whitebox' + suffix] = route(summary, auth=False, local=True, **extra)
    for suffix in ('', '/connect'):
        routes['GET', '/freevideo/agent' + suffix]['query'] = obj({'lang': enum(('zh', 'en'))})
    for name, (method, suffix, summary) in SESSION_OPERATIONS.items():
        extra = dict(auth=False, page_or_token=True)
        if '{id}' in suffix:
            extra['path'] = obj({'id': SESSION}, ('id',))
        if method == 'GET':
            extra['query'] = session_schema(name)
        else:
            extra.update(body=session_schema(name), optional_body=name in ('stop', 'resume'),
                         **({'status': 201} if name in ('create', 'post') else {}))
        routes[method, suffix] = route(summary, **extra)
    routes['POST', '/card-tasks/{id}/answer'] = route(CARD_ANSWER, body=obj(CARD_ANSWERS), path=obj({'id': CARD_TASK}, ('id',)))
    routes['GET', '/card-tasks/{id}/pictures/{index}'] = route('A picture of a question a card asks you (card_task).',
        path=obj({'id': CARD_TASK, 'index': string(1, pattern='^[0-7]$')}, ('id', 'index')))
    routes['GET', '/confirmations'] = route('Read which agent operations wait for the user\'s approval.',
                                            auth=False, page_or_token=True)
    routes['PUT', '/confirmations'] = route('Only the page user may change which operations need approval.',
                                            body=confirm_settings(), auth=False, page_or_token=True)
    # The editor page separates sound and changes voices itself: these also accept its page session, which never holds the token.
    for key in (('POST', '/projects/{id}/stems'), ('POST', '/projects/{id}/stems/export'),
                ('GET', '/jobs/{id}'), ('POST', '/jobs/{id}/cancel'), ('GET', ''),
                ('POST', '/projects/{id}/voice/lines'), ('POST', '/projects/{id}/voice/replace'),
                ('POST', '/projects/{id}/voice/shorten'), ('POST', '/projects/{id}/voice/estimate'),
                ('POST', '/projects/{id}/voice/say')):
        routes[key]['page_ok'] = True
    # One list says which of the page's own routes another device may use: device_routes.
    for (method, suffix), row in routes.items():
        if suffix.startswith('/freevideo/agent') and row.get('local'):
            row['lan'] = device_routes.is_open(method, suffix[len('/freevideo/agent'):])
    return routes


_kept_contracts = cached(contracts)


def contract(method, suffix, *, local=False):
    """One route's contract, a copy of its own. Reading one route after another no longer builds all of them each time."""
    return deepcopy(_kept_contracts.shared(local=local)[method, suffix])


DRAMA_OPERATIONS = {
    'plan': ('POST', '/drama/plan', 'For a film of several shots with takes to choose from (one video is one generate job): first preview a screenplay and its take counts without saving or submitting'),
    'start': ('POST', '/drama', 'After planning, start a durable film; its outline is shown to the user in the chat; review sheets and choose each shot'),
    'list': ('GET', '/drama', 'List films; status=active returns unfinished summaries'),
    'get': ('GET', '/drama/{id}', 'Read todo and revision; use since and wait=25. If paused, stop acting and long-wait until the user continues'),
    'sheet': ('GET', '/drama/{id}/shots/{shot}/sheet', 'After takes succeed, review their timed images and the previous chosen last frame'),
    'segments': ('GET', '/drama/{id}/shots/{shot}/segments', 'When a shot has several takes with the same numbered cuts, read each take\'s cuts and part checks and how takes join at each cut; then choose with pieces to take the best part of every cut, passing the cut times back exactly as returned'),
    'choose': ('POST', '/drama/{id}/shots/{shot}/choose', 'After reviewing the sheet, choose a take; only then can the next continuation shoot'),
    'reshoot': ('POST', '/drama/{id}/shots/{shot}/reshoot', 'Request corrected takes, then review the sheet and choose again'),
    'finish': ('POST', '/drama/{id}/finish', 'After every shot is chosen, accept assembly; get the film until its output is ready'),
    'cancel': ('POST', '/drama/{id}/cancel', 'Cancel unfinished takes; completed takes remain available'),
    'pause': ('POST', '/drama/{id}/pause', 'Only the user may stop a film; external agents receive not_allowed'),
    'resume': ('POST', '/drama/{id}/resume', 'Only the user may continue a film; external agents receive not_allowed'),
}


# The fields are checked when planning; the shape is told here so an agent does not guess it.
SCREENPLAY = {'type': 'object', 'description': (
    'characters: {key: {card: a cast card\'s ID, name, look, voice, language: Chinese, English, ...}}; '
    'shots: [{id, seconds, action or prompt, camera, framing, sound, music (only if the user asks for music in this shot), takes, seed, '
    'cast: [character keys], lines: [{who: character key, line, how}], '
    'references: pictures, or one recorded line heard as it is, {file, use: "original", range: {start_sample, end_sample}}, which sets the seconds of the shot (not with continue); '
    'first: the picture the shot opens with (not with continue; beside references except on a Mac); '
    'continue: true to carry on from the previous shot, scene: a key of blocking, blocking: this shot\'s own, continuity: this shot\'s own row}]; '
    'outline: {beats: [{what: what happens, why: its cause}]}, shown to the user before shooting; blocking: {scene: a sentence, who sits or stands where, faces whom, where the camera is}; '
    'continuity: {character key or "set": a sentence of clothes, props, place}; also title, style, aspect, quality; a whole-film score is imported onto a sound track, not written here.')}


# What the start tool says of it in place of all that (mcp_tool_schema).
PLANNED = 'The screenplay as planned: the fields freevideo_drama_plan describes.'


PIECES = dict(type='array', minItems=1, maxItems=1000, description=(
    'Parts of this shot\'s takes to join in order instead of one whole take: [{take, start, end}] in seconds, the last '
    'part from the chosen take. Read segments first; cut where the takes cut, never inside speech.'),
    items=dict(type='object', additionalProperties=False, required=['take', 'start', 'end'],
               properties=dict(take=dict(type='integer', minimum=1), start=dict(type='number', minimum=0),
                               end=dict(type='number', exclusiveMinimum=0))))
FINISH_PIECES = dict(type='object', description='Parts for some shots: {shot id: [{take, start, end}]}, replacing the parts chosen with the take.',
                     additionalProperties=PIECES)


def drama_schema(name):
    if name in ('plan', 'start'):
        return obj(dict(screenplay=SCREENPLAY, takes_per_shot=number(1, MAX_BATCH, integer=True, default=1),
                        director=enum(('agent', 'builtin'), default='agent'), ref=REF), ('screenplay',))
    if name == 'list':
        return obj(dict(status=enum(('active', 'all'), default='all'), limit=number(1, LISTED, integer=True, default=50)))
    if name == 'get':
        return obj(dict(since=number(1, integer=True), wait=WAIT))
    if name == 'sheet':
        return obj(dict(frames=number(2, 24, integer=True, description='Frames per take; default one per second of the take (6 to 24)')))
    if name == 'segments':
        return obj({})
    if name == 'choose':
        return obj(dict(take=number(1, integer=True), reason=string(20000), cascade={'type': 'boolean'}, pieces=PIECES, ref=REF), ('take',))
    if name == 'reshoot':
        changes = {key: dict(type='string') for key in ('action', 'camera', 'framing', 'prompt')}
        changes.update(seconds=number(1.625, MAX_SECONDS), lines=dict(type='array', items={'type': 'object'}),
                       **{'continue': dict(type='boolean', enum=[False], description='false makes a continuing shot a new '
                          'shot that starts from the last frame of the chosen take of the shot before')})
        return obj(dict(note=string(None), changes=obj(changes), takes=number(1, MAX_BATCH, integer=True, default=1),
                        reason=string(20000), ref=REF))
    return obj(dict(ref=REF, **({'transition': enum(('cut', 'crossfade')), 'pieces': FINISH_PIECES} if name == 'finish' else {})))


CAST_OPERATIONS = {
    'create': ('POST', '/cast', 'Create a character, setting or prop card when no existing card fits'),
    'list': ('GET', '/cast', 'Search the cast library before casting; reuse a matching card'),
    'get': ('GET', '/cast/{id}', 'Read a card with its pictures, voice and revision'),
    'update': ('PATCH', '/cast/{id}', 'Change a card; send the revision you read; fields the user changed stay theirs'),
    'delete': ('DELETE', '/cast/{id}', 'Delete a card you made that no unfinished film uses; any other card stays'),
    'generate': ('POST', '/cast/{id}/generate', 'Make reference pictures from the description when the user gave none; get the card after the job ends'),
}


def cast_schema(name, *, local=False):
    """Card requests. Pictures and voices are media references; the server stores input copies."""
    picture = media(True, local=local)
    picture['oneOf'][1]['properties']['url'] = string(2048, description='Ignored when media is sent back.')
    sound = media(local=local)
    sound['x-media'] = dict(image=False, clip=False, video=False)
    sound['oneOf'][1]['properties'] = {k: v for k, v in sound['oneOf'][1]['properties'].items() if k not in ('frame', 'edit')}
    sound['oneOf'][1]['properties']['url'] = picture['oneOf'][1]['properties']['url']
    sound['oneOf'][1]['allOf'] = sound['oneOf'][1]['allOf'][:1]
    fields = dict(name=string(None), description=nullable(string(None)),
                  also={'type': 'array', 'items': {'type': 'string'}, 'description': 'Nicknames'},      # blank ones are left out (cast.other_names)
                  images=array(obj(dict(media=picture, label=enum(LABELS)), ('media',)), 0, CARD_PICTURES_READ),
                  voice=nullable(obj(dict(media=sound, start=number(0, LONGEST_FILE, default=0), end=number(0, LONGEST_FILE)), ('media',))),
                  loras=image_loras())
    if name == 'create':
        return obj(dict(kind=enum(('character', 'setting', 'prop', 'image'), default='character'), **fields, ref=REF), ('name',))
    if name == 'update':
        fields['images']['items']['properties']['label'] = {'type': 'string'}
        return obj(dict(fields, revision=number(1, integer=True), ref=REF))
    if name == 'delete':
        return obj(dict(revision=number(1, integer=True), ref=REF))
    if name == 'generate':
        return obj(dict(face=dict(type='boolean', default=False, description='Also make one face close-up (video; the image model always does).'),
                        loras=image_loras(),
                        subject=enum(('person', 'animal'), description='What to draw, when the user says; else judged from the description.'),
                        source=enum(('image', 'video'), description='Defaults to image when LoRAs are selected or the local image model is ready, otherwise video.'),
                        replace=dict(type='boolean', default=False,
                                     description='Replace pictures the user did not add; default fills empty slots.'),
                        revision=number(1, integer=True), ref=REF))
    if name == 'list':
        return obj(dict(q=string(200), kind=enum(('character', 'setting', 'prop', 'image')), origin=enum(('user', 'agent', 'builtin')),
                        production=PRODUCTION, limit=number(1, LISTED, integer=True, default=50)))
    return EMPTY


CARD_PICTURES_READ = 256  # pictures a card may hold: 0.7.15 reads this many (cast.py MOST_READ)


def cast_view():
    picture = obj(dict(media=obj(dict(file=FILE, url=string(2048)), ('file', 'url')),
                       by=enum(('user', 'agent', 'builtin')), from_job=JOB, generated={'type': 'boolean'},
                       label={'type': 'string'}, label_guess={'type': 'boolean'}), ('media', 'by', 'label'))
    generating = obj(dict(job=JOB, face_job=nullable(JOB), jobs=array(JOB, 1, 5),
        source=enum(('image', 'video')), replace={'type': 'boolean'}, at=string(),
        by=enum(('user', 'agent', 'builtin'))), ('job', 'face_job', 'replace', 'at', 'by'))
    generated = obj(dict(job=JOB, face_job=nullable(JOB), source=enum(('image', 'video')),
        seed=number(0, 2**53 - 1, integer=True), prompt_version=number(1, integer=True)),
        ('job', 'face_job', 'seed', 'prompt_version'))
    return dict(obj(dict(id=CAST, kind=enum(('character', 'setting', 'prop', 'image')), name=string(None),
        description=nullable(string(None)), revision=number(1, integer=True),
        images=array(picture, 0, CARD_PICTURES_READ), candidates=array(picture, 0, CARD_PICTURES_READ),
        generating=nullable(generating), generated=nullable(generated),
        generate_error=nullable(obj(dict(code=string(), job=JOB, message=string(), error_zh=string(), error_en=string(),
            next_zh=string(), next_en=string()), ('code', 'job', 'message'))),
        loras=array(obj(dict(name=string(512), strength=number(-100, 100), enabled={'type': 'boolean'}), ('name', 'strength', 'enabled')), 0, None)),
        ('id', 'kind', 'name', 'revision', 'images', 'candidates', 'generating')), additionalProperties=True)


# Image editing sessions: the image editor's version 2 document (web/image_editor_engine.js),
# changed with the page's commands (web/image_commands.js). Shapes follow the page's
# own fields (lineHeight, shape width), not the /media/edit recipe's.
IMAGE = string(34, pattern=r'^i-[0-9a-f]{32}$')
WHITEBOX = string(12, pattern=r'^wb[0-9a-f]{10}$')
LAYER_ID = string(128, pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$')
COLOR = string(32, pattern=r'^(?:#[0-9A-Fa-f]{3,4}|#[0-9A-Fa-f]{6}|#[0-9A-Fa-f]{8}|transparent)$')
# A browser canvas holds at most 65535 pixels a side: the picture editor cannot open or draw a longer one.
IMAGE_SIDE = number(1, 65535, integer=True)
IMAGE_MAX_PIXELS = 64 * 2**20
IMAGE_LAYERS = 64
BLEND_MODES = ('source-over', 'multiply', 'screen', 'overlay', 'soft-light', 'darken', 'lighten',
               'color-dodge', 'color-burn', 'difference')
ADJUST_RANGES = dict({k: (-100, 100) for k in ('exposure', 'contrast', 'highlights', 'shadows', 'temperature', 'tint',
                     'saturation', 'vibrance', 'vignette')}, hue=(-180, 180), sharpen=(0, 100), blur=(0, 100), noise=(0, 100))
TEXT_FONTS = ('sans', 'serif', 'kai', 'mono')


def _point(low=None, high=None):
    value = number(-10**7 if low is None else low, 10**7 if high is None else high)
    return array(value, 2, 2)


# Where a layer was when an edit was made within a selection: the part it changed goes with the layer from there.
# Written by the commands; agent/edit.py checks its numbers.
LAYER_PLACE = {'type': 'object', 'description': 'Set by the commands: where the layer was.'}
# What a copy or a part of a selection was made from, kept in it once that layer was deleted. Checked there too.
LAYER_SOURCE = {'type': 'object', 'description': 'Set by the commands: the deleted layer this was made from.'}


def image_selection():
    rect = dict(x=number(-10**7, 10**7), y=number(-10**7, 10**7), w=number(0, 10**7), h=number(0, 10**7))
    mode = enum(('replace', 'add', 'subtract', 'intersect'), default='replace')
    rect.update(feather=number(0, 2000))
    parts = [obj(dict(shape={'const': 'rect'}, mode=mode, **rect), ('shape', 'x', 'y', 'w', 'h'), description='Rectangle in document pixels.'),
             obj(dict(shape={'const': 'ellipse'}, mode=mode, **rect), ('shape', 'x', 'y', 'w', 'h'), description='Ellipse inside the rectangle, document pixels.'),
             obj(dict(shape={'const': 'all'}, mode=mode), ('shape',), description='The whole document.'),
             obj(dict(shape={'const': 'poly'}, mode=mode, feather=number(0, 2000), pts=array(_point(), 3, 8192)), ('shape', 'pts'), description='Polygon of [x, y] document pixels.'),
             obj(dict(shape={'const': 'wand'}, mode=mode, layer=LAYER_ID, u=number(0, 1), v=number(0, 1),
                      tolerance=number(0, 255, default=0), contiguous={'type': 'boolean', 'default': True},
                      upto=number(0, 4096, integer=True), feather=number(0, 2000), place=LAYER_PLACE, source=LAYER_SOURCE),
                 ('shape', 'u', 'v'), description='Similar colours from a point of a layer, as fractions of the layer.')]
    return obj(dict(parts=array({'oneOf': parts, 'x-discriminator': 'shape'}, 0, 64),
                    feather=number(0, 2000, default=0), invert={'type': 'boolean', 'default': False}), ('parts',))


def image_pixel_op(*, mask=False):
    common_fields = dict(id=string(128), selection=nullable(image_selection()), place=LAYER_PLACE, opacity=number(0, 1, default=1))
    unit = _point(-1, 2)
    tools = ('hide', 'reveal') if mask else ('paint', 'erase', 'clone', 'heal', 'blur', 'hide', 'reveal')
    stroke = dict(tool=enum(tools), pts=array(unit, 1, 8192, description='[u, v] as fractions of the layer.'),
                  size=number(0, 1, exclusiveMinimum=0, description='Brush diameter as a fraction of the layer short side.'),
                  hardness=number(0, 1, default=1), strength=number(0, 1, default=.6), text={'type': 'boolean', 'default': False},
                  color=COLOR, offset=_point(-1, 1))
    ops = [obj(dict(type={'const': 'stroke'}, **common_fields, **stroke), ('type', 'tool', 'pts', 'size')),
           obj(dict(type={'const': 'fill'}, **common_fields, **({} if mask else dict(color=COLOR))), ('type',)),
           obj(dict(type={'const': 'clear'}, **common_fields), ('type',)),
           obj(dict(type={'const': 'gradient'}, **common_fields, **{'from': unit, 'to': unit},
                    shape=enum(('linear', 'radial'), default='linear'), c1=COLOR, c2=COLOR), ('type', 'from', 'to')),
           obj(dict(type={'const': 'fromSelection'}, **common_fields, invert={'type': 'boolean', 'default': False}), ('type',))]
    return {'oneOf': ops, 'x-discriminator': 'type'}


def image_text():
    return obj(dict(content=dict(type='string'), size=number(6, 2000), color=COLOR,
                    font=enum(TEXT_FONTS, default='sans'), weight={'enum': [400, 700], 'type': 'integer', 'default': 700},
                    align=enum(('left', 'center', 'right'), default='left'), shadow={'type': 'boolean', 'default': True},
                    outline={'anyOf': [{'type': 'boolean'}, COLOR], 'default': False}, lineHeight=number(.5, 4, default=1.25)),
               ('content', 'size'))


def image_shape():
    return obj(dict(type=enum(('rect', 'ellipse', 'line'), default='rect'), fill=nullable(COLOR), stroke=nullable(COLOR),
                    width=number(1, 400, default=6), radius=number(0, 2000, default=0),
                    **{'from': _point(), 'to': _point()}))


def image_layer():
    finite = number(-10**7, 10**7)
    size = number(0, 10**7, exclusiveMinimum=0)
    return obj(dict(
        id=LAYER_ID, kind=enum(('image', 'paint', 'text', 'shape')), name=dict(type='string', maxLength=120),
        visible={'type': 'boolean'}, locked={'type': 'boolean'}, cx=finite, cy=finite, w=size, h=size, nw=size, nh=size,
        rotation=number(-360, 360), flipX={'type': 'boolean'}, flipY={'type': 'boolean'}, opacity=number(0, 1),
        blend=enum(BLEND_MODES), src=nullable(FILE), ops=array(image_pixel_op(), 0, 4096),
        mask=nullable(obj(dict(ops=array(image_pixel_op(mask=True), 0, 4096)), ('ops',))),
        adjust=obj({k: number(low, high) for k, (low, high) in ADJUST_RANGES.items()}),
        copyOf=nullable(obj(dict(layer=LAYER_ID, upto=number(0, 4096, integer=True), selection=nullable(image_selection()), place=LAYER_PLACE, source=LAYER_SOURCE), ('layer',))),
        text=image_text(), shape=image_shape()),
        ('id', 'kind', 'cx', 'cy', 'w', 'h', 'nw', 'nh'))


def image_document():
    return obj(dict(
        version={'const': 2, 'type': 'integer'}, width=IMAGE_SIDE, height=IMAGE_SIDE,
        rotate={'enum': [0, 90, 180, 270], 'type': 'integer', 'default': 0},
        flipX={'type': 'boolean', 'default': False}, flipY={'type': 'boolean', 'default': False},
        extend=obj(dict(l=number(0, 20000), t=number(0, 20000), r=number(0, 20000), b=number(0, 20000), color=COLOR), ('l', 't', 'r', 'b')),
        crop=obj(dict(x=number(-10**7, 10**7), y=number(-10**7, 10**7), w=number(0, 10**7, exclusiveMinimum=0),
                      h=number(0, 10**7, exclusiveMinimum=0)), ('x', 'y', 'w', 'h')),
        ratio=string(32, default='original'), layers=array(image_layer(), 1, IMAGE_LAYERS), active=LAYER_ID),
        ('version', 'width', 'height', 'extend', 'crop', 'layers'),
        description='The image editor document (version 2); the page reopens it with every layer and step.',
        **{'x-json-bytes': 8 * 2**20})


IMAGE_OPERATIONS = {
    'create': ('POST', '/images', 'Open a picture for editing as the image editor page does. Send source; the session keeps a frozen copy and a document of layers.'),
    'get': ('GET', '/images/{id}', 'Read an image session: its document of layers, selection and revision. Read the revision and layer IDs before editing.'),
    'write': ('PUT', '/images/{id}', 'Replace the whole document. First get the session and send its revision; on image_changed recompute from error.image.'),
    'operations': ('POST', '/images/{id}/operations', 'Apply 1-500 image edits atomically and save once, with the page\'s own commands. First get revision and layer IDs; on image_changed recompute from error.image.'),
    'render': ('POST', '/images/{id}/render', 'Render one saved revision to a PNG input file. Wait for the returned job, then use its result file as a picture source.'),
}
IMAGE_TOOLS = dict(create='freevideo_image_create', get='freevideo_image_read', write='freevideo_image_write',
                   operations='freevideo_image_operations', render='freevideo_image_render')


WHITEBOX_OPERATIONS = {
    'submit': ('POST', '/whitebox', 'Send the white-model scene code you wrote (build(THREE), see GET /guide). The user\'s open FreeVideo page renders it by itself, without any user action, to a short reference clip in the library. The clip is not the requested video: it only fixes layout and motion. Once it is ready, generate the video from it (media.references with early_steps).'),
    'get': ('GET', '/whitebox/{id}', 'Read a white-model scene: waiting or rendering (the page is working on it, usually under a minute: read again), ready (work = library ID for media.references with early_steps; generate the requested video from it) or failed (error).'),
}
WHITEBOX_TOOLS = dict(submit='freevideo_whitebox_submit', get='freevideo_whitebox_read')
# Publishing plugins (internal, only while plugins are open; agent/plugin_publish_tools.py).
# The page shows no card yet for a sign-in or an approval the assistant starts, so the person publishes with the page's own
# keys. These are their names there, Publish and Publish update, in every language of the page.
PUBLISH_KEYS = {'en': ('Publish', 'Publish update'), 'zh-Hans': ('发布', '发布更新'), 'zh-Hant': ('發布', '發布更新'),
                'de': ('Veröffentlichen', 'Update veröffentlichen'), 'es': ('Publicar', 'Publicar actualización'),
                'fr': ('Publier', 'Publier la mise à jour'), 'id': ('Publikasikan', 'Publikasikan pembaruan'),
                'it': ('Pubblica', 'Pubblica aggiornamento'), 'pl': ('Opublikuj', 'Opublikuj aktualizację'),
                'pt-BR': ('Publicar', 'Publicar atualização'), 'ru': ('Опубликовать', 'Опубликовать обновление'),
                'tr': ('Yayımla', 'Güncellemeyi yayımla'), 'uk': ('Опублікувати', 'Опублікувати оновлення')}
PUBLISH_BY_PERSON = (
    'The person publishes with a key on the page. Do not call the sign-in, publish, update or '
    'unpublish tools. Say one sentence, then listen again. '
    'To publish: zh “请按“发布”。在“做插件”面板里，插件做好后会出现这个键；在别处，它在插件的详情页上。” / en “Press "Publish". In the '
    'Make a plugin panel it appears once the plugin is made; elsewhere it is on the plugin\'s own page.” '
    'Changes: zh “请按“发布更新”。它在插件的详情页上，在“做插件”面板里也有。” / en “Press "Publish update". It is on the '
    'plugin\'s own page, and in the Make a plugin panel too.” '
    'To stop sharing: zh “这个版本还不能下架已发布的插件。” / en “This version cannot withdraw a published plugin yet.” '
    'Key names: '
    + '; '.join('%s %s / %s' % (lang, *keys) for lang, keys in PUBLISH_KEYS.items() if lang not in ('en', 'zh-Hans')) + '.')
PLUGIN_PUBLISH_OPERATIONS = {
    'login': ('POST', '/plugins/github-login', 'Not for use in this version: the person signs in to GitHub on the page, after pressing Publish there, and publishes with a key on the page.'),
    'status': ('GET', '/plugins/publishing', 'Whether the person is signed in to GitHub; with id, the plugin\'s versions on this computer, the published version, whether it changed since, whether it is withdrawn and the review state.'),
    'publish': ('POST', '/plugins/{owner}/{name}/publish', 'Not for use in this version: the person publishes a plugin on the page. Answer with the sentence freevideo_github_login gives.'),
    'update': ('POST', '/plugins/{owner}/{name}/update', 'Not for use in this version: the person publishes the changes to a published plugin on the page. Answer with the sentence freevideo_github_login gives.'),
    'unpublish': ('POST', '/plugins/{owner}/{name}/unpublish', 'Not for use in this version, which cannot withdraw a published plugin yet. Answer with the sentence freevideo_github_login gives.'),
    'port_check': ('GET', '/plugins/port-check', 'Call first to port a GitHub project. Use it whenever the person wants a GitHub project made into a plugin. Reads one commit of it as data (nothing is run) and says what it is, its licence, dependencies and model weights. Then read the whole file at read_first before anything else, and follow it: licence.answer, which nodes have no place on the canvas (stop before making them), what to say. Never your own reading of the licence.'),
}
PLUGIN_PUBLISH_TOOLS = dict(login='freevideo_github_login', status='freevideo_plugin_status',
                            publish='freevideo_plugin_publish', update='freevideo_plugin_update',
                            unpublish='freevideo_plugin_unpublish', port_check='freevideo_plugin_port_check')
PLUGIN_OWNER = string(39, pattern=r'^[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9]))*$')
PLUGIN_NAME = string(64, pattern=r'^[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9]))*$')
PLUGIN_ID = string(104, pattern=r'^[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,38}/[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,63}$',
                   description='The plugin id: <owner>/<name>, the owner being the signed-in GitHub account.')


def plugin_publishing_enabled():
    from .. import plugin_routes
    return plugin_routes.enabled()


def plugin_publish_schema(name):
    if name == 'login':
        return obj({'wait': {'type': 'boolean', 'default': False}})
    if name == 'status':
        return obj({'id': PLUGIN_ID})
    if name == 'unpublish':
        return obj({})
    if name == 'port_check':
        return obj({'url': string(400, pattern=r'^https://(www\.)?github\.com/\S+$', description='The project\'s address: https://github.com/<owner>/<project>, optionally with /tree/<branch>.')}, ('url',))
    return obj(dict(readme=string(20000, description='README.md in the person\'s language: what the plugin does and how to use it (kept in the repository; the detail page does not show it).'),
                    notes=string(2000, description='What this version adds or changes, one or two sentences.'),
                    sentence=string(200, description='The one sentence under the name in Discover and on the detail page, in the person\'s language.'),
                    highlights=array(string(64), 1, 3, description='Up to 3 highlights shown under the sentence, each at most 16 Chinese characters or 32 letters.')))


def whitebox_schema(name):
    if name == 'submit':
        return obj(dict(code=string(65536, description='An ES module with export function build(THREE) that returns {scene, camera, update(t)}.'),
                        seconds=number(1, MOST_SECONDS, default=5, description='update(t) runs from 0 to this.'),
                        summary=string(500, description='What the scene shows, in one sentence.')), ('code',))
    return obj({'wait': WAIT})


def image_operation_fields():
    """The image commands (IDC): op -> (fields, required, description)."""
    layer_id = LAYER_ID
    update = obj(dict(name=dict(type='string', maxLength=120), visible={'type': 'boolean'}, locked={'type': 'boolean'},
                      cx=number(-10**7, 10**7), cy=number(-10**7, 10**7), w=number(0, 10**7, exclusiveMinimum=0),
                      h=number(0, 10**7, exclusiveMinimum=0), rotation=number(-360, 360), flipX={'type': 'boolean'},
                      flipY={'type': 'boolean'}, opacity=number(0, 1), blend=enum(BLEND_MODES)))
    adjust = obj({k: number(low, high) for k, (low, high) in ADJUST_RANGES.items()})
    text = dict(image_text(), required=[])
    new_layer = obj(dict(kind=enum(('paint', 'image', 'text', 'shape')), name=dict(type='string', maxLength=120),
                         src=FILE, text=image_text(), position=_point(),
                         shape=dict(image_shape(), required=['from', 'to'])), ('kind',),
                    description=('A new layer above the active one; the server makes its id. image needs src (an input file), '
                                 'placed at the canvas centre; text needs text, at position (default the canvas centre); shape needs shape '
                                 'with from and to. Points are document pixels, as layer cx/cy and selections: the '
                                 'picture before turns and flips, its top left 0,0.'))
    shape_patch = obj({k: v for k, v in image_shape()['properties'].items() if k in ('fill', 'stroke', 'width', 'radius')})
    side = number(1, 20000, integer=True)
    return {
        'document.replace': (dict(document={'type': 'object', 'description': 'A version 2 image document, checked as PUT /images/{id} checks it.'}), ('document',), 'Replace the whole document; every layer and picture is checked.'),
        'canvas.resize': (dict(width=side, height=side, keep={'type': 'boolean', 'default': True}), ('width', 'height'), 'Resize the image as Image size does: at most 200% and 64 megapixels; keep keeps the aspect ratio.'),
        'canvas.rotate': (dict(direction=enum(('cw', 'ccw'))), ('direction',), 'Turn the canvas a quarter turn; the crop turns with it.'),
        'canvas.flip': (dict(axis=enum(('horizontal', 'vertical'))), ('axis',), 'Mirror the canvas.'),
        'canvas.crop': (dict(crop=obj(dict(x=number(-10**7, 10**7), y=number(-10**7, 10**7), w=number(0, 10**7, exclusiveMinimum=0), h=number(0, 10**7, exclusiveMinimum=0)), ('x', 'y', 'w', 'h'))), ('crop',), 'Set the crop rectangle in canvas pixels.'),
        'canvas.extend': (dict(extend=obj(dict(l=number(0, 20000), t=number(0, 20000), r=number(0, 20000), b=number(0, 20000), color=COLOR), ('l', 't', 'r', 'b'))), ('extend',), 'Add borders around the canvas, as Canvas size does.'),
        'canvas.ratio': (dict(ratio=enum(('original', 'free', 'video', '16:9', '9:16', '1:1', '4:3', '3:4'))), ('ratio',), 'Set the crop ratio; video uses the session target.'),
        'canvas.pad_to_video': (dict(color=COLOR), (), 'Add borders so the picture fills the session target ratio.'),
        'layer.add': (dict(layer=new_layer), ('layer',), 'Add a layer above the active one and make it active.'),
        'layer.copy': (dict(layer_id=layer_id, name=dict(type='string', maxLength=120)), ('layer_id',), 'Duplicate a layer above itself.'),
        'layer.delete': (dict(layer_id=layer_id), ('layer_id',), 'Delete a layer. The base picture and locked layers cannot be deleted.'),
        'layer.reorder': (dict(layer_id=layer_id, index=number(1, IMAGE_LAYERS - 1, integer=True)), ('layer_id', 'index'), 'Move a layer to an index above the base picture (index 0).'),
        'layer.select': (dict(layer_id=layer_id), ('layer_id',), 'Make a layer active.'),
        'layer.update': (dict(layer_id=layer_id, patch=update), ('layer_id', 'patch'), 'Change name, visibility, lock, place, size, rotation, mirror, opacity or blend.'),
        'layer.adjust': (dict(layer_id=layer_id, patch=adjust), ('layer_id', 'patch'), 'Change colour adjustments of an image or paint layer.'),
        'layer.text': (dict(layer_id=layer_id, patch=text), ('layer_id', 'patch'), 'Change the text, font, size, colour or style of a text layer.'),
        'layer.shape': (dict(layer_id=layer_id, patch=shape_patch), ('layer_id', 'patch'), 'Change the fill, outline or corners of a shape layer.'),
        'selection.set': (dict(selection=image_selection()), ('selection',), 'Replace the selection; it is kept with the session, not in the document.'),
        'selection.add': (dict(part=image_selection()['properties']['parts']['items']), ('part',), 'Add one part to the selection with its mode, as the selection tools do.'),
        'selection.clear': ({}, (), 'Remove the selection.'),
        'selection.all': ({}, (), 'Select the whole document.'),
        'selection.invert': ({}, (), 'Invert the selection.'),
        'selection.copy_to_layer': (dict(layer_id=layer_id, name=dict(type='string', maxLength=120)), ('layer_id',), 'Copy the selected part of a layer (the whole layer without a selection) to a new layer; the selection is cleared.'),
        'selection.fill': (dict(layer_id=layer_id, color=COLOR), ('layer_id',), 'Fill the selection on an image or paint layer.'),
        'selection.erase': (dict(layer_id=layer_id), ('layer_id',), 'Clear the selection on an image or paint layer.'),
        'mask.set': (dict(layer_id=layer_id), ('layer_id',), 'Add a mask to the layer, from the selection when there is one (the selection is then cleared).'),
        'mask.delete': (dict(layer_id=layer_id), ('layer_id',), 'Remove the layer mask.'),
        'mask.from_selection': (dict(layer_id=layer_id), ('layer_id',), 'Replace the layer mask with one that hides what is outside the selection; the selection is cleared.'),
        'pixels.apply': (dict(layer_id=layer_id, pixel_op=image_pixel_op(), target=enum(('layer', 'mask'), default='layer')), ('layer_id', 'pixel_op'), 'Apply a brush stroke, fill, clear or gradient to an image or paint layer. With target mask, a paint stroke hides and an erase stroke shows the layer again, as painting on a mask does in the page.'),
        'undo': ({}, (), 'Undo one step; nothing happens when there is none.'),
        'redo': ({}, (), 'Redo one step; nothing happens when there is none.'),
        'reset': ({}, (), 'Go back to the document the session started with and clear the selection; this is one step and can be undone.'),
    }


def image_schema(name):
    revision = number(1, integer=True, description='Revision you read; a later save returns image_changed.')
    if name == 'create':
        target = array(number(16, 8192, integer=True), 2, 2, description='[width, height] of the video the picture is for; ratio video uses it.')
        return obj(dict(source=media(image=True), document=image_document(), target=target, ref=REF), ('source',))
    if name == 'write':
        return obj(dict(revision=revision, document=image_document(), ref=REF), ('revision', 'document'))
    if name == 'render':
        return obj(dict(revision=revision, ref=REF), ('revision',))
    if name != 'operations':
        return EMPTY
    from .edit import MAX_OPERATIONS
    operations = [obj(dict(op={'const': op}, **props), ('op', *required), description=description)
                  for op, (props, required, description) in image_operation_fields().items()]
    return obj(dict(revision=revision, operations=array({'oneOf': operations, 'x-discriminator': 'op'}, 1, MAX_OPERATIONS), ref=REF),
               ('revision', 'operations'), **{'x-json-bytes': 8 * 2**20})

PROJECT_OPERATIONS = {
    'list': ('GET', '/projects', 'List editing projects shared with the editor page. Then get one to read its revision and clip IDs.'),
    'get': ('GET', '/projects/{id}', 'Read a timeline and authenticated source URLs. Read its revision and clip IDs before editing.'),
    'create': ('POST', '/projects', 'Create an editor timeline. Send {"project": {"name": "..."}}; the rest of an empty timeline is filled in.'),
    'write': ('PUT', '/projects/{id}', 'Replace the whole timeline. To remove, insert, move or trim clips use freevideo_editor_operations instead. First get the project and preserve its id and revision; recompute from error.project on project_changed.'),
    'operations': ('POST', '/projects/{id}/operations', 'Apply 1-500 timeline edits atomically and save once. First get revision and clip IDs; on project_changed recompute from error.project, and on clip_busy wait for generation to finish.'),
    'generate': ('POST', '/projects/{id}/generate', 'Make new picture and sound for selected clips or a frame range, as the page Generate does. First get revision and clip IDs; the parts are reserved at once and fill in as the returned job finishes.'),
    'export': ('POST', '/projects/{id}/export', 'Render one saved revision to an MP4 in the saved videos. First get the revision; wait for the returned job, then read its result video.'),
    'listen': ('POST', '/projects/{id}/listen', 'Listen to the timeline sound for subtitles: mode align times lines you give, transcribe writes down what is said. First get the revision; wait for the returned job, then add the lines with the subtitles edit. Nothing is saved; with no speech model for the language the call fails with no_speech_model, so write the lines by hand.'),
    'stems': ('POST', '/projects/{id}/stems', 'Split one clip\'s sound into dialogue, music and ambience on tracks a4-a6. First get the revision and clip ID; wait for the job, then read result.parts.'),
    'stems_export': ('POST', '/projects/{id}/stems/export', 'Save the separated dialogue, music and ambience of a split clip, with its original mix, as four wav files in the saved sounds. First get the revision and the split clip\'s ID; the answer lists the files at once.'),
    'voice_lines': ('POST', '/projects/{id}/voice/lines', 'Write down the lines of a selected sound clip, each with its start and end. First get the revision and clip ID; wait for the job, then read result.lines. Nothing is saved.'),
    'voice_replace': ('POST', '/projects/{id}/voice/replace', 'Say the lines you changed again in the original voice and put them where the originals were; unchanged lines keep their sound. Send the lines voice_lines gave, with text changed; wait for the job, then read result.lines for where each new line starts and ends.'),
    'voice_say': ('POST', '/projects/{id}/voice/say', 'Say a new line in the voice of a sound clip, as long as the empty stretch it is for; without seconds the text is read aloud and takes the time it needs. Wait for the job; result.source is the new sound and result.seconds its length. Nothing is placed by the job: the editor page lays it on the stretch.'),
    'voice_shorten': ('POST', '/projects/{id}/voice/shorten', 'Shorten one line to fit a number of seconds. The answer is a text; nothing is saved or spoken.'),
    'voice_estimate': ('POST', '/projects/{id}/voice/estimate', 'Estimate the seconds the changed lines take to make. The answer comes at once.'),
    'music': ('POST', '/projects/{id}/music', 'Compose music as long as the joined cut and lay it on sound track a2 at frame 0, under the video sound. First get the revision; a2 must be empty. Wait for the returned job; the first use downloads the model (20 GB).'),
    'finish_sound': ('POST', '/projects/{id}/finish_sound', 'Finish the sound of a joined cut in one job: split each clip\'s sound where offered, one score on a2, even dialogue, -18 LUFS, room tone. First get the revision; wait for the job.'),
}
PROJECT_TOOLS = dict(list='freevideo_projects', get='freevideo_project_read', create='freevideo_project_create',
                     write='freevideo_project_write', operations='freevideo_editor_operations',
                     generate='freevideo_project_generate', export='freevideo_export',
                     listen='freevideo_project_listen', music='freevideo_project_music', finish_sound='freevideo_project_finish_sound',
                     stems='freevideo_project_stems', stems_export='freevideo_project_stems_export',
                     voice_lines='freevideo_project_voice_lines', voice_replace='freevideo_project_voice_replace',
                     voice_say='freevideo_project_voice_say', voice_shorten='freevideo_project_voice_shorten', voice_estimate='freevideo_project_voice_estimate')

# The canvas: its route table and request shapes live with its handlers (agent/canvas.py).
from .canvas import (CANVAS_OPERATIONS, CANVAS_TOOLS, CREATED as CANVAS_CREATED, canvas_id, canvas_schema)  # noqa: E402

SESSION_OPERATIONS = {
    'create': ('POST', '/sessions', 'Create a work conversation for messages and plans shared with the user.'),
    'list': ('GET', '/sessions', 'List work conversations, most recently updated first.'),
    'get': ('GET', '/sessions/{id}', 'Read conversation metadata and whether the user stopped it.'),
    'events': ('GET', '/sessions/{id}/events', 'Read events, including user image attachments (name, original_name, width, height); text may be empty with attachments. To wait for the user, call freevideo_wait without id.'),
    'post': ('POST', '/sessions/{id}/events', 'Append a message or plan for the user. Steps are recorded by the server.'),
    'stop': ('POST', '/sessions/{id}/stop', 'Only the page user may stop a work conversation.'),
    'resume': ('POST', '/sessions/{id}/resume', 'Only the page user may continue a work conversation.'),
    'stage': ('POST', '/sessions/{id}/stage', 'Say which stage of the answer you are working on; the page shows its own words for it. Clears when you speak or start a task.'),
}
CARD_TASK = string(25, pattern=r'^q[0-9a-f]{24}$')
CARD_ANSWER = 'Answer the question of a card (card_task, from freevideo_wait): value in the form of answer_as, else text; declined: why you cannot.'
CARD_ANSWERS = dict(text=string(8000), value={'type': 'object'}, place={'type': 'object'}, declined=string(300))
SESSION_TOOLS = dict(create='freevideo_session_create', list='freevideo_sessions',
                     events='freevideo_session_events', post='freevideo_session_post', stage='freevideo_report_stage')


# Autopilot goes on to the end by itself: nothing asks first unless the user turned that on in Settings.
CONFIRM_DEFAULTS = dict(start=False, reshoot_seconds=None)


def confirm_settings():
    return obj(dict(start=dict(type='boolean', description='Ask before an agent starts shooting a film.'),
                    reshoot_seconds=nullable(number(0, 86400, description='Ask before an agent reshoot estimated to take '
                                                    'at least this long; null never asks.'))))


def session_metadata():
    return obj(dict(session=SESSION, title=nullable(dict(type='string')),
                    created_at=string(40), client=nullable(string(80)),
                    by=enum(('user', 'agent', 'builtin', 'system'))),
               ('session', 'title', 'created_at', 'client', 'by'))


def session_view():
    fields = session_metadata()['properties'].copy()
    fields.pop('session')
    fields.pop('by')
    fields.update(title=nullable(dict(type='string')))  # The user's own name for it may be long.
    fields.update(id=SESSION, updated_at=string(40), last_seq=number(0, integer=True), stopped={'type': 'boolean'})
    return obj(fields, fields)


# Where the user's words were written: at this computer, or on another device that opened FreeVideo here.
ORIGIN = enum(('host', 'device'))


def session_event(*, stored=False, agent_only=False, line=False, posting=False):
    """One event vocabulary for storage, HTTP, MCP and CLI; writers never supply envelope fields.

    line: a line of the conversation file itself, which keeps 0.6.18's shape (no context, see Sessions).
    posting: what a caller sends; `missing` goes to the canvas's turn and never into the conversation."""
    text = dict(type='string', maxLength=8000)
    variants = [obj(dict(type={'const': 'message'}, text=dict(type='string')), ('type', 'text')),
        obj(dict(type={'const': 'plan'}, shots=array(obj(dict(text=text, seconds=number(0)), ('text',)),
            1, 20000), total_seconds=number(0)), ('type', 'shots'))]
    if posting or agent_only:
        variants[0]['properties']['missing'] = string(80, description='On a last message about a canvas: what only the user can add, a few words')
    if not agent_only:
        variants[0]['properties']['mid'] = CHAT_ID
        variants[0]['properties']['attachments'] = array(CHAT_ATTACHMENT, 1, CHAT_ATTACHMENTS_READ)
        variants[0]['properties']['whitebox'] = {'type': 'boolean', 'description': 'The user chose a white-model preview for this request.'}
        if stored and not line:
            # Only on what readers get: never written by a writer nor into a line of the conversation file (0.6.18
            # drops a line with a field it does not know, and every line after it); kept beside the conversation.
            variants[0]['properties']['context'] = CHAT_CONTEXT
            variants[0]['properties']['from'] = ORIGIN
            variants[0]['properties']['plugin_guide'] = PLUGIN_GUIDE
            variants[0]['properties']['withdrawn'] = {'const': True}
        variants[0]['properties']['revises'] = dict(number(1, integer=True), description=(
            'The user rewrote their message with this seq: this one replaces it and what was written after it. '
            'The jobs started for it are stopped.'))
        from .errors import ERRORS
        variants += [obj(dict(type={'const': 'step'}, id=string(12, pattern=r'^st[0-9a-f]{10}$'),
            tool=string(200), summary=text, state=enum(('started', 'done', 'failed')),
            refs=obj(dict(drama=PRODUCTION, shot=SLUG, take=number(1, integer=True), job=JOB,
                          project=PROJECT, clip=CLIP, image=IMAGE, cast=CAST)), thumbs=array(SAVED, 0, 20000),
            why=text, error=enum(ERRORS)), ('type', 'tool', 'summary', 'state', *(['id'] if stored else []))),
            obj(dict(type={'const': 'confirm'}, id=CONFIRM_ID,
                question=text, estimate_seconds=number(0), state=enum(('asked', 'approved', 'declined')),
                width=number(0, integer=True), height=number(0, integer=True), seconds=number(0),
                beats=array(string(500), 1, 24, description='start: the outline of the film, one line a beat, as the user reads it.'),
                action=enum(('start', 'reshoot', 'publish', 'unpublish')), refs=obj(dict(drama=PRODUCTION, shot=SLUG)),
                plugin=obj(dict(id=PLUGIN_ID, card=enum(('plugin_publish', 'plugin_unpublish')),
                                preview=string(64, pattern=r'^[0-9a-f]{64}$')), ('id', 'card', 'preview'),
                           description='publish/unpublish: the plugin; the card reads what becomes public from GET /plugins/publishing/preview?digest=preview.'),
                whitebox=obj(dict(work=SAVED, seconds=number(0), summary=text), ('work',),
                             description='The rendered white-model preview the user is asked to approve.'),
                digest=string(64, pattern=r'^[0-9a-f]{64}$')),
                ('type', 'id', 'state'), **{'if': {'properties': {'state': {'const': 'asked'}}},
                                        'then': {'required': ['question']}}),
            obj(dict(type={'const': 'control'}, action=enum(('stopped', 'resumed', 'renamed', 'abandoned', 'retried')),
                title=dict(type='string'),
                refs=obj(dict(job=JOB), ('job',), description='retried: the job the user ran again on the page.')),
                ('type', 'action'),
                **{'if': {'properties': {'action': {'const': 'renamed'}}},
                   'then': {'required': ['title']}, 'else': {'not': {'required': ['title']}}})]
    if stored:
        for variant in variants:
            variant['properties'].update(seq=number(1, integer=True), at=string(40),
                by=enum(('user', 'agent', 'builtin', 'system')), client=string(80))
            variant['required'] += ['seq', 'at', 'by']
    return {'type': 'object', 'oneOf': variants, 'x-discriminator': 'type'}


def session_schema(name):
    if name == 'create':
        return obj(dict(title=nullable(dict(type='string'))))
    if name == 'list':
        return obj(dict(limit=number(1, 200, integer=True, default=50), before=SESSION))
    if name == 'events':
        return obj(dict(after=number(0, integer=True, default=0), wait=number(0, 25, default=0),
                        limit=number(1, 500, integer=True, default=500)))
    if name == 'post':
        return session_event(posting=True)
    if name == 'stage':
        return obj(dict(stage=STAGE), ('stage',))
    return EMPTY


def project_schema(name):
    from .edit import MAX_OPERATIONS
    if name in ('create', 'write'):
        text = ('A new timeline: {"name": "..."} is enough (width and height if not 1344x768); the rest is filled in. Add clips with insert operations afterwards.'
                if name == 'create' else 'The whole project record as you read it, with your changes; validated by the shared editor save.')
        return obj(dict(project={'type': 'object', 'description': text}, ref=REF), ('project',))
    ids = array(CLIP, 1, 500)
    revision = number(1, integer=True, description='Revision you read; a later save returns project_changed.')
    if name == 'generate':
        job = generate()['properties']
        frames = number(1, 10**7, integer=True)
        target = {'oneOf': [
            obj(dict(clip_ids=ids), ('clip_ids',), description='Regenerate the selected picture clips in place.'),
            obj(dict(start=EDITOR_FRAME, frames=frames, parts=array(frames, 1, 64, description='Part lengths that add up to frames; omitted parts follow what this device can make.')),
                ('start', 'frames'), description='Fill a timeline range, continuing from the picture before it.')]}
        settings = obj({k: job[k] for k in ('seed', 'quality', 'sampling', 'loras', 'force_regenerate')},
                       description='Generation settings; part i uses seed + i.')
        return obj(dict(revision=revision, text=dict(type='string'), target=target,
                        settings=settings, ref=REF), ('revision', 'target'))
    if name == 'export':
        return obj(dict(revision=revision, ref=REF), ('revision',))
    if name == 'listen':
        return obj(dict(revision=revision, **LISTEN_FIELDS, ref=REF), ('revision', 'mode'))
    if name == 'music':
        return obj(dict(revision=revision, **MUSIC_FIELDS, ref=REF), ('revision', 'caption'))
    if name == 'finish_sound':
        return obj(dict(revision=revision, **SOUND_FIELDS, ref=REF), ('revision',))
    if name in ('stems', 'stems_export'):
        return obj(dict(revision=revision, **STEMS_FIELDS, **(STEMS_LAY if name == 'stems' else {}), ref=REF), ('revision', 'clip_id'))
    if name == 'voice_lines':
        return obj(dict(revision=revision, **VOICE_LINES_FIELDS, ref=REF), ('revision', 'selection'))
    if name == 'voice_replace':
        return obj(dict(revision=revision, **VOICE_FIELDS, ref=REF), ('revision', 'selection', 'lines', 'recognition'))
    if name == 'voice_say':
        return obj(dict(revision=revision, **VOICE_SAY_FIELDS, ref=REF), ('revision', 'text', 'voice'))
    if name == 'voice_shorten':
        return obj(dict(revision=revision, **VOICE_SHORTEN_FIELDS, ref=REF), ('revision', 'line', 'target_seconds'))
    if name == 'voice_estimate':
        return obj(dict(revision=revision, **VOICE_ESTIMATE_FIELDS, ref=REF), ('lines',))
    if name != 'operations':
        return EMPTY
    fields = {
        'insert': (dict(source=EDITOR_SOURCE, at=EDITOR_FRAME), ('source',), 'Insert picture and sound from a source. Omit at to append at the timeline end. A work brings the description it was generated from. Then write the new picture clip\'s note.'),
        'split': (dict(clip_ids=ids, frame=EDITOR_FRAME), ('clip_ids', 'frame'), 'Cut selected clips and their linked partners. The frame must be inside a selected segment.'),
        'trim': (dict(clip_ids=ids, frame=EDITOR_FRAME, edge=enum(('start', 'end'))), ('clip_ids', 'frame', 'edge'), 'Trim a selected edge at the frame. The frame must be inside a selected segment.'),
        'remove': (dict(clip_ids=ids), ('clip_ids',), 'Remove selected clips and linked partners. Use clip IDs from this revision.'),
        'remove_gaps': (dict(gap=nullable(obj(dict(track=enum(('v1', 'a1', 'a2')), start=EDITOR_FRAME), ('track', 'start')))), (), 'Close a gap or all gaps when gap is omitted or null. Get the timeline first to identify a gap by track and start.'),
        'duplicate': (dict(clip_ids=ids), ('clip_ids',), 'Duplicate selected clips after themselves. Use clip IDs from this revision.'),
        'copy': (dict(clip_ids=ids, at=EDITOR_FRAME), ('clip_ids', 'at'), 'Copy selected clips to a timeline frame. Use clip IDs from this revision.'),
        'move': (dict(clip_ids=ids, frames=number(-10**7, 10**7, integer=True)), ('clip_ids', 'frames'), 'Move selected clips by a signed relative frame offset. Use clip IDs from this revision; linked partners move together.'),
        'describe': (dict(clip_ids=ids, text=dict(type='string')), ('clip_ids', 'text'), 'Set the description of selected clips. Use clip IDs from this revision and one paragraph of text.'),
        'set_ref': (dict(clip_ids=ids, ref=dict(type='string', maxLength=128, pattern=r'^[A-Za-z0-9_-]{0,128}$')), ('clip_ids', 'ref'), 'Set an outside shot reference on selected clips. Use clip IDs from this revision; an empty ref removes it.'),
        'note': (dict(clip_ids=ids, text=dict(type='string', maxLength=400)), ('clip_ids', 'text'), 'Write the one line the user sees under selected picture clips; without it they see the start of the generation text. Do it after you add, generate or change a clip: in the user\'s language, what is in the picture, subject first ("Train through morning mist"); a short clip shows only the first few characters. Not the clip\'s position (opening, part 2) and not its progress. Up to 120 characters on one line; an empty text removes it. It never changes the description used for generation.'),
        'use_version': (dict(clip_id=CLIP, index=number(0, 49, integer=True)), ('clip_id', 'index'), 'Restore a stored clip version. First get the clip ID and its versions array; index is zero based.'),
        'subtitles': (dict(cues=dict(type='array', minItems=1, items=obj(dict(start=EDITOR_FRAME, frames=number(1, 10**7, integer=True), text=dict(type='string', minLength=1, maxLength=400)),
                                         ('start', 'frames', 'text'))), replace=dict(type='boolean')), ('cues',),
                      'Add subtitle lines as one undo step on the subtitle track (created if missing). Each cue is a start frame, a length in frames and one or two lines of text; cues may not overlap each other or lines already there. replace: true swaps the whole track.'),
    }
    operations = [obj(dict(op={'const': op}, **props), ('op', *required), description=description)
                  for op, (props, required, description) in fields.items()]
    return obj(dict(revision=number(1, integer=True), operations=array(
        {'oneOf': operations, 'x-discriminator': 'op'}, 1, MAX_OPERATIONS), ref=REF), ('revision', 'operations'))


LABELS = ('front', 'three_quarter', 'side', 'back', 'face', 'sheet', 'other')


def cast_route_table():
    rows = ['| Operation | HTTP | Next step |', '|---|---|---|']
    for name, (method, suffix, summary) in CAST_OPERATIONS.items():
        rows.append('| %s | `%s P%s` | %s |' % (name, method, suffix, summary))
    return '\n'.join(rows)


def drama_route_table():
    rows = ['| Operation | HTTP | Next step |', '|---|---|---|']
    for name, (method, suffix, summary) in DRAMA_OPERATIONS.items():
        rows.append('| %s | `%s P%s` | %s |' % (name, method, suffix, summary))
    return '\n'.join(rows)


CAST_REFERENCE = {'enum': [None, 'cards', 'partial', 'missing', 'inherited', 'own'],
                  'description': 'How the shot carries cast cards: cards; partial (cast_omitted did not fit at all, or '
                                 'cast_voice_omitted came without their voice); missing '
                                 '(a card was deleted, cast_missing shoot from text); inherited (a film made before continuing '
                                 'shots carried cards); own (the shot names its own first frame without references, or an empty list of references); null.'}


def production_response():
    paused = {'type': ['object', 'null'], 'properties': dict(at=string(), by=enum(('user',)))}
    counts = obj(dict(completed=number(0, integer=True), total=number(0, integer=True)), ('completed', 'total'))
    progress = obj(dict(takes=counts, shots=counts,
        running=dict(type='array', items=obj(dict(shot=SLUG, take=number(1, integer=True), fraction=number(0, 1)),
                                           ('shot', 'take', 'fraction'))),
        join=obj(dict(completed={'type': 'boolean'}, fraction=number(0, 1)), ('completed', 'fraction')),
        fraction=number(0, 1, description='Time-weighted when every estimate is known; otherwise work-item counts.'),
        elapsed_seconds=number(0, description='Seconds since start excluding user pauses; stops at completion or cancellation.'),
        estimate_seconds=nullable(number(0)), remaining_seconds=nullable(number(0))),
        ('takes', 'shots', 'running', 'join', 'fraction', 'elapsed_seconds', 'estimate_seconds', 'remaining_seconds'))
    over_budget = nullable({'oneOf': [
        obj(dict(reason=enum(('elapsed',)), elapsed_seconds=number(0), estimate_seconds=number(0)),
            ('reason', 'elapsed_seconds', 'estimate_seconds')),
        obj(dict(reason=enum(('reshoot',)), shot=SLUG, estimate_seconds=number(600)),
            ('reason', 'shot', 'estimate_seconds'))]})
    return dict(type='object', properties=dict(id=PRODUCTION, title={'type': ['string', 'null']},
        revision=number(1, integer=True), changed={'type': 'boolean'}, paused=paused,
        progress=progress, over_budget=over_budget,
        fraction=number(0, 1, description='Only in unchanged compact replies.'),
        elapsed_seconds=number(0, description='Only in unchanged compact replies; excludes user pauses.'),
        stalled={'type': ['object', 'null'], 'properties': dict(code=string(), message=string(), at=string())},
        status=enum(('shooting', 'needs_choice', 'ready', 'joining', 'finished', 'cancelled', 'paused')),
        screenplay={'type': 'object'}, director=enum(('agent', 'builtin')), created_at=string(), updated_at=string(),
        shots=dict(type='array', items=dict(type='object', properties=dict(id=SLUG, index=number(1, integer=True),
            continues={'type': 'boolean'}, chosen={'type': ['integer', 'null']}, chosen_by={'type': ['string', 'null']},
            cast_reference=CAST_REFERENCE, cast_omitted=dict(type='array', items=string()),
            cast_voice_omitted=dict(type='array', items=string()),
            cast_missing=dict(type='array', items=string()),
            cast_pictures_each=dict(type=['integer', 'null'], description='Most pictures one person carries in this shot: two (the sheet of every view and the face close-up).'),
            takes=dict(type='array', items=dict(type='object', properties=dict(take=number(1, integer=True), job=REF,
                task={'oneOf': [JOB, {'type': 'null'}]}, generation=number(0, integer=True), seed=number(0, integer=True),
                stale={'type': 'boolean'}, error={'type': ['object', 'null']},
                cast={'type': ['object', 'null'], 'additionalProperties': number(1, integer=True)})))))),
        todo=dict(type='array', items={'type': 'object'}), decisions=dict(type='array', items={'type': 'object'}),
        join={'type': ['object', 'null']}, outputs=dict(type='array', items={'type': 'object'})),
        required=['id', 'revision', 'status', 'paused'])


def safe_pointer(path):
    """A field pointer that never repeats supplied keys, names, tokens or prompts."""
    path = path if isinstance(path, str) else ''
    return '/'.join(p if not p or re.fullmatch(r'[A-Za-z0-9_-]{1,64}', p) else '?' for p in path.split('/')) if path else '/'


def problem_diagnostic(path, message):
    """The shared diagnostic shape for a domain problem whose text a validator wrote."""
    path = safe_pointer(path)
    rule = message if isinstance(message, str) else 'valid'
    rule = rule.replace('\n', ' ')[:200]
    return dict(path=path, field=path, allowed=rule, got='invalid', message='%s %s.' % (path, rule.rstrip('.')),
                next='Correct %s and retry.' % path, _safe=True)


FEW_FIELDS = 12     # of an object whose names an unknown field's answer lists


def diagnostic(path, allowed, got, *, nearest=None, missing=False, reason=None):
    # Field pointers are not file paths. Never echo supplied text, names, tokens or prompts.
    path = path or '/'
    actual = 'missing' if missing else repr(got) if got is None or type(got) in (bool, int, float) else (
        '<string length %d>' % len(got) if isinstance(got, str) else '<%s>' % type(got).__name__)
    action = ('Use %s %s.' % (path, ' or '.join(map(str, nearest)))) if nearest else 'Set %s to %s.' % (path, allowed)
    found = dict(path=path, field=path, allowed=allowed, got=actual,
                 message='%s must be %s; received %s.' % (path, allowed, actual), next=action, _safe=True)
    if reason:
        found['reason'] = reason  # a stable name for a refusal pages tell apart (spec.fast_problems)
    return found


def prefix_diagnostic(error, prefix):
    if not prefix:
        return error
    path = error['path']
    return dict(error, path=prefix + path, field=prefix + path,
                message=error['message'].replace(path, prefix + path, 1),
                next=error.get('next', '').replace(path, prefix + path, 1))


def _type(value, kind):
    return {'object': isinstance(value, dict), 'array': isinstance(value, list), 'string': isinstance(value, str),
            'boolean': type(value) is bool, 'integer': type(value) is int,
            'number': type(value) is int or type(value) is float and math.isfinite(value), 'null': value is None}.get(kind, True)


def issues(schema, value, path='', *, refs=False):
    """Collect all violations, including independent cross-field rules. No mutation."""
    if refs:
        schema = batch_references(schema)
    if schema is not True and schema is not False and schema.get('x-job-kind') == 'generate':
        from .. import video_request
        if video_request.named(value):          # another video model has sides, rates and steps of its own
            return issues(schema, video_request.as_ours(value), path) + video_request.problems(value, path, diagnostic)
    if schema is True:
        return []
    if schema is False:
        return [diagnostic(path, 'absent in this combination', value)]
    errors = []
    if schema.get('x-media') is not None and isinstance(value, str):
        return issues(FILE, value, path + '/file', refs=refs)
    def bad(allowed, got=value, suffix='', **kw):
        errors.append(diagnostic(path + suffix, allowed, got, **kw))
    if schema.get('x-submission'):
        return issues(schema['oneOf'][1 if isinstance(value, dict) and 'jobs' in value else 0], value, path)
    if schema.get('x-discriminator') and isinstance(value, dict):
        if schema['x-discriminator'] != 'kind':
            field = schema['x-discriminator']
            variants = {s['properties'][field]['const']: s for s in schema['oneOf']}
            selected = value.get(field)
            if not isinstance(selected, str) or selected not in variants:
                return [diagnostic(path + '/' + field, ', '.join(variants), selected)]
            return issues(variants[selected], value, path, refs=refs)
        kind = value.get('kind', 'generate')
        kinds = [s.get('x-job-kind') for s in schema['oneOf']]
        if not isinstance(kind, str) or kind not in kinds:
            return [diagnostic(path + '/kind', ', '.join(kinds), kind)]
        chosen = next(s for s in schema['oneOf'] if s.get('x-job-kind') == kind)
        return issues(chosen, value, path, refs=refs)
    for rule in schema.get('allOf', []):
        errors += issues(rule, value, path)
    if 'if' in schema:
        rule = schema.get('then', True) if not issues(schema['if'], value) else schema.get('else', True)
        errors += issues(rule, value, path)
    if 'not' in schema and not schema.get('x-derived') and not issues(schema['not'], value):
        errors.append(diagnostic(path, 'a permitted field combination', value))
    if 'oneOf' in schema or 'anyOf' in schema:
        # Structural unions choose the most specific applicable branch, then
        # retain its field diagnostics instead of an opaque union error.
        def compatible(rule):
            if isinstance(rule, bool):
                return rule
            if 'oneOf' in rule or 'anyOf' in rule:
                return any(compatible(r) for r in rule.get('oneOf', rule.get('anyOf')))
            if isinstance(rule, bool):
                return rule
            if isinstance(value, dict) and rule.get('required'):
                if not all(k in value for k in rule['required']):
                    return False
            kinds = rule.get('type')
            return not kinds or any(_type(value, k) for k in (kinds if isinstance(kinds, list) else [kinds]))
        variants = schema.get('oneOf', schema.get('anyOf'))
        choices = [r for r in variants if compatible(r)] or variants
        branches = [issues(s, value, path, refs=refs) for s in choices]
        valid = sum(not e for e in branches)
        if valid > 1 and 'oneOf' in schema:
            errors.append(diagnostic(path, 'exactly one permitted alternative', value))
        if not valid:
            errors += min(branches, key=lambda e: (any('must be object' in r['message'] for r in e), len(e)))
            try:
                errors += cross_issues(schema, value, path)
            except (TypeError, KeyError, AttributeError, ValueError):
                pass
            return errors
    types = schema.get('type')
    if types and not any(_type(value, t) for t in (types if isinstance(types, list) else [types])):
        bad(str(types)); return errors
    if value is None:
        return errors
    if 'const' in schema and value != schema['const']:
        bad(repr(schema['const']))
    if 'enum' in schema and value not in schema['enum']:
        bad('one of ' + ', '.join(map(str, schema['enum'])))
    if type(value) in (int, float):
        low, high, step = schema.get('minimum'), schema.get('maximum'), schema.get('multipleOf')
        if 'exclusiveMinimum' in schema and value <= schema['exclusiveMinimum']:
            bad('greater than %s' % schema['exclusiveMinimum'])
        if 'exclusiveMaximum' in schema and value >= schema['exclusiveMaximum']:
            bad('less than %s' % schema['exclusiveMaximum'])
        finite = type(value) is int or math.isfinite(value)
        if not finite or low is not None and value < low or high is not None and value > high or step and value % step:
            allowed = '%s from %s to %s' % ('a multiple of %s' % step if step else schema.get('type', 'number'), low, high)
            nearest = None
            if step and finite:
                base = math.floor(max(low, min(high, value)) / step) * step
                candidates = {v for v in (base - step, base, base + step, low, low + step, high - step, high)
                              if low <= v <= high}
                nearest = sorted(sorted(candidates, key=lambda v: (abs(v - value), v))[:2])
            bad(allowed, nearest=nearest)
    if isinstance(value, str):
        if (len(value) < schema.get('minLength', 0) or len(value) > schema.get('maxLength', float('inf'))
                or schema.get('minLength') and not value.strip() or '\x00' in value):
            bad('a nonempty string of at most %s characters' % schema.get('maxLength', 'the documented limit'))
        pattern = schema.get('pattern')
        if pattern:
            if not re.fullmatch(pattern, value):
                if schema == FILE:
                    bad('a relative input file returned by media upload', suffix='/file' if schema.get('x-media') else '')
                else:
                    bad('a string matching ' + pattern)
    if isinstance(value, list):
        if not schema.get('minItems', 0) <= len(value) <= schema.get('maxItems', float('inf')):
            bad('a list of %d to %s items' % (schema.get('minItems', 0), schema.get('maxItems', 'unlimited')))
        for i, child in enumerate(value):
            errors += issues(schema.get('items', {}), child, path + '/' + str(i), refs=refs)
    if isinstance(value, dict):
        props = schema.get('properties', {})
        if schema.get('additionalProperties') is False:
            unknown = sorted(value.keys() - props.keys())
            for key in unknown:
                bad('absent (unknown field)', value[key], '/<unknown>')
            # The name that was sent is not repeated; those there are, where they are few, say what to send instead.
            if unknown and len(props) <= FEW_FIELDS:
                known = 'Leave it out: the fields here are %s.' % ', '.join(sorted(props)) if props else 'Leave it out: there are no fields here.'
                for error in errors[-len(unknown):]:
                    error['next'] = known
        for key in schema.get('required', []):
            if key not in value:
                bad('present', None, '/' + pointer(key), missing=True)
        for key, child in value.items():
            if key in props:
                errors += issues(props[key], child, path + '/' + pointer(key), refs=False)
    if schema.get('x-json-bytes'):
        try:
            if len(json.dumps(value, allow_nan=False)) > schema['x-json-bytes']:
                bad('JSON of at most %d bytes' % schema['x-json-bytes'])
        except (TypeError, ValueError):
            bad('finite JSON')
    # Cross-field constraints only run on structurally sound subtrees.
    try:
        errors += cross_issues(schema, value, path)
    except (TypeError, KeyError, AttributeError, ValueError):
        pass  # Ill-typed subtrees already have structural diagnostics.

    return errors


def cross_issues(schema, value, path):
    errors = []
    def bad(field, allowed, got=None):
        errors.append(diagnostic(path + '/' + field, allowed, got))
    if schema.get('x-image-loras'):
        from ..image_gen.loras import MESSAGE_ZH, validate_selection
        try:
            validate_selection(value)
        except ValueError as error:
            errors.append(diagnostic(path, MESSAGE_ZH[str(error)], None))
    flags = schema.get('x-media')
    if flags is not None:
        item = {'file': value} if isinstance(value, str) else value
        if flags['clip'] and item.get('end') is not None and item['end'] <= item.get('start', 0):
            bad('end', 'later than start', item['end'])
    kind = schema.get('x-job-kind')
    if kind == 'image':
        if value.get('people') and value.get('images'):
            bad('images', 'omitted when people is supplied', value['images'])
        if value.get('scene_image') and not value.get('people'):
            bad('scene_image', 'omitted unless people is supplied', value['scene_image'])
        for i, person in enumerate(value.get('people', [])):
            if 'feet' in person and person['feet'] < person.get('height', .62):
                bad('people/%d/feet' % i, 'at least the figure height, so the figure fits inside the frame', person['feet'])
    if kind == 'generate':
        if value.get('fps') is not None:
            from ..video_models import row as video_model
            rates = [one['fps'] for one in video_model(None)['rates']]
            if value['fps'] not in rates:
                bad('fps', ' or '.join('%g' % one for one in rates), value['fps'])
        # What a Mac does not take of these is said with the job (jobs.continuation_problems).
        if value.get('continue_from') and isinstance(value.get('media'), dict) and value['media'].get('first') is not None:
            bad('media', 'no first frame when continue_from is supplied: the video goes on from the last pictures of that one', value['media'])
        if value.get('refine_from') is None:
            custom = value.get('sampling', {})
            two, base, refine = QUALITY[value.get('quality', 'light')]
            two, base, refine = custom.get('two_pass', two), custom.get('base_steps', base), custom.get('refine_steps', refine)
            from ..two_pass import validate_steps
            try:
                validate_steps(base, refine, two)
            except ValueError:
                bad('sampling', 'two-pass refine_steps=3 or refine_steps below base_steps', custom)
            if value.get('preview') and two and base != 8:
                bad('sampling', 'base_steps=8 for a preview, the only first-pass count that runs two-pass', custom)
    if kind == 'vlm':
        rows = value['questions'] if isinstance(value['questions'], list) else [value['questions']]
        count = sum(len(r.get('images', [])) + (r.get('video', {}).get('frames', 6) if isinstance(r.get('video'), dict)
                   else 6 if r.get('video') else 0) for r in rows if isinstance(r, dict))
        if count > 24:
            bad('questions', 'at most 24 images and sampled frames', count)
    if schema.get('x-editor-document'):
        errors += editor_issues(value, path, document=True)
    if schema.get('x-editor-recipe'):
        from .edit import _color, _aspect
        for i, operation in enumerate(value.get('operations', [])):
            if not isinstance(operation, dict):
                continue
            for key in ('color', 'fill', 'stroke', 'outline'):
                color = operation.get(key)
                if color is not None and type(color) is not bool:
                    try:
                        _color(color, '')
                    except (ValueError, TypeError):
                        bad('operations/%d/%s' % (i, key), 'a supported CSS colour', color)
            for key in ('ratio', 'to') if operation.get('op') in ('crop', 'pad', 'extend') else ():
                if key in operation:
                    try:
                        _aspect(operation[key], {'w': 1, 'h': 1}, (1, 1), '')
                    except (ValueError, TypeError):
                        bad('operations/%d/%s' % (i, key), 'an editor ratio or positive W:H', operation[key])
    return errors


def validate(schema, value, *, refs=False):
    from .spec import SpecError
    errors = issues(schema, value, refs=refs)
    if errors:
        raise SpecError(errors)
    return value


def validate_job(value, *, local=False, refs=False, page=False):
    return validate(job_schema.shared(local=local, refs=refs, page=page), value)


def request_contract(method, path, *, local=False):
    definitions = contracts(local=local)
    key = method, path
    if key not in definitions:
        path = re.sub(r'/jobs/j[0-9a-f]{12}/', '/jobs/{id}/', path)
        path = re.sub(r'/cast/c[0-9a-f]{12}(?=/|$)', '/cast/{id}', path)
    definition = definitions.get((method, path))
    return definition['body'] if definition else None


def editor_issues(value, path, *, document=False, source_size=None, target=None, resolve=None):
    """Reuse editor validation without rendering or writing any files."""
    from . import edit
    try:
        if document or isinstance(value, dict) and value.get('version') == 2:
            edit._check(value)
        elif source_size is not None:
            edit.compile_recipe(value, source='input', source_size=source_size, target=target, resolve=resolve)
        else:
            # Static operation fields are generated from describe(). Geometry
            # needs the actual image and is checked by ComfyPort before commit.
            return issues(edit_recipe.shared(), value, path)
    except (ValueError, TypeError, KeyError, AttributeError):
        # Renderer errors may contain user-supplied field names or filenames.
        return [diagnostic(path, 'a valid editor document or recipe for the source dimensions', None)]
    return []


def preflight_submission(value):
    """Complete static client preflight before the first upload."""
    from .spec import SpecError
    problems = []
    batch = isinstance(value, dict) and 'jobs' in value
    rows = value['jobs'] if batch else [value]
    names, count = set(), 0
    def walk(item, path):
        if isinstance(item, list):
            for i, child in enumerate(item):
                walk(child, path + '/' + str(i))
        elif isinstance(item, dict):
            for key, child in item.items():
                if key == 'edit':
                    problems.extend(editor_issues(child, path + '/edit'))
                elif key != 'metadata':
                    walk(child, path + '/' + pointer(key))
        elif isinstance(item, str) and item.startswith('@') and (path.rsplit('/', 1)[-1] in ('from_job', 'refine_from') or re.search(r'/(after|clips)/[0-9]+$', path)):
            if item[1:] not in names:
                problems.append(diagnostic(path, 'an earlier batch ref', item))
    for i, row in enumerate(rows):
        path = '/jobs/%d' % i if batch else ''
        count += row.get('takes', 1)
        if row.get('kind', 'generate') == 'generate' and not row.get('refine_from'):
            from .. import video_request
            from .spec import canvas_size
            try:
                if not video_request.named(row):        # another model's grid: video_request.problems
                    canvas_size(row)
            except SpecError as error:
                problems.extend(prefix_diagnostic(e, path) for e in error.errors)
        walk(row, path)
        if batch and row.get('ref'):
            if row['ref'] in names:
                problems.append(diagnostic(path + '/ref', 'a unique batch ref', row['ref']))
            names.add(row['ref'])
    if count > MAX_BATCH:
        problems.append(diagnostic('/jobs', 'at most %d jobs after takes expansion' % MAX_BATCH, count))
    if problems:
        raise SpecError(problems)


def defaults(schema, value):
    """Fill only defaults for fields on this object (not alternative representations)."""
    return {k: deepcopy(v['default']) for k, v in schema.get('properties', {}).items() if 'default' in v} | value


def query_values(schema, query):
    value = dict(query)
    for key, rule in schema.get('properties', {}).items():
        if key in value and rule.get('type') in ('number', 'integer'):
            try:
                value[key] = (int if rule['type'] == 'integer' else float)(value[key])
            except (TypeError, ValueError, OverflowError):
                pass
    validate(schema, value)
    return defaults(schema, value)


def _told(contract):
    """A contract as a client reads it: while plugins are closed, without what only plugins use. What is checked when a call
    comes in stays whole, so an event kept from when they were open is still read."""
    if plugin_publishing_enabled():
        return contract
    if isinstance(contract, dict):
        kept = {key: _told(value) for key, value in contract.items()}
        if isinstance(kept.get('enum'), list):
            kept['enum'] = [value for value in kept['enum'] if value not in ('publish', 'unpublish') and not str(value).startswith('plugin_')]
        if isinstance(kept.get('properties'), dict) and 'confirm' == (kept['properties'].get('type') or {}).get('const'):
            kept['properties'].pop('plugin', None)
        if isinstance(kept.get('properties'), dict):
            kept['properties'].pop('plugin_guide', None)
        return kept
    return [_told(value) for value in contract] if isinstance(contract, (list, tuple)) else contract


def _for_clients(make):
    @functools.wraps(make)
    def told():
        return _told(make())
    return told


@_for_clients
def schemas():
    return dict(api_version=API_VERSION, job=dict(job_schema(), **{'$schema': S, '$defs': {
        k: f() for k, f in KINDS.items()}}), batch=batch_schema(), production=drama_schema('start'),
        drama={name: drama_schema(name) for name in DRAMA_OPERATIONS}, production_view=production_response(),
        cast={name: cast_schema(name) for name in CAST_OPERATIONS}, cast_view=cast_view(),
        projects={name: project_schema(name) for name in PROJECT_OPERATIONS},
        canvas={name: canvas_schema(name) for name in CANVAS_OPERATIONS},
        imports=dict(upload=import_upload(), item=import_view()),
        images={name: image_schema(name) for name in IMAGE_OPERATIONS},
        whitebox={name: whitebox_schema(name) for name in WHITEBOX_OPERATIONS},
        sessions=dict(event=session_event(stored=True), meta=session_view(),
                      **{name: session_schema(name) for name in SESSION_OPERATIONS}),
        confirmations=confirm_settings(), image_result=image_result())


@_for_clients
def openapi():
    from .errors import ERRORS, listed
    paths = {}
    for (method, suffix), contract in contracts().items():
        path = suffix if suffix.startswith('/freevideo/') else PREFIX + suffix
        operation = dict(summary=contract['summary'], security=[] if contract.get('auth') is False else [{'bearer': []}],
            responses={str(contract.get('status', 200)): {'description': 'Success'},
                       **{str(status): {'description': 'Agent error', 'content': {'application/json': {'schema': {
                           'type': 'object', 'properties': {'error': {'$ref': '#/components/schemas/Error'}}}}}}
                          for status in sorted({r[0] for r in listed().values() if r[0] >= 400})}})
        if contract.get('auth') is False and (method != 'GET' or contract.get('page_cookie')):
            operation['security'] = [{'page': []}]
        if contract.get('raw_body'):
            operation['requestBody'] = dict(required=True, content={'application/octet-stream': {'schema': {
                'type': 'string', 'format': 'binary', 'maxLength': MAX_CHAT_ATTACHMENT_BYTES}}})
        if contract.get('page_ok'):
            operation['security'] = [{'bearer': []}, {'page': []}]
        if contract.get('page_or_token'):
            operation['security'] = [{'page': []}] if suffix.endswith(('/stop', '/resume')) else [{'bearer': []}, {'page': []}]
        if contract['body'] is not None:
            content = {'application/json': {'schema': deepcopy(contract['body'])}}
            if contract.get('multipart'):
                content['multipart/form-data'] = {'schema': obj({'file': {'type': 'string', 'format': 'binary'}}, ('file',))}
                if suffix == '/imports':
                    content['multipart/form-data']['schema']['properties']['ref'] = REF
            operation['requestBody'] = dict(required=not contract.get('optional_body', False), content=content)
        operation['parameters'] = [dict(name=k, **{'in': 'query'}, required=k in contract['query'].get('required', []), schema=v)
                                   for k, v in contract['query']['properties'].items()]
        operation['parameters'] += [dict(name=k, **{'in': 'path'}, required=True,
                                        schema=contract.get('path', {}).get('properties', {}).get(k, JOB if k == 'id' else string()))
                                    for k in re.findall(r'\{(.*?)\}', path)]
        if contract.get('idempotent'):
            operation['parameters'].append(dict(name='Idempotency-Key', **{'in': 'header'}, required=False, schema=REF))
        if suffix == '/freevideo/agent/chat/attach':
            operation['parameters'].append(dict(name='X-FreeVideo-CSRF', **{'in': 'header'}, required=True,
                schema=string(128), description='The page session CSRF token.'))
        if contract.get('page_ok'):
            operation['parameters'].append(dict(name='X-FreeVideo-CSRF', **{'in': 'header'}, required=False,
                schema=string(128), description='With the freevideo_agent_page cookie, in place of the token.'))
        if contract.get('page_or_token'):
            operation['parameters'].append(dict(name='X-FreeVideo-CSRF', **{'in': 'header'}, required=False,
                schema=string(128), description='Required with the freevideo_agent_page cookie, including reads.'))
        if suffix == '/sessions/{id}/events' and method == 'GET':
            operation['parameters'].append(dict(name='Last-Event-ID', **{'in': 'header'}, required=False,
                schema=number(0, integer=True), description='SSE resume cursor; overrides after.'))
        content_type, response_schema = 'application/json', {'type': 'object'}
        if suffix == '/jobs' and method == 'POST':
            response_schema = {'$ref': '#/components/schemas/Submitted'}
        elif suffix == '/jobs' and method == 'GET':
            response_schema = obj({'jobs': {'type': 'array', 'items': {'$ref': '#/components/schemas/Job'}}})
        elif suffix in ('/jobs/{id}', '/jobs/{id}/cancel', '/jobs/{id}/resume'):
            response_schema = {'$ref': '#/components/schemas/JobAnswer'}
        elif '/drama/{id}' in suffix and not suffix.endswith('/sheet') or suffix == '/drama' and method == 'POST':
            response_schema = production_response()
        elif suffix == '/confirmations':
            response_schema = obj(confirm_settings()['properties'], ('start', 'reshoot_seconds'))
        elif suffix in ('/cast', '/freevideo/agent/cast') and method == 'POST' or (
                suffix in ('/cast/{id}', '/freevideo/agent/cast/{id}') and method in ('GET', 'PATCH')):
            response_schema = {'$ref': '#/components/schemas/CastCard'}
        elif suffix in ('/cast/{id}/generate', '/freevideo/agent/cast/{id}/generate'):
            response_schema = obj(dict(job=JOB, jobs=array(JOB, 1, 5),
                                       card={'$ref': '#/components/schemas/CastCard'}), ('job', 'jobs', 'card'))
        elif suffix.startswith('/sessions'):
            response_schema = (obj(dict(events=array(session_event(stored=True), 0, 500),
                last_seq=number(0, integer=True), stopped={'type': 'boolean'}, next=string(600)), ('events', 'last_seq', 'stopped'))
                if suffix.endswith('/events') and method == 'GET' else session_event(stored=True)
                if suffix.endswith(('/events', '/stop', '/resume')) else
                obj(dict(sessions=array(session_view(), 0, 200), next_before=nullable(SESSION)), ('sessions', 'next_before'))
                if suffix == '/sessions' and method == 'GET' else session_view())
        elif suffix.endswith('/events'):
            content_type, response_schema = 'text/event-stream', {'type': 'string'}
        elif suffix == '/imports':
            response_schema = obj({'import': import_view()}, ('import',)) if method == 'POST' else obj(
                {'items': array(import_view())}, ('items',))
        elif suffix == '/freevideo/agent/chat/attach':
            response_schema = obj(dict(CHAT_ATTACHMENT['properties'], bytes=number(1, MAX_CHAT_ATTACHMENT_BYTES, integer=True)),
                                  (*CHAT_ATTACHMENT['required'], 'bytes'))
        elif suffix == '/freevideo/agent/chat/attachment':
            content_type, response_schema = 'image/png', {'type': 'string', 'format': 'binary'}
        elif suffix == '/projects/{id}/sheet':
            content_type, response_schema = 'image/jpeg', {'type': 'string', 'format': 'binary'}
        elif suffix == '/editor/sources/content':
            content_type, response_schema = 'application/octet-stream', {'type': 'string', 'format': 'binary'}
        elif suffix.endswith(('/file', '/thumbnail', '/pictures/{index}')):
            content_type = 'video/mp4' if suffix.endswith('/file') else 'image/jpeg'
            response_schema = {'type': 'string', 'format': 'binary'}
        success = operation['responses'][str(contract.get('status', 200))]
        success['content'] = {content_type: {'schema': response_schema}}
        if suffix == '/freevideo/agent/chat/attachment':
            success['content'].update({kind: {'schema': response_schema} for kind in ('image/jpeg', 'image/webp')})
        if suffix == '/sessions/{id}/events' and method == 'GET':
            success['content']['text/event-stream'] = {'schema': {'type': 'string'}}
        if contract.get('idempotent'):
            operation['responses']['200'] = deepcopy(success)
        if suffix.endswith('/file') or suffix == '/editor/sources/content':
            operation['responses']['206'] = deepcopy(success)
        if suffix == '/connect' and method == 'GET':
            success['content']['text/plain'] = {'schema': {'type': 'string'}}
        paths.setdefault(path, {})[method.lower()] = operation
    job_view = {'type': 'object', 'properties': dict(id=JOB, kind=enum(KINDS),
        status=enum(('waiting', 'queued', 'running', 'cancelling', 'succeeded', 'failed', 'cancelled', 'interrupted')),
        chain_id=string(), last_heartbeat_at={'type': ['string', 'null']}, poll_after_ms={'type': ['integer', 'null']},
        cancelled_by=enum(('user',), description='Present when the user stopped this job on the page.'),
        next=string(description='Instructions for the agent after a user stop.'),
        restarted={'type': 'object', 'description': 'Present when the job was running when FreeVideo stopped and went '
                   'back in line by itself: count of such restarts, at (when it last did, Unix seconds) and running_since.',
                   'properties': dict(count={'type': 'integer', 'minimum': 1}, at={'type': ['number', 'null']},
                                      running_since={'type': ['number', 'null']})},
        spec={'type': 'object'}, progress={'type': 'object'}, result={'type': 'object'},
        waiting_for=array(string()), notice=string(),
        place=obj(dict(state=string(), line=string(), position={'type': ['integer', 'null']}, held={'type': 'boolean'},
                       paused={'type': 'boolean'}, wait_seconds={'type': ['number', 'null']},
                       estimate_seconds={'type': ['number', 'null']}),
                  description='Where the job stands in the queue while it is in it (FreeVideo with its task interface on): '
                              'position counts the unfinished jobs ahead in its line; wait_seconds is null when not known '
                              'or while the queue is paused; held means the user set it aside.'),
        error={'$ref': '#/components/schemas/Error'})}
    job_view['allOf'] = [{'if': {'required': ['kind'], 'properties': {'kind': {'const': 'image'}}},
                         'then': {'properties': {'result': image_result()}}}]
    return dict(openapi='3.1.0', info=dict(title='FreeVideo Agent API', version=str(API_VERSION)), paths=paths,
        components=dict(securitySchemes={'bearer': {'type': 'http', 'scheme': 'bearer'},
            'page': {'type': 'apiKey', 'in': 'cookie', 'name': 'freevideo_agent_page'}}, schemas={
            'Session': session_view(), 'SessionEvent': session_event(stored=True),
            'JobSpec': schemas()['job'], 'ImageResult': image_result(), 'CastCard': cast_view(),
            'Batch': batch_schema(), 'Job': job_view,
            # One job answers the way a submission does: the same job is also under 'job'.
            'JobAnswer': dict(job_view, properties=dict(job_view['properties'], job={'$ref': '#/components/schemas/Job'})),
            'Submitted': obj(dict(job={'$ref': '#/components/schemas/Job'},
                jobs={'type': 'array', 'items': {'$ref': '#/components/schemas/Job'}},
                warnings={'type': 'array', 'items': {}},
                graphics_cards=obj(dict(making_videos=number(0, integer=True), next=string()), ('making_videos',),
                                   description='To an assistant that handed in one video where several graphics cards make videos at the same time.'))),
            'Error': obj(dict(code=enum(ERRORS),
                message=string(), details={'type': 'array'}, next=string(), retryable={'type': 'boolean'},
                reason=obj(dict(en=string(), zh=string()), ('en', 'zh'),
                           description='Fixed bilingual reason for an image failure.'),
                report_id={'type': ['string', 'null'], 'pattern': '^[0-9a-f]{32}$',
                           'description': 'Image diagnostic report ID, or null when no report exists.'},
                request_id=string(), docs=string(), retry_after_seconds=number(0), card={'type': 'object'}, job=JOB,
                project={'type': 'object'}, current_revision=number(1, integer=True),
                other_usage=nullable(obj(dict(vram_gib=number(0), ram_gib=number(0),
                    kinds={'type': 'array', 'items': enum(('gpu', 'ram'))}, signature=string()),
                    ('vram_gib', 'ram_gib', 'kinds', 'signature'))),
                error_zh=string(), error_en=string(), next_zh=string(), next_en=string()),
                ('code', 'message', 'details', 'retryable', 'request_id', 'docs'))}))


TOOL_ENDPOINTS = {
    'freevideo_status': ('GET', ''), 'freevideo_capabilities': ('GET', '/capabilities'),
    'freevideo_prompt_guide': ('GET', '/guide'), 'freevideo_schema': ('GET', '/schema'),
    'freevideo_plan': ('POST', '/plan'), 'freevideo_submit_batch': ('POST', '/jobs'),
    'freevideo_job': ('GET', '/jobs/{id}'), 'freevideo_wait': ('GET', '/jobs/{id}'),
    'freevideo_jobs': ('GET', '/jobs'), 'freevideo_cancel': ('POST', '/jobs/{id}/cancel'),
    'freevideo_resume': ('POST', '/jobs/{id}/resume'), 'freevideo_add_media': ('POST', '/media'),
    'freevideo_import_media': ('POST', '/imports'), 'freevideo_imports': ('GET', '/imports'),
    'freevideo_edit_image': ('POST', '/media/edit'), 'freevideo_library': ('GET', '/library'),
    'freevideo_release_gpu': ('POST', '/gpu/release'),
}
TOOL_ENDPOINTS.update({'freevideo_drama_' + name: (method, suffix)
    for name, (method, suffix, _) in DRAMA_OPERATIONS.items()})
TOOL_ENDPOINTS.update({'freevideo_cast_' + name: (method, suffix)
    for name, (method, suffix, _) in CAST_OPERATIONS.items()})
TOOL_ENDPOINTS.update({PROJECT_TOOLS[name]: (method, suffix)
    for name, (method, suffix, _) in PROJECT_OPERATIONS.items()})
TOOL_ENDPOINTS.update({CANVAS_TOOLS[name]: (method, suffix)
    for name, (method, suffix, _) in CANVAS_OPERATIONS.items()})
TOOL_ENDPOINTS.update({WHITEBOX_TOOLS[name]: (method, suffix)
    for name, (method, suffix, _) in WHITEBOX_OPERATIONS.items()})
TOOL_ENDPOINTS.update({IMAGE_TOOLS[name]: (method, suffix)
    for name, (method, suffix, _) in IMAGE_OPERATIONS.items()})
TOOL_ENDPOINTS.update({SESSION_TOOLS[name]: SESSION_OPERATIONS[name][:2]
                       for name in SESSION_TOOLS if name != 'post'})
TOOL_KINDS = dict(freevideo_generate='generate', freevideo_assemble='assemble',
                  freevideo_ask='vlm', freevideo_enhance_prompt='enhance', freevideo_generate_image='image')


SESSION_ARGUMENT = dict(type='string', pattern='^s[0-9a-f]{12}$')  # What session and ref mean is said once, in mcp.ARGUMENTS.


SHAPE_MIN_BYTES = 60
RECIPE_TOOL = 'freevideo_edit_image'


def pattern_length(pattern):
    """(fewest, most) characters of a string the pattern can match whole, or None unless the pattern is
    anchored at both ends as a whole (no top-level alternative, no multiline flag)."""
    if not isinstance(pattern, str):
        return None
    try:
        from re import _parser as parser, _constants as constants
    except ImportError:  # Python before 3.11
        import sre_parse as parser, sre_constants as constants
    try:
        parsed = parser.parse(pattern)
    except (re.error, OverflowError, RecursionError):
        return None
    data = list(parsed)
    if parsed.state.flags & re.MULTILINE or len(data) < 2 \
            or data[0] != (constants.AT, constants.AT_BEGINNING) or data[-1] != (constants.AT, constants.AT_END):
        return None
    return parsed.getwidth()


def drop_implied_lengths(node):
    """Leave out minLength/maxLength where the anchored pattern beside it already allows no other length, and the
    pattern that only says "not blank" where minLength already asks for something to be written."""
    node = dict(node)
    for keyword, index, child in list(schema_children(node)):
        _replace(node, keyword, index, drop_implied_lengths(child))
    if 'minLength' in node or 'maxLength' in node:
        width = pattern_length(node.get('pattern'))
        if width and width[0] >= node.get('minLength', 0):
            node.pop('minLength', None)
        if width and width[1] <= node.get('maxLength', math.inf):
            node.pop('maxLength', None)
    if node.get('pattern') == NOT_BLANK and node.get('minLength', 0) >= 1:
        node.pop('pattern')
    return node


def schema_children(node):
    """(keyword, key or index, subschema) for each child in a schema position."""
    for keyword, value in node.items():
        if keyword in ('additionalProperties', 'items', 'not', 'if', 'then', 'else', 'contains', 'propertyNames'):
            if isinstance(value, dict):
                yield keyword, None, value
        elif keyword in ('properties', 'patternProperties', 'dependentSchemas') and isinstance(value, dict):
            yield from ((keyword, key, child) for key, child in value.items() if isinstance(child, dict))
        elif keyword in ('anyOf', 'oneOf', 'allOf', 'prefixItems') and isinstance(value, list):
            yield from ((keyword, i, child) for i, child in enumerate(value) if isinstance(child, dict))


def shape_label(path):
    label = ''
    for keyword, key in path:
        if keyword == 'properties':
            label += ('.' if label else '') + key
        elif keyword == 'items':
            label += '[]'
        elif keyword == 'additionalProperties':
            label += '{}'
    return label or 'the arguments'


def mcp_tool_schema(name):
    """The schema an MCP client shows its model. Each client sends every tool schema
    with every request, so a repeated shape is written out once and later named; the
    edit recipe is spelled out on the edit tool only, the screenplay on the planning tool
    only (a film is planned before it is started), a length its pattern already
    fixes is not repeated, and a picture job in a batch leaves out the rules between its
    fields, as the picture tool does: the field descriptions say them. Calls still validate against tool_schema(name) here and on
    the server."""
    value = drop_implied_lengths(tool_schema(name))
    if name == 'freevideo_session_events':
        # A model shown a wait here listens with it: woken every 25 seconds, and without what the inbox brings. Still taken.
        value = dict(value, properties={k: v for k, v in value['properties'].items() if k != 'wait'})
    if name == 'freevideo_drama_start':
        value = dict(value, properties=dict(value['properties'], screenplay=dict(type='object', description=PLANNED)))
    if name == 'freevideo_submit_batch':
        value = without_picture_rules(value)
    if name != RECIPE_TOOL:
        def brief(node):
            if node.get('x-editor-recipe'):
                return {'type': 'object', 'required': ['operations'],
                        'description': 'Image edit recipe, as %s takes.' % RECIPE_TOOL}
            node = dict(node)
            for keyword, key, child in list(schema_children(node)):
                _replace(node, keyword, key, brief(child))
            return node
        value = brief(value)
    def key(node):
        return json.dumps(node, sort_keys=True, separators=(',', ':'))
    counts = {}
    def count(node):
        for _, _, child in schema_children(node):
            text = key(child)
            if len(text) >= SHAPE_MIN_BYTES:
                counts[text] = counts.get(text, 0) + 1
            count(child)
    count(value)
    first = {}
    def rebuild(node, path):
        node = dict(node)
        for keyword, index, child in list(schema_children(node)):
            here, text = path + [(keyword, index)], key(child)
            named = text in first and dict({'type': child['type']} if 'type' in child else {},
                                            description='Same as %s.' % first[text])
            if named and len(json.dumps(named, ensure_ascii=False)) < len(json.dumps(child, ensure_ascii=False)):
                child = named
            else:
                if counts.get(text, 0) > 1:
                    first[text] = shape_label(here)
                child = rebuild(child, here)
            _replace(node, keyword, index, child)
        return node
    return rebuild(value, [])


def without_picture_rules(value):
    jobs = value['properties']['jobs']
    kinds = [{k: v for k, v in kind.items() if k != 'allOf'} if kind.get('x-job-kind') == 'image' else kind
             for kind in jobs['items']['oneOf']]
    jobs = dict(jobs, items=dict(jobs['items'], oneOf=kinds))
    return dict(value, properties=dict(value['properties'], jobs=jobs))


def _replace(node, keyword, index, child):
    if index is None:
        node[keyword] = child
    elif isinstance(node[keyword], dict):
        node[keyword] = dict(node[keyword], **{index: child})
    else:
        node[keyword] = node[keyword][:index] + [child] + node[keyword][index + 1:]


def tool_schema(name):
    value = _tool_schema(name)
    if value.get('type') == 'object' and isinstance(value.get('properties'), dict):
        value = dict(value, properties=dict(value['properties'], session=SESSION_ARGUMENT))
    return value


def _tool_schema(name):
    from . import plugin_tools
    if name in plugin_tools.TOOLS:
        return plugin_tools.schema(name)
    if name == 'freevideo_card_answer':
        return obj(dict(CARD_ANSWERS, id=CARD_TASK), ('id',))
    if name == 'freevideo_session_post':
        message, plan = session_event(agent_only=True)['oneOf']
        return obj(dict(id=SESSION, type=enum(('message', 'plan')), text=message['properties']['text'], missing=message['properties']['missing'],
            shots=plan['properties']['shots'], total_seconds=plan['properties']['total_seconds']), ('id', 'type'),
            oneOf=[{'properties': {'type': {'const': 'message'}}, 'required': ['text'],
                    'not': {'anyOf': [{'required': ['shots']}, {'required': ['total_seconds']}]}},
                   {'properties': {'type': {'const': 'plan'}}, 'required': ['shots'],
                    'not': {'anyOf': [{'required': ['text']}, {'required': ['missing']}]}}])
    if name in TOOL_KINDS or name == 'freevideo_plan':
        kind = TOOL_KINDS.get(name, 'generate')
        value = KINDS[kind](local=True)
        value['properties'].pop('kind')
        if kind == 'image':
            value.pop('allOf')  # Said in the field descriptions instead; the job is still checked when submitted.
        value['required'] = [k for k in value.get('required', []) if k != 'kind']
        if name != 'freevideo_plan':
            value['properties']['wait'] = dict(CLIENT_WAIT, default=0 if kind == 'generate' else 25)
        return value
    if name in PLUGIN_PUBLISH_TOOLS.values():
        operation = next(op for op, tool in PLUGIN_PUBLISH_TOOLS.items() if tool == name)
        method, suffix, _ = PLUGIN_PUBLISH_OPERATIONS[operation]
        value = deepcopy(plugin_publish_schema(operation))
        if '{owner}' in suffix:
            value['properties']['id'] = PLUGIN_ID
            value['required'] = list(value.get('required', [])) + ['id']
        return value
    if name in TOOL_ENDPOINTS:
        method, suffix = TOOL_ENDPOINTS[name]
        definition = contract(method, suffix, local=True)
        value = definition['query'] if method == 'GET' else definition['body']
        if name == 'freevideo_submit_batch':
            return batch_schema(local=True)
        if name == 'freevideo_add_media':
            return obj({'path': string(4096)}, ('path',))
        if name == 'freevideo_import_media':
            return obj(dict(path=string(4096), ref=REF), ('path',))
        if '{id}' in suffix:
            value['properties']['id'] = definition.get('path', {}).get('properties', {}).get('id', JOB)
            value['required'] = list(value.get('required', [])) + ['id']
        if '{shot}' in suffix:
            value['properties']['shot'] = SLUG
            value['required'].append('shot')
        if name == 'freevideo_wait':
            value['properties'].pop('wait')
            value['properties']['timeout'] = number(0, 50, description='Leave it out to wait as long as this client can.')
            value['required'] = [k for k in value['required'] if k != 'id']
        return value
    if name == 'freevideo_asset':
        return obj(dict(id=SAVED, target=string(4096), thumbnail={'type': 'boolean', 'default': False},
                        overwrite={'type': 'boolean', 'default': False}), ('id', 'target'))
    if name == 'freevideo_look':
        return obj(dict(source={'anyOf': [string(4096), media(local=True)]},
            mode=enum(('frame', 'sheet', 'image'), default='sheet'), at=dict(FRAME, default='last'),
            count=contract('POST', '/media/contact-sheet')['body']['properties']['count']), ('source',))
    raise KeyError(name)


def cli_arguments(parser, schema, *, exclude=()):
    """Generate real argparse options; validation uses the identical field rules."""
    import argparse
    parser.request_schema = deepcopy(schema)
    for key, rule in schema['properties'].items():
        if key in exclude or 'const' in rule:
            continue
        kind = rule.get('type')
        if isinstance(kind, list):
            kind = kind[0]
        def json_or_string(value):
            try:
                return json.loads(value)
            except ValueError:
                return value
        union = 'oneOf' in rule or 'anyOf' in rule
        convert = int if kind == 'integer' else float if kind == 'number' else json.loads if kind in (
            'object', 'array', 'boolean') or not kind and not union else json_or_string if union else str
        parser.add_argument('--' + key.replace('_', '-'), dest=key, type=convert,
                            default=argparse.SUPPRESS, help=json.dumps(rule, ensure_ascii=False))
