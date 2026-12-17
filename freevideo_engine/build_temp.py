"""A package build whose own temporary folder cannot be deleted afterwards (Windows holds a file just written).

The wheel is already built then; the installer reports the step as failed. The same step is run again in a
completely new temporary folder, which nothing holds yet, a few times; any other failure is reported at once."""
import os
from pathlib import Path
import re
import time

TRIES = 3
# Windows error 145 (folder not empty), 32 (in use), 5 (access denied), in the build's own cleanup.
_FOLDER_NOT_EMPTY = re.compile(r'\[WinError 145\]|\(os error 145\)')
_BUSY = re.compile(r'\[WinError (?:32|5)\]|\(os error (?:32|5)\)')
_CLEANUP = re.compile(r'TemporaryDirectory|tempfile\.py|rmtree|editable_wheel|cmd_obj\.run|temporary', re.I)


def cleanup_failure(text):
    """145 (folder not empty) while a build removes its files is the failure by itself; 32 and 5 also name other
    things (a package file in use, a refused write), so they count only when the text names a temporary folder."""
    text = str(text or '')
    if _FOLDER_NOT_EMPTY.search(text):
        return True
    return _BUSY.search(text) is not None and _CLEANUP.search(text) is not None


def fresh(root, environ=None):
    """(environment, folder): the environment names a new, empty temporary folder for the child."""
    name = 'uv-%d-%d' % (os.getpid(), time.time_ns())
    folder = Path(root) / 'tmp' / name
    folder.mkdir(parents=True)
    environment = dict(os.environ if environ is None else environ, FREEVIDEO_BUILD_TEMP=name)
    for name in ('TMPDIR', 'TEMP', 'TMP'):
        environment[name] = str(folder)
    return environment, folder


def discard(folder):
    """Remove an abandoned temporary folder if it can be removed now; otherwise a later start does."""
    import shutil
    shutil.rmtree(folder, ignore_errors=True)


def sweep(root):
    """Folders left by earlier tries, older than a day."""
    base = Path(root) / 'tmp'
    try:
        for folder in base.glob('uv-*-*'):
            if time.time() - folder.stat().st_mtime > 86400:
                discard(folder)
    except OSError:
        pass
