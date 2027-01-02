"""Videos and pictures asked for while they could not be made yet: the components or the model are still coming. The service makes them
when they are there, so the page that asked may be closed; each waits for its own model only.

Each is the request as the page would have sent it, under the name it would have had, in a file of its own beside the task store. It
goes to the queue like any other and is then no longer here. Before it goes, that is written down: after a power cut in that moment
the name is looked for among what was made, and one that is not found is shown to the person, never sent again by itself. Nor does
anything begin by itself that was left from an earlier start, unless the person asked the launcher for the restart.

    waiting     goes when it can be made
    sending     on its way to the queue
    left        from before FreeVideo was closed, or in the queue when it crashed: the person says whether it goes on
    unsure      closed while it was on its way, and nothing tells whether it was made
    failed      the queue would not take it, or its file cannot be read: `error` says why

`agreed`: the press that asked for it agreed to the download as well. The page begins that download; the service does when the page is
gone, once for each time the person asked. Where nobody did, or the person stopped it, the row says that it `needs` one.

One that the person is still changing does not go half written: the page says for how long it is to be left alone (`quiet`), each time
anew. It goes then as it was last, also with the page closed; where only that keeps it here, the row says so.
"""
import asyncio
from copy import deepcopy
import json
import logging
from pathlib import Path
import re
import threading
import time

from . import kept_queue
from .long_paths import io_path

FOLDER, VERSION = 'later', 1
BYTES = 64 * 2**20              # what all that waits may take of the memory and the disk, some thousand videos: another device may add to it
QUIET_SECONDS = 60.             # at most, that one the person is still changing is held back after the last change
REMOVED_SECONDS = 3600.         # how long one that was taken away can be brought back; only in memory
# POST /prompt, /freevideo/chain, /freevideo/image-gen/generate and …/compose, and what names each request.
KINDS = {'video': 'prompt_id', 'parts': 'request_id', 'image': 'request', 'compose': 'request'}
# What a video waits for: that this computer can make videos, with whichever model; or, where the page says so (`lacks`), the installation's
# own model, which another one that is here does not stand for. A picture: 'image' and its model.
VIDEO, OWN = ('video', None), ('video', 'own')
NAME = re.compile(r'[a-z0-9-]{8,64}')       # the name of its file too, also where capitals make no other file
PICTURE = re.compile(r'[^\r\n]{1,300}\.(?:png|jpe?g|webp)', re.IGNORECASE)
STATES = ('waiting', 'sending', 'left', 'unsure', 'failed')
UNREADABLE = dict(error=dict(type='unreadable', message='What was asked for could not be read', details='', extra_info={}), node_errors={})
_LOG = logging.getLogger(__name__)


class Full(ValueError):
    """No room for one more."""


class Refusal(ValueError):
    """The queue would not take it; `body` is its answer to the page."""

    def __init__(self, body):
        super().__init__('Not taken')
        self.body = body


class NotNow(Exception):
    """The queue takes nothing at this moment, and will."""


def awaits(row):
    """What this one waits for."""
    if row['kind'] in ('image', 'compose'):
        from .image_gen import image_model
        model = row['body'].get('model')
        return 'image', image_model.QWEN if model is None else model if isinstance(model, str) else ''
    return OWN if row.get('lacks') == 'own' else VIDEO


def brought(arguments):
    """What a setup with these arguments brings, of what videos wait for: a whole one the model and the rest, one for the shared files the rest."""
    if '--only' not in arguments:
        return VIDEO, OWN
    return (VIDEO,) if list(arguments)[list(arguments).index('--only') + 1:][:1] == ['shared'] else ()


def words(value):
    """Every text in it."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for one in value.values() if isinstance(value, dict) else value:
            yield from words(one)


class Kept:
    """Rows in memory, each in a file of its own beside the task store. Whatever changes the list holds `turn` to its end and may wait for
    the disk: never on the event loop. `lock` is for the rows in memory and is held for a moment only."""

    def __init__(self, output, folder, clock, changed):
        self.folder, self.clock, self.changed = io_path(kept_queue.folder(output) / folder), clock, changed
        self.turn, self.lock, self.rows, self.owed = threading.RLock(), threading.RLock(), {}, set()

    def _path(self, name):
        return self.folder / (name + '.json')

    def _write(self, row):
        from . import private_store
        from .monitoring import on_disk, save
        from .private_refs import uses
        path = self._path(row['id'])
        try:
            with private_store.LOCK:
                save(path, dict(v=VERSION, row=row), plain_paths=False)
                private_store.claim(uses(json.dumps(row)))
            on_disk(path)
        except OSError:
            for left in self.folder.glob(path.name + '.*.tmp'):         # it holds what the person wrote
                self._unlink(left)
            raise

    def asked_for(self, name):
        """The request of one as it is kept: what a page that was closed since puts back on the form. None for one that is not here or
        could not be read."""
        with self.lock:
            row = self.rows.get(name)
            return None if row is None or row.get('unread') else dict(kind=row['kind'], body=deepcopy(row['body']), view=row.get('view'))

    @staticmethod
    def _unlink(path):
        from .shared_file import remove
        try:
            remove(path)
        except OSError:
            _LOG.warning('[FreeVideo] What no longer waits could not be taken off the disk', exc_info=True)
            return False
        return True

    def _keep(self, name):
        """What follows from what the person or the queue did: it holds, also on a disk that cannot take it down now; settle() tries again."""
        with self.lock:
            row = self.rows.get(name)
        done = True
        if row is None:
            done = self._unlink(self._path(name))
        elif not row.get('unread'):
            try:
                self._write(row)
            except OSError:
                _LOG.warning('[FreeVideo] What waits to be made could not be written down', exc_info=True)
                done = False
        (self.owed.discard if done else self.owed.add)(name)

    def settle(self):
        """Whether the disk holds what the list says."""
        with self.turn:
            for name in sorted(self.owed):
                self._keep(name)
            return not self.owed


class Later(Kept):
    """`send(kind, body, device)`: a coroutine that puts one in the queue, or raises Refusal or NotNow; `had(kind, name)`: whether a
    request of this name was ever taken; `ready(what)`: whether what waits for that (awaits) can be made now; it may read the disk."""

    def __init__(self, output, send, had, ready, *, clock=time.time, changed=lambda: None):
        super().__init__(output, FOLDER, clock, changed)
        self.send, self.had, self.ready, self.gone, self.sizes = send, had, ready, {}, {}
        self.loops = None               # loops.Loops of the page service
        self.still = set()              # could be made now, and is still being changed
        self.asked, self.needs, self.loaded = set(), set(), False     # whose download may be begun; what waits for one nobody asked for

    # The files ----------------------------------------------------------------------------------------------------
    def load(self, goes_on=False, devices=True, more=False):
        """What an earlier start left. `goes_on`: the person asked for this restart; `devices`: other devices may still use FreeVideo;
        `more`: what was in the line is still to be added (after_a_crash)."""
        with self.turn:
            found = {}
            for path in self.folder.glob('*'):
                if path.suffix == '.tmp':               # one that could not be put in its place
                    self._unlink(path)
                elif path.suffix == '.json' and NAME.fullmatch(path.stem):
                    row = self._read(path)
                    if row['state'] == 'sending':
                        if self.had(row['kind'], row['id']):
                            self._unlink(path)
                            continue
                        row['state'] = 'unsure'
                    elif row['state'] == 'waiting' and not (goes_on and (devices or not row.get('device'))):
                        row['state'] = 'left'
                    found[row['id']] = row
            with self.lock:
                self.rows = dict(sorted(found.items(), key=lambda item: item[1]['at']))
                self.asked = {name for name, row in found.items() if row['state'] == 'waiting' and row.get('agreed')}
                self.loaded = not more
            self.sizes = {name: len(json.dumps(row)) for name, row in found.items()}
            for name in found:
                self._keep(name)

    def _read(self, path):
        from .shared_file import patiently
        try:
            row = json.loads(patiently(lambda: path.read_text(encoding='utf-8')))['row']
            if row['id'] == path.stem and row['kind'] in KINDS and row['state'] in STATES and isinstance(row['body'], dict) and type(row['at']) in (int, float):
                return row
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            pass
        _LOG.warning('[FreeVideo] What waited to be made could not be read')
        try:
            at = path.stat().st_mtime
        except OSError:
            at = self.clock()
        # Shown as not made, and its file stays as it is until the person takes it away.
        return dict(id=path.stem, kind='video', body={}, at=at, state='failed', error=UNREADABLE, unread=True)

    def take(self, rows):
        """What was in the line as FreeVideo ended, first in the list. The names that are here now."""
        kept = []
        with self.turn:
            first = min([self.clock(), *(row['at'] for row in self.rows.values())])
            for number, row in enumerate(rows):
                if not NAME.fullmatch(row['id']):
                    _LOG.warning('[FreeVideo] A video another program had put in the queue is not listed')
                    continue
                before = self.rows.get(row['id'])
                if before is None or before['state'] == 'unsure':       # on its way to the queue, and it was there
                    row = dict(row, at=first - (len(rows) - number) * .001)
                    with self.lock:
                        self.rows[row['id']] = row
                    self.sizes[row['id']] = len(json.dumps(row))
                    self._keep(row['id'])               # on a full disk it is tried again, and here meanwhile
                kept.append(row['id'])
            with self.lock:
                self.rows = dict(sorted(self.rows.items(), key=lambda item: item[1]['at']))
        return kept

    def drop(self, names):
        """These are in the queue already."""
        with self.turn:
            for name in names:
                with self.lock:
                    here = self.rows.pop(name, None)
                if here is not None:
                    self._keep(name)

    # The page -----------------------------------------------------------------------------------------------------
    def put(self, name, kind, body, *, title='', view=None, device=False, agreed=False, lacks=None, quiet=0):
        """One more, or what the page has now in the place of what it had. How it stands now: 'waiting' when it was put in, else what
        keeps it out ('taken' by the queue, 'removed' by the person, or its state here). Raises OSError when it cannot be written down,
        and then the page has to stay open for it. `quiet`: it goes no sooner than so many seconds from now."""
        if not isinstance(name, str) or not NAME.fullmatch(name) or kind not in KINDS or not isinstance(body, dict):
            raise ValueError('Not a request')
        body = {key: value for key, value in body.items() if key != 'front'}
        with self.turn:
            before = self.rows.get(name)
            if before is not None and before['state'] != 'waiting':
                return before['state']
            if name in self.gone:
                return 'removed'
            if before is None and self.had(kind, name):
                return 'taken'
            row = dict(id=name, kind=kind, body=dict(deepcopy(body), **{KINDS[kind]: name}), title=str(title or '')[:500], view=view if view in ('create', 'edit') else None,
                       at=before['at'] if before else self._last(), state='waiting', **(dict(device=True) if device else {}),
                       **(dict(agreed=True) if agreed or before and before.get('agreed') else {}), **(dict(lacks='own') if lacks == 'own' else {}),
                       **(dict(until=self.clock() + min(quiet, QUIET_SECONDS)) if type(quiet) in (int, float) and quiet > 0 else {}))
            self.sizes = {key: size for key, size in self.sizes.items() if key in self.rows}
            if sum(self.sizes.values()) - self.sizes.get(name, 0) + len(json.dumps(row)) > BYTES:
                raise Full()
            self._write(row)
            with self.lock:
                self.rows[name] = row
                if agreed:
                    self.asked.add(name)
            self.sizes[name] = len(json.dumps(row))
            self.owed.discard(name)
        self.changed()
        return 'waiting'

    def _last(self):
        """Now, and after every one that is here already: the order they were asked for, also when the computer's clock was put back."""
        return max([self.clock(), *(row['at'] + .001 for row in self.rows.values())])

    def _quiet(self, row):
        """Whether this one is still being changed. A computer's clock that was put back holds nothing."""
        until = row.get('until')
        return type(until) in (int, float) and 0 < until - self.clock() < QUIET_SECONDS + 1

    def shown(self):
        with self.lock:
            return [dict({key: deepcopy(row[key]) for key in ('id', 'kind', 'title', 'view', 'at', 'state', 'error', 'report', 'lacks') if row.get(key) is not None},
                         **(dict(model=awaits(row)[1]) if awaits(row)[0] == 'image' else {}),
                         **(dict(quiet=True) if row['state'] == 'waiting' and row['id'] in self.still and self._quiet(row) else {}),
                         **(dict(needs='download') if row['state'] == 'waiting' and awaits(row) in self.needs else {}))
                    for row in self.rows.values()]

    def pictures(self):
        """The pictures that what is here will be made from, also what can still be brought back: they stay where they are. None before
        the list was read."""
        with self.lock:
            if not self.loaded:
                return None
            rows = [*self.rows.values(), *(found[1] for found in self.gone.values() if self.clock() - found[0] < REMOVED_SECONDS)]
            return {name for row in rows if awaits(row)[0] == 'image' for name in words(row['body']) if PICTURE.fullmatch(name)}

    def held(self):
        """Those, and the pictures that loops are made from."""
        ours, theirs = self.pictures(), self.loops.pictures() if self.loops is not None else set()
        return None if ours is None or theirs is None else ours | theirs

    def remove(self, names):
        """The person takes these away; one on its way is the queue's already. The names that went."""
        with self.turn:
            now = self.clock()
            with self.lock:
                went = [name for name in dict.fromkeys(names) if name in self.rows and self.rows[name]['state'] != 'sending']
                self.gone = {name: found for name, found in self.gone.items() if now - found[0] < REMOVED_SECONDS}
                for name in went:
                    self.gone[name] = now, self.rows.pop(name), name in self.asked
                self.asked.difference_update(went)
            for name in went:
                self._keep(name)
        if went:
            self.changed()
        return went

    def restore(self, names, begins=True):
        """What was just taken away, as it was and where it was. `begins`: and may have this computer download for it, if it was to."""
        with self.turn:
            with self.lock:
                back = [name for name in dict.fromkeys(names) if name in self.gone and self.clock() - self.gone[name][0] < REMOVED_SECONDS
                        and not self.gone[name][1].get('unread')]
                for name in back:
                    _, self.rows[name], asked = self.gone.pop(name)
                    if asked and begins:
                        self.asked.add(name)
                self.rows = dict(sorted(self.rows.items(), key=lambda item: item[1]['at']))
            for name in back:
                self._keep(name)
        if back:
            self.changed()
        return back

    def go_on(self, names, begins=True):
        """The person wants these made after all, or the download that one `needs`. `begins`: and may have this computer download for it."""
        with self.turn:
            with self.lock:
                on = [name for name in dict.fromkeys(names) if name in self.rows and self.rows[name]['state'] in ('left', 'unsure', 'failed')
                      and not self.rows[name].get('unread')]
                for name in on:
                    self.rows[name] = {key: value for key, value in dict(self.rows[name], state='waiting').items() if key != 'error'}
                    if begins and self.rows[name].get('agreed'):
                        self.asked.add(name)
                fetch = [name for name in dict.fromkeys(names) if name in self.rows and name not in on and self.rows[name]['state'] == 'waiting'
                         and awaits(self.rows[name]) in self.needs and (begins or awaits(self.rows[name])[0] == 'image')]
                for name in fetch:
                    self.rows[name] = dict(self.rows[name], agreed=True)
                    self.asked.add(name)
                self.needs = self.needs - {awaits(self.rows[name]) for name in fetch}
                on += fetch
            for name in on:
                self._keep(name)
        if on:
            self.changed()
        return on

    def wanted(self, name):
        """Whether what the installer looked for, for the video of this name, is still asked for: that one waits, or another for the same."""
        if name is None:
            return False
        waiting = {row['id']: row for row in self.waiting()}
        with self.lock:
            asked = self.rows.get(name) or self.gone.get(name, (0, None))[1]
        return name in waiting or asked is not None and any(awaits(row) == awaits(asked) for row in waiting.values())

    def let_go(self, *what):
        """The person stopped the download that these wait for."""
        with self.turn:
            names = [row['id'] for row in self.waiting() if awaits(row) in what]
            with self.lock:
                self.asked.difference_update(names)
            return self.remove(names)

    def begun(self, names):
        """The download for these is under way: from here on it is the person's to stop and to go on with, also at the next start. That of
        a picture model goes on by itself after a restart; the installer's, which brings the video model, is begun again."""
        with self.turn:
            with self.lock:
                self.asked.difference_update(names)
                used = [name for name in names if name in self.rows and self.rows[name].get('agreed') and awaits(self.rows[name])[0] == 'image']
                for name in used:
                    self.rows[name] = {key: value for key, value in self.rows[name].items() if key != 'agreed'}
            for name in used:
                self._keep(name)

    # The service --------------------------------------------------------------------------------------------------
    def waiting(self):
        with self.lock:
            return [row for row in self.rows.values() if row['state'] == 'waiting']

    def _begin(self):
        """The next one that can be made, written down as on its way; None when there is none. Raises OSError when that cannot be written:
        sent all the same, a power cut could make it twice."""
        with self.turn:
            can, still, goes = {}, set(), None
            for row in self.waiting():
                quiet, what = self._quiet(row), awaits(row)
                if goes is not None and not quiet:
                    continue
                if what not in can:
                    can[what] = self.ready(what)
                if can[what] and quiet:
                    still.add(row['id'])
                elif can[what]:
                    goes = row
            if still != self.still:
                self.still = still
                self.changed()
            if goes is None:
                return None
            row = goes
            sending = dict(row, state='sending')
            self._write(sending)
            with self.lock:
                self.rows[row['id']] = sending
            return row

    def _back(self, row):
        """It was not taken at this moment."""
        with self.turn:
            with self.lock:
                self.rows[row['id']] = row
            self._keep(row['id'])

    def _end(self, row, error):
        with self.turn:
            with self.lock:
                self.asked.discard(row['id'])
                if error is None:
                    self.rows.pop(row['id'], None)
                else:
                    self.rows[row['id']] = dict(row, state='failed', error=error)
            self._keep(row['id'])

    async def go(self):
        """Send what can be made now, in the order it was asked for. False when the disk does not take down what it has to."""
        while self.waiting():
            try:
                if not await asyncio.to_thread(self.settle):
                    return False
                row = await asyncio.to_thread(self._begin)
            except OSError:
                _LOG.warning('[FreeVideo] What waited to be made could not be begun', exc_info=True)
                return False
            if row is None:
                break
            error = None
            try:
                await self.send(row['kind'], deepcopy(row['body']), row.get('device') is True)
            except Refusal as refused:
                error = refused.body
            except NotNow:
                await asyncio.to_thread(self._back, row)
                break
            except Exception as problem:  # noqa: BLE001 - the others go on
                _LOG.warning('[FreeVideo] What waited to be made could not be begun', exc_info=True)
                error = dict(error=dict(type=type(problem).__name__, message='', details='', extra_info={}), node_errors={})
            await asyncio.to_thread(self._end, row, error)
            self.changed()
        return True


# The page service -------------------------------------------------------------------------------------------------------
LOOKS_SECONDS = 2.              # between looks at the installer while something waits
FULL_SECONDS = 60.              # at most, on a disk that is full
PLAN_SECONDS = 15.              # a page that is there begins the download, and installs what was found, itself, within a second or two


class Watch:
    """Looks after the downloads that are waited for, as the page does while it is open: reads the installer to its end (what is installed
    counts only then), installs what the check found when the page that asked for both is gone, and begins the download itself where
    none is under way for one that was agreed to: the components are in by now, or FreeVideo was started again.

    `stands(what)`: 'here', 'running', 'failed', 'missing', 'stopped' by the person, or None while that cannot be told; the coroutine
    `fetch(what, name)` begins the download."""

    def __init__(self, later, setup, stands=lambda what: None, fetch=None, clock=time.monotonic):
        self.later, self.setup, self.stands, self.fetch, self.clock = later, setup, stands, fetch, clock
        self.found, self.since, self.pressed = None, {}, {}     # since when a model is missing, and a download is asked for

    async def see(self):
        """Begin what is missing."""
        rows, now = {}, self.clock()
        for row in self.later.waiting():
            rows.setdefault(awaits(row), []).append(row['id'])
        self.pressed = {name: self.pressed.get(name, now) for name in tuple(self.later.asked)}
        needs = set()
        for what, names in rows.items():
            how = await asyncio.to_thread(self.stands, what)
            if how in ('running', 'stopped'):                       # a cut or stopped one is taken up by the person's own press
                await asyncio.to_thread(self.later.begun, names)
            if how == 'stopped':
                needs.add(what)
            if how not in ('missing', 'failed'):
                self.since.pop(what, None)
                continue
            since = self.since.setdefault(what, now)
            asked = [name for name in names if name in self.later.asked]
            if now - max([since, *(self.pressed.get(name, now) for name in asked)]) < PLAN_SECONDS:
                if what in self.later.needs and not asked:
                    needs.add(what)
            elif asked:
                self.later.asked.difference_update(names)
                self.since.pop(what)
                try:
                    if await self.fetch(what, asked[0]) is False:           # not now
                        self.later.asked.update(name for name in asked if name in self.later.rows)
                except Exception:  # noqa: BLE001 - the others go on
                    _LOG.warning('[FreeVideo] The download that something waits for could not be begun', exc_info=True)
            elif how == 'missing' or what[0] == 'image':         # the installer's own row says that it failed, with a key to try again
                needs.add(what)
        for what in set(self.since) - set(rows):
            del self.since[what]
        if needs != self.later.needs:
            self.later.needs = needs
            self.later.changed()

    def look(self):
        task = self.setup.status()
        plan = task.get('plan_id') if task.get('action') == 'plan' and task.get('status') == 'complete' and not task.get('busy') else None
        if plan is None or (task.get('plan') or {}).get('errors') or not self.later.wanted(self.setup.follower):
            self.found = None
        elif self.found is None or self.found[0] != plan:
            self.found = plan, self.clock()
        elif self.clock() - self.found[1] >= PLAN_SECONDS:
            self.found = None
            self.setup.install(dict(plan_id=plan, accept_licenses=True))     # agreed to with the press that asked for the video

    async def run(self):
        pause = LOOKS_SECONDS
        while True:
            held = True
            try:
                if self.later.waiting():
                    self.look()
                    await self.see()
                    held = await self.later.go()
                elif self.since or self.later.needs:
                    await self.see()                # nothing waits any more
                if self.later.owed:
                    held = await asyncio.to_thread(self.later.settle)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - looked at again
                _LOG.warning('[FreeVideo] What waits to be made could not be looked after', exc_info=True)
            pause = LOOKS_SECONDS if held else min(2 * pause, FULL_SECONDS)
            await asyncio.sleep(pause)


def register():
    from aiohttp import web
    from . import device_rights, disk_space, engine_install, engine_prompt, host, jobs_journal, video_needs
    from .base_model import none_installed
    from .canvas_origin import written_by
    from .chain_errors import refusal
    from .comfy_chain import CannotContinue
    from .comfy_setup import installation, installation_root
    from .loops import FREE_BYTES, Loops
    from .proxy_identity import other_device
    server, setup = host.server(), getattr(host.server(), '_freevideo_setup', None)
    if server is None or setup is None or not engine_prompt.QUEUE or getattr(server, '_freevideo_later', None) is not None:
        return
    queue, output = engine_prompt.QUEUE[0], Path(host.folders().get_output_directory())

    def pictures():
        return getattr(server, '_freevideo_image_gen', None)

    def installing():
        engine = server.app.get('engine')
        return bool(engine) and engine_install.read(engine)['state'] != 'ready'

    async def send(kind, body, device):
        with written_by(device):
            if kind in ('image', 'compose'):
                if pictures() is None:
                    raise Refusal(dict(phase='failed', error='setup_required', report_id=None, stage='start'))
                from .image_gen.service import refusal as picture_refusal
                if pictures().hands_over():
                    raise NotNow                    # not asked and turned down each time, which would leave a report each time
                try:
                    await asyncio.to_thread(pictures().admit, 'generate' if kind == 'image' else kind, body, True)
                except ValueError as failure:
                    if str(failure) in ('busy', 'busy_video'):
                        raise NotNow from None
                    raise Refusal(picture_refusal(failure)) from None
                return
            if kind == 'video':
                try:
                    await asyncio.to_thread(queue.submit, body)
                except engine_prompt.Refused as refused:
                    if refused.body['error']['type'] != 'duplicate_prompt_id':
                        raise Refusal(refused.body) from None
                return
            begin = getattr(server, '_freevideo_begin_chain', None)
            if begin is None:
                raise Refusal(dict(error='Long videos are not available'))
            try:
                await begin(body)
            except CannotContinue as failure:
                raise Refusal(failure.body) from None
            except (KeyError, ValueError, OSError) as failure:
                raise Refusal(refusal(failure)[0]) from None

    def had(kind, name):
        if kind in ('image', 'compose'):
            return pictures() is not None and pictures().job_of(name)['job'] is not None
        if kind == 'video':
            where = kept_queue.folder(output)
            return (name in queue.rows or name in queue.history or any(row['id'] == name for row in jobs_journal.read(root=output))
                    # taken just before the restart the person asked for: it is put back with the queue
                    or kept_queue.asked(where) and any(row.get('prompt_id') == name for row in kept_queue.read(where)))
        from .comfy_chain import RUNNER as runner
        return runner is not None and any(row.get('request_id') == name for row in list(runner.records.values()))

    untold = set()

    def stands(what):
        """How the download of `what` stands (Watch). One that cannot be told holds up nothing else."""
        try:
            how = None if installing() else standing(what)
            untold.discard(what)
        except (OSError, ValueError) as failure:
            how = None
            if what not in untold and not isinstance(failure, ValueError):
                _LOG.warning('[FreeVideo] Whether something that waits can be made could not be told', exc_info=True)
            untold.add(what)
        return how

    def standing(what):
        root, machine = installation(setup.source)
        kind, model = what
        if kind == 'image':
            return 'here' if pictures() is None else pictures().pack_stands(model)
        if setup.busy:                          # the second step waits for the video in hand: nothing runs then
            # At something else, also at the files that every model needs while this one waits for a model: seen again when that is done.
            return 'running' if setup.follower is not None and what in brought((setup.selection or {}).get('arguments', ())) else None
        lacks = '' if not none_installed(machine) else 'own' if what == OWN else video_needs.least(root, machine)
        if not lacks:
            return 'here' if lacks == '' else None
        state = setup.state
        if state.get('status') == 'failed':
            return 'failed'
        # Found by the check, and installed in a moment (Watch.look), or with something in the way of it.
        found = state.get('action') == 'plan' and state.get('status') == 'complete' and later.wanted(setup.follower)      # else nobody installs it
        if found and what not in brought((setup.selection or {}).get('arguments', ())):     # it brings something else: seen again when that is in
            return 'missing' if (state.get('plan') or {}).get('errors') else None
        return ('failed' if (state.get('plan') or {}).get('errors') else 'running') if found else 'missing'

    async def fetch(what, name):
        kind, model = what
        if kind == 'image':
            await asyncio.to_thread(pictures().pack_action, 'install', model=model)     # reads the models' folders
            return
        from .launcher_settings import extra_model_directories
        root = installation_root(setup.source)
        lacks = 'own' if what == OWN else await asyncio.to_thread(video_needs.least, root)
        if lacks is None:                           # it cannot be told now: the whole one might be more than anybody asked for
            return False
        setup.inspect(dict(root=str(root), extra_libraries=extra_model_directories(), copy=False, sampling_caches=True, later=name,
                           **(dict(only='shared') if lacks == 'shared' else {})))      # the model that is here stays the one in use

    later = Later(output, send, had, lambda what: stands(what) == 'here', changed=lambda: server.send_sync('freevideo.later', {}))
    later.stands, later.fetch = stands, fetch
    server._freevideo_later = later

    def job_of(kind, name):
        return name if kind == 'video' else pictures().job_of(name)['job'] if pictures() is not None else None

    def how(kind, name, job):
        if kind == 'video':
            row = queue.rows.get(name)
            if row is not None:
                return 'making' if row.get('started_at') else 'queued'
            entry = queue.history.get(name)
            if entry is not None:
                if entry['status']['completed']:
                    return 'good'
                what, said = entry['status']['messages'][-1]
                return 'stopped' if what == 'execution_interrupted' else ('bad', said.get('exception_type'))
            job = name
        else:
            job = job_of(kind, name) or job
            if job is None:
                return None
            try:
                state = pictures().status(job) if pictures() is not None else {}
            except ValueError:                      # so long ago that only the list of finished jobs has it
                state = {}
            phase = state.get('phase')
            if phase is not None:
                return dict(complete='good', cancelled='stopped' if pictures().called_off(job) else 'cut', failed=('bad', state.get('error')), queued='queued').get(phase, 'making')
        ended = next((row for row in jobs_journal.read(root=output) if row['id'] == job), {})
        return dict(done='good', cancelled='stopped', failed=('bad', ended.get('failure')), interrupted=('bad', 'interrupted')).get(ended.get('status'))

    def cancel(kind, name):
        if kind == 'video':
            queue.cancel(name)
            return
        job = job_of(kind, name)
        if job is not None:
            pictures().cancel(job)

    def clear(kind, name, job):
        jobs_journal.withdraw([name if kind == 'video' else job_of(kind, name) or job], root=output)
        if kind == 'video':
            queue.forget([name])
            store = getattr(server, '_freevideo_agent', None)
            if store is not None:
                store.forget_adopted([name])

    def in_the_way(row):
        try:
            if disk_space.free_bytes(output) < FREE_BYTES:
                return 'disk'
        except OSError:                             # it was taken out
            return 'disk'
        how = stands(awaits(row))
        if how != 'here':
            return 'busy' if how is None else 'model'
        # A video takes the card from a picture. One the person presses for may; the next of a loop lets the pictures go first.
        return 'queue' if row['kind'] == 'video' and pictures() is not None and pictures().at_work() else None

    loops = later.loops = Loops(output, send, how, cancel, clear, in_the_way, job_of, changed=later.changed)
    loops.leaving = lambda: time.monotonic() - getattr(server, '_freevideo_leaving', -1e9) < kept_queue.LEAVING_SECONDS

    def items():
        return [*loops.shown(), *later.shown()]

    async def names(request):
        value = await engine_prompt.json_body(request)
        found = value.get('ids') if isinstance(value, dict) else None
        return found if isinstance(found, list) and all(isinstance(name, str) for name in found) else []

    def answer(value, status=200):
        return web.json_response(value, status=status, headers={'Cache-Control': 'no-store'})

    def guarded(write):
        def wrap(handler):
            async def wrapped(request):
                refused = engine_prompt.allowed(request, write=write)
                return refused if refused is not None else await handler(request)
            return wrapped
        return wrap

    @server.routes.get('/freevideo/later')
    @guarded(False)
    async def read(request):
        return answer(dict(items=items()))

    @server.routes.get('/freevideo/later/{id}')
    @guarded(False)
    async def one(request):
        name = request.match_info['id']
        loop = loops.asked_for(name)
        found = later.asked_for(name) if loop is None else dict(loop, kind='loop', of=loop['kind'])
        return answer(dict(error='Not here', reason='unknown'), 404) if found is None else answer(found)

    @server.routes.put('/freevideo/later/{id}')
    @guarded(True)
    async def put(request):
        value = await engine_prompt.json_body(request)
        if not isinstance(value, dict):
            return answer(dict(error='Not a request', reason='invalid'), 400)
        try:
            if value.get('kind') == 'loop':
                state = await asyncio.to_thread(loops.put, request.match_info['id'], value.get('of'), value.get('body'), title=value.get('title'),
                                                view=value.get('view'), device=other_device(request), lacks=value.get('lacks'))
                return answer(dict(kept=state != 'removed', state=state, items=items()))
            state = await asyncio.to_thread(later.put, request.match_info['id'], value.get('kind'), value.get('body'), title=value.get('title'),
                                            view=value.get('view'), device=other_device(request), lacks=value.get('lacks'), quiet=value.get('quiet'), agreed=value.get('download') is True and
                                            (value.get('kind') in ('image', 'compose') or device_rights.may_change(request)))
        except Full:
            return answer(dict(error='What waits takes too much room', reason='full'), 409)
        except ValueError:
            return answer(dict(error='Not a request', reason='invalid'), 400)
        except OSError:
            return answer(dict(error='Could not be written down', reason='not_kept'), 507)
        return answer(dict(kept=state == 'waiting', state=state, items=items()))

    @server.routes.post('/freevideo/later/{act}')
    @guarded(True)
    async def act(request):
        may = device_rights.may_change(request)
        if request.match_info['act'] == 'loop':
            value = await engine_prompt.json_body(request)
            if not isinstance(value, dict) or not isinstance(value.get('id'), str) or value.get('how') not in ('after', 'now'):
                return answer(dict(error='Not a request', reason='invalid'), 400)
            ended = await asyncio.to_thread(loops.stop, value['id'], value['how'] == 'now')
            return answer(dict(ids=[value['id']] if ended else [], items=items()))
        work = dict(remove=lambda names: [*(name for name in names if loops.stop(name, True)), *later.remove(names)],
                    restore=lambda names: later.restore(names, may),
                    **{'continue': lambda names: [*loops.go_on(names), *later.go_on(names, may)]}).get(request.match_info['act'])
        if work is None:
            return answer(dict(error='Unknown', reason='invalid'), 404)
        did = await asyncio.to_thread(work, await names(request))
        return answer(dict(ids=did, items=items()))


def after_a_crash(later, jobs, output, goes_on=False, devices=True):
    """What was in the line as FreeVideo ended. The videos where it ended by itself: the person says which go on. The pictures also where
    the person asked for this restart (`goes_on`): then they are made without being asked for again, as the videos are, which
    kept_queue puts back. What was made, or the person had stopped, is not listed; of the others the note that they were cut off
    goes, and what it knows, the report of the crash, stays with them."""
    from . import interrupted_runs, jobs_journal
    from .comfy_library import request_name
    from .image_gen import kept_line
    if jobs is not None and not jobs.owned:
        return                                  # another FreeVideo is making them
    output = Path(output)
    videos = [row for row in kept_queue.read(later.folder.parent) if 'prompt_id' in row]
    if goes_on:                                 # put back by kept_queue; one an earlier crash had listed is there once
        later.drop([row['prompt_id'] for row in videos])
        videos = []
    pictures = kept_line.read(output)
    if videos or pictures:
        interrupted_runs.once(output, time.time())
        known = {row['id']: row for row in jobs_journal.read(root=output)}
        stopped = jobs.stopped_by_person({row['prompt_id'] for row in videos}) if jobs is not None else ()
        found, cut = [], {}

        looped = later.loops.making() if later.loops is not None else ()

        def add(name, job, **row):
            if name in looped:                          # the loop is listed, and makes it again
                if known.get(job, {}).get('status') != 'done':
                    cut[name] = job
                    later.loops.cut_off(name)
            elif known.get(job, {}).get('status') != 'done' and name not in stopped:
                cut[name] = job
                report = known.get(job, {}).get('report')
                found.append(dict(row, id=name, **(dict(report=report) if report else {})))
        for row in videos:
            info = row['extra'].get('extra_pnginfo')
            info = info if isinstance(info, dict) else {}
            view = info.get('freevideo_view')
            try:
                title = request_name(row['prompt'], info.get('workflow'))
            except Exception:  # noqa: BLE001 - it is listed without
                _LOG.warning('[FreeVideo] What to call a video that was in the queue could not be read', exc_info=True)
                title = ''
            add(row['prompt_id'], row['prompt_id'], kind='video', title=title,
                view=view if view in ('create', 'edit') else None, state='left',
                body=dict(prompt=row['prompt'], prompt_id=row['prompt_id'], client_id=row.get('client'), extra_data=row['extra']))
        for row in pictures:
            device = row.get('device') is True
            add(row['id'], row['job'], kind=row['kind'], title=' '.join(str(row['body'].get('prompt') or '').split())[:500], view=None,
                body=row['body'], state='waiting' if goes_on and (devices or not device) else 'left', **(dict(device=True) if device else {}))
        names = [*later.take(found), *(name for name in cut if name in looped)]
        interrupted_runs.listed(output, {cut[name] for name in names})
        jobs_journal.withdraw([cut[name] for name in names], root=output)
        if jobs is not None:
            jobs.forget_adopted(names)
    kept_line.forget(output)                    # with what could not be read, or was not put in its place
    later.settle()                              # that made room, if there was none


async def started(app):
    """What an earlier start left is read before kept_queue.started, which takes the launcher's mark away."""
    from . import host
    server = host.server()
    later = getattr(server, '_freevideo_later', None)
    if later is None:
        return
    try:
        goes_on, devices = kept_queue.asked(later.folder.parent), not app.get('loopback_only')
        await asyncio.to_thread(later.loops.load, goes_on, devices)
        await asyncio.to_thread(later.load, goes_on, devices, True)
        await asyncio.to_thread(after_a_crash, later, getattr(server, '_freevideo_agent', None), host.folders().get_output_directory(), goes_on, devices)
        later.loaded = later.loops.loaded = True        # not before: the pictures these are made from would be cleaned away
    except Exception:  # noqa: BLE001 - FreeVideo opens without them
        _LOG.warning('[FreeVideo] What waited to be made could not be taken up', exc_info=True)


async def begun(app):
    """Nothing goes before kept_queue.started has put the videos back that were in line already."""
    from . import host
    server = host.server()
    later = getattr(server, '_freevideo_later', None)
    if later is not None:
        app['freevideo_later'] = asyncio.gather(Watch(later, server._freevideo_setup, later.stands, later.fetch).run(), later.loops.run())


async def ended(app):
    task = app.get('freevideo_later')
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
