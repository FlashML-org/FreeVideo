"""The video memory Windows really leaves this process while other programs hold the card.

Windows names a process that has just started a budget near the whole card. Once the process holds memory of its own and
other programs keep theirs, the budget falls to what is really there, and everything over it is moved to system memory and
back in every layer. A process that believes the first reading runs several times slower than one that keeps to the second,
and the next process of the same video begins with the first reading again.

So a budget counts here only while this process holds memory itself, only when it stayed well under the first reading for
some seconds, and it goes with the video: from reading the prompt to sampling, and from an attempt to the one after it. It
limits the allocator alone. The placement is planned as before; what then does not fit fails for real and is answered by
the retries there are, each smaller than the one before. Nothing here refuses a video: when the smallest ran out too, it is tried
without this limit, and stopped only where its memory really holds it up (room.pace).

Where no other program takes the card the budget does not fall, no value is made and nothing changes.
"""
from statistics import median
import threading
import time

MiB, GiB = 1 << 20, 1 << 30
# A reading counts while this process holds at least this much, and is low when it is this far under the first one.
OWN_BYTES, DROP_BYTES = GiB, GiB
# Low for this long without a break: a budget that dips for a moment is not what Windows leaves.
SUSTAIN_SECONDS = 5.
# Fewer readings than this say nothing, nor do two with a longer pause between them than this; and of five one may be high.
LEAST_READINGS, LONGEST_GAP, LOW_PER_HIGH = 5, 60., 4
# Kept free under a held budget. The usual growth reserve is for a budget that may still fall; this one already has.
RESERVE_BYTES = 64 * MiB
# A pass a little over its budget is left alone: a narrower placement costs more than the little that is moved.
HARMLESS_BYTES = 512 * MiB
# A step is slow for its budget when it takes this many times what the same step took on this computer before.
SLOW_FACTOR = 2.
# The card has room again when what other programs leave exceeds the held budget by this much.
RETURNED_BYTES = GiB
READINGS = 2048


def _bytes(value):
    return value if type(value) is int and value >= 0 else None


def _reading(local):
    if not isinstance(local, dict):
        return None
    budget, usage = _bytes(local.get('budget_bytes')), _bytes(local.get('usage_bytes'))
    return (budget, usage) if budget and usage is not None else None


class Readings:
    """Collects one process's readings; `value` is what they say, or None."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.first = 0          # the largest budget seen: what Windows names while it can
        self.low = []           # (time, budget, usage, held outside the allocator) of the running stretch
        self.high, self.high_since = 0, None    # readings within it that were not low
        self.value = None
        self.lock = threading.Lock()

    def forget(self):
        with self.lock:
            self.low, self.high, self.high_since, self.value = [], 0, None, None

    def add(self, local, reserved=0):
        found = _reading(local)
        if found is None:
            return self.value
        budget, usage = found
        now = self.clock()
        with self.lock:
            self.first = max(self.first, budget)
            if usage < OWN_BYTES:
                return self.value       # says what Windows would name a process that holds nothing
            if budget > self.first - DROP_BYTES:
                # One high reading among many low ones does not end the stretch.
                self.high += 1
                self.high_since = now if self.high_since is None else self.high_since
                if now - self.high_since >= SUSTAIN_SECONDS or LOW_PER_HIGH * self.high > len(self.low):
                    self.low, self.high, self.value = [], 0, None
                return self.value
            self.high_since = None
            if self.low and now - self.low[-1][0] > LONGEST_GAP:
                self.low, self.high, self.value = [], 0, None
            self.low.append((now, budget, usage, max(0, usage - reserved)))
            del self.low[:-READINGS]
            seconds = now - self.low[0][0]
            if seconds >= SUSTAIN_SECONDS and len(self.low) >= LEAST_READINGS:
                rows = self.low
                self.value = dict(budget_bytes=int(median(row[1] for row in rows)), first_budget_bytes=self.first,
                                  usage_bytes=int(median(row[2] for row in rows)),
                                  native_bytes=int(median(row[3] for row in rows)),
                                  seconds=round(seconds, 1), readings=len(rows),
                                  over_readings=sum(row[2] > row[1] for row in rows))
            return self.value


class Sampler:
    """Reads the budget on a thread of its own while the prompt is read."""

    def __init__(self, reader, reserved, interval=.5, clock=time.monotonic):
        self.reader, self.reserved, self.interval = reader, reserved, interval
        self.readings = Readings(clock)
        self.stop = threading.Event()
        self.thread, self.patience = None, 5.

    def read(self):
        try:
            self.readings.add(self.reader.sample().get('local'), self.reserved())
        except (OSError, RuntimeError, AttributeError, KeyError, ValueError):
            pass

    def start(self):
        if self.reader is not None and self.thread is None:
            self.read()
            self.thread = threading.Thread(target=self._run, name='freevideo-held-budget', daemon=True)
            self.thread.start()
        return self

    def _run(self):
        while not self.stop.wait(self.interval):
            self.read()

    def close(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join(self.patience)     # a driver call that does not return must not hold the video
            if self.thread.is_alive():
                return self.readings.value
            self.thread = None
        return self.readings.value


def valid(value):
    """A held budget as a request carries it, or None."""
    if not isinstance(value, dict) or not _bytes(value.get('budget_bytes')) or _bytes(value.get('native_bytes')) is None:
        return None
    return value


def room(held):
    """The budget to keep to. While only the prompt was read it is not known whether sampling is over it by much: a value
    from there leaves the harmless part, and a pass that needs more than that runs out at once instead of crawling."""
    return held['budget_bytes'] + (HARMLESS_BYTES if held.get('stage') == 'prompt' else 0)


def allowance(held, native=0):
    """Bytes the allocator may hold under `held`: what the driver itself takes is not the allocator's."""
    return max(0, room(held) - max(native, held['native_bytes']) - RESERVE_BYTES)


def returned(held, card_free, usage):
    """Whether other programs left the card meanwhile: Windows names a process without memory a high budget either way.

    Only a process within the budget can say so: over it, part of what other programs hold has been moved out."""
    if _bytes(card_free) is None or _bytes(usage) is None or usage > held['budget_bytes']:
        return False
    return card_free + usage >= held['budget_bytes'] + RETURNED_BYTES


def slow(seconds, usual):
    """Whether a step was slow, or None where this computer has not made one like it."""
    if not usual or not seconds:
        return None
    return seconds >= SLOW_FACTOR * usual


def harmless(held, over_bytes, slowed):
    """Whether the pass stays as it is although it is `over_bytes` over: being over does not always cost time, and a
    narrower placement always does. Measured where this computer has made such a step before, else by the size."""
    if slowed is not None:
        return not slowed
    return over_bytes < HARMLESS_BYTES or 2 * held.get('over_readings', 0) < held.get('readings', 0)


def capped(metrics):
    """Whether the attempt these metrics belong to was held under what Windows named it."""
    device = metrics.get('device_memory') if isinstance(metrics, dict) else None
    row = device.get('held_budget') if isinstance(device, dict) else None
    return bool(isinstance(row, dict) and row.get('applied'))


def carried(attempts, prompt=None):
    """The held budget for the attempt about to start: what the newest attempt before it measured, else what reading the
    prompt did. None from the try without it on, and where an attempt found that keeping to it does not pay."""
    attempts = attempts or []
    for decision in (row.get('decision') or {} for row in attempts):
        if decision.get('held_lifted') or decision.get('oom_rescue') and not decision.get('held_kept'):
            return None
    for row in reversed(attempts):
        found = ((row.get('metrics') or {}).get('device_memory') or {}).get('held_budget')
        if not isinstance(found, dict):
            continue
        if found.get('lifted') or found.get('reason') == 'returned' and not found.get('observed'):
            return None
        value = valid(found.get('observed')) or valid(found.get('given'))
        if value is not None:
            # An attempt that ran out under it has the exact limit next, whatever stage the value came from.
            value = {key: item for key, item in value.items() if key != 'stage'}
            over = found.get('over_step') or (found.get('given') or {}).get('over_step')
            return dict(value, over_step=over) if isinstance(over, dict) else value
    value = valid(prompt)
    return None if value is None else dict(value, stage='prompt')
