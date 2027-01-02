"""Execution receipts for automatic backend selection, without importing CUDA."""
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import re
import sys

from .tiers import RETIRED_ATTENTION
from .hardware import installed_backends
from .installed_packages import read_once
from .paths import INSTALL_UNREADABLE, data_root, model_code_listed, model_code_readable
from .triton_compat import temp_root

PACKAGES = ('torch', 'triton', 'triton-windows', 'diffusers', 'sageattention')
# Receipts written before two backends were taken out still name their packages; a recorded failure of another kernel still counts.
RETIRED_PACKAGES = ('flash-attn', 'flash-attn-4')
COMPUTE_FILES = ('attention.py', 'backends/__init__.py', 'backends/base.py', 'backends/cuda.py',
                 'backends/cuda_attention.py', 'probe.py', 'fp8_gemm.py', 'fp8_ops.py', 'int8_ops.py', 'weight_only.py',
                 'kernel_capabilities.py', 'doctor.py', 'triton_compat.py', 'runtime.py',
                 'head_chunk.py', 'blocks.py', 'packing.py', 'dependencies.json')


@read_once
def package_versions():
    result = {}
    for name in PACKAGES:
        try:
            result[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            result[name] = None
    for distribution in importlib.metadata.distributions():
        name = (distribution.metadata.get('Name') or '').lower().replace('_', '-')
        if name.startswith(('nvidia-', 'cuda-')):
            result[name] = distribution.version
    return result


def identity(hardware, versions=None):
    package = Path(__file__).parent
    return dict(schema_version=1,
                hardware={k: v for k, v in hardware.to_dict().items() if k in (
                    'gpu_name', 'capability', 'vram_total', 'system', 'torch_version',
                    'cuda_version', 'gpu_uuid', 'driver_version')},
                python=str(Path(sys.executable).resolve()),
                packages=versions if versions is not None else package_versions(),
                source_sha256={name: hashlib.sha256((package / name).read_bytes()).hexdigest()
                               for name in COMPUTE_FILES})


def receipt_path():
    return data_root() / 'kernel-capabilities.json'


def view_root(environ=None):
    """The short folder this process runs the installation from; None from the installation's own."""
    from . import launch_view
    view = launch_view.current(environ) or launch_view.current()
    return str(view.root) if view is not None and view.used else None


LINEAR_PROBES = ('linear', 'linear-int8')


def app_start(environ=None):
    """Which start of the app this process works for: the app process that started it in the background, else itself."""
    from .precompile import OWNER_ENV
    from .processes import started_at
    owner = (os.environ if environ is None else environ).get(OWNER_ENV) or ''
    pid = int(owner) if owner.isdecimal() else os.getpid()
    return '%d:%s' % (pid, started_at(pid))


# How a traceback ends when a module or one of its libraries could not be loaded: Python's own errors, the
# OSError of a library loaded by its path (ctypes, PyTorch; a PermissionError where another program has it), and the model
# code's own folders missing (paths.add_vdn).
_LAST_ERROR = re.compile(r'^(?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*(?:Error|Exception|Interrupt)\b.*$', re.MULTILINE)
_IMPORT_ERROR = re.compile(r'(?:ModuleNotFoundError|ImportError)\b|(?:OS|Permission|FileNotFound)Error: .*(?:Error loading "|WinError 126\b|'
                           r'cannot open shared object file)|RuntimeError: (?:(?:VDN|Patched Diffusers) dependency is missing|'
                           + INSTALL_UNREADABLE + ')')


NO_RESULT = 'Kernel probe produced no valid result'         # doctor.py, for a check that ended before it could say anything itself


def import_failed(row):
    """A check that ended before any kernel ran, because an import or a library load failed."""
    errors = _LAST_ERROR.findall(row.get('stderr_tail') or '') if row.get('status') != 'complete' else ()
    return bool(errors) and _IMPORT_ERROR.match(errors[-1]) is not None


def ended_loading(row):
    """A check that ended while Python or a library was still being loaded. probe.py says itself how a check ended, except where its
    own imports did not get through."""
    return import_failed(row) or (row.get('status') != 'complete' and row.get('error') == NO_RESULT
                                  and 'Traceback (most recent call last)' in (row.get('stderr_tail') or ''))


def file_held(row):
    """A check that ended because another program had one of its files open, which is often over in seconds."""
    from .failure_details import file_in_use
    errors = _LAST_ERROR.findall(row.get('stderr_tail') or '') if ended_loading(row) else ()
    return bool(errors) and file_in_use(errors[-1])


def _may_be_over(row):
    """A check that ended for what another program had at that moment: a file, or the memory of the card or the computer."""
    said = (_LAST_ERROR.findall(row.get('stderr_tail') or '') or [''])[-1].lower() if ended_loading(row) else ''
    return file_held(row) or _ended(row, FULL) or any(words in said for words in FULL)


def _folder_refused(row):
    """A check that ended because a folder of the installation could not be read (paths.INSTALL_UNREADABLE)."""
    return row.get('status') != 'complete' and INSTALL_UNREADABLE in '%s\n%s' % (row.get('error'), row.get('stderr_tail'))


def needs_recheck(receipt, environ=None, asked=True):
    """Retry failed checks once after changing the installation or temporary view, and once per start of the app
    when they failed only because something could not be imported (the files may be there now) or were undecided;
    in the same start too when a folder kept them out that can be read now (the person allowed the repair), and, where someone
    asked for a video (`asked`), when another program had a file or the memory they needed: it may have let go since."""
    rows = receipt['kernel_probes']
    if readiness(rows)['ready']:
        return False
    if receipt.get('view_root') != view_root(environ) or receipt.get('temp_root') != temp_root(environ):
        return True
    if asked and readiness([dict(row, status='complete') if _may_be_over(row) else row for row in rows])['ready']:
        return True
    return (readiness([dict(row, status='complete') if import_failed(row) or undecided(row) else row for row in rows])['ready']
            and (receipt.get('app_start') != app_start(environ) or any(map(_folder_refused, rows)) and model_code_readable()))


def readiness(rows):
    passed = {row['backend'] for row in rows if row.get('status') == 'complete'}
    attention = sorted(passed - set(LINEAR_PROBES))
    # Only without the modules built on this computer, which Windows refused (doctor.on_the_compatible_route): the int8 model
    # runs so, the FP8 model does not.
    compatible = 'linear' not in passed and any(row.get('route') == 'compatible' and row['backend'] == 'linear-int8' and
                                                row.get('status') == 'complete' for row in rows)
    return dict(ready=('linear' in passed or compatible) and bool(attention), usable_attention_backends=attention,
                int8_ready='linear-int8' in passed, **({'compatible_only': True} if compatible else {}),
                failed_optional_backends=[row['backend'] for row in rows
                                          if row.get('status') != 'complete' and row['backend'] != 'linear'])


# A check that ended this way may say nothing about the kernel, and is repeated. One of these used to leave the kernel
# out until the next version or driver.
FULL = ('out of memory', 'winerror 1455', 'paging file is too small')   # another program had the card or the memory
LATE = ('kernel probe exceeded',)                                       # a busy card, or a kernel that hangs
NO_ANSWER = ('produced no valid result', 'could not start kernel probe')   # most often the kernel ended the process
CHECKS_AT_MOST = 4   # in a row, of one version on one card and driver, while a check stays undecided


def _ended(row, words):
    return row.get('status') != 'complete' and any(word in str(row.get('error')).lower() for word in words)


def undecided(row):
    return _ended(row, FULL + LATE + NO_ANSWER)


def stands(row, receipt):
    """Whether a kernel that passed on this architecture with these packages stays in use after this check: yes when
    memory ran out, for a few checks when time did, never when the check gave no answer (it may end a video too)."""
    if row.get('passed_before') is not True:
        return False
    count = receipt.get('checks', 1)
    return _ended(row, FULL) or _ended(row, LATE) and type(count) is int and count < CHECKS_AT_MOST


def repeat_when_idle(receipt, environ=None):
    """Whether the background repeats the checks: needs_recheck, or, once per start of the app and a few times in all,
    a kernel left out by an undecided check, or one that used to pass."""
    count = receipt.get('checks', 1)
    return needs_recheck(receipt, environ, asked=False) or (
        type(count) is int and count < CHECKS_AT_MOST and receipt.get('app_start') != app_start(environ) and _open(receipt))


def _open(receipt):
    """Whether these checks left a kernel of this card open: undecided, or failing now although it used to pass."""
    return any((undecided(row) or row.get('status') != 'complete' and row.get('passed_before') is True)
               and (row['backend'] != 'sage2' or tuple(receipt['identity']['hardware']['capability']) in SAGE2_CAPABILITIES)
               for row in receipt['kernel_probes'])


def with_previous(result, discovered):
    """Note in a new receipt what the saved one knows: which kernels were in use, and how many checks in a row left one open
    (checks that ended clearly do not count: a repair or a check by hand would use up the few a later one may need)."""
    saved = _saved_receipt()
    try:
        expected = json.loads(json.dumps(result['identity']))
        if saved is None or not _comparable(saved, expected, discovered):
            return result
        passed = {row['backend'] for row in saved['kernel_probes'] if row.get('status') == 'complete' or stands(row, saved)}
        for row in result['kernel_probes']:
            if row['status'] != 'complete' and row['backend'] in passed:
                row['passed_before'] = True
        if saved['identity'] == expected and _open(saved):
            result['checks'] = int(saved.get('checks', 1)) + 1
    except (KeyError, TypeError, ValueError, AttributeError):
        pass
    return result


def _comparable(saved, expected, discovered):
    """The same architecture and packages: only the card, the driver or FreeVideo's own files may differ."""
    identity = saved['identity']
    return (all(identity['hardware'][key] == expected['hardware'][key] for key in ('system', 'capability', 'torch_version', 'cuda_version'))
            and {k: v for k, v in identity['packages'].items() if k not in RETIRED_PACKAGES} == expected['packages']
            and set(saved['installed_attention_packages']) - set(RETIRED_ATTENTION) == set(discovered))


def _saved_receipt():
    try:
        receipt = json.loads(receipt_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return receipt if isinstance(receipt, dict) else None


def _expected_identity(hardware):
    # Normalize tuples exactly as on disk.
    return json.loads(json.dumps(identity(hardware)))


def _matching(receipt, expected, discovered):
    try:
        if receipt['identity'] != expected or set(receipt['installed_attention_packages']) != discovered:
            return None
        if (not isinstance(receipt.get('kernel_probes'), list)
                or not discovered | {'linear'} <= {row.get('backend') for row in receipt['kernel_probes'] if isinstance(row, dict)}
                   <= discovered | set(LINEAR_PROBES)
                or len(receipt['kernel_probes']) != len({row.get('backend') for row in receipt['kernel_probes'] if isinstance(row, dict)})
                or any(not isinstance(row, dict) or row.get('status') not in ('complete', 'error')
                       for row in receipt['kernel_probes'])):
            return None
    except (KeyError, TypeError):
        return None
    return receipt


def matching_receipt(hardware, discovered=None):
    """The saved kernel checks when they still match this GPU, driver and packages; else None."""
    discovered = set(installed_backends() if discovered is None else discovered)
    receipt = _saved_receipt()
    return None if receipt is None else _matching(receipt, _expected_identity(hardware), discovered)


# Compute capabilities SageAttention 2.x has kernels for (its sageattn dispatch);
# on any other GPU its first call raises "Unsupported CUDA architecture".
SAGE2_CAPABILITIES = frozenset({(8, 0), (8, 6), (8, 9), (9, 0), (12, 0), (12, 1)})


def added_unchecked(receipt, backend='sage2'):
    """Whether the saved checks are from before this backend's package was there: they say nothing about it."""
    listed = receipt.get('installed_attention_packages') if isinstance(receipt, dict) else None
    return isinstance(listed, list) and bool(listed) and backend not in listed


def withheld_without_receipt(hardware, discovered, receipt=None, expected=None):
    """Installed backends known not to run here although this GPU has no matching checks.

    Planning without a matching receipt offers what is installed, so the first
    request after a driver or FreeVideo update, or on another card in the same
    machine, keeps the backend its checks chose before. Two kinds of backend
    are left out: one whose package has no kernels for this compute capability,
    and one whose last check failed on the same architecture with the same
    packages (only the card, driver or FreeVideo's own files differ). A check
    that only ran out of memory, or out of time where the kernel passed before
    (``stands``), or that ended at an import before any kernel ran, is no such failure. Returns {backend: reason}.
    """
    withheld = {}
    capability = tuple(hardware.capability) if isinstance(hardware.capability, (tuple, list)) else None
    if 'sage2' in discovered and capability not in SAGE2_CAPABILITIES:
        withheld['sage2'] = 'no SageAttention 2 kernels for compute capability %s' % (
            '.'.join(map(str, capability)) if capability else 'unknown')
    try:
        if _comparable(receipt, _expected_identity(hardware) if expected is None else expected, discovered):
            for row in receipt['kernel_probes']:
                if (isinstance(row, dict) and row.get('status') == 'error' and row.get('backend') in discovered
                        and not stands(row, receipt) and not _ended(row, FULL) and not import_failed(row)):
                    withheld.setdefault(row['backend'], 'failed its last check on this architecture with these packages')
    except (KeyError, TypeError, AttributeError):
        pass
    return withheld


def available_backends(hardware, *, discovered=None, probe_missing=True, evidence=None, lease=None):
    """The attention backends checked here (_checked_backends); on a computer that refuses modules built on it
    (local_build), only those that ship inside PyTorch, whatever their probes said before the refusal."""
    found = _checked_backends(hardware, discovered=discovered, probe_missing=probe_missing, evidence=evidence, lease=lease)
    from .local_build import PORTABLE_ATTENTION, refused
    if not refused():
        return found
    if evidence is not None:
        evidence['local_build_refused'] = sorted(set(found) - PORTABLE_ATTENTION)
    return set(found) & PORTABLE_ATTENTION


def _checked_backends(hardware, *, discovered=None, probe_missing=True, evidence=None, lease=None):
    """Reuse matching checks; re-probe after a GPU, driver or package/code change.

    Read-only planning may opt out of probing; it then offers the installed
    backends except those known not to run here (``withheld_without_receipt``).
    Execution callers never turn an unavailable requested backend into another
    backend or a math SDPA kernel. ``evidence``, a dict, receives which checks
    the answer rests on. ``lease``: the GPU-work lease descriptor a caller already holds, for the probes.
    """
    discovered = set(installed_backends() if discovered is None else discovered)
    saved = _saved_receipt()
    expected = _expected_identity(hardware) if saved is not None else None
    added = {}
    if not probe_missing and hardware.system == 'Windows' and 'sage2' in discovered and added_unchecked(saved):
        # Put in beside the running installation (sage_repair): until its own check is there the videos stay with what
        # they used, and what the saved checks say of the other kernels still counts.
        added['sage2'] = 'installed after the last kernel checks and not checked yet'
        discovered.discard('sage2')
        before = ((saved.get('identity') or {}).get('packages') or {}).get('sageattention')
        expected['packages'] = dict(expected['packages'], sageattention=before)
    receipt = None if saved is None else _matching(saved, expected, discovered)
    if receipt is not None and probe_missing and needs_recheck(receipt):
        # They failed while the installation ran from another folder, and compilers take some
        # paths only as that folder spells them, or on an import or a full card at an earlier start.
        # What passed is kept wherever it ran from.
        receipt = None
    if receipt is None:
        if not probe_missing:
            withheld = withheld_without_receipt(hardware, discovered, saved, expected)
            offered = discovered - set(withheld)
            withheld.update(added)
            if evidence is not None:
                evidence.update(kernel_receipt='unmatched' if saved is not None else 'missing', withheld=withheld)
            return offered
        model_code_listed()     # a folder that is refused is said, with its repair, and no check is spent on it
        from .doctor import doctor
        receipt = doctor(probe=True, hardware=hardware, backends=discovered, lease=lease)
    checked = readiness([dict(row, status='complete') if stands(row, receipt) else row for row in receipt['kernel_probes']])
    if not checked['ready']:
        model_code_listed()     # what kept them out, when it still does
        raise RuntimeError('GPU kernel checks did not find a working linear and attention path. '
                           'Run freevideo doctor --probe; details: ' + str(receipt_path()))
    if evidence is not None:
        evidence.update(kernel_receipt='matching', withheld=added)
    return discovered.intersection(checked['usable_attention_backends'])


def asked_again(hardware, evidence=None, lease=None):
    """The backends of new checks, for a request the saved ones would stop although what kept them out may be over (needs_recheck).
    None when they stand, fail again, or another request has the card: then what is saved says why."""
    receipt = matching_receipt(hardware)
    if receipt is None or not needs_recheck(receipt):
        return None
    try:
        return available_backends(hardware, evidence=evidence, lease=lease)
    except (RuntimeError, BlockingIOError):
        return None


def fp8_implementation(system, scale_granularity, requested='auto'):
    if requested not in ('auto', 'torch', 'scaled-mm-epilogue'):
        raise ValueError('Unknown FP8 GEMM implementation: ' + requested)
    if requested == 'scaled-mm-epilogue' and scale_granularity != 'rowwise':
        raise ValueError('The FP8 compatibility implementation is only for rowwise caches; use native Torch for tensorwise scales')
    if requested != 'auto':
        return requested
    return 'scaled-mm-epilogue' if system == 'Windows' and scale_granularity == 'rowwise' else 'torch'
