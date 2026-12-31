"""Blocks that stay in locked host memory are read into it while the rest of the model loads, on Linux.

Locking them was the last thing a load did, one block after another, with everything else waiting for it: the longer the more
blocks a computer has room for. Here a thread begins with the load. offload.pin_layer_weights takes what is ready, waits for
what is being read and does the rest itself as before. The tensors are the same bytes of the same files.
"""
import functools
import threading
import time


class PinAhead:
    def __init__(self, source, order, budget, *, capacity, first=None, stays=None):
        """`source`: a SafetensorLayers, `order`: its layers in the order they are wanted, `budget`: bytes of all of them,
        `capacity()`: bytes that may be locked now, `first()`: what has to be in memory before that is asked."""
        from .block_upload import layouts
        self.source, self.order, self.budget, self.capacity, self.first, self.stays = source, list(order), budget, capacity, first, stays
        self.layouts, self.locked = layouts(source), 0
        self.planned = min(budget, sum(sum(source.layer_bytes(index).values()) for index in self.order))
        self.ready, self.stopping, self.seconds, self.reason = {}, threading.Event(), 0., None
        self.done = {index: threading.Event() for index in self.order}
        self.thread = threading.Thread(target=self._run, name='freevideo-pin-ahead', daemon=True)
        self.thread.start()

    def _run(self):
        began = time.perf_counter()
        try:
            if self.first is not None:
                self.first()
            for index in self.order:
                size = sum(self.source.layer_bytes(index).values())
                if self.stopping.is_set():
                    self.reason = 'stopped'
                elif self.locked + size > self.budget:
                    self.reason = 'budget'
                elif size > self.capacity():
                    self.reason = 'memory'
                if self.reason is not None:
                    return
                planes = self._planes(index)
                tick = time.monotonic()
                if not self.source.stage_into(index, self.layouts[index], planes, keep=self.stays is not None and self.stays.keep):
                    self.reason = 'format'
                    return
                if self.stays is not None:
                    self.stays.read(size, time.monotonic() - tick)
                self.ready[index] = planes
                self.locked += size
                self.done[index].set()
        except Exception as error:      # locked memory has a limit of its own, and a file that is not right is told by the load itself
            self.reason = ' '.join(str(part) for part in (type(error).__name__, getattr(error, 'errno', None)) if part is not None)
        finally:
            self.seconds = time.perf_counter() - began
            for event in self.done.values():
                event.set()

    def _planes(self, index):
        """One locked buffer for a whole layer: buffers of changing sizes would each empty the allocator's cache first. The load
        gives its own buffers back meanwhile, so only one that is known to be long enough is written to."""
        import torch
        from .residual import locked_plane
        sizes = {}
        for _, _, dtype, offset, count, _ in self.layouts[index]:
            sizes[dtype] = max(sizes.get(dtype, 0), (offset + count) * dtype.itemsize)
        whole = locked_plane(sum(-(-size // 64) * 64 for size in sizes.values()), torch.uint8, 'cuda', sure=True)
        planes, start = {}, 0
        for dtype, size in sizes.items():
            planes[dtype] = whole[start:start + size].view(dtype)
            start += -(-size // 64) * 64
        return planes

    def bytes(self):
        return sum(sum(plane.numel() * plane.element_size() for plane in planes.values()) for planes in list(self.ready.values()))

    def take(self, index, wanted, waiting=lambda: None):
        """The tensors `wanted` ({name: (dtype, shape)}) of a layer in locked memory, or None where it did not get there or holds
        others than those. A layer is given once. `waiting()` is called while it is still being read, and may end the load."""
        if index not in self.done:
            return None
        while not self.done[index].wait(.1):
            waiting()
        planes = self.ready.pop(index, None)
        if planes is None or {name: (dtype, shape) for _, name, dtype, _, _, shape in self.layouts[index]} != wanted:
            return None
        return {name: planes[dtype][offset:offset + count].view(shape) for _, name, dtype, offset, count, shape in self.layouts[index]}

    def close(self):
        """No more is read, and what nobody took goes back."""
        self.stopping.set()
        self.thread.join()
        self.ready.clear()


def closed_when_a_load_fails(load):
    """For Engine.__init__: whatever ends a load also ends the reader it left in `self.pins_ahead`, or a second try would find
    less memory to lock."""
    @functools.wraps(load)
    def loads(engine, *args, **options):
        try:
            load(engine, *args, **options)
        except BaseException:
            if (reader := vars(engine).pop('pins_ahead', None)) is not None:
                reader.close()
            raise
    return loads


def ahead(paths, prefixes, order, budget, *, capacity, first=None):
    """The reader, or None where the blocks are locked as before: another system, a driver that does not say how long a block is,
    or files that are not read this way."""
    import sys
    if not prefixes or not sys.platform.startswith('linux'):
        return None
    import torch
    from . import residual
    from .streamed_weights import NextLoad, SafetensorLayers
    if not torch.cuda.is_available() or residual.driver() is None:
        return None
    source = SafetensorLayers(paths, prefixes, beside_compute=True)
    if not source.beside_compute:
        return None
    size = min(budget, sum(sum(source.layer_bytes(index).values()) for index in order))
    return PinAhead(source, order, budget, capacity=capacity, first=first, stays=NextLoad(size, beside=size))
