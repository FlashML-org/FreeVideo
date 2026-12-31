"""Old work back into a request: a FreeVideo graph from ComfyUI read as a generate request.

The inverse of spec.comfy_prompt. It reads what an old workflow file or a video's `prompt`/`workflow` tags hold:
the API prompt ComfyUI ran (exact inputs), else the workflow as the page saved it (values by widget position). The
generator's own inputs, its FreeVideoMedia and FreeVideoLoRAStack nodes, and LoadImage pictures are understood;
a generator fed by any other node (a community node, say) is not guessed at: the caller says to open it in ComfyUI.
"""
import json
from pathlib import Path

from . import schema as contract
from .spec import FAST_MODE, QUALITY, SpecError, fail, said_as_made, sampling
from ..default_prompt import DEFAULT_PROMPT
from ..workflow_repairs import repair_inputs

GENERATOR = 'FreeVideoGenerate'
# Today's FreeVideoGenerate widgets in order, as a saved workflow holds them: a control_after_generate after the seed,
# then the page's three panel values after the last widget. An older save is read by the same positions (as the page
# does), and workflow_repairs resets what lands on a newer widget. tests/test_spec_from_comfy.py keeps this equal to
# the node. Kept here only: nothing else reads a workflow by position.
WIDGETS = ('text', 'width', 'height', 'seconds', 'seed', 'control_after_generate', 'two_pass', 'base_steps',
           'refine_steps', 'force_regenerate', 'preview', 'refine_from', 'continue_from', 'frames',
           'first_frame_reference', 'voice_reference', 'hide_tail', 'step_cache', 'upscale_factor', 'allow_empty_prompt',
           'upscale_from', 'upscale_to', 'fast_mode')
# What ComfyUI gives each of those widgets when a save holds fewer of them (an older save, or the bundled template,
# which keeps only the first seven): the node's own defaults, as it loads such a save. Kept equal to the node by
# tests/test_spec_from_comfy.py, as WIDGETS is.
WIDGET_DEFAULTS = dict(text=DEFAULT_PROMPT, width=1344, height=768, seconds=10., seed=2026090903, control_after_generate='randomize',
                       two_pass=True, base_steps=8, refine_steps=3, force_regenerate=False, preview=False, refine_from='',
                       continue_from='', frames=0, first_frame_reference=False, voice_reference=False, hide_tail=False,
                       step_cache='none', upscale_factor='2', allow_empty_prompt=False, upscale_from='', upscale_to='',
                       fast_mode='none')
MEDIA_WIDGETS = ('assets', 'audio_use')
LORA_WIDGETS = ('adapters',)
IMAGE_WIDGETS = ('image',)
PRIMITIVES = {'PrimitiveNode', 'PrimitiveString', 'PrimitiveStringMultiline', 'PrimitiveInt', 'PrimitiveFloat',
              'PrimitiveBoolean'}
# Changes whenever what a request or its notes hold for the same graph changes; every result carries it.
FROM_COMFY_VERSION = 4
OPEN_IN_COMFY = ('This file was made with a custom workflow, so FreeVideo cannot restore its settings.',
                 '这个文件是用自定义工作流生成的，FreeVideo 无法还原它的设置。')


class OpenInComfy(SpecError):
    """The graph needs ComfyUI: `nodes` names what FreeVideo could not read."""
    def __init__(self, nodes):
        super().__init__(contract.diagnostic('/', OPEN_IN_COMFY[0], None))
        self.nodes = sorted(set(nodes))
        self.message_zh = OPEN_IN_COMFY[1]


def _link(value):
    return isinstance(value, list) and len(value) == 2 and isinstance(value[0], (str, int))


def api_graph(source):
    """{id: {class_type, inputs}} from an API prompt, a saved workflow, or a video's {prompt, workflow} tags."""
    if isinstance(source, str):
        source = json.loads(source)
    if not isinstance(source, dict):
        fail('/', 'a ComfyUI prompt or workflow (a JSON object)')
    if isinstance(source.get('prompt'), (dict, str)) and source['prompt']:
        return api_graph(source['prompt'])
    if isinstance(source.get('workflow'), (dict, str)) and source['workflow']:
        return api_graph(source['workflow'])
    if isinstance(source.get('nodes'), list):
        return _from_workflow(source)
    if source and all(isinstance(node, dict) and 'class_type' in node for node in source.values()):
        return {str(key): node for key, node in source.items()}
    fail('/', 'a ComfyUI prompt or workflow with a FreeVideo Generate node')


def _from_workflow(workflow):
    # links: [id, from_node, from_slot, to_node, to_slot, type]
    links = {row[0]: [str(row[1]), row[2]] for row in workflow.get('links') or [] if isinstance(row, list) and len(row) >= 3}
    graph = {}
    for node in workflow['nodes']:
        kind, values = node.get('type'), node.get('widgets_values')
        names = {GENERATOR: WIDGETS, 'FreeVideoMedia': MEDIA_WIDGETS, 'FreeVideoLoRAStack': LORA_WIDGETS,
                 'LoadImage': IMAGE_WIDGETS}.get(kind)
        inputs = {}
        if kind == GENERATOR and isinstance(values, list) and len(values) < len(WIDGETS):
            # The widgets after the last one saved hold what ComfyUI gives them on load: the node's defaults.
            values = list(values) + [WIDGET_DEFAULTS[name] for name in WIDGETS[len(values):]]
        elif kind == GENERATOR and isinstance(values, dict):
            values = {**{k: v for k, v in WIDGET_DEFAULTS.items() if k != 'control_after_generate'}, **values}
        if isinstance(values, list):
            if names:
                inputs.update((name, value) for name, value in zip(names, values) if name != 'control_after_generate')
            elif kind in PRIMITIVES and values:
                inputs['value'] = values[0]
        elif isinstance(values, dict):
            inputs.update(values)
        for slot in node.get('inputs') or []:
            if isinstance(slot, dict) and slot.get('link') in links:
                inputs[slot.get('name')] = links[slot['link']]
        graph[str(node.get('id'))] = {'class_type': kind, 'inputs': inputs}
    return graph


def _properties(source):
    """{node id: properties} of the saved workflow a source holds (a workflow file, or a video's workflow tag).

    The API prompt ComfyUI ran has no properties; its node ids are the workflow's, so both name the same nodes."""
    if isinstance(source, str):
        try:
            source = json.loads(source)
        except ValueError:
            return {}
    if not isinstance(source, dict):
        return {}
    workflow = source.get('workflow') if 'workflow' in source else source
    if isinstance(workflow, str):
        try:
            workflow = json.loads(workflow)
        except ValueError:
            return {}
    if not isinstance(workflow, dict) or not isinstance(workflow.get('nodes'), list):
        return {}
    return {str(node.get('id')): node['properties'] for node in workflow['nodes']
            if isinstance(node, dict) and isinstance(node.get('properties'), dict)}


def _text(value):
    return value if isinstance(value, str) and value else None


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _page_notes(generator, media, prompt):
    """What the page kept on the nodes (node properties) that a generate request has no field for, as notes.

    A property of a shape the page never wrote is noted as unreadable, never guessed at. The request itself is built
    from the generator's values alone: these notes say where it differs from what the page would have made."""
    notes, unreadable = [], []
    versions = generator.get('freevideo_prompt_versions')
    if isinstance(versions, dict) and isinstance(versions.get('original'), str) and isinstance(versions.get('rewritten'), str):
        # The text box holds the selected version (the request's prompt); the other one is kept here.
        selected = 'rewritten' if versions.get('selected') == 'rewritten' and versions.get('useOriginal') is not True else 'original'
        note = dict(selected=selected, original=versions['original'], rewritten=versions['rewritten'],
                    enhance=versions.get('enabled') is True)
        # A rewrite shown in short goes in its full sections while the box still holds that short text.
        sections = _text(versions.get('model' if selected == 'rewritten' else 'originalModel'))
        if sections and versions[selected] == prompt:
            note['sections'] = sections
        # The page keeps this on every generator; with no rewrite and the box as it says, there is nothing else to keep.
        if note['enhance'] or note['rewritten'] or sections or versions[selected] != prompt:
            notes.append(dict(prompt_versions=note))
    elif versions is not None:
        unreadable.append('freevideo_prompt_versions')

    swap = media.get('freevideo_replace_person')
    if isinstance(swap, dict):
        if swap.get('on') is True:
            people = swap.get('people') if isinstance(swap.get('people'), list) else [swap.get('person')]
            source = swap.get('source') if isinstance(swap.get('source'), dict) else {}
            notes.append(dict(replace_person=dict(
                people=[row['file'] for row in people if isinstance(row, dict) and _text(row.get('file'))][:2],
                source=_text(source.get('file')), keep_sound=swap.get('keepSound') is True and source.get('audio') is True)))
    elif swap is not None:
        unreadable.append('freevideo_replace_person')

    extend = generator.get('freevideo_extend')
    if isinstance(extend, dict) and isinstance(extend.get('source'), dict):
        notes.append(dict(extend=dict(video=_text(extend['source'].get('video')), work=_text(extend['source'].get('id')))))
    elif extend is not None:
        unreadable.append('freevideo_extend')
    chain = generator.get('freevideo_chain')
    if isinstance(chain, dict) and _text(chain.get('id')):
        notes.append(dict(chain=dict(id=chain['id'])))
    elif chain is not None:
        unreadable.append('freevideo_chain')

    # Length: the box holds at most 60 s; a longer video, one run or several parts, is the page's own plan.
    length = {}
    for key, name, read in (('seconds', 'freevideo_seconds', _number), ('single', 'freevideo_single', lambda v: v if isinstance(v, bool) else None),
                            ('block_seconds', 'freevideo_block_seconds', _number), ('seconds_before_audio', 'freevideo_seconds_before_audio', _number)):
        if name in generator:
            value = read(generator[name])
            if value is None:
                unreadable.append(name)
            else:
                length[key] = value
    if length:
        notes.append(dict(length=length))

    batch = {}
    for key, name, read in (('run_mode', 'freevideo_run_mode', lambda v: v if v in ('single', 'batch', 'loop') else None),
                            ('count', 'freevideo_batch_count', lambda v: v if isinstance(v, int) and not isinstance(v, bool) else None),
                            ('lines', 'freevideo_batch_lines', lambda v: v if isinstance(v, bool) else None)):
        if name in generator:
            value = read(generator[name])
            if value is None:
                unreadable.append(name)
            else:
                batch[key] = value
    if batch:
        notes.append(dict(batch=batch))

    # The size buttons: the request keeps the exact width and height; these only choose a button again.
    layout = {}
    if 'freevideo_aspect' in generator:
        if isinstance(generator['freevideo_aspect'], str):
            layout['aspect'] = generator['freevideo_aspect']
        else:
            unreadable.append('freevideo_aspect')
    if 'freevideo_pixels' in generator:
        if _number(generator['freevideo_pixels']) is not None:
            layout['megapixels'] = generator['freevideo_pixels']
        else:
            unreadable.append('freevideo_pixels')
    if layout:
        notes.append(dict(layout=layout))
    if unreadable:
        notes.append(dict(unreadable=unreadable))
    return notes


def _value(graph, value, strange):
    """A literal, or the value of a primitive it is linked to; anything else is noted as unreadable."""
    if not _link(value):
        return value
    node = graph.get(str(value[0])) or {}
    if node.get('class_type') in PRIMITIVES and 'value' in node.get('inputs', {}):
        return node['inputs']['value']
    strange.append(node.get('class_type') or 'missing node')
    return None


def _rows(text):
    try:
        rows = json.loads(text) if isinstance(text, str) and text.strip() else text or []
    except ValueError:
        return []
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _picture(graph, link, strange):
    """The file a LoadImage names; '' when it names none (listed as missing), None for any other node."""
    node = graph.get(str(link[0])) or {}
    if node.get('class_type') == 'LoadImage':
        image = node['inputs'].get('image')
        return image if isinstance(image, str) and image else ''
    strange.append(node.get('class_type') or 'missing node')
    return None


def _quality(two_pass, base, refine, cache, factor):
    """The level whose own plan this is, else None (the steps are sent as they are).

    The preview of an earlier version names no upscale factor, so levels that differ only in it read as the first of
    them, and that is how such a preview was sampled."""
    for name in QUALITY:
        planned = sampling({'quality': name}, ours=True)
        if (planned['two_pass'], planned['base_steps'], planned['refine_steps'], planned.get('step_cache'),
                planned.get('upscale_factor', 2)) == (two_pass, base, refine, cache, factor):
            return name
    return None


def _strip_triggers(prompt, loras):
    """comfy_prompt puts each LoRA's trigger words in front of the prompt; the request holds the prompt without them."""
    try:
        from ..lora_triggers import get_trigger_words
    except Exception:  # noqa: BLE001 - no LoRA folders here: nothing was added
        return prompt
    for row in reversed(loras):
        if not row.get('enabled', True) or row.get('strength', 1.) == 0:
            continue
        try:
            words = get_trigger_words(row['name'])
        except Exception:  # noqa: BLE001 - an unreadable LoRA added nothing either
            words = ''
        if words and prompt.startswith(words + ', '):
            prompt = prompt[len(words) + 2:]
        elif words and prompt == words:
            prompt = ''
    return prompt


def _video_switches(row, item, own_model=False):
    """What of a reference video the model follows (depth only, lines only) and whether its sound is used, copied from
    a media row onto the request's reference. Off is not written."""
    from ..comfy_assets import EXTENSIONS
    if Path(row['file']).suffix.lower() not in EXTENSIONS['video']:
        return
    followed = next((key for key in ('depth', 'lines') if row.get(key) is True), None)
    if followed:
        item[followed] = True
        item.pop('early_steps', None)   # the switch itself means the first three steps
    if row.get('voice_only') is not True and (row.get('sound') is False or own_model and row.get('sound') is True):
        item['sound'] = row['sound']        # another model than H3 may use it only when that is said (video_models)


def from_comfy(source, *, resolve=None):
    """A generate request from a FreeVideo graph (API prompt, saved workflow, or a video's tags).

    resolve(file) -> media reference or None: how a picture in ComfyUI's input folder comes in (the caller imports it
    into the library by its hash); None marks it missing. Without it the file name is kept as it is.

    Returns dict(request, missing, repaired, notes, version): notes also hold what the saved workflow's node
    properties keep that a request has no field for (_page_notes); version is FROM_COMFY_VERSION. Raises OpenInComfy when the generator is fed by a node FreeVideo
    cannot read, SpecError when there is no single generator."""
    graph = api_graph(source)
    generators = [key for key, node in graph.items() if node.get('class_type') == GENERATOR]
    if len(generators) != 1:
        fail('/', 'one FreeVideo Generate node (found %d)' % len(generators))
    inputs = dict(graph[generators[0]].get('inputs') or {})
    strange, missing, notes, guides = [], [], [], []
    literal = {name: _value(graph, value, strange) for name, value in inputs.items()
               if name not in ('media', 'loras', 'first', 'last', 'conditioning')}
    repaired = repair_inputs(literal)
    own_model = literal.get('video_model') not in (None, '', 'h3')

    def media_ref(file, role):
        ref = resolve(file) if resolve else {'file': file}
        if ref is None:
            missing.append(dict(file=file, role=role))
        return ref

    media, middle, references = {}, [], []
    for role in ('first', 'last'):
        if _link(inputs.get(role)):
            file = _picture(graph, inputs[role], strange)
            if file == '':
                missing.append(dict(file=None, role=role))
            elif file and (ref := media_ref(file, role)) is not None:
                media[role] = ref
    if _link(inputs.get('media')):
        node = graph.get(str(inputs['media'][0])) or {}
        if node.get('class_type') != 'FreeVideoMedia':
            strange.append(node.get('class_type') or 'missing node')
        else:
            media_inputs = node.get('inputs', {})
            for role in ('first', 'last'):
                if _link(media_inputs.get(role)):
                    file = _picture(graph, media_inputs[role], strange)
                    if file == '':
                        missing.append(dict(file=None, role=role))
                    elif file and (ref := media_ref(file, role)) is not None:
                        media.setdefault(role, ref)
            if _link(media_inputs.get('reference_audio')):
                strange.append((graph.get(str(media_inputs['reference_audio'][0])) or {}).get('class_type') or 'missing node')
            for row in _rows(_value(graph, media_inputs.get('assets'), strange)):
                if row.get('enabled') is False:
                    continue
                if not isinstance(row.get('file'), str) or not row['file']:
                    # A row that names no file is listed, not dropped.
                    missing.append(dict(file=None, role=row.get('role') or 'reference'))
                    continue
                ref = media_ref(row['file'], row.get('role') or 'reference')
                if ref is None:
                    continue
                role = row.get('role')
                if role in ('first', 'last'):
                    media.setdefault(role, ref)
                elif role == 'middle':
                    middle.append(dict(ref, at=row.get('seconds', row.get('at', 0))))
                elif row.get('guide') is True:
                    # The source video of Replace person: a request has no field for it, so it is noted, not referenced.
                    guides.append(dict(replace_person=dict(source=row['file'], keep_sound=row.get('keep_source_audio') is True)))
                else:
                    item = dict(ref, **{k: row[k] for k in ('early_steps', 'voice_only', 'use', 'range', 'start') if k in row})
                    _video_switches(row, item, own_model)
                    references.append(item)
    if middle:
        media['middle'] = middle
    if references:
        media['references'] = references

    stacks, seen, link = [], set(), inputs.get('loras')
    while _link(link) and str(link[0]) not in seen:
        seen.add(str(link[0]))
        node = graph.get(str(link[0])) or {}
        if node.get('class_type') != 'FreeVideoLoRAStack':
            strange.append(node.get('class_type') or 'missing node')
            break
        stack = node.get('inputs', {})
        stacks.append([dict(name=row['name'], strength=float(row['strength']) if isinstance(row.get('strength'), (int, float)) and not isinstance(row.get('strength'), bool) else 1.)
                 for row in _rows(_value(graph, stack.get('adapters'), strange))
                 if row.get('enabled', True) and isinstance(row.get('name'), str)])
        link = next((stack[k] for k in ('loras', 'previous', 'stack') if _link(stack.get(k))), None)
    loras = [row for rows in reversed(stacks) for row in rows]     # the last node of the line was put on first
    if _link(inputs.get('conditioning')):
        strange.append((graph.get(str(inputs['conditioning'][0])) or {}).get('class_type') or 'missing node')
    if strange:
        raise OpenInComfy(strange)

    for name in ('width', 'height', 'seconds', 'seed'):
        value = literal.get(name)
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            fail('/' + name, 'the generator\'s %s as a number' % name)
    request = dict(kind='generate', prompt=_strip_triggers(str(literal.get('text') or ''), loras),
                   width=literal['width'], height=literal['height'], seconds=float(literal['seconds']), seed=literal['seed'])
    for flag in ('preview', 'force_regenerate', 'first_frame_reference'):
        if literal.get(flag) is True:
            request[flag] = True
    two_pass, base, refine = bool(literal.get('two_pass', True)), literal.get('base_steps'), literal.get('refine_steps')
    cache = literal.get('step_cache') if literal.get('step_cache') not in (None, '', 'none') else None
    factor = float(literal['upscale_factor']) if literal.get('upscale_factor') not in (None, '', '2') else 2
    factor = int(factor) if factor == int(factor) else factor
    fast = literal.get('fast_mode') == FAST_MODE
    # The fastest level runs its own steps, whatever the graph's step widgets say (fast_tier.bridge_steps).
    level = contract.FAST if fast else _quality(two_pass, base, refine, cache, factor)
    if fast:
        request.pop('preview', None)   # one pass: it has no preview, and a request with both is refused
    if own_model:
        # Made with another model than H3: that one again, with its steps and its rate (video_request).
        request.update(video_model=literal['video_model'], sampling=dict(base_steps=base), **({'fps': literal['fps']} if literal.get('fps') else {}))
    elif level:
        request.update(said_as_made(level))
    else:
        # The step cache and the upscale factor of no level's plan go back beside the steps, under the names a request
        # has for them (a value the node does not know was put right above, repair_inputs).
        request['sampling'] = dict(two_pass=two_pass, base_steps=base, refine_steps=refine, **({'step_cache': cache} if cache else {}),
                                   **({'upscale_factor': factor} if factor != 2 and two_pass else {}))
    if media:
        request['media'] = media
    if loras:
        request['loras'] = loras
    # A file path the request cannot name: the caller (the chain records' reader) decides what it becomes.
    for name in ('continue_from', 'refine_from'):
        if isinstance(literal.get(name), str) and literal[name]:
            notes.append({name: literal[name]})
    if literal.get('frames'):
        notes.append(dict(frames=literal['frames']))
    # A setting a generate request has no field for: an upscale of a finished video.
    if isinstance(literal.get('upscale_from'), str) and literal['upscale_from']:
        notes.append(dict(upscale_from=literal['upscale_from'], upscale_to=literal.get('upscale_to') or ''))
    properties = _properties(source)
    media_node = str(inputs['media'][0]) if _link(inputs.get('media')) else None
    page = _page_notes(properties.get(generators[0], {}), properties.get(media_node, {}) if media_node else {}, request['prompt'])
    # The page's own Replace person state says more than the rows it sent (the people too): one note, not two.
    notes += page + ([] if any('replace_person' in note for note in page) else guides)
    contract.validate_job(request, local=True)
    return dict(request=request, missing=missing, repaired=repaired, notes=notes, version=FROM_COMFY_VERSION)
