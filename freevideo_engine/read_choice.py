"""Whether a drive gives the streamed blocks faster around the file cache or through it, found out with the reads a video needs
anyway. Both ways give the same bytes, so nothing but the time depends on it.

Which one is faster depends on the drive, its driver and what else watches the files; a number from another computer says nothing
about this one. While it is open the blocks are read by turns, and each the other way in the next step. No choice is final: now
and then a read goes the other way, so that both are still measured. Nothing is read twice for it."""
import collections
import statistics
import threading

NEEDED = 4              # readings of each way before it is decided
BETTER = 1.15           # around the cache is taken only where it is this much faster: the other way is the one known to work
WORSE = .9              # and given up when its latest reads come below this part of the other way's
EVERY = 16              # once chosen, after so many reads one goes the other way, to measure it again
_known = {}             # drive (st_dev) -> the way chosen in this process: the next model or video begins with it
_lock = threading.Lock()


class ReadChoice:
    def __init__(self, drive):
        self.drive, self.turn, self.last, self.calls = drive, False, {}, 0
        self.rates = {way: collections.deque(maxlen=2 * NEEDED) for way in (True, False)}
        self.reads = {True: 0, False: 0}
        self.chosen = _known.get(drive)

    def around(self, index):
        """The way for this read of a block, and whether its time tells how fast the drive is that way. Not in a block's first
        read, which may find it in the cache and runs beside the first step's compiling; nor through the cache twice in a row.
        A read the other way waits for a block last read the chosen way, so that its time tells."""
        with _lock:
            before = self.last.get(index)
            if self.chosen is not None:
                self.calls += 1
                way = self.chosen
                if self.calls >= EVERY and before == way:
                    way, self.calls = not way, 0
            elif before is None:
                way = self.turn = not self.turn
            else:
                way = not before
            self.last[index] = way
            return way, before is not None and (way or before)

    def took(self, way, tells, size, seconds):
        """One read's time. Returns the way chosen so far, None while it is open."""
        with _lock:
            self.reads[way] += 1
            if tells and size > 0 and seconds > 0:
                self.rates[way].append(size / seconds)
            if min(len(rates) for rates in self.rates.values()) < NEEDED:
                return self.chosen
            around, through = (statistics.median(list(self.rates[one])[-NEEDED:]) for one in (True, False))
            if self.chosen is not True:
                self.chosen = around >= BETTER * through
            elif around < WORSE * through:
                self.chosen = False
            _known[self.drive] = self.chosen
            return self.chosen

    def report(self):
        with _lock:
            return dict(chosen={True: 'around', False: 'cache', None: None}[self.chosen],
                        **{name + '_reads': self.reads[way] for name, way in (('around', True), ('cache', False))},
                        **{name + '_mb_per_second': round(statistics.median(self.rates[way]) / 1e6) if self.rates[way] else None
                           for name, way in (('around', True), ('cache', False))})
