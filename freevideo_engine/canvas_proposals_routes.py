"""The page's routes for the assistant on the canvas, under /freevideo/canvas/v1 beside the canvas routes.

They read and decide proposals, read what waits on the user, and keep a shot's version after its character changed.
Every call goes through the shared canvas operations (canvas_ops.CanvasOps), which also tell the open pages over the
WebSocket; nothing here touches the store. The guards (who may call, the write header, body size, the error codes)
are the canvas routes' own (canvas_routes: canvases.guarded and canvases.reply).
"""
from __future__ import annotations

import asyncio

from .canvas_store import CanvasError

PREFIX = '/freevideo/canvas/v1'


def _which(body):
    # The page sends "all" or item numbers; the shared operations take None for all.
    value = body.get('items', 'all')
    return None if value == 'all' else value


def register(server=None, *, ops=None):
    """Add the routes to the server the canvas routes are on; returns the operations they use, or None when the canvas
    routes are off (no store), in which case these are off too."""
    if server is None:
        from . import host
        server = host.server()  # ComfyUI's server, or FreeVideo's own page service
    canvases = getattr(server, '_freevideo_canvas', None)
    if canvases is None or canvases.routes is None or getattr(canvases, '_proposal_routes', False):
        return getattr(canvases, 'ops', None) if canvases is not None else None
    if ops is None:
        from .canvas_ops import shared
        ops = shared(canvases)
    elif getattr(canvases, 'ops', None) is None:
        canvases.ops = ops  # what canvas_ops.shared() hands out from now on
    canvases._proposal_routes = True
    routes, guarded, reply = canvases.routes, canvases.guarded, canvases.reply

    def by(request):
        return request.headers.get('X-FreeVideo-Client', '')[:80] or 'page'

    @routes.get(PREFIX + '/canvases/{id}/proposals')
    @guarded(False)
    async def proposals(request, body):
        open_only = request.query.get('open') in ('1', 'true')
        return reply(await asyncio.to_thread(ops.proposal_list, request.match_info['id'], open_only=open_only))

    @routes.get(PREFIX + '/canvases/{id}/proposals/{proposal}')
    @guarded(False)
    async def proposal(request, body):
        return reply(await asyncio.to_thread(ops.proposal, request.match_info['id'], request.match_info['proposal']))

    def decision(name):
        async def handler(request, body):
            canvas, identity = request.match_info['id'], request.match_info['proposal']
            if name == 'decline':
                return reply(dict(proposal=await asyncio.to_thread(ops.decline_proposal, canvas, identity, _which(body))))
            method = getattr(ops, name + '_proposal')
            return reply(await asyncio.to_thread(method, canvas, identity, _which(body), body.get('key'), by=by(request)))
        return handler

    for name in ('accept', 'revert', 'decline'):
        routes.post(PREFIX + '/canvases/{id}/proposals/{proposal}/' + name)(guarded(True)(decision(name)))

    @routes.get(PREFIX + '/canvases/{id}/waiting')
    @guarded(False)
    async def waiting(request, body):
        return reply(await asyncio.to_thread(ops.waiting, request.match_info['id']))

    # What the assistant did for one sentence, and that sentence taken back or made again as one step. `turn` is
    # '<conversation>.<message seq>' of the person's message. Only a page decides this; the Agent API has no such route.
    @routes.get(PREFIX + '/canvases/{id}/turns/{turn}')
    @guarded(False)
    async def turn(request, body):
        return reply(await asyncio.to_thread(ops.turn, request.match_info['id'], request.match_info['turn']))

    def turn_step(redo):
        async def handler(request, body):
            return reply(await asyncio.to_thread(lambda: ops.step_turn(
                request.match_info['id'], request.match_info['turn'], body.get('key'), by=by(request), redo=redo)))
        return handler
    routes.post(PREFIX + '/canvases/{id}/turns/{turn}/undo')(guarded(True)(turn_step(False)))
    routes.post(PREFIX + '/canvases/{id}/turns/{turn}/redo')(guarded(True)(turn_step(True)))

    # Stop on a join card, whoever asked for the join.
    @routes.post(PREFIX + '/canvases/{id}/joins/{card}/stop')
    @guarded(True)
    async def stop_join(request, body):
        return reply(dict(stopped=await asyncio.to_thread(ops.joins.stop_cards, request.match_info['id'], [request.match_info['card']])))

    # Asked for by the person, with every video there (`ready`) or some still being made: joined by itself once they are, as
    # for an assistant. The film is a change of this page's own, named as its other changes are (canvases.author), so its undo finds it.
    @routes.post(PREFIX + '/canvases/{id}/joins/{card}')
    @guarded(True)
    async def join(request, body):
        canvas, card, key = request.match_info['id'], request.match_info['card'], body.get('key')
        if not isinstance(key, str) or not 0 < len(key) <= 128:
            raise CanvasError('invalid', 'A join needs a key of its own.', path='/key')

        def start():
            ops.store.listed(canvas)
            if (ops.document(canvas)['document']['cards'].get(card) or {}).get('type') != 'join':
                raise CanvasError('not_found', 'There is no such join card.')
            return ops.joins.start(canvas, card, key, by=canvases.author(request), ready=body.get('ready') is True)
        return reply(await asyncio.to_thread(start))

    # The cards the person is dragging, typing in or has open: an assistant's change to them waits.
    @routes.post(PREFIX + '/canvases/{id}/hands')
    @guarded(True)
    async def hands(request, body):
        return reply(await asyncio.to_thread(ops.hold, request.match_info['id'], by(request), body.get('cards'), body.get('ttl_s', 10)))

    from .agent import canvas_acts, canvas_tidy
    canvas_tidy.page_routes(routes, guarded, reply, ops, PREFIX, by)       # the page's laid-out places for a tidy the assistant asked for
    canvas_acts.page_routes(routes, guarded, reply, ops, PREFIX, canvases.author)      # how what the assistant asked the page to do ended
    canvases.asked = canvas_acts.acts(ops).sentence

    @routes.post(PREFIX + '/canvases/{id}/keep')
    @guarded(True)
    async def keep(request, body):
        canvas = request.match_info['id']
        return reply(await asyncio.to_thread(ops.keep, canvas, body.get('card'), body.get('version'), body.get('revisions')))

    return ops
