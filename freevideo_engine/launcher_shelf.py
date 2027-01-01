"""The Models page's list of what each model takes on the disk, for QML: an object named `shelf`.

What there is, what may go and the deleting itself are model_shelf's; it is asked on a thread of its own, so the window never
waits for a disk. Nothing is read until the page opens it, and nothing after it closed it unless something is still being deleted.
The first look at an installation can take seconds, so the list as it was last seen is kept and shown until that look is done.
"""
import collections
import json
import logging
import os
from pathlib import Path
import threading
import time

MOVING = 1.         # seconds between two looks while something is being deleted
OPEN = 3.           # and while the page is only looked at: a level may be changed in another window meanwhile
WAITS = 5.          # and while a video has to end first, with the page closed
KEPT = 'model-shelf-seen.json'


def _rows(view):
    return [*(view or {}).get('rows', ()), *(view or {}).get('others', ())]


def _whole(view, root):
    """What the page reads, whatever a list lacks."""
    listed = {name: [row for row in view.get(name) or () if isinstance(row, dict) and row.get('id')] for name in ('rows', 'others')}
    return dict(view, **listed, root=str(root), ready=True, failed=False)


def _listed(view):
    return {name: view.get(name) or [] for name in ('rows', 'others')}


def _question(view, identity):
    """What the question before deleting a row is made of; None where it is not in the list."""
    row = next((row for row in _rows(view) if row['id'] == identity), None)
    said = row and [row.get('can'), row.get('resets') or [], row.get('used') or {}, bool(row.get('last')), bool(row.get('again')), bool(row.get('now'))]
    return said and json.dumps(said, sort_keys=True)


def _recall(root):
    """The list as it was last seen here, with nothing under way; None where there is none to read."""
    try:
        seen = json.loads((Path(root) / KEPT).read_text(encoding='utf-8'))
        for row in _rows(seen):
            row.update(state='here', reason=None)
        return _whole(dict(seen, done=None), root)
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _keep(root, view):
    path = Path(root) / KEPT
    try:
        part = path.with_name(path.name + '.part')
        part.write_text(json.dumps(dict(_listed(view), total=view.get('total'), free=view.get('free'))), encoding='utf-8')
        os.replace(part, path)
    except (OSError, TypeError, ValueError):
        pass                    # the next start says that it is looking, as the first one did


def _view(root):
    from . import model_shelf
    return model_shelf.view(root)


def _act(root, identity, action):
    from . import model_shelf
    return model_shelf.act(root, identity, action)


class Worker:
    """One thread that asks for the list and has things deleted. `changed(view)` and `gone(row)` are called on it."""

    def __init__(self, root, changed, gone, view=_view, act=_act):
        self.root, self.changed, self.gone, self.view, self.act = root, changed, gone, view, act
        self.wake, self.acts, self.again = threading.Condition(), collections.deque(), False
        self.last, self.shown, self.ended, self.took, self.quiet = None, False, False, 0., False
        self.asked, self.stopped, self.folder, self.done, self.served = {}, {}, None, None, 0
        self.kept = self.recalled = None
        self.thread = threading.Thread(target=self._run, name='freevideo-model-files', daemon=True)
        self.thread.start()

    def do(self, what, *more):
        """`open`, `close`, `look`, or `act` with the row, what is done with it, the installation whose list was looked at, and
        whether that list was only recalled."""
        with self.wake:
            if what == 'act':
                self.acts.append(more)
            else:
                self.shown = what == 'open' or self.shown and what != 'close'
                self.again = what != 'close'
            self.wake.notify()

    def close(self):
        with self.wake:
            self.ended = True
            self.wake.notify()

    def _wait(self):
        states = {row.get('state') for row in _rows(self.last)}
        if not self.shown and not self._moves():
            return None
        # Where one look takes long, the disk is left alone for much longer than that.
        return max(MOVING if 'deleting' in states else OPEN if self.shown else WAITS, 4 * self.took)

    def _moves(self):
        return any(row.get('state') in ('waiting', 'deleting') for row in _rows(self.last))

    def _next(self):
        """What a person pressed first, and one look for however many were asked for; None at the end."""
        with self.wake:
            if not self.acts and not self.again and not self.ended:
                self.wake.wait(self._wait())
            if self.ended:
                return None
            if self.acts:
                return self.acts.popleft()
            if not self.again and not self.shown and not self._moves():
                return ()                       # closed meanwhile
            self.again = False
            return ('look',)

    def _run(self):
        while (job := self._next()) is not None:
            if job:
                self._one(job)

    def _one(self, job):
        began, read = time.monotonic(), bool(self.last and self.last['ready'])       # a list that could not be read is none to compare with
        try:
            root = self.root()
            if root != self.folder:             # another installation was chosen
                self.folder, self.last, self.done, self.asked, self.stopped = root, None, None, {}, {}
                self.kept = self.recalled = _recall(root)
                if self.kept is not None and job[0] == 'look':
                    self.changed(dict(self.kept, served=self.served, recalled=True))
            read = read and self.last is not None
            first, view = not read, None
            if job[0] != 'look':
                self.served += 1
                # The row that was pressed belongs to the list that was seen, never to one of the same name in another folder.
                if len(job) < 3 or job[2] == str(root):
                    recalled = job[1] == 'delete' and len(job) > 3 and job[3]
                    if recalled and self.last is None:
                        view = _whole(self.view(root), root)
                    # A question put from a list that may be days old is no question where it would be another one now: nothing is
                    # deleted then, and the list as it is says why.
                    if not recalled or _question(self.last or view, job[0]) == _question(self.recalled, job[0]):
                        view = self._act(root, *job[:2])
            view = _whole(self.view(root) if view is None else view, root)
            for row in _rows(view):
                if row['id'] in self.stopped and row.get('state') == 'here':
                    row.update(state='failed', reason=self.stopped[row['id']])
            self.quiet = False
        except Exception:                       # noqa: BLE001 - the page keeps its older list
            if not self.quiet:                  # said once, not at each look
                logging.exception('[FreeVideo] What the models take on the disk could not be read')
            self.quiet = True
            view, first = dict(self.last or dict(rows=[], others=[]), ready=read, failed=not read), True
        view['served'] = self.served
        self.took = time.monotonic() - began
        done, before = view.get('done'), {row['id']: row for row in _rows(self.last)}
        if done and done != self.done and (not first or self.asked.get(done.get('id')) == 'delete'):
            self.asked.pop(done.get('id'), None)
            self.gone(dict(before.get(done.get('id'), {}), **done))
        self.done = done
        if view != self.last:
            self.last = view
            self.changed(view)
        # Written only when a row changed: the free space alone changes at almost every look.
        if view['ready'] and not self.quiet and (self.kept is None or _listed(view) != _listed(self.kept)):
            self.kept = view
            _keep(root, view)

    def _act(self, root, identity, action):
        """The list afterwards; None where it has to be read anew."""
        self.asked[identity] = action
        self.stopped.pop(identity, None)
        try:
            return self.act(root, identity, action)
        except Exception as error:              # noqa: BLE001
            # It may not go any more (`reason`), as another window has just put it on a level: the list as it is now says so.
            if not getattr(error, 'reason', None):
                logging.exception('[FreeVideo] A model could not be deleted')
                self.stopped[identity] = 'no_permission' if isinstance(error, PermissionError) else 'failed'
            return None


def create(parent, root, view=_view, act=_act):
    from PySide6.QtCore import Property, QObject, Signal, Slot

    class Shelf(QObject):
        changed = Signal()
        gone = Signal('QVariantMap')            # one that is off the disk now: its row, with the bytes that came free
        _heard = Signal('QVariantMap')
        _went = Signal('QVariantMap')

        def __init__(self):
            super().__init__(parent)
            self.value, self.worker, self.ended = dict(ready=False, failed=False, rows=[]), None, False
            self.pressed, self.count = {}, 0    # row: (its press, what it says until the answer is here)
            self._heard.connect(self._take)
            self._went.connect(self._told)

        @Slot('QVariantMap')
        def _take(self, value):
            self.pressed = {identity: said for identity, said in self.pressed.items() if said[0] > value.get('served', 0)}
            self._show(value)

        def _show(self, value):
            # A key that was pressed says so at once, however long the disk takes.
            def now(row):
                return dict(row, state=self.pressed[row['id']][1], reason=None) if row.get('id') in self.pressed else row
            self.value = dict(value, **{name: [now(row) for row in value.get(name) or ()] for name in ('rows', 'others')})
            self.changed.emit()

        @Slot('QVariantMap')
        def _told(self, row):
            self.gone.emit(row)

        @Property('QVariantMap', notify=changed)
        def view(self):
            return self.value

        def _say(self, signal):
            def say(value):
                try:
                    signal.emit(value)
                except RuntimeError:            # the window closed while it was being read
                    pass
            return say

        @Slot(bool)
        def open(self, on):
            if self.worker is None and on and not self.ended:
                self.worker = Worker(root, self._say(self._heard), self._say(self._went), view, act)
            if self.worker is not None:
                self.worker.do('open' if on else 'close')

        @Slot(str, str)
        def act(self, identity, action):
            if self.worker is not None and action in ('delete', 'keep'):
                self.count += 1
                self.pressed[identity] = self.count, 'deleting' if action == 'delete' else 'here'
                self.worker.do('act', identity, action, self.value.get('root'), self.value.get('recalled') is True)
                self._show(self.value)

        def end(self):
            self.ended = True
            if self.worker is not None:
                self.worker.close()

    return Shelf()
