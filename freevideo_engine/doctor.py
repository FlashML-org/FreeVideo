"""Readiness checks with an isolated CUDA detector."""
import json
import os
import subprocess
import time
from contextlib import nullcontext
from .hardware import detect, installed_backends
from .log_tail import tail as log_tail
from .paths import vdn_root, base_path, checkpoint_path
from .locking import LOCK_ENV, runtime_lock
from .kernel_capabilities import (NO_RESULT, app_start, ended_loading, file_held, identity, package_versions, readiness,
                                  receipt_path, temp_root, view_root, with_previous)
from .monitoring import save
from . import processes, subprocess_output


def missing_required_paths(result, *, video_models=True):
    """Names of required directories that do not exist; an image-only installation has no video model to check."""
    skipped = () if video_models else ('base', 'checkpoint')
    return [k for k, row in result['paths'].items() if k not in skipped and not row['exists']]


# A kernel check that does not finish is run again with a longer wait: on a card another program is using
# (a game, a browser, another AI tool compiling its own kernels) the same check takes several times longer, and
# the cache it filled makes the next attempt shorter. Only a check that never finishes fails the step.
PROBE_TIMEOUTS = (180, 420, 600)


def run_probe(command, env, descriptor, timeouts=PROBE_TIMEOUTS):
    """The finished child process; the last ``subprocess.TimeoutExpired`` (with ``attempts``) when no attempt finished."""
    for attempt, wait in enumerate(timeouts, 1):
        try:
            return subprocess_output.run_python(command, capture_output=True, timeout=wait, env=env,
                                                pass_fds=(descriptor,), runner=processes.run)
        except subprocess.TimeoutExpired as error:
            error.attempts, error.waited = attempt, sum(timeouts[:attempt])
            if attempt == len(timeouts):
                raise


LOAD_AGAIN_AFTER = 2        # seconds; what kept a file from being loaded is often over by then
HELD_AGAIN_AFTER = (4, 8)   # and then, while another program still has the file open


def check(backend, env, descriptor, patient=True):
    """One kernel check in a process of its own, as a row of the receipt. One that ended while Python or a library was still being
    loaded has said nothing about the graphics card: it runs once more, and a few times more while another program has a file of it open
    (`patient`: not where a check before this one already waited for that in vain). A kernel that ran and failed does not."""
    row = _check(backend, env, descriptor)
    if not _ended_loading(row):
        return row
    for loads, wait in enumerate((LOAD_AGAIN_AFTER, *(HELD_AGAIN_AFTER if patient else ())), 2):
        if loads > 2 and not file_held(row):
            break
        time.sleep(wait)
        row = dict(_check(backend, env, descriptor), loads=loads)
    return row


def _ended_loading(row):
    from .local_build import refusal
    if not ended_loading(row) or refusal('%s\n%s' % (row.get('error'), row.get('stderr_tail'))):
        return False            # refused by Windows: on_the_compatible_route() has the answer to that
    return True


def _check(backend, env, descriptor):
    # The check finds this source itself (through the launch view, as compilers need): ComfyUI
    # loads the engine by file location and starts without PYTHONPATH.
    command = processes.module_command('freevideo_engine.probe', backend)
    try:
        child = run_probe(command, env, descriptor)
        try:
            row = json.loads(child.stdout.strip().splitlines()[-1])
            if not isinstance(row, dict) or row.get('backend') != backend:
                raise ValueError('Malformed kernel probe result')
        except (ValueError, IndexError):
            row = {'backend': backend, 'status': 'error', 'error': NO_RESULT}
        if child.returncode or row.get('status') != 'complete':
            row.update(status='error', returncode=child.returncode,
                       stdout_tail=log_tail(child.stdout, 4000), stderr_tail=log_tail(child.stderr, 8000))
        elif child.stderr:
            row['warnings'] = log_tail(child.stderr, 8000)
    except subprocess.TimeoutExpired as error:
        def tail(value):
            return log_tail(subprocess_output.decode_output(value, 'utf-8') or '', 8000)
        row = {'backend': backend, 'status': 'error', 'attempts': error.attempts,
               'error': f'Kernel probe exceeded {error.waited} seconds in {error.attempts} attempts',
               'stdout_tail': tail(error.stdout), 'stderr_tail': tail(error.stderr)}
    except OSError as error:
        row = {'backend': backend, 'status': 'error', 'error': 'Could not start kernel probe: ' + str(error)}
    return row


def on_the_compatible_route(rows, env, descriptor):
    """Windows refused a module built on this computer (Smart App Control): videos run there without such modules
    (local_build), so the checks that failed run once more on that route, and it is kept for the videos."""
    from . import local_build
    refused = next((row['error'] for row in rows if row.get('status') != 'complete' and local_build.refusal(row.get('error'))), None)
    if refused is None:
        return
    env = dict(env, **{local_build.ENV: '1'})
    for index, row in enumerate(rows):
        if row.get('status') != 'complete' and (row['backend'] == 'linear-int8' or row['backend'] in local_build.PORTABLE_ATTENTION):
            again = check(row['backend'], env, descriptor)
            if again.get('status') == 'complete':
                rows[index] = row = again
        # The check says itself which route it took (probe.py): where the refusal is known, that route from the start.
        if row.get('route') == 'compatible':
            row['refused'] = refused
    if readiness(rows)['ready']:
        local_build.record(refused)


def doctor(*, probe=False, hardware=None, backends=None, progress=None, lease=None):
    """``lease``: the descriptor of the GPU-work lease a caller already holds; the probes run under it
    instead of taking the lease again, which the caller's own hold would refuse."""
    if progress is None and os.environ.get('FREEVIDEO_INSTALL_PROGRESS') == '1':
        from .install_activity import step
        progress = step
    if progress:
        progress('GPU information reading')
    from .triton_compat import own_temporary_environment
    own_temporary_environment()
    versions = package_versions()
    hardware = hardware or detect()
    backends = set(installed_backends() if backends is None else backends)
    paths = {'vdn': vdn_root(), 'base': base_path(), 'checkpoint': checkpoint_path()}
    result = {'hardware': hardware.to_dict(), 'versions': versions,
            'cuda_compatibility': hardware.cuda_compatibility(),
            'installed_attention_packages': sorted(backends),
            'paths': {k: {'path': str(p), 'exists': p.exists()} for k, p in paths.items()},
            'validation': 'Package and path discovery only. Run bench to check actual kernels and performance.'}
    from .triton_compat import settings_left_out
    if settings_left_out():
        result['settings_left_out'] = settings_left_out()   # set on this computer for other programs, not used by FreeVideo
    if probe:
        result['kernel_probes'] = []
        with (nullcontext(lease) if lease is not None else runtime_lock()) as descriptor:
            env = dict(os.environ, **{LOCK_ENV: str(descriptor)})
            linear = ['linear'] + (['linear-int8'] if hardware.system in ('Windows', 'Linux') else [])
            probes = [*sorted(backends), *linear]
            for index, backend in enumerate(probes):
                if progress:
                    progress('GPU tests running', index, len(probes))
                in_vain = any(row.get('loads', 1) > 2 and file_held(row) for row in result['kernel_probes'])
                result['kernel_probes'].append(check(backend, env, descriptor, patient=not in_vain))
                if progress:
                    progress('GPU tests running', index + 1, len(probes))
            on_the_compatible_route(result['kernel_probes'], env, descriptor)
            result.update(readiness(result['kernel_probes']), identity=identity(hardware, versions),
                          view_root=view_root(), app_start=app_start())
            if temp_root():
                result['temp_root'] = temp_root()  # absent unless the installation's own temporary folder is used
            result['receipt'] = str(receipt_path())
            result['validation'] = 'Small kernels executed on the listed GPU; this does not validate full-video speed, quality or capacity.'
            save(receipt_path(), with_previous(result, backends))
            if progress:
                progress('GPU tests finished', len(probes), len(probes))
    return result
