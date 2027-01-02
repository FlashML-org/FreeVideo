"""Canvas routes on the aiohttp server FreeVideo runs in.

HTTP under /freevideo/canvas/v1 reads and changes canvases (canvas_store); a WebSocket per open canvas carries
every committed change to the other pages, and object views (job progress, new versions) sent through publish().
Reads and the WebSocket follow the same peer, Host and Origin rules as the Agent's page routes; writes also need
the X-FreeVideo-Canvas header, which a page on another site cannot send without a preflight this server never
grants, and, through the sign-in proxy, the device's CSRF proof.
"""
from __future__ import annotations

import asyncio
import errno
import json
import logging
from pathlib import Path
import re
import sqlite3
import time
import weakref

from . import canvas_origin, canvas_store
from .canvas_store import CanvasError, CanvasStore, deleted, wire
from .tiers import on_mac

PREFIX = '/freevideo/canvas/v1'
WRITE_HEADER = 'X-FreeVideo-Canvas'
MAX_BODY = canvas_store.STORED_MOST            # a change or an import carries at most what a canvas can store
MOST_REFS = 2000
AT_WORK = ('waiting', 'queued', 'running')    # an object view's states before its end
MAX_SOCKETS = 256
STATUS = {'not_found': 404, 'stale_revision': 409, 'idempotency_conflict': 409, 'nothing_to_undo': 409, 'invalid': 400,
          'too_large': 413, 'link_refused': 400, 'undo_blocked': 409}
CLIENT = re.compile(r'^[A-Za-z0-9:_-]{1,64}$')
log = logging.getLogger(__name__)


def default_path():
    from .paths import data_root
    return data_root() / 'canvas' / 'canvas.db'


class Canvases:
    """What other parts of FreeVideo use: the store, publish() to the pages of a canvas, and the object resolver."""

    def __init__(self, store):
        self.store = store
        self.sockets = {}
        self.loop = None
        # The object layer's views: resolve(refs) -> {ref: view} for a set of references such as 'job:<id>';
        # empty until that layer sets it.
        self.resolve = lambda refs: {}
        # cancel(job id) for a job the object layer runs; None until that layer sets it.
        self.cancel = None
        # of_film(job id): a take of a film, which goes on without the film's canvas. The object layer sets it too.
        self.of_film = lambda job: False
        # listener(canvas, message) for every message published, on the server's loop (the Agent's long wait).
        self.listeners = []
        # asked(canvas, act, page) -> (sentence, its assistant) a page's change was asked for, or None: set by the Agent's routes.
        self.asked = lambda canvas, act, page: None
        # For route modules that extend the canvas API (script breakdown, the Agent's routes): the same route table,
        # guard and reply as these routes, set by register().
        self.routes = self.guarded = self.reply = self.author = None

    def stopped_by_delete(self, document):
        """The jobs that end when the canvas is deleted: [job id]."""
        return [job for job in self.running(document) if not self.of_film(job)]

    def running(self, document):
        """The jobs still being made for the cards the canvas has now (removed cards left out): [job id]."""
        from .canvas_bridge import places_in
        refs = [ref for ref in places_in(document) if ref.startswith('job:')]
        views = (self.resolve(refs) or {}) if refs else {}
        return sorted(ref[4:] for ref in refs if (views.get(ref) or {}).get('state') in ('waiting', 'queued', 'running'))

    def objects(self, document):
        """The views of every object the document names, removed cards and versions included."""
        try:
            found = canvas_store.refs(document)
            return (self.resolve(found) or {}) if found else {}
        except Exception:
            log.warning('[FreeVideo] Canvas object views unavailable', exc_info=True)
            return {}

    def committed(self, canvas, result, kind, operations):
        """Tell the pages of `canvas` about a change the store committed, and return the caller's answer.

        Every writer (the page routes, the Agent's routes, the built-in assistant) goes through here, so each page
        hears the same message whoever made the change. A replayed change was heard the first time."""
        if not result.get('replayed'):
            turn = canvas_store.TURN.get()      # the sentence an assistant works on; a person's own change has none
            self.publish(canvas, dict(type='ops', revision=result['revision'], key=result['key'], by=result['by'], kind=kind,
                                      ops=operations, patches=result['patches'], **(dict(turn=turn) if turn else {})))
        return dict(revision=result['revision'], applied=True, replayed=result.get('replayed', False), patches=result['patches'])

    def publish(self, canvas, message, page=None):
        """Send `message` to every page that has `canvas` open, or only to `page` (author()). Callable from any thread."""
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            loop.create_task(self._send(canvas, message, page))
        else:
            loop.call_soon_threadsafe(lambda: loop.create_task(self._send(canvas, message, page)))

    async def _send(self, canvas, message, page=None):
        for listener in list(self.listeners) if page is None else ():      # what one page is asked is nobody else's to hear
            try:
                listener(canvas, message)
            except Exception:
                log.warning('[FreeVideo] A canvas listener failed', exc_info=True)
        text = json.dumps(message, ensure_ascii=False, separators=(',', ':'))

        async def send(socket):
            try:
                await socket.send_str(text)
            except (ConnectionError, RuntimeError):
                pass
        # Side by side: a page that stopped reading (a phone put away) would hold up every page after it.
        await asyncio.gather(*(send(socket) for socket in list(self.sockets.get(canvas, ()))
                               if not socket.closed and (page is None or socket.get('page') == page)))

    async def ended_since(self, views):
        """The views just sent, of the runs that have ended since they were read. A run's end is told once, by the look that
        follows it: a view read before the end and sent after it would leave the card at work for good."""
        refs = [ref for ref, view in views.items() if ref.startswith('job:') and view.get('state') in AT_WORK]
        if not refs or self.resolve is None:
            return {}
        now = await asyncio.to_thread(self.resolve, refs)
        return {ref: view for ref, view in now.items() if view.get('state') not in (*AT_WORK, 'missing')}


def write_over_when_quiet(canvases, path, making, wait=time.sleep):
    """canvas_store.write_over_earlier, once nobody has a canvas open and nothing is being made: saving waits for it."""
    wait(300)
    while True:
        try:
            if not any(canvases.sockets.values()) and not making() and canvas_store.write_over_earlier(path) is not False:
                return
        except Exception:
            log.warning('[FreeVideo] What the canvases said earlier could not be written over.', exc_info=True)
            return
        wait(600)


def default_held():
    """output/FreeVideo/.canvas: a folder of plain records the private-file cleanup of every version reads."""
    from . import host
    try:
        return Path(host.folders().get_output_directory()) / 'FreeVideo' / '.canvas'
    except (ImportError, AttributeError, TypeError):
        return None


def measured(ref):
    """(width, height) of an uploaded picture or video as it is shown, a phone's turn applied; None when it cannot be read."""
    from . import host
    from .canvas_legacy import pixel_size
    from .canvas_objects import parse
    try:
        root = Path(host.folders().get_input_directory()).resolve()
        path = root / parse(ref)[1]
        return pixel_size(path) if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root) else None
    except Exception:  # noqa: BLE001 - a size that cannot be read never holds up the change
        return None


def half_character(value, path=''):
    """Where `value` (parsed JSON) holds half of a character pair, as the store's errors name a place; None when all is whole."""
    if isinstance(value, str):
        return path if re.search('[\ud800-\udfff]', value) else None
    rows = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for name, item in rows:
        if isinstance(name, str) and half_character(name) is not None:
            return path                          # a name that is itself cut cannot be sent back
        found = half_character(item, f"{path}/{'operations' if (path, name) == ('', 'ops') else name}")
        if found is not None:
            return found
    return None


def register(server=None, *, path=None, held_dir=None):
    from aiohttp import WSMsgType, web
    from .agent import access
    from .agent.jobs import JobError
    from . import proxy_identity
    if server is None:
        from . import host
        server = host.server()  # ComfyUI's server, or FreeVideo's own page service
    if server is None or getattr(server, '_freevideo_canvas', None) is not None:
        return getattr(server, '_freevideo_canvas', None)
    try:
        store = CanvasStore(path or default_path(), held_dir=held_dir if held_dir is not None else default_held(), measure=measured, later=True)
    except Exception as error:
        log.warning('[FreeVideo] Canvas storage unavailable (%s); canvas routes are off.', type(error).__name__)
        return None
    try:
        store.db
    except (OSError, sqlite3.OperationalError) as error:
        log.warning('[FreeVideo] Canvas storage cannot be opened now (%s); it is tried again when it is used.', type(error).__name__)
    except sqlite3.Error as error:       # a damaged file stays so
        log.warning('[FreeVideo] Canvas storage unavailable (%s); canvas routes are off.', type(error).__name__)
        return None

    def rebuild():
        details = True      # once: a database that stays broken is tried each minute
        while True:
            try:
                return store.rebuild_held()
            except Exception:
                log.warning('[FreeVideo] The list of files the canvases use could not be rebuilt.', exc_info=details)
                details = False
            # A database that cannot be opened now (a full disk) is tried again: here, and by each request.
            if 'db' in vars(store):
                return
            time.sleep(60)
    import threading
    rebuilding = threading.Thread(target=rebuild, name='freevideo-canvas-held', daemon=True)
    rebuilding.start()
    canvases = server._freevideo_canvas = Canvases(store)
    canvases.rebuilding = rebuilding

    def making():
        queue = getattr(server, 'prompt_queue', None)
        return queue is not None and any(queue.get_current_queue())
    threading.Thread(target=write_over_when_quiet, args=(canvases, store.path, making), name='freevideo-canvas-quiet', daemon=True).start()
    routes = server.routes

    def reply(value, status=200):
        return web.json_response(value, status=status, headers={'Cache-Control': 'no-store'},
                                 dumps=lambda v: json.dumps(v, ensure_ascii=False, separators=(',', ':')))

    def allowed(request, *, write):
        access.check(request, local=True, lan=True)
        if write:
            if request.headers.get(WRITE_HEADER) != '1':
                raise JobError('page_session_required', 'Write header missing')
            if proxy_identity.trusted(request) and not proxy_identity.check_csrf(request):
                raise JobError('page_session_required', 'CSRF proof missing')

    async def read_json(request, most):
        if request.content_length is not None and request.content_length > most:
            raise CanvasError('too_large', 'The request is larger than this route accepts.')
        # read(n) returns what has arrived, up to n: keep reading to the end or past the limit.
        parts, size = [], 0
        while True:
            part = await request.content.read(most + 1 - size)
            if not part:
                break
            parts.append(part)
            size += len(part)
            if size > most:
                raise CanvasError('too_large', 'The request is larger than this route accepts.')
        data = b''.join(parts)
        try:
            value = json.loads(data or b'{}')
        except (ValueError, UnicodeDecodeError):
            raise CanvasError('invalid', 'The body is not JSON.', path='') from None
        if not isinstance(value, dict):
            raise CanvasError('invalid', 'The body is a JSON object.', path='')
        # Only an escape can spell half of a character pair (a page writes a text cut inside an emoji so). The database and
        # every file refuse it, so the change is refused here for good: as a failed save the page would send it for ever.
        cut = half_character(value) if b'\\u' in data else None
        if cut is not None:
            raise CanvasError('invalid', 'text made of whole characters (half of a character pair cannot be stored)', path=cut)
        return value

    def guarded(write, most=None):
        def wrap(handler):
            async def wrapped(request):
                canvases.loop = asyncio.get_running_loop()
                try:
                    allowed(request, write=write)
                    body = await read_json(request, most or MAX_BODY) if write else None
                    with canvas_origin.asked_by(request):
                        return await handler(request, body)
                except JobError as error:
                    return reply(dict(error=error.code, message=error.message), 403)
                except CanvasError as error:
                    return reply(error.view(), STATUS.get(error.code, 400))
                except RecursionError:
                    return reply(dict(error='invalid', message='The body nests too deeply.'), 400)
                except sqlite3.DataError:
                    return reply(dict(error='too_large', message='The change is larger than the database can store.'), 413)
                except Exception as error:
                    log.warning('[FreeVideo] Canvas request failed', exc_info=True)
                    if isinstance(error, sqlite3.OperationalError) and 'disk is full' in str(error) or getattr(error, 'errno', None) == errno.ENOSPC:
                        return reply(dict(error='disk_full', message='The canvas could not be saved: the disk is full.'), 507)
                    # 503 says "starting" to the page, which waits: a database that never opened is an error, unless it is only in use.
                    waits = 'db' in vars(store) or isinstance(error, sqlite3.OperationalError) and 'locked' in str(error)
                    from .failure_details import own_line
                    line = own_line(error)
                    return reply(dict(error='unavailable', message='The canvas could not be read or saved.', **(dict(raised_at=line) if line else {})), 503 if waits else 500)
            return wrapped
        return wrap

    canvases.routes, canvases.guarded, canvases.reply = routes, guarded, reply

    def base(body):
        # A page always says which revision it saw; only FreeVideo's own bookkeeping may apply to the latest.
        value = body.get('base_revision')
        if isinstance(value, bool) or not isinstance(value, int):
            raise CanvasError('invalid', 'the revision the change was based on', path='/base_revision')
        return value

    def by(request, client=None):
        """Who made a change, for undo: the page's client name ('page' when it sends none), with the signed-in device
        when it came through the sign-in proxy, so one device's undo never takes back another's. 'server', 'agent:...'
        and 'assistant...' name FreeVideo's own writers, in any case: a page cannot claim them."""
        client = request.headers.get('X-FreeVideo-Client', '') if client is None else client
        if not client:
            client = 'page'
        elif not CLIENT.match(client):
            raise CanvasError('invalid', 'a client name of 1-64 letters, digits, :, _ or -', path='/headers/X-FreeVideo-Client')
        elif client.lower() == 'server' or client.lower().startswith(('agent:', 'assistant')):
            raise CanvasError('invalid', 'a client name other than those FreeVideo writes as', path='/headers/X-FreeVideo-Client')
        device = proxy_identity.device(request)
        return f'{client}@{device}' if device else client

    canvases.author = by
    committed = canvases.committed

    @routes.get(PREFIX + '/canvases')
    @guarded(False)
    async def listing(request, body):
        project = request.query.get('project') or None
        # ?deleted=1: the canvases in Recently deleted instead of those in the list.
        rows = await asyncio.to_thread(lambda: store.list(project, deleted=request.query.get('deleted') in ('1', 'true')))
        return reply(dict(canvases=await asyncio.to_thread(covered, rows)))

    def covered(rows):
        """Each row's cover, a reference, becomes {ref, poster}: the picture the object layer shows for it (null while it
        shows none, so the page draws the empty cover)."""
        refs = {row['cover'] for row in rows if row.get('cover')}
        views = (canvases.resolve(refs) or {}) if refs else {}
        for row in rows:
            ref = row.pop('cover', None)
            poster = (views.get(ref) or {}).get('poster') if ref else None
            row['cover'] = dict(ref=ref, poster=poster) if poster else None
        return rows

    @routes.post(PREFIX + '/canvases')
    @guarded(True)
    async def create(request, body):
        result = await asyncio.to_thread(store.create, project=body.get('project'), episode=body.get('episode'),
                                         title=body.get('title'), document=body.get('doc'))
        return reply(result, 201)

    @routes.get(PREFIX + '/canvases/{id}')
    @guarded(False)
    async def read(request, body):
        # One in Recently deleted is not there until it is recovered: the page opens the latest canvas instead.
        await asyncio.to_thread(store.listed, request.match_info['id'])
        found = await asyncio.to_thread(store.get, request.match_info['id'])
        objects = await asyncio.to_thread(canvases.objects, found['document'])
        return reply(dict(id=found['id'], title=found['title'], project=found['project'], episode=found['episode'],
                          number=found['number'], deleted_at=found['deleted_at'], mac=on_mac(),
                          revision=found['revision'], doc=wire(found['document']), objects=objects))

    # Many canvases: a name of its own, a copy, Recently deleted (app/API.md "Canvases").
    @routes.post(PREFIX + '/canvases/{id}/rename')
    @guarded(True)
    async def rename(request, body):
        return reply(await asyncio.to_thread(store.rename, request.match_info['id'], body.get('title')))

    @routes.get(PREFIX + '/canvases/{id}/running')
    @guarded(False)
    async def running(request, body):
        found = await asyncio.to_thread(canvases.store.get, request.match_info['id'])
        jobs = await asyncio.to_thread(canvases.stopped_by_delete, found['document'])
        return reply(dict(count=len(jobs), jobs=jobs))

    @routes.post(PREFIX + '/canvases/{id}/copy')
    @guarded(True)
    async def copy(request, body):
        # What is still being made is not copied: a copy has the cards, not the jobs.
        def make():
            found = canvases.store.get(request.match_info['id'])
            return canvases.store.copy(found['id'], body.get('title'), without=['job:' + job for job in canvases.running(found['document'])])
        return reply(await asyncio.to_thread(make), 201)

    @routes.post(PREFIX + '/canvases/{id}/delete')
    @guarded(True)
    async def delete(request, body):
        # The jobs still being made for it are cancelled; a work they had finished stays in the library.
        author = by(request)

        def remove():
            found = canvases.store.get(request.match_info['id'])
            jobs = canvases.stopped_by_delete(found['document']) if found['deleted_at'] is None else []
            cancelled = 0
            for job in jobs:
                try:
                    if canvases.cancel is not None:
                        canvases.cancel(job)
                        cancelled += 1
                except Exception:
                    log.warning('[FreeVideo] A job of a deleted canvas could not be cancelled', exc_info=True)
            return dict(canvases.store.delete(found['id']), cancelled=cancelled)
        answer = await asyncio.to_thread(remove)
        # The other pages that have it open leave it; the page that asked moves on by itself.
        canvases.publish(answer['id'], dict(type='gone', by=author))
        return reply(answer)

    @routes.post(PREFIX + '/canvases/{id}/recover')
    @guarded(True)
    async def recover(request, body):
        return reply(await asyncio.to_thread(store.recover, request.match_info['id']))

    @routes.post(PREFIX + '/canvases/{id}/erase')
    @guarded(True)
    async def erase(request, body):
        return reply(await asyncio.to_thread(store.erase, request.match_info['id']))

    @routes.post(PREFIX + '/canvases/{id}/ops')
    @guarded(True)
    async def operations(request, body):
        canvas = request.match_info['id']
        ops, author = body.get('ops'), by(request)
        # What the page changes for something an assistant asked it to do belongs to that sentence (agent/canvas_acts).
        asked = canvases.asked(canvas, body['act'], author) if body.get('act') is not None else None
        if asked is None:
            result = await asyncio.to_thread(store.apply, canvas, base(body), body.get('key'), ops, by=author)
            return reply(committed(canvas, result, 'change', ops))
        turn, author = asked
        working = canvas_store.TURN.set(turn)
        try:
            result = await asyncio.to_thread(store.apply, canvas, base(body), body.get('key'), ops, by=author)
            return reply(committed(canvas, result, 'change', ops))
        finally:
            canvas_store.TURN.reset(working)

    def step(name):
        async def handler(request, body):
            canvas = request.match_info['id']
            # Undo can name one of the author's changes ({revision}): that one only, their later ones stay.
            chosen = dict(revision=body['revision']) if name == 'undo' and body.get('revision') is not None else {}
            result = await asyncio.to_thread(getattr(store, name), canvas, base(body), body.get('key'), by=by(request), **chosen)
            # What stayed as it is now because a later change made it different (the page says so).
            return reply(dict(committed(canvas, result, name, [dict(op=name)]), skipped=result.get('skipped', [])))
        return handler

    routes.post(PREFIX + '/canvases/{id}/undo')(guarded(True)(step('undo')))
    routes.post(PREFIX + '/canvases/{id}/redo')(guarded(True)(step('redo')))

    @routes.post(PREFIX + '/objects/missing')
    @guarded(True)
    async def gone(request, body):
        # Which of what a saved workflow names (its media) are not there any more, asked before its cards are put down; and how the
        # others look, so that a card is drawn with its picture from the first moment.
        refs = body.get('refs')
        if not isinstance(refs, list) or len(refs) > MOST_REFS or not all(isinstance(ref, str) for ref in refs):
            raise CanvasError('invalid', 'Send the references as a list.')
        views = await asyncio.to_thread(canvases.resolve, sorted(set(refs))) if refs else {}
        gone = [ref for ref in refs if ((views or {}).get(ref) or {}).get('state') == 'missing']
        return reply(dict(missing=gone, views={ref: view for ref, view in (views or {}).items() if view and ref not in gone}))

    @routes.get(PREFIX + '/canvases/{id}/history')
    @guarded(False)
    async def history(request, body):
        return reply(dict(snapshots=await asyncio.to_thread(store.history, request.match_info['id'])))

    @routes.get(PREFIX + '/canvases/{id}/history/{snapshot}')
    @guarded(False)
    async def preview(request, body):
        document = await asyncio.to_thread(store.snapshot, request.match_info['id'], request.match_info['snapshot'])
        return reply(dict(doc=wire(document), objects=await asyncio.to_thread(canvases.objects, document)))

    @routes.get(PREFIX + '/canvases/{id}/deleted')
    @guarded(False)
    async def removed(request, body):
        found = await asyncio.to_thread(store.get, request.match_info['id'])
        return reply(dict(items=deleted(found['document']), objects=await asyncio.to_thread(canvases.objects, found['document'])))

    @routes.post(PREFIX + '/canvases/{id}/restore')
    @guarded(True)
    async def restore(request, body):
        canvas = request.match_info['id']
        snapshot = body.get('snapshot')
        result = await asyncio.to_thread(store.restore_snapshot, canvas, base(body), body.get('key'), snapshot,
                                         by=by(request))
        return reply(committed(canvas, result, 'restore', [dict(op='restore_snapshot', snapshot=snapshot)]))

    @routes.get(PREFIX + '/ws')
    async def socket(request):
        canvases.loop = asyncio.get_running_loop()
        try:
            allowed(request, write=False)
        except JobError as error:
            return reply(dict(error=error.code, message=error.message), 403)
        canvas = request.query.get('canvas', '')
        try:
            cursor = int(request.query.get('cursor', '-1'))
        except ValueError:
            cursor = -1
        try:
            await asyncio.to_thread(store.listed, canvas)
            start = await asyncio.to_thread(store.since, canvas, cursor)
        except CanvasError as error:
            return reply(error.view(), STATUS.get(error.code, 400))
        if sum(len(group) for group in canvases.sockets.values()) >= MAX_SOCKETS:
            return reply(dict(error='busy', message='Too many open canvas connections.'), 503)
        try:
            page = by(request, request.query.get('client', ''))     # a socket has no headers of its own to say it in
        except CanvasError as error:
            return reply(error.view(), STATUS.get(error.code, 400))
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=64 * 1024)
        ws['page'] = page
        await ws.prepare(request)
        group = canvases.sockets.setdefault(canvas, weakref.WeakSet())

        async def tell_ended(views):
            ended = await canvases.ended_since(views)
            if ended:
                await ws.send_json(dict(type='objects', views=ended),
                                   dumps=lambda v: json.dumps(v, ensure_ascii=False, separators=(',', ':')))
        # Join before catching up, then catch up from the store again: no commit falls between the two.
        group.add(ws)
        try:
            await ws.send_json(dict(type='hello', revision=start['revision']))
            start = await asyncio.to_thread(store.since, canvas, cursor)
            if start['type'] == 'reset':
                objects = await asyncio.to_thread(canvases.objects, start['document'])
                await ws.send_json(dict(type='reset', revision=start['revision'], doc=wire(start['document']), objects=objects),
                                   dumps=lambda v: json.dumps(v, ensure_ascii=False, separators=(',', ':')))
                await tell_ended(objects)
            else:
                if start['changes']:
                    await ws.send_json(dict(type='ops', **{'from': cursor}, to=start['revision'], changes=start['changes']),
                                       dumps=lambda v: json.dumps(v, ensure_ascii=False, separators=(',', ':')))
                # A page connecting again (again=1: its socket was cut, FreeVideo may have restarted), or for the first time
                # with a run still at work in what it read, gets the views as they are now: a run's end told while it was
                # not there (made, or interrupted by the restart) is not left "running".
                if request.query.get('again') == '1':
                    current = await asyncio.to_thread(store.get, canvas)
                    objects = await asyncio.to_thread(canvases.objects, current['document'])
                    if objects:
                        await ws.send_json(dict(type='objects', views=objects),
                                           dumps=lambda v: json.dumps(v, ensure_ascii=False, separators=(',', ':')))
                        await tell_ended(objects)
            # The joins that wait for their videos or are being made, whoever asked: told as they began, and not kept in the
            # document. All handed over at once, so none is said to wait after the word that it ended.
            joins = getattr(getattr(canvases, 'ops', None), 'joins', None)
            if joins is not None:
                await asyncio.gather(*(ws.send_json(row) for row in joins.under_way(canvas)))
            people = getattr(server, '_freevideo_canvas_script', None)
            if people is not None:      # the library may have got cards for the people of its shots since
                await asyncio.to_thread(people.opened, canvas, page)
            async for message in ws:
                if message.type == WSMsgType.TEXT and message.data == 'ping':
                    await ws.send_str('{"type":"pong"}')
                elif message.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
        finally:
            group.discard(ws)
            if not group:
                canvases.sockets.pop(canvas, None)
        return ws

    return canvases
