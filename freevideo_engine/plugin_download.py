"""api.download: a plugin's model file, fetched the way FreeVideo fetches its own.

    path = api.download(urls, sha256, size, mirror=None, name=None)

`urls` are https addresses of the one file (Hugging Face first, say), `mirror` an optional ModelScope address of the same
file; they are tried in the order of the person's download settings, with resume, slow-source switching and the SHA-256
check of the core. The file goes in paths.model_root()/<plugin folder>/<name>: the plugin's own folder, `<name>` the last
part of the first address unless given. A file already there with the right size and SHA-256 is returned as it is.
While it runs, progress is written to the file named by FREEVIDEO_PLUGIN_PROGRESS (the queue shows it in the model
download's style): {"stage": "plugin_download", "done", "total", "unit": "bytes", "bytes_per_second"}.
"""
import hashlib
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlparse

from .plugin_model_rules import FILE, check_url as _check_url

HEX = re.compile(r'[0-9a-f]{64}')
AGAIN_SECONDS = 2       # before a download that failed is tried once more


def folder_for(plugin_id):
    """The model folder of a plugin: its name for a FreeVideo plugin, owner__name for any other."""
    owner, _, name = plugin_id.partition('/')
    return name if owner == 'freevideo' else plugin_id.replace('/', '__')


def _digest(path):
    value = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            value.update(block)
    return value.hexdigest()


def _record(target):
    return target.with_name(target.name + '.verified')


def _remember(target, size, sha256):
    try:
        _record(target).write_text(json.dumps(dict(size=size, sha256=sha256, mtime_ns=target.stat().st_mtime_ns)), encoding='utf-8')
    except OSError:
        pass


def _verified(target, size, sha256, record=True):
    """Whether `target` is the file: its size and SHA-256 match. A file that was checked once and has not changed since
    (same size and modification time, noted next to it) is not read through again at every run."""
    if not target.is_file() or target.stat().st_size != size:
        return False
    if record:
        try:
            note = json.loads(_record(target).read_text(encoding='utf-8'))
            if note == dict(size=size, sha256=sha256, mtime_ns=target.stat().st_mtime_ns):
                return True
        except (OSError, ValueError):
            pass
    if _digest(target) != sha256:
        return False
    _remember(target, size, sha256)
    return True


FETCHED = '.downloaded'      # beside a file that came over the network here (_fetched): only such a one is let go


STARTED = '.started'         # beside a file while it comes: what is there of it (<name>.partial and what goes with it) came here too


def _start(target):
    """Noted before a download, unless a part of the file is there already that no download of ours left."""
    if _parts(target):
        return
    try:
        target.with_name(target.name + STARTED).write_text(target.name, encoding='utf-8')
    except OSError:
        pass


def _parts(target):
    """What a download that has not ended has beside `target` (network.download): <name>.partial, and that with a dot and more."""
    part = target.name + '.partial'
    return [path for path in target.parent.iterdir() if (path.name == part or path.name.startswith(part + '.')) and path.is_file() and not path.is_symlink()]


def _fetched(target):
    try:
        now = target.stat()
        target.with_name(target.name + FETCHED).write_text(json.dumps(dict(size=now.st_size, mtime_ns=now.st_mtime_ns)), encoding='utf-8')
    except OSError:
        pass


def let_go(plugin_id, *, root=None, dry=False):
    """(bytes freed, whether one is left that is in use) by deleting what this plugin's code downloaded (api.download); dry:
    bytes that would be. Only a file that came over the network here and is unchanged since: one the person put there
    themselves, or changed, is theirs, also when the plugin found it right and used it. What a download that stopped part way
    left goes too."""
    from . import paths
    folder = Path(root if root is not None else paths.model_root()) / folder_for(plugin_id)
    if folder.is_symlink() or not folder.is_dir():
        return 0, False
    freed, left = 0, False
    for note in list(folder.glob('*' + FETCHED)):
        target = note.with_name(note.name[:-len(FETCHED)])
        try:
            kept, now = json.loads(note.read_text(encoding='utf-8')), target.lstat()
        except (OSError, ValueError):
            continue
        if target.is_symlink() or kept != dict(size=now.st_size, mtime_ns=now.st_mtime_ns):
            continue
        if not dry:
            try:
                target.unlink()
            except OSError:
                left = True
                continue
            for beside in (note, _record(target)):
                try:
                    beside.unlink(missing_ok=True)
                except OSError:
                    pass
        freed += now.st_size
    for note in list(folder.glob('*' + STARTED)):      # stopped or failed part way
        target = note.with_name(note.name[:-len(STARTED)])
        try:
            if note.read_text(encoding='utf-8') != target.name:
                continue
        except (OSError, ValueError):
            continue
        try:
            for path in _parts(target):
                size = path.stat().st_size
                if not dry:
                    path.unlink()
                freed += size
            if not dry:
                note.unlink()      # last: while a part is in use, it still says whose that is
        except OSError:
            left = True
    if not dry:
        try:
            folder.rmdir()      # only when it is empty
        except OSError:
            pass
    return freed, left


def _progress(current, total, speed, **_):
    target = os.environ.get('FREEVIDEO_PLUGIN_PROGRESS')
    if target:
        say(target, current, total, speed)


def say(target, current, total, speed):
    try:
        Path(target).write_text(json.dumps(dict(stage='plugin_download', done=current, total=total, unit='bytes',
                                                bytes_per_second=speed)), encoding='utf-8')
    except OSError:
        pass


class NotFetched(RuntimeError):
    """The model file could not be had: no connection, or no source gave it whole. Not the plugin's fault."""


NO_FETCH = 'FREEVIDEO_PLUGIN_NO_FETCH'      # set for the process of a node an assistant runs


class NotAllowed(NotFetched):
    """A run an assistant started came to a file that is not here (`needed`: its bytes). The person starts a download."""

    def __init__(self, needed):
        super().__init__('the model is not on this computer, and an assistant may not download it')
        self.needed = needed


def candidates(urls, mirror, plan):
    """[(source, url)]: the addresses given, Hugging Face's mirror for each Hugging Face one, the ModelScope copy last."""
    from .network import source_url
    rows = []
    for url in urls:
        rows.append(('official', url))
        official = source_url('models', 'official')
        if url.startswith(official):
            try:
                rows.append(('hf-mirror', source_url('models', 'hf-mirror') + url[len(official):]))
            except (KeyError, ValueError):
                pass
    if mirror:
        rows.append(('modelscope', mirror))
    if plan.get('mode') == 'official':
        rows = [row for row in rows if row[0] == 'official']
    return rows


def download(plugin_id, urls, sha256, size, mirror=None, name=None, root=None, *, progress=None, stopped=None):
    """The Path of the checked file, fetched if it is not here. progress(done, total, bytes per second) and stopped() are for a
    download before the node starts (plugin_models.OWN; plugin_models.Stopped); a node's own reports to the file its process was given."""
    if isinstance(urls, str):
        urls = [urls]
    if not isinstance(urls, (list, tuple)) or not urls or len(urls) > 4:
        raise ValueError('download needs one to four addresses')
    urls = [_check_url(url) for url in urls]
    mirror = _check_url(mirror) if mirror else None
    if not isinstance(sha256, str) or not HEX.fullmatch(sha256):
        raise ValueError('download needs the file\'s SHA-256 (lower-case hex)')
    if type(size) is not int or not 0 < size < 200 * 2 ** 30:
        raise ValueError('download needs the file\'s size in bytes')
    name = name or urlparse(urls[0]).path.rsplit('/', 1)[-1]
    if not FILE.fullmatch(name or '') or name.startswith('.'):
        raise ValueError('the file name is not usable')
    from . import network, paths
    folder = Path(root) if root is not None else paths.model_root() / folder_for(plugin_id)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    if _verified(target, size, sha256):
        return target
    if os.environ.get(NO_FETCH):
        raise NotAllowed(size)
    if target.exists():
        network.retain_partial(target, 'set-aside')
    from .adaln_assets import _download_plan
    plan = _download_plan(paths.data_root())
    plan.update(quiet=True)

    def check():
        if stopped():
            from .plugin_models import Stopped
            raise Stopped()
    if stopped is not None:
        plan.update(resource_check=check)
    _start(target)
    from . import disk_space
    for last in (False, True):      # a connection that broke for a moment: once more by itself, going on from what is there
        try:
            network.download(candidates(urls, mirror, plan), target, sha256, progress or _progress, network=plan, size=size,
                             category='image-models', keep_partial=True, stall_seconds=30, slow_seconds=15,
                             low_speed_limit=64 * 1024)
            break
        except Exception as error:   # noqa: BLE001 - one sentence for the person; the cause stays attached
            if stopped is not None:
                check()
            if disk_space.ran_out(error):
                from .plugin_models import NoSpace
                raise NoSpace(size, disk_space.free_bytes(folder)) from error
            if last:
                raise NotFetched('the model could not be downloaded') from error
            time.sleep(AGAIN_SECONDS)
    if not _verified(target, size, sha256, record=False):
        raise NotFetched('the model could not be downloaded')
    _remember(target, size, sha256)
    _fetched(target)
    try:
        target.with_name(target.name + STARTED).unlink(missing_ok=True)
    except OSError:
        pass
    if os.environ.get('FREEVIDEO_PLUGIN_PROGRESS'):      # fetched: what the node does from here on is its work again
        try:
            Path(os.environ['FREEVIDEO_PLUGIN_PROGRESS']).write_text('{}', encoding='utf-8')
        except OSError:
            pass
    return target
