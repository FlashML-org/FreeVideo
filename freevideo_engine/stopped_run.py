"""A text-only video that stopped after its first pass is made again in the same run folder, from that first pass.

Only a request without media, adapters, continuation or upscaling looks for one, and only its most recent run of the
identical request counts. Anything in doubt (still running, finished, no complete first pass) starts a new folder. The
engine checks the retained files again and samples the first pass itself when they do not match.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import time

from .decode_resume import refine_checkpoint_complete
from .interrupted_runs import _owner_alive

RECORD = 'comfy-request.json'
FOLDER = re.compile(r'[0-9a-f]{32}')
LOGS = ('generate.log', 'video.encoding.log', 'video.engine.log', 'video.lora.log')


def text_only(first=None, last=None, references=None, loras=None, conditioning=None, assets=None):
    """Whether the node was given no media, adapter or encoded conditioning (comfy_media.export would return {})."""
    if first is not None or last is not None or conditioning is not None or references or loras:
        return False
    if not assets:
        return True
    return (not any(value is not None for value in assets.get('_connected', {}).values())
            and not set(assets) - {'_connected', '_audio_use', 'version'})


def identity(source, **request):
    """One request as made by one installed engine: any changed setting or engine file is another request."""
    code = [(path.name, path.stat().st_size, path.stat().st_mtime_ns)
            for path in sorted((Path(source) / 'freevideo_engine').glob('*.py'))]
    value = json.dumps(dict(request, code=code), sort_keys=True, default=str)
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _resumable(run):
    record = run / RECORD
    state = json.loads(record.read_text(encoding='utf-8'))
    output, artifacts = run / 'video.mp4', run / 'video.artifacts'
    if output.exists() or state.get('status') == 'reused' or _owner_alive(state, record.stat().st_mtime):
        return False
    if (artifacts / 'latents.pt').exists() or artifacts.is_symlink():
        return False
    if any(not (artifacts / name).is_file() or not (artifacts / name).stat().st_size
           for name in ('refine-input.pt', 'video.json', 'conditioning.pt')):
        return False
    return refine_checkpoint_complete(json.loads((run / 'video.engine.json').read_text(encoding='utf-8')))


def find(output_directory, key, now=None):
    """The folder to continue in, or None. Looks at runs of today and yesterday (UTC)."""
    now = time.time() if now is None else now
    try:
        root = Path(output_directory).resolve() / 'FreeVideo'
        matches = []
        for age in (0, 86400):
            day = root / time.strftime('%Y-%m-%d', time.gmtime(now - age))
            if not day.is_dir() or day.is_symlink():
                continue
            for run in day.iterdir():
                if not FOLDER.fullmatch(run.name) or run.is_symlink():
                    continue
                try:
                    record = run / RECORD
                    if json.loads(record.read_text(encoding='utf-8')).get('request_identity') == key:
                        matches.append((record.stat().st_mtime, run))
                except (OSError, ValueError, AttributeError):
                    continue
        if not matches:
            return None
        run = max(matches)[1]
        return run if _resumable(run) else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def set_aside(run):
    """Keep the stopped attempt's logs under other names, so progress is not read from them again."""
    for name in LOGS:
        path = Path(run) / name
        if path.is_file():
            os.replace(path, path.with_name('stopped-%d.%s' % (time.time_ns(), name)))


def conditioning(destination, condition, encoding):
    """The stopped run's own encoded prompt, as its encoding receipt, when it encoded this same text with this same
    encoder; else None, with a leftover file moved out of the encoder's way."""
    destination, condition = Path(destination), Path(condition)
    if not condition.is_file():
        return None
    try:
        before = json.loads(condition.with_name('encode.json').read_text(encoding='utf-8'))
        receipt = json.loads(destination.with_suffix('.encoding.json').read_text(encoding='utf-8'))
        if (receipt.get('success') is True and condition.stat().st_size
                and all(before.get(name) == encoding.get(name) for name in ('prompt', 'encoder', 'comfy_root', 'model_paths'))):
            return dict(receipt, cache_hit=True, load_seconds=0., work_seconds=0.,
                        torch_peak_allocated_bytes=0, torch_peak_reserved_bytes=0)
    except (OSError, ValueError, AttributeError):
        pass
    os.replace(condition, condition.with_name('conditioning.stopped-%d.pt' % time.time_ns()))
    return None
