"""The page's own files, compressed once and kept until they change (app_serve.py sends them).

* a file whose name carries a hash of its content is kept by the browser for good (IMMUTABLE);
* text files (JS, CSS, JSON, SVG, HTML, maps) go out gzip-compressed to browsers that accept it; the compressed copy
  stays in memory until the file changes;
* the ETag is taken from the file's content, so a file an update changed is always sent again, even when the update
  kept its time and size.
"""
import collections
import gzip
import hashlib
import os
import threading

IMMUTABLE = 'public, max-age=31536000, immutable'
TEXT = frozenset(('.js', '.mjs', '.css', '.json', '.svg', '.html', '.htm', '.txt', '.map', '.xml', '.wasm'))
SMALLEST = 1024            # below this gzip saves less than one round trip costs
LEVEL = 6
CACHE_BYTES = 64 << 20     # compressed copies kept; the whole interface is about 8 MB compressed


# Fixed, so a Windows registry that maps .js to text/plain cannot break module loading.
TYPES = {'.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.json': 'application/json',
         '.map': 'application/json', '.svg': 'image/svg+xml', '.html': 'text/html', '.htm': 'text/html',
         '.txt': 'text/plain', '.xml': 'application/xml', '.wasm': 'application/wasm'}


def accepts_gzip(request):
    for part in request.headers.get('Accept-Encoding', '').lower().split(','):
        name, _, quality = part.strip().partition(';')
        if name.strip() in ('gzip', '*'):
            quality = quality.strip()
            if quality.startswith('q='):
                try:
                    return float(quality[2:]) > 0
                except ValueError:
                    return False
            return True
    return False


def matches(request, etag):
    """Whether If-None-Match names this ETag (weak comparison, as for a GET)."""
    try:
        tags = request.if_none_match
    except Exception:
        return False
    if not tags:
        return False
    value = etag.strip('"')
    return any(tag.value in ('*', value) for tag in tags)


class Copies:
    """Compressed (or, when gzip does not help, plain) copies of page files, by path, until the file changes."""

    def __init__(self, limit=CACHE_BYTES):
        self.limit = limit
        self.size = 0
        self.rows = collections.OrderedDict()
        self.lock = threading.Lock()

    def get(self, path, part=None, read=None):
        """(etag, last_modified, body, gzipped) for the file as it is now; None when it cannot be read. `part`, `read`: one thing
        the file holds, and what gives its bytes."""
        try:
            info = os.stat(path)
        except OSError:
            return None
        key = (info.st_mtime_ns, info.st_size)
        with self.lock:
            row = self.rows.get((path, part))
            if row is not None and row[0] == key:
                self.rows.move_to_end((path, part))
                return row[1]
        try:
            if read is None:
                with open(path, 'rb') as source:
                    data = source.read()
            else:
                data = read()
        except OSError:
            return None
        digest = hashlib.sha1(data).hexdigest()[:20]
        packed = gzip.compress(data, compresslevel=LEVEL, mtime=0) if len(data) >= SMALLEST else data
        if len(packed) < len(data) * 0.9:
            value = ('"%s-gz"' % digest, info.st_mtime, packed, True)
        else:
            value = ('"%s"' % digest, info.st_mtime, data, False)
        with self.lock:
            old = self.rows.pop((path, part), None)
            if old is not None:
                self.size -= len(old[1][2])
            self.rows[path, part] = (key, value)
            self.size += len(value[2])
            while self.size > self.limit and len(self.rows) > 1:
                _, dropped = self.rows.popitem(last=False)
                self.size -= len(dropped[1][2])
        return value
