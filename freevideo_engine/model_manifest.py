"""The model cache's manifest.json, which every generation reads first, and the other files of a prepared model.

They are pinned downloads, not something this computer can rebuild. Before a generation starts, a prepared model's
files are looked at by name and size only (incomplete(); no hashing): any that went missing or changed size is
downloaded again from the shipped catalog, checked against its SHA-256, and the same generation goes on (repair).
A run that still failed because a file or folder of the prepared model was not found (missing_in) has the missing
files downloaded again the same way and is made once more. Only when they cannot come back (no network, no room, a
stop) does the error say what is missing.
"""
import json
import logging
import ntpath
import os
from pathlib import Path
import re
import time

from . import long_paths

MISSING = 'MODEL_MANIFEST_MISSING:'
# The prepared model's files could not be downloaded again; the page shows the model-files card for it.
FILES_MISSING = 'MODEL_FILES_MISSING:'
NAME = 'manifest.json'
# Sampling tables shipped beside the weights: each request fetches the ones it uses (sampling_assets.prepare), and a
# table the engine no longer reads may have been removed on purpose (adaln_reclaim, superseded_tables).
TABLES = 'adaln-tables-'
# Room left free on the model's disk after the files come back.
RESERVE = 256 * 2**20
# A file or folder that was not found, as Python writes it (the error crosses from the worker process as text):
# FileNotFoundError's "[Errno 2] No such file or directory: '<path>'" and, on Windows, "[WinError 2] ..." (file) or
# "[WinError 3] ..." (a folder on the way). The path is Python's repr of it.
NOT_FOUND = re.compile(r"""\[(?:Errno 2|WinError [23])\][^\n'"]*?: (?P<quote>['"])(?P<path>[^\n]+?)(?P=quote)""")


def prepared_files(cache):
    """The catalog's files for `cache` when it is a prepared model's folder, else None.

    A model beside the installation's own may be saved on another disk (beside_places). It counts while the note of its
    folder is there: without that disk its path can lie on the system's, where nothing is to be downloaded."""
    from . import beside_places, prepared_model
    value = prepared_model.catalog()
    folders = Path(cache).resolve()
    found = [os.path.normcase(part) for part in folders.parts]
    for variant in value['variants'].values():
        revision = variant.get('revision', value['revision'])
        folder = [prepared_model.folder_name(value, variant), *variant['cache_prefix'].split('/')]
        if found[-len(folder):] == [os.path.normcase(part) for part in folder] and (
                found[-len(folder) - 1] == 'prepared'
                or variant.get('beside') and long_paths.io_path(folders.parents[len(folder) - 1] / beside_places.OWNER).is_file()):
            prefix = variant['cache_prefix'] + '/'
            return {row['file'][len(prefix):]: dict(row, repo=variant.get('repo', value['repo']), revision=revision, prepared=True,
                                                     official_only=bool(value.get('private')))
                    for row in variant['files'] if row['file'].startswith(prefix)}
    return None


def _missing(cache, why):
    return ValueError('%s The model file manifest.json is missing from %s. %s' % (MISSING, cache, why))


def incomplete(cache):
    """{name: catalog row} of the prepared model's files that are missing from `cache` or have another size; by
    name and size only, nothing is hashed. None for a folder FreeVideo did not download (a locally converted or
    reused cache): nothing there is fetched. Looked at before each generation, and again after a run that failed on a
    missing file of the model (repair)."""
    files = prepared_files(cache)
    if files is None:
        return None
    from .adaln_assets import asset_path
    from .model_folder import held, noted
    found = {}
    try:
        known = noted(cache)        # OSError: cannot be looked at now, which is no reason to fetch the whole model
    except ValueError:
        known = None                # damaged: the whole files have to come back
    for name, row in files.items():
        if name.startswith(TABLES):
            continue
        if known and held(cache, name, known):
            continue        # read from two others on purpose; were one of them gone or cut, the whole file comes back and is used
        try:
            path = long_paths.io_path(asset_path(cache, name, look=True))  # a deep install passes Windows' 259 characters
            present = path.is_file() and path.stat().st_size == row['bytes']
        except OSError:
            present = False
        if not present:
            found[name] = row
    return found


def damaged(cache, *, progress=None, interrupted=None):
    """{name: catalog row} of the prepared model's files that are there with the right size and other contents, the
    sampling tables among them. Reads every file whole, so it is only for a run whose calculation went wrong
    (finite_steps). None for a folder FreeVideo did not download.

    progress(done_bytes, total_bytes); interrupted() raises to stop, and its exception is raised as it is."""
    files = prepared_files(cache)
    if files is None:
        return None
    from . import network
    from .adaln_assets import asset_path
    present = {}
    for name, row in files.items():
        try:
            path = long_paths.io_path(asset_path(cache, name))
            if path.is_file() and path.stat().st_size == row['bytes']:
                present[name] = path
        except OSError:
            continue   # incomplete() finds it
    total, before, found = sum(files[name]['bytes'] for name in present), 0, {}

    def moved(done, _size):
        if interrupted:
            interrupted()
        if progress:
            progress(before + done, total)
    for name, path in sorted(present.items()):
        try:
            whole = network.hash_file(path, progress=moved) == files[name]['sha256']
        except OSError:
            whole = False   # the disk could not give it back
        if not whole:
            found[name] = files[name]
        before += files[name]['bytes']
    return found


def _plain(path, flavor):
    """`path` as written in an error, comparable: Windows' long-path prefix gone, separators and case as the
    system compares them."""
    path = path.strip()
    if flavor is ntpath:
        if path.startswith('\\\\?\\UNC\\'):
            path = '\\\\' + path[8:]
        elif path.startswith('\\\\?\\'):
            path = path[4:]
    return flavor.normcase(flavor.normpath(path))


def missing_in(cache, text, flavor=None):
    """Whether a failed run's error text says that a file or folder inside the model folder `cache` was not found:
    a FileNotFoundError naming a path there, or the manifest's own MISSING error (raised for this folder only).
    Pure text; nothing on disk is read."""
    if not cache or not isinstance(text, str):
        return False
    if MISSING in text:
        return True
    flavor = flavor or os.path
    folders = {_plain(str(cache), flavor)}
    if flavor is os.path:
        try:
            folders.add(_plain(str(Path(cache).resolve()), flavor))
        except (OSError, RuntimeError):
            pass
    for found in NOT_FOUND.finditer(text):
        path = found.group('path')
        # repr() doubles a backslash; a Windows path comes back as written.
        path = _plain(path.replace('\\\\', '\\') if flavor is ntpath else path, flavor)
        if any(path == folder or path.startswith(folder.rstrip(flavor.sep) + flavor.sep) for folder in folders):
            return True
    return False


def repair(cache, *, progress=None, interrupted=None, root=None, environ=None, missing=None):
    """Download again the files incomplete() names, into `cache` only, each checked against its catalog SHA-256,
    from the sources the installation ranked (the same plan, settings and order as every model download).

    progress(done_bytes, total_bytes, bytes_per_second) follows the bytes of all of them; interrupted() raises to
    stop, and its exception is raised as it is (partial bytes stay for the next time). Returns dict(files,
    downloaded_bytes, seconds); nothing to do returns zeros. Raises ValueError starting with FILES_MISSING when the
    files cannot all come back (no room, no source); a file kept at another size is set aside, never deleted here."""
    cache = Path(cache)
    if missing is None:
        missing = incomplete(cache)
    if not missing:
        return dict(files=0, downloaded_bytes=0, seconds=0.)
    from . import disk_space, network
    from .adaln_assets import _download_plan, asset_path
    from .prepared_model import token
    started = time.monotonic()
    names = sorted(missing)
    total = sum(missing[name]['bytes'] for name in names)

    def failed(why):
        return ValueError('%s Model files are missing or incomplete in %s: %d, for example %s. %s'
                          % (FILES_MISSING, cache, len(names), names[0], why))
    stopped = [False]

    def check():
        if interrupted:
            try:
                interrupted()
            except BaseException:
                stopped[0] = True
                raise
    check()
    try:
        free = disk_space.free_bytes(cache)   # the nearest folder that exists: the whole model folder may be gone
    except OSError:
        free = None
    no_room = 'Not enough disk space to download them again: %.0f MiB needed, %.0f MiB free.'
    if free is not None and free < total + RESERVE:
        raise failed(no_room % ((total + RESERVE) / 2**20, free / 2**20))
    # Sources ranked at setup, with the current download settings and fallback (as sampling_assets.prepare).
    plan = _download_plan(root)
    plan.update(quiet=True, resource_check=check)
    secret = token(environ)
    # As provision.model_headers: the user's own endpoint and the official Hub get the token, public mirrors never.
    headers = lambda source: ['Authorization: Bearer ' + secret] if secret and source in ('official', 'user') else []
    before = [0]

    def moved(done, size, speed, **_):
        check()
        if progress:
            progress(before[0] + min(done, size or done), total, speed or 0.)
    if progress:
        progress(0, total, 0.)
    for name in names:
        row = missing[name]
        try:
            path = long_paths.io_path(asset_path(cache, name))
            if path.is_symlink() or path.exists() and not path.is_file():
                raise failed('%s is not a regular file, so it was left as it is.' % name)
            if path.exists():
                # Another size than the catalog's: kept beside it, as a download that failed its check is.
                network.retain_partial(path, 'set-aside')
            network.download(network.model_urls(plan, row, environ), path, row['sha256'], moved,
                             network=plan, keep_going=network.REQUEST_WAITS, size=row['bytes'], category=network.model_family(row), headers_for=headers,
                             keep_partial=True, stall_seconds=30, slow_seconds=15, low_speed_limit=1024)
        except Exception as error:
            if stopped[0] or str(error).startswith(FILES_MISSING):
                raise
            if disk_space.ran_out(error):       # something else filled it meanwhile
                raise failed(no_room % ((total - before[0] + RESERVE) / 2**20, disk_space.free_bytes(cache) / 2**20)) from error
            raise failed('They could not be downloaded again: ' + str(error)[:300]) from error
        before[0] += row['bytes']
        if progress:
            progress(before[0], total, 0.)
    seconds = time.monotonic() - started
    logging.info('[FreeVideo] Downloaded %d missing model files again (%d bytes, %.1f s).', len(names), total, seconds)
    return dict(files=len(names), downloaded_bytes=total, seconds=seconds)


def restore(cache, missing=None):
    """Download again the files of a prepared model that are missing or have another size, the manifest among them
    when it is gone. Raises MISSING with the reason when they cannot all come back."""
    cache = Path(cache)
    if missing is None:
        missing = incomplete(cache)
    if missing is None:
        raise _missing(cache, 'This is not a model folder FreeVideo downloaded; '
                              'repairing the installation downloads the prepared model.')
    if not missing:
        return
    total = sum(row['bytes'] for row in missing.values())
    first = NAME if NAME in missing else sorted(missing)[0]

    def progress(done, size, speed):
        print(json.dumps(dict(event='model_file_restore', file=first, files=len(missing), done_bytes=done,
                              total_bytes=total, bytes_per_second=speed)), flush=True)
    try:
        repair(cache, progress=progress, missing=missing)
    except ValueError as error:
        if not str(error).startswith(FILES_MISSING):
            raise
        if NAME not in missing:
            raise   # the manifest is there: the same card, without saying it is missing
        raise _missing(cache, str(error)[len(FILES_MISSING) + 1:][:500]) from error


def _path(cache):
    return long_paths.io_path(Path(cache) / NAME)


def ensure(cache):
    """Download again whatever a prepared model's folder lacks (incomplete(): names and sizes, no hashing); any other
    folder is reported where it is read."""
    try:
        missing = incomplete(cache)
    except (OSError, ValueError, KeyError, TypeError):
        if _path(cache).is_file():
            return   # cannot look: the run reads what is there, as before
        raise
    if missing:
        restore(cache, missing)


def read(cache):
    if not _path(cache).is_file():
        restore(cache)
    return json.loads(_path(cache).read_text(encoding='utf-8'))
