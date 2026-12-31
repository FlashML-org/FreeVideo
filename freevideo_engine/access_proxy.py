"""Authenticated access to a ComfyUI that listens on this computer only.

The launcher's LAN switch or `freevideo server --listen ADDRESS` runs this in front of ComfyUI. The access
link carries the token once; the page then keeps it in a cookie, and API
clients send it as a bearer token. Everything else gets 401, so ComfyUI is
never reachable from other computers without it, and not at all when this
proxy is not running. Runs with ComfyUI's Python, which brings aiohttp.
"""
import argparse
import asyncio
import hmac
import hashlib
import math
import time
import ipaddress
import logging
import os
import re
from pathlib import Path
import secrets
import ssl
from urllib.parse import parse_qsl, urlencode, urlsplit

from aiohttp import ClientSession, ClientTimeout, DummyCookieJar, TCPConnector, WSMsgType, client_exceptions, web
from yarl import URL
from . import device_pages, lan_addresses, lan_password, lan_programs, open_lines, proxy_identity, shared_file
from .origin_scheme import effective_scheme
from .request_paths import INPUT_FOLDERS
from .lan_auth import PasswordAuth, DEVICE_COOKIE, REMEMBER_SECONDS, LOGIN_DELAY

PHONE_WEB = Path(__file__).resolve().parents[1] / 'web'
PHONE_FILE = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]*\.(?:js|css)')
PHONE_ASSETS = ('assets/freevideo.svg', 'assets/freevideo-light.svg', 'glass/library.js', 'glass/library.css')
PHONE_TYPES = {'.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml'}
# Inline like the password page: installed packages only carry .js/.css/.svg under web/.
PHONE_PAGE = (
    '<!doctype html>'
    '<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="referrer" content="same-origin"><title>FreeVideo</title><link rel="stylesheet" href="./theme.css"><link rel="stylesheet" href="./phone.css"></head><body class="fv-phone"><div id="phone"></div><script type="module" src="./phone.js"></script></body></html>')

COOKIE = 'freevideo_access'
WELCOME_SECONDS, WELCOME_UNREAD = 3, 5      # an open line is checked again this often; so many times it may not be readable
PROOF_COOKIE = 'freevideo_proof'
DAYS = 30
LOGIN_PATH = '/m/login'
# The phone's own page of 0.6, a conversation with the assistant and its jobs: kept for one version at this address, which
# nothing links to. /m/ opens FreeVideo itself, on a phone as on a computer.
OLD_PHONE_PATH = '/m/old'
def password_page(request, *, incorrect=False, retry_after=0, status=401, back=''):
    response = device_pages.password(request, LOGIN_PATH, incorrect=incorrect, retry_after=retry_after,
                                     minutes=math.ceil(retry_after / 60), status=status, back=back)
    if retry_after:
        response.headers['Retry-After'] = str(retry_after)
        response.headers['X-FreeVideo-Retry-After'] = str(retry_after)
    return response


def asked_on(request, back=''):
    """Where a right password leads: back to the page of FreeVideo it was asked on, else to FreeVideo's first page. `back`: that
    page as the form carries it once a password was wrong, when the page asking is the sign-in's own."""
    try:
        said = urlsplit(back or request.headers.get('Referer', ''))
    except ValueError:
        return '/'
    ours = not said.scheme and not said.netloc if back else said.netloc == request.host
    if not ours or not said.path.startswith('/app/'):
        return '/'
    return said.path + ('?' + said.query if said.query else '')


def phone_file(path, root=None):
    """The page file /m/<name> stands for: .js/.css directly inside web/, the two wordmark SVGs and the glass skin phone.js loads (OLD_PHONE_PATH itself is PHONE_PAGE)."""
    root = (root or PHONE_WEB).resolve()
    name = path[len('/m/'):]
    if not (PHONE_FILE.fullmatch(name) or name in PHONE_ASSETS):
        return None
    try:
        found = (root / name).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    return found if found.parent in (root, root / 'assets', root / 'glass') and found.is_file() else None


def elsewhere(request):
    """The address of a private network the browser says, where it is not this computer's own (lan_addresses), or None."""
    said = lan_addresses.parse(request.host, 443 if request.secure else 80) if len(request.headers.getall('Host', [])) == 1 else None
    socket = request.transport.get_extra_info('sockname') if request.transport else None
    if said is None or not socket:
        return None
    return None if said == lan_addresses.parse(('[%s]:%d' if ':' in socket[0] else '%s:%d') % (socket[0].split('%')[0], socket[1])) else said


def same_origin(request):
    """Whether the sign-in form was this proxy's own page. Also at an address of a private network nobody allowed yet: the
    page there came from here too (a number cannot be pointed here by another website, as a name can), and signed in it
    only gets to ask for the address."""
    try:
        if len(request.headers.getall('Host', [])) != 1 or len(request.headers.getall('Origin', [])) != 1:
            return False
        origin = urlsplit(request.headers['Origin'])
        scheme = effective_scheme(request, origin.scheme)
        host = urlsplit(scheme + '://' + request.host)
        socket = request.transport.get_extra_info('sockname')
        allowed = {socket[0].split('%')[0]}
        if ipaddress.ip_address(socket[0].split('%')[0]).is_loopback:
            allowed.update(('localhost', '127.0.0.1', '::1'))
        own_port = host.port or (443 if scheme == 'https' else 80)
        mapped = lan_addresses.parse(request.host, own_port) is not None
        return ((host.hostname in allowed and own_port == socket[1] or mapped) and origin.hostname == host.hostname
                and (origin.port or (443 if origin.scheme == 'https' else 80)) == own_port
                and origin.scheme == scheme and not any((origin.path, origin.query, origin.fragment,
                                                         origin.username, origin.password)))
    except (ValueError, TypeError, IndexError, KeyError):
        return False


# A signed-in browser sends its cookie with any request, also one another website makes it send, so a request that can
# change something needs the device's proof in proxy_identity.CSRF_HEADER. An API client that sends only its bearer token
# is not a browser and is not asked. The only change made before there is a device to prove is signing in. The proof is
# never put in an address (addresses end up in logs, histories and diagnostic reports): the one form the page posts
# (FORM_PROOF, it cannot send a header) carries it as a field, read and removed here.
SAFE_METHODS = ('GET', 'HEAD', 'OPTIONS')
WITHOUT_PROOF = {('POST', LOGIN_PATH): 'signing in comes before there is a signed-in device to give a proof to'}
FORM_PROOF = frozenset(('/freevideo/library/download-zip', '/api/freevideo/library/download-zip'))
# What is read of such a form: the page splits a download into forms of at most 1 MiB (web/output_download.js).
FORM_PROOF_BYTES = 4 << 20
FORM_TOO_LARGE = 'This download asks for too many creations at once. Download them in smaller groups.'
PROOF_MISSING = 'This change has to come from the FreeVideo page opened with the access link. Reload the page and try again.'


async def needs_proof(request, secret):
    """True for a change from a signed-in browser that does not carry its device's proof ('too_large' for a form on
    FORM_PROOF past FORM_PROOF_BYTES). Such a form proves itself with its proxy_identity.PROOF_FIELD, which is taken out
    of the body it forwards (request['body'])."""
    device = request.get('lan_device')
    if request.method in SAFE_METHODS or not device or (request.method, request.path) in WITHOUT_PROOF:
        return False
    if proxy_identity.proof_matches(secret, device, request.headers.get(proxy_identity.CSRF_HEADER, '')):
        return False
    if request.method != 'POST' or request.path not in FORM_PROOF or request.content_type != 'application/x-www-form-urlencoded':
        return True
    data = b''
    while len(data) <= FORM_PROOF_BYTES:  # read() may give less than asked: read to the end, or past the limit
        chunk = await request.content.read(FORM_PROOF_BYTES + 1 - len(data))
        if not chunk:
            break
        data += chunk
    if len(data) > FORM_PROOF_BYTES:
        return 'too_large'
    fields = parse_qsl(data.decode('utf-8', 'replace'), keep_blank_values=True)
    offered = [value for name, value in fields if name == proxy_identity.PROOF_FIELD]
    if len(offered) != 1 or not proxy_identity.proof_matches(secret, device, offered[0]):
        return True
    request['body'] = urlencode([(name, value) for name, value in fields if name != proxy_identity.PROOF_FIELD]).encode()
    return False


# The first script of the signed-in page (injected into ComfyUI's page by inject_proof, served at PROOF_SCRIPT_PATH): it
# runs before every module, so every change the page makes through fetch or XMLHttpRequest to this server carries the
# device's proof (the freevideo_proof cookie), whoever holds a reference to fetch. A change refused for an old proof
# (FreeVideo restarted) is sent once more with the current one, which the refusal brought; when that fails too, the page
# hears 'freevideo-proof-expired' (web/proxy_proof.js says so). The wrappers name the functions they wrap
# (freevideoNative), so the page's check for other programs wrapping fetch still sees through them.
# A device whose sign-in has ended (another password, another link, not remembered) is refused every request: the open page
# is loaded again, once, and the password or the link is asked for, instead of failing at each press. Not while there are
# words in the box being written in, or in one of the assistant's (its chat's, the canvas bar's, a sentence being changed), or
# files put on there, which are kept nowhere else (a phone's browser asks nothing before it leaves; a finger on Send takes
# the focus out of the box): then the next refusal is looked at. Half a second is waited, as words that could not be sent are put
# back into their box first.
# scripts/test_proxy_page_proof.mjs runs this text.
PROOF_SCRIPT_PATH = '/m/proof.js'
SIGNED_OUT = 'X-FreeVideo-Signed-Out'       # on the link's own refusal, which a script gets as JSON
PAGE_PROOF_SCRIPT = r"""(() => {
    if (window.fetch && window.fetch.freevideoProof) return;
    const COOKIE = /(?:^|;\s*)freevideo_proof=([0-9a-f]{64})(?:;|$)/, UNSAFE = /^(POST|PUT|PATCH|DELETE)$/i, HEADER = 'X-FreeVideo-CSRF';
    const proof = () => { try { return COOKIE.exec(document.cookie || '')?.[1] || ''; } catch { return ''; } };
    const own = url => { try { return new URL(url, location.href).origin === location.origin; } catch { return false; } };
    const expired = async answer => {
        if (!answer || answer.status !== 403) return false;
        try { return (await answer.clone().json())?.error?.code === 'page_session_required'; } catch { return false; }
    };
    let left = false, waits = 0;
    const words = box => !!box && !/^(button|checkbox|radio|range|color|file|submit|reset|image|hidden)$/.test(box.type || '')
        && !!String('value' in box ? box.value : box.isContentEditable ? box.textContent : '').trim();
    const writing = () => words(document.activeElement) || [...document.querySelectorAll('.fv-chat-input textarea, .fv-aib-box, .fv-chat-edit-box')].some(words)
        || document.querySelectorAll('.fv-aib-files:not(.fv-chat-sent) li').length > 0;
    const seen = (answer, url) => {
        if (left || !answer || answer.status !== 401 && answer.status !== 429 || !own(url)) return answer;
        if (!answer.headers.get('X-FreeVideo-Signed-Out') && !/^text\/html/i.test(answer.headers.get('Content-Type') || '')) return answer;
        if (!waits) waits = setTimeout(() => { waits = 0; if (!left && !writing()) { left = true; location.reload(); } }, 500);
        return answer;
    };
    const native = window.fetch;
    const proved = async function (input, init) {
        let request;
        try { request = new Request(input, init); } catch { return native.call(window, input, init); }
        if (!UNSAFE.test(request.method) || !own(request.url) || !proof()) return seen(await native.call(window, input, init), request.url);
        const send = async () => {
            const copy = request.clone();
            const headers = new Headers(copy.headers);
            headers.set(HEADER, proof());
            return seen(await native.call(window, new Request(copy, {headers})), request.url);
        };
        const first = await send();
        if (!await expired(first)) return first;
        const again = await send();
        if (await expired(again)) window.dispatchEvent(new CustomEvent('freevideo-proof-expired'));
        return again;
    };
    proved.freevideoProof = true; proved.freevideoNative = native;
    window.fetch = proved;
    const XHR = window.XMLHttpRequest && window.XMLHttpRequest.prototype;
    if (!XHR) return;
    const open = XHR.open, send = XHR.send, header = XHR.setRequestHeader;
    XHR.open = function (method, url, ...rest) {
        this.__freevideoChange = UNSAFE.test(String(method)) && own(url);
        this.__freevideoProved = false;
        return open.call(this, method, url, ...rest);
    };
    // A request that names its proof itself keeps it (a second value would be joined to the first, and refused).
    XHR.setRequestHeader = function (name, value) {
        if (String(name).toLowerCase() === HEADER.toLowerCase()) this.__freevideoProved = true;
        return header.call(this, name, value);
    };
    XHR.send = function (body) {
        const value = this.__freevideoChange && !this.__freevideoProved ? proof() : '';
        if (value) { try { header.call(this, HEADER, value); } catch { /* already sent */ } }
        return send.call(this, body);
    };
    XHR.open.freevideoProof = XHR.send.freevideoProof = XHR.setRequestHeader.freevideoProof = true;
    XHR.open.freevideoNative = open; XHR.send.freevideoNative = send; XHR.setRequestHeader.freevideoNative = header;
})();
"""
PROOF_TAG = b'<script src="' + PROOF_SCRIPT_PATH.encode() + b'"></script>'


def inject_proof(html):
    """ComfyUI's page with the proof script first in its head (unchanged when it has no head)."""
    match = re.search(rb'<head(\s[^>]*)?>', html, re.IGNORECASE)
    return html if match is None else html[:match.end()] + PROOF_TAG + html[match.end():]


# Hop-by-hop headers belong to one connection; Content-Length follows the body actually sent.
HOP_BY_HOP = frozenset(('connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization', 'proxy-connection',
                        'te', 'trailer', 'transfer-encoding', 'upgrade', 'content-length'))


def input_allowed(request):
    """False for a /view request that would read from the input folder outside FreeVideo's own folders."""
    if request.path not in ('/view', '/api/view'):
        return True
    query = request.rel_url.query
    filename = query.get('filename', '')
    if filename.startswith('blake3:'):
        return False
    if filename.endswith('[input]'):
        kind = 'input'
    elif filename.endswith(('[output]', '[temp]')):
        return True
    else:
        kind = query.get('type', 'output')
    if kind != 'input':
        return True
    folder = query.get('subfolder', '').replace('\\', '/').strip('/')
    parts = [part for part in folder.split('/') if part not in ('', '.')]
    return bool(parts) and '..' not in parts and parts[0] in INPUT_FOLDERS


def matches(value, token):
    return bool(value) and hmac.compare_digest(value.encode(), token.encode())


def supplied(request):
    header = request.headers.get('Authorization', '')
    return request.cookies.get(COOKIE) or (header[7:].strip() if header[:7].lower() == 'bearer ' else '')


FRAME_FILE = re.compile(r'/freevideo/plugin-frame/[A-Za-z0-9_-]{24}/[^?#]+(?:\?[^#]*)?')


def frame_file(request):
    """A file of a plugin's page part, asked for by the frame it runs in. The frame has no origin of its own, so a browser sends no
    cookie with it: its address holds this start's token (plugin_frames.TOKEN), which only a page that came through here was
    given, and the service answers no other. It goes on without this device's identity."""
    if request.method not in ('GET', 'HEAD') or not FRAME_FILE.fullmatch(request.raw_path):
        return False
    path = request.raw_path.partition('?')[0]
    return not re.search(r'%(?:2e|2f|5c|25|00)', path, re.I) and not {'.', '..'} & set(path.split('/')) and '\\' not in path


def denied(request):
    if 'text/html' in request.headers.get('Accept', ''):
        return device_pages.link(request)
    return web.json_response(dict(error='This FreeVideo server needs its access token.'), status=401, headers={SIGNED_OUT: '1'})


def program_refused(status, code, message, action):
    return web.json_response(dict(error=dict(code=code, message=message, next_action=action)), status=status, headers={'Cache-Control': 'no-store'})


def no_key():
    return program_refused(401, 'unauthorized', 'This FreeVideo needs a connection key.', 'Send it as Authorization: Bearer KEY.')


def forwarded(request):
    """The browser's headers for ComfyUI, minus this connection's and our cookie.

    Host and Origin pass through unchanged: ComfyUI compares them only for a
    loopback Host, as a guard against other websites, and they match here.
    """
    headers = []
    for name, value in request.headers.items():
        lower = name.lower()
        if lower in HOP_BY_HOP or lower in ('authorization', 'x-freevideo-agent') or lower.startswith('x-freevideo-proxy-'):
            continue
        if lower == 'cookie':
            value = '; '.join(part for part in value.split(';') if part.strip() and
                              part.split('=', 1)[0].strip() not in (COOKIE, DEVICE_COOKIE, PROOF_COOKIE))
            if not value:
                continue
        headers.append((name, value))
    return headers


def create(upstream, token, engine=None):
    upstream = upstream.rstrip('/')
    sockets = 'ws' + upstream[len('http'):]
    client = []
    hop_secret = os.environ.pop(proxy_identity.ENV, '')
    # The device proofs this proxy gives and checks: the hop secret, or one of its own when none was configured (the
    # services behind it then trust nothing from it, and a browser still proves its changes here).
    proof_secret = hop_secret or secrets.token_hex(32)
    auth = PasswordAuth(engine)
    door = lan_addresses.Door(engine)
    login_lock = asyncio.Lock()

    def browser_headers(response, request):
        device = request.get('lan_device')
        if device and request.path in (OLD_PHONE_PATH, '/m/csrf'):
            response.headers['X-FreeVideo-CSRF'] = proxy_identity.csrf(proof_secret, device)
        if device:
            # The signed-in page reads its proof here (web/proxy_proof.js), with no request of its own; this proxy never
            # takes the cookie as a proof, and other websites can neither read it nor have it sent.
            value = proxy_identity.csrf(proof_secret, device)
            if request.cookies.get(PROOF_COOKIE) != value:
                response.set_cookie(PROOF_COOKIE, value, httponly=False, samesite='Strict', secure=request.secure, path='/')
        session = request.get('lan_session')
        if session and session['remember']:
            response.set_cookie(DEVICE_COOKIE, request.cookies[DEVICE_COOKIE], max_age=REMEMBER_SECONDS,
                                httponly=True, samesite='Lax', secure=request.secure, path='/')
        return response

    async def login(request):
        if not same_origin(request):
            return web.Response(status=403)
        # The rest of the proxy streams unlimited uploads. Only login is bounded.
        body = bytearray()
        async for chunk in request.content.iter_chunked(4096):
            body.extend(chunk)
            if len(body) > 16384:
                return web.Response(status=413)
        from urllib.parse import parse_qs
        try:
            if request.content_type != 'application/x-www-form-urlencoded':
                return web.Response(status=415)
            fields = parse_qs(body.decode('utf-8'), keep_blank_values=True, max_num_fields=8)
            texts = fields.get('password', [''])
            text = texts[0] if len(texts) == 1 else ''
            remember = fields.get('remember') == ['1']
            back = asked_on(request, fields.get('back', [''])[0])
        except (ValueError, UnicodeError):
            return web.Response(status=400)
        ip = request.remote or ''  # Never trust X-Forwarded-For for attempt limits.
        async with login_lock:
            started = time.monotonic()
            await asyncio.to_thread(auth.reload, shared_file.TRIES)
            record = auth.record
            correct = await asyncio.to_thread(lan_password.verify_record, record, text)
            await asyncio.sleep(max(0, LOGIN_DELAY - (time.monotonic() - started)))
            await asyncio.to_thread(auth.reload, shared_file.TRIES)
            if not auth.enabled or auth.record != record:
                return password_page(request, incorrect=True, back=back)
            now = time.monotonic()
            remaining = auth.attempts.remaining(ip, now)
            if remaining:
                auth.log(ip, 'locked')
                return password_page(request, retry_after=remaining, status=429, back=back)
            if not correct:
                remaining = auth.attempts.failed(ip, now)
                if remaining:
                    auth.log(ip, 'locked')
                return password_page(request, incorrect=True, retry_after=remaining,
                                     status=429 if remaining else 401, back=back)
            value = await asyncio.to_thread(auth.issue, remember, time.time())
            auth.attempts.success(ip)
            auth.log(ip, 'success')
            response = web.Response(status=303, headers={'Location': back, 'Cache-Control': 'no-store'})
            response.set_cookie(DEVICE_COOKIE, value, max_age=REMEMBER_SECONDS if remember else None,
                                httponly=True, samesite='Lax', secure=request.secure, path='/')
            return response

    def forwarding_headers(request):
        # An address the person allowed is this FreeVideo's as much as its own: the services behind compare with it
        # (agent.access.check), and an Origin that says another is refused there as ever.
        said = request.get('lan_address')
        headers = forwarded(request) + proxy_identity.headers(request, hop_secret, request.host if said else None)
        if request.get('lan_device'):
            headers.append((proxy_identity.DEVICE, request['lan_device']))
        if request.get('lan_program'):
            headers.append((proxy_identity.PROGRAM, request['lan_program']))
        return headers

    async def startup(app):
        # No total timeout: downloads and the progress socket last as long as they need.
        client.append(ClientSession(auto_decompress=False, cookie_jar=DummyCookieJar(),
                                    timeout=ClientTimeout(total=None, sock_connect=10), connector=TCPConnector(limit=0)))

    async def cleanup(app):
        await client[0].close()

    async def forward(request):
        body = request.get('body', request.content if request.body_exists else None)
        # ComfyUI's page for a signed-in browser gets the proof script first (inject_proof): asked for uncompressed.
        # FreeVideo's own page too, every view of it (/app/...); its scripts and pictures are under /app/assets/.
        page = request.method == 'GET' and bool(request.get('lan_device')) and (
            request.path in ('/', '/index.html') or request.path.startswith('/app/') and '.' not in request.path.rsplit('/', 1)[1])
        # Asked for whole: a browser that kept the page from before would otherwise be told to use that one, without the script.
        headers = [(name, value) for name, value in forwarding_headers(request)
                   if not (page and name.lower() in ('accept-encoding', 'if-none-match', 'if-modified-since'))]
        if page:
            headers.append(('Accept-Encoding', 'identity'))  # the client would otherwise ask for a compressed answer itself
        if request.headers.get('Content-Encoding', '').strip().lower() in ('gzip', 'deflate', 'br', 'zstd'):
            # aiohttp unpacks such a body as it is read here: it goes on plain, in chunks.
            headers = [(name, value) for name, value in headers if name.lower() != 'content-encoding']
        elif body is not None and body is request.content and request.content_length is not None:
            headers.append(('Content-Length', str(request.content_length)))  # else it goes on in chunks, its size unsaid
        try:
            async with client[0].request(request.method, URL(upstream + request.get('sent_path', request.raw_path), encoded=True),
                                                     headers=headers, data=body, allow_redirects=False) as reply:
                if page and reply.status == 200 and reply.content_type == 'text/html' and not reply.headers.get('Content-Encoding'):
                    response = web.Response(status=200, body=inject_proof(await reply.read()))
                    for name, value in reply.headers.items():
                        if name.lower() not in HOP_BY_HOP and name.lower() not in ('content-length', 'etag', 'last-modified'):
                            response.headers.add(name, value)
                    response.headers['Cache-Control'] = 'no-store'
                    return browser_headers(response, request)
                response = web.StreamResponse(status=reply.status, reason=reply.reason)
                for name, value in reply.headers.items():
                    if name.lower() not in HOP_BY_HOP:
                        response.headers.add(name, value)
                if reply.content_length is not None:
                    response.content_length = reply.content_length
                browser_headers(response, request)
                await response.prepare(request)
                checked, ending = time.monotonic(), lan_programs.Ending(engine)
                try:
                    async for chunk in reply.content.iter_chunked(1 << 16):
                        if request.get('lan_program') and time.monotonic() - checked > WELCOME_SECONDS:
                            checked = time.monotonic()
                            if await asyncio.to_thread(ending.ended, request['lan_program'], unread_too=True):
                                if request.transport is not None:
                                    request.transport.abort()       # its key ended while it was reading
                                return response
                        await response.write(chunk)
                    await response.write_eof()
                except ConnectionResetError:
                    # The browser went away mid-way (a closed tab, a video seeking elsewhere): nothing went wrong.
                    pass
                except (client_exceptions.ClientPayloadError, client_exceptions.ServerDisconnectedError) as error:
                    # ComfyUI stopped in the middle of its answer. The status has been sent, so dropping the connection is
                    # how the browser learns the answer is incomplete, rather than taking a cut-off file as whole.
                    logging.getLogger(__name__).warning('[FreeVideo] An answer from FreeVideo ended early (%s).', type(error).__name__)
                    if request.transport is not None:
                        request.transport.abort()
                return response
        except client_exceptions.ClientConnectorError:
            return web.json_response(dict(error='FreeVideo is not answering yet.'), status=502)

    async def program_of(request):
        return await asyncio.to_thread(lan_programs.who, engine, request.headers.get('Authorization', ''))

    def still_welcome(request):
        """Whether what let this request in still would; None when that cannot be read now."""
        auth.reload()
        if not auth.enabled:
            return matches(supplied(request), token)
        header = request.headers.get('Authorization', '')
        if header[:7].lower() == 'bearer ' and matches(header[7:].strip(), token):
            return True
        if not auth.record:
            return None
        try:
            return auth.authenticate(request.cookies.get(DEVICE_COOKIE), time.time(), strict=True) is not None
        except OSError:
            return None

    async def until_unwelcome(request):
        """A line stays open for as long as the page: it ends soon after its password was changed or its device removed."""
        unread = 0
        while unread < WELCOME_UNREAD:
            await asyncio.sleep(WELCOME_SECONDS)
            welcome = still_welcome(request)
            if welcome is False:
                return
            unread = unread + 1 if welcome is None else 0

    async def websocket(request):
        browser = browser_headers(web.WebSocketResponse(max_msg_size=0), request)
        await browser.prepare(request)
        headers = [(k, v) for k, v in forwarding_headers(request) if k.lower() not in (
            'sec-websocket-key', 'sec-websocket-version', 'sec-websocket-extensions', 'sec-websocket-protocol')]
        try:
            async with client[0].ws_connect(URL(sockets + request.raw_path, encoded=True), headers=headers,
                                                        max_msg_size=0, autoping=True) as comfy:
                async def pump(source, target):
                    async for message in source:
                        if message.type == WSMsgType.TEXT:
                            await target.send_str(message.data)
                        elif message.type == WSMsgType.BINARY:
                            await target.send_bytes(message.data)
                        else:
                            break
                tasks = [asyncio.ensure_future(pump(browser, comfy)), asyncio.ensure_future(pump(comfy, browser)),
                         asyncio.ensure_future(until_unwelcome(request))]
                _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
        except (client_exceptions.ClientError, ConnectionError):
            pass
        finally:
            await browser.close()
        return browser

    async def handle(request):
        path = request.raw_path.partition('?')[0]
        program = engine is not None and lan_programs.PATH.fullmatch(path) is not None
        if program:
            # A program on another computer: its key is all it needs, and opens these requests only. A wrong one is no try
            # at the password.
            request['lan_program'] = await program_of(request)
            if request['lan_program']:
                address = elsewhere(request)
                if address is not None and not door.allows(address):
                    try:
                        door.ask(address, time.time())
                    except OSError as error:
                        logging.getLogger(__name__).warning('[FreeVideo] An address waiting to be allowed could not be kept (%s).', type(error).__name__)
                    return program_refused(403, 'address_not_allowed', 'This address of FreeVideo is not allowed yet.',
                                           'Allow it on the computer that runs FreeVideo: the phone panel, or freevideo allow-address.')
                request['lan_address'], request['sent_path'] = address, path
                return await forward(request)
        auth.reload()
        if frame_file(request):
            return await forward(request)
        if auth.enabled:
            if request.path == LOGIN_PATH and request.method == 'POST':
                return await login(request)
            cookie = request.cookies.get(DEVICE_COOKIE)
            try:
                session = auth.authenticate(cookie, time.time(), strict=True)
            except OSError:         # in use for a moment: asked again beside the other devices' requests, not before them
                session = await asyncio.to_thread(auth.authenticate, cookie, time.time(), 4)
            if session:
                request['lan_device'] = session['hash']
                request['lan_session'] = session
            else:
                header = request.headers.get('Authorization', '')
                if not (header[:7].lower() == 'bearer ' and matches(header[7:].strip(), token)):
                    if program:
                        return no_key()
                    remaining = auth.attempts.remaining(request.remote or '', time.monotonic())
                    return password_page(request, retry_after=remaining, status=429 if remaining else 401)
        else:
            offered = request.rel_url.query.get('token')
            if offered is not None:
                if not matches(offered, token):
                    return denied(request)
                # Preserve the existing one-time link exchange and cookie behavior.
                rest = [(k, v) for k, v in request.rel_url.query.items() if k != 'token']
                response = web.Response(status=303, headers={'Location': request.rel_url.path + ('?' + urlencode(rest) if rest else '')})
                response.set_cookie(COOKIE, token, max_age=DAYS * 86400, httponly=True, samesite='Lax',
                                    secure=request.secure, path='/')
                return response
            if not matches(supplied(request), token):
                return no_key() if program else denied(request)
            if matches(request.cookies.get(COOKIE), token):
                request['lan_device'] = hashlib.sha256(token.encode()).hexdigest()
        # A query token in password mode neither authenticates nor reaches ComfyUI.
        if auth.enabled and 'token' in request.query:
            rest = [(k, v) for k, v in request.rel_url.query.items() if k != 'token']
            location = request.path + ('?' + urlencode(rest) if rest else '')
            return browser_headers(web.Response(status=303, headers={'Location': location}), request)
        address = elsewhere(request) if engine is not None else None
        if address is not None and door.allows(address):
            request['lan_address'], address = address, None
        polls = request.path == device_pages.ADDRESS_PATH
        if request.method == 'GET' and request.get('lan_device') and (polls or address is not None and 'text/html' in request.headers.get('Accept', '')):
            if address is not None:
                try:
                    (door.still if polls else door.ask)(address, time.time())
                except OSError as error:        # the page asks again, and names the command that allows it
                    logging.getLogger(__name__).warning('[FreeVideo] An address waiting to be allowed could not be kept (%s).', type(error).__name__)
            if polls:
                return web.json_response(dict(allowed=address is None), headers={'Cache-Control': 'no-store'})
            return browser_headers(device_pages.waiting(request, address), request)
        refused = await needs_proof(request, proof_secret)
        if refused == 'too_large':
            return browser_headers(web.json_response(dict(error=dict(code='request_too_large', message=FORM_TOO_LARGE)),
                                                     status=413, headers={'Cache-Control': 'no-store'}), request)
        if refused:
            return browser_headers(web.json_response(dict(error=dict(code='page_session_required', message=PROOF_MISSING)),
                                                     status=403, headers={'Cache-Control': 'no-store'}), request)
        if request.path.startswith('/m/') and request.path != LOGIN_PATH and request.method in ('GET', 'HEAD'):
            if not request.get('lan_device'):
                return web.Response(status=403)
            if request.path == '/m/csrf':
                response = web.json_response(dict(csrf=proxy_identity.csrf(proof_secret, request['lan_device'])))
            elif request.path == PROOF_SCRIPT_PATH:
                response = web.Response(text=PAGE_PROOF_SCRIPT if request.method == 'GET' else '', content_type='text/javascript', charset='utf-8')
            elif request.path == '/m/':
                # The one link the launcher shows, or a bookmark of it: FreeVideo itself.
                response = web.Response(status=303, headers={'Location': '/'})
            elif request.path == OLD_PHONE_PATH:
                response = web.Response(text=PHONE_PAGE if request.method == 'GET' else '', content_type='text/html', charset='utf-8')
            else:
                found = phone_file(request.path)
                if found is None:
                    return web.Response(status=404, headers={'Cache-Control': 'no-store'})
                response = web.Response(body=found.read_bytes() if request.method == 'GET' else b'',
                                        content_type=PHONE_TYPES[found.suffix], charset='utf-8')
            response.headers['Cache-Control'] = 'no-store'
            return browser_headers(response, request)
        if request.headers.get('Upgrade', '').lower() == 'websocket':
            return await websocket(request)
        if not input_allowed(request):
            return browser_headers(web.Response(status=403, headers={'Cache-Control': 'no-store'}), request)
        return await forward(request)

    app = web.Application(client_max_size=0)
    app.on_startup.append(startup)
    app.on_cleanup.append(cleanup)
    open_lines.close_when_ending(app)
    app.router.add_route('*', '/{path:.*}', handle)
    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--listen', required=True)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--upstream', required=True, help='The local FreeVideo, http://127.0.0.1:PORT')
    parser.add_argument('--token-file', type=Path, required=True)
    parser.add_argument('--tls-cert', type=Path)
    parser.add_argument('--tls-key', type=Path)
    args = parser.parse_args(argv)
    token = args.token_file.read_text(encoding='utf-8').strip()
    if len(token) < 32:
        raise SystemExit('The access token is missing or too short: ' + str(args.token_file))
    if not args.upstream.startswith('http://127.0.0.1:'):
        raise SystemExit('The upstream must be the FreeVideo on this computer')
    context = None
    if args.tls_cert:
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain(args.tls_cert, args.tls_key)
    web.run_app(create(args.upstream, token, args.token_file.parent.parent), host=args.listen, port=args.port, ssl_context=context,
                access_log=None, print=None, shutdown_timeout=open_lines.REQUEST_SECONDS)


if __name__ == '__main__':
    main()
