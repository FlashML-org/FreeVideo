"""Sequential module offloading with bounded pinned-host and CUDA buffers."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from contextlib import contextmanager, nullcontext
import json
import os
import re
import threading
import time
import weakref

import torch
from . import shared_reading
from .residual import _locked_block_may_be_small, locked_empty, locked_plane
from .room.stays import leaving, staying


def cpu_weights(layer):
    """Frozen parameters and CPU buffers (including official FP8 weights/scales).

    Precomputed modulation tables already resident on CUDA are left in place.
    Only immutable buffers may be included in an offloaded layer.
    """
    for name, value in layer.named_parameters():
        if value.device.type != 'cpu' or value.requires_grad:
            raise ValueError('Offloaded parameters must be frozen CPU tensors')
        yield name, value
    for name, value in layer.named_buffers():
        if value.device.type == 'cpu':
            if value.requires_grad:
                raise ValueError('Offloaded buffers must be frozen')
            yield name, value


def _pin_reservation(sizes):
    """Charge the host allocator's configured rounding, not only tensor bytes."""
    settings = os.environ.get('PYTORCH_ALLOC_CONF', os.environ.get('PYTORCH_CUDA_ALLOC_CONF', ''))
    threshold = float('inf')
    for option in ('pinned_max_round_threshold_mb', 'pinned_max_cached_size_mb'):
        match = re.search(r'(?:^|,)\s*' + option + r':\s*(\d+)(?:,|$)', settings)
        if match:
            threshold = min(threshold, int(match[1]) * 2**20)
    return sum((1 << (size - 1).bit_length()) if 0 < size <= threshold else size for size in sizes)


def live_pin_capacity(*, headroom_bytes=None, nonlocal_reserve_bytes=None, commit_reserve_bytes=0):
    """Bytes that page-locking may take now, beyond the working headroom."""
    return min(live_pin_limits(headroom_bytes=headroom_bytes, nonlocal_reserve_bytes=nonlocal_reserve_bytes,
                               commit_reserve_bytes=commit_reserve_bytes).values())


def live_pin_limits(*, headroom_bytes=None, nonlocal_reserve_bytes=None, commit_reserve_bytes=0):
    """What page-locking may take now under each limit: 'physical', 'commit' and 'nonlocal'.

    The capacity is the smallest; its name says which limit locked fewer layers.
    Only 'commit' is the Windows virtual memory a person can enlarge.
    """
    # Charge free physical memory only. Effective availability credits this
    # tree's reclaimable mapped pages, which is right for measuring pressure
    # but wrong for deciding how much to lock: locked pages cannot be
    # reclaimed, so space that only exists after reclaim cannot back them.
    # Crediting them raised the cap to about 15 GiB and cudaHostAlloc failed
    # with cudaErrorMemoryAllocation during load. On Windows, pinned pages
    # also consume system commit, so physical headroom alone can be wildly
    # optimistic when the pagefile is nearly full. Cap against both counters;
    # Linux reports no separate commit budget here and remains unchanged.
    #
    # The planned budget came from availability measured before text encoding
    # ran, and a plan made at 22.70 GiB free pinned 10.88 GiB and left 1.73 GiB,
    # under the emergency floor, because encoding had taken the host to
    # 2.77 GiB. Cap against live availability so whole groups drop out and keep
    # their mapped storage instead of failing the request.
    from .system import system_memory, HOST_WEIGHT_HEADROOM
    if headroom_bytes is None:
        headroom_bytes = HOST_WEIGHT_HEADROOM
    if type(headroom_bytes) is not int or headroom_bytes < 2 * 2**30:
        raise ValueError('Pinning must preserve at least 2 GiB of host working space')
    memory = system_memory()
    available = memory.get('physical_available_bytes') or memory['available_bytes']
    limits = dict(physical=available - headroom_bytes)
    commit_available = memory.get('commit_available_bytes')
    if commit_available is not None:
        # WDDM charges this process's GPU allocations to system commit as they
        # are made, so allocator room the request has not reserved yet cannot
        # back locked pages either. Pinning against commit alone left an 8 GiB
        # card's request with under 1 GiB of commit once sampling reserved its
        # workspace, and live pressure then switched off host read-ahead and
        # the step cache for the rest of the request. The caller passes that
        # unreserved allocator room; physical RAM is not charged for it.
        limits['commit'] = commit_available - commit_reserve_bytes - headroom_bytes
    from .system import windows
    if windows():
        # Free RAM does not bound locked pages on Windows: the WDDM non-local
        # budget does. A 3.5 GiB working allowance on a 27.98 GiB machine pinned
        # past it on the second request, and every retry failed the same way.
        # The reserve covers locked buffers allocated after the weights; the
        # caller adds its request's CPU attention readouts to the default.
        from .windows_gpu_memory import nonlocal_pin_capacity, NONLOCAL_PIN_RESERVE
        reserve = NONLOCAL_PIN_RESERVE if nonlocal_reserve_bytes is None else nonlocal_reserve_bytes
        capacity = nonlocal_pin_capacity(reserve)
        if capacity is None and memory.get('total_bytes'):
            # Without a DXGI reading, assume the Windows default of half of RAM.
            try:
                pinned = torch.cuda.memory.host_memory_stats()['allocated_bytes.current']
            except (RuntimeError, KeyError, AttributeError):
                pinned = 0
            capacity = max(0, memory['total_bytes'] // 2 - pinned - reserve)
        if capacity is not None:
            limits['nonlocal'] = capacity
    return limits


def pin_limit(needed=None, **pin_options):
    """The limit that kept `needed` bytes from being locked now, or None if none did or it cannot be read.

    'commit' only when Windows commit alone was short: with physical memory or
    the GPU driver's limit short as well, more virtual memory would not have
    made room, so the smallest of those is named instead. Without `needed`,
    the limits that set the capacity now.
    """
    try:
        limits = live_pin_limits(**pin_options)
    except Exception:
        # Only a report label: a failed reading must never stop loading.
        return None
    if needed is None:
        needed = min(limits.values()) + 1
    short = {name: value for name, value in limits.items() if value < needed}
    others = {name: value for name, value in short.items() if name != 'commit'}
    if others:
        return min(others, key=others.get)
    return 'commit' if short else None


@torch.no_grad()
def pin_layer_weights(layers, max_bytes=None, *, headroom_bytes=None, nonlocal_reserve_bytes=None,
                      commit_reserve_bytes=0, progress=None, limits=None, source=None, ahead=None):
    """Pack immutable CPU parameters into persistent pinned planes, one per dtype.

    This optional mode trades pageable/mapped storage for locked host residency.
    Rebinding preserves parameter values and permits direct asynchronous H2D.
    The first group the live capacity leaves out, but the budget would take,
    puts the name of the limit into an empty `limits` list (see live_pin_limits).
    `source`, with the index of each layer in it, reads the files straight into the planes: (weights, {id(layer): index}).
    What a layer's files have beside a shared base is added here, once (shared_reading.Own.settle).
    `ahead`: a PinAhead that has been reading the same layers since the load began; what it has is taken, the rest is read here.
    """
    if type(commit_reserve_bytes) is not int or commit_reserve_bytes < 0:
        raise ValueError('Commit reserve must be a nonnegative byte count')
    layers = list(layers)
    layer_groups, taken = [], []
    for layer in layers:
        by_dtype = {}
        for name, parameter in cpu_weights(layer):
            if not isinstance(parameter, torch.nn.Parameter) and parameter._base is not None:
                # safetensors buffers are views. Reassigning their .data alone
                # keeps the old view base (and mapped FP8 file) alive alongside
                # the pinned copy. Detach the registered buffer first; this
                # shares the bytes without retaining view metadata.
                parent, _, leaf = name.rpartition('.')
                owner = layer.get_submodule(parent) if parent else layer
                parameter = parameter.detach()
                setattr(owner, leaf, parameter)
            by_dtype.setdefault(parameter.dtype, []).append((name, parameter))
        index = source[1].get(id(layer)) if source is not None else None
        ready = None
        if ahead is not None and index is not None:
            # Told of while a layer is waited for as well: whoever wants the card back is asked there.
            now = (lambda: progress(ahead.locked, ahead.planned)) if progress is not None else (lambda: None)
            ready = ahead.take(index, {name: (p.dtype, tuple(p.shape)) for named in by_dtype.values() for name, p in named}, now)
            now()
        if ready is not None:
            taken.append((layer, by_dtype, ready))
            continue
        layer_groups.append([(dtype, [p for _, p in named], (index, [n for n, _ in named], layer)) for dtype, named in by_dtype.items()])

    cap = live_pin_capacity(headroom_bytes=headroom_bytes, nonlocal_reserve_bytes=nonlocal_reserve_bytes,
                            commit_reserve_bytes=commit_reserve_bytes)
    pinned = sum(value.numel() * value.element_size() for _, _, ready in taken for value in ready.values())     # `cap` is without them
    if max_bytes is not None:
        max_bytes = max(0, max_bytes - pinned)
    budget = max_bytes
    max_bytes = cap if max_bytes is None else min(max_bytes, cap)

    groups, sizes, reserved = [], [], 0
    for entries in layer_groups:
        current_sizes = [sum(p.numel() * p.element_size() for p in parameters) for _, parameters, _ in entries]
        current_reserve = _pin_reservation(current_sizes)
        if reserved + current_reserve > max_bytes:
            if limits == [] and (budget is None or reserved + current_reserve <= budget):
                limits.append(pin_limit(reserved + current_reserve, headroom_bytes=headroom_bytes,
                                        nonlocal_reserve_bytes=nonlocal_reserve_bytes,
                                        commit_reserve_bytes=commit_reserve_bytes))
            continue
        groups.extend(entries)
        sizes.extend(current_sizes)
        reserved += current_reserve
    required = pinned + sum(sizes)
    # Charge the container's non-reclaimable working set, not clean file cache:
    # mmap-backed weights are replaced group by group while pinning, and their
    # clean pages can be reclaimed. Leave a separate 2 GiB process allowance.
    from pathlib import Path
    cgroup = Path('/sys/fs/cgroup')
    if (cgroup / 'memory.max').is_file():
        limit = (cgroup / 'memory.max').read_text(encoding='utf-8').strip()
        if limit != 'max':
            stat = {key: int(value) for key, value in (line.split() for line in (cgroup / 'memory.stat').read_text(encoding='utf-8').splitlines())}
            clean_file = max(0, stat.get('file', 0) - sum(stat.get(k, 0) for k in ('shmem', 'file_dirty', 'file_writeback', 'unevictable')))
            available_cgroup = int(limit) - int((cgroup / 'memory.current').read_text(encoding='utf-8')) + clean_file
            if available_cgroup < reserved + 2 * 2**30:
                raise MemoryError('Pinned weights exceed cgroup working-set allowance; select a smaller pinned budget')
    stays = None
    if any(streamed is not None for _, _, (streamed, *_) in groups):
        from .streamed_weights import NextLoad
        stays = NextLoad(sum(sizes), beside=sum(sizes))         # the locked copy, and the files it is read from
    lacks = [shared_reading.lacking(layer) if dtype == torch.int8 else None for dtype, _, (_, _, layer) in groups]
    beside = [shared_reading.lacking(layer) for layer, _, _ in taken]       # read ahead are the base's bytes, for these too
    changes = shared_reading.Ahead(beside + lacks) if sum(own is not None for own in beside + lacks) > 1 else None
    try:
        staging = [shared_reading.Staging(), shared_reading.Staging()]
        _bind_taken(taken, beside, staging)
        if taken and progress is not None:
            progress(pinned, required)
        return _pin_groups(groups, lacks, source, stays, required, progress, pinned, staging)
    finally:
        if changes is not None:
            changes.close()
        shared_reading.written()


def _bind_taken(taken, beside, staging):
    """Layers that were locked while the rest of the model loaded (pin_ahead), with what each has beside a shared base."""
    for turn, ((layer, by_dtype, ready), own) in enumerate(zip(taken, beside)):
        for named in by_dtype.values():
            for name, parameter in named:
                parameter.data = ready[name]
        if own is not None:
            own.settle({name: ready[name].view(-1) for name, _ in by_dtype.get(torch.int8, ())}, staging[turn % 2])
        if (held := getattr(layer, '_freevideo_own', None)) is not None:
            held.locked += sum(value.numel() * value.element_size() for value in ready.values())


def _pin_groups(groups, lacks, source, stays, required, progress, pinned, staging):
    turn = 0
    for index, (dtype, parameters, (streamed, names, layer)) in enumerate(groups):
        own = lacks[index]
        try:
            plane = locked_plane(sum(p.numel() for p in parameters), dtype, 'cuda' if torch.cuda.is_initialized() else 'cpu')
        except (RuntimeError, MemoryError) as error:
            # Pinning is an optimization, so a host allocator that stops short
            # must cost transfers, not the request. Locked host memory has a
            # platform ceiling independent of free RAM: this machine refused
            # every attempt past 12.60 GiB with 25.1, 10.9 and 9.9 GiB free,
            # while the plan asked for 15.05 GiB because the budget scales with
            # available RAM. Whatever is not pinned keeps its mapped storage.
            print(json.dumps({'event': 'host_pinning_truncated', 'pinned_bytes': pinned,
                              'planned_bytes': required, 'groups_pinned': index,
                              'groups_planned': len(groups),
                              'reason': str(error).splitlines()[0][:200]}), flush=True)
            return pinned
        offset, rows = 0, []
        for name, parameter in zip(names, parameters):
            rows.append((None, name, dtype, offset, parameter.numel(), tuple(parameter.shape)))
            offset += parameter.numel()
        began = time.perf_counter()
        read = streamed is not None and source[0].stage_into(streamed, rows, {dtype: plane}, keep=stays.keep)
        if read:
            stays.read(plane.numel() * plane.element_size(), time.perf_counter() - began)
        # What was there goes one matrix after the other: both copies of a whole layer would be 0.4 GB more.
        for parameter, (*_, offset, count, shape) in zip(parameters, rows):
            view = plane[offset:offset + count].view(shape)
            if not read:
                view.copy_(parameter)
            parameter.data = view
        if own is not None:
            own.settle({name: plane[offset:offset + count] for _, name, _, offset, count, _ in rows}, staging[turn])
            turn = 1 - turn
        if (held := getattr(layer, '_freevideo_own', None)) is not None:
            held.locked += plane.numel() * plane.element_size()
        pinned += sum(p.numel() * p.element_size() for p in parameters)
        if progress is not None:
            progress(pinned, required)
    return pinned


# What a transformer block reads only after its attention: with one slot, the next block's attention weights take the
# place of this block's while its feed-forward runs, and its feed-forward weights arrive while its attention does.
SECOND_HALF = ('norm2.', 'ff.')
CHANGE_ROOM = 4 << 20       # the locked memory a half's changes pass through grows by this


@dataclass
class Slot:
    host: dict
    device: dict
    copy_done: object = None
    compute_done: object = None
    staging: object = field(default_factory=shared_reading.Staging)     # what is added to a layer goes to the card through it
    added: list = None          # it, where a reader has put it there with the layer


@dataclass
class _HostRead:
    """One layer being prepared ahead in a staging block."""

    slot: Slot
    future: object
    from_drive: bool  # Not held in RAM as a view when it was queued.
    lane: str = None  # 'drive' or 'ram' once the two are read ahead separately.


# Live RAM that must stay free beside the one prepared block host read-ahead
# holds. It used to borrow the 8 GiB weight-cache allowance, which no 16 GiB
# machine reaches while sampling: a 16 GiB RTX 3060 Laptop reread all 21.6 GB
# of weights every step (about 80 s) with reads and compute never overlapping.
# 3 GiB still kept 32 GiB machines busy with other applications (2-3.5 GiB
# available while sampling) from overlapping. The read-ahead adds one block of
# locked pages, and the reads happen either way. With 41 GiB held by another
# process on a 56 GiB RTX 3090 machine (about 2 GiB available while sampling),
# 1344x768x124 went from 15.5-15.9 to 10.7-10.9 s per first-pass step and
# 29.8-30.0 to 26.0-26.1 per second-pass step at 1 GiB, twice each (327-332 s
# to 283-294 s for the request). The runtime check in _queue_host returns the
# extra block under live pressure; read-ahead then shares the staging buffer.
HOST_PREFETCH_HEADROOM = 1 * 2**30


# A read from the drive that keeps the inference thread waiting this long means
# the drive, not the GPU, sets the pace of those layers. From then on the next
# layer that comes from the drive is read into the extra block as soon as that
# block is free, past the layers RAM already holds, which keep going through the
# staging buffer. Until a read is that slow, read-ahead stays one layer deep on
# alternating blocks, as before.
HOST_FILE_READ_WAIT = 0.2


def _host_prefetch_limit(extra_bytes):
    """Which memory left no room for the extra staging block: 'commit' or 'physical'.

    'commit' only when Windows commit alone was short of what the block needs:
    with physical memory short as well, more virtual memory would not have
    made room.
    """
    from .system import system_memory
    try:
        memory = system_memory()
        physical = memory.get('physical_available_bytes')
        if physical is None:
            physical = memory['available_bytes']
        commit = memory.get('commit_available_bytes')
        needed = HOST_PREFETCH_HEADROOM + extra_bytes
        if commit is not None and commit < needed <= physical:
            return 'commit'
    except Exception:
        # Only a report label: a failed reading must never stop sampling.
        pass
    return 'physical'


def _host_prefetch_fits(extra_bytes):
    """Speculative staging must fit both live physical RAM and Windows commit."""
    from .system import system_memory
    try:
        memory = system_memory()
        available = memory.get('physical_available_bytes')
        if available is None:
            available = memory['available_bytes']
        commit = memory.get('commit_available_bytes')
        if commit is not None:
            available = min(available, commit)
        from .hardware import cgroup_memory
        limited = cgroup_memory().get('reclaimable_available_bytes')      # a container's own limit
        if limited is not None:
            available = min(available, limited)
        return available >= HOST_PREFETCH_HEADROOM + extra_bytes
    except (OSError, ValueError, TypeError, KeyError):
        return False


@dataclass
class _StreamedLayout:
    """Metadata for reusing an unloaded layer, without owning any weight storage."""

    source: object
    index: int
    entries: tuple

    def shapes(self, source, index, weights):
        if self.source() is not source or source is None or self.index != index:
            raise ValueError('Unloaded streamed layers require their original checkpoint source and order')
        if len(weights) != len(self.entries):
            raise ValueError('Unloaded streamed layer tensors changed; reload the model')
        shapes = {}
        for (name, parameter), (reference, saved_name, dtype, count, shape) in zip(weights, self.entries):
            if (reference() is not parameter or name != saved_name or parameter.dtype != dtype
                    or parameter.numel() != 0 or tuple(parameter.shape) != (0,)):
                raise ValueError('Unloaded streamed layer tensors changed; reload the model')
            shapes[name] = count, shape
        return shapes


@torch.no_grad()
def initialize_streamed_layer(layer, source, index):
    """Bind an unmaterialized layer to a checkpoint without reading its weights."""
    tensors = ([(name, value, True) for name, value in layer.named_parameters()]
               + [(name, value, False) for name, value in layer.named_buffers()])
    if source is None or any(not value.is_meta for _, value, _ in tensors):
        raise ValueError('Streamed initialization requires a checkpoint and only meta tensors')
    entries = []
    for name, value, parameter in tensors:
        count, shape, dtype = value.numel(), tuple(value.shape), value.dtype
        empty = torch.empty(0, dtype=dtype, device='cpu')
        if parameter:
            empty = torch.nn.Parameter(empty, requires_grad=False)
        parent, _, leaf = name.rpartition('.')
        owner = layer.get_submodule(parent) if parent else layer
        setattr(owner, leaf, empty)
        entries.append((weakref.ref(empty), name, dtype, count, shape))
    layer._freevideo_streamed_layout = _StreamedLayout(weakref.ref(source), index, tuple(entries))


@torch.no_grad()
def unload_streamed_layer(layer, source, index):
    """Keep a newly loaded layer's layout without retaining its checkpoint bytes.

    Safetensors buffers are tensor views, including with the pread reader.
    Emptying their .data does not clear _base: it would retain the entire CPU
    tensor until sampling constructs an offloader. Detach registered buffers
    first, then record the new identities used to restore the exact layout.
    """
    entries = []
    for name, parameter in cpu_weights(layer):
        if not isinstance(parameter, torch.nn.Parameter) and parameter._base is not None:
            parent, _, leaf = name.rpartition('.')
            owner = layer.get_submodule(parent) if parent else layer
            parameter = parameter.detach()
            setattr(owner, leaf, parameter)
        entries.append((weakref.ref(parameter), name, parameter.dtype,
                        parameter.numel(), tuple(parameter.shape)))
        parameter.data = torch.empty(0, dtype=parameter.dtype)
    shared_reading.as_filed(layer)
    layer._freevideo_streamed_layout = _StreamedLayout(weakref.ref(source), index, tuple(entries))


@torch.no_grad()
def restream_layer(layer, source, index):
    """unload_streamed_layer for a layer that is unloaded already and may have new tensors beside its empty ones: the
    same layer of another source (engine_rebind)."""
    known = {name: (dtype, count, shape) for reference, name, dtype, count, shape in layer._freevideo_streamed_layout.entries
             if reference() is not None}
    entries = []
    for name, value in cpu_weights(layer):
        dtype, count, shape = (value.dtype, value.numel(), tuple(value.shape)) if value.numel() else known[name]
        value.data = torch.empty(0, dtype=dtype)
        entries.append((weakref.ref(value), name, dtype, count, shape))
    layer._freevideo_streamed_layout = _StreamedLayout(weakref.ref(source), index, tuple(entries))


@torch.no_grad()
def prepare_streamed_layer(layer, source, index, *, pin_budget_bytes, headroom_bytes, nonlocal_reserve_bytes=None,
                           commit_reserve_bytes=0, limits=None):
    """Retain one affordable pinned layer or release it before loading the next.

    Return logical pinned bytes and the charged allocator reservation. A partial
    host-allocation failure keeps no half-pinned layer: the streaming offloader
    would discard it anyway, and it must not consume the next layer's budget.
    """
    sizes = {}
    for _, value in cpu_weights(layer):
        sizes[value.dtype] = sizes.get(value.dtype, 0) + value.numel() * value.element_size()
    reserved = _pin_reservation(sizes.values())
    pinned = 0
    if 0 < reserved <= pin_budget_bytes:
        pinned = pin_layer_weights([layer], max_bytes=pin_budget_bytes, headroom_bytes=headroom_bytes,
                                   nonlocal_reserve_bytes=nonlocal_reserve_bytes,
                                   commit_reserve_bytes=commit_reserve_bytes, limits=limits)
        if pinned == sum(sizes.values()) and all(value.is_pinned() for _, value in cpu_weights(layer)):
            return pinned, reserved
    unload_streamed_layer(layer, source, index)
    if pinned:
        from .torch_compat import empty_host_cache
        empty_host_cache(torch)
    return 0, 0


def loading_retains(source, index, *, pin_budget_bytes, limits=None, **pin_options):
    """Whether preparing a streamed layer may keep what loading reads: a pin or a view.

    The checks of prepare_streamed_layer (planned budget, then the live cap of
    pin_layer_weights, with pin_options) and of SafetensorLayers.adopt, made on
    checkpoint header sizes, which equal the bound tensors, before the layer is
    read. pin_layer_weights measures with the layer already read into private
    memory, so the live cap here is charged its size as well.
    """
    sizes = source.layer_bytes(index)
    size = sum(sizes.values())
    reservation = _pin_reservation(sizes.values())
    if 0 < reservation <= pin_budget_bytes:
        if reservation <= live_pin_capacity(**pin_options) - size:
            return True
        if limits == []:
            limits.append(pin_limit(reservation + size, **pin_options))
    from .streamed_weights import host_view_fits
    return source.host_views is not None and host_view_fits(size, source.host_view_reserve)


class LayerOffloader:
    """Keep CPU weights and stream a sequential layer list through one or two slots.

    CUDA events protect both host-buffer reuse and device-buffer overwrite. No
    parameter is changed numerically; hooks rebind its storage only while it runs.
    This requires inference without autograd and one request at a time.

    Streamed layers retain zero-storage placeholders after close. Reuse them with
    the same checkpoint source and layer order; only in-memory sources are restored.
    """

    mapped_reads = None         # reads the blocks that lie in a mapped file, where memory has let them go

    def __init__(self, layers, device='cuda', prefetch=True, manage_hooks=True, weight_source=None,
                 host_prefetch=None, split=False):
        if torch.is_grad_enabled():
            raise RuntimeError('LayerOffloader requires gradients disabled')
        self.layers = list(layers)
        self.device = torch.device(device)
        self.prefetch = prefetch
        self.weight_source = weight_source
        self.cpu = []
        self.layout = []
        sizes = {}
        for index, layer in enumerate(self.layers):
            weights, layout, offsets = {}, [], {}
            parameters = list(cpu_weights(layer))
            saved = getattr(layer, '_freevideo_streamed_layout', None)
            shapes = saved.shapes(weight_source, index, parameters) if saved is not None else {}
            for name, parameter in parameters:
                if weight_source is not None and not isinstance(parameter, torch.nn.Parameter) and parameter._base is not None:
                    parent, _, leaf = name.rpartition('.')
                    owner = layer.get_submodule(parent) if parent else layer
                    parameter = parameter.detach()
                    setattr(owner, leaf, parameter)
                dtype = parameter.dtype
                offset = offsets.get(dtype, 0)
                count, shape = shapes.get(name, (parameter.numel(), parameter.shape))
                weights[name] = parameter.detach()
                layout.append((parameter, name, dtype, offset, count, shape))
                offsets[dtype] = offset + count
            for dtype, count in offsets.items():
                sizes[dtype] = max(sizes.get(dtype, 0), count)
            self.cpu.append(weights)
            self.layout.append(layout)
            del parameters
        # `split`: these are transformer blocks that read nothing of SECOND_HALF until their attention has returned.
        # FREEVIDEO_SPLIT_SLOT=off copies each of them whole, once the one before it has finished.
        self.split = bool(split and os.environ.get('FREEVIDEO_SPLIT_SLOT', '').strip().lower() not in ('off', '0', 'false')
                          and manage_hooks and not prefetch and len(self.layers) > 1
                          and all(hasattr(layer, name) for layer in self.layers for name in ('attn', 'ff')))
        self.ahead = {}
        self.second_half = None
        self.split_layers = 0
        self.change_staging, self.change_done, self.change_staging_refused = [None, None], [None, None], False
        if self.split:
            sizes = self._split_layout()
        self.pinned_layers = [all(value.is_pinned() for value in weights.values()) for weights in self.cpu]
        if weight_source is not None:
            # Keep module objects and their metadata, but no full-checkpoint
            # tensor views. The pre-hook restores exact shapes before a layer
            # executes. Offloaded placeholders own zero bytes between calls.
            for index, (layer, pinned, weights, layout) in enumerate(zip(
                    self.layers, self.pinned_layers, self.cpu, self.layout)):
                if pinned:
                    continue  # Keep a bounded pinned subset; reopen only the rest.
                shared_reading.as_filed(layer)
                layer._freevideo_streamed_layout = _StreamedLayout(weakref.ref(weight_source), index, tuple(
                    (weakref.ref(parameter), name, dtype, count, shape)
                    for parameter, name, dtype, _, count, shape in layout))
                for parameter, name, dtype, *_ in layout:
                    empty = torch.empty(0, dtype=dtype)
                    parameter.data = empty
                    weights[name] = empty
        self.pinned_sources = all(self.pinned_layers)
        if weight_source is None and not self.pinned_sources:
            from . import mapped_reads
            if (way := mapped_reads.wanted()) is not None:
                self.mapped_reads = mapped_reads.MappedReads(self.cpu, self.pinned_layers, around=way == 'direct')
        # Staging buffers are an optimization over pageable copies, so a host
        # allocator that refuses them must cost transfer speed, not the
        # request. Weight pinning had already taken 14.51 GiB of locked memory
        # and left nothing here, failing load with cudaErrorMemoryAllocation.
        self.pinned_staging = True

        def staging(count, dtype):
            if self.pinned_sources:
                return None
            try:
                return locked_plane(count, dtype, self.device)
            except (RuntimeError, MemoryError):
                self.pinned_staging = False
                return torch.empty(count, dtype=dtype)

        self.slots = [Slot(
            host={} if self.pinned_sources else {dtype: staging(count, dtype) for dtype, count in sizes.items()},
            device={dtype: torch.empty(count, dtype=dtype, device=self.device) for dtype, count in sizes.items()},
        ) for _ in range(2 if prefetch else 1)]
        # The planes may be blocks that work queued before still reads or writes: the first copy into them waits for it.
        queued = torch.cuda.current_stream(self.device).record_event()
        for slot in self.slots:
            slot.compute_done = queued
        self.copy_stream = torch.cuda.Stream(device=self.device)
        self.executor = ThreadPoolExecutor(max_workers=1) if prefetch else None
        self.pending = {}
        self.transfers = []
        self.host_buffer_wait_seconds = 0.
        self.prefetch_wait_seconds = 0.
        self.direct_read_layers = 0
        self.direct_read_bytes = 0
        self.source_layers = 0
        self.reader_layers = 0
        # The weight source outlives this pass; report only this pass's view hits.
        self.host_view_hits_start = getattr(weight_source, 'host_view_hits', 0)
        self.host_view_hit_bytes_start = getattr(weight_source, 'host_view_hit_bytes', 0)
        self.direct_reads_start = dict(getattr(weight_source, 'read_stats', None) or {})
        self.hooks = []
        self.expected = 0
        self.closed = False
        self.cached = {}
        self.cache_candidates = set()
        self.cache_given_back = False     # inside the running step (give_back)
        self.cache_budget_bytes = 0
        self.cache_hits = 0
        self.read_ahead_before_cache = None
        self.adopted_layers = []
        self.adopted_bytes = 0
        self.read_ahead = (weight_source.read_ahead(self.layout, self.pinned_layers)
                           if weight_source is not None else None)
        # A second CUDA slot is not affordable on every card. With enough RAM,
        # prepare one future layer on the CPU while the current layer computes;
        # upload it only at the next normal boundary through the SAME GPU slot.
        # Keep the existing full prefetch path when two device slots are funded.
        from .system import windows
        # Blocks that lie in host memory without locked pages take the same way: copied by the inference thread they held the
        # card up for 0.1 s each, 12 to 18 s of a first pass with 14 of them. Not on Windows, which has no such plan.
        from .streamed_weights import _reads_beside_compute
        mapped = weight_source is None and not windows() and host_prefetch is None and _reads_beside_compute()
        requested = (windows() or mapped or getattr(weight_source, 'beside_compute', False) is True if host_prefetch is None
                     else host_prefetch)
        self.host_prefetch = False
        # Memory pressure no longer switches read-ahead off (see the shared
        # reason below); reports keep this field for earlier versions.
        self.host_prefetch_disabled_reason = None
        self.host_prefetch_shared_reason = None
        self.host_prefetch_shared_limit = None
        self.host_slots = []
        self.host_executor = None
        self.host_pending = {}
        self.host_cursor = 0
        self.host_prefetch_reads = 0
        self.host_prefetch_wait_seconds = 0.
        self.host_memory_checked = 0.
        # Reads of drive-backed layers past the next streamed layer: their own
        # thread, and the extra block while it is not being handed back.
        self.host_file_ahead = bool(getattr(weight_source, 'reads_delay_compute', False))
        self.host_file_executor = None
        self.host_file_ahead_reads = 0
        self.host_extra_returning = False
        self.host_counters = threading.Lock()
        if (requested and not prefetch and sum(not p for p in self.pinned_layers) > 1
                and (mapped or getattr(weight_source, 'direct_read', False))
                and getattr(weight_source, 'intermediate_dtype', None) is None
                and self.pinned_staging):
            # Without room for a second block of locked pages, read ahead into
            # the staging buffer every streamed layer already passes through:
            # the next read starts once the current layer's upload completes,
            # while that layer computes. Reading on the inference thread instead
            # waits until it has queued the current layer, and with a full
            # launch queue the GPU then idles through most of the read. With 18
            # of 50 layers reread from the file every step, each read about as
            # long as a layer's compute, 1344x768x362 steps went from 41.1 to
            # 32.0 s at head groups of 2 and from 34.5 to 27.6 s at 4 on an RTX
            # PRO 6000 (latents identical); the second block saves 0.4 s more.
            self.host_slots = [Slot(host=self.slots[0].host, device={})]
            extra = _pin_reservation([plane.numel() * plane.element_size()
                                      for plane in self.slots[0].host.values()])
            if _host_prefetch_fits(extra):
                host = {}
                try:
                    for dtype, count in sizes.items():
                        host[dtype] = locked_plane(count, dtype, self.device)
                except (RuntimeError, MemoryError):
                    host.clear()
                    self.host_prefetch_shared_reason = 'host_allocation_refused'
                    from .torch_compat import empty_host_cache
                    empty_host_cache(torch)
                else:
                    self.host_slots.append(Slot(host=host, device={}))
            else:
                self.host_prefetch_shared_reason = 'host_headroom'
                self.host_prefetch_shared_limit = _host_prefetch_limit(extra)
            self.host_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='freevideo-host-stage')
            self.host_prefetch = True
        elif requested:
            # Asked for (Windows) but not set up: say why, so a report tells a plan without it from a refusal.
            self.host_prefetch_disabled_reason = (
                'device_prefetch' if prefetch  # the second device slot's thread already reads ahead
                else 'pinned_layers' if sum(not p for p in self.pinned_layers) <= 1
                else 'no_direct_read' if not getattr(weight_source, 'direct_read', False)
                else 'converted_weights' if getattr(weight_source, 'intermediate_dtype', None) is not None
                else 'staging_refused')
        for index, layer in enumerate(self.layers if manage_hooks else []):
            if self.split:
                self.hooks.append(layer.attn.register_forward_hook(
                    lambda module, args, result, index=index: self._between_halves(index)))
            self.hooks.append(layer.register_forward_pre_hook(
                lambda module, args, index=index: self._before(index)))
            self.hooks.append(layer.register_forward_hook(
                lambda module, args, result, index=index: self._after(index, result), always_call=True))

    @property
    def at_boundary(self):
        """No layer pass is open, so the next pass can start; False after a failure inside one."""
        return not (self.expected or self.pending or self.host_pending or self.ahead)

    def _split_layout(self):
        """Give each half of a block its own range of the slot, the same one in every layer; the planes' sizes."""
        halves = ({}, {})
        for layout in self.layout:
            counts = ({}, {})
            for _, name, dtype, _, count, _ in layout:
                half = counts[name.startswith(SECOND_HALF)]
                half[dtype] = half.get(dtype, 0) + count
            for most, half in zip(halves, counts):
                for dtype, count in half.items():
                    most[dtype] = max(most.get(dtype, 0), count)
        first, second = halves
        for index, layout in enumerate(self.layout):
            offsets = ({}, dict(first))
            placed = []
            for parameter, name, dtype, _, count, shape in layout:
                half = offsets[name.startswith(SECOND_HALF)]
                offset = half.get(dtype, 0)
                placed.append((parameter, name, dtype, offset, count, shape))
                half[dtype] = offset + count
            self.layout[index] = placed
        return {dtype: first.get(dtype, 0) + second.get(dtype, 0) for dtype in {**first, **second}}

    def _next_in_slot(self, start):
        """The next layer that goes through the slot, if its halves can be sent there one by one; None otherwise.

        Only locked host memory: any other layer needs this thread, or another, to fill a staging block first.
        """
        index = next((i for i in range(start, len(self.layers)) if i not in self.cached), None)
        if index is None or not self.pinned_layers[index] or index in self.cache_candidates:
            return None
        changes = self._held_changes(index)
        return index if changes is not None and self._stage_changes(changes) else None

    def _held_changes(self, index):
        """What is added to this layer on the card, in its order; None while a part of it still has to be read from a file."""
        layer = self.layers[index]
        own, change = shared_reading.lacking(layer), getattr(layer, '_freevideo_change', None)
        if own is not None and not (own.kept and own.ready is not None):
            return None         # _stage reads it, and keeps it where host memory has room
        return [found for found in (own and own.ready, change) if found is not None]

    def _stage_changes(self, changes):
        """Room in locked memory for both halves of these changes; False where the system refuses it.

        They lie in ordinary memory, and the driver copies from there only while the calling thread waits for the copies
        queued before: it would stand still until the block has been computed, and no other block would be queued.
        """
        wanted = {}
        for second in (False, True):
            room = sum(change.half(SECOND_HALF, second).room() for change in changes)
            if room > (0 if self.change_staging[second] is None else self.change_staging[second].numel()):
                wanted[second] = -(-room // CHANGE_ROOM) * CHANGE_ROOM
        if wanted and self.change_staging_refused:
            return False
        # Every block that is too small goes first: the allocator would hand it out again for the larger one (residual.py).
        let_go = False
        for second in wanted:
            self._change_copied(second)
            let_go = let_go or self.change_staging[second] is not None
            self.change_staging[second] = None
        try:
            for second, size in wanted.items():
                if _locked_block_may_be_small(size, torch.device(self.device), let_go=let_go):
                    raise RuntimeError('The allocator kept a smaller block')
                let_go = False
                self.change_staging[second] = locked_empty(size, torch.uint8)
        except (RuntimeError, MemoryError):
            self.change_staging_refused = True
            return False
        return True

    def _change_copied(self, second):
        """Wait until the card has read what this half's staging block holds."""
        if self.change_done[second] is not None:
            self.change_done[second].synchronize()
            self.change_done[second] = None

    def _send_half(self, index, second, free):
        """Queue one half of a layer behind `free`, the last read of that range; its copy's event."""
        slot, size, started, staged = self.slots[0], 0, time.monotonic(), []
        flat = {name: slot.device[dtype][offset:offset + count] for _, name, dtype, offset, count, _ in self.layout[index]
                if name.startswith(SECOND_HALF) == second}
        changes = [change.half(SECOND_HALF, second) for change in self._held_changes(index)]
        if any(change.room() for change in changes):
            self._change_copied(second)
            at = 0
            for change in changes:
                change.check(flat)
                staged.append(change.staged(self.change_staging[second][at:]))
                at += change.room()
        host_seconds = time.monotonic() - started
        with torch.cuda.device(self.device):
            begin, end = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
            with torch.cuda.stream(self.copy_stream):
                if free is not None:
                    self.copy_stream.wait_event(free)
                begin.record()
                for name, target in flat.items():
                    target.copy_(self.cpu[index][name].reshape(-1), non_blocking=True)
                    size += target.nbytes
                for change in staged:
                    change.put(flat)
                end.record()
        slot.copy_done = end
        if staged:
            self.change_done[second] = end
        self.transfers.append((index, host_seconds, begin, end, size))
        return end

    def _between_halves(self, index):
        """A layer's attention is queued: its second half must have arrived, and the first half's range is free."""
        stream = torch.cuda.current_stream(self.device)
        if self.second_half is not None:
            stream.wait_event(self.second_half)
            self.second_half = None
        if index in self.cached:
            return
        following = self._next_in_slot(index + 1)
        if following is not None:
            self.ahead[following] = [self._send_half(following, False, stream.record_event()), None]

    def _send_rest(self, index):
        """The slot's last reader is queued: send what the next layer in the slot still lacks."""
        following = self._next_in_slot(index + 1)
        if following is None:
            return
        free = self.slots[0].compute_done
        halves = self.ahead.setdefault(following, [None, None])
        for second in (False, True):
            if halves[second] is None:
                halves[second] = self._send_half(following, second, free)

    def end_pass_early(self):
        """Finish a successful partial traversal after its last forward hook.

        Indices belong to this offloaded subset, not the transformer's blocks.
        Block zero may be resident, so an already idle traversal is valid too.
        Keep admitted weight caches and live reader pools for the next step.
        """
        if self.closed:
            raise RuntimeError('Cannot finish a closed offloader')
        # _stage may still be submitting copies or filling an admitted cache.
        # Join producers before waiting on the final events they recorded.
        for future in self.pending.values():
            future.result()
        for read in self.host_pending.values():
            if not read.future.cancel():
                read.future.result()
        # A skipped prefetch has copy_done but no new compute_done. Likewise,
        # the first block's compute may still read its slot after Python returns.
        # Never reset/reuse either plane until both operations have completed.
        for slot in [*self.slots, *self.cached.values(), *self.host_slots]:
            for event in (slot.copy_done, slot.compute_done):
                if event is not None:
                    event.synchronize()
        if self.read_ahead is not None:
            self.read_ahead.end_pass_early()
        self.pending.clear()
        self.host_pending.clear()
        self.ahead.clear()
        self.second_half = None
        self.host_cursor = 0
        self.expected = 0

    def cache_between_steps(self, max_bytes, *, max_layers=None, allow_growth=True):
        """Retain affordable device planes until this sampling pass closes.

        Admit only at a completed step boundary, after measuring real workspace.
        Prefer disk-backed layers: caching them also removes repeated host reads.
        Loading remains incremental through the existing staging buffers.
        With no later reuse, retain only already-filled caches: filling a new
        plane on the final forward just spends memory before discarding it.
        """
        if self.expected or self.pending or self.host_pending or self.ahead or self.closed:
            raise RuntimeError('Pass cache admission requires an idle step boundary')
        self.cache_budget_bytes = max(0, int(max_bytes))
        # Disk reads cost most, then copies from RAM-resident views, then pinned H2D.
        views = getattr(self.weight_source, 'host_views', None) or {}
        order = sorted(range(len(self.layers)) if allow_growth else self.cached, key=lambda i: (self.pinned_layers[i], i in views, i))
        candidates = set(staying(((index, sum(count * parameter.element_size() for parameter, _, _, _, count, _ in self.layout[index]))
                                  for index in order), self.cache_budget_bytes, max_layers))
        for index in set(self.cached) - candidates:
            slot = self.cached.pop(index)
            for event in (slot.compute_done, slot.copy_done):
                if event is not None:
                    event.synchronize()
            slot.device.clear()
        changed = candidates != self.cache_candidates or self.cache_given_back
        self.cache_candidates, self.cache_given_back = candidates, False
        if changed and self.read_ahead is not None:
            self.read_ahead.close()
            self.read_ahead_before_cache = self.read_ahead.stats()
            self.read_ahead = self.weight_source.read_ahead(self.layout,
                [pinned or index in self.cache_candidates for index, pinned in enumerate(self.pinned_layers)])

    def give_back(self, size):
        """Inside a step: take cached layers off the card until `size` bytes are free, those first whose next turn is farthest. The
        bytes given back; 0 where no layer is cached, None where none can go just now.

        The values stay the same: such a layer comes from host memory or its file again, as it did before it was cached. The running layer
        and the one after it stay, whose copies may be under way. Reads planned ahead were planned without the cached layers, so with
        them only layers go that have had their turn in this step; the next step's are planned anew.
        """
        if not self.cached:
            return 0
        busy = {self.expected, self.expected + 1, *self.pending, *self.ahead}
        free = [index for index in list(self.cached) if index not in busy and (self.read_ahead is None or index < self.expected)]
        freed = 0
        for index in leaving(free, self.expected, len(self.layers)):
            if freed >= size:
                break
            slot = self.cached.pop(index)
            self.cache_candidates.discard(index)
            self.cache_given_back = True
            for event in (slot.compute_done, slot.copy_done):
                if event is not None:
                    event.synchronize()
            freed += sum(each.numel() * each.element_size() for each in slot.device.values())
            slot.device.clear()
        return freed or None

    def layer_planes(self, index):
        """Pinned host planes, one per dtype, that hold layer `index` packed as its layout packs it (see adopt_pinned)."""
        counts = {}
        for _, _, dtype, offset, count, _ in self.layout[index]:
            counts[dtype] = max(counts.get(dtype, 0), offset + count)
        return {dtype: locked_empty(count, dtype) for dtype, count in counts.items()}

    def adopt_pinned(self, index, planes):
        """Make streamed layer `index` a pinned layer at an idle step boundary; False if there is nothing to adopt.

        Progressive residency: host memory that becomes free while sampling streams turns, a layer at a time, into
        what pin_layer_weights gives at load. The layer is read once into `planes` (from layer_planes) and every later
        step copies it from there instead of the drive, so the values each step computes with are the same bytes. The
        parameters keep the planes after close, as pinned layers do, so the next pass and the next request start
        with the layer pinned. A layer already pinned, held as a RAM view or without a file source is left as it is.
        """
        if self.expected or self.pending or self.host_pending or self.ahead or self.closed:
            raise RuntimeError('Adopting a layer requires an idle step boundary')
        if (self.pinned_layers[index] or self.weight_source is None
                or index in (getattr(self.weight_source, 'host_views', None) or {})):
            return False
        layout = self.layout[index]
        for _, name, dtype, offset, count, _ in layout:
            plane = planes.get(dtype)
            if (plane is None or plane.dtype != dtype or plane.device.type != 'cpu' or not plane.is_contiguous()
                    or plane.numel() < offset + count):
                raise ValueError('Host planes do not hold layer %d' % index)
        if not self.weight_source.stage_into(index, layout, planes):
            # One more read through the tensor reader, counted as _stage counts it (drive_reads).
            self.reader_layers += 1
            with self.weight_source.layer(index, layout) as weights:
                for _, name, dtype, offset, count, _ in layout:
                    planes[dtype][offset:offset + count].copy_(weights[name].reshape(-1))
        if (own := shared_reading.lacking(self.layers[index])) is not None:
            own.settle({name: planes[dtype][offset:offset + count] for _, name, dtype, offset, count, _ in layout if dtype == torch.int8})
            shared_reading.written()
            own.locked = sum(count * planes[dtype].element_size() for _, _, dtype, _, count, _ in layout)
        for _, name, dtype, offset, count, shape in layout:
            self.cpu[index][name] = planes[dtype][offset:offset + count].view(shape)
        self.pinned_layers[index] = True
        self.pinned_sources = all(self.pinned_layers)
        # The parameters now hold the planes, so the next offloader on this model takes the layer as pinned; the
        # streamed layout would reject their non-empty storage as changed tensors.
        if hasattr(self.layers[index], '_freevideo_streamed_layout'):
            del self.layers[index]._freevideo_streamed_layout
        self.adopted_layers.append(index)
        self.adopted_bytes += sum(count * planes[dtype].element_size() for _, _, dtype, _, count, _ in layout)
        self._forget_cached(index)
        if self.read_ahead is not None:
            # The drive no longer reads this layer: plan the remaining reads without it.
            self.read_ahead.close()
            self.read_ahead = self.weight_source.read_ahead(self.layout,
                [pinned or i in self.cache_candidates for i, pinned in enumerate(self.pinned_layers)])
        return True

    def _read_mapped(self, index, slot):
        """Names of the weights read from their file into this staging block, because memory no longer had them."""
        return () if self.mapped_reads is None else self.mapped_reads.into(index, self.layout[index], slot.host)

    def _forget_cached(self, index):
        source = self.mapped_reads if self.weight_source is None else self.weight_source
        forget = getattr(source, '_forget_cached', None)
        if forget is not None:
            forget(index)

    def release_pinned(self, index):
        """Give layer `index`'s locked host planes back at an idle step boundary; the bytes given back.

        The reverse of adopt_pinned: later steps take the layer from its device copy when one is cached, else from its
        file through the staging buffers, as a layer that was never locked, so every step computes with the same
        bytes. The caller returns torch's host cache. A layer not locked, or without a file source, is left as it is.
        """
        if self.expected or self.pending or self.host_pending or self.ahead or self.closed:
            raise RuntimeError('Releasing a layer requires an idle step boundary')
        if not self.pinned_layers[index] or self.weight_source is None:
            return 0
        self.copy_stream.synchronize()  # a copy out of the planes may still run
        if self.pinned_sources:
            # Every layer was locked, so nothing was staged so far.
            sizes = {}
            for layout in self.layout:
                counts = {}
                for _, _, dtype, _, count, _ in layout:
                    counts[dtype] = counts.get(dtype, 0) + count
                for dtype, count in counts.items():
                    sizes[dtype] = max(sizes.get(dtype, 0), count)
            for slot in self.slots:
                for dtype, count in sizes.items():
                    try:
                        slot.host[dtype] = locked_plane(count, dtype, self.device)
                    except (RuntimeError, MemoryError):
                        self.pinned_staging = False
                        slot.host[dtype] = torch.empty(count, dtype=dtype)
        layer, weights, layout = self.layers[index], self.cpu[index], self.layout[index]
        layer._freevideo_streamed_layout = _StreamedLayout(weakref.ref(self.weight_source), index, tuple(
            (weakref.ref(parameter), name, dtype, count, shape) for parameter, name, dtype, _, count, shape in layout))
        freed = 0
        for parameter, name, dtype, _, count, _ in layout:
            freed += count * parameter.element_size()
            parameter.data = weights[name] = torch.empty(0, dtype=dtype)
        shared_reading.as_filed(layer)
        self.pinned_layers[index] = self.pinned_sources = False
        if index in self.adopted_layers:
            self.adopted_layers.remove(index)
            self.adopted_bytes -= freed
        if self.read_ahead is not None:
            self.read_ahead.close()
            self.read_ahead = self.weight_source.read_ahead(self.layout,
                [pinned or i in self.cache_candidates for i, pinned in enumerate(self.pinned_layers)])
        return freed

    def cached_bytes(self):
        return sum(t.numel() * t.element_size() for slot in self.cached.values() for t in slot.device.values())

    @contextmanager
    def layer(self, index):
        """Keep one layer resident while a caller evaluates several independent tiles."""
        if self.hooks:
            raise RuntimeError('Explicit layer contexts require manage_hooks=False')
        self._before(index)
        try:
            yield self.layers[index]
        finally:
            self._after(index)

    def _added(self, index):
        """What the card adds to this layer when it arrives: what only this model has beside a base (shared_reading), which its
        files lack and locked copies have, then an acceleration LoRA (weight_delta), which both lack."""
        own, change = shared_reading.lacking(self.layers[index]), getattr(self.layers[index], '_freevideo_change', None)
        added = [found for found in (own and own.change(keep=True), change) if found is not None]
        planes = self.slots[0].device
        for found in added:
            found.check({name: planes[dtype][offset:offset + count] for _, name, dtype, offset, count, _ in self.layout[index]})
        return added

    def _fill_host(self, index, slot):
        added = self._added(index)      # read here, beside the compute
        # CPU writes must wait for the previous H2D read of this host plane.
        # They need not wait for GPU computation using the separate device plane.
        with torch.cuda.device(self.device):
            waited = 0.
            if slot.copy_done is not None:
                tick = time.monotonic()
                slot.copy_done.synchronize()
                waited = time.monotonic() - tick
            started = time.monotonic()
            slot.added = slot.staging.take(added)
            if self.read_ahead is not None:
                self.read_ahead.before(index)
            source = self.weight_source
            direct = source is not None and source.stage_into(index, self.layout[index], slot.host)
            counts = {}
            if not direct:
                self.reader_layers += int(source is not None)
                read_names = self._read_mapped(index, slot) if source is None else ()
                with source.layer(index, self.layout[index]) if source is not None else nullcontext(self.cpu[index]) as weights:
                    for _, name, dtype, offset, count, _ in self.layout[index]:
                        if name not in read_names:
                            slot.host[dtype][offset:offset + count].copy_(weights[name].reshape(-1))
            read = 0
            for _, _, dtype, offset, count, _ in self.layout[index]:
                counts[dtype] = max(counts.get(dtype, 0), offset + count)
                if direct:
                    read += count * slot.host[dtype].element_size()
            # The two read-ahead threads and the inference thread all fill.
            with self.host_counters:
                self.host_buffer_wait_seconds += waited
                self.direct_read_bytes += read
                self.direct_read_layers += int(bool(direct))
            if self.read_ahead is not None:
                self.read_ahead.consumed(index)
            return slot, counts, time.monotonic() - started

    def _stop_host_prefetch(self):
        for read in self.host_pending.values():
            read.future.cancel()
        for executor in (self.host_executor, self.host_file_executor):
            if executor is not None:
                executor.shutdown(wait=True, cancel_futures=True)
        self.host_executor = self.host_file_executor = None
        for slot in self.host_slots:
            if slot.copy_done is not None:
                slot.copy_done.synchronize()
        self.host_pending.clear()
        self.host_slots.clear()
        self.host_prefetch = False

    def _free_host_slot(self):
        """A staging block no queued read is filling, in the order blocks alternate."""
        for _ in self.host_slots:
            slot = self.host_slots[self.host_cursor % len(self.host_slots)]
            self.host_cursor += 1
            if all(slot is not read.slot for read in self.host_pending.values()):
                return slot
        raise RuntimeError('Every staging block is held by a queued read')

    def _host_views(self):
        return getattr(self.weight_source, 'host_views', None) or {}

    def _submit_host(self, index, slot, lane=None):
        executor = self.host_executor
        if lane == 'drive':
            if self.host_file_executor is None:
                self.host_file_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='freevideo-host-read')
            executor = self.host_file_executor
        self.host_pending[index] = _HostRead(slot, executor.submit(self._fill_host, index, slot),
                                             self.weight_source is not None and index not in self._host_views(), lane)
        self.host_prefetch_reads += 1

    def _queue_host(self, start):
        if not self.host_prefetch:
            return
        now = time.monotonic()
        if len(self.host_slots) > 1 and now - self.host_memory_checked >= 1.:
            self.host_memory_checked = now
            if not _host_prefetch_fits(0):
                # Return only the extra block of locked pages. Reading ahead
                # through the shared staging buffer holds no more memory than
                # reading on demand does.
                self.host_prefetch_shared_reason = 'live_host_pressure'
                self.host_prefetch_shared_limit = _host_prefetch_limit(0)
                self.host_extra_returning = True
        if self.host_extra_returning and all(read.slot is not self.host_slots[-1] for read in self.host_pending.values()):
            # A read already queued into the block is used first.
            self.host_extra_returning = False
            extra = self.host_slots.pop()
            if extra.copy_done is not None:
                extra.copy_done.synchronize()
            del extra
            self.host_cursor = 0
            from .torch_compat import empty_host_cache
            empty_host_cache(torch)
        ahead = [index for index in range(start, len(self.layers))
                 if not self.pinned_layers[index] and index not in self.cached]
        if not ahead:
            return
        if not (self.host_file_ahead and len(self.host_slots) > 1 and not self.host_extra_returning
                and self.read_ahead is None):
            if not self.host_pending:
                self._submit_host(ahead[0], self._free_host_slot())
            return
        # Layers RAM holds are copied in a fraction of a layer's compute, so
        # the staging buffer alone keeps them one layer ahead. The extra block
        # goes to the drive: the next layer that has to be read from it starts
        # as soon as the block's last upload is done, however many RAM-backed
        # layers run in between, and on a thread of its own so that those
        # layers do not queue behind the read. One drive read runs at a time.
        # With 10 of 50 layers read from the drive every step, spread through
        # the model by loading, and each read taking 3.3 times a second-pass
        # layer's compute, 1344x768x243 went from 26.4-27.6 to 18.2-20.1 s per
        # second-pass step (18.2 s without the reads) and from 16.4 to 12.5 s
        # per first-pass step, where the ten reads alone take 12 s, on an RTX
        # PRO 6000 with identical output. One layer ahead, each of those reads
        # overlapped a single layer's compute and the GPU waited for the rest.
        views = self._host_views()
        shared, extra = self.host_slots[0], self.host_slots[-1]
        near = ahead[0]
        target = next((index for index in ahead if index not in views), None)
        if (target is not None and target not in self.host_pending
                and not any(read.lane == 'drive' for read in self.host_pending.values())):
            if target == near and not self.host_pending:
                self._submit_host(target, self._free_host_slot(), 'drive')
            elif all(read.slot is not extra for read in self.host_pending.values()):
                self._submit_host(target, extra, 'drive')
                self.host_file_ahead_reads += int(target != near)
        if (near in views and near not in self.host_pending
                and all(read.slot is not shared and read.lane == 'drive' for read in self.host_pending.values())):
            self._submit_host(near, shared, 'ram')

    def _stage(self, index):
        slot = self.slots[index % len(self.slots)]
        with torch.cuda.device(self.device):
            if index in self.cached:
                if self.read_ahead is not None:
                    self.read_ahead.consumed(index)
                self.cache_hits += 1
                cached = self.cached[index]
                return cached, cached.copy_done
            # A previous H2D transfer must finish before the CPU writes this slot.
            pinned = self.pinned_layers[index]
            if not pinned and self.weight_source is not None:
                self.source_layers += 1
            host_slot = slot
            staged = self.host_prefetch and not pinned
            if slot.copy_done is not None and not pinned and not staged:
                wait_started = time.monotonic()
                slot.copy_done.synchronize()
                self.host_buffer_wait_seconds += time.monotonic() - wait_started
            started = time.monotonic()
            if self.read_ahead is not None and not staged:
                self.read_ahead.before(index)
            counts = {}
            direct = (not staged and self.weight_source is not None and not pinned
                      and self.weight_source.stage_into(index, self.layout[index], slot.host))
            if staged:
                if index in self.host_pending:
                    read = self.host_pending.pop(index)
                    tick = time.monotonic()
                    host_slot, counts, host_seconds = read.future.result()
                    waited = time.monotonic() - tick
                    self.host_prefetch_wait_seconds += waited
                    if read.from_drive and waited > HOST_FILE_READ_WAIT and not self.host_file_ahead:
                        self.host_file_ahead = True
                        if hasattr(self.weight_source, 'reads_delay_compute'):
                            # The next pass of this request starts with it on.
                            self.weight_source.reads_delay_compute = True
                else:
                    host_slot, counts, host_seconds = self._fill_host(index, self._free_host_slot())
            elif direct:
                self.direct_read_layers += 1
                for _, _, dtype, offset, count, _ in self.layout[index]:
                    counts[dtype] = max(counts.get(dtype, 0), offset + count)
                    self.direct_read_bytes += count * slot.host[dtype].element_size()
            else:
                if self.weight_source is not None and not pinned:
                    self.reader_layers += 1
                source = (self.weight_source.layer(index, self.layout[index]) if self.weight_source is not None and not pinned
                          else nullcontext(self.cpu[index]))
                read_names = self._read_mapped(index, slot) if self.weight_source is None and not pinned else ()
                with source as weights:
                    for _, name, dtype, offset, count, _ in self.layout[index]:
                        if not pinned and name not in read_names:
                            slot.host[dtype][offset:offset + count].copy_(weights[name].reshape(-1))
                        counts[dtype] = max(counts.get(dtype, 0), offset + count)
            if self.read_ahead is not None and not staged:
                self.read_ahead.consumed(index)
            passing = host_slot if staged else slot
            if not staged:
                slot.added = slot.staging.take(self._added(index))
                host_seconds = time.monotonic() - started
            begin, end = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
            with torch.cuda.stream(self.copy_stream):
                destination = slot
                if index in self.cache_candidates:
                    # Allocate on the copying stream so reused allocator blocks
                    # cannot race outstanding work from another CUDA stream.
                    planes = {}
                    try:
                        for dtype, count in counts.items():
                            planes[dtype] = torch.empty(count, dtype=dtype, device=self.device)
                    except torch.cuda.OutOfMemoryError:
                        planes.clear()
                        self.cache_candidates.discard(index)
                    else:
                        destination = Slot(host={}, device=planes)
                        self.cached[index] = destination
                        # Not read again in this pass: its place in the file cache goes to a layer that is.
                        self._forget_cached(index)
                # Forward kernels may still be reading the device slot from two
                # layers ago even though Python already left that forward call.
                if destination.compute_done is not None:
                    self.copy_stream.wait_event(destination.compute_done)
                begin.record()
                if pinned:
                    for _, name, dtype, offset, count, _ in self.layout[index]:
                        destination.device[dtype][offset:offset + count].copy_(self.cpu[index][name].reshape(-1), non_blocking=True)
                else:
                    for dtype, count in counts.items():
                        destination.device[dtype][:count].copy_(host_slot.host[dtype][:count], non_blocking=True)
                for change in passing.added:
                    change.put({name: destination.device[dtype][offset:offset + count]
                                for _, name, dtype, offset, count, _ in self.layout[index]})
                end.record()
            if passing.added:
                passing.staging.queued(end)
            passing.added = None
            slot.copy_done = end
            host_slot.copy_done = end
            destination.copy_done = end
            self.transfers.append((index, host_seconds, begin, end,
                                   sum(count * slot.device[dtype].element_size() for dtype, count in counts.items())))
            return destination, end

    def _before(self, index):
        if index != self.expected:
            raise RuntimeError(f'Expected layer {self.expected}, got {index}; concurrent/reordered execution is unsupported')
        if index in self.ahead:
            done, self.second_half = self.ahead.pop(index)
            if self.second_half is None:
                raise RuntimeError(f'Only the first half of layer {index} was sent')
            slot = self.slots[0]
            self.split_layers += 1
            if self.read_ahead is not None:
                self.read_ahead.consumed(index)     # the last layer's turn is what starts the reads of the next step
        elif index in self.pending:
            wait_started = time.monotonic()
            slot, done = self.pending.pop(index).result()
            self.prefetch_wait_seconds += time.monotonic() - wait_started
        else:
            slot, done = self._stage(index)
        torch.cuda.current_stream(self.device).wait_event(done)
        for parameter, _, dtype, offset, count, shape in self.layout[index]:
            parameter.data = slot.device[dtype][offset:offset + count].view(shape)
        if self.prefetch and index + 1 < len(self.layers):
            self.pending[index + 1] = self.executor.submit(self._stage, index + 1)
        self._queue_host(index + 1)

    def _after(self, index, result=True):
        slot = self.cached.get(index, self.slots[index % len(self.slots)])
        done = torch.cuda.Event()
        done.record(torch.cuda.current_stream(self.device))
        slot.compute_done = done
        for parameter, name, *_ in self.layout[index]:
            parameter.data = self.cpu[index][name]
        self.expected = (index + 1) % len(self.layers)
        if self.split:
            waiting, self.second_half = self.second_half, None
            if waiting is not None and result is not None:   # None: the block itself failed, which is the error to report
                raise RuntimeError(f'Layer {index} ran without its attention; its second half was never waited for')
            self._send_rest(index)

    def drive_reads(self):
        """Layers this pass has read from the weight files so far; None if unknown.

        Pinned groups, cached device copies and adopted views are in memory.
        A direct-read source counts each layer it reads from its files; a
        layer staged through its tensor reader is one more. A source that
        keeps no such count has every staged layer taken as a read. Pageable
        tensors without a source may be mapped file pages, which the system
        reads again unseen.
        """
        if self.weight_source is None:
            return 0 if self.pinned_sources else None
        counted = getattr(self.weight_source, 'read_stats', None)
        if counted is None:
            return self.source_layers
        return self.reader_layers + sum(counted[name] - self.direct_reads_start.get(name, 0)
                                        for name in ('kept_layers', 'passed_layers'))

    def drive_layers(self):
        """Offloaded layers neither pinned nor held as a RAM view; None if unknown.

        Each use of such a layer reads its file unless a device copy is
        cached, and a cached copy can be released between steps.
        """
        if self.weight_source is None:
            return 0 if self.pinned_sources else None
        views = getattr(self.weight_source, 'host_views', None) or {}
        return sum(not pinned and index not in views for index, pinned in enumerate(self.pinned_layers))

    def stats(self):
        self.copy_stream.synchronize()
        owned = [own for layer in self.layers if (own := shared_reading.lacking(layer)) is not None]
        return {'prefetch': self.prefetch, 'slots': len(self.slots), 'split_slot_layers': self.split_layers,
                'change_staging_bytes': sum(block.numel() for block in (*self.change_staging, *(slot.staging.block for slot in
                                            (*self.slots, *self.host_slots))) if block is not None),
                'streamed_checkpoint_layers': self.weight_source is not None,
                'streamed_layer_count': sum(not pinned for pinned in self.pinned_layers) if self.weight_source is not None else 0,
                'pinned_model_sources': self.pinned_sources,
                'pinned_layer_count': sum(self.pinned_layers),
                'pinned_layer_indices': [index for index, pinned in enumerate(self.pinned_layers) if pinned],
                'adopted_layer_indices': list(getattr(self, 'adopted_layers', ())),
                'adopted_bytes': getattr(self, 'adopted_bytes', 0),
                'cuda_buffer_bytes': sum(t.numel() * t.element_size() for s in self.slots for t in s.device.values()),
                'pass_cache_budget_bytes': self.cache_budget_bytes,
                'pass_cache_bytes': sum(t.numel() * t.element_size() for s in self.cached.values() for t in s.device.values()),
                'pass_cache_layer_count': len(self.cached),
                'pass_cache_layer_indices': sorted(self.cached), 'pass_cache_hits': self.cache_hits,
                'pinned_buffer_bytes': sum(t.numel() * t.element_size()
                    for s in [*self.slots, *self.host_slots[1:]] for t in s.host.values() if t.is_pinned()),
                'pageable_buffer_bytes': sum(t.numel() * t.element_size() for s in self.slots for t in s.host.values() if not t.is_pinned()),
                'transfers': len(self.transfers),
                'h2d_bytes': sum(row[4] for row in self.transfers),
                'host_stage_seconds': sum(row[1] for row in self.transfers),
                # Layers in a mapped file that were read from it as whole ranges.
                **(self.mapped_reads.stats() if self.mapped_reads is not None else {}),
                'host_buffer_wait_seconds': self.host_buffer_wait_seconds,
                'prefetch_wait_seconds': self.prefetch_wait_seconds,
                'h2d_seconds': sum(row[2].elapsed_time(row[3]) for row in self.transfers) / 1000,
                'direct_read_layers': self.direct_read_layers,
                'direct_read_bytes': self.direct_read_bytes,
                'host_view_layers': len(getattr(self.weight_source, 'host_views', None) or {}),
                'host_view_bytes': getattr(self.weight_source, 'host_view_bytes', 0),
                'host_view_hits': getattr(self.weight_source, 'host_view_hits', 0) - self.host_view_hits_start,
                'host_view_hit_bytes': getattr(self.weight_source, 'host_view_hit_bytes', 0) - self.host_view_hit_bytes_start,
                'host_view_released': getattr(self.weight_source, 'host_view_released', 0),
                # Converted layers kept in RAM for the clips still to come.
                'converted_layer_count': len(getattr(self.weight_source, 'converted', None) or {}),
                'converted_bytes': getattr(self.weight_source, 'converted_bytes', 0),
                'converted_hits': getattr(self.weight_source, 'converted_hits', 0),
                'converted_refused': getattr(self.weight_source, 'converted_refused', 0),
                # Direct reads kept in the file cache between steps and those passing through.
                'cache_kept_layer_count': len(getattr(self.weight_source, 'cache_kept', None) or {}),
                'cache_kept_bytes': getattr(self.weight_source, 'cache_kept_bytes', 0),
                **({'read_choice': choice.report()} if (choice := getattr(self.weight_source, 'read_choice', None)) is not None else {}),
                **{'direct_' + name: value - self.direct_reads_start.get(name, 0)
                   for name, value in (getattr(self.weight_source, 'read_stats', None) or {}).items()},
                # What a shared base lacks: layers that hold it in host memory between steps, and layers that need it.
                **({'shared_base_kept_layers': sum(own.kept for own in owned), 'shared_base_layers': len(owned)} if owned else {}),
                'host_prefetch': self.host_prefetch,
                'host_prefetch_reads': self.host_prefetch_reads,
                'host_prefetch_wait_seconds': self.host_prefetch_wait_seconds,
                'host_prefetch_buffer_bytes': sum(t.numel() * t.element_size()
                    for slot in self.host_slots[1:] for t in slot.host.values()),
                # Drive-backed layers read ahead past RAM-backed ones.
                'host_prefetch_file_ahead': self.host_file_ahead,
                'host_prefetch_file_ahead_reads': self.host_file_ahead_reads,
                'host_prefetch_disabled_reason': self.host_prefetch_disabled_reason,
                'host_prefetch_shared_reason': self.host_prefetch_shared_reason,
                'host_prefetch_shared_limit': self.host_prefetch_shared_limit,
                'disk_read_ahead': self.read_ahead.stats() if self.read_ahead is not None else {'enabled': False},
                'disk_read_ahead_before_cache': self.read_ahead_before_cache,
                'timing_note': 'Host staging, buffer waits and H2D may overlap compute. Prefetch wait can include '
                               'buffer waiting and host staging; do not add these counters to wall time.'}

    def close(self):
        if self.closed:
            return
        if self.executor is not None:
            self.executor.shutdown(wait=True)
        self._stop_host_prefetch()
        if self.read_ahead is not None:
            self.read_ahead.close()
        self.copy_stream.synchronize()
        for slot in [*self.slots, *self.cached.values()]:
            if slot.compute_done is not None:
                slot.compute_done.synchronize()
        for handle in self.hooks:
            handle.remove()
        for index, entries in enumerate(self.layout):
            # Streamed CPU entries are zero-storage placeholders. Reopening all
            # checkpoint mappings here defeats streaming and can exhaust Windows
            # commit after the final step, before the caller can save its latents.
            # Retained layout metadata reconstructs the next request's slots.
            for parameter, name, *_ in entries:
                parameter.data = self.cpu[index][name]
        self.pending.clear()
        self.ahead.clear()
        self.cached.clear()
        self.cache_candidates.clear()
        self.slots.clear()
        self.change_staging = [None, None]
        release = getattr(self.weight_source, 'release_converted', None)
        if release is not None:
            release()
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
