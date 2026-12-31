"""The text encoder goes from the drive to the card in large reads, where memory cannot keep its file.

Its weights are views of a mapped file. Copied from there, each page is waited for as the copy comes to it, and what memory
cannot hold is gone again before the next video. A reader fills a few locked buffers from the drive meanwhile, around the
system's file cache, and the copies to the card run beside it. The views stay the source: a weight taken off the card points
back at them, and whatever cannot be read this way is copied from them as before.

A computer that can keep the whole file reads it through the cache (encoder_read_ahead): the next load comes from memory.
"""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import partial
import os
import random

from .around_cache import SECTOR, open_file, read_at, supported

BUFFERS = 3                 # one going up, one read, one being read
PIECE = 64 * 2**20
ROOM = 4 * 2**30            # stays free beside the buffers
WORTH = 2**30               # fewer bytes than this are not worth the buffers
SAMPLE = 4096               # of every read so many bytes are compared with the file once they are on the card


def pieces(tensors, size):
    """Reads of whole sectors that cover (key, position in the file, bytes): [(first, length, [(key, from, in the read, bytes)])]."""
    reads = []
    for key, position, count in sorted(tensors, key=lambda row: row[1]):
        done = 0
        while done < count:
            here = position + done
            if reads and 0 <= here - reads[-1][0] - reads[-1][1] < SECTOR and here - reads[-1][0] < size:
                first, _, parts = reads[-1]
            else:
                first, parts = here // SECTOR * SECTOR, []
                reads.append([first, 0, parts])
            take = min(count - done, first + size - here)
            parts.append((key, done, here - first, take))
            reads[-1][1] = here + take - first
            done += take
    return [tuple(read) for read in reads]


class Upload:
    """The weights of `units` ([[(key, position, bytes)]], in the order they are taken) read ahead of their copies."""

    def __init__(self, path, identity, units, *, event, plane, held=None):
        self.path, self.identity, self.event, self.held = path, identity, event, held
        self.units = [pieces(unit, PIECE) for unit in units]
        self.reads, self.failed, self.stopped = deque(), None, False
        self.read_bytes = self.cached_bytes = 0
        self.sizes = [sum(count for _, _, count in unit) for unit in units]
        self.buffers = [[plane(PIECE + SECTOR), None] for _ in range(BUFFERS)]
        self.free = list(self.buffers)
        self.chance = random.Random()       # not the shared one: a video's seed is no business of this
        self.descriptor = open_file(path)
        try:
            self._same_file()
        except BaseException:
            self._shut()
            raise
        self.plan = deque((index, read) for index, unit in enumerate(self.units) for read in [None, *unit])
        self.mapped = set()             # units the system holds in memory: the views are quicker
        self.reader = ThreadPoolExecutor(1, thread_name_prefix='freevideo-encoder-upload')
        self._queue()

    def _same_file(self):
        found = os.fstat(self.descriptor)
        if (found.st_size, found.st_mtime_ns) != self.identity:
            raise ValueError('The encoder file is no longer the one that was opened')

    def _shut(self):
        descriptor, self.descriptor = self.descriptor, None
        if descriptor is not None:
            os.close(descriptor)

    def _queue(self):
        while self.free and self.plan:
            index, read = self.plan.popleft()
            if read is None:            # the look at a unit takes no buffer
                self.reads.append((index, None, self.reader.submit(self._look, index)))
            else:
                self.reads.append((index, read, self.reader.submit(self._read, index, read, self.free.pop(0))))

    def _look(self, index):
        reads = self.units[index]
        if self.held is not None and reads and self.held(self.path, reads[0][0], reads[-1][0] + reads[-1][1]):
            self.mapped.add(index)

    def _read(self, index, read, buffer):
        plane, done = buffer
        try:
            if done is not None:
                done.synchronize()      # the card still copies what was in it
            buffer[1] = None
            if self.stopped or self.failed is not None or index in self.mapped:
                return buffer, None
            first, wanted, _ = read
            start = -plane.data_ptr() % SECTOR
            whole, count = (wanted + SECTOR - 1) // SECTOR * SECTOR, 0
            with memoryview(plane.numpy())[start:start + whole] as room:
                while count < wanted:
                    count = count // SECTOR * SECTOR            # a short read ends on a sector everywhere but at the file's end
                    came = read_at(self.descriptor, room[count:whole], first + count)
                    if came <= 0 or count + came < wanted and came < SECTOR:
                        raise ValueError('Incomplete encoder file')
                    count += came
            return buffer, plane[start:start + wanted]
        except Exception as error:      # what is left comes from the views, which say themselves what is wrong with the file
            self.failed = self.failed or type(error).__name__
            return buffer, None

    def take(self, index, targets):
        """Copies a unit into `targets` ({key: bytes on the card}); False: copy it from the views, all of it."""
        whole = self.failed != 'other bytes'
        while self.reads and self.reads[0][0] <= index:
            unit, read, job = self.reads.popleft()
            got = job.result()
            if read is not None:
                buffer, data = got
                if unit == index and data is not None and whole:
                    for key, start, at, count in read[2]:
                        targets[key][start:start + count].copy_(data[at:at + count], non_blocking=True)
                    buffer[1] = self.event()
                elif unit == index:
                    whole = False
                self.free.append(buffer)
                del buffer, data, got   # or the last one would outlive the load
            self._queue()
        self.cached_bytes += self.sizes[index] if index in self.mapped else 0
        self.read_bytes += self.sizes[index] if whole else 0
        return whole

    def samples(self, index):
        """[(key, from, bytes)]: a place in every read of this unit."""
        rows = []
        for _, _, parts in self.units[index]:
            key, start, _, count = self.chance.choice(parts)
            size = min(count, SAMPLE)
            rows.append((key, start + self.chance.randint(0, count - size), size))
        return rows

    def close(self):
        """The last read and the last copies end, then the locked buffers go back to the system."""
        self.stopped = True
        self.reader.shutdown(cancel_futures=True)
        self.reads.clear()
        for _, done in self.buffers:            # those of a cancelled read too
            if done is not None:
                with suppress(Exception):       # the card may be what is gone: the first error is the one to tell
                    done.synchronize()
        self.free.clear()
        self.buffers.clear()
        self._shut()
        with suppress(Exception):
            import torch
            from .torch_compat import empty_host_cache
            empty_host_cache(torch)


def wanted():
    """FREEVIDEO_BLOCK_READS=cache keeps every read in the file cache, =direct asks for these on Windows too."""
    from .streamed_weights import _reads_beside_compute
    from .system import windows
    return supported() and _reads_beside_compute(not windows())


def upload(path, units, kept=None):
    """An Upload for these units, or None: another system, no room for the buffers, or a file that memory can keep. `kept` is
    called for the last of these."""
    import torch
    from .encoder_checkpoint import mapped_identity
    from .encoder_read_ahead import can_keep
    from .hardware import cgroup_memory
    from .residual import locked_plane
    from .streamed_weights import _in_memory
    from .system import system_memory, windows
    identity = mapped_identity(path)
    if identity is None or not wanted() or not torch.cuda.is_available() or sum(row[2] for unit in units for row in unit) < WORTH:
        return None
    if can_keep(identity[0]):
        if kept is not None:
            kept()
        return None
    memory, limited = system_memory(), cgroup_memory().get('reclaimable_available_bytes')
    room = min(value for value in (memory.get('physical_available_bytes') or memory['available_bytes'], limited) if value is not None)
    if room < ROOM + BUFFERS * PIECE:
        return None

    def event():
        found = torch.cuda.Event()
        found.record()
        return found
    try:
        return Upload(path, identity, units, event=event, plane=partial(locked_plane, dtype=torch.uint8, device='cuda'),
                      held=None if windows() else _in_memory)
    except (OSError, ValueError, RuntimeError, MemoryError):    # a drive without such reads; locked memory has a limit of its own
        return None
