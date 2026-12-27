"""How much of the card a picture may plan with, and how Windows shared it out while the picture was made.

Free memory plus what this process holds is the room on Linux. On Windows part of what an earlier picture left in this
process can have been moved to the computer's memory without a word: counted again, the next picture puts more on the card
than fits, Windows moves it back and forth, and the steps take many times as long. The share of the card Windows gives this
process bounds the room there, and the allocator is held to it: a real shortage is then said, and the picture steps down."""
import threading
import time

from ..system import windows

HEADROOM = 2**28    # left of the share for what the allocator does not count, as a video leaves
SHORT_STEP, SHORT_MOST = 2**30, 3 * 2**30
INTERVAL = 2.       # seconds between two readings while a picture is made
REPORT_EVERY = 10.  # seconds between two rows when nothing got worse
FIELDS = ('budget_bytes', 'usage_bytes', 'over_bytes', 'nonlocal_bytes', 'room_bytes', 'resident_layers',
          'given_layers')


_short_by = 0
_lifted = False     # the picture under way goes on past what is free: the last try, after every limit of ours fell short
_limit = None       # what this process's allocator is held to by us, in bytes; None: only by the card
_free = None        # what was free as the picture was planned, this process's own memory included


def lift(on):
    """Whether the next picture is held to no limit of ours. Held to what is free, a picture that needs a little more ends short
    of memory, while Windows would finish it with part of it in the computer's memory: slower, but made."""
    global _lifted
    _lifted = bool(on)
    if not _lifted:
        return
    import sys
    torch = sys.modules.get('torch')
    try:
        if torch is not None and torch.cuda.is_initialized():
            hold(torch, None)
    except (OSError, RuntimeError, AttributeError):
        pass


def lifted():
    return _lifted


def held(limit):
    """Notes a limit set beside ``hold``; None: lifted."""
    global _limit
    _limit = None if limit is None else int(limit)


def shortage():
    """What a picture that ran short was held to, for the service's next try and the report."""
    return {key: value for key, value in dict(limit_bytes=_limit, free_bytes=_free).items() if value is not None}


def ran_short():
    """A picture really ran out of the card on Windows: from now on this process plans with that much less, so that the same
    picture is made with less kept on the card before it is made smaller."""
    global _short_by
    if windows():
        _short_by = min(_short_by + SHORT_STEP, SHORT_MOST)


def _windows_readings(torch):
    """(this process's share of the card from Windows, or None; the whole card's free bytes, or None).

    CUDA's own free memory on Windows is that share less what this process uses: it leaves out what other programs and
    FreeVideo's own other processes hold until the card is already full. NVML counts them."""
    local = reader = None
    try:
        from ..windows_gpu_memory import AdapterMemory
        reader = AdapterMemory()
        local = reader.sample().get('local')
    except (OSError, RuntimeError, AttributeError, ValueError):
        pass
    finally:
        if reader is not None:
            try:
                reader.close()
            except (OSError, RuntimeError):
                pass
    return local, _card_free(torch)


def _card_free(torch):
    from ..gpu_budget import DEVICE_OPEN_SECONDS, open_bounded
    try:
        from ..monitoring import DeviceMemory
        uuid = str(getattr(torch.cuda.get_device_properties(torch.cuda.current_device()), 'uuid', ''))
        if uuid and not uuid.startswith(('GPU-', 'MIG-')):
            uuid = 'GPU-' + uuid
        device = open_bounded(lambda: DeviceMemory(uuid or None), DEVICE_OPEN_SECONDS)
        try:
            memory = device.sample()
            return max(0, memory['total_bytes'] - memory['used_bytes'])
        finally:
            device.close()
    except (OSError, RuntimeError, AttributeError, ValueError):   # a TimeoutError is an OSError
        return None


def idle_free(torch, free=None):
    """The free bytes a model loaded ahead of its use may count with. On Windows not more than the whole card has free: the
    share CUDA reads would let it push what the browser and other programs show out of the card before anything was asked."""
    free = int(torch.cuda.mem_get_info()[0]) if free is None else int(free)
    card = _card_free(torch) if windows() else None
    return free if card is None else min(free, card)


def _own(reserved, local):
    usage = local.get('usage_bytes') if isinstance(local, dict) else None
    return min(reserved, usage) if type(usage) is int and usage >= 0 else reserved


def own(torch):
    """What this process's allocator really has on the card."""
    reserved = int(torch.cuda.memory_reserved())
    return _own(reserved, _windows_readings(torch)[0]) if windows() else reserved


def readings(torch):
    """(what a picture may plan with, the most the allocator may hold or None for the card), in bytes, this process's own
    memory included. The first only decides how much stays on the card; nothing is refused by it, and nothing that can be seen
    in the picture goes by it."""
    global _free
    free, total = (int(value) for value in torch.cuda.mem_get_info())
    reserved = int(torch.cuda.memory_reserved())
    _free = free + reserved
    if not windows():
        return free + reserved, None
    from ..gpu_budget import allocator_ceiling
    local, card_free = _windows_readings(torch)
    ceiling = max(1, allocator_ceiling(total, total, free, reserved, HEADROOM, local)['allocator_limit_bytes'])
    planned = ceiling if card_free is None else min(ceiling, card_free + _own(reserved, local))
    if _lifted:
        # Placed as after every shortage there can be, also in a worker that has seen none: with no limit, what stays on the
        # card beyond the room there is would be moved to and fro all the time.
        return max(0, planned - SHORT_MOST), None
    return max(0, planned - _short_by), ceiling


def room(torch):
    return readings(torch)[0]


def size_room(room, ceiling):
    """What the size references are read at is chosen by. Not the planning room on Windows: what other programs hold, or a
    shortage before, leaves fewer blocks on the card but never reads a reference smaller; a real shortage does that. The
    headroom is in the estimate of each size already."""
    return room if ceiling is None else ceiling + HEADROOM


def hold(torch, limit):
    """Keep this process's allocator within ``limit`` bytes (None: the whole card). Called once the weights are where the
    picture wants them: a limit does not move what is there already. Cached blocks past it go back first."""
    limit = None if _lifted else limit
    held(limit)
    total = torch.cuda.mem_get_info()[1]
    if limit is not None and torch.cuda.memory_reserved() > limit:
        torch.cuda.empty_cache()
    torch.cuda.set_per_process_memory_fraction(1. if limit is None else max(0., min(1., limit / total)))


class Watch:
    """Reads this process's share of the card while a picture is made (Windows; elsewhere it does nothing) and says it in
    rows of its own, so that a picture which stands still, or whose process is ended, leaves the numbers too.

    ``facts()`` gives the figures of the placement (room_bytes, resident_layers)."""

    def __init__(self, send, facts=lambda: {}, reader=None, clock=time.monotonic):
        self.send, self.facts, self.reader, self.clock = send, facts, reader, clock
        self.over = self.most = None
        self.said = self.told = None
        self.stop = threading.Event()
        self.thread = None

    def begin(self):
        """Called from the thread that works on the card, once it does; the reader finds the card by that thread."""
        if self.thread is not None or self.reader is None and not windows():
            return
        try:
            if self.reader is None:
                import torch
                if not torch.cuda.is_initialized():
                    return
                from ..windows_gpu_memory import AdapterMemory
                self.reader = AdapterMemory()
            self.thread = threading.Thread(target=self.run, name='freevideo-image-card', daemon=True)
            self.thread.start()
        except Exception:  # noqa: BLE001 - a reading never stops a picture
            self.thread = self.thread or threading.Thread()

    def read(self):
        sample = self.reader.sample()
        local, other = sample['local'], sample.get('nonlocal') or {}
        over = max(0, local['usage_bytes'] - local['budget_bytes'])
        worse = self.over is None or over > self.over or (other.get('usage_bytes') or 0) > self.most + 2**28
        self.over = max(self.over or 0, over)
        self.most = max(self.most or 0, other.get('usage_bytes') or 0)
        facts = {key: int(value) for key, value in self.facts().items() if key in FIELDS and value is not None}
        now = self.clock()
        if self.stop.is_set():
            return   # the picture is answered: nothing more is said of it
        if not worse and facts == self.told and now - self.said < REPORT_EVERY:
            return
        self.said, self.told = now, facts
        self.send(phase='card', budget_bytes=int(local['budget_bytes']), usage_bytes=int(local['usage_bytes']),
                  over_bytes=int(self.over), nonlocal_bytes=int(self.most), **facts)

    def run(self):
        while not self.stop.is_set():
            try:
                self.read()
            except Exception:  # noqa: BLE001
                return
            self.stop.wait(INTERVAL)

    def end(self):
        self.stop.set()
        if self.thread is not None and self.thread.ident is not None:
            self.thread.join(timeout=2.)
            if self.thread.is_alive():
                return   # still inside the driver: what it reads with is not taken away from it
        reader, self.reader = self.reader, None
        try:
            if reader is not None and hasattr(reader, 'close'):
                reader.close()
        except Exception:  # noqa: BLE001
            pass
