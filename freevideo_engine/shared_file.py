"""A small file one process writes again and again while others read it.

Windows does not let a file be replaced while another program has it open, and a reader can be refused for the moment
the file is being replaced; an antivirus scan of a file just written does the same. Each is over in a moment, so both
sides try again, a few times. What is still refused then (or refused for another reason) is raised as it is.
Standard library only.
"""
import os
from pathlib import Path
import time

from .system import windows

TRIES = 8               # 2.8 seconds in all
WAIT_SECONDS = .1


def _patiently(action, sleep, tries):
    for attempt in range(tries):
        try:
            return action()
        except PermissionError:
            # Elsewhere a refusal is the folder's permissions, which waiting does not change.
            if not windows() or attempt == tries - 1:
                raise
            sleep(WAIT_SECONDS * (attempt + 1))


def replace(source, target, *, sleep=time.sleep, tries=TRIES):
    """os.replace for a target others may be reading."""
    _patiently(lambda: os.replace(source, target), sleep, tries)


def retry_set_aside(folder):
    """Give the records of ``folder`` that were set aside as invalid (<name>.json.bad-<id>) their names back, for the
    caller to check again: an earlier version sets aside what a later one wrote, and the later one can read it."""
    try:
        found = sorted(Path(folder).glob('*.json.bad-*'), key=lambda path: path.stat().st_mtime, reverse=True)
    except OSError:
        return
    for path in found:
        target = path.with_name(path.name.rsplit('.bad-', 1)[0])
        try:
            if not os.path.lexists(target):
                path.rename(target)
        except OSError:
            continue


def read_text(path, *, sleep=time.sleep, tries=TRIES):
    """The text of a file another process may be replacing. tries=1: for a window or page that looks again by itself and must
    not stand still."""
    return _patiently(lambda: Path(path).read_text(encoding='utf-8'), sleep, tries)
