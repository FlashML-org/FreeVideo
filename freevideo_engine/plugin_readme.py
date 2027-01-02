"""The README of a plugin's repository, for its page here (internal). The page draws the text; here it is found, fetched and kept.

GET <readme>?lang=zh-Hans: {text, lang, links, pictures: {"docs/a.png": {src, width?, height?}}}; 404 there is none, 503 it cannot be read
now. <readme> is the address a plugin's row carries (`address`, `seen`), one each for a plugin of the list, an installed one and one whose
GitHub address was just looked at.

Everything in a repository is its author's, so none of it is trusted:
- Only the commit the plugin has is read, never a branch, and only from raw.githubusercontent.com and GitHub's list of that commit's files.
  An address in the text is never followed: a picture is shown only when it is a file of that repository at that commit.
- A picture is a PNG, JPEG, WebP or GIF by what is in it, no larger than PICTURE_BYTES and MOST_PX; no SVG, which can hold a program.
- The text goes to the page as text, at most TEXT_BYTES of whole lines.
Each file is fetched once and kept (KEPT): a commit names its files' contents, so what is here stays right, and shows offline.

Which README: in the folder of the plugin's code (engine.entry), then in the plugin's own folder, then in the repository's; in each, the one in
the page's language (README.zh-CN.md, docs/zh-CN/README.md), else README.md. With neither in any of them, one in another language."""
import contextlib
import hashlib
import json
import os
import posixpath
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import plugin_host

KEPT = '.catalog_readme'              # <hash of owner/repository/commit>/: files.json, seen.json and the files fetched
KEPT_REPOSITORIES, KEPT_BYTES = 40, 300_000_000
TEXT_BYTES, READ_BYTES = 256 * 1024, 2_000_000
LIST_BYTES = 8_000_000
PICTURE_BYTES, MOST_PX, MOST_PIXELS = 12_000_000, 16384, 60_000_000
HEAD_BYTES = 65536                    # a picture's size in pixels is in its first bytes
PICTURES = 60
ANSWER_SECONDS = 4.5                  # the page waits for the text before it draws
PICTURE_SECONDS, ASK_SECONDS = 30, 4
TYPES = {'PNG': 'image/png', 'JPEG': 'image/jpeg', 'WEBP': 'image/webp', 'GIF': 'image/gif'}
RAW, LIST = 'https://raw.githubusercontent.com/%s/%s/%s/%s', 'https://api.github.com/repos/%s/%s/git/trees/%s?recursive=1'
PICTURE_NAME = re.compile(r'\.(?:png|jpe?g|gif|webp)$', re.I)
README_NAME = re.compile(r'readme(?:[._-]([a-z]{2}(?:[_-][a-z0-9]{2,4})?))?\.md', re.I)
LANGUAGE = re.compile(r'[a-z]{2}(?:-[a-z0-9]{2,4})?', re.I)
SIMPLIFIED, TRADITIONAL = ('zh-cn', 'zh-hans', 'zh', 'cn'), ('zh-tw', 'zh-hant', 'zh-hk', 'tw')
CODES = {'zh-hans': SIMPLIFIED, 'zh-hant': TRADITIONAL + SIMPLIFIED, 'en': ('en', 'en-us'), 'pt-br': ('pt-br', 'pt')}
WRITTEN = {'cn': 'zh-CN', 'tw': 'zh-TW', 'zh-hans': 'zh-Hans', 'zh-hant': 'zh-Hant'}
UNSEEN = re.compile('[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]')     # controls, and the signs that turn the writing round
# Pictures in the text: ![a](path "title"), ![a][id] with [id]: path, <img src="path">, <source srcset="path 2x">.
INLINE = re.compile(r'!\[[^\]\n]{0,300}\]\(\s{0,4}(?:<([^<>\n]{1,500})>|([^\s()<>]{1,500}))')
NAMED = re.compile(r'^ {0,3}\[[^\]\n]{1,200}\]:[ \t]{0,8}<?([^\s<>]{1,500})>?', re.M)
TAG = re.compile(r'<(?:img|source)\b[^<>]{0,2000}>', re.I)
ATTRIBUTE = re.compile(r'\b(?:src|srcset)\s{0,4}=\s{0,4}(?:"([^"]{1,500})"|\'([^\']{1,500})\')', re.I)

_lock, _locks = threading.Lock(), {}
_none = set()                         # the places known to have no README
_seen = OrderedDict()                 # {key: (place, icon)} of the GitHub addresses looked at last
SEEN = 24


class Away(Exception):
    """It cannot be read now: GitHub was not reached, or said to ask later."""


# ---------------------------------------------------------------- where a plugin's files are

class Repository:
    """A repository at one commit. `folder`: the plugin's in it, '' for its top."""
    def __init__(self, owner, repo, commit, folder=''):
        self.owner, self.repo, self.commit, self.folder = owner, repo, commit, folder
        self.key = hashlib.sha256('\n'.join((owner.lower(), repo.lower(), commit, folder)).encode()).hexdigest()[:24]
        self.home = plugin_host.root() / KEPT / hashlib.sha256('\n'.join((owner.lower(), repo.lower(), commit)).encode()).hexdigest()[:24]

    def links(self, folder):
        return 'https://github.com/%s/%s/blob/%s/%s' % (self.owner, self.repo, self.commit, urllib.parse.quote(folder + '/' if folder else ''))

    def files(self):
        """{path: size} of its READMEs and pictures, or None when GitHub's list did not come (each name is then tried)."""
        kept = _json(self.home / 'files.json')
        if isinstance(kept, dict):
            return kept
        try:
            value = json.loads(_get(LIST % (self.owner, self.repo, self.commit), LIST_BYTES, moved=True))
            rows = value['tree'] if value.get('truncated') is False else None
            files = None if rows is None else {
                row['path']: row['size'] for row in rows
                if isinstance(row, dict) and row.get('type') == 'blob' and row.get('mode') != '120000' and isinstance(row.get('path'), str)
                and type(row.get('size')) is int and (PICTURE_NAME.search(row['path']) or _readme(row['path']))}
        except (Away, FileNotFoundError, ValueError, KeyError, TypeError, AttributeError):
            files = None
        if files is not None:
            _keep(self.home / 'files.json', json.dumps(files).encode())
        return files

    def read(self, path, most, *, head=False, seconds=ASK_SECONDS):
        """The file's bytes (its first ones with `head`, which are not kept). FileNotFoundError, Away."""
        kept = self.home / hashlib.sha256(path.encode()).hexdigest()[:32]
        with contextlib.suppress(OSError):
            data = kept.read_bytes()
            return data[:HEAD_BYTES] if head else data
        data = _get(RAW % (self.owner, self.repo, self.commit, urllib.parse.quote(path)), HEAD_BYTES if head else most, head=head, seconds=seconds)
        if not head:
            _keep(kept, data)
        return data


class Folder:
    """A plugin that is only here: one made on this computer, or put in from a file."""
    def __init__(self, folder):
        self.top, self.folder, self.home, self.key = Path(folder), '', None, str(folder)

    def links(self, folder):
        return None

    def files(self):
        out = {}
        for where, folders, names in os.walk(self.top):
            base = Path(where).relative_to(self.top).as_posix()
            folders[:] = [] if base.count('/') > 4 else [name for name in folders if not name.startswith('.') and name not in ('node_modules', '__pycache__')]
            for name in names:
                path = name if base == '.' else base + '/' + name
                if PICTURE_NAME.search(name) or _readme(path):
                    with contextlib.suppress(OSError):
                        out[path] = (Path(where) / name).stat().st_size
            if len(out) > 5000:
                break
        return out

    def read(self, path, most, *, head=False, seconds=None):
        from . import plugin_icon
        found = plugin_icon._path(self.top, path)      # inside the folder, and no link
        if found is None:
            raise FileNotFoundError(path)
        try:
            with open(found, 'rb') as file:
                data = file.read(HEAD_BYTES if head else most + 1)
        except OSError:
            raise Away from None
        if len(data) > most:
            raise FileNotFoundError(path)
        return data


class _SameHost(urllib.request.HTTPRedirectHandler):
    """A repository that was renamed answers with another address on the same host; nothing else is followed."""
    max_redirections = 3

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if (new.scheme, new.netloc) != ('https', old.netloc):
            raise urllib.error.URLError('redirect refused')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _get(address, most, *, head=False, moved=False, seconds=ASK_SECONDS):
    """Up to `most` bytes at an address of GitHub's. FileNotFoundError: it has none, or a larger one. Away: no answer now."""
    from . import plugin_catalog, plugin_install

    def work(until):
        opener = urllib.request.build_opener(_SameHost if moved else plugin_catalog._NoRedirect)
        request = urllib.request.Request(address, headers={'User-Agent': 'FreeVideo', **({'Range': 'bytes=0-%d' % (most - 1)} if head else {})})
        with opener.open(request, timeout=seconds) as answer:
            parts, size = [], 0
            while size <= most and (part := answer.read1(min(1 << 18, most + 1 - size))):
                parts.append(part)
                size += len(part)
                if time.monotonic() > until:
                    raise TimeoutError
            return b''.join(parts)
    try:
        data = plugin_install._within(seconds, work)
    except urllib.error.HTTPError as error:
        raise (FileNotFoundError if error.code in (404, 410) else Away)(address) from None
    except Exception:   # noqa: BLE001 - offline, cut short, a broken answer
        raise Away(address) from None
    if len(data) > most:
        if head:
            return data[:most]
        raise FileNotFoundError(address)
    return data


# ---------------------------------------------------------------- what is kept

def _json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def _keep(path, data):
    """Best effort: with the disk full it is fetched again the next time."""
    with contextlib.suppress(OSError):
        new = not path.parent.is_dir()
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name('%s.%d.part' % (path.name, threading.get_ident()))
        part.write_bytes(data)
        os.replace(part, path)
        if new or len(data) > HEAD_BYTES:
            _make_room(path.parent)


def _make_room(now):
    """The repositories read last stay; only folders this module made are looked at."""
    rows = []
    for folder in (plugin_host.root() / KEPT).iterdir():
        if re.fullmatch(r'[0-9a-f]{24}', folder.name) and folder.is_dir() and not folder.is_symlink():
            sizes = [one.stat() for one in folder.iterdir()]
            rows.append((folder == now, max((one.st_mtime for one in sizes), default=0), sum(one.st_size for one in sizes), folder))
    total = 0
    for number, (_, _, size, folder) in enumerate(sorted(rows, reverse=True)):
        total += size
        if number and (number >= KEPT_REPOSITORIES or total > KEPT_BYTES):
            shutil.rmtree(folder, ignore_errors=True)


# ---------------------------------------------------------------- which one

def _readme(path):
    """Whether this path may be a README this module picks."""
    return README_NAME.fullmatch(path.rsplit('/', 1)[-1]) is not None


def _codes(lang):
    lang = str(lang or 'en').lower().replace('_', '-')
    return CODES.get(lang) or ((lang.split('-')[0],) if LANGUAGE.fullmatch(lang) else ())


def _named(code):
    """A language code as a page writes it."""
    language, _, region = code.replace('_', '-').partition('-')
    return WRITTEN.get(code.lower().replace('_', '-')) or (language.lower() + ('-' + region.upper() if region else ''))


def _join(*parts):
    return '/'.join(part for part in parts if part)


def pick(files, folders, lang):
    """(path, its language or None) of the README to show among `files`, or None."""
    wanted, others = _codes(lang), []
    for folder in folders:
        said, plain = {}, None
        for place in (_join(folder, 'docs'), folder):          # the folder's own name for a language wins over the one in docs
            for path in sorted(files):
                head, _, name = path.rpartition('/')
                match = README_NAME.fullmatch(name)
                if match is None:
                    continue
                if head == place and match.group(1):
                    said[match.group(1).lower().replace('_', '-')] = path
                elif head == place:
                    plain = path
                elif place != folder and match.group(1) is None and head.rpartition('/')[0] == place and LANGUAGE.fullmatch(code := head.rpartition('/')[2].replace('_', '-')):
                    said[code.lower()] = path
        for code in wanted:
            found = said.get(code) or next((said[one] for one in sorted(said) if one.startswith(code + '-') and code not in ('zh', 'cn', 'tw')), None)
            if found:
                return found, _named(next(one for one in said if said[one] == found))
        if plain:
            return plain, None
        others += [(said[code], _named(code)) for code in sorted(said, key=lambda code: (not code.startswith('en'), code))]
    return others[0] if others else None


def _tried(place, folders, lang):
    """The same without GitHub's list: the usual names, each asked for, at once."""
    names = [(_join(folder, form % _named(code)), _named(code)) for folder in folders for code in _codes(lang)[:4] for form in ('README.%s.md', 'README_%s.md')]
    names += [(_join(folder, 'README.md'), None) for folder in folders]
    order = {folder: number for number, folder in enumerate(folders)}
    names.sort(key=lambda row: order.get(row[0].rpartition('/')[0], 0))      # each folder whole before the next one

    def ask(row):
        try:
            place.read(row[0], READ_BYTES)
            return True
        except FileNotFoundError:
            return False
        except Away:
            return None
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(ask, names))
    if None in answers and True not in answers:
        raise Away
    return next((row for row, answer in zip(names, answers) if answer), None)


def _folders(place):
    """Where to look, in order."""
    try:
        value = json.loads(place.read(_join(place.folder, 'plugin.json'), 256 * 1024).decode('utf-8'))
        entry = value.get('engine', {}).get('entry')
    except (FileNotFoundError, ValueError, AttributeError, RecursionError):      # the last: lists in lists without end
        entry = None
    code = entry.replace('\\', '/').rpartition('/')[0] if isinstance(entry, str) else ''
    code = '' if code.startswith('/') or '..' in code.split('/') else code.strip('/')
    return list(dict.fromkeys((_join(place.folder, code), place.folder, '')))


# ---------------------------------------------------------------- the pictures it names

def named_pictures(text, place, folder):
    """{as the text writes it: path in the repository} of the pictures of the same repository."""
    said = [a or b for a, b in INLINE.findall(text)] + NAMED.findall(text)
    for tag in TAG.findall(text):
        said += [(a or b).strip().split(',')[0].strip().split(' ')[0] for a, b in ATTRIBUTE.findall(tag)]
    out = {}
    for written in said:
        path = _inside(written, place, folder)
        if path:
            out[urllib.parse.unquote(written[2:] if written.startswith('./') else written) if '://' not in written else written] = path
        if len(out) >= PICTURES:
            break
    return out


def _inside(written, place, folder):
    """The path in the repository of a picture's address in the text, or None for any other place."""
    try:
        parts = urllib.parse.urlsplit(written.replace('&amp;', '&'))
    except ValueError:
        return None
    path = urllib.parse.unquote(parts.path)
    if parts.scheme or parts.netloc:
        if parts.scheme != 'https' or not isinstance(place, Repository):
            return None
        names = path.strip('/').split('/')
        if [name.lower() for name in names[:2]] != [place.owner.lower(), place.repo.lower()]:
            return None
        if parts.netloc == 'github.com' and names[2:3] in (['blob'], ['raw']):
            names = names[3:]
        elif parts.netloc == 'raw.githubusercontent.com':
            names = names[2:]
        else:
            return None
        path = '/'.join(names[3:] if names[:2] == ['refs', 'heads'] else names[1:])       # behind the branch: the same file at this commit
    elif path.startswith('/'):
        path = path.lstrip('/')
    else:
        path = posixpath.join(folder, path)
    path = posixpath.normpath(path) if path else ''
    return path if PICTURE_NAME.search(path) and not path.startswith(('../', '/')) and len(path) <= 300 and '\\' not in path and not UNSEEN.search(path) else None


def size_of(data):
    """(width, height) by a picture's first bytes, None where they do not say, False when it is none that is shown."""
    import io
    if data[:8] == b'\x89PNG\r\n\x1a\n' and data[12:16] == b'IHDR':
        return int.from_bytes(data[16:20], 'big'), int.from_bytes(data[20:24], 'big')
    if data[:6] in (b'GIF87a', b'GIF89a'):
        return int.from_bytes(data[6:8], 'little'), int.from_bytes(data[8:10], 'little')
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP' and len(data) > 30:
        kind = data[12:16]
        if kind == b'VP8X':
            return int.from_bytes(data[24:27], 'little') + 1, int.from_bytes(data[27:30], 'little') + 1
        if kind == b'VP8L':
            bits = int.from_bytes(data[21:25], 'little')
            return (bits & 0x3fff) + 1, (bits >> 14 & 0x3fff) + 1
        return int.from_bytes(data[26:28], 'little') & 0x3fff, int.from_bytes(data[28:30], 'little') & 0x3fff
    if data[:3] == b'\xff\xd8\xff':
        from .picture_open import open_stored
        try:
            with open_stored(io.BytesIO(data), ('JPEG',)) as image:       # its head alone is read
                turned = image.getexif().get(0x0112) in (5, 6, 7, 8)
                return image.size[::-1] if turned else image.size
        except Exception:   # noqa: BLE001 - the size is further in
            return None
    return False


def _fits(size):
    return size and 0 < min(size) and max(size) <= MOST_PX and size[0] * size[1] <= MOST_PIXELS


def _pictures(place, text, folder, files, address, until):
    """{as written: {src, width?, height?}} of the pictures that can be shown."""
    named = {written: path for written, path in named_pictures(text, place, folder).items()
             if files is None or 0 < files.get(path, 0) <= PICTURE_BYTES}
    record = place.home and place.home / 'seen.json'
    known = (_json(record) if record else None) or {}
    missing = [path for path in dict.fromkeys(named.values()) if known.get(path) in (None, [])]

    def look(path):
        left = until - time.monotonic()
        if left <= 0:
            return path, None
        try:
            return path, size_of(place.read(path, PICTURE_BYTES, head=True, seconds=min(left, ASK_SECONDS)))
        except FileNotFoundError:
            return path, False
        except Away:
            return path, None
    if missing:
        with ThreadPoolExecutor(8) as pool:
            found = dict(pool.map(look, missing))
        # A size not told is asked for again the next time; the picture itself may be shown.
        known.update({path: False if size is False or size and not _fits(size) else list(size or ()) for path, size in found.items()})
        if record:
            _keep(record, json.dumps(known).encode())
    return {written: dict(src='%s/picture?path=%s' % (address, urllib.parse.quote(path, safe='')), **(dict(width=known[path][0], height=known[path][1]) if known[path] else {}))
            for written, path in named.items() if known.get(path) is not False}


# ---------------------------------------------------------------- what the routes ask

def _busy(key):
    with _lock:
        return _locks.setdefault(key, threading.Lock())


def read(place, lang, address):
    """The page's answer, or None when there is no README. Away when it cannot be read now."""
    from . import plugin_install
    if place is None or place.key in _none:
        return None

    def work(until):
        with _busy(str(place.home or place.key)):       # asked by two pages at once: fetched once, and two plugins of a repository share what is kept
            folders, files = _folders(place), place.files()
            found = _tried(place, folders, lang) if files is None else pick(files, folders, lang)
            if found is None:
                if files is not None and place.home:
                    _none.add(place.key)
                return None
            path, said = found
            text = _text(place.read(path, READ_BYTES))
            folder = path.rpartition('/')[0]
            return dict(text=text, lang=said, links=place.links(folder), pictures=_pictures(place, text, folder, files, address, until - .5))
    try:
        return plugin_install._within(ANSWER_SECONDS, work)
    except FileNotFoundError:
        return None
    except TimeoutError:      # what came meanwhile is kept: the next time it is here
        raise Away from None


def _text(data):
    text = UNSEEN.sub('', data[:TEXT_BYTES + 1].decode('utf-8-sig', 'ignore').replace('\r\n', '\n'))
    return text.rpartition('\n')[0] if len(data) > TEXT_BYTES else text


def picture(place, path):
    """(bytes, content type) of a picture the README names, or None. Away when it cannot be read now."""
    if place is None or not isinstance(path, str) or _inside(urllib.parse.quote(path), place, '') != path:
        return None
    if place.home:
        named = _json(place.home / 'seen.json') or {}
        if named.get(path, False) is False:       # only what a README here named is ever asked for
            return None
    with _busy(place.key + path):
        try:
            data = place.read(path, PICTURE_BYTES, seconds=PICTURE_SECONDS)
        except FileNotFoundError:
            return None
    kind = _kind(data)
    return (data, TYPES[kind]) if kind else None


def _kind(data):
    import io
    from .picture_open import open_stored
    try:
        with open_stored(io.BytesIO(data), tuple(TYPES)) as image:
            return image.format if image.format in TYPES and _fits(image.size) else None      # its head alone is read
    except Exception:   # noqa: BLE001 - whatever is wrong with it, it is not shown
        return None


# ---------------------------------------------------------------- the three kinds of plugin

def of_row(row):
    """The place of a plugin of the list: its newest version's commit. None where the list's short row does not name one."""
    from . import plugin_catalog, plugin_registry
    match = plugin_catalog.GITHUB_REPO.fullmatch(row.get('repository')) if isinstance(row, dict) and isinstance(row.get('repository'), str) else None
    if match is None:
        return None
    folder = row.get('folder') if isinstance(row.get('folder'), dict) else {}
    commit = next((one['commit'] for one in (folder, row.get('icon'), row.get('usage'), row.get('preview'))
                   if isinstance(one, dict) and isinstance(one.get('commit'), str) and plugin_catalog.HEX40.fullmatch(one['commit'])), None)
    inside = folder.get('path') or ''
    if commit is None or inside and not (isinstance(inside, str) and plugin_registry.FOLDER_RE.fullmatch(inside)):
        return None
    return Repository(match.group(1), match.group(2), commit, inside)


def _of_entry(plugin_id, version):
    """The same by the plugin's whole signed entry, which names the commit of every version."""
    from . import plugin_catalog, plugin_install
    try:
        entry = plugin_install.index([plugin_id]).get(plugin_id) or {}
    except plugin_install.Refused:
        raise Away from None
    for one in entry.get('versions') or []:
        if one.get('version') == version:
            return of_row(dict(repository=entry.get('repository'), folder=dict(path=entry.get('folder') or '', commit=one.get('commit'))))
    return None


def listed(plugin_id):
    """The place of a plugin of the list, or None: not in it, or stopped."""
    from . import plugin_catalog, plugin_install, plugin_stop
    if not plugin_stop.index_ready() or plugin_install.stop_reason(plugin_id):
        return None
    row = (plugin_catalog._kept() or {}).get(plugin_id)
    if not isinstance(row, dict):
        return None
    return of_row(row) or _of_entry(plugin_id, plugin_catalog._newest(row))


def installed(plugin_id):
    """The place of a plugin that is here: the commit it was made from, or its own folder. None for one of FreeVideo's own, or a stopped one."""
    from . import plugin_catalog, plugin_github, plugin_install, plugin_row_actions
    folder = plugin_host.folder_of(plugin_id)
    if folder is None or not folder.is_dir() or folder.parent == plugin_host.official_root() or plugin_install.stop_reason(plugin_id):
        return None
    source = plugin_row_actions._source_of(plugin_id)
    if source.get('kind') == 'github':
        try:
            owner, repo, _ = plugin_github.parse(source.get('url'))
            _, inside = plugin_github._place_of(source)
            if isinstance(source.get('commit'), str) and plugin_catalog.HEX40.fullmatch(source['commit']):
                return Repository(owner, repo, source['commit'], inside)
        except plugin_install.Refused:
            pass
    elif source.get('kind') == 'registry':
        try:
            version = plugin_host.read_manifest(folder)['version']
            row = (plugin_catalog._kept() or {}).get(plugin_id)
            found = of_row(row) if isinstance(row, dict) and plugin_catalog._newest(row) == version else None
            found = found or _of_entry(plugin_id, version)
            if found:
                return found
        except (Away, ValueError):
            pass
    return Folder(folder)


def how_many_have_none():
    """It only grows while FreeVideo runs: another number, and some row of the list says something else."""
    return len(_none)


def has_none(place):
    """Whether it is already known that there is none, without asking anybody."""
    if isinstance(place, Folder):       # asked for every row of the list: only the folders' names are read
        for folder in _folders(place):
            for where in (place.top / folder, place.top / folder / 'docs'):
                with contextlib.suppress(OSError):
                    if any(_readme(name) for name in os.listdir(where)):
                        return False
        return True
    return place is None or place.key in _none


def remember(place, icon=None):
    """Keep a GitHub address that was just looked at, for its README and its own icon before it is installed; its address here."""
    with _lock:
        _seen.pop(place.key, None)
        _seen[place.key] = (place, icon)
        while len(_seen) > SEEN:
            _seen.popitem(last=False)
    return '/freevideo/plugins/github/seen/' + place.key


def seen(key):
    """(place, icon) kept by `remember`, or (None, None)."""
    with _lock:
        return _seen.get(key, (None, None))
