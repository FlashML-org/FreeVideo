"""Weight files read without the system's file cache, for every model: whole sectors, into memory that begins on one.

What memory cannot keep for the next step would only push something else out of the cache. `open_file` gives a plain file
descriptor on every system, so that the file behind it can be checked (os.fstat) and closed the same way."""
import ctypes
import errno
import os

SECTOR = 4096
# How a file system says it has no such reads (Windows' word for it maps to the first), and how a system short of memory says
# that it cannot hold the buffer in place for one (ERROR_NOT_ENOUGH_QUOTA): an ordinary read asks for neither.
REFUSED = (errno.EINVAL, errno.EOPNOTSUPP, errno.ENOMEM)
_NOWAIT = 8                                     # Linux' RWF_NOWAIT
_EOF = 38                                       # ERROR_HANDLE_EOF
_kernel = None
_preadv2 = None                                 # False where the C library has none


def windows():
    return os.name == 'nt'


def supported():
    return windows() or hasattr(os, 'O_DIRECT')


class _Position(ctypes.Structure):
    """OVERLAPPED: where in the file a read begins."""

    _fields_ = [('internal', ctypes.c_void_p), ('internal_high', ctypes.c_void_p), ('low', ctypes.c_uint32), ('high', ctypes.c_uint32),
                ('event', ctypes.c_void_p)]


def _kernel32():
    global _kernel
    if _kernel is None:
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                       wintypes.HANDLE)
        kernel.ReadFile.restype = wintypes.BOOL
        kernel.ReadFile.argtypes = (wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(_Position))
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        _kernel = kernel
    return _kernel


def _failure():
    return ctypes.WinError(ctypes.get_last_error())


def open_file(path, around=True, replaced=False):
    """A descriptor to read from. replaced: on Windows too the file may be deleted or replaced while it is open, as everywhere else."""
    if not windows():
        return os.open(path, os.O_RDONLY | getattr(os, 'O_CLOEXEC', 0) | (os.O_DIRECT if around else 0))
    import msvcrt
    # GENERIC_READ, shared as open() shares it (and for deletion where asked), OPEN_EXISTING, FILE_FLAG_NO_BUFFERING. No child process inherits it.
    handle = _kernel32().CreateFileW(str(path), 0x80000000, 1 | 2 | (4 if replaced else 0), None, 3, 0x20000000 if around else 0, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise _failure()
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDONLY)       # closing the descriptor closes the handle
    except BaseException:
        _kernel32().CloseHandle(handle)
        raise


class _Piece(ctypes.Structure):
    """iovec"""

    _fields_ = [('base', ctypes.c_void_p), ('size', ctypes.c_size_t)]


def _look():
    global _preadv2
    if _preadv2 is None:
        try:
            _preadv2 = ctypes.CDLL(None, use_errno=True).preadv2
            _preadv2.restype = ctypes.c_ssize_t
            _preadv2.argtypes = (ctypes.c_int, ctypes.POINTER(_Piece), ctypes.c_int, ctypes.c_int64, ctypes.c_int)
        except (AttributeError, OSError, TypeError):
            _preadv2 = False
    return _preadv2


def held(descriptor, position):
    """Whether the system has this byte of a file in memory, asked without waiting for the drive (Linux); None: it cannot be
    said here. Not os.preadv: the Python that comes with the engine is built without its flags."""
    look = _look()
    if not look:
        return None
    byte = ctypes.create_string_buffer(1)
    piece = _Piece(ctypes.addressof(byte), 1)
    if look(descriptor, ctypes.byref(piece), 1, position, _NOWAIT) == 1:
        return True
    return False if ctypes.get_errno() == errno.EAGAIN else None


def read_at(descriptor, target, position):
    """Fill `target` from this place of the file; how many bytes came: fewer at its end, 0 behind it. Other threads run meanwhile."""
    if not windows():
        return os.preadv(descriptor, [target], position)
    import msvcrt
    from ctypes import wintypes
    count, where = wintypes.DWORD(), _Position(low=position & 0xffffffff, high=position >> 32)
    # Only the address is kept: an object that still holds the buffer would keep the caller from giving it back.
    address = ctypes.addressof(ctypes.c_char.from_buffer(target))
    if not _kernel32().ReadFile(msvcrt.get_osfhandle(descriptor), address, len(target), ctypes.byref(count), ctypes.byref(where)):
        error = _failure()
        if error.winerror == _EOF:
            return 0
        raise error
    return count.value
