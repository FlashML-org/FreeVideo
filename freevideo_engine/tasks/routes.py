"""The task interface over HTTP for FreeVideo's own pages, under /freevideo/tasks/v1.

    POST /freevideo/tasks/v1                 submit a request document -> 201 {task} (200 when replayed)
    GET  /freevideo/tasks/v1?active=1&limit  list, newest first -> {tasks: [...]}
    GET  /freevideo/tasks/v1/{id}?wait=s     one task; wait up to 30 s for a change -> {task}
    POST /freevideo/tasks/v1/{id}/cancel     -> {task}
    POST /freevideo/tasks/v1/cancel          {canvas: id} | {ids: [id]} | {all: true}: every unfinished task of one
                                             canvas, those ids, or the whole queue, the waiting ones first so none
                                             starts meanwhile -> {cancelled: [id], failed: [{id, code, message}]}
    POST /freevideo/tasks/v1/{id}/resume     -> {task}
    POST /freevideo/tasks/v1/{id}/move       {before: id | null, priority?} -> {task}; waiting tasks only
    POST /freevideo/tasks/v1/{id}/hold       {held: true | false} -> {task}; set a waiting task aside, or release it

A video waiting in ComfyUI's own queue that the store does not hold yet is listed as "comfy:<prompt id>"
(tasks/comfy_waiting.py): it can be cancelled (also by the whole-queue cancel) and put first (a move ahead of
the first waiting task), not set aside or moved elsewhere. A task moved ahead of such a video goes to the
front of the store's own waiting tasks, which come after ComfyUI's.
    GET  /freevideo/tasks/v1/queue?after=r&epoch=e&wait=s   the whole queue -> {queue}; with after, waits up to
                                             30 s for a revision past it (answers at once when the epoch differs)
    POST /freevideo/tasks/v1/queue           {paused: true | false} -> {queue}; waiting tasks are held back
    GET  /freevideo/tasks/v1/queue/accuracy  how far off this machine's expected times and waits were -> {accuracy}
    GET  /freevideo/tasks/v1/ws              WebSocket: {type: 'hello', v, epoch, revision}, then {type: 'queue',
                                             queue} now and after every change, at most once a second otherwise
    GET  /freevideo/tasks/v1/{id}/parts      the parts of a video in parts -> {parts: [{index, state, text, frames, editable}]}
    POST /freevideo/tasks/v1/{id}/parts/{n}/text  {text} the words of a part not yet started -> {parts}
    GET  /freevideo/tasks/v1/{id}/events     server-sent events "task" (and "done" last); Last-Event-ID honoured
    GET  /freevideo/tasks/v1/{id}/preview    newest frame preview picture, image/jpeg
    GET  /freevideo/tasks/v1/{id}/result     the finished file; byte ranges supported

Same access as the page's other local routes: this computer, or a paired LAN device through the access
proxy. A write also needs the page's session cookie and CSRF header. Errors are {error: {code, message,
field?, reason?}} with a matching status. The page is the owner "page"; the remote gateway calls tasks.service.
"""
import asyncio
import json
import logging

from .. import canvas_origin
from . import comfy_waiting
from .model import PREFIX, TaskError

BODY_LIMIT = 1024 * 1024
FOREIGN = ('cross-site', 'same-site')
WAIT_LIMIT = 30.


PROGRESS_SECONDS = 1.    # how often an open page hears how far running work has come, with nothing else changed
IDLE_SECONDS = 20.       # the same with nothing running: only a sign that the line is alive


def add(routes, tasks, *, allowed, write_allowed, feed=None):
    """Register the routes on an aiohttp route table.

    tasks: a service.Tasks, or None while the job store is unavailable (every route answers not_ready).
    feed: a feed.Feed over the same tasks, or None (the queue routes answer not_ready).
    allowed(request) raises when the peer or origin may not use local page routes.
    write_allowed(request) -> bool: the page's session and CSRF header check out."""
    from aiohttp import web

    def reply(value, status=200):
        return web.json_response(value, status=status, headers={'Cache-Control': 'no-store'},
                                 dumps=lambda v: json.dumps(v, ensure_ascii=False))

    def handler(write=False, queue=False):
        def wrap(work):
            async def route(request):
                try:
                    if tasks is None or queue and feed is None:
                        raise TaskError('not_ready', 'Tasks are unavailable on this server', status=503)
                    try:
                        allowed(request)
                        # A browser says where a request comes from; another site, or another program's page on
                        # this computer (same-site: another port), never reads or embeds a task, its preview or video.
                        if request.headers.get('Sec-Fetch-Site') in FOREIGN:
                            raise ValueError
                    except Exception:
                        raise TaskError('local_only', 'This address may not use tasks', status=403) from None
                    if write and not write_allowed(request):
                        raise TaskError('page_session_required', 'Open FreeVideo on this computer first', status=403)
                    try:
                        await asyncio.to_thread(tasks.jobs.require_owner)
                    except Exception as error:   # another FreeVideo process runs the tasks (agent/jobs.py)
                        view = getattr(error, 'view', None)
                        detail = view() if callable(view) else {}
                        raise TaskError(detail.get('code') or 'elsewhere', detail.get('message') or str(error), status=503,
                                        next=detail.get('next')) from None
                    return await work(request)
                except TaskError as error:
                    return reply(dict(error=error.view()), error.status)
                except Exception:
                    logging.getLogger(__name__).warning('Task route failed', exc_info=True)
                    return reply(dict(error=dict(code='internal', message='The task interface failed')), 500)
            return route
        return wrap

    def comfy_executor():
        return feed.comfy if feed is not None else getattr(tasks.jobs, 'port', None)

    def comfy_heard():
        if feed is not None:
            feed.comfy_changed()

    def comfy_task(prompt_id, state):
        return dict(id=comfy_waiting.task_id(prompt_id), kind='video', state=state, origin='comfy')

    def first_waiting(skip_comfy):
        """The id of the first task standing in the GPU line (skip_comfy: of the store's own), or None."""
        for entry in (feed.snapshot('page') if feed is not None else {'lines': {}})['lines'].get('gpu', []):
            if entry['position'] is not None and not entry['held'] and not (skip_comfy and comfy_waiting.prompt_of(entry['id'])):
                return entry['id']
        return None

    async def document(request):
        if request.content_type != 'application/json':
            raise TaskError('unsupported_media_type', 'Send JSON', status=415)
        # A request that came in chunks says no size: it is counted as it is read.
        body = bytearray()
        while (request.content_length or 0) <= BODY_LIMIT and len(body) <= BODY_LIMIT and (part := await request.content.read(1 << 16)):
            body += part
        if (request.content_length or 0) > BODY_LIMIT or len(body) > BODY_LIMIT:
            raise TaskError('too_large', 'A task request is at most 1 MiB', status=413)
        try:
            return json.loads(bytes(body))
        except ValueError:
            raise TaskError('bad_request', 'The body is not JSON') from None

    def identity(request):
        return request.match_info['id']

    @routes.post(PREFIX)
    @handler(write=True)
    async def submit(request):
        value = await document(request)
        with canvas_origin.asked_by(request):
            task, replay = await asyncio.to_thread(tasks.submit, value, owner='page')
        await tasks.jobs.tick()
        task = await asyncio.to_thread(tasks.get, task['id'], owner='page')
        return reply(dict(task=task), 200 if replay else 201)

    @routes.get(PREFIX)
    @handler()
    async def listing(request):
        active = request.query.get('active')
        try:
            limit = int(request.query.get('limit', '50'))
        except ValueError:
            raise TaskError('bad_request', 'limit is a number', 'limit') from None
        value = await asyncio.to_thread(tasks.list, owner='page', limit=limit,
                                        active=None if active is None else active in ('1', 'true'))
        return reply(dict(tasks=value))

    # The queue's own paths come before /{id}, which would otherwise read "queue" and "ws" as task ids.
    def queue_text(value):
        return json.dumps(dict(type='queue', queue=value), ensure_ascii=False, separators=(',', ':'))

    @routes.get(PREFIX + '/queue')
    @handler(queue=True)
    async def queue_read(request):
        after, epoch = request.query.get('after'), request.query.get('epoch')
        try:
            wait = min(WAIT_LIMIT, max(0., float(request.query.get('wait', '0') or 0)))
            after = int(after) if after is not None else None
        except ValueError:
            raise TaskError('bad_request', 'after is a revision and wait a number of seconds', 'after') from None
        if after is not None and wait and (epoch is None or epoch == feed.epoch):
            deadline = asyncio.get_running_loop().time() + wait
            with feed.subscribe() as waiter:
                while feed.revision <= after:
                    left = deadline - asyncio.get_running_loop().time()
                    if left <= 0 or not await waiter.changed(left):
                        break
        return reply(dict(queue=await asyncio.to_thread(feed.snapshot, 'page')))

    @routes.get(PREFIX + '/queue/accuracy')
    @handler()
    async def queue_accuracy(request):
        value = await asyncio.to_thread(tasks.accuracy)
        return reply(dict(accuracy=dict(value, runs=value['runs'][-200:])))

    @routes.post(PREFIX + '/queue')
    @handler(write=True, queue=True)
    async def queue_pause(request):
        value = await document(request)
        if not isinstance(value, dict) or set(value) != {'paused'} or type(value['paused']) is not bool:
            raise TaskError('bad_request', 'Send {"paused": true} or {"paused": false}', 'paused')
        await asyncio.to_thread(feed.pause, value['paused'])
        if not value['paused']:
            await tasks.jobs.tick()
        return reply(dict(queue=await asyncio.to_thread(feed.snapshot, 'page')))

    @routes.post(PREFIX + '/cancel')
    @handler(write=True)
    async def cancel_many(request):
        value = await document(request)
        ids = value.get('ids') if isinstance(value, dict) else None
        if not (isinstance(value, dict) and len(value) == 1 and (
                value.get('all') is True
                or isinstance(value.get('canvas'), str) and 0 < len(value['canvas']) <= 200
                or isinstance(ids, list) and 0 < len(ids) <= 500 and all(isinstance(i, str) for i in ids))):
            raise TaskError('bad_request', 'Send one of {"canvas": id}, {"ids": [id, ...]} or {"all": true}')
        comfy = [] if value.get('canvas') is not None else (
            [comfy_waiting.prompt_of(i) for i in ids if comfy_waiting.prompt_of(i)] if ids is not None else
            [comfy_waiting.prompt_of(e['id']) for e in (await asyncio.to_thread(feed.snapshot, 'page'))['lines'].get('gpu', [])
             if comfy_waiting.prompt_of(e['id'])] if feed is not None else [])
        value = await asyncio.to_thread(tasks.cancel_many, owner='page', canvas=value.get('canvas'),
                                        ids=None if ids is None else [i for i in ids if not comfy_waiting.prompt_of(i)])
        # The videos waiting in ComfyUI go too (the whole queue, or those named).
        for prompt_id in comfy:
            status = await asyncio.to_thread(comfy_waiting.cancel, comfy_executor(), prompt_id)
            if status in ('cancelled', 'cancelling'):
                value['cancelled'].append(comfy_waiting.task_id(prompt_id))
            else:
                value['failed'].append(dict(id=comfy_waiting.task_id(prompt_id), code='not_found', message='No task has this id'))
        if comfy:
            comfy_heard()
        # The work in hand that stopped leaves the GPU free: the next task still waiting starts now.
        await tasks.jobs.tick()
        return reply(value)

    @routes.get(PREFIX + '/ws')
    @handler(queue=True)
    async def queue_socket(request):
        socket = web.WebSocketResponse(heartbeat=20.)
        if not socket.can_prepare(request).ok:
            raise TaskError('bad_request', 'This path is a WebSocket')
        await socket.prepare(request)

        async def drain():
            # Reading the socket is what notices the page going away. The page asks only whether the line is alive
            # (app/src/core/lifeline.ts); its answer is the only thing sent from here.
            async for message in socket:
                if message.type == web.WSMsgType.TEXT and message.data == 'ping':
                    await socket.send_str('{"type":"pong"}')
        reader = asyncio.ensure_future(drain())
        # The pages of this computer hear of the private folder on this line (page_service.tell_local).
        from .. import private_routes
        near = getattr(request.app.get('page_host'), 'local_pages', None)
        if near is not None and private_routes.here(request):
            near.add(socket)
        try:
            with feed.subscribe() as waiter:
                # A line that closed is noticed at once, not at the next reading: FreeVideo waits for it when it ends.
                reader.add_done_callback(lambda _: waiter.event.set())
                await socket.send_str(json.dumps(dict(type='hello', v=1, epoch=feed.epoch, revision=feed.revision)))
                sent = None
                while not socket.closed and not reader.done():
                    value = await asyncio.to_thread(feed.snapshot, 'page')
                    text = queue_text(value)
                    # as_of moves with every reading; a page hears again only when something else did.
                    same = queue_text(dict(value, as_of=None))
                    if same != sent:
                        sent = same
                        await socket.send_str(text)
                    await waiter.changed(PROGRESS_SECONDS if value['counts']['running'] else IDLE_SECONDS)
        except (ConnectionError, asyncio.CancelledError, RuntimeError):
            pass
        except Exception:  # noqa: BLE001 - the page reconnects and reads the queue again
            logging.getLogger(__name__).warning('The queue socket failed', exc_info=True)
        finally:
            if near is not None:
                near.discard(socket)
            reader.cancel()
            await socket.close()
        return socket

    @routes.get(PREFIX + '/{id}')
    @handler()
    async def read(request):
        try:
            wait = min(WAIT_LIMIT, max(0., float(request.query.get('wait', '0') or 0)))
        except ValueError:
            raise TaskError('bad_request', 'wait is a number of seconds', 'wait') from None
        changes = tasks.watch(identity(request), owner='page')
        try:
            _, task = await changes.__anext__()
            if wait and task['state'] in ('waiting', 'queued', 'running', 'cancelling'):
                try:
                    _, task = await asyncio.wait_for(changes.__anext__(), wait)
                except (asyncio.TimeoutError, StopAsyncIteration):
                    pass
        finally:
            await changes.aclose()
        return reply(dict(task=task))

    @routes.post(PREFIX + '/{id}/cancel')
    @handler(write=True)
    async def cancel(request):
        prompt_id = comfy_waiting.prompt_of(identity(request))
        if prompt_id:
            status = await asyncio.to_thread(comfy_waiting.cancel, comfy_executor(), prompt_id)
            if status not in ('cancelled', 'cancelling'):
                raise TaskError('not_found', 'No task has this id', status=404)
            comfy_heard()
            return reply(dict(task=comfy_task(prompt_id, status)))
        task = await asyncio.to_thread(tasks.cancel, identity(request), owner='page')
        return reply(dict(task=task))

    @routes.post(PREFIX + '/{id}/move')
    @handler(write=True)
    async def move(request):
        value = await document(request)
        if not isinstance(value, dict) or set(value) - {'before', 'priority'}:
            raise TaskError('bad_request', 'Send {"before": <task id> | null, "priority": ...}')
        before = value.get('before')
        if before is not None and not isinstance(before, str):
            raise TaskError('bad_request', 'before is a task id or null', 'before')
        prompt_id = comfy_waiting.prompt_of(identity(request))
        if prompt_id:
            # Only first: ahead of the first task waiting (its own kind first, or the store's, which come after).
            if before is None or before not in (await asyncio.to_thread(first_waiting, False), await asyncio.to_thread(first_waiting, True)):
                raise TaskError('not_movable', 'A video waiting in the queue can only be put first', 'before', status=409)
            status = await asyncio.to_thread(comfy_waiting.first, comfy_executor(), prompt_id)
            if status not in ('moved', 'first'):
                raise TaskError('not_found' if status == 'finished' else 'not_movable',
                                'No task has this id' if status == 'finished' else 'This video can no longer be moved',
                                status=404 if status == 'finished' else 409)
            comfy_heard()
            return reply(dict(task=comfy_task(prompt_id, 'waiting')))
        if comfy_waiting.prompt_of(before):
            # ComfyUI runs its own queue first: ahead of one of its videos is the front of the store's waiting tasks.
            before = await asyncio.to_thread(first_waiting, True)
            if before == identity(request):
                return reply(dict(task=await asyncio.to_thread(lambda: tasks.view(tasks._row(identity(request), 'page')))))
        task = await asyncio.to_thread(tasks.move, identity(request), owner='page', before=before,
                                       priority=value.get('priority'))
        return reply(dict(task=task))

    @routes.post(PREFIX + '/{id}/hold')
    @handler(write=True)
    async def hold(request):
        value = await document(request)
        if not isinstance(value, dict) or set(value) != {'held'} or type(value['held']) is not bool:
            raise TaskError('bad_request', 'Send {"held": true} or {"held": false}', 'held')
        if comfy_waiting.prompt_of(identity(request)):
            raise TaskError('not_movable', 'A video waiting in the queue cannot be set aside', status=409)
        task = await asyncio.to_thread(tasks.hold, identity(request), owner='page', held=value['held'])
        await tasks.jobs.tick()
        return reply(dict(task=task))

    @routes.post(PREFIX + '/{id}/resume')
    @handler(write=True)
    async def resume(request):
        task = await asyncio.to_thread(tasks.resume, identity(request), owner='page')
        await tasks.jobs.tick()
        return reply(dict(task=task))

    @routes.get(PREFIX + '/{id}/parts')
    @handler()
    async def parts(request):
        return reply(dict(parts=await asyncio.to_thread(tasks.parts, identity(request), owner='page')))

    @routes.post(PREFIX + '/{id}/parts/{part}/text')
    @handler(write=True)
    async def part_text(request):
        value = await document(request)
        try:
            number = int(request.match_info['part'])
        except ValueError:
            raise TaskError('not_found', 'This video has no such part', 'part', status=404) from None
        text = value.get('text') if isinstance(value, dict) else None
        with canvas_origin.asked_by(request):
            return reply(dict(parts=await asyncio.to_thread(tasks.set_part_text, identity(request), number, text,
                                                            owner='page')))

    @routes.get(PREFIX + '/{id}/events')
    @handler()
    async def events(request):
        stream = None
        async for event, task in tasks.watch(identity(request), owner='page',
                                             last=request.headers.get('Last-Event-ID') or None):
            if stream is None:
                stream = web.StreamResponse(headers={'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store',
                                                     'X-Content-Type-Options': 'nosniff'})
                await stream.prepare(request)
            name = 'task' if task['state'] in ('waiting', 'queued', 'running', 'cancelling') else 'done'
            await stream.write(('id: %s\nevent: %s\ndata: %s\n\n' % (
                event, name, json.dumps(task, ensure_ascii=False, separators=(',', ':')))).encode())
        if stream is None:
            # Already final and the client saw this state: nothing new to send.
            return web.Response(status=204, headers={'Cache-Control': 'no-store'})
        return stream

    @routes.get(PREFIX + '/{id}/preview')
    @handler()
    async def preview(request):
        data = await tasks.preview(identity(request), owner='page')
        return web.Response(body=data, content_type='image/jpeg', headers={
            'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

    @routes.get(PREFIX + '/{id}/result')
    @handler()
    async def result(request):
        path, kind = await asyncio.to_thread(tasks.result, identity(request), owner='page')
        return web.FileResponse(path, headers={'Content-Type': kind, 'Cache-Control': 'private, no-store',
                                               'X-Content-Type-Options': 'nosniff'})
