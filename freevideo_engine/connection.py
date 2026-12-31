"""Whether this computer certainly has no internet: asked before work that would only fail for want of it. Nothing is sent but a
name lookup and an opened connection, which is closed at once."""
import errno
import socket
import threading
import time
from urllib.parse import urlsplit


# An answer after this long says nothing: a slow name server and a dropped connection look the same.
WAIT_SECONDS = 3.
AGAIN_GONE, AGAIN = 3., 15.
_AWAY = {getattr(errno, name) for name in ('ENETUNREACH', 'EHOSTUNREACH', 'ENETDOWN', 'EADDRNOTAVAIL') if hasattr(errno, name)}
_NO_NAME = {getattr(socket, name) for name in ('EAI_AGAIN', 'EAI_NONAME', 'EAI_NODATA', 'EAI_FAIL') if hasattr(socket, name)}


def _hosts():
    from .network import SOURCES
    return [urlsplit(url).hostname for url in (*SOURCES['pypi'].values(), SOURCES['github']['official'], SOURCES['vdn-models']['modelscope'])]


def _away(host):
    """True where the computer itself says that nothing of this name can be reached."""
    begun = time.monotonic()
    try:
        rows = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        return error.errno in _NO_NAME and time.monotonic() - begun < WAIT_SECONDS
    except (OSError, UnicodeError):
        return False
    for family, kind, protocol, _, address in rows:
        try:
            with socket.socket(family, kind, protocol) as one:
                one.settimeout(WAIT_SECONDS)
                one.connect(address)
            return False
        except TimeoutError:
            return False
        except OSError as error:
            if error.errno not in _AWAY:
                return False
    return bool(rows)


def gone(environ=None):
    """True only where it is certain. A proxy or an address of the person's own may reach what this computer cannot: False."""
    from . import network, proxy
    env = network.proxy_environment(environ)
    if proxy.configured(env) or network.own_addresses(env) or network.configured_source('github', env):
        return False
    return all(_away(host) for host in _hosts())


class Watch:
    """`gone` asked again in the background for as long as somebody wants to know; nobody waits for it."""

    asks = staticmethod(gone)

    def __init__(self, ask=None, clock=time.monotonic):
        self.ask, self.clock = ask or self.asks, clock
        self.is_gone, self._next, self._thread = False, None, None

    def look(self, wanted):
        if not wanted:
            self.is_gone, self._next = False, None
            return
        if self._thread is not None and self._thread.is_alive() or self._next is not None and self.clock() < self._next:
            return
        self._thread = threading.Thread(target=self._read, name='freevideo-connection', daemon=True)
        self._thread.start()

    def _read(self):
        try:
            found = bool(self.ask())
        except Exception:
            found = False           # not known: nothing is held back
        self._next = self.clock() + (AGAIN_GONE if found else AGAIN)
        self.is_gone = found
