"""What this page service is at work on, and closing it when it has nothing to do: asked by another FreeVideo on this
computer (other_service) that found this computer's tasks held by this one.

It decides by itself, last: it stops taking requests that change something, looks once more, and only then ends. A task
that came in meanwhile is kept, and the service stays.
"""
import asyncio
import json
import logging
import os

from . import proxy_identity

WORK, CLOSE = '/freevideo/service/work', '/freevideo/service/close'
SETTLE_SECONDS = 3.   # requests under way when it is asked to close are waited for this long
TELL_SECONDS = 1.     # and its pages are told for this long: one whose computer sleeps takes nothing
FORWARDED = ('X-Forwarded-For', 'Forwarded', 'Via')


def working(app=None):
    """Whether anything is being made, sent or installed, or waits to be; None when that cannot be told."""
    try:
        from .keep_awake import KEEPER   # the one list of all that is work
    except ImportError:
        return None
    # Asked one by one: for staying awake, what cannot be asked has no work; for closing, that is not known.
    with KEEPER.changed:
        under_way, probes = bool(KEEPER._work), dict(KEEPER._probes)
    if under_way:
        return True
    if 'queue' not in probes:
        return None   # it does not watch this service's queue
    known = True
    for name, probe in probes.items():
        try:
            if probe():
                return True
        except Exception:  # noqa: BLE001
            logging.warning('[FreeVideo] %s could not be read', name, exc_info=True)
            known = False
    if not known:
        return None
    server = None if app is None else app.get('page_host')
    jobs = getattr(server, '_freevideo_agent', None)
    later = getattr(server, '_freevideo_later', None)
    try:
        if later is not None and later.loops.going()[0]:
            return True         # also one that waits for room on the disk
        return bool(jobs is not None and jobs.active())   # held back by the user, too: closing would leave them undone
    except Exception:  # noqa: BLE001
        logging.warning('[FreeVideo] The tasks could not be read', exc_info=True)
        return None


def _asked_here(request):
    """A program on this computer; not a page (a browser names its page with every POST), not a device of the network, nor one that comes
    through a proxy the user set up here."""
    from .page_service import loopback
    return ('Origin' not in request.headers and 'Sec-Fetch-Site' not in request.headers
            and not any(name in request.headers for name in (proxy_identity.HEADER, *FORWARDED)) and loopback(request.remote or ''))


def middleware():
    from aiohttp import web
    state = dict(closing=False, changes=0)

    @web.middleware
    async def taking(request, handler):
        if request.method in ('GET', 'HEAD', 'OPTIONS') or request.path == CLOSE:
            return await handler(request)
        if state['closing']:
            return web.json_response(dict(error=dict(code='closing', message='FreeVideo is closing')), status=503)
        state['changes'] += 1
        try:
            return await handler(request)
        finally:
            state['changes'] -= 1
    taking.state = state
    return taking


def add(routes, server, state):
    """The two routes on `routes`, for the service `server` whose middleware's state is `state`."""
    from aiohttp import web
    plain = {'Cache-Control': 'no-store'}

    @routes.get(WORK)
    async def work(request):
        if not _asked_here(request):
            raise web.HTTPForbidden()
        return web.json_response(dict(pid=os.getpid(), working=await asyncio.to_thread(working, server.app)), headers=plain)

    @routes.post(CLOSE)
    async def close(request):
        if not _asked_here(request):
            raise web.HTTPForbidden()
        if request.content_type != 'application/json':
            raise web.HTTPUnsupportedMediaType()
        try:
            asked = json.loads(await request.text())
        except ValueError:
            asked = None
        if not isinstance(asked, dict) or asked.get('pid') != os.getpid():
            raise web.HTTPConflict()   # another service answers at this address by now
        if state['closing']:
            return web.json_response(dict(closing=True), headers=plain)
        state['closing'] = True
        ends = False
        try:
            deadline = asyncio.get_running_loop().time() + SETTLE_SECONDS
            while state['changes'] and asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(.05)
            ends = not state['changes'] and await asyncio.to_thread(working, server.app) is False
        finally:
            state['closing'] = ends
        if not ends:
            return web.json_response(dict(closing=False), headers=plain)
        logging.info('[FreeVideo] Closing: another FreeVideo on this computer goes on')
        try:
            # Its open pages say it was closed, not that it crashed.
            await asyncio.wait_for(server.send('freevideo_launcher_stopping', {}), TELL_SECONDS)
        except Exception:  # noqa: BLE001
            logging.info('[FreeVideo] Not every page took the message', exc_info=True)
        finally:
            asyncio.get_running_loop().call_later(.3, _end)   # whatever became of the message
        return web.json_response(dict(closing=True), headers=plain)


def _end():
    from aiohttp.web_runner import GracefulExit
    raise GracefulExit()   # as the server's own answer to Ctrl+C: it ends in order
