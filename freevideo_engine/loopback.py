"""Whether this computer gets through to itself at 127.0.0.1, asked before the page service waits for it.

On Windows, Python makes its event loop with a connection to itself there, and waits for it without a time limit. A proxy,
VPN or firewall that drops such connections left a service that never opened and never said why. Standard library only.

And a question to an address of this computer where nothing listens (connect, opener): Windows asks three times, half a second
and more apart, before it says that it was refused, about two seconds in all, and a start asks such addresses again and again.
"""
import http.client
import ipaddress
import os
import socket
import time
from urllib.request import HTTPHandler, HTTPSHandler, ProxyHandler, build_opener

TRY_SECONDS, WAIT_SECONDS = 2., 8.     # a computer that is only busy gets through at one of the tries
BLOCKED = 'This computer does not get through to itself at 127.0.0.1'      # known to failure_details


def problem(seconds=TRY_SECONDS):
    """None when a connection gets through, else what happened to it in a few words."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            listener.settimeout(seconds)
            with socket.create_connection(listener.getsockname(), timeout=seconds):
                listener.accept()[0].close()
        return None
    except TimeoutError:
        return 'no answer in time'
    except OSError as error:
        return 'error %s' % (getattr(error, 'winerror', None) or error.errno)


def ensure():
    """End the service with BLOCKED when none of the tries gets through; at once when one does."""
    if os.name != 'nt':
        return      # the event loop needs no connection there
    end = time.monotonic() + WAIT_SECONDS
    while True:
        began = time.monotonic()
        found = problem()
        if found is None:
            return
        if time.monotonic() >= end:
            raise SystemExit('[FreeVideo] %s (%s).' % (BLOCKED, found))
        time.sleep(max(0., TRY_SECONDS - (time.monotonic() - began)))      # one that is refused at once is tried as slowly


AGAIN, PAUSE = 3, .05        # as often as Windows itself asks: a service whose line of callers is full refuses one for a moment too
_INITIAL_RTO = 0x98000011    # SIO_TCP_INITIAL_RTO: USHORT Rtt, UCHAR MaxSynRetransmissions
_NO_MORE = 0xFE              # TCP_INITIAL_RTO_NO_SYN_RETRANSMISSIONS, Windows 10 1709 and later; an older one goes on as it did


def _itself(host):
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _say_at_once(connection):
    """This connection is refused when it is refused, and not asked for again by Windows."""
    try:
        import ctypes
        from ctypes import wintypes
        ask = ctypes.WinDLL('ws2_32').WSAIoctl
        ask.argtypes = [ctypes.c_size_t, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p, ctypes.c_void_p]
        given = (ctypes.c_ubyte * 4)(0xFF, 0xFF, _NO_MORE, 0)       # Rtt: as it is set on this computer
        answered = wintypes.DWORD()
        return ask(connection.fileno(), _INITIAL_RTO, given, len(given), None, 0, ctypes.byref(answered), None, None) == 0
    except (OSError, AttributeError):
        return False


def connect(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
    """socket.create_connection, which on Windows learns in a tenth of a second that nothing listens at an address of this computer."""
    host, port = address
    if os.name != 'nt' or not _itself(host):
        return socket.create_connection(address, timeout, source_address)
    for turn in range(AGAIN):
        refused = other = None
        for family, kind, protocol, _, there in socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM):
            try:
                connection = socket.socket(family, kind, protocol)
            except OSError as error:        # a computer without this kind of address
                other = error
                continue
            try:
                if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                    connection.settimeout(timeout)
                if source_address:
                    connection.bind(source_address)
                quick = _say_at_once(connection)
                connection.connect(there)
                return connection
            except ConnectionRefusedError as error:
                connection.close()
                refused = error
            except OSError as error:        # the next address may be reached, as with the system's own way
                connection.close()
                other = error
            except BaseException:
                connection.close()
                raise
        if refused is None or not quick or turn == AGAIN - 1:
            raise refused or other
        time.sleep(PAUSE)


class _Connection(http.client.HTTPConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = connect


class Handler(HTTPHandler):
    """For an opener that has more to do than opener()."""
    def http_open(self, request):
        return self.do_open(_Connection, request)


class _Unused(HTTPSHandler):
    """Takes the place of the one every opener has, which reads all certificates of the system when it is made."""
    def __init__(self):
        pass

    def https_open(self, request):
        raise ValueError('An address of this computer is asked without a certificate')


def opener():
    """For FreeVideo's own addresses on this computer: no proxy, no certificates, and no wait where nothing listens."""
    return build_opener(ProxyHandler({}), Handler(), _Unused())
