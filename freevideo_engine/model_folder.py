"""Where the files of a prepared video model lie when a LoRA is used beside it.

A LoRA folder holds the adapter's own factors and a manifest. The model's weights stay where they are: the manifest names
that folder (relative to its own, so an installation can be moved) and the digest of the manifest found there. Nothing of
the model is linked or copied, so a LoRA costs its own size on every volume.

A model can also be read from the weight files of another one and a file with what makes it of them (weight_own). Its folder
then has its own manifest and sampling tables, no weights, and `shared.json`, which names the folder of the other and that
file. Whoever reads a weight file asks `sources` where it lies. Nothing is noted in the other's folder.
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


def share(folder, whole, change, files, *, change_sha256):
    """Let the model in `folder` take its weight files from the whole ones in `whole` and from the one file `change`.
    `files`: {name in both manifests: SHA-256 of the whole file}; the sizes are noted with them. When this returns it is on the
    disk and reads as it was meant. ValueError or OSError: nothing can be read from here."""
    from .monitoring import on_disk, save
    def said(place, files):
        # Relative, so an installation can be moved; but a folder on the way may be a link to another place.
        for way in (entry(folder, place, None)['path'], str(Path(place).resolve())):
            with suppress(OSError):
                if all(io_path(_place(folder, way) / name).samefile(io_path(Path(place) / name)) for name in files):
                    return way
        raise ValueError('The weight files in %s cannot be reached from %s' % (place, folder))
    change = Path(change)
    value = dict(version=2, whole=said(whole, files), change=dict(folder=said(change.parent, [change.name]), file=change.name, sha256=change_sha256, **_as_it_is(change)),
                 files={name: dict(sha256=sha256, **_as_it_is(Path(whole) / name)) for name, sha256 in files.items()})
    save(Path(folder) / SHARED, value, durable=True)
    on_disk(Path(folder) / SHARED)
    known = noted(folder)
    if known != _placed(folder, value) or not all(_two(known, name) for name in files):
        raise ValueError('What was written about the weight files does not read as it should')


def not_shared(folder):
    """All weight files of the model in `folder` are its own."""
    io_path(Path(folder) / SHARED).unlink(missing_ok=True)


def _as_it_is(path):
    info = io_path(path).stat()
    return dict(bytes=info.st_size, written=info.st_mtime_ns)


def _placed(folder, value):
    """`now`: what the other model's own manifest says about its files; they may have become another version's since."""
    whole = _place(folder, value['whole'])
    try:
        now = {row['file']: row['sha256'] for row in json.loads(read_text(io_path(whole / 'manifest.json')))['groups']}
    except FileNotFoundError:
        now = {}
    return dict(value, whole=whole, now=now, change=dict(value['change'], path=_place(folder, value['change']['folder']) / value['change']['file']))


def noted(folder):
    """What `share` wrote, with the places as paths; None when it wrote nothing. ValueError or OSError: something is written,
    and cannot be read now."""
    try:
        value = json.loads(read_text(io_path(Path(folder) / SHARED)))
    except FileNotFoundError:
        return None
    try:
        if value['version'] == 2 and value['change']['sha256'] and value['change']['bytes'] and all(row['sha256'] and row['bytes'] for row in value['files'].values()):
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
    """[(path, bytes, SHA-256)] of the other model's whole file and the change, when the weight file `name` is read from them and
    both are here as they were noted; else []. Names, sizes and what the manifest there says; no weights are read."""
    known = known or shared(folder)
    if not known or name not in known['files'] or io_path(Path(folder) / name).is_file():
        return []
    return _two(known, name)


def _two(known, name):
    row, change = known['files'][name], known['change']
    if known['now'].get(name) != row['sha256']:
        return []
    rows = [(io_path(known['whole'] / name), row['bytes'], row['sha256']), (io_path(change['path']), change['bytes'], change['sha256'])]
    try:
        return rows if all(path.stat().st_size == size for path, size, _ in rows) else []
    except OSError:
        return []


def sure(folder, name, known=None):
    """The paths of `held`, for whoever reads them now, or ValueError: a change on another file than its own is noise that
    nothing reports. One that was written anew since it was noted, as by a repair or a copy of the installation, is read once."""
    from .media_request import digest
    from .monitoring import save
    known = known or shared(folder)
    rows = held(folder, name, known)
    if not rows:
        raise ValueError('Incomplete prepared weights')
    again = False
    for (path, _, sha256), said in zip(rows, (known['files'][name], known['change'])):
        written = path.stat().st_mtime_ns
        if written != said['written']:
            if digest(path) != sha256:
                raise ValueError('Incomplete prepared weights')
            said['written'], again = written, True
    if again:
        with suppress(OSError, ValueError):         # else it is read once more the next time
            value = json.loads(read_text(io_path(Path(folder) / SHARED)))
            value['files'][name]['written'], value['change']['written'] = known['files'][name]['written'], known['change']['written']
            save(Path(folder) / SHARED, value)
    return [path for path, _, _ in rows]


def without_held(rows, prepared, good=lambda path, bytes, sha256: True):
    """These rows of an installation's download list without the weight files of the prepared model that are read from two
    others here. `good`: a closer look at each of the two. OSError: that cannot be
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
    """Where the weight file `name` of the model in `folder` (`find`) lies: [the file], or [the other model's file, the change],
    which is one file for all of them. The model's own file wins where it is there. `known`: what `shared` returned, for a caller that asks for many files."""
    whole = Path(folder) / name
    if io_path(whole).is_file():
        return [whole]
    known = known or shared(folder)
    return [known['whole'] / name, known['change']['path']] if known and name in known['files'] else [whole]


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
        whole, change = sources(model, name, known)
        rows = [(whole, known['files'][name]['sha256'])]
        # The change is one file for all: read once for all that ask with the same `known`.
        if not same_file(now['shared'][1], known.get('read')):
            rows.append((change, known['change']['sha256']))
    for path, sha256 in rows:
        if digest(path) != sha256:
            raise ValueError('Adapter cache changed: ' + str(path))
    if len(rows) > 1:
        known['read'] = now['shared'][1]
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
