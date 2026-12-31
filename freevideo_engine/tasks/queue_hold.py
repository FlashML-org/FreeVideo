"""A paused queue holds back the videos sent straight to /prompt, as it holds the task store's waiting tasks.

The Create panel and the ComfyUI node view send a video to /prompt, not to the task store, so the store's pause alone
does not reach it. Held: exactly the waiting requests the queue lists (comfy_waiting.listed). Everything else goes on:
parts of a video that is being made, requests the store sent, workflows without a FreeVideo node. A held request stays
in its queue, in its place, and starts in that order once the queue is resumed. The pause is the task store's, saved
with the queue (page_chain.paused), so it still holds after a restart.

Three places take a waiting request: ComfyUI's own queue (install, below), and FreeVideo's own page service on one card and on several (engine_executor, engine_pool).
Each asks held() outside its own lock.
"""
import heapq
import logging
import time

from .. import comfy_queue
from . import comfy_waiting, page_chain

_LOG = logging.getLogger(__name__)


def held(server, rows):
    """The prompt ids among these waiting rows (ComfyUI's shape: number, id, graph, extra data) that the paused queue
    holds back; empty while it is not paused. All of them while a setup has to end first, and as if it was paused
    while one waits for the videos in hand (setup_under_way)."""
    from .. import setup_under_way
    next_up = bool(rows) and setup_under_way.only_next()
    if rows and not next_up and setup_under_way.asked() is not None:
        return {comfy_queue.prompt_id(row) for row in rows}
    try:
        if not rows or not (next_up or page_chain.paused(server)):
            return set()
        jobs = getattr(server, '_freevideo_agent', None)
        known = comfy_waiting.known_to_store(jobs) if jobs is not None else set()
        return {comfy_queue.prompt_id(row) for row in rows if comfy_waiting.listed(row, known) is not None}
    except Exception:  # noqa: BLE001 - a pause that cannot be read stops nothing
        _LOG.warning('[FreeVideo] Could not ask what the paused queue holds', exc_info=True)
        return set()


def at_work(server, running, pending):
    """Whether a video runs, or waits and may start: what pictures and the prompt model take turns with. A request
    the paused queue holds starts only after a resume, so nothing waits for it."""
    if running:
        return True
    aside = held(server, pending)
    if not aside:
        return bool(pending)
    return any(comfy_queue.prompt_id(row) not in aside for row in pending)


def install(queue, *, poll=.5):
    """ComfyUI's own PromptQueue (one card) takes no request the paused queue holds. Installed under the other wrappers
    of get() (queued_rewrite.install_native), next to ComfyUI's own get, which is then only called when it will not
    wait: while it waits it would hand over whatever arrives."""
    if getattr(queue, '_freevideo_hold', False):
        return
    original = queue.get

    def get(timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            with queue.mutex:
                judged = list(queue.queue)
            gate = getattr(queue, '_freevideo_gate', None)
            if gate is not None and gate.paused:   # the top bar's Stop, pressed while this call already waited
                aside = {item[1] for item in judged}
            else:
                aside = held(queue.server, judged)   # outside the queue's lock: it reads the store and the chain runner
            with queue.mutex:
                before = {id(item) for item in judged}
                if any(id(item) not in before for item in queue.queue):
                    continue                     # something arrived meanwhile: ask about it too
                kept = [item for item in queue.queue if item[1] in aside]
                if len(kept) < len(queue.queue):
                    if not kept:
                        return original(timeout=timeout)
                    # ComfyUI's get takes the first of the heap: the held ones step out for that one call.
                    queue.queue[:] = [item for item in queue.queue if item[1] not in aside]
                    heapq.heapify(queue.queue)
                    try:
                        taken = original(timeout=timeout)
                    finally:
                        queue.queue.extend(kept)
                        heapq.heapify(queue.queue)
                    queue.server.queue_updated()   # get() told the pages a count without the held ones
                    return taken
                left = None if deadline is None else deadline - time.monotonic()
                if left is not None and left <= 0:
                    return None
                queue.not_empty.wait(timeout=poll if left is None else min(poll, left))
                # "Free memory" and "unload models" wake the worker with a flag and no request.
                if getattr(queue, 'flags', None) and all(item[1] in aside for item in queue.queue):
                    return None

    queue.get = get
    queue._freevideo_hold = True
