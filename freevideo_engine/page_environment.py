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
from .long_paths import io_path, plain, resolved
from .monitoring import save
from .system import venv_python

_LOG = logging.getLogger(__name__)
PACKAGE = Path(__file__).resolve().parent
NAME = 'page'
# 'off': run the page in the Python the installation already has (the test suite, which must not download).
ENV = 'FREEVIDEO_PAGE_ENVIRONMENT'
RECEIPT = 'freevideo-page.json'
TRIED = 'page-environment-tried.json'    # in <engine>/launcher: when the network last failed this version's update
TRIED_SECONDS = 12 * 3600


class _Stopped(Exception):
    """The start was cancelled while a download ran. Not a download's own failure, which tries the next source."""


def packages(arm64=None):
    """What the page service imports and what that needs, every one at the version the engine's own constraints name. The QuickJS binding publishes no
    win_arm64 wheel: on Windows on Arm the editing tools say they are not available (editor_runtime.available)."""
    arm64 = windows_arm64() if arm64 is None else arm64
    return ('aiohttp==3.14.5', 'av==18.1.1', 'numpy==2.5.2', 'pillow==13.0.0', 'psutil==7.2.2', 'pyyaml==6.0.3',
            'safetensors==0.8.0',  # the sound kept beside a video, without PyTorch
            'aiohappyeyeballs==2.7.1', 'aiosignal==1.4.0', 'attrs==26.1.0', 'frozenlist==1.8.0', 'idna==3.19',
            'multidict==6.9.1', 'propcache==0.5.2', 'typing-extensions==4.16.0', 'yarl==1.25.1',  # what aiohttp needs
            'cryptography==51.0.1' if arm64 else 'cryptography==50.0.1', 'cffi==2.1.1', 'pycparser==3.0',  # the private folder (private_vault)
            *(() if arm64 else ('quickjs==1.19.4',)))


# Hosts a download of the page's files can come from; any one answering means the network is back (online()).
ONLINE_HOSTS = ('pypi.org', 'pypi.tuna.tsinghua.edu.cn', 'mirrors.aliyun.com', 'registry.npmmirror.com', 'github.com')


def online(*, connect=None):
    """Whether a download could start now: a proxy is set, or one of ONLINE_HOSTS takes a connection within 3 s."""
    import socket
    if any(os.environ.get(name) for name in ('HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy')):
        return True
    connect = connect or (lambda host: socket.create_connection((host, 443), timeout=3).close())
    for host in ONLINE_HOSTS:
        try:
            connect(host)
            return True
        except OSError:
            continue
    return False


def folder(engine):
    return Path(engine) / 'envs' / NAME


def _receipt(engine):
    try:
        value = json.loads((io_path(folder(engine)) / RECEIPT).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def python(engine, *, current=False, borrowed=False):
    """This installation's page Python, or None. One made by another version still runs the page (only what its missing
    packages are for is not offered); `current`: only one with exactly this version's packages. One an earlier version
    made from the person's own Python (borrowed()) counts only with `borrowed`: it is made again from FreeVideo's own."""
    executable = venv_python(folder(engine))
    receipt = _receipt(engine)
    if receipt is None or not io_path(executable).is_file() or interpreter_gone(executable):
        return None
    if current and receipt.get('packages') != list(packages()):
        return None
    if not borrowed and _borrowed(engine, receipt.get('base')):
        return None
    return plain(executable)


def _home(executable):
    """The folder of the interpreter an environment's Python forwards to, as its pyvenv.cfg names it, or None."""
    folder = Path(executable).parent.parent
    try:
        config = (io_path(folder) / 'pyvenv.cfg').read_text(encoding='utf-8')
    except (OSError, UnicodeError):     # in another encoding: a folder read wrong is never there
        return None
    home = next((value.strip() for key, _, value in (line.partition('=') for line in config.splitlines())
                 if key.strip().lower() == 'home'), '')
    return Path(home) if home and Path(home).is_absolute() else None


def interpreter_gone(executable):
    """Whether an environment's Python only forwards to one that is not there any more. On Windows its python.exe stays
    when the interpreter named in pyvenv.cfg is removed or the installation's folder is moved, and answers every start
    with "No Python at ..." (exit code 103); installing packages into it fails the same way. What cannot be looked at (no
    permission, a drive that does not answer) is not gone."""
    home = _home(executable)
    if home is None:
        return False
    for name in ('python.exe', 'python', 'python3'):
        try:
            os.stat(io_path(home / name))
            return False
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return False
    return True


def engine_python_gone(engine):
    """The installation's own Python (the engine's) when its interpreter is gone, else None. The page's own is made again
    at the start; this one, with PyTorch in it, only by setting the installation up again."""
    found = _machine_python(engine)
    if not found or not io_path(found).is_file() or not _inside(found, engine) or not interpreter_gone(found):
        return None
    return plain(found)


def missing_interpreter(engine):
    """The Python file this installation's environments run on when it is not there, for the launcher's card; else ''."""
    for executable in (venv_python(folder(engine)), engine_python_gone(engine)):
        if executable and interpreter_gone(executable):
            return plain(_home(executable) / Path(executable).name)
    return ''


def _machine_python(engine):
    try:
        machine = json.loads((io_path(engine) / 'machine.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    found = machine.get('python') if isinstance(machine, dict) else None
    return found if isinstance(found, str) else None


def _inside(path, engine):
    try:
        return Path(plain(resolved(Path(path)))).is_relative_to(Path(plain(resolved(Path(engine)))))
    except (OSError, ValueError):
        return False


def _borrowed(engine, base):
    """Whether an environment was made from the person's own Python: one with a ._pth file beside it (a portable
    ComfyUI's), or the installation's Python when that is outside the engine folder (the ComfyUI it was added to). A
    downloaded Python (no base) and the launcher's own are FreeVideo's."""
    if not isinstance(base, str) or not base:
        return False
    try:
        if any(io_path(base).parent.glob('python*._pth')):
            return True
    except OSError:
        pass
    machine = _machine_python(engine)
    return bool(machine) and plain(machine) == plain(base) and not _inside(base, engine)


def base_python(engine):
    """FreeVideo's own Python of this installation to make the environment from (the engine's, inside the engine folder),
    or None: then FreeVideo's own copy is used (downloaded into <engine>/python once). A Python of the person's own, such
    as the ComfyUI an installation was added to, is never used: its version, its packages and what changes them are the
    person's, so the page's environment would depend on them."""
    found = _machine_python(engine)
    if not found or not io_path(found).is_file() or not _inside(found, engine) or interpreter_gone(found):
        return None
    if any(io_path(found).parent.glob('python*._pth')):
        return None
    return found


def ensure(engine, *, base=None, uv=None, repair=False, cancelled=None, run=None):
    """Make or update the environment and return its Python. `base`: the Python to make it from (the engine's when it has
    one, else downloaded); `uv`: the download tool (the installation's, downloaded again when missing). Raises when it cannot be made;
    an environment an earlier version made is still there then."""
    from .locking import runtime_lock
    engine = Path(engine)
    ready = None if repair else python(engine, current=True)
    if ready:
        return ready
    if not repair and _tried_lately(engine) and python(engine, borrowed=True) and not online():
        raise network.PackageSourcesError('page', [])   # still offline: the earlier one runs the page, without the wait
    with runtime_lock(io_path(engine) / 'launcher' / 'page-environment.lock', inherit=False, wait_seconds=120):
        _put_back(engine)   # one set aside by a start that ended meanwhile
        ready = None if repair else python(engine, current=True)   # another launcher made it meanwhile
        if ready:
            return ready
        receipt = _receipt(engine)
        aside = None
        if receipt is not None and _borrowed(engine, receipt.get('base')):
            # Made by an earlier version from the person's own Python: made again from FreeVideo's own. Without a network
            # it is kept as it is; with one it is set aside and put back when the new one cannot be made, so it still
            # runs the page then.
            if not online():
                raise network.PackageSourcesError('page', [])
            try:
                io_path(folder(engine)).rename(io_path(_aside(engine)))
                aside = _aside(engine)
            except OSError as error:
                raise RuntimeError('The page environment could not be set aside to be made again: %s' % error) from error
        try:
            made = _attempts(engine, base, uv, repair, cancelled, run)
        except BaseException as error:
            if aside is not None:
                _put_back(engine)
            if isinstance(error, Exception) and failure_kind(error) == 'network':
                _note_tried(engine)
            raise
        if aside is not None:
            _remove(aside)
        return made


def _note_tried(engine):
    try:
        save(io_path(engine) / 'launcher' / TRIED, dict(packages=list(packages()), at=time.time()))
    except OSError:
        pass   # the next start tries in full again


def _tried_lately(engine):
    """Whether every source failed for these same packages a few hours ago. Only then is a quick look at the network enough
    to leave them for later: that look does not see a proxy set in the system alone, through which a full try does get them."""
    try:
        noted = json.loads((io_path(engine) / 'launcher' / TRIED).read_text(encoding='utf-8'))
        return noted['packages'] == list(packages()) and 0 <= time.time() - noted['at'] < TRIED_SECONDS
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _attempts(engine, base, uv, repair, cancelled, run):
    try:
        return _make(engine, base, uv, repair, cancelled, run)
    except _Stopped as stopped:
        raise stopped.args[0] from None
    except Exception as error:
        if cancelled is not None:
            cancelled()
        if failure_kind(error) in ('disk', 'network'):
            raise
        # Once more from a clean start: what an earlier attempt left half made (or security software made read-only)
        # is removed or made writable, and every package is installed again.
        _LOG.warning('[FreeVideo] The page environment is made again: %s', error)
        _clean(engine)
    try:
        return _make(engine, base, uv, True, cancelled, run)
    except _Stopped as stopped:
        raise stopped.args[0] from None


def _aside(engine):
    return Path(engine) / 'envs' / (NAME + '.borrowed')


def _put_back(engine):
    """An environment set aside to be made again goes back when no finished one has taken its place."""
    aside = io_path(_aside(engine))
    if not aside.is_dir():
        return
    if _receipt(engine) is not None and not _borrowed(engine, _receipt(engine).get('base')):
        _remove(_aside(engine))   # made meanwhile: the old one is not needed
        return
    try:
        if io_path(folder(engine)).exists():
            _remove(folder(engine))
        aside.rename(io_path(folder(engine)))
    except OSError as error:
        _LOG.warning('[FreeVideo] The earlier page environment could not be put back: %s', error)


def _remove(path):
    import shutil
    import stat

    def writable(function, place, _):
        os.chmod(place, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
        function(place)
    try:
        shutil.rmtree(io_path(path), onexc=writable) if sys.version_info >= (3, 12) else shutil.rmtree(io_path(path), onerror=writable)
    except OSError as error:
        _LOG.warning('[FreeVideo] %s could not be removed: %s', plain(path), error)


# What a failure to make the environment comes to, for the one sentence the launcher shows (failure_details.PAGE_CARDS):
# matched on the error's own words, never on a path, file name or address it quotes.
DISK_FULL = (r'\bNo space left on device\b|\bnot enough space on the disk\b|\bENOSPC\b|\bos error (28|39|112)\b|'
             r'\[(WinError|Errno) (28|39|112)\]|\bdisk (is )?full\b')
DENIED = (r'\bPermission denied\b|\bAccess is denied\b|\bos error (5|13)\b|\[(WinError|Errno) (5|13)\]|\bEACCES\b|\bEPERM\b|'
          r'\bread-only file system\b')


def failure_kind(error):
    """'disk', 'permission', 'network' (every download source failed on the network) or 'other' (a version no source
    has is not the network: waiting for one would not help)."""
    import re
    chain, seen, sources = error, set(), False
    while chain is not None and id(chain) not in seen:
        seen.add(id(chain))
        if isinstance(chain, network.PackageResolutionError):
            return 'other'
        sources = sources or isinstance(chain, network.PackageSourcesError)
        chain = chain.__cause__ or chain.__context__
    # What the error quotes (`...`, a quoted path or address) is not its words; an apostrophe (couldn't) is no quote.
    text = re.sub(r'`[^`]*`|https?://\S+|(?<![A-Za-z])[\'"][^\'"\n]*[\\/][^\'"\n]*[\'"]', '', str(error))
    if re.search(DISK_FULL, text, re.I):
        return 'disk'
    if re.search(DENIED, text, re.I):
        return 'permission'
    return 'network' if sources or network.connection_failure(text) else 'other'


def _clean(engine):
    """Make the environment folder writable again; an unfinished one (no receipt) is removed."""
    import shutil
    import stat
    environment = io_path(folder(engine))
    if not environment.exists():
        return

    def writable(function, path, _):
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
        function(path)
    try:
        if _receipt(engine) is None:
            shutil.rmtree(environment, onexc=writable) if sys.version_info >= (3, 12) else shutil.rmtree(environment, onerror=writable)
        else:
            for place, folders, files in os.walk(environment):
                for name in folders + files:
                    os.chmod(os.path.join(place, name), os.stat(os.path.join(place, name)).st_mode | stat.S_IWRITE)
    except OSError as error:
        _LOG.warning('[FreeVideo] The page environment folder could not be cleaned: %s', error)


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
    env.update(network.own_addresses(), UV_LINK_MODE='hardlink', UV_CACHE_DIR=plain(engine / 'downloads' / 'uv-cache'), PYTHONUNBUFFERED='1')
    settings = engine / 'download-settings.json'
    proxy_mode = read(settings)['proxy_mode']
    plan = dict(_network_plan(engine, system, proxy_mode), quiet=True, download_settings_path=plain(settings),
                proxy_mode=proxy_mode)
    lost = io_path(executable).is_file() and interpreter_gone(executable)
    if lost:
        # The files that forward to the interpreter that is gone go first, so new ones take their place; the packages
        # beside them stay, and nothing is downloaded for them again.
        for stale in io_path(executable).parent.glob('python*'):
            stale.unlink(missing_ok=True)
    if lost or not io_path(executable).is_file() or (repair and _receipt(engine) is None):
        base = base or base_python(engine)
        chosen = ['--python', plain(base)] if base else _download_python(engine, uv, system, env, plan, run, during)
        check()
        run([plain(uv), 'venv', '--allow-existing', *chosen, plain(environment)], env, engine)
    check()
    reinstall = ['--reinstall'] if repair else []
    install = [plain(uv), 'pip', 'install', '--python', plain(executable), *_only_wheels(), *reinstall, *packages()]
    _install(install, plan, env, engine, run, during)
    check()
    # Written last: without it the environment counts as unfinished and is made again.
    save(io_path(environment) / RECEIPT, dict(packages=list(packages()), base=plain(base) if base else None))
    return plain(executable)


# Package indexes tried after the sources the installation's setup chose, in this order; each serves the same files PyPI
# does, and uv checks every wheel it installs. Only the page's own few packages come from these (network.SOURCES is the
# engine's list).
PYPI_MIRRORS = {'official': 'https://pypi.org/simple', 'tuna': 'https://pypi.tuna.tsinghua.edu.cn/simple',
                'aliyun': 'https://mirrors.aliyun.com/pypi/simple'}


def _install(install, plan, env, engine, run, check=lambda: None):
    """Install the page's packages: from what this installation downloaded before when it has them all (no network),
    else from each source in turn (the setup's, then the PyPI mirrors), each tried again patiently when the network is
    slow (network.download_command)."""
    try:
        run([*install, '--offline'], env, engine)
        return
    except _Stopped:
        raise
    except RuntimeError:
        pass

    def sources(names):
        # The person's own source may be named by a setup of before, and not be set now.
        names = [name for name in names if name != 'user' or network.configured_source('pypi', env)]
        return names + ([] if plan.get('mode') == 'official' else [name for name in PYPI_MIRRORS if name not in names])

    def attempt(name, route, retry_mode, native_tls=False):
        row = network.package_environment(plan, 'pypi', name if name in network.SOURCES['pypi'] or name == 'user' else 'official',
                                          env, route=route, retry_mode=retry_mode)
        if name in PYPI_MIRRORS and name not in network.SOURCES['pypi']:
            row.update(UV_DEFAULT_INDEX=PYPI_MIRRORS[name], UV_INDEX_URL=PYPI_MIRRORS[name], PIP_INDEX_URL=PYPI_MIRRORS[name])
        if native_tls:
            row['UV_NATIVE_TLS'] = '1'
        return run(install, row, engine)
    windows_blocked.retry_package(lambda: network.download_command(plan, 'pypi', attempt, env, reorder=sources),
                                  write=_LOG.warning, wait=lambda seconds: _wait(seconds, check))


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


def _download_python(engine, uv, system, env, plan, run, check=lambda: None, *, again=False):
    """Download the engine's version of Python to <engine>/python, where the engine's setup looks for it too, and return
    what names it to uv. A packaged launcher starts a new installation with no Python at all."""
    versions = _versions(system)
    request = versions.get('python_request', versions['python'])
    env['UV_PYTHON_INSTALL_DIR'] = plain(engine / 'python')
    custom = env.get('UV_PYTHON_INSTALL_MIRROR') if plan.get('mode') != 'official' else None

    def sources(names):
        return network.python_sources(plan, names)      # as in setup

    def attempt(source, route, retry_mode, native_tls=False):
        row = network.download_environment(network.route_environment(plan, 'github', source, env, route), retry_mode)
        if native_tls:
            row['UV_NATIVE_TLS'] = '1'
        row['UV_PYTHON_INSTALL_MIRROR'] = (
            custom if source == 'user-python' else network.PYTHON_MIRRORS[source] if source in network.PYTHON_MIRRORS
            else network.source_url('github', source, env) + '/astral-sh/python-build-standalone/releases/download')
        run([plain(uv), 'python', 'install', '--no-bin', '--no-registry', *(['--reinstall'] if again else []), request], row, engine)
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
    if not again:
        # uv says "installed" of a Python whose file was removed since: it is put back, once, as in setup.
        from . import managed_python
        broken = lambda: managed_python.problem(uv, env['UV_PYTHON_INSTALL_DIR'], request, versions['python'], env)
        if broken():
            _download_python(engine, uv, system, env, plan, run, check, again=True)
            still = broken()
            if still:
                raise RuntimeError(managed_python.message(still[0], still[1] or env['UV_PYTHON_INSTALL_DIR']))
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
