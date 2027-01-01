"""The video models that run in a process of their own (video_models rows with a `part`), for the launcher's Models page: each of
them, here or not, as the pages of FreeVideo have it, from the same queue (model_store). A download asked for here goes on in the
downloader's own process after the window has closed, and the pages show it at once.

Reading it looks at files that may be on a drive that is away, so it is done by a thread and never by the window's own."""
import logging
import os
import threading
import time

EVERY = 1.5         # seconds between two looks while the page asks
ACTIONS = ('install', 'cancel', 'stay', 'tidy')


def _store(root):
    from .model_providers import video_part_providers
    from .model_store import Store
    from .video_models import _models
    base = _models(root)
    return Store(root, video_part_providers(base, root)), base


def look(root):
    """[{id, name, state, bytes, have, done, speed, reason, short, place, folder, away, moving, left}], in the order of video_models. One that this
    computer cannot use is left out: what there is of its files is in the list of files."""
    from . import model_routes, part_places, video_models
    from .long_paths import plain
    store, base = _store(root)
    table = store.table()['models']
    model_routes.keep_running(store, base, table)
    video_models.tidy(store)
    queue, found = {row['id']: row for row in table}, []
    for model in video_models.rows():
        row = queue.get(model['id'])
        if model['part'] is None or row is None or row['state'] == 'unsupported':
            continue
        found.append(dict(id=model['id'], name=model['label'], state=row['state'], bytes=row['bytes'], have=row['have_bytes'], done=row['done'] or row['have_bytes'], speed=row['speed'],
                          reason=row['reason'], short=row.get('short'), place=plain(part_places.at(root, model['part'], base)), folder=plain(video_models.files(root, model, base)), away=row.get('away'), moving=row.get('moving'),
                          left=row.get('left') or 0))
    return found


def act(root, identity, action, path=None):
    """`install`, in the folder `path` where one was chosen; `cancel`: what is on its way stops and is kept, one that waits with nothing
    here yet was not begun; `stay` and `tidy` as in video_models.press."""
    from . import model_routes, video_models
    store, base = _store(root)
    pack = store.providers[identity]
    if path is not None:
        return video_models.install_at(store, base, pack, path)
    if action == 'cancel':
        row = next((row for row in store.table()['models'] if row['id'] == identity), {})
        if row.get('state') == 'queued' and not (row.get('done') or row.get('have_bytes')):
            return model_routes.act(store, base, identity, 'cancel')
        action = 'pause'
    video_models.press(store, base, pack, action)


def place(root, identity, path=None):
    """Where its files would go (PartPack.place_for), the folder as a person writes it. `path`: one that was chosen."""
    from .long_paths import plain
    store, _ = _store(root)
    if path is not None and not os.path.isabs(path):
        return dict(path=path, problem='relative', short=0, here=False)
    said = store.providers[identity].place_for(path)
    return dict(said, path=plain(said['path']))


class Watcher:
    """What `look` said last, asked again by a thread while somebody reads it. What is pressed is done by the same thread, in turn."""
    def __init__(self, look=look, act=act, clock=time.monotonic):
        self._look, self._act, self._clock = look, act, clock
        self._lock = threading.Lock()
        self._root, self._rows, self._looked, self._asked, self._at_work, self._closed = None, [], None, [], False, False
        self._thread = None

    def rows(self, root):
        """The last answer about the installation `root`, at once; [] until there is one."""
        root = str(root) if root else None
        with self._lock:
            if root != self._root:
                self._root, self._rows, self._looked = root, [], None
            if root and (self._looked is None or self._clock() - self._looked >= EVERY):
                self._begin()
            return [dict(row) for row in self._rows]

    def act(self, root, identity, action, path=None):
        """Whether it was one to do. It is done soon after."""
        if not root or action not in ACTIONS:
            return False
        with self._lock:
            if self._closed or not any(row['id'] == identity for row in self._rows) or str(root) != self._root:
                return False
            self._asked.append((self._root, identity, action, *([] if path is None else [path])))
            self._begin()
        return True

    def close(self, seconds=5):
        """What was pressed just before is still done: a download somebody paused would go on without the window. A drive that does
        not answer is not waited for longer than `seconds`."""
        with self._lock:
            self._closed, thread = True, self._thread if self._asked else None
        if thread is not None:
            thread.join(seconds)

    def _begin(self):
        if not self._at_work and not self._closed:
            self._at_work = True
            self._thread = threading.Thread(target=self._run, name='freevideo-video-models', daemon=True)
            self._thread.start()

    def _run(self):
        while True:
            with self._lock:
                asked, root = self._asked[0] if self._asked else None, self._root
                if self._closed and not asked:
                    self._at_work = False
                    return
            if asked:
                try:
                    self._act(*asked)
                except Exception as error:      # noqa: BLE001 - the look below says how it stands
                    logging.warning('[FreeVideo] %s of a video model was not done: %s', asked[2], getattr(error, 'reason', None) or type(error).__name__)
                with self._lock:
                    self._asked.pop(0)          # only now: until it is done, close() waits for it
                continue
            try:
                found = self._look(root) if root else []
            except Exception as error:          # noqa: BLE001 - the window stays: the list is as it was, and asked for again
                logging.info('[FreeVideo] The video models could not be read: %s', type(error).__name__)
                found = None
            with self._lock:
                if root == self._root:
                    self._rows, self._looked = self._rows if found is None else found, self._clock()
                if not self._asked and root == self._root:
                    self._at_work = False
                    return
