"""One reading of the graphics card, and one meaning of "room", for every kind of work.

Each service used to measure the card itself, and counted the same bytes differently: what a process takes on the card
beside its models (its context and libraries, about 0.5 to 1 GiB) was room to one and another program's to the next.
Here it is said once. The room of a kind of work is

    what is free
    + all that our idle models hold, each with its process, which gives everything back as it ends
    + what this work's own process holds already and uses again: its models, not what the process takes for itself
    - what a process takes for itself, where this work has none on the card yet.

Other programs' memory is told and never counted as room. Where the driver does not say what a process holds (common on
Windows), the holder's own figure is used; without one the reading says `unknown`, and a request must not be refused on it.

The page's process knows who holds the card (steward.Steward.holders). A process it starts reads the same card by the same
rules: `tell` puts the names and process numbers into its environment, `told` reads them there. A report gets
`Room.numbers()` alone: fixed names and bytes, no process numbers and nothing of other programs but their sum.
"""
from dataclasses import dataclass, replace
import json
import os
import time

ENV = 'FREEVIDEO_CARD_HOLDERS'
# The names a holder can have. `other` is a process of ours that no service named (dubbing, an upscale, a check).
NAMES = ('video', 'image', 'prompt', 'music', 'stems', 'compile', 'part', 'other')
# What a process takes on the card beside its models (other_usage.CONTEXT_BYTES), where it was not read.
CONTEXT_BYTES = 2**29
# Two readings that differ by less are the same: the desktop alone moves that much between them.
SAME_BYTES = 256 * 2**20


@dataclass(frozen=True)
class Holder:
    """A process of ours that may hold card memory. `idle`: nothing runs in it, and it may be asked to go. `models`: the
    bytes its models take by its own account, None where it was not asked."""
    name: str
    pid: int
    idle: bool = False
    models: int | None = None


@dataclass(frozen=True)
class Room:
    total: int
    used: int
    held: tuple = ()            # {'name', 'idle', 'bytes' (None: nobody says), 'models', 'by': 'driver' | 'itself' | None}
    unknown: bool = False
    read_ms: float | None = None        # what the reading took, the list of processes with it

    @property
    def free(self):
        return self.total - self.used

    @property
    def others(self):
        """Other programs, and what the driver keeps for itself; None while something of ours is not known."""
        return None if self.unknown else max(0, self.used - sum(row['bytes'] for row in self.held))

    def present(self, kind):
        """Whether a process of this kind is on the card already."""
        return any(row['name'] == kind and row['bytes'] for row in self.held)

    def available(self, kind):
        """The bytes work of this kind can take (see the top of this file). With `unknown`, the least it can be."""
        room = self.free
        for row in self.held:
            if row['name'] == kind:
                size = row['bytes'] or 0
                if not size:
                    continue
                models = row['models'] if row['models'] is not None else size - CONTEXT_BYTES
                room += max(0, min(models, size))
            elif row['idle']:
                room += row['bytes'] or 0
        return max(0, min(self.total, room if self.present(kind) else room - CONTEXT_BYTES))

    def numbers(self, kind=None):
        """For a report: fixed names and byte counts."""
        found = dict(total_bytes=self.total, free_bytes=self.free, unknown=self.unknown,
                     held={name: sum(row['bytes'] or 0 for row in self.held if row['name'] == name)
                           for name in NAMES if any(row['name'] == name for row in self.held)})
        if self.read_ms is not None:
            found['read_ms'] = self.read_ms
        if self.others is not None:
            found['others_bytes'] = self.others
        if kind is not None:
            found['available_bytes'] = self.available(kind)
        return found


def reckon(memory, rows, holders, *, table=None, page=None):
    """The Room of one driver reading: `memory` (used, total), `rows` {pid: bytes or None} or None where the driver lists
    nothing. `table`: background_room.parents(); `page`: the process whose descendants are all ours. None without a reading."""
    from .background_room import family, parents
    if not memory or not memory[1] or not 0 <= memory[0] <= memory[1]:
        return None
    used, total = memory
    table = parents() if table is None else table
    seen, held = set(), []
    # A driver that lists one process of ours shows them all: what it does not list holds nothing. One that lists none may
    # know them by other numbers (a container).
    ours = set().union(*(family(pid, table) for pid in [holder.pid for holder in holders] + ([page] if page else [])))
    lists = rows is not None and not ours.isdisjoint(rows)
    for holder in holders:
        pids = family(holder.pid, table) - seen
        seen |= pids
        sizes = [rows[pid] for pid in pids if pid in rows] if rows is not None else []
        if lists and None not in sizes:
            size, by = sum(sizes), 'driver'
        elif holder.models is not None:
            # Its process takes something beside them only where it holds any.
            size, by = holder.models + (CONTEXT_BYTES if holder.models or sizes else 0), 'itself'
        else:
            size, by = None, None
        held.append(dict(name=holder.name, idle=holder.idle, bytes=size, models=holder.models, by=by))
    if page is not None and rows is not None:
        rest = [rows[pid] for pid in family(page, table) - seen if pid in rows]
        if rest:
            held.append(dict(name='other', idle=False, bytes=None if None in rest else sum(rest), models=None,
                             by=None if None in rest else 'driver'))
    return Room(total, used, tuple(held), unknown=any(row['bytes'] is None for row in held))


def read(device, holders, *, page=None, seconds=.5):
    """The Room of the card `device` now, or None where the driver does not answer in time."""
    from .background_room import Gpu
    from .gpu_budget import open_bounded

    def ask():
        gpu = Gpu(device)
        try:
            memory = gpu.memory()
            rows = gpu.processes() if memory else None
        finally:
            gpu.close()
        return reckon(memory, rows, holders, page=page)     # reads the list of processes: within the time given, too
    began = time.perf_counter()
    try:
        room = open_bounded(ask, seconds)
        return room and replace(room, read_ms=round((time.perf_counter() - began) * 1000, 1))
    except (OSError, RuntimeError, AttributeError, ValueError, ImportError):
        return None


def tell(environment, holders, page=None):
    """Put who holds the card into the environment of a process about to be started."""
    environment[ENV] = json.dumps(dict(page=page or os.getpid(), held=[[holder.name, holder.pid, holder.idle] for holder in holders]))


def told(environment=None):
    """(holders, the page's process) as `tell` wrote them; ([], None) without them or where they cannot be read."""
    try:
        value = json.loads((os.environ if environment is None else environment)[ENV])
        held = [Holder(name, pid, idle) for name, pid, idle in value['held']]
        if type(value['page']) is not int or any(
                holder.name not in NAMES or type(holder.pid) is not int or type(holder.idle) is not bool for holder in held):
            return [], None
        return held, value['page']
    except (KeyError, TypeError, ValueError):
        return [], None


def beside(room, kind, before, *, whole=False):
    """The new reading beside the figure a decision was made from: nothing is decided by it yet. {} without one of them.

    `expected_bytes` is what the older figure should be by this reading. It counts as room what a process of this work will
    take for itself when it comes to the card, and with `whole` also what the one that is there has taken. `same` compares
    those two, so that a known difference does not hide a real one. Two more are known and not taken off: a worker that was
    emptied and stays (the older figure has only its unused reserve), and the allocator's limit on Windows."""
    if room is None or type(before) is not int:
        return {}
    expected = min(room.total, room.available(kind) + (CONTEXT_BYTES if whole or not room.present(kind) else 0))
    return dict(room.numbers(kind), decided_bytes=before, expected_bytes=expected, same=abs(expected - before) < SAME_BYTES)
