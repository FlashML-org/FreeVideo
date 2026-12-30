"""Which model installed beside the installation's own (beside_install) nothing uses, for the storage row of the launcher's settings.

In use is what the set in use on the acceleration page is made with, what the recommended set is made with where nothing is
chosen (chosen_model.usual), what a video that waits or is being made was added with, and what a long video that is not
finished was begun with. What cannot be read now counts as in use. A set that a person only saved does not keep a model: it is
named (`sets`), and choosing it offers the download again.
"""
import json
import os
from pathlib import Path
import re
import stat

from .long_paths import io_path, resolved
from .shared_file import read_text

READY_MADE = ('light', 'fast', 'original')      # the sets that need no saving (accel_bench.SETS); the window has their names
WAITING = ('waiting', 'queued', 'running', 'cancelling')      # agent.jobs.ACTIVE, which the launcher's Python cannot import
MODEL_KEY = 'freevideo_model'                   # generation.MODEL_KEY, the same
CONTINUES = ('continue_from', 'refine_from', 'upscale_from', 'region_edit')


def spare(root, graphs=None, *, spec=None):
    """[{model, bytes, sets}] of the models beside the installation's own that can be deleted. `sets`: the ready-made ones as {id}
    and the saved ones as {name} that are made with it. `graphs`: what the running service has in its queue, from a call that
    raises when that cannot be known; None: no service runs."""
    from . import beside_install
    root, spec = Path(root), spec or beside_install.catalog()
    found = []
    for name in spec['models']:
        places = beside_install.folders(root, name, spec=spec)
        # One that is partly on a disk that is not connected would only be deleted in part.
        if not places or beside_install.installed_away(root, name, spec=spec) or beside_install.needed(root, name, spec=spec) or used(root, name, graphs, spec=spec):
            continue
        size = held_bytes(root, places)
        if size:
            found.append(dict(model=name, bytes=size, sets=_sets_with(root, name)))
    return found


def stamp(root):
    """Changes when what `spare` looks at may have; None without a model beside the installation's own. Cheap: it is asked again and again."""
    from . import beside_install, beside_places
    root = Path(root)
    if not any(beside_install.folders(root, name) for name in beside_install.catalog()['models']):
        return None
    watched = [root / 'machine.json', root / 'accel.json', root / 'chains', root / 'prepared', *beside_places.others(root)]
    try:
        watched.append(_output(root) / 'FreeVideo' / '.agent' / 'jobs')
    except (OSError, ValueError, KeyError, TypeError):
        pass

    def when(path):
        try:
            return io_path(path).stat().st_mtime_ns
        except OSError:
            return None
    return [when(path) for path in watched]


def used(root, name, graphs=None, *, spec=None):
    """Whether something is made with this model, or will be; True also where that cannot be said now."""
    try:
        return _chosen(root, name) or _waits(root, name, graphs) or _unfinished(root, name, spec)
    except Exception:                           # noqa: BLE001 - whatever cannot be read, the model stays
        return True


def held_bytes(root, places):
    """What deleting these folders (beside_install.folders) gives back: 0 when one is a link to another place, and nothing for a file that
    another folder holds as well."""
    from .variant_cleanup import redirected
    total, base = 0, io_path(Path(root) / 'prepared')
    try:
        for folder in (base, *(io_path(base / each) for each in places)):
            if redirected(folder.lstat()):
                return 0
        for each in places:
            for current, _, files in os.walk(io_path(base / each)):
                for file in files:
                    info = os.lstat(os.path.join(current, file))
                    total += info.st_size if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 else 0
    except OSError:
        return 0
    return total


# --- the acceleration page ---------------------------------------------------------------------------------------------------
def _pieces(kept):
    from .accel_use import _data
    return _data(kept)


def _made_with(data, stack, name):
    """Whether a stack needs this model; None: a piece of it is not known here."""
    pieces = [data['pieces'].get(row.get('id')) for row in stack]
    if any(((piece or {}).get('package') or {}).get('model') == name for piece in pieces):
        return True
    return None if None in pieces else False


def _usual(root):
    """The model of a request that names none; '' for the installation's own."""
    from .chosen_model import usual
    return usual(json.loads(read_text(io_path(Path(root) / 'machine.json'))))[0]


def _chosen(root, name):
    from .accel_sets import Sets
    kept = Sets(root).read()
    if kept.get('damaged'):
        return True
    data = _pieces(kept)
    # A level that waits for its files is about to have them.
    if any(_made_with(data, row['stack'], name) is not False for row in (kept['using'], kept.get('wanted'), *(kept.get('waiting') or {}).values()) if row):
        return True
    if any(_made_with(data, stack, name) is not False for stack in _changed(root, kept, data)):
        return True
    return not kept['using'] and _usual(root) == name


def _changed(root, kept, data):
    """The stacks of the five quality levels a person changed: videos are made with them as with the one in use."""
    from . import level_choices, levels
    from .accel_page import any_machine
    from .accel_sets import Sets
    from .accel_use import shown
    kept = levels.whole(kept)
    if not kept['levels'] or not shown():
        return []
    sets = Sets(root)
    known = levels.Levels(sets, data, sets.remembered().get('machine') or any_machine(data), level_choices.choices(data))
    return [found[0] for name in levels.BUILT_IN if name in kept['levels'] and (found := known.built_in(kept, name))]


def _sets_with(root, name):
    """The sets a person can choose that are made with this model; none where there is no page to choose them on."""
    from .accel_use import shown
    if not shown():
        return []
    from .accel_bench import Bench
    from .accel_page import any_machine
    from .accel_sets import Sets
    try:
        sets = Sets(root)
        kept = sets.read()
        data = _pieces(kept)
        bench = Bench(data, sets.remembered().get('machine') or any_machine(data))
        return ([dict(id=ready) for ready in READY_MADE if _made_with(data, bench.ready_made(ready), name)]
                + [dict(name=row['name']) for row in kept['sets'] if _made_with(data, row['stack'], name)])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def at_work(root, name, graphs=None, *, spec=None):
    """Whether a video that waits or is being made is made with this model, a long one between two of its parts too. One that
    stands still is not: it says what it lacks when somebody goes on with it."""
    from .chain_store import ACTIVE
    try:
        return _waits(root, name, graphs) or _unfinished(root, name, spec, only=ACTIVE)
    except Exception:                           # noqa: BLE001 - whatever cannot be read, the model stays for now
        return True


def asks_for(root, words):
    """Whether a video that waits or is being made, a long one between two of its parts too, says one of these words: the name of a
    LoRA's file wherever it lies, the row it was added as, a mode."""
    from .chain_store import ACTIVE
    words = {word.lower() for word in words if word}

    def says(value):
        if isinstance(value, dict):
            return any(map(says, value.values()))
        if isinstance(value, (list, tuple)):
            return any(map(says, value))
        if not isinstance(value, str):
            return False
        if value.lower() in words or value.replace('\\', '/').rsplit('/', 1)[-1].lower() in words:
            return True
        if value[:1] in ('{', '['):             # the LoRAs of a request are written as one text
            try:
                return says(json.loads(value))
            except (ValueError, RecursionError):
                pass
        return False
    from .installed_files import recorded
    try:
        # Without a record no page was ever open here, and nothing waits.
        if recorded(root) is not None and any(says(row) for row in _jobs(_output(root) / 'FreeVideo' / '.agent' / 'jobs')):
            return True
        folder = io_path(Path(root) / 'chains')
        records = [json.loads(read_text(path)) for path in sorted(folder.glob('c-*.json')) if re.fullmatch('c-[0-9a-f]{12}', path.stem)]
        return any(record.get('forgotten') is not True and record['state'] in ACTIVE and says(record['snapshot']) for record in records)
    except Exception:                           # noqa: BLE001 - whatever cannot be read, the file stays for now
        return True


# --- videos that wait or are being made ----------------------------------------------------------------------------------------
def _output(root):
    from .installed_files import recorded
    return io_path(Path(recorded(root)['files']) / 'output')


def _waits(root, name, graphs):
    for graph in graphs() if graphs is not None else ():
        if not graph:
            return True                         # listed without its request
        for node in graph.values():
            inputs = node['inputs']
            if inputs.get(MODEL_KEY) == name:
                return True
            if node.get('class_type') == 'FreeVideoGenerate' and not inputs.get(MODEL_KEY) and (
                    any(inputs.get(key) for key in CONTINUES) or _usual(root) == name):
                return True
    for row in _jobs(_output(root) / 'FreeVideo' / '.agent' / 'jobs'):
        if _job_with(root, row, name):
            return True
    return False


def _jobs(folder):
    """The jobs that are not over, as the job store reads them when it starts (agent.jobs.Jobs.load)."""
    rows = {}

    def take(row):
        before = rows.get(row['id'])
        if before is None or row.get('_receipt_revision', 0) >= before.get('_receipt_revision', 0):
            rows[row['id']] = row
    if not folder.is_dir():
        return []
    for path in sorted(folder.glob('b*.json')):
        if re.fullmatch('b[0-9a-f]{32}', path.stem):
            for row in json.loads(read_text(path))['jobs']:
                take(row)
    for path in sorted(folder.glob('j*.json')):
        take(json.loads(read_text(path)))
    for path in sorted(folder.glob('j*.pending')):
        try:
            row = json.loads(read_text(path))
        except ValueError:
            continue                            # its writing was interrupted: the one before it counts
        take(row)
    return [row for row in rows.values() if row['status'] in WAITING]


def _job_with(root, row, name):
    if row['kind'] != 'generate':
        return False
    asked = (row.get('acceleration') or {}).get('request') or {}
    if asked.get('model') == name:
        return True
    # One that goes on from another video is made with that one's model.
    return any(row['spec'].get(key) for key in CONTINUES) or not asked.get('model') and _usual(root) == name


# --- long videos that are not finished -------------------------------------------------------------------------------------------
def _unfinished(root, name, spec, only=None):
    from . import beside_install, chain_store
    folder = io_path(Path(root) / 'chains')
    if not folder.is_dir():
        return False
    records = [json.loads(read_text(path)) for path in sorted(folder.glob('c-*.json')) if re.fullmatch('c-[0-9a-f]{12}', path.stem)]
    inside = [Path(resolved(Path(root) / 'prepared' / each)) for each in beside_install.folders(root, name, spec=spec)]
    for record in records:
        if record.get('forgotten') is True or only and record['state'] not in only:
            continue
        blocks = record['blocks']
        begun = next((row for row in blocks if row['state'] == 'done'), None)
        if record['state'] not in chain_store.ACTIVE and (begun is None or all(row['state'] == 'done' for row in blocks)):
            continue                            # over, or nothing of it was made
        source, asked = blocks[0].get('after'), record['snapshot']['prompt'][record['node']]['inputs'].get(MODEL_KEY)
        if isinstance(source, dict):            # goes on from another video, with that one's model
            if 'work' not in source or _work_with(_output(root), source['work'], records, inside):
                return True
        elif asked == name or not asked and (_work_with(_output(root), begun['output'], records, inside) if begun else _usual(root) == name):
            return True
    return False


def _work_with(output, work, records, inside):
    """Whether a finished video was made with weights in these folders, by the request saved beside it; one that was joined from
    parts is asked for its first. True where nothing says so, False where the video itself is gone: nothing goes on from it."""
    for _ in range(2):
        video = output / work
        try:
            command = json.loads(read_text(video.parent / 'comfy-request.json'))['command']
        except FileNotFoundError:
            if not video.is_file():
                return False
            work = next((_first(record) for record in records if record.get('output') == work), None)
            if work is None:
                return True
            continue
        if '--cache' not in command:
            return False
        cache = Path(resolved(command[command.index('--cache') + 1]))
        return any(folder in (cache, *cache.parents) for folder in inside)
    return True


def _first(record):
    """The first part a joined video was made of."""
    if record.get('forgotten') is True:
        return next(iter(record.get('segments') or []), None)
    return record['blocks'][0].get('output')
