"""The 0.7.0 page at /app/, served from the built app (app/dist) by the aiohttp server FreeVideo runs in.

What each address answers:

* ``/app/`` and every other path that names no file (``/app/create``, ``/app/canvas/<id>``): the page. The build keeps it
  as ``index.html.json`` (``{"html": ...}``), because an update carries only the file kinds the installed version knows
  and HTML is not one of them; a development build's plain ``index.html`` is read too. The page,
  which the browser checks again on every visit (the service worker goes to the network first), so the first visit
  after an update reads the new file names.
* ``/app/assets/<name>``: the build's files, named after their content, kept by the browser for a year. One that the
  package carries in another folder already is answered from there (build.json, ``elsewhere``).
* ``/app/locales/<tag>.json``: one language's text as ``web/locales`` has it. ``/app/tutorial/<file>``: the tutorial's
  pictures and clips from ``web/tutorial`` (ETag, Range). ``/app/tour/<file>``: the feature cards' clips and posters
  from ``web/assets/tour``, only those the source package carries (``freevideo_source_bootstrap.TOUR_FILES``; ETag,
  Range), and ``/app/tour/entry-showcase.webp``, the edit view's showcase picture beside that folder. ``/app/fonts/<file>``: the fonts FreeVideo already ships in ``web/fonts`` (.woff2, .otf), so the page carries
  no second copy of them.
* ``/app/coverage/editor_text_coverage.js``: the edit view's glyph coverage table (``web/editor_text_coverage.js``, about
  450 KB), loaded when the edit view first shows instead of being built into it; here on either host, whether or not
  ComfyUI's /extensions/FreeVideo/ is there.
* The page's own addresses are relative, so under a deeper route its files arrive as ``/app/<route>/assets/<name>``
  (and ``.../locales/...``, ``.../tutorial/...``, ``.../tour/...``, ``.../coverage/...``); those answer the same files.
* A path that names a file which is not there answers 404, never the page: a script or a language file read as HTML
  fails without saying why.

Content types come from a fixed table, never from the system's (a Windows registry that maps .js to text/plain stops
every module from loading). Text files go out compressed with an ETag taken from their content.

The build (``freevideo_engine/app_dist``, or ``app/dist`` in a development tree that still builds there) is checked when
the routes are added and again whenever its page or a build record changes: the page must be there, build.json (the
record `npm run build` writes: the build's id and the sha256 of every built file, no source names) must be whole, every
file it names must be there as built, and the page may name only those. In a development tree (app/src beside the
build) app/build.json must name the same build and list the sources as they are. When the check fails, ``/app/`` says
that the page's files are damaged and how to repair them, one warning names why, and ``current()`` gives the reason to
the diagnostic report (support_report) as fixed words.
"""
from __future__ import annotations

import asyncio
import functools
import gzip
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import threading
import time

from . import i18n, web_cache

SOURCE = Path(__file__).resolve().parent.parent
IMMUTABLE = web_cache.IMMUTABLE
REVALIDATE = 'no-cache'
NEVER = 'no-store'
# What /app/ says when its files cannot be shown, (title, what to do), in the interface language FreeVideo saved.
DAMAGED = {
    'en': ('FreeVideo’s page could not be opened',
           'Some of its files are missing or damaged. In the FreeVideo launcher, open Settings and choose Repair FreeVideo. '
           'Your works and settings are not affected.'),
    'zh-Hans': ('FreeVideo 的页面无法打开',
                '有文件缺失或损坏。请在 FreeVideo 启动器的“设置”中选择“修复 FreeVideo”。作品和设置不受影响。'),
    'zh-Hant': ('FreeVideo 的頁面無法開啟',
                '有檔案遺失或損壞。請在 FreeVideo 啟動器的「設定」中選擇「修復 FreeVideo」。作品和設定不受影響。'),
}
PAGE_PATH = '/app/{tail:.*}'
PATHS = ('/app', PAGE_PATH)
# Files of the build that are for this server, not the browser.
UNSERVED = frozenset(('build.json', 'index.html.json'))
# The page as the build keeps it, in the order looked for.
PAGE_FILES = ('index.html.json', 'index.html')
# Types by whole name, before the extension table: the installed app's manifest is a .json file.
NAMED_TYPES = {'manifest.json': 'application/manifest+json'}
# Other sites are told nothing of where a link was pressed. This service is: with 'no-referrer' a browser also names no origin
# ("Origin: null") on a form the page posts, such as the ZIP of several creations, and this service refuses that as another site's.
PAGE_HEADERS = {'Content-Security-Policy': "frame-ancestors 'none'", 'X-Frame-Options': 'DENY', 'Referrer-Policy': 'same-origin'}


def page_headers(request):
    """PAGE_HEADERS for the page itself: while plugins' frames are on (plugin_frames), it may frame only those and what saves several works."""
    from .plugin_frames import page_frame_source
    extra = page_frame_source(request)
    if not extra:
        return PAGE_HEADERS
    return dict(PAGE_HEADERS, **{'Content-Security-Policy': PAGE_HEADERS['Content-Security-Policy'] + extra})
LOCALE = re.compile(r'^[A-Za-z0-9-]{1,32}$')
TUTORIAL = re.compile(r'^[a-z0-9][a-z0-9_-]{0,127}\.(webp|mp4)$')
FONT = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,127}\.(woff2|otf)$')
# A path names a file when its last part ends in an extension with a letter in it; /app/versions/0.6.18 is a route.
FILE = re.compile(r'\.(?=[A-Za-z0-9]{1,12}$)[0-9]*[A-Za-z][A-Za-z0-9]*$')
# The route in front of one of the page's folders, when the page asked from a deeper address.
ROUTE = re.compile(r'^(?:[^/]+/)+(?=(?:assets|locales|tutorial|tour|fonts|coverage)/[^/]+$)')
NAMED = re.compile(r'''(?:src|href)=["'](?:\./)?(assets/[^"'?#]+)["']''')
DIGEST = re.compile(r'^[0-9a-f]{64}$')
# What a diagnostic report may carry as the file concerned: a relative name of the build, or an error's class name.
REPORTED_FILE = re.compile(r'^[A-Za-z0-9_.\-/]{1,200}$')
# ... and only one of these: a file of the build, a source the record names (app/src, app's own configs, web/), or an
# error's class name; a record naming anything else, such as a folder of this computer, is reported without it.
REPORTED_KIND = re.compile(r'^(?:(?:assets|app/src|web)/.+|app/[^/]+|index\.html(?:\.json)?|build\.json|[A-Z][A-Za-z0-9_]{0,63})$')
STATES = ('ok', 'fallback', 'unchecked')
COPIES = 32 << 20

TYPES = dict(web_cache.TYPES)
TYPES.update({'.webmanifest': 'application/manifest+json', '.webp': 'image/webp', '.png': 'image/png', '.jpg': 'image/jpeg',
              '.jpeg': 'image/jpeg', '.gif': 'image/gif', '.avif': 'image/avif', '.ico': 'image/x-icon', '.mp4': 'video/mp4',
              '.webm': 'video/webm', '.mp3': 'audio/mpeg', '.wav': 'audio/wav', '.woff': 'font/woff', '.woff2': 'font/woff2',
              '.ttf': 'font/ttf', '.otf': 'font/otf'})
UTF8 = frozenset(('application/json', 'application/manifest+json', 'application/xml', 'image/svg+xml'))
COMPRESSED = web_cache.TEXT | {'.webmanifest'}

# Why the page is not shown, in fixed words; the file concerned is named beside them.
REASONS = {
    'no_build': 'the built page is missing',
    'no_record': 'the build record is missing',
    'bad_record': 'the build record cannot be read',
    'missing_file': 'a file of the build is missing',
    'stale_build': 'the build does not match its record',
    'check_failed': 'the build could not be checked',
}
log = logging.getLogger(__name__)


# Where the built page is: inside the engine package, the folder an update carries; a development tree that still
# builds into app/dist is read from there when the package has none.
APP_DIRS = (SOURCE / 'freevideo_engine' / 'app_dist', SOURCE / 'app' / 'dist')


def default_app():
    return next((folder for folder in APP_DIRS if any((folder / name).is_file() for name in PAGE_FILES)), APP_DIRS[0])


def default_locales():
    return SOURCE / 'web' / 'locales'


def default_tutorial():
    return SOURCE / 'web' / 'tutorial'


def default_tour():
    return SOURCE / 'web' / 'assets' / 'tour'


# Feature-card pictures that sit beside web/assets/tour rather than in it; each is in the source package
# (freevideo_source_bootstrap.safe_name takes web/*.webp).
TOUR_BESIDE = frozenset(('entry-showcase.webp',))


@functools.lru_cache(maxsize=1)
def _listed_tour_files():
    # update_modules loads the two modules the bootstrap imports before it. A failure raises, so it is not kept.
    from .top_level_modules import update_modules
    listed = update_modules()[2].TOUR_FILES
    prefix = 'web/assets/tour/'
    return frozenset(name[len(prefix):] for name in listed if name.startswith(prefix) and TUTORIAL.match(name[len(prefix):]))


def tour_files():
    """The names in web/assets/tour that the source package carries (freevideo_source_bootstrap.TOUR_FILES): a file
    there that an update would not bring is not served either. None of them while the list cannot be read."""
    try:
        return _listed_tour_files()
    except Exception as error:
        log.warning('[FreeVideo] The feature cards\' clips are not served: %s', error)
        return frozenset()


tour_files.cache_clear = _listed_tour_files.cache_clear


def default_fonts():
    return SOURCE / 'web' / 'fonts'


def default_coverage():
    return SOURCE / 'web' / 'editor_text_coverage.js'


def content_type(path):
    """The type of a page file by its extension alone; a name the table does not know is sent as plain bytes."""
    kind = NAMED_TYPES.get(Path(path).name.lower()) or TYPES.get(Path(path).suffix.lower(), 'application/octet-stream')
    return kind + '; charset=utf-8' if kind.startswith('text/') or kind in UTF8 else kind


def inside(root, name):
    """The file `name` under `root`, or None: nothing outside the folder, no folder itself, no drive or stream name."""
    if not name or '\\' in name or ':' in name or '\x00' in name:
        return None
    try:
        base = Path(root).resolve()
        found = (base / name).resolve()
        found.relative_to(base)
        return found if found.is_file() else None
    except (OSError, ValueError):
        return None


def page_file(root):
    """The build's page file (index.html.json, else index.html), or None."""
    return next((found for found in (inside(root, name) for name in PAGE_FILES) if found is not None), None)


def set_chosen():
    """The set of the launcher's acceleration page that is in use, as accel_use.first_word says it; None: the recommended one;
    {} when it cannot be said yet, as for one that takes too long (SET_WAIT)."""
    from . import accel_use
    from .comfy_bridge import installation_root
    try:
        return accel_use.first_word(installation_root())
    except accel_use.NotKnown:
        return {}
    except Exception:           # noqa: BLE001 - the page opens all the same
        return None


def one_model():
    """Whether there is no other video model to choose here: Create then keeps no place for it."""
    from . import video_models
    from .comfy_bridge import installation_root
    try:
        return video_models.only_built_in(installation_root())
    except Exception:           # noqa: BLE001 - the page opens all the same
        return False


SET_WAIT = .5           # seconds the page's first document may wait for the set's name; it says only that there is one after that


async def with_set(etag, body):
    """The page's first document and its tag with the set in use, and whether there is one video model: Create then draws the place of
    each from the first frame."""
    from html import escape
    if await asyncio.to_thread(one_model):
        etag, body = f'{etag[:-1]}-1"', body.replace(b'<html ', b'<html data-one-model ', 1)
    asked = asyncio.ensure_future(asyncio.to_thread(set_chosen))
    done, _ = await asyncio.wait([asked], timeout=SET_WAIT)
    said = asked.result() if done else {}
    if said is None:
        return etag, body
    words = escape(json.dumps(said, ensure_ascii=False, separators=(',', ':'))).encode() if said else b''
    return f'{etag[:-1]}-{hashlib.sha256(words).hexdigest()[:12]}"', body.replace(b'<html ', b'<html data-set="' + words + b'" ', 1)


def read_page(path):
    """The page's HTML from its file; ValueError when an index.html.json holds no HTML text."""
    text = Path(path).read_text(encoding='utf-8')
    if not Path(path).name.endswith('.json'):
        return text
    value = json.loads(text)
    if not isinstance(value, dict) or not isinstance(value.get('html'), str) or not value['html'].strip():
        raise ValueError('no html')
    return value['html']


def as_built(path, digest):
    """Whether the source file is the one the build read; a checkout that turned its line ends into CRLF still is."""
    data = path.read_bytes()
    return digest in (hashlib.sha256(data).hexdigest(), hashlib.sha256(data.replace(b'\r\n', b'\n')).hexdigest())


def digests(value):
    """A record's {name: sha256} table, or None when it is not one. Names are looked up only through inside(), so a
    name that would leave the folder is never found."""
    if not isinstance(value, dict) or not value:
        return None
    if not all(isinstance(name, str) and name and isinstance(digest, str) and DIGEST.match(digest)
               for name, digest in value.items()):
        return None
    return value


def build_id(files):
    """The build's id: the sha256 of its files table as sorted, compact JSON (UTF-8, as the build writes it)."""
    text = json.dumps(files, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def package_files(record):
    """The files table of a package's build.json when the record is whole: relative names only (no parent folder,
    absolute path, drive or backslash), sha256 digests, and the id the table gives; None otherwise."""
    files = digests(record.get('files'))
    if files is None or record.get('build') != build_id(files):
        return None
    for name in files:
        if name.startswith('/') or '\\' in name or ':' in name or '..' in name.split('/'):
            return None
    return files


# The folders of the package a build may leave one of its files in (app/src/bundling/elsewhere.mjs, app/vite.config.ts).
ELSEWHERE = ('freevideo_engine/assets/accel', 'web/vendor/three', 'web/assets/tour')


def elsewhere(record):
    """{address in the build: (path in the package, sha256)} of the files the package carries once, in another folder.
    A record without the table (a build before there was one) has none. ValueError when it is not such a table: only
    files directly in the folders above."""
    table = record.get('elsewhere', {})
    if not isinstance(table, dict):
        raise ValueError('not a table')
    found = {}
    for name, item in table.items():
        path, digest = (item.get('path'), item.get('sha256')) if isinstance(item, dict) else (None, None)
        if not (name.startswith('assets/') and REPORTED_FILE.match(name) and '..' not in name and isinstance(path, str)
                and path.rpartition('/')[0] in ELSEWHERE and isinstance(digest, str) and DIGEST.match(digest)):
            raise ValueError('not a file of the package')
        found[name] = path, digest
    return found


def read_record(path):
    """The JSON object in a build record; ValueError when it is not one."""
    value = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError('not an object')
    return value


def check_build(root, later=None):
    """(reason, file) when the build in `root` cannot be shown, (None, '') when it can. With a list as `later`, everything
    but the comparison of the built files' contents is checked, and what is left to compare is put in the list as
    (file, digest, name).

    The build's own build.json is {"build": id, "files": {name: sha256}}: it names only the built files (the package is
    public) and the id is taken from that table. Every file it names must be there, not empty and as built, and every
    file the page names must be one of them. Its "elsewhere" table names files the package has in other folders, checked in
    the same way. In a development tree (app/src beside it) app/build.json must name the same build, and the sources it lists must be as built with none added since."""
    root = Path(root)
    index = page_file(root)
    if index is None:
        return 'no_build', 'index.html'
    if inside(root, 'build.json') is None:
        return 'no_record', 'build.json'
    try:
        record = read_record(root / 'build.json')
        files = package_files(record)
        if files is None:
            raise ValueError('not a whole record')
        away = elsewhere(record)
    except (OSError, ValueError, TypeError, AttributeError):
        return 'bad_record', 'build.json'
    try:
        named = sorted(set(NAMED.findall(read_page(index))))
    except (OSError, ValueError):
        return 'no_build', index.name
    if not named:
        # A built page always names its script; one that names none is not a build.
        return 'no_build', index.name

    def whole(found, digest, name):
        if later is None:
            return as_built(found, digest)
        later.append((found, digest, name))
        return True

    for name in named:
        found = inside(root, name)
        if found is None or found.stat().st_size == 0:
            return 'missing_file', name
        if name not in files:
            return 'stale_build', name
    # Every file of the build as built: an update that stopped halfway leaves a file short, empty or old.
    for name, digest in sorted(files.items()):
        found = inside(root, name)
        if found is None or found.stat().st_size == 0:
            return 'missing_file', name
        if not whole(found, digest, name):
            return 'stale_build', name
    tree = root.parent.parent
    # The files the package has once, in another folder: as whole as the build's own, and named by their address.
    for name, (path, digest) in sorted(away.items()):
        found = inside(tree, path)
        if found is None or found.stat().st_size == 0:
            return 'missing_file', name
        if not whole(found, digest, name):
            return 'stale_build', name
    # A development tree: the sources are in app/src of the same tree (the build is app/dist or
    # freevideo_engine/app_dist, two levels down either way), and the page shown must be built from them.
    own = tree / 'app' / 'src'
    if own.is_dir():
        if not (tree / 'app' / 'build.json').is_file():
            return 'no_record', 'app/build.json'
        try:
            development = read_record(tree / 'app' / 'build.json')
            sources = digests(development.get('sources'))
        except (OSError, ValueError):
            sources = None
        if sources is None:
            return 'bad_record', 'app/build.json'
        if development.get('build') != record['build']:
            return 'stale_build', 'app/build.json'
        for name, digest in sorted(sources.items()):
            found = inside(tree, name)
            if found is None or not as_built(found, digest):
                return 'stale_build', name
        for path in sorted(own.rglob('*')):
            name = path.relative_to(tree).as_posix()
            if path.is_file() and not name.endswith(('.test.ts', '.test.tsx')) and name not in sources:
                return 'stale_build', name
    return None, ''


def public(value):
    """The page state as a diagnostic report carries it, checked here because the report adds it after its text
    scrubber: a fixed state and reason, a relative file name of the build (never an absolute path, a drive, a backslash
    or a parent folder) and a time; anything else becomes null, or 'check_failed' for a reason not in the table."""
    value = value if isinstance(value, dict) else {}
    state = value.get('state') if value.get('state') in STATES else 'unchecked'
    reason = value.get('reason')
    if state != 'fallback':
        reason = None
    elif reason not in REASONS:
        reason = 'check_failed'
    name = value.get('file')
    if not (state == 'fallback' and isinstance(name, str) and REPORTED_FILE.match(name) and REPORTED_KIND.match(name)
            and not name.startswith('/') and '..' not in name):
        name = None
    at = value.get('checked_at')
    at = round(at, 3) if type(at) in (int, float) and 0 <= at < 1e11 else None
    return dict(state=state, reason=reason, file=name, checked_at=at)


_page = None


def current():
    """public() of the page this process serves, or None when it serves none (0.6.x, a worker process)."""
    page = _page
    return None if page is None else page.report()


def stamp(path):
    try:
        info = os.stat(path)
        return info.st_mtime_ns, info.st_size
    except OSError:
        return None


class Page:
    """The build, the two folders beside it, and whether the build can be shown."""

    def __init__(self, app_dir=None, locales_dir=None, tutorial_dir=None, fonts_dir=None, tour_dir=None, coverage_file=None):
        self.root = Path(app_dir) if app_dir is not None else default_app()
        self.locales = Path(locales_dir) if locales_dir is not None else default_locales()
        self.tutorial = Path(tutorial_dir) if tutorial_dir is not None else default_tutorial()
        self.tour = Path(tour_dir) if tour_dir is not None else default_tour()
        self.fonts = Path(fonts_dir) if fonts_dir is not None else default_fonts()
        self.coverage = Path(coverage_file) if coverage_file is not None else default_coverage()
        self.copies = web_cache.Copies(COPIES)
        self.lock = threading.Lock()
        self.seen = self.checked_at = None
        self.reason, self.detail = 'check_failed', ''
        self.away = {}
        self.background = False     # the server's page: the files' contents are compared while it is already answered
        self.comparing = None       # the thread that does that, while it runs

    def html(self, path):
        """(etag, body) of the page kept as index.html.json, read again only when the file changed."""
        now = stamp(path)
        with self.lock:
            kept = getattr(self, 'kept', None)
            if kept is not None and kept[0] == (str(path), now):
                return kept[1]
        body = read_page(path).encode('utf-8')
        value = ('"%s"' % hashlib.sha1(body).hexdigest()[:20], body)
        with self.lock:
            self.kept = ((str(path), now), value)
        return value

    def status(self):
        """Why the page cannot be shown, or None when it can. Checked again only when index.html or build.json changed."""
        with self.lock:
            now = tuple(stamp(self.root / name) for name in PAGE_FILES + ('build.json',)) + (
                stamp(self.root.parent.parent / 'app' / 'build.json'),)
            if self.checked_at is None or now != self.seen:
                later = [] if self.background else None
                try:
                    found = check_build(self.root, later)
                    self.away = {} if found[0] else elsewhere(read_record(self.root / 'build.json'))
                except Exception as error:
                    found = 'check_failed', type(error).__name__
                self._note(*found)
                self.seen, self.checked_at = now, time.time()
                self.comparing = None
                if later and not found[0]:
                    self.comparing = threading.Thread(target=self._compare, args=(now, later), name='freevideo-page-check', daemon=True)
                    self.comparing.start()
            return self.reason

    def _compare(self, seen, files):
        """The contents of the built files against the record, without holding up who asks for the page. A result for a
        page that has been replaced meanwhile is dropped."""
        found = None, ''
        try:
            for path, digest, name in files:
                if not as_built(path, digest):
                    found = 'stale_build', name
                    break
        except Exception as error:
            found = 'check_failed', type(error).__name__
        with self.lock:
            if self.comparing is threading.current_thread() and self.seen == seen:
                self._note(*found)
                if found[0]:
                    self.away = {}
                self.comparing, self.checked_at = None, time.time()

    def wait_checked(self, timeout=None):
        """Until the comparison under way, if any, is over."""
        thread = self.comparing
        if thread is not None:
            thread.join(timeout)

    def _note(self, reason, detail):
        before = None if self.checked_at is None else (self.reason, self.detail)
        self.reason, self.detail = reason, detail
        if (reason, detail) == before:
            return
        if reason is not None:
            log.warning('[FreeVideo] The page cannot be shown: %s (%s).',
                        REASONS[reason], detail)
        elif before is not None:
            log.info('[FreeVideo] The new page can be shown again.')

    def report(self):
        """For diagnostics: fixed words and a file name of the build, never a path of this computer."""
        with self.lock:
            unfinished = self.checked_at is None or self.comparing is not None and not self.reason
            return public(dict(state='unchecked' if unfinished else 'fallback' if self.reason else 'ok',
                               reason=self.reason, file=self.detail or None, checked_at=self.checked_at))

    def find(self, tail):
        """What a path under /app/ answers: ('file', path, cache policy), ('words', language), ('page', index.html), ('damaged',) or ('missing',)."""
        tail = ROUTE.sub('', tail)
        if tail.startswith('locales/'):
            name = tail[len('locales/'):]
            tag = name[:-len('.json')] if name.endswith('.json') else ''
            found = inside(self.locales, tag + '.json') if LOCALE.match(tag) else None
            if found is None and LOCALE.match(tag) and tag in (i18n.packed(self.locales) or {}).get('languages', ()):
                return 'words', tag      # an installation carries them as one file
            return ('file', found, REVALIDATE) if found else ('missing',)
        if tail.startswith('tutorial/'):
            # Their names carry no hash, so they are checked again on every visit; a clip answers Range requests.
            name = tail[len('tutorial/'):]
            found = inside(self.tutorial, name) if TUTORIAL.match(name) else None
            return ('file', found, REVALIDATE) if found else ('missing',)
        if tail.startswith('tour/'):
            # As the tutorial's, and only the files the source package carries.
            name = tail[len('tour/'):]
            found = (inside(self.tour.parent, name) if name in TOUR_BESIDE
                     else inside(self.tour, name) if TUTORIAL.match(name) and name in tour_files() else None)
            return ('file', found, REVALIDATE) if found else ('missing',)
        if tail.startswith('fonts/'):
            # Their names carry no hash and an update may change a font's glyphs, so they are checked again on every
            # visit; an unchanged font answers 304 without its body.
            name = tail[len('fonts/'):]
            found = inside(self.fonts, name) if FONT.match(name) else None
            return ('file', found, REVALIDATE) if found else ('missing',)
        if tail.startswith('coverage/'):
            # One file, checked again on every visit (an update may change it); an unchanged table answers 304.
            found = self.coverage if tail == 'coverage/editor_text_coverage.js' and self.coverage.is_file() else None
            return ('file', found, REVALIDATE) if found else ('missing',)
        shown = self.status() is None
        found = inside(self.root, tail) if shown and tail not in UNSERVED else None
        if tail.startswith('assets/'):
            if found is None and shown and tail in self.away:
                # Kept in another folder of the package; the address has the content in its name like the others.
                found = inside(self.root.parent.parent, self.away[tail][0])
            return ('file', found, IMMUTABLE) if found else ('missing',)
        if found is not None and tail.lower() != 'index.html':
            # The service worker is read again on every visit, so an update reaches the page at once.
            return 'file', found, NEVER if tail == 'sw.js' else REVALIDATE
        if tail.lower() != 'index.html' and FILE.search(tail.rsplit('/', 1)[-1]):
            return ('missing',)
        index = page_file(self.root) if shown else None
        return ('page', index) if index else ('damaged',)


# A browser on another device while network access is off on this computer, (title, what to do), English first.
TURNED_AWAY = (
    ('LAN access is off on the computer running FreeVideo',
     'In the FreeVideo launcher on that computer, turn on "LAN access" under Settings → Preferences → Local network, then open the link shown there. '
     'On a Linux server, run freevideo server --listen 0.0.0.0, then freevideo status to see the link.'),
    ('运行 FreeVideo 的电脑没有开启局域网访问',
     '请在那台电脑的 FreeVideo 启动器里，打开“设置 → 偏好 → 局域网”中的“局域网访问”，再用那里显示的链接打开。'
     'Linux 服务器上请运行 freevideo server --listen 0.0.0.0，再运行 freevideo status 查看链接。'),
)


TURNED_AWAY_PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>FreeVideo</title></head><body style="margin:0;min-height:100vh;display:grid;place-items:center;background:#10151e;
color:#e7edf7;font:15px/1.6 system-ui,'Noto Sans CJK SC','Noto Sans SC',sans-serif"><main style="max-width:520px;
padding:28px 32px;border:1px solid #2a3443;border-radius:12px;background:#1a222e">{words}</main></body></html>"""


def turned_away_page():
    """TURNED_AWAY as a whole page. Nothing of the request is in it."""
    from html import escape
    words = ''.join('<h1 style="margin:0 0 10px;font-size:19px">%s</h1><p style="margin:0 0 18px;color:#a5b3c6">%s</p>'
                    % tuple(map(escape, each)) for each in TURNED_AWAY)
    return TURNED_AWAY_PAGE.format(words=words)


def damaged_page():
    """DAMAGED as a whole page."""
    from html import escape
    try:
        from . import language_page
        from .comfy_bridge import installation_root
        language = language_page.read(installation_root())['language']
    except Exception:   # noqa: BLE001 - the words are still given, in English
        language = 'en'
    tag = language.lower() if isinstance(language, str) else 'en'
    tag = ('zh-Hant' if tag.startswith(('zh-hant', 'zh-tw', 'zh-hk', 'zh-mo')) else 'zh-Hans') if tag.startswith('zh') else 'en'
    title, action = map(escape, DAMAGED[tag])
    return ('<!doctype html><html lang="%s"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            '<meta name="color-scheme" content="dark light"><title>FreeVideo</title></head>'
            '<body style="font:16px/1.6 system-ui,sans-serif;max-width:34em;margin:18vh auto;padding:0 24px">'
            '<h1 style="font-size:22px;font-weight:600">%s</h1><p>%s</p></body></html>' % (tag, title, action))


def register(server=None, *, app_dir=None, locales_dir=None, tutorial_dir=None, fonts_dir=None, tour_dir=None, coverage_file=None):
    from aiohttp import web
    from .agent import access
    from .agent.jobs import JobError
    if server is None:
        # ComfyUI's server, or FreeVideo's own page service when it runs without ComfyUI.
        from . import host
        server = host.server()
    if server is None or getattr(server, '_freevideo_app_page', None) is not None:
        return getattr(server, '_freevideo_app_page', None)
    routes = server.routes
    if any(getattr(route, 'path', None) in PATHS for route in routes):
        # The same address added twice stops the whole server from starting.
        log.warning('[FreeVideo] The new page is already served by other routes; these are left out.')
        return None
    global _page
    page = _page = server._freevideo_app_page = Page(app_dir, locales_dir, tutorial_dir, fonts_dir, tour_dir, coverage_file)
    page.background = True
    # The first check runs beside the start: its warning is on record before anyone opens the page.
    page.checking = threading.Thread(target=page.status, name='freevideo-app-page-check', daemon=True)
    page.checking.start()

    def missing():
        return web.Response(status=404, text='Not found', headers={'Cache-Control': NEVER, 'X-Content-Type-Options': 'nosniff'})

    def comfy_compresses(request, headers):
        # ComfyUI's --enable-compress-response-body compresses JSON and plain text answers itself; never twice.
        kind = headers['Content-Type'].split(';')[0]
        return kind in ('application/json', 'text/plain') and any(
            getattr(m, '__name__', '') == 'compress_body' for m in request.app.middlewares)

    async def send(request, path, policy):
        headers = {'Cache-Control': policy, 'Content-Type': content_type(path), 'X-Content-Type-Options': 'nosniff'}
        if headers['Content-Type'].startswith('text/html'):
            # Whatever name reached an HTML file (a file system that ignores case), no other site may frame it.
            headers.update(page_headers(request))
        if path.suffix.lower() in COMPRESSED:
            headers['Vary'] = 'Accept-Encoding'
            if 'Range' not in request.headers and web_cache.accepts_gzip(request) and not comfy_compresses(request, headers):
                copy = await asyncio.to_thread(page.copies.get, str(path))
                if copy is not None and copy[3]:
                    etag, modified, body, _ = copy
                    headers['ETag'] = etag
                    if web_cache.matches(request, etag):
                        del headers['Content-Type']
                        return web.Response(status=304, headers=headers)
                    answer = web.Response(body=body, headers=dict(headers, **{'Content-Encoding': 'gzip'}))
                    answer.last_modified = modified
                    return answer
        return web.FileResponse(path, headers=headers)

    async def send_words(request, tag):
        """A language file out of packed.txt, as `send` answers the file itself."""
        headers = {'Cache-Control': REVALIDATE, 'Content-Type': content_type(Path(tag + '.json')), 'X-Content-Type-Options': 'nosniff',
                   'Vary': 'Accept-Encoding'}
        copy = await asyncio.to_thread(page.copies.get, str(page.locales / i18n.PACKED), tag, lambda: i18n.language_bytes(tag, page.locales))
        if copy is None:
            return missing()
        etag, modified, body, small = copy
        if small and (not web_cache.accepts_gzip(request) or comfy_compresses(request, headers)):
            etag, body, small = etag.replace('-gz', ''), await asyncio.to_thread(gzip.decompress, body), False
        headers['ETag'] = etag
        if web_cache.matches(request, etag):
            del headers['Content-Type']
            return web.Response(status=304, headers=headers)
        answer = web.Response(body=body, headers=dict(headers, **({'Content-Encoding': 'gzip'} if small else {})))
        answer.last_modified = modified
        return answer

    @routes.get('/app')
    async def app_bare(request):
        raise web.HTTPFound('/app/')

    async def damaged():
        return web.Response(status=503, text=await asyncio.to_thread(damaged_page), content_type='text/html', charset='utf-8',
                            headers={'Cache-Control': NEVER, 'X-Content-Type-Options': 'nosniff', **PAGE_HEADERS})

    @routes.get(PAGE_PATH)
    async def app_page(request):
        try:
            access.check(request, local=True, lan=True)
        except JobError as error:
            if error.code == 'local_only' and request.method == 'GET' and 'text/html' in request.headers.get('Accept', ''):
                return web.Response(status=403, text=turned_away_page(), content_type='text/html', charset='utf-8',
                                    headers={'Cache-Control': NEVER, 'X-Content-Type-Options': 'nosniff', **PAGE_HEADERS})
            return web.json_response(dict(error=error.code, message=error.message), status=403, headers={'Cache-Control': NEVER})
        found = await asyncio.to_thread(page.find, request.match_info['tail'])
        if found[0] == 'file':
            return await send(request, found[1], found[2])
        if found[0] == 'words':
            return await send_words(request, found[1])
        if found[0] == 'page' and found[1].name.endswith('.json'):
            try:
                etag, body = await asyncio.to_thread(page.html, found[1])
            except (OSError, ValueError):
                return await damaged()   # changed since the check
            etag, body = await with_set(etag, body)
            headers = {'Cache-Control': REVALIDATE, 'ETag': etag, 'X-Content-Type-Options': 'nosniff', **page_headers(request)}
            if web_cache.matches(request, etag):
                return web.Response(status=304, headers=headers)
            return web.Response(body=body, headers=dict(headers, **{'Content-Type': 'text/html; charset=utf-8'}))
        if found[0] == 'page':
            return await send(request, found[1], REVALIDATE)
        if found[0] == 'damaged':
            return await damaged()
        return missing()

    return page
