"""GET /freevideo/models and the actions on it: one table of every model, one queue, one set of actions.

The page service holds no download. It writes the queue (model_store) and makes sure the downloader process runs; a
downloader that is already running is left alone, and one that ended is started again by the next action, or by the
next read of the table while a row still waits (keep_running).
"""
import asyncio
import errno
import logging
import threading
import time
from pathlib import Path

from . import model_downloader, model_reuse, model_store
from .model_providers import default_providers
from .locking import runtime_lock

HEADERS = {'Cache-Control': 'no-store'}
WAKE = ('install', 'resume')
WAKE_SECONDS = 30.
WAKE_TRIES = 3          # a downloader started this often that never stayed: the rows say so instead of waiting for ever
STAYED_SECONDS = 10.    # one seen running this long after it was started did not end at once
_WAKING, _gone = threading.Lock(), {}          # when each folder's downloader was first seen gone
_tries = {}             # folder: (how often it was started again without staying, when it last was)
_said = {}              # folder: {row id: (reason, more)} of rows given up whose end the queue file does not take


def build(folder=None, base=None, engine_root=None):
    """(store, base): the table over the model folder, its queue kept in the installation folder."""
    from .comfy_bridge import engine_model_root, installation_root
    engine_root = engine_root or installation_root()
    base = base or engine_model_root()
    return model_store.Store(folder or engine_root, default_providers(base, engine_root)), base


def keep_running(store, base, rows, *, clock=time.monotonic):
    """Start the downloader again where a row still waits or downloads and none runs: it ended with the computer, with
    the job that started it, or by itself, and the row would stand still for ever. Only once it has been gone for
    WAKE_SECONDS, and not while a setup holds the installation: an update stops it on purpose just before it replaces
    the files (launcher_session._downloads_stopped). Returns whether it was started.

    After WAKE_TRIES that did not stay, the rows with an id fail, here in `rows` too: also when the queue file itself
    takes nothing (a full disk), which is then the reason. A row without an id is counted by its own page (image_download)."""
    key = str(store.folder)
    live = [row for row in rows if row['state'] in model_store.LIVE]
    if not live:
        return False        # some models of an installation: their table says nothing of the others, whose wait goes on
    if model_downloader.running(store.folder):
        with _WAKING:
            _gone.pop(key, None)
            if clock() - _tries.get(key, (0, clock()))[1] >= STAYED_SECONDS:
                _forget(key)
        return False
    if model_downloader.stop_asked(store.folder):
        return False                            # one started now ends at once, and is no failed try
    with _WAKING:
        if clock() - _gone.setdefault(key, clock()) < WAKE_SECONDS and key not in _said:
            return False
        tried = _tries.get(key, (0, 0))[0]
        named = [row for row in live if row.get('id')]
        if tried < WAKE_TRIES or not named:
            _gone[key] = clock()                # one that ends at once is not started again at every read
    if tried >= WAKE_TRIES and named:
        _give_up(store, named, tried)
        return False
    started = False
    try:
        with runtime_lock(Path(store.folder) / 'setup.lock', inherit=False):
            pass
        model_downloader.ensure_running(store.folder, base)
        started = True
    except BlockingIOError:
        return False
    except OSError:
        logging.warning('[FreeVideo] The model downloader could not be started again', exc_info=True)
    with _WAKING:
        _tries[key] = tried + 1, clock()
    return started


def _forget(key):
    _gone.pop(key, None)
    _tries.pop(key, None)
    _said.pop(key, None)


def _give_up(store, rows, tries):
    """No downloader stays: each row fails as one that ran and failed does, with what its provider says of it."""
    key = str(store.folder)
    with _WAKING:
        said = _said.setdefault(key, {})
    refused = None
    try:
        store.update(lambda value: None)        # a queue file that takes nothing is the reason itself: no room, no access
    except OSError as error:
        refused = error
    for row in rows:
        if row['id'] not in said:
            said[row['id']] = _why(store, row['id'], tries, refused)
        reason, more = said[row['id']]
        try:
            store.give_up(row['id'], reason, more)
        except OSError as error:
            refused = refused or error          # said by this answer, and written once the file takes it
        row.update(state='failed', reason=reason, speed=0)
        if 'can' in row:
            row['can'] = store.can('failed', row.get('reused', False))
    if refused is None:
        with _WAKING:
            _forget(key)


def _why(store, row_id, tries, refused):
    error = model_downloader.NotStarted('The downloader ended at once, %d times' % tries)
    error.__cause__ = refused
    logging.warning('[FreeVideo] The download of %s is given up: %s%s', row_id, error, '; %s' % refused if refused else '')
    if refused is not None:
        error.reason = 'disk_space' if refused.errno == errno.ENOSPC or getattr(refused, 'winerror', None) in (39, 112) else 'write_failed'
    provider = next((p for p in store.providers.values() if any(r['id'] == row_id for r in p.rows())), None)
    try:
        return provider.failed(row_id, error)
    except Exception:  # noqa: BLE001 - the row ends whatever its provider can say of it
        return getattr(error, 'reason', 'failed'), {}


def snapshot(store, base):
    from . import disk_space
    folder = Path(base)
    while not folder.exists() and folder.parent != folder:
        folder = folder.parent
    table = store.table()
    keep_running(store, base, table['models'])
    table.update(free_bytes=disk_space.free_bytes(folder), folder=str(base),
                 downloader=dict(running=model_downloader.running(store.folder)))
    return table


def act(store, base, row_id, action):
    state = store.act(row_id, action)
    with _WAKING:
        _forget(str(store.folder))              # asked for again: from the beginning
    if action in WAKE and store.read()['queue']:
        model_downloader.ensure_running(store.folder, base)
    return state


def again(store, base, row_id):
    """Its run is asked for, also of a model that is here (model_store.run_again)."""
    store.run_again(row_id)
    with _WAKING:
        _forget(str(store.folder))
    model_downloader.ensure_running(store.folder, base)


def register(store=None, base=None):
    from aiohttp import web
    from . import device_rights, host
    server = host.server()
    if server is None or getattr(server, '_freevideo_models', None) is not None:
        return
    if store is None:
        store, base = build()
    server._freevideo_models = store
    from . import download_leftovers
    download_leftovers.start(store)

    def reply(value, status=200):
        return web.json_response(value, status=status, headers=HEADERS)

    @server.routes.get('/freevideo/models')
    async def table(request):
        return reply(await asyncio.to_thread(snapshot, store, base))

    @server.routes.post('/freevideo/models/missing')
    async def missing(request):
        try:
            body = await request.json()
            kinds = body['kinds']
            if not isinstance(body, dict) or not isinstance(kinds, list) or not all(isinstance(k, str) for k in kinds):
                raise ValueError('Invalid request')
        except (ValueError, TypeError, KeyError):
            return reply({'reason': 'invalid_request'}, 400)
        ids = await asyncio.to_thread(store.missing, dict(body, kinds=kinds))
        rows = {row['id']: row for row in (await asyncio.to_thread(store.table))['models']}
        return reply(dict(ids=ids, bytes=sum(max(0, rows[i]['bytes'] - rows[i]['have_bytes']) for i in ids)))

    async def folders_of(request):
        """The folders asked for, or the ones saved in settings when the request names none."""
        try:
            body = await request.json() if request.can_read_body else {}
        except ValueError:
            body = {}
        wanted = body.get('folders') if isinstance(body, dict) else None
        if wanted is None or not device_rights.may_change(request):     # another device names no folder of this computer
            from .launcher_settings import extra_model_directories
            wanted = extra_model_directories()
        if not isinstance(wanted, list) or not all(isinstance(f, str) for f in wanted):
            raise ValueError('Invalid request')
        return wanted

    @server.routes.post('/freevideo/models/scan')
    async def scan(request):
        try:
            folders = await folders_of(request)
        except ValueError:
            return reply({'reason': 'invalid_request'}, 400)
        found = await asyncio.to_thread(model_reuse.scan, store, folders)
        for entry in found:
            entry.pop('_matches', None)
        return reply(dict(folders=found))

    @server.routes.post('/freevideo/models/reuse')
    async def reuse(request):
        try:
            folders = await folders_of(request)
        except ValueError:
            return reply({'reason': 'invalid_request'}, 400)
        return reply(await asyncio.to_thread(model_reuse.apply, store, folders))

    async def shelf(work, *rest):
        from . import model_shelf
        try:
            return reply(await asyncio.to_thread(work, store.folder, *rest))
        except model_shelf.Refused as error:
            return reply({'reason': error.reason}, 409)
        except ValueError:
            return reply({'reason': 'invalid_request'}, 400)
        except OSError as error:
            return reply({'reason': model_shelf._reason(error)}, 409)

    @server.routes.get('/freevideo/storage/models')
    async def shelf_view(request):
        from . import model_shelf
        if device_rights.may_change(request):
            return await shelf(model_shelf.view)

        def seen(root):         # where a folder is on this computer is not for another device
            said = model_shelf.view(root)
            return dict(said, **{part: [{key: value for key, value in row.items() if key != 'place'} for row in said[part]] for part in ('rows', 'others')})
        return await shelf(seen)

    @server.routes.post('/freevideo/storage/models/{id}/{action}')
    async def shelf_act(request):
        from . import model_shelf
        if not device_rights.may_change(request):
            return device_rights.refused()
        return await shelf(model_shelf.act, request.match_info['id'], request.match_info['action'])

    @server.routes.post('/freevideo/storage/others/{id}/clean')
    async def shelf_clean(request):
        from . import model_shelf
        if not device_rights.may_change(request):
            return device_rights.refused()
        return await shelf(model_shelf.clean, request.match_info['id'])

    @server.routes.post('/freevideo/models/place')
    async def place(request):
        """How much room a place has, for choosing where the models go."""
        from . import disk_space
        if not device_rights.may_change(request):
            return device_rights.refused()
        try:
            path = (await request.json()).get('path')
        except (ValueError, AttributeError):
            path = None
        if not isinstance(path, str) or not path.strip():
            return reply({'reason': 'invalid_request'}, 400)

        def room():
            folder = Path(path)     # a folder on a computer that is away answers late: never on the page's own loop
            while not folder.exists() and folder.parent != folder:
                folder = folder.parent
            return disk_space.free_bytes(folder)
        try:
            free = await asyncio.to_thread(room)
        except OSError:
            return reply({'reason': 'unreadable'}, 400)
        return reply(dict(free_bytes=free))

    @server.routes.post('/freevideo/models/move')
    async def move(request):
        return reply({'reason': 'unsupported'}, 409)

    @server.routes.post('/freevideo/models/{id}/{action}')
    async def action(request):
        try:
            state = await asyncio.to_thread(act, store, base, request.match_info['id'], request.match_info['action'])
        except model_store.ModelError as error:
            return reply({'reason': error.reason}, 404 if error.reason == 'unknown_model' else 409 if error.reason == 'not_now' else 400)
        except Exception:
            logging.warning('[FreeVideo] Model action failed', exc_info=True)
            return reply({'reason': 'failed'}, 500)
        return reply(dict(state=state))
