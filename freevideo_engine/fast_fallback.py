"""A video whose Fast level did not finish is made once more with the Light level: same prompt, seed, size and inputs.

The person's own choice stays Fast. Nothing is made again after a stop, or where another level fails the same way
(memory, disk, a folder that cannot be written, a process ended from outside). Of videos queued one behind the other, two
that fell back in a row send the rest straight to Light.
"""
import logging
import re
import threading
import time

from .failure_details import FAST_MODE_FAILED

# Codes the page and the assistant know: while the video is made, and on the finished one. STRAIGHT is a video Fast was
# not tried for, because it did not finish for the two before it.
AGAIN, STRAIGHT = ('light_instead', 'light_used'), ('light_row', 'light_row_used')
SENTENCES = dict(light_used='Fast did not finish, so Light was used.',
                 light_row_used='Fast did not finish for the last two videos, so Light was used.')
ROW_REASON = 'Two videos before this one in the queue could not be made with the Fast level.'
IN_A_ROW = 2
PAUSE_SECONDS = 60.
SAME_WITH_LIGHT = re.compile(
    r'out of memory|OutOfMemory|MemoryError|Insufficient (?:currently )?available|crossed its RAM budget|paging file is too small'
    r'|(?:WinError|os error) (?:1455|112)\b|Cannot allocate memory|^(?:RAM|VRAM|GPU memory): [\d.]+ G'
    r'|No space left on device|disk (?:is )?full|Not enough disk space|Insufficient disk space|Disk quota exceeded'
    r'|PermissionError|Access is denied|Permission denied|Read-only file system'
    r'|^FreeVideo generation failed \(exit (?:137|-9|3221225786)\)$', re.I | re.M)


def notes(reason):
    """(code while it runs, code when it is done) of a video made with Light."""
    return STRAIGHT if reason == ROW_REASON else AGAIN


def helps(error):
    """Whether this failure is the Fast level's own, so that Light is worth making."""
    text = str(error)
    return (isinstance(error, RuntimeError)
            and re.search('^' + re.escape(FAST_MODE_FAILED) + '$', text, re.M) is not None
            and SAME_WITH_LIGHT.search(text) is None)


class Row:
    """How many videos of the queue fell back one after the other. The last video of a queue ends the row, whatever its
    level; so does a pause, for a queue whose last request was no video (a picture is not made by generation.run)."""

    def __init__(self, clock=time.monotonic):
        self.lock, self.count, self.clock, self.at = threading.Lock(), 0, clock, 0.

    def straight_to_light(self):
        with self.lock:
            if self.clock() - self.at > PAUSE_SECONDS:
                self.count = 0
            return self.count >= IN_A_ROW

    def ended(self, fell, queued):
        with self.lock:
            self.count, self.at = min(IN_A_ROW, self.count + 1) if fell and queued else 0, self.clock()

    def passed(self, queued):
        """A video of another level ended."""
        with self.lock:
            self.count, self.at = self.count if queued else 0, self.clock()


ROW = Row()


def make(once, *, cancelled, queued, row=ROW):
    """(what `once` returned, None or the finished video's code when Light was used). once(reason) makes the video: with
    Fast for None, else with Light, where `reason` is why Fast did not finish (kept in the report). Light's own failure is
    raised as it is."""
    reason = ROW_REASON
    if not row.straight_to_light():
        try:
            made = once(None)
        except RuntimeError as error:
            if cancelled() or not helps(error):
                row.ended(False, False)
                raise
            reason = str(error)[:4000]
            logging.warning('[FreeVideo] The Fast level did not finish; making this video with the Light level.')
        else:
            row.ended(False, False)
            return made, None
    try:
        made = once(reason)
    except BaseException:
        row.ended(False, False)
        raise
    row.ended(True, bool(queued()))
    return made, notes(reason)[1]
