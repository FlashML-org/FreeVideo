"""The model files a plugin declares in plugin.json (interface 2), known before anything runs and kept once.

    "models": [{"name": "birefnet", "licence": {"name": "MIT", "restricted": false, "url": "https://..."},
                "nodes": ["cut"], "when": "asked",
                "files": [{"file": "model.safetensors", "url": "https://...", "mirror": "https://modelscope.cn/...",
                           "sha256": "...", "bytes": 444473596}]}]

- `nodes`: the nodes that need it (all when left out). Those are fetched before the node takes the graphics card, so a
  video can be made meanwhile. `"when": "asked"` leaves it to the code: fetched when api.model(name) is called.
- api.model(name) -> the folder with the model's files under the names declared.

Each file is kept once, by its SHA-256, in <models>/plugin-files/<sha256>/file; a model's folder,
<models>/plugin-models/<plugin>/<model>/, holds hard links to those (copies on a disk that has none). A file is used only
while its size and modification time are those it was checked with; otherwise it is read through again, and one that is
wrong is fetched again. What a file holds is looked at too, not only its name (content_problem). release() deletes what no
installed plugin, nor a version kept to go back to, declares any more.
"""
import json
import logging
import os
import shutil
import threading
from pathlib import Path

from . import plugin_download as fetching
from .plugin_model_rules import (BYTES, CODE, DATA, DEPTH, FILES, MIRROR, MODELS, NAME, REACHED, RESERVED, SHA256, _file_problem, _host,  # noqa: F401 - what is declared
                                 address, content_problem, declared, licence, notes, problem, unreviewed)

SPARE = 512 * 2 ** 20       # left free on the disk after a download
PENDING = '.model_files_to_delete.json'      # in the plugins folder
_lock = threading.RLock()     # the folders below, within this process; a download itself holds network.download_lease


class NoSpace(RuntimeError):
    def __init__(self, needed, free):
        super().__init__('the disk has no room for the model: %d bytes needed, %d free' % (needed, free))
        self.needed, self.free = needed, free


class Stopped(Exception):
    """The person stopped it; what was fetched so far is kept and gone on with next time."""


class Refused(ValueError):
    """The file is the one declared, and not one a plugin may use."""


class NotHere(Exception):
    """The model does not run on this computer: nothing is fetched, and trying again changes nothing."""


def for_node(models, node, *, asked=False):
    """The models a node needs before it runs, or (asked) those its code may fetch while it runs."""
    return [model for model in models if (model.get('when') == 'asked') == asked and node in (model.get('nodes') or [node])]


# A node of an official plugin that runs a model FreeVideo itself has a place for: what fetches it, called as fetch(progress, stopped)
# with the progress and the errors of `ensure`; its module's about() says how large it is.
OWN = {('freevideo/dubbing-cosyvoice3', 'read_aloud'): 'freevideo_engine.dubbing.speech:ensure',
       ('freevideo/remove-background', 'cutout'): 'freevideo_engine.cutout_model:ensure'}


def own(plugin_id, node):
    """What fetches the model FreeVideo keeps for this node, or None."""
    import importlib
    module, _, name = OWN.get((plugin_id, node), '').partition(':')
    return getattr(importlib.import_module(module), name) if module else None


def own_about(plugin_id, node):
    """`about` for such a node ({unsupported: True} where its model does not run on this computer); None for any other, and where it
    cannot be told."""
    import importlib
    module = OWN.get((plugin_id, node), '').partition(':')[0]
    try:
        return importlib.import_module(module).about() if module else None
    except Exception:   # noqa: BLE001 - a list of nodes is not lost over one model's size
        logging.getLogger(__name__).warning('The size of the model of %s could not be read', plugin_id, exc_info=True)
        return None


def would_fetch(told):
    """The bytes a run of a node downloads before it starts, from what `about` said of it. What its code may ask for while it
    runs is not among them: a run that may not download ends there (plugin_download.NO_FETCH)."""
    return (told or {}).get('missing_bytes') or 0


# ---------------------------------------------------------------- where they are

def _root(root):
    if root is not None:
        return Path(root)
    from . import paths
    return paths.model_root()


def _kept(row, root):
    return root / 'plugin-files' / row['sha256'] / 'file'


def folder_of(plugin_id, name, root=None):
    return _root(root) / 'plugin-models' / plugin_id.replace('/', '__') / name


def _unique(models):
    return list({row['sha256']: row for model in models for row in model['files']}.values())


def _there(row, root):
    """Whether the file is here, by its size alone (what the page is told; before use it is checked)."""
    try:
        return _kept(row, root).stat().st_size == row['bytes']
    except OSError:
        return False


def need(models, root=None):
    """(bytes of these models, bytes of them still to fetch), a file two of them share counted once."""
    root, rows = _root(root), _unique(models)
    return sum(row['bytes'] for row in rows), sum(row['bytes'] for row in rows if not _there(row, root))


def about(models, node, root=None, *, listed=False):
    """What the page says of a node before it runs; None for a node without models. bytes and missing_bytes: what is fetched
    before it starts; at_most: what a run can fetch in all; unreviewed: the files that can run code of a plugin that did
    not come from the plugin list (`listed`: those of one that did were reviewed)."""
    before, asked = for_node(models, node), for_node(models, node, asked=True)
    if not before and not asked:
        return None
    total, missing = need(before, root)
    at_most = need(before + asked, root)[1]
    licences = {(model['licence']['name'].strip(), model['licence']['restricted']): None for model in before + asked}
    return dict(bytes=total, missing_bytes=missing, at_most=at_most,
                unreviewed=[] if listed else [row['file'] for row in notes(before + asked)['review']],
                licences=[dict(name=name, restricted=restricted) for name, restricted in licences])


# ---------------------------------------------------------------- fetching

def _partial(target):
    """Bytes of an earlier download that stopped part way."""
    try:
        return max((path.stat().st_size for path in target.parent.iterdir() if path.name == target.name + '.partial'), default=0)
    except OSError:
        return 0


def _fetch(row, root, progress, stopped):
    from . import network, paths
    from .adaln_assets import _download_plan
    target = _kept(row, root)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if fetching._verified(target, row['bytes'], row['sha256']):
            return      # someone else needing it finished it since ensure() looked
        network.retain_partial(target, 'set-aside')

    def check():
        if stopped():
            raise Stopped()
    plan = _download_plan(paths.data_root())
    plan.update(quiet=True, resource_check=check)
    network.download(fetching.candidates([row['url']], row.get('mirror'), plan), target, row['sha256'], progress, network=plan,
                     size=row['bytes'], category='image-models', keep_partial=True, stall_seconds=30, slow_seconds=15,
                     low_speed_limit=64 * 1024)
    if not fetching._verified(target, row['bytes'], row['sha256'], record=False):
        raise RuntimeError('the model could not be downloaded')
    fetching._remember(target, row['bytes'], row['sha256'])


def _joined(source, target):
    """Whether `target` is `source` under another name, or a copy made of it after it was last written."""
    try:
        there, kept = target.stat(), source.stat()
    except OSError:
        return False
    return os.path.samestat(there, kept) or (there.st_size == kept.st_size and there.st_mtime_ns == kept.st_mtime_ns)


def _join(source, target):
    if _joined(source, target):
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    side = target.with_name('.%s.%d-%d' % (target.name[:80], os.getpid(), threading.get_ident()))
    try:
        try:
            os.link(source, side)
        except OSError:
            shutil.copy2(source, side)      # exFAT and some network disks have no hard links
        os.replace(side, target)
    finally:
        side.unlink(missing_ok=True)


def _links(root):
    """Whether this disk has hard links (exFAT and some network disks have none: a model then takes its size twice)."""
    root.mkdir(parents=True, exist_ok=True)
    one = root / ('.link-%d-%d' % (os.getpid(), threading.get_ident()))
    two = one.with_name(one.name + '-2')
    try:
        one.write_bytes(b'')
        os.link(one, two)
        return True
    except OSError:
        return False
    finally:
        for path in (two, one):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def ensure(plugin_id, models, *, root=None, progress=None, stopped=lambda: False, fetch=True):
    """Every file of `models` checked and in its model's folder, fetching what is not here. progress(done, total, bytes per
    second) runs over the files being fetched. NoSpace before anything is fetched; Stopped; RuntimeError for a download that failed.
    `fetch` False: plugin_download.NotAllowed instead of any download."""
    root = _root(root)
    missing = [row for row in _unique(models) if not fetching._verified(_kept(row, root), row['bytes'], row['sha256'])]
    if missing:
        from . import disk_space
        total = sum(row['bytes'] for row in missing)
        if not fetch or os.environ.get(fetching.NO_FETCH):
            raise fetching.NotAllowed(total)
        needed = total + SPARE - sum(min(row['bytes'], _partial(_kept(row, root))) for row in missing)
        if not _links(root):
            needed += sum(row['bytes'] for model in models for row in model['files'] if not (folder_of(plugin_id, model['name'], root) / row['file']).is_file())
        free = disk_space.free_bytes(root)
        if free < needed:
            raise NoSpace(needed, free)
        done = 0
        for row in missing:
            if stopped():
                raise Stopped()
            before = done
            try:
                _fetch(row, root, lambda now, _, speed, **more: progress and progress(before + now, total, speed), stopped)
            except Stopped:
                raise
            except Exception as error:   # noqa: BLE001 - one answer for the person; the cause stays attached
                if disk_space.ran_out(error):
                    raise NoSpace(needed, disk_space.free_bytes(root)) from error
                raise RuntimeError('the model could not be downloaded') from error
            done += row['bytes']
    with _lock:
        for model in models:
            folder = folder_of(plugin_id, model['name'], root)
            for row in model['files']:
                wrong = content_problem(row['file'], _kept(row, root))
                if wrong:
                    raise Refused('%s: %s' % (row['file'], wrong))
                _join(_kept(row, root), folder / row['file'])


# ---------------------------------------------------------------- letting go

def installed():
    """[(plugin id, its models)] of every plugin here and every version kept to go back to; None when one cannot be read
    (what it needs is then not known, so nothing is deleted)."""
    from . import plugin_host as host, plugin_row_actions
    found = []
    for base in (host.official_root(), host.root(), host.root() / plugin_row_actions.PREVIOUS):
        if not base.is_dir():
            continue
        for folder in base.iterdir():
            if folder.name.startswith(('.', '_')) or '.mine-' in folder.name or not folder.is_dir() \
                    or not any((folder / name).is_file() for name in ('plugin.json', 'pyproject.toml')):
                continue
            try:
                found.append((host.id_of_folder(folder.name), declared(host._manifest_value(folder))))
            except (OSError, ValueError):
                return None
    return found


def release(plugin_id, models, *, root=None, dry=False):
    """Bytes freed (dry: that would be) by deleting those of `models`, which `plugin_id` declared, that nothing installed
    declares now. Called after the plugin's folder is gone or replaced; dry leaves this plugin itself out of the count."""
    root = _root(root)
    if not models:
        return 0
    with _lock:
        here = installed()
        if here is None:
            return 0
        if dry:
            here = [(other, rows) for other, rows in here if other != plugin_id]
        needed = {row['sha256'] for _, rows in here for row in _unique(rows)}
        names = {model['name'] for other, rows in here if other == plugin_id for model in rows}
        folders, held = [], set()      # still in use (Windows): the model folders, and the files that keep their size by them
        if not dry:
            for model in models:
                if model['name'] and model['name'] not in names and model['name'] not in folders:
                    folder = folder_of(plugin_id, model['name'], root)
                    shutil.rmtree(folder, ignore_errors=True)
                    if folder.is_dir() and not folder.is_symlink():
                        folders.append(model['name'])
                        held.update(row['sha256'] for row in model['files'] if os.path.lexists(folder / row['file']))
            try:
                folder_of(plugin_id, 'x', root).parent.rmdir()      # only when it is empty
            except OSError:
                pass
        freed, left = 0, []
        for row in _unique(models):
            kept = _kept(row, root)
            if row['sha256'] in needed or not kept.parent.is_dir() or kept.parent.is_symlink():
                continue
            size = sum(path.stat().st_size for path in kept.parent.iterdir() if path.is_file())
            if not dry:
                shutil.rmtree(kept.parent, ignore_errors=True)
                if kept.exists():       # in use (Windows)
                    left.append(row)
                if kept.exists() or row['sha256'] in held:
                    size = 0
            freed += size
    if left or folders:        # not under _lock: it waits for the plugins folder (host.held), whose holder may be waiting for _lock
        put_off(plugin_id, left, folders)
    return freed


def put_off(plugin_id, files, folders):
    """Files and model folders still in use are deleted at the next start (release_pending), unless a plugin declares them by then."""
    from . import plugin_host as host
    path = host.root() / PENDING
    try:
        with host.held():
            try:
                rows = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                rows = []
            rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
            rows.append(dict(id=plugin_id, sha256=[row['sha256'] for row in files], names=folders))
            host.keep(PENDING, rows[-100:])
    except OSError:
        pass


def release_pending(root=None):
    from . import plugin_host as host
    path = host.root() / PENDING
    try:
        rows = json.loads(path.read_text(encoding='utf-8'))
        path.unlink()
    except (OSError, ValueError):
        return
    for row in rows if isinstance(rows, list) else ():
        wanted, names = (row.get(key) if isinstance(row, dict) and isinstance(row.get(key), list) else [] for key in ('sha256', 'names'))
        files = [dict(sha256=s) for s in wanted if isinstance(s, str) and SHA256.fullmatch(s)]
        names = [name for name in names if isinstance(name, str) and NAME.fullmatch(name)]
        the_id = host.plugin_id(row.get('id')) if isinstance(row, dict) else None
        if (files or names) and the_id:
            release(the_id, [dict(name='', files=files), *(dict(name=name, files=[]) for name in names)], root=root)
