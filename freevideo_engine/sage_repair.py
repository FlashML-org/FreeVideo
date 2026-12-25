"""Install the optional SageAttention that a finished setup had to leave out.

Setup goes on without it when it cannot be downloaded, built or installed (bootstrap.install_sage_optional) and notes that
in machine.json. The page service tries again in the background each time it starts, once nothing has used the graphics card
for a while; nobody waits for it. It downloads beside FreeVideo in use, stops when a video or picture is asked for, and holds
the setup and engine leases only for the seconds in which the package goes into the environment. Then its kernel is checked,
as setup does, and the answer is added to the saved checks; until that is there no video uses the package
(kernel_capabilities._checked_backends), however the try ended. One that failed stays in place unused, as after a setup.
Only on Windows, where the package is ready made and a try is one download: on Linux it is built on the computer, and what
kept it from building is still there at the next start. machine.json is not written: a video that is starting compares it
(managed.main), and whether the package is there says the same.
"""
import argparse
from contextlib import ExitStack
import importlib
import importlib.metadata
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

from . import processes
from .long_paths import io_path

STATE = 'launcher/sage-repair.json'
LOG = 'launcher/sage-repair.log'
RUN = 'launcher/sage-repair-run'
LOCK = 'launcher/sage-repair.lock'
CHECKS = 'kernel-capabilities.json'
DELAY = 30.             # this long without work before a try
MAX_DELAY = 600.        # the wait doubles up to this, as background_compile
POLL = .5
ATTEMPTS = 8            # in one session, when work stops a try or something else holds a lease
STOP_GRACE = 6.         # as background_compile
LEASE_WAIT = 3.         # as setup; one that is held longer means another try
INSTALL_STEPS = ('sage2-wheel-install', 'sage2-windows-wheel-install')


def installed(python):
    """Whether the package is whole in this environment: its list of files is written last."""
    from .runtime_libraries import site_packages
    site = site_packages(Path(python).parent.parent)
    return site is not None and any(io_path(site).glob('sageattention-2*.dist-info/RECORD'))


def unchecked(root):
    """Whether the saved kernel checks are from before the package was there."""
    from .kernel_capabilities import added_unchecked
    try:
        return added_unchecked(json.loads((io_path(root) / CHECKS).read_text(encoding='utf-8')))
    except (OSError, ValueError):
        return False


def owed(machine):
    """Whether setup left SageAttention out, it is still not there or not checked, and this system can have it without a build."""
    row = machine.get('sage') if isinstance(machine, dict) else None
    try:
        return (isinstance(row, dict) and row.get('installed') is False and machine.get('ready') is True
                and machine.get('system') == 'Windows'
                and (not installed(machine['python']) or bool(machine.get('root')) and unchecked(machine['root'])))
    except (OSError, KeyError, TypeError):
        return False


def _state(root):
    try:
        value = json.loads((io_path(root) / STATE).read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _machine(root):
    return json.loads((io_path(root) / 'machine.json').read_text(encoding='utf-8'))


def engine_lock(root):
    return os.environ.get('FREEVIDEO_LOCK_PATH') or Path(root) / 'engine.lock'


def _record(root, **value):
    from .monitoring import save
    save(io_path(root) / STATE, dict(value, at=time.time()))


def supervise(root, command, *, environment, cwd, busy, closed=None, delay=DELAY):
    """Run `command` (main below) while nothing else is asked of FreeVideo; the exit code, or None when no try finished."""
    from .precompile import BUSY_EXIT
    closed = closed or threading.Event()
    for attempt in range(ATTEMPTS):
        if attempt:
            delay = min(2 * delay, MAX_DELAY)
        quiet = time.monotonic()
        while time.monotonic() - quiet < delay:
            if closed.wait(POLL):
                return None
            if busy():
                quiet = time.monotonic()
        _record(root, state='starting')
        with (io_path(root) / LOG).open('ab') as stream:
            process = processes.popen(command, env=environment, cwd=cwd, stdin=subprocess.DEVNULL, stdout=stream,
                                      stderr=subprocess.STDOUT, start_new_session=True, supervise=True)
        while process.poll() is None:
            # Never in the middle of the installation: it takes seconds, a starting video waits for the lease that long,
            # and half a package would be tried and remembered as one that does not work.
            if busy() and _state(root).get('state') != 'installing':
                processes.stop(process, grace=STOP_GRACE)
                break
            closed.wait(POLL)
        else:
            if process.returncode != BUSY_EXIT:
                return process.returncode
    return None


def _repairer(root, machine):
    """The installer's own way to SageAttention, without the rest of an installation: no other step, no new machine.json."""
    from . import bootstrap, engine_binding, network, uv_restore
    from .locking import ENGINE_BUSY, LOCK_ENV, runtime_lock
    from .terminal_ui import TerminalUI

    class Repair(bootstrap.Installer):
        def initialize(self, value, ui):
            self.plan, self.root = value, Path(root)
            self.layout = value.get('environment_layout', 'unified')
            self.system = machine['system']
            self.pythons = bootstrap.role_pythons(self.root, self.layout, self.system)
            self.runtime_fd = None
            self.held = False       # another task holds a lease the installation needs
            # Not in setup-runs: a report takes the newest of those for the installation. Only the last try is kept.
            self.run_dir = self.root / RUN
            if self.run_dir.is_dir():
                shutil.rmtree(self.run_dir)
            self.run_dir.mkdir(parents=True)
            bootstrap.save(self.run_dir / 'plan.json', value)
            env = dict(os.environ, FREEVIDEO_HOME=str(self.root),
                       PATH=str(self.pythons['engine'].parent) + os.pathsep + os.environ.get('PATH', ''),
                       UV_CACHE_DIR=str(self.root / 'downloads' / 'uv-cache'), UV_LINK_MODE='hardlink',
                       UV_PYTHON_INSTALL_DIR=str(self.root / 'python'), PIP_DISABLE_PIP_VERSION_CHECK='1',
                       PYTHONUNBUFFERED='1', PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONPATH=str(bootstrap.SOURCE),
                       FREEVIDEO_NETWORK_PLAN=str(self.run_dir / 'plan.json'),
                       FREEVIDEO_NETWORK_EVENTS=str(self.run_dir / 'network.jsonl'))
            if machine.get('git'):
                env['FREEVIDEO_GIT'] = machine['git']
            env.pop(LOCK_ENV, None)
            self.env = network.proxy_environment(env)
            self.network = dict(value.get('network', {}), events_path=str(self.run_dir / 'network.jsonl'), quiet=True,
                                download_settings_path=str(self.root / 'download-settings.json'))
            self.state = {'status': 'running', 'steps': []}
            self.state_lock, self.cancel = threading.Lock(), threading.Event()
            self.versions = bootstrap.bootstrap_versions(
                json.loads((bootstrap.PACKAGE / 'bootstrap_versions.json').read_text(encoding='utf-8')), self.system)
            self.spec = json.loads((bootstrap.PACKAGE / 'dependencies.json').read_text(encoding='utf-8'))
            self.ui = ui

        def command(self, label, args, env=None, cwd=None):
            if label not in INSTALL_STEPS:
                return super().command(label, args, env=env, cwd=cwd)
            with ExitStack() as leases:
                try:
                    leases.enter_context(runtime_lock(self.root / 'setup.lock', inherit=False, wait_seconds=LEASE_WAIT))
                    leases.enter_context(runtime_lock(engine_lock(self.root), inherit=False, wait_seconds=LEASE_WAIT))
                    # A setup or an update may have run during the download.
                    if _machine(self.root) != machine:
                        raise BlockingIOError(ENGINE_BUSY)
                except BlockingIOError:
                    self.held = True
                    raise
                _record(self.root, state='installing')
                return super().command(label, args, env=env, cwd=cwd)

    plan = json.loads((Path(machine['setup_run']) / 'plan.json').read_text(encoding='utf-8'))
    repair = Repair(dict(plan, rebuild_sage=False), TerminalUI('SageAttention', plain=True))
    uv = engine_binding._uv(Path(root), machine, uv_restore.restore)
    repair.env['FREEVIDEO_UV'] = str(uv)
    return repair, uv


def check(root, machine):
    """Check the kernel of the package under the engine lease and add the answer to the saved checks. Those of the other
    kernels stay as they are: videos rest on them, and a card that is full right now must not take them away. One kernel
    is given a limited time (doctor.PROBE_TIMEOUTS); work that is asked for ends this process and leaves nothing written."""
    from . import doctor
    from .kernel_capabilities import readiness
    from .locking import LOCK_ENV, runtime_lock
    from .monitoring import save
    from .testing import environment
    from .triton_compat import own_temporary_environment, temporary_environment
    own_temporary_environment(root)
    environ = temporary_environment(root, environment(machine))
    with runtime_lock(engine_lock(root), inherit=False, wait_seconds=LEASE_WAIT) as descriptor:
        if _machine(root) != machine or not unchecked(root):    # a setup or the background compile was first
            return
        row = doctor.check('sage2', dict(environ, **{LOCK_ENV: str(descriptor)}), descriptor)
        importlib.invalidate_caches()
        path = io_path(root) / CHECKS
        saved = json.loads(path.read_text(encoding='utf-8'))
        rows = [item for item in saved['kernel_probes'] if item.get('backend') != 'sage2'] + [row]
        saved['identity']['packages']['sageattention'] = importlib.metadata.version('sageattention')
        saved.update(readiness(rows), kernel_probes=rows,
                     installed_attention_packages=sorted({*saved['installed_attention_packages'], 'sage2'}))
        save(path, saved)


def repair(root, machine):
    """One try. True when the package is there and checked afterwards, None when another task holds what it needs; the
    reason of a failure stays in STATE and LOG."""
    from .locking import runtime_lock
    try:
        with runtime_lock(io_path(root) / LOCK, inherit=False):
            _record(root, state='running')
            if not installed(machine['python']):
                installer, uv = _repairer(root, machine)
                if installer.install_sage_optional(uv, machine['python']) is None:
                    if installer.held:
                        raise BlockingIOError('Another task holds the installation')
                    _record(root, state='failed', **installer.state.get('sage', {}))
                    return False
                if not installed(machine['python']):
                    raise RuntimeError('The package is not whole after its installation')
            if unchecked(root):
                _record(root, state='checking')
                check(root, machine)
    except BlockingIOError as error:
        print(error, flush=True)
        return None
    except Exception as error:
        print('%s: %s' % (type(error).__name__, error), flush=True)
        _record(root, state='failed', installed=False, error=type(error).__name__)
        return False
    _record(root, state='complete', installed=True)
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True, help='The installation folder')
    root = parser.parse_args(argv).root
    machine = _machine(root)
    if not owed(machine):
        return 0
    from .precompile import BUSY_EXIT, lower_priority
    lower_priority()
    return {True: 0, None: BUSY_EXIT}.get(repair(root, machine), 1)


def begin(root, machine, *, environment, cwd, busy):
    """Try in the background when it is owed; False when it is not."""
    if not owed(machine):
        return False
    def work():
        try:
            supervise(root, [machine['python'], '-B', '-m', 'freevideo_engine.sage_repair', '--root', str(root)],
                      environment=environment(), cwd=cwd, busy=busy)
        except Exception as error:
            logging.info('[FreeVideo] SageAttention not tried again: %s', type(error).__name__)
    threading.Thread(target=work, name='FreeVideo SageAttention', daemon=True).start()
    return True


if __name__ == '__main__':
    sys.exit(main())
