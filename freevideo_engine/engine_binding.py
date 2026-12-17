"""Move managed editable installs only when an installation switches source."""
import ast
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit
from urllib.request import url2pathname

from . import subprocess_output
from .environments import uv_build_environment, uv_folder
from .monitoring import save
from .long_paths import io_path, resolved, plain, plain_text, plain_errors
from .runtime_alias import checked_real_path
from .system import windows


@plain_errors
def editable_source(record):
    """Read one direct_url record; unreadable records raise for cleanup's safety."""
    value = json.loads(io_path(record).read_text(encoding='utf-8'))
    if not isinstance(value.get('url'), str):
        raise ValueError('Editable install record without a URL: ' + plain(record))  # Unknown: cleanup keeps every source.
    url = urlsplit(value['url'])
    if url.scheme != 'file' or not (value.get('dir_info') or {}).get('editable'):
        return None
    path = url2pathname('//' + url.netloc + url.path if url.netloc else url.path)
    # On Windows url2pathname already handles drive letters. Also allow reading
    # a Windows record on a POSIX host without treating /C:/ as a POSIX root.
    if re.match(r'^/[A-Za-z]:/', path):
        path = path[1:]
    return Path(plain(path))


@plain_errors
def bound_source(python):
    """The environment's editable source, or None if missing or ambiguous.

    Do not resolve the Python executable: venv/bin/python commonly links to the
    system Python, but its metadata belongs to the venv beside bin.
    """
    python = io_path(python).absolute()
    environment = python.parent.parent if python.parent.name in ('bin', 'Scripts') else python.parent
    found = set()
    for pattern in ('Lib/site-packages/freevideo_engine-*.dist-info/direct_url.json',
                    'lib/python3*/site-packages/freevideo_engine-*.dist-info/direct_url.json'):
        for record in environment.glob(pattern):
            try:
                source = editable_source(record)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                return None
            if source is not None:
                found.add(source)
    return next(iter(found)) if len(found) == 1 else None


@plain_errors
def source_version(source):
    """Read the selected source's stamp without importing it into this process."""
    package = io_path(source) / 'freevideo_engine'
    try:
        from .launcher_update import build_identity
        version = build_identity(json.loads((package / 'build-identity.json').read_text(encoding='utf-8')))['version']
        if version:
            return version
    except (OSError, ValueError, TypeError):
        pass
    try:
        version = (package / 'build-version.txt').read_text(encoding='utf-8').strip()
        if version:
            return version
    except OSError:
        pass
    try:
        for node in ast.parse((package / '__init__.py').read_text(encoding='utf-8')).body:
            if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == '__version__'
                                                    for target in node.targets):
                version = ast.literal_eval(node.value)
                if isinstance(version, str) and version:
                    return version
    except (OSError, ValueError, SyntaxError):
        pass
    raise RuntimeError('Cannot read the engine version from source: ' + str(source))


@plain_errors
def _uv(engine_root, machine, restore=None):
    system = machine.get('system') or ('Windows' if os.name == 'nt' else
                                      'Darwin' if sys.platform == 'darwin' else 'Linux')
    relative = {'Windows': 'uv.exe', 'Darwin': 'uv', 'Linux': uv_folder(machine.get('machine')) + '/uv'}.get(system)
    tool = io_path(engine_root) / 'tools' / relative if relative else None
    if tool is None or not tool.is_file():
        where = 'The engine\'s uv is missing from %s/tools (%s)' % (engine_root, system)
        if restore is None or tool is None:
            raise RuntimeError(where + '; run Install / repair. Source rebinding does not download tools.')
        # Security software can remove it after installation; download the pinned one again. A tool in place stays.
        try:
            restore(engine_root, system)
            if not tool.is_file():
                raise RuntimeError('it was not found after the download')
        except Exception as error:
            reason = (str(error).strip().splitlines() or [type(error).__name__])[0]
            raise RuntimeError('%s and could not be downloaded again (%s); run Install / repair.' % (where, reason)) from error
    return Path(plain(tool))


def _same_source(left, right):
    return left is not None and resolved(left) == resolved(right)


def _tail(result):
    parts = [getattr(result, name, '') or '' for name in ('stdout', 'stderr')]
    return plain_text('\n'.join('\n'.join(part.decode(errors='replace') if isinstance(part, bytes) else part
                             for part in parts).strip().splitlines()[-6:]) or '(no output)')


@plain_errors
def _retrying(run, engine_root):
    """The runner for uv's editable builds: when the build's own temporary folder cannot be removed afterwards
    (Windows holds a file it has just written), the same command runs again in a new folder. Other failures pass."""
    from . import build_temp

    def call(command, **kwargs):
        for attempt in range(build_temp.TRIES):
            result = run(command, **kwargs)
            text = ''.join(part.decode('utf-8', 'replace') if isinstance(part, bytes) else str(part or '')
                           for part in (getattr(result, 'stdout', None), getattr(result, 'stderr', None)))
            if not result.returncode or attempt + 1 == build_temp.TRIES or not build_temp.cleanup_failure(text):
                return result
            time.sleep(2 * (attempt + 1))
            build_temp.sweep(engine_root)
            environment, _ = build_temp.fresh(engine_root, kwargs.get('env'))
            kwargs = dict(kwargs, env=environment)
        return result
    return call


@plain_errors
def _bind(uv, python, source, run):
    command = [str(uv), 'pip', 'install', '--python', str(python), '--no-deps', '--no-build-isolation',
               '--reinstall-package', 'freevideo-engine', '-e', str(source)]
    try:
        result = subprocess_output.run_external(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=180,
                                                runner=run)
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError('Editable install failed for %s: %s\n%s' % (python, error, _tail(error))) from error
    if result.returncode:
        raise RuntimeError('Editable install failed for %s (uv exit %s):\n%s' %
                           (python, result.returncode, _tail(result)))
    uv_tail = _tail(result)
    try:
        result = subprocess_output.run_python([str(python), '-I', '-B', '-c',
                      'import freevideo_engine,sys;print(freevideo_engine.__file__)'],
                     stdin=subprocess.DEVNULL, capture_output=True, timeout=30, runner=run)
        lines = (result.stdout or '').strip().splitlines()
        imported = Path(lines[-1]) if lines else None
        if (result.returncode or imported is None or not imported.is_absolute()
                or not resolved(imported).is_relative_to(resolved(source))
                or not _same_source(bound_source(python), source)):
            raise RuntimeError('isolated import or editable metadata did not match %s:\n%s' % (source, _tail(result)))
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as error:
        raise RuntimeError('Editable verification failed for %s: %s\nuv output:\n%s' %
                           (python, error, uv_tail)) from error


@plain_errors
def pending(machine, source):
    """The environments (E, then T if separate) whose editable install points elsewhere."""
    source = Path(plain(resolved(source)))
    result, seen = [], set()
    for key in ('python', 'comfy_python'):
        value = machine.get(key)
        if not value:
            continue
        python = Path(plain(io_path(value).absolute()))
        identity = os.path.normcase(os.path.abspath(python))
        if identity in seen or not io_path(python).is_file():
            continue
        seen.add(identity)
        old = bound_source(python)
        if not _same_source(old, source):
            result.append((python, old))
    return result


AV_RETRY = 6 * 3600
AV_STATE = 'launcher/av-update.json'
AV_ATTEMPT_LIMIT = 1200
AV_START_BUDGET = 300  # an ordinary start waits this long for PyAV in all, then goes on without it
AV_LABEL = 'Update ComfyUI packages'


def pinned_av():
    """The PyAV version this release's media code is measured on (the same pin the ComfyUI host holds)."""
    from .comfy_host import NODE_PACKAGES
    return next(row.split('==', 1)[1] for row in NODE_PACKAGES if row.startswith('av=='))


@plain_errors
def installed_av(python):
    """The PyAV version an environment holds, read from its metadata; None when it has none."""
    python = io_path(python).absolute()
    environment = python.parent.parent if python.parent.name in ('bin', 'Scripts') else python.parent
    found = set()
    for pattern in ('Lib/site-packages/av-*.dist-info', 'lib/python3*/site-packages/av-*.dist-info'):
        for record in environment.glob(pattern):
            found.add(record.name[3:-len('.dist-info')])
    return next(iter(found)) if len(found) == 1 else None


def _inside(python, folder):
    """Whether this Python belongs to the folder (without resolving the executable: venv Python links elsewhere)."""
    try:
        python = io_path(python).absolute()
        return (os.path.normcase(os.path.abspath(plain(python))).startswith(os.path.normcase(os.path.abspath(plain(folder))) + os.sep)
                or resolved(python.parent).is_relative_to(resolved(folder)))
    except (OSError, ValueError):
        return False


def _environments(machine, engine_root):
    """The engine's own environments, <engine>/envs/...: one the user named with --comfy-python is not ours."""
    result, seen = [], set()
    for key in ('python', 'comfy_python'):
        value = machine.get(key)
        if not value:
            continue
        python = Path(plain(io_path(value).absolute()))
        identity = os.path.normcase(os.path.abspath(python))
        if identity not in seen and io_path(python).is_file() and _inside(python, Path(plain(io_path(engine_root))) / 'envs'):
            seen.add(identity)
            result.append(python)
    return result


def _av_state(engine_root):
    try:
        value = json.loads((io_path(engine_root) / AV_STATE).read_text(encoding='utf-8'))
        return value if isinstance(value, dict) and value.get('av') == pinned_av() else {}
    except (OSError, ValueError, TypeError):
        return {}


def _save_av_state(engine_root, state):
    try:
        path = io_path(engine_root) / AV_STATE
        if state.get('started') or state.get('failed'):
            save(path, state)
        elif path.is_file():
            path.unlink()
    except OSError:
        pass


def from_package(engine_root):
    """An installation made from an Environment package: its files are checked one by one at every start
    (portable.verify), so the packages in it are not changed here. The engine folder is <root>/engine and the
    package's receipts are in <root>."""
    root = Path(plain(io_path(engine_root).absolute()))
    return any((folder / name).is_file() for folder in (root, root.parent) for name in ('runtime.json', 'portable.json'))


def av_pending(engine_root, machine, *, now=None):
    """The environments whose PyAV is not the pinned one, when it is time to try (a failure waits AV_RETRY).

    An update that stopped between removing the old PyAV and installing the new one is written down first
    (`started`): an environment with none that is written there gets it again; one that never had it is left."""
    if from_package(engine_root):
        return []
    state = _av_state(engine_root)
    waiting = bool(state.get('failed')) and 0 <= (now or time.time()) - state['failed'] < AV_RETRY
    started = set(state.get('started') or ())
    # An environment left without PyAV (an interrupted update) cannot generate: it is tried at every start.
    return [python for python in _environments(machine, engine_root)
            if (installed_av(python) is None and str(python) in started)
            or (not waiting and installed_av(python) not in (None, pinned_av()))]


def _package_run(engine_root, machine, command, cancelled, deadline=None):
    """One uv command with the installer's mirrors, proxy and retries; stopped as soon as `cancelled()` says so."""
    from . import network, processes
    from .comfy_environment import isolated_environment
    root = Path(plain(io_path(engine_root).absolute()))
    env = isolated_environment(root, Path(__file__).resolve().parents[1])
    env.update(UV_LINK_MODE='hardlink', UV_CACHE_DIR=str(root / 'downloads' / 'uv-cache'), PYTHONUNBUFFERED='1')
    try:
        plan = json.loads((Path(machine['setup_run']) / 'plan.json').read_text(encoding='utf-8')).get('network', {})
    except (KeyError, OSError, ValueError):
        plan = {}
    plan = dict(plan, quiet=True, download_settings_path=str(root / 'download-settings.json'))
    log = root / 'launcher' / 'av-update.log'
    log.parent.mkdir(parents=True, exist_ok=True)
    stopped = []

    def attempt(environment, _name):
        environment = uv_build_environment(command, root, environment)
        with log.open('a', encoding='utf-8') as stream:
            child = processes.popen([str(item) for item in command], env=environment, stdin=subprocess.DEVNULL,
                                    stdout=stream, stderr=subprocess.STDOUT, supervise=True, start_new_session=True)
            started = time.time()
            try:
                while child.poll() is None:
                    if cancelled is not None and cancelled():
                        stopped.append(True)
                        raise RuntimeError('Stopped; files retained')
                    if time.time() - started > AV_ATTEMPT_LIMIT or (deadline is not None and time.time() > deadline):
                        raise RuntimeError('The media library download took too long')
                    try:
                        child.wait(timeout=.3)
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                if child.poll() is None:
                    processes.stop(child)
        if child.returncode:
            raise RuntimeError('uv exit %s; see %s' % (child.returncode, log))
        return 0

    try:
        network.package_command(plan, 'pypi', attempt, env)
    except Exception:
        if stopped:
            raise RuntimeError('Stopped; files retained') from None
        raise


@plain_errors
def update_av(engine_root, machine, pythons, *, uv, run=None, out=None, cancelled=None, budget=None):
    """Install only the pinned PyAV (no other package) into each environment; a failure never stops a start.

    It is written down before the first change, so a power loss between removing the old PyAV and installing
    the new one is repaired at the next start. Returns the environments that could not be updated and remembers
    the failure for AV_RETRY. `run(command, env)` replaces the installer's network run (tests)."""
    state = dict(av=pinned_av(), started=[str(python) for python in pythons])
    _save_av_state(engine_root, state)
    failed = []
    deadline = time.time() + budget if budget else None
    for python in pythons:
        if out:
            out(AV_LABEL)
        command = [str(uv), 'pip', 'install', '--python', str(python), '--no-deps', 'av==' + pinned_av()]
        try:
            if run is not None:
                result = run(command, os.environ.copy())
                ok = not result.returncode
            else:
                if deadline is not None and time.time() > deadline:
                    raise RuntimeError('The media library download took too long')
                _package_run(engine_root, machine, command, cancelled, deadline)
                ok = True
            ok = ok and installed_av(python) == pinned_av()
        except Exception as error:
            if cancelled is not None and cancelled():
                raise RuntimeError('Stopped; files retained') from error
            ok = False
        if ok:
            state['started'] = [item for item in state['started'] if item != str(python)]
            _save_av_state(engine_root, state)
        else:
            failed.append(python)
    if failed:
        state['failed'] = time.time()
    _save_av_state(engine_root, state)
    return failed


def av_pending_at(engine_root):
    """av_pending for the installation's own machine.json; nothing when it cannot be read."""
    try:
        return av_pending(engine_root, json.loads((io_path(engine_root) / 'machine.json').read_text(encoding='utf-8')))
    except (OSError, ValueError, TypeError):
        return []


def update_idle_av(engine_root, *, out=None, cancelled=None, restore=None, budget=AV_START_BUDGET):
    """The start's own check: bring PyAV to the pinned version while nothing of ours is running. Never raises."""
    try:
        machine = json.loads((io_path(engine_root) / 'machine.json').read_text(encoding='utf-8'))
        pythons = av_pending(engine_root, machine)
        if pythons:
            update_av(engine_root, machine, pythons, uv=_uv(Path(plain(io_path(engine_root).absolute())), machine, restore),
                      out=out, cancelled=cancelled, budget=budget)
    except Exception as error:
        if cancelled is not None and cancelled():
            raise
        return str(error)
    return None


BACKUP = 'launcher/binding-backup'


def _environment_folder(python):
    python = io_path(python).absolute()
    return python.parent.parent if python.parent.name in ('bin', 'Scripts') else python.parent


def _binding_files(python):
    """What an editable install of the engine puts in an environment: metadata, finder or .pth, console script."""
    environment = _environment_folder(python)
    found = []
    for pattern in ('Lib/site-packages/freevideo_engine-*.dist-info', 'lib/python3*/site-packages/freevideo_engine-*.dist-info',
                    'Lib/site-packages/__editable__*freevideo_engine*', 'lib/python3*/site-packages/__editable__*freevideo_engine*',
                    'bin/freevideo', 'Scripts/freevideo.exe', 'Scripts/freevideo-script.py'):
        found.extend(environment.glob(pattern))
    return found


def _copy(source, target):
    """A file or a folder, by content (shutil compares file identities first, which long-path views do not answer)."""
    if source.is_dir():
        target.mkdir(parents=True, exist_ok=True)
        for child in source.iterdir():
            _copy(child, target / child.name)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
        try:
            os.chmod(target, source.stat().st_mode & 0o777)
        except OSError:
            pass


def _snapshot(engine_root, python, index):
    """Copy those files aside before the install changes them; the folder it returns, or None."""
    import shutil
    try:
        environment = _environment_folder(python)
        folder = io_path(engine_root) / BACKUP / str(index)
        if folder.exists():
            shutil.rmtree(folder)
        for item in _binding_files(python):
            target = folder / item.relative_to(environment)
            target.parent.mkdir(parents=True, exist_ok=True)
            _copy(item, target)
        return folder
    except Exception:  # The copy only helps a later restore; an update never stops because it could not be made.
        return None


def _intact(python, old, run, backup=None):
    """The environment still runs the previous source: its metadata names it, an isolated import comes from it, and
    the console script is there. A failed uv build normally stops before it removes anything."""
    try:
        if old is None or not io_path(old).is_dir() or not _same_source(bound_source(python), old):
            return False
        result = subprocess_output.run_python([str(python), '-I', '-B', '-c',
                      'import freevideo_engine,sys;print(freevideo_engine.__file__)'],
                     stdin=subprocess.DEVNULL, capture_output=True, timeout=30, runner=run)
        lines = (result.stdout or '').strip().splitlines()
        imported = Path(lines[-1]) if lines else None
        environment = _environment_folder(python)
        scripts = ('bin/freevideo', 'Scripts/freevideo.exe')
        # The console script must be there when the copy made before the update had one.
        needed = backup is not None and any((io_path(backup) / name).is_file() for name in scripts)
        return bool(not result.returncode and imported is not None and imported.is_absolute()
                    and resolved(imported).is_relative_to(resolved(old))
                    and (not needed or any((environment / name).is_file() for name in scripts)))
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError):
        return False


def _put_back(python, old, backup, run):
    """Replace what the install left with the copies made before it, then check the environment again."""
    import shutil
    if backup is None or not io_path(backup).is_dir():
        raise RuntimeError('there is no copy of the previous installation files')
    environment = _environment_folder(python)
    for item in _binding_files(python):
        shutil.rmtree(item) if item.is_dir() else item.unlink()
    for item in sorted(io_path(backup).iterdir()):
        _copy(item, environment / item.relative_to(io_path(backup)))
    if not _intact(python, old, run, backup):
        raise RuntimeError('the previous installation files were put back but it still does not start')


def _finish(engine_root):
    import shutil
    shutil.rmtree(io_path(engine_root) / BACKUP, ignore_errors=True)


def recover_binding(engine_root, run=subprocess.run):
    """A power loss or a crash in the middle of an update left the journal behind: put back what is not intact.

    Returns the descriptions of environments that could not be put back (empty when all is well or nothing was left)."""
    journal = io_path(engine_root) / BACKUP / 'journal.json'
    try:
        rows = json.loads(journal.read_text(encoding='utf-8'))['environments']
    except (OSError, ValueError, KeyError, TypeError):
        return []
    try:
        current = Path(json.loads((io_path(engine_root) / 'machine.json').read_text(encoding='utf-8'))['source'])
    except (OSError, ValueError, KeyError, TypeError):
        current = None
    failed = []
    for row in rows:
        python, old = Path(row['python']), Path(row['old']) if row.get('old') else None
        # The update itself was finished (machine.json names the source this environment is bound to: the power went
        # before the journal was cleared, or a repair bound it since): nothing is put back.
        if current is not None and not _same_source(old, current) and _same_source(bound_source(python), current):
            continue
        if _intact(python, old, run, row.get('backup')):
            continue
        try:
            _put_back(python, old, row.get('backup'), run)
        except Exception as error:
            failed.append('%s: %s' % (python, error))
    if not failed:
        _finish(engine_root)
    return failed


def binding_unfinished(engine_root):
    return (io_path(engine_root) / BACKUP / 'journal.json').is_file()


@plain_errors
def rebind(engine_root, machine, source, *, uv=None, run=subprocess.run, restore=None, av=True, out=None,
           cancelled=None, av_run=None):
    """Rebind E/T, verify fresh imports, then atomically record the new source.

    A failure restores every attempted environment whose previous source still
    exists, including a failed uv install that may have partially replaced it.
    A missing uv is restored through `restore(engine_root, system)` when the caller passes one; a failed
    restore stops the update before any environment is touched.
    """
    engine_root = Path(plain(io_path(checked_real_path(engine_root))))
    source = Path(plain(resolved(checked_real_path(source))))
    version = source_version(source)
    environments = pending(machine, source)
    if environments:
        try:
            uv = Path(plain(uv)) if uv is not None else _uv(engine_root, machine, restore)
            if not io_path(uv).is_file():
                raise RuntimeError('The engine\'s uv is missing: ' + str(uv))
        except RuntimeError as error:
            raise RuntimeError('%s\nEnvironments: %s' % (error, ', '.join(str(py) for py, _ in environments))) from error
    from . import launch_view, processes
    shown, view = str, None
    if windows():
        view = launch_view.for_engine(engine_root)
        if view.used:
            # A failure quotes what the tools printed: the same files, in the folder the user knows.
            shown = lambda text: launch_view.text_back(text, view)
    runner = processes.run if view is not None and view.used and run is subprocess.run else run

    def prepared_run(command, **kwargs):
        inherited = kwargs.get('env', os.environ)
        # This engine's view, not one inherited from another installation; a uv build may shorten it.
        marked = launch_view.environment_view(inherited, view) if view is not None else inherited
        environment = uv_build_environment(command, engine_root, marked)
        if environment is not inherited:
            child_view = launch_view.current(environment)
            if child_view is not None and child_view.used:
                command, environment, _ = launch_view.execution(command, environment, None, child_view)
            kwargs['env'] = environment
        return runner(command, **kwargs)

    run = prepared_run
    updated = dict(machine, source=str(source), engine_version=version)
    attempted = []
    backups = {}
    if environments:
        recover_binding(engine_root, run)
        rows = []
        for index, (python, old) in enumerate(environments):
            backups[str(python)] = _snapshot(engine_root, python, index)
            rows.append(dict(python=str(python), old=str(old) if old else None, new=str(source),
                             backup=str(backups[str(python)]) if backups[str(python)] else None))
        try:
            journal = io_path(engine_root) / BACKUP / 'journal.json'
            journal.parent.mkdir(parents=True, exist_ok=True)
            temporary = journal.with_suffix('.tmp')
            temporary.write_text(json.dumps(dict(environments=rows)), encoding='utf-8')
            os.replace(temporary, journal)
        except OSError:
            pass
    bind_run = _retrying(run, engine_root)
    try:
        for python, old in environments:
            attempted.append((python, old))
            _bind(uv, python, source, bind_run)
        if updated != machine:
            save(engine_root / 'machine.json', updated)
    except Exception as error:
        rollback = []
        for python, old in reversed(attempted):
            # A failed build usually stops before uv removes anything: look first, and put the copies made before the
            # install back if it did. The previous version is never built again here (that is what failed).
            if old is None or not io_path(old).is_dir():
                rollback.append('Cannot restore %s: previous source is missing or unknown (%s).' % (python, old))
                continue
            if _intact(python, old, run, backups.get(str(python))):
                continue
            try:
                _put_back(python, old, backups.get(str(python)), run)
            except Exception as restore_error:
                rollback.append('Cannot restore %s: %s' % (python, restore_error))
        if not rollback:
            _finish(engine_root)
        raise RuntimeError(shown(str(error) + ('\n' + '\n'.join(rollback) if rollback else ''))) from error
    _finish(engine_root)
    pythons = av_pending(engine_root, updated) if av else []
    if pythons:
        # After the source is bound: a failure here (offline, say) leaves a working installation and is tried again.
        try:
            tool = Path(plain(uv)) if uv is not None else _uv(engine_root, machine, restore)
            update_av(engine_root, machine, pythons, uv=tool, run=av_run, out=out, cancelled=cancelled)
        except Exception:
            if cancelled is not None and cancelled():
                raise
    return updated
