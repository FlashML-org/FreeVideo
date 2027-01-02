"""Sets up the program of a video model that runs in a process of its own, once its files are here (video_part_pack).

The program is one of the model's files, an archive with the code and its licences (`program` in the catalogue). It is unpacked to
<installation>/video-models/<part>/program-<its sha256>, beside the one that is used until then, and part.json, written last, names it.
The one before stays, named there as `before`, until the new one has made a video (settled), and is used again where that one does not even
start (go_back); `refused` is then the version that did not.
It runs with the installation's own Python: `needs` are the packages of that environment, with the least version of each."""
import logging
from pathlib import Path, PurePosixPath
import re
import shutil
import tarfile

from . import video_models
from .beside_install import Stopped
from .locking import runtime_lock
from .long_paths import io_path
from .shared_file import replace

PROGRAM = re.compile(r'program-[0-9a-f]{12}')


def program_row(spec):
    return next(row for row in spec['files'] if row['file'] == spec['program'])


def prepare(root, model, spec, check):
    """`spec['folder']`: where the model's files are."""
    from .monitoring import save
    row = program_row(spec)
    home, name = io_path(video_models.folder(root, model)), 'program-' + row['sha256'][:12]
    home.mkdir(parents=True, exist_ok=True)
    if not all((home / word.replace('{program}', name)).exists() for word in (*spec['command'], '{program}') if word.startswith('{program}')):
        if (home / name).is_dir():
            shutil.rmtree(home / name)      # some of it was deleted
        making = home / (name + '.making')
        if making.is_dir():
            shutil.rmtree(making)
        _unpack(io_path(Path(spec['folder']) / row['file']), making, check)
        replace(making, home / name)        # Windows refuses it while a scanner reads what was just unpacked
    said, command = video_models.part(root, model), [word.replace('{program}', name) for word in spec['command']]
    before = said and (said.get('before') or (_plain(said) if said['command'] != command else None))
    save(home / 'part.json', dict(version=spec['version'], weights=spec['weights'], files=spec.get('held'), command=command, **({'before': before} if before else {})))
    _sweep(root, home, name, *(before or {}).get('command', ()))


def _plain(said):
    return {key: said[key] for key in ('version', 'weights', 'files', 'command')}


def _sweep(root, home, *names):
    """Every program but these goes."""
    try:
        with runtime_lock(Path(root) / 'engine.lock', inherit=False):
            for old in home.iterdir():
                if PROGRAM.fullmatch(old.name.removesuffix('.making')) and not any(word.split('/')[0] == old.name for word in names):
                    shutil.rmtree(old, ignore_errors=True)
    except BlockingIOError:
        pass            # a video is being made, with the earlier program it may be: that one goes with the next version


def settled(root, model):
    """The program that is set up has made a video: the one before it is not needed any more."""
    said = video_models.part(root, model)
    if not said or not said.get('before'):
        return
    home = io_path(video_models.folder(root, model))
    if _said(home, _plain(said)):       # first: what is only half deleted is never used again
        _sweep(root, home, *said['command'])


def _said(home, value):
    """part.json while a video is made: one that cannot be written (the disk is full, Windows has it open) takes nothing from the video."""
    from .monitoring import save
    try:
        save(home / 'part.json', value)
        return True
    except OSError as error:
        logging.warning('[FreeVideo] Which program of a video model is used could not be written down: %s', type(error).__name__)
        return False


def go_back(root, model):
    """The program that is set up did not start: the one before it is used again. Returns whether there is one."""
    said = video_models.part(root, model)
    before = said and said.get('before')
    home = io_path(video_models.folder(root, model)) if before else None
    if not before or not all((home / word).exists() for word in before.get('command') or ['?'] if word.startswith(('program-', '?'))):
        return False
    return _said(home, dict(before, refused=said['version']))


def not_refused(root, model):
    """The one before does not start either: it was not the newer program's fault, which is tried again."""
    said = video_models.part(root, model)
    if said and said.get('refused'):
        _said(io_path(video_models.folder(root, model)), _plain(said))


def _unpack(archive, folder, check):
    """Plain files and folders below `folder`; an archive with anything else is refused as a whole."""
    folder.mkdir()
    with tarfile.open(archive, 'r:gz') as packed:
        for member in packed:
            check()
            name = PurePosixPath(member.name)
            if name.is_absolute() or '..' in name.parts or '\\' in member.name or ':' in member.name or not (member.isfile() or member.isdir()):
                raise Stopped('integrity_failed', 'The program archive holds %r' % member.name)
            path = folder.joinpath(*name.parts)
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            with packed.extractfile(member) as source, open(path, 'wb') as file:
                shutil.copyfileobj(source, file, 2**20)
