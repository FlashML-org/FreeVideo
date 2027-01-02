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
KEPT = ('first-pass-step.pt', 'refine-input.pt', 'refine-progress.pt', 'latents.pt', 'video.json', 'kept.engine.json', 'kept.video.json')
# The receipt of the attempt and its request that a file belongs to: the run's own, or put back beside it (put_back).
RECEIPTS = (('video.engine.json', 'video.json'), ('kept.engine.json', 'kept.video.json'))
REFUSED = 'video.refused.json'       # the report of an attempt whose plan was refused (set_aside)
LOGS = ('generate.log', 'video.encoding.log', 'video.engine.log', 'video.lora.log')


def text_only(first=None, last=None, references=None, loras=None, conditioning=None, assets=None):
    """Whether the node was given no media, adapter or encoded conditioning (comfy_media.export would return {})."""
    if first is not None or last is not None or conditioning is not None or references or loras:
        return False
    if not assets:
        return True
    return (not any(value is not None for value in assets.get('_connected', {}).values())
            and not set(assets) - {'_connected', '_audio_use', 'version'})


def _code(source):
    return [(path.name, path.stat().st_size, path.stat().st_mtime_ns)
            for path in sorted((Path(source) / 'freevideo_engine').glob('*.py'))]


def _chosen(root, machine):
    """What this installation makes a request with that names it not: the usual model, the acceleration in use, and what the
    quality levels and the saved sets say. Sent again, a request takes these as they are then."""
    from . import chosen_model
    from .accel_sets import Sets
    kept = Sets(root).read()
    using = kept.get('using') or {}
    return [chosen_model.usual(machine), chosen_model.usual(machine, own=True), using.get('at'), using.get('stack'),
            kept.get('levels'), [(row['uid'], row['stack']) for row in kept['sets']]]


def chosen_as_now(root, at):
    """Whether the set a request was queued with (its `at`, '' for none) is the one a request sent now would take."""
    from . import accel_use
    from .accel_sets import Sets
    try:
        return not accel_use.shown() or (at or '') == ((Sets(root).read().get('using') or {}).get('at') or '')
    except OSError:
        return False


def made_by(source, root, machine, resources):
    """The part of a request's identity that is not the request's own: the engine and the settings of the installation."""
    from .output_settings import command_option
    value = json.dumps([_code(source), str(root), machine['python'], resources, command_option(root), _chosen(root, machine)],
                       sort_keys=True, default=str)
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def goes_on(output_directory, run):
    """Whether the request of this stopped run, sent again as it was, would go on from what is finished. Read when it is to
    be said, not when the run stops: files are cleaned up, a day passes, FreeVideo is updated."""
    from . import macos_resume
    from .comfy_bridge import installation, source_root
    from .resource_settings import read
    try:
        state = json.loads((Path(run) / RECORD).read_text(encoding='utf-8'))
        key = state.get('request_identity')
        if not key or not state.get('made_by'):
            return False
        root, machine = installation()
        backend = machine.get('device_backend', 'cuda')
        if state['made_by'] != made_by(source_root(), root, machine, read(root, backend=backend)):
            return False
        if backend != 'mps':
            return find(output_directory, key) is not None
        found = macos_resume.find(output_directory, key)
        return found is not None and macos_resume.usable(found)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def identity(source, **request):
    """One request as made by one installed engine: any changed setting or engine file is another request."""
    value = json.dumps(dict(request, code=_code(source)), sort_keys=True, default=str)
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
        return any((artifacts / name).is_file() and (artifacts / name).stat().st_size for name in KEPT[:4])
    except OSError:
        return False


def ended(run):
    """Whether nothing works on this run any more and it has no video."""
    record = run / RECORD
    state = json.loads(record.read_text(encoding='utf-8'))
    return not ((run / 'video.mp4').exists() or state.get('status') == 'reused' or _owner_alive(state, record.stat().st_mtime))


def _resumable(run):
    artifacts = run / 'video.artifacts'
    if not ended(run) or artifacts.is_symlink():
        return False
    kept = lambda *names: all((artifacts / name).is_file() and (artifacts / name).stat().st_size for name in names)
    if kept('first-pass-step.pt'):
        return True
    sampled = (artifacts / 'latents.pt').exists()
    if not kept('latents.pt' if sampled else 'refine-input.pt'):
        return False
    for (engine, request), folder in zip(RECEIPTS, (run, artifacts)):
        receipt = _read(folder / engine)
        if (kept(request) and (kept('conditioning.pt') or _conditioned(artifacts / request))
                and (completed_sampling(receipt) if sampled else refine_checkpoint_complete(receipt))):
            return True
    return False


def _read(path):
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def receipt_of(retained, complete, destination):
    """(engine receipt, request) in the folder of a retained attempt of `destination` for which `complete` holds, or None."""
    for engine, request in ((Path(destination).with_suffix('.engine.json').name, 'video.json'), RECEIPTS[1]):
        if complete(_read(Path(retained) / engine)):
            return Path(retained) / engine, Path(retained) / request
    return None


def put_back(artifacts, decode, refine):
    """The last attempt failed too. What an earlier one had finished was moved into that one's folder; it comes back to where the same
    request, sent again, looks for it, with the receipt it is checked against. Files this attempt kept itself stay."""
    artifacts = Path(artifacts)
    source, names = (decode, dict(latents='latents.pt')) if decode else (refine, dict(progress='refine-progress.pt', input='refine-input.pt'))
    if not source or (artifacts / 'latents.pt').exists() or (artifacts / 'refine-input.pt').exists():
        return False
    for key, name in (('metrics', 'kept.engine.json'), ('request', 'kept.video.json'), *names.items()):     # the one that is looked for comes last
        target = artifacts / name
        if not source.get(key) or key == 'progress' and target.exists():
            continue
        if key in ('metrics', 'request'):
            target.unlink(missing_ok=True)
        try:
            os.link(source[key], target)
        except OSError:
            temporary = target.with_name(name + '.copy.tmp')
            shutil.copyfile(source[key], temporary)
            os.replace(temporary, target)
    return True


def memory_stop(run, before=None, done=0, total=None, *, estimated=False):
    """Where a video stopped for want of the card's memory, as the page says it; None for every other end. before: what the last run of the
    same request said. done, total: the steps the page was told of. `again`: it stopped at the same place with not a step more.
    estimated: also where the page is told what would fit instead, and where the plan found too little of the card free to begin."""
    report = _read(Path(run) / 'video.request.json')
    if report.get('resource_error') and not estimated:
        return None     # refused or ran out by its estimate: that says what would fit
    rows = _rows(report)
    if not rows and _planned_out(report):       # refused as it was to go on: it stands where the attempt before it stopped
        rows = _rows(_read(Path(run) / REFUSED))
    last = rows[-1] if rows else report.get('encoding_failure') or {}
    if (last.get('failure') or {}).get('kind') != 'gpu_oom' and (last.get('failure') or not _planned_out(report)):
        return None
    said = next((value for row in reversed(rows) if type(value := (row.get('metrics') or {}).get('steps_kept')) is int), 0)
    kept = said if said > 0 and anything_kept(run) else 0
    sampled = (last.get('metrics') or {}).get('sampling_checkpoint_complete') is True
    at = 'prompt' if not rows else 'decode' if sampled or last.get('phase') == 'decode' else 'sample'
    found = dict(at=at, kept=kept)
    if at == 'sample' and type(total) is int and total > 0:
        found.update(step=min(total, max(done or 0, kept) + 1), total=total)
    before = before if isinstance(before, dict) else {}
    return dict(found, again=before.get('at') == at and kept <= (before.get('kept') or 0))


def _rows(report):
    rows = report.get('resource_attempts')
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _planned_out(report):
    """The bytes of the card a plan asked for that was refused before anything was tried, as too little of it was free, although the card as
    a whole has them: others hold it. None for every other refusal: the card is too small, or the computer's own memory is short."""
    found = report.get('resource_error')
    if not isinstance(found, dict) or found.get('insufficient') != ['gpu']:
        return None
    least, kept_free, whole = (found.get('gpu_%s_bytes' % name) for name in ('minimum', 'reserve', 'capacity'))
    if not all(type(value) is int for value in (least, kept_free, whole)):
        return None
    need = least + kept_free + (found.get('unified_host_share_bytes') or 0)
    return need if need <= whole else None


def needed(run):
    """All the bytes of the card this stopped run had at its least, where it was held up for want of room; None where it asked for more than
    there was and how much it takes in all is not known."""
    report = _read(Path(run) / 'video.request.json')
    rows = report.get('resource_attempts') or ()
    last = rows[-1] if isinstance(rows, list) and rows and isinstance(rows[-1], dict) else {}
    if not last.get('failure'):
        return _planned_out(report)
    held = last['failure'].get('held_up')
    used = held.get('used_bytes') if isinstance(held, dict) and held.get('over_bytes') else None
    return used if type(used) is int and used > 0 else None


def last_stop(output_directory, key, run=None):
    """What the last other run of this request said of stopping for memory."""
    other = next((each for each in runs(output_directory, key) if each != Path(run)), None) if key else None
    return said(other) if other is not None else None


def said(run):
    value = _read(Path(run) / RECORD).get('memory_stop')
    return value if isinstance(value, dict) else None


def runs(output_directory, key, now=None):
    """The folders of the runs of this request of today and yesterday (UTC), the last one first."""
    now = time.time() if now is None else now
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
    return [run for _, run in sorted(matches, reverse=True)]


def find(output_directory, key, now=None):
    """The folder to continue in, or None."""
    try:
        run = next(iter(runs(output_directory, key, now)), None)
        return run if run is not None and _resumable(run) else None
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
    # A plan that was refused is asked anew, and what it says then is what counts.
    report, refused = Path(run) / 'video.request.json', Path(run) / REFUSED
    said = _read(report)
    if _planned_out(said) is not None:
        if not _rows(said) and _rows(_read(refused)):
            report.unlink()         # refused once more before anything was tried: where it stands is in the one before
        else:
            os.replace(report, refused)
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
