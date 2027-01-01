"""The download of a video model that runs in a process of its own (video_models rows with a `part`), one row of the model table each.

video_parts/<part>.json, the catalogue: {version, repo, revision, modelscope: {repo, revision}, files: [{file, bytes, sha256,
remote_file}]}, and what video_part_setup reads. `file` is the path below the model's weights folder, `remote_file` that in the
repository where it is another; a row may name a repository of its own. The links are the ones network.model_urls makes of such a row,
so the source and proxy a person chose hold here too. A file too large for the sites has `slices`, rows like the others, one after the
other the file itself. They stay as they are, as the model's program reads them where the whole file is not there: putting them together
would write all of it once more. A person's own whole file counts as well. A model without a catalogue, or whose files are not
published yet (`revision` null), has no row.

A file has its name only when it is whole and its SHA-256 is right; one that was begun goes on where it stopped. Then prepare()
sets the model's program up (video_part_setup), and part.json, written last, is what makes the model installed."""
import json
import os
from pathlib import Path
import shutil

from . import download_parts, video_models
from .locking import runtime_lock
from .long_paths import io_path
from .model_providers import _begun
from .model_store import ModelError, Provider
from .monitoring import save
from .shared_file import patiently, remove

RECEIPT, LOCK = 'weights.json', 'video-part-download.lock'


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


class PartPack(Provider):
    video_model = True

    def __init__(self, base, engine_root, model, spec, fetch=None, prepare=None):
        self.kind, self.model, self.spec = model['id'], model, spec
        self.root, self.folder = Path(engine_root), video_models.weights(base, model)
        self.fetch, self.prepare = fetch, prepare

    def _whole(self):
        """{file: (bytes, time)} of the files whose hash was found right, while they are as they were then."""
        said, found = self._said(), {}
        for row in self._named():
            try:
                stat = io_path(self.folder / row['file']).stat()
            except OSError:
                continue
            if said.get(row['file']) == [row['sha256'], stat.st_size, stat.st_mtime_ns]:
                found[row['file']] = said[row['file']]
        return found

    def _said(self):
        try:
            said = json.loads(io_path(self.folder / RECEIPT).read_text(encoding='utf-8'))
            return said if isinstance(said, dict) else {}
        except (OSError, ValueError):
            return {}

    def _fetched(self, row, stat):
        """Whether the file under this name was fetched here: a slice, or one that is as it was when it was fetched, for an earlier
        version. Any other may be a person's own."""
        return any(row in one.get('slices', ()) for one in self.spec['files']) or (self._said().get(row['file']) or [None])[1:] == [stat.st_size, stat.st_mtime_ns]

    def _named(self):
        return [one for row in self.spec['files'] for one in (row, *row.get('slices', ()))]

    def _wanted(self, whole):
        """The rows that make the model: a file in slices is there as the whole file or as all of them."""
        return [one for row in self.spec['files'] for one in ([row] if row['file'] in whole or not row.get('slices') else row['slices'])]

    def rows(self):
        whole, total = self._whole(), sum(row['bytes'] for row in self.spec['files'])
        have = sum(row['bytes'] if row['file'] in whole else self._there(row) for row in self._wanted(whole))
        said = video_models.part(self.root, self.model)
        ready = all(row['file'] in whole for row in self._wanted(whole)) and said is not None and said['version'] == self.spec['version']
        return [dict(id=self.model['id'], kind=self.kind, bytes=total, have_bytes=total if ready else min(have, total - 1), unsupported=self.unsupported(), needs=[], ready=ready)]

    def unsupported(self):
        try:
            backend = json.loads((self.root / 'machine.json').read_text(encoding='utf-8')).get('device_backend')
        except (OSError, ValueError):
            backend = None
        return 'unsupported' if backend == 'mps' else None

    def run(self, row_id, progress, check):
        from . import network
        from .beside_install import SMALL_RESERVE, NotEnoughDisk, Stopped
        from .disk_space import free_bytes
        from .image_gen.image_pack import _download_plan, _transfer
        try:
            with runtime_lock(self.root / LOCK, inherit=False):         # not setup.lock: this takes hours, and an update may come in between
                whole = self._whole()
                total = sum(row['bytes'] for row in self.spec['files'])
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

    def _there(self, row):
        """Bytes of this file that need not be fetched any more."""
        path = self.folder / row['file']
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

    def _forget(self, row):
        """Delete what was begun of a file, not the file."""
        partial = _partial(self.folder / row['file'])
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
        PART.release_idle()             # it has the files open, which Windows does not delete then
        try:
            with runtime_lock(self.root / LOCK, inherit=False), runtime_lock(self.root / 'engine.lock', inherit=False):
                home, whole = video_models.folder(self.root, self.model), self._whole()
                self._movable(whole)
                remove(io_path(home / 'part.json'))
                for name in whole:
                    remove(io_path(self.folder / name))
                for row in self._named():
                    self._forget(row)
                remove(io_path(self.folder / RECEIPT))
                if os.path.islink(home):
                    os.unlink(home)
                elif io_path(home).is_dir():
                    shutil.rmtree(io_path(home), ignore_errors=True)
        except BlockingIOError as error:
            raise ModelError('in_use') from error

    def _movable(self, names):
        """To give a file its own name takes what deleting it takes, and changes nothing."""
        for path in (io_path(self.folder / name) for name in names):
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
