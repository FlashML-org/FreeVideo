"""Plugins (internal): each plugin's page side in a frame of its own (page isolation). Always so, whatever opened plugins:
the registry's signed list or a setting. FREEVIDEO_PLUGIN_FRAMES=0 turns it off for work on FreeVideo itself: nothing here
answers then, and the page loads no page side but those of FreeVideo's own plugins (app/src/plugins/load.ts).

A plugin's page code runs in a sandboxed frame without allow-same-origin: another origin, so it cannot read FreeVideo's
page, press its buttons, read its storage or ask FreeVideo's routes as the page (they would need FreeVideo's page key,
plugin_routes._by_person, and its cookies, which an opaque origin never sends). It talks to FreeVideo only through a
message channel the page opens to it (app/src/plugins/frames), which does a fixed list of things and nothing else.

- GET  /freevideo/plugin-frame/<token>/<owner>/<name>/         the frame's document: loads fv-frame.js, nothing else
- GET  /freevideo/plugin-frame/<token>/fv-frame.js              the frame's side of `fv` (FRAME_JS below)
- GET  /freevideo/plugin-frame/<token>/<owner>/<name>/web/<path>  the plugin's page files, readable by its frame

<token> is made anew at every start and given only to FreeVideo's page (GET /freevideo/plugins, frames), so another site
cannot read which plugins are here or their files. The documents' policy lets a frame run only its own plugin's files and
fv-frame.js, go online nowhere (connect-src 'none': a plugin goes online through its engine routes, engine.fetch), open
no frame, send no form, and start no worker but the one fv-frame.js makes from its own text (worker-src blob:; the plugin's
code has no Worker by then). FreeVideo's own page allows frames only under PREFIX (page_frame_source), so a frame cannot take
itself to another address either (a GET with data in the address).
"""
import logging
import os
import secrets

from .plugin_frame_js import FRAME_JS

PREFIX = '/freevideo/plugin-frame/'
TOKEN = secrets.token_urlsafe(18)



def _unsaid(record):
    if TOKEN in str(record.msg):
        record.msg = str(record.msg).replace(TOKEN, '...')
    return True


def keep_out_of_the_log():
    """The server's log names every address asked for, and is sent along with a report: never with the token in it."""
    logging.getLogger('aiohttp.access').addFilter(_unsaid)      # once, however often it is asked


def enabled():
    return os.environ.get('FREEVIDEO_PLUGIN_FRAMES') != '0'


def origin(request):
    return '%s://%s' % (request.scheme, request.host)


# Where the page posts the form of several works saved as one file, answered into a hidden frame (web/output_download.js postZip).
SAVED = ('/freevideo/library/download-zip', '/api/freevideo/library/download-zip')


def page_frame_source(request):
    """What FreeVideo's own page adds to its Content-Security-Policy: frames only from PREFIX and SAVED ('' while frames are off).
    The assistant's scene preview (chat/whitebox.ts) is an srcdoc frame, which frame-src does not govern."""
    if not enabled():
        return ''
    if request.host.startswith('['):
        return "; frame-src 'self'"
    return '; frame-src ' + ' '.join(origin(request) + path for path in (PREFIX, *SAVED))


def frame_policy(request, plugin_id, domains=()):
    """The frame document's policy. domains (plugin_host.web_domains: what the plugin declares, checked) are the only
    places its frame may go online to, over https or wss; none, and it goes nowhere."""
    page, base = origin(request), origin(request) + PREFIX + TOKEN + '/'
    script, web = base + 'fv-frame.js', base + plugin_id + '/web/'
    if request.host.startswith('['):      # a policy has no way to write such an address (an IPv6 one)
        page = script = web = "'self'"
    connect = ' '.join('https://%s wss://%s' % (d, d) for d in domains) or "'none'"
    return ("default-src 'none'; script-src %(script)s %(web)s; style-src 'unsafe-inline' %(web)s; "
            "img-src %(web)s data: blob:; media-src %(web)s data: blob:; font-src %(web)s; connect-src %(connect)s; "
            "frame-src 'none'; child-src 'none'; worker-src blob:; manifest-src 'none'; object-src 'none'; "
            "form-action 'none'; base-uri 'none'; require-trusted-types-for 'script'; trusted-types default; "
            "frame-ancestors %(page)s" % dict(script=script, web=web, page=page, connect=connect))


DOCUMENT = ('<!doctype html><html><head><meta charset="utf-8"><meta name="referrer" content="no-referrer">'
            '<script type="module" src="%s"></script></head><body></body></html>')

# Read by a frame of another origin (module scripts are fetched with CORS): only these, and only with the start's token.
SHARED = {'Access-Control-Allow-Origin': '*', 'Cache-Control': 'no-cache', 'X-Content-Type-Options': 'nosniff',
          'Cross-Origin-Resource-Policy': 'cross-origin'}

# Of every file a plugin brings: opened as a page of its own (HTML, SVG) it runs nothing, goes online nowhere and has no
# origin, so no address of FreeVideo's runs a plugin's script beside its frame's document, whose policy names what it may
# reach. A script, a style or a picture read by a page is not touched by it.
INERT = {'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"}


def add_routes(routes, web):
    """The frame routes, on the routes that answer only while plugins are open (plugin_routes._WhileOpen)."""
    from . import plugin_host

    def plugin(request):
        if not enabled() or not secrets.compare_digest(request.match_info['token'].encode('utf-8', 'replace'), TOKEN.encode('ascii')):
            raise web.HTTPNotFound()
        if 'owner' not in request.match_info:
            return None
        value = request.match_info['owner'] + '/' + request.match_info['name']
        if not plugin_host.ID.fullmatch(value):
            raise web.HTTPNotFound()
        return value

    @routes.get(PREFIX + '{token}/fv-frame.js')
    async def frame_script(request):
        plugin(request)
        return web.Response(text=FRAME_JS, content_type='text/javascript', headers=SHARED)

    @routes.get(PREFIX + '{token}/{owner}/{name}/')
    async def frame_document(request):
        plugin_id = plugin(request)
        return web.Response(text=DOCUMENT % (PREFIX + TOKEN + '/fv-frame.js'), content_type='text/html', headers={
            'Content-Security-Policy': frame_policy(request, plugin_id, plugin_host.web_domains(plugin_id)), 'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
            'X-Content-Type-Options': 'nosniff', 'Cross-Origin-Opener-Policy': 'same-origin', 'X-DNS-Prefetch-Control': 'off',
            'Permissions-Policy': 'camera=(), microphone=(), geolocation=(), usb=(), serial=(), hid=(), bluetooth=(), payment=()'})

    @routes.get(PREFIX + '{token}/{owner}/{name}/web/{path:.+}')
    async def frame_file(request):
        path = plugin_host.web_file(plugin(request), request.match_info['path'])
        if path is None:
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={**SHARED, **INERT})
