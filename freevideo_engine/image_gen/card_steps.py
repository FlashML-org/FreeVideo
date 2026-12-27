"""Gives blocks of a picture model back between two steps when Windows cuts this process's share of the card.

A picture is planned with the share Windows gave as it began. Another program can take part of it while the steps run;
Windows then moves what is over the share to the computer's memory without a word, and every step after takes many times as
long. A video answers such a cut between its steps (gpu_budget.LiveGPUBudget); a picture does the same with the blocks it
kept on the card. Where the blocks are never changes the picture, and nothing is refused here: a card that has not even the
working memory left says so itself, as before.
"""
from ..gpu_budget import LiveGPUBudget
from ..system import windows
from .card_room import HEADROOM

SPARE = 2**28           # between what the tensors of a step take and what the allocator holds for them
given = 0               # blocks given back during the picture under way, for its report
SETTLE_SECONDS = 5.     # a cut below the working memory is often over in seconds; a stopped picture waits no longer than this


class Steps:
    """``step()`` is called before the first step and after each one, on the thread that works on the card."""

    def __init__(self, torch, stack, limit, **options):
        cuda = torch.cuda
        self.cuda, self.stack = cuda, stack
        self.workspace = self.peak = self.given = 0
        self.limit = limit
        self.begun = False
        self.live = LiveGPUBudget(torch, dict(device_total_bytes=cuda.mem_get_info()[1], effective_allocator_limit_bytes=limit),
                                  limit, HEADROOM, **{'settle_seconds': SETTLE_SECONDS, **options})

    def step(self):
        if not self.stack.offloader.at_boundary:
            return      # layers move only between two passes
        if not self.begun:
            self.begun = True
        else:
            # What the step took beside the blocks that stay: measured, as the plan's figure is an estimate.
            peak = int(self.cuda.max_memory_allocated())
            self.peak = max(self.peak, peak)
            self.workspace = max(self.workspace, peak - self.stack.stats()['cached_bytes'])
            self.live.refresh('denoise', self.give, workspace=self.workspace)
        self.cuda.reset_peak_memory_stats()

    def give(self, limit):
        global given
        room = int(max(0, limit - self.workspace - SPARE) // self.stack.layer_bytes)
        before = self.stack.resident
        if room < before:
            self.stack.set_resident(room)
            self.given += before - room
            given += before - room

    def most(self, count):
        """The blocks that stay for the stages after the steps: ``count``, or none where the share is still cut.

        Decoding was planned beside ``count`` blocks and with the share the picture began with, and its size is not changed
        here, as that can be seen. Its working memory is larger than a step's, so all blocks make room for it, and the
        allocator has its first limit again: held to the cut one, a picture whose steps are done would end short of memory,
        while Windows can still move the little that is over."""
        cut = self.limit - self.live.limit
        if cut > 0:
            self.cuda.set_per_process_memory_fraction(self.limit / self.live.total)
        if cut > SPARE:
            return 0
        return min(count, self.stack.resident) if self.given else count

    def close(self):
        self.live.close()


def begin(torch, stack, limit, **options):
    """Steps for a picture held to ``limit`` bytes (card_room.readings), or None: not Windows, or the whole model is on the card
    without a copy in the computer's memory to run from."""
    if limit is None or not windows() or hasattr(stack, 'to_streamed'):
        return None
    try:
        return Steps(torch, stack, limit, **options)
    except (OSError, RuntimeError, AttributeError, ValueError):
        return None     # a reading that cannot be had never stops a picture
