"""Publish closed files without restarting downloads on Windows sharing locks."""
import errno
from pathlib import Path
import shutil
import time
from .system import windows
from .long_paths import io_path, plain


def in_use(error):
    """Whether Windows refused a file because another program has it open; a scanner or an indexer lets go of it in a moment.
    Opening a file goes through the C library, which leaves only its own number, not that of Windows."""
    number = getattr(error, 'winerror', None)
    return windows() and (number in (5, 32, 33) or number is None and getattr(error, 'errno', None) == errno.EACCES)


def publish(source, destination):
    source, destination = io_path(source), io_path(destination)
    for attempt in range(8):
        if destination.exists() or destination.is_symlink():
            raise FileExistsError('Destination already exists; both files retained: ' + plain(destination))
        try:
            source.rename(destination)
            return
        except OSError as error:
            if not in_use(error) or attempt == 7:
                raise
            # Defender/indexers can briefly open a just-closed model. Retry only
            # publication, never the transfer. Permanent permission errors stop.
            time.sleep(.1 * (attempt + 1))


# How long a stopped worker may take to let go of its files: it can still be returning many GiB of locked memory.
RETAIN_SECONDS = 30


def retain(source, destination, seconds=RETAIN_SECONDS):
    """Move a stopped attempt's file aside, waiting while Windows says another process still has it open.

    A log that stays open is copied instead: the next attempt empties it when it starts. Any other file raises, since
    one left behind could be read as the next attempt's own.
    """
    source, destination = Path(source), Path(destination)
    until, pause = time.monotonic() + seconds, .1
    while True:
        try:
            source.rename(destination)
            return
        except OSError as error:
            if not in_use(error):
                raise
            if time.monotonic() >= until:
                if source.suffix != '.log':
                    raise
                shutil.copyfile(source, destination)
                return
        time.sleep(pause)
        pause = min(1., pause * 2)
