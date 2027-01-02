"""FreeVideo's own page service: FreeVideo's page and routes.

    python -m freevideo_engine.page_service --base <folder> [--listen 127.0.0.1] [--port 8190]

<folder> holds output/, input/, user/ and models/, laid out as in a ComfyUI folder, so works made inside ComfyUI stay
where they are. The service does not import torch or touch the GPU: generation runs in the engine's own processes.

Page files are served at /fv/<path>?v=<hash>, where <hash> is that file's own content hash. Asked for with its current
hash, a file is kept by the browser for a year and never asked for again; a FreeVideo update changes the hash of only
the files that changed, so only those are downloaded again (a remote page no longer fetches all ~30 MB per update).
A file asked for without its current hash (a stylesheet or picture named from code) is served with no-cache and an ETag: one cheap check, no download.
"""
import argparse
import asyncio
from datetime import datetime, timedelta
import hashlib
import json
import logging
import mimetypes
import os
from pathlib import Path
import secrets
import sys
import threading
from types import SimpleNamespace
import weakref

from aiohttp import web, WSMsgType
from aiohttp.abc import AbstractAccessLogger

from . import host, open_lines, proxy_identity, route_groups, service_ready, start_steps, startup_work
from .app_entry import CREATE
from .system import windows

WEB = Path(__file__).resolve().parents[1] / 'web'
STATIC = '/fv/'
FOREVER = 'public, max-age=31536000, immutable'


def file_hash(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as file:
        for block in iter(lambda: file.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()[:16]


def ready_threads(count=None):
    """The threads behind asyncio.to_thread, all of them running before anything else is begun.

    Windows lets a new thread run nothing while a library is being loaded, which takes seconds the first time. asyncio makes its
    threads only when a request needs one, and waits for it on the loop: the page then stood still until the library was there."""
    from concurrent.futures import ThreadPoolExecutor
    count = count or min(32, (os.cpu_count() or 1) + 4)         # as many as asyncio's own would have
    pool, go = ThreadPoolExecutor(count, thread_name_prefix='asyncio'), threading.Event()
    try:
        for _ in range(count):
            pool.submit(go.wait)        # held, so that the next one needs another thread
    except RuntimeError:                # no more of them to be had: those that are there do
        pass
    finally:
        go.set()
    return pool


class PageFiles:
    """Every page file under `root` and its content hash. A file is hashed again only when its size or time changed."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self._known = {}

    def manifest(self):
        """{relative path: hash}, read now."""
        found = {}
        for path in sorted(p for p in self.root.rglob('*') if p.is_file()):
            relative = path.relative_to(self.root).as_posix()
            info = path.stat()
            stamp = (info.st_size, info.st_mtime_ns)
            known = self._known.get(relative)
            if known is None or known[0] != stamp:
                known = self._known[relative] = (stamp, file_hash(path))
            found[relative] = known[1]
        for gone in set(self._known) - set(found):
            del self._known[gone]
        return found

    def hash(self, relative):
        """The current hash of one file (relative path), or None when it is not a page file."""
        path = page_file(self.root, relative)
        if path is None:
            return None
        info = path.stat()
        stamp = (info.st_size, info.st_mtime_ns)
        key = path.relative_to(self.root).as_posix()
        known = self._known.get(key)
        if known is None or known[0] != stamp:
            known = self._known[key] = (stamp, file_hash(path))
        return known[1]


def web_version(root=WEB, manifest=None):
    """A short hash of every page file's path and content hash; changes whenever any page file does."""
    manifest = PageFiles(root).manifest() if manifest is None else manifest
    digest = hashlib.sha256()
    for relative, value in sorted(manifest.items()):
        digest.update(relative.encode() + b'\0' + value.encode() + b'\0')
    return digest.hexdigest()[:16]


class PageHost:
    """What FreeVideo's route groups expect of a host: `routes`, `app` and `send_sync`, plus the page's websocket.

    There is no ComfyUI queue here (`prompt_queue` is None); routes that still read it answer as if it were empty.
    """
    prompt_queue = None
    last_prompt_id = None
    number = 0

    def __init__(self, *, web_root=WEB, version=None, listen='127.0.0.1', port=8190):
        self.args = SimpleNamespace(listen=listen, port=port, tls_keyfile=None, tls_certfile=None, disable_metadata=False)
        self.web_root = Path(web_root).resolve()
        self.files = PageFiles(self.web_root)
        self.version = version or web_version(manifest=self.files.manifest())
        self.routes = web.RouteTableDef()
        from . import service_work
        taking = service_work.middleware()
        self.taking = taking.state
        self.app = web.Application(client_max_size=1 << 34, middlewares=[same_machine, taking])
        self.app['page_host'] = self
        self.app['any_site'] = []
        self.sockets = {}
        self.local_pages = weakref.WeakSet()    # the sockets of pages opened on this computer, not through the access proxy
        self.client_id = None
        self.loop = None
        self.app.on_startup.append(self._started)
        open_lines.close_when_ending(self.app)

    async def _started(self, app):
        self.loop = asyncio.get_running_loop()
        if windows():
            self.loop.set_default_executor(ready_threads())

    def add_own_routes(self):
        """The service's own routes; added last so FreeVideo's route groups are matched first."""
        routes = web.RouteTableDef()

        # An address kept from an earlier version opens the page too. Never kept by the browser: an earlier version put
        # back answers its root itself.
        @routes.get('/')
        @routes.get('/index.html')
        async def page(request):
            query = request.rel_url.raw_query_string
            at = '/app/' if 'canvas' in request.query else CREATE   # an address that names a canvas opens that canvas
            return web.Response(status=302, headers={'Location': at + ('?' + query if query else ''),
                                                     'Cache-Control': 'no-store'})

        from . import engine_install_routes
        engine_install_routes.register(routes)
        from . import service_work
        service_work.add(routes, self, self.taking)

        @routes.get('/freevideo/service')
        async def service(request):
            # The launcher's health check: this answer says the port is FreeVideo's own service, which
            # ComfyUI's /system_stats could not.
            return web.json_response(dict(service='freevideo-pages', version=self.version, pid=os.getpid()),
                                     headers={'Cache-Control': 'no-store'})

        @routes.get(STATIC + '{path:.+}')
        async def static(request):
            relative = request.match_info['path']
            path = page_file(self.web_root, relative)
            current = await asyncio.to_thread(self.files.hash, relative) if path is not None else None
            if current is None:
                raise web.HTTPNotFound(headers={'Cache-Control': 'no-store'})
            kind = mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
            if path.suffix in ('.js', '.mjs'):
                kind = 'text/javascript'
            # With its current hash: this exact content, for good. Without it (or with an old one): always the current
            # file, checked each time; the file response's own ETag answers an unchanged file with 304, no body.
            cache = FOREVER if request.query.get('v') == current else 'no-cache'
            return web.FileResponse(path, headers={'Cache-Control': cache, 'Content-Type': kind,
                                                   'X-Content-Type-Options': 'nosniff'})

        @routes.get('/ws')
        async def socket(request):
            sid = request.query.get('clientId') or secrets.token_hex(16)
            ws = web.WebSocketResponse(heartbeat=30)
            await ws.prepare(request)
            self.sockets[sid] = ws
            from . import private_routes
            if private_routes.here(request):
                self.local_pages.add(ws)
            self.client_id = sid
            try:
                await ws.send_json(dict(type='status', data=dict(status=dict(exec_info=dict(queue_remaining=0)), sid=sid)))
                async for message in ws:
                    if message.type == WSMsgType.TEXT and message.data == 'ping':
                        await ws.send_str('{"type":"pong"}')
                    elif message.type == WSMsgType.ERROR:
                        break
            finally:
                self.local_pages.discard(ws)
                if self.sockets.get(sid) is ws:
                    del self.sockets[sid]
            return ws

        # ComfyUI answers every route at /api<path> too (server.py add_routes), and FreeVideo's pages ask both.
        self.app.add_routes(api_twins(self.routes, routes))
        self.app.add_routes(self.routes)
        self.app.add_routes(routes)

    async def send(self, event, data, sid=None):
        message = json.dumps(dict(type=event, data=data))
        targets = [self.sockets[sid]] if sid in self.sockets else [] if sid else list(self.sockets.values())
        for ws in targets:
            try:
                await ws.send_str(message)
            except (ConnectionError, RuntimeError):
                pass

    def send_sync(self, event, data, sid=None):
        """Send an event to the page from any thread, as ComfyUI's send_sync does."""
        if self.loop is None or self.loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            self.loop.create_task(self.send(event, data, sid))
        else:
            asyncio.run_coroutine_threadsafe(self.send(event, data, sid), self.loop)

    def tell_local(self, event):
        """The bare word `event` to the pages of this computer, from any thread; no other device learns of it."""
        async def tell():
            for ws in list(self.local_pages):
                try:
                    await ws.send_str(json.dumps(dict(type=event, data={})))
                except (ConnectionError, RuntimeError):
                    pass
        if self.loop is not None and not self.loop.is_closed():
            asyncio.run_coroutine_threadsafe(tell(), self.loop)

    def send_progress_text(self, text, node_id, sid=None):
        self.send_sync('progress_text', dict(node=node_id, text=text), sid)


def api_twins(*tables):
    """/api<path> for each route of `tables` that has no /api one yet, with the same handler (and so the same checks),
    as ComfyUI makes them: a page that asks /api/freevideo/library here is answered as it is inside ComfyUI. Not for
    the opened page itself or its files."""
    routes = [route for table in tables for route in table if isinstance(route, web.RouteDef)]
    taken = {(route.method, route.path) for route in routes}
    twins = web.RouteTableDef()
    for route in routes:
        path = '/api' + route.path
        if (route.path == '/' or route.path.startswith(('/api/', STATIC)) or (route.method, path) in taken):
            continue
        taken.add((route.method, path))
        twins.route(route.method, path, **route.kwargs)(route.handler)
    return twins


def page_file(root, relative):
    """The file under `root` named by a URL path, or None when it is missing or outside `root`."""
    if '\\' in relative or '\0' in relative:
        return None
    path = (root / relative).resolve()
    if path == root or root not in path.parents or not path.is_file():
        return None
    return path


@web.middleware
async def same_machine(request, handler):
    """While the service listens only on this machine, answer only requests addressed to this machine.

    A web page elsewhere can point its own name at 127.0.0.1 (DNS rebinding); the Host header then names that page,
    not this machine. A request from another page in the browser (a different Origin) may not change anything, and
    requests from other sites are not answered (from_another_site).
    """
    if from_another_site(request):
        raise web.HTTPForbidden(headers={'Cache-Control': 'no-store'})
    upgrade = request.headers.get('Upgrade', '').lower() == 'websocket'
    if request.app.get('loopback_only'):
        # The access proxy (LAN access) forwards its devices' own Host and proves its hop with a secret only it and this
        # service hold; it has already checked the token. Such a request is addressed to the device's own Host, not to
        # loopback, but a change from another page (an Origin other than that Host) is refused here as it is for loopback.
        relayed = proxy_identity.trusted(request)
        if not relayed and not loopback(host_name(request.host)):
            raise web.HTTPForbidden()
        origin = request.headers.get('Origin')
        if origin and (request.method not in ('GET', 'HEAD', 'OPTIONS') or upgrade):
            from urllib.parse import urlsplit
            parsed = urlsplit(origin)
            if relayed:
                if parsed.netloc.lower() != request.host.lower():
                    raise web.HTTPForbidden()
            elif not loopback(parsed.hostname or '') or parsed.port != request.url.port:
                raise web.HTTPForbidden()
    if upgrade and not same_origin(request):
        # The page's event stream: another site's page may not open it, whatever the service listens on.
        raise web.HTTPForbidden()
    return await handler(request)


def from_another_site(request):
    """Whether another site's page asked for this, by the browser's own word (Sec-Fetch-Site).

    Opening an address is a person's own act and stays: an access link in a chat, a bookmark, a link to a work or its
    download. A program, and a browser that does not say, are answered by the other checks as before. The page's event
    streams are judged by their Origin below, which every browser sends. A route whose files a frame without an origin
    of its own reads names its address in app['any_site'] (a list of path beginnings)."""
    if request.headers.get('Sec-Fetch-Site', '').strip().lower() not in ('cross-site', 'same-site'):
        return False
    if request.headers.get('Upgrade', '').lower() == 'websocket':
        return False
    if any(request.path.startswith(start) for start in request.app.get('any_site', ())):
        return False
    return not (request.method in ('GET', 'HEAD') and request.headers.get('Sec-Fetch-Mode', '').lower() == 'navigate'
                and request.headers.get('Sec-Fetch-Dest', '').lower() == 'document')


def loopback(name):
    """localhost, or any loopback address (127.0.0.0/8, ::1)."""
    import ipaddress
    name = (name or '').strip('[]').lower()
    if name == 'localhost':
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def host_name(value):
    """The name in a Host header: 127.0.0.1:8190, localhost, [::1] and [::1]:8190 alike."""
    from urllib.parse import urlsplit
    try:
        return (urlsplit('//' + (value or '')).hostname or '').lower()
    except ValueError:
        return ''


def same_origin(request):
    """No Origin (not a browser page), or an Origin naming this very address."""
    origin = request.headers.get('Origin')
    if not origin:
        return True
    from urllib.parse import urlsplit
    try:
        parsed, own = urlsplit(origin), urlsplit('//' + (request.host or ''))
        default = 443 if parsed.scheme == 'https' else 80
        return (parsed.hostname or '').lower() == (own.hostname or '').lower() and (parsed.port or default) == (own.port or default)
    except ValueError:
        return False


def listen_hosts(value):
    """--listen takes one address or several separated by commas, as ComfyUI's does (the launcher passes two).

    Only this computer's own: this service asks nobody who they are, so other devices come through the access proxy, with
    its link (LAN access in the launcher, `freevideo server --listen ADDRESS`)."""
    asked = [part.strip() for part in str(value or '').split(',') if part.strip()]
    kept = [name for name in asked if loopback(name)]
    if len(kept) != len(asked):
        logging.warning('[FreeVideo] The page answers this computer only; other devices use the access link. Not opened: %s',
                        ', '.join(name for name in asked if name not in kept))
    return kept or ['127.0.0.1']


def build(base, *, models=None, web_root=WEB, listen='127.0.0.1', port=8190, engine=None, engine_python=None, engine_source=None):
    """The service with every FreeVideo route group registered; `page.app` is its aiohttp application."""
    listen = ','.join(listen_hosts(listen))
    page = PageHost(web_root=web_root, listen=listen, port=port)
    folders = host.Folders(base, models)
    folders.ensure_folders()
    host.install(page, folders)
    # Only this machine's requests while every address it listens on is this machine's own.
    page.app['loopback_only'] = all(loopback(name) for name in listen_hosts(listen))
    failed = route_groups.register(__package__)
    # ComfyUI's own routes the pages call (/view, /models/{folder}, /upload/image), answered here.
    from . import page_native
    page_native.register(page.routes)
    page.add_own_routes()
    page.app['failed_groups'] = failed
    # The first start's engine install the page shows and retries (engine_install_routes.py); none when not given.
    page.app['engine'], page.app['engine_python'], page.app['engine_source'] = engine, engine_python, engine_source
    return page


class AnsweredLog(AbstractAccessLogger):
    """The list of answered requests, kept by the launcher: without what follows the ? of an address (the key of a
    link for another device, the size and length asked about) and without the page a request came from, which has it too
    and may hold the words of a description for a moment."""

    def log(self, request, response, time):
        began = (datetime.now().astimezone() - timedelta(seconds=time)).strftime('%d/%b/%Y:%H:%M:%S %z')
        self.logger.info('%s [%s] "%s %s" %s %s "%s"', request.remote, began, request.method, request.rel_url.raw_path,
                         response.status, response.body_length, request.headers.get('User-Agent', '-'))


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m freevideo_engine.page_service')
    parser.add_argument('--base', required=True, help='folder with output/, input/, user/ and models/')
    parser.add_argument('--models', help='models folder, when it is not <base>/models')
    parser.add_argument('--listen', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8190)
    args = parser.parse_args(argv)
    if os.environ.pop(service_ready.ENV, None):
        service_ready.wait()
    start_steps.step('loaded')
    if os.environ.get('FREEVIDEO_INSTALL_ENGINE'):
        from .uninstall_run import ask_first
        ask_first(os.environ['FREEVIDEO_INSTALL_ENGINE'])
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    args.listen = ','.join(listen_hosts(args.listen))
    from . import loopback
    loopback.ensure()
    start_steps.step('loopback')
    page = build(args.base, models=args.models, listen=args.listen, port=args.port, engine=os.environ.get('FREEVIDEO_INSTALL_ENGINE'),
                 engine_python=os.environ.get('FREEVIDEO_INSTALL_PYTHON'), engine_source=os.environ.get('FREEVIDEO_INSTALL_SOURCE'))
    from . import kept_queue, later
    page.app.on_startup.append(later.started)
    page.app.on_startup.append(kept_queue.started)
    page.app.on_startup.append(later.begun)
    page.app.on_cleanup.append(later.ended)
    start_steps.step('built')
    page.app.on_startup.append(startup_work.started)
    if 'torch' in sys.modules:
        logging.warning('[FreeVideo] The page service imported torch; it should not.')
    from . import service_note
    note = service_note.service(page)

    def listening(text):    # said once the service listens
        start_steps.step(start_steps.LISTENS)
        logging.info('[FreeVideo] %s', text)
        if note is not None:
            note.open()
    web.run_app(page.app, host=listen_hosts(args.listen), port=args.port, print=listening, access_log_class=AnsweredLog,
                shutdown_timeout=open_lines.REQUEST_SECONDS)


if __name__ == '__main__':
    main()
