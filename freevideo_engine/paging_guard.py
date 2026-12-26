"""Watch a run planned by the memory fallback (policy_fallback) and stop it when paging makes it a lot slower.

That plan counts memory the system has to page out of other programs. Where those programs keep using it, pages go
back and forth and every step slows; a run left like that can take many times its usual time. A run that is only a
little slower is left to finish: the request would have been refused otherwise, and a stop throws away the steps
already made (it is not retried). The parent watches the worker (generate.child) and feeds this guard:

- `pressure(sample)` on every poll: host_pressure.sample() readings plus the RAM guard's available headroom;
- `step(event)` on every `sampling_start` and `step` event the worker writes to its log.

Each sampling pass has its own reference: the median time and paging rate of its first REFERENCE_STEPS fully computed
steps. A pass's first step (compilation and loading) is never one, nor a step the step cache reused (the event says
`reused`; easycache skips most of a step, so such a step is several times faster than a computed one). The two passes
of a request differ in size, and the worker numbers their steps on from one pass to the next, so a pass starts at its
`sampling_start` event (or a step number that does not grow).

A computed step after the reference counts as slowed by paging when both hold:

- its time is more than WARN_RATIO (1.15) times the reference;
- paging is up: the paging rate during the step (Linux swap-ins, else hard page faults: Windows has no separate swap-in
  count) is above PAGING_RISE (1.5) times the reference's and above PAGING_FLOOR pages/s, or Linux memory pressure
  (PSI `some avg10`) is at least PSI_LIMIT percent.

The first such step of a pass writes one `paging_slow` warning line to the log; nothing stops there. The run stops when
SUSTAIN (3) computed steps in a row count, and the request's sampling time projected from them (the time so far, then
the remaining steps at the median of the last SUSTAIN) is more than stop_ratio() (STOP_RATIO, 2) times its time at the
reference. A normal computed step starts the count again; a reused step neither counts nor resets it.

Apart from these, available headroom (physical and commit) under HEADROOM_LOW that has not risen for SUSTAIN steps in a
row stops a fallback run too (a run that took memory by default only records it: PagingGuard(headroom=False)). The RAM guard in generate.child has its own floor: a few hundred MiB at most
(system.inference_emergency_floor), crossed on a single poll, and it ends any run with MemoryError before the system
fails an allocation. This line sits above it and needs a trend, and only on fallback runs: a fallback run drifting
towards that floor ends as a refusal naming what fits now, before it is killed as out of memory.

PagingStop then carries what fits now, like a refusal.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import slept
from .hardware import GiB
from .policy import ResourceBudgetError

WARN_RATIO = 1.15
STOP_RATIO = 2.  # to be set from measurements on a small-memory computer; FREEVIDEO_PAGING_STOP_RATIO overrides it
STOP_RATIO_ENV = 'FREEVIDEO_PAGING_STOP_RATIO'
REFERENCE_STEPS = 3
SUSTAIN = 3
PAGING_RISE = 1.5
PAGING_FLOOR = 2048  # pages per second, 8 MiB/s
PSI_LIMIT = 20.
HEADROOM_LOW = GiB
MARKER = 'paging_stop'
EVENTS = ('sampling_start', 'step')


def stop_ratio():
    try:
        value = float(os.environ.get(STOP_RATIO_ENV, STOP_RATIO))
    except ValueError:
        return STOP_RATIO
    return value if value > 1 else STOP_RATIO


def _median(values):
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


class PagingStop(ResourceBudgetError):
    """A run of the memory fallback stopped because paging made it too slow; details as a refusal's
    (ram_requirement 'paging_stop', and alternatives: what fits now without paging)."""

    def __init__(self, verdict, details=None):
        self.verdict = dict(verdict)
        self.details = dict(details or {}, insufficient=['ram'], ram_requirement=MARKER, paging=self.verdict)
        ValueError.__init__(self, describe(self.verdict))

    def name_alternatives(self, rows):
        from .policy import describe_alternatives
        if rows:
            self.details['alternatives'] = rows
            self.args = (self.args[0] + '\n' + describe_alternatives(rows),)


def describe(verdict):
    parts = []
    reasons = verdict.get('reasons', ())
    if verdict.get('projected_ratio') is not None and 'slow' in reasons:
        parts.append('at %.1f s per step against %.1f s for the first full steps of its pass, sampling would take %.1f '
                     'times as long' % (verdict['recent_seconds'], verdict['reference_seconds'], verdict['projected_ratio']))
    if verdict.get('paging_per_second') is not None and 'paging' in reasons:
        parts.append('%.0f pages read from disk per second' % verdict['paging_per_second'])
    if 'psi' in reasons:
        parts.append('memory pressure %.0f%%' % verdict['psi'])
    if 'headroom' in reasons:
        parts.append('%.2f GiB of memory left' % (verdict['headroom_bytes'] / GiB))
    return ('FreeVideo stopped this request: it ran by paging other programs\' memory out, and %d steps in a row '
            'were slowed by paging (%s). Resolution, frames and steps were not reduced.'
            % (SUSTAIN, '; '.join(parts) or 'see the details'))


class PagingGuard:
    def __init__(self, headroom=True):
        """headroom: whether falling headroom alone stops the run (fallback runs). A run that took memory by default
        (policy.memory_take) runs with little headroom by design, so there it is only recorded; slowing still stops."""
        self.stop_ratio = stop_ratio()
        self.headroom = headroom
        self.samples = []
        self.steps = []
        self.previous_step = 0
        self.previous_headroom = None
        self._new_pass()

    def _new_pass(self):
        self.pass_steps = 0          # step events of this pass, its first (compilation) included
        self.warm = []               # (seconds, paging rate) of computed steps before the reference
        self.reference = None        # (seconds, paging rate)
        self.actual = self.expected = 0.  # computed steps from the reference on: measured, and at the reference
        self.recent = []             # seconds of the computed steps that count, in a row
        self.streak = 0
        self.headroom_streak = 0
        self.warned = False

    def pressure(self, sample):
        if isinstance(sample, dict):
            self.samples.append(sample)

    def _summary(self):
        def mean(key):
            values = [s[key] for s in self.samples if isinstance(s.get(key), (int, float))]
            return sum(values) / len(values) if values else None
        swap = mean('swap_in_per_second')
        headroom = [s['headroom_bytes'] for s in self.samples if isinstance(s.get('headroom_bytes'), int)]
        psi = [s['memory_pressure_avg10'] for s in self.samples if isinstance(s.get('memory_pressure_avg10'), (int, float))]
        return dict(paging_per_second=swap if swap is not None else mean('hard_faults_per_second'),
                    paging_counter='swap_in' if swap is not None else 'hard_faults',
                    psi=max(psi) if psi else None, headroom_bytes=min(headroom) if headroom else None)

    def step(self, event):
        """Judge one event; None, or a dict with `action` 'warn' (write one line, go on) or 'stop' (end the run)."""
        if event.get('event') == 'sampling_start':
            self._new_pass()
            self.previous_step = 0
            return None
        index, seconds = event.get('step'), event.get('seconds')
        if type(index) is not int or not isinstance(seconds, (int, float)):
            return None
        row = dict(self._summary(), step=index, seconds=float(seconds))
        self.samples = []
        if index <= self.previous_step:
            self._new_pass()
        self.previous_step = index
        self.pass_steps += 1
        reused = event.get('reused') is True
        if reused:
            row['reused'] = True
        reasons = []
        if self.pass_steps > 1 and not reused:
            reasons = self._computed(row, event)
        headroom = row['headroom_bytes']
        falling = (headroom is not None and headroom < HEADROOM_LOW
                   and (self.previous_headroom is None or headroom <= self.previous_headroom))
        if headroom is not None:
            self.previous_headroom = headroom
        self.headroom_streak = self.headroom_streak + 1 if falling else 0 if headroom is not None else self.headroom_streak
        if falling:
            reasons.append('headroom')
        row['reasons'] = reasons
        self.steps.append(row)
        if self.headroom and self.headroom_streak >= SUSTAIN:
            return dict(row, action='stop', streak=self.headroom_streak)
        if 'slow' in reasons and self.streak >= SUSTAIN and row.get('projected_ratio', 0) > self.stop_ratio:
            return dict(row, action='stop', streak=self.streak, stop_ratio=self.stop_ratio)
        if 'slow' in reasons and not self.warned:
            self.warned = True
            return dict(row, action='warn', streak=self.streak)
        return None

    def _computed(self, row, event):
        """A fully computed step after the pass's first: the reference, or how it compares with it."""
        if self.reference is None:
            self.warm.append((row['seconds'], row['paging_per_second']))
            if len(self.warm) >= REFERENCE_STEPS:
                rates = [rate for _, rate in self.warm if rate is not None]
                self.reference = (_median([s for s, _ in self.warm]), _median(rates) if rates else None)
                self.actual += sum(s for s, _ in self.warm)
                self.expected += self.reference[0] * len(self.warm)
            return []
        base, base_rate = self.reference
        row['reference_seconds'] = base
        self.actual += row['seconds']
        self.expected += base
        rate = row['paging_per_second']
        paging = rate is not None and base_rate is not None and rate > max(PAGING_RISE * base_rate, PAGING_FLOOR)
        psi = row['psi'] is not None and row['psi'] >= PSI_LIMIT
        if not (row['seconds'] > WARN_RATIO * base and (paging or psi)):
            self.streak, self.recent = 0, []
            return []
        self.streak += 1
        self.recent = (self.recent + [row['seconds']])[-SUSTAIN:]
        recent = _median(self.recent)
        total, done = event.get('total'), event.get('completed_steps')
        left = total - done if type(total) is int and type(done) is int and total >= done else None
        # The request's sampling time from here on at the recent pace, against the same steps at the reference.
        row['recent_seconds'] = recent
        row['projected_ratio'] = ((self.actual + left * recent) / (self.expected + left * base) if left is not None
                                  else recent / base)
        return ['slow'] + (['paging'] if paging else []) + (['psi'] if psi else [])

    def result(self):
        return dict(steps=self.steps[-32:], streak=self.streak, stop_ratio=self.stop_ratio)


# The unfinished last line kept between two reads of the engine log (bytes): a parse buffer, not report text.
PENDING_LIMIT = 65536


class StepEvents:
    """New `sampling_start` and `step` events of a worker log, read from where the last call stopped; never holds the
    file open. Where the clock goes on while the computer sleeps (Windows), a step it slept through says hours: they are
    taken off, or a few slower steps after it would read as many times the usual time and stop the run."""

    def __init__(self, path):
        self.path, self.offset, self.pending = Path(path), 0, b''
        self.asleep = slept.total()

    def __call__(self):
        try:
            with self.path.open('rb') as stream:
                stream.seek(self.offset)
                data = stream.read(1 << 20)
        except OSError:
            return []
        self.offset += len(data)
        lines = (self.pending + data).split(b'\n')
        self.pending = lines.pop()[-PENDING_LIMIT:]
        events = []
        for line in lines:
            if line.startswith(b'{') and b'"step' in line:
                try:
                    event = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(event, dict) and event.get('event') in EVENTS:
                    events.append(self._awake(event))
        return events

    def _awake(self, event):
        if event['event'] == 'sampling_start':
            self.asleep = slept.total()     # what came before a pass is in none of its steps
            return event
        napped, seconds = slept.in_clock(self.asleep), event.get('seconds')
        # A step shorter than the sleep was over before it and is only read now: the one it slept in comes next.
        if napped is None or type(seconds) not in (int, float) or seconds <= napped:
            return event
        self.asleep = slept.total()
        return dict(event, seconds=seconds - napped)
