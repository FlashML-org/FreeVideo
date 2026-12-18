"""Values worked out from files, kept while those files are unchanged.

The lists the page asks for again and again (the saved videos, the edits, the timing history) read a saved video's
request summary, hundreds of kilobytes of JSON, for every item. What is worked out from files is kept here with the
identity each file had before it was read (device, file number, size, change times): while every file still has that
identity the kept value is used, and a file that is written, replaced, added or removed is read again. Bounded; the
least recently used values go first.
"""
import collections
import os
import threading

MISSING = object()


def stamp(path):
    """The identity of the file (or folder) at `path` now: None when it is not there or cannot be read."""
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


class Memo:
    """key -> (signature, value). A value counts only for the signature it was stored with."""

    def __init__(self, limit):
        self.limit = limit
        self._values = collections.OrderedDict()
        self._lock = threading.Lock()

    def get(self, key, signature):
        with self._lock:
            kept = self._values.get(key)
            if kept is None or kept[0] != signature:
                return MISSING
            self._values.move_to_end(key)
            return kept[1]

    def put(self, key, signature, value):
        with self._lock:
            self._values[key] = (signature, value)
            self._values.move_to_end(key)
            while len(self._values) > self.limit:
                self._values.popitem(last=False)

    def clear(self):
        with self._lock:
            self._values.clear()

    def __len__(self):
        with self._lock:
            return len(self._values)
