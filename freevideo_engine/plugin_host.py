"""Plugin host, interface v1.

While plugins are closed (plugin_routes.enabled: the registry's signed `open`, or FREEVIDEO_PLUGINS) none is imported, FreeVideo's
own neither; opened while FreeVideo runs, they are imported then (open_live).

Each plugin is a folder `<plugins>/<owner>__<name>/` (`<FreeVideo data root>/plugins`, or FREEVIDEO_PLUGINS_DIR) with a
manifest; its id is `<owner>/<name>` (the registry's; official plugins `freevideo/<name>`).
A folder or manifest that still has a bare `<name>` (before ids had an owner) reads as `freevideo/<name>`, and so do the
host's own records kept under a bare name (.state.json, .good_start, .starting). The manifest:
`plugin.json`, or the `[tool.freevideo]` table of its `pyproject.toml` (plugin.json first, as the licence check reads it).
Fields: id, name, version, api (1), kinds, author, description, web.entry, engine.entry, issues, homepage, licence,
usage, i18n. `usage` (optional) is how to use it in the author's words, with up to three pictures (plugin_usage).
`i18n` (optional) gives the name and description (and the usage's text) in FreeVideo's other interface languages:
`"i18n": {"zh-Hans": {"name": "…", "description": "…"}}`, keys among LOCALES, at most 80 and 300 characters like the
top-level ones, which stay required and are what a language without its own words shows.

What the host keeps for each plugin lives in `<plugins>/.state.json` (written whole, atomically): whether the person
turned it off, safe mode (reason, when, for which version), which version has had its one automatic repair, and the last
error (for "tell the author"). Its states, reasons and fields:

- enabled, disabled (the person), incompatible (interface version or manifest), safe_mode (stopped by the host),
  trial (an agent's trial install), takedown (withdrawn by us).
- safe_mode reasons: import_failed, repeated_errors, startup_failed. Before import_failed the host installs the
  plugin's requirements once (into the plugin's own .deps folder) and loads it again; before repeated_errors it loads
  the plugin once more. One automatic repair per plugin version.
- startup_failed (safe mode): the host writes `.starting` before it loads plugins and removes it once the server has
  answered its first request (started(), plugin_routes); a start that came up also writes `.good_start`, the version and
  install time of every plugin it loaded. Finding `.starting` at the next start means that start never came up (a Python
  error or a native crash alike): of the plugins it loaded, the ones installed, updated or turned on again since the
  last good start are suspects, and the one that was being imported, else the most recently installed of them, is stopped.
  When none changed, the failure is not put down to one. The second start in a row that does not come up: the one that was
  being imported is stopped, though it had not changed (a site it waits for is gone, a driver is new); where none was, the
  next start loads none of the person's, and only once that one came up are they stopped (startup_failed). When it does not
  come up either, it was not theirs, and nothing is stopped. A start that is closed before its first answer, the server
  running, failed for nobody (closed).

A plugin's engine module may define register(api); api.route(method, path, handler) adds a handler served at
/freevideo/plugins/<id>/api/<path>. A handler that raises ERRORS_IN_A_ROW times running is reloaded once, then stopped.
Plain (not async) handlers run on a worker thread. A reload does not stop threads the old module started.

Requirements are never installed on the start path: an import that fails with a requirements.txt present waits for
started(), then a background thread installs what they need beyond the engine's environment (resolved against it,
held to its versions; into .deps, after the engine's packages on the path) and imports again.
"""
from __future__ import annotations

import contextlib
import contextvars
import errno
import functools
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path

from . import plugin_edit, plugin_guard, plugin_rules, plugin_video_kit
from .app_control import annotate, refused
from .file_ops import in_use
from .picture_open import MOST_PIXELS
from .plugin_registry import ALSO, LOCALES, PERMISSIONS, tongues as _i18n  # noqa: F401 - ALSO, LOCALES: read by plugin_refuse and the tests

API = 2            # the newest plugin interface
APIS = (1, API)    # what this FreeVideo runs: a plugin.json "api"
# What interface 2 lets a node take and make, in one place: the page gets them with the node list. How many files an input takes
# is the author's to say: these numbers are far above any real use and only stop a wrong one. Files are read where they are, so
# neither their size nor their length has a limit. `json`: of one request, which holds all its texts. `pixels`: the guard
# against a small file that opens into an enormous picture, as everywhere in FreeVideo; PIL then has it in the plugin's own code too.
LIMITS = dict(per_port=1000, ports=100, pixels=MOST_PIXELS, made_per_port=1000, words=1024 * 1024, json=1024 * 1024)
OWNER = r'[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,38}'
BARE = re.compile(r'[a-z0-9][a-z0-9-]{0,63}')
ID = re.compile(OWNER + r'/[a-z0-9][a-z0-9-]{0,63}')
OFFICIAL_OWNER = 'freevideo'


def plugin_id(value):
    """`value` as an id: <owner>/<name> as it is, a bare name (before ids had an owner) as freevideo/<name>; else None."""
    if isinstance(value, str):
        if ID.fullmatch(value):
            return value
        if BARE.fullmatch(value):
            return OFFICIAL_OWNER + '/' + value
    return None


def folder_name(value):
    """The folder an id is kept in: <owner>__<name> (neither part has an underscore)."""
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError('not a plugin id: %r' % (value,))
    return value.replace('/', '__')


def id_of_folder(name):
    """The id of a folder named <owner>__<name>, or of one with a bare name (freevideo/<name>); else None."""
    if isinstance(name, str) and name.count('__') == 1:
        value = name.replace('__', '/')
        return value if ID.fullmatch(value) else None
    return plugin_id(name) if isinstance(name, str) and BARE.fullmatch(name) else None


def folder_of(value):
    """The folder of the plugin `value` here: <owner>__<name>, or the bare name an official one, or one installed
    before ids had an owner, still has; None for no id."""
    value = plugin_id(value)
    if value is None:
        return None
    for base in (official_root(), root()):
        for name in (folder_name(value), value.split('/', 1)[1] if value.startswith(OFFICIAL_OWNER + '/') else None):
            if name and (base / name).is_dir():
                return base / name
    return root() / folder_name(value)
KINDS = ('feature', 'setting', 'model', 'node')
STATE_FILE = '.state.json'
STATE_LOCK = '.state.lock'      # held(): what two programs on this computer both keep to
LOCK_SECONDS = 10       # a change takes milliseconds; a holder this slow is stuck
STARTING = '.starting'
GOOD_START = '.good_start'
DEPS = '.deps'
ERRORS_IN_A_ROW = 3
ERROR_LINES = 20
REPORT_CHARACTERS = 4000
REPAIR_SECONDS = 600
SAFE_REASONS = ('import_failed', 'repeated_errors', 'startup_failed', 'core_blocked', 'core_changed')

_lock = threading.RLock()
INDEX_LOCK = '.index.lock'      # held_index()
_index_lock = threading.Lock()
_holding = []      # not empty while this program has STATE_LOCK (only read and changed under _lock)


_home = contextvars.ContextVar('freevideo_plugins_of', default=None)


@contextlib.contextmanager
def of(home):
    """Within it, everything here reads the plugins of the installation in `home`: for the launcher, whose own process belongs to
    no installation (FREEVIDEO_HOME is not set in it)."""
    token = _home.set(home)
    try:
        yield
    finally:
        _home.reset(token)


def root(home=None):
    """The plugins folder; `home` names the installation's folder when the caller is not that installation's engine."""
    custom = os.environ.get('FREEVIDEO_PLUGINS_DIR')
    if custom:
        return Path(custom).expanduser()
    home = home if home is not None else _home.get()
    if home is not None:
        return Path(home) / 'plugins'
    from .paths import data_root
    return data_root() / 'plugins'


# ---------------------------------------------------------------- manifest

def _https(value):
    """An https address without a user name or password, or None."""
    if not isinstance(value, str) or len(value) > 500:
        return None
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password:
        return None
    return value


def _inside(folder, relative):
    """`relative` as a path inside `folder` (no '..', not absolute, no link out), or None."""
    if not isinstance(relative, str) or not relative or relative.startswith(('/', '\\')) or ':' in relative:
        return None
    path = (folder / relative).resolve()
    try:
        path.relative_to(folder.resolve())
    except ValueError:
        return None
    return path


def _manifest_value(folder):
    """The manifest as written (plugin.json, or pyproject.toml's [tool.freevideo] with [project]'s name, version,
    description and urls), or raises ValueError('manifest')."""
    folder = Path(folder)
    value = None
    if (folder / 'plugin.json').is_file():
        try:
            value = json.loads((folder / 'plugin.json').read_text(encoding='utf-8'))
        except (OSError, ValueError, RecursionError) as error:      # RecursionError: nested without end
            raise ValueError('manifest') from error
    elif (folder / 'pyproject.toml').is_file():
        try:
            data = plugin_rules.toml((folder / 'pyproject.toml').read_text(encoding='utf-8'))
        except (OSError, ValueError, RecursionError) as error:
            raise ValueError('manifest') from error
        tool, project = (data.get(key) if isinstance(data.get(key), dict) else {} for key in ('tool', 'project'))
        value = tool.get('freevideo')
        if isinstance(value, dict):
            value = dict(value)
            value.setdefault('name', project.get('name'))
            value.setdefault('version', project.get('version'))
            value.setdefault('description', project.get('description'))
            urls = project.get('urls') or {}
            if isinstance(urls, dict):
                value.setdefault('issues', urls.get('Issues') or urls.get('issues'))
                value.setdefault('homepage', urls.get('Homepage') or urls.get('homepage'))
    if not isinstance(value, dict):
        raise ValueError('manifest')
    return value


def _from_freevideo(folder, the_id):
    """Whether a plugin with FreeVideo's owner that is in the plugins folder, or kept there as the version before, is on record as
    FreeVideo's: put in from the signed list, which takes that owner from FreeVideo alone, or from FreeVideo's own account on GitHub."""
    if folder.parent not in (root(), root() / '.previous'):
        return False
    from . import plugin_github
    entry = read_state().get(the_id)
    came = [entry.get(key) for key in ('source', 'previous_source')] if isinstance(entry, dict) else []
    return any(isinstance(one, dict) and (one.get('kind') == 'registry' or one.get('kind') == 'github' and plugin_github.freevideos(one.get('url'))) for one in came)


def read_manifest(folder, ours=False):
    """The manifest's fields, or raises ValueError with a machine reason. `ours`: it is being put in, and where it comes from
    may use FreeVideo's owner (_from_freevideo says so of one that is in)."""
    folder = Path(folder)
    value = _manifest_value(folder)
    the_id = plugin_id(value.get('id'))
    if the_id is None or the_id != id_of_folder(folder.name):
        raise ValueError('manifest')
    for key in ('name', 'version'):
        if not isinstance(value.get(key), str) or not value[key].strip():
            raise ValueError('manifest')
    from . import plugin_accelerations, plugin_adds, plugin_registry, plugin_usage, plugin_workflows
    if folder.parent.resolve() != official_root().resolve():
        # Outside FreeVideo's own folder, an id with FreeVideo's owner, or FreeVideo's words in a name or a bare id (one
        # from before ids had an owner, read as freevideo/<name> but not FreeVideo's), is someone passing as FreeVideo.
        owner, rest = the_id.split('/', 1)
        if BARE.fullmatch(value['id']):
            borrowed = plugin_registry.impersonation(rest + '/' + rest, value['name'])
        else:
            borrowed = plugin_registry.impersonation(the_id, value['name']) or owner in plugin_registry.OFFICIAL_OWNERS and not (
                owner == 'freevideo' and (ours or _from_freevideo(folder, the_id)))
        if borrowed:
            raise ValueError('impersonation')
    web, engine = value.get('web') or {}, value.get('engine') or {}
    kinds = value.get('kinds') if isinstance(value.get('kinds'), list) else []
    return dict(
        # The words FreeVideo shows of it (its source tag "Plugin · <name>" among them): no control or self-hiding
        # characters, so nothing reads backwards (a folder installed here never passes the registry's check).
        id=the_id, name=plugin_registry.plain_text(value['name']).strip()[:80] or the_id, version=value['version'].strip()[:40], api=value.get('api'),
        author=plugin_registry.plain_text(value.get('author') or '').strip()[:80] or None,
        description=plugin_registry.plain_text(value.get('description') or '').strip()[:300] or None,
        kinds=[kind for kind in kinds if kind in KINDS],
        web_entry=web.get('entry') if isinstance(web, dict) and _inside(folder, web.get('entry')) else None,
        web_files=_web_files(folder, web),
        engine_entry=engine.get('entry') if isinstance(engine, dict) and _inside(folder, engine.get('entry')) else None,
        report_url=_https(value.get('issues')) or _https(value.get('homepage')),
        i18n=_i18n(value.get('i18n'), None if folder.parent.resolve() == official_root().resolve() else '%s/%s' % (value['id'], value['id']) if BARE.fullmatch(value['id']) else the_id),
        usage=plugin_usage.read(folder, value.get('usage')),
        icon=_icon(folder, value.get('icon')),
        workflows=plugin_workflows.shown(folder) if value.get('workflows') else [],
        skills=value.get('skills') if isinstance(value.get('skills'), list) else [],       # plugin_skills reads them
        **(dict(accelerations=plugin_accelerations.read(value['accelerations'])) if value.get('accelerations') else {}),
        **(dict(schemes=value['schemes']) if isinstance(value.get('schemes'), list) and value['schemes'] else {}),
        based_on=_based_on(value.get('based_on')),
        models=_models(value), adds=plugin_adds.of(value),
        installed_at=_installed_at(folder), **_needs(value), **_requirements(value))


def _needs(value):
    """The plugins it needs beside it (plugin_needs), only where it names some; written wrongly it makes the manifest unusable, as its models do."""
    from . import plugin_needs
    try:
        needs = plugin_needs.declared(value)
    except ValueError as error:
        raise ValueError('manifest') from error
    return dict(needs=needs) if needs else {}


def _requirements(value):
    """Which file names its packages (plugin_requirements.named), only where it says so; written wrongly as with its models."""
    from . import plugin_requirements
    try:
        named = plugin_requirements.named(value)
    except ValueError as error:
        raise ValueError('manifest') from error
    return dict(requirements=named) if value.get('requirements') is not None else {}


def _models(value):
    """The model files it declares (plugin_models); one that is not usable makes the manifest unusable, as in any file of
    this interface: a plugin that asks for the wrong file is told so when it is made, not by a person's failed run."""
    from . import plugin_models
    try:
        return plugin_models.declared(value)
    except ValueError as error:
        raise ValueError('manifest') from error


MOST_WEB_FILES = 20


def _web_files(folder, web):
    """The page part's files in the order they load (web.files: scripts in web/ the entry needs), the entry last; [] when
    the plugin names none (only the entry loads). Anything not a script in its own web/ folder is left out."""
    if not isinstance(web, dict) or not isinstance(web.get('files'), list):
        return []
    entry = web.get('entry') if _inside(folder, web.get('entry')) else None
    found = []
    for item in web['files'][:MOST_WEB_FILES]:
        if isinstance(item, str) and item.replace('\\', '/').startswith('web/') and item.endswith('.js') and '..' not in item \
                and _inside(folder, item) and item != entry and item not in found:
            found.append(item.replace('\\', '/'))
    return found + [entry] if found and entry else []


def _based_on(value):
    """{id, version, author} of the plugin this one was made from (a remix: the AI starts from someone else's plugin and
    the card says so), or None; anything not that shape is left out."""
    if not isinstance(value, dict) or not isinstance(value.get('id'), str) or not ID.fullmatch(value['id']):
        return None
    return dict(id=value['id'], version=str(value.get('version') or '')[:40] or None, author=str(value.get('author') or '')[:80] or None)


def _icon(folder, value):
    """The manifest's icon path when it is a usable file (plugin_icon), else None: a bad icon never stops a plugin."""
    if value is None:
        return None
    from . import plugin_icon
    return value if plugin_icon.problem(folder, value) is None else None


def _installed_at(folder):
    try:
        return max(path.stat().st_mtime for path in (folder / 'plugin.json', folder / 'pyproject.toml') if path.exists())
    except (OSError, ValueError):
        return 0.


# ---------------------------------------------------------------- state

def _state_path():
    return root() / STATE_FILE


def _by_id(value):
    """{id: row} with a bare name's row read as freevideo/<name>'s (an <owner>/<name> row wins over its bare twin)."""
    if not isinstance(value, dict):
        return {}
    out = {}
    for key, row in value.items():
        the_id = plugin_id(key)
        if the_id is not None and (the_id == key or the_id not in out):
            out[the_id] = row
    return out


def _stored():
    """The rows as they are on the disk; {} when there are none, or when the file holds something else. OSError when the file is
    there and cannot be read: then what it holds is not known. Windows refuses a read for the moment another program
    puts a new file in its place, so a refusal is asked again."""
    for wait in (.02, .05, .1, .2, None):
        try:
            return _by_id(json.loads(_state_path().read_text(encoding='utf-8')))
        except FileNotFoundError:
            return {}
        except ValueError:
            return {}
        except PermissionError:
            if wait is None:
                raise
            time.sleep(wait)


def read_state():
    try:
        return _stored()
    except OSError:
        return {}


def keep(name, value):
    """One of the host's own files (`name`, in the plugins folder) written whole, under a temporary name of its own."""
    from .monitoring import save
    save(root() / name, value, plain_paths=False, durable=True)


def write_state(value):
    """The whole state, for a plugins folder of the caller's own. Where anyone else may change it: changing()."""
    keep(STATE_FILE, value)


@contextmanager
def held():
    """One change at a time to what is in the plugins folder, among this program's threads and the other programs on this
    computer (the engine, and one that installs or turns off a plugin while the engine is closed). Taken again inside
    itself it is the same one. Only for steps of milliseconds (a folder in use is waited for, _rename): never a download, an import or a question to the person.
    BlockingIOError (an OSError, as a full disk) when another program does not let go."""
    with _lock:
        if _holding:
            yield
            return
        with _file_lock(STATE_LOCK):
            _holding.append(True)
            try:
                yield
            finally:
                _holding.clear()


@contextmanager
def held_index():
    """As held(), for the signed index alone, which has a lock of its own: a start has _lock for as long as it imports
    plugins, and what the registry stops is written down at once, also when an import never ends."""
    with _index_lock, _file_lock(INDEX_LOCK):
        yield


@contextmanager
def _file_lock(name):
    from .locking import runtime_lock
    with ExitStack() as stack:
        try:
            stack.enter_context(runtime_lock(root() / name, inherit=False, wait_seconds=LOCK_SECONDS))
        except OSError as error:
            if error.errno not in NO_LOCKS:
                raise
            # A drive that has no locks at all: as good as before there was one.
        yield


NO_LOCKS = {getattr(errno, name) for name in ('ENOLCK', 'ENOTSUP', 'EOPNOTSUPP', 'ENOSYS') if hasattr(errno, name)}


@contextmanager
def changing():
    """The state, read, changed in place by the caller and written back as one step (held): what another program changed
    in the meantime is never written over. Nothing is written when nothing changed, or when the caller raises."""
    with held():
        state = _stored()
        before = json.dumps(state, sort_keys=True)
        yield state
        if json.dumps(state, sort_keys=True) != before:
            write_state(state)


def _entry(state, value):
    return state.setdefault(plugin_id(value) or value, {})


CORE_STOPS = ('core_blocked', 'core_changed')
OWN_FAULTS = ('import_failed', 'repeated_errors')   # stopped for its own errors: reload() tries it again


def _version_here(plugin_id):
    """The installed version of `plugin_id`, or None (not installed, or its manifest cannot be read)."""
    found = _folder_of(plugin_id)
    if not found:
        return None
    try:
        return read_manifest(found[0])['version']
    except ValueError:
        return None


def set_disabled(plugin_id, disabled, *, apply=True):
    """The person turns a plugin off or on. Turning it on also clears safe mode (the page's "turn on again"), except a
    stop for changing parts FreeVideo needs to run (CORE_STOPS): that version stays off, from the page, the API or an AI
    tool alike, until a new version is installed (safe mode is kept per version) and passes the checks again; then
    'core_stopped' is returned and nothing changes. Otherwise returns what apply_now says: True (it took effect now),
    'repairing', or False (no such plugin). apply=False only records it (an install: its engine part is imported by
    load_live once nothing is being made, never in the middle of a generation)."""
    plugin_id = _known(plugin_id)   # a bare name from before ids had an owner reads as freevideo/<name>
    with changing() as state:
        entry = _entry(state, plugin_id)
        safe = entry.get('safe_mode')
        if not disabled and isinstance(safe, dict) and safe.get('reason') in CORE_STOPS and safe.get('version') == _version_here(plugin_id):
            return 'core_stopped'
        entry['disabled'] = bool(disabled)
        if not disabled and plugin_id in ONE_PRESS:
            entry['installed'] = True    # turned on where it is missing (a card on a canvas): the same one press as Install
        if not disabled:
            entry.pop('safe_mode', None)
            entry.pop('queue_failures', None)   # its failed runs (plugin_node_run) are counted afresh
            _forget_repairs(entry)
    if not disabled:
        from . import plugin_row_actions
        plugin_row_actions.stays(plugin_id)      # uninstalled while in use, and wanted again before the start that removes it
    if not apply:
        return True
    try:
        return apply_now(plugin_id, not disabled)
    except Exception:
        # Could not be turned on at once: it stays off, as the page shows after its error.
        with changing() as state:
            _entry(state, plugin_id)['disabled'] = True
        raise


def official_off(plugin_id):
    """Whether the person turned this official plugin off (only while plugins are on: with them off, FreeVideo's own
    features are all there, as before plugins)."""
    plugin_id = _known(plugin_id)   # a bare name from before ids had an owner reads as freevideo/<name>
    from .plugin_routes import enabled
    if not enabled():
        return False
    entry = read_state().get(plugin_id)
    return isinstance(entry, dict) and bool(entry.get('disabled'))


def _folder_of(value):
    """(folder, official) of an installed plugin (an official one first, as discover reads them), or None. The folder is
    <owner>__<name>, or the bare name an official one, or one installed before ids had an owner, still has."""
    the_id = plugin_id(value)
    if the_id is None:
        return None
    bare = the_id.split('/', 1)[1] if the_id.startswith(OFFICIAL_OWNER + '/') else None
    for base, official in ((official_root(), True), (root(), False)):
        for name in (folder_name(the_id), bare):
            folder = base / name if name else None
            if folder is not None and folder.is_dir() and not folder.is_symlink():
                return folder, official
    return None


def _row(manifest):
    return dict(id=manifest['id'], version=manifest['version'], installed_at=manifest['installed_at'])


def _mark_loading(row, loading):
    """A plugin imported while FreeVideo runs is in `.starting` while it imports: a native crash there leaves it, and
    the next start stops it (startup_failed), as for one that crashes a start. Other rows already there are kept."""
    rows, failed = [], 0
    if loading:      # the person turned this one on themselves: it is not to be stopped for the start before any more
        _held_back[:] = [r for r in _held_back if r['id'] != row['id']]
    if _came_up and _held_back and not _stops_written():      # still no room: the marker is all that knows of them
        return
    if not _came_up:      # once it did, one that is there was left by a start before (plugins were closed at this one)
        try:
            value = json.loads((root() / STARTING).read_text(encoding='utf-8'))
            rows = [r for r in value.get('loaded') or [] if isinstance(r, dict) and r.get('id') != row['id']]
            failed = _failed_before(value)
        except (OSError, ValueError, AttributeError):
            rows = []
    if loading:
        rows.append(row)
    if rows:
        _write_starting(rows, failed, row['id'] if loading else None)
    else:
        try:
            (root() / STARTING).unlink()
        except OSError:
            pass


def _good(row, keep):
    """Adds a plugin that came up while FreeVideo runs to the last good start, or takes one turned off out of it (turned
    on again later, it is a suspect again)."""
    good = _last_good()
    if good is None:
        return
    good.pop(row['id'], None)
    if keep:
        good[row['id']] = dict(version=row['version'], installed_at=row['installed_at'])
    _record_good_start([dict(row_, id=key) for key, row_ in good.items()])


def apply_now(plugin_id, on):
    """Turned on or off, a plugin takes effect at once, without a restart. Off: its routes,
    nodes and dubbing voices go (threads it started and a dubbing run already going finish). On: it is imported again
    and they come back. Returns True, 'repairing' when its requirements are being installed first (it comes on when they
    are; if it still cannot load it is stopped, import_failed), or False when there is no such plugin. A load that fails
    otherwise raises, after its error is recorded for "tell the author"."""
    plugin_id = _known(plugin_id)   # a bare name from before ids had an owner reads as freevideo/<name>
    found = _folder_of(plugin_id)
    if found is None:
        return False
    folder, official = found
    from .dubbing import backends
    with _lock:
        if not on:
            loaded = _loaded.pop(plugin_id, None)
            if loaded is None and official:   # not loaded by the host (plugins were turned on after the voice registered)
                manifest = read_manifest(folder)
                loaded = _import(manifest, folder) if manifest['engine_entry'] else None
            for name, spec in (loaded.api.dubbing.items() if loaded is not None else ()):
                backends.unregister(name, spec)
            if not official:
                _good(dict(id=plugin_id), False)
                if loaded is not None:   # its engine part ran: threads it started end only with a restart
                    from . import plugin_restart
                    plugin_restart.note(plugin_id, (getattr(loaded, 'manifest', None) or {}).get('name'), 'person',
                                        getattr(loaded, 'folder', None))
            return True
        from . import plugin_restart
        plugin_restart.lifted(plugin_id)
        manifest = read_manifest(folder)
        if not manifest['engine_entry'] or not _may_run(manifest):
            return True   # nothing to import: a page-only plugin, or one withdrawn or this FreeVideo cannot run (its row says)
        row = _row(manifest)
        if not official:
            _mark_loading(row, True)
        try:
            loaded = _import(manifest, folder)
        except Exception as error:   # noqa: BLE001
            if not official and _names_packages(folder) and not _repaired(plugin_id, manifest['version'], 'import'):
                _repairing.add(plugin_id)
                threading.Thread(target=_repair_then_load, args=(manifest, folder, error), name='plugin-repair',
                                 daemon=True).start()
                return 'repairing'
            record_error(plugin_id, 'load', error, folder, manifest['version'])
            raise
        finally:
            if not official:
                _mark_loading(row, False)
        _loaded[plugin_id] = loaded
        for name, spec in loaded.api.dubbing.items():
            backends.register(name, spec)
        if not official:
            _good(row, True)
        return True


def _may_run(manifest):
    """Whether its state lets it run now (enabled or trial): not turned off, withdrawn (takedown), stopped or
    incompatible. Checked again by everything that imports a plugin while FreeVideo runs."""
    entry = read_state().get(manifest['id'])
    return _state_of(manifest, entry if isinstance(entry, dict) else {}) in ('enabled', 'trial')


def puts_cards(plugin_id, folder):
    """Whether its workflows can be put on the canvas: its code runs, or it has none and is on."""
    if plugin_id in _loaded:
        return True
    try:
        manifest = read_manifest(folder)
    except (OSError, ValueError):
        return False
    return not manifest['engine_entry'] and _may_run(manifest)


def _repair_then_load(manifest, folder, error):
    """A plugin turned on while FreeVideo runs whose import failed: its requirements are installed once, then it is
    imported (in the start marker meanwhile); one that still fails is stopped (import_failed). Turned off, withdrawn or
    stopped meanwhile, it is not imported."""
    try:
        _repair_then_load_once(manifest, folder, error)
    finally:
        _repairing.discard(manifest['id'])


def _repair_then_load_once(manifest, folder, error):
    plugin_id = manifest['id']
    _repaired_once(plugin_id, manifest['version'], 'import')
    put = _installed_at(folder)
    if repair_requirements(folder):
        row = _row(manifest)
        with _lock:
            if not _may_run(manifest):
                return
            _mark_loading(row, True)
            try:
                loaded = _import(manifest, folder)
            except Exception as again:   # noqa: BLE001
                error = again
            else:
                _loaded[plugin_id] = loaded
                _good(row, True)
                return
            finally:
                _mark_loading(row, False)
    elif _installed_at(folder) != put:      # uninstalled or replaced meanwhile: this says nothing of what is there now
        return
    else:
        error = unrepaired(error, folder, plugin_id, 'import')
    record_error(plugin_id, 'load', error, folder, manifest['version'])
    stop(plugin_id, 'import_failed', manifest['version'], offline=getattr(error, 'network', False), lacks=_computer_lacks(error))


def _computer_lacks(error):
    """What kept a plugin from loading that is no fault of its own (stop's `lacks`), or None."""
    from .plugin_node_run import memory_short
    return getattr(error, 'lacks', None) or ('windows' if refused(error) else 'memory' if memory_short(error) else None)


def stop(plugin_id, reason, version, *, at=None, offline=False, lacks=None):
    """`offline`: only a connection for its packages was missing, so the next start tries it again (_retry_offline). `lacks`: what
    its packages could not be installed for, 'connection' or 'space', or 'windows', which refused to load a file of it, for the page to say;
    'turn' (another plugin's were being installed) and 'memory' (none was left to load it) only say that it is not broken."""
    with changing() as state:
        _entry(state, plugin_id)['safe_mode'] = dict(reason=reason, at=int(at if at is not None else time.time()),
                                                     version=version, **(dict(offline=True) if offline else {}), **(dict(lacks=lacks) if lacks else {}))


def _retry_offline():
    def waiting(state):
        return [entry for entry in state.values() if isinstance(entry, dict) and isinstance(entry.get('safe_mode'), dict)
                and entry['safe_mode'].get('offline') is True]
    if waiting(read_state()):
        with changing() as state:
            for entry in waiting(state):
                entry.pop('safe_mode')


# ---------------------------------------------------------------- errors

def _redactor():
    """The same path replacements as the diagnostic report; user names in paths go with the home folder."""
    from .diagnostics import Redactor
    pairs = []
    try:
        pairs.append((str(Path.home()), '<HOME>'))
    except (OSError, RuntimeError):
        pass
    try:
        from .paths import data_root
        pairs.append((str(data_root()), '<FREEVIDEO>'))
    except Exception:   # noqa: BLE001
        pass
    return Redactor(pairs)


def describe_error(error, folder):
    """The exception's type and first line, and the call lines inside the plugin's own folder (relative to it), at most
    ERROR_LINES; paths of this computer replaced."""
    folder = Path(folder).resolve()
    lines = []
    for frame in traceback.extract_tb(error.__traceback__):
        try:
            relative = Path(frame.filename).resolve().relative_to(folder)
        except (ValueError, OSError):
            continue
        lines.append('  %s:%d in %s' % (relative.as_posix(), frame.lineno, frame.name))
    first = (str(error).strip().splitlines() or [''])[0][:200]
    redactor = _redactor()
    # The message goes through the diagnostic report's whole redaction (paths on any drive, file names, addresses,
    # keys in URLs); the call lines are already relative to the plugin's folder.
    head = redactor.text(type(error).__name__ + (': ' + first if first else ''))
    return '\n'.join([head] + lines[-(ERROR_LINES - 1):])


def record_error(plugin_id, stage, error, folder, version):
    if isinstance(error, ImportError):      # a library Windows refused to load: said so, not only that it did not load
        annotate(error)
    told = describe_error(error, folder)
    with changing() as state:
        _entry(state, plugin_id)['last_error'] = dict(stage=stage, error=told, at=int(time.time()), version=version)


# ---------------------------------------------------------------- loading

NODE_NAME = re.compile(r'[a-z][a-z0-9_]{0,47}')
# Input and output types of a node card. v1 runs nodes whose inputs are values only and that leave the graphics card
# alone; media inputs and nodes that use the card run through the canvas's queue (not yet here).
VALUE_TYPES = ('text', 'number', 'choice', 'boolean', 'color', 'time')
COLOR = re.compile(r'#[0-9a-f]{6}')     # the one way a colour is written: the page sends it so, and a node gets it so
CLOCK = re.compile(r'(?:(\d{1,2}):(?=\d{1,2}:))?(?:(\d{1,4}):(?=\d))?(\d{1,5}(?:[.,]\d{1,6})?)', re.ASCII)     # 5, 5.5, 0:05.5, 1:02:03
TIME_MOST = 100 * 3600     # seconds
PICKS = plugin_edit.PICKS
MEDIA_TYPES = ('image', 'video', 'audio', 'file', 'mask')   # a file is a path to something the person picked (a port's `accept` names its extensions)
NODE_SECONDS = 60


LANGUAGE = re.compile(r'[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})?')
MOST_LANGUAGES = 32     # read of one name: well above the interface's own languages, or the last written ones are lost without a word


def _line(value):
    """What a node does, in one line of each language; None for what cannot be shown: no plugin fails over it."""
    if isinstance(value, dict):
        value = {key: ' '.join(text.split()) for key, text in value.items() if isinstance(text, str)}
    try:
        return _label(value if isinstance(value, dict) else ' '.join(value.split()) if isinstance(value, str) else '', '', HINT) or None
    except ValueError:
        return None


def _label(value, fallback, limit=60):
    """A name shown to people: a string, or {language: string} (the page shows its own language, else `en`: the first one given
    where that is missing)."""
    if isinstance(value, dict):
        rows = {str(key): str(text).strip()[:limit] for key, text in list(value.items())[:MOST_LANGUAGES]
                if LANGUAGE.fullmatch(str(key)) and isinstance(text, str) and text.strip()}
        if not rows:
            return str(fallback or '')[:limit]
        rows.setdefault('en', next(iter(rows.values())))
        numbers = value.get('values')
        if isinstance(numbers, dict):
            # What fills the {name} places of the sentences (a size, a count): short text or numbers, the page fills them in.
            kept = {str(key)[:40]: (text.strip()[:200] if isinstance(text, str) else text)
                    for key, text in list(numbers.items())[:8]
                    if re.fullmatch(r'\w{1,40}', str(key)) and (isinstance(text, str) or type(text) is int or type(text) is float and math.isfinite(text))}      # Infinity is no JSON a page can read
            if kept:
                rows['values'] = kept
        return rows
    return str(value or fallback)[:limit]


# What a person wants to do, by which nodes are found where many are installed. One that names no group, or one that a later
# FreeVideo has, stands with the others: the plugin loads all the same.
CATEGORIES = ('content', 'look', 'sound', 'text', 'export', 'guide')
# What of FreeVideo's own a node may stand in for: it is offered on that key's place while its plugin is on, and FreeVideo's own is
# back when it is turned off or removed. Only for a plugin the signed list allows it to (plugin_catalog.stands_in).
REPLACES = ('redraw-area',)
HINT = 80        # characters of the line that says what a node does, in each language
PLACEHOLDER = 80        # characters of the example in an empty box, in each language; the page cuts it to the box's width, with …


# The keys a port may carry. Interface 1 ignores any other (left_out says which, for the maker's check); interface 2 refuses
# it, so a misspelt "optional" is not lost.
NEWER_KEYS = ('optional', 'many', 'of', 'as', 'main', 'when', 'group', 'unit', 'ring', 'placeholder', 'english', 'lines', 'longest',
              'hints', 'ends', 'guide', 'stay', 'find')      # read from interface 2 on
PORT_KEYS = ('name', 'type', 'label', 'default', 'options', 'accept', 'min', 'max', 'step') + NEWER_KEYS
MOST_OPTIONS = 1000        # of one choice
MATERIAL = ('image', 'video', 'audio', 'mask')     # what is linked in; every other input is a setting on the card
MAIN_SETTINGS = 3          # settings shown on a selected card
GUIDES = ('pose', 'depth', 'lines', 'other')     # what a picture or video is that is made to lead a generation, not to be watched
LINES = (2, 8)             # how high a text's own box may be
HINTS = ('kanji_in_japanese',)     # what the page itself can see in a text while it is written, and then say
EXAMPLE = re.compile(r'(?i)[a-z0-9_][a-z0-9._-]*(?:/[a-z0-9_][a-z0-9._-]*){0,3}\.(?:png|jpg|jpeg|webp)')

EXAMPLE_BYTES = 1024 * 1024


def _cut(value, limit, pointed, what):
    """`value` as _label has it, its words cut to `limit`; None when it has none. What was cut is told to the maker's check (`pointed`)."""
    texts = [text for key, text in value.items() if key != 'values'] if isinstance(value, dict) else [value]
    if any(isinstance(text, str) and len(text.strip()) > limit for text in texts):
        pointed.append(('%s has more than %d characters, and the rest is not shown' % (what, limit), 'fewer words'))
    return _label(value, '', limit) or None


def _interface_2(row, port, *, inputs, pointed):
    """The keys of interface 2 on one port: optional, many, a mask's picture (of), a text output shown as a card (as), the
    main result or a common setting (main), how a setting is shown (when, group, unit, ring, placeholder, ends), words a node
    reads in English only (english), and a text written in a box of its own over the settings (lines), which a text card may
    be linked into, with how long it may be (longest) and what is said about it while it is written (hints). `guide` on a
    picture or video output says it leads a generation and is no work of its own: a kind of GUIDES, any other word is "other"."""
    unknown = sorted(set(row) - set(PORT_KEYS))
    if unknown:
        raise ValueError('port %s: unknown key %s' % (port['name'], ', '.join(map(str, unknown[:3]))))
    kind = port['type']
    if 'optional' in row:
        if not isinstance(row['optional'], bool) or not inputs or kind not in MEDIA_TYPES + PICKS:
            raise ValueError('port %s: optional is true or false, on a media input (a value has its default)' % port['name'])
        if row['optional']:
            port['optional'] = True
    if 'many' in row:
        many = row['many']
        if kind not in ('image', 'video', 'audio') or not isinstance(many, dict) or set(many) - ({'min', 'max'} if inputs else {'max'}):
            raise ValueError('port %s: many is {min, max} on an input, {max} on an output, of pictures, videos or sounds' % port['name'])
        least, most = many.get('min', 1), many.get('max')
        if type(most) is not int or not 1 <= most <= LIMITS['per_port' if inputs else 'made_per_port'] or type(least) is not int or not 0 <= least <= most:
            raise ValueError('port %s: many needs a max up to %d and a min no more than it' % (port['name'], LIMITS['per_port' if inputs else 'made_per_port']))
        if 'optional' in row:
            raise ValueError('port %s: many and optional cannot be used together (min 0 says it may be empty)' % port['name'])
        port['many'] = dict(min=least, max=most) if inputs else dict(max=most)
    if 'as' in row:
        if inputs or kind != 'text' or row['as'] not in ('card', 'note'):
            raise ValueError('port %s: as is "card" or "note", on a text output' % port['name'])
        port['as'] = row['as']
    if 'guide' in row:
        if inputs or kind not in ('image', 'video') or not isinstance(row['guide'], str) or not row['guide']:
            raise ValueError('port %s: guide is %s, on a picture or video output' % (port['name'], ', '.join(GUIDES)))
        port['guide'] = row['guide'] if row['guide'] in GUIDES else 'other'
    if 'of' in row and not (inputs and kind in ('mask',) + PICKS):
        raise ValueError('port %s: of is for a mask, range or move input' % port['name'])
    if 'stay' in row:
        if not inputs or kind != 'move' or not isinstance(row['stay'], bool):
            raise ValueError('port %s: stay is true or false, on a move input: what is marked may be left where it is' % port['name'])
        if row['stay']:
            port['stay'] = True
    if 'find' in row:
        if not inputs or kind not in ('mask', 'move') or not isinstance(row['find'], str):
            raise ValueError('port %s: find names the text input that says what to find, on a mask or a move of a video' % port['name'])
        port['find'] = row['find']
    if inputs and kind in MEDIA_TYPES + PICKS and row.get('default') is not None:
        # A file nobody chose would be read for the plugin; an empty input reaches it as None.
        raise ValueError('port %s: a media input has no default' % port['name'])
    if kind in ('mask',) + PICKS and inputs:
        port['of'] = row.get('of')
        if not isinstance(port['of'], str):
            raise ValueError('port %s: of names the input %s' % (port['name'], 'picture or video the mask is painted on' if kind == 'mask' else 'video it is chosen on'))
    name, setting = port['name'], inputs and kind not in MATERIAL + PICKS
    if 'main' in row:
        if not isinstance(row['main'], bool) or (inputs and not setting) or kind == 'mask':
            raise ValueError('port %s: main is true or false, on a setting or on an output that is not a mask' % name)
        port['main'] = row['main']
    for key in ('when', 'group', 'unit', 'ring', 'placeholder', 'lines', 'longest', 'hints', 'ends'):
        if key in row and not setting and (key, kind) != ('longest', 'range'):
            raise ValueError('port %s: %s is for a setting' % (name, key))
    if 'english' in row:
        if not isinstance(row['english'], bool) or not inputs or kind != 'text':
            raise ValueError('port %s: english is true or false, on a text input' % name)
        if row['english']:
            port['english'] = True
    if 'group' in row:
        if not isinstance(row['group'], (str, dict)) or not row['group']:
            raise ValueError('port %s: group is a name or {"en": …, "zh": …}' % name)
        port['group'] = _label(row['group'], '', 40)
    if 'unit' in row:
        if kind != 'number' or not isinstance(row['unit'], (str, dict)):
            raise ValueError('port %s: unit is a few characters, or {"en": …, "zh": …}, on a number' % name)
        if unit := _cut(row['unit'], 8, pointed, 'the unit of ' + name):
            port['unit'] = unit
    if 'placeholder' in row:
        if kind not in ('text', 'time') or not isinstance(row['placeholder'], (str, dict)):
            raise ValueError('port %s: placeholder is a few words, or {"en": …, "zh": …}, on a text or a time' % name)
        if words := _cut(row['placeholder'], PLACEHOLDER, pointed, 'the placeholder of ' + name):
            port['placeholder'] = words
    said = lambda one: isinstance(one, (str, dict)) and bool(_label(one, ''))
    if 'lines' in row:
        if kind != 'text' or type(row['lines']) is not int or not LINES[0] <= row['lines'] <= LINES[1] or 'when' in row:
            raise ValueError('port %s: lines is %d to %d, on a text that is always shown' % ((name,) + LINES))
        port['lines'] = row['lines']
    if 'longest' in row and kind == 'range':
        if type(row['longest']) not in (int, float) or not 0 < row['longest'] < TIME_MOST:
            raise ValueError('port %s: longest is a number of seconds above 0' % name)
        port['longest'] = row['longest']
    elif 'longest' in row:
        if kind != 'text' or type(row['longest']) is not int or not 1 <= row['longest'] <= LIMITS['words']:
            raise ValueError('port %s: longest is a number of characters up to %d, on a text' % (name, LIMITS['words']))
        port['longest'] = row['longest']
    if 'hints' in row:
        hints = row['hints']
        if 'lines' not in port or not isinstance(hints, dict) or not hints or set(hints) - set(HINTS) or not all(map(said, hints.values())):
            raise ValueError('port %s: hints is {%s: words}, on a text with lines' % (name, ' or '.join(HINTS)))
        port['hints'] = {key: _cut(one, 120, pointed, 'what is said about ' + name) for key, one in hints.items()}
    if 'ends' in row:
        ends = row['ends']
        if 'min' not in port or 'max' not in port or port['min'] >= port['max'] or 'when' in row or 'ring' in row or not isinstance(ends, (list, tuple)) \
                or len(ends) != 2 or not all(map(said, ends)):
            raise ValueError('port %s: ends is the words at the least and at the most, on a number with a min and a max' % name)
        port['ends'] = [_cut(one, 12, pointed, 'an end of ' + name) for one in ends]
    if 'ring' in row:
        ring = row['ring']
        if kind != 'number' or not isinstance(ring, dict) or set(ring) != {'x', 'y'} or not all(isinstance(one, str) for one in ring.values()):
            raise ValueError('port %s: ring is {"x": setting, "y": setting}, on a number' % name)
        port['ring'] = dict(ring)
    if 'when' in row:
        if not isinstance(row['when'], dict) or not row['when'] or 'default' not in row and kind not in ('file', 'time'):
            raise ValueError('port %s: when is {setting: value or values}, on a setting with a default (a file has none, a time needs none)' % name)
        port['when'] = {key: list(found) if isinstance(found, (list, tuple)) else [found] for key, found in row['when'].items()}


def _agent(rows, interface):
    """({name, label} or None, the other inputs): an input of the type "agent" holds nothing. It says that the person's own AI agent can be
    linked to the node's card, and then answers what the run asks (plugin_finds, plugin_ask) in place of the model on this computer."""
    rows = list(rows) if isinstance(rows, (list, tuple)) else rows
    found = [row for row in rows if isinstance(row, dict) and row.get('type') == 'agent'] if isinstance(rows, list) else []
    if not found:
        return None, rows
    row, others = found[0], [one for one in rows if not any(one is row for row in found)]
    if interface < 2:
        raise ValueError('port %s: agent needs "api": 2 in plugin.json' % str(row.get('name'))[:60])
    if len(found) > 1 or not NODE_NAME.fullmatch(str(row.get('name', ''))) or set(row) - {'name', 'type', 'label', 'optional'} or row.get('optional', True) is not True \
            or any(isinstance(one, dict) and one.get('name') == row['name'] for one in others):
        raise ValueError('an agent input is {name, type, label}, one of a node and with a name of its own; it may always be left open')
    return dict(name=row['name'], label=_label(row.get('label'), 'Agent')), others


def _ports(value, *, inputs, api=1, pointed=None):
    """[{name, type, label, default?, options?, option_labels?, accept?, min?, max?, step?}] or raises ValueError. A label is a string or
    {language: string}; a choice's options are strings or {value, label}; a file port lists the extensions it takes. `pointed`, a
    list, gets (problem, fix) of words that do not fit: they are cut, and the plugin loads."""
    pointed = [] if pointed is None else pointed
    if not isinstance(value, (list, tuple)):
        raise ValueError('%s must be a list' % ('inputs' if inputs else 'outputs'))
    ports = []
    for row in value:
        if not isinstance(row, dict) or not NODE_NAME.fullmatch(str(row.get('name', ''))):
            raise ValueError('%s %r: name is lowercase letters, digits and _, a letter first, at most 48'
                             % ('input' if inputs else 'output', str(row.get('name') if isinstance(row, dict) else row)[:60]))
        kind = row.get('type')
        if kind in ('mask', 'color', 'time') + PICKS and api < 2:
            raise ValueError('port %s: %s needs "api": 2 in plugin.json' % (row['name'], kind))
        if kind not in VALUE_TYPES + MEDIA_TYPES + (PICKS if inputs else ()):
            raise ValueError('port %s: type is one of %s, not %r' % (row['name'], ', '.join(VALUE_TYPES + MEDIA_TYPES + (PICKS if inputs else ())), str(kind)[:20]))
        port = dict(name=row['name'], type=kind, label=_label(row.get('label'), row['name']))
        if inputs and 'default' in row:
            port['default'] = row['default']
        if kind == 'choice':
            options = row.get('options')
            if not isinstance(options, (list, tuple)) or not options:
                raise ValueError('port %s: a choice needs its options, a list' % row['name'])
            if api >= 2 and len(options) > MOST_OPTIONS:
                raise ValueError('port %s: a choice has at most %d options and this one has %d; split it into two choices, or take a file or a text'
                                 % (row['name'], MOST_OPTIONS, len(options)))
            values, labels = [], {}
            for option in list(options)[:MOST_OPTIONS]:
                if isinstance(option, dict):
                    if not isinstance(option.get('value'), str):
                        raise ValueError('port %s: an option needs a value, a text' % row['name'])
                    values.append(option['value'])
                    labels[option['value']] = _label(option.get('label'), option['value'])
                elif isinstance(option, str):
                    values.append(option)
                else:
                    raise ValueError('port %s: an option is a text or {value, label}, not %r' % (row['name'], str(option)[:20]))
            port['options'] = values
            if labels:
                port['option_labels'] = labels
        if kind == 'color':
            if not inputs or not isinstance(row.get('default'), str) or not COLOR.fullmatch(row['default']):
                raise ValueError('port %s: color is a setting with a default such as "#ff8800" (six lowercase digits)' % row['name'])
        if kind == 'time':
            if not inputs or row.get('default') is not None and (type(row['default']) not in (int, float) or not 0 <= row['default'] < TIME_MOST):
                raise ValueError('port %s: time is a setting; its default is a number of seconds from 0 to 100 hours, or none at all' % row['name'])
            port['default'] = time_of(row.get('default'))
        if kind == 'number':
            for key in ('min', 'max', 'step'):
                if row.get(key) is not None:
                    value = row[key]
                    if type(value) not in (int, float) or value != value or abs(value) > 1e15:
                        raise ValueError('port %s: %s must be a number' % (row['name'], key))
                    port[key] = value
            if port.get('step') is not None and port['step'] <= 0:
                raise ValueError('port %s: step must be above 0' % row['name'])
            if 'min' in port and 'max' in port and port['min'] > port['max']:
                raise ValueError('port %s: min is above max' % row['name'])
        if kind == 'file':
            accept = row.get('accept')
            if not isinstance(accept, (list, tuple)) or not accept or len(accept) > 8 \
                    or not all(isinstance(a, str) and re.fullmatch(r'\.[a-z0-9]{1,8}', a) for a in accept):
                raise ValueError('port %s: a file needs accept, a list of 1 to 8 lowercase endings such as [".cube"]' % row['name'])
            port['accept'] = list(accept)
        if api >= 2:
            _interface_2(row, port, inputs=inputs, pointed=pointed)
        ports.append(port)
    names = [port['name'] for port in ports]
    twice = next((name for name in names if names.count(name) > 1), None)
    if twice:
        raise ValueError('two %s are named %s' % ('inputs' if inputs else 'outputs', twice))
    if api >= 2:
        if len(ports) > LIMITS['ports']:
            raise ValueError('a node has at most %d inputs and %d outputs' % (LIMITS['ports'], LIMITS['ports']))
        shown = {port['name']: port['type'] for port in ports if port['type'] in ('image', 'video') and 'many' not in port}
        for port in ports:
            if inputs and port['type'] == 'mask' and port['of'] not in shown:
                raise ValueError('port %s: of names the input picture or video the mask is painted on (one, not many)' % port['name'])
            if inputs and port['type'] in PICKS and shown.get(port['of']) != 'video':
                raise ValueError('port %s: of names the input video it is chosen on (one, not many)' % port['name'])
            if inputs and port['type'] == 'mask' and shown[port['of']] == 'video':
                port['over'] = 'video'
            if 'find' in port and (shown.get(port['of']) != 'video' or port['type'] == 'move' and not port.get('stay')
                                   or not any(other['name'] == port['find'] and other['type'] == 'text' for other in ports)):
                raise ValueError('port %s: find names a text input, on a mask of a video or a move that says stay' % port['name'])
        (_settings if inputs else _main_output)(ports)
    return ports


def left_out(rows):
    """What interface 1 does not take of the ports of a node, as they were written: {newer: keys only interface 2 reads,
    unknown: keys no interface reads, cut: choices with more options than are shown}, each a list of names; empty ones left out."""
    found = dict(newer=[], unknown=[], cut=[])
    for row in rows:
        for key in row:
            if key not in PORT_KEYS or key in NEWER_KEYS:
                found['newer' if key in NEWER_KEYS else 'unknown'].append('%s.%s' % (row['name'], key))
        if row.get('type') == 'choice' and len(row['options']) > MOST_OPTIONS:
            found['cut'].append(row['name'])
    return {kind: names for kind, names in found.items() if names}


def _settings(ports):
    """Every `when` names a choice or a switch of the same node and values it can have, without a circle; the common
    settings, when the author marked none, are the first ones always shown."""
    by_name = {port['name']: port for port in ports}
    for port in ports:
        for key, wanted in port.get('when', {}).items():
            other = by_name.get(key)
            allowed = [] if other is None else other['options'] if other['type'] == 'choice' else [True, False] if other['type'] == 'boolean' else []
            if not wanted or not all(type(value) in (str, bool) and value in allowed for value in wanted):
                raise ValueError('port %s: when names a choice or a switch of this node and values it can have' % port['name'])

    clear = set()     # looked at once: without this, settings that each name all those before them take hours

    def circle(name, path):
        if name in clear:
            return False
        if name in path or any(circle(key, path | {name}) for key in by_name[name].get('when', {})):
            return True
        clear.add(name)
        return False
    if any(circle(port['name'], frozenset()) for port in ports):
        raise ValueError('settings shown by each other go round in a circle')
    middle = _ring(ports, by_name)
    marked = [port for port in ports if port.get('main')]
    if len(marked) > MAIN_SETTINGS:
        raise ValueError('at most %d settings are main' % MAIN_SETTINGS)
    if sum('lines' in port for port in ports) > 1:
        raise ValueError('one text of a node has lines')
    if not marked:
        for port in [p for p in ports if p['type'] not in MATERIAL + PICKS and 'when' not in p and 'main' not in p and p['name'] not in middle][:MAIN_SETTINGS]:
            port['main'] = True


def _ring(ports, by_name):
    """The names of the two settings that say where the ring's middle is; none without a ring. `ring` on a number is a circle a
    person drags on the card's picture: the number is its radius in percent of the picture's shorter side, x and y are its
    middle in percent of the width and the height, from the left and the top. The two have no slider of their own."""
    rings = [port for port in ports if 'ring' in port]
    if not rings:
        return ()
    if len(rings) > 1 or not any(port['type'] in ('image', 'video') and 'many' not in port for port in ports):
        raise ValueError('a node has one ring at most, and a picture or a video to draw it on')
    size = rings[0]
    if not 0 <= size.get('min', -1) < size.get('max', 101) <= 100 or 'default' not in size:
        raise ValueError('port %s: a ring has min, max and default within 0 to 100: its radius in percent of the shorter side' % size['name'])
    middle = (size['ring']['x'], size['ring']['y'])
    for name in middle:
        port = by_name.get(name, {})
        if len({size['name'], *middle}) < 3 or port.get('type') != 'number' or (port.get('min'), port.get('max')) != (0, 100) or 'default' not in port \
                or port.get('when') != size.get('when') or any(key in port for key in ('main', 'group', 'ring')):
            raise ValueError('port %s: x and y of ring name two numbers of this node with min 0, max 100, a default and the same when, and '
                             'no main or group' % size['name'])
    return middle


def _main_output(ports):
    """The one result the plugin's card shows itself: the marked one, else the first that is a thing made (no mask, no note)."""
    marked = [port for port in ports if port.get('main')]
    if len(marked) > 1:
        raise ValueError('one output is main')
    if not marked:
        for port in ports:
            if port['type'] in ('image', 'video', 'audio', 'file') or port.get('as') == 'card':
                port['main'] = True
                return


def unseen(inputs, values):
    """The settings that are not shown: their `when` is not met, or what they depend on is itself not shown."""
    by_name, known = {port['name']: port for port in inputs}, {}

    def shown(name):
        if name not in known:
            port = by_name[name]
            known[name] = all(shown(key) and values.get(key, by_name[key].get('default')) in wanted
                              for key, wanted in port.get('when', {}).items())
        return known[name]
    return {name for name, port in by_name.items() if port.get('when') and not shown(name)}


def settled(inputs, values):
    """`values` with every setting that is not shown put back to its default (a file: None), so a run never gets what the
    person could not see."""
    hidden = unseen(inputs, values)
    return {**values, **{port['name']: None if port['type'] == 'file' else port.get('default') for port in inputs if port['name'] in hidden}}


class PluginApi:
    """What a plugin's register(api) is given."""

    def __init__(self, plugin_id, official=False, interface=1, models=()):
        self.id, self.official, self.models = plugin_id, official, list(models)
        self.api = self.interface = interface     # the plugin's own "api"
        self.routes = {}
        self.nodes = {}
        self._left_out = {}      # {node: left_out(its ports)} of an interface 1 plugin, for its maker's check; no way in for a plugin
        self._pointed = []       # (node, problem, fix) of what is shown otherwise than written, for the same check
        self.dubbing = {}

    def node(self, name, *, label, inputs, outputs, run, gpu=False, example=None, preview=None, checks=None, doing=None, kind=None, places=None, video_model=None, category=None, hint=None, ask=None, again=False, described=None, replaces=None, look=None):
        """A card type: run(values) gets {input name: value} and returns {output name: value}. `example` (interface 2): a
        picture in the plugin's folder the card shows before it has run. `preview(values, context)` (interface 2): the
        card's picture with the settings as they are, drawn while a slider moves (plugin_preview): it gets pictures as
        arrays and returns one. `checks` (interface 2): {file input: check(path, refuse)}, called as the person picks a
        file for it; one that cannot be used is refused there and then (raise refuse(…), as context.refuse), so what was
        chosen before stays. `doing` (interface 2): what it is at while it runs, in at most 24 characters ("Reading
        aloud"): the card says it in its middle, with how far it is. `kind` (interface 2): "video-edit" or "image-edit", a node
        that changes one video or picture and keeps its size and length: it is offered where such a thing is edited, in
        `places` or in all there are for it (plugin_edit). `video_model` (interface 2): True, or a list of what else it asks
        of the drawing (plugin_video_kit.ASKED): run has context.video, FreeVideo's own video model, and context.on_card in
        place of the graphics card. Kept as that list, None without it. `category`: one of CATEGORIES, where lists
        put it; `hint`: one line, at most HINT characters, that says what it does. Nothing that is only looked at
        ever stops a plugin: words that are too long are cut, a picture that is not there is left out, and the check says so. `replaces`: one of REPLACES, left out in the same way. `ask(given)` (interface 2): one
        question to the prompt model on this computer before the node runs, which finds the answer as context.answer, or None; a list of
        two is answered by a list as long (plugin_ask). `again` (interface 2): a person may have the same thing made another way; context.again counts how often they
        asked, from 0, and an input named seed is moved on by as many.
        `described` (with ask): the name in the answer under which the whole picture after the edit is described; the person can
        read that, and write it themselves: the node is then run with the last answer and their words in it, and nothing is asked. context.described is what the person wrote, to
        be used as it is, or None where the model wrote it (with two questions it is in the first answer).
        `look(given, answer)` (interface 2, a video-edit node with `again`): what the person's own assistant, where the card has one
        connected, is asked of the video that was made; one that is not good is made another way (plugin_look)."""
        if not NODE_NAME.fullmatch(str(name)):
            raise ValueError('node %r: name is lowercase letters, digits and _, a letter first, at most 48' % str(name)[:60])
        if not callable(run):
            raise ValueError('node %s: run is a function' % name)
        pointed = []
        if example is not None and (self.interface < 2 or not isinstance(example, str) or not EXAMPLE.fullmatch(example) or '..' in example):
            pointed.append(('its example picture is not shown', 'example is the place in the plugin folder of a .png, .jpg or .webp, in letters, digits, - and _ (interface 2)'))
            example = None
        agent, inputs = _agent(inputs, self.interface)
        ports = _ports(inputs, inputs=True, api=self.api, pointed=pointed)
        if preview is not None and (self.interface < 2 or not callable(preview) or not any(port['type'] in ('image', 'video') for port in ports)):
            raise ValueError('preview is a function, of a node with a picture or a video input (interface 2)')
        files = {port['name'] for port in ports if port['type'] == 'file'}
        if checks is not None and (self.interface < 2 or not isinstance(checks, dict) or not set(checks) <= files or not all(map(callable, checks.values()))):
            raise ValueError('checks is {file input: function} (interface 2)')
        if doing is not None:
            if self.interface < 2 or not isinstance(doing, (str, dict)):
                raise ValueError('doing is a few words (interface 2)')
            doing = _cut(doing, 24, pointed, 'doing')
        if self.interface < 2 and (kind is not None or places is not None):
            raise ValueError('kind and places need "api": 2 in plugin.json')
        if video_model in (None, False):
            video_model = None
        elif self.interface < 2 or gpu or video_model is not True and (not isinstance(video_model, (list, tuple)) or not set(video_model) <= set(plugin_video_kit.ASKED)):
            raise ValueError('node %s: video_model is True or a list of %s, without gpu (interface 2)' % (name, ', '.join(plugin_video_kit.ASKED)))
        else:
            video_model = [] if video_model is True else sorted(set(video_model))
            from .plugin_video_engine import LONGEST
            for port in ports:       # a stretch of time is as long as the model draws at once, where the author names no other length
                if port['type'] == 'range':
                    port.setdefault('longest', LONGEST / plugin_edit.FPS)
        if ask is not None and (self.interface < 2 or not callable(ask)):
            raise ValueError('node %s: ask is a function (interface 2)' % name)
        if again not in (True, False) or again and self.interface < 2:
            raise ValueError('node %s: again is True or False (interface 2)' % name)
        if again and any(port['name'] == 'again' for port in ports):
            raise ValueError('node %s: with again, no input is named so' % name)
        if described is not None and not (callable(ask) and isinstance(described, str) and described.isidentifier() and len(described) <= 40):
            raise ValueError('node %s: described is a name in the answer to ask (interface 2)' % name)
        if look is not None and (self.interface < 2 or not callable(look) or not again or kind != 'video-edit'):
            raise ValueError('node %s: look is a function of a video-edit node with again (interface 2)' % name)
        made = _ports(outputs, inputs=False, api=self.api, pointed=pointed)
        try:
            places = plugin_edit.placed(kind, places, ports, made)
        except ValueError as error:
            raise ValueError('node %s: %s' % (name, error)) from None
        self.nodes[name] = dict(name=name, label=_label(label, name), doing=doing, inputs=ports, checks=dict(checks or {}), kind=kind, places=places,
                                outputs=made, gpu=bool(gpu), run=run, example=example, preview=preview, video_model=video_model,
                                category=category if isinstance(category, str) else None, hint=_line(hint), ask=ask, again=again, described=described, agent=agent, look=look,
                                replaces=replaces if isinstance(replaces, str) else None)
        self._pointed += [(name, *found) for found in pointed]
        if self.interface < 2 and (lost := left_out([*inputs, *outputs])):
            self._left_out[name] = lost

    def download(self, urls, sha256, size, mirror=None, name=None):
        """A model file of this plugin, fetched like FreeVideo's own: the Path of the checked file (plugin_download)."""
        from . import plugin_download, plugin_models
        if self.interface < 2:
            return plugin_download.download(self.id, urls, sha256, size, mirror, name)
        # From interface 2 on, under the rules of a declared model: no way round them here.
        first = urls if isinstance(urls, str) else next(iter(urls or ()), '')
        name = name or str(first).split('?')[0].rsplit('/', 1)[-1]
        if not str(name).lower().endswith(plugin_models.DATA):
            raise ValueError('a model file is one of %s; declare any other in plugin.json' % ' '.join(plugin_models.DATA))
        for url in [urls] if isinstance(urls, str) else urls:
            plugin_models.address(url)
        path = plugin_download.download(self.id, urls, sha256, size, mirror, name)
        wrong = plugin_models.content_problem(name, path)
        if wrong:
            path.unlink(missing_ok=True)
            raise plugin_models.Refused('%s: %s' % (name, wrong))
        return path

    def model(self, name):
        """The folder of a model plugin.json declares (plugin_models), its files checked and under the names declared there."""
        from . import plugin_download, plugin_models
        found = [model for model in self.models if model['name'] == name]
        if not found:
            raise ValueError('plugin.json declares no model of this name: %s' % name)
        # What the node needs was fetched before it started; a model marked "asked" is fetched here.
        plugin_models.ensure(self.id, found, progress=lambda done, total, speed: plugin_download._progress(done, total, speed))
        return plugin_models.folder_of(self.id, name)

    def material(self, ref):
        """The Path of a work or file a person chose for this plugin with a pick node of its page (its id, as the page
        part was given it); PermissionError for anything not chosen for it (plugin_picked)."""
        from . import plugin_picked
        return plugin_picked.material(self.id, ref)

    def dubbing_backend(self, name, spec):
        """A dubbing voice: spec is "module:Class" (importable by the dubbing worker), built as Class(model_dir, device)."""
        if not self.official:
            # The dubbing worker is a process of its own that knows only the engine's own voices; a plugin's would be
            # offered and then fail there. Refused until the worker loads plugins.
            raise ValueError('only an official plugin can register a dubbing backend')
        if not NODE_NAME.fullmatch(str(name)) or not isinstance(spec, str) or not re.fullmatch(r'[\w.]+:\w+', spec):
            raise ValueError('dubbing backend needs a name and a "module:Class"')
        self.dubbing[str(name)] = spec

    def route(self, method, path, handler):
        method = str(method).upper()
        if method not in ('GET', 'POST', 'PUT', 'DELETE') or not isinstance(path, str) or not callable(handler):
            raise ValueError('route needs a method, a path and a handler')
        self.routes[(method, path.strip('/'))] = handler


class Loaded:
    def __init__(self, manifest, folder, module, api):
        self.manifest, self.folder, self.module, self.api = manifest, folder, module, api
        self.errors_in_a_row = 0
        self.reloaded = False
        self.apart = {}       # its packages that are not in sys.modules, as another plugin's of the same names are (_own_packages)
        self.core = None      # the core libraries as they were when it was loaded (plugin_guard.snapshot)


_loaded = {}       # id -> Loaded
_coming = set()    # ids a thread of load_live is to import: installed, their nodes not there yet
_repairing = set()   # ids whose requirements are being installed after they were turned on (the page watches it)


def module_name(value):
    """The engine module's name in sys.modules: one per id, never shared (foo-bar/baz and foo/bar-baz differ),
    so the id goes in whole, as hex."""
    return 'freevideo_plugin_' + value.encode('utf-8').hex()


STUCK_SECONDS = 20      # an import that takes longer (a plugin waiting for an address that never answers) is not waited for
GIVE_UP_SECONDS = 60    # ... by a change that waits already, its own import included: a slow one may still end
_importing = []         # the imports under way: {row, name, i18n, official, since, named}


def stuck(seconds=None):
    """The import that has gone on for more than `seconds` (STUCK_SECONDS), or None. Whoever imports holds _lock, so while
    one does not end, no plugin can be changed: asked before waiting for it."""
    now = time.monotonic()
    return next((one for one in tuple(_importing) if now - one['since'] > (STUCK_SECONDS if seconds is None else seconds)), None)


def put_down_next(one):
    """The import `one` (stuck) is named in `.starting` as what FreeVideo is restarted for: the next start stops that plugin and
    no other (_check_last_start), also one that has not changed since the last good start. Taken out again should it end
    after all. FreeVideo's own is never stopped so."""
    if one['official'] or one['named']:
        return
    one['named'] = True
    _mark_loading(dict(one['row'], stuck=True), True)
    if one not in _importing:
        _mark_loading(one['row'], False)


def _import(manifest, folder):
    """Imports the plugin's engine module and calls register(api); known to stuck() for as long as that takes."""
    one = dict(row=_row(manifest), name=manifest['name'], i18n=manifest.get('i18n') or {}, official=folder.parent == official_root(),
               since=time.monotonic(), named=False)
    _importing.append(one)
    try:
        return _import_now(manifest, folder)
    finally:
        _importing.remove(one)
        if one['named']:
            _mark_loading(one['row'], False)


def _packages(folder):
    """What a plugin's .deps folder gives to import: {name}."""
    try:
        found = os.listdir(folder / DEPS)
    except OSError:
        return set()
    return {name.split('.', 1)[0] for name in found if name not in ('bin', '__pycache__') and not name.endswith(('.dist-info', '.data', '.pth'))} - {''}


def _shared_packages(folder):
    """The names among them that another loaded plugin brings too: {name}. This process keeps one package of a name, so the
    value-only nodes of both plugins run in processes of their own (run_node), where a plugin sees its own packages alone."""
    names = _packages(folder)
    return names and names & set().union(*(_packages(one.folder) for one in list(_loaded.values()) if one.folder != folder))


@contextmanager
def _own_packages(folder):
    """While a plugin is imported, the packages another one brings under the same names stand aside: it is given its own, and
    after it they are back. Yields what it imported of those itself, filled in at the end: {name: module}."""
    others = [one.folder / DEPS for one in list(_loaded.values()) if one.folder != folder]
    shared, mine = _shared_packages(folder), {}
    if not shared:
        yield mine
        return
    within = tuple(os.path.normcase(os.path.realpath(str(one))) + os.sep for one in [*others, folder / DEPS])

    def take():
        """Those modules, out of sys.modules."""
        taken = {}
        for name, module in list(sys.modules.items()):
            if name.split('.', 1)[0] in shared:
                places = [getattr(module, '__file__', None)] if getattr(module, '__file__', None) else list(getattr(module, '__path__', ()))
                if any(isinstance(place, str) and (os.path.normcase(os.path.realpath(place)) + os.sep).startswith(within) for place in places):
                    taken[name] = sys.modules.pop(name)
        return taken
    path, aside = list(sys.path), take()
    elsewhere = {str(one) for one in others}
    sys.path[:] = [one for one in path if one not in elsewhere]
    importlib.invalidate_caches()
    try:
        yield mine
    finally:
        mine.update(take())
        sys.modules.update(aside)
        sys.path[:] = path + [one for one in sys.path if one not in path]
        importlib.invalidate_caches()


def _import_now(manifest, folder):
    """_import itself (the plugin's own .deps folder first on the path)."""
    with _own_packages(folder) as apart:
        try:
            loaded = _import_with(manifest, folder)
        except plugin_guard.NotAllowed:
            raise
        except Exception:
            if not _shared_packages(folder):
                raise
            loaded = None
    if loaded is None:      # some compiled packages can be in a process once only: with the other plugin's then, its nodes still run with its own
        return _import_with(manifest, folder)
    loaded.apart = apart
    return loaded


def _off_the_path(folder):
    """Its packages are found by nobody any more: another plugin would be given them for its own."""
    while str(folder / DEPS) in sys.path:
        sys.path.remove(str(folder / DEPS))


def _import_with(manifest, folder):
    entry = folder / manifest['engine_entry']
    deps = folder / DEPS
    if deps.is_dir() and str(deps) not in sys.path:
        sys.path.append(str(deps))   # after the engine's own packages: a plugin never replaces one of them
    name = module_name(manifest['id'])
    sys.modules.pop(name, None)
    spec = importlib.util.spec_from_file_location(name, entry)
    if spec is None or spec.loader is None:
        raise ImportError('engine entry cannot be imported')
    official = folder.parent == official_root()
    # Two rules for every plugin, FreeVideo's own included (one way for all, and it shows the rules can be kept): it does
    # not install packages while it runs, and it does not change torch and the other core libraries (plugin_guard).
    # Checked before it is imported and after; a guard against mistakes and the ordinary, not a sandbox.
    problems = plugin_guard.scan(folder)
    if problems:
        raise plugin_guard.NotAllowed('; '.join(problems[:3]))
    plugin_guard.watch(root())
    plugin_guard.watch(official_root())
    before = plugin_guard.snapshot()
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
        api = PluginApi(manifest['id'], official=official, interface=manifest['api'], models=manifest['models'])
        register = getattr(module, 'register', None)
        if callable(register):
            register(api)
        after = plugin_guard.snapshot()
        moved = plugin_guard.changed(before, now=after)
        if moved:
            raise plugin_guard.NotAllowed('; '.join(moved[:3]), 'core_changed')
    except BaseException:
        sys.modules.pop(name, None)
        _off_the_path(folder)
        raise
    loaded = Loaded(manifest, folder, module, api)
    loaded.core = after
    return loaded


def engine_python():
    """The Python a node runs with: the engine's environment. The page's server has a small one of its own, without pip
    or PyTorch (page_environment)."""
    from .engine_helper import engine_python as saved
    return saved('comfy_python') or saved() or sys.executable


def engine_constraints(seconds=120):
    """`name==version` of every package in the engine's environment, for pip's -c: a plugin's requirements must agree
    with them. The local part of a version (torch's +cu130) is left out: no index serves it, and the public version
    still matches the installed copy."""
    python = engine_python()
    if python == sys.executable:
        from importlib import metadata
        # What a plugin brings is not the engine's.
        found = [(d.metadata.get('Name'), d.version) for d in metadata.distributions(path=[one for one in sys.path if os.path.basename(one) != DEPS])]
    else:
        done = subprocess.run([python, '-I', '-c', 'import json; from importlib import metadata; '
                               'print(json.dumps([(d.metadata.get("Name"), d.version) for d in metadata.distributions()]))'],
                              capture_output=True, timeout=seconds, check=True, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        found = json.loads(done.stdout)
    rows = set()
    for name, version in found:
        if name and version:
            rows.add('%s==%s' % (name, version.split('+', 1)[0]))
    return '\n'.join(sorted(rows)) + '\n'


NO_WINDOW = 0x08000000 if os.name == 'nt' else 0
_engine_has = (0.0, None, {})       # (good until, of which Python, {package: version})
_engine_asked = threading.Lock()


def engine_packages():
    """{key: version} of what the engine has, read again after ten minutes; {} where it cannot be told (it is still being installed,
    or its Python does not answer), asked again after half a minute: a list of many plugins waits for that once."""
    global _engine_has
    with _engine_asked:
        python = engine_python()
        if _engine_has[1] != python or time.monotonic() >= _engine_has[0]:
            try:
                has = {_key(row.partition('==')[0]): row.partition('==')[2] for row in engine_constraints(seconds=20).split()}
            except (OSError, ValueError, subprocess.SubprocessError):
                has = {}
            _engine_has = (time.monotonic() + (600 if has else 30), python, has)       # from now: asking may have taken long
        return _engine_has[2]


def engine_packages_said():
    """What engine_packages last said, while that still counts; None where it would ask again. Never asks."""
    until, _, has = _engine_has
    return has if time.monotonic() < until else None


def needs_other(lines):
    """The package of `lines` that must be another version than the engine's own, or None (plugin_requirements.other_version)."""
    from . import plugin_requirements
    lines = plugin_requirements.versioned(lines)
    return plugin_requirements.other_version(lines, engine_packages()) if lines else None


def _names_packages(folder):
    from . import plugin_requirements
    return plugin_requirements.file_of(folder) is not None


def needs_other_in(folder):
    """As needs_other, of the plugin in `folder`; None where its requirements are not plain package lines (said when they are installed)."""
    from . import plugin_requirements
    file = plugin_requirements.file_of(folder)
    try:
        return needs_other(plugin_requirements.plain(file.read_bytes())) if file else None
    except (OSError, plugin_requirements.NotPlain):
        return None


def _indexes():
    """FreeVideo's package sources in the order they are asked: the ones this installation's setup found to answer, then the
    others. One the person set, or chose for downloads, is the only one; a plugin never names any."""
    from . import network, page_environment, paths
    from .long_paths import io_path
    own = network.configured_source('pypi', os.environ)
    if own:
        return [own]
    mirrors = page_environment.PYPI_MIRRORS
    try:
        plan = network.installed_plan()
        if not plan:
            machine = json.loads((io_path(paths.data_root()) / 'machine.json').read_text(encoding='utf-8'))
            plan = json.loads((io_path(machine['setup_run']) / 'plan.json').read_text(encoding='utf-8'))['network']
        if plan.get('mode') == 'official':
            return [mirrors['official']]
        names = [name for name in network.ordered(plan, 'pypi') if name in mirrors]
    except Exception:   # noqa: BLE001 - no setup on record
        names = []
    return [mirrors[name] for name in dict.fromkeys([*names, *mirrors])]


def _pip(*arguments):
    """One pip run of the engine's environment (plugin_requirements.pip: no settings from outside, ready-made packages
    only). A source that cannot be reached: the next one."""
    from . import plugin_requirements
    for index in _indexes() if 'install' in arguments else [None]:
        command, environment = plugin_requirements.pip(engine_python(), *arguments, index=index)
        environment.update(PIP_DEFAULT_TIMEOUT='15', PIP_RETRIES='1')
        done = subprocess.run(command, capture_output=True, timeout=REPAIR_SECONDS, env=environment, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        if done.returncode == 0 or not _pip_failure(done)[1]:
            break
    return done


class PackagesMissing(ImportError):
    """A plugin's packages could not be installed: `str` says why, `network` that this was not its one try (the connection was
    missing, or another plugin's were being installed), `lacks` what the person can put right: 'connection', 'space' or None."""
    network, lacks = False, None


_why = {}      # a plugin's folder -> PackagesMissing: why its packages could not be installed, the last time

FULL = 'the disk is full'


def _no(folder, why, network=False, lacks=None):
    error = PackagesMissing(why)
    error.network, error.lacks = network, 'space' if why == FULL else lacks
    _why[str(folder)] = error


def _pip_failure(done):
    """(why, whether only the connection was missing) of a pip run that failed, from what it printed."""
    text = done.stderr.decode('utf-8', 'replace') if isinstance(done.stderr, bytes) else ''
    if 'No module named pip' in text:
        return 'the engine has no pip', False
    # (by the errors' own names: a package may be called pyOpenSSL or proxy-tools)
    if re.search(r'\b(?:NewConnectionError|ConnectionError|ConnectTimeout(?:Error)?|ReadTimeout(?:Error)?|ProxyError|SSLError|SSLCertVerificationError|'
                 r'NameResolutionError|ProtocolError|IncompleteRead)\b|CERTIFICATE_VERIFY_FAILED|Temporary failure|'
                 r'timed out|connection (?:broken|aborted|reset)|getaddrinfo', text, re.I):
        return 'the package index could not be reached', True
    lines = [line.partition('ERROR: ')[2].strip() for line in text.splitlines() if 'ERROR: ' in line]
    for line in lines:
        if line.startswith('No matching distribution found for '):
            return 'no ready-made package for this computer: %s' % line[len('No matching distribution found for '):][:120], False
    if 'DO NOT MATCH THE HASHES' in text:
        return 'a package is not the file this plugin was checked with', False
    if 'conflict' in text.lower():
        return "they need other versions than FreeVideo's own", False
    if 'No space left' in text or 'Errno 28' in text:
        return FULL, False
    return (lines[-1][:160] if lines else 'pip stopped'), False


def missing_packages(folder):
    """[name==version] that the plugin's requirements need and the engine's environment lacks, as pip resolves them
    against that environment held to its own versions (a dry run: nothing is installed); None when pip cannot tell
    or the file says more than package names (_why says why). Ready-made packages only: building one runs its code. A listed
    plugin's are the ones it was looked at with (plugin_requirements.LOCK): one more, or another version, and none is installed."""
    import tempfile
    from . import plugin_requirements
    folder = Path(folder)
    _why.pop(str(folder), None)
    try:
        try:
            file = plugin_requirements.file_of(folder)
            lines = plugin_requirements.plain(file.read_bytes()) if file else []
        except plugin_requirements.NotPlain as error:
            _no(folder, '%s, %s: only package names with versions are installed from' % (file.name, error))
            return None
        if not lines:
            return []
        try:
            lock = _locked(folder)
        except plugin_requirements.NotPlain as error:
            _no(folder, '%s, %s' % (plugin_requirements.LOCK, error))
            return None
        with tempfile.TemporaryDirectory(prefix='fv-deps-') as directory:
            constraints, report, wanted = (Path(directory) / name for name in ('constraints.txt', 'report.json', 'requirements.txt'))
            wanted.write_text('\n'.join(lines) + '\n', encoding='utf-8')
            engine = engine_constraints()
            has = {_key(row.partition('==')[0]) for row in engine.split()}      # what the engine has stays at its own version
            constraints.write_text(engine + ''.join(row + '\n' for name, (row, _) in (lock or {}).items() if name not in has), encoding='utf-8')
            done = _pip('install', '--dry-run', '--quiet', '--report', str(report), '-c', str(constraints), '-r', str(wanted))
            if done.returncode != 0:
                why, network = _pip_failure(done)
                _no(folder, why, network, 'connection' if network else None)
                return None
            value = json.loads(report.read_text(encoding='utf-8'))
    except subprocess.TimeoutExpired:
        _no(folder, 'the package index took too long', network=True, lacks='connection')
        return None
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        from .disk_space import ran_out
        if ran_out(error):
            _no(folder, FULL, lacks='space')
        else:
            _no(folder, 'pip could not be run (%s)' % type(error).__name__)
        return None
    rows = []
    for item in value.get('install') or []:
        meta = item.get('metadata') if isinstance(item, dict) else None
        if isinstance(meta, dict) and meta.get('name') and meta.get('version'):
            if plugin_requirements.engine_only(meta['name']) or _key(meta['name']).startswith(plugin_rules.ENGINE_PREFIXES):
                _no(folder, "%s belongs to FreeVideo's engine" % meta['name'])
                return None      # never a second copy in .deps
            if lock is not None and (_key(meta['name']) not in lock or lock[_key(meta['name'])][0].partition('==')[2] != meta['version']):
                _no(folder, '%s==%s is not among the packages this plugin was checked with' % (meta['name'], meta['version']))
                return None
            rows.append('%s==%s' % (meta['name'], meta['version']))
    return rows


def _key(name):
    from .plugin_requirements import key
    return key(name)


def _locked(folder):
    """The packages a listed plugin was looked at with (plugin_requirements.locked); None where nobody listed it: one the person
    made here (from a listed one, perhaps, whose lock no longer says what it needs), or one from before there were any."""
    from . import plugin_dev, plugin_requirements
    file = plugin_requirements.file_of(folder)
    try:
        data = (file or folder / plugin_requirements.FILE).with_name(plugin_requirements.LOCK).read_bytes()
    except FileNotFoundError:
        return None
    return None if plugin_dev.made_here(folder) else plugin_requirements.locked(data)


RENAME_SECONDS = 3      # a change and what takes it back, each waited for this long, end before others give up on held() (LOCK_SECONDS)


def _rename_until():
    """One end for all the renames of a change, so that a folder in use costs it RENAME_SECONDS once, not at each of them."""
    return time.monotonic() + RENAME_SECONDS


def _rename(source, target, until=None):
    """A folder renamed; tried again for a moment, as a virus scanner on Windows holds new files open. `until`: _rename_until()."""
    until, pause = _rename_until() if until is None else until, .1
    while True:
        try:
            os.replace(source, target)
            return
        except OSError as error:
            if not in_use(error) or time.monotonic() + pause > until:
                raise
        time.sleep(pause)
        pause = min(1, pause * 2)


def repair_requirements(folder):
    """Installs into the plugin's own .deps folder only what its requirements.txt needs beyond the engine's environment,
    at the versions pip chose against it (--no-deps: the rest is the engine's); the environment itself is never changed.
    The folder is made beside and renamed when it is whole, so .deps is never half there. False when there is nothing to
    install, pip cannot resolve it, or the install failed (_why says why). One process at a time: the
    page's server and a node in the queue may both miss one; the second finds them there."""
    from .locking import runtime_lock
    folder = Path(folder)
    if not _names_packages(folder):
        return False
    before = _stamp(folder)
    try:
        with runtime_lock(root() / '.deps.lock', inherit=False, wait_seconds=REPAIR_SECONDS):
            return True if _stamp(folder) not in (before, None) else _install_requirements(folder)
    except BlockingIOError:
        _no(folder, "another plugin's packages are being installed", network=True, lacks='turn')      # its one try is not used up
        return False


def _stamp(folder):
    try:
        return os.stat(folder / DEPS).st_mtime_ns
    except OSError:
        return None


def _install_requirements(folder):
    import importlib.metadata
    import shutil
    import tempfile
    put = _installed_at(folder)
    wanted = missing_packages(folder)
    if not wanted:
        return False
    deps, fresh, old = folder / DEPS, None, None
    for left in folder.glob(DEPS + '-*'):      # of an install that was ended half way: nobody else installs now (the lock)
        shutil.rmtree(left, ignore_errors=True)
    if deps.is_dir():
        there = {(_key(d.metadata.get('Name')), d.version) for d in importlib.metadata.distributions(path=[str(deps)])}
        if all((_key(row.partition('==')[0]), row.partition('==')[2]) in there for row in wanted):
            return False      # all installed already: what is missing is not in its requirements
    try:
        fresh = Path(tempfile.mkdtemp(prefix=DEPS + '-', dir=folder))
        lock = _locked(folder)
        if lock is None:
            done = _pip('install', '--no-deps', '--target', str(fresh), *wanted)
        else:      # pip itself refuses a file whose hash is not named
            with tempfile.TemporaryDirectory(prefix='fv-deps-') as directory:
                named = Path(directory) / 'requirements.txt'
                named.write_text(''.join(lock[_key(row.partition('==')[0])][1] + '\n' for row in wanted), encoding='ascii')
                done = _pip('install', '--no-deps', '--require-hashes', '--target', str(fresh), '-r', str(named))
        if done.returncode != 0:
            why, network = _pip_failure(done)
            _no(folder, why, network, 'connection' if network else None)
            return False
        with held():
            # pip works for minutes and makes the folder it was given again: one uninstalled or replaced since gets nothing.
            if not put or _installed_at(folder) != put:
                return False
            until = _rename_until()
            if deps.is_dir():
                old = fresh.with_name(fresh.name + '.old')
                _rename(deps, old, until)
            try:
                _rename(fresh, deps, until)
            except OSError:
                if old is not None:
                    _rename(old, deps)
                raise
        importlib.invalidate_caches()
        return True
    except subprocess.TimeoutExpired:
        _no(folder, 'the package index took too long', network=True, lacks='connection')
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        from .disk_space import ran_out
        _no(folder, FULL if ran_out(error) else 'the packages could not be put in place (%s); FreeVideo may need a restart' % type(error).__name__)
    finally:
        for left in (fresh, old):
            if left is not None and left.exists():
                shutil.rmtree(left, ignore_errors=True)
        if not _installed_at(folder):
            try:
                folder.rmdir()      # made again by pip after an uninstall; only when it is empty
            except OSError:
                pass
    return False


def unrepaired(error, folder, plugin_id, kind):
    """The error of a plugin whose packages could not be installed, saying why. With only the connection or room
    on the disk missing, this was not its one try: it is made again at the next run, or when the plugin is turned on again."""
    why = _why.pop(str(Path(folder)), None)
    if why is None:
        return error
    if why.network or why.lacks:
        with changing() as state:
            _entry(state, plugin_id).get('repaired', {}).pop(kind, None)
    told = PackagesMissing('%s; its packages were not installed: %s' % (str(error).split('\n')[0][:200], why))
    told.network, told.lacks = why.network, why.lacks
    return told.with_traceback(error.__traceback__)


def _forget_repairs(entry):
    """Turned on again by the person, or changed by its maker: its packages may be installed once more."""
    done = entry.get('repaired') if isinstance(entry.get('repaired'), dict) else {}
    return bool([kind for kind in ('import', 'run') if done.pop(kind, None) is not None])


def _repaired(plugin_id, version, kind):
    entry = read_state().get(plugin_id)
    return isinstance(entry, dict) and (entry.get('repaired') or {}).get(kind) == version


def _repaired_once(plugin_id, version, kind):
    """Whether this plugin version has had its automatic `kind` repair; marks it as had."""
    had = False
    with suppress(OSError), changing() as state:      # no room to write it down: it is repaired all the same
        done = _entry(state, plugin_id).setdefault('repaired', {})
        had, done[kind] = done.get(kind) == version, version
    return had


_pending = []      # (manifest, folder, error): imports to repair once the server is up
_starting = []     # {id, version, installed_at} of the plugins this start loaded (the good start's record)
_came_up = []      # [True] once this start has come up (started)
_unread = []       # [True] from the beginning of a start until what the one before left in `.starting` is acted on
_held_back = []    # {id, version, installed_at, at} of those this start left out: the two before it did not come up (_check_last_start)


def _load_one(manifest, folder):
    """Imports the plugin. A failure that its requirements might fix waits for started() (installing them on the start
    path would hold the server back for minutes); any other is stopped at once."""
    try:
        return _import(manifest, folder)
    except plugin_guard.NotAllowed as error:   # a rule broken: no repair of requirements would change that
        _did_not_load(manifest, folder, error, error.reason)
        if error.reason == 'core_changed':
            _mark_core_repair(manifest['id'])
        return None
    except Exception as error:   # noqa: BLE001 - a plugin never stops the engine
        first = error
    if _names_packages(folder) and not _repaired(manifest['id'], manifest['version'], 'import'):
        _pending[:] = [row for row in _pending if row[0]['id'] != manifest['id']] + [(manifest, folder, first)]
        if _came_up:      # FreeVideo is running already (installed or read again now): not left for the next start
            _repairing.add(manifest['id'])
            threading.Thread(target=repair_pending, name='plugin-repair', daemon=True).start()
        return None
    _did_not_load(manifest, folder, first, 'import_failed')
    return None


def _did_not_load(manifest, folder, error, reason):
    """It is stopped, and why is kept. A disk that takes neither (full) does not stop what loads after it: the next start tries it again."""
    try:
        record_error(manifest['id'], 'load', error, folder, manifest['version'])
        stop(manifest['id'], reason, manifest['version'], lacks=_computer_lacks(error))
    except OSError:
        pass


def repair_pending():
    """After the start: each plugin that failed to import has its requirements installed once and is imported again;
    one that still fails is stopped (import_failed). Runs on its own thread (started)."""
    while True:
        with _lock:
            if not _pending:
                return
            manifest, folder, error = _pending.pop(0)
        try:
            _repair_one(manifest, folder, error)
        finally:
            _repairing.discard(manifest['id'])


def _repair_one(manifest, folder, error):
    if not _may_run(manifest):   # turned off, withdrawn, or plugins closed since the start
        return
    _repaired_once(manifest['id'], manifest['version'], 'import')
    put = _installed_at(folder)
    if repair_requirements(folder):
        try:
            with _lock:   # with what enforce() holds: never imported after a stop it did not see
                if not _may_run(manifest):   # the install took minutes
                    return
                _loaded[manifest['id']] = _import(manifest, folder)
            return
        except Exception as again:   # noqa: BLE001
            error = again
    elif _installed_at(folder) != put:      # uninstalled or replaced meanwhile: this says nothing of what is there now
        return
    else:
        error = unrepaired(error, folder, manifest['id'], 'import')
    record_error(manifest['id'], 'load', error, folder, manifest['version'])
    stop(manifest['id'], 'import_failed', manifest['version'], offline=getattr(error, 'network', False), lacks=_computer_lacks(error))


# The official plugins that are in the work menu as soon as plugins are open, with nothing to install: they can
# be switched off on the plugins page but not uninstalled, and the stop switch for third-party plugins does not touch them.
PREINSTALLED = ('freevideo/landscape-to-portrait', 'freevideo/remove-background', 'freevideo/export-animation')


# The official plugins that are in FreeVideo already but off until the person presses Install (no registry, no network, no
# files copied): `available` on their row until then; Uninstall turns them off again and deletes nothing.
# Each with the kinds of creation it works on: before it is installed its nodes are not there to be asked.
ONE_PRESS = {'freevideo/color-grade': ('image', 'video'), 'freevideo/seamless-loop': ('video',), 'freevideo/storyboard-sheet': ('video',)}
PREINSTALLED_ROWS = PREINSTALLED + ('freevideo/dubbing-cosyvoice3',)   # the four the page keeps in Installed, switch only


def is_available(plugin_id):
    """Whether a one-press official plugin has not been installed (or was uninstalled)."""
    if plugin_id not in ONE_PRESS:
        return False
    entry = read_state().get(plugin_id)
    return not (isinstance(entry, dict) and entry.get('installed'))


def install_available(plugin_id, *, busy=lambda: False):
    """One press of Install: on, as any installed plugin. Nothing is fetched. False for any other id."""
    if plugin_id not in ONE_PRESS or _folder_of(plugin_id) is None:
        return False
    with changing() as state:
        _entry(state, plugin_id)['installed'] = True
    set_disabled(plugin_id, False, apply=False)
    load_live(plugin_id, busy=busy)
    return True


def uninstall_available(plugin_id):
    """Uninstall of an installed one-press plugin: off and available again; its settings and files stay."""
    if plugin_id not in ONE_PRESS or is_available(plugin_id):
        return False
    with changing() as state:
        _entry(state, plugin_id).pop('installed', None)
    set_disabled(plugin_id, True)
    return True


def official_root():
    """The plugins that ship inside FreeVideo (the engine's own features written as plugins)."""
    return Path(__file__).resolve().parent / 'official_plugins'


def discover():
    """[(folder, manifest or None, reason)] for every plugin folder: the official ones first, then the person's; a
    folder of the person's with an official id is not read (an official plugin is not replaced by a copy)."""
    found = []
    official = official_root()
    folders, official_ids = [], set()
    for base in (official, root()):
        try:
            # An official folder without plugin.json is what an update left behind (only __pycache__): not a plugin.
            folders += sorted(path for path in base.iterdir() if path.is_dir() and not path.name.startswith('.')
                              and (base is not official or (path / 'plugin.json').is_file())
                              and (base is official or id_of_folder(path.name) not in official_ids))
            official_ids = {id_of_folder(path.name) for path in folders}
        except OSError:
            continue
    for folder in folders:
        if folder.is_symlink():
            continue
        try:
            found.append((folder, read_manifest(folder), None))
        except ValueError as error:
            found.append((folder, None, str(error)))   # 'impersonation': FreeVideo's owner or words, not FreeVideo's
        except Exception:   # noqa: BLE001 - whatever is wrong with one file, the other plugins are still found
            found.append((folder, None, 'manifest'))
    return found


def _state_of(manifest, entry):
    if manifest is None:
        return 'incompatible'
    if entry.get('takedown') == manifest['version']:
        return 'takedown'
    from . import plugin_stop
    if plugin_stop.why(manifest):   # the registry's signed index stops it (a takedown, or the stop switch)
        return 'takedown'
    if type(manifest['api']) is not int or manifest['api'] not in APIS:     # 2.0 and true are no version
        return 'incompatible'
    safe = entry.get('safe_mode')
    if isinstance(safe, dict) and safe.get('version') == manifest['version']:
        return 'safe_mode'
    if manifest['id'] in ONE_PRESS and not entry.get('installed'):
        return 'disabled'      # in FreeVideo, off until Install is pressed
    if entry.get('disabled'):
        return 'disabled'
    if entry.get('trial'):
        return 'trial'
    return 'enabled'


def _asks(folder):
    """What its manifest says the plugin may do, as a set: its permissions, and 'network:<host>' for each address."""
    try:
        value = _manifest_value(folder)
    except ValueError:
        return None
    lists = [value.get(key) if isinstance(value.get(key), list) else [] for key in ('permissions', 'domains')]
    # Code that takes part in making a video can write files, whether its author says so or not (plugin_pieces).
    return {str(one) for one in lists[0]} | {'network:' + str(one) for one in lists[1]} | ({'files'} if value.get('schemes') else set())


def person_used(plugin_id):
    """The person installed this plugin, turned it on or ran it, on the page of this computer: kept with what it may do now, for
    assistant_may_run. Asked for by the routes the page calls, never for a request with an assistant's token."""
    plugin_id = _known(plugin_id)
    asks = _asks(folder_of(plugin_id)) if folder_of(plugin_id) is not None else None
    if asks is None:
        return
    kept = dict(asks=sorted(asks))
    if (read_state().get(plugin_id) or {}).get('person') == kept:      # every run asks: nothing to change nearly always
        return
    if stuck() or not _lock.acquire(timeout=GIVE_UP_SECONDS):      # a plugin that does not finish loading: as for a full disk
        return
    try:
        with changing() as state:
            _entry(state, plugin_id)['person'] = kept
    except OSError:   # what was asked for is done all the same; the next time writes it
        pass
    finally:
        _lock.release()


def assistant_may_run(plugin_id):
    """Whether an assistant may run this plugin's nodes: it is on, and either it came with FreeVideo, or the person has
    installed it, turned it on or run it since it began to ask for what it may do now. Wherever it came from: an
    assistant can change the files of an installed one too, and an update can ask for more."""
    found = _folder_of(_known(plugin_id))
    if found is None:
        return False
    folder, official = found
    try:
        manifest = read_manifest(folder)
    except (OSError, ValueError):
        return False
    entry = read_state().get(manifest['id'])
    entry = entry if isinstance(entry, dict) else {}
    if _state_of(manifest, entry) != 'enabled':
        return False
    if official:
        return True
    person, asks = entry.get('person'), _asks(folder)
    kept = person.get('asks') if isinstance(person, dict) else None
    return isinstance(kept, list) and asks is not None and asks <= {one for one in kept if isinstance(one, str)}


def _nodes_ran(plugin_id, now):
    """The nodes that have run here with the plugin as it is `now`: after an update each has to run again."""
    ran = (read_state().get(plugin_id) or {}).get('ran')
    if not isinstance(ran, dict) or {name: ran.get(name) for name in ('version', 'asks')} != now or not isinstance(ran.get('nodes'), list):
        return set()
    return {node for node in ran['nodes'] if isinstance(node, str)}


def as_it_is(plugin_id):
    """{version, asks} of the plugin in its folder now, or None where it cannot be read."""
    folder = folder_of(plugin_id)
    try:
        version = read_manifest(folder)['version'] if folder is not None else None
    except (OSError, ValueError):
        return None
    asks = _asks(folder) if version is not None else None
    return None if asks is None else dict(version=version, asks=sorted(asks))


def ran_here(plugin_id, node, started):
    """A run of `node` the person asked for on this computer was finished by the plugin as it was when the run `started` (as_it_is):
    used here, with its packages and models come (another_device_may_run). Not kept when it was updated meanwhile."""
    if started is None or started != as_it_is(plugin_id) or node in _nodes_ran(plugin_id, started):
        return
    try:
        with changing() as state:
            _entry(state, plugin_id)['ran'] = dict(started, nodes=sorted({node, *_nodes_ran(plugin_id, started)}))
    except OSError:   # the run is done all the same; the next one writes it
        pass


def is_official(plugin_id):
    """Whether the plugin used under this id is one that comes with FreeVideo."""
    found = _folder_of(_known(plugin_id))
    return found is not None and found[1]


def another_device_may_run(plugin_id, node):
    """Why another device on the network may not run this node of the plugin, or None. Never what the person has not run on this
    computer in this version, nor one that says it runs commands or changes files, whatever words come from there: 'plugin_here_only',
    'plugin_use_here_first', or why it does not run at all (why_not). FreeVideo's own are used from the start."""
    found = _folder_of(_known(plugin_id))
    if found is None:
        return 'plugin_gone'
    plugin_id, official = _known(plugin_id), found[1]
    why = why_not(plugin_id)
    if why or official:
        return why
    now = as_it_is(plugin_id)
    if now is None or {'commands', 'files'} & set(now['asks']):
        return 'plugin_here_only'
    return None if node in _nodes_ran(plugin_id, now) else 'plugin_use_here_first'


def why_not(plugin_id):
    """Why this plugin's nodes do not run, for the page to say: 'plugin_off' (the person turned it off, or FreeVideo stopped
    it after a fault: it can be turned on), 'plugin_paused' (stopped for now, or this version taken back), 'plugin_withdrawn'
    (the whole plugin taken back: it never runs again), 'plugin_gone' (uninstalled); None when it is on."""
    folder = folder_of(plugin_id)
    if folder is None or not folder.is_dir():
        return 'plugin_gone'
    try:
        manifest = read_manifest(folder)
    except (OSError, ValueError):
        return None
    entry = read_state().get(plugin_id)
    entry = entry if isinstance(entry, dict) else {}
    if manifest['id'] in ONE_PRESS and not entry.get('installed'):
        return 'plugin_gone'      # in FreeVideo, and uninstalled as the person sees it
    return dict(disabled='plugin_off', safe_mode='plugin_off', takedown=taken_back(manifest)).get(_state_of(manifest, entry))


def taken_back(manifest):
    """'plugin_withdrawn' or 'plugin_paused' (why_not) of a plugin the stop switch or a takedown keeps from running."""
    from . import plugin_stop
    return 'plugin_withdrawn' if plugin_stop.why(manifest) in ('stopped', 'removed') else 'plugin_paused'


def _last_good():
    """{id: {version, installed_at}} of the plugins the last start that came up had loaded; None before any did."""
    try:
        value = json.loads((root() / GOOD_START).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return _by_id(value) if isinstance(value, dict) else None


def _record_good_start(rows):
    try:
        keep(GOOD_START, {row['id']: dict(version=row.get('version'), installed_at=row.get('installed_at')) for row in rows})
    except OSError:
        pass


def _changed(rows):
    """The plugins among `rows` that were installed, updated or turned on again since the last start that came up: the
    only ones a failed start is put down to. Before any start came up, all of them."""
    good = _last_good()
    if good is None:
        return list(rows)
    return [row for row in rows
            if good.get(row['id']) != dict(version=row.get('version'), installed_at=row.get('installed_at'))]


def _check_last_start():
    """A `.starting` left by the previous start: that start never came up (a Python error, a native crash or a wait without end
    alike). What it is put down to is stopped (startup_failed): of the plugins that changed since the last start that came up
    the one it was importing, else the most recently installed; when none changed and it is the second in a row, the one it was
    importing. A plugin that would have come after that one is no suspect: its code had not run. Where FreeVideo was restarted
    because one did not finish loading while it ran (put_down_next), it is that one, at once. Returns (the rows this start
    leaves out, how many starts in a row did not come up and are put down to none yet): left out are one whose stop could not
    be written (a full disk), or None, all of the person's, where a second start in a row gives no hint of one (load_all).
    What `.starting` says goes only once what follows from it is written down: with a disk that stays full, the start after
    this one would import the same plugin again."""
    marker = root() / STARTING
    try:
        value = json.loads(marker.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return [], 0
    if not isinstance(value, dict):
        _no_marker()
        return [], 0
    loaded = [dict(row, id=plugin_id(row['id'])) for row in value.get('loaded') or []
              if isinstance(row, dict) and plugin_id(row.get('id')) is not None]
    failed = _failed_before(value) + 1
    at = next((i for i, row in enumerate(loaded) if row['id'] == value.get('importing')), None)
    importing = None if at is None else loaded[at]
    suspects = _changed(loaded if at is None else loaded[:at + 1])
    named = next((row for row in loaded if row.get('stuck')), None)
    if named is not None:
        importing = named
    elif importing is None or importing not in suspects and failed < 2:
        if not suspects:
            if failed < 2:
                _no_marker()
                return [], failed
            if _write_starting([]):      # no room for that: none for their stops once this start came up (started) either
                _no_marker()
            return None, 0
        importing = max(suspects, key=lambda row: row.get('installed_at') or 0)
    try:
        stop(importing['id'], 'startup_failed', importing.get('version'), at=value.get('at'))
    except OSError:
        return [importing], 0
    _no_marker()
    return [], 0


def _no_marker():
    try:
        (root() / STARTING).unlink()
    except OSError:
        pass


def _failed_before(value):
    return value['failed'] if type(value.get('failed')) is int else 0


def _write_starting(rows, failed=0, importing=None):
    """`.starting` for these plugins (`failed`: the starts in a row before this one that did not come up; `importing`: the one
    whose code runs now). A disk that does not take it (full) keeps none of them from loading, nor the plugins page away:
    a start that fails is then not put down to one. Written whole or not at all: this start may end at any moment. True when
    it was written."""
    from .monitoring import save
    try:
        save(root() / STARTING, dict(at=int(time.time()), loaded=rows, **(dict(failed=failed) if failed else {}),
                                     **(dict(importing=importing) if importing else {})), plain_paths=False)
    except OSError:
        return False
    return True


def load_all():
    """At engine start: stop the plugin a failed start points at, then import every enabled plugin with engine code."""
    _unread[:] = [True]
    try:   # nothing verified kept here: the registry's stops are read first (a few seconds at most)
        from . import plugin_stop
        plugin_stop.before_load()
    except Exception:   # noqa: BLE001 - never in the way of a start
        pass
    with _lock:
        try:
            from . import plugin_row_actions
            plugin_row_actions.recover_swaps()      # a change of version the power cut short
            plugin_row_actions.delete_pending()     # what an uninstall could not remove while it was in use
            plugin_row_actions.finish_new_ids()     # one that was getting another id
        except Exception:   # noqa: BLE001
            pass
        try:
            _retry_offline()
        except OSError:      # not written down (a full disk): tried again at the next start
            pass
        _held_back.clear()
        left_out, failed = _check_last_start()
        _unread.clear()
        state = read_state()
        _loaded.clear()
        _pending.clear()
        _starting.clear()
        _came_up.clear()
        # One whose stop could not be written is left out, and named for the next start should there be no room in this one either.
        owed = [dict(row, stuck=True) for row in left_out or ()]
        _held_back.extend(dict(row, at=int(time.time())) for row in left_out or ())
        without = {row['id'] for row in owed}
        starting, names = [], set()
        official = official_root()
        for folder, manifest, _ in discover():
            if manifest is None or manifest['id'] in without or not manifest['engine_entry'] or _state_of(manifest, state.get(manifest['id'], {})) not in ('enabled', 'trial'):
                continue
            if left_out is None and folder.parent != official:
                _held_back.append(dict(_row(manifest), at=int(time.time())))      # stopped once this start came up without them
                continue
            names.add(manifest['id'])
            if folder.parent != official:   # FreeVideo's own code is no suspect of a failed start (an update rewrites it)
                starting.append(_row(manifest))
        begun = []      # only those whose code has begun to run: FreeVideo's own come first, and a crash in one is not theirs
        for folder, manifest, _ in discover():
            if manifest is not None and manifest['id'] in names:
                if folder.parent != official:
                    begun += [row for row in starting if row['id'] == manifest['id']]
                    _write_starting(owed + begun, failed, manifest['id'])
                loaded = _load_one(manifest, folder)
                if loaded is not None:
                    _loaded[manifest['id']] = loaded
                    _register_voices(loaded)
        if starting:
            # A plugin that failed to import and is stopped for that did nothing to this start should it not come up; one that
            # waits for its packages did run a part of its code. (A crash while importing leaves the whole list, as above.)
            waiting = {row[0]['id'] for row in _pending}
            kept = [row for row in starting if row['id'] in _loaded or row['id'] in waiting]
            _starting.extend(row for row in kept if row['id'] in _loaded)
            if owed + kept:
                _write_starting(owed + kept, failed)
            else:
                _no_marker()


def open_live(*, busy=None, pause=2.0, most=6 * 3600):
    """Plugins were opened while FreeVideo runs, or the index no longer stops one (plugin_stop._follow): what a start would
    import is imported now (with plugins closed, nothing), once nothing is being made, on a
    thread of its own (returned). FreeVideo's own first, then the person's one by one as after an install (load_live:
    should one bring the engine down, the next start stops it)."""
    from .plugin_routes import enabled
    if busy is None:
        from .plugin_restart import busy

    def work():
        waited = 0.0
        while waited < most:
            try:
                if not busy():
                    break
            except Exception:   # noqa: BLE001 - a check that fails is taken as idle
                break
            time.sleep(pause)
            waited += pause
        others = []
        with _lock:
            open_ = enabled()   # asked after the wait: it may have closed again
            state, official = read_state(), official_root()
            for folder, manifest, _ in discover() if open_ else ():
                if (manifest is None or not manifest['engine_entry'] or manifest['id'] in _loaded
                        or _state_of(manifest, state.get(manifest['id'], {})) not in ('enabled', 'trial')):
                    continue
                if folder.parent != official:
                    others.append(manifest['id'])
                    continue
                loaded = _load_one(manifest, folder)
                if loaded is not None:
                    _loaded[manifest['id']] = loaded
                    _register_voices(loaded)
        for plugin_id in others:
            load_live(plugin_id, busy=busy, pause=pause, most=most, when=enabled).join()
    thread = threading.Thread(target=work, name='plugin-open-live', daemon=True)
    thread.start()
    return thread


def _register_voices(loaded):
    from .dubbing import backends
    for name, spec in loaded.api.dubbing.items():
        backends.register(name, spec)


def _own_modules(folder):
    """{name: file} of the modules imported from a plugin's folder, its packages included."""
    base = os.path.normcase(os.path.realpath(str(folder))) + os.sep
    found = {}
    for name, module in list(sys.modules.items()):
        file = getattr(module, '__file__', None)
        if isinstance(file, str) and os.path.normcase(os.path.realpath(file)).startswith(base):
            found[name] = file
    return found


def replaceable(plugin_id):
    """Whether another version can take the place of the imported one while FreeVideo runs: it left no thread, and nothing of it
    is compiled (Python keeps such a module until the program ends)."""
    from . import plugin_restart
    folder = getattr(_loaded.get(plugin_id), 'folder', None)
    return folder is not None and not plugin_restart.threads_of(folder) and not any(
        os.path.splitext(file)[1].lower() in ('.so', '.pyd', '.dylib')
        for file in [*_own_modules(folder).values(), *(getattr(one, '__file__', None) or '' for one in _loaded[plugin_id].apart.values())])


def _give_up(plugin_id):
    """The imported version goes: its nodes, routes and voices, and what was imported from its folder, so that the version now
    in the folder is read afresh. The caller holds _lock."""
    import importlib
    from .dubbing import backends
    loaded = _loaded.pop(plugin_id)
    for name, spec in loaded.api.dubbing.items():
        backends.unregister(name, spec)
    for name in _own_modules(loaded.folder):
        sys.modules.pop(name, None)
    _off_the_path(loaded.folder)
    importlib.invalidate_caches()


def let_go(plugin_id):
    """The imported version goes and none comes: the one now in the folder has no engine part."""
    with _lock:
        if plugin_id in _loaded:
            _give_up(plugin_id)


def load_live(plugin_id, *, when=lambda: True, busy=lambda: False, pause=2.0, most=6 * 3600, again=False):
    """An engine part installed while FreeVideo runs (plugin_install: no restart), imported on a thread
    of its own once nothing is being made (`busy`, asked every `pause` seconds, at most `most` seconds). As at a start,
    the start marker names it first: should importing it bring the engine down, the next start stops it (safe mode).
    Imported, it counts as part of the last good start. `when` (asked after the wait) false: not imported after all.
    `again`: the version imported before, if it can be let go (replaceable), makes room for the one now in the folder.
    Returns the thread."""
    plugin_id = _known(plugin_id)

    def work():
        waited = 0.0
        while waited < most:
            try:
                if not busy():
                    break
            except Exception:   # noqa: BLE001 - a check that fails is taken as idle
                break
            time.sleep(pause)
            waited += pause
        with _lock:
            if not when():
                return
            if again and plugin_id in _loaded and replaceable(plugin_id):
                _give_up(plugin_id)
            if plugin_id in _loaded:
                return
            found = next(((folder, manifest) for folder, manifest, _ in discover() if manifest and manifest['id'] == plugin_id), None)
            if found is None:
                return
            folder, manifest = found
            if not manifest['engine_entry'] or _state_of(manifest, read_state().get(plugin_id, {})) not in ('enabled', 'trial'):
                return
            row = _row(manifest)
            _mark_loading(row, True)
            loaded = _load_one(manifest, folder)
            if loaded is not None:
                _loaded[plugin_id] = loaded
            _mark_loading(row, False)      # before this start came up, its own marker stays as it was
            if loaded is not None and _came_up:
                good = _last_good() or {}
                _record_good_start([dict(id=key, **value) for key, value in good.items() if isinstance(value, dict) and key != plugin_id] + [row])
            if loaded is not None:
                _register_voices(loaded)

    def run():
        try:
            work()
        finally:
            _coming.discard(plugin_id)
    _coming.add(plugin_id)
    thread = threading.Thread(target=run, name='plugin-load-live', daemon=True)
    thread.start()
    return thread


def reload(plugin_id):
    """For whoever makes the plugin: its folder is read again and its engine code imported again, without a restart.
    Only a plugin that is on (enabled or on trial) is read: one the person turned off, one taken down, one stopped by the
    switch, one that kept FreeVideo from starting, or one stopped for touching the core libraries is left as it is. One
    stopped for failing itself (it would not load, or kept failing) gets another try. The page side needs no reload here (its
    files are served without a cache). Returns {ok, state, reason?}."""
    with _lock:
        folder = folder_of(plugin_id) if 'folder_of' in globals() else root() / plugin_id
        try:
            manifest = read_manifest(folder)
        except (ValueError, OSError):
            return dict(ok=False, state='error', reason='manifest')
        entry = read_state().get(manifest['id'])
        entry = entry if isinstance(entry, dict) else {}
        state = _state_of(manifest, entry)
        reason = (entry.get('safe_mode') or {}).get('reason')
        from . import plugin_stop
        if plugin_stop.outside(manifest['id']):      # before anything below clears a stop
            return dict(ok=False, state='github_closed', reason='github_closed')
        with changing() as rows:
            _forget_repairs(_entry(rows, manifest['id']))
        # Its maker has changed it since: one more try, stopped again if it fails. One the person turned off stays off.
        if state == 'safe_mode' and reason in OWN_FAULTS and not entry.get('disabled'):
            with changing() as rows:
                entry = _entry(rows, manifest['id'])
                entry.pop('safe_mode', None)
                entry.pop('queue_failures', None)
            state, reason = _state_of(manifest, entry), None
        if state not in ('enabled', 'trial'):
            return dict(ok=False, state=state, reason=reason)
        try:
            why = plugin_stop.why(manifest)
        except (ImportError, AttributeError):
            why = None
        if why:
            return dict(ok=False, state='stopped', reason=why)
        _loaded.pop(manifest['id'], None)
        if not manifest['engine_entry']:
            return dict(ok=True, state=state, engine=False)
        loaded = _load_one(manifest, folder)
        if loaded is None and manifest['id'] in _repairing:
            return dict(ok=True, state='repairing', reason='packages', engine=True, nodes=[], routes=0)
        if loaded is None:
            again = (read_state().get(manifest['id'], {}).get('safe_mode') or {}).get('reason')
            return dict(ok=False, state='stopped' if again else 'pending', reason=again or 'import_failed')
        _loaded[manifest['id']] = loaded
        return dict(ok=True, state=state, engine=True, nodes=sorted(loaded.api.nodes), routes=len(loaded.api.routes))


def _stops_written():
    """The stops of those this start left out, written down, and the marker that named them gone. False while the disk does not take
    them: the marker stays, and the next start finds out the same from it."""
    try:
        for row in _held_back:      # it came up without them: one of them kept those before from it
            stop(row['id'], 'startup_failed', row.get('version'), at=row.get('at'))
    except OSError:
        return False
    _held_back.clear()
    _no_marker()
    return True


def started(*, wait=False):
    """The server answered (plugin_routes: its first request): this start came up. What it loaded is kept as the last
    good start, and the imports that failed are repaired, on their own thread. Only the first call of a start counts."""
    with _lock:
        if _came_up:
            return
        _came_up.append(True)
        _record_good_start(_starting)
        _stops_written()
    try:
        from . import plugin_stop
        plugin_stop.start()   # the registry's stops, read on a thread of its own
    except Exception:   # noqa: BLE001 - never in the way of a start
        pass
    if _pending:
        worker = threading.Thread(target=repair_pending, name='plugin-repair', daemon=True)
        worker.start()
        if wait:
            worker.join()


def closed():
    """FreeVideo is closed in the ordinary way (plugin_routes). Before its first answer that is a person who did not wait, not a
    start that a plugin kept from coming up: the server ran, and what it loaded let it be closed. After it, one installed or
    turned on may be importing at this moment: it did nothing wrong either, unless it had not finished for so long that the
    page offered to restart without it (stuck): the next start leaves that one out (put_down_next), as it does one named before."""
    if _unread:      # so early the marker is still that of the start before: the next one acts on it
        return
    one = stuck()
    if one is not None:
        put_down_next(one)
    if _held_back:      # their stops could not be written down yet
        return
    try:
        value = json.loads((root() / STARTING).read_text(encoding='utf-8'))
        if any(row.get('stuck') for row in value['loaded']):
            return
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    _no_marker()


def started_closed():
    """started() of a start with plugins closed: none of the person's was loaded, so nothing is recorded of one (the last
    good start stays as it was); the index is read all the same, for `open` which brings them."""
    with _lock:
        if _came_up:
            return
        _came_up.append(True)
    try:
        from . import plugin_stop
        if not plugin_stop.index_ready():   # a new installation: read now, so its first pages already know
            plugin_stop.soon()
        plugin_stop.start()
    except Exception:   # noqa: BLE001 - never in the way of a start
        pass


# ---------------------------------------------------------------- running

ALIASES = '.aliases.json'


def _aliases():
    try:
        value = json.loads((root() / ALIASES).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(value, dict) else {}


def add_alias(old, new):
    """A plugin's earlier id (local/<name>, before its maker signed in) still names it: works, cards and runs that
    remember the old id keep finding the plugin."""
    with held():
        keep(ALIASES, dict(_aliases(), **{old: new}))


def forget_loaded(plugin_id):
    """After a plugin's id changed (add_alias): the copy loaded under the old id goes, so its nodes are not listed twice
    beside the ones of the new id. Its dubbing voices, if any, are taken out as well."""
    from .dubbing import backends
    with _lock:
        loaded = _loaded.pop(plugin_id, None)
        for name, spec in (loaded.api.dubbing.items() if loaded is not None else ()):
            backends.unregister(name, spec)


def _known(value):
    """An id as given, or a bare name read as freevideo/<name> (callers from before ids had an owner), or the id a
    plugin has now when it was moved (add_alias)."""
    value = plugin_id(value) or value
    alias = _aliases().get(value)
    if alias is None:
        return value
    try:
        if (root() / folder_name(value)).exists():      # a new plugin took that id: it is that plugin now, not the moved one
            return value
    except ValueError:
        return value
    return alias


def handler(plugin_id, method, path):
    plugin_id = _known(plugin_id)
    loaded = _loaded.get(plugin_id)
    return None if loaded is None else loaded.api.routes.get((method.upper(), path.strip('/')))


CORE_REPAIR_MARK = '.core-repair-pending'


def core_repair_pending():
    """True when a plugin was stopped after the core libraries had been changed: the launcher then runs its existing
    repair at the next start and calls core_repair_done() when that has put them back."""
    return (root() / CORE_REPAIR_MARK).exists()


def core_repair_done():
    try:
        (root() / CORE_REPAIR_MARK).unlink()
    except FileNotFoundError:
        pass


def _mark_core_repair(plugin_id):
    try:
        root().mkdir(parents=True, exist_ok=True)
        (root() / CORE_REPAIR_MARK).write_text(plugin_id, encoding='utf-8')
    except OSError:
        pass


def _check_core(plugin_id, loaded):
    """After a plugin's handler has run: the core libraries are still as they were (the module objects every time, the
    installed versions every half minute). A change stops the plugin (core_changed) and is raised for this request."""
    if loaded is None or loaded.core is None:
        return
    moved = plugin_guard.changed(loaded.core, versions=plugin_guard.versions_due())
    if moved:
        manifest = loaded.manifest
        error = plugin_guard.NotAllowed('; '.join(moved[:3]), 'core_changed')
        _loaded.pop(plugin_id, None)
        record_error(plugin_id, 'run', error, loaded.folder, manifest['version'])
        stop(plugin_id, 'core_changed', manifest['version'])
        _mark_core_repair(plugin_id)
        raise error


async def call(plugin_id, method, path, request):
    """Runs the plugin's handler. ERRORS_IN_A_ROW failures in a row: the plugin is loaded once more; the same again:
    it is stopped (repeated_errors). Raises the handler's error for this request either way."""
    import inspect
    plugin_id = _known(plugin_id)
    loaded = _loaded.get(plugin_id)
    function = handler(plugin_id, method, path)
    if function is None:
        raise LookupError(path)
    try:
        if inspect.iscoroutinefunction(function):
            result = await function(request)
        else:
            # A plain function may do heavy work: never on the event loop (progress, cancel, every page wait on it).
            import asyncio
            result = await asyncio.to_thread(function, request)
            if inspect.isawaitable(result):
                result = await result
    except Exception as error:   # noqa: BLE001
        _check_core(plugin_id, loaded)
        from .plugin_refuse import Refusal
        if isinstance(error, Refusal) and loaded.api.interface >= 2 and error.answer() is not None:      # what it was given is wrong, not the plugin
            raise
        loaded.errors_in_a_row += 1
        # Unloaded meanwhile: left so. While another plugin is imported, left to its next error: this is the server's own loop,
        # and what follows waits for that import.
        if loaded.errors_in_a_row >= ERRORS_IN_A_ROW and _loaded.get(plugin_id) is loaded and stuck(0) is None:
            manifest, folder = loaded.manifest, loaded.folder
            record_error(plugin_id, 'run', error, folder, manifest['version'])
            if not loaded.reloaded and not _repaired_once(plugin_id, manifest['version'], 'reload'):
                try:
                    with _lock:
                        if _loaded.get(plugin_id) is loaded and _may_run(manifest):   # not stopped or closed meanwhile
                            again = _import(manifest, folder)
                            again.reloaded = True
                            _loaded[plugin_id] = again
                except Exception:   # noqa: BLE001
                    _loaded.pop(plugin_id, None)
                    stop(plugin_id, 'repeated_errors', manifest['version'])
            else:
                _loaded.pop(plugin_id, None)
                stop(plugin_id, 'repeated_errors', manifest['version'])
        raise
    _check_core(plugin_id, loaded)
    loaded.errors_in_a_row = 0
    return result


def coming():
    """The plugins just installed or turned on whose nodes are not there yet (load_live), those whose packages are being
    installed too: the page asks again for them."""
    return sorted(_coming | _repairing)


def node_example(plugin_id, name):
    """The file of a node's example picture; None when it declares none or the file is not usable."""
    loaded, found = _loaded.get(plugin_id), _folder_of(plugin_id)
    example = loaded.api.nodes.get(name, {}).get('example') if loaded is not None else None
    if not example or not found:
        return None
    try:
        folder = Path(found[0]).resolve()
        path = (folder / example).resolve()
        return path if folder in path.parents and path.is_file() and path.stat().st_size <= EXAMPLE_BYTES else None
    except OSError:
        return None


def file_check(node, port):
    """check(path) for a file picked for this port, or None. Only a refusal keeps the file out: a check that fails for a
    reason of its own does not, and the run says what is wrong."""
    from . import plugin_refuse
    check = (node.get('checks') or {}).get(port)
    if check is None:
        return None

    def checked(path):
        try:
            check(str(path), plugin_refuse.refuse)
        except plugin_refuse.Refusal:
            raise
        except Exception as error:
            import logging
            logging.getLogger(__name__).info('A check of a picked file did not finish (%s).', type(error).__name__)
    return checked


def nodes():
    """Every loaded plugin's node types, for the page: [{type: '<plugin>.<name>', plugin, name, label, inputs, outputs,
    gpu, preview, runs_here}]; preview: whether it draws its picture while a setting changes (plugin_preview); runs_here is False where v1 cannot run it yet (media inputs, the graphics card);
    unsupported: its model does not run on this computer, or the video model cannot do now what it asks for, so it is not offered."""
    # A menu keeps this order (walk 13), never by name: plugins by their manifest's file time (an update moves one to the
    # end), each one's nodes as it declared them.
    def since(plugin_id):
        found = _folder_of(plugin_id)
        return _installed_at(found[0]) if found else 0.
    from . import plugin_catalog, plugin_models, plugin_stop, plugin_video_desk
    rows, able, allowed = [], (), None
    for plugin_id, loaded in sorted(_loaded.items(), key=lambda item: (since(item[0]), item[0])):
        listed = loaded.api.official or bool(loaded.api.models) and plugin_stop.installed_from(plugin_id) == 'registry'
        for name, node in loaded.api.nodes.items():
            models = plugin_models.about(loaded.api.models, name, listed=listed) or plugin_models.own_about(plugin_id, name)
            here, asks, inputs = not (models or {}).get('unsupported'), node.get('video_model'), node['inputs']
            if asks is not None:
                able = plugin_video_desk.abilities() if able == () else able        # once for all of them, and only where one asks
                here = here and able is not None and able[0].issuperset(asks)
                if here:        # a stretch is as long as can be drawn at once, where its author names no less
                    inputs = [dict(port, longest=min(port.get('longest', able[1]), able[1])) if port['type'] == 'range' else port for port in inputs]
            stands = node.get('replaces') if node.get('replaces') in REPLACES and node.get('kind') and here else None
            if stands and not loaded.api.official:
                allowed = plugin_catalog.stands_in() if allowed is None else allowed        # read once, and only where one asks
                stands = stands if plugin_stop.installed_from(plugin_id) == 'registry' and stands in allowed.get(plugin_id, ()) else None
            media = any(port['type'] in MEDIA_TYPES for port in node['inputs'] + node['outputs'])
            rows.append(dict(type=plugin_id + '.' + name, plugin=plugin_id, name=name, label=node['label'],
                             inputs=inputs, outputs=node['outputs'], gpu=node['gpu'], preinstalled=plugin_id in PREINSTALLED,
                             runs_here=not node['gpu'] and node.get('video_model') is None and not media, preview=bool(node.get('preview')), models=models if here else None, **({} if here else dict(unsupported=True)),
                             example='/freevideo/plugins/%s/nodes/%s/example' % (plugin_id, name) if node_example(plugin_id, name) else None,
                             **{key: node[key] for key in ('doing', 'hint', 'described', 'agent') if node.get(key)}, **{said: True for said, key in (('asks', 'ask'), ('again', 'again')) if node.get(key)},
                             **(dict(category=node['category']) if node.get('category') in CATEGORIES else {}),
                             **(dict(kind=node['kind'], places=node['places']) if node.get('kind') else {}), **(dict(replaces=stands) if stands else {})))
    return rows


def time_of(value):
    """A time in a video or a sound as seconds, never rounded to a frame: a number, or as it is written ("0:05.5", "1:02:03").
    None for one left empty (from the start, to the end). ValueError for anything else."""
    if value is None or isinstance(value, str) and not value.strip():
        return None
    if isinstance(value, str):
        found = CLOCK.fullmatch(value.strip().replace('\uff1a', ':'))
        if not found:
            raise ValueError('time')
        hours, minutes, seconds = int(found[1] or 0), int(found[2] or 0), float(found[3].replace(',', '.'))
        if found[2] and seconds >= 60 or found[1] and minutes >= 60:
            raise ValueError('time')
        value = hours * 3600 + minutes * 60 + seconds
    if type(value) not in (int, float) or not 0 <= value < TIME_MOST:
        raise ValueError('time')
    return float(value)


def _value(port, value, output=False):
    kind = port['type']
    if output and kind == 'text' and isinstance(value, dict):
        return _label(value, port['name'], LIMITS['words'])     # a sentence for the person in several languages: the page shows its own, else en
    if kind == 'text' and isinstance(value, str) and len(value) <= min(LIMITS['words'], port.get('longest', LIMITS['words'])):
        return value
    if kind == 'number' and type(value) in (int, float) and value == value and abs(value) < 1e15:
        if not output and (value < port.get('min', value) or value > port.get('max', value)):
            raise ValueError(port['name'])
        return value
    if kind == 'boolean' and isinstance(value, bool):
        return value
    if kind == 'choice' and value in port.get('options', ()):
        return value
    if kind == 'color' and isinstance(value, str) and COLOR.fullmatch(value):
        return value
    if kind == 'time' and not output:
        try:
            return time_of(value)
        except ValueError:
            raise ValueError(port['name']) from None
    raise ValueError(port['name'])


def takes_context(function):
    """Whether a node's run is called as run(values, context): it has two parameters that can be given by position. One
    that only takes keywords (`run(values, *, loud=False)`) or `**kwargs` is called with the values alone. The one rule for
    the queue (plugin_node_run) and for a value-only node (run_node)."""
    import inspect
    try:
        parameters = inspect.signature(function).parameters.values()
    except (TypeError, ValueError):
        return False
    return sum(1 for p in parameters if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)) >= 2


def says(interface):
    """What of a node's context came with interface 2."""
    from .plugin_refuse import refuse
    return dict(refuse=refuse) if interface >= 2 else {}


def _in_engine(plugin_id, name, values):
    """A value-only node's outputs from a run in the engine's environment (plugin_node_run, which installs the packages it
    misses, once). Raises Refusal when the node says what is wrong with them, else RuntimeError with what that run ended with."""
    import shutil
    import tempfile
    from . import plugin_environment, plugin_refuse
    out = Path(tempfile.mkdtemp(prefix='fv-node-'))
    try:
        (out / 'inputs.json').write_text(json.dumps(values), encoding='utf-8')
        source = str(Path(__file__).resolve().parent.parent)
        subprocess.run([engine_python(), '-m', 'freevideo_engine.plugin_node_run', '--plugin', plugin_id, '--node', name,
                        '--inputs', str(out / 'inputs.json'), '--out', str(out / 'out')], cwd=source, timeout=2 * REPAIR_SECONDS,
                       env=plugin_environment.for_plugin(source),
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        try:
            result = json.loads((out / 'out' / 'result.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            result = {}
        if isinstance(result, dict) and result.get('error') == plugin_refuse.CODE:
            raise plugin_refuse.Refusal(result.get('said'), result.get('said_next'), result.get('port'))
        if not isinstance(result, dict) or not isinstance(result.get('outputs'), dict):
            raise RuntimeError(str(result.get('error') if isinstance(result, dict) else '') or 'plugin_failed')
        return result['outputs']
    finally:
        shutil.rmtree(out, ignore_errors=True)


async def run_node(plugin_id, name, values):
    """Runs a value-only node off the event loop, at most NODE_SECONDS; its outputs checked against what it declared.
    Raises LookupError (no such node), ValueError (bad input, or the node cannot run here), TimeoutError, plugin_refuse.Refusal
    (what the node says is wrong with them), or the node's
    own error, which counts toward its plugin's errors in a row like a handler's."""
    import asyncio
    from . import plugin_refuse
    plugin_id = _known(plugin_id)
    loaded = _loaded.get(plugin_id)
    node = loaded.api.nodes.get(name) if loaded is not None else None
    if node is None:
        raise LookupError(name)
    if node['gpu'] or node.get('video_model') is not None or any(port['type'] in MEDIA_TYPES for port in node['inputs'] + node['outputs']):
        raise ValueError('runs_in_queue')
    values = settled(node['inputs'], values if isinstance(values, dict) else {})
    given = {}
    for port in node['inputs']:
        value = values.get(port['name'], port.get('default'))
        given[port['name']] = _value(port, value)
    loop = asyncio.get_running_loop()
    elsewhere = threading.Event()

    def work():
        # The same way a node is called as in the queue (plugin_node_run): (values) or (values, context). The context's
        # folder is made here, in the thread that runs the node, and removed there when it returns, so a node that outlives
        # its time limit does not lose it under its feet, and nothing is left behind.
        if _shared_packages(loaded.folder):
            elsewhere.set()
            return _in_engine(plugin_id, name, given)
        try:
            return here()
        except ModuleNotFoundError:
            elsewhere.set()      # this server's environment is a small one: the node runs in the engine's, as one in the queue
            return _in_engine(plugin_id, name, given)

    def here():
        if not takes_context(node['run']):
            return node['run'](dict(given))
        import shutil
        import tempfile
        import types
        out = Path(tempfile.mkdtemp(prefix='fv-node-'))
        try:
            return node['run'](dict(given), types.SimpleNamespace(out=out, progress=lambda *args, **kwargs: None, **says(loaded.api.interface)))
        finally:
            shutil.rmtree(out, ignore_errors=True)

    async def guarded(request):
        running = loop.run_in_executor(None, work)
        done, _ = await asyncio.wait({running}, timeout=NODE_SECONDS)
        if not done and elsewhere.is_set():      # its packages may be being installed, once: the time of that is not the node's
            done, _ = await asyncio.wait({running}, timeout=2 * REPAIR_SECONDS)
        if not done:
            running.add_done_callback(lambda late: late.cancelled() or late.exception())      # nobody asks for it any more
            raise TimeoutError
        return running.result()
    loaded.api.routes[('NODE', name)] = guarded
    try:
        result = await call(plugin_id, 'NODE', name, None)
    except plugin_refuse.Refusal as error:
        error.at = error.at if isinstance(error.at, str) and error.at in given else None      # one of its own inputs, or none
        raise
    finally:
        current = _loaded.get(plugin_id)
        if current is not None:
            current.api.routes.pop(('NODE', name), None)
    if not isinstance(result, dict):
        raise ValueError('outputs')
    return {port['name']: _value(port, result.get(port['name']), output=True) for port in node['outputs']}


# ---------------------------------------------------------------- page

def _row_versions(folder, manifest):
    """previous_version (the kept one) and update_version (a newer one in the registry, as last found out) of a
    plugin of the person's; null for an official one, whose version is FreeVideo's own. model_bytes: what uninstalling
    it would free of its models. update_left: the person went back from that newer version, so the page does not ask for it again.
    does: what the version here may do, which the list tells of its newest only."""
    if folder.parent == official_root():
        return dict(previous_version=None, update_version=None, update_left=False, model_bytes=0)
    from . import plugin_dev, plugin_row_actions as rows
    # One the person made here is not replaced by the list's: theirs may be ahead of it.
    newer = None if plugin_dev.made_here(folder) else rows.update_version(manifest['id'], manifest['version'])
    return dict(previous_version=rows.previous_version(manifest['id']),
                update_version=newer, update_left=bool(newer) and rows.left().get(manifest['id']) == newer,
                model_bytes=rows.model_bytes(manifest['id']), does=[one for one in PERMISSIONS if one in (_asks(folder) or ())])


def here():
    """discover() without the ones uninstalled whose folder is still in use: for the person they are gone."""
    from . import plugin_row_actions
    gone = plugin_row_actions.leaving()
    return [row for row in discover() if row[0].parent == official_root() or row[0].name not in gone]


def _holds(folder, manifest):
    """{kind: how many} of a plugin that is here (plugin_adds.holds), its engine file read once for each version of it."""
    path = folder / manifest['engine_entry'] if manifest['engine_entry'] else None
    try:
        found = path.stat() if path else None
        return dict(_held_by(str(folder / 'plugin.json'), (folder / 'plugin.json').stat().st_mtime_ns, str(path) if path else None, found and (found.st_mtime_ns, found.st_size)))
    except (OSError, ValueError):
        return {}


@functools.lru_cache(maxsize=256)
def _held_by(manifest, _written, engine, _stamp):
    from . import plugin_adds
    return plugin_adds.holds(json.loads(Path(manifest).read_text(encoding='utf-8-sig')), Path(engine).read_text(encoding='utf-8', errors='replace') if engine else None)


def listing():
    """GET /freevideo/plugins installed[]."""
    state = read_state()
    rows = []
    from . import plugin_row_actions
    found = here()
    try:   # the newer versions the list shows are asked of the registry now and then, never while the list is built
        others = [m['id'] for f, m, _ in found if m is not None and f.parent != official_root()]
        if others:   # nothing installed by others: nothing to ask, and nothing written into the plugins folder
            plugin_row_actions.refresh_latest(others)
    except Exception:   # noqa: BLE001
        pass
    from . import plugin_catalog, plugin_usage
    listed = (plugin_catalog._kept() or {}) if any(m is not None and f.parent != official_root() for f, m, _ in found) else {}
    for folder, manifest, reason in found:
        if manifest is None:
            rows.append(dict(id=id_of_folder(folder.name) or folder.name, name=folder.name, author=None, version=None, description=None,
                             state='incompatible', reason=reason, kinds=[], adds=[], holds={}, web_entry=None, web_files=[], engine=False, repairing=False,
                             report_url=None, safe_mode_at=None, official=False, i18n={}, usage=None, previous_version=None, update_version=None, update_left=False, model_bytes=0))
            continue
        entry = state.get(manifest['id']) if isinstance(state.get(manifest['id']), dict) else {}
        current = _state_of(manifest, entry)
        safe = entry.get('safe_mode') if current == 'safe_mode' else None
        reason = None
        if current == 'safe_mode':
            reason = safe.get('reason') if safe.get('reason') in SAFE_REASONS else 'unknown'
        elif current == 'incompatible':
            reason = 'api_version'
        elif current == 'takedown':
            from . import plugin_stop
            reason = plugin_stop.why(manifest)   # stopped, all_third_party, takedown, removed (the registry's) or github_closed; None: by hand
        rows.append(dict(id=manifest['id'], name=manifest['name'], author=manifest['author'],
                         version=manifest['version'], description=manifest['description'], state=current,
                         reason=reason, lacks=safe.get('lacks') if reason == 'import_failed' and safe.get('lacks') in ('connection', 'space', 'windows', 'turn', 'memory') else None,
                         kinds=manifest['kinds'], adds=manifest['adds'], holds=_holds(folder, manifest), web_entry=manifest['web_entry'], web_files=manifest.get('web_files') or [],
                         engine=bool(manifest['engine_entry']), report_url=manifest['report_url'],
                         official=folder.parent == official_root(), i18n=manifest['i18n'], installed_at=manifest['installed_at'],
                         usage=plugin_usage.shown(manifest['id'], folder, manifest.get('usage')), workflows=manifest.get('workflows') or [], skills=sum(not (isinstance(row, dict) and row.get('for')) for row in manifest.get('skills') or []),
                         repairing=manifest['id'] in _repairing, based_on=manifest.get('based_on'), **_author_says(folder, manifest, entry, listed),
                         preinstalled=manifest['id'] in PREINSTALLED_ROWS, available=is_available(manifest['id']),
                         takes=list(ONE_PRESS.get(manifest['id'], ())),
                         safe_mode_at=safe.get('at') if safe and safe.get('reason') == 'startup_failed' else None,
                         **_row_versions(folder, manifest)))
    if any(manifest and manifest.get('needs') for _, manifest, _ in found):
        from . import plugin_needs
        on = {row['id']: (row['version'], row['state'] in ('enabled', 'trial')) for row in rows if row['state'] != 'incompatible' and not row['available']}
        beside = plugin_needs.beside({m['id']: (*on[m['id']], m.get('needs') or {}) for _, m, _ in found if m is not None and m['id'] in on})
        for row in rows:
            row.update(beside.get(row['id'], {}))
    return rows


def _author_says(folder, manifest, entry, listed):
    """login, avatar (plugin_faces) and readme (plugin_readme) of a plugin that is not FreeVideo's own, and icon: whether it has
    one to show, its author's picture where it brings none (`icon` below)."""
    if folder.parent == official_root():
        return dict(icon=bool(manifest.get('icon')))
    from . import plugin_faces, plugin_readme
    plugin_id, source = manifest['id'], entry.get('source') if isinstance(entry.get('source'), dict) else {}
    out = plugin_faces.of_installed(plugin_id, source, listed)
    out['icon'] = bool(manifest.get('icon') or out.get('avatar'))
    if source.get('kind') in ('github', 'registry') or not plugin_readme.has_none(plugin_readme.Folder(folder)):
        out['readme'] = '/freevideo/plugins/%s/readme' % plugin_id
    return out


def icon(plugin_id):
    """(content type, bytes) of the plugin's icon as the page may show it, or None. Its author's picture where it brings none."""
    from . import plugin_icon
    folder = folder_of(plugin_id)
    if folder is None or not folder.is_dir():
        return None
    try:
        manifest = read_manifest(folder)
    except ValueError:
        return None
    if manifest.get('icon'):
        return plugin_icon.served(folder, manifest['icon'])
    if folder.parent == official_root():
        return None
    from . import plugin_catalog, plugin_faces, plugin_row_actions
    face = plugin_faces.file_at(plugin_faces.of_installed(manifest['id'], plugin_row_actions._source_of(manifest['id']), plugin_catalog._kept() or {}).get('avatar'))
    return ('image/png', face.read_bytes()) if face else None


def report(plugin_id):
    """{text, fields} for "tell the author", or None without an error on record."""
    plugin_id = _known(plugin_id)
    state = read_state()
    entry = state.get(plugin_id) if isinstance(state.get(plugin_id), dict) else {}
    error = entry.get('last_error')
    safe = entry.get('safe_mode')
    # Stopped because FreeVideo did not start after it: that is what the author is told, not an older error.
    if isinstance(safe, dict) and safe.get('reason') == 'startup_failed' and (
            not isinstance(error, dict) or (error.get('at') or 0) <= (safe.get('at') or 0)):
        error = dict(stage='startup', error='', at=safe.get('at'), version=safe.get('version'))
    if not isinstance(error, dict):
        return None
    import platform
    from . import __version__
    fields = dict(plugin=plugin_id, plugin_version=error.get('version'), freevideo=__version__,
                  system='%s %s' % (platform.system(), platform.release()), stage=error.get('stage'),
                  error=error.get('error') or '', at=error.get('at'))
    text = '\n'.join(['Plugin: %s %s' % (plugin_id, fields['plugin_version'] or ''),
                      'FreeVideo: %s' % fields['freevideo'], 'System: %s' % fields['system'],
                      'Stage: %s' % fields['stage'], '', fields['error']]).strip()
    return dict(text=text[:REPORT_CHARACTERS], fields=fields)


def web_file(plugin_id, relative):
    """A file of an enabled plugin's page side (its web/ folder), or None."""
    folder = folder_of(plugin_id)
    if folder is None or folder.parent != root() or folder.is_symlink() or not (folder / 'web').is_dir():
        return None
    try:
        manifest = read_manifest(folder)
    except ValueError:
        return None
    entry = read_state().get(manifest['id'])
    if _state_of(manifest, entry if isinstance(entry, dict) else {}) not in ('enabled', 'trial'):
        return None
    path = _inside(folder / 'web', relative)
    return path if path is not None and path.is_file() else None


def web_domains(plugin_id):
    """The hostnames an enabled plugin's page side may go online to from its frame (plugin_frames, connect-src): its
    manifest's domains when its permissions say "network" and the list is what the registry accepts, less any name of one
    part or all digits (this computer, a local name, an address); [] otherwise."""
    folder = folder_of(plugin_id)
    if folder is None or folder.parent != root() or folder.is_symlink():
        return []
    try:
        manifest, value = read_manifest(folder), _manifest_value(folder)
    except ValueError:
        return []
    entry = read_state().get(manifest['id'])
    if _state_of(manifest, entry if isinstance(entry, dict) else {}) not in ('enabled', 'trial'):
        return []
    permissions, domains = value.get('permissions'), value.get('domains')
    from . import plugin_registry
    if not isinstance(permissions, list) or 'network' not in permissions or plugin_registry.domains_problem(domains):
        return []
    return [d for d in domains if _reachable_name(d)]


# Names that are this computer or the local network (Chrome takes *.localhost to this computer). The registry takes full
# hostnames only (no wildcard), and so does the frame; a name ending in a dot is refused there too.
LOCAL_SUFFIXES = ('localhost', 'local', 'internal', 'home.arpa', 'lan', 'intranet', 'corp', 'home', 'test', 'invalid', 'example')


def _reachable_name(name):
    if name.startswith('*.') or name.endswith('.') or '.' not in name or name.rsplit('.', 1)[-1].isdigit():
        return False
    return not any(name == s or name.endswith('.' + s) for s in LOCAL_SUFFIXES)