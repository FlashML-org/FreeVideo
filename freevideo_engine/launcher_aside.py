"""What the launcher's window shows of the disk, asked beside it.

The window is drawn four times a second, and what it shows was read each time: the saved settings (a copy of them is in Documents, which can
be on another computer), the folders of the installation, the free space. One slow answer and the window stood still. Here each question is
asked once, and then again and again on a thread of its own; the window is given the last answer at once.

A question is put as a name that says everything the answer hangs on, and a function that touches nothing of the window's. After the person
has done something, `forget`: the next drawing asks for itself, so what was just chosen never goes back for a moment."""
import copy
import threading
import time

EVERY = 1.0         # seconds between two rounds
UNWANTED = 10.0     # seconds after which a question nobody put again is dropped


class Aside:
    def __init__(self, every=EVERY):
        self.owner, self.every = threading.get_ident(), every
        self.rows = {}                  # name -> [function, answer or exception, when it was last wanted]
        self.turn = 0                   # raised by forget: an answer begun before it is not kept
        self.lock = threading.Lock()    # held for the table alone, never while anything is asked
        self.ended = threading.Event()
        self.thread = None

    def mine(self):
        return threading.get_ident() == self.owner

    def ask(self, name, function):
        with self.lock:
            row, turn = self.rows.get(name), self.turn
            if row:
                row[0], row[2] = function, time.monotonic()
        answer = row[1] if row else self._answer(function)
        if not row:
            with self.lock:
                if turn == self.turn:
                    self.rows[name] = [function, answer, time.monotonic()]
            if self.thread is None:
                self.thread = threading.Thread(target=self._go_on, name='freevideo-window-disk', daemon=True)
                self.thread.start()
        if isinstance(answer, Exception):
            raise answer.with_traceback(None)
        return copy.deepcopy(answer)

    def forget(self):
        with self.lock:
            self.turn += 1
            self.rows.clear()

    def end(self):
        self.ended.set()

    @staticmethod
    def _answer(function):
        try:
            return function()
        except Exception as error:      # noqa: BLE001 - raised again where it was asked for
            return error

    def round(self):
        with self.lock:
            turn, now = self.turn, time.monotonic()
            for name in [name for name, row in self.rows.items() if now - row[2] > UNWANTED]:
                del self.rows[name]
            asked = [(name, row[0]) for name, row in self.rows.items()]
        for name, function in asked:
            if self.ended.is_set():
                return
            answer = self._answer(function)
            with self.lock:
                if turn != self.turn:
                    return
                if name in self.rows:
                    self.rows[name][1] = answer

    def _go_on(self):
        while not self.ended.wait(self.every):
            self.round()
