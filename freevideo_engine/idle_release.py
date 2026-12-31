"""Loaded models give the graphics and host memory back once nothing was made for as long as the person chose.

Off unless chosen: a model that stays loaded makes the next video start at once, and it goes by itself anyway when another
program needs the card (resident_process, server_mode). What is work is asked where the computer is kept awake for it
(keep_awake.KEEPER); a model being loaded ahead counts as well. Released like this, no model comes back by itself (rewarm)
and none is loaded ahead because a page was opened (`let_go`, asked by the two warm-ups): the next work loads it.
"""
import json
import logging
from pathlib import Path
import threading
import time

from .long_paths import io_path

FILE = 'idle-models.json'
MINUTES = (0, 10, 30, 60)       # 0: they stay
POLL_SECONDS = 5.
REASON = 'idle_limit'
_LOG = logging.getLogger(__name__)
_GONE = threading.Event()


def let_go():
    """Whether the models went for this and nothing was made since: a page may keep one ready, not load one."""
    return _GONE.is_set()


def limit(root):
    """The minutes chosen, 0 for none; what cannot be read is the default."""
    try:
        value = json.loads((io_path(root) / FILE).read_text(encoding='utf-8'))
        minutes = value['minutes']
    except (OSError, ValueError, KeyError, TypeError):
        return 0
    return minutes if type(minutes) is int and minutes in MINUTES else 0


def choose(root, minutes):
    if type(minutes) is not int or minutes not in MINUTES:
        raise ValueError('Choose how long idle models stay loaded')
    from .monitoring import save
    save(Path(root) / FILE, dict(minutes=minutes), durable=True)
    return reading(root)


def reading(root):
    return dict(minutes=limit(root), choices=list(MINUTES))


def working():
    from .keep_awake import KEEPER
    from .locking import own_holders
    # On Windows and a Mac the picture worker holds the GPU-work lock for as long as it is there, also between two
    # pictures: the lock says nothing about work, so the picture service is asked.
    pictures = _pictures()
    return bool(KEEPER.reasons() or set(own_holders()) - {'picture'}
                or pictures is not None and (pictures.busy() or pictures.loading_ahead()))


def _pictures():
    from .image_gen.service import get_service
    try:
        return get_service()
    except RuntimeError:
        return None


def held():
    """Whether a model may be loaded: here, or on one of several cards."""
    from .resident_process import OWNER
    from .tasks.engine_executor import pool
    from .video_part import PART
    process, pictures, cards = OWNER.process, _pictures(), pool()
    return (process is not None and process.poll() is None or pictures is not None and pictures.loaded()
            or cards is not None and cards.held_bytes() is not None or PART.alive())


def release():
    """Whether anything was given back. Work that began meanwhile keeps its models: each side looks again itself."""
    from .tasks.engine_executor import release_idle
    pictures = _pictures()
    gone = pictures is not None and pictures.loaded() and bool(pictures.stop_for_generation(only_idle=True, reason=REASON))
    return bool(release_idle(REASON).get('released')) or gone


class Watch:
    def __init__(self, root, *, clock=time.monotonic, working=working, held=held, release=release):
        self.root, self.clock, self.working, self.held, self.release = root, clock, working, held, release
        self.since = clock()

    def look(self):
        """One look; whether the models were let go now. The time counts from the last work or, for a model loaded ahead,
        from when it was there; where the models stayed until now, from the choice."""
        now, minutes = self.clock(), limit(self.root)
        busy = not minutes or self.working()
        if busy or not self.held():
            self.since = now
            if busy:
                _GONE.clear()
            return False
        _GONE.clear()       # one is there again: something was made between two looks
        if now - self.since < minutes * 60:
            return False
        self.since = now
        if not self.release():
            return False
        _GONE.set()
        return True

    def run(self, sleep=time.sleep):
        while True:
            sleep(POLL_SECONDS)
            try:
                if self.look():
                    _LOG.info('[FreeVideo] Nothing was made for %d minutes: the loaded models gave their memory back', limit(self.root))
            except Exception:       # noqa: BLE001 - never more than models that stay
                _LOG.warning('[FreeVideo] Letting idle models go failed', exc_info=True)


def register():
    import asyncio
    from aiohttp import web
    from . import host
    from .comfy_bridge import installation_root
    server = host.server()
    if server is None or getattr(server, '_freevideo_idle_release', False):
        return
    server._freevideo_idle_release = True
    root = installation_root()
    threading.Thread(target=Watch(root).run, name='freevideo-idle-models', daemon=True).start()
    from . import one_base          # needs to know what is work and what is loaded, as this does
    one_base.start(root)

    @server.routes.get('/freevideo/idle-models')
    async def idle_models(request):
        return web.json_response(await asyncio.to_thread(reading, root), headers={'Cache-Control': 'no-store'})
