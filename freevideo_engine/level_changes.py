"""Changes of the quality levels that are not written yet. A video asked for meanwhile is made with what was chosen: whoever asks for
one, by whatever way, waits here for a moment, and is told where it takes longer. Never is one made with the level before without a word.

A change is under way in the service (the pages of accel_web, `watch`) or in the launcher, another program, which leaves a mark beside the
levels while it has one (`Mark`). What is asked for carries the numbers of its level from then on (levels.numbers): a later change of the
level changes nothing that waits."""
import asyncio
import os
import re
import time
from pathlib import Path

from .long_paths import io_path

FILE = 'accel-changing'
LOST = 30.          # seconds after which a mark is one of a launcher that was ended: the longest it waits to know the computer
WAIT = 6.           # and the longest anybody waits here
LOOK = .05
CODE = 'level_unsaved'
WORDS = 'Not started: the change to the quality level is not saved yet. Try again in a moment.'
# What makes a video or a part of one: from the pages, a card, the assistant, a script.
MAKES = re.compile(r'(?:/api)?(?:/prompt|/freevideo/chain|/freevideo/tasks/v1|/freevideo/.+/(?:run|jobs|reshoot|retakes?|productions|drama|generate))\Z')

_watched = []


def watch(under_way):
    """`under_way()`: whether the service itself has such a change. Gives the way to end it."""
    _watched.append(under_way)
    return lambda: under_way in _watched and _watched.remove(under_way)


class Mark:
    """The launcher's: there from the press on, until the thread that writes the levels has done it."""

    def __init__(self, folder):
        self.path = Path(folder) / FILE

    def begin(self):
        try:
            io_path(self.path).write_bytes(b'')
        except OSError:
            pass                    # a disk that takes nothing takes no change either, which the page says

    def end(self):
        try:
            os.unlink(io_path(self.path))
        except OSError:
            pass


def marked(folder):
    try:
        return abs(time.time() - io_path(Path(folder) / FILE).stat().st_mtime) < LOST
    except OSError:
        return False


def under_way(folder):
    return any(one() for one in list(_watched)) or marked(folder)


async def settled(root, seconds=None):
    """Wait until everything that was chosen is a level's, WAIT seconds at most; whether it is."""
    end = time.monotonic() + (WAIT if seconds is None else seconds)
    while under_way(root()):
        if time.monotonic() >= end:
            return False
        await asyncio.sleep(LOOK)
    return True


def gate(web, root):
    """The one place every request for a video passes."""
    @web.middleware
    async def once_settled(request, handler):
        if request.method == 'POST' and MAKES.match(request.path) and not await settled(root):
            return web.json_response(dict(error=dict(code=CODE, type=CODE, message=WORDS), code=CODE, node_errors={}), status=409)
        return await handler(request)
    return once_settled
