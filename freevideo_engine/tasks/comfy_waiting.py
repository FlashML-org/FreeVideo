"""Videos waiting in ComfyUI's own queue that the task store does not hold yet, for the queue as every page sees it.

A video the Create panel or a script sends goes straight into the page service's own queue; the task store records it
only once its node starts (tasks/canvas.py). Until then the queue feed lists it from ComfyUI's queue, read only: it is
not dispatched, not written to disk, and its id is "comfy:<prompt id>". Taking it out goes through ComfyUI's delete
and putting it first through the same renumbering as POST /freevideo/queue/first.

`port` is the job store's (agent/comfy.py ComfyPort): inside ComfyUI it has ComfyUI's queue; in FreeVideo's own page service it has none, and the same requests wait in engine_prompt.py's
queue, which answers /prompt and /queue there.

    waiting(port, known) -> [{prompt_id, node, view}]   in the order they run; known: prompt ids the store holds
    listed(row, known) -> node id | None              whether the queue lists this request; a paused queue holds those
    signature(port, waits=False) -> tuple             what changes when that queue does (cheap to compare)
    cancel(port, prompt_id) -> 'cancelled' | 'cancelling' | 'finished'
    first(port, prompt_id) -> 'moved' | 'first' | 'running' | 'finished' | 'unavailable'
"""
from .. import comfy_queue

PREFIX = 'comfy:'
GENERATE = 'FreeVideoGenerate'
# The view a request came from (extra_pnginfo.freevideo_view, set by the Create panel), as the queue names it; the
# names are the views' own (app/src/queue/words.ts says them in the page's language). Any other has no name.
VIEWS = {'create': 'Create'}


def task_id(prompt_id):
    return PREFIX + prompt_id


def prompt_of(identity):
    """The prompt id of a "comfy:" task id, else None."""
    if isinstance(identity, str) and identity.startswith(PREFIX) and len(identity) > len(PREFIX):
        return identity[len(PREFIX):]
    return None


def view_label(extra):
    """The queue's name for where a request came from: the Create panel's, else None (a script's)."""
    info = extra.get('extra_pnginfo') if isinstance(extra, dict) else None
    view = info.get('freevideo_view') if isinstance(info, dict) else None
    return VIEWS.get(view)


def _server(port):
    """ComfyUI's server when this process has ComfyUI's queue, else None."""
    if port is None or not callable(getattr(port, 'has_queue', None)) or not port.has_queue():
        return None
    return getattr(port, 'server', None)


def _own(port):
    """FreeVideo's own page service's /prompt queue (engine_prompt.QUEUE) when there is no ComfyUI here, else None."""
    if _server(port) is not None:
        return None
    from .. import engine_prompt
    return engine_prompt.QUEUE[0] if engine_prompt.QUEUE else None


def rows(port):
    """The (running, waiting) rows in ComfyUI's shape, waiting in the order they run; ([], []) when there is no queue."""
    server = _server(port)
    if server is None:
        own = _own(port)
        if own is None:
            return [], []
        value = own.queue()
        return list(value['queue_running']), list(value['queue_pending'])
    queue = getattr(server, 'prompt_queue', None)
    if queue is None:
        return [], []
    # The volatile copy shares the graphs (no deep copy): only read here, never kept.
    read = getattr(queue, 'get_current_queue_volatile', None) or queue.get_current_queue
    running, pending = read()
    return list(running), sorted(pending, key=comfy_queue.number)


def signature(port, waits=False):
    """`waits`: whether something stands in the store's own line, which a setup holds back as well."""
    from .. import setup_under_way
    running, pending = rows(port)
    # A setup matters to what stands in line only: with nothing there, its files are not read each second of a page that is open.
    setup = (setup_under_way.asked() or {}).get('state') if running or pending or waits else None
    return tuple(comfy_queue.ids(running)), tuple(comfy_queue.ids(pending)), setup


def _node(row):
    for key, node in comfy_queue.graph(row).items():
        if isinstance(node, dict) and node.get('class_type') == GENERATE:
            return str(key)
    return None


# Where a waiting video's queued prompt rewrite is (queued_rewrite.py): marked in its extra data once the rewrites
# begin, else still carried in its node's inputs (to be rewritten). The page says it in its row (0.6 task_store
# queuedRewriteWords).
REWRITES = ('waiting', 'rewriting', 'rewritten')


def rewrite_state(row, node):
    """'waiting', 'rewriting' or 'rewritten' for a waiting video that asked for a rewrite, else None."""
    from ..queued_rewrite import ENHANCE_KEY
    mark = comfy_queue.extra(row).get(ENHANCE_KEY)
    state = mark.get('state') if isinstance(mark, dict) else None
    if state in REWRITES:
        return state
    inputs = (comfy_queue.graph(row).get(node) or {}).get('inputs') if node is not None else None
    return 'waiting' if isinstance(inputs, dict) and isinstance(inputs.get(ENHANCE_KEY), dict) else None


def _chained(prompt_id):
    from .. import comfy_chain
    runner = comfy_chain.RUNNER
    try:
        return runner is not None and bool(runner.owns(prompt_id))
    except Exception:  # noqa: BLE001
        return False


def listed(row, known):
    """The FreeVideo node of a waiting request that the queue lists as a video of its own, else None: not one held by
    the store (known), not sent by it (its graphs carry the job), and not a part of a video in parts (the chain's task
    lists those). A paused queue holds back exactly these (tasks/queue_hold.py)."""
    node = _node(row)
    prompt_id = comfy_queue.prompt_id(row)
    info = comfy_queue.extra(row).get('extra_pnginfo')
    if (node is None or prompt_id in known or (isinstance(info, dict) and isinstance(info.get('freevideo_agent'), dict))
            or _chained(prompt_id)):
        return None
    return node


def known_to_store(jobs):
    """The prompt ids of the requests the task store holds."""
    return {(row.get('comfy') or {}).get('prompt_id') for row in jobs.rows() if row.get('comfy')}


def waiting(port, known):
    """The FreeVideo videos waiting in ComfyUI that are not tasks (listed)."""
    found = []
    for row in rows(port)[1]:
        node = listed(row, known)
        if node is None:
            continue
        found.append(dict(prompt_id=comfy_queue.prompt_id(row), node=node, view=view_label(comfy_queue.extra(row)),
                          rewrite=rewrite_state(row, node)))
    return found


def _find(port, prompt_id):
    running, pending = rows(port)
    for row in [*pending, *running]:
        if comfy_queue.prompt_id(row) == prompt_id:
            return _node(row)
    return None


def cancel(port, prompt_id):
    server, node = _server(port), _find(port, prompt_id)
    if node is None:
        return 'finished'
    if server is None:
        own = _own(port)
        if own is None or prompt_id not in comfy_queue.ids(rows(port)[1]):
            return 'finished'
        own.delete([prompt_id])
        return 'cancelled'
    return server.prompt_queue.cancel(prompt_id, node)


def first(port, prompt_id):
    server, node = _server(port), _find(port, prompt_id)
    if node is None:
        return 'finished'
    if server is None:
        own = _own(port)
        if own is None:
            return 'finished'
        pending = comfy_queue.ids(rows(port)[1])
        if pending and pending[0] == prompt_id:
            return 'first'
        answer = own.move_first(prompt_id)
        return {'moved': 'moved', 'running': 'running'}.get(answer, 'finished')
    return server.prompt_queue.move_first(prompt_id, node, _chained)
