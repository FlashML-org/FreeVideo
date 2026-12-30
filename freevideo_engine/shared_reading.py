"""The engine's way to weight files that are read from two: the whole one this installation has, and the change that makes
another model of it (weight_own). For a model whose files are whole nothing here is done: its engine reads them as they lie.

The tensors are taken from both under the names the model has for them (`Places.load`, and `entry` for the blocks that are read
while sampling). What is a little different in an INT8 matrix is added on the card: by `on_card` for a block that stays there,
and by the LayerOffloader for one on its way from its files. A block that is locked in host memory gets it there, once
(`Own.settle`): from then on its bytes are those of the whole file, and so is all that a step has to do with it.
"""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import threading

import torch

from .long_paths import io_path
from .model_folder import shared, sources, sure
from .weight_delta import ROOT, LayerChange, add, blocks, flat, furthest, layer_file
from .weight_own import changes_bytes, layout, own_changes

LAYERS = 'transformer_blocks.', 'token_refiner.refiner_blocks.'
KEEP_RESERVE = 4 * 2**30        # what stays free where the changes of streamed blocks are kept between the steps
AHEAD, READERS = 4, 2           # so many layers' changes lie read before they are wanted, 20 MB each; and the threads that read
ROOM = 8 << 20                  # the locked memory changes pass through grows by this
STAGED = 72 << 20               # what a pass takes of it, part of the plan: up to 24 MB for each block layers are read into


class Places:
    """Where the weight files of one loaded engine lie, decided once: a block read with no change added, or with one where none
    belongs, would be noise nothing reports."""

    def __init__(self, folder):
        self.folder, self.known, self.found, self.kept = Path(folder), shared(folder), {}, Kept()

    def of(self, file):
        if file not in self.found:
            found = sources(self.folder, file, self.known)
            if len(found) == 2:
                found = sure(self.folder, file, self.known)
            self.found[file] = found
        return self.found[file]

    def entry(self, file):
        """What SafetensorLayers takes for this weight file: its path, or (the path it would have, where each tensor lies)."""
        found = self.of(file)
        return found[0] if len(found) == 1 else (self.folder / file, layout(*found, file))

    def load(self, file, read):
        """The tensors of a weight file by name, read with `read(path, names)`. Those outside of the layers are whole; in a layer
        the INT8 ones that differ wait for the card (`bind`)."""
        found = self.of(file)
        if len(found) == 1:
            return read(found[0])
        places = layout(*found, file)           # no other tensor is read: the change is one file for all of them
        tensors = {path: read(path, sorted(there for at, there in places.values() if at == path)) for path in found}
        values = {name: tensors[path][there] for name, (path, there) in places.items()}
        for name, (parts, begins) in own_changes(found[1], names={name for name in places if not name.startswith(LAYERS)}).items():
            whole = values[name].clone()
            LayerChange({name: (parts, begins)}, {}).put({name: whole.view(-1)})
            values[name] = whole
        return values

    def tensor(self, file, name):
        """One tensor as the model has it."""
        from .streamed_weights import _open_safetensors
        found = self.of(file)
        path, there = (found[0], name) if len(found) == 1 else layout(*found, file)[name]
        with _open_safetensors(path, framework='pt', device='cpu') as opened:
            value = opened.get_tensor(there)
        if len(found) == 2 and (change := own_changes(found[1], name).get('')):
            value = value.clone()
            add(value.view(-1), *change)
        return value

    def bind(self, model):
        """Each layer of a model whose files lie in two gets its own part."""
        for name, layer in blocks(model):
            found = self.of(layer_file(name))
            if len(found) == 2 and name not in ROOT:
                layer._freevideo_own = Own(found[1], name + '.', self.kept)


class Kept:
    """The changes of one engine that host memory holds between the steps: they are part of what the plan gives the weights
    there. `owns`: of the layers that come to the card at every step."""

    def __init__(self):
        self.owns, self.reserve, self.planned, self.room = [], KEEP_RESERVE, None, None
        self.lock = threading.Lock()

    def plan(self, layers, blocks, planned):
        """`planned`: the bytes that may be locked for `layers`, of which `blocks` are transformer blocks. As many of them are
        locked as of whole files; where that is not all, the changes of the others have what is left."""
        from .vram_models import BLOCK_BYTES
        self.owns = [own for layer in layers if (own := getattr(layer, '_freevideo_own', None)) is not None]
        self.reserve, self.planned, self.room = KEEP_RESERVE, None, None
        if self.owns and planned and planned < blocks * BLOCK_BYTES - 10**6:      # a plan rounds
            from .streamed_weights import CONVERTED_RESERVE
            self.reserve, self.planned = CONVERTED_RESERVE, planned        # the plan left its working room already

    @property
    def limit(self):
        """The most the changes may take; None: what is free decides."""
        if self.planned is None:
            return self.room
        return max(0, self.planned - sum(own.locked for own in self.owns) - STAGED) + (self.room or 0)

    def bytes(self):
        # `ready` is looked at once: another thread may take it in between.
        return sum(ready.bytes() if (ready := own.ready) is not None else own.promised for own in list(self.owns) if own.kept)

    def hold(self):
        """Read what stays in host memory now, beside whatever comes next, not when the first step waits for it."""
        waiting = [own for own in self.owns if not (own.settled or own.locked or own.kept)]
        if waiting:
            pool = ThreadPoolExecutor(READERS, thread_name_prefix='freevideo-own')
            for own in waiting:
                pool.submit(own.hold)
            pool.shutdown(wait=False)

    def fits(self, size):
        from .streamed_weights import converted_fits
        limit = self.limit
        return converted_fits(size, self.reserve, None if limit is None else limit - self.bytes())

    def within(self, room=None):
        """For the request that comes next: `room` is what a memory budget the person set leaves beside what the plan
        counted. More than that is let go of."""
        self.room = None if room is None else max(0, room)
        limit = self.limit
        for own in reversed(self.owns):
            if limit is None or self.bytes() <= limit:
                break
            with own.guard:
                if own.kept:
                    own.ready, own.kept = None, False


def within_budget(engine, options, request):
    """For the request that comes next: inside of a memory budget the person set. An estimated one follows what is free."""
    kept = getattr(getattr(engine, 'weight_places', None), 'kept', None)
    if kept is None or not kept.owns:
        return
    budget = request.get('ram_budget_bytes')
    if budget is None or request.get('ram_budget_is_estimate') is True:
        return kept.within()
    from .vram_models import BLOCK_BYTES
    held = (options.get('pin_host_gb', 0.) * 1e9 if options.get('stream_weights')
            else (len(engine.transformer.transformer_blocks) - options.get('resident_blocks', 0)) * BLOCK_BYTES)
    kept.within(int(budget - engine.weight_cache_headroom_bytes - held))


def places(engine):
    """Those of this engine, as it was loaded."""
    found = getattr(engine, 'weight_places', None)
    if found is None:
        found = engine.weight_places = Places(engine.model_folder)
    return found


class Ahead:
    """Reads what each of these layers has of its own beside the caller, in the order they are wanted, a few layers before.
    Nothing is read past those few until one is taken, so a load that is given up reads no further."""

    def __init__(self, owns, count=AHEAD):
        self.waiting, self.out = deque(own for own in owns if own is not None and not own.settled), set()
        self.pool, self.lock = ThreadPoolExecutor(READERS, thread_name_prefix='freevideo-own'), threading.Lock()
        for own in self.waiting:
            own.queue = self
        with self.lock:
            for _ in range(count):
                self._next()

    def _next(self):
        while self.waiting:
            own = self.waiting.popleft()
            if own.queue is self:       # else it was taken before its turn came
                self.out.add(own)
                self.pool.submit(own.come)
                return

    def taken(self, own):
        with self.lock:
            if own in self.out:
                self.out.remove(own)
                self._next()
            if not self.out:
                self.pool.shutdown(wait=False)

    def close(self):
        with self.lock:
            self.waiting.clear()
        self.pool.shutdown(cancel_futures=True)


class Staging:
    """Locked memory that changes pass through on their way to the card, which reads it while the caller goes on: a copy out of
    ordinary memory holds the caller until all is done that was queued before it. Written again only once the card has read it."""

    def __init__(self):
        self.block, self.done, self.refused = None, None, False

    def take(self, changes):
        """The same changes in locked memory; as they are where the system refuses it."""
        wanted = sum(change.room() for change in changes)
        if not wanted or self.refused:
            return changes
        if self.done is not None:
            self.done.synchronize()
            self.done = None
        if self.block is None or self.block.numel() < wanted:
            from .residual import _locked_block_may_be_small
            let_go, self.block = self.block is not None, None
            size = -(-wanted // ROOM) * ROOM
            try:
                if _locked_block_may_be_small(size, _card(), let_go=let_go):
                    raise RuntimeError('The allocator kept a smaller block')
                self.block = torch.empty(size, dtype=torch.uint8, pin_memory=True)
            except (RuntimeError, MemoryError):
                self.refused = True
                return changes
        staged, at = [], 0
        for change in changes:
            staged.append(change.staged(self.block[at:]))
            at += change.room()
        return staged

    def queued(self, event):
        """The copies out of it are queued before `event`."""
        self.done = event


class Own:
    """What one layer is changed by."""

    def __init__(self, path, prefix, among=None):
        self.path, self.prefix, self.names, self.ready, self.kept = Path(path), prefix, None, None, False
        self.settled, self.locked = False, 0      # whether the layer's tensors have it, on the card or off it; its locked bytes
        self.among = Kept() if among is None else among
        # Whoever reads or takes it holds `guard`. `known`: {name: (where its parts begin, how far it reaches)}, worked out once.
        self.guard, self.known, self.queue, self.promised = threading.Lock(), {}, None, 0

    def _read(self):
        found = own_changes(self.path, self.prefix, begun={name: begins for name, (begins, _) in self.known.items()})
        change = LayerChange(found, {})
        change.reach = {name: self.known[name][1] if name in self.known else furthest(*value) for name, value in found.items()}
        self.known = {name: (value[1], change.reach[name]) for name, value in found.items()}
        return self._wanted(change)

    def _wanted(self, change):
        if self.names is not None:
            change.changes = {name: value for name, value in change.changes.items() if name in self.names}
        return change

    def leave(self):
        """The layer it was read ahead for is neither on the card nor locked. What stays in host memory is known only once all
        that is locked is (Kept.hold)."""
        if self.queue is not None:
            with self._taking():
                self.ready = self.ready if self.kept else None

    @contextmanager
    def _taking(self):
        """With `guard`; after it nobody reads it ahead any more, and its place among those that are is free (Ahead)."""
        with self.guard:
            queue, self.queue = self.queue, None
            yield
        if queue is not None:
            queue.taken(self)

    def come(self):
        """Ahead's thread. What goes wrong is said to whoever wants it: they read it again."""
        with self.guard:
            if self.queue is not None and self.ready is None:
                self.ready = self._read()

    def hold(self):
        """Read it and keep it for the steps to come, where there is room (Kept.hold)."""
        with self.guard:
            if self.settled or self.locked or self.kept:
                return
            size = self.ready.bytes() if self.ready is not None else changes_bytes(self.path, self.prefix)
            with self.among.lock:
                if not self.among.fits(size):
                    return
                self.promised, self.kept = size, True
            try:
                self.ready = self.ready or self._read()
            except BaseException:
                self.kept = False
                raise

    def prepare(self, staging=None):
        """For a reader's thread, so that the one that computes finds it read; with `staging` in locked memory."""
        with self.guard:
            if self.ready is None:
                self.ready = self._read()
            if staging is not None:
                self.ready, = staging.take([self.ready])

    def change(self, keep=False):
        """`keep`: this block comes to the card at every step; host memory holds its change where there is room for it, else
        it is read with the block each time."""
        with self._taking():
            found, self.ready = self.ready or self._read(), None
            if keep:
                with self.among.lock:
                    self.kept = self.kept or self.among.fits(found.bytes())
                if self.kept:
                    self.ready = found
        return found

    def settle(self, values, staging=None):
        """Add it to the layer's INT8 tensors in host memory, `values` by name, each a flat view of locked memory that nothing
        reads yet. By way of the card, which does in milliseconds what takes a processor seconds: the caller goes on, and calls
        `written` before anything reads them. INT8 wraps, so the bytes are those of the whole file wherever they are added."""
        with self._taking():
            change, self.ready, self.kept = self.ready or self._read(), None, False
        change.check(values)
        device = _card()
        if staging is not None and device.type == 'cuda':
            change, = staging.take([change])
        try:        # first, and together: a copy out of ordinary memory waits for all that was queued before it
            changes = {name: ({part: value.to(device, non_blocking=value.is_pinned()) for part, value in tensors.items()}, begins)
                       for name, (tensors, begins) in change.changes.items()}
        except (RuntimeError, MemoryError):
            device, changes = torch.device('cpu'), change.changes
        for name, found in changes.items():
            value = values[name]
            try:
                there = value.to(device, non_blocking=True)
                add(there, *found)
                value.copy_(there, non_blocking=True)       # the last thing: until here the host has the base's
            except (RuntimeError, MemoryError):
                if device.type == 'cpu':
                    raise
                there = None
                torch.cuda.synchronize()
                add(value, *change.changes[name])
        if staging is not None and device.type == 'cuda':
            staging.queued(torch.cuda.current_stream().record_event())
        self.settled = True

    def only(self, layer):
        """Without the matrices that something else has taken the place of."""
        with self.guard:
            self.names = {name for name, _ in layer.state_dict(keep_vars=True).items()}
            if self.ready is not None:
                self._wanted(self.ready)


def _card():
    return torch.device('cuda' if torch.cuda.is_initialized() else 'cpu')


def written():
    """Wait until what `Own.settle` gave the card to do is in host memory."""
    if _card().type == 'cuda':
        torch.cuda.synchronize()


def lacking(layer):
    """The Own of a layer whose tensors are the base's; None where they have what only this model has, and for whole files."""
    own = getattr(layer, '_freevideo_own', None)
    return None if own is None or own.settled else own


def as_filed(layer):
    """The layer has the bytes of its files again, or none."""
    if (own := getattr(layer, '_freevideo_own', None)) is not None:
        own.settled, own.locked = False, 0
        own.leave()


def on_card(layer):
    """Give a layer that has just come to the card, with the base's bytes, what only this model has. It stays in the tensors,
    also where they go back to host memory."""
    if (own := getattr(layer, '_freevideo_own', None)) is not None:
        own.locked = 0
    if (own := lacking(layer)) is not None:
        change = own.change()
        change.put(flat(layer, change))
        own.settled = True
