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

POLL = 1.           # seconds between two looks at a download
FRESH = 60.         # an answer younger than this is not asked for again
LOOK = 3.           # and at whether a video is being made, which asks ComfyUI


def facts(folder, say, stop, *wanted):
    """Ask the installation's own Python (accel_facts); `say(answer)` for every line it gives. `wanted`: only these of them."""
    from . import processes
    from .model_downloader import installed_python
    python, source, environ = installed_python(folder)
    environ = dict(environ, FREEVIDEO_HOME=str(folder), PYTHONIOENCODING='utf-8')
    process = processes.popen(processes.module_command('freevideo_engine.accel_facts', *wanted, python=python, source=source),
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=environ, cwd=str(folder),
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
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

    base = engine_model_root(environ=dict(FREEVIDEO_HOME=str(folder)))
    store = Store(folder, default_providers(base, folder))
    data = read.load()
    return Page(folder, queue=store, version=__version__, data=data, links=Links(folder, store, lambda: loras(folder)) if takes_loras(data) else None,
                wake=lambda: model_downloader.ensure_running(folder, base),
                keep=lambda rows: keep_running(store, base, rows),
                # The least any download leaves free; one that leaves more says so itself.
                room=lambda: disk_space.free_bytes(base) - fast_pack.RESERVE, places=beside_places.Places(folder))


class Worker:
    """One thread that owns a Page. `changed(view)`, `answered(kind, about, value)` are called on it."""

    def __init__(self, page, ask_facts, changed, answered, making=None, queued=None):
        self.make_page, self.ask_facts, self.changed, self.answered = page, ask_facts, changed, answered
        self.making = making            # whether a video is being made now
        self.queued = queued            # whether others wait behind it
        self.page, self.jobs, self.stops, self.last, self.ended = None, queue.Queue(), [], None, False
        self.thread = threading.Thread(target=self._run, name='freevideo-acceleration', daemon=True)
        self.thread.start()

    def do(self, name, *arguments):
        self.jobs.put((name, arguments))

    def ask(self, kind, about, name, *arguments):
        self.jobs.put((name, arguments, kind, about))

    def close(self):
        self.ended = True
        self.jobs.put(None)
        for stop in self.stops:
            try:
                stop()
            except OSError:
                pass

    def _run(self):
        try:
            self.page = self.make_page()
        except Exception as error:      # noqa: BLE001 - the page says it cannot be opened; the launcher goes on
            logging.exception('[FreeVideo] The acceleration page could not be opened')
            self.changed(dict(ready=False, failure=type(error).__name__))
            return
        self.page.later = self._later
        self._ask()
        self._show()
        while not self.ended:
            try:
                job = self.jobs.get(timeout=POLL)
            except queue.Empty:
                job = ('poll', ())
            if job is None:
                return
            self._one(job)

    def _later(self, work, name):
        threading.Thread(target=lambda: self.ask(name, '', name, work()), name='freevideo-acceleration-link', daemon=True).start()

    def _one(self, job):
        name, arguments, *asked = job
        try:
            value = getattr(self.page, name)(*arguments)
        except Exception:               # noqa: BLE001 - one action that fails must not end the page
            logging.exception('[FreeVideo] An action of the acceleration page failed: %s', name)
            value = None
            if name != 'poll':
                self.page.failed()
        if name == 'check':
            self._ask()
        if name == 'poll' and self.making is not None and time.monotonic() - self.looked >= LOOK:
            self.looked = time.monotonic()
            busy = self._asked(self.making)
            behind = busy and self._asked(self.queued)
            value, self.busy, self.behind = value or (busy, behind) != (self.busy, self.behind), busy, behind
        if (name != 'poll' or value) and (self.jobs.empty() or asked):      # while a slider moves, only the last change is drawn
            self._show()
        if asked:
            self.answered(asked[0], asked[1], value)

    busy, behind, looked = False, False, -LOOK

    @staticmethod
    def _asked(question):
        try:
            return bool(question and question())
        except Exception:               # noqa: BLE001 - not known is not busy
            return False

    def _show(self):
        try:
            view = dict(self.page.view(), making=self.busy, queued=self.behind)
        except Exception as error:      # noqa: BLE001
            logging.exception('[FreeVideo] The acceleration page could not be drawn')
            view = dict(ready=False, failure=type(error).__name__)
        said = json.dumps(view, sort_keys=True)
        if said != self.last:
            self.last = said
            if not self.ended:          # the window is closing: nobody is left to be told
                self.changed(view)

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
            self.value, self.worker, self.reader = dict(ready=False, failure=None), None, None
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

        def do(self, name, *arguments):
            if self.worker is not None:
                self.worker.do(name, *(_plain(value) for value in arguments))

        def ask(self, kind, about, name, *arguments):
            if self.worker is not None:
                self.worker.ask(kind, about, name, *(_plain(value) for value in arguments))

        # --- the page comes and goes ----------------------------------------------------------------------------
        def _listen(self, where, say):
            """What the installation says, to `say`: what it said last at once, and asked again unless that was just now."""
            last = self.reader if self.reader is not None and self.reader.folder == where else None
            if last is not None and (last.over is None or last.answered()):
                last.hear(say)
                if last.over is None or time.monotonic() - last.over < FRESH:
                    return
            self.reader = Reader(where, ask_facts or (lambda tell, stop: facts(where, tell, stop)))
            self.reader.hear(say)

        @Slot()
        def prepare(self):
            """The launcher is idle: the computer is looked at now, so that the page has it when it is opened."""
            if self.worker is None and self.reader is None:
                try:
                    where = folder()
                except ValueError:
                    return
                self.reader = Reader(where, ask_facts or (lambda tell, stop: facts(where, tell, stop)), quietly=making or (lambda: False))

        @Slot()
        def check(self):
            """The computer could not be looked at: once more."""
            self.do('check')

        @Slot()
        def end(self):
            """The window ends."""
            self.close()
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
                self.worker = Worker(page or (lambda: installed_page(where)),
                                     lambda say, stop: self._listen(where, say),
                                     self.arrived.emit, self.answer.emit, making, queued)

        @Slot()
        def close(self):
            """Another installation was chosen, or the window ends."""
            if self.worker is not None:
                self.worker.close()
                self.worker = None
                self._take(dict(ready=False, failure=None))

        # --- the stack -----------------------------------------------------------------------------------------
        @Slot(str)
        @Slot(str, bool)
        @Slot(str, bool, 'QVariantList')
        def options(self, slot, planned=False, places=()):
            self.ask('options', slot, 'options', slot, planned, places)

        @Slot(str, str)
        @Slot(str, str, 'QVariantList')
        def look(self, slot, identity, places=()):
            self.ask('look', [slot, identity], 'look', slot, identity, places)

        @Slot(str, str)
        @Slot(str, str, 'QVariantList')
        def put(self, slot, identity, places=()):
            self.do('act', 'put', slot, identity, places)

        @Slot(str, str)
        def take(self, slot, identity):
            self.do('act', 'take', slot, identity)

        @Slot(str, str, str, 'QVariant')
        def tune(self, slot, identity, name, value):
            self.do('act', 'tune', slot, identity, name, value)

        @Slot()
        def undo(self):
            self.do('act', 'undo')

        @Slot()
        def redo(self):
            self.do('act', 'redo')

        # --- sets ----------------------------------------------------------------------------------------------
        @Slot(str)
        def wear(self, uid):
            self.do('wear', uid)

        @Slot(str)
        def save(self, name):
            self.do('save', name)

        @Slot(str, str)
        def rename(self, uid, name):
            self.do('rename', uid, name)

        @Slot(str)
        def update(self, uid):
            self.do('renew', uid)

        @Slot(str)
        def remove(self, uid):
            self.do('remove', uid)

        @Slot()
        def restore(self):
            self.do('restore')

        @Slot(float, str, float)
        def setAsk(self, seconds, ratio, pixels):
            self.do('ask', seconds, ratio, pixels)

        # --- a code --------------------------------------------------------------------------------------------
        @Slot(str, bool)
        def makeCode(self, uid, with_name):
            """codeReady(uid, {text, left_out}); an empty uid is the stack on the page. Copying it is the page's to do."""
            self.ask('code', uid, 'code', uid, with_name)

        @Slot(str)
        def readCode(self, text):
            self.do('read_code', text)

        @Slot(str)
        def tryCode(self, text):
            self.do('try_code', text)

        @Slot(int, bool)
        def tickCode(self, index, on):
            self.do('tick_code', index, on)

        @Slot()
        def wearCode(self):
            self.do('wear_code')

        @Slot()
        def saveCode(self):
            self.do('save_code')

        @Slot(int)
        def takeFromCode(self, index):
            self.do('take_from_code', index)

        @Slot()
        def closeCode(self):
            self.do('close_code')

        # --- a link --------------------------------------------------------------------------------------------
        @Slot(str)
        def lookLink(self, address):
            self.do('look_link', address)

        @Slot(str, str)
        @Slot(str, str, bool)
        def pickFile(self, title, kind, again=False):
            """A LoRA file of this computer, looked at as a link is. `again`: for one of the stack whose file is gone."""
            path = ask_file(title, kind)
            if path:
                self.do('look_file', path, again)

        @Slot(str)
        def chooseLink(self, file):
            self.do('choose_link', file)

        @Slot()
        def addLink(self):
            self.ask('link', '', 'add_link')

        @Slot(str)
        def dropAdded(self, identity):
            self.do('drop_added', identity)

        @Slot()
        def closeLink(self):
            self.do('close_link')

        # --- using it -----------------------------------------------------------------------------------------
        @Slot()
        def use(self):
            self.ask('use', '', 'use')

        # --- where new models are saved -------------------------------------------------------------------------
        @Slot()
        def lookPlaces(self):
            """The disks and how much is free on each; again while they are shown."""
            self.do('look_places')

        @Slot(str)
        def choosePlace(self, path):
            self.do('choose_place', path)

        @Slot(str)
        def otherPlace(self, title):
            """A folder the person chooses in the system's window."""
            path = ask_folder(title)
            if path:
                self.do('other_place', path)

        @Slot()
        def saveThere(self):
            """New models are saved in the chosen place from now on, and the download begins."""
            self.ask('use', '', 'save_there')

        @Slot()
        def closePlaces(self):
            self.do('close_places')

        @Slot(str, str, 'QVariantMap')
        def adjust(self, slot, identity, values):
            self.do('act', 'adjust', slot, identity, dict(values))

        @Slot()
        def hinted(self):
            self.do('hinted')

        @Slot()
        def takeBack(self):
            self.do('take_back')

        @Slot()
        def pause(self):
            self.do('pause')

        @Slot()
        def stop(self):
            self.do('stop')

    return Acceleration()


def _plain(value):
    """What QML hands over as a Python value: an array arrives as a QJSValue."""
    if hasattr(value, 'toVariant'):
        value = value.toVariant()
    return list(value) if isinstance(value, tuple) else value
