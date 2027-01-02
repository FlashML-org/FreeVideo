"""The download of a video model that runs in a process of its own (video_models rows with a `part`), one row of the model table each.

video_parts/<part>.json, the catalogue: {version, repo, revision, modelscope: {repo, revision}, files: [{file, bytes, sha256,
remote_file}]}, and what video_part_setup reads. `file` is the path below the model's weights folder, `remote_file` that in the
repository where it is another; a row may name a repository of its own. The links are the ones network.model_urls makes of such a row,
so the source and proxy a person chose hold here too. A file too large for the sites has `slices`, rows like the others, one after the
other the file itself. They stay as they are, as the model's program reads them where the whole file is not there: putting them together
would write all of it once more. A person's own whole file counts as well. A model without a catalogue, or whose files are not
published yet (`revision` null), has no row.

Where the files are, and where a person wants them, is in part_places. Files that are to go to another disk are copied there by run() too:
each is read again there and its SHA-256 compared, the model is used where it was until all of them are right, and only then the
old ones are deleted.

A file has its name only when it is whole and its SHA-256 is right; one that was begun goes on where it stopped. Then prepare()
sets the model's program up (video_part_setup), and part.json, written last, is what makes the model installed."""
import json
import logging
import os
from pathlib import Path
import shutil
import threading
import time

from . import download_parts, part_places, video_models
from .locking import runtime_lock
from .long_paths import io_path
from .model_providers import _begun
from .model_store import ModelError, Provider
from .monitoring import save
from .shared_file import patiently, remove

RECEIPT, LOCK, COPY = 'weights.json', 'video-part-download.lock', '.moving'
PIECE = 8 * 2**20            # bytes copied at once
PROGRAM_BYTES = 32 * 10**6    # bring_program: a program is no larger;
PROGRAM_SECONDS, STILL_SECONDS, NOT_AGAIN = 20., 5., 600.       # it is waited for so long, so long without a byte, and where none came it is not asked for again so soon


def catalogue(part):
    try:
        said = json.loads(io_path(Path(__file__).with_name('video_parts') / (part + '.json')).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    for row in (one for row in said['files'] for one in (row, *row.get('slices', ()))):
        place = Path(row['file'])
        if place.is_absolute() or '..' in place.parts or '\\' in row['file'] or ':' in row['file'] or len(row['sha256'] or '0' * 64) != 64 or row['bytes'] <= 0:
            raise ValueError('Invalid file in the catalogue of ' + part)
    if not all(one.get('revision', said.get('revision')) and one['sha256'] for row in said['files'] for one in (row, *row.get('slices', ()))):
        return None                 # not published yet
    said['files'] = [_linked(row, said) for row in said['files']]
    return said


def _linked(row, said):
    """A row of the catalogue with everything network.model_urls reads."""
    row = dict(row)
    if row.get('slices'):
        row['slices'] = [_linked(piece, said) for piece in row['slices']]
    if 'repo' not in row:
        row.update(repo=said['repo'], revision=said['revision'])
        if said.get('modelscope'):
            row['modelscope'] = dict(said['modelscope'], file=row.get('remote_file', row['file']))
    return row


def _partial(path):
    return path.with_name(path.name + '.partial')


def _size(path):
    try:
        return io_path(path).stat().st_size
    except OSError:
        return 0


class _Changed(Exception):
    """A person chose another place for the files while they were being fetched or brought to one."""


_stuck = {}                 # {(installation, part): bytes in places that are not used any more, which could not be deleted}


class PartPack(Provider):
    video_model = True
    _pinned = None              # the folder run() works in

    def __init__(self, base, engine_root, model, spec, fetch=None, prepare=None):
        self.kind, self.model, self.spec = model['id'], model, spec
        self.root, self.part, self.own = Path(engine_root), model['part'], Path(base)
        self.fetch, self.prepare = fetch, prepare

    @property
    def folder(self):
        return self._pinned or part_places.folder(self.root, self.part, self.own)

    def folders(self):
        """Every folder that has, or may have, something of it."""
        row = part_places.of(self.root, self.part)
        return list(dict.fromkeys(part_places.inside(place, self.part, self.own) for place in (row['at'], *row['to'], *row['left'])))

    def at_home(self):
        return part_places.of(self.root, self.part)['at'] is None

    def of_another(self):
        """Whether another installation has its models in the place the files are in."""
        from .beside_places import of_another
        at = part_places.of(self.root, self.part)['at']
        return at is not None and of_another(self.root, at['path'])

    def _whole(self, folder=None):
        """{file: (bytes, time)} of the files whose hash was found right, while they are as they were then."""
        folder = folder or self.folder
        said, found = self._said(folder), {}
        for row in self._named():
            try:
                stat = io_path(folder / row['file']).stat()
            except OSError:
                continue
            if said.get(row['file']) == [row['sha256'], stat.st_size, stat.st_mtime_ns]:
                found[row['file']] = said[row['file']]
        return found

    def _said(self, folder=None):
        try:
            said = json.loads(io_path((folder or self.folder) / RECEIPT).read_text(encoding='utf-8'))
            return said if isinstance(said, dict) else {}
        except (OSError, ValueError):
            return {}

    def _fetched(self, row, stat):
        """Whether the file under this name was fetched here: a slice, or one that is as it was when it was fetched, for an earlier
        version. Any other may be a person's own."""
        return any(row in one.get('slices', ()) for one in self.spec['files']) or (self._said().get(row['file']) or [None])[1:] == [stat.st_size, stat.st_mtime_ns]

    def _named(self):
        return [one for row in self.spec['files'] for one in (row, *row.get('slices', ()))]

    def _is_whole(self):
        whole = self._whole()
        return all(row['file'] in whole for row in self._wanted(whole))

    def _wanted(self, whole):
        """The rows that make the model: a file in slices is there as the whole file or as all of them."""
        return [one for row in self.spec['files'] for one in ([row] if row['file'] in whole or not row.get('slices') else row['slices'])]

    def rows(self):
        away = video_models.away(self.root, self.model)         # first: its disk may have another letter now
        whole, total = self._whole(), sum(row['bytes'] for row in self.spec['files'])
        have = sum(row['bytes'] if row['file'] in whole else self._there(row) for row in self._wanted(whole))
        said = video_models.part(self.root, self.model)
        ready = all(row['file'] in whole for row in self._wanted(whole)) and said is not None and said['version'] == self.spec['version']
        place = part_places.of(self.root, self.part)
        return [dict(id=self.model['id'], kind=self.kind, bytes=total, have_bytes=total if ready else min(have, total - 1), unsupported=self.unsupported(), needs=[], ready=ready,
                     away=away, left=_stuck.get((str(self.root), self.part), 0), moving=dict(name=place['to'][0]['name'] if place['to'][0] else '') if place['to'] else None)]

    def unsupported(self):
        return 'unsupported' if video_models.only_built_in(self.root) else None

    def place_for(self, path=None):
        """{path, free, need, short, problem} of a folder a person chose for the files ('': the models folder), or without one of where they are or
        would go. `path`: the folder that would be used; `need`: bytes still to be written there; `short`: how many of them do not fit."""
        from . import beside_places
        from .beside_install import SMALL_RESERVE
        at = part_places.of(self.root, self.part)['at']
        have = sum(self._there(row) for row in self._wanted(self._whole()))
        if path is None:
            path = at['path'] if at else '' if have else part_places.last(self.root)
        known = [each['path'] for each in part_places.known(self.root)]
        place = str(beside_places.placed(self.root, path, known)) if path else ''
        folder, total = part_places.inside(place and dict(path=place), self.part, self.own), sum(row['bytes'] for row in self.spec['files'])
        need = total - sum(self._there(row, folder) for row in self._wanted(self._whole(folder)))
        if self._linked(self.folder, folder):
            need = min(need, total - have)          # what is here is not written again
        said = beside_places.one(self.own, place or str(self.own))
        return dict(path=place or str(self.own), own=not place, here=part_places.same_folder(dict(path=place) if place else None, at, self.part, self.own), free=said['free'], need=need, problem=said['problem'],
                    short=max(0, need + SMALL_RESERVE - said['free']) if need and said['free'] is not None else 0)

    def place(self, path):
        """Its files go there from now on; those that are here are brought there by the next run."""
        part_places.choose(self.root, self.part, path, self.own, lambda folder: bool(self._whole(folder)) or any(self._there(row, folder) for row in self._named()))

    def stay(self):
        part_places.stay(self.root, self.part)

    def run(self, row_id, progress, check):
        try:
            self._until_settled(progress, check)
        finally:
            self.tidy()

    def _until_settled(self, progress, check):
        while True:
            self._seen, looked, changed = part_places.stamp(self.root), [0.], []

            def look():
                check()
                if time.monotonic() - looked[0] >= 1:
                    looked[0] = time.monotonic()
                    if part_places.stamp(self.root) != self._seen:
                        changed.append(True)
                        raise _Changed
            try:
                self._run(progress, look)
                break
            except Exception:
                if not changed:
                    raise
                check()             # the person may have stopped it with the same look
            finally:
                self._pinned = None

    def _run(self, progress, check):
        from . import network
        from .beside_install import SMALL_RESERVE, NotEnoughDisk, Stopped
        from .disk_space import free_bytes
        from .image_gen.image_pack import _download_plan, _transfer
        try:
            with runtime_lock(self.root / LOCK, inherit=False):         # not setup.lock: this takes hours, and an update may come in between
                self._here()
                part_places.dropped(self.root, self.part, False)
                total = sum(row['bytes'] for row in self.spec['files'])
                self._bring_over(progress, check, total)
                whole = self._whole()
                io_path(self.folder).mkdir(parents=True, exist_ok=True)
                self._bring_in(whole, check)
                left = [row for row in self._wanted(whole) if row['file'] not in whole]
                done = total - sum(row['bytes'] for row in left)
                need = sum(row['bytes'] - self._there(row) for row in left)
                if need and free_bytes(self.folder) < need + SMALL_RESERVE:
                    raise NotEnoughDisk(need + SMALL_RESERVE, free_bytes(self.folder), self.folder)
                plan = dict(_download_plan(self.root), quiet=True, resource_check=check)
                progress(done + sum(self._there(row) for row in left), total)
                for row in left:
                    check()
                    path = self.folder / row['file']
                    io_path(path.parent).mkdir(parents=True, exist_ok=True)
                    if not self._right(row, check):
                        (self.fetch or _transfer)(plan, row, path, lambda now, *rest, **more: (progress(done + now, total), check()), check)
                        network.forget_failed(io_path(path))
                    self._forget(row)
                    self._receive(whole, row)
                    done += row['bytes']
                    progress(done, total)
                self._prepare(check, [[row['file'], row['bytes']] for row in self._wanted(whole)])
        except BlockingIOError as error:
            raise Stopped('busy') from error

    def _here(self):
        """The folder this run works in. Not while its disk is away: nothing is fetched twice, and no folder made where the disk was."""
        from .beside_install import Stopped
        if away := video_models.away(self.root, self.model):
            if not away['missing']:
                raise Stopped('disk_away', folder=away['path'], name=away['name'])
            part_places.made_again(self.root, self.part)        # it was deleted: from the beginning
        self._pinned = part_places.folder(self.root, self.part, self.own)

    def _bring_over(self, progress, check, total):
        """Copies everything that is here to the place a person chose, and works there from then on."""
        from .beside_install import SMALL_RESERVE, NotEnoughDisk, Stopped
        from .disk_space import existing, free_bytes
        place = part_places.of(self.root, self.part)['to']
        if not place:
            return
        place = place[0]
        if away := part_places.away(self.root, self.part, place):
            raise Stopped('disk_away', folder=away['path'], name=away['name'])
        old, new = self.folder, part_places.inside(place, self.part, self.own)
        if part_places.same_folder(place, part_places.of(self.root, self.part)['at'], self.part, self.own):
            if part_places.arrived(self.root, self.part, place):        # one folder by two names: nothing to bring, and nothing to delete
                self._pinned, self._seen = new, part_places.stamp(self.root)
            return
        whole, right = self._whole(), self._whole(new)
        begun = [path for row in self._named() if row['file'] not in whole for path in self._unfinished(old, row)]
        names = [name for name in whole if name not in right]
        sizes = {name: _size(old / name) for name in names} | {path: _size(path) for path in begun}
        have, size = sum(_size(old / name) for name in whole) + sum(sizes[path] for path in begun), sum(sizes.values())
        if sizes and not self._linked(old, new):
            need = size + max(0, total - have) + SMALL_RESERVE - sum(_size(Path(str(new / name) + COPY)) for name in names)
            if free_bytes(existing(new)) < need:
                raise NotEnoughDisk(need, free_bytes(existing(new)), new)
        done = 0
        tell = lambda more=0: progress(min(have, total), total, 'moving', dict(moved=done + more, to_move=size))
        tell()
        rows = {row['file']: row for row in self._named()}
        for name in names:
            if self._copied(old / name, new / name, rows[name]['sha256'], check, tell):
                stat = io_path(new / name).stat()
                right[name] = [rows[name]['sha256'], stat.st_size, stat.st_mtime_ns]
                save(new / RECEIPT, right)
            done += sizes[name]
        for row in (row for row in self._named() if begun and row['file'] not in whole):
            self._forget(row, new)      # of an earlier try: it does not belong to this
        for path in begun:
            self._copied(path, new / path.relative_to(io_path(old)), None, check, tell)
            done += sizes[path]
        check()
        if part_places.arrived(self.root, self.part, place):
            self._pinned, self._seen = new, part_places.stamp(self.root)

    @staticmethod
    def _unfinished(folder, row):
        """What there is of a file that is not whole."""
        partial = _partial(folder / row['file'])
        return [path for path in (io_path(partial), io_path(partial.with_name(partial.name + '.source.json')), *(path for _, _, path in download_parts.pieces(partial))) if path.is_file()]

    @staticmethod
    def _linked(old, new):
        """Whether a file of `old` can have a second name in `new`: both are on one disk, and nothing has to be written."""
        from .disk_space import disk_key, existing
        try:
            return disk_key(existing(old)) == disk_key(existing(new)) and os.stat(io_path(existing(old))).st_dev == os.stat(io_path(existing(new))).st_dev
        except OSError:
            return False

    def _copied(self, source, target, sha256, check, tell):
        """Whether the file is whole at `target` now. One that cannot be read right where it is is not taken along: it is fetched there."""
        from .lora_repo import _sha256
        io_path(target.parent).mkdir(parents=True, exist_ok=True)
        aside = io_path(Path(str(target) + COPY))
        if sha256 and self._linked(source, target.parent):
            check()
            remove(aside)
            try:
                os.link(io_path(source), aside)
                os.replace(aside, io_path(target))
                return True
            except OSError:
                pass                    # a disk without second names
        for _ in range(2):
            with io_path(source).open('rb') as reading, aside.open('ab' if sha256 else 'wb') as writing:
                at = writing.tell()     # a copy that was stopped goes on, and is compared as a whole
                if at > os.fstat(reading.fileno()).st_size:
                    writing.truncate(at := 0)
                reading.seek(at)
                while piece := reading.read(PIECE):
                    writing.write(piece)
                    tell(writing.tell())
                    check()
                writing.flush()
                os.fsync(writing.fileno())
                if hasattr(os, 'posix_fadvise'):
                    os.posix_fadvise(writing.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)        # what is compared is read from the disk
            if sha256 is None or _sha256(aside, check) == sha256:
                os.replace(aside, io_path(target))
                return True
            remove(aside)
        if _sha256(io_path(source), check) != sha256:
            return False
        from .beside_install import Stopped
        raise Stopped('write_failed', 'A file was not written as it is', folder=str(target.parent))

    def tidy(self):
        """Delete what is left of it in places that are not used any more. Not while a video is made or another program holds one of the
        files: then later (video_models.tidy). Never raises."""
        from .beside_places import of_another, unmade
        from .installation_cleanup import local_path
        from .model_shelf import _models_lent
        here, size = (str(self.root), self.part), 0
        try:
            for place in part_places.of(self.root, self.part)['left']:
                home, folder = Path(place['path'] if place else self.own), part_places.inside(place, self.part, self.own)
                if away := place and part_places.away(self.root, self.part, place):
                    if away['missing']:
                        part_places.cleared(self.root, self.part, place)
                    continue            # with its disk
                if os.path.isdir(io_path(folder)) and local_path(home, folder) and not (of_another(self.root, home) if place else _models_lent(self.root)):
                    with runtime_lock(self.root / LOCK, inherit=False), runtime_lock(self.root / 'engine.lock', inherit=False):
                        now = part_places.of(self.root, self.part)
                        if place in (now['at'], *now['to']):
                            continue
                        if any(part_places.same_folder(place, used, self.part, self.own) for used in (now['at'], *now['to'])):
                            part_places.cleared(self.root, self.part, place)        # the folder in use, by another name
                            continue
                        whole = self._whole(folder)
                        if not now.get('dropped') and not self._is_whole() and not set(whole) <= set(self._whole()):
                            continue        # the only ones so far
                        size = sum(_size(folder / name) for name in whole) + sum(_size(path) for row in self._named() for path in self._unfinished(folder, row))
                        self._movable(whole, folder)
                        self._clear(folder, whole)
                part_places.cleared(self.root, self.part, place)
                if place:
                    unmade(self.root, home)
            _stuck.pop(here, None)
        except BlockingIOError:
            pass                        # a video is made, or files of it are being brought: soon
        except ModelError:
            _stuck[here] = size
        except Exception as error:      # noqa: BLE001 - the model is used where it is now: this only takes room
            _stuck[here] = size
            logging.warning('[FreeVideo] The files of a video model were not deleted where they were before (%s)', type(error).__name__)

    def _clear(self, folder, whole):
        for name in whole:
            remove(io_path(folder / name))
        for row in self._named():
            self._forget(row, folder)
            begins = Path(row['file']).name
            try:
                beside = [path for path in io_path((folder / row['file']).parent).iterdir() if path.name.startswith(begins) and path.name.endswith(COPY)]
            except OSError:
                beside = []             # the folder is not there
            for path in beside:
                remove(path)
        remove(io_path(folder / RECEIPT))
        for path in sorted({folder, *((folder / row['file']).parent for row in self._named())}, key=lambda path: -len(path.parts)) + [folder.parent]:
            try:
                io_path(path).rmdir()
            except OSError:
                pass                    # something else is in it, or it is not there

    def _there(self, row, folder=None):
        """Bytes of this file that need not be fetched any more."""
        path = (folder or self.folder) / row['file']
        return min(row['bytes'], _size(path) or _size(_partial(path)) + sum(size for _, size, _ in download_parts.pieces(_partial(path))))

    def _right(self, row, check):
        """Whether the file is here and the published one. Another one under its name is set aside: until the right one is here if it was
        fetched, for good if it may be a person's own (failed_copies deletes only the former)."""
        from . import network
        from .lora_repo import _sha256
        path = io_path(self.folder / row['file'])
        if not path.is_file():
            return False
        stat = path.stat()
        if stat.st_size == row['bytes'] and _sha256(path, check) == row['sha256']:
            return True
        network.retain_partial(path, 'rejected' if self._fetched(row, stat) else 'set-aside')
        return False

    def _receive(self, whole, row):
        stat = io_path(self.folder / row['file']).stat()
        whole[row['file']] = [row['sha256'], stat.st_size, stat.st_mtime_ns]
        save(self.folder / RECEIPT, whole)

    def _bring_in(self, whole, check):
        """What the person has, here or in a folder named in Settings, is not fetched; a whole file makes its slices needless."""
        from . import model_reuse
        rows = [row for row in self.spec['files'] if row['file'] not in whole and not (
            row.get('slices') and all(piece['file'] in whole for piece in row['slices']))]
        model_reuse.bring_in([dict(row, target=str(self.folder / row['file'])) for row in rows if 'repo' in row], check)
        for row in self.spec['files']:
            if not row.get('slices') or row['file'] not in whole and not self._right(row, check):
                continue
            self._receive(whole, row)
            for piece in row['slices']:
                self._forget(piece)
                if whole.pop(piece['file'], None):
                    remove(io_path(self.folder / piece['file']))

    def _forget(self, row, folder=None):
        """Delete what was begun of a file, not the file."""
        partial = _partial((folder or self.folder) / row['file'])
        download_parts.forget(partial)
        for left in (partial, partial.with_name(partial.name + '.source.json')):
            remove(io_path(left))

    def _prepare(self, check, files):
        """The program of the model, its environment and part.json, which names the files it was set up with. The program of another
        version is replaced for the next video."""
        prepare = self.prepare
        if prepare is None:
            from .video_part_setup import prepare
        said = video_models.part(self.root, self.model)
        if said is None or said['version'] != self.spec['version'] or said['files'] != files:
            prepare(self.root, self.model, dict(self.spec, folder=str(self.folder), held=files), check)

    def failed(self, row_id, error):
        details = getattr(error, 'details', None) or {}
        reason, more = super().failed(row_id, error)
        return reason, dict(more, **{name: details[key] for name, key in (('need', 'needed_bytes'), ('free', 'free_bytes'), ('folder', 'folder')) if key in details})

    def begun(self, row_id):
        return [_begun(self.folder / row['file'], row, own=True) for row in self._named()]

    def remove(self, row_id):
        """Only what this pack wrote: a file whose record no longer fits it is a person's own and stays. While another program holds
        one of the files, which Windows does not delete then, all of them stay and the model is as it was."""
        from .video_part import PART
        away = video_models.away(self.root, self.model)
        if away and not away['missing']:
            raise ModelError('disk_away')
        if self.of_another():
            raise ModelError('elsewhere')
        PART.release_idle()             # it has the files open, which Windows does not delete then
        try:
            with runtime_lock(self.root / LOCK, inherit=False), runtime_lock(self.root / 'engine.lock', inherit=False):
                home, whole = video_models.folder(self.root, self.model), self._whole()
                self._movable(whole)
                remove(io_path(home / 'part.json'))
                part_places.stay(self.root, self.part)
                part_places.dropped(self.root, self.part)
                self._clear(self.folder, whole)
                if os.path.islink(home):
                    os.unlink(home)
                elif io_path(home).is_dir():
                    shutil.rmtree(io_path(home), ignore_errors=True)
        except BlockingIOError as error:
            raise ModelError('in_use') from error
        self.tidy()

    def _movable(self, names, folder=None):
        """To give a file its own name takes what deleting it takes, and changes nothing."""
        for path in (io_path((folder or self.folder) / name) for name in names):
            try:
                patiently(lambda: os.rename(path, path))
            except PermissionError as error:
                raise ModelError('in_use') from error


def providers(base, engine_root):
    if engine_root is None:
        return []
    found = []
    for model in video_models.rows():
        spec = catalogue(model['part']) if model['part'] else None
        if spec is not None:
            found.append(PartPack(base, engine_root, model, spec))
    return found


_missed = {}                # {installation: when nothing of its program came}


def bring_program(root, model, *, stopped=lambda: False, seconds=PROGRAM_SECONDS, pack=None):
    """The program this version of FreeVideo has for the model, fetched before a video is made where the one from before is still set up and
    nothing else is missing: an update brings no files of a model, and such a model works on without a word about it. A few MB, and only
    when a person wants a video. Returns whether it is set up now; where it does not come in time the video is made with the one that is there, and
    the next one goes on where this stopped."""
    from .beside_install import Stopped
    try:
        said, spec = video_models.part(root, model), pack.spec if pack else catalogue(model['part'])
        if said is None or spec is None or said['version'] == spec['version'] or said.get('refused') == spec['version'] or time.monotonic() - _missed.get(str(root), -NOT_AGAIN) < NOT_AGAIN:
            return False
        pack = pack or PartPack(video_models._models(root), root, model, spec)
        whole = pack._whole()
        left = [row for row in pack._wanted(whole) if row['file'] not in whole]
        if any(row['file'] != spec['program'] or row['bytes'] > PROGRAM_BYTES for row in left) or part_places.of(pack.root, pack.part)['to'] or pack.of_another():
            return False            # more than that: the person is asked for it where models are downloaded
    except (OSError, ValueError, KeyError):
        return False
    until, ended, came = time.monotonic() + seconds, threading.Event(), []
    there, moved = [], []       # bytes that are here, and when the last of them came

    def over():
        now = time.monotonic()
        return stopped() or now >= until or bool(moved) and now - moved[-1] >= STILL_SECONDS

    def check():
        if over():
            raise Stopped('stopped')

    def progress(done, total):
        if not there or done != there[-1]:          # not more: the first number counts the earlier file, which lies there still
            there.append(done)
            moved.append(time.monotonic())

    def fetch():
        try:
            pack.run(model['id'], progress, check)
            came.append(True)
        except Exception as error:      # noqa: BLE001 - the video is made all the same
            logging.info('[FreeVideo] The newer program of %s did not come: %s', model['label'], type(error).__name__)
        finally:
            ended.set()
    threading.Thread(target=fetch, name='freevideo-part-program', daemon=True).start()
    while not ended.wait(.1) and not over():        # a connection that hangs does not look by itself
        pass
    if came:
        return True
    if not stopped() and len(there) < 2:
        _missed[str(root)] = time.monotonic()
    return False
