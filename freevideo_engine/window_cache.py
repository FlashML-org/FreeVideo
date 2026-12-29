"""Qt keeps a compiled copy of every .qml file it loads, named by a hash of the path the file was loaded from, and never
removes one. On Linux a FreeVideo in one file mounts itself somewhere else at each start, so each start leaves about
thirty files (1.5 MB) that no later one can use. Those of the days before are removed."""
import hashlib
import os
from pathlib import Path
import re
import stat
import sys
import time

COPY = re.compile(r'[0-9a-f]{40}\.(?:qmlc|jsc)')
KEEP = 24 * 3600


def used(folder):
    """The names of the copies this launcher itself uses: of the .qml files in the folder it loads them from."""
    return {hashlib.sha1(path.as_posix().encode()).hexdigest() + '.qmlc' for path in Path(folder).glob('*.qml')}


def left(cache, launcher, now=None):
    """The copies in `cache` that are a day old and not for the files in `launcher`."""
    keep, before, found = used(launcher), (time.time() if now is None else now) - KEEP, []
    try:
        with os.scandir(cache) as entries:
            for entry in entries:
                if COPY.fullmatch(entry.name) and entry.name not in keep:
                    state = entry.stat(follow_symlinks=False)
                    if stat.S_ISREG(state.st_mode) and state.st_mtime < before:
                        found.append(entry.name)
    except OSError:
        return []           # not all of it could be read: another start looks again
    return found


def clear(cache, launcher, now=None):
    """Removes them; how many. A launcher that is open keeps what it has read, and one that starts makes its own again."""
    removed = 0
    for name in left(cache, launcher, now):
        try:
            os.unlink(os.path.join(cache, name))
            removed += 1
        except OSError:
            pass
    return removed


def clear_soon(launcher):
    """After the window is there, on a thread of its own. Only Qt's folder under FreeVideo's own name, and only on Linux."""
    if not sys.platform.startswith('linux'):
        return None
    from PySide6.QtCore import QStandardPaths
    import threading
    cache = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation)
    if not cache or 'FreeVideo' not in Path(cache).parts:
        return None
    thread = threading.Thread(target=clear, args=(os.path.join(cache, 'qmlcache'), launcher), name='freevideo-window-cache', daemon=True)
    thread.start()
    return thread
