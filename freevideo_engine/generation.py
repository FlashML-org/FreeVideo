"""One video generation, the same code whichever way FreeVideo runs it.

The engine executor (tasks/engine_executor.py, and engine_worker.py on a computer with several cards) calls
run(inputs, host). Everything that differs between the two lives in the host, so a request gives the same video
either way (the engine subprocess, sampling, encoding and writing are comfy_bridge.generate in both).

This module imports nothing from ComfyUI (a test checks it). host provides:
    make_room(video, kind, join=, cancelled=, on_wait=)
                              free the GPU for this video (video: the planned request, or None): make_room() below,
                              through the GPU steward, for both hosts; join, cancelled and on_wait go to the warm-up's
                              stop (a video waits for the video model preload under way with its own geometry)
    progress_bar(total)       -> object with update_absolute(done, total)
    say(text)                 the run's progress text (ComfyUI's node text)
    publish(message)          a progress message, in the shape the task store reads (tasks/executor.py)
    page_notice()             '' or why FreeVideo's pages are missing
    hand_over()               the video takes the GPU: warm-ups stop, the host's own models go (STEWARD.hand_over);
                              returns what a warm-up placed, for the video to use
    interrupted()             raises when the run was cancelled
    cancel_requested()        whether the run was cancelled, read only: it never raises or clears the request, so the
                              engine call's interrupted() still stops the run (asked while a video waits for a preload)
    output_root()             the output folder
    request_metadata(refine_from) -> (workflow metadata, prompt rewrite report, graph to embed or None)
    chain_finished(chain, relative, report_id, continuation)   a chain part ended (no-op outside a chain)
    busy()                    whether more work is waiting for the GPU (keeps warm-ups out of its way)
    queued()                  whether another video waits right behind this one
    agent_client()            whether an Agent asked for this run
    warm_notifier()           -> warmed(value): tells whoever is watching now that a warm-up finished
"""
from contextlib import contextmanager
import logging
import sys
from pathlib import Path

from . import comfy_bridge, usage_habit, workflow_repairs
from .comfy_continuation import node_frames, part_steps, request_options
from .comfy_chain import report_fields


class InterruptProcessingException(Exception):
    """A host's interrupted() raises this when the run was cancelled. It is named as ComfyUI names its own, so the
    engine call and run() treat a cancel the same way whichever host raised it."""

STEP_CACHE_OPTIONS = ('none', 'easycache-av', 'fbcache')  # the Step cache widget's options


def step_cache_option(value):
    """Bridge keyword for the Step cache widget; a workflow without it, with 'none' or with a value that is
    not an option adds nothing. Workflows saved before the widget existed hold '' in its position."""
    if isinstance(value, str) and value.startswith('plugin:'):
        from .plugin_code import is_name        # a plugin's: whether it is there is asked by the bridge, which says so
        return {'step_cache': value} if is_name(value) else {}
    return {'step_cache': value} if value in STEP_CACHE_OPTIONS and value != 'none' else {}


UPSCALE_OPTIONS = ('2', '1.5', '1.2')  # two_pass.SCALES as the widget shows them


def upscale_option(value):
    """Bridge keyword for the Upscale factor widget; 2, a value that is not an option, or a workflow without
    the widget adds nothing. Workflows saved before it existed hold '' in its position."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return {}
    text = value if isinstance(value, str) else '%g' % value
    return {'upscale_factor': float(text)} if text in UPSCALE_OPTIONS and text != '2' else {}


FAST_MODE_OPTIONS = ('none', 'fast2')


def fast_mode_option(value):
    """Bridge keyword for the Fastest mode widget; a workflow without it or with 'none' adds nothing."""
    return {'fast_mode': value} if value in FAST_MODE_OPTIONS and value != 'none' else {}


# The time the page showed beside Generate (web/studio.js), for the request's report only: not a generation setting,
# and not kept in the workflow saved with the video.
SHOWN_ESTIMATE_KEY = 'freevideo_estimate'


def shown_estimate(prompt, node_id):
    """The checked time a request's page showed ({estimate_seconds | estimate_range, estimate_parts?}), or None."""
    node = prompt.get(str(node_id)) if isinstance(prompt, dict) else None
    value = (node.get('inputs') or {}).get(SHOWN_ESTIMATE_KEY) if isinstance(node, dict) else None
    from .diagnostic_resources import choice
    found = choice(value) if isinstance(value, dict) else None
    return {k: v for k, v in (found or {}).items() if k != 'level'} or None


# The quality level a request names for itself (agent/spec.py, for a first-pass preview of a level whose factor is not
# 2: a preview samples at 2x whatever its level, so its settings alone cannot tell Medium from Light). It only names
# the work; it is not a generation setting, takes no part in reusing a saved video, and is not kept in the workflow.
REQUESTED_LEVEL_KEY = 'freevideo_level'
REQUESTED_LEVELS = ('light', 'medium', 'high', 'max', 'fast', 'acceleration')
# What a request's graph carries for this run only, never saved with the video.
# The attention of the set chosen on the launcher's acceleration page, written into the request as it is queued
# (accel_use.stamp), so that a set chosen later changes nothing already waiting. The video's report names it.
ATTENTION_KEY = 'freevideo_attention'
# Which choice of a set it was (accel_sets `at`): a failure counts against that one alone, and one given up since is not tried.
SET_KEY = 'freevideo_set'
# The model that set names and its acceleration LoRA, by the names of machine.json (chosen_model); written the same way.
MODEL_KEY, LORA_KEY = 'freevideo_model', 'freevideo_model_lora'
# False: that set leaves out the sparse attention the model brings. Not there: the engine uses it where it was measured.
SPARSE_KEY = 'freevideo_model_sparse'
# The plugin's file that takes each step of its sampling (plugin_code), where that set has one.
RULE_KEY = 'freevideo_step_rule'
# What was chosen and is not used for this video, {name, why} (levels.not_used), for its record on this computer.
NOT_USED_KEY = 'freevideo_not_used'
# What a page says of its request (accel_use.stamp takes both out): that it is refused rather than made without the acceleration it
# names, and the id of the level the person set aside for this video.
MUST_KEY, ASIDE_KEY = 'freevideo_set_must', 'freevideo_set_aside'
GRAPH_ONLY_KEYS = (SHOWN_ESTIMATE_KEY, REQUESTED_LEVEL_KEY, ATTENTION_KEY, SET_KEY, MODEL_KEY, LORA_KEY, SPARSE_KEY, RULE_KEY, NOT_USED_KEY, MUST_KEY, ASIDE_KEY)


def requested_level(prompt, node_id):
    """The level a request's graph names for itself, or None."""
    node = prompt.get(str(node_id)) if isinstance(prompt, dict) else None
    value = (node.get('inputs') or {}).get(REQUESTED_LEVEL_KEY) if isinstance(node, dict) else None
    return value if isinstance(value, str) and value in REQUESTED_LEVELS else None


def chosen_attention(prompt, node_id):
    """The attention a request's graph carries (ATTENTION_KEY), '' for the engine's own choice."""
    node = prompt.get(str(node_id)) if isinstance(prompt, dict) else None
    value = (node.get('inputs') or {}).get(ATTENTION_KEY) if isinstance(node, dict) else None
    return value if isinstance(value, str) else ''


def chosen_rule(prompt, node_id):
    """The step rule a request's graph carries (RULE_KEY), '' for the model's own sampling."""
    node = prompt.get(str(node_id)) if isinstance(prompt, dict) else None
    value = (node.get('inputs') or {}).get(RULE_KEY) if isinstance(node, dict) else None
    return value if isinstance(value, str) else ''


def chosen_set(prompt, node_id):
    """Which choice of a set a request's graph was queued with (SET_KEY), '' for none."""
    node = prompt.get(str(node_id)) if isinstance(prompt, dict) else None
    value = (node.get('inputs') or {}).get(SET_KEY) if isinstance(node, dict) else None
    return value if isinstance(value, str) else ''


def not_used(prompt, node_id):
    """What a request's graph says was chosen and is not used (NOT_USED_KEY), or None."""
    from .levels import NOT_USED
    node = prompt.get(str(node_id)) if isinstance(prompt, dict) else None
    value = (node.get('inputs') or {}).get(NOT_USED_KEY) if isinstance(node, dict) else None
    if not isinstance(value, dict) or value.get('why') not in NOT_USED or not isinstance(value.get('name'), str):
        return None
    return dict(name=value['name'][:200], why=value['why'])


def chosen_model(prompt, node_id):
    """(model, lora) a request's graph carries (MODEL_KEY, LORA_KEY), ('', '') for the installation's own model."""
    node = prompt.get(str(node_id)) if isinstance(prompt, dict) else None
    inputs = (node.get('inputs') or {}) if isinstance(node, dict) else {}
    model, lora = (value if isinstance(value, str) else '' for value in (inputs.get(MODEL_KEY), inputs.get(LORA_KEY)))
    return (model, lora) if model else ('', '')


def own_video_model(inputs):
    """Whether a request is for a video model that runs in a process of its own (video_part)."""
    if not inputs.get('video_model'):
        return False
    from .video_models import row
    return row(inputs['video_model'])['part'] is not None


def chosen_sparse(prompt, node_id):
    """False where a request's graph leaves the sparse attention of its model out (SPARSE_KEY), else None."""
    node = prompt.get(str(node_id)) if isinstance(prompt, dict) else None
    return False if isinstance(node, dict) and (node.get('inputs') or {}).get(SPARSE_KEY) is False else None


def without_shown_estimate(prompt, node_id):
    """The prompt to save with the video: this node's inputs without what the graph carries for this run only (the
    shown time, the requested level, the chosen attention and the chosen model)."""
    node = prompt.get(str(node_id)) if isinstance(prompt, dict) else None
    if not isinstance(node, dict) or not any(key in (node.get('inputs') or {}) for key in GRAPH_ONLY_KEYS):
        return prompt
    inputs = {k: v for k, v in node['inputs'].items() if k not in GRAPH_ONLY_KEYS}
    return dict(prompt, **{str(node_id): dict(node, inputs=inputs)})


def validate_inputs(text, width, height, seconds, seed, continue_from='', frames=0, two_pass=True, preview=False,
                    refine_from='', base_steps=8, refine_steps=3, step_cache='none', upscale_factor='2',
                    allow_empty_prompt=False, upscale_from='', upscale_to='', fast_mode='none'):
    """True, or why the All-in-One node's widgets make no request (the text ComfyUI marks on the node). ComfyUI calls it
    through the node; FreeVideo's own service calls it on a request it is given (engine_prompt.py)."""
    from .comfy_continuation import optional_text
    from .input_error import InputError, message
    # step_cache and upscale_factor are taken as given: an older saved workflow puts '' there, and the run uses no
    # cache and the 2x upscale for a value that is not an option.
    refine_from = optional_text(refine_from)
    if optional_text(upscale_from):
        # The bridge reads the finished video's own request; the node's widgets do not apply.
        if optional_text(upscale_to) in (None, '', '4k', 'fast'):
            return True
        return message(InputError('upscale_to', 'Upscale size must be empty, 4k or fast'))
    try:
        options = request_options(continue_from, node_frames(frames))
        if fast_mode_option(fast_mode):
            from .fast_tier import bridge_steps
            two_pass, base_steps, refine_steps = bridge_steps(fast_mode, preview=preview is True,
                refine_from=refine_from, continue_from=options.get('continue_from'),
                step_cache=step_cache_option(step_cache).get('step_cache'),
                upscale_factor=upscale_option(upscale_factor).get('upscale_factor', 2))
            preview = False
        if options.get('continue_from'):
            # A continued part turns on two passes, but where one pass will do, and takes keyframes as pictures; only NVIDIA keeps its preview (execute).
            from .continuation import every_level, previews_supported
            if two_pass or not every_level():
                two_pass, base_steps, refine_steps = True, *part_steps(base_steps, refine_steps, step_cache)[:2]
            preview = two_pass and preview is True and previews_supported()
            options.update(two_pass=two_pass, preview=preview, refine_from=refine_from or None,
                           media=dict(first=False, last=False, conditioning_info=False))
        comfy_bridge.validate_request(text, width, height, seconds, seed, **options,
                                      allow_empty_prompt=allow_empty_prompt is True)
        if not refine_from:
            from .two_pass import validate_steps
            validate_steps(base_steps, refine_steps, two_pass)
            if preview and not two_pass:
                return message(InputError('preview', 'Preview first needs the faster second pass.'))
        comfy_bridge.installation(standing=True)        # a setup under way is waited for when its turn comes (run)
    except (OSError, ValueError, KeyError) as error:
        from .continuation import UNSUPPORTED
        if str(error).startswith(UNSUPPORTED):
            # A refusal of the whole route (device, refine) is not one input's fault: the run stops
            # at this node with the same guidance instead of marking every widget.
            return True
        return message(error)  # a str; it keeps the input it names (input_error) for the page's card
    return True


def clean_prompt(json_data):
    """POST /prompt hook: read Total frames before ComfyUI converts it.

    ComfyUI rejects '' or None for an integer input before validate_inputs runs, so the value is
    read here the same way the node reads it (node_frames): anything that is not a count the model
    makes follows Duration. The optional inputs an older workflow holds in a form the node refuses
    (workflow_repairs) fall back to their defaults and are noted for the diagnostic report. Links and
    other nodes are left as they are.
    """
    prompt = json_data.get('prompt') if isinstance(json_data, dict) else None
    repaired = []
    for node in prompt.values() if isinstance(prompt, dict) else ():
        inputs = node.get('inputs') if isinstance(node, dict) and node.get('class_type') == 'FreeVideoGenerate' else None
        if isinstance(inputs, dict) and 'frames' in inputs and not isinstance(inputs['frames'], list):
            frames = node_frames(inputs['frames'])
            if frames != inputs['frames'] or type(frames) is not type(inputs['frames']):
                logging.info('[FreeVideo] Total frames %r is not a frame count; the length follows Duration.',
                             str(inputs['frames'])[:40])
                inputs['frames'] = frames
        if isinstance(inputs, dict):
            repaired += workflow_repairs.repair_inputs(inputs)
    if repaired:
        logging.info('[FreeVideo] Optional inputs from an older workflow were reset to their defaults: %s.',
                     ', '.join(sorted(set(repaired))))
        try:
            workflow_repairs.record(comfy_bridge.installation_root(), 'request', repaired)
        except (OSError, ValueError) as error:
            logging.warning('[FreeVideo] Could not note the reset inputs: %s', error)
    return json_data


FIELDS = ('text', 'width', 'height', 'seconds', 'seed', 'first', 'last', 'references', 'loras', 'conditioning',
          'media', 'two_pass', 'force_regenerate', 'base_steps', 'refine_steps', 'preview', 'refine_from',
          'continue_from', 'frames', 'first_frame_reference', 'voice_reference', 'hide_tail', 'step_cache',
          'upscale_factor', 'allow_empty_prompt', 'chain', 'upscale_from', 'upscale_to', 'fast_mode',
          'shown_estimate', 'not_rewritten', 'requested_level', 'region_edit', 'attention', 'chosen_set',
          'model', 'model_lora', 'model_sparse', 'not_used', 'video_model', 'video_options', 'fps', 'step_rule')
# Inputs added after parts were first saved for the engine: a request without one reads its default.
LATER = {'upscale_from': '', 'upscale_to': '', 'fast_mode': 'none', 'shown_estimate': None, 'not_rewritten': False,
         'requested_level': None, 'region_edit': '', 'attention': '', 'chosen_set': '',
         'model': '', 'model_lora': '', 'model_sparse': None, 'not_used': None, 'video_model': '',
         'video_options': None, 'fps': None, 'step_rule': ''}


NO_REDRAW_ON_MAC = 'Redrawing an area is not available on Mac yet'


def region_request(value, borrowed=None):
    """The Redraw area request (region_video.parse) with its part resolved inside the output or input folder as a
    continued part's video is, or None when the request redraws nothing. `borrowed`: a plugin's request, whose files FreeVideo
    has checked and copied itself (plugin_video_engine); no other request may name a state to draw from."""
    from .comfy_continuation import optional_text, resolve_continue_from
    value = optional_text(value)
    if not value:
        return None
    from . import host
    from .region_video import parse
    if isinstance(value, str):
        import json
        try:
            value = json.loads(value)
        except ValueError as error:
            raise ValueError('The selection could not be read') from error
    if not isinstance(value, dict) or not isinstance(value.get('clip'), str):
        raise ValueError('The selection could not be read')
    if borrowed:
        return parse(value)
    if 'state' in value:
        raise ValueError('The selection could not be read')
    folders = host.folders()
    clip = resolve_continue_from(value['clip'], folders.get_output_directory(), folders.get_input_directory())
    return parse(dict(value, clip=str(clip)))


@contextmanager
def damage_noted(model, lora, stopped):
    """Around a video of a named model: when it ends on a file of that model that is not what was published, the file is noted
    (beside_install.mark_damaged), so the model counts as not here and that file is offered again. The failure is raised as it is."""
    try:
        yield
    except RuntimeError as error:
        if model and not stopped():
            try:
                from . import beside_install
                found = beside_install.mark_damaged(comfy_bridge.installation_root(), model, lora, str(error), stopped=stopped)
                if found:
                    logging.warning('[FreeVideo] Damaged or missing files of the chosen acceleration: %s. They can be downloaded again on the acceleration page.', ', '.join(found[:5]))
            except Exception as wrong:          # noqa: BLE001 - nothing is noted then: the video's own failure is what counts
                logging.warning('[FreeVideo] The files of the chosen acceleration could not be looked at: %s', type(wrong).__name__)
        raise


def run(inputs, host):
    """Make one video. inputs: the All-in-One node's inputs by name (refine_from and continue_from already read
    as text), plus chain (the part of a chain this run is, or None), shown_estimate (the time the page showed
    beside Generate, for the report only, or None), not_rewritten (a queued prompt rewrite was not made, so the
    result says the prompt is as written; a text is the reason), requested_level (the level the request names for itself, or None: it
    only names the work) attention (the attention chosen on the acceleration page, as tiers.attention reads it; '' for the
    engine's own choice), chosen_set (which choice of a set that was, '' for none), model and model_lora (the names of that
    set's model and its acceleration LoRA, '' for the installation's own model) and model_sparse (False: without the sparse
    attention that model brings) and step_rule (the plugin's file that takes each step of that set, '' for none). Returns dict(output, report, measured, summary, relative, output_root, reused)."""
    from . import accel_use, first_generation, setup_under_way
    first_generation.mark()             # a generation starts: Create stops offering its first-run example prompts
    if setup_under_way.wait(comfy_bridge.installation_root(), cancelled=lambda: host.cancel_requested(), publish=lambda row: host.publish(row)) and host.cancel_requested():
        host.publish({'label': 'Generation cancelled', 'phase': 'cancelled', 'overall': {'status': 'cancelled'}})
        raise InterruptProcessingException('Cancelled')
    # Set by plugin_video_engine only: a request read from a page or a file cannot have it (engine_chain.graph_inputs).
    borrowed = inputs.get('borrowed') or {}
    if borrowed.get('open'):
        from .video_open import run as opened
        return opened(borrowed, host)
    if own_video_model(inputs):
        from .video_part import run as made_by_its_own
        return made_by_its_own(inputs, host)
    # What was asked for, for the video's record: taken before a film's own model takes the place of the chosen one (settle),
    # and it stays so when the video is made without it.
    asked = accel_use.queued(inputs.get('requested_level'), inputs.get('attention') or '', inputs.get('chosen_set') or '')
    named = (asked[0], asked[2]) if accel_use.shown() else (None, '')
    chosen_one = bool(inputs.get('model')) and not inputs.get('continue_from') and not inputs.get('not_used')
    inputs, made_for, set_gone, second = accel_use.settle(inputs, lambda: host.output_root())      # asked for only where a set needs it
    if set_gone and chosen_one:
        from .levels import gone_at
        inputs = dict(inputs, not_used=gone_at(comfy_bridge.installation_root, asked[2]))
    (text, width, height, seconds, seed, first, last, references, loras, conditioning, media, two_pass,
     force_regenerate, base_steps, refine_steps, preview, refine_from, continue_from, frames, first_frame_reference,
     voice_reference, hide_tail, step_cache, upscale_factor, allow_empty_prompt, chain, upscale_from,
     upscale_to, fast_mode, shown_estimate,
     not_rewritten, requested_level, region_edit, attention, chosen_set, model,
     model_lora, model_sparse, not_used_of, _, _, _, step_rule, *_) = (inputs.get(key, LATER[key]) if key in LATER else inputs[key] for key in FIELDS)
    requested_level, attention, chosen_set = accel_use.queued(requested_level, attention, chosen_set)
    from .comfy_continuation import optional_text
    upscale_from = optional_text(upscale_from)
    upscale_to = optional_text(upscale_to) if upscale_from else None
    # The 4K size and the quick 1.5x size are made by a small frame-wise model beside whatever else is loaded (frame_upscale).
    frames_upscale = upscale_to in ('4k', 'fast')
    # The detailed step needs the work's saved request, 64-pixel sides and sound to its last picture; a video without one of
    # them that the quick size can still take is made the quick 1.5x size instead of being refused.
    detailed_instead = None
    if upscale_from and not frames_upscale:
        from .work_upscale import route
        upscale_to, detailed_instead = route(host.output_root(), upscale_from, upscale_to)
        frames_upscale = upscale_to in ('4k', 'fast')
    if upscale_from:
        # Upscaling a finished video is its own request: three refinement steps, no preview or continuation.
        two_pass, preview, base_steps, refine_steps, step_cache = True, False, 8, 3, 'none'
        refine_from = continue_from = ''
        frames = 0
    if sys.platform == 'darwin' and optional_text(region_edit):
        # Refused here, before any model is stopped or loaded.
        raise ValueError(NO_REDRAW_ON_MAC)
    region = region_request(region_edit, borrowed)
    if region is not None:
        # Redraw area: one full-size pass over the part's own video, nothing continued; removing writes no prompt.
        two_pass, preview, refine_from, continue_from, frames, fast_mode = False, False, '', '', 0, 'none'
        # As long as what is drawn (the engine reads it off the part itself): a length in rounded seconds can come out a step longer.
        from .region_video import probe
        seconds = probe(region)[1] / 24
        allow_empty_prompt = allow_empty_prompt is True or region['remove']
        if region['remove'] and region['start'] > 0:
            # Removing starts from keyframes the image model has cleaned: refused before anything loads without it.
            from .region_clean import NEEDS_IMAGE_MODEL, image_model_ready
            if not image_model_ready():
                raise ValueError(NEEDS_IMAGE_MODEL)
    options = request_options(continue_from, node_frames(frames))
    notes = []
    if options.get('continue_from') and chain is None and voice_reference is not True:
        # Continued on its own; a chain has already chosen for each of its parts (ComfyHost.continued).
        from .continued_voice import request_voice, sounds_left
        given = media
        text, media, voice_reference = request_voice(text, media)
        notes += sounds_left(given, media)
    if detailed_instead:
        from .work_upscale import FRAME_ROUTE
        notes.append(FRAME_ROUTE[detailed_instead][0])
    if fast_mode_option(fast_mode):
        # Refused here, before any model is stopped or loaded.
        from .fast_tier import bridge_steps
        two_pass, base_steps, refine_steps = bridge_steps(fast_mode, preview=preview is True, refine_from=refine_from,
            continue_from=options.get('continue_from'), upscale_from=upscale_from,
            step_cache=step_cache_option(step_cache).get('step_cache'),
            upscale_factor=upscale_option(upscale_factor).get('upscale_factor', 2),
            parts=chain.get('count', 1) if chain is not None else 1)
    in_parts = options.get('continue_from') or chain is not None and chain.get('count', 1) > 1
    if options.get('continue_from') and not two_pass and not (model or made_for) and (chain is None or chain.get('count', 1) == 1):
        from .continuation import every_level
        in_parts = not every_level() or accel_use.only_with_its_model(comfy_bridge.installation_root(), inputs)
    if in_parts:
        base_steps, refine_steps, step_cache, note = part_steps(base_steps, refine_steps, step_cache, made_for, second)
        if note:
            two_pass = True
            notes.append(note)
    if in_parts and not two_pass:
        # The first part too: the next one goes on from its small first pass, and all look alike.
        two_pass = True
        notes.append('Extending a video needs "Faster second pass", so it is on for this part.' if options.get('continue_from')
                     else 'Parts of a long video are made with "Faster second pass", so it is on for this part.')
    from .two_pass import level_steps, whole_person
    if two_pass and not (preview or in_parts or refine_from or upscale_from or model or fast_mode_option(fast_mode)) and whole_person(
            width, height, media.get('references') if isinstance(media, dict) else None, loras, base_steps=base_steps, refine_steps=refine_steps,
            step_cache=step_cache_option(step_cache).get('step_cache'), scale=upscale_option(upscale_factor).get('upscale_factor', 2)):
        two_pass = False
    any_first = bool(two_pass) and level_steps(None, base_steps) is not None and accel_use.any_first_pass(requested_level, model)
    made_for = level_steps(made_for, base_steps, any_first)
    if options.get('continue_from') and preview:
        from .continuation import previews_supported
        if not two_pass or not previews_supported():
            preview = False
            notes.append('An extended part is made in full, without stopping at the preview.')
    from .two_pass import validate_steps
    if not refine_from and not upscale_from:
        validate_steps(base_steps, refine_steps, two_pass)
    # An idle picture model stays when the planner places this video the same beside it; only a plain
    # text-to-video request is planned here, anything with media, a continuation or another model stops it as before.
    plain = not any((first, last, references, loras, conditioning, media, refine_from, upscale_from, model,
                     options.get('continue_from'), chain is not None and chain.get('count', 1) > 1))
    try:   # the image option must never keep a video from starting: without a plan the picture model stops
        video = dict(width=width, height=height, seconds=seconds, steps=base_steps, two_pass=two_pass,
                     refine=refine_steps, step_cache=step_cache_option(step_cache).get('step_cache'),
                     upscale=upscale_option(upscale_factor).get('upscale_factor', 2), **({'any_first': True} if any_first else {})) if plain else None
    except Exception as error:
        logging.warning('[FreeVideo] Could not plan the video beside the picture model: %s', error)
        video = None
    # A plain text-to-video request waits for a preload of its own video model under way instead of stopping it. The
    # fastest mode builds its engine with an adapter and no video decoder, never the model a plain preload holds: it
    # does not wait. Total frames alone (the creation panel and the Agent API send it with every video) still makes a
    # plain request; continuing another video does not.
    waits = not any((first, last, references, loras, conditioning, media, refine_from, upscale_from,
                     any(value for name, value in options.items() if name != 'frames'),
                     chain is not None and chain.get('count', 1) > 1, preview, hide_tail, frames_upscale,
                     first_frame_reference, voice_reference, fast_mode_option(fast_mode)))
    loading = []

    def waiting():
        # The page shows the existing model-loading stage while the video waits for the preload; it starts this
        # request, so the later steps continue it without resetting (and stay so if the video loads the model itself).
        loading.append(True)
        host.publish({'label': 'Loading the model', 'phase': 'load', 'timing_phase': 'load', 'new_request': True})
    wait = {}
    if waits:
        from . import video_warm
        wait = dict(join=video_warm.request_geometry(
            width, height, seconds, two_pass=two_pass, base_steps=base_steps, refine_steps=refine_steps,
            scale=upscale_option(upscale_factor).get('upscale_factor', 2), frames=options.get('frames'),
            made_for=made_for, own_points=accel_use.own_points(model, model_lora)), cancelled=host.cancel_requested, on_wait=waiting)
    if frames_upscale:
        # A frame-wise upscale stops only the idle compile and the warm-ups: pictures, prompt help, music and sound
        # separation keep their models.
        host.make_room(video, 'upscale')
    else:
        host.make_room(video, **wait)
        try:   # the picture worker keeps the card longer only for people who mostly make pictures
            from .image_gen.keep import note, path
            note('video', path(comfy_bridge.installation_root()))
        except Exception as error:
            logging.warning('[FreeVideo] Could not record the video for the picture worker: %s', error)
    from .comfy_media import continued, export
    from .encoder_prewarm import IDLE
    from .resident_process import OWNER
    prewarm = {}
    result_reused = [False]
    result_report = [None]
    total_steps = 1 if frames_upscale else refine_steps if upscale_from else base_steps + (refine_steps if two_pass and not preview else 0)
    if two_pass and not preview and not refine_from and not upscale_from:
        # A small canvas runs in one pass even with two-pass on.
        from .geometry import geometry
        from .two_pass import plan, sampling_canvas
        try:
            # Pre-encoded conditioning is tied to the requested canvas, so it is never rendered larger.
            sampled = sampling_canvas(geometry(width, height, seconds=seconds),
                                      conditioned=conditioning is not None)[0]
            total_steps = plan(sampled, True, base_steps=base_steps,
                               refine_steps=refine_steps, made_for=made_for)['total_steps']
        except ValueError:
            pass
    bar = host.progress_bar(total_steps)
    last_message = [None]
    last_count = [None]
    # Without FreeVideo's page scripts the nodes still generate; say why the
    # creative workspace is missing in ComfyUI's own node text.
    notice = host.page_notice()
    if notice:
        logging.warning('[FreeVideo] %s', notice)
        host.say(notice)
    if two_pass and not refine_from and not preview and not upscale_from:
        from .two_pass import one_pass_note
        step_note = one_pass_note(base_steps, made_for)
        if step_note:
            logging.warning('[FreeVideo] %s', step_note)
            notice = notice + '\n' + step_note if notice else step_note
    notice = notice + '\n' if notice else ''
    def said():
        return notice + ''.join(line + '\n' for line in notes)
    def progress(message):
        if message.get('report_id'):
            result_report[0] = message['report_id']
        if message.get('result_cache_hit'):
            result_reused[0] = True
        # The sampling label also serves terminal readers and can contain
        # a stage percentage. Native node text keeps only its step detail.
        label = 'Sampling' if message.get('phase') == 'sampling' else message.get('label') or 'Generating video'
        count = (message.get('done'), message.get('total'))
        if message.get('done') is not None and count != last_count[0]:
            bar.update_absolute(message['done'], message['total'])
            last_count[0] = count
        if message != last_message[0]:
            host.publish(message)
            detail = message.get('detail')
            host.say(said() + label + (' · ' + detail if detail else ''))
            last_message[0] = dict(message)
    def release():
        prewarm.update(host.hand_over())
    metadata, rewrite_report, graph = (host.request_metadata(refine_from, upscale_from) if upscale_from
                                       else host.request_metadata(refine_from))
    output_root = Path(borrowed.get('root') or host.output_root()).resolve()

    def kept(exported):
        if not options.get('continue_from'):
            return exported
        before = len(notes)
        result = continued(exported, notes, voice=voice_reference is True)
        if len(notes) > before:
            host.say(said().rstrip('\n'))
        return result
    for line in notes:
        logging.info('[FreeVideo] %s', line)
    if notes:
        host.say(said().rstrip('\n'))
    host.publish(dict(label='Preparing video', **({} if loading else {'new_request': True}),
                      **({'route_note': detailed_instead} if detailed_instead else {})))

    def exported_inputs(run, canvas):
        return kept(export(run, canvas, first=first, last=last, references=references,
                           loras=loras, conditioning=conditioning, assets=media,
                           continuing=bool(options.get('continue_from'))))
    # A text-only request may continue a stopped run of itself (stopped_run).
    from .stopped_run import text_only
    exported_inputs.text_only = text_only(first, last, references, loras, conditioning, media)
    try:
        from . import chosen_model, fast_fallback
        from .tiers import REFINE_STEPS, TIERS
        light = TIERS['light']
        # The launcher's set gave the steps too, or only the attention and the model under a level of the person's own: then that level,
        # Fast as well, is made again without it.
        # Steps for the LoRA of another model are no use to the installation's own: Light makes it then.
        from .two_pass import first_pass_steps
        steps_chosen = requested_level == 'acceleration' or first_pass_steps(made_for) != light['steps']
        chosen = steps_chosen or bool(attention or model)

        def with_light(reason):
            return lambda message: progress(dict(message, route_note=fast_fallback.notes(reason)[0]))

        def once(reason=None, off=None):
            # `reason`: why Light makes it. `off`: why the same level makes it without the chosen attention and model.
            why = reason or off
            with damage_noted(model if why is None else '', model_lora, lambda: host.cancel_requested()):
                return make(why, reason)

        def make(why, reason):
            return comfy_bridge.generate(text, width, height, seconds, seed, output_root,
                metadata=metadata.get('workflow', metadata), progress=progress if why is None else with_light(why),
                two_pass=two_pass if reason is None else light['two_pass'],
                prompt_rewrite_report=rewrite_report,
                encoder_prewarm=prewarm, force_regenerate=force_regenerate,
                base_steps=base_steps if reason is None else light['steps'],
                refine_steps=refine_steps if reason is None else REFINE_STEPS, comfy_metadata=graph,
                preview=bool(preview), refine_from=refine_from or None,
                interrupted=host.interrupted, release_models=release,
                export_inputs=exported_inputs,
                **options,
                # Only a part that continues another can use it; other requests keep the existing bridge call.
                **({'first_frame_reference': True} if first_frame_reference is True and options.get('continue_from') else {}),
                **({'voice_reference': True} if voice_reference is True and options.get('continue_from') else {}),
                **({'hide_tail': True} if hide_tail is True else {}),
                **({'allow_empty_prompt': True} if allow_empty_prompt is True else {}),
                **({'upscale_from': upscale_from} if upscale_from else {}),
                **({'upscale_to': upscale_to} if frames_upscale else {}),
                **({'region_edit': region} if region is not None else {}),
                **(step_cache_option(step_cache) if reason is None or not steps_chosen else {}),
                **({'attention': attention} if attention and why is None else {}),
                **({'step_rule': step_rule} if step_rule and why is None and reason is None else {}),
                **({'model': model, 'model_lora': model_lora} if model and why is None else {}),
                **({'model_sparse': False} if model and model_sparse is False and why is None else {}),
                **({'chosen': named} if named[0] or named[1] else {}),
                **({'not_used': not_used_of} if not_used_of else {}),
                **({'any_first': True} if any_first and reason is None else {}),
                **(upscale_option(upscale_factor) if reason is None or not steps_chosen else {}),
                **(fast_mode_option(fast_mode) if reason is None else {}),
                **({'after_fast': why} if why is not None else {}),
                **({'shown_estimate': shown_estimate} if shown_estimate and why is None else {}),
                # A part an earlier attempt stopped making goes on from its run folder (chain_runner keeps it).
                **({'resume_run': chain['resume_run']} if chain is not None and chain.get('resume_run') else {}),
                **({'report_extra': {'chain': report_fields(chain)}} if chain is not None else {}))
        def without_set(reason):
            if steps_chosen:
                return once(reason), None
            if not fast_mode_option(fast_mode):
                return once(off=reason), None
            return fast_fallback.make(lambda why: once(why, off=reason), cancelled=host.cancel_requested, queued=host.queued)
        if set_gone:                # its files were deleted while the video waited: nothing was tried, and no failure of the set
            try:
                output, light_used = without_set(fast_fallback.SET_GONE)
                light_used = light_used or fast_fallback.notes(fast_fallback.SET_GONE)[1]
            finally:
                fast_fallback.ROW.passed(host.queued())
        elif chosen:
            root = comfy_bridge.installation_root()
            try:
                output, light_used = fast_fallback.make_set(
                    once, without_set, keeps_level=not steps_chosen,
                    given_up=accel_use.given_up(root, chosen_set), gone=lambda: not accel_use.there(root, model, model_lora),
                    cancelled=host.cancel_requested, ended=lambda failed: accel_use.ended(root, chosen_set, failed))
            finally:
                fast_fallback.ROW.passed(host.queued())
        elif fast_mode_option(fast_mode):
            output, light_used = fast_fallback.make(once, cancelled=host.cancel_requested, queued=host.queued)
        else:
            try:
                output, light_used = once(), None
            finally:
                fast_fallback.ROW.passed(host.queued())
        relative = output.relative_to(output_root)
        if not output.is_file():   # as ComfyUI's preview would have found, inside this try
            raise FileNotFoundError(output)
        report = output.with_suffix('.request.json').read_text(encoding='utf-8')
        import json
        measured = json.loads(report)
        from .comfy_assets import output_summary
        summary = output_summary(measured, relative)
        if 'continuation' in summary and options.get('frames'):
            summary['continuation']['requested_frames'] = options['frames']
        summary['result_cache_hit'] = result_reused[0]
        if not_rewritten:
            summary['enhance_fallback'] = not_rewritten if isinstance(not_rewritten, str) else 'not_rewritten'
        if detailed_instead:
            summary['upscale_route'] = detailed_instead
        if light_used:
            summary['level_note'] = light_used
        from .comfy_progress import REPORTS
        known = REPORTS.tokens(output_root).get(relative.as_posix().removeprefix('FreeVideo/'))
        if known:
            summary['report_id'] = known
    except BaseException as error:
        from .resident_process import OWNER
        OWNER.finished()
        cancelled = isinstance(error, KeyboardInterrupt) or type(error).__name__ in ('InterruptProcessingException', 'CancelledError')
        phase = 'cancelled' if cancelled else 'failed'
        host.publish({'label': 'Generation cancelled' if cancelled else 'Generation stopped',
                      'phase': phase, 'overall': {'status': phase},
                      **({'memory_stop': error.memory_stop} if not cancelled and isinstance(getattr(error, 'memory_stop', None), dict) else {})})
        raise
    host.publish({'label': 'Reused previous result' if result_reused[0] else 'Video saved', 'phase': 'complete',
                  **({'route_note': detailed_instead or summary['level_note']} if detailed_instead or summary.get('level_note') else {}),
                  'overall': {'status': 'complete', 'fraction': 1.}, 'result': summary})
    from .comfy_library import thumbnail_later
    thumbnail_later(output_root, relative)
    host.chain_finished(chain, relative.as_posix(), result_report[0], measured.get('continuation'))
    from .encoder_prewarm import warm_target
    target = None if borrowed else warm_target(measured)      # a plugin's run: its folder goes with it
    from .resident_process import OWNER
    busy = host.busy
    # A finished request keeps the models for the next one while memory is ample;
    # a failed one, a tight host or another program's growth gives it back at once.
    queued = host.queued()
    next_part = 'queued' if queued else ('continuing' if chain is not None and chain.get('index', 0) + 1 < chain.get('count', 0)
                                           or chain is None and options.get('continue_from') else None)
    try:
        gpu = comfy_bridge.installation()[1].get('gpu_uuid')
    except (OSError, ValueError, KeyError, TypeError):
        gpu = None
    try:
        admission = json.loads(output.with_suffix('.engine.json').read_text(encoding='utf-8')).get('resident_admission')
    except (OSError, ValueError, AttributeError):
        admission = None
    kept = OWNER.finished(next_part=next_part, gpu=gpu, warm=True, decisions=admission, agent=host.agent_client())
    from .comfy_environment import executor_device
    if target and not result_reused[0] and not executor_device():
        warmed = host.warm_notifier()   # who to tell is fixed now, not when the warm-up ends
        try:
            purpose, path = target
            if purpose == 'upscale':
                IDLE.schedule(path, output.with_suffix('.prewarm.json'),
                              ram_budget=measured.get('profile', {}).get('inference_ram_budget_gb', 0) * 1e9,
                              busy=busy, notify=warmed, purpose='upscale')
            elif (isinstance(kept, dict) and kept.get('action') == 'kept' and next_part is None
                    and usage_habit.dominant((usage_habit.load() or {}).get('recent')) == 'prompt'):
                # Prompts change often: place the encoder on the card while the kept worker
                # idles. It yields to any new task, and only what fits free memory is placed.
                root, machine = comfy_bridge.installation()
                environment = comfy_bridge.engine_environment(root, comfy_bridge.source_root())
                environment.update(FREEVIDEO_HOME=str(root), PYTHONPATH=str(comfy_bridge.source_root()))
                OWNER.warm_encoder(output, machine['python'], environment, busy=busy, notify=warmed)
            else:
                IDLE.schedule(path, output.with_suffix('.prewarm.json'),
                              ram_budget=measured.get('profile', {}).get('inference_ram_budget_gb', 0) * 1e9,
                              busy=busy, notify=warmed)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            pass  # A saved video remains successful if idle warming cannot start.
    return dict(output=output, report=report, measured=measured, summary=summary, relative=relative,
                output_root=output_root, reused=result_reused[0])


def make_room(server, video, kind='video', **wait):
    """Make room on the GPU for a video through the GPU steward: the idle compile, warm-ups, the prompt and picture
    models' starts, music and sound separation stop (server is what those services hang off). video is the planned
    request when an idle picture model may stay beside it, else None; kind 'upscale' (the 4K upscale) stops only the
    idle compile and the warm-ups. wait: join, cancelled and on_wait for the warm-up's stop. Both hosts call it."""
    from .steward import STEWARD
    # Returns once they gave the GPU and the engine lease back.
    STEWARD.make_room(kind, server=server, video=video, **wait)
