"""The online LoRA folders this installer builds beside a prepared model, and when they can go.

prepare() in lora_online_cache names a folder after the digest of its identity
(model manifest, the code that builds it, every adapter and strength), so each
new combination, strength or code update leaves another folder. Each holds the
adapter factors it built and names the folder of its model (model_folder); one an
earlier version made also holds hard links to, or copies of, the model's files.

A folder is ours only when its name is the digest it was built under, its
manifest names it, and every file is regular and listed by that manifest.
Removal takes exactly those files: a link only drops its count, so the model
it points at is never touched, and unknown files stay.

The KEPT last used stay, however old, and any used within the hour; the others go, and so
does one nothing can select again: its model manifest or the code that built it has changed. Making
one again takes seconds. Use is recorded as the manifest's modification time.
"""
import json
import os
from pathlib import Path
import re
import stat
import time

from .long_paths import io_path, plain, plain_errors

NAME = re.compile(r'vdn-online-lora-[0-9a-f]{24}')
LORA_FILE = re.compile(r'lora/(root|heads|\d{2})\.(safetensors|partial)')
ADALN_FILE = re.compile(r'adaln-tables-v2-[0-9a-f]{24}/(identity|producer)\.json|adaln-tables-v2-[0-9a-f]{24}/\d{2}\.(safetensors|json)'
                        # projections a Mac fetched into the folder of an earlier version, which its manifest does not list
                        r'|adaln/\d{2}\.safetensors')
MARKER = 'manifest.json'
MARKER_LIMIT = 64 << 20
KEPT = 3
# Another card's video may still read a folder that is not among the last used: half a day is longer than any video.
OTHER_CARD_SECONDS = 12 * 3600
# Two installations may use one model folder, each under a lease the other does not see. What the other
# may still be writing, or used within the hour, stays; a folder that only names its model, which another version built, half a day. One
# with the model's own files is of an earlier version: after an hour it goes.
WRITING_SECONDS = 3600
REPARSE_POINT = 0x400
# How lora_online_cache.prepare writes a folder: the digest of that file when what it writes last changed (0.7.8). Folders are
# named after it, and a kept first pass knows its model by its folder. The digest of the file as it is now would, with every
# correction there, build all of them again and make the first pass of every preview with a LoRA once more. A change to what
# is written gives this a new value; tests/test_lora_online.py asks at every change to the file.
WRITTEN_AS = '3a49f1665f9842ac73bf06899523f7012bf0f163567d40b9f92769a5cd99d942'
# The same for lora_names.py: its digest when it last read a file into other layers than before (before 0.7). Names that were refused
# until then leave the folders there are as they were.
NAMED_AS = '86f044a60c13bd35226f47207381729ae94595b11e260d797b3443ea987bcf44'


def redirected(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & REPARSE_POINT)


def safe_relative(value):
    return (isinstance(value, str) and value and '\\' not in value and ':' not in value
            and not value.startswith('/') and all(part not in ('', '.', '..') for part in value.split('/')))


@plain_errors
def listing(beside):
    """Real folders of this naming below beside, never through a link."""
    beside = io_path(beside)
    try:
        found = sorted(path for path in beside.iterdir() if NAME.fullmatch(path.name))
    except OSError:
        return []
    real = []
    for path in found:
        try:
            if not redirected(path.lstat()) and path.is_dir():
                real.append(Path(plain(path)))
        except OSError:                 # another program took it away since
            continue
    return real


@plain_errors
def manifest(folder):
    """The folder's manifest when it names this folder as its own, else None."""
    marker = io_path(folder) / MARKER
    try:
        info = marker.lstat()
        if redirected(info) or not stat.S_ISREG(info.st_mode) or info.st_size > MARKER_LIMIT:
            return None
        value = json.loads(marker.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if (not isinstance(value, dict) or not isinstance(value.get('lora_identity'), dict)
            or not isinstance(value.get('online_lora'), dict)
            or any(not isinstance(value.get(key, []), list) for key in ('groups', 'adaln_tables'))
            or str(value.get('source_id', ''))[:24] != Path(folder).name[len('vdn-online-lora-'):]):
        return None
    return value


def listed_names(value):
    """Relative names the manifest of a folder lists: groups, shared AdaLN tables and itself."""
    names = {MARKER}
    for group in value.get('groups', []):
        if isinstance(group, dict) and safe_relative(group.get('file')):
            names.add(group['file'])
    for table in value.get('adaln_tables', []):
        for row in (table.get('files') or []) if isinstance(table, dict) else []:
            if isinstance(row, dict) and safe_relative(row.get('file')):
                names.add(row['file'])
    return names


@plain_errors
def owned_files(folder):
    """Regular files of one folder that are ours, or [] when the folder is not ours."""
    value = manifest(folder)
    if value is None:
        return []
    names = listed_names(value)
    folder = io_path(folder)
    found = []
    for current, directories, files in os.walk(folder, followlinks=False):
        for name in list(directories):
            if redirected((Path(current) / name).lstat()):
                directories.remove(name)
        for name in files:
            path = Path(current) / name
            relative = path.relative_to(folder).as_posix()
            try:
                info = path.lstat()
            except OSError:
                continue
            if redirected(info) or not stat.S_ISREG(info.st_mode):
                continue
            if relative in names or LORA_FILE.fullmatch(relative) or ADALN_FILE.fullmatch(relative):
                found.append(Path(plain(path)))
    return found


def permitted(relative, group_names):
    """A planned name below an online folder: its manifest, an adapter file, a model group or an AdaLN table."""
    return (relative == MARKER or LORA_FILE.fullmatch(relative) is not None
            or ADALN_FILE.fullmatch(relative) is not None or relative in group_names)


def home(path):
    """The online folder a path lies in, or None."""
    return next((parent for parent in Path(path).parents if NAME.fullmatch(parent.name)), None)


def last_used(folder):
    try:
        return (io_path(folder) / MARKER).stat().st_mtime
    except OSError:
        return None


def touch(folder):
    """Record a use; never an error."""
    try:
        os.utime(io_path(folder) / MARKER)
    except OSError:
        pass


MOVED = ('ctime_ns', 'change_time_ns')


def same_file(now, noted):
    """Whether a file is the one a manifest noted: size, modification time and id as they were. A link made or removed
    elsewhere, or new permissions, only move its change time (hash_receipt's rule for the LoRA files themselves). Where that
    cannot be read, and for any other difference, the file is to be hashed."""
    return now == noted or (isinstance(noted, dict) and now.keys() == noted.keys() and None not in now.values()
                            and all(noted[key] == now[key] for key in now if key not in MOVED))


def renew(beside):
    """renew_notes, never an error: a note that is not renewed only costs the next video the time to read the file."""
    try:
        return renew_notes(beside)
    except (OSError, ValueError):
        return 0


@plain_errors
def renew_notes(beside):
    """Keep what the folders of an earlier version below beside noted about their files true after a file only gained or
    lost a link. One that names its model (model_folder) is checked by same_file and never written for that: its manifest is
    part of what a loaded engine and a preview are known by, and both would be made again.

    Folders of an earlier version link the model's files, and removing one changes the change time of all of them. The
    next video of each other folder then read the whole model again (over 20 GB) to prove it is still the same. Any other
    difference is left for the check that hashes. Returns how many files were noted anew."""
    from .model_folder import KEY
    from .monitoring import save
    from .storage import fingerprint
    renewed = 0
    for folder in listing(beside):
        value = manifest(folder)
        stamps = value.get('lora_file_stamps') if value else None
        if not isinstance(stamps, dict) or KEY in value:
            continue
        fresh = {}
        for name, noted in stamps.items():
            if not safe_relative(name) or not isinstance(noted, dict):
                continue
            try:
                now = fingerprint(folder / name)
            except (OSError, ValueError):
                continue
            if now != noted and same_file(now, noted):
                fresh[name] = now
        if not fresh:
            continue
        marker = io_path(folder) / MARKER
        try:
            used = marker.stat()
            save(marker, dict(value, lora_file_stamps=dict(stamps, **fresh)))
            os.utime(marker, ns=(used.st_atime_ns, used.st_mtime_ns))   # its time is when the folder was last used
            renewed += len(fresh)
        except OSError:
            continue
    return renewed


def outdated(value, current):
    """Whether nothing can select the folder of this manifest again. current holds the digests one built today would carry."""
    return any(value['lora_identity'].get(key) != digest for key, digest in current.items())


@plain_errors
def abandoned(folder, before):
    """The files of a folder without a manifest that only a stopped preparation, or a removal that left the time tables
    an earlier version had saved in it, can have left; [] when it holds anything else or was written after `before`."""
    folder = io_path(folder)
    if os.path.lexists(folder / MARKER):
        return []
    found, newest = [], folder.lstat().st_mtime
    for current, directories, files in os.walk(folder, followlinks=False):
        if any(redirected((Path(current) / name).lstat()) for name in directories):
            return []
        for name in files:
            path = Path(current) / name
            relative, info = path.relative_to(folder).as_posix(), path.lstat()
            if (redirected(info) or not stat.S_ISREG(info.st_mode)
                    or not (LORA_FILE.fullmatch(relative) or ADALN_FILE.fullmatch(relative))):
                return []
            found.append(Path(plain(path)))
            newest = max(newest, info.st_mtime)
    return found if newest <= before else []


@plain_errors
def remove(folder, files=None):
    """Remove one owned folder's files (or the given ones), then its empty directories. Bytes released by files that had
    no other link."""
    folder = io_path(folder)
    freed, left = 0, False
    # The manifest is what makes the folder ours, so it goes last, and only when every other file went.
    for path in sorted(owned_files(folder) if files is None else files, key=lambda p: p.relative_to(Path(plain(folder))).as_posix() == MARKER):
        if path.name == MARKER and path.parent == Path(plain(folder)) and left:
            continue
        try:
            info = io_path(path).lstat()
            io_path(path).unlink()
        except OSError:
            left = True
            continue
        freed += info.st_size if info.st_nlink == 1 else 0
    for current, directories, files in os.walk(folder, topdown=False, followlinks=False):
        try:
            Path(current).rmdir()
        except OSError:
            pass
    return freed


def lately(environ=os.environ):
    """Seconds since its last use in which a folder stays whatever the count: 0, or OTHER_CARD_SECONDS where several cards
    make videos, each under a lease of its own."""
    from .paths import data_root
    own = Path(environ.get('FREEVIDEO_LOCK_PATH') or data_root() / 'engine.lock')
    try:
        others = any(path != own for path in own.parent.glob('engine*-gpu-*.lock'))
    except OSError:
        others = True
    return OTHER_CARD_SECONDS if others or '-gpu-' in own.name else 0


@plain_errors
def prune(beside, current, keep=None, now=None, spare=None):
    """Remove the folders beside a prepared model that nothing can select again and all but the KEPT last used, never
    keep. Under the lease of the engine. Returns (folder, reason, bytes) rows."""
    from . import model_folder
    now = time.time() if now is None else now
    spare = lately() if spare is None else spare
    keep = None if keep is None else plain(Path(keep))
    removed, usable = [], []
    for folder in listing(beside):
        used, name = last_used(folder), plain(folder)
        if name == keep:
            usable.append((float('inf'), name))
        elif used is None:
            if left := abandoned(folder, now - max(spare, WRITING_SECONDS)):
                removed.append((name, 'left without a manifest', remove(folder, left)))
        elif (value := manifest(folder)) is None:
            continue
        elif outdated(value, current):
            if now - used >= max(spare, OTHER_CARD_SECONDS if model_folder.KEY in value else WRITING_SECONDS):
                removed.append((name, 'code or model changed', remove(folder)))
        else:
            usable.append((used, name))
    for used, name in sorted(usable, reverse=True)[KEPT:]:
        if now - used >= max(spare, WRITING_SECONDS):       # the other installation may be about to read it
            removed.append((name, 'not among the last %d used' % KEPT, remove(name)))
    return removed


def builders(cache):
    """The part of its identity a folder built today for this model has whatever its LoRAs are."""
    from .media_request import digest
    here = Path(__file__)
    return dict(source_manifest_sha256=digest(io_path(cache) / MARKER), implementation_sha256=WRITTEN_AS,
                index_sha256=digest(here.with_name('lora_cache.py')), names_sha256=NAMED_AS)


def tidy(cache, keep=None):
    """prune beside this model, as rows for the log; never an error. Also where no LoRA is used: one who never uses one
    again would otherwise keep the copies of the model an earlier version made on a disk without hard links."""
    try:
        beside = Path(cache).resolve().parent
        if not listing(beside):
            return []
        return [dict(event='lora_folder_removed', folder=Path(folder).name, reason=reason, bytes=freed)
                for folder, reason, freed in prune(beside, builders(cache), keep=keep)]
    except (OSError, ValueError):
        return []
