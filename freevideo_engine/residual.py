"""Single-buffer host residuals for the small-VRAM block path.

The container transfers ownership: passing a GPU Tensor directly to Module
would leave it alive in Module's argument tuple throughout both sublayers.
Copies retain dtype and shape; normalization and residual kernels are unchanged.
"""
import ctypes
import math
import sys
import threading
import time
import torch

from . import dit_joined

# Rows handled per step of the tiled sublayer boundaries below. A bounded
# block holds the residual stream on the card only between the host copies, so
# a whole-stream normalization output or restored copy next to the stream
# itself doubles the largest activation. Tiles keep one stream-sized buffer.
ROW_TILE = 8192

# The host allocator files a freed locked block under the power of two above its size and hands any block of that
# bucket to the next request in it without comparing sizes (CachingHostAllocator get_free_block, torch 2.13): above
# the rounding threshold a smaller block comes back for a larger request, and copies into its end are refused with
# "invalid argument" or land outside it. The residual's size changes only between passes, so the first buffer of a
# new size is allocated after the device has finished with the old one and the allocator's cache has been emptied.
# Same size: nothing is touched. Smaller blocks are rounded up to their bucket and cannot come back too small.
# That holds for one thread that asks for one after the other. Another thread may give a smaller block back between the two,
# so how long a block really is gets asked of the driver too (locked_empty).
LOCKED_RENEW_BYTES = 1 << 20
_last_locked_bytes = 0
_last_locked_lock = threading.Lock()


def _locked_block_may_be_small(nbytes, device, let_go=False):
    """True when a locked buffer of `nbytes` must be left pageable: the allocator's cache could not be emptied for it.

    Called before every locked residual allocation. A size other than the one the cache was last emptied for waits for
    the device, which may still be copying into an old buffer, and empties the allocator's cache; the allocation then
    gets a block of its own. The size is remembered only when the cache was emptied, so without the hook every
    allocation of that size stays pageable. The same size again, or one up to LOCKED_RENEW_BYTES, touches nothing, unless
    the caller has just `let_go` of a smaller block, which lies in the cache whatever was asked for last.
    """
    global _last_locked_bytes
    if nbytes <= LOCKED_RENEW_BYTES:
        return False
    with _last_locked_lock:
        if nbytes == _last_locked_bytes and not let_go:
            return False
        from .torch_compat import empty_host_cache
        if device.type == 'cuda':
            torch.cuda.synchronize(device)
        if not empty_host_cache(torch):
            return True
        _last_locked_bytes = nbytes
        return False


SHORT_BLOCKS = 5        # blocks in a row that are said to be short, each asked for with the cache empty
_ask_driver = None      # cuPointerGetAttribute; False: not to be had


def driver():
    """What says how long a block is, or None: another maker's card has no such library."""
    global _ask_driver
    if _ask_driver is None:
        try:
            ask = (ctypes.WinDLL('nvcuda.dll') if sys.platform == 'win32' else ctypes.CDLL('libcuda.so.1')).cuPointerGetAttribute
            ask.argtypes, ask.restype = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint64], ctypes.c_int
            _ask_driver = ask
        except (AttributeError, OSError):
            _ask_driver = False
    return _ask_driver or None


def locked_room(tensor):
    """Bytes from the beginning of a tensor in locked memory to the end of the allocation it lies in; None where the driver
    does not say."""
    ask = driver()
    if ask is None:
        return None
    begin, size, at = ctypes.c_uint64(), ctypes.c_size_t(), tensor.data_ptr()
    for into, attribute in ((begin, 11), (size, 12)):       # CU_POINTER_ATTRIBUTE_RANGE_START_ADDR, CU_POINTER_ATTRIBUTE_RANGE_SIZE
        if ask(ctypes.byref(into), attribute, at) != 0:
            # It answers a thread that has a context. A block out of the allocator's cache gives it none; any call of the runtime does.
            if not torch.cuda.is_initialized():
                return None
            from . import room
            room.says(torch=torch)
            if ask(ctypes.byref(into), attribute, at) != 0:
                return None
    room = begin.value + size.value - at
    return room if begin.value <= at and room > 0 else None


def locked_empty(shape, dtype, sure=False):
    """A locked tensor that has all the memory its shape says, whatever other threads give back to the allocator meanwhile.

    A block that is too short goes back and the cache is emptied, so the next one is new. Where new ones are said to be short
    again and again, it is the driver that cannot be believed, and blocks are taken as they come, as where it says nothing.
    `sure`: an error in both cases, for a caller that can do without."""
    global _ask_driver
    from .torch_compat import empty_host_cache
    wanted = math.prod((shape,) if isinstance(shape, int) else shape) * dtype.itemsize
    for left in reversed(range(SHORT_BLOCKS)):
        tensor = torch.empty(shape, dtype=dtype, device='cpu', pin_memory=True)
        if wanted <= LOCKED_RENEW_BYTES:        # rounded up to its bucket
            return tensor
        room = locked_room(tensor)
        if room is not None and room >= wanted:
            return tensor
        if room is None:
            break
        if left:
            tensor = None
            empty_host_cache(torch)
        else:
            _ask_driver = False
    if sure:
        raise RuntimeError('The driver does not say how long a locked block is')
    return tensor


def locked_copy(tensor):
    """As tensor.pin_memory(), strides and all, in memory that is long enough for it (locked_empty)."""
    if tensor.is_pinned() or not tensor.numel():
        return tensor.pin_memory()
    tensor = tensor.detach()
    span = 1 + sum((size - 1) * stride for size, stride in zip(tensor.shape, tensor.stride()))
    return locked_empty(span, tensor.dtype).as_strided(tensor.shape, tensor.stride()).copy_(tensor)


def locked_plane(count, dtype, device, sure=False):
    """A locked buffer for weights on their way to the device, not one the allocator kept from a smaller request: a text
    layer and a video block fall into the same bucket. Where its cache cannot be emptied the buffer is taken as it
    comes, as before: sending every block through pageable memory would cost each step."""
    device = torch.device(device)
    if device.type == 'cuda':
        _locked_block_may_be_small(count * dtype.itemsize, device)
    return locked_empty(count, dtype, sure)


class ResidualState:
    def __init__(self, tensor):
        if torch.is_grad_enabled() or tensor.requires_grad:
            raise RuntimeError('Residual offload requires inference without autograd')
        if not tensor.is_contiguous():
            raise ValueError('Residual offload requires the original contiguous packed layout')
        self.tensor = tensor
        self.shape, self.dtype, self.device = tuple(tensor.shape), tensor.dtype, tensor.device
        self.host = None
        self.pinned = False
        self.stored = False
        self.closed = False
        self.copies = {'to_host': 0, 'to_device': 0}
        self.pinned_fallbacks = 0
        self.copy_wall_seconds = 0.
        # Set by the block loop: collect reference cycles once this block has
        # dropped its input (packing.install_streamed_forward).
        self.collect_after_store = False

    def take(self):
        if self.closed or self.tensor is None:
            raise RuntimeError('Residual has no device value to consume')
        tensor, self.tensor = self.tensor, None
        return tensor

    def _check(self, tensor):
        if self.closed or tuple(tensor.shape) != self.shape or tensor.dtype != self.dtype or tensor.device != self.device or not tensor.is_contiguous():
            raise ValueError('Residual shape, dtype or device changed')

    def store(self, tensor):
        self._check(tensor)
        if self.tensor is not None:
            raise RuntimeError('Consume the device residual before staging it')
        tick = time.perf_counter()
        if self.host is None:
            self.host = self._allocate()
        try:
            self.host.copy_(tensor, non_blocking=self.pinned)
        except torch.cuda.OutOfMemoryError:
            raise
        except RuntimeError as error:
            if not self.pinned:
                raise
            self._leave_locked_pages(keep=False, error=error)
            self.host.copy_(tensor)
        self.stored = True
        self.copies['to_host'] += 1
        self.copy_wall_seconds += time.perf_counter()-tick

    def _allocate(self):
        # Locked pages make both copies asynchronous DMA on the compute
        # stream, so the CPU keeps queueing kernels instead of draining the
        # GPU twice per block. Stream order is all the synchronization this
        # needs: the restore and every later kernel run after the store on the
        # same stream, and the host allocator holds a freed block until the
        # copies recorded on it finish. The planner already keeps this buffer
        # out of the weight cache (residual_host_headroom), so locking it
        # takes no pages that pinned weights were promised. On a 12 GiB
        # RTX 4070 capped at 8 GiB, 1344x768x243, second-pass steps measured
        # 108 -> 96 s with native FP8 and 99 -> 87 s with int8 projections.
        # Pageable storage remains the fallback when pages cannot be locked.
        if self.device.type == 'cuda' and not _locked_block_may_be_small(self._nbytes(), self.device):
            try:
                host = locked_empty(self.shape, self.dtype)
            except RuntimeError:
                pass
            else:
                self.pinned = True
                return host
        return torch.empty(self.shape, dtype=self.dtype, device='cpu')

    def _nbytes(self):
        count = 1
        for size in self.shape:
            count *= size
        return count * self.dtype.itemsize

    def _leave_locked_pages(self, keep, error, copy=None, rows=None):
        # A copy through the locked buffer was refused (Windows can fail a
        # queued copy with "invalid argument" when the system takes pages back).
        # Finish the queued work first, so a sticky error is raised as itself
        # rather than hidden by the retry, then continue in pageable memory,
        # which holds the same bytes and is read back unchanged. `rows` is how many leading rows hold staged
        # values (None: all); only those are read back. The rest of the buffer is not read, because a locked
        # block can be smaller than its shape says and reading its end faults the process.
        from .activation_staging import record_refusal
        record_refusal('residual', copy or ('to_device' if keep else 'to_host'), error)
        if self.device.type == 'cuda':
            torch.cuda.synchronize(self.device)
        host = torch.empty(self.shape, dtype=self.dtype, device='cpu')
        if keep and rows is None:
            host.copy_(self.host)
        elif keep and rows:
            host[..., :rows, :].copy_(self.host[..., :rows, :])
        self.host, self.pinned = host, False
        self.pinned_fallbacks += 1

    def restore(self):
        if self.closed or not self.stored:
            raise RuntimeError('No complete host residual is available')
        tick = time.perf_counter()
        # copy=True also makes CPU contract checks use independent storage.
        try:
            tensor = self.host.to(self.device, copy=True, non_blocking=self.pinned)
        except torch.cuda.OutOfMemoryError:
            raise
        except RuntimeError as error:
            if not self.pinned:
                raise
            self._leave_locked_pages(keep=True, error=error)
            tensor = self.host.to(self.device, copy=True)
        self.copies['to_device'] += 1
        self.copy_wall_seconds += time.perf_counter()-tick
        return tensor

    def tiled(self):
        """True when the stream has more rows than one tile."""
        return self.shape[-2] > ROW_TILE

    def _tile_to_host(self, start, stop, rows):
        # A refused locked-page copy of one tile moves the whole buffer to
        # pageable memory: the tiles staged so far are kept and the refused
        # tile is copied again, so the host still receives the original rows.
        try:
            self.host[..., start:stop, :].copy_(rows, non_blocking=self.pinned)
        except torch.cuda.OutOfMemoryError:
            raise
        except RuntimeError as error:
            if not self.pinned:
                raise
            self._leave_locked_pages(keep=True, error=error, copy='to_host', rows=start)
            self.host[..., start:stop, :].copy_(rows)

    def _tile_to_device(self, start, stop):
        try:
            return self.host[..., start:stop, :].to(self.device, copy=True, non_blocking=self.pinned)
        except torch.cuda.OutOfMemoryError:
            raise
        except RuntimeError as error:
            if not self.pinned:
                raise
            self._leave_locked_pages(keep=True, error=error, copy='to_device')
            return self.host[..., start:stop, :].to(self.device, copy=True)

    def store_through(self, tensor, transform):
        """Stage `tensor` on the host, then overwrite its rows with `transform`.

        `transform(rows, start, stop)` maps a tile of rows to its replacement of
        the same shape. The staged copy of each tile is queued before that tile
        is overwritten on the same stream, so the host receives the original
        rows and the device buffer ends up holding the transformed ones, with
        no second stream-sized buffer. Row-wise kernels give every row the same
        bytes whatever the tile boundaries (row_kernels).
        """
        self.store_tiles(tensor, lambda rows, start, stop: rows.copy_(transform(rows, start, stop)))
        return tensor

    def store_tiles(self, tensor, then):
        """Stage `tensor` on the host tile by tile; `then(rows, start, stop)` follows the copy of each tile on the same stream."""
        self._check(tensor)
        if self.tensor is not None:
            raise RuntimeError('Consume the device residual before staging it')
        tick = time.perf_counter()
        if self.host is None:
            self.host = self._allocate()
        for start in range(0, self.shape[-2], ROW_TILE):
            stop = min(start + ROW_TILE, self.shape[-2])
            rows = tensor[..., start:stop, :]
            self._tile_to_host(start, stop, rows)
            then(rows, start, stop)
        self.stored = True
        self.copies['to_host'] += 1
        self.copy_wall_seconds += time.perf_counter()-tick

    def restore_into(self, branch, combine):
        """Combine the staged stream with `branch` tile by tile, in place.

        `combine(residual_rows, start, stop, branch_rows)` writes into
        `branch_rows` (a view of `branch`); the staged rows reach the device one
        tile at a time instead of as a second stream-sized copy.
        """
        if self.closed or not self.stored:
            raise RuntimeError('No complete host residual is available')
        if tuple(branch.shape) != self.shape or branch.dtype != self.dtype or branch.device != self.device:
            raise ValueError('Residual shape, dtype or device changed')
        tick = time.perf_counter()
        for start in range(0, self.shape[-2], ROW_TILE):
            stop = min(start + ROW_TILE, self.shape[-2])
            rows = self._tile_to_device(start, stop)
            combine(rows, start, stop, branch[..., start:stop, :])
            del rows
        self.copies['to_device'] += 1
        self.copy_wall_seconds += time.perf_counter()-tick
        return branch

    def replace(self, tensor):
        self._check(tensor)
        if self.tensor is not None:
            raise RuntimeError('Cannot overwrite an unconsumed device residual')
        self.tensor = tensor

    def stats(self):
        host_bytes = self.host.numel()*self.host.element_size() if self.host is not None else 0
        return dict(host_buffer_bytes=host_bytes, pinned_host_bytes=host_bytes if self.pinned else 0,
                    copies=dict(self.copies), pinned_fallbacks=self.pinned_fallbacks, blocking_copy_wall_seconds=self.copy_wall_seconds,
                    timing_scope=('Locked-page copies are queued asynchronously; this is the time spent issuing them.'
                                  if self.pinned else
                                  'Blocking copy calls can include waiting for prior compute; not pure PCIe transfer time.'))

    def close(self):
        self.tensor = self.host = None
        self.stored = False
        self.closed = True


def residual_forward(pre, post):
    def forward(self, state, temb, adaln_indices, rotary_emb, attention_mask=None):
        if torch.is_grad_enabled():
            raise RuntimeError('Residual offload requires inference without autograd')
        if not isinstance(state, ResidualState):
            raise TypeError('Residual offload needs the owning packed-input container')
        tiled = state.tiled()
        hidden = state.take()
        shift_a, scale_a, gate_a, shift_f, scale_f, gate_f = self.adaln_proj(temb)
        if dit_joined.attention_takes_tiles(self, hidden, (scale_a, shift_a)):
            # Only the int8 rows the attention reads stay on the card beside it, half the plane they would be made from.
            normalized = dit_joined.normalized_in_tiles(hidden, self.norm1, scale_a, shift_a, adaln_indices, state.store_tiles)
            del hidden
        elif tiled:
            # The normalized rows replace the stream rows once they are staged.
            normalized = state.store_through(hidden, lambda rows, start, stop: pre(
                rows, self.norm1.weight, self.norm1.eps, scale_a, shift_a, adaln_indices[start:stop]))
            del hidden
        else:
            normalized = pre(hidden, self.norm1.weight, self.norm1.eps, scale_a, shift_a, adaln_indices)
            state.store(hidden)
            del hidden
        if state.collect_after_store:
            state.collect_after_store = False
            import gc
            gc.collect()
        branch = self.attn(normalized, rotary_emb, attention_mask)
        del normalized
        if tiled:
            hidden = state.restore_into(branch, lambda residual, start, stop, rows: post(
                residual, gate_a, adaln_indices[start:stop], rows))
            del branch
            normalized = state.store_through(hidden, lambda rows, start, stop: pre(
                rows, self.norm2.weight, self.norm2.eps, scale_f, shift_f, adaln_indices[start:stop]))
            del hidden
            branch = self.ff(normalized)
            del normalized
            state.replace(state.restore_into(branch, lambda residual, start, stop, rows: post(
                residual, gate_f, adaln_indices[start:stop], rows)))
            del branch
            return state
        residual = state.restore()
        hidden = post(residual, gate_a, adaln_indices, branch)
        del residual, branch
        normalized = pre(hidden, self.norm2.weight, self.norm2.eps, scale_f, shift_f, adaln_indices)
        state.store(hidden)
        del hidden
        branch = self.ff(normalized)
        del normalized
        residual = state.restore()
        state.replace(post(residual, gate_f, adaln_indices, branch))
        del residual, branch
        return state
    return forward
