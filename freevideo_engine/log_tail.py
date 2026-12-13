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
