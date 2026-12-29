"""Packages of the engine's own environments follow the versions this release pins, without a full setup.

An update of FreeVideo changes only its code; these packages are the ones that must not stay behind with it: they read
files from outside (pictures, downloads) or decide how a video is written. They are replaced after the new code is in
place, or at a start while nothing of the installation runs. What an environment never had is not added to it. The files
replaced are kept until the new ones have been imported once, and put back when anything goes wrong: a download that
fails, an install that stops halfway, a power loss (then at the next start).
"""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from . import engine_binding, subprocess_output
from .environments import constraints_file, uv_build_environment, uv_file_arguments
from .log_tail import tail as log_tail
from .long_paths import io_path, plain, plain_errors
from .monitoring import save
from .prebuilt_wheels import ONLY_WHEELS
from .runtime_libraries import package_files, site_packages
from .system import windows

# The package, and what is imported once to know that its libraries load.
FOLLOWED = {'av': 'av', 'pillow': 'PIL.Image,PIL._imaging', 'urllib3': 'urllib3', 'certifi': 'certifi',
            'cryptography': 'cryptography.hazmat.bindings._rust', 'aiohttp': 'aiohttp', 'yarl': 'yarl', 'multidict': 'multidict'}
STATE = 'launcher/package-update.json'
EARLIER = 'launcher/av-update.json'  # 0.7.7 and earlier: PyAV alone, without a copy of what it replaced
BACKUP = 'launcher/package-backup'
LOG = 'launcher/package-update.log'
RETRY = 6 * 3600
ATTEMPT_LIMIT = 1200
UPDATE_BUDGET = 300  # an update waits this long; what is not there by then is tried at a later start
START_BUDGET = 120  # an ordinary start waits this long for the packages in all, then goes on without them
LABEL = 'Update packages'
STOPPED = 'Stopped; files retained'


def pins(environment='unified'):
    """{package: version} this release holds an environment to; one of another name is held to the unified one's."""
    for name in (environment, 'unified'):
        try:
            lines = constraints_file(name).read_text(encoding='utf-8').splitlines()
        except (OSError, ValueError):
            continue
        rows = dict(line.strip().lower().split('==', 1) for line in lines if '==' in line and not line.startswith('#'))
        return {package: rows[package] for package in FOLLOWED if package in rows}
    return {}


def _environment(python):
    python = io_path(python).absolute()
    return python.parent.parent if python.parent.name in ('bin', 'Scripts') else python.parent


def _records(python, package=None):
    """[(package, version, its .dist-info folder)] of the followed packages in an environment, read from the names alone."""
    site = site_packages(_environment(python))
    found = []
    for record in sorted(io_path(site).glob('*.dist-info')) if site else ():
        name, _, version = record.name[:-len('.dist-info')].rpartition('-')
        name = name.lower().replace('_', '-')
        if name in FOLLOWED and package in (None, name):
            found.append((name, version, record))
    return found


@plain_errors
def installed(python):
    """{package: version} of the followed packages; one with two records is left out."""
    rows = _records(python)
    names = [name for name, _, _ in rows]
    return {name: version for name, version, _ in rows if names.count(name) == 1}


def _digest():
    return hashlib.sha256(json.dumps(pins(), sort_keys=True).encode()).hexdigest()[:16]


def _own_copy(value):
    return value if isinstance(value, str) and re.fullmatch(re.escape(BACKUP) + r'/[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*', value) else None


def _state(engine_root):
    """{started: {python: {packages, backup}}, failed, pins}: what an update that did not finish left to do."""
    root = io_path(engine_root)
    try:
        value = json.loads((root / STATE).read_text(encoding='utf-8'))
        # Files are deleted and written by these names: only our own environments and copies are taken from the note.
        started = {str(python): dict(packages=[name for name in row['packages'] if name in FOLLOWED], backup=_own_copy(row.get('backup')))
                   for python, row in value['started'].items() if engine_binding._inside(python, Path(plain(root)) / 'envs')}
        return dict(started=started, failed=value.get('failed') if value.get('pins') == _digest() else None)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    try:
        value = json.loads((root / EARLIER).read_text(encoding='utf-8'))
        return dict(started={str(python): dict(packages=['av'], backup=None) for python in value.get('started') or ()}, failed=None)
    except (OSError, ValueError, TypeError, AttributeError):
        return dict(started={}, failed=None)


def _save_state(engine_root, state):
    """Raises when it cannot be written: without the note, a power loss in the middle could not be repaired."""
    path = io_path(engine_root) / STATE
    if state['started'] or state['failed']:
        save(path, dict(state, pins=_digest()), durable=True)
    elif path.is_file():
        path.unlink()
    (io_path(engine_root) / EARLIER).unlink(missing_ok=True)


def pending(engine_root, machine, *, now=None):
    """[(python, [packages])] to replace, when it is time to try (after a failure not before RETRY).

    A package that an unfinished update removed is tried at every start: without it nothing can be generated."""
    if engine_binding.from_package(engine_root):
        return []
    state = _state(engine_root)
    waiting = bool(state['failed']) and 0 <= (now or time.time()) - state['failed'] < RETRY
    result = []
    for python in engine_binding._environments(machine, engine_root):
        wanted, have = pins(_environment(python).name), installed(python)
        there = {name for name, _, _ in _records(python)}
        lost = [name for name in state['started'].get(str(python), {}).get('packages', ()) if name in wanted and name not in there]
        behind = [name for name in wanted if name in have and have[name] != wanted[name]]
        if lost or (behind and not waiting):
            result.append((python, [name for name in wanted if name in lost or name in behind]))
    return result


def _listed(record, environment):
    """The files a .dist-info lists, below the environment."""
    base = os.path.normcase(os.path.normpath(str(environment))) + os.sep
    files = []
    for row in csv.reader(io.StringIO((record / 'RECORD').read_text(encoding='utf-8'))):
        path = os.path.normpath(os.path.join(str(record.parent), row[0])) if row else ''
        if os.path.normcase(path).startswith(base):
            files.append(Path(path))
    return files


def _to_disk(paths):
    """Wait until the disk holds these files: a power loss right after they were written can leave them empty."""
    for path in paths:
        for mode in ('r+b', 'rb'):  # Windows flushes only a file open for writing; a read-only file opens only for reading
            try:
                with open(path, mode) as stream:
                    os.fsync(stream.fileno())
                break
            except OSError:
                pass


def _place(source, target):
    """The same file under another name: a link where the disk allows it, a copy elsewhere. It appears whole."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + '.fv-new')
    partial.unlink(missing_ok=True)
    try:
        os.link(source, partial)
    except OSError:
        shutil.copy2(source, partial)
        _to_disk([partial])
    try:
        os.replace(partial, target)
    except OSError:  # held by another program
        partial.unlink(missing_ok=True)
        raise


def _keep(engine_root, python, packages):
    """Keep the files of these packages as they are now. The folder, relative to the engine's."""
    environment = _environment(python)
    name = '%s-%s' % (environment.name, hashlib.sha256(os.path.normcase(str(python)).encode()).hexdigest()[:8])
    folder = io_path(engine_root) / BACKUP / name
    if folder.exists():
        shutil.rmtree(folder)
    for package in packages:
        for _, _, record in _records(python, package):
            for path in _listed(record, environment):
                if path.is_file():  # one that was already gone cannot be kept
                    _place(path, folder / path.relative_to(environment))
    return BACKUP + '/' + name


def _unchanged(kept, path):
    """The file is still the one that was kept: under the same name twice, or the copy made where links are refused."""
    try:
        if os.path.samefile(kept, path):
            return True
        first, second = kept.stat(), path.stat()
        return (first.st_size, first.st_mtime_ns) == (second.st_size, second.st_mtime_ns)
    except OSError:
        return False


def _put_back(engine_root, python, row):
    """The environment has again what it had before the update.

    On Windows a program can hold a library: it can be neither removed nor replaced. A held file that was never
    replaced is already the old one; the others are all put back before a file that refuses is reported."""
    environment, folder = _environment(python), io_path(engine_root) / row['backup']
    kept = {path.relative_to(folder): path for path in folder.rglob('*') if path.is_file()}
    if not kept:
        raise RuntimeError('there is no copy of the previous packages')
    right = {name for name, path in kept.items() if _unchanged(path, environment / name)}
    held = None
    for package in row['packages']:
        for _, _, record in _records(python, package):
            try:
                listed = _listed(record, environment)
            except (OSError, ValueError):
                listed = []  # the install stopped before it wrote the list; the old files go over the new ones
            for path in listed:
                name = path.relative_to(environment)
                if name not in right:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError as error:
                        held = held or error
            if record.relative_to(environment) not in {name.parent for name in right}:
                shutil.rmtree(record, ignore_errors=True)
    for name, path in kept.items():
        if name not in right:
            try:
                _place(path, environment / name)
            except OSError as error:
                held = held or error
    if held is not None:
        raise held


def _loads(engine_root, python, packages, run=None):
    """Whether the files are all there and Python can import them: security software can refuse a new library."""
    if {name.lower() for name in package_files(site_packages(_environment(python)))} & set(packages):
        return False
    options = {}
    if windows():
        from . import launch_view
        options['env'] = launch_view.environment_view(os.environ, launch_view.for_engine(engine_root))
    try:
        result = subprocess_output.run_python(
            [str(python), '-I', '-B', '-c', 'import ' + ','.join(FOLLOWED[name] for name in packages)],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=120, runner=run, **options)
    except (OSError, subprocess.SubprocessError):
        return False
    if result.returncode:
        _note(engine_root, 'The packages do not load: %s' % log_tail(result.stderr, 1500))
    return not result.returncode


def _note(engine_root, text):
    try:
        with (io_path(engine_root) / LOG).open('a', encoding='utf-8') as stream:
            stream.write(text.rstrip() + '\n')
    except OSError:
        pass


def _done(engine_root, state, python, lost=()):
    """Nothing is left to put back. `lost`: packages an earlier update removed and nobody kept; they are still owed."""
    row = state['started'].pop(str(python), None)
    if lost:
        state['started'][str(python)] = dict(packages=list(lost), backup=None)
    _save_state(engine_root, state)
    if row and row.get('backup'):
        shutil.rmtree(io_path(engine_root) / row['backup'], ignore_errors=True)


def recover(engine_root):
    """After a power loss or a crash midway, put the old packages back; the next update replaces them again.

    The new ones are not judged: while the note is there nobody has waited for them to reach the disk, and an empty
    file with an empty list of files would pass for a whole package."""
    state = _state(engine_root)
    for python, row in list(state['started'].items()):
        if not io_path(python).is_file():  # the environment itself is gone, or being made again
            _done(engine_root, state, python)
            continue
        if not row['backup'] or not (io_path(engine_root) / row['backup']).is_dir():
            continue
        _put_back(engine_root, python, row)
        _done(engine_root, state, python, [name for name in row['packages'] if not _records(python, name)])


def unfinished(engine_root):
    """Whether an update of the packages stopped midway and the files it replaced are kept beside it."""
    return any(row['backup'] for row in _state(engine_root)['started'].values())


def _uv_run(engine_root, machine, command, cancelled, deadline=None):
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
    log = root / LOG
    log.parent.mkdir(parents=True, exist_ok=True)
    stopped = []

    def attempt(environment, _name):
        environment = uv_build_environment(command, root, environment)
        with log.open('a', encoding='utf-8') as stream:
            arguments, folder = uv_file_arguments(command)
            child = processes.popen(arguments, cwd=folder, env=environment, stdin=subprocess.DEVNULL,
                                    stdout=stream, stderr=subprocess.STDOUT, supervise=True, start_new_session=True)
            started = time.time()
            try:
                while child.poll() is None:
                    if cancelled is not None and cancelled():
                        stopped.append(True)
                        raise RuntimeError(STOPPED)
                    if time.time() - started > ATTEMPT_LIMIT or (deadline is not None and time.time() > deadline):
                        raise RuntimeError('The package download took too long')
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
            raise RuntimeError(STOPPED) from None
        raise


@plain_errors
def update(engine_root, machine, rows, *, uv, run=None, check=None, out=None, cancelled=None, budget=None):
    """Replace the packages of `rows` (pending) and nothing else. Returns the environments that kept their old ones and
    remembers the failure for RETRY. `run(command, env)` replaces the installer's network run, `check` Python's (tests)."""
    recover(engine_root)
    state = _state(engine_root)
    failed, deadline = [], time.time() + budget if budget else None
    for python, packages in rows:
        if out:
            out(LABEL)
        wanted = pins(_environment(python).name)
        command = [str(uv), 'pip', 'install', '--python', str(python), '--no-deps', *ONLY_WHEELS,
                   *('%s==%s' % (name, wanted[name]) for name in packages)]
        lost = [name for name in packages if not _records(python, name)]
        begun = False
        try:
            if deadline is not None and time.time() > deadline:
                raise RuntimeError('The package download took too long')
            row = dict(packages=packages, backup=_keep(engine_root, python, packages))
            state['started'][str(python)] = row
            _save_state(engine_root, state)
            begun = True
            if run is not None:
                if run(command, os.environ.copy()).returncode:
                    raise RuntimeError('uv failed')
            else:
                _uv_run(engine_root, machine, command, cancelled, deadline)
            have = installed(python)
            if any(have.get(name) != wanted[name] for name in packages) or not _loads(engine_root, python, packages, check):
                raise RuntimeError('The new packages are not whole')
            # Before the old files go: until now a power loss puts those back.
            _to_disk(path for name in packages for _, _, record in _records(python, name)
                     for path in _listed(record, _environment(python)))
            _done(engine_root, state, python)
        except Exception as error:
            _note(engine_root, '%s: %s' % (python, error))
            failed.append(python)
            if begun:
                try:
                    if set(packages) - set(lost):
                        _put_back(engine_root, python, row)
                    _done(engine_root, state, python, [name for name in lost if not _records(python, name)])
                except Exception as problem:  # a file in use, say: `started` stays, and the next start puts them back
                    _note(engine_root, 'The previous packages could not be put back yet: %s' % problem)
            if cancelled is not None and cancelled():
                raise RuntimeError(STOPPED) from error
    if failed:
        state['failed'] = time.time()
        try:
            _save_state(engine_root, state)
        except OSError:
            pass
    elif state['failed']:
        state['failed'] = None
        _save_state(engine_root, state)
    return failed


def _machine(engine_root):
    try:
        value = json.loads((io_path(engine_root) / 'machine.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def pending_at_start(engine_root):
    """Whether a start has packages to replace or to put back. Never raises."""
    try:
        machine = _machine(engine_root)
        if machine is None or engine_binding.from_package(engine_root):
            return False
        from . import engine_install
        if engine_install.read(engine_root)['state'] == 'installing':
            return False
        return bool(pending(engine_root, machine) or unfinished(engine_root))
    except Exception:
        return False


def update_at_start(engine_root, *, out=None, cancelled=None, restore=None, budget=START_BUDGET, waiting=None):
    """The start's own check, while nothing of the installation runs: an update that was offline or stopped midway is
    finished here. A failure never stops the start; its reason is returned. A cancelled start raises, and so does one
    that another program changing the packages kept waiting too long (engine_binding._alone, also for `waiting`)."""
    with engine_binding._alone(engine_root, waiting) as waited:
        if waited and not unfinished(engine_root):      # the other program has done this, and may run from these packages by now
            return None
        try:
            machine = _machine(engine_root)
            recover(engine_root)
            rows = pending(engine_root, machine)
            if rows:
                uv = engine_binding._uv(Path(plain(io_path(engine_root).absolute())), machine, restore)
                update(engine_root, machine, rows, uv=uv, out=out, cancelled=cancelled, budget=budget)
        except Exception as error:
            if cancelled is not None and cancelled():
                raise
            return str(error)
    return None
