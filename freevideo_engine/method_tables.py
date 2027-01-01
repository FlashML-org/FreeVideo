"""The sampling tables an acceleration LoRA needs, fetched with it: a video from words alone, and one that begins with a picture.

They are small files beside the model (beside_models.json `tables`), other ones for each number of steps and time shifts. Without
them the first video of a new acceleration would fetch them before it begins, when nobody expects a download any more. What a
video with sound or people to go by needs, and other numbers of steps, is still fetched by the request that uses it
(sampling_assets.prepare), and so is anything here that could not be fetched: none of it keeps the acceleration from being used."""
import json
import logging
from functools import lru_cache
from pathlib import Path

from .long_paths import io_path

KINDS = 't2va', 'i2va'


@lru_cache(maxsize=32)
def _published(steps, shifts, package):
    """The tables of these steps, as sampling_assets.bring takes them. A package with a modulation of its own has its own."""
    from . import beside_install
    from .sampling_assets import _for_steps
    for bank in beside_install.banks():
        tables = [table for table in bank['tables'] if table['task'] in KINDS and not table.get('second_pass')]
        own = [table for table in tables if package and table.get('package') == package and table['steps'] == steps]
        found = own or [table for table in tables if 'package' not in table and _for_steps(table, dict(base_steps=steps, shifts=shifts))]
        if found:
            return tuple(dict(table, download={key: bank[key] for key in ('repo', 'revision', 'prefix', 'modelscope')}) for table in found)
    return ()


def of_package(name):
    """The tables of an acceleration LoRA of beside_models.json; none of a package that is something else."""
    from .schemes import read
    row = next((row for row in read.loras() if row.get('package') == name), None)
    return _published(row['steps'], tuple(row['shifts']), name) if row else ()


def of_file(sha256):
    """The tables of a file that is offered ready to use; none of any other: how that is sampled is only known once it is here."""
    from .accel_known import KNOWN
    row = next((row for row in KNOWN if sha256 in row['files']), None)
    return _published(row['steps'], tuple(row['shifts']), None) if row else ()


def _shared(root):
    from .sampling_assets import cache_root
    machine = json.loads(io_path(Path(root) / 'machine.json').read_text(encoding='utf-8'))
    return None if machine.get('device_backend') == 'mps' else cache_root(machine['model_root'])


def lacking(root, tables):
    """How many bytes of them are not here; 0 where that cannot be known, as before anything is installed. The names are those
    of our own list and only their sizes are looked at: a hundred files are a hundred looks (`bring` checks every path it writes)."""
    if not tables:
        return 0
    try:
        shared = _shared(root)
        return sum(row['bytes'] for table in tables for row in table['files'] if not _here(Path(shared) / row['file'], row)) if shared else 0
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def _here(path, row):
    try:
        return io_path(path).stat().st_size == row['bytes']
    except OSError:
        return False


def fetch(root, tables, progress, check):
    """Fetch them, once the acceleration is here. `progress(done)`: bytes. It never fails: a video fetches what is missing. One
    who stops it now keeps the acceleration, which is whole."""
    from .sampling_assets import bring
    if not lacking(root, tables):
        return
    try:
        bring(Path(root), None, _shared(root), tables, progress=lambda told: progress(told['done']), interrupted=check)
    except Exception as error:
        # Its text can hold an address or a folder; the log goes into reports.
        logging.warning('[FreeVideo] The sampling tables of this acceleration were not fetched (%s)', type(error).__name__)
