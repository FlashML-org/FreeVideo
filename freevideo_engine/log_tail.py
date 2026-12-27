"""The end of a log or command output for a report: the home folder is hidden first, then the end is taken.

Cutting first can leave only the part of a path after the home folder's start (`\\name\\Desktop\\...`), which no
replacement of the whole home path recognizes afterwards."""
import re
from pathlib import Path

HOME_LABEL = '<HOME>'


def hide_home(text):
    """`text` with the home folder written as <HOME>, with either slash and in any case (Windows paths ignore case)."""
    try:
        home = str(Path.home())
    except (RuntimeError, OSError):
        return text
    parts = [part for part in re.split(r'[\\/]+', home) if part]
    if len(parts) < 2:
        return text
    # Joined as the redactor's own plain replacement would match it (inside a longer path too), but with one slash at
    # the start, so a long run of slashes costs one step per slash, and the name must end where a name ends.
    pattern = r'[\\/]+'.join(re.escape(part) for part in parts) + r'(?![\w.-])'
    if re.match(r'[A-Za-z]:$', parts[0]):
        flags = re.I
    else:
        flags = 0
        pattern = r'[\\/]' + pattern
    return re.sub(pattern, HOME_LABEL, text, flags=flags)


def tail(text, limit):
    """The last `limit` characters of `text` after the home folder has been hidden in all of it."""
    return hide_home(text or '')[-limit:]


def restore_home(text):
    """<HOME> written by hide_home, back as the home folder: for the redactor, whose rules know a path, not the label."""
    if HOME_LABEL not in text:
        return text
    try:
        return text.replace(HOME_LABEL, str(Path.home()))
    except (RuntimeError, OSError):
        return text


# How much more than it keeps a bounded read takes in, so a path cut by the bounds is whole in what is hidden.
WINDOW = 65536
# The first characters of a window that starts inside a path are dropped after hiding: they may be its tail end.
EDGE = 512


def hide_home_bytes(data):
    """`data` (UTF-8 bytes of any content) with the home folder hidden, other bytes unchanged."""
    return hide_home(data.decode('utf-8', errors='surrogateescape')).encode('utf-8', errors='surrogateescape')


def head_of(data, size):
    """The first `size` bytes of `data` that was read with WINDOW bytes beyond them, home folder hidden first."""
    # The window's last EDGE bytes may end inside a path, whatever hiding shortened: they are not kept.
    return hide_home_bytes(data)[:-EDGE][:size]


def end_of(data, size, *, from_middle=True):
    """The last `size` bytes of `data`, a read that began WINDOW bytes before where the kept end starts."""
    hidden = hide_home_bytes(data)
    if from_middle:
        hidden = hidden[EDGE:]
    return hidden[-size:]


TRACEBACK = 'Traceback (most recent call last):'
# Between two tracebacks of one failure (Python's own words).
CHAINED = ('The above exception was the direct cause of the following exception:',
           'During handling of the above exception, another exception occurred:')
# Before a traceback that is not why the program ended: it goes on after these, or was ending already.
BESIDE = ('Exception ignored', 'Exception in thread', '--- Logging error ---')
# How far back a log is read for its last error, and how many of its last lines are taken where it has no traceback.
ERROR_WINDOW = 65536
LAST_LINES = 40
_FRAME = re.compile(r'\s+File "')      # of a crash's own stack, printed without the word Traceback


def last_error(text):
    """(words, traced): what a process's log says about its end, for telling the kind of failure from it.

    A log also names files, earlier tries that were made up for and lines of progress; none of them is why it ended. The
    words are the messages of the last traceback, with those of the errors it came from, and what follows it: without
    the lines of the stack, which name files and functions. `traced` is False where the log has no traceback of the end (a
    crash outside Python, ended from outside, or the word Traceback is above what was kept of the log): then they are its
    last lines, without those of progress (one JSON object each)."""
    lines = [line for line in str(text or '')[-ERROR_WINDOW:].splitlines() if not line.startswith('{"')]
    starts = [n for n, line in enumerate(lines) if line.strip() == TRACEBACK]
    if not starts:
        return '\n'.join([line for line in lines if line.strip() and not _FRAME.match(line)][-LAST_LINES:]), False

    def before(n):
        return next((line.strip() for line in reversed(lines[:n]) if line.strip()), '')
    own = [n for n in starts if not before(n).startswith(BESIDE)]
    if not own:
        # Only errors beside the end have their first line here: the end's own is in the lines above them.
        return '\n'.join(_without_stacks(lines, True)[-LAST_LINES:]), False
    first, cut = own[-1], False
    while before(first) in CHAINED:
        earlier = [n for n in starts if n < first]
        if not earlier:
            first, cut = 0, True      # what it came from begins above what is left of the log
            break
        first = earlier[-1]
    return '\n'.join(_without_stacks(lines[first:], cut)), True


def _without_stacks(lines, stack):
    """The lines that are no stack's; `stack`: whether the first ones are of one whose start is not there."""
    kept = []
    for line in lines:
        if line.strip() == TRACEBACK or _FRAME.match(line):
            stack = True
        elif not line.strip() or stack and line.startswith(' '):
            continue
        else:
            stack = False
            kept.append(line)
    return kept


def said(error):
    """The words of an error to tell its kind by: of a worker that ended, only its last error (last_error), not all of
    its log; of any other, its message."""
    words = getattr(error, 'said', None)
    return words if isinstance(words, str) else str(error)
