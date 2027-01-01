"""The older per-pack routes, kept for one version: they read and write the model table.

An old route still answers in its own shape (`install` = state/done/total/reason), but the numbers come from the row
in the table and an install or cancel is an action on that row, so a download started here, in the installer or in
Settings is one download with one progress.
"""
import threading

OLD_STATE = {'queued': 'running', 'downloading': 'running', 'checking': 'running', 'paused': 'cancelled',
             'failed': 'failed', 'ready': 'done', 'absent': 'idle', 'unsupported': 'idle'}


def install_value(row):
    """What an old route's `install` field says for a row of the table."""
    state = row.get('state') or 'absent'
    reason = row.get('reason') if state in ('failed', 'queued', 'downloading', 'paused') else None
    return dict(state=OLD_STATE.get(state, 'idle'), done=int(row.get('done') or 0), total=int(row.get('total') or 0), reason=reason)


class Through:
    """An old installer whose start, cancel and state go through the table; everything else is the old installer's."""

    def __init__(self, installer, ids, make=None):
        self._installer, self._ids, self._make = installer, tuple(ids), make
        self._built, self._lock = None, threading.Lock()

    def __getattr__(self, name):
        return getattr(self._installer, name)

    def _table(self):
        with self._lock:
            if self._built is None:
                self._built = (self._make or _default)()
            return self._built

    def _rows(self):
        """This pack's rows of the table."""
        store, base = self._table()
        rows = {row['id']: row for row in store.table(self._ids)['models']}
        return [rows[i] for i in self._ids if i in rows]

    def _others(self):
        store, base = self._table()
        return [row for row in store.table()['models'] if row['id'] not in self._ids]

    def status(self):
        install = self.state()   # before the files are looked for: see swap_lora.Installer.status
        return dict(self._installer.status(), install=install)

    def state(self):
        rows = self._rows()
        if not rows:
            return self._installer.state()
        busy = [row for row in rows if row['state'] in ('queued', 'downloading', 'checking')]
        if busy:
            # The downloader may have ended with an update or with the computer: whoever asks how far it is starts it again.
            # One that will not stay started fails the rows it leaves.
            from . import model_routes
            model_routes.keep_running(*self._table(), busy)
            busy = [row for row in busy if row['state'] != 'failed']
        pick = busy[0] if busy else next((row for row in rows if row['state'] in ('failed', 'paused')), rows[0])
        value = install_value(pick)
        if busy:
            value['done'], value['total'] = sum(r['done'] or 0 for r in busy), sum(r['total'] or 0 for r in busy)
            # Downloads run one at a time: nothing arrives here until the other one has ended.
            if all(r['state'] == 'queued' for r in busy) and any(r['state'] in ('downloading', 'checking') for r in self._others()):
                value['waiting'] = True
        return value

    def start(self, groups=None):
        from . import model_routes
        store, base = self._table()
        ids = self._ids if groups is None else [i for i in self._ids if i in groups]
        rows = {row['id']: row for row in self._rows()}
        for row_id in ids:
            # A row that is already installed or already on its way has nothing to start; the others still do.
            if 'install' in (rows.get(row_id, {}).get('can') or ('install',)):
                model_routes.act(store, base, row_id, 'install')
        return self.state()

    def cancel(self):
        from . import model_routes
        store, base = self._table()
        for row in self._rows():
            if row['state'] in ('queued', 'downloading', 'checking', 'paused'):
                model_routes.act(store, base, row['id'], 'cancel')
        return self.state()


def _default():
    from . import model_routes
    return model_routes.build()
