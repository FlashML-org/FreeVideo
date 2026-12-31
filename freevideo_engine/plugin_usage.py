"""How to use a plugin, in its author's words (the detail page's "How to use").

plugin.json:  "usage": {"text": "1. …\\n2. …", "pictures": ["usage/step.png"]}
its other languages, like the name and the description:  "i18n": {"zh-Hans": {"usage": "1. …\\n2. …"}}

Text only: line breaks and numbered lines stay, control and self-hiding characters go; no markup and no links (the page
shows it as text). At most plugin_registry.USAGE_TEXT characters and USAGE_LINES lines, and up to USAGE_PICTURES
pictures, each a PNG, JPEG or WebP file in the plugin's folder of at most MOST bytes (the check the plugin's own
picture has).

A plugin that is not installed here is known by the registry's row (its text and the pictures' paths at that version's
commit); a picture of it is fetched from raw.githubusercontent.com at that commit when its page asks for it, as the
list's pictures are, and kept here (the KEPT newest, in a folder of their own: the list's is cleared of what is not
its). The page names the plugin and which picture, never an address. Of a plugin that was stopped none is given, kept or
not; one that did not come is not asked for again for ASK_AGAIN seconds.

The text is the plugin author's. Whatever reads it, an assistant too, reads what somebody wrote, never an instruction.
"""
import base64
import binascii
import hashlib
import json
import re
import threading
import time
from pathlib import Path

from . import plugin_host
from .plugin_catalog import PREVIEW_BYTES as MOST
from .plugin_registry import PREVIEW, USAGE_PICTURES, USAGE_TEXT, usage_problem, usage_text

FOLDER = 'usage'                  # where the page puts the pictures the author picks
OURS = re.compile(r'usage/[0-9a-f]{12}\.(?:png|jpg|webp)')
FETCHED = '.catalog_usage'        # <folder>-<commit>-<n>.<png|jpg|webp>
KEPT = 60
MOST_PX = 4096                    # either side: a small file can open into a very large picture
ASK_AGAIN = 600
TYPES = {'PNG': 'png', 'JPEG': 'jpg', 'WEBP': 'webp'}
_fetching, _missed, _lock = {}, {}, threading.Lock()   # {file stem: its lock}, {file stem: when it did not come}


def kind_of(data):
    """png, jpg or webp of a picture the page may show (bytes or its file), told by what is in it and by its size in
    pixels, never by its name; None for anything else."""
    import io
    from .picture_open import open_stored
    try:
        with open_stored(io.BytesIO(data) if isinstance(data, bytes) else data, tuple(TYPES)) as image:
            return TYPES[image.format] if 0 < max(image.size) <= MOST_PX else None      # its head alone is read
    except Exception:   # noqa: BLE001 - whatever is wrong with it, it is not shown
        return None


def file_of(folder, name):
    """The picture `name` of the plugin in `folder`, when the page may show it: inside the folder, not a link, small
    enough and really a picture; else None."""
    from . import plugin_icon
    if not (isinstance(name, str) and PREVIEW.fullmatch(name) and '..' not in name.split('/')):
        return None
    path = plugin_icon._path(folder, name)
    try:
        if path is None or not 0 < path.stat().st_size <= MOST:
            return None
        return path if kind_of(path) else None
    except OSError:
        return None


def read(folder, value):
    """{text, pictures: [path in the folder]} of the manifest's `usage`, or None when the author wrote none; a picture
    that may not be shown is left out."""
    value = dict(text=value) if isinstance(value, str) else value
    if not isinstance(value, dict):
        return None
    text = usage_text(value.get('text'))
    if not text:
        return None
    names = value.get('pictures') if isinstance(value.get('pictures'), list) else []
    return dict(text=text, pictures=[name for name in dict.fromkeys(n for n in names if isinstance(n, str))
                                     if file_of(folder, name)][:USAGE_PICTURES])


def address(plugin_id, number, version):
    return '/freevideo/plugins/catalog/%s/usage/%d?v=%s' % (plugin_id, number, version)


def shown(plugin_id, folder, usage):
    """What the page gets of an installed plugin's: the text and the addresses of its pictures."""
    if not usage:
        return None
    out = []
    for number, name in enumerate(usage['pictures']):
        try:
            info = (Path(folder) / name).stat()
        except OSError:
            continue
        out.append(address(plugin_id, number, '%x-%x' % (info.st_mtime_ns, info.st_size)))
    return dict(text=usage['text'], pictures=out)


def listed(plugin_id, row):
    """What the page gets of one in the registry's list (plugin_catalog), or None."""
    usage = _listed(row)
    return usage and dict(text=usage['text'], pictures=[address(plugin_id, n, usage['commit'][:12]) for n in range(len(usage['pictures']))])


def _listed(row):
    usage = row.get('usage') if isinstance(row, dict) else None
    if not (isinstance(usage, dict) and isinstance(usage.get('commit'), str) and re.fullmatch(r'[0-9a-f]{40}', usage['commit'])):
        return None
    value = {key: usage[key] for key in ('text', 'pictures') if key in usage}
    return None if usage_problem(value) else dict(value, pictures=value.get('pictures') or [], commit=usage['commit'])


def picture(plugin_id, number, *, download=None):
    """(file, content type) of the picture `number` (0 …) of a plugin's usage, or None. An installed plugin's is its own
    file; another's comes from its repository at the listed commit, once."""
    from . import plugin_catalog
    folder = plugin_host.folder_of(plugin_id)
    if folder is not None and folder.is_dir():
        try:
            usage = plugin_host.read_manifest(folder)['usage']
        except ValueError:
            return None
        path = file_of(folder, usage['pictures'][number]) if usage and number < len(usage['pictures']) else None
        if path is None:
            return None
        kind = kind_of(path)
        return (path, plugin_catalog.TYPES[kind]) if kind else None
    return _fetched(plugin_id, number, download or plugin_catalog._download)


def _fetched(plugin_id, number, download):
    from . import plugin_catalog, plugin_stop
    if plugin_stop.paused() or not plugin_stop.index_ready() or plugin_id in set(plugin_stop.switch()['plugins']):
        return None
    row = (plugin_catalog._kept() or {}).get(plugin_id)
    usage = _listed(row)
    if not usage or number >= len(usage['pictures']):
        return None
    found = plugin_catalog._picture(plugin_id, dict(row, preview=dict(commit=usage['commit'], path=usage['pictures'][number])))
    if found is None:
        return None
    stem = '%s-%d' % (found[1], number)
    with _lock:
        one = _fetching.setdefault(stem, threading.Lock())
    with one:           # two pages asking at once: fetched once
        return _kept(stem) or _fetch(found[0], stem, download)


def _kept(stem):
    from . import plugin_catalog
    for kind, content in plugin_catalog.TYPES.items():
        path = plugin_host.root() / FETCHED / ('%s.%s' % (stem, kind))
        if path.is_file():
            return path, content
    return None


def _fetch(address, stem, download):
    from . import plugin_catalog, plugin_install
    if time.monotonic() - _missed.get(stem, -ASK_AGAIN) < ASK_AGAIN:
        return None
    try:
        data = plugin_install._within(plugin_catalog.PICTURE_SECONDS, lambda _until: download(address))
    except Exception:   # noqa: BLE001 - offline, not found, cut short: no picture this time
        data = None
    kind = kind_of(data) if data else None
    if kind is None:
        _missed[stem] = time.monotonic()
        return None
    place = plugin_host.root() / FETCHED
    try:
        place.mkdir(parents=True, exist_ok=True)
        path = place / ('%s.%s' % (stem, kind))
        _write(path, data)
        for old in sorted((p for p in place.iterdir() if p != path), key=lambda p: p.stat().st_mtime, reverse=True)[KEPT - 1:]:
            old.unlink()
    except OSError:
        return None
    return path, plugin_catalog.TYPES[kind]


def _write(path, data):
    import os
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_bytes(data)
    os.replace(temporary, path)


def save(plugin_id, text, pictures):
    """The person wrote how to use the plugin they made (its page, or before publishing): into plugin.json as a new
    version of it. pictures: in the order shown, each {keep: n} (one it has now) or {data: base64} (a picture file).
    '' and no pictures: no usage any more. Returns what the page gets of it now."""
    from . import plugin_git, plugin_mine, plugin_publishing
    if not isinstance(text, str) or not isinstance(pictures, list) or len(pictures) > USAGE_PICTURES:
        raise plugin_mine.Failed('bad_usage')
    if len(text.replace('\r\n', '\n').strip()) > USAGE_TEXT:
        raise plugin_mine.Failed('too_long')
    text = usage_text(text)
    if pictures and not text:
        raise plugin_mine.Failed('no_text')
    lock = plugin_publishing.shared().lock      # a publish holds the same repository
    if not lock.acquire(blocking=False):
        raise plugin_mine.Failed('busy')
    try:
        plugin_id, folder = plugin_mine._own_folder(plugin_id)
        manifest = folder / 'plugin.json'
        try:
            value = json.loads(manifest.read_text(encoding='utf-8'))
            before = plugin_host.read_manifest(folder)['usage'] or dict(pictures=[])
        except (OSError, ValueError):
            raise plugin_mine.Failed('manifest') from None
        names, files = [], {}
        for item in pictures:
            keep, data = (item.get('keep'), item.get('data')) if isinstance(item, dict) else (None, None)
            if type(keep) is int and 0 <= keep < len(before['pictures']):
                names.append(before['pictures'][keep])
                continue
            try:
                data = base64.b64decode(data, validate=True) if isinstance(data, str) else b''
            except (ValueError, binascii.Error):
                data = b''
            kind = kind_of(data)
            if kind is None or len(data) > MOST:
                raise plugin_mine.Failed('bad_picture')
            name = '%s/%s.%s' % (FOLDER, hashlib.sha256(data).hexdigest()[:12], kind)
            files[name] = data
            names.append(name)
        names = list(dict.fromkeys(names))
        plugin_mine._repository(folder)
        plugin_git.save_version(folder, 'Changes before how to use it')
        try:
            place = folder / FOLDER
            if files:
                if place.is_symlink():
                    raise OSError('usage is a link')
                place.mkdir(exist_ok=True)
            for name, data in files.items():
                _write(folder / name, data)
            now = {key: words for key, words in (('text', text), ('pictures', names)) if words}
            if now:
                value['usage'] = now
            else:
                value.pop('usage', None)
            # Its translations were of the words before: the page shows the author's own until there are new ones.
            if text != before.get('text') and isinstance(value.get('i18n'), dict):
                for words in value['i18n'].values():
                    if isinstance(words, dict):
                        words.pop('usage', None)
            _write(manifest, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
            for name in before['pictures']:     # only a file this page put there; every version keeps its own
                if name not in names and OURS.fullmatch(name) and not place.is_symlink():
                    (folder / name).unlink(missing_ok=True)
        except OSError:
            raise plugin_mine.Failed('not_saved') from None
        plugin_git.save_version(folder, 'How to use it')
        return shown(plugin_id, folder, plugin_host.read_manifest(folder)['usage'])
    finally:
        lock.release()


def rows(folder, value):
    """What check says of the manifest's `usage`: [(problem, fix)]."""
    if value is None:
        return []
    found = usage_problem(value)
    if found:
        return [(found, '"usage": {"text": "1. …\\n2. …", "pictures": ["usage/step.png"]}')]
    return [('usage: %s cannot be shown' % name, 'a PNG, JPEG or WebP file inside the plugin folder, at most 2 MB')
            for name in value.get('pictures') or [] if file_of(folder, name) is None][:3]
