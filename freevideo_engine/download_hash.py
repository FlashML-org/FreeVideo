"""The fingerprint of a large file, worked out while it is being downloaded.

Once a file of many gigabytes was there, all of it was read once more from the disk to compare it with what it should be: minutes on a
slow one. Its bytes are read as they arrive instead, so that only the last of them are left to read at the end. Every byte is still
read from the file on the disk, in its order, and the whole is compared as before. Where the two differ, the file is read again from
its first byte before anything is said against it.
"""
import hashlib
import os
import threading

FROM_BYTES = 100 * 10**6        # smaller files are read again in no time
BLOCK = 4 * 2**20
LOOK = .5                       # seconds between two looks at how far the file is


class Following:
    """One unfinished file that only grows at its end: ``start`` beside each connection, ``stop`` before anything else is done with
    it. The file is open only while it is read, and never after ``stop``: Windows would let nobody rename it."""

    def __init__(self, algorithm='sha256', git_blob=False, size=None):
        self.algorithm, self.git_blob, self.size = algorithm, git_blob, size
        self.thread = None
        self.forget()

    def forget(self):
        """The file was, or may have been, begun anew."""
        self.stop()
        self.value, self.at, self.file = hashlib.new(self.algorithm), 0, None
        if self.git_blob:
            self.value.update(('blob %d\0' % self.size).encode())

    def start(self, path, offset):
        """`offset`: how much of the file is kept; what comes is put behind it. It counts the parts that lie ahead as well, so the file
        itself may not be there yet: a connection that broke off before the first part was whole."""
        try:
            there = _file(path)
        except OSError:
            there = None
        if offset < self.at or there is None or self.file not in (None, there):
            self.forget()
        self.ending = threading.Event()
        self.thread = threading.Thread(target=self._follow, args=(path, self.ending), name='download-hash', daemon=True)
        self.thread.start()

    def stop(self):
        if self.thread is not None:
            self.ending.set()
            self.thread.join()
            self.thread = None

    def _follow(self, path, ending):
        while not ending.wait(LOOK):
            try:
                # The newest block waits: it may be on its way to the disk still.
                if path.stat().st_size - self.at >= 2 * BLOCK:
                    self._read(path, ending, behind=BLOCK)
            except OSError:
                pass            # held by another program for a moment, or not there yet

    def _read(self, path, ending=None, behind=0, progress=None):
        from .download_cache import discard_read_cache
        with path.open('rb') as stream:
            about = os.fstat(stream.fileno())
            if self.file not in (None, _file(about)):
                raise OSError('another file under this name')
            self.file, total = _file(about), about.st_size
            stream.seek(self.at)
            while (ending is None or not ending.is_set()) and total - self.at > behind:
                block = stream.read(min(BLOCK, total - behind - self.at))
                if not block:
                    break
                self.value.update(block)
                discard_read_cache(stream.fileno(), self.at, len(block))
                self.at += len(block)
                if progress:
                    progress(self.at, total)
            if not behind:      # what was written only just now could not be let go of as it was read
                discard_read_cache(stream.fileno(), 0, total)

    def finish(self, path, progress=None):
        """The fingerprint of the file as it is now, or None: nothing of it was read on the way, or it is not the file that was."""
        self.stop()
        try:
            if not self.at or self.file != _file(path) or path.stat().st_size < self.at:
                return None
            if progress:
                progress(self.at, path.stat().st_size)
            self._read(path, progress=progress)
            return self.value.hexdigest() if self.at == path.stat().st_size else None
        except OSError:
            return None


def _file(path):
    about = path if isinstance(path, os.stat_result) else path.stat()
    return about.st_dev, about.st_ino


_known = {}         # of the files this process has read: {what the disk says of one: (algorithm, git_blob, fingerprint)}


def _as_it_is(path):
    about = path.stat()
    return about.st_dev, about.st_ino, about.st_size, about.st_mtime_ns


def remember(path, digest, algorithm='sha256', git_blob=False):
    """This process has just read all of this file. For the one that hands it on, which would read it once more."""
    try:
        _known.clear()
        _known[_as_it_is(path)] = algorithm, git_blob, digest
    except OSError:
        pass


def known(path, algorithm='sha256', git_blob=False):
    """What ``remember`` was told of this very file, where nothing has written to it since; else None."""
    try:
        said = _known.get(_as_it_is(path))
    except OSError:
        return None
    return said[2] if said and said[:2] == (algorithm, git_blob) else None
