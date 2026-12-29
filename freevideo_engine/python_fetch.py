"""One download with Python's own HTTPS, for a computer whose curl refuses every request (exit code 43) or that has none that starts.

The caller checks size and hash as for curl; this only brings the bytes, and goes on from those that are there.
"""
import http.client
import ssl
import time
from urllib.parse import urlsplit
import urllib.error
import urllib.request

BLOCK = 256 * 1024
IDLE_SECONDS = 30
TRIES, REFUSED = 4, 2       # in a row without a byte; the second where nothing ever answered


class Failed(Exception):
    """It could not be had this way. Everything else that is raised (a full disk, a download the person stopped) is no matter
    of the connection and reaches the caller."""


class Unsupported(Failed):
    """This route or answer is nothing this way can use; asking again changes nothing."""


class Slow(Exception):
    """The caller left this source for another one (raised by its `progress`); the bytes stay."""


class Busy(Failed):
    """The server answered and asked for patience."""


def _allowed(validate, url):
    try:
        if validate:
            validate(url)
    except ValueError as error:
        raise Unsupported('an address that is not allowed') from error


class _Redirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, validate=None):
        self.validate = validate

    def redirect_request(self, request, fp, code, msg, headers, newurl):
        if request.full_url.startswith('https://') and not newurl.startswith('https://'):
            raise Unsupported('redirected away from HTTPS')
        _allowed(self.validate, newurl)         # before anything is asked there
        made = super().redirect_request(request, fp, code, msg, headers, newurl)
        if made is not None:
            made.remove_header('Proxy-authorization')        # the proxy's own; it is put on again where there is one
        return made


def proxies(env, url):
    """The proxy this environment names for the address, as urllib takes it; {} for none."""
    parts = urlsplit(url)
    def named(*names):
        return next((env[each] for name in names for each in (name, name.upper()) if env.get(each)), '')
    if bypass := named('no_proxy'):
        if urllib.request.proxy_bypass_environment(parts.netloc, {'no': bypass}):
            return {}
    proxy = named(parts.scheme + '_proxy', 'all_proxy')
    if not proxy:
        return {}
    if '://' not in proxy:
        proxy = 'http://' + proxy
    if not proxy.lower().startswith(('http://', 'https://', 'socks5://', 'socks5h://')):
        raise Unsupported('this kind of proxy')
    return {parts.scheme: proxy}


def _connection(act, *arguments, **options):
    try:
        return act(*arguments, **options)
    except urllib.error.HTTPError as error:
        error.close()
        raise (Busy if error.code in (429, 500, 502, 503, 504) else Unsupported)('HTTP %d' % error.code) from None
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise Failed('%s: %s' % (type(error).__name__, error)) from error


def fetch(url, partial, *, size=None, env, check=None, progress=None, validate=None, wait=time.sleep):
    """Append the rest of `url` to the file `partial`. Raises Failed when it cannot be had; the bytes stay. `validate(address)`
    raises ValueError for one that must not be asked, the first and every one it leads to."""
    _allowed(validate, url)
    opener = _opener(env, url, validate)
    failures, first = 0, partial.stat().st_size if partial.exists() else 0
    while True:
        before = partial.stat().st_size if partial.exists() else 0
        if size is not None and before >= size:
            return
        try:
            _once(opener, url, partial, before, size, check, progress)
            return
        except Unsupported:
            raise
        except Failed as error:
            failures = 0 if partial.exists() and partial.stat().st_size > before else failures + 1
            if failures >= (TRIES if before > first or isinstance(error, Busy) else REFUSED):
                raise
        for _ in range(min(2 ** failures, 8)):
            if check:
                check()     # the person may have stopped it
            wait(1)


def _opener(env, url, validate=None):
    found, context = proxies(env, url), ssl.create_default_context()
    if found.get('https', '').lower().startswith('socks'):
        from .socks_proxy import Handler
        found, handler = {}, Handler(found['https'], context)
    else:
        handler = urllib.request.HTTPSHandler(context=context)
    return urllib.request.build_opener(urllib.request.ProxyHandler(found), _Redirects(validate), handler)


def begin(url, *, env, headers=(), timeout=5, limit=None, follow=True):
    """The open answer to one request, to look at its first bytes: at most `limit` are asked for. `headers` are not sent on to
    where it leads, as with curl."""
    request = urllib.request.Request(url, headers={'User-Agent': 'FreeVideo', 'Accept-Encoding': 'identity',
                                                   **({'Range': 'bytes=0-%d' % (limit - 1)} if limit else {})})
    for line in headers:
        name, _, value = line.partition(':')
        request.add_unredirected_header(name.strip(), value.strip())
    def no_other(address):
        raise ValueError('it leads somewhere else')
    return _connection(_opener(env, url, None if follow else no_other).open, request, timeout=timeout)


def _once(opener, url, partial, before, size, check, progress):
    request = urllib.request.Request(url, headers={'User-Agent': 'FreeVideo', 'Accept-Encoding': 'identity',
                                                   **({'Range': 'bytes=%d-' % before} if before else {})})
    with _connection(opener.open, request, timeout=IDLE_SECONDS) as answer:
        if before and (answer.status != 206 or not (answer.headers.get('Content-Range') or '').startswith('bytes %d-' % before)):
            raise Unsupported('the server does not continue a download')
        length = answer.headers.get('Content-Length')
        rest = int(length) if (length or '').isdigit() else None
        total = (answer.headers.get('Content-Range') or '').rpartition('/')[2] if before else ''
        known = total == str(size) or rest is not None and before + rest == size       # a part of it may be all that comes at once
        if size is not None and not known and (rest is not None or total.isdigit()):
            raise Unsupported('another file than the one asked for')        # a page to sign in on, most often
        whole = size if size is not None else before + rest if rest is not None else None
        done, started = before, time.monotonic()
        with partial.open('ab') as out:
            while data := _connection(answer.read1, BLOCK):     # what has come: read() would lose a part of a block when the line breaks
                if check:
                    check()
                done += len(data)
                if whole is not None and done > whole:
                    raise Unsupported('more bytes than the file has')
                out.write(data)
                if progress:
                    progress(done, whole or 0, (done - before) / max(.001, time.monotonic() - started))
    if whole is not None and done < whole:
        if size is not None and not known:      # it never said how much it has, so this may be another file: the next source must not go on from it
            with partial.open('rb+') as out:
                out.truncate(before)
        raise Failed('the connection ended early')
