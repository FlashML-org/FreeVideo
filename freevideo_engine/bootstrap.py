"""Linux/Windows bootstrap. Python preflight uses stdlib and curl, without installation writes."""
from __future__ import annotations
import argparse
import csv
from collections import deque
from contextlib import ExitStack, contextmanager
import hashlib
import json
import shlex
import logging
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import time
import uuid
import threading
import urllib.request
import zipfile
from urllib.parse import unquote, urlsplit

from . import build_temp, execution_paths, model_code, model_places, prebuilt_wheels, sage_source
from .base_model import none_installed, own_record
from .log_tail import tail as log_tail
from .hardware import Hardware, GiB, cgroup_capacity
from . import __version__, subprocess_output
from .policy import resource_budget
from . import kept_records
from .monitoring import save, load_ledger
from .install_tuning import build_parallelism, required_models, cache_compatible, wheel_key
from .terminal_ui import TerminalUI, LogProgress
from .locking import runtime_lock, LOCK_ENV
from .installed_entry import INSTALLED_ONLY
from .environments import (ENVIRONMENTS, environment_spec, windows_arm64, environment_native_arm64, environment_names, select_layout, role_pythons, constraints_file, setup_supported, uv_folder, conda_lock, conda_triple,
                           bootstrap_versions, uv_file_arguments, folder_stops_uv, uv_build_environment)
from . import disk_space
from . import network
from .comfy_environment import with_private_compiler
from . import processes
from .system import install_root, venv_python, system_memory, nvidia_smi, memory_sample, curl_executable, missing_curl_message
from .system import inference_headroom

PACKAGE = Path(__file__).resolve().parent
SOURCE = PACKAGE.parent
DEFAULT_ROOT = install_root()


def _permission_limited_memory_sample(row):
    """Whether only descendant process queries were denied by Windows.

    Windows can deny PROCESS_QUERY_LIMITED_INFORMATION for a child owned by a
    different security context even though the install process and the system
    memory counters remain readable.  In that case the process-tree number is
    incomplete, but the global emergency floor is still a valid safety guard.
    Require a real sampled process count to distinguish denied child queries
    from a failed process snapshot.
    """
    if type(row.get('processes')) is not int or row['processes'] <= 0:
        return False
    pids = row.get('unreadable_memory_pids', row.get('unreadable_pss_pids', []))
    errors = row.get('memory_read_errors', [])
    if not pids or not errors:
        return False
    if not all(type(pid) is int and pid > 0 for pid in pids):
        return False
    return all(type(error) is dict and error.get('winerror') == 5 for error in errors)


def setup_memory_status(row, verbose=False, *, system=None):
    available = (inference_headroom(row) if (system or platform.system()) == 'Linux'
                 else row.get('effective_available_bytes', row['system_available_bytes']))
    if memory_sample(row) is None:
        if row.get('monitor_status') == 'degraded':
            return 'Process RAM partially unavailable · %.1f GiB available · continuing with system floor' % (available/GiB)
        return 'Process RAM reading unavailable · %.1f GiB available · retrying' % (available/GiB)
    if row.get('private_commit_bytes') is not None:
        # Commit includes nonresident reservations; displaying it as RAM hid
        # the cause of Windows file-mapping failures while physical RAM was free.
        return ('RAM %.1f GiB · Commit %.1f GiB · Free RAM %.1f GiB · Free Commit %.1f GiB' %
                (row['rss_bytes']/GiB, row['private_commit_bytes']/GiB,
                 row['system_physical_available_bytes']/GiB, row['system_commit_available_bytes']/GiB))
    result = ('RAM %s %.2f GiB · system available %.2f GiB' %
              (row.get('guard_metric', 'PSS'), (memory_sample(row) or 0)/GiB, available/GiB)
              if verbose else 'Setup processes %.1f GiB · %.1f GiB available' %
              ((memory_sample(row) or 0)/GiB, available/GiB))
    if (row.get('cgroup_memory') or {}).get('limit_bytes') is not None:
        result += ' within container limit'
    return result


# Windows setup downloads and unpacks prebuilt wheels: a real install peaked
# near 0.93 GiB of tree private working set. The planned budget is the memory
# free when planning minus the 2 GiB reserve, so on a machine with 2 GiB or
# less free it was 0 and the first sample stopped the install.
WINDOWS_SETUP_MIN_PROCESS_BUDGET = 2 * GiB
# The most a 32-bit process is told by the CUDA driver, whatever the card has: not a size, and no reason to stop.
GPU_MEMORY_NOT_READ = 2**32 - 1
# failure_details reads the size back from this sentence; 8 GB is the published recommendation (README).
GPU_MEMORY_TOO_SMALL = 'This graphics card has %d GB of graphics memory, which is not enough for FreeVideo; 8 GB or more is recommended.'
MACOS_SETUP_MIN_PROCESS_BUDGET = 2 * GiB
# Another program can take the free memory for a moment. Setup stops when this many of the last samples, one a second,
# found the computer out of memory; until then the running steps go on and no new step starts.
SETUP_LOW_MEMORY_SAMPLES = 30
SETUP_LOW_MEMORY_WINDOW = 60
# What a normal setup uses at its peak: the 0.93 GiB measured on Windows that WINDOWS_SETUP_MIN_PROCESS_BUDGET above is
# based on, rounded up. A computer with little free memory can have a planned budget below it, even 0.
SETUP_NORMAL_USE = 1 * GiB
# Where that is not enough, setup stops its own steps, which gives their memory back, and starts over by itself once
# there has been room for this many samples in a row. It asks the person only after this long without it, or when the
# memory ran out again and again right after setup had gone on.
SETUP_MEMORY_WAIT_SECONDS, SETUP_MEMORY_BACK_SAMPLES, SETUP_MEMORY_ROUNDS = 600., 5, 5


def setup_memory_waits(pressure):
    """Whether low free memory may come back by itself: not when setup took it (it uses more than was planned, before
    the budget was raised, and more than a normal setup needs), nor when less than half of the stop line is left."""
    used, half = pressure['working_bytes'], pressure['emergency_floor_bytes'] // 2
    commit = pressure['commit_available_bytes']
    return ('process_budget' not in pressure['reasons']
            and (used is None or used <= max(pressure['planned_budget_bytes'], SETUP_NORMAL_USE))
            and pressure['available_bytes'] >= half and (commit is None or commit >= half))


def setup_memory_pressure(row, budget, system):
    """Keep Windows and Mac planning headroom separate from an exhaustion stop.

    The budget already excludes the OS reserve. Model SDKs additionally
    switch to bounded streaming below 2 GiB; stopping the whole installer at
    that same threshold prevented the low-memory path from continuing.
    Linux uses inference's clean-file-cache headroom, retaining the 1 GiB
    floor and the separate process budget. Raw cgroup charges remain recorded.
    On Windows and Mac the process budget never falls below what setup itself needs;
    a machine with little free RAM is stopped by the commit and system floors
    when it truly runs out, not by a budget that was planned as zero.
    """
    planned_budget = budget
    minimum = {'Windows': WINDOWS_SETUP_MIN_PROCESS_BUDGET, 'Darwin': MACOS_SETUP_MIN_PROCESS_BUDGET}.get(system)
    raised = minimum is not None and budget < minimum
    if raised:
        budget = minimum
    reserve = (2 if system == 'Windows' else 1) * GiB
    # A raised budget keeps the full 256 MiB stop point: 5% of the raised
    # budget would stop a machine with little free RAM later than any other.
    floor = (256 * 2**20 if raised else min(256 * 2**20, int(budget * .05))) if system == 'Windows' else reserve
    available = (inference_headroom(row) if system == 'Linux'
                 else row.get('effective_available_bytes', row['system_available_bytes']))
    commit = row.get('system_commit_available_bytes')
    used = memory_sample(row)
    reasons = []
    if commit is not None and commit <= floor:
        reasons.append('commit_headroom')
    elif available <= floor:
        reasons.append('system_headroom')
    if used is not None and used > budget:
        reasons.append('process_budget')
    total = row.get('system_total_bytes') or row.get('total_bytes') or (row.get('macos_memory') or {}).get('total_bytes')
    result = dict(reasons=reasons, working_bytes=used, budget_bytes=budget, planned_budget_bytes=planned_budget,
                  guard_metric=row.get('guard_metric', 'process working memory'),
                  available_bytes=available, physical_available_bytes=row.get('system_physical_available_bytes'),
                  commit_available_bytes=commit, emergency_floor_bytes=floor,
                  planning_reserve_bytes=reserve, system=system)
    if total is not None:
        result['total_bytes'] = total
        record = dict(total_bytes=total, available_bytes=available, reserve_bytes=reserve)
        result['preflight_memory'] = record
        result['memory_record'] = record
    return result


def setup_memory_enough(pressure, at_start=None):
    """The free memory setup goes on with: what a normal one uses above the stop line, or what there was when it began
    where that was less, but never so little that the next moment ends it again."""
    floor = pressure['emergency_floor_bytes']
    wanted = floor + SETUP_NORMAL_USE
    return wanted if at_start is None else max(2 * floor, min(wanted, at_start))


def wait_for_memory(ui, pressure, at_start=None):
    """Setup has stopped its steps because the computer ran out of memory. True once there is room again, False when
    SETUP_MEMORY_WAIT_SECONDS went by without it."""
    from .ram import ProcessMemory
    enough, memory, system = setup_memory_enough(pressure, at_start), ProcessMemory(), pressure['system']
    notice = lambda **more: ui.event('progress', key='download-patient-memory', label='', **more)
    ui.write('Free memory is low. Setup stopped its own steps and goes on by itself when memory is available again.\n')
    notice(detail='Waiting for free memory')
    try:
        until, room = time.monotonic() + SETUP_MEMORY_WAIT_SECONDS, 0
        while room < SETUP_MEMORY_BACK_SAMPLES and time.monotonic() < until:
            time.sleep(1)
            try:
                now = setup_memory_pressure(memory.sample(os.getpid()), pressure['planned_budget_bytes'], system)
            except OSError:         # not read this time: that says nothing about the memory
                continue
            commit = now['commit_available_bytes']
            room = room + 1 if now['available_bytes'] >= enough and (commit is None or commit >= enough) else 0
    finally:
        notice(detail='', state='complete')
    if room >= SETUP_MEMORY_BACK_SAMPLES:
        ui.write('Memory is available again. Setup continues.\n')
        return True
    return False


def setup_memory_failure(pressure):
    reason = pressure['reasons'][0]
    total = pressure.get('total_bytes')
    is_mac = pressure.get('system') == 'Darwin' and total is not None
    if reason == 'commit_headroom':
        detail = 'Installation paused: Windows commit headroom is nearly exhausted (%.2f GiB available; %.2f GiB minimum).' % (
            pressure['commit_available_bytes'] / GiB, pressure['emergency_floor_bytes'] / GiB)
    elif reason == 'system_headroom':
        detail = 'Installation paused: system RAM is nearly exhausted (%s%.2f GiB available; %.2f GiB minimum).' % (
            '%.2f GiB total, ' % (total / GiB) if is_mac else '',
            pressure['available_bytes'] / GiB, pressure['emergency_floor_bytes'] / GiB)
    else:
        # The budget is the memory free at planning minus the reserve, and setup itself
        # peaked near 1 GiB; so the free memory needed is the reserve plus that, rounded up to
        # the next half GiB above it, which leaves some room.
        needed = (pressure.get('planning_reserve_bytes') or 0) + max(pressure['working_bytes'], GiB)
        seen = '; %.2f GiB total, %.2f GiB available' % (total / GiB, pressure['available_bytes'] / GiB) if is_mac else ''
        detail = ('Installation crossed its RAM budget (%.2f GiB used; %.2f GiB budget; %s%s). '
                  'At least %.1f GiB of RAM must be free when it starts.') % (
            pressure['working_bytes'] / GiB, pressure['budget_bytes'] / GiB, pressure['guard_metric'], seen,
            (needed * 2 // GiB + 1) / 2)
    return detail + ' Downloaded files are retained.'


def reinstall_download_bytes(dependencies, system, *, root=None, disk_mode='normal'):
    """Bytes setup downloads again to replace missing or changed files: the pinned
    Windows wheel (torch_download), elsewhere the package's installed size, an
    upper bound for its wheel. Marks each engine environment's damaged packages."""
    from .environments import ENVIRONMENTS, environment_spec
    from .runtime_libraries import damaged, installed_bytes, missing_packages
    from .torch_download import select
    total = 0
    seen = set()
    environments = [] if system == 'Darwin' else [(name, row, False) for name, row in dependencies.items()]
    for name, row, _ in environments:
        if not row.get('exists'):
            continue
        row['damaged'] = broken = damaged(row['python'])
        # Setup puts back pinned packages whose files are gone (Setup.repairing).
        broken = sorted(set(broken + missing_packages(row['python'], constraints_file(name, system))))
        pins = (environment_spec(name, system) if name in ENVIRONMENTS else {}) if system == 'Windows' else ENVIRONMENTS.get(name, {})
        wheels = {w['package']: w for w in (select(pins['torch'], pins['cuda']) or [])} if system == 'Windows' and pins else {}
        for package in broken:
            wheel = wheels.get(package)
            if wheel is None:
                total += installed_bytes(row['python'], package)
                continue
            key = (wheel['package'], wheel['version'])
            if key in seen:
                continue
            seen.add(key)
            if root is not None:
                cached = Path(root) / 'downloads' / 'torch-wheels' / wheel['filename']
                try:
                    if cached.is_file() and cached.stat().st_size == wheel['bytes'] and digest(cached) == wheel['sha256']:
                        continue
                except OSError:
                    pass
            total += wheel['bytes']
    return total


def download_bytes(plan):
    """What a reviewed plan downloads: models plus packages reinstalled over changed files."""
    return (plan.get('model_download_bytes') or 0) + (plan.get('package_download_bytes') or 0)


def dependency_status(root, layout='unified', system=None):
    """Inspect distribution metadata only: no tensor imports or downloads."""
    result = {}
    system = system or platform.system()
    if system == 'Darwin':
        from .macos_bootstrap import dependency_status as native_status
        return native_status(root)
    packages = {
        'engine': ['torch', 'torchvision', 'triton', 'transformers', 'accelerate', 'peft', 'safetensors',
                   'huggingface-hub', 'omegaconf', 'pyyaml', 'einops', 'numpy', 'pillow', 'av',
                   'psutil', 'tqdm', 'importlib-metadata', 'requests', 'httpx', 'socksio', 'pysocks',
                   'modelscope-hub', 'hf-xet', 'sageattention', 'diffusers', 'freevideo-engine'],
        'encoder': ['torch', 'torchvision', 'torchaudio', 'freevideo-engine'] +
                   [s.strip() for s in (SOURCE / 'constraints/encoder-runtime.txt').read_text(encoding='utf-8').splitlines()
                    if s.strip() and not s.startswith('#')]}
    packages['unified'] = sorted(set(packages['engine'] + packages['encoder']))
    if system == 'Windows':
        for name in packages:
            packages[name] = ['triton-windows' if p == 'triton' else p for p in packages[name]]
            if windows_arm64(system):
                packages[name] = [p for p in packages[name] if p != 'sageattention']  # no win_arm64 build
    for name in environment_names(layout):
        names = packages[name]
        expected = dict(line.strip().lower().split('==', 1) for line in
                        constraints_file(name, system).read_text(encoding='utf-8').splitlines() if '==' in line)
        expected = {name.replace('_', '-'): version for name, version in expected.items()}
        expected.update({'freevideo-engine': __version__, 'sageattention': '2.2.0'})
        if system == 'Windows' and not windows_arm64(system):
            expected['sageattention'] = json.loads((PACKAGE / 'bootstrap_versions.json').read_text(encoding='utf-8'))['windows']['sageattention']['version']
        python = venv_python(root / 'envs' / name, system)
        row = {'python': str(python), 'exists': python.exists(), 'installed': {}, 'missing': sorted(set(names)), 'mismatched': {}}
        if python.exists():
            code = ('import importlib.metadata as m,json; '
                    'print(json.dumps({d.metadata["Name"].lower().replace("_","-"):d.version for d in m.distributions()}))')
            check = subprocess_output.run_python([str(python), '-B', '-c', code], capture_output=True)
            if check.returncode:
                row['error'] = log_tail(check.stderr, 1000)
            else:
                installed = json.loads(check.stdout)
                row['installed'] = {p: installed.get(p) for p in sorted(set(names))}
                row['missing'] = [p for p in sorted(set(names)) if p not in installed]
                row['mismatched'] = {p: {'installed': installed[p], 'required': expected[p]}
                    for p in names if p in installed and p in expected and installed[p] != expected[p]}
        result[name] = row
    return result


def torch_stack(name):
    """A package whose change brings a new PyTorch build and, on Linux, its CUDA wheels."""
    return name in ('torch', 'torchvision', 'torchaudio') or name.startswith(('nvidia-', 'cuda-'))


def environment_seeded(folder):
    """An environment uv seeded with pip: the folder has one, as `uv venv --seed` leaves it."""
    folder = Path(folder)
    return any(folder.glob('Lib/site-packages/pip')) or any(folder.glob('lib/python*/site-packages/pip'))


def wheel_files_installed(wheel, site_packages):
    """Whether every file a wheel's RECORD lists (its .dist-info folder aside) is in site_packages with the hash the
    RECORD gives. False when the wheel or any file cannot be read. A package installed from this very wheel passes;
    one from another build, or with a file missing or changed, does not."""
    import base64
    site_packages = Path(site_packages)
    try:
        with zipfile.ZipFile(wheel) as archive:
            records = [name for name in archive.namelist()
                       if name.count('/') == 1 and name.endswith('.dist-info/RECORD')]
            if len(records) != 1:
                return False
            info = records[0].split('/')[0] + '/'
            rows = list(csv.reader(archive.read(records[0]).decode('utf-8').splitlines()))
        checked = 0
        for row in rows:
            if not row or row[0].startswith(info):
                continue
            name, digest = row[0], row[1] if len(row) > 1 else ''
            target = (site_packages / name).resolve()
            if ('..' in Path(name).parts or Path(name).is_absolute() or not digest.startswith('sha256=')
                    or site_packages.resolve() not in target.parents):
                return False
            value = hashlib.sha256(target.read_bytes()).digest()
            if base64.urlsafe_b64encode(value).rstrip(b'=').decode('ascii') != digest[len('sha256='):]:
                return False
            checked += 1
        return checked > 0 and (site_packages / info / 'METADATA').is_file()
    except (OSError, ValueError, UnicodeDecodeError, zipfile.BadZipFile, csv.Error):
        return False


def environment_python_orphaned(python, runner=None):
    """True when an environment's Python file is there but the interpreter it forwards to is gone.

    On Windows an environment's python.exe only forwards to the interpreter named in its
    pyvenv.cfg; once that interpreter is deleted, moved or quarantined the launcher answers
    "No Python at ..." with exit code 103. Only that answer counts: any other failure (access
    denied, a scan in progress, a timeout) leaves the environment, and the gigabytes in it, alone."""
    try:
        check = subprocess_output.run_python([str(python), '-I', '-B', '-c', 'pass'], runner=runner,
                                             capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return False
    return check.returncode == WINDOWS_NO_PYTHON_EXIT or ORPHANED_PYTHON_TEXT in (check.stderr or '')


def environment_in_place(row, python_version):
    """An existing environment that only lacks ordinary packages: setup adds them beside the rest."""
    if not row.get('exists') or row.get('error'):
        return False
    if any(torch_stack(name) for name in [*row.get('missing', []), *row.get('mismatched', {})]):
        return False
    try:
        config = (Path(row['python']).parent.parent / 'pyvenv.cfg').read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return False
    found = re.search(r'^version(?:_info)?\s*=\s*([\d.]+)\s*$', config, re.M)
    return bool(found) and found.group(1) == python_version


def only_interpreter_lost(folder, executable, python_version):
    """An environment of this version whose packages are all it was, and only the interpreter behind it is no longer where it
    says: the installation's folder was moved. uv writes its first files again and leaves the packages, several GB."""
    from .page_environment import interpreter_gone
    return (environment_seeded(folder) and interpreter_gone(executable)
            and environment_in_place(dict(exists=True, python=str(executable)), python_version))


ENVIRONMENT_MARGIN_GIB = 5


def uv_folder_problem(root, layout, system):
    """Whether uv would end at the first package list of this installation because of its folder's name."""
    if system == 'Windows':
        from . import runtime_alias
        if runtime_alias.needs_view(root, spelling_only=True) or runtime_alias.online_loaded_too_long(root):
            return False        # uv sees the short folder
    return any(folder_stops_uv(python, [constraints_file(name, system)]) for name, python in
               ((name, venv_python(Path(root) / 'envs' / name, system)) for name in environment_names(layout)))


def environment_allowance_gib(dependencies, *, mac, layout, python_version, linux=False):
    """Disk for the Python environments, by what setup will actually install."""
    ready = all(r['exists'] and not r['missing'] and not r['mismatched'] for r in dependencies.values())
    if mac:
        # A Mac environment has no CUDA packages: a fresh one measured 4.3 GB
        # including the package cache, against 30 GiB allowed for CUDA ones.
        return 1 if ready else 6
    if ready:
        return 1 if linux else 5     # nothing is installed; only the models are still to come
    if all(environment_in_place(r, python_version) for r in dependencies.values()):
        # A repair that adds ordinary packages. Even reinstalling the whole
        # Windows PyTorch as a copy (cuDNN repair) is a 1.78 GiB wheel plus
        # about 4.5 GB installed; a Linux unified environment is 5.3 GiB in all.
        return 10
    # New environments, or a new PyTorch stack or Python: downloaded afresh. A
    # Linux unified environment measured 5.4 GiB installed (the package cache is
    # hard linked to it, not a second copy) and about 7.5 GiB at its peak with
    # tools and the largest wheel in flight; Windows PyTorch alone is a 1.78 GiB
    # wheel plus about 4.5 GB installed. Two separate environments need twice.
    # Only Linux, where the cache is hard linked, uses the measured figure.
    if linux:
        return 12 if layout == 'unified' else 24
    # Windows copies PyTorch into each environment (the cache keeps its own copy): not yet measured down.
    return 30 if layout == 'unified' else 45


def digest(path, algorithm='sha256', git_blob=False):
    h = hashlib.new(algorithm)
    if git_blob:
        h.update(('blob %d\0' % path.stat().st_size).encode())
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def visible_device_selector(value):
    # CUDA reads the first entry of the list. An empty variable (or entry) is no choice, so the first GPU is used.
    return (value or '').split(',')[0].strip() or '0'


def select_gpu(rows, selector, from_environment):
    # Returns the rows ``selector`` names. --gpu keeps its exact meaning (index or full UUID); the environment
    # variable follows CUDA: an index, a UUID, or a unique prefix of one (with or without "GPU-").
    if not from_environment:
        return [r for r in rows if r['index'] == selector or r['uuid'] == selector]
    wanted = selector.lower()
    exact = [r for r in rows if r['index'] == selector or r['uuid'].lower() == wanted]
    if exact:
        return exact
    # A bare number is an index only: with no such index CUDA finds no device, even if a UUID begins with it.
    if not wanted or wanted.isdigit():
        return []
    return [r for r in rows if any(r['uuid'].lower().startswith(p) for p in (wanted, 'gpu-' + wanted))]


def selection_error(rows, selector, from_environment, matches):
    listing = '; '.join('%s: %s (%s)' % (r['index'], r['name'], r['uuid']) for r in rows)
    shown = ('CUDA_VISIBLE_DEVICES=%s' % selector) if from_environment else ('--gpu %s' % selector)
    if selector.upper().startswith('MIG-'):
        return ('%s names a MIG device, and MIG is not supported. Use the index or UUID of a whole GPU (nvidia-smi -L lists: %s), '
                'then retry. Include the report if this repeats.' % (shown, listing))
    if len(matches) > 1:
        return ('%s matches %d GPUs (nvidia-smi -L lists: %s). Use a longer UUID prefix or an index, then retry. '
                'Include the report if this repeats.' % (shown, len(matches), listing))
    if from_environment:
        return ('%s matches no GPU (nvidia-smi -L lists: %s). Set it to one index or UUID from the list, or remove the variable, '
                'then retry. Include the report if this repeats.' % (shown, listing))
    return ('Select one physical GPU by nvidia-smi index or full UUID with --gpu (nvidia-smi -L lists: %s). %s matches no GPU. '
            'Include the report if this repeats.' % (listing, shown))


def inventory(gpu=None):
    query = 'index,uuid,name,compute_cap,memory.total,memory.free,driver_version,pci.bus_id'
    from_environment = gpu is None
    selector = visible_device_selector(os.environ.get('CUDA_VISIBLE_DEVICES')) if from_environment else gpu
    detection = {}
    try:
        smi = nvidia_smi()
        result = subprocess_output.run_external([smi, '--query-gpu=' + query, '--format=csv,noheader,nounits'],
                                check=True, capture_output=True, timeout=20)
        rows = [dict(zip(query.split(','), map(str.strip, row))) for row in csv.reader(result.stdout.splitlines())]
        if not rows or any(set(row) != set(query.split(',')) for row in rows):
            raise ValueError('nvidia-smi returned an incomplete GPU inventory')
        # Unsupported numeric fields are also a failed observation, not proof
        # that the user has no GPU. Only the selected row has to be readable;
        # another GPU reporting N/A must not block an installation that worked.
        matches = select_gpu(rows, selector, from_environment)
        if len(matches) == 1:
            row = matches[0]
            float(row['memory.total']), float(row['memory.free'])
            int(row['driver_version'].split('.')[0])
            capability = tuple(map(int, row['compute_cap'].split('.')))
            if len(capability) != 2 or capability[0] <= 0 or not 0 <= capability[1] <= 9:
                raise ValueError('nvidia-smi returned an unknown compute capability: ' + row['compute_cap'])
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        from . import cuda_inventory
        try:
            fallback = cuda_inventory.probe(selector)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as fallback_error:
            raise RuntimeError('GPU detection failed. nvidia-smi: %s; CUDA: %s. '
                               'Check device access and the NVIDIA driver, then retry setup.' %
                               (error, fallback_error)) from fallback_error
        selected, rows = fallback['selected_gpu'], fallback['gpus']
        detection = dict(cuda_driver_api_version=fallback['cuda_driver_api_version'],
            warnings=[cuda_inventory.WARNING],
            gpu_detection=dict(source='cuda-driver', nvidia_smi_error=str(error),
                nvidia_smi_returncode=getattr(error, 'returncode', None),
                nvidia_smi_stderr=getattr(error, 'stderr', None)))
        logging.getLogger(__name__).info('%s nvidia-smi: %s', cuda_inventory.WARNING, error)
    else:
        if len(matches) != 1:
            raise ValueError(selection_error(rows, selector, from_environment, matches))
        selected = matches[0]
    try:
        capability = tuple(map(int, selected['compute_cap'].split('.')))
        if len(capability) != 2:
            capability = (0, 0)
    except (TypeError, ValueError):
        # Keep the raw driver result in inventory for the exported report.
        # Unknown must not be presented as an unsupported old GPU architecture.
        capability = (0, 0)
    ram = system_memory()
    limit, available = cgroup_capacity(include_reclaimable=True)
    total, free = (int(float(selected[name]) * 2**20) for name in ('memory.total', 'memory.free'))
    if total == GPU_MEMORY_NOT_READ:
        total = free = 0        # unknown; selected_gpu keeps what the driver said
    hardware = Hardware(selected['name'], capability, total, free,
        ram['total_bytes'], min(ram['available_bytes'], available) if available is not None else ram['available_bytes'],
        platform.system(), cgroup_ram_limit=limit, gpu_uuid=selected['uuid'],
        driver_version=selected['driver_version'])
    return {'hardware': hardware.to_dict(), 'selected_gpu': selected, 'gpus': rows,
            # On a Windows ARM computer an emulated x64 Python names AMD64; setup installs for the native processor.
            'kernel': platform.release(), 'platform': platform.platform(),
            'machine': 'ARM64' if windows_arm64(platform.system()) else platform.machine(),
            'cpu_threads': os.cpu_count(), 'swap_total_bytes': ram.get('swap_total_bytes'),
            'swap_free_bytes': ram.get('swap_free_bytes'), 'system_memory': ram,
            'compiler': shutil.which('cl' if platform.system() == 'Windows' else 'g++'), 'git': usable_git(),
            'git_found': shutil.which('git'), **detection}


# Windows reuses a detected Git from 2.38 and otherwise installs its own MinGit. 2.35.2 to 2.37 refuse a folder on a
# drive without owners (exFAT) or of another account and cannot be told, for one command, that it is FreeVideo's own
# (network.trust_own_folders).
WINDOWS_MIN_GIT = (2, 38)
# Seconds to wait before creating an environment again after another program held a file.
ENVIRONMENT_BUSY_WAITS = (3, 10, 30)
# Creating the environment waits longer: security software that scans the freshly
# unpacked Python can hold its file for minutes on a slow disk.
ENVIRONMENT_VENV_WAITS = (3, 10, 30, 60, 60)
# Times an environment that cannot be deleted is moved out of the way before that counts as a held file.
ENVIRONMENT_MOVES = 2
# What Windows' Python launcher answers when the interpreter an environment points to is gone.
WINDOWS_NO_PYTHON_EXIT = 103
ORPHANED_PYTHON_TEXT = 'No Python at'


def git_floor(system=None):
    return WINDOWS_MIN_GIT if (system or platform.system()) == 'Windows' else network.MIN_GIT


def needs_git(root, system):
    """Only model code from Git checkouts needs Git, and on Linux the source of the acceleration package where the one that
    came with FreeVideo is missing or damaged."""
    if system == 'Linux' and sage_source.carried(json.loads((PACKAGE / 'dependencies.json').read_text(encoding='utf-8'))['sageattention']['commit']) is None:
        return True
    return system == 'Darwin' or model_code.folder(root).name == 'vdn'


def no_source(error):
    """Whether a step stopped because no source could give a file, not because this computer could not keep it, nor because the
    file itself is not the one asked for: the official source, or every source, gave another. One mirror alone may answer with
    a page of its own."""
    rows = getattr(error, 'package_attempts', None) or []
    if any(row.get('error_class') in ('disk-full', 'write', 'access-denied') for row in rows):
        return False
    other = [row.get('error_class') in ('integrity', 'size') for row in rows]
    return bool(rows) and not all(other) and not any(wrong and row.get('source') == 'official' for wrong, row in zip(other, rows))


def usable_git(path=None, env=None):
    """The Git on PATH when it is new enough for clone(); None otherwise."""
    executable = shutil.which('git', path=path)
    version = network.git_version(executable, env) if executable else None
    return executable if version and version >= git_floor() else None


def gcc_major(executable, env=None):
    """Major version of a GCC driver, or None when it does not run or does not answer like GCC."""
    try:
        text = subprocess_output.output_external([str(executable), '-dumpfullversion', '-dumpversion'], env=env,
                                                 stderr=subprocess.DEVNULL, timeout=30)
        return int(text.split()[0].split('.')[0])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def host_compiler_choice(below, path=None, env=None, find=shutil.which, major=gcc_major):
    """Which C/C++ compiler builds GPU code when the toolkit accepts GCC only below major version `below`.

    ({}, ...) when the system compiler is accepted, or when its version cannot be told: the build then
    behaves as it always did. ({'CC': ..., 'CXX': ...}) when it is too new and a versioned pair
    (g++-15 and gcc-15 ...) is installed beside it. None when no installed compiler is accepted.
    """
    system = find('g++', path=path)
    version = major(system, env) if system else None
    if version is None or version < below:
        return {}
    for candidate in range(below - 1, 8, -1):
        cxx, cc = find('g++-%d' % candidate, path=path), find('gcc-%d' % candidate, path=path)
        if cxx and cc and major(cxx, env) == candidate and major(cc, env) == candidate:
            return {'CC': cc, 'CXX': cxx}
    return None


def pinned_compiler_identity(spec=None):
    """How FreeVideo's own GCC is named in the wheel cache key and in a build record."""
    spec = spec or json.loads((PACKAGE / 'gcc_linux.json').read_text(encoding='utf-8'))
    return 'conda-forge gcc ' + spec['version'] + ' static-libstdc++'


def existing_parent(path):
    """The nearest folder that exists; the root itself, there or not, when its whole drive is gone."""
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def prepared_precision(prepared):
    """Display name of a prepared model's weight format (Macs use the ConvRot int8 export)."""
    return 'ConvRot int8' if (prepared or {}).get('scale_granularity') == 'int8_convrot' else 'FP8'


def model_target(row, model_dir, encoder_dir, prepared_dir=None, *, look=False):
    """Where a file of the models belongs. `look`: only to see whether it is there (adaln_assets.asset_path)."""
    if row.get('at'):                   # it belongs to a model beside (one_base.along)
        return Path(row['at'])
    from .model_status import family
    if family(row) == 'image':
        from .image_gen.image_pack import target
        return target(row, model_dir)
    if row.get('sampling_file'):
        from .adaln_assets import asset_path
        from .sampling_assets import cache_root
        return asset_path(cache_root(model_dir), row['sampling_file'], look=look)
    if row.get('role') == 'latent_upscaler':
        return model_dir / 'latent_upscaler' / Path(row['file']).name
    if row.get('prepared'):
        if prepared_dir is None:
            raise ValueError('Prepared model download has no destination directory')
        from .adaln_assets import asset_path
        return asset_path(prepared_dir, row['file'], look=look)
    return (model_dir if model_places.is_video(row) else encoder_dir) / row['file']


# The scopes of --only that leave the installation without a video model of its own.
WITHOUT_OWN_MODEL = ('image', 'engine', 'shared')


def installation_model_files(prepared, reuse_cache, sampling_caches, model_dir=None, shared=False):
    """The file selection shared by planning and provisioning. `model_dir`: the installation's base model folder,
    so the decoder shards it already has (FP32 or FP16) are looked at (vae_files); without it, a new installation's.
    `shared`: only what a video needs whichever model makes it (the text encoder, the decoders, the upscaler): not the
    installation's own weights, nor the sampling tables that belong to them."""
    from . import prepared_model
    from .sampling_assets import install_files, usable_with
    files = list(required_models(json.loads((PACKAGE / 'model_files.json').read_text(encoding='utf-8')),
                                 shared or reuse_cache or prepared))
    from . import vae_files
    files = vae_files.select(files, model_dir)[0]
    if shared:
        return files
    files += prepared_model.files(prepared)
    if prepared and not prepared.get('variant') or (reuse_cache and usable_with(reuse_cache)):     # the tables belong to its weights
        files += install_files(bool(sampling_caches))
    return files


def measured_capability(root):
    """The card's capability as this installation measured it. Without that note, one that takes per-tensor weights: the two
    kinds of FP8 files are about the same size."""
    try:
        major, minor = read_state(Path(root) / 'kernel-capabilities.json')['hardware']['capability']
        return int(major), int(minor)
    except (KeyError, TypeError, ValueError):
        return 10, 0


def first_download_bytes(root):
    """What a new installation's video model is still to download, for a page to say before anything was checked: the files of the
    int8 model a new installation takes, less those already at their place with their size. An installation without a video model
    has it written down which kind of weights this card takes: that kind is counted. The check itself may find more to use
    (a cache of another program), or on a new installation's card plan the other kind: this is "about"."""
    from . import prepared_model
    from .long_paths import io_path
    root = Path(root)
    saved = read_machine(root)
    capability = measured_capability(root)
    fp8 = saved.get('prepared_format') == 'fp8' and not int8_from_the_base(root, saved, capability)
    return bytes_left(root, saved, capability if fp8 else (0, 0), None if fp8 else 'int8_convrot')


def bytes_left(root, saved, capability, scale):
    """What is still to download of a video model of this kind (prepared_model.select): the files not at their place with their size."""
    from . import one_base, prepared_model, whole_from_base
    from .long_paths import io_path
    # Where the check looks too: a place for the models chosen as this was installed is in its record.
    model_dir = Path(saved.get('model_root') or root / 'models' / 'vdn').expanduser()
    encoder_dir = Path(saved.get('encoder_model_root') or root / 'models' / 'encoder').expanduser()
    prepared = prepared_model.select(capability=capability, root=root, scale_granularity=scale)
    left, rows = 0, installation_model_files(prepared, None, True, model_dir)
    for row in whole_from_base.fetched(root, prepared, rows) + one_base.along(root, prepared, rows):
        try:
            there = io_path(Path(model_target(row, model_dir, encoder_dir, prepared['directory'], look=True))).stat().st_size == row['bytes']
        except OSError:
            there = False
        left += 0 if there else row['bytes']
    return left


def int8_from_the_base(root, saved, capability):
    """Whether an installation that has only a model beside takes the int8 weights where its card would take FP8: MiniMax H3 is here
    with that model, and most of the int8 weights are made from it, a fraction of the download (whole_from_base). The FP8 ones are
    somewhat faster on such a card (prepared_model.preferred_format) and stay the choice of a new installation, of one that has them, of one where
    they were asked for by name, and where less of them is still to come. Only on a card whose int8 kernels were seen to run."""
    from . import prepared_model, whole_from_base
    from .long_paths import io_path
    if not none_installed(saved) or saved.get('cache') or saved.get('prepared_format_asked') or capability is None:
        return False
    if read_state(Path(root) / 'kernel-capabilities.json').get('int8_ready') is not True:
        return False
    int8 = prepared_model.select(capability=capability, root=root, scale_granularity='int8_convrot')
    rows = prepared_model.files(int8)
    # Weights that are at their place already were made here: setup was stopped, or a file of theirs was lost, before that was written down.
    begun = any(row['file'].endswith('.safetensors') and io_path(Path(int8['directory']) / row['file']).is_file() for row in rows)
    return (begun or bool(whole_from_base.instead(root, int8, rows))) and (
        bytes_left(root, saved, capability, 'int8_convrot') < bytes_left(root, saved, capability, None))


def resolve_prepared_format(requested, saved, hardware):
    """The prepared model format of this setup run: 'int8_convrot' or 'fp8'.

    An explicit choice wins. Otherwise an installation keeps the format it
    recorded, and one from before the choice existed keeps its FP8 model, so an
    update never starts a model download by itself. A fresh installation takes
    the faster format for its GPU.
    """
    choices = {'int8': 'int8_convrot', 'int8_convrot': 'int8_convrot', 'fp8': 'fp8'}
    if requested in choices:
        return choices[requested]
    if requested not in (None, 'auto'):
        raise ValueError('Unknown prepared model format: ' + str(requested))
    recorded = saved.get('prepared_format')
    if recorded in ('int8_convrot', 'fp8'):
        return recorded
    if saved.get('cache'):
        return 'fp8'
    from .prepared_model import preferred_format
    return preferred_format(hardware) or 'fp8'


def measured_hardware(plan, run_dir):
    """The card as the installed engine measured it, for machine.json, when setup itself could not read its memory: the pages
    take the sizes they offer from it. Nothing otherwise, as the plan of this run has it then."""
    planned = plan.get('inventory', {}).get('hardware')
    if not isinstance(planned, dict) or planned.get('vram_total') != 0:
        return {}
    from .device_change import KEPT_KEYS
    try:
        measured = json.loads((Path(run_dir) / 'kernel-capabilities.json').read_text(encoding='utf-8'))['hardware']
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    if measured.get('gpu_uuid') != planned.get('gpu_uuid') or not measured.get('vram_total'):
        return {}
    return {'hardware': {key: value for key, value in dict(planned, **measured).items() if key in KEPT_KEYS}}


def require_int8_kernels(plan, kernel_report):
    """Stop a setup that installs the int8 model unless its GPU kernels passed on this machine.

    machine.json is written only after every step, so the installation keeps
    the model it had.
    """
    wanted = plan.get('prepared_format')
    if wanted not in ('int8_convrot', 'fp8') or plan.get('inventory', {}).get('hardware', {}).get('system') == 'Darwin':
        return
    from .kernel_capabilities import readiness
    rows = json.loads(Path(kernel_report).read_text(encoding='utf-8')).get('kernel_probes', [])
    checked = readiness(rows)
    if wanted == 'fp8':
        if checked.get('compatible_only'):   # Windows refused the modules the FP8 model needs; only the int8 model runs without
            raise RuntimeError(next(row['refused'] for row in rows if row.get('refused')))
        return
    if not checked.get('int8_ready'):
        raise RuntimeError('The int8 model needs int8 GPU kernels, and they did not pass on this GPU. The '
                           'installation keeps its current model. Details: ' + str(kernel_report))


OFFLINE_REFUSAL = ('This folder holds an installation from offline packages; automatic installation does not change it. '
                   'Open it with the FreeVideo launcher; missing files are added under "Models".')


def offline_installation(root):
    """Whether an engine folder belongs to an installation from offline packages."""
    from .kept_records import offline
    return offline(root.parent)


PREPARE_KEY = 'install-prepare'


def prepare_step(ui, name, done=None, total=None):
    """One running task for the silent steps between the model scan and the first real task.

    Without it the card keeps the last finished event (the model scan) for as long as the
    environment, the network and the download tools are examined.
    """
    with ui._lock:
        if PREPARE_KEY not in ui.tasks:
            ui.begin(PREPARE_KEY, 'Preparing installation')
        elif ui.tasks[PREPARE_KEY]['state'] != 'running':
            return  # Finished: a late step must not bring the card back to it.
        if ui.tasks[PREPARE_KEY].get('step') != name:
            ui.tasks[PREPARE_KEY]['event_tick'] = 0.  # Short steps must each reach the card.
        ui.tasks[PREPARE_KEY]['step'] = name
        shown = '%s %d / %d' % (name, done or 0, total) if total else name
        ui.update(PREPARE_KEY, activity='note', name=shown, detail=shown, unit='items',
                  done=done or 0, total=total or 0)


def prepare_end(ui, success=True):
    """Finish the step once; a repeated end would bring its finished line back as the card's last event."""
    with ui._lock:
        if ui.tasks.get(PREPARE_KEY, {}).get('state') == 'running':
            ui.end(PREPARE_KEY, success=success)


# An installation that finds another one running (two launchers open, or the launcher and the page) waits for it.
INSTALL_WAIT_SECONDS, INSTALL_WAIT_POLL = 1800., 1.
# An update and a cleanup hold setup.lock too.
INSTALL_WAIT = 'FreeVideo is installing, updating or cleaning up; continues after it'


def wait_for_installation(error, ui, deadline):
    """True once the installation that refused `error`'s lease has ended. Only setup.lock is waited for: engine.lock
    alone means a video or picture is being made, which is answered at once. A cancel ends the process, as before."""
    path = Path(getattr(error, 'busy_lock_path', None) or '')
    if path.name != 'setup.lock':
        return False
    while time.monotonic() < deadline:
        prepare_step(ui, INSTALL_WAIT)
        try:
            with runtime_lock(path, inherit=False):
                return True
        except BlockingIOError:
            time.sleep(INSTALL_WAIT_POLL)
    return False


def installed_release(root):
    """The stamp of the engine this folder runs now; {} when there is none."""
    from .desktop_runtime import source_release
    try:
        source = read_state(Path(root).expanduser() / 'machine.json').get('source')
    except OSError:
        source = None
    return source_release(source) if source else {}


def replaceable_links(source, target):
    """Remove the links in target that a copy of source makes again: shutil.copytree writes over files but stops at a
    link that is already there, which an unfinished setup leaves. Only links go, never a file or a folder."""
    for folder, folders, files in os.walk(source):
        for name in (*folders, *files):
            link = Path(folder, name)
            placed = Path(target) / link.relative_to(source)
            if link.is_symlink() and placed.is_symlink():
                placed.unlink()


def launcher_python(uv, prepared, request, version, env):
    """The Python the launcher installed in `prepared`, when it is this version and answers. One that cannot be
    started or does not answer in time (security software) is not used: setup installs its own instead."""
    try:
        found = subprocess_output.run_external([str(uv), '--no-config', 'python', 'find', '--managed-python',
                                                '--no-python-downloads', request],
                                               env=dict(env, UV_PYTHON_INSTALL_DIR=str(prepared)), capture_output=True, timeout=30)
        if found.returncode:
            return None
        candidate = Path(found.stdout.strip())
        if not candidate.is_file() or not candidate.resolve().is_relative_to(prepared.resolve()):
            return None
        check = subprocess_output.run_python([str(candidate), '-I', '-B', '-c',
            'import platform; print(platform.python_version())'], capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return candidate if check.returncode == 0 and check.stdout.strip() == version else None


def updated_meanwhile(root, before):
    """Whether another window updated the engine to a newer one than this code since `before` was read. Going on would
    put the older engine back. A version that did not change was already there when the person confirmed."""
    from .desktop_runtime import source_release
    from .release_notes import older
    now = installed_release(root)
    return now != before and older(source_release(SOURCE), now)


def replaces_no_more(value, accepted):
    """Whether every damaged file this plan replaces was in the accepted one: those replaced by now are in it no longer.
    The names the old files are kept under stay the accepted ones, where those are still free."""
    from .model_repair import reuse_names
    rows, known = value.get('replace_models') or [], accepted.get('replace_models') or []
    reuse_names(rows, known)
    return all(row in known for row in rows)


def same_choices(value, accepted, unfinished=False):
    """Whether a plan made again after a wait keeps what was accepted before it and has nothing left to download; one
    that goes on with an `unfinished` installation, whether it downloads nothing that was not accepted."""
    def device(plan):
        inventory = plan.get('inventory') or {}
        return inventory.get('selected_device') or (inventory.get('selected_gpu') or {}).get('uuid')
    return (all(value.get(key) == accepted.get(key) for key in ('storage', 'disk_mode', 'model_dir', 'encoder_dir', 'device_backend'))
            and device(value) == device(accepted)
            and (replaces_no_more(value, accepted) and download_bytes(value) <= download_bytes(accepted) if unfinished else
                 not any(value.get(key) for key in ('replace_models', 'model_download_bytes', 'package_download_bytes'))))


def installation_busy(root, ui):
    """Say that another task holds the installation, and which processes do; the exit code."""
    prepare_end(ui, False)
    from .locking import ENGINE_BUSY, describe_lock_holders
    print(ENGINE_BUSY, file=sys.stderr)
    holders = []
    try:
        holders = describe_lock_holders([Path(root) / 'setup.lock', os.environ.get('FREEVIDEO_LOCK_PATH', str(Path(root) / 'engine.lock'))])
        for line in holders:
            print(line, file=sys.stderr)
    except Exception:
        pass
    # The launcher and the page name the failure by this cause; without it they read the whole log, whose first
    # line is the plan, and the card cannot say that another task holds the installation.
    ui.event('failure', error='\n'.join([ENGINE_BUSY, *holders]))
    return 1


def read_state(path, warnings=None):
    """The JSON record in an installation state file, or {} when there is none that can be used.

    A file that is empty, cut short or not JSON (a power loss can leave a zero-filled one) is
    ignored and named in ``warnings``, so one damaged record no longer ends every check; setup
    keeps the former machine.json as machine.before.json. A file that cannot be read at all
    (permissions, a locked disk) still raises, with its path in the error."""
    path = Path(path)
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(value, dict):
            raise ValueError('not a JSON object')
    except ValueError as error:
        if warnings is not None:
            warnings.append('%s in the installation folder could not be read (%s), so its saved settings were not used.'
                            % (path.name, str(error)[:80]))
        return {}
    return value


def moved_with(root, value, was):
    """`value`, a record of the installation that was in the folder `was`, with each path that moved along named where it is."""
    from .long_paths import io_path
    if isinstance(value, dict):
        return {key: moved_with(root, each, was) for key, each in value.items()}
    if isinstance(value, list):
        return [moved_with(root, each, was) for each in value]
    try:
        moved = Path(root) / Path(value).relative_to(was)
        return str(moved) if io_path(moved).exists() else value
    except (OSError, TypeError, ValueError):        # no path, or of another folder
        return value


def read_machine(root, warnings=None):
    """machine.json of the installation in `root`. Its folder may have been moved since, or be on a drive with another letter:
    its models are taken where they are now, not looked for, or downloaded again, where they were. The folder it was copied
    from is still there: nothing is changed then."""
    from .long_paths import io_path
    saved = read_state(Path(root) / 'machine.json', warnings)
    was = saved.get('root')
    try:
        moved = isinstance(was, str) and bool(was) and Path(was) != Path(root) and not io_path(Path(was)).exists()
    except (OSError, ValueError):
        moved = False
    return moved_with(root, saved, was) if moved else saved


def no_download_tool(env):
    """Why nothing can be downloaded here, or None. On Windows Python's own HTTPS does it where no curl starts."""
    if platform.system() == 'Windows' or curl_executable(env) is not None:
        return None
    return missing_curl_message(env)


def plan(args, *, local_progress=None, stage=None):
    root = args.root.expanduser().resolve()
    warnings = []
    saved = read_machine(root, warnings)
    storage = getattr(args, 'storage', None) or saved.get('storage', 'compact')
    layout = select_layout(getattr(args, 'environment', None), saved)
    # v0.2.0 stored the encoder directory only in its retained setup plan.
    prior_path = Path(saved['setup_run']) / 'plan.json' if saved.get('setup_run') else None
    prior = read_state(prior_path, warnings) if prior_path else {}
    # Hardware detection is the default for fresh installs, updates and retries.
    # Saved benchmark caps must never silently follow a user onto a larger GPU.
    keep_limits = getattr(args, 'keep_resource_limits', False)
    vram_gib = args.vram_gib if args.vram_gib is not None else saved.get('vram_gib') if keep_limits else None
    ram_gib = args.ram_gib if args.ram_gib is not None else saved.get('ram_gib') if keep_limits else None
    fixture = json.loads(args.hardware_json.read_text(encoding='utf-8')) if args.hardware_json else None
    mac_target = (fixture or {}).get('hardware', {}).get('system', platform.system()) == 'Darwin'
    if mac_target:
        from .macos_bootstrap import preflight
        snapshot, resources, errors = preflight(args, fixture, ram_gib=ram_gib, vram_gib=vram_gib)
        system, windows_target, layout = 'Darwin', False, 'unified'
        target_machine = None
        cache_format = dict(capability=None, scale_granularity='int8_convrot')
        prepared_format = 'int8_convrot'
    else:
        if not args.hardware_json and not setup_supported(platform.system(), platform.machine()):
            raise RuntimeError('One-click setup supports Linux x86_64 or ARM64 and native Windows x64 or ARM64.')
        snapshot = json.loads(args.hardware_json.read_text(encoding='utf-8')) if args.hardware_json else inventory(args.gpu)
        warnings.extend(snapshot.get('warnings', []))
        hardware = Hardware.from_dict(snapshot['hardware'])
        errors = []
        if not setup_supported(hardware.system, snapshot.get('machine', '')):
            errors.append('This installer supports Linux x86_64 or ARM64 and native Windows x64 or ARM64.')
        windows_target = hardware.system == 'Windows'
        # A replayed snapshot (--hardware-json) plans for its own processor, not this machine's.
        target_machine = snapshot.get('machine') or None
        if windows_target and layout != 'unified':
            errors.append('Native Windows uses the unified environment. Rerun with --environment unified.')
            layout = 'unified'
        if windows_target and getattr(args, 'rebuild_sage', False):
            errors.append('Windows uses the tested Sage2 wheel; --rebuild-sage is a Linux source-build option.')
        driver = str(snapshot['selected_gpu']['driver_version']).strip()
        # An unreadable version is left to the later checks instead of blocking setup.
        major = re.match(r'\d+', driver)
        cuda_api = snapshot.get('cuda_driver_api_version')
        compatibility = hardware.cuda_compatibility()
        # A card below the hardware floor is the reason, and a driver update cannot help it: only that is said (its own line
        # names the driver too). An unknown capability keeps the driver line, as an old driver can be why it is unknown.
        below_floor = compatibility['status'] == 'CUDA_ARCH_UNSUPPORTED'
        # Likewise a card whose graphics memory holds not even the smallest video: a new driver would not make it run, so
        # only its memory is said (#1479: a 4 GB card was sent to update its driver first).
        from .capabilities import too_little_gpu_memory
        below_memory = not below_floor and too_little_gpu_memory(snapshot['hardware'], hardware.system)
        if below_memory:
            errors.append(GPU_MEMORY_TOO_SMALL % max(1, round(hardware.vram_total / GiB)))
        if not below_floor and not below_memory and (
                cuda_api < 13000 if cuda_api is not None else (major and int(major.group()) < 580)):
            # The card names the graphics card too; brackets would end its pattern early.
            model = re.sub(r'[()\r\n]', '', str(snapshot['selected_gpu'].get('name') or '')).strip()
            # The CUDA fallback reads no driver version; leave it out instead of printing a gap. The minimum is the
            # engine's PyTorch (CUDA 13), whatever runs it.
            errors.append('NVIDIA driver%s%s is older than 580, the minimum for the FreeVideo GPU runtime; update the driver first.'
                          % (' ' + driver if driver else '', ' (%s)' % model if model else ''))
        if compatibility['error']:
            errors.append(compatibility['error'])
        snapshot['cuda_compatibility'] = compatibility
        # A missing or too old Git is replaced by FreeVideo's own.
        if offline_installation(root):
            # Its sources carry no Git history and its Python is the package's.
            errors.append(OFFLINE_REFUSAL)
        curl_env = dict(os.environ, FREEVIDEO_HOME=str(root))
        if not args.hardware_json and (missing := no_download_tool(curl_env)):
            errors.append(missing)
        resources = None
        try:
            resources = resource_budget(hardware, vram_gib=vram_gib, ram_gib=ram_gib)
            resources['ram_budget_bytes'] = max(0, resources['ram_budget_bytes'])
        except ValueError as error:
            errors.append(str(error))
        system = hardware.system
        cache_format = dict(capability=hardware.capability)
        prepared_format = resolve_prepared_format(getattr(args, 'prepared_format', 'auto'), saved, hardware)
        if (prepared_format == 'int8_convrot' and getattr(args, 'prepared_format', 'auto') in (None, 'auto')
                and getattr(args, 'reuse_models', None) and not getattr(args, 'cache', None)):
            # A fresh installation pointed at an existing FP8 model reuses it
            # instead of downloading the int8 one; switching stays a choice.
            from . import install_tuning
            if (install_tuning.discover_prepared(args.reuse_models, hardware.capability, scale_granularity='int8_convrot') is None
                    and install_tuning.discover_prepared(args.reuse_models, hardware.capability) is not None):
                prepared_format = 'fp8'
        if getattr(args, 'cache', None) and getattr(args, 'prepared_format', 'auto') in (None, 'auto'):
            # An explicitly named cache keeps its own format.
            prepared_format = ('int8_convrot' if cache_compatible(args.cache, hardware.capability, scale_granularity='int8_convrot')
                               else 'fp8')
        if (prepared_format == 'fp8' and getattr(args, 'prepared_format', 'auto') in (None, 'auto') and getattr(args, 'only', 'all') not in WITHOUT_OWN_MODEL
                and getattr(args, 'model_source', 'prepared') == 'prepared' and not getattr(args, 'cache', None) and not getattr(args, 'rebuild_cache', False)
                and int8_from_the_base(root, saved, hardware.capability)):
            from .install_tuning import discover_prepared
            if discover_prepared(getattr(args, 'reuse_models', None), hardware.capability) is None:     # FP8 weights that are here are used
                prepared_format = 'int8_convrot'
        if prepared_format == 'int8_convrot':
            cache_format['scale_granularity'] = 'int8_convrot'
    if uv_folder_problem(root, layout, system):
        errors.append('The path of the installation folder has a character such as \u2160 or \u2460. Setup cannot use it '
                      'while the FreeVideo source is in a folder with a space in its path. Choose another installation folder. (%s)' % root)
    model_dir = Path(args.models or saved.get('model_root') or root / 'models' / 'vdn').expanduser().resolve()
    encoder_dir = Path(args.encoder_models or saved.get('encoder_model_root') or prior.get('encoder_dir') or root / 'models' / 'encoder').expanduser().resolve()
    for folder in (root, model_dir, encoder_dir):
        if not existing_parent(folder).exists():   # a Windows drive that is gone: nothing below can be measured
            raise ValueError(disk_space.NOT_CONNECTED % folder)
    reuse_cache = args.cache.expanduser().resolve() if args.cache else None
    own_model = False
    if reuse_cache is None and not getattr(args, 'rebuild_cache', False):
        revision = json.loads((PACKAGE / 'dependencies.json').read_text(encoding='utf-8'))['models']['vdn_revision']
        from . import prepared_model
        own = prepared_model.select(root=root, **cache_format) if getattr(args, 'model_source', 'prepared') == 'prepared' else None
        for name in ('machine.json', 'prepared-cache.json'):
            cache_record = root / name
            if cache_record.is_file():
                # machine.json was reported above when it was damaged; do not repeat it here.
                record = read_state(cache_record, warnings if name != 'machine.json' else None)
                candidate = record.get('cache')
                if candidate and record.get('model_revision') == own_record(root, candidate).get('model_revision', revision) and cache_compatible(candidate, **cache_format):
                    if own and Path(candidate).resolve() == Path(own['cache']).resolve():
                        # The installation's own downloaded model: plan it like a fresh
                        # download, so a missing or damaged file is listed and fetched again.
                        own_model = True
                        break
                    reuse_cache = Path(candidate)
                    break
    if reuse_cache is None and not own_model and not getattr(args, 'rebuild_cache', False):
        from .install_tuning import discover_prepared
        reuse_cache = discover_prepared(getattr(args, 'reuse_models', None), **cache_format)
    from . import prepared_model
    prepared = None
    model_source = getattr(args, 'model_source', 'prepared')
    if reuse_cache is None and not getattr(args, 'rebuild_cache', False) and model_source == 'prepared':
        prepared = prepared_model.select(root=root, **cache_format)
    prepared_dir = prepared['directory'] if prepared else None
    if mac_target and reuse_cache is None and prepared is None:
        errors.append('No verified native-compatible prepared model is available. Source conversion is not supported on Mac.')
    # New installations prepare every quality level; an existing one keeps its
    # earlier choice (off if it predates the option) unless the flag says otherwise.
    sampling_caches = getattr(args, 'sampling_caches', None)
    if sampling_caches is None:
        sampling_caches = prior['sampling_caches'] if isinstance(prior.get('sampling_caches'), bool) else not saved.get('ready')
    sampling_caches = bool(sampling_caches)
    only = getattr(args, 'only', 'all')
    # 'engine' is a first start: the packages and GPU kernel checks, no model file at all (the text encoder included); models come afterwards, one by one.
    only_engine = only == 'engine'
    only_image = only in ('image', 'engine')
    # 'shared': what every video needs beside a model, for one that is made with a model that was installed beside the installation's own.
    only_shared = only == 'shared'
    if (only_engine or only_shared) and saved.get('ready') and not none_installed(saved):
        # The machine record would lose the video model's cache and say it is not installed (its files stay).
        errors.append('The video model is installed in this folder; an engine-only setup would hide it. '
                      'Run the full setup instead.')
    image_group = image_download = None
    if only_engine:
        image_download = 0
    elif only_image:
        from .image_gen import image_pack
        # Without a choice, a setup run again keeps the image model it installed before.
        image_group = image_pack.first_group(getattr(args, 'image_choice', None)
                                             or image_pack.first_choice(saved.get('image_group')))
        found = image_pack.status(model_dir, group=image_group)
        image_download = found['total_bytes'] - found['verified_bytes']
    from .model_folder import without_held
    files = [] if only_image else without_held(installation_model_files(prepared, reuse_cache, sampling_caches, model_dir, shared=only_shared), prepared)
    from . import one_base
    beside_files = one_base.along(root, prepared, files)
    files += beside_files
    local_reuse = None
    local_folder = getattr(args, 'reuse_models', None)
    local_manifest = getattr(args, 'reuse_models_manifest', None)
    from .launcher_settings import saved_model_libraries
    saved_libraries = saved_model_libraries()
    if local_folder or local_manifest or saved_libraries:
        from .local_models import scan, scan_many, can_link, key as local_key
        previous_reuse = None
        approved = getattr(args, 'approved_plan', None)
        if approved:
            previous_reuse = json.loads(Path(approved).read_text(encoding='utf-8')).get('local_models')
        scan_cache = root / 'local-model-scan.json'
        if not previous_reuse and scan_cache.is_file():
            # What an earlier check hashed; scan() still hashes any file whose size, times or inode changed.
            try:
                previous_reuse = json.loads(scan_cache.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                previous_reuse = None
            if not (isinstance(previous_reuse, dict) and isinstance(previous_reuse.get('matches'), dict)):
                previous_reuse = None
        needed = [row for row in files if not model_target(row, model_dir, encoder_dir, prepared_dir).exists()]
        if local_manifest:
            if Path(local_manifest).stat().st_size > 512 * 1024:
                raise ValueError('Model library manifest is too large')
            libraries = json.loads(Path(local_manifest).read_text(encoding='utf-8'))
            if not isinstance(libraries, dict) or libraries.get('version') != 1 or not isinstance(libraries.get('roots'), list):
                raise ValueError('Invalid model library manifest')
            directories = ([str(local_folder)] if local_folder else []) + libraries['roots']
            from .local_models import library_roots
            directories = library_roots(library_roots(directories) + saved_libraries, keep_first=True)
            # Folders the person chose to skip for this check (one held too much to check), saved ones included.
            skipped = libraries.get('skip', [])
            if not isinstance(skipped, list) or any(not isinstance(path, str) for path in skipped):
                raise ValueError('Invalid model library manifest')
            if skipped:
                left_out = set(library_roots(skipped, skip_missing=True))
                directories = [path for path in directories if path not in left_out]
            scan_library = lambda: scan_many(directories, needed, prior=previous_reuse, callback=local_progress)
        elif saved_libraries:
            from .local_models import library_roots
            directories = library_roots(([str(local_folder)] if local_folder else []) + saved_libraries, keep_first=True)
            scan_library = lambda: scan_many(directories, needed, prior=previous_reuse, callback=local_progress)
        else:
            scan_library = lambda: scan(local_folder, needed, prior=previous_reuse, callback=local_progress)
        try:
            local_reuse = scan_library()
        except OSError as error:
            if not getattr(args, 'download_list', False):
                raise
            from .model_guidance import DownloadListError
            original = str(error)
            if error.__cause__ is not None:
                original += '\n' + str(error.__cause__)
            raise DownloadListError('read', original_error=original) from error
        if local_reuse['matches'] and root.is_dir():
            try:
                save(scan_cache, dict(root=local_reuse['root'], matches=local_reuse['matches']))
            except OSError:
                pass  # The next check hashes again; nothing depends on this file.
        local_reuse['copy_mode'] = bool(getattr(args, 'copy_existing_models', False))
        local_reuse['copy_bytes'] = local_reuse['linked_bytes'] = 0
        for row in needed:
            record = local_reuse['matches'].get(local_key(row))
            if record:
                parent = existing_parent(model_target(row, model_dir, encoder_dir, prepared_dir).parent)
                record['method'] = 'hardlink' if not local_reuse['copy_mode'] and can_link(record['source'], parent) else 'copy'
                local_reuse['linked_bytes' if record['method'] == 'hardlink' else 'copy_bytes'] += row['bytes']
    from . import whole_from_base
    made = whole_from_base.instead(root, prepared, files, but=(local_reuse or {}).get('matches', {}))
    made_here = {row['file'] for row, *_ in made}
    files += [small for _, small, _ in made]
    groups = {}
    present = 0
    model_entries = []
    from . import model_repair
    mismatches = model_repair.read(root)
    # The picture models' check records the files it found different in its own folder: a file the video install shares
    # (the text encoder) is then listed for the review by any plan, not only a picture-only one.
    from .image_gen import image_pack
    try:
        pack_records = model_repair.read(image_pack.base(model_dir))
    except OSError:
        pack_records = {}      # unreadable now (a scanner, a file where the folder should be): nothing to add, nothing breaks
    for key, record in pack_records.items():
        # Both places may hold a record of one file: the one whose identity is the file's now is the current one.
        # A path that cannot be looked at (a disk that is not there, no permission, a character it cannot hold) keeps
        # the installation folder's record, and the other records are merged all the same.
        try:
            if key in mismatches:
                current = model_repair.identity(Path(key))
                if (not model_repair.same_identity(current, mismatches[key])
                        and model_repair.same_identity(current, record)):
                    mismatches[key] = record
            else:
                mismatches[key] = record
        except (OSError, ValueError):
            mismatches.setdefault(key, record)
    replace_models = []
    reserved = set()
    if image_group:
        # The shared text encoder (the video model's file too) that a picture-only setup would otherwise refuse to
        # touch: a file that differs is listed for the review like any model, and replaced only after it.
        for row in image_pack.rows(group=image_group):
            if row.get('shared'):
                replacement = model_repair.replacement(image_pack.target(row, model_dir), row, mismatches, reserved)
                if replacement:
                    replace_models.append(replacement)
    check_download_list = bool(getattr(args, 'download_list', False))
    stamps_path = root / 'verified-models.json'
    stamps = load_ledger(stamps_path, retain=False) if check_download_list else {}
    # The check leaves the installer's ledger alone and keeps what it hashed in a file of its own.
    checked_path = root / 'download-list-checks.json'
    try:
        checked = json.loads(checked_path.read_text(encoding='utf-8')) if check_download_list and checked_path.is_file() else {}
    except (OSError, ValueError):
        checked = {}
    ledger_stamps = dict(stamps)
    # A record this check made is newer than the ledger's for the same file whenever the two differ.
    stamps = dict(ledger_stamps, **(checked if isinstance(checked, dict) else {}))
    checked_paths = set()
    for row in files:
        path = model_target(row, model_dir, encoder_dir, prepared_dir)
        replacement = model_repair.replacement(path, row, mismatches, reserved)
        if replacement:
            replace_models.append(replacement)
        size_matches = not replacement and path.is_file() and path.stat().st_size == row['bytes']
        if size_matches and check_download_list:
            # Only the explicit third-party list needs this check during planning.
            # Normal setup keeps its cheap estimate and deferred verification.
            from .provision import verified
            hf_directory = Path(prepared_dir) if row.get('prepared') else model_dir if model_places.is_video(row) else encoder_dir
            size_matches = verified(path, row, stamps, mode=getattr(args, 'verify', 'auto'), hf_directory=hf_directory)
            checked_paths.add(str(path))
        present += row['bytes'] if size_matches else 0
        device = existing_parent(path.parent)
        entry = groups.setdefault(str(device), {'path': str(device), 'needed_bytes': 0,
                                                'free_bytes': disk_space.free_bytes(device)})
        local = (local_reuse or {}).get('matches', {}).get(row['repo'] + '/' + row['file'])
        model_entries.append((row, ('verified' if check_download_list else 'found') if size_matches else 'verified' if local or row['file'] in made_here else 'download'))
        entry['needed_bytes'] += 0 if size_matches or local and local['method'] == 'hardlink' else row['bytes']
        partial = path.with_suffix(path.suffix + '.partial')
        if not size_matches and not local and partial.is_file() and partial.stat().st_size <= row['bytes']:
            # Only the streaming strategy can reuse this contiguous prefix.
            # Its completed content must still pass the pinned hash check.
            entry['resume_bytes'] = entry.get('resume_bytes', 0) + partial.stat().st_size
    remembered = {name: value for name, value in stamps.items() if name in checked_paths and ledger_stamps.get(name) != value}
    if check_download_list and root.is_dir() and remembered != checked:
        try:
            save(checked_path, remembered)  # The next check does not hash these files again unless they change.
        except OSError:
            pass
    # Stream directly into final FP8 groups. The pinned model occupies ~45.3
    # GiB; allow 52 GiB including the largest group in progress. Never credit
    # future source deletion toward the space needed to complete conversion.
    if stage:
        stage('Checking the environment')
    dependencies = dependency_status(root, layout, system)
    environments_ready = all(r['exists'] and not r['missing'] and not r['mismatched'] for r in dependencies.values())
    python_version = None if mac_target else bootstrap_versions(
        json.loads((PACKAGE / 'bootstrap_versions.json').read_text(encoding='utf-8')), system, target_machine)['python']
    linux_target = not mac_target and not windows_target
    environment_gib = environment_allowance_gib(dependencies, mac=mac_target, layout=layout, python_version=python_version,
                                                linux=linux_target)
    # With the environment in place only the space that must stay free is asked for on top of the files, as in the
    # space-saving installation Windows turns to by itself (install_disk).
    margin = (2 if environments_ready else ENVIRONMENT_MARGIN_GIB) if linux_target else 10
    extra = (0 if reuse_cache or prepared or only_shared else 52) + environment_gib + margin
    from .install_disk import budget as disk_budget
    reviewed = (json.loads(Path(args.approved_plan).read_text(encoding='utf-8'))
                if getattr(args, 'approved_plan', None) else saved)
    disk_plan = disk_budget(groups, root, extra,
        eligible=bool(windows_target and layout == 'unified' and (reuse_cache or prepared)
                      and getattr(args, 'model_downloader', 'auto') != 'xet'),
        environments_ready=environments_ready,
        keep_extreme=reviewed.get('disk_mode') == 'extreme',
        cache=root / 'downloads' / 'uv-cache', cache_gib=environment_gib)
    extra = disk_plan['environment_cache_safety_gib']
    errors.extend(disk_plan['errors'])
    if stage:
        stage('Checking the environment')
    package_download_bytes = reinstall_download_bytes(dependencies, system, root=root,
        disk_mode=disk_plan['mode'])
    if mac_target:
        errors.extend(disk_space.problem_messages([root, model_dir, encoder_dir]))
    elif not windows_target:
        errors.extend(disk_space.problem_messages([root], [model_dir, encoder_dir]))
    if reuse_cache and not cache_compatible(reuse_cache, **cache_format):
        errors.append('--cache must contain a prepared FP8 cache compatible with this GPU scale format.')
    from .download_settings import read as download_preferences
    def native_git_available():
        from .macos_bootstrap import available_git
        return available_git() is not None
    if stage:
        stage('Testing download sources')
    networking = network.plan(json.loads((PACKAGE / 'dependencies.json').read_text(encoding='utf-8')),
        bootstrap_versions(json.loads((PACKAGE / 'bootstrap_versions.json').read_text(encoding='utf-8')), system, target_machine), layout,
        mode=getattr(args, 'network', 'auto'), timeout=getattr(args, 'network_timeout', 5),
        offline=bool(args.hardware_json or errors),
        git_available=not mac_target or bool(args.hardware_json) or native_git_available(),
        env=dict(os.environ, FREEVIDEO_HOME=str(root)),
        proxy_mode=download_preferences(root / 'download-settings.json')['proxy_mode'],
        progress=(lambda message: stage('Testing download sources', message['done'], message['total'])) if stage else None)
    networking['download_settings_path'] = str(root / 'download-settings.json')
    prepared_missing = prepared and any(
        not model_target(row, model_dir, encoder_dir, prepared_dir).is_file()
        for row in files if row.get('prepared') and not
        (local_reuse or {}).get('matches', {}).get(row['repo'] + '/' + row['file']))
    if prepared_missing and not args.hardware_json and not errors:
        if stage:
            stage('Testing download sources')
        error = prepared_model.access_error(prepared, networking)
        if error:
            errors.append(error)
    from .model_transfer import policy as transfer_policy
    build = build_parallelism(resources['ram_budget_bytes'], snapshot.get('cpu_threads') or 1) if resources and not windows_target and not mac_target else None
    transfers = transfer_policy(resources['ram_budget_bytes'], build['estimated_peak_bytes'] if build else 0) if resources else None
    if disk_plan['mode'] == 'extreme':
        transfers = dict(transfers or {}, file_workers=1, overlap_build=False, mode='streaming-space-saver')
    from .model_status import inventory as model_inventory
    value = {'schema_version': 1, 'engine_version': __version__, 'root': str(root), 'inventory': snapshot, 'policy_estimate': None,
            'installation_resources': resources,
            'storage': storage,
            'disk_mode': disk_plan['mode'], 'disk_policy': disk_plan,
            'storage_preparation': ('Download verified slim %s weights and fixed AdaLN tables; no original transformer or local conversion'
                                    % prepared_precision(prepared)
                                    if prepared else 'Stream CPU merge directly to FP8 groups; no complete BF16 intermediate cache'),
            'storage_cleanup': ('After cache verification and GPU probes, remove only unchanged conversion-only weights downloaded/copied into this installation; borrowed originals and outputs are retained'
                                if storage == 'compact' else 'Retain original conversion weights for future re-quantization'),
            'network': networking,
            'model_transfer': transfers,
            'model_downloader': getattr(args, 'model_downloader', 'auto'),
            'allow_model_restart': getattr(args, 'allow_model_restart', False),
            'local_models': local_reuse,
            'replace_models': sorted(replace_models, key=lambda row: row['path']),
            'model_groups': model_inventory(model_entries),
            'environment_layout': layout,
            'environment_count': len(environment_names(layout)),
            'vram_gib': vram_gib, 'ram_gib': ram_gib,
            'resource_mode': 'auto' if vram_gib is None and ram_gib is None else 'capacity-limits',
            'dependencies': dependencies,
            'model_dir': str(model_dir), 'encoder_dir': str(encoder_dir),
            'reuse_cache': str(reuse_cache) if reuse_cache else None,
            'prepared_model': prepared, 'sampling_caches': sampling_caches,
            # Named by the person, this time or before: nothing but another name changes it.
            **({'prepared_format_asked': True} if getattr(args, 'prepared_format', 'auto') not in (None, 'auto') or saved.get('prepared_format_asked') else {}),
            'prepared_format': prepared_format, 'model_scale_granularity': cache_format.get('scale_granularity'),
            'model_source': 'prepared' if prepared else 'existing' if reuse_cache else 'source',
            'model_source_reason': ('Pinned slim model, matching the existing GPU precision policy' if prepared else
                                    'Reuse existing compatible cache' if reuse_cache else
                                    'Original model explicitly selected' if model_source == 'source' or getattr(args, 'rebuild_cache', False) else
                                    'No verified prebuilt artifact for this GPU scale format; preserve its original precision policy'),
            'verification': getattr(args, 'verify', 'auto'),
            'build': build,
            'kernel_install': 'Pinned Windows Triton / Sage2 wheels; actual kernels checked before readiness' if windows_target else 'Local Sage2 source build / ABI-keyed wheel cache',
            'git_install': ('Not needed: the model code is one checked package' if not needs_git(root, system) else
                            'Reuse detected Git' if snapshot.get('git') else
                            ('Install verified portable MinGit locally' if windows_target else
                             'Install verified portable Git from conda-forge locally') + (
                                ' (the detected Git is older than %d.%d)' % git_floor(system)
                                if snapshot.get('git_found') else '')),
            'wheel_cache': str(Path(getattr(args, 'wheel_cache', None) or saved.get('wheel_cache') or root / 'wheels').expanduser().resolve()),
            'rebuild_sage': getattr(args, 'rebuild_sage', False),
            'only': only if only_image or only_shared else 'all',
            'image_group': saved.get('image_group') if only_shared else image_group,      # the image model that is here stays in the record
            'model_download_bytes': (image_download if only_image else
                                     sum(r['bytes'] for r in files if r['file'] not in made_here) - present - (local_reuse or {}).get('reused_bytes', 0)),
            'package_download_bytes': package_download_bytes,
            **(dict(beside_files=[row['at'] for row in beside_files]) if beside_files else {}),
            **(dict(from_base=sorted(made_here)) if made_here else {}),
            'existing_model_bytes_size_matched': present, 'disks': disk_plan['disks'],
            'additional_environment_cache_safety_gib': extra,
            'preparation_ram_estimate_gib': ('Bounded hash/header verification; no transformer loaded or converted' if prepared else
                                           '4–8 GiB working set plus reclaimable source file cache; measured by setup'),
            'test_artifacts_estimate_gib': '5–8 GiB for the standard five-case suite; all outputs retained',
            'first_generation_note': 'Portable AdaLN tables follow model weights and the exact schedule, across GPUs and Torch/CUDA versions. New schedules or modulation-changing LoRAs require preparation. Existing environments stay on disk when switching.',
            'estimates_are_not_capacity_guarantees': True, 'errors': errors, 'warnings': warnings,
            'steps': ['Install isolated uv/Python and ' + ('one shared CUDA environment' if layout == 'unified' else 'two CUDA environments'),
                      'Clone the tested versions of VDN and patched Diffusers',
                      'Install verified Windows Triton / Sage2 wheels' if windows_target else 'Install a local CUDA compiler and build Sage2 for the detected GPU only',
                      'Download and verify the tested base, eight-step checkpoint and encoder weights',
                      'Prepare or verify the architecture-compatible FP8 cache',
                      'Execute small attention/linear kernel probes and save machine configuration'],
            'licenses': ['https://huggingface.co/OpenVDN/vdn-minimax-h3/blob/751739ee5b9e3ac802dca5d5111075fdaeb47885/LICENSE',
                         'https://huggingface.co/t8star/Vdn-Minimax-H3-Comfy',
                         'https://docs.nvidia.com/cuda/eula/index.html']}
    if only_image and image_group == 'image':
        # Nothing of MiniMax is downloaded: the consent lists the license of what is.
        from .component_licenses import QWEN_IMAGE_URL
        value['licenses'] = [QWEN_IMAGE_URL, value['licenses'][-1]]
    from .model_guidance import download_files
    value['download_files'] = download_files(model_entries)
    value['download_files_verified'] = all(status != 'found' for _, status in model_entries)
    if mac_target:
        from .macos_bootstrap import describe_plan
        describe_plan(value)
        if resources and 'preflight_memory' in resources:
            value['preflight_memory'] = resources['preflight_memory']
            value['memory_record'] = resources['memory_record']
    else:
        value['cuda_compatibility'] = compatibility
    value['replace_models_text'] = {language: model_repair.review_lines(value['replace_models'], zh=language == 'zh')
                                    for language in ('en', 'zh')}
    return value



def display(value, ui=None, *, verbose=False):
    ui = ui or TerminalUI('Setup')
    if verbose:
        return display_details(value, ui)
    h = value['inventory']['hardware']
    usable_ram = min(h['ram_total'], h.get('cgroup_ram_limit') or h['ram_total'])
    rows = ([('GPU', h['gpu_name'] + ' · MPS'),
             ('Unified memory', '%.1f GiB / %.1f GiB available' % (h['ram_total']/GiB, h['ram_available']/GiB))]
            if value.get('device_backend') == 'mps' else
            [('GPU', '%s · %.1f GiB / %.1f GiB free' % (h['gpu_name'], h['vram_total']/GiB, h['vram_free']/GiB)
              if h['vram_total'] else h['gpu_name']),
             ('RAM', '%.1f GiB / %.1f GiB available%s' % (usable_ram/GiB, min(usable_ram, h['ram_available'])/GiB,
                                                       ' · container limit' if usable_ram < h['ram_total'] else ''))])
    rows += [('Install in', value['root']),
            ('Environment', 'One shared Python environment · missing dependencies installed automatically'
             if value['environment_layout'] == 'unified' else 'Two separate Python environments · keeping your selected layout')]
    for key, default, label in (('model_dir', 'vdn', 'Model directory'), ('encoder_dir', 'encoder', 'Encoder directory')):
        if Path(value[key]) != Path(value['root']) / 'models' / default:
            rows.append((label, value[key]))
    rows.append(('Model download', '~%.1f GiB; Python / GPU packages are additional' % (value['model_download_bytes']/GiB)
                 if value['model_download_bytes'] else 'No new model files expected · verify existing files'))
    if value.get('package_download_bytes'):
        rows.append(('Package download', '~%.1f GiB to replace changed PyTorch files' % (value['package_download_bytes']/GiB)))
    from .model_repair import review_lines
    for line in review_lines(value.get('replace_models', [])):
        rows.extend((('Model repair', line['text']), ('Model repair path', line['path'])))
    if value.get('disk_mode') == 'extreme':
        rows.append(('Disk mode', 'Automatic space saver · sequential downloads · temporary package cache removed before models'))
    if value.get('local_models'):
        local = value['local_models']
        rows.append(('Reuse models', '%.1f GiB verified · %.1f GiB copied locally · source files kept' %
                     (local['reused_bytes']/GiB, local['copy_bytes']/GiB)))
    rows.append(('Download recovery', 'May restart incomplete files if resume fails; earlier data retained' if value.get('allow_model_restart')
                 else 'Retry the same source; preserve progress; pause if a restart would be required'))
    for disk in value['disks']:
        label = 'Peak disk space' if len(value['disks']) == 1 else 'Disk ' + disk['paths'][0]
        rows.append((label, '~%.1f GiB additional needed · %.1f GiB free' % (disk['needed_bytes']/GiB, disk['free_bytes']/GiB)))
    prepared = value.get('prepared_model')
    rows.append(('Storage', 'Download slim %s model · no local conversion' % prepared_precision(prepared) if prepared else
                 ('Reuse prepared %s cache' % ('ConvRot int8' if value.get('prepared_format') == 'int8_convrot' else 'FP8'))
                 if value['reuse_cache'] else 'Prepare compact FP8 model'))
    if prepared:
        rows.append(('Prepared model', prepared['repo'] + ' · ' + prepared['scale_granularity'] +
                     (' · private, authorized HF token required' if prepared.get('private') else '')))
    elif value.get('model_source') == 'source':
        rows.append(('Model source', value['model_source_reason']))
    rows.append(('Original weights', 'Not downloaded; fixed AdaLN tables included' if prepared else
                 'Remove verified conversion inputs downloaded/copied here; keep borrowed originals'
                 if value.get('storage', 'compact') == 'compact' else 'Keep original weights for future conversion'))
    setup_ram = 'Bounded model verification; no local conversion' if prepared else 'About 4–8 GiB for model preparation'
    if value.get('build'):
        setup_ram += ' · up to ~%.1f GiB for compilation' % (value['build']['estimated_peak_bytes']/GiB)
    rows.append(('Setup RAM', setup_ram))
    if value.get('model_transfer'):
        rows.append(('Model downloads', 'Native parallel · %.1f GiB process budget + disk cache managed separately' % (value['model_transfer']['ram_guard_bytes']/GiB)))
        if value.get('model_downloader') == 'xet':
            rows.append(('Download mode', 'Require HF Xet for large weights · stop on failure · curl partials retained separately'))
    limits = [value.get(key) for key in ('vram_gib', 'ram_gib')]
    rows.append(('Optimization', 'Automatic · reserves GPU and system memory' if all(v is None for v in limits)
                 else 'Capacity limits · GPU %s / RAM %s' % tuple('auto' if v is None else '%g GiB' % v for v in limits)))
    networking = value.get('network', {})
    route = ('Models via HF Xet only · package mirrors remain automatic' if value.get('model_downloader') == 'xet' and networking.get('mode') != 'official' else
             'Official sources only' if networking.get('mode') == 'official' else
             'VDN via ModelScope · retry alternatives' if network.ordered(networking, 'vdn-models')[0] == 'modelscope' else
             'Fastest available mirrors · retry alternatives')
    if prepared and prepared.get('private'):
        route = 'Prepared model via authenticated Hugging Face · other models use ranked sources'
    elif prepared and value.get('model_downloader') != 'xet' and networking.get('mode') != 'official':
        family = network.model_family(dict(repo=prepared['repo'], revision=prepared['revision']))
        source = network.ordered(networking, family)[0]
        label = {'modelscope': 'ModelScope', 'official': 'Hugging Face', 'hf-mirror': 'HF Mirror',
                 'user': 'your Hub endpoint'}.get(source, source)
        route = 'Public Edge via ' + label + ' · verified mirrors · resume retained files'
    rows.append(('Network', route
                 + (' · compare proxy / direct' if networking.get('proxy_configured') or networking.get('git_proxy_configured') else '')))
    ui.panel('FreeVideo / ' + h['system'] + ' setup', rows)
    ui.write('Space and memory are estimates. Setup checks your GPU before marking it ready.\n')
    ui.write('Model / toolkit licenses: Qwen-Image 2.1 (Qwen Research License), NVIDIA CUDA.\n'
             if value.get('only') == 'image' and value.get('image_group') == 'image' else
             'Model licenses: MiniMax H3, H3 text encoder.\n' if value.get('device_backend') == 'mps' else
             'Model / toolkit licenses: MiniMax H3, H3 text encoder, NVIDIA CUDA.\n')
    ui.write('Use --verbose for full details and license links, or enter d at confirmation.\n')
    for error in value['errors']:
        ui.write('BLOCKED: ' + str(error) + '\n')


def display_details(value, ui=None):
    ui = ui or TerminalUI('Setup')
    h = value['inventory']['hardware']
    rows = ([('GPU', h['gpu_name'] + ' · MPS'),
             ('Unified memory', '%.2f GiB total / %.2f GiB available' % (h['ram_total']/GiB, h['ram_available']/GiB))]
            if value.get('device_backend') == 'mps' else
            [('GPU', '%s · SM %s' % (h['gpu_name'], '.'.join(map(str, h['capability'])))),
             ('VRAM', '%.2f GiB total / %.2f GiB free' % (h['vram_total']/GiB, h['vram_free']/GiB) if h['vram_total']
              else 'not read; the installed engine measures it'),
             ('RAM', '%.2f GiB total / %.2f GiB available' % (h['ram_total']/GiB, h['ram_available']/GiB))])
    limits = [value.get(key) for key in ('vram_gib', 'ram_gib')]
    rows.append(('Resources', 'Automatic · current available VRAM/RAM' if all(v is None for v in limits)
                 else 'Capacity limits · VRAM %s / RAM %s' % tuple('auto' if v is None else '%g GiB' % v for v in limits)))
    resources = value.get('installation_resources') or value.get('policy_estimate')
    if resources:
        rows.append(('Installation RAM budget', '%.2f GiB · system growth reserve %.2f GiB' %
                     (resources['ram_budget_bytes']/GiB, resources['ram_system_reserve_bytes']/GiB)))
    rows.append(('Install root', value['root']))
    from .model_repair import review_lines
    for line in review_lines(value.get('replace_models', [])):
        rows.extend((('Model repair', line['text']), ('Model repair path', line['path'])))
    rows.append(('Environment', value['environment_layout'] + ' · text encoder exits before video models load'))
    rows.append(('Kernel installation', value.get('kernel_install', 'Local Sage2 build')))
    rows.append(('Git', value.get('git_install', 'Use detected Git')))
    networking = value.get('network', {})
    rows.append(('Connection', {'auto': 'Auto', 'proxy': 'Proxy only', 'direct': 'Direct only'}[
        networking.get('proxy_mode', 'auto')]))
    for name, entries in networking.get('sources', {}).items():
        selected = entries[0]
        detail = (' · %.2fs Git availability' % selected['seconds'] if name == 'git' else
                  ' · %.2f MiB/s sample' % (selected['bytes_per_second']/2**20) if selected.get('bytes_per_second')
                  else ' · connected') if selected.get('ok') else ' · unverified, downloads will retry alternatives'
        rows.append((name, selected['id'] + detail))
    for name, row in value['dependencies'].items():
        if not row['exists']:
            rows.append((name.capitalize(), 'Create isolated environment and install dependencies'))
        else:
            rows.append((name.capitalize(), 'Missing: %s · version mismatches: %s' %
                        (', '.join(row['missing']) or 'none', ', '.join(row['mismatched']) or 'none')))
    rows.append(('Model download', '%.2f GiB · existing files verified after confirmation' % (value['model_download_bytes']/GiB)))
    if value.get('package_download_bytes'):
        rows.append(('Package download', '%.2f GiB to replace changed PyTorch files' % (value['package_download_bytes']/GiB)))
    rows.append(('Storage', value.get('storage', 'compact') + ' · ' + value.get('storage_preparation', 'streamed FP8 preparation without a BF16 disk copy')))
    if value.get('prepared_model'):
        prepared = value['prepared_model']
        rows.append(('Prepared model', prepared['repo'] + '@' + prepared['revision'] + ' · ' + prepared['scale_granularity']))
        rows.append(('Access', 'Private repository; HF_TOKEN or hf auth login with an authorized account' if prepared.get('private') else 'Public repository'))
    rows.append(('Source weights', value.get('storage_cleanup', 'Retain source weights')))
    if value['reuse_cache']:
        rows.append(('Prepared cache', 'Reuse FP8 · skip original BF16/LoRA downloads and scans'))
    rows.append(('Verification', value['verification'] + ' · auto reuses unchanged model receipts; full rereads tensors'))
    if value['build']:
        rows.append(('Sage2 build', 'Up to %d compiler jobs · ~%.1f GiB RAM estimate · reusable ABI/GPU wheel cache' %
                    (value['build']['jobs'], value['build']['estimated_peak_bytes']/GiB)))
    for disk in value['disks']:
        rows.append(('Disk', '~%.1f GiB additional / %.1f GiB free · %s' %
                    (disk['needed_bytes']/GiB, disk['free_bytes']/GiB, disk['paths'][0])))
    rows += [('Preparation RAM', value['preparation_ram_estimate_gib']), ('Test outputs', value['test_artifacts_estimate_gib'])]
    rows.append(('First generation', value['first_generation_note']))
    ui.panel('FreeVideo / ' + h['system'] + ' setup plan', rows)
    print('Resource numbers are conservative estimates. The test suite measures actual usage.')
    for i, step in enumerate(value['steps'], 1):
        print('%d. %s' % (i, step))
    print('Licenses:\n' + '\n'.join(value['licenses']))
    for error in value['errors']:
        print('BLOCKED: ' + error)


def confirmed(args, value, ask=input, ui=None):
    reviewed_path = getattr(args, 'approved_plan', None)
    if reviewed_path:
        if not args.yes or not args.accept_model_license:
            raise ValueError('--approved-plan requires explicit plan/license acceptance.')
        reviewed = json.loads(Path(reviewed_path).read_text(encoding='utf-8'))
        from . import model_repair
        model_repair.reuse_names(value.get('replace_models', []), reviewed.get('replace_models', []))
        value['replace_models_text'] = {language: model_repair.review_lines(value.get('replace_models', []), zh=language == 'zh')
                                        for language in ('en', 'zh')}
        keys = ('root', 'engine_version', 'environment_layout', 'model_dir', 'encoder_dir', 'vram_gib', 'ram_gib', 'reuse_cache', 'storage', 'storage_cleanup', 'model_downloader', 'prepared_model', 'prepared_format', 'model_source', 'disk_mode', 'sampling_caches')
        changed = any(reviewed.get(key) != value.get(key) for key in keys)
        changed |= reviewed.get('replace_models', []) != value.get('replace_models', [])
        changed |= reviewed.get('device_backend') != value.get('device_backend')
        if value.get('device_backend') == 'mps':
            changed |= reviewed.get('inventory', {}).get('selected_device') != value['inventory']['selected_device']
        else:
            changed |= reviewed.get('inventory', {}).get('selected_gpu', {}).get('uuid') != value['inventory']['selected_gpu']['uuid']
        changed |= value['model_download_bytes'] > reviewed.get('model_download_bytes', -1)
        changed |= (value.get('package_download_bytes') or 0) > (reviewed.get('package_download_bytes') or 0)
        changed |= bool(reviewed.get('allow_model_restart')) != bool(value.get('allow_model_restart'))
        for key in ('root', 'roots', 'copy_mode'):
            changed |= (reviewed.get('local_models') or {}).get(key) != (value.get('local_models') or {}).get(key)
        # Less to copy, as less to download: what an earlier step of the same plan brought in.
        changed |= ((value.get('local_models') or {}).get('copy_bytes') or 0) > ((reviewed.get('local_models') or {}).get('copy_bytes') or 0)
        changed |= sum(disk['needed_bytes'] for disk in value['disks']) > sum(disk['needed_bytes'] for disk in reviewed.get('disks', []))
        if changed or reviewed.get('errors'):
            raise ValueError('The installation plan changed. Detect configuration again and review the new plan before installing.')
    if args.yes:
        if not args.accept_model_license:
            raise ValueError('Unattended installation requires --yes --accept-model-license.')
        return True
    if not sys.stdin.isatty():
        raise ValueError('No interactive input. Review --plan, then use --yes --accept-model-license.')
    while True:
        try:
            reply = ask('Install and accept the model/toolkit licenses? [Y/n/d] (Enter = yes, d = details): ').strip().lower()
        except EOFError:
            return False
        if reply in ('', 'y', 'yes'):
            return True
        if reply in ('n', 'no'):
            return False
        if reply in ('d', 'details'):
            display(value, ui, verbose=True)
        else:
            print('Press Enter to install, n to cancel, or d to review details.')


def download(url, path, sha, progress=None, *, networking=None, env=None):
    networking = networking or {}
    family = 'github' if url.startswith(network.SOURCES['github']['official'] + '/') else 'cuda'
    return network.download(network.urls(networking, family, url, env), path, sha, progress, network=networking, env=env, category=family,
                            replace_wrong=True)


def unpack(archive, destination):
    from .long_paths import io_path
    destination.mkdir(parents=True, exist_ok=True)
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as zipped:
            for member in zipped.infolist():
                name = member.filename.replace('\\', '/')
                path = (destination / name).resolve()
                if (not path.is_relative_to(destination.resolve()) or ':' in name or
                        (member.external_attr >> 16) & 0o170000 == 0o120000):
                    raise ValueError('Unsafe ZIP member: ' + member.filename)
            zipped.extractall(io_path(destination))
        return
    with tarfile.open(archive) as tar:
        # Python 3.9-compatible containment checks, including link targets.
        for member in tar.getmembers():
            path = (destination / member.name).resolve()
            if not path.is_relative_to(destination.resolve()) or member.isdev() or member.isfifo():
                raise ValueError('Unsafe archive member: ' + member.name)
            if member.issym() or member.islnk():
                target = (path.parent if member.issym() else destination) / member.linkname
                if not target.resolve().is_relative_to(destination.resolve()):
                    raise ValueError('Unsafe archive link: ' + member.name)
        tar.extractall(io_path(destination))


def prepare_uv(system, root, uv_spec, networking, env, fetch):
    """Put the pinned uv under root/tools and return its path: from a verified local copy when one exists, else downloaded.

    The installer and the launcher's source update share it, so a missing uv is restored the same way in both.
    """
    root = Path(root)
    if system == 'Windows':
        from .uv_bootstrap import prepare_windows
        return prepare_windows(root, uv_spec, networking, env, fetch)
    if system == 'Darwin':
        from . import macos_bootstrap
        return macos_bootstrap.prepare_uv(root, networking, env, fetch)
    archive = root / 'downloads' / 'uv.tar.gz'
    from .system import bootstrap_root
    previous = bootstrap_root(root) / ('uv-' + uv_spec['version'] + '.tar.gz')
    if not archive.exists() and previous.is_file() and digest(previous) == uv_spec['sha256']:
        archive.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(previous, archive)
        except OSError:
            shutil.copyfile(previous, archive)
    from . import uv_bootstrap
    if archive.is_file() and digest(archive) == uv_spec['sha256']:
        family = 'github'  # a verified archive is used as it is, without the network
    else:
        wheel = uv_bootstrap.linux_wheel(uv_spec)
        package = root / 'downloads' / wheel['filename']
        if uv_bootstrap.verified(package, wheel['sha256'], wheel['bytes']):
            family = 'pypi'
        else:
            # GitHub's release archive first, as always; the same uv from the PyPI wheel and its mirrors when it cannot
            # be had.
            attempts = [(dict(sha256=uv_spec['sha256']), archive, network.urls(networking, 'github', uv_spec['url'], env),
                         'github'),
                        (wheel, package, uv_bootstrap.wheel_sources(wheel, networking, env), 'pypi')]
            family = attempts[uv_bootstrap.download_rounds(attempts, networking, fetch, wheel['filename'])][3]
    if family == 'github':
        unpack_folder(archive, root / 'tools', uv_folder())
    else:
        replace_folder(root / 'tools', uv_folder(), lambda folder: uv_bootstrap.unpack_wheel(package, folder, wheel))
    return root / 'tools' / uv_folder() / 'uv'


def unpack_folder(archive, destination, name):
    """Unpack the archive's top-level folder `name` to destination/name, replacing what is there.

    A repair can find destination/name, or a file in it, replaced by a link to
    elsewhere. Checked in place, the archive's members would resolve through
    that link and be refused, and extracting would write through it. Unpack into
    a new folder instead, then replace only the link or folder at destination/name,
    never what a link points to.
    """
    def fill(folder):
        unpack(archive, folder.parent)
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError('Archive has no folder ' + name)
    replace_folder(destination, name, fill)


def replace_folder(destination, name, fill):
    """Make destination/name anew: fill(folder) writes it in a staging folder, which then replaces only the link or
    folder at destination/name (unpack_folder, and the uv taken from its PyPI wheel)."""
    destination.mkdir(parents=True, exist_ok=True)
    # Not tempfile.mkdtemp: since Python 3.12.4 its folder admits only its owner on Windows, and the folder
    # renamed out of it would keep that, refused to FreeVideo run by another account or without administrator rights.
    staging = destination / ('.unpack-' + uuid.uuid4().hex[:12])
    staging.mkdir()
    present = lambda path: path.is_symlink() or path.exists()
    keep = False
    try:
        unpacked = staging / name
        fill(unpacked)
        target, previous = destination / name, staging / (name + '.previous')
        try:
            # Renaming a link moves the link itself, never what it points to.
            if present(target):
                os.replace(target, previous)
            os.replace(unpacked, target)
        except BaseException:
            # A failed or interrupted repair puts the previous uv back.
            if present(previous) and not present(target):
                try:
                    os.replace(previous, target)
                except OSError:
                    keep = True  # Rather leave it in the staging folder than delete it.
            raise
    finally:
        if not keep:
            shutil.rmtree(staging, ignore_errors=True)


def setup_task(label):
    """Describe the work independently of internal command IDs and log paths."""
    routes = {'official': 'official source', 'nju': 'Nanjing University mirror', 'sjtu': 'SJTU mirror', 'aliyun': 'Aliyun mirror',
              'tuna': 'Tsinghua mirror',
              'npmmirror': 'npm mirror', 'user-python': 'your Python mirror', 'user': 'your configured source'}
    # Python route retries append the route after the source.
    label = re.sub(r'-(?:direct|proxy)$', '', label)
    source = next((name for name in routes if label.endswith('-' + name)), None)
    key = label[:-(len(source) + 1)] if source else label
    for prefix in ('unified-', 'engine-', 'encoder-'):
        if key.startswith(prefix):
            key = key[len(prefix):]
            break
    tasks = {
        'release-package-cache': ('Release installation cache', 'Installed components and models are kept'),
        'python': ('Install Python', 'Download and prepare the private Python runtime'),
        'python-bootstrap-reuse': ('Use existing Python', 'Check the Python already prepared by the launcher'),
        'venv': ('Create Python environment', 'Prepare an isolated environment for FreeVideo'),
        'torch': ('Install PyTorch + CUDA', 'Download and install the GPU runtime packages'),
        'packages': ('Install engine dependencies', 'Download and install video and text encoding libraries'),
        'engine': ('Install encoder support', 'Connect the encoder to FreeVideo'),
        'vdn': ('Install model support', 'Install the verified model code'),
        'vdn-source': ('Download model code', 'Prepare model source files while runtime packages download'),
        'library-check': ('Check text encoder', 'Verify that the text encoding library loads'),
        'models': ('Download model weights', 'Download and verify the video model and text encoder'),
        'prepare': ('Optimize model storage', 'Prepare the model weights for your GPU'),
        'kernels': ('Test GPU acceleration', 'Run small checks on your GPU'),
        'storage': ('Finish model storage', 'Verify prepared weights and apply your storage choice'),
        'dependency-check': ('Check installed packages', 'Verify dependency compatibility'),
        'freeze': ('Save installed versions', 'Record versions for future diagnostics'),
        'sage2-toolchain-check': ('Check build tools', 'Verify the compiler before building GPU acceleration'),
        'sage2-build': ('Build SageAttention 2', 'Compile acceleration for your GPU · the first build takes longer'),
        'sage2-wheel-install': ('Install SageAttention 2', 'Install the prepared GPU acceleration package'),
        'sage2-windows-wheel-install': ('Install SageAttention 2', 'Install the verified Windows acceleration package'),
        'windows-runtime-check': ('Check GPU runtime', 'Verify CUDA and the Windows runtime libraries'),
        'portable-git': ('Prepare Git', 'Install the verified Git packages'),
        'portable-git-check': ('Prepare Git', 'Check the installed Git'),
        'portable-gcc': ('Prepare compiler', 'Install the verified compiler packages'),
        'portable-gcc-check': ('Prepare compiler', 'Check the installed compiler'),
    }
    title, detail = tasks.get(key, ('Prepare dependencies', 'Prepare verified source files'))
    for prefix, name in (('h3-text-encoder-', 'text encoder'), ('SageAttention-', 'SageAttention 2')):
        if key.startswith(prefix):
            title = 'Download ' + name if '-fetch' in key else 'Prepare ' + name
            detail = 'Download verified source code' if '-fetch' in key else 'Prepare source files for installation'
    if source:
        detail += ' · ' + routes[source]
    return title, detail


def reusable_kernel_receipt(path, hardware_data):
    """Return a matching successful GPU probe receipt, or ``None``.

    The receipt is deliberately tied to the same identity used by runtime
    backend selection.  A changed driver, Torch/CUDA build, installed backend,
    or engine source invalidates it and forces a fresh isolated probe.
    """
    from .hardware import Hardware, installed_backends
    from .kernel_capabilities import identity, readiness, undecided
    try:
        receipt = json.loads(Path(path).read_text(encoding='utf-8'))
        expected = identity(Hardware.from_dict(hardware_data))
        probes = receipt.get('kernel_probes')
        if (receipt.get('identity') != expected
                or sorted(receipt.get('installed_attention_packages', ())) != sorted(installed_backends())
                or not isinstance(probes, list) or not readiness(probes).get('ready')
                or any(undecided(row) for row in probes)):   # a repair checks once more
            return None
        return receipt
    except (OSError, ValueError, KeyError, TypeError, ImportError):
        return None


def installed_beside(root):
    """The models installed beside this installation's own (beside_install), as machine.json names them just now. Its folder may
    have been moved since, or be on a drive with another letter: what moved along is named where it is."""
    from .long_paths import io_path
    try:
        machine = json.loads(io_path(Path(root) / 'machine.json').read_text(encoding='utf-8'))
        models, was = machine.get('models'), machine.get('root')
    except (OSError, ValueError, AttributeError):
        return {}

    if not isinstance(models, dict) or not models:
        return {}
    return {'models': moved_with(root, models, was) if isinstance(was, str) and was and Path(was) != Path(root) else models}


def standing(machine):
    """What an installation runs from, by name, size and time: its environments' packages, the model code and the files its
    record names. None when some of it is not there, so it could not be opened. The record names the folders of the video model
    before there is one: whether they are there is only noted."""
    from .long_paths import io_path
    from .runtime_libraries import site_packages
    found = {}

    def note(path):
        info = io_path(path).stat()
        found[str(path)] = (info.st_size, info.st_mtime_ns)
    try:
        for python in sorted({str(machine[key]) for key in ('python', 'comfy_python') if machine.get(key)}):
            note(python)
            site = site_packages(Path(python).parent.parent)
            records = [entry for entry in io_path(site).iterdir() if entry.name.endswith(('.dist-info', '.pth'))]
            if not records:
                return None
            for entry in records:
                note(entry)
                if entry.name.endswith('.dist-info') and (entry / 'RECORD').is_file():
                    note(entry / 'RECORD')
        code = io_path(machine['vdn_root'])
        for path in code.rglob('*.py'):
            note(path)
        for key in ('source', 'vdn_root', 'model_paths', 'base', 'checkpoint', 'cache'):
            if machine.get(key):
                found[key] = io_path(machine[key]).exists()
                if not found[key] and key not in ('base', 'checkpoint'):
                    return None
    except (OSError, KeyError, TypeError, ValueError):
        return None
    return found or None


def whole(python):
    """Whether every file the packages of an environment list is there, in the size they list. An install that stopped while it
    took a package away leaves its list as it was. What cannot be read counts as not whole."""
    import csv
    from .long_paths import io_path
    from .runtime_libraries import site_packages
    environment = Path(python).parent.parent
    try:
        site = site_packages(environment)
        below, inside = (os.path.normpath(str(folder)) + os.sep for folder in (environment, site))
        for record in io_path(site).glob('*.dist-info/RECORD'):
            with open(record, encoding='utf-8', newline='') as stream:
                for row in csv.reader(stream):
                    path = os.path.normpath(os.path.join(str(site), row[0])) if row else ''
                    if len(row) < 3 or not row[2].isdigit() or not path.startswith(below):
                        continue        # a compiled file, or one the system keeps elsewhere
                    size = os.path.getsize(io_path(path))
                    if path.startswith(inside) and size != int(row[2]):     # a command's size depends on the folder's name
                        return False
        return True
    except (OSError, ValueError, TypeError, csv.Error):
        return False


class Installer:
    def __init__(self, value, ui=None):
        self.locks = ExitStack()
        self.uv_lock = threading.Lock()
        self.uv_failure = None
        try:
            self.initialize(value, ui)
        except BaseException:
            self.locks.close()
            raise

    def initialize(self, value, ui):
        self.plan = value
        self.resources = value.get('installation_resources') or value.get('policy_estimate') or {}
        self.root = Path(value['root'])
        self.layout = value.get('environment_layout', 'unified')
        self.system = value['inventory'].get('hardware', {}).get('system', platform.system())
        self.pythons = role_pythons(self.root, self.layout, self.system)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = self.locks.enter_context(runtime_lock(self.root / 'setup.lock', inherit=False, wait_seconds=3))
        from .uninstall_run import ask_first
        ask_first(self.root)
        if 'engine_before' in value and updated_meanwhile(self.root, value['engine_before']):
            raise BlockingIOError('Another window updated this installation to a newer engine')
        lock_path = os.environ.get('FREEVIDEO_LOCK_PATH', str(self.root / 'engine.lock'))
        self.runtime_fd = self.locks.enter_context(runtime_lock(lock_path, wait_seconds=3))
        self.run_dir = self.root / 'setup-runs' / (time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + str(os.getpid()))
        self.run_dir.mkdir(parents=True, exist_ok=False)
        save(self.run_dir / 'plan.json', value, durable=True)
        previous = self.root / 'machine.json'
        saved = {}
        if previous.is_file():
            shutil.copyfile(previous, self.run_dir / 'machine.before.json')
            saved = read_machine(self.root)
        self.saved = saved
        # What the installation runs from, before any step: a setup that fails without having changed it leaves it in use.
        self.standing_before = standing(saved) if saved.get('ready') is True else None
        # Changed PyTorch files (runtime_libraries) stop torch from importing,
        # so no GPU check can pass until the torch step below reinstalls them.
        self.damaged_before = []
        if self.system != 'Darwin' and self.pythons['engine'].is_file():
            from .runtime_libraries import damaged
            if ui is not None:
                prepare_step(ui, 'Checking the environment')
            self.damaged_before = damaged(self.pythons['engine'], progress=(
                lambda done, total: prepare_step(ui, 'Checking the environment', done, total)) if ui is not None else None)
        # Moving a working installation to int8 checks the int8 kernels first
        # (execute), so a GPU that fails them keeps its configuration as it was.
        # With changed or missing files that check cannot run; the one after installing still does.
        self.int8_check_first = (value.get('prepared_format') == 'int8_convrot' and saved.get('ready') is True
                                 and self.system != 'Darwin' and self.pythons['engine'].is_file()
                                 and not self.damaged_before
                                 # The environment's Python cannot start: the environment step repairs it first.
                                 and not (self.system == 'Windows' and environment_python_orphaned(self.pythons['engine']))
                                 and not self.missing_files(self.pythons['engine'], 'unified' if self.layout == 'unified' else 'engine'))
        if not self.int8_check_first:
            self.mark_unfinished()
        # The kernel checks of the installation are kept and decide every later video: they run without other programs'
        # compiler settings, like the videos themselves.
        from .triton_compat import without_foreign_settings
        given = dict(os.environ) if self.system == 'Darwin' else without_foreign_settings(dict(os.environ))
        self.env = dict(given, FREEVIDEO_HOME=str(self.root),
            FREEVIDEO_VDN_ROOT=str(model_code.folder(self.root)),
            FREEVIDEO_MODEL_ROOT=value['model_dir'],
            FREEVIDEO_COMFY_ROOT=str(self.root / 'vendor' / 'h3-text-encoder'),
            FREEVIDEO_COMFY_PYTHON=str(self.pythons['encoder']),
            FREEVIDEO_LOCK_PATH=lock_path,
            PATH=str(self.pythons['engine'].parent) + os.pathsep + os.environ.get('PATH', ''),
            UV_CACHE_DIR=str(self.root / 'downloads' / 'uv-cache'),
            UV_PYTHON_INSTALL_DIR=str(self.root / 'python'), UV_LINK_MODE='hardlink',
            HF_HOME=str(self.root / 'downloads' / 'huggingface'), HF_HUB_DISABLE_TELEMETRY='1',
            HF_HUB_OFFLINE='0', TRANSFORMERS_OFFLINE='0',
            PIP_DISABLE_PIP_VERSION_CHECK='1',
            PYTHONUNBUFFERED='1', PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONPATH=str(SOURCE), OMP_NUM_THREADS='4', MKL_NUM_THREADS='4')
        self.env = self.device_environment(self.env)
        self.env[LOCK_ENV] = str(self.runtime_fd)
        self.env.update(FREEVIDEO_NETWORK_PLAN=str(self.run_dir / 'plan.json'),
                        FREEVIDEO_NETWORK_EVENTS=str(self.run_dir / 'network.jsonl'))
        self.env = network.proxy_environment(self.env)
        if value.get('disk_mode') == 'extreme':
            from .install_disk import environment
            self.env = environment(self.root, self.env)
        # A folder the system code page cannot spell cannot hold what compiles kernels:
        # every step runs from the short folder, and files and receipts keep the real one.
        from . import launch_view
        if launch_view.current(self.env) is None:
            self.env = launch_view.environment_view(self.env, launch_view.for_engine(self.root))
        self.network = dict(value.get('network', {}), events_path=str(self.run_dir / 'network.jsonl'), quiet=True)
        self.state = {'status': 'running', 'steps': [], 'plan': value}
        if value.get('preflight_memory'):
            self.state['preflight_memory'] = value['preflight_memory']
        if self.damaged_before:
            self.state['damaged_before'] = self.damaged_before
        self.state_lock = threading.Lock()
        self.cancel = threading.Event()
        self.memory_low = threading.Event()
        self.versions = bootstrap_versions(json.loads((PACKAGE / 'bootstrap_versions.json').read_text(encoding='utf-8')), self.system)
        self.spec = json.loads((PACKAGE / 'dependencies.json').read_text(encoding='utf-8'))
        self.ui = ui or TerminalUI('Setup', plain=True)
        self.monitor_stop = threading.Event()
        self.monitor_thread = None
        self.started = time.monotonic()

    def mark_unfinished(self):
        """Persist a confirmed choice for interrupted first installs and upgrades.

        The former complete configuration is retained in machine.before.json.
        """
        value, saved = self.plan, self.saved
        # A folder that was moved is known by the root on record: what stands beside the model is named anew before that goes.
        save(self.root / 'machine.json', dict(saved, **installed_beside(self.root), root=str(self.root), ready=False, setup_run=str(self.run_dir),
            storage=value.get('storage', 'compact'),
            disk_mode=value.get('disk_mode', 'normal'),
            pending_environment_layout=self.layout, model_root=value['model_dir'],
            encoder_model_root=value.get('encoder_dir', saved.get('encoder_model_root')),
            wheel_cache=value.get('wheel_cache', saved.get('wheel_cache')),
            vram_gib=value.get('vram_gib', saved.get('vram_gib')),
            ram_gib=value.get('ram_gib', saved.get('ram_gib'))), durable=True)
        kept_records.mend(self.root)

    def keep_former(self):
        """After a failure: an installation that worked and was not changed by the steps before it opens again as it did.
        True when it does."""
        try:
            if self.standing_before is None or standing(self.saved) != self.standing_before:
                return False
            if not all(whole(python) for python in {str(self.saved[key]) for key in ('python', 'comfy_python') if self.saved.get(key)}):
                return False
            save(self.root / 'machine.json', self.saved, durable=True)
            kept_records.mend(self.root)
            return True
        except Exception as error:  # noqa: BLE001 - the failure itself is what the person is told
            self.state['former_not_kept'] = '%s: %s' % (type(error).__name__, error)
            return False

    def device_environment(self, env):
        from .triton_compat import environment
        return environment(self.root, dict(env,
            CUDA_VISIBLE_DEVICES=self.plan['inventory']['selected_gpu']['uuid'],
            CUDA_DEVICE_ORDER='PCI_BUS_ID',
            TRITON_CACHE_DIR=str(self.root / 'kernel-cache' / 'triton'),
            CUDA_CACHE_PATH=str(self.root / 'kernel-cache' / 'cuda'),
            TORCHINDUCTOR_CACHE_DIR=str(self.root / 'kernel-cache' / 'inductor')))

    def start_monitor(self):
        from .ram import ProcessMemory
        memory = ProcessMemory()
        def sample():
            unreadable = failures = recoveries = 0
            low, told = deque(maxlen=SETUP_LOW_MEMORY_WINDOW), False
            try:
                with (self.run_dir / 'ram.jsonl').open('w', buffering=1, encoding='utf-8') as stream:
                    while not self.monitor_stop.is_set():
                        if self.plan.get('disk_mode') == 'extreme':
                            from .install_disk import check_floor
                            try:
                                check_floor([p for disk in self.plan['disks'] for p in disk['paths']])
                            except RuntimeError as error:
                                self.state['resource_guard'] = str(error)
                                self.cancel.set()
                                break
                        try:
                            row = memory.sample(os.getpid())
                        except OSError as error:
                            # The process snapshot itself can fail, too. Still
                            # obtain fresh system headroom without inventing process usage.
                            system = system_memory()
                            row = dict(guard_bytes=None,
                                system_available_bytes=system['available_bytes'],
                                system_physical_available_bytes=system['physical_available_bytes'],
                                system_commit_available_bytes=system['commit_available_bytes'],
                                memory_read_errors=[dict(error=str(error), winerror=getattr(error, 'winerror', None))])
                            if self.system == 'Linux':
                                from .hardware import cgroup_memory
                                group = cgroup_memory()
                                available = group['available_bytes']
                                reclaimable = group.get('reclaimable_available_bytes', available)
                                row.update(cgroup_memory=group,
                                    effective_available_bytes=min(system['available_bytes'],
                                        available) if available is not None else system['available_bytes'],
                                    inference_available_bytes=min(system['available_bytes'],
                                        reclaimable) if reclaimable is not None else system['available_bytes'])
                            elif self.system == 'Darwin':
                                row.update(effective_available_bytes=system['available_bytes'],
                                           system_total_bytes=system.get('total_bytes'),
                                           macos_memory=system)
                        used = memory_sample(row)
                        if used is None:
                            unreadable += 1
                            failures += 1
                            # Unreadable process usage does not prove exhaustion;
                            # retain the samples and keep checking the system floor.
                            denied = self.system == 'Windows' and _permission_limited_memory_sample(row)
                            degraded = denied or self.system != 'Windows' or unreadable >= 3
                            if degraded:
                                self.state['resource_warning'] = (
                                    'Some Windows child processes denied memory queries (WinError 5); '
                                    'continuing with the global RAM/commit floor.' if denied else
                                    'Process-tree memory is unavailable; continuing with the global RAM/commit floor.')
                                if self.state.get('monitor_status') != 'degraded':
                                    self.ui.write(self.state['resource_warning'] + '\n')
                            row = dict(row, monitor_status='degraded' if degraded else 'retrying',
                                       consecutive_unreadable=unreadable)
                        else:
                            if unreadable:
                                recoveries += 1
                            row = dict(row, monitor_status='recovered' if unreadable else 'complete',
                                       consecutive_unreadable=0)
                            unreadable = 0
                        self.state['monitor_status'] = row['monitor_status']
                        pressure = setup_memory_pressure(row, self.resources['ram_budget_bytes'], self.system)
                        self.state.setdefault('memory_at_start_bytes', pressure['available_bytes'])
                        row['installation_guard'] = pressure
                        stream.write(json.dumps(dict(row, elapsed_seconds=time.monotonic()-self.started, epoch_seconds=time.time())) + '\n')
                        available = pressure['available_bytes']
                        self.ui.resource = setup_memory_status(row, self.ui.verbose, system=self.system)
                        # Windows helpers can exit/change while their tree is
                        # sampled. Allow two resamples, while checking the live
                        # exhaustion floor on every attempt. The larger planning
                        # reserve is not a reason to kill a bounded download.
                        first = not any(low)
                        low.append(bool(pressure['reasons']))
                        if pressure['reasons'] and setup_memory_waits(pressure) and sum(low) < SETUP_LOW_MEMORY_SAMPLES:
                            if not self.memory_low.is_set():
                                self.memory_low.set()
                                self.memory_notice(True)
                            if first:       # memory that comes and goes is told once
                                told = True
                                self.ui.write('Free memory is low. Setup is waiting for memory to become available.\n')
                        elif pressure['reasons']:
                            self.state['installation_guard'] = pressure
                            self.state['resource_guard'] = setup_memory_failure(pressure)
                            if pressure.get('preflight_memory'):
                                self.state['preflight_memory'] = pressure['preflight_memory']
                            self.cancel.set()
                            break
                        elif self.memory_low.is_set():
                            self.memory_low.clear()
                            self.memory_notice(False)
                            if told:
                                told = False
                                self.ui.write('Memory is available again. Setup continues.\n')
                        if available < pressure['planning_reserve_bytes']:
                            self.state['memory_headroom_warning'] = pressure
                        self.monitor_stop.wait(1)
            except BaseException as error:
                self.state['resource_guard'] = 'Installation RAM monitoring failed: ' + repr(error)
                self.cancel.set()
            finally:
                if self.memory_low.is_set():
                    self.memory_low.clear()   # a step waiting for memory goes on, or finds setup cancelled
                    self.memory_notice(False)
                self.state['memory'] = memory.result()
                self.state['memory'].update(monitor_unreadable_samples=failures,
                    monitor_recoveries=recoveries, monitor_consecutive_unreadable=unreadable)
                if failures:
                    self.state['memory']['process_tree_guard_complete'] = False
        self.monitor_thread = threading.Thread(target=sample, name='setup-memory', daemon=True)
        self.monitor_thread.start()

    def say_set_aside(self, folder, row):
        """Name in the setup log a file that was in the download folder already and is not the expected one."""
        if row.get('reason') != 'set-aside':
            return False
        self.ui.write('%s is not the expected file. It is kept as %s, and FreeVideo downloads the right one.\n' %
                      (Path(folder) / row['file'], row['copy']))
        return True

    def fetch(self, url, path, sha, *, size=None, candidates=None, category=None,
              low_speed_limit=1024, max_seconds=None, cycles=2, patient=False, skip_unresolved=False):
        key = 'download-' + path.name
        title = ('Prepare download tools' if path.name.startswith('uv') else
                 'Download GPU acceleration' if path.suffix == '.whl' else
                 'Prepare Git' if 'git' in path.name.lower() else 'Download CUDA build tools')
        self.ui.begin(key, title, detail=path.name if self.ui.verbose or candidates is not None else 'Download and verify required files')
        transfer = {}
        def source_detail():
            names = {'pypi': {'official': 'PyPI', 'tuna': 'Tsinghua mirror'},
                     'github': {'official': 'GitHub', 'gh-proxy': 'GitHub mirror', 'ghproxy': 'GitHub mirror', 'npmmirror': 'npm mirror',
                                'modelscope': 'ModelScope'}}
            source = names.get(category, {}).get(transfer.get('source'), transfer.get('source', ''))
            return ' · Source: ' + source if source else ''
        def progress(done, total, speed):
            if self.cancel.is_set():
                raise RuntimeError('Installation cancelled; partial download retained.')
            rate_text = ('%.1f KiB/s' % (speed/1024) if speed < 2**20 else '%.1f MiB/s' % (speed/2**20))
            self.ui.update(key, done=done, total=total, rate=speed, unit='bytes', scope=path.name,
                activity='download', name=path.name,
                detail=(path.name + ' · ' if candidates is not None else '') +
                    ('%.1f MiB / %.1f MiB' % (done/2**20, total/2**20) if total else '%.1f MiB downloaded' % (done/2**20)) +
                    ' · ' + rate_text + source_detail())
        try:
            def feedback(row):
                if self.say_set_aside(path.parent, row):
                    return
                transfer.update(row)
                self.ui.update(key, activity='resume' if row['action'] in ('retry', 'route-retry') else '', name=path.name,
                               detail=path.name + source_detail() + ' · ' + row['action'] +
                               (' · ' + row['reason'] if row.get('reason') else ''))
            networking = dict(self.network, event_callback=feedback)
            if candidates is None:
                download(url, path, sha, progress, networking=networking, env=self.env)
            else:
                network.download(candidates, path, sha, progress, network=networking, env=self.env,
                                 size=size, category=category or 'download',
                                 low_speed_limit=low_speed_limit, max_seconds=max_seconds, cycles=cycles,
                                 patient=patient, skip_unresolved=skip_unresolved, replace_wrong=True)
        except BaseException:
            self.ui.end(key, success=False)
            raise
        self.ui.end(key, detail='Verified and ready')

    def ensure_uv(self):
        """Fetch uv again when security software or a cleaner removed it after it was prepared."""
        uv = Path(self.env['FREEVIDEO_UV'])
        def usable():
            try:
                return uv.is_file() and uv.stat().st_size > 0
            except OSError:
                return False
        if usable():
            return uv
        with self.uv_lock:
            # One attempt per installation: concurrent steps and later commands report the same failure.
            if self.uv_failure:
                raise RuntimeError(self.uv_failure)
            if not usable():
                self.ui.event('setup_cache', key='uv', detail='Downloading the uv tool again; it was missing')
                try:
                    self.env['FREEVIDEO_UV'] = str(self.prepare_tools())
                except BaseException:
                    self.uv_failure = 'The uv tool is missing at %s and could not be restored.' % uv
                    raise
                if not usable():
                    self.uv_failure = 'The uv tool is missing at %s and could not be restored.' % uv
                    raise RuntimeError(self.uv_failure)
        return uv

    def command(self, label, args, env=None, cwd=None):
        from .ram import ProcessMemory
        from .package_progress import PackageOutput
        memory_low = getattr(self, 'memory_low', None)   # the offline importer has no memory monitor
        while memory_low is not None and memory_low.is_set() and not self.cancel.wait(.5):
            pass
        if self.cancel.is_set():
            raise RuntimeError(self.state.get('resource_guard', 'Installation cancelled.'))
        from .triton_compat import temporary_environment
        env = temporary_environment(self.root, env or self.env)
        env = dict(env, FREEVIDEO_INSTALL_PROGRESS='1')
        env = with_private_compiler(self.root, env)
        named = [str(item) for item in args]        # with whole paths, for what an error says
        args, cwd = uv_file_arguments(args, cwd)
        if args and str(args[0]) == self.env.get('FREEVIDEO_UV'):
            self.ensure_uv()
        env = uv_build_environment(args, self.root, env)
        with self.state_lock:
            index = len(self.state['steps'])
            log = self.run_dir / ('%02d-%s.log' % (index, label))
            row = {'label': label, 'command': args, 'log': str(log), 'status': 'running'}
            if args != named:
                row['folder'] = str(cwd)        # what the relative names in the command start from
            self.state['steps'].append(row)
            save(self.run_dir / 'status.json', self.state)
        key = str(index) + '-' + label
        title, detail = setup_task(label)
        if label == 'models' and self.plan.get('local_models'):
            title, detail = 'Reuse models / download missing files', 'Uses models already on this computer; original files stay in place'
        self.ui.begin(key, title, detail=str(log) if self.ui.verbose else detail)
        initial = ('Python downloading' if title == 'Install Python' else
                   'Environment creating' if title == 'Create Python environment' else '')
        if initial:
            self.ui.update(key, activity='note', name=initial, detail=initial)
        progress = LogProgress(log)
        parallel_tasks = set()
        models_step = label == 'models'
        build_step = label == 'sage2-build'
        def update_progress(*, final=False):
            self.ui.update(key, **progress.read(final=final))
            if progress.model_groups is not None:
                self.ui.event('models', groups=progress.model_groups, source=progress.download_source)
                if models_step and getattr(self, 'model_bytes_callback', None):
                    self.model_bytes_callback(progress.model_groups)
                progress.model_groups = None
            fraction = progress.compile_fraction()
            if build_step and fraction is not None and getattr(self, 'build_callback', None):
                self.build_callback(min(fraction, .95))
            for name, details in progress.take_tasks().items():
                subkey = key + '-' + name
                label, state = details.pop('label'), details.pop('state')
                if subkey not in parallel_tasks:
                    self.ui.begin(subkey, label)
                    parallel_tasks.add(subkey)
                self.ui.update(subkey, **details)
                if state != 'running':
                    self.ui.end(subkey, success=state == 'complete', detail=details['detail'])
        tick = time.monotonic()
        memory = ProcessMemory()
        child = None
        try:
            with log.open('w', encoding='utf-8') as stream:
                with PackageOutput(row['command'], stream, env or self.env) as output:
                    child = processes.popen(row['command'], env=output.env, cwd=cwd, stdout=output.stdout, stderr=subprocess.STDOUT,
                                             start_new_session=True, supervise=True,
                                             pass_fds=() if self.runtime_fd is None else (self.runtime_fd,))
                    output.spawned()
                    try:
                        while child.poll() is None:
                            if output.error is not None:
                                raise RuntimeError('Could not retain package installation output') from output.error
                            if self.cancel.is_set():
                                raise RuntimeError('Another parallel installation step failed; cancelling this step.')
                            memory.sample(child.pid)
                            try:
                                child.wait(timeout=.5)
                            except subprocess.TimeoutExpired:
                                pass
                            update_progress()
                    except BaseException:
                        if child.poll() is None:
                            processes.stop(child)
                        raise
        except BaseException as error:
            row['error'] = repr(error)
            if child is not None and child.poll() is None:
                processes.stop(child)
            # A step stopped from outside leaves nothing else in its log to explain why.
            try:
                with log.open('a', encoding='utf-8') as stream:
                    stream.write('\nStopped: %s\n' % error)
            except OSError:
                pass
            raise
        finally:
            update_progress(final=True)
            success = child is not None and child.poll() == 0 and 'error' not in row
            for subkey in parallel_tasks:
                if self.ui.tasks[subkey]['state'] == 'running':
                    self.ui.end(subkey, success=success, detail='Ready' if success else 'Stopped; files retained')
            try:
                with self.state_lock:
                    row.update(seconds=time.monotonic()-tick, returncode=child.poll() if child else None, memory=memory.result(),
                               status='complete' if success else 'failed')
                    save(self.run_dir / 'status.json', self.state)
            finally:
                self.ui.end(key, success=success, detail=(getattr(progress, 'last_notice', None) or 'Log: ' + str(log))
                            if self.ui.verbose or not success else 'Ready')
        if child.returncode:
            from .failure_details import setup_command_failure, environment_python_removed
            report = args[args.index('--out') + 1] if '--out' in args[:-1] else None
            raise RuntimeError(environment_python_removed(named, getattr(self, 'pythons', {}).values())
                               + setup_command_failure(label, log, child.returncode, report=report))
        return log

    def component_tasks(self, uv):
        """Dependencies, not serial UI stages, determine when work can start."""
        tasks = {}
        def task(name, run, after=(), writes=()):
            tasks[name] = dict(run=run, after=tuple(after), writes=tuple(writes))
        task('python', lambda: self.python_install(uv))
        task('git', self.install_git if self.needs_git() else lambda: None)
        # This entry imports only stdlib engine code from the bootstrap Python.
        # It can fetch the exact source trees while large Torch wheels download.
        task('vdn-source', lambda: self.command('vdn-source', [sys.executable, '-c',
            INSTALLED_ONLY + 'from freevideo_engine.install import install; install()']), after=('git',))
        pythons = {}
        for name in environment_names(self.layout):
            spec = environment_spec(name, self.system)
            venv = self.root / 'envs' / name
            python = venv_python(venv, self.system)
            pythons[name] = python
            writer = ('environment:' + name,)
            def environment(folder=venv, executable=python, label=name):
                orphaned = (self.system == 'Windows' and executable.exists()
                            and environment_python_orphaned(executable))
                # On Windows on Arm an environment made with an x64 Python is made again natively.
                foreign = (windows_arm64(self.system) and executable.exists()
                           and not environment_native_arm64(folder, self.versions['python']))
                orphaned = orphaned or foreign
                keeps = orphaned and not foreign and only_interpreter_lost(folder, executable, self.versions['python'])
                if executable.exists() and environment_seeded(folder) and not orphaned:
                    return None
                from .environment_aside import not_cleared, set_aside
                from .failure_details import ENVIRONMENT_HELD, environment_python_removed, file_in_use
                from .file_holders import held_by
                from .long_paths import plain
                waits, attempt, moved, emptied = [*ENVIRONMENT_VENV_WAITS, None], 0, 0, False
                while True:
                    command = [uv, 'venv', '--seed', '--python', self.python_request()]
                    # The Python file came back (restored from quarantine) without
                    # the seed packages: keep it and add them. Without the file, the
                    # folder is a leftover that uv replaces.
                    # The file is there but the interpreter behind it is gone: the folder is a leftover too.
                    # After a failed attempt the file may be a half-written copy: the folder is a leftover as well.
                    # An empty folder that could not go itself is filled as it is.
                    # So is one that was only moved with its interpreter, once: if that fails it is made anew.
                    if emptied or executable.exists() and (not orphaned or keeps) and not attempt:
                        command.append('--allow-existing')
                    elif folder.exists():
                        command.append('--clear')
                    try:
                        if foreign:
                            from .windows_arm64 import first_install_notice
                            with self.download_notice('download-patient-native') as notice:
                                notice(first_install_notice())
                                return self.packages(label + '-venv', [*command, folder], wait_busy=False)
                        return self.packages(label + '-venv', [*command, folder], wait_busy=False)
                    except RuntimeError as error:
                        if keeps and not attempt and not self.cancel.is_set():
                            attempt = 1
                            continue
                        # Another program (usually security software scanning the
                        # Python file just unpacked) held it open while uv copied it.
                        busy = file_in_use(error) and not self.cancel.is_set()
                        attempt, emptied, stays = attempt + 1, False, None
                        if self.system == 'Windows' and '--clear' in command and not self.cancel.is_set() and not_cleared(error):
                            # The folder was given up already and a program in it still runs: what is there is moved out of the
                            # way instead. One that was to be kept (--allow-existing) is left as it is.
                            try:
                                set_aside(folder)
                                emptied = folder.exists()
                            except OSError as denied:
                                busy, stays = True, denied
                            else:
                                if moved < ENVIRONMENT_MOVES:
                                    moved += 1
                                    self.ui.write('The earlier environment could not be deleted; it was moved out of the way.\n')
                                    continue
                        held = '' if not busy else held_by([plain(stays.filename)]) if stays else self.python_holders(executable)
                        # Refused, and nobody has it open: a scanner may still look at it, else waiting changes nothing.
                        refused = stays is not None and not held and getattr(stays, 'winerror', None) != 32
                        wait = waits.pop(0) if busy and not (refused and len(waits) <= len(ENVIRONMENT_VENV_WAITS) - 1) else None
                        if wait is not None:
                            self.ui.write(('Windows did not let setup replace a file of the earlier environment; trying again in %d s.\n'
                                           if refused else 'A file is in use by another program; trying again in %d s.\n') % wait)
                            if held:
                                self.ui.write(held + '\n')
                            if not self.cancel.wait(wait):
                                continue
                            raise
                        if held:
                            # Still held after every wait: the error names who holds it.
                            raise RuntimeError((ENVIRONMENT_HELD + '\n' if stays else '') + str(error) + '\n' + held) from error
                        if stays:
                            if getattr(stays, 'winerror', None) == 32:
                                raise RuntimeError(ENVIRONMENT_HELD + '\n' + str(error)) from error       # open, though not known by whom
                            raise       # nobody has it open: this account may not change it
                        # uv failed while the new interpreter was disappearing.
                        removed = '' if executable.exists() else environment_python_removed([executable], [executable])
                        if not removed:
                            raise
                        raise RuntimeError(removed + str(error)) from error
            task(name + '-venv', environment, ('python',), writer)
            command = [uv, 'pip', 'install', '--python', python, *spec['torch'], '-c', constraints_file(name, self.system),
                       *prebuilt_wheels.ONLY_WHEELS]
            family = 'torch-' + spec['cuda'] + '-' + spec['torch'][0].split('==')[1]
            def torch_packages(label=name, argv=command, group=family, role=spec, executable=python):
                if self.system == 'Windows':
                    from .torch_download import install
                    def check():
                        if self.cancel.is_set():
                            raise RuntimeError('Installation cancelled; partial download retained.')
                        if self.plan.get('disk_mode') == 'extreme':
                            from .install_disk import check_floor
                            check_floor((self.root,))
                    if install(uv, executable, role['torch'], role['cuda'], root=self.root,
                               networking=self.network, env=self.env, ui=self.ui,
                               run=lambda args, env: self.command(label + '-torch', args, env=env),
                               constraints=['-c', constraints_file(label, self.system)], check=check,
                               reinstall=self.missing_files(executable, label, gpu=True, wheels=role)):
                        return
                from .runtime_libraries import damaged, reinstall_arguments
                if self.system == 'Linux' and self.layout == 'unified':
                    self.large_packages(uv, executable, label, group)
                fresh = sorted(set(self.check_runtime_libraries(executable, label)) | set(self.missing_files(executable, label, gpu=True)))
                result = self.packages(label + '-torch', [*argv[:5], *reinstall_arguments(fresh), *argv[5:]], group)
                # Files linked from a changed uv cache arrive with a new environment.
                if not fresh:
                    changed = self.check_runtime_libraries(executable, label)
                    if changed:
                        result = self.packages(label + '-torch', [*argv[:5], *reinstall_arguments(changed), *argv[5:]], group)
                return result
            task(name + '-torch', torch_packages,
                 (name + '-venv',), writer)
        name = 'unified' if self.layout == 'unified' else 'engine'
        python, encoder_python = self.pythons['engine'], self.pythons['encoder']
        command = [uv, 'pip', 'install', '--python', python, '-e', str(SOURCE) + '[runtime]',
                   '-c', constraints_file(name, self.system), 'pip', 'ninja', 'packaging', 'wheel', 'setuptools',
                   *prebuilt_wheels.ONLY_WHEELS]
        if self.layout == 'unified':
            command += ['-r', SOURCE / 'constraints/encoder-runtime.txt']
        command += prebuilt_wheels.arguments(self.root)
        def runtime_packages():
            self.packages(name + '-packages', self.repairing(command, python, name))
            if self.system == 'Linux':
                from . import large_packages
                large_packages.clear(self.root)
        task('runtime', runtime_packages, (name + '-torch',), ('environment:' + name,))
        # Enqueue downloads as soon as their SDKs exist, before waiting for
        # source setup, encoder checks or acceleration compilation.
        if self.plan.get('only') == 'engine':
            task('models', self.install_engine_only, ('runtime',))
        elif self.plan.get('only') == 'image':
            task('models', self.install_image_only, ('runtime',))
        else:
            task('models', lambda: self.command('models', [python, '-m', 'freevideo_engine.provision',
                '--plan', self.run_dir / 'plan.json']), ('runtime',))
        task('vdn-install', lambda: self.command('vdn', [python, '-m', 'freevideo_engine', 'setup', '--install-packages']),
             ('runtime', 'vdn-source'), ('environment:' + name,))
        encoder_after = 'runtime'
        if self.layout == 'dual':
            def encoder_packages():
                self.packages('encoder-packages', self.repairing([uv, 'pip', 'install', '--python', encoder_python,
                    '-r', SOURCE / 'constraints/encoder-runtime.txt', '-c', constraints_file('encoder', self.system),
                    *prebuilt_wheels.ONLY_WHEELS],
                    encoder_python, 'encoder'))
                self.packages('encoder-engine', [uv, 'pip', 'install', '--python', encoder_python, '--no-deps',
                    *prebuilt_wheels.ONLY_WHEELS, '-e', SOURCE])
            task('encoder-runtime', encoder_packages, ('encoder-torch',), ('environment:encoder',))
            encoder_after = 'encoder-runtime'
        comfy = self.root / 'vendor' / 'h3-text-encoder'  # no longer installed; kept until the scheduler drops comfy_root
        if self.system == 'Windows':
            task('windows-check', lambda: self.command('windows-runtime-check', [python, '-c',
                'from freevideo_engine.vc_runtime import require_in_child; require_in_child(); '
                'import torch,triton,safetensors; '
                'assert torch.cuda.is_available(), "CUDA unavailable; check NVIDIA driver and Windows DLL errors above"; '
                'print("Windows runtime imports passed; GPU kernel probes follow")']), ('runtime',), ('environment:' + name,))
        overlap = (self.plan.get('model_transfer') or {}).get('overlap_build', True)
        # Linux builds SageAttention from a Git checkout.
        task('sage', lambda: self.install_sage_optional(uv, python), ('runtime', 'git') if overlap else ('runtime', 'git', 'models'),
             ('environment:' + name,))
        if self.plan.get('disk_mode') == 'extreme':
            # Finish all environments before models occupy most of the disk.
            tasks['sage']['after'] = ('runtime', 'git')
            prerequisites = tuple(key for key in tasks if key != 'models')
            task('package-cache', lambda: self.release_package_cache(uv), prerequisites)
            tasks['models']['after'] = ('package-cache',)
        return tasks, pythons, comfy

    def large_packages(self, uv, python, role, family):
        """Fetch the large packages so that a broken connection resumes; the install command that follows does what is left."""
        from . import large_packages
        def check():
            if self.cancel.is_set():
                raise RuntimeError('Installation cancelled; partial download retained.')
        large_packages.install(uv, python, constraints_file(role, self.system), root=self.root, networking=self.network,
                               env=self.env, ui=self.ui, check=check, log=self.run_dir / 'large-packages.log', family=family)

    def install_engine_only(self):
        """A first start installs no model: only the text-encoder folder map the shared encoder opens at start-up,
        so a model added from the page afterwards is found."""
        self.write_encoder_paths()

    def install_image_only(self):
        """The chosen image model's weights, for a first installation that skips the video model."""
        from .image_gen import image_pack
        key = 'image-model'
        name = image_pack.FIRST_CHOICES[image_pack.first_choice(self.plan['image_group'])]
        self.ui.begin(key, 'Download ' + name, detail='Download and verify the image model files')
        def progress(value):
            if self.cancel.is_set():
                raise RuntimeError('Installation cancelled; partial download retained.')
            done, total = value.get('done') or 0, value.get('total') or 0
            self.ui.update(key, done=done, total=total, unit='bytes', activity='download', name=name,
                           detail='%.1f GiB / %.1f GiB' % (done / 2**30, total / 2**30))
        try:
            # The reviewed and confirmed shared files may be replaced; without any, a file that differs stops the install.
            image_pack.install(Path(self.plan['model_dir']), progress, engine_root=SOURCE, group=self.plan['image_group'],
                               confirm=self.plan.get('replace_models') or None)
        except image_pack.PackError as error:
            self.ui.end(key, success=False)
            from . import model_repair
            path = error.details.get('path')
            if error.reason == 'shared_mismatch' and path:
                raise ValueError(model_repair.MISMATCH + ': ' + Path(path).name + '\n' +
                                 model_repair.MISMATCH_PATH + ': ' + path + '\n' +
                                 model_repair.CLI_FAILURE.format(file=Path(path).name)) from error
            if error.reason == 'confirm_replace':
                raise ValueError(model_repair.FILE_CHANGED + ' ' + ', '.join(row['path'] for row in error.details['replace'])) from error
            raise
        except BaseException:
            self.ui.end(key, success=False)
            raise
        self.ui.end(key, detail='Verified and ready')
        self.write_encoder_paths()

    def write_encoder_paths(self):
        """The text-encoder folder map the shared encoder reads; a video model install writes it with its files."""
        from .monitoring import save
        save(self.root / 'encoder-paths.yaml',
             {'freevideo': {'base_path': str(self.plan['encoder_dir']), 'text_encoders': 'text_encoders/'}}, durable=True)

    def missing_files(self, python, role, *, gpu=None, wheels=None):
        """Pinned packages of an environment whose files are gone (runtime_libraries.package_files).

        gpu=True keeps the PyTorch family, which is installed from the GPU wheels (and only
        those of `wheels`, an environment's spec, when given); gpu=False keeps the rest."""
        from .runtime_libraries import gpu_family, missing_packages, normalize_name
        try:
            names = missing_packages(python, constraints_file(role, self.system))
        except ValueError:
            return []
        if gpu is not None:
            names = [name for name in names if gpu_family(name) == gpu]
        if wheels is not None:
            from .torch_download import select
            catalog = {normalize_name(row['package']) for row in select(wheels['torch'], wheels['cuda']) or []}
            names = [name for name in names if normalize_name(name) in catalog]
        return names

    def repairing(self, argv, python, role):
        """An install command that also replaces the pinned packages whose files are gone.

        Installing the pinned version again does nothing when uv finds it installed,
        whatever state its files are in. The PyTorch family is replaced in its own step."""
        from .runtime_libraries import reinstall_arguments
        names = self.missing_files(python, role, gpu=False)
        return [*argv[:5], *reinstall_arguments(names), *argv[5:]] if names else argv

    def check_runtime_libraries(self, python, role):
        from .runtime_libraries import damaged
        key = role + '-runtime-libraries'
        self.ui.begin(key, 'Runtime libraries verifying')
        def progress(done, total):
            self.ui.update(key, activity='count', name='Runtime libraries verifying',
                           detail='Runtime libraries verifying', done=done, total=total, unit='items')
        try:
            return damaged(python, progress=progress)
        finally:
            self.ui.end(key)

    def release_package_cache(self, uv):
        cache = self.root / 'downloads' / 'uv-cache'
        if cache.is_symlink() or not cache.resolve().is_relative_to(self.root.resolve()):
            raise ValueError('The installation cache points outside this FreeVideo folder; '
                             'space-saving cleanup stopped without removing it.')
        # Use uv's lock-aware cleanup; never unlink its internal files ourselves.
        result = self.command('release-package-cache', [uv, 'cache', 'clean', '--cache-dir', cache])
        from .torch_download import release_cache
        release_cache(self.root)
        return result

    def release_used_up(self, uv, sage):
        """The installation works and is written down: what only making it needed goes. Whatever happens here, it stays installed."""
        from . import installation_cleanup
        try:
            if self.system == 'Linux' and not self.plan.get('rebuild_sage'):
                installation_cleanup.drop_used_up(self.root, self.versions['cuda_toolkits'], sage)
            if installation_cleanup.cache_is_a_copy(self.root):
                self.release_package_cache(uv)
        except Exception as error:
            self.ui.write('Files that setup no longer needs could not all be deleted (%s).\n' % type(error).__name__)

    def clone(self, name, url, commit, sparse=None):
        return network.clone(self.root / 'vendor' / name, url, commit, sparse=sparse, run=self.command,
                             network=self.network, env=self.env)

    def memory_notice(self, waiting):
        """The line in the launcher's progress area while setup waits for memory; the key is of the notices that
        setup_progress keeps above the running steps."""
        self.ui.event('progress', key='download-patient-memory', label='',
                      **(dict(detail='Waiting for free memory') if waiting else dict(detail='', state='complete')))

    @contextmanager
    def download_notice(self, key):
        """Keep the patient-round notice visible across command heartbeats."""
        active = False

        def notice(message):
            nonlocal active
            self.ui.write(message + '\n')
            active = True
            self.ui.event('progress', key=key, label='Download', detail=message)

        try:
            yield notice
        finally:
            if active:
                self.ui.event('progress', key=key, label='Download', detail='', state='complete')

    def python_holders(self, executable):
        """The 'Held by:' line naming the programs that hold the base Python or the environment's Python open, or ''."""
        from .file_holders import held_by
        base = Path(self.env.get('UV_PYTHON_INSTALL_DIR') or '')
        paths = [*sorted(base.glob('cpython-' + self.versions['python'] + '-*/python.exe')), executable] \
            if str(base) not in ('', '.') else [executable]
        return held_by(paths)

    def packages(self, label, args, family='pypi', *, wait_busy=True):
        from .failure_details import file_in_use
        from . import windows_blocked
        tries, builds, fresh = 0, 0, {}
        while True:
            try:
                with self.download_notice('download-patient-' + label) as notice:
                    return network.package_command(self.network, family,
                        lambda env, source: self.command(label if source == 'official' else label + '-' + source, args,
                                                         env=dict(env if env is not None else os.environ, **fresh) if fresh else env),
                        self.env, notice=notice)
            except RuntimeError as error:
                if not wait_busy:
                    raise
                # The wheel is built but the build's own temporary folder cannot be deleted (Windows holds a file just
                # written): the step runs again in a new folder a few times; any other failure is reported at once.
                if self.system == 'Windows' and build_temp.cleanup_failure(error) and builds + 1 < build_temp.TRIES:
                    builds += 1
                    self.ui.write('The package build could not remove its temporary folder; building again in a new one.\n')
                    if self.cancel.wait(2 * builds):
                        raise
                    build_temp.sweep(self.root)
                    fresh, _ = build_temp.fresh(self.root)
                    fresh = {key: value for key, value in fresh.items()
                             if key in ('TMPDIR', 'TEMP', 'TMP', 'FREEVIDEO_BUILD_TEMP')}
                    continue
                # Security software or an indexer can hold a file uv has just
                # written or is about to run (the build environment's Python),
                # or still be examining a file it refused uv.
                # No other download source helps; the file is free again shortly.
                blocked = windows_blocked.package_blocked(str(error)) if self.system == 'Windows' else None
                waits = (ENVIRONMENT_BUSY_WAITS if file_in_use(error) else
                         windows_blocked.RETRY_WAITS if blocked and blocked[0] in windows_blocked.RETRYABLE else ())
                if tries >= len(waits) or self.cancel.is_set():
                    if blocked:
                        # The launcher shows the blocked-file card, not "choose a folder you can write to":
                        # the folder is FreeVideo's own, and uv has just written to it.
                        raise windows_blocked.blocked_failure(blocked, error) from error
                    raise
                wait = waits[tries]
                tries += 1
                if file_in_use(error):
                    self.ui.write('A file is in use by another program; trying again in %d s.\n' % wait)
                else:
                    self.ui.write('Windows did not let setup write a file of %s (Windows error %d). Trying again in %d s.\n'
                                  % (blocked[1] or 'a package', blocked[0], wait))
                if self.cancel.wait(wait):
                    raise

    def python_sources(self, names):
        """network.python_sources; freevideo.ps1, which checks no sources first, always begins with GitHub."""
        return network.python_sources(self.network, names)

    def python_request(self):
        """What uv is asked for: the version, or on Windows on Arm the aarch64 build of it."""
        return self.versions.get('python_request', self.versions['python'])

    def python_install(self, uv):
        from .system import bootstrap_root
        prepared = bootstrap_root(self.root) / 'python'
        current = Path(self.env['UV_PYTHON_INSTALL_DIR'])
        # A from-zero launcher already installed this exact Python. Reuse its
        # base interpreter when creating the single compute venv; do not download
        # and unpack another copy. Existing installations keep their own base.
        if prepared.is_dir() and not any(current.glob(self.versions.get('python_request')
                                                      or 'cpython-' + self.versions['python'] + '-*')):
            uv = self.ensure_uv() if str(uv) == self.env.get('FREEVIDEO_UV') else uv
            candidate = launcher_python(uv, prepared, self.python_request(), self.versions['python'], self.env)
            if candidate:
                self.env['UV_PYTHON_INSTALL_DIR'] = str(prepared)
                # -I ignores PYTHONIOENCODING: without -X utf8 a path the
                # system code page cannot spell fails the print.
                self.command('python-bootstrap-reuse', subprocess_output.python_command([candidate, '-I', '-B', '-c',
                             'import sys; print("Reusing verified bootstrap Python: " + sys.executable)']))
                return
        # A Python already here whose python.exe is gone or does not answer (security software) is installed again,
        # once: before the download when it is found broken, or after it when it breaks at once.
        from . import managed_python
        request, pattern = self.python_request(), self.versions.get('python_request') or 'cpython-' + self.versions['python'] + '-*'
        def broken():
            return managed_python.problem(uv, current, request, self.versions['python'], self.env)
        present = managed_python.installed(current, pattern)
        # uv unpacks Python where it installs it; on Linux a disk that cannot keep its links and letter-case names
        # fails midway with an unpack error, so it is found before the download. A Python already here passed.
        if not present and self.system == 'Linux' and sys.platform.startswith('linux'):
            from . import disk_space
            if not disk_space.names_and_links_work(current.parent):
                raise RuntimeError(disk_space.NAMES_AND_LINKS_UNSUPPORTED)
        before = broken() if present else None
        if before:
            self.reinstall_notice(before)
        for reinstall in ((True,) if before else (False, True)):
            result = self.python_download(uv, reinstall)
            after = broken()
            if after is None:
                return result
            if reinstall:
                raise RuntimeError(managed_python.message(after[0], after[1] or str(current)))
            self.reinstall_notice(after)

    def reinstall_notice(self, found):
        """Say that the isolated Python is installed again, and why. The step log keeps uv's words and the path; the
        network log (and from it the report) only the kind."""
        from . import managed_python
        kind, path, detail = found
        self.ui.write('The isolated Python %s %s (%s); installing it again.\n'
                      % (path or 'that setup uses', 'is missing' if kind == managed_python.MISSING else 'does not answer', detail))
        network.event(self.network, category='python', source='managed', action='python-reinstall', reason=kind)

    def python_download(self, uv, reinstall=False):
        custom = self.env.get('UV_PYTHON_INSTALL_MIRROR') if self.network.get('mode') != 'official' else None
        isolation = ['--no-bin', '--no-registry'] + (['--reinstall'] if reinstall else [])
        def attempt(source, route, retry_mode, native_tls=False):
            env = network.download_environment(
                network.route_environment(self.network, 'github', source, self.env, route), retry_mode)
            if native_tls:
                env['UV_NATIVE_TLS'] = '1'
            env['UV_PYTHON_INSTALL_MIRROR'] = (custom if source == 'user-python' else network.PYTHON_MIRRORS[source]
                                               if source in network.PYTHON_MIRRORS else
                                               network.source_url('github', source, self.env) + '/astral-sh/python-build-standalone/releases/download')
            return self.command('python-' + source + '-' + route,
                                [uv, 'python', 'install', *isolation, self.python_request()], env=env)
        from . import windows_blocked
        for wait in (*windows_blocked.RETRY_WAITS, None):
            try:
                with self.download_notice('download-patient-python') as notice:
                    return network.download_command(self.network, 'github', attempt, self.env, category='python',
                                                    extra_sources=['user-python'] if custom else [], notice=notice,
                                                    reorder=self.python_sources)
            except network.PackageSourcesError as error:
                # A file Windows blocked leads, whichever source it came from.
                blocked = next(filter(None, (windows_blocked.unpack_blocked(str(row.get('detail', '')))
                                             for row in error.attempts)), None)
                failure = RuntimeError((windows_blocked.python_file_message(*blocked) + '\n' if blocked else '')
                                       + 'Python download failed on every route; see retained logs'
                                       + network.sources_text(error.attempts))
                failure.package_attempts = error.attempts
                raise failure from error
            except RuntimeError as error:
                # The download arrived but Windows did not let uv write one of its files: security software
                # still examining it, or another program holding it, may let go shortly. Another source brings
                # the same file to the same folder, so the same download is tried again (as freevideo.ps1 does).
                blocked = windows_blocked.unpack_blocked(str(error))
                if not blocked:
                    raise
                if wait is None or blocked[0] not in windows_blocked.RETRYABLE or self.cancel.is_set():
                    raise RuntimeError(windows_blocked.python_file_message(*blocked) + '\n' + str(error)) from error
                self.ui.write('Windows did not let setup write %s (Windows error %d). Trying again in %d s.\n'
                              % (blocked[1], blocked[0], wait))
                if self.cancel.wait(wait):
                    raise

    def install_sage_optional(self, uv, python):
        """Sage2 is an optional speed-up: a failure to download, build or install it leaves it out. A setup that was
        cancelled or stopped for memory still ends here."""
        try:
            return self.install_sage(uv, python)
        except Exception as error:
            if self.cancel.is_set():
                raise
            text = str(error)
            step = re.search(r'^Failed step: ([\w.-]+) \(', text, re.M)
            log = re.search(r'^Retained step log: (.+)$', text, re.M)
            missing = dict(installed=False, step=step[1] if step else None, log=log[1] if log else None,
                           error=type(error).__name__)
            with self.state_lock:
                self.state['sage'] = missing
            self.ui.write('SageAttention could not be installed. Setup continues without this optional speed-up%s.\n' %
                          ('; FreeVideo tries again at the next start' if self.system == 'Windows' else '')
                          + ('The step that failed: %s. Its log: %s\n' % (missing['step'], missing['log']) if step and log else
                             'The reason: %s: %s\n' % (missing['error'], text[:1000])))
            return None

    def install_sage(self, uv, python):
        if self.system == 'Windows':
            return self.install_sage_windows(uv, python)
        code = ('import json,platform,sys,torch; print(json.dumps(dict('
                'python="cp"+str(sys.version_info.major)+str(sys.version_info.minor), '
                'torch=str(torch.__version__),cuda=torch.version.cuda,cxx11_abi=torch.compiled_with_cxx11_abi(), '
                'machine=platform.machine(),glibc=platform.libc_ver())))')
        identity = json.loads(subprocess_output.output_python([str(python), '-c', code], env=self.env))
        compiler = self.host_compiler(identity['cuda'])
        identity.update(arch='.'.join(map(str, self.plan['inventory']['hardware']['capability'])),
                        source=self.spec['sageattention']['commit'], compiler=compiler['identity'])
        wheel_dir = Path(self.plan['wheel_cache']) / wheel_key(identity)
        manifest = wheel_dir / 'manifest.json'
        record = read_state(manifest)
        cached = False
        if record and not self.plan['rebuild_sage']:
            filename = record['filename']
            if Path(filename).name != filename or not filename.endswith('.whl'):
                raise ValueError('Invalid wheel cache filename')
            wheel = wheel_dir / filename
            cached = record['identity'] == identity and wheel.is_file() and digest(wheel) == record['sha256']
        commit = self.spec['sageattention']['commit']
        if not cached and sage_source.carried(commit) is None and (getattr(self, 'git_left_out', False) or getattr(self, 'github_away', False)):
            # Nothing is fetched for a build that cannot begin.
            raise RuntimeError('Its source comes through Git, which could not be downloaded.' if getattr(self, 'git_left_out', False) else
                               'Its source is on GitHub, which could not be reached.')
        if not cached:
            # Keep old wheels/build objects when forcing a fresh measured build.
            if wheel_dir.exists():
                wheel_dir.rename(wheel_dir.with_name(wheel_dir.name + '.previous-' + self.run_dir.name))
            wheel_dir.mkdir(parents=True)
            # The source first: without it the much larger toolkit is not needed.
            sage = (sage_source.put(self.root / 'vendor', commit)
                    or self.clone('SageAttention', self.spec['sageattention']['url'], commit))
            toolkit = self.install_toolkit(identity['cuda'])
            stamp = sage / '.freevideo-build.json'
            previous_identity = read_state(stamp)
            if (self.plan['rebuild_sage'] or previous_identity != identity) and (sage / 'build').exists():
                (sage / 'build').rename(sage / ('build.previous-' + self.run_dir.name))
            save(stamp, identity)
            header_code = ('from pathlib import Path; import site; '
                          'print(":".join(str(p) for s in site.getsitepackages() for p in (Path(s)/"nvidia").glob("*/include")))')
            headers = subprocess_output.output_python([str(python), '-c', header_code], env=self.env).strip()
            build = self.plan['build']
            build_env = dict(self.env, CUDA_HOME=str(toolkit), PATH=str(toolkit / 'bin') + os.pathsep + self.env['PATH'],
                CPATH=headers, TORCH_CUDA_ARCH_LIST=identity['arch'], MAX_JOBS=str(build['jobs']),
                EXT_PARALLEL='1', NVCC_APPEND_FLAGS='--threads=' + str(build['nvcc_threads']))
            headers_conflict = compiler['env'] is not None and self.host_headers_conflict(toolkit, dict(build_env, **compiler['env']))
            if headers_conflict:
                compiler = dict(compiler, env=None, built_with=pinned_compiler_identity())
            build_env.update(compiler['env'] if compiler['env'] is not None else self.install_compiler_linux())
            if compiler['env'] is None:
                # The private compiler is newer than an older system's libstdc++, which the Python process loads first.
                build_env['LDFLAGS'] = (build_env.get('LDFLAGS', '') + ' -static-libstdc++ -static-libgcc').strip()
            self.command('sage2-toolchain-check', [python, '-c',
                'from torch.utils.cpp_extension import is_ninja_available; '
                'assert is_ninja_available(), "Ninja must be visible in the build PATH; serial fallback is refused"'], env=build_env)
            self.command('sage2-build', [python, '-m', 'pip', 'wheel', '--verbose', '--no-build-isolation', '--no-deps',
                         '--wheel-dir', wheel_dir, sage], env=build_env)
            wheels = list(wheel_dir.glob('*.whl'))
            if len(wheels) != 1:
                raise ValueError('Expected one locally built Sage2 wheel')
            wheel = wheels[0]
            record = {'identity': identity, 'filename': wheel.name, 'sha256': digest(wheel),
                      'bytes': wheel.stat().st_size, 'build_run': str(self.run_dir), 'kernel_validation': 'pending'}
            if headers_conflict:
                record.update(headers='private sysroot', built_with=compiler['built_with'])
            save(manifest, record)
        # Install from the verified wheel path, avoiding architecture-blind source caches.
        self.command('sage2-wheel-install', [uv, 'pip', 'install', '--python', python, '--no-deps', *prebuilt_wheels.ONLY_WHEELS,
                                           '--reinstall-package', 'sageattention', wheel])
        save(self.run_dir / 'sage-wheel.json', dict(record, reused=cached, cache=str(wheel_dir)))
        return manifest

    def host_headers_conflict(self, toolkit, env):
        """Whether the system's C library headers clash with the toolkit's, so only a private sysroot can build Sage2.

        A new glibc (rsqrt from 2.42, sinpi and cospi from 2.41) declares math functions noexcept, which
        the toolkit declares without. Every compiler that reads the system headers fails on it, whatever its
        version, so a small CUDA file that includes <cmath> is compiled with the chosen compiler first. Any
        other outcome, including a probe that cannot run, leaves the build as it was.
        """
        probe = self.run_dir / 'host-headers-probe.cu'
        probe.write_text('#include <cmath>\n__global__ void probe(double* p) { p[0] = rsqrt(p[0]); }\n', encoding='utf-8')
        command = [str(toolkit / 'bin' / 'nvcc'), '-std=c++17', '-cuda', str(probe), '-o', str(probe.with_suffix('.cpp'))]
        if env.get('CC'):
            command[1:1] = ['-ccbin', env['CC']]
        try:
            output, conflict = subprocess_output.output_external(command, env=env, stderr=subprocess.STDOUT, timeout=300), False
        except subprocess.CalledProcessError as error:
            output = error.output if isinstance(error.output, str) else str(error.output or '')
            conflict = 'exception specification is incompatible' in output
        except (OSError, subprocess.SubprocessError) as error:
            output, conflict = str(error), False
        save(self.run_dir / 'sage-host-headers.json', {'conflict': conflict, 'compiler': env.get('CC', 'g++'), 'glibc': list(platform.libc_ver()),
                                                      'output': log_tail(output, 4000)})
        return conflict

    def host_compiler(self, cuda):
        """The compiler pair Sage is built with: the system's, a versioned one beside it, or FreeVideo's own.

        `env` is empty when the system compiler is used; `identity` names the compiler in the wheel cache key.
        A portable compiler is only installed when a build is needed (see install_compiler_linux).
        """
        spec = conda_lock(json.loads((PACKAGE / 'gcc_linux.json').read_text(encoding='utf-8')))
        below = spec['host_compiler_below'].get(cuda)
        # Without any system g++, FreeVideo's own compiler builds Sage2.
        if not shutil.which('g++', path=self.env['PATH']):
            choice = None
        else:
            choice = host_compiler_choice(below, self.env['PATH'], self.env) if below else {}
        if choice is None:
            return {'env': None, 'identity': pinned_compiler_identity(spec)}
        cxx = choice.get('CXX', 'g++')
        return {'env': choice, 'identity': subprocess_output.output_external([cxx, '--version']).splitlines()[0]}

    def install_compiler_linux(self):
        """GCC from conda-forge, pinned by package hashes, for a system compiler newer than the toolkit accepts."""
        spec = conda_lock(json.loads((PACKAGE / 'gcc_linux.json').read_text(encoding='utf-8')))
        prefix = self.root / 'tools' / ('gcc-' + spec['version'])
        triple = conda_triple()
        compilers = {'CC': prefix / 'bin' / (triple + '-gcc'), 'CXX': prefix / 'bin' / (triple + '-g++')}
        receipt, content = prefix / '.freevideo-gcc.json', {k: spec[k] for k in ('version', 'packages')}
        if not (read_state(receipt) == content
                and all(path.is_file() for path in compilers.values())):
            micromamba, packages = self.fetch_conda_lock(spec, 'gcc-linux', 'compiler')
            if prefix.is_symlink():
                prefix.unlink()
            elif prefix.exists():
                shutil.rmtree(prefix)
            explicit = self.root / 'downloads' / 'gcc-linux' / 'explicit.txt'
            explicit.write_text('@EXPLICIT\n' + ''.join(path.resolve().as_uri() + '\n' for path in packages), encoding='utf-8')
            cache = self.root / 'tools' / 'micromamba-root'
            env = {k: v for k, v in self.env.items() if not k.upper().startswith(('CONDA', 'MAMBA'))}
            self.command('portable-gcc', [micromamba, 'create', '--yes', '--no-rc', '--offline',
                                          '--root-prefix', cache, '--prefix', prefix, '--file', explicit], env=env)
            save(receipt, content)
            shutil.rmtree(cache, ignore_errors=True)
            shutil.rmtree(explicit.parent, ignore_errors=True)
            micromamba.unlink(missing_ok=True)
        self.command('portable-gcc-check', [compilers['CXX'], '--version'])
        # The same compiler under its plain names, for tools that look for gcc (Triton builds its launcher with it).
        links = self.root / 'tools' / 'gcc-bin'
        links.mkdir(parents=True, exist_ok=True)
        for name, target in (('gcc', compilers['CC']), ('cc', compilers['CC']), ('g++', compilers['CXX'])):
            if not (links / name).is_symlink() or Path(os.readlink(links / name)) != target:
                (links / name).unlink(missing_ok=True)
                (links / name).symlink_to(target)
        return {key: str(path) for key, path in compilers.items()}

    def install_run_time_compiler(self):
        """Triton, which the kernel checks and the videos use, compiles with gcc or clang. Where the computer has neither, the build
        of Sage2 brings FreeVideo's own; when Sage2 was left out or taken from an earlier build, it is brought here."""
        if (self.system == 'Linux' and not self.env.get('CC') and not (self.root / 'tools' / 'gcc-bin' / 'gcc').exists()
                and not any(shutil.which(name, path=self.env['PATH']) for name in ('gcc', 'clang'))):
            self.install_compiler_linux()

    def install_sage_windows(self, uv, python):
        spec = self.versions['windows']['sageattention']
        if spec is None:
            # Windows on Arm: no SageAttention build exists; the other attention backends are used.
            self.ui.write('SageAttention has no Windows on Arm build; continuing without it.\n')
            return None
        directory = Path(self.plan['wheel_cache']) / 'windows-sage2' / spec['sha256'][:16]
        wheel = directory / unquote(urlsplit(spec['url']).path.rsplit('/', 1)[-1])
        reused = wheel.is_file()
        self.fetch(spec['url'], wheel, spec['sha256'], size=spec['bytes'], candidates=network.pinned_urls(self.network, spec['url'], self.env),
                   category='github')
        # A process that loaded SageAttention keeps its .pyd files, which Windows then neither removes nor replaces:
        # installing the same files again would fail on them. A package already installed from this wheel stays.
        if wheel_files_installed(wheel, Path(python).parent.parent / 'Lib' / 'site-packages'):
            self.ui.write('SageAttention %s is already installed from this package; keeping it.\n' % spec['version'])
        else:
            self.command('sage2-windows-wheel-install', [uv, 'pip', 'install', '--python', python,
                         '--no-deps', *prebuilt_wheels.ONLY_WHEELS, '--reinstall-package', 'sageattention', wheel])
        record = dict(spec, filename=wheel.name, reused=reused, cache=str(directory),
                      build_run=str(self.run_dir), kernel_validation='pending',
                      architecture=self.plan['inventory']['hardware']['capability'])
        manifest = directory / 'manifest.json'
        save(manifest, record)
        save(self.run_dir / 'sage-wheel.json', record)
        return manifest

    def needs_git(self):
        return needs_git(self.root, self.system)

    def install_git(self):
        if self.system == 'Windows':
            self.install_git_windows()
        elif self.system == 'Linux' and not usable_git(self.env['PATH'], self.env):
            try:
                self.install_git_linux()
            except network.DownloadError as error:
                # Model code from the package needs no Git: only the optional Sage2 build is left without it.
                if self.cancel.is_set() or not no_source(error) or model_code.folder(self.root).name == 'vdn':
                    raise
                self.git_left_out = True
                # The network log says that setup went on without it: a later failure is not blamed on it (lost_downloads).
                if getattr(error, 'file', None):
                    network.event(self.network, category='optional', file=error.file, action='left-out')

    def install_git_linux(self):
        """Git from conda-forge, pinned by package hashes, when the system has none new enough."""
        self.install_git_conda('git_linux.json', 'git-linux', self.fetch_git_linux)

    def install_git_conda(self, filename, folder, fetch, wrapper=False):
        spec = conda_lock(json.loads((PACKAGE / filename).read_text(encoding='utf-8')))
        prefix = self.root / 'tools' / ('git-' + spec['version'])
        executable = prefix / 'bin' / 'git'
        receipt, content = prefix / '.freevideo-git.json', {k: spec[k] for k in ('version', 'packages')}
        if not (read_state(receipt) == content and executable.is_file()):
            micromamba, packages = fetch(spec)
            # conda writes the prefix into the installed files, so the
            # environment is created in place; an interrupted one is replaced.
            if prefix.is_symlink():
                prefix.unlink()
            elif prefix.exists():
                shutil.rmtree(prefix)
            explicit = self.root / 'downloads' / folder / 'explicit.txt'
            explicit.write_text('@EXPLICIT\n' + ''.join(path.resolve().as_uri() + '\n' for path in packages), encoding='utf-8')
            cache = self.root / 'tools' / 'micromamba-root'
            env = {k: v for k, v in self.env.items() if not k.upper().startswith(('CONDA', 'MAMBA'))}
            self.command('portable-git', [micromamba, 'create', '--yes', '--no-rc', '--offline',
                                          '--root-prefix', cache, '--prefix', prefix, '--file', explicit], env=env)
            save(receipt, content)
            # Only the environment is kept; a damaged one is downloaded again.
            shutil.rmtree(cache, ignore_errors=True)
            shutil.rmtree(explicit.parent, ignore_errors=True)
            micromamba.unlink(missing_ok=True)
        # PATH, here and in machine.json for ComfyUI, gains only `git`, not
        # the other tools of the environment.
        links = self.root / 'tools' / 'git-bin'
        links.mkdir(parents=True, exist_ok=True)
        if wrapper:
            # macOS resolves @loader_path from the path it was started by, so a script
            # starts the real executable instead of a link to it.
            text = '#!/bin/sh\nexec %s "$@"\n' % shlex.quote(str(executable))
            if not (links / 'git').is_file() or (links / 'git').is_symlink() or (links / 'git').read_text(encoding='utf-8') != text:
                (links / 'git').unlink(missing_ok=True)
                (links / 'git').write_text(text, encoding='utf-8')
                (links / 'git').chmod(0o755)
        elif not (links / 'git').is_symlink() or Path(os.readlink(links / 'git')) != executable:
            (links / 'git').unlink(missing_ok=True)
            (links / 'git').symlink_to(executable)
        self.env['PATH'] = str(links) + os.pathsep + self.env['PATH']
        self.check_portable_git(links / 'git', prefix)
        self.env['FREEVIDEO_GIT'] = str(links / 'git')

    def check_portable_git(self, git, prefix):
        self.command('portable-git-check', [git, '--version'])

    def fetch_git_linux(self, spec):
        """micromamba and the locked packages, verified by SHA-256, as one step."""
        return self.fetch_conda_lock(spec, 'git-linux', 'Git')

    def fetch_conda_lock(self, spec, folder, label):
        directory = self.root / 'downloads' / folder
        tool = spec['micromamba']
        micromamba = self.root / 'tools' / ('micromamba-' + tool['version'])
        channels = spec['channels']
        # Mainland mirrors first when the measured PyPI ranking prefers one.
        mirrors = [n for n in channels if n != 'official']
        names = (mirrors + ['official'] if network.ordered(self.network, 'pypi')[0] in mirrors else
                 ['official'] + mirrors)
        rows = [(micromamba, network.urls(self.network, 'github', tool['url'], self.env), tool)]
        rows += [(directory / row['path'].split('/')[-1], [(n, channels[n] + '/' + row['path']) for n in names], row)
                 for row in spec['packages']]
        total = sum(row['bytes'] for _, _, row in rows)
        key = 'download-' + folder
        self.ui.begin(key, 'Prepare ' + label, detail='Download and verify %s %s' % (label, spec['version']))
        done = 0
        try:
            for path, candidates, row in rows:
                def progress(current, size, speed, before=done):
                    if self.cancel.is_set():
                        raise RuntimeError('Installation cancelled; partial download retained.')
                    # One step for micromamba and the packages: the line names the tool with the step's total.
                    self.ui.update(key, done=before + current, total=total, rate=speed, unit='bytes', scope=label.lower(),
                                   activity='download', name=label,
                                   detail='%.1f MiB / %.1f MiB' % ((before + current) / 2**20, total / 2**20))
                def feedback(event, folder=path.parent):
                    if not self.say_set_aside(folder, event) and event['action'] in ('retry', 'route-retry'):
                        self.ui.update(key, activity='resume', name=label)
                def get(candidates, path, row, **options):
                    network.download(candidates, path, row['sha256'], progress,
                                     network=dict(self.network, quiet=True, event_callback=feedback),
                                     env=self.env, size=row['bytes'], replace_wrong=True, **options)
                if path != micromamba:
                    get(candidates, path, row)
                elif not tool.get('package'):
                    get(candidates, path, row, category='github')
                else:
                    self.fetch_micromamba(get, candidates, path, tool, directory,
                                          [(n, channels[n] + '/' + tool['package']['path']) for n in names])
                done += row['bytes']
        except BaseException:
            self.ui.end(key, success=False)
            raise
        micromamba.chmod(0o755)
        self.ui.end(key, detail='Verified and ready')
        return micromamba, [path for path, _, _ in rows[1:]]

    def fetch_micromamba(self, get, github, path, tool, directory, channels):
        """The program from GitHub, or, where that cannot be reached, the same one (the same bytes) out of its conda-forge package,
        which is where everything it is to install comes from anyway."""
        if not getattr(self, 'github_away', False):
            try:
                return get(github, path, tool, category='github')
            except network.DownloadError as error:
                if self.cancel.is_set() or not no_source(error):
                    raise
                self.github_away = True
                # Not needed from there any more: a later failure is not blamed on it (lost_downloads).
                network.event(dict(self.network, quiet=True), category='optional', file=path.name, action='left-out')
        archive = directory / tool['package']['path'].split('/')[-1]
        get(channels, archive, tool['package'])
        with tarfile.open(archive) as package:
            program = package.extractfile('bin/micromamba').read()
        if hashlib.sha256(program).hexdigest() != tool['sha256']:
            raise RuntimeError('The micromamba in its conda-forge package is not the expected one.')
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + '.unpacked')
        partial.write_bytes(program)
        os.replace(partial, path)

    def install_git_windows(self):
        # An older Git on PATH, or one whose HTTPS helper cannot load libcurl, cannot
        # fetch the pinned sources; use the portable one.
        found = usable_git(self.env['PATH'], self.env)
        if found and network.git_https_ready(found, self.env):
            return
        spec = self.versions['windows']['git']
        archive = self.root / 'downloads' / ('MinGit-' + spec['version'] + '.zip')
        # Setup cannot go on without this file, so sources that could not be reached are asked again after a wait, as for uv.
        self.fetch(spec['url'], archive, spec['sha256'], size=spec['bytes'],
                   candidates=network.pinned_urls(self.network, spec['url'], self.env), category='github',
                   cycles=4, patient=True, skip_unresolved=True)
        directory = self.root / 'tools' / ('git-' + spec['version'])
        unpack(archive, directory)
        executable = directory / spec['executable']
        if not executable.is_file():
            raise RuntimeError('Portable Git archive is incomplete: ' + str(executable))
        self.env['PATH'] = str(executable.parent) + os.pathsep + self.env['PATH']
        try:
            self.command('portable-git-check', [executable, '--version'])
        except RuntimeError as error:
            from .failure_details import bundled_git_failure
            raise RuntimeError(bundled_git_failure(str(error), archive, directory,
                                                   (spec['executable'], 'mingw64/bin/git.exe'))) from error
        self.env['FREEVIDEO_GIT'] = str(executable)

    def install_toolkit(self, cuda):
        spec = self.versions['cuda_toolkits'][cuda]
        toolkit = self.root / 'tools' / ('cuda-' + cuda)
        receipt = toolkit / '.freevideo-toolkit.json'
        complete = lambda: all((toolkit / name).is_file() and (toolkit / name).stat().st_size
                               for name in spec['required_files'])
        if read_state(receipt) == spec and complete():
            return toolkit
        # CUDA 13 splits CRT and NVVM into additional archives. An nvcc binary
        # alone is not a usable compiler, especially after interrupted setup.
        toolkit.mkdir(parents=True, exist_ok=True)
        for component in spec['components'].values():
            archive = self.root / 'downloads' / Path(component['relative_path']).name
            self.fetch(self.versions['cuda_redist_base'] + component['relative_path'], archive, component['sha256'])
            unpack(archive, self.root / 'tools' / 'cuda-components')
            unpacked = self.root / 'tools' / 'cuda-components' / archive.name.removesuffix('.tar.xz')
            replaceable_links(unpacked, toolkit)
            shutil.copytree(unpacked, toolkit, dirs_exist_ok=True, symlinks=True)
        if not (toolkit / 'lib64').exists() and not (toolkit / 'lib64').is_symlink():
            (toolkit / 'lib64').symlink_to('lib', target_is_directory=True)
        if not complete():
            raise RuntimeError('CUDA toolkit is incomplete: ' + str(toolkit))
        save(receipt, spec)
        return toolkit

    def machine_configuration(self, python, encoder_python, comfy, prepared):
        """The complete machine.json written once every setup step has passed."""
        cache = None
        return {'schema_version': 1, 'root': str(self.root), 'source': str(SOURCE),
            'storage': self.plan.get('storage', 'compact'),
            'disk_mode': self.plan.get('disk_mode', 'normal'),
            'environment_layout': self.layout,
            'system': self.system, 'engine_version': __version__,
            'git': self.env.get('FREEVIDEO_GIT') or shutil.which('git', path=self.env['PATH']),
            'platform_validation': 'Local dependency and small GPU probes passed; full consumer-GPU validation comes from user test reports.',
            'kernel_capabilities': str(self.root / 'kernel-capabilities.json'),
            'python': str(python), 'comfy_python': str(encoder_python), 'comfy_root': str(comfy),
            'vdn_root': str(model_code.folder(self.root)), 'model_root': self.plan['model_dir'],
            'encoder_model_root': self.plan['encoder_dir'], 'wheel_cache': self.plan['wheel_cache'],
            'base': str(Path(self.plan['model_dir']) / 'h3-base'),
            'checkpoint': str(Path(self.plan['model_dir']) / 'stage-dmd-step-250'),
            **({'video_model': False, **({'engine_only': True} if self.plan.get('only') == 'engine' or self.plan.get('only') == 'shared' and not self.plan.get('image_group') else {}), **({'image_group': self.plan['image_group']} if self.plan.get('image_group') else {})} if self.plan.get('only') in WITHOUT_OWN_MODEL else
               {'cache': (cache := json.loads(prepared.read_text(encoding='utf-8'))['cache'])}),
            'encoder': self.spec['models']['encoder_file'].split('/')[-1],
            'model_paths': str(self.root / 'encoder-paths.yaml'),
            **self.device_configuration(),
            'vram_gib': self.plan.get('vram_gib'), 'ram_gib': self.plan.get('ram_gib'),
            'model_revision': self.spec['models']['vdn_revision'],
            'prepared_format': self.plan.get('prepared_format', 'fp8'),
            **({'prepared_format_asked': True} if self.plan.get('prepared_format_asked') else {}),
            # Only when the optional SageAttention was left out: which step failed, and its log.
            **({'sage': self.state['sage']} if self.state.get('sage') else {}),
            'setup_run': str(self.run_dir), 'ready': True, **own_record(self.root, cache), **installed_beside(self.root)}

    def device_configuration(self):
        return {'gpu_uuid': self.plan['inventory']['selected_gpu']['uuid'], **measured_hardware(self.plan, self.run_dir)}

    def check_kernels(self, python, kernel_report, *, paths=True):
        # Kernel probes execute real CUDA work and take roughly a minute on a
        # consumer GPU.  A completed receipt is reusable only when every
        # input that can change the result still matches: GPU identity,
        # driver, Torch/CUDA, installed attention packages, and the engine
        # source hashes.  Keep the run-local copy so diagnostics retain the
        # exact receipt used by this installation.
        cached_kernel = self.root / 'kernel-capabilities.json'
        hardware_data = self.plan.get('inventory', {}).get('hardware')
        receipt = (reusable_kernel_receipt(cached_kernel, hardware_data)
                   if isinstance(hardware_data, dict) else None)
        if receipt is None:
            self.command('kernels', [python, '-m', 'freevideo_engine', 'doctor', '--probe',
                                          *(['--require-paths'] if paths else []),
                                          *(['--without-video-models'] if paths and self.plan.get('only') in WITHOUT_OWN_MODEL else []), '--out', kernel_report])
        else:
            save(kernel_report, receipt)
            self.ui.event('setup_cache', key='kernels', detail='Reused matching GPU kernel checks')
            if paths:
                # The receipt may come from the precheck, which does not look at the model folders.  Check only the
                # folders now (no probe, so the receipt stays as it is); a missing one fails this step as a fresh run would.
                self.command('kernels', [python, '-m', 'freevideo_engine', 'doctor', '--require-paths',
                                              *(['--without-video-models'] if self.plan.get('only') in WITHOUT_OWN_MODEL else []),
                                              '--out', Path(kernel_report).with_name('kernel-paths.json')])

    def record_kernel_validation(self, results, kernel_report):
        sage_manifest = results['sage']
        if sage_manifest is None:
            return
        sage_record = json.loads(sage_manifest.read_text(encoding='utf-8'))
        kernels = json.loads(kernel_report.read_text(encoding='utf-8'))
        sage_record['kernel_validation'] = ('Small Sage2 kernels passed on ' + self.plan['inventory']['selected_gpu']['uuid']
            if 'sage2' in kernels['usable_attention_backends'] else 'Sage2 probe failed; see ' + str(kernel_report))
        save(sage_manifest, sage_record)

    def prepare_tools(self):
        return prepare_uv(self.system, self.root, self.versions['uv'], self.network, self.env, self.fetch)

    compiling = None        # the process that compiles the libraries, or False where it could not be started

    def compile_libraries(self):
        """Compile every library once beside the rest of the installation (engine_bytecode); what it leaves is done by the page."""
        from .processes import popen
        from .source_bytecode import NOW_PROCESSES, SILENT
        try:
            self.compiling = popen([str(self.pythons['engine']), '-B', '-m', 'freevideo_engine.engine_bytecode', str(self.root),
                                    str(max(1, min(NOW_PROCESSES, (os.cpu_count() or 1) // 2)))], env=self.env, **SILENT)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            self.compiling = False

    def stop_compiling(self, wait=0.):
        """Give it `wait` seconds more, then end it: the page does the rest."""
        from .processes import stop
        running, until = self.compiling, time.monotonic() + wait
        while running and running.poll() is None and time.monotonic() < until and not self.cancel.wait(.1):
            pass
        if running and running.poll() is None:
            try:
                stop(running, grace=5)
            except (OSError, subprocess.SubprocessError):
                pass

    def execute(self):
        if self.int8_check_first:
            prepare_end(self.ui)  # The GPU precheck is already execution work.
            # The installed environment runs this source's probes (PYTHONPATH);
            # the receipt is reused by the check after installation.
            self.ui.phase('Verify installation on your GPU', 0, 8)
            report = self.run_dir / 'kernel-capabilities.before.json'
            self.install_run_time_compiler()
            self.check_kernels(self.pythons['engine'], report, paths=False)  # the model folders are installed after this check
            require_int8_kernels(self.plan, report)
            self.mark_unfinished()
        self.ui.phase('Prepare download tools', 0, 8)
        prepare_step(self.ui, 'Preparing download tools')
        uv = self.prepare_tools()
        self.env['FREEVIDEO_UV'] = str(uv)
        from .install_schedule import run
        tasks, pythons, comfy = self.component_tasks(uv)
        total = len(tasks) + 4  # Bootstrap, preparation, checks and final readiness.
        phase = 'Install with space saver' if self.plan.get('disk_mode') == 'extreme' else 'Install components in parallel'
        weighted = dict(finished=set(), fetched=0, built=0., shown=1.)
        build_bytes = INSTALL_PHASE_BUILD_BYTES if self.system != 'Windows' and 'sage' in tasks else 0
        def publish():
            with self.state_lock:
                units = install_phase_units(len(tasks), weighted['finished'], self.plan.get('model_download_bytes') or 0,
                                            weighted['fetched'], build_bytes, weighted['built'])
                # Never step back: a restarted file may report fewer bytes for a moment.
                weighted['shown'] = done = max(weighted['shown'], 1 + units)
            self.ui.phase(phase, done, total)
        def scheduling(name, status, completed, count):
            prepare_end(self.ui)  # The first real task shows from here on.
            with self.state_lock:
                self.state.setdefault('schedule', {})[name] = dict(status=status, after=tasks[name]['after'],
                    exclusive_writers=tasks[name]['writes'], epoch=time.time())
                save(self.run_dir / 'status.json', self.state)
                if status in ('complete', 'skipped'):
                    weighted['finished'].add(name)
            if self.compiling is None and set(tasks) - weighted['finished'] <= {'models', 'sage', 'package-cache'}:
                self.compile_libraries()        # while the model is still coming, so that nobody waits for it
            publish()
        def model_bytes(groups):
            weighted['fetched'] = sum(min(group.get('download_bytes') or 0, group.get('downloaded_bytes') or 0)
                                      for group in groups or ())
            publish()
        self.model_bytes_callback = model_bytes
        def built(fraction):
            if fraction <= weighted['built']:
                return  # A repeated heartbeat adds nothing to show.
            weighted['built'] = fraction
            publish()
        self.build_callback = built
        self.ui.phase(phase, 1, total)
        results = run(tasks, self.cancel, progress=scheduling,
                      workers=1 if self.plan.get('disk_mode') == 'extreme' else 3)
        python, encoder_python = self.pythons['engine'], self.pythons['encoder']
        prepared = self.run_dir / 'prepared.json'
        self.ui.phase('Optimize model storage', total - 3, total)
        image_only = self.plan.get('only') in WITHOUT_OWN_MODEL
        if not image_only:
            self.command('prepare', [python, '-m', 'freevideo_engine.provision', '--plan', self.run_dir / 'plan.json',
                                    '--prepare', '--out', prepared])
        self.ui.phase('Verify installation on your GPU', total - 2, total)
        from .dependency_check import command as dependency_check
        for name, executable in pythons.items():
            self.command(name + '-dependency-check', dependency_check(uv, executable))
            self.command(name + '-freeze', [uv, 'pip', 'freeze', '--python', executable])
        kernel_report = self.run_dir / 'kernel-capabilities.json'
        self.install_run_time_compiler()
        self.check_kernels(python, kernel_report)
        require_int8_kernels(self.plan, kernel_report)
        if not image_only:
            self.command('storage', [python, '-m', 'freevideo_engine.provision', '--plan', self.run_dir / 'plan.json',
                                     '--cleanup', '--out', self.run_dir / 'storage.json'])
        self.record_kernel_validation(results, kernel_report)
        beside = None if image_only else (self.plan.get('prepared_model') or {}).get('variant')
        if beside:
            # What the usual requests need beside these weights: without it none is made (chosen_model.usual).
            from .beside_install import catalog
            lora = (catalog().get('default') or {}).get('lora')
            self.command('acceleration', [python, '-m', 'freevideo_engine.beside_install', '--root', self.root, beside, *([lora, '--or-earlier'] if lora else [])])
        self.ui.phase('Finish setup', total - 1, total)
        self.stop_compiling(wait=30)
        configuration = self.machine_configuration(python, encoder_python, comfy, prepared)
        # Commit readiness only after all steps pass. Failed/rerun setup files
        # remain available, and no model/output cleanup runs automatically.
        self.monitor_stop.set()
        self.monitor_thread.join(timeout=5)
        if self.monitor_thread.is_alive() or self.cancel.is_set():
            raise RuntimeError(self.state.get('resource_guard', 'Installation monitoring did not stop cleanly.'))
        save(self.root / 'machine.json', configuration, durable=True)
        kept_records.mend(self.root)
        self.release_used_up(uv, results.get('sage'))
        self.ui.phase('Setup complete', total, total)
        return configuration


# What the rest of an installation weighs against the model download in the
# overall bar: PyTorch wheels, packages, sources and checks, as bytes.
INSTALL_PHASE_OTHER_BYTES = 6 * 2**30


# The GPU acceleration build is one task of the phase but takes minutes, so it
# weighs in the same way: as a share of the phase that advances with its counter.
# Measured on a fresh Linux install: the compile ran about twice as long as the
# 21 GiB model download, so it takes a share of the bar on that order.
INSTALL_PHASE_BUILD_BYTES = 12 * 2**30


def install_phase_units(tasks, finished, download_bytes, fetched_bytes, build_bytes=0, built=0.):
    """Units of the parallel install phase completed, out of ``tasks``.

    Counting finished tasks left the overall bar still for the whole model
    download (one task, most of the time). That task now takes a share of the
    phase in proportion to its bytes and advances with the bytes fetched. With
    ``build_bytes`` the compile task does the same, advancing with ``built``
    (the fraction of its compile steps done).
    """
    if download_bytes <= 0 and build_bytes <= 0:
        return len(finished)
    # Only a task that has its own share leaves the ordinary count; one without
    # (nothing to download, no build on this platform) counts like any other.
    weighted = ({'models'} if download_bytes > 0 else set()) | ({'sage'} if build_bytes > 0 else set())
    others = len(finished - weighted)
    count = max(1, tasks - len(weighted))
    models = 1. if 'models' in finished else min(1., max(0, fetched_bytes) / download_bytes) if download_bytes > 0 else 0.
    build = 1. if 'sage' in finished else min(1., max(0., built))
    done = (INSTALL_PHASE_OTHER_BYTES * others / count
            + max(0, download_bytes) * models + max(0, build_bytes) * build)
    return tasks * done / (INSTALL_PHASE_OTHER_BYTES + max(0, download_bytes) + max(0, build_bytes))


class Prefetcher:
    """Download the prepared model an installation is switching to, beside the one in use.

    provision --prefetch holds the setup lease (no concurrent setup run) and
    nothing else: a running request keeps the engine lease, so generation
    continues on the installed model. machine.json is unchanged and nothing
    is removed. Progress uses the installer's step reporting.
    """
    command = Installer.command

    def __init__(self, value, ui=None):
        self.plan = value
        self.root = Path(value['root'])
        self.system = value['inventory'].get('hardware', {}).get('system', platform.system())
        self.layout = value.get('environment_layout', 'unified')
        self.pythons = role_pythons(self.root, self.layout, self.system)
        self.runtime_fd = None
        self.run_dir = self.root / 'setup-runs' / (time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-prefetch-' + str(os.getpid()))
        self.run_dir.mkdir(parents=True, exist_ok=False)
        save(self.run_dir / 'plan.json', value)
        env = dict(os.environ, FREEVIDEO_HOME=str(self.root), FREEVIDEO_MODEL_ROOT=value['model_dir'],
                   HF_HOME=str(self.root / 'downloads' / 'huggingface'), HF_HUB_DISABLE_TELEMETRY='1',
                   HF_HUB_OFFLINE='0', TRANSFORMERS_OFFLINE='0', PYTHONUNBUFFERED='1', PYTHONUTF8='1',
                   PYTHONIOENCODING='utf-8', PYTHONPATH=str(SOURCE),
                   FREEVIDEO_NETWORK_PLAN=str(self.run_dir / 'plan.json'),
                   FREEVIDEO_NETWORK_EVENTS=str(self.run_dir / 'network.jsonl'))
        env.pop(LOCK_ENV, None)
        self.env = network.proxy_environment(env)
        self.state = {'status': 'running', 'steps': [], 'plan': value, 'prefetch': True}
        self.state_lock = threading.Lock()
        self.cancel = threading.Event()
        self.ui = ui or TerminalUI('Model download', plain=True)

    def run(self):
        out = self.run_dir / 'prefetch.json'
        self.ui.phase('Download the new model', 1, 2)
        self.command('models', [self.pythons['engine'], '-m', 'freevideo_engine.provision',
                                '--plan', self.run_dir / 'plan.json', '--prefetch', '--out', out])
        result = json.loads(out.read_text(encoding='utf-8'))
        self.state.update(status='complete' if result.get('complete') else 'incomplete', result=result)
        save(self.run_dir / 'status.json', self.state)
        self.ui.phase('Model downloaded' if result.get('complete') else 'Model download incomplete', 2, 2)
        return result


def run_prefetch(value, ui):
    try:
        prefetcher = Prefetcher(value, ui)
        ui.start(prefetcher.run_dir)
        result = prefetcher.run()
    except BaseException as error:
        message = str(error) if not isinstance(error, KeyboardInterrupt) else 'Stopped'
        ui.event('failure', error=message)
        print('\nModel download stopped: %s\nThe installed model is unchanged and still in use; downloaded files '
              'are kept for the next attempt.' % message, file=sys.stderr)
        return 130 if isinstance(error, KeyboardInterrupt) else 1
    finally:
        ui.close()
    if not result.get('complete'):
        print('\nSome model files are still missing; run the download again.', file=sys.stderr)
        return 1
    print('\nThe model is downloaded and verified. Run setup with the same --prepared-format to switch to it.')
    return 0


def main(argv=None):
    shown = []
    try:
        return run_main(argv, shown)
    finally:
        # An interrupt or an unexpected error anywhere must not leave the step running on the card.
        for ui in shown:
            prepare_end(ui, False)


def reuse_image_model(model_root, group, library, *, copy=False):
    """Bring the image model's files that an existing model library holds (--reuse-models) into place, as the video
    model's are: verified against the pinned files, hard-linked where the disk allows, else copied; the source is never
    changed. What is not found there is downloaded afterwards. Returns the bytes brought in."""
    from .image_gen import image_pack
    from .local_models import can_link, import_file, key, scan
    model_root = Path(model_root)
    needed = [row for row in image_pack.rows(group=group) if not os.path.lexists(image_pack.target(row, model_root))]
    if not library or not needed:
        return 0
    found = scan(library, needed)['matches']
    brought = 0
    for row in needed:
        record = found.get(key(row))
        if not record:
            continue
        path = image_pack.target(row, model_root)
        path.parent.mkdir(parents=True, exist_ok=True)
        record['method'] = 'hardlink' if not copy and can_link(record['source'], path.parent) else 'copy'
        import_file(row, path, record)
        brought += row['bytes']
    return brought


def image_left(model_root, group):
    """Bytes of the image model still to download: the files not yet in place at their full size (reused or downloaded before)."""
    from .image_gen import image_pack
    left = 0
    for row in image_pack.rows(group=group):
        try:
            if image_pack.target(row, model_root).stat().st_size == row['bytes']:
                continue
        except OSError:
            pass
        left += row['bytes']
    return left


def install_image_model(engine_root, model_root, *, choice=None, library=None, copy=False):
    """The optional image model, after the video installation is complete; its failure never fails setup.
    choice: 'h3' or 'qwen' (--image-choice), else the image model this option always installed (Qwen-Image);
    library: an existing model library (--reuse-models) whose files are used instead of downloading them."""
    from .image_gen import image_pack
    group = image_pack.first_group(choice) if choice else 'image'
    if library:
        try:
            brought = reuse_image_model(model_root, group, library, copy=copy)
        except (OSError, ValueError) as error:
            brought = 0
            print('The image model files in %s could not be used (%s); downloading them.' % (library, str(error).strip() or type(error).__name__), flush=True)
        if brought:
            print('Image model: %.1f GiB taken from %s.' % (brought / 2**30, library), flush=True)
    last = [-1]
    def progress(value):
        total, done = value.get('total') or 0, value.get('done') or 0
        if total and done * 100 // total != last[0]:
            last[0] = done * 100 // total
            print('Image model: %d%%' % last[0], flush=True)
    print('Downloading the image model (%.1f GiB)…' % (image_left(model_root, group) / 2**30), flush=True)
    try:
        image_pack.install(Path(model_root), progress, engine_root=Path(engine_root), group=group)
    except image_pack.PackError as error:
        from .failure_details import image_pack_failure
        from .known_reasons import exception_name
        name = exception_name(error)
        reason = image_pack_failure(error.reason, stage='download', error=name)['detail']
        print('The image model was not downloaded: %s The video model is ready; download the image model later from '
              'the launcher.' % reason, file=sys.stderr)
        # The sentence does not carry the error's name; on a command line this is the only place that has it.
        if error.reason == 'failed' and name:
            print('Error: %s' % name, file=sys.stderr)
    except (OSError, ValueError, RuntimeError) as error:
        print('The image model was not downloaded: %s The video model is ready; download the image model later from '
              'the launcher.' % (str(error).strip() or type(error).__name__), file=sys.stderr)
    else:
        print('Image model ready.')


def report_hint():
    """How to report a failed command-line setup: the report command and where to send it."""
    from .launcher_issue import ISSUE_FORM
    entry = '.\\freevideo.ps1 diagnose' if platform.system() == 'Windows' else './freevideo diagnose'
    return ('To report it: run %s and attach the ZIP it saves to a new issue at %s\n'
            '如需报告：请运行 %s，并将生成的 ZIP 附在 %s 的新问题中。' % (entry, ISSUE_FORM, entry, ISSUE_FORM))


def run_main(argv, shown, waited=None, rounds=0):
    """`waited`: (ui, deadline, the engine before the wait, the accepted plan) when the installation starts over after
    it waited for another one. `rounds`: how often this one stopped for want of memory and goes on."""
    ui, wait_until, before, accepted_plan = waited or (None, None, None, None)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(os.environ.get('FREEVIDEO_HOME', DEFAULT_ROOT)))
    parser.add_argument('--gpu', help='Physical nvidia-smi index or full GPU UUID')
    parser.add_argument('--environment', choices=('unified', 'dual'),
                        help='New installs default to unified; updates retain their saved layout. Existing environments are kept when switching.')
    parser.add_argument('--models', type=Path, help='Reuse/download official model files in this directory')
    parser.add_argument('--sampling-caches', action=argparse.BooleanOptionalAction, default=None,
                        help='Install every quality level in advance (default for new installations; existing ones keep '
                             'their choice). The default 8 + 3 refinement tables are always installed.')
    parser.add_argument('--only', choices=('all', 'image', 'engine', 'shared'), default='all',
                        help='image: install only an image model, without the video model; the video model can be added later. '
                             'engine: install the engine only (packages, runtime, GPU kernel checks), no model files at all (the text encoder included); models are added afterwards. '
                             'shared: what every video needs beside a model (text encoder, decoders, upscaler), for a model that was installed beside')
    parser.add_argument('--image-choice', choices=('h3', 'qwen'),
                        help='with --only image or --image-model: MiniMax H3 Image or Qwen-Image 2.1 (--image-model '
                             'without it: Qwen-Image 2.1)')
    parser.add_argument('--image-model', action='store_true',
                        help='After setup, also install the optional image generation model (about 16 GiB), from '
                             '--reuse-models where that library holds it, else downloaded. A failure here does not fail '
                             'setup; the launcher can download it later')
    parser.add_argument('--prepared-format', choices=('auto', 'int8', 'fp8'), default='auto',
                        help='auto: an installation keeps its recorded format and new installations use int8 on GeForce '
                             'and Ampere cards, FP8 elsewhere. int8/fp8 switch explicitly; files of the other format are kept')
    parser.add_argument('--prefetch-only', action='store_true',
                        help='With --prepared-format: download and verify that model beside the installed one, which stays '
                             'in use. No other setup step runs and machine.json is unchanged')
    parser.add_argument('--model-source', choices=('prepared', 'source'), default='prepared',
                        help='Default: download the tested slim model matching the GPU format. source: explicitly download original weights and convert locally')
    parser.add_argument('--encoder-models', type=Path, help='Directory containing text_encoders/')
    parser.add_argument('--reuse-models', type=Path, help='Scan an existing model library, verify content against the tested version and import matching files; only missing models are downloaded')
    parser.add_argument('--reuse-models-manifest', type=Path, help='Versioned JSON containing model library roots, including ComfyUI extra model paths')
    parser.add_argument('--copy-existing-models', action='store_true', help='Copy verified local models instead of using same-disk hardlinks; source files are kept')
    parser.add_argument('--allow-model-restart', action='store_true', help='Permit a fresh download when an incomplete model cannot resume; retains old data and may use extra download/disk space')
    cache_options = parser.add_mutually_exclusive_group()
    cache_options.add_argument('--cache', type=Path, help='Verify and reuse an existing FP8 cache')
    cache_options.add_argument('--rebuild-cache', action='store_true', help='Recreate FP8 from the tested source weights, downloading missing sources; preserve failed caches')
    parser.add_argument('--storage', choices=('compact', 'retain'), help='Default compact: stream FP8 and remove installer-owned conversion sources after verification; retain keeps sources for re-quantization')
    parser.add_argument('--verify', choices=('auto', 'full'), default='auto', help='auto reuses unchanged model receipts; full rereads every required tensor')
    parser.add_argument('--wheel-cache', type=Path, help='Reusable local Sage2 wheel cache, keyed by architecture and ABI')
    parser.add_argument('--rebuild-sage', action='store_true', help='Measure a fresh source build, retaining previous build artifacts')
    parser.add_argument('--vram-gib', type=float, help='Save an explicit nominal VRAM cap; default uses detected resources')
    parser.add_argument('--ram-gib', type=float, help='Save an explicit nominal RAM cap; default uses detected resources')
    resources = parser.add_mutually_exclusive_group()
    resources.add_argument('--keep-resource-limits', action='store_true', help='Reuse saved VRAM/RAM caps on update or retry; explicit capacity options override them')
    resources.add_argument('--auto-resources', action='store_true', help='Compatibility alias for the default: detect resources without reusing saved capacity caps')
    parser.add_argument('--network', choices=('auto', 'official'), default='auto', help='Auto: rank sources; official: original upstream sources only. Compare configured proxy and temporary direct routes')
    parser.add_argument('--network-timeout', type=float, default=5, help='Per-connection/probe timeout in seconds (1–30); stalled transfers retry other sources')
    parser.add_argument('--model-downloader', choices=['auto', 'xet'], default='auto',
                        help='xet: require official HF Xet for large weights; no ModelScope/HTTP fallback. Small configs use HTTP; existing files/partials retained')
    parser.add_argument('--plan', '--check', action='store_true', help='Read-only preflight with small network samples; no installation files are written')
    parser.add_argument('--download-list', action='store_true', help='Verify existing managed files while planning a third-party download list')
    parser.add_argument('--json', action='store_true', help='Print preflight as JSON')
    parser.add_argument('--plain', action='store_true', help='Disable live terminal rendering; append readable log lines')
    parser.add_argument('--verbose', action='store_true', help='Show full setup details, license links and per-step log paths')
    parser.add_argument('--no-color', action='store_true', help='Disable colors (also respects NO_COLOR)')
    parser.add_argument('--hardware-json', type=Path, help='Offline inventory fixture, only with --plan')
    parser.add_argument('--yes', action='store_true')
    parser.add_argument('--accept-model-license', action='store_true')
    parser.add_argument('--no-launch', action='store_true',
                        help='Linux: finish after the engine instead of opening FreeVideo')
    parser.add_argument('--approved-plan', type=Path, help='GUI confirmation receipt; changed paths, models or larger disk/download requirements require a new review')
    args = parser.parse_args(argv)
    if not 1 <= args.network_timeout <= 30:
        parser.error('--network-timeout must be between 1 and 30 seconds')
    if args.hardware_json and not args.plan:
        parser.error('--hardware-json is only permitted with --plan')
    if args.json and not args.plan:
        parser.error('--json requires --plan')
    if args.auto_resources and (args.vram_gib is not None or args.ram_gib is not None):
        parser.error('--auto-resources cannot be combined with --vram-gib or --ram-gib')
    if args.copy_existing_models and not (args.reuse_models or args.reuse_models_manifest):
        parser.error('--copy-existing-models requires --reuse-models or --reuse-models-manifest')
    if args.prefetch_only and args.prepared_format == 'auto' and args.approved_plan is None:
        parser.error('--prefetch-only needs --prepared-format int8 or fp8, or a reviewed plan')
    if ui is None:
        ui = TerminalUI(platform.system() + ' setup', plain=args.plain, no_color=args.no_color,
                        verbose=args.verbose, show_location=args.verbose)
        shown.append(ui)
    if before is None:
        before = {} if args.plan else installed_release(args.root)
    try:
        from .local_models import progress_output
        if platform.system() == 'Windows' and not args.plan:
            from .curl_windows import ensure_or_none
            def curl_progress(message):
                print(json.dumps(message), flush=True)
            curl = ensure_or_none(args.root, progress=curl_progress)
            if curl:
                os.environ['FREEVIDEO_CURL'] = execution_paths.execution_path(curl)
        value = plan(args, local_progress=progress_output if os.environ.get('FREEVIDEO_UI_EVENTS') == '1' or not args.json else None,
                     stage=None if args.plan else lambda *step: prepare_step(ui, *step))
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
        prepare_end(ui, False)
        from .model_guidance import DownloadListError
        if isinstance(error, DownloadListError):
            print('Download list error: ' + error.key, file=sys.stderr)
        print('Preflight failed: ' + (error.original_error if isinstance(error, DownloadListError) else str(error)),
              file=sys.stderr)
        return 1
    print(json.dumps(value, indent=2)) if args.json else display(value, ui, verbose=args.verbose)
    if args.plan:
        return 1 if value['errors'] else 0
    if value['errors']:
        prepare_end(ui, False)
        return 1
    try:
        # The other installation put everything in place: what is recorded differs from the accepted plan, but nothing
        # more is downloaded, so the acceptance stands.
        # One that goes on after it ran out of memory was accepted in this very run, here or on the command line.
        accepted = (waited and (rounds or args.yes and args.accept_model_license) and same_choices(value, accepted_plan, bool(rounds))
                    ) or confirmed(args, value, ui=ui)
    except KeyboardInterrupt:
        prepare_end(ui, False)
        print('\nCancelled. No engine or model installation was started.')
        return 130
    except ValueError as error:
        prepare_end(ui, False)
        print(str(error), file=sys.stderr)
        return 1
    if not accepted:
        prepare_end(ui, False)
        print('Cancelled. No engine or model installation was started.')
        return 0
    if args.prefetch_only:
        prepare_end(ui)
        return run_prefetch(value, ui)
    try:
        installer_class = Installer
        if value.get('device_backend') == 'mps':
            from .macos_setup import Installer as installer_class
        installer = installer_class(dict(value, engine_before=before), ui)
    except BlockingIOError as error:
        wait_until = wait_until or time.monotonic() + INSTALL_WAIT_SECONDS
        try:
            free = wait_for_installation(error, ui, wait_until)
        except KeyboardInterrupt:
            prepare_end(ui, False)
            print('\nCancelled. No engine or model installation was started.')
            return 130
        if free and not updated_meanwhile(value['root'], before):
            # The plan is made again: what the other installation downloaded or installed is found in place.
            return run_main(argv, shown, (ui, wait_until, before, accepted_plan or value), rounds)
        return installation_busy(value['root'], ui)
    except (OSError, ValueError) as error:
        prepare_end(ui, False)
        print('Setup could not start: %s\nCheck that the installation folder exists, is writable and has free space, '
              'then run the same command again.\n%s' % (str(error).strip() or type(error).__name__, report_hint()),
              file=sys.stderr)
        return 1
    # Registered after Python's own handler, so it sees the event first: a sign-out or shutdown is then told apart from a stop.
    # It exists before the signal handler below, which reads it.
    console_event, stop_recording = processes.console_event_recorder()
    def interrupted(signum, frame):
        raise KeyboardInterrupt(processes.interruption_message(signum, console_event()))
    previous = processes.termination_handler(interrupted)
    short = None        # what the memory was when it ran out, where setup goes on by itself
    try:
        ui.start(installer.run_dir)
        installer.start_monitor()
        if value.get('device_backend') == 'mps':
            prepare_end(ui)  # The Mac installer does not schedule through execute() above.
        installer.execute()
        installer.state['status'] = 'complete'
    except BaseException as error:
        installer.state.update(status='failed', error='%s: %s' % (type(error).__name__, error))
        installer.state['former_kept'] = installer.keep_former()
        if console_event() is not None:
            installer.state['console_event'] = console_event()
        prepare_end(ui, False)
        if not isinstance(error, KeyboardInterrupt) and rounds < SETUP_MEMORY_ROUNDS:
            short = installer.state.get('installation_guard')
        if short is None:
            ui.phase('Setup interrupted' if isinstance(error, KeyboardInterrupt) else 'Setup failed', ui.done, ui.total)
    finally:
        try:
            installer.stop_compiling()
            installer.monitor_stop.set()
            if installer.monitor_thread:
                installer.monitor_thread.join(timeout=5)
            installer.state['wall_seconds'] = time.monotonic() - installer.started
            save(installer.run_dir / 'status.json', installer.state)
        except OSError as error:
            installer.state.update(status='failed', error='Could not save final setup status: ' + repr(error))
        finally:
            stop_recording()
            processes.restore_handlers(previous)
            installer.locks.close()
            ui.close()
    if short is not None and installer.state['status'] == 'failed':
        now = installed_release(value['root'])
        try:
            again = wait_for_memory(ui, short, installer.state.get('memory_at_start_bytes'))
        except KeyboardInterrupt:
            print('\nSetup interrupted. Downloaded files are kept; run the same command again to go on.')
            return 130
        if again and not updated_meanwhile(value['root'], now):
            # The plan is made again: what is downloaded and installed by now is found in place.
            return run_main(argv, shown, (None, None, before, accepted_plan or value), rounds + 1)
        ui.phase('Setup failed', ui.done, ui.total)
    if installer.state['status'] == 'complete':
        if args.verbose:
            print('Configuration: %s' % (installer.root / 'machine.json'))
        if args.image_model and platform.system() != 'Darwin':
            install_image_model(installer.root, value['model_dir'], choice=args.image_choice, library=args.reuse_models,
                                copy=bool(args.copy_existing_models))
        from .comfy_service import after_setup, continues_after_setup
        if continues_after_setup(no_launch=args.no_launch, approved_plan=args.approved_plan):
            print('\nSetup complete.')
            return after_setup(installer.root)
        entry = '.\\test.ps1' if platform.system() == 'Windows' else './test.sh'
        print('\nSetup complete. Next: %s --root "%s"' % (entry, installer.root))
        return 0
    ui.event('failure', error=installer.state.get('resource_guard') or installer.state['error'])
    print('\nSetup failed: %s\nAll files retained. Logs: %s\nRerun the same setup command to resume.\n%s' %
          (installer.state.get('resource_guard') or installer.state['error'], installer.run_dir, report_hint()),
          file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
