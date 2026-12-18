"""Runs started in the ComfyUI canvas, recorded as tasks.

While ComfyUI still runs generations (step one of leaving it), the All-in-One node cannot hand its work to the
task interface and wait: the task would run through the same ComfyUI queue the node is holding. So a run the
person starts in the canvas keeps running in the node, and is recorded in the task store instead (origin
"comfy"): it is listed with every other task, kept on disk, cancelled by its own id, and its request is saved
as a request document with named fields, not as widget positions. A graph the task store dispatched itself
(Agent, chains, task submissions) is already a task and is not recorded twice.

Nothing here changes what the node generates; a failure to record is logged and never stops the run.
"""
import logging
import math

from .comfy_waiting import view_label
from .model import CANVAS_CLIENT, VERSION

log = logging.getLogger(__name__)

# The node's named inputs that a request document keeps, under the Agent API v1 field names. The prompt is
# left out: it is stored once, with the work it made (privacy rule), not again in the task store.
FIELDS = (('width', 'width'), ('height', 'height'), ('seconds', 'seconds'), ('seed', 'seed'),
          ('two_pass', 'two_pass'), ('base_steps', 'base_steps'), ('refine_steps', 'refine_steps'),
          ('preview', 'preview'), ('step_cache', 'step_cache'), ('first_frame_reference', 'first_frame_reference'))
# Inputs that arrive as ComfyUI sockets (pictures, videos, sounds, LoRA stacks, conditioning): the document
# names which were connected; the files themselves stay where the canvas put them.
SOCKETS = ('first', 'last', 'references', 'loras', 'conditioning', 'media')


def _plain(value):
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    return None


def document(inputs):
    """The request document (version 1) of one canvas run, from the node's inputs by name."""
    refine_from = inputs.get('refine_from') or ''
    if refine_from:
        return dict(v=VERSION, kind='refine', params=dict(work=refine_from), options=dict(cache='reuse'))
    params = {name: _plain(inputs.get(key)) for key, name in FIELDS if key in inputs}
    factor = inputs.get('upscale_factor')
    if factor not in (None, '', '2', 2):
        try:
            params['upscale_factor'] = float(factor)
        except (TypeError, ValueError):
            pass
    connected = [name for name in SOCKETS if inputs.get(name) is not None]
    if connected:
        params['canvas_inputs'] = connected
    cache = 'refresh' if inputs.get('force_regenerate') else 'reuse'
    return dict(v=VERSION, kind='video', params=params, options=dict(cache=cache))


def spec(request, label=None):
    """What the task store shows for the run: the document's fields, read only, never submitted. label: the view it
    came from (comfy_waiting.view_label)."""
    params = request['params']
    if request['kind'] == 'refine':
        return dict(kind='generate', label=label, refine_from=params['work'], request=request)
    value = dict(kind='generate', label=label, request=request,
                 text='', two_pass=params.get('two_pass', True),
                 preview=params.get('preview', False))
    for key in ('width', 'height', 'seconds', 'seed', 'base_steps', 'refine_steps'):
        if params.get(key) is not None:
            value[key] = params[key]
    return value


def dispatched(extra_pnginfo):
    """Whether the task store sent this graph itself (its graphs carry the job in the workflow metadata)."""
    return isinstance(extra_pnginfo, dict) and isinstance(extra_pnginfo.get('freevideo_agent'), dict)


def record(server, node, inputs, *, extra_pnginfo=None, in_chain=False, prompt_id=None):
    """The task id of this canvas run, recording it first; None when there is nothing to record.

    server is ComfyUI's PromptServer, or FreeVideo's own page service, which names the run (prompt_id: its /prompt
    id; ComfyUI's is the one it is executing). Only a server with the task interface on keeps a task store."""
    try:
        tasks = getattr(server, '_freevideo_tasks', None)
        prompt_id = prompt_id if prompt_id is not None else getattr(server, 'last_prompt_id', None)
        if tasks is None or in_chain or dispatched(extra_pnginfo) or not isinstance(prompt_id, str):
            return None
        # Named by the view it came from (the Create panel says so in extra_pnginfo), as while it waited.
        label = view_label(dict(extra_pnginfo=extra_pnginfo))
        row = tasks.jobs.adopt(prompt_id, str(node), spec(document(inputs), label), client=CANVAS_CLIENT)
        return row['id']
    except Exception:  # recording is bookkeeping: the generation goes on whatever happens here
        log.exception('Could not record the canvas run as a task')
        return None
