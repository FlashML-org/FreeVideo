"""Where this installation came from, for a report: the version used before this one, and the days its engine was made.

A fresh installation and one that was updated may start at different speeds, and only the person could say which it is.
Versions and days only: no path, no name, nothing of what was made."""
import json
import os
from pathlib import Path
import re
import time

from .long_paths import io_path

VERSION = re.compile(r'\d{1,4}(?:\.\d{1,5}){1,3}(?:[-.]?(?:rc|dev|beta)[-.]?\d{1,4})?')


def _day(seconds):
    return time.strftime('%Y-%m-%d', time.gmtime(seconds))


def _version(value):
    return value if isinstance(value, str) and VERSION.fullmatch(value) else None


def app(launcher_root):
    """{state: 'new'|'updated', from: version}: 'new' is the first version the launcher noted here. {} when it noted nothing,
    or notes several builds and not which of them came before."""
    from .update_rollback import _came_from, _last, entries
    rows, last = entries(launcher_root), _last(launcher_root)
    now = next((row for row in rows if row['revision'] == last), None)
    if now is None:
        return {}
    came = _came_from(rows, now)
    if came is not None and _version(came.get('product_version')):
        return {'state': 'updated', 'from': came['product_version']}
    if isinstance(now.get('from'), str):
        return {'state': 'updated'}
    return {'state': 'new'} if len(rows) == 1 else {}


def engine(root):
    """{made, set_up}: the day the engine's own Python folder was made, and the day setup last finished in it."""
    out = {}
    try:
        machine = json.loads(io_path(Path(root) / 'machine.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        machine = {}
    machine = machine if isinstance(machine, dict) else {}
    try:
        out['made'] = _day(os.stat(io_path(Path(root) / 'envs' / 'unified' / 'pyvenv.cfg')).st_mtime)
    except (OSError, ValueError, OverflowError):
        pass
    run = re.search(r'(?:^|[\\/])(\d{4})(\d\d)(\d\d)T\d{6}Z', machine['setup_run']) if isinstance(machine.get('setup_run'), str) else None
    if run:
        out['set_up'] = '-'.join(run.groups())
    return out


def collect(root, launcher_root):
    out = {}
    for key, value in (('app', lambda: app(launcher_root)), ('engine', lambda: engine(root))):
        try:
            found = value()
        except Exception:   # noqa: BLE001 - a report without it is still a report
            found = {}
        if found:
            out[key] = found
    return out


def clean(value):
    """What may leave with a report, from a value read back: fixed words, versions and days."""
    value = value if isinstance(value, dict) else {}
    out = {}
    said = value.get('app') if isinstance(value.get('app'), dict) else {}
    if said.get('state') in ('new', 'updated'):
        out['app'] = {'state': said['state'], **({'from': said['from']} if _version(said.get('from')) else {})}
    said = value.get('engine') if isinstance(value.get('engine'), dict) else {}
    days = {key: said[key] for key in ('made', 'set_up') if isinstance(said.get(key), str) and re.fullmatch(r'\d{4}-\d\d-\d\d', said[key])}
    if days:
        out['engine'] = days
    return out
