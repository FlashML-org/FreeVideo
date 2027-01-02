"""What the one-file launcher unpacked for itself stays there while it is open (Windows).

FreeVideo.exe unpacks its files into a _MEI… folder among the temporary files and reads some of them much later: Python goes back to
base_library.zip for each part of it that was not needed before, and an installation or an update copies FreeVideo's source from
there. A program that clears temporary files leaves out what is in use, and a file that was read and closed is not. So each is kept
open here in the one way that refuses its removal and nothing else: others may read, copy and start it.

The system closes them when the launcher ends, however it ends, so the folder is removed after it as before. A FreeVideo in a folder
of its own keeps its files beside the program, where nothing clears them, and holds none.
"""
import os
from pathlib import Path
import sys
import threading

FIRST = 'base_library.zip'
GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING = 0x80000000, 1, 3
_held = []


def folder():
    """The folder this launcher unpacked itself into, or None."""
    from . import start_program         # files that were kept lie in the installation, where nothing clears them
    place = getattr(sys, '_MEIPASS', None)
    if os.name != 'nt' or not getattr(sys, 'frozen', False) or not place or not Path(place).name.startswith('_MEI') or start_program.used() is not None:
        return None
    return Path(place)


def hold(path):
    """Keep one file open so that it cannot be removed or renamed; whether that worked. Processes started later do not get it."""
    from .long_paths import io_path
    from .win32 import C, kernel32
    handle = kernel32().CreateFileW(str(io_path(path)), GENERIC_READ, FILE_SHARE_READ, None, OPEN_EXISTING, 0, None)
    if handle in (None, C.c_void_p(-1).value):
        return False
    _held.append(handle)
    return True


def hold_all(place):
    """Every file below place but the first one, which keep() has."""
    for parent, _, names in os.walk(place):
        for name in names:
            path = Path(parent) / name
            if path != place / FIRST:
                hold(path)


def keep():
    """Python's own library at once, the other files beside the start of the window. It never stops the launcher from opening."""
    place = folder()
    if place is None or _held:
        return None
    try:
        hold(place / FIRST)
        thread = threading.Thread(target=hold_all, args=(place,), name='unpacked-files', daemon=True)
        thread.start()
        return thread
    except (OSError, RuntimeError):
        return None
