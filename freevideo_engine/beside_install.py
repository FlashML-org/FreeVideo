"""Install a prepared model beside an installation's own: `python -m freevideo_engine.beside_install --root DIR MODEL [PACKAGE ...]`.

beside_models.json says which model and acceleration LoRA a request that names none is made with, where they are installed
(`default`, null for the installation's own: chosen_model.usual), and the first version of FreeVideo that knows them (`since`).
It names the repository once and for each model its packages: `base`, the weights without an acceleration LoRA, which are here
once, and small ones beside it. A package lists every file with its SHA-256 and says what it is:
    lora     an acceleration LoRA: the file of its weight change and its time shifts (weight_delta)
    sparse   sparse attention: its settings file and the lengths it was measured for
    upgrade  the change that makes the base out of the installation's own whole weights (`from`: their SHA-256 by file). Where
             those are here, the weight files of the base are not fetched: a layer is read from the whole file and the change
             (weight_own, model_folder.share), and nothing of the installation's own model is written, moved or noted in its
             folder. Anywhere else, and for each file that is another one, the base's own is fetched
Sampling tables few requests use are not in a package: the request that needs one fetches it (sampling_assets). Those of the
usual eight steps are in the base for a video without reference sound, and those an acceleration LoRA is made for come with it
(method_tables): once installed it needs no network.

The folder of a package is named by what the engine reads of it, so a later publication that adds a package, or changes a
text, leaves the weights that are there where they are. One that no longer brings files it once did, with the others as they
were, says the name it had in `called`: where they are, they stay and are used.

Every file is read once when it is new and then noted (notes_file, as video_weights notes the usual model's); a whole one is
not fetched again, so an interrupted installation goes on. One that is not what was published is replaced, alone. What cannot
go on is a Stopped, with a word for the page.

Packages are saved in `prepared` of the installation, or on another disk the person chose (save_elsewhere, beside_places). One
whose disk is not connected is `away`: neither missing nor fetched again.

machine.json names a model or its LoRA under `models` (chosen_model) only while all of its files are there; the
installation's own model stays the one a request without a name is made with."""
import argparse
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from contextlib import contextmanager, suppress
import errno
import hashlib
import json
import logging
import os
import re
from pathlib import Path, PurePosixPath
import shutil
import sys
import threading
import time

from . import beside_places, disk_space, video_weights
from .long_paths import io_path, plain, resolved
from .monitoring import on_disk
from .shared_file import patiently

RESERVE, SMALL_RESERVE = 15 * 10**9, 2 * 10**9      # left free beside a second model: an update and a long video still fit; beside less than that
INSTALLED = 'installed'     # among the notes: the packages that were whole
NOTE_SECONDS = 5.       # between two savings of the notes: what a power cut loses of them is read again
READS_FASTER = 20       # a byte that is only read to be sure of it counts this much less than one that is fetched
SMALL, AT_ONCE = 64 * 2**20, (6, 2)     # files up to this size, and larger ones, that are fetched at a time (as provision does)
LOOKED_AT_TRIES = 20    # shared_file: 19 seconds in all, for an antivirus that looks at a large file put in its place a moment ago
FULL = (errno.ENOSPC, errno.EDQUOT)


class Stopped(RuntimeError):
    """The installation cannot go on now; what is whole stays, and the next call goes on from there. `reason`:
    disk_space (needed_bytes, free_bytes, folder), disk_away (folder, name: the disk that holds a package is not connected),
    offline, source_failed, integrity_failed, write_failed, in_use (another program holds a file), busy (another process installs), not_published."""

    def __init__(self, reason, message='', **details):
        super().__init__(message or reason)
        self.reason, self.details = reason, details


class _Ended(Exception):
    """Another file of this installation could not be fetched."""


class NotEnoughDisk(Stopped):
    def __init__(self, need, free, folder=None):
        super().__init__('disk_space', 'Not enough free disk space for this model: %.1f GB needed, %.1f GB free' % (need / 1e9, free / 1e9),
                         needed_bytes=need, free_bytes=free, **(dict(folder=str(folder)) if folder else {}))


def catalog():
    spec = json.loads(Path(__file__).with_name('beside_models.json').read_text(encoding='utf-8'))
    if problems := second_passes(spec):
        raise ValueError('beside_models.json: ' + '; '.join(problems))
    return spec


def second_passes(spec):
    """What is wrong with the second-pass counts the acceleration LoRAs of this catalogue name: no video begins with one."""
    from .two_pass import second_pass_steps
    problems = []
    for name, model in spec.get('models', {}).items():
        for package, about in model['packages'].items():
            lora = about.get('lora') or {}
            try:
                second_pass_steps(lora.get('refine_steps'), lora.get('steps'))
            except ValueError as error:
                problems.append('%s/%s: %s' % (name, package, error))
    return problems


def offered(spec=None):
    """[(model, package)] a person can ask for by itself; none before they are published. The base goes with each of them, and
    what only turns weights that are installed into others is no choice."""
    spec = spec or catalog()
    if not spec.get('repo') or not spec.get('revision'):
        return []
    return [(name, package) for name, model in spec['models'].items() for package, about in model['packages'].items()
            if not about.get('upgrade')]


def instead(spec, name, lora):
    """The other acceleration LoRAs of this model for the usual counts of steps, in the catalogue's order: an update that cannot
    fetch `lora` leaves a computer with the one it has. An earlier usual one therefore stays in the catalogue."""
    from .two_pass import TWO_PASS_BASE_STEPS, second_pass_steps
    return [package for package, about in spec['models'][name]['packages'].items()
            if package != lora and about.get('lora') and about['lora'].get('steps', TWO_PASS_BASE_STEPS) == TWO_PASS_BASE_STEPS
            and about['lora'].get('refine_steps') in (None, second_pass_steps())]


def copied(spec):
    """{repo, revision} of our ModelScope copy, as network.modelscope_mapping reads it (with a `file`), or {} while there is none.
    beside_models.json names it by its address, as the other packs do (fast_pack.remote)."""
    found = re.fullmatch(r'https://(?:www\.)?modelscope\.cn/models/([^/]+/[^/]+)/resolve/([^/]+)', spec.get('modelscope') or '')
    return dict(repo=found[1], revision=found[2]) if found else {}


def banks(spec=None):
    """The sampling tables fetched on demand, as sampling_assets.tables reads them; none before they are published."""
    spec = spec or catalog()
    if not spec.get('repo') or not spec.get('revision'):
        return []
    return [dict(repo=spec['repo'], revision=spec['revision'], modelscope=copied(spec), prefix=model['tables']['prefix'],
                 on_demand=True, offline_pack=False, tables=model['tables']['sets'])
            for model in spec['models'].values() if model.get('tables')]


def transfer(engine_root, row, path, check, progress, plan=None):
    """One pinned file to `path`, resumed and checked against its SHA-256. `plan`: that of the files before it."""
    from .fast_pack import remote
    from .image_gen.image_pack import _download_plan, _transfer
    plan = dict(plan or _download_plan(engine_root), quiet=True, resource_check=check)
    _transfer(plan, remote(row, row), path, lambda current, size, speed, **kwargs: (progress(current), check()), check)


def _transfers(engine_root):
    """`transfer` for many files with one plan: a source that gave the first ones nothing is asked last from then on, not waited
    for by each of them (network.source_health)."""
    from .image_gen.image_pack import _download_plan
    known, mutex = [], threading.Lock()

    def one(root, *rest):
        with mutex:
            if not known:
                known.append(_download_plan(engine_root))
        transfer(root, *rest, plan=known[0])
    return one


def _used(rows):
    """Those of these files that the engine reads: the others are texts for people."""
    return [row for row in rows if PurePosixPath(row['file']).suffix in ('.safetensors', '.json')]


def folder_name(spec, name, package):
    """What the folder of one package is called, by the files the engine reads: neither a new publication nor a new README changes it."""
    about = spec['models'][name]['packages'][package]
    read = sorted((row['file'], row['sha256']) for row in _used(about['files']))
    return '%s-%s-%s' % (name, package, about.get('called') or hashlib.sha256(json.dumps(read).encode()).hexdigest()[:16])


def whole_folder(root, spec, name, package):
    """That folder where it is, or will be."""
    called = folder_name(spec, name, package)
    return beside_places.holder(root, called, name if package == 'base' or spec['models'][name]['packages'][package].get('upgrade') else None) / called


def place(root, spec, name, package):
    """Where the files of one package lie."""
    return whole_folder(root, spec, name, package) / spec['models'][name]['packages'][package]['folder']


def away(root, spec, name, package):
    """{path, name} of the place this package is saved in, while that is not connected; else None."""
    return beside_places.away(root, whole_folder(root, spec, name, package).parent)


def notes_file(root, name):
    return Path(root) / 'prepared' / (name + '.checked-files.json')


def record(root, spec, name, packages):
    """The entry of machine.json for this model with these packages of it."""
    model = spec['models'][name]
    entry = dict(cache=str(place(root, spec, name, 'base') / model['cache']))
    for package in packages:
        row, folder = model['packages'][package], place(root, spec, name, package)
        if row.get('lora'):
            about, files = dict(row['lora']), {each['file']: each for each in row['files']}
            change = about.pop('change')
            entry.setdefault('loras', {})[package] = dict(about, change=str(folder / change), sha256=files[change]['sha256'])
        if row.get('sparse'):
            entry['sparse'] = dict(path=str(folder / row['sparse']['settings']), frames=row['sparse']['frames'])
    return entry


def changed(folder):
    """When something in this folder came, went or was renamed last; None where there is none."""
    try:
        return io_path(folder).stat().st_mtime_ns
    except (OSError, ValueError):
        return None


class _Files:
    """What is known of the files here: which are whole, by notes that are saved now and then. Without `reads` no file is read:
    one without a note counts as whole."""

    def __init__(self, root, name, reads=True):
        self.reads, self.path = reads, notes_file(root, name)
        self.mine, self.saved = video_weights._read(self.path), time.monotonic()
        self.others, self.seen = video_weights.notes(root), {}
        self.folders = {}       # {folder of a file looked at: when something in it came, went or was renamed, as of before the look}

    def state(self, row, notes):
        """video_weights.state of a file. Where no file is read it is looked at once for as long as this is held: the packages of a
        model share its base, and the disk is not asked about the same hundred files for each of them."""
        if self.reads:
            return video_weights.state(row, notes)
        key = str(row['path']), row['bytes'], row.get('sha256')
        if key not in self.seen:
            folder = os.path.dirname(key[0])
            if folder not in self.folders:
                self.folders[folder] = changed(folder)
            self.seen[key] = video_weights.state(row, notes)
        return self.seen[key]

    def notes(self):
        return self.others | {path: [note] for path, note in self.mine.items() if isinstance(note, dict)}

    def lacking(self, folder, rows, check=lambda: None, again=False, read=lambda size: None):
        """The rows that are not whole. A file without a fitting note is read, and with `again` every file; `read(bytes)` while it is."""
        notes, lacks = self.notes(), []
        for row in rows:
            path = folder / row['file']
            state = self.state(dict(row, path=path), notes)[0]
            if state == 'unsure' and not self.reads:
                continue
            if state == 'unsure' or again and state == 'ready':
                if _right(path, row, check, read):
                    self.whole(path, row)
                    continue
                self.mine.pop(str(path), None)
            elif state == 'ready':
                continue
            lacks.append(row)
        return lacks

    def whole(self, path, row, settled=False):
        """This file has just been read, and is what was published."""
        from .provision import file_identity
        if not settled:
            on_disk(path)       # the note must not be there after a power cut and the file not
        self.mine[str(path)] = file_identity(path, row)
        if time.monotonic() - self.saved > NOTE_SECONDS:
            self.save()

    def damaged(self, path, row):
        """This file has just been read, and is not what was published. It counts as not here until it is another one."""
        from .provision import file_identity
        try:
            if io_path(path).stat().st_size == row['bytes']:        # one of another size is seen without a note
                self.mine[str(path)] = dict(damaged=file_identity(path, row))
        except OSError:
            pass

    def save(self):
        from .monitoring import save
        self.path.parent.mkdir(parents=True, exist_ok=True)
        save(self.path, self.mine, durable=True)
        self.saved = time.monotonic()


def _right(path, row, check, read=lambda size: None):
    try:
        digest = hashlib.sha256()
        with io_path(path).open('rb') as stream:
            while data := stream.read(2**24):
                digest.update(data)
                read(len(data))
                check()
        return digest.hexdigest() == row['sha256']
    except PermissionError as error:
        raise Stopped('in_use', 'Another program holds %s' % row['file']) from error
    except OSError:         # a part of the disk that cannot be read any more
        return False


def _away(path):
    """Remove a file that is not what was published: a download never writes over one."""
    try:
        patiently(lambda: io_path(path).unlink(missing_ok=True))
    except OSError as error:
        raise Stopped('in_use', 'Another program holds %s' % path.name) from error


def _named(details):
    return {dict(need='needed_bytes', free='free_bytes').get(key, key): value for key, value in details.items()}


@contextmanager
def _worded():
    """What stops a download, as Stopped, with the names its details have (what is needed and what is free)."""
    from .image_gen.image_pack import PackError
    from .model_store import ModelError
    try:
        yield
    except PackError as error:
        raise Stopped(error.reason, **_named(error.details)) from error
    except ModelError as error:
        raise Stopped(error.reason, **_named(error.more if isinstance(error.more, dict) else {})) from error


def _own_weights(machine):
    """(folder, {weight file: its row}) of the installation's own model, by its manifest: those that are here whole."""
    try:
        folder = Path(machine['cache'])
        manifest = json.loads(io_path(folder / 'manifest.json').read_text(encoding='utf-8'))
        return folder, {row['file']: dict(file=row['file'], bytes=row['bytes'], sha256=row['sha256']) for row in manifest['groups']
                        if io_path(folder / row['file']).is_file()}
    except (OSError, ValueError, KeyError, TypeError):
        return None, {}


def _through(root, spec, name, rows, files, check=lambda: None, read=lambda size: None, again=False):
    """(package, folder, {file: SHA-256 of the whole one}, its rows that are not here): the change most of these weight files of the
    base are read through, and the installation's own ones it belongs to; (None, None, {}, []) where fetching them is less."""
    folder, held = _own_weights(json.loads(io_path(Path(root) / 'machine.json').read_text(encoding='utf-8')))
    found, size, inside = (None, {}), 0, len(spec['models'][name]['cache']) + 1
    for package, about in spec['models'][name]['packages'].items():
        if about.get('upgrade'):
            known = about['upgrade']['from']
            fits = {file: row for row in rows if (file := row['file'][inside:]) in held and held[file]['sha256'] == known.get(file)}
            if (weighs := _sum(fits.values())) > size:
                found, size = (package, fits), weighs
    package, fits = found
    if package is None:
        return None, None, {}, []
    lacking = files.lacking(place(root, spec, name, package), spec['models'][name]['packages'][package]['files'], check, again)
    # A damaged one would be damage nobody sees: read once, then known by its size and its time until a repair (`again`).
    for row in files.lacking(folder, [held[file] for file in fits], check, again, read):
        del fits[row['file']]
    if _sum(lacking) > _sum(fits.values()):
        return None, None, {}, []
    return package, folder, {file: held[file]['sha256'] for file in fits}, lacking


def _unread(root, spec, name, rows, files, again):
    """The bytes `_through` reads to be sure of the installation's own files."""
    folder, held = _own_weights(json.loads(io_path(Path(root) / 'machine.json').read_text(encoding='utf-8')))
    inside, notes = len(spec['models'][name]['cache']) + 1, files.notes()
    froms = [about['upgrade']['from'] for about in spec['models'][name]['packages'].values() if about.get('upgrade')]
    return sum(held[file]['bytes'] for row in rows if (file := row['file'][inside:]) in held and any(known.get(file) == held[file]['sha256'] for known in froms)
               and (again or video_weights.state(dict(held[file], path=folder / file), notes)[0] == 'unsure'))


def _said(root, spec, name, package, folder, through):
    """Whether the folder of the base says that these files are read through this change, as it is now."""
    from . import model_folder
    if not through:
        return True
    about = spec['models'][name]['packages'][package]
    change = place(root, spec, name, package) / about['upgrade']['change']
    known = model_folder.shared(place(root, spec, name, 'base') / spec['models'][name]['cache'])
    try:
        return bool(known) and resolved(known['whole']) == resolved(folder) and resolved(known['change']['path']) == resolved(change) and (
            known['change']['sha256'] == _change_row(about)['sha256']) and _reads(place(root, spec, name, 'base') / spec['models'][name]['cache'], known, through)
    except OSError:
        return False


def _reads(cache, known, through):
    """All of `through` are read as they should be; another one that is named has its own file, which is used (one_base.drop was stopped)."""
    said = {file: row['sha256'] for file, row in known['files'].items()}
    return through.items() <= said.items() and all(io_path(cache / file).is_file() for file in said.keys() - through.keys())


def _change_row(about):
    return next(row for row in about['files'] if row['file'] == about['upgrade']['change'])


def _name(root, spec, name, whole):
    """Let machine.json name this model with exactly the packages that are whole; what this catalog does not know stays."""
    from .monitoring import save
    machine = json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8'))
    held, packages = (machine.get('models') or {}).get(name) or {}, spec['models'][name]['packages']
    ours = record(root, spec, name, whole)
    entry = {key: value for key, value in held.items() if key not in ('sparse', 'loras')} | ours
    if 'base' not in whole:
        del entry['cache']
    loras = {key: row for key, row in (held.get('loras') or {}).items() if key not in packages} | ours.get('loras', {})
    if loras:
        entry['loras'] = loras
    if held != entry:
        save(root / 'machine.json', dict(machine, models=dict(machine.get('models') or {}, **{name: entry})), durable=True)
    return entry


def _sum(rows):
    return sum(row['bytes'] for row in rows)


def _left_of(root, spec, name, lacks, files):
    """{package: bytes still to be written}."""
    notes, left = files.notes(), {}
    for package, rows in lacks.items():
        folder = place(root, spec, name, package) if rows else None         # once each: it reads the whole list
        for row in rows:
            state, there = files.state(dict(row, path=folder / row['file']), notes)
            left[package] = left.get(package, 0) + row['bytes'] - (there if state == 'partial' else 0)
    return left


def _weights(rows):
    return [row for row in rows if row.get('group')]


def look(root, name, packages=(), *, spec=None, files=None):
    """What `install` would do, read only and at once: a file nobody has read yet counts as whole.

    {ready, download_bytes, free_bytes, needed_bytes, fresh_bytes, folder, away}; needed_bytes: free space it asks for;
    fresh_bytes: what it would write in a place that has nothing of it yet; folder: where the last of the packages is saved;
    away: the place of one of them that is not connected (beside_places.away): it counts as not here, and `install` does not
    fetch it again. `files`: what was seen of this model's files a moment ago (glance), for several looks in a row."""
    root, spec = Path(root), spec or catalog()
    from .model_batches import _links, known_copy
    files, wanted, about = files or glance(root, name), list(dict.fromkeys(('base', *packages))), spec['models'][name]['packages']
    at = {package: whole_folder(root, spec, name, package) for package in wanted}      # once each: it reads the whole list
    gone = {package: found for package in wanted if (found := beside_places.away(root, at[package].parent))}

    def lacking(package):
        if package in gone:             # nothing is looked for there
            yield from about[package]['files']
            return
        folder = at[package] / about[package]['folder']
        for row in files.lacking(folder, about[package]['files']):
            path = folder / row['file']
            copy = known_copy(dict(row, path=path), files.notes())
            if not copy or not _links(copy, path):
                yield row
    lacks = {package: list(lacking(package)) for package in wanted}
    helper, whole, through, rest = _through(root, spec, name, _weights(lacks['base']), files)
    weighs = {package: _sum(about[package]['files']) for package in wanted}
    if helper:
        lacks, weighs = _instead(spec, name, lacks, helper, rest, through), dict(weighs, **{helper: _sum(about[helper]['files'])})
        weighs['base'] -= _sum(_weights(about['base']['files']))
        at[helper] = whole_folder(root, spec, name, helper)
    left, folder = _left_of(root, spec, name, {package: rows for package, rows in lacks.items() if package not in gone}, files), at[wanted[-1]].parent
    left.update({package: _sum(lacks[package]) for package in gone})
    # The disk that lacks the most of what it is asked for.
    needed, free, _ = max(_disks(root, [(at[package], size) for package, size in left.items() if package not in gone]), key=lambda row: row[0] - row[1], default=(0, None, None))
    return dict(ready=not any(lacks.values()) and _said(root, spec, name, helper, whole, through), download_bytes=sum(left.values()),
                free_bytes=free if free is not None else 0 if wanted[-1] in gone else _free(folder), needed_bytes=needed, folder=str(folder), away=next(iter(gone.values()), None),
                fresh_bytes=sum(weighs[package] for package in lacks if lacks[package]))


def glance(root, name):
    """What `look` sees of a model's files, kept for the looks of one moment."""
    return _Files(Path(root), name, reads=False)


def _instead(spec, name, lacks, helper, rest, through):
    """What is missing when these files are read through the change: the change first, and no weights of the base for them."""
    inside = len(spec['models'][name]['cache']) + 1
    return {helper: rest, **lacks, 'base': [row for row in lacks['base'] if not (row.get('group') and row['file'][inside:] in through)]}


def _disks(root, parts):
    """[(free space asked for, free space, folder)] of every disk that gets some of these [(folder of a package, bytes)]."""
    disks = {}
    for folder, size in parts:
        if size:
            row = disks.setdefault(disk_space.disk_key(folder), [0, folder.parent])
            row[0] += size
    own = disk_space.disk_key(root)
    return [(asked(size, key == own), _free(folder), folder) for key, (size, folder) in disks.items()]


def asked(left, own_disk=True):
    """The free space to write so many bytes with. On the disk of the installation there is an update and a long video to come."""
    return left + (RESERVE if own_disk and left > RESERVE else SMALL_RESERVE)


def _free(folder):
    return shutil.disk_usage(io_path(disk_space.existing(folder))).free


def install(root, name, packages=(), *, again=False, progress=None, check=None, fetch_file=transfer, spec=None):
    """`root`: the engine folder with machine.json. The base and these packages; returns the entry of machine.json.

    `again`: read every file once more, and replace what is damaged. `progress(done, total)`: bytes, whole files first.
    `check()` is called between pieces of work; what it raises stops the installation. Stopped: why it cannot go on.
    The installation's own model is only read, and can be used all the while."""
    from .locking import runtime_lock
    root, spec = Path(root), spec or catalog()
    progress, check = progress or (lambda done, total: None), check or (lambda: None)
    model = spec['models'][name]
    if not spec.get('repo') or not spec.get('revision'):
        raise Stopped('not_published', 'This model is not published yet: ' + name)
    fetch_file = _transfers(root) if fetch_file is transfer else fetch_file
    wanted = list(dict.fromkeys(('base', *packages)))
    for package in wanted:
        if model['packages'][package].get('upgrade'):
            raise ValueError('This package is taken by the base itself: ' + package)
    try:
        with runtime_lock(root / 'beside-download.lock', inherit=False):
            for path in _left(root):            # of a stop in the middle: its room may be what is wanted
                shutil.rmtree(path, ignore_errors=True)
            files = _Files(root, name)
            try:
                return _install(root, name, spec, wanted, files, again, progress, check, fetch_file)
            finally:
                files.save()
    except BlockingIOError as error:
        raise Stopped('busy') from error
    except OSError as error:
        for package in wanted:                  # its disk went while it was written to
            if found := away(root, spec, name, package):
                raise Stopped('disk_away', folder=found['path'], name=found['name']) from error
        if error.errno in FULL:
            free, folder = min((_free(folder), folder) for folder in {whole_folder(root, spec, name, package).parent for package in wanted})
            raise NotEnoughDisk(SMALL_RESERVE, free, folder) from error
        raise


def _install(root, name, spec, wanted, files, again, progress, check, fetch_file):
    from .model_batches import _take, known_copy
    for package in wanted:                      # before anything is written down, or a folder made where the disk belongs
        if found := away(root, spec, name, package):
            raise Stopped('disk_away', 'The disk that holds this model is not connected: ' + found['name'], folder=found['path'], name=found['name'])
    model = spec['models'][name]
    noted = files.mine.get(INSTALLED)
    known = noted if isinstance(noted, list) else []
    # The packages that were not asked for are looked at as well: they are named, or not, as they are.
    others = [package for package, about in model['packages'].items() if not about.get('upgrade') and package not in wanted]
    lacks = {package: files.lacking(place(root, spec, name, package), model['packages'][package]['files'], check, again) for package in wanted}
    # One on a disk that is not connected is as it was.
    whole = [package for package in others if (package in known if away(root, spec, name, package) else
                                               not files.lacking(place(root, spec, name, package), _used(model['packages'][package]['files']), check))]
    held = (json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8')).get('models') or {}).get(name)

    def stays(helper, own, through, rest):
        """What machine.json names meanwhile: all that can be used as it is, the base also where it is read through the change."""
        inside = through if helper and not rest and _said(root, spec, name, helper, own, through) else {}
        base = [row for row in _used(lacks['base']) if row['file'][len(model['cache']) + 1:] not in inside]
        return whole + [package for package in wanted if not (base if package == 'base' else _used(lacks[package]))]
    if held:        # nothing is made with weights that are known to be damaged, or while they are replaced
        _name(root, spec, name, stays(*_through(root, spec, name, _weights(lacks['base']), _Files(root, name, reads=False))))
    for package, rows in lacks.items():         # the same file of a package as it was published before
        folder = place(root, spec, name, package)
        for row in list(rows):
            path = folder / row['file']
            here = dict(row, path=path, repo=spec['repo'], revision=spec['revision'])
            if copy := known_copy(here, files.notes()):
                _away(path)
                with _worded():
                    if _take(copy, here, check):
                        files.whole(path, row)
                        rows.remove(row)
    # What an earlier stop left of the base's own weights is gone on with, if it is less than the change.
    weights, sizes = _weights(lacks['base']), {package: _sum(model['packages'][package]['files']) for package in wanted}
    reading, total = _unread(root, spec, name, weights, files, again) // READS_FASTER, 0

    def counted(helper, through):
        """What there will be once it is done, with the reading of the installation's own weights."""
        rows = [row for row in weights if row['file'][len(model['cache']) + 1:] in through]
        return sum(sizes.values()) + reading - _sum(rows) + (_sum(model['packages'][helper]['files']) if helper else 0)

    def read(size, been=[0]):
        been[0] += size
        progress(min(reading, been[0] // READS_FASTER), total)
    # Until they are read: as it is when they are right, so that nobody sees the size of all weights for a moment.
    likely, _, guess, _ = _through(root, spec, name, weights, _Files(root, name, reads=False))
    total = counted(likely, guess)
    helper, whole_from, through, rest = _through(root, spec, name, weights, files, check, read, again)
    if held:        # now that they are read
        _name(root, spec, name, stays(helper, whole_from, through, rest))
    if helper:
        lacks = _instead(spec, name, lacks, helper, rest, through)
    left = _left_of(root, spec, name, lacks, files)
    for need, free, folder in _disks(root, [(whole_folder(root, spec, name, package), size) for package, size in left.items()]):
        if free < need:
            raise NotEnoughDisk(need, free, folder)
    total = counted(helper, through)
    done = total - sum(map(_sum, lacks.values()))
    progress(done, total)

    mutex, moving = threading.Lock(), {}

    def moved(path, current):
        with mutex:
            moving[path] = current
            progress(done + sum(moving.values()), total)

    def ready(path, row):
        nonlocal done
        with mutex:
            moving.pop(path, None)
            files.whole(path, row, settled=True)
            done += row['bytes']
            progress(done + sum(moving.values()), total)

    def fetch(package, rows):
        """Several at a time: most of the files are small, and each is a request of its own."""
        folder, failed, saved = place(root, spec, name, package), threading.Event(), whole_folder(root, spec, name, package).parent

        def going():
            if failed.is_set():
                raise _Ended
            check()

        def one(row):
            going()
            if found := beside_places.away(root, saved):        # or the folders would be made again where its disk was
                raise Stopped('disk_away', folder=found['path'], name=found['name'])
            path = folder / row['file']
            io_path(path.parent).mkdir(parents=True, exist_ok=True)
            _away(path)
            with _worded():
                fetch_file(root, dict(row, file='%s/%s' % (model['packages'][package]['folder'], row['file']), repo=spec['repo'], revision=spec['revision'],
                                      modelscope=spec.get('modelscope')), io_path(path), going, lambda current: moved(path, current))
            with suppress(OSError):         # where it was being fetched from: no use once it is whole
                io_path(path.with_name(path.name + '.partial.source.json')).unlink(missing_ok=True)
            on_disk(path, tries=LOOKED_AT_TRIES)
            ready(path, row)
        for small, workers in zip((True, False), AT_ONCE):
            some = [row for row in rows if (row['bytes'] <= SMALL) == small]
            with ThreadPoolExecutor(workers, thread_name_prefix='beside-download') as pool:
                futures = [pool.submit(one, row) for row in some]
                try:
                    wait(futures, return_when=FIRST_EXCEPTION)
                    errors = [future.exception() for future in futures if future.done()]
                finally:
                    failed.set()        # a stop reaches one of them: the others end with it, each keeps what it has
                    for future in futures:
                        future.cancel()
            for error in errors:
                if error is not None and not isinstance(error, _Ended):
                    raise error
            failed.clear()

    for package, rows in lacks.items():         # the change first: with it the base is whole
        fetch(package, rows)
        if package == 'base':
            _read_through(root, spec, name, helper, whole_from, through)
    _not_needed(root, spec, name, helper)
    files.mine[INSTALLED] = sorted({*wanted, *whole})
    entry = _name(root, spec, name, wanted + whole)
    for package in lacks:
        beside_places.finished(root, folder_name(spec, name, package))
    return entry


def _read_through(root, spec, name, package, folder, through):
    """Say in the folder of the base which of its weight files are read through the change, or that none is."""
    from . import model_folder
    cache = place(root, spec, name, 'base') / spec['models'][name]['cache']
    if not through:
        model_folder.not_shared(cache)
        return
    if _said(root, spec, name, package, folder, through):
        return
    about = spec['models'][name]['packages'][package]
    try:
        model_folder.share(cache, folder, place(root, spec, name, package) / about['upgrade']['change'], through, change_sha256=_change_row(about)['sha256'])
    except ValueError as error:
        raise Stopped('write_failed', str(error)) from error


def _not_needed(root, spec, name, used):
    """A change the base is not read through, as after the installation's own weights became other ones, is of no use.
    One that came for the base to be read through it soon is (one_base)."""
    from . import one_base
    soon = one_base.spare(root, name, spec=spec)[0]
    for package, about in spec['models'][name]['packages'].items():
        if about.get('upgrade') and package not in (used, soon):
            _delete(root, whole_folder(root, spec, name, package))


def give_up(root, name, package, *, spec=None):
    """What a cancelled installation of this package leaves of no use is deleted; with the base, the change it is read through too.
    What is installed stays, and what is whole of the rest when something else of the model is."""
    from .chosen_model import is_own
    from .locking import runtime_lock
    root, spec = Path(root), spec or catalog()
    try:
        with runtime_lock(root / 'beside-download.lock', inherit=False):
            known = _Files(root, name).mine.get(INSTALLED)
            machine = json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8'))
            if is_own(machine, name) and package == 'base' or not isinstance(known, list) and name in (machine.get('models') or {}):
                return          # the only model there is; or what is installed of it cannot be read
            for each, about in spec['models'][name]['packages'].items():
                if each == package or package == 'base' and about.get('upgrade'):
                    folder = whole_folder(root, spec, name, each)
                    if not (isinstance(known, list) and (each in known or about.get('upgrade') and 'base' in known) or away(root, spec, name, each)):
                        _delete(root, folder)
    except (OSError, ValueError, KeyError, TypeError) as error:      # it stays, and the next installation goes on from it
        print('What was begun of a model was not deleted: %s' % type(error).__name__, file=sys.stderr, flush=True)


def save_elsewhere(root, path, called, again, *, spec=None):
    """From now on new packages are saved in the folder `path` ('': the installation's own), on the disk that is `called` so. Those
    of `again`, {(model, package)}, are about to be fetched and go there too; all others stay where they are, also where their
    disk is not connected just now. Nothing is moved. The weights of the installation's own model stay in it always."""
    from .chosen_model import is_own
    from .locking import runtime_lock
    root, spec = Path(root), spec or catalog()
    try:
        with runtime_lock(root / 'beside-download.lock', inherit=False):
            now = str(beside_places.make(root, path)) if path else None
            said = beside_places.read(root)
            machine = json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8'))
            kept, started = {}, [each for each in said['started'] if Path(each).parent != Path(now or root / 'prepared')]
            for name, model in spec['models'].items():
                known = video_weights._read(notes_file(root, name)).get(INSTALLED)
                for package, about in model['packages'].items():
                    folder = whole_folder(root, spec, name, package)
                    there = os.path.isdir(io_path(folder))
                    goes = ((name, package) in again or about.get('upgrade') and (name, 'base') in again)
                    if not goes and (there or away(root, spec, name, package)):
                        kept[folder.name] = None if folder.parent == root / 'prepared' else str(folder.parent)
                    elif goes and there and folder.parent != Path(now or root / 'prepared') and not (isinstance(known, list) and package in known):
                        started.append(str(folder))
            folders = said['folders'] + ([] if now is None or any(row['path'] == now for row in said['folders']) else [dict(path=now, name=called, id=beside_places.mark(now))])
            beside_places.write(root, dict(now=now, kept=kept, started=list(dict.fromkeys(started)), folders=folders,
                                           own=next((name for name in spec['models'] if is_own(machine, name)), None)))
    except BlockingIOError as error:
        raise Stopped('busy') from error


def named(root, spec=None):
    """`models` of machine.json with every model that was installed beside this one and is whole by its notes. No file is
    read: an earlier version writes machine.json without them, and the next start here puts them back."""
    root, spec = Path(root), spec or catalog()
    models = dict(json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8')).get('models') or {})
    for name, model in spec['models'].items():
        known = video_weights._read(notes_file(root, name)).get(INSTALLED)
        if name in models or not isinstance(known, list):
            continue
        notes = _Files(root, name).notes()
        whole = [package for package in model['packages'] if package in known and _by_notes(root, spec, name, package, notes)]
        if 'base' in whole:
            models[name] = record(root, spec, name, whole)
    return models


def _by_notes(root, spec, name, package, notes):
    """Whether this package is whole, with the change its weights are read through."""
    from . import model_folder
    model, folder = spec['models'][name], place(root, spec, name, package)
    ready = lambda path, row: video_weights.state(dict(row, path=path), notes)[0] == 'ready'
    known = model_folder.shared(folder / model['cache']) if package == 'base' else None
    changes = {str(place(root, spec, name, each) / row['file']): row for each, about in model['packages'].items() if known and about.get('upgrade') for row in about['files']}
    change = changes.get(str(known['change']['path'])) if known else None
    through = bool(change) and change['sha256'] == known['change']['sha256'] and ready(known['change']['path'], change)
    return all(ready(folder / row['file'], row) or through and row.get('group') and model_folder.held(folder / model['cache'], row['file'][len(model['cache']) + 1:], known)
               for row in _used(model['packages'][package]['files']))


def follow(root):
    """beside_places.follow, with the paths in machine.json. Never raises: the models are not there then, as before."""
    from .locking import runtime_lock
    from .monitoring import save
    root = Path(root)

    def renamed(places):
        def now(value):
            if isinstance(value, dict):
                return {key: now(each) for key, each in value.items()}
            if isinstance(value, list):
                return [now(each) for each in value]
            for old, new in places.items() if isinstance(value, str) else ():
                if Path(old) in Path(value).parents:
                    return str(Path(new) / Path(value).relative_to(old))
            return value
        machine = json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8'))
        if machine.get('models'):
            save(root / 'machine.json', dict(machine, models=now(machine['models'])), durable=True)
    try:
        if not beside_places.others(root):
            return False
        with runtime_lock(root / 'beside-download.lock', inherit=False):
            return beside_places.follow(root, renamed)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print('The disk the models were saved on was not looked for: %s: %s' % (type(error).__name__, error), file=sys.stderr, flush=True)
        return False


def put_back(root):
    """Write what `named` finds missing. Never raises: the installation's own model works without it."""
    from .monitoring import save
    follow(root)
    try:
        file = io_path(Path(root) / 'machine.json')
        models, machine = named(root), json.loads(file.read_text(encoding='utf-8'))
        if models != (machine.get('models') or {}):
            save(file, dict(machine, models=models), durable=True)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print('Models installed beside the usual one were not looked up: %s: %s' % (type(error).__name__, error), file=sys.stderr, flush=True)
    _sweep(Path(root))


GONE = re.compile(r'[a-z0-9][a-z0-9.-]*-[0-9a-f]{16}\.removing')        # a package's folder (place) that remove took away


def begun_at(root, name, package, *, spec=None):
    """When something was last written of what give_up() would delete of this package, or None when nothing of it is there."""
    from .failed_copies import here_since
    root, spec = Path(root), spec or catalog()
    written = []
    for each, about in spec['models'][name]['packages'].items():
        if each == package or package == 'base' and about.get('upgrade'):
            for folder, _, files in os.walk(io_path(whole_folder(root, spec, name, each)), followlinks=False):
                written += [here_since(os.lstat(os.path.join(folder, file))) for file in files]
    return max(written, default=None)


def _left(root):
    return [path for folder in (root / 'prepared', *beside_places.others(root)) for path in io_path(folder).glob('*.removing')
            if GONE.fullmatch(path.name) and path.is_dir()]


def _sweep(root):
    """Delete what remove took away and could not empty, as when a scanner held a file of it."""
    from .locking import runtime_lock
    try:
        if _left(root):
            with runtime_lock(root / 'beside-download.lock', inherit=False):
                for path in _left(root):
                    shutil.rmtree(path, ignore_errors=True)
    except OSError as error:                # another program has the lock, or the folder cannot be listed: at the next start
        print('What was left of a removed model was not deleted: %s' % type(error).__name__, file=sys.stderr, flush=True)


def _unnamed(root, spec, name, package):
    """machine.json without this package of the model; all else in it stays as it is."""
    from .monitoring import save
    machine = json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8'))
    entry = dict((machine.get('models') or {}).get(name) or {})
    before = dict(entry)
    if package == 'base':
        entry.pop('cache', None)
    if spec['models'][name]['packages'][package].get('sparse'):
        entry.pop('sparse', None)
    loras = {key: row for key, row in (entry.pop('loras', None) or {}).items() if key != package}
    if loras:
        entry['loras'] = loras
    if entry != before:
        save(root / 'machine.json', dict(machine, models=dict(machine['models'], **{name: entry})), durable=True)


@contextmanager
def no_video(root):
    """The engine's lock: no video is made, and none begins."""
    from .locking import runtime_lock
    lock = runtime_lock(os.environ.get('FREEVIDEO_LOCK_PATH') or root / 'engine.lock', inherit=False)
    try:
        lock.__enter__()
    except BlockingIOError as error:
        raise Stopped('in_use') from error
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def remove(root, name, package, *, spec=None, let_go=None):
    """Delete one package beside the base: its folder is taken away as a whole and machine.json names it no longer before a file
    of it goes, so what stops in between is an unfinished installation, and one that cannot be taken away stays as it was. The
    base stays, and so does what this computer's only model needs for every video. A video being
    made reads its weights from here while it runs, so there is none until the folder has gone; `let_go`: asks an engine that
    only holds them, True when none does."""
    root, spec = Path(root), spec or catalog()
    about = spec['models'][name]['packages'][package]
    if package == 'base' or about.get('upgrade'):
        raise ValueError('This package is not removed by itself: ' + package)
    from .chosen_model import is_own
    default = spec.get('default') or {}
    if (name, package) == (default.get('model'), default.get('lora')) and is_own(
            json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8')), name):
        raise Stopped('in_use')
    if found := away(root, spec, name, package):
        raise Stopped('disk_away', folder=found['path'], name=found['name'])
    if beside_places.of_another(root, whole_folder(root, spec, name, package).parent):
        raise Stopped('in_use')
    _take_away(root, name, [package], [str(whole_folder(root, spec, name, package))], lambda: _unnamed(root, spec, name, package), let_go)


def remove_model(root, name, *, spec=None, let_go=None, unused=None):
    """Delete a whole model that was installed beside this installation's own: the base and every package of it, in the order
    `remove` keeps for one. Never the installation's own, nor one whose files other weights are read from (`needed`).
    `unused`: asked once more when no video is made and none can begin; False: something needs it after all."""
    root, spec = Path(root), spec or catalog()

    def allowed():
        if needed(root, name, spec=spec) or unused is not None and not unused():
            raise Stopped('in_use')
    allowed()
    _take_away(root, name, list(spec['models'][name]['packages']), folders(root, name, spec=spec), lambda: _forgotten(root, name), let_go, allowed)


def remove_base(root, name, *, spec=None, let_go=None):
    """Delete the base alone, with what it is read through; the packages beside it stay, and no video is made with this model until
    it is installed again."""
    root, spec = Path(root), spec or catalog()

    def allowed():
        if needed(root, name, spec=spec):
            raise Stopped('in_use')
    allowed()
    packages = [package for package, about in spec['models'][name]['packages'].items() if package == 'base' or about.get('upgrade')]
    places = [each for each in folders(root, name, spec=spec) if Path(each).name.startswith(tuple('%s-%s-' % (name, package) for package in packages))]
    _take_away(root, name, packages, places, lambda: _unnamed(root, spec, name, 'base'), let_go, allowed)


def has_own_weights(root, name, *, spec=None):
    """Whether weight files of the base are here themselves: those of the installation are others, or were."""
    spec = spec or catalog()
    model = spec['models'][name]
    base = place(root, spec, name, 'base')
    return any(io_path(base / row['file']).is_file() for row in _weights(model['packages']['base']['files']))


def folders(root, name, *, spec=None):
    """The folders that hold packages of this model, the base's first: without that one no video is made with it, whatever else is
    still there. Those of an earlier publication too. By name in `prepared`, and by whole path where they are saved elsewhere:
    `root / 'prepared' / each` is the folder either way."""
    spec = spec or catalog()
    kind = re.compile('%s-(%s)-[0-9a-f]{16}' % (re.escape(name), '|'.join(map(re.escape, spec['models'][name]['packages']))))
    found = [path.name for path in io_path(Path(root) / 'prepared').glob(name + '-*') if kind.fullmatch(path.name)]
    found += [plain(path) for folder in beside_places.others(root) for path in io_path(folder).glob(name + '-*') if kind.fullmatch(path.name)]
    return sorted(found, key=lambda each: (not Path(each).name.startswith(name + '-base-'), each))


def installed_away(root, name, *, spec=None):
    """{path, name} of a place with an installed package of this model that is not connected now; None when all are there."""
    spec, known = spec or catalog(), video_weights._read(notes_file(root, name)).get(INSTALLED)
    return next((found for package in spec['models'][name]['packages'] if isinstance(known, list) and package in known
                 and (found := away(root, spec, name, package))), None)


class Standing:
    """What stands on a model's base: `packages` of the catalogue, `loras` ({path: its row in the download queue}) that come from their
    makers' repositories or from this computer and bring no package, and whether a level is made with the base alone (`bare`)."""

    def __init__(self, packages, loras, bare):
        self.packages, self.loras, self.bare = packages, loras, bare

    def only(self, package=None, lora=None):
        """Whether nothing is made with the base once this package, or this LoRA's file, is gone."""
        return not (self.bare or set(self.packages) - {package} or {resolved(path) for path in self.loras} - ({resolved(lora)} if lora else set()))


def standing(root, name, *, without=None, lora=None, spec=None):
    """Standing; None where the base stays whatever is deleted: another is on its way, asked for, not whole yet, or on a disk that is not
    connected now, something else reads the base (`needed`), or it cannot be said. `without`: a package that is being deleted; `lora`:
    the file of a LoRA that is. A download of its own that stopped is no other one."""
    from . import model_shelf
    from .model_store import LIVE, Store
    root, spec = Path(root), spec or catalog()
    try:
        rows, loras = Store(root, []).read(strict=True)['rows'], _loras_on(root)
        # A LoRA that is being fetched again brings no base with it, as a package does.
        own = {'beside-%s-%s' % (name, without)} | {key for path, key in (loras or {}).items() if lora and resolved(path) == resolved(lora)
                                                    and (rows.get(key) or {}).get('state') not in LIVE}
        if any(key not in own and key.startswith(('beside-%s-' % name, 'lora-')) and (row or {}).get('state') in (*LIVE, 'paused', 'failed') for key, row in rows.items()):
            return None
        if installed_away(root, name, spec=spec) or needed(root, name, spec=spec):
            return None
        packages = [each for each, about in spec['models'][name]['packages'].items()
                    if each != 'base' and not about.get('upgrade') and io_path(whole_folder(root, spec, name, each)).is_dir()]
        return None if loras is None else Standing(packages, loras, model_shelf.bare(root, name))
    except Exception as error:                  # noqa: BLE001 - whatever cannot be read, the base stays
        logging.warning('[FreeVideo] What is made with a model could not be read (%s).', type(error).__name__)
        return None


def _loras_on(root):
    """{path: row id} of the acceleration LoRAs a person added; None while one may be on a disk that is not there. Raises where the
    lists cannot be read, or are damaged. One that is only for a style, by all that is known of it, stands on nothing here."""
    from .accel_known import KNOWN, of_file
    from .accel_link import local, loras, path_of, readable, row_id
    from .accel_sets import Sets
    from .lora_repo import Added
    store, found, pieces = Added(root), {}, set()
    kept = Sets(root).read()
    if kept.get('damaged'):
        raise ValueError('accel.json is damaged')
    for one in kept.get('added') or []:
        for made in readable(None, [one]).values():
            pieces.add(made['source']['sha256'])
            if local(made) and isinstance(one.get('file'), str):
                found[path_of(one, lambda: loras(root))] = row_id(made), made['source']['sha256']
    try:
        json.loads(io_path(store.path).read_text(encoding='utf-8'))         # a damaged list is not an empty one
    except FileNotFoundError:
        pass
    for key, row in store.certain().items():
        if row.get('file'):
            found[Path(row['folder']) / row['file']] = key, row['source']['sha256']
    out = {}
    for path, (key, sha256) in found.items():
        if not io_path(path).is_file():
            if not io_path(path.parent).is_dir():
                return None
        elif sha256 in pieces or any(sha256 in row['files'] for row in KNOWN) or (of_file(path, sha256) or {}).get('sure'):
            out[path] = key
    return out


def only_lora(root):
    """The file of the one acceleration LoRA a person added; None where there are more or none, or it cannot be said."""
    try:
        found = list(_loras_on(root) or ())
    except Exception:                           # noqa: BLE001 - `standing` says what went wrong
        return None
    return found[0] if len(found) == 1 else None


def last_of(root, name, package=None, *, lora=None, spec=None):
    """Whether nothing but this package, or this LoRA's file, stands on this model's base, so that the base goes with it."""
    found = standing(root, name, without=package, lora=lora, spec=spec)
    return found is not None and found.only(package, lora)


def needed(root, name, *, spec=None):
    """Whether the files of this model are read by more than the model itself: it is the installation's own, another model is read
    from its files (model_folder.share), or another installation uses them. What cannot be read now counts as such, and so does a
    model that was put somewhere else."""
    from . import model_folder, other_installations
    from .base_model import none_installed
    from .chosen_model import is_own
    root, spec = Path(root), spec or catalog()
    if any(beside_places.of_another(root, (root / 'prepared' / each).parent) for each in folders(root, name, spec=spec)):
        return True
    try:
        inside = [resolved(root / 'prepared' / each) for each in folders(root, name, spec=spec)]
        within = lambda path: any(folder in (path, *path.parents) for folder in map(Path, inside))
        machine = json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8'))
        models = machine.get('models') or {}
        if is_own(machine, name):
            return True
        for cache in [*([] if none_installed(machine) else [machine['cache']]), *(entry['cache'] for other, entry in models.items() if other != name and 'cache' in entry)]:
            known = model_folder.noted(cache)
            if within(resolved(cache)) or known and any(within(resolved(each)) for each in (known['whole'], known['change']['path'])):
                return True
        if 'cache' not in models.get(name, {}):         # its base is gone: only what stood beside it is left
            return False
        cache = Path(models[name]['cache'])
        return io_path(cache).is_dir() and not within(resolved(cache)) or other_installations.lent(root, cache) is not None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return True


def again_bytes(root, spec, name):
    """What the base takes to download, with the weights this installation has."""
    rows = spec['models'][name]['packages']['base']['files']
    helper, _, through, _ = _through(root, spec, name, _weights(rows), _Files(root, name, reads=False))
    return _sum(rows) if helper is None else _sum(_instead(spec, name, dict(base=rows), helper, spec['models'][name]['packages'][helper]['files'], through)['base']) + _sum(
        spec['models'][name]['packages'][helper]['files'])


def state(root, *, spec=None):
    """Where the weights lie, for a diagnostic report: numbers and fixed words only, no path and no name but the catalogue's.

    {files, whole, models: {model: {files, own, through, lacking, note}}}: of the weight files of the installation's own model, how
    many are there; of each model beside it that is begun or here, how many are its own files, read through the change, or neither;
    `note`: 'none', 'read' or 'unreadable'. {} when the installation cannot be read. Names and sizes of files only."""
    from . import model_folder
    try:
        root, spec = Path(root), spec or catalog()
        machine = json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8'))
        groups = json.loads(io_path(Path(machine['cache']) / 'manifest.json').read_text(encoding='utf-8'))['groups']
        found = dict(files=len(groups), whole=len(_own_weights(machine)[1]), models={})
        for name, model in spec['models'].items():
            cache = place(root, spec, name, 'base') / model['cache']
            if not io_path(cache).is_dir():
                continue
            known, note = None, 'none'
            try:
                known = model_folder.noted(cache)
                note = 'read' if known else 'none'
            except (OSError, ValueError):
                note = 'unreadable'
            files = [row['file'][len(model['cache']) + 1:] for row in _weights(model['packages']['base']['files'])]
            own = sum(io_path(cache / file).is_file() for file in files)
            through = sum(bool(known and model_folder.held(cache, file, known)) for file in files)
            found['models'][name] = dict(files=len(files), own=own, through=through, lacking=len(files) - own - through, note=note)
        return found
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _delete(root, folder):
    """A folder of ours that nothing names any more. What a program still holds of it goes at the next start (_sweep)."""
    if beside_places.of_another(root, folder.parent) or not io_path(folder).is_dir():
        return
    aside = folder.with_name(folder.name + '.removing')
    shutil.rmtree(io_path(aside), ignore_errors=True)       # left by a stop
    try:
        io_path(folder).rename(io_path(aside))
    except OSError:
        return
    shutil.rmtree(io_path(aside), ignore_errors=True)


def _forgotten(root, name):
    """machine.json without this model; all else in it stays as it is."""
    from .monitoring import save
    machine = json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8'))
    models = {key: entry for key, entry in (machine.get('models') or {}).items() if key != name}
    if models != (machine.get('models') or {}):
        machine.pop('models')
        save(root / 'machine.json', dict(machine, models=models) if models else machine, durable=True)


def _take_away(root, name, packages, places, forget, let_go, allowed=lambda: None):
    """The folders of these packages (`places`, as `folders` gives them), all or none: `forget` takes their names out of machine.json once
    they are aside."""
    from .locking import runtime_lock
    try:
        with runtime_lock(root / 'beside-download.lock', inherit=False):
            files, aside = _Files(root, name), []
            gone = {root / 'prepared' / each: root / 'prepared' / (each + '.removing') for each in places}
            try:
                for left in gone.values():
                    if io_path(left).is_dir():
                        shutil.rmtree(io_path(left))        # what an earlier try left
                with no_video(root):
                    allowed()
                    if let_go is not None and not let_go():
                        raise Stopped('in_use')
                    try:
                        for folder in gone:             # first: Windows refuses it while a program has a file of it open
                            if io_path(folder).is_dir():
                                io_path(folder).rename(io_path(gone[folder]))
                                aside.append(folder)
                        forget()
                    except BaseException:
                        for folder in reversed(aside):
                            io_path(gone[folder]).rename(io_path(folder))
                        raise
                    files.mine[INSTALLED] = [each for each in files.mine.get(INSTALLED) or [] if each not in packages]
                    files.save()
                # It is removed now. What a program still holds of it goes at the next start (put_back).
                for left in gone.values():
                    shutil.rmtree(io_path(left), ignore_errors=True)
            except PermissionError as error:            # a program has a file of it open
                raise Stopped('in_use') from error
    except BlockingIOError as error:
        raise Stopped('busy') from error


# What an engine says of weights that are not as they were published: those read through a change, and a LoRA's own change.
THROUGH, OWN_CHANGE = 'Incomplete prepared weights', ('The weight change is damaged', 'The weight change is missing')
NO_TABLE = 'This schedule/LoRA needs original AdaLN weights'       # a sampling table of the base that does not match is computed anew, from weights it does not bring


def mark_damaged(root, name, package, said, *, spec=None, stopped=lambda: False):
    """After a video made with this model and this package ended with the words `said`: which of their files is not what was published.
    It is noted, and machine.json no longer names what it belongs to, so that the page offers that one file again and nothing
    more is made with it. No file is changed or deleted: the download replaces it. Returns the files; [] for any other failure,
    while something is being installed, and once `stopped()`."""
    from .locking import runtime_lock

    def check():
        if stopped():
            raise _Ended        # no OSError: a file that was not read to its end would count as damaged
    own = any(words in said for words in OWN_CHANGE)
    root, spec = Path(root), spec or catalog()
    packages = (spec['models'].get(name) or {}).get('packages') or {}
    if not own and THROUGH not in said and NO_TABLE not in said or own and package not in packages:
        return []
    try:
        with runtime_lock(root / 'beside-download.lock', inherit=False):
            files, found = _Files(root, name), []
            known = files.mine.get(INSTALLED)
            if not isinstance(known, list) or any(away(root, spec, name, each) for each in ('base', package) if each in packages):
                return []

            def read(folder, rows, again=True):
                for row in files.lacking(folder, rows, check, again):
                    files.damaged(folder / row['file'], row)
                    found.append(row['file'])
            weights, inside = _weights(packages['base']['files']), len(spec['models'][name]['cache']) + 1
            helper, folder, through, _ = _through(root, spec, name, weights, _Files(root, name, reads=False))
            try:
                if own:
                    read(place(root, spec, name, package), _used(packages[package]['files']))
                else:
                    if helper:
                        read(place(root, spec, name, helper), _used(packages[helper]['files']))
                    read(place(root, spec, name, 'base'), [row for row in _used(packages['base']['files']) if not (row.get('group') and row['file'][inside:] in through)])
                    if helper and not found:        # the installation's own: 20 GB, so last, and only those that look changed
                        held = _own_weights(json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8')))[1]
                        read(folder, [held[file] for file in through], again=False)
            finally:
                files.save()
            if found:
                _name(root, spec, name, [each for each in known if each in packages and not packages[each].get('upgrade')
                                         and (away(root, spec, name, each) or _usable(root, spec, name, each))])
            return found
    except (BlockingIOError, _Ended):
        return []


def _usable(root, spec, name, package):
    """Whether what the engine reads of this package is here, by the notes; the weights of the base also through the change."""
    files, model = _Files(root, name, reads=False), spec['models'][name]
    lacks = files.lacking(place(root, spec, name, package), _used(model['packages'][package]['files']))
    if package != 'base':
        return not lacks
    helper, folder, through, rest = _through(root, spec, name, _weights(lacks), files)
    inside = through if helper and not _used(rest) and _said(root, spec, name, helper, folder, through) else {}
    return not [row for row in lacks if row['file'][len(model['cache']) + 1:] not in inside]


def repair(root, name, *, spec=None, **more):
    """Read every file of this model and of the packages installed with it, and replace what is damaged."""
    root, spec = Path(root), spec or catalog()
    # By our own notes: machine.json does not name what an earlier repair found damaged and could not fetch.
    known = video_weights._read(notes_file(root, name)).get(INSTALLED)
    packages = [package for package in spec['models'][name]['packages']
                if isinstance(known, list) and package in known and io_path(place(root, spec, name, package)).is_dir()]
    return install(root, name, packages, again=True, spec=spec, **more)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.partition('\n')[0])
    parser.add_argument('--root', required=True, help='the engine folder that holds machine.json')
    parser.add_argument('name', choices=sorted(catalog()['models']))
    parser.add_argument('packages', nargs='*', help='acceleration LoRAs and sparse attention to install with it')
    parser.add_argument('--repair', action='store_true', help='read every installed file again and replace what is damaged')
    parser.add_argument('--or-earlier', action='store_true', help='another acceleration LoRA that is here will do when this one cannot be fetched')
    args = parser.parse_args(argv)
    shown = [-1]

    def progress(done, total):
        step = int(100 * done / max(1, total))
        if step != shown[0]:
            shown[0] = step
            print(json.dumps(dict(downloaded=done, total=total)), flush=True)
    work = repair if args.repair and not args.packages else install
    more = dict(packages=args.packages, again=args.repair) if work is install else {}
    try:
        print(json.dumps(work(args.root, args.name, progress=progress, **more)), flush=True)
    except Stopped as error:
        here = next((lora for wanted in args.packages if args.or_earlier for lora in instead(catalog(), args.name, wanted)
                     if look(args.root, args.name, [lora])['ready']), None)
        print(json.dumps(dict(stopped=error.reason, **error.details, **({'kept': here} if here else {}))), flush=True)
        if not here:
            raise SystemExit(1) from error


if __name__ == '__main__':
    main()
