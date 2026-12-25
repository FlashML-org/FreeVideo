"""Opening a FreeVideo project: what it holds, and whether this computer can make each shot again bit for bit.

``summary(path, home)`` reads a project folder or packed .fvproj without extracting it, checks every hash, and
compares each shot's recipe with this installation:
- model files by their receipts (verified-models.json, trusted only while size, times and inode are unchanged),
  the latent upscaler by its pinned hash; nothing is read again;
- LoRA files by name in the given LoRA folders (hashed, they are small);
- the engine version and the machine (GPU model, capability, driver, CUDA, torch).
A shot is "same" only when all of these match; otherwise the differences say what would change the result.
Bit-identical repeats are promised only for the same machine and the same request.
"""
import json
from pathlib import Path

from . import project_file as pf


def _json(path):
    try:
        value = json.loads(Path(path).read_text('utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def machine_now(home):
    """This computer's MACHINE values, from the installation's kernel capability record (no GPU is touched)."""
    from .project_export import machine_of
    machine = _json(Path(home) / 'machine.json')
    record = _json(machine.get('kernel_capabilities') or Path(home) / 'kernel-capabilities.json')
    hardware = dict((record.get('identity') or {}).get('hardware') or record.get('hardware') or {})
    return machine_of(hardware)


def relative_name(name):
    """A model or LoRA name as a project file may give it: a relative path with / separators that stays inside the
    folder it is looked up in. Anything else (absolute, .., a drive, a backslash) names no file of this computer."""
    from pathlib import PurePosixPath
    if not isinstance(name, str) or not name or len(name) > 512 or '\\' in name or '\x00' in name:
        return False
    pure = PurePosixPath(name)
    return not pure.is_absolute() and bool(pure.parts) and all(part not in ('..', '.', '') for part in pure.parts) \
        and ':' not in pure.parts[0]


def models_now(home, names):
    """[{'name', 'sha256'|'git_blob'}] for the model names a recipe lists, as this installation has them."""
    from .project_export import _fingerprint_matches
    home = Path(home)
    receipts = _json(home / 'verified-models.json')
    machine = _json(home / 'machine.json')
    roots = [home / 'models'] + [Path(value) for value in (machine.get('model_root'),) if isinstance(value, str)]
    rows = []
    for name in names:
        if name == 'latent-upscaler':
            try:
                from .two_pass import UPSCALER
                rows.append(dict(name=name, sha256=UPSCALER['sha256']))
            except Exception:  # noqa: BLE001 - an engine without the two-pass upscaler
                rows.append(dict(name=name, sha256=None))
            continue
        row = dict(name=name, sha256=None)
        for root in roots if relative_name(name) else ():
            path = root / name
            receipt = receipts.get(str(path)) or {}
            if path.is_file() and receipt and _fingerprint_matches(path, receipt):
                if receipt.get('sha256'):
                    row['sha256'] = receipt['sha256']
                elif receipt.get('git_blob'):
                    row['git_blob'] = receipt['git_blob']
                break
        rows.append(row)
    return rows


def loras_now(names, folders, known=None):
    """`known`: the hashes already computed for this project, by path; a file is read once for all of its shots."""
    found, known = [], {} if known is None else known
    for name in names:
        for folder in folders if relative_name(name) else ():
            path = Path(folder) / name
            if path.is_file():
                if path not in known:
                    known[path] = pf.file_sha256(path)
                found.append(dict(name=name, sha256=known[path]))
                break
    return found


def summary(path, home, *, lora_folders=()):
    """{'name', 'contains_prompts', 'same_machine', 'shots': [{'id', 'label', 'video', 'seconds', 'same',
    'differences'}]}; raises project_file.ProjectError when the project does not hold together."""
    from . import __version__
    loaded = pf.read(path)
    project, machine = loaded['project'], machine_now(home)
    shots, checks, hashes = [], {}, {}
    for row in project['shots']:
        recipe = loaded['recipes'][row['id']]
        if row['recipe'] not in checks:       # shots may name one recipe
            checks[row['recipe']] = pf.verify(recipe,
                          models_now=models_now(home, [m.get('name') for m in recipe.get('models') or []]),
                          loras_now=loras_now([l.get('name') for l in recipe.get('loras') or []], lora_folders, hashes),
                          engine_now=dict(version=__version__), machine_now=machine or {})
        check = checks[row['recipe']]
        shots.append(dict(id=row['id'], label=row.get('label'), video=row.get('video'),
                          seconds=(recipe.get('resolved') or {}).get('seconds'), **check))
    return dict(name=project.get('name'), contains_prompts=bool(project.get('contains_prompts')),
                timeline=project.get('timeline') is not None, shots=shots,
                same_machine=bool(shots) and all(shot['same'] for shot in shots))


def lora_folders_of(home):
    """The managed ComfyUI's LoRA folder, while LoRAs still live there."""
    try:
        from .comfy_service import installed
        record = installed(home)
    except Exception:  # noqa: BLE001 - the service module needs the Linux launcher layout
        record = None
    folder = Path(record['root']) / 'models' / 'loras' if record else None
    return [folder] if folder and folder.is_dir() else []


# ----- opened from the desktop -----------------------------------------------------------------------------------

OPENED = 'opened-projects'
OPENED_KEEP = 20
OPENED_SECONDS = 7 * 24 * 3600
OPENED_ID = r'[0-9a-f]{32}'


def register_opened(path, home, *, lora_folders=None, now=None):
    """Check a project the user opened and keep its summary under a random id for the page, which reads it with
    GET /freevideo/project-file/opened/<id>. The page never sends a file path, so it cannot read other files.
    Only the newest few summaries are kept, none older than a week. Returns the id."""
    import os
    import secrets
    import time
    now = time.time() if now is None else now
    folder = Path(home) / OPENED
    folder.mkdir(parents=True, exist_ok=True)
    value = summary(path, home, lora_folders=lora_folders_of(home) if lora_folders is None else lora_folders)
    value.update(path=str(Path(path).resolve()), opened_at=now)
    identity = secrets.token_hex(16)
    pf.write_json(folder / (identity + '.json'), value)
    os.chmod(folder / (identity + '.json'), 0o600)
    entries = sorted(folder.glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True)
    for index, entry in enumerate(entries):
        if index >= OPENED_KEEP or now - entry.stat().st_mtime > OPENED_SECONDS:
            entry.unlink(missing_ok=True)
    return identity


def read_opened(home, identity):
    import re
    if not isinstance(identity, str) or not re.fullmatch(OPENED_ID, identity):
        return None
    value = _json(Path(home) / OPENED / (identity + '.json'))
    return value or None


def add_routes(routes, home):
    """GET /freevideo/project-file/opened/<id>: the summary of a project opened from the desktop (read-only)."""
    from aiohttp import web

    @routes.get('/freevideo/project-file/opened/{identity}')
    async def opened(request):
        value = read_opened(home(), request.match_info['identity'])
        if value is None:
            return web.json_response({'error': {'code': 'not_found', 'message': 'This project is no longer open. '
                                                'Open the project file again.'}}, status=404,
                                     headers={'Cache-Control': 'no-store'})
        return web.json_response(value, headers={'Cache-Control': 'no-store'},
                                 dumps=lambda v: json.dumps(v, ensure_ascii=False))
