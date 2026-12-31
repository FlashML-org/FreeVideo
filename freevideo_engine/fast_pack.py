"""On-demand download of the Fast level's files into the model folder.

Nothing here ships in the installer: the files are fetched when the level is first chosen. The catalog (`fast_pack.json`)
is the one list of files: it pins each one's size and sha256, and adding a file means adding a row. The level reads the
int8 build of the four-step pixel-output adapter (Lakonik/pi-H3@4a864589, unmodified) and the shared timestep constants.
A row whose `revision` is null is not on our copies yet: it is never fetched, and the level stays unavailable until it is. A row may name its own `repo`, `revision` and `modelscope` copy, and a
`target` under the model folder when that differs from `file`. The licence and notes are fetched before the weights. The transfer is the image pack's: the measured source order, the user's
download source and proxy settings (our ModelScope copy or the same files on Hugging Face), resumable partials and
sha256 checks.
"""
import json
from pathlib import Path, PurePosixPath
import threading
import time

from . import disk_space, download_parts
from .keep_awake import awake_for
from .long_paths import io_path
from .swap_lora import PackError

RESERVE = 256 * 2**20
MISSING = 'FAST_MODE_FILES_MISSING: '
# The receipt beside the files: what each one was when its sha256 last matched (size, times, file id). A file whose identity
# is unchanged is not hashed again; one that changed is checked again before it counts.
LEDGER = 'download-verified.json'


def catalog():
    return json.loads(Path(__file__).with_name('fast_pack.json').read_text(encoding='utf-8'))


def rows(spec=None):
    """The catalog rows, in the order they are fetched (the licence and notes before the weights)."""
    return list((spec or catalog())['files'])


def model_folder():
    """The model folder the queue check and the engine process read (comfy_bridge.engine_model_root).

    ComfyUI started without the launcher has no FREEVIDEO_HOME, where paths would name the default installation folder
    instead of the one comfyui.json selects: the files would land where the engine never looks.
    """
    from .comfy_bridge import engine_model_root
    return engine_model_root()


def engine_folder():
    """The installation whose download settings, measured sources and lock the download uses."""
    from .comfy_bridge import installation_root
    return installation_root()


def remote(spec, row):
    """One catalog file on our ModelScope copy (its branch; the sha256 pins it) or the pinned Hugging Face revision."""
    from .network import source_url
    repo, revision = row.get('repo', spec['repo']), row.get('revision', spec['revision'])
    if revision is None:
        raise ValueError('Not on our copies yet: ' + row['file'])
    # A row from another repository has a ModelScope copy only if it names one.
    copy = row.get('modelscope') if 'repo' in row else row.get('modelscope', spec['modelscope'])
    path = '/%s/resolve/%s/%s' % (repo, revision, row['file'])
    sources = [dict(id='modelscope', url=copy + '/' + row['file'])] if copy else []
    sources.append(dict(id='official', url=source_url('models', 'official') + path))
    return dict(repo=repo, revision=revision, file=row['file'], family='image',
                sha256=row['sha256'], bytes=row['bytes'], sources=sources)


def _target(root, row):
    """Where a row's file lives under the model folder; a catalog row never leaves it."""
    name = PurePosixPath(row.get('target', row['file']))
    if name.is_absolute() or '..' in name.parts:
        raise ValueError('Invalid catalog path')
    return Path(root) / name


def _ours(spec, row):
    """Whether the file lies in this pack's own folder; a file elsewhere belongs to the rest of the installation."""
    return PurePosixPath(row.get('target', row['file'])).parts[0] == spec['folder']


def _in_place(root, row):
    path = _target(root, row)
    return path.is_file() and path.stat().st_size == row['bytes']


def published(spec=None):
    """Whether every file is on our copies: a page that sees False does not offer the level at all."""
    spec = spec or catalog()
    return all(row.get('revision', spec['revision']) is not None for row in rows(spec))


def _ledger_path(root, spec):
    return Path(root) / spec['folder'] / LEDGER


def _ledger(root, spec, *, retain=False):
    """The receipt; a damaged one reads as empty. Only an install renames a damaged one aside (``retain``): reading the
    state leaves the folder as it is."""
    from .monitoring import load_ledger
    return load_ledger(_ledger_path(root, spec), retain=retain)


def _identity(path, row):
    from .storage import fingerprint
    return dict(fingerprint(path), sha256=row['sha256'])


def _receipted(root, row, ledger):
    """There at its size, and the same file the receipt says passed its sha256."""
    path = _target(root, row)
    try:
        return _in_place(root, row) and ledger.get(row['file']) == _identity(path, row)
    except (OSError, ValueError):
        return False


# What a backup, a virus scanner, a hard link or a copy that keeps the times changes about a file without changing its
# bytes. A file that differs from its receipt only there still counts, and is hashed again once in the background.
LOOSE_KEYS = frozenset(('ctime_ns', 'change_time_ns', 'inode', 'device'))
_RECHECK = dict(lock=threading.Lock(), running=set())


def _receipted_loosely(root, row, ledger):
    """There at its size, with the receipt's size, modification time and sha256; only what LOOSE_KEYS names differs."""
    path = _target(root, row)
    try:
        noted = ledger.get(row['file'])
        if not isinstance(noted, dict) or not _in_place(root, row):
            return False
        now = _identity(path, row)
        return all(noted.get(key) == value for key, value in now.items() if key not in LOOSE_KEYS) and all(
            key in noted for key in now if key not in LOOSE_KEYS)
    except (OSError, ValueError):
        return False


def _recheck(root, spec, names):
    """Hash again, once, the files that only LOOSE_KEYS changed: a pass renews their receipt, a failure removes it, and
    the next check then asks for the download (which hashes what is there before fetching anything)."""
    key = str(_ledger_path(root, spec))
    with _RECHECK['lock']:
        if key in _RECHECK['running']:
            return None
        _RECHECK['running'].add(key)

    def run():
        from .monitoring import save
        try:
            for row in rows(spec):
                if row['file'] not in names:
                    continue
                ledger = _ledger(root, spec)
                if _receipted(root, row, ledger):
                    continue        # renewed since the caller read the receipt: a check that has just ended did it
                if _intact(_target(root, row), row, lambda: None):
                    _receive(root, spec, ledger, row)
                else:
                    ledger.pop(row['file'], None)
                    try:
                        save(_ledger_path(root, spec), ledger)
                    except (OSError, ValueError):
                        pass
        finally:
            with _RECHECK['lock']:
                _RECHECK['running'].discard(key)
    thread = threading.Thread(target=run, name='freevideo-fast-pack-recheck', daemon=True)
    thread.start()
    return thread


def _counted(root, spec, ledger, row, loose):
    """Receipted, or receipted but for LOOSE_KEYS (then noted in ``loose`` for _recheck)."""
    if _receipted(root, row, ledger):
        return True
    if _receipted_loosely(root, row, ledger):
        loose.add(row['file'])
        return True
    return False


def verified(path, sha256, spec=None):
    """Whether the file at path is this pack's file of that sha256, receipted exactly as it is now (its size, times and
    id as when it passed its sha256): a reader may then skip hashing it again. Anything else, a receipt that differs
    only loosely included, is False and the reader hashes it."""
    spec = spec or catalog()
    path = Path(path)
    for row in rows(spec):
        target = PurePosixPath(row.get('target', row['file']))
        if row['sha256'] != sha256 or tuple(path.parts[-len(target.parts):]) != target.parts:
            continue
        root = path
        for _ in target.parts:
            root = root.parent
        try:
            return _receipted(root, row, _ledger(root, spec))
        except (OSError, ValueError):
            return False
    return False


def _receive(root, spec, ledger, row):
    """Note a file that has just passed its sha256."""
    from .monitoring import save
    try:
        ledger[row['file']] = _identity(_target(root, row), row)
        save(_ledger_path(root, spec), ledger)
    except (OSError, ValueError):
        pass  # without a receipt it is only hashed once more


def prune_failed(root, spec, row, keep):
    """Keep at most `keep` failed copies of one of this pack's files (the newest, for diagnosis): one while it is not
    in place, none once it is. The rule and the names it knows are failed_copies', the same as every other download's.
    Nothing but this catalog's own names in its own folder is touched."""
    if not _ours(spec, row):
        return
    from . import failed_copies
    failed_copies.prune(_target(root, row), keep)


def missing_bytes(root, spec=None):
    """The bytes a download would fetch now: every row not there at its size as the receipt knows it."""
    spec = spec or catalog()
    root = io_path(root)
    ledger = _ledger(root, spec)
    loose = set()
    missing = sum(row['bytes'] for row in rows(spec) if not _counted(root, spec, ledger, row, loose))
    if loose:
        _recheck(root, spec, loose)
    return missing


def present(root, spec=None):
    """Whether the files the engine reads are the ones that passed their sha256, unchanged since (the receipt).

    A file that a backup, a virus scanner or a hard link changed only in what LOOSE_KEYS names still counts: it is hashed
    again in the background, and a failure there takes it out of the receipt. The licence and notes are fetched with
    them, and nothing depends on reading them.
    """
    spec = spec or catalog()
    root = io_path(root)
    ledger = _ledger(root, spec)
    loose = set()
    there = all(_counted(root, spec, ledger, row, loose) for row in rows(spec) if row.get('engine'))
    if loose:
        _recheck(root, spec, loose)
    return there


def files(root=None, spec=None):
    """{file name in the catalog: path} of what the engine reads, each there at its pinned size; otherwise the error the
    page knows by its FAST_MODE_FILES_MISSING: prefix, naming what is missing or incomplete."""
    spec = spec or catalog()
    root = io_path(root if root is not None else model_folder())
    ledger = _ledger(root, spec)
    found, absent = {}, []
    for row in rows(spec):
        if not row.get('engine'):
            continue
        path = _target(root, row)
        there = _receipted(root, row, ledger)
        if not there and _intact(path, row, lambda: None):  # changed since its receipt: checked again before it counts
            _receive(root, spec, ledger, row)
            there = True
        if there:
            found[row['file']] = path
        else:
            absent.append(row['file'])
    if absent:
        raise FileNotFoundError(MISSING + 'install the fastest mode files (missing or incomplete: ' + ', '.join(absent) + ')')
    return found


def wanted(root, spec=None, these=None):
    """The pack's files for finding them on this computer (model_reuse), each with where it goes."""
    spec = spec or catalog()
    return [dict(row, repo=row.get('repo', spec['repo']), target=str(_target(root, row))) for row in these or rows(spec)]


def _intact(path, row, check):
    from .depth_reference import digest
    try:
        return path.is_file() and path.stat().st_size == row['bytes'] and digest(path, check) == row['sha256']
    except OSError:
        return False


def _partial(path):
    return path.with_name(path.name + '.partial')


def install(root, progress=None, check=None, *, engine_root=None, spec=None):
    """Fetch what is missing into root; a file that is not the pinned one is kept under another name."""
    from . import model_reuse, network
    from .image_gen.image_pack import PackError as TransferError, _download_plan, _transfer
    from .failure_details import image_pack_error_code
    from .locking import runtime_lock
    from .paths import data_root
    spec = spec or catalog()
    progress = progress or (lambda value: None)
    check = check or (lambda: None)
    root = io_path(root)
    try:
        lock_root = Path(engine_root) if engine_root is not None else data_root()
        # A moment's wait: one let go just now can still be held by a program that was starting then (fork to exec).
        with runtime_lock(lock_root / 'fast-pack-download.lock', inherit=False, wait_seconds=2):
            ledger = _ledger(root, spec, retain=True)
            todo = []
            for row in rows(spec):
                check()
                path = _target(root, row)
                if _receipted(root, row, ledger) or _intact(path, row, check):
                    if not _receipted(root, row, ledger):
                        _receive(root, spec, ledger, row)
                    prune_failed(root, spec, row, 0)  # the right copy is here: the failed ones go
                    continue
                if path.exists() or path.is_symlink():
                    # Another feature's file is never moved: a different copy there stops the download.
                    if not _ours(spec, row):
                        raise PackError('integrity_failed')
                    network.retain_partial(path, 'rejected')
                prune_failed(root, spec, row, 1)  # at most the newest failed copy stays while it is not in place
                todo.append(row)
            if todo:
                # What is already on this computer, in this pack's folder or one named in Settings, is not downloaded.
                brought = model_reuse.bring_in(wanted(root, spec, todo), check, beside=root / spec['folder'])
                for row in todo:
                    if row['file'] in brought:
                        _receive(root, spec, ledger, row)
                        prune_failed(root, spec, row, 0)
                        _partial(_target(root, row)).unlink(missing_ok=True)
                        download_parts.forget(_partial(_target(root, row)))
                todo = [row for row in todo if row['file'] not in brought]
            if not todo:
                return 'present'
            if any(row.get('revision', spec['revision']) is None for row in todo):
                raise PackError('not_published')  # nothing is fetched from anywhere but our copies
            root.mkdir(parents=True, exist_ok=True)
            total = sum(row['bytes'] for row in todo)
            retained = sum(min(_partial(_target(root, r)).stat().st_size, r['bytes'])
                           for r in todo if _partial(_target(root, r)).is_file())
            if disk_space.free_bytes(root) < total - retained + RESERVE:
                raise PackError('disk_space')
            plan = _download_plan(engine_root)
            plan.update(quiet=True, resource_check=check)
            done = 0
            progress(dict(done=0, total=total))
            for row in todo:
                check()
                path = _target(root, row)
                path.parent.mkdir(parents=True, exist_ok=True)

                def moved(current, size, speed, **kwargs):
                    progress(dict(done=done + current, total=total))
                    check()
                try:
                    _transfer(plan, remote(spec, row), path, moved, check)
                finally:
                    if not path.is_file():
                        prune_failed(root, spec, row, 1)  # each failed copy is the whole file: one is enough to look at
                _receive(root, spec, ledger, row)  # network.download checked its sha256 before naming it
                prune_failed(root, spec, row, 0)
                # The record of which source the partial came from is only for resuming it.
                _partial(path).with_name(path.name + '.partial.source.json').unlink(missing_ok=True)
                done += row['bytes']
                progress(dict(done=done, total=total))
            return 'installed'
    except (PackError, InterruptedError):
        raise
    except TransferError as error:
        raise PackError(error.reason) from error
    except BlockingIOError as error:
        raise PackError('busy') from error
    except Exception as error:
        raise PackError(image_pack_error_code(error)) from error


class Installer:
    """One background download at a time; the page polls `status()`."""

    def __init__(self, root=None, engine_root=None):
        self.root, self.engine_root = root or model_folder, engine_root
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread = None
        self.value = dict(state='idle', done=0, total=0, reason=None)

    def state(self):
        with self.lock:
            return dict(self.value)

    def _set(self, **kwargs):
        with self.lock:
            self.value.update(kwargs)

    def status(self):
        spec = catalog()
        root = self.root()
        return dict(bytes=missing_bytes(root, spec), present=present(root, spec), published=published(spec), install=self.state())

    def start(self):
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                return dict(self.value)
            self.stop = threading.Event()
            self.value = dict(state='running', done=0, total=0, reason=None, started=time.time())
            self.thread = threading.Thread(target=awake_for('download', self._run), args=(self.stop,), name='freevideo-fast-pack', daemon=True)
            self.thread.start()
            return dict(self.value)

    def cancel(self):
        self.stop.set()
        return self.state()

    def _run(self, stop):
        def check():
            if stop.is_set():
                raise InterruptedError('cancelled')

        def progress(value):
            self._set(done=value.get('done', 0), total=value.get('total', 0))
        try:
            install(self.root(), progress, check,
                    engine_root=self.engine_root if self.engine_root is not None else engine_folder())
            self._set(state='done', reason=None)
        except InterruptedError:
            self._set(state='cancelled', reason=None)
        except PackError as error:
            self._set(state='failed', reason=error.reason)
        except Exception:
            self._set(state='failed', reason='failed')


def register():
    """GET /freevideo/fast-pack: whether the files are in place and the download state; POST {action: install|cancel}."""
    import asyncio
    from aiohttp import web
    from . import host
    server = host.server()
    if server is None or getattr(server, '_freevideo_fast_pack', None) is not None:
        return
    from . import model_legacy
    installer = server._freevideo_fast_pack = model_legacy.Through(Installer(), ('fast-pack',))

    def reply(value, status=200):
        return web.json_response(value, status=status, headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/fast-pack')
    async def fast_pack_status(request):
        return reply(await asyncio.to_thread(installer.status))

    @server.routes.post('/freevideo/fast-pack')
    async def fast_pack_install(request):
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {'action'} or body['action'] not in ('install', 'cancel'):
                raise ValueError('Invalid request')
        except (ValueError, TypeError):
            return reply({'reason': 'failed'}, 400)
        if body['action'] == 'cancel':
            installer.cancel()
        elif not (await asyncio.to_thread(installer.status))['present']:
            installer.start()
        return reply(await asyncio.to_thread(installer.status))
