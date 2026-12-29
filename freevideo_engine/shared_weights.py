"""One copy of what two prepared models have in common: `collect` leaves the usual model's whole weight files out, once the
base and the small files with what only it has are there (weight_own, beside_install), and `give_back` makes them again.

A whole file goes only after the two it is made from were read and are what was published, and `shared.json` that names them
is on the disk (model_folder.share); a whole one that is there is always the one that is used. So a stop or a power cut at
any moment leaves each file readable, and either call goes on from there. A model that was not published as it is here, or
that another installation uses, by links or in its place, stays as it is.

Whoever calls sees to it that no version that can still be opened needs them whole, or that the way back to it makes them
again first (`before_going_back`). Both read every byte, which takes minutes, and FreeVideo can be used meanwhile: `collect`
takes the leases of the setup and the engine only for the moment in which files go, and `give_back` puts its files into
place together at the end. An engine that has the model loaded reads on where it began (shared_reading.Places), so it has to
let go of it before files go (`let_go`); files that come back change nothing for it.

  python -m freevideo_engine.shared_weights --root ROOT give-back
  python -m freevideo_engine.shared_weights --root ROOT collect MODEL PACKAGE
"""
import argparse
from contextlib import ExitStack, suppress
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

from . import beside_install, model_folder
from .beside_install import NotEnoughDisk, SMALL_RESERVE, Stopped
from .locking import runtime_lock
from .long_paths import io_path

# The engine reads a block from two files (shared_reading), but not the one for Macs (backends/mps_weights).
ENGINE_READS = sys.platform != 'darwin'

USED = 'weights-used.json'      # {model or 'own': dict(films, first, last)}: which weights made videos here, and when
ENOUGH, DAYS = 10, 7            # videos made with the base, and days since the first, before anything goes
KEPT = 'weights-kept.json'      # what was in the way of `collect` the last time: a file that is not what it should be
MADE = 'whole.part'             # whole files made again wait in here, in the model's folder, until all are
WAIT = 60                       # seconds: the other of the two stops at its next file
SILENT = 300                    # seconds without a word from the way back, which has one for each file: it hangs
DEAF = 30                       # the same once it was told to stop: it looks at each file
USERS = 'used-by'               # in the model's folder: a note of each other installation that is set to use it
SHORT = 30 * 10**9              # with less room than this it goes without waiting for the days


def note_film(root, model, now=None):
    """A finished video was made with this model of beside_models.json ('' for the installation's own weights). Numbers and
    times only. Never raises: a video that is not counted only makes `against` wait longer."""
    from .monitoring import save
    try:
        now, value = time.time() if now is None else now, used(root)
        row = value.get(model or 'own') or dict(films=0, first=now)
        save(Path(root) / USED, dict(value, **{model or 'own': dict(row, films=row['films'] + 1, last=now)}), durable=True)
    except (OSError, ValueError, KeyError, TypeError):
        pass


def used(root):
    try:
        value = json.loads(io_path(Path(root) / USED).read_text(encoding='utf-8'))
        return {name: row for name, row in value.items() if type(row['films']) is int and row['first'] <= row['last']}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def against(root, name, *, spec=None, now=None):
    """What still speaks against `collect`, in words; [] when it may be done by itself.

    not_published; not_default: requests are still made with the installation's own model; few_films: fewer than ENOUGH
    videos were made with this one; earlier_versions: one that can still be opened, by going back once or several times, was
    published before `since` and needs the whole files. They are made again on the way there, so this holds only for the
    first DAYS with the base, in which going back is likely, and not where the disk is short of room."""
    from .update_rollback import none_opens_before
    spec = spec or beside_install.catalog()
    if not spec.get('repo') or not spec.get('since'):
        return ['not_published']
    if not ENGINE_READS:
        return ['not_supported']
    found = []
    if (spec.get('default') or {}).get('model') != name:
        found.append('not_default')
    films, now = used(root).get(name) or dict(films=0, first=now), time.time() if now is None else now
    if films['films'] < ENOUGH:
        found.append('few_films')
    elif now - films['first'] < DAYS * 86400 and shutil.disk_usage(io_path(root)).free >= SHORT and not none_opens_before(root, spec['since']):
        found.append('earlier_versions')
    return found


def due(root, *, spec=None):
    """(model, package) `collect` can be called with by itself now, or None. Reads a few small files only."""
    try:
        spec = spec or beside_install.catalog()
        name = (spec.get('default') or {}).get('model')
        if not name or against(root, name, spec=spec):
            return None
        folder = _own_folder(root)
        if model_folder.shared(folder) and not any(
                io_path(folder / name).exists() for name in (MADE, *(row['file'] for row in _groups(folder)))):
            return None         # done
        if (kept := _kept(root)) and _as_it_is(kept['path']) == kept['was'] and (
                kept.get('reason') not in ('in_use', 'unreachable', 'disk_space') or 0 <= time.time() - kept.get('at', 0) < 86400):
            return None         # minutes of reading would find the same again; what held a file, or a folder that was elsewhere, may be different tomorrow
        have = {row['file']: row['sha256'] for row in _groups(folder)}
        return next(((name, package) for package, row in spec['models'][name]['packages'].items()
                     if (row.get('own') or {}).get('whole') == have and io_path(beside_install.place(root, spec, name, package)).is_dir()
                     and all(_within(root, beside_install.place(root, spec, name, each)) for each in ('base', package))), None)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _within(root, folder):
    """Whether it is saved in the installation itself, not on another disk (beside_places)."""
    return (Path(root) / 'prepared') in Path(folder).parents


def _kept(root):
    try:
        value = json.loads(io_path(Path(root) / KEPT).read_text(encoding='utf-8'))
        return value if isinstance(value['path'], str) and 'was' in value else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _own_folder(root):
    return Path(json.loads(io_path(Path(root) / 'machine.json').read_text(encoding='utf-8'))['cache'])


def say_used(root, folder=None):
    """An installation that is set to use a model in another one's folder leaves a note there, so that its files stay. `folder`:
    the one it is being set to."""
    from .monitoring import save
    with suppress(OSError, RuntimeError, ValueError, KeyError, TypeError):
        root = Path(root).resolve()
        folder = Path(folder or _own_folder(root))
        inside = io_path(folder).resolve().is_relative_to(io_path(root / 'prepared').resolve())
        note = folder / USERS / (hashlib.sha256(str(root).encode()).hexdigest()[:16] + '.json')
        if not inside and io_path(folder / 'manifest.json').is_file() and not io_path(note).is_file():
            save(note, dict(root=str(root)), durable=True)


def opened():
    """The engine folders of the installations that this person's launcher opened last: the settings name two at most."""
    from . import launcher_settings
    found = []
    with suppress(OSError, RuntimeError, ValueError):
        for path in launcher_settings.model_directory_store().paths:
            for file in (path, path.with_suffix('.previous.json')):
                found.append((launcher_settings.read(file).get('installation') or {}).get('engine'))
    return list(filter(None, found))


def lent(root, folder):
    """The engine folder of another installation that is set to use the weights in `folder`, or None. By the notes they leave.
    One of an earlier version leaves none: the launcher leaves it when it opens another one instead (launcher_settings), and so
    does the page (startup_work). One that was last opened before this version came cannot be known; it fetches what it lacks,
    and that then stays (came_back)."""
    others = opened()
    for note in io_path(Path(folder) / USERS).glob('*.json'):
        others.append(json.loads(note.read_text(encoding='utf-8'))['root'])
    for other in others:
        try:
            if not io_path(Path(other)).samefile(io_path(Path(root))) and io_path(_own_folder(other)).samefile(io_path(Path(folder))):
                return Path(other)
        except (FileNotFoundError, NotADirectoryError, KeyError, TypeError):
            continue        # gone, or not set up
    return None


def before_going_back(root, version, *, source, progress=lambda done, total: None, cancelled=lambda: False, spec=None):
    """Called on the way back to an earlier product version: when that one knows only whole weight files and they are not
    all here, they are made again first, in the engine's Python (the launcher has no PyTorch). Raises Stopped (`cancelled`
    when that says so), NotEnoughDisk or OSError; nothing is lost then, and this version goes on as it was.

    Returns what keeps `collect` from starting or going on: the caller closes it when this version stays after all."""
    from .release_notes import older
    since = (spec or beside_install.catalog()).get('since')
    try:
        machine = json.loads(io_path(Path(root) / 'machine.json').read_text(encoding='utf-8'))
        folder = machine['cache']
    except (FileNotFoundError, KeyError):
        return ExitStack()      # nothing installed
    if version and since and not older(dict(product_version=version), dict(product_version=since)):
        return ExitStack()
    with ExitStack() as held:
        held.enter_context(_staying_whole(root, wait_seconds=WAIT))
        # Looked at once nothing can go any more. Something is written there: whether it can be read is found out by who does it.
        if _written(folder):
            _make_whole(root, machine, source, progress, cancelled)
        return held.pop_all()


def _written(folder):
    try:
        os.lstat(io_path(Path(folder) / model_folder.SHARED))
        return True
    except (FileNotFoundError, NotADirectoryError):
        return False


def _make_whole(root, machine, source, progress, cancelled):
    from . import processes
    process = processes.popen(
        processes.module_command('freevideo_engine.shared_weights', '--root', root, 'give-back', python=machine['python'], source=source),
        env=dict(os.environ, CUDA_VISIBLE_DEVICES='', HIP_VISIBLE_DEVICES='', PYTHONUTF8='1', PYTHONIOENCODING='utf-8'),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding='utf-8', errors='replace', start_new_session=True, supervise=True)
    over, quiet = threading.Event(), [0]

    def watch():
        told = False
        while not over.wait(.2):
            # Counted here, not read from a clock: a computer that slept meanwhile did not wait for it.
            quiet[0] += .2
            if not told and cancelled():
                with suppress(OSError):
                    process.stdin.close()       # it removes what it made, and ends (main)
                told, quiet[0] = True, 0
            if quiet[0] > (DEAF if told else SILENT):
                # As after a power cut: every file can be read, and the next call goes on from there.
                with suppress(OSError, RuntimeError, subprocess.SubprocessError):
                    processes.stop(process, grace=5)
                break
        with suppress(OSError):
            process.stdin.close()
    watcher, said = threading.Thread(target=watch, daemon=True), {}
    watcher.start()
    for line in process.stdout:
        quiet[0] = 0
        try:
            said = json.loads(line)
        except ValueError:
            continue
        if 'done' in said:
            progress(said['done'], said['total'])
    over.set()
    watcher.join()
    if process.wait() or 'made' not in said:
        if said.get('stopped') == 'disk_space':
            raise NotEnoughDisk(said['needed_bytes'], said['free_bytes'])
        raise Stopped(said.get('stopped') or ('cancelled' if cancelled() else 'weights_not_made'), **{k: v for k, v in said.items() if k == 'file'})
    if cancelled():
        raise Stopped('cancelled')


def _staying_whole(root, wait_seconds=0):
    """Held from the look at the files until an earlier version is open: that one needs them whole."""
    return runtime_lock(io_path(Path(root) / 'launcher' / 'whole-weights.lock'), inherit=False, wait_seconds=wait_seconds)


def _leases(root):
    """No setup, no engine, no way back, no other change of this installation, or BlockingIOError."""
    with ExitStack() as held:
        held.enter_context(_staying_whole(root))
        for path in (root / 'setup.lock', Path(os.environ.get('FREEVIDEO_LOCK_PATH') or root / 'engine.lock'), root / 'launcher' / 'host-setup.lock'):
            held.enter_context(runtime_lock(io_path(path), inherit=False))
        return held.pop_all()


def _as_it_is(path):
    try:
        found = io_path(path).stat()
    except FileNotFoundError:
        return None
    return [found.st_size, found.st_mtime_ns, found.st_nlink]


def _alone(folder, wait_seconds=0):
    """One of `collect` and `give_back` at a time (BlockingIOError for the second): the one removes the whole files the other
    has just made, and the other the note that says how to do without them."""
    return runtime_lock(io_path(Path(folder) / 'shared-weights.lock'), inherit=False, wait_seconds=wait_seconds)


def _groups(folder):
    return json.loads(io_path(Path(folder) / 'manifest.json').read_text(encoding='utf-8'))['groups']


def _is(path, row, last=False):
    """`last`: nobody reads it after this, so the system need not keep it in memory in place of other files."""
    path = io_path(path)
    if not path.is_file() or path.stat().st_size != row['bytes']:
        return False
    with path.open('rb') as stream:
        found = hashlib.file_digest(stream, 'sha256').hexdigest()
        if last and hasattr(os, 'posix_fadvise'):
            os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    return found == row['sha256']


def collect(root, name, package, *, spec=None, check=lambda: None, progress=lambda done, total: None, let_go=lambda: None):
    """Remove the whole weight files of the installation's own model that `package` of `name` stands for; the bytes that are
    free now. `check` is called before each file is read or goes, and what it raises stops the work there. `let_go`: all is
    read and right, and an idle engine has to let go of the model now, or this raises too.

    Stopped: not_supported (this version's engine reads whole files only), elsewhere (the weights are not in this
    installation's own folder, so another program may read them, or the base is saved on another disk: these videos would
    need that one connected as well), not_published (these weights were made on this
    computer, or `path` is damaged), linked (another folder has the same files: nothing would be free), lent (another
    installation is set to use them), unreachable (the base or the small files, from the model's folder), disk_space (no room
    for the note itself), came_back (whole files that had gone are here again: a program of an earlier version uses them and
    would get them again each time), incomplete (the base or the small files are not all here, or `path` is
    damaged), busy, in_use."""
    from .shared_file import remove
    root, spec = Path(root), spec or beside_install.catalog()
    if not ENGINE_READS:
        raise Stopped('not_supported')
    folder = _own_folder(root)
    if not io_path(folder).resolve().is_relative_to(io_path(root / 'prepared').resolve()):
        raise Stopped('elsewhere')
    model, rows = spec['models'][name], {row['file']: row for row in _groups(folder)}
    whole, small = model['packages'][package]['own']['whole'], {row['file']: row for row in model['packages'][package]['files']}
    if {file: row['sha256'] for file, row in rows.items()} != whole:
        raise Stopped('not_published')
    base = beside_install.place(root, spec, name, 'base') / model['cache']
    own = beside_install.place(root, spec, name, package)
    if not all(_within(root, place) for place in (base, own)):
        raise Stopped('elsewhere')
    under = {row['file'][len(model['cache']) + 1:]: row for row in model['packages']['base']['files']}
    try:
        _leases(root).close()       # not minutes of reading for nothing
        with _alone(folder):
            read = {}
            there = [file for file in rows if io_path(folder / file).is_file()]
            if _written(folder) and not io_path(folder / MADE).exists():
                gone = io_path(folder / model_folder.SHARED).stat().st_mtime_ns
                for file in there:
                    if io_path(folder / file).stat().st_mtime_ns > gone:
                        raise Stopped('came_back', file=file, path=str(folder / file))
            total = 3 * len(rows) + len(there)
            done = 0

            def step():
                nonlocal done
                done += 1
                progress(done, total)
            if any(io_path(folder / file).stat().st_nlink > 1 for file in there):
                raise Stopped('linked')
            _not_lent(root, folder)
            for file in rows:
                check()
                with _staying_whole(root):      # busy once the way back to an earlier version has begun
                    pass
                for place, row in ((base / file, under[file]), (own / file, small[file]), (folder / file, rows[file])):
                    if place != folder / file or file in there:
                        read[place] = _as_it_is(place)
                        if not _is(place, row, last=place == folder / file):
                            raise Stopped('not_published' if place == folder / file else 'incomplete', file=file, path=str(place))
                    step()
            let_go()
            with _leases(root):
                if _own_folder(root) != folder or any(_as_it_is(place) != was for place, was in read.items()):
                    raise Stopped('busy')       # something was changed since it was read
                _not_lent(root, folder)
                try:
                    model_folder.share(folder, base, own, {file: dict(base=under[file]['sha256'], own=small[file]['sha256']) for file in rows})
                except (OSError, ValueError) as error:
                    full = getattr(error, 'errno', None) in beside_install.FULL or getattr(error, 'winerror', None) == 112
                    raise Stopped('disk_space' if full else 'unreachable', path=str(folder / model_folder.SHARED)) from error
                # From a way back that was cut short. Not before now: it says why whole files are newer than the note.
                shutil.rmtree(io_path(folder / MADE), ignore_errors=True)
                freed = 0
                for file in there:
                    check()
                    try:
                        remove(io_path(folder / file), tries=3)
                    except OSError as error:
                        raise Stopped('in_use', file=file, path=str(folder / file)) from error
                    freed += rows[file]['bytes']
                    step()
                return freed
    except (BlockingIOError, FileNotFoundError) as error:       # or gone since it was read
        raise Stopped('busy') from error


def _not_lent(root, folder):
    try:
        other = lent(root, folder)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Stopped('lent') from error        # there is one, and what it uses cannot be read now
    if other is not None:
        raise Stopped('lent')


def give_back(folder, *, check=lambda: None, progress=lambda done, total: None, wait_seconds=0):
    """The whole weight files of the model in `folder` again, without a network, for a version that knows no others; how many
    were made. The base and the small files stay. All come into place together: ended before that, by `check` or an error,
    nothing is different, and what was made is removed (after a power cut the next call finds it and goes on).
    Stopped: disk_space, incomplete (`file`), busy, in_use (`file` is held by another program; the next call goes on)."""
    from .monitoring import on_disk
    from .shared_file import remove, replace
    from .weight_own import restore
    folder = Path(folder)
    made = folder / MADE
    try:
        with _alone(folder, wait_seconds):
            try:
                known = model_folder.noted(folder)
            except OSError as error:
                raise Stopped('in_use', file=model_folder.SHARED) from error
            except ValueError:
                known = dict(files={row['file'] for row in _groups(folder)}, base=None)     # fine when all of them are whole
            if known is None:
                return 0
            asked = [row for row in _groups(folder) if row['file'] in known['files']]
            rows, wanted, begun = [], [], io_path(made).exists()
            try:
                # Every file is read: one of that name may be what an earlier version left of a repair.
                for row in asked:
                    check()
                    progress(0, sum(row['bytes'] for row in asked))
                    if not _is(folder / row['file'], row):
                        rows.append(row)
                        if not _is(made / row['file'], row):
                            wanted.append(row)
                if wanted and known['base'] is None:
                    raise Stopped('incomplete', file=model_folder.SHARED)
                total = sum(row['bytes'] for row in rows)
                done = total - sum(row['bytes'] for row in wanted)
                need, free = total - done + SMALL_RESERVE, shutil.disk_usage(io_path(folder)).free
                if wanted and free < need:
                    raise NotEnoughDisk(need, free)
                progress(done, total)
                for row in wanted:
                    check()
                    try:
                        restore(known['base'], known['own'], row, made / row['file'])
                    except (ValueError, KeyError, TypeError, FileNotFoundError) as error:
                        raise Stopped('incomplete', file=row['file']) from error
                    done += row['bytes']
                    progress(done, total)
                check()
            except BaseException:
                shutil.rmtree(io_path(made), ignore_errors=True)
                if begun and any(io_path(folder / row['file']).is_file() for row in asked):
                    with suppress(OSError):         # an earlier call put some into place: `collect` sees that nobody fetched them
                        io_path(made).mkdir()
                raise
            # From here on it only goes forward: each whole file was proven while it was written, or read just now.
            for row in rows:
                progress(total, total)          # still at it: a slow disk takes its time here
                try:
                    replace(io_path(made / row['file']), io_path(folder / row['file']))
                except PermissionError as error:
                    raise Stopped('in_use', file=row['file']) from error
                on_disk(folder / row['file'])
            try:
                remove(io_path(folder / model_folder.SHARED))
            except PermissionError as error:
                raise Stopped('in_use', file=model_folder.SHARED) from error
            shutil.rmtree(io_path(made), ignore_errors=True)
            return len(rows)
    except BlockingIOError as error:
        raise Stopped('busy') from error


def main(argv=None):
    parser = argparse.ArgumentParser(description='One copy of the weights two models have in common.')
    parser.add_argument('--root', required=True, type=Path, help='the engine folder that holds machine.json')
    work = parser.add_subparsers(dest='work', required=True)
    work.add_parser('give-back')
    more = work.add_parser('collect')
    more.add_argument('model')
    more.add_argument('package')
    args = parser.parse_args(argv)
    if args.work == 'collect':
        from .precompile import lower_priority
        lower_priority()
    ended = threading.Event()

    def told_to_stop():
        if ended.is_set():
            raise Stopped('cancelled')

    def let_go():
        """The page service has its engine let go of the models, and says so."""
        print(json.dumps(dict(ready=True)), flush=True)
        if sys.stdin.readline().strip() != 'go':
            raise Stopped('busy')
    if args.work == 'give-back':
        # The caller closes this process's input to stop it, and has no other use for it.
        stream = sys.stdin
        if os.name == 'nt':
            from .win32 import private_stdin        # else PyTorch, loaded meanwhile, waits for this very read, for ever
            try:
                stream = private_stdin()
            except OSError:
                stream = None       # it goes on to its end, and cannot be stopped before
        if stream is not None:
            threading.Thread(target=lambda: (stream.read(), ended.set()), daemon=True).start()

    def progress(done, total):
        print(json.dumps(dict(done=done, total=total)), flush=True)
    try:
        found = (dict(made=give_back(_own_folder(args.root), progress=progress, check=told_to_stop, wait_seconds=WAIT)) if args.work == 'give-back'
                 else dict(freed=collect(args.root, args.model, args.package, progress=progress, let_go=let_go)))
    except Stopped as error:
        if error.details.get('path'):
            from .monitoring import save
            with suppress(OSError):
                save(args.root / KEPT, dict(reason=error.reason, at=time.time(), path=error.details['path'], was=_as_it_is(error.details['path'])))
        print(json.dumps(dict(stopped=error.reason, **error.details)), flush=True)
        raise SystemExit(1) from error
    print(json.dumps(found), flush=True)


if __name__ == '__main__':
    main()
