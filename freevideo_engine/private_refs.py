"""Which of FreeVideo's own input files the records on this machine still use.

Read-only: it lists (kind, key) tokens as ``private_store.classify`` gives them, from every record
that can name an input file: kept and recently deleted works, Agent jobs, cards and productions,
editor projects, conversations, ComfyUI's saved workflows and its queue. A record that cannot be read
makes the scan fail rather than answer less, so nothing it would have named is taken as unused.
"""
import contextlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import stat
import time

from . import shared_file
from .private_store import HEX32, UUID, REPARSE_POINT

# Paths as records write them: relative or absolute, with forward or (escaped) back slashes.
SEP = r'(?:/|\\{1,2})'
TOKENS = (
    ('upload', re.compile(r'freevideo' + SEP + '(' + HEX32 + ')(?![0-9a-f])')),
    ('page', re.compile(r'freevideo-image-ref' + SEP + '(' + UUID + r')\.(?:png|jpg|webp)')),
    ('page', re.compile(r'freevideo-image-(?:reference|mask)-(' + UUID + r')\.png')),
    ('draft', re.compile(r'freevideo-draft' + SEP + '(' + UUID + r')\.(?:jpg|png)')),
    ('mask', re.compile(r'freevideo-image' + SEP + '(' + HEX32 + r')\.png')),
    # Conversations and jobs name an attachment by its bare file name.
    ('asset', re.compile(r'(?<![0-9a-f])([0-9a-f]{64})\.(?:png|jpg|jpeg|webp)')),
    ('agent', re.compile(r'freevideo' + SEP + 'agent' + SEP + '([A-Za-z0-9_-]{1,64})')),
)
RECORD_LIMIT = 64 * 1024 * 1024
# How often tidying the draft starts again when the page saved it in between.
DRAFT_TRIES = 5


class ScanIncomplete(OSError):
    """A record could not be read; callers keep everything rather than act on a partial answer."""


def tokens(text):
    found = set()
    for kind, pattern in TOKENS:
        found.update((kind, key) for key in pattern.findall(text))
    return found


def token_texts(text):
    """The text of each token in ``text``, with forward slashes: written into a record as JSON, each is found again by
    tokens() of this and earlier versions. (A Windows path in JSON text has escaped backslashes; kept as found and
    escaped again, they would double, and no version's pattern would find them.)"""
    return {re.sub(r'\\+', '/', match.group(0)) for _, pattern in TOKENS for match in pattern.finditer(text)}


def uses(text):
    """What writing ``text`` as a record claims: its files, and the conversation folders it names."""
    from .agent.sessions import FOLDER_NAMED
    return tokens(text) | {('folder', name) for name in FOLDER_NAMED.findall(text)}


def release_folders(context, folders, elsewhere, *, session=None):
    """Remove a deleted conversation's folders that nothing else needs. ``elsewhere()`` reads what the other conversations
    and their jobs say. The rest is read here (``context`` as for release_attachments): canvases, saved works and those in
    Recently deleted, edits, cards, the page's drafts, what works and open pages hold, and the queue. ``session`` is the
    deleted conversation, whose own jobs hold nothing. A record written after that reading keeps its folder too. Any
    record that cannot be read raises, so every folder stays. Returns the folders removed."""
    if not folders:
        return []
    from . import private_store
    from .canvas_store import held_texts
    canvas, queue = context.get('canvas') or canvas_path(), context.get('queue')
    since, waiting = private_store.mark(), set(folders)

    def keep(texts):
        texts = iter(texts)
        while waiting and (text := next(texts, None)) is not None:    # nothing more is read once every folder stays
            text = re.sub(r'\\+', '/', text)     # a Windows path in a record, once or twice escaped
            waiting.difference_update([folder for folder in waiting if folder in text])
    # The queue first: a request that finishes meanwhile leaves it and writes its record, which is read after it.
    keep(_queue_texts(queue))
    keep([elsewhere()])
    keep(held_texts(canvas))
    keep(_other_records(context, folders, session))
    held = set(context.get('extra', ())) | private_store.pinned()
    for record in private_store.owners().values():
        held.update(private_store.classify(name) for name in record['refs'])
    waiting -= {'freevideo/agent/' + token[1] for token in held if token and token[0] == 'agent'}
    removed = []
    for folder in sorted(waiting):
        with private_store.LOCK:
            keep(_queue_texts(queue))
            if (folder not in waiting or private_store.claimed(('folder', folder), since)
                    or private_store.claimed(('agent', folder.rsplit('/', 1)[-1]), since)):
                continue
            shutil.rmtree(Path(context['input_root']) / folder, ignore_errors=True)
        removed.append(folder)
    return removed


def _other_records(context, folders, session):
    """What the records of release_folders say. Those of the deleted conversation itself are left out: its jobs and the
    image-editing sessions that go with their folder. Conversations are read by the caller."""
    gone = {folder.rsplit('/', 1)[-1] for folder in folders}
    for folder in context.get('roots', ()):
        for path in _walk(Path(folder), ('.json', '.jsonl')):
            if '/cast/.deleted/' not in Path(path).as_posix():
                yield _read_text(path)
    if context.get('user_root') is not None:
        for path in _walk(Path(context['user_root']), ('.json',)):
            yield _read_text(path)
    if context.get('output_root') is None:
        return
    root = Path(context['output_root']) / 'FreeVideo'
    for path in _walk(root, ('.json', '.jsonl'), skip=('.private',)):
        relative = Path(path).relative_to(root).as_posix()
        if (relative.startswith(('.agent/sessions/', '.agent/jobs/cast/.deleted/'))
                or relative.startswith('.agent/images/') and Path(path).stem in gone):
            continue
        text = _read_text(path)
        if re.fullmatch(r'\.agent/jobs/[bj][0-9a-f]+\.json', relative) and text:
            try:
                value = json.loads(text)
            except ValueError as error:
                raise ScanIncomplete('Unreadable record %s' % Path(path).name) from error
            rows = value['jobs'] if isinstance(value, dict) and isinstance(value.get('jobs'), list) else [value]
            text = json.dumps([row for row in rows
                               if session is None or not isinstance(row, dict) or row.get('session') != session])
        yield text


def _plain_dir(path):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    return (stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode)
            and not getattr(info, 'st_file_attributes', 0) & REPARSE_POINT)


def _read_text(path):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return ''
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        # A link is never followed, but whatever it names may be a record we cannot see: be safe.
        raise ScanIncomplete('Unreadable record %s' % Path(path).name)
    if info.st_size > RECORD_LIMIT:
        raise ScanIncomplete('Oversized record %s' % Path(path).name)
    try:
        with open(path, 'rb') as stream:
            return stream.read().decode('utf-8', 'replace')
    except FileNotFoundError:
        return ''
    except OSError as error:
        raise ScanIncomplete(str(error)) from error


def _walk(folder, suffixes, *, skip=()):
    """Files under ``folder`` with one of ``suffixes``. A folder kept elsewhere through a link or junction is read too, once:
    its records use files like any other. A link that leads nowhere now (a drive that is off) raises."""
    seen = set()

    def reads(path):
        try:
            os.lstat(path)
        except FileNotFoundError:
            return False
        if not _plain_dir(path) and not os.path.exists(path):
            raise ScanIncomplete('Unreadable link %s' % Path(path).name)
        real = os.path.normcase(os.path.realpath(path))
        if real in seen or not os.path.isdir(path):
            return False
        seen.add(real)
        return True
    if not reads(folder):
        return

    def failed(error):
        if not isinstance(error, FileNotFoundError):    # gone meanwhile: it names nothing any more
            raise ScanIncomplete('Unreadable folder of records') from error
    for parent, folders, files in os.walk(folder, onerror=failed, followlinks=True):
        folders[:] = [name for name in folders if name not in skip and reads(os.path.join(parent, name))]
        for leaf in files:
            path = os.path.join(parent, leaf)
            if leaf.endswith(suffixes):
                yield path
            elif os.path.islink(path) and not os.path.exists(path):
                raise ScanIncomplete('Unreadable link %s' % leaf)


# The creation draft the standalone page keeps in the engine's user store (app/src/studio/keep): the same draft as
# prompt-draft.json, under the same two rules (it holds nothing; what is gone leaves it).
STUDIO_DRAFT_KEY = 'freevideo.app.studio_draft'
IMAGE_DRAFT_KEY = 'freevideo.imageView.draft'


def _holds(path):
    """Whether a record in one of the extra folders keeps the files it names. A card's tombstone does not, nor a copy
    of typed words the user data keeps (a backup of ComfyUI's unsaved workflow tabs, an edit's view): in the browser
    they never kept a file either; nor a user-store key declared as holding none (user_store.NOT_HOLDERS: the creation
    draft, a report not sent yet)."""
    from . import user_store
    posix, name = Path(path).as_posix(), Path(path).name
    return ('/cast/.deleted/' not in posix and not name.startswith(tuple(family + '~' for family in user_store.SCREENED))
            and name not in {user_store.file_name(key) for key in user_store.NOT_HOLDERS})


def _is_draft(path):
    """The creation draft the page keeps in the user folder. It names the pictures last set up, only so a start
    without the browser's copy can offer them again: it never keeps a file alive, and what is gone leaves it."""
    return Path(path).as_posix().endswith('/freevideo/prompt-draft.json')


def _studio_rows(draft, there):
    rows = draft.get('assets')
    if not isinstance(rows, list):
        return 0
    draft['assets'] = [row for row in rows if there(row)]
    return len(rows) - len(draft['assets'])


def _image_rows(draft, there):
    """The image page's own (app/src/image/draft.ts): an entry a tab, its reference pictures by `file` (an upload) or `work` (one of the
    creations, in the input folder too), an edited one with the picture it was. One still being sent has no name yet and stays.
    A row whose picture is gone stays as an empty one: the prompt names its pictures by their place ("@Image2"), and the page numbers
    them anew when it finds one missing."""
    def gone(row):
        name = row.get('work') or row.get('file')
        return isinstance(name, str) and not there(dict(file=name))

    removed = 0
    for tab in draft['tabs'] if isinstance(draft.get('tabs'), list) else []:
        rows = tab.get('references') if isinstance(tab, dict) else None
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            if gone(row):
                row.clear()
                removed += 1
            elif isinstance(row.get('original'), dict) and gone(row['original']):
                # The edits are drawn on that picture: without it there is only the edited one.
                row.pop('original'), row.pop('edit', None)
                removed += 1
    return removed


STORE_DRAFTS = ((STUDIO_DRAFT_KEY, _studio_rows), (IMAGE_DRAFT_KEY, _image_rows))


def _scrub_store_draft(key, tidy, there, folder=None):
    """The same for a draft the standalone page keeps in the user store: written back through the store with the rev
    it was read at, so a save the page made in between wins (this then starts again from it). Returns rows removed."""
    from . import user_store
    for attempt in range(DRAFT_TRIES):
        try:
            kept = user_store.get(key, folder=folder)
        except user_store.StoreError:
            return 0
        try:
            draft = json.loads(kept['value'])
        except (TypeError, ValueError):
            return 0
        removed = tidy(draft, there) if isinstance(draft, dict) else 0
        if not removed:
            return 0
        try:
            user_store.put(key, json.dumps(draft, ensure_ascii=False), kept['rev'], folder=folder)
            return removed
        except user_store.StoreError as error:
            if error.code != 'stale_revision':
                return 0
    logging.warning('[FreeVideo] The creation draft kept changing; it was left as it is.')
    return 0


def scrub_draft(user_root=None, input_root=None, store_folder=None):
    """Takes the reference pictures that no longer exist out of the saved creation drafts (ComfyUI's user folder and
    the engine's user store), so nothing of a deleted file stays in them. Never raises; returns how many rows went.

    The page saves the file draft through ComfyUI's own file route, so no lock here is shared with it. The file is read,
    changed and written back only while its bytes are still the ones that were read; a save that lands in between
    makes this start again from the new file, so the user's newer draft is never replaced by an older one."""
    removed = 0
    try:
        user_root = user_root if user_root is not None else user_directory()
        input_root = input_root if input_root is not None else input_directory()
        if input_root is None:
            return 0
        base = os.path.realpath(input_root)

        def there(row):
            name = re.sub(r' \[(?:input|output|temp)\]$', '', row.get('file', '')) if isinstance(row, dict) else ''
            target = os.path.realpath(os.path.join(base, *re.split(r'[\\/]', name))) if name else base
            return target != base and target.startswith(base + os.sep) and os.path.exists(target)

        for key, tidy in STORE_DRAFTS:
            try:
                removed += _scrub_store_draft(key, tidy, there, store_folder)
            except Exception:
                logging.warning('[FreeVideo] Could not tidy the creation draft in the user store.', exc_info=True)
        if user_root is None or not _plain_dir(user_root):
            return removed
        for path in _walk(Path(user_root), ('.json',)):
            if not _is_draft(path):
                continue
            for attempt in range(DRAFT_TRIES):
                with open(path, 'rb') as stream:
                    raw = stream.read()
                draft = json.loads(raw.decode('utf-8'))
                rows = draft.get('assets') if isinstance(draft, dict) else None
                if not isinstance(rows, list):
                    break
                kept = [row for row in rows if there(row)]
                if len(kept) == len(rows):
                    break
                draft['assets'] = kept
                temporary = path + '.tmp'
                with open(temporary, 'w', encoding='utf-8') as stream:
                    json.dump(draft, stream, ensure_ascii=False)
                with open(path, 'rb') as stream:
                    unchanged = stream.read() == raw
                if unchanged:
                    shared_file.replace(temporary, path)
                    removed += len(rows) - len(kept)
                    break
                os.unlink(temporary)
            else:
                logging.warning('[FreeVideo] The saved creation draft kept changing; it was left as it is.')
    except Exception:
        logging.warning('[FreeVideo] Could not tidy the saved creation draft.', exc_info=True)
    return removed


def scan(*, output_root=None, user_root=None, queue=None, extra=(), roots=(), canvas=None):
    """Every token a record still names. Raises ScanIncomplete when a record exists but cannot be read.

    ``roots`` are more folders of records (an Agent jobs folder kept elsewhere); a card tombstone there holds nothing.
    ``canvas`` is the canvas file: what its canvases name is in use (canvas_tokens)."""
    found = set(extra)
    # The queue is read before and after the records: a request that finishes meanwhile writes its record where the
    # reading may already have been, and is gone from the queue at the end.
    found |= _queued(queue)
    if canvas is not None:
        found |= canvas_tokens(canvas)
    for folder in roots:
        for path in _walk(Path(folder), ('.json', '.jsonl')):
            if _holds(path):
                found |= tokens(_read_text(path))
    if output_root is not None:
        root = Path(output_root) / 'FreeVideo'
        # Kept works, the trash a deletion can still be undone from, Agent jobs, cards, productions,
        # sessions and editor projects. A card's tombstone is not a holder.
        for path in _walk(root, ('.json', '.jsonl'), skip=('.private',)):
            relative = Path(path).relative_to(root).as_posix()
            if relative.startswith('.agent/jobs/cast/.deleted/'):
                continue
            found |= tokens(_read_text(path))
    if user_root is not None:
        # ComfyUI's saved workflows and FreeVideo's own page records in the user folder.
        for path in _walk(Path(user_root), ('.json',)):
            if not _is_draft(path):
                found |= tokens(_read_text(path))
    return found | _queued(queue)


def _queued(queue):
    return set().union(*map(tokens, _queue_texts(queue)))


def _queue_texts(queue):
    if queue is None:
        return []
    try:
        running, pending = queue.get_current_queue_volatile()
    except AttributeError:
        running, pending = queue.get_current_queue()
    return [json.dumps(row, default=str) for row in list(running) + list(pending)]


def released(output_root):
    """Tokens of files that items the user deleted named: cards' tombstones, older ones holding the whole card
    and the list kept when they were reduced. These need no grace once nothing else uses them."""
    found = set()
    if output_root is None:
        return found
    folder = Path(output_root) / 'FreeVideo' / '.agent' / 'jobs' / 'cast' / '.deleted'
    for path in _walk(folder, ('.json',)):
        try:
            text = _read_text(path)
        except ScanIncomplete:
            continue
        if Path(path).name == 'released.json':
            try:
                value = json.loads(text)
            except ValueError:
                continue
            found.update(tuple(key.split(':', 1)) for key in value if isinstance(key, str) and ':' in key)
        else:
            found |= tokens(text)
    return found


def run_sweep(*, input_root, output_root=None, user_root=None, queue=None, extra=(), roots=(), root=None, now=None,
              canvas=None):
    """One scan of earlier files; nothing is removed when any record cannot be read."""
    from . import private_store
    _release_waiting(dict(input_root=input_root, output_root=output_root, user_root=user_root, queue=queue, extra=extra,
                          roots=roots, canvas=canvas), root=root)
    since = private_store.mark()
    try:
        referenced = scan(output_root=output_root, user_root=user_root, queue=queue, extra=extra, roots=roots, canvas=canvas)
        summary = private_store.sweep(input_root, referenced, root=root, now=now, released=released(output_root),
                                      since=since)
    except OSError as error:
        logging.warning('[FreeVideo] Private file cleanup skipped: a record could not be read (%s).',
                        type(error).__name__)
        return None
    # A prompt a deleted creation had and that could not yet be taken out of the histories kept for the page.
    if root is None:
        private_store.retry_forget(now=now)
    if not summary.get('dry_run'):
        scrub_draft(user_root, input_root)
    if output_root is not None:
        # Folders of requests that ended without a video: listed when cleanup only lists, removed otherwise.
        from .comfy_library import failed_runs
        runs = failed_runs(output_root, now=now)
        if runs:
            # The folder of a request that ended without a video holds its prompt and upload copies; it goes with the
            # rest once the days a failure report can be sent are over.
            from .comfy_library import remove_failed_run
            for identity, size in runs:
                status = 'would-remove'
                if not summary['dry_run']:
                    try:
                        status = 'removed' if remove_failed_run(output_root, identity) else 'kept'
                    except Exception:
                        logging.warning('[FreeVideo] Could not remove a request folder.', exc_info=True)
                        status = 'kept'
                summary['items'].append(dict(path='FreeVideo/' + identity, kind='run', bytes=size, status=status))
                if status in ('removed', 'would-remove'):
                    summary['files'] += 1
                    summary['bytes'] += size
            try:
                private_store._write(private_store.store_root(root) / 'sweep-log.json', summary)
            except OSError:
                pass
    return summary


SWEEP_DELAY = 120.
SWEEP_EVERY = 24 * 3600.


_context = None


def context():
    """run_sweep's arguments as this service has them, or None before it is set up."""
    return _context() if _context is not None else None


def start_sweeps(context, *, delay=SWEEP_DELAY, every=SWEEP_EVERY):
    """At startup, after ``delay`` seconds, and then once a day. ``context()`` returns run_sweep's arguments."""
    import threading
    global _context
    _context = context

    def loop():
        wait = delay
        while True:
            time.sleep(wait)
            wait = every
            try:
                # Cached encodings that keep a prompt as text are rebuilt when needed, so they go now.
                from . import private_store
                from .paths import data_root
                removed = private_store.purge_prompt_text(data_root() / 'input-cache', data_root() / 'tuning')
                if removed:
                    logging.info('[FreeVideo] Removed %d cached encodings that kept a prompt as text.', removed)
            except Exception:
                logging.warning('[FreeVideo] Could not check cached encodings.', exc_info=True)
            try:
                from . import private_store
                left = private_store.clean_temp()
                if left:
                    logging.info('[FreeVideo] Removed %d working folders a stopped picture request left.', left)
            except Exception:
                logging.warning('[FreeVideo] Could not remove left working folders.', exc_info=True)
            try:
                run_sweep(**context())
            except Exception:
                logging.warning('[FreeVideo] Private file cleanup failed.', exc_info=True)
    thread = threading.Thread(target=loop, name='freevideo-private-cleanup', daemon=True)
    thread.start()
    return thread


# The Settings page: the list a scan would clean, cleaned when the user confirms it, and pictures that earlier
# versions put in the input folder itself under the user's own names, each removed only when the user says so.

def _held(context, root=None):
    from . import private_store
    held = scan(output_root=context.get('output_root'), user_root=context.get('user_root'),
                queue=context.get('queue'), extra=context.get('extra', ()), roots=context.get('roots', ()),
                canvas=context.get('canvas'))
    held |= private_store.pinned(root=root)
    for record in private_store.owners(root).values():
        held.update(private_store.classify(r) for r in record['refs'])
    return held


def review(context, *, root=None, now=None):
    """What a cleanup would remove now, as rows the page can show and send back. Removes nothing."""
    from . import private_store
    now = time.time() if now is None else now
    held = _held(context, root)
    gone = released(context.get('output_root'))
    rows = []
    for row in private_store.candidates(context['input_root'], now=now):
        token = (row['kind'], row['key'])
        young = (token not in gone or private_store.in_use_again(token)) and row['age'] < private_store.grace(row['kind'])
        if token in held or young:
            continue
        rows.append(dict(token='%s:%s' % token, kind=row['kind'], bytes=row['bytes'],
                         path=private_store.redacted(row['path'], root=root)))
    # Folders of requests that ended without a video, past the time their failure report is offered.
    if context.get('output_root') is not None:
        from .comfy_library import failed_runs
        for identity, size in failed_runs(context['output_root'], now=now):
            rows.append(dict(token='run:' + identity, kind='run', bytes=size, path='FreeVideo/' + identity))
    return dict(items=rows, files=len(rows), bytes=sum(row['bytes'] for row in rows))


def clean(context, tokens, *, root=None, now=None):
    """Remove the listed files the user confirmed, each checked again first: still FreeVideo's own name, still
    used by nothing, still past its grace (or its owner deleted). Anything else on the list stays."""
    from . import private_store
    if not isinstance(tokens, list) or len(tokens) > 20000 or not all(isinstance(t, str) for t in tokens):
        raise ValueError('Invalid list')
    wanted = {tuple(token.split(':', 1)) for token in tokens if ':' in token}
    now = time.time() if now is None else now
    since = private_store.mark()
    held = _held(context, root)
    gone = released(context.get('output_root'))
    removed, freed = 0, 0
    with private_store.LOCK:
        for row in private_store.candidates(context['input_root'], now=now):
            token = (row['kind'], row['key'])
            if token not in wanted or token in held or private_store.claimed(token, since):
                continue
            if (token not in gone or private_store.in_use_again(token)) and row['age'] < private_store.grace(row['kind']):
                continue
            if row['kind'] == 'upload':
                status, size, _ = private_store.remove_upload(context['input_root'], row['key'])
            else:
                status, size = private_store.safe_remove(context['input_root'], row['path'],
                                                         folders=4 if row['kind'] == 'agent' else 1)
            if status == 'removed':
                removed += 1
                freed += size
    if context.get('output_root') is not None:
        from .comfy_library import remove_failed_run
        for kind, identity in sorted(wanted):
            if kind == 'run':
                size = remove_failed_run(context['output_root'], identity, now=now)
                removed += size > 0
                freed += size
    if removed:
        scrub_draft(context.get('user_root'), context['input_root'])
    logging.info('[FreeVideo] Private file cleanup confirmed by the user: %d files, %.1f MB.', removed, freed / 1e6)
    return dict(removed=removed, freed_bytes=freed)


def material(input_root, wanted):
    """The files of FreeVideo's own in the input folder behind these tokens, as candidates() lists them. A production's
    folder is not one work's material."""
    from . import private_store
    return [row for row in private_store.candidates(input_root) if row['kind'] != 'agent' and (row['kind'], row['key']) in wanted]


def release_now(context, wanted, *, root=None):
    """Remove the material of a work that has gone, without waiting for its grace. Returns the tokens that stay: those
    another record uses, and those an open page still shows or that could not be removed just now."""
    from . import private_store
    private_store.let_go(wanted)
    since = private_store.mark()
    held = scan(output_root=context.get('output_root'), user_root=context.get('user_root'), queue=context.get('queue'),
                extra=context.get('extra', ()), roots=context.get('roots', ()), canvas=context.get('canvas'))
    for record in private_store.owners(root).values():
        held.update(private_store.classify(r) for r in record['refs'])
    shown, used, waiting, removed = private_store.pinned(root=root), set(), set(), 0
    with private_store.LOCK:
        for row in material(context['input_root'], wanted):
            token = (row['kind'], row['key'])
            if token in held:
                used.add(token)
                continue
            if token in shown or private_store.claimed(token, since):
                waiting.add(token)
                continue
            if row['kind'] == 'upload':
                status, _, _ = private_store.remove_upload(context['input_root'], row['key'])
            else:
                status, _ = private_store.safe_remove(context['input_root'], row['path'])
            removed += status == 'removed'
            if status not in ('removed', 'gone'):
                waiting.add(token)
    if removed:
        scrub_draft(context.get('user_root'), context['input_root'])
    return used, waiting


LEGACY_SUFFIXES = ('.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp')
# ComfyUI's own sample picture.
LEGACY_SKIP = ('example.png',)


def legacy(input_root):
    """Pictures in the input folder itself that are not FreeVideo's own names: earlier image pages put reference
    pictures there under the user's file names, and they cannot be told apart from the user's own files."""
    from . import private_store
    rows = []
    try:
        root = Path(input_root)
        entries = sorted(os.scandir(root), key=lambda entry: entry.name)
    except OSError:
        return rows
    for entry in entries:
        name = entry.name
        if (not name.lower().endswith(LEGACY_SUFFIXES) or name in LEGACY_SKIP or private_store.classify(name)
                or name.startswith('.')):
            continue
        try:
            info = os.lstat(entry.path)
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & REPARSE_POINT and info.st_nlink == 1:
            rows.append(dict(name=name, bytes=info.st_size, modified=info.st_mtime))
    return rows


# What legacy-view answers a listed picture as: its kind from the name's ending, the endings legacy() lists.
LEGACY_TYPES = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp',
                '.gif': 'image/gif', '.bmp': 'image/bmp'}


def _listed(input_root, name):
    """Whether ``name`` is one of legacy()'s pictures: a bare file name in the input folder itself, listed now."""
    return (isinstance(name, str) and bool(name) and '/' not in name and '\\' not in name and ':' not in name
            and name not in ('.', '..') and name in {row['name'] for row in legacy(input_root)})


@contextlib.contextmanager
def legacy_open(input_root, name):
    """One of legacy()'s pictures opened for reading, so Settings can show it before the user deletes it: the listed
    names only (the same test as legacy_delete), opened without following a link and checked again once open (a plain
    file with one name), so a file swapped after the list is not read. Yields (file, content type); LookupError else."""
    if not _listed(input_root, name):
        raise LookupError('Not one of the listed pictures')
    path = os.path.join(input_root, name)
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    try:
        fd = os.open(path, flags)
    except OSError as error:
        raise LookupError('Not one of the listed pictures') from error
    with os.fdopen(fd, 'rb') as file:
        info = os.fstat(file.fileno())
        try:
            # Windows has no O_NOFOLLOW: the name must still be the very file opened, and not a link or junction.
            named = os.lstat(path)
        except OSError as error:
            raise LookupError('Not one of the listed pictures') from error
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not os.path.samestat(info, named)
                or stat.S_ISLNK(named.st_mode) or getattr(named, 'st_file_attributes', 0) & REPARSE_POINT):
            raise LookupError('Not one of the listed pictures')
        yield file, LEGACY_TYPES[os.path.splitext(name)[1].lower()]


def legacy_delete(context, name):
    """Remove one picture from the input folder itself that the user confirmed in Settings; refused when any
    record still names it, or it is a link, a hard link, read-only, on another volume or not a picture."""
    from . import private_store
    if not _listed(context['input_root'], name):
        raise ValueError('Not one of the listed pictures')
    for text in _record_texts(context):
        if name in text:
            return dict(removed=False, reason='in-use')
    status, size = private_store.safe_remove(context['input_root'], name, patterns=[re.compile(re.escape(name))], folders=0)
    # 'in-use' above is a creation's; a file that the system does not let go is another matter, and no reason to keep it.
    return dict(removed=status == 'removed', reason=None if status == 'removed' else 'locked' if status == 'in-use' else status, freed_bytes=size)


def _record_texts(context):
    output_root, user_root = context.get('output_root'), context.get('user_root')
    for folder in context.get('roots', ()):
        for path in _walk(Path(folder), ('.json', '.jsonl')):
            if _holds(path):
                yield _read_text(path)
    if output_root is not None:
        root = Path(output_root) / 'FreeVideo'
        for path in _walk(root, ('.json', '.jsonl'), skip=('.private',)):
            if not Path(path).relative_to(root).as_posix().startswith('.agent/jobs/cast/.deleted/'):
                yield _read_text(path)
    if user_root is not None:
        for path in _walk(Path(user_root), ('.json',)):
            if not _is_draft(path):
                yield _read_text(path)
    queue = context.get('queue')
    if queue is not None:
        try:
            running, pending = queue.get_current_queue_volatile()
        except AttributeError:
            running, pending = queue.get_current_queue()
        for row in list(running) + list(pending):
            yield json.dumps(row, default=str)
    if context.get('canvas') is not None:
        # The canvases name files by their own name as well (a picture from the input folder on a card).
        from .canvas_store import held_texts
        try:
            yield from held_texts(context['canvas'])
        except OSError as error:
            raise ScanIncomplete('The canvas file could not be read.') from error


def register_routes(server, web, folder_paths, context):
    """The Settings page's cleanup: GET the list, POST the confirmed list; the earlier pictures one by one."""
    import asyncio
    from . import private_store
    headers = {'Cache-Control': 'no-store'}

    async def view_revalidates(request, handler):
        # A picture or video ComfyUI serves is checked again on every use, so the browser keeps no copy of a file
        # that was deleted; an unchanged file still answers 304.
        response = await handler(request)
        if request.path in ('/view', '/api/view') and 'Cache-Control' not in response.headers:
            response.headers['Cache-Control'] = 'private, no-cache'
        return response
    app = getattr(server, 'app', None)
    if getattr(web, 'middleware', None) is not None and app is not None and not getattr(server, '_freevideo_view_revalidates', False):
        view_revalidates = web.middleware(view_revalidates)
        try:
            app.middlewares.append(view_revalidates)
            server._freevideo_view_revalidates = True
        except (AttributeError, RuntimeError):
            pass

    @server.routes.get('/freevideo/private/review')
    async def private_review(request):
        try:
            result = await asyncio.to_thread(review, context())
        except OSError:
            return web.json_response({'error': 'unavailable'}, status=503, headers=headers)
        return web.json_response(dict(result, enabled=private_store.deletion_enabled()), headers=headers)

    @server.routes.post('/freevideo/private/clean')
    async def private_clean(request):
        try:
            value = await request.json()
            result = await asyncio.to_thread(clean, context(), value.get('tokens') if isinstance(value, dict) else None)
        except (OSError, ValueError, TypeError) as error:
            return web.json_response({'error': str(error)}, status=400, headers=headers)
        return web.json_response(result, headers=headers)

    def here(request):
        # The pictures in the input folder itself may be the user's own: shown and deleted on this computer only. To
        # another device the calls are not there, and its Settings does not show the group.
        from .comfy_monitor import from_this_machine
        if not from_this_machine(request):
            raise web.HTTPNotFound(headers=headers)

    @server.routes.get('/freevideo/private/legacy')
    async def private_legacy(request):
        here(request)
        return web.json_response(dict(items=await asyncio.to_thread(legacy, context()['input_root'])), headers=headers)

    @server.routes.get('/freevideo/private/legacy-view')
    async def private_legacy_view(request):
        here(request)
        # One of the listed pictures, for Settings to show before it is deleted, on either host (FreeVideo's own page
        # service has no /view). Read-only; any other name is not found; the browser keeps no copy. Another site's page
        # (its <img>) may neither show one nor learn whether a name is there: only the page's own requests read.
        if request.headers.get('Sec-Fetch-Site', 'none') not in ('same-origin', 'none'):
            return web.Response(status=403, headers=headers)
        input_root = context()['input_root']
        name = request.query.get('name')
        stack = contextlib.ExitStack()
        try:
            file, kind = await asyncio.to_thread(stack.enter_context, legacy_open(input_root, name))
        except LookupError:
            return web.Response(status=404, headers=headers)
        with stack:
            response = web.StreamResponse(headers=dict(headers, **{'Content-Type': kind, 'X-Content-Type-Options': 'nosniff'}))
            await response.prepare(request)
            while True:
                chunk = await asyncio.to_thread(file.read, 1 << 20)
                if not chunk:
                    break
                await response.write(chunk)
            await response.write_eof()
            return response

    @server.routes.post('/freevideo/private/forgotten')
    async def private_forgotten(request):
        # The page's own prompt history: which of its prompts belonged only to works deleted for good.
        try:
            value = await request.json()
            prompts = value.get('prompts') if isinstance(value, dict) else None
            if not isinstance(prompts, list) or len(prompts) > 1000:
                raise ValueError('Invalid list')
            result = await asyncio.to_thread(private_store.forgotten, prompts)
        except (OSError, ValueError, TypeError) as error:
            return web.json_response({'error': str(error)}, status=400, headers=headers)
        return web.json_response({'forget': result}, headers=headers)

    def cache_roots():
        from .paths import data_root
        return [data_root() / 'input-cache', data_root() / 'tuning' / 'conditioning']

    @server.routes.get('/freevideo/private/cache')
    async def private_cache(request):
        from .input_cache import limit_bytes
        from .paths import data_root
        usage = await asyncio.to_thread(private_store.cache_usage, cache_roots())
        return web.json_response(dict(usage, limit=limit_bytes(data_root() / 'input-cache'), busy=generating()), headers=headers)

    @server.routes.post('/freevideo/private/cache-limit')
    async def private_cache_limit(request):
        try:
            value = await request.json()
            chosen = value.get('bytes') if isinstance(value, dict) else None
            if type(chosen) is not int or not 256 * 2**20 <= chosen <= 2**40:
                raise ValueError('Invalid size')
            await asyncio.to_thread(private_store.set_setting, 'cache_bytes', chosen)
        except (OSError, ValueError, TypeError) as error:
            return web.json_response({'error': str(error)}, status=400, headers=headers)
        return web.json_response({'limit': chosen}, headers=headers)

    def generating():
        queue = context().get('queue')
        try:
            running, pending = queue.get_current_queue() if queue is not None else ([], [])
        except Exception:
            running, pending = [], []
        image = getattr(server, '_freevideo_image_gen', None)
        try:
            image_busy = bool(image is not None and (image.busy() or bool(image.pending)))
        except Exception:
            image_busy = False
        return bool(running or pending) or image_busy

    @server.routes.post('/freevideo/private/cache-clear')
    async def private_cache_clear(request):
        # Not while something is being made: a running request may be reading or writing these files.
        if generating():
            return web.json_response({'error': 'busy'}, status=409, headers=headers)
        freed = await asyncio.to_thread(private_store.clear_cache, cache_roots())
        return web.json_response({'freed_bytes': freed}, headers=headers)

    @server.routes.post('/freevideo/private/legacy-delete')
    async def private_legacy_delete(request):
        here(request)
        try:
            value = await request.json()
            result = await asyncio.to_thread(legacy_delete, context(), value.get('name') if isinstance(value, dict) else None)
        except (OSError, ValueError, TypeError) as error:
            return web.json_response({'error': str(error)}, status=400, headers=headers)
        return web.json_response(result, headers=headers)


def release_attachments(context, names):
    """After a conversation is deleted: remove the chat pictures it named, with their name records, when no other
    conversation, job, card or open page names them. Returns how many went."""
    from . import private_store
    wanted = {name for name in names if isinstance(name, str) and re.fullmatch(r'[0-9a-f]{64}\.(?:png|jpg|jpeg|webp)', name)}
    if not wanted:
        return 0
    since = private_store.mark()
    try:
        held = _held(context)
    except OSError:
        logging.warning('[FreeVideo] Kept the pictures of a deleted conversation: a record could not be read.')
        return 0
    removed = 0
    for name in sorted(wanted):
        if ('asset', name[:64]) in held:
            continue
        with private_store.LOCK:
            if private_store.claimed(('asset', name[:64]), since):
                continue
            for relative in ('freevideo/agent/assets/' + name, 'freevideo/agent/assets/.' + name + '.json'):
                status, _ = private_store.safe_remove(context['input_root'], relative, folders=0)
                removed += status == 'removed'
    return removed


def user_directory():
    """The user folder of this process's files folder, or None without one."""
    try:
        from . import host
        folder_paths = host.folders()
        return folder_paths.get_user_directory()
    except (ImportError, AttributeError):
        return None


def input_directory():
    """The input folder of this process's host (ComfyUI or FreeVideo's page service), or None without one."""
    try:
        from . import host
        return host.folders().get_input_directory()
    except (ImportError, AttributeError):
        return None


def refs_in(values, input_root):
    """The input-relative names, in FreeVideo's own naming, of the files under ``input_root`` that ``values`` (paths,
    or records holding paths) point at. Anything else is left out."""
    from . import private_store
    if input_root is None:
        return []
    try:
        base = Path(os.path.realpath(input_root))
    except OSError:
        return []
    found = []

    def walk(value):
        if isinstance(value, str):
            try:
                relative = Path(os.path.realpath(value)).relative_to(base).as_posix() if os.path.isabs(value) else value
            except (ValueError, OSError):
                return
            if private_store.classify(relative):
                found.append(relative)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)
    walk(values)
    return list(dict.fromkeys(found))


def hold(owner_id, values=(), *, receipts=(), input_root=None):
    """Record that ``owner_id`` (video:<run>, image:<file>) uses the FreeVideo input files ``values`` point at and the
    input-cache ``receipts`` its run wrote or read, so deleting it can remove them. Never raises."""
    from . import private_store
    try:
        root = input_root if input_root is not None else input_directory()
        refs = refs_in(values, root)
        derived = [row for row in receipts if private_store._derived_ok(row)]
        if refs or derived:
            private_store.hold(owner_id, refs=refs, derived=derived)
    except Exception:
        logging.warning('[FreeVideo] Could not note the files a request uses.', exc_info=True)


def release_owner(owner_id, context=None, *, input_root=None):
    """The user deleted what ``owner_id`` made: remove the input files and cached encodings only it used. A file any
    record, queued job or open page still names stays. When a record cannot be read nothing is released now, and the next
    cleanup tries again. ``owner_id`` may be a list: every record is then read once, not once for each of them."""
    from . import private_store
    try:
        try:
            context = dict(context if context is not None else default_context())
            if input_root is not None:
                context['input_root'] = input_root
            return _release(owner_id, context)
        except OSError as error:
            logging.warning('[FreeVideo] Kept the files of a deleted work until the next cleanup: a record could not be read (%s).',
                            type(error).__name__)
            private_store.release_later(owner_id)
    except Exception:
        logging.warning('[FreeVideo] Could not release what a deleted work held.', exc_info=True)
    return None


def _release(owner_id, context, *, root=None):
    from . import private_store
    from .paths import data_root
    names = [owner_id] if isinstance(owner_id, str) else list(owner_id)
    held = [private_store.owner(name, root=root, strict=True) for name in names]
    if not any(row['refs'] or row['derived'] for row in held):
        return None
    since = private_store.mark()
    # Records and pages only: release itself leaves what another owner holds, and this owner is the one going.
    keep = scan(output_root=context.get('output_root'), user_root=context.get('user_root'),
                queue=context.get('queue'), extra=context.get('extra', ()), roots=context.get('roots', ()),
                canvas=context.get('canvas'))
    keep |= private_store.pinned(root=root)
    released = private_store.release(owner_id, input_root=context['input_root'], cache_root=data_root() / 'input-cache',
                                     keep=keep, since=since, root=root)
    scrub_draft(context.get('user_root'), context['input_root'])
    return released


def _release_waiting(context, *, root=None):
    """The works deleted while a record could not be read: what only they used goes now."""
    from . import private_store
    try:
        for owner_id in private_store.release_pending(root=root):
            try:
                _release(owner_id, context, root=root)
            except Exception as error:      # this one waits on; the others, and the cleanup itself, go on
                logging.warning('[FreeVideo] Files of a deleted work still wait for a cleanup (%s).', type(error).__name__)
        private_store.release_pending(root=root)            # those released are off the list
    except OSError as error:
        logging.warning('[FreeVideo] The deleted works that wait could not be read (%s).', type(error).__name__)


def default_context():
    """run_sweep's arguments for the running host (ComfyUI or FreeVideo's page service)."""
    from . import host
    folder_paths = host.folders()
    server = host.server()
    image = getattr(server, '_freevideo_image_gen', None)
    return dict(input_root=folder_paths.get_input_directory(), output_root=folder_paths.get_output_directory(),
                user_root=folder_paths.get_user_directory(), queue=getattr(server, 'prompt_queue', None),
                extra=image.held_tokens() if image is not None and hasattr(image, 'held_tokens') else (),
                roots=held_roots(), canvas=canvas_path())


def canvas_path():
    """The canvas file every cleanup reads (scan's ``canvas``): the one the canvas routes store canvases in."""
    from .canvas_routes import default_path
    return default_path()


def canvas_tokens(path):
    """What the canvases name: their cards, removed cards and versions, snapshots and undo. Raises ScanIncomplete when
    the canvas file exists but cannot be read, so nothing is removed on a partial answer."""
    from .canvas_store import held_texts
    try:
        texts = held_texts(path)
    except OSError as error:
        raise ScanIncomplete('The canvas file could not be read.') from error
    found = set()
    for text in texts:
        found |= tokens(text)
    return found


def held_roots():
    """Folders of records outside ComfyUI's own: what the page keeps in the engine's user data (its unsent editor
    saves name uploaded files)."""
    from . import user_store
    return (user_store.root(),)


def release_tokens(context, tokens, *, since=None):
    """Remove at once the FreeVideo files of an item the user deleted (a card) that nothing else uses: no record,
    queued job or open page names them. Anything still used stays for the cleanup to look at again. Returns how many
    files went."""
    from . import private_store
    wanted = {tuple(token.split(':', 1)) for token in tokens if isinstance(token, str) and ':' in token}
    if not wanted:
        return 0
    since = private_store.mark() if since is None else since  # from when the user deleted the item
    try:
        held = _held(context)
    except OSError:
        logging.warning('[FreeVideo] Kept the files of a deleted card: a record could not be read.')
        return 0
    removed = 0
    with private_store.LOCK:
        for row in private_store.candidates(context['input_root']):
            token = (row['kind'], row['key'])
            if token not in wanted or token in held or private_store.claimed(token, since):
                continue
            if row['kind'] == 'upload':
                status = private_store.remove_upload(context['input_root'], row['key'])[0]
            else:
                status = private_store.safe_remove(context['input_root'], row['path'],
                                                   folders=4 if row['kind'] == 'agent' else 1)[0]
            removed += status == 'removed'
    if removed:
        scrub_draft(context.get('user_root'), context['input_root'])
    return removed
