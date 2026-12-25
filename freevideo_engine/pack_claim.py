"""Files a pack download left in a folder its feature does not read, moved to the folder it reads.

0.7.0's model table (model_providers) sent three packs to folders their features never look in: the speech-recognition
files to <model_root>/subtitles/subtitles, the dubbing voice to <model_root>/dubbing and the Replace person LoRA to
<model_root>/loras, where the pages and the engine read <models>/subtitles, <installation>/dubbing and the files folder's
models/loras. What arrived there is moved once, here, instead of being downloaded again.

A file the reading folder already has stays as it is there; the moved one's verification record goes with it when only
its change time differs (a rename on the same disk), so it counts as verified at once. A file that has to go to another
disk (a model folder on a second drive) is copied in the background, under a temporary name until it is whole, so a check
never waits for gigabytes and a stopped copy never leaves a short file under the real name; an install waits for it
(wait=True, until it is cancelled) instead of downloading the file again, and the pack's own check hashes it once before it is used.
"""
import json
import logging
import os
from pathlib import Path
import shutil
import threading

from .monitoring import save

# What a rename on the same disk keeps of a file's identity (storage.fingerprint); the change times move.
KEPT = ('bytes', 'mtime_ns', 'inode', 'device')
CHANGED = ('ctime_ns', 'change_time_ns')
_copies = {}
_copies_lock = threading.Lock()


def _same(a, b):
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return False


def _read(path):
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _alive(pid):
    try:
        import psutil
        return psutil.pid_exists(pid)
    except ImportError:
        pass
    except Exception:  # noqa: BLE001 - not knowable here: keep the file
        return True
    if os.name != 'posix':
        return True  # os.kill(pid, 0) ends the process on Windows; keep the file instead
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _sweep(target):
    """Remove the temporary copies a stopped process left (*.claiming-<pid> whose process is gone)."""
    try:
        found = list(Path(target).rglob('*.claiming-*'))
    except OSError:
        return
    for path in found:
        pid = path.name.rsplit('.claiming-', 1)[-1]
        if pid.isdigit() and int(pid) != os.getpid() and not _alive(int(pid)):
            try:
                path.unlink()
            except OSError:
                pass


def _copied(source, destination):
    """Whether `destination` is the copy of `source` a stopped process finished (same size and time; copy2 keeps it)."""
    try:
        a, b = source.stat(), destination.stat()
        return a.st_size == b.st_size and a.st_mtime_ns == b.st_mtime_ns
    except OSError:
        return False


def claim(target, legacy, *, ledger='download-verified.json', names=None, exclude=(), wait=False, check=None):
    """Move what `legacy` holds into `target`; returns the relative names moved by rename. `names` limits it to those
    files, `exclude` leaves out first-level names; files for another disk are copied in the background (`wait` joins it).
    `check` is called while it waits and raises to give up waiting: the copy goes on by itself under its temporary name.

    Nothing happens when `legacy` is not a folder or is `target` itself, so a caller may ask on every check."""
    target, legacy = Path(target), Path(legacy)
    if not legacy.is_dir() or _same(target, legacy):
        return []
    from .storage import fingerprint
    _sweep(target)
    wanted = None if names is None else {str(Path(name)) for name in names}
    # Each ledger names its files by full path; a moved file's record goes to the ledger at the same place in `target`.
    records = {}
    for found in legacy.rglob(ledger):
        for key, value in _read(found).items():
            records[key] = (target / found.parent.relative_to(legacy) / ledger, value)
    moved, stamped, later = [], {}, []
    for source in sorted(path for path in legacy.rglob('*') if path.is_file() and path.name != ledger):
        name = source.relative_to(legacy)
        if wanted is not None and str(name) not in wanted or name.parts[0] in exclude:
            continue
        destination = target / name
        if destination.exists():
            if _copied(source, destination):
                # A copy to another disk finished but its process stopped before removing the original.
                try:
                    source.unlink()
                except OSError:
                    pass
            continue
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, destination)
        except OSError:
            later.append((source, destination))
            continue
        moved.append(str(name))
        where, prior = records.get(str(source), (None, None))
        if not isinstance(prior, dict):
            continue
        try:
            now = fingerprint(destination)
        except OSError:
            continue
        if all(prior.get(key) == now.get(key) for key in KEPT):
            stamp = dict(prior, **{key: now[key] for key in CHANGED if key in now})
            stamped.setdefault(where, {})[str(destination)] = stamp
    for where, rows in stamped.items():
        where.parent.mkdir(parents=True, exist_ok=True)
        save(where, dict(_read(where), **rows))
    if moved:
        logging.getLogger(__name__).info('[FreeVideo] moved %d downloaded file(s) from %s to %s', len(moved), legacy, target)
    if not later:
        _tidy(legacy, ledger)
        return moved
    key = (str(target), str(legacy))
    with _copies_lock:
        thread = _copies.get(key)
        if thread is None or not thread.is_alive():
            thread = _copies[key] = threading.Thread(target=_copy, args=(later, legacy, ledger),
                                                     name='freevideo-claim-copy', daemon=True)
            thread.start()
    while wait and thread.is_alive():
        if check is not None:
            check()
        thread.join(.25)
    return moved


def _copy(pairs, legacy, ledger):
    for source, destination in pairs:
        if destination.exists() or not source.is_file():
            continue
        temporary = destination.with_name('%s.claiming-%d' % (destination.name, os.getpid()))
        try:
            shutil.copy2(source, temporary)
            os.replace(temporary, destination)
            source.unlink()
        except OSError as error:
            logging.getLogger(__name__).warning('[FreeVideo] %s could not be copied to %s (%s)', source, destination,
                                                type(error).__name__)
            try:
                temporary.unlink()
            except OSError:
                pass
    _tidy(legacy, ledger)


def _tidy(legacy, ledger):
    """Empty folders left behind go; anything still there (a file the reading folder already had) stays."""
    for folder in sorted((path for path in legacy.rglob('*') if path.is_dir()), key=lambda p: len(p.parts), reverse=True):
        for leftover in (folder / ledger,):
            if leftover.is_file() and not any(p for p in folder.iterdir() if p != leftover):
                leftover.unlink(missing_ok=True)
        try:
            folder.rmdir()
        except OSError:
            pass
    leftover = legacy / ledger
    if leftover.is_file() and not any(p for p in legacy.iterdir() if p != leftover):
        leftover.unlink(missing_ok=True)
    try:
        legacy.rmdir()
    except OSError:
        pass


def engine_models():
    """The model folder the 0.7.0 model table wrote under (comfy_bridge.engine_model_root), or None."""
    try:
        from .comfy_bridge import engine_model_root
        return Path(engine_model_root())
    except Exception:  # noqa: BLE001 - no installation here (tests, the CLI): nothing to move
        return None
