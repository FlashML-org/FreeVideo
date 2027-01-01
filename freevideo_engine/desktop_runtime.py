"""Desktop orchestration and durable source deployment; independent of widgets."""
import errno
import hashlib
import json
import os
import re
from pathlib import Path
import queue
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid

from . import __version__, launch_view, processes
from .monitoring import save
from .long_paths import io_path, resolved, plain, plain_text, plain_errors
from .system import install_root, windows


def parse_progress_line(line):
    """Decode the worker's UI protocol; ordinary terminal output stays a log."""
    if line.startswith('{'):
        try:
            message = json.loads(line)
            if message.get('event') == 'freevideo_ui':
                return message
            if message.get('event') == 'local_model_progress':
                return local_model_ui(message)
        except (ValueError, AttributeError):
            pass
    return None


def launcher_root():
    if os.environ.get('FREEVIDEO_LAUNCHER_HOME'):
        return Path(os.environ['FREEVIDEO_LAUNCHER_HOME'])
    if sys.platform == 'darwin':
        return Path.home() / 'Library/Application Support/FreeVideo/launcher'
    home = os.environ.get('LOCALAPPDATA') or str(Path.home())
    return Path(home) / 'FreeVideo-launcher'


def foreign_environment(root):
    """Whether an x64 environment is installed on a Windows on Arm computer."""
    from .environments import WINDOWS_ARM64_PYTHON, environment_native_arm64, windows_arm64
    folder = Path(root) / 'envs' / 'unified'
    return windows_arm64() and io_path(folder).is_dir() and not environment_native_arm64(folder, WINDOWS_ARM64_PYTHON)


NOTICE_FILES = ('LICENSE', 'NOTICE', 'THIRD_PARTY_NOTICES.md')


def _languages_left_out(root):
    from .i18n import carried
    folder = root / 'web/locales'
    return {folder / name for name in carried(folder)}


def source_files(root):
    from freevideo_source_bootstrap import TOUR_FILES
    names = ['pyproject.toml', 'README.md', 'MANIFEST.in',
             'freevideo', 'setup.sh', 'test.sh',
             'freevideo.ps1', 'setup.ps1', 'test.ps1', 'freevideo.cmd', 'setup.cmd', 'test.cmd',
             'scripts/bootstrap_linux.sh', 'scripts/windows_app.py', 'scripts/build_windows.py',
             'scripts/check_installation.py', 'scripts/build_launcher_notices.py']
    # Older deployed Windows payloads may predate the optional Mac entry points.
    files_optional = ('scripts/build_macos.py', 'scripts/macos_app.py',
                      'freevideo_source_bootstrap.py', 'freevideo_ed25519.py', 'freevideo_update_keys.py',
                      'scripts/source_build.py', 'scripts/build_source_delta.py', 'scripts/sign_update_manifest.py',
                      'scripts/prune_qt_bundle.py', 'scripts/deduplicate_bundle_data.py', 'scripts/pyi_rth_bundle_data.py')
    names += [name for name in files_optional if (root / name).is_file()]
    # Notice and licence files are carried when present; a launcher never fails to start without one.
    names += [name for name in NOTICE_FILES if (root / name).is_file()]
    names += ['web/vendor/three/LICENSE'] if (root / 'web/vendor/three/LICENSE').is_file() else []
    files = [root / name for name in names]
    files += [p for folder in ('freevideo_engine', 'constraints', 'web')
              for p in (root / folder).rglob('*')
              if p.is_file() and (not p.relative_to(root).as_posix().startswith('web/assets/tour/') or p.relative_to(root).as_posix() in TOUR_FILES) and (p.suffix in ('.py', '.json', '.txt', '.ps1', '.sh', '.js', '.css', '.svg', '.png', '.ico', '.qml',
                                             '.woff2', '.otf', '.webp')
                 or folder == 'web' and (p.relative_to(root).as_posix() in TOUR_FILES or p.parent.name == 'tutorial' and p.suffix == '.mp4'))]
    # The small preview decoder's weights are the one binary file the engine reads from its own folder.
    decoder = root / 'freevideo_engine/frame_preview_decoder.safetensors'
    files += [decoder] if decoder.is_file() else []
    return sorted(set(files) - _languages_left_out(root))


# What the launcher's modules read outside freevideo_engine: the words of each language (i18n), the limits on the parts
# of a long video (chain_plan), and the versions an installation's packages are held to (environments.constraints_file):
# without those package_updates finds nothing to update.
OUTSIDE = ('web/locales/*.json', 'web/locales/packed.txt', 'web/chain_rules.js', 'constraints/*.txt')


def package_data_files(root):
    """Resources also read by the frozen GUI itself, outside engine-source. The model code package is setup's only.

    Its modules find a file by their own place, so one they read from another folder (OUTSIDE) is packaged there too."""
    pictures = root / 'freevideo_engine/assets'      # what the launcher's own pages show
    outside = [p for pattern in OUTSIDE for p in root.glob(pattern) if p.is_file()]
    left_out = _languages_left_out(root)
    return sorted([p for p in outside if p not in left_out] + [p for p in (root / 'freevideo_engine').rglob('*')
                  if p.is_file() and p.name != 'model_code.tar.gz.json' and (p.suffix in ('.json', '.ps1', '.svg', '.png', '.ico', '.qml')
                     or p.suffix == '.webp' and p.is_relative_to(pictures) or p.name == 'build-version.txt' or (p.suffix == '.txt' and 'licenses' in p.parts))])


def compare_source(bundled, installed):
    """Compare deployed code, ignoring the per-installation ComfyUI binding: True when it is the same, False when a
    file differs or is missing, None when a file could not be read (another program holding it), which says nothing
    about the code.

    Read source only: neither editable metadata nor an old receipt is proof
    that the running launcher and the selected engine contain the same code.
    """
    bundled, installed = _instead(resolved(bundled)), resolved(installed)
    if bundled == installed:
        return True
    try:
        for path in source_files(bundled):
            if path.name == 'comfyui.json' or path.relative_to(bundled).as_posix() in NOTICE_FILES:
                continue
            other = installed / path.relative_to(bundled)
            if not other.is_file() or path.read_bytes() != other.read_bytes():
                return False
        return True
    except OSError:
        return None


def matching_source(bundled, installed):
    """The same deployed code (compare_source); code that could not be read counts as different."""
    return compare_source(bundled, installed) is True


def source_release(source):
    """The product version, build time and build number stamped into an engine source.

    A source checkout has no stamp and returns an empty identity."""
    from .release_notes import product_version
    try:
        stamp = json.loads((io_path(source) / 'freevideo_engine' / 'build-identity.json').read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(stamp, dict):
        return {}
    result = {}
    if product_version(stamp.get('product_version')):
        result['product_version'] = stamp['product_version']
    if type(stamp.get('built_at')) is int and stamp['built_at'] > 0:
        result['built_at'] = stamp['built_at']
    if isinstance(stamp.get('version'), str) and len(stamp['version']) <= 64:
        result['version'] = stamp['version']
    return result


def check_launcher_dependencies():
    """Exercise the native process extension, including inside the frozen EXE."""
    import psutil
    process = psutil.Process(os.getpid())
    if process.create_time() <= 0 or process.memory_info().rss <= 0:
        raise RuntimeError('Launcher process inspection returned invalid counters')
    return dict(psutil_version=psutil.__version__, process_inspection=True)


def check_launcher_reopen(destination):
    """Smoke an existing installation's history path without user files or GPU work."""
    dependencies = check_launcher_dependencies()
    from .compatibility import check_installation
    from .resource_history import ResourceHistory
    import platform
    with tempfile.TemporaryDirectory(prefix='reopen-', dir=destination) as folder:
        root = Path(folder)
        identity = dict(gpu_uuid='GPU-LAUNCHER-CPU-SMOKE', system=platform.system())
        save(root / 'machine.json', identity)
        history = ResourceHistory(root / 'resource-history.sqlite3')
        attempt = history.begin(identity, {'engine': {'head_chunk': 2, 'steps': 8}},
                                dict(width=1344, height=768, frames=243, steps=8))
        state = check_installation(root)
        if state['level'] != 0 or history.attempt(attempt) is None:
            raise RuntimeError('Launcher reopening misclassified its live process')
        history.finish(attempt, 'cancelled')
    return dict(dependencies, installed_history=True)


@plain_errors
def check_launcher_payload(source, destination):
    """Exercise installation metadata in the actual EXE, without installing anything."""
    from . import installed_files, network
    package = io_path(Path(__file__).parent)
    source, destination = io_path(source), io_path(destination)
    files = package_data_files(package.parent)
    # A missing manifest must fail even if the frozen package contains no data.
    for name in ('dependencies.json', 'bootstrap_versions.json', 'model_files.json', 'prepared_models.json', 'test_prompts.json'):
        json.loads((package / name).read_text(encoding='utf-8'))
    packaged = {path.relative_to(package.parent) for path in files}
    lacking = sorted(path.relative_to(source).as_posix() for path in package_data_files(source) if path.relative_to(source) not in packaged)
    if lacking:
        raise ValueError('The package lacks files its launcher reads: ' + ', '.join(lacking))
    for path in files:
        relative = path.relative_to(package.parent)
        if path.read_bytes() != (source / relative).read_bytes():
            raise ValueError('Packaged resource differs from installation source: ' + str(relative))
    chosen, _ = installed_files.chosen(plain(destination / 'new-install'))
    if io_path(chosen).exists():
        raise ValueError('Launcher smoke inspection created an installation')
    return dict(resources=[p.relative_to(package.parent).as_posix() for p in files],
                model_repo=network.model_spec()['vdn_repo'])


RENAME_WAIT_SECONDS = 8.0


def _held(error):
    """A Windows refusal to rename a folder whose files were just written.

    Error 5 (access denied) and 32 (in use) are what Windows returns while a virus scanner or the
    search indexer still has one of the new files open; it usually lets go within seconds."""
    return windows() and (getattr(error, 'winerror', None) in (5, 32) or isinstance(error, PermissionError))


def _publish_stage(stage, target, complete):
    """Move the finished staging folder to its final name, however Windows treats the rename.

    A held folder is retried for a few seconds. If it stays held, the files are copied into the
    final folder instead (it is created here, so nothing existing is overwritten) and the result
    is checked like any other deployment. Other errors, such as a name that already exists, are
    raised for the caller to handle."""
    deadline = time.monotonic() + RENAME_WAIT_SECONDS
    delay = 0.1
    while True:
        try:
            stage.rename(target)
            return
        except OSError as error:
            if not _held(error) or target.exists():
                raise
            if time.monotonic() + delay < deadline:
                time.sleep(delay)
                delay = min(delay * 2, 1.0)
                continue
            held = error
            break
    try:
        # Plain copies, like the staging itself: no file times or attributes to be refused.
        shutil.copytree(stage, target, copy_function=shutil.copyfile)
        if not complete(target):
            raise OSError('The copied launcher source did not verify')
    except FileExistsError:
        raise
    except OSError:
        shutil.rmtree(target, ignore_errors=True)
        raise held from None


# In the launcher's folder: which package's source was last found whole, file by file, and in which folder.
WHOLE = 'source-whole.json'
# A copy of this launcher's own that turned out not to be what its package holds, and the one written in its place: what was opened with
# the first goes on naming it, and is given the second.
_anew = {}


def _instead(source):
    return _anew.get(source, source)


def _write_anew(source):
    """Writes the package's source beside a copy of it that is not whole. Raises OSError."""
    fresh = _write_source(io_path(sys._MEIPASS) / 'engine-source', None)
    _note_whole(fresh)
    _anew[resolved(source)] = resolved(fresh)
    return io_path(fresh)


def _package():
    """What names this package and no other: its launcher-build.json (with the time it was built); None when it has none."""
    try:
        return hashlib.sha256((io_path(sys._MEIPASS) / 'launcher-build.json').read_bytes()).hexdigest()
    except (OSError, AttributeError):
        return None


def _listing(root):
    """{name: bytes} of every file below a folder, as its folders say it: no file is opened. Raises OSError."""
    found, folders = {}, [('', str(root))]
    while folders:
        prefix, folder = folders.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    if entry.name != '__pycache__':
                        folders.append((prefix + entry.name + '/', entry.path))
                else:
                    found[prefix + entry.name] = entry.stat().st_size
    return found


def source_known_whole(bundle, parent):
    """The folder this package's source was last found whole in, while it still looks it: its record is the one it was written with, and
    every file of that is there as long as the package's, with no module beside them. None: look at every byte (materialize_source).

    For the launcher's window, which would wait while two copies of some thousand files are read, each looked at by the computer's
    protection first. look_again reads them once the window is there, and the page's own code is read before it starts (source_damaged)."""
    try:
        said = json.loads((io_path(launcher_root()) / WHOLE).read_text(encoding='utf-8'))
        package, name = _package(), said['folder']
        if package is None or said['package'] != package or not isinstance(name, str) or Path(name).name != name or not DEPLOYED.fullmatch(name):
            return None
        target = parent / name
        return target if _looks_whole(target, _listing(bundle)) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _looks_whole(target, sizes):
    """The record of a source folder when it is the one the folder is named by, and every file of it is there, as long as in `sizes`, with
    no module beside them; else None. No file but the record is opened. Raises what reading a record raises."""
    rows = _read_record(target)
    if hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:16] != _deployed_identity(target):
        return None
    there = _listing(target)
    if any(name not in there or there[name] != sizes.get(name) for name in rows):
        return None
    if any(name.startswith('freevideo_engine/') and name.endswith('.py') and name not in rows for name in there):
        return None
    return rows


def seems_matching(bundled, installed):
    """matching_source for the launcher's window, which does not wait for two whole copies to be read: source folders of one record that both
    look whole are taken for the same. Anything else is read. The start of FreeVideo reads both in any case (_connect_pages)."""
    try:
        ours, theirs = io_path(resolved(bundled)), io_path(resolved(installed))
        if ours != theirs and _deployed_identity(ours) is not None and _deployed_identity(ours) == _deployed_identity(theirs):
            sizes = _listing(ours)
            rows = _looks_whole(ours, sizes)
            if rows is not None and rows == _looks_whole(theirs, sizes):
                return True
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return matching_source(bundled, installed)


def _note_whole(folder):
    """folder: None when it is not whole, so that the next start reads every byte and writes what is not right anew."""
    try:
        place, package = io_path(launcher_root()) / WHOLE, _package()
        if folder is None or package is None:
            place.unlink(missing_ok=True)
        else:
            save(place, dict(package=package, folder=Path(plain(folder)).name))
    except OSError:
        pass            # the next start takes the time again


def look_again(source):
    """Every byte of the source this launcher works with, for after its window is there; one that is not whole is written anew. Whether it
    is whole; None: not to be said."""
    if not getattr(sys, 'frozen', False) or _deployed_identity(source) is None:
        return None
    target = io_path(source)
    try:
        rows = _read_record(target)
        whole = all(hashlib.sha256((target / name).read_bytes()).hexdigest() == digest for name, digest in rows.items())
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        whole = False
    except OSError:
        return None         # held by another program for a moment: nothing is known
    if not whole:
        _note_whole(None)
        try:
            _write_anew(source)
        except OSError:
            pass            # no room, or no right to write: the next start tries again, and says so
    return whole


def materialize_source(bundle=None, destination=None):
    """A one-file executable's temporary extraction must never back an editable install."""
    own = bundle is None and destination is None
    if bundle is None:
        from .top_level_modules import update_modules
        active = update_modules()[2].ACTIVE
        if active:
            return Path(plain(active['source']))
    if bundle is None and not getattr(sys, 'frozen', False):
        return Path(plain(resolved(__file__).parents[1]))
    bundle = io_path(bundle or Path(sys._MEIPASS) / 'engine-source')
    if own and (known := source_known_whole(bundle, io_path(launcher_root() / 'source'))):
        return Path(plain(known))
    target = _write_source(bundle, destination)
    if own:
        _note_whole(target)
    return target


def _write_source(bundle, destination):
    bundle = io_path(_instead(resolved(bundle)))
    rows = {p.relative_to(bundle).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in source_files(bundle)}
    identity = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:16]
    if (destination is not None and getattr(sys, 'frozen', False) and _deployed_identity(resolved(bundle)) not in (None, identity)
            and resolved(bundle).parent == resolved(launcher_root() / 'source')):
        # The launcher's own copy was only looked at before its window (source_known_whole) and is not what the package holds: an
        # installation is never written from it, where it would pass for whole ever after.
        return _write_source(_write_anew(bundle), destination)
    parent = io_path(destination or launcher_root() / 'source')
    target = parent / (__version__ + '-' + identity)

    def complete(path):
        # A module the record does not name is another version's (source_damaged): that folder is not reused.
        try:
            return path.is_dir() and all((path / p).is_file() and
                hashlib.sha256((path / p).read_bytes()).hexdigest() == digest for p, digest in rows.items()
            ) and not _unrecorded_module(path, rows) and _source_record(path) == rows
        except OSError:
            return False

    if complete(target):
        return Path(plain(target))
    # Written beside a damaged folder of this name before: that copy serves, not one more at every start.
    for again in sorted(parent.glob(target.name + '-' + '[0-9a-f]' * 8)) if target.exists() else ():
        if complete(again):
            return Path(plain(again))
    parent.mkdir(parents=True, exist_ok=True)
    # Not mkdtemp: on Windows its folder is readable only by its owner, and a
    # run as administrator makes Administrators the owner, so the same person's
    # normal runs could no longer read the source. This one inherits the parent's.
    stage = parent / ('source-' + uuid.uuid4().hex)
    stage.mkdir()
    try:
        for relative in rows:
            output = stage / relative
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(bundle / relative, output)
        save(stage / 'launcher-source.json', {'version': __version__, 'sha256': rows})
        while True:
            if target.exists():
                if complete(target):
                    return Path(plain(target))
                # Retain edits and incomplete deployments without overwriting them.
                target = parent / (__version__ + '-' + identity + '-' + uuid.uuid4().hex[:8])
                continue
            try:
                _publish_stage(stage, target, complete)
                return Path(plain(target))
            except OSError as error:
                # Another launcher can publish between exists() and rename().
                # Windows reports ERROR_ALREADY_EXISTS; POSIX uses ENOTEMPTY.
                if error.errno not in (errno.EEXIST, errno.ENOTEMPTY) and getattr(error, 'winerror', None) != 183:
                    raise
                # Recheck the winner's contents, then reuse or choose a new name.
    finally:
        shutil.rmtree(stage, ignore_errors=True)


ENTRY_SCRIPT = 'freevideo.ps1'


def entry_ready(source, name=ENTRY_SCRIPT):
    try:
        return (io_path(source) / name).is_file() and (io_path(source) / name).stat().st_size > 0
    except OSError:
        return False


def _builtin_files(source):
    """What the launcher can put back into a deployed source folder: ({name: sha256}, where(name) -> file).

    Only the launcher's own built-in files (or the verified update overlay) are ever the origin, and each one
    is used only when its hash equals the recorded one; nothing is downloaded. None when there is no such origin."""
    bootstrap = None
    if getattr(sys, 'frozen', False):
        from .top_level_modules import update_modules
        bootstrap = update_modules()[2]
    active = getattr(bootstrap, 'ACTIVE', None)
    if active and resolved(Path(plain(active['source']))) == resolved(Path(plain(source))):
        recorded = {name: row.get('sha256') for name, row in active['manifest']['files'].items()}

        def where(name):
            held = io_path(active['folder']) / 'files' / name
            return held if held.is_file() else io_path(Path(sys._MEIPASS) / 'engine-source') / name
        return recorded, where
    if getattr(sys, 'frozen', False):
        record = json.loads((io_path(source) / 'launcher-source.json').read_text(encoding='utf-8'))
        return dict(record['sha256']), lambda name: io_path(Path(sys._MEIPASS) / 'engine-source') / name
    return None


def _inside(name):
    """A recorded name is a plain relative path of forward-slash parts: no drive, absolute path, '..' or backslash."""
    parts = name.split('/') if isinstance(name, str) else ()
    return bool(parts) and all(part not in ('', '.', '..') and not set(part) & set('\\:') for part in parts)


def _put_back(source, name, recorded, where):
    expected = recorded.get(name)
    if not expected or not _inside(name):
        return False
    origin = where(name)
    if not origin.is_file():
        return False
    data = origin.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        return False
    target = io_path(source) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = target.with_name(target.name + '.' + uuid.uuid4().hex[:8] + '.tmp')
    try:
        stage.write_bytes(data)
        os.replace(stage, target)
    finally:
        stage.unlink(missing_ok=True)
    return True


def restore_entry(source, name=ENTRY_SCRIPT):
    """Put back one entry script that vanished from a deployed source folder after the launcher started.

    The copy comes only from the launcher's own built-in files (or the verified update overlay),
    checked against the recorded hash; nothing is downloaded. Returns whether the script is usable."""
    if entry_ready(source, name):
        return True
    try:
        found = _builtin_files(source)
        if found is None or not _put_back(source, name, *found):
            return False
    except Exception:
        return False
    return entry_ready(source, name)


def restore_missing_files(source):
    """Put back every file of a deployed source folder that is gone (or was emptied), such as one a virus
    scanner removed, so a setup step does not stop on the first file it reads.

    Files that are present are never touched, so edits stay. Returns (restored names, names that could not be
    restored); both are empty when the folder is complete or has no built-in origin to restore from."""
    restored, failed = [], []
    try:
        found = _builtin_files(source)
        if found is None:
            return restored, failed
        empty = hashlib.sha256(b'').hexdigest()
        for name, expected in sorted(found[0].items()):
            try:
                if not _inside(name):
                    failed.append(name)
                    continue
                target = io_path(source) / name
                if target.is_file() and (target.stat().st_size or expected == empty):
                    continue
                (restored if _put_back(source, name, *found) else failed).append(name)
            except OSError:
                failed.append(name)
    except Exception:
        pass
    return restored, failed


def _source_record(source):
    """The files a deployed source folder was written with ({name: sha256}), or None when it has no readable record."""
    try:
        return _read_record(source)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _read_record(source):
    rows = json.loads((io_path(source) / 'launcher-source.json').read_text(encoding='utf-8'))['sha256']
    if not isinstance(rows, dict) or not rows or not all(isinstance(key, str) for key in rows):
        raise ValueError('Not a source record')
    return rows


# The folder materialize_source writes: <parent>/source/<build version>-<16 hex of its record>[-<8 hex>].
DEPLOYED = re.compile(r'.+-([0-9a-f]{16})(?:-[0-9a-f]{8})?')


def _deployed_identity(source):
    """The record's digest a deployed source folder is named after, or None for any other folder (a source checkout)."""
    source = Path(plain(source))
    found = DEPLOYED.fullmatch(source.name)
    return found.group(1) if found and source.parent.name.lower() == 'source' else None


def _unrecorded_module(source, rows):
    """Whether the package in a source folder holds a .py file that `rows` (its record) does not name. Raises OSError."""
    root = str(source)
    for directory, folders, files in os.walk(os.path.join(root, 'freevideo_engine'), onerror=_raise):
        folders[:] = [name for name in folders if name != '__pycache__']
        prefix = os.path.relpath(directory, root).replace(os.sep, '/') + '/'
        for name in files:
            if name.endswith('.py') and prefix + name not in rows:
                return True
    return False


def _raise(error):
    raise error


def source_damaged(source, reference=None):
    """Whether a deployed source folder no longer holds one version's code (#1527, #1563): its record is gone, was not
    the one it was deployed with, or does not describe the folder: a recorded file is gone, a module or data file of the
    package holds something else, or a module that version does not have sits beside them. Modules of two versions in
    one folder end the page's start with an error of their own.

    The package's code and data are read (the start reads them next); every other file is only looked at: it is there,
    with its size when `reference` (the launcher's own deployed source) was written from the same files. A folder that
    materialize_source did not write and that has no record, such as a source checkout, is never damaged, and a file
    another program holds says nothing either way."""
    identity = _deployed_identity(source)
    try:
        rows = _read_record(source)
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        return identity is not None and io_path(source).is_dir()
    except OSError:
        return False
    if identity is not None and hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:16] != identity:
        return True      # a record written later, of whatever the folder held then
    names = [name for name in rows if _inside(name)]
    root = str(io_path(source))
    sizes = {}
    if reference is not None and Path(plain(reference)) != Path(plain(source)) and _source_record(reference) == rows:
        other = str(io_path(reference))
        try:
            sizes = {name: os.stat(os.path.join(other, name.replace('/', os.sep))).st_size for name in names}
        except OSError:
            sizes = {}
    try:
        for name in names:
            # An extended-length (long path) Windows folder takes no forward slashes.
            path = os.path.join(root, name.replace('/', os.sep))
            found = os.stat(path)
            if not stat.S_ISREG(found.st_mode) or (sizes and found.st_size != sizes[name]):
                return True
            if name.startswith('freevideo_engine/') and name.endswith(('.py', '.json')):
                with open(path, 'rb') as stream:
                    if hashlib.sha256(stream.read()).hexdigest() != rows[name]:
                        return True
        if _unrecorded_module(root, rows):
            return True
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        return False
    return False


# What ran inside ComfyUI imported these from it; FreeVideo's own page has none of them.
COMFYUI_MODULES = frozenset(('server', 'folder_paths', 'execution', 'nodes', 'node_helpers', 'latent_preview', 'comfy',
                             'comfy_extras', 'comfy_api', 'comfy_execution', 'app'))


def own_code_broken(output):
    """Whether a start's output ends in FreeVideo's own code not fitting together: a module of its own or a name in one
    is missing, one of its files is not Python, or a module still asks for ComfyUI's. A missing package of the
    environment is not: other code would not bring it."""
    text = output.rsplit('Traceback (most recent call last):', 1)
    if len(text) != 2:
        return False
    files = re.findall(r'^ *File "([^"]+)", line \d+', text[1], re.M)
    final = [line for line in text[1].splitlines() if re.match(r'[A-Za-z_.]*(?:Error|Exception)\b', line)]
    if not files or not final or 'freevideo_engine' not in re.split(r'[\\/]', files[-1]):
        return False
    kind, _, message = final[-1].partition(':')
    if kind in ('SyntaxError', 'IndentationError', 'TabError'):
        return True
    if kind == 'ModuleNotFoundError':
        name = re.search(r"No module named '([^']+)'", message)
        return bool(name) and name.group(1).split('.')[0] in COMFYUI_MODULES | {'freevideo_engine'}
    if kind == 'ImportError':
        return "from 'freevideo_engine" in message
    return kind == 'AttributeError' and "module 'freevideo_engine" in message


def preflight_json(output):
    decoder = json.JSONDecoder()
    for offset, character in enumerate(output):
        if character == '{':
            try:
                value, _ = decoder.raw_decode(output[offset:])
                if isinstance(value, dict) and 'inventory' in value and 'policy_estimate' in value:
                    return value
            except ValueError:
                pass
    raise ValueError('No complete setup plan was returned; inspect the retained launcher log.')


def local_model_ui(message):
    phase = message.get('phase')
    done, total = message.get('done_bytes', 0), message.get('total_bytes', 0)
    rate = message.get('bytes_per_second')
    label = {'scan': 'Find existing models', 'verify': 'Verify local model', 'copy': 'Copy local model',
             'link': 'Reuse local model', 'ready': 'Existing models checked'}.get(phase, 'Check local models')
    detail = message.get('file', '')
    scanned = done if phase == 'scan' else 0
    if phase == 'scan':
        detail = '%d files / folders scanned' % done
        done = 0
    elif phase in ('verify', 'copy'):
        detail = '%.1f / %.1f MiB · %.1f MiB/s · %s' % (done/2**20, total/2**20, (rate or 0)/2**20, detail)
    return dict(kind='task_end' if phase == 'ready' else 'progress', key='local-models',
                activity={'verify': 'check', 'copy': 'copy', 'scan': 'note'}.get(phase, ''),
                name=((message.get('name') or message.get('file', '')) if phase in ('verify', 'copy')
                      else 'Finding existing models' if phase == 'scan' else ''), unit='bytes',
                label=label, detail=detail, state='complete' if phase == 'ready' else 'running',
                done=done, total=total, rate=rate, scanned=scanned, elapsed_seconds=message.get('elapsed_seconds', 0),
                remaining_seconds=(total-done)/rate if total and rate and phase in ('verify', 'copy') else None)


def start_failure_note(failure, command, source):
    """One line for a child that could not be started: the system's error number and the files it was given."""
    code = getattr(failure, 'winerror', None)
    parts = ['The task could not be started']
    if isinstance(code, int):
        parts.append('Windows error %d' % code)
    elif isinstance(failure.errno, int):
        parts.append('error %d' % failure.errno)
    if failure.filename:
        parts.append('path %s' % failure.filename)
    if command:
        parts.append('program %s' % command[0])
    parts.append('folder %s' % source)
    return ', '.join(parts)


class Runner:
    def __init__(self, source, events, logs=None):
        self.source, self.events = Path(plain(source)), events
        self.logs = Path(plain(logs or launcher_root() / 'runs'))
        self.process = self.thread = None
        self.heard = False      # whether the process has said anything: it is up then, and what it began it puts back when it is asked to end
        self.cancelled = threading.Event()
        # Why this launcher stopped the run: 'stop' (the Stop button) or 'exit' (closing the launcher); None otherwise.
        self.stop_reason = None
        self.lock = threading.Lock()

    @property
    def busy(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, action, root, arguments):
        if self.busy:
            raise RuntimeError('A launcher task is already running')
        self.cancelled.clear()
        self.stop_reason = None
        self.thread = threading.Thread(target=self._run, args=(action, Path(root), list(arguments)), daemon=True)
        self.thread.start()

    def cancel(self, reason='stop'):
        if not self.cancelled.is_set():
            self.stop_reason = reason
        self.cancelled.set()
        def stop():
            with self.lock:
                if self.process is not None:
                    processes.stop(self.process, at_work=self.heard or None)
        threading.Thread(target=stop, daemon=True).start()

    def _run(self, action, root, arguments):
        from .keep_awake import work
        with work('setup', root=root):
            self._run_awake(action, root, arguments)

    def entry_script(self):
        """The file in the source folder that command() starts, or None when it starts no script."""
        if windows():
            return ENTRY_SCRIPT
        return None if sys.platform == 'darwin' else 'freevideo'

    def command(self, root, arguments):
        powershell = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        return [str(powershell), '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                str(self.source / 'freevideo.ps1'), '--root', str(root), *arguments]

    def environment(self, root):
        from .linux_bundle import child_environment
        values = dict(child_environment(), PYTHONUTF8='1', PYTHONIOENCODING='utf-8', NO_COLOR='1', FREEVIDEO_UI_EVENTS='1')
        if foreign_environment(root):
            # Setup makes this environment again, and Windows cannot delete the folder of the Python that runs setup.
            values['FREEVIDEO_FORCE_BOOTSTRAP'] = '1'
        return values

    def prepare(self, action, root, env, progress):
        return env

    def _run_awake(self, action, root, arguments):
        run = io_path(self.logs) / (time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + uuid.uuid4().hex[:8])
        code, output, error = None, '', None
        # what a report can say when the child left no text: how much it printed, and what stopped the run
        lines, failed_with, winerror, command, refused = 0, None, None, None, None
        started = time.monotonic()
        try:
            run.mkdir(parents=True)
            command = self.command(root, arguments)
            entry = self.entry_script()
            # Only a command that really starts the script needs it (the ComfyUI host runs from Python directly).
            if entry and str(self.source / entry) in command and not restore_entry(self.source, entry):
                raise RuntimeError('FreeVideo could not find %s in %s' % (entry, plain(self.source)))
            restored, unrestored = restore_missing_files(self.source)
            restore_note = ''
            if restored or unrestored:
                restore_note = 'Source files missing from %s: restored %d%s' % (plain(self.source), len(restored),
                    ('; could not restore ' + ', '.join(unrestored[:5])) if unrestored else '')
            save(run / 'status.json', dict(action=action, command=command, root=str(root), status='running'))
            self.events.put(('started', plain(run)))
            env = self.environment(root)
            with (run / 'launcher.log').open('w', encoding='utf-8', buffering=1) as log:
                if restore_note:
                    log.write(json.dumps({'event': 'source_files', 'message': restore_note}) + '\n')
                def plain_message(value):
                    if isinstance(value, str):
                        return plain_text(value)
                    if isinstance(value, dict):
                        return {key: plain_message(item) for key, item in value.items()}
                    if isinstance(value, list):
                        return [plain_message(item) for item in value]
                    return value

                def progress(message):
                    nonlocal output
                    message = plain_message(message)
                    line = json.dumps(message) + '\n'
                    log.write(line)
                    output = (output + line)[-2 * 1024 * 1024:]
                    self.events.put(('log', line))
                    if message.get('event') == 'freevideo_ui':
                        self.events.put(('progress', message))
                env = self.prepare(action, root, env, progress)
                view = launch_view.for_engine(root)
                env = launch_view.environment_view(env, view)
                if self.cancelled.is_set():
                    raise RuntimeError('Stopped; files retained')
                with self.lock:
                    # External Python must not inherit the frozen GUI's DLL
                    # directory. Restore it immediately for subsequent Tk loads.
                    dll_directory = None
                    if getattr(sys, 'frozen', False) and windows():
                        import ctypes
                        buffer = ctypes.create_unicode_buffer(32768)
                        ctypes.windll.kernel32.GetDllDirectoryW(len(buffer), buffer)
                        dll_directory = buffer.value
                        ctypes.windll.kernel32.SetDllDirectoryW(None)
                    self.heard = False
                    try:
                        self.process = processes.popen(command, cwd=self.source, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
                            start_new_session=True, supervise=True)
                    except OSError as failure:
                        refused = failure   # only the system's refusal to start the child gets the start note
                        raise
                    finally:
                        if dll_directory is not None:
                            ctypes.windll.kernel32.SetDllDirectoryW(dll_directory)
                    process = self.process
                    if processes.start_note(process):
                        log.write(json.dumps({'event': 'process_start', 'message': processes.start_note(process)}) + '\n')
                    if self.cancelled.is_set():
                        processes.stop(process)
                for line in process.stdout:
                    lines += 1
                    self.heard = True
                    line = launch_view.line_back(plain_text(line), view)
                    log.write(line)
                    output = (output + line)[-2 * 1024 * 1024:]
                    self.events.put(('log', line))
                    message = parse_progress_line(line)
                    if message is not None:
                        message = plain_message(message)
                        if message.get('kind') == 'failure' and isinstance(message.get('error'), str):
                            error = message['error']
                        self.events.put(('progress', message))
                code = process.wait(timeout=15)
                process.stdout.close()
        except BaseException as failure:
            failed_with = type(failure).__name__
            error = plain_text(repr(failure))
            if failure is refused:
                # The system refused to start the child, so repr() alone names neither the code nor the path
                # it refused; a report that keeps only the first lines must still say both.
                winerror = getattr(failure, 'winerror', None)
                error += plain_text('\n' + start_failure_note(failure, command, self.source))
            detail = plain_text('\n' + traceback.format_exc())
            output += detail
            try:
                with (run / 'launcher.log').open('a', encoding='utf-8') as log:
                    log.write(detail)
            except OSError:
                pass
            self.events.put(('log', error + '\n'))
            if self.process is not None:
                processes.stop(self.process, at_work=self.heard or None)
        finally:
            result = dict(action=action, status='cancelled' if self.cancelled.is_set() else 'complete' if code == 0 else 'failed',
                returncode=code, error=error, wall_seconds=time.monotonic()-started, root=str(root), log=plain(run),
                lines=lines, failed_with=failed_with, winerror=winerror)
            if self.cancelled.is_set():
                # This launcher stopped it: what setup printed on the way out (its interruption) is not a failure.
                result.update(stopped_by='launcher', stop_reason=self.stop_reason or 'stop')
            try:
                save(run / 'status.json', result)
            except OSError as failure:
                result.update(status='failed', error=plain_text(failure))
            with self.lock:
                self.process = None
            self.events.put(('done', dict(result, output=output)))
