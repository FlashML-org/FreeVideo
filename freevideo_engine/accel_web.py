"""The acceleration page for the web page. Every rule is accel_page's; this only carries what is asked and what it answers.

Each open web page has a Page of its own (the level looked at, undo and the code panel are its own; the saved levels are one
file), on a launcher_accel.Worker as the launcher's window has it. Under /freevideo/accel/v1, with the permissions of
/freevideo/levels (levels.admit):
- GET    ''                       {here, may, places}; no page is made
- GET    /view?page=ID&after=n    {n, view, may, places}: at once, or when there is a view newer than n, at most WAIT seconds
                                  later. It makes a page, so it carries the header of a write: without it any web site could
                                  push out the page a person has open.
- POST   /do {page, name, args, n}    {n, view, value, may, places}; `name` is one of launcher_accel.ACTIONS
- DELETE /page/ID
An error is {error: {code}}. 409 `changed` carries details {n, view}: the level that the action would change is no longer what
the view numbered n showed, and nothing was done. 404 `not_here`: there is no acceleration page on this computer.

Where this computer saves its models is chosen only by who may change the computer (device_rights.may_change): for anyone
else `places` is false, those actions are 403 `this_computer`, and no view names a folder.
"""
import asyncio
import itertools
import logging
import re
import time

from . import accel_use, device_rights, launcher_accel, level_changes, levels
from .accel_sets import not_shown

PREFIX = '/freevideo/accel/v1'
MOST = 8            # pages at once
IDLE = 600.         # seconds after which a page nobody asks about is closed
WAIT = 25.          # and the longest a view is waited for
ANSWER = 30.        # and an action
SHEETS = 64         # views of which a page remembers what each level was
PAGE = re.compile(r'[A-Za-z0-9_-]{1,64}\Z')
# What changes what a level has: the level the page is on, or the one named first. Making a new one covers nothing.
ON_PAGE = {'put', 'take', 'tune', 'adjust', 'undo', 'redo', 'mend', 'use', 'saveThere', 'stop', 'takeBack', 'wearCode', 'takeFromCode', 'addLink', 'dropAdded'}
NAMED = {'rename', 'restoreLevel', 'again', 'remove'}
WRITES = ON_PAGE | NAMED | {'save', 'saveCode', 'wearSet', 'restore', 'restoreAll', 'others'}
PLACES = {'lookPlaces', 'choosePlace', 'saveThere', 'closePlaces'}


def _without_folders(view):
    """The view for who may not choose where models are saved: no disks, not the folder of one that is gone, and no licence as a file here."""
    if view is None:
        return None
    view = dict(view)
    if 'where' in view:
        view['where'] = None
    if view.get('makers'):
        view['makers'] = [row if row['url'].startswith('https://') else dict(row, url='') for row in view['makers']]
    apply = view.get('apply')
    # A name with a separator is a folder too: a disk whose record was rebuilt is named by its path.
    if apply and apply.get('away') and (apply.get('missing') or '/' in apply['away'] or '\\' in apply['away']):
        view['apply'] = dict(apply, away=None)
    return view


def _seen(request, view):
    """What an answer carries of a view, for this request."""
    places = device_rights.may_change(request)
    return dict(view=view if places else _without_folders(view), may=True, places=places)


def _levels(page):
    """{level: what it has, as a name} of everything a page keeps; a level that waits for files has that too."""
    if page is None or page.bench is None:
        return {}
    kept = page.kept
    names = dict({name: None for name in levels.BUILT_IN}, **{row['uid']: row['name'] for row in kept['sets']})
    return {identity: levels.named(identity, [name, page._stack_of(identity), (kept.get('waiting') or {}).get(identity, {}).get('stack')])
            for identity, name in names.items()}


class Tab(launcher_accel.Worker):
    """The Page of one web page, and what that was shown. `told()` is called on the page's thread when there is a new view."""

    def __init__(self, page, ask_facts, numbers, told, making, queued, note=None):
        self.numbers, self.told, self.n, self.shown, self.value = numbers, told, 0, None, None
        self.sheets = {}            # n -> (the level the page was on, {level: name})
        self.turned = 0             # the last n at which an own action put the page on another level
        self.own = []               # (n, level, name): what this web page's own actions made of a level
        self.heard = time.monotonic()
        self.writing = 0            # changes that were asked for and are not answered yet
        self.held = False           # something chosen is no level's yet: it is not known what computer this is
        super().__init__(page, ask_facts, self._drawn, self._value, making, queued, note)

    def _not_there(self, job):
        if job[0] == 'web':
            job[1][3](503, 'unavailable')

    def _drawn(self, view):
        has = self._has()
        n = next(self.numbers)
        self.sheets[n] = getattr(self.page, 'level', None), has
        while len(self.sheets) > SHEETS:
            del self.sheets[next(iter(self.sheets))]
        self.shown, self.n = view, n
        self.told()

    def _value(self, kind, _about, value):
        if kind == 'web':
            self.value = value

    def _has(self):
        try:
            return _levels(self.page)
        except Exception:       # noqa: BLE001 - the page goes on; what cannot be compared counts as changed
            logging.exception('[FreeVideo] The levels of an acceleration page could not be read')
            return {}

    def _mark(self):
        """A level that is another than in the last view gets a new number, also where nothing that is drawn changed."""
        if self.n and self._has() != self.sheets[self.n][1]:
            self._show()
            if self._has() != self.sheets[self.n][1]:
                self._drawn(self.shown)

    def _one(self, job):
        if job[0] == 'web':
            return self._asked_for(*job[1])
        if job[0] != 'poll':
            self._one(('poll', ()))        # what others changed is not this web page's own
        before, on = self._has(), self.page.level
        super()._one(job)
        self._hold()
        self._mark()
        if job[0] != 'poll':
            self._note(before, on)

    def _note(self, before, on):
        """What an own action changed, for the check of the next one that was pressed before its answer came."""
        if self.page.level != on:
            self.turned = self.n
        self.own += [(self.n, level, name) for level, name in self._has().items() if before.get(level) != name]
        del self.own[:-SHEETS]

    def _hold(self):
        # After the action, not during it: once the computer is known, the same action gives the levels what was chosen before.
        self.held = bool(self.early and not self._known() and self.page.checking() == 'reading')

    def settled(self):
        return not (self.held or self.writing) or not self.thread.is_alive()

    def close(self):
        super().close()
        if self.held:           # it is kept once the computer is known, however long that takes until the page would give up as well
            self.until += WAIT

    def _still(self, name, arguments, n):
        """Whether what the action would change is still as the view numbered `n` showed it, or as this web page made it since."""
        on, had = self.sheets.get(n, (None, {}))
        if name == 'restoreAll':        # it changes all of the five
            return all(self._still('restoreLevel', [level], n) for level in levels.BUILT_IN)
        if name == 'others':            # and this one as well, by the one that is looked at
            return self._still('restoreAll', arguments, n) and self._still('put', arguments, n)
        if name in ON_PAGE:
            level = self.page.level
            if level != on and self.turned <= n:        # the level that was shown is gone
                return False
        else:
            level = arguments[0] if name in NAMED and arguments else None
        if not isinstance(level, str):
            return True
        now = self._has().get(level)
        return now == had.get(level, False) or any(made > n and one == level and has == now for made, one, has in self.own)

    def _asked_for(self, name, arguments, n, done):
        try:
            with levels._lock:          # the lock of the other writes of this service
                self._one(('poll', ()))
                if name in WRITES:
                    if self.page.problem:
                        return done(503, 'unavailable')
                    with self.page.sets._lock():        # held by another program for too long: OSError
                        pass
                if not self._still(name, arguments, n):
                    return done(409, 'changed')
                method, first, _ = launcher_accel.ACTIONS[name]
                before, on, self.value = self._has(), self.page.level, None
                super()._one((method, (*first, *arguments), 'web', ''))
                self._hold()
                self._mark()
                self._note(before, on)
            done(200, self.value)
        except OSError as error:
            logging.warning('[FreeVideo] An acceleration level could not be written (%s).', type(error).__name__)
            done(503, 'unavailable')
        except Exception:       # noqa: BLE001 - one action that fails must not end the page
            logging.exception('[FreeVideo] An action from the web page failed: %s', name)
            done(503, 'unavailable')


class Hub:
    """The pages of the open web pages. All but what Tab does runs on the server's loop."""

    def __init__(self, root, page=None, ask_facts=None, making=None, queued=None):
        self.root, self.page, self.ask_facts, self.making, self.queued = root, page, ask_facts, making, queued
        self.tabs, self.waiting, self.reader, self.ended, self.sweeping = {}, {}, None, False, None
        self.left = []              # pages that were closed before what was chosen on them was a level's
        # From the time on, so that a number of a service that was restarted, or of a page that was closed, is never used again.
        self.numbers = itertools.count(int(time.time() * 1000))

    def tab(self, identity):
        tab = self.tabs.get(identity)
        if tab is None:
            while len(self.tabs) >= MOST:
                self.close(min(self.tabs, key=lambda one: self.tabs[one].heard))
            loop = asyncio.get_running_loop()
            folder = self.root
            tab = self.tabs[identity] = Tab(self.page or (lambda: launcher_accel.installed_page(folder())),
                                            lambda say, stop: self._listen(say), self.numbers,
                                            lambda: self._wake(loop, identity), self.making, self.queued,
                                            lambda error: not_shown(folder(), error))
            self._sweep(loop)
        tab.heard = time.monotonic()
        return tab

    def _listen(self, say):
        self.reader = launcher_accel.listen(self.reader, self.root(), say, self.ask_facts)

    def _wake(self, loop, identity):
        def wake():
            for future in self.waiting.pop(identity, ()):
                if not future.done():
                    future.set_result(None)
        try:
            loop.call_soon_threadsafe(wake)
        except RuntimeError:        # the service is gone
            pass

    async def newer(self, identity, tab, after):
        """Wait until the page has a view other than `after`, at most WAIT seconds, or until it is closed."""
        end = time.monotonic() + WAIT
        while self.tabs.get(identity) is tab and (not tab.n or tab.n == after) and time.monotonic() < end:
            future = asyncio.get_running_loop().create_future()
            self.waiting.setdefault(identity, []).append(future)
            if tab.n and tab.n != after:        # it came between the two
                break
            await asyncio.wait([future], timeout=max(0., end - time.monotonic()))

    def close(self, identity):
        tab = self.tabs.pop(identity, None)
        if tab is not None:
            tab.close()             # what was changed last is still kept, by its own thread
            self.left = [one for one in [*self.left, tab] if not one.settled()]
        for future in self.waiting.pop(identity, ()):
            if not future.done():
                future.set_result(None)

    def under_way(self):
        """Whether something chosen on a page is no level's yet (level_changes)."""
        return not all(tab.settled() for tab in [*self.tabs.values(), *self.left])

    def _sweep(self, loop):
        def sweep():
            self.sweeping = None
            for identity, tab in list(self.tabs.items()):
                if time.monotonic() - tab.heard >= IDLE:
                    self.close(identity)
            if self.tabs:
                self._sweep(loop)
        if self.sweeping is None:
            self.sweeping = loop.call_later(min(IDLE, 60.), sweep)

    def end(self):
        """The service is closing: whoever waits is answered now."""
        self.ended = True
        for identity in list(self.tabs):
            self.close(identity)
        if self.sweeping is not None:
            self.sweeping.cancel()
        if self.reader is not None:
            self.reader.stop()


def _queue(server, which):
    """Whether the server's queue holds a video (`which` None) or one that has not begun (1)."""
    queue = getattr(server, 'prompt_queue', None)
    if queue is None:
        return None

    def ask():
        found = queue.get_current_queue()
        return any(found) if which is None else bool(found[which])
    return ask


def register_routes(server, web, root, page=None, ask_facts=None):
    """Nothing is read and no thread is started until a web page asks. `page`, `ask_facts`: stand-ins of a test."""
    hub = Hub(root, page, ask_facts, _queue(server, None), _queue(server, 1))

    def reply(value, status=200):
        return web.json_response(value, status=status, headers={'Cache-Control': 'no-store'})

    def error(status, code, **more):
        return reply(dict(error=dict(code=code, **more)), status)

    async def answered(request, work, write):
        from .agent.jobs import JobError
        from .user_store import StoreError
        try:
            levels.admit(request, write)
            if not accel_use.shown():
                return error(404, 'not_here')
            if hub.ended:
                return error(503, 'unavailable')
            return await work(request)
        except JobError:
            return error(403, 'forbidden')
        except (levels.LevelError, StoreError) as refused:
            return error(refused.status, refused.code)

    # A device that may not change the levels is refused whole by levels.admit, so whoever is answered may.
    async def here(request):
        return reply(dict(here=True, may=True, places=device_rights.may_change(request)))

    async def view(request):
        if request.headers.get(levels.HEADER) != '1':
            return error(403, 'forbidden')
        identity, after = request.query.get('page', ''), request.query.get('after', '0')
        if not PAGE.match(identity) or not re.fullmatch('[0-9]{1,16}', after):
            return error(400, 'invalid_request')
        tab = hub.tab(identity)
        await hub.newer(identity, tab, int(after))
        tab.heard = time.monotonic()
        if not tab.n and (hub.ended or hub.tabs.get(identity) is not tab):
            return error(503, 'unavailable')
        # One that takes longer than an answer may: still being opened, and asked for again with after=0.
        return reply(dict(n=tab.n, **_seen(request, tab.shown or dict(ready=False, failure=None))))

    async def do(request):
        from .user_store import _read_json
        body = await _read_json(request, 64 * 1024)
        if not isinstance(body, dict):
            return error(400, 'invalid_request')
        identity, name, arguments, n = body.get('page'), body.get('name'), body.get('args', []), body.get('n')
        if not isinstance(identity, str) or not PAGE.match(identity) or not isinstance(name, str) or name not in launcher_accel.ACTIONS \
                or not isinstance(arguments, list) or type(n) is not int:
            return error(400, 'invalid_request')
        if name in PLACES and not device_rights.may_change(request):
            return error(403, 'this_computer')
        tab, write = hub.tab(identity), name in WRITES
        tab.writing += write            # a video asked for from here on, by anybody, is made after it (level_changes)
        try:
            await hub.newer(identity, tab, 0)
        except BaseException:
            tab.writing -= write
            raise
        if name == 'check' and tab.shut():       # "Try again" of a page that is not there
            tab.do('check')
            return reply(dict(n=tab.n, value=True, **_seen(request, dict(ready=False, failure=None))))
        if tab.page is None:            # not there yet, or it could not be opened
            tab.writing -= write
            return error(503, 'unavailable')
        loop = asyncio.get_running_loop()
        future = loop.create_future()

        def done(status, value):
            answer = status, value, tab.n, tab.shown

            def tell():
                tab.writing -= write    # on the service's own thread, as it was added
                if not future.done():
                    future.set_result(answer)
            loop.call_soon_threadsafe(tell)
        tab.do('web', name, arguments, n, done)
        await asyncio.wait([future], timeout=ANSWER)
        tab.heard = time.monotonic()
        if not future.done():
            return error(503, 'unavailable')
        status, value, number, shown = future.result()
        if status == 409:
            return error(status, value, details=dict(n=number, view=_seen(request, shown)['view']))
        if status != 200:
            return error(status, value)
        return reply(dict(n=number, value=value, **_seen(request, shown)))

    async def leave(request):
        hub.close(request.match_info['page'])
        return reply(dict(closed=True))

    @server.routes.get(PREFIX)
    async def accel_here(request):
        return await answered(request, here, False)

    @server.routes.get(PREFIX + '/view')
    async def accel_view(request):
        return await answered(request, view, False)

    @server.routes.post(PREFIX + '/do')
    async def accel_do(request):
        return await answered(request, do, True)

    @server.routes.delete(PREFIX + '/page/{page}')
    async def accel_leave(request):
        return await answered(request, leave, True)

    unwatch = level_changes.watch(hub.under_way)
    app = getattr(server, 'app', None)
    if app is not None:
        app.middlewares.append(level_changes.gate(web, root))

        async def closing(_app):
            unwatch()
            hub.end()
        app.on_shutdown.append(closing)
    return hub
