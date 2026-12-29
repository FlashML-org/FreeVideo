"""Verified, resumable Windows GPU wheels before the package installation step. large_packages.py fetches the large Linux
packages with the same `fetch`."""
import importlib.metadata
import json
import os
from pathlib import Path
import time

from . import network, windows_blocked
from .environments import uv_build_environment
from .long_paths import io_path, plain_errors
from .prebuilt_wheels import ONLY_WHEELS


@plain_errors
def catalog():
    from .environments import windows_arm64
    if windows_arm64('Windows' if os.name == 'nt' else None):
        # Native Windows on Arm: NVIDIA's win_arm64 CUDA 13.4 builds, downloaded from NVIDIA's own index.
        from . import windows_arm64 as arm
        return arm.load()['torch']
    return json.loads(io_path(Path(__file__).with_name('torch_downloads.json')).read_text(encoding='utf-8'))['windows_cp312']


def select(pins, cuda):
    available = {row['package'] + '==' + row['version']: row for row in catalog()}
    selected = []
    for pin in pins:
        exact = pin if '+' in pin else pin + '+' + cuda
        if exact not in available:
            return None
        selected.append(available[exact])
    return selected


def installed_versions(python):
    # Read metadata without importing torch or starting CUDA. Windows setup uses
    # an isolated venv with the standard Lib/site-packages layout.
    directory = Path(python).parent.parent / 'Lib' / 'site-packages'
    return {dist.metadata['Name'].lower(): dist.version
            for dist in importlib.metadata.distributions(path=[str(io_path(directory))])
            if dist.metadata['Name']}


# The last installs of the PyTorch family, for diagnostic reports: whether a wheel came from the local cache or was
# downloaded, from which source, and how long that took.
RECEIPT = Path('logs') / 'torch-install.json'
RECEIPT_KEEP = 8
# A kept wheel that failed its digest, set aside while it is downloaded again (fetch); version cleanup removes any left.
REJECTED = '.rejected-'


def record(root, row):
    """Append one install to the receipt; a receipt that cannot be written never stops the install."""
    path = Path(root) / RECEIPT
    try:
        rows = json.loads(io_path(path).read_text(encoding='utf-8')) if io_path(path).is_file() else []
        if not isinstance(rows, list):
            rows = []
    except (OSError, ValueError):
        rows = []
    rows = (rows + [row])[-RECEIPT_KEEP:]
    try:
        io_path(path.parent).mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + '.tmp')
        io_path(temporary).write_text(json.dumps(rows, indent=1), encoding='utf-8')
        os.replace(io_path(temporary), io_path(path))
    except OSError:
        pass


def fetch(row, root, family, networking, env, ui, check, receipt=None, *, folder='torch-wheels', low_speed_limit=256 * 1024,
          cycles=4):
    path = Path(root) / 'downloads' / folder / row['filename']
    started = time.monotonic()
    local = io_path(path).is_file()
    entry = dict(package=row['package'], version=row.get('version'), local=local, source='local' if local else None,
                 downloaded_bytes=0, seconds=None)
    if receipt is not None:
        receipt.append(entry)
    names = network.ordered(networking, family)
    if not networking.get('sources', {}).get(family) and networking.get('mode') != 'official':
        names = list(row['sources'])
    candidates = [(name, row['sources'][name]) for name in names if name in row['sources']]
    if not candidates and list(row['sources']) == ['nvidia']:
        # Windows on Arm rows are served only by NVIDIA's index, which no measured source names.
        candidates = list(row['sources'].items())
    key = 'download-' + row['filename']
    name = 'Runtime components'
    source = ''
    ui.begin(key, 'Download PyTorch + CUDA', detail=row['filename'], fetches=True)
    success = False

    def feedback(event):
        nonlocal source
        if event.get('source'):
            entry['source'] = event['source']
        source = {'official': 'PyPI' if family == 'pypi' else 'PyTorch', 'tuna': 'Tsinghua mirror',
                  'nju': 'Nanjing University mirror', 'sjtu': 'SJTU mirror', 'aliyun': 'Aliyun mirror', 'nvidia': 'NVIDIA'}.get(event.get('source'), '')
        if event['action'] == 'retry':
            # A patient round is about to start: the same notice the Python and package retries show.
            ui.update(key, activity='resume', name=name, detail=network.PATIENT_DOWNLOAD_NOTICE)
            return
        ui.update(key, activity='resume' if event['action'] in ('retry', 'route-retry') else '', name=name,
                  detail=row['package'] + (' · Source: ' + source if source else '') +
                  ' · ' + event['action'] + (' · ' + event['reason'] if event.get('reason') else ''))

    def progress(done, total, speed):
        check()
        unit, divisor = ('GiB', 2**30) if total >= 2**30 else ('MiB', 2**20)
        rate = '%.1f MiB/s' % (speed / 2**20) if speed >= 2**20 else '%.1f KiB/s' % (speed / 1024)
        ui.update(key, done=done, total=total, rate=speed, unit='bytes', scope=row['filename'],
                  activity='download', name=name,
                  detail='%s · %.2f / %.2f %s · %s%s' % (row['package'], done/divisor, total/divisor,
                      unit, rate, ' · Source: ' + source if source else ''))

    def download():
        network.download(candidates, path, row['sha256'], progress,
            network=dict(networking, event_callback=feedback, resource_check=check), env=env,
            size=row['bytes'], category=family, low_speed_limit=low_speed_limit,
            slow_seconds=30, stall_seconds=30, keep_partial=True, cycles=cycles, patient=True, wait_out=True)

    try:
        check()
        try:
            download()
        except ValueError as error:
            # A kept wheel that no longer matches its pinned digest (a damaged disk, an interrupted copy) is set
            # aside and the wheel downloaded again, rather than stopping the install for good.
            if not local or 'Existing file failed integrity check' not in str(error):
                raise
            aside = path.with_name(path.name + REJECTED + time.strftime('%Y%m%dT%H%M%S'))
            os.replace(io_path(path), io_path(aside))
            entry.update(local=False, source=None, rejected_local=True)
            download()
            # The new wheel matched its digest: the damaged copy is of no use and would hold about 2 GB.
            try:
                os.remove(io_path(aside))
            except OSError:
                pass
        if not entry['local']:
            entry['downloaded_bytes'] = row['bytes']
        success = True
    finally:
        entry['seconds'] = round(time.monotonic() - started, 1)
        entry['complete'] = success
        ui.end(key, success=success, detail='Verified and ready' if success else None)
    return path


def install(uv, python, pins, cuda, *, root, networking, env, ui, run, constraints=(), check=None, reinstall=()):
    """Return False for a pin set outside the verified catalog; caller keeps its route."""
    selected = select(pins, cuda)
    if selected is None:
        return False
    check = check or (lambda: None)
    check()
    installed = installed_versions(python)
    # The right versions can still hold changed files: a cuDNN library
    # replaced in this environment fails every request with
    # CUDNN_STATUS_SUBLIBRARY_VERSION_MISMATCH, and setup or repair would
    # otherwise find nothing to do.
    from .runtime_libraries import damaged, reinstall_arguments
    broken = sorted(set(damaged(python)).union(reinstall))
    if all(installed.get(row['package']) == row['version'] for row in selected) and not broken:
        return True
    family = 'torch-' + cuda + '-' + next(row['version'].split('+')[0] for row in selected if row['package'] == 'torch')

    def install_packages(present, fresh):
        requirements = []
        wheels = []
        reason = ('repair' if fresh else 'version' if any(present.get(row['package']) for row in selected)
                  else 'new environment')
        try:
            for row in selected:
                if present.get(row['package']) == row['version'] and row['package'] not in fresh:
                    requirements.append(row['package'] + '==' + row['version'])
                else:
                    requirements.append(fetch(row, root, family, networking, env, ui, check, receipt=wheels))
        finally:
            if wheels:
                record(root, dict(at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), reason=reason,
                                  repaired=sorted(fresh), wheels=wheels))
        command = [uv, 'pip', 'install', '--python', python, *reinstall_arguments(fresh), *requirements, *constraints, *ONLY_WHEELS]
        # The large CUDA wheels are now local. Small ordinary dependencies use the
        # measured PyPI mirrors, without accidentally selecting a different torch.
        # Security software still examining a wheel's files can refuse uv the rename into its own cache:
        # the same install is tried again after short waits, and the launcher then shows the blocked-file card.
        def pause(seconds):
            for _ in range(seconds):
                check()
                time.sleep(1)
            return False
        windows_blocked.retry_package(lambda: network.package_command(networking, 'pypi',
            lambda attempt_env, _: run(command, uv_build_environment(command, root, attempt_env)), env),
            write=getattr(ui, 'write', lambda text: None), wait=pause)

    install_packages(installed, broken)
    if not broken:
        # A new environment links whatever the uv cache holds, so a file
        # changed there arrives with it. Check once; unpack fresh files if so.
        broken = damaged(python)
        if broken:
            install_packages(installed_versions(python), broken)
    return True


def release_cache(root):
    """Release completed wheel archives only after every environment has used them."""
    directory = Path(root) / 'downloads' / 'torch-wheels'
    if directory.is_symlink() or not directory.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError('The GPU package cache points outside this FreeVideo folder; cleanup stopped.')
    for row in catalog():
        path = directory / row['filename']
        if path.is_file() and not path.is_symlink():
            path.unlink()
