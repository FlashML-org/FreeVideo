"""Delete what uninstall.py lists, and go on after the computer went off in the middle.

Before anything goes, two records are written in the engine folder: which installation this is and what was chosen (RECORD), and
the paths that were listed (LIST). A file is deleted only when both say so: it was listed then, and is still found to be ours now.
A file that came since stays, and so does a work or a setting that is not the one that was listed: another put in its place, or one
that was used again after a stop. No name by itself is a reason to delete.

The program goes first, then the settings, then the works, so that who stops and thinks better of it has most of their own left. A
later call can only delete less than the one before it. An installation made again in the same place is another one.

The records by which the installation is known go last, with the two above, so that what stopped can always be taken up again. A
file in use is passed over and counted, and the rest goes on. A folder goes only when it is empty."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat

from . import installed_files, uninstall, uninstall_outside
from .long_paths import io_path, plain, resolved
from .monitoring import save

RECORD, LIST = 'uninstall.json', 'uninstall-list.json'
KNOWN_BY = 'machine.json', 'launcher/kept', 'launcher/installation.json', LIST, RECORD         # deleted last, in this order
# Held until the end: whoever installs, generates or downloads holds one of them.
LOCKS = ('setup.lock', 'setup-turn.lock', 'video-making.lock', 'engine.lock', 'launcher/host-setup.lock', 'model-downloader.lock', 'beside-download.lock', 'fast-pack-download.lock',
         'swap-lora-download.lock', 'video-part-download.lock', 'video-model-places.lock', 'prompt-vlm-install.lock')
PICTURES = 'models/image_gen/pack.lock'         # the same for the models of pictures, in the files folder
# What says that other files are ours: an offline package's inventory and receipt, the record of downloaded image models. After the
# files they name, or those could not be told again after the computer went off.
SAYS_WHOSE = 'offline-package.json', 'runtime.json', 'import-verified.json', 'owned-files.json'


ORDER = uninstall.PROGRAM, uninstall.SETTINGS, uninstall.WORKS, uninstall.BOTH


class Busy(RuntimeError):
    """A video, a setup or a download of this installation is running, or its page is open: whoever asks has closed it before. Only the
    model downloader, which goes on when every window is closed, is asked to stop here."""


class Unfinished(RuntimeError):
    """An uninstall was begun here and did not end. Nothing is installed, opened or downloaded before the person has said whether it
    goes on (run) or FreeVideo is wanted after all (keep): half of it is gone, and what is written now would be deleted with the rest."""


def ask_first(engine):
    """For whoever is about to use or change the installation."""
    if unfinished(engine):
        raise Unfinished('Uninstalling did not finish')


@contextmanager
def _alone(engine, files):
    """Nothing is installed in or generated from this folder until this has ended."""
    from .locking import runtime_lock
    from .model_downloader import stop_and_wait
    from .one_service import owner
    held = []
    try:
        if owner(files) is not None:
            raise Busy('page')
        if not stop_and_wait(engine):
            raise Busy('model-downloader.lock')
        for path in _locks(engine, files):
            lock = runtime_lock(path, inherit=False)
            try:
                lock.__enter__()
            except BlockingIOError as error:
                raise Busy(path.name) from error
            held.append(lock)
        yield
    finally:
        for lock in reversed(held):
            lock.__exit__(None, None, None)


def _locks(engine, files):
    pictures = io_path(files / PICTURES)
    return [*(io_path(engine / name) for name in LOCKS), *([pictures] if pictures.is_file() and not any(map(uninstall._link, (pictures.parent.parent, pictures.parent))) else [])]


def unfinished(engine):
    """What was begun here and did not end: {engine, files, kinds, known}, or None. One that names another folder is not of this one, nor
    one from before the installation's record was written again, as setup does when it begins."""
    try:
        known = _stamp(io_path(Path(engine) / 'machine.json'))
        said = json.loads(io_path(Path(engine) / RECORD).read_text(encoding='utf-8'))
        if resolved(said['engine']) == resolved(engine) and set(said['kinds']) <= set(uninstall.KINDS) and uninstall.PROGRAM in said['kinds']:
            return said if known in (None, said['known'], said.get('next', said['known'])) else None
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _stamp(path):
    """By which a file is known to be the same one, or None where there is none."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    # What was changed in a database last may stand beside it only, in its journal.
    beside = _stamp(path.with_name(path.name + '-wal')) if path.suffix == '.db' else None
    return [info.st_size, info.st_mtime_ns, *(beside or ())]


def _named(path):
    """A path as text that can be written: a name from another system need not be a proper one."""
    return plain(path).encode('utf-8', 'backslashreplace').decode('utf-8')


def _with_both(kinds):
    return [*kinds, uninstall.BOTH] if {uninstall.SETTINGS, uninstall.WORKS} <= set(kinds) else list(kinds)


def _chosen(engine, files, kinds):
    """{path as text: (kind, path)} of what goes now, in the order it goes. What the records and locks are is left for the end."""
    shared, borrower = uninstall.shared_files(engine, files), uninstall.reader(engine)
    last = {*(io_path(engine / name) for name in KNOWN_BY), *_locks(engine, files)}
    # Where the works are another installation's too they stay, and so does all that says how they are used.
    found, going = {}, [kind for kind in kinds if kind != uninstall.WORKS] if shared else _with_both(kinds)
    for kind, path in uninstall.listed(engine, files, shared=shared, borrower=borrower):
        if kind in going and path not in last and last.isdisjoint(path.parents):
            found[_named(path)] = kind, path
    return dict(sorted(found.items(), key=lambda one: (ORDER.index(one[1][0]), one[1][1].name in SAYS_WHOSE)))


def run(engine, kinds=None, *, said=lambda done, total: None, stopped=lambda: False):
    """Delete the program and what else is chosen of KINDS. Returns {state: 'done' | 'left' | 'stopped', bytes, left, where, kept}:
    `left` counts the files that could not be deleted now, and the folders that may not be read; `where` names twenty of them. `kept`
    counts the person's own that changed since they were listed, which stay for good. `said` gets (0, None) while it is still counted.
    At the end go the icons, the menu entry and the command that start it; `icons` names those that could not.
    What an earlier call began goes on, with the kinds chosen then (`kinds` None) or those of them that are chosen still."""
    engine = resolved(engine)
    before = unfinished(engine)
    if before is None:
        engine, files, _ = uninstall.installation(engine)
        kinds = [kind for kind in uninstall.KINDS if kind in (kinds or ()) or kind == uninstall.PROGRAM]
    else:
        files = Path(before['files'])
        kinds = [kind for kind in before['kinds'] if kinds is None or kind in kinds or kind == uninstall.PROGRAM]
        if kinds != before['kinds']:            # first of all: also when something is still open, what was given up is
            save(engine / RECORD, dict(before, kinds=kinds), durable=True)
            before['kinds'] = kinds
    said(0, None)
    written = before['icons'] if before and isinstance(before.get('icons'), list) else uninstall_outside.links(engine)
    with uninstall_outside.service_stopped(engine) as service_ends, _alone(engine, files):
        listed = _list(engine) if before else None
        if before and listed is None and not os.path.lexists(io_path(engine / 'machine.json')):
            listed = {}         # that one goes when all that was listed has gone, and the list soon after it
        if before and listed is None:
            kinds = [uninstall.PROGRAM]         # which works and settings were meant cannot be told any more
        now, kept = _chosen(engine, files, kinds), 0
        if listed is None:
            listed = {name: None if kind == uninstall.PROGRAM else _stamp(path) for name, (kind, path) in now.items()}
            save(engine / LIST, listed, durable=True)
        else:
            # A folder of the program stands on the list by itself where it could not be read then: what is in it was meant.
            now = {name: one for name, one in now.items() if name in listed or one[0] == uninstall.PROGRAM and not listed.keys().isdisjoint(map(_named, one[1].parents))}
            other = [name for name, (kind, path) in now.items() if kind != uninstall.PROGRAM and _stamp(path) not in (None, listed[name])]
            kept = len(other)
            for name in other:
                for one in (name, name + '-wal', name + '-shm'):
                    now.pop(one, None)
        if before is None or kinds != before['kinds']:
            save(engine / RECORD, dict(engine=plain(engine), files=plain(files), kinds=kinds, known=_stamp(io_path(engine / 'machine.json')), icons=written), durable=True)
        service_ends()
        result = dict(_delete(engine, files, kinds, {name: path for name, (_, path) in now.items()}, said, stopped), kept=kept)
        if result['state'] == 'done':
            result['icons'] = uninstall_outside.remove(engine, settings=uninstall.SETTINGS in kinds, written=written)
        if result['state'] == 'done' and not _forget(engine):
            result = dict(result, state='left', left=1, where=[plain(engine)])
    if result['state'] == 'done':
        # With the locks let go, as Windows deletes no file that is open. A setup that began just now has a file here already.
        for name in LOCKS:
            _gone(io_path(engine / name))
        _empty(io_path(engine / 'launcher'))
        pictures = io_path(files / PICTURES)
        if pictures.is_file() and uninstall._names(pictures.parent) == [pictures]:
            _gone(pictures)
            _empty(pictures.parent)
            if files.name == installed_files.FOLDER:
                _empty(pictures.parent.parent)
        for folder in (engine, files):
            if folder.name in (installed_files.FOLDER, installed_files.ENGINE):
                _empty(io_path(folder))
    return result


def keep(engine):
    """FreeVideo is wanted after all. What is still there stays, the models, settings and works above all. Only where a part of it that
    is used as a whole, such as an environment, has lost a file does the rest of that part go: a half one could pass for a whole one.
    Then the record goes, and setup makes what is missing. The result is as that of run."""
    engine = resolved(engine)
    before = unfinished(engine)
    if before is None:
        return dict(state='done', bytes=0, left=0, where=[], kept=0)
    files = Path(before['files'])
    with _alone(engine, files):
        here, listed = _named(engine), _list(engine)
        now = {name: path for name, (_, path) in _chosen(engine, files, [uninstall.PROGRAM]).items()}
        halves = {_part(name, here) for name in (now if listed is None else {name for name, stamp in listed.items() if stamp is None} - now.keys())} - {None}
        now = {name: path for name, path in now.items() if _part(name, here) in halves}
        if halves and os.path.lexists(io_path(engine / 'machine.json')):
            machine = json.loads(io_path(engine / 'machine.json').read_text(encoding='utf-8'))
            # The record names the file that is about to take its place, before it does: between the two the uninstall is still unfinished.
            new = engine / 'machine.json.keeping1.tmp'
            save(new, dict(machine, ready=False), durable=True)
            save(engine / RECORD, dict(before, known=_stamp(io_path(engine / 'machine.json')), next=_stamp(io_path(new))), durable=True)
            os.replace(io_path(new), io_path(engine / 'machine.json'))
        result = dict(_delete(engine, files, (), now, lambda done, total: None, lambda: False), kept=0)
        for part in halves:
            _sweep(io_path(engine.joinpath(*part)))
            _empty(io_path(engine / part[0]))
        if result['state'] == 'done':
            for name in (RECORD, LIST):         # without the first the second says nothing
                _gone(io_path(engine / name))
    return result


def _part(name, engine):
    """The part of the program that a listed file belongs to and that is used as a whole, or None: a model file is one by itself."""
    if not name.startswith(engine + os.sep):
        return None
    first, *below = Path(name[len(engine) + 1:]).parts
    if first in uninstall.MODELS:
        made = next((at for at, part in enumerate(below[:-1]) if uninstall.MADE.fullmatch(part)), None)
        return None if made is None else (first, *below[:made + 1])
    if first == 'envs' and len(below) > 1:
        return first, below[0]
    return (first,) if below else None


def _forget(engine):
    """Delete the records the installation is known by. RECORD is the last: while it is there, all of this can be done again."""
    for name in KNOWN_BY:
        path = io_path(engine / name)
        if os.path.lexists(path):
            if not all([_gone(file) for file in uninstall._files(path)]):
                return False
            _empty(path)
    _empty(io_path(engine / 'launcher'))
    return True


def _list(engine):
    """{path as text: what it was known by, or None for the program's}; None when it cannot be read, which is not an empty one."""
    try:
        listed = json.loads(io_path(engine / LIST).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return listed if isinstance(listed, dict) else None


def _delete(engine, files, kinds, chosen, said, stopped):
    from .runtime_alias import drop_view
    freed, left, by = 0, [], uninstall.Freed()
    sizes = {}
    for name, path in chosen.items():
        try:
            sizes[name] = by.by(path.lstat())
        except FileNotFoundError:
            sizes[name] = 0         # gone since it was listed
    total = sum(sizes.values())
    drop_view(engine)           # the short path that Windows got to a deep folder
    for count, (name, path) in enumerate(chosen.items()):
        if count % 64 == 0:
            if stopped():
                return dict(state='stopped', bytes=freed, left=len(left), where=left[:20])
            said(freed, total)
        if _gone(path):
            freed += sizes[name]
        else:
            left.append(name)
    for name in (*uninstall.MODELS, *(name for kind in _with_both(kinds) for name in uninstall.ENGINE[kind])):
        _sweep(io_path(engine / name))
    if files.name == installed_files.FOLDER:
        for name in ('models', 'user') + (('output', 'input') if uninstall.WORKS in kinds else ()):
            _sweep(io_path(files / name))
    elif uninstall.WORKS in kinds:          # a ComfyUI: only the folders that we named in it
        for folder in (*uninstall._names(files / 'output'), *uninstall._names(files / 'input')):
            if folder.name in dict(uninstall.OUTPUT) or folder.parent.name == 'input' and folder.name.startswith('freevideo'):
                _sweep(folder)
    from .package_layout import CONTAINERS, layout_name
    packages = {parent for path in chosen.values() for parent in path.parents if layout_name(parent.parent.name) in CONTAINERS}
    for folder in packages:         # and not another one beside it, whose empty folders are an installation's
        _sweep(folder)
        _empty(folder.parent)
    said(freed, total)
    return dict(state='left' if left else 'done', bytes=freed, left=len(left), where=left[:20])


def _sweep(folder):
    """The empty folders in a folder of ours, and itself."""
    if folder.is_dir() and not uninstall._link(folder):
        for below, _, _ in os.walk(folder, topdown=False):
            _empty(Path(below))


def _gone(path):
    """Delete one file or link. One that Windows marks as read-only is ours all the same."""
    for again in (False, True):
        try:
            if again:
                os.chmod(path, stat.S_IWRITE)
            # A link to a folder is itself a folder on Windows. A real one is only here when it may not be read, and goes only if empty.
            folder = getattr(path.lstat(), 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_DIRECTORY
            path.rmdir() if folder or uninstall.is_junction(path) else path.unlink()
            return True
        except FileNotFoundError:
            return True
        except OSError:
            if again or os.name != 'nt' or path.is_symlink():
                return False
    return False


def _empty(folder):
    try:
        if not uninstall._link(folder):
            folder.rmdir()
    except OSError:
        pass            # something else is in it, which stays
