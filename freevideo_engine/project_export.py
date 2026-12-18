"""Build FreeVideo project files from the library: each saved video becomes a shot with its recipe.

The recipe is assembled from what the run already recorded, nothing is generated again:
- video.request.json: the seed, the size, frames and seconds, the sampling plan's steps, the preview flag and
  the engine version (runtime_code);
- prompt.txt: the prompt;
- media.json: the input pictures and clips and the LoRA files, each with its sha256;
- the model files the run loaded (profile.engine.base/checkpoint, encoding.encoder), whose sha256 comes from the
  installation's verified-models.json receipts when the file is unchanged (size, times and inode), so no model is
  read again; a file without a valid receipt is listed with sha256 null (hash_models=True computes it);
- comfy-request.json: the video a continuation started from.

Writing goes to a folder the user chose. The result says contains_prompts so the page can tell the user that
the project file carries the prompts (the library's own privacy rules do not reach a file the user saved).
"""
import json
import os
from pathlib import Path
import re

from . import project_file as pf

LIBRARY_ID = re.compile(r'\d{4}-\d{2}-\d{2}/[0-9a-f]{32}')
INPUT_ROLES = ('first', 'last', 'middle', 'references')
REFERENCE_EXTRAS = ('kind', 'early_steps', 'sound', 'guide', 'voice_only', 'keep_source_audio', 'use', 'range',
                    'segment', 'frame', 'start')
MODEL_SUFFIXES = ('.safetensors', '.gguf', '.bin', '.pt', '.pth')
RECIPE_NAME = 'recipe.json'
# Options of the engine's command that only say where files are; the files themselves are in inputs and output.
RUN_LEFT_OUT = ('--prompt-file', '--out')
RUN_LOCATIONS = ('--media', '--conditioning', '--continue-from', '--continuation-snapshot', '--refine-from',
                 '--upscale-from')
LOCATION = re.compile(r'(/|\\\\|[A-Za-z]:[\\/])')


class ExportError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _json(path):
    try:
        value = json.loads(Path(path).read_text('utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def work_folder(output_root, library_id):
    if not isinstance(library_id, str) or not LIBRARY_ID.fullmatch(library_id):
        raise ExportError('bad_work', 'A saved video id looks like 2026-11-17/<32 hex digits>')
    root = (Path(output_root) / 'FreeVideo').resolve()
    folder = (root / library_id).resolve()
    if root not in folder.parents or not (folder / 'video.mp4').is_file():
        raise ExportError('work_missing', 'The saved video %s is not in the library' % library_id)
    return folder


def library_id_of(output_root, value):
    try:
        relative = Path(value).resolve().relative_to((Path(output_root) / 'FreeVideo').resolve())
    except (OSError, ValueError, TypeError):
        return None
    identity = '/'.join(relative.parts[:2])
    return identity if len(relative.parts) == 3 and relative.name == 'video.mp4' and LIBRARY_ID.fullmatch(identity) else None


# ----- model identity -------------------------------------------------------------------------------------------

def _fingerprint_matches(path, row):
    """The same test the installer uses (storage.fingerprint): unchanged size, times and inode."""
    try:
        from .storage import fingerprint
        return all(row.get(key) == value for key, value in fingerprint(path).items())
    except Exception:  # noqa: BLE001 - an unreadable file simply has no trusted receipt
        return False


def model_rows(report, *, install=None, hash_models=False):
    """[{'name', 'size', 'sha256', 'source'}] for the model files this run loaded. Names are relative to the
    models folder, so the same model compares equal on another machine. Receipts are read from the installation
    that ran it (``install``, from the run's --root) and from the folder above models/."""
    engine = (report.get('profile') or {}).get('engine') or {}
    encoder = (report.get('encoding') or {}).get('encoder')
    paths = [value for value in (engine.get('base'), engine.get('checkpoint'), encoder) if isinstance(value, str)]
    rows, receipts = [], {}
    if install:
        receipts.update(_json(Path(install) / 'verified-models.json'))
    for value in paths:
        location = Path(value)
        head, sep, _ = str(location).replace('\\', '/').partition('/models/')
        if not sep:
            continue
        models = Path(head) / 'models'
        receipts = dict(_json(Path(head) / 'verified-models.json'), **receipts)
        if not location.exists():
            rows.append(dict(name=location.relative_to(models).as_posix(), size=None, sha256=None, source='missing'))
            continue
        files = sorted(p for p in location.rglob('*') if p.is_file() and p.suffix.lower() in MODEL_SUFFIXES) \
            if location.is_dir() else [location]
        for path in files:
            receipt = receipts.get(str(path)) or receipts.get(str(path.resolve())) or {}
            trusted = bool(receipt) and _fingerprint_matches(path, receipt)
            digest = receipt.get('sha256') if trusted else None
            blob = receipt.get('git_blob') if trusted and not digest else None
            source = 'receipt' if digest or blob else None
            if not source and hash_models:
                digest, source = pf.file_sha256(path), 'hashed'
            row = dict(name=path.relative_to(models).as_posix(), size=path.stat().st_size, sha256=digest, source=source)
            if blob:
                row['git_blob'] = blob
            rows.append(row)
    upscale = ((report.get('video') or {}).get('latent_upscale') or {})
    if isinstance(upscale.get('checkpoint_sha256'), str):
        rows.append(dict(name='latent-upscaler', size=None, sha256=upscale['checkpoint_sha256'], source='report'))
    return rows


def machine_of(hardware):
    """The parts of a hardware record that decide a bit-identical repeat (project_file.MACHINE); capability as a
    list so that a recipe and this computer compare equal after a JSON round trip."""
    if not isinstance(hardware, dict):
        return None
    value = {key: hardware.get(key) for key in pf.MACHINE}
    if isinstance(value['capability'], (list, tuple)):
        value['capability'] = list(value['capability'])
    return value if any(v is not None for v in value.values()) else None


# ----- one work --------------------------------------------------------------------------------------------------

def run_of(command):
    """What the engine was started with, from a run's saved command: [[option, value or True]] in order, without
    file locations (an option whose value is a path keeps only its name), so two runs on different folders or
    machines compare equal exactly when the engine was asked for the same thing."""
    if not isinstance(command, list) or 'generate' not in command or not all(isinstance(part, str) for part in command):
        return None
    arguments, pairs, index = command[command.index('generate') + 1:], [], 0
    while index < len(arguments):
        option, value = arguments[index], True
        index += 1
        if not option.startswith('--'):
            continue
        if index < len(arguments) and not arguments[index].startswith('--'):
            value = arguments[index]
            index += 1
        if option in RUN_LOCATIONS or (value is not True and LOCATION.match(value)):
            value = True
        if option not in RUN_LEFT_OUT:
            pairs.append([option, value])
    return pairs


def continuation_source(report):
    """Where a continuation took the video it goes on from, as its run recorded it: 'saved' (the tail latents the
    source kept, exact) or 'encoded' (its MP4's last frames and sound encoded again, lossy: an older video, a file
    replaced, a saved tail that did not fit); None when the run continued nothing."""
    continuation = report.get('continuation') if isinstance(report, dict) else None
    if not isinstance(continuation, dict):
        return None
    return 'encoded' if continuation.get('context') == 'encoded' else 'saved'


def recipe_from_work(output_root, library_id, *, hash_models=False, rehash=True):
    """(recipe document, {project media path: source file}) for one saved video.

    The work's own recipe.json (recipe.py), when it has one, gives the request as it was submitted; else the
    request is put together from what the run recorded. ``rehash=False`` takes an input's hash from the run's
    record instead of reading the file again (right after the run, which checked it)."""
    folder = work_folder(output_root, library_id)
    report = _json(folder / 'video.request.json')
    if not report:
        raise ExportError('no_recipe', 'The saved video %s has no generation record (imported or too old)' % library_id)
    media = {}

    def store(path, known=None):
        source = Path(path)
        digest = known if not rehash and isinstance(known, str) and pf.SHA256.fullmatch(known) else pf.file_sha256(source)
        relative = 'media/%s%s' % (digest, source.suffix.lower()
                                    if re.fullmatch(r'\.[a-z0-9]{1,8}', source.suffix.lower()) else '')
        media[relative] = source
        return relative

    prompt = None
    for name in ('prompt.txt', 'video.artifacts/prompt.txt'):
        try:
            prompt = (folder / name).read_text('utf-8').strip()
            break
        except OSError:
            continue
    geometry = report.get('geometry') or {}
    plan = report.get('sampling_plan') or {}
    params = dict(prompt=prompt, width=geometry.get('width'), height=geometry.get('height'),
                  seconds=geometry.get('requested_seconds') or geometry.get('seconds'), seed=report.get('seed'))
    if isinstance(plan.get('base_steps'), int):
        params['sampling'] = dict(two_pass=bool(plan.get('enabled')), base_steps=plan['base_steps'],
                                  **({'refine_steps': plan['refine_steps']} if plan.get('enabled') and
                                     isinstance(plan.get('refine_steps'), int) else {}))
    if report.get('preview'):
        params['preview'] = True
    if report.get('first_frame_reference'):
        params['first_frame_reference'] = True

    inputs, loras, request_media = [], [], {}
    record = _json(folder / 'media.json')
    for role in INPUT_ROLES:
        value = record.get(role)
        rows = value if isinstance(value, list) else [value] if isinstance(value, dict) else []
        for row in rows:
            if not isinstance(row, dict) or not Path(str(row.get('path'))).is_file():
                raise ExportError('input_missing', 'An input of %s is no longer on this computer' % library_id)
            relative = store(row['path'], row.get('sha256'))
            if row.get('sha256') and relative.split('/')[1].split('.')[0] != row['sha256']:
                raise ExportError('input_changed', 'An input of %s changed after it was used' % library_id)
            extra = {key: row[key] for key in REFERENCE_EXTRAS if key in row}
            # An older request recorded only the path: the file is taken as it is now.
            inputs.append(dict(role=role, media=relative, checked=bool(row.get('sha256')), **extra))
            entry = dict(path=relative, **extra)
            if role in ('first', 'last'):
                request_media[role] = entry
            else:
                request_media.setdefault(role, []).append(entry)
    for row in record.get('loras') or []:
        if isinstance(row, dict):
            loras.append(dict(name=Path(str(row.get('path'))).name, strength=row.get('strength', 1.),
                              alpha=row.get('alpha'), size=row.get('bytes'), sha256=row.get('sha256')))
    if request_media:
        params['media'] = request_media
    if loras:
        params['loras'] = [dict(name=row['name'], strength=row['strength']) for row in loras]

    continue_from = None
    request = _json(folder / 'comfy-request.json')
    command = request.get('command') if isinstance(request.get('command'), list) else []
    install = command[command.index('--root') + 1] if '--root' in command[:-1] else None
    if '--continue-from' in command[:-1]:
        parent = library_id_of(output_root, command[command.index('--continue-from') + 1])
        continue_from = dict(work=parent) if parent else dict(work=None)
        if parent:
            params['continue_from'] = dict(library=parent)
    upscaled = report.get('upscaled_preview')
    if isinstance(upscaled, dict) and upscaled.get('output'):
        parent = library_id_of(output_root, upscaled['output'])
        continue_from = dict(refine_of=parent)

    frames = geometry.get('frames')
    run = run_of(command)
    started = dict(pair for pair in run or [])
    factor = started.get('--upscale-factor')
    try:
        factor = float(factor) if isinstance(factor, str) else None
    except ValueError:
        factor = None
    resolved = dict(seed=report.get('seed'), width=geometry.get('width'), height=geometry.get('height'),
                    frames=frames, fps=geometry.get('fps'), seconds=geometry.get('seconds'),
                    two_pass=plan.get('enabled'), base_steps=plan.get('base_steps'),
                    refine_steps=plan.get('refine_steps') if plan.get('enabled') else None,
                    preview=bool(report.get('preview')), attention=((report.get('profile') or {}).get('engine') or {}).get('attention'),
                    step_cache=started.get('--step-cache') if isinstance(started.get('--step-cache'), str) else None,
                    fast_mode=started.get('--fast-mode') if isinstance(started.get('--fast-mode'), str) else None,
                    upscale_factor=factor, hide_tail=True if started.get('--hide-tail') else None,
                    continuation_source=continuation_source(report))
    code = report.get('runtime_code') or {}
    engine = dict(version=code.get('version'), code=code.get('files_sha256'))
    output = dict(media=store(folder / 'video.mp4'))
    task, source, notes, parts = dict(v=1, kind='video', params={k: v for k, v in params.items() if v is not None}), 'record', (), None
    kept = _json(folder / RECIPE_NAME)
    if kept.get('format') == pf.RECIPE_FORMAT and kept.get('source') in ('request', 'converted') \
            and isinstance(kept.get('request'), dict) and isinstance(kept['request'].get('params'), dict):
        # The request as it was submitted says more than the record does (the level, each part's words); only its
        # media are named the project's way, by content, since the files it names stay on this computer.
        task = json.loads(json.dumps(kept['request']))
        task['params'].pop('media', None)
        if request_media and task.get('kind') == 'video':
            task['params']['media'] = request_media
        source, notes, parts = kept['source'], kept.get('notes') or (), kept.get('parts')
    document = pf.recipe(task, resolved={k: v for k, v in resolved.items() if v is not None},
                         models=model_rows(report, install=install, hash_models=hash_models), loras=loras, engine=engine,
                         inputs=inputs, output=output, continue_from=continue_from, work=library_id,
                         created_at=_json(folder / 'comfy-request.json').get('created_at'),
                         machine=machine_of(report.get('runtime_hardware')), source=source, run=run,
                         notes=notes if isinstance(notes, (list, tuple)) else (),
                         parts=parts if isinstance(parts, list) else None)
    return document, media


# ----- timeline --------------------------------------------------------------------------------------------------

def timeline_from_editor(output_root, editor_project, store, shot_of):
    """The editor project with each clip's source replaced by {'kind': 'media', 'path': 'media/...'} and, for a
    library video, 'shot' naming its shot. store(path) adds a file and returns its project path; shot_of(id)
    returns the shot id for a library video (adding the shot). A source that cannot be found stops the export."""
    timeline = json.loads(json.dumps(editor_project))
    root = Path(output_root).resolve()

    def resolve(source):
        kind, identity = source.get('kind'), source.get('id')
        if kind == 'work':
            path = work_folder(root, identity) / 'video.mp4'
            return path, shot_of(identity)
        if kind == 'generated' and isinstance(identity, str):
            relative = Path(identity)
            path = (root / relative).resolve()
            if relative.is_absolute() or '..' in relative.parts or root not in path.parents or not path.is_file():
                raise ExportError('clip_missing', 'A clip of the timeline is not in the output folder')
            identity = library_id_of(root, path)
            return path, shot_of(identity) if identity else None
        if kind == 'import' and isinstance(identity, str) and re.fullmatch(r'[0-9a-f]{8,64}', identity):
            folder = root / 'FreeVideo' / '.editor' / 'imports' / identity
            for name in ('source.bin', 'preview.mp4'):
                if (folder / name).is_file():
                    return folder / name, None
        raise ExportError('clip_missing', 'A clip of the timeline is no longer on this computer')

    for track in timeline.get('tracks') or []:
        for clip in (track.get('clips') or []) if isinstance(track, dict) else []:
            source = clip.get('source') if isinstance(clip, dict) else None
            if isinstance(source, dict) and source.get('kind') in ('work', 'generated', 'import'):
                path, shot = resolve(source)
                clip['source'] = dict(kind='media', path=store(path), **({'shot': shot} if shot else {}))
    return timeline


# ----- the whole project -----------------------------------------------------------------------------------------

def export(target, output_root, *, name, works=(), editor_project=None, hash_models=False, app=None):
    """Write a project file folder at ``target`` from saved videos and/or an editor project.
    Returns project_file.write's report: {'path', 'shots', 'media_bytes', 'contains_prompts'}."""
    from . import __version__
    shots, ids = [], {}
    extra_media = {}

    def shot_of(library_id):
        if library_id not in ids:
            document, media = recipe_from_work(output_root, library_id, hash_models=hash_models)
            ids[library_id] = 's%d' % (len(ids) + 1)
            shots.append(dict(id=ids[library_id], recipe=document, media=media))
        return ids[library_id]

    def store(path):
        relative = 'media/%s%s' % (pf.file_sha256(path), Path(path).suffix.lower()
                                    if re.fullmatch(r'\.[a-z0-9]{1,8}', Path(path).suffix.lower()) else '')
        extra_media[relative] = Path(path)
        return relative

    for library_id in works:
        shot_of(library_id)
    timeline = None
    if editor_project is not None:
        timeline = timeline_from_editor(output_root, editor_project, store, shot_of)
    if not shots and timeline is None:
        raise ExportError('empty', 'Choose saved videos or a timeline to put in the project')
    for relative, source in extra_media.items():
        pf.add_media(target, source)
    report = pf.write(target, name=name, shots=shots, timeline=timeline,
                      app=dict(app or {}, name='FreeVideo', version=__version__))
    # Shots whose model files could not all be identified cannot promise the same result on reopening.
    report['unverified_shots'] = sorted(shot['id'] for shot in shots
                                        if any(not (row.get('sha256') or row.get('git_blob')) for row in shot['recipe']['models']))
    return report
