"""Progressive residency: take host memory in the background while sampling streams, and pin layers as it comes.

Taking other programs' memory before the weights load makes the user wait while the system writes those programs to
its page file (24-38 s per GiB measured on a 126 MB/s drive). Here sampling starts at once with the memory that is
free. A background thread allocates one streamed layer's pinned planes at a time, which makes the system page others
out gradually, and the sampler adopts the planes that are ready at each step boundary (LayerOffloader.adopt_pinned):
from then on that layer is copied from RAM instead of read from the drive. Values do not change, only where they come
from. The thread stops at the target, when an allocation is refused or would leave too little commit, when taking
stops paying back within the remaining steps, or when the sampler sees steps slow down while it takes (the page-out
competing with the weight reads on the same drive). What it adopted stays pinned; planes not yet adopted are freed.

FREEVIDEO_PROGRESSIVE_GIB sets the target for measurements; nothing else turns it on yet.
"""
import collections
import os
import statistics
import threading
import time

GiB = 1 << 30
# Layers adopted at one boundary: each is read once there, so a boundary never waits for many reads.
PER_BOUNDARY = 4
# Commit kept free beside what is taken (Windows charges pinned planes to commit).
COMMIT_RESERVE = GiB
# Steps this much slower than before taking began, while taking, stop the taking.
SLOWDOWN = 1.3


def target_bytes():
    """FREEVIDEO_PROGRESSIVE_GIB as bytes; 0 when unset or invalid."""
    try:
        value = float(os.environ.get('FREEVIDEO_PROGRESSIVE_GIB', ''))
    except ValueError:
        return 0
    return int(value * GiB) if value > 0 and value == value and value != float('inf') else 0


def layer_bytes(offloader, index):
    return sum(count * parameter.element_size() for parameter, _, _, _, count, _ in offloader.layout[index])


class Residency:
    """Background allocation of pinned layer planes, adopted by the sampler at step boundaries."""

    def __init__(self, offloader, target, *, steps, commit=None, clock=time.perf_counter):
        self.offloader = offloader
        self.target = int(target)
        self.steps = steps
        self.clock = clock
        self.commit = commit
        views = getattr(offloader.weight_source, 'host_views', None) or {}
        # Disk-backed layers first: each one adopted ends one drive read per step.
        self.order = [index for index, pinned in enumerate(offloader.pinned_layers)
                      if not pinned and index not in views]
        self.ready = collections.deque()
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.thread = None
        self.allocated = []
        self.adopted = []
        self.reason = None
        self.before = []
        self.boundaries = []
        self.remaining = steps

    def start(self):
        if self.target <= 0 or not self.order:
            self.reason = 'nothing_to_take'
            return self
        self.thread = threading.Thread(target=self._run, name='freevideo-progressive', daemon=True)
        self.thread.start()
        return self

    def _commit_available(self):
        if self.commit is not None:
            return self.commit()
        from .system import system_memory
        return system_memory().get('commit_available_bytes')

    def _run(self):
        taken = 0
        for index in self.order:
            if self.stopping.is_set():
                return
            size = layer_bytes(self.offloader, index)
            if taken + size > self.target:
                self.reason = 'target'
                return
            commit = self._commit_available()
            if type(commit) is int and commit - size < COMMIT_RESERVE:
                self.reason = 'commit'
                return
            started = self.clock()
            try:
                planes = self.offloader.layer_planes(index)
            except (RuntimeError, MemoryError):
                self.reason = 'allocation_refused'
                return
            seconds = self.clock() - started
            taken += size
            with self.lock:
                self.allocated.append(dict(index=index, bytes=size, seconds=seconds))
                self.ready.append((index, planes))
                remaining = self.remaining
            read = self._read_seconds(size)
            # The planes pay back once the layer stops being read: one read per remaining step. An allocation that
            # took longer than that saved is the page-out outrunning its use; stop after keeping this one.
            if read is not None and seconds > read * max(0, remaining - 1):
                self.reason = 'no_payback'
                return
        self.reason = 'all_layers'

    def _read_seconds(self, size):
        """Seconds the drive took per byte in this pass so far, times `size`; None before any read was timed."""
        stats = list(getattr(self.offloader, 'transfers', None) or ())
        if not stats:
            return None
        host = sum(entry[1] for entry in stats)
        moved = sum(entry[4] for entry in stats)
        return host * size / moved if host > 0 and moved > 0 else None

    def at_boundary(self, step_seconds, remaining):
        """At an idle step boundary: watch the step time, then adopt up to PER_BOUNDARY ready layers."""
        with self.lock:
            self.remaining = remaining
            taking = self.thread is not None and self.thread.is_alive()
            started = bool(self.allocated)
        if not started:
            self.before.append(step_seconds)
        elif taking and len(self.before) >= 2 and step_seconds > SLOWDOWN * statistics.median(self.before[1:] or self.before):
            # The page-out is slowing the steps more than one layer per step can repay soon: keep what is taken.
            self.stop('slowdown')
        adopted = []
        if remaining > 0:
            while len(adopted) < PER_BOUNDARY:
                with self.lock:
                    if not self.ready:
                        break
                    index, planes = self.ready.popleft()
                if self.offloader.adopt_pinned(index, planes):
                    adopted.append(index)
        self.adopted.extend(adopted)
        self.boundaries.append(dict(step_seconds=step_seconds, adopted=adopted,
                                    allocated_bytes=sum(entry['bytes'] for entry in self.allocated)))
        return adopted

    def stop(self, reason):
        if self.reason is None:
            self.reason = reason
        self.stopping.set()

    def close(self):
        """Stop taking and free planes not adopted; return the record for the pass's offload stats."""
        self.stop('pass_end')
        if self.thread is not None:
            self.thread.join()
        with self.lock:
            self.ready.clear()
        return dict(target_bytes=self.target, reason=self.reason, allocations=list(self.allocated),
                    adopted_layer_indices=list(self.adopted),
                    adopted_bytes=sum(entry['bytes'] for entry in self.allocated if entry['index'] in self.adopted),
                    boundaries=list(self.boundaries))
