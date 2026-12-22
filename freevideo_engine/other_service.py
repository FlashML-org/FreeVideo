"""The other FreeVideo that holds this computer's tasks (chain_lock): which process it is, whether it is at work, and
closing it when the user asks (the connection card) or the launcher replaces it.

Only FreeVideo's own page service, run by the same user, is ever closed, and never while it works or cannot say whether
it does. The lock file names the process; the process itself is checked, because a number written there earlier may
belong to another program by now. The service decides last (service_work): it takes no new work, looks once more and
ends by itself; it is ended from here only when it said it would and did not.
"""
from contextlib import contextmanager
import json
import logging
import os
import re
import threading
import time
from urllib.request import ProxyHandler, Request, build_opener

from . import chain_lock

MODULE = 'freevideo_engine.page_service'
# What it runs its models in. All else it started goes on: a file manager it opened, a model download.
WORKER = re.compile(r'freevideo_engine\.(?:\w+\.)*(?:(?:\w+_)?worker|idle_encoder)')
CLOSE_SECONDS = 8
TRIES, AGAIN_SECONDS = (3, 3, 3), 2.   # one that does not answer (a computer just awake, or very busy) is asked again
PATIENT = (3, 5, 15)   # before one is ended without its word: a very busy computer answers late, and then it can say what it does
_closing = threading.Lock()    # two presses close it once


def _option(arguments, name):
    for index, value in enumerate(arguments):
        if value == name and index + 1 < len(arguments):
            return arguments[index + 1]
        if value.startswith(name + '='):
            return value[len(name) + 1:]
    return None


def _same_folder(one, other):
    from .long_paths import resolved
    try:
        return resolved(one) == resolved(other)
    except (OSError, ValueError):
        return False


@contextmanager
def _kept(pid):
    """While this is open Windows gives the number to no other process (one ended keeps it while a handle is open).
    Elsewhere psutil compares the process's creation again right before each signal."""
    if os.name != 'nt' or type(pid) is not int or not 0 < pid <= 0xffffffff:
        yield
        return
    from .win32 import kernel32
    lib = kernel32()
    handle = lib.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    try:
        yield
    finally:
        if handle:
            lib.CloseHandle(handle)


def _home(process):
    """The installation it was started for (every launcher names it in the service's environment), or None."""
    import psutil
    try:
        return process.environ().get('FREEVIDEO_HOME')
    except (psutil.Error, OSError, ValueError):
        return None


def find(owner=None, base=None, home=None):
    """(process, url) of the page service that holds the tasks, or None when it is not known to be one.

    owner: what the lock file says, read while another process held the lock ({pid, started, created}); by default the
    one this process was refused by. base: only a service on this folder. home: only one of this installation (two can
    share a folder of works)."""
    try:
        import psutil
    except ImportError:
        return None   # a page run in a Python without it: closed by hand
    from .env_clean import _same_user
    from .processes import started_at
    owner = chain_lock.holder() if owner is None else owner
    pid, taken, created = owner.get('pid'), owner.get('started'), owner.get('created')
    if type(pid) is not int or pid <= 0 or not isinstance(taken, (int, float)):
        return None
    try:
        process = psutil.Process(pid)
        # The very process that took the lock; one of an earlier version, which wrote no creation time, was there before it did.
        if (started_at(pid, shared=True) != created if created is not None else process.create_time() >= taken) or not _same_user(process):
            return None
        arguments = process.cmdline()
    except (psutil.Error, OSError, ValueError):
        return None
    folder = _option(arguments, '--base')
    if MODULE not in arguments or not folder:
        return None   # ComfyUI, say: the user's own program
    if base is not None and not _same_folder(folder, base):
        return None   # another installation's
    if home is not None and not _same_folder(_home(process) or '', home):
        return None
    port = _option(arguments, '--port') or '8190'
    return (process, 'http://127.0.0.1:' + port) if port.isdigit() and 0 < int(port) < 65536 else None


def _ask(url, path, value=None, timeout=3):
    request = Request(url + path, data=None if value is None else json.dumps(value).encode(),
                      headers={} if value is None else {'Content-Type': 'application/json'})
    with build_opener(ProxyHandler({})).open(request, timeout=timeout) as reply:
        answer = json.loads(reply.read(65536))
    if not isinstance(answer, dict):
        raise ValueError('Not an answer of the service')
    return answer


def state(process, url, tries=TRIES):
    """'busy' while it makes something or has tasks waiting, 'idle' when it says that it has none, 'silent' when nothing
    comes back however often it is asked, else 'unknown': it answers in part, or is of a version that cannot say."""
    from .service_work import WORK
    for attempt, seconds in enumerate(tries):
        if attempt:
            time.sleep(AGAIN_SECONDS)
        try:
            answer = _ask(url, WORK, timeout=seconds)
        except OSError as error:
            if getattr(error, 'code', None):
                return 'unknown'   # it answers, and does not know the question
            continue
        except ValueError:
            return 'unknown'
        if answer.get('pid') != process.pid:
            return 'unknown'   # another program answers at this address
        return {True: 'busy', False: 'idle'}.get(answer.get('working'), 'unknown')
    return 'silent'


def look():
    """Why this FreeVideo cannot run tasks now: None when it can (it takes them over when the other one ended), else
    the other one's state."""
    chain_lock.retry()
    if chain_lock.held_reason() is None:
        return None
    found = find()
    now = 'unknown' if found is None else state(*found)
    return 'unknown' if now == 'silent' else now


def _running(process):
    """Whether it still runs; one that ended and only waits for its parent to read its result does not."""
    import psutil
    try:
        return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def _workers(process):
    """The processes it runs its models in, which hold the graphics card (they end with it by themselves, as a rule)."""
    import psutil
    found = []
    try:
        for child in process.children(recursive=True):
            try:
                if any(map(WORKER.fullmatch, child.cmdline())):
                    found.append(child)
            except psutil.Error:
                pass   # gone, or not known to be one
    except psutil.Error:
        pass
    return found


def _wait(done, seconds):
    deadline = time.monotonic() + seconds
    while not done():
        if time.monotonic() >= deadline:
            return False
        time.sleep(.05)
    return True


def _end(processes, seconds=CLOSE_SECONDS):
    """End these processes; whether all are gone."""
    import psutil
    for action in ('terminate', 'kill'):
        left = [process for process in processes if _running(process)]
        for process in left:
            try:
                getattr(process, action)()   # psutil checks that the number is still this very process
            except psutil.Error:
                pass
        if _wait(lambda: not any(map(_running, left)), seconds):
            return True
    return False


def end(process, url):
    """Ask it to close, and see that it and its workers are gone: None then, 'busy' when work came in meanwhile,
    'unknown' when it does not say that it closes (it is left running)."""
    from .service_work import CLOSE, SETTLE_SECONDS
    workers = _workers(process)
    try:
        closing = _ask(url, CLOSE, dict(pid=process.pid), timeout=SETTLE_SECONDS + 5).get('closing')
    except (OSError, ValueError):
        return 'unknown'
    if closing is not True:
        return 'busy' if closing is False else 'unknown'
    _wait(lambda: not _running(process), CLOSE_SECONDS)
    # It said it has nothing to do and takes nothing new: what is left of it still holds the graphics card.
    return None if _end([process, *workers]) else 'unknown'


def close(owner=None, base=None, released=None, home=None, unfinished=None):
    """Close the FreeVideo that holds the tasks: None when it is closed or already gone, 'busy' while it works (it is
    left running), 'unknown' when it is not one this can close.

    The launcher, which waits for no lock itself, says whose lock it is, on which folder, and how to see that the lock
    is free (released). unfinished: asked about one that never answers, whether its stored tasks hold work; only when
    they surely hold none is it ended without its word. Without it such a one is left running."""
    def free():
        chain_lock.retry()
        return chain_lock.held_reason() is None
    released = released or free
    with _closing:
        if released():
            return None
        owner = chain_lock.holder() if owner is None else owner
        with _kept(owner.get('pid')):
            found = find(owner, base, home)
            now = 'unknown' if found is None else state(*found, tries=PATIENT if unfinished else TRIES)
            if now == 'idle':
                now = end(*found)
            elif now == 'silent':
                sure = unfinished is not None and unfinished(found[0]) is False
                now = None if sure and _end([found[0], *_workers(found[0])]) else 'unknown'
        if now is not None:
            if now == 'unknown':
                logging.warning('[FreeVideo] The other FreeVideo (%s) is not closed', owner.get('pid'))
            return now
        # Closed is when its tasks are free, not when its number is gone.
        return None if _wait(released, 3) else 'unknown'
