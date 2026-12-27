"""HTTPS through a SOCKS5 proxy for urllib, which knows none. The proxy looks the host's name up, as curl's socks5h does."""
import http.client
import socket
from urllib.parse import unquote, urlsplit
import urllib.request

REFUSED = {1: 'it failed', 2: 'its rules do not allow it', 3: 'the network cannot be reached', 4: 'the host cannot be reached',
           5: 'the host refused', 6: 'it took too long', 7: 'it cannot do this', 8: 'it does not know this kind of address'}


def _read(sock, count):
    data = b''
    while len(data) < count:
        part = sock.recv(count - len(data))
        if not part:
            raise OSError('The SOCKS proxy closed the connection')
        data += part
    return data


def through(address, host, port, timeout=None, connect=socket.create_connection):
    """A socket to host:port through the proxy socks5://[name:password@]host:port. OSError when it cannot be had.
    `connect((host, port), timeout)` makes the connection to the proxy itself."""
    said = urlsplit(address)
    name, password = (unquote(part or '').encode() for part in (said.username, said.password))
    where = host.encode('idna')
    if max(len(name), len(password), len(where)) > 255:
        raise OSError('Too long for a SOCKS proxy')
    sock = connect((said.hostname, said.port or 1080), timeout)
    try:
        sock.sendall(b'\x05\x02\x00\x02' if name else b'\x05\x01\x00')
        version, method = _read(sock, 2)
        if version != 5 or method not in (0, 2) or method == 2 and not name:
            raise OSError('This is no SOCKS5 proxy, or it wants a name and a password')
        if method == 2:
            sock.sendall(b'\x01' + bytes([len(name)]) + name + bytes([len(password)]) + password)
            if _read(sock, 2)[1]:
                raise OSError('The SOCKS proxy refused the name or the password')
        sock.sendall(b'\x05\x01\x00\x03' + bytes([len(where)]) + where + port.to_bytes(2, 'big'))
        version, answer, _, kind = _read(sock, 4)
        if version != 5 or answer:
            raise OSError('The SOCKS proxy did not connect: ' + REFUSED.get(answer, 'unknown answer'))
        _read(sock, 2 + (4 if kind == 1 else 16 if kind == 4 else _read(sock, 1)[0]))
        return sock
    except BaseException:
        sock.close()
        raise


class Handler(urllib.request.HTTPSHandler):
    """For build_opener, beside ProxyHandler({})."""
    def __init__(self, address, context=None):
        super().__init__(context=context)
        self.address = address

    def https_open(self, req):
        address = self.address

        class Connection(http.client.HTTPSConnection):
            def connect(self):
                self.sock = self._context.wrap_socket(through(address, self.host, self.port, self.timeout), server_hostname=self.host)
        return self.do_open(Connection, req, context=self._context)
