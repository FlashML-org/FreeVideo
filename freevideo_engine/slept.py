"""How long this computer has been asleep since it started, so that a run can say whether it slept through part of it.

A clock that goes on during sleep, less one that stands still: seconds, or None where the system gives no such pair.
A laptop's connected standby may keep both going; there it reads as no sleep.
"""
import sys
import time

NOTICED = 5.   # seconds; less is the clocks' own difference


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
