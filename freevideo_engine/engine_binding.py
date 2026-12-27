"""Move managed editable installs only when an installation switches source."""
import ast
from contextlib import contextmanager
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
from .environments import uv_build_environment, uv_file_arguments, uv_folder
from . import kept_records, monitoring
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


# Seconds between the tries of what reads files that were written a moment ago. On Windows another program (security software,
# the search index) can hold such a file for a while, and one that was deleted stays in its folder until it is let go.
SETTLE_WAITS = (1, 2, 4, 8)


def _settled(action):
    """What `action` returns; one that raises is tried again after each of SETTLE_WAITS, and the last error is raised."""
    for wait in SETTLE_WAITS:
        try:
            return action()
        except Exception:   # noqa: BLE001 - whatever it is, the last try says it
            time.sleep(wait)
    return action()


class RecordFault(RuntimeError):
    """The engine loads from the right folder; only the record beside it is wrong. `held`: nothing speaks against it, the system
    only does not let it be read now."""
    def __init__(self, message, held=False):
        super().__init__(message)
        self.held = held


def _named(folder):
    """The last part of a folder's name for a report, never the user's own name."""
    name = Path(folder).name
    return 'a folder' if not name or os.path.normcase(name) == os.path.normcase(Path.home().name) else name


def _record_fault(python, source):
    """(what is wrong with the record that says which source the environment runs, whether it only cannot be read now);
    ('', False) when it is `source`."""
    environment, found = _environment_folder(python), []
    for pattern in ('Lib/site-packages/freevideo_engine-*.dist-info/direct_url.json',
                    'lib/python3*/site-packages/freevideo_engine-*.dist-info/direct_url.json'):
        found.extend(environment.glob(pattern))
    if not found:
        return 'there is no installation record', False
    names, unread, held = [], [], True
    for record in found:
        try:
            named = editable_source(record)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            number = (getattr(error, 'winerror', None) or error.errno) if isinstance(error, OSError) else None
            unread.append(type(error).__name__ + (' %s' % number if number else ''))
            held = held and isinstance(error, OSError)
            continue
        if named is not None:       # one of another kind of installation speaks for no source
            names.append(named)
    if unread:
        return ('an installation record cannot be read (%s), records: %d' % (', '.join(unread), len(found)),
                held and all(_same_source(name, source) for name in names))
    if len(set(names)) > 1:
        return ('there are %d installation records, for %s' % (len(found), ', '.join(sorted(map(_named, set(names))))), False)
    if not names:
        return 'the installation record is of another kind', False
    return '' if _same_source(names[0], source) else 'the installation record names ' + _named(names[0]), False


def _verify(python, source, run):
    """Raise unless a fresh Python of the environment loads the engine from `source` and the record names it. What failed stands
    on a line of its own: a report hides a path up to the end of its line."""
    def said(reason):
        return '%s\nReason: %s\n%s' % (source, reason, _tail(result))
    result = subprocess_output.run_python([str(python), '-I', '-B', '-c',
                  'import freevideo_engine,sys;print(freevideo_engine.__file__)'],
                 stdin=subprocess.DEVNULL, capture_output=True, timeout=30, runner=run)
    lines = (result.stdout or '').strip().splitlines()
    imported = Path(lines[-1]) if lines else None
    if result.returncode:
        raise RuntimeError(said('Python ended with exit code %s%s' % (result.returncode, ' after it had loaded the engine' if lines else '')))
    if imported is None or not imported.is_absolute():
        raise RuntimeError(said('Python did not say where it loaded the engine from'))
    if not resolved(imported).is_relative_to(resolved(source)):
        raise RuntimeError(said('the engine was loaded from ' + _named(imported.parent.parent)))
    wrong, held = _record_fault(python, source)
    if wrong:
        raise RecordFault(said(wrong), held)


def _runs(python, source, run):
    """Whether the environment loads `source` and nothing but a held record keeps that from being confirmed."""
    try:
        _verify(python, source, run)
        return True
    except RecordFault as fault:
        return fault.held
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError):
        return False


def _install(uv, python, source, run):
    command = [str(uv), 'pip', 'install', '--python', str(python), '--no-deps', '--no-build-isolation',
               '--reinstall-package', 'freevideo-engine', '-e', str(source)]
    command, folder = uv_file_arguments(command)
    options = {'cwd': folder} if folder else {}
    try:
        result = subprocess_output.run_external(command, **options, stdin=subprocess.DEVNULL, capture_output=True, timeout=180,
                                                runner=run)
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError('Editable install failed for %s: %s\n%s' % (python, error, _tail(error))) from error
    if result.returncode:
        raise RuntimeError('Editable install failed for %s (uv exit %s):\n%s' %
                           (python, result.returncode, _tail(result)))
    return _tail(result)


@plain_errors
def _bind(uv, python, source, run, kept=False):
    """`kept`: the files of the installation before are copied aside and can be put back, so what is left of it may be cleared away."""
    uv_tail, again = _install(uv, python, source, run), ''
    try:
        try:
            _settled(lambda: _verify(python, source, run))
        except RecordFault as first:
            # The new version runs: its record is no reason to go back.
            if first.held:
                # Another program still holds it. Taking files away under it could leave neither version whole.
                print('The new version loads; its installation record could not be read yet: ' + str(first), file=sys.stderr, flush=True)
                return
            # One left behind or damaged is written once more, from nothing.
            try:
                if kept:
                    _settled(lambda: _clear(python))
                uv_tail, again = _install(uv, python, source, run), ', installed twice'
                _settled(lambda: _verify(python, source, run))
            except RecordFault:
                raise
            except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as error:
                raise RuntimeError('%s\nThen: %s' % (first, error)) from error
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as error:
        raise RuntimeError('Editable verification failed for %s: %s\nChecked %d times%s\nuv output:\n%s' %
                           (python, error, len(SETTLE_WAITS) + 1, again, uv_tail)) from error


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


def from_package(engine_root):
    """An installation made from an Environment package: its files are checked one by one at every start
    (portable.verify), so the packages in it are not changed here. The engine folder is <root>/engine and the
    package's receipts are in <root>."""
    root = Path(plain(io_path(engine_root).absolute()))
    return any((folder / name).is_file() for folder in (root, root.parent) for name in ('runtime.json', 'portable.json'))


BACKUP = 'launcher/binding-backup'
BINDING_WAIT = 900      # seconds a second program waits for the one that is changing this installation's packages
beside_another = False  # whether this launcher opened beside one that did not answer (modern_launcher.own_name)
_own_journals = {}      # engine folder -> the time stamp of the journal this program wrote last


def _same_folder(engine_root):
    return os.path.normcase(str(plain(io_path(engine_root))))


def _journal_stamp(engine_root):
    try:
        return (io_path(engine_root) / BACKUP / 'journal.json').stat().st_mtime_ns
    except OSError:
        return None


def _older_at_work(engine_root):
    """Whether the launcher beside this one may be in the middle of a change: versions up to 0.7.8 take no lock for it, only
    their journal shows it. One older than BINDING_WAIT was left by a crash, and this program's own by its failure."""
    stamp = _journal_stamp(engine_root) if beside_another else None
    return stamp is not None and stamp != _own_journals.get(_same_folder(engine_root)) and time.time() - stamp / 1e9 < BINDING_WAIT


@contextmanager
def _alone(engine_root, waiting=None):
    """One program at a time changes which source an installation's environments use: two launchers can be open (one whose
    window stopped answering, and the one opened beside it), and the `freevideo` command is a third. Yields whether another
    one had to be waited for; `waiting(True)` is called meanwhile and may raise to stop, `waiting(False)` when it is over. Raises BlockingIOError when the other one
    is still at it after BINDING_WAIT seconds."""
    from .locking import ENGINE_BUSY, runtime_lock
    path, deadline, waited, held = io_path(engine_root) / 'launcher' / 'binding.lock', time.monotonic() + BINDING_WAIT, False, None
    while held is None:
        try:
            lease = runtime_lock(path, inherit=False)
            lease.__enter__()
            held = lease
            if _older_at_work(engine_root):
                held.__exit__(None, None, None)
                held = None
                raise BlockingIOError(ENGINE_BUSY)
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise
            waited = True
            if waiting is not None:
                waiting(True)
            time.sleep(.2)
        except OSError as error:
            # A folder that takes no lock: the change itself says what is wrong with it, or goes on as it did without one.
            print('The installation takes no lock (%s); changing its packages without one.' % error, file=sys.stderr, flush=True)
            break
    try:
        if waited and waiting is not None:
            waiting(False)
        yield waited
    finally:
        if held is not None:
            held.__exit__(None, None, None)


def being_changed(engine_root):
    """Whether another program is changing which source this installation uses right now."""
    def leave(other):
        raise BlockingIOError
    if not (io_path(engine_root) / 'machine.json').is_file():
        return False
    try:
        with _alone(engine_root, leave):
            return False
    except BlockingIOError:
        return True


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


def _clear(python):
    import shutil
    for item in _binding_files(python):
        shutil.rmtree(item) if item.is_dir() else item.unlink()


def _put_back(python, old, backup, run):
    """Replace what the install left with the copies made before it, then check the environment again."""
    if backup is None or not io_path(backup).is_dir():
        raise RuntimeError('there is no copy of the previous installation files')
    environment = _environment_folder(python)
    _clear(python)
    for item in sorted(io_path(backup).iterdir()):
        _copy(item, environment / item.relative_to(io_path(backup)))
    if not _intact(python, old, run, backup):
        raise RuntimeError('the previous installation files were put back but it still does not start')


def _finish(engine_root):
    import shutil
    shutil.rmtree(io_path(engine_root) / BACKUP, ignore_errors=True)


def recover_binding(engine_root, run=subprocess.run, *, waiting=None):
    """A power loss or a crash in the middle of an update left the journal behind: put back what is not intact.

    Returns the descriptions of environments that could not be put back (empty when all is well or nothing was left).
    When it is the journal of an update another program is in the middle of, that one is waited for (see _alone), so what
    follows never starts from half-changed packages."""
    if not binding_unfinished(engine_root):
        return []
    with _alone(engine_root, waiting):
        return _recover_binding(engine_root, run)


def _recover_binding(engine_root, run):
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
            _settled(lambda: _put_back(python, old, row.get('backup'), run))
        except Exception as error:
            failed.append('%s: %s' % (python, error))
    if not failed:
        _finish(engine_root)
    return failed


def binding_unfinished(engine_root):
    return (io_path(engine_root) / BACKUP / 'journal.json').is_file()


@plain_errors
def rebind(engine_root, machine, source, *, uv=None, run=subprocess.run, restore=None, packages=True, out=None,
           cancelled=None, package_run=None, package_check=None, waiting=None):
    """Rebind E/T, verify fresh imports, then atomically record the new source.

    A failure restores every attempted environment whose previous source still
    exists, including a failed uv install that may have partially replaced it.
    A missing uv is restored through `restore(engine_root, system)` when the caller passes one; a failed
    restore stops the update before any environment is touched.
    """
    engine_root = Path(plain(io_path(checked_real_path(engine_root))))
    with _alone(engine_root, waiting) as waited:
        if waited:      # the other program may have recorded something new meanwhile
            machine = json.loads((io_path(engine_root) / 'machine.json').read_text(encoding='utf-8'))
            if packages:    # it may run from these packages by now: they wait for a later start, unless it was stopped midway
                from . import package_updates
                packages = package_updates.unfinished(engine_root)
        return _rebind(engine_root, machine, source, uv=uv, run=run, restore=restore, packages=packages, out=out,
                       cancelled=cancelled, package_run=package_run, package_check=package_check)


def _rebind(engine_root, machine, source, *, uv, run, restore, packages, out, cancelled, package_run, package_check):
    source = Path(plain(resolved(checked_real_path(source))))
    version = source_version(source)
    environments = pending(machine, source)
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
                command, environment, folder = launch_view.execution(command, environment, kwargs.get('cwd'), child_view)
                if folder is not None:
                    kwargs['cwd'] = folder
            kwargs['env'] = environment
        return runner(command, **kwargs)

    run = prepared_run
    if machine.get('source') and _same_source(Path(machine['source']), source):
        # Bound before; a record another program holds just now is no reason to install again, which would fail on it.
        environments = [(python, old) for python, old in environments if old is not None or not _runs(python, source, run)]
    if environments:
        try:
            uv = Path(plain(uv)) if uv is not None else _uv(engine_root, machine, restore)
            if not io_path(uv).is_file():
                raise RuntimeError('The engine\'s uv is missing: ' + str(uv))
        except RuntimeError as error:
            raise RuntimeError('%s\nEnvironments: %s' % (error, ', '.join(str(py) for py, _ in environments))) from error
    updated = dict(machine, source=str(source), engine_version=version)
    attempted = []
    backups = {}
    if environments:
        _recover_binding(engine_root, run)
        rows = []
        for index, (python, old) in enumerate(environments):
            backups[str(python)] = _snapshot(engine_root, python, index)
            rows.append(dict(python=str(python), old=str(old) if old else None, new=str(source),
                             backup=str(backups[str(python)]) if backups[str(python)] else None))
        try:
            journal = io_path(engine_root) / BACKUP / 'journal.json'
            journal.parent.mkdir(parents=True, exist_ok=True)
            monitoring.save(journal, dict(environments=rows), durable=True)
            _own_journals[_same_folder(engine_root)] = _journal_stamp(engine_root)
        except OSError:
            pass
    bind_run = _retrying(run, engine_root)
    try:
        for python, old in environments:
            attempted.append((python, old))
            _bind(uv, python, source, bind_run, kept=old is not None and backups.get(str(python)) is not None)
        if updated != machine:
            save(engine_root / 'machine.json', updated, durable=True)
            kept_records.mend(engine_root)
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
                _settled(lambda: _put_back(python, old, backups.get(str(python)), run))
            except Exception as restore_error:
                rollback.append('Cannot restore %s: %s' % (python, restore_error))
        if not rollback:
            _finish(engine_root)
        raise RuntimeError(shown(str(error) + ('\n' + '\n'.join(rollback) if rollback else ''))) from error
    _finish(engine_root)
    if packages:
        # After the source is bound: a failure here (offline, say) leaves a working installation and is tried again.
        try:
            from . import package_updates
            package_updates.recover(engine_root)
            rows = package_updates.pending(engine_root, updated)
            if rows:
                tool = Path(plain(uv)) if uv is not None else _uv(engine_root, machine, restore)
                package_updates.update(engine_root, machine, rows, uv=tool, run=package_run, check=package_check, out=out,
                                       cancelled=cancelled, budget=package_updates.UPDATE_BUDGET)
        except Exception:
            if cancelled is not None and cancelled():
                raise
    return updated
