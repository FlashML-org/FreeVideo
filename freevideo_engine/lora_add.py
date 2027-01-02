"""Adding a LoRA from a link or from a file on the user's computer (Settings · LoRA).

Both ways end the same: the bytes go to a staging folder inside the LoRA folder under a name no list shows, the header
is checked with the same check the create panel uses (lora_check), and only a file that can be used is moved into the
LoRA folder, under its own name and never over a file that is already there. A file that fails the check, a transfer
that is stopped and one that breaks leave nothing behind.

A link must be https and name a .safetensors file. The address it points to must be a public one: the host name is
resolved here, every address it gives is checked, the connection goes to an address that was checked (so the name
cannot be answered differently a moment later) and every redirect goes through the same checks again, so a public name
cannot send the download to this machine or to the user's network. When the user has a proxy the proxy makes the
connection (the checks above are then made on the answers of this computer's own resolver).
"""
import contextvars
import errno
import http.client
import ipaddress
import json
import logging
import os
import re
import select
import socket
import ssl
import struct
import threading
import time
import uuid
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import quote, unquote, urljoin, urlsplit

from . import canvas_origin
from .keep_awake import awake_for
from .known_reasons import exception_name

CHUNK = 1 << 20
RESERVE = 64 * 2**20          # free space kept beyond the file itself
REDIRECTS = 5
TIMEOUT = 30                   # seconds without an answer from the server
URL_LENGTH = 4096
STAGING = '.freevideo-adding'
SUFFIX = '.safetensors'
PUBLISH = threading.Lock()
STALE = 3600                   # a staging file nobody has written to for this long belongs to a program that was closed
NAME_BYTES = 255 - len('-999')  # a file system's longest name, with room for the -2 … -999 that keeps a name taken
DEVICES = ('CON', 'PRN', 'AUX', 'NUL', *('COM%d' % n for n in range(1, 10)), *('LPT%d' % n for n in range(1, 10)))
FAKE_IP = ipaddress.ip_network('198.18.0.0/15')   # what a TUN proxy (fake-ip mode) answers for every name


class AddError(Exception):
    """`reason` is a short code the page words for the user; `verdict` is lora_check's answer for a file that cannot be used."""

    def __init__(self, reason, verdict=None):
        super().__init__(reason)
        self.reason = reason
        self.verdict = verdict


# ─── what is accepted ────────────────────────────────────────────────────────────────────────────────────────────

def clean_name(raw):
    """A file name made from what a link or an upload called it: the last part only, a .safetensors name, no characters a
    file system refuses. AddError('not_safetensors') for any other kind of file, ('bad_name') for no usable name."""
    name = PureWindowsPath(str(raw or '')).name.strip().rstrip('. ')
    if not name:
        raise AddError('bad_name')
    if not name.lower().endswith(SUFFIX):
        raise AddError('not_safetensors')
    if len(name.encode('utf-8', 'surrogatepass')) > NAME_BYTES or len(name) == len(SUFFIX) or re.search(r'[\x00-\x1f<>:"/\\|?*]', name):
        raise AddError('bad_name')
    if name.split('.')[0].rstrip(' ').upper() in DEVICES:      # a device on Windows, whatever follows the dot
        raise AddError('bad_name')
    return name


def check_url(url):
    """The parts of a link that may be downloaded: https, a host, no sign-in in the address."""
    if not isinstance(url, str) or not url.strip():
        raise AddError('bad_url')
    url = url.strip()
    if len(url) > URL_LENGTH or re.search(r'[\x00-\x20\x7f]', url):
        raise AddError('bad_url')
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise AddError('bad_url') from None
    if parts.scheme.lower() != 'https':
        raise AddError('not_https')
    if not parts.hostname or parts.username is not None or parts.password is not None:
        raise AddError('bad_url')
    return parts, port or 443


def public_address(address):
    """Whether an address belongs to the public internet (not this machine, a private or link-local network, a shared
    carrier range, multicast or an unspecified address). An IPv4 address inside an IPv6 one counts as the IPv4 one; any
    other IPv6 address must be in the global unicast block (2000::/3) and not in a block set aside since."""
    try:
        value = ipaddress.ip_address(address.split('%')[0])
    except ValueError:
        return False
    if isinstance(value, ipaddress.IPv6Address):
        if value in NAT64:
            return public_address(str(ipaddress.IPv4Address(int(value) & 0xFFFFFFFF)))
        inner = value.ipv4_mapped or value.sixtofour or (value.teredo[1] if value.teredo else None)
        if inner is not None:
            value = inner
        elif value not in GLOBAL_V6 or value in NEWER_V6:
            return False
    return value.is_global and not value.is_multicast


NAT64 = ipaddress.ip_network('64:ff9b::/96')
GLOBAL_V6 = ipaddress.ip_network('2000::/3')
NEWER_V6 = ipaddress.ip_network('3fff::/20')     # documentation; is_global's answer for it depends on the Python version


def fake_ip(address):
    """An address in 198.18.0.0/15: a TUN proxy (Clash, Surge) answers every name with one of these and sends the connection
    on itself. Taken as what it is: the certificate is still checked for the name, so whoever answers must hold it."""
    try:
        value = ipaddress.ip_address(address)
    except ValueError:
        return False
    return value in FAKE_IP


def resolve(host, port):
    """Every address the name gives, all of them public, else AddError('private_address'). A name that does not
    resolve is AddError('unreachable')."""
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError):
        raise AddError('unreachable') from None
    addresses = []
    for family, _, _, _, sockaddr in found:
        if not public_address(sockaddr[0]) and not fake_ip(sockaddr[0]):
            raise AddError('private_address')
        if sockaddr[0] not in addresses:
            addresses.append(sockaddr[0])
    if not addresses:
        raise AddError('unreachable')
    return addresses


def proxy_for(host):
    """The proxy for https the user has set (environment, or the system's on Windows and macOS), None when there is none
    or when it is not used for this host."""
    from urllib import request as urllib_request
    from . import proxy
    env = proxy.inherited()
    wanted = env.get('https_proxy') or env.get('all_proxy')
    if not wanted:
        return None
    try:
        bypass = urllib_request.proxy_bypass_environment(host, {'no': env.get('no_proxy', '')})
    except Exception:
        bypass = False
    if bypass:
        return None
    parts = urlsplit(wanted if '://' in wanted else 'http://' + wanted)
    if parts.scheme not in ('http', 'https', 'socks5', 'socks5h') or not parts.hostname:
        return None
    return parts


def _connect(addresses, port, stop=None, timeout=None):
    """A connected socket to the first address that answers. Waits in short turns so the stop key is seen within a fraction
    of a second, not after the time-out of an address that does not answer."""
    timeout = TIMEOUT if timeout is None else timeout
    last = None
    for address in addresses:
        family = socket.AF_INET6 if ':' in address else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            sock.setblocking(False)
            code = sock.connect_ex((address, port))
            if code not in (0, errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY, getattr(errno, 'WSAEWOULDBLOCK', 10035)):
                raise OSError(code, os.strerror(code))
            ends = time.monotonic() + timeout
            while code != 0:
                if stop is not None and stop.is_set():
                    raise InterruptedError('cancelled')
                left = ends - time.monotonic()
                if left <= 0:
                    raise TimeoutError('timed out')
                _, ready, failed = select.select([], [sock], [sock], min(.2, left))
                if ready or failed:
                    code = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                    if code:
                        raise OSError(code, os.strerror(code))
                    break
            sock.settimeout(timeout)
            return sock
        except InterruptedError:
            sock.close()
            raise
        except OSError as error:
            sock.close()
            last = error
    raise last or OSError('no address')


class _Tracked(http.client.HTTPSConnection):
    """Keeps the socket after http.client lets go of it (it does so when the answer says the connection will close, while the
    body is still to be read), so the stop key can still end the read."""
    live = None

    def close(self):
        self.live = self.sock or self.live
        super().close()


class _Pinned(_Tracked):
    """An https connection that goes to an address that was checked, and still names the host for the certificate."""

    def __init__(self, host, port, addresses, context, timeout, stop=None):
        super().__init__(host, port, timeout=timeout, context=context)
        self._addresses, self._stop = addresses, stop

    def connect(self):
        sock = _connect(self._addresses, self.port, self._stop, self.timeout)
        # The handshake is made after the socket is the connection's own, so the stop key can end it.
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host, do_handshake_on_connect=False)
        self.sock.do_handshake()


class _Socks(_Tracked):
    """An https connection through a SOCKS5 proxy, which looks the host's name up as an HTTP one does."""

    def __init__(self, host, port, proxy, context, timeout, connect):
        super().__init__(host, port, timeout=timeout, context=context)
        self._proxy, self._reach = proxy, connect

    def connect(self):
        from .socks_proxy import through

        def reach(address, timeout):
            self.sock = self._reach(address, timeout)       # so the stop key can end what the proxy is asked, too
            return self.sock
        try:
            sock = through(self._proxy, self.host, self.port, self.timeout, reach)
        except BaseException:
            self.sock = None
            raise
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host, do_handshake_on_connect=False)
        self.sock.do_handshake()


def connection(parts, port, addresses, stop=None):
    """The connection for one hop; a seam the tests replace."""
    context = ssl.create_default_context()
    host = _ascii_host(parts.hostname)
    proxy = proxy_for(parts.hostname)
    def reach(address, timeout, source=None):
        return _connect([info[4][0] for info in socket.getaddrinfo(address[0], address[1], type=socket.SOCK_STREAM)], address[1], stop, timeout)
    if proxy is not None and proxy.scheme.startswith('socks'):
        return _Socks(host, port, proxy.geturl(), context, TIMEOUT, reach)
    if proxy is not None:
        link = _Tracked(proxy.hostname, proxy.port or (443 if proxy.scheme == 'https' else 80), timeout=TIMEOUT, context=context)
        link._create_connection = reach
        link.set_tunnel(host, port)
        return link
    return _Pinned(host, port, addresses, context, TIMEOUT, stop)


def _ascii_host(host):
    try:
        return host.encode('idna').decode('ascii')
    except UnicodeError:
        raise AddError('bad_url') from None


def abort(link):
    """Ends whatever the connection is waiting for now (the connection, the answer, a chunk), from another thread."""
    for sock in (getattr(link, 'sock', None), getattr(link, 'live', None)):
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except (OSError, ValueError):
                pass
    try:
        link.close()
    except Exception:
        pass


# ─── a link ──────────────────────────────────────────────────────────────────────────────────────────────────────

def _disposition_name(value):
    if not value:
        return None
    star = re.search(r"filename\*\s*=\s*[^']*'[^']*'([^;]+)", value, re.I)
    if star:
        return unquote(star[1].strip().strip('"'))
    plain = re.search(r'filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;]+)', value, re.I)
    return (plain[1] or plain[2]).strip() if plain else None


def _path_name(url):
    return PurePosixPath(unquote(urlsplit(url).path)).name


def _free(folder, needed):
    from . import disk_space
    try:
        return disk_space.free_bytes(folder) >= needed
    except OSError:
        return True


def _target(parts):
    """The request line's address: letters outside ASCII (in the path, the query) percent-encoded as UTF-8; what is
    already encoded stays as it is."""
    keep = "/%:@!$&'()*+,;=~-._"
    path = quote(parts.path or '/', safe=keep)
    return path + ('?' + quote(parts.query, safe=keep + '?') if parts.query else '')


def _location(value):
    """A Location header as the address it spells: http.client reads header bytes as Latin-1, and a server that sends the
    address in UTF-8 gets it back that way."""
    try:
        return value.encode('latin-1').decode('utf-8')
    except (UnicodeError, ValueError):
        return value


def _open(url, opener=None, resolver=None, check=None, track=None, *, headers=None, ok=(200,)):
    """The answer of the server for a link, following redirects one at a time and checking each hop. Returns
    (response, connection, final url). `check` raises InterruptedError when stop was pressed (before and after each hop);
    `track` is told each connection so the stop key can end it. `headers(host)`: what else to send to that hop's host, asked
    again at every hop, so that what is meant for one host never reaches another. `ok`: the answers that are taken."""
    opener, resolver = opener or connection, resolver or resolve
    check = check or (lambda: None)
    for _ in range(REDIRECTS + 1):
        check()
        parts, port = check_url(url)
        addresses = resolver(parts.hostname, port)
        check()
        link = opener(parts, port, addresses)
        if track is not None:
            track(link)
        try:
            more = headers(parts.hostname.lower()) if headers else {}
            link.request('GET', _target(parts), headers={'User-Agent': 'FreeVideo', 'Accept': '*/*', 'Accept-Encoding': 'identity', **more})
            response = link.getresponse()
        except (OSError, http.client.HTTPException) as error:
            link.close()
            check()
            raise AddError('certificate' if isinstance(error, ssl.SSLCertVerificationError) else 'connection') from None
        try:
            check()
        except InterruptedError:
            response.close()
            link.close()
            raise
        if response.status in (301, 302, 303, 307, 308):
            where = response.getheader('Location')
            response.close()
            link.close()
            if not where:
                raise AddError('connection')
            url = urljoin(url, _location(where))
            continue
        if response.status not in ok:
            status = response.status
            response.close()
            link.close()
            stopped = AddError('sign_in' if status in (401, 403) else 'not_found' if status in (404, 410) else 'server')
            stopped.busy = status >= 500 or status in (408, 425, 429)
            raise stopped
        return response, link, url
    raise AddError('redirects')


def download(url, folder, progress, check, *, opener=None, resolver=None, on_name=None, track=None):
    """Fetch a link to a staging file in `folder`; returns (staging file, the name to give it). Nothing is left behind
    when it fails or is stopped."""
    response, link, final = _open(url, opener, resolver, check, track)
    staging = None
    try:
        name = None
        for candidate in (_disposition_name(response.getheader('Content-Disposition')), _path_name(url), _path_name(final)):
            if candidate and candidate.lower().endswith(SUFFIX):
                name = clean_name(candidate)
                break
        if name is None:
            raise AddError('not_safetensors')
        if on_name:
            on_name(name)
        try:
            total = int(response.getheader('Content-Length') or 0)
        except ValueError:
            total = 0
        folder = Path(folder)
        if total and not _free(folder, total + RESERVE):
            raise AddError('disk_space')
        staging = _stage(folder)
        done = 0
        progress(dict(done=0, total=total))
        read = getattr(response, 'read1', None) or response.read      # what has arrived, not a whole chunk
        from .download_limits import Pace, Share
        share = Share(None, name)
        pace = Pace(share)
        try:
            with _local(staging) as output:
                while True:
                    check()
                    chunk = read(CHUNK)
                    if not chunk:
                        break
                    # The space is looked at while writing, for a transfer with no length and for one that lied.
                    if not _free(folder, RESERVE):
                        raise AddError('disk_space')
                    output.write(chunk)
                    done += len(chunk)
                    progress(dict(done=done, total=total))
                    pace.take(len(chunk), check)
        except InterruptedError:
            raise
        except (OSError, http.client.HTTPException) as error:
            check()            # the stop key ended the connection: that is a stop, not a break
            raise _failure(error) from error
        finally:
            share.leave()
        check()                # an end made by the stop key looks like the end of the data
        if total and done != total or not done:
            raise AddError('incomplete')
        return staging, name
    except BaseException:
        _drop(staging)
        raise
    finally:
        response.close()
        link.close()


def _failure(error, other='connection'):
    """`other`: what an error is that says nothing more. A site's connection fails with an OSError as well, so only the place
    that caught it knows: 'not_writable' for a file on this computer."""
    from .disk_space import ran_out
    from .failure_details import disk_code
    if isinstance(error, OSError) and ran_out(error):
        return AddError('disk_space')
    if getattr(error, 'winerror', None) in (225, 226):       # Windows: the file was taken, or is kept closed, as one with a virus
        return AddError('taken')
    if isinstance(error, PermissionError) or getattr(error, 'errno', None) in (errno.EACCES, errno.EROFS):
        return AddError('not_writable')
    if getattr(error, 'errno', None) == errno.ENAMETOOLONG:
        return AddError('bad_name')
    return AddError('not_writable' if other == 'connection' and isinstance(error, OSError) and disk_code(error) else other)


# ─── the staging file, the check and the move ────────────────────────────────────────────────────────────────────

class _local:
    """A file of ours, open for writing (`mode`). What the system refuses to it is said as the file's failure: beside it bytes
    are read from a connection, whose errors look the same."""

    def __init__(self, path, mode='xb'):
        self.path, self.mode = path, mode

    def __enter__(self):
        self.file = self._do(self.path.open, self.mode)
        return self

    def write(self, data):
        return self._do(self.file.write, data)

    def __exit__(self, kind, error, trace):
        if kind is None:
            self._do(self.file.close)       # the last bytes go to the disk here
            return
        try:
            self.file.close()
        except OSError:
            pass                            # what ended the transfer is the reason, not this

    @staticmethod
    def _do(call, *args):
        try:
            return call(*args)
        except OSError as error:
            raise _failure(error, 'not_writable') from error


def _stage(folder, other='not_writable'):
    from .long_paths import io_path
    place = io_path(Path(folder) / STAGING)
    try:
        place.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise _failure(error, other) from error
    _sweep(place)
    # The time stands in the name: a second name of a file somebody has (accel_file) is as old as that file.
    return place / ('%x-%s.partial' % (int(time.time()), uuid.uuid4().hex))


def sweep(folder):
    """What a closed program left in the staging folder goes without another add. Nothing is made where there is no such folder."""
    from .long_paths import io_path
    place = io_path(Path(folder) / STAGING)
    if not _sweep(place):
        return                          # one that is empty may have been made for a file just now
    try:
        place.rmdir()                   # only when it is empty
    except OSError:
        pass


def _begun(staging):
    """The time in the name of a staging file, 0 for one without."""
    try:
        return int(staging.name.split('-')[0], 16)
    except ValueError:
        return 0


def _sweep(place):
    """Removes what a closed program left in the staging folder. By age (a writer touches its file at least every time-out),
    not by process number: another instance, or this one, may be writing a file there right now. How many went."""
    cutoff, gone = time.time() - STALE, 0
    try:
        for old in place.glob('*.partial'):
            try:
                if max(old.stat().st_mtime, _begun(old)) < cutoff:
                    old.unlink()
                    gone += 1
            except OSError:
                pass
    except OSError:
        pass
    return gone


def _drop(staging):
    if staging is None:
        return
    try:
        staging.unlink(missing_ok=True)
        staging.parent.rmdir()          # only when it is empty: another add may be using it
    except OSError:
        pass


def _whole(staging):
    """Whether the file is as long as its own header says (8 bytes, the header, and the data up to the last tensor's end): a
    transfer cut off after the header still has a header the check reads."""
    from .long_paths import io_path
    try:
        with io_path(staging).open('rb') as file:
            (length,) = struct.unpack('<Q', file.read(8))
            if length > 100 * 2**20:
                return False
            header = json.loads(file.read(length))
        size = io_path(staging).stat().st_size
        end = max([int(row['data_offsets'][1]) for key, row in header.items() if key != '__metadata__'] or [0])
    except (OSError, ValueError, KeyError, IndexError, OverflowError, TypeError, struct.error):
        return False
    return size == 8 + length + end


def for_pictures_too(path):
    """The check of a file that may be meant for videos or for pictures: usable when either can use it. What is refused by both
    keeps the video check's reason. Before the engine is there only the layers' names say which model a file is for."""
    from .image_gen.loras import check_file
    from .lora_check import check_installed_file
    found = check_installed_file(path)
    if found['usable']:
        return found
    picture = check_file(path)
    return picture if picture['usable'] and (picture.get('model') or found.get('family') == 'moss') else found


def finish(staging, name, folder, *, checker=None):
    """Check the staged file; move it into the LoRA folder if it can be used. Returns the name it got (the host lists it
    by that name). A file already called that is never replaced: the new one gets -2, -3 … after its name."""
    from .file_ops import publish
    from .long_paths import io_path
    if checker is None:
        from .lora_check import check_installed_file as checker
    try:
        verdict = checker(staging)
    except (OSError, ValueError):
        raise AddError('unusable', {'usable': False, 'reason': 'unreadable'}) from None
    if not verdict.get('usable'):
        raise AddError('unusable', verdict)
    if not _whole(staging):
        raise AddError('incomplete')
    folder = Path(folder)
    stem = name[:-len(SUFFIX)]
    with PUBLISH:
        for number in range(1, 1000):
            given = name if number == 1 else '%s-%d%s' % (stem, number, SUFFIX)
            try:
                publish(staging, folder / given)
                return given
            except FileExistsError:
                continue
            except OSError as error:
                raise _failure(error, 'not_writable') from error
    raise AddError('bad_name')


class Adder:
    """One link at a time; the page polls `state()`."""

    def __init__(self, folder, *, opener=None, resolver=None, checker=None):
        self.folder, self.opener, self.resolver, self.checker = folder, opener, resolver, checker
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread = None
        self.what = None             # what is being added: a link, or a file of a repository
        self.link = None             # the connection being waited on, for the stop key to end
        self.value = dict(state='idle')

    def state(self):
        with self.lock:
            return dict(self.value)

    def _set(self, **kwargs):
        with self.lock:
            self.value.update(kwargs)

    def start(self, url, checker=None):
        """Raises AddError for a link that is not acceptable, and `busy` while another one is being added; the same link
        asked for again is answered with how far it is."""
        check_url(url)
        url = url.strip()

        def bring(say, check, track):
            return download(url, self.folder(), lambda value: say(**value), check, opener=self.opener or (lambda parts, port, addresses: connection(parts, port, addresses, self.stop)),
                            resolver=self.resolver, on_name=lambda found: say(name=found), track=track)
        return self.begin(url, bring, checker)

    def begin(self, what, bring, checker=None):
        """`bring(say, check, track)` -> (the staged file, the name to give it), or (None, the name of one that is in the folder
        already). `what` tells one file asked for from another."""
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                if self.what != what:
                    raise AddError('busy')
                return dict(self.value)
            self.stop, self.what = threading.Event(), what
            self.value = dict(state='running', done=0, total=0, name=None, started=time.time())
            # In this context: whether another device asked for it goes with it (canvas_origin.named).
            self.thread = threading.Thread(target=contextvars.copy_context().run, args=(awake_for('download', self._run), bring, self.stop, checker or self.checker), name='freevideo-lora-add', daemon=True)
            self.thread.start()
            return dict(self.value)

    def cancel(self):
        self.stop.set()
        link = self.link
        if link is not None:
            abort(link)
        return self.state()

    def _track(self, link):
        self.link = link
        if self.stop.is_set():       # pressed between the check and the connection being made
            abort(link)

    def _run(self, bring, stop, checker):
        def check():
            if stop.is_set():
                raise InterruptedError('cancelled')
        try:
            staging, given = bring(self._set, check, self._track)
            try:
                self._set(state='checking')
                check()
                if staging is not None:
                    given = finish(staging, given, self.folder(), checker=checker)
            except BaseException:
                _drop(staging)
                raise
            _drop(staging)
            canvas_origin.named(given)
            self._set(state='done', file=given)
        except InterruptedError:
            self._set(state='cancelled')
        except AddError as error:
            self._set(state='failed', reason=error.reason, verdict=error.verdict)
            if error.__cause__ is not None:     # the page has the reason; the log keeps what the system said
                logging.getLogger(__name__).warning('[FreeVideo] Adding a LoRA stopped (%s): %s', error.reason, exception_name(error))
        except Exception as error:  # noqa: BLE001 - every end of the download is its state's
            logging.getLogger(__name__).warning('[FreeVideo] Adding a LoRA stopped', exc_info=error)
            self._set(state='failed', reason='failed', exception=exception_name(error))


# ─── a file from the user's computer ─────────────────────────────────────────────────────────────────────────────

async def receive(reader, folder, *, checker=None):
    """Read one uploaded multipart file into the LoRA folder (see finish). Returns {'file': the name it got}."""
    import asyncio
    part = await reader.next()
    if part is None or part.name != 'file' or not part.filename:
        raise AddError('bad_name')
    name = clean_name(part.filename)
    folder = Path(folder)
    staging = _stage(folder)
    try:
        size = 0
        try:
            with _local(staging) as output:
                while True:
                    chunk = await part.read_chunk(size=CHUNK)
                    if not chunk:
                        break
                    if not _free(folder, RESERVE):
                        raise AddError('disk_space')
                    size += len(chunk)
                    output.write(chunk)
        except OSError as error:
            raise _failure(error) from error
        if size == 0:
            raise AddError('empty')
        if await reader.next() is not None:
            raise AddError('multiple')
        return {'file': await asyncio.to_thread(finish, staging, name, folder, checker=checker)}
    finally:
        _drop(staging)


def add_routes(routes, adder, folder):
    """The three routes on an aiohttp route table; `folder()` is the LoRA folder (read off the event loop). A page says
    `pictures` where a LoRA of a picture model has a use too; the video page does not."""
    import asyncio
    from aiohttp import web

    def reply(value, status=200):
        return web.json_response(value, status=status, headers={'Cache-Control': 'no-store'})

    def trusted(request):
        # A page of another site cannot add the custom header without the browser's pre-check.
        return request.headers.get('X-FreeVideo-Library') == '1'

    @routes.get('/freevideo/lora/add')
    async def lora_add_state(request):
        return reply(adder.state())

    @routes.post('/freevideo/lora/add')
    async def lora_add(request):
        if not trusted(request):
            raise web.HTTPForbidden(text='Add LoRA files from the FreeVideo page')
        try:
            body = await request.json()
            if not isinstance(body, dict) or body.get('action') not in ('url', 'cancel'):
                raise AddError('failed')
            if body['action'] == 'cancel':
                return reply(adder.cancel())
            with canvas_origin.asked_by(request):
                return reply(adder.start(body.get('url'), for_pictures_too if body.get('pictures') is True else None))
        except AddError as error:
            return reply({'state': 'failed', 'reason': error.reason}, 409 if error.reason == 'busy' else 400)
        except (ValueError, TypeError):
            return reply({'state': 'failed', 'reason': 'failed'}, 400)

    @routes.post('/freevideo/lora/upload')
    async def lora_upload(request):
        if not trusted(request):
            raise web.HTTPForbidden(text='Add LoRA files from the FreeVideo page')
        try:
            where = await asyncio.to_thread(folder)
            value = await receive(await request.multipart(), where,
                                  checker=for_pictures_too if request.query.get('pictures') == '1' else adder.checker)
            with canvas_origin.asked_by(request):
                await asyncio.to_thread(canvas_origin.named, value['file'])
            return reply(value)
        except AddError as error:
            return reply({'reason': error.reason, 'verdict': error.verdict}, 400)
        except (OSError, ValueError):
            return reply({'reason': 'failed'}, 400)


def register():
    """GET /freevideo/lora/add: the state of the link being added; POST {action: url, url, pictures} or
    {action: cancel}; POST /freevideo/lora/upload[?pictures=1]: one .safetensors file as multipart."""
    from . import host
    from .comfy_library import lora_folder
    folders = host.folders()
    server = host.server()
    if server is None or getattr(server, '_freevideo_lora_add', None) is not None:
        return
    folder = lambda: lora_folder(folders)
    adder = server._freevideo_lora_add = Adder(folder)
    add_routes(server.routes, adder, folder)
