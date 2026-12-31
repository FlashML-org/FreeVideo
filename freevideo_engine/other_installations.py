"""Which other installations of this person read the models of this one: files they use stay when something is deleted here."""
from contextlib import suppress
import hashlib
import json
from pathlib import Path

from .long_paths import io_path

USERS = 'used-by'               # in the model's folder: a note of each other installation that is set to use it


def _own_folder(root):
    return Path(json.loads(io_path(Path(root) / 'machine.json').read_text(encoding='utf-8'))['cache'])


def say_used(root, folder=None):
    """An installation that is set to use a model in another one's folder leaves a note there, so that its files stay. `folder`:
    the one it is being set to."""
    from .monitoring import save
    with suppress(OSError, RuntimeError, ValueError, KeyError, TypeError):
        root = Path(root).resolve()
        folder = Path(folder or _own_folder(root))
        inside = io_path(folder).resolve().is_relative_to(io_path(root / 'prepared').resolve())
        note = folder / USERS / (hashlib.sha256(str(root).encode()).hexdigest()[:16] + '.json')
        if not inside and io_path(folder / 'manifest.json').is_file() and not io_path(note).is_file():
            save(note, dict(root=str(root)), durable=True)


def opened(strict=False):
    """The engine folders of the installations that this person's launcher opened last: the settings name two at most. `strict`:
    raises where they are there and cannot be read, for a caller that would delete what another one uses."""
    from . import launcher_settings
    found = []
    with suppress(*(() if strict else (OSError, RuntimeError, ValueError))):
        for path in launcher_settings.model_directory_store().paths:
            for file in (path, path.with_suffix('.previous.json')):
                if strict:
                    try:
                        if not isinstance(json.loads(io_path(file).read_text(encoding='utf-8')), dict):
                            raise ValueError('The settings of the launcher cannot be read')
                    except FileNotFoundError:
                        continue
                found.append((launcher_settings.read(file).get('installation') or {}).get('engine'))
    return list(filter(None, found))


def lent(root, folder):
    """The engine folder of another installation that is set to use the weights in `folder`, or None. By the notes they leave.
    One of an earlier version leaves none: the launcher leaves it when it opens another one instead (launcher_settings), and so
    does the page (startup_work). One that was last opened before this version came cannot be known; it fetches what it lacks."""
    others = opened()
    for note in io_path(Path(folder) / USERS).glob('*.json'):
        others.append(json.loads(note.read_text(encoding='utf-8'))['root'])
    for other in others:
        try:
            if not io_path(Path(other)).samefile(io_path(Path(root))) and io_path(_own_folder(other)).samefile(io_path(Path(folder))):
                return Path(other)
        except (FileNotFoundError, NotADirectoryError, KeyError, TypeError):
            continue        # gone, or not set up
    return None
