"""A plugin whose engine part ran in this start and is now off.

Its routes, nodes and cards go at once, but threads it started run on until FreeVideo restarts: Python has no way to
end another's thread. So:
- stopped by the registry (a takedown, the stop switch: plugin_stop.enforce): the engine is restarted by itself, once
  nothing is being made, through the launcher that started it ('relaunch'); the page says so (facts()['restart']);
- turned off by the person (plugin_host.apply_now): the page says it stops completely once FreeVideo restarts, with a
  Restart key (POST /freevideo/plugins/restart), greyed while something is being made.
Without a launcher (a start by hand) nothing restarts by itself; the page offers the sentence alone.
"""
from __future__ import annotations

import os
import threading
import time

WAIT_EVERY = 5   # seconds between looks at the queue while a restart waits for it

_lock = threading.Lock()
_lingering = {}   # id -> {'name', 'why': 'registry' | 'person', 'folder'}
_asked = []       # the launcher was asked for this start
_watching = []


def threads_of(folder):
    """Threads of a plugin that still run: started by its code (plugin_guard.started_by), or running its code now (a
    frame from its folder on the thread's stack). Never the thread asking."""
    import sys
    if folder is None:
        return []
    roots = {os.path.realpath(str(folder)), os.path.abspath(str(folder))}
    found = set()
    try:
        from . import plugin_guard
        found.update(plugin_guard.started_by(folder))
    except Exception:   # noqa: BLE001
        pass
    me = threading.get_ident()
    frames = sys._current_frames()
    for thread in threading.enumerate():
        frame = frames.get(thread.ident) if thread.ident != me else None
        while frame is not None:
            name = frame.f_code.co_filename or ''
            if any(name.startswith(root + os.sep) for root in roots):
                found.add(thread)
                break
            frame = frame.f_back
    return [t for t in found if t.is_alive() and t.ident != me]


def note(plugin_id, name, why, folder=None, reason=None):
    """Its engine part ran in this start and is now off. Kept only while it has threads left: one that left none is
    gone completely already, and nothing restarts for it."""
    if not threads_of(folder):
        return False
    with _lock:
        if _lingering.get(plugin_id, {}).get('why') != 'registry':   # the registry's reason is kept over the person's
            _lingering[plugin_id] = dict(name=str(name or plugin_id), why=why, folder=folder, reason=reason)
    return True


def _still():
    """Drops what has no thread left (it ended on its own); {id: row} of what still runs."""
    with _lock:
        rows = dict(_lingering)
    gone = [i for i, row in rows.items() if not threads_of(row.get('folder'))]
    with _lock:
        for plugin_id in gone:
            _lingering.pop(plugin_id, None)
    return {i: row for i, row in rows.items() if i not in gone}


def lifted(plugin_id):
    """Turned on again by the person: nothing to restart for it (the registry's stop is never lifted here)."""
    with _lock:
        if _lingering.get(plugin_id, {}).get('why') == 'person':
            _lingering.pop(plugin_id, None)


def lingering(plugin_id):
    return plugin_id in _still()


def _bridge():
    from .launcher_bridge import ENV
    return os.environ.get(ENV) or None


def busy():
    """Something is being made (the queue has work)."""
    try:
        from . import host
        queue = getattr(host.server(), 'prompt_queue', None)
        return bool(queue is not None and queue.get_tasks_remaining() > 0)
    except Exception:   # noqa: BLE001 - no server (a test, the command line): nothing is being made
        return False


def state():
    """For the page: {names: the registry's, waiting: a generation runs first, asked, can: a launcher restarts it,
    person: ids turned off by the person that still run}; None when nothing lingers."""
    rows = _still()
    if not rows:
        return None
    names = [row['name'] for row in rows.values() if row['why'] == 'registry']
    # said: 'paused' (the stop switch for every third-party plugin), 'version' (only this version taken down) or
    # 'withdrawn' (named by the registry, or the whole plugin taken down); different reasons together are said as
    # withdrawn.
    reasons = {row.get('reason') for row in rows.values() if row['why'] == 'registry'}
    said = ('paused' if reasons == {'all_third_party'} else 'version' if reasons == {'takedown'}
            else 'withdrawn') if reasons else None
    return dict(names=names, waiting=bool(names) and busy(), asked=bool(_asked), can=_bridge() is not None, said=said,
                person=sorted(i for i, row in rows.items() if row['why'] == 'person'))


def ask():
    """Asks the launcher that started this engine to start it again once nothing runs. False without one."""
    bridge = _bridge()
    if bridge is None:
        return False
    from .launcher_bridge import request
    try:
        request(bridge, 'relaunch')
    except Exception:   # noqa: BLE001 - the launcher's folder is gone: nothing restarts, the page keeps the sentence
        return False
    _asked.append(True)
    return True


def watch(*, every=None, is_busy=None):
    """After the registry stopped a running plugin: once nothing is being made, the launcher is asked (once a start)."""
    is_busy = busy if is_busy is None else is_busy
    every = WAIT_EVERY if every is None else every
    with _lock:
        if _watching or _asked or _bridge() is None:
            return None
        _watching.append(True)

    def loop():
        try:
            while True:
                if not any(row['why'] == 'registry' for row in _still().values()):
                    return   # its threads ended on their own: nothing to restart for
                if not is_busy():
                    ask()
                    return
                time.sleep(every)
        finally:
            _watching.clear()
    worker = threading.Thread(target=loop, name='plugin-restart', daemon=True)
    worker.start()
    return worker
