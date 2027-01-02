"""The plugin list for the plugins page's Discover (internal).

GET /freevideo/plugins/catalog: {index_ready, paused, failed? (while it is not ready: the last read ended without it), entries: [{id, name, author, avatar, said, i18n, updated, fresh, kind, does, licence,
restricted, preview, icon_url, usage, version, report_url, here}]}, read from a copy kept on this computer; it never asks the network.

The copy is the registry's summary (summary.json.gz) of the last snapshot this computer verified: plugin_stop reads the
signed index on a thread of its own and hands the snapshot here, and the summary is taken only when its sha256 is the
one the signed snapshot names. A summary that does not verify leaves the last copy as it was; offline, the last copy
is shown. Nothing in it is run: each field is checked and only the ones the page shows are given, as plain values.
When the stop switch stops every third-party plugin, the list is empty, index_ready is false (the page says the
list is coming soon) and `paused` says why.

Pictures: the newest version's picture and its icon (a small square PNG) are files in its repository at that version's commit (a commit
names its files' contents). Each is fetched from raw.githubusercontent.com when the page shows it (picture_now, icon_now), kept only when
it is what it says, and served from this computer at `preview` and `icon_url`. The icons of the newest FIRST_ICONS come with the list, so
that the first screen has them. What was not shown for longest goes.

avatar: the picture of the author's account, served from this computer (plugin_faces; for FreeVideo's own account the copy inside
FreeVideo, OFFICIAL_AVATAR), or null. login: that account. icon_url is the avatar for a plugin that brings no icon of its own.
"""
import base64
import binascii
import calendar
import contextlib
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path

from . import plugin_host, plugin_install

CATALOG = '.catalog.json'          # {serial, at, plugins: {id: summary row}}
SIGNED = '.catalog_signed.json'    # {signed: {roots, snapshot}, summary: base64}: the same list as it was signed (codes())
PREVIEWS = '.catalog_previews'     # <folder>-<commit>.<png|jpg|webp>
FIRST_ICONS = 24
KEPT_AT_MOST = 600       # icons, and the pictures of those whose page was opened
MISSED_SECONDS = 600     # one that did not come is asked for again after this long
SHOWN_SECONDS = 4        # the page waits for one
SILENT_SECONDS = 60      # GitHub did not answer: what the page shows is not asked for meanwhile, as its few connections would all wait
AT_ONCE = 6              # that the page shows, fetched together
PREVIEW_BYTES = 2_000_000
FRESH_DAYS = 14
FETCH_SECONDS = 10
PICTURE_SECONDS = 30     # one picture, to its last byte
PICTURES_SECONDS = 60    # all the icons of one read together: the next read of the stops waits behind them
GITHUB_REPO = re.compile(r'https://github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/((?!\.\.?$)[A-Za-z0-9._-]{1,100})')
PREVIEW_PATH = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_./-]{0,199}\.(?:png|jpg|jpeg|webp)', re.I)
HEX40 = re.compile(r'[0-9a-f]{40}')
STAMP = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z')
HIDDEN = re.compile('[\u0000-\u001f\u007f-\u009f\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]')
PERMISSIONS = ('commands', 'files', 'network')
TYPES = {'png': 'image/png', 'jpg': 'image/jpeg', 'webp': 'image/webp'}
KINDS = ('feature', 'setting', 'model', 'node')   # plugin_registry.KINDS: what a version says the plugin adds
SPDX = re.compile(r'[A-Za-z0-9][A-Za-z0-9.+-]{0,63}')
# The licence check's names and classes (tests/plugin_licence_check.py NAMES, category), for the page's licence tag.
LICENCE_NAMES = {
    'MIT': 'MIT License', 'Apache-2.0': 'Apache License 2.0', 'BSD-2-Clause': 'BSD 2-Clause License',
    'BSD-3-Clause': 'BSD 3-Clause License', 'ISC': 'ISC License', '0BSD': 'BSD Zero Clause License',
    'Unlicense': 'The Unlicense', 'MPL-2.0': 'Mozilla Public License 2.0',
    'LGPL-2.0': 'GNU Library General Public License v2', 'LGPL-2.1': 'GNU Lesser General Public License v2.1',
    'LGPL-3.0': 'GNU Lesser General Public License v3.0', 'GPL-2.0': 'GNU General Public License v2.0',
    'GPL-3.0': 'GNU General Public License v3.0', 'AGPL-3.0': 'GNU Affero General Public License v3.0',
    'CC-BY-NC-4.0': 'Creative Commons Attribution-NonCommercial 4.0',
}


def _licence(value):
    """The page's licence object {spdx, name, category, mismatch, url} for the SPDX id a version declares, or None."""
    if not (isinstance(value, str) and SPDX.fullmatch(value)):
        return None
    base = re.sub(r'-(only|or-later)$|\+$', '', value)
    upper = base.upper()
    if upper.startswith('AGPL'):
        category = 'network-copyleft'
    elif upper.startswith(('LGPL', 'MPL')):
        category = 'weak-copyleft'
    elif upper.startswith('GPL'):
        category = 'copyleft'
    elif upper in ('MIT', 'APACHE-2.0', 'ISC', 'UNLICENSE', '0BSD') or upper.startswith('BSD-'):
        category = 'permissive'
    else:
        category = 'restricted'
    known = base in LICENCE_NAMES
    return dict(spdx=value, name=LICENCE_NAMES.get(base), category=category, mismatch=False,
                url='https://spdx.org/licenses/%s.html' % value if known else None)


def _path():
    return plugin_host.root() / CATALOG


def _text(value, most):
    """One plain line, or None: no control, direction or zero-width characters, at most `most` characters."""
    if not isinstance(value, str):
        return None
    value = HIDDEN.sub('', value).strip()
    return value[:most] if value else None


def listed_words(value):
    """{'i18n': {language: {name?, said?}}} of a row of the list, for the languages this FreeVideo speaks; {} for none."""
    from .plugin_registry import LOCALES
    out = {}
    for tag in LOCALES if isinstance(value, dict) else ():
        row = value.get(tag) if isinstance(value.get(tag), dict) else {}
        said = {key: text for key, text in (('name', _text(row.get('name'), 80)), ('said', _text(row.get('sentence'), 200))) if text}
        if said:
            out[tag] = said
    return dict(i18n=out) if out else {}


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(value), encoding='utf-8')
    os.replace(temporary, path)


def keep(fetch, snapshot, signed=None):
    """Takes the summary of a snapshot plugin_registry.refresh just verified (its sha256 is checked against the snapshot
    by plugin_registry.summary). Raises when it does not verify; the last copy then stays. signed: that refresh's signed
    bytes ({roots, snapshot}), kept with the summary's own so that codes() can check them again."""
    from . import plugin_registry
    read = {}

    def keeping(path):
        read[path] = fetch(path)
        return read[path]
    plugins = plugin_registry.summary(keeping, snapshot)
    _write(_path(), dict(serial=snapshot['serial'], at=int(time.time()), plugins=plugins))
    if signed and SUMMARY in read:
        _write(plugin_host.root() / SIGNED, dict(signed=signed, summary=base64.b64encode(read[SUMMARY]).decode('ascii')))
    _told(_kept() or {})        # so that the page need not wait for it
    return plugins


SUMMARY = 'summary.json.gz'
_codes = {}   # {path: (the file's stamp, the rows _signed() made of it)}


def _signed():
    """{id: row} of the signed list as last read here; {} when there is none. Believed only as far as its signature shows it
    again (plugin_registry.kept, then the summary's sha256): anything on this computer can write the file."""
    from . import plugin_registry
    path = plugin_host.root() / SIGNED
    try:
        info = os.stat(path)
    except OSError:
        return {}
    stamp = (info.st_mtime_ns, info.st_size)
    known = _codes.get(str(path))
    if known is None or known[0] != stamp:
        found = {}
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
            checked = plugin_registry.kept(dict(signed=value['signed']))
            if checked is not None:
                data = base64.b64decode(value['summary'], validate=True)
                found = {i: row for i, row in plugin_registry.summary(lambda _: data, checked['snapshot']).items() if isinstance(row, dict)}
        except (OSError, ValueError, KeyError, TypeError, EOFError, zlib.error, binascii.Error):
            found = {}
        known = _codes[str(path)] = (stamp, found)
    return known[1]


def codes():
    """{id: share code} of every plugin in the signed list, installed or not: a code must never open another plugin than the one
    the registry gave it to."""
    return {i: row['code'] for i, row in _signed().items() if isinstance(row.get('code'), str)}


def stands_in():
    """{id: what of FreeVideo's own its nodes may stand in for} as the registry signed it: no plugin can allow itself."""
    return {i: tuple(one for one in row['stands_in'] if isinstance(one, str)) for i, row in _signed().items() if isinstance(row.get('stands_in'), list)}


_lists = {}      # {path: (the file's stamp, its plugins, [what _told made of them])}
_telling = threading.Lock()


def _kept():
    """The plugins of the list kept here, or None. Read again only when the file changed; not to be changed by who asks."""
    path = _path()
    try:
        info = os.stat(path)
        stamp = (info.st_mtime_ns, info.st_size, info.st_ino)
        known = _lists.get(str(path))
        if known is None or known[0] != stamp:
            value = json.loads(path.read_text(encoding='utf-8'))
            plugins = value.get('plugins') if isinstance(value, dict) else None
            known = _lists[str(path)] = (stamp, plugins if isinstance(plugins, dict) else None, [])
    except (OSError, ValueError):
        return None
    return known[1]


def _told(plugins):
    """{id: what the page is told of it that the list alone decides}: made once for a list, however often the page is opened."""
    known = _lists.get(str(_path()))
    made = known[2] if known is not None and known[1] is plugins else []
    with _telling:          # asked for twice at once: made once, and given only whole
        if not made:
            made.append({i: told for i, row in plugins.items() if (told := _told_of(i, row, plugins))})
        return made[0]


def _told_of(plugin_id, row, plugins):
    from . import plugin_faces, plugin_registry
    name = _text(row.get('name'), 80) if isinstance(row, dict) and isinstance(plugin_id, str) and plugin_registry.ID.fullmatch(plugin_id) else None
    if name is None:
        return None
    repository = row.get('repository')
    return dict(
        id=plugin_id, name=name, author=_text(row.get('author'), 39) or plugin_id.split('/', 1)[0], said=_text(row.get('sentence'), 200) or '',
        **listed_words(row.get('i18n')), **plugin_faces.of_row(row), updated=_updated(row) or None,
        kind=row.get('kind') if row.get('kind') in KINDS else None, does=[p for p in PERMISSIONS if p in (row.get('permissions') or [])],
        licence=_licence(row.get('licence')), restricted=row.get('restricted') is True,
        preview='/freevideo/plugins/catalog/%s/preview' % plugin_id if _picture(plugin_id, row) else None,
        **_icon_address(plugin_id, row), version=_newest(row),
        report_url=repository + '/issues' if isinstance(repository, str) and GITHUB_REPO.fullmatch(repository) else None,
        **_detail(plugin_id, row, plugins), **_brings(row))


# FreeVideo's own picture ships with FreeVideo, so the official plugins show it offline and before the
# first index arrives; every other author's is GitHub's static picture, or nothing.
OFFICIAL_AVATAR = '/freevideo/plugins/catalog/official-avatar.png'
OFFICIAL_AVATAR_FILE = Path(__file__).resolve().parent / 'assets' / 'flashml-org-avatar.png'


def ids():
    """The ids in the plugin list as last read here; empty before the first read."""
    return set(_kept() or ())


def _updated(row):
    """When its newest version came out, or its first where the list does not say; '' for neither. The list is in this order, the newest first."""
    return next((row[key] for key in ('updated', 'published') if isinstance(row.get(key), str) and STAMP.fullmatch(row[key])), '')


def _within(row, path):
    """`path` of the plugin as it is in its repository, which may hold more than the plugin (the row's folder)."""
    folder = row.get('folder')
    folder = folder.get('path') if isinstance(folder, dict) else None
    return folder + '/' + path if isinstance(folder, str) and folder and not path.startswith(folder + '/') else path


def _icon(plugin_id, row):
    """(address, local file) of the icon the plugin brings, or None."""
    from .plugin_registry import icon_path
    icon = row.get('icon')
    found = _picture(plugin_id, dict(row, preview=icon)) if isinstance(icon, dict) and icon_path(icon.get('path')) else None
    return (found[0], found[1] + '.icon') if found else None


def _picture(plugin_id, row):
    """(address on raw.githubusercontent.com, local file) of the plugin's picture, or None."""
    preview, repository = row.get('preview'), row.get('repository')
    match = GITHUB_REPO.fullmatch(repository) if isinstance(repository, str) else None
    if not (match and isinstance(preview, dict) and isinstance(preview.get('commit'), str) and HEX40.fullmatch(preview['commit'])
            and isinstance(preview.get('path'), str) and PREVIEW_PATH.fullmatch(path := _within(row, preview['path']))
            and '..' not in path.split('/')):
        return None
    try:
        folder = plugin_host.folder_name(plugin_id)
    except ValueError:
        return None
    address = 'https://raw.githubusercontent.com/%s/%s/%s/%s' % (match.group(1), match.group(2), preview['commit'], path)
    return address, '%s-%s' % (folder, preview['commit'])


def _kind_of(data):
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return 'png'
    if data[:3] == b'\xff\xd8\xff':
        return 'jpg'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'webp'
    return None


def _local_picture(stem):
    folder = plugin_host.root() / PREVIEWS
    for kind in TYPES:
        path = folder / ('%s.%s' % (stem, kind))
        if path.is_file():
            return path
    return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):   # the picture comes from that address or not at all
        return None


def _download(address):
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(address, headers={'User-Agent': 'FreeVideo'})
    with opener.open(request, timeout=FETCH_SECONDS) as answer:
        data = answer.read(PREVIEW_BYTES + 1)
    return data if len(data) <= PREVIEW_BYTES else None


_coming, _locks, _missed, _places = threading.Lock(), {}, {}, threading.BoundedSemaphore(AT_ONCE)
_silent = {}     # {missed: how many in a row had no answer, until: when the pictures' host is asked again, monotonic}


def _come(stem, address, *, seconds=None, download=None):
    """The file of a picture kept here, fetched first where it is not: once for all who ask for it together. None when it does not come."""
    path = _local_picture(stem)
    if path:
        with contextlib.suppress(OSError):
            if time.time() - path.stat().st_mtime > 86400:
                os.utime(path)      # shown lately
        return path
    with _coming:
        one = _locks.setdefault(stem, threading.Lock())
    with one:
        path = _local_picture(stem)
        if path or time.monotonic() - _missed.get(stem, -MISSED_SECONDS) < MISSED_SECONDS:
            return path
        with _places:
            if time.monotonic() < _silent.get('until', 0):
                return None
            try:
                data = plugin_install._within(seconds or SHOWN_SECONDS, lambda _until: (download or _download)(address))
            except urllib.error.HTTPError:      # it answered: this one is not there
                data = None
            except Exception:   # noqa: BLE001 - offline, cut short: no picture this time, and none of the others for a while
                _silent['missed'] = _silent.get('missed', 0) + 1
                if _silent['missed'] > 1:       # one alone may be that picture's own trouble
                    _silent['until'] = time.monotonic() + SILENT_SECONDS
                _missed[stem] = time.monotonic()
                return None
            _silent.clear()
        if not _keep_picture(stem, data or b''):
            _missed[stem] = time.monotonic()
    return _local_picture(stem)


def _keep_picture(stem, data):
    from .plugin_registry import png_icon
    kind = _kind_of(data)
    if kind is None or stem.endswith('.icon') and not png_icon(data):
        return False
    folder = plugin_host.root() / PREVIEWS
    try:
        folder.mkdir(parents=True, exist_ok=True)
        temporary = folder / ('%s.tmp' % stem)
        temporary.write_bytes(data)
        os.replace(temporary, folder / ('%s.%s' % (stem, kind)))
        here = sorted(((one.stat().st_mtime, one) for one in folder.iterdir()), key=lambda row: row[0], reverse=True)
        for _, one in here[KEPT_AT_MOST:]:
            one.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def fetch_pictures(plugins=None, *, download=None):
    """The icons of the newest plugins, which the first screen of the list shows, where they are not here yet: how many came."""
    plugins = _kept() if plugins is None else plugins
    rows = [(i, row) for i, row in (plugins or {}).items() if isinstance(row, dict)]
    came, began = 0, time.monotonic()
    for plugin_id, row in sorted(rows, key=lambda item: _updated(item[1]), reverse=True)[:FIRST_ICONS]:
        found, left = _icon(plugin_id, row), began + PICTURES_SECONDS - time.monotonic()
        if left <= 0:   # the page asks for the rest as it shows them
            break
        if found and not _local_picture(found[1]):
            came += _come(found[1], found[0], seconds=min(left, PICTURE_SECONDS), download=download) is not None
    return came


def picture_now(plugin_id):
    """(file, content type) of a listed plugin's picture, fetched when it is not here; or None."""
    row = (_kept() or {}).get(plugin_id)
    found = None if _official_picture(plugin_id) or not isinstance(row, dict) else _picture(plugin_id, row)
    if found:
        _come(found[1], found[0], seconds=FETCH_SECONDS)        # a larger file, and one alone: its plugin's page is open
    return picture(plugin_id, row)


def icon_now(plugin_id):
    """The file of a listed plugin's icon, fetched when it is not here; or None."""
    row = (_kept() or {}).get(plugin_id)
    found = _icon(plugin_id, row) if isinstance(row, dict) else None
    if found:
        _come(found[1], found[0])
    return icon(plugin_id, row)


def picture(plugin_id, row=None):
    """(file, content type) of a plugin's picture kept here, or None. An official plugin's is in its own folder
    (preview.webp, .png or .jpg, at most PREVIEW_MOST bytes): it ships with FreeVideo, not through the registry."""
    official = _official_picture(plugin_id)
    if official:
        return official
    row = (_kept() or {}).get(plugin_id) if row is None else row      # given, where the whole list is gone through
    found = _picture(plugin_id, row) if isinstance(row, dict) else None
    path = _local_picture(found[1]) if found else None
    return (path, TYPES[path.suffix[1:]]) if path else None


def icon(plugin_id, row=None):
    """The file of a listed plugin's icon kept here, a PNG, or None."""
    row = (_kept() or {}).get(plugin_id) if row is None else row
    found = _icon(plugin_id, row) if isinstance(row, dict) else None
    path = _local_picture(found[1]) if found else None
    return path if path and path.suffix == '.png' else None


def _icon_address(plugin_id, row):
    """Where the page gets it, another address for another version. The author's picture where it brings none, {} without one."""
    if not _icon(plugin_id, row):
        from . import plugin_faces
        face = plugin_faces.of_row(row)['avatar']
        return dict(icon_url=face) if face else {}
    return dict(icon_url='/freevideo/plugins/catalog/%s/icon?v=%s' % (plugin_id, row['icon']['commit'][:12]))


PREVIEW_MOST = 512 * 1024


def _official_picture(plugin_id):
    folder = plugin_host.folder_of(plugin_id) if isinstance(plugin_id, str) else None
    if folder is None or folder.parent != plugin_host.official_root():
        return None
    for suffix in ('webp', 'png', 'jpg'):
        path = folder / ('preview.' + suffix)
        try:
            if path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= PREVIEW_MOST:
                return path, TYPES[suffix]
        except OSError:
            continue
    return None


def _here(plugin_id, row, installed, freevideo_version):
    """'installed', None (a version of it can go in here), 'incompatible', or, where only a package in another version than the engine's
    stands in the way, that package as (name,)."""
    from . import plugin_registry
    if plugin_id in installed:
        return 'installed'
    versions = row.get('versions')
    if not isinstance(versions, list):
        return None
    packages, other = row.get('packages') if isinstance(row.get('packages'), dict) else {}, None
    for version in sorted((v for v in versions if isinstance(v, list) and len(v) == 3 and isinstance(v[0], str)), reverse=True,
                          key=lambda v: plugin_registry.semver(v[0]) or (0,)):
        try:
            if type(version[2]) is int and version[2] in plugin_host.APIS and (freevideo_version is None or plugin_registry.in_range(freevideo_version, version[1])):
                needs = _needs(packages.get(version[0]))
                if needs is None:
                    return None
                other = other or needs
        except (ValueError, TypeError):
            continue
    return (other,) if other else 'incompatible'


def _needs(lines):
    from . import plugin_registry
    return plugin_host.needs_other(lines) if lines and plugin_registry.packages_problem(lines) is None else None


def _stands(here):
    """The entry's `here`, with `needs` (the package) where that is why."""
    return dict(here='incompatible', needs=here[0]) if isinstance(here, tuple) else dict(here=here)


def _newest(row):
    from . import plugin_registry
    names = [v[0] for v in row.get('versions') or [] if isinstance(v, list) and v and isinstance(v[0], str)
             and plugin_registry.semver(v[0]) is not None]
    return max(names, key=plugin_registry.semver) if names else None


def _fresh(row, now):
    published = row.get('published')
    if not (isinstance(published, str) and STAMP.fullmatch(published)):
        return False
    seconds = calendar.timegm(time.strptime(published, '%Y-%m-%dT%H:%M:%SZ'))
    return 0 <= now - seconds <= FRESH_DAYS * 86400 or seconds > now   # a clock behind the registry still counts it new


RANGE = re.compile(r'\s*(>=|<=|==|>|<)\s*([0-9]+(?:\.[0-9]+){0,2})\s*')


def _compat(row):
    """The FreeVideo versions the newest version names, as written for people ('>= 0.7.3, < 0.8.0'); None for any."""
    from . import plugin_registry
    rows = [v for v in row.get('versions') or [] if isinstance(v, list) and len(v) == 3 and isinstance(v[0], str)
            and plugin_registry.semver(v[0]) is not None]
    if not rows:
        return None
    wanted = max(rows, key=lambda v: plugin_registry.semver(v[0]))[1]
    if not isinstance(wanted, str):
        return None
    parts = [RANGE.fullmatch(part) for part in wanted.split(',')]
    if not parts or not all(parts):
        return None
    return ', '.join('%s %s' % (m.group(1), m.group(2)) for m in parts)


def plugin_registry_folder(path):
    from . import plugin_registry
    return bool(plugin_registry.FOLDER_RE.fullmatch(path))


def _readme_of(plugin_id, row):
    """Where its README is read, unless its repository is known to have none."""
    from . import plugin_readme
    place = plugin_readme.of_row(row)
    return dict(readme='/freevideo/plugins/catalog/%s/readme' % plugin_id) if place is None and row.get('repository') or not plugin_readme.has_none(place) else {}


def _detail(plugin_id, row, plugins):
    """The detail page's fields this list has (each optional, a block without one is not shown)."""
    from . import plugin_registry, plugin_share, plugin_usage
    out = {}
    repository = row.get('repository')
    if isinstance(repository, str) and GITHUB_REPO.fullmatch(repository):
        out['source'] = repository
        folder = row.get('folder')   # a plugin in one folder of a larger repository: its folder at its newest commit
        if (isinstance(folder, dict) and isinstance(folder.get('commit'), str) and HEX40.fullmatch(folder['commit'])
                and isinstance(folder.get('path'), str) and len(folder['path']) <= 200
                and plugin_registry_folder(folder['path'])):
            out['source'] = '%s/tree/%s/%s' % (repository, folder['commit'], folder['path'])
    share = plugin_share.shared(plugin_id, out.get('source'))
    if share:
        out['share_url'] = share
    published = row.get('published')
    if isinstance(published, str) and STAMP.fullmatch(published):
        out['published'] = published
    notes = _text(row.get('notes'), 500)   # the newest version's notes, one line (registry-v1 dd3f5f01cc)
    if notes:
        out['notes'] = notes
    usage = plugin_usage.listed(plugin_id, row)   # how to use it, in the author's words
    if usage:
        out['usage'] = usage
    if row.get('fonts') and plugin_registry.fonts_problem(row['fonts']) is None:
        out['fonts'] = row['fonts']
    compat = _compat(row)
    if compat:
        out['compat'] = compat
    base = row.get('based_on')
    if isinstance(base, str) and plugin_registry_id(base):
        out['based_on'] = made_from(base, plugins)
    port = row.get('port')
    if (isinstance(port, dict) and isinstance(port.get('repository'), str) and GITHUB_REPO.fullmatch(port['repository'])
            and isinstance(port.get('porter'), str) and plugin_registry_login(port['porter'])):
        out['ported_from'] = ported(port['repository'], port['porter'])
    return out


def plugin_registry_login(value):
    from . import plugin_registry
    return bool(plugin_registry.LOGIN.fullmatch(value))


def made_from(plugin_id, plugins=None):
    """{id, name, author} of the plugin another one was made from, as the list has it (plugins: its rows; None: read here)."""
    plugins = _kept() if plugins is None else plugins
    parent = plugins.get(plugin_id) if isinstance(plugins, dict) and isinstance(plugins.get(plugin_id), dict) else {}
    return dict(id=plugin_id, name=_text(parent.get('name'), 80) or plugin_id, author=_text(parent.get('author'), 39) or plugin_id.split('/', 1)[0])


def ported(repository, porter):
    """{repository, name, author, porter}: the project a plugin was made from, its owner, and who made the port (None: not known yet)."""
    name = repository[len('https://github.com/'):]
    return dict(repository=repository, name=name, author=name.split('/', 1)[0], porter=porter)


def plugin_registry_id(value):
    from . import plugin_registry
    return bool(plugin_registry.ID.fullmatch(value))


def _newer_freevideo(row, freevideo_version):
    """The oldest FreeVideo newer than this one that a version of the plugin runs in ('0.8.0'), or None: then no update helps. A version
    made for an interface this FreeVideo does not have counts only by the FreeVideo it names."""
    from . import plugin_registry
    if freevideo_version is None:
        return None
    have, found = plugin_registry.product(freevideo_version), []
    for version in row.get('versions') if isinstance(row.get('versions'), list) else []:
        wanted = version[1] if isinstance(version, list) and len(version) == 3 else None
        least = max((bound for op, bound in (plugin_registry.parse_range(wanted) or ()) if op == '>='), default=None)
        if least is not None and least > have:
            said = '.'.join(map(str, least))
            if plugin_registry.in_range(said, wanted):
                found.append((least, said))
    return min(found)[1] if found else None


def about(ids):
    """{index_ready, plugins: [{id, name, i18n?, state, freevideo?}]} of the plugins named, for the cards of a canvas that uses them: what the
    signed list as last read here says, never the network. name: None where the list has none. state: 'installed',
    'can_install', 'needs_freevideo' (`freevideo`: the version it needs, or a later one), 'not_compatible' (no update of FreeVideo helps),
    'paused' or 'withdrawn' (the stop switch), 'not_listed'; None while the list was never read (index_ready is false then).
    gone: true for one uninstalled here; `url` too where it came from a GitHub address that the list does not have."""
    from . import plugin_github, plugin_install, plugin_registry, plugin_row_actions, plugin_stop
    uninstalled = plugin_row_actions.gone()
    kept = _kept() if plugin_stop.index_ready() else None
    installed = {m['id'] for _, m, _ in plugin_host.here() if m is not None and not plugin_host.is_available(m['id'])}
    try:
        freevideo_version = plugin_registry.current_product_version()
        plugin_registry.product(freevideo_version)
    except Exception:   # noqa: BLE001 - a source checkout without a product version: every range fits (catalog)
        freevideo_version = None
    out = []
    for plugin_id in dict.fromkeys(i for i in ids if isinstance(i, str) and plugin_registry.ID.fullmatch(i)):
        row = (kept or {}).get(plugin_id)
        row = row if isinstance(row, dict) else None
        said = dict(id=plugin_id, name=_text(row.get('name'), 80) if row else None, **listed_words(row and row.get('i18n')))
        if plugin_id in installed:
            state = 'installed'
        elif plugin_host.is_available(plugin_id):      # FreeVideo's own, already here: needs no list
            state = 'can_install'
        else:
            state = plugin_install.stop_reason(plugin_id)
            if state is None and kept is not None:
                state = 'not_listed' if row is None else 'can_install'
                here = _here(plugin_id, row, (), freevideo_version) if row else None
                if here:
                    needs = _newer_freevideo(row, freevideo_version) if here == 'incompatible' else None
                    state = 'needs_freevideo' if needs else 'not_compatible'
                    said.update(dict(freevideo=needs) if needs else {})
        was = uninstalled.get(plugin_id) if state != 'installed' else None
        if was:
            said.update(name=said['name'] or _text(was.get('name'), 80), gone=True)
            if row is None and state in ('not_listed', None):
                with contextlib.suppress(plugin_github.Refused):
                    plugin_github.parse(was.get('url'))
                    said['url'] = was['url']
        out.append(dict(said, state=state))
    return dict(index_ready=kept is not None, plugins=out)


def _brings(row):
    """What it adds and how many of each (plugin_adds), and the plugins installed with it (plugin_needs), where the list says so."""
    from . import plugin_adds, plugin_registry
    adds, needs, holds = row.get('adds'), row.get('needs'), row.get('holds')
    return dict(dict(adds=adds) if plugin_adds.problem_of(adds) is None else {}, **(dict(holds=holds) if plugin_adds.holds_problem(holds, adds) is None else {}),
                **(dict(needs=needs) if isinstance(needs, list) and needs and all(isinstance(one, str) and plugin_registry.ID.fullmatch(one) for one in needs) else {}))


def catalog(*, now=None):
    from . import plugin_registry, plugin_stop
    now = time.time() if now is None else now
    ready, paused = plugin_stop.index_ready(), plugin_stop.paused()
    plugins = _kept() if ready else None
    # The stop switch for every third-party plugin: Discover says the list is coming soon, as before any read.
    if paused or not plugins:
        return dict(index_ready=bool(ready and plugins is not None and not paused), paused=paused, entries=[])
    stopped = set(plugin_stop.switch()['plugins'])
    installed = {m['id'] for _, m, _ in plugin_host.here() if m is not None}
    try:
        freevideo_version = plugin_registry.current_product_version()
        plugin_registry.in_range(freevideo_version, None)
    except Exception:   # noqa: BLE001 - a build without a product version (a source checkout): every range fits
        freevideo_version = None
    entries = []
    for plugin_id, told in _told(plugins).items():
        if plugin_id in stopped:
            continue
        row = plugins[plugin_id]
        entries.append(dict(told, fresh=_fresh(row, now), **_readme_of(plugin_id, row), **_stands(_here(plugin_id, row, installed, freevideo_version)),
                            **(dict(preview='/freevideo/plugins/catalog/%s/preview' % plugin_id) if plugin_id.startswith('freevideo/') and _official_picture(plugin_id) else {})))
    entries.sort(key=lambda e: e['id'])
    entries.sort(key=lambda e: e['updated'] or '', reverse=True)
    return dict(index_ready=True, paused=False, entries=entries)


_sent = {}      # the plugins folder -> (what the answer was made of, its bytes, their ETag)
_sending = threading.Lock()
SENT_SECONDS = 600      # what goes by the clock (`fresh`) is looked at again after so long


def sent():
    """(the bytes of `catalog`'s answer, their ETag): with thousands of plugins it takes half a second to put together, and is the same
    each time the page is opened until the list, the stop switch, what is installed or what is known of a README changes. None while
    there is no list to show."""
    from . import plugin_readme, plugin_registry, plugin_stop
    plugins = _kept()
    if not plugins or plugin_stop.paused() or not plugin_stop.index_ready():
        return None
    try:
        version = plugin_registry.current_product_version()
    except Exception:   # noqa: BLE001 - as in catalog
        version = None
    place = str(_path())
    of = (_lists[place][0], frozenset(plugin_stop.switch()['plugins']), frozenset(m['id'] for _, m, _ in plugin_host.here() if m is not None),
          version, plugin_readme.how_many_have_none(), int(time.time() // SENT_SECONDS))
    with _sending:
        known = _sent.get(place)
        if known is None or known[0] != (of, plugin_host.engine_packages_said()):
            value = catalog()
            if not value['entries']:
                return None
            data = json.dumps(value).encode('utf-8')
            known = _sent[place] = ((of, plugin_host.engine_packages_said()), data, '"%s"' % hashlib.sha256(data).hexdigest()[:32])
        return known[1:]
