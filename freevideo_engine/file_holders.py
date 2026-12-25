"""Name the programs that hold a file open on Windows.

Setup fails with a sharing violation (os error 32) when another program, usually
security software, holds a file open. The Restart Manager lists the programs
that use a file; the name is the only thing reported, never a command line or a path.
Every failure returns an empty list: this is a hint for the error text, not a step of setup.
"""
import ctypes
import os
import re
import threading

from .long_paths import io_path

# Fixed-width types: DWORD, UINT, ULONG and BOOL are 4 bytes on Windows.
ERROR_MORE_DATA = 234
SESSION_KEY_LENGTH = 33
APP_NAME_LENGTH = 256
SERVICE_NAME_LENGTH = 64
LIMIT = 3
# RM_APP_TYPE of what a person cannot simply close (a service, Explorer, a critical process), and the words the line gives it.
NOT_CLOSED_BY_HAND = {3: 'service', 4: 'part of Windows', 1000: 'part of Windows'}
TIMEOUT = 5.0


class _FileTime(ctypes.Structure):
    _fields_ = [('low', ctypes.c_uint32), ('high', ctypes.c_uint32)]


class _UniqueProcess(ctypes.Structure):
    _fields_ = [('pid', ctypes.c_uint32), ('started', _FileTime)]


class _ProcessInfo(ctypes.Structure):
    _fields_ = [('process', _UniqueProcess),
                ('name', ctypes.c_wchar * APP_NAME_LENGTH),
                ('service', ctypes.c_wchar * SERVICE_NAME_LENGTH),
                ('kind', ctypes.c_int),
                ('status', ctypes.c_uint32),
                ('session', ctypes.c_uint32),
                ('restartable', ctypes.c_int32)]


def _library():
    library = ctypes.WinDLL('rstrtmgr')
    library.RmStartSession.argtypes = [ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint32, ctypes.c_wchar_p]
    library.RmRegisterResources.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_wchar_p),
                                            ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
    library.RmGetList.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
                                  ctypes.POINTER(_ProcessInfo), ctypes.POINTER(ctypes.c_uint32)]
    library.RmEndSession.argtypes = [ctypes.c_uint32]
    for name in ('RmStartSession', 'RmRegisterResources', 'RmGetList', 'RmEndSession'):
        getattr(library, name).restype = ctypes.c_uint32
    return library


def _query(paths, library):
    session = ctypes.c_uint32()
    key = ctypes.create_unicode_buffer(SESSION_KEY_LENGTH)
    if library.RmStartSession(ctypes.byref(session), 0, key):
        return []
    try:
        names = (ctypes.c_wchar_p * len(paths))(*paths)
        if library.RmRegisterResources(session, len(paths), names, 0, None, 0, None):
            return []
        needed, count, reasons = ctypes.c_uint32(0), ctypes.c_uint32(0), ctypes.c_uint32(0)
        status = library.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), None, ctypes.byref(reasons))
        # Programs can start between the two calls: ask again with room to spare.
        for _ in range(3):
            if status not in (0, ERROR_MORE_DATA) or not needed.value:
                return []
            room = needed.value + 4
            found = (_ProcessInfo * room)()
            count = ctypes.c_uint32(room)
            status = library.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), found, ctypes.byref(reasons))
            if status == 0:
                return [(int(found[i].process.pid), str(found[i].name), int(found[i].kind)) for i in range(count.value)]
        return []
    finally:
        library.RmEndSession(session)


def _program_name(name):
    """The program's name only: no folders (a user name can be one), no control characters, at most 64 characters."""
    last = re.split(r'[\\/]', str(name).strip())[-1]
    return ''.join(ch for ch in last if ch.isprintable())[:64].strip()


def holders(paths, library=None):
    """[(pid, name, kind)] of the programs using any of the existing files in paths, those a person can close first; [] when unknown."""
    if os.name != 'nt' and library is None:
        return []
    try:
        existing = [str(path) for path in paths if io_path(path).exists()]
        if not existing:
            return []
        outcome = []
        def run():
            try:
                outcome.append(_query(existing, library or _library()))
            except Exception:
                pass
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(TIMEOUT)
        found = outcome[0] if outcome else []
        seen, unique = set(), []
        for pid, name, kind in found:
            if pid not in seen and pid != os.getpid():
                seen.add(pid)
                unique.append((pid, _program_name(name), kind))
        return sorted(unique, key=lambda row: row[2] in NOT_CLOSED_BY_HAND)[:LIMIT]
    except Exception:
        return []


def held_by(paths, library=None):
    """The line for an error text, or '' when no holder is known. failure_details.programs_to_close reads it: one that a person
    cannot close (a security service, Windows itself) says so behind its number."""
    found = holders(paths, library)
    if not found:
        return ''
    return 'Held by: ' + ', '.join(
        '%s (pid %d%s)' % (name or 'unknown program', pid, ', ' + NOT_CLOSED_BY_HAND[kind] if kind in NOT_CLOSED_BY_HAND else '')
        for pid, name, kind in found)
