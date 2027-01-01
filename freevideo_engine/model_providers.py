"""The providers model_store's table is built from, one per kind of model. A kind is added here when its
installer has been moved behind the store; the installer's own install function does the downloading, with the
same checks, receipts and failure codes as before."""
import json
import shutil
import sys
import threading
import time
from pathlib import Path

from .long_paths import io_path
from .model_store import Cancelled, ModelError, Provider


def _bytes_progress(progress):
    """The installers report {'done', 'total'}; the store wants (done, total)."""
    def report(value):
        progress(value.get('done', 0), value.get('total', 0))
    return report


class PackProvider(Provider):
    """One row for a whole pack: the pack's functions say its size, whether it is there, and how to fetch it. With `status`, which looks
    at its files, those three are given what it said: it is asked once for a row."""

    def __init__(self, kind, row_id, *, size, missing, ready, run, remove, unsupported=lambda: None, needs=(), files=lambda: [],
                 begun=lambda: [], status=None):
        self.kind, self.row_id = kind, row_id
        self._size, self._missing, self._ready = size, missing, ready
        self._run, self._remove, self._unsupported, self._needs = run, remove, unsupported, tuple(needs)
        self._files, self._begun, self._status = files, begun, status

    def rows(self):
        said = (self._status(),) if self._status else ()
        total = self._size(*said)
        return [dict(id=self.row_id, kind=self.kind, bytes=total, have_bytes=max(0, total - self._missing(*said)),
                     ready=bool(self._ready(*said)), unsupported=self._unsupported(), needs=list(self._needs))]

    def run(self, row_id, progress, check):
        self._run(_bytes_progress(progress), check)

    def remove(self, row_id):
        return self._remove()

    def files(self, row_id):
        return self._files()

    def begun(self, row_id):
        return self._begun()


class ImagePack(Provider):
    """One row per image weight tier. The image installer waits while a picture or a video is being made (it looks at
    engine.lock, which any process can see); the row then stands still with that reason and goes on by itself."""
    kind = 'image'
    POLL = 0.5

    def __init__(self, base, engine_root=None, sleep=None):
        from .image_gen import image_pack
        self.pack, self.base, self.engine_root = image_pack, base, engine_root
        self.sleep = sleep or time.sleep

    def _group(self, row_id):
        name = row_id.split('image-', 1)[1]
        return {'qwen': 'image', 'moss': self.pack.MOSS_GROUP}.get(name) or 'h3-image:' + name

    def rows(self):
        found = []
        mac = sys.platform == 'darwin'
        groups = [('image-qwen', 'image', False), ('image-moss', self.pack.MOSS_GROUP, mac)]
        groups += [('image-' + tier, 'h3-image:' + tier, mac) for tier in self.pack.H3_TIERS]
        for row_id, group, unsupported in groups:
            try:
                value = self.pack.status(self.base, group=group)
            except (OSError, ValueError, self.pack.PackError):
                # A folder that cannot be read (a link leading nowhere) fails that model when it is asked for, not the table.
                value = dict(total_bytes=sum(row['bytes'] for row in self.pack.rows(group=group)), downloaded_bytes=0, ready=False)
            found.append(dict(id=row_id, kind='image', bytes=value['total_bytes'],
                              have_bytes=min(value['total_bytes'], value['downloaded_bytes']), ready=value['ready'],
                              unsupported='platform' if unsupported else None, needs=[]))
        return found

    def run(self, row_id, progress, check):
        from .image_gen import image_download
        installer = self.pack.Installer(self.base, engine_root=self.engine_root, group=self._group(row_id),
                                        holder=lambda: image_download.lease_holder(self.engine_root))
        installer.start('install', background=True)
        anyway = getattr(check, 'anyway', None)
        try:
            while True:
                try:
                    check()
                except BaseException:
                    installer.cancel()
                    if installer.thread is not None:
                        installer.thread.join(30)
                    raise
                state = installer.state()
                waiting = state['reason'] if state['state'] == 'paused_for_generation' else None
                if waiting and anyway is not None and anyway():
                    installer.continue_anyway()
                more = {key: state[key] for key in image_download.MORE if state.get(key) is not None}
                progress(state.get('done', 0), state.get('total', 0), waiting, more)
                if state['state'] in ('done', 'cancelled', 'failed'):
                    break
                self.sleep(self.POLL)
        finally:
            installer.cancel()
        if state['state'] == 'failed':
            more = {key: state[key] for key in image_download.MORE if state.get(key) is not None}
            if more.get('report_id') and self.engine_root is not None:
                image_download.keep_report(self.engine_root, more['report_id'], installer.failure_report())
            raise ModelError(state.get('reason') or 'failed', more)
        if state['state'] == 'cancelled':
            raise Cancelled('cancelled')

    def failed(self, row_id, error):
        """One that ended outside the installer, which reports its own (run), gets the same report."""
        if isinstance(error, ModelError):
            return error.reason, error.more
        from .image_gen import image_download
        return image_download.said_failed(self.pack.Installer(self.base, engine_root=self.engine_root, group=self._group(row_id)), error)

    def remove(self, row_id):
        return self.pack.remove(self.base, engine_root=self.engine_root, group=self._group(row_id))

    def files(self, row_id):
        found = []
        for row in self.pack.rows(group=self._group(row_id)):
            if row.get('sha256') or row.get('git_blob'):
                found.append(dict(row, target=str(self.pack.target(row, self.base))))
        return found

    def begun(self, row_id):
        return _pack_begun(self.pack, self.base, self._group(row_id))


def _begun(path, row, own=False):
    return dict(path=str(path), bytes=row['bytes'], digest=row.get('sha256') or row.get('git_blob'), own=own)


def _pack_begun(pack, base, group):
    """Not the files the video installation shares: they are its own."""
    return [_begun(pack.target(row, base), row) for row in pack.rows(group=group) if not row.get('shared')]


class Several(Provider):
    """Several rows of one kind, each backed by its own PackProvider."""

    def __init__(self, kind, parts):
        self.kind, self.parts = kind, {part.row_id: part for part in parts}

    def rows(self):
        return [row for part in self.parts.values() for row in part.rows()]

    def run(self, row_id, progress, check):
        self.parts[row_id].run(row_id, progress, check)

    def remove(self, row_id):
        self.parts[row_id].remove(row_id)

    def begun(self, row_id):
        return self.parts[row_id].begun(row_id)


def fast_provider(base, engine_root=None):
    """The fastest-mode files (fast_pack.json). `base` is the model folder."""
    from . import fast_pack
    spec = fast_pack.catalog()
    folder = lambda: Path(base)

    def remove():
        root = fast_pack.io_path(folder())
        for row in fast_pack.rows(spec):
            path = fast_pack._target(root, row)
            if path.is_file() or path.is_symlink():
                path.unlink()
        # The receipt names size and stamp, so a receipt for a file that is gone no longer counts.
    return PackProvider(
        'fast', 'fast-pack', size=lambda: sum(row['bytes'] for row in fast_pack.rows(spec)),
        missing=lambda: fast_pack.missing_bytes(folder(), spec), ready=lambda: fast_pack.present(folder(), spec),
        run=lambda progress, check: fast_pack.install(folder(), progress, check, engine_root=engine_root, spec=spec),
        remove=remove, files=lambda: fast_pack.wanted(folder(), spec),
        begun=lambda: [_begun(row['target'], row) for row in fast_pack.wanted(folder(), spec)])


def swap_provider(base, engine_root=None):
    """The Replace-person LoRA (swap_lora.json), in the first LoRA folder the page service and the engine read (the files
    folder's models/loras); 0.7.0 downloaded it to <base>/loras, which they do not read (swap_lora.claim moves it)."""
    from . import swap_lora
    spec = swap_lora.catalog()

    def folder(wait=False, check=None):
        folders = swap_lora.installation_folders(engine_root)
        if folders is None:
            return Path(base) / 'loras'
        found = Path(folders.get_folder_paths('loras')[0])
        swap_lora.claim(found, spec, wait=wait, check=check)
        return found

    def names():
        found = folder()
        folders = swap_lora.installation_folders(engine_root)
        if folders is not None:
            return folders.get_filename_list('loras')
        return [str(p.relative_to(found)) for p in found.rglob('*') if p.is_file()] if found.is_dir() else []

    def remove():
        for row in spec['files']:           # where it is downloaded to, and only it: another of that name is a person's own
            path = folder() / row['target']
            if swap_lora._intact(path, row, lambda: None):
                path.unlink()
    return PackProvider(
        'swap', 'swap-lora', size=lambda: sum(row['bytes'] for row in spec['files']),
        missing=lambda: 0 if swap_lora.present(names(), spec) else sum(row['bytes'] for row in spec['files']),
        ready=lambda: swap_lora.present(names(), spec),
        run=lambda progress, check: swap_lora.install(folder(wait=True, check=check), names(), progress, check,
                                                      engine_root=engine_root, spec=spec),
        remove=remove, begun=lambda: [_begun(folder() / row['target'], row) for row in spec['files']])


def subtitle_provider(base, engine_root=None, language=False):
    """The speech-recognition files (runtime and speech), or the language files with language=True."""
    from . import subtitle_pack
    spec = subtitle_pack.catalog()
    groups = ('language',) if language else ('runtime', 'speech')
    # The folder the pages, recognition and activate read (subtitle_pack.base() under paths.model_root): `base` is the
    # engine's model folder, which they do not look in (0.7.0 downloaded to <base>/subtitles/subtitles; claim moves it).
    root = lambda: None
    return PackProvider(
        'subtitles', 'subtitles-language' if language else 'subtitles-ears',
        size=lambda: sum(row['bytes'] for group in groups for row in subtitle_pack.rows(group, spec)),
        missing=lambda: sum(subtitle_pack.missing_bytes(group, root(), spec) for group in groups),
        ready=lambda: all(subtitle_pack.ready(group, root(), spec) for group in groups),
        run=lambda progress, check: subtitle_pack.install(groups, root(), progress, check),
        remove=lambda: shutil.rmtree(str(subtitle_pack.base(root())), ignore_errors=True),
        begun=lambda: [_begun(subtitle_pack.base(root()) / row['file'], row, own=True) for group in groups for row in subtitle_pack.rows(group, spec)],
        unsupported=lambda: None if subtitle_pack.status(root())['installable'] else 'unsupported')


def subtitle_providers(base, engine_root=None):
    return Several('subtitles', [subtitle_provider(base, engine_root), subtitle_provider(base, engine_root, language=True)])


def image_provider(base, engine_root=None):
    return ImagePack(base, engine_root)


def prompt_provider(base, engine_root=None):
    """The model that writes and improves prompts (prompt_vlm/model.json); it lives under the installation folder."""
    from .prompt_vlm import assets
    root = lambda: Path(engine_root) if engine_root is not None else Path(base).parent
    size = lambda: sum(row['bytes'] for row in assets.catalog()['files'])

    def run(progress, check):
        # Only the download phase has byte counts; the other phases keep the last share.
        assets.install(root(), lambda value: progress(value) if value.get('phase') == 'download' else None, check)
    return PackProvider('prompt', 'prompt-vlm', size=size, missing=lambda: 0 if assets.ready(root()) else size(),
                        ready=lambda: assets.ready(root()), run=run,
                        remove=lambda: shutil.rmtree(str(assets.directory(root())), ignore_errors=True),
                        unsupported=lambda: None if assets.available() else 'unsupported', files=lambda: assets.files(root()),
                        begun=lambda: [_begun(row['target'], row, own=True) for row in assets.files(root())])


def dubbing_provider(base, engine_root=None):
    """The voice model for dubbing (dubbing/cosyvoice3_pack.json), in the installation folder the dubbing service reads
    (<installation>/dubbing; 0.7.0 downloaded it to <base>/dubbing, which pack.claim moves)."""
    from .dubbing import pack

    def home():
        if engine_root is not None:
            return Path(engine_root)
        from .comfy_bridge import installation_root
        return installation_root()
    return PackProvider('dubbing', 'dubbing-voice', size=lambda: pack.status(home())['total'],
                        missing=lambda: pack.status(home())['bytes'], ready=lambda: pack.ready(home()),
                        run=lambda progress, check: pack.install(home(), progress, check),
                        remove=lambda: shutil.rmtree(str(pack.base(home())), ignore_errors=True),
                        begun=lambda: [_begun(where / row['file'], row, own=True) for where, rows in (
                            (pack.directory(home()), pack.rows()), (pack.wheels_folder(home()), pack.wheel_rows() or ())) for row in rows],
                        unsupported=lambda: None if pack.status(home())['supported'] else 'unsupported')


def music_provider(base, engine_root=None):
    """The music model: the pack's own status says size and readiness; the service installs it."""
    from . import editor_music
    pack = editor_music.MusicPack(installation=lambda: (engine_root, dict(model_root=str(Path(base)))))

    def run(progress, check):
        service = pack.service()
        service.install(str(Path(base)), engine_root, lambda value: progress(
            dict(done=int(float(value) * 1000), total=1000)), check)

    def remove():
        from .image_gen import image_pack
        return image_pack.remove(str(Path(base)), engine_root=engine_root, group='music')

    def begun():
        from .image_gen import image_pack
        return _pack_begun(image_pack, str(Path(base)), 'music')
    return PackProvider(
        'music', 'music-pack', size=lambda said: max(said['bytes'], 1),
        missing=lambda said: said['bytes'], ready=lambda said: said['ready'], status=pack.status, run=run, remove=remove,
        unsupported=lambda: None if editor_music.available(pack.installation) else 'unsupported', begun=begun)


def lora_provider(base, engine_root=None):
    from .lora_repo import LoraProvider
    return LoraProvider(engine_root or base)


def file_provider(base, engine_root=None):
    """The files of chosen stacks, one row each (model_batches); none until something asks for a batch."""
    from .model_batches import Files
    if engine_root is None:
        raise ValueError('No installation')
    return Files(engine_root)


class Beside(Provider):
    """The packages beside_models.json publishes, a row each: the base of a model, and what goes beside it, which needs the base.

    A row counts what is still to be fetched. What is made here from weights that are installed already counts as had: a person
    with the earlier weights is told what is downloaded, not what is written. `made`: what it takes at the most, beside the
    download, while it is installed; below 0 where it takes less, as the whole weight files go that the base replaces. `end`:
    what it takes in the end. `folder`: where it is saved; `away`: {path, name}
    of a place with something it needs that is not connected: it is not here, and is not fetched again; `fresh`: what it takes
    on a disk that has nothing of it."""
    kind = 'beside'
    LOOK_AGAIN = 20.            # seconds: a file written over in its place by hand is noticed then; a hundred files are looked at each time
    # One look for every table of this process: {installation: (stamp, time, rows, {folder of a file: when it changed})}. A file that
    # came or went changes its folder, so that one is asked of a dozen folders and seen at once.
    _looked, _looking = {}, threading.Lock()

    def __init__(self, engine_root, spec=None, clock=time.monotonic, **more):
        if engine_root is None:
            raise ValueError('No installation')
        self.root, self.spec, self.clock, self.more = Path(engine_root), spec, clock, more
        # Another catalogue or clock has looks of its own.
        self.looked, self.looking = (self._looked, self._looking) if spec is None and clock is time.monotonic else ({}, threading.Lock())

    @staticmethod
    def row_id(model, package):
        return 'beside-%s-%s' % (model, package)

    def _stamp(self, models):
        from . import beside_install, beside_places
        found = [beside_places.away(self.root, place) for place in beside_places.others(self.root)]      # a disk that was connected or taken away, or a folder that was deleted
        for path in (self.root / 'machine.json', self.root / beside_places.FILE, *(beside_install.notes_file(self.root, model) for model in models)):
            try:
                said = io_path(path).stat()
                found.append((said.st_mtime_ns, said.st_size))
            except OSError:
                found.append(None)
        return found

    def rows(self):
        from . import beside_install
        offered = beside_install.offered(self.spec)
        if not offered:
            return []
        key = str(self.root)
        fits = lambda looked: looked is not None and looked[0] == self._stamp(dict(offered)) and all(
            beside_install.changed(folder) == at for folder, at in looked[3].items())
        fresh = lambda looked: self.clock() - looked[1] < self.LOOK_AGAIN
        looked = self.looked.get(key)
        known = fits(looked)
        # Those who ask at the same time wait for the one look; what was seen a moment ago is answered meanwhile.
        if not (known and fresh(looked)) and self.looking.acquire(blocking=not known):
            try:
                looked = self.looked.get(key)
                if not (fits(looked) and fresh(looked)):
                    stamp, now = self._stamp(dict(offered)), self.clock()
                    looked = self.looked[key] = stamp, now, *self._look(offered)
            finally:
                self.looking.release()
        return [dict(row) for row in looked[2]]

    def _look(self, offered):
        from . import beside_install, method_tables
        spec = self.spec or beside_install.catalog()
        try:
            machine = json.loads(io_path(self.root / 'machine.json').read_text(encoding='utf-8'))
        except FileNotFoundError:
            return [], {}       # nothing is installed yet: the setup itself brings what it needs (looked at again as soon as it is there)
        mac, found = machine.get('device_backend') == 'mps', []
        files = {model: beside_install.glance(self.root, model) for model in dict(offered)}
        base = {model: beside_install.look(self.root, model, spec=spec, files=files[model]) for model in files}
        for model, package in offered:
            total = sum(row['bytes'] for row in spec['models'][model]['packages'][package]['files'])
            both = base[model] if package == 'base' else beside_install.look(self.root, model, [package], spec=spec, files=files[model])
            left = both['download_bytes'] - (0 if package == 'base' else base[model]['download_bytes'])
            entry = (machine.get('models') or {}).get(model) or {}
            named = 'cache' in entry if package == 'base' else package in (entry.get('loras') or {}) or bool(
                spec['models'][model]['packages'][package].get('sparse') and entry.get('sparse'))
            here = bool(named and both['ready'])
            # What its first videos need comes with it. Of one that is here it is no part: it stays when that is deleted.
            more = 0 if here else method_tables.lacking(self.root, method_tables.of_package(package))
            found.append(dict(id=self.row_id(model, package), kind=self.kind, bytes=total + more,
                              # One that is here and is not named has something left to do, however little.
                              have_bytes=min(max(0, total - left), total if named and both['ready'] else total - 1),
                              folder=both['folder'], away=both['away'], fresh=both['fresh_bytes'] - (0 if package == 'base' else base[model]['fresh_bytes']),
                              ready=here,
                              unsupported='platform' if mac else None, needs=[] if package == 'base' else [self.row_id(model, 'base')]))
        return found, {folder: at for each in files.values() for folder, at in each.folders.items()}

    def run(self, row_id, progress, check):
        """Told in the bytes the page named before it began: the installer counts all files of the base, those already here and
        those made here too, and a small package would begin at 99 of 100."""
        from . import beside_install, method_tables
        wanted, first, last = next(row['bytes'] - row['have_bytes'] for row in self.rows() if row['id'] == row_id), [], [0]
        model, package = next(pair for pair in beside_install.offered(self.spec) if self.row_id(*pair) == row_id)
        tables = method_tables.of_package(package)
        after = min(wanted, method_tables.lacking(self.root, tables))

        def told(done, total):
            first[:] = first or [done]
            last[0] = round((wanted - after) * (done - first[0]) / (total - first[0])) if total > first[0] else wanted - after
            progress(last[0], wanted)
        try:
            beside_install.install(self.root, model, [] if package == 'base' else [package], progress=told, check=check, spec=self.spec, **self.more)
            method_tables.fetch(self.root, tables, lambda done: progress(min(wanted, wanted - after + done), wanted), check)
        except Cancelled:
            beside_install.give_up(self.root, model, package, spec=self.spec)
            raise
        finally:
            self.looked.pop(str(self.root), None)

    def let_go(self):
        """Whether no engine of the running page service keeps a model any more, and no video or picture waits there: that one
        would find the files gone in the middle. A service that is not known to be this installation's may keep one."""
        from . import beside_install, one_service
        from .comfy_launcher_runtime import models_let_go, work_running
        from .installed_files import recorded
        said = recorded(self.root)
        if said is None or one_service.owner(said['files']) is None:
            return True             # none is open; one at work has the engine's lock
        found = one_service.find(said['files'], self.root)
        if found is None:
            raise beside_install.Stopped('in_use')      # open in a program this one cannot ask
        return not work_running(found[2]) and models_let_go(found[2])

    def cancelled(self, row_id):
        from . import beside_install
        model, package = next(pair for pair in beside_install.offered(self.spec) if self.row_id(*pair) == row_id)
        beside_install.give_up(self.root, model, package, spec=self.spec)
        self.looked.pop(str(self.root), None)

    def left(self, row_id):
        from . import beside_install
        model, package = next(pair for pair in beside_install.offered(self.spec) if self.row_id(*pair) == row_id)
        return beside_install.begun_at(self.root, model, package, spec=self.spec)

    def failed(self, row_id, error):
        details = getattr(error, 'details', None) or {}
        reason, more = super().failed(row_id, error)
        # In the words of the queue's other rows (accel_page._short), which looks at the folder's drive again: one that has been
        # cleared since is no longer short.
        lacks = {name: details[key] for name, key in (('need', 'needed_bytes'), ('free', 'free_bytes')) if key in details}
        saved = next((row['folder'] for row in self.rows() if row['id'] == row_id), str(self.root)) if 'need' in lacks else None
        return reason, dict(more, **lacks, **(dict(folder=details.get('folder') or saved, saved=saved) if saved else {}),
                            **({key: details[key] for key in ('folder', 'name')} if reason == 'disk_away' and 'name' in details else {}))

    def remove(self, row_id):
        """What stands beside the base; the base with the last of them, unless something else reads it."""
        from . import beside_install
        model, package = next(pair for pair in beside_install.offered(self.spec) if self.row_id(*pair) == row_id)
        if package == 'base':
            raise ModelError('in_use')

        def let_go():
            # An idle engine would read the files again at the path it knows.
            from .tasks.engine_executor import release_idle
            answer = release_idle('clean')
            return bool(answer.get('released')) or answer.get('reason') == 'nothing_held'
        try:
            last = lambda: beside_install.last_of(self.root, model, package, spec=self.spec)
            if last():
                beside_install.remove_model(self.root, model, spec=self.spec, let_go=let_go, unused=last)
            else:
                beside_install.remove(self.root, model, package, spec=self.spec, let_go=let_go)
        except beside_install.Stopped as error:
            raise ModelError(error.reason) from error
        finally:
            self.looked.pop(str(self.root), None)


class SharedFiles(Provider):
    """What every video needs beside a model (video_needs), one row: an installation without a model of its own has none of it, and
    a model that is installed beside it makes no video until it is here. No row where the installation has its own: setup brought it."""
    kind, row_id = 'video', 'video-shared'

    def __init__(self, engine_root, fetch=None):
        if engine_root is None:
            raise ValueError('No installation')
        self.root, self.fetch = Path(engine_root), fetch

    def _files(self):
        from . import video_needs
        from .base_model import none_installed
        record = video_needs._record(self.root)
        if record is None or not none_installed(record) or record.get('device_backend') == 'mps':
            return []
        return video_needs.shared_rows(self.root, record)

    def rows(self):
        files = self._files()
        if not files:
            return []
        total, left = sum(row['bytes'] for row, _, _ in files), sum(row['bytes'] for row, _, there in files if not there)
        return [dict(id=self.row_id, kind=self.kind, bytes=total, have_bytes=total - left, ready=not left, unsupported=None, needs=[])]

    def run(self, row_id, progress, check):
        """A file is whole before it has its name, so one that was begun goes on. Not while setup writes the same files."""
        from .beside_install import SMALL_RESERVE, NotEnoughDisk, Stopped, _worded
        from .disk_space import free_bytes
        from .image_gen.image_pack import _download_plan, _transfer
        from .locking import runtime_lock
        try:
            with runtime_lock(self.root / 'setup.lock', inherit=False):
                files = self._files()
                left = [(row, path) for row, path, there in files if not there]
                total, done, disks = sum(row['bytes'] for row, _ in left), 0, {}
                for row, path in left:
                    io_path(path.parent).mkdir(parents=True, exist_ok=True)
                    try:
                        begun = min(row['bytes'], io_path(path.with_name(path.name + '.partial')).stat().st_size)
                    except OSError:
                        begun = 0
                    disk = disks.setdefault(io_path(path.parent).stat().st_dev, [path.parent, 0])
                    disk[1] += row['bytes'] - begun
                for folder, size in disks.values():
                    if free_bytes(folder) < size + SMALL_RESERVE:
                        raise NotEnoughDisk(size + SMALL_RESERVE, free_bytes(folder), folder)
                plan = dict(_download_plan(self.root), quiet=True, resource_check=check)
                progress(0, total)
                for row, path in left:
                    check()
                    with _worded():
                        (self.fetch or _transfer)(plan, dict(row, sha256=row.get('sha256') or row.get('download_sha256')), path,
                                                  lambda now, *rest, **more: (progress(done + now, total), check()), check)
                    done += row['bytes']
                    progress(done, total)
        except BlockingIOError as error:
            raise Stopped('busy') from error

    def failed(self, row_id, error):
        details = getattr(error, 'details', None) or {}
        reason, more = super().failed(row_id, error)
        return reason, dict(more, **{name: details[key] for name, key in (('need', 'needed_bytes'), ('free', 'free_bytes'), ('folder', 'folder')) if key in details})

    def remove(self, row_id):
        raise ModelError('in_use')          # a video of any model reads them


def shared_provider(base, engine_root=None):
    return SharedFiles(engine_root)


def beside_provider(base, engine_root=None):
    return Beside(engine_root)


def video_part_providers(base, engine_root=None):
    from . import video_part_pack
    return video_part_pack.providers(base, engine_root)


def default_providers(base, engine_root=None):
    providers = []
    for make in (fast_provider, swap_provider, subtitle_providers, music_provider, image_provider, prompt_provider, dubbing_provider, lora_provider,
                 file_provider, beside_provider, shared_provider):
        try:
            providers.append(make(base, engine_root))
        except Exception:
            continue                      # a kind whose installer cannot load here is simply not in the table
    try:
        providers += video_part_providers(base, engine_root)
    except Exception:
        pass
    return providers
