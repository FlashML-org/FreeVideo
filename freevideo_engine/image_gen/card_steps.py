"""Gives blocks of a picture model back between two steps when Windows cuts this process's share of the card.

A picture is planned with the share Windows gave as it began. Another program can take part of it while the steps run;
Windows then moves what is over the share to the computer's memory without a word, and every step after takes many times as
long. The engine's one account of the card (freevideo_engine/room) says what there is now and holds the allocator to it; here
a picture makes room for its next step with the blocks it kept on the card. Where the blocks are never changes the picture, and
nothing is refused here: a card that has not even the working memory left says so itself, as before.
"""
import contextlib
import itertools
import time

from .. import room
from ..system import windows
from .card_room import CARD, HEADROOM  # noqa: F401

SPARE = 2**28           # between what the tensors of a step take and what the allocator holds for them
given = 0               # blocks given back during the picture under way, for its report
gave = 0                # bytes of waiting weights given back beside its steps, for the same
SETTLE_SECONDS = 5.     # a cut below the working memory is often over in seconds; a stopped picture waits no longer than this
SETTLE_INTERVAL = .5


@contextlib.contextmanager
def watched(torch, give=None):
    """Around what a picture does beside its steps (the words, the references, decoding): each ``piece`` of it looks at the card.
    What is over Windows' budget is made good with ``give(bytes)``, weights that wait for their turn; -> bytes. Where it stays over it
    and many times slower than it was, it is a shortage like any other: what comes next is decided where all of them are."""
    def back(size):
        global gave
        found = give(size) or 0
        if found > 0:
            gave += found
            torch.cuda.empty_cache()
        return found
    try:
        with room.pace.guard(give=give and back, device=CARD) as guard:
            yield guard
    except room.pace.Stopped as error:
        raise torch.cuda.OutOfMemoryError('CUDA out of memory: %s' % error) from error


@contextlib.contextmanager
def pieces(**stages):
    """``room.beat`` before each of a stage's modules runs: pieces(decode=[vae.decoder])."""
    from .image_stream import asked_between
    with contextlib.ExitStack() as stack:
        for stage, modules in stages.items():
            units = itertools.count()
            stack.enter_context(asked_between([module for module in modules if hasattr(module, 'register_forward_pre_hook')],
                                              lambda stage=stage, units=units: room.beat(stage, next(units), 'piece')))
        yield


def stepped(done, total=None):
    """A step is done (0: the first begins). Said whatever the limit is: it follows the card with each, and nobody else would notice
    that a step waits for its own memory."""
    room.beat('sample', done, 'step', left=None if total is None else total - done)


class Steps:
    """``step()`` is called before the first step and after each one, on the thread that works on the card, which
    card_room.hold holds to ``limit`` by then. ``need()``: what a step is estimated to take beside the blocks, for a share that was
    cut before the first step, when nothing is measured yet."""

    def __init__(self, torch, stack, limit, sleep=time.sleep, need=None):
        self.cuda, self.stack, self.sleep = torch.cuda, stack, sleep
        self.workspace = self.peak = self.given = 0
        self.limit = self.now = limit       # what the picture began with, and what there is now
        self.begun, self.need = False, need

    def step(self):
        if not self.stack.offloader.at_boundary:
            return      # layers move only between two passes
        if not self.begun:
            self.begun = True
            if self.need is not None:
                self.workspace = self.need()
                self.follow()
                self.workspace = 0      # from here on it is measured
        else:
            # What the step took beside the blocks that stay: measured, as the plan's figure is an estimate.
            peak = int(self.cuda.max_memory_allocated())
            self.peak = max(self.peak, peak)
            self.workspace = max(self.workspace, peak - self.stack.stats()['cached_bytes'])
            self.follow()
        self.cuda.reset_peak_memory_stats()

    def follow(self):
        """The limit is what there is now, and the blocks leave as much of it as a step needs."""
        limit = room.hold(CARD)
        if limit is None:
            return
        cut, self.now = limit < self.now, limit
        if not cut:
            return
        self.give(limit)
        if room.reserved(CARD) > limit:
            self.cuda.empty_cache()
        for _ in range(int(SETTLE_SECONDS / SETTLE_INTERVAL)):
            self.now = room.hold(CARD)
            if self.now >= min(self.workspace, self.limit):
                break
            self.sleep(SETTLE_INTERVAL)
        if self.cuda.memory_allocated() > self.now:
            raise self.cuda.OutOfMemoryError('CUDA out of memory: less of the card is left than what is in use')

    def give(self, limit):
        global given
        while self.stack.resident:
            # A block that left lies between blocks that stay, in one piece of the card: what it took stays with the allocator,
            # in parts too small for what a step asks for. Such parts are counted as taken, so more blocks leave, or whole
            # pieces come free, until what a step needs is there in one.
            self.cuda.empty_cache()
            parts = max(0, room.reserved(CARD) - int(self.cuda.memory_allocated()))
            count, before = int(max(0, limit - self.workspace - SPARE - parts) // self.stack.layer_bytes), self.stack.resident
            if count >= before:
                break
            coming = getattr(self.stack, 'coming_bytes', 0)
            count = max(0, count - -(-coming // self.stack.layer_bytes))
            self.stack.set_resident(count)
            gone = before - self.stack.resident      # none where there is nothing to read them through
            if gone <= 0:
                break
            self.workspace += coming
            self.given += gone
            given += gone

    def most(self, count):
        """The blocks that stay for the stages after the steps: ``count``, or none where the share is still cut.

        Decoding was planned beside ``count`` blocks and with the share the picture began with, and its size is not changed
        here, as that can be seen. Its working memory is larger than a step's, so all blocks make room for it, and it may use the
        share to its end, without the headroom. Where that is not enough the picture waits for the card or is made in less
        (service.short_of_card); nothing of it goes to the computer's memory."""
        cut = self.limit - self.now
        if cut > 0:
            room.hold(CARD, keep=0)
        if cut > SPARE:
            return 0
        return min(count, self.stack.resident) if self.given else count

    def close(self):
        pass


def begin(torch, stack, limit, **options):
    """Steps for a picture held to ``limit`` bytes (card_room.readings), or None: not Windows, or the whole model is on the card
    without a copy in the computer's memory to run from."""
    if limit is None or not windows() or hasattr(stack, 'to_streamed'):
        return None
    return Steps(torch, stack, limit, **options)
