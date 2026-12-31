"""A setup in an installation that makes videos: the video model being downloaded, a repair, components renewed.

Its record says "not ready" from the setup's first change until one has ended well, and until then every request was refused. A video asked
for meanwhile is taken instead, by the record from before (`standing`), stays in the queue, which says why (`asked`), and starts by
itself. That goes for a setup that failed too, where nothing can be made until it is gone on with: one thing to do, not an error for each video.
"""
import json
import logging
import os
import threading
import time
from pathlib import Path

from .long_paths import io_path
from .locking import runtime_lock

LABEL = 'Waiting for the installation to finish'
HELD = dict(installing='setup', unfinished='setup_unfinished')
SETUPS = 100                    # one after another that did not end well: how far back the last ready record is looked for
LOOK_SECONDS = 1.
RECORD_BYTES = 16 * 2 ** 20
TURN = 'setup-turn.lock'       # held while a setup whose files are all here waits for the video in hand, in whichever program it runs
MAKING = 'video-making.lock'    # held by the page's process while a video is made: what only gets files ready elsewhere leaves it the disk
_kept = [None, None]             # when `asked` looked, and what it found
_waits = [0]                    # how many videos that had begun wait in this process
_page = [lambda: None]           # the folder that a setup begun from the page works on now


def page_setup(folder):
    """Told once by the page's own setup: a call that names the folder it works on, None while it does nothing."""
    _page[0] = folder


def _read(path):
    try:
        with io_path(path).open('rb') as stream:
            data = stream.read(RECORD_BYTES + 1)
        value = json.loads(data) if len(data) <= RECORD_BYTES else None
    except (OSError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def turn(root):
    """The lease of a setup that is next: no other video begins, so one long queue does not keep it waiting."""
    return runtime_lock(Path(root) / TURN, inherit=False)


def video_made(root):
    """Whether a page service makes a video in this installation now, in whichever process it is asked. A service that ended says nothing."""
    return _runs(root, MAKING)


def tell(root, making):
    """`video_made` for the other processes, kept up from now on: `root()` names the installation, `making()` whether a video is made."""
    def follow():
        lease = None
        while True:
            try:
                if not making():
                    if lease is not None:
                        lease, ended = None, lease
                        ended.__exit__(None, None, None)
                elif lease is None:
                    folder = Path(root())
                    if io_path(folder / 'machine.json').is_file():      # without an installation the folder named is the program's own
                        begun = runtime_lock(folder / MAKING, inherit=False)
                        begun.__enter__()
                        lease = begun
            except Exception:       # noqa: BLE001 - no installation yet, a folder that cannot be written, one that asks at this moment: the next look
                logging.debug('[FreeVideo] Whether a video is made could not be told', exc_info=True)
            time.sleep(LOOK_SECONDS)
    threading.Thread(target=follow, name='freevideo-video-made', daemon=True).start()


def _runs(root, name='setup.lock'):
    """Whether a setup holds the installation. The file is only asked, never made."""
    lock = io_path(Path(root) / name)
    if not lock.is_file():
        return False
    try:
        with runtime_lock(lock, inherit=False):
            return False
    except BlockingIOError:
        return True
    except OSError:
        return False


def standing(root, machine=None):
    """The last ready record of an installation whose setup has begun and not ended well, None where that is not so."""
    machine = _read(Path(root) / 'machine.json') if machine is None else machine
    if not isinstance(machine, dict) or machine.get('ready'):
        return None
    seen = set()
    while len(seen) < SETUPS:
        run = machine.get('setup_run')
        if not isinstance(run, str) or run in seen:
            return None
        seen.add(run)
        run = Path(run)
        try:                            # only a folder of this installation's own setups is read
            if run.parent.name != 'setup-runs' or not os.path.samefile(io_path(run.parent.parent), io_path(root)):
                return None
        except (OSError, ValueError):
            return None
        machine = _read(run / 'machine.before.json')
        if machine is None or machine.get('ready') is True:
            return machine
    return None


def state(root):
    """Why a video has to wait: 'installing' (a setup has begun to change the installation, or the page's own one is about to),
    'unfinished' (one ended before its end and has to be gone on with), or None."""
    try:
        folder = _page[0]()
        if folder is not None and os.path.samefile(io_path(folder), io_path(root)):
            return 'installing'
    except (OSError, TypeError, ValueError):
        pass
    return None if standing(root) is None else 'installing' if _runs(root) else 'unfinished'


def _look(clock=time.monotonic):
    """What `state` says, or 'next' for a setup whose turn is next (`turn`): that one holds back only what has not begun, for one that
    has is what it waits for. Read once a second at most: the queue asks at every turn."""
    from .comfy_bridge import installation_root
    when, found = tuple(_kept)          # at once: another thread may look meanwhile
    if when is None or not 0 <= clock() - when < LOOK_SECONDS:
        when = clock()
        try:
            root = installation_root()
            found = state(root) or ('next' if _runs(root, TURN) else None)
        except (OSError, TypeError, ValueError):
            found = None
        _kept[:] = when, found
    return found


def asked(clock=time.monotonic):
    """The same for the queue and its pages, in the form of the wait for a model's download (agent/comfy.video_model_wait), or None."""
    found = _look(clock)
    return dict(model_id='', kind='setup', state='installing' if found == 'next' else found, done=0, total=0, speed=0, eta_s=None) if found else None


def begins():
    """The page's own setup is about to start: no video begins from here on."""
    _kept[:] = time.monotonic(), 'installing'


def only_next():
    """Of what `asked` says: whether the installation still makes videos, and the setup waits for the ones in hand. The queue is
    then held as a paused one is: the parts of a video that has begun go on."""
    return _look() == 'next'


def waiting():
    """Whether what runs here only waits for a setup: it is no reason to refuse going on with that setup."""
    return _waits[0] > 0


def held():
    """Why a video in parts may not begin, for its record's `waiting_for`: HELD's name of the state, or None."""
    found = asked()
    return HELD[found['state']] if found else None


def wait(root, *, cancelled, publish, sleep=time.sleep):
    """Return when a video can be made again, or when this one is cancelled; whether it was waited for. The queue holds back what has not
    begun: this is for the next part of a video, and one that began in the same moment."""
    said = False
    try:
        while state(root) is not None and not cancelled():
            if not said:
                said = True
                _waits[0] += 1
                publish({'label': LABEL, 'phase': 'loading', 'timing_phase': 'load', 'new_request': True})
            sleep(LOOK_SECONDS)
    finally:
        _waits[0] -= said
    return said
