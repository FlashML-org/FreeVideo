"""Pinned prebuilt model selection and access checks, without Torch or Hub SDKs.

The catalog is shipped with the engine, never learned from an unverified remote
manifest. Each CUDA architecture keeps its existing FP8 quantization granularity;
Macs use the ConvRot int8 export (int8 products on Apple M5 and newer).
"""
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import time

from . import execution_paths
from .long_paths import io_path, resolved, plain, plain_errors
from . import network

CATALOG = Path(__file__).with_name('prepared_models.json')
# (connect, total) seconds per pass; slow-network retries stop once the budget is spent.
PREFLIGHT_PASSES = ((5, 12), (10, 30))
PREFLIGHT_SECONDS = 150
BEGUN = 10**9       # bytes of a download that are worth going on with


@plain_errors
def catalog():
    value = json.loads(io_path(CATALOG).read_text(encoding='utf-8'))
    if (value.get('schema_version') != 1 or
            not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', value.get('repo', '')) or
            not re.fullmatch('[0-9a-f]{40}', value.get('revision', ''))):
        raise ValueError('Invalid pinned prepared model catalog')
    for variant in value['variants'].values():
        if not re.fullmatch('[0-9a-f]{40}', variant.get('revision', value['revision'])):
            raise ValueError('Invalid prepared variant revision')
        names = set()
        for row in variant['files']:
            name = row.get('file', '')
            if (not name or '\\' in name or ':' in name or PurePosixPath(name).is_absolute() or
                    any(p in ('', '.', '..') for p in name.split('/')) or name in names or
                    type(row.get('bytes')) is not int or row['bytes'] <= 0 or
                    not re.fullmatch('[0-9a-f]{64}', row.get('sha256', ''))):
                raise ValueError('Invalid prepared model file record')
            names.add(name)
        prefix = variant['cache_prefix']
        if prefix + '/manifest.json' not in names:
            raise ValueError('Prepared variant is missing its pinned cache manifest')
    value['variants'].update(_beside())
    return value


def _beside(spec=None):
    """The models of beside_models.json as variants, once they are published: a first installation takes the usual one of
    them for its own, and a file of it that went missing comes back as any other model file does."""
    from . import beside_install
    spec, found = spec or beside_install.catalog(), {}
    there = beside_install.copied(spec)
    if spec.get('repo') and spec.get('revision'):
        for name, model in spec['models'].items():
            base = model['packages']['base']
            found[name] = dict(repo=spec['repo'], revision=spec['revision'], beside=True, folder=beside_install.folder_name(spec, name, 'base'),
                               cache_prefix='%s/%s' % (base['folder'], model['cache']),
                               files=[dict(row, file=file, **({'modelscope': dict(there, file=file)} if there else {})) for row in base['files']
                                      for file in ['%s/%s' % (base['folder'], row['file'])]])
    return found


def int8_variant(value, root):
    """Which INT8 model this installation has, or gets when it has none yet.

    Only a first installation gets the usual one of beside_models.json as its own. One that has a model keeps it as its own,
    and the other is installed beside it: an earlier version it may go back to does not know those weights. A first
    installation that an earlier version began, and that has more than BEGUN of the other model already, goes on with it."""
    from . import beside_install
    from .variant_cleanup import active_variant, variant_folder
    active, cache = active_variant(root, value)
    if active and value['variants'][active].get('beside'):
        return active
    usual = (beside_install.catalog().get('default') or {}).get('model')
    if cache is not None or usual not in value['variants']:
        return 'int8_convrot'
    begun = {name: _bytes_in(variant_folder(io_path(root), value, name)) for name in ('int8_convrot', usual)}
    return 'int8_convrot' if begun['int8_convrot'] > max(BEGUN, begun[usual]) else usual


def _bytes_in(folder):
    total = 0
    for path in folder.rglob('*') if folder.is_dir() else ():
        try:
            total += path.stat().st_size
        except OSError:         # taken away just now
            continue
    return total


def fetched_by(root, version, *, spec=None):
    """Bytes of the video model that an earlier product version downloads by itself once this installation went back to it, or 0.

    A first installation may have a model of beside_models.json as its own (int8_variant). A version from before `since` does
    not know that one: its setup takes the INT8 model it does know, in the folder where that always was, and leaves out the
    files that are whole there. Any other installation has the model every version knows. `spec`: beside_models.json of the
    version being left, where an older one asks. By names and sizes only."""
    from . import beside_install
    from .release_notes import older
    from .variant_cleanup import active_variant, variant_folder
    spec = spec or beside_install.catalog()
    since = spec.get('since')
    if not spec.get('repo') or not spec.get('revision'):
        return 0            # not published: no installation has it
    if version and since and not older(dict(product_version=version), dict(product_version=since)):
        return 0
    value = catalog()
    value['variants'].update(_beside(spec))
    active = active_variant(root, value)[0]
    if active is None or not value['variants'][active].get('beside'):
        return 0
    folder, missing = variant_folder(io_path(root), value, 'int8_convrot'), 0
    for row in value['variants']['int8_convrot']['files']:
        try:
            missing += 0 if (folder / row['file']).stat().st_size == row['bytes'] else row['bytes']
        except OSError:
            missing += row['bytes']
    return missing


def short_of(root, models, package=0, downloads=None):
    """How many bytes the disk of the prepared models lacks for `models` more of them, and for a program's `package` where that
    goes to the same disk (`downloads`: its folder); 0 when all fit."""
    from .disk_space import disk_key, free_bytes
    folder = Path(root) / 'prepared'
    return max(0, models + (package if package and disk_key(folder) == disk_key(downloads) else 0) - free_bytes(folder))


def preferred_format(hardware):
    """The prepared format a fresh installation should use on this GPU.

    int8 where it is the faster arithmetic: GeForce Ada and Blackwell cards run
    FP8 with FP32 accumulation at half rate but int8 at full rate, and Ampere
    has no FP8 tensor cores at all. Workstation and datacenter Ada/Blackwell
    cards run FP8 at full rate and keep it (on an RTX PRO 6000 a whole video took
    11% longer with int8, 6% with 24 GB of its memory). Returns None to keep the
    GPU's FP8 granularity. Not asked where MiniMax H3 is here with another model
    (bootstrap.int8_from_the_base): int8 is then a fraction of the download.
    """
    architecture = hardware.architecture
    if architecture == 'ampere':
        return 'int8_convrot'
    if architecture in ('ada', 'blackwell-rtx') and 'geforce' in (hardware.gpu_name or '').lower():
        return 'int8_convrot'
    return None


def folder_name(value, variant):
    """The folder of a prepared model below ``prepared``. By the listed revision, wherever the files are downloaded from
    (model_places); a variant may name its own."""
    return variant.get('folder') or 'edge-' + variant.get('revision', value['revision'])[:16]


@plain_errors
def select(capability, root, *, scale_granularity=None, variant=None):
    value = catalog()
    scale = scale_granularity or ('per_tensor' if capability[0] >= 10 else 'rowwise')
    if scale not in ('rowwise', 'per_tensor', 'int8_convrot'):
        raise ValueError('Unknown prepared model scale format')
    # A Mac's engine and the offline packages know the first INT8 model only (they name no capability, or the variant).
    name = variant or (int8_variant(value, root) if scale == 'int8_convrot' and capability is not None else scale)
    variant = value['variants'].get(name)
    if variant is None:
        return None  # Never change quantization to make an artifact fit a GPU.
    # Adding another format must not move an existing installation to a new
    # directory or redownload its unchanged model. Variants may pin separately.
    revision = variant.get('revision', value['revision'])
    folder = resolved(Path(root).expanduser()) / 'prepared' / folder_name(value, variant)
    return dict(repo=variant.get('repo', value['repo']), revision=revision, scale_granularity=scale,
                **({'variant': name} if variant.get('beside') else {}),
                directory=plain(folder), cache=plain(folder / variant['cache_prefix']),
                private=value.get('private', False), format=value['format'])


@plain_errors
def files(selection):
    if not selection:
        return []
    value = catalog()
    variant = value['variants'].get(selection.get('variant', selection['scale_granularity']))
    repo = (variant or {}).get('repo', value['repo'])
    if selection.get('repo') != repo or selection.get('format') != value['format']:
        raise ValueError('Prepared model selection changed; review setup again')
    if variant is None or resolved(selection['cache']) != resolved(Path(selection['directory']) / variant['cache_prefix']):
        raise ValueError('Invalid prepared model cache path')
    revision = variant.get('revision', value['revision'])
    if selection.get('revision') != revision:
        raise ValueError('Prepared model selection changed; review setup again')
    return [dict(row, repo=repo, revision=revision, prepared=True,
                 official_only=bool(value.get('private'))) for row in variant['files']]


def token(environ=None):
    """Read the same ordinary login/env token locations as HF, never serialize it."""
    env = os.environ if environ is None else environ
    direct = env.get('HF_TOKEN') or env.get('HUGGING_FACE_HUB_TOKEN')
    if direct:
        return direct.strip()
    try:
        location = env.get('HF_TOKEN_PATH')
        if not location:
            home = env.get('HF_HOME')
            if not home:
                home = Path(env.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'huggingface'
            location = Path(home) / 'token'
        path = Path(location).expanduser()
        with path.open('r', encoding='utf-8') as stream:
            value = stream.read(4097).strip()
        return value if len(value) <= 4096 else None
    except (OSError, RuntimeError):
        return None


def access_error(selection, networking, *, environ=None):
    """Bounded authenticated HEAD before large dependency/model installation.

    Public mirrors are tried in their measured order. Only the official Hub
    gets credentials; proxy/direct retries retain the existing policy.
    """
    env = os.environ if environ is None else environ
    secret = token(env)
    if selection.get('private') and not secret:
        return ('The prepared model repository is private: ' + selection['repo'] +
                '. Set HF_TOKEN for an account with access, or run hf auth login, then retry. '
                'Use --model-source source only if you want the larger original-model conversion.')
    manifest = next(r for r in files(selection) if r['file'].endswith('/manifest.json'))
    family = network.model_family(manifest)
    attempts = []
    for source, url in network.model_urls(networking, manifest, env):
        headers = ['Authorization: Bearer ' + secret] if secret and source == 'official' else []
        attempts += [(source, route, url, headers) for route in network.route_order(networking, family, source, env)]
    failures = {}
    started = time.monotonic()
    # A slow network gets one longer second chance, as the real download does.
    for connect, total in PREFLIGHT_PASSES:
        retry = []
        for source, route, url, headers in attempts:
            if time.monotonic() - started > PREFLIGHT_SECONDS:
                break
            try:
                result = execution_paths.run([
                    'curl', '--disable', '--silent', '--show-error', '--location', '--head',
                    '--output', os.devnull, '--write-out', '%{http_code}', '--connect-timeout', str(connect),
                    '--max-time', str(total), '--config', '-'],
                    input=network.curl_config(url, headers), capture_output=True, timeout=total + 3,
                    env=network.route_environment(networking, family, source, env, route))
            except subprocess.TimeoutExpired:
                failures[(source, route)] = 'timeout'
                retry.append((source, route, url, headers))
                continue
            except OSError:
                failures[(source, route)] = 'download tool unavailable'
                continue
            status = result.stdout.decode('ascii', errors='ignore').strip()
            if result.returncode == 0 and status == '200':
                network.route_health(networking, family, source, route)
                return None
            if selection.get('private') and status in ('401', '403', '404'):
                return ('Cannot access the pinned prepared model in ' + selection['repo'] +
                        '. Check your Hugging Face token and repository access; no large downloads started.')
            failures[(source, route)] = preflight_reason(result.returncode, status)
            if result.returncode == 28:
                retry.append((source, route, url, headers))
        attempts = retry
        if not attempts:
            break
    seen = ['%s (%s): %s' % (source, route, reason) for (source, route), reason in failures.items()]
    return ('Could not reach the pinned prepared model sources' + (' [' + '; '.join(seen) + ']' if seen else '') +
            '. Check the proxy/network and retry; '
            'existing files are retained. No automatic switch to the much larger source model.')


def preflight_reason(returncode, status):
    if returncode == 0 and re.fullmatch(r'[1-5]\d\d', status):
        return 'HTTP ' + status
    return {6: 'DNS lookup failed', 7: 'connection refused', 28: 'timeout', 35: 'TLS handshake failed',
            47: 'too many redirects', 56: 'connection reset', 60: 'certificate not trusted'}.get(
                returncode, 'download tool exit %d' % returncode)


def verify_manifest(selection):
    from .adaln_assets import file_hash, asset_path
    row = next(r for r in files(selection) if r['file'].endswith('/manifest.json'))
    path = asset_path(selection['directory'], row['file'])
    if not path.is_file() or path.stat().st_size != row['bytes'] or file_hash(path) != row['sha256']:
        raise ValueError('Prepared model manifest failed its published checksum; files retained')
