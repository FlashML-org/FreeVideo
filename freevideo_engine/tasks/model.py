"""Task request documents and task objects, version 1. Pure functions: no engine state, no I/O.

A request document names every field and carries its own version, so a field can be added or dropped
without breaking a saved work, and an older document is brought up to date in one place (migrate):

    {"v": 1, "kind": "video" | "refine" | "upscale" | "image" | "enhance" | "export",
     "params": {...},                   # the generation's own settings, by name
     "options": {"cache": "reuse" | "refresh",     # how to submit; never stored with the work's settings
                 "priority": "foreground" | "background" | "draft"},   # turn order; default foreground
     "client_id": "..."}                # optional; the same id from the same owner returns the same task

params are the Agent API v1 fields of that kind (agent/schema.py), without kind, ref, after, takes and
force_regenerate. "refine" takes only {"work": "<saved video id>"} plus label and project: the second
pass of a saved preview needs nothing else. "upscale" takes {"work", "to": "" | "fast" | "4k"} (the detailed 1.5x
step, the quick 1.5x size, the 4K size) plus label and project: the finished video's own request, larger.

A task object has a fixed set of fields (see view); a field the engine has no value for is null.
"""
import math
import re

VERSION = 1
KINDS = ('video', 'refine', 'upscale', 'image', 'enhance', 'export')
STATES = ('waiting', 'queued', 'running', 'cancelling', 'succeeded', 'failed', 'cancelled', 'interrupted')
ACTIVE = STATES[:4]
CACHE = ('reuse', 'refresh')
PRIORITIES = ('foreground', 'background', 'draft')   # the same tiers as agent/jobs.py
# Submission controls of the Agent API that a task request expresses another way, or not at all in v1.
RESERVED = ('kind', 'ref', 'after', 'takes', 'force_regenerate', 'refine_from')
CLIENT_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,63}')
OWNER = re.compile(r'(page|remote:[A-Za-z0-9_-]{1,40})')
SAVED = re.compile(r'\d{4}-\d{2}-\d{2}/[0-9a-f]{32}')
PREFIX = '/freevideo/tasks/v1'
# A run started in the ComfyUI canvas, recorded as a task (tasks/canvas.py); only the page owner sees it.
CANVAS_CLIENT = 'task:comfy'


class TaskError(Exception):
    """A request the task interface refuses. code is short and stable; field points into the request."""

    def __init__(self, code, message, field=None, status=400, reason=None, next=None):
        super().__init__(message)
        self.code, self.message, self.field, self.status, self.next = code, message, field, status, next
        # A stable name for one refusal among the many invalid_request ones (agent.spec), for the page to tell apart.
        self.reason = reason

    def view(self):
        value = dict(code=self.code, message=self.message)
        if self.field:
            value['field'] = self.field
        if self.reason:
            value['reason'] = self.reason
        if self.next:
            value['next'] = self.next
        return value


def migrate(document):
    """Bring a request document of any earlier version to the current one. Version 1 is the first."""
    if not isinstance(document, dict):
        raise TaskError('bad_request', 'A task request is a JSON object')
    version = document.get('v')
    if type(version) is not int or version < 1:
        raise TaskError('bad_request', 'A task request names its version as "v": 1', '/v')
    if version > VERSION:
        raise TaskError('unsupported_version', 'This FreeVideo reads task requests up to version %d' % VERSION, '/v')
    return document


def owner_client(owner):
    """The job store's client field for an owner; the same owner and client_id give the same task."""
    if not isinstance(owner, str) or not OWNER.fullmatch(owner):
        raise ValueError('owner')
    return 'task:' + owner


def origin(client):
    if isinstance(client, str) and client.startswith(('task:remote:', 'task:program:')):
        return 'remote'
    if client == 'task:page':
        return 'page'
    if client == CANVAS_CLIENT:
        return 'comfy'
    return 'agent'


def priority(document):
    """The turn tier a checked request document asks for."""
    return (document.get('options') or {}).get('priority', 'foreground')


def to_job(document):
    """(Agent API v1 job body, idempotency key or None) for a request document; TaskError when unusable.

    The body is still checked in full by the job store, which reports field errors against it."""
    document = migrate(document)
    unknown = sorted(set(document) - {'v', 'kind', 'params', 'options', 'client_id'})
    if unknown:
        raise TaskError('bad_request', 'Unknown field %s' % unknown[0], '/' + unknown[0])
    kind = document.get('kind')
    if kind not in KINDS:
        raise TaskError('bad_request', 'kind is one of %s' % ', '.join(KINDS), '/kind')
    params = document.get('params', {})
    if not isinstance(params, dict):
        raise TaskError('bad_request', 'params is an object', '/params')
    for key in RESERVED:
        if key in params:
            raise TaskError('bad_request', '%s is not a task setting' % key, '/params/' + key)
    options = document.get('options', {})
    if not isinstance(options, dict) or set(options) - {'cache', 'priority'}:
        raise TaskError('bad_request', 'options takes only cache and priority', '/options')
    if options.get('priority', 'foreground') not in PRIORITIES:
        raise TaskError('bad_request', 'priority is foreground, background or draft', '/options/priority')
    cache = options.get('cache', 'reuse')
    if cache not in CACHE:
        raise TaskError('bad_request', 'cache is reuse or refresh', '/options/cache')
    client_id = document.get('client_id')
    if client_id is not None and (not isinstance(client_id, str) or not CLIENT_ID.fullmatch(client_id)):
        raise TaskError('bad_request', 'client_id is 1-64 letters, digits, ".", "_", ":" or "-"', '/client_id')
    if kind in ('refine', 'upscale'):
        allowed = {'work', 'label', 'project'} | ({'to'} if kind == 'upscale' else set())
        extra = sorted(set(params) - allowed)
        if extra:
            raise TaskError('bad_request', 'A %s task takes only %s' % (kind, ', '.join(sorted(allowed))),
                            '/params/' + extra[0])
        work = params.get('work')
        if not isinstance(work, str) or not SAVED.fullmatch(work):
            raise TaskError('bad_request', 'work is a saved video id', '/params/work')
        body = dict(kind='generate', refine_from=work, **{k: params[k] for k in ('label', 'project') if k in params})
        if kind == 'upscale':
            # A finished video made larger: '' the detailed 1.5x step, 'fast' the quick 1.5x size, '4k'.
            if params.get('to', '') not in ('', 'fast', '4k'):
                raise TaskError('bad_request', 'to is "", "fast" or "4k"', '/params/to')
            body['upscale_to'] = params.get('to', '')
    else:
        body = dict(params, kind='generate' if kind == 'video' else kind)
    if cache == 'refresh':
        if kind not in ('video', 'refine', 'upscale'):
            raise TaskError('bad_request', 'Only video and refine tasks keep a result cache', '/options/cache')
        body['force_regenerate'] = True
    return body, client_id


def no_local_files(value, field='/params'):
    """Refuse a request that names a file by its place on this computer ({"path": ...}). The job store takes those from an assistant
    running here; a page may be open on another device, and names uploads, saved works and earlier jobs only."""
    if isinstance(value, dict):
        if 'path' in value:
            raise TaskError('invalid_request', 'A file is named by its upload, its saved video or its job, not by a path', field + '/path')
        for name, one in value.items():
            if name not in ('metadata', 'edit'):      # a note kept as it is, and an editor's drawing: neither names a file by its place
                no_local_files(one, '%s/%s' % (field, name))
    elif isinstance(value, list):
        for index, one in enumerate(value):
            no_local_files(one, '%s/%d' % (field, index))


def task_kind(row):
    if row.get('kind') == 'generate':
        spec = row.get('spec') or {}
        return ('upscale' if 'upscale_to' in spec else 'refine') if spec.get('refine_from') else 'video'
    return row.get('kind')


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _progress(view, position, wait=None, estimate=None, source=None):
    raw = view.get('progress')
    if view['status'] not in ACTIVE:
        return None
    raw = raw if isinstance(raw, dict) else {}
    step = raw.get('step') if isinstance(raw.get('step'), dict) else {}
    block = raw.get('block') if isinstance(raw.get('block'), dict) else {}
    fraction = _number(raw.get('fraction'))
    return dict(
        phase=raw.get('phase') if isinstance(raw.get('phase'), str) else view['status'],
        fraction=min(1., max(0., fraction)) if fraction is not None else None,
        step=dict(done=step['done'], total=_number(step.get('total'))) if _number(step.get('done')) is not None else None,
        part=(dict(index=block['index'], total=block['total'])
              if _number(block.get('index')) is not None and _number(block.get('total')) else None),
        remaining_seconds=_number(raw.get('remaining_seconds')),
        position=position if view['status'] in ('waiting', 'queued') else None,
        # Seconds until it starts, from what is ahead of it; null when any of that is unknown. Not a promise.
        wait_seconds=_number(wait) if view['status'] in ('waiting', 'queued') else None,
        estimate_seconds=_number(estimate),
        # Where estimate_seconds comes from: planner (this machine's timing table), history (its recent runs).
        estimate_source=source if _number(estimate) is not None else None)


def _result(identity, kind, value):
    if not isinstance(value, dict):
        return None
    if kind in ('video', 'refine', 'upscale', 'export'):
        out = dict(work=value.get('library_id') if isinstance(value.get('library_id'), str) else None)
        for key in ('width', 'height', 'frames', 'seconds', 'seed'):
            out[key] = _number(value.get(key))
        out.update(preview=bool(value.get('preview')), reused=bool(value.get('reused')))
    elif kind == 'image':
        out = {key: _number(value.get(key)) for key in ('width', 'height', 'seed')}
    elif kind == 'enhance':
        return dict(text=value.get('text') if isinstance(value.get('text'), str) else None,
                    **({'skills': value['skills']} if isinstance(value.get('skills'), list) else {}))
    else:
        return None
    out['url'] = '%s/%s/result' % (PREFIX, identity)
    return out


def _fallback(result, agent_view):
    """A video made from the original prompt because the rewrite it waited for did not finish says so."""
    if isinstance(result, dict) and agent_view.get('prompt_fallback'):
        result['prompt_fallback'] = True
    return result


def _error(value, status):
    if status not in ('failed', 'cancelled', 'interrupted') or not isinstance(value, dict):
        return None
    out = dict(code=value.get('code') if isinstance(value.get('code'), str) else 'failed',
               message=value.get('message') if isinstance(value.get('message'), str) else None)
    if isinstance(value.get('report_id'), str):
        out['report_id'] = value['report_id']
    out['retryable'] = value.get('retryable') is True
    # Why a picture did not fit, for the page's failure card: the stage it stopped at, which memory ran short (host),
    # the bytes it needed against those free, and what else was using the card. Numbers and short codes only.
    if isinstance(value.get('stage'), str):
        out['stage'] = value['stage']
    if value.get('memory') in ('host', 'gpu', 'ram'):
        out['memory'] = value['memory']
    need = value.get('need')
    if isinstance(need, dict):
        out['need'] = {k: need[k] for k in ('need_bytes', 'free_bytes', 'references') if _number(need.get(k)) is not None}
    stop = value.get('memory_stop')
    if isinstance(stop, dict) and stop.get('at') in ('prompt', 'sample', 'decode'):
        # Where a video stopped for want of the card's memory (`cause`: as the computer began again), and after which step the same request goes on.
        out['memory_stop'] = dict(at=stop['at'], again=stop.get('again') is True, **{k: stop[k] for k in ('step', 'total', 'kept') if type(stop.get(k)) is int},
                                  **({'cause': 'restart'} if stop.get('cause') == 'restart' else {}))
    usage = value.get('other_usage')
    if isinstance(usage, dict):
        # The engine's own reading (other_usage.notice): anonymous numbers and which memory, nothing else.
        kept = {k: usage[k] for k in ('vram_gib', 'ram_gib') if _number(usage.get(k)) is not None}
        kinds = [k for k in usage.get('kinds') or () if k in ('gpu', 'ram')] if isinstance(usage.get('kinds'), list) else []
        if kept or kinds:
            out['other_usage'] = dict(kept, kinds=kinds)
    return out


def picture_state(state):
    """What a task shows of the picture service's own status row: the size it fell back to when the card had too little
    memory (fitted), whether it is made slowly for the same reason (slow), the newest step picture's facts, and how far it
    has come. None without a usable row."""
    if not isinstance(state, dict):
        return None
    out = {}
    fitted = state.get('fitted')
    if isinstance(fitted, dict) and _number(fitted.get('width')) and _number(fitted.get('height')):
        requested = fitted.get('requested') if isinstance(fitted.get('requested'), dict) else {}
        out['fitted'] = dict(width=fitted['width'], height=fitted['height'],
                             requested=dict(width=_number(requested.get('width')), height=_number(requested.get('height'))))
    if state.get('slow') is True:
        out['slow'] = True
    preview = state.get('preview')
    if isinstance(preview, dict) and type(preview.get('serial')) is int:
        out['preview'] = {k: preview[k] for k in ('serial', 'step', 'total') if type(preview.get(k)) is int}
        for key, name in (('width', 'frame_width'), ('height', 'frame_height')):
            if type(preview.get(key)) is int:
                out['preview'][name] = preview[key]
    for key in ('overall', 'remaining_seconds'):
        if _number(state.get(key)) is not None:
            out[key] = state[key]
    return out


def preview_state(message):
    """The frame preview facts a task shows (all numbers), from an engine progress message; None without one."""
    value = message.get('frame_preview') if isinstance(message, dict) else None
    if not isinstance(value, dict):
        return None
    out = {k: value[k] for k in ('serial', 'step', 'total', 'frames', 'frame_width', 'frame_height', 'duration_ms')
           if type(value.get(k)) is int}
    return out if 'serial' in out else None


def view(row, agent_view, *, position=None, preview=None, wait=None, estimate=None, source=None, held=None,
         picture=None):
    """The task object for a job row and the job store's own view of it (Jobs.view(row, detail=False)).

    held: whether it is set aside (Tasks decides: only while the queue feed is attached); picture: picture_state()
    of a picture task's service row, or None."""
    kind = task_kind(row)
    status = agent_view['status']
    picture = picture or {}
    if picture.get('preview') and status in ACTIVE:
        preview = picture['preview']
    if status in ('queued', 'running', 'cancelling') and (picture.get('overall') is not None or picture.get('remaining_seconds') is not None):
        progress = dict(agent_view.get('progress') or {})
        if picture.get('overall') is not None:
            progress['fraction'] = picture['overall']
        if picture.get('remaining_seconds') is not None:
            progress['remaining_seconds'] = picture['remaining_seconds']
        agent_view = dict(agent_view, progress=progress)
    waiting_for = agent_view.get('waiting_for')
    identity = row['id']
    receipts = row.get('receipts') or [{}]
    # The ComfyUI prompt id of a recorded run: the page finds the report of one cut off by a restart by it.
    prompt = (row.get('comfy') or {}).get('prompt_id') if row.get('adopted') else None
    return dict(
        **(dict(prompt_id=prompt) if isinstance(prompt, str) else {}),
        v=VERSION, id=identity, kind=kind, state=status, origin=origin(row.get('client')),
        client_id=receipts[0].get('key') if isinstance(receipts[0], dict) else None,
        label=agent_view.get('label'), project=agent_view.get('project'),
        created_at=agent_view.get('created_at'), started_at=agent_view.get('started_at'),
        finished_at=agent_view.get('finished_at'),
        priority=row.get('priority') if row.get('priority') in PRIORITIES else 'foreground',
        # Set aside by the person: it keeps its place in line but takes no turn until released.
        held=status == 'waiting' and row.get('held') is True if held is None else bool(held),
        # What a waiting task waits for: video, image (the picture before it), music, stems, dubbing (sound work), gpu or model (the base video model's download); null when not waiting.
        waiting_for=(waiting_for[0] if status == 'waiting' and isinstance(waiting_for, list) and waiting_for
                     and waiting_for[0] in ('video', 'image', 'gpu', 'model', 'music', 'stems', 'dubbing') else None),
        # The base video model still on its way (agent job view 'waiting'): {model_id, kind, state, done, total, speed, eta_s}.
        model_wait=agent_view.get('waiting') if status == 'waiting' and waiting_for == ['model'] else None,
        # The size a picture was made at when the card had too little memory for the one asked: {width, height, requested}.
        fitted=picture.get('fitted'),
        # Only on a picture made though the card is short of memory: it takes longer than usual.
        **(dict(slow=True) if picture.get('slow') and status in ACTIVE else {}),
        progress=_progress(agent_view, position, wait, estimate, source),
        preview=(dict(preview, url='%s/%s/preview?serial=%d' % (PREFIX, identity, preview['serial']))
                 if preview and status in ACTIVE else None),
        result=_fallback(_result(identity, kind, agent_view.get('result')), agent_view) if status == 'succeeded' else None,
        error=_error(agent_view.get('error'), status),
        resumable=kind == 'video' and status in ('failed', 'interrupted', 'cancelled') and not row.get('adopted'))
