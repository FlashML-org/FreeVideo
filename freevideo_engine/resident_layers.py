"""Blocks planned to stay on the card that leave it while other programs need the room, and come back.

Only the place of the weights changes: a block that left is copied to the card for its own turn and let go of after it, so every
value is the one it was. A pass without pressure has no hook of this and reads nothing for it.
"""
import time

import torch

from .room.stays import leaving

SMALL = 1 << 20     # what is smaller stays: moving it brings nothing


def _weights(block, device='cuda'):
    """What the block has on the card, each tensor once."""
    seen = set()
    for value in (*block.parameters(), *block.buffers()):
        if value.device.type == device and id(value) not in seen and value.numel() * value.element_size() >= SMALL:
            seen.add(id(value))
            yield value


def host_room():
    """Bytes of main memory the copies may take, or None where nothing says."""
    from .hardware import cgroup_memory
    from .offload import HOST_PREFETCH_HEADROOM
    from .system import system_memory
    try:
        memory = system_memory()
        said = [memory.get('physical_available_bytes') or memory.get('available_bytes'), memory.get('commit_available_bytes'),
                cgroup_memory().get('reclaimable_available_bytes')]
    except (OSError, ValueError, TypeError, KeyError):
        return None
    said = [one for one in said if one is not None]
    return max(0, min(said) - HOST_PREFETCH_HEADROOM) if said else None


class ResidentLayers:
    """`blocks`: the resident ones, in the order they run, first of the model's `count`; `host_room()`: bytes of main memory that may be taken, or None."""

    def __init__(self, blocks, count, host_room=host_room, clock=time.perf_counter, device='cuda', held=torch.cuda.memory_allocated):
        self.blocks, self.count, self.host_room, self.clock, self.device, self.held = list(blocks), count, host_room, clock, device, held
        self.off = {}           # index -> (its tensors, their copies in main memory, hooks)
        self.spent = set()      # blocks that gave nothing back: something else holds their weights
        self.most = 0           # blocks that were off at once
        self.seconds = 0.       # spent on copies
        self.pass_begins()

    def bytes(self, index):
        held = self.off.get(index)
        return sum(one.numel() * one.element_size() for one in (held[1] if held else _weights(self.blocks[index], self.device)))

    def saved(self):
        """Bytes of the card a step takes less than with every block on it: the largest of those that are off passes through."""
        sizes = [self.bytes(index) for index in self.off]
        return sum(sizes) - max(sizes, default=0)

    def give_back(self, size, running=None):
        """Blocks leave until `size` bytes are free, those first whose next turn is farthest; `running`: the one at work (0-based), None between two
        steps. -> bytes given back, 0 where none is left, None where none can go just now. One block's room is needed for the copies,
        so the first one that leaves does not count."""
        left = [index for index in range(len(self.blocks)) if index not in self.off and index not in self.spent]
        if not left or not self.off and len(left) < 2:
            return 0
        busy = () if running is None else (running, running + 1)
        now = 0 if running is None else running
        free = leaving([index for index in left if index not in busy], now, self.count)
        freed, passing = 0, 0 if self.off else max(map(self.bytes, left))
        for index in free:
            if freed - passing >= size:
                break
            room = self.host_room()
            if room is not None and room < self.bytes(index):
                break
            freed += self._leave(index)
        return max(0, freed - passing) or None

    @torch.no_grad()
    def _leave(self, index):
        began, held = self.clock(), self.held()
        block, tensors = self.blocks[index], list(_weights(self.blocks[index], self.device))
        places = {one.untyped_storage().data_ptr() for one in tensors}
        if len(places) < len(tensors) or any(one.untyped_storage().nbytes() != one.numel() * one.element_size() for one in tensors):
            self.spent.add(index)       # parts of something larger: that would stay
            return 0
        kept = [one.detach().to('cpu', copy=True) for one in tensors]
        for one in tensors:
            one.data = torch.empty(0, dtype=one.dtype, device=one.device)
        freed = held - self.held()
        hooks = (block.register_forward_pre_hook(lambda *_: self._bring(index)),
                 block.register_forward_hook(lambda *_: self._let_go(index), always_call=True))
        self.off[index] = tensors, kept, hooks
        self.seconds += self.clock() - began
        if freed <= 0:
            self.spent.add(index)       # something else holds them
            self._return(index)
            return 0
        self.most = max(self.most, len(self.off))
        return freed

    def _return(self, index):
        """The block is on the card for good again. False where there was no room after all: it goes on coming for its turn."""
        try:
            self._bring(index)
        except torch.cuda.OutOfMemoryError:
            self._let_go(index)
            return False
        for hook in self.off.pop(index)[2]:
            hook.remove()
        return True

    @torch.no_grad()
    def _bring(self, index):
        began, (tensors, kept, _) = self.clock(), self.off[index]
        for one, copy in zip(tensors, kept):
            one.data = copy.to(self.device, copy=True)
        self.seconds += self.clock() - began

    @torch.no_grad()
    def _let_go(self, index):
        for one in self.off[index][0]:
            one.data = torch.empty(0, dtype=one.dtype, device=one.device)

    def come_back(self, room):
        """Between two steps: blocks return for good as far as `room` bytes reach, those first that run first. -> bytes taken."""
        taken = 0
        for index in sorted(self.off):
            size = self.bytes(index)
            if taken + size > room:
                break       # the room the others pass through stays counted: it is returned with the last one
            if not self._return(index):
                break
            taken += size
        return taken

    def fit(self, limit, options, canvas):
        """Before a pass: as many leave as its first step may need, by the same measure as the plan. What was too much comes back after it."""
        from .resident_models import sampling_workspace
        need = sampling_workspace(options, canvas)[0] + sum(map(self.bytes, range(len(self.blocks)))) - self.saved()
        return self.give_back(need - limit) or 0 if need > limit else 0

    def pass_begins(self):
        """The card's highest mark starts again, perhaps with blocks an earlier pass left off the card."""
        self.peak = self.missing = 0
        self.step_begins()

    def step_begins(self):
        self.before = self.saved()

    def missing_at(self, peak):
        """Bytes that were off the card in the step in which the pass reached `peak`: with all of them there it takes that much more."""
        if peak > self.peak:
            self.peak, self.missing = peak, self.before
        return self.missing

    def record(self):
        """For the report: blocks off the card at once and at the end, and what the copies took. None where none left."""
        return dict(most_off=self.most, off_at_end=len(self.off), copy_seconds=round(self.seconds, 3)) if self.most else None


def of_engine(engine):
    """Those of the pass that begins: with what an earlier pass left off the card. None where there are too few."""
    held = getattr(engine, 'planned_layers', None)
    if held is not None and held.off:
        return held
    count = engine.config.get('resident_blocks') or 0
    if count < 2 or engine.device_backend.capabilities.name != 'cuda':
        return None
    blocks = engine.transformer.transformer_blocks
    return ResidentLayers(blocks[:count], len(blocks))
