"""Work that has no room on the card although it takes the least it can: what is done of it stays, it waits until there is
room, and goes on from there by itself. One way for every model and every kind of work; nobody has to press anything.

    wait = Wait(device, kind)                 one for a video or a run (the kinds are card_room.NAMES), made where its process is
                                              started: no CUDA here, the driver is asked
    wait.again(stage, step, need=, stopped=, said=)
                                              after each stop, once the process has let the card go. `stage` only for a video,
                                              `step`: how far it is where it goes on and does not begin again. One of
        AGAIN       begin again after the steps that are kept
        OURS        nobody else holds the card, and it did not fit three times more: our plan is wrong, and waiting would not help
        TRIES       there was room three times, and it came no further
        CANCELLED   the person stopped it
    wait.who                                  while it waits: 'others' (programs), 'work' (ours, which ends by itself) or None (not known)
    wait.record()                             for the report: fixed words and numbers

`need`: all the bytes of the card the process takes at its least, its own included (on Windows what it has of its budget), None where
that is not known: then it is more than what was free as it stopped. The reading is the one there is for every kind of work
(card_room): idle models of ours count as room, work of ours under way is waited for like another program's.

What is asked for is never a condition to begin: this is only called after it was really tried."""
import math
import time

from .card_room import CONTEXT_BYTES

AGAIN, OURS, TRIES, CANCELLED = 'again', 'ours', 'tries', 'cancelled'
VIDEOS = ('video', 'part')
STAGES = ('prompt', 'sample', 'decode')         # in the order they come: a later one is further on, whatever its step
MOST = 3                            # times there was room and it came no further
EVERY, LOOK = 5., .25               # seconds between two readings; between two looks whether it was stopped
TWICE = 2                           # readings in a row that say there is room: a program that only reloads is not gone
DESKTOP_BYTES = 3 * 2**29           # what a desktop holds of a card at most: a plan that does not fit beside it is wrong
MORE_BYTES = 2**30                  # so much more than was free, where the need is not known
_waits, _aside = set(), set()       # what waits; what only other programs keep from going on
PATIENCE = 600.                     # the need may be thought too high: after this long it is tried all the same, then after twice as long


def aside(begun=False, kinds=VIDEOS):
    """Whether the video under way (with `kinds`: the work of these kinds) has let the card go and only waits for what other programs
    hold: work of ours that needs less may begin meanwhile. One at a time: after each it is read again what is free, so that a long
    line does not keep the video waiting. Where several wait, none of them may be about to go on.
    `begun`: for work that did begin, which goes on as long as the video still waits."""
    waiting = [one for one in tuple(_waits) if one.kind in kinds]
    return bool(waiting) and (begun or all(one in _aside for one in waiting))


def _room(kind, device):
    from .steward import STEWARD
    return STEWARD.room(kind, device)[0]


def _work():
    """Whether other work of ours has the card, as it says itself: what Windows lists names none of it."""
    from .tasks.activity import ACTIVITY
    return ACTIVITY.busy('image', 'vlm', 'audio', yielding=True)


class Wait:
    def __init__(self, device=None, kind='video', *, room=None, clock=time.monotonic, sleep=time.sleep):
        self.kind, self.clock, self.sleep = kind, clock, sleep
        self.room = room or (lambda: _room(kind, device))
        self.best, self.tries = (-1, -1), 0                 # how far it came; how often in a row it came no further
        self.times, self.seconds, self.ended, self.patience = 0, 0., None, PATIENCE
        self.need = self.others = self.who = None
        self.working = False                                # whether other work of ours was under way at the last reading

    def again(self, stage=None, step=0, *, need=None, stopped=lambda: False, said=lambda seconds: None):
        at = (STAGES.index(stage) if stage in STAGES else 0, step if type(step) is int else 0)
        if at > self.best:
            self.best, self.tries, self.patience = at, 0, PATIENCE
        self.tries += 1
        if type(need) not in (int, float) or not math.isfinite(need) or need <= 0:
            need = None
        began = self.clock()
        try:
            self.ended = self._until(need, stopped, said, began)
        finally:
            self.seconds += self.clock() - began
            self.who = None
            _aside.discard(self), _waits.discard(self)
        self.times += self.ended == AGAIN
        return self.ended

    def _until(self, need, stopped, said, began):
        enough, looked, silent = 0, None, None
        while True:
            if stopped():
                return CANCELLED
            now = self.clock()
            if looked is None or now - looked >= EVERY:
                first, looked = looked is None, now
                free, others = self._read()
                if first:
                    alone = others is not None and others < DESKTOP_BYTES
                    if self.tries > MOST:
                        return OURS if alone else TRIES
                    if alone:                       # whoever it was is gone already
                        return AGAIN
                    if free is not None and (need is None or self.tries > 1):      # it was not enough, whatever was said
                        need = max(need or 0, free + MORE_BYTES)
                    self.need = None if need is None else int(need)
                self.others = others
                # Without a reading nothing is known: it is tried after a while without one. On a busy computer a single one
                # may not come in time; that says nothing of the room.
                silent = None if free is not None else now if silent is None else silent
                if free is not None:
                    enough = enough + 1 if others is not None and others < DESKTOP_BYTES or need is not None and free >= need else 0
                if enough >= TWICE or silent is not None and now - silent >= EVERY * 6:
                    return AGAIN
                if now - began >= self.patience:
                    self.patience *= 2
                    self.tries -= 1                 # there was no room: it says nothing of the plan
                    return AGAIN
                (_aside.discard if enough or self.working else _aside.add)(self)
                _waits.add(self)
                if not enough:                      # the second look at room that is there is not worth a word
                    said(now - began)
            self.sleep(LOOK)

    def _read(self):
        """(bytes this video can take, bytes other programs and work of ours under way hold) or (None, None)."""
        room = self.room()
        self.working = _work() or room is not None and any(not row['idle'] and row['name'] not in (self.kind, 'other') for row in room.held)
        if room is None:
            self.who = None
            return None, None
        if room.unknown:                # Windows does not say what a process holds: ours have let go by now and take only what each takes for itself
            self.who = 'others'
            return room.free, max(0, room.used - sum(CONTEXT_BYTES if row['bytes'] is None else row['bytes'] for row in room.held))
        working = sum(row['bytes'] for row in room.held if not row['idle'] and row['name'] != self.kind)
        self.who = 'work' if working > room.others else 'others'
        return room.available(self.kind), room.others + working

    def record(self):
        """{} where it never waited."""
        if self.ended is None:
            return {}
        found = dict(times=self.times, seconds=round(self.seconds, 1), ended=self.ended)
        return dict(found, **{name: value for name, value in dict(needed_bytes=self.need, others_bytes=self.others).items() if value is not None})
