"""Use models the user already has in a folder of their own.

`scan` looks for the files of every model that is not installed yet, by content, in each folder; it changes nothing.
`apply` then links (same disk) or copies each match into place, checks it again, and marks the model as reused so the
page never offers to delete it: the files in the user's folder are never changed or removed.
`bring_in` does the same for the files a download is about to fetch, one by one.
"""
import os
from pathlib import Path

from . import local_models


def _wanted(store):
    """Row id -> its file specs, for every model that is not installed and says what it is made of."""
    wanted = {}
    for row in store.table()['models']:
        if row['state'] == 'ready' or row['state'] in ('queued', 'downloading', 'checking'):
            continue
        files = store.providers[row['kind']].files(row['id'])
        if files:
            wanted[row['id']] = files
    return wanted


def scan(store, folders, callback=None):
    """For each folder: how many files of missing models it holds, and for which models. A folder that cannot be read
    says why instead of stopping the others."""
    wanted = _wanted(store)
    specs = [dict(spec, row_id=row_id) for row_id, files in wanted.items() for spec in files]
    answer = []
    for folder in folders:
        try:
            found = local_models.scan(folder, specs, callback=callback)
        except local_models.CrowdedFolder as error:
            answer.append(dict(folder=str(folder), state='crowded', found=0, models=[], reason=str(error)))
            continue
        except (OSError, ValueError) as error:
            answer.append(dict(folder=str(folder), state='failed', found=0, models=[], reason=str(error)))
            continue
        by_key = {local_models.key(spec): spec for spec in specs}
        models = {}
        for name, record in found['matches'].items():
            spec = by_key.get(name)
            if spec:
                models.setdefault(spec['row_id'], []).append(dict(file=spec['file'], source=record['source'],
                                                                    bytes=record['bytes'], record=record))
        whole = [row_id for row_id, files in wanted.items() if len(models.get(row_id, ())) == len(files)]
        answer.append(dict(folder=str(folder), state='done', found=len(whole), reused_bytes=found['reused_bytes'],
                           models=[dict(id=i, sources=[m['source'] for m in models[i]]) for i in whole],
                           _matches={i: models[i] for i in whole}))
    return answer


def apply(store, folders, callback=None):
    """Bring in every model a folder holds completely. Returns the ids brought in, and those that failed with why."""
    wanted = _wanted(store)
    taken, failed = [], {}
    for entry in scan(store, folders, callback):
        for row_id, matches in entry.get('_matches', {}).items():
            if row_id in taken:
                continue
            try:
                ours = True
                for match in matches:
                    spec = next(s for s in wanted[row_id] if s['file'] == match['file'])
                    target = Path(spec['target'])
                    record = dict(match['record'], method='hardlink' if local_models.can_link(
                        match['source'], target.parent if target.parent.exists() else _existing(target)) else 'copy')
                    if target.exists():
                        ours = False    # a file that was already there may be ours: the row is then not wholly the user's
                        continue
                    local_models.import_file(spec, target, record, callback=callback)
                if ours:
                    store.mark_reused(row_id, [m['source'] for m in matches])
                taken.append(row_id)
            except (OSError, ValueError) as error:
                failed[row_id] = str(error)
    return dict(taken=taken, failed=failed)


def bring_in(rows, check=None, report=None, beside=None):
    """Before a download: the files among `rows` (repo, file, bytes, sha256, target) the user already has, linked (same disk)
    or copied into place, each checked by its content. Looked for by name in `beside` (the model's own folder: a file is
    often put there without its subfolder), then by content in the folders saved in Settings. Nothing that is already at
    a target is touched, and the user's own files stay as they are. Returns the names brought in; what cannot be read or
    does not match is left to the download. `report(done, total)` hears how far the file being read is."""
    from . import model_batches
    from .launcher_settings import saved_model_libraries
    from .long_paths import io_path
    from .model_store import ModelError
    check = check or (lambda: None)
    wanted = {local_models.key(row): row for row in rows if not os.path.lexists(io_path(row['target']))}
    brought = set()

    def told(value):
        check()
        if report and value.get('phase') in ('verify', 'copy'):
            report(value['done_bytes'], value['total_bytes'])

    def take(name, source, fingerprint):
        row = wanted[name]
        try:
            if model_batches._take(source, dict(row, path=Path(row['target'])), check, fingerprint=fingerprint, told=told):
                brought.add(row['file'])
                del wanted[name]
        except ModelError:
            pass                            # no room for a copy: the download needs as much and says so

    for name, row in list(wanted.items()) if beside is not None else ():
        try:
            path = local_models.resolved(Path(beside) / Path(row['file']).name)
            if path.is_file() and path.stat().st_size == row['bytes']:
                digest, fingerprint = local_models.hash_source(path, row, local_models.Progress(told))
                if digest == local_models.expected(row):
                    take(name, path, fingerprint)
        except InterruptedError:
            raise                           # stopped by the person: an OSError too
        except (OSError, ValueError):
            continue
    for folder in saved_model_libraries() if wanted else ():
        if not wanted:
            break
        try:
            matches = local_models.scan(folder, list(wanted.values()), callback=told)['matches']
        except InterruptedError:
            raise
        except (OSError, ValueError):
            continue
        for name, record in matches.items():
            take(name, record['source'], record['fingerprint'])
    check()
    return brought


def _existing(path):
    path = Path(path)
    while not path.exists() and path != path.parent:
        path = path.parent
    return path
