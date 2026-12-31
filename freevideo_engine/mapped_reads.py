"""Blocks that lie in a mapping of their weight file, read as whole ranges once memory has let them go.

Without a weight source and without locked pages, a block is copied from the mapping into the locked staging block. Pages the
system has taken back come in again one fault at a time then, a small part of what the drive gives. Here such a block is read
from its file straight into the staging block, by the readers of the streamed blocks (SafetensorLayers). What is still in
memory is copied from the mapping as before, and so is everything that cannot be shown to be the file's own bytes.

What memory cannot keep for the next step is read around the system's file cache, where it would only push out the block that is
wanted next. FREEVIDEO_MAPPED_READS=cache reads through the cache always, =off copies every block from the mapping. Linux only.
"""
import bisect
from dataclasses import dataclass
import functools
import logging
import mmap
import os
from pathlib import Path
import stat
import sys
import threading

from .around_cache import supported
from . import streamed_weights
from .streamed_weights import SafetensorLayers, _file_identity, _STRONG

# /proc/self/pagemap has 64 bits for each page. A page that was written to in a private mapping is the process's own: it is
# there and no file's, or in the swap. One that is not there at all comes from the file.
_PRESENT, _SWAPPED, _OF_A_FILE = 1 << 63, 1 << 62, 1 << 61
_proved = None          # whether the page map was seen to tell the two apart here; None: not tried yet
# How far apart the looks are that say whether memory still has a block. The system takes a file's pages back a stretch at a
# time, so a block is often there but for a part. Three looks miss that part, and the copy then waits for each of its pages.
LOOK_EVERY = 8 << 20


def wanted():
    """'cache' or 'direct'; None where blocks are only copied from their mapping."""
    from .system import windows
    if windows() or not sys.platform.startswith('linux') or _proved is False:
        return None
    asked = os.environ.get('FREEVIDEO_MAPPED_READS', '').strip().lower()
    return None if asked in ('off', '0', 'false') else 'cache' if asked == 'cache' else 'direct'


@dataclass
class _Mapping:
    start: int
    end: int
    offset: int
    file: tuple         # device and inode, as the system writes them
    path: str


def _mappings():
    """The mapped files of this process, in the order of their addresses."""
    rows = []
    with open('/proc/self/maps', 'rb') as lines:
        for line in lines:
            span, _, offset, device, inode, *name = line.split(None, 5)
            if inode != b'0' and name:
                start, end = (int(value, 16) for value in span.split(b'-'))
                rows.append(_Mapping(start, end, int(offset, 16), (device, inode),
                                     os.fsdecode(name[0].rstrip(b'\n').replace(b'\\012', b'\n'))))
    return rows


def _around(rows, address, size=1):
    """The mapping that holds all of these bytes, or None."""
    at = bisect.bisect_right(rows, address, key=lambda row: row.start) - 1
    return rows[at] if at >= 0 and address + size <= rows[at].end else None


def _plain(value):
    """Whether the bytes of this tensor, in their order in memory, are its values."""
    import torch
    return (type(value) is torch.Tensor and value.layout is torch.strided and value.device.type == 'cpu' and value.numel() > 0
            and value.is_contiguous() and not value.is_conj() and not value.is_neg())


def _pages(address, size):
    """What the system says of each page these bytes lie in."""
    import numpy
    first = address // mmap.PAGESIZE
    count = (address + size - 1) // mmap.PAGESIZE + 1 - first
    with open('/proc/self/pagemap', 'rb', buffering=0) as pages:
        pages.seek(8 * first)
        found = pages.read(8 * count)
    if len(found) != 8 * count:
        raise ValueError('Incomplete page map')
    return numpy.frombuffer(found, dtype='u8')


def _written(address, size):
    """Whether one of these pages is the process's own and no longer the file's."""
    found = _pages(address, size)
    return bool(((found & _SWAPPED != 0) | ((found & _PRESENT != 0) & (found & _OF_A_FILE == 0))).any())


def _prove(path):
    """Whether a page that was written to is told from the file's own here, tried once on a page of this file.

    Some sandboxes have a page map of nothing but zeros: every weight would pass for the file's, a merged one too. The
    byte is written to a private copy of the page, never to the file."""
    global _proved
    if _proved is None:
        import numpy
        try:
            with open(path, 'rb', buffering=0) as stream, mmap.mmap(stream.fileno(), 1, access=mmap.ACCESS_COPY) as page:
                address, byte = numpy.frombuffer(page, dtype='u1').ctypes.data, page[0]     # looked at: the page is there now
                before = _written(address, 1)
                page[0] = byte ^ 255
                _proved = not before and _written(address, 1)
        except (OSError, ValueError):
            _proved = False
    return _proved


def unchanged(values):
    """Which of these tensors ({name: tensor in a file's mapping}) are the bytes of the file still.

    The weight files are mapped so that a write goes to a page of the process's own and never to the file: at the address of
    the weight nothing shows it. The system knows of every page whether it is the file's."""
    return {name for name, value in values.items() if not _written(value.data_ptr(), value.nbytes)}


@functools.lru_cache(maxsize=None)
def _tell(reason):
    """Once for each reason: nothing is lost but time."""
    logging.warning('[FreeVideo] Weight blocks are copied from their mapped files, not read as whole ranges (%s)', reason)


class MappedReads:
    """`layers`: [{name: tensor}], `pinned`: which of them lie in locked memory and are never read. One pass of the model."""

    _read_pieces, _read_spans = SafetensorLayers._read_pieces, SafetensorLayers._read_spans
    _keeps_cached, _forget_cached = SafetensorLayers._keeps_cached, SafetensorLayers._forget_cached

    def __init__(self, layers, pinned, *, around=False):
        self.layers, self.pinned = layers, pinned
        self.around_cache = around and supported()
        self.cache_kept, self.cache_kept_bytes, self.cache_lock = {}, 0, threading.Lock()
        self.files = {}             # path: what it was when its place was looked up
        self.places, self.looking = None, threading.Lock()
        self.failed = False
        self.read_layers = self.read_bytes = 0

    def _places(self):
        """[{name: (path, where the tensor begins in it)}], looked up once: the tensors keep their mappings where they are."""
        with self.looking:
            if self.places is None:
                rows, found = _mappings(), [{} for _ in self.layers]
                for index, weights in enumerate(self.layers):
                    for name, value in {} if self.pinned[index] else weights.items():
                        row = _around(rows, value.data_ptr(), value.nbytes) if _plain(value) else None
                        if row is not None:
                            found[index][name] = row, row.offset + value.data_ptr() - row.start
                files = {(row.path, row.file) for places in found for row, _ in places.values()}
                same = self._same_files(files)
                self.places = [{name: (Path(row.path), position) for name, (row, position) in places.items()
                                if (row.path, row.file) in same} for places in found]
            return self.places

    def _same_files(self, files):
        """Those whose path still leads to the file that is mapped, not to another one that took its name.

        Each is mapped once more for a moment, and the system's two lines are compared: on some file systems the device
        it gives for a file is not the one of its mappings."""
        import numpy
        probes, same = {}, set()
        try:
            for path, file in files:
                try:
                    if not stat.S_ISREG(os.stat(path).st_mode):
                        continue
                    with open(path, 'rb', buffering=0) as stream:
                        self.files[Path(path)] = _file_identity(os.fstat(stream.fileno()))[:_STRONG]
                        probes[path, file] = mmap.mmap(stream.fileno(), 1, access=mmap.ACCESS_READ)
                except OSError:     # gone, or given another name
                    continue
            if probes and not _prove(next(iter(probes))[0]):
                _tell('the system does not say which pages were written to')
                return same
            rows = _mappings()
            for (path, file), probe in probes.items():
                row = _around(rows, numpy.frombuffer(probe, dtype='u1').ctypes.data)
                if row is not None and row.file == file:
                    same.add((path, file))
        finally:
            for probe in probes.values():
                probe.close()
        return same

    def check_handle(self, path, observed):
        if observed[:_STRONG] != self.files[path]:
            raise ValueError('A mapped weight file changed')

    def into(self, index, layout, planes):
        """Reads what memory no longer has of a layer into `planes`. The names it read; the others are copied from the mapping."""
        if self.failed:
            return ()
        try:
            return self._into(index, layout, planes)
        except Exception as error:      # the mapping has the same bytes, and says itself what is wrong with the drive
            self.failed = True
            _tell(type(error).__name__)
            return ()

    def _into(self, index, layout, planes):
        import torch
        places, weights = self._places()[index], self.layers[index]
        if not places:
            return ()
        reach = {}
        for name, (path, position) in places.items():
            start, end = reach.get(path, (position, position))
            reach[path] = min(start, position), max(end, position + weights[name].nbytes)
        gone = {path for path, (start, end) in reach.items()
                if not streamed_weights._in_memory(path, start, end, looks=max(3, -(-(end - start) // LOOK_EVERY)))}
        if not gone:
            return ()
        same = unchanged({name: weights[name] for name, (path, _) in places.items() if path in gone})
        pieces, size = [], 0
        for path, position, name, dtype, offset, count in sorted(
                (*places[name], name, dtype, offset, count) for _, name, dtype, offset, count, _ in layout if name in same):
            plane = planes[dtype]
            begin, length = offset * plane.element_size(), count * plane.element_size()
            if weights[name].dtype != dtype or weights[name].nbytes != length:
                raise ValueError('A mapped weight does not match its place')
            target = memoryview(plane.detach().view(torch.uint8).numpy()).cast('B')[begin:begin + length]
            pieces += [(path, position + at, target[at:at + streamed_weights._READ_PIECE])
                       for at in range(0, length, streamed_weights._READ_PIECE)]
            size += length
        if not pieces:
            return ()
        if self.around_cache and not self._keeps_cached(index, size):
            pieces = streamed_weights._spans(pieces)        # read around the cache, without the readers' own three looks
        self._read_pieces(pieces)
        for path in gone:
            self.check_handle(path, _file_identity(os.stat(path)))      # and it was not written meanwhile
        with self.cache_lock:
            self.read_layers += 1
            self.read_bytes += size
        return same

    def stats(self):
        """Nothing where no block was read this way."""
        return dict(mapped_read_layers=self.read_layers, mapped_read_bytes=self.read_bytes) if self.read_layers else {}
