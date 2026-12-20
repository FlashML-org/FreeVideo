"""A Finder shortcut to a retained native app; no scripts or global installation."""
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

from .desktop_shortcut import digest, read_build
from .monitoring import save

# Written when the retained copy cannot be verified; the diagnostic report includes it.
FAILURE = 'launcher/desktop-shortcut-failure.json'


class VerificationFailed(OSError):
    """The retained copy of the app could not be verified, twice."""


def desktop_directory():
    from PySide6.QtCore import QStandardPaths
    value = QStandardPaths.writableLocation(QStandardPaths.DesktopLocation)
    if not value:
        raise OSError('macOS could not locate your desktop folder')
    return Path(value)


def application():
    executable = Path(sys.executable).resolve()
    if not getattr(sys, 'frozen', False) or len(executable.parents) < 3:
        raise OSError('Open FreeVideo.app to create its desktop shortcut')
    app = executable.parents[2]
    try:
        info = plistlib.loads((app / 'Contents/Info.plist').read_bytes())
    except (OSError, ValueError) as error:
        raise OSError('The FreeVideo application bundle is incomplete') from error
    if (app.suffix != '.app' or info.get('CFBundleIdentifier') != 'org.flashml.FreeVideo'
            or (app / 'Contents/MacOS' / info.get('CFBundleExecutable', '')).resolve() != executable):
        raise OSError('The running executable does not belong to FreeVideo.app')
    return app, executable


def _mount_type(path):
    """File system type of the volume holding `path`, e.g. 'apfs' or 'exfat'; '' when unknown."""
    try:
        out = getattr(subprocess.run(['/sbin/mount'], capture_output=True, timeout=10), 'stdout', b'') or b''
        text = out.decode('utf-8', 'replace') if isinstance(out, bytes) else str(out)
    except (OSError, subprocess.SubprocessError):
        return ''
    best = ('', '')
    for line in text.splitlines():
        before, _, rest = line.partition(' on ')
        # The options sit at the end of the line; a volume name may itself contain ' ('.
        point, _, tail = rest.rpartition(' (')
        if point and (path == point or path.startswith(point.rstrip('/') + '/')) and len(point) >= len(best[0]):
            best = (point, tail.split(',')[0].strip())
    return best[1]


# Every start of the Mac launcher checks the retained copy (needs_update_first → ensure_shortcut), so a check that does not
# finish is given no longer than this: it is not a verdict on the copy (the content comparison decides), and a long wait would
# only hold the start up.
CODESIGN_SECONDS = 30
# A shortcut that points at the app itself (its copy would not verify) tries the copy again after this long, not at every start.
RETRY_SECONDS = 24 * 3600


def _codesign(path):
    """(returncode, stderr text) of a strict deep verification, or (None, reason) when it did not run."""
    try:
        result = subprocess.run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(path)],
                                capture_output=True, timeout=CODESIGN_SECONDS)
    except subprocess.TimeoutExpired:
        return None, 'codesign timed out'
    except (OSError, subprocess.SubprocessError) as error:
        return None, 'codesign could not run: ' + str(error)[:200]
    stderr = getattr(result, 'stderr', b'') or b''
    if isinstance(stderr, bytes):
        stderr = stderr.decode('utf-8', 'replace')
    return result.returncode, str(stderr).strip()[:1000]


def _tree(path):
    """What a bundle holds, by relative name: a file's size, a link's target, a folder; the stray `._*` and `.DS_Store`
    files a copy on a foreign volume gets are left out."""
    found = {}
    for entry in sorted(Path(path).rglob('*')):
        if entry.name.startswith('._') or entry.name == '.DS_Store':
            continue
        name = str(entry.relative_to(path))
        if entry.is_symlink():
            found[name] = ('link', os.readlink(entry))
        elif entry.is_dir():
            found[name] = ('folder', 0)
        else:
            found[name] = ('file', entry.stat().st_size)
    return found


def _stray(path):
    """The `._*` and `.DS_Store` files in a copied bundle (what a copy onto a non-APFS volume leaves beside its files)."""
    try:
        return [p for p in Path(path).rglob('*') if p.name.startswith('._') or p.name == '.DS_Store']
    except OSError:
        return []


def check_application(path, executable, source=None, sealed=None):
    """None when the bundle at `path` is a verified copy of `executable`, else what failed.

    The copy is the running app's own content: every file there at its size, every link at its target, and the executable
    byte for byte. That is what makes the copy trustworthy. The signature (ad-hoc, a seal of the files and no more) is
    asked in addition: a definite "no" counts only when the running app itself passes, since a copy cannot be better
    than its source; a check that did not finish (timed out, could not run) is not a verdict on the copy."""
    if not path.is_dir() or path.is_symlink():
        return dict(reason='not a bundle folder')
    if source is not None:
        try:
            want, have = _tree(source), _tree(path)
        except OSError as error:
            return dict(reason='bundle could not be read: ' + str(error)[:200])
        wrong = sorted(name for name in want if have.get(name) != want[name])
        if wrong:
            return dict(reason='copy differs from the running app', differs=wrong[:10], differing=len(wrong))
    try:
        if digest(path / 'Contents/MacOS' / executable.name) != digest(executable):
            return dict(reason='executable differs from the running one')
    except OSError as error:
        return dict(reason='executable could not be read: ' + str(error)[:200])
    code, message = _codesign(path)
    if code is None:
        return None
    if code != 0:
        if source is not None:
            # The running app's own result, asked once per creation.
            sealed = {} if sealed is None else sealed
            if str(source) not in sealed:
                sealed[str(source)] = _codesign(source)
            if sealed[str(source)][0] != 0:
                return None
        return dict(reason='codesign verification failed', codesign_exit=code, codesign_message=message)
    return None


def _failure_record(engine, source, copy, executable, problem, sealed=None):
    """Where verification failed and what the copy sits on, saved for the diagnostic report."""
    record = dict(problem, source_app=str(source), copy_parent=str(copy.parent),
                  copy_volume=_mount_type(str(copy.parent)))
    try:
        record['detritus'] = sorted(str(p.relative_to(copy)) for p in copy.rglob('._*'))[:10] or problem.get('removed_before_retry', [])
    except OSError:
        pass
    # A running app that does not verify itself points at the app, not at copying it.
    code, message = (sealed or {}).get(str(source)) or _codesign(source)
    record['source_codesign_exit'] = code
    record['source_codesign_message'] = message
    try:
        save(Path(engine) / FAILURE, record)
    except OSError:
        pass


def retained_application(engine):
    app, executable = application()
    parent = Path(engine).resolve() / 'launcher/application.noindex'
    # Already running from a retained app; do not copy it again.
    if app.is_relative_to(parent):
        return app
    # The executable contains the frozen Python code. Include the bundle metadata
    # to distinguish packaging changes with the same executable.
    identity = _identity(app, executable)
    target = parent / identity / 'FreeVideo.app'
    def clear():
        try:
            (Path(engine) / FAILURE).unlink()
        except OSError:
            pass
    sealed = {}
    if check_application(target, executable, app, sealed) is None:
        clear()
        return target
    # A damaged copy stays where it is (an app may still run from it) and its repair sits beside it; the shortcut's
    # receipt names the repair, so later starts use it instead of copying the whole app again each time.
    try:
        named = Path(json.loads((Path(engine) / 'launcher/desktop-shortcut.json').read_text(encoding='utf-8'))['target'])
    except (OSError, ValueError, KeyError, TypeError):
        named = None
    if (named is not None and named != target and named.name == 'FreeVideo.app' and named.parent.parent == parent
            and named.parent.name.startswith(identity + '-')
            and check_application(named, executable, app, sealed) is None):
        clear()
        return named
    parent.mkdir(parents=True, exist_ok=True)
    first = None
    for attempt in (1, 2):
        stage = Path(tempfile.mkdtemp(prefix='launcher-', dir=parent))
        try:
            prepared = stage / 'FreeVideo.app'
            # Preserve framework links, permissions and signing resources.
            subprocess.run(['/usr/bin/ditto', str(app), str(prepared)], check=True, capture_output=True, timeout=120)
            problem = check_application(prepared, executable, app, sealed)
            if problem and problem.get('reason') == 'codesign verification failed' and _stray(prepared):
                # A copy onto a volume that is not APFS leaves stray `._*` files that a strict seal check counts as additions.
                stray = _stray(prepared)
                names = sorted(str(p.relative_to(prepared)) for p in stray)[:10]
                for extra in stray:
                    try:
                        extra.unlink()
                    except OSError:
                        pass
                problem = check_application(prepared, executable, app, sealed)
                if problem:
                    problem['removed_before_retry'] = names
            if problem:
                # Copied once more from the start (a copy cut short or disturbed while it was made); then the next
                # step is the shortcut's own (create): it points at the app itself.
                problem = dict(problem, attempt=attempt, **({'first_attempt': first} if first else {}))
                _failure_record(engine, app, prepared, executable, problem, sealed)
                first = problem.get('reason')
                if attempt == 2:
                    raise VerificationFailed('The copied FreeVideo application failed verification')
                continue
            if target.parent.exists():
                target = parent / (identity + '-' + uuid.uuid4().hex[:8]) / 'FreeVideo.app'
            stage.rename(target.parent)
            clear()
            return target
        except subprocess.SubprocessError as error:
            raise OSError('Could not prepare the FreeVideo desktop shortcut') from error
        finally:
            if stage.exists():
                shutil.rmtree(stage)


def _identity(app, executable):
    import hashlib
    return hashlib.sha256((digest(executable) + digest(app / 'Contents/Info.plist')).encode()).hexdigest()


def _original_application():
    """The app the launcher is running from, as a shortcut's target when its copy cannot be verified: only where it will
    stay (not a disk image, not the temporary place Gatekeeper runs a downloaded app from)."""
    app, _ = application()
    if str(app).startswith('/Volumes/') or 'AppTranslocation' in str(app):
        raise OSError('Move FreeVideo.app to your Applications folder, then create the desktop shortcut again')
    return app


def _note_fallback(engine):
    """Say in the failure record (it goes into the diagnostic report) that the shortcut points at the app itself."""
    record = Path(engine) / FAILURE
    try:
        data = json.loads(record.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = {}
    if isinstance(data, dict):
        data['fallback'] = 'the shortcut points at the running app itself, not at a retained copy'
        try:
            save(record, data)
        except OSError:
            pass


def create(engine):
    receipt = Path(engine) / 'launcher/desktop-shortcut.json'
    desktop = desktop_directory().resolve()
    path = desktop / 'FreeVideo.app'
    try:
        previous = json.loads(receipt.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        previous = {}
    if not isinstance(previous, dict):
        previous = {}
    old = Path(previous.get('path', str(path)))
    owned = (old.parent == desktop and old.is_symlink()
             and os.readlink(old) == previous.get('target'))
    if owned:
        from .launcher_update import current_build
        from .release_notes import older
        # build_macos.py adds the stamp as a root data file. PyInstaller puts it
        # in Resources, cross-linked from Frameworks (the bootloader's _MEIPASS).
        identity = read_build(old / 'Contents/Resources/launcher-build.json')
        if not identity:
            identity = read_build(old / 'Contents/Frameworks/launcher-build.json')
        if older(current_build() or {}, identity):
            return dict(previous, status='present')
    unverified = None
    if owned and previous.get('unverified') and Path(previous.get('target', '')).exists():
        # Pointed at the app itself because its copy could not be verified; the same app is not copied again at every start.
        app, executable = application()
        if previous['unverified'] == _identity(app, executable) and time.time() - previous.get('unverified_at', 0) < RETRY_SECONDS:
            return dict(previous, status='present')
    try:
        target = retained_application(engine)
    except VerificationFailed:
        # A copy that does not verify twice: the shortcut points at the app itself rather than ending in an error.
        app, executable = application()
        target, unverified = _original_application(), _identity(app, executable)
        _note_fallback(engine)
    if owned:
        path = old
        if previous['target'] == str(target):
            return dict(previous, status='present')
    else:
        index = 2
        while os.path.lexists(path):
            path = desktop / ('FreeVideo (%d).app' % index)
            index += 1
    if owned:
        stage = desktop / ('FreeVideo-' + uuid.uuid4().hex + '.app')
        try:
            stage.symlink_to(target, target_is_directory=True)
            if not path.is_symlink() or os.readlink(path) != previous.get('target'):
                raise OSError('The desktop shortcut changed while updating; retry to keep the new item')
            os.replace(stage, path)
        finally:
            if stage.is_symlink():
                stage.unlink()
    else:
        # An unrelated file appearing during creation must never be overwritten.
        path.symlink_to(target, target_is_directory=True)
    result = dict(status='created', kind='macos-app-symlink', path=str(path), target=str(target))
    if unverified:
        result['unverified'], result['unverified_at'] = unverified, int(time.time())
    save(receipt, result)
    return result
