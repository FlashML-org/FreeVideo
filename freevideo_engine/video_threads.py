"""A fixed libx264 thread count, so a video's bytes do not depend on how many CPUs the process may use.

libx264 splits its work into frame threads, and what it writes depends on how many: with the count left to the
encoder it takes the CPUs the process may use (at most 12 for a 1344x768 picture, more for a taller one), so the same frames gave a different mp4 on a computer
with 8 CPUs than on one with 48, or when a process was limited to fewer CPUs. The pictures were identical; only
the encoding differed (mean difference about 1.5 of 255).  Every encode that left the count open goes through here
and gets 12. For a landscape picture of 1344x768 or smaller that is what a computer with 12 or more CPUs always
chose, so those files do not change. A taller or larger picture (768x1344, 2560x1440) lets the encoder use more than
12 threads when the computer has more than 12 CPUs (13 or more), so on such computers its file changes once, to the
fixed one.
"""
import ctypes
import functools
import importlib
import sys
import threading

from . import video_colour

X264_THREADS = 12

# libx264's instruction sets up to AVX2. Every processor with AVX-512 (as libx264 requires it: F, CD, BW, DQ, VL) has
# all of these, so naming them never asks for an instruction the processor lacks.
X264_AVX2 = 'MMX2,SSE,SSE2,SSE3,SSSE3,SSE4.1,SSE4.2,LZCNT,AVX,FMA3,BMI1,BMI2,AVX2'
AVX512 = ('avx512f', 'avx512cd', 'avx512bw', 'avx512dq', 'avx512vl')

_lock = threading.Lock()


def _linux_flags(text):
    for line in text.splitlines():
        if line.startswith('flags'):
            return set(line.partition(':')[2].split())
    return set()


@functools.lru_cache(maxsize=None)
def has_avx512():
    """Whether this processor has the AVX-512 that libx264 would use; False when it cannot be told."""
    try:
        if sys.platform.startswith('linux'):
            with open('/proc/cpuinfo', encoding='utf-8', errors='replace') as file:
                return set(AVX512) <= _linux_flags(file.read(1 << 16))
        if sys.platform == 'win32':
            return bool(ctypes.windll.kernel32.IsProcessorFeaturePresent(41))  # PF_AVX512F_INSTRUCTIONS_AVAILABLE
        if sys.platform == 'darwin':
            libc, value, size = ctypes.CDLL(None), ctypes.c_int(0), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
            return libc.sysctlbyname(b'hw.optional.avx512f', ctypes.byref(value), ctypes.byref(size), None, 0) == 0 and value.value == 1
    except (OSError, AttributeError, ValueError):
        pass
    return False


def x264_cpu_cap():
    """The libx264 instruction sets to use instead of its own choice, or None to leave its choice.

    With AVX-512, libx264 reads past the end of a buffer of its own when a chroma row is not a whole number of
    64-byte blocks (1344x768, 672x384, 704 wide; not 1280 or 640 wide), and what it finds there, left by earlier work
    in the process, changes its encoding decisions: the same frames gave another picture stream of the same quality.
    A fresh process found zeros there and always wrote the same file; a resident engine did not. Up to AVX2 it reads no
    such memory, and where AVX-512 read none either the two write the same bytes."""
    return X264_AVX2 if has_avx512() else None


def pin(stream, count=X264_THREADS):
    """Give a libx264 stream the fixed thread count and, with AVX-512, the instruction set cap (before its first frame
    is encoded); options the stream already has are kept."""
    stream.codec_context.thread_count = count
    cap = x264_cpu_cap()
    if cap:
        options = dict(stream.options or {})
        params = options.get('x264-params')
        options['x264-params'] = ('%s:asm=%s' % (params, cap)) if params else 'asm=' + cap
        stream.options = options
    return stream


class _Container:
    """An output container whose libx264 streams are pinned (thread count, instruction set cap) and written in BT.709."""

    def __init__(self, container, count):
        self._container = container
        self._count = count

    def add_stream(self, codec, *args, **kwargs):
        stream = self._container.add_stream(codec, *args, **kwargs)
        if codec == 'libx264':
            return video_colour.written(pin(stream, self._count))
        return stream

    def __getattr__(self, name):
        return getattr(self._container, name)


class _Av:
    """The av module, except that av.open hands out containers as above."""

    def __init__(self, av, count):
        self._av = av
        self._count = count

    def open(self, *args, **kwargs):
        container = self._av.open(*args, **kwargs)
        return _Container(container, self._count) if kwargs.get('mode', args[1] if len(args) > 1 else 'r') == 'w' else container

    def __getattr__(self, name):
        return getattr(self._av, name)


def encode_video(*args, count=X264_THREADS, **kwargs):
    """diffusers' encode_video with the libx264 thread count fixed and the colours written and marked as BT.709."""
    export = importlib.import_module('diffusers.utils.export_utils')
    if getattr(export, '_import_av', None) is None:  # a library version (or a test double) that does not open the file through av
        return export.encode_video(*args, **kwargs)
    with _lock:
        # Read under the lock: an encode on another thread has put its own wrapper there until it ends.
        original = export._import_av
        export._import_av = lambda: _Av(original(), count)
        try:
            return export.encode_video(*args, **kwargs)
        finally:
            export._import_av = original
