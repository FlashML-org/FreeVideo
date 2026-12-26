"""Replace the running FreeVideo.app with the one inside a downloaded DMG.

The DMG is checked and copied next to the running app while the old version
keeps working. Only the final swap waits for the old process to exit, and it
puts the old app back whenever any step of it fails."""
import errno
import logging
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time


MARK = '.FreeVideo-update-'
BACKUP = '.FreeVideo-backup-'  # the name older versions used, still cleaned up
BACKUPS = '.FreeVideo-backup.noindex'  # Spotlight and Launchpad skip folders ending in .noindex
KEPT = '.FreeVideo-earlier.noindex'  # the app the last swap replaced, for going back (update_rollback)
MARGIN_BYTES = 256 * 2**20
HDIUTIL, DITTO, CODESIGN, XATTR = '/usr/bin/hdiutil', '/usr/bin/ditto', '/usr/bin/codesign', '/usr/bin/xattr'

# Plain sh, so the swap does not depend on anything inside the app it replaces.
SWAP_SCRIPT = r'''#!/bin/sh
pid="$1"; app="$2"; staged="$3"; backup="$4"; failure="$5"; inject="$6"
opener="${FREEVIDEO_OPEN:-/usr/bin/open}"
note() { printf '{"reason": "%s", "at": %s}\n' "$1" "$(date +%s)" > "$failure"; }
# The staged app goes when the swap does not happen, except the earlier version kept for going back: that is its only copy.
drop() {
    case "$staged" in "$(dirname "$app")/.FreeVideo-earlier.noindex/"*) ;; *) rm -rf "$staged" ;; esac
}
waited=0
while kill -0 "$pid" 2>/dev/null; do
    waited=$((waited + 1))
    if [ "$waited" -gt 3000 ]; then note "old app did not exit"; drop; exit 1; fi
    sleep 0.2
done
restore() {
    rm -rf "$app"
    if [ -d "$backup" ]; then /bin/mv "$backup" "$app"; fi
    rmdir "$(dirname "$backup")" "$(dirname "$(dirname "$backup")")" 2>/dev/null
    drop
    "$opener" "$app"
}
[ "$inject" = "before_backup" ] && { note "injected failure"; drop; "$opener" "$app"; exit 1; }
if ! { /bin/mkdir -p "$(dirname "$backup")" && /bin/mv "$app" "$backup"; }; then note "could not set the old app aside"; drop; "$opener" "$app"; exit 1; fi
if [ "$inject" = "after_backup" ] || ! /bin/mv "$staged" "$app"; then note "could not put the new app in place"; restore; exit 1; fi
if [ "$inject" = "after_swap" ] || ! "$opener" "$app"; then
    note "the new app did not open"; /bin/mv "$app" "$staged" && restore; exit 1
fi
# A new app that opens and then dies is as bad as one that does not open: it has to stay up for
# STABLE ticks. This is judged from outside, so it also holds for an app that cannot run any code.
tick="${FREEVIDEO_SWAP_TICK:-1}"; stable_need="${FREEVIDEO_SWAP_STABLE:-15}"; appear_max="${FREEVIDEO_SWAP_APPEAR:-60}"
# pgrep reads the pattern as a regular expression, so a folder named "Apps (old)" or "Apps+1" needs escaping.
pattern=$(printf '%s\n' "$app/Contents/MacOS/" | /usr/bin/sed 's/[][\.*^$+?(){}|]/\\&/g')
alive() { "${FREEVIDEO_PGREP:-/usr/bin/pgrep}" -f -- "$pattern" >/dev/null 2>&1; }
stable=0; seen=0; tries=0
watch() {
    while [ "$stable" -lt "$stable_need" ]; do
        if alive; then
            seen=1; stable=$((stable + 1))
        elif [ "$seen" = 1 ]; then
            return
        else
            # Only the wait for the app to appear is limited; once it is up it is never given up on early.
            tries=$((tries + 1))
            if [ "$tries" -gt "$appear_max" ]; then return; fi
        fi
        sleep "$tick"
    done
}
watch
# An app that shows up just as the wait ends is running: never delete it to bring the old one back.
if [ "$stable" -lt "$stable_need" ] && alive; then stable=0; seen=1; watch; fi
if [ "$stable" -lt "$stable_need" ]; then
    note "the new app did not stay open"; /bin/mv "$app" "$staged" && restore; exit 1
fi
# The old app stays until the new launcher has run well; it keeps that one apart for going back (settle).
'''

_LOG = logging.getLogger(__name__)


class MacUpdateUnavailable(ValueError):
    """The app cannot be replaced from here; the release page stays the way to update."""


def current_app(executable=None):
    """The .app bundle the process runs from, or None outside one."""
    try:
        path = Path(executable or sys.executable).resolve()
    except OSError:
        return None
    for parent in path.parents:
        if parent.suffix == '.app' and (parent / 'Contents/MacOS').is_dir():
            return parent
    return None


def moved(executable=None):
    """Whether the app this process runs from was moved since it started: its program is no longer where it was started.
    Nothing can be put in its place then, until it is opened again from where it is now."""
    program = Path(executable or sys.executable)
    if sys.platform != 'darwin' or not any(parent.suffix == '.app' for parent in program.parents):
        return False
    try:
        os.stat(program)
    except FileNotFoundError:
        return True
    except OSError:
        pass
    return False


def replaceable(app=None):
    """Whether this app sits where the launcher may swap it for a new one."""
    app = app or current_app()
    if app is None or 'AppTranslocation' in str(app) or sys.platform != 'darwin' and not os.environ.get('FREEVIDEO_MAC_UPDATE_TEST'):
        return False
    return os.access(app.parent, os.W_OK | os.X_OK) and os.access(app, os.W_OK)


# What each step takes on a working Mac is seconds (a 270 MB app: the image mounts in about a second, the copy 1-2 s, the
# signature check under 1 s). A step that has not finished in these is stuck (a disk image the system keeps checking, a
# volume that does not come back), and the update tries again rather than wait with nothing on the screen.
ATTACH_SECONDS, COPY_SECONDS, VERIFY_SECONDS = 120, 300, 120


def _run(command, run, timeout=COPY_SECONDS):
    return run(command, check=True, capture_output=True, timeout=timeout)


def _plist(app):
    with (app / 'Contents/Info.plist').open('rb') as stream:
        return plistlib.load(stream)


def _size(path):
    return sum(f.stat().st_size for f in Path(path).rglob('*') if f.is_file() and not f.is_symlink())


def clear_stale(app):
    for entry in app.parent.glob(MARK + '*.app'):
        shutil.rmtree(entry, ignore_errors=True)
    settle(app)


def settle(app):
    """Called once a running app has run well: of the versions its swaps set aside the last one is kept for going back,
    while the disk has room; the others go."""
    from .disk_space import free_bytes
    from .update_rollback import EARLIER_ROOM
    for entry in app.parent.glob(BACKUP + '*.app'):
        shutil.rmtree(entry, ignore_errors=True)
    aside, kept = app.parent / BACKUPS, app.parent / KEPT
    try:
        if free_bytes(app.parent) < EARLIER_ROOM:
            shutil.rmtree(kept, ignore_errors=True)
        else:
            swaps = sorted((copy for copy in aside.glob('*/' + app.name) if (copy / 'Contents/Info.plist').is_file()),
                           key=lambda copy: (len(copy.parent.name), copy.parent.name))      # named by the second
            if swaps:
                place = kept / swaps[-1].parent.name
                place.mkdir(parents=True, exist_ok=True)
                os.replace(swaps[-1], place / app.name)
                for other in kept.iterdir():
                    if other != place:
                        shutil.rmtree(other, ignore_errors=True)
    except OSError:
        _LOG.info('The earlier app could not be kept for going back', exc_info=True)
    shutil.rmtree(aside, ignore_errors=True)


def kept_copy(executable, size, mtime_ns, *, waiting=False):
    """The app set aside that ran as `executable`, told by the size and time of that file; None when it is not here.
    `waiting`: one a swap has just set aside, before settle() keeps it for going back."""
    executable = Path(executable)
    app = next((parent for parent in executable.parents if parent.suffix == '.app'), None)
    if app is None:
        return None
    for copy in (app.parent / (BACKUPS if waiting else KEPT)).glob('*/' + app.name):
        try:
            found = (copy / executable.relative_to(app)).stat()
        except OSError:
            continue
        if (found.st_size, found.st_mtime_ns) == (size, mtime_ns):
            return copy
    return None


# What hdiutil says while another program (the search index, a virus check) holds the image: gone in some seconds.
IN_USE, IN_USE_TRIES, IN_USE_PAUSE = (b'Resource busy', b'Resource temporarily unavailable'), 4, 5


def _image_refused(error):
    return isinstance(error, subprocess.CalledProcessError) and error.cmd[0] == HDIUTIL


def _in_use(error):
    return _image_refused(error) and any(word in (error.stderr or b'') + (error.stdout or b'') for word in IN_USE)


def prepare(dmg, app, directory, *, run=subprocess.run, sleep=time.sleep):
    """Copy and check the app inside dmg next to `app`; returns the staged path. A step that is stuck or fails on the
    system's side (a timeout, an I/O error) is let go of and the whole preparation made once more before it raises; an
    image that is in use is waited for, and tried up to three times more."""
    attempt = 0
    while True:
        attempt += 1
        try:
            return _prepare_once(dmg, app, directory, run=run)
        except (subprocess.SubprocessError, OSError) as stuck:
            if _in_use(stuck):
                if attempt >= IN_USE_TRIES:
                    raise
                sleep(IN_USE_PAUSE)
            elif attempt >= 2 or (isinstance(stuck, OSError) and stuck.errno == errno.ENOSPC):
                raise
            elif _image_refused(stuck):
                sleep(IN_USE_PAUSE)         # it may be the same in the words of another language
            _LOG.warning('Preparing the Mac update failed (%s); trying once more', type(stuck).__name__)


def _prepare_once(dmg, app, directory, *, run=subprocess.run):
    """One preparation: copy and check the app inside dmg next to `app`; returns the staged path.

    Nothing here touches the running app. Every failure raises and leaves the
    old version as it was."""
    if not replaceable(app):
        raise MacUpdateUnavailable('This app cannot replace itself where it is installed')
    clear_stale(app)
    staged = app.parent / (MARK + '%d-%d.app' % (os.getpid(), int(time.time())))
    mount = Path(tempfile.mkdtemp(prefix='freevideo-update-mount-'))
    attached = False
    try:
        try:
            _run([HDIUTIL, 'attach', '-readonly', '-nobrowse', '-noautoopen', '-noverify', '-mountpoint', str(mount), str(dmg)], run, ATTACH_SECONDS)
        except (subprocess.SubprocessError, OSError):
            # An attach that timed out may still complete behind us: let go of the mount point before trying again.
            try:
                _run([HDIUTIL, 'detach', '-force', str(mount)], run, 60)
            except (subprocess.SubprocessError, OSError):
                pass
            raise
        attached = True
        apps = sorted(p for p in mount.iterdir() if p.suffix == '.app')
        # Not told by its name: the person may have renamed theirs, which keeps its name. The identifier is checked below.
        if len(apps) != 1:
            raise ValueError('The downloaded image does not contain one app')
        source = apps[0]
        free = shutil.disk_usage(app.parent).free
        if free < _size(source) + MARGIN_BYTES:
            raise OSError(28, 'Not enough free space next to the app')
        _run([DITTO, str(source), str(staged)], run)
    finally:
        if attached:
            try:
                _run([HDIUTIL, 'detach', str(mount)], run, 120)
            except (subprocess.SubprocessError, OSError):
                try:
                    _run([HDIUTIL, 'detach', '-force', str(mount)], run, 120)
                except (subprocess.SubprocessError, OSError):
                    pass
        shutil.rmtree(mount, ignore_errors=True)
    try:
        old, new = _plist(app), _plist(staged)
        if new.get('CFBundleIdentifier') != old.get('CFBundleIdentifier'):
            raise ValueError('The downloaded app is a different application')
        if not (staged / 'Contents/MacOS' / new.get('CFBundleExecutable', '')).is_file():
            raise ValueError('The downloaded app has no executable')
        if sys.platform == 'darwin':
            _run([XATTR, '-dr', 'com.apple.quarantine', str(staged)], run, 120)
        _run([CODESIGN, '--verify', '--deep', '--strict', str(staged)], run, VERIFY_SECONDS)
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    return staged


def activate(staged, app, directory, *, popen=subprocess.Popen, inject=''):
    """Start the swap. It waits for this process to exit, then replaces the app."""
    staged = Path(staged)
    if not (staged / 'Contents/Info.plist').is_file():
        raise FileNotFoundError('The prepared app is missing')
    directory = Path(directory)
    script = directory / 'swap-app.sh'
    script.write_text(SWAP_SCRIPT, encoding='utf-8')
    script.chmod(0o755)
    backup = app.parent / BACKUPS / str(int(time.time())) / app.name
    failure = directory.parent / 'mac-update-failed.json'
    failure.unlink(missing_ok=True)
    with (directory.parent / 'mac-update.log').open('ab') as log:
        return popen(['/bin/sh', str(script), str(os.getpid()), str(app), str(staged), str(backup), str(failure), inject],
                     stdin=subprocess.DEVNULL, stdout=log, stderr=log, close_fds=True, start_new_session=True)
