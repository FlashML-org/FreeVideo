"""Several files asked for as one thing: everything a chosen stack still lacks, in the one download queue.

model_store's queue knows rows. A *batch* says which rows belong together, for which stack they were asked, and that the
person still wants them. It is kept in the same file (`model-queue.json`, under `batches`, its files under `files`) with the
same lock, so two windows, the page service and the downloader see one state. An older FreeVideo keeps what it does not
know there and never touches these files.

Every file is one row, named by its content: two stacks that share a file share the row, and it is fetched once. A download
only adds files. It never replaces one that is there, and nothing here switches to what was fetched: a batch whose files are
all there says `downloaded`, and who asked decides what happens then. Progress is added up from the rows, not kept twice.
"""
import json
import os
from pathlib import Path
import re
import time
import types

from . import disk_space, download_parts
from .long_paths import io_path
from .model_store import LIVE, ModelError, Provider

# Room kept free on every disk the files go to, beside the files themselves.
RESERVE = 2 * 2**30
# Reasons that would stop every other file of the batch in the same way: the rest is not tried one by one.
STANDSTILL = ('disk_space', 'offline', 'disk_failed', 'disk_away')
SMALL = 64 * 2**20          # up to this size a copy already on the computer is copied, a larger one linked


def digest(row):
    """What a file is known by: its SHA-256; the few small files listed by a git hash name theirs beside it."""
    return row.get('sha256') or row.get('download_sha256')


def row_id(row):
    return 'file-' + digest(row)


def merged(files):
    """{row id: file} of rows with `path`: the same content under several names is one file with several targets."""
    found = {}
    for row in files:
        if not digest(row):
            raise ModelError('no_checksum')
        entry = found.setdefault(row_id(row), dict({key: row[key] for key in row if key not in ('path', 'state', 'have')}, targets=[]))
        if entry['bytes'] != row['bytes']:
            raise ModelError('no_checksum')
        if str(row['path']) not in entry['targets']:
            entry['targets'].append(str(row['path']))
    return found


class Files(Provider):
    """The rows of all batches. `engine_root`: the installation. `used()`: the files (rows with `path`) of every stack that is
    in use or can be gone back to, or None when that cannot be told; without it nothing is ever removed."""
    kind = 'file'
    AGAIN = 5.          # seconds a file found ready is not looked at again: the queue asks several times for every file

    def __init__(self, folder, engine_root=None, used=None, clock=time.monotonic):
        self.folder, self.engine_root = Path(folder), Path(engine_root if engine_root is not None else folder)
        self.used, self.clock = used, clock
        self._seen = {}

    # --- what is there ---------------------------------------------------------------------------------------------
    def table(self):
        try:
            value = json.loads((self.folder / 'model-queue.json').read_text(encoding='utf-8'))
            files = value.get('files')
            return {key: row for key, row in files.items() if isinstance(row, dict) and row.get('targets')} if isinstance(files, dict) else {}
        except (OSError, ValueError, AttributeError):
            return {}

    def look(self, row, notes=None):
        """(ready, bytes there) of one file, by the notes; the first of its targets counts for what is there."""
        from . import video_weights
        notes = video_weights.notes(self.engine_root) if notes is None else notes
        said = [video_weights.state(dict(row, path=Path(target)), notes) for target in row['targets']]
        return all(state == 'ready' for state, _ in said), max(there for _, there in said)

    def rows(self):
        now, notes, found = self.clock(), None, []
        for key, row in self.table().items():
            seen = self._seen.get(key)
            if seen is None or now - seen[0] > self.AGAIN:
                if notes is None:
                    from . import video_weights
                    notes = video_weights.notes(self.engine_root)
                seen = (now, *self.look(row, notes))
                self._seen.pop(key, None)
                if seen[1]:             # only that: a file that has just arrived is seen at once
                    self._seen[key] = seen
            found.append(dict(id=key, kind=self.kind, bytes=row['bytes'], have_bytes=seen[2], ready=seen[1], needs=[]))
        return found

    def begun(self, key):
        row = self.table()[key]
        return [dict(path=target, bytes=row['bytes'], digest=digest(row)) for target in row['targets']]

    def ids_for(self, tier=None, options=None):
        return []                # a purpose is answered by the chosen stack, not by what happens to be listed

    # --- fetching --------------------------------------------------------------------------------------------------
    def run(self, key, progress, check):
        row = self.table().get(key)
        if row is None:
            raise ModelError('unknown_model')
        self._seen.pop(key, None)
        total = row['bytes']
        for target in row['targets']:
            check()
            self._one(dict(row, path=Path(target)), total, progress, check)
        progress(total, total)

    def _one(self, row, total, progress, check):
        from . import video_weights
        path = row['path']
        notes = video_weights.notes(self.engine_root)
        said, there = video_weights.state(row, notes)
        if said == 'ready':
            return
        if said == 'other':
            raise ModelError('other_file', dict(file=path.name))
        waiting = self._waiting(row, there, progress, check)
        if said == 'unsure':
            waiting.wait()              # gigabytes are read
            if not _matches(path, row, total, progress, check):
                raise ModelError('other_file', dict(file=path.name))      # not ours to move: it may be in use as it is
            return video_weights.note(self.engine_root, row, ours=video_weights.fetched(path, notes))
        source = known_copy(row, notes)
        if source is not None:
            waiting.wait()
        if source is None or not _take(source, row, check):
            if row.get('here'):
                raise ModelError('copy_gone')           # said to need no download: asked for again, it is counted
            free = disk_space.free_bytes(path.parent)
            if free < row['bytes'] - there + min(RESERVE, 256 * 2**20):
                raise ModelError('disk_space', dict(folder=str(path.parent), need=row['bytes'] - there, free=free))
            self._fetch(row, progress, check, waiting)
        video_weights.note(self.engine_root, row, ours=True)

    def _waiting(self, row, there, progress, check):
        """Waits while a video or a picture is being made, as the picture models' download does; `anyway` goes on beside it."""
        from .image_gen import image_download, image_pack
        waiting = image_pack._Background(types.SimpleNamespace(
            engine_root=self.engine_root, generation_busy=None, lease_holder=lambda: image_download.lease_holder(self.engine_root),
            resume_anyway=types.SimpleNamespace(is_set=getattr(check, 'anyway', lambda: False)),
            _set=lambda state, reason: progress(waiting.at, row['bytes'], reason)), _Stop(check))
        waiting.at = there
        return waiting

    def _fetch(self, row, progress, check, waiting):
        from . import model_places
        from .image_gen import image_pack
        path = row['path']
        io_path(path.parent).mkdir(parents=True, exist_ok=True)
        plan = image_pack._download_plan(self.engine_root)
        plan.update(quiet=True)
        ask = dict(row, sha256=digest(row))

        def moved(current, *_, **__):
            waiting.at = current
            progress(current, row['bytes'])
            check()
        try:
            image_pack._transfer(plan, model_places.current(plan, ask), path, moved, waiting.check, waiting)
        except image_pack.PackError as error:
            reason = error.reason
            if reason == 'write_failed' and disk_space.free_bytes(path.parent) < row['bytes']:
                reason = 'disk_space'
            raise ModelError(reason) from error
        io_path(path.with_name(path.name + '.partial.source.json')).unlink(missing_ok=True)

    # --- removing --------------------------------------------------------------------------------------------------
    def remove(self, key):
        from . import video_weights
        row = self.table().get(key)
        if row is None:
            raise ModelError('unknown_model')
        targets = [Path(target) for target in row['targets']]
        kept = protected(self.folder, self.used)
        if any(kept.holds(target) for target in targets):
            raise ModelError('in_use')
        notes = video_weights.notes(self.engine_root)
        ours = []
        for target in targets:
            said, _ = video_weights.state(dict(row, path=target), notes)
            if not video_weights.fetched(target, notes):
                continue
            if said == 'unsure':
                raise ModelError('cannot_tell')       # it cannot be looked at now, or was touched since: whose it is stays open
            if said == 'ready':
                ours.append(target)
        there = [target for target in targets if os.path.lexists(io_path(target))]
        if there and not ours:
            raise ModelError('not_ours')          # it was here before, or something else was put in its place
        for target in targets:
            for path in (target,) * (target in ours) + (target.with_name(target.name + '.partial'),
                                                        target.with_name(target.name + '.partial.source.json')):
                io_path(path).unlink(missing_ok=True)
            download_parts.forget(target.with_name(target.name + '.partial'))
        self._seen.pop(key, None)


class _Stop:
    """image_pack's stop event, asked of the queue: looking at it raises what the queue says (paused, cancelled, ending)."""
    def __init__(self, check):
        self.check = check

    def is_set(self):
        self.check()
        return False

    def wait(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.check()
            time.sleep(min(.5, seconds))


def _matches(path, row, total, progress, check):
    from . import network

    def moved(current, *_):
        progress(current, total, 'checking')
        check()
    try:
        return network.hash_file(io_path(path), discard_cache=True, progress=moved) == digest(row)
    except OSError as error:
        raise ModelError('not_readable') from error


def known_copy(row, notes):
    """A file of this content elsewhere on the computer that an installation noted and that is unchanged since, or None."""
    from . import video_weights
    for name, found in notes.items():
        for note in found:
            if isinstance(note, dict) and note.get('sha256') == digest(row) and note.get('bytes') == row['bytes'] and name != str(row['path']):
                other = dict(path=Path(name), bytes=row['bytes'], sha256=digest(row), git_blob=note.get('git_blob'))
                if video_weights.state(other, notes)[0] == 'ready':
                    return other['path']
    return None


def _take(source, row, check, *, fingerprint=None, told=None):
    """Link or copy a file that is already here, reading it once more on the way. False: fetch it instead. `fingerprint`: what
    the file was when its content was checked just now, so it is not read for that again; `told`: hears how far it is."""
    from . import local_models
    ask = dict(row, sha256=digest(row))
    methods = ['copy'] if row['bytes'] <= SMALL else ['hardlink', 'copy']
    for method in methods:
        check()
        if method == 'copy':
            free, folder = disk_space.free_bytes(row['path'].parent), row['path'].parent
            if free < row['bytes'] + min(RESERVE, 256 * 2**20):
                raise ModelError('disk_space', dict(folder=str(folder), need=row['bytes'], free=free))      # a download needs no less
        try:
            local_models.import_file(ask, row['path'], dict(source=str(source), digest=local_models.expected(ask), bytes=row['bytes'],
                                                            method=method, fingerprint=fingerprint),
                                     callback=told or (lambda *_, **__: check()))
            return True
        except (OSError, ValueError):
            continue
        finally:
            # Not glob.escape: one more standard-library module in the launcher, and the version before cannot take the small update.
            for part in io_path(row['path'].parent).glob(re.sub(r'([*?[])', r'[\1]', row['path'].name) + '.local-import-*'):
                part.unlink(missing_ok=True)            # a copy that was stopped: gigabytes nobody goes on with
    return False


def _links(source, target):
    """Whether a file here can stand at `target` without room of its own: linked, on the same disk and a file system that can."""
    from .local_models import can_link
    folder = Path(target).parent
    while not io_path(folder).is_dir() and folder != folder.parent:
        folder = folder.parent
    try:
        return can_link(source, folder)
    except OSError:
        return False


# --- batches --------------------------------------------------------------------------------------------------------
def _batches(value):
    found = value.get('batches')
    return found if isinstance(found, list) else value.setdefault('batches', []) if found is None else []


def _wanted(value, but=None):
    """The rows a batch that is not over still asks for."""
    return {key for batch in _batches(value) if batch['state'] == 'downloading' and batch['id'] != but for key in batch['rows']}


def _stop(value, batch):
    """End a batch: its rows leave the queue unless another batch wants them. What was fetched stays."""
    batch['state'] = 'stopped'
    still = _wanted(value)
    for key in batch['rows']:
        kept = value['rows'].get(key, {})
        if key not in still and kept.get('state') in (*LIVE, 'paused', 'failed'):
            kept.update(state='absent', reason=None, speed=0, more={})
        if key not in still and key in value['queue']:
            value['queue'].remove(key)


def _queue(value, key):
    kept = value['rows'].setdefault(key, {})
    if kept.get('state') not in ('queued', 'downloading', 'checking'):
        kept.update(state='queued', reason=None, more={}, speed=0, asked=time.time())
        kept.pop('anyway', None)
    if key not in value['queue']:
        value['queue'].append(key)


def room(files, notes, waiting=0):
    """What the disks lack for these files: [{folder, need, free}], a disk counted once however many folders are on it.
    `waiting`: bytes other downloads in the queue still have to write; they go to the disk of the first file."""
    from . import video_weights
    disks = {}
    for row in files.values():
        for number, target in enumerate(map(Path, row['targets'])):
            said, there = video_weights.state(dict(row, path=target), notes)
            if said in ('ready', 'unsure'):
                continue
            source = Path(row['here']) if row.get('here') else None
            if source is not None and row['bytes'] > SMALL and _links(source, target):
                continue
            entry = disks.setdefault(disk_space.disk_key(target.parent), dict(folder=str(target.parent), need=0))
            entry['need'] += row['bytes'] - (0 if source else there)
    short = []
    for number, entry in enumerate(disks.values()):
        entry['need'] += RESERVE + (waiting if number == 0 else 0)
        entry['free'] = disk_space.free_bytes(entry['folder'])
        if entry['free'] < entry['need']:
            short.append(entry)
    return short


def ask(store, stack, files, *, told_bytes=None, engine_root=None):
    """Ask for the files of a stack (rows with `path`, as video_weights.rows lists them). Returns the batch's view.

    Files already here are left out. Nothing is queued, and no byte fetched, when more is missing than the person was told,
    when a disk has no room for all of it, or when another file has one of the names. The same stack asked for twice is one
    batch. Asking for another stack ends the batch before it: what that one has fetched stays, and it does not go on."""
    from . import video_weights
    engine_root = Path(engine_root if engine_root is not None else store.folder)
    notes, wanted = video_weights.notes(engine_root), {}
    for key, row in merged(files).items():
        said = [video_weights.state(dict(row, path=Path(target)), notes) for target in row['targets']]
        other = [Path(target).name for target, (state, _) in zip(row['targets'], said) if state == 'other']
        if other:
            raise ModelError('other_file', dict(file=other[0]))
        if not all(state == 'ready' for state, _ in said):
            wanted[key] = dict(row, there=max(there for _, there in said))
            source = known_copy(dict(row, path=Path(row['targets'][0])), notes)
            if source is not None:
                wanted[key]['here'] = str(source)        # taken from there: nothing to download
    missing = sum(0 if row.get('here') else row['bytes'] - row['there'] for row in wanted.values())
    wanted = {key: {name: row[name] for name in row if name != 'there'} for key, row in wanted.items()}
    if told_bytes is not None and missing > told_bytes:
        raise ModelError('more_than_told', dict(bytes=missing, told=told_bytes))
    waiting = sum(max(0, row['bytes'] - max(row['have_bytes'], row['done'])) for row in store.table()['models']
                  if row['kind'] != Files.kind and row['state'] in LIVE)
    short = room(wanted, notes, waiting)
    if short:
        raise ModelError('disk_space', dict(disks=short))

    def change(value):
        batches = _batches(value)
        value['batches'] = batches
        same = next((batch for batch in batches if batch['state'] == 'downloading' and batch['stack'] == stack
                     and set(wanted) <= set(batch['rows'])), None)
        if same is None:
            for batch in batches:
                if batch['state'] == 'downloading':
                    batch['state'] = 'stopped'          # its rows are looked at once the new batch holds what it shares
            over = [batch for batch in batches if batch['state'] == 'stopped']
            same = dict(id='batch-%d' % (1 + max([int(b['id'].rsplit('-', 1)[1]) for b in batches] or [0])), stack=stack,
                        rows=sorted(wanted, key=lambda key: (wanted[key]['bytes'], key)), told_bytes=missing, state='downloading',
                        asked=time.time())
            batches.append(same)
            for batch in over:
                _stop(value, batch)
            value['batches'] = batches = batches[-20:]
        listed = value['files'] if isinstance(value.get('files'), dict) else {}
        known = {key for batch in batches for key in batch['rows']}
        value['files'] = {**{key: row for key, row in listed.items() if key in known}, **wanted}
        for key in same['rows']:
            if key in wanted:
                _queue(value, key)
        return same['id']
    return view(store, store.update(change, durable=True))


def cancel(store, batch_id):
    """End a batch. What it fetched, and the part of the file it was at, stay for the next time."""
    def change(value):
        batch = _find(value, batch_id)
        if batch['state'] == 'downloading':
            _stop(value, batch)
    store.update(change, durable=True)
    return view(store, batch_id)


def go_on(store, batch_id):
    """The person wants this batch to go on beside a generation, until it ends."""
    def change(value):
        _find(value, batch_id)['anyway'] = True
    store.update(change, durable=True)


def goes_on(store, key):
    return any(batch.get('anyway') and batch['state'] == 'downloading' and key in batch['rows'] for batch in _batches(store.read()))


def _find(value, batch_id):
    batch = next((batch for batch in _batches(value) if batch['id'] == batch_id), None)
    if batch is None:
        raise ModelError('unknown_batch')
    return batch


def failed(store, key, reason):
    """A file could not be fetched for a reason that holds for all of them: the rest of its batches is not tried."""
    if reason not in STANDSTILL or not _batches(store.read()):
        return

    def change(value):
        for batch in _batches(value):
            if batch['state'] == 'downloading' and key in batch['rows']:
                for other in batch['rows']:
                    kept = value['rows'].get(other, {})
                    if kept.get('state') == 'queued':
                        kept.update(state='failed', reason=reason, speed=0)
                        if other in value['queue']:
                            value['queue'].remove(other)
    store.update(change)


def mend(store):
    """What a downloader does when it starts: files a batch still wants and nobody is fetching wait in the queue again. That is
    a file that is gone, one whose place in the queue was lost, and one an older FreeVideo ended as unknown. A file that
    failed for a reason of its own waits for the person."""
    provider = store.providers.get(Files.kind)
    if provider is None or not _wanted(store.read()):
        return
    ready = {row['id'] for row in provider.rows() if row['ready']}

    def change(value):
        for key in sorted(_wanted(value) - ready, key=lambda key: (value.get('files', {}).get(key, {}).get('bytes', 0), key)):
            kept = value['rows'].get(key, {})
            if kept.get('state') == 'failed' and kept.get('reason') != 'unknown_model' or kept.get('state') == 'paused':
                continue
            _queue(value, key)
    store.update(change)


def view(store, batch_id):
    """A batch as a page draws it, added up from its rows: state (downloading, downloaded, failed, stopped), bytes, done,
    speed, files, files_done, reason (why it failed, or why it waits) and what the failure adds."""
    value = store.read()
    batch = _find(value, batch_id)
    rows = {row['id']: row for row in store.table()['models'] if row['id'] in batch['rows']}
    mine = [rows[key] for key in batch['rows'] if key in rows]
    ready = [row for row in mine if row['state'] == 'ready']
    broken = [row for row in mine if row['state'] == 'failed']
    live = [row for row in mine if row['state'] in LIVE]
    state = batch['state']
    if state == 'downloading':
        if len(ready) == len(batch['rows']):
            state = 'downloaded'
        elif broken and not live:
            state = 'failed'
    table = value.get('files') if isinstance(value.get('files'), dict) else {}
    load = [row for row in mine if not table.get(row['id'], {}).get('here')]          # the rest is taken from this computer
    first = broken[0] if state == 'failed' else next((row for row in live if row['state'] == 'downloading' and row['reason']), None)
    return dict(id=batch['id'], stack=batch['stack'], state=state, bytes=sum(row['bytes'] for row in load),
                done=sum(row['bytes'] if row['state'] == 'ready' else max(row['done'], row['have_bytes']) for row in load),
                speed=sum(row['speed'] for row in live), files=len(batch['rows']), files_done=len(ready),
                reason=first['reason'] if first else None,
                more=dict(value['rows'].get(first['id'], {}).get('more') or {}) if first else {})


class Kept:
    """Files no one may delete, known however they are written: another case, a link on the way, a short name. OSError when
    one of them cannot be looked at."""

    def __init__(self, paths):
        self.names, self.files = set(), set()
        for path in paths:
            self.names.add(self.name(path))
            found = self.file(path)
            if found:
                self.files.add(found)

    @staticmethod
    def name(path):
        return os.path.normcase(str(Path(path).resolve()))

    @staticmethod
    def file(path):
        try:
            info = os.stat(io_path(path))
        except (FileNotFoundError, NotADirectoryError):
            return None
        return (info.st_dev, info.st_ino) if info.st_ino else None

    def holds(self, path):
        try:
            return self.name(path) in self.names or self.file(path) in self.files
        except (OSError, RuntimeError) as error:
            raise ModelError('cannot_tell') from error


def protected(folder, used=None):
    """The files (Kept) no one may delete: those of the stacks `used()` names (in use, or to go back to) and of every batch that is
    not over. Raises when that cannot be told, so that nothing is deleted then."""
    try:
        value = json.loads((Path(folder) / 'model-queue.json').read_text(encoding='utf-8'))
        files = value.get('files') or {}
        kept = [target for key in _wanted(value) for target in files[key]['targets']]
    except FileNotFoundError:
        kept = []
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise ModelError('cannot_tell') from error
    try:
        rows = used() if used is not None else None
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ModelError('cannot_tell') from error
    if rows is None:
        raise ModelError('cannot_tell')
    try:
        return Kept([*kept, *(row['path'] for row in rows)])
    except (OSError, RuntimeError, KeyError, TypeError) as error:
        raise ModelError('cannot_tell') from error
