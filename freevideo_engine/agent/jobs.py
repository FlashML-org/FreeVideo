"""Agent jobs: one durable record per request, dependencies, GPU turn-taking and status.

Generation uses the studio's durable chain runner. Jobs keeps Agent chains in
FIFO order until the runner is free. Local image and VLM jobs (prompt enhancement and questions) only
start when that queue is empty, and video generation waits while either runs. Jobs
may read other jobs' results (a frame, a clip, an enhanced prompt); such a job
waits until those finish and fails with dependency_failed if one does not.
"""
import asyncio
import atexit
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
import errno
from fnmatch import fnmatch
import hashlib
from copy import deepcopy
import json
import logging
import math
import os
import re
import secrets
import shutil
import stat
from pathlib import Path
import threading
import time
import uuid
from urllib.parse import parse_qs, urlsplit

from . import spec as specs
from . import schema, errors, assets, plugin_jobs, restart
from .. import canvas_origin, canvas_rewrite, canvas_words, card_wait, editor_live, shared_file, slept
from .length import limit_decides_parts, record_assumed, single_frame_limit
from ..chain_store import FORGET_AGAIN_SECONDS, FORGET_AT_ONCE
from ..system import windows
from ..picture_open import open_picture
from ..locking import SOUND_TASKS
from ..run_still import TOLD

ACTIVE = ('waiting', 'queued', 'running', 'cancelling')
OTHER_GPU = ('audio', 'encode', 'setup', 'other')  # dubbing registers as audio; music and separation yield
CAST_AGAIN = 'POST /freevideo/agent/v1/cast/%s/generate to make the reference pictures again.'
DONE = ('succeeded', 'failed', 'cancelled', 'interrupted')
CANCEL_SECONDS = .25   # how often a job that waits for its turn looks whether it was cancelled
# The ways of running FreeVideo on this computer. One process runs one of them; a row the other one ran is taken
# over at a restart (Jobs.switch_local), never left waiting for an executor that will not come back.
LOCAL_EXECUTORS = ('comfy', 'engine')
# How long a finished video whose card is asked back (release_gpu_after) waits for an engine process that still ends the request.
RELEASE_WAIT_SECONDS = 8.
GPU_KINDS = ('vlm', 'enhance', 'image', 'music', 'stems', 'finish_sound', 'voice', 'voice_say')
IMAGE_ERRORS = errors.IMAGE_ERRORS
IMAGE_WAIT_ERRORS = ('busy', 'busy_video')
IMAGE_WAIT_NOTICES = {
    'video': 'A video is being generated; this picture starts when it finishes. Tell the user that once, then wait.',
    'image': 'Another picture is being generated; this picture starts when it finishes. Tell the user that once, then wait.',
    'music': 'Music is being made; this picture starts when it is finished. Tell the user that once, then wait.',
    'stems': 'A sound is being split; this picture starts when it is finished. Tell the user that once, then wait.',
    'dubbing': 'A voice is being made; this picture starts when it is finished. Tell the user that once, then wait.',
    'gpu': 'The GPU is in use; this picture starts when it is free. Tell the user that once, then wait.',
}


def image_reference(port, relative):
    """The name the image service reads an input picture by.

    It takes files in the input folder itself and its own results as they are, and checks them itself;
    a picture anywhere else under input is copied for this request into the folder the service keeps the
    pictures a request sends, under a random name, and the service removes the copy when the job ends."""
    folder, _, leaf = relative.rpartition('/')
    if folder in ('', 'freevideo-image'):
        return relative
    try:
        source = port.input_path(relative)
        suffix = {'.jpeg': '.jpg', '.jpg': '.jpg', '.webp': '.webp'}.get(source.suffix.lower(), '.png')
        name = 'freevideo-image-ref/%s%s' % (uuid.uuid4(), suffix)
        target = port.input_root / name
        target.parent.mkdir(exist_ok=True)
        if target.parent.is_symlink():
            raise OSError('The request folder is a link')
        part = target.with_name('%s.%s.part' % (target.name, uuid.uuid4().hex[:8]))
        try:
            shutil.copyfile(source, part)
            shared_file.replace(part, target)
        finally:
            part.unlink(missing_ok=True)
        return name
    except OSError:
        raise JobError('invalid_media', IMAGE_ERRORS['invalid_media']) from None


USER_STOP_NEXT = ('The user stopped this job on the page, and the page already shows it as stopped. Send no message '
                  'about it, and do not retry or resume it unless they ask. What is finished is kept. Do not leave: now wait '
                  'for what they say next (GET /freevideo/agent/v1/inbox?wait=50; MCP: freevideo_wait without id).')


def user_stop_notice(row):
    """What a job the user stopped on the page tells the agent. A job the agent cancelled, and one that finished
    some other way before the stop took hold, read as before."""
    stopped = row.get('cancelled_by') == 'user' and row.get('status') not in ('succeeded', 'failed', 'interrupted')
    return dict(cancelled_by='user', next=USER_STOP_NEXT) if stopped else {}


def fast_files_ready():
    """Whether the Fast level's files are downloaded and verified where the engine reads them (fast_pack.present).
    True when that cannot be read here: the engine then names what is missing when the job starts."""
    try:
        from .. import fast_pack
        return fast_pack.present(fast_pack.model_folder())
    except Exception:
        logging.getLogger(__name__).debug('The Fast level files could not be checked before queueing.', exc_info=True)
        return True


class JobError(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details

    def view(self):
        # What stopped it, for the page's sentence: the error's name ('PermissionError 13'), and the tool's own word for a download.
        named = {key: self.details[key] for key in ('exception', 'cause') if isinstance(self.details.get(key), str) and self.details[key]}
        return dict(self._built(), **named)

    def _built(self):
        if self.details.get('show') is True:
            # A fixed sentence written at the raise site (no path, name or backend text): it is the reason.
            return errors.build(self.code, validation=True, message=self.message, details=[],
                                retry_after_seconds=self.details.get('retry_after_seconds'),
                                kind=self.details.get('kind'), report_id=self.details.get('report_id'))
        return errors.build(self.code, details=self.details.get('details'),
                            owner=self.details.get('owner'),
                            retry_after_seconds=self.details.get('retry_after_seconds'),
                            kind=self.details.get('kind'), report_id=self.details.get('report_id'),
                            **({'other_usage': self.details['other_usage']} if 'other_usage' in self.details else {}))


class ManagedByProduction(JobError):
    """A film's child job: only the film may decide whether another version runs."""
    status = 409

    def __init__(self, production):
        super().__init__('managed_by_production', errors.ERRORS['managed_by_production'][2])
        self.production = production

    def view(self):
        return errors.build(self.code, validation=True, details=[],
                            next_action='This take belongs to film %s; reshoot the shot or wait for the user to continue.' % self.production)


def stopped_phase(progress):
    """The phase in a run's last progress message, as the engine names it (a word, never a sentence), or None."""
    return next((name for name in ((progress or {}).get('timing_phase'), (progress or {}).get('phase'))
                 if isinstance(name, str) and re.fullmatch(r'[a-z][a-z0-9_-]{0,47}', name)), None)


def memory_stop(progress):
    """Where a run stopped as its memory no longer fitted, as the engine's last message says it (at, step, total, kept, again),
    for its card; None where it says nothing of it."""
    said = (progress or {}).get('memory_stop')
    if not isinstance(said, dict) or said.get('at') not in ('prompt', 'sample', 'decode'):
        return None
    value = {key: said[key] for key in ('step', 'total', 'kept') if type(said.get(key)) is int and 0 <= said[key] < 10000}
    kept = progress.get('steps_kept')
    if 'kept' not in value and type(kept) is int and 0 <= kept < 10000:
        value['kept'] = kept
    return dict(at=said['at'], **value, **(dict(again=True) if said.get('again') is True else {}))


def own_texts(value, key=None):
    """What a person wrote in a request: its text fields, and any other value with a space or a letter outside ASCII
    (the request's own words, sizes and ids have neither)."""
    if isinstance(value, dict):
        return [text for name, item in value.items() for text in own_texts(item, name)]
    if isinstance(value, list):
        return [text for item in value for text in own_texts(item, key)]
    return [value] if isinstance(value, str) and value and (
        key in (*Jobs.PROMPT_FIELDS, 'lyrics', 'part_prompts') or re.search(r'\s|[^\x00-\x7f]', value)) else []


def chain_error(code, message, next_action, *, details=None, retryable=False):
    return JobError(code, message, details=details or [], next=next_action, retryable=retryable)


def single_block(spec, seconds=None):
    from ..chain_plan import PlanError, plan
    if specs.one_run(spec):
        return True
    try:
        return plan(spec['seconds'] if seconds is None else seconds, max_frames=single_frame_limit(spec),
                    continued=bool(spec.get('continue_from')), **specs.plan_options(spec))['single']
    except PlanError:
        return False  # Too long for one generation and it cannot be cut into parts: parts_problems says so.


def recording(item):
    """Whether a reference is a sound file, not used as it is: a voice."""
    from .cast_mention import AUDIO
    return isinstance(item.get('file'), str) and AUDIO.search(item['file']) is not None and item.get('use') != 'original'


def continuation_problems(spec, prefix='', *, editor=None):
    """Continuing a video (a second block, or continue_from) runs only on two-pass text generation; where every level will do
    (continuation.every_level), one block that continues a saved video takes one pass too.

    The engine refuses the continuation block itself, after the first block has already been made.
    """
    if spec['kind'] != 'generate' or specs.one_run(spec):
        return []
    if not (any(block['after'] for block in editor['blocks']) if editor is not None
            else spec.get('continue_from') or not single_block(spec)):
        return []
    from .. import accel_use, comfy_bridge
    from ..continuation import every_level
    free = bool(spec.get('continue_from')) and editor is None and every_level() and not spec.get('fast_mode') and (
        spec['two_pass'] or not accel_use.only_with_its_model(comfy_bridge.installation_root(), spec))
    if free and not spec.get('model_set') and single_block(spec):
        pass                        # one pass of any steps will do for it
    elif not spec['two_pass'] and spec.get('level') and not spec.get('fast_mode') and not spec['preview']:
        specs.in_parts(spec)        # in parts as at the page, with the acceleration that was chosen
    elif not spec['two_pass'] and spec.get('level') in schema.QUALITY:
        specs.as_ours(spec)         # a sound used as it is, or a block after this one: known only now
    why = ' when continuing a saved video or generating multiple blocks'
    problems = []
    # Which of the two it is, and the longest one run makes with these settings, for pages to say in their own words.
    continued = bool(spec.get('continue_from'))
    known = {} if continued or editor is not None else one_run_length(spec)

    def named(reason):
        return dict(known, reason=('continued_' if continued else 'parts_') + reason)
    if not spec['two_pass'] and not (free and not spec.get('model_set') and single_block(spec)):
        # The quality name is a contract enum, never caller text.
        if spec.get('sampling_note'):
            # Two-pass was asked for with a first-pass count other than 8: it runs one pass.
            problem = schema.diagnostic(prefix + '/quality',
                                        '"light" or "medium" (two-pass), or sampling.two_pass=true with base_steps=8,' + why, None)
            got = '%d first-pass steps (one pass)' % spec['base_steps']
        else:
            problem = schema.diagnostic(prefix + '/quality', '"light" or "medium" (two-pass), or sampling.two_pass=true,' + why, None)
            got = '"%s" (one pass)' % spec['quality']
        problems.append(dict(problem, got=got, message=problem['message'].replace('received None', 'received ' + got),
                             **named('steps' if spec.get('sampling_note') else 'level')))
    if spec['preview']:
        problems.append(dict(schema.diagnostic(prefix + '/preview', 'false' + why, True), **named('preview')))
    if editor is None and not spec.get('continue_from'):
        # A new video in parts: its first part takes the media like any video, and the later ones keep the
        # references they can use (ComfyHost.continued), as in Create. On a Mac a last or a middle picture would land inside
        # that first part; NVIDIA gives them to the part that shows their time.
        from ..continuation import references_supported
        frames = [key for key in ('last', 'middle') if spec['media'].get(key) and not references_supported()]
        if frames:
            problems.append(dict(schema.diagnostic(prefix + '/media/' + frames[0], 'absent when generating multiple blocks', None),
                                 **named('frames')))
        return problems
    from ..continuation import references_supported
    # The first picture of a video that goes on from another is the last one of that; NVIDIA takes the others in their place.
    others = [key for key, value in spec['media'].items() if value and key != 'references'
              and (key == 'first' or not references_supported())]
    # A sound used as it is plays the continued part; it is not one of the pictures.
    pictures = [item for item in spec['media'].get('references') or [] if item.get('use') != 'original']
    # A shot that continues a video may bring the recording of the one who speaks in it (continued_voice.one_voice):
    # a sound marked with its character, or named as a voice in the prompt.
    voiced = re.search(r'<Audio \d+> is its voice', str(spec.get('prompt'))) is not None
    sounds = [item for item in pictures if spec.get('continue_from') and recording(item) and (voiced or item.get('cast'))]
    if others:
        problems.append(dict(schema.diagnostic(prefix + '/media', ('no first frame' if references_supported() else 'only references')
                                               + why + ' (continue_from carries the previous video)',
                                               None), **named('first' if continued and references_supported() else 'frames')))
    elif spec.get('continue_from') and references_supported():
        pass        # what any video takes
    elif len(sounds) > 1 or not all(specs.still_picture(item) or item in sounds for item in pictures):
        problems.append(dict(schema.diagnostic(prefix + '/media/references', 'only pictures%s' % (
            ', and one voice recording at most,' if spec.get('continue_from') else '') + why, len(pictures)), **named('references')))
    return problems


def one_run_length(spec):
    """{one_run: the longest whole seconds one run makes with these settings}, or {} when that cannot be told."""
    from ..chain_plan import PlanError, plan
    frames, options = single_frame_limit(spec), specs.plan_options(spec)
    for seconds in range(min(int(spec['seconds']), 60), 1, -1):
        try:
            if plan(seconds, max_frames=frames, **options)['single']:
                return dict(one_run=seconds)
        except PlanError:
            continue
    return {}


def original_audio_problems(spec, input_root, prefix='', *, editor=None):
    """An audio file used as it is sets the video's length. Settings that depend on the length of the video
    are refused with it; the length itself is read from the file (the spec's seconds is replaced, so every later
    check, the plan and the saved length use it). A file that is not yet in the input folder is read when the job starts."""
    if spec['kind'] != 'generate' or specs.one_run(spec):
        return []
    rows = [row for row in spec['media'].get('references') or [] if row.get('use') == 'original']
    if not rows:
        return []
    why = ' when an audio reference is used as it is (the video follows the audio)'
    problems = []
    if spec.get('part_prompts'):
        problems.append(schema.diagnostic(prefix + '/part_prompts', 'absent' + why, None))
    if editor is not None:
        problems.append(schema.diagnostic(prefix + '/media/references', 'a plain request, not an editor part' + why, None))
    if problems or 'file' not in rows[0]:
        return problems
    from ..audio_use_request import selection
    from ..original_audio import AudioUseError
    value = dict(file=rows[0]['file'], use='original', **({'range': rows[0]['range']} if 'range' in rows[0] else {}))
    try:
        chosen = selection(value, str(input_root))
    except AudioUseError as error:
        return [schema.diagnostic(prefix + '/media/references', 'audio that can be used as it is (%s)' % error.message_en, None,
                                  reason=error.code)]
    except (ValueError, OSError):
        return []
    if spec.get('continue_from'):
        # The part starts OVERLAP frames before the selection, on the audio of the frames the saved video holds.
        from ..original_audio_chain import sample_at
        from ..chain_plan import OVERLAP
        if chosen['range']['start_sample'] < sample_at(OVERLAP, chosen['sample_rate']):
            return [schema.diagnostic(prefix + '/media/references',
                                      'audio that can be used as it is (%s)' % AudioUseError('audio_original_lead').message_en, None,
                                      reason='audio_original_lead')]
    from ..geometry import geometry
    spec['seconds'] = float(chosen['seconds'])
    canvas = geometry(spec['width'], spec['height'], seconds=spec['seconds'])
    spec['frames'], spec['output_seconds'] = specs.saved_length(canvas, spec)
    return []


def shown_frames(spec):
    """The frames each part of a request shows: of a video that goes on from another, the added ones."""
    from ..chain_plan import PlanError, plan
    from ..geometry import geometry
    try:
        blocks = plan(spec['seconds'], max_frames=single_frame_limit(spec), continued=bool(spec.get('continue_from')),
                      **specs.plan_options(spec))['blocks']
        return [block['new_frames'] for block in blocks]
    except PlanError:       # parts_problems names the length
        return [geometry(spec['width'], spec['height'], seconds=spec['seconds'])['frames']]


def middle_problems(spec, prefix=''):
    """A middle picture must sit between the first and last frame of the video, on a frame of its own."""
    middle = spec['media'].get('middle') if spec['kind'] == 'generate' and not specs.one_run(spec) else None
    if not middle:
        return []
    from ..geometry import geometry
    from ..continuation import references_supported
    from ..media_request import lone_middle
    if lone_middle(spec['media']) and not spec.get('continue_from') and not references_supported():
        return [schema.diagnostic(prefix + '/media/' + ('last' if spec['media'].get('first') else 'first'),
                                  'a first and a last frame beside media.middle on a Mac', None)]
    parted = references_supported() and (spec.get('continue_from') or not single_block(spec))
    frames = (sum(shown_frames(spec)) if parted else
              geometry(spec['width'], spec['height'], seconds=spec['seconds'])['frames'])
    problems, seen = [], {}
    for index, item in enumerate(middle):
        frame = round(item['at'] * 24)
        where = prefix + '/media/middle/%d/at' % index
        if not 1 <= frame <= frames - 2:
            problems.append(schema.diagnostic(where, 'a time from %.2f to %.2f seconds in this %.2f s video' % (
                1 / 24, (frames - 2) / 24, frames / 24), item['at'], reason='middle_outside'))
        elif frame in seen:
            problems.append(schema.diagnostic(where, 'a time at least one frame (1/24 s) from picture %d' % seen[frame], item['at'],
                                              reason='middle_same'))
        seen.setdefault(frame, index)
    return problems


def cut_problems(spec, seconds, prefix='', *, editor=None):
    """A shot cut at or after the end of the video never appears; refuse it before anything is generated."""
    if spec['kind'] != 'generate' or specs.one_run(spec) or spec.get('continue_from') or seconds is None:
        return []
    if any(block['after'] for block in editor['blocks']) if editor is not None else not single_block(spec, seconds):
        return []  # Every block of a continued video reads the same text.
    late = [cut for cut in specs.cut_times(spec.get('prompt')) if cut >= seconds]
    if not late:
        return []
    problem = schema.diagnostic(prefix + '/prompt', 'shot cuts ("[Shot N] At MM:SS.mmm") before the end of the '
                                '%.3f s video' % seconds, None, reason='cut_late')
    got = 'a cut at %02d:%06.3f' % divmod(late[0], 60)
    return [dict(problem, got=got, message=problem['message'].replace('received None', 'received ' + got))]


def part_prompt_problems(spec, prefix=''):
    """part_prompts gives one description per planned part; the chain backend refuses any other count."""
    if spec['kind'] != 'generate' or not spec.get('part_prompts'):
        return []
    from ..chain_plan import PlanError, plan
    try:
        count = len(plan(spec['seconds'], max_frames=single_frame_limit(spec),
                         continued=bool(spec.get('continue_from')), **specs.plan_options(spec))['blocks'])
    except PlanError:
        return []  # parts_problems names the length.
    given = len(spec['part_prompts'])
    if given == count:
        return []
    allowed = '%d description%s, one for each of the chain_plan.blocks POST /plan gives for %g s' % (
        count, '' if count == 1 else 's', spec['seconds'])
    return [schema.diagnostic(prefix + '/part_prompts', allowed, given)]


def _continued_part_problem(seconds, chain):
    """True when a video that continues another has a part the backend refuses, or is under MIN_TAIL_SECONDS.

    The backend compares each part's node input frames (overlap included); a part that
    another part continues is at least MIN_PART_SECONDS long, the last part MIN_TAIL_SECONDS.
    """
    from ..chain_plan import MIN_PART_FRAMES, MIN_TAIL_FRAMES, MIN_TAIL_SECONDS
    blocks = chain['blocks']
    return seconds < MIN_TAIL_SECONDS or any(
        block['frames'] < (MIN_TAIL_FRAMES if index == len(blocks) - 1 else MIN_PART_FRAMES)
        for index, block in enumerate(blocks))


def length_problem(seconds, continued, prefix='', *, minimum=None, frames=None):
    """Suggest nearby whole-second lengths the same planner, device limit (`frames`) and minimum accept."""
    from ..chain_plan import MIN_TAIL_SECONDS, PlanError, plan

    def fits(candidate):
        try:
            chain = plan(candidate, max_frames=frames, continued=continued)
        except PlanError:
            return False
        return not continued or not _continued_part_problem(candidate, chain)
    available = [s for s in range(max(1, int(seconds) - 30), int(seconds) + 31) if fits(s)]
    if minimum is not None and seconds >= minimum:
        minimum = None  # long enough on its own: the length only cannot be cut into parts that long
    nearby = [s for s in available if s < seconds][-2:] + [s for s in available if s > seconds][:2]
    rule = ('at least %d s per continued part' % minimum if minimum is not None
            else 'a length that can be split into supported parts')
    allowed = rule + ('; available lengths: ' + ', '.join('%d s' % s for s in nearby) if nearby
                      else '; this device makes no length near this one at this size')
    problem = schema.diagnostic(prefix + '/seconds', allowed, seconds, nearest=nearby)
    if not nearby:
        problem['next'] = 'Try a smaller width and height.'
    if minimum is None and not any(s >= seconds for s in available):
        # Too long for this device at this size: the longest it does make, for pages to say in their own words.
        longest = next((s for s in range(int(seconds), MIN_TAIL_SECONDS - 1, -1) if fits(s)), None)
        problem.update(no_length=True) if longest is None else problem.update(most=longest)
    if minimum is not None:
        problem['message'] = ('Each continued part must be at least %d seconds. Make it longer. ' % minimum
                              + problem['message'])
        problem.update(reason='part_short', least=minimum)
    return problem


def chain_after(spec, runner, earlier=0):
    """How many parts the video a normalized generate spec makes has: a new video, or with continue_from the video of
    `earlier` parts it continues. The count parts_problems and the backend hold to the limit."""
    from ..chain_plan import plan
    continued = bool(spec.get('continue_from'))
    blocks = plan(spec['seconds'], max_frames=single_frame_limit(spec), continued=continued, **specs.plan_options(spec))['blocks']
    return (earlier if continued else 0) + len(blocks)


def parts_problems(spec, runner, prefix='', *, editor=None, work=None, planned=None):
    """One video continues through a limited number of parts; say so before anything is generated.

    The chain backend refuses the same request when the chain is created, with the same sentence.
    `work` is the saved video continue_from names (output-relative), or None while it cannot be told.
    `planned` is how many parts the video an unfinished job it continues will make has, when that is known instead.
    """
    if spec['kind'] != 'generate' or specs.one_run(spec):
        return []
    from ..chain_plan import MIN_TAIL_SECONDS, PlanError, plan
    from ..chain_runner import ChainTooLong
    from ..chain_store import reference
    continued, frames = bool(spec.get('continue_from')), single_frame_limit(spec)
    if editor is None:
        # Planning errors must not be swallowed by the source-depth fallback below.
        try:
            chain = plan(spec['seconds'], max_frames=frames, continued=continued, **specs.plan_options(spec))
        except PlanError:
            return [length_problem(spec['seconds'], continued, prefix, frames=frames)]
        if continued and _continued_part_problem(spec['seconds'], chain):
            return [length_problem(spec['seconds'], continued, prefix, minimum=MIN_TAIL_SECONDS, frames=frames)]
    if runner is None:
        return []
    limit = runner.max_parts
    try:
        with runner.lock:
            if editor is not None:
                rows = [dict(id=b['id'], after=reference(b.get('after')), before=reference(b.get('before')),
                             inputs=dict(frames=b['frames'])) for b in editor['blocks']]
                earlier, needed = 0, max(parts for parts, _ in runner._lineage(dict(id=None, blocks=rows)).values())
            else:
                # A source the backend has no record of counts as one part, as it does there.
                earlier = (runner._work_parts(work, ()) if work else planned or 1) if continued else 0
                needed = earlier + len(chain['blocks'])
    except (ValueError, KeyError, TypeError):
        return []  # Not a chain the backend accepts; it says why when the chain is created.
    if needed <= limit:
        return []
    error = ChainTooLong(needed, limit)
    if editor is not None:
        problem, got = schema.diagnostic(prefix + '/target', 'a range that takes at most %d parts' % error.limit, None), '%d parts' % error.parts
    else:
        # A length the planner refuses does not fit; a part that continues a video is at least MIN_PART_SECONDS.
        def fits(seconds):
            try:
                blocks = plan(seconds, max_frames=frames, continued=continued, **specs.plan_options(spec))['blocks']
            except ValueError:
                return False
            return earlier + len(blocks) <= limit
        shortest = MIN_TAIL_SECONDS
        fit = next((s for s in range(int(spec['seconds']), shortest - 1, -1) if fits(s)), None)
        if fit is None:
            problem = schema.diagnostic(prefix + '/continue_from', 'a video of fewer than %d parts' % error.limit, None)
            got = 'a video of %d parts' % earlier
        else:
            problem, got = dict(schema.diagnostic(prefix + '/seconds', 'at most %d' % fit, spec['seconds']), most=fit), None
    if editor is None and got is not None:      # no length goes on from it: the page says so in its own words
        problem = dict(problem, reason='parts_most', most_parts=error.limit)
    message = problem['message'] if got is None else problem['message'].replace('received None', 'received ' + got)
    return [dict(problem, got=got or problem['got'], message='%s %s' % (error, message))]


def continuation_unavailable():
    return chain_error('continuation_unavailable', 'This backend cannot continue multiple video blocks.',
                       'Use POST /plan for a supported single block (unknown limit: seconds<=15), or enable continuation and resume.')


def library_id(relative):
    parts = Path(relative).parts
    identity = '/'.join(parts[1:3]) if len(parts) == 4 and parts[0] == 'FreeVideo' else None
    if identity and specs.LIBRARY_ID.fullmatch(identity):
        return identity
    raise chain_error('invalid_output', 'The chain output is not a saved library video.',
                      'Read the job again after repairing the saved output, then resume it.')


def library_view(port, relative):
    identity = library_id(relative)
    view = dict(file=relative, url='/freevideo/agent/v1/library/%s/file' % identity)
    return view


def result_view(result):
    """Normalize retained library URLs at presentation time, without changing receipts."""
    value = deepcopy(result)
    if not isinstance(value, dict):
        return value
    blocks = value.get('blocks')
    items = [value] + ([b for b in blocks if isinstance(b, dict)] if isinstance(blocks, list) else [])
    for item in items:
        video = item.get('video')
        if not isinstance(video, dict):
            continue
        identity = item.get('library_id')
        if not isinstance(identity, str) or not specs.LIBRARY_ID.fullmatch(identity):
            identity = None
            relative = video.get('file')
            if not relative and isinstance(video.get('url'), str) and video['url'].startswith('/view?'):
                query = parse_qs(urlsplit(video['url']).query)
                if query.get('type', ['output'])[0] == 'output':
                    relative = '/'.join((query.get('subfolder', [''])[0], query.get('filename', [''])[0]))
            try:
                identity = library_id(relative) if relative else None
            except (JobError, TypeError, ValueError):
                pass
        if identity:
            base = '/freevideo/agent/v1/library/' + identity
            video['url'] = base + '/file'
            if 'thumbnail' in item:
                item['thumbnail'] = base + '/thumbnail'
        else:
            video.pop('url', None)
            item.pop('thumbnail', None)
    return assets.public(value)


def replace(row, value):
    """Make a shared job row equal to value without ever leaving it empty: views read rows off the lock."""
    row.update(value)
    for key in [k for k in row if k not in value]:
        del row[key]


def now():
    return time.time()


def iso(stamp):
    try:
        return None if stamp is None else time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(stamp))
    except (OSError, OverflowError, TypeError, ValueError):
        return None


class _Warmed:
    """A submit's capability source inside Jobs.lock: the studio's answer as it stands, never a wait."""
    def __init__(self, port):
        self.port = port

    def capability_snapshot(self, query):
        table = self.port.capability_snapshot(query)
        # Still being worked out after the wait before the lock: the unknown limit, as a timeout gives.
        return dict(status='unavailable') if table.get('status') == 'computing' else table


class _Submitting:
    """A submit's capability source before Jobs.lock: rows whose parts the limit decides share one longer wait."""
    def __init__(self, port):
        from .length import SPLIT_WAIT_SECONDS
        self.port = port
        self.split_deadline = time.monotonic() + SPLIT_WAIT_SECONDS
        self.waited, self.timed_out = 0., False
        self.missed = False

    def capability_snapshot(self, query):
        return self.port.capability_snapshot(query)

    def unknown(self, seconds, timed_out):
        self.waited, self.timed_out, self.missed = self.waited + seconds, self.timed_out or timed_out, True


class _ReceiptWrites:
    """Windows receipt outbox. Backoff never holds this lock or Jobs.lock.

    A complete, fsynced pending file is also a restart receipt. Revisions keep an
    older pending file from superseding a newer receipt if cleanup was interrupted.
    The writer never takes Jobs.lock, including when shutdown waits for it.
    """
    def __init__(self, directory):
        self.directory = directory
        self.lock = threading.RLock()
        self.pending = {}
        self.revision = 0
        self.worker = None
        self.stopped = threading.Event()
        self.registered = False

    def save(self, row):
        with self.lock:
            self.revision += 1
            value = {k: v for k, v in row.items() if not k.startswith('_')}
            value['_receipt_revision'] = self.revision
            self.directory.mkdir(parents=True, exist_ok=True)
            temporary = self.directory / (row['id'] + '.' + uuid.uuid4().hex + '.pending')
            try:
                with temporary.open('x', encoding='utf-8') as stream:
                    json.dump(value, stream, indent=1)
                    stream.flush()
                    os.fsync(stream.fileno())
            except BaseException:
                temporary.unlink(missing_ok=True)
                raise
            previous = self.pending.get(row['id'])
            self.pending[row['id']] = temporary
            if previous is not None:
                self._remove(previous)
            self.retry()

    def drop(self, identity):
        """A row that is taken out for good: what of it was still to be written is not written."""
        with self.lock:
            self.pending.pop(identity, None)

    @staticmethod
    def _remove(path):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass  # A stale pending receipt has a lower revision and cannot win on load.

    def _flush(self):
        # The same lock serializes snapshot publication and retries, so a retry
        # cannot overwrite a later cancellation, resume or updated result.
        with self.lock:
            for identity, temporary in list(self.pending.items()):
                try:
                    os.replace(temporary, self.directory / (identity + '.json'))
                except OSError:
                    continue
                del self.pending[identity]
                for stale in self.directory.glob(identity + '.*.pending'):
                    self._remove(stale)
            if not self.pending and self.registered:
                atexit.unregister(self.close)
                self.registered = False

    def retry(self):
        with self.lock:
            self._flush()
            if not self.pending:
                return
            if not self.registered:
                atexit.register(self.close)
                self.registered = True
            if self.worker is None and not self.stopped.is_set():
                self.worker = threading.Thread(target=self._backoff, name='agent-receipts', daemon=True)
                self.worker.start()

    def _backoff(self):
        # Including retry()'s first attempt: eight tries, 2.8 seconds of waiting.
        try:
            for attempt in range(1, 8):
                if self.stopped.wait(.1 * attempt):
                    return
                self._flush()
                with self.lock:
                    if not self.pending:
                        return
            logging.getLogger(__name__).warning('Agent receipts remain pending; will retry on save, tick or shutdown')
        finally:
            with self.lock:
                self.worker = None

    def close(self):
        self.stopped.set()
        with self.lock:
            worker = self.worker
        if worker is not None:
            worker.join()
        for attempt in range(8):
            self._flush()
            with self.lock:
                if not self.pending:
                    break
            if attempt < 7:
                time.sleep(.1 * (attempt + 1))
        with self.lock:
            if self.pending:
                logging.getLogger(__name__).warning('Agent receipts retained for recovery on restart')
            if self.registered:
                atexit.unregister(self.close)
                self.registered = False


# The text of every record file as load() last read it, so a start opens only the files that changed.
# No .json ending: private_refs reads such files as records, and the kept text would hold a deleted conversation's files.
RECORDS_CACHE = '.records-cache'

# Turn order: foreground (what the person just asked for) before background (batches) before draft. A job
# without a priority (every Agent job, every job stored before priorities) is foreground, so on its own the
# queue is first come, first served exactly as before. Within a tier, the stored order key, else the time.
PRIORITIES = ('foreground', 'background', 'draft')


def turn_key(row):
    priority = row.get('priority')
    rank = PRIORITIES.index(priority) if priority in PRIORITIES else 0
    order = row.get('order')
    return (rank, order if type(order) in (int, float) and math.isfinite(order) else row['created_at'], row['created_at'])


GPU_ACTIVITY = dict(generate='video', image='image', image_edit='image', vlm='vlm', enhance='vlm', music='audio',
                    stems='audio', finish_sound='audio', voice='audio', voice_say='audio')


# After a restart the person asked for, nothing is started for at most this long while the page's queue is put back.
SETTLE_SECONDS = 60.
# A finished Agent task keeps what it asked for (prompts, lines, pictures, answers) only this long.
RECORD_RETENTION = 30 * 24 * 3600
_KEPT = ('id', 'kind', 'status', 'created_at', 'updated_at', 'started_at', 'finished_at', 'depends_on', 'parent', 'take')


def forget_record(row):
    """A finished task cut down to what is needed to know it ran: id, kind, status, times, the task it hangs under,
    a short failure code, and the work number (run folder) or picture file it made. Everything it was asked or
    answered - prompts, labels, lines, questions, pictures, local paths - is gone. Pure: ``row`` is not changed."""
    value = {key: deepcopy(row[key]) for key in _KEPT if key in row}
    # Which message of the person's a plugin's card ran for, by number and digest: deleting what it made is no new turn (canvas_nodes.Asked).
    metadata = (row.get('spec') or {}).get('metadata')
    asked = metadata.get('asked') if row.get('kind') == 'plugin_node' and isinstance(metadata, dict) else None
    value['spec'] = dict(metadata=dict(asked=dict(turn=asked.get('turn'), same=asked.get('same')))) if isinstance(asked, dict) else {}
    value['work_deleted'] = True
    error = row.get('error')
    if isinstance(error, dict) and isinstance(error.get('code'), str):
        value['error'] = dict(code=error['code'][:64])
    result, kept = row.get('result'), {}
    if isinstance(result, dict):
        for key in ('run', 'work'):
            if isinstance(result.get(key), str):
                kept[key] = result[key]
        for key in ('video', 'image'):
            item = result.get(key)
            if isinstance(item, dict) and isinstance(item.get('file'), str) and not re.match(r'^(?:/|[A-Za-z]:|\\\\)', item['file']):
                kept[key] = dict(file=item['file'])
            elif isinstance(item, str) and not re.match(r'^(?:/|[A-Za-z]:|\\\\)', item):
                kept[key] = item
        if isinstance(result.get('file'), str) and not re.match(r'^(?:/|[A-Za-z]:|\\\\)', result['file']):
            kept['file'] = result['file']
    if kept:
        value['result'] = kept
    return value


def old_checks(activity, port):
    """Put the old ways of telling the GPU is busy (ComfyUI's queue, the picture service, the prompt model) on a
    register as its probes; returns their removers. The host adapter puts the same ones, by the same names, on the
    server's register (gpu_probes.watch), so either may come first; each name is asked once. A process without
    ComfyUI's queue (FreeVideo's own page service: port.has_queue() is False) has no queue to ask."""
    queue = getattr(port, 'has_queue', None)
    without = ('queue_busy',) if callable(queue) and not queue() else ()
    return [activity.probe(kind, getattr(port, name), name=name)
            for kind, name in (('video', 'queue_busy'), ('image', 'image_busy'), ('vlm', 'vlm_busy'))
            if callable(getattr(port, name, None)) and name not in without]


class Jobs:
    # Defaults for a store made without __init__ (tests build one by hand): no feed listening, never paused.
    # holds: a task's held mark is obeyed only while the queue feed (tasks/feed.py) is attached, which is also what
    # can release it; without it (the task interface off) a task set aside earlier runs in its turn as before.
    # takeovers: how often this process took the store over from another one since it started. Counted once its jobs are
    # here, so whoever reads the jobs only at the start knows to read them again (canvas_objects.register).
    takeovers = 0
    on_change = None
    paused = False
    said_making = None      # when restart.MAKING was touched last, while a video is made
    _purge_again = None     # when to go on with the old records a start left (purge_records)
    holds = False

    def __init__(self, port, directory, *, clock=now, activity=None, executors=(), executor=None):
        self.port = port
        # What runs a dispatched generation (tasks/executor.py): ComfyUI, or `executor` (the engine executor when
        # FreeVideo runs without ComfyUI); the store talks only to this.
        from ..tasks.executor import ComfyExecutor
        self.executor = executor if executor is not None else ComfyExecutor(self)
        # Every executor by name; a row records the one that runs it ('comfy' when it says nothing).
        self.executors = {self.executor.name: self.executor}
        for executor in executors:   # other executors (a remote server), known before saved rows are read
            self.executors[executor.name] = executor
        for executor in self.executors.values():
            if getattr(executor, 'owner', False) is None:   # an executor made before its job store (the engine)
                executor.owner = self
        # Who uses the GPU (tasks/activity.py): the executor's queue, the picture service and the prompt model are
        # its probes, so the turns below are the ones they always were.
        from ..tasks.activity import Activity
        self.activity = activity if activity is not None else Activity()
        # The old checks (ComfyUI's queue is the ComfyUI executor's), and every other executor on this computer's GPU
        # (the engine); a remote server's queue is its own.
        self._probes = old_checks(self.activity, port) + [
            self.activity.probe('video', getattr(executor, 'at_work', executor.busy), name='executor:' + executor.name)
            for executor in self.executors.values() if executor.local_gpu and not getattr(executor, 'comfy_rows', False)]
        self._was_active = False
        self.ticks = 0
        # The queue feed (tasks/feed.py) hears of every change here: on_change(row, or None for the queue as a
        # whole), called on the changing thread, often under this queue's lock, so it must only take note.
        # paused holds every waiting job back; a job with held set waits until it is released. Work already
        # handed to the GPU or the CPU is never touched.
        self.on_change = None
        self.paused = False
        self.directory = Path(directory)
        self.clock = clock
        self.limit_record_root = None  # The installation folder, set by the server; None keeps no record.
        self.jobs = {}
        self.unreadable = 0
        self.unopened = set()  # Tasks whose file another program held at the start: kept as they are for the next one.
        self.stopped = {}              # videos a restart the person asked for cut off: take_up_stopped()
        self.settling = 0.             # until then nothing is started: the page's queue is being put back (kept_queue)
        self.lock = threading.RLock()
        # Each chain's view as progress() last read it, for a read made while the runner writes a receipt.
        self._chains_seen = {}
        self._receipts = _ReceiptWrites(self.directory) if windows() else None
        self.cpu = threading.Semaphore(1)
        # Films are put together one after another on a thread of their own: however many wait, none of them holds a
        # thread the page's answers come from (asyncio.to_thread).
        self.films = ThreadPoolExecutor(1, 'freevideo-film')
        # Optional executor hook: called as parent_allowed(row['parent']) before a
        # child with a parent may start. A False answer records the job as cancelled.
        self.parent_allowed = None
        # Optional: called as session_open(sid) while work for a conversation is committed; raises if it is gone.
        self.session_open = None
        # routes.py: whether what an assistant starts in a conversation may be another device's wish, and whether devices
        # may still use the assistant. When not, what it started for one starts no more (device_held).
        self.for_device, self.device_may_speak, self._devices = lambda session: False, lambda: True, (None, True)
        from .projects import Projects
        # The page keeps its projects under ComfyUI's output folder; loading may already poll project jobs.
        self.projects = Projects(port.output_root)
        from .images import Images
        self.images = Images(self, self.directory.parent / 'images')
        from .whitebox import Whitebox
        self.whitebox = Whitebox(self.directory.parent / 'whitebox', port.output_root)
        # The job store's folder is shared by every FreeVideo process on this computer (ComfyUI, or FreeVideo's own
        # page service): one of them owns it at a time (chain_lock), and only the owner loads, dispatches and takes
        # over rows; the other answers that it cannot and tries again when asked.
        from .. import chain_lock
        if chain_lock.held_reason():
            # Another process runs this computer's chains, so it runs the tasks too: never split the two between
            # processes started at the same moment. Taken after the chains, when they are.
            chain_lock.defer(self.directory, retry=self._take_ownership)
            self.owned = False
        else:
            try:
                chain_lock.acquire(self.directory, retry=self._take_ownership)
                self.owned = True
            except chain_lock.Held:
                self.owned = False
        if self.owned:
            self.load()
        from .productions import Productions
        self.productions = Productions(self)
        from .cast import Cast
        self.cast = Cast(self)
        films = self.parent_allowed
        # A card's reference pictures are its own children; everything else belongs to a film.
        self.parent_allowed = lambda parent: (self.cast.allows(parent) if 'cast' in parent
                                              else films(parent) if films is not None else True)

    # Records -------------------------------------------------------------------------------------------
    def load(self):
        self.unreadable, self.unopened = 0, set()
        if not self.directory.is_dir():
            return
        # One atomic batch receipt is the commit point. Later per-job records
        # override its initial rows. A crash never exposes a partial submission.
        initial = {}
        unreadable_ids, unreadable_batches = set(), set()

        def readable(row):
            return (isinstance(row, dict) and specs.JOB_ID.fullmatch(str(row.get('id')))
                    and row.get('kind') in ('generate', 'assemble', 'export', 'listen', 'voice_lines', 'image_edit', plugin_jobs.KIND) + GPU_KINDS
                    and row.get('status') in ACTIVE + DONE and isinstance(row.get('spec'), dict)
                    and type(row.get('created_at')) in (int, float) and math.isfinite(row['created_at'])
                    and (self._receipts is None or (type(row.get('_receipt_revision', 0)) is int
                         and row.get('_receipt_revision', 0) >= 0)))

        try:
            with os.scandir(self.directory) as entries:
                listed = list(entries)
        except OSError:
            listed = []
        paths, stamps = [], {}
        for entry in listed:
            paths.append(self.directory / entry.name)
            try:
                found = entry.stat()    # taken before the file is read
                stamps[entry.name] = [found.st_mtime_ns, found.st_size]
            except OSError:
                pass
        cached, kept = self._read_record_cache(), {}

        def matching(pattern):
            return sorted(path for path in paths if fnmatch(path.name, pattern))

        def read(path):
            stamp, old = stamps.get(path.name), cached.get(path.name)
            text = old[2] if stamp and old and old[:2] == stamp else shared_file.read_text(path)
            if stamp:
                kept[path.name] = [*stamp, text]
            return text

        for path in matching('b*.json'):
            if not re.fullmatch(r'b[0-9a-f]{32}', path.stem):
                continue
            try:
                batch = json.loads(read(path))
                if not isinstance(batch, dict) or not isinstance(batch.get('jobs'), list):
                    raise ValueError
            except FileNotFoundError:
                continue
            except (OSError, ValueError, KeyError, TypeError):
                unreadable_batches.add(path)
                logging.getLogger(__name__).warning('Skipped an unreadable batch file')
                continue
            bad = False
            for row in batch['jobs']:
                if readable(row):
                    initial[row['id']] = row
                else:
                    bad = True
                    identity = row.get('id') if isinstance(row, dict) else None
                    if isinstance(identity, str) and specs.JOB_ID.fullmatch(identity):
                        unreadable_ids.add(identity)
                    else:
                        # No task id can be recovered: count this receipt once.
                        unreadable_batches.add(path)
            if bad:
                logging.getLogger(__name__).warning('Skipped an unreadable batch file')
        records, own, beside = list(initial.values()), {}, set()      # own: the row its own file holds; beside: ids with a .pending
        for path in matching('j*.json'):
            if not specs.JOB_ID.fullmatch(path.stem):
                continue
            try:
                row = json.loads(read(path))
                if not readable(row) or row['id'] != path.stem:
                    raise ValueError
                records.append(row)
                own[row['id']] = row
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as error:
                unreadable_ids.add(path.stem)
                if isinstance(error, OSError):
                    self.unopened.add(path.stem)
                logging.getLogger(__name__).warning('Skipped an unreadable job file')
        if self._receipts is not None:
            for path in matching('j*.pending'):
                beside.add(path.name.partition('.')[0])
                try:
                    row = json.loads(read(path))
                    if readable(row) and path.name.startswith(str(row.get('id')) + '.'):
                        records.append(row)
                except (FileNotFoundError, ValueError):
                    continue  # An interrupted staging write is not a receipt.
                except OSError:
                    identity = path.name.partition('.')[0]
                    if specs.JOB_ID.fullmatch(identity):
                        unreadable_ids.add(identity)
                        self.unopened.add(identity)
            latest = {}
            for row in records:
                if not isinstance(row, dict) or not specs.JOB_ID.fullmatch(str(row.get('id'))):
                    continue
                revision = row.get('_receipt_revision', 0)
                if type(revision) is not int or revision < 0:
                    continue
                self._receipts.revision = max(self._receipts.revision, revision)
                previous = latest.get(row['id'])
                if previous is None or revision >= previous.get('_receipt_revision', 0):
                    latest[row['id']] = row
            records = list(latest.values())
        # What each task's own file says. Only a task that is another one after all of this is written: writing them all, each
        # to a new file put over the old one, looks like a program that takes a person's files, and one that guards the
        # computer may stop it for that. {id: (row, its text)}
        filed = {}

        def as_filed(row):
            if own.get(row['id']) is row and row['id'] not in beside:
                filed[row['id']] = row, self.receipt(row)
        for row in records:
            # What is left of a held task is older than its file: a finished one would run again and be written over.
            if readable(row) and row['id'] not in self.unopened:
                if row['kind'] == 'generate' and not specs.one_run(row['spec']):
                    # Before device-aware Agent planning, every accepted job used the unknown limit. The same at every start.
                    row['spec'].setdefault('single_max_frames', None)
                as_filed(row)
                if row.get('status') == 'running' and row['kind'] in ('assemble', 'export', 'listen', 'voice_lines', 'image_edit') + GPU_KINDS:
                    # The work ran in the process that stopped. Its request is whole, so it goes back in line
                    # in its place; restart says when it ends instead.
                    ended = restart.after_restart(row, self.clock(), self.port)
                    if ended is not None:
                        self.finish(row, ended[0], error=ended[1], save=False)
                # A plugin's node handed over is not in this table: plugin_jobs.poll asks the plugin queue, which kept its answer.
                row['_restored'] = True
                if row['kind'] == 'generate' and row['status'] in ACTIVE:
                    # Waiting, queued or running when the process restarted: this process runs it
                    # under the one-pass rule, however it is started again. A finished job is left.
                    note = self.legacy_one_pass_note(row['spec'])
                    if note:
                        row['spec']['sampling_note'] = note
                self.jobs[row['id']] = row
        self.unreadable = len(unreadable_batches) + len(unreadable_ids - self.jobs.keys())
        purged = self.purge_records(most=FORGET_AT_ONCE)
        for identity in purged:
            as_filed(self.jobs[identity])       # that wrote it
        # Videos made, or waiting in their executor, when the process stopped: below they are read back. The ones this
        # restart interrupted continue by themselves afterwards, but for one that was being made as the computer itself began again: where
        # making it takes the computer down, it would do so at every start, so it waits for the person ("Continue generating").
        # A page's video in parts is continued by the person, from the page or the task list.
        # Unless the person asked for the restart: then those go on too, once the page's own queue is back (kept_queue).
        from .. import kept_queue
        asked = kept_queue.asked(self.directory.parent)
        stopped = {row['id']: row.get('started_at') for row in sorted(self.jobs.values(), key=turn_key)
                   if row['kind'] == 'generate' and row['status'] in ('queued', 'running') and (asked or not row.get('page_chain'))}
        for row in self.jobs.values():
            unchanged = (row['status'] in DONE and not row.get('resume_pending')
                         and row['id'] in filed and self.receipt(row) == filed[row['id']][1])
            try:
                self.switch_local(row)
                if unchanged:
                    as_filed(row)       # a finished one moves in the same way at every start
            except Exception as error:
                self.poll_failure(row, error)
        for row in self.jobs.values():
            executor = self.executor_for(row) if row['kind'] == 'generate' else self.executor
            if row['kind'] == 'generate' and self.own_run(row):
                # Another executor's run (a remote server): ask it again after the restart; it may be unreachable
                # now, which is waiting, never a failure decided here. Its second passes included.
                recover, handle = getattr(executor, 'recover', None), self.run_handle(row)
                if row['status'] not in DONE and callable(recover) and handle is not None:
                    try:
                        recover(handle)
                    except Exception as error:
                        self.log_poll_failure(row, error)
                continue
            # A second pass is read from ComfyUI's history as before, unless the canvas ran it (it ends here like any
            # canvas run: ComfyUI's queue went with the restart).
            if (row['kind'] != 'generate' or specs.one_run(row['spec']) and not row.get('adopted')
                    or row['status'] in DONE and not row.get('resume_pending')
                    or row.get('cancelled_in_jobs')):
                continue
            try:
                if row.get('chain_id') or row.get('chain_submission'):
                    runner = self.chain_runner()
                    if runner is not None and not row.get('chain_id'):
                        with runner.lock:
                            record = next((r for r in runner.records.values()
                                           if r.get('client_id') == 'agent:' + row['id']), None)
                            if record is not None:
                                row['chain_id'] = record['id']
                    if row.get('chain_id'):
                        self.poll_chain(row)
                        continue
                    self.finish(row, 'interrupted', error=chain_error('interrupted',
                        'Generation stopped before its chain receipt could be recovered.',
                        'POST /freevideo/agent/v1/jobs/%s/resume to continue this job.' % row['id'],
                        retryable=True).view(), save=False)
                elif row['status'] in ('queued', 'running', 'cancelling') and row.get('adopted'):
                    # A canvas run belongs to the ComfyUI that restarted: nothing of it is kept to continue.
                    self.finish(row, 'interrupted', error=chain_error('canvas_interrupted',
                        'The generation service restarted during this run, and nothing from it was kept.',
                        'Run it again.', retryable=False).view(), save=False)
                elif row['status'] in ('queued', 'running', 'cancelling'):
                    self.finish(row, 'interrupted', error=chain_error('interrupted',
                        'This generation has no durable chain receipt.',
                        'POST /freevideo/agent/v1/jobs/%s/resume to create its chain.' % row['id'],
                        retryable=True).view(), save=False)
            except Exception as error:
                self.poll_failure(row, error)
        if asked:
            self.stopped, self.settling = stopped, time.monotonic() + SETTLE_SECONDS
        else:
            if restart.computer_went(self.directory):
                for identity, since in stopped.items():
                    row = self.jobs.get(identity)
                    if since is not None and row is not None and row['status'] == 'interrupted' and isinstance(row.get('error'), dict):
                        where = restart.was_at(self.directory, row, self.steps_there(row))
                        if where:
                            row['error'] = dict(row['error'], memory_stop=where)
                stopped = {identity: since for identity, since in stopped.items() if since is None}
            self._go_on(stopped)
        restart.made_to_the_end(self.directory)
        for row in self.jobs.values():
            if row.get('_restored'):
                row.pop('_restored')
                try:
                    text = self.receipt(row)
                    if row['id'] in filed and filed[row['id']] == (row, text):
                        self.keep(text)
                    else:
                        self.save(row)
                except OSError as error:
                    self.log_poll_failure(row, error)
        # A run that ended while this process was stopping may not have been given back to its executor
        # (the result was kept first): give it back now. Only rows of a non-ComfyUI executor note this.
        for row in list(self.jobs.values()):
            if row['status'] in DONE and 'run' in row and row.get('released_at') is None:
                try:
                    self.release_run(row)
                except Exception as error:  # the executor may be unreachable now; the next start tries again
                    self.log_poll_failure(row, error)
        # The text of what was just cut down is not kept, nor of a pending receipt that is gone.
        kept = {name: value for name, value in kept.items()
                if not any(identity in name or name.startswith('b') and identity in value[2] for identity in purged)
                and (not name.endswith('.pending') or (self.directory / name).exists())}
        if purged or kept != cached:
            self._write_record_cache(kept)

    def _read_record_cache(self):
        """{name: [st_mtime_ns, st_size, text]}; empty when the cache is missing or not one."""
        try:
            value = json.loads((self.directory / RECORDS_CACHE).read_text(encoding='utf-8'))
            if value['schema'] != 1:
                return {}
            return {name: entry for name, entry in value['files'].items()
                    if isinstance(entry, list) and len(entry) == 3 and isinstance(entry[2], str)}
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return {}

    def _write_record_cache(self, files):
        temporary = self.directory / (RECORDS_CACHE + '.' + uuid.uuid4().hex[:8] + '.tmp')
        try:
            with temporary.open('x', encoding='utf-8') as stream:
                json.dump(dict(schema=1, files=files), stream)
            shared_file.replace(temporary, self.directory / RECORDS_CACHE)
            return True
        except OSError:
            logging.getLogger(__name__).warning('Could not keep the job records for the next start')
            return False
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def _drop_record_cache(self, identities):
        """The cache holds the records' text: what names a record that was removed or cut down leaves it (and any
        half-written copy goes). The rest stays, so the next start is as quick. A cache that cannot be rewritten is removed."""
        gone = set(identities)
        cached = self._read_record_cache()
        kept = {name: value for name, value in cached.items()
                if name.partition('.')[0] not in gone
                and not (name.startswith('b') and any(identity in value[2] for identity in gone))}
        stale = list(self.directory.glob(RECORDS_CACHE + '.*.tmp'))
        if kept != cached or not kept:
            if not kept or not self._write_record_cache(kept):
                stale.append(self.directory / RECORDS_CACHE)
        for path in stale:
            try:
                shared_file.remove(path)
            except FileNotFoundError:
                pass
            except OSError:
                logging.getLogger(__name__).warning('Could not remove the kept job records')

    def _go_on(self, stopped, asked=False):
        """Videos a restart cut off continue ({id: since when each was made}). `asked`: the person asked for it. Such a restart
        is not counted, as it is no sign that a video takes the process down with it; and one whose finished parts are being
        joined, or that has not been read back yet, is taken up by a later tick, with those behind it. Returns those that go on."""
        on, left = [], {}
        for place, (identity, running_since) in enumerate(stopped.items()):
            row = self.jobs.get(identity)
            if row is None or asked and not self.executor_for(row).local_gpu:
                continue                    # a server's went on meanwhile
            cut = self._how_cut_off(row) if asked else 'over'
            if cut == 'later':
                left = dict(list(stopped.items())[place:])
                on += left
                break
            if cut == 'going':
                on.append(identity)
                continue
            try:
                if asked and self._refined_again(row):
                    on.append(identity)
                    continue
                if not restart.video_again(dict(row, restarts=0) if asked else row):
                    continue
                count = row.get('restarts', 0)
                # Keys are one namespace for every job: this one is the job's and this restart's.
                self.resume(identity, key='restart-%s-%s' % (identity, uuid.uuid4().hex[:12] if asked else count + 1))
                row = self.jobs[identity]
                row.update(restarts=count if asked else count + 1, restarted=dict(at=self.clock(), running_since=running_since))
                self.save(row)
                on.append(identity)
                if asked and row.get('page_chain'):
                    from .. import jobs_journal
                    jobs_journal.withdraw([row['chain_id']], root=Path(self.port.output_root))      # listed as cut off
            except Exception as error:  # it stays interrupted, with the resume it offers
                self.log_poll_failure(row, error)
        if asked:
            self.stopped = left         # only now: at no moment does one that goes on look as if it were over (unfinished)
        return on

    def step_of(self, row):
        """(job, the step it is at, how many) of a video made in one part, None where that is not known."""
        try:
            said = self.progress(row)
            step = said.get('step') or {}
            if (said.get('block') or {}).get('total', 1) == 1 and type(step.get('done')) is int and type(step.get('total')) is int:
                return row['id'], min(step['total'], step['done'] + 1), step['total']
        except Exception:  # noqa: BLE001 - it is then said without the step
            pass
        return None

    def steps_there(self, row):
        """Whether the same request would go on after finished steps: what the last run that was cut off left, and whole: a file
        that was being written as the power went has its length and not its contents."""
        from zipfile import is_zipfile      # as PyTorch writes them: the end of such a file says that it is all there
        try:
            if model := row['spec'].get('video_model'):
                from .. import comfy_bridge, video_models, video_part
                path = video_part.steps_file(comfy_bridge.installation_root(), video_models.row(model))
                from safetensors import safe_open
                with safe_open(path, 'np') as file:             # its table, and a length that goes with it; else it raises
                    return bool(file.keys())
            from ..interrupted_runs import last_run
            from ..stopped_run import KEPT
            run = last_run(self.port.output_root)
            return run is not None and any(is_zipfile(run / 'video.artifacts' / name) for name in KEPT[:4])
        except Exception:  # noqa: BLE001 - nothing is promised then
            return False

    def _how_cut_off(self, row):
        """Of a video that a restart cut off: 'over' (how it ended is known), 'going' (it is under way again already) or 'later' (its
        finished parts are being joined, or it could not be read)."""
        with self.lock:
            runner = self.chain_runner() if row.get('chain_id') else None
            if runner is not None:
                with runner.lock:
                    record = runner.records.get(row['chain_id'])
                    if record is not None and (record['output_state'] == 'joining' or row['chain_id'] in runner.recover):
                        return 'later'
            if row['status'] in ('queued', 'running', 'cancelling'):
                try:
                    if row.get('chain_id') and not self.own_run(row):
                        self.poll_chain(row)
                    elif self.run_handle(row) is not None:
                        self.poll_generation(row)
                except Exception as error:  # noqa: BLE001 - tried again with the next tick
                    self.poll_failure(row, error)
                    return 'later'
            return 'going' if row['status'] in ACTIVE else 'over'

    def cut_off(self, whose):
        """(task id, its chain's id or None) of the video that a kept queue names by its job, chain or run, when the restart the
        person asked for cut it off; else None."""
        with self.lock:
            for identity in self.stopped:
                row = self.jobs.get(identity)
                if row is not None and (identity == whose.get('job') or whose.get('chain') and row.get('chain_id') == whose['chain']
                                        or whose.get('run') and (self.run_handle(row) or {}).get('run_id') == whose['run']):
                    return identity, row.get('chain_id') or None
        return None

    def unfinished(self, identity):
        """Whether this video is still to be made."""
        row = self.jobs.get(identity)
        return identity in self.stopped or row is not None and row['status'] in ACTIVE

    def _refined_again(self, row):
        """A second pass keeps nothing to continue from: it is made from its start, in the place it had."""
        parent = row.get('parent') or {}
        if (not specs.one_run(row['spec']) or row.get('adopted') or row['status'] != 'interrupted' or row.get('cancelled_by') == 'user'
                or parent.get('production') or parent.get('cast')):
            return False
        with self.lock:
            again = {k: v for k, v in row.items() if k not in ('error', 'result', '_cancel', 'cancel_requested', 'run', 'comfy', 'released_at')}
            again.update(status='waiting', started_at=None, finished_at=None, updated_at=self.clock(), attempt=row.get('attempt', 1) + 1)
            self.save(again)
            replace(row, again)
        return True

    def take_up_stopped(self, line=()):
        """Go on with the videos that a restart the person asked for cut off (kept_queue.begin says when). `line`: their ids as they
        stood in the line, what was at work first; any other comes after, in turn order. Returns those that do."""
        first = {identity: self.stopped[identity] for identity in line if identity in self.stopped}
        self.stopped = dict(first, **{identity: since for identity, since in self.stopped.items() if identity not in first})
        return self._go_on(self.stopped, asked=True)

    def stopped_by_person(self, prompts):
        """Which of these runs of the page the person had stopped: they had not come to their end when FreeVideo restarted."""
        with self.lock:
            return {row['comfy']['prompt_id'] for row in self.jobs.values() if row.get('adopted') and row.get('cancelled_by') == 'user'
                    and (row.get('comfy') or {}).get('prompt_id') in prompts}

    def forget_adopted(self, prompts):
        """The records of runs that a restart cut off and that are in line again: each is recorded anew as it starts."""
        with self.lock:
            gone = {identity for identity, row in self.jobs.items()
                    if row.get('adopted') and (row.get('comfy') or {}).get('prompt_id') in prompts}
            for identity in gone:
                self.jobs.pop(identity)
                if self._receipts is not None:
                    self._receipts.drop(identity)
                for path in [self.directory / (identity + '.json'), *self.directory.glob(identity + '.*.pending')]:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
            if gone:
                self._rewrite_batches(lambda row: None if row.get('id') in gone else row)
                self.changed()

    def changed(self, row=None):
        hook = self.on_change
        if hook is not None:
            try:
                hook(row)
            except Exception:  # noqa: BLE001 - a listener never fails the change it hears of
                logging.getLogger(__name__).warning('A queue change listener failed', exc_info=True)

    @staticmethod
    def receipt(row):
        return json.dumps({k: v for k, v in row.items() if not k.startswith('_')}, indent=1)

    @staticmethod
    def keep(text):
        """save() for a task whose file already says this: nothing is written, the files it names are still in use."""
        from .. import private_store
        from ..private_refs import uses
        with private_store.LOCK:
            private_store.claim(uses(text))

    def save(self, row):
        from .. import private_store
        from ..private_refs import uses
        self.changed(row)
        if self._receipts is not None:
            with self.lock, private_store.LOCK:
                self._receipts.save(row)
                private_store.claim(uses(json.dumps({k: v for k, v in row.items() if not k.startswith('_')})))
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / (row['id'] + '.json')
        temporary = path.with_name(path.name + '.' + uuid.uuid4().hex[:8] + '.tmp')
        text = self.receipt(row)
        with temporary.open('w', encoding='utf-8') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        with private_store.LOCK:
            os.replace(temporary, path)
            private_store.claim(uses(text))

    def retry_pending(self):
        if self._receipts is not None:
            self._receipts.retry()

    def leave_activity(self):
        """Leave a shared activity register: take out this queue's old busy checks and end what it registered."""
        while self._probes:
            self._probes.pop()()
        for row in self.rows():
            self.release_gpu(row)

    def close(self):
        self.leave_activity()
        if getattr(self, 'owned', False):
            restart.made_to_the_end(self.directory)
        if getattr(self, 'owned', False):
            # Another FreeVideo process (or a store made again in this one) may own the folder from now on.
            from .. import chain_lock
            chain_lock.release(self.directory)
            self.owned = False
        self.productions.close()
        if self._receipts is not None:
            self._receipts.close()

    def touch(self, row, **changes):
        with self.lock:
            row.update(changes, updated_at=self.clock())
            if changes.get('status') == 'running':
                row['_asleep'] = slept.total()
            self.save(row)

    def finish(self, row, status, *, result=None, error=None, save=True):
        try:
            self._finish(row, status, result=result, error=error, save=save)
        finally:
            # Only once the row reads as ended: a registration racing this finish either came first (and is
            # ended here) or sees the end and registers nothing (hold_gpu). Never a token left behind.
            self.release_gpu(row)

    def _finish(self, row, status, *, result=None, error=None, save=True):
        if error is not None and row['kind'] == plugin_jobs.KIND:
            error = plugin_jobs.failure(error, row.get('request_id') or errors.request_id())
        elif error is not None:
            error = errors.capture_other_usage(error)
            code = error.get('code', 'internal_error')
            report_id = error.get('report_id')
            if code == 'invalid_json' and row['kind'] in ('vlm', 'enhance'):
                code = 'vlm_invalid_json'
            failure_reasons = errors.reasons(dict(error, code=code))
            # The phase it stopped in, the name of what stopped it and the line of ours that gave up: build() knows none of them.
            facts = {key: value for key, value in (('phase', error.get('phase')), ('cause', error.get('cause')), ('raised_at', error.get('raised_at')), ('exception', error.get('exception')
                     or (errors.exception_name(error.get('message')) if row['kind'] != 'image' else ''))) if value}
            if code != error.get('code') or not error.get('request_id') or row['kind'] == 'image':
                # build() writes the code's general sentence: what the program said stays with the job, as it does
                # for a video made in parts (generation_failure), without paths, prompts or names.
                said = self.program_text(row, error['message']) if (row['kind'] != 'image' and code in errors.PROGRAM_TEXT
                                                                    and error.get('message')) else ''
                error = errors.build(code, details=error.get('details'),
                    request=row.get('request_id'), action_required=code != 'cancelled',
                    kind=row['kind'], stage='terminal', resumable=not specs.one_run(row['spec']),
                    report_id=error.get('report_id'), memory=error.get('memory'), image_stage=error.get('stage'),
                    other_usage=error.get('other_usage'))
                if row['kind'] == 'image':
                    failure_reasons = {k: error[k] for k in errors.REASON_KEYS if k in error}
                elif said:
                    error['message'] = said
                error.update(facts)
        if error is not None and row['kind'] != plugin_jobs.KIND:
            error = {k: v for k, v in error.items() if k not in errors.REASON_KEYS}
            error = dict(error, request_id=row.get('request_id') or error['request_id'], **failure_reasons)
            if row['kind'] != 'image' and isinstance(report_id, str) and re.fullmatch(r'[a-f0-9]{32}', report_id):
                error['report_id'] = report_id
            if error.get('next'):
                error['next'] = errors.recovery(error['code'], kind=row['kind'], stage='terminal',
                    resumable=not specs.one_run(row['spec'])).replace('{id}', row['id'])
                owner = (row.get('parent') or {}).get('production')
                if owner and '/resume' in error['next']:
                    error['next'] = ManagedByProduction(owner).view()['next']
                card = (row.get('parent') or {}).get('cast')
                if card and '/resume' in error['next']:
                    error['next'] = CAST_AGAIN % card
            if row.get('cancelled_by') == 'user' and status == 'cancelled':
                error['next'] = USER_STOP_NEXT
        if row['status'] == status and row.get('error') == error and row.get('finished_at') is not None:
            if result is not None and row.get('result') != result:
                row['result'] = result
                if save:
                    self.save(row)
            elif save:
                self.retry_pending()
            return
        if row['kind'] == 'generate' and row.get('spec', {}).get('release_gpu_after') is True and not row.pop('_card_asked', False):
            self.ask_card(row)
        row.pop('_card_until', None)     # a resumed job waits anew
        row.update(status=status, finished_at=self.clock(), updated_at=self.clock())
        row.pop('slept_seconds', None)
        if (napped := slept.since(row.pop('_asleep', None))) is not None:
            row['slept_seconds'] = napped     # not work: the next estimates leave it out (tasks/estimate.took)
        if result is not None:
            row['result'] = result
        if error is not None:
            row['error'] = error
        else:
            row.pop('error', None)
        if status == 'succeeded' and row['kind'] == 'generate':
            self.keep_recipe(row)
        if save:
            self.save(row)

    def ask_card(self, row):
        """Ask the card back that this job's video was made on: release_idle's answer, {} when it could not be asked."""
        from ..tasks.engine_executor import release_idle
        try:
            return release_idle('agent_requested', row.get('chain_id') or (self.run_handle(row) or {}).get('run_id')) or {}
        except Exception:
            return {}

    def giving_card_back(self, row):
        """Whether an ended video waits before it reads as done: the agent runs another model on this card next, and the engine
        process still ends the request (it answers 'busy' and keeps the card). Asked again at each tick, never waited for here
        (the caller has the lock), for RELEASE_WAIT_SECONDS at most, and not when another job takes the card: that one uses what
        is loaded."""
        if row['status'] not in ACTIVE or row.get('spec', {}).get('release_gpu_after') is not True:
            return False
        if self.ask_card(row).get('reason') == 'busy' and not self.card_wanted(row):
            until = row.setdefault('_card_until', time.monotonic() + RELEASE_WAIT_SECONDS)
            if time.monotonic() < until:
                return True
        row['_card_asked'] = True       # it ends now, and need not ask once more; one that ends otherwise meanwhile does
        return False

    def card_wanted(self, row):
        """Whether another job uses the card, or is about to: not one the person holds back, nor one that waits for a model's download
        or for another job. With several cards, one that is being made is on a card of its own."""
        several = self.scheduler() is not None
        def next_up(other):
            if other['status'] != 'waiting' or other.get('_dispatching'):
                return not several or other['status'] not in ('running', 'cancelling')
            return not (self.paused or self.holds and other.get('held') is True or other.get('waiting_for') == ['model']
                        or any(self.jobs[name]['status'] in ACTIVE for name in other.get('depends_on', ()) if name in self.jobs))
        return not several and self.runner_busy() or any(
            next_up(other) for other in self.active() if other is not row
            and (other['kind'] in GPU_KINDS or other['kind'] == 'generate' and self.executor_for(other).local_gpu))

    def keep_recipe(self, row):
        """The work a generate job saved says how it was made (recipe.json beside the video, recipe.py). Not part of
        the job's result: a work without a recipe is still a work."""
        def work_of(identity):
            return ((self.jobs.get(identity) or {}).get('result') or {}).get('library_id')

        def text_of(identity):
            return ((self.jobs.get(identity) or {}).get('result') or {}).get('text')
        try:
            from ..recipe import remember
            return remember(self.port.output_root, row, work_of=work_of, text_of=text_of)
        except Exception:  # noqa: BLE001
            return None

    # Privacy: a conversation's finished jobs go with it, and the prompt and pictures of a job whose work was deleted
    # for good go with the work. Running and waiting jobs are never touched.
    PROMPT_FIELDS = ('prompt', 'negative_prompt', 'scene', 'text', 'lines', 'description')
    MEDIA_FIELDS = ('media', 'images', 'people', 'scene_image', 'image', 'source', 'edit', 'mask')

    def _rewrite_batches(self, change):
        """Apply ``change(row) -> row or None`` to the first copy of each job kept in the batch files; a batch left
        empty goes."""
        for path in sorted(self.directory.glob('b*.json')):
            if not re.fullmatch(r'b[0-9a-f]{32}', path.stem):
                continue
            try:
                batch = json.loads(shared_file.read_text(path))
                rows = batch.get('jobs') if isinstance(batch, dict) else None
                if not isinstance(rows, list):
                    continue
                kept = [changed for changed in (change(deepcopy(row)) if isinstance(row, dict) else row for row in rows)
                        if changed is not None]
                if kept == rows:
                    continue
                if not kept:
                    shared_file.remove(path)
                    continue
                temporary = path.with_name(path.name + '.' + uuid.uuid4().hex[:8] + '.tmp')
                try:
                    with temporary.open('x', encoding='utf-8') as stream:
                        json.dump(dict(batch, jobs=kept), stream, allow_nan=False)
                        stream.flush()
                        os.fsync(stream.fileno())
                    shared_file.replace(temporary, path)
                finally:
                    temporary.unlink(missing_ok=True)
            except (OSError, ValueError, TypeError):
                logging.getLogger(__name__).warning('Could not update a batch file for a deletion')

    def purge_records(self, retention=RECORD_RETENTION, most=None):
        """Finished tasks older than the retention are cut down to forget_record's whitelist, `most` of them; running and
        waiting ones, and ones a film still names, are never touched. Returns the ids changed."""
        now = self.clock()
        stale = [identity for identity, row in self.jobs.items()
                 if row['status'] in DONE and not row.get('resume_pending') and not row.get('work_deleted')
                 and type(row.get('finished_at', row.get('updated_at'))) in (int, float)
                 and row.get('finished_at', row.get('updated_at')) <= now - retention]
        self._purge_again = time.monotonic() + FORGET_AGAIN_SECONDS if most is not None and len(stale) > most else None
        return self.forget_rows(stale[:most])

    def forget_rows(self, identities):
        """Cut the given finished tasks down to forget_record's whitelist, in memory, in their files and in their
        batch receipts. Active tasks are skipped."""
        changed = []
        with self.lock:
            for identity in identities:
                row = self.jobs.get(identity)
                if row is None or row['status'] not in DONE or row.get('resume_pending'):
                    continue
                kept = forget_record(row)
                kept.update({key: value for key, value in row.items() if key.startswith('_')})
                row.clear()
                row.update(kept)
                changed.append(identity)
                try:
                    self.save(row)
                except OSError:
                    logging.getLogger(__name__).warning('Could not update a finished task for forgetting')
            if changed:
                wanted = set(changed)
                self._rewrite_batches(lambda row: forget_record(row) if row.get('id') in wanted else row)
                self._drop_record_cache(wanted)
        return changed

    def forget_children_of(self, parent_key, parent_value):
        """After a card is deleted: forget its finished tasks (those whose parent names it)."""
        with self.lock:
            return self.forget_rows([identity for identity, row in self.jobs.items()
                                     if isinstance(row.get('parent'), dict) and row['parent'].get(parent_key) == parent_value])

    def session_folders(self, sid):
        """Folders under input/freevideo/agent that a conversation's own jobs made or named: each job's folder, the
        upload and media-tool folders in its specs and results, and its image-editing sessions."""
        from .sessions import FOLDER_NAMED
        found = set()
        with self.lock:
            for identity, row in self.jobs.items():
                if row.get('session') == sid and row['status'] in DONE and not row.get('resume_pending'):
                    found.add('freevideo/agent/' + identity)
                    found.update(FOLDER_NAMED.findall(json.dumps(row, default=str)))
        return found

    def text_outside_session(self, sid):
        """What every other conversation's jobs, every film and every character card say, to tell whether a folder is
        still named once this conversation is gone."""
        with self.lock:
            rows = [row for row in self.jobs.values() if row.get('session') != sid or row['status'] not in DONE]
            return json.dumps([rows, list(self.productions.records.values()),
                               [record['card'] for record in (*self.cast.records.values(), *self.cast.binned.values())]], default=str)

    def forget_session(self, sid):
        """After its conversation is deleted: remove the finished jobs that ran in it, unless a film still names them.
        Returns their ids."""
        with self.lock:
            films = json.dumps(list(self.productions.records.values()), default=str)
            gone = {identity for identity, row in self.jobs.items()
                    if row.get('session') == sid and row['status'] in DONE and not row.get('resume_pending')
                    and identity not in films}
            for identity in gone:
                self.jobs.pop(identity, None)
                for path in [self.directory / (identity + '.json'), *self.directory.glob(identity + '.*.pending')]:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
            if gone:
                self._rewrite_batches(lambda row: None if row.get('id') in gone else row)
                self._drop_record_cache(gone)
        return sorted(gone)

    def forget_works(self, names):
        """Cut down to the whitelist (forget_record) the finished jobs whose result names a work deleted for good (a run
        id or a picture's file name); the job stays as a record that it ran. Returns the ids changed."""
        names = [name for name in names if isinstance(name, str) and len(name) >= 8]
        if not names:
            return []

        with self.lock:
            hit = [identity for identity, row in self.jobs.items()
                   if row['status'] in DONE and not row.get('work_deleted')
                   and (text := json.dumps(row.get('result'), default=str)) and any(name in text for name in names)]
            return self.forget_rows(hit)

    def save_batch(self, rows):
        self.retry_pending()
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / ('b' + uuid.uuid4().hex + '.json')
        temporary = path.with_suffix('.tmp')
        try:
            with temporary.open('x', encoding='utf-8') as stream:
                stream.write(json.dumps(dict(jobs=rows), allow_nan=False))
                stream.flush()
                os.fsync(stream.fileno())
            shared_file.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def idempotency(self, scope, value, key=None, client=None):
        alias = value.get('ref')
        if key is not None:
            schema.validate(schema.REF, key)
        if alias is not None:
            schema.validate(schema.REF, alias)
        if key is not None and alias is not None and key != alias:
            raise specs.SpecError(schema.diagnostic('/ref', 'equal to Idempotency-Key when both are supplied', alias))
        key = key or alias
        payload = {k: v for k, v in value.items() if k != 'ref'}
        digest = hashlib.sha256(json.dumps(dict(scope=scope, body=payload), sort_keys=True,
                                            separators=(',', ':'), allow_nan=False).encode()).hexdigest()
        if key is None:
            return None, None
        # Keys belong to the client that sent them: separate Agents (or conversations with their own client
        # name) pick the same natural refs, and one must not be refused for another's earlier request.
        for row in self.jobs.values():
            for receipt in row.get('receipts', []):
                if receipt['key'] == key and receipt.get('client') == client:
                    if receipt['digest'] != digest:
                        raise JobError('idempotency_conflict', 'Key already used')
                    return receipt, [self.jobs[i] for i in receipt['jobs'] if i in self.jobs]
        return dict(key=key, digest=digest, scope=scope, **({'client': client} if client else {})), None

    def submit(self, value, *, client=None, takes=1, parent=None, editor=None):
        payload = dict(value, **({'takes': takes} if takes != 1 else {}))
        return self.submit_request(payload, client=client, parent=parent, editor=editor)[0]

    def warm_capabilities(self, inputs):
        """Before Jobs.lock: each row waits here for a size asked for the first time, length.WAIT_SECONDS at most; rows
        made in parts wait length.SPLIT_WAIT_SECONDS in all, since a split planned without the limit has a part too many."""
        from .routes import substitute
        names, source = {}, _Submitting(self.port)
        for raw in inputs:
            item = substitute({k: v for k, v in raw.items() if k not in ('ref', 'takes')}, names)
            if isinstance(raw.get('ref'), str):
                names[raw['ref']] = specs.new_id()  # Stands in for the id this row gets under the lock.
            try:
                specs.normalize(item, port=source)
            except Exception:
                pass  # The locked pass reports it, in batch order.
        return source

    def note_assumed_limits(self, source, rows):
        """Keeps what a diagnostic report needs to tell that these rows were split without the machine's limit."""
        if self.limit_record_root is None or not source.missed:
            return
        try:
            self._note_assumed_limits(source, rows)
        except Exception:
            pass  # The jobs are already accepted; a record never changes that.

    def _note_assumed_limits(self, source, rows):
        unknown = [r['spec'] for r in rows if r['kind'] == 'generate' and r['spec'].get('single_max_frames', 0) is None
                  and limit_decides_parts(r['spec'])]
        if unknown:
            from ..chain_plan import single_seconds
            longest = max(unknown, key=lambda spec: spec['seconds'])
            record_assumed(self.limit_record_root, dict(
                at=round(time.time()), waited_seconds=round(source.waited, 2), timed_out=source.timed_out,
                assumed_single_seconds=single_seconds(None), requested_seconds=longest['seconds'],
                width=longest['width'], height=longest['height'], jobs=len(unknown)))

    def submit_request(self, value, *, client=None, key=None, parent=None, editor=None, priority=None, nodes=False):
        """`nodes`: a batch with plugin nodes in it (plugin_jobs), which only the canvas itself sends."""
        batch = isinstance(value, dict) and 'jobs' in value
        if priority is not None and priority not in PRIORITIES:
            raise JobError('invalid_request', 'priority is one of %s' % ', '.join(PRIORITIES))
        if nodes:
            # Asked again with the same key it is answered from the receipt below, also when a plugin has gone since.
            with self.lock:
                _, replay = self.idempotency('submit', value, key, client)
                if replay is not None:
                    return replay, True
            inputs, awaited = plugin_jobs.prepare(value['jobs'], self.jobs)
            plugin_jobs.validate(value, inputs, awaited)
        else:
            schema.validate(schema.batch_schema.shared(local=True, page=True) if batch else schema.job_schema.shared(local=True, page=True), value)
            schema.preflight_submission(value)
            inputs = value['jobs'] if batch else [value]
            awaited = [{}] * len(inputs)
        if key is not None or value.get('ref') is not None:
            with self.lock:
                _, replay = self.idempotency('submit', value, key, client)
                if replay is not None:
                    return replay, True
        source = self.warm_capabilities([raw for raw in inputs if raw.get('kind') != plugin_jobs.KIND])
        # A video that waits is made with the acceleration chosen now, not with one chosen before its turn comes.
        from .. import accel_use, comfy_bridge, levels, video_request
        videos = [raw for raw in inputs if raw.get('kind', 'generate') == 'generate']
        acceleration = accel_use.kept(comfy_bridge.installation_root) if videos else None
        if videos:
            levels.ready(comfy_bridge.installation_root, any(raw.get('level') for raw in videos))
        with self.lock:
            # Another submit may have committed the same key while its tables warmed.
            receipt, replay = self.idempotency('submit', value, key, client)
            if replay is not None:
                return replay, True
            names, rows, problems = {}, [], []
            for i, raw in enumerate(inputs):
                prefix = '/jobs/%d' % i if batch else ''
                ref = raw.get('ref') if batch else None
                if ref in names:
                    problems.append(schema.diagnostic(prefix + '/ref', 'a unique batch name', ref))
                item = {k: v for k, v in raw.items() if k not in ('ref', 'takes')}
                # Batch refs refer only to preceding rows; self/forward/cyclic
                # references are rejected before any receipt is written.
                from .routes import substitute
                item = substitute(item, names)
                model_note = None
                if editor is None:          # a project's own blocks are H3's
                    item, model_note = video_request.with_chosen(item, comfy_bridge.installation_root())
                try:
                    normalized = plugin_jobs.normalize(item) if item.get('kind') == plugin_jobs.KIND else specs.normalize(item, port=_Warmed(self.port))
                    if model_note:
                        normalized['model_note'] = model_note
                    if awaited[i]:
                        plugin_jobs.awaiting(normalized, substitute(awaited[i], names))
                    if item.get('kind') != plugin_jobs.KIND:
                        specs.files_here(item, normalized, _Warmed(self.port))
                    self.resolve_image_cast(normalized)
                except specs.SpecError as error:
                    problems.extend(schema.prefix_diagnostic(e, prefix) for e in error.errors)
                    continue
                self.name_pictures(normalized, rows)
                known = set(self.jobs) | {r['id'] for r in rows}
                for dependency in normalized['depends_on']:
                    if dependency not in known:
                        problems.append(schema.diagnostic(prefix + '/after', 'existing jobs or earlier batch refs', dependency))
                problems.extend(original_audio_problems(normalized, self.port.input_root, prefix, editor=editor))
                problems.extend(continuation_problems(normalized, prefix, editor=editor))
                problems.extend(parts_problems(normalized, self.chain_runner(), prefix, editor=editor,
                                               work=self.continued_work(normalized),
                                               planned=self.planned_parts(normalized, rows)))
                problems.extend(cut_problems(normalized, normalized.get('seconds'), prefix, editor=editor))
                problems.extend(middle_problems(normalized, prefix))
                problems.extend(part_prompt_problems(normalized, prefix))
                try:
                    self.port.check(plugin_jobs.checkable(normalized))
                except specs.SpecError as error:
                    problems.extend(schema.prefix_diagnostic(e, prefix) for e in error.errors)
                if normalized.get('fast_mode') and not fast_files_ready():
                    # The page offers the download when Fast is chosen; here the level would only fail when it starts.
                    raise JobError('fast_not_ready', 'The Fast level files are not downloaded on this machine')
                takes = raw.get('takes', 1)
                for take in range(takes):
                    spec = deepcopy(normalized)
                    if take:
                        spec['seed'] = (secrets.randbelow(specs.MAX_SEED + 1) if spec['seed_random'] else
                                        (spec['seed'] + take) % (specs.MAX_SEED + 1))
                    stamp = self.clock()
                    row = dict(id=specs.new_id(), kind=spec['kind'], status='waiting', spec=spec, client=client,
                               take=take + 1 if takes > 1 else None, created_at=stamp, updated_at=stamp,
                               started_at=None, finished_at=None, depends_on=spec['depends_on'],
                               request_id=errors.request_id())
                    rows.append(row)
                    if spec['kind'] == 'generate' and not getattr(self.executor, 'comfy_rows', False):
                        # Rows that name no executor are ComfyUI's (switch_local): others name theirs.
                        row['executor'] = self.executor.name
                    if spec['kind'] == 'generate' and acceleration is not None and not spec.get('video_model'):
                        row['acceleration'] = deepcopy(acceleration)
                        if acceleration == {} and not any(spec.get(key) for key in ('acceleration_not_used', 'level', 'refine_from', 'upscale_to')):
                            lost = accel_use.left_out(comfy_bridge.installation_root, spec)
                            if lost:
                                spec['acceleration_not_used'] = lost
                    if spec.get('level') and spec.get('model_set'):
                        try:
                            row['acceleration'] = levels.kept(comfy_bridge.installation_root, spec['model_set']) or row.get('acceleration')
                        except (OSError, ValueError):
                            pass
                    if errors.SESSION.get():
                        row['session'] = errors.SESSION.get()
                        if self.for_device(row['session']):
                            row['for_device'] = True
                    elif canvas_origin.DEVICE.get():
                        row['from_device'] = True
                    if priority is not None:
                        row['priority'] = priority
                    if parent is not None:
                        row['parent'] = deepcopy(parent)
                    if editor is not None:
                        # A project generation (projects.Projects.generate): its own blocks, filled into the project.
                        row['editor'] = deepcopy(editor)
                    if editor_live.TURN.get() and (editor is not None or spec.get('editor_project')):
                        # The sentence it was asked for in: what it makes is put into the edit as part of that.
                        row['turn'] = editor_live.TURN.get()
                    if ref and take == 0:
                        names[ref] = row['id']
            if len(rows) > schema.MAX_BATCH:
                problems.append(schema.diagnostic('/jobs', 'at most %d jobs after expanding takes' % schema.MAX_BATCH,
                                                  len(rows)))
            if any(problem.get('reason') == specs.LEVEL_NOT_HERE for problem in problems):
                raise JobError(specs.LEVEL_NOT_HERE, 'The chosen acceleration cannot be used now')
            if problems:
                raise specs.SpecError(problems)
            chains = [r for r in rows if r['kind'] == 'generate' and not specs.one_run(r['spec'])]
            if chains:
                self.require_runner()
                for row in chains:
                    if row.get('editor'):
                        if any(block['after'] for block in row['editor']['blocks']) and not self.continuation_ready():
                            raise continuation_unavailable()
                        continue
                    self.require_continuation(row['spec'])
                    if row['spec'].get('continue_from') and not self.continuation_ready():
                        raise continuation_unavailable()
            if receipt:
                receipt['jobs'] = [r['id'] for r in rows]
                rows[0]['receipts'] = [receipt]
            if self.session_open is not None and rows and rows[0].get('session'):
                self.session_open(rows[0]['session'])  # Deleting a conversation checks for work under this same lock.
            self.save_batch(rows)
            self.jobs.update({r['id']: r for r in rows})
            self.changed()
        self.note_assumed_limits(source, rows)
        return rows, False

    def adopt(self, prompt_id, node, spec, *, client):
        """Record a generation that ComfyUI is already running (a run started from the canvas) as a job.

        Nothing is dispatched: the existing generation poll follows the prompt to its end, so the run is listed,
        kept on disk, cancelled by its own id and survives a restart as a record. A prompt that is already one
        of these jobs returns that job. spec is for reading only and never submitted."""
        with self.lock:
            for row in self.jobs.values():
                if (row.get('comfy') or {}).get('prompt_id') == prompt_id:
                    return row
            stamp = self.clock()
            row = dict(id=specs.new_id(), kind='generate', status='running', spec=dict(spec, depends_on=[]),
                       client=client, take=None, created_at=stamp, updated_at=stamp, started_at=stamp,
                       queued_at=stamp, finished_at=None, depends_on=[], request_id=errors.request_id(),
                       comfy=dict(prompt_id=prompt_id, node=node), adopted=True)
            self.save_batch([row])
            self.jobs[row['id']] = row
            return row

    def words_changed(self, chain_id):
        """The words of a part of the video `chain_id` were changed: by another device, its row says so from now on."""
        if not canvas_origin.DEVICE.get():
            return
        with self.lock:
            row = next((row for row in self.jobs.values() if row.get('chain_id') == chain_id), None)
            if row is not None and not row.get('from_device'):
                row['from_device'] = True
                self.save(row)

    def adopt_chain(self, chain_id, spec, goes_on=True):
        """Record a video a page makes in parts (the chain routes) as a job, one row for one chain.

        Nothing is dispatched: the chain runner already has it, and the chain poll follows it to its end. A chain
        that has its row returns that row, taken up again if the page continued a stopped video (`goes_on`: the chain is
        not at its end; a request sent twice also comes here). spec is for
        reading only and never submitted."""
        with self.lock:
            row = next((r for r in self.jobs.values() if r.get('chain_id') == chain_id), None)
            if row is None:
                stamp = self.clock()
                row = dict(id=specs.new_id(), kind='generate', status='queued', spec=dict(spec, depends_on=[]),
                           client='task:page', take=None, created_at=stamp, updated_at=stamp, started_at=None,
                           queued_at=stamp, finished_at=None, depends_on=[], request_id=errors.request_id(),
                           chain_id=chain_id, chain_submission='linked', page_chain=True,
                           **(dict(from_device=True) if canvas_origin.DEVICE.get() else {}))
                self.save_batch([row])
                self.jobs[row['id']] = row
                self.changed(row)
            elif goes_on and row.get('page_chain') and row['status'] in DONE:
                self.take_up(row)
            return row

    def take_up(self, row):
        """A page's stopped video is going on: its row is unfinished again."""
        for key in ('error', 'result', '_cancel', 'cancelled_by', 'cancel_requested', 'cancelled_in_jobs'):
            row.pop(key, None)
        self.touch(row, status='queued', started_at=None, finished_at=None, queued_at=self.clock(),
                   attempt=row.get('attempt', 1) + 1)

    def get(self, identity):
        row = self.jobs.get(identity) if isinstance(identity, str) else None
        if row is None:
            raise KeyError(identity)
        if row.get('chain_id') and row['status'] in ACTIVE:
            with self.lock:
                self.poll_chain(row)
        return row

    def rows(self):
        """Every job, as a copy of the list: readers run on worker threads while another may add a batch."""
        return list(self.jobs.values())

    def list(self, *, status=None, project=None, kind=None, limit=50):
        rows = sorted(self.rows(), key=lambda r: r['created_at'], reverse=True)
        rows = [r for r in rows if (not status or r['status'] in status) and (not kind or r['kind'] == kind)
                and (not project or r['spec'].get('project') == project)]
        return rows[:limit]

    def cancel(self, identity, *, by=None):
        row = self.get(identity)
        with self.lock:
            if row['status'] in DONE:
                return row
            if by == 'user':
                # Save before contacting an executor, including jobs still being dispatched.
                self.touch(row, cancelled_by='user')
            if row['kind'] == 'generate' and self.own_run(row):
                return self.cancel_run(row)
            # A canvas run (adopt) has no chain: it is cancelled in ComfyUI below, like a second pass.
            if row['kind'] == 'generate' and not specs.one_run(row['spec']) and not row.get('adopted'):
                row['_cancel'] = True
                row['cancel_requested'] = True
                if row['status'] == 'waiting' or not row.get('chain_id'):
                    row['resume_pending'] = False
                    row['cancelled_in_jobs'] = True
                    self.finish(row, 'cancelled', error=chain_error('cancelled',
                        'Generation was cancelled before it started.',
                        'POST /freevideo/agent/v1/jobs/%s/resume to continue.' % row['id']).view())
                else:
                    row['resume_pending'] = False
                    self.touch(row, status='cancelling')
                    try:
                        self.chain(row['chain_id'])
                        self.require_runner().cancel(row['chain_id'])
                    except (KeyError, JobError):
                        self.missing_chain(row)
                        return row
                    self.poll_chain(row)
                return row
            if row['status'] == 'waiting' or row.get('_dispatching'):
                row['_cancel'] = True
                if row['status'] == 'waiting' and not row.get('_dispatching'):
                    self.finish(row, 'cancelled', error=dict(code='cancelled', message='Cancelled before it started'))
                elif row['kind'] != 'generate':
                    self.touch(row, cancel_requested=True)
                return row
            row['_cancel'] = True
            if row['kind'] != 'generate':
                # Saved before the work is told: a process that stops first must not start it again.
                self.touch(row, cancel_requested=True)
        if row['kind'] == 'generate' and row.get('comfy'):
            state = self.executor.cancel(row['comfy'])
            if state == 'cancelled':
                self.finish(row, 'cancelled', error=dict(code='cancelled', message='Removed from the queue'))
        elif row['kind'] == 'image' and row.get('_image'):
            self.port.image_cancel(row['_image'])
        elif row['kind'] in ('vlm', 'enhance') and row.get('_vlm'):
            self.port.vlm_cancel(row['_vlm'])
        elif row['kind'] == plugin_jobs.KIND:
            plugin_jobs.stop(row)
        return row

    def continuation_ready(self):
        """Whether this backend can make a video longer than one block."""
        runner = self.chain_runner()
        if runner is None:
            return False
        if getattr(runner.host, 'fake', False):
            return True
        from ..comfy_chain import continuation_available
        return continuation_available() and os.environ.get('FREEVIDEO_CHAIN_INDEPENDENT') != '1'

    def require_continuation(self, spec):
        if not single_block(spec) and not self.continuation_ready():
            raise continuation_unavailable()

    def require_runner(self):
        runner = self.chain_runner()
        if runner is None:
            from ..chain_lock import held_reason
            if held_reason():
                raise chain_error('chain_unavailable', held_reason(),
                                  'Close the other FreeVideo, then retry.', retryable=True)
            raise chain_error('chain_unavailable', 'The continuous generation backend is unavailable.',
                              'Start FreeVideo with the continuous generation backend enabled, then retry.',
                              retryable=True)
        return runner

    def chain(self, identity):
        runner = self.require_runner()
        try:
            return runner.get(identity)
        except KeyError:
            return runner.load(identity)

    def seen_chain(self, identity):
        """The chain's view for a read of how far it has come: read now, or, while another thread holds the runner
        (it writes a chain's receipts to disk under that lock), the view last read, or None if there is none. A page
        reading the queue never waits on a receipt being written. Read only: the view is shared with later reads.
        Only a chain still at work is kept; one that has ended is read afresh."""
        runner = self.require_runner()
        if not runner.lock.acquire(blocking=False):
            return self._chains_seen.get(identity)
        try:
            view = self.chain(identity)
            self._chains_seen.pop(identity, None)
            from ..chain_store import ACTIVE as CHAIN_ACTIVE
            if view.get('state') in CHAIN_ACTIVE:
                self._chains_seen[identity] = view
                while len(self._chains_seen) > 64:
                    self._chains_seen.pop(next(iter(self._chains_seen)), None)
        finally:
            runner.lock.release()
        return view

    def missing_chain(self, row):
        row['resume_pending'] = False
        self.finish(row, 'interrupted', error=chain_error('chain_missing',
            'The chain receipt for this job is unavailable.',
            'Restore its chain receipt, then POST /freevideo/agent/v1/jobs/%s/resume.' % row['id'],
            retryable=True).view())

    def log_poll_failure(self, row, error):
        # Exception text/tracebacks can contain prompts and absolute paths.
        logging.getLogger(__name__).warning('Agent job %s could not be polled (%s)', row['id'], type(error).__name__)

    def invalid_output(self, row):
        return chain_error('invalid_output', 'The chain finished but its saved output is invalid or unavailable.',
            'Restore the saved output, then POST /freevideo/agent/v1/jobs/%s/resume.' % row['id'], retryable=True).view()

    def poll_failure(self, row, error):
        self.log_poll_failure(row, error)
        if not row.get('chain_id'):
            # Not a chain fault. One backend hiccup must not end the job; a lasting one must not hold the queue.
            count, last = row.get('_poll_failures', (0, None))
            count = count + 1 if last == self.ticks - 1 else 1
            row['_poll_failures'] = count, self.ticks
            if count >= 5 and row['status'] in ACTIVE:
                self.finish(row, 'failed', error=chain_error('internal_error',
                    'This job stopped after repeated internal errors.',
                    'POST /freevideo/agent/v1/jobs to submit it again.', retryable=True).view())
            return
        try:
            chain = self.chain(row['chain_id'])
            terminal = chain['state'] not in ('queued', 'running', 'cancelling') and chain['output_state'] != 'joining'
        except Exception:
            # A broken view can still have a valid terminal state in the runner.
            try:
                runner = self.require_runner()
                with runner.lock:
                    record = runner.records.get(row.get('chain_id'))
                    terminal = record is not None and record.get('state') not in ('queued', 'running', 'cancelling') \
                        and record.get('output_state') != 'joining'
            except Exception:
                record, terminal = None, False
            if record is None and row['status'] in ACTIVE:
                self.missing_chain(row)
                return
        if terminal:
            row['resume_pending'] = False
            try:
                self.finish(row, 'failed', error=self.invalid_output(row))
            except OSError as failure:
                self.log_poll_failure(row, failure)

    def runner_busy(self):
        """Whether a video in parts is made or will be. One the paused queue holds starts only after a resume, so
        nothing waits for it (tasks/queue_hold.py); one already begun is made to its end."""
        runner = self.chain_runner()
        if runner is None:
            return False
        with runner.lock:
            active = runner.active_ids()
            return any(r['state'] in ('running', 'cancelling') or r['output_state'] == 'joining'
                       or r['state'] == 'queued' and (r['id'] in active or not runner._held(r))
                       for r in runner.records.values())

    def _take_ownership(self):
        with self.lock:
            if not self.owned:
                self.owned = True
                try:
                    self.load()
                finally:
                    self.takeovers += 1
                self.settling = 0.

    def require_owner(self):
        """Raise not_ready (503) with the reason and the next step while another process owns the job store; tries
        to take it over first."""
        if self.owned:
            return
        from .. import chain_lock
        chain_lock.retry()
        if not self.owned:
            raise chain_error('elsewhere', chain_lock.held_reason() or 'Another FreeVideo process runs these tasks.',
                              chain_lock.NEXT, retryable=True)

    def chain_runner(self, *, retry=True):
        """The chain runner of this process's local executor: the engine's own (it runs the parts), else ComfyUI's
        (the port's). One process runs one local way, and switch_local moves the other way's rows to it, so a chain
        row is always read and resumed by the runner of the executor it names. retry=False: only the runner there is
        now, without trying again for chains another process held (that try waits for any other thread's try)."""
        def current():
            runner = getattr(self.local_executor(), 'runner', None)
            return runner if runner is not None else self.port.chain_runner()
        runner = current()
        if runner is None and retry:
            from ..chain_lock import held_reason, retry
            # Another process held the chains when this one started; it may have ended since.
            if held_reason():
                retry()   # another thread may have taken them over meanwhile: read again either way
                runner = current()
        return runner

    def local_executor(self):
        """The executor that runs generations on this computer's GPU in this process, or None."""
        if self.executor.local_gpu:
            return self.executor
        return next((executor for executor in self.executors.values() if executor.local_gpu), None)

    def switch_local(self, row):
        """At a restart: a generation the other local way of running FreeVideo ran (ComfyUI or the engine, the one
        this process does not run) moves to this process's local executor. A chain goes on from its receipts, which
        both share; a run of its own (a second pass) ended with that process and is interrupted, to be made again.
        Rows written before executors were named are ComfyUI's."""
        name = row.get('executor') or 'comfy'
        here = self.local_executor()
        if row['kind'] != 'generate' or name in self.executors or name not in LOCAL_EXECUTORS or here is None:
            return
        row['executor'] = here.name
        handle = self.run_handle(row)
        for key in ('run', 'comfy'):
            row.pop(key, None)
        row['_restored'] = True
        if row['status'] in DONE or row.get('chain_id') or row.get('chain_submission'):
            return   # ended, or a chain: the chain runner picks it up below
        if handle is not None or row['status'] in ('queued', 'running', 'cancelling'):
            self.finish(row, 'interrupted', error=chain_error('interrupted',
                'FreeVideo restarted in another way of running while this was being made; nothing of it was kept.',
                'POST /freevideo/agent/v1/jobs/%s/resume to make it again.' % row['id'], retryable=True).view(),
                save=False)

    def own_run(self, row):
        """Whether a generation is a run its executor keeps by itself (a remote server's run, a second pass outside
        ComfyUI: row 'run'), rather than a chain or a ComfyUI prompt, which the store reads as it always has."""
        executor = self.executor_for(row)
        # ComfyUI keeps its own row shape ('comfy'), whether or not it is the default executor here.
        return not getattr(executor, 'comfy_rows', False) and not (getattr(executor, 'chains', False)
                                                 and not specs.one_run(row['spec']))

    def executor_for(self, row):
        """The executor that runs this row: the one it names, else ComfyUI."""
        name = row.get('executor') or self.executor.name
        if name == self.executor.name:
            return self.executor
        if name in self.executors:
            return self.executors[name]
        # Never hand another executor's run to ComfyUI: an unknown executor's runs wait as unreachable.
        from ..tasks.executor import Unregistered
        return Unregistered(name)

    @staticmethod
    def run_handle(row):
        """A dispatched generation's handle in its executor: the neutral 'run' record of a non-ComfyUI executor,
        or the 'comfy' record ComfyUI rows have always kept (chains keep chain_id and are read by poll_chain)."""
        run = row.get('run')
        if isinstance(run, dict) and isinstance(run.get('run'), dict):
            return run['run']
        return row.get('comfy')

    def cancel_run(self, row):
        """Cancel a generation another executor runs: before it started, here; afterwards, by that executor."""
        row['_cancel'] = True
        handle = self.run_handle(row)
        if row['status'] == 'waiting' and not row.get('_dispatching') or handle is None and not row.get('_dispatching'):
            self.finish(row, 'cancelled', error=dict(code='cancelled', message='Cancelled before it started'))
            return row
        if handle is None:
            return row   # still being started: the start sees _cancel
        self.touch(row, status='cancelling')
        if self.executor_for(row).cancel(handle) == 'cancelled':
            self.finish(row, 'cancelled', error=dict(code='cancelled', message='Removed from the queue'))
            self.release_run(row)
        return row

    def task_handle(self, row):
        """A generation's handle for reading it (progress, preview): its chain, or its run."""
        if row.get('chain_id') and getattr(self.executor_for(row), 'chains', False):
            return dict(chain_id=row['chain_id'])
        return self.run_handle(row)

    def release_run(self, row):
        """Give the run back to its executor once its end is on disk, then note it; safe to repeat. The outcome
        is the row's final status, so a release after a restart says the same as the first one."""
        handle = self.run_handle(row)
        if handle is None or row.get('released_at') is not None:
            return
        self.executor_for(row).release(handle, row['status'])
        if 'run' in row:   # ComfyUI rows keep their saved shape: nothing to note for a no-op
            self.touch(row, released_at=self.clock())

    def scheduler(self):
        """The executor that gives each video a graphics card of its own (tasks/engine_pool), or None with one card."""
        executor = self.local_executor()
        return executor if getattr(executor, 'pooled', False) is True else None

    def card_for(self, row):
        """Whether this video would get a graphics card now, beside the videos already handed over. The others stay in
        this queue, where a pause, being set aside and a new place in line still reach them; the executor counts its own
        line, which has the page's videos too."""
        taken = {other.get('chain_id') or (self.run_handle(other) or {}).get('run_id') or other['id']
                 for other in self.active() if other is not row and other['kind'] == 'generate'
                 and (other['status'] in ('queued', 'running', 'cancelling') or other.get('_dispatching'))
                 and self.executor_for(other).local_gpu}
        runner = self.chain_runner(retry=False)
        if runner is not None:
            with runner.lock:   # a video in parts keeps its place between two parts
                taken |= {key for key, record in runner.records.items() if key != row.get('chain_id')
                          and (record['state'] in ('queued', 'running', 'cancelling') or record['output_state'] == 'joining')}
        return self.scheduler().accepting(taken)

    def prompt_progress(self, node, prompt_id):
        return self.executor.progress(dict(prompt_id=prompt_id, node=node))

    def resume(self, identity, *, key=None, value=None, replay_result=False, client=None):
        value = value or {}
        schema.validate(schema.contracts()['POST', '/jobs/{id}/resume']['body'], value)
        with self.lock:
            # Checked before any receipt replay: a film's child is never resumed on its own.
            owner = ((self.jobs.get(identity) or {}).get('parent') or {}).get('production')
            if owner:
                raise ManagedByProduction(owner)
            card = ((self.jobs.get(identity) or {}).get('parent') or {}).get('cast')
            if card:
                raise chain_error('not_resumable', 'Reference pictures are not resumed on their own.', CAST_AGAIN % card)
            receipt, replay = self.idempotency('resume:' + identity, value, key, client)
            if replay is not None:
                return (replay[0], True) if replay_result else replay[0]
            try:
                row = self.jobs[identity]
            except KeyError:
                raise chain_error('not_found', 'No job has this ID.',
                                  'GET /freevideo/agent/v1/jobs to find an existing job ID.') from None
            if row.get('adopted'):
                raise chain_error('not_resumable', 'A run started outside FreeVideo’s page is run again from there.',
                                  'Send the request again.')
            if row.get('page_chain'):
                if row['status'] not in ('failed', 'interrupted', 'cancelled'):
                    raise chain_error('not_resumable', 'Only failed, interrupted or cancelled generation jobs can resume.',
                        'GET /freevideo/agent/v1/jobs/%s; wait for active jobs.' % identity,
                        details=[dict(field='/status', allowed=['failed', 'interrupted', 'cancelled'], got=row['status'])])
                from ..chain_runner import PartGone
                runner = self.require_runner()
                try:
                    runner.resume(row['chain_id'], page=True)
                except KeyError:
                    raise chain_error('chain_missing', 'The saved chain receipt is unavailable.',
                                      'Restore the chain receipt and retry resume, or make the video again.') from None
                except PartGone as error:
                    raise chain_error('source_missing', str(error), 'Restore the missing file, or make the video again.') from None
                except ValueError:
                    raise chain_error('not_resumable', 'This video cannot be continued.',
                                      'Make the video again.') from None
                if receipt:
                    row.setdefault('receipts', []).append(dict(receipt, jobs=[identity]))
                self.take_up(row)
                return (row, False) if replay_result else row
            executor = self.executor_for(row)
            if row['kind'] == 'generate' and self.own_run(row):
                # Another executor continues its own run (a remote server picks up where it was), or cannot.
                resume, handle = getattr(executor, 'resume', None), self.run_handle(row)
                if row['status'] in ('failed', 'interrupted', 'cancelled') and executor.local_gpu and not callable(resume):
                    # A run of this computer's engine is made again from its request (a second pass from its preview).
                    for key in ('run', 'released_at', '_cancel', 'cancelled_by', 'cancel_requested'):
                        row.pop(key, None)
                    self.touch(row, status='waiting', finished_at=None, error=None, attempt=row.get('attempt', 1) + 1)
                    return (row, False) if replay_result else row
                if row['status'] not in ('failed', 'interrupted', 'cancelled') or not callable(resume) or handle is None:
                    raise chain_error('not_resumable', 'This generation cannot be continued where it runs.',
                                      'POST /freevideo/agent/v1/jobs for a new generation.')
                row['run'] = dict(row['run'], run=resume(handle))
                row.pop('released_at', None)
                # A run cancelled and then resumed is not cancelled any more: its end is read afresh.
                for key in ('_cancel', 'cancelled_by', 'cancel_requested'):
                    row.pop(key, None)
                self.touch(row, status='queued', finished_at=None, error=None)
                return (row, False) if replay_result else row
            if (row['kind'] != 'generate' or specs.one_run(row['spec'])
                    or row['status'] not in ('failed', 'interrupted', 'cancelled')):
                raise chain_error('not_resumable', 'Only failed, interrupted or cancelled generation jobs can resume.',
                    'GET /freevideo/agent/v1/jobs/%s; wait for active jobs, or POST /jobs for a new generation.' % identity,
                    details=[dict(field='/status', allowed=['failed', 'interrupted', 'cancelled'], got=row['status'])])
            runner = self.require_runner()
            if row.get('chain_id'):
                try:
                    chain = self.chain(row['chain_id'])
                except KeyError:
                    raise chain_error('chain_missing', 'The saved chain receipt is unavailable.',
                                      'Restore the chain receipt and retry resume, or submit a new job.') from None
                for block in chain['blocks']:
                    if block['state'] == 'done':
                        try:
                            self.saved_video(block['output'])
                        except (JobError, OSError, ValueError, TypeError):
                            raise chain_error('source_missing', 'A completed block is no longer in the library.',
                                              'Restore the completed block before resuming, or submit a new job.') from None
                if (chain['state'] == 'done' and chain['output_state'] == 'done'
                        and (row.get('error') or {}).get('code') == 'invalid_output'):
                    # Retry validation of repaired artifacts without replaying completed work.
                    candidate = deepcopy(row)
                    self.poll_chain(candidate)
                    if receipt:
                        candidate.setdefault('receipts', []).append(dict(receipt, jobs=[identity]))
                    self.save(candidate)
                    replace(row, candidate)
                    return (row, False) if replay_result else row
            original = row
            row = deepcopy(row)
            if receipt:
                row.setdefault('receipts', []).append(dict(receipt, jobs=[identity]))
            row.pop('error', None)
            row.pop('_cancel', None)
            row.pop('cancelled_by', None)
            self.touch(row, status='waiting', resume_pending=bool(row.get('chain_id')), cancel_requested=False,
                       cancelled_in_jobs=False,
                       chain_submission='linked' if row.get('chain_id') else None,
                       finished_at=None, attempt=row.get('attempt', 1) + 1)
            replace(original, row)
            return (original, False) if replay_result else original

    def again(self, row):
        """How a conversation card offers a finished job again, or None for one that runs or succeeded.

        'continue' resumes a video and keeps its finished parts, 'retry' runs the same request from its start,
        and 'resend' leaves it to the agent: the page says the user's words again. A video the user stopped only
        goes on from its finished parts: nothing starts it over."""
        if row['status'] not in ('failed', 'interrupted', 'cancelled'):
            return None
        stopped = row['kind'] in ('generate', 'assemble') and bool(user_stop_notice(row))
        parent = row.get('parent') or {}
        if parent.get('production') or parent.get('cast'):
            return None if stopped else 'resend'
        if row['kind'] == 'image':
            return 'retry'
        if row['kind'] != 'generate' or specs.one_run(row['spec']):
            return None if stopped else 'resend'
        try:
            blocks = self.chain(row['chain_id'])['blocks'] if row.get('chain_id') else ()
        except (KeyError, JobError, OSError, ValueError):
            blocks = ()
        if any(block.get('state') == 'done' for block in blocks):
            return 'continue'
        return None if stopped else 'retry'

    def run_again(self, identity):
        """The user's Retry on a conversation card: the same job again, in the same card."""
        row = self.get(identity)
        way = self.again(row)
        if way in ('continue', 'retry') and row['kind'] == 'generate':
            return self.resume(identity)
        if way != 'retry':
            raise chain_error('not_resumable', 'Only failed, interrupted or cancelled videos and pictures run again.',
                              'Say it to the agent again.')
        with self.lock:
            if row['status'] not in ('failed', 'interrupted', 'cancelled'):
                raise chain_error('not_resumable', 'This picture is already running.', 'Wait for it to finish.')
            # A picture has nothing finished to keep: its request, seed included, starts over.
            dropped = ('error', 'result', '_cancel', 'cancelled_by', 'cancel_requested', '_image', '_phase', 'waiting_for', 'waiting_sound',
                       'restarts', 'restarted')
            candidate = deepcopy({k: v for k, v in row.items() if k not in dropped})
            candidate.update(status='waiting', started_at=None, finished_at=None, updated_at=self.clock(),
                             attempt=row.get('attempt', 1) + 1)
            self.save(candidate)
            replace(row, candidate)
            return row

    def queue_view(self, *, wait=True):
        """Describe ownership/order without exposing studio workflows or prompts.

        With wait=False the answer is None at once while another thread holds the chain runner (starting a chain
        writes its receipts to disk under that lock), instead of waiting for it; nor does it wait to take over chains
        another process held.
        """
        runner = self.chain_runner(retry=wait)
        entries, chains, prompts = [], [], {}
        if runner is not None:
            if not runner.lock.acquire(blocking=wait):
                return None
            try:
                order = runner.active_ids() + runner.queue
                order += [r['id'] for r in runner.records.values() if r['id'] not in order]
                records = [runner.records[identity] for identity in dict.fromkeys(order)]
                for record in records:
                    if record['state'] not in ('queued', 'running', 'cancelling'):
                        continue
                    client = record.get('client_id') or ''
                    entry = dict(owner='agent' if client.startswith('agent:') else 'ui',
                        state=record['state'], **({'job_id': client[6:]} if client.startswith('agent:') else {}))
                    chains.append((record['id'], entry))
                    for block in record['blocks']:
                        if block['prompt_id'] and block['state'] in ('queued', 'running'):
                            prompts[block['prompt_id']] = (record['id'], entry)
            finally:
                runner.lock.release()
        for row in self.active():
            if row.get('comfy'):
                prompts[row['comfy']['prompt_id']] = (row['id'], dict(owner='agent', job_id=row['id'], state=row['status']))
        running, pending = self.executor.snapshot()
        seen = set()
        for rows, state in ((running, 'running'), (pending, 'queued')):
            for prompt in rows:
                if prompt in prompts:
                    identity, entry = prompts[prompt]
                    if identity not in seen:
                        entries.append(dict(entry, state=state))
                        seen.add(identity)
                else:
                    entries.append(dict(owner='ui', state=state))
        # A joining chain still holds the generation turn without a ComfyUI prompt.
        entries = [entry for identity, entry in chains if identity not in seen] + entries
        known = {e.get('job_id') for e in entries}
        listed = {identity for identity, _ in chains}
        known |= {r['id'] for r in self.active() if r.get('page_chain') and r.get('chain_id') in listed}
        entries += [dict(owner='agent', job_id=r['id'], state=r['status'])
                    for r in sorted(self.active(), key=turn_key)
                    if r['kind'] in GPU_KINDS + ('generate',) and r['id'] not in known]
        ahead = {e['job_id']: dict(count=i, agent=sum(x['owner'] == 'agent' for x in entries[:i]),
                                 ui=sum(x['owner'] == 'ui' for x in entries[:i]))
                 for i, e in enumerate(entries) if e.get('job_id')}
        return dict(entries=entries, ahead=ahead)

    def queue_note(self, row):
        """Where a waiting generation stands behind the work holding the GPU, and what a client does meanwhile."""
        # The note only tells a client where it stands, so a status read never waits for it: while another job holds the
        # chain runner to write its receipts, this read goes without the note and the next read carries it.
        try:
            queue = self.queue_view(wait=False)
            if queue is None:
                return {}
            ahead = queue['ahead'].get(row['id'])
            if not ahead or not ahead['count']:
                return {}
            scheduler = self.scheduler()
            free, known = [0.] * max(1, scheduler.cards_on() if scheduler is not None else 1), True   # when each card is free
            for entry in queue['entries'][:ahead['count']]:
                other = self.jobs.get(entry.get('job_id'))
                remaining = (self.progress(other) if other else {}).get('remaining_seconds')
                if remaining is None:
                    known = False
                    break
                free[free.index(min(free))] += remaining
            seconds = min(free)
        except Exception:
            return {}
        value = dict(ahead=ahead['count'])
        if known:
            value['estimated_wait_seconds'] = int(seconds)
        return dict(queue=value, notice='%d job%s ahead on the GPU, which runs one generation at a time%s%s. This job starts by itself; '
                    'it is not stuck and does not need a new submit. Keep calling freevideo_wait with this ID until it ends, '
                    'even if that takes many minutes, and leave the other jobs alone.' % (
                        ahead['count'], '' if ahead['count'] == 1 else 's', ' on each graphics card' if len(free) > 1 else '',
                        ', about %d s of work before it' % int(seconds) if known else ''))

    # Views ---------------------------------------------------------------------------------------------
    def view(self, row, *, detail=True):
        if row.get('chain_id') and row['status'] in ACTIVE:
            self.poll_chain(row)
        progress = self.progress(row) if row['status'] in ('queued', 'running', 'cancelling') else None
        spec = row['spec']
        result = dict(id=row['id'], kind=row['kind'], status=row['status'], label=spec.get('label'),
                      project=spec.get('project'), take=row.get('take'), client=row.get('client'),
                      created_at=iso(row['created_at']), started_at=iso(row.get('started_at')),
                      finished_at=iso(row.get('finished_at')), depends_on=row.get('depends_on', []))
        result['poll_after_ms'] = 500 if row['status'] in ACTIVE else None
        if row.get('from_device'):      # its words were written at the page of another device
            result['from'] = 'device'
        if row.get('parent'):
            result['parent'] = deepcopy(row['parent'])
        if row.get('chain_id'):
            result['chain_id'] = row['chain_id']
        if row['kind'] == 'generate':
            result.update(cancel_requested=row.get('cancel_requested', False), attempt=row.get('attempt', 1))
            note = spec.get('sampling_note')
            if (note is None and row['status'] not in DONE and spec.get('two_pass') and not spec.get('preview')
                    and not specs.one_run(spec) and not spec.get('model_set')):
                # A job stored before the one-pass rule and not yet run: the engine applies it when it runs.
                # A finished one keeps what it did, which a stored request cannot tell.
                from ..two_pass import one_pass_note
                note = one_pass_note(spec.get('base_steps', 8))
            if spec.get('model_note'):
                note = spec['model_note'] + (' ' + note if note else '')
            if note:
                result['notice'] = note
            if spec.get('acceleration_not_used'):
                result['acceleration_not_used'] = deepcopy(spec['acceleration_not_used'])
        if row.get('prompt_fallback'):
            result['prompt_fallback'] = True
            result['prompt_fallback_code'] = row.get('prompt_fallback_code') or 'rewrite_failed'
            said = 'The prompt rewrite did not finish, so the %s was made from the original prompt.' % (
                'picture' if row['kind'] == 'image' else 'video')
            result['notice'] = said + (' ' + result['notice'] if result.get('notice') else '')
        if row['status'] == 'waiting':
            pending = [d for d in row.get('depends_on', ()) if self.jobs.get(d, {}).get('status') not in DONE]
            result['waiting_for'] = pending or self.held_back_by(row) or self.behind_sound(row) or (['gpu'] if row['kind'] in GPU_KINDS + ('generate',) or plugin_jobs.on_card(row) else [])
            holder = plugin_jobs.holding(row) if result['waiting_for'] == ['gpu'] else None
            if holder:
                result['waiting_on_plugin'] = holder
            if result['waiting_for'] == ['model'] and not pending:
                ask = getattr(self.port, 'video_model_wait', None)
                result['waiting'] = ask() if ask is not None else None
                if (result['waiting'] or {}).get('kind') == 'setup':
                    said = 'This video is queued. The installation is not finished yet; the video starts by itself once it is.'
                    result['notice'] = said + (' ' + result['notice'] if result.get('notice') else '')
            if row['kind'] == 'image' and not pending and row.get('waiting_for'):
                # Only once it was really held back; a picture just submitted has not been looked at yet.
                result['notice'] = IMAGE_WAIT_NOTICES[self.held_back_by(row)[0]]
            elif detail and row['kind'] == 'generate' and not pending:
                result.update(self.queue_note(row))
        if row['status'] in ('queued', 'running', 'cancelling'):
            result['progress'] = progress
            if row.get('chain_id'):
                result['last_heartbeat_at'] = result['progress'].pop('last_heartbeat_at', None)
        elif row['status'] == 'succeeded' and row['kind'] in ('generate', 'image'):
            # A finished job reads as whole, so a client following the fraction sees it reach the end.
            result['progress'] = dict(phase='complete', fraction=1.)
        if row.get('result') is not None:
            result['result'] = result_view(row['result']) if row['kind'] == 'generate' else assets.public(row['result'])
        if row.get('error') is not None:
            result['error'] = row['error'] if row['error'].get('request_id') else errors.build(
                row['error'].get('code'), details=row['error'].get('details'), request=row.get('request_id'),
                kind=row['kind'], stage='terminal', resumable=not specs.one_run(row['spec']))
            if row['kind'] == 'image':
                result['error'] = errors.build(result['error']['code'], kind='image', stage='terminal',
                    details=result['error'].get('details'), request=row.get('request_id'),
                    action_required=result['error']['code'] != 'cancelled', report_id=row['error'].get('report_id'),
                    memory=row['error'].get('memory'), image_stage=row['error'].get('stage'),
                    other_usage=row['error'].get('other_usage'))
            else:
                result['error'] = dict(result['error'], **errors.reasons(row['error'], kind=row['kind']))
                report_id = row['error'].get('report_id')
                if isinstance(report_id, str) and re.fullmatch(r'[a-f0-9]{32}', report_id):
                    result['error']['report_id'] = report_id
            if result['error'].get('next'):
                result['error'] = dict(result['error'], next=errors.recovery(result['error']['code'], kind=row['kind'],
                    stage='terminal', resumable=not specs.one_run(row['spec'])).replace('{id}', row['id']))
        notice = user_stop_notice(row)
        result.update(notice)
        restarted = restart.view(row)
        if restarted is not None:
            result['restarted'] = restarted
        if notice and result.get('error'):
            result['error'] = dict(result['error'], next=USER_STOP_NEXT)
        if detail:
            result['spec'] = {k: v for k, v in spec.items() if k not in ('depends_on',)}
            if spec.get('skills'):      # up to 64 KB each: what they are called is enough here
                result['spec']['skills'] = [dict(name=one['name'], bytes=len(one['text'].encode('utf-8'))) for one in spec['skills']]
            if row.get('comfy'):
                result['comfy'] = row['comfy']
        return result

    def progress(self, row):
        if row.get('chain_id'):
            try:
                chain = self.seen_chain(row['chain_id'])
            except Exception as error:
                if not isinstance(error, (KeyError, JobError)):
                    self.log_poll_failure(row, error)
                if row['status'] in ACTIVE:
                    self.missing_chain(row)
                return dict(phase='interrupted', last_heartbeat_at=None)
            if chain is None:
                # The runner is writing a receipt and this chain was not read before: its state, without a wait.
                return dict(phase=row['status'], last_heartbeat_at=None)
            try:
                message = chain.get('progress') or {}
                current = next((b for b in chain['blocks'] if b['id'] == chain.get('current')), None)
                value = dict(phase='joining' if chain['output_state'] == 'joining' else
                             message.get('timing_phase') or message.get('phase') or chain['state'],
                             block=dict(index=current['index'] + 1 if current else min(chain['done'] + 1, chain['count']),
                                        total=chain['count'], done=chain['done']),
                             last_heartbeat_at=iso(chain.get('last_heartbeat_at')))
                # How far the part being made has come, decoding and saving included (the step count stops at the
                # last step), and each part's frames: the overall fraction weighs the parts by them.
                if chain['count'] > 1:
                    if current and isinstance(current.get('fraction'), (int, float)):
                        value['block']['fraction'] = min(1., max(0., float(current['fraction'])))
                    frames = [(b.get('inputs') or {}).get('frames') for b in chain['blocks']]
                    if len(frames) == chain['count'] and all(type(f) is int and f > 0 for f in frames):
                        value['block']['frames'] = frames
                if value['phase'] == 'sampling' and message.get('done') is not None:
                    value['step'] = dict(done=message['done'], total=message.get('total'), **({'unit': message['unit']} if message.get('unit') else {}))
                for key in ('label', 'detail', 'fraction', 'elapsed_seconds', 'remaining_seconds', *TOLD):
                    if message.get(key) is not None and (key != 'remaining_seconds' or message[key] > 0):
                        value[key] = message[key]
                return value
            except Exception as error:
                self.poll_failure(row, error)
                return dict(phase=row['status'], last_heartbeat_at=None)
        if row['kind'] == 'generate' and self.run_handle(row) is not None:
            executor, handle = self.executor_for(row), self.run_handle(row)
            position = executor.position(handle)
            if position:
                return dict(phase='queued', label='Waiting in the queue' if getattr(executor, 'comfy_rows', False)
                            else 'Waiting in the queue' if executor.local_gpu
                            else 'Waiting in the server queue', queue_position=position)
            message = executor.progress(handle)
            if not message:
                return dict(phase='starting', label='Starting')
            overall = message.get('overall') or {}
            value = dict(phase=message.get('timing_phase') or message.get('phase') or 'running',
                         label=message.get('label'), detail=message.get('detail'))
            if value['phase'] == 'sampling' and message.get('done') is not None:
                value['step'] = dict(done=message['done'], total=message.get('total'), **({'unit': message['unit']} if message.get('unit') else {}))
            for key in ('fraction', 'elapsed_seconds', 'remaining_seconds', 'estimated', *TOLD):
                if overall.get(key) is not None:
                    value[key] = overall[key]
            # route_note: why an upscale used the quick route, a code the page puts into words.
            for key in ('retry', 'warning', 'route_note'):
                if message.get(key):
                    value[key] = message[key]
            return {k: v for k, v in value.items() if v is not None}
        if row['kind'] == plugin_jobs.KIND:
            return plugin_jobs.progress(row)
        return dict(phase=row.get('_phase') or ('running' if row['status'] == 'running' else 'queued'),
                    **({'detail': row['_detail']} if row.get('_detail') else {}), **({'card_wait': {}} if row.get('_card_wait') else {}))

    def estimate(self, row):
        """The engine's own timing of the current phase, for a page that moves its bar between two messages
        the way the creation panel does. Only keys the engine sent."""
        if row['status'] not in ('queued', 'running', 'cancelling'):
            return None
        try:
            if row.get('chain_id'):
                # A video in several parts has one bar over all of them; the engine times each part by itself.
                chain = self.chain(row['chain_id'])
                current = next((b for b in chain['blocks'] if b['id'] == chain.get('current')), {})
                message = self.prompt_progress(chain['node'], current.get('prompt_id')) or {} if chain['count'] == 1 and chain.get('node') else {}
            elif row['kind'] == 'generate' and row.get('comfy'):
                message = self.prompt_progress(row['comfy']['node'], row['comfy']['prompt_id']) or {}
            else:
                return None
        except Exception:
            return None
        value = {key: message[key] for key in ('age_seconds', 'phase', 'done', 'total', 'display_fraction',
                                               'step_elapsed_seconds', 'estimated_step_seconds') if message.get(key) is not None}
        overall = message.get('overall') if isinstance(message.get('overall'), dict) else {}
        overall = {key: overall[key] for key in ('fraction', 'estimated', 'status', 'phase_start_fraction', 'phase_weight',
                                                 'phase_seconds', 'phase_elapsed_seconds', 'sampling_time_weighted', 'remaining_source')
                   if overall.get(key) is not None}
        if overall:
            value['overall'] = overall
        return value or None

    # Scheduling ----------------------------------------------------------------------------------------
    def active(self):
        return [r for r in self.rows() if r['status'] in ACTIVE]

    def moving(self):
        """Whether something of this queue runs, or starts by itself: not what the person holds back, nor what waits for a
        model to arrive (its download is work of its own). A job behind another one counts through that one."""
        def waits(row):
            return (self.paused or self.holds and row.get('held') is True or row.get('waiting_for') == ['model']
                    or any(self.jobs[name]['status'] in ACTIVE for name in row.get('depends_on', ()) if name in self.jobs))
        return any(row['status'] != 'waiting' or row.get('_dispatching') or not waits(row) for row in self.active())

    def stop_session(self, session):
        """The user stopped a work session: cancel its agent jobs and pause its films. Returns what was stopped."""
        stopped = dict(jobs=[], dramas=[])
        for row in [r for r in self.active() if r.get('session') == session]:
            try:
                self.cancel(row['id'], by='user')
                stopped['jobs'].append(row['id'])
            except (KeyError, JobError):
                pass
        stopped['dramas'] = self.productions.pause_session(session)
        return stopped

    async def tick(self):
        if not self.owned:
            from .. import chain_lock
            await asyncio.to_thread(chain_lock.retry)
            if not self.owned:
                return   # another process runs these tasks; nothing is dispatched twice
        if time.monotonic() < self.settling:
            return       # what the page had in line comes first, or stands beside it
        rows = []
        def advance():
            self.retry_pending()
            with self.lock:
                if self._purge_again is not None and time.monotonic() >= self._purge_again:
                    self.purge_records(most=FORGET_AT_ONCE)
                if self.stopped:
                    self.take_up_stopped()
                rows.extend(self._tick())
                self.productions.tick()
            return self.cast.pending()
        work = asyncio.create_task(asyncio.to_thread(advance))
        try:
            try:
                pending = await asyncio.shield(work)
            except asyncio.CancelledError:
                # The worker still owns any reservations it made. Let it finish before
                # handing them back to the loop, even if this HTTP caller disconnected.
                await asyncio.gather(work, return_exceptions=True)
                raise
        finally:
            for row in rows:
                asyncio.ensure_future(self.dispatch(row))
        active = bool(self.active())
        if self._was_active and not active:
            await asyncio.to_thread(self.activity.idle)
        self._was_active = active
        # Picking frames for a card's reference pictures decodes video: done off the lock. A card that
        # cannot be landed records it on the card; it never fails the request that ticked.
        if pending:
            await asyncio.to_thread(self.cast.tick)

    def move(self, identity, *, before=None, priority=None, line=None):
        """Change a waiting job's place: just ahead of job `before`, taking its priority, or (before=None) to
        the end of its priority tier, `priority` when given. Saved, so the order survives a restart.

        line(row) names the line a job waits in (default: one line); `before` must be in the same line.
        Only a job not yet handed to the GPU or the CPU moves; anything else raises JobError not_movable."""
        if priority is not None and priority not in PRIORITIES:
            raise JobError('invalid_request', 'priority is one of %s' % ', '.join(PRIORITIES))
        line = line or (lambda row: None)
        with self.lock:
            row = self.get(identity)
            if row['status'] != 'waiting' or row.get('_dispatching'):
                raise JobError('not_movable', 'Only a job still waiting for its turn can move')
            others = sorted((r for r in self.active() if r is not row and line(r) == line(row)), key=turn_key)
            if before is not None:
                target = self.jobs.get(before)
                if target is None or target is row or target not in others:
                    raise JobError('not_found', 'No waiting job in the same line has this ID')
                if target['status'] != 'waiting' or target.get('_dispatching'):
                    raise JobError('not_movable', 'A job can only move ahead of a job that is still waiting')
                if priority is not None and priority != (target.get('priority') or PRIORITIES[0]):
                    # Ahead of a job is in that job's tier; another tier asked at the same time cannot both hold.
                    raise JobError('invalid_request', 'A job moved ahead of another takes its priority; send one or the other')
                for attempt in range(2):
                    index = others.index(target)
                    previous = others[index - 1] if index and turn_key(others[index - 1])[0] == turn_key(target)[0] else None
                    upper = turn_key(target)[1]
                    lower = turn_key(previous)[1] if previous is not None else upper - 1.
                    if upper - lower > 1e-6 * max(1., abs(upper)):
                        break
                    # Moved between the same two so often that halving runs out of precision: number this tier
                    # 0, 1, 2... in its present order, then place the job between its new neighbours.
                    tier = turn_key(target)[0]
                    for place, other in enumerate(r for r in others if turn_key(r)[0] == tier):
                        self.touch(other, order=float(place))
                    others.sort(key=turn_key)
                self.touch(row, priority=target.get('priority') or PRIORITIES[0], order=(lower + upper) / 2.)
            else:
                tier = priority or row.get('priority') or PRIORITIES[0]
                same = [turn_key(r)[1] for r in others if turn_key(r)[0] == PRIORITIES.index(tier)]
                self.touch(row, priority=tier, order=max(same + [turn_key(row)[1]]) + 1.)
            return row

    def hold_gpu(self, row):
        """Register a job's GPU work in the activity register (once), after the steward had its say."""
        kind = GPU_ACTIVITY.get(row['kind'])
        if kind is None or row.get('_activity') is not None:
            return
        executor = self.executor_for(row) if row['kind'] == 'generate' else None
        if executor is not None and not executor.local_gpu:
            return   # a remote server's GPU is not this computer's
        # With a card for each video (the pool) this queue does not know which card it will get: the pool registers
        # the video on its card at dispatch, and this one, waiting, holds no picture or dubbing back on any of them.
        from ..tasks.activity import UNPLACED
        device = UNPLACED if executor is not None and getattr(executor, 'pooled', False) else None
        self.activity.prepare(kind, row['id'])
        with self.lock:
            # A job that ended meanwhile (cancelled while the steward made room) holds nothing.
            if row['status'] not in DONE and row.get('_activity') is None:
                row['_activity'] = self.activity.begin(kind, task=row['id'], owner=self, device=device)

    def holds_card(self, row, holds):
        """A picture that waits for room has let the card go: work that asks the register may begin, and its own readings do not take
        it for work under way. Its service makes the room when it begins again."""
        if not holds:
            self.release_gpu(row)
            return
        with self.lock:
            if row['status'] not in DONE and row.get('_activity') is None:
                row['_activity'] = self.activity.begin('image', task=row['id'], owner=self)

    def release_gpu(self, row):
        with self.lock:
            token = row.pop('_activity', None)
        if token is not None:
            self.activity.end(token)

    def device_held(self, record):
        """Whether this job or film was started for another device that may not use the assistant any more."""
        if record.get('for_device') is not True:
            return False
        if self._devices[0] != self.ticks:      # read once for each round, and only while there is such work
            self._devices = self.ticks, self.device_may_speak()
        return not self._devices[1]

    def _tick(self):
        """Advance every unfinished job once, oldest first; safe to call often.

        The GPU takes turns: local image and VLM jobs start only with no video ahead
        of them or in ComfyUI's queue, and a video never overtakes an earlier GPU job.
        """
        dispatches = []
        generation_ahead, vlm_ahead, cards_taken = False, plugin_jobs.on_card(), False
        # The video under way only waits for what other programs hold of the card: what needs less goes first, another video does not.
        aside = card_wait.aside() and self.scheduler() is None
        # The same of a picture: it has let the card go and begins again by itself. A video behind it keeps its turn.
        picture_waits = False
        self.ticks += 1
        active = sorted(self.active(), key=turn_key)
        making = [row for row in active if row['kind'] == 'generate' and row['status'] in ('running', 'cancelling') and self.executor_for(row).local_gpu]
        if making:
            if self.said_making is None or time.monotonic() - self.said_making >= restart.SAID_SECONDS:
                self.said_making = time.monotonic()
                restart.say_making(self.directory, filter(None, map(self.step_of, making)))
        elif self.said_making is not None:
            self.said_making = None
            restart.made_to_the_end(self.directory)
        for row in active:
            try:
                kind, status = row['kind'], row['status']
                # A generation run by another executor (a remote server) is not on this computer's GPU.
                local = kind != 'generate' or self.executor_for(row).local_gpu
                if status in ('queued', 'running', 'cancelling') or row.get('_dispatching'):
                    if kind == 'generate' and self.own_run(row):
                        if self.run_handle(row) is not None:
                            self.poll_generation(row)
                    elif kind == 'generate' and row.get('chain_id'):
                        self.poll_chain(row)
                    elif kind == 'generate' and self.run_handle(row) is not None:
                        self.poll_generation(row)
                    elif kind == 'image' and row.get('_image'):
                        self.poll_image(row)
                    elif kind in ('vlm', 'enhance') and row.get('_vlm'):
                        self.poll_vlm(row)
                    elif kind == plugin_jobs.KIND and not row.get('_dispatching'):
                        plugin_jobs.poll(self, row)
                    if row['status'] in ACTIVE:
                        generation_ahead |= kind == 'generate' and local and not aside
                        # One at a time: after each the picture reads again what is free, before the next one begins.
                        waits = kind == 'image' and bool(row.get('_card_wait')) and card_wait.aside(kinds=('image',))
                        picture_waits |= waits
                        # Music that is still fetching its model (an hour on a slow line) is not on the GPU yet.
                        vlm_ahead |= kind in GPU_KINDS and not waits and row.get('_phase') != 'downloading' or plugin_jobs.on_card(row)
                    continue
                if self.parent_refused(row):
                    continue
                if self.productions.held_child(row):
                    continue   # its film is about to be paused (productions.tick)
                if self.device_held(row):
                    self.cancel(row['id'], by='user')
                    continue
                if self.ready(row) != 'ready':
                    continue
                if self.stopped and kind == 'generate' and local:
                    continue   # what a restart cut off comes first
                if self.paused or (self.holds and row.get('held') is True):
                    continue   # held back by the person; it takes no turn, so what is behind it goes ahead
                if kind == plugin_jobs.KIND and not plugin_jobs.room():
                    continue   # the plugin queue holds as many as it takes
                if kind == 'generate' and local and self.wait_model(row):
                    continue   # the video model is still arriving: it takes no turn, what is behind it goes ahead
                if kind == 'generate' and not local:
                    pass   # its executor has its own queue: no local GPU turn to wait for
                elif kind == 'generate' and (aside or picture_waits):
                    continue
                elif kind == 'generate':
                    scheduler = self.scheduler()
                    if (scheduler is None and generation_ahead or vlm_ahead
                            or self.activity.busy(*(() if self.vlm_beside() else ('vlm',)), 'image', *OTHER_GPU, exclude_owner=self)):
                        generation_ahead = True
                        continue
                    generation_ahead = True
                    if scheduler is not None:
                        cards_taken = cards_taken or not self.card_for(row)
                        if cards_taken:
                            continue   # nor does one behind it get a card
                    elif not specs.one_run(row['spec']) and (self.runner_busy() or self.activity.busy('video', exclude_owner=self)):
                        continue
                elif kind in GPU_KINDS or plugin_jobs.on_card(row):
                    chain_busy = self.runner_busy()
                    video_busy = not aside and (generation_ahead or chain_busy or self.activity.busy('video', exclude_owner=self))
                    image_busy = self.activity.busy('image', exclude_owner=self)
                    # Music or a split asked for in the editor is no task of this list. It gives way to a video; a picture or
                    # a rewrite that started beside it found the card held and failed.
                    sound = None if video_busy or image_busy else self.sound_beside()
                    busy = (video_busy or vlm_ahead or image_busy or sound is not None
                            or self.activity.busy('vlm', *OTHER_GPU, exclude_owner=self))
                    vlm_ahead = True
                    if busy:
                        if kind == 'image':
                            code = 'busy_video' if video_busy else 'busy'
                            if not self.wait_image(row, code,
                                    waiting_for='video' if video_busy else 'image' if image_busy else sound or 'gpu'):
                                self.finish(row, 'failed', error=dict(code=code))
                        continue
                row['_dispatching'] = True
                dispatches.append(row)
            except Exception as error:
                self.poll_failure(row, error)
                if row['status'] in ACTIVE:
                    generation_ahead |= row['kind'] == 'generate' and self.executor_for(row).local_gpu
                    vlm_ahead |= row['kind'] in GPU_KINDS or plugin_jobs.on_card(row)
        return dispatches

    @staticmethod
    def held_back_by(row):
        """What a stored row waits for; the sound work by its name when that holds the card."""
        named = row.get('waiting_for') == ['gpu'] and row.get('waiting_sound') in SOUND_TASKS
        return [row['waiting_sound']] if named else row.get('waiting_for')

    def behind_sound(self, row):
        """The sound work a waiting rewrite or image analysis waits for, as its row's waiting_for, or None."""
        sound = self.sound_beside() if row['kind'] in ('enhance', 'vlm') and row['status'] == 'waiting' else None
        return None if sound in (None, 'gpu') else [sound]

    def sound_beside(self):
        """The sound work outside this list that has the card, as a waiting picture names it (IMAGE_WAIT_NOTICES), or None."""
        for holder in self.activity.holders():
            if holder['kind'] == 'audio' and holder['owner'] != self:
                return holder['task'] if holder['task'] in SOUND_TASKS else 'gpu'
        return None

    def parent_refused(self, row):
        """Ask the owning executor once whether this job may still run; if not, record it as cancelled."""
        gate = self.parent_allowed
        if gate is None or not row.get('parent'):
            return False
        if gate(row['parent']):
            return False
        self.finish(row, 'cancelled', error=JobError('cancelled', 'Cancelled before it started').view())
        return True

    @staticmethod
    def rewrite_first(row):
        """The rewrite a picture of the canvas waits for and takes its prompt from (canvas_objects.rewrites_first), or
        None. A picture's own prompt is the words it falls back on."""
        spec = row.get('spec') or {}
        origin = (spec.get('metadata') or {}).get('canvas') if row.get('kind') == 'image' else None
        return spec['after'][-1] if isinstance(origin, dict) and origin.get('rewritten') is True and spec.get('after') else None

    def rewritten(self, row, dependency, fallback):
        """The words the enhance job `dependency` wrote, as this job sends them; else `fallback`, the original words,
        and the result says so. An error when there is nothing to fall back on."""
        other = self.get(dependency)
        words = (other.get('result') or {}).get('text') if other['status'] == 'succeeded' else None
        if other['kind'] == 'enhance' and words:
            origin = (row['spec'].get('metadata') or {}).get('canvas')
            return canvas_words.finished(words, origin.get('words') if isinstance(origin, dict) else None, canvas_words.shared_with(row['spec']))
        # Only a rewrite that did not come through falls back; a job that writes no prompt is an error.
        if other['kind'] != 'enhance' or not isinstance(fallback, str):
            raise JobError('dependency_failed', 'Job %s produced no prompt text' % dependency)
        with self.lock:
            row['prompt_fallback'] = True
            # Why, as the code the page puts into words (the rewrite job's own failure code).
            error = other.get('error')
            row['prompt_fallback_code'] = (error.get('code') if isinstance(error, dict) else None) or 'rewrite_failed'
        return fallback

    @staticmethod
    def prompt_fallback(row, dependency):
        """Whether a job's prompt comes from `dependency` with words to fall back on when it fails."""
        prompt = (row.get('spec') or {}).get('prompt')
        return (isinstance(prompt, dict) and prompt.get('from_job') == dependency and isinstance(prompt.get('fallback'), str)
                and row.get('kind') == 'generate') or Jobs.rewrite_first(row) == dependency

    def ready(self, row):
        for dependency in row.get('depends_on', ()):
            other = self.jobs.get(dependency)
            if other is None and dependency in self.unopened:
                return 'dependency'
            status = other['status'] if other else 'failed'
            if status in ACTIVE:
                return 'dependency'
            if (status != 'succeeded' and status in DONE and other is not None and other['kind'] == 'enhance'
                    and self.prompt_fallback(row, dependency)):
                continue  # the rewrite did not finish; the video uses the words it was given to fall back on
            if status != 'succeeded':
                self.finish(row, 'failed', error=dict(code='dependency_failed', job=dependency,
                            message='Job %s did not succeed (%s), so this job cannot run' % (dependency, status)))
                return 'failed'
        return 'ready'

    async def dispatch(self, row):
        def check():
            # A stop saved while it was being started, by this process or one before it.
            if row.get('_cancel') or row['kind'] != 'generate' and row.get('cancel_requested'):
                raise JobError('cancelled', 'Cancelled before it started')
            with self.lock:
                # The scheduler reserved this row earlier (or the process restarted
                # since): ask the owner again immediately before any work starts.
                if self.parent_allowed is not None and row.get('parent') and not self.parent_allowed(row['parent']):
                    raise JobError('cancelled', 'Cancelled before it started')

        def run():
            self.touch(row, status='running', started_at=self.clock())
            with editor_live.delivering(row.get('turn')):
                return work()

        def work():
            if row['kind'] == 'export':
                from .projects import run_export
                result = run_export(self.port, row)
            elif row['kind'] == 'listen':
                from .projects import run_listen
                result = run_listen(self.port, row)
            elif row['kind'] == 'image_edit':
                from .images import run_render
                result = run_render(self, row)
            elif row['kind'] == 'music':
                from .music import run_music
                result = run_music(self, row)
            elif row['kind'] == 'stems':
                from .stems import run_stems
                result = run_stems(self, row)
            elif row['kind'] == 'finish_sound':
                from .sound import run_finish_sound
                result = run_finish_sound(self, row)
            elif row['kind'] == 'voice_lines':
                from .voice import run_voice_lines
                result = run_voice_lines(self, row)
            elif row['kind'] == 'voice':
                from .voice import run_voice_replace
                result = run_voice_replace(self, row)
            else:   # voice_say
                from .voice import run_voice_say
                result = run_voice_say(self, row)
            return result

        failure = None
        succeeded = False
        result = None
        try:
            await asyncio.to_thread(check)
            if plugin_jobs.waits(row['spec']):
                await asyncio.to_thread(plugin_jobs.fill, self, row)
            await asyncio.to_thread(self.hold_gpu, row)   # the steward may take a while to make room
            if row['kind'] == 'generate':
                executor = self.executor_for(row)
                handle = await executor.start(row)
                if handle is not None:
                    # An executor that does not record its own run (a remote server) returns its handle.
                    with self.lock:
                        self.touch(row, status='queued', queued_at=self.clock(),
                                   run=dict(executor=executor.name, run=handle))
                        if row.get('_cancel'):
                            # Cancelled while it was being started: now that it has a handle, cancel it there.
                            self.cancel_run(row)
            elif row['kind'] == 'image':
                await asyncio.to_thread(self.start_image, row)
            elif row['kind'] in ('vlm', 'enhance'):
                await asyncio.to_thread(self.start_vlm, row)
            elif row['kind'] == 'assemble':
                await asyncio.to_thread(self.touch, row, status='running', started_at=self.clock())
                result = await self.assemble_in_turn(row)
                succeeded = True
            elif row['kind'] == plugin_jobs.KIND:
                await asyncio.to_thread(plugin_jobs.start, self, row)
            else:
                result = await asyncio.to_thread(run)
                succeeded = True
        except JobError as error:
            if row['kind'] != 'image' or not self.wait_image(row, error.code):
                view = dict(error.details, code=error.code) if row['kind'] == plugin_jobs.KIND else error.view()
                failure = ('cancelled' if error.code == 'cancelled' else 'failed', view)
        except specs.SpecError as error:
            failure = ('failed', dict(code='invalid_request', message=str(error), details=error.errors))
        except Exception as error:  # noqa: BLE001 - a job must always end with a reason
            # The request_id in the user's message is searched in the log: record the cause under it.
            logging.getLogger(__name__).exception('agent job %s (%s) failed unexpectedly, request %s',
                                                  row.get('id'), row.get('kind'), row.get('request_id'))
            failure = ('failed', self.unexpected(error))
        finally:
            def settle():
                with self.lock:
                    try:
                        if failure is not None:
                            status, reason = failure
                            self.finish(row, status, error=reason)
                        elif succeeded:
                            self.finish(row, 'succeeded', result=result)
                        elif row['status'] == 'waiting' and row.get('_cancel'):
                            # Cancelled while it was starting, and the start put it back to wait (a paused queue).
                            row['cancelled_in_jobs'] = True
                            self.finish(row, 'cancelled', error=chain_error('cancelled',
                                        'Generation was cancelled before it started.',
                                        'POST /freevideo/agent/v1/jobs/%s/resume to continue.' % row['id']).view())
                        elif row['status'] == 'waiting':
                            # Something else took the card first: a job that waits again holds nobody back meanwhile.
                            self.release_gpu(row)
                    finally:
                        row.pop('_dispatching', None)
            await asyncio.to_thread(settle)

    # Inputs --------------------------------------------------------------------------------------------
    def job_video(self, identity):
        other = self.get(identity)
        if other['status'] != 'succeeded' or not (other.get('result') or {}).get('video'):
            raise JobError('no_video', 'Job %s has no finished video' % identity, job=identity)
        return self.port.output_path(other['result']['video']['file'])

    def name_pictures(self, spec, rows=()):
        """A reference to an image job (one of `rows`, or an earlier one) without a frame is one picture, not a video: it says so
        from the start, so that it is counted as one."""
        made = {row['id']: row for row in rows}
        for item in (spec.get('media') or {}).get('references') or []:
            other = made.get(item.get('from_job')) or self.jobs.get(item.get('from_job'))
            if other is not None and other['kind'] == 'image':
                item.setdefault('frame', 'first')

    def take_pictures(self, row):
        """Put the pictures earlier image jobs made in the place of those jobs in a video's request, as the files they are:
        from here on it reads as one made from uploaded pictures, also when it is made again after those jobs are gone."""
        def taken(item):
            other = self.jobs.get(item.get('from_job')) if isinstance(item, dict) else None
            if other is None or other['kind'] != 'image':
                return item
            made = (other.get('result') or {}).get('file') if other['status'] == 'succeeded' else None
            if not made or not self.port.input_path(made).is_file():
                raise JobError('invalid_media', 'The picture job %s made is not there' % other['id'], job=other['id'])
            return dict({k: v for k, v in item.items() if k not in ('from_job', 'frame')}, file=made)
        media = row['spec'].get('media') or {}
        found = {key: [taken(item) for item in value] if isinstance(value, list) else taken(value) for key, value in media.items()}
        if found != media:
            with self.lock:
                spec = row['spec']
                spec['media'] = found
                # Nor does it wait for those jobs any more: tried again once they are cleared, it would wait for ever.
                row['depends_on'] = spec['depends_on'] = specs.dependencies(spec)
            self.touch(row)

    def source_video(self, item):
        if 'from_job' in item:
            return self.job_video(item['from_job'])
        if 'library' in item:
            return self.port.library_video(item['library'])
        if 'output' in item:
            return self.port.output_path(item['output'])
        return self.port.input_path(item['file'])

    def continued_work(self, spec):
        """The saved video a request continues, as the chain backend names it; None while it cannot be told."""
        try:
            return self.port.output_relative(self.source_video(spec['continue_from'])) if spec.get('continue_from') else None
        except Exception:
            return None

    def made_parts(self, spec):
        """How many parts the video a request continues has, made or still to be made; 0 when not known."""
        runner, work = self.chain_runner(), self.continued_work(spec)
        try:
            if not work:
                return self.planned_parts(spec) or 0
            with runner.lock:
                return runner._work_parts(work, ())
        except Exception:
            return 0

    def planned_parts(self, spec, rows=()):
        """How many parts the video the unfinished job a request continues will make has, from that job's own plan; None when not known."""
        from ..chain_plan import plan
        runner, total, seen = self.chain_runner(), 0, set()
        try:
            while True:
                identity = (spec.get('continue_from') or {}).get('from_job')
                source = next((r for r in rows if r['id'] == identity), None) or self.jobs.get(identity)
                if source is None or identity in seen or source['status'] not in ACTIVE:
                    return None
                seen.add(identity)
                spec = source['spec']
                if spec['kind'] != 'generate' or specs.one_run(spec) or source.get('editor') or source.get('page_chain'):
                    return None
                continued = bool(spec.get('continue_from'))
                blocks = plan(spec['seconds'], max_frames=single_frame_limit(spec), continued=continued, **specs.plan_options(spec))['blocks']
                total += len(blocks)
                if not continued:
                    return total
                work = self.continued_work(spec)
                if work is not None:
                    with runner.lock:
                        return total + runner._work_parts(work, ())
                if 'from_job' not in spec['continue_from']:
                    return total + 1  # A source the backend has no record of counts as one part there.
        except (ValueError, KeyError, TypeError, AttributeError):
            return None

    def media_file(self, row, item, name, *, target=None):
        """Resolve one media item to a file relative to ComfyUI input (frames, imports, edits)."""
        folder = 'freevideo/agent/' + row['id']
        if 'frame' in item:
            video = self.source_video(item)
            out = self.port.input_path(folder + '/' + name + '.png', create=True)
            self.port.extract_frame(video, out, item['frame'])
            relative = folder + '/' + name + '.png'
        elif 'from_job' in item or 'library' in item:
            video = self.source_video(item)
            relative = folder + '/' + name + video.suffix
            self.port.import_file(video, self.port.input_path(relative, create=True))
        elif 'path' in item:
            source = Path(item['path']).expanduser()
            if not source.is_absolute() or not source.is_file():
                raise JobError('invalid_media', 'Local file not found: %s' % item['path'])
            relative = folder + '/' + name + source.suffix.lower()
            self.port.import_file(source, self.port.input_path(relative, create=True))
        else:
            relative = item['file']
            if not self.port.input_path(relative).is_file():
                raise JobError('invalid_media', 'Upload the media file first: %s' % relative)
        if item.get('edit') is not None:
            edited = folder + '/' + name + '-edit.png'
            self.port.edit(relative, item['edit'], self.port.input_path(edited, create=True), target=target)
            relative = edited
        return relative

    @staticmethod
    def legacy_one_pass_note(spec):
        """The note for an unfinished two-pass job stored before the one-pass rule, else None."""
        base = spec.get('base_steps', 8)
        if (spec.get('sampling_note') is None and not spec.get('model_set')
                and spec.get('two_pass') is True and not spec.get('preview')
                and not spec.get('refine_from') and type(base) is int and 1 <= base <= 32 and base != 8):
            from ..two_pass import one_pass_note
            return one_pass_note(base)
        return None  # a damaged stored value gets no note; the row is judged where it is used

    async def start_generation(self, row):
        """Prepare and start a generation in the row's executor. ComfyUI records its handle on the row; another
        executor that runs it as one request (submit) gets its handle back to return from its start."""
        executor = self.executor_for(row)
        def prepare():
            spec = row['spec']
            note = self.legacy_one_pass_note(spec)
            if note:
                # A job stored before the one-pass rule starts under it now, on a first start
                # and on a resume alike: keep what it runs as, so the note outlasts the run and
                # a reload (a stored request alone cannot tell, and a finished old job must
                # not gain a note).
                with self.lock:
                    spec['sampling_note'] = note
                self.touch(row)
            if row.get('resume_pending'):
                self.start_chain(row, resume=True)
                return
            self.take_pictures(row)
            node, asked = 'fv' + row['id'][1:], None     # a second pass or an upscale is asked for without words
            if spec.get('refine_from'):
                ref = spec['refine_from']
                if 'file' in ref:
                    from ..frame_upscale import UPLOADED
                    video = ref['file'] + UPLOADED
                else:
                    video = self.port.output_relative(self.job_video(ref['from_job']) if 'from_job' in ref
                                                      else self.port.library_video(ref['library']))
                graph = (executor.upscale(node, video, spec['upscale_to'])
                         if 'upscale_to' in spec else executor.second_pass(node, video))
            else:
                prompt = spec['prompt']
                asked = prompt.get('fallback') if isinstance(prompt, dict) else prompt
                if isinstance(prompt, dict):
                    prompt = self.rewritten(row, prompt['from_job'], prompt.get('fallback'))
                target = (spec['width'], spec['height'])
                media = spec['media']
                if spec.get('continue_from'):
                    # A recording whose file is gone is left out: the voices of the video it continues carry on.
                    media = dict(media, references=[item for item in media.get('references', [])
                                                    if not recording(item) or self.port.input_path(item['file']).is_file()])
                assets = specs.asset_rows(media,
                                          lambda item, name: self.media_file(row, item, name, target=target))
                graph, prompt = executor.request(spec, node, prompt, assets)
                with self.lock:
                    row['inputs'] = dict(media=assets, prompt_chars=len(prompt))
            if row.get('_cancel'):
                raise JobError('cancelled', 'Cancelled before it started')
            extra = {'extra_pnginfo': {'freevideo_agent': dict(job=row['id'], label=spec.get('label'),
                     project=spec.get('project'), client=row.get('client'), api_version=1,
                     # The words before a rewrite or a division: what the video was really made with is shown beside them.
                     **({'asked': asked} if isinstance(asked, str) and asked.strip() else {}),
                     # The caller's own bookkeeping goes with the work (the page keeps its full panel rows there).
                     **({'metadata': spec['metadata']} if spec.get('metadata') is not None else {}))}}
            if spec.get('video_model'):
                return executor.one_run(graph, node), extra, node
            if spec.get('refine_from'):
                return graph, extra, node
            else:
                payload = dict(node=node, prompt=graph, seconds=spec['seconds'], **specs.plan_options(spec),
                               max_frames=single_frame_limit(spec),
                               client_id='agent:' + row['id'], extra_data=extra)
                if row.get('editor'):
                    payload.pop('seconds')
                    payload['blocks'] = deepcopy(row['editor']['blocks'])
                elif spec.get('continue_from'):
                    # Planned as a continuation, so the new video is as long as the request says.
                    payload.update(after=dict(work=self.port.output_relative(self.source_video(spec['continue_from']))),
                                   text=prompt, seed=spec['seed'])
                if spec.get('add_trigger_words') is False:
                    from ..lora_triggers import AS_WRITTEN
                    payload['extra_data'] = dict(payload['extra_data'], **{AS_WRITTEN: True})
                    if spec.get('part_prompts') and 'seconds' in payload:
                        payload['texts'] = list(spec['part_prompts'])
                elif spec.get('part_prompts') and 'seconds' in payload:
                    # Each part plays its own description, with the same LoRA trigger words the whole prompt gets.
                    from ..lora_triggers import apply_triggers
                    payload['texts'] = [apply_triggers(text, spec.get('loras', [])) for text in spec['part_prompts']]
                self.original_audio(payload, graph, node)
                self.start_chain(row, payload=payload)
        work = asyncio.create_task(asyncio.to_thread(prepare))
        try:
            submission = await asyncio.shield(work)
        except asyncio.CancelledError:
            # Dispatch cleanup must not clear the reservation while preparation is
            # still importing media or creating the durable chain on another thread.
            await asyncio.gather(work, return_exceptions=True)
            raise
        if submission is not None:
            graph, extra, node = submission
            if not getattr(executor, 'comfy_rows', False):
                return dict(run_id=await executor.submit(graph, extra, node=node), node=node)
            prompt_id = await executor.submit(graph, extra)
            def queued():
                self.touch(row, status='queued', comfy=dict(prompt_id=prompt_id, node=node), queued_at=self.clock())
            await asyncio.to_thread(queued)

    def original_audio(self, payload, graph, node):
        """An audio file used as it is sets the video's length, as in the editor: bind it before the chain is made."""
        from ..audio_use_request import graph_audio, prepare_chain
        from ..original_audio import AudioUseError
        try:
            if graph_audio(graph, node):
                payload.update(prepare_chain(payload, str(self.port.input_root)))
        except AudioUseError as error:
            raise JobError('invalid_media', error.message_en, details=dict(code=error.code))

    def vlm_beside(self):
        beside = getattr(self.port, 'vlm_beside', None)
        return beside is not None and beside() is True

    def start_chain(self, row, *, payload=None, resume=False):
        runner = self.require_runner()
        # UI create/resume uses this same lock. There is no check/submit gap.
        with self.lock, runner.lock:
            if row.get('_cancel') or row['status'] == 'cancelled':
                return
            scheduler = self.scheduler()
            if (scheduler is None and (any(r['state'] in ('queued', 'running', 'cancelling') or r['output_state'] == 'joining'
                    for r in runner.records.values()) or any(getattr(one, 'at_work', one.busy)() for one in (self.executor, self.executor_for(row))))
                    or scheduler is not None and not self.card_for(row)
                    or self.port.vlm_busy() and not self.vlm_beside() or self.port.image_busy()):
                return
            # Submit and plan refuse this up front; the backend can still change before a queued or resumed job starts.
            if (any(b['state'] != 'done' and (b['after'] or b['before'])
                    for b in runner.records[row['chain_id']]['blocks']) if resume
                    else any(b['after'] for b in payload['blocks']) if row.get('editor')
                    else bool(row['spec'].get('continue_from')) or not single_block(row['spec'])) and not self.continuation_ready():
                raise continuation_unavailable()
            self.touch(row, chain_submission='creating', status='queued', queued_at=self.clock())
            from ..chain_plan import PlanError
            from ..chain_runner import ChainBusy, ChainPartTooShort, ChainTooLong, PartGone
            try:
                if resume:
                    chain = runner.resume(row['chain_id'], client_id='agent:' + row['id'])
                else:
                    from .. import accel_use
                    with accel_use.waited(row.get('acceleration')):
                        chain = runner.create(payload)
            except ChainBusy:
                if resume:
                    self.touch(row, status='waiting')
                    return
                raise
            except ChainTooLong as error:
                # Submit and plan refuse this up front; a source that was still being made can only be counted here.
                row['resume_pending'] = False
                self.finish(row, 'failed', error=errors.build(error.code, validation=True, message=str(error)))
                return
            except PartGone as error:
                row['resume_pending'] = False
                self.finish(row, 'failed', error=chain_error('source_missing', str(error), 'Restore the missing file, or make the video again.').view())
                return
            except (PlanError, ChainPartTooShort) as error:
                row['resume_pending'] = False
                problem = length_problem(row['spec']['seconds'], bool(row['spec'].get('continue_from')),
                                         minimum=error.limit if isinstance(error, ChainPartTooShort) else None,
                                         frames=single_frame_limit(row['spec']))
                self.finish(row, 'failed', error=errors.validation([problem]))
                return
            except Exception as error:
                row['resume_pending'] = False
                if not resume and errors.storage_failed(error, self.own_folders()):
                    # A full disk is not a wrong setting: the reason must not send the person to change the size.
                    self.finish(row, 'failed', error=self.unexpected(error))
                elif resume:
                    self.finish(row, 'interrupted', error=chain_error('interrupted',
                        'The backend did not complete this resume request.',
                        'POST /freevideo/agent/v1/jobs/%s/resume to retry.' % row['id'], retryable=True).view())
                else:
                    self.finish(row, 'failed', error=chain_error('chain_rejected',
                        'The continuous generation backend did not accept this request.',
                        'Change the generation parameters, then POST /freevideo/agent/v1/jobs to submit a new job.').view())
                return
            self.touch(row, chain_id=chain['id'], chain_submission='linked', resume_pending=False)
            if row.get('editor'):
                self.projects.attach(row, resumed=resume)
            self.poll_chain(row)

    def poll_chain(self, row):
        with self.lock:
            if row.get('cancelled_in_jobs') or row.get('resume_pending') and row['status'] == 'waiting':
                return
            try:
                if row.get('resume_pending'):
                    try:
                        chain = self.chain(row['chain_id'])
                    except (KeyError, JobError):
                        self.missing_chain(row)
                        return
                    row['resume_pending'] = False
                    if chain['state'] in ('failed', 'cancelled', 'interrupted'):
                        self.finish(row, 'interrupted', error=chain_error('interrupted',
                            'The previous resume request stopped before it could be confirmed.',
                            'POST /freevideo/agent/v1/jobs/%s/resume to retry.' % row['id'], retryable=True).view())
                        return
                    self.touch(row, chain_submission='linked')
                self._poll_chain(row)
            except Exception as error:
                self.poll_failure(row, error)

    def behind_others(self, chain):
        """Whether nothing of this video has started and its part waits for a graphics card, or for memory beside the others."""
        scheduler = self.scheduler()
        if scheduler is None:
            return False
        waiting = scheduler.snapshot()[1]
        return bool(waiting) and any(block.get('prompt_id') in waiting for block in chain['blocks'])

    def memory_wait(self, row):
        """{short_bytes, cards} of a video that waits for memory beside the ones being made, a graphics card being free."""
        scheduler = self.scheduler()
        waits = scheduler.memory_waits() if scheduler is not None else None
        if not waits:
            return None
        ids = self._runs_of(row)
        return next((dict(short_bytes=short, cards=len(scheduler.cards)) for key, short in waits.items() if key in ids), None)

    def waits_alone(self, row):
        """{cards} of a video that waits, a graphics card being free, for one that has to run alone."""
        scheduler = self.scheduler()
        first = scheduler.waits_alone() if scheduler is not None else None
        return dict(cards=len(scheduler.cards)) if first is not None and first in self._runs_of(row) else None

    def _runs_of(self, row):
        """The run ids of a video: its own, or those of its parts."""
        handle = self.run_handle(row) or {}
        ids = {handle.get('run_id'), handle.get('prompt_id')}
        if row.get('chain_id'):
            ids |= {block.get('prompt_id') for block in self.chain(row['chain_id'])['blocks']}
        return ids

    def _poll_chain(self, row):
        try:
            chain = self.chain(row['chain_id'])
        except (KeyError, JobError):
            if row['status'] in ACTIVE:
                self.missing_chain(row)
            return
        state = chain['state']
        editor = row.get('editor')
        if editor:
            self.projects.deliver(row, chain)
        status = dict(queued='queued', running='running', cancelling='cancelling', cancelled='cancelled',
                      failed='failed', interrupted='interrupted', done='succeeded')[state]
        # A project generation fills each part from its own block; nothing is joined.
        unjoined = (editor or row.get('page_chain')) and chain['output_state'] == 'none'
        if status == 'running' and row.get('started_at') is None and self.behind_others(chain):
            status = 'queued'
        if state == 'done' and chain['output_state'] != 'done' and not unjoined:
            status = 'failed' if chain['output_state'] == 'failed' else 'running'
        if status in DONE:
            result = None
            output_error = None
            try:
                blocks = []
                for block in chain['blocks']:
                    identity, video = None, None
                    if block['output']:
                        try:
                            identity = library_id(block['output'])
                        except (JobError, TypeError, ValueError):
                            pass
                        if identity:
                            video = library_view(self.port, block['output'])
                    blocks.append(dict(id=block['id'], index=block['index'] + 1, state=block['state'],
                        library_id=identity, report_id=block['report_id'], video=video))
                result = dict(chain_id=chain['id'], output_state=chain['output_state'],
                    output_blocks=chain['output_blocks'], report_id=chain.get('last_report_id'), blocks=blocks)
                if editor:
                    result.update(editor_project=editor['project'], clip_ids=list(editor['ids']),
                                  revision=editor.get('revision'))
                elif chain.get('output') and chain['output_state'] == 'done':
                    self.saved_video(chain['output'])
                    result.update(self.generation_result(row, self.port.output_summary(chain['output'])))
                elif unjoined:
                    made = next((b['output'] for b in reversed(chain['blocks']) if b['output']), None)
                    if made:
                        self.saved_video(made)
                        result.update(self.generation_result(row, self.port.output_summary(made)))
                elif status == 'succeeded':
                    raise chain_error('invalid_output', 'The completed chain has no saved video.',
                                      'Restore its saved video and read this job again.')
            except Exception as exception:
                self.log_poll_failure(row, exception)
                status = 'failed'
                output_error = self.invalid_output(row)
            error = None
            if status != 'succeeded':
                code = ('join_failed' if state == 'done' and chain['output_state'] == 'failed' else
                        dict(failed='generation_failed', interrupted='interrupted', cancelled='cancelled')[status])
                error = chain_error(code, 'Generation %s; completed blocks are retained.' % status,
                    'POST /freevideo/agent/v1/jobs/%s/resume to retry unfinished work.' % row['id'],
                    details=[dict(field='/chain/state', got=state),
                             dict(field='/chain/output_state', got=chain['output_state'])], retryable=True).view()
                if output_error is not None:
                    error = output_error
                elif code == 'generation_failed':
                    error = self.generation_failure(row, chain)
            if (row['status'] != status or row.get('result') != result or row.get('error') != error) and not self.giving_card_back(row):
                self.finish(row, status, result=result, error=error)
        elif row['status'] != status:
            self.touch(row, status=status, **({'started_at': self.clock()} if status == 'running'
                                            and row.get('started_at') is None else {}))

    def poll_generation(self, row):
        executor, handle = self.executor_for(row), self.run_handle(row)
        node = handle.get('node')
        state = executor.state(handle)
        polled_at = self.clock()
        if state == 'running' and row['status'] == 'queued':
            self.touch(row, status='running', started_at=self.clock())
        history = None if state in ('running', 'pending', 'unreachable') else executor.history(handle)
        outcome = executor.result(handle, history)
        summary = outcome['summary']
        diagnostics = row.setdefault('generation_poll_diagnostics', dict(count=0))
        previous = diagnostics.get('last')
        previous_state = tuple(previous.get(key) for key in
            ('queue_state', 'history_entry', 'history_success', 'freevideo_summary')) if isinstance(previous, dict) else None
        registered_before = diagnostics.get('video_registered_at')
        diagnostics['count'] += 1
        diagnostics['last'] = dict(time=polled_at, queue_state=state,
            history_entry=outcome['present'], history_success=outcome['success'],
            freevideo_summary=bool(summary))
        video = outcome['video']
        if isinstance(video, str) and not diagnostics.get('video_registered_at'):
            try:
                if self.saved_video(video):
                    diagnostics['video_registered_at'] = polled_at
            except (OSError, JobError, TypeError, ValueError):
                pass
        current_state = tuple(diagnostics['last'][key] for key in
            ('queue_state', 'history_entry', 'history_success', 'freevideo_summary'))
        changed = (previous_state != current_state or
                   registered_before != diagnostics.get('video_registered_at'))
        now = polled_at
        due = now - row.get('_generation_poll_saved_at', float('-inf')) >= 60
        should_publish = changed or due
        if should_publish:
            self.save(row)
            row['_generation_poll_saved_at'] = now
        if state in ('running', 'pending', 'unreachable'):
            # Unreachable: the executor cannot be asked now; the run may still finish, so keep waiting.
            if should_publish:
                self.publish_generation_diagnostics(row, node)
            return
        if history is None:
            if state == 'missing' and self.clock() - row.get('queued_at', row['updated_at']) > 10:
                self.finish(row, 'cancelled' if row.get('_cancel') else 'failed',
                            error=dict(code='cancelled' if row.get('_cancel') else 'lost',
                                       message='The request left the queue without a result'))
                self.release_run(row)
            if should_publish:
                self.publish_generation_diagnostics(row, node)
            return
        waited = '_card_until' in row
        if self.giving_card_back(row):
            if should_publish:
                self.publish_generation_diagnostics(row, node)
            return
        should_publish = should_publish or waited       # what was written while it waited says it still runs
        if outcome['success'] and summary:
            # The result is kept (on disk) before the executor may clear its copy.
            self.finish(row, 'succeeded', result=self.generation_result(row, summary))
            self.release_run(row)
            if should_publish:
                self.publish_generation_diagnostics(row, node)
            return
        if outcome['failed'] or not summary:
            error = executor.error(history, handle)
            try:
                said = executor.progress(handle)
                phase, stop = stopped_phase(said), memory_stop(said)
            except Exception:  # noqa: BLE001 - the end is recorded without it
                phase = stop = None
            if phase:
                error = dict(error, phase=phase)
            if stop:
                error = dict(error, memory_stop=stop)
            self.finish(row, {'cancelled': 'cancelled', 'interrupted': 'interrupted'}.get(error['code'], 'failed'),
                        error=error)
            self.release_run(row)
        if should_publish:
            self.publish_generation_diagnostics(row, node)

    def publish_generation_diagnostics(self, row, node):
        try:
            output = self.executor_for(row).output(node)
            if output is None:
                return
            path = Path(output).parent / 'agent-generation-poll.json'
            value = dict(agent_generation_jobs=[dict(id=job['id'], status=job['status'],
                video_registered_at=job.get('generation_poll_diagnostics', {}).get('video_registered_at'),
                generation_poll_diagnostics=job.get('generation_poll_diagnostics'))
                for job in self.jobs.values() if job.get('kind') == 'generate'
                and job.get('generation_poll_diagnostics')])
            temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
            try:
                temporary.write_text(json.dumps(value, allow_nan=False), encoding='utf-8')
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        except (OSError, TypeError, ValueError, AttributeError):
            return

    def generation_result(self, row, summary):
        spec = row['spec']
        if not isinstance(summary, dict) or not isinstance(summary.get('video'), str):
            raise ValueError('Invalid video summary')
        for key in ('geometry', 'preview_geometry'):
            if summary.get(key) is not None and not isinstance(summary[key], dict):
                raise ValueError('Invalid video geometry')
            for field, value in (summary.get(key) or {}).items():
                if field in ('width', 'height', 'frames', 'seconds', 'fps') and value is not None and (
                        type(value) not in (int, float) or not math.isfinite(value) or value <= 0):
                    raise ValueError('Invalid video geometry field')
        video = summary['video']
        self.saved_video(video)
        geometry = summary.get('geometry') or {}
        result = dict(video=library_view(self.port, video),
                      library_id='/'.join(Path(video).parts[1:3]) if video.startswith('FreeVideo/') else None,
                      width=geometry.get('width'), height=geometry.get('height'), frames=geometry.get('frames'),
                      seconds=geometry.get('seconds'), seed=spec.get('seed'), preview=summary.get('preview', False),
                      reused=bool(summary.get('result_cache_hit')), request_seconds=summary.get('request_seconds'),
                      sample_seconds=summary.get('sample_seconds'), vram_peak_bytes=summary.get('vram_peak_bytes'),
                      reference_trims=summary.get('reference_trims') or [])
        if summary.get('preview') and summary.get('preview_geometry'):
            result.update(width=summary['preview_geometry'].get('width'),
                          height=summary['preview_geometry'].get('height'),
                          refine_hint='Submit {"refine_from": "%s"} for the full-resolution second pass' % row['id'])
        if isinstance(summary.get('video_model'), str):
            result['video_model'] = summary['video_model']
        if isinstance(summary.get('upscale_route'), str):
            result['upscale_route'] = summary['upscale_route']
        if isinstance(summary.get('level_note'), str):
            result['level_note'] = summary['level_note']
            from ..fast_fallback import SENTENCES
            result['level_message'] = SENTENCES.get(summary['level_note'])
        return result

    def saved_video(self, relative):
        identity = library_id(relative)
        path = self.port.library_video(identity)
        resolved = Path(path).resolve()
        root = self.port.output_root.resolve() / 'FreeVideo'
        if not resolved.is_relative_to(root) or resolved != self.port.output_path(relative).resolve():
            raise ValueError('Video is outside the library')
        info = resolved.stat()
        if not stat.S_ISREG(info.st_mode) or not info.st_size:
            raise ValueError('Video is not a nonempty regular file')
        return resolved

    def own_folders(self):
        """The folders jobs write to: a refused file in one of them is the storage's failure."""
        return [Path(folder) for folder in (self.directory, self.port.output_root, self.port.input_root)]

    def unexpected(self, error):
        """The error of a job that an exception nobody expected ended. The system's own sentence (a file, a missing
        module) is kept for the page to find the cause in; any other exception may quote what a person wrote, so only
        its name is."""
        from ..disk_space import ran_out
        from ..failure_details import error_name, own_line
        text = '%s: %s' % (type(error).__name__, str(error)[:2000])
        refused = isinstance(error, OSError) and error.errno in (errno.EACCES, errno.EPERM, errno.EROFS)
        name, line = error_name(error), own_line(error)
        at = dict(raised_at=line) if line else {}
        if errors.storage_failed(error, self.own_folders()):
            return dict(code='storage_unavailable', exception=name, **at, **(dict(message=text) if ran_out(error) else {}))
        # The page reads any refused file as the output folder's; this one is not known to be, so only its name is kept.
        if refused or not isinstance(error, (OSError, ImportError)):
            return dict(code='internal_error', exception=name, **at, **({} if refused else dict(message=name)))
        return dict(code='internal_error', exception=name, **at, message=text)

    def program_text(self, row, message, *texts):
        """What the program said about a failure, as a job may keep and show it: no local path, no prompt (`texts`:
        others than the request's own), no credential this program has, no file's name, nothing a person named; at most 2000 characters. '' when it
        cannot be cleaned: the job ends all the same, without it."""
        try:
            return errors.without_file_names(self._cleaned(row, message, *texts))
        except Exception:  # noqa: BLE001 - a job that is over must read as over
            logging.getLogger(__name__).exception('What a job failed with could not be cleaned')
            return ''

    def _cleaned(self, row, message, *texts):
        from ..diagnostics import ABSOLUTE_PATH, Redactor, plain_lora_file
        from ..hf_auth import known
        from ..long_paths import path_match
        message = str(message)
        # First, before a path or a prompt is taken out around it: an assistant reads this text and sends it on.
        for secret in sorted(known(), key=len, reverse=True):
            message = message.replace(secret, '<REDACTED>')
        spec = row.get('spec') or {}
        redactor = Redactor()
        redactor.structured(spec)
        redactor.learn_names(spec)
        redactor.prompts.update(text for text in (*texts, *own_texts(spec), *self.source_texts(spec))
                                if isinstance(text, str) and text)
        # The page and the report both read this text, so it says "the selected LoRA file", never the file name or a template mark.
        cause = plain_lora_file(redactor.text(message))
        # A refused model or cache file is not the output folder's: the page tells them apart by the folder's name, which
        # went with the path, so that one word is put back.
        for match in ABSOLUTE_PATH.finditer(message):
            folder = re.search(r'(?i)(model|cache)', match.group(0))
            short = path_match(match)
            if folder and short.startswith('<PATH>/'):
                word = 'models' if folder.group(1).lower() == 'model' else 'cache'
                cause = cause.replace(short, '<PATH>/%s/%s' % (word, short[7:]))
        return cause.strip()[:2000]

    def source_texts(self, spec):
        """The prompts a request uses without holding them: the saved prompt of the video it refines or enlarges, and
        the text another job wrote for it."""
        found = []
        source = spec.get('refine_from')
        if isinstance(source, dict) and 'file' not in source:
            try:
                video = self.job_video(source['from_job']) if 'from_job' in source else self.port.library_video(source['library'])
                found.append(Path(video).with_name('prompt.txt').read_text(encoding='utf-8'))
            except Exception:  # noqa: BLE001 - deleted or unreadable; its job below may still know the words
                pass
        for item in (source, spec.get('prompt')):
            other = self.jobs.get(item.get('from_job')) if isinstance(item, dict) else None
            if other:
                found += [*own_texts(other.get('spec') or {}), (other.get('result') or {}).get('text')]
        return found

    def generation_failure(self, row, chain):
        block = next((b for b in chain['blocks'] if b['state'] == 'failed'), None)
        reason = {}
        if block and block.get('prompt_id'):
            try:
                history = self.executor.history(dict(prompt_id=block['prompt_id'], node=chain['node']))
                if history:
                    reason = self.executor.error(history, dict(prompt_id=block['prompt_id'], node=chain['node']))
            except Exception as error:
                self.log_poll_failure(row, error)
        try:
            progress = self.prompt_progress(chain['node'], (block or {}).get('prompt_id')) or {}
        except Exception:
            progress = {}
        report_id, phase = progress.get('report_id'), stopped_phase(progress)
        code = reason.get('code', 'generation_failed')
        if code not in ('insufficient_memory', 'out_of_memory', 'generation_failed'):
            code = 'generation_failed'
        # The part already says the disk stopped it (chain_errors.BLOCK): the job says so too, with the part's sentences
        # where the video has several parts. 'storage_unreadable' is any file or connection error: the only part of a
        # short video has no sentence for it, so that job keeps the general code, the program's text and the error's name.
        stored = code == 'generation_failed' and ((block or {}).get('code') == 'disk_full'
                                                  or (block or {}).get('code') == 'storage_unreadable' and len(chain['blocks']) > 1)
        if stored:
            code = 'storage_unavailable'
        message = str(reason.get('message') or (block or {}).get('error') or
                      'Generation failed; completed blocks are retained.')
        detail = dict(block=block['index'] + 1 if block else None, total=len(chain['blocks']))
        detail.update({key: reason[key] for key in ('alternatives', 'system_memory', 'paging_stop', 'free_vram', 'vram_reserve', 'failure_kind', 'report') if key in reason})
        next_action = ('Lower the size or duration, then POST /freevideo/agent/v1/jobs to submit a new job.'
                       if code == 'insufficient_memory' else
                       'POST /freevideo/agent/v1/jobs/%s/resume to retry unfinished work.' % row['id'])
        if code == 'insufficient_memory' and reason.get('alternatives'):
            next_action = 'Use the alternatives in details to lower size or duration, then POST /freevideo/agent/v1/jobs.'
        failure = dict(chain_error(code, errors.ERRORS[code][2], next_action, details=[detail],
                           retryable=code != 'insufficient_memory').view(),
                    **errors.reasons(dict(code=code, message=message, **({key: block[key] for key in ('error_en', 'error_zh')
                                          if block.get(key)} if stored and len(chain['blocks']) > 1 else {}))))
        # The program's own text stays with the job: the page shows it under the reason and a problem report carries it,
        # never only "Generation failed". Enhanced prompts may differ from the submitted prompt.
        cause = self.program_text(row, message, ((block or {}).get('inputs') or {}).get('text'))
        if cause and cause != errors.ERRORS[code][2]:
            failure['message'] = cause
        failure.update({key: value for key, value in (('phase', phase), ('exception', errors.exception_name(message)), ('raised_at', reason.get('raised_at'))) if value})
        if isinstance(report_id, str) and re.fullmatch(r'[a-f0-9]{32}', report_id):
            failure['report_id'] = report_id
        stop = memory_stop(progress)
        if stop:
            failure['memory_stop'] = stop
        return failure

    # Local image generation ----------------------------------------------------------------------------
    def resolve_image_cast(self, spec):
        """Pin character card pictures before saving the job, including across restarts/replays."""
        if spec['kind'] != 'image':
            return
        for i, person in enumerate(spec.get('people', [])):
            identity = person.get('cast')
            if identity is None:
                continue
            path = '/people/%d/cast' % i
            try:
                card = self.cast.get(identity)
            except JobError as error:
                if error.code != 'not_found':
                    raise
                specs.fail(path, 'an existing character card ID from GET /freevideo/agent/v1/cast')
            if card['kind'] != 'character':
                specs.fail(path, 'a character card, rather than a setting card')
            picture = next((row for row in card['images'] if row['label'] == 'front'), None)
            if picture is None:
                specs.fail(path, 'a character card with a front picture; add or generate one first')
            person.pop('cast')
            person['image'] = picture['media']['file']
            person.setdefault('name', card['name'])

    def wait_model(self, row):
        """A video whose model is still being downloaded waits (status waiting, waiting_for ['model']) and starts by itself once
        the model is there; False when nothing is pending. The figures are read again whenever the job is viewed."""
        ask = getattr(self.port, 'video_model_wait', None)
        info = ask() if ask is not None else None
        if info is None:
            if row.get('waiting_for') == ['model']:
                row.pop('waiting_for', None)
                self.touch(row)
            return False
        if row['status'] != 'waiting' or row.get('waiting_for') != ['model']:
            self.touch(row, status='waiting', started_at=None, waiting_for=['model'])
        return True

    def wait_image(self, row, code, *, waiting_for=None):
        if code not in IMAGE_WAIT_ERRORS:
            return False
        if row.get('_cancel'):
            self.finish(row, 'cancelled', error=dict(code='cancelled'))
            return True
        waiting_for = waiting_for or ('video' if code == 'busy_video' else 'image')
        # An earlier version cannot show its task list when a stored waiting_for holds a word new to it, so the sound work is
        # named in a field of its own.
        sound = waiting_for if waiting_for in SOUND_TASKS else None
        waiting_for = ['gpu' if sound else waiting_for]
        self.release_gpu(row)
        row.pop('_image', None)
        if row['status'] != 'waiting' or row.get('waiting_for') != waiting_for or row.get('waiting_sound') != sound:
            row.pop('waiting_sound', None)
            self.touch(row, status='waiting', started_at=None, waiting_for=waiting_for, **(dict(waiting_sound=sound) if sound else {}))
        return True

    def start_image(self, row):
        spec = row['spec']
        row['_phase'] = 'preparing images'
        value = {k: spec[k] for k in ('width', 'height', 'seed', 'loras') if k in spec}
        from ..image_gen import image_model
        model = self.made_with(spec, len(spec.get('images') or ()))
        # Named whenever the service could choose another: a mask must reach Qwen-Image even when the page chose H3.
        if model != 'qwen-image-2.1-turbo' or spec.get('model') or spec.get('mask') or spec.get('expand'):
            value['model'] = model
        if 'aspect' in spec:
            value.update(zip(('width', 'height'), image_model.size(model, spec['aspect'], spec.get('tier', 'standard'))))
        else:
            value.update(zip(('width', 'height'), image_model.at_least_four_megapixels(model, value['width'], value['height'])))
        if spec.get('people'):
            # A first frame: the people's pictures at the asked places, in the scene shown or described.
            action = 'compose'
            value['people'] = [dict(person, image=image_reference(self.port, person['image'])) for person in spec['people']]
            if spec.get('scene_image'):
                value['scene_image'] = image_reference(self.port, spec['scene_image'])
            else:
                value['scene'] = spec['prompt']
        else:
            action = 'generate'
            first = self.rewrite_first(row)
            value.update(prompt=self.rewritten(row, first, spec['prompt']) if first else spec['prompt'], images=[image_reference(self.port, name) for name in spec['images']])
            if spec.get('mask'):
                value['mask'] = image_reference(self.port, spec['mask'])
            if spec.get('expand'):      # its own sizes; the model's is chosen there (image_gen/expand.py)
                value['expand'] = spec['expand']
            metadata = spec.get('metadata') or {}
            if metadata.get('cast_card') and metadata.get('cast_part') == 'back':
                value['cast_view'] = 'back'
        if row.get('_cancel'):
            raise JobError('cancelled', IMAGE_ERRORS['cancelled'])
        row['_image'] = self.port.image_start(action, value)
        row['_phase'] = 'starting'
        row.pop('waiting_for', None)
        row.pop('waiting_sound', None)
        self.touch(row, status='running', started_at=self.clock())
        if row.get('_cancel'):
            self.port.image_cancel(row['_image'])

    def made_with(self, spec, count):
        """The picture model an image request with `count` pictures is made with (JobError when it is one to install)."""
        # People are placed by the Qwen composer when it is installed, masks are Qwen-Image's, and a LoRA needs the model
        # it was made for; every other request goes to the installed or chosen model. A shape without width and height is
        # sized for the model (H3 Image starts at 4 MP).
        from ..image_gen import image_model
        from ..image_gen.service import MAX_IMAGES
        # The words of a picture card say only that it has LoRAs (picture_made), and name their model when it is known.
        loras = spec.get('loras')
        needed = self.port.lora_model(loras) if isinstance(loras, list) and loras and not spec.get('model') else None
        if loras and not needed or spec.get('people') or spec.get('mask') or spec.get('expand'):
            needed = image_model.QWEN   # LoRAs of another model beside these are named by the picture service
        prefer = needed
        # More pictures than Qwen-Image takes goes to H3 Image when it is installed, and so does a size past the ones
        # Qwen-Image recommends: H3 Image makes it whole on a small card, where Qwen-Image has to make it smaller.
        width, height = spec.get('width') or 0, spec.get('height') or 0
        if not prefer and (count > MAX_IMAGES
                or width * height > image_model.QWEN_RECOMMENDED):
            prefer = 'minimax-h3-image'
        model = self.port.image_model(spec.get('model'), prefer=prefer)
        if model == 'moss-image-sft' and not spec.get('model'):
            # MOSS-Image makes pictures from words alone: pictures and people go to another installed model.
            only_qwen = needed == image_model.QWEN
            if needed != model and (only_qwen or count):
                for other in ('qwen-image-2.1-turbo',) if only_qwen else ('minimax-h3-image', 'qwen-image-2.1-turbo'):
                    model = self.port.image_model(None, prefer=other)
                    if model != 'moss-image-sft':
                        break
                else:
                    raise JobError('pack_missing', IMAGE_ERRORS['pack_missing'])
        if (spec.get('mask') or loras and not spec.get('model')) and model != needed:
            # Changing a part of a picture is Qwen-Image's alone, a LoRA its own model's: without that model installed,
            # it is the one to install.
            raise JobError('pack_missing', IMAGE_ERRORS['pack_missing'])
        return model

    def poll_image(self, row):
        try:
            state = self.port.image_status(row['_image'])
        except ValueError:
            self.finish(row, 'failed', error=dict(code='unknown_job'))
            return
        phase = state.get('phase')
        if phase in ('queued', 'starting', 'progress', 'cancelling'):
            row['_phase'] = state.get('stage') if phase == 'progress' else phase
            row['_card_wait'] = phase == 'queued' and state.get('queued_behind') == 'card'      # it goes on by itself (card_wait)
            self.holds_card(row, not row['_card_wait'])
        elif phase == 'complete':
            relative = state['file']
            with open_picture(self.port.input_path(relative)) as picture:
                width, height = picture.size
            result = dict(assets.view(relative, 'input'), width=width, height=height)
            result['thumbnail'] = result['url']
            # Made smaller than asked (past the model's area, or the GPU memory): the result names both sizes.
            fitted = state.get('fitted') or {}
            asked = fitted.get('requested')
            if asked and (asked['width'], asked['height']) != (width, height):
                result['requested'] = dict(width=asked['width'], height=asked['height'],
                                           reason='model' if fitted.get('reason') == 'model' else 'memory')
            seed = state.get('seed', row['spec'].get('seed'))
            if seed is not None:
                result['seed'] = seed
            self.finish(row, 'succeeded', result=result)
        elif phase == 'cancelled':
            self.finish(row, 'cancelled', error=dict(code='cancelled'))
        else:
            failure = state.get('error')
            code = failure.get('code') if isinstance(failure, dict) else failure
            code = code or 'generation_failed'
            # No video holds the card: what does is not called one.
            held = state.get('lease_held_by')
            sound = next((task for task in held if task in SOUND_TASKS), None) if isinstance(held, (list, tuple)) else None
            if not self.wait_image(row, code, waiting_for=sound or 'gpu' if held else None):
                self.finish(row, 'failed', error=dict(code=code, report_id=state.get('report_id'), memory=state.get('memory'),
                                                     stage=state.get('stage'), other_usage=state.get('other_usage')))

    # Local VLM -----------------------------------------------------------------------------------------
    def start_vlm(self, row):
        spec = row['spec']
        self.touch(row, status='running', started_at=self.clock())
        row['_phase'] = 'preparing images'
        if row['kind'] == 'enhance':
            media = []
            for role in ('first', 'last'):
                if role in spec['media']:
                    media.append(dict(file=self.media_file(row, spec['media'][role], role), role=role))
            for i, item in enumerate(spec['media'].get('references', []), 1):
                media.append(dict(file=self.media_file(row, item, 'reference-%02d' % i), role='reference'))
            media = canvas_rewrite.numbered((spec.get('metadata') or {}).get(canvas_rewrite.NOTE), media)
            value, action = dict(text=spec['text'], seconds=spec['seconds'], media=media), 'rewrite'
            origin = (spec.get('metadata') or {}).get('canvas_enhance')
            if isinstance(origin, dict) and isinstance(origin.get('picture'), dict):
                value = self.picture_rewrite(spec['text'], media, origin['picture'])
            elif isinstance(origin, dict) and isinstance(origin.get('video'), dict):
                value.update({key: origin['video'][key] for key in ('video_model', 'width', 'height') if key in origin['video']})
            if spec.get('skills'):
                value['skills'] = spec['skills']
            if isinstance(origin, dict) and origin.get('again') is True:
                value['variation'] = int(hashlib.sha256(row['id'].encode('ascii')).hexdigest()[:7], 16)    # another at each press
        else:
            questions = []
            for q, item in enumerate(spec['questions'], 1):
                images = []
                for i, image in enumerate(item['images'], 1):
                    images.append(dict(file=self.media_file(row, image, 'q%d-image-%02d' % (q, i)),
                                       **({'label': image['label']} if image.get('label') else {})))
                if item.get('video'):
                    video = self.source_video(item['video'])
                    folder = 'freevideo/agent/%s/q%d-frames' % (row['id'], q)
                    frames = self.port.input_path(folder, create=True)
                    frames.mkdir(exist_ok=True)
                    for frame in self.port.sample_frames(video, frames, item['frames']):
                        name = Path(frame['path']).name
                        stamp = frame['seconds']
                        images.append(dict(file=folder + '/' + name, label='frame at %02d:%06.3f' % (
                            int(stamp // 60), stamp % 60)))
                questions.append(dict(text=item['text'], images=images))
            value = dict(questions=questions, format=spec['format'], max_tokens=spec['max_tokens'])
            if spec.get('system'):
                value['system'] = spec['system']
            action = 'ask'
        if row.get('_cancel'):
            raise JobError('cancelled', 'Cancelled before it started')
        row['_phase'] = 'starting'
        row['_vlm'] = self.port.vlm_start(action, value)

    def picture_rewrite(self, text, media, picture):
        """The rewrite of words that go to pictures, as the picture page asks for it: for the model that makes them and
        their shape. `picture` is what the picture card is made with (canvas_objects.enhance_request)."""
        from ..prompt_vlm.rules import IMAGE_MODELS
        named = picture.get('model') if picture.get('model') in IMAGE_MODELS else None
        try:
            model = self.made_with(dict(picture, model=named), picture.get('images') or 0)
        except JobError:      # none that can make it is installed: the picture says so itself
            model = self.port.image_model(named)
        width, height = picture.get('width'), picture.get('height')
        aspect = picture.get('aspect')
        if not isinstance(aspect, str) and type(width) is int and type(height) is int and width > 0 and height > 0:
            common = math.gcd(width, height)
            aspect = '%d:%d' % (width // common, height // common)
        return dict(text=text, target='image', image_model=model, media=media[:IMAGE_MODELS.get(model, 0)],
                    **({'aspect': aspect} if isinstance(aspect, str) else {}))

    def poll_vlm(self, row):
        try:
            state = self.port.vlm_status(row['_vlm'])
        except ValueError:
            self.finish(row, 'failed', error=dict(code='lost', message='The VLM result is no longer available'))
            return
        phase = state.get('phase')
        if phase in ('starting', 'loading', 'rewriting', 'answering', 'finishing', 'cancelling'):
            row['_phase'] = phase
            stage = (state.get('diagnostics') or {}).get('stage')
            row['_detail'] = stage
            return
        timings = {k: v for k, v in (state.get('diagnostics') or {}).items()
                   if k in ('load_seconds', 'rewrite_seconds', 'answer_seconds', 'worker_seconds', 'input_tokens',
                            'output_tokens', 'decode_tokens_per_second')}
        if phase == 'complete':
            if row['kind'] == 'enhance':
                text = canvas_rewrite.back(state.get('text'), (row['spec'].get('metadata') or {}).get(canvas_rewrite.NOTE))
                result = dict(text=text, timings=timings, **({'skills': state['skills']} if state.get('skills') else {}))
            else:
                result = dict(answers=state.get('answers') or [], timings=timings)
            self.finish(row, 'succeeded', result=result)
        elif phase == 'cancelled':
            self.finish(row, 'cancelled', error=dict(code='cancelled', message='Cancelled'))
        else:
            code = state.get('error') or 'vlm_failed'
            self.finish(row, 'failed', error=dict(code=code, message=VLM_ERRORS.get(code, 'The local VLM failed: ' + code),
                                                   retryable=code in ('busy', 'out_of_memory', 'timeout')))

    # Assembly ------------------------------------------------------------------------------------------
    async def assemble_in_turn(self, row):
        """run_assemble after the films asked for before it (self.films); a cancel is heard while it waits for them."""
        row['_phase'] = 'assembling'
        work = self.films.submit(copy_context().run, self.run_assemble, row)
        ended = asyncio.wrap_future(work)
        try:
            while not ended.done():
                if row.get('_cancel') and work.cancel():   # its turn had not come: nothing was begun
                    raise JobError('cancelled', 'Cancelled')
                await asyncio.wait({ended}, timeout=CANCEL_SECONDS)
            return ended.result()
        finally:
            work.cancel()   # the loop is closing: one not begun is not begun later (one that ended or runs is left)

    @contextmanager
    def cpu_turn(self, row):
        """Hold self.cpu for a job; a cancel is heard while something else has it."""
        while not self.cpu.acquire(timeout=CANCEL_SECONDS):
            if row.get('_cancel'):
                raise JobError('cancelled', 'Cancelled')
        try:
            yield
        finally:
            self.cpu.release()

    def run_assemble(self, row):
        spec = row['spec']
        clips = []
        for item in spec['clips']:
            clips.append(dict(path=str(self.source_video(item)), start=item.get('start', 0.), end=item.get('end')))
        # Every sequence is saved as a library work, so it shows in My works and has a library link.
        # The identity comes from the job id: a job that runs again after a restart writes the same place,
        # which was cleared of its first attempt.
        relative = restart.sequence_file(row)
        out = self.port.output_path(relative, create=True)
        row['_phase'] = 'assembling'
        def progress(value):
            row['_detail'] = value if isinstance(value, str) else json.dumps(value)[:200]
        with self.cpu_turn(row):
            made = self.port.assemble(clips, out, transition=spec['transition'],
                                      transition_seconds=spec['transition_seconds'], width=spec.get('width'),
                                      height=spec.get('height'), audio=spec['audio'], progress=progress,
                                      cancelled=lambda: bool(row.get('_cancel')))
        if row.get('_cancel'):
            raise JobError('cancelled', 'Cancelled')
        manifest = dict(schema='freevideo.sequence', schema_version=1, job=row['id'], label=spec.get('label'), name=spec.get('name'),
                        project=spec.get('project'), created_at=iso(self.clock()),
                        clips=[dict(source={k: v for k, v in item.items() if k in ('from_job', 'library', 'file')},
                                    start=item.get('start', 0.), end=item.get('end')) for item in spec['clips']],
                        transition=spec['transition'], transition_seconds=spec['transition_seconds'])
        out.with_suffix('.json').write_text(json.dumps(manifest, indent=1), encoding='utf-8')
        out.with_suffix('.request.json').write_text(json.dumps(dict(success=True, geometry={
            k: made.get(k) for k in ('seconds', 'frames', 'width', 'height')}, sequence=manifest)), encoding='utf-8')
        return dict(library_id=library_id(relative), video=library_view(self.port, relative),
                    **{k: made.get(k) for k in ('seconds', 'frames', 'width', 'height', 'has_audio', 'clips')})


VLM_ERRORS = {
    'busy': 'The GPU was busy; the job can be submitted again',
    'model_missing': 'The prompt VLM is not installed; install it from FreeVideo Settings or POST /freevideo/agent/v1/vlm/install',
    'ram_space': 'Not enough free system memory to load the local VLM (about 4 GiB when it fits on the graphics card, about 9 GiB on a Mac, about 11 GiB otherwise)',
    'context_length': 'The question or images are too long for the local VLM',
    'invalid_output': 'The VLM answer did not follow the required format',
    'vlm_invalid_json': 'The VLM did not return valid JSON',
    'out_of_memory': 'The local VLM ran out of memory',
    'timeout': 'The local VLM took longer than 10 minutes',
    'image_size': 'An image is larger than 268 megapixels',
    'unsupported_media': 'The local VLM reads images only',
}
