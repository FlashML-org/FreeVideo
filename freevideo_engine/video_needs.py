"""What this computer lacks for a video, said in one place for every page that offers to download it.

A video is made with a model and with what every model needs beside it: the text encoder, the decoders and the upscaler. A first
start installs none of them. Setup brings the installation's own model with the rest; a model of the acceleration page comes
without the rest. So a request lacks one of three:
    ''        nothing: it can be made
    'shared'  it is made with a model that is here, and only the rest is missing (bootstrap's --only shared)
    'own'     it is made with the installation's own model, which is not here (a whole setup; what is here is not taken again)
None says that it is not known now, as while the computer has not been looked at or a file is held: that is never "it is not here".
Whether the rest is here is seen on the files, never written down: another setup, or a file removed by hand, changes it."""
import json
from pathlib import Path

from .base_model import none_installed
from .long_paths import io_path

STEPS = ('fast_mode', 'base_steps', 'two_pass', 'refine_steps', 'step_cache', 'upscale_factor')     # accel_use._row reads these


def _record(root):
    try:
        value = json.loads(io_path(Path(root) / 'machine.json').read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def shared_rows(root, record):
    """[(row, path, whether it is here)] of the files that every video needs, by their sizes."""
    from .bootstrap import installation_model_files, model_target
    folders = Path(record.get('model_root') or Path(root) / 'models/vdn'), Path(record.get('encoder_model_root') or Path(root) / 'models/encoder')
    found = []
    for row in installation_model_files(None, None, False, folders[0], shared=True):
        path = Path(model_target(row, *folders))
        try:
            there = io_path(path).stat().st_size == row['bytes']
        except OSError:
            there = False
        found.append((row, path, there))
    return found


def shared_left(root, record):
    """How many bytes of those files are not here."""
    return sum(row['bytes'] for row, _, there in shared_rows(root, record) if not there)


def needs(root, values=None, at=''):
    """'' , 'shared', 'own' or None for a request with these steps (none: the recommended ones), of the quality level `at` where the page
    names one. A record that cannot be read lacks nothing: the page stays as it is, and the request says what is wrong."""
    record = _record(root)
    if record is None or not none_installed(record):
        return ''
    if record.get('device_backend') == 'mps' or not record.get('models'):
        return 'own'                # a Mac makes videos with the installation's own model only
    try:
        lacks_own = _lacks_own(root, record, values or {}, at)
    except Exception:               # noqa: BLE001 - the set or the levels cannot be read just now
        return None
    return 'own' if lacks_own else 'shared' if shared_left(root, record) else ''


def _lacks_own(root, record, values, at):
    from . import accel_use, levels
    from .chosen_model import OWN
    level = levels.kept(root, at) if at else None
    if level:                       # a model that it names and that is not here is a download of the level's own, said beside it
        return level['request'].get('model') in (None, '', OWN)
    return not accel_use.models_for(root, record, values) <= set(record['models'])


def least(root, record=None):
    """The same for a page that knows of no request, the launcher or Settings: what is lacking for the level that lacks least. With ''
    videos can be made; what another level lacks is said where that one is chosen. `record`: machine.json's, where it is read already."""
    record = _record(root) if record is None else record
    if record is None or not none_installed(record):
        return ''
    if record.get('device_backend') == 'mps' or not record.get('models'):
        return 'own'
    from . import accel_use, levels
    asks, unknown = [], False
    for read in (lambda: [level['request'] for level in levels.here(root).listing()['levels'] if level['usable'] and level['request']],
                 lambda: [accel_use.request(root) or {}],                       # the set in use, which may be no level
                 lambda: [dict(model=accel_use.model_for(root, record, {}))]):  # and the recommended one
        try:
            asks += read()
        except Exception:           # noqa: BLE001 - as above
            unknown = True
    if any(one.get('model') in record['models'] for one in asks):
        return 'shared' if shared_left(root, record) else ''
    return None if unknown else 'own'


def check(root, machine):
    """Stop a video that lacks one of the two before it begins, in words the page knows (failure/advice.ts). `machine`: as
    chosen_model.choose returned it, which names the prepared weights of the model that makes this video."""
    if not none_installed(machine):
        return
    if not machine.get('cache'):
        if least(root, machine) is None:        # the set that was chosen could not be read, so the video went without it
            raise ValueError('ACCELERATION_NOT_KNOWN: The chosen acceleration cannot be read right now. Try again.')
        raise ValueError('VIDEO_MODEL_MISSING: The video model is not installed yet. Download it, then generate again.')
    if shared_left(root, machine):
        raise ValueError('VIDEO_FILES_MISSING: Files that every video needs are not downloaded yet. Download them, then generate again.')


def left(root, lacks):
    """About how many bytes the download of this takes; None where that is not known."""
    from .bootstrap import first_download_bytes
    try:
        if lacks == 'shared':
            return shared_left(root, _record(root) or {})
        return first_download_bytes(root) if lacks == 'own' else None
    except (KeyError, OSError, TypeError, ValueError):
        return None


def asked(root, query):
    """The answer to a page, for the steps in its query: {video}, whether that one can be made, and where the installation has no
    model of its own {needs, bytes} too: what other steps lack may be something else, so the page asks again when they change."""
    from . import engine_install
    if not engine_install.installed(root) and engine_install.read(root)['state'] == 'installing':
        return dict(video=False, needs='own', bytes=None)       # a first start takes no model: said before a press, not after it
    record = _record(root)
    if record is None or not none_installed(record):
        return dict(video=True)
    values = {key: query[key] for key in STEPS if query.get(key)}
    if 'two_pass' in values:
        values['two_pass'] = values['two_pass'] not in ('0', 'false')
    # A page that says no steps asks whether any video can be made; a run that stopped for want of the installation's own model asks for that.
    lacks = 'own' if query.get('model') == 'own' else needs(root, values, str(query.get('set') or '')[:200]) if values else least(root, record)
    if lacks is None:
        return dict(video=True, unread=True)    # not known now: the page stays as it is and asks again
    return dict(video=not lacks, needs=lacks, bytes=left(root, lacks))
