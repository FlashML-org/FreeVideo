"""The model cache's manifest.json, which every generation reads first.

It is a pinned download, not something this computer can rebuild. When it is the
one file a prepared model lacks, it is fetched again and checked against the
shipped catalog; otherwise the error says what is missing.
"""
import json
import os
from pathlib import Path

from . import long_paths

MISSING = 'MODEL_MANIFEST_MISSING:'
NAME = 'manifest.json'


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
