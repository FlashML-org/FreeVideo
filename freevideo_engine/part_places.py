"""Where the files of a video model with a process of its own are (video_part_pack): in the models folder, or in a folder on another
disk that a person chose for this model, as beside_places has one for the models beside the installation's own.

`video-model-places.json` in the installation, which an earlier version neither reads nor changes:
    parts   {part: {at, to, left}}, each a place {path, name, id} or null for the models folder:
            at    where the files are, and where a download goes
            to    only while they are on their way to another place ([] of one): the model is used where it is until all of it is there
            left  places that still have files of it which are not used any more: they are deleted once nothing holds them and the model is whole where
                  it is now
            dropped  the person deleted the model: what is in `left` goes whatever there is elsewhere. Only there while it is so
    last    the folder that was chosen last, for whichever model
The files of a place are in `<path>/video-model-files/<part>`. Standard library only: the launcher reads this too."""
import json
import logging
import os
from pathlib import Path
import time

from . import beside_places
from .locking import runtime_lock
from .long_paths import io_path

FILE, LOCK, INSIDE = 'video-model-places.json', 'video-model-places.lock', 'video-model-files'
LOOK_AGAIN = 20.            # seconds between two looks for a disk that is not there under another letter
_last, _followed = {}, {}   # {file: its text as it was last read}; {installation: when a disk was last looked for}


def _place(value):
    return None if value is None else dict(path=str(value['path']), name=str(value['name']), id=str(value.get('id') or ''))


def read_note(root):
    from .shared_file import read_text
    path = io_path(Path(root) / FILE)
    try:
        text = _last[str(path)] = read_text(path)
    except FileNotFoundError:
        _last.pop(str(path), None)
        return '{"parts": {}}'
    except OSError:
        if str(path) not in _last:
            raise
        text = _last[str(path)]         # another program holds it just now: it is as it was
    return text


def read(root):
    """{part: {at, to, left}}. A note that is damaged says nothing: the files are found again when their place is chosen again."""
    text = read_note(root)
    try:
        return {str(part): dict(at=_place(row['at']), to=[_place(each) for each in row['to']][:1], left=[_place(each) for each in row['left']], **(dict(dropped=True) if row.get('dropped') else {}))
                for part, row in json.loads(text)['parts'].items()}
    except (ValueError, KeyError, TypeError, AttributeError):
        return {}


def of(root, part):
    return read(root).get(part) or dict(at=None, to=[], left=[])


def stamp(root):
    """Changes with every change of the note."""
    try:
        said = io_path(Path(root) / FILE).stat()
        return said.st_mtime_ns, said.st_size
    except OSError:
        return None


def changing(root):
    """Held while a folder is made and written down, and while one that is not used any more is taken away: one at a time."""
    return runtime_lock(Path(root) / LOCK, inherit=False, wait_seconds=10)


def _change(root, part, change, last_=None):
    with changing(root):
        return _changed(root, part, change, last_)


def _changed(root, part, change, last_=None):
    from .monitoring import save
    rows = read(root)
    row = rows.get(part) or dict(at=None, to=[], left=[])
    answer = change(row)
    row['left'] = [place for number, place in enumerate(row['left']) if place not in (row['at'], *row['to'], *row['left'][:number])]
    rows[part] = row
    save(Path(root) / FILE, dict(version=1, parts=rows, last=last(root) if last_ is None else last_), durable=True)
    return answer


def known(root):
    """Every place of the note but the models folder."""
    found = {}
    for row in read(root).values():
        for place in (row['at'], *row['to'], *row['left']):
            if place:
                found.setdefault(place['path'], place)
    return list(found.values())


def inside(place, part, own):
    """The folder of the model's files in a place; `own`: the models folder."""
    return Path(place['path'] if place else own) / INSIDE / part


def at(root, part, own):
    """The folder as a person chose it; `own`: the models folder."""
    place = of(root, part)['at']
    return Path(place['path'] if place else own)


def folder(root, part, own):
    return inside(of(root, part)['at'], part, own)


def away(root, part, place=False):
    """{path, name, missing} of the place the files are in when it is not there now, else None (beside_places.away). A disk that
    has another letter since is found again here."""
    at = of(root, part)['at'] if place is False else place
    if at is None or os.path.isdir(io_path(at['path'])):
        return None
    if place is False and follow(root):
        return away(root, part, of(root, part)['at'])
    return dict(path=at['path'], name=at['name'], missing=beside_places._disk_there(at['path']))


def follow(root, now=None):
    """The places of a disk that is connected again under another letter or name are read from there from now on."""
    now, key = time.monotonic() if now is None else now, str(root)
    if now - _followed.get(key, -LOOK_AGAIN) < LOOK_AGAIN:
        return False
    _followed[key] = now
    try:
        found = beside_places.found_again(root, known(root))
        if not found:
            return False
        moved = lambda place: dict(place, path=found[place['path']][0], name=found[place['path']][1]) if place and place['path'] in found else place
        for part in read(root):
            _change(root, part, lambda row: row.update(at=moved(row['at']), to=[*map(moved, row['to'])], left=[*map(moved, row['left'])]))
        return True
    except (OSError, ValueError) as error:
        logging.warning('[FreeVideo] The disk a video model was saved on was not looked for (%s)', type(error).__name__)
        return False


def _disk(path):
    """What the disk of a folder is called, for when it is not connected."""
    from . import disk_space
    key = disk_space.disk_key(path)
    return next((disk['name'] for disk in disk_space.volumes() if disk.get('key') == key), str(path))


def choose(root, part, path, own, there):
    """This model's files go to the folder `path` ('': the models folder). `there(folder)`: whether any of them is in this folder. Nothing of them: they are
    downloaded to the new place. Else they are brought there by the next run of the download, and are used where they are until then. Chosen again where they are: they stay. OSError: nothing can be
    saved there."""
    def change(row):
        row.pop('dropped', None)
        row['left'] += row['to']
        row['to'] = []
        if _same(place, row['at']) or same_folder(place, row['at'], part, own):
            return
        gone = row['at'] and not os.path.isdir(io_path(row['at']['path']))
        if gone or not there(inside(row['at'], part, own)):
            row['left'] += [row['at']]
            row['at'] = place
        else:
            row['to'] = [place]
    with changing(root):
        made = str(beside_places.make(root, path, known=[each['path'] for each in known(root)])) if path else None
        place = dict(path=made, name=_disk(made), id=beside_places.mark(made)) if made else None
        _changed(root, part, change, made or '')


def _same(one, other):
    return one is other or bool(one and other) and one['path'] == other['path']


def same_folder(one, other, part, own):
    """Whether two places are one folder under two names: a link, another letter of the drive, capitals. What is deleted in one is gone in both."""
    def same(first, second):
        try:
            return os.path.samefile(io_path(first), io_path(second))
        except OSError:
            return os.path.normcase(os.path.normpath(first)) == os.path.normcase(os.path.normpath(second))
    return same(one['path'] if one else own, other['path'] if other else own) or same(inside(one, part, own), inside(other, part, own))


def dropped(root, part, is_=True):
    """Whether the person deleted the model; a download of it says False."""
    if bool(of(root, part).get('dropped')) != is_:
        _change(root, part, lambda row: row.update(dropped=True) if is_ and row['left'] else row.pop('dropped', None))


def made_again(root, part):
    """The folder of the place the files are in, which somebody deleted, with what says whose it is."""
    from .monitoring import save
    at = of(root, part)['at']
    io_path(at['path']).mkdir(parents=True, exist_ok=True)
    save(Path(at['path']) / beside_places.OWNER, dict(root=str(root), id=at['id']), durable=True)


def stay(root, part):
    """They are not brought to another place after all."""
    def change(row):
        row['left'] += row['to']
        row['to'] = []
    _change(root, part, change)


def arrived(root, part, place):
    """All of it is in the place it was being brought to: it is used there from now on."""
    def change(row):
        if row['to'] != [place]:
            return False
        row.update(at=place, to=[], left=[*row['left'], row['at']])
        return True
    return _change(root, part, change)


def cleared(root, part, place):
    def change(row):
        row['left'] = [each for each in row['left'] if not _same(each, place)]
    _change(root, part, change)


def last(root):
    """The folder a person chose last for a model, '' for none: where the next one is offered to go."""
    try:
        return str(json.loads(read_note(root)).get('last') or '')
    except (OSError, ValueError, AttributeError):
        return ''
