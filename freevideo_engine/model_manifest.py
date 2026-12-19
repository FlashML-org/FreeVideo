"""The model cache's manifest.json, which every generation reads first, and the other files of a prepared model.

They are pinned downloads, not something this computer can rebuild. When the manifest is the one file a prepared
model lacks, it is fetched again and checked against the shipped catalog. Nothing else is looked at before a
generation: only when a run failed because a file or folder of the prepared model was not found (missing_in) are the
model's missing files downloaded again (repair), each checked against its SHA-256, and the run made once more.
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
    """The catalog's files for `cache` when it is a prepared model's folder, else None."""
    from . import prepared_model
    value = prepared_model.catalog()
    found = [os.path.normcase(part) for part in Path(cache).resolve().parts]
    for variant in value['variants'].values():
        revision = variant.get('revision', value['revision'])
        folder = ['prepared', 'edge-' + revision[:16], *variant['cache_prefix'].split('/')]
        if found[-len(folder):] == [os.path.normcase(part) for part in folder]:
            prefix = variant['cache_prefix'] + '/'
            return {row['file'][len(prefix):]: dict(row, repo=value['repo'], revision=revision, prepared=True,
                                                     official_only=bool(value.get('private')))
                    for row in variant['files'] if row['file'].startswith(prefix)}
    return None


def _missing(cache, why):
    return ValueError('%s The model file manifest.json is missing from %s. %s' % (MISSING, cache, why))


def restore(cache):
    """Download the manifest of a prepared model that lacks only that file."""
    cache = Path(cache)
    files = prepared_files(cache)
    if files is None:
        raise _missing(cache, 'This is not a model folder FreeVideo downloaded; '
                              'repairing the installation downloads the prepared model.')
    row = files.pop(NAME)
    from .adaln_assets import asset_path
    incomplete = []
    for name, other in files.items():
        path = long_paths.io_path(asset_path(cache, name))  # a deep install passes Windows' 259 characters
        if not path.is_file() or path.stat().st_size != other['bytes']:
            incomplete.append(name)
    if incomplete:
        raise _missing(cache, '%d more model files are missing or incomplete, for example %s.'
                       % (len(incomplete), incomplete[0]))
    from . import network
    from .adaln_assets import _download_plan
    from .provision import model_headers

    def progress(done, size, speed, **_):
        print(json.dumps(dict(event='model_file_restore', file=NAME, done_bytes=done, total_bytes=row['bytes'],
                              bytes_per_second=speed)), flush=True)
    progress(0, row['bytes'], 0.)
    try:
        plan = _download_plan()
        network.download(network.model_urls(plan, row), long_paths.io_path(asset_path(cache, NAME)),
                         row['sha256'], progress,
                         network=plan, size=row['bytes'], category='models', headers_for=model_headers,
                         keep_partial=True, stall_seconds=30, slow_seconds=15, low_speed_limit=1024)
    except Exception as error:
        raise _missing(cache, 'It could not be downloaded again: ' + str(error)[:300]) from error
    progress(row['bytes'], row['bytes'], 0.)


def incomplete(cache):
    """{name: catalog row} of the prepared model's files that are missing from `cache` or have another size; by
    name and size only, nothing is hashed. None for a folder FreeVideo did not download (a locally converted or
    reused cache): nothing there is fetched. Only a failed run calls it (repair), never a generation that works."""
    files = prepared_files(cache)
    if files is None:
        return None
    from .adaln_assets import asset_path
    found = {}
    for name, row in files.items():
        if name.startswith(TABLES):
            continue
        try:
            path = long_paths.io_path(asset_path(cache, name))  # a deep install passes Windows' 259 characters
            present = path.is_file() and path.stat().st_size == row['bytes']
        except OSError:
            present = False
        if not present:
            found[name] = row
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
    if free is not None and free < total + RESERVE:
        raise failed('Not enough disk space to download them again: %.0f MiB needed, %.0f MiB free.'
                     % ((total + RESERVE) / 2**20, free / 2**20))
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
                             network=plan, size=row['bytes'], category=network.model_family(row), headers_for=headers,
                             keep_partial=True, stall_seconds=30, slow_seconds=15, low_speed_limit=1024)
        except Exception as error:
            if stopped[0] or str(error).startswith(FILES_MISSING):
                raise
            raise failed('They could not be downloaded again: ' + str(error)[:300]) from error
        before[0] += row['bytes']
        if progress:
            progress(before[0], total, 0.)
    seconds = time.monotonic() - started
    logging.info('[FreeVideo] Downloaded %d missing model files again (%d bytes, %.1f s).', len(names), total, seconds)
    return dict(files=len(names), downloaded_bytes=total, seconds=seconds)


def _path(cache):
    return long_paths.io_path(Path(cache) / NAME)


def ensure(cache):
    """Fetch a prepared model's missing manifest; any other folder is reported where it is read."""
    if not _path(cache).is_file() and prepared_files(cache) is not None:
        restore(cache)


def read(cache):
    if not _path(cache).is_file():
        restore(cache)
    return json.loads(_path(cache).read_text(encoding='utf-8'))
