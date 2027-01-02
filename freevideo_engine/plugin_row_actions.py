"""The plugin row's menu: uninstall, update and restore the previous version (internal; plugins launch 0.7.3).

Routes (plugin_routes; this computer and the page's header), `{ok, ...}` or a non-2xx `{error: <code>}`:
- POST /freevideo/plugins/<owner>/<name>/uninstall  turned off first, then its folder removed; its settings (the state
  entry) stay, so putting it back finds them as they were. One the person made is put aside for ASIDE_DAYS instead (`undo: true`)
- POST /freevideo/plugins/<owner>/<name>/uninstall/undo   that one is back as it was
- POST /freevideo/plugins/<owner>/<name>/update     the newest version this FreeVideo can use, fetched and checked as an
  install is (plugin_install: the signed index, the archive's size and sha256); the version it replaces is kept once
- POST /freevideo/plugins/<owner>/<name>/previous   the kept version comes back; the one it replaces is kept in turn; where each
  came from (the list, a GitHub address, made here) goes with it

Errors (codes): not_installed, installed (an undo, and another one has its place), official, made_here, no_previous,
download_failed, verify_failed, no_space, busy. One plugin's action never touches another; a step that fails puts the folders
back as they were.

An engine part that is already imported stays as it is until the next start (`restart: true`): its modules cannot be
replaced under a running engine. One that is not imported yet is imported once nothing is being made, as an install is.
"""
import contextlib
import functools
import json
import os
import shutil
import threading
import time
from pathlib import Path

from . import plugin_host, plugin_making
from .disk_space import ran_out

PREVIOUS = '.previous'          # <root>/.previous/<folder>: the version an update or a restore replaced
STAGING = '.staging'
LATEST = '.latest_versions.json'
LATEST_EVERY = 290              # seconds: plugin_stop comes by every 300
RETRY_AFTER = 290
LOOK_EVERY = 60                 # the plugins page asks as it opens (look_now)
ONE_EVERY = 30                  # the page asks for the one that is in use: its own page, its card on the canvas
ASK_SECONDS = 18                # what is asked for by a page has an answer by then, whole or not
DIRECT_AT_MOST = 20             # repositories asked at each of the looks in between, in turn
PENDING = '.delete_at_start.json'
EARLIER = 'previous_source'     # in the state: where the version in .previous came from, when not from where this one did
DOWNLOADED = '.downloads_to_delete.json'      # plugins whose downloaded models were in use when they were uninstalled
ASIDE = '.uninstalled'          # <root>/.uninstalled/<folder>, <folder>.previous and <folder>.json (its state): see _aside
ASIDE_DAYS = 30
_locks = {}
_guard = threading.Lock()


class Failed(Exception):
    def __init__(self, code, **more):
        super().__init__(code)
        self.code, self.more = code, more       # more: what the page is told beside the code


def _lock(plugin_id):
    with _guard:
        return _locks.setdefault(plugin_id, threading.Lock())


def _folder(plugin_id):
    try:
        return plugin_host.folder_name(plugin_host.plugin_id(plugin_id))
    except ValueError:
        raise Failed('not_installed') from None


def _installed(plugin_id):
    """(folder, manifest) of an installed plugin of the person's; Failed not_installed / official."""
    folder = plugin_host.folder_of(plugin_id)
    if folder is None or not folder.is_dir():
        raise Failed('not_installed')
    if folder.parent == plugin_host.official_root():
        raise Failed('official')
    if folder.is_symlink():
        raise Failed('not_installed')
    try:
        return folder, plugin_host.read_manifest(folder)
    except (ValueError, OSError):
        return folder, None


def previous_folder(plugin_id):
    return plugin_host.root() / PREVIOUS / _folder(plugin_id)


def previous_version(plugin_id):
    """The version kept as the previous one, or None."""
    try:
        folder = previous_folder(plugin_id)
        return plugin_host.read_manifest(folder)['version'] if folder.is_dir() else None
    except (ValueError, OSError, Failed):
        return None


def _runs(plugin_id):
    """Whether this engine has the plugin's code imported (its modules then stay until the next start)."""
    return plugin_id in plugin_host._loaded


def _forget(plugin_id):
    plugin_host._loaded.pop(plugin_id, None)


def _forget_source(plugin_id):
    """Uninstalled, where it came from and that the person used it go too: a folder put there later is not that plugin
    (plugin_stop.outside, plugin_host.assistant_may_run)."""
    with plugin_host.changing() as state:
        entry = state.get(plugin_id)
        for key in ('source', EARLIER, 'person', 'ran') if isinstance(entry, dict) else ():
            entry.pop(key, None)


def _move(source, target):
    """A folder renamed; one that a scanner holds (Windows) is asked again for a second, not longer: one that is really in use has
    another way, and the others wait for held() meanwhile."""
    plugin_host._rename(source, target, time.monotonic() + 1)


def _remove(path, then=lambda: None, to=None):
    """A folder away in one rename, then deleted (a half-deleted plugin folder is never left where it is read). `then`: what
    is written of it, in the same step as the rename. `to`: it is kept there instead."""
    if not os.path.lexists(path):
        then()
        return
    gone = to or plugin_host.root() / STAGING / ('%s.gone-%d' % (Path(path).name, time.time_ns()))
    gone.parent.mkdir(parents=True, exist_ok=True)
    with plugin_host.held():
        _move(path, gone)
        then()
    if to is None:
        shutil.rmtree(gone, ignore_errors=True)


def _own(plugin_id):
    """Whether the person made it here: nothing else has a copy, so its uninstall can be undone."""
    from . import plugin_mine
    plugin_host._stored()       # where each came from is in it: OSError when it cannot be read now
    try:
        plugin_mine._own_folder(plugin_id)
    except plugin_mine.Failed:
        return False
    return True


def uninstall(plugin_id, *, busy=lambda: False):
    """{ok, restart}: turned off, its folder (and the kept previous version) removed, its settings kept. freed_bytes
    too where it has models: those it declares that nothing else here uses, and those its code downloaded, are deleted.
    undo: true for one the person made, whose folders are put aside (undo_uninstall)."""
    if plugin_host.uninstall_available(plugin_id):      # a one-press official one: off and available again, nothing deleted
        return dict(ok=True, restart=False)
    with _lock(plugin_id):
        folder, manifest = _installed(plugin_id)
        own = _own(plugin_id)
        if own and folder.name in leaving():
            raise Failed('not_installed')       # uninstalled already, and in use: what was written of it for the undo stays
        models = _models_of(manifest) + _models_of(_manifest(previous_folder(plugin_id)))
        from . import plugin_dev, plugin_models, plugin_node_queue
        if plugin_node_queue.QUEUE.stop_fetching(plugin_id):
            # Some may still come after they are deleted here: written down first, for the next start if FreeVideo ends before they do.
            plugin_models.put_off(plugin_id, [row for model in models for row in model['files']], [model['name'] for model in models if model['name']])
        was_running = _runs(plugin_id)
        if not own:
            _keep_aside(folder.name)        # what this one replaced is not what is uninstalled
        full, older = False, []
        aside, aside_previous, record = _aside(folder.name) if own else (None, None, None)
        # One's own is only renamed: all of it one step, so that another program starting now does not take it for one cut short.
        with plugin_host.held() if own else contextlib.nullcontext():
            if own:
                _write_record(plugin_id, folder.name)
                older = _away(aside, aside_previous)        # one uninstalled before: once this one is sure to be written down
            try:
                try:
                    plugin_host.set_disabled(plugin_id, True)
                except OSError as error:
                    if not ran_out(error):
                        raise
                    full = True     # no room even for that: it goes all the same, and what is written of it once its files are gone
                    plugin_host.apply_now(plugin_id, False)
                _forget(plugin_id)
                _keep_gone(plugin_id, manifest)

                def let_go():
                    if not full:
                        with contextlib.suppress(OSError) if own else contextlib.nullcontext():     # its own: the next start does it
                            _forget_source(plugin_id)
                    _unmark(folder)         # a mark still there would bring the version before back at the next start
                try:
                    _remove(folder, then=let_go, to=aside)
                except OSError:
                    # In use (Windows): it is off already, and its folder is removed at the next start. Done, for the person.
                    _delete_at_start(folder)
                    _unmark(folder)
                    was_running = True
            except Exception:
                if own and os.path.lexists(folder):     # not uninstalled: a start must not take this for one cut short
                    _unwrite(record)
                raise
            kept = previous_folder(plugin_id)
            try:
                if not own and plugin_dev.made_here(kept):      # what replaced it is uninstalled, not what the person made
                    os.replace(kept, kept.with_name('%s.mine-%d' % (kept.name, time.time_ns())))
                else:
                    _remove(kept, to=aside_previous)
            except OSError:
                if not own:         # its own is put aside at the next start
                    _delete_at_start(kept)
        for path in older:
            shutil.rmtree(path, ignore_errors=True)
        if not own:
            plugin_making.forget(plugin_id)
        downloaded = _let_go_downloaded(plugin_id)
        freed = downloaded + (_let_go(plugin_id, models) if models else 0)
        if full:
            with contextlib.suppress(OSError):
                plugin_host.set_disabled(plugin_id, True, apply=False)
                _forget_source(plugin_id)
        return dict(ok=True, restart=was_running, **(dict(undo=True) if own else {}), **(dict(freed_bytes=freed) if models or downloaded else {}))


def _aside(name):
    """Where the plugin in folder `name` is put aside, its previous version, and the record: its state before the uninstall. The
    record is written before the folder moves and goes last, so a start knows of an uninstall or an undo that was cut short.
    Its versions stay where they are (plugin_git.git_dir): they are found by the folder's name again."""
    base = plugin_host.root() / ASIDE
    return base / name, base / (name + '.previous'), base / (name + '.json')


def _write_record(plugin_id, name):
    try:
        plugin_host.keep(ASIDE + '/' + name + '.json', dict(state=plugin_host._stored().get(plugin_id)))
    except OSError as error:
        if ran_out(error):
            raise Failed('no_space') from None      # never deleted for good because there is no room to write down an undo
        raise


def _unwrite(record):
    """The record goes. While another program holds it (an antivirus), it is asked again; then it says nothing any more, or a later
    start would put the plugin's state back to what it was."""
    for wait in (.02, .05, .1, .2, None):
        try:
            return record.unlink(missing_ok=True)
        except OSError:
            if wait is not None:
                time.sleep(wait)
    with contextlib.suppress(OSError):
        record.write_text('{}', encoding='utf-8')


def _away(*paths):
    """Those of these folders that are there, moved to where a start deletes them; the caller deletes them past held()."""
    gone = []
    for path in filter(os.path.lexists, paths):
        to = plugin_host.root() / STAGING / ('%s.gone-%d' % (path.name, time.time_ns()))
        with contextlib.suppress(OSError):
            to.parent.mkdir(parents=True, exist_ok=True)
            os.replace(path, to)
            gone.append(to)
    return gone


def _keep_aside(name):
    """One the person made was uninstalled, and another with its id has come and goes now: there is nothing to undo any more, but what
    the person made is not deleted for it. It is kept as when an update replaces it, beside the previous versions."""
    aside, previous, record = _aside(name)
    if not os.path.lexists(aside):
        return
    kept = plugin_host.root() / PREVIOUS / ('%s.mine-%d' % (name, time.time_ns()))
    with plugin_host.held():
        kept.parent.mkdir(parents=True, exist_ok=True)
        _move(aside, kept)
        _unwrite(record)
        older = _away(previous)
    for path in older:
        shutil.rmtree(path, ignore_errors=True)


def _drop_aside(plugin_id, name):
    aside, previous, record = _aside(name)
    _unwrite(record)      # first: what is left without one is deleted at the next start
    if not os.path.lexists(plugin_host.root() / name):      # else they are another's, made or installed since
        plugin_making.forget(plugin_id)
    for path in _away(aside, previous):
        shutil.rmtree(path, ignore_errors=True)


def _previous_back(name):
    previous, kept = _aside(name)[1], plugin_host.root() / PREVIOUS / name
    if previous.is_dir() and not os.path.lexists(kept):
        kept.parent.mkdir(parents=True, exist_ok=True)
        _move(previous, kept)


def _as_it_was(plugin_id, name):
    """Its folder is in its place: its previous version and its state too, as they were before the uninstall."""
    record = _aside(name)[2]
    _previous_back(name)
    try:
        said = json.loads(_read_mark(record))
    except ValueError:
        said = {}       # it says nothing that can be used: the plugin stays off
    with plugin_host.changing() as state:
        if isinstance(said, dict) and isinstance(said.get('state'), dict):
            state[plugin_id] = said['state']
        elif isinstance(said, dict) and 'state' in said:
            state.pop(plugin_id, None)
    if name in leaving():
        _stay(name)
    _unwrite(record)


def undo_uninstall(plugin_id, *, busy=lambda: False):
    """{ok, restart, repairing}: one the person made is back as its uninstall found it. The models it declares were deleted there;
    they are downloaded again when it is used, as at its first use (plugin_models.ensure)."""
    with _lock(plugin_id):
        folder = plugin_host.root() / _folder(plugin_id)
        aside, _, record = _aside(folder.name)
        with plugin_host.held():
            here = os.path.lexists(folder)
            in_use = here and folder.name in leaving()      # it was, so its folder never moved
            if here and not in_use:
                raise Failed('installed')       # another one, or this one: undone already, and asked again
            if not record.is_file() or not (in_use or aside.is_dir()):
                raise Failed('not_installed')
            try:
                if not in_use:
                    _move(aside, folder)
                _as_it_was(plugin_id, folder.name)
            except OSError as error:
                if not in_use and not os.path.lexists(aside):
                    with contextlib.suppress(OSError):      # else the next start finishes the undo
                        _move(folder, aside)
                raise Failed('no_space' if ran_out(error) else 'busy') from None
        manifest = _manifest(folder)
        if not (plugin_host.read_state().get(plugin_id) or {}).get('disabled'):
            from . import plugin_restart
            plugin_restart.lifted(plugin_id)
        return dict(ok=True, **(_after(plugin_id, manifest, False, busy) if manifest else dict(restart=False, repairing=False)))


def _settle_aside():
    """At a start, before any plugin is read: an uninstall of one the person made, or its undo, that was cut short is finished or
    taken back; one that was in use is put aside now; what has been there for ASIDE_DAYS is deleted."""
    base = plugin_host.root() / ASIDE
    if not base.is_dir():
        return
    with plugin_host.held():
        for record in sorted(base.glob('*.json')):
            the_id = plugin_host.id_of_folder(record.stem)
            if the_id:
                with contextlib.suppress(OSError):      # tried again at the next start
                    _settle(the_id, record.stem)
        for path in list(base.iterdir()):
            if path.suffix != '.json' and not (base / (path.name.split('.')[0] + '.json')).exists():
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    with contextlib.suppress(OSError):
                        path.unlink()


def _settle(plugin_id, name):
    folder, kept = plugin_host.root() / name, plugin_host.root() / PREVIOUS / name
    aside, previous, record = _aside(name)
    if os.path.lexists(folder) and name in leaving():
        models = _models_of(_manifest(folder))
        shutil.rmtree(aside, ignore_errors=True)
        os.replace(folder, aside)
        _stay(name)
        if models:
            _let_go(plugin_id, models)
    if not os.path.lexists(folder):
        if not aside.is_dir():
            record.unlink()
            return
        if kept.is_dir() and not os.path.lexists(previous):
            os.replace(kept, previous)
        _forget_source(plugin_id)
    elif not os.path.lexists(aside):
        _as_it_was(plugin_id, name)
        return
    if time.time() - record.stat().st_mtime > ASIDE_DAYS * 24 * 3600:
        _drop_aside(plugin_id, name)


def _manifest(folder):
    try:
        return plugin_host.read_manifest(folder) if folder.is_dir() else None
    except (ValueError, OSError):
        return None


def _models_of(manifest):
    return list(manifest['models']) if manifest else []


def _let_go(plugin_id, models):
    """Bytes freed: `models` it no longer declares, unless another plugin does. What cannot be deleted never fails the action."""
    from . import plugin_models
    try:
        return plugin_models.release(plugin_id, models)
    except OSError:
        return 0


def _let_go_downloaded(plugin_id):
    """Bytes freed of what its code downloaded; what is still in use is deleted at the next start (_release_downloaded)."""
    from . import plugin_download
    freed, left = plugin_download.let_go(plugin_id)
    if left:
        try:
            with plugin_host.held():
                plugin_host.keep(DOWNLOADED, sorted({*_put_off(), plugin_id}))
        except OSError:
            pass
    return freed


def _put_off():
    try:
        names = json.loads((plugin_host.root() / DOWNLOADED).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    return [name for name in names if isinstance(name, str) and plugin_host.plugin_id(name)] if isinstance(names, list) else []


def _release_downloaded():
    """At a start: what was in use at an uninstall, unless the plugin has been installed again."""
    names = _put_off()
    try:
        (plugin_host.root() / DOWNLOADED).unlink(missing_ok=True)
    except OSError:
        return
    for name in names:
        folder = plugin_host.folder_of(name)
        if folder is None or not folder.is_dir() or folder.name in leaving():
            _let_go_downloaded(name)


def model_bytes(plugin_id):
    """Bytes of models its uninstall would free, for the page to say before it asks."""
    from . import plugin_download, plugin_models
    try:
        folder, manifest = _installed(plugin_id)
        return (plugin_models.release(plugin_id, _models_of(manifest) + _models_of(_manifest(previous_folder(plugin_id))), dry=True)
                + plugin_download.let_go(plugin_id, dry=True)[0])
    except (Failed, OSError):
        return 0


def _delete_at_start(folder):
    path = plugin_host.root() / PENDING
    with plugin_host.held():
        try:
            names = json.loads(path.read_text(encoding='utf-8'))
            names = names if isinstance(names, list) else []
        except (OSError, ValueError):
            names = []
        relative = os.path.relpath(folder, plugin_host.root())
        if relative not in names:
            names.append(relative)
        plugin_host.keep(PENDING, names)


def leaving():
    """The folders an uninstall could not remove while they were in use, by name: uninstalled, as the person sees it."""
    try:
        names = json.loads((plugin_host.root() / PENDING).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return set()
    return {name for name in names if isinstance(name, str)} if isinstance(names, list) else set()


def stays(plugin_id):
    """Turned on or installed again before that start: its folder is not removed there. Whether it was to be."""
    folder = plugin_host.folder_of(plugin_id)
    if folder is None or folder.name not in leaving():
        return False
    _stay(folder.name)
    with contextlib.suppress(OSError):      # nothing to undo any more
        _previous_back(folder.name)
        _unwrite(_aside(folder.name)[2])
    return True


def _stay(name):
    with plugin_host.held():
        kept = sorted(leaving() - {name})
        if kept:
            plugin_host.keep(PENDING, kept)
        else:
            (plugin_host.root() / PENDING).unlink(missing_ok=True)


def remove_now(plugin_id):
    """Whether the folder an uninstall could not remove is gone now (one the person made: put aside), nothing using it any more."""
    folder = plugin_host.folder_of(plugin_id)
    if folder is None or folder.name not in leaving():
        return False
    try:
        aside, _, record = _aside(folder.name)
        _remove(folder, then=lambda: _forget_source(plugin_id), to=aside if record.exists() else None)
    except OSError:
        return False
    _stay(folder.name)
    return True


def delete_pending():
    """At a start, before any plugin is read: the folders an uninstall could not remove while they were in use. Only
    folders directly inside the plugins folder or .previous; a name that goes anywhere else is dropped unread."""
    from . import plugin_models
    plugin_models.release_pending()
    _release_downloaded()
    _sweep()
    _settle_aside()
    base = plugin_host.root()
    path = base / PENDING
    if not path.is_file():
        return
    with plugin_host.held():
        try:
            names = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return
        kept = []
        for name in names if isinstance(names, list) else []:
            parts = Path(name).parts if isinstance(name, str) else ()
            ok = (len(parts) == 1 and not parts[0].startswith('.')) or (len(parts) == 2 and parts[0] == PREVIOUS and not parts[1].startswith('.'))
            target = base / name if ok else None
            if target is None or target.is_symlink():
                continue
            try:
                if len(parts) == 1 and target.exists() and _aside(name)[2].exists():
                    kept.append(name)       # one the person made, still in use: put aside at a later start (_settle), never deleted
                    continue
                if target.exists():
                    the_id, models = plugin_host.id_of_folder(target.name), _models_of(_manifest(target))
                    shutil.rmtree(target)
                    if the_id and models:
                        _let_go(the_id, models)
                if len(parts) == 1 and plugin_host.id_of_folder(parts[0]):
                    _forget_source(plugin_host.id_of_folder(parts[0]))
            except OSError:
                kept.append(name)
        try:
            if kept:
                plugin_host.keep(PENDING, kept)
            else:
                path.unlink()
        except OSError:
            pass


LEFT_AFTER = 24 * 3600


def _sweep():
    """What an install or update that was cut off (the computer went off, the program was closed) left in the staging folder: each
    has a name of its own, so nothing else would take it away. Not the ones of today: another program may be at it. A version being
    gone back to is there under its old date, so none is taken while a change of version goes on or waits to be put right."""
    try:
        old = [path for path in (plugin_host.root() / STAGING).iterdir()
               if path.is_dir() and not path.is_symlink() and time.time() - path.stat().st_mtime > LEFT_AFTER]
        if old:
            with plugin_host.held():
                if not any((plugin_host.root() / SWAPS).glob('*.json')):
                    for path in old:
                        shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


SWAPS = '.swaps'                 # <root>/.swaps/<folder>.json: a change of version under way, for a start after a cut


def _mark(folder, fresh, side=None, restore=False):
    """Written before the first rename of a change of version and taken away after the last: recover_swaps reads it
    when the power or the program stopped between them."""
    base = plugin_host.root()
    (base / SWAPS).mkdir(parents=True, exist_ok=True)
    name = SWAPS + '/' + folder.name + '.json'
    plugin_host.keep(name, dict(fresh=os.path.relpath(fresh, base), side=os.path.relpath(side, base) if side else None, restore=restore))
    return base / name


def recover_swaps():
    """At a start, before any plugin is read: a change of version that was cut short is finished or taken back, so the
    plugin is there and the version to go back to is not lost. Its mark is read only once no other program is at a change: one
    that is there then was left by a program that stopped, not by one still moving the folders."""
    if any((plugin_host.root() / SWAPS).glob('*.json')):
        with plugin_host.held():
            _recover_swaps(plugin_host.root())


def _read_mark(path):
    """Its bytes; asked a few times, as another program (an antivirus) may hold the file for a moment."""
    for left in (2, 1, 0):
        try:
            return path.read_bytes()
        except OSError:
            if not left:
                raise
            time.sleep(.1)


def write_id(folder, plugin_id):
    """`plugin_id` as the id in the folder's plugin.json and on its own cards in its workflows, the rest as it is; each file is the
    former one or the new one, never half, and plugin.json comes last: until then finish_new_ids does it again."""
    from . import plugin_workflows
    from .monitoring import replace_bytes
    manifest = json.loads((folder / 'plugin.json').read_text(encoding='utf-8'))
    was, manifest['id'] = manifest['id'], plugin_id
    beside = folder.with_name('.%s.id' % folder.name)
    try:
        plugin_workflows.moved(folder, was, plugin_id)
        replace_bytes(folder / 'plugin.json', (json.dumps(manifest, indent=2, ensure_ascii=False) + '\n').encode(), temporary=beside)
    except BaseException:
        with contextlib.suppress(OSError):
            plugin_workflows.moved(folder, plugin_id, was)
        raise
    finally:
        with contextlib.suppress(OSError):
            beside.unlink(missing_ok=True)


def finish_new_ids():
    """At a start, before any plugin is read: one made here that was getting another id when the power went (plugin_publish_page.adopt)
    has a folder of the one name and the other's id. It is given its folder's. Not where a plugin has the id its file says: such a folder is
    a copy somebody made."""
    from . import plugin_dev
    for folder in sorted(plugin_host.root().iterdir()):
        named = plugin_host.id_of_folder(folder.name)
        if named is None or named.startswith(plugin_host.OFFICIAL_OWNER + '/') or folder.is_symlink() or not plugin_dev.made_here(folder):
            continue
        said = plugin_host.plugin_id(plugin_dev.raw_id(folder))
        if said in (None, named) or plugin_host.folder_of(said).exists():
            continue
        with contextlib.suppress(OSError, ValueError), plugin_host.held():
            write_id(folder, named)


def _inside(base, name, where):
    """The folder a mark names, only one that a change of version puts there: below `where` in the plugins folder. Else ValueError:
    what is moved or deleted for a mark is never anything of the person's."""
    parts = Path(name).parts
    if Path(name).is_absolute() or len(parts) < 2 or parts[0] != where or '..' in parts:
        raise ValueError(name)
    return base / name


def _unmark(folder):
    with contextlib.suppress(OSError):
        (plugin_host.root() / SWAPS / (folder.name + '.json')).unlink()


def _recover_swaps(base):
    until = plugin_host._rename_until()
    for path in sorted((base / SWAPS).glob('*.json')):
        try:
            said = _read_mark(path)
        except OSError:
            continue        # there, and not readable just now: it still says what is where, so it is kept for the next start
        try:
            value = json.loads(said)
            fresh = _inside(base, value.get('fresh'), STAGING)
            side = _inside(base, value['side'], PREVIOUS) if value.get('side') else None
            if side is not None and (side.parent != base / PREVIOUS or not side.name.startswith(path.stem + '.old-')):
                raise ValueError(value['side'])         # nor the version kept, nor another plugin's
        except (ValueError, TypeError, AttributeError):
            fresh, side, value = None, None, {}
        folder, keep = base / path.stem, base / PREVIOUS / path.stem
        try:
            if fresh is not None:
                if folder.exists() and not fresh.exists():       # the new one is in place
                    if side is not None and keep.exists():
                        _drop(side)
                    elif side is not None and side.exists():
                        plugin_host._rename(side, keep, until)       # the change failed, and this one could not be put back then
                else:
                    if not folder.exists() and keep.exists():
                        plugin_host._rename(keep, folder, until)
                    if not keep.exists():
                        # What was to be gone back to, else the version kept before this change began.
                        source = fresh if value.get('restore') else side
                        if source is not None and source.exists():
                            plugin_host._rename(source, keep, until)
            elif not folder.exists() and keep.exists():
                plugin_host._rename(keep, folder, until)            # it says nothing that can be used: the plugin itself comes first
            path.unlink()
        except OSError:
            continue                                             # tried again at the next start


def _swap_in(plugin_id, folder, fresh, restore=False, until=None):
    """`fresh` (a folder) becomes the plugin's folder; the one it replaces becomes the previous version. Every step is
    a rename; one that fails puts the others back. `until`: plugin_host._rename_until(), of a change that began before this."""
    until = plugin_host._rename_until() if until is None else until
    keep = previous_folder(plugin_id)
    keep.parent.mkdir(parents=True, exist_ok=True)
    side = keep.with_name(keep.name + '.old-%d' % time.time_ns())
    moved = []
    try:
        mark = _mark(folder, fresh, side, restore)
        if os.path.lexists(keep):
            plugin_host._rename(keep, side, until)
            moved.append((side, keep))
        plugin_host._rename(folder, keep, until)
        moved.append((keep, folder))
        plugin_host._rename(fresh, folder, until)
    except OSError:
        back, until = True, plugin_host._rename_until()
        for source, destination in reversed(moved):
            try:
                plugin_host._rename(source, destination, until)
            except OSError:
                back = False
        if back:        # else the next start puts them back
            _unmark(folder)
        raise Failed('busy') from None
    _drop(side)
    with contextlib.suppress(OSError):
        mark.unlink()


def _drop(side):
    """The version before the one kept goes; one the person made stays beside it under another name, as it may hold what no saved
    version has (its ignored files)."""
    from . import plugin_dev
    if plugin_dev.made_here(side):
        with contextlib.suppress(OSError):
            os.replace(side, side.with_name(side.name.replace('.old-', '.mine-')))
    else:
        shutil.rmtree(side, ignore_errors=True)


@contextlib.contextmanager
def _now_from(plugin_id, source=None):
    """Around a change of version (the caller has held()): its record says where the version put in place came from, and keeps
    where the other one did. `source` of a new one; None: the two change places, as their folders do. Written first, as at an
    install: a new version without it reads as a folder from elsewhere. As it was when the change fails."""
    with plugin_host.changing() as state:
        entry = state.setdefault(plugin_id, {})
        before, was = dict(entry), entry.get('source')
        now = source if source is not None else entry.get(EARLIER, was)
        entry.update({'source': now, EARLIER: was})
        if now == was:
            del entry[EARLIER]
        if now is None:
            del entry['source']
    try:
        yield
    except BaseException:
        with contextlib.suppress(OSError), plugin_host.changing() as state:
            state[plugin_id] = before
        raise


LOAD_SECONDS = 10      # an answer waits this long for the new version to be imported, so that it can say how that went


def _after(plugin_id, manifest, was_running, busy):
    """{restart, repairing}: the engine part of the version now in the folder is imported, in place of the one imported before.
    One that cannot be let go while FreeVideo runs (plugin_host.replaceable) needs the next start."""
    restart = bool(was_running) and not plugin_host.replaceable(plugin_id)
    repairing = False
    if was_running and not restart and not manifest['engine_entry']:
        plugin_host.let_go(plugin_id)       # this version has no engine part: nothing would take the older one's place
    if manifest['engine_entry'] and not restart:
        state = plugin_host.read_state().get(plugin_id) or {}
        if not state.get('disabled'):
            try:
                repairing = bool(plugin_host.missing_packages(plugin_host.folder_of(plugin_id)))
            except Exception:   # noqa: BLE001 - what is missing is found out again by the import
                repairing = False
            worker = plugin_host.load_live(plugin_id, busy=busy, again=was_running)
            if was_running and not repairing and not busy():
                worker.join(LOAD_SECONDS)
    return dict(restart=restart, repairing=repairing)


# Why there is nothing to update to (plugin_install.Refused), which another try does not change: the page says it and offers no Retry.
LASTING = ('paused', 'withdrawn', 'not_found', 'no_version', 'other_version')


def _twice(function, plugin_id, busy):
    """One more try after a failure (a download cut short, a folder just let go): the person is told only when both fail."""
    try:
        return function(plugin_id, busy=busy)
    except Failed as failed:
        if failed.code in ('not_installed', 'official', 'made_here', 'no_previous', *LASTING):
            raise
        return function(plugin_id, busy=busy)


def update(plugin_id, *, busy=lambda: False, allow=(), version=None):
    """`allow`: what the person was told a new version may do beyond this one, and said yes to. Without it nothing is
    changed and the answer names it: {ok: false, error: 'asks_more', version, asks}. `version`: the one the person chose of
    versions(), older or newer; checked as the newest is, and no other one is taken in its place."""
    allowed = {one for one in allow if isinstance(one, str)} if isinstance(allow, (list, tuple, set)) else set()
    return _twice(functools.partial(_update, allowed=allowed, wanted=version), plugin_id, busy)


def _choices(entry):
    """The rows of the list this FreeVideo can use, the newest first: none that was taken down, is advised against, held, out of
    range or in need of another version of a package the engine has."""
    from . import plugin_registry
    product = plugin_registry.current_product_version()
    good = [row for row in entry.get('versions') or [] if isinstance(row, dict) and row.get('api') in plugin_host.APIS
            and plugin_registry.usable(dict(entry, versions=[row]), product) is not None and not plugin_host.needs_other(row.get('packages') or [])]
    return sorted(good, key=lambda row: plugin_registry.semver(row['version']), reverse=True)


def versions(plugin_id):
    """{version, versions: [{version, at?, notes?, only_here?}]}: what the person can go to on the plugin's page (update's `version`), the newest
    first, with the one here among them; only_here: the list would not give that one again.
    None are listed of one made here, put in from elsewhere, or stopped."""
    from . import plugin_dev, plugin_install, plugin_registry
    folder, current = _installed(plugin_id)
    source = (plugin_host.read_state().get(plugin_id) or {}).get('source')
    if plugin_dev.made_here(folder) or not isinstance(source, dict) or source.get('kind') != 'registry' or plugin_install.stop_reason(plugin_id):
        return dict(version=current['version'] if current else None, versions=[])
    try:
        entry = plugin_install.index([plugin_id]).get(plugin_id)
        good = _choices(entry) if entry else []
    except (plugin_install.Refused, ValueError):
        raise Failed('download_failed') from None
    have = current['version'] if current else None
    said = [dict(version=row['version'], at=row['published_at'], **(dict(notes=row['notes']) if row.get('notes') else {})) for row in good]
    if have and all(row['version'] != have for row in said):
        mine = plugin_registry.semver(have)
        at = next((n for n, row in enumerate(said) if mine is not None and plugin_registry.semver(row['version']) < mine), len(said))
        said.insert(at, dict(version=have, only_here=True))
    return dict(version=have, versions=said)


def _row_asks(row):
    """As plugin_host._asks, of a version's row in the list."""
    return {str(one) for one in row.get('permissions') or []} | {'network:' + str(one) for one in row.get('domains') or []}


def _asks_more(entry, folder, have, row, fresh):
    """What the version in `fresh` may do, by its own word or the list's, that the installed one did not say it may."""
    before = (plugin_host._asks(folder) or set()).union(*(_row_asks(old) for old in entry.get('versions') or []
                                                           if isinstance(old, dict) and old.get('version') == have))
    return sorted(((plugin_host._asks(fresh) or set()) | _row_asks(row)) - before)


def restore_previous(plugin_id, *, busy=lambda: False):
    return _twice(_restore_previous, plugin_id, busy)


def _update(plugin_id, *, busy=lambda: False, allowed=frozenset(), wanted=None):
    """{ok, version, restart, repairing}, {ok, latest, version} when this is the newest, or asks_more, or needs (plugin_needs) (update)."""
    from . import plugin_dev, plugin_install, plugin_needs_here, plugin_registry
    with _lock(plugin_id):
        folder, current = _installed(plugin_id)
        if plugin_dev.made_here(folder):
            raise Failed('made_here')       # the person's own work, which may be ahead of the list: uninstalled first, then installed
        try:
            entries = plugin_install.index([plugin_id])
            source = _source_of(plugin_id)
            if source.get('kind') == 'github' and wanted is None and plugin_id not in entries:
                from . import plugin_github
                answer = plugin_github.update(plugin_id, folder, current, source, allowed=allowed, busy=busy)
                if answer['ok']:
                    _forget_found(plugin_id)
                return answer
            entry, row = plugin_install._chosen(entries, plugin_id)
            newest = row['version']
            if wanted is not None:
                row = next((one for one in _choices(entry) if one['version'] == wanted), None)
                if row is None:
                    raise plugin_install.Refused('no_version')
        except plugin_install.Refused as refused:
            raise Failed(refused.reason if refused.reason in LASTING else 'verify_failed' if refused.reason == 'mismatch' else 'download_failed', **refused.more) from None
        have = current['version'] if current else None
        if have == wanted if wanted is not None else have and plugin_registry.semver(have) is not None and plugin_registry.semver(row['version']) is not None \
                and plugin_registry.semver(row['version']) <= plugin_registry.semver(have):
            return dict(ok=True, latest=True, version=have)
        name = _folder(plugin_id)
        work = plugin_host.root() / STAGING / ('%s.%d-%d.update' % (name, os.getpid(), time.time_ns()))
        try:
            data = plugin_install._checked_archive(plugin_id, row)
            shutil.rmtree(work, ignore_errors=True)
            plugin_install._unpack(data, work / name)
            manifest = plugin_host.read_manifest(work / name, ours=True)       # the signed list's, as when it was put in
            plugin_install._same(manifest, plugin_id, row)
            plugin_install._fits(work / name)
            more = _asks_more(entry, folder, have, row, work / name)
            if not allowed.issuperset(more):
                return dict(ok=False, error='asks_more', version=row['version'], asks=more)
            lost = plugin_needs_here.missing(manifest.get('needs') or {})
            if lost:        # the page installs those first, in a confirmation of their own
                return dict(ok=False, error='needs', version=row['version'], needs=lost)
            was_running = _runs(plugin_id)
            with plugin_host.held():
                _, here = _installed(plugin_id)
                if (here['version'] if here else None) != have:
                    raise Failed('busy')        # another program updated it meanwhile: looked at afresh (_twice)
                older = _models_of(_manifest(previous_folder(plugin_id)))
                with _now_from(plugin_id, dict(kind='registry')):
                    _swap_in(plugin_id, folder, work / name)
            _let_go(plugin_id, older)       # of the version before the one kept now
        except plugin_install.Refused as refused:
            raise Failed('verify_failed' if refused.reason in ('mismatch', 'bad_archive', 'bad_files')
                         else refused.reason if refused.reason in ('no_space', 'other_version') else 'download_failed', **refused.more) from None
        except (ValueError, OSError) as error:
            raise Failed('no_space' if plugin_install._disk(error) == 'no_space' else 'verify_failed') from None
        finally:
            shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(plugin_install._staged(plugin_id, row['version']), ignore_errors=True)
        now = time.time()
        os.utime(plugin_host.folder_of(plugin_id), (now, now))
        _remember_latest({plugin_id: newest})
        _keep_left(plugin_id, None)
        return dict(ok=True, version=manifest['version'], previous_version=previous_version(plugin_id), **_after(plugin_id, manifest, was_running, busy))


def _restore_previous(plugin_id, *, busy=lambda: False):
    """{ok, version, restart, repairing}: the kept version is the plugin again; the one it replaces is kept in turn."""
    with _lock(plugin_id):
        with plugin_host.held():        # renames only: read and swapped in one step, for any other program on this computer
            folder, current = _installed(plugin_id)
            keep = previous_folder(plugin_id)
            if not keep.is_dir():
                raise Failed('no_previous')
            try:
                manifest = plugin_host.read_manifest(keep)
            except (ValueError, OSError):
                raise Failed('no_previous') from None
            if manifest['id'] != plugin_id:
                raise Failed('no_previous')
            was_running, source = _runs(plugin_id), _source_of(plugin_id)
            fresh = plugin_host.root() / STAGING / (_folder(plugin_id) + '.restore-%d' % time.time_ns())
            fresh.parent.mkdir(parents=True, exist_ok=True)
            try:
                with _now_from(plugin_id):
                    _mark(folder, fresh, restore=True)
                    until = plugin_host._rename_until()
                    plugin_host._rename(keep, fresh, until)
                    _swap_in(plugin_id, folder, fresh, restore=True, until=until)
            except OSError:
                raise Failed('busy') from None
            finally:
                if fresh.exists() and not keep.exists():
                    try:
                        plugin_host._rename(fresh, keep)   # nothing was swapped: the kept version is where it was
                    except OSError:
                        pass
        now = time.time()
        os.utime(plugin_host.folder_of(plugin_id), (now, now))
        from . import plugin_registry
        was, now_is = (plugin_registry.semver(m['version']) if m else None for m in (current, manifest))
        older = was is not None and now_is is not None and now_is < was
        if source.get('kind') == 'github' and current:      # its repository's, which may have said no new number
            _keep_left(plugin_id, _said(manifest['version'], dict(version=current['version'], commit=source.get('commit')), _source_of(plugin_id)))
        else:
            _keep_left(plugin_id, current['version'] if older else None)
        return dict(ok=True, version=manifest['version'], previous_version=previous_version(plugin_id),
                    **_after(plugin_id, manifest, was_running, busy))


# ---------------------------------------------------------------- the newer version the list shows

def _latest_path():
    return plugin_host.root() / LATEST


def _found_out():
    """What was last found out: {at, failed_at?, versions, left?, gone?}; {} when nothing was."""
    try:
        value = json.loads(_latest_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _find_out(change):
    """`change` (a function) made to what was found out, kept in one step; a disk that refuses changes nothing."""
    try:
        with plugin_host.held():
            value = _found_out()
            change(value)
            plugin_host.keep(LATEST, value)
    except OSError:
        pass


def _forget_found(plugin_id):
    """What the repository of a plugin had as last asked no longer holds of the version here."""
    _find_out(lambda value: (value.get('addresses') or {}).pop(plugin_id, None))


def latest():
    """{id: newest version this FreeVideo can use} as last found out (not asked of the network here)."""
    value = _found_out().get('versions')
    return value if isinstance(value, dict) else {}


def left():
    """{id: the version the person went back from}: the list says so of it (update_left), so that the page does not ask for it again."""
    value = _found_out().get('left')
    return value if isinstance(value, dict) else {}


def _keep_left(plugin_id, version):
    """The person went back from `version` of the plugin; None: no longer so."""
    if version or plugin_id in left():
        _find_out(lambda value: value.update(left=dict({i: v for i, v in left().items() if i != plugin_id}, **({plugin_id: version} if version else {}))))


GONE = 200      # the latest uninstalled ones kept


def gone():
    """{id: {name, url?}}: the plugins uninstalled here, for the cards a canvas still has of them; `url`: the GitHub address one came from."""
    value = _found_out().get('gone')
    return {i: row for i, row in value.items() if isinstance(row, dict)} if isinstance(value, dict) else {}


def _keep_gone(plugin_id, manifest):
    url = _source_of(plugin_id).get('url')
    row = dict(name=str(manifest.get('name') or plugin_id)[:80], **(dict(url=url) if isinstance(url, str) else {}))
    _find_out(lambda value: value.update(gone=dict([(i, r) for i, r in gone().items() if i != plugin_id][1 - GONE:], **{plugin_id: row})))


def _note_failed_ask():
    _find_out(lambda value: value.update(failed_at=int(time.time())))


def _remember_latest(found, *, at=None, absent=()):
    """absent: asked for and not in the list (any more): their own repository says what is newer again."""
    def change(value):
        value.pop('failed_at', None)
        value.update(at=at if at is not None else int(time.time()), versions=dict({i: v for i, v in latest().items() if i not in absent}, **found))
    _find_out(change)


def _source_of(plugin_id):
    """What is on record of where the version here came from; {} for nothing."""
    entry = plugin_host.read_state().get(plugin_id)
    source = entry.get('source') if isinstance(entry, dict) else None
    return source if isinstance(source, dict) else {}


def _said(installed, found, source):
    """How the page names what an author's repository has now ({commit, version}: plugin_github.newest) beside the version here: its
    number, or that with the commit where the author sent something without a new number. None where it is not newer: an older number, or
    a repository with more in it than the plugin whose plugin.json says the same."""
    from . import plugin_registry
    version, commit = found.get('version'), found.get('commit')
    if not isinstance(commit, str) or commit == source.get('commit'):
        return None
    here, there = (plugin_registry.semver(one) if isinstance(one, str) else None for one in (installed, version))
    if here is not None and there is not None and here != there:
        return version if there > here else None
    if version is not None and version != installed:
        return version
    return None if source.get('folder') else '%s (%s)' % (installed, commit[:7])


def update_version(plugin_id, installed):
    """A newer version than `installed` in the registry, or in the repository it was installed from, as last found out; else None."""
    from . import plugin_registry, plugin_stop
    found = (_found_out().get('addresses') or {}).get(plugin_id)
    if isinstance(found, dict) and plugin_id not in latest():       # listed since: the list says what is newer, and gives it (_update)
        source = _source_of(plugin_id)
        if source.get('kind') == 'github' and plugin_stop.github_open():
            return _said(installed, found, source)
    newest = latest().get(plugin_id)
    try:
        if newest and installed and plugin_registry.semver(newest) > plugin_registry.semver(installed):
            return newest
    except TypeError:
        pass
    return None


_asking = threading.Lock()      # one look at a time
_asked = {}     # {(the plugins folder, id): when its own repository was last asked, monotonic}


def _look_at_addresses(ids, listed, until, *, by_hand=False, most=None, together=6):
    """({id: {commit, version}}, [id that gave no answer]) of those that came from an address and are not in the plugin list, each asked of
    its own repository, those not asked for longest first. What was known of one without an answer stays."""
    from concurrent.futures import ThreadPoolExecutor, wait
    from . import plugin_dev, plugin_github, plugin_install, plugin_stop
    home, asked = str(plugin_host.root()), {}
    for plugin_id in ids if plugin_stop.github_open() else ():
        source, folder = _source_of(plugin_id), plugin_host.folder_of(plugin_id)
        if source.get('kind') == 'github' and plugin_id not in listed and folder is not None and not plugin_dev.made_here(folder):
            asked[plugin_id] = source
    if not asked:
        return {}, []
    due = sorted(asked, key=lambda one: _asked.get((home, one), float('-inf')))[:most]
    found = {}

    def look(plugin_id):
        if by_hand or not plugin_install.paused_by('https://github.com/'):
            _asked[home, plugin_id] = time.monotonic()
            found[plugin_id] = plugin_github.newest(asked[plugin_id])
    pool = ThreadPoolExecutor(together, thread_name_prefix='plugin-addresses')
    try:
        wait([pool.submit(look, one) for one in due], timeout=max(0, until - time.monotonic()))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    found = dict(found)
    return found, [one for one in due if one not in found]


def _ask(ids, *, whole, by_hand=False, most=None, together=6, seconds=ASK_SECONDS):
    """Asks now what is newer for `ids` (`whole`: these are all that are installed): the list, then the repositories of those not in it.
    [id that gave no answer]; nothing is raised, and what was known of those stays. The caller has _asking."""
    from . import plugin_install
    home, entries, failed, until = plugin_host.root(), {}, [], time.monotonic() + seconds   # written only into the plugins folder it was asked for
    try:
        entries = plugin_install._within(seconds, lambda _until: plugin_install.index(list(ids), by_itself=not by_hand))
        found = {}
        for plugin_id in ids:
            try:
                _, row = plugin_install._chosen(entries, plugin_id)
                found[plugin_id] = row['version']
            except plugin_install.Refused:
                continue
        if plugin_host.root() == home:
            _remember_latest(found, absent=[i for i in ids if i not in entries], at=None if whole else _found_out().get('at') or 0)
    except Exception:   # noqa: BLE001 - no index, no network: no update shown, asked again later
        failed += [one for one in ids if _source_of(one).get('kind') != 'github']
        if plugin_host.root() == home and whole:
            _note_failed_ask()
    try:
        there, silent = _look_at_addresses(ids, entries, until, by_hand=by_hand, most=most, together=together)
        failed += silent
        if there and plugin_host.root() == home:
            _find_out(lambda value: value.update(addresses={**{i: v for i, v in (value.get('addresses') or {}).items() if i in ids or not whole}, **there}))
    except Exception:   # noqa: BLE001 - as above
        pass
    return failed


def look_now(ids, only=None, *, by_hand=False):
    """{changed, failed?}: what is newer now of the installed `ids`, or of those named in `only`, asked at once, unless that was done a
    moment ago and the person did not press a key for it. changed: something else is known than before; failed: one gave no answer."""
    wanted = [one for one in ids if only is None or one in only]

    def known():
        value = _found_out()
        return value.get('versions'), value.get('addresses')

    def just_asked():
        if by_hand:
            return False
        if only is None:
            value = _found_out()
            return time.time() - max(value.get('at') or 0, value.get('failed_at') or 0) < LOOK_EVERY
        return all(time.monotonic() - _looked.get((home, one), float('-inf')) < ONE_EVERY for one in wanted)
    home, before, until = str(plugin_host.root()), known(), time.monotonic() + ASK_SECONDS
    if not wanted or just_asked():
        return dict(changed=False)
    if not _asking.acquire(timeout=ASK_SECONDS * .75):
        return dict(changed=False, failed=True)
    try:
        failed = [] if just_asked() else _ask(wanted, whole=only is None, by_hand=by_hand, seconds=until - time.monotonic())      # perhaps the look that was waited for
        _looked.update({(home, one): time.monotonic() for one in wanted})
    finally:
        _asking.release()
    return dict(changed=known() != before, **(dict(failed=True) if failed else {}))


_looked = {}    # {(the plugins folder, id): when it was last asked for, monotonic}


def refresh_latest(ids, *, force=False):
    """On a thread of its own, at most every LATEST_EVERY seconds, RETRY_AFTER after a failure: what is newer of everything installed.
    While FreeVideo runs, plugin_stop asks for it again and again. Any failure is silent (the list then shows no update)."""
    value = _found_out()
    try:
        age, failed_ago = time.time() - value.get('at', 0), time.time() - value.get('failed_at', 0)
    except TypeError:
        age = failed_ago = LATEST_EVERY + 1
    if (not force and (age < LATEST_EVERY or failed_ago < RETRY_AFTER)) or not ids or not _asking.acquire(blocking=False):
        return None

    def work():
        try:
            _ask(ids, whole=True, most=DIRECT_AT_MOST, together=2, seconds=ASK_SECONDS * .7)
        finally:
            _asking.release()
    thread = threading.Thread(target=work, name='plugin-latest', daemon=True)
    thread.start()
    return thread
