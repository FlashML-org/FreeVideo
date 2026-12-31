"""One set of weight files where an installation has two that say the same.

A model beside the installation's own brings its base whole where the installation's own weights are not here. Once those are, the base
can be read from them and a small change (weight_own, model_folder.share), as it is wherever they were here first, and its own files
are 20 GB that nothing needs. They go one by one: a file goes only after what is read in its place was compared with it, tensor by
tensor, and after that is written down. A file that is still there is used as before (model_folder.sources), so a stop at any moment
leaves a model that makes videos, and the next call goes on.

`prove` reads the weights and needs torch: it is run by the engine's Python (`python -m freevideo_engine.one_base --root DIR MODEL`).
`drop` removes files and is called where no engine holds them.

`Keeper` does both in the page service without a word from anybody: it reads while nothing is made, and stops as soon as something is.
What was compared is kept in one-base.json, so that it is not read again, and the files go at a moment when no engine holds a model,
at the latest a little after the next start. It fetches nothing: without the change on the disk it does nothing. The change comes
with the installation's own weights where the person downloads those (`along`), and is counted in what they are told.
"""
import argparse
from contextlib import suppress
import json
import logging
import os
import re
from pathlib import Path
import subprocess
import sys
import threading
import time

from . import beside_install, beside_places, model_folder
from .beside_install import Stopped
from .long_paths import io_path


def _stamp(path):
    info = io_path(path).stat()
    return [info.st_size, info.st_mtime_ns]


def spare(root, name, *, spec=None, own=None):
    """(package of the change, folder of the installation's own weights, [weight files of the base that could be read from there]).
    By names, sizes and what the manifests say, no weights are read; (None, None, []) where nothing is to be done or it may not be.
    `own`: (folder, {file: row}) of whole weights that are to come, instead of those that are here."""
    from . import other_installations
    nothing = None, None, []
    root, spec = Path(root), spec or beside_install.catalog()
    model = spec['models'][name]
    base = beside_install.place(root, spec, name, 'base')
    cache = base / model['cache']
    try:
        if beside_install.away(root, spec, name, 'base') or beside_places.of_another(root, beside_install.whole_folder(root, spec, name, 'base').parent):
            return nothing
        if other_installations.lent(root, cache) is not None:       # that one may be of a version that reads whole files only
            return nothing
        machine = None if own else json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8'))
        known = model_folder.noted(cache)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return nothing                  # it cannot be said now
    folder, held = own or beside_install._own_weights(machine)
    if folder is None or beside_install.resolved(folder) == beside_install.resolved(cache):
        return nothing
    inside, best = len(model['cache']) + 1, nothing
    for package, about in model['packages'].items():
        if not about.get('upgrade'):
            continue
        change = beside_install.place(root, spec, name, package) / about['upgrade']['change']
        # What is read through another change already stays with that one: a folder names one change for all its files.
        if known and not (beside_install.resolved(known['whole']) == beside_install.resolved(folder)
                          and beside_install.resolved(known['change']['path']) == beside_install.resolved(change)):
            continue
        found = [file for row in beside_install._weights(model['packages']['base']['files']) if (file := row['file'][inside:]) in held
                 and held[file]['sha256'] == about['upgrade']['from'].get(file) and _alone(cache / file)]
        if len(found) > len(best[2]):
            best = package, folder, found
    return best


def along(root, prepared, rows, *, planned=None, spec=None):
    """What setup fetches with the installation's own whole weights (`rows`, those of `prepared`), so that the base of a model beside
    can be read from them: rows as those, each with `at`, where it goes. Nothing where it is not less, nor for weights that are here: nobody asked for a
    download then, unless this one was begun with them. `planned`: only what the person was told (`at` of the plan's rows)."""
    if not prepared or not prepared.get('cache') or not any(row.get('prepared') for row in rows):
        return []
    root, spec = Path(root), spec or beside_install.catalog()
    if not spec.get('repo') or not spec.get('revision'):
        return []
    inside = Path(prepared['cache']).relative_to(prepared['directory']).as_posix() + '/'
    coming = {row['file'][len(inside):]: row for row in rows if row.get('prepared') and row['file'].startswith(inside)}
    if not coming or planned is not None and not planned:
        return []
    whole, found = all(_sized(Path(prepared['cache']) / file, row['bytes']) for file, row in coming.items()), []
    for name, model in spec['models'].items():
        package, _, files = spare(root, name, spec=spec, own=(Path(prepared['cache']), coming))
        if package is None or beside_install.away(root, spec, name, package):
            continue
        base = {row['file'][len(model['cache']) + 1:]: row['bytes'] for row in model['packages']['base']['files']}
        about, folder = model['packages'][package], beside_install.place(root, spec, name, package)
        if sum(row['bytes'] for row in about['files']) >= sum(base[file] for file in files):
            continue
        if planned is None and whole and not _begun(folder):
            continue
        for row in about['files']:
            if planned is not None and str(folder / row['file']) not in planned:
                continue
            file = '%s/%s' % (about['folder'], row['file'])
            found.append(dict(file=file, bytes=row['bytes'], sha256=row['sha256'], repo=spec['repo'], revision=spec['revision'], prepared=True,
                              at=str(folder / row['file']), **_copy(spec, file)))
    return found


def _sized(path, size):
    try:
        return io_path(path).stat().st_size == size
    except OSError:
        return False


def _begun(folder):
    """Something of it came before a stop."""
    try:
        return next(io_path(folder).iterdir(), None) is not None
    except OSError:
        return False


def _copy(spec, file):
    """The same file on ModelScope, as setup's rows name it."""
    found = re.fullmatch(r'https://[^/]+/models/([^/]+/[^/]+)/resolve/([^/]+)', spec.get('modelscope') or '')
    return dict(modelscope=dict(repo=found[1], revision=found[2], file=file)) if found else {}


def _here(root, spec, name, package):
    """Whether all files of this package are on the disk with their size."""
    folder = beside_install.place(root, spec, name, package)
    return all(_sized(folder / row['file'], row['bytes']) for row in spec['models'][name]['packages'][package]['files'])


def _alone(path):
    """It is here, and its bytes are free once it is gone: no other folder has the same file."""
    try:
        return io_path(path).is_file() and io_path(path).stat().st_nlink == 1
    except OSError:
        return False


def same(whole, change, own, file):
    """Whether the weight file `file` read from `whole` and `change` has the tensors of `own`: the same names, kinds, shapes and bytes."""
    import torch
    from .weight_delta import add
    from .weight_own import Weights, layout, own_changes
    places = layout(whole, change, file)
    with Weights(own) as mine, Weights(whole) as there, Weights(change) as other:
        if set(mine.about) != set(places):
            return False
        for name, (path, called) in places.items():
            source, about = (other if path == change else there), mine.about[name]
            if any(source.about[called][key] != about[key] for key in ('dtype', 'shape')):
                return False
            value = torch.frombuffer(source.raw(called), dtype=torch.int8) if about['data_offsets'][0] != about['data_offsets'][1] else torch.empty(0, dtype=torch.int8)
            if (parts := own_changes(change, name, names={name}).get('')) is not None:
                add(value, *parts)
            if value.numpy().tobytes() != mine.raw(name):
                return False
    return True


def prove(root, name, *, done=(), check=lambda: None, spec=None):
    """For each file `spare` names: read all three and yield what `drop` takes, {file, was: how the three were when they were read}. A file
    that differs, or another that is damaged, is passed over: it stays where it is. `done`: files that need not be read again."""
    from .media_request import digest
    from .weight_upgrade import Damaged
    root, spec = Path(root), spec or beside_install.catalog()
    package, folder, files = spare(root, name, spec=spec)
    files = [file for file in files if file not in done]
    if not files:
        return
    about, model = spec['models'][name]['packages'][package], spec['models'][name]
    change, cache = beside_install.place(root, spec, name, package) / about['upgrade']['change'], beside_install.place(root, spec, name, 'base') / model['cache']
    try:
        before = _stamp(change)
        if digest(change) != beside_install._change_row(about)['sha256']:
            return
    except FileNotFoundError:           # it has to be fetched first
        return
    for file in files:
        check()
        try:
            was = dict(whole=_stamp(folder / file), change=before, own=_stamp(cache / file))
            right = digest(folder / file) == about['upgrade']['from'][file] and same(folder / file, change, cache / file, file)
            if right and was == dict(whole=_stamp(folder / file), change=_stamp(change), own=_stamp(cache / file)):
                yield dict(file=file, was=was)
        except (FileNotFoundError, Damaged):
            continue


def drop(root, name, proven, *, let_go=None, spec=None):
    """Remove these files of the base (`prove`); the bytes that are free now. First it is on the disk that they are read from the whole ones
    and the change, then they go. No video is made meanwhile and none can begin. Stopped: in_use, busy, write_failed."""
    from .locking import runtime_lock
    from .shared_file import remove
    root, spec = Path(root), spec or beside_install.catalog()
    try:
        with runtime_lock(root / 'beside-download.lock', inherit=False), beside_install.no_video(root):
            package, folder, files = spare(root, name, spec=spec)
            if not files or not _here(root, spec, name, package):
                return 0
            about, model = spec['models'][name]['packages'][package], spec['models'][name]
            change, cache = beside_install.place(root, spec, name, package) / about['upgrade']['change'], beside_install.place(root, spec, name, 'base') / model['cache']

            def as_read(row):
                with suppress(FileNotFoundError):
                    return row['was'] == dict(whole=_stamp(folder / row['file']), change=_stamp(change), own=_stamp(cache / row['file']))
                return False
            going = [row['file'] for row in proven if row['file'] in files and as_read(row)]
            if not going:
                return 0
            if let_go is not None and not let_go():
                raise Stopped('in_use')
            known = model_folder.noted(cache)
            through = {file: row['sha256'] for file, row in (known or dict(files={}))['files'].items()} | {file: about['upgrade']['from'][file] for file in going}
            try:
                model_folder.share(cache, folder, change, through, change_sha256=beside_install._change_row(about)['sha256'])
            except ValueError as error:
                raise Stopped('write_failed', str(error)) from error
            notes, freed = beside_install._Files(root, name), 0
            try:
                for file in going:
                    size = io_path(cache / file).stat().st_size
                    try:
                        remove(io_path(cache / file), tries=3)
                    except PermissionError as error:        # a program has it open: it is used as before, and goes the next time
                        raise Stopped('in_use', 'Another program holds %s' % file) from error
                    notes.mine.pop(str(cache / file), None)
                    freed += size
            finally:
                notes.save()
            return freed
    except BlockingIOError as error:
        raise Stopped('busy') from error


FILE = 'one-base.json'
DELAY = 45.         # after the start of the page service: the page opens first
POLL = 2.           # while it reads: a video that begins has the disk again at once
REST = 60.          # while something waits for an engine to end
NOTHING = 3600.     # where there is no second copy: one comes with a download, and the service starts again after most of those
AGAIN = 6 * 3600.   # after a reading that failed


def _read(root, name):
    """What was compared before, as `drop` takes it; it looks at each file again itself."""
    try:
        rows = json.loads(io_path(Path(root) / FILE).read_text(encoding='utf-8'))[name]
        return [row for row in rows if isinstance(row, dict) and isinstance(row.get('file'), str) and isinstance(row.get('was'), dict)]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def compared(root, name, spec):
    """The rows of it that still say how these files are: one that was written to since has to be read again."""
    package, folder, files = spare(root, name, spec=spec)
    if not files:
        return []
    about, model, found = spec['models'][name]['packages'][package], spec['models'][name], []
    change, cache = beside_install.place(root, spec, name, package) / about['upgrade']['change'], beside_install.place(root, spec, name, 'base') / model['cache']
    for row in _read(root, name):
        with suppress(OSError):
            if row['file'] in files and row['was'] == dict(whole=_stamp(folder / row['file']), change=_stamp(change), own=_stamp(cache / row['file'])):
                found.append(row)
    return found


def _write(root, name, rows):
    from .monitoring import save
    if rows:
        save(Path(root) / FILE, {name: rows}, durable=True)
    else:
        with suppress(OSError):
            io_path(Path(root) / FILE).unlink()


def _reader(root, name):
    """The engine's Python at work on `prove`; None before there is an engine."""
    from . import processes
    from .engine_helper import engine_python
    python = engine_python()
    if python is None:
        return None
    command = processes.module_command('freevideo_engine.one_base', '--root', str(root), '--behind', name)
    command[0] = python
    environment = dict(os.environ, CUDA_VISIBLE_DEVICES='', HIP_VISIBLE_DEVICES='', PYTHONUTF8='1', PYTHONIOENCODING='utf-8',
                       OMP_NUM_THREADS='2', MKL_NUM_THREADS='2', OPENBLAS_NUM_THREADS='2')
    return processes.popen(command, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           text=True, encoding='utf-8', errors='replace', supervise=True, start_new_session=True)


class Keeper:
    """`working()`: something is made or loaded now. `held()`: an engine may have the weights open."""

    def __init__(self, root, *, spec=None, working=None, held=None, reader=_reader, clock=time.monotonic):
        from . import idle_release
        self.root, self.spec = Path(root), spec or beside_install.catalog()
        self.working, self.held, self.reader, self.clock = working or idle_release.working, held or idle_release.held, reader, clock
        self.process, self.model, self.rows, self.not_before = None, None, [], None
        self.more, self.whole = True, False     # whether a look soon is of use; whether all of it was compared

    def look(self):
        """One look. The bytes that went, or 0."""
        if self.working():
            self.stop()
            return 0
        if self.process is not None:
            if self.process.poll() is None:
                return 0
            self.ended()
        if self.whole and self.held():          # asked without the disk: it may sleep
            return 0
        self.more, self.whole = False, False
        for name in self.spec['models']:
            package, _, files = spare(self.root, name, spec=self.spec)
            if not files or not _here(self.root, self.spec, name, package):
                continue
            known = compared(self.root, name, self.spec)
            self.more, self.whole = bool(known), len(known) == len(files)
            if known and not self.held():
                return self.drop(name, known)
            if not self.whole and (self.not_before is None or self.clock() >= self.not_before):
                self.more = True
                self.read(name)
            return 0
        return 0

    def read(self, name):
        self.process = self.reader(self.root, name)
        if self.process is None:
            return
        self.model, self.rows = name, _read(self.root, name)
        threading.Thread(target=self._follow, args=(self.process, name, self.rows), name='freevideo-one-base', daemon=True).start()

    def _follow(self, process, name, rows):
        """Each file that was compared is written down at once: a stop costs the one that was being read."""
        with process.stdout:
            for line in process.stdout:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and 'file' in row:
                    rows[:] = [each for each in rows if each['file'] != row['file']] + [row]
                    with suppress(OSError):
                        _write(self.root, name, rows)

    def ended(self):
        """Read to the end. What is not among the rows differs, is damaged, or could not be read: not again before a while."""
        self.process, self.not_before = None, self.clock() + AGAIN

    def stop(self):
        process, self.process = self.process, None
        if process is not None:
            from . import processes
            processes.stop(process, grace=1)

    def drop(self, name, rows):
        try:
            freed = drop(self.root, name, rows, let_go=lambda: not self.held(), spec=self.spec)
        except Stopped as error:            # a video began, or a program has a file open: the next look
            logging.info('[FreeVideo] The second copy of model files stays for now (%s).', error.reason)
            return 0
        left = {row['file'] for row in rows if row['file'] in spare(self.root, name, spec=self.spec)[2]}
        _write(self.root, name, [row for row in rows if row['file'] in left])
        if freed:
            logging.info('[FreeVideo] Removed %.1f GB of model files that were on the disk twice.', freed / 1e9)
        return freed

    def run(self, sleep=time.sleep):
        sleep(DELAY)
        while True:
            try:
                self.look()
            except Exception:               # noqa: BLE001 - never more than files that stay
                logging.warning('[FreeVideo] Looking for model files that are here twice failed', exc_info=True)
            sleep(POLL if self.process is not None else REST if self.more else NOTHING)


def start(root):
    keeper = Keeper(root)
    threading.Thread(target=keeper.run, name='freevideo-one-base-keeper', daemon=True).start()
    return keeper


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--behind', action='store_true', help='let everything else on this computer go first')
    parser.add_argument('model')
    options = parser.parse_args(argv)
    if options.behind:
        from .precompile import lower_priority
        lower_priority()
    done = {row['file'] for row in compared(options.root, options.model, beside_install.catalog())}
    print(json.dumps(dict(total=len(spare(options.root, options.model)[2]))), flush=True)
    for row in prove(options.root, options.model, done=done):
        print(json.dumps(row), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
