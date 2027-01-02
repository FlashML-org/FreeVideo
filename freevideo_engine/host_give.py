"""A memory limit somebody set by hand, passed by a little while a video is sampled: the engine gives back some of the blocks it has locked
in memory and goes on, instead of being stopped and started again.

The limit is watched from outside the engine (generate.child), and only the engine can give something back, between two steps. A small file beside
the request's metrics carries the question, {"bytes": n}, and the answer, {"gave": n}. A block that was given back is read as one that was never
locked, so every step computes with the same bytes. Nothing is asked where the computer itself is short of memory: that stops the engine at once.
No torch at import: the process that watches has none."""
import contextlib
import json
import os
import time

GiB = 1 << 30
MOST = GiB                  # beyond the limit by more than this is no small miss of the plan
SPARE = 2 * GiB             # what the computer has to have left above the floor at which everything stops
MORE = 256 << 20            # asked for above what is missing, so that the next step does not ask again
ANSWER_SECONDS = 300        # the longest without an answer: a step of a large picture on a small card takes minutes
AFTER_SECONDS = 10          # after the answer, for the pages to go back to the system and be counted again


def place(metrics):
    return str(metrics) + '.give'


def _write(path, row):
    with open(path + '.new', 'w', encoding='utf-8') as file:
        json.dump(row, file)
    os.replace(path + '.new', path)


def _read(path):
    try:
        with open(path, encoding='utf-8') as file:
            row = json.load(file)
    except (OSError, ValueError):
        return {}
    return row if isinstance(row, dict) else {}


class Grace:
    """The watching side. `rows`: for the report, one for each time something was asked."""
    def __init__(self, metrics, clock=time.monotonic):
        self.path, self.clock, self.rows = place(metrics), clock, []
        self.over_since = self.answered = None      # of the time that is over the limit now
        self.open = False                           # a question without an answer
        self.close()

    def close(self):
        """Nothing of an earlier run is taken for a question or an answer."""
        with contextlib.suppress(OSError):
            os.unlink(self.path)

    def allows(self, pressure):
        """Whether the engine may go on although it is beyond what it may have: while it was asked to give something back, or has just done so."""
        over = pressure['working_bytes'] - pressure['budget_bytes']
        # Giving the first block back locks the staging buffers before the block goes, so for a moment it is more.
        most = MOST if self.answered is None and not self.open else 2 * MOST
        if (pressure['enforced_reasons'] != ['working_memory_budget'] or over > most
                or pressure['available_bytes'] < pressure['emergency_floor_bytes'] + SPARE):
            return False
        if not os.path.exists(self.path):
            return False        # the engine is not sampling
        now = self.clock()
        self.over_since = now if self.over_since is None else self.over_since
        if self.answered is None and not self.open:
            try:
                _write(self.path, dict(bytes=int(over + MORE)))
            except OSError:
                return False
            self.open = True
            self.rows.append(dict(over_bytes=int(over), asked_bytes=int(over + MORE)))
            return True
        self._answer(now)
        if self.open:
            return now - self.over_since < ANSWER_SECONDS
        return self.rows[-1]['gave_bytes'] > 0 and now - self.answered < AFTER_SECONDS

    def within(self):
        """It is within the limit. A question stays until it is answered: the next step would pass the limit as this one did."""
        if self.open:
            self._answer(self.clock())
        self.over_since = self.answered = None

    def _answer(self, now):
        if self.open and type(gave := _read(self.path).get('gave')) is int:
            self.open, self.answered = False, now
            self.rows[-1]['gave_bytes'] = gave


def _staging(offloader):
    """What is locked anew when the first of its blocks is given back while all of them are locked: nothing was staged until then."""
    if getattr(offloader, 'pinned_sources', False) is not True:
        return 0
    largest = {}
    for layout in offloader.layout:
        one = {}
        for parameter, _, dtype, _, count, _ in layout:
            one[dtype] = one.get(dtype, 0) + count * parameter.element_size()
        for dtype, size in one.items():
            largest[dtype] = max(largest.get(dtype, 0), size)
    there = sum(plane.numel() * plane.element_size() for slot in offloader.slots for plane in slot.host.values() if plane is not None)
    return max(0, len(offloader.slots) * sum(largest.values()) - there)


class Desk:
    """The engine's side. It is there from the time the engine is loaded until the video is sampled: nobody is asked before or after, when nobody
    could answer."""
    def __init__(self, metrics):
        self.path = place(metrics)
        with contextlib.suppress(OSError):
            _write(self.path, dict(listens=True))

    def done(self):
        with contextlib.suppress(OSError):
            os.unlink(self.path)

    def answer(self, offloader, empty=None):
        """Between two steps: locked blocks go until as much is free as was asked for. -> (bytes of the blocks, bytes that are free for it), None where
        nobody asks. The last ones go first, after those that have a copy on the card and need none in memory. `empty()`: returns what the
        allocator keeps."""
        wanted = _read(self.path).get('bytes')
        if type(wanted) is not int:
            return None
        pinned = list(getattr(offloader, 'pinned_layers', None) or ()) if getattr(offloader, 'weight_source', None) is not None else []
        cached, freed = getattr(offloader, 'cached', ()), 0
        staging = _staging(offloader) if any(pinned) else 0
        for index in sorted((i for i, held in enumerate(pinned) if held), key=lambda i: (i not in cached, -i)):
            if freed - staging >= wanted:
                break
            try:
                freed += offloader.release_pinned(index)
            except RuntimeError:        # a copy is still on its way: what is free by now is the answer, and no video fails for this
                break
        if freed and empty is not None:
            empty()
        gave = max(0, freed - staging)
        with contextlib.suppress(OSError):      # without an answer the other side waits, and then stops as it would have
            _write(self.path, dict(gave=int(gave)))
        return freed, gave


def between_steps(engine, offloader):
    """Answers what was asked, and the engine counts what it still has locked."""
    desk = getattr(engine, 'host_desk', None)
    if desk is None:
        return
    import torch
    from .torch_compat import empty_host_cache
    freed, gave = desk.answer(offloader, empty=lambda: empty_host_cache(torch)) or (0, 0)
    if freed:
        for name, size in (('pinned_model_bytes', freed), ('pinned_host_allocated_bytes', gave)):
            left = max(0, getattr(engine, name) - size)
            setattr(engine, name, left)
            engine.config[name] = left
        print(json.dumps(dict(event='host_memory_given', bytes=gave)), flush=True)
