"""A Mac video that stopped part-way is made again from the passes it had finished, when the same request is sent again.

The engine of a Mac takes only a new folder, so a stopped run is not gone on with where it lies (stopped_run does that on
the other computers): its files are taken over into the new run's folder at once, before anything else can fail, and a run
that stops again can so be gone on with in its turn. Kept by a stopped run: the whole first pass (preview.MAC_FILES, the
files a preview keeps), and after the last step the finished latents. A pass counts only with its record, which is written
after it and says what it was made with and which bytes its files are: files that are not those (a computer that went off while
they were on their way to the disk) are no pass, and all is made again. Before a pass is used, what it was made with is compared
with what this request would make.
Torch-free.
"""
import json
import os
from pathlib import Path
import shutil

from .preview import MAC_FILES

FIRST, SAMPLED = 'first-pass', 'latents'
# What each pass needs beside it. The fastest mode draws its pixels from the features of its last step.
NEEDS = {FIRST: MAC_FILES, SAMPLED: ('latents.pt', 'latents.json', 'engine-request.json', 'conditioning.pt')}
FEATURES = 'pixel-features.pt'
ENCODED = 'video.encoding.json'
# What an attempt says of itself beside its passes.
SAID = ('video.request.json', ENCODED, 'video.engine.json', 'video.encoding.log', 'video.engine.log', 'video.lora.log')


def _there(folder, *names):
    return all((folder / name).is_file() and (folder / name).stat().st_size for name in names)


def passes(artifacts):
    """The finished passes in this folder, by their files alone: the furthest first."""
    artifacts = Path(artifacts)
    try:
        return [name for name in (SAMPLED, FIRST) if not artifacts.is_symlink() and _there(artifacts, *NEEDS[name])]
    except OSError:
        return []


def _sound(artifacts, name):
    """Whether the files of this pass are the ones its record was written for."""
    from .input_cache import digest
    try:
        said = json.loads((artifacts / (name + '.json')).read_text(encoding='utf-8'))
        files = dict(said['files'], **{'conditioning.pt': said['first_pass_identity']['conditioning_sha256']})
        return name + '.pt' in files and all(digest(artifacts / file) == known for file, known in files.items()
                                             if file in (name + '.pt', FEATURES, 'conditioning.pt'))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def kept(run):
    """Whether the same request sent again could go on from something this run has finished."""
    return bool(passes(Path(run) / 'video.artifacts'))


def usable(run):
    """The same, looked at closely: with the bytes of the files. For what a page says."""
    artifacts = Path(run) / 'video.artifacts'
    return any(_sound(artifacts, name) for name in passes(artifacts))


def find(output_directory, key, now=None):
    """The run to go on from, or None: the last one of the identical request that finished a pass. One that stopped before
    it had taken anything over is passed by; one that is still running, or has its video, leaves nothing to go on with."""
    from . import stopped_run
    try:
        for run in stopped_run.runs(output_directory, key, now):
            if not stopped_run.ended(run):
                return None
            if kept(run):
                return run
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def take(stopped, output):
    """Give a new run the passes `stopped` finished; False where there are none, or they cannot be brought over.

    Links where the disk allows them: the stopped run keeps its own files, so nothing here may be written into; what is
    not used is removed first (`drop`). A record comes after what it describes, as when it was made."""
    stopped, output = Path(stopped), Path(output)
    source, artifacts = stopped / 'video.artifacts', output.with_suffix('.artifacts')
    found = [name for name in passes(source) if _sound(source, name)]
    if not found:
        return False
    names = ['conditioning.pt', 'engine-request.json', *([FEATURES] if SAMPLED in found and _there(source, FEATURES) else []),
             *(name + suffix for name in found for suffix in ('.pt', '.json'))]
    pairs = [(source / name, artifacts / name) for name in names]
    if (stopped / ENCODED).is_file():
        pairs.insert(0, (stopped / ENCODED, output.with_suffix('.encoding.json')))
    made = []
    try:
        for old, new in pairs:
            made.append(new)
            try:
                os.link(old, new)
            except OSError:
                shutil.copyfile(old, new)
        return True
    except OSError:
        for path in made:
            path.unlink(missing_ok=True)
        return False


def start_over(run):
    """Make room in this run's own folder for a second attempt: the engine of a Mac takes no folder with files of an earlier one.
    What the first said stays beside it for the report; what it had made goes."""
    run = Path(run)
    artifacts = run / 'video.artifacts'
    if artifacts.is_dir() and not artifacts.is_symlink():
        shutil.rmtree(artifacts)
    (run / 'video.mp4').unlink(missing_ok=True)
    for name in SAID:
        if (run / name).is_file():
            os.replace(run / name, run / name.replace('video.', 'video.before-repair.'))


def drop(artifacts, *names):
    """Remove passes that are not used: their records first, so that none ever stands beside another pass."""
    for name in names:
        for suffix in ('.json', '.pt'):
            (Path(artifacts) / (name + suffix)).unlink(missing_ok=True)
    if SAMPLED in names:
        (Path(artifacts) / FEATURES).unlink(missing_ok=True)


def key_of(cache, key):
    """The name of this text and its media in the store of encoded inputs, with that of the encoder they are for; None where
    the store is not used."""
    try:
        return cache.identity + '/' + cache.receipt(key).name if cache else None
    except OSError:
        return None


def encoded(output, key):
    """The receipt of the taken-over conditioning when it is of this same text, media and encoder (`key`); else None, with
    the file out of the encoder's way."""
    output = Path(output)
    artifacts, receipt = output.with_suffix('.artifacts'), output.with_suffix('.encoding.json')
    try:
        if key is not None and json.loads((artifacts / 'engine-request.json').read_text(encoding='utf-8')).get('conditioning_key') == key:
            before = json.loads(receipt.read_text(encoding='utf-8'))
            if isinstance(before, dict) and _there(artifacts, 'conditioning.pt'):
                return dict(before, output=str(artifacts / 'conditioning.pt'), cache_hit=True, load_seconds=0., work_seconds=0.,
                            torch_peak_allocated_bytes=0, torch_peak_reserved_bytes=0)
    except (OSError, ValueError, AttributeError):
        pass
    for path in (artifacts / 'conditioning.pt', receipt):
        path.unlink(missing_ok=True)
    return None


def _content(value):
    """A record without the places of files that are named by their content as well."""
    if isinstance(value, list):
        return [_content(item) for item in value]
    if not isinstance(value, dict):
        return value
    left = [name for name, digest in (('path', 'sha256'), ('snapshot', 'snapshot_sha256')) if value.get(digest)]
    return {name: _content(item) for name, item in value.items() if name not in left}


def _continued(value):
    """What the request goes on from. An ending that is read from a finished file again is that file, at these sizes."""
    if value is None:
        return None
    tail = value.get('tail')
    if isinstance(tail, dict):
        value = dict(value, tail={name: tail.get(name) for name in ('source_id', 'canvas', 'first', 'base')})
    return _content(value)


def record(value):
    """What a pass was made with, for its record."""
    from .macos_stages import first_pass_identity
    return dict(first_pass_identity=first_pass_identity(value), made_with=json.loads(json.dumps(dict(
        step_cache=value.get('step_cache'), fast_tier=value.get('fast_tier'), hide_tail_frames=value.get('hide_tail_frames') or 0,
        original_audio=_content(value.get('original_audio')), continuation=_continued(value.get('continuation'))))))


def keep(artifacts, name, value, metrics):
    """Write the record of a pass whose file is there. One that cannot say what it was made with is no pass to go on from,
    and no reason to stop the video."""
    from .input_cache import digest
    from .monitoring import save
    artifacts = Path(artifacts)
    try:
        files = [name + '.pt', *([FEATURES] if name == SAMPLED and _there(artifacts, FEATURES) else [])]
        made = dict(record(value), files={file: digest(artifacts / file) for file in files})
    except (OSError, KeyError, TypeError, ValueError):
        made = {}
    save(artifacts / (name + '.json'), dict(metrics, **made))


def _differs(receipt, expected, plan, name):
    """The first thing this pass was made with that the request has otherwise, or None."""
    from .decode_resume import first_difference
    if not isinstance(receipt, dict) or not isinstance(receipt.get('first_pass_identity'), dict):
        return 'record'
    found = (first_difference(receipt['first_pass_identity'], expected['first_pass_identity'])
             or first_difference(receipt.get('made_with') or {}, expected['made_with']))
    if found:
        return found
    counts = [plan['base_steps']] + ([plan['refine_steps']] if name == SAMPLED and plan['enabled'] else [])
    rows = receipt.get('sampling_passes')
    if (not isinstance(rows, list) or not all(isinstance(row, dict) and isinstance(row.get('step_seconds'), list) for row in rows)
            or [len(row['step_seconds']) for row in rows] != counts):
        return 'steps'
    return None


def go_on(value, artifacts, result, stages):
    """The stages that are left when this request goes on from a pass that was taken over: all of them where none matches."""
    plan, expected, differs = value['sampling'], None, None
    again = (value.get('continuation') or {}).get('tail') is not None       # its ending is encoded again by the second pass
    for name in passes(artifacts):
        if name == SAMPLED and (again or value.get('fast_tier') is not None and not (artifacts / FEATURES).is_file()):
            continue
        try:
            receipt = json.loads((artifacts / (name + '.json')).read_text(encoding='utf-8'))
            expected = expected or record(value)
            different = _differs(receipt, expected, plan, name)
        except (OSError, KeyError, TypeError, ValueError):
            different = 'record'
        if different is not None:
            differs = differs or different
            continue
        rows = list(receipt['sampling_passes'])
        result.update(sampling_passes=rows, step_seconds=[each for row in rows for each in row['step_seconds']])
        if name == SAMPLED:
            result.update(sampling_reused=True, **({'latent_upscale': receipt['latent_upscale']} if 'latent_upscale' in receipt else {}))
            print(json.dumps(dict(event='decode_resume', source='stopped_run')), flush=True)
            left = ['decode']
        else:
            drop(artifacts, SAMPLED)
            result.update(first_pass_reused=True, first_pass_source='stopped_run')
            print(json.dumps(dict(event='first_pass_reused', source='stopped_run', completed_steps=plan['base_steps'],
                                  total=plan['total_steps'])), flush=True)
            left = stages[stages.index('upscale'):]
        result['resumed_run'] = dict(reuse_sampling=name == SAMPLED, reuse_first_pass=name == FIRST)
        return left
    drop(artifacts, SAMPLED, FIRST)
    # For the log and the diagnostic report only: the name of what differs, never what it is.
    result['resumed_run'] = dict(reuse_sampling=False, reuse_first_pass=False, mismatch=True, differs=differs or 'files')
    print(json.dumps(dict(event='stopped_run_mismatch', differs=differs or 'files')), flush=True)
    return stages
