"""Who is using the GPU: one register for the whole server process.

Everything that puts work on the GPU says so here (begin/end), and everything that needs to know whether
the GPU is free asks here (busy). Until each service registers itself, the old ways of telling
are plugged in as probes, one per kind, so the answer is the same as before from the first day.

The queue calls the steward, when one is set, right before a task's GPU work starts (prepare) and when the
queue has nothing left (idle). The steward keeps models resident and makes room only for what the next task
needs (the GPU steward); without one, nothing happens and work runs as before.

    ACTIVITY.begin(kind, task=None, owner=None, yields=False, device=None) -> token     ACTIVITY.end(token)
    with ACTIVITY.using(kind, task=..., owner=..., yields=False): ...
    ACTIVITY.probe(kind, function, yields=False, name=None) -> remove()   function() -> bool, the old "is it
                                                             busy" check; of one name the latest is asked
    ACTIVITY.busy(*kinds, exclude_owner=None, yielding=False, device=None) -> bool   no kinds: any kind
    ACTIVITY.holders() -> [{token, kind, task, owner, since, yields[, device]}]   device only when the use named one
    ACTIVITY.listen(callback) -> remove()                    callback(holders) after every begin and end, on the
                                                             register's own thread, in order (never under a caller's lock)
    ACTIVITY.flush(timeout)                                  wait until every change so far reached the listeners
    ACTIVITY.steward = object with prepare(kind, task) and idle()

A use may name its card as device ('local:cuda:<uuid>'); None says nothing about where it runs, UNPLACED that it has
no card yet (a video waiting for one). busy() without device counts every holder, as before; with device=X it counts
the holders on X and those that name none (not knowing where, every card counts them), and leaves out the holders on
another card and the unplaced ones. Probes follow the same rule through the device they were added with.

A use that yields (music, sound separation: a video that starts stops them) is listed but does not make the
GPU busy for others, unless busy() is asked with yielding=True. Of several probes with one kind and name only the
latest added counts; when that one yields, the name is not asked without yielding=True.
"""
from contextlib import contextmanager
import itertools
import logging
import queue
import threading
import time

# video: the video model and its encoder and decoder; image: picture models; vlm: the prompt and question
# model; audio: music, sound separation, voices; encode, setup and other: the rest (compilation, installs).
UNPLACED = 'unplaced'   # a device value: queued, no card yet
KINDS = ('video', 'image', 'vlm', 'audio', 'encode', 'setup', 'other')
_LOG = logging.getLogger(__name__)


class Activity:
    def __init__(self, *, clock=time.time):
        self.clock = clock
        self.lock = threading.Lock()
        self._holders = {}
        self._probes = {}
        self._listeners = []
        self._failed_probes = set()
        self._tokens = itertools.count(1)
        self._changes = queue.Queue()
        self._notifier = None
        self.steward = None

    @staticmethod
    def _kind(kind):
        if kind not in KINDS:
            raise ValueError('Unknown GPU activity kind: %r' % (kind,))
        return kind

    def begin(self, kind, *, task=None, owner=None, yields=False, device=None):
        with self.lock:
            token = next(self._tokens)
            self._holders[token] = dict(token=token, kind=self._kind(kind), task=task, owner=owner, since=self.clock(),
                                        yields=bool(yields))
            if device is not None:
                self._holders[token]['device'] = device
        self._changed()
        return token

    def end(self, token):
        """End one use; ending an unknown or already ended token does nothing."""
        with self.lock:
            removed = self._holders.pop(token, None) is not None
        if removed:
            self._changed()

    @contextmanager
    def using(self, kind, *, task=None, owner=None, yields=False, device=None):
        token = self.begin(kind, task=task, owner=owner, yields=yields, device=device)
        try:
            yield token
        finally:
            self.end(token)

    def probe(self, kind, function, *, yields=False, name=None, device=None):
        """Add an old busy check for a kind; returns a function that removes it. Checks of the same kind and name
        (the host and the Agent's queue both watch the host's queue) are asked once, the latest added; removing one
        leaves the others. A probe may name the device it speaks for (UNPLACED: what waits for a card); busy(device=X)
        leaves out the probes of another device, as it leaves out the holders there."""
        self._kind(kind)
        entry = (function, bool(yields), name, device)
        with self.lock:
            self._probes.setdefault(kind, []).append(entry)

        def remove():
            with self.lock:
                if entry in self._probes.get(kind, ()):
                    self._probes[kind].remove(entry)
        return remove

    def busy(self, *kinds, exclude_owner=None, yielding=False, device=None):
        kinds = kinds or KINDS
        for kind in kinds:
            self._kind(kind)
        with self.lock:
            if any(h['kind'] in kinds and (exclude_owner is None or h['owner'] != exclude_owner)
                   and (yielding or not h['yields'])
                   and (device is None or h.get('device') is None or h['device'] == device)
                   for h in self._holders.values()):
                return True
            probes, named = [], set()
            for kind in kinds:
                for function, yields, name, where in reversed(self._probes.get(kind, ())):
                    if name is not None:
                        if (kind, name) in named:
                            continue   # an older probe of this name: only the latest counts
                        named.add((kind, name))
                    if device is not None and where is not None and where != device:
                        continue
                    if yielding or not yields:
                        probes.append((kind, function))
        for kind, function in probes:
            try:
                if function():
                    return True
            except Exception:  # noqa: BLE001 - an unreadable old source counts as free, as before
                if (kind, function) not in self._failed_probes:
                    self._failed_probes.add((kind, function))
                    _LOG.warning('A GPU busy check for %s failed', kind, exc_info=True)
        return False

    def holders(self):
        with self.lock:
            return [dict(h) for h in sorted(self._holders.values(), key=lambda h: h['token'])]

    def listen(self, callback):
        with self.lock:
            self._listeners.append(callback)

        def remove():
            with self.lock:
                if callback in self._listeners:
                    self._listeners.remove(callback)
        return remove

    def _changed(self):
        # begin and end are often called while the queue holds its own lock: listeners hear about it on this
        # register's thread instead, so a listener that reads the queue can never wait on the caller.
        with self.lock:
            if not self._listeners:
                return
            snapshot = [dict(h) for h in sorted(self._holders.values(), key=lambda h: h['token'])]
            if self._notifier is None or not self._notifier.is_alive():
                self._notifier = threading.Thread(target=self._notify, name='gpu-activity', daemon=True)
                self._notifier.start()
            # Queued under the same lock the change was made under, so listeners hear changes in their order.
            self._changes.put(snapshot)

    def _notify(self):
        while True:
            snapshot = self._changes.get()
            try:
                with self.lock:
                    listeners = list(self._listeners)
                for callback in listeners:
                    try:
                        callback(snapshot)
                    except Exception:  # noqa: BLE001 - a listener never fails the work it watches
                        _LOG.warning('A GPU activity listener failed', exc_info=True)
            finally:
                self._changes.task_done()

    def flush(self, timeout=5.):
        """Wait (at most timeout seconds) until listeners have heard every change made so far."""
        deadline = time.monotonic() + timeout
        while self._changes.unfinished_tasks and time.monotonic() < deadline:
            time.sleep(.005)

    # The steward ---------------------------------------------------------------------------------------
    def prepare(self, kind, task):
        """Before a task's GPU work starts: the steward may make room for it. Never fails the task."""
        steward = self.steward
        if steward is None:
            return
        try:
            steward.prepare(kind, task)
        except Exception:  # noqa: BLE001
            _LOG.warning('The GPU steward could not prepare a task', exc_info=True)

    def idle(self):
        """The queue has nothing left: the steward may warm models."""
        steward = self.steward
        if steward is None:
            return
        try:
            steward.idle()
        except Exception:  # noqa: BLE001
            _LOG.warning('The GPU steward failed on idle', exc_info=True)


ACTIVITY = Activity()
