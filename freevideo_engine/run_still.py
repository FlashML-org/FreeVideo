"""Whether a run that has said nothing for a while still does something: slow is not stuck.

A video's processes may be silent for minutes and be hard at work: a model read from a slow disk, graphics programs made
for the first time, one long step. Nothing here ends a run. It only says for how long none of them has used the processor,
the card, the disk or more memory while the engine said nothing, so that the page can say so and offer to start again.
What cannot be read counts as work: a run is never called still on a guess.
"""
import os
import _thread
import threading
import time

from .slept import Awake

LOOK_SECONDS = 15.        # between two readings; no reading at all in the first QUIET_BEFORE of silence
QUIET_BEFORE = 120.
STILL_SECONDS = 300.      # nothing has moved for this long
SILENT_SECONDS = 600.     # and the engine has said nothing for this long,
STEPS = 3.                # or for this many times the longest it was silent before in this run
PROCESSOR_SHARE = .05     # of one core, by the processes that make the video: held still they use none, at work a third and more
WATCHER_SHARE = .5        # by the one that waits for them: its own readings twice a second take .15 of a fast computer's core
SPIN_SECONDS = 1800.      # a program may turn round and round waiting for a card that is gone: so long with nothing but the
                          # processor moving, the card idle, counts as still too. And so long with nothing moving where
                          # the card cannot be read (a Mac, an AMD card): one long step there hardly uses the processor
MARK_SECONDS = 60.        # what is read is held against a reading this old at most
MOVED_BYTES = 16 << 20    # read or written, or memory taken or given back, in that time
MOVED_FAULTS = 4096       # pages read back in: a model mapped from the disk shows nowhere else on Windows
READ_SECONDS = .5         # what a reading may hold up the loop that also listens for Cancel
LATE_LOOKS = 2            # one that has not come back at so many looks in a row is taken for one that cannot be made
CARD_PERCENT = 10         # a desktop alone uses less


def family(roots):
    """The live processes of a run: the engine it started and the worker that stays between runs, with all they started."""
    import psutil
    found = {}
    for pid in roots:
        try:
            top = psutil.Process(pid)
            for each in (top, *top.children(recursive=True)):
                found[each.pid] = each
        except psutil.Error:
            pass
    return list(found.values())


def reading(processes):
    """{(pid, started): (processor seconds, bytes read and written, memory, page faults, whether it is the one that waits)}, None in
    place of what cannot be read."""
    import psutil
    rows = {}
    for process in processes:
        try:
            key = process.pid, process.create_time()
            spent, memory = sum(process.cpu_times()[:2]), process.memory_info()
        except psutil.NoSuchProcess:
            continue
        except psutil.Error:
            rows[process.pid, None] = None, None, None, None, False
            continue
        try:
            counters = process.io_counters()
            # From and to the disk, on Windows its cache too: a long video being written out is nothing but processor besides.
            read = counters.read_bytes + counters.write_bytes
        except (psutil.Error, OSError, AttributeError):    # a Mac tells nobody
            read = None
        try:
            line = process.cmdline()
            waits = 'freevideo_engine' in line and line[line.index('freevideo_engine') + 1:][:1] == ['generate']
        except (psutil.Error, OSError):
            waits = False
        rows[key] = spent, read, memory.rss, getattr(memory, 'num_page_faults', None), waits
    return rows


SLOW_SECONDS = 180.       # a step that goes on for this long without a word of how far it is,
SLOW_STEPS = 2.           # or for this many times the longest one before, is said to be a long one
TOLD = ('said_at', 'slow_since', 'still_since', 'again', 'first_steps', 'afresh', 'card_wait')    # what a run's `overall` carries of this, all the way to its card


def again(retry):
    """Why the engine makes the video again by itself, in a word the page has a sentence for (its route notes', or what ran
    out); None where what it made is kept and only decoded again."""
    if retry.get('reuse_sampling') is True:
        return None
    kind = retry.get('kind')
    if kind == 'not_finite':
        return 'numbers_again'
    if retry.get('slept') is True:
        return 'slept_goes_on' if retry.get('goes_on') is True else 'slept_again'
    return dict(gpu_oom='vram', ram_pressure='ram', memory_take_paging='ram').get(kind, 'other')


def far(message):
    """How far a run is by a message of its engine: its steps, then what comes after them."""
    phase, done = message.get('timing_phase') or message.get('phase'), message.get('done')
    if message.get('phase') == 'sampling':
        return 1, done if type(done) in (int, float) else 0
    return (2, 0) if phase in ('decode', 'save', 'complete') else (0, 0)


class Told:
    """The words of a run's `overall` about how it stands, epoch seconds each: when the engine last said something
    (said_at); since when it is at the same step or stage, once that is long (slow_since); since when nothing of it has moved
    at all (still_since). A computer's sleep is not counted in any of them. And why it is made again by itself (again), said
    until it is past where it had come (its share, which never goes back, tells nothing till then), and how many of its steps
    are the first of two passes (first_steps). While nothing moves, whether made again it would start from the beginning
    (afresh): `kept` tells whether the run has made anything to go on from."""

    def __init__(self, roots, card=None, *, wall=time.time, kept=None, **more):
        self.still, self.wall, self.kept = Still(roots, card, **more), wall, kept
        self.still_since, self.why, self.reached, self.first_steps = None, None, (0, 0), None
        self.stage, self.at, self.began, self.came, self.usual = None, None, self.still.said, self.still.said, 0.
        self.stamps, self.written = {}, None

    def heard(self, message=None):
        self.still.heard()
        self.still_since, self.written, message = None, None, message or {}
        plan = message.get('sampling_plan')
        if isinstance(plan, dict):
            steps = plan.get('base_steps')
            self.first_steps = steps if plan.get('enabled') and not plan.get('preview') and type(steps) is int else None
        self.stands(message)
        if isinstance(message.get('retry'), dict):
            self.why, self.passed = again(message['retry']), self.reached
        elif str(message.get('route_note') or '').endswith('_instead'):    # another quality makes it (fast_fallback)
            self.why, self.passed = message['route_note'], self.reached
        else:
            at = far(message)
            self.reached = max(self.reached, at)
            if self.why is not None and at > self.passed:
                self.why = None

    def look(self):
        seconds = self.still.look()
        if seconds is None:
            self.still_since = None
        elif self.still_since is None:
            self.still_since = int(self.wall()) - seconds

    def stands(self, message):
        """Where the run is by this message: its stage (the step it is at, while it samples) and how far it is in it."""
        phase, done = message.get('timing_phase') or message.get('phase'), message.get('done')
        if phase is None:
            return
        stage = (phase, done) if phase == 'sampling' else (phase, None)
        at, now = (stage, done, message.get('block')), self.still.said
        if at == self.at:
            return
        if self.at is not None:
            self.usual = max(self.usual, now - self.came)
        self.at, self.came = at, now
        if stage != self.stage:
            self.stage, self.began = stage, now

    def stamp(self, name, seconds):
        """The time `seconds` ago, the same one from look to look: a clock's rounding does not move it, the computer's sleep does."""
        at, before = int(self.wall() - seconds), self.stamps.get(name)
        self.stamps[name] = before if before is not None and abs(at - before) <= 1 else at
        return self.stamps[name]

    def record(self):
        """For the run's report: where it stood and for how long, at the first look that says so and every five minutes then;
        else None."""
        if self.still_since is None or self.written is not None and self.still.clock() - self.written < 300:
            return None
        now = self.written = self.still.clock()
        phase, step = self.stage or (None, None)
        return dict(phase=phase, step=step, silent_seconds=int(now - self.still.said), still_seconds=int(self.wall()) - self.still_since)

    def on(self, message):
        now = self.still.clock()
        slow = self.stage is not None and now - self.came >= max(SLOW_SECONDS, SLOW_STEPS * self.usual)
        words = dict(said_at=self.stamp('said_at', now - self.still.said), slow_since=self.stamp('slow_since', now - self.began) if slow else None,
                     still_since=self.still_since, again=self.why, first_steps=self.first_steps,
                     afresh=True if self.still_since and self.kept and not self.kept() else None)
        return dict(message, overall=dict(message.get('overall') or {}, **{key: value for key, value in words.items() if value is not None}))


class Card:
    """How busy the card is, in percent; None where the driver does not say."""

    def __init__(self, gpu):
        self.gpu, self.device = gpu, None

    def __call__(self):
        try:
            if self.device is None:
                from .background_room import Gpu
                self.device = Gpu(self.gpu)
            return self.device.utilization()
        except Exception:
            return None

    def close(self):
        if self.device is not None:
            try:
                Apart(self.device.close)()
            except Exception:
                pass


class NotYet(Exception):
    """A reading that has not come back."""


class Apart:
    """A reading made on a thread of its own: a driver or a system that hangs may never answer, and the loop that asks is the
    one that listens for Cancel. One at a time; one that comes late is what the next call gets."""

    def __init__(self, work):
        self.work, self.under_way = work, None

    def __call__(self):
        if self.under_way is None:
            self.under_way = result, ended = {}, threading.Event()
            def run():
                try:
                    result['value'] = self.work()
                except BaseException as error:  # noqa: BLE001 - raised below, where it is asked for
                    result['error'] = error
                finally:
                    ended.set()
            _thread.start_new_thread(run, ())
        result, ended = self.under_way
        if not ended.wait(READ_SECONDS):
            raise NotYet
        self.under_way = None
        if 'error' in result:
            raise result['error']
        return result['value']


class Still:
    """heard() at every message of the engine, look() often from the loop that waits for it: the whole seconds nothing has
    moved, once that is long enough to say, else None."""

    def __init__(self, roots, card=None, *, clock=None, read=None):
        self.card = Apart(card or (lambda: None))
        self.read = Apart(read or (lambda: reading(family(roots()))))
        self.clock = clock or Awake()
        self.said = self.looked = self.moved = self.other = self.clock()
        self.longest, self.mark, self.first, self.blind, self.seen = 0., None, True, False, False
        self.asked, self.unread, self.telling, self.late = False, False, None, dict(read=0, card=0)

    def heard(self):
        now = self.clock()
        if not self.first:
            self.longest = max(self.longest, now - self.said)
        self.first = False
        self.said, self.moved, self.other, self.mark = now, now, now, None

    def look(self):
        now = self.clock()
        if not self.asked:      # whether the card can be read at all is learned while the run is well
            self.asked = True
            self.busy_now()
        if now - self.said >= QUIET_BEFORE and now - self.looked >= LOOK_SECONDS:
            self.looked = now
            try:
                moved, self.late['read'] = self.changed(self.read(), now), 0
            except NotYet:
                moved, self.late['read'] = None, self.late['read'] + 1
            except Exception:
                moved, self.late['read'] = 'more', 0
            busy, answered = self.busy_now()
            if answered or self.late['card'] >= LATE_LOOKS:
                self.unread = busy is None
            # One reading that takes a little longer says nothing; one that does not come back is as none at all.
            self.blind = self.unread or self.late['read'] >= LATE_LOOKS
            if moved or busy is not None and busy >= CARD_PERCENT:
                self.moved = now
            # A card that never could be read may be at work; one that could be and no longer can is gone, or its driver hangs.
            if moved == 'more' or busy is None and answered and not self.seen or busy is not None and busy >= CARD_PERCENT:
                self.other = now
        silent = now - self.said
        if silent < max(SILENT_SECONDS, STEPS * self.longest):
            return None
        for name, limit in (('moved', SPIN_SECONDS if self.blind else STILL_SECONDS), ('other', SPIN_SECONDS)):
            since = getattr(self, name)
            # Once said it is said until something does move: which limit holds may change from reading to reading.
            if now - since >= limit or self.telling == (name, since):
                self.telling = name, since
                return int(now - since)
        return None

    def busy_now(self):
        """(how busy the card is or None, whether an answer came)."""
        try:
            busy, self.late['card'] = self.card(), 0
        except NotYet:
            self.late['card'] += 1
            return None, False
        except Exception:
            busy, self.late['card'] = None, 0
        self.seen = self.seen or busy is not None
        return busy, True

    def changed(self, rows, now):
        """'more' when it read, took memory or cannot be told, 'processor' when only that was used, else None. Against the
        reading a minute ago at most: what little a run at rest does never adds up to work."""
        if not rows or self.mark is None or rows.keys() != self.mark[1].keys() or any(row[0] is None for row in rows.values()):
            self.mark = now, rows
            return 'more'
        since, old = self.mark
        spent = {waits: sum(row[0] - old[key][0] for key, row in rows.items() if bool(row[4]) is waits) for waits in (False, True)}
        moved = 'more' if any(row[at] is not None and old[key][at] is not None and abs(row[at] - old[key][at]) >= least
                              for key, row in rows.items() for at, least in ((1, MOVED_BYTES), (2, MOVED_BYTES), (3, MOVED_FAULTS))
                              ) else 'processor' if spent[False] >= PROCESSOR_SHARE * (now - since) or spent[True] >= WATCHER_SHARE * (now - since) else None
        if moved == 'more' or now - since >= MARK_SECONDS:    # not for the processor alone: memory may fill slowly meanwhile
            self.mark = now, rows
        return moved
