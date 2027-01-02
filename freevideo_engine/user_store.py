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
from contextlib import suppress
import hashlib
import json
import logging
import os
import re
import threading
import time
from pathlib import Path

from . import old_draft, shared_file
from .long_paths import io_path

KB, MB = 1024, 1024 * 1024
# The keys the page keeps only in its browser, each with the most it may hold.
KEYS = {
    'freevideo.prompts.history': 2 * MB, 'freevideo.prompts.presets': 2 * MB,
    # The creation panel's prompt tags (app/src/studio/library-prompts/tags.ts) have no number or length of their own.
    # A browser stores about 5 million characters for a site, each at most three bytes here: this takes any list it holds.
    'freevideo.prompts.tags': 16 * MB,
    'freevideo.imageView.prompts': 2 * MB, 'freevideo.imageView.presets': 2 * MB, 'freevideo.imageView.meta': 2 * MB,
    'freevideo.library.tags': MB, 'freevideo.library.picture-favorites': MB,
    'freevideo.subtitle-presets': 256 * KB, 'freevideo.editor.export-settings': 256 * KB,
    'freevideo_lora_recent': 256 * KB, 'freevideo_image_loras': 256 * KB,
    # The standalone page's own choices (app/): canvas keys are freevideo.canvas.*, the whole page's freevideo.app.*.
    # The canvas's first-visit note once closed, the user's own shortcut keys, and list or canvas above 720 px.
    'freevideo.canvas.intro': 16 * KB, 'freevideo.canvas.keys': 16 * KB, 'freevideo.canvas.view': 16 * KB,
    # Settings · Canvas (app/src/canvas/prefs.ts): the pointing device (automatic, mouse, trackpad), what a mouse's wheel does (zoom or pan) and the background
    # drawn behind the cards (dots, grid, none); one short word each.
    'freevideo.canvas.input': 1 * KB, 'freevideo.canvas.wheel': 1 * KB, 'freevideo.canvas.backdrop': 1 * KB,
    # The quality level set for one video model while another without it is in use (app/src/videoModel/levels.ts putAway).
    'freevideo.level-put-away': 1 * KB,
    # What a drag on the empty canvas does (select or pan), and whether the hint about it (canvas/dragNotice.ts) is dealt
    # with or how often it was said; dragNotice is the mark 0.7.2 to 0.7.6 kept.
    'freevideo.canvas.drag': 1 * KB, 'freevideo.canvas.dragNotice': 1 * KB,
    'freevideo.canvas.dragHint': 1 * KB,
    # The assistant's changes to prompts already looked at (app/src/runs/aiSeen.ts): a card's id and a number each, 200 at most.
    'freevideo.canvas.aiSeen': 16 * KB,
    # Whether finished videos in view keep playing: 'on' or 'off'.
    'freevideo.canvas.loop': 1 * KB,
    # The plugins' cards added last, by the Add menu and its window of all of them (app/src/add/functions.ts): a list of at most 24 ids.
    'freevideo.canvas.functions': 16 * KB,
    # The plugin cards whose other settings are unfolded (plugins/nodeBox.tsx): the last 60 cards' ids.
    'freevideo.canvas.nodeOpen': 16 * KB,
    # What a plugin did last with a creation (app/src/plugins/moreEdits.ts): that node's name, first in "More edits" the next time.
    'freevideo.app.last-edit': 1 * KB,
    # The creation panel's draft (app/src/studio/keep): prompt and its versions, size, length, steps, LoRAs, media rows.
    'freevideo.app.studio_draft': 256 * KB,
    # The user's own words for the views of a character (app/src/studio/cast/ownWords.ts): a text for each view they changed.
    'freevideo.cast.prompts': MB,
    # Which words of a prompt still say how a character looked who was changed for another (app/src/generate/oldLooks.ts): places alone.
    'freevideo.app.old_looks': 16 * KB,
    # The image view's (app/src/image/draft.ts): prompt, boxes, seed and reference pictures, one entry for each of the last
    # eight tabs. A picture edited there keeps its strokes, which can be long.
    'freevideo.imageView.draft': 8 * MB,
    # The loops a page is making (app/src/queue/series/kept.ts): the whole request of each, so that one whose page was closed can
    # be gone on with. As many as there are; no number of its own. The uploads they name are held by it.
    'freevideo.loops': 16 * MB,
    # The text of a problem report not sent yet (app/src/report): kept until it is sent or cleared.
    # The report box sets no length: as the prompt tags, this takes any text a page could keep.
    # Where 16 MB comes from: a page keeps a draft in localStorage, and MDN (Web API > Storage API > "Storage quotas and
    # eviction criteria", "Web Storage") says browsers store "up to 5 MiB of local storage ... per origin" (and "10 MiB of
    # data maximum on all browsers"). Neither MDN nor the HTML Standard's Web Storage chapter says what that size counts
    # (characters, UTF-16 code units or bytes), so this is an estimate, not a measurement: 5 MiB counted as characters is
    # about 5.2 million characters, each at most 3 bytes in UTF-8 inside the Basic Multilingual Plane, about 15 MB; 16 MB
    # is taken. A draft over it is refused with 413 too_large (see put), never cut short. A browser with a larger store
    # would be refused too: raise this number only with a measurement of that browser.
    'freevideo.app.report_draft': 16 * MB,
    # What the guide in Create and Edit has shown (app/src/guide/tours.tsx: chapter ids, a handful of short strings),
    # and whether the done reminder also tells the desktop (app/src/notify/done.ts: 'on' or 'off').
    'freevideo.app.guide': 16 * KB, 'freevideo.app.done_notify': 1 * KB,
    # The Performance slider (app/src/queue/performance.ts, freevideo_engine/performance.py): '50' to '100'.
    'freevideo.performance': 1 * KB,
    # The version this installation last started with (app/src/guide/cardBudget.ts): {schema: 1, version}. It decides whether
    # this start is the first after an update, which shows no guide card.
    'freevideo.app.guide-start': 1 * KB,
    # Set once an old user's draft was moved from ComfyUI's user data (or none was there), so it is read only once.
    'freevideo.app.studio_draft_moved': 1 * KB,
    # The command palette's recently used commands (app/src/palette/registry.ts): up to eight action ids.
    'freevideo.app.palette.recent': 16 * KB,
    # The What's new pages already shown (app/src/guide/whatsnew/start.ts): {schema: 1, seen: [page ids]}. The old
    # page kept its own in the browser, which the page reads there, so nothing is carried over for it.
    'freevideo.app.whatsnew': 16 * KB,
    # Set once this installation has said, or need not say, that the page now shows in the system's language
    # (app/src/settings/appearance/switched.ts): '1'.
    'freevideo.app.language-said': 1 * KB,
    # Canvas annotations' switch (app/src/notes/on.ts): '1' turns them on in this browser, '0' off.
    'freevideo.canvas.notes': 1 * KB, 'freevideo.canvas.voice': 4 * KB,
    # Set once the canvas has said how a box is drawn over several cards (app/src/multiselect/later.tsx): '1'.
    'freevideo.canvas.box-hint': 1 * KB,
    # The saved workflows (app/src/flows/store.ts): a JSON list of {id, name, clip}, for every canvas. The words in one were kept there
    # on request: deleting a creation leaves them. Room for about 23,000 of three cards with a long prompt each; at that size the
    # page takes about 0.6 s to read the list and 0.3 s to write it (measured 2026-12-28; 8 MB, 2,900 of them: under 0.1 s).
    'freevideo.canvas.workflows': 64 * MB,
    # The settings of single cards kept by earlier versions ("My nodes"), listed with the workflows: {id, name, type, settings}.
    'freevideo.canvas.nodes': 64 * KB,
    # What changes of pictures on the canvas ask for, not made yet (app/src/cardinput/askedKept.ts):
    # {schema: 1, rows: [{id: canvas/card, way, asked}]}. The page writes at most 300,000 characters.
    'freevideo.canvas.asked': MB,
    # The before-generating clean hint's switch (app/src/queue/cleanHint.ts): 'on' or 'off' ("don't show again").
    'freevideo.cleanup.hint': 1 * KB,
    # Whether an ordinary export includes the canvas's recipe unless unticked (app/src/canvas/recipePref.ts): '1' or '0'.
    'freevideo.canvas.export-recipe': 1 * KB,
    'freevideo.feedback-draft': 64 * KB,
}
# Keys whose values name files without keeping them (private_refs: a deleted file may still go, and leaves the creation
# draft): drafts that only offer again what was last set up.
NOT_HOLDERS = frozenset({'freevideo.app.studio_draft', 'freevideo.app.studio_draft_moved', 'freevideo.app.report_draft', 'freevideo.imageView.draft'})
# Keys with a part of their own after a fixed start: the editor's unsent saves (one per session), a backup of
# ComfyUI's unsaved workflow tabs, and each saved edit's view (what was typed for it and the parts queued to send).
# Each family holds at most its number of keys (COPIES, or more for small values one per edit).
COPIES = 32
FAMILIES = (
    ('fv-editor-outbox', re.compile(r'fv-editor-outbox(?::[A-Za-z0-9_-]{1,64})?'), 8 * MB, COPIES),
    ('comfy-workflow-draft', re.compile(r'Comfy\.Workflow\.Draft[^\x00-\x1f\x7f]{0,200}'), 8 * MB, COPIES),
    ('fv-editor-view', re.compile(r'fv-editor-view:e-[0-9a-f]{32}'), 256 * KB, 256),
    # A plugin's settings, one value per plugin (internal; app/src/plugins/settings.tsx): its id as plugin_host.ID
    # in its folder form (<owner>__<name>; a bare name from before ids had an owner is still read).
    ('plugin-settings', re.compile(r'plugin\.(?:[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,38}__)?[a-z0-9][a-z0-9-]{0,63}\.settings'), 64 * KB, COPIES),
)
# Families whose copies hold typed words anywhere inside them: one with the prompt of a deleted work is removed whole
# (forget), reads as gone while that removal waits, and is not kept when it is sent again.
SCREENED = ('comfy-workflow-draft', 'fv-editor-view')
# The prompt histories, and the presets whose prompts stay in them when a deleted work had them too
# (the page's own rule, prompt_library.js and image_view_prompts.js).
HISTORIES = {'freevideo.prompts.history': 'freevideo.prompts.presets',
             'freevideo.imageView.prompts': 'freevideo.imageView.presets'}
FILE = re.compile(r'[A-Za-z0-9._~-]+\.json')
# After the name of a file that was not a whole record: the last one is kept until the page clears its key. A history of
# prompts, or a workflow or view that may hold one, is never set aside: nothing could take a single prompt out of it.
DAMAGED = '.damaged'
# Records FreeVideo 0.6 kept in the files folder (user/default/) that a key here takes over: the first read of the key
# that finds nothing kept carries the old file in, and leaves it for a return to 0.6.
CARRIED = {
    # The guide's record (web/first_run_guide.js kept freevideo/guide.json): {schema: 1, seen: [ids]}.
    'freevideo.app.guide': (('freevideo', 'guide.json'), lambda value: isinstance(value, dict) and value.get('schema') == 1
                            and isinstance(value.get('seen'), list) and all(isinstance(item, str) for item in value['seen'])),
    # The creation panel's draft, when somebody wrote in it (web/prompt_draft.js kept freevideo/prompt-draft.json).
    'freevideo.app.studio_draft': (('freevideo', 'prompt-draft.json'), old_draft.written),
}
_LOCKS = {}
# Listing rows by file, with the file's (mtime, size) they were read at.
_ROWS = {}
_LOCKS_LOCK = threading.Lock()


# A read with this header set to null answers a key never kept with 200 and null rather than 404 'absent' (R089).
ABSENT_HEADER = 'X-FreeVideo-Absent'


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


def _aside(path):
    return path.with_name(path.name + DAMAGED)


def _load(path):
    """The stored record, or None when there is none. A file that is not a whole record is set aside (DAMAGED), the last
    one only, and removed when it may hold prompts: it reads as nothing here, and nothing of it is logged. A file that
    cannot be opened now raises OSError: the caller answers 'unavailable', and a forget tries again later."""
    try:
        with open(path, encoding='utf-8') as stream:
            record = json.load(stream)
    except FileNotFoundError:
        return None
    except ValueError:
        record = None
    if (not isinstance(record, dict) or not isinstance(record.get('value'), str) or type(record.get('rev')) is not int
            or record.get('sha256') != digest(record['value'])):
        if path.name in map(file_name, HISTORIES) or path.name.split('~', 1)[0] in SCREENED:
            logging.warning('[FreeVideo] A user-data file did not hold a whole record; it was removed.')
            path.unlink(missing_ok=True)
        else:
            logging.warning('[FreeVideo] A user-data file did not hold a whole record; it was set aside as %s.', path.name + DAMAGED)
            with suppress(FileNotFoundError):
                shared_file.replace(path, _aside(path))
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


def carry(key, *, folder=None, user_root=None):
    """0.6's record of ``key`` kept here when nothing is kept for it yet; True when one was carried over.
    Nothing is carried without a user folder, without the old file, or from one that is not such a record."""
    entry = CARRIED.get(key)
    if entry is None or user_root is None:
        return False
    parts, valid = entry
    most = limit(key)
    try:
        with open(io_path(Path(user_root, 'default', *parts)), 'rb') as handle:
            raw = handle.read(most + 1)
        value = json.loads(raw.decode('utf-8')) if len(raw) <= most else None
        if not valid(value):
            return False
        text = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
        text.encode('utf-8')   # half an emoji, which a browser's JSON may hold, cannot be kept
    except (OSError, ValueError, RecursionError):
        return False   # not a record this can keep: the key reads as never kept, and the page can write its own
    try:
        put(key, text, 0, folder=folder)
    except StoreError:
        pass  # kept meanwhile (another tab wrote first): that is what is read
    return True


def read(key, *, folder=None, user_root=None, salt_root=None, now=None):
    """get(), with 0.6's record carried over first when nothing is kept for the key yet."""
    try:
        return get(key, folder=folder, salt_root=salt_root, now=now)
    except StoreError as error:
        if error.code != 'absent' or not carry(key, folder=folder, user_root=user_root):
            raise
    return get(key, folder=folder, salt_root=salt_root, now=now)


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
        _aside(path).unlink(missing_ok=True)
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
    except (ValueError, RecursionError):
        raise StoreError(400, 'bad_json') from None
    if not isinstance(value, dict):
        raise StoreError(400, 'bad_json')
    return value


def _old_user_root():
    """The user folder of the page's files folder (an earlier installation's holds 0.6's records), or None without one."""
    from .private_refs import user_directory
    return user_directory()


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


def register(server=None, *, folder=None, user_root=None):
    import asyncio
    from aiohttp import web
    if server is None:
        from . import host
        server = host.server()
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
        old = user_root if user_root is not None or key not in CARRIED else _old_user_root()
        # Asked with the header X-FreeVideo-Absent: null (the 0.7 page; a header, so the address stays the one every
        # client and test knows): a key never kept reads as null with rev 0 instead of a 404 in its console. Only after
        # read(), so an older installation's record is still carried over; every other refusal stays as it is.
        nullable = request.headers.get(ABSENT_HEADER) == 'null'

        async def work():
            try:
                return await asyncio.to_thread(read, key, folder=folder, user_root=old)
            except StoreError as error:
                if not nullable or error.code != 'absent':
                    raise
                return dict(key=key, rev=0, sha256=None, value=None)
        return await guarded(work)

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
