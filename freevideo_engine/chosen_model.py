"""The model a request is made with: the installation's own, or another one that was installed beside it.

machine.json names the installation's own prepared weights in `cache`. Others stand in `models`:
    {"h3": {"cache": folder, "loras": {"pika-8": {"path": file, "shifts": [6, 3]}},
            "sparse": {"path": settings file, "frames": [200, 300]}}}
A request carries the names only. An acceleration LoRA is part of the choice, not one of the person's own: it is put on
before theirs, at full strength, and neither their list nor the record of a video counts it as one."""
import json
from pathlib import Path
import sys


class NotInstalled(ValueError):
    """The named model or its LoRA is not on this computer (any more)."""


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
        row = (entry.get('loras') or {}).get(lora)
        if not isinstance(row, dict) or not isinstance(row.get('path'), str):
            raise NotInstalled('This acceleration LoRA is not installed: ' + str(lora))
        if not io_path(Path(row['path'])).is_file():
            raise NotInstalled('The file of this acceleration LoRA is missing: ' + str(lora))
        arguments += ['--model-lora', row['path']]
        if row.get('shifts') is not None:
            from .base_model import HYBRID, shifts
            both = shifts(HYBRID, row['shifts'])
            arguments += ['--shifts', *('%g' % both[key] for key in ('video_shift', 'audio_shift'))]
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


def names(machine, arguments):
    """(model, lora) that a saved `generate` command was made with; ('', '') for the installation's own model."""
    from .comfy_bridge import argument
    cache, path = argument(arguments, '--cache'), argument(arguments, '--model-lora')
    if cache is None:
        return '', ''
    for name, entry in (machine.get('models') or {}).items():
        if isinstance(entry, dict) and entry.get('cache') == cache:
            if path is None:
                return name, ''
            for lora, row in (entry.get('loras') or {}).items():
                if isinstance(row, dict) and row.get('path') == path:
                    return name, lora
    raise NotInstalled('The model this video was started with is not installed any more')


def lora_row(path):
    """The acceleration LoRA as the first row of the LoRA request."""
    from .media_request import digest_receipt
    source = Path(path).expanduser().resolve(strict=True)
    if not source.is_file() or not source.stat().st_size:
        raise ValueError('The acceleration LoRA is empty or not a file')
    return dict(path=str(source), sha256=digest_receipt(source), bytes=source.stat().st_size, strength=1., alpha=None)
