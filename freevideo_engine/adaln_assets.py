"""Portable AdaLN model assets. Validation and installation stay Torch-free.

Producer hardware/software describe where constants were evaluated; they are
not dependencies of a stored tensor. The contract, weights, exact timestep rows
and tensor layout are dependencies. Never substitute a different schedule.
"""
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import struct
import time
from . import disk_space

CONTRACT = 'minimax-h3-adaln-silu-linear-3x6-v1'
FORMAT = 'freevideo-adaln-v2'
SLIM_FORMAT = 'freevideo-fp8-slim-v1'
# The int8 export keeps the slim layout and its AdaLN tables; only matrices differ.
SLIM_FORMATS = (SLIM_FORMAT, 'freevideo-int8-slim-v1')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     allow_nan=False).encode()).hexdigest()


def file_hash(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


_REAL = {}                  # folder: (when it was asked, where it really leads)
REAL_SECONDS = 2


def _real(folder):
    """Where a folder leads, asked once in REAL_SECONDS: the files of a model are looked at by the dozen."""
    key, now = str(folder), time.monotonic()
    kept = _REAL.get(key)
    if kept is None or now - kept[0] >= REAL_SECONDS or not folder.is_absolute():
        if len(_REAL) > 64:
            _REAL.clear()
        kept = _REAL[key] = now, folder.resolve()
    return kept[1]


def asset_path(root, name, *, look=False):
    """Where an asset lies, which is never outside `root`. `look`: only to see whether it is there. Each path is then not followed from the
    disk's root again; what is written, or read to be used, asks without it."""
    if not isinstance(name, str):
        raise ValueError('Invalid AdaLN asset path')
    parts = PurePosixPath(name)
    if (not isinstance(name, str) or not name or '\\' in name or ':' in name
            or parts.is_absolute() or any(p in ('..', '.') for p in name.split('/'))):
        raise ValueError('Invalid AdaLN asset path')
    root = _real(Path(root)) if look else Path(root).resolve()
    path = root.joinpath(*parts.parts)
    try:
        (_followed(path) if look else path.resolve()).relative_to(root)
    except ValueError as error:
        raise ValueError('AdaLN asset escapes the cache') from error
    return path


def _followed(path):
    """path.resolve() for a file in a folder just asked about: only one that is a link itself leads elsewhere."""
    try:
        here = os.lstat(path)
    except OSError:
        return _real(path.parent) / path.name
    if stat.S_ISLNK(here.st_mode) or getattr(here, 'st_file_attributes', 0) & 0x400:        # a reparse point of Windows
        return path.resolve()
    return _real(path.parent) / path.name


def tensor_header(path):
    """Bounded structural check, including payload length, before any mapping."""
    with Path(path).open('rb') as stream:
        prefix = stream.read(8)
        if len(prefix) != 8:
            raise ValueError('Truncated AdaLN tensor header')
        size = struct.unpack('<Q', prefix)[0]
        if not 2 <= size <= 16 * 1024 * 1024:
            raise ValueError('Invalid AdaLN tensor header size')
        header = json.loads(stream.read(size))
        payload = Path(path).stat().st_size - 8 - size
    end = 0
    entries = {k: v for k, v in header.items() if k != '__metadata__'}
    for row in sorted(entries.values(), key=lambda v: v['data_offsets'][0]):
        begin, stop = row['data_offsets']
        shape = row['shape']
        width = {'BF16': 2, 'F32': 4, 'F16': 2}.get(row['dtype'])
        if (width is None or any(type(v) is not int or v < 1 for v in shape)
                or begin != end or stop - begin != math.prod(shape) * width):
            raise ValueError('Invalid AdaLN tensor layout')
        end = stop
    if not entries or end != payload:
        raise ValueError('Truncated or oversized AdaLN tensor payload')
    return entries


def projection_groups(manifest):
    sources = manifest.get('adaln_sources', {})
    rows = sources.get('groups', [r for r in manifest['groups'] if r['group'].startswith('adaln/')])
    return sorted(rows, key=lambda r: r['group'])


def sources_present(cache, manifest):
    """Whether the original projections are in this cache (a full installation, or a slim one that fetched them):
    every listed file at its size. Size only, no hashing; computing from them checks them as before."""
    rows = projection_groups(manifest)
    try:
        return bool(rows) and all(asset_path(Path(cache), row['file'], look=True).stat().st_size == row['bytes'] for row in rows)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def weight_identity(manifest):
    roots = [r for r in manifest['groups'] if r['group'] == 'root']
    if len(roots) != 1:
        raise ValueError('AdaLN needs one root weight group')
    # Export records the hash of just the time embedding tensors. Legacy caches
    # conservatively bind their whole root group until an export supplies it.
    embedding = manifest.get('adaln_sources', {}).get('embedding_sha256', roots[0]['sha256'])
    return digest({'embedding': embedding, 'projections':
                   [(r['group'], r['sha256']) for r in projection_groups(manifest)]})


def identity(weights, timesteps, channels, dtype='BF16'):
    if (not timesteps or type(channels) is not int or channels <= 0 or dtype not in ('BF16', 'F32')
            or any(not row or row != sorted(set(row)) or any(not math.isfinite(v) for v in row)
                   for row in timesteps)):
        raise ValueError('Invalid AdaLN schedule or layout')
    return dict(format=FORMAT, contract=CONTRACT, weights=weights,
                timesteps=timesteps, channels=channels, dtype=dtype,
                modality_rows=3, components=6)


def directory(value):
    return 'adaln-tables-v2-' + digest(value)[:24]


def receipt(path):
    """What this small file says of the table beside it; None when it is missing, empty, cut short or of another kind."""
    try:
        row = json.loads(Path(path).read_text(encoding='utf-8'))
        return dict(bytes=int(row['bytes']), sha256=str(row['sha256']))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def own_folder(root, value):
    """Make `root` the folder of the tables of this identity, whatever its identity.json said before.

    One that cannot be read says nothing against the tables beside it: each is checked by its own receipt. One that names
    other tables does: their receipts go, so that each is made or fetched again, and nobody has to clear the folder."""
    from .monitoring import save
    root = Path(root)
    marker = root / 'identity.json'
    try:
        known = json.loads(marker.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        known = None
    if known == value:
        return
    if known is not None:
        for other in root.glob('*.json'):
            if re.fullmatch('[0-9]{2,}[.]json', other.name):
                other.unlink(missing_ok=True)
    try:
        save(marker, value, durable=True)
    except OSError:
        if known is not None:       # it would go on naming other tables
            raise
        # Held by another program, or a folder that is read only: the tables are checked one by one all the same.


def check_table(path, row, expected, *, verify_hash=True):
    if not Path(path).is_file() or Path(path).stat().st_size != row['bytes']:
        raise ValueError('AdaLN table integrity failure (missing or wrong size): ' + str(path))
    if verify_hash and file_hash(path) != row['sha256']:
        raise ValueError('AdaLN table integrity failure: ' + str(path))
    header = tensor_header(path)
    steps = expected['timesteps']
    if set(header) != {'step_%d' % i for i in range(len(steps))}:
        raise ValueError('AdaLN table schedule length mismatch')
    for i, times in enumerate(steps):
        item = header['step_%d' % i]
        if (item['dtype'] != expected['dtype'] or
                item['shape'] != [len(times) * expected['modality_rows'], expected['channels'] * 6]):
            raise ValueError('AdaLN table shape or dtype mismatch')


def validate_catalog(manifest, count):
    """Return every required asset row; no file I/O, Torch or device probing."""
    tables = manifest.get('adaln_tables', [])
    slim = manifest.get('format') in SLIM_FORMATS
    sources = projection_groups(manifest)
    for row in sources:
        if (row['file'] != row['group'] + '.safetensors' or
                not re.fullmatch(r'adaln/[0-9]{2}', row['group']) or
                not isinstance(row.get('sha256'), str) or not re.fullmatch('[0-9a-f]{64}', row['sha256']) or
                type(row.get('bytes')) is not int or row['bytes'] <= 0):
            raise ValueError('Invalid original AdaLN source identity')
    if slim and ({r['group'] for r in sources} != {'adaln/%02d' % i for i in range(count)}
                 or len(sources) != count or not tables):
        raise ValueError('Slim model is missing AdaLN source identities or complete tables')
    result, seen = [], set()
    for table in tables:
        value = table['identity']
        expected = identity(weight_identity(manifest), value['timesteps'], value['channels'], value['dtype'])
        if value != expected or table['directory'] != directory(value) or table['directory'] in seen:
            raise ValueError('AdaLN model asset identity mismatch')
        seen.add(table['directory'])
        files = table['files']
        if len(files) != count or {r['index'] for r in files} != set(range(count)):
            raise ValueError('Incomplete AdaLN model asset set')
        for row in files:
            if (row['file'] != table['directory'] + '/%02d.safetensors' % row['index']
                    or not re.fullmatch('[0-9a-f]{64}', row['sha256']) or row['bytes'] <= 0):
                raise ValueError('Invalid AdaLN model asset receipt')
            result.append((row, value))
    return result


def optional_table(expected, manifest):
    """Select only exact, published constants; LoRA/clock changes cannot match."""
    catalog = json.loads(Path(__file__).with_name('prepared_models.json').read_text(encoding='utf-8'))
    from .beside_install import banks as beside
    banks = [catalog.get('optional_adaln', {})] + catalog.get('optional_adaln_sets', []) + beside()
    match = next(((bank, table) for bank in banks for table in bank.get('tables', [])
                  if table['identity'] == expected), None)
    if match is None:
        return None
    optional, table = match
    if (not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', optional.get('repo', ''))
            or not re.fullmatch('[0-9a-f]{40}', optional.get('revision', ''))):
        raise ValueError('Optional sampling preset has no pinned source')
    validate_catalog(dict(manifest, adaln_tables=[table]), len(projection_groups(manifest)))
    prefix = optional['prefix']
    asset_path(Path('.'), prefix)
    return dict(table, download={key: optional[key] for key in ('repo', 'revision', 'prefix', 'modelscope') if key in optional})


def _download_plan(root=None):
    from . import network
    from .paths import data_root
    root = Path(root) if root is not None else data_root()
    plan = network.installed_plan()
    machine = root / 'machine.json'
    if not plan and machine.is_file():
        installed = json.loads(machine.read_text(encoding='utf-8'))
        plan = installed.get('network', {}) or {}
        if not plan and installed.get('setup_run'):
            setup = Path(installed['setup_run']) / 'plan.json'
            if setup.is_file():
                plan = json.loads(setup.read_text(encoding='utf-8')).get('network', {}) or {}
    plan.setdefault('download_settings_path', str(root / 'download-settings.json'))
    plan.setdefault('sources', {}).setdefault('models', [{'id': 'official'}, {'id': 'hf-mirror'}])
    return plan


def download_table(root, table, index):
    """Fetch a missing small table, preserving partials and user network choices.

    A network failure must propagate, not fall back to downloading 26 GB of
    projection weights. Valid locally computed tables are handled by TableCache
    before reaching this function: a table or receipt that is here all the same is not whole,
    and is replaced (the table is set aside first).
    """
    from . import network
    from .monitoring import save
    from .provision import model_headers
    row = next(r for r in table['files'] if r['index'] == index)
    path = asset_path(root, '%02d.safetensors' % index)
    marker = path.with_suffix('.json')
    remaining = sum(r['bytes'] for r in table['files'] if
                    not asset_path(root, '%02d.safetensors' % r['index']).is_file())
    if disk_space.free_bytes(root) < remaining + 64 * 1024**2:
        raise ValueError('Not enough disk space to prepare this sampling preset. Existing files retained.')
    plan = _download_plan()
    remote = table['download']
    from .sampling_assets import mirrored
    source = mirrored(remote, row)
    total = sum(r['bytes'] for r in table['files'])
    before = sum(r['bytes'] for r in table['files'] if r['index'] < index)
    event = ('reference_assets_download' if table.get('task') in ('ref2va_audio', 'ref2va_av')
             else 'sampling_preset_download')
    def progress(done, size, speed, **kwargs):
        print(json.dumps(dict(event=event, steps=len(table['identity']['timesteps']),
            done_bytes=before+done, total_bytes=total, bytes_per_second=speed)), flush=True)
    progress(0, row['bytes'], 0.)
    network.download(network.model_urls(plan, source), path, row['sha256'], progress,
        network=plan, keep_going=network.REQUEST_WAITS, size=row['bytes'], category=network.model_family(source), headers_for=model_headers, keep_partial=True,
        replace_wrong=True, stall_seconds=30, slow_seconds=15, low_speed_limit=64 * 1024)
    check_table(path, row, table['identity'])
    save(marker, dict(bytes=row['bytes'], sha256=row['sha256']))
    progress(row['bytes'], row['bytes'], 0.)
    return row


def restore_projections(cache, manifest):
    """Opt-in by requesting an unsupported schedule or an AdaLN-changing LoRA.

    The normal eight-step model never calls this. Restore only the optional
    projection files from an immutable published revision, with bounded writes.
    Existing bytes and original package metadata are never overwritten.
    """
    from . import network
    rows = projection_groups(manifest)
    if not rows:
        raise ValueError('This model has no original AdaLN projection source')
    missing = []
    for row in rows:
        path = asset_path(cache, row['file'])
        if path.exists():
            if path.stat().st_size != row['bytes'] or file_hash(path) != row['sha256']:
                raise ValueError('Optional AdaLN source changed; retained: ' + str(path))
        else:
            missing.append(row)
    if not missing:
        return rows
    remote = manifest.get('adaln_sources', {}).get('download', {})
    if (not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', remote.get('repo', ''))
            or not re.fullmatch('[0-9a-f]{40}', remote.get('revision', ''))):
        raise ValueError('This schedule/LoRA needs original AdaLN weights. Reuse a full prepared cache; '
                         'the slim package has no pinned recovery source.')
    needed = sum(r['bytes'] for r in missing)
    if disk_space.free_bytes(cache) < needed + 1024**3:
        raise ValueError('This schedule/LoRA needs %.2f GiB of optional AdaLN weights; '
                         'insufficient disk space. Existing model and request retained.' % (needed / 1024**3))
    print(json.dumps({'event': 'adaln_sources_required', 'bytes': needed,
                      'reason': 'Requested schedule or LoRA changes precomputed modulation',
                      'files': len(missing), 'revision': remote['revision']}), flush=True)
    from .provision import model_headers
    plan = _download_plan()
    prefix = remote.get('prefix', 'cache')
    asset_path(cache, prefix)  # Validate before constructing a remote URL.
    # These files take minutes: give the page byte progress, at most once a
    # second and at every file boundary.
    shown = [0.]
    def report(done, speed, force=False):
        now = time.monotonic()
        if force or now - shown[0] >= 1:
            shown[0] = now
            print(json.dumps(dict(event='adaln_sources_download', done_bytes=done, total_bytes=needed,
                                  bytes_per_second=speed)), flush=True)
    before = 0
    report(0, 0., True)
    for row in missing:
        source = dict(repo=remote['repo'], revision=remote['revision'], file=prefix+'/'+row['file'])
        network.download(network.model_urls(plan, source), asset_path(cache, row['file']), row['sha256'],
                         lambda done, size, speed, **_: report(before + min(done, row['bytes']), speed),
                         size=row['bytes'], headers_for=model_headers, network=plan, keep_going=network.REQUEST_WAITS, category='models',
                         stall_seconds=30, slow_seconds=15, low_speed_limit=64 * 1024)
        before += row['bytes']
        report(before, 0., True)
    return rows
