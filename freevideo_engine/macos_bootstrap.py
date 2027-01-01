"""Apple Silicon bootstrap data and tool acquisition, separate from CUDA pins.

The caller supplies the shared installer's fetch/progress/cancellation service.
This prepares one tool; it does not declare a model installation ready.
"""
from pathlib import Path
import errno
import json
import math
import os
import platform
import shutil
import subprocess
import sys

from . import network
from .log_tail import tail as log_tail
from .uv_bootstrap import download_rounds, extract, verified, wheel_sources

PYTHON_VERSION = '3.12.3'
UV = dict(version='0.9.0', filename='uv-0.9.0-py3-none-macosx_11_0_arm64.whl',
    sha256='b900e84d992a657e16371426dbb030ab031c0322a604b632dada34401ebe7145',
    bytes=18207114, executable='uv-0.9.0.data/scripts/uv', executable_bytes=41368656,
    sources=dict(official='https://files.pythonhosted.org/packages/8e/06/f5e38314e318bfaa20ccce966f6d0a69b093854648d31085b2d8b2097aab/uv-0.9.0-py3-none-macosx_11_0_arm64.whl',
                 tuna='https://pypi.tuna.tsinghua.edu.cn/packages/8e/06/f5e38314e318bfaa20ccce966f6d0a69b093854648d31085b2d8b2097aab/uv-0.9.0-py3-none-macosx_11_0_arm64.whl',
                 aliyun='https://mirrors.aliyun.com/pypi/packages/8e/06/f5e38314e318bfaa20ccce966f6d0a69b093854648d31085b2d8b2097aab/uv-0.9.0-py3-none-macosx_11_0_arm64.whl',
                 huawei='https://repo.huaweicloud.com/repository/pypi/packages/8e/06/f5e38314e318bfaa20ccce966f6d0a69b093854648d31085b2d8b2097aab/uv-0.9.0-py3-none-macosx_11_0_arm64.whl'))


def require_native():
    if sys.platform != 'darwin' or platform.machine() != 'arm64':
        raise RuntimeError('The Mac runtime requires native Apple Silicon; use the platform installer')


def constraints():
    return Path(__file__).resolve().parents[1] / 'constraints' / 'macos-runtime.txt'


def versions(value):
    # Keep the pinned GitHub route probe independent of native uv delivery.
    # The native executable is always obtained from the verified PyPI wheel.
    return dict(value, target_system='Darwin', python=PYTHON_VERSION,
        uv=dict(UV, url=UV['sources']['official']), github_probe_url=value['uv']['url'])


LOCATION_UNSUPPORTED = 'The installation folder is on a disk that does not support file links'
# What a volume answers when it lacks the operation, as opposed to a permission or space problem.
UNSUPPORTED = (errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.EPERM, errno.EXDEV, errno.EINVAL)


def probe_links(root):
    """'ok', 'copy' (no hard links) or 'blocked' (no symbolic links or renames) for a folder.

    Any other failure, such as a missing permission, says nothing about the volume and counts as 'ok'."""
    folder = Path(root) / ('.freevideo-link-probe-%d' % os.getpid())
    try:
        folder.mkdir(parents=True, exist_ok=True)
        source = folder / 'source'
        source.write_bytes(b'x')
        result = 'ok'
        for name, make in (('symlink', lambda: os.symlink(source.name, folder / 'symbolic')),
                           ('rename', lambda: os.rename(source, folder / 'renamed'))):
            try:
                make()
            except OSError as error:
                if error.errno in UNSUPPORTED:
                    return 'blocked'
                return 'ok'
        try:
            os.link(folder / 'renamed', folder / 'hard')
        except OSError as error:
            result = 'copy' if error.errno in UNSUPPORTED else 'ok'
        return result
    except OSError:
        return 'ok'
    finally:
        shutil.rmtree(folder, ignore_errors=True)


GIT_UNAVAILABLE = 'Git is unavailable. Check the network connection, or install Git (Apple Command Line Tools), then retry.'


def git_unavailable(error):
    """The standard message plus why FreeVideo's own Git could not be prepared.

    The message keeps its opening sentence, which the failure card matches on;
    the cause follows on its own line, redacted and bounded, so a report shows which step failed.
    """
    from .diagnostics import Redactor
    text = Redactor().text(' '.join(str(error).split()))
    text = (type(error).__name__ + ': ' + text)[:400] if text else type(error).__name__
    return GIT_UNAVAILABLE + '\nCause: ' + text


CODESIGN, XATTR = '/usr/bin/codesign', '/usr/bin/xattr'
MACHO_MAGIC = {bytes.fromhex(value) for value in ('cffaedfe', 'cefaedfe', 'feedfacf', 'feedface', 'cafebabe')}


def resign_environment(prefix, run=subprocess.run):
    """Re-sign every executable and library of a conda environment with an ad-hoc signature.

    Returns one short line saying what was found and done, for the failure message.
    """
    prefix = Path(prefix)
    files = []
    for path in sorted(prefix.rglob('*')):
        try:
            if path.is_symlink() or not path.is_file():
                continue
            with path.open('rb') as stream:
                if stream.read(4) in MACHO_MAGIC:
                    files.append(str(path))
        except OSError:
            continue

    def call(command):
        try:
            return run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as error:
            return subprocess.CompletedProcess(command, 127, type(error).__name__, None)
    git = prefix / 'bin' / 'git'
    before = call([CODESIGN, '--verify', '--strict', str(git)]).returncode if git.is_file() else None
    call([XATTR, '-dr', 'com.apple.quarantine', str(prefix)])
    failed = 0
    for start in range(0, len(files), 50):
        if call([CODESIGN, '--force', '--sign', '-', *files[start:start + 50]]).returncode:
            failed += 1
    return 'Git was stopped at launch; signature check before re-signing: exit %s; re-signed %d files, %d batches failed.' % (
        before, len(files), failed)


def developer_git():
    """The git /usr/bin/git would start, or None where Apple's developer tools are not installed. It looks where xcode-select looks and
    starts nothing: available_git asks xcode-select, which is too much for a question put before every git command."""
    chosen = '/var/db/xcode_select_link'
    places = [chosen] if os.path.lexists(chosen) else ['/Applications/Xcode.app/Contents/Developer', '/Library/Developer/CommandLineTools']
    return next((git for git in (os.path.join(place, 'usr/bin/git') for place in places) if os.path.isfile(git)), None)


def available_git():
    executable = shutil.which('git')
    if not executable:
        return None
    try:
        # /usr/bin/git can be Apple's tool launcher before the developer tools
        # are installed. Check selection first so inventory cannot open its
        # installation dialog. Independently installed Git needs no Apple tools.
        if Path(executable).resolve() == Path('/usr/bin/git'):
            selected = subprocess.run(['/usr/bin/xcode-select', '--print-path'],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=5)
            if selected.returncode or not selected.stdout.strip():
                return None
        version = subprocess.run([executable, '--version'], stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, timeout=5)
        if version.returncode == 0 and version.stdout.startswith('git version '):
            return executable
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def inventory():
    require_native()
    from .macos_memory import chip_name, memory_status
    memory = memory_status()
    hardware = dict(gpu_name=chip_name(), system='Darwin', device_backend='mps',
        memory_model='unified', ram_total=memory['total_bytes'], ram_available=memory['available_bytes'])
    return dict(hardware=hardware, selected_device=dict(backend='mps', name=hardware['gpu_name'],
        unified_ram_bytes=hardware['ram_total']), machine=platform.machine(),
        platform=platform.platform(), kernel=platform.release(), cpu_threads=os.cpu_count(),
        system_memory=memory, git=available_git())


def preflight(args, snapshot=None, *, ram_gib=None, vram_gib=None):
    snapshot = inventory() if snapshot is None else snapshot
    hardware = snapshot['hardware']
    errors = []
    if hardware.get('system') != 'Darwin' or snapshot.get('machine') != 'arm64':
        errors.append('Mac setup requires native Apple Silicon (arm64).')
    if getattr(args, 'environment', None) not in (None, 'unified'):
        errors.append('Mac uses one native environment; select unified.')
    if getattr(args, 'model_source', 'prepared') != 'prepared' or getattr(args, 'rebuild_cache', False):
        errors.append('Mac setup uses the verified prepared model. Local source conversion is not supported.')
    if getattr(args, 'rebuild_sage', False) or getattr(args, 'gpu', None) is not None:
        errors.append('CUDA device and SageAttention build options do not apply to Mac.')
    if vram_gib is not None:
        errors.append('Mac has one unified memory pool; use --ram-gib instead of a separate VRAM limit.')
    total, available = hardware['ram_total'], hardware['ram_available']
    if any(type(n) is not int or n < 0 for n in (total, available)) or not 0 < total or available > total:
        raise ValueError('Invalid unified-memory observation')
    if ram_gib is None:
        ram_gib = getattr(args, 'ram_gib', None)
    if ram_gib is not None and (not math.isfinite(ram_gib) or ram_gib <= 0):
        raise ValueError('RAM limit must be positive and finite')
    reserve = 2 * 2**30
    capacity = min(total, int(ram_gib * 2**30)) if ram_gib is not None else total
    resources = dict(memory_model='unified', ram_system_reserve_bytes=reserve,
        ram_budget_bytes=max(0, min(capacity, available) - reserve))
    record = dict(total_bytes=total, available_bytes=available, reserve_bytes=reserve)
    if ram_gib is not None:
        record['launcher_limit_bytes'] = int(ram_gib * 2**30)
    resources['preflight_memory'] = record
    resources['memory_record'] = record
    # Explicit user limit must leave room for the system reserve plus the 1 GiB floor.
    if ram_gib is not None and int(ram_gib * 2**30) < reserve + 2**30:
        errors.append(
            'Setup requires at least 3.00 GiB unified memory, including its 2.00 GiB system reserve, '
            'but --ram-gib is set to %.2f GiB (%.2f GiB total, %.2f GiB available).'
            % (ram_gib, total / 2**30, available / 2**30))
    return snapshot, resources, errors


def dependency_status(root):
    from . import __version__
    required = set()
    def requirements(path):
        for text in path.read_text(encoding='utf-8').splitlines():
            text = text.strip()
            if text.startswith('-r '):
                requirements(path.parent / text[3:])
            elif text and not text.startswith('#'):
                required.add(text.split('[', 1)[0].lower().replace('_', '-'))
    requirements(constraints().with_name('macos-runtime-requirements.txt'))
    required.update(('diffusers', 'freevideo-engine'))
    expected = dict(line.strip().split('==', 1) for line in constraints().read_text().splitlines() if '==' in line)
    expected['freevideo-engine'] = __version__
    python = Path(root) / 'envs/unified/bin/python'
    row = dict(python=str(python), exists=python.is_file(), installed={}, missing=sorted(required), mismatched={})
    if python.is_file():
        result = subprocess.run([str(python), '-I', '-B', '-c',
            'import importlib.metadata as m,json; print(json.dumps({d.metadata["Name"].lower().replace("_","-"):d.version for d in m.distributions()}))'],
            capture_output=True, text=True, timeout=30)
        if result.returncode:
            row['error'] = log_tail(result.stderr, 1000)
        else:
            installed = json.loads(result.stdout)
            row.update(installed={p: installed.get(p) for p in sorted(required)},
                missing=sorted(required - installed.keys()),
                mismatched={p: dict(installed=installed[p], required=expected[p]) for p in required
                    if p in installed and p in expected and installed[p] != expected[p]})
    return {'unified': row}


def environment(root, env):
    result = dict(env)
    for name in ('CUDA_VISIBLE_DEVICES', 'CUDA_CACHE_PATH', 'TRITON_CACHE_DIR',
                 'TORCHINDUCTOR_CACHE_DIR'):
        result.pop(name, None)
    result.update(FREEVIDEO_DEVICE_BACKEND='mps', PYTORCH_ENABLE_MPS_FALLBACK='0',
                  PYTORCH_MPS_FAST_MATH='0', UV_NO_CONFIG='1')
    return result


def describe_plan(value):
    value.update(device_backend='mps', model_scale_granularity='int8_convrot',
        kernel_install='Native Apple MPS kernels; actual execution checked before readiness',
        model_source_reason='Verified compact ConvRot int8 storage: int8 products on Apple M5 and newer, BF16 execution on earlier Macs',
        first_generation_note='Unified memory is shared by macOS and the GPU. Generation uses current available memory and preserves the requested geometry and steps.',
        steps=['Prepare isolated native Python and one shared environment',
               'Install pinned model code and native H3 encoder library',
               'Download and verify models, reusing matching local files',
               'Verify prepared model storage',
               'Execute native GPU checks and save installation configuration'])
    value['licenses'] = value['licenses'][:2]


def prepare_uv(root, networking, env, fetch):
    require_native()
    root = Path(root)
    archive = root / 'downloads' / UV['filename']
    destination = root / 'tools' / 'uv'
    for cached in (archive, archive.with_name(archive.name + '.partial')):
        if verified(cached, UV['sha256'], UV['bytes']):
            archive = cached
            break
    else:
        # PyPI and its mirrors (the same pinned wheel), patient and round after round (uv_bootstrap.download_rounds).
        download_rounds([(UV, archive, wheel_sources(UV, networking, env), 'pypi')], networking, fetch, UV['filename'])
    # Always revalidate before extraction, including the fetch callback's output.
    if not verified(archive, UV['sha256'], UV['bytes']):
        raise ValueError('Mac uv archive failed integrity verification')
    extract(archive, destination, UV['executable'], UV['executable_bytes'])
    destination.chmod(0o755)
    return destination
