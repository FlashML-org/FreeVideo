"""Atomic host-memory admission for the central, in-process GPU queue."""
from dataclasses import dataclass, field
from threading import Lock
import time


def _bytes(value):
    return type(value) is int and value >= 0


@dataclass(frozen=True)
class Envelope:
    """Future whole-task peaks supplied by the resource planner.

    host_ram_bytes includes resident pinned storage. commit_bytes includes
    non-pinned host and future GPU/WDDM commit; pinned_bytes is charged to
    commit separately, exactly once. These are peaks, not planner free budgets.
    """
    host_ram_bytes: int
    commit_bytes: int
    pinned_bytes: int
    # Of the pinned storage, what a run that starts with less memory free does without. 0: it is not tried on less.
    flexible_bytes: int = 0

    def __post_init__(self):
        if not all(_bytes(value) for value in
                   (self.host_ram_bytes, self.commit_bytes, self.pinned_bytes, self.flexible_bytes)):
            raise ValueError('Envelope sizes must be nonnegative integer bytes')
        if self.flexible_bytes > self.pinned_bytes:
            raise ValueError('Only pinned storage is flexible')
        if self.pinned_bytes > self.host_ram_bytes:
            raise ValueError('Pinned storage must be included in the host RAM peak')


@dataclass(frozen=True)
class HostMemory:
    """Fresh usable headroom after system reserves and applicable host caps.

    The probe must bound physical RAM by cgroup/user limits and supply Windows
    commit headroom separately. A platform without a commit counter may use
    its usable physical headroom as a conservative commit bound. Missing or
    invalid measurements deny admission; swap never extends physical RAM.
    """
    free_ram_bytes: int
    commit_headroom_bytes: int
    # What is available before the reserves are taken off, and the reserve: how far into it a run has gone.
    available_bytes: int | None = field(default=None, compare=False)
    reserve_bytes: int | None = field(default=None, compare=False)
    # Whether the system counts commit apart (Windows); elsewhere the figure above only repeats the memory's.
    commit_measured: bool = field(default=False, compare=False)


@dataclass(frozen=True)
class Held:
    """What the processes of one owner (a card's worker) hold already, all of it missing from the probe's headroom:
    memory of their own, commit, and clean file pages the system can take back."""
    ram_bytes: int
    commit_bytes: int
    mapped_bytes: int = 0


# The estimate of what a video holds chooses when it starts; it does not keep a card idle. A video whose own working
# memory fits beside the others is tried although the locked weights do not: its planner locks what is free by then.
TRY_AT_ONCE_BYTES = 4 << 30       # short by no more: at once (what an estimate has over a measured run)
SETTLED_SECONDS = 60.             # short by more: once the others have run this long, so that what they hold is seen
TIGHT_SECONDS = 2.                # below the system's reserve for this long, or below half of it at all, is short of memory


class AdmissionLedger:
    """Reserve full peaks until confirmed exit.

    A task's peak is that of its owner's processes, model and all. What they hold already (`held`, {owner: Held}) is
    gone from the live headroom, so only the rest of the peak is still to come; without it the first video was counted
    twice, and so was a model an idle card kept for its next one. An owner that is not known, or whose processes cannot
    be read, gets no credit. The caller owns probe freshness, system reserves and the single central coordinator;
    this lock is not a cross-process or cross-installation resource lease.
    """

    def __init__(self, probe, held=None, clock=time.monotonic):
        self._probe, self._held, self._clock = probe, held, clock
        self._lock = Lock()
        self._reservations = {}
        self._since = {}        # task id -> when it was reserved
        self._tried = None      # the task that runs on less than its estimate, one at a time
        self._low_since = None  # since when the system's reserve is being used
        self._short = {}        # task id -> what it needs and what is free, when memory alone keeps it waiting

    def _measure(self):
        """The headroom, and what each owner held both before and after it was read: memory given back or taken in between
        must not count as free and as held."""
        if self._held is None:
            return self._probe(), {}
        before = self._held()
        memory = self._probe()
        after = self._held()
        return memory, {owner: Held(*(min(getattr(row, name), getattr(after[owner], name))
                                      for name in ('ram_bytes', 'commit_bytes', 'mapped_bytes')))
                        for owner, row in before.items() if owner in after}

    def try_reserve(self, task_id, envelope, owner=None, measured=None) -> bool:
        """measured: a dict shared by the questions of one pass, so that a long queue measures once: what a pass admits
        has not started before the pass ends."""
        measured = {} if measured is None else measured
        if not isinstance(envelope, Envelope):
            raise TypeError('Admission requires a complete Envelope')
        with self._lock:
            previous = self._reservations.get(task_id)
            if previous is not None:
                if previous[0] != envelope:
                    raise ValueError('Release a task before changing its envelope')
                return True
            self._short.pop(task_id, None)
            if measured.get('failed'):
                return False
            try:
                if 'now' not in measured:
                    measured['failed'] = True
                    measured['now'] = self._measure()
                    measured['failed'] = False
                memory, held = measured['now']
                free, commit = memory.free_ram_bytes, memory.commit_headroom_bytes
            except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
                return False
            if not _bytes(free) or not _bytes(commit):
                return False
            ram_need = commit_need = 0
            for reserved, by in [*self._reservations.values(), (envelope, owner)]:
                has = held.get(by, Held(0, 0))
                ram_need += max(0, reserved.host_ram_bytes - has.ram_bytes)
                commit_need += max(0, reserved.commit_bytes + reserved.pinned_bytes - has.commit_bytes)
            # Two workers can map the same file: its pages are free once.
            free += max((row.mapped_bytes for row in held.values()), default=0)
            short = max(ram_need - free, commit_need - commit)
            if short > 0:
                if not self._may_try(envelope, short):
                    by_commit = commit_need - commit > ram_need - free
                    self._short[task_id] = dict(needed_bytes=commit_need if by_commit else ram_need,
                                                free_bytes=commit if by_commit else free)
                    return False
                self._tried, self._low_since = task_id, None
            self._reservations[task_id] = envelope, owner
            self._since[task_id] = self._clock()
            return True

    def reserve_first(self, task_id, envelope, owner=None) -> bool:
        """Reserve the peak of a task that try_reserve just found short of memory, with nothing else reserved: it starts all the
        same, on what is free, and whatever asks after it is measured against its full peak. False where something is reserved
        or the memory could not be read: then nobody can say what fits beside it."""
        with self._lock:
            if self._reservations or task_id not in self._short:
                return False
            del self._short[task_id]
            self._reservations[task_id] = envelope, owner
            self._since[task_id] = self._clock()
            return True

    def _may_try(self, envelope, short):
        """Beside others only, and one at a time: with nothing beside it a run is planned for the whole computer anyway."""
        if not self._reservations or self._tried is not None or short > envelope.flexible_bytes:
            return False
        now = self._clock()
        return short <= TRY_AT_ONCE_BYTES or all(now - since >= SETTLED_SECONDS for since in self._since.values())

    def give_way(self):
        """The task that was tried on less than its estimate, once the computer is really short of memory while others
        run beside it: they were there first, and it is the one to stop. None otherwise."""
        with self._lock:
            if self._tried is None or len(self._reservations) < 2:
                self._low_since = None
                return None
            try:
                memory = self._probe()
                available, reserve = memory.available_bytes, memory.reserve_bytes
                commit_gone = memory.commit_measured and memory.commit_headroom_bytes <= 0
            except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
                return None
            if not _bytes(available) or not _bytes(reserve):
                return None
            if available >= reserve and not commit_gone:
                self._low_since = None
                return None
            now = self._clock()
            self._low_since = now if self._low_since is None else self._low_since
            # Reading files fills memory that the system takes back in a moment; half of the reserve gone is no such thing.
            if commit_gone or available < reserve // 2 or now - self._low_since >= TIGHT_SECONDS:
                return self._tried
            return None

    def short(self, task_id):
        """What a waiting task needs and what is free, when memory alone keeps it waiting; else None."""
        with self._lock:
            row = self._short.get(task_id)
            return dict(row) if row else None

    def release(self, task_id) -> None:
        with self._lock:
            self._reservations.pop(task_id, None)
            self._since.pop(task_id, None)
            self._short.pop(task_id, None)
            # The one that is left was there first for whatever starts next.
            if self._tried == task_id or len(self._reservations) < 2:
                self._tried = self._low_since = None
