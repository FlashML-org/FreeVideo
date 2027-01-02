"""The download of a picture model as the page and the launcher both see it: one row of the model table.

Neither of them holds a download of its own any more. Installing puts the model's row in the queue (model_store), the
separate downloader process fetches it, and both draw what the row says, so a download started, stopped or continued on
one side is the same one on the other, and it goes on when either is closed. Repair, verify and remove stay with the
process that was asked (image_pack.Installer): they are short, and nobody else has to see them.
"""
import json
import logging
import os
import time
from pathlib import Path

from . import image_pack
from .. import model_store, shared_file
from ..locking import runtime_lock
from ..log_tail import tail as log_tail

IDLE_LOCK = 'image-idle.lock'
REPORTS = 'image-download-reports'
KEEP_REPORTS = 16
WAKE_LOOK_SECONDS = 5.
TRIES = 3                   # a downloader started this often that never ran: the download says so instead of waiting for ever
BUSY_LOOK_SECONDS = .5      # the launcher's window asks many times in one refresh, and refreshes four times a second
STATES = {'queued': 'queued', 'downloading': 'running', 'checking': 'running', 'paused': 'cancelled', 'failed': 'failed',
          'ready': 'done'}
MORE = ('phase', 'verify_done', 'verify_total', 'waiting_for', 'report_id', 'write', 'needed_bytes', 'free_bytes', 'stage', 'error', 'link', 'link_seen')


def row_id(group):
    """The table's name for a pack group of image_pack."""
    return {'image': 'image-qwen', image_pack.MOSS_GROUP: 'image-moss'}.get(group) or 'image-' + group.split(':', 1)[1]


class IdleSign:
    """Says to other processes that the picture worker which holds engine.lock only keeps its model. A download waits
    while engine.lock is held, and the worker holds it for its whole life; the sign is a second lock, held while no picture
    is made, so it ends with this process however that ends."""

    def __init__(self):
        self.lease = None

    def show(self, engine_root, idle):
        if bool(idle) == (self.lease is not None):
            return
        if not idle:
            lease, self.lease = self.lease, None
            lease.__exit__(None, None, None)
            return
        lease = runtime_lock(Path(engine_root) / IDLE_LOCK, inherit=False, wait_seconds=.2)
        try:
            lease.__enter__()
        except OSError:
            return                              # being looked at this moment, or a folder that takes no lock: asked again later
        self.lease = lease


def lease_holder(engine_root):
    """What another process says holds engine.lock: 'idle' (a picture worker that makes nothing) or None (unknown)."""
    path = Path(engine_root) / IDLE_LOCK if engine_root is not None else None
    if path is None or not path.is_file():
        return None
    try:
        with runtime_lock(path, inherit=False):
            return None
    except BlockingIOError:
        return 'idle'
    except OSError:
        return None


def keep_report(engine_root, report_id, report):
    """Where both sides find why a download failed. Only the newest KEEP_REPORTS stay."""
    folder = Path(engine_root) / REPORTS
    try:
        folder.mkdir(parents=True, exist_ok=True)
        partial = folder / (report_id + '.part')
        partial.write_text(json.dumps(report), encoding='utf-8')
        shared_file.replace(partial, folder / (report_id + '.json'))
        kept = sorted(folder.glob('*.json'), key=lambda path: path.stat().st_mtime, reverse=True)
        for path in kept[KEEP_REPORTS:]:
            path.unlink(missing_ok=True)
    except OSError:
        logging.getLogger(__name__).warning('The report of a failed image model download could not be kept', exc_info=True)


def read_report(engine_root, report_id):
    if engine_root is None or not isinstance(report_id, str) or len(report_id) != 32 or set(report_id) - set('0123456789abcdef'):
        return None
    try:
        value = json.loads(shared_file.read_text(Path(engine_root) / REPORTS / (report_id + '.json'), tries=1))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def said_failed(installer, error):
    """(reason, more) of a download that ended outside `installer`: its report is made and kept as if it had failed there."""
    installer._failed('install', error)
    state = installer.state()
    if state.get('report_id'):
        keep_report(installer.engine_root, state['report_id'], installer.failure_report())
    return state['reason'], {key: state[key] for key in MORE if state.get(key) is not None}


def model_downloader_error(error, tail):
    """The start that failed, with the last lines the downloader wrote."""
    from ..model_downloader import NotStarted
    return NotStarted('%s%s' % (error, '\n' + tail if tail else ''))


class Download:
    """One picture model for the page or the launcher, with the calls of image_pack.Installer."""

    def __init__(self, root, *, engine_root, group='image', busy=None, holder=None):
        self.root, self.engine_root, self.group = root, engine_root, group
        self.row_id = row_id(group)
        self.generation_busy, self.lease_holder = busy, holder    # only to say what a waiting download waits for
        self.local = image_pack.Installer(root, engine_root=engine_root, group=group)
        self.looked_at, self.tries = None, 0
        self.saved, self.running_at, self.running = (None, None), None, False
        self.unwritten = self.unwritten_at = None       # why it failed, where the queue file could not even take that

    # --- the row ------------------------------------------------------------------------------------------------
    def store(self):
        from ..model_providers import ImagePack
        return model_store.Store(self.engine_root, [ImagePack(self.root, self.engine_root)])

    def read(self):
        """The queue file, read again only when it was written (each write puts a new file in its place)."""
        key = self._written()
        if key is None or key != self.saved[0]:
            store = model_store.Store(self.engine_root)
            try:
                self.saved = key, store.read(strict=True, tries=1)      # the window's own thread asks: it never waits here
            except OSError:
                return self.saved[1] or store.read()        # what was read before; looked at again the next time
        return self.saved[1]

    def _written(self):
        """Which writing of the queue file is there now."""
        try:
            found = model_store.Store(self.engine_root).path.stat()
            return found.st_mtime_ns, found.st_ino, found.st_size
        except OSError:
            return None

    def row(self):
        return self.read()['rows'].get(self.row_id) or {}

    def state(self):
        """What image_pack.Installer.state() says, from the row; from this process's own repair, check or removal while
        that runs and until a download is asked for after it."""
        if self.unwritten is not None:
            if self._written() == self.unwritten_at:
                return self.unwritten.state()
            self.unwritten = None           # the file takes writing again: what it says is the news
        kept = self.row()
        live = kept.get('state') in model_store.LIVE
        if self.local.busy or not live and self.local.state()['state'] != 'idle':
            return self.local.state()
        if live:
            if self.local.state()['state'] != 'idle':        # an earlier repair or check is no longer the news
                self.local = image_pack.Installer(self.root, engine_root=self.engine_root, group=self.group)
            self._keep_going(kept)
        more = {key: value for key, value in (kept.get('more') or {}).items() if key in MORE and value is not None}
        value = dict(state=STATES.get(kept.get('state'), 'idle'), action='install', done=int(kept.get('done') or 0),
                     total=int(kept.get('total') or 0), bytes_per_second=kept.get('speed') or 0, reason=None, report_id=None)
        if value['state'] == 'queued' and not self._behind_another():
            value['state'] = 'running'          # its turn is now: the downloader takes it in a moment
        if value['state'] == 'running':
            value.update({key: more[key] for key in ('phase', 'verify_done', 'verify_total') if key in more})
            if kept.get('reason') == 'offline':
                value['offline'] = True         # it goes on by itself when there is a network again: nothing holds it
            elif kept.get('reason'):
                # Behind another pack's download it waits its turn; else it says what holds the card.
                value.update(dict(state='queued') if more.get('waiting_for') == 'pack' else
                             dict(state='paused_for_generation', reason=self._holder(kept['reason'])))
        elif value['state'] == 'failed':
            value.update(more, reason=kept.get('reason') or 'failed')
        return value

    def _behind_another(self):
        saved = self.read()
        return any(kept.get('state') in ('downloading', 'checking') for name, kept in saved['rows'].items()
                   if name != self.row_id) or saved['queue'][:1] not in ([], [self.row_id])

    def _holder(self, reason):
        """The downloader sees only that the card is held; the process that uses it knows by what."""
        if reason != 'busy_engine':
            return reason
        if self.generation_busy and self.generation_busy():
            return 'busy_video'
        return 'busy_picture' if self.lease_holder and self.lease_holder() == 'picture' else reason

    def _keep_going(self, kept):
        now = time.monotonic()
        if self.looked_at is not None and now - self.looked_at < WAKE_LOOK_SECONDS:
            return
        self.looked_at = now
        from .. import model_downloader
        from ..model_routes import keep_running
        try:
            if model_downloader.stop_asked(self.engine_root):
                self.tries = 0          # an update asked it to stop: one started now ends at once, and is no failed try
            elif model_downloader.running(self.engine_root):
                self.tries = 0
            elif self.tries >= TRIES:
                self._not_started(model_downloader.NotStarted('The downloader ended at once, %d times' % self.tries))
            elif keep_running(model_store.Store(self.engine_root), self.root, [dict(state=kept['state'])]):
                self.tries += 1
        except Exception:
            logging.getLogger(__name__).warning('The image model download could not be looked after', exc_info=True)

    def _not_started(self, error):
        """No process can fetch it: the row fails with a report, as a download that ran and failed does."""
        logging.getLogger(__name__).warning('The model downloader could not be started: %s', error)
        self.tries = 0
        said = image_pack.Installer(self.root, engine_root=self.engine_root, group=self.group)
        try:
            # It goes into a report: the home folder is hidden before the end is taken.
            tail = log_tail((Path(self.engine_root) / 'model-downloader.log').read_text(encoding='utf-8', errors='replace'), 4000)
        except OSError:
            tail = ''
        store, unwritten = model_store.Store(self.engine_root), None
        try:
            store.update(lambda value: None)    # a queue file that takes nothing is the reason itself: no room, no access
        except OSError as refused:
            unwritten = refused
        described = model_downloader_error(error, tail)
        described.__cause__ = unwritten
        reason, more = said_failed(said, described)
        try:
            store.give_up(self.row_id, reason, more)
        except OSError:
            self.unwritten, self.unwritten_at = said, self._written()   # said here, by the program that asked

    @property
    def live(self):
        """Something of this model is under way or waits its turn, here or in the downloader."""
        return self.local.busy or self.row().get('state') in model_store.LIVE

    @property
    def busy(self):
        """Files of the model are being written now: what an installation or an update has to wait for."""
        if self.local.busy:
            return True
        if self.row().get('state') not in model_store.LIVE:
            return False
        now = time.monotonic()
        if self.running_at is None or now - self.running_at >= BUSY_LOOK_SECONDS:
            from .. import model_downloader
            self.running_at, self.running = now, model_downloader.running(self.engine_root)
        return self.running

    # --- actions ------------------------------------------------------------------------------------------------
    def start(self, action='install', *, background=False):
        if self.local.busy:
            return self.state()
        if action in ('install', 'repair'):
            image_pack.remove_link(self.root, self.state())
        self.unwritten = None
        if action != 'install':
            self.forget()
            return self.local.start(action, background=False)
        self.local, self.tries = image_pack.Installer(self.root, engine_root=self.engine_root, group=self.group), 0
        from .. import model_routes
        try:
            model_routes.act(self.store(), self.root, self.row_id, 'install')
        except model_store.ModelError:
            pass                                # already on its way, asked for on the other side
        except OSError as error:
            self._not_started(error)
        return self.state()

    def cancel(self):
        """Stops it on both sides; what was fetched stays, and installing goes on from there."""
        self.local.cancel()
        self._move('pause')
        return self.state()

    def forget(self):
        """The files are about to be removed or repaired: a finished, stopped or failed download of them is no longer the news."""
        if self.row().get('state') == 'ready':
            model_store.Store(self.engine_root).finish(self.row_id, 'absent')
        elif self.row().get('state') in ('paused', 'failed'):
            self._move('cancel')

    def _move(self, action):
        if action == 'pause' and self.row().get('state') not in model_store.LIVE:
            return
        try:
            self.store().act(self.row_id, action)
        except model_store.ModelError:
            pass                                # it ended meanwhile

    def continue_anyway(self):
        """The user asked to go on with a waiting download: it no longer waits for this run."""
        model_store.Store(self.engine_root).go_on(self.row_id)
        return self.state()

    def hold(self):
        """An update goes first: the downloader ends, the row keeps its place and goes on when one starts again."""
        from .. import model_downloader
        self.local.cancel()
        model_downloader.ask_stop(self.engine_root)

    def close(self, seconds=5):
        """This program closes: its own repair or check ends with it, the download goes on."""
        self.local.cancel()
        if self.local.thread is not None:
            self.local.thread.join(seconds)

    @property
    def file_checks(self):
        return self.local.file_checks

    def failure_report(self, report_id=None):
        own = self.unwritten or self.local
        return own.failure_report(report_id) or read_report(self.engine_root, report_id or self.state().get('report_id'))
