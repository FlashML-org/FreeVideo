"""Videos a page makes in parts (the chain routes) as tasks of their own.

The routes that make, continue and redo a chain stay as they are; the server records each chain a page makes as
one row of the job store, so it is listed with every other task, can be cancelled and continued from the list and
ends there as the chain ends. While the queue is paused such a chain does not start. Chains the job store makes
itself already have their row and are held back before a chain exists.

Recording is bookkeeping: a failure is logged and never stops the generation.
"""
import json
import logging
import unicodedata
from copy import deepcopy
from pathlib import Path

from ..chain_store import ACTIVE

log = logging.getLogger(__name__)

VIEWS = ('edit', 'create')
LABEL_LIMIT = 120
PAUSED = 'queue_paused'
NOWHERE = dict(view=None, project=None, label=None)


def take(value):
    """Remove `task` from a chain request and return it checked: dict(view=, project=, label=), each possibly None.

    `task` says where the video was asked for and what to call it in the task list; it is not part of the chain.
    A wrong shape raises ValueError before anything is made."""
    given = value.pop('task', None) if isinstance(value, dict) else None
    if given is None:
        return dict(NOWHERE)
    if (not isinstance(given, dict) or set(given) - set(NOWHERE) or given.get('view') not in VIEWS
            or any(given.get(key) is not None and not isinstance(given[key], str) for key in ('project', 'label'))):
        raise ValueError('task must be {"view": "edit" or "create", "project": string, "label": string}')
    label = ''.join(' ' if unicodedata.category(c).startswith('C') else c for c in given.get('label') or '')
    label = ' '.join(label.split())[:LABEL_LIMIT]
    return dict(view=given['view'], project=given.get('project') or None, label=label or None)


def paused(server):
    """Whether the queue is paused, for the chain runner. Only where the queue can also be resumed: without the
    task interface a saved pause would hold every video with nothing to let it go."""
    from .. import agent, tasks
    if not (agent.enabled() and tasks.enabled()):
        return False
    if hasattr(server, '_freevideo_queue'):
        feed = server._freevideo_queue
        return bool(feed is not None and feed.jobs.paused)
    return saved()


def saved():
    """The pause as the queue feed saved it, for the runner starting before the feed is there."""
    try:
        from .. import host
        path = Path(host.folders().get_output_directory()) / 'FreeVideo' / '.agent' / 'queue.json'
        return json.loads(path.read_text(encoding='utf-8')).get('paused') is True
    except (ImportError, OSError, ValueError, AttributeError):
        return False


def _existing_project(jobs, identity):
    from ..comfy_editor import _project_path
    try:
        return identity if identity and _project_path(jobs.port.output_root, identity).is_file() else None
    except (OSError, ValueError):
        return None


def spec(inputs, frames, task):
    """What the task store shows for the chain, from the node's inputs by name; read only, never submitted."""
    from . import canvas
    value = canvas.spec(canvas.document(inputs), task['label'])
    value.pop('seconds', None)  # The node's own length is one part's, not the video's.
    value.update(view=task['view'], frames=frames)
    if task['project']:
        value['project'] = task['project']
    return value


def words_changed(server, chain_id, request):
    """The page at `request` changed the words of a part that has not started. Never raises."""
    try:
        feed = getattr(server, '_freevideo_queue', None)
        if feed is not None:
            from ..canvas_origin import asked_by
            with asked_by(request):
                feed.jobs.words_changed(chain_id)
    except Exception:  # noqa: BLE001 - as record
        log.exception('Could not record who changed a part')


def record(server, runner, chain_id, task=None, request=None):
    """Record the chain `chain_id` as a task, or follow it again if it has its row. A chain made again from
    another one (redo) goes where that one went. request: the page's, which may be another device's. Never raises."""
    try:
        feed = getattr(server, '_freevideo_queue', None)
        if feed is None:
            return None
        jobs = feed.jobs
        # Only the copy is made under the runner's lock: a slow disk below does not hold up the chains.
        with runner.lock:
            chain = runner.records[chain_id]
            before = (chain.get('redo_of') or {}).get('chain')
            inputs = deepcopy(chain['snapshot']['prompt'][chain['node']]['inputs'])
            frames = sum(block['new_frames'] for block in chain['blocks'])
            goes_on = chain.get('state', 'queued') in ACTIVE or chain.get('output_state') == 'joining'
        if task is None and before:
            row = next((r for r in jobs.rows() if r.get('page_chain') and r.get('chain_id') == before), None)
            task = {key: row['spec'].get(key) for key in NOWHERE} if row else None
        task = dict(task or NOWHERE)
        task['project'] = _existing_project(jobs, task['project'])
        if request is None:
            return jobs.adopt_chain(chain_id, spec(inputs, frames, task), goes_on)['id']
        from ..canvas_origin import asked_by
        with asked_by(request):
            return jobs.adopt_chain(chain_id, spec(inputs, frames, task), goes_on)['id']
    except Exception:  # noqa: BLE001 - the generation goes on whatever happens here
        log.exception('Could not record the video as a task')
        return None
