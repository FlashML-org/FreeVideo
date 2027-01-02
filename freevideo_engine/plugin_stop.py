"""Plugins the registry stops (internal).

Three things in the registry's signed index stop an installed plugin on this computer:
- a version taken down, or the whole plugin removed (its entry: plugin_registry.takedowns);
- the stop switch's ids (snapshot `stop.plugins`): those plugins whole, every version;
- the stop switch's `all_third_party`: every plugin outside FreeVideo's own.
A stopped plugin is not imported (plugin_host reads it as `takedown`), one already running is unloaded at once, and it
comes back by itself when the index no longer stops it.

Only what plugin_registry.refresh verified counts (the snapshot is signed; an older serial is never accepted), so
nothing unsigned can stop or start a plugin. When the index cannot be read or does not verify, the last verified
answer stays as it was, the switch included: being offline never stops a plugin, and never lifts a stop either. Where it
was never read, nothing it could say is known, and plugins work as if it let them: a place that cannot reach it has them too.

The index is read on a thread of its own a little after the server comes up, then every CHECK_EVERY seconds (a failed
read is tried again after RETRY_AFTER); installs read it too (plugin_install.index), which keeps the switch current.
"""
import base64
import functools
import json
import os
import threading
import time

from . import plugin_host

STOPS = '.stops.json'          # {at, tried, signed: {roots, snapshot, shards: {entries/<xx>.json: base64}}}
CHECK_EVERY = 290               # a switch turned on, or a newer list, reaches every running FreeVideo within some minutes: one small file is asked for, the rest only when it changed
RETRY_AFTER = 290
FIRST_AFTER = 20
LOOK_EVERY = 300
NO_STOP = {'all_third_party': False, 'plugins': []}

_cache = {}
_started = []
_checking = threading.Lock()


def _read(name):
    """A small JSON file of the plugins folder, read again only when it changed; {} when missing or unreadable."""
    path = plugin_host.root() / name
    try:
        stamp = os.stat(path).st_mtime_ns
    except OSError:
        return {}
    kept = _cache.get(str(path))
    if kept and kept[0] == stamp:
        return kept[1]
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        value = {}
    value = value if isinstance(value, dict) else {}
    _cache[str(path)] = (stamp, value)
    return value


def _write(name, value):
    try:
        plugin_host.keep(name, value)
    except OSError:
        pass


def said():
    """What the index said last, as the signed bytes kept here show it again (plugin_registry.kept: a file changed here shows
    nothing): those of plugin_install, else the same ones kept beside the takedowns. None where it was never read. {} where
    something is kept and none of it verifies: what it said was something, so nothing is opened by damage to a file."""
    from . import plugin_install
    value = plugin_install._state()
    if value.get('signed'):
        return value
    beside = known()
    if beside is not None:
        return beside['said']
    root = plugin_host.root()
    # A read that failed leaves only when it was tried.
    return {} if os.path.lexists(root / plugin_install.STATE) or os.path.lexists(root / STOPS) and set(_read(STOPS)) != {'tried'} else None


def switch():
    """The stop switch as last verified: {all_third_party, plugins} (NO_STOP before any)."""
    value = (said() or {}).get('stop')
    if not (isinstance(value, dict) and type(value.get('all_third_party')) is bool and isinstance(value.get('plugins'), list)):
        return NO_STOP
    return dict(all_third_party=value['all_third_party'], plugins=[p for p in value['plugins'] if isinstance(p, str)])


def _official(plugin_id):
    """FreeVideo's own: shipped inside FreeVideo (its official folder). The id alone never counts: a plugin put in the
    plugins folder by hand can call itself freevideo/<name>."""
    folder = plugin_host.folder_of(plugin_id)
    return folder is not None and folder.parent == plugin_host.official_root()


def why(manifest):
    """'stopped' (the switch names it), 'all_third_party', 'takedown' (this version), 'removed' (the whole plugin),
    'github_closed' (a folder from elsewhere, see outside()), or None."""
    if not isinstance(manifest, dict) or not isinstance(manifest.get('id'), str):
        return None
    plugin_id, version = manifest['id'], manifest.get('version')
    stop = switch()
    if plugin_id in stop['plugins']:
        return 'stopped'
    # Closed in the running engine counts as the switch for every third-party one: whatever waited (an install, a
    # requirement being installed, a reload) asks here before it imports.
    if (stop['all_third_party'] or shut()) and not _official(plugin_id):
        return 'all_third_party'
    down = ((known() or {}).get('takedowns') or {}).get(plugin_id)
    if isinstance(down, dict) and '*' in down:
        return 'removed'
    if isinstance(down, dict) and version in down:
        return 'takedown'
    return 'github_closed' if outside(plugin_id) else None


def outside(plugin_id):
    """Whether the installed plugin came from outside while the signed index keeps GitHub addresses shut: its folder was
    put into the plugins folder (copied or cloned there, by a person or by an AI), and is neither one made on this
    computer (plugin_dev.made_here), nor one installed from the plugin list or an allowed address (its recorded source),
    nor FreeVideo's own. It is not run in any part: not at a start, not live, not its page."""
    folder = plugin_host.folder_of(plugin_id)
    if folder is None or folder.parent == plugin_host.official_root() or not folder.is_dir():
        return False      # FreeVideo's own, or nothing installed under that id
    if installed_from(plugin_id) is not None:
        return False
    from . import plugin_dev
    return not plugin_dev.made_here(folder) and not github_open()


def installed_from(plugin_id):
    """'registry' or 'github' when FreeVideo installed the plugin (the source it recorded), else None."""
    entry = plugin_host.read_state().get(plugin_id)
    source = entry.get('source') if isinstance(entry, dict) else None
    kind = source.get('kind') if isinstance(source, dict) else None
    return kind if kind in ('registry', 'github') else None


_known = [None, None]   # (the .stops.json value _read gave, what known() made of it)


def known():
    """The takedowns as signed: the entry shards kept with the last read, checked again against its snapshot, which is
    checked again from its root chain (plugin_registry.kept, kept_entries). Nothing else in the file is believed: a
    plugin that takes its own takedown out of it is not let back in. {takedowns, shards (paths), files (the
    snapshot's), said (the whole of it)}, or None when nothing verifiable is kept."""
    from . import plugin_registry
    value = _read(STOPS)
    if _known[0] is value:
        return _known[1]
    signed = value.get('signed')
    checked = plugin_registry.kept(dict(signed=signed)) if isinstance(signed, dict) else None
    result = None
    if checked is not None:
        shards = signed.get('shards') if isinstance(signed.get('shards'), dict) else {}
        good = set()
        entries = plugin_registry.kept_entries(checked['snapshot'], shards, good)
        result = dict(takedowns=plugin_registry.takedowns(entries), shards=good, files=set(checked['snapshot']['files']), said=checked)
    _known[:] = [value, result]
    return result


def stops_ready():
    """Whether the takedowns of every installed third-party plugin are known as signed: a shard its id falls in that
    the snapshot names is kept and checks (a new install, or a file taken apart by hand, reads the index first)."""
    from . import plugin_registry
    stops = known()
    if stops is None:
        return False
    for folder, manifest, _ in plugin_host.discover():
        if manifest is None or folder.parent == plugin_host.official_root():
            continue
        path = 'entries/%s.json' % plugin_registry.shard(manifest['id'])
        if path in stops['files'] and path not in stops['shards']:
            return False
    return True


def index_ready():
    """Whether this computer has verified the registry's signed index at least once (before that, the page says the
    plugin list is coming soon)."""
    from . import plugin_install
    serial = plugin_install._state().get('serial')   # only as signed (plugin_registry.kept)
    return isinstance(serial, int) and not isinstance(serial, bool) and serial > 0


def forced():
    """FREEVIDEO_PLUGINS: '1' opens plugins here whatever the index says, '0' keeps them shut (development, tests, a
    problem); None when not set."""
    value = os.environ.get('FREEVIDEO_PLUGINS')
    return True if value == '1' else False if value == '0' else None


@functools.lru_cache(maxsize=1)
def too_early():
    """Whether this FreeVideo comes before the first one with plugins (plugin_registry.FIRST_VERSION). It carries the code and
    was never released with them, so the signed index opens nothing in it and is not read. One that does not say its version
    counts as too early: no plugin could be checked against it."""
    from . import plugin_registry as registry
    try:
        return registry.product(registry.current_product_version()) < registry.product(registry.FIRST_VERSION)
    except ValueError:
        return True


def opened():
    """Whether plugins are open to people here: FREEVIDEO_PLUGINS when set, else the index's signed `open` as last
    verified; open where it was never read (said). Never before the first version with plugins (too_early)."""
    force = forced()
    if force is not None:
        return force
    if too_early():
        return False
    last = said()
    return last is None or last.get('open') is True


def unasked():
    """Whether the index has nothing to say here, so that nobody asks for it."""
    return forced() is not True and too_early()


def github_open():
    """Whether a plugin may be installed straight from a GitHub address (not through the plugin list): the index's
    signed `github` as last verified, and where it was never read (said). FREEVIDEO_PLUGIN_GITHUB ('1' / '0') decides instead
    in development and tests."""
    value = os.environ.get('FREEVIDEO_PLUGIN_GITHUB')
    if value in ('0', '1'):
        return value == '1'
    last = said()
    return last is None or last.get('github') is True


_following = []   # [plugins open, held()] as the running engine last followed them, once follow() was called


def follow():
    """The engine registered its plugin routes (plugin_routes.register) and loaded what `opened` said: from here on each
    read that opens or closes plugins, or stops one and later lets it run, takes effect while it runs."""
    _loading[:] = [False]
    _following[:] = [opened(), held()]


_load_lock = threading.Lock()
_loading = []   # [whether a load is owed] while the start itself still imports plugins; empty once it has (loaded())


def loaded():
    """The start has imported its plugins (plugin_routes.register): what a read during it let run again is loaded now,
    except what the start took itself. Before this, two imports of one plugin would run its code twice."""
    with _load_lock:
        owed = any(_loading)
        _loading.clear()
    if owed:
        plugin_host.open_live()


def held():
    """The installed plugins with an engine part that the index stops now."""
    return {m['id'] for _, m, _ in plugin_host.discover() if m is not None and m.get('engine_entry') and why(m)}


def shut():
    """Whether plugins are closed in the running engine (False outside one: a tool or a test that reads the index)."""
    return bool(_following) and not opened()


def _follow():
    """After a verified read: opened, or a plugin no longer stopped, what a start would load now is loaded
    (plugin_host.open_live); closed or stopped, enforce() unloaded them."""
    if not _following:
        return
    before, stopped = _following
    now, still = opened(), held()
    _following[:] = [now, still]
    # A restart still owed for threads the stopped code left goes on: they may be of a version that stays withdrawn.
    if stopped - still or (now and not before):
        with _load_lock:
            if _loading:
                _loading[0] = True
                return
        plugin_host.open_live()


def paused():
    """Whether the switch stops every third-party plugin now (the plugins page then says they are coming soon)."""
    return switch()['all_third_party']


def check(*, now=None):
    """Reads the signed index now: the switch (kept by plugin_install's state) and the takedowns of the installed
    plugins. True when it was read and verified; False otherwise (what was known stays). Then enforces it."""
    from . import plugin_install, plugin_registry
    now = time.time() if now is None else now
    if not _checking.acquire(blocking=False):
        return False
    try:
        ids = sorted({m['id'] for f, m, _ in plugin_host.discover() if m is not None and f.parent != plugin_host.official_root()})
        try:
            fetch, snapshot, state = plugin_install.refreshed(by_itself=True)   # each mirror in turn (a changed one is passed over)
            shards = {}

            def keeping(path):   # the shards' bytes are kept, so the takedowns can be checked again later (known())
                data = fetch(path)
                shards[path] = base64.b64encode(data).decode('ascii')
                return data
            entries = plugin_registry.entries_for(set(ids), keeping, snapshot) if ids else {}
            plugin_registry.takedowns(entries)   # well formed (known() reads them again from the kept shards)
        except Exception:   # noqa: BLE001 - offline, a mirror down, an index that does not verify: what was known stays
            last = _read(STOPS)
            _write(STOPS, dict(last, tried=int(now)))
            return False
        plugin_install._keep_state(state)
        _write(STOPS, dict(at=int(now), tried=int(now), signed=dict(state.get('signed') or {}, shards=shards)))
        enforce()
        _follow()
        if shut():   # no Discover while plugins are closed: the signed index is all that is read
            return True
        try:   # the list Discover shows, from the same verified snapshot (plugin_catalog); a failure keeps the last one
            from . import plugin_catalog
            plugin_catalog.keep(fetch, snapshot, state.get('signed'))
            plugin_catalog.fetch_pictures()
        except Exception:   # noqa: BLE001
            pass
        return True
    finally:
        _checking.release()


FIRST_WAIT = 5   # seconds a start waits for the first read when nothing verified is kept here
AGAIN_WAIT = 1   # and where it was never read and the last try failed: a place that cannot reach it does not wait so at every start


def before_load(*, wait=FIRST_WAIT):
    """At a start, before any plugin is imported: when this computer keeps no verified index (a new install, or the
    file removed), it is read now, waiting at most `wait` seconds, so a plugin the registry stops is not imported first
    and stopped only later. Offline or slow: the start goes on as before (the read finishes on its own thread, and what it
    stops ends then)."""
    if index_ready() and stops_ready():
        return None
    has_third_party = any(m is not None and m.get('engine_entry') and f.parent != plugin_host.official_root()
                          for f, m, _ in plugin_host.discover())
    if not has_third_party:
        return None
    worker = threading.Thread(target=check, name='plugin-stops-first', daemon=True)
    wait = min(wait, AGAIN_WAIT) if said() is None and _read(STOPS).get('tried') else wait
    worker.start()
    worker.join(wait)
    _cache.clear()
    return worker


def soon(*, least=60):
    """Reads the index now on a thread of its own, unless a read was tried in the last `least` seconds (the plugins page
    asks for the list before the first read after a start)."""
    if unasked() or time.time() - (_read(STOPS).get('tried') or 0) < least or _checking.locked():
        return None
    worker = threading.Thread(target=check, name='plugin-stops-now', daemon=True)
    worker.start()
    return worker


def reading():
    """Whether the index is being read at this moment."""
    return _checking.locked()


def enforce():
    """Unloads every plugin running now that the index stops (its routes and cards go at once), and every third-party one
    when plugins are closed."""
    from . import plugin_restart
    stopped, left = [], False
    with plugin_host._lock:
        for plugin_id, loaded in list(plugin_host._loaded.items()):
            reason = why(loaded.manifest)
            if reason:
                plugin_host._loaded.pop(plugin_id, None)
                stopped.append(plugin_id)
                _unregister_voices(loaded)
                if plugin_restart.note(plugin_id, (getattr(loaded, 'manifest', None) or {}).get('name'), 'registry',
                                       getattr(loaded, 'folder', None), reason=reason):
                    left = True
    from . import plugin_node_queue
    # Its jobs, waiting or running in a process of their own, end too (by id: its folder may be gone).
    plugin_node_queue.QUEUE.stop_plugins(lambda plugin_id: plugin_id in stopped or why(dict(id=plugin_id)) is not None)
    if left:   # threads it started end only with a restart: made by itself once nothing is being made
        plugin_restart.watch()
    return stopped


def _unregister_voices(loaded):
    try:
        from .dubbing import backends
        for name, spec in loaded.api.dubbing.items():
            backends.unregister(name, spec)
    except Exception:   # noqa: BLE001
        pass


def due(*, now=None):
    """Whether the index should be read again: CHECK_EVERY after the last good read, RETRY_AFTER after a failed one."""
    from . import plugin_install
    now = time.time() if now is None else now
    known = _read(STOPS)
    if plugin_install.list_paused():
        return False
    at, tried = known.get('at') or 0, known.get('tried') or 0
    return now - at >= CHECK_EVERY and (tried <= at or now - tried >= RETRY_AFTER)


def _newer():
    """What is newer of the installed ones (plugin_row_actions), asked on a thread of its own."""
    from . import plugin_row_actions
    ids = [m['id'] for f, m, _ in plugin_host.here() if m is not None and f.parent != plugin_host.official_root()]
    if ids and not shut():
        plugin_row_actions.refresh_latest(ids)


def start():
    """Once per start: the index is read on a thread of its own, a little after the server came up, then when due."""
    if _started or unasked():
        return None
    _started.append(True)

    def loop():
        time.sleep(FIRST_AFTER)
        first = True
        while True:
            try:
                # Every start reads it once (a switch turned on reaches a computer when FreeVideo next starts), unless a
                # read was tried a moment ago (a start that keeps failing does not keep asking).
                if due() or (first and time.time() - (_read(STOPS).get('tried') or 0) >= 60):
                    check()
                _newer()
            except Exception:   # noqa: BLE001 - never in the engine's way
                pass
            first = False
            time.sleep(LOOK_EVERY)   # only a look at a small file's times; the index is read when due()
    worker = threading.Thread(target=loop, name='plugin-stops', daemon=True)
    worker.start()
    return worker
