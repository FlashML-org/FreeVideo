"""Ephemeral identity of the product proxy's hop to the local backend.

The service supplies a fresh secret to its two children, never to arguments,
settings, receipts or logs. An unconfigured standalone proxy fails closed for
Agent endpoints. Ordinary forwarding headers never establish trust.
"""
import hmac
from functools import lru_cache

ENV = 'FREEVIDEO_PROXY_HOP_SECRET'
# Set, with the hop secret, by `freevideo server --listen ADDRESS` for the one page service it starts: the address other
# devices open. That command is their permission while it runs, for requests its own proxy vouches for and no others
# (agent.access.check), until network access is turned off on the page. Read once and dropped from the environment.
NETWORK_RUN = 'FREEVIDEO_NETWORK_RUN'
RUN_KEY = 'freevideo_network_run'
HEADER = 'X-FreeVideo-Proxy-Hop'
PEER = 'X-FreeVideo-Proxy-Peer'
ORIGIN = 'X-FreeVideo-Proxy-Origin'
HERE = 'X-FreeVideo-Proxy-Here'            # this computer's own address the device came in by, whatever address it named
DEVICE = 'X-FreeVideo-Proxy-Device'
PROGRAM = 'X-FreeVideo-Proxy-Program'      # the id of the key a program on another computer sent (lan_programs)
# The proof a signed-in browser sends with a change (a form post, which cannot send a header: a PROOF_FIELD field).
CSRF_HEADER = 'X-FreeVideo-CSRF'
PROOF_FIELD = 'fv_csrf'


@lru_cache(maxsize=1)
def app_key():
    from aiohttp import web
    return web.AppKey('freevideo_proxy_hop_secret', str)


# Made once here, while this module is imported: aiohttp names a key after the first module-level frame on the stack
# that creates it, and a thread's stack (an executor thread, a server whose loop runs on its own thread) has none, so
# a first call there failed with UnboundLocalError and every request through the access check answered 500.
try:
    app_key()
except ImportError:  # no aiohttp: no server either
    pass


def headers(request, secret, said=None):
    """`said`: the host and port the browser named, where the person allowed that address (lan_addresses)."""
    peer = request.transport.get_extra_info('peername') if request.transport else None
    socket = request.transport.get_extra_info('sockname') if request.transport else None
    host = ('[%s]' if ':' in socket[0] else '%s') % socket[0] if socket else ''
    origin = '%s://%s' % (request.scheme, said) if said else '%s://%s:%d' % (request.scheme, host, socket[1]) if socket else ''
    return [(HEADER, secret or 'unconfigured'), (PEER, str(peer[0]) if peer else ''), (ORIGIN, origin),
            (HERE, str(socket[0]) if socket else '')]


def trusted(request):
    app = getattr(request, 'app', None)
    secret = app.get(app_key(), '') if app is not None else ''
    offered = request.headers.get(HEADER, '')
    return bool(secret and offered) and hmac.compare_digest(secret.encode(), offered.encode())


def other_device(request):
    """Another device's request, where somebody at this computer can be asked: not a server started for its devices."""
    return HEADER in request.headers and not request.app.get(RUN_KEY)


def csrf(secret, device):
    """A browser proof bound to one authenticated device and this proxy hop."""
    return hmac.new(secret.encode(), ('lan-csrf:' + device).encode(), 'sha256').hexdigest()


def device(request):
    return request.headers.get(DEVICE, '') if trusted(request) else ''


def program(request):
    return request.headers.get(PROGRAM, '') if trusted(request) else ''


def proof_matches(secret, identity, offered):
    """Whether `offered` is the proof csrf() gives this device under this hop secret (compared in constant time)."""
    return bool(secret and identity and offered) and hmac.compare_digest(offered.encode(), csrf(secret, identity).encode())


def check_csrf(request):
    return proof_matches(request.app.get(app_key(), ''), device(request), request.headers.get(CSRF_HEADER, ''))
