"""A LoRA file the person already has on this computer, as one more piece of the acceleration page: what it is, told by the same
check as a file behind a link (lora_repo.judge), and its place in the LoRA folder. The person's own file is never changed, moved
or deleted. On the same disk it only gets a second name in the folder, which takes no room and stays when theirs is deleted;
from another disk it is copied.
"""
import logging
import os
from pathlib import Path
import stat
import struct
import threading

from .system import windows

SUFFIX = '.safetensors'
CHUNK = 8 * 2**20


class Adding:
    """A file on its way into the LoRA folder. It can be given up until it gets its name there, and not after that, so nothing
    that is in the folder already has to be deleted again."""

    def __init__(self):
        self._first, self.stopped = threading.Lock(), False

    def stop(self):
        """Whether it is given up."""
        self.stopped = self.stopped or self._first.acquire(blocking=False)
        return self.stopped

    def check(self):
        from .lora_add import AddError
        if self.stopped:
            raise AddError('stopped')

    def keep(self):
        """From here on it is not given up any more."""
        from .lora_add import AddError
        if not self._first.acquire(blocking=False):
            raise AddError('stopped')


def head(path, size):
    """The header's bytes. ValueError when it is not a .safetensors file."""
    from .long_paths import io_path
    from .lora_repo import HEAD_BYTES
    with io_path(path).open('rb') as stream:
        start = stream.read(8)
        length = struct.unpack('<Q', start)[0] if len(start) == 8 else 0
        if not 2 <= length <= HEAD_BYTES or 8 + length > size:
            raise ValueError('Not a safetensors file')
        text = stream.read(length)
    if len(text) != length:
        raise ValueError('Not a safetensors file')
    return text


def _unread(error):
    """The log goes into reports, and the error's own text holds the file's name, which a person chose."""
    logging.warning('[FreeVideo] A LoRA file could not be read (%s %s)', type(error).__name__, getattr(error, 'winerror', None) or error.errno)


def _stamp(path):
    """Changes whenever the file was written to, or another took its place."""
    from .long_paths import io_path
    said = io_path(path).stat()
    return said.st_size, said.st_mtime_ns, said.st_ino


def offered():
    """The sizes of the files that are offered ready to use."""
    from .schemes import read
    return {row['source']['bytes'] for row in read.loras() if 'source' in row}


def look(path, targets=None):
    """What the file is, in the words of lora_repo.look with one file and no address (`targets`: as there). AddError when it cannot be read."""
    from . import lora_repo
    from .long_paths import resolved
    from .lora_add import AddError
    path = Path(path)
    if path.suffix.lower() != SUFFIX:
        raise AddError('not_safetensors')
    try:
        path = resolved(path)                       # a link to a file is the file it leads to
        stamp = _stamp(path)
        size = stamp[0]
        try:
            text, sha256 = head(path, size), None
            found = lora_repo.judge(text, size, targets)
            if not found['usable'] and size in offered():       # it may be one of those, which are known by what is in them
                sha256 = lora_repo._sha256(path)
                found = lora_repo.judge(text, size, targets, sha256)
        except (ValueError, RecursionError):
            found = dict(kind='unknown', usable=False, reason='unreadable')
        if found['kind'] == 'lora':
            found['target'] = lora_repo.target_of(list(found.pop('base', {}).values()), path.name)
        # Only a file that can be added is read to its end.
        row = dict(file=path.name, bytes=size, sha256=sha256 or lora_repo._sha256(path) if found['usable'] else '', **found)
        if _stamp(path)[:2] != stamp[:2]:
            raise AddError('changed')               # its header is of one file and its checksum of another
    except FileNotFoundError:
        raise AddError('gone') from None
    except OSError as error:
        _unread(error)
        raise AddError('unreadable') from None
    return dict(kind='file', path=str(path), stamp=stamp, host=None, repo='', revision=None, license={}, public=False, official=False,
                files=[row], chosen=row['file'] if row['usable'] else None)


def _why(error):
    """The reason of a step in the LoRA folder that failed. lora_add takes what it does not know for the network; there is none here."""
    from .lora_add import AddError, _failure
    if isinstance(error, FileNotFoundError):
        return AddError('no_folder')
    reason = error.reason if isinstance(error, AddError) else _failure(error).reason
    return AddError('not_writable' if reason == 'connection' else reason, getattr(error, 'verdict', None))


def _copy(path, staging, adding):
    """Theirs is read and ours written by hand: which of the two failed decides what is said."""
    from .long_paths import io_path
    from .lora_add import AddError
    try:
        source = io_path(path).open('rb')
    except FileNotFoundError:
        raise AddError('gone') from None
    except OSError as error:
        _unread(error)
        raise AddError('unreadable') from None
    with source, staging.open('xb') as output:
        while True:
            adding.check()
            try:
                chunk = source.read(CHUNK)
            except OSError as error:                    # its disk was taken out, or is failing
                _unread(error)
                raise AddError('unreadable') from None
            if not chunk:
                return
            output.write(chunk)


def _same(path, found):
    """Whether this is still the file that was looked at. One that was only touched, or whose disk numbers its files anew, is read again."""
    from .lora_add import AddError
    from .lora_repo import _sha256
    try:
        return _stamp(path) == found['stamp'] or _sha256(path) == found['files'][0]['sha256']
    except FileNotFoundError:
        raise AddError('gone') from None
    except OSError as error:
        _unread(error)
        raise AddError('unreadable') from None


def _synced(path):
    """Whether it is in a folder that OneDrive keeps: that takes no file with a second name, and may put the content away later."""
    from .long_paths import resolved
    return any(root and path.is_relative_to(resolved(root)) for root in map(os.environ.get, ('OneDrive', 'OneDriveConsumer', 'OneDriveCommercial')))


def _staged(path, staging, found, adding):
    """`path` under the staging name: the same file where the disk allows it, else a copy. Either is what was looked at, and not
    what another program has written there since."""
    from .long_paths import io_path
    from .lora_add import AddError, _free
    from .lora_repo import _sha256
    row = found['files'][0]
    try:
        # Windows deletes no read-only file, and all names of a file are so together: a second name would stay after a failed add.
        linked = not (windows() and (_synced(path) or not io_path(path).stat().st_mode & stat.S_IWRITE))
        if linked:
            os.link(io_path(path), staging)
    except FileNotFoundError:
        raise AddError('no_folder' if io_path(path).exists() else 'gone') from None
    except (OSError, NotImplementedError):
        linked = False                              # another disk, or one whose files have one name only
    if linked:
        if not _same(staging, found):
            raise AddError('changed')
        return
    if not _free(staging.parent, row['bytes'] + 2**30):
        raise AddError('disk_space')
    _copy(path, staging, adding)
    if _sha256(staging) != row['sha256']:
        raise AddError('incomplete' if _same(path, found) else 'changed')


def _inside(path, folder):
    """The file's name in the LoRA folder, its folders in it included, when it is in there already."""
    from .long_paths import resolved
    try:
        return path.relative_to(resolved(folder)).as_posix()
    except ValueError:
        return None


def place(found, folder, adding=None):
    """The name of the file in the LoRA folder, put there now unless it is there already. AddError when it cannot be, 'stopped'
    when `adding` was given up before: then nothing was put there."""
    from .lora_add import AddError, _drop, _stage, clean_name, finish
    from .lora_repo import checker_for, present
    row, path, folder, adding = found['files'][0], Path(found['path']), Path(folder), adding or Adding()
    there = _inside(path, folder)
    if there and not _same(path, found):
        raise AddError('changed')
    there = there or present(dict(folder=str(folder), source=row))
    if there:
        adding.keep()
        return there
    try:
        name = clean_name(row['file'])
    except AddError:
        name = 'lora-' + row['sha256'][:12] + SUFFIX
    staging = None
    try:
        staging = _stage(folder, 'no_folder')           # a disk that is not there says so in many ways
        _staged(path, staging, found, adding)
        adding.keep()
        return finish(staging, name, folder, checker=checker_for(row.get('target'), row['sha256']))
    except (AddError, OSError) as error:
        raise _why(error) from None
    finally:
        _drop(staging)
