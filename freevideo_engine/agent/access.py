"""Peer and browser-origin policy, independent of bearer authentication."""
import ipaddress
import re
import socket as sockets
from urllib.parse import urlsplit

from .jobs import JobError
from .. import proxy_identity
from ..origin_scheme import effective_scheme


RESERVED_CLIENT = 'task:'
# Private networks between computers (Tailscale) number their devices from this range, and so do some internet providers their
# customers: is_private is False for it, and an address of it says nothing by itself (between_computers).
SHARED = ipaddress.ip_network('100.64.0.0/10')
# The client field of the tasks FreeVideo itself asks for: the page and the remote devices (task:page, page:<tab>, page),
# a canvas's cards, a cast member's pictures, a film's shots.
OWN_CLIENT = re.compile(r'(task|page|canvas|cast|production)(:|$)', re.I)


def client_name(request, default=None):
    """The X-FreeVideo-Client name an Agent sends, at most 80 characters, or default.

    A name in the task interface's own namespace (task:page, task:remote:<device>) is read as agent:<name>:
    an Agent never owns, replays or restarts a task as the page or a remote device."""
    name = request.headers.get('X-FreeVideo-Client', '')[:80]
    if not name:
        return default
    if name.casefold().startswith(RESERVED_CLIENT):
        name = ('agent:' + name)[:80]
    return name


def is_agent(name):
    """Whether a task's client is an Agent's name, not one of FreeVideo's own."""
    return bool(name) and not OWN_CLIENT.match(name)


def carries_token(request):
    """Whether a request comes with an assistant's token, right or wrong. Such a request is never the page's own: it is
    given no key of the page, and one it brings counts for nothing."""
    header = request.headers.get('Authorization', '')
    return header[:7].lower() == 'bearer ' or bool(request.headers.get('X-FreeVideo-Agent'))


def peer_address(request):
    peer = request.transport.get_extra_info('peername') if request.transport else None
    try:
        address = ipaddress.ip_address(peer[0].split('%')[0])
        address = address.ipv4_mapped if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped else address
        if address.is_loopback and proxy_identity.trusted(request):
            address = ipaddress.ip_address(request.headers.get(proxy_identity.PEER, '').split('%')[0])
        return address.ipv4_mapped if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped else address
    except (TypeError, ValueError, IndexError):
        return None


def leaves_by(address):
    """This computer's own address its way to `address` starts from, or None. Connecting a UDP socket sends nothing."""
    try:
        with sockets.socket(sockets.AF_INET, sockets.SOCK_DGRAM) as probe:
            probe.connect((str(address), 9))
            return ipaddress.ip_address(probe.getsockname()[0])
    except (OSError, ValueError):
        return None


def between_computers(request, address):
    """Whether a device with an address of SHARED came over a network this computer is itself on by such an address: it
    connected to that address, and the way back to it starts there. Only on the word of FreeVideo's own proxy, which has asked
    for the link's key or the password; every other rule holds for it as for a device of the local network."""
    if address.version != 4 or address not in SHARED or not proxy_identity.trusted(request):
        return False
    try:
        here = ipaddress.ip_address(request.headers.get(proxy_identity.HERE, '').split('%')[0])
    except ValueError:
        return False
    here = getattr(here, 'ipv4_mapped', None) or here
    return here.version == 4 and here in SHARED and leaves_by(address) == here


def lan_enabled():
    from ..comfy_bridge import installation_root
    from ..desktop_runtime import launcher_root
    from ..launcher_settings import Store
    # The launcher's switch saves into the launcher folder, the page's switch into the installation. Access needs
    # every copy of one of the two to say yes, and the most recently saved copy anywhere to say yes too, so a switch
    # turned off in one place stays off even when another place still holds an older yes.
    try:
        stores = [Store(root()) for root in (installation_root, launcher_root)]
        copies = [value for store in stores for value in store.current()]
        newest = max(copies, key=lambda saved: saved.get('saved_at_ns', 0))
        from ..lan_page import last_switched
        return (newest.get('lan_access') is True and last_switched(copies)[1]
                and any(store.currently_allows('lan_access') for store in stores))
    except (OSError, ValueError):
        return False


def others_allowed(request):
    """Whether other devices may reach this FreeVideo now: the saved switch, or, only for a request the proxy vouches for,
    the server command that started both."""
    if lan_enabled():
        return True
    app = getattr(request, 'app', None)
    run = app.get(proxy_identity.RUN_KEY) if app is not None else None
    if not run or not proxy_identity.trusted(request):
        return False
    from ..lan_page import run_open
    return run_open(run)


def check(request, *, local=False, lan=False):
    address = peer_address(request)
    proxied = proxy_identity.HEADER in request.headers
    # Only explicitly listed browser routes may use a verified proxy device.
    local_only = local and not (proxied and lan and bool(proxy_identity.device(request)))
    if (proxied and (not proxy_identity.trusted(request) or local_only or not others_allowed(request))
            or address is None or not address.is_loopback and (
                local_only or not (address.is_private or between_computers(request, address)) or not others_allowed(request))):
        raise JobError('local_only', 'Peer is not permitted')
    socket = request.transport.get_extra_info('sockname') if request.transport else None
    # Why the request was refused, in facts of this computer only (never what the request itself named): the page says
    # what to open. 'port' carries the port FreeVideo answers on.
    reason, listening = 'name', None
    try:
        host = urlsplit(request.scheme + '://' + request.host)
        allowed = {socket[0].split('%')[0]} if socket else set()
        if address.is_loopback:
            allowed.update(('localhost', '127.0.0.1', '::1'))
        scheme = request.scheme
        if proxied:
            proxy_origin = urlsplit(request.headers.get(proxy_identity.ORIGIN, ''))
            if (host.hostname, host.port) == (proxy_origin.hostname, proxy_origin.port):
                allowed.add(proxy_origin.hostname)
                socket = (proxy_origin.hostname, proxy_origin.port)
                scheme = proxy_origin.scheme
        if host.hostname not in allowed:
            raise ValueError
        if host.port not in (None, socket[1]):
            # The port this computer answers on; not through the LAN proxy, where it would be the loopback port behind
            # it, which another device can neither reach nor needs.
            reason, listening = 'port', None if proxied else socket[1]
            raise ValueError
        reason = 'origin'
        if len(request.headers.getall('Origin', [])) > 1:
            raise ValueError
        origin = request.headers.get('Origin')
        if origin is not None:
            parsed = urlsplit(origin)
            port = parsed.port or (443 if parsed.scheme == 'https' else 80)
            wanted = scheme if proxied else effective_scheme(request, parsed.scheme)
            own_port = host.port or (443 if wanted == 'https' else 80)
            if (parsed.scheme != wanted or parsed.hostname != host.hostname or port != own_port
                    or parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password):
                raise ValueError
    except (ValueError, TypeError, IndexError):
        detail = dict(reason=reason, **({'port': listening} if isinstance(listening, int) else {}))
        raise JobError('origin_forbidden', 'Origin or Host does not identify this instance', details=[detail]) from None
