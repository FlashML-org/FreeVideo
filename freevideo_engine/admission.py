"""Atomic host-memory admission for the central, in-process GPU queue."""
from dataclasses import dataclass
from threading import Lock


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

    def __post_init__(self):
        if not all(_bytes(value) for value in
                   (self.host_ram_bytes, self.commit_bytes, self.pinned_bytes)):
            raise ValueError('Envelope sizes must be nonnegative integer bytes')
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


@dataclass(frozen=True)
class Held:
    """What the processes of one owner (a card's worker) hold already, all of it missing from the probe's headroom:
    memory of their own, commit, and clean file pages the system can take back."""
    ram_bytes: int
    commit_bytes: int
    mapped_bytes: int = 0


class AdmissionLedger:
    """Reserve full peaks until confirmed exit.

    A task's peak is that of its owner's processes, model and all. What they hold already (`held`, {owner: Held}) is
    gone from the live headroom, so only the rest of the peak is still to come; without it the first video was counted
    twice, and so was a model an idle card kept for its next one. An owner that is not known, or whose processes cannot
    be read, gets no credit. The caller owns probe freshness, system reserves and the single central coordinator;
    this lock is not a cross-process or cross-installation resource lease.
    """

    def __init__(self, probe, held=None):
        self._probe, self._held = probe, held
        self._lock = Lock()
        self._reservations = {}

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
            if ram_need > free or commit_need > commit:
                return False
            self._reservations[task_id] = envelope, owner
            return True

    def release(self, task_id) -> None:
        with self._lock:
            self._reservations.pop(task_id, None)
