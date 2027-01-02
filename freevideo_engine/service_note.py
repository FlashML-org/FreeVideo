"""What the launcher and the page service it started tell each other in the folder of that start.

On some computers Windows lets the launcher make no connection to the computer's own addresses (error 10013), whatever the
port, while the service is open and the browser reaches it. So the service writes down that it is open (service.json), and
answers what is asked there (ask.json, answer.json): whether it is at work, what its pages reported, and to tell them that
it is being stopped.
Everything carries the start's one-time token and the service's process, so what an earlier start left counts for nothing.
The launcher asks here only when it cannot connect. Standard library only.
"""
import json
import logging
import os
from pathlib import Path
import secrets
import threading
import time

from .long_paths import io_path
from .monitoring import save
from .shared_file import read_text

ENV = 'FREEVIDEO_SERVICE_NOTE'
OPEN, ASK, ANSWER = 'service.json', 'ask.json', 'answer.json'
LOOK_SECONDS = .25


def _read(path):
    try:
        value = json.loads(read_text(path, tries=1))
    except (OSError, ValueError):
        return None     # not there, or being replaced this moment
    return value if isinstance(value, dict) else None


# The page service --------------------------------------------------------------------------------------------------
class Service:
    """The service's side. `answers`: {what may be asked: function(the question)}, called in a thread of its own."""

    def __init__(self, folder, token, *, info, answers):
        self.folder, self.token, self.info, self.answers = io_path(folder), token, info, answers
        self.thread = None

    def open(self):
        """The service listens now."""
        if self.thread is not None:
            return
        self.thread = threading.Thread(target=self._run, name='freevideo-service-note', daemon=True)
        self.thread.start()

    def _run(self):
        try:
            save(self.folder / OPEN, dict(self.info(), start=self.token, pid=os.getpid()))
        except Exception:  # noqa: BLE001 - the launcher asks the address itself as well
            logging.warning('[FreeVideo] Could not write that the page service is open', exc_info=True)
        while True:
            time.sleep(LOOK_SECONDS)
            try:
                self.look()
            except Exception:  # noqa: BLE001 - what gets no answer is not known, and the launcher takes it so
                logging.warning('[FreeVideo] A question of the launcher was not answered', exc_info=True)

    def look(self):
        path = self.folder / ASK
        if not path.is_file():
            return
        asked = _read(path)
        if asked is None or asked.get('start') != self.token or asked.get('what') not in self.answers:
            return
        path.unlink(missing_ok=True)
        said = self.answers[asked['what']](asked)
        save(self.folder / ANSWER, dict(start=self.token, pid=os.getpid(), id=asked.get('id'), said=said))


def service(page):
    """The service's side of the start this process is, or None when no launcher asked for one."""
    folder, token = os.environ.get(ENV), os.environ.get('FREEVIDEO_START_TOKEN')
    if not folder or not token or not Path(folder).is_absolute():
        return None
    from . import service_work

    def stopping(asked):
        reason = asked.get('reason')
        page._freevideo_leaving = time.monotonic()
        page.send_sync('freevideo_launcher_stopping', {'reason': reason} if reason in ('back', 'forward', 'update') else {})
        return True
    return Service(folder, token, info=lambda: dict(getattr(page, '_freevideo_launcher', None) or {}),
                   answers=dict(work=lambda asked: service_work.working(page.app), stopping=stopping,
                                ui=lambda asked: page._freevideo_page_view(), clients=lambda asked: page._freevideo_updates.snapshot()['clients']))


# The launcher ------------------------------------------------------------------------------------------------------
class Launcher:
    """The launcher's side of one start: `running` says whether the process it started still runs."""

    def __init__(self, folder, token, port, running):
        self.folder, self.token, self.port, self.running = io_path(folder), token, port, running
        self.asking = threading.Lock()

    def info(self):
        """What the service says of itself once it is open (as its address answers), else None."""
        value = _read(self.folder / OPEN)
        if value is None or value.get('start') != self.token or not self.running():
            return None
        return value

    def ask(self, what, timeout=3, **more):
        """Its answer; None when it gave none in time, or cannot tell."""
        open_ = self.info()
        if open_ is None:
            return None
        end = time.monotonic() + timeout
        if not self.asking.acquire(timeout=timeout):
            return None
        try:
            number = secrets.token_hex(8)
            save(self.folder / ASK, dict(more, start=self.token, what=what, id=number))
            while time.monotonic() < end and self.running():
                value = _read(self.folder / ANSWER)
                if value is not None and value.get('id') == number and value.get('start') == self.token and value.get('pid') == open_.get('pid'):
                    return value.get('said')
                time.sleep(.05)
        except OSError:
            pass    # the folder takes no file: nothing is known
        finally:
            self.asking.release()
        return None


def written_by(source):
    """Whether the FreeVideo at `source` is a version whose page service writes down that it is open."""
    return io_path(Path(source) / 'freevideo_engine' / 'service_note.py').is_file()


_STARTED = None


def started(folder, token, port, running):
    """The launcher started a page service; it has one at a time."""
    global _STARTED
    _STARTED = Launcher(folder, token, port, running)
    return _STARTED


def of(port):
    """The start this launcher made at `port`, while its process runs."""
    note = _STARTED
    return note if note is not None and note.port == port and note.running() else None
