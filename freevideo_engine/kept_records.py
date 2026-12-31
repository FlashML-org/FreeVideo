"""A second copy of the records an installation cannot be opened without.

A power loss, or a disk that lost data, can leave such a file empty, full of zeros or cut short. They are written
with save(..., durable=True), so a power loss leaves the former record or the new one, and mend() follows, which copies them.
It also runs before they are read: a damaged one gets its copy back, and the installation opens as it was instead of asking
to be set up again.
"""
import json
import logging
from pathlib import Path

from .long_paths import io_path
from . import monitoring

RECORDS = ('machine.json', 'launcher/installation.json')
OFFLINE = 'portable.json'   # an offline package's, beside its engine
FOLDER = 'launcher/kept'
DAMAGED = '.damaged'


def _read(path):
    """The record, None when there is no file, False when what is there is not a record. One that cannot be read now
    (permissions, a locked disk) raises OSError: it may be whole."""
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    except ValueError:
        return False
    return value if isinstance(value, dict) else False


def _offline(value):
    """Whether a portable.json is an offline package's: other programs have a file of that name too."""
    # Of any version: a later one may write its record in another form, and nothing is installed over that either.
    return 'schema_version' in value and 'source' in value and 'variant' in value


def offline(folder):
    """Whether this folder is an installation from offline packages. A damaged record still says so; one that is another
    program's does not."""
    try:
        value = _read(io_path(Path(folder) / OFFLINE))
    except OSError:
        return True         # it is there and cannot be read just now: nothing may be installed over it
    return value is not None and (value is False or _offline(value))


def mend_file(path, copy, ours=lambda value: True):
    """Put `copy` in the place of a damaged `path`, or bring the copy up to date with a whole one. True when it was mended.
    A record that is not there stays away: it was removed on purpose. One that is whole but not `ours` is neither copied nor
    replaced, and its older copy goes: another program's file has taken the name."""
    path, copy = io_path(path), io_path(copy)
    try:
        value = _read(path)
        if value is None:
            return False
        kept = _read(copy)
        if value is not False:
            if not ours(value):
                copy.unlink(missing_ok=True)
            elif kept != value:
                monitoring.save(copy, value, plain_paths=False, durable=True)
            return False
        if not kept or not ours(kept):
            return False
        copy.with_name(copy.name + DAMAGED).write_bytes(path.read_bytes())   # what was found, for a report
        monitoring.save(path, kept, plain_paths=False, durable=True)
    except OSError:
        return False
    logging.getLogger(__name__).warning('%s was damaged; its copy was put back', path.name)
    return True


def mend(engine):
    """Copy this installation's records, or put back the damaged ones; returns the names of those. Never raises."""
    engine = io_path(engine)
    if not engine.is_dir():
        return []
    kept = engine / FOLDER
    found = [Path(name).name for name in RECORDS if mend_file(engine / name, kept / Path(name).name)]
    if engine.name == 'engine' and mend_file(engine.parent / OFFLINE, kept / OFFLINE, _offline):
        found.append(OFFLINE)
    return found
