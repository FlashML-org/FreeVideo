"""Where the packages of a model beside the installation's own (beside_install) are saved: in the installation's `prepared`, or in
a folder on another disk that the person chose where there was no room for them.

Nothing is moved: what is on this computer stays where it is and is read from there, only new packages go to the chosen place.
`download-places.json` in the installation says so, and beside_install finds every folder of a package through it (`holder`):
    now      the folder new packages go to, null for the installation's own
    kept     {folder of a package: the folder it stays in, null for the installation's own}, for those that are not in `now`
    started  downloads that were begun elsewhere and go on in `now`: they are deleted once the package is whole there
    folders  [{path, name, id}] of every place that was ever chosen; `name` is what its disk was called, for when it is not connected;
             `id` is also in the folder itself (OWNER), so that it is known on whatever disk it turns up
    own      the model that is the installation's own, or null: its weights are never saved anywhere else
No link is made: Windows lets few people make one, and a link counts as somebody else's folder everywhere here.
Standard library only: the launcher reads this too."""
import json
import ntpath
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import uuid

from . import disk_space
from .long_paths import io_path, plain

FILE = 'download-places.json'
FOLDER = 'FreeVideo models'         # made on the chosen disk, or in the chosen folder
OWNER = 'freevideo-installation.json'   # in it: which installation saves its models there. Another one makes a folder of its own


def mark(place):
    """The id of a place, as its own folder has it; '' where there is none."""
    try:
        return str(json.loads(io_path(Path(place) / OWNER).read_text(encoding='utf-8')).get('id') or '')
    except (OSError, ValueError, AttributeError):
        return ''


def _from_the_record(root):
    """What machine.json still says where the note is damaged: the packages that are in a folder of ours elsewhere stay found there,
    and are not fetched again. New ones go to the installation until a place is chosen again."""
    from .shared_file import read_text
    kept, folders = {}, {}
    try:
        models = json.loads(read_text(io_path(Path(root) / 'machine.json'))).get('models') or {}
        for entry in models.values():
            for path in (entry.get('cache'), *((row or {}).get('change') for row in (entry.get('loras') or {}).values()), (entry.get('sparse') or {}).get('path')):
                path = Path(path or '')
                inside = next((folder for folder in path.parents if folder.parent.name.startswith(FOLDER)), None)
                if inside and Path(root) not in path.parents:
                    kept[inside.name] = str(inside.parent)
                    folders[str(inside.parent)] = dict(path=str(inside.parent), name=str(inside.parent.parent), id=mark(inside.parent))
    except (FileNotFoundError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return dict(now=None, kept=kept, started=[], folders=list(folders.values()), own=None)


def read(root):
    """What was chosen; for a note that is damaged, what the record of the installation still says. OSError where it cannot be
    read now: that is no reason to look for the models in another place."""
    from .shared_file import read_text
    try:
        said = json.loads(read_text(io_path(Path(root) / FILE)))
        said = dict(now=said['now'], kept=dict(said['kept']), started=list(said['started']), own=said['own'],
                    folders=[dict(path=str(row['path']), name=str(row['name']), id=str(row.get('id') or '')) for row in said['folders']])
        if all(at is None or isinstance(at, str) for at in (said['now'], *said['kept'].values())):
            return said
    except FileNotFoundError:
        return dict(now=None, kept={}, started=[], folders=[], own=None)
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return _from_the_record(root)


def write(root, said):
    from .monitoring import save
    save(Path(root) / FILE, dict(said, version=1), durable=True)


def holder(root, folder, own=None):
    """The folder that has, or will have, the package folder `folder` in it. `own`: the model whose weights these are."""
    said = read(root)
    at = None if own and own == said['own'] else said['kept'].get(folder, said['now'])
    return Path(at) if at else Path(root) / 'prepared'


def others(root):
    """Every folder beside the installation's own `prepared` that models were saved in."""
    return [Path(row['path']) for row in read(root)['folders']]


def of_another(root, place):
    """Whether this place belongs to another installation that is still there and still uses it. One that was copied as a folder
    has the note of the first one, and would delete the models of both."""
    try:
        first = Path(json.loads(io_path(Path(place) / OWNER).read_text(encoding='utf-8'))['root'])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    try:
        if first == Path(root) or not os.path.isdir(io_path(first)) or os.path.samefile(io_path(first), io_path(root)):
            return False                # the last two: this installation was moved, or has two names
        from . import part_places
        own = mark(place)               # by that too: its disk may have another letter now
        return any(Path(place) == Path(row['path']) or own and own == row['id'] for row in [*read(first)['folders'], *part_places.known(first)])
    except OSError:
        return True


def away(root, place):
    """{path, name, missing} of a chosen place that is not there now, else None. `missing`: its disk is there, so the folder
    was deleted or moved, and what was saved in it does not come back with a disk."""
    if Path(place) == Path(root) / 'prepared' or os.path.isdir(io_path(place)):
        return None
    return dict(path=str(place), name=next((row['name'] for row in read(root)['folders'] if row['path'] == str(place)), str(place)),
                missing=_disk_there(place))


def _inside(place):
    """The folders of a place below the disk it is on, whatever that disk is called now; None where that cannot be told."""
    if sys.platform == 'win32':
        return ntpath.splitdrive(plain(place))[1].strip('\\/') or None
    found = re.match(r'/(?:Volumes|mnt|(?:run/)?media/[^/]+)/[^/]+/(.+)', str(place))
    return found and found[1]


def found_again(root, rows):
    """{path: (where it is now, what its disk is called)} of those places of `rows` that are not where they were, and whose disk is connected
    under another letter or name. Known by the id in the folder itself."""
    lost = {row['path']: (row['id'], inside) for row in rows if row['id'] and not os.path.isdir(io_path(row['path'])) and (inside := _inside(row['path']))}
    if not lost:
        return {}
    found = {}
    disks = [disk for disk in disk_space.volumes() if not disk.get('disconnected')]
    for old, (own, inside) in lost.items():
        there = {str(place): disk['name'] for disk in disks if mark(place := Path(disk['mount']) / inside) == own and not of_another(root, place)}
        if len(there) == 1:             # with a copy of that disk beside it nobody can tell which one is meant
            found[old] = next(iter(there.items()))
    return found


def follow(root, renamed):
    """A chosen disk is connected again under another letter or name: its places are read from there from now on, and nothing has
    to be chosen or fetched again. Known by the id in the folder itself. `renamed({old: new})` is told before
    that is written down, so that what fails is done again the next time. Returns whether there was one."""
    said = read(root)
    found = found_again(root, said['folders'])
    if not found:
        return False
    renamed({old: new for old, (new, _) in found.items()})
    now = lambda path: found[path][0] if path in found else path
    write(root, dict(said, now=now(said['now']), kept={folder: now(at) for folder, at in said['kept'].items()},
                     started=[str(Path(now(str(Path(path).parent))) / Path(path).name) for path in said['started']],
                     folders=[dict(row, path=found[row['path']][0], name=found[row['path']][1]) if row['path'] in found else row for row in said['folders']]))
    return True


def _disk_there(place):
    """Whether the disk of a folder that is not there is connected; False where that cannot be told."""
    if sys.platform == 'win32':
        return os.path.isdir(os.path.splitdrive(plain(place))[0] + os.sep)
    if sys.platform == 'darwin':
        return not disk_space._disconnected(place)
    # Where a disk was mounted there is no folder any more, or an empty one.
    mounted = re.match(r'/(mnt|(run/)?media/[^/]+)/[^/]+', str(place))
    try:
        return bool(os.listdir(mounted[0] if mounted else disk_space.existing(place)))
    except OSError:
        return False


def make(root, folder, known=()):
    """The folder for this installation's models in `folder`, made and written to. OSError: nothing can be saved there. `known`: other
    places that are this installation's."""
    from .monitoring import save
    place = placed(root, folder, known)
    io_path(place).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile(dir=io_path(place)):
        pass
    save(place / OWNER, dict(root=str(root), id=mark(place) or uuid.uuid4().hex), durable=True)
    return place


def placed(root, folder, known=()):
    """Which folder that is; nothing is made."""
    folder = Path(folder)
    base = folder.parent if folder.name.startswith(FOLDER) else folder
    for name in (FOLDER, *(FOLDER + ' %d' % number for number in range(2, 100))):
        place = base / name
        try:
            said = json.loads(io_path(place / OWNER).read_text(encoding='utf-8'))['root']
        except (FileNotFoundError, NotADirectoryError):
            said = None if not io_path(place).exists() or os.path.isdir(io_path(place)) and not os.listdir(io_path(place)) else ''
        except (ValueError, KeyError, TypeError):
            said = ''
        if place in others(root) or str(place) in known or said is None or said == str(root):
            return place
    raise FileExistsError(str(base))


def unmade(root, place):
    """Takes away a folder of ours that nothing is saved in any more: only what says whose it is may be in it, and that it is this installation's.
    Whatever else is in it stays, with the folder. Whether it went. Never raises."""
    from . import part_places
    from .locking import runtime_lock
    try:
        # A folder is made before it is written down, for these models and for those beside the installation's own: not between the two.
        with runtime_lock(Path(root) / 'beside-download.lock', inherit=False), part_places.changing(root):
            return _unmade(root, Path(place))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _unmade(root, place):
    from . import part_places
    from .installation_cleanup import local_path
    if not place.name.startswith(FOLDER) or not local_path(place.parent, place) or os.listdir(io_path(place)) != [OWNER] or not local_path(place, place / OWNER):
        return False
    said = json.loads(io_path(place / OWNER).read_text(encoding='utf-8'))
    if not os.path.samefile(io_path(said['root']), io_path(root)):
        return False
    for used in (*others(root), *(each['path'] for each in part_places.known(root))):
        if os.path.isdir(io_path(used)) and os.path.samefile(io_path(used), io_path(place)):
            return False
    os.unlink(io_path(place / OWNER))
    try:
        os.rmdir(io_path(place))
    except OSError:                 # something was saved in it just now: it is ours as before
        from .monitoring import save
        save(place / OWNER, said, durable=True)
        return False
    return True


# ---- which places there are ------------------------------------------------------------------------------------------
def here(root):
    """[{path, name, here, own_disk, free, problem}]: one row for each disk, where new models are saved now first. `path`: the
    folder that would be used, '' for the installation's own; `free`: None where it cannot be asked."""
    said, own = read(root), disk_space.disk_key(root)
    used = {}                       # the places that were chosen before, by disk
    for row in said['folders']:
        if os.path.isdir(io_path(row['path'])):
            used.setdefault(disk_space.disk_key(row['path']), row['path'])
    if said['now'] and os.path.isdir(io_path(said['now'])):
        used[disk_space.disk_key(said['now'])] = said['now']
    try:
        home = Path.home()
        at_home = disk_space.disk_key(home)
    except (OSError, RuntimeError):
        home = at_home = None
    rows = []
    for disk in disk_space.volumes():
        key, problem = disk.get('key'), disk_space.data_problem(disk)
        path = '' if key == own else used.get(key) or str((home if home and key == at_home else Path(disk['mount'])) / FOLDER)
        if not problem and path and not os.access(io_path(disk_space.existing(path)), os.W_OK):
            problem = 'read-only'
        rows.append(dict(path=path, name=disk['name'], here=path == (said['now'] or ''), own_disk=key == own,
                         free=None if problem == 'disconnected' else disk['free_bytes'], problem=problem))
    if not any(row['here'] for row in rows):
        gone = away(root, said['now']) if said['now'] else None
        rows.append(dict(path=said['now'] or '', name=gone['name'], here=True, own_disk=False, free=None, problem='missing' if gone['missing'] else 'disconnected') if gone
                    else dict(one(root, said['now'] or root), path=said['now'] or '', here=True))
    return sorted(rows, key=lambda row: not row['here'])


def one(root, path):
    """The row of `here` for a folder the person chose."""
    name = str(path)
    try:
        disk = disk_space.holding(path)
        problem = disk_space.data_problem(disk)
        if not problem and not os.access(io_path(disk_space.existing(path)), os.W_OK):
            problem = 'read-only'
        return dict(path=name, name=name, here=False, own_disk=disk_space.disk_key(path) == disk_space.disk_key(root), free=disk['free_bytes'], problem=problem)
    except (OSError, ValueError):
        return dict(path=name, name=name, here=False, own_disk=False, free=None, problem='disconnected')


def finished(root, folder):
    """A package is whole where it is saved now: what an earlier begun download of it left in another place is deleted."""
    said = read(root)
    left = [path for path in said['started'] if Path(path).name == folder and not of_another(root, Path(path).parent)]
    for path in left:
        # Under another name first: what cannot be deleted at once goes at the next start (beside_install.put_back).
        aside = Path(plain(path) + '.removing')
        try:
            io_path(path).rename(io_path(aside))
        except FileNotFoundError:
            if not os.path.isdir(io_path(Path(path).parent)):
                continue                # its disk is not connected: later
        except OSError:
            continue
        shutil.rmtree(io_path(aside), ignore_errors=True)
        said['started'].remove(path)
    if left:
        write(root, said)


class Places:
    """What the acceleration page asks and does."""

    def __init__(self, root):
        self.root = Path(root)

    def any(self):
        """Whether anything was ever saved elsewhere."""
        return bool(others(self.root))

    def own(self, folder):
        return Path(folder) == self.root / 'prepared'

    def disk(self, folder=None):
        """The same for all folders that draw on the same free space; of the installation without one."""
        try:
            return disk_space.disk_key(folder or self.root)
        except OSError:
            return str(folder)          # not there now: by itself

    def room(self, folder):
        """The bytes a download may still take there; the least any download leaves free is not counted."""
        from . import fast_pack
        return disk_space.free_bytes(folder) - fast_pack.RESERVE

    def rows(self):
        from .beside_install import follow
        follow(self.root)
        return here(self.root)

    def one(self, path):
        return one(self.root, path)

    @staticmethod
    def asked(size, own_disk):
        from .beside_install import asked
        return asked(size, own_disk)

    def choose(self, path, name, again):
        from .beside_install import save_elsewhere
        save_elsewhere(self.root, path, name, again)
