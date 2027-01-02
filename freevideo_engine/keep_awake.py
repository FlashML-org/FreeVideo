"""The computer does not sleep by itself while FreeVideo has work: one keeper in every process that has some.

The page service's keeper holds through the whole queue (register() below puts the queue, videos in parts and the engine's
installation on it), so nothing between two videos lets the computer sleep. Work the page service does itself (an export,
a download of a pack) and work in a process of its own (a video, the model downloader, setup) says so with work():

    with keep_awake.work('export'): ...

The hold is the system's own (sleep_guard.hold): the screen still turns off, and a closed lid or a chosen sleep still
puts the computer to sleep. It holds on battery too. The person can turn it off (awake-settings.json, one for the
computer); every keeper reads that again within seconds, so it applies to work under way. A hold that cannot be had
never stops the work.
"""
from contextlib import contextmanager
from functools import wraps
import itertools
import json
import logging
from pathlib import Path
import threading
import time

from . import sleep_guard
from .long_paths import io_path

FILE = 'awake-settings.json'
POLL_SECONDS = 5.
LINGER_SECONDS = 20.   # the page service holds on this long after its last work: the queue's next is on its way
RETRY_SECONDS = 300.
SETTLE_SECONDS = 2.    # work() waits at most this long to know whether the computer is held
_LOG = logging.getLogger(__name__)


def _root():
    from .paths import data_root
    return data_root()


def enabled(root=None):
    """Whether the person wants it; what cannot be read is the default, yes."""
    try:
        value = json.loads((io_path(root or _root()) / FILE).read_text(encoding='utf-8'))
    except (OSError, ValueError, ImportError):
        return True
    return not isinstance(value, dict) or value.get('enabled') is not False


def choose(root, value):
    """Save the person's choice and apply it here now."""
    if not isinstance(value, bool):
        raise ValueError('Choose whether the computer is kept awake')
    from .monitoring import save
    save(Path(root) / FILE, dict(enabled=value), durable=True)
    KEEPER.look_again()
    return dict(enabled=value)


class Keeper:
    def __init__(self, take=None, wanted=enabled, *, clock=time.monotonic, poll=POLL_SECONDS):
        self.take = take or sleep_guard.hold
        self.wanted, self.clock, self.poll = wanted, clock, poll
        self.changed = threading.Condition()
        self._names, self._work, self._probes = itertools.count(1), {}, {}
        self._asked = self._seen = 0
        self.root = None
        self._thread = None
        self._hold = None
        self._error = None
        self._retry_at = self._last_work = None

    # What there is to do ------------------------------------------------------------------------------------
    @contextmanager
    def work(self, name, *, root=None, settle=True):
        """Say that `name` is being worked on; yields whether the computer is held. root: the installation whose
        setting counts, where this process works on another than its own. settle=False: the work does not wait to know."""
        with self.changed:
            self.root = root or self.root
            token = next(self._names)
            self._work[token] = name
        self.look_again(wait=settle)
        try:
            yield self.held
        finally:
            with self.changed:
                self._work.pop(token, None)
            self.look_again(wait=settle and not self._probes)

    def probe(self, name, function):
        """Also ask function() -> bool every few seconds; the latest of a name counts."""
        with self.changed:
            self._probes[name] = function
        self.look_again()

    def reasons(self):
        with self.changed:
            found, probes = set(self._work.values()), dict(self._probes)
        for name, function in probes.items():
            try:
                if function():
                    found.add(name)
            except Exception:  # noqa: BLE001 - what cannot be asked has no work
                _LOG.debug('keep awake: %s not read', name, exc_info=True)
        return sorted(found)

    # What is held -------------------------------------------------------------------------------------------
    @property
    def held(self):
        return self._hold is not None

    def status(self):
        hold = self._hold
        return dict(held=hold is not None, method=getattr(hold, 'method', None), error=self._error)

    def look_again(self, *, wait=False):
        with self.changed:
            self._asked += 1
            asked = self._asked
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name='freevideo-keep-awake', daemon=True)
                self._thread.start()
            self.changed.notify_all()
            if wait:
                self.changed.wait_for(lambda: self._seen >= asked, SETTLE_SECONDS)

    def _run(self):
        # One thread takes, watches and gives back the hold (windows_power: an older call belongs to its thread).
        while True:
            with self.changed:
                asked = self._asked
            try:
                self._step()
            except Exception:  # noqa: BLE001 - never more than a computer that may sleep
                _LOG.warning('[FreeVideo] Keeping the computer awake failed', exc_info=True)
            with self.changed:
                self._seen = asked
                self.changed.notify_all()
                if not self._work and not self._probes and self._hold is None and self._asked == asked:
                    self._thread = None
                    return
                self.changed.wait_for(lambda: self._asked != asked, self.poll)

    def _step(self):
        now = self.clock()
        wanted, working = self.wanted(self.root), bool(self.reasons())
        if working:
            self._last_work = now
        linger = LINGER_SECONDS if self._probes else 0.
        keep = wanted and (working or self.held and self._last_work is not None and now - self._last_work < linger)
        if self._hold is not None and (not keep or not self._hold.alive()):
            hold, self._hold = self._hold, None
            hold.release()
        if not keep or self._hold is not None:
            return
        if self._retry_at is not None and now < self._retry_at:
            return
        try:
            self._hold = self.take()
            error = None if self._hold is not None else 'This system offers no way to stay awake'
        except Exception as failure:  # noqa: BLE001
            error = '%s: %s' % (type(failure).__name__, failure)
        self._retry_at = None if self._hold is not None else now + RETRY_SECONDS
        refused = getattr(self._hold, 'refused', None)
        if refused is not None:
            error = 'Windows refused the power request (error %s); the older call is used' % refused
        if error and error != self._error:
            _LOG.warning('[FreeVideo] Keep awake: %s', error)
        self._error = error


KEEPER = Keeper()
work = KEEPER.work


def awake_for(name, function):
    """function, saying while it runs that `name` is being worked on: for the thread that does a piece of work."""
    @wraps(function)
    def run(*args, **options):
        with work(name, settle=False):   # a thread of its own starts at once
            return function(*args, **options)
    return run


def record():
    """For a run's own record: whether the computer was held awake, how, and whether it ran on battery."""
    try:
        power = sleep_guard.power()
        return dict(KEEPER.status(), enabled=enabled(), battery=power['battery'], battery_percent=power['percent'])
    except Exception:  # noqa: BLE001 - never stops a run
        return dict(KEEPER.status())


def reading(root=None):
    """What the page shows: the setting, and the three facts it decides its hints from. None: not known."""
    return dict(supported=sleep_guard.supported(), enabled=enabled(root), held=KEEPER.held, **sleep_guard.power())


def watch(server, root):
    """Put what the page service waits for on its keeper."""
    from .tasks.activity import ACTIVITY

    def parts():
        from .comfy_chain import RUNNER
        return RUNNER is not None and RUNNER.working()

    def engine_install():
        from . import engine_install
        return engine_install.read(root)['state'] == 'installing'
    KEEPER.root = root

    def queue():
        jobs = getattr(server, '_freevideo_agent', None)
        return jobs is not None and jobs.moving()

    def loops():
        later = getattr(server, '_freevideo_later', None)
        return later is not None and later.loops.going()[1]
    # The register knows what is on the GPU now, whoever put it there; the queue also what is about to be.
    KEEPER.probe('gpu', lambda: ACTIVITY.busy(yielding=True))
    KEEPER.probe('queue', queue)
    KEEPER.probe('parts', parts)
    KEEPER.probe('loops', loops)
    KEEPER.probe('engine-install', engine_install)


def register():
    import asyncio
    from aiohttp import web
    from . import host
    from .comfy_bridge import installation_root
    server = host.server()
    if server is None or getattr(server, '_freevideo_keep_awake', False):
        return
    server._freevideo_keep_awake = True
    root = installation_root()
    watch(server, root)

    @server.routes.get('/freevideo/awake')
    async def awake(request):
        return web.json_response(await asyncio.to_thread(reading, root), headers={'Cache-Control': 'no-store'})
