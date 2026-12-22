"""One process at a time runs this computer's generations: the chains of a chains folder, and the job store.

ComfyUI's chain runner and the engine's (tasks/engine_chain.py) keep their receipts in the same <root>/chains, so a
chain started either way is resumed by the other. Two processes must never run the same receipts at once (FreeVideo
running without ComfyUI while someone opens ComfyUI on its own, say). The owner holds an operating-system lock on
<folder>/owner.lock for as long as it runs; the lock goes with the process, so a stopped owner never blocks the next
one. A process that cannot take it makes no chain runner and says why (held_reason); it tries again whenever it is
asked for chains (retry), so closing the other process is enough. The job store (agent/jobs.py) takes its folder's
lock the same way: the process that owns it loads, dispatches and takes rows over; the other answers 503 (elsewhere).
"""
import atexit
import json
import logging
import os
from pathlib import Path
import threading
import time

_lock = threading.Lock()
_retrying = threading.Lock()   # one retry at a time, so what a folder waited for is built once
_held = {}
# Folders another process holds: key -> (folder, reason, what to build once this process owns them).
_refused = {}
# Windows locks a byte range: past the owner text, so the other process can still read who holds it.
_OFFSET = 1 << 20


NEXT = 'Close the other FreeVideo, then retry.'


class Unavailable(RuntimeError):
    """What this process cannot serve because another process runs it (the routes answer 503 with reason and next)."""

    def __init__(self, reason=None):
        super().__init__(reason or 'Continuous videos are unavailable.')
        self.reason, self.next = str(self), NEXT


class Held(RuntimeError):
    """Another process runs this folder's chains."""

    def __init__(self, owner):
        self.owner = owner if isinstance(owner, dict) else {}
        pid = self.owner.get('pid')
        super().__init__('Another FreeVideo process%s is making these continuous videos. Close it, or make the video '
                         'there.' % (' (%s)' % pid if pid else ''))


def _take(stream):
    if os.name == 'nt':
        import msvcrt
        stream.seek(_OFFSET)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def acquire(folder, retry=None):
    """Own <folder>'s chains for the life of this process; raises Held when another process owns them. retry: what to
    build once a later retry() takes the folder (the chain runner this process could not make now). Returns True
    when it took the folder now, False when this process already owned it."""
    folder = Path(folder)
    path = lock_path(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    key = str(path.resolve())
    with _lock:
        if key in _held:
            return False
        stream = open(path, 'a+', encoding='utf-8')
        try:
            _take(stream)
        except OSError:
            try:
                owner = json.loads(path.read_text(encoding='utf-8') or '{}')
            except (OSError, ValueError):
                owner = {}
            stream.close()
            held = Held(owner)
            previous = _refused.get(key)
            _refused[key] = (folder, str(held), retry if retry is not None else (previous[2] if previous else None))
            raise held from None
        _refused.pop(key, None)
        # Who owns it, for the message the other process gives (the lock itself is what counts). created: this very
        # process, not a later one given its number (processes.started_at).
        from .processes import started_at
        stream.seek(0)
        stream.truncate()
        stream.write(json.dumps(dict(pid=os.getpid(), started=time.time(), created=started_at(os.getpid(), shared=True))))
        stream.flush()
        _held[key] = stream
        return True


def blocked(folder):
    """Whether a folder refused before <folder> (in the order they were asked for) is still refused."""
    key = str(lock_path(folder).resolve())
    with _lock:
        for other in _refused:
            if other == key:
                return False
            return True   # the first one still refused comes before it
        return False


def held_reason():
    """Why this process runs no chains because another one does, or None."""
    with _lock:
        return next((reason for _, reason, _ in _refused.values()), None)


def holder():
    """What the first folder another process holds says of it (pid, started), or {}."""
    with _lock:
        folder = next((folder for folder, _, _ in _refused.values()), None)
    if folder is None:
        return {}
    try:
        owner = json.loads(lock_path(folder).read_text(encoding='utf-8') or '{}')
    except (OSError, ValueError):
        return {}
    return owner if isinstance(owner, dict) else {}


def retry():
    """Try again for every folder another process held; build what was waiting for each one taken now. Returns
    whether any was taken. Callers on several threads build each folder's runner once: the second waits for the first."""
    with _retrying:
        return _retry()


def defer(folder, retry=None):
    """Wait for <folder> without trying it now: this process was refused an earlier folder (its chains), and the one
    process that runs the chains runs the job store too. retry() takes it after the earlier ones."""
    key = str(lock_path(folder).resolve())
    with _lock:
        reason = next((value for _, value, _ in _refused.values()), None) or str(Held({}))
        _refused.setdefault(key, (Path(folder), reason, retry))


def _retry():
    with _lock:
        waiting = list(_refused.values())
    taken = False
    for folder, _, build in waiting:
        if blocked(folder):
            continue
        try:
            if not acquire(folder):
                continue   # already this process's
        except Held:
            continue
        taken = True
        if build is not None:
            try:
                build()
            except Exception:
                logging.warning('[FreeVideo] Could not start the chains after taking them over', exc_info=True)
    return taken


def lock_path(folder):
    """Where a folder's lock is: <folder>/owner.lock for a chains folder; beside any other folder
    (<parent>/<name>.owner.lock), so the folder itself is made only when something is saved in it."""
    folder = Path(folder)
    return folder / 'owner.lock' if folder.name == 'chains' else folder.parent / (folder.name + '.owner.lock')


@atexit.register
def _close_all():
    """At exit: close every lock file this process still holds (the operating system drops the locks anyway)."""
    with _lock:
        streams = list(_held.values())
        _held.clear()
    for stream in streams:
        try:
            stream.close()
        except OSError:
            pass


def release(folder):
    """Give the folder's chains back (tests, and a host that stops running chains)."""
    key = str(lock_path(folder).resolve())
    with _lock:
        stream = _held.pop(key, None)
    if stream is not None:
        try:
            stream.close()   # closing the file drops the lock
        except OSError:
            logging.debug('[FreeVideo] Could not close the chains lock', exc_info=True)
