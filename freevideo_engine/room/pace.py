"""Whether the work goes on as it did, and what is done where it does not.

guard() says what the work can do about it, beat() is called after every small piece of it, by the thread that computes: everything is done in there and
nowhere else, for another thread would meet the weights on their way. The order, each step only where the one before did not help:
  1. the allocator's cache, and idle(bytes): models nobody uses now. It costs nothing;
  2. give(bytes): weights that stay on the card. The picture is the same to the bit, and they are sent again each time. All the while the limit follows what
     there is, down and up, so that what does not fit is an error and is made in smaller pieces. Work that is held to it gives at once: the limit comes down
     to what it has, and its next allocation, however small, would be that error while gigabytes of weights wait for their turn;
  3. smaller(): the next smaller way, which may change the picture a little. False: there is none;
  4. keep(): the steps that are done are on the disk; Stopped is raised, and the same request goes on after them.
When each is taken says judge.py: 2 far over the budget, 3 and 4 over it and three times slower than the same work was before. One piece that does not end at all
reaches no beat(): watch() tells the process around it.

A model whose way of giving up is a longer one (step_pressure) asks judge.Judge itself, and says at_work(it) for watch()."""
import contextlib
import os
import threading
import time

from . import budget
from .judge import HARMLESS_BYTES, Judge, Rung, worth_stopping

EVERY = .05            # seconds between two readings: a piece that takes less is not worth one of its own
LONG = 30.              # seconds one piece is under way before anything beside it reads the card
REST = 2.               # seconds until weights are asked for again where there were none to give
_working = []           # the judges of what this process computes now, the inner one last
_thread = threading.local()      # .now: this thread's guards, the inner one last. What is computed beside it on another thread has its own


class Stopped(RuntimeError):
    """Every way was tried and it is still many times slower than it was: what is done is kept."""
    def __init__(self, stage, seconds, usual, over_bytes, used_bytes=None):
        super().__init__('Other programs hold so much of the card that this had to wait for its own memory: %s, %.1f s where %.1f s are usual, %.2f GiB over the '
                         'budget' % (stage, seconds, usual or 0., (over_bytes or 0) / 2**30))
        self.record = dict(stage=stage, unit_seconds=round(seconds, 3), usual_seconds=None if usual is None else round(usual, 3), over_bytes=over_bytes,
                           **({} if used_bytes is None else dict(used_bytes=used_bytes)))


class Guard:
    def __init__(self, give=None, smaller=None, keep=None, device=None, clock=time.monotonic, idle=None):
        self.keep, self.device, self.clock = keep, device, clock
        self.last, self.done, self.gave, self.unit = None, [], 0, None
        self.give, self.none = give is not None, None       # whether weights may go at all, and when there were none to give
        rungs = [Rung('cache', 1, lambda over: self._freed('cache', self._cache()))]
        for name, level, way in (('idle', 1, idle), ('give', 2, give)):
            if way is not None:
                rungs.append(Rung(name, level, self._asked(name, way)))
        if smaller is not None:
            rungs.append(Rung('smaller', 3, lambda over: bool(smaller()) and self._note('smaller')))
        self.judge = Judge(rungs, clock=lambda: self.clock(), moves_out=os.name == 'nt')

    def _note(self, did, **more):
        self.done.append(dict(stage=self.unit[0], unit=self.unit[1], did=did, **more))
        return True

    def _freed(self, did, size):
        """None where there is nothing just now: a cache fills again, and weights that are on their way can go later."""
        if size:
            self.gave += size
            self._note(did, bytes=int(size))
        return int(size) or None

    def _cache(self):
        held = budget.reserved(self.device)
        budget.empty(self.device)
        return max(0, held - budget.reserved(self.device))

    def _asked(self, name, way):
        empty = None

        def ask(over):
            nonlocal empty
            if empty is not None and self.clock() - empty < REST:
                return None
            # Down to where the limit will be, which is less than the budget by what is left free of it.
            size = way(over + budget.spare(self.device) if name == 'give' else over) or 0
            empty = None if size else self.clock()
            if name == 'give':
                self.none = empty
            return self._freed(name, size)
        return ask

    def _until_it_goes(self, said):
        """Bytes more than it has that the work may take while weights can still go: it ends over the budget by less than what is harmless, and then they do."""
        if not self.give or self.none is not None or not said:
            return 0
        local = said['local']
        return max(0, HARMLESS_BYTES - budget.spare(self.device) - (local['usage_bytes'] - local['budget_bytes']))

    def beat(self, stage, unit, kind='', *, waited=0., fresh=False, left=None, lost=0.):
        now, self.unit = self.clock(), (stage, unit)
        look = self.last is None or now - self.last >= EVERY
        if look:
            self.last, said = now, budget.read(self.device)
            if said:
                budget.look(self.device, said)
            self.judge.see(said['local'] if said else None)
        gave, held = len(self.done), budget.held(self.device)
        if look and held and self.give and (self.none is None or now - self.none >= REST):
            self.judge.relieve(stage, kind)
        stop = self.judge.beat(stage, kind, waited=waited, fresh=fresh)
        if held and (look or len(self.done) > gave):
            # Down with what there is, and up again: but not below what it has now. Something goes first, and until then it only takes no more, or little.
            said = said if len(self.done) == gave else budget.read(self.device)
            budget.hold(self.device, said=said, least=budget.reserved(self.device) + self._until_it_goes(said))
        seconds = self.judge.last
        if not stop or left is not None and not worth_stopping(left, seconds, lost):
            return
        if self.keep is not None:
            self.keep()
        self._note('stop')
        raise Stopped(stage, seconds, self.judge.normal((stage, kind)), self.judge.over)


def slowed():
    """Whether this thread's work is clearly slower than it was, for whatever reason: worth a word to who waits."""
    return bool(watched() and _thread.now[-1].judge.behind)


def watched():
    """Whether this thread has a guard: what a measure of the time costs is only paid where one is asked for."""
    return bool(getattr(_thread, 'now', None))


@contextlib.contextmanager
def guard(give=None, smaller=None, keep=None, device=None, idle=None):
    """idle(bytes): models nobody uses now go, give(bytes): weights of the one at work, -> bytes given back; smaller() -> whether there was a smaller way and it is taken from now on; keep(): the step that is done is written down."""
    one = Guard(give, smaller, keep, device, idle=idle)
    if not hasattr(_thread, 'now'):
        _thread.now = []
    _thread.now.append(one)
    try:
        with at_work(one.judge):
            yield one
    finally:
        _thread.now.remove(one)
        one.judge.rungs = []        # what it could have asked holds the models, and is held by them: they would stay until Python looks for circles


def beat(stage, unit, kind='', *, waited=0., fresh=False, left=None, lost=0.):
    """`stage`: 'encode', 'sample', 'decode' ... ; `unit`: the number of the piece; `kind`: pieces of one kind take the same time ('layer', 'tile', 'step', 'frame').
    `waited`: seconds spent so far on reading the drive; `fresh`: this piece also compiled or loaded, and is no measure; `left`: how many such pieces are still to
    come, where that is known: what is nearly done is finished; `lost`: seconds of work that stopping throws away. Microseconds where nothing is wrong, nothing at all without a guard. May raise Stopped."""
    if watched():
        _thread.now[-1].beat(stage, unit, kind, waited=waited, fresh=fresh, left=left, lost=lost)


@contextlib.contextmanager
def at_work(judge):
    """What `judge` looks at is computed now, for watch(None, ...)."""
    _working.append(judge)
    try:
        yield judge
    finally:
        _working.remove(judge)


@contextlib.contextmanager
def watch(judge, stuck, seconds=1., read=None):
    """Beside the work: reads Windows' budget and calls stuck() once where one piece does not end although only memory holds it up. It touches neither the card
    nor the weights: stuck() is to end the process. `judge` None: whatever is at work (at_work), stuck(judge) is told which; then nothing is read before a
    piece is LONG under way, so that work that goes on never meets it, and nothing runs where the system does not move the card's memory out."""
    over, every = threading.Event(), judge is None
    if every and read is None and os.name != 'nt':
        yield None
        return
    read = read or (lambda: (budget.read() or {}).get('local'))

    def run():
        while not over.wait(seconds):
            for one in _working[:] if every else (judge,):
                if every and one.under_way() < LONG:
                    continue
                one.see(read())
                if one.stuck():
                    stuck(one) if every else stuck()
                    return
    thread = threading.Thread(target=run, name='freevideo-pace', daemon=True)
    thread.start()
    try:
        yield thread
    finally:
        over.set()
        thread.join(5.)     # a driver call that does not return must not hold the video
