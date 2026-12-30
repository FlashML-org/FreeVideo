"""Which files of the video model an installation has, for each precision: read only, and without reading a weight.

The installer checks every file once and notes it (verified-models.json; an offline installation: portable-verified.json), and
the download queue notes what it fetched in a file of its own (verified-queue.json), as only the downloader writes there.
Here a file counts when such a note still fits it. Size, modification time and SHA-256 decide: a hard link, a backup or a virus
scanner changes the other marks (`fast_pack.LOOSE_KEYS`) and not the content, and reading some 40 GB again for that would
only make the person wait. A file without a fitting note is `unsure`: it has to be read once before it counts.
Nothing here downloads or decides, and only `note` writes; the lists of files are the installer's own.
"""
import json
import os
from pathlib import Path
import stat
import time

from .long_paths import io_path, plain, plain_errors

SCALES = {'int8': 'int8_convrot', 'fp8': None, 'bf16': None}     # precision: the prepared variant (fp8: by the graphics card)
STATES = ('ready', 'unsure', 'partial', 'absent', 'other')      # other: something else has the name
QUEUE_NOTES = 'verified-queue.json'


def _read(path, tries=5):
    """A JSON object, {} when there is no file or it is damaged. A file another program holds for a moment (a virus scanner on
    Windows) is asked again; OSError when it still cannot be read, so that nobody takes that for an empty one."""
    for left in reversed(range(tries)):
        try:
            value = json.loads(io_path(path).read_text(encoding='utf-8'))
            return value if isinstance(value, dict) else {}
        except (FileNotFoundError, NotADirectoryError, ValueError):
            return {}
        except OSError:
            if not left:
                raise
            time.sleep(.1)


def _json(path):
    try:
        return _read(path, 3)
    except OSError:
        return {}


def place(engine_root):
    """Where an installation keeps its models, from its machine.json; None when it has none that can be read."""
    machine = _json(Path(engine_root) / 'machine.json')
    if not all(isinstance(machine.get(name), str) and machine[name] for name in ('model_root', 'encoder_model_root')):
        return None
    return dict(root=Path(engine_root), models=Path(machine['model_root']), encoder=Path(machine['encoder_model_root']),
                cache=machine.get('cache') if isinstance(machine.get('cache'), str) else None)


@plain_errors
def rows(where, precision, capability, *, sampling=False):
    """The files `precision` runs from, as the installer lists them, each with the `path` it has or would get."""
    from . import prepared_model
    from .bootstrap import installation_model_files, model_target
    from .model_folder import without_held
    if precision not in SCALES:
        raise ValueError('No files are listed for this precision: ' + str(precision))
    chosen = None
    if precision != 'bf16':
        chosen = prepared_model.select(tuple(capability), where['root'], scale_granularity=SCALES[precision])
        if chosen is None:
            raise ValueError('No prepared model for this precision')
        used, prefix = where.get('cache'), Path(chosen['cache']).relative_to(chosen['directory'])
        if used and Path(used).parts[-len(prefix.parts) - 1:] == (Path(chosen['directory']).name, *prefix.parts):
            # The variant in use may lie in another installation's folder, which this one shares.
            folder = Path(used).parents[len(prefix.parts) - 1]
            chosen = dict(chosen, directory=plain(folder), cache=plain(folder / prefix))
    found, seen = [], set()
    for row in without_held(installation_model_files(chosen, None, sampling, where['models']), chosen):
        path = model_target(row, where['models'], where['encoder'], Path(chosen['directory']) if chosen else None)
        if str(path) not in seen:
            seen.add(str(path))
            found.append(dict(row, path=path))
    return found


def notes(engine_root):
    """{path: [what was noted about the file]}. An offline installation notes paths below its own folder."""
    engine_root, found = Path(engine_root), {}
    for name in ('verified-models.json', QUEUE_NOTES):
        for path, row in _json(engine_root / name).items():
            found.setdefault(path, []).append(row)
    for path, row in _json(engine_root / 'portable-verified.json').items():
        found.setdefault(str(engine_root.parent / path), []).append(row)
    return found


def fetched(path, notes):
    """Whether the queue put this file there."""
    return any(isinstance(note, dict) and note.get('ours') is True for note in notes.get(str(path), []))


def note(engine_root, row, *, ours=False):
    """Note a file that has just passed its check; `ours`: the queue put it there, so it may take it away again. Only the
    process that runs the queue calls this. OSError when the notes so far cannot be read: they are never written over."""
    from .monitoring import save
    from .provision import file_identity
    ledger = Path(engine_root) / QUEUE_NOTES
    save(ledger, dict(_read(ledger), **{str(row['path']): dict(file_identity(row['path'], row), ours=ours)}), durable=True)


def state(row, notes):
    """(state, bytes there) of one file."""
    from .fast_pack import LOOSE_KEYS
    from .provision import file_identity
    path = row['path']
    try:
        info = os.stat(io_path(path))
        size = info.st_size if stat.S_ISREG(info.st_mode) else None
    except (FileNotFoundError, NotADirectoryError):
        info = size = None
    except (OSError, ValueError):
        return 'unsure', 0                # refused just now: not the same as absent
    try:
        if size is None:
            if info is not None or os.path.islink(io_path(path)):
                return 'other', 0         # a link to a drive that is not connected, or a folder: nothing can be put there
            partial = io_path(path.with_name(path.name + '.partial'))
            size = min(partial.stat().st_size, row['bytes']) if partial.is_file() else 0
            return ('partial' if size else 'absent'), size
        if size != row['bytes']:
            return 'other', 0
    except (OSError, ValueError):
        return 'absent', 0
    noted = notes.get(str(path)) or notes.get(str(path.resolve())) or []
    try:
        now = file_identity(path, row)
    except (OSError, ValueError):
        return 'unsure', size             # there, and cannot be looked at just now
    kept = [key for key in now if key not in LOOSE_KEYS and now[key] is not None]
    same = lambda one: isinstance(one, dict) and all(one.get(key) == now[key] for key in kept)
    if any(isinstance(one, dict) and same(one.get('damaged')) for one in noted):
        return 'other', 0                 # read, and not what was published (beside_install.mark_damaged)
    fits = any(map(same, noted))
    return ('ready' if fits else 'unsure'), size


def look(engine_root, precision, capability, *, sampling=False):
    """dict(bytes, have_bytes, ready, files) of a precision in this installation, or None without one.

    `files`: every file with its `state`; `have_bytes` leaves out what is not yet checked only when it is not there at all.
    The same content (SHA-256) under two names is counted once, by the one that is there."""
    where = place(engine_root)
    if where is None:
        return None
    noted, files, need, here = notes(engine_root), [], {}, {}
    for row in rows(where, precision, capability, sampling=sampling):
        said, there = state(row, noted)
        files.append(dict(row, state=said, have=there))
        same = row.get('sha256') or row.get('download_sha256') or row.get('git_blob')
        need[same], here[same] = row['bytes'], max(there, here.get(same, 0))
    return dict(bytes=sum(need.values()), have_bytes=sum(here.values()), ready=all(row['state'] == 'ready' for row in files), files=files)
