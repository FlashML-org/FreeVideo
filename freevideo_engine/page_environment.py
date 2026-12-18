"""The small Python environment FreeVideo's own page service runs in: <engine>/envs/page.

It has no PyTorch and nothing of the engine's, so it is made in seconds (about 90 MB), FreeVideo's page opens before the
engine and the models are installed, and reinstalling the engine's packages never touches files the open page uses.
"""
import json
import logging
import os
from pathlib import Path
import platform
import subprocess
import sys
import time

from . import network, processes, windows_blocked
from .environments import uv_build_environment, uv_file_arguments, windows_arm64
from .log_tail import tail
from .long_paths import io_path, plain
from .monitoring import save
from .system import venv_python

_LOG = logging.getLogger(__name__)
PACKAGE = Path(__file__).resolve().parent
NAME = 'page'
# 'off': run the page in the Python the installation already has (the test suite, which must not download).
ENV = 'FREEVIDEO_PAGE_ENVIRONMENT'
RECEIPT = 'freevideo-page.json'


class _Stopped(Exception):
    """The start was cancelled while a download ran. Not a download's own failure, which tries the next source."""


def packages(arm64=None):
    """What the page service imports and what that needs, every one at the version the engine's own constraints name. The QuickJS binding publishes no
    win_arm64 wheel: on Windows on Arm the editing tools say they are not available (editor_runtime.available). PyAV is
    held because a newer one reads and writes different audio."""
    arm64 = windows_arm64() if arm64 is None else arm64
    return ('aiohttp==3.14.3', 'av==18.1.0', 'numpy==2.5.2', 'pillow==12.3.0', 'psutil==7.2.2', 'pyyaml==6.0.3',
            'safetensors==0.8.0',  # the sound kept beside a video, without PyTorch
            'aiohappyeyeballs==2.7.1', 'aiosignal==1.4.0', 'attrs==26.1.0', 'frozenlist==1.8.0', 'idna==3.19',
            'multidict==6.8.0', 'propcache==0.5.2', 'typing-extensions==4.16.0', 'yarl==1.24.5',  # what aiohttp needs
            *(() if arm64 else ('quickjs==1.19.4',)))


def folder(engine):
    return Path(engine) / 'envs' / NAME


def _receipt(engine):
    try:
        value = json.loads((io_path(folder(engine)) / RECEIPT).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def python(engine, *, current=False):
    """This installation's page Python, or None. One made by another version still runs the page (only what its missing
    packages are for is not offered); `current`: only one with exactly this version's packages."""
    executable = venv_python(folder(engine))
    receipt = _receipt(engine)
    if receipt is None or not io_path(executable).is_file():
        return None
    if current and receipt.get('packages') != list(packages()):
        return None
    return plain(executable)


def base_python(engine):
    """A Python this installation has to make the environment from: the engine's, or None."""
    try:
        machine = json.loads((io_path(engine) / 'machine.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    found = machine.get('python') if isinstance(machine, dict) else None
    return found if isinstance(found, str) and io_path(found).is_file() else None


def ensure(engine, *, base=None, uv=None, repair=False, cancelled=None, run=None):
    """Make or update the environment and return its Python. `base`: the Python to make it from (the engine's when it has
    one, else downloaded); `uv`: the download tool (the installation's, downloaded again when missing). Raises when it cannot be made;
    an environment an earlier version made is still there then."""
    from .locking import runtime_lock
    engine = Path(engine)
    ready = None if repair else python(engine, current=True)
    if ready:
        return ready
    with runtime_lock(io_path(engine) / 'launcher' / 'page-environment.lock', inherit=False, wait_seconds=120):
        ready = None if repair else python(engine, current=True)   # another launcher made it meanwhile
        try:
            return ready or _make(engine, base, uv, repair, cancelled, run)
        except _Stopped as stopped:
            raise stopped.args[0] from None


def _make(engine, base, uv, repair, cancelled, run):
    from .comfy_environment import isolated_environment
    from .download_settings import read
    from .uv_restore import restore
    engine = Path(plain(engine))
    environment = folder(engine)
    executable = venv_python(environment)
    system = 'Windows' if os.name == 'nt' else 'Darwin' if sys.platform == 'darwin' else 'Linux'

    def check():
        if cancelled is not None:
            cancelled()

    def during():
        try:
            check()
        except Exception as error:
            raise _Stopped(error) from error
    run = run or (lambda command, env, engine: _run(command, env, engine, during))
    check()
    uv = Path(uv) if uv else restore(engine, system, cancelled=cancelled)
    env = isolated_environment(engine, Path(__file__).resolve().parents[1])
    env.update(UV_LINK_MODE='hardlink', UV_CACHE_DIR=plain(engine / 'downloads' / 'uv-cache'), PYTHONUNBUFFERED='1')
    settings = engine / 'download-settings.json'
    proxy_mode = read(settings)['proxy_mode']
    plan = dict(_network_plan(engine, system, proxy_mode), quiet=True, download_settings_path=plain(settings),
                proxy_mode=proxy_mode)
    if not io_path(executable).is_file() or (repair and _receipt(engine) is None):
        base = base or base_python(engine)
        chosen = ['--python', plain(base)] if base else _download_python(engine, uv, system, env, plan, run, during)
        check()
        run([plain(uv), 'venv', '--allow-existing', *chosen, plain(environment)], env, engine)
    check()
    reinstall = ['--reinstall'] if repair else []
    install = [plain(uv), 'pip', 'install', '--python', plain(executable), *_only_wheels(), *reinstall, *packages()]
    windows_blocked.retry_package(
        lambda: network.package_command(plan, 'pypi', lambda attempt, _: run(install, attempt, engine), env),
        write=_LOG.warning, wait=lambda seconds: _wait(seconds, during))
    check()
    # Written last: without it the environment counts as unfinished and is made again.
    save(io_path(environment) / RECEIPT, dict(packages=list(packages()), base=plain(base) if base else None))
    return plain(executable)


def _versions(system):
    from .environments import bootstrap_versions
    return bootstrap_versions(json.loads((PACKAGE / 'bootstrap_versions.json').read_text(encoding='utf-8')), system)


def _only_wheels():
    """Nothing is built on the user's computer, but the QuickJS binding where it publishes no wheel: Linux on Arm."""
    built = sys.platform.startswith('linux') and platform.machine().lower() in ('aarch64', 'arm64')
    names = [row.split('==')[0] for row in packages() if not row.startswith('quickjs==')] if built else [':all:']
    return [part for name in names for part in ('--only-binary', name)]


def _wait(seconds, check):
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        check()
        time.sleep(min(.5, left))


def _download_python(engine, uv, system, env, plan, run, check=lambda: None):
    """Download the engine's version of Python to <engine>/python, where the engine's setup looks for it too, and return
    what names it to uv. A packaged launcher starts a new installation with no Python at all."""
    versions = _versions(system)
    request = versions.get('python_request', versions['python'])
    env['UV_PYTHON_INSTALL_DIR'] = plain(engine / 'python')
    custom = env.get('UV_PYTHON_INSTALL_MIRROR') if plan.get('mode') != 'official' else None

    def sources(names):
        # As in setup: the GitHub mirror refuses these files, the public Python mirror has them.
        return [name for name in names if name != 'ghfast'] + ([] if plan.get('mode') == 'official' else list(network.PYTHON_MIRRORS))

    def attempt(source, route, retry_mode, native_tls=False):
        row = network.download_environment(network.route_environment(plan, 'github', source, env, route), retry_mode)
        if native_tls:
            row['UV_NATIVE_TLS'] = '1'
        row['UV_PYTHON_INSTALL_MIRROR'] = (
            custom if source == 'user-python' else network.PYTHON_MIRRORS[source] if source in network.PYTHON_MIRRORS
            else network.source_url('github', source, env) + '/astral-sh/python-build-standalone/releases/download')
        run([plain(uv), 'python', 'install', '--no-bin', '--no-registry', request], row, engine)
    for pause in (*windows_blocked.RETRY_WAITS, None):
        try:
            network.download_command(plan, 'github', attempt, env, category='python',
                                     extra_sources=['user-python'] if custom else [], reorder=sources)
            break
        except RuntimeError as error:
            # Security software still examining a file just written may let go shortly (as in setup).
            blocked = windows_blocked.unpack_blocked(str(error))
            if not blocked:
                raise
            if pause is None or blocked[0] not in windows_blocked.RETRYABLE:
                raise RuntimeError(windows_blocked.python_file_message(*blocked) + '\n' + str(error)) from error
            _wait(pause, check)
    return ['--managed-python', '--no-python-downloads', '--python', request]


def _network_plan(engine, system, proxy_mode):
    """The download sources this installation's setup chose, or before any setup the ones that answer now."""
    try:
        machine = json.loads((io_path(engine) / 'machine.json').read_text(encoding='utf-8'))
        plan = json.loads((io_path(machine['setup_run']) / 'plan.json').read_text(encoding='utf-8')).get('network')
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        plan = None
    return plan if isinstance(plan, dict) else _measured(engine, system, proxy_mode)


def _measured(engine, system, proxy_mode):
    spec = json.loads((PACKAGE / 'dependencies.json').read_text(encoding='utf-8'))
    env = network.proxy_environment(dict(os.environ, FREEVIDEO_HOME=plain(engine)))
    try:
        return network.plan(spec, _versions(system), 'unified', env=env, measure_speed=False, only=('pypi', 'github'),
                            proxy_mode=proxy_mode)
    except (OSError, ValueError, RuntimeError):
        return {}   # the official source


def _run(command, env, engine, check=lambda: None):
    env = uv_build_environment(command, engine, env)
    command, cwd = uv_file_arguments(command, engine)
    check()
    with processes.popen(command, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, encoding='utf-8', errors='replace', start_new_session=True) as process:
        try:
            while True:
                try:
                    stdout, stderr = process.communicate(timeout=.5)
                    break
                except subprocess.TimeoutExpired:
                    check()
        except BaseException:
            processes.stop(process)
            raise
    if process.returncode:
        raise RuntimeError(tail((stderr or '') + (stdout or ''), 4000) or 'exit code %d' % process.returncode)
