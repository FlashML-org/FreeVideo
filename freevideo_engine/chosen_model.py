"""The model a request is made with: the installation's own, or another one that was installed beside it.

machine.json names the installation's own prepared weights in `cache`. Others stand in `models`:
    {"h3": {"cache": folder, "loras": {"eight": {"change": file, "sha256": hash, "shifts": [6, 3]},
                                       "four": {"change": file, "sha256": hash, "steps": 4}},
            "sparse": {"path": settings file, "frames": [200, 300]}}}
An acceleration LoRA is a `change`, what it makes of the INT8 weights (weight_delta), or a `path`, the LoRA itself, which
is computed beside them. `steps` is the first-pass count it was made for, 8 when absent (two_pass.first_pass_steps).
A request carries the names only. An acceleration LoRA is part of the choice, not one of the person's own: it is put on
before theirs, at full strength, and neither their list nor the record of a video counts it as one."""
import json
from pathlib import Path
import sys

def _lora_arguments(row):
    """What `generate` is given for one acceleration LoRA of the record; None for a row that names no file.

    A change goes with its hash: a video is not continued, nor an earlier one handed back, with another file of that name."""
    if not isinstance(row, dict):
        return None
    if isinstance(row.get('change'), str) and isinstance(row.get('sha256'), str):
        given = ['--weight-delta', row['change'], row['sha256'], *(['--sampling-tables', row['tables']] if row.get('tables') else [])]
    elif isinstance(row.get('path'), str):
        given = ['--model-lora', row['path']]
    else:
        return None
    if row.get('shifts') is not None:
        from .base_model import HYBRID, shifts
        both = shifts(HYBRID, row['shifts'])
        given += ['--shifts', *('%g' % both[key] for key in ('video_shift', 'audio_shift'))]
    if row.get('renoise'):
        given += ['--renoise', row['renoise']]
    if row.get('points') is not None:
        from .step_grid import points
        given += ['--step-points', ','.join('%g' % n for n in points(row['points']))]
    from .two_pass import TWO_PASS_BASE_STEPS, first_pass_steps
    if first_pass_steps(row.get('steps')) != TWO_PASS_BASE_STEPS:
        given += ['--made-for-steps', str(row['steps'])]
    return given


OWN = 'own'     # asked for by this name: the installation's own weights, whichever model is the usual one


def made_for(arguments):
    """The step count the acceleration LoRA of these `generate` arguments was made for; None when they name none."""
    from .comfy_bridge import argument
    steps = argument(arguments, '--made-for-steps')
    return None if steps is None else int(steps)


def lora_file(arguments):
    """What tells the runs with one acceleration LoRA from those with another (effort_forecast `lora`): the hash of its
    file; for a LoRA that is computed beside the weights, whose record has none, the file itself, which no run is found for."""
    from .comfy_bridge import argument
    if '--weight-delta' in arguments:
        return arguments[arguments.index('--weight-delta') + 2]
    return argument(arguments, '--model-lora')


def step_counts(machine):
    """The first-pass counts, other than the usual one, that the acceleration LoRAs on this computer were made for."""
    from .two_pass import TWO_PASS_BASE_STEPS
    models = machine.get('models')
    rows = [row for entry in (models.values() if isinstance(models, dict) else ()) if isinstance(entry, dict)
            for row in (entry.get('loras') or {}).values() if isinstance(row, dict)]
    return {row['steps'] for row in rows if type(row.get('steps')) is int} - {TWO_PASS_BASE_STEPS}


def _loras(machine, model):
    """{name: row} of the acceleration LoRAs this model can be made with: those of the record, and the LoRAs the person
    added with a link or from this computer, each by its row's name. Those have no entry of their own to go stale: their
    file is where added-loras.json or the page's own list says, and their time shifts are the ones this model has its tables for."""
    from .accel_link import on_this_computer
    from .beside_install import catalog
    from .lora_repo import Added
    rows = dict(((machine.get('models') or {}).get(model) or {}).get('loras') or {})
    known = [package['lora'] for package in ((catalog().get('models') or {}).get(model) or {}).get('packages', {}).values() if package.get('lora')]
    if known and machine.get('root'):
        for name, row in Added(machine['root']).read().items():
            if row.get('file'):
                rows.setdefault(name, dict(path=str(Path(row['folder']) / row['file']), shifts=known[0]['shifts'], published=row['source']['sha256']))
        for name, (path, sha256) in on_this_computer(machine['root']).items():
            rows[name] = dict(path=str(path), shifts=known[0]['shifts'], published=sha256)
    return rows


class NotInstalled(ValueError):
    """The named model or its LoRA is not on this computer (any more)."""


def usual(machine, own=False):
    """(model, lora) for a request that names no model: the one beside_models.json calls the usual one, on a computer where
    all of it is installed; else ('', ''), the installation's own. With `own` the installation's own is wanted, and the
    usual one is taken only where it is that (a first installation has no other weights).

    Where the weights are the installation's own and the usual LoRA could not be fetched by an update, the one that is here goes on.

    machine.json says nothing about this choice: an earlier version reads the record as it always was and goes on with the
    installation's own weights, and would drop a field it does not know."""
    from .beside_install import catalog, instead
    known = catalog()
    default = known.get('default')
    if not default or machine.get('device_backend') == 'mps' or own and not is_own(machine, default['model']):
        return '', ''
    model, lora = default['model'], default.get('lora') or ''
    try:
        choose(machine, model, lora)
    except ValueError:              # not installed, or not whole any more
        if not is_own(machine, model):
            return '', ''
        for other in instead(known, model, lora):
            try:
                choose(machine, model, other)
                return model, other
            except ValueError:
                pass
        raise                       # these weights alone, without their LoRA, make no video in the usual steps
    return model, lora


def is_own(machine, model=None):
    """Whether this model of beside_models.json (any of them without a name) is the installation's own: a first
    installation took it, and what was made for the earlier weights, as the fastest mode, cannot run here."""
    from .prepared_model import catalog
    from .variant_cleanup import variant_at
    if not (machine.get('cache') and machine.get('root')):
        return False
    known = catalog()
    active = variant_at(Path(machine['root']), known, machine['cache'])[0]
    return active is not None and bool(known['variants'][active].get('beside')) and model in (None, active)


def shifts(arguments):
    """The time shifts these arguments of `choose` set, as `sampling_assets.select` reads them; {} for the usual ones."""
    if '--shifts' not in arguments:
        return {}
    begin = list(arguments).index('--shifts')
    return dict(shifts=[float(value) for value in arguments[begin + 1:begin + 3]])


def choose(machine, model='', lora=''):
    """(machine, arguments): the record with that model's weights as `cache`, and what `generate` needs beside it.

    Without a name the very same record and no arguments: a request made as before stays as it was."""
    if not model:
        if lora:
            raise ValueError('An acceleration LoRA belongs to a model')
        return machine, []
    entry = (machine.get('models') or {}).get(model)
    if not isinstance(entry, dict) or not isinstance(entry.get('cache'), str):
        raise NotInstalled('This model is not installed: ' + str(model))
    from .long_paths import io_path
    if not io_path(Path(entry['cache']) / 'manifest.json').is_file():
        raise NotInstalled('The files of this model are missing: ' + str(model))
    arguments = ['--cache', entry['cache']]     # given, so the managed command does not add the installation's own
    if lora:
        row = _loras(machine, model).get(lora)
        given = _lora_arguments(row)
        if given is None:
            raise NotInstalled('This acceleration LoRA is not installed: ' + str(lora))
        if not io_path(Path(given[1])).is_file():
            raise NotInstalled('The file of this acceleration LoRA is missing: ' + str(lora))
        if row.get('published'):
            from .media_request import digest_receipt
            if digest_receipt(given[1]) != row['published']:        # in a folder of the person's: another file can have its name
                raise NotInstalled('The file of this acceleration LoRA is another one now: ' + str(lora))
        arguments += given
    return dict(machine, cache=entry['cache']), arguments


def sparse(machine, model):
    """The sparse attention this model brings, or None: {path of its settings file, settings, frames}.

    It only saves time (sparse_attention), so one that is missing or damaged does not stop the video: the reason is
    logged and the whole attention is used."""
    row = ((machine.get('models') or {}).get(model) or {}).get('sparse') if model else None
    if row is None or machine.get('device_backend') == 'mps':
        return None
    from .long_paths import io_path
    from .sparse_attention import requested
    try:
        file, (least, most) = io_path(Path(row['path'])), row['frames']
        settings = json.loads(file.read_text(encoding='utf-8'))
        requested(settings)
        size = (file.parent / settings['path']).stat().st_size
        if type(least) is not int or type(most) is not int or size != row.get('bytes', size) or not size:
            raise ValueError('not the file that was installed')
    except (OSError, ValueError, KeyError, TypeError) as error:
        print('The sparse attention of this model is not used: %s: %s' % (type(error).__name__, error), file=sys.stderr, flush=True)
        return None
    return dict(path=row['path'], settings=settings, frames=[least, most])


def sparse_for(found, frames, two_pass):
    """Whether `sparse` serves a video that is sampled with this many frames: the lengths it was measured for, and the
    large pass of two."""
    return found is not None and bool(two_pass) and found['frames'][0] <= frames <= found['frames'][1]


def idle(package, seconds, two_pass):
    """Whether this {model, name} of beside_models.json does nothing for a video of so many seconds (None: not known)."""
    from .geometry import geometry
    from .schemes.read import packages
    only = packages()['models'][package['model']]['packages'][package['name']].get('sparse')
    if not only:
        return False
    least, most = only['frames']
    return not two_pass or seconds is not None and not least <= geometry(seconds=seconds)['frames'] <= most


def names(machine, arguments):
    """(model, lora) that a saved `generate` command was made with; ('', '') for the installation's own model."""
    from .comfy_bridge import argument
    cache = argument(arguments, '--cache')
    begin = next((arguments.index(option) for option in ('--weight-delta', '--model-lora') if option in arguments), None)
    if cache is None:
        return '', ''
    for name, entry in (machine.get('models') or {}).items():
        if isinstance(entry, dict) and entry.get('cache') == cache:
            if begin is None:
                return name, ''
            for lora, row in _loras(machine, name).items():
                try:
                    wanted = _lora_arguments(row)
                except ValueError:
                    continue
                if (wanted and list(arguments[begin:begin + len(wanted)]) == wanted
                        and all((option in wanted) == (option in arguments) for option in ('--shifts', '--renoise', '--step-points', '--sampling-tables',
                                                                                              '--made-for-steps'))):
                    return name, lora
    raise NotInstalled('The model this video was started with is not installed any more')


def lora_row(path):
    """The acceleration LoRA as the first row of the LoRA request."""
    from .media_request import digest_receipt
    source = Path(path).expanduser().resolve(strict=True)
    if not source.is_file() or not source.stat().st_size:
        raise ValueError('The acceleration LoRA is empty or not a file')
    return dict(path=str(source), sha256=digest_receipt(source), bytes=source.stat().st_size, strength=1., alpha=None)
