"""What is slow, whether its memory is the reason, and what may be given up for it. Nothing is read or done here: pace.py hands in what Windows says.

Windows does not refuse memory over the budget it leaves a process: it moves part of it out, and every unit of work (a layer, a decoded
clip, a step) then waits for it to come back. Nothing fails, and a video can stand at one percentage for an hour. What may be given up:
  1  over the budget                                   the cache and models nobody uses now: it costs nothing
  2  far over it (after FAR_SECONDS), or SLIGHT times as slow  weights that stay on the card: the same picture, and they are sent again each time
  3  over it and SLOW times as slow                    a smaller way, which may change the picture a little
  4  the same, and nothing is left                     the work stops: it goes on from its last finished step with less, or ends and says so
Work that is far over the budget from its first unit on has nothing to be held against: once 2 has nothing to give, 3 is taken for that alone, 4 never.

Slow within the budget: another program computes on the card, or it is too hot. Memory is not the reason: nothing is done, it is written
down. Work that gets slower from step to step is its own measure after a while: it is held against the same pieces of its fastest step as well
(Kind.drift), for what a person is told and for nothing else. Over the budget but hardly slower is no reason to stop, and nothing here is a forecast: all of it is measured while the work goes on.

The thresholds are from 165 recorded runs on Windows: two that really were moved out were three to five times as slow and 0.3 to 6.4 GiB over,
two that were 0.06 to 0.3 GiB over were not slower, and the shared memory did not move in any of them.
"""
import statistics
import threading
import time

MiB, GiB = 1 << 20, 1 << 30
OVER_BYTES = 32 * MiB           # the driver's counters move by a few MiB between two readings
HARMLESS_BYTES = GiB // 2       # less than this over costs less than reading weights again, unless the work is slower as well
OVER_SECONDS = 5.               # a budget that dips for a moment comes back by itself
FAR_SECONDS = 1.                # far over it, each of these moments costs more than the weights that come back later
SLIGHT, SLOW = 1.5, 3.          # so many times what a unit of its kind usually takes
SLOWER_BY = 10.                 # and so many seconds more, in one unit or in the last ones together
SETTLE, SETTLE_SECONDS = 3, 30.     # units, or seconds, to look at after something was given up; slow units in a row before the work is stopped
STUCK, STUCK_SECONDS = 10., 180.    # one unit that does not end: no place inside it where anything could be given up
LIMIT_SECONDS, LIMIT_UNITS = 300., 10.  # held up for so long, or so many usual units where those are long: no more waiting, on to the next level
KEEP, ACTIONS = 64, 32
TOGETHER, TWICE = 8, 2.        # so many units, held against the same ones of the fastest step; a person is told from so many times on, until they are below SLIGHT


def worth_stopping(units, seconds, lost):
    """Whether `units` more at `seconds` each take clearly longer than what stopping loses: `lost` seconds of work, and a new start."""
    return units * seconds > lost + LIMIT_SECONDS


class Rung:
    """One thing that can be given up, by its level above. `give(over)` does it and returns whether that gave anything: it is asked again until it
    says False; None: not just now."""
    def __init__(self, name, level, give):
        self.name, self.level, self.give, self.gave = name, level, give, False


class Kind:
    """Units that take the same time: those of one stage and kind."""
    def __init__(self):
        self.began = None       # when the unit under way began
        self.waited = 0.        # seconds spent on something else than the card until then
        self.usual = []         # seconds of those within the budget
        self.every = []         # of all
        self.extra, self.row = 0., 0        # seconds more than usual of the slow ones in a row, and how many
        self.place, self.lately = 0, []     # which unit of its step the latest one is, and the seconds of the last TOGETHER
        self.here = {}          # place -> seconds of the unit there in the latest step that was within the budget
        self.best = {}          # place -> the least seconds the TOGETHER that end there took in any step
        self.measures = 0       # units in a row whose time is a measure
        self.more, self.drifts = 0., False  # seconds more than that, and whether a person is told

    def drift(self, took, fresh=False):
        """How many times longer the last units took than the same ones of the fastest step, where that is worth a word, else None. Units of a step differ (one
        has its weights on the card, the next waits for them), so each is held against its own place; the first step counts, it can only be too long a measure.
        `fresh`: nothing is said of this one, nor of those it is added up with: it also compiled, or is a look while something else is waited for."""
        self.lately = (self.lately + [took])[-TOGETHER:]
        self.measures = 0 if fresh else self.measures + 1
        together, best = sum(self.lately), self.best.get(self.place)
        if len(self.lately) < TOGETHER:
            return None
        self.best[self.place] = together if best is None else min(best, together)
        if self.measures < TOGETHER:
            return None
        times = together / max(best, 1e-9) if best is not None else 0.
        self.more = self.more + (together - best) / TOGETHER if times >= TWICE else 0.
        self.drifts = times >= SLIGHT if self.drifts else self.more >= SLOWER_BY
        return times if self.drifts else None

    def normal(self, place=None):
        """Seconds of a usual unit, None where none is known. At a `place` of the step not less than the one there took in the step before: in one step
        some have their weights on the card and others wait several times as long for theirs, each time alike."""
        usual = statistics.median(self.usual) if self.usual else min(self.every) if self.every else None
        return usual if usual is None else max(usual, self.here.get(place, 0.))


class Judge:
    def __init__(self, rungs=(), *, clock=time.monotonic, moves_out=True):
        # moves_out: whether this system moves memory of the card out without a word. Where it does and its budget cannot be read, slow work gives up
        # weights unseen; where it does not, slowness is never memory's.
        self.rungs, self.clock, self.moves_out = sorted(rungs, key=lambda rung: rung.level), clock, moves_out
        self.lock = threading.Lock()
        self.kinds = {}             # (stage, kind) -> Kind
        self.key = None             # of the unit that began last
        self.over = None            # bytes over the budget at the last reading, None where it was not read
        self.used = None            # and all this process had of the card then
        self.over_since = self.far_since = None
        self.held_since = None      # the work has been held up since
        self.settling = self.settled = 0    # units to look at still, and the time when it is enough
        self.slow_row = 0           # slow units in a row, over the budget, since something was given up last
        self.last = None            # seconds of the latest unit
        self.slow = False           # whether the latest one was slow
        self.behind, self.well = {}, 0      # kinds that are slower than they were: {key: so many times}. What a person is told; over after SETTLE units of any that are not
        self.receipt = dict(readings=0, unread=0, over_readings=0, most_over_bytes=0, slow_units=0, slow_within_budget=0, actions=[])

    # --- readings ---------------------------------------------------------------------------------------------------------

    def see(self, row):
        """A reading: {'budget_bytes', 'usage_bytes'} of this process, None where there is none."""
        try:
            budget, usage = row['budget_bytes'], row['usage_bytes']
            good = type(budget) is int and type(usage) is int and budget > 0 and usage >= 0
        except (TypeError, KeyError):
            good = False
        with self.lock:
            now, said = self.clock(), self.receipt
            if not good:
                said['unread'] += 1
                self.over = self.used = self.over_since = self.far_since = None
                return
            said['readings'] += 1
            self.over, self.used = max(0, usage - budget), usage
            said['lowest_budget_bytes'] = min(said.get('lowest_budget_bytes', budget), budget)
            said['most_used_bytes'] = max(said.get('most_used_bytes', 0), usage)
            said['most_over_bytes'] = max(said['most_over_bytes'], self.over)
            self.far_since = (now if self.far_since is None else self.far_since) if self.over >= HARMLESS_BYTES else None
            if self.over < OVER_BYTES:
                self.over_since = None
                return
            said['over_readings'] += 1
            if self.over_since is None:
                self.over_since = now

    def pressed(self):
        """Over the budget, and not for a moment only."""
        return self._since(self.over_since, OVER_SECONDS) or self._since(self.far_since, FAR_SECONDS)

    def _since(self, when, seconds):
        return when is not None and self.clock() - when >= seconds

    def normal(self, key):
        return self.kinds[key].normal() if key in self.kinds else None

    def gave(self):
        """Something was given up: what comes after it counts."""
        self.slow_row = 0
        for one in self.kinds.values():
            one.extra, one.row = 0., 0

    # --- the work ---------------------------------------------------------------------------------------------------------

    def start(self, stage, kind=None, *, waited=0.):
        """A unit of this kind begins. `waited`: seconds spent so far on something else than the card (reading the drive)."""
        self.key = stage, kind
        one = self.kinds.setdefault(self.key, Kind())
        one.began, one.waited = self.clock(), waited

    def leave(self):
        """Nothing is being computed until the next start(): what is done meanwhile is not measured."""
        self.key = None
        for one in self.kinds.values():
            one.began, one.place = None, 0

    def beat(self, stage, kind=None, *, waited=0., fresh=False, then=None):
        """The unit under way is done and the next begins (`then`: its kind, the same where not said). Something may be given up now. Kinds that
        hold one another (the layers of a step, and the step) each have their own time. `fresh`: it also compiled or loaded: it is no measure,
        and not slow, but what is over the budget goes all the same. Returns True where the work should be stopped."""
        now, one = self.clock(), self.kinds.get((stage, kind))
        stop = False
        if one is not None and one.began is not None:
            stop = self._judge((stage, kind), one, max(0., now - one.began - max(0., waited - one.waited)), fresh)
        if one is not None:
            one.began = None
        if kind == 'step':      # its pieces are counted from the first again
            for (of, _), other in self.kinds.items():
                if of == stage and other is not one:
                    other.place = 0
        # What was given up took time of its own.
        self.start(stage, kind if then is None else then, waited=waited)
        return stop

    def _judge(self, key, one, took, fresh):
        one.place += 1
        first = key[0] == 'sample' and key[1] not in (None, 'step') and one.place not in one.here      # not measured there within the budget yet: it may be one that always waits for its weights
        usual, pressed = None if fresh else one.normal(one.place), self.pressed()
        slower = usual is not None and took >= SLOW * usual
        one.extra, one.row = (one.extra + took - usual, one.row + 1) if slower else (0., 0)
        slow = self.slow = slower and one.extra >= SLOWER_BY
        if slow and (pressed or not first):
            self.behind[key] = took / max(usual, 1e-9)
        self.well = 0 if slower else self.well + (usual is not None)
        drift = one.drift(took, fresh)
        if drift:
            self.behind[key] = drift
        if self.well >= SETTLE:
            self.behind = {key: times for key, times in self.behind.items() if self.kinds[key].drifts}
        slight = usual is not None and took >= SLIGHT * usual
        self.last = took
        self.slow_row = one.row if slow and pressed else 0
        if not fresh and (self.over < OVER_BYTES if self.over is not None else not self.moves_out):
            one.here[one.place] = took
        if not fresh:
            one.every = (one.every + [took])[-KEEP:]
        if not fresh and self.over is not None and self.over < OVER_BYTES and not slower:
            one.usual = (one.usual + [took])[-KEEP:]
        if slow:
            self.receipt['slow_units'] += 1
            if self.over is not None and not pressed:
                self.receipt['slow_within_budget'] += 1
        now, blind = self.clock(), self.over is None and self.moves_out
        if not pressed and not (slow and blind):
            self.held_since, self.settling = None, 0
            return False
        if slow and pressed:
            self.held_since = now - took if self.held_since is None else self.held_since
        elif not slower:
            self.held_since = None
        if self._too_long(usual, now):
            self.settling = 0
            self.rungs = [rung for rung in self.rungs if not rung.gave or rung.level == 3]
        if self.settling:
            self.settling -= 1
            if self.settling and now < self.settled:
                return False
            self.settling = 0
        level = 2 if blind else 3 if slow else 2 if slight or self.over >= HARMLESS_BYTES else 1
        if level == 3 and first and (self.over < HARMLESS_BYTES // 2 or any(rung.level == 2 for rung in self.rungs)):
            level = 2       # the picture stays as it is while it may only be a piece that waits, and weights can still go
        if self._give(key, level, took, alone=not one.usual and self._since(self.far_since, OVER_SECONDS)):
            self.settling, self.settled = SETTLE, self.clock() + SETTLE_SECONDS
            self.gave()
            return False
        return self.slow_row >= SETTLE and not first

    def _too_long(self, usual, now):
        return self.held_since is not None and now - self.held_since >= max(LIMIT_SECONDS, LIMIT_UNITS * (usual or 0.))

    def _give(self, key, level, took, alone):
        """What costs nothing and then the next thing that may help, given up. Whether the latter was. `alone`: being over the budget is enough for a smaller way, there is nothing to be held against."""
        for rung in list(self.rungs):
            if rung.level > level and not (alone and rung.level == 3):
                continue
            before = self.over
            gave = rung.give(before or 0)
            if gave:
                rung.gave = True
                if len(self.receipt['actions']) < ACTIONS:
                    self.receipt['actions'].append(dict(given=rung.name, level=rung.level, stage=key[0], unit_seconds=round(took, 3), over_bytes=before,
                                                        **({'freed_bytes': gave} if type(gave) is int else {})))
                if rung.level > 1:
                    return True
            elif gave is not None:
                self.rungs.remove(rung)
        return False

    def under_way(self):
        """Seconds the unit under way has taken so far; 0 where there is none."""
        one = self.kinds.get(self.key)
        began = None if one is None else one.began
        return 0. if began is None else self.clock() - began

    def relieve(self, stage, kind=None):
        """What costs no picture goes now, without waiting whether the budget comes back: for work that is held to it and would end at its next allocation."""
        if self.over is not None and self.over >= OVER_BYTES and self._give((stage, kind), 2, self.last or 0., False):
            self.settling, self.settled = SETTLE, self.clock() + SETTLE_SECONDS
            self.gave()

    def stuck(self):
        """Whether the unit under way does not end although only memory holds it up. Asked from beside the work, which reaches no place
        where it could be told: its process has to be ended."""
        one = self.kinds.get(self.key)
        if one is None or one.began is None or not self.pressed():
            return False
        usual = one.normal()
        return usual is not None and self.clock() - one.began >= max(STUCK_SECONDS, STUCK * usual)
