"""Pure central scheduling; executors own process startup and exit confirmation.

Callers use this only when gpu_pool.pool_enabled() is true. Single-device
installations keep their existing entry points, planning, environment and locks.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from threading import Lock
from typing import TYPE_CHECKING

from .admission import AdmissionLedger, Envelope

if TYPE_CHECKING:
    from .gpu_pool import Device


@dataclass
class Task:
    id: str
    kind: str
    envelope: Envelope | None
    depends_on: tuple = ()
    chain_id: str | None = None
    client_id: str = ''
    min_device_bytes: int = 0


class Scheduler:
    """Dispatch the earliest ready, fitting tasks in submission order.

    Devices are already eligible; their order is stable, with the installation
    default first. Dependencies require success, and each chain has at most
    one running block. A ready unknown-envelope task drains the running set
    before starting exclusively, so later arrivals cannot starve it.
    """

    def __init__(self, devices: list[Device], ledger: AdmissionLedger):
        self._devices = tuple(devices)
        if len({device.uuid for device in self._devices}) != len(self._devices):
            raise ValueError('Device UUIDs must be unique')
        self._ledger = ledger
        self._lock = Lock()
        self._pending = {}
        self._running = {}
        self._known = set()
        self._succeeded = set()
        self._cancelled = set()
        self._bindings = {}
        self._before = {}   # running task id -> (task, binding) as they were before dispatch(), for returned()
        self._down = set()
        self._lent = frozenset()     # cards the person left to other programs
        self._guests = set()         # cards other work is on (the prompt model)

    def submit(self, task: Task) -> None:
        if not isinstance(task.id, str) or not task.id:
            raise ValueError('Task id must be a nonempty string')
        if task.envelope is not None and not isinstance(task.envelope, Envelope):
            raise TypeError('Task envelope must be an Envelope or None')
        if type(task.min_device_bytes) is not int or task.min_device_bytes < 0:
            raise ValueError('Minimum device capacity must be nonnegative integer bytes')
        if isinstance(task.depends_on, str):
            raise ValueError('Dependencies must be a sequence of task ids')
        task = replace(task, depends_on=tuple(task.depends_on))
        if any(not isinstance(item, str) or not item or item == task.id for item in task.depends_on):
            raise ValueError('Dependencies must name other tasks')
        with self._lock:
            if task.id in self._known:
                raise ValueError('Task ids cannot be reused')
            self._known.add(task.id)
            self._pending[task.id] = task

    def cancel(self, task_id) -> str:
        """Running cancellations hold their device and peak until finished()."""
        with self._lock:
            if task_id in self._pending:
                del self._pending[task_id]
                self._bindings.pop(task_id, None)
                self._ledger.release(task_id)
                return 'queued'
            if task_id in self._running:
                self._cancelled.add(task_id)
                return 'running'
            return 'unknown'

    def mark_unavailable(self, device_uuid) -> None:
        """Stop placing work on a device whose executor exited; waiting tasks bound to it may move."""
        with self._lock:
            if device_uuid not in {device.uuid for device in self._devices}:
                return
            self._down.add(device_uuid)
            for task_id in [task_id for task_id, bound in self._bindings.items()
                            if bound == device_uuid and task_id in self._pending]:
                del self._bindings[task_id]

    def lend(self, uuids) -> None:
        """The devices that take no new task for now; a waiting task bound to one may go elsewhere."""
        with self._lock:
            self._lent = frozenset(uuids)
            for task_id in [task_id for task_id, bound in self._bindings.items() if bound in self._lent and task_id in self._pending]:
                del self._bindings[task_id]

    def borrow(self, needs):
        """A device with nothing on it for work that is no task here: its uuid, or None; also None where the host memory
        the work needs there (needs(device), an Envelope) is not free beside the tasks. The largest first, of equal ones
        the last (tasks take the first). It takes no task until give_back, and a task that must run alone does not start
        meanwhile; beside one that runs there is no device either, as nobody knows how much host memory it will use."""
        with self._lock:
            if any(task.envelope is None for task, _ in self._running.values()):
                return None
            busy = {device.uuid for _, device in self._running.values()} | self._guests | self._down | self._lent
            for device in sorted(reversed(self._devices), key=lambda item: -item.total_bytes):
                if device.uuid not in busy and self._ledger.try_reserve('guest ' + device.uuid, needs(device)):
                    self._guests.add(device.uuid)
                    return device.uuid
            return None

    def could_borrow(self, needs) -> bool:
        uuid = self.borrow(needs)
        if uuid is not None:
            self.give_back(uuid)
        return uuid is not None

    def guests(self) -> set:
        """The devices borrowed now."""
        with self._lock:
            return set(self._guests)

    def give_back(self, uuid) -> None:
        with self._lock:
            if uuid in self._guests:
                self._guests.discard(uuid)
                self._ledger.release('guest ' + uuid)

    def unplaceable(self) -> list[str]:
        """Waiting tasks that no remaining device can ever run."""
        with self._lock:
            alive = [device for device in self._devices if device.uuid not in self._down]
            return [task.id for task in self._pending.values()
                    if not any(device.total_bytes >= task.min_device_bytes for device in alive)]

    def reprioritize(self, task_ids) -> None:
        """Atomically reorder pending tasks without recycling their identities."""
        order = tuple(task_ids)
        with self._lock:
            if len(order) != len(self._pending) or set(order) != set(self._pending):
                raise ValueError('Reprioritization must name every pending task once')
            self._pending = {identity: self._pending[identity] for identity in order}

    def dispatch(self, skip=()) -> list[tuple[Task, Device]]:
        """skip: waiting tasks left out of this pass (a paused queue's, tasks/queue_hold.py): they keep their place,
        take no device and do not hold back the ones after them."""
        with self._lock:
            if any(task.envelope is None for task, _ in self._running.values()):
                return []
            busy = {device.uuid for _, device in self._running.values()} | self._guests | self._lent
            chains = {task.chain_id for task, _ in self._running.values() if task.chain_id is not None}
            free = [device for device in self._devices if device.uuid not in busy and device.uuid not in self._down]
            dispatched, measured = [], {}
            for task in list(self._pending.values()):
                if not free:
                    break
                if task.id in skip:
                    continue
                if not all(dependency in self._succeeded for dependency in task.depends_on):
                    continue
                if task.chain_id is not None and task.chain_id in chains:
                    continue
                binding = self._bindings.get(task.id)
                device = next((item for item in free
                               if item.total_bytes >= task.min_device_bytes
                               and (binding is None or item.uuid == binding)), None)
                if device is None:
                    continue
                before = task, binding
                if task.envelope is None:
                    if self._running or self._guests:
                        break
                elif not self._ledger.try_reserve(task.id, task.envelope, device.uuid, measured):
                    if self._running or self._guests or binding is not None:
                        continue
                    # Alone on an idle host the loose whole-task envelope may exceed what is free,
                    # or every byte the machine has. The task starts all the same, as on a single
                    # card, and its own planner admits or refuses it; its peak stays reserved, so that
                    # another starts beside it only where that fits. Where nothing could be measured
                    # it runs exclusively. A retry keeps waiting.
                    if not self._ledger.reserve_first(task.id, task.envelope, device.uuid):
                        task = replace(task, envelope=None)
                self._running[task.id] = (task, device)
                self._before[task.id] = before
                self._bindings[task.id] = device.uuid
                del self._pending[task.id]
                free.remove(device)
                if task.chain_id is not None:
                    chains.add(task.chain_id)
                dispatched.append((replace(task), device))
                if task.envelope is None:
                    break
            return dispatched

    def finished(self, task_id, ok: bool, retry: bool = False, alone: bool = False) -> None:
        """Confirm the attempt has stopped before releasing its resources.

        A failed retry joins the queue tail, rechecks admission, and stays on
        its original UUID; `alone`: with nothing beside it this time. Cancel wins over success/retry. Executors must
        reject stale attempt callbacks before calling this task-id-only API.
        """
        with self._lock:
            running = self._running.pop(task_id, None)
            if running is None:
                return
            self._before.pop(task_id, None)
            task, _ = running
            if task.envelope is not None:
                self._ledger.release(task_id)
            cancelled = task_id in self._cancelled
            self._cancelled.discard(task_id)
            if retry and not ok and not cancelled:
                self._pending[task_id] = replace(task, envelope=None) if alone else task
                if self._bindings.get(task_id) in self._down | self._lent:
                    del self._bindings[task_id]
            else:
                self._bindings.pop(task_id, None)
                if ok and not cancelled:
                    self._succeeded.add(task_id)

    def returned(self, task_id) -> None:
        """Take back a task its executor was sent nothing of. This is no retry: it waits as it did before dispatch(), at
        the queue tail, for any device, and alone on an idle host it may still run exclusively. One that was a retry
        already stays one."""
        with self._lock:
            running = self._running.pop(task_id, None)
            if running is None:
                return
            if running[0].envelope is not None:
                self._ledger.release(task_id)
            task, binding = self._before.pop(task_id)
            if binding is None or binding in self._down:
                self._bindings.pop(task_id, None)
            if task_id in self._cancelled:
                self._cancelled.discard(task_id)
                self._bindings.pop(task_id, None)
            else:
                self._pending[task_id] = task

    def give_way(self):
        """The running task that is to stop and wait, as memory is short: the one that started on less than its estimate."""
        with self._lock:
            return self._ledger.give_way()

    def short_of_memory(self, task_id):
        """What a waiting task needs and what is free, when memory alone keeps it from a free device; else None."""
        with self._lock:
            return self._ledger.short(task_id) if task_id in self._pending else None

    def runs_alone(self) -> bool:
        """Whether a task runs that nothing may start beside."""
        with self._lock:
            return any(task.envelope is None for task, _ in self._running.values())

    def waits(self, skip=()) -> dict:
        """{task id: (reason, figures)}: why each waiting task was not started by the pass just made (wait_log.REASONS), in
        dispatch()'s own order of questions. `skip`: that pass's."""
        with self._lock:
            making = {device.uuid for _, device in self._running.values()}
            whole = any(task.envelope is None for task, _ in self._running.values())
            chains = {task.chain_id for task, _ in self._running.values() if task.chain_id is not None}
            told, line_stops = {}, False
            for task in self._pending.values():
                here = [device.uuid for device in self._devices if device.uuid not in self._down | self._lent
                        and device.total_bytes >= task.min_device_bytes]
                bound = self._bindings.get(task.id)
                mine = [uuid for uuid in here if bound in (None, uuid)]
                free = [uuid for uuid in mine if uuid not in making | self._guests]
                figures = {}
                if task.id in skip:
                    reason = 'paused'
                elif task.chain_id in chains or not all(one in self._succeeded for one in task.depends_on):
                    reason = 'earlier_part'
                elif not mine:
                    reason = 'no_card'
                elif not free:
                    spare = any(uuid not in making | self._guests for uuid in here)
                    reason = 'its_card' if spare else 'cards_busy' if making.intersection(mine) else 'other_work'
                elif whole:
                    reason = 'alone'
                elif line_stops:
                    reason = 'turn'
                elif task.envelope is None:
                    reason, line_stops = 'alone' if self._running or self._guests else 'not_known', True
                elif figures := self._ledger.short(task.id) or {}:
                    reason = 'memory'
                else:
                    reason = 'not_known'
                told[task.id] = reason, figures
            return told

    def view(self) -> dict:
        """Return isolated Task snapshots; the facade serializes queue rows."""
        with self._lock:
            return {'running': [{'task': replace(task), 'device': device.uuid}
                                for task, device in self._running.values()],
                    'pending': [replace(task) for task in self._pending.values()]}
