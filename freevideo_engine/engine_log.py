"""The engine log's lines before a failure, for a report the page makes itself (a piece of music, a voice, a request
that never reached the video model): what the launcher's full export would show for it, without the export.

mark()            where the log ends now; a job keeps it when it fails, so the lines are the ones before that failure
excerpt(upto)     the last LIMIT bytes before `upto` (or before the end), home folder hidden first, then everything a
                  report leaves out (paths, prompts, credentials) taken out by the reports' own redactor
"""
from pathlib import Path

LIMIT = 16384


def path():
    from . import comfy_console
    return None if comfy_console.CURRENT is None else Path(comfy_console.CURRENT)


def mark():
    """The log's size now, or None when this process writes no log of its own."""
    found = path()
    try:
        return found.stat().st_size if found is not None else None
    except OSError:
        return None


def excerpt(upto=None, limit=LIMIT):
    """{'text', 'truncated', 'marked'}: the lines before `upto` (a mark() of this log), or the log's end; None without a log.
    A mark past the end (a log of an earlier start) reads as the end."""
    from . import log_tail
    from .diagnostics import Redactor, is_link
    found = path()
    if found is None or not found.is_file() or is_link(found):
        return None
    with found.open('rb') as stream:
        size = stream.seek(0, 2)
        marked = upto is not None and 0 <= upto <= size
        end = upto if marked else size
        start = max(0, end - limit - log_tail.WINDOW)
        stream.seek(start)
        data = stream.read(end - start)
    kept = log_tail.end_of(data, limit, from_middle=start > 0)
    truncated = start > 0
    text = kept.decode('utf-8', errors='replace')
    if truncated and '\n' in text:
        text = text.split('\n', 1)[1]   # a line cut by the start is not shown in part
    return dict(text=Redactor().text(text, engine=True), truncated=truncated, marked=marked)
