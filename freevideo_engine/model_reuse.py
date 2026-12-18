"""Use models the user already has in a folder of their own.

`scan` looks for the files of every model that is not installed yet, by content, in each folder; it changes nothing.
`apply` then links (same disk) or copies each match into place, checks it again, and marks the model as reused so the
page never offers to delete it: the files in the user's folder are never changed or removed.
"""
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


def _existing(path):
    path = Path(path)
    while not path.exists() and path != path.parent:
        path = path.parent
    return path
