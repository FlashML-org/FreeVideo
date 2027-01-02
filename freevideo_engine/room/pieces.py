"""Where the weights of a model are whose layers are too large to be moved whole: on the disk, in memory, on the card. It knows no model.

A model that runs its layers one after the other, each in one go, has offload.LayerOffloader for that; what stays and what leaves first is one rule for
both (stays.py). Unlike the rest of this folder it needs numpy and psutil, and is imported only by name.

A model says four things: its pieces (what is read and moved in one go, see Piece), the order they are wanted in during a pass, how much of the
card computing takes besides (a guess; what is seen in the first passes replaces it), and that is all. In return `take(name)` and `any(names)` hand
out the pieces on the card, and this file decides what stays there, what stays in memory, what is read again in every pass, and when.

A file is read, never written, and past the system's cache: a model is often larger than the memory of the computer and is read in the same
order again and again, so a cache that keeps what was read last keeps nothing useful and pushes out other programs. What stays where follows one
list instead: the front of it stays on the card, what follows in memory, the rest is read anew. The model may give that list (`first`); it should
go through the groups in turn, so that the disk has something to do all the time.

One thread (`_run`) decides what is read and what goes to the card; eight threads read. The model's own thread only takes what is ready."""
import atexit
import collections
import contextlib
import json
import mmap
import os
import struct
import threading
import time
import weakref
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import psutil
import torch

from . import budget, disk, memory, stays
from .budget import card_full  # noqa: F401 - whoever computes looks for it here

PAGE, BLOCK, READERS = disk.SECTOR, 8 << 20, 8
AHEAD = 5                                   # groups looked ahead
GB = 1e9
MOST_SPLIT = 8                              # computing is asked to go through its rows in so many parts at most
REST_SECONDS = 120                          # after a run what lies on the card waits so long for the next one
TYPES = {'F32': torch.float32, 'F16': torch.float16, 'BF16': torch.bfloat16, 'F8_E4M3': torch.float8_e4m3fn, 'I32': torch.int32, 'I8': torch.int8, 'U8': torch.uint8}
Tensor = collections.namedtuple('Tensor', 'dtype shape at size')      # at: from the start of the file


class ShortOfMemory(MemoryError):
    """Not even the few buffers every clip needs could be had."""


def slices(path):
    """[(path, where it begins, bytes)]: the file itself, or, where it is not here, <name>.part-01, .part-02 … that make it up. Those are never put
    together: that would write everything a second time. A list of files is one long file too; between two of them is more room than a piece reads along."""
    if isinstance(path, (list, tuple)):
        found = []
        for one in path:
            found += [(name, _after(found) + at, size) for name, at, size in slices(one)]
        return found
    path = str(path)
    if os.path.exists(path):
        return [(path, 0, os.path.getsize(path))]
    found, at = [], 0
    while os.path.exists(one := '%s.part-%02d' % (path, len(found) + 1)):
        found.append((one, at, os.path.getsize(one)))
        at += found[-1][2]
    if not found:
        raise FileNotFoundError(path)
    return found


def _after(found):
    """Where the next file of a list begins."""
    return -(-(found[-1][1] + found[-1][2]) // PAGE) * PAGE + (2 << 20) if found else 0


def headers(paths):
    """[(path, {name: Tensor}, its notes)] of a list of files, their places as in slices(paths)."""
    rows, before = [], []
    for path in paths:
        notes = {}
        rows.append((path, header(path, _after(before), notes), notes))
        before = slices(paths[:len(rows)])
    return rows


def header(path, start=0, notes=None):
    """{name: Tensor}, for a file that begins at `start`. What the file says about itself goes into `notes`."""
    found = slices(path)
    size = found[-1][1] + found[-1][2]
    with open(found[0][0], 'rb') as file:
        length = struct.unpack('<Q', file.read(8))[0]
        if not 2 <= length <= min(size - 8, 64 << 20):
            raise ValueError('not a safetensors file: ' + os.path.basename(path))
        rows = json.loads(file.read(length))
    (notes if notes is not None else {}).update(rows.pop('__metadata__', None) or {})
    found = {}
    for name, row in rows.items():
        a, b = row['data_offsets']
        if not 0 <= a <= b <= size - 8 - length:
            raise ValueError('the file ends before %s does: %s' % (name, os.path.basename(path)))
        found[name] = Tensor(TYPES[row['dtype']], tuple(row['shape']), start + 8 + length + a, b - a)
    return found


# --- the disk

class Disk:
    """Reads whole pages into memory that begins at a page. Past the system's cache where that can be had."""

    def __init__(self, path):
        self.slices = slices(path)
        self.size = self.slices[-1][1] + self.slices[-1][2]
        self.local, self.files, self.lock = threading.local(), [], threading.Lock()
        self.direct = disk.supported() and all(at % PAGE == 0 for _, at, _ in self.slices)

    def _open(self, path):
        """(descriptor, whether it reads past the cache)"""
        if self.direct:
            with contextlib.suppress(OSError):          # a drive that knows no such reading: a folder of another computer, memory
                return disk.open_file(path, replaced=True), True
            self.direct = False
        return disk.open_file(path, around=False, replaced=True), False

    def _file(self, path):
        mine = self.local.__dict__
        if path not in mine:
            mine[path] = self._open(path)
            with self.lock:
                self.files.append(mine[path][0])
        return mine[path]

    def read(self, view, at, wanted):
        """`wanted` bytes from `at` on into view; view may be longer (the page the file ends in)."""
        got = 0
        for path, start, size in self.slices:
            got = max(got, min(start - at, wanted))             # what lies between two files is nothing, and nobody asks for it
            if at + got < start + size and got < wanted:
                n = min(wanted - got, start + size - at - got)
                # whole pages are asked for, also where the file ends
                self._read(path, view[got:min(len(view), got - (-n // PAGE) * PAGE)], at + got - start, n)
                got += n
        if got < wanted:
            raise OSError('the model file ends early: ' + os.path.basename(self.slices[-1][0]))

    def tensor(self, t):
        """A small one, read now, in memory of its own."""
        a, n = t.at // PAGE * PAGE, -(-(t.at + t.size) // PAGE) * PAGE - t.at // PAGE * PAGE
        buffer = Buffer(n, False)
        try:
            self.read(buffer.view, a, t.at + t.size - a)
            return buffer.bytes[t.at - a:t.at - a + t.size].clone().view(t.dtype).reshape(t.shape)
        finally:
            buffer.free()

    def _read(self, path, view, at, wanted):
        got = 0
        while got < wanted:
            file, past = self._file(path)
            try:
                n = disk.read_at(file, view[got:], at + got)
            except OSError as error:
                if past and error.errno in disk.REFUSED:        # it can be opened this way but not read; several threads find that out at once
                    self.direct = False
                    self.local.__dict__.clear()
                    continue
                raise
            if not n:
                raise OSError('the model file ends early: ' + os.path.basename(path))
            got += n
            if got < wanted and past:
                got -= got % PAGE
        if not self.direct and hasattr(os, 'posix_fadvise'):
            os.posix_fadvise(self._file(path)[0], at, wanted, os.POSIX_FADV_DONTNEED)

    def close(self):
        with self.lock:
            files, self.files = self.files, []
        for file in files:
            with contextlib.suppress(OSError):
                os.close(file)
        self.local = threading.local()


# --- memory

def free_memory():
    """Bytes this process can still have without anything being written out to the disk."""
    return memory.without_writing_out(psutil.virtual_memory().available)


def written():
    """Bytes this process has written so far; 0 where the system does not say."""
    try:
        return psutil.Process().io_counters().write_bytes
    except (AttributeError, psutil.Error, OSError):
        return 0


class Buffer:
    """Memory of our own from the start of a page on; the card reads it by itself (`fast`) where the system allows that."""

    def __init__(self, size, card):
        self.size = -(-size // PAGE) * PAGE
        try:
            self.map = mmap.mmap(-1, self.size)
        except (OSError, ValueError) as error:
            raise ShortOfMemory(str(error)) from None
        self.bytes = torch.from_numpy(np.frombuffer(self.map, dtype=np.uint8))
        self.view, self.address, self.fast = memoryview(self.map), self.bytes.data_ptr(), False
        if card:
            with contextlib.suppress(Exception):    # otherwise it is copied by way of the driver's own memory: slower, the same bytes
                self.fast = int(torch.cuda.cudart().cudaHostRegister(self.address, self.size, 0)) == 0
                budget.locked[0] += self.size if self.fast else 0

    def free(self):
        if self.fast:
            with contextlib.suppress(Exception):
                torch.cuda.cudart().cudaHostUnregister(self.address)
            budget.locked[0] -= self.size
            self.fast = False
        if self.view is not None:
            self.view.release()
        self.view = self.bytes = None
        with contextlib.suppress(BufferError):      # somebody still looks at it: it goes with the last of them
            self.map.close()
        self.map = None


class Piece:
    """What is read and moved in one go. tensors: [(key, Tensor)], keys of any kind. small: the bytes of what Room's `squeeze` makes of it."""

    def __init__(self, name, tensors, small=None):
        self.small, self.layout = small, None   # where the tensors lie in its place on the card, if they were squeezed
        self.name, self.places, self.spans, self.size = name, [], [], 0
        spans = []                              # [from, to] in the file, whole pages; small gaps are read along
        for _, t in sorted(tensors, key=lambda row: row[1].at):
            a, b = t.at // PAGE * PAGE, -(-(t.at + t.size) // PAGE) * PAGE
            if spans and a <= spans[-1][1] + (1 << 20):
                spans[-1][1] = max(b, spans[-1][1])
            else:
                spans.append([a, b])
        for a, b in spans:
            self.spans.append((a, self.size, b - a))
            self.size += b - a
        for key, t in tensors:
            a, start, _ = next(row for row in self.spans if row[0] <= t.at < row[0] + row[2])
            self.places.append((key, t.dtype, t.shape, start + t.at - a, t.size))
        self.stays, self.place, self.on_card = None, None, None     # its memory for good; its place on the card for good; that place once it is filled
        self.may_stay = self.to_card = False
        self.buffer, self.state, self.left, self.broken = None, 'away', 0, False        # away, reading, here
        self.up = None                          # (bytes on the card, event, slot or None) for the pass being made
        self.moved = None                       # the last copy out of its memory
        self.used, self.many, self.taken = 0, False, False         # passes that took it; it is one of several of its group

    @property
    def there(self):
        """Bytes it takes on the card for good."""
        return -(-(self.small or self.size) // (2 << 20)) * (2 << 20)       # what the allocator takes for something that lies by itself

    def tensors(self, whole, layout=None):
        found = {}
        for key, dtype, shape, at, size in self.places if layout is None else layout:
            piece = whole[at:at + size]
            if at % torch.empty(0, dtype=dtype).element_size():
                piece = piece.clone()
            found[key] = piece.view(dtype).reshape(shape)
        return found


class _Slot:
    def __init__(self, whole):
        self.bytes, self.busy, self.used = whole, False, None


def _let_go(room):
    room = room()
    if room is not None and room.thread is not None:
        with room.cond:
            room.active, room.stop = False, True
            room.cond.notify_all()
        room.thread.join(5)


class Room:
    def __init__(self, path, pieces, order, first=None, device='cuda', card_gb=None, ram_gb=None, check=lambda: None, squeeze=None, give_back=None):
        """order: [[name, ...], ...], one pass; the pieces of a group come in any order, the groups one after the other.
        first: all names, those first that gain most from staying; None: the first piece of every group, then the second, and so on.
        card_gb: what this process may take of the card, computing included. ram_gb: what may stay in memory here. None: what is free.
        check: called while anything is waited for; it raises when the work is not wanted any more.
        squeeze(name, {key: tensor}) -> the same in less room, for the pieces with `small` that stay on the card. What is computed with it must be the same
        to the bit: where a piece lies differs from computer to computer."""
        self.path, self.device, self.check, self.squeeze = path, torch.device(device), check, squeeze
        self.card, self.card_gb, self.ram_gb = self.device.type == 'cuda', card_gb, ram_gb
        if self.card and self.device.index is None:             # the one in use now: the thread that brings things has a choice of its own
            self.device = torch.device('cuda', torch.cuda.current_device())
        self.pieces, self.disk = {p.name: p for p in pieces}, Disk(self.path)
        self.groups = [[self.pieces[n] for n in names] for names in order]
        self.at = {p.name: g for g, group in enumerate(self.groups) for p in group}
        for group in self.groups:
            for p in group:
                p.many = len(group) > 1
                if squeeze is None or not p.many:
                    p.small = None              # it lies on the card as it is in the file
        turns = [g[k] for k in range(max(map(len, self.groups))) for g in self.groups if k < len(g)]
        self.first = [self.pieces[n] for n in first] if first else turns
        self.largest = max(p.size for p in turns)
        self.widest = max([p.size for p in turns if p.many] or [0])
        self.cond, self.pool, self.thread = threading.Condition(), None, None
        self.error, self.stop, self.active = None, False, False
        self.free, self.moving, self.held, self.staged = [], [], 0, 0   # buffers at rest; on their way to the card; bytes that stay; bytes of buffers that go round
        self.split = 1
        self.give_back, self.apart = give_back, 0       # gives back what the model keeps of the card for its next piece of computing; how much that was
        self.short, self.before = 0, None       # bytes that computing wants beyond what there is; what it took when it was last asked to go in more parts
        self.ended, self.tight, self.top = 0., False, (0, None)     # tight: no two large pieces on the card at once; top: the most in use and with which piece
        self.asked_for, self.beside, self.seen = 0, 0, {}       # bytes the model said computing takes; lean or not: (what it said, what was seen) of the last such run
        self.slots, self.kept, self.may_keep, self.computing, self.more = [], 0, 0, 0, 0
        self.waited = 0.                    # seconds so far that the card stood still for the disk
        self.step, self.steps, self.now, self.looked, self.jumped = -1, 0, 0, 0., False
        self.pressed = 0                        # bytes of weights given back in the middle of this pass
        self.rows, self.row, self.reading, self.since, self.asked, self.spare = [], None, 0, 0., 0., 0
        self.stream = torch.cuda.Stream(self.device) if self.card else None

    def read(self, tensors):
        """{key: Tensor} read now, by the caller's own thread, onto the device; nothing of it is kept."""
        found = {}
        for key, t in tensors.items():
            self.check()
            a, b = t.at // PAGE * PAGE, -(-(t.at + t.size) // PAGE) * PAGE
            buffer = Buffer(b - a, False)
            for at in range(0, b - a, 8 * BLOCK):
                n = min(8 * BLOCK, b - a - at)
                self.disk.read(buffer.view[at:at + n], a + at, min(n, t.at + t.size - a - at))
            whole = buffer.bytes[t.at - a:t.at - a + t.size].clone()
            buffer.free()
            found[key] = whole.view(t.dtype).reshape(t.shape).to(self.device)
        return found

    # --- a run of passes
    def begin(self, steps, computing=0, beside=0):
        """`steps` passes follow. computing: bytes of the card the model will want besides, as good as it knows. beside: bytes it will put there
        after this and keep to the end of the run (the files of a LoRA). They count until they lie there; after that the card itself says so."""
        self.check()
        if self.card:
            self.end(0.)
            guess, tight = self._guess(computing, self.kept + self._card_left() - beside)
            guess += beside
            self.card_room((guess + 3 * self.widest) / GB + .5)         # the rest that lies on the card from the last run is as good as new
            if computing + beside < self.asked_for + self.beside:
                self.split = 1                  # a larger film before this one needed it
            self.asked_for, self.beside, self.computing, self.tight, self.before = computing, beside, guess, tight, None
            if self.widest:
                self.slots = [_Slot(torch.empty(self.widest, dtype=torch.uint8, device=self.device)) for _ in range(3 if self.kept + self._card_left() - guess > 2 * GB else 2)]
        else:
            self.end()
        self.steps = int(steps)
        if self.card:
            torch.cuda.reset_peak_memory_stats(self.device)
        self._plan()
        with self.cond:
            self.active, self.stop, self.asked = True, False, 0.
            self.cond.notify_all()
        if self.thread is None or not self.thread.is_alive():
            self.pool = self.pool or ThreadPoolExecutor(READERS, 'weights-read')
            self.thread = threading.Thread(target=self._run, name='weights', daemon=True)
            atexit.register(_let_go, weakref.ref(self))     # a program that ends by an error must end
            self.thread.start()

    def _guess(self, computing, room):
        """Bytes of the card that computing will take, before it was seen. room: all there is for it and the weights. In a lean run (`tight`, or in
        smaller parts) it takes less: what was seen there counts only where this run will be lean as well. And whether it has to begin `tight`: where
        a roomy one was seen and has no place. One that was only guessed is tried."""
        def seen(lean):
            said, took = self.seen.get(lean, (-1, 0))
            return took + self.apart if computing <= said else None     # that run was not smaller
        alone = max([p.size for p in self.pieces.values() if not p.many] or [0])
        roomy, lean = seen(False), seen(True)
        guess = roomy or 1.5 * computing + 3 * alone + 2 * GB           # two of them, and what the model makes of one; a guess, so with room to spare
        if lean and room - guess - .5 * GB < self.largest:              # as _plan decides it
            return lean, roomy is not None
        return guess, False

    def _note(self, took):
        """The pass that is over took so much of the card for computing."""
        lean = self.tight or self.split > 1
        said, most = self.seen.get(lean, (None, 0))
        self.seen[lean] = self.asked_for, max(took, most if said == self.asked_for else 0)

    def next(self):
        """A pass begins."""
        with self.cond:
            self._finish_row()
            self.step += 1
            for p in self.pieces.values():      # what the pass before left out is wanted once now, not twice
                p.used = max(p.used, self.step)
            self.now, self.top = 0, (0, None)
            self.row, self.wrote = dict(read_gb=0., read_s=0., unused_gb=0., written_gb=0., wait_disk_s=0., wait_move_s=0., kept_gb=0., card_gb=0., ram_gb=0.), written()
            self.cond.notify_all()
        if self.step and self.card:             # what computing takes has been seen, and some more for the holes it leaves itself
            with self.cond:                     # large pieces that are there for a moment only come out of it too, those that are there right now as well
                passing = sum(p.size for p in self.pieces.values() if p.up is not None and not p.many and p.on_card is None)
                self.computing = 1.15 * (torch.cuda.max_memory_allocated(self.device) - torch.cuda.memory_allocated(self.device) + passing)
            self._note(self.computing)
        if self.step:
            tight = self.tight
            self._plan()
            self._in_parts(tight)
        if self.card:
            torch.cuda.reset_peak_memory_stats(self.device)

    def _in_parts(self, tight):
        """Windows gives more of the card than there is and says nothing: the rest lies in the memory and every pass takes several times as long. So
        where computing alone goes beyond what it allows, it is asked for smaller parts before anything fails, as long as those help."""
        if tight and self.short > 0 and not self.kept and self.split < MOST_SPLIT and self._windows('local') and (self.before is None or self.computing < .95 * self.before):
            self.split, self.before = 2 * self.split, self.computing

    def _spared(self):
        """Bytes of the card that the model kept for itself and gives back now."""
        if not self.give_back:
            return 0
        held = torch.cuda.memory_allocated(self.device)
        self.give_back()
        return max(0, held - torch.cuda.memory_allocated(self.device))

    def again(self, gb=1., last=False):
        """The pass did not fit on the card: the same one follows once more, with `gb` more left to computing. Call it when nothing of the pass is
        held any more, the error with its frames included. last: it is not tried once more after this, so nothing holds it back now. False: nothing is left
        that could be done."""
        with self.cond:
            if self.step < 0 or not (last and budget.let_go(self.device) or self._down(self.kept or len(self.slots) > 2) or budget.let_go(self.device)):
                return False
            self._still()
            for p in self.pieces.values():
                p.used = min(p.used, self.step)
            self.slots = self.slots[:2]
            self.step -= 1
            self.now, self.more, self.row = 0, self.more + gb * GB, None
        torch.cuda.empty_cache()
        self._plan()
        with self.cond:
            self.active = True
            self.cond.notify_all()
        return True

    def _down(self, weights):
        """One rung down: fewer weights on the card and nothing large ahead of its time; when there are none, computing in smaller parts (`split`),
        which the model looks at before each part of a layer. False: this was the last one."""
        if weights or not self.tight:
            self.tight = True
        elif self.split < MOST_SPLIT:
            self.split *= 2
        else:
            return False
        return True

    def way(self, gb=1.):
        """Within a pass: one part of a layer did not fit, and nothing of it is held any more. Room for it, so that only this part is done again.
        False: nothing is left that could be done."""
        if not self.card:
            return False
        with self.cond:
            if self.step < 0:
                return False
            given = 0
            for p in reversed(self.first):
                if given >= gb * GB:
                    break
                if p.place is not None and p.up is None and not p.taken:
                    given += p.there
                    self._leave(p)
            self.more += given                  # it is not taken back in the next pass
            self._spared()
            went = self._down(given)
        torch.cuda.synchronize(self.device)
        torch.cuda.empty_cache()
        budget.hold(self.device)
        return went

    def press(self, size):
        """In the middle of a pass, or while something else computes: `size` bytes of the card are wanted back at once, by another program. What stays here
        between two passes goes first; the next plan takes it back when there is room. -> bytes given"""
        if not self.card:
            return 0
        given = 0
        with self.cond:
            for p in reversed(self.first):
                if given >= size:
                    break
                if p.place is not None and p.up is None and not p.taken:
                    given += p.there
                    self._leave(p)
            self.pressed += given
        before = torch.cuda.memory_reserved(self.device)
        if given:
            torch.cuda.synchronize(self.device)
        torch.cuda.empty_cache()
        return before - torch.cuda.memory_reserved(self.device)

    def _still(self):
        """Under the lock: nothing is read or moved any more, and nothing is out."""
        self.active = False
        self.cond.notify_all()
        while self.reading:
            self.cond.wait(.5)
        if self.card:
            torch.cuda.synchronize(self.device)
        for p in self.pieces.values():
            p.up, p.taken = None, False
            if p.buffer is not None and p.stays is None:
                self.free.append(p.buffer)
                p.buffer, p.state = None, 'away'
        self.free += [buffer for _, buffer in self.moving]
        self.moving = []
        for slot in self.slots:
            slot.busy = False

    def _card_left(self):
        """Of the card, for this process, beyond what it holds now; the cache of the allocator has been emptied before."""
        mine = torch.cuda.memory_reserved(self.device)
        left = budget.left(self.device)
        return left if self.card_gb is None else min(left, self.card_gb * GB - mine)

    def _windows(self, which):
        """What Windows gives this process of the card ('local'), or of memory the card may read by itself ('nonlocal'); None elsewhere or where it does not say."""
        said = (budget.read(self.device) or {}).get(which) if self.card else None
        return said if said and said['budget_bytes'] else None

    def _lock(self, size):
        """Whether the card may read so much more memory by itself. Beyond what Windows allows, the next thing computed fails."""
        said = self.card and self._windows('nonlocal')
        return self.card and (not said or said['budget_bytes'] - said['usage_bytes'] - size > 2 * GB)

    def _reserve(self):
        """Memory left to everybody else."""
        return max(3 * GB, .08 * psutil.virtual_memory().total)

    def _plan(self):
        """Who may stay where. Between two passes, never while the model computes."""
        with self.cond:
            if self.card:
                torch.cuda.empty_cache()        # so that what stays gets memory of its own: between the pieces of computing it would leave holes nobody can use
                budget.hold(self.device)
            left = self.kept + self._card_left() - self.computing - self.more - .5 * GB if self.card else 0
            self.may_keep, self.short = max(0, left), max(0, -left)
            self.tight |= self.card and left < self.largest     # to the end of the run: with it computing takes less, which must not end it
            before = self.kept
            wanted = stays.staying([(p, p.there) for p in self.first], self.may_keep, gaps=False)      # the front of the list
            for p in self.pieces.values():
                p.to_card = False
            for p in wanted:
                p.to_card = True
            for p in self.pieces.values():
                if p.place is not None and not p.to_card:
                    self._leave(p)
            if self.kept < before:
                torch.cuda.empty_cache()        # another program can have it
            for p in wanted:
                if p.place is None:
                    try:
                        p.place = torch.empty(p.there, dtype=torch.uint8, device=self.device)
                    except RuntimeError as error:       # another program took it: with what there is
                        if not card_full(error):
                            raise
                        self.may_keep = self.kept
                        for q in wanted:
                            q.to_card = q.place is not None
                        break
                    self.kept += p.there
            room = float('inf') if self.ram_gb is None else self.ram_gb * GB - self._round()
            stay = set(stays.staying([(p, p.size) for p in self.first if not p.to_card], room))      # what is free is looked at when the memory is taken
            for p in self.first:
                p.may_stay = p in stay
                if p.stays and not p.may_stay and not p.to_card and p.state == 'here' and p.up is None:
                    self._drop(p)
            self.cond.notify_all()

    def _leave(self, p):
        """Its place on the card is given up."""
        self.kept -= p.there
        if p.layout is not None and p.up is not None and p.up[0] is p.on_card and not p.taken:
            p.up = None                         # ready for the pass that begins, squeezed: read anew. One that is as in the file is used from there once more.
        p.place = p.on_card = p.layout = None
        p.to_card = False

    def _settle(self, p, found):
        """What the model has just used goes to its place, squeezed. By the model's thread, so everything computed with it comes before."""
        small, layout, at = self.squeeze(p.name, found), [], 0
        for key, value in small.items():
            size = value.numel() * value.element_size()
            layout.append((key, value.dtype, tuple(value.shape), at, size))
            at = -(-(at + size) // 256) * 256
        if at > p.place.numel():                # not as small as was said: as it is in the file, from the next plan on
            with self.cond:
                self._leave(p)
                p.small, p.to_card = None, False
            return
        for value, (_, _, _, at, size) in zip(small.values(), layout):
            p.place[at:at + size].copy_(value.contiguous().view(-1).view(torch.uint8))
        with self.cond:
            p.layout, p.on_card = layout, p.place
            if p.stays is not None:             # not twice
                self._drop(p)

    def _round(self):
        """Bytes of the buffers that go round between the disk and the card."""
        few = max(self.largest, 2 * self.widest)
        most = max(few, 8 * self.widest)
        return int(most if self.ram_gb is None else min(most, max(few, self.ram_gb * GB / 4)))

    def _drop(self, p):
        if p.moved is not None:
            p.moved.synchronize()
            p.moved = None
        self.held -= p.stays.size
        buffer, p.stays, p.buffer, p.state = p.stays, None, None, 'away'
        buffer.free()

    def make_room(self, gb=None):
        """Something else needs `gb` of memory now: so much is given back that they are free. None: all of it. -> gigabytes given back"""
        with self.cond:
            before = self.held + self.staged
            self._empty_round()
            for p in reversed(self.first):
                if gb is not None and free_memory() >= gb * GB + self._reserve() / 2:
                    break
                if p.stays and p.state == 'here' and p.up is None:
                    self._drop(p)
            return (before - self.held - self.staged) / GB

    def _empty_round(self):
        for buffer in self.free:
            self.staged -= buffer.size
            buffer.free()
        self.free = []

    def end(self, free_gb=None):
        """The run is over or given up; memory keeps what it has. free_gb: so much of the card is wanted now (decoding), the rest of what lies there
        stays for the next run, which then need not read it again. None: all of the card is given back."""
        budget.off(self.device)
        with self.cond:
            self._still()
            for p in self.pieces.values():
                p.used = 0
            self.slots, self.more = [], 0
            self._empty_round()
            self._finish_row()
            self.step, self.steps, self.now, self.error, self.ended = -1, 0, 0, None, time.monotonic()
            self._ease()
        self.card_room(free_gb)

    def card_room(self, gb=None):
        """Between two runs something else needs `gb` of the card: so much is made free. None: all of it."""
        if not self.card:
            return
        with self.cond:
            self.apart = self._spared() or self.apart
        torch.cuda.empty_cache()
        with self.cond:
            for p in reversed(self.first):
                if gb is not None and self._card_left() >= gb * GB:
                    break
                if p.place is not None:
                    self._leave(p)
                    if gb is not None:
                        torch.cuda.empty_cache()
        torch.cuda.empty_cache()

    def close(self):
        self.end()
        with self.cond:
            self.stop = True
            self.cond.notify_all()
        if self.thread is not None:
            self.thread.join()
        if self.pool is not None:
            self.pool.shutdown()
        self.thread = self.pool = None
        self.make_room()
        self.disk.close()

    # --- for the model
    def _wait(self, wanted):
        """Under the lock, until one of these pieces is on the card."""
        asked = time.monotonic()
        while True:
            if self.error is not None:
                raise self.error
            for p in wanted:
                if p.up is not None:
                    return p
            if self.thread is None or not self.thread.is_alive():
                raise RuntimeError('the thread that brings the pieces has ended')
            if not self.active or self.step >= self.steps:
                raise RuntimeError('a piece is asked for outside the passes that were announced')
            began, why = time.monotonic(), 'wait_move_s' if any(p.state == 'here' or p.on_card is not None for p in wanted) else 'wait_disk_s'
            self.cond.wait(.1)
            if self.row is not None:
                self.row[why] += time.monotonic() - began
            if why == 'wait_disk_s':
                self.waited += time.monotonic() - began
            if time.monotonic() - asked >= .2:
                self.cond.release()
                try:
                    self.check()
                finally:
                    self.cond.acquire()
                asked = time.monotonic()

    def any(self, names):
        """(name, {key: tensor on the card}) of every one of these pieces, those that are there first. Asking for the next one gives the last one back."""
        self.check()
        left = [self.pieces[n] for n in names]
        while left:
            with self.cond:
                g = self.at[left[0].name]
                self.jumped |= g != self.now
                self.now = g
                self.cond.notify_all()
                p = self._wait(left)
                whole, event, slot = p.up
                layout, p.taken = p.layout if whole is p.on_card else None, True
                if event is not None:           # what is computed from now on waits for it, not this thread
                    torch.cuda.current_stream(self.device).wait_event(event)
            left.remove(p)
            self._most(p)
            try:
                found = p.tensors(whole, layout)
                yield p.name, found
                if slot is not None and p.place is not None and p.on_card is None and self.squeeze and p.small:
                    self._settle(p, found)      # others go to their place the next time they are brought
            finally:
                whole = found = None
                self._give(p, slot)

    @contextlib.contextmanager
    def take(self, name):
        """{key: tensor on the card} of one piece."""
        with contextlib.closing(self.any([name])) as found:
            yield next(found)[1]

    def _most(self, p):
        if self.card and (most := torch.cuda.max_memory_allocated(self.device)) > self.top[0]:
            self.top = most, p.name             # before this one was used, or while it was

    def _give(self, p, slot):
        self._most(p)
        with self.cond:
            p.taken = False
            if p.up is None:                    # the run was given up meanwhile
                return
            if slot is not None:
                slot.used, slot.busy = torch.cuda.current_stream(self.device).record_event(), False
            if not self.card and p.stays is None:
                self.free.append(p.buffer)
                p.buffer, p.state = None, 'away'
            p.up = None
            p.used += 1
            self.cond.notify_all()

    def _finish_row(self):
        if self.row is None:
            return
        if self.reading:
            self.row['read_s'] += time.monotonic() - self.since
            self.since = time.monotonic()
        self.row['written_gb'] = (written() - self.wrote) / GB
        self.row['ram_gb'] = (self.held + self.staged) / GB
        if self.card:
            self.row['kept_gb'] = self.kept / GB
            self.row['split'], self.row['short_gb'] = self.split, self.short / GB
            self.row['pressed_gb'], self.pressed = self.pressed / GB, 0
            self.row['card_gb'], self.row['card_at'] = torch.cuda.max_memory_allocated(self.device) / GB, str(self.top[1])
            self.row.update({'windows_' + name.replace('_bytes', '_gb'): round(n / GB, 3) for name, n in budget.facts(self.device).items()})
        self.rows, self.row = [*self.rows, {k: round(v, 3) if isinstance(v, (int, float)) else v for k, v in self.row.items()}][-1000:], None

    def numbers(self):
        """One row for every pass finished since the last call: gigabytes read and the seconds that took, read in vain, written by this process; the
        seconds the model waited for the disk and for the way to the card; what stays on the card and the most in use there; what lies in memory."""
        with self.cond:
            if all(p.used > self.step for p in self.pieces.values()):
                self._finish_row()
            rows, self.rows = self.rows, []
            return rows

    # --- the thread that brings things
    def _coming(self):
        """The pieces still wanted, in the order the model will want them: this group's, and those of the groups looked ahead."""
        step, g = max(self.step, 0), self.now
        for _ in range(AHEAD):
            if step >= self.steps:
                return
            yield [p for p in self.groups[g] if p.used <= step]
            g += 1
            if g == len(self.groups):
                step, g = step + 1, 0

    def _run(self):
        try:
            self._bring()
        except BaseException as error:          # whoever waits must hear of it
            with self.cond:
                self.error, self.thread = self.error or error, None
                self.cond.notify_all()

    def _bring(self):
        if self.card:
            torch.cuda.set_device(self.device)
        with self.cond:
            while not self.stop:
                went = False
                if self.active and self.error is None:
                    try:
                        self._forget()
                        went = self._reclaim() | self._fetch() | self._carry()
                    except BaseException as error:      # the model's thread raises it
                        self.error = error
                    if went:
                        self.cond.notify_all()
                        self.cond.wait(0)       # let the others in
                        continue
                elif self.kept and not self.active and time.monotonic() - self.ended > REST_SECONDS:
                    self.card_room()            # nobody makes another film now: the card is the person's
                if time.monotonic() - self.looked > 1.:
                    self.looked = time.monotonic()
                    self._ease()                # also while nothing is made
                self.cond.wait(.002 if self.moving else .1 if self.active else 1.)

    def _forget(self):
        """The model is at another group: what was brought for those before and not taken makes way."""
        if not self.jumped:
            return
        coming = {p.name for group in self._coming() for p in group}
        self.jumped = False
        for p in self.pieces.values():
            if p.name in coming or p.taken:
                continue
            self.jumped |= p.state == 'reading'     # once more when it has come
            if p.up is not None:
                if p.up[1] is not None:
                    p.up[1].synchronize()       # nothing may be written there any more once it is somebody else's
                if p.up[2] is not None:
                    p.up[2].busy = False
                p.up = None
            if p.state == 'here' and p.stays is None:
                if self.row is not None:
                    self.row['unused_gb'] += p.size / GB
                self.free.append(p.buffer)
                p.buffer, p.state = None, 'away'

    def _reclaim(self):
        went = False
        while self.moving and self.moving[0][0].query():
            self.free.append(self.moving.pop(0)[1])
            went = True
        return went

    def _ease(self):
        """Another program wants memory: some of what stays goes back to being read. More is left free while nothing is made; while a film is made it begins
        before the computer is short of it, and goes on until everybody else has their part again: with less, every read waits for memory to be found."""
        free, reserve = free_memory(), self._reserve()
        if self.active:
            short = reserve - free if free < reserve * 5 / 6 else 0
        else:
            short = max(5 * GB, .06 * psutil.virtual_memory().total) - free
        for p in reversed(self.first):
            if short <= 0:
                return
            if p.stays and p.state == 'here' and p.up is None:
                short -= p.stays.size
                self._drop(p)
                p.may_stay = False

    def _buffer(self, p, must):
        """Memory to read p into: its own for good, or one that goes round. None: wait for one. must: nothing would ever come back."""
        if p.may_stay and time.monotonic() - self.asked > .25:       # asked many times a second otherwise
            self.asked, self.spare = time.monotonic(), free_memory() - self._reserve()
        if p.may_stay and p.size < self.spare:
            with contextlib.suppress(ShortOfMemory):
                p.stays = Buffer(p.size, self._lock(p.size))
                self.held += p.stays.size
                self.spare -= p.stays.size
                return p.stays
        size = max(p.size, self.widest)
        for buffer in sorted(self.free, key=lambda b: b.size):
            if buffer.size >= p.size:
                self.free.remove(buffer)
                return buffer
        while self.free and self.staged + size > self._round():
            small = self.free.pop()
            self.staged -= small.size
            small.free()
        if self.staged and self.staged + size > self._round() and not must:
            return None
        try:
            buffer = Buffer(size, self._lock(size))
        except ShortOfMemory:
            if self.staged:
                return None                     # with those there are
            raise
        self.staged += buffer.size
        return buffer

    def _fetch(self):
        went = False
        now = next(iter(self._coming()), [])
        must = not self.reading and not self.moving and not any(p.state == 'here' or p.up is not None and not p.taken for p in now)
        for p in (p for group in self._coming() for p in group):
            if p.state != 'away' or p.on_card is not None or p.up is not None:
                continue
            if self.reading >= 4:               # enough to keep the disk busy
                break
            buffer = self._buffer(p, must)
            must = False
            if buffer is None:
                break
            p.buffer, p.state, p.broken = buffer, 'reading', False
            blocks = [(a + o, start + o, min(BLOCK, n - o)) for a, start, n in p.spans for o in range(0, n, BLOCK)]
            p.left, self.reading, went = len(blocks), self.reading + 1, True
            if self.reading == 1:
                self.since = time.monotonic()
            size = self.disk.size
            for a, start, n in blocks:
                self.pool.submit(self._block, p, a, start, n, size)
        return went

    def _block(self, p, a, start, n, size):
        error, given_up = None, not self.active or self.error is not None
        if not given_up:
            try:
                self.disk.read(p.buffer.view[start:start + n], a, min(n, size - a))
            except BaseException as found:
                error = found
        with self.cond:
            self.error = self.error or error
            p.broken |= given_up or error is not None
            p.left -= 1
            if self.row is not None and not given_up and error is None:
                self.row['read_gb'] += n / GB
            if p.left:
                return
            self.reading -= 1
            if not self.reading and self.row is not None:
                self.row['read_s'] += time.monotonic() - max(self.since, 0)
            if not p.broken:
                p.state = 'here'
            elif p.stays:                       # half of it: never to be taken for the whole
                self._drop(p)
            else:
                self.free.append(p.buffer)
                p.buffer, p.state = None, 'away'
            self.cond.notify_all()

    def _carry(self):
        """The next piece to the card. Within a group the first one that is there; the next group's only after all of this one's."""
        for n, group in enumerate(self._coming()):
            group = [p for p in group if p.up is None]
            for p in group:
                if p.on_card is not None:
                    p.up = p.on_card, None, None
                    return True
                if p.state == 'here' and self._lift(p, n):
                    return True
            if group:
                return False
        return False

    def _lift(self, p, ahead):
        if not self.card:
            p.up = p.buffer.bytes, None, None
            return True
        slot = None
        if p.place is not None and not (p.many and p.small and self.squeeze):
            target = p.on_card = p.place
        elif p.many:
            slot = next((s for s in self.slots if not s.busy), None)
            if slot is None:
                return False
            target, slot.busy = slot.bytes, True
        else:
            there = [q.size for q in self.pieces.values() if q.up is not None and not q.many and q.on_card is None]
            if len(there) > 1 or self.tight and ahead and there and sum(there) + p.size > 2 * self.widest:
                return False                    # the one in use and the next
            target = torch.empty(p.size, dtype=torch.uint8, device=self.device)
        # New memory may be memory something computed still reads; a slot is free once the last one who read it is done.
        after = slot.used if slot else torch.cuda.default_stream(self.device).record_event()
        with torch.cuda.stream(self.stream):
            if after is not None:
                self.stream.wait_event(after)
            target[:p.size].copy_(p.buffer.bytes[:p.size], non_blocking=p.buffer.fast)
            event = self.stream.record_event()
        p.up, p.moved = (target, event, slot), event if p.stays else None
        if p.stays is None:
            self.moving.append((event, p.buffer))
            p.buffer, p.state = None, 'away'
        elif p.on_card is not None:             # not twice
            self._drop(p)
        return True
