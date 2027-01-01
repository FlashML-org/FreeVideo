"""One table of every downloadable model, one queue, one set of actions.

The installer, Settings > Models, the image and canvas model lists and the missing-model prompt all read and write
this. The state lives in one file (`model-queue.json`, beside the installer's own files) so that whichever process
starts a download, the others see the same progress, and a download carries on, or is picked up again, after the
window that started it is closed. Standard library only: the installer and the page service import it before any
engine environment exists.

A *provider* knows one kind of model (video, image, fast, swap, subtitles, music, prompt, upscale; file: one of
the files a chosen stack lacks, model_batches): which rows it
has, how big they are, whether they are on disk, and how to fetch or remove one. The store adds the queue state and
the actions; it never downloads by itself. The downloader process (model_downloader.py) claims queued rows and runs
their providers.
"""
import json
import os
from pathlib import Path
import threading
import time

from . import shared_file
from .locking import runtime_lock

VERSION = 1
KINDS = ('video', 'image', 'fast', 'swap', 'subtitles', 'music', 'prompt', 'dubbing', 'upscale', 'lora', 'file', 'beside')
# absent: never chosen. queued: waits for the downloader. downloading / paused / checking: in progress.
# ready: on disk and verified. failed: stopped with a reason. unsupported: this machine cannot use it.
STATES = ('absent', 'queued', 'downloading', 'paused', 'checking', 'ready', 'failed', 'unsupported')
ACTIONS = ('install', 'pause', 'resume', 'cancel', 'delete')
LIVE = ('queued', 'downloading', 'checking')
AGAIN = 3               # times a row whose files went away is fetched again without a person

# What each action may start from, and where it goes. A cancel of a row that is not live leaves it alone.
TRANSITIONS = {
    'install': {'absent': 'queued', 'failed': 'queued', 'paused': 'queued', 'queued': 'queued'},
    'resume': {'paused': 'queued', 'failed': 'queued'},
    'pause': {'queued': 'paused', 'downloading': 'paused', 'checking': 'paused'},
    'cancel': {'queued': 'absent', 'downloading': 'absent', 'checking': 'absent', 'paused': 'absent', 'failed': 'absent'},
    'delete': {'ready': 'absent', 'failed': 'absent', 'paused': 'absent', 'absent': 'absent'},
}


class ModelError(Exception):
    def __init__(self, reason, more=None):
        super().__init__(reason)
        self.reason, self.more = reason, more


class Provider:
    """What a kind of model supplies. Rows are dicts: id, kind, bytes, have_bytes, needs=[ids], ready, unsupported
    (a reason or None), reused (optional) when its file was the user's own before, and made (optional): bytes written here
    from what is on the disk already, which take room and no download. `run` fetches one row:
    progress(done, total) is called as bytes arrive and check() raises Paused / InterruptedError to stop; the files
    already written are kept. `remove` deletes its files."""
    kind = None
    video_model = False         # whether `kind` is the id of a video model of its own (video_models), a kind for each

    def rows(self):
        raise NotImplementedError

    def run(self, row_id, progress, check):
        raise NotImplementedError

    def remove(self, row_id):
        raise NotImplementedError

    def cancelled(self, row_id):
        """A row that stood still was given up, so no run() hears of it. Most keep what is there: installing goes on from it."""

    def failed(self, row_id, error):
        """(reason, more) of a run that ended with `error`: what its row says of it."""
        from .failure_details import error_name
        return getattr(error, 'reason', None) or 'failed', dict(getattr(error, 'more', None) or {}, error=error_name(error))

    def files(self, row_id):
        """What a row is made of for finding it in a folder the user already has: dicts with file, bytes, sha256 or
        git_blob and `target` (where it goes). Empty when the files cannot be matched by content."""
        return []

    def begun(self, row_id):
        """Where a download of this row that ended before its time leaves what it had: dicts with path (of the finished file),
        bytes and digest, and own=True where only FreeVideo writes in that folder (download_leftovers)."""
        return []

    def left(self, row_id):
        """When something was last written of what cancelled() would delete and could not, or None when nothing is there."""
        return None

    def ids_for(self, tier=None, options=None):
        """The row ids a request for this kind needs (the one place that maps a purpose to files)."""
        return [row['id'] for row in self.rows()]


class Paused(Exception):
    """Raised from check() to stop a download without losing what was written."""


class Cancelled(InterruptedError):
    """Raised from check() to stop a download that was cancelled."""


_last_read = {}         # the text of each queue file as it was last read here


class Store:
    def __init__(self, folder, providers=()):
        self.folder = Path(folder)
        self.path = self.folder / 'model-queue.json'
        self.providers, self.kinds = {}, {}       # kinds: {row: the kind it is of}, as far as a table has told
        for provider in providers:
            self.add(provider)

    def add(self, provider):
        if provider.kind not in KINDS and not provider.video_model:
            raise ValueError('Unknown model kind: ' + str(provider.kind))
        self.providers[provider.kind] = provider
        if provider.video_model:
            self.kinds[provider.kind] = provider.kind           # its one row has the same name

    # --- the file -----------------------------------------------------------------------------------------------
    def lock(self):
        return runtime_lock(self.folder / 'model-queue.lock', inherit=False, wait_seconds=10)

    def read(self, *, strict=False, tries=None):
        """The queue file, as an empty table when there is none. One that is there and cannot be read: as this process read it
        last, without waiting (windows and pages look again by themselves). `strict`, for what is written back: waited for,
        and raised."""
        key = str(self.path)
        try:
            text = shared_file.read_text(self.path, tries=tries or (shared_file.TRIES if strict else 1))
            value = json.loads(text)
            _last_read[key] = text
        except (FileNotFoundError, ValueError):
            _last_read.pop(key, None)
            value = {}
        except OSError:
            if strict:
                raise
            value = json.loads(_last_read.get(key, '{}'))
        if not isinstance(value, dict) or value.get('version') != VERSION:
            value = {}
        value.setdefault('version', VERSION)
        value.setdefault('queue', [])
        value.setdefault('rows', {})
        return value

    def _write(self, value, durable=False):
        value['updated'] = time.time()
        partial = self.path.with_name(self.path.name + '.%d.part' % os.getpid())
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            with partial.open('w', encoding='utf-8') as stream:
                stream.write(json.dumps(value, ensure_ascii=False, indent=1) + '\n')
                if durable:                       # what the person asked for outlives a power loss; progress need not
                    stream.flush()
                    os.fsync(stream.fileno())
            shared_file.replace(partial, self.path)
        except OSError as error:
            error.pack_step = 'record'          # failure_details.image_pack_write_details: which write it was
            raise

    def update(self, change, durable=False):
        """Read, change and write under the lock; `change(value)` returns what the caller wants back."""
        with self.lock():
            value = self.read(strict=True)      # one that cannot be read is not written over as an empty one
            answer = change(value)
            self._write(value, durable)
            return answer

    # --- the table ----------------------------------------------------------------------------------------------
    def table(self, ids=None):
        """Every row as the page draws it: the provider's facts plus the queue's state. `ids`: who asks for these only does not have
        the files of every other kind looked for."""
        saved = self.read()
        rows, kinds = [], {self.kinds.get(row_id) for row_id in ids or [None]}
        for kind, provider in self.providers.items():
            if None not in kinds and kind not in kinds:
                continue
            for row in provider.rows():
                self.kinds[row['id']] = kind
                rows.append(self._row(row, saved['rows'].get(row['id'], {})))
        return dict(models=rows, queue=[item for item in saved['queue'] if item in {row['id'] for row in rows}])

    def _row(self, row, kept):
        state = kept.get('state', 'absent')
        if row.get('unsupported'):
            state, kept = 'unsupported', dict(kept, reason=row['unsupported'])
        elif row.get('ready') and state not in LIVE:
            state = 'ready'
        elif state == 'ready' and not row.get('ready'):
            state = 'absent'                  # the files are gone: say so, do not keep claiming they are there
        total = row.get('bytes', 0)
        done = kept.get('done', 0) if state in ('queued', 'downloading', 'paused', 'checking', 'failed') else (
            total if state == 'ready' else 0)
        reused = bool(kept.get('reused') or row.get('reused')) and state == 'ready'
        return dict(id=row['id'], kind=row['kind'], bytes=total, have_bytes=row.get('have_bytes', 0), state=state,
                    done=done, total=kept.get('total', total) if state != 'ready' else total,
                    speed=kept.get('speed', 0) if state == 'downloading' else 0, reason=kept.get('reason'),
                    needs=list(row.get('needs', ())), can=self.can(state, reused), reused=reused, made=row.get('made', 0),
                    **self._short(state, kept), **self._moving(row, kept),
                    **{key: row[key] for key in ('folder', 'away', 'left', 'fresh') if key in row})        # of a kind that can be saved elsewhere

    @staticmethod
    def _short(state, kept):
        """Of a download the disk had no room for: the free space it asks for, and what there was."""
        more = kept.get('more') or {}
        if state != 'failed' or kept.get('reason') != 'disk_space' or not all(isinstance(more.get(key), int) for key in ('need', 'free')):
            return {}
        return dict(short=dict(need=more['need'], free=more['free']))

    @staticmethod
    def _moving(row, kept):
        """Of a row whose files are to be brought to another place, `moving` {name}, also while it can be used where they are: how far that is."""
        if not row.get('moving'):
            return {}
        more, state = kept.get('more') or {}, kept.get('state')
        return dict(moving=dict(row['moving'], state=state if state in (*LIVE, 'paused', 'failed') else 'paused', reason=kept.get('reason'),
                                done=more.get('moved', 0), total=more.get('to_move', 0), **Store._short(state, kept)))

    @staticmethod
    def can(state, reused=False):
        """A model that came from the user's own folder is never deleted from here: it is not ours to remove."""
        return [action for action, moves in TRANSITIONS.items() if state in moves and not (
            action == 'install' and state == 'queued') and not (action == 'delete' and reused)]

    # --- actions ------------------------------------------------------------------------------------------------
    def act(self, row_id, action):
        if action not in ACTIONS:
            raise ModelError('unknown_action')
        row = next((r for r in self.table([row_id])['models'] if r['id'] == row_id), None)     # of its kind alone: a pause waits for no other's files
        if row is None:
            raise ModelError('unknown_model')
        if action == 'delete' and row['reused']:
            raise ModelError('reused')
        if action == 'delete' and row['state'] == 'ready':
            self.providers[row['kind']].remove(row_id)
        wanted = TRANSITIONS[action].get(row['state'])
        if wanted is None:
            raise ModelError('not_now')
        needs = [need for need in row['needs'] if action in ('install', 'resume')]

        def change(value):
            value['rows'].setdefault(row_id, {}).pop('again', None)         # a person asks: counted from the beginning (ask_again)
            for item in needs + [row_id]:
                self._move(value, item, wanted if item == row_id else 'queued', only_absent=item != row_id)
            return wanted
        answer = self.update(change)
        if wanted == 'absent' and row['state'] in ('queued', 'paused', 'failed'):
            self.providers[row['kind']].cancelled(row_id)
        return answer

    def _move(self, value, row_id, state, only_absent=False):
        kept = value['rows'].setdefault(row_id, {})
        if only_absent and kept.get('state', 'absent') not in ('absent', 'failed'):
            return
        if state == 'queued' and kept.get('state', 'absent') in ('absent', 'ready'):
            kept.update(done=0, total=0, speed=0)       # from the beginning: not the count of a download that ended
        kept.update(state=state, reason=None, more={})
        if state == 'queued':
            kept.pop('anyway', None)
            kept.pop('dropped', None)
            kept['asked'] = time.time()
            if row_id not in value['queue']:
                value['queue'].append(row_id)
        else:
            if state == 'absent':
                kept.update(done=0, total=0, speed=0, dropped=time.time())      # when a person gave it up (download_leftovers)
                kept.pop('reused', None)
            if row_id in value['queue']:
                value['queue'].remove(row_id)

    @staticmethod
    def _counted(kept, done, total):
        """How far a download is, in the bytes of when it was asked for: one that goes on after a stop or a restart may count only
        what is still to come, and what it says then is not to look like less than before. Asked for anew it begins at 0."""
        whole = max(kept.get('total') or 0, total)
        if total > 0:
            done += whole - total
        return dict(done=min(whole, max(kept.get('done') or 0, done)), total=whole)

    # --- what the downloader calls --------------------------------------------------------------------------------
    def claim(self):
        """The first queued row whose needs are ready, now marked downloading; None when nothing is waiting."""
        ready = {row['id'] for row in self.table()['models'] if row['state'] == 'ready'}

        def change(value):
            for row_id in value['queue']:
                kept = value['rows'].get(row_id, {})
                needs = self._needs(row_id)
                if kept.get('state') == 'queued' and set(needs) <= ready:
                    kept.update(state='downloading', started=time.time(), speed=0)
                    return row_id
            return None
        return self.update(change)

    def mark_reused(self, row_id, sources):
        """Say that a row's files came from folders the user keeps (their paths): such a row cannot be deleted here."""
        def change(value):
            value['rows'].setdefault(row_id, {})['reused'] = sorted(set(sources))
        self.update(change)

    def _needs(self, row_id):
        for provider in self.providers.values():
            for row in provider.rows():
                if row['id'] == row_id:
                    return list(row.get('needs', ()))
        return []

    def report(self, row_id, done, total, speed=0, reason=None, more=None):
        """Progress of a running row. `reason` says why it stands still (a picture is being made), or None. `more`: what else
        its kind says of the moment (the check of a file, and how far it is), kept as it is and replaced each time."""
        def change(value):
            kept = value['rows'].setdefault(row_id, {})
            if kept.get('state') in ('downloading', 'queued'):
                # Queued: stopped and asked for again before the running download looked, so it simply goes on.
                kept.update(self._counted(kept, done, total), state='downloading', speed=speed, reason=reason, more=dict(more or {}))
            return kept.get('state')
        return self.update(change)

    def finish(self, row_id, state, reason=None, more=None, *, fetched=None):
        """`more`: what a failure also says (its report, the room it needed). `fetched`: (done, total) as last heard, for a row
        whose last progress could not be written."""
        if state not in ('ready', 'failed', 'paused', 'absent'):
            raise ValueError(state)

        def change(value):
            kept = value['rows'].setdefault(row_id, {})
            if kept.get('state') in ('paused', 'absent') and state in ('ready', 'failed'):
                state_now = kept['state']             # the user paused or cancelled while it ran: that stays
            elif kept.get('state') == 'queued' and state != 'ready':
                state_now = 'queued'                  # stopped, and asked for again while it was ending: it runs again
            else:
                state_now = state
            kept.update(state=state_now, reason=reason if state_now == 'failed' else None, speed=0,
                        more=dict(more or {}) if state_now == 'failed' else {})
            if fetched is not None and state_now not in ('queued', 'absent'):
                kept.update(self._counted(kept, fetched[1] if state_now == 'ready' else fetched[0], fetched[1]))
            kept.pop('anyway', None)
            if state_now != 'queued' and row_id in value['queue']:
                value['queue'].remove(row_id)
            return state_now
        return self.update(change)

    def give_up(self, row_id, reason, more=None):
        """No downloader can be started for a waiting row: it fails, where finish() is a run that ended."""
        def change(value):
            kept = value['rows'].setdefault(row_id, {})
            if kept.get('state') in LIVE:
                kept.update(state='failed', reason=reason, speed=0, more=dict(more or {}))
                kept.pop('anyway', None)
                value['queue'] = [item for item in value['queue'] if item != row_id]
            return kept.get('state')
        return self.update(change)

    def go_on(self, row_id):
        """The user wants a download that waits for a generation to go on beside it, until it ends."""
        def change(value):
            kept = value['rows'].setdefault(row_id, {})
            if kept.get('state') in LIVE:
                kept['anyway'] = True
            return kept.get('state')
        return self.update(change)

    def dropped(self, row_id):
        """Whether a person cancelled or deleted it; a row whose files went away in any other way still says how it ended."""
        return self.read()['rows'].get(row_id, {}).get('state') == 'absent'

    def forget_dropped(self, row_ids):
        """These are wanted again, and are asked for in a moment: an earlier cancelling of them says nothing any more."""
        def change(value):
            for name in row_ids:
                if value['rows'].get(name, {}).get('state') == 'absent':
                    del value['rows'][name]
        if any(map(self.dropped, row_ids)):
            self.update(change, durable=True)

    def ask_again(self, row_ids):
        """Fetch rows that nobody gave up and whose files are not here, without a person: AGAIN times each, then the row fails
        and a person decides. Counted in the queue file, whoever asks and however often the computer is started."""
        gone = {row['id'] for row in self.table()['models'] if row['state'] == 'absent'}
        asked = dict.fromkeys(name for row_id in row_ids for name in (*self._needs(row_id), row_id) if name in gone)

        def change(value):
            for name in asked:
                kept = value['rows'].setdefault(name, {})
                if kept.get('state', 'ready') != 'ready':
                    continue            # asked for, or given up, just now
                again = kept.get('again', 0)
                if again >= AGAIN:
                    kept.update(state='failed', reason='taken', more={}, speed=0)
                    continue
                self._move(value, name, 'queued')
                kept['again'] = again + 1
        self.update(change, durable=True)

    def run_again(self, row_id):
        """A person wants what its next run does although it is here: its files are brought to another place (video_part_pack)."""
        self.update(lambda value: self._move(value, row_id, 'queued'), durable=True)

    def deleted(self, row_id=None):
        """A person deleted models beside this queue: its rows that say they are here, and are not, say so. Of the one named, a download
        that stopped is over as well: what it had is gone."""
        gone = {row['id'] for row in self.table()['models'] if row['state'] == 'absent'} | {row_id}

        def change(value):
            for name in gone:
                state = value['rows'].get(name, {}).get('state')
                if state == 'ready' or name == row_id and state in ('paused', 'failed'):
                    value['rows'][name].update(state='absent', done=0, total=0, speed=0, reason=None)
                    value['rows'][name].pop('more', None)
        self.update(change)

    def goes_on(self, row_id):
        return bool(self.read()['rows'].get(row_id, {}).get('anyway'))

    def stopped(self, row_id):
        """What check() should raise for a running row: Paused, Cancelled or nothing."""
        state = self.read()['rows'].get(row_id, {}).get('state')
        return Paused() if state == 'paused' else Cancelled('cancelled') if state == 'absent' else None

    def requeue(self, row_id):
        """A row whose download was interrupted from outside (not by the user) waits in the queue again."""
        def change(value):
            kept = value['rows'].setdefault(row_id, {})
            if kept.get('state') in ('downloading', 'checking'):
                kept.update(state='queued', speed=0)
                if row_id not in value['queue']:
                    value['queue'].insert(0, row_id)
            return kept.get('state')
        return self.update(change)

    def recover(self):
        """A downloader that died leaves rows 'downloading'; the next one puts them back in the queue."""
        def change(value):
            for row_id, kept in value['rows'].items():
                if kept.get('state') in ('downloading', 'checking'):
                    kept['state'] = 'queued'
                    if row_id not in value['queue']:
                        value['queue'].insert(0, row_id)
        self.update(change)

    # --- what the page service and the task executor call ------------------------------------------------------
    def missing(self, request):
        """The row ids a request still needs. request: {kinds: [...], tier: str|None, options: {...}|None}."""
        wanted = []
        rows = {row['id']: row for row in self.table()['models']}
        for kind in request.get('kinds', ()):
            provider = self.providers.get(kind)
            if provider is None:
                continue
            for row_id in provider.ids_for(request.get('tier'), request.get('options') or {}):
                for item in [*rows.get(row_id, {}).get('needs', ()), row_id]:
                    if item in rows and rows[item]['state'] not in ('ready', 'unsupported') and item not in wanted:
                        wanted.append(item)
        return wanted

    def subscribe(self, callback, interval=2.0):
        """Call callback(id, old_state, new_state) when a row changes; returns a stop() function. A change made by
        another process is seen through the file's modification time."""
        stop = threading.Event()
        last = {row['id']: row['state'] for row in self.table()['models']}

        def watch():
            mark = None
            while not stop.wait(interval):
                try:
                    stamp = self.path.stat().st_mtime_ns
                except OSError:
                    stamp = None
                if stamp == mark:
                    continue
                mark = stamp
                for row in self.table()['models']:
                    if last.get(row['id']) != row['state']:
                        old, last[row['id']] = last.get(row['id']), row['state']
                        callback(row['id'], old, row['state'])
        threading.Thread(target=watch, name='freevideo-model-watch', daemon=True).start()
        return stop.set
