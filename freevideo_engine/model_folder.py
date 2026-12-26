"""Where the files of a prepared video model lie when a LoRA is used beside it.

A LoRA folder holds the adapter's own factors and a manifest. The model's weights stay where they are: the manifest names
that folder (relative to its own, so an installation can be moved) and the digest of the manifest found there. Nothing of
the model is linked or copied, so a LoRA costs its own size on every volume.

A model can also share the weight files of another one (weight_own). Its folder then has its own manifest, unchanged, and
`shared.json`, which names the folder of the other and that of the small files with what only this model has. Whoever reads
a weight file asks `sources` where it lies.
"""
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path

from .long_paths import io_path
from .shared_file import read_text

KEY = 'model_folder'
OWN = 'lora/'       # the files of a LoRA folder itself, all others are the model's
SHARED = 'shared.json'


def entry(output, cache, manifest_sha256):
    """What the manifest of the LoRA folder `output` says about the model in `cache`."""
    output, cache = Path(output).resolve(), Path(cache).resolve()
    try:
        place = Path(os.path.relpath(cache, output)).as_posix()
    except ValueError:      # another drive on Windows
        place = str(cache)
    return dict(path=place, manifest_sha256=manifest_sha256)


def find(cache, manifest):
    """The folder with the model's weights: `cache` itself, or the one the LoRA folder `cache` was made for.

    A folder that is gone, or holds another model by now, is an error: the factors fit only the weights they were made for."""
    said = manifest.get(KEY)
    if said is None:
        return Path(cache)
    from .media_request import digest
    place = Path(os.path.normpath(os.path.join(os.path.abspath(cache), said['path'])))
    if digest(io_path(place / 'manifest.json')) != said['manifest_sha256']:
        raise ValueError('The video model changed after this LoRA was prepared')
    return place


def file(cache, model, name):
    """A file the manifest in `cache` lists; `model` is what find() returned for it."""
    return Path(cache if name.startswith(OWN) else model) / name


def _place(folder, said):
    return Path(os.path.normpath(os.path.join(os.path.abspath(folder), said)))


def share(folder, base, own, files):
    """Let the model in `folder` take these weight files from `base` and the small files in `own`.
    `files`: {name in the manifest: dict(base=, own=)}, the SHA-256 of both; their sizes are noted with them. When this
    returns it is on the disk, reads as it was meant, and leads to those files: the whole files may go then. ValueError or
    OSError: they have to stay."""
    from .monitoring import on_disk, save
    def said(place):
        # Relative, so an installation can be moved; but a folder on the way may be a link to another place.
        for way in (entry(folder, place, None)['path'], str(Path(place).resolve())):
            with suppress(OSError):
                if all(io_path(_place(folder, way) / name).samefile(io_path(Path(place) / name)) for name in files):
                    return way
        raise ValueError('The weight files in %s cannot be reached from %s' % (place, folder))
    sizes = lambda name: [io_path(Path(place) / name).stat().st_size for place in (base, own)]
    value = dict(version=1, base=said(base), own=said(own), files={name: dict(row, bytes=sizes(name)) for name, row in files.items()})
    save(Path(folder) / SHARED, value, durable=True)
    on_disk(Path(folder) / SHARED)
    known = noted(folder)
    if known != _placed(folder, value) or not all(_two(known, name) for name in files):
        raise ValueError('What was written about the weight files does not read as it should')


def _placed(folder, value):
    return dict(value, base=_place(folder, value['base']), own=_place(folder, value['own']))


def noted(folder):
    """What `share` wrote, with the folders as paths; None when it wrote nothing. ValueError or OSError: something is written,
    and cannot be read now."""
    try:
        value = json.loads(read_text(io_path(Path(folder) / SHARED)))
    except FileNotFoundError:
        return None
    try:
        if value['version'] == 1 and all(row['base'] and row['own'] and len(row['bytes']) == 2 for row in value['files'].values()):
            return _placed(folder, value)
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError('shared.json is damaged') from error
    raise ValueError('shared.json is of another version')


def shared(folder):
    """`noted` for a reader, who then looks for the whole files: None also when it cannot be read."""
    try:
        return noted(folder)
    except (OSError, ValueError):
        return None


def held(folder, name, known=None):
    """[(path, bytes, SHA-256)] of the base's file and the small one, when the weight file `name` is read from them and both are
    here with their sizes; else []. Names and sizes only."""
    known = known or shared(folder)
    if not known or name not in known['files'] or io_path(Path(folder) / name).is_file():
        return []
    return _two(known, name)


def _two(known, name):
    row = known['files'][name]
    rows = [(io_path(known[key] / name), size, row[key]) for key, size in zip(('base', 'own'), row['bytes'])]
    try:
        return rows if all(path.stat().st_size == size for path, size, _ in rows) else []
    except OSError:
        return []


def without_held(rows, prepared, good=lambda path, bytes, sha256: True):
    """These rows of an installation's download list without the weight files of the prepared model that are read from two
    others here: to download them would undo what made room. `good`: a closer look at each of the two. OSError: that cannot be
    known now."""
    try:
        known = noted(prepared['cache']) if prepared else None
    except ValueError:
        known = None
    if not known:
        return rows
    prefix = Path(prepared['cache']).relative_to(prepared['directory']).as_posix() + '/'
    def here(row):
        two = held(prepared['cache'], row['file'][len(prefix):], known) if row.get('prepared') and row['file'].startswith(prefix) else []
        return bool(two) and all(good(*each) for each in two)
    return [row for row in rows if not here(row)]


def sources(folder, name, known=None):
    """Where the weight file `name` of the model in `folder` (`find`) lies: [the file], or [the base's file, the small one].

    The whole file wins where it is there: an earlier version that repairs the model downloads it again, and it is what was
    published. `known`: what `shared` returned, for a caller that asks for many files."""
    whole = Path(folder) / name
    if io_path(whole).is_file():
        return [whole]
    known = known or shared(folder)
    return [known['base'] / name, known['own'] / name] if known and name in known['files'] else [whole]


def stamp(output, model, name, known=None):
    """What a LoRA folder notes about a file its manifest lists, to know it again without reading it (storage.fingerprint)."""
    from .storage import fingerprint
    if name.startswith(OWN):
        return fingerprint(Path(output) / name)
    found = [fingerprint(place) for place in sources(model, name, known)]
    return found[0] if len(found) == 1 else dict(shared=found)


def checked(output, model, group, noted, known=None):
    """`noted` while the file of this manifest row is as it was then. One that looks changed is read, and its new stamp
    returned; ValueError when its content is another one. `known`: what `shared` returned for `model`."""
    from .media_request import digest
    from .online_lora_folders import same_file
    name, now = group['file'], stamp(output, model, group['file'], known)
    if 'shared' not in now:
        if same_file(now, noted):
            return noted
        rows = [(file(output, model, name), group['sha256'])]
    else:
        held = noted.get('shared') if isinstance(noted, dict) else None
        if held and len(held) == len(now['shared']) and all(map(same_file, now['shared'], held)):
            return noted
        known = known or shared(model)
        rows = zip(sources(model, name, known), (known['files'][name]['base'], known['files'][name]['own']))
    for path, sha256 in rows:
        if digest(path) != sha256:
            raise ValueError('Adapter cache changed: ' + str(path))
    return now


def manifest_digest(cache):
    """The digest a kept first pass, kept steps and kept latents know their model by: that of the manifest in `cache`.

    A LoRA folder is made again when it was not among the last used, or was removed by hand. The model and the factors are
    the same then, only what its manifest noted about the files (times, ids) is new, so that is left out: the second pass
    of an earlier preview goes on from its first instead of making it once more."""
    from .media_request import digest
    path = io_path(Path(cache) / 'manifest.json')
    raw = path.read_bytes()
    if b'"%s"' % KEY.encode() in raw:
        value = json.loads(raw)
        if value.get(KEY) is not None:
            value.pop('lora_file_stamps', None)
            return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
    return digest(path)
