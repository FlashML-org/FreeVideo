"""React inside a sampling step when Windows cuts this process's video-memory budget.

Windows moves a process's video memory to system memory while the process
stays over the budget the driver gives it, and every layer then waits for that
memory to come back. The budget was only read between steps, so a cut that
arrived inside a step slowed the whole step several times over: one step took
ten times as long as its neighbours.

Between layers this reads the budget and how long the layer just finished
took. When the pass is over its budget and held up, it first releases what the
pass does not need (idle models), then halves the attention head group for the
layers that follow, down to MIN_HEAD. Between steps the planned group returns,
once per pass, when every read of two whole steps left room for what the pass
held with it.

Being over the budget does not always cost time, and a pass that is slow from
its first layer has nothing to be compared with. There the narrower group is
tried on a few layers, and stays only where they are faster.

While the budget covers the pass nothing changes: the hooks read two counters
and a clock, no tensor is written and the installed forwards stay as they
were, so outputs are bit-identical. A pass that was narrowed computes its
remaining layers with the narrower group, which rounds differently: the same
seed then gives a slightly different video, as it does on a card whose plan
takes the narrower group from the start.

A wider group that is new for the size of the pass (group_trial) is given up
sooner: where the pass stays over its budget with it, slow or not, and where a
step takes longer than the narrower group took on this computer before.
"""
from collections import deque
from contextlib import ExitStack, contextmanager
import gc
import json
from statistics import median
import time

from .room.judge import FAR_SECONDS, HARMLESS_BYTES, Judge, OVER_SECONDS, SETTLE, SLIGHT, SLOW, SLOWER_BY, worth_stopping
from .group_trial import GIVEN_UP
from .room.pace import Stopped, at_work

MiB, GiB = 1 << 20, 1 << 30
# Readings within this of the budget are not over it: the driver's counters
# and the allocator's pool move by a few MiB between two reads.
OVER_BYTES = 32 * MiB
# A layer is held up when it took this many times as long as the fastest layer
# of its kind in the pass, and at least this much longer. Layers of a kind
# compute the same: with sparse attention some layers of a step read every row
# and take several times as long as the others. What a layer waited for its
# weights from the drive is taken off first.
SLOW_FACTOR, SLOW_SECONDS = 3., 5.
# In the first step with a group the fastest layer may be a slow one too. There
# a layer counts when the pass is over its budget by this much and the layer
# took at least SLOW_SECONDS: a layer of a fitting pass takes a fraction of that.
CUT_BYTES = GiB
# Time spent in held-up layers before anything is done, and again before the
# next measure: a budget that dips for a few seconds comes back by itself.
SUSTAIN_SECONDS = 15.
# The planned group returns when the budget stayed this far above what the
# pass used with it, at every read of this many whole steps. Between two steps
# the card is nearly empty and the budget high: such a reading never counts.
RESTORE_BYTES, RESTORE_STEPS = 256 * MiB, 2
# Two heads take about a third longer than four where the card holds both, and
# save 0.85 GB at 85,000 rows: worth it only for a pass that is slowed down more.
MIN_HEAD = 2
# Without a layer known to be fast, this many layers in a row that are over the
# budget and take SLOW_SECONDS have the narrower group tried: on one layer that
# compiles it and TRY_LAYERS that count. It stays where they are faster by
# TRY_GAIN; where not, it is tried again once layers take TRY_AGAIN times as long.
# Layer times jump: found faster on two layers, it is compared again after TRY_SURE.
TRY_AFTER, TRY_LAYERS, TRY_SURE, TRY_GAIN, TRY_AGAIN = 3, 2, 10, 1.05, 1.5
# After the planned group came back, this many layers in a row over the budget
# take it away again: the budget read beside a narrower group is higher than the
# one beside the planned group. Layers of SLOW_SECONDS are judged by their time.
AGAIN_LAYERS = 5
# Taken off beside what is over the budget, so that the next reading is not over it again.
GIVE_MORE = 256 * MiB
# A whole step: over the budget at this share of its reads, and this many times
# as long as its fastest layer says.
STEP_OVER, STEP_SLOW = .5, 2.
# Its steps have to be no slower than the narrower group's by this much: two
# videos of one size differ by a few percent.
SLOWER = 1.05


def emit_event(event):
    print(json.dumps(event), flush=True)


def drive_seconds(offloader):
    """Seconds the pass has waited so far for weights to be read. Read ahead on another thread, only the wait counts."""
    if getattr(offloader, 'prefetch', False):
        return offloader.prefetch_wait_seconds
    if getattr(offloader, 'host_prefetch', False):
        return offloader.host_prefetch_wait_seconds
    return sum(row[1] for row in getattr(offloader, 'transfers', ()))


class LayerWatch:
    """One pass's reaction to a budget cut. `source` supplies the readings:

    local()   -> {'budget_bytes', 'usage_bytes'} for this process, or None
    release() -> bytes freed by dropping idle models (may be 0)
    limit()   -> the allocator's current ceiling in bytes, or None
    held()    -> bytes the allocator holds

    The sampler sets `waited`, the seconds this pass has waited for weights from
    the drive so far, `steps`, the number of steps it runs, and `kind(layer)`.
    A pass that ended with a narrower group, and without room for the planned one,
    says so in `source.narrowed`: the next pass of the video, whose picture is
    larger, starts with that group. `source.step_seconds` is what the latest step took.
    `trial` is group_trial.planned() where the planned group is new for this
    size, with `four_head_seconds` where this computer has made such videos.
    """
    def __init__(self, engine, source, *, clock=time.monotonic, emit=emit_event, pass_cache=None, trial=None):
        self.engine, self.source, self.clock, self.emit = engine, source, clock, emit
        self.pass_cache = pass_cache   # the pass's cache record, shared with the sampler
        self.planned = engine.config.get('head_chunk')
        self.groups = []           # an open context for each time the group was halved
        self.waited, self.steps = None, None
        self.give_back = None      # set by the sampler: takes so many bytes of the pass's cached layers off the card
        self.give_planned = None   # set by the sampler: the same of the blocks planned to stay there, for the layer it is before
        self.all_given = True      # no layer is left to take off
        self.given_at = 0          # over_layers when some were taken off last
        self.count = None          # layers of a step
        self.judged = Judge(clock=clock)
        self.kind = lambda layer: None    # set by the sampler where layers of a step differ
        self.best = {}             # kind -> seconds of the pass's fastest layer of it
        self.current = []          # (kind, seconds) of the running step's layers
        self.recent = deque(maxlen=8)       # seconds of the latest ones, across steps
        self.entered = None        # (layer, time, waited) of the layer being dispatched
        self.pressed = 0.          # seconds of held-up layers since the last measure
        self.slow = deque(maxlen=TRY_AFTER)  # seconds of the latest layers, all over the budget, slow and of one kind
        self.slow_kind = None
        self.over_layers = 0       # the latest layers that were over the budget
        self.trying = None         # the narrower group being tried: seconds before, seconds since
        self.vain = {}             # kind -> seconds a layer took where trying it brought nothing
        self.whole_steps = 0       # steps completed since the group last changed
        self.released = False
        self.exhausted = False
        self.wide_usage = 0        # most this process held with the planned group
        self.wide_peak = 0         # allocator peaks with the planned group, kept across the reset
        self.wide_cache = 0        # largest cache the pass held before its first narrowing
        self.boundary = False      # a step just ended
        self.ended = deque(maxlen=RESTORE_STEPS)     # readings of the latest steps with this group
        self.rooms = deque(maxlen=RESTORE_STEPS)     # room_bytes of the latest steps, with any group
        self.pass_allocated = 0    # allocator peaks of the whole pass, kept across every reset
        self.pass_reserved = 0
        self.reset_workspace = False
        self.restored = False      # the planned group came back once in this pass
        self.step = 1
        self.receipt = dict(planned_head_chunk=self.planned, polls=0, unread=0, over_polls=0,
                            held_up_layers=0, actions=[], steps=[])
        self.trial = None
        if trial is not None:
            # In the video's record: the group, what it was held against and what came of it.
            self.trial = self.receipt['trial'] = dict(head_chunk=self.planned, four_head_seconds=trial.get('four_head_seconds'),
                                                      step_seconds=[],
                                                      result='four_from_start' if trial.get('four_from_start') else 'kept')
        self.freed = False         # idle models were released in the running step: what comes after it counts
        self.over_seconds = 0.     # the running stretch of layers over the budget
        self.begin()

    def start(self):
        """The group an earlier pass of this video ended with, before the first layer of this one."""
        head = getattr(self.source, 'narrowed', None)
        while type(head) is int and self.can_narrow() and self.engine.config['head_chunk'] > head:
            self.narrow(0, None, None, earlier_pass=True)
            self.restored = True        # what the planned group holds is not known here: it does not come back

    def begin(self):
        """Nothing of the running step has been read yet."""
        self.started = None        # when its layer 1 was dispatched
        self.mixed = False         # the group changed since then
        self.reads = dict(polls=0, unread=0, over_polls=0, low_budget_bytes=None, high_budget_bytes=None,
                          usage_bytes=None, room_bytes=None)

    def read(self):
        try:
            sample = self.source.local()
        except (OSError, RuntimeError, AttributeError, ValueError):
            sample = None
        if (not isinstance(sample, dict) or type(sample.get('budget_bytes')) is not int
                or type(sample.get('usage_bytes')) is not int or sample['budget_bytes'] <= 0):
            self.receipt['unread'] += 1
            return None
        self.receipt['polls'] += 1
        return sample

    def drive_seconds(self):
        try:
            return float(self.waited()) if self.waited is not None else 0.
        except (AttributeError, TypeError, ValueError, RuntimeError):
            return 0.

    def nothing_left(self):
        """Whether everything this pass can give up inside a step was given up."""
        return self.released and self.all_given and self.trying is None and (not self.can_narrow() or bool(self.vain))

    def worth_stopping(self, index):
        """Whether the rest of the pass at its present speed takes clearly longer than what stopping loses: this step so far, and a new
        start. Where that is not known, it is."""
        if self.count is None or self.steps is None:
            return True
        layers = self.count - index + 1 + self.count * max(0, self.steps - self.step)
        return worth_stopping(layers, self.judged.last, self.clock() - self.started)

    def pace(self):
        """What a person is told while the layers take many times what they did, for whatever reason: the seconds the rest of this pass takes at
        the present speed, and how many times slower it is. None otherwise."""
        behind = self.judged.behind
        if not behind or self.count is None or self.steps is None or not self.recent:
            return None
        layers = self.count - (self.entered[0] if self.entered else 1) + 1 + self.count * max(0, self.steps - self.step)
        return dict(seconds=round(layers * sum(self.recent) / len(self.recent), 1), times=round(median(behind.values()), 2))

    def take_off(self, index, sample, took):
        """Cached layers go for what is over the budget, and where none is left those planned to stay on the card. Whether any did."""
        over, action, freed = sample['usage_bytes'] - sample['budget_bytes'], 'cached_layers_off', 0
        if self.give_back is not None:
            freed = self.give_back(over + GIVE_MORE)
        if freed == 0 and self.give_planned is not None:
            action, freed = 'planned_layers_off', self.give_planned(over + GIVE_MORE, index - 1)
        self.all_given = freed == 0
        if not freed:
            return False
        self.empty()
        self.given_at = self.over_layers
        self.slow.clear()
        self.record(action, index, sample, freed_bytes=freed, layer_seconds=took)
        return True

    def note(self, sample):
        """What the running step's record keeps of a reading."""
        budget, usage, reads = sample['budget_bytes'], sample['usage_bytes'], self.reads
        reads['polls'] += 1
        for name, value, pick in (('low_budget_bytes', budget, min), ('high_budget_bytes', budget, max), ('usage_bytes', usage, max)):
            reads[name] = value if reads[name] is None else pick(reads[name], value)
        try:
            # What the allocator may hold while the budget is this low: the rest of the usage is not its own.
            room = budget - max(0, usage - self.source.held())
        except (OSError, RuntimeError, AttributeError, ValueError, TypeError):
            return
        reads['room_bytes'] = room if reads['room_bytes'] is None else min(reads['room_bytes'], room)

    def enter(self, index):
        """Before layer `index` (1-based) is dispatched."""
        now, waited = self.clock(), self.drive_seconds()
        took = None
        if self.entered is not None and self.entered[0] == index - 1:
            took = max(0., now - self.entered[1] - (waited - self.entered[2]))
        self.entered = (index, now, waited)
        if index == 1:
            self.started = now
        # The pass's first layer also compiles, and so does the first with another group.
        compiled = took is not None and (self.step == 1 and index == 2 or self.trying is not None and self.trying['skip'])
        kind = self.kind(index - 1) if took is not None else None
        best = self.best.get(kind)
        if took is not None and not compiled:
            self.current.append((kind, took))
            self.recent.append(took)
            self.best[kind] = took if best is None else min(best, took)
        sample = self.read()
        self.judged.see(sample)
        if index == 1:
            self.judged.start('sample', self.kind(1), waited=waited)
        elif self.judged.beat('sample', self.kind(index - 1), waited=waited, fresh=bool(compiled), then=self.kind(index)) and self.nothing_left() and self.worth_stopping(index):
            self.stop(index, sample, self.judged.last, self.judged.normal(('sample', self.kind(index - 1))))
        if sample is None:
            self.pressed, self.over_seconds, self.over_layers = 0., 0., 0
            self.slow.clear()
            self.reads['unread'] += 1
            return
        self.note(sample)
        budget, usage = sample['budget_bytes'], sample['usage_bytes']
        if not self.groups:
            self.wide_usage = max(self.wide_usage, usage)
        over = usage - budget
        if over >= OVER_BYTES:
            self.receipt['over_polls'] += 1
            self.reads['over_polls'] += 1
        if self.trying is not None and took is not None:
            early = len(self.trying['since']) < TRY_LAYERS
            if self.trying['skip'] or kind == self.trying['kind']:
                self.tried(index, sample, took)
            if early:
                return
        if over < OVER_BYTES or took is None:
            self.pressed = 0.
            if over < OVER_BYTES:
                self.over_seconds, self.over_layers, self.given_at = 0., 0, 0
                self.slow.clear()
            return
        self.over_seconds += took
        self.over_layers += 1
        if self.restored and not self.groups and took < SLOW_SECONDS and self.over_layers >= AGAIN_LAYERS and self.can_narrow():
            self.narrow(index, sample, took, again=True)
            return
        if self.new_group() and not self.freed and self.over_seconds >= SUSTAIN_SECONDS and self.over_layers >= AGAIN_LAYERS:
            if not self.let_go(index, sample, took):
                self.take_back('over_budget', index, sample, took)
            return
        usual = self.judged.normal(('sample', kind))
        slight = usual is not None and not compiled and took >= SLIGHT * usual
        far = over >= HARMLESS_BYTES
        if self.over_seconds >= (FAR_SECONDS if far else OVER_SECONDS) and self.over_layers >= 2:      # found over at both ends of a layer
            if self.let_go(index, sample, took):        # costs nothing
                return
            if ((far or slight) and not self.all_given and self.over_layers >= (self.given_at + SETTLE if self.given_at else 1)
                    and self.take_off(index, sample, took)):
                return
        if not compiled:
            if took < SLOW_SECONDS or kind != self.slow_kind:
                self.slow.clear()
            if took >= SLOW_SECONDS:
                self.slow.append(took)
                self.slow_kind = kind
        held_up = (best is not None and took >= max(SLOW_FACTOR * best, best + SLOW_SECONDS)
                   or not self.whole_steps and over >= CUT_BYTES and took >= SLOW_SECONDS)
        if held_up:
            self.receipt['held_up_layers'] += 1
            self.pressed += took
            if self.pressed >= SUSTAIN_SECONDS:
                self.pressed = 0.
                self.act(index, sample, took)
            return
        self.pressed = 0.
        # A new wider group is not tried but given up: that takes AGAIN_LAYERS, as above.
        enough = not self.new_group() or self.over_layers >= AGAIN_LAYERS
        if (len(self.slow) == TRY_AFTER and enough and self.trying is None and self.can_narrow()
                and median(self.slow) >= TRY_AGAIN * self.vain.get(kind, 0.)):
            self.act(index, sample, median(self.slow), attempt=True)

    def stop(self, index, sample, seconds, usual):
        """Nothing is left to give up, and the card's memory still holds this pass up: it goes on from its last whole step with less on
        the card, in another attempt, or ends with what it has."""
        over = sample['usage_bytes'] - sample['budget_bytes'] if sample else None
        self.record('stop', index, sample, seconds=round(seconds, 3), usual_seconds=None if usual is None else round(usual, 3))
        error = Stopped('sampling', seconds, usual, over, sample['usage_bytes'] if sample else None)
        if self.trial is not None and self.trial['result'] in GIVEN_UP:
            error.record['trial'] = self.trial['result']    # this pass leaves no record of its own (group_trial)
        raise error

    def record(self, action, index, sample, **fields):
        row = dict(action=action, step=self.step, layer=index,
                   budget_bytes=sample['budget_bytes'] if sample else None,
                   usage_bytes=sample['usage_bytes'] if sample else None, **fields)
        if action not in ('nothing_left', 'undo', 'stop'):
            self.judged.gave()
        if len(self.receipt['actions']) < 32:
            self.receipt['actions'].append(row)
        self.emit(dict(event='step_pressure', **row))

    def can_narrow(self):
        head = self.engine.config.get('head_chunk')
        return bool(self.engine.config.get('inference_kernels')) and type(head) is int and head // 2 >= MIN_HEAD

    def let_go(self, index, sample, took):
        """Release the idle models, once per pass; whether that gave memory back."""
        if self.released:
            return False
        self.released = True
        try:
            freed = int(self.source.release() or 0)
        except (OSError, RuntimeError, AttributeError, ValueError):
            freed = 0
        if freed <= 0:
            return False
        self.freed = True
        self.slow.clear()
        self.record('release_idle', index, sample, freed_bytes=freed, layer_seconds=took)
        return True

    def act(self, index, sample, took, attempt=False):
        if self.let_go(index, sample, took) or self.take_off(index, sample, took):
            return
        if self.new_group():
            # Slow over its budget also without the idle models: not tried but given up, for the next video too.
            self.take_back('over_budget', index, sample, took)
        elif attempt:
            reserved, reset, kind = self.engine.device_backend.max_memory_reserved(), self.reset_workspace, self.slow_kind
            workspace = max(0, reserved - (self.pass_cache or {}).get('peak_cache_bytes', 0))
            self.narrow(index, sample, took, attempt=True)
            self.trying = dict(before=took, since=[], skip=True, reset=reset, kind=kind, workspace=workspace)
        else:
            self.narrow(index, sample, took)

    def tried(self, index, sample, took):
        """The narrower group stays where the layers after it are faster than those before it: two of them, then ten."""
        trying = self.trying
        if trying['skip']:
            trying['skip'] = False
            return
        trying['since'].append(took)
        if len(trying['since']) in (TRY_LAYERS, TRY_SURE):
            self.decide(index, sample)

    def decide(self, index, sample):
        trying = self.trying
        since = sum(trying['since']) / len(trying['since']) if trying['since'] else None
        if since is not None and since * TRY_GAIN < trying['before']:
            if len(trying['since']) >= TRY_SURE:
                self.trying = None
            return
        head = self.engine.config.get('head_chunk')
        self.empty()
        self.groups.pop().close()
        self.changed()
        if self.pass_cache is not None:
            # The layers after this one hold what was read just before the try. What the
            # pass knew before that step belongs to a wider group still where that one
            # was given up in the step.
            known = 0 if trying['reset'] else self.pass_cache.get('workspace_peak_bytes', 0)
            self.pass_cache['workspace_peak_bytes'] = max(known, trying['workspace'])
            self.reset_workspace = False
        if since is not None:
            self.vain[trying['kind']] = trying['before']
        self.record('undo', index, sample, head_chunk_from=head, head_chunk_to=self.engine.config.get('head_chunk'),
                    layer_seconds=since, layer_seconds_before=trying['before'])

    def changed(self):
        """Another group from here on."""
        self.mixed = True
        self.trying = None
        self.whole_steps, self.pressed, self.over_seconds, self.over_layers = 0, 0., 0., 0
        self.slow.clear()
        self.ended.clear()

    def empty(self):
        """Give back the blocks the allocator keeps: those of one group's sizes do not hold another's."""
        gc.collect()
        self.engine.device_backend.empty_cache()

    def narrow(self, index, sample, took, **why):
        head = self.engine.config.get('head_chunk')
        if not self.can_narrow():
            if not self.exhausted:
                self.exhausted = True
                self.record('nothing_left', index, sample, head_chunk=head, layer_seconds=took)
            return
        from .pass_configuration import configuration
        from . import head_chunk
        backend = self.engine.device_backend
        reserved, allocated = backend.max_memory_reserved(), backend.max_memory_allocated()
        if not self.groups:
            self.wide_peak = max(self.wide_peak, reserved)
            # The cache of later steps is not part of that peak: remember what
            # the peak held, so the planned group's own workspace is not read
            # as the peak minus a cache that grew beside the narrower group.
            held = (self.pass_cache or {}).get('peak_cache_bytes', 0)
            self.wide_cache = max(self.wide_cache, min(held, reserved))
        # Every reset below forgets what the group before it reached.
        self.pass_reserved = max(self.pass_reserved, reserved)
        self.pass_allocated = max(self.pass_allocated, allocated)
        group = ExitStack()
        group.enter_context(configuration(self.engine, dict(head_chunk=head // 2)))
        self.groups.append(group)
        # The narrower group's first call compiles: collect after each of its
        # groups again, or the frames that compile leaves behind stay beside
        # the next group exactly when this pass must hold less.
        head_chunk.COLLECTED_LENGTHS.clear()
        self.empty()
        # The next step boundary asks for the budget to cover the pass as it now runs.
        backend.reset_peak_memory_stats()
        self.reset_workspace = True
        self.changed()
        self.record('narrow', index, sample, head_chunk_from=head, head_chunk_to=head // 2,
                    layer_seconds=took, **why)

    def close(self):
        while self.groups:
            self.groups.pop().close()

    def restore(self, sample=None):
        if self.groups:
            self.restored = True
            self.empty()
            self.close()
            self.changed()
            self.record('restore', 0, sample, head_chunk_to=self.engine.config.get('head_chunk'))

    def step_done(self, pass_cache):
        """At a step boundary, before the budget refresh reads the pass's workspace."""
        self.entered, self.pressed = None, 0.
        self.judged.leave()
        self.pass_cache = pass_cache
        if self.trying is not None and len(self.trying['since']) < TRY_LAYERS:
            self.decide(0, None)
        if not self.mixed:
            self.whole_steps += 1
        seconds = self.clock() - self.started if self.started is not None else None
        self.source.step_seconds = seconds      # whether being over the budget costs time (held_budget)
        layers, self.current = self.current, []
        reads = self.reads
        self.ended.append(reads)
        self.rooms.append(reads['room_bytes'])
        if len(self.receipt['steps']) < 64:
            self.receipt['steps'].append(dict(reads, step=self.step, seconds=None if seconds is None else round(seconds, 3),
                                              head_chunk=self.engine.config.get('head_chunk')))
        if self.reset_workspace:
            # Measured again from the allocator's peak since the group narrowed.
            self.reset_workspace = False
            pass_cache['workspace_peak_bytes'] = 0
        self.step += 1
        if seconds is not None:
            self.judge(seconds)
        # Most of a step over the budget and slow for it, in layers too short to be judged one by one.
        took, fast = sum(each for _, each in layers), sum(self.best[kind] for kind, _ in layers)
        if (not self.freed and self.whole_steps and self.step - 1 != self.steps and self.can_narrow() and layers and self.mostly_over(reads)
                and took >= max(STEP_SLOW * fast, fast + SLOW_SECONDS)):
            sample = dict(budget_bytes=reads['low_budget_bytes'], usage_bytes=reads['usage_bytes'])
            if not self.let_go(0, sample, seconds):
                self.narrow(0, sample, seconds, slow_step=True)
        if (seconds is not None and self.nothing_left() and not self.freed and self.step > 2 and self.step - 1 != self.steps
                and self.mostly_over(reads)):
            # Slow from its first layer on: held against what such a step took on this computer before.
            usual = getattr(self.source, 'usual_step', lambda: None)()
            if usual and seconds >= max(SLOW * usual, usual + SLOWER_BY):
                self.stop(0, dict(budget_bytes=reads['low_budget_bytes'], usage_bytes=reads['usage_bytes']), seconds, usual)
        self.freed = False
        self.begin()
        self.boundary = True

    @staticmethod
    def mostly_over(reads):
        return reads['polls'] > 0 and reads['over_polls'] >= STEP_OVER * reads['polls']

    def new_group(self):
        """The planned group is new for this size, and still used."""
        return self.trial is not None and self.trial['result'] == 'kept' and not self.groups and not self.restored

    def take_back(self, result, index, sample, seconds):
        """The narrower group instead of the new one, for the rest of the pass."""
        self.narrow(index, sample, seconds, trial=result)
        if self.groups:
            self.trial.update(result=result, narrowed_after_step=self.step - 1, **({} if index else {'wide_seconds': round(seconds, 3)}))

    def judge(self, seconds):
        """A new wider group after a step that took `seconds`: the next step takes the narrower one where it does not pay."""
        if self.trial is None:
            return
        times, before, finished = self.trial['step_seconds'], self.trial['four_head_seconds'], self.step - 1
        if len(times) < 32:
            times.append(round(seconds, 3))
        if self.new_group():
            if self.freed:
                return      # the next step says whether that was enough
            reads = self.ended[-1]
            if self.mostly_over(reads):
                result = 'over_budget'
            elif finished == 2 and before and seconds > SLOWER * before:
                # The first step also compiles and fills caches: the second says what the others will take.
                result = 'slower'
            else:
                return
            if finished == self.steps:
                self.trial['result'] = result       # no step is left, but the next video of this size goes by it
                return
            sample = dict(budget_bytes=reads['low_budget_bytes'], usage_bytes=reads['usage_bytes'])
            if result != 'over_budget' or not self.let_go(0, sample, seconds):
                self.take_back(result, 0, sample, seconds)
        elif self.trial['result'] == 'slower' and finished == self.trial['narrowed_after_step'] + 2:
            # Its first step compiles too. No faster than the wider group: something else made this video slow.
            if seconds >= self.trial['wide_seconds']:
                self.trial['result'] = 'four_no_faster'

    def room(self):
        """The least the allocator could hold within the budget during the latest steps, or None.

        The reading between two steps is higher: the card is nearly empty then.
        """
        found = [value for value in self.rooms if value is not None]
        return min(found) if found else None

    def room_at_end(self):
        """Whether the last step's readings left room for the planned group."""
        reads = self.ended[-1] if self.ended and self.wide_usage else None
        return bool(reads and reads['polls'] and not reads['unread'] and reads['low_budget_bytes'] >= self.wide_usage + RESTORE_BYTES)

    def restore_if_room(self, limit):
        """After the boundary's budget refresh: the planned group returns when the
        steps' readings and the refreshed ceiling `limit` both leave room for it.

        Returns the planned group's workspace in bytes when it came back, else
        None. The caller then holds the pass cache to what that workspace leaves.
        """
        boundary, self.boundary = self.boundary, False
        # Once per pass: a budget that comes back and is cut again would
        # otherwise switch groups at every boundary, recompiling each time.
        if not boundary or not self.groups or self.restored:
            return None
        if self.trial is not None and self.trial['result'] in GIVEN_UP:
            return None
        # Its first call compiles again: not for a last step alone.
        if self.steps is not None and self.steps - (self.step - 1) < 2:
            return None
        # A step with a failed reading did not show room at every read.
        if len(self.ended) < RESTORE_STEPS or any(reads['unread'] or not reads['polls'] for reads in self.ended):
            return None
        low = min(reads['low_budget_bytes'] for reads in self.ended)
        if low < self.wide_usage + RESTORE_BYTES:
            return None
        # The ceiling the refresh just set: a cut after the last layer's read
        # is already in it.
        if type(limit) is not int:
            try:
                limit = self.source.limit()
            except (OSError, RuntimeError, AttributeError, ValueError):
                limit = None
        if type(limit) is not int or limit < self.wide_peak:
            return None
        self.restore(dict(budget_bytes=low, usage_bytes=self.wide_usage))
        return max(0, self.wide_peak - self.wide_cache)

    @contextmanager
    def layers(self, blocks):
        handles = []
        try:
            self.start()
            self.count = len(blocks)
            for index, block in enumerate(blocks, 1):
                def entered(module, inputs, index=index):
                    self.enter(index)
                handles.append(block.register_forward_pre_hook(entered))
            with at_work(self.judged):
                yield self
        finally:
            for handle in handles:
                handle.remove()
            self.receipt['narrowed_at_end'] = bool(self.groups)
            if self.groups and not self.room_at_end():
                self.source.narrowed = self.engine.config.get('head_chunk')
            self.receipt['head_chunk_at_end'] = self.engine.config.get('head_chunk')
            self.close()

    def peaks(self, allocated, reserved):
        """The pass's allocator peaks, including the part before a narrowing reset them."""
        return max(allocated, self.pass_allocated), max(reserved, self.pass_reserved)

    def result(self):
        said = self.judged.receipt      # slow, and whether memory was the reason: three times what it was, and ten seconds more
        return dict(self.receipt, wide_peak_reserved_bytes=self.wide_peak or None, most_over_bytes=said['most_over_bytes'],
                    slow_units=said['slow_units'], slow_within_budget=said['slow_within_budget'])
