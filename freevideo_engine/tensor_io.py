"""Bounded CPU tensor reads for model preparation, without persistent file maps."""
import json
import os
from pathlib import Path
import threading

_DTYPES = {'BOOL': 'bool', 'U8': 'uint8', 'I8': 'int8', 'I16': 'int16', 'I32': 'int32', 'I64': 'int64',
           'F16': 'float16', 'BF16': 'bfloat16', 'F32': 'float32', 'F64': 'float64',
           'F8_E4M3': 'float8_e4m3fn', 'F8_E5M2': 'float8_e5m2'}
_PIECE = 8 << 20


def read_threads():
    """Readers per shard. FREEVIDEO_READ_THREADS=1 reads each tensor in one call."""
    value = os.environ.get('FREEVIDEO_READ_THREADS', '')
    return max(1, int(value)) if value.isdigit() else 4


def callers_stream():
    """The CUDA stream the calling thread has chosen, or None for the usual one. The choice is each thread's own: the readers
    of a load beside sampling would otherwise copy on sampling's stream and wait there for all that is queued."""
    import torch
    if not torch.cuda.is_initialized():
        return None
    stream = torch.cuda.current_stream()
    return None if stream == torch.cuda.default_stream() else stream


class ParallelReads:
    """Whole tensors of one safetensors file, read in pieces on a few threads.

    On the Windows RTX 5060 Ti machine, safetensors' pread backend read the
    prepared blocks at 1.04 GB/s, and at 1.05 GB/s with two files at once;
    the disk delivers 2.5 GB/s. FileIO.readinto releases the GIL, and with
    one handle per thread these readers reached 2.1 GB/s. Each tensor owns
    exactly its bytes, as with pread, and every handle closes with the
    reader. Entries of a dtype listed nowhere here are left to safetensors.
    """

    def __init__(self, path, threads=None):
        self.path = Path(path)
        size = self.path.stat().st_size
        with self.path.open('rb', buffering=0) as stream:
            length = int.from_bytes(stream.read(8), 'little')
            if not 2 <= length <= min(100_000_000, size - 8):
                raise ValueError('Invalid safetensors header size: ' + str(self.path))
            header = json.loads(stream.read(length))
        header.pop('__metadata__', None)
        self.base = 8 + length
        self.entries, self.skipped = {}, []
        import torch
        for name, entry in header.items():
            start, end = entry['data_offsets']
            if not 0 <= start <= end <= size - self.base:
                raise ValueError('Invalid safetensors entry %s in %s' % (name, self.path))
            dtype = _DTYPES.get(entry['dtype'])
            if dtype is None:
                self.skipped.append(name)
                continue
            count = 1
            for extent in entry['shape']:
                count *= extent
            if count * getattr(torch, dtype).itemsize != end - start:
                raise ValueError('Invalid safetensors entry %s in %s' % (name, self.path))
            self.entries[name] = (dtype, tuple(entry['shape']), start, end)
        self.threads = read_threads() if threads is None else threads
        self.pool = None
        self.local = threading.local()
        self.lock = threading.Lock()
        self.streams = []

    def _stream(self):
        stream = getattr(self.local, 'stream', None)
        if stream is None:
            stream = open(self.path, 'rb', buffering=0)
            with self.lock:
                self.streams.append(stream)
            self.local.stream = stream
        return stream

    def _read(self, piece):
        position, view = piece
        stream = self._stream()
        stream.seek(position)
        done = 0
        while done < len(view):
            count = stream.readinto(view[done:])
            if not count:
                raise ValueError('Truncated safetensors payload: ' + str(self.path))
            done += count

    def tensors(self, names):
        """Read several whole tensors; all their pieces share the thread pool."""
        import torch
        results, pieces = {}, []
        for name in names:
            dtype, shape, start, end = self.entries[name]
            raw = torch.empty(end - start, dtype=torch.uint8)
            view = memoryview(raw.numpy())
            pieces += [(self.base + start + offset, view[offset:offset + _PIECE])
                       for offset in range(0, end - start, _PIECE)]
            results[name] = raw.view(getattr(torch, dtype)).reshape(shape)
        if self.threads > 1 and len(pieces) > 1:
            list(self._workers().map(self._read, pieces))
        else:
            for piece in pieces:
                self._read(piece)
        return results

    def tensor(self, name):
        return self.tensors([name])[name]

    def _place(self, piece, stream=None):
        """One piece of a tensor's bytes, through this thread's own buffer, into `target`."""
        import torch
        position, target = piece
        buffer = getattr(self.local, 'buffer', None)
        if buffer is None:
            buffer = self.local.buffer = torch.empty(_PIECE, dtype=torch.uint8)
        part = buffer[:len(target)]
        self._read((position, memoryview(part.numpy())))
        # torch.cuda.stream(None) does nothing.
        with torch.cuda.stream(stream), torch.inference_mode():   # a model loaded in inference mode can only be written in it, and the mode is per thread
            target.copy_(part)   # done when it returns, so the buffer is free for the next piece

    def fill(self, targets):
        """Read whole tensors into `targets` ({name: tensor of the entry's dtype and shape}), on any device.

        Each thread uses one small buffer again and again. A tensor's worth of new memory for every tensor cost most
        of a load: the decoder's 4.85 GB took 4.4 to 6.4 s that way and 1.2 to 1.5 s through these buffers.
        """
        import torch
        pieces = []
        for name, target in targets.items():
            dtype, shape, start, end = self.entries[name]
            if target.dtype != getattr(torch, dtype) or tuple(target.shape) != shape or not target.is_contiguous():
                raise ValueError('Target does not match the safetensors entry ' + name)
            if end > start:
                raw = target.detach().reshape(-1).view(torch.uint8)
                pieces += [(self.base + start + offset, raw[offset:offset + _PIECE]) for offset in range(0, end - start, _PIECE)]
        if self.threads > 1 and len(pieces) > 1:
            stream = callers_stream()
            pending = [self._workers().submit(self._place, piece, stream) for piece in pieces]
            try:
                for future in pending:
                    future.result()
            except BaseException:
                for future in pending:
                    future.cancel()
                raise
        else:
            for piece in pieces:
                self._place(piece)

    def _workers(self):
        if self.pool is None:
            from concurrent.futures import ThreadPoolExecutor
            self.pool = ThreadPoolExecutor(self.threads, thread_name_prefix='freevideo-read')
        return self.pool

    def close(self):
        if self.pool is not None:
            self.pool.shutdown()
            self.pool = None
        with self.lock:
            streams, self.streams = self.streams, []
        for stream in streams:
            stream.close()


class _Tensors:
    """A pread handle whose whole-tensor reads use ParallelReads."""

    def __init__(self, handle, path):
        self._handle = handle
        self._reads = ParallelReads(path)

    def __enter__(self):
        self._handle.__enter__()
        return self

    def __exit__(self, *exc):
        try:
            return self._handle.__exit__(*exc)
        finally:
            self._reads.close()

    def get_tensor(self, name):
        if name not in self._reads.entries:
            return self._handle.get_tensor(name)
        return self._reads.tensor(name)

    def stored_dtype(self, name):
        """The torch dtype a tensor is stored in, or None when only safetensors itself reads it."""
        import torch
        entry = self._reads.entries.get(name)
        return None if entry is None else getattr(torch, entry[0])

    def fill(self, targets):
        self._reads.fill(targets)

    def __getattr__(self, name):
        return getattr(self._handle, name)


def open_tensors(path, *, framework='pt'):
    from safetensors import safe_open
    # The default Torch mmap is copy-on-write. On Windows its commit charge is
    # the whole shard, and a tiny returned tensor can keep that mapping alive.
    # pread owns only the requested tensor's bytes, including BF16/FP8 tensors.
    # Do not silently fall back to mmap on an older manually installed runtime.
    try:
        handle = safe_open(path, framework=framework, device='cpu', backend='pread')
    except TypeError as error:
        raise RuntimeError('Bounded model preparation requires safetensors >= 0.8.0. '
                           'Rerun setup to update the managed environment.') from error
    return _Tensors(handle, path) if framework == 'pt' else handle
