"""What the page keeps only in its browser, also kept here: one file per key under the engine's own user-data folder.

The folder does not follow the page's address or port, so the page finds its prompts, presets, tags and unsent
editor saves again when the address changes or the browser's site data is cleared. The page stays the owner: it
writes here what it holds and reads back only when it holds nothing (s0-browser-store-mirror).

Each file is {key, rev, sha256, value, updated_at}: ``value`` is the page's stored string as it is, ``sha256`` its
UTF-8 digest, ``rev`` counts the writes (a key never written is rev 0). A write names the rev it read; another rev
is a conflict. Files are written whole (a staging file replaced into place) and only keys on the list below are
taken, each up to its own size.

Prompts are private: the histories here count as records for the private file cleanup, a prompt that only deleted
works had is taken out of them (``forget``), and nothing of a value is ever logged or reported, only keys and error
codes.
"""
import hashlib
import json
import logging
import os
import re
import threading
import time
from pathlib import Path

from .long_paths import io_path

KB, MB = 1024, 1024 * 1024
# The keys the page keeps only in its browser, each with the most it may hold.
KEYS = {
    'freevideo.prompts.history': 2 * MB, 'freevideo.prompts.presets': 2 * MB,
    'freevideo.imageView.prompts': 2 * MB, 'freevideo.imageView.presets': 2 * MB, 'freevideo.imageView.meta': 2 * MB,
    'freevideo.library.tags': MB, 'freevideo.library.picture-favorites': MB,
    'freevideo.subtitle-presets': 256 * KB, 'freevideo.editor.export-settings': 256 * KB,
    'freevideo_lora_recent': 256 * KB, 'freevideo_image_loras': 256 * KB,
    'freevideo.feedback-draft': 64 * KB,
}
# Keys with a part of their own after a fixed start: the editor's unsent saves (one per session), a backup of
# ComfyUI's unsaved workflow tabs, and each saved edit's view (what was typed for it and the parts queued to send).
# Each family holds at most its number of keys (COPIES, or more for small values one per edit).
COPIES = 32
FAMILIES = (
    ('fv-editor-outbox', re.compile(r'fv-editor-outbox(?::[A-Za-z0-9_-]{1,64})?'), 8 * MB, COPIES),
    ('comfy-workflow-draft', re.compile(r'Comfy\.Workflow\.Draft[^\x00-\x1f\x7f]{0,200}'), 8 * MB, COPIES),
    ('fv-editor-view', re.compile(r'fv-editor-view:e-[0-9a-f]{32}'), 256 * KB, 256),
)
# Families whose copies hold typed words anywhere inside them: one with the prompt of a deleted work is removed whole
# (forget), reads as gone while that removal waits, and is not kept when it is sent again.
SCREENED = ('comfy-workflow-draft', 'fv-editor-view')
# The prompt histories, and the presets whose prompts stay in them when a deleted work had them too
# (the page's own rule, prompt_library.js and image_view_prompts.js).
HISTORIES = {'freevideo.prompts.history': 'freevideo.prompts.presets',
             'freevideo.imageView.prompts': 'freevideo.imageView.presets'}
FILE = re.compile(r'[A-Za-z0-9._~-]+\.json')
_LOCKS = {}
# Listing rows by file, with the file's (mtime, size) they were read at.
_ROWS = {}
_LOCKS_LOCK = threading.Lock()


class StoreError(Exception):
    """A refused request: ``status`` and a short ``code`` the page can act on; never a value."""

    def __init__(self, status, code, **facts):
        super().__init__(code)
        self.status, self.code, self.facts = status, code, facts

    def answer(self):
        return dict(error=self.code, **self.facts)


def root(folder=None):
    if folder is not None:
        return Path(folder)
    from .paths import data_root
    return data_root() / 'user-data'


def limit(key):
    """The most bytes ``key`` may hold, or None for a key that is not kept here."""
    if not isinstance(key, str):
        return None
    if key in KEYS:
        return KEYS[key]
    for _, pattern, most, _ in FAMILIES:
        if pattern.fullmatch(key):
            return most
    return None


def family(key):
    for name, pattern, _, _ in FAMILIES:
        if key not in KEYS and pattern.fullmatch(key):
            return name
    return None


def file_name(key):
    """A fixed, safe file name for ``key``: the key itself where it is plain, else its family and a digest of it
    (a draft's key carries a workflow's name, which never becomes a file name)."""
    if key in KEYS:
        return key + '.json'
    name = family(key)
    return '%s~%s.json' % (name, hashlib.sha256(key.encode('utf-8')).hexdigest()[:24])


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _lock(path):
    with _LOCKS_LOCK:
        return _LOCKS.setdefault(str(path), threading.RLock())


def _path(key, folder):
    if limit(key) is None:
        raise StoreError(404, 'unknown_key')
    return io_path(root(folder) / file_name(key))


def _load(path):
    """The stored record, or None when there is none. A file that is not a whole record is removed (it may hold
    prompts, and the page keeps the copy it reads): no part of it is kept anywhere. A file that cannot be opened now
    raises OSError: the caller answers 'unavailable', and a forget tries again later."""
    try:
        with open(path, encoding='utf-8') as stream:
            record = json.load(stream)
    except FileNotFoundError:
        return None
    except ValueError:
        record = None
    if (not isinstance(record, dict) or not isinstance(record.get('value'), str) or type(record.get('rev')) is not int
            or record.get('sha256') != digest(record['value'])):
        logging.warning('[FreeVideo] A user-data file did not hold a whole record; it was removed.')
        path.unlink(missing_ok=True)
        return None
    return record


def _save(path, record):
    from .monitoring import save
    _ROWS.pop(str(path), None)  # a file system with coarse times may leave (mtime, size) as they were
    save(path, record, plain_paths=False, durable=True)
    if os.name == 'posix':
        # The rename itself reaches the disk too, so a power loss cannot bring back the file a write replaced.
        try:
            descriptor = os.open(path.parent, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(descriptor)
        except OSError:
            pass
        finally:
            os.close(descriptor)


def get(key, *, folder=None, salt_root=None, now=None):
    """{key, rev, sha256, value}; StoreError 404 'absent' when nothing is kept for it."""
    path = _path(key, folder)
    with _lock(path):
        record = _load(path)
    if record is None:
        raise StoreError(404, 'absent', rev=0)
    value = record['value']
    if key in HISTORIES:
        # A forget that could not write the file yet: the read already leaves those prompts out.
        value, _ = _without_forgotten(value, _stored_value(HISTORIES[key], folder), salt_root=salt_root, now=now)
    elif family(key) in SCREENED and _forgotten_in(value, salt_root=salt_root, now=now):
        # A backup the forget could not remove yet reads as gone, as it will be.
        raise StoreError(404, 'absent', rev=0)
    return dict(key=key, rev=record['rev'], sha256=digest(value), value=value)


def listing(*, folder=None):
    """Every kept key with its rev, sha256 and size; no values."""
    rows = []
    base = io_path(root(folder))
    try:
        names = sorted(os.listdir(base))
    except FileNotFoundError:
        return rows
    for name in names:
        if not FILE.fullmatch(name):
            continue
        path = base / name
        try:
            with _lock(path):
                info = os.stat(path)
                # A file is read whole only when it changed since the last listing (a draft may be 8 MB).
                stamp = (info.st_mtime_ns, info.st_size)
                cached = _ROWS.get(str(path))
                if cached and cached[0] == stamp:
                    row = cached[1]
                else:
                    record = _load(path)
                    row = None if (record is None or limit(record.get('key')) is None or file_name(record['key']) != name) else dict(
                        key=record['key'], rev=record['rev'], sha256=record['sha256'], bytes=len(record['value'].encode('utf-8')))
                    _ROWS[str(path)] = (stamp, row)
        except OSError:
            continue  # gone meanwhile, or not readable now: listed again next time
        if row is not None:
            rows.append(dict(row))
    return rows


def put(key, value, rev, *, folder=None, salt_root=None, now=None):
    """Keep ``value`` for ``key`` when ``rev`` is the rev kept now. Returns {rev, sha256, filtered}: ``filtered`` counts
    history rows not kept because only deleted works had their prompt (the page drops them too when it next asks)."""
    most = limit(key)
    if most is None:
        raise StoreError(404, 'unknown_key')
    if not isinstance(value, str):
        raise StoreError(400, 'bad_value')
    if type(rev) is not int or rev < 0:
        raise StoreError(400, 'bad_rev')
    if len(value.encode('utf-8')) > most:
        raise StoreError(413, 'too_large', limit=most)
    path = _path(key, folder)
    with _lock(path):
        record = _load(path)
        current = record['rev'] if record else 0
        if rev != current:
            raise StoreError(409, 'stale_revision', rev=current, sha256=record['sha256'] if record else None)
        if family(key) in SCREENED and _forgotten_in(value, salt_root=salt_root, now=now):
            # An older copy of a tab or a view that still has a deleted creation's prompt (another browser, a phone): not kept,
            # and what was kept for it goes too. Nothing is kept now, so its next write starts from rev 0.
            _ROWS.pop(str(path), None)
            path.unlink(missing_ok=True)
            return dict(rev=0, sha256=digest(value), filtered=1)
        most_copies = _copies(family(key))
        if record is None and family(key) is not None and _family_count(family(key), folder) >= most_copies:
            raise StoreError(413, 'too_many', limit=most_copies)
        kept, filtered = value, 0
        if key in HISTORIES:
            kept, filtered = _without_forgotten(value, _stored_value(HISTORIES[key], folder), salt_root=salt_root, now=now)
        fresh = dict(key=key, rev=current + 1, sha256=digest(kept), value=kept, updated_at=time.time() if now is None else now)
        _save(path, fresh)
    return dict(rev=fresh['rev'], sha256=fresh['sha256'], filtered=filtered)


def delete(key, *, folder=None):
    """Remove what is kept for ``key`` (the page cleared it). Returns whether there was anything."""
    path = _path(key, folder)
    with _lock(path):
        _ROWS.pop(str(path), None)
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False


def clear(keys=None, *, folder=None):
    """Remove the given keys, or every kept key; returns how many files went."""
    removed = 0
    for row in listing(folder=folder):
        if keys is None or row['key'] in keys:
            removed += delete(row['key'], folder=folder)
    return removed


def _copies(name):
    return next((copies for family_name, _, _, copies in FAMILIES if family_name == name), COPIES)


def _family_count(name, folder):
    try:
        return sum(1 for entry in os.listdir(io_path(root(folder))) if entry.startswith(name + '~') and FILE.fullmatch(entry))
    except FileNotFoundError:
        return 0


def _stored_value(key, folder):
    path = _path(key, folder)
    with _lock(path):
        record = _load(path)
    return record['value'] if record else None


def _rows(value):
    try:
        rows = json.loads(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return rows if isinstance(rows, list) else None


def _texts(value):
    return {row['text'].strip() for row in _rows(value) or () if isinstance(row, dict) and isinstance(row.get('text'), str)}


def _without_forgotten(value, presets, *, salt_root=None, now=None, hashes=None):
    """The history ``value`` without the rows whose prompt only deleted works had, unless a preset keeps that prompt.
    ``hashes`` names those prompts (the ones being forgotten now); otherwise the private store's list says which.
    A history that is not a list of {text} rows stays as it is."""
    rows = _rows(value)
    if not rows:
        return value, 0
    from . import private_store
    texts = [row.get('text') if isinstance(row, dict) else None for row in rows]
    if hashes is None:
        gone = set(private_store.forgotten(texts, root=salt_root, now=now))
        waiting = private_store.forget_pending(root=salt_root)
        if waiting:
            gone |= {index for index, text in enumerate(texts) if isinstance(text, str) and text.strip()
                     and private_store.name('prompt', text.strip(), root=salt_root) in waiting}
    else:
        gone = {index for index, text in enumerate(texts) if isinstance(text, str) and text.strip()
                and private_store.name('prompt', text.strip(), root=salt_root) in hashes}
    saved = _texts(presets)
    gone = {index for index in gone if texts[index].strip() not in saved}
    if not gone:
        return value, 0
    return json.dumps([row for index, row in enumerate(rows) if index not in gone], ensure_ascii=False), len(gone)


def _strings(value, depth=0):
    """Every string in a JSON value; a string that itself holds JSON is opened too (a few levels deep)."""
    if isinstance(value, str):
        yield value
        if depth < 4 and value.lstrip()[:1] in ('{', '['):
            try:
                inner = json.loads(value)
            except ValueError:
                return
            yield from _strings(inner, depth + 1)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item, depth)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item, depth)


def _holds(value, hashes, salt_root):
    """Whether a kept value has, anywhere in it, a prompt that is one of ``hashes``."""
    from . import private_store
    keyed = private_store.hasher('prompt', root=salt_root)
    try:
        found = {text.strip() for text in _strings(json.loads(value))}
    except ValueError:
        found = {value.strip()}
    for text in found:
        if text:
            one = keyed.copy()
            one.update(text.encode('utf-8'))
            if one.hexdigest() in hashes:
                return True
    return False


def _forgotten_in(value, *, salt_root=None, now=None):
    """Whether a kept value has a prompt only deleted works had: forgotten (the last 30 days) or still to forget."""
    from . import private_store
    try:
        texts = sorted({text.strip() for text in _strings(json.loads(value))} - {''})
    except ValueError:
        texts = [value.strip()]
    if private_store.forgotten(texts, root=salt_root, now=now):
        return True
    waiting = private_store.forget_pending(root=salt_root)
    return bool(waiting) and _holds(value, waiting, salt_root)


def forget(hashes, *, folder=None, salt_root=None, now=None):
    """Take out of the kept histories every row whose prompt is one of ``hashes`` (keyed hashes of prompts only
    deleted works had), unless the matching presets keep it. Each changed history gets a new rev. A backup of
    ComfyUI's unsaved workflow tabs, or an edit's view, that has one of those prompts anywhere in it is removed whole:
    the browser keeps its own copy, and the page sends it again, without the words, when it next changes. Returns how many history rows and
    backups went. A file that cannot be changed now raises OSError, and the caller's next cleanup tries again."""
    hashes = {h for h in hashes or () if isinstance(h, str) and re.fullmatch('[0-9a-f]{64}', h)}
    if not hashes:
        return 0
    removed = 0
    base = io_path(root(folder))
    try:
        names = sorted(os.listdir(base))
    except FileNotFoundError:
        names = []
    for name in names:
        if not (name.split('~', 1)[0] in SCREENED and '~' in name and FILE.fullmatch(name)):
            continue
        path = base / name
        with _lock(path):
            _ROWS.pop(str(path), None)
            record = _load(path)  # one that cannot be read now raises: not passed over in silence
            if record is not None and _holds(record['value'], hashes, salt_root):
                try:
                    path.unlink()
                    removed += 1
                except FileNotFoundError:
                    pass
    for key, presets_key in HISTORIES.items():
        path = _path(key, folder)
        with _lock(path):
            record = _load(path)
            if record is None:
                continue
            kept, count = _without_forgotten(record['value'], _stored_value(presets_key, folder),
                                             salt_root=salt_root, hashes=hashes)
            if count:
                _save(path, dict(record, rev=record['rev'] + 1, sha256=digest(kept), value=kept,
                                 updated_at=time.time() if now is None else now))
                removed += count
    return removed


def sweep_staging(*, folder=None):
    """Staging files a write left when the process stopped halfway: removed at startup, before any write."""
    base = io_path(root(folder))
    try:
        names = os.listdir(base)
    except FileNotFoundError:
        return 0
    removed = 0
    for name in names:
        if name.endswith('.tmp'):
            try:
                (base / name).unlink()
                removed += 1
            except OSError:
                pass
    return removed


async def _read_json(request, most):
    """The request's JSON body, refused past what a value of ``most`` bytes can take when sent as JSON."""
    # A JSON string spends up to 6 bytes on one byte of value (\\u0001).
    ceiling = 6 * most + 4096
    if (request.content_length or 0) > ceiling:
        raise StoreError(413, 'too_large', limit=most)
    # A read returns what has arrived so far: read on until the end, or past the ceiling.
    chunks, size = [], 0
    while True:
        chunk = await request.content.read(64 * KB)
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
        if size > ceiling:
            raise StoreError(413, 'too_large', limit=most)
    body = b''.join(chunks)
    try:
        value = json.loads(body)
    except ValueError:
        raise StoreError(400, 'bad_json') from None
    if not isinstance(value, dict):
        raise StoreError(400, 'bad_json')
    return value


def key_of(request, prefix='/freevideo/user-store/'):
    """The key from the request's path, decoded once (a draft's key may hold '/' as %2F)."""
    from urllib.parse import unquote
    raw = request.rel_url.raw_path
    return unquote(raw[len(prefix):]) if raw.startswith(prefix) else ''


def writes_allowed(request):
    """A page on this machine writes as the others do; through the sign-in proxy a write also carries the device's
    CSRF proof, as the Agent's writes do."""
    from . import proxy_identity
    return not proxy_identity.trusted(request) or proxy_identity.check_csrf(request)


def register(server=None, *, folder=None):
    import asyncio
    from aiohttp import web
    if server is None:
        from server import PromptServer
        server = PromptServer.instance
    if server is None or getattr(server, '_freevideo_user_store', False):
        return
    server._freevideo_user_store = True
    headers = {'Cache-Control': 'no-store'}
    try:
        sweep_staging(folder=folder)
    except OSError as error:
        logging.warning('[FreeVideo] User-data staging files were not tidied (%s).', type(error).__name__)

    def reply(status, value):
        return web.json_response(value, status=status, headers=headers)

    async def guarded(work):
        try:
            return reply(200, await work())
        except StoreError as error:
            return reply(error.status, error.answer())
        except OSError as error:
            # Only the kind of failure is said or logged, never a key's value.
            logging.warning('[FreeVideo] User data could not be read or written (%s).', type(error).__name__)
            return reply(503, dict(error='unavailable'))

    @server.routes.get('/freevideo/user-store')
    async def user_store_list(request):
        return await guarded(lambda: _list(folder))

    async def _list(folder):
        return dict(keys=await asyncio.to_thread(listing, folder=folder))

    @server.routes.get('/freevideo/user-store/{key:.+}')
    async def user_store_get(request):
        key = key_of(request)
        return await guarded(lambda: asyncio.to_thread(get, key, folder=folder))

    @server.routes.put('/freevideo/user-store/{key:.+}')
    async def user_store_put(request):
        key = key_of(request)

        async def work():
            if not writes_allowed(request):
                raise StoreError(403, 'forbidden')
            most = limit(key)
            if most is None:
                raise StoreError(404, 'unknown_key')
            body = await _read_json(request, most)
            return await asyncio.to_thread(put, key, body.get('value'), body.get('rev', 0), folder=folder)
        return await guarded(work)

    @server.routes.delete('/freevideo/user-store/{key:.+}')
    async def user_store_delete(request):
        key = key_of(request)

        async def work():
            if not writes_allowed(request):
                raise StoreError(403, 'forbidden')
            return dict(deleted=await asyncio.to_thread(delete, key, folder=folder))
        return await guarded(work)
