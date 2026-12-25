"""An environment Windows does not let setup delete, because a program in it still runs or another one has a file open.

uv deletes the whole folder before it makes the environment again, and stops at the first file it may not delete. Windows lets
the file of a running program be renamed all the same, so what is there goes to a folder beside it, under the name that the
next start of FreeVideo finishes deleting (version_cleanup.finish_retired).
"""
import contextlib
import os
import re
import shutil
import uuid

from .long_paths import io_path

# The folders setup makes in `envs` and may make again.
NAMES = re.compile(r'unified|engine|encoder')
# uv, about a folder or file it was told to delete: denied, in use, or not empty because something in it stayed. The code is
# matched, as Windows writes the text in the system language.
NOT_CLEARED = re.compile(r'failed to remove (?:directory|file)\b.{0,600}?\(os error (?:5|32|145)\)', re.S)


def not_cleared(error):
    return NOT_CLEARED.search(str(error)) is not None


def set_aside(folder):
    """Move everything out of `folder`. What cannot be deleted yet stays beside it for a later start. `folder` is gone
    afterwards, or empty where a program has it open as a folder. Raises the OSError of the first file that may not be moved."""
    folder = io_path(folder)
    aside = folder.with_name('%s.retired-%s' % (folder.name, uuid.uuid4().hex[:8]))
    try:
        _move(folder, aside)
    finally:
        shutil.rmtree(aside, ignore_errors=True)


def _move(source, target):
    from .runtime_alias import is_junction
    try:
        os.rename(source, target)
        return
    except OSError:
        # A folder with an open file in it: one by one. A link is never entered.
        if source.is_symlink() or is_junction(source) or not source.is_dir():
            raise
    target.mkdir()
    for name in sorted(os.listdir(source)):
        _move(source / name, target / name)
    with contextlib.suppress(OSError):
        source.rmdir()
