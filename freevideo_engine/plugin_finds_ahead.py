"""What the words of an edit mean on its video, looked for while the person still writes, so that the page shows it before anything is made.

The same look as the run's own (plugin_finds), whose answer stays in memory: the run that follows finds it there, and one that begins
while this still asks waits for the same answer. Only where nothing else is at work, and the newest words of a card end the question before.
It is never in the way: whatever goes wrong here, the run looks for itself.

The person's own agent is not asked here: each pause of the typing would be a question to it."""
import threading
import time
import uuid

FOUND, SEVERAL, NONE, LATER, NO_MODEL, NOTHING = 'found', 'several', 'none', 'later', 'no_model', 'nothing'
ENDS, LOOKS = 60., .25       # seconds the question before may take to end, a model it is just loading included, and between two looks
_lock, _newest = threading.Lock(), {}


def at_work():
    """Whether anything is being made or installed, or that cannot be told."""
    from .plugin_node_queue import QUEUE
    from .service_work import working
    return bool(QUEUE.pending) or QUEUE.on_card() or working() is not False


def free(stop, before):
    """Whether nothing is at work. The question before, ended by newer words, stands as work until the card has let go of it: it is waited
    for, while these are the newest words and no run waits."""
    from .plugin_node_queue import QUEUE
    until = time.monotonic() + (ENDS if before is not None else 0.)
    if before is not None:
        before[0].set()
        while not before[1].wait(LOOKS):
            if stop.is_set() or time.monotonic() >= until:
                return False
    while at_work():
        if QUEUE.pending or time.monotonic() >= until or stop.wait(LOOKS):
            return False
    return not stop.is_set()


def look(plugin_id, node_name, inputs):
    """{'state', 'port', 'at', 'boxes'}: 'found' (the thing, all of several that are meant, or the whole picture), 'several' (which one is
    for the person to say), 'none', 'later' (something else is at work, or newer words came: the run will look), 'no_model', or 'nothing' (something
    was chosen, or there are no words). LookupError without such a node; plugin_node_inputs.Refused while an input is missing."""
    from . import plugin_english, plugin_finds, plugin_host as host
    from .agent.builtin_director import QuestionCancelled
    from .plugin_node_inputs import gather
    from .plugin_node_queue import QUEUE
    plugin_id = host.plugin_id(plugin_id)
    node = QUEUE._node(plugin_id, node_name)
    if node is None:
        raise LookupError(node_name)
    stop, ended = mine = threading.Event(), threading.Event()
    with _lock:
        before, _newest[plugin_id, node_name] = _newest.get((plugin_id, node_name)), mine
    try:
        values = gather(node, inputs)
        ports = plugin_finds.ports(node, values)
        if not ports:
            return dict(state=NOTHING)
        if not free(stop, before):
            return dict(state=LATER)
        ask = plugin_english.local_ask(plugin_id, stop.is_set)
        if ask is None:
            return dict(state=NO_MODEL)
        from .image_gen.service import get_service
        try:
            found, _, code, told = plugin_finds.look(node, values, ask, get_service().input_directory(), 'ahead-' + uuid.uuid4().hex)
        except QuestionCancelled:
            return dict(state=LATER)
        if stop.is_set():
            return dict(state=LATER)
        name = told.get('port') or ports[0]['name']
        state = {None: FOUND, plugin_finds.SEVERAL: SEVERAL, plugin_finds.NONE: NONE}.get(code, LATER)
        return dict(state=state, port=name, **(found.get(name) or {} if state in (FOUND, SEVERAL) else {}))
    finally:
        if before is not None:      # these words, too, where nothing was to be looked for
            before[0].set()
        ended.set()
        with _lock:
            if _newest.get((plugin_id, node_name)) is mine:
                del _newest[plugin_id, node_name]
