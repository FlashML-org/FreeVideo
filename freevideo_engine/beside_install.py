"""Install a prepared model beside an installation's own: `python -m freevideo_engine.beside_install --root DIR MODEL [PACKAGE ...]`.

beside_models.json says which model and acceleration LoRA a request that names none is made with, where they are installed
(`default`, null for the installation's own: chosen_model.usual), and the first version of FreeVideo that knows them (`since`,
written together with the repository: shared_weights.against). It names the repository once and for each model its packages: `base`, the weights without an acceleration
LoRA, which are kept once, and small ones beside it. A package lists every file with its SHA-256 and says what it is:
    lora     an acceleration LoRA: the file of its weight change and its time shifts (weight_delta)
    sparse   sparse attention: its settings file and the lengths it was measured for
    upgrade  the change that makes the base out of the weights an earlier version installed (weight_upgrade)
    own      other weights that share the files of the base: only what they have beside it (weight_own). Made here where the
             whole weights are installed (`whole`: their SHA-256 by file), and fetched elsewhere
Sampling tables few requests use are not in a package: the request that needs one fetches it (sampling_assets).

The folder of a package is named by what the engine reads of it, so a later publication that adds a package, or changes a
text, leaves the weights that are there where they are. Every file is read once when it is new and then noted (notes_file, as
video_weights notes the usual model's); a whole one is not fetched again, so an interrupted installation goes on. One that
is not what was published is replaced, alone. What cannot go on is a Stopped, with a word for the page.

machine.json names a model or its LoRA under `models` (chosen_model) only while all of its files are there; the
installation's own model stays the one a request without a name is made with."""
import argparse
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from contextlib import contextmanager
import errno
import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath
import shutil
import sys
import threading
import time

from . import video_weights
from .long_paths import io_path
from .monitoring import on_disk

RESERVE, SMALL_RESERVE = 15 * 10**9, 2 * 10**9      # left free beside a second model: an update and a long video still fit; beside less than that
INSTALLED = 'installed'     # among the notes: the packages that were whole
NOTE_SECONDS = 5.       # between two savings of the notes: what a power cut loses of them is read again
TRIES = 2               # how often a file is made from the earlier weights before it is fetched
SMALL, AT_ONCE = 64 * 2**20, (6, 2)     # files up to this size, and larger ones, that are fetched at a time (as provision does)
FULL = (errno.ENOSPC, errno.EDQUOT)


class Stopped(RuntimeError):
    """The installation cannot go on now; what is whole stays, and the next call goes on from there. `reason`:
    disk_space (needed_bytes, free_bytes), offline, source_failed, integrity_failed, write_failed, in_use (another program
    holds a file), busy (another process installs), not_published."""

    def __init__(self, reason, message='', **details):
        super().__init__(message or reason)
        self.reason, self.details = reason, details


class _Ended(Exception):
    """Another file of this installation could not be fetched."""


class NotEnoughDisk(Stopped):
    def __init__(self, need, free):
        super().__init__('disk_space', 'Not enough free disk space for this model: %.1f GB needed, %.1f GB free' % (need / 1e9, free / 1e9),
                         needed_bytes=need, free_bytes=free)


def catalog():
    return json.loads(Path(__file__).with_name('beside_models.json').read_text(encoding='utf-8'))


def offered(spec=None):
    """[(model, package)] a person can ask for by itself; none before they are published. The base goes with each of them, and
    what only turns weights that are installed into others is no choice."""
    spec = spec or catalog()
    if not spec.get('repo') or not spec.get('revision'):
        return []
    return [(name, package) for name, model in spec['models'].items() for package, about in model['packages'].items()
            if not about.get('upgrade') and not about.get('own')]


def instead(spec, name, lora):
    """The other acceleration LoRAs of this model for the usual count of steps, in the catalogue's order: an update that cannot
    fetch `lora` leaves a computer with the one it has. An earlier usual one therefore stays in the catalogue."""
    from .two_pass import TWO_PASS_BASE_STEPS
    return [package for package, about in spec['models'][name]['packages'].items()
            if package != lora and about.get('lora') and about['lora'].get('steps', TWO_PASS_BASE_STEPS) == TWO_PASS_BASE_STEPS]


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


def transfer(engine_root, row, path, check, progress):
    """One pinned file to `path`, resumed and checked against its SHA-256."""
    from .fast_pack import remote
    from .image_gen.image_pack import _download_plan, _transfer
    plan = _download_plan(engine_root)
    plan.update(quiet=True, resource_check=check)
    _transfer(plan, remote(row, row), path, lambda current, size, speed, **kwargs: (progress(current), check()), check)


def _used(rows):
    """Those of these files that the engine reads: the others are texts for people."""
    return [row for row in rows if PurePosixPath(row['file']).suffix in ('.safetensors', '.json')]


def place(root, spec, name, package):
    """The folder of one package, named by the files the engine reads: neither a new publication nor a new README moves it."""
    read = sorted((row['file'], row['sha256']) for row in _used(spec['models'][name]['packages'][package]['files']))
    about = '%s-%s-%s' % (name, package, hashlib.sha256(json.dumps(read).encode()).hexdigest()[:16])
    return Path(root) / 'prepared' / about / spec['models'][name]['packages'][package]['folder']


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


class _Files:
    """What is known of the files here: which are whole, by notes that are saved now and then. Without `reads` no file is read:
    one without a note counts as whole."""

    def __init__(self, root, name, reads=True):
        self.reads, self.path = reads, notes_file(root, name)
        self.mine, self.saved = video_weights._read(self.path), time.monotonic()
        self.others = video_weights.notes(root)

    def notes(self):
        return self.others | {path: [note] for path, note in self.mine.items() if isinstance(note, dict)}

    def lacking(self, folder, rows, check=lambda: None, again=False):
        """The rows that are not whole. A file without a fitting note is read, and with `again` every file."""
        notes, lacks = self.notes(), []
        for row in rows:
            path = folder / row['file']
            state = video_weights.state(dict(row, path=path), notes)[0]
            if state == 'unsure' and not self.reads:
                continue
            if state == 'unsure' or again and state == 'ready':
                if _right(path, row, check):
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

    def tried(self, path, count=None):
        """How often this file was begun to be made; kept at once, as what ends the process here may do so each time."""
        key = 'making ' + str(path)
        if count is None:
            return self.mine[key] if isinstance(self.mine.get(key), int) else 0
        self.mine[key] = count
        if not count:
            del self.mine[key]
        self.save()

    def save(self):
        from .monitoring import save
        self.path.parent.mkdir(parents=True, exist_ok=True)
        save(self.path, self.mine, durable=True)
        self.saved = time.monotonic()


def _right(path, row, check):
    try:
        digest = hashlib.sha256()
        with io_path(path).open('rb') as stream:
            while data := stream.read(2**24):
                digest.update(data)
                check()
        return digest.hexdigest() == row['sha256']
    except PermissionError as error:
        raise Stopped('in_use', 'Another program holds %s' % row['file']) from error
    except OSError:         # a part of the disk that cannot be read any more
        return False


def _away(path):
    """Remove a file that is not what was published, and what a making that was cut off left of it: a download never writes over one."""
    try:
        for each in (path, path.with_name(path.name + '.part')):
            io_path(each).unlink(missing_ok=True)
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


def older(machine, spec, name, rows):
    """(package, rows): the package that makes most of these weight files out of the ones this installation has, and which."""
    held, found, inside = _held(machine), (None, []), len(spec['models'][name]['cache']) + 1
    for package, about in spec['models'][name]['packages'].items():
        if about.get('upgrade'):
            known = about['upgrade']['from']
            made = [row for row in rows if row['file'][inside:] in known and held.get(row['file'][inside:]) == known[row['file'][inside:]]]
            if sum(row['bytes'] for row in made) > sum(row['bytes'] for row in found[1]):
                found = package, made
    return found


def make(old, change, row, folder):
    """One weight file from the earlier one of that name. False: that one is damaged or gone, and this one has to be fetched."""
    from safetensors import SafetensorError
    from .weight_upgrade import Damaged, upgrade
    try:
        upgrade(old, change, [row], folder)
        return True
    except BlockingIOError as error:
        raise Stopped('busy') from error
    except (Damaged, SafetensorError, OSError) as error:
        if getattr(error, 'errno', None) in FULL:
            raise NotEnoughDisk(row['bytes'], shutil.disk_usage(io_path(folder)).free) from error
        print('The earlier %s could not be used: %s: %s' % (row['file'], type(error).__name__, error), file=sys.stderr, flush=True)
        return False


def make_own(whole, base, row, target, base_sha256):
    """One small file of weights that share the base, from the whole one. False: that one is damaged or gone, or gives another
    file than the published one, and this one has to be fetched."""
    from .weight_own import Damaged, make as write
    try:
        if write(whole, base, row['file'], target, base_sha256=base_sha256) == (row['bytes'], row['sha256']):
            return True
        _away(Path(target))
        print('The installed %s gives another file than the published one' % row['file'], file=sys.stderr, flush=True)
    except (Damaged, OSError) as error:
        if getattr(error, 'errno', None) in FULL:
            raise NotEnoughDisk(row['bytes'], shutil.disk_usage(io_path(Path(target).parent)).free) from error
        print('The installed %s could not be used: %s: %s' % (row['file'], type(error).__name__, error), file=sys.stderr, flush=True)
    return False


def _held(machine):
    """{weight file: SHA-256} of the installation's own model, by its manifest."""
    try:
        manifest = json.loads(io_path(Path(machine['cache']) / 'manifest.json').read_text(encoding='utf-8'))
        return {row['file']: row['sha256'] for row in manifest['groups']}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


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


def _plan(root, spec, name, lacks, files):
    """(package that makes weights from earlier ones or None, the rows it makes, its own rows that are not here, bytes still to be
    written, {package that shares the base: its rows that are made from the whole weights})."""
    model, machine = spec['models'][name], json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8'))
    base, wanted = place(root, spec, name, 'base'), lacks.get('base', [])
    groups = [row for row in wanted if row.get('group') and files.tried(base / row['file']) < TRIES]
    helper, made = older(machine, spec, name, groups)
    lacking = files.lacking(place(root, spec, name, helper), model['packages'][helper]['files']) if helper else []
    if helper and _sum(lacking) > _sum(made):
        helper, made, lacking = None, [], []
    notes, left = files.notes(), 0
    folder = {package: place(root, spec, name, package) for package in (*lacks, helper) if package}    # once each: it reads the whole list
    for package, rows in [*lacks.items(), (helper, lacking)]:
        for row in rows:
            state, there = video_weights.state(dict(row, path=folder[package] / row['file']), notes)
            left += row['bytes'] - (there if state == 'partial' else 0)
    held = _held(machine)
    own = {package: [row for row in rows if held.get(row['file'], 0) == about['whole'].get(row['file'])
                     and files.tried(folder[package] / row['file']) < TRIES]
           for package, rows in lacks.items() if (about := model['packages'][package].get('own'))}
    return helper, made, lacking, left, own


def look(root, name, packages=(), *, spec=None):
    """What `install` would do, read only and at once: a file nobody has read yet counts as whole.

    {ready, download_bytes, made_bytes, write_bytes, free_bytes, needed_bytes}; needed_bytes: free space it asks for."""
    root, spec = Path(root), spec or catalog()
    from .model_batches import _links, known_copy
    files = _Files(root, name, reads=False)

    def lacking(package):
        folder = place(root, spec, name, package)
        for row in files.lacking(folder, spec['models'][name]['packages'][package]['files']):
            path = folder / row['file']
            copy = known_copy(dict(row, path=path), files.notes())
            if not copy or not _links(copy, path):
                yield row
    lacks = {package: list(lacking(package)) for package in dict.fromkeys(('base', *packages))}
    _, made, _, left, own = _plan(root, spec, name, lacks, files)
    made = _sum(made) + sum(map(_sum, own.values()))
    return dict(ready=not any(lacks.values()), download_bytes=left - made, made_bytes=made, write_bytes=left,
                free_bytes=_free(root), needed_bytes=left + _reserve(left) if left else 0)


def _reserve(left):
    return RESERVE if left > RESERVE else SMALL_RESERVE


def _free(root):
    folder = root / 'prepared'
    return shutil.disk_usage(io_path(folder if io_path(folder).is_dir() else root)).free


def install(root, name, packages=(), *, again=False, progress=None, check=None, fetch_file=transfer, spec=None, build=make, build_own=make_own):
    """`root`: the engine folder with machine.json. The base and these packages; returns the entry of machine.json.

    `again`: read every file once more, and replace what is damaged. `progress(done, total)`: bytes, whole files first.
    `check()` is called between pieces of work; what it raises stops the installation. Stopped: why it cannot go on."""
    from .locking import runtime_lock
    root, spec = Path(root), spec or catalog()
    progress, check = progress or (lambda done, total: None), check or (lambda: None)
    model = spec['models'][name]
    if not spec.get('repo') or not spec.get('revision'):
        raise Stopped('not_published', 'This model is not published yet: ' + name)
    wanted = list(dict.fromkeys(('base', *packages)))
    for package in wanted:
        if model['packages'][package].get('upgrade'):
            raise ValueError('This package is taken by the base itself: ' + package)
    try:
        with runtime_lock(root / 'beside-download.lock', inherit=False):
            files = _Files(root, name)
            try:
                return _install(root, name, spec, wanted, files, again, progress, check, fetch_file, build, build_own)
            finally:
                files.save()
    except BlockingIOError as error:
        raise Stopped('busy') from error
    except OSError as error:
        if error.errno in FULL:
            raise NotEnoughDisk(SMALL_RESERVE, _free(root)) from error
        raise


def _install(root, name, spec, wanted, files, again, progress, check, fetch_file, build, build_own):
    from .model_batches import _take, known_copy
    model, base = spec['models'][name], place(root, spec, name, 'base')
    # The packages that were not asked for are looked at as well: they are named, or not, as they are.
    others = [package for package, about in model['packages'].items() if not about.get('upgrade') and package not in wanted]
    lacks = {package: files.lacking(place(root, spec, name, package), model['packages'][package]['files'], check, again) for package in wanted}
    whole = [package for package in others if not files.lacking(place(root, spec, name, package), _used(model['packages'][package]['files']), check)]
    held = (json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8')).get('models') or {}).get(name)
    if held:        # nothing is made with weights that are known to be damaged, or while they are replaced
        _name(root, spec, name, whole + [package for package in wanted if not _used(lacks[package])])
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
    helper, made, lacking, left, own = _plan(root, spec, name, lacks, files)
    if left and _free(root) < left + _reserve(left):
        raise NotEnoughDisk(left + _reserve(left), _free(root))
    total = sum(_sum(model['packages'][package]['files']) for package in wanted) + _sum(lacking)
    done = total - sum(map(_sum, lacks.values())) - _sum(lacking)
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
        folder, failed = place(root, spec, name, package), threading.Event()

        def going():
            if failed.is_set():
                raise _Ended
            check()

        def one(row):
            going()
            path = folder / row['file']
            io_path(path.parent).mkdir(parents=True, exist_ok=True)
            _away(path)
            with _worded():
                fetch_file(root, dict(row, file='%s/%s' % (model['packages'][package]['folder'], row['file']), repo=spec['repo'], revision=spec['revision'],
                                      modelscope=spec.get('modelscope')), io_path(path), going, lambda current: moved(path, current))
            on_disk(path)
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

    def made_here(package, rows, work):
        """`work(row, path)` writes one file from the weights that are installed; what it cannot make is left to be fetched."""
        folder = place(root, spec, name, package)
        for row in rows:
            check()
            path = folder / row['file']
            count = files.tried(path)
            _away(path)
            files.tried(path, count + 1)
            if work(row, path):
                files.tried(path, 0)
                ready(path, row)
                lacks[package] = [each for each in lacks[package] if each is not row]
            else:
                files.tried(path, TRIES)        # the installed file stays as it is: not made from it again

    old, inside = json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8')).get('cache'), len(model['cache']) + 1
    if helper:
        fetch(helper, lacking)
        change = place(root, spec, name, helper) / model['packages'][helper]['upgrade']['change']
        made_here('base', made, lambda row, path: build(Path(old), change, dict(row, file=row['file'][inside:]), base / model['cache']))
    for package in wanted:                      # the base first: what shares it is made against its whole files
        if own.get(package):
            hashes = {row['file'][inside:]: row['sha256'] for row in model['packages']['base']['files']}
            made_here(package, own[package], lambda row, path: build_own(Path(old), base / model['cache'], row, path, hashes[row['file']]))
        fetch(package, lacks[package])
    files.mine[INSTALLED] = sorted({*wanted, *whole})
    return _name(root, spec, name, wanted + whole)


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
        whole = [package for package in model['packages'] if package in known and (folder := place(root, spec, name, package)) and all(
            video_weights.state(dict(row, path=folder / row['file']), notes)[0] == 'ready'
            for row in _used(model['packages'][package]['files']))]
        if 'base' in whole:
            models[name] = record(root, spec, name, whole)
    return models


def put_back(root):
    """Write what `named` finds missing. Never raises: the installation's own model works without it."""
    from .monitoring import save
    try:
        file = io_path(Path(root) / 'machine.json')
        models, machine = named(root), json.loads(file.read_text(encoding='utf-8'))
        if models != (machine.get('models') or {}):
            save(file, dict(machine, models=models), durable=True)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print('Models installed beside the usual one were not looked up: %s: %s' % (type(error).__name__, error), file=sys.stderr, flush=True)
    _sweep(Path(root))


GONE = re.compile(r'[a-z0-9][a-z0-9.-]*-[0-9a-f]{16}\.removing')        # a package's folder (place) that remove took away


def _sweep(root):
    """Delete what remove took away and could not empty, as when a scanner held a file of it."""
    from .locking import runtime_lock
    try:
        left = [path for path in io_path(root / 'prepared').glob('*.removing') if GONE.fullmatch(path.name) and path.is_dir()]
        if left:
            with runtime_lock(root / 'beside-download.lock', inherit=False):
                for path in left:
                    shutil.rmtree(path, ignore_errors=True)
    except OSError as error:                # another program has the lock, or the folder cannot be listed: at the next start
        print('What was left of a removed model was not deleted: %s' % type(error).__name__, file=sys.stderr, flush=True)


def _unnamed(root, spec, name, package):
    """machine.json without this package of the model; all else in it stays as it is."""
    from .monitoring import save
    machine = json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8'))
    entry = dict((machine.get('models') or {}).get(name) or {})
    before = dict(entry)
    if spec['models'][name]['packages'][package].get('sparse'):
        entry.pop('sparse', None)
    loras = {key: row for key, row in (entry.pop('loras', None) or {}).items() if key != package}
    if loras:
        entry['loras'] = loras
    if entry != before:
        save(root / 'machine.json', dict(machine, models=dict(machine['models'], **{name: entry})), durable=True)


@contextmanager
def _no_video(root):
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
    base stays, whatever else is made of it, and so does what this computer's only model needs for every video. A video being
    made reads its weights from here while it runs, so there is none until the folder has gone; `let_go`: asks an engine that
    only holds them, True when none does."""
    from .locking import runtime_lock
    root, spec = Path(root), spec or catalog()
    about = spec['models'][name]['packages'][package]
    if package == 'base' or about.get('upgrade') or about.get('own'):     # the last: the usual weights may be made of it
        raise ValueError('This package is not removed by itself: ' + package)
    from .chosen_model import is_own
    default = spec.get('default') or {}
    if (name, package) == (default.get('model'), default.get('lora')) and is_own(
            json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8')), name):
        raise Stopped('in_use')
    try:
        with runtime_lock(root / 'beside-download.lock', inherit=False):
            files, folder = _Files(root, name), root / 'prepared' / place(Path(), spec, name, package).parts[1]
            gone = folder.with_name(folder.name + '.removing')
            try:
                if io_path(gone).is_dir():
                    shutil.rmtree(io_path(gone))        # what an earlier try left
                with _no_video(root):
                    if let_go is not None and not let_go():
                        raise Stopped('in_use')
                    away = io_path(folder).is_dir()
                    if away:                            # first: Windows refuses it while a program has a file of it open
                        io_path(folder).rename(io_path(gone))
                    try:
                        _unnamed(root, spec, name, package)
                    except BaseException:
                        if away:
                            io_path(gone).rename(io_path(folder))
                        raise
                    files.mine[INSTALLED] = [each for each in files.mine.get(INSTALLED) or [] if each != package]
                    files.save()
                # It is removed now. What a program still holds of it goes at the next start (put_back).
                shutil.rmtree(io_path(gone), ignore_errors=True)
            except PermissionError as error:            # a program has a file of it open
                raise Stopped('in_use') from error
    except BlockingIOError as error:
        raise Stopped('busy') from error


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
