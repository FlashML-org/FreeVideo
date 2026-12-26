"""How long this computer has been asleep since it started, so that a run can say whether it slept through part of it.

A clock that goes on during sleep, less one that stands still: seconds, or None where the system gives no such pair.
A laptop's connected standby may keep both going; there it reads as no sleep.
"""
import sys
import time

NOTICED = 5.   # seconds; less is the clocks' own difference
CLOCK_GOES_ON = sys.platform == 'win32'    # whether time.monotonic and time.perf_counter count the sleep too
LATE = 60.     # the most that counts between two calls of an Awake clock, unless it is given another


def total():
    try:
        if sys.platform == 'win32':
            import ctypes
            kernel = ctypes.windll.kernel32
            kernel.GetTickCount64.restype = ctypes.c_ulonglong
            awake = ctypes.c_ulonglong()
            if not kernel.QueryUnbiasedInterruptTime(ctypes.byref(awake)):
                return None
            return max(0., kernel.GetTickCount64() / 1e3 - awake.value / 1e7)
        if sys.platform == 'darwin':
            return max(0., time.clock_gettime(time.CLOCK_MONOTONIC_RAW) - time.clock_gettime(time.CLOCK_UPTIME_RAW))
        return max(0., time.clock_gettime(time.CLOCK_BOOTTIME) - time.clock_gettime(time.CLOCK_MONOTONIC))
    except (AttributeError, OSError):
        return None


def since(before):
    """Whole seconds asleep since `before` (an earlier `total()`), or None: not asleep, or not known."""
    now = total()
    if before is None or now is None or now - before < NOTICED:
        return None
    return round(now - before)


def in_clock(before):
    """`since(before)` where a time measured with this program's own clocks holds that sleep; None elsewhere."""
    return since(before) if CLOCK_GOES_ON else None


class Awake:
    """Seconds since it was made in which this program could work, for a limit on how long something may take. To be called
    often, from the loop that waits: the computer's sleep is taken off (time.monotonic goes on during it on Windows only),
    and of a longer pause between two calls only `late` counts, since this program stood still then too, as in a laptop's
    connected standby, which `total` may not know."""

    def __init__(self, late=LATE):
        self.late = late
        self.at, self.asleep, self.seconds = time.monotonic(), total(), 0.

    def __call__(self):
        at, asleep = time.monotonic(), total()
        passed = at - self.at
        if asleep is not None and self.asleep is not None and NOTICED <= asleep - self.asleep <= passed + 1.:
            passed -= asleep - self.asleep
        self.seconds += min(max(passed, 0.), self.late)
        self.at, self.asleep = at, asleep
        return self.seconds
