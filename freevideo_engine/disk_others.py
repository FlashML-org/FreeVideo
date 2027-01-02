"""What takes room in an installation besides its models, a line each with a key to clean it (model_shelf puts them on its list).

Nothing here is needed for making videos: what is wanted again is fetched or computed again. Works, uploads, a person's own
models and LoRAs are no part of it. A line that cannot be told to be ours says where it is and has no key.
"""
import json
import logging
import os
from pathlib import Path
import re
import shutil
import stat
import time

from .long_paths import io_path, plain

REPLACED = re.compile(r'.+\.(replaced-\d{8}(-\d+)?|set-aside-\d{15,20})')       # model_repair.replacement, image_pack; network.retain_partial
GOING = '.removing'
COPYING = re.compile(r'model-copy-[a-z0-9_]{8}\.copying')        # offline_packages.place_model
DAY = 86400


class Left:
    """`why`: it cannot be cleaned; `place`: then where it is. `waits`: only while no video is made. `again`: what is downloaded
    when it is wanted again."""

    def __init__(self, identity, size, clean, *, kind='other', why=None, place=None, waits=False, again=0):
        self.id, self.bytes, self.clean, self.kind, self.why, self.place, self.waits, self.again = identity, size, clean, kind, why, place, waits, again


def found(root):
    """[Left]; what cannot be read now is left out."""
    root, rows = Path(root), []
    for look in (_downloads, _compiled, _decoder, _sources, _replaced, _versions):
        try:
            rows += [row for row in look(root) if row.bytes]
        except Exception as error:          # noqa: BLE001 - the others are listed all the same
            logging.warning('[FreeVideo] What is left over could not be read (%s: %s).', look.__name__, type(error).__name__)
    return rows


def _regular(path):
    try:
        info = os.lstat(io_path(path))
    except OSError:
        return None
    return info if stat.S_ISREG(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & 0x400 else None


def _unlink(paths):
    """Each of them; the first error is told once the others are gone."""
    first = None
    for path in paths:
        try:
            io_path(path).unlink(missing_ok=True)
        except OSError as error:
            first = first or error
    if first is not None:
        raise first


def _downloads(root):
    """Packages that are installed by now."""
    from . import installation_cleanup
    plan = installation_cleanup.scan(root)

    def clean():
        said = installation_cleanup.clean(plan)
        if said.get('in_use'):
            raise PermissionError(13, 'in use')
    yield Left('downloads', plan['bytes'], clean, kind='downloads', waits=True)


def _compiled(root):
    """Kernels compiled for this card. The next video compiles what it needs, once."""
    from .beside_install import no_video
    from .installation_cleanup import local_path
    from .version_cleanup import tree_bytes
    cache = root / 'kernel-cache'
    if not local_path(root, cache) or not cache.is_dir():
        return
    folders = [folder for folder in cache.iterdir() if folder.is_dir() and local_path(root, folder)]

    def clean():
        with no_video(root):
            _away(folders)
    yield Left('compiled', sum(map(tree_bytes, folders)), clean, kind='compiled', waits=True)


def _away(folders):
    for folder in folders:
        aside = folder if folder.name.endswith(GOING) else folder.with_name(folder.name + GOING)
        if aside != folder:
            shutil.rmtree(aside, ignore_errors=True)
            folder.rename(aside)            # half a kernel is an error; none is compiled again
            folder.mkdir()
        shutil.rmtree(aside, ignore_errors=True)


def _published_decoder(root):
    """([(file, its row, the smaller file made of it, the row of that)], whether they lie in the installation's own folder: none
    of the folders on the way to them leads elsewhere, to a person's own library, as setup asks before it deletes)."""
    from . import vae_files
    from .installation_cleanup import local_path
    from .storage import checked_real_path, resolved
    machine = json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8'))
    if not machine.get('model_root'):
        return [], False
    models = Path(machine['model_root'])
    rows = json.loads((Path(__file__).parent / 'model_files.json').read_text(encoding='utf-8'))
    there = [(models / row['file'], row, models / new['file'], new) for row, new in vae_files._pairs(rows)
             if vae_files._there(models, new) and vae_files._there(models, row) and _regular(models / row['file'])]
    ours = bool(there) and resolved(checked_real_path(models)).is_relative_to(resolved(checked_real_path(root)) / 'models')
    return there, ours and all(local_path(root, path) for path, *_ in there)


def _read_by_others(root):
    """Whether another installation that was opened here is set to read this one's model files. One that cannot be asked now may be."""
    from .other_installations import opened
    try:
        others = opened(strict=True)
    except (OSError, RuntimeError, ValueError):
        return True
    for other in others:
        try:
            if not io_path(other).samefile(io_path(root)) and io_path(json.loads(io_path(Path(other) / 'machine.json').read_text(
                    encoding='utf-8'))['model_root']).resolve().is_relative_to(io_path(root / 'models').resolve()):
                return True
        except (FileNotFoundError, NotADirectoryError, KeyError):
            continue        # gone, or not set up
        except (OSError, ValueError, TypeError):
            return True
    return False


def tidy_decoder(root, known=None, *, stand_aside=None, now=None):
    """Delete what _decoder lists by itself: each file only where both it and the smaller one made of it are what was published,
    byte for byte, have been here for a day, and nobody else has them. `known`: what this found out before of files that stay, so
    that gigabytes are not read again at each start; the answer is what to give it next time. `stand_aside()` is called all along
    the reading, and returns when the disk is free."""
    from .failed_copies import here_since
    from .locking import runtime_lock
    from .network import hash_file
    from .storage import managed_model
    root, now, known, kept = Path(root), time.time() if now is None else now, dict(known or {}), {}
    pairs, ours = _published_decoder(root)
    if not ours or _read_by_others(root):
        return known

    def look(path):
        info = _regular(path)
        return None if info is None or not managed_model(root, path) or now - here_since(info) < DAY else [info.st_size, info.st_mtime_ns]

    def published(path, row, seen):
        if known.get(path.name) == seen:
            kept[path.name] = seen
            return False
        # The smaller one is read for every video: what the system keeps of it in memory stays there.
        if hash_file(io_path(path), discard_cache='superseded_by' in row, progress=(lambda done, total: stand_aside()) if stand_aside else None) == row['sha256']:
            return True
        kept[path.name] = seen
        return False
    for path, row, small, new in pairs:
        before = look(path), look(small)
        if None not in before and known.get(path.name) == before[0]:
            kept[path.name] = before[0]         # it stays whatever the smaller one is
            continue
        if None in before or not published(small, new, before[1]) or not published(path, row, before[0]):
            continue
        with runtime_lock(root / 'setup.lock', inherit=False):          # BlockingIOError: an installation goes on; the next start
            if (look(path), look(small)) == before:
                io_path(path).unlink()
    return kept


def tidy_copies(root, folders=None, *, after=DAY, now=None):
    """Delete what the copying of a model from an offline package left where the computer went off in the middle of it: nothing
    goes on from such a part, the next import copies the file anew. Only by the name such a copy has, in this installation's own
    folders and not through a link, and not written to for `after` seconds. `folders`: to look in those alone."""
    from .failed_copies import here_since
    from .installation_cleanup import local_path
    root, now, freed = Path(root), time.time() if now is None else now, 0
    def unwanted(path):
        info = _regular(path)
        return info if info is not None and info.st_nlink == 1 and now - here_since(info) >= after and local_path(root, path) else None
    if folders is None:
        folders = [folder for name in ('models', 'prepared') if local_path(root, root / name) for folder, _, _ in os.walk(io_path(root / name))]
    for folder in folders:
        try:
            names = [name for name in os.listdir(io_path(folder)) if COPYING.fullmatch(name)]
        except OSError:
            continue
        for path in (Path(folder) / name for name in names):
            try:
                if (info := unwanted(path)) is not None:
                    io_path(path).unlink()
                    freed += info.st_size
            except OSError:
                continue        # held by another program: the next start
    return freed


def _decoder(root):
    """The video decoder as it was published, beside the smaller files made of it (vae_files), which are what is read. Setup
    deletes them, but not where they were moved, touched or linked since, or lie in a folder of the person's own."""
    from .network import hash_file
    pairs, ours = _published_decoder(root)
    old = [(path, row) for path, row, _, _ in pairs]
    if not old:
        return

    def clean():
        for path, row in old:
            if hash_file(path, discard_cache=True) != row['sha256']:
                raise Foreign(path)
            io_path(path).unlink(missing_ok=True)
    size = sum(row['bytes'] for _, row in old)
    linked = all(_regular(path).st_nlink > 1 for path, _ in old)
    yield Left('decoder', size, clean, why='linked' if ours and linked else None if ours else 'elsewhere', place=None if ours else plain(old[0][0].parent.resolve()))


def _sources(root):
    """The large files that sampling tables were computed from for a number of steps that has no published table (adaln_assets).
    What was computed stays."""
    from . import adaln_assets, adaln_reclaim, beside_install
    machine, spec = json.loads(io_path(root / 'machine.json').read_text(encoding='utf-8')), beside_install.catalog()
    size, looked = 0, []
    for cache in {*(Path(own) for own in (machine.get('cache'),) if own), *(beside_install.whole_folder(root, spec, name, 'base') / about['cache'] for name, about in spec['models'].items())}:
        try:
            manifest = adaln_reclaim._json(cache / 'manifest.json', 64 * 1024 * 1024)
            if manifest.get('format') not in adaln_assets.SLIM_FORMATS or adaln_reclaim.modulation_variants(cache):
                continue            # a part of the model, or shared with weights that a LoRA was put into
            listed = adaln_reclaim._source_paths(cache, manifest)
        except (OSError, ValueError):
            continue
        there = [(row, path) for row, path in listed or () if (info := adaln_reclaim._regular(path)) is not None and info.st_size == row['bytes']
                 and info.st_nlink == 1 and adaln_reclaim._contained(cache, path)]
        size += sum(row['bytes'] for row, _ in there)
        looked.append((cache, listed, there))

    def clean():
        with beside_install.no_video(root):
            for cache, listed, there in looked:
                _unlink([path for _, path in there])
                adaln_reclaim._remove_sidecars(cache, listed or ())
                try:
                    (io_path(cache) / adaln_reclaim.SOURCES).rmdir()
                except OSError:
                    pass            # something else is in it, which stays
    yield Left('sources', size, clean, waits=True, again=size)


def _replaced(root):
    """Model files that a repair or a download put aside under another name, as they were not what was published: perhaps a person's own."""
    from .installation_cleanup import local_path
    paths = []
    for place in ('models', 'prepared', 'FreeVideo-files/models'):
        if not (root / place).is_dir() or not local_path(root, root / place):
            continue
        for folder, folders, files in os.walk(root / place):
            folders[:] = [name for name in folders if local_path(root, Path(folder) / name)]
            paths += [Path(folder) / name for name in files if REPLACED.fullmatch(name) and _regular(Path(folder) / name)]
    yield Left('replaced', sum(_regular(path).st_size for path in paths), lambda: _unlink(paths))


def _versions(root):
    """The programs of earlier versions that can be gone back to: each can be downloaded again, and only those that can go."""
    from . import update_rollback, version_cleanup
    from .desktop_runtime import launcher_root
    home = Path(launcher_root())
    rows = update_rollback.entries(home)
    now = next((row for row in rows if row['revision'] == update_rollback._last(home)), None)
    if now is None:
        return
    keep = {Path(row['exe']).parent for row in (now, *(row for row in rows if not isinstance((row.get('candidate') or {}).get('asset'), dict)))}
    folders = {folder: row for row in rows if (folder := Path(row['exe']).parent) not in keep and version_cleanup.DIGEST.fullmatch(folder.name)
               and folder.parent.name == 'updates' and version_cleanup.local_path(home, folder) and io_path(folder).is_dir()}

    def clean():
        running = version_cleanup.references()
        for folder in folders:
            version_cleanup.remove(folder, home, running)
        update_rollback.settle(home)
        if any(io_path(folder).exists() for folder in folders):
            raise PermissionError(13, 'in use')
    size = sum(version_cleanup.tree_bytes(io_path(folder)) for folder in folders)
    yield Left('versions', size, clean, kind='versions', again=sum((row['candidate']['asset'].get('bytes') or 0) for row in folders.values()))


class Foreign(Exception):
    """A file that is not what was published: perhaps a person's own."""
    reason = 'changed'
