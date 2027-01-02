"""The acceleration page for QML: an object named `accel` with the page's state and one slot for each thing a person can do.

All work is done on one thread of its own, in the order asked; the window never waits. `view` changes when something did, and
`options`, `look` and `code` answer by a signal. What the page draws from it is decided there; there is no text here, only
codes and names (accel_bench, accel_page).
"""
import json
import logging
import queue
import subprocess
import threading
import time

from . import level_changes
from .accel_sets import not_shown, trace
from .portable import unopened

POLL = 1.           # seconds between two looks at a download
FRESH = 60.         # an answer younger than this is not asked for again
AGAIN = 2., 5., 15., 30.    # seconds until a page that could not be made is tried again by itself; the last one from there on
LOOK = 3.           # and at whether a video is being made, which asks ComfyUI


def facts(folder, say, stop, *wanted):
    """Ask the installation's own Python (accel_facts); `say(answer)` for every line it gives. `wanted`: only these of them."""
    from . import processes
    from .model_downloader import installed_python
    python, source, environ = installed_python(folder)
    environ = dict(environ, FREEVIDEO_HOME=str(folder), PYTHONIOENCODING='utf-8')
    process = processes.popen(processes.module_command('freevideo_engine.accel_facts', *wanted, python=python, source=source),
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=environ, cwd=str(folder))
    stop.append(lambda: processes.end(process))
    seen = told = False
    with process.stdout as lines:
        for line in lines:
            try:
                answer = json.loads(line)
            except ValueError:
                continue
            seen, told = seen or 'machine' in answer, told or 'estimate' in answer
            say(answer)
    process.wait()
    if not seen:
        say(dict(machine=None, error='NoAnswer'))
    if not told and (not wanted or 'estimate' in wanted):
        say(dict(estimate=None, error='NoAnswer'))


class Reader:
    """Asks an installation about its computer once; whoever listens hears all of it, also what was said before. `quietly`: it
    begins when no video is being made, unless somebody listens."""

    def __init__(self, folder, ask, quietly=None):
        self.folder, self.ask, self.quietly = folder, ask, quietly
        self.lines, self.ears, self.stops, self.over, self.ended = [], [], [], None, False
        self.lock, self.now = threading.Lock(), threading.Event()
        threading.Thread(target=self._run, name='freevideo-acceleration-facts', daemon=True).start()

    def _run(self):
        while self.quietly is not None and not self.now.is_set() and self._making():
            self.now.wait(LOOK)
        try:
            if not self.ended:
                self.ask(self._say, self)
        except Exception as error:      # noqa: BLE001
            logging.exception('[FreeVideo] The installation could not be asked what acceleration it has')
            self._say(dict(machine=None, error=type(error).__name__))
        self.over = time.monotonic()

    def append(self, stop):
        """A way to end what was started for the answer; at once when nobody waits for it any more."""
        self.stops.append(stop)
        if self.ended:
            self._end(stop)

    @staticmethod
    def _end(stop):
        try:
            stop()
        except OSError:
            pass

    def _making(self):
        try:
            return bool(self.quietly())
        except Exception:               # noqa: BLE001 - not known is not busy
            return False

    def _say(self, answer):
        with self.lock:
            self.lines.append(answer)
            for ear in self.ears:
                ear(answer)

    def hear(self, ear):
        self.now.set()
        with self.lock:
            for answer in self.lines:
                ear(answer)
            self.ears.append(ear)

    def answered(self):
        return any(answer.get('machine') for answer in self.lines)

    def stop(self):
        self.ended = True
        self.now.set()
        for stop in list(self.stops):
            self._end(stop)


def installed_page(folder):
    """The page of an installation: its queue of downloads and what it keeps."""
    from . import __version__, beside_places, disk_space, fast_pack, model_downloader
    from .accel_link import Links, base as takes_loras, loras
    from .accel_page import Page
    from .comfy_bridge import engine_model_root
    from .model_providers import default_providers
    from .model_routes import keep_running
    from .model_store import Store
    from .schemes import read

    def words(english, chinese, **more):
        from .desktop_runtime import launcher_root
        from .i18n import interface_language, tr
        from .launcher_settings import Store as Settings, default_language
        return tr(english, chinese, interface_language(Settings(launcher_root()).read().get('language'), default_language), more)

    base = engine_model_root(environ=dict(FREEVIDEO_HOME=str(folder)))
    store = Store(folder, default_providers(base, folder))
    from .chosen_video_model import current
    data, family = read.load(), current(folder)
    page = Page(folder, queue=store, version=__version__, data=data, links=Links(folder, store, lambda: loras(folder)) if takes_loras(data) else None,
                wake=lambda: model_downloader.ensure_running(folder, base),
                keep=lambda rows: keep_running(store, base, rows),
                # The least any download leaves free; one that leaves more says so itself.
                room=lambda: disk_space.free_bytes(base) - fast_pack.RESERVE, places=beside_places.Places(folder), words=words)
    if family != read.OWN:
        page.turn(family)
    return page


# What is only shown. Once the page is closed nobody looks at it, and it is not worked out any more.
SHOWN = {'options', 'look', 'code', 'look_link', 'look_file', 'look_places', 'read_code', 'check', 'poll'}
WRITTEN = {'act', 'mend', 'others', 'restore_level', 'restore_all', 'use', 'restore', 'remove', 'save', 'wear_code', 'wear_set', 'save_code', 'take_from_code', 'take_back', 'drop_added'}    # that write a level
CHANGES = {'act', 'mend', 'others', 'wear', 'wear_set', 'restore_level', 'restore_all'}       # of what is on: its names are shown before anything that takes a while
LEAVE = 5.0          # seconds a closed page has for the changes made last


def listen(last, folder, say, ask_facts=None):
    """What the installation says, to `say`: what `last` (a Reader, or None) heard at once, and asked again unless that was just
    now. The reader that is listened to."""
    if last is not None and last.folder == folder and (last.over is None or last.answered()):
        last.hear(say)
        if last.over is None or time.monotonic() - last.over < FRESH:
            return last
    reader = Reader(folder, ask_facts or (lambda tell, stop: facts(folder, tell, stop)))
    reader.hear(say)
    return reader


# Everything a person can do on the page, by the one name the launcher's window and the web page call it: (the Page method, what
# that is given first, the kind of the answer or None where nothing is answered).
ACTIONS = dict(
    options=('options', (), 'options'), look=('look', (), 'look'), put=('act', ('put',), None), take=('act', ('take',), None),
    tune=('act', ('tune',), None), adjust=('act', ('adjust',), None), undo=('act', ('undo',), None), mend=('mend', (), None), redo=('act', ('redo',), None),
    wear=('wear', (), None), save=('save', (), None), rename=('rename', (), None), restoreLevel=('restore_level', (), None), restoreAll=('restore_all', (), None),
    again=('again', (), None), remove=('remove', (), None), restore=('restore', (), None), setAsk=('ask', (), None),
    hinted=('hinted', (), None), use=('use', (), 'use'), makeCode=('code', (), 'code'), readCode=('read_code', (), None),
    tryCode=('try_code', (), None), tickCode=('tick_code', (), None), wearCode=('wear_code', (), None), wearSet=('wear_set', (), None),
    saveCode=('save_code', (), None), takeFromCode=('take_from_code', (), None), closeCode=('close_code', (), None),
    lookLink=('look_link', (), None), addLink=('add_link', (), 'link'), dropAdded=('drop_added', (), None),
    closeLink=('close_link', (), None), check=('check', (), None), lookPlaces=('look_places', (), None),
    choosePlace=('choose_place', (), None), saveThere=('save_there', (), 'use'), closePlaces=('close_places', (), None),
    pause=('pause', (), None), stop=('stop', (), None), takeBack=('take_back', (), None), lostTold=('lost_told', (), None),
    chooseLink=('choose_link', (), None), others=('others', (), None))
ABOUT = dict(options=1, look=2, code=1)         # how many of the first arguments say what an answer is about


class Worker:
    """One thread that owns a Page. `changed(view)`, `answered(kind, about, value)` are called on it."""

    def __init__(self, page, ask_facts, changed, answered, making=None, queued=None, note=None):
        self.make_page, self.ask_facts, self.changed, self.answered = page, ask_facts, changed, answered
        self.making = making            # whether a video is being made now
        self.queued = queued            # whether others wait behind it
        self.page, self.jobs, self.stops, self.last, self.ended, self.until = None, queue.Queue(), [], None, False, None
        self.sent, self.acts = 0, 0    # changes asked for on the page, and those that `view` has
        self.telling, self.full, self.whole = threading.Lock(), None, True
        self.places, self.listed = {}, (None, {})     # which of its places a list is for; what the lists were made of, and they
        self.failure = None             # why the page cannot be shown now
        self.note = note                # accel_sets.not_shown of the installation: what a report says of it
        self.telling_marks, self.under_way, self.marked = threading.Lock(), 0, False
        self.early = False              # something was changed before it was known what computer this is; it is kept once that is known
        self.thread = threading.Thread(target=self._run, name='freevideo-acceleration', daemon=True)
        self.thread.start()

    mark = None             # the launcher's: that a change is under way, for the service, which is another program (level_changes)
    names_after = .08       # seconds the times, files and disks may take before the names go ahead of them

    def do(self, name, *arguments):
        self.sent += name in CHANGES
        self._begin(name)
        self.jobs.put((name, arguments))

    def _begin(self, name):
        if self.mark is not None and name in WRITTEN:
            with self.telling_marks:
                self.under_way += 1
                self.mark.begin()

    def _done(self, name):
        """The mark is taken away once nothing is under way; what was chosen before the computer was known is, until it is."""
        if self.mark is None:
            return
        with self.telling_marks:
            self.under_way -= name in WRITTEN
            held = self.early and not self._known() and self.page.checking() == 'reading'
            self.marked = self.marked or name in WRITTEN
            if self.marked and not self.under_way and not held:
                self.marked = False
                self.mark.end()

    def ask(self, kind, about, name, *arguments):
        self.sent += name in CHANGES
        self._begin(name)
        self.jobs.put((name, arguments, kind, about))

    def close(self):
        """No more is shown. What was changed until now is still kept, by the thread itself; `join` waits for that."""
        self.until = time.monotonic() + LEAVE
        self.ended = True
        self.jobs.put(None)

    def join(self):
        if self.until is not None:
            self.thread.join(max(0.0, self.until - time.monotonic()))

    def _run(self):
        try:
            self._work()
        finally:
            if self.mark is not None:
                self.mark.end()
            for stop in list(self.stops):
                try:
                    stop()
                except OSError:
                    pass

    def _work(self):
        if not self._open():
            return
        last = False                    # everything asked for before the page was closed is done
        while not last or self.early and not self._known():
            try:
                job = self.jobs.get(timeout=max(0.0, self.until - time.monotonic()) if self.ended else POLL)
            except queue.Empty:
                if self.ended:
                    return
                job = ('poll', ())
            if job is None:
                last = True
            elif job[0] == 'check' and self.shut() and not self.ended:      # asked for on a page that cannot be drawn
                if not self._open(asked=True):
                    return
            elif not self.ended or job[0] not in SHOWN:
                self._one(job)

    def _open(self, asked=False):
        """Make the page and show it; False when it was closed before there was one. One that cannot be made says so, and is tried
        again: by itself after a while, as a file may only have been held for a moment, and at once when that is asked for."""
        waits = 0
        while True:
            if asked:
                self._say(dict(ready=False, failure=None))
            try:
                self.page = self.make_page()
                break
            except Exception as error:      # noqa: BLE001 - the page says it cannot be opened; the launcher goes on
                if self.ended:
                    return False
                self._failed(error, 'opened')
            asked = self._waited(AGAIN[min(waits, len(AGAIN) - 1)])
            if asked is None:
                return False
            waits += 1
        self.page.later = self._later
        if self.ended and self.jobs.qsize() <= 1:       # closed again already, and nothing was changed
            return False
        self._ask()
        self._show()
        return True

    def _waited(self, seconds):
        """Whether another try was asked for (`check`) before the seconds were over; None: the page was closed. There is no page that
        could do anything else that is asked."""
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            try:
                job = self.jobs.get(timeout=left)
            except queue.Empty:
                break
            if job is None:
                return None
            if job[0] == 'check':
                return True
            self.acts += job[0] in CHANGES
            self._done(job[0])
            self._not_there(job)
        return False

    def _not_there(self, job):
        """Answer what was asked while there is no page."""
        if len(job) > 2 and not self.ended:
            self.answered(job[2], job[3], None)

    def shut(self):
        """Whether nothing can be shown."""
        return self.page is None or self.failure is not None and self.full is None

    def _failed(self, error, what):
        """The page cannot be shown: that is said, with why for a report. What was drawn before stays as it is; it is drawn again as
        soon as it can be. The log has it once, however often it is tried."""
        from . import accel_sets
        why = accel_sets.trace(error)
        if why != self.failure:
            logging.error('[FreeVideo] The acceleration page could not be %s', what, exc_info=error)
            self.failure = why
            self._jot(error)
        if self.full is None or what == 'opened':
            self._say(dict(ready=False, failure=why['error'], at=why['at']))

    def _jot(self, error):
        try:
            if self.note is not None:
                self.note(error)
        except Exception:               # noqa: BLE001 - a note that cannot be written changes nothing
            logging.debug('[FreeVideo] It could not be noted that the acceleration page was not shown', exc_info=True)

    def _say(self, view):
        said = json.dumps(view, sort_keys=True)
        with self.telling:
            self.whole = True
            if said != self.last:
                self.last, self.full = said, view if view.get('ready') else None
                if not self.ended:
                    self.changed(view)

    def _known(self):
        return getattr(self.page, 'known', True) or getattr(self.page, 'unread', False)

    def _later(self, work, name):
        threading.Thread(target=lambda: self.ask(name, '', name, work()), name='freevideo-acceleration-link', daemon=True).start()

    def _one(self, job):
        name, arguments, *asked = job
        early = not self._known()
        if name == 'options' and len(arguments) > 2:
            self.places[arguments[0]] = arguments[2]
        try:
            value = getattr(self.page, name)(*arguments)
        except Exception:               # noqa: BLE001 - one action that fails must not end the page
            logging.exception('[FreeVideo] An action of the acceleration page failed: %s', name)
            value = None
            if name != 'poll':
                self.page.failed()
        self.acts += name in CHANGES
        self.early = self.early or bool(early and value) and name not in SHOWN | {'fact', 'wear'}
        self._done(name)
        if name == 'check':
            self._ask()
        if name == 'poll' and self.making is not None and time.monotonic() - self.looked >= LOOK:
            self.looked = time.monotonic()
            busy = self._asked(self.making)
            behind = busy and self._asked(self.queued)
            value, self.busy, self.behind = value or (busy, behind) != (self.busy, self.behind), busy, behind
        if (name != 'poll' or value or self.failure is not None) and (self.jobs.empty() or asked):      # while a slider moves, only the last change is drawn
            self._show(name in CHANGES)
        if asked and not self.ended:
            self.answered(asked[0], asked[1], value)

    busy, behind, looked = False, False, -LOOK

    @staticmethod
    def _asked(question):
        try:
            return bool(question and question())
        except Exception:               # noqa: BLE001 - not known is not busy
            return False

    def _names(self):
        try:
            return self.page.names() if hasattr(self.page, 'names') else None
        except Exception:               # noqa: BLE001 - then they come with the rest
            logging.exception('[FreeVideo] The names of the acceleration page could not be read')
            return None

    def _soon(self, names):
        """The rest takes a while: what is on is said now."""
        with self.telling:
            if not (self.whole or self.ended or self.full is None):
                self.last = None
                self.changed(dict(self.full, acts=self.acts, **names))

    def _show(self, change=False):
        if self.ended:                  # nobody is left to be told
            return
        names = self._names() if change else None
        self.whole, soon = False, threading.Timer(self.names_after, self._soon, (names,)) if names else None
        if soon is not None:
            soon.daemon = True
            soon.start()
        try:
            self._show_all()
        finally:
            if soon is not None:
                soon.cancel()

    def _show_all(self):
        try:
            view = self.page.view()
            view = dict(view, acts=self.acts, making=self.busy, queued=self.behind, lists=self._lists(view))
        except Exception as error:      # noqa: BLE001
            return self._failed(error, 'drawn')
        self._say(view)
        if self.failure is not None or not self.shown_once:
            self.failure, self.shown_once = None, True
            self._jot(None)

    shown_once = False

    def _lists(self, view):
        """The choices of every kind, that go with this very view: they are drawn together. How far a download is changes none of
        them, so they are not made anew every second of one."""
        if not view.get('ready') or 'groups' not in view:
            return {}
        of = json.dumps([[dict(row, bytes=row.get('bytes', 0) > 0) for row in view['layers']], (view.get('loading') or {}).get('state'), self.places,
                         {name: view.get(name) for name in ('groups', 'estimate', 'ask', 'known', 'added', 'lost', 'checking', 'measured')}], sort_keys=True)
        if of != self.listed[0]:
            self.listed = of, {group['slots'][0]: self._list(group['slots'][0]) for group in view['groups']}
        return self.listed[1]

    def _list(self, slot):
        try:
            return self.page.options(slot, False, self.places.get(slot, [])) or []
        except Exception:               # noqa: BLE001 - one list that fails leaves the others
            logging.exception('[FreeVideo] The choices of the acceleration page could not be made: %s', slot)
            return []

    def _ask(self):
        threading.Thread(target=self._facts, name='freevideo-acceleration-ask', daemon=True).start()

    def _facts(self):
        try:
            self.ask_facts(lambda answer: self.do('fact', answer), self.stops)
        except Exception as error:      # noqa: BLE001
            logging.exception('[FreeVideo] The installation could not be asked what acceleration it has')
            self.do('fact', dict(machine=None, error=type(error).__name__))


def ask_file(title, kind):
    """The path of a file the person chooses, '' for none."""
    from PySide6.QtWidgets import QFileDialog
    return QFileDialog.getOpenFileName(None, title, '', '%s (*.safetensors)' % kind)[0]


def ask_folder(title):
    """The path of a folder the person chooses, '' for none."""
    from PySide6.QtWidgets import QFileDialog
    return QFileDialog.getExistingDirectory(None, title, '', QFileDialog.ShowDirsOnly)


def create(parent, folder, page=None, ask_facts=None, making=None, queued=None, ask_file=ask_file, ask_folder=ask_folder):
    """The object for `setContextProperty('accel', …)`. `folder()`: the engine folder of the selected installation."""
    from PySide6.QtCore import Property, QObject, Signal, Slot

    class Acceleration(QObject):
        changed = Signal()
        optionsReady = Signal(str, 'QVariantList')
        lookReady = Signal(str, str, 'QVariantMap')
        codeReady = Signal(str, 'QVariantMap')
        linkAdded = Signal(str)
        refused = Signal()          # the stack was not taken into use
        arrived = Signal('QVariant')
        answer = Signal(str, 'QVariant', 'QVariant')

        def __init__(self):
            super().__init__(parent)
            self.value, self.worker, self.reader, self.leaving = dict(ready=False, failure=None), None, None, []
            self.arrived.connect(self._take)            # sent on the worker's thread, received on the window's
            self.answer.connect(self._answer)

        # --- what is bound -------------------------------------------------------------------------------------
        @Property('QVariantMap', notify=changed)
        def view(self):
            return self.value

        def _take(self, value):
            self.value = value
            self.changed.emit()

        def _answer(self, kind, about, value):
            if kind == 'options':
                self.optionsReady.emit(about, value or [])
            elif kind == 'look':
                self.lookReady.emit(about[0], about[1], value or {})
            elif kind == 'code':
                self.codeReady.emit(about, value or {})
            elif kind in ('link', 'file_placed') and value:
                self.linkAdded.emit(value)
            elif kind == 'use' and not value:
                self.refused.emit()

        @Slot(result=int)
        def asked(self):
            """How many changes were asked for: `view.acts` says how many of them it has."""
            return self.worker.sent if self.worker is not None else 0

        def do(self, name, *arguments):
            if self.worker is not None:
                self.worker.do(name, *(_plain(value) for value in arguments))

        def ask(self, kind, about, name, *arguments):
            if self.worker is not None:
                self.worker.ask(kind, about, name, *(_plain(value) for value in arguments))

        def run(self, name, *arguments):
            method, first, kind = ACTIONS[name]
            if kind is None:
                return self.do(method, *first, *arguments)
            told = ABOUT.get(kind, 0)
            self.ask(kind, arguments[0] if told == 1 else list(arguments[:told]) if told else '', method, *first, *arguments)

        # --- the page comes and goes ----------------------------------------------------------------------------
        def _listen(self, where, say):
            self.reader = listen(self.reader, where, say, ask_facts)

        @Slot()
        def prepare(self):
            """The launcher is idle: the computer is looked at now, so that the page has it when it is opened."""
            if self.worker is None and self.reader is None:
                try:
                    where = folder()
                except ValueError:
                    return
                if unopened(where):
                    return              # asked, it would write its first record: that is for a page somebody opened
                self.reader = Reader(where, ask_facts or (lambda tell, stop: facts(where, tell, stop)), quietly=making or (lambda: False))

        @Slot()
        def check(self):
            """The computer could not be looked at: once more."""
            self.run('check')

        @Slot()
        def reopen(self):
            """The page could not be opened, or takes too long to: once more, from the start."""
            self.close()
            self.open()

        @Slot()
        def end(self):
            """The window ends, once what was changed last is kept."""
            self.close()
            for worker in self.leaving:
                worker.join()
            if self.reader is not None:
                self.reader.stop()

        @Slot()
        def open(self):
            """The page is shown: its installation is read once, and again after `close`."""
            if self.worker is None:
                try:
                    where = folder()
                except ValueError:          # no installation is chosen yet
                    self._take(dict(ready=False, failure='NoInstallation'))
                    return
                except Exception as error:  # noqa: BLE001 - such as a disk that does not answer
                    logging.exception('[FreeVideo] The folder of the acceleration page could not be found')
                    self._take(dict(ready=False, failure=trace(error)['error'], at=trace(error)['at']))
                    return
                self.worker = Worker(page or (lambda: installed_page(where)),
                                     lambda say, stop: self._listen(where, say),
                                     self.arrived.emit, self.answer.emit, making, queued, lambda error: not_shown(where, error))
                self.worker.mark = level_changes.Mark(where)

        @Slot()
        def close(self):
            """Another installation was chosen, or the window ends."""
            if self.worker is not None:
                self.worker.close()
                self.leaving = [worker for worker in self.leaving if worker.thread.is_alive()] + [self.worker]
                self.worker = None
                self._take(dict(ready=False, failure=None))

        # --- the stack -----------------------------------------------------------------------------------------
        @Slot(str)
        @Slot(str, bool)
        @Slot(str, bool, 'QVariantList')
        def options(self, slot, planned=False, places=()):
            self.run('options', slot, planned, places)

        @Slot(str, str)
        @Slot(str, str, 'QVariantList')
        def look(self, slot, identity, places=()):
            self.run('look', slot, identity, places)

        @Slot(str, str)
        @Slot(str, str, 'QVariantList')
        def put(self, slot, identity, places=()):
            self.run('put', slot, identity, places)

        @Slot(str, str)
        def take(self, slot, identity):
            self.run('take', slot, identity)

        @Slot(str, str, str, 'QVariant')
        def tune(self, slot, identity, name, value):
            self.run('tune', slot, identity, name, value)

        @Slot()
        def undo(self):
            self.run('undo')

        @Slot()
        def redo(self):
            self.run('redo')

        # --- sets ----------------------------------------------------------------------------------------------
        @Slot(str)
        def wear(self, uid):
            self.run('wear', uid)

        @Slot(str)
        def save(self, name):
            self.run('save', name)

        @Slot(str, str)
        def rename(self, uid, name):
            self.run('rename', uid, name)

        @Slot(str)
        def restoreLevel(self, uid):
            """One of the five as we made it."""
            self.run('restoreLevel', uid)

        @Slot(str)
        def again(self, uid):
            """One that was turned off after failures."""
            self.run('again', uid)

        @Slot(str)
        def remove(self, uid):
            self.run('remove', uid)

        @Slot()
        def restore(self):
            self.run('restore')

        @Slot(float, str, float)
        def setAsk(self, seconds, ratio, pixels):
            self.run('setAsk', seconds, ratio, pixels)

        # --- a code --------------------------------------------------------------------------------------------
        @Slot(str, bool)
        def makeCode(self, uid, with_name):
            """codeReady(uid, {text, left_out}); an empty uid is the stack on the page. Copying it is the page's to do."""
            self.run('makeCode', uid, with_name)

        @Slot(str)
        def readCode(self, text):
            self.run('readCode', text)

        @Slot(str)
        def tryCode(self, text):
            self.run('tryCode', text)

        @Slot(int, bool)
        def tickCode(self, index, on):
            self.run('tickCode', index, on)

        @Slot()
        def wearCode(self):
            self.run('wearCode')

        @Slot(str, str, str)
        def wearSet(self, plugin, code, name):
            """A set of a plugin, as a level of one's own."""
            self.run('wearSet', plugin, code, name)

        @Slot()
        def saveCode(self):
            self.run('saveCode')

        @Slot(int)
        def takeFromCode(self, index):
            self.run('takeFromCode', index)

        @Slot()
        def closeCode(self):
            self.run('closeCode')

        # --- a link --------------------------------------------------------------------------------------------
        @Slot(str)
        def lookLink(self, address):
            self.run('lookLink', address)

        @Slot(str, str)
        @Slot(str, str, bool)
        def pickFile(self, title, kind, again=False):
            """A LoRA file of this computer, looked at as a link is. `again`: for one of the stack whose file is gone."""
            path = ask_file(title, kind)
            if path:
                self.do('look_file', path, again)

        @Slot(str)
        def chooseLink(self, file):
            self.run('chooseLink', file)

        @Slot()
        def addLink(self):
            self.run('addLink')

        @Slot(str)
        def dropAdded(self, identity):
            self.run('dropAdded', identity)

        @Slot()
        def closeLink(self):
            self.run('closeLink')

        # --- using it -----------------------------------------------------------------------------------------
        @Slot()
        def use(self):
            self.run('use')

        @Slot()
        def mend(self):
            """Only what cannot be used here is changed for what can; the level's own default where nothing of its kind can."""
            self.run('mend')

        @Slot(str)
        def turnOn(self, plugin):
            """The plugin that brings a piece of the level is off."""
            self.do('turn_on', plugin)

        # --- where new models are saved -------------------------------------------------------------------------
        @Slot()
        def lookPlaces(self):
            """The disks and how much is free on each; again while they are shown."""
            self.run('lookPlaces')

        @Slot(str)
        def choosePlace(self, path):
            self.run('choosePlace', path)

        @Slot(str)
        def otherPlace(self, title):
            """A folder the person chooses in the system's window."""
            path = ask_folder(title)
            if path:
                self.do('other_place', path)

        @Slot()
        def saveThere(self):
            """New models are saved in the chosen place from now on, and the download begins."""
            self.run('saveThere')

        @Slot()
        def closePlaces(self):
            self.run('closePlaces')

        @Slot(str, str, 'QVariantMap')
        def adjust(self, slot, identity, values):
            self.run('adjust', slot, identity, dict(values))

        @Slot()
        def hinted(self):
            self.run('hinted')

        @Slot()
        def lostTold(self):
            self.run('lostTold')

        @Slot()
        def takeBack(self):
            self.run('takeBack')

        @Slot()
        @Slot(str)
        def others(self, kind=''):
            self.run('others', *([kind] if kind else []))

        @Slot()
        def pause(self):
            self.run('pause')

        @Slot()
        def stop(self):
            self.run('stop')

    return Acceleration()


def _plain(value):
    """What QML hands over as a Python value: an array arrives as a QJSValue."""
    if hasattr(value, 'toVariant'):
        value = value.toVariant()
    return list(value) if isinstance(value, tuple) else value
