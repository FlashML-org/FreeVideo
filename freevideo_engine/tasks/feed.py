"""The queue as every page and client sees it: one snapshot, one revision number, and a wake-up on each change.

The job store (agent/jobs.py) tells the feed of every saved change; the feed counts it (revision) and wakes
whoever is waiting, so a move, a pause or a task that starts or ends reaches every open page and every waiting
client at once instead of at its next poll. Nothing is computed when the change is heard: the snapshot is made
by whoever asks, off the changing thread, and shared between those who ask at the same moment.

    feed.snapshot(owner='page') -> {v, epoch, revision, as_of, paused, paused_at, counts, lines: {gpu, cpu}}
    feed.place(identity)        -> {state, line, position, turn, wait_seconds, estimate_seconds, held, paused} or None
    feed.pause() / feed.resume()         the whole queue: waiting tasks are held back, work in hand goes on
    feed.listen(callback) -> remove()    callback(revision), on the changing thread: only take note, never block
    feed.start() / feed.close()          a thread of its own reads the queue after each change, so what is expected
                                         of a job is written on it when it enters, whether or not anyone is looking
    with feed.subscribe() as waiter: await waiter.changed(timeout)     for asyncio code
    feed.wait(after, timeout) -> revision                              for threads

Each line lists its unfinished tasks in the order they take their turn: the ones at work, the waiting ones by
tier and place, then the ones set aside. A waiting entry gives its place (0 is next) and, when everything ahead
of it is known, the seconds until it starts. Pause is kept in its own small file next to the job store, so it
holds across a restart and no file an older version reads is changed.
"""
import asyncio
from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import threading
import time
import uuid

from ..locking import SOUND_TASKS
from ..run_still import TOLD
from .. import shared_file
from . import comfy_waiting, estimate as estimates, model
from .service import canvas_of, card_of, comfy_prompt, stopping

VERSION = 1
SHARE_SECONDS = .25      # snapshots asked for within this long of each other, with nothing changed, are one
COMFY_SECONDS = 1.       # how often the feed's reader compares ComfyUI's own queue with what it last saw
_LOG = logging.getLogger(__name__)
_PUBLIC = ('page', 'agent')


class _Waiter:
    """One asyncio listener: changed() returns True as soon as the queue changed since it last returned."""

    def __init__(self, loop):
        self.loop = loop
        self.event = asyncio.Event()

    def wake(self, revision):
        try:
            self.loop.call_soon_threadsafe(self.event.set)
        except RuntimeError:   # the loop is gone; its listener goes with it
            pass

    async def changed(self, timeout=None):
        try:
            await asyncio.wait_for(self.event.wait(), timeout)
        except asyncio.TimeoutError:
            return False
        finally:
            # Cleared after the wait, never before a read: a change made while the caller reads the queue
            # sets it again, so the caller reads once more and no change is lost.
            self.event.clear()
        return True


class Feed:
    def __init__(self, tasks, path=None, *, clock=time.time, comfy=None):
        self.tasks, self.jobs = tasks, tasks.jobs
        # Where ComfyUI's own queue is read (tasks/comfy_waiting.py): the job store's port unless given.
        self.comfy = comfy if comfy is not None else getattr(tasks.jobs, 'port', None)
        self._comfy_seen = None
        self._waits = True                # whether anything stood in line when the queue was last read
        self._memory_seen = {}, None      # as memory_changed reads it
        self._plugin_seen = None, [], [], []  # when last looked: the plugin run that had the card, the tasks installing packages, the silent ones
        self.path = Path(path) if path is not None else None
        self.clock = clock
        self.lock = threading.Lock()
        self.condition = threading.Condition(self.lock)
        # A new epoch with every start: a client that kept a revision from before a restart reads afresh.
        self.epoch = uuid.uuid4().hex[:12]
        self.revision = 0
        self._listeners = []
        self._shared = {}
        self._reader = None
        self._closed = False
        saved = self._read()
        self.paused_at = saved.get('paused_at') if saved.get('paused') is True else None
        self.jobs.paused = saved.get('paused') is True
        self.jobs.holds = True
        self.jobs.on_change = self._heard

    def start(self):
        """Read the queue after every change on a thread of this feed's own: the expectations of a job that just
        entered or started are written on it at once (tasks/estimate.py), and the next reader finds the
        snapshot ready."""
        with self.lock:
            if self._reader is not None and self._reader.is_alive():
                return
            self._closed = False
            self._reader = threading.Thread(target=self._read_changes, name='queue-feed', daemon=True)
            self._reader.start()

    def _read_changes(self):
        seen = -1
        while not self._closed:
            revision = self.wait(seen, COMFY_SECONDS)
            self.comfy_changed()
            self.memory_changed()
            self.plugin_changed()
            if revision == seen or self._closed:
                continue
            seen = revision
            try:
                self.snapshot('page')
            except Exception:  # noqa: BLE001 - the next change is read again
                _LOG.warning('The queue feed could not read the queue', exc_info=True)

    def comfy_changed(self):
        """Hear a change in ComfyUI's own queue (a video sent to it, started, taken out or put first): the feed has no
        word from ComfyUI, so its reader compares the queue's ids once a second and counts a change as any other."""
        try:
            now = comfy_waiting.signature(self.comfy, self._waits)
        except Exception:  # noqa: BLE001 - ComfyUI's queue unreadable for a moment: read again next time
            _LOG.debug('Could not read the queue', exc_info=True)
            return False
        before, self._comfy_seen = self._comfy_seen, now
        if before is None or before == now:
            return False
        self._heard()
        return True

    def memory_changed(self):
        """Hear that a video began or stopped waiting for memory, or that the figure moved: no job is saved then."""
        try:
            scheduler = self.jobs.scheduler()
            now = (scheduler.memory_waits(), scheduler.waits_alone()) if scheduler is not None else ({}, None)
        except Exception:  # noqa: BLE001 - read again next time
            return False
        before, self._memory_seen = self._memory_seen, now
        if before == now:
            return False
        self._heard()
        return True

    def plugin_changed(self):
        """Hear a plugin's run take the graphics card or let go of it: one a page started is no task of the store, and those
        waiting for the card name it. So is a node's packages being installed, and how long one has said nothing: its row is not saved for that."""
        from ..agent import plugin_jobs
        try:
            found = plugin_jobs.queue().holder()
            rows = [row for row in self.jobs.rows() if row['status'] == 'running']
            now = (found and (found['run'], found.get('quiet')), [row['id'] for row in rows if plugin_jobs.preparing(row)],
                   [(row['id'], plugin_jobs.quiet(row)['quiet']) for row in rows if plugin_jobs.quiet(row)],
                   [(row['id'], asked) for row in self.jobs.rows() if row['status'] in ('queued', 'running') and row['kind'] == plugin_jobs.KIND and (asked := plugin_jobs.asking(row))])
        except Exception:  # noqa: BLE001 - unreadable for a moment: read again next time, the other tasks' changes go on
            _LOG.debug('Could not read the plugins at work', exc_info=True)
            return False
        if now == self._plugin_seen:
            return False
        self._plugin_seen = now
        self._heard()
        return True

    def close(self):
        self._closed = True
        with self.condition:
            self.condition.notify_all()
        if self.jobs.on_change == self._heard:
            self.jobs.on_change = None
            self.jobs.holds = False

    # Changes -------------------------------------------------------------------------------------------
    def _heard(self, row=None):
        with self.condition:
            self.revision += 1
            revision = self.revision
            listeners = list(self._listeners)
            self.condition.notify_all()
        for callback in listeners:
            try:
                callback(revision)
            except Exception:  # noqa: BLE001 - a listener never fails the change it hears of
                _LOG.warning('A queue feed listener failed', exc_info=True)

    def listen(self, callback):
        with self.lock:
            self._listeners.append(callback)

        def remove():
            with self.lock:
                if callback in self._listeners:
                    self._listeners.remove(callback)
        return remove

    @contextmanager
    def subscribe(self):
        """An asyncio waiter on the running loop, removed on leaving the block."""
        waiter = _Waiter(asyncio.get_running_loop())
        remove = self.listen(waiter.wake)
        try:
            yield waiter
        finally:
            remove()

    def wait(self, after, timeout):
        """Block a thread until the revision passes `after`, the feed is closed, or the time is up; returns the
        revision."""
        deadline = time.monotonic() + max(0., timeout)
        with self.condition:
            while self.revision <= after and not self._closed:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.condition.wait(left)
            return self.revision

    # Pause ---------------------------------------------------------------------------------------------
    def _read(self):
        if self.path is None:
            return {}
        try:
            value = json.loads(shared_file.read_text(self.path))
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def _write(self):
        if self.path is None:
            return
        value = dict(v=VERSION, paused=self.jobs.paused, paused_at=self.paused_at)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(self.path.name + '.' + uuid.uuid4().hex[:8] + '.tmp')
            with temporary.open('w', encoding='utf-8') as stream:
                stream.write(json.dumps(value))
                stream.flush()
                os.fsync(stream.fileno())
            shared_file.replace(temporary, self.path)
        except OSError:
            # The pause still holds in this process; only a restart would forget it.
            _LOG.warning('Could not save whether the queue is paused', exc_info=True)

    def pause(self, paused=True):
        """Hold every waiting task back (or let them go again). Work already handed over is not touched."""
        paused = bool(paused)
        with self.lock:
            if self.jobs.paused == paused:
                return False
            self.jobs.paused = paused
            self.paused_at = self.clock() if paused else None
            self._write()
        # Nobody could have known when the waiting jobs would start: their first waits no longer count.
        self.tasks.disturb()
        self._heard()
        return True

    def resume(self):
        return self.pause(False)

    # Reading -------------------------------------------------------------------------------------------
    def _entry(self, row, position, wait, estimate, owner):
        waiting = row['status'] in ('waiting', 'queued')
        # Told to stop and not ended yet: cancelling, as a cancel sees it (service.stopping), so no page counts it again.
        state = 'cancelling' if stopping(row) else row['status']
        entry = dict(id=row['id'], kind=model.task_kind(row), state=state, origin=model.origin(row.get('client')),
                     priority=row.get('priority') if row.get('priority') in model.PRIORITIES else 'foreground',
                     held=self.tasks._aside(row), position=position, wait_seconds=model._number(wait),
                     estimate_seconds=model._number(estimate[0]),
                     estimate_source=estimate[1] if model._number(estimate[0]) is not None else None,
                     movable=state == 'waiting' and not row.get('_dispatching'),
                     estimate_range=None, wait_range=None,
                     # Among the first runs of its kind since FreeVideo started (loading and warming up): its time is
                     # not known well, nor the waits after it.
                     warming=row['id'] in self.tasks.warming,
                     created_at=row.get('created_at'), started_at=row.get('started_at'))
        if owner == 'page':
            spec = row.get('spec') or {}
            entry.update(label=spec.get('label') if isinstance(spec.get('label'), str) else None,
                         project=spec.get('project') if isinstance(spec.get('project'), str) else None,
                         # The canvas a canvas run came from: the canvas's "Cancel all tasks" takes only its own.
                         canvas=canvas_of(row),
                         # Where the row opens (the page's task rows go back to it): the card of a canvas run, and the
                         # ComfyUI prompt id of a run recorded from a graph (the page that sent it knows it by that id
                         # and its prompt; the task store keeps no prompt).
                         card=card_of(row), prompt_id=comfy_prompt(row))
            if row.get('page_chain'):
                # The view a video made in parts was asked for in; null when its request did not say.
                entry['view'] = spec.get('view')
                entry['chain'] = row.get('chain_id')
        if waiting and row['kind'] == 'generate':
            from .. import setup_under_way
            setup = setup_under_way.asked()
            if setup is not None:
                entry['model_wait'] = setup
        held_by = row.get('waiting_for') or self.jobs.behind_sound(row) if row['status'] == 'waiting' else None
        if held_by and held_by[0] in SOUND_TASKS:
            entry['waits_for'] = held_by[0]
        if row['status'] == 'waiting' and row.get('waiting_for') == ['model']:
            # Held back by the base video model's download: its progress is what the stage says while it waits.
            try:
                ask = getattr(self.jobs.port, 'video_model_wait', None)
                entry['model_wait'] = ask() if ask is not None else None
            except Exception:  # noqa: BLE001 - an unreadable table leaves the entry as any waiting one
                entry['model_wait'] = None
        if waiting:
            try:
                short = self.jobs.memory_wait(row)
            except Exception:  # noqa: BLE001 - it waits, whatever for
                short = None
            if short:
                entry['memory_wait'] = short
            try:
                alone = self.jobs.waits_alone(row)
            except Exception:  # noqa: BLE001 - it waits, whatever for
                alone = None
            if alone:
                entry['waits_alone'] = alone
        if owner == 'page':
            entry.update(self._plugin_words(row, entry))
        estimate_range, wait_range = self.tasks.ranges.get(row['id'], (None, None))
        if estimate_range and waiting:
            entry['estimate_range'] = [round(estimate_range[0], 1), round(estimate_range[1], 1)]
        if wait_range and entry['wait_seconds'] is not None:
            entry['wait_range'] = [round(wait_range[0], 1), round(wait_range[1], 1)]
        if not waiting:
            try:
                progress = self.jobs.progress(row)
            except Exception:  # noqa: BLE001 - a task whose engine cannot be read still stands in the list
                progress = {}
            fraction = model._number(progress.get('fraction'))
            # The engine's time left once it has come far enough, else what was expected less what has passed.
            remaining, engine = self.tasks.time_left_from(row, entry['estimate_seconds'], progress)
            entry.update(phase=progress.get('phase') if isinstance(progress.get('phase'), str) else state,
                         fraction=min(1., max(0., fraction)) if fraction is not None else None,
                         remaining_seconds=remaining,
                         # Its time left as a range (no time left from the engine, no runs of its own): low, high.
                         remaining_range=[round(estimate_range[0], 1), round(estimate_range[1], 1)]
                         if estimate_range and not engine else None,
                         # Its step, when the engine last said something, since when nothing of it has moved, and why it
                         # started over by itself (run_still): what a card says of a run whose percent stands still.
                         **({'step': progress['step']} if isinstance(progress.get('step'), dict) else {}),
                         **{key: progress[key] for key in TOLD if progress.get(key) is not None})
        return entry

    def _plugin_words(self, row, entry):
        """What the page says of plugins for this task: `waiting_on_plugin` {plugin, name, job}, the one that works on the
        graphics card this task waits for (`job`: its own task, None for one a page started); `plugin` {plugin, name, preparing} for a
        plugin node's own task, preparing while its packages are installed. `quiet`, in either: whole minutes
        that plugin has not said how far it is, once they are plugin_node_queue.QUIET."""
        from ..agent import plugin_jobs
        own = dict(plugin=dict(plugin_jobs.named(plugin_jobs.plugin_id_of(row)), preparing=plugin_jobs.preparing(row), **plugin_jobs.quiet(row), **plugin_jobs.asking(row))) if row['kind'] == plugin_jobs.KIND else {}
        if row['status'] != 'waiting' or entry['held'] or self.jobs.paused or not (self.tasks._line(row) == 'gpu' or plugin_jobs.on_card(row)):
            return own
        found = plugin_jobs.holding(row)
        if found is None or any((self.jobs.jobs.get(other) or {}).get('status') in model.ACTIVE for other in row.get('depends_on') or ()):
            return own
        job = next((other['id'] for other in self.jobs.rows() if other.get('plugin_run') == found['run']), None)
        return dict(own, waiting_on_plugin=dict(plugin_jobs.named(found['plugin']), job=job, **({'quiet': found['quiet']} if found.get('quiet') else {})))

    def _visible(self, row, owner):
        if owner in _PUBLIC:
            return True
        return row.get('client') == model.owner_client(owner)

    def _comfy_entries(self, owner):
        """Entries for the videos waiting in ComfyUI that the store does not hold (comfy_waiting.waiting)."""
        known = comfy_waiting.known_to_store(self.jobs)
        try:
            found = comfy_waiting.waiting(self.comfy, known)
        except Exception:  # noqa: BLE001 - the store's own tasks are listed whatever ComfyUI answers
            _LOG.debug('Could not read the queue', exc_info=True)
            return []
        from .. import setup_under_way
        setup = setup_under_way.asked()
        entries = []
        for place, item in enumerate(found):
            entry = dict(id=comfy_waiting.task_id(item['prompt_id']), kind='video', state='waiting', origin='comfy',
                         priority='foreground', held=False, position=place, wait_seconds=None, estimate_seconds=None,
                         estimate_source=None, movable=True, estimate_range=None, wait_range=None, warming=False,
                         created_at=None, started_at=None)
            if owner == 'page':
                entry.update(label=item['view'], project=None, canvas=None, card=None, prompt_id=item['prompt_id'],
                             rewrite=item.get('rewrite'))
            if setup is not None:
                entry['model_wait'] = setup
            entries.append(entry)
        return entries

    def _build(self, owner):
        with self.lock:
            revision, paused, paused_at = self.revision, self.jobs.paused, self.paused_at
        lines, counts = {}, dict(running=0, waiting=0, held=0)
        # ComfyUI runs its own queue before the store sends another video, so these come after the work in hand and
        # ahead of every task waiting in the store; the places after them move down by as many, and their waits are not
        # known (nothing is known of how long these take).
        comfy = self._comfy_entries(owner) if owner in _PUBLIC else []
        ahead = len(self._comfy_entries('agent')) if owner not in _PUBLIC else len(comfy)
        counts['waiting'] += ahead
        for name, rows in self.tasks.lineup().items():
            entries = []
            for row, position, wait, estimate in rows:
                if self.tasks._aside(row):
                    counts['held'] += 1
                elif row['status'] in ('waiting', 'queued'):
                    counts['waiting'] += 1
                else:
                    counts['running'] += 1
                if self._visible(row, owner):
                    entry = self._entry(row, position, wait, estimate, owner)
                    if name == 'gpu' and ahead and entry['position'] is not None:
                        entry.update(position=entry['position'] + ahead, wait_seconds=None, wait_range=None)
                    entries.append(entry)
            if name == 'gpu' and comfy:
                at = next((i for i, entry in enumerate(entries) if entry['position'] is not None or entry['held']), len(entries))
                entries[at:at] = comfy
            lines[name] = entries
        if comfy and 'gpu' not in lines:
            lines['gpu'] = comfy
        self._waits = counts['waiting'] > 0
        return dict(v=VERSION, epoch=self.epoch, revision=revision, as_of=self.clock(), paused=paused,
                    paused_at=paused_at, counts=counts, lines=lines)

    def snapshot(self, owner='page'):
        """The whole queue for an owner. 'page' sees every task with its label; 'agent' sees every task without
        labels or projects; a remote device sees its own tasks, with places counted over the whole line."""
        now = time.monotonic()
        with self.lock:
            shared = self._shared.get(owner)
            if shared is not None and shared[0] == self.revision and now - shared[1] < SHARE_SECONDS:
                return shared[2]
        value = self._build(owner)
        with self.lock:
            self._shared[owner] = (value['revision'], now, value)
            if len(self._shared) > 64:
                self._shared.pop(next(iter(self._shared)))
        return value

    def estimate(self, spec, kind=None):
        """How long a request would take if it were submitted now, by the same rules as the queue's own expected
        times (this machine's runs of the very same request, else the planner's time corrected by this machine's
        runs, else runs alike by size, else the planner's own time): {seconds, source: 'history' | 'planner' | None,
        cold, range}. range: [low, high] seconds when the request has no runs of its own to go by (the middle half of
        what the estimate came from, tasks/estimate.py spread), else None. spec is the normalized request, as it is stored on a job (agent/spec.normalize); kind defaults to
        spec['kind']. cold says whether it would start after another kind of GPU work (None: not known). Read only:
        nothing is queued or written."""
        from ..agent.jobs import GPU_ACTIVITY
        kind = kind or (spec or {}).get('kind') or 'generate'
        row = dict(id='estimate', kind=kind, spec=dict(spec or {}), status='waiting')
        rows = self.jobs.rows()
        gpu = GPU_ACTIVITY.get(kind)
        last = None
        if gpu is not None:
            working = [r for r in rows if r['status'] in model.ACTIVE and r['status'] not in ('waiting', 'queued')
                       and r.get('kind') in GPU_ACTIVITY]
            last = (GPU_ACTIVITY[max(working, key=lambda r: r.get('started_at') or 0.)['kind']] if working
                    else self.tasks._warmth(rows)(self.jobs.clock()))
        cold = last != gpu if last is not None and gpu is not None else None
        estimator = self.tasks._estimator(rows)
        # It would be one of the first runs of its group since FreeVideo started: estimated from such runs.
        group = estimates.shape(row)[0]
        ran = sum(1 for r in rows if r['status'] == 'succeeded' and type(r.get('started_at')) in (int, float)
                  and r['started_at'] >= self.tasks.born and estimates.shape(r)[0] == group)
        warming = ran + 1 if gpu is not None and ran < estimates.warming(group) else 0
        seconds, source = self.tasks.estimate_with_source(row, cold=cold, estimator=estimator, warming=warming)
        band = None
        if model._number(seconds) is not None and (kind != 'generate' or self.tasks._local(row)):
            band = estimates.spread(estimator, row, planner=self.tasks._planner(row), cold=cold)
        return dict(seconds=model._number(seconds), source=source if model._number(seconds) is not None else None, cold=cold,
                    range=[round(band[0], 1), round(band[1], 1)] if band and band[1] > band[0] else None)

    def place(self, identity):
        """Where one task stands now: what a waiting client tells its person, and for work in hand how long it still
        takes (the engine's own time left when it gives one, else the expected time less what has passed) and when
        it started. None when it is not in the queue.

        `position` counts everything before it, the work in hand included. `turn` counts the waiting ones only
        (0: the next to start; None for work in hand or one set aside): the number the queue panel shows."""
        value = self.snapshot('agent')
        for name, entries in value['lines'].items():
            standing = [e['id'] for e in entries if e['position'] is not None and not e['held']]
            for entry in entries:
                if entry['id'] == identity:
                    turn = standing.index(identity) if identity in standing else None
                    place = dict(state=entry['state'], line=name, position=entry['position'], turn=turn, held=entry['held'],
                                 wait_seconds=entry['wait_seconds'], estimate_seconds=entry['estimate_seconds'],
                                 paused=self.jobs.paused)
                    if entry.get('wait_range'):
                        place['wait_range'] = entry['wait_range']
                    if entry['state'] not in ('waiting', 'queued'):
                        left = entry.get('remaining_seconds')
                        # The snapshot may be a moment old: what was left then, less what has passed since.
                        place.update(remaining_seconds=(max(0., left - max(0., self.clock() - value['as_of']))
                                                        if left is not None else None),
                                     started_at=entry.get('started_at'))
                    return place
        return None


def changed_for(before, after):
    """Whether a task's place changed in a way its person should hear of at once: its turn, the pause, being
    set aside. The seconds alone do not count (they move all the time)."""
    keys = ('state', 'position', 'turn', 'held', 'paused')
    if before is None or after is None:
        return before is not after
    return any(before.get(k) != after.get(k) for k in keys)
