"""A weight file of a model that is read from another model's whole one and a change, as model_folder notes it. The contents need not be weights."""
import hashlib
import json
from pathlib import Path

from freevideo_engine import model_folder


def sha(data):
    return hashlib.sha256(data).hexdigest()


def two(folder, place, names, whole=b'whole', change=b'change'):
    """(folder of the whole files, change file) in `place`, noted in `folder` for these names."""
    other, path = Path(place) / 'whole', Path(place) / 'change/change.safetensors'
    for name in names:
        (other / name).parent.mkdir(parents=True, exist_ok=True)
        (other / name).write_bytes(whole)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(change)
    (other / 'manifest.json').write_text(json.dumps(dict(groups=[dict(file=name, sha256=sha(whole), bytes=len(whole)) for name in names])))
    model_folder.share(folder, other, path, {name: sha(whole) for name in names}, change_sha256=sha(change))
    return other, path
