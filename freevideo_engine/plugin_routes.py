"""Plugins: the routes of the plugins page.

Every route here answers only while plugins are open (enabled: the registry's signed `open`, or FREEVIDEO_PLUGINS); while
they are closed each is a 404, as if absent, no third-party plugin is loaded and the page offers no plugins page at all
(app/src/settings/plugins/offered.ts). The routes are registered either way, since a server takes none once it runs: the
signed index is read in both cases (plugin_stop.start), so opening or closing plugins needs neither a restart nor a
release. The host (plugin_host) loads the plugins when the routes are registered and marks the start as good once the
server answers.

- GET  /freevideo/plugins                      {api, enabled, installed, here}; here: whether this device may manage them
- POST /freevideo/plugins/install/prepare      {ids} -> {plugins: [{id, name, author, version, description, permissions} | {id, reason}]}
- POST /freevideo/plugins/install              {ids, allow?: {id: [what the page showed it may do]}} -> {installed, failed:
                                               [{id, reason} | {id, reason: asks_more, version, asks: [what it may do]}]}
- publishing from the page: plugin_publish_page (8 routes under /freevideo/plugins/publishing and .../<o>/<n>/publish/*)
- GET  /freevideo/plugins/mine                 {plugins: [{id, name, version, icon, state, published, withdrawn, versions}]}   (plugin_mine)
- GET  /freevideo/plugins/<owner>/<name>/versions   {id, versions: [{n, saved, message, current}]}
- POST /freevideo/plugins/<owner>/<name>/restore    {n} -> {ok, n, from} | {error}
- POST /freevideo/plugins/<owner>/<name>/usage      {text, pictures: [{keep: n} | {data: base64}]} -> {usage: {text, pictures}} | {error}   (plugin_usage)
- POST /freevideo/plugins/github/prepare       {url} -> {id, name, version, commit, at, does, installed, same, unchecked} | {failed}   (plugin_github)
- GET  /freevideo/plugins/catalog/avatar?id=<number>|login=<name>   the picture of an author's GitHub account, kept here (plugin_faces)
- GET  /freevideo/plugins/<id>/readme, .../catalog/<id>/readme, .../github/seen/<key>/readme   {text, lang, links, pictures} (plugin_readme); .../readme/picture?path=
- POST /freevideo/plugins/github/install       {url, commit, at, confirmed: true, replace?} -> {installed, commit, restart?} | {failed}
- POST /freevideo/plugins/catalog/look {ids?, now?}    {changed, failed?}: asks the list and the authors' repositories what is newer (look_now): the page was opened, one of `ids` is in use, or the person pressed a key (now)
- GET  /freevideo/plugins/page-key             {key}, for FreeVideo's own page only; install, publish, sign-in, switch,
  reload, restore, restart and the row's actions take it in X-FreeVideo-Plugin-Key (_by_person), else 403 {error: page_key}
- POST /freevideo/plugins/<owner>/<name>/uninstall, .../uninstall/undo, .../update, .../previous   the row's menu (plugin_row_actions)
- <id> below is <owner>/<name>, two parts of the address (plugin_host.ID)
- GET  /freevideo/plugins/<id>/web/<path>      the plugin's page files (its web/ folder; enabled plugins only)
- ANY  /freevideo/plugins/<id>/api/<path>      the plugin's own handlers; this computer and the page's header
- GET  /freevideo/plugins/nodes                {nodes, coming, limits}: the loaded plugins' card types (plugin_host.nodes, LIMITS)
- POST /freevideo/plugins/<id>/nodes/<name>/run {inputs}  a value-only node; this computer and the page's header
- POST /freevideo/plugins/<id>/nodes/<name>/queue {inputs, source?} -> 202 {job}; a media or graphics-card node (plugin_node_queue)
- POST /freevideo/plugins/<id>/nodes/<name>/find {inputs, as for a run} -> {state, port?, at?, boxes?}: what the words mean on the video, while
  the person still writes (plugin_finds_ahead); nothing is made
- POST /freevideo/plugins/<id>/nodes/<name>/preview {box, inputs, values, at?, width, height} -> a WebP: the card's
                                               picture with these settings; X-FreeVideo-Live: 1 when it came fast enough
                                               to follow a slider, else 0; 204: none now (plugin_preview)
                                               {box, warm: true} -> 204: the card was selected, its process starts
- DELETE the same ?box=                        the settings box was closed
- GET  /freevideo/plugins/jobs/<job>           {state, progress, position?, outputs?, error?}
- GET  /freevideo/plugins/jobs                 {jobs: [{job, held}]}: what the page said each one not taken yet is for
- POST /freevideo/plugins/jobs/<job>/take      {taken}: true for the one page that puts what an ended job made in place
- POST /freevideo/plugins/jobs/<job>/stop      {ok}
- GET  /freevideo/plugins/files/plugin-files/<day>/<id>/<name>   a file a node kept (this computer only)
- POST /freevideo/plugins/files/<that path>/reveal   shows its folder: {opened} | {opened:false, folder} | {missing:true}
- GET  /freevideo/plugins/<owner>/<name>/icon   the plugin's icon (plugin.json `icon`: SVG or PNG), an SVG without anything that could run
- GET  /freevideo/plugins/<id>/report          "tell the author" {text, fields}; this computer only; 404 without an error
- POST /freevideo/plugins/<id>/enabled {enabled}  the person turns it on or off; this computer and the page's header
- GET  /freevideo/plugins/find?text=<text>[&bare=0] {kind, id}: what a pasted text or a link names (plugin_share.find); kind
                                               'id' gives the id named, kind 'code' the plugin holding it (null: none)
"""
import functools
import json
import os
import secrets
import signal
import threading

API = 1


def enabled():
    """Whether plugins are open here now: FREEVIDEO_PLUGINS ('1' or '0') when set, else the index's signed `open` as last
    verified, open where it was never read. Anything that fails counts as closed."""
    try:
        from .plugin_stop import opened
        now = opened()
    except Exception:   # noqa: BLE001 - never in the way of a request or a start
        return False
    if now:
        _been_open[:] = [True]
    return now


_been_open = []      # whether plugins were open at any time since the engine started


def absent():
    """Whether FreeVideo is here as it is without plugins: closed, and not open before since the start. The few routes that go
    on after a close (what is still running, a restart that is owed) are not there then either."""
    return not enabled() and not _been_open


def offered_nodes():
    """The nodes the page is offered, and a canvas may run: none while plugins are closed, FreeVideo's own neither."""
    from . import plugin_host
    return plugin_host.nodes() if enabled() else []


class _WhileOpen:
    """The route table, each handler answering 404 while plugins are closed."""
    def __init__(self, routes, web):
        self.routes, self.web = routes, web

    def _when_open(self, add):
        def keep(handler):
            @functools.wraps(handler)
            async def answer(request):
                if not enabled():
                    raise self.web.HTTPNotFound()
                return await handler(request)
            add(answer)
            return handler
        return keep

    def get(self, path):
        return self._when_open(self.routes.get(path))

    def post(self, path):
        return self._when_open(self.routes.post(path))

    def route(self, method, path):
        return self._when_open(self.routes.route(method, path))


def facts():
    from .plugin_host import listing
    from .plugin_stop import index_ready, paused
    # index_ready: the registry's signed index was verified here at least once (before: the list is coming soon);
    # paused: its stop switch stops every third-party plugin now.
    from .plugin_restart import state
    # restart: a plugin whose engine part ran is off and its threads run until a restart (plugin_restart.state).
    from .plugin_stop import github_open
    # github: whether a plugin may be installed straight from a GitHub address (the signed list says; yes where it was never read).
    from .plugin_making import first
    being = first()
    value = dict(api=API, enabled=True, installed=[dict(row, being_made=True) if row['id'] == being else row for row in listing()], index_ready=index_ready(), paused=paused(), restart=state(), github=github_open())
    from . import plugin_frames
    # frames: the start's token for the plugins' own frames (plugin_frames). The page loads each plugin's page side in its
    # frame (app/src/plugins/frames), and without the token none but FreeVideo's own.
    if plugin_frames.enabled():
        value['frames'] = plugin_frames.TOKEN
    return value


def _seen_from(value, here):
    """facts() for a device: on another one, no example workflow it could not put on the canvas (plugin_workflow_open)."""
    installed = value['installed'] if here else [row if row.get('official') else dict(row, workflows=[]) for row in value['installed']]
    return dict(value, installed=installed, here=here)


def known_entries():
    """The plugins a share code can name here, {id: entry}: those of the signed list, installed or not (plugin_catalog.codes;
    first, so a code the registry gave out opens its own plugin), then the installed ones the list does not have."""
    from . import plugin_catalog
    from .plugin_host import listing
    entries = {plugin_id: dict(id=plugin_id, share_code=code) for plugin_id, code in plugin_catalog.codes().items()}
    for row in listing():
        if isinstance(row, dict) and isinstance(row.get('id'), str):
            entries.setdefault(row['id'], row)
    return entries


def find(text, bare=True):
    """{kind, id} for the page: what ``text`` names (plugin_share.find), resolved against the plugins known here.

    bare=False: a 7-symbol code alone does not count, only an FV code or a link (text being typed, not pasted)."""
    from . import plugin_share
    found = plugin_share.find(text, bare=bare)
    if not found:
        return dict(kind=None, id=None)
    from . import plugin_install
    kind, value = found
    plugin_id = value if kind == 'id' else plugin_share.resolve(text, known_entries())
    # A plugin the registry's stop switch stops is not offered from a link or a code either (its page says why:
    # paused for now, or withdrawn).
    return dict(kind=kind, id=plugin_id, stopped=plugin_install.stop_reason(plugin_id) if plugin_id is not None else None)


def _local(request, *, header=False):
    from .comfy_monitor import from_this_machine
    if not from_this_machine(request):
        return False
    return not header or request.headers.get('X-FreeVideo-Library') == '1'


# What only the person does, on FreeVideo's own page (install, publish, sign in, switch on or off, reload, go back to a
# version, restart): the request carries a key made anew at every start, which only a page from this server can ask
# for (GET /freevideo/plugins/page-key). A plugin's page in its own frame (another origin) cannot ask for it, so it cannot
# do these things in the person's name. An assistant's tools carry the installation's token instead (agent/client), and
# only where they need to: reloading a plugin and reading who is signed in for publishing.
PAGE_KEY = secrets.token_urlsafe(32)
PAGE_KEY_HEADER = 'X-FreeVideo-Plugin-Key'


def _same_page(request):
    """Asked by FreeVideo's own page: what the browser says of who asks, when it says it, is this server itself."""
    site = request.headers.get('Sec-Fetch-Site')
    if site is not None and site != 'same-origin':
        return False
    origin = request.headers.get('Origin')
    return origin is None or origin == '%s://%s' % (request.scheme, request.host)


def _agent_token(request):
    header = request.headers.get('Authorization', '')
    given = header[7:].strip() if header[:7].lower() == 'bearer ' else ''
    if not given:
        return False
    try:
        from .agent.routes import token_path
        from .comfy_bridge import installation_root
        expected = token_path(installation_root()).read_text(encoding='ascii').strip()
    except (OSError, ValueError, ImportError):
        return False
    return bool(expected) and secrets.compare_digest(given.encode('utf-8', 'replace'), expected.encode('ascii'))


def _carries_token(request):
    from .agent.access import carries_token
    return carries_token(request)


def _by_person(request, *, agent=False):
    """Whether the person asked (_local with the header, and the page key), or, where agent, an assistant's tool did."""
    if not _local(request, header=True):
        return False
    if _carries_token(request):   # never the page, whatever key it brings
        return agent and _agent_token(request)
    given = request.headers.get(PAGE_KEY_HEADER, '')
    if given and secrets.compare_digest(given.encode('utf-8', 'replace'), PAGE_KEY.encode('ascii')):
        return True
    return False


def _person_only(web, request, *, agent=False):
    """403 unless _by_person; {error: page_key} tells FreeVideo's page to ask for the key again (FreeVideo restarted)."""
    if not _by_person(request, agent=agent):
        raise web.HTTPForbidden(text='{"error": "page_key"}', content_type='application/json')


def add_routes(routes, web):
    from . import plugin_host
    always, routes = routes, _WhileOpen(routes, web)

    def _still_loading(one):
        """503 for a change of a plugin while the import `one` does not end (plugin_host.stuck): only a restart ends it, and the
        next start leaves that plugin off."""
        plugin_host.put_down_next(one)
        return web.HTTPServiceUnavailable(text=json.dumps(dict(error='still_loading', plugin=one['row']['id'], name=one['name'], i18n=one['i18n'])),
                                          content_type='application/json')

    async def _change(function, *args, **more):
        """function(*args, **more) on a thread, for what changes a plugin: refused while an import does not end, and no longer waited
        for once it waits for one."""
        import asyncio
        one = plugin_host.stuck()
        if one:
            raise _still_loading(one)
        work = asyncio.ensure_future(asyncio.to_thread(function, *args, **more))
        while not (await asyncio.wait({work}, timeout=1))[0]:
            one = plugin_host.stuck(plugin_host.GIVE_UP_SECONDS)
            if one:
                work.add_done_callback(lambda done: done.cancelled() or done.exception())      # what comes of it later is nobody's
                raise _still_loading(one)
        return work.result()

    @routes.get('/freevideo/plugins')
    async def plugins(request):
        return web.json_response(_seen_from(facts(), _local(request)), headers={'Cache-Control': 'no-store'})

    # Discover's list (plugin_catalog): the registry's signed summary as last verified here; never the network.
    @routes.get('/freevideo/plugins/catalog')
    async def plugin_catalog_list(request):
        if not _local(request):
            raise web.HTTPForbidden()
        import asyncio
        from . import plugin_catalog, plugin_stop
        made = await asyncio.to_thread(plugin_catalog.sent)
        if made is not None:
            data, tag = made        # the browser keeps it and asks each time whether it is still so
            headers = {'Cache-Control': 'private, no-cache', 'ETag': tag}
            if request.headers.get('If-None-Match') == tag:
                return web.Response(status=304, headers=headers)
            return web.Response(body=data, content_type='application/json', charset='utf-8', headers=headers)
        value = await asyncio.to_thread(plugin_catalog.catalog)
        if not value['index_ready'] and not value['paused']:
            # Retry (`again`) reads at once. failed: a read has ended without the list and none is under way (offline, for one).
            begun = plugin_stop.soon(**(dict(least=5) if request.query.get('again') else {}))
            value['failed'] = begun is None and not plugin_stop.reading()
        return web.json_response(value, headers={'Cache-Control': 'no-store'})

    # What a canvas's cards say of plugins that are not here (plugin_catalog.about); `install`: whether this device may install them.
    @routes.get('/freevideo/plugins/about')
    async def plugins_about(request):
        import asyncio
        from . import plugin_catalog, plugin_stop
        value = await asyncio.to_thread(plugin_catalog.about, request.query.getall('id', [])[:32])
        if not value['index_ready']:
            plugin_stop.soon()
        return web.json_response(dict(value, install=_local(request)), headers={'Cache-Control': 'no-store'})

    @routes.get('/freevideo/plugins/catalog/official-avatar.png')
    async def plugin_catalog_official_avatar(request):
        from . import plugin_catalog
        return web.FileResponse(plugin_catalog.OFFICIAL_AVATAR_FILE, headers={
            'Content-Type': 'image/png', 'Cache-Control': 'max-age=86400', 'X-Content-Type-Options': 'nosniff'})

    # The author's picture (plugin_faces), and the README of a plugin's repository with its pictures (plugin_readme): of one in the list, one that is
    # here, and one whose GitHub address was just looked at.
    PICTURE = {'Cache-Control': 'no-cache', 'X-Content-Type-Options': 'nosniff', 'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; sandbox"}

    @routes.get('/freevideo/plugins/catalog/avatar')
    async def plugin_author_picture(request):
        if not _local(request):
            raise web.HTTPForbidden()
        import asyncio
        from . import plugin_faces
        found = await asyncio.to_thread(plugin_faces.picture, request.query.get('id'), request.query.get('login'))
        if found is None:
            raise web.HTTPNotFound()
        return web.FileResponse(found, headers={**PICTURE, 'Content-Type': 'image/png', 'Cache-Control': 'max-age=86400'})

    async def _readme(request, find):
        if not _local(request):
            raise web.HTTPForbidden()
        import asyncio
        from . import plugin_readme
        wanted = request.query.get('path') if request.path.endswith('/picture') else None
        address = request.path[:-len('/picture')] if wanted is not None else request.path

        def look():
            place = find(plugin_readme)
            return plugin_readme.read(place, request.query.get('lang'), address) if wanted is None else plugin_readme.picture(place, wanted)
        try:
            found = await asyncio.to_thread(look)
        except plugin_readme.Away:
            raise web.HTTPServiceUnavailable() from None
        if found is None:
            raise web.HTTPNotFound()
        if wanted is None:
            return web.json_response(found, headers={'Cache-Control': 'no-store'})
        return web.Response(body=found[0], content_type=found[1], headers=PICTURE)

    @routes.get('/freevideo/plugins/catalog/{owner}/{name}/readme{rest:(?:/picture)?}')
    async def plugin_catalog_readme(request):
        return await _readme(request, lambda readme, name=_plugin(request): readme.listed(name))

    @routes.get('/freevideo/plugins/github/seen/{key:[0-9a-f]{24}}/readme{rest:(?:/picture)?}')
    async def plugin_seen_readme(request):
        return await _readme(request, lambda readme, key=request.match_info['key']: readme.seen(key)[0])

    @routes.get('/freevideo/plugins/github/seen/{key:[0-9a-f]{24}}/icon')
    async def plugin_seen_icon(request):
        if not _local(request):
            raise web.HTTPForbidden()
        from . import plugin_readme
        found = plugin_readme.seen(request.match_info['key'])[1]
        if not found:
            raise web.HTTPNotFound()
        return web.Response(body=found[1], content_type=found[0], headers=PICTURE)

    @routes.get('/freevideo/plugins/catalog/{owner}/{name}/preview')
    async def plugin_catalog_picture(request):
        if not _local(request):
            raise web.HTTPForbidden()
        import asyncio
        from . import plugin_catalog
        found = await asyncio.to_thread(plugin_catalog.picture_now, _plugin(request))
        if found is None:
            raise web.HTTPNotFound()
        return web.FileResponse(found[0], headers={'Content-Type': found[1], 'Cache-Control': 'no-cache',
                                                   'X-Content-Type-Options': 'nosniff'})

    @routes.get('/freevideo/plugins/catalog/{owner}/{name}/icon')
    async def plugin_catalog_icon(request):
        if not _local(request):
            raise web.HTTPForbidden()
        import asyncio
        from . import plugin_catalog
        found = await asyncio.to_thread(plugin_catalog.icon_now, _plugin(request))
        if found is None:
            raise web.HTTPNotFound()
        return web.FileResponse(found, headers={'Content-Type': 'image/png', 'Cache-Control': 'no-cache', 'X-Content-Type-Options': 'nosniff'})

    @routes.get('/freevideo/plugins/catalog/{owner}/{name}/usage/{number:[0-2]}')
    async def plugin_catalog_usage_picture(request):
        if not _local(request):
            raise web.HTTPForbidden()
        import asyncio
        from . import plugin_usage
        found = await asyncio.to_thread(plugin_usage.picture, _plugin(request), _number(request))
        if found is None:
            raise web.HTTPNotFound()
        return web.FileResponse(found[0], headers={'Content-Type': found[1], 'Cache-Control': 'no-cache',
                                                   'X-Content-Type-Options': 'nosniff'})

    # A plugin's own addresses take its id <owner>/<name> as two parts (never {id:.+}, which would take /web/ or /api/
    # into the id), the same shape as its folder <owner>__<name>.
    def _number(request):
        """Which of a plugin's pictures or workflows is asked for."""
        number = request.match_info['number']
        if not (len(number) <= 3 and number.isascii() and number.isdigit()):
            raise web.HTTPNotFound()
        return int(number)

    def _plugin(request):
        value = request.match_info['owner'] + '/' + request.match_info['name']
        if not plugin_host.ID.fullmatch(value):
            raise web.HTTPNotFound()
        return value

    @routes.get('/freevideo/plugins/{owner}/{name}/web/{path:.+}')
    async def page_file(request):
        from .plugin_frames import INERT
        path = plugin_host.web_file(_plugin(request), request.match_info['path'])
        if path is None:
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={'Cache-Control': 'no-cache', 'X-Content-Type-Options': 'nosniff', **INERT})

    @routes.get('/freevideo/plugins/{owner}/{name}/nodes/{node}/example')
    async def node_example(request):
        from .plugin_frames import INERT
        path = plugin_host.node_example(_plugin(request), request.match_info['node'])
        if path is None:
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={'Cache-Control': 'no-cache', 'X-Content-Type-Options': 'nosniff', **INERT})

    @routes.get('/freevideo/plugins/{owner}/{name}/workflows/{number}/picture')
    async def plugin_workflow_picture(request):
        import asyncio
        from . import plugin_workflows
        from .plugin_frames import INERT
        found = plugin_host.folder_of(_plugin(request))
        row = await asyncio.to_thread(plugin_workflows.one, found, _number(request)) if found is not None else None
        if row is None or row['picture'] is None:
            raise web.HTTPNotFound()
        return web.FileResponse(row['picture'], headers={'Cache-Control': 'no-cache', 'X-Content-Type-Options': 'nosniff', **INERT})

    @routes.post('/freevideo/plugins/{owner}/{name}/workflows/{number}/open')
    async def plugin_workflow_open(request):
        """The workflow to put on the canvas, its media copied into the input folder. Nothing is run and nothing installed."""
        import asyncio
        import logging
        from . import plugin_workflows
        from . import host
        plugin_id = _plugin(request)
        # FreeVideo's own from another device too, whose nodes run from there (another_device_may_run); the others only here (_seen_from).
        if request.headers.get('X-FreeVideo-Library') != '1' or _carries_token(request) or not (_local(request) or plugin_host.is_official(plugin_id)):
            raise web.HTTPForbidden()
        found = plugin_host.folder_of(plugin_id)
        if found is None or not await asyncio.to_thread(plugin_host.puts_cards, plugin_id, found):       # one that is off adds no card
            raise web.HTTPNotFound()
        try:
            answer = await asyncio.to_thread(plugin_workflows.opened, found, _number(request), host.folders().get_input_directory())
        except OSError as error:
            logging.getLogger(__name__).warning('[FreeVideo] A workflow of the plugin %s was not opened: %s', plugin_id, error)
            return web.json_response(dict(error='storage'), status=507 if error.errno == 28 else 500)
        if answer is None:
            raise web.HTTPNotFound()
        return web.json_response(answer, headers={'Cache-Control': 'no-store'})

    @routes.get('/freevideo/plugins/{owner}/{name}/icon')
    async def plugin_icon(request):
        import asyncio
        found = await asyncio.to_thread(plugin_host.icon, _plugin(request))
        if found is None:
            raise web.HTTPNotFound()
        return web.Response(body=found[1], content_type=found[0], headers=PICTURE)

    @routes.get('/freevideo/plugins/{owner}/{name}/readme{rest:(?:/picture)?}')
    async def plugin_installed_readme(request):
        return await _readme(request, lambda readme, name=_plugin(request): readme.installed(name))

    @routes.route('*', '/freevideo/plugins/{owner}/{name}/api/{path:.*}')
    async def plugin_api(request):
        plugin_id, path = _plugin(request), request.match_info['path']
        # Every method: a GET can do work too, and a page on another site could reach 127.0.0.1 with a plain GET.
        # The custom header also makes a cross-site request ask first (preflight), which nothing here answers.
        if not _local(request, header=True):
            raise web.HTTPForbidden()
        # The path reaches the plugin decoded (..%2f is ../): one that climbs, has a backslash or a NUL is never handed
        # to a handler that may read a file by it.
        if '\\' in path or '\x00' in path or '..' in path.split('/'):
            raise web.HTTPNotFound()
        if plugin_host.handler(plugin_id, request.method, path) is None:
            raise web.HTTPNotFound()
        try:
            result = await plugin_host.call(plugin_id, request.method, path, request)
        except Exception:   # noqa: BLE001 - the plugin's error stays the plugin's: one fixed answer, no text
            return web.json_response(dict(error='plugin_failed', plugin=plugin_id), status=500)
        if isinstance(result, web.StreamResponse):
            return result
        return web.json_response(result)

    @routes.route('*', '/freevideo/plugins/{owner}/{name}/picked')
    async def plugin_picked_route(request):
        # FreeVideo's own page says what a person chose for a plugin (a pick node): only that page, with its key; not
        # the plugin's frame or worker, not the assistant. GET: what was chosen, so the page names only those.
        from . import plugin_picked
        _person_only(web, request)
        plugin_id = _plugin(request)
        if request.method == 'GET':
            return web.json_response(dict(chosen=plugin_picked.chosen(plugin_id)), headers={'Cache-Control': 'no-store'})
        if request.method != 'POST':
            raise web.HTTPMethodNotAllowed(request.method, ['GET', 'POST'])
        try:
            body = await request.json()
            kind = plugin_picked.record(plugin_id, body.get('ref'), body.get('accept', 'any'))
        except LookupError:
            raise web.HTTPNotFound()
        except (ValueError, AttributeError) as error:
            return web.json_response(dict(error='not_chosen', detail=str(error)[:120]), status=400)
        return web.json_response(dict(ok=True, kind=kind))

    @routes.get('/freevideo/plugins/find')
    async def plugin_find(request):
        import asyncio
        from . import plugin_stop
        found = await asyncio.to_thread(find, request.query.get('text', ''), bare=request.query.get('bare') != '0')
        if found['kind'] == 'code' and found['id'] is None:
            plugin_stop.soon()   # listed since the last read, maybe: read now, so that the next try finds it
        return web.json_response(found, headers={'Cache-Control': 'no-store'})

    @routes.post('/freevideo/plugins/{owner}/{name}/nodes/{node}/run')
    async def plugin_node_run(request):
        if not _local(request, header=True) or _carries_token(request):   # an assistant runs a node through its canvas
            raise web.HTTPForbidden()
        import asyncio
        from . import plugin_refuse
        plugin_id = _plugin(request)
        try:
            body = await request.json()
        except ValueError:
            body = None
        try:
            outputs = await plugin_host.run_node(plugin_id, request.match_info['node'],
                                                 (body or {}).get('inputs') if isinstance(body, dict) else None)
        except LookupError:
            raise web.HTTPNotFound()
        except ValueError as error:
            code = 'runs_in_queue' if str(error) == 'runs_in_queue' else 'bad_value'
            return web.json_response(dict(error=code), status=409 if code == 'runs_in_queue' else 400)
        except plugin_refuse.Refusal as error:
            return web.json_response({k: v for k, v in error.answer().items() if v}, status=400)
        except Exception:   # noqa: BLE001 - the node's error stays the plugin's: one fixed answer
            return web.json_response(dict(error='plugin_failed', plugin=plugin_id), status=500)
        await asyncio.to_thread(plugin_host.person_used, plugin_id)
        return web.json_response(dict(outputs=outputs))

    @routes.post('/freevideo/plugins/{owner}/{name}/nodes/{node}/preview')
    async def plugin_node_preview(request):
        if not _local(request, header=True) or _carries_token(request):     # it runs the plugin's code: for the page alone
            raise web.HTTPForbidden()
        import asyncio
        from . import plugin_preview
        plugin_id = _plugin(request)
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError('request')
            picture = await asyncio.to_thread(plugin_preview.PREVIEWS.picture, plugin_id, request.match_info['node'], body)
        except LookupError:
            raise web.HTTPNotFound()
        except ValueError:
            return web.json_response(dict(error='bad_value'), status=400)
        if picture is None:
            return web.Response(status=204)
        picture, live = picture
        return web.Response(body=picture, content_type='image/webp', headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                                                                              'X-FreeVideo-Live': '1' if live else '0'})

    @routes.route('DELETE', '/freevideo/plugins/{owner}/{name}/nodes/{node}/preview')
    async def plugin_node_preview_closed(request):
        if not _local(request, header=True):
            raise web.HTTPForbidden()
        from . import plugin_preview
        plugin_preview.PREVIEWS.close(request.query.get('box', ''))
        return web.json_response(dict(ok=True))

    @routes.post('/freevideo/plugins/{owner}/{name}/reload')
    async def plugin_reload(request):
        _person_only(web, request, agent=True)
        plugin_id = request.match_info['owner'] + '/' + request.match_info['name']
        if plugin_host.plugin_id(plugin_id) is None:
            raise web.HTTPBadRequest()
        from . import plugin_mine

        def reload_and_keep():
            answer = plugin_host.reload(plugin_id)
            if answer.get('ok'):
                plugin_mine.keep(plugin_id)      # the AI made or changed it: the version before stays restorable
            return answer
        return web.json_response(await _change(reload_and_keep))

    @routes.get('/freevideo/plugins/{owner}/{name}/report')
    async def plugin_report(request):
        if not _local(request):
            raise web.HTTPForbidden()
        value = plugin_host.report(_plugin(request))
        if value is None:
            raise web.HTTPNotFound()
        return web.json_response(value, headers={'Cache-Control': 'no-store'})

    # A canvas's missing plugins from the registry (plugin_install): looked at first (prepare), then installed.
    async def _ids(request):
        try:
            body = await request.json()
        except ValueError:
            body = None
        ids = body.get('ids') if isinstance(body, dict) else None
        if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
            raise web.HTTPBadRequest()
        return ids

    @routes.post('/freevideo/plugins/install/prepare')
    async def plugin_install_prepare(request):
        _person_only(web, request)
        import asyncio
        from . import plugin_install
        ids = await _ids(request)
        return web.json_response(dict(plugins=await asyncio.to_thread(plugin_install.prepare, ids)), headers={'Cache-Control': 'no-store'})

    @routes.post('/freevideo/plugins/install')
    async def plugin_install_now(request):
        _person_only(web, request)
        from . import plugin_install
        ids = await _ids(request)
        allow = (await request.json()).get('allow')

        def busy():   # something is being made: an engine part waits for it to end before it is imported
            from . import host
            queue = getattr(host.server(), 'prompt_queue', None)
            return bool(queue is not None and queue.get_tasks_remaining() > 0)

        def now():
            answer = plugin_install.install(ids, busy=busy, allow=allow if isinstance(allow, dict) else None)
            for plugin_id in answer.get('installed') or ():     # the page said what each may do before Install was pressed
                plugin_host.person_used(plugin_id)
            return answer
        return web.json_response(await _change(now))

    # Publishing from the page (plugin_publish_page): one confirm screen for the make sheet and the own plugin's key.
    def _publish_guard(request, *, agent=False):
        _person_only(web, request, agent=agent)

    def _problem(problem):
        status = dict(needs_login=401, changed=409, not_confirmed=400, no_plugin=404, not_owner=403, name_published_by_other=409, not_mine=403, no_picture=404,
                      remote_changed=409, files_differ=409, no_repository=404, no_repository_name=409, repository_taken=409, already_published=409, name_taken=409, licence_file_missing=400,
                      unavailable=503, git_missing=503, offline=502).get(problem.code, 400)
        extra = {k: v for k, v in (getattr(problem, 'details', None) or {}).items() if k in ('files', 'fonts')}
        return web.json_response(dict(error=problem.code, **extra), status=status)

    async def _publish_call(function, *args):
        import asyncio
        from . import plugin_publishing
        try:
            return web.json_response(await asyncio.to_thread(function, *args), headers={'Cache-Control': 'no-store'})
        except plugin_publishing.Problem as problem:
            return _problem(problem)

    @routes.get('/freevideo/plugins/publishing')
    async def publishing_state(request):
        _publish_guard(request, agent=True)
        from . import plugin_publish_page, plugin_publishing
        return await _publish_call(plugin_publish_page.state, plugin_publishing.shared())

    @routes.post('/freevideo/plugins/publishing/login')
    async def publishing_login_start(request):
        _publish_guard(request)
        from . import plugin_publish_page, plugin_publishing
        how = plugin_publish_page.use_theirs if (await _publish_body(request)).get('theirs') is True else plugin_publish_page.login_start
        return await _publish_call(how, plugin_publishing.shared())

    @routes.get('/freevideo/plugins/publishing/login')
    async def publishing_login_state(request):
        _publish_guard(request)
        from . import plugin_publish_page, plugin_publishing
        return await _publish_call(plugin_publish_page.login_state, plugin_publishing.shared())

    @routes.post('/freevideo/plugins/publishing/logout')
    async def publishing_logout(request):
        _publish_guard(request)
        from . import plugin_publish_page, plugin_publishing
        return await _publish_call(plugin_publish_page.logout, plugin_publishing.shared())

    @routes.post('/freevideo/plugins/publishing/login/cancel')
    async def publishing_login_cancel(request):
        _publish_guard(request)
        from . import plugin_publish_page, plugin_publishing
        return await _publish_call(plugin_publish_page.login_cancel, plugin_publishing.shared())

    async def _publish_body(request):
        try:
            body = await request.json()
        except ValueError:
            body = None
        return body if isinstance(body, dict) else {}

    @routes.post('/freevideo/plugins/{owner}/{name}/publish/prepare')
    async def publishing_prepare(request):
        _publish_guard(request)
        from . import plugin_publish_page, plugin_publishing
        body = await _publish_body(request)
        return await _publish_call(plugin_publish_page.prepare, plugin_publishing.shared(),
                                   request.match_info['owner'] + '/' + request.match_info['name'], body.get('update') is True,
                                   body.get('only') is True, body.get('repository'))

    @routes.get('/freevideo/plugins/{owner}/{name}/publish/media')
    async def publishing_media(request):
        _publish_guard(request)
        from . import plugin_publish_page, plugin_publishing
        from .plugin_frames import INERT
        try:
            kind, data = plugin_publish_page.picture(request.match_info['owner'] + '/' + request.match_info['name'], request.query.get('digest'), request.query.get('n'))
        except plugin_publishing.Problem as problem:
            return _problem(problem)
        return web.Response(body=data, content_type=kind, headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', **INERT})

    @routes.post('/freevideo/plugins/{owner}/{name}/publish/confirm')
    async def publishing_confirm(request):
        _publish_guard(request)
        from . import plugin_publish_page, plugin_publishing
        body = await _publish_body(request)
        one = plugin_host.stuck()
        if one:      # what is sent takes its new id at the end, as a change
            raise _still_loading(one)
        answer = await _publish_call(lambda *a: dict(job=plugin_publish_page.confirm(*a)), plugin_publishing.shared(),
                                     request.match_info['owner'] + '/' + request.match_info['name'], body.get('digest'),
                                     body.get('confirmed'), body.get('update') is True, body.get('over'), body.get('notes'),
                                     body.get('only') is True, body.get('repository'))
        if answer.status == 200:
            answer.set_status(202)
        return answer

    @routes.post('/freevideo/plugins/{owner}/{name}/publish/by_hand{step:(?:/(?:open|address|sent))?}')
    async def publishing_by_hand(request):
        _publish_guard(request)
        from . import plugin_by_hand, plugin_publishing
        body, step = await _publish_body(request), request.match_info['step']
        plugin_id = request.match_info['owner'] + '/' + request.match_info['name']
        call = {'': (plugin_by_hand.start, plugin_id, body.get('digest'), body.get('confirmed')), '/open': (plugin_by_hand.show, plugin_id),
                '/address': (plugin_by_hand.address, plugin_id, body.get('address')), '/sent': (plugin_by_hand.sent, plugin_id)}[step]
        return await _publish_call(call[0], plugin_publishing.shared(), *call[1:])

    @routes.get('/freevideo/plugins/{owner}/{name}/publish/status')
    async def publishing_status(request):
        _publish_guard(request)
        from . import plugin_publishing
        return await _publish_call(plugin_publishing.shared().status, request.match_info['owner'] + '/' + request.match_info['name'])

    @routes.get('/freevideo/plugins/publishing/jobs/{job}')
    async def publishing_job(request):
        _publish_guard(request)
        from . import plugin_publish_page
        value = plugin_publish_page.job_state(request.match_info['job'])
        if value is None:
            return web.json_response(dict(error='no_job'), status=404)
        return web.json_response(value, headers={'Cache-Control': 'no-store'})

    # The creator side (plugin_mine): what the person made, its saved versions, going back to one.
    @routes.get('/freevideo/plugins/mine')
    async def plugin_mine_list(request):
        _person_only(web, request)
        import asyncio
        from . import plugin_mine
        rows = await asyncio.to_thread(plugin_mine.mine)
        # The next read has the answer. A closed one is asked about too: it may be opened again.
        plugin_mine.refresh_in_background([r['id'] for r in rows if r.get('review') or r.get('closed')])
        return web.json_response(dict(plugins=rows), headers={'Cache-Control': 'no-store'})

    def _mine_failed(failed):
        return web.json_response(dict(error=failed.code), status=dict(no_plugin=404, not_mine=403, no_version=404, busy=409,
                                  bad_usage=400, bad_picture=400, bad_name=400, no_text=400, too_long=400).get(failed.code, 500))

    @routes.get('/freevideo/plugins/{owner}/{name}/versions')
    async def plugin_mine_versions(request):
        _person_only(web, request)
        import asyncio
        from . import plugin_mine
        try:
            return web.json_response(await asyncio.to_thread(plugin_mine.versions, request.match_info['owner'] + '/' + request.match_info['name']),
                                     headers={'Cache-Control': 'no-store'})
        except plugin_mine.Failed as failed:
            return _mine_failed(failed)

    @routes.post('/freevideo/plugins/{owner}/{name}/restore')
    async def plugin_mine_restore(request):
        _person_only(web, request)
        from . import plugin_mine
        try:
            body = await request.json()
        except ValueError:
            body = None
        number = body.get('n') if isinstance(body, dict) else None
        if type(number) is not int:
            raise web.HTTPBadRequest()
        try:
            return web.json_response(await _change(plugin_mine.restore, request.match_info['owner'] + '/' + request.match_info['name'], number))
        except plugin_mine.Failed as failed:
            return _mine_failed(failed)

    # How to use a plugin the person made, as they wrote it on its page or before publishing it (plugin_usage).
    @routes.post('/freevideo/plugins/{owner}/{name}/usage')
    async def plugin_mine_usage(request):
        _person_only(web, request)
        from . import plugin_mine, plugin_usage
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise web.HTTPBadRequest()
        try:
            usage = await _change(plugin_usage.save, _plugin(request), body.get('text'), body.get('pictures', []))
        except plugin_mine.Failed as failed:
            return _mine_failed(failed)
        return web.json_response(dict(usage=usage))

    # Its name and icon, changed on its card in the make panel (plugin_card).
    @routes.post('/freevideo/plugins/{owner}/{name}/card')
    async def plugin_mine_card(request):
        _person_only(web, request)
        from . import plugin_card, plugin_mine
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise web.HTTPBadRequest()
        try:
            card = await _change(plugin_card.save, _plugin(request), body.get('name'), body.get('icon'))
        except plugin_mine.Failed as failed:
            return _mine_failed(failed)
        return web.json_response(card)

    # A repository's plugin from an address the person pasted into the add panel (plugin_github).
    async def _github_url(request):
        try:
            body = await request.json()
        except ValueError:
            body = None
        url = body.get('url') if isinstance(body, dict) else None
        if not isinstance(url, str):
            raise web.HTTPBadRequest()
        return url, body

    @routes.post('/freevideo/plugins/github/prepare')
    async def plugin_github_prepare(request):
        _person_only(web, request)
        import asyncio
        from . import plugin_github
        from .plugin_install import Refused
        url, _ = await _github_url(request)

        def look():
            try:
                return plugin_github.prepare(url)
            except Refused as refused:
                return dict(failed=refused.reason, **refused.more)
            except (OSError, ValueError):
                return dict(failed='bad_archive')
        return web.json_response(await asyncio.to_thread(look), headers={'Cache-Control': 'no-store'})

    @routes.post('/freevideo/plugins/github/install')
    async def plugin_github_install(request):
        _person_only(web, request)
        from . import plugin_github
        url, body = await _github_url(request)

        def busy():
            from . import host
            queue = getattr(host.server(), 'prompt_queue', None)
            return bool(queue is not None and queue.get_tasks_remaining() > 0)

        def now():
            answer = plugin_github.install(url, confirmed=body.get('confirmed') is True, replace=body.get('replace') is True,
                                           commit=body.get('commit'), at=body.get('at'), busy=busy)
            if answer.get('installed'):
                plugin_host.person_used(answer['installed'])
            return answer
        return web.json_response(await _change(now))

    # The plugins page was opened: is there a newer version of what is here, in the list or in its author's own repository?
    @routes.post('/freevideo/plugins/catalog/look')
    async def plugins_look(request):
        _person_only(web, request)
        import asyncio
        from . import plugin_row_actions

        try:
            asked = await request.json() if request.can_read_body else {}
        except ValueError:
            asked = {}
        asked = asked if isinstance(asked, dict) else {}
        only = [one for one in asked['ids'] if isinstance(one, str)][:200] if isinstance(asked.get('ids'), list) else None

        def look():
            ids = [m['id'] for f, m, _ in plugin_host.here() if m is not None and f.parent != plugin_host.official_root()]
            return plugin_row_actions.look_now(ids, only, by_hand=asked.get('now') is True)
        return web.json_response(await asyncio.to_thread(look), headers={'Cache-Control': 'no-store'})

    # The row's menu (plugin_row_actions): uninstall, update, the previous version back.
    def _busy():   # something is being made: an engine part waits for it to end before it is imported
        from . import host
        queue = getattr(host.server(), 'prompt_queue', None)
        return bool(queue is not None and queue.get_tasks_remaining() > 0)

    async def _row_action(request, action, **more):
        _person_only(web, request)
        from . import plugin_row_actions as rows
        plugin_id = _plugin(request)
        try:
            return web.json_response(await _change(getattr(rows, action), plugin_id, busy=_busy, **more))
        except web.HTTPException:
            raise
        except rows.Failed as failed:
            status = dict(not_installed=404, installed=409, official=403, made_here=409, no_previous=409, busy=409, no_space=507, **dict.fromkeys(rows.LASTING, 409)).get(failed.code, 502)
            return web.json_response(dict(error=failed.code, **failed.more), status=status)
        except Exception:   # noqa: BLE001 - one plugin's action fails alone, with a fixed answer
            return web.json_response(dict(error='busy'), status=500)

    @routes.post('/freevideo/plugins/{owner}/{name}/uninstall')
    async def plugin_uninstall(request):
        return await _row_action(request, 'uninstall')

    @routes.post('/freevideo/plugins/{owner}/{name}/uninstall/undo')
    async def plugin_uninstall_undo(request):
        return await _row_action(request, 'undo_uninstall')

    @routes.post('/freevideo/plugins/{owner}/{name}/update')
    async def plugin_update(request):
        # {allow: [...]}: what the page listed of the answer asks_more, and the person said yes to. Not person_used: an
        # assistant uses what is new in it only once the person has. {version}: the one chosen under Versions, else the newest.
        _person_only(web, request)
        try:
            body = await request.json()
        except ValueError:
            body = None
        allow, version = (body.get('allow'), body.get('version')) if isinstance(body, dict) else (None, None)
        if version is not None and not isinstance(version, str):
            raise web.HTTPBadRequest()
        return await _row_action(request, 'update', allow=allow if isinstance(allow, list) else (), version=version)

    # What the page lists under Versions of an installed plugin; read when that page opens.
    @routes.get('/freevideo/plugins/{owner}/{name}/choices')
    async def plugin_choices(request):
        _person_only(web, request)
        import asyncio
        from . import plugin_row_actions as rows
        try:
            return web.json_response(await asyncio.to_thread(rows.versions, _plugin(request)), headers={'Cache-Control': 'no-store'})
        except rows.Failed as failed:
            return web.json_response(dict(error=failed.code), status=404 if failed.code == 'not_installed' else 403 if failed.code == 'official' else 502)

    @routes.post('/freevideo/plugins/{owner}/{name}/previous')
    async def plugin_previous(request):
        return await _row_action(request, 'restore_previous')

    @routes.post('/freevideo/plugins/{owner}/{name}/enabled')
    async def plugin_enabled(request):
        _person_only(web, request)
        plugin_id = _plugin(request)
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not isinstance(body.get('enabled'), bool):
            raise web.HTTPBadRequest()

        def turn():      # on a thread: a plugin being turned on is imported here, however long that takes
            now = plugin_host.set_disabled(plugin_id, not body['enabled'])
            if body['enabled'] and now and now != 'core_stopped':
                plugin_host.person_used(plugin_id)
            return now
        try:
            now = await _change(turn)
        except web.HTTPException:
            raise
        except Exception:   # noqa: BLE001 - a plugin that could not be turned on: the page turns
            # the switch back and says it could not (its error path; the cause is in the plugin's report)
            return web.json_response(dict(ok=False), status=500)
        if now == 'core_stopped':
            # Stopped for changing parts FreeVideo needs to run: this version stays off (the page's switch is greyed).
            return web.json_response(dict(ok=False, error='core_stopped'), status=409)
        # Takes effect at once (no restart, ease-rules 2): restart stays in the answer, false, for the page as it is.
        # repairing: its requirements are being installed first; it comes on when they are, or is stopped.
        # lingering: turned off, its engine part ran in this start: it stops completely once FreeVideo restarts.
        from .plugin_restart import lingering
        return web.json_response(dict(ok=True, restart=now is False, repairing=now == 'repairing',
                                      lingering=not body['enabled'] and lingering(plugin_host._known(plugin_id))))

    # The key of _by_person, for FreeVideo's own page only: no cross-origin answer (no Access-Control-Allow-Origin), and
    # refused when the browser says another page asks (a plugin's page in its frame is another origin).
    @always.get('/freevideo/plugins/page-key')
    async def plugin_page_key(request):
        if absent():
            raise web.HTTPNotFound()
        if not _local(request, header=True) or not _same_page(request) or _carries_token(request):
            raise web.HTTPForbidden()
        return web.json_response(dict(key=PAGE_KEY), headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

    # What still runs of plugins turned off (plugin_restart.state) and whether something is being made: the page's
    # notice for the registry's stops and the row's Restart key (greyed while a video is made) follow it.
    @always.get('/freevideo/plugins/restart-state')
    async def plugin_restart_state(request):
        if absent():
            raise web.HTTPNotFound()
        if not _local(request):
            raise web.HTTPForbidden()
        from . import plugin_restart
        # loading: a plugin does not finish loading, and only a restart ends that: the page keeps its Restart key till then.
        loading = dict(loading=True) if plugin_host.stuck() else {}
        return web.json_response(dict(state=plugin_restart.state(), busy=plugin_restart.busy(), **loading),
                                 headers={'Cache-Control': 'no-store'})

    # Restart, for a plugin turned off whose threads still run (plugin_restart): the launcher starts the engine again.
    @always.post('/freevideo/plugins/restart')
    async def plugin_restart_now(request):
        if absent():
            raise web.HTTPNotFound()
        _person_only(web, request)
        from . import plugin_restart
        if plugin_restart.busy():
            return web.json_response(dict(ok=False, error='busy'), status=409)
        one = plugin_host.stuck()
        if one:
            plugin_host.put_down_next(one)
        if not plugin_restart.ask():
            return web.json_response(dict(ok=False, error='unavailable'), status=409)
        return web.json_response(dict(ok=True))

    from . import plugin_frames
    plugin_frames.add_routes(routes, web)

    add_node_routes(always, web)


def add_node_routes(routes, web):
    """The routes that run a media or graphics-card node and serve what it made. Closed, no node is listed or run, FreeVideo's
    own neither; what was made while they were open is still served, and a run that goes on can be watched and stopped."""
    from . import plugin_host

    def _plugin(request):
        value = request.match_info['owner'] + '/' + request.match_info['name']
        if not plugin_host.ID.fullmatch(value) or not enabled():
            raise web.HTTPNotFound()
        return value

    @routes.get('/freevideo/plugins/nodes')
    async def plugin_nodes(request):
        if absent():      # closed later on, the answer is an empty list: a page that has nodes lets them go
            raise web.HTTPNotFound()
        coming = plugin_host.coming()   # first: one that comes in between is in both, never in neither
        import asyncio
        rows, here = await asyncio.to_thread(offered_nodes), _local(request)      # it may ask the graphics driver, which can take seconds
        if not here:      # what the canvas says of each on another device (canvas_nodes.Away)
            from . import canvas_nodes
            whys = await asyncio.to_thread(lambda: [canvas_nodes.away_refuses(row['plugin'], row['name']) for row in rows])
            rows = [dict(row, away=why) for row, why in zip(rows, whys)]
        if not enabled():
            coming = []
        return web.json_response(dict(nodes=rows, coming=coming, here=here, limits=plugin_host.LIMITS), headers={'Cache-Control': 'no-store'})

    @routes.post('/freevideo/plugins/{owner}/{name}/nodes/{node}/queue')
    async def plugin_node_queue(request):
        if not _local(request, header=True) or _carries_token(request):   # an assistant runs a node through its canvas
            raise web.HTTPForbidden()
        from . import plugin_node_queue
        plugin_id = _plugin(request)
        sent = await request.read()      # its length as read: a request need not say one
        if len(sent) > plugin_host.LIMITS['json']:
            return web.json_response(dict(error='bad_value'), status=413)
        try:
            body = json.loads(sent)
        except ValueError:
            body = None
        body = body if isinstance(body, dict) else {}
        try:
            import asyncio
            job = await asyncio.to_thread(plugin_node_queue.QUEUE.submit, plugin_id, request.match_info['node'],
                                          body.get('inputs'), body.get('source'), body.get('title'), body.get('held'), person=True, again=body.get('again', 0), answer=body.get('answer'))
        except plugin_node_queue.Off as off:
            return web.json_response(dict(error=str(off)), status=409)
        except LookupError:
            raise web.HTTPNotFound()
        except plugin_node_queue.Busy:
            return web.json_response(dict(error='busy'), status=409)
        except plugin_node_queue.Refused as refused:
            return web.json_response(refused.answer(), status=400)
        except ValueError:
            return web.json_response(dict(error='bad_value'), status=400)
        await asyncio.to_thread(plugin_host.person_used, plugin_id)
        return web.json_response(dict(job=job), status=202)

    @routes.post('/freevideo/plugins/{owner}/{name}/nodes/{node}/find')
    async def plugin_node_find(request):
        if not _local(request, header=True) or _carries_token(request):
            raise web.HTTPForbidden()
        from . import plugin_finds_ahead, plugin_node_queue
        plugin_id = _plugin(request)
        sent = await request.read()
        if len(sent) > plugin_host.LIMITS['json']:
            return web.json_response(dict(error='bad_value'), status=413)
        try:
            body = json.loads(sent)
        except ValueError:
            body = None
        try:
            import asyncio
            found = await asyncio.to_thread(plugin_finds_ahead.look, plugin_id, request.match_info['node'], body.get('inputs') if isinstance(body, dict) else None)
        except LookupError:
            raise web.HTTPNotFound()
        except plugin_node_queue.Refused as refused:      # not all there yet
            return web.json_response(refused.answer(), status=400)
        except ValueError:
            return web.json_response(dict(error='bad_value'), status=400)
        return web.json_response(found, headers={'Cache-Control': 'no-store'})

    @routes.post('/freevideo/plugins/{owner}/{name}/nodes/{node}/files/{port}')
    async def plugin_node_file(request):
        # A file the person picked for a file port, kept in the input folder: only of the kinds that port takes. The
        # page's own upload takes pictures, videos and sound alone.
        if not _local(request, header=True):
            raise web.HTTPForbidden()
        from . import comfy_upload, host, plugin_node_queue, plugin_refuse
        node = plugin_node_queue.QUEUE._node(_plugin(request), request.match_info['node'])
        port = next((port for port in node['inputs'] if port['name'] == request.match_info['port'] and port['type'] == 'file'), None) if node else None
        if port is None:
            raise web.HTTPNotFound()
        try:
            return web.json_response(await comfy_upload.receive(await request.multipart(), host.folders().get_input_directory(), accept=port['accept'],
                                                               check=plugin_host.file_check(node, port['name'])))
        except plugin_refuse.Refusal as refused:      # it cannot be used, in the plugin's words
            answer = refused.answer() or {}
            return web.json_response(dict(code=plugin_refuse.CODE, said=answer.get('said'), said_next=answer.get('said_next')), status=400)
        except (OSError, ValueError) as error:
            body, status = comfy_upload.failure_body(error)
            return web.json_response(body, status=status)

    @routes.get('/freevideo/plugins/jobs/{job}')
    async def plugin_job(request):
        if not _local(request, header=True):
            raise web.HTTPForbidden()
        from . import plugin_node_queue
        try:
            return web.json_response(plugin_node_queue.QUEUE.get(request.match_info['job']), headers={'Cache-Control': 'no-store'})
        except LookupError:
            raise web.HTTPNotFound()

    @routes.get('/freevideo/plugins/jobs')
    async def plugin_jobs_held(request):
        if absent():
            raise web.HTTPNotFound()
        if not _local(request, header=True):
            raise web.HTTPForbidden()
        from . import plugin_node_queue
        return web.json_response(dict(jobs=plugin_node_queue.QUEUE.held()), headers={'Cache-Control': 'no-store'})

    @routes.post('/freevideo/plugins/jobs/{job}/take')
    async def plugin_job_take(request):
        if not _local(request, header=True):
            raise web.HTTPForbidden()
        from . import plugin_node_queue
        try:
            return web.json_response(dict(taken=plugin_node_queue.QUEUE.take(request.match_info['job'])))
        except LookupError:
            raise web.HTTPNotFound()

    @routes.post('/freevideo/plugins/jobs/{job}/stop')
    async def plugin_job_stop(request):
        if not _local(request, header=True):
            raise web.HTTPForbidden()
        from . import plugin_node_queue
        try:
            plugin_node_queue.QUEUE.stop(request.match_info['job'])
        except LookupError:
            raise web.HTTPNotFound()
        return web.json_response(dict(ok=True))

    # What the assistant is doing to the plugin it makes, and the clips of its tries (plugin_making): the make panel's.
    @routes.get('/freevideo/plugins/making')
    async def plugin_making_now(request):
        from . import plugin_making
        if not enabled():
            raise web.HTTPNotFound()
        return web.json_response(plugin_making.now() if _local(request) else {}, headers={'Cache-Control': 'no-store'})

    @routes.get('/freevideo/plugins/making/{folder}/{file}')
    async def plugin_making_file(request):
        from . import plugin_making
        path = plugin_making.file(request.match_info['folder'], request.match_info['file']) if enabled() and _local(request) else None
        if path is None:
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={'Content-Type': 'video/mp4' if path.suffix == '.mp4' else 'image/jpeg',
                                               'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'private, max-age=86400, immutable'})

    @routes.get('/freevideo/plugins/files/{path:.+}')
    async def plugin_kept_file(request):
        # A file a node made that the library has no place for (an animation, a sound): shown on the panel and saved from
        # it. An <img> or <a download> cannot send the page's header, so this computer is all it asks.
        from . import plugin_node_queue
        if not _local(request):
            raise web.HTTPForbidden()
        path = plugin_node_queue.kept_file(request.match_info['path'])
        if path is None:
            raise web.HTTPNotFound()
        kind = plugin_node_queue.SHOWN.get(path.suffix.lower(), 'application/octet-stream')
        from urllib.parse import quote
        disposition = ('inline' if kind != 'application/octet-stream' else 'attachment') + "; filename*=UTF-8''" + quote(path.name)
        return web.FileResponse(path, headers={'Content-Type': kind, 'Content-Disposition': disposition,
                                               'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store'})

    @routes.post('/freevideo/plugins/files/{path:.+}/reveal')
    async def plugin_kept_file_reveal(request):
        # Opens a window on this computer, so only this computer may ask, with the page's header (as the library's), and
        # only the person: with FreeVideo's page key (a plugin's page does not have it).
        from . import plugin_node_queue
        if absent() and plugin_node_queue.kept_file(request.match_info['path']) is None:
            raise web.HTTPNotFound()
        if not _local(request, header=True):
            raise web.HTTPForbidden()
        _person_only(web, request)
        path = plugin_node_queue.kept_file(request.match_info['path'])
        if path is None:
            return web.json_response(dict(missing=True), headers={'Cache-Control': 'no-store'})
        import asyncio
        from .comfy_library import show_folder
        opened = await asyncio.to_thread(show_folder, path.parent)
        return web.json_response(dict(opened=True) if opened else dict(opened=False, folder=str(path.parent)),
                                 headers={'Cache-Control': 'no-store'})


BREAK = getattr(signal, 'SIGBREAK', None)      # how the launcher closes this process on Windows; elsewhere it is SIGTERM
BREAK_EXIT = 0xC000013A - (1 << 32)            # what Windows ends a program with that has no answer of its own to it


def closed_by_signal():
    """The launcher's signal does what on_shutdown does, then ends the process as quickly as it would have. On Windows the server never
    gets to on_shutdown, and nowhere while the plugins are still being imported: the next start would put a plugin down because
    FreeVideo was closed. A server that answers the signal itself later (aiohttp, not on Windows) takes this one's place."""
    from . import plugin_host

    def ended(number, _):
        try:
            plugin_host.closed()
        finally:
            if number == BREAK:
                os._exit(BREAK_EXIT)
            else:
                signal.signal(number, signal.SIG_DFL)
                os.kill(os.getpid(), number)
    number = signal.SIGTERM if BREAK is None else BREAK
    if threading.current_thread() is threading.main_thread() and signal.getsignal(number) is signal.SIG_DFL:
        signal.signal(number, ended)


def register():
    from aiohttp import web
    from . import host
    server = host.server()
    if server is None or getattr(server, '_freevideo_plugins', False):
        return
    server._freevideo_plugins = True
    # A plugin's frame has no origin of its own, so a browser says of what it reads that another site asks: these addresses
    # answer all the same (page_service). They hold the start's token and give nothing but the plugins' own files.
    app = getattr(server, 'app', None)
    named = app.get('any_site') if hasattr(app, 'get') else None
    from .plugin_frames import PREFIX, keep_out_of_the_log
    keep_out_of_the_log()
    if named is not None:
        named.append(PREFIX)
    elif app is not None:
        # Inside ComfyUI its own check of that would refuse them: answered before it.
        @web.middleware
        async def frames_first(request, handler):
            return await (request.match_info.handler if request.path.startswith(PREFIX) else handler)(request)
        app.middlewares.insert(0, frames_first)
    from . import plugin_host, plugin_stop
    _been_open.clear()
    open_ = enabled()
    # Before anything is loaded: load_all may itself read the index first (before_load), and a signed shut read then, or
    # while it loads, must already count (plugin_stop.shut).
    plugin_stop.follow()
    if open_:
        if hasattr(app, 'on_shutdown'):
            closed_by_signal()
        plugin_host.load_all()
    # Closed nothing is imported, FreeVideo's own plugins neither: it is as it is without plugins. Opened later, they come then
    # (plugin_stop._follow).
    plugin_stop.loaded()
    add_routes(server.routes, web)
    app = getattr(server, 'app', None)
    if app is not None:
        # This start came up once the server has answered a request (the launcher's first check, the page): not at
        # on_startup, which runs before the server listens and before the other groups' startup work. A start that
        # stops before that (an error or a native crash) is put down to a plugin that changed (plugin_host safe mode).
        # Closed or open, the index is read from then on (plugin_stop.start).
        @web.middleware
        async def good_start(request, handler):
            try:
                return await handler(request)
            finally:
                if not plugin_host._came_up:
                    plugin_host.started() if open_ else plugin_host.started_closed()
        app.middlewares.append(good_start)
        if open_ and hasattr(app, 'on_shutdown'):
            async def closing(_):
                plugin_host.closed()
            app.on_shutdown.append(closing)
