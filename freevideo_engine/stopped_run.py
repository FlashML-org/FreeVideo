"""A video that stopped part-way is made again from what it had finished, when the same request is sent again.

Kept by then: every finished step of the first pass, the whole first pass with the second one's finished steps, or all of
the sampling. A text-only request goes on in the stopped run's own folder; one with pictures, videos, sounds or LoRAs is
known only once its media are in its new folder (their content is compared), so it takes the stopped run's files over
there (`take`). Only the most recent run of the identical request counts, a continuation and an upscale never
look for one, and anything in doubt (still running, finished, nothing kept) starts from the beginning. The engine
checks the retained files again and starts over itself when they do not match.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import time

from .decode_resume import completed_sampling, refine_checkpoint_complete
from .interrupted_runs import _owner_alive

RECORD = 'comfy-request.json'
FOLDER = re.compile(r'[0-9a-f]{32}')
# What a stopped run may have kept in its artifacts, and the request that names it.
KEPT = ('first-pass-step.pt', 'refine-input.pt', 'refine-progress.pt', 'latents.pt', 'video.json')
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


def _conditioned(request):
    """Whether the conditioning a taken-over result was made with is still where its request names it: a run stopped
    before it had written its own."""
    try:
        return Path(json.loads(request.read_text(encoding='utf-8'))['conditioning']).is_file()
    except (OSError, ValueError, KeyError, TypeError):
        return False


def anything_kept(run):
    """Whether the same request sent again could go on from something `run` has made so far (find() looks closer)."""
    artifacts = Path(run) / 'video.artifacts'
    try:
        return any((artifacts / name).is_file() and (artifacts / name).stat().st_size for name in KEPT[:-1])
    except OSError:
        return False


def _resumable(run):
    record = run / RECORD
    state = json.loads(record.read_text(encoding='utf-8'))
    output, artifacts = run / 'video.mp4', run / 'video.artifacts'
    if output.exists() or state.get('status') == 'reused' or _owner_alive(state, record.stat().st_mtime):
        return False
    if artifacts.is_symlink():
        return False
    kept = lambda *names: all((artifacts / name).is_file() and (artifacts / name).stat().st_size for name in names)
    if kept('first-pass-step.pt'):
        return True
    if not kept('video.json') or not (kept('conditioning.pt') or _conditioned(artifacts / 'video.json')):
        return False
    try:
        receipt = json.loads((run / 'video.engine.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    if (artifacts / 'latents.pt').exists():
        return kept('latents.pt') and completed_sampling(receipt)
    return kept('refine-input.pt') and refine_checkpoint_complete(receipt)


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


def take(stopped, run):
    """Give `run` (a new folder) what the stopped run of the same request kept; False when nothing came over.

    Links where the disk allows them: the stopped run keeps its own files and report. Nothing here is trusted by the
    engine, which compares every one with the request before it goes on from it.
    """
    stopped, run = Path(stopped), Path(run)
    artifacts = run / 'video.artifacts'
    pairs = [(stopped / 'video.artifacts' / name, artifacts / name) for name in KEPT]
    pairs.append((stopped / 'video.engine.json', run / 'video.engine.json'))
    try:
        artifacts.mkdir()
    except OSError:
        return False   # not this function's folder: what is in it stays
    try:
        for source, target in pairs:
            if not source.is_file():
                continue
            try:
                os.link(source, target)
            except OSError:
                shutil.copyfile(source, target)
        return True
    except OSError:
        shutil.rmtree(artifacts, ignore_errors=True)
        (run / 'video.engine.json').unlink(missing_ok=True)
        return False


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
