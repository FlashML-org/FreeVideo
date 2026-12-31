"""Blocks that stay on the card are read from the drive while the one before them goes up, on Linux.

Loading bound each block to a mapping of its file and copied it to the card from there, so the thread that loads waited for
the drive page by page: 10 to 20 s for the 21 GB of a model that is not in the file cache. Here a reader fills locked buffers
through SafetensorLayers.stage_into, around the file cache where the system does not hold the file, and the copy to the card
runs beside it. The tensors that arrive are the same. Of a model whose files lie in two (shared_reading) they are the base's,
and what is added to them on the card is read here too.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import partial
import time

BUFFERS = 3                 # one going up, one read, one being read
ROOM = 4 * 2**30            # stays free beside the buffers


def layouts(source):
    """Where each tensor of a layer goes in one buffer a number type: (None, name, dtype, offset, count, shape) for every layer."""
    import torch
    from .streamed_weights import _TORCH_DTYPES
    found = []
    for prefix in source.prefixes:
        rows, counts = [], {}
        for key, (_, _, stored, shape) in source.byte_ranges.items():
            if key.startswith(prefix):
                dtype, count = getattr(torch, _TORCH_DTYPES[stored]), 1
                for extent in shape:
                    count *= extent
                rows.append((None, key[len(prefix):], dtype, counts.get(dtype, 0), count, tuple(shape)))
                counts[dtype] = counts.get(dtype, 0) + count
        found.append(rows)
    return found


class _Buffer:
    def __init__(self, planes, staging=None):
        self.planes, self.done, self.staging = planes, None, staging


class BlocksAhead:
    def __init__(self, source, *, event, pin=True, layers=(), stays=None):
        """`source`: a SafetensorLayers with one entry a block, taken in its order. `event()`: marks the copies queued so far
        and has `synchronize()`. `layers`: the blocks themselves, in the same order. `stays`: a NextLoad."""
        import torch
        self.source, self.event, self.used, self.stays = source, event, {}, stays
        self.own = [getattr(layer, '_freevideo_own', None) for layer in layers]
        self.layouts, sizes = layouts(source), {}
        for rows in self.layouts:
            for _, _, dtype, offset, count, _ in rows:
                sizes[dtype] = max(sizes.get(dtype, 0), offset + count)
        from .residual import locked_plane
        from .shared_reading import Staging
        plane = partial(locked_plane, device='cuda') if pin else torch.empty
        self.free = [_Buffer({dtype: plane(count, dtype=dtype) for dtype, count in sizes.items()}, Staging() if pin else None)
                     for _ in range(min(BUFFERS, len(self.layouts)))]
        self.reader, self.reads, self.next = ThreadPoolExecutor(1, thread_name_prefix='freevideo-blocks'), {}, 0
        self._queue()

    def _queue(self):
        while self.free and self.next < len(self.layouts):
            self.reads[self.next] = self.reader.submit(self._read, self.next, self.free.pop(0))
            self.next += 1

    def _read(self, index, buffer):
        if buffer.done is not None:
            buffer.done.synchronize()       # the card still copies the block before from it
        began = time.monotonic()
        if not self.source.stage_into(index, self.layouts[index], buffer.planes, keep=self.stays is not None and self.stays.keep):
            raise RuntimeError('This block cannot be read straight into a buffer')
        if self.stays is not None:
            self.stays.read(sum(self.source.layer_bytes(index).values()), time.monotonic() - began)
        if index < len(self.own) and self.own[index] is not None:
            self.own[index].prepare(buffer.staging)
        return buffer

    def take(self, index):
        """The tensors of a block by their names in the file. They are the buffer's own until `uploaded`."""
        buffer = self.used[index] = self.reads.pop(index).result()
        prefix = self.source.prefixes[index]
        return {prefix + name: buffer.planes[dtype][offset:offset + count].view(shape)
                for _, name, dtype, offset, count, shape in self.layouts[index]}

    def uploaded(self, index):
        """Its copies to the card are queued, and those of what is added to it."""
        buffer = self.used.pop(index)
        buffer.done = self.event()
        if buffer.staging is not None:
            buffer.staging.queued(buffer.done)
        self.free.append(buffer)
        del buffer      # or the last one would outlive the load: `close` can give back only what nobody holds
        self._queue()
        if self.next == len(self.layouts) and not self.reads and not self.used:
            self.close()

    def __enter__(self):
        return self

    def __exit__(self, kind, error, trace):
        """A load that ends early gives the locked buffers back too, whatever ended it."""
        if kind is not None:
            with suppress(Exception):       # the card may be what is gone: the first error is the one to tell
                self.close()

    def close(self):
        """The last read and the last copies end, then the locked buffers go back to the system."""
        import torch
        from .torch_compat import empty_host_cache
        self.reader.shutdown(cancel_futures=True)
        for buffer in self.free:
            if buffer.done is not None:
                buffer.done.synchronize()
            del buffer
        self.next, self.reads, self.used, self.free = len(self.layouts), {}, {}, []
        empty_host_cache(torch)


def ahead(paths, prefixes, layers=()):
    """A reader for these blocks, or None where they are loaded as before: another system, no room, or switched off.
    `paths`: as SafetensorLayers takes them; `layers`: the blocks, bound to what only their model has (Places.bind)."""
    import sys
    if not prefixes or not sys.platform.startswith('linux'):
        return None
    import torch
    from .hardware import cgroup_memory
    from .streamed_weights import NextLoad, SafetensorLayers
    from .system import system_memory
    if not torch.cuda.is_available():
        return None
    source = SafetensorLayers(paths, prefixes, beside_compute=True)
    if not source.beside_compute:
        return None
    memory, limited = system_memory(), cgroup_memory().get('reclaimable_available_bytes')
    room = min(value for value in (memory.get('physical_available_bytes') or memory['available_bytes'], limited) if value is not None)
    sizes = [sum(source.layer_bytes(index).values()) for index in range(len(prefixes))]
    buffers = BUFFERS * max(sizes)
    if room < ROOM + buffers:
        return None

    def event():
        found = torch.cuda.Event()
        found.record()
        return found
    try:
        return BlocksAhead(source, event=event, layers=layers, stays=NextLoad(sum(sizes), beside=buffers))
    except (RuntimeError, MemoryError, KeyError):   # locked memory has a limit of its own; a number type of a later file
        return None
