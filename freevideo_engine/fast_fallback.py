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
# The same for a set chosen on the launcher's acceleration page (accel_use): (while it runs, when it is done, when that was the
# second in a row and the set is not used any more, and the first two for a video still waiting then). A set that gave the steps is replaced
# by Light; under a level of the person's own only its attention goes and the level stays.
SET = ('set_instead', 'set_used', 'set_dropped', 'set_row', 'set_row_used')
SET_OFF = ('set_off_instead', 'set_off_used', 'set_off_dropped', 'set_off_row', 'set_off_row_used')
SET_MISSING = ('set_gone', 'set_gone_used')
SENTENCES = dict(light_used='Fast did not finish, so Light was used.',
                 light_row_used='Fast did not finish for the last two videos, so Light was used.',
                 set_used='The chosen acceleration did not work, so this video was finished with "Light".',
                 set_dropped='The chosen acceleration did not work twice in a row, so the quality is back to "Light".',
                 set_row_used='The chosen acceleration did not work for the last two videos, so "Light" was used.',
                 set_off_used='The chosen acceleration did not work, so this video was finished with it off.',
                 set_off_dropped='The chosen acceleration did not work twice in a row, so it is off now. The quality stays the same.',
                 set_off_row_used='The chosen acceleration did not work for the last two videos, so this one was made without it.',
                 set_gone_used='The files of the chosen acceleration are gone, so this one was made without it.')
SET_REASON = 'The set chosen on the acceleration page did not finish this video.\n'
SET_OFF_REASON = 'The attention chosen on the acceleration page did not finish this video.\n'
SET_ROW = 'The set chosen on the acceleration page was given up before this video was made.'
SET_OFF_ROW = 'The attention chosen on the acceleration page was given up before this video was made.'
SET_GONE = 'A file of the set chosen on the acceleration page is not on this computer any more.'
ROW_REASON = 'Two videos before this one in the queue could not be made with the Fast level.'
IN_A_ROW = 2
PAUSE_SECONDS = 60.
MEMORY = (
    r'out of memory|OutOfMemory|MemoryError|Insufficient (?:currently )?available|crossed its RAM budget|paging file is too small'
    r'|(?:WinError|os error) (?:1455|112)\b|Cannot allocate memory|^(?:RAM|VRAM|GPU memory): [\d.]+ G')
ELSEWHERE = (
    r'No space left on device|disk (?:is )?full|Not enough disk space|Insufficient disk space|Disk quota exceeded'
    r'|PermissionError|Access is denied|Permission denied|Read-only file system'
    r'|^FreeVideo generation failed \(exit (?:137|-9|3221225786)\)$')
SAME_WITH_LIGHT = re.compile(MEMORY + '|' + ELSEWHERE, re.I | re.M)
NO_PIECE = re.compile(ELSEWHERE, re.I | re.M)


def notes(reason):
    """(code while it runs, code when it is done) of a video made with Light, or without the chosen set."""
    for codes, failed, row in ((SET, SET_REASON, SET_ROW), (SET_OFF, SET_OFF_REASON, SET_OFF_ROW)):
        if reason.startswith(failed):
            return codes[:2]
        if reason == row:
            return codes[3:]
    if reason == SET_GONE:
        return SET_MISSING
    return STRAIGHT if reason == ROW_REASON else AGAIN


def helps(error):
    """Whether this failure is the Fast level's own, so that Light is worth making."""
    text = str(error)
    return (isinstance(error, RuntimeError)
            and re.search('^' + re.escape(FAST_MODE_FAILED) + '$', text, re.M) is not None
            and SAME_WITH_LIGHT.search(text) is None)


def set_helps(error):
    """Whether the recommended level is worth making after this failure of a chosen set. A set may take more memory than the
    recommended level does; a disk or a folder fails for both."""
    return isinstance(error, RuntimeError) and NO_PIECE.search(str(error)) is None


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


def make_set(once, without, *, keeps_level, given_up, cancelled, ended, gone=lambda: False):
    """The same for a chosen set. once() makes the video with it; without(reason) makes it without, and answers as make does:
    (what was made, the code of a Fast level that did not finish either or None). `keeps_level`: the level is the person's
    own. `given_up`: the set was given up while this video waited, so it is not tried. gone(): a file of it is not on this
    computer (any more), which is no failure of the set. ended(failed) keeps how it did and says whether it is given up now;
    only a video that is finished once the set alone is off is held against it."""
    codes, row = (SET_OFF, SET_OFF_ROW) if keeps_level else (SET, SET_ROW)

    def untried(reason):
        made, note = without(reason)
        return made, note or notes(reason)[1]
    if given_up or gone():
        return untried(row if given_up else SET_GONE)
    try:
        made = once()
    except RuntimeError as error:
        if cancelled() or not set_helps(error):
            raise
        if gone():          # deleted while the video was being prepared
            return untried(SET_GONE)
        reason = (SET_OFF_REASON if keeps_level else SET_REASON) + str(error)[:3900]
        logging.warning('[FreeVideo] The chosen acceleration did not finish; making this video without it.')
    else:
        ended(False)
        return made, None
    made, note = without(reason)
    if note:
        return made, note
    return made, codes[2] if ended(True) else codes[1]
