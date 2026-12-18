"""Going back to the previous version, and forward again.

Each start notes the build that runs (its executable and the engine source it deployed) in updates/versions.json.
The previous version is the newest earlier product version in that ledger whose executable and engine source are
still complete. Going back keeps the works and settings (they are not part of either), switches the engine source
the installation points at, makes the next start open the previous executable, and skips the version that was left
(updates/rollback.json) so it is not reinstalled at once. A later release is offered as usual. Standard library only.
"""
import json
import os
from pathlib import Path

from .long_paths import io_path

LEDGER = 'versions.json'
STATE = 'rollback.json'
KEEP = 4


def _read(path):
    try:
        return json.loads(io_path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def _updates(root):
    return Path(root) / 'updates'


def _release(value):
    """The ordering identity of a build: product version first, then build time."""
    return dict(product_version=value.get('product_version'), built_at=value.get('built_at'))


def entries(root):
    value = _read(_updates(root) / LEDGER)
    rows = value.get('entries') if isinstance(value, dict) else None
    return [row for row in rows or () if isinstance(row, dict) and isinstance(row.get('revision'), str)
            and type(row.get('built_at')) is int and isinstance(row.get('exe'), str)]


def _tree_bytes(path):
    """What a saved engine source takes on disk (counted once, when the build is noted)."""
    total = 0
    try:
        for directory, _, files in os.walk(io_path(path) if path else os.devnull):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(directory, name))
                except OSError:
                    pass
    except OSError:
        pass
    return total


def note_run(root, build, exe, source, *, candidate=None):
    """Remember that this build ran from `exe` with the engine source in `source`; the last KEEP builds stay."""
    from .monitoring import save
    exe = os.path.abspath(exe)
    try:
        found = os.stat(io_path(exe))
    except OSError:
        return
    row = dict(revision=build['revision'], built_at=build['built_at'], exe=exe, size=found.st_size,
               mtime_ns=found.st_mtime_ns, source=str(source) if source else None, source_bytes=_tree_bytes(source))
    if build.get('product_version'):
        row['product_version'] = build['product_version']
    if candidate:
        row['candidate'] = candidate
    # One file holds one build: a file replaced in place under the same name (an AppImage, say) is the new build now,
    # so an older row naming it would start this build while switching the engine to the older one.
    rows = [r for r in entries(root) if r['revision'] != row['revision'] and not _same_file(r['exe'], exe)]
    rows = sorted(rows + [row], key=lambda r: r['built_at'])
    # Several builds of one version (test builds, a re-published release) must not push the way back out: the newest
    # earlier product version stays whatever else is trimmed, preferring a row whose files are still whole.
    back = _way_back(rows, row)
    rows = rows[-KEEP:] if back is None or back in rows[-KEEP:] else sorted([back] + rows[-(KEEP - 1):],
                                                                            key=lambda r: r['built_at'])
    try:
        _updates(root).mkdir(parents=True, exist_ok=True)
        save(_updates(root) / LEDGER, dict(entries=rows))
    except OSError:
        pass


def _way_back(rows, build):
    """The row previous() would offer from these rows: the newest earlier product version, a whole one first."""
    from .release_notes import older
    now = _release(build)
    earlier = [r for r in sorted(rows, key=lambda r: r['built_at'], reverse=True)
               if r.get('product_version') and r.get('product_version') != build.get('product_version')
               and older(_release(r), now)]
    return next((r for r in earlier if _complete(r)), earlier[0] if earlier else None)


LAUNCHER_FILES = ('FreeVideo.exe', 'FreeVideo-Linux-x86_64.AppImage')


def _launcher_copies(folders):
    """Launcher copies stamped with their build (the copy behind the desktop shortcut that every packaged start
    keeps up to date): (identity, executable) for each, newest build first."""
    from .desktop_shortcut import read_build
    found = []
    for parent in folders:
        try:
            children = sorted(io_path(parent).iterdir())
        except OSError:
            continue
        for folder in children:
            identity = read_build(Path(folder) / 'launcher-build.json')
            exe = next((Path(folder) / name for name in LAUNCHER_FILES if (Path(folder) / name).is_file()), None)
            if identity and exe is not None:
                found.append((identity, exe))
    return sorted(found, key=lambda item: item[0]['built_at'], reverse=True)


def _sources_by_build(folders):
    """Complete engine sources by the build time stamped into them."""
    from .desktop_runtime import source_release
    found = {}
    for parent in folders:
        try:
            children = sorted(io_path(parent).iterdir())
        except OSError:
            continue
        for folder in children:
            if not (Path(folder) / 'launcher-source.json').is_file():
                continue
            stamp = source_release(folder)
            if type(stamp.get('built_at')) is int:
                found.setdefault(stamp['built_at'], (Path(folder), stamp))
    return found


def claim_previous(root, build, *, engine=None):
    """Note the version this build replaced when no earlier version is in the ledger yet: a build from before going
    back existed never noted itself, so the first build that can go back finds it on disk instead. Only a launcher
    copy stamped with its build, together with an engine source stamped with the same build time, is noted; nothing
    is guessed. Returns the row noted, or None."""
    from .release_notes import older
    now = _release(build)
    if not build.get('revision') or previous(root, build) is not None:
        return None
    places = [Path(root) / 'application'] + ([Path(engine) / 'launcher' / 'application'] if engine else [])
    # The installation's own engine source first, as a running version notes it; the launcher folder's copy after.
    sources = _sources_by_build(([Path(engine) / 'launcher' / 'source'] if engine else []) + [Path(root) / 'source'])
    for identity, exe in _launcher_copies(places):
        if identity['revision'] == build['revision'] or identity['built_at'] not in sources:
            continue
        source, stamp = sources[identity['built_at']]
        claimed = dict(identity, product_version=identity.get('product_version') or stamp.get('product_version'))
        if not older(_release(claimed), now) or claimed.get('product_version') == build.get('product_version'):
            continue
        note_run(root, claimed, exe, source)
        row = next((r for r in entries(root) if r['revision'] == claimed['revision']), None)
        if row is not None and _complete(row):
            return row
    return None


def _same_file(a, b):
    # By real path, so a link and the file it names count as one.
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _complete(row):
    """The executable is where it was with the size it had, and the engine source it deployed is whole. A row without
    them (a version that was never noted) is not complete."""
    exe = row.get('exe') if isinstance(row, dict) else None
    if not isinstance(exe, str):
        return False
    try:
        found = os.stat(io_path(exe))
    except OSError:
        return False
    # The same size and, when noted, the same modification time: a different file in that place is not this build.
    if found.st_size != row.get('size') or (type(row.get('mtime_ns')) is int and found.st_mtime_ns != row['mtime_ns']):
        return False
    source = row.get('source')
    return bool(source) and (io_path(source) / 'launcher-source.json').is_file()


def state(root):
    value = _read(_updates(root) / STATE)
    return value if isinstance(value, dict) else {}


def skipped(root):
    """The product version that was left and is not offered again; '' when none."""
    value = state(root).get('skipped')
    return value if isinstance(value, str) else ''


def clear_skip(root):
    """Offer the version that was left again; the way forward back to it stays."""
    from .monitoring import save
    value = state(root)
    if not value.get('skipped'):
        return
    try:
        save(_updates(root) / STATE, dict(value, skipped=''))
    except OSError:
        pass


def fetchable(row):
    """A version that is no longer whole on this computer but came from an update, so its package can be fetched again."""
    candidate = row.get('candidate') if isinstance(row, dict) else None
    return isinstance(candidate, dict) and isinstance(candidate.get('asset'), dict) and not _complete(row)


def downloaded(root, row):
    """The package of a fetchable version is here and checked, so it can be started."""
    from . import launcher_update as update, source_update
    candidate = row.get('candidate') if isinstance(row, dict) else None
    if not isinstance(candidate, dict):
        return False
    try:
        return (source_update.prepared(update.manifest(candidate), root) is not None
                or update.verified(update.executable_path(root, update.manifest(candidate)), candidate['asset']))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def previous(root, build, fetch=False):
    """The version going back would open, or None: the newest earlier product version that is still complete (with
    `fetch`, also one whose package can be downloaded again)."""
    from .release_notes import older
    now = _release(build)
    for row in sorted(entries(root), key=lambda r: r['built_at'], reverse=True):
        if (row.get('product_version') and row.get('product_version') != build.get('product_version')
                and older(_release(row), now) and (_complete(row) or (fetch and fetchable(row)))):
            return row
    return None


def forward(root, build):
    """After going back: the newer version it left, when it is still complete."""
    from .release_notes import older
    left = state(root).get('left')
    if isinstance(left, dict) and older(_release(build), _release(left)) and _complete(left):
        return left
    return None


def aimed(root, build, direction):
    """The product version going 'back' or 'forward' would open, whether or not it is still complete; '' when none."""
    from .release_notes import older
    if direction == 'forward':
        left = state(root).get('left')
        value = left.get('product_version') if isinstance(left, dict) else None
        return value if isinstance(value, str) else ''
    now = _release(build)
    for row in sorted(entries(root), key=lambda r: r['built_at'], reverse=True):
        if row.get('product_version') and row.get('product_version') != build.get('product_version') and older(_release(row), now):
            return row['product_version']
    return ''


def kept(root, build):
    """What the cleanup after an update must leave alone so the way back and the way forward stay: the executables
    and engine sources of the previous version and of the one just left, as paths."""
    rows = [row for row in (previous(root, build), forward(root, build)) if row]
    return dict(exes=[Path(row['exe']) for row in rows], sources=[Path(row['source']) for row in rows if row.get('source')])


def noted(root, build):
    """This build's own ledger row when it is complete, else None. A switch needs it: it is the way back to here if
    the other version does not start, and the way forward from there."""
    row = next((r for r in entries(root) if r['revision'] == build.get('revision')), None)
    return row if row is not None and _complete(row) else None


def view(root, build):
    """What the version page shows: {'back': version or None, 'forward': version or None, 'skipped': version}.
    Nothing is offered until this build is noted."""
    here = noted(root, build) is not None
    back, ahead = (previous(root, build, fetch=True), forward(root, build)) if here else (None, None)
    loaded = [r for r in (back, ahead) if r and not fetchable(r)]
    return dict(back=back.get('product_version') if back else None, forward=ahead.get('product_version') if ahead else None,
                skipped=skipped(root), back_download=bool(back and fetchable(back)),
                back_download_bytes=(back['candidate']['asset'].get('bytes') if back and fetchable(back)
                                     and type(back['candidate']['asset'].get('bytes')) is int else 0),
                bytes=sum(r['size'] + (r.get('source_bytes') if type(r.get('source_bytes')) is int else 0) for r in loaded))


def go(root, build, target, *, switch_engine, launch):
    """Open `target` (a ledger row) next, leaving `build`. The engine switch and the launch are the caller's;
    nothing here changes before the target is checked complete. A newer version left behind is remembered so the
    way forward stays, and the left version is skipped only when going back."""
    from .monitoring import save
    whole = _complete(target)
    if not whole and not (fetchable(target) and downloaded(root, target)):
        raise FileNotFoundError('The other version is no longer complete on this computer')
    mine = noted(root, build)
    if mine is None:
        raise RuntimeError('This version is not noted yet, so a switch could not come back to it')
    back = target['built_at'] < build['built_at']

    def stay():
        # This version keeps running: its own engine source goes back in place, however far the switch went.
        try:
            switch_engine(mine['source'])
        except Exception:
            pass
    try:
        if whole:
            switch_engine(target['source'])     # a fetched package brings its own engine source when it starts
    except BaseException:
        stay()
        raise
    # From here the engine points at the other version: anything that fails before it has started (writing the
    # note of the switch, a full disk, the launch itself) puts this version back as it was.
    withdraw, withdrawn = _updates(root) / 'active.json', None
    try:
        save(_updates(root) / STATE, dict(left=mine, skipped=build.get('product_version') or '' if back else ''))
        try:
            record = _read(withdraw) or {}
            if record.get('next_start') is True:
                withdrawn = record
                io_path(withdraw).unlink()
        except OSError:
            pass
        # The other version, and the later update back to this one, are a fresh start: the note that this build already
        # ran its engine update after an update must not make that later update skip it.
        marker = io_path(_updates(root) / 'resumed.json')
        try:
            kept = marker.read_bytes()
        except OSError:
            kept = None
        marker.unlink(missing_ok=True)
        try:
            return launch(target)
        except BaseException:
            if kept is not None:      # this version stays, so its note stays too
                marker.write_bytes(kept)
            raise
    except BaseException:
        # The other version did not start: this one stays, with its own engine source and no note of a switch.
        stay()
        try:
            io_path(_updates(root) / STATE).unlink()
        except OSError:
            pass
        if withdrawn is not None:
            try:
                save(withdraw, withdrawn)  # the install waiting for the next start is waiting again
            except OSError:
                pass
        raise


def launch_row(row, root, *, popen=None):
    """Start a ledger row's executable. A row that came from the update cache starts as an approved update
    marked as a way back, so the original shortcut keeps opening it (an older approved build is otherwise
    never forwarded to); the original executable simply starts itself."""
    from . import execution_paths, launcher_update as update
    from .monitoring import save
    active = _updates(root) / 'active.json'
    candidate = row.get('candidate')
    if candidate:
        process = update.launch_download(candidate, root, popen=popen)
        save(active, dict(approved=True, candidate=update.manifest(candidate), rollback=True))
        return process
    from .linux_bundle import child_environment
    import subprocess
    path = Path(row['exe'])
    kwargs = dict(cwd=path.parent, env=dict(child_environment(), FREEVIDEO_LAUNCHER_HOME=str(Path(root).resolve())), close_fds=True)
    if os.name == 'nt':
        kwargs['creationflags'] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs['start_new_session'] = True
    process = (popen or execution_paths.popen)([str(path)], **kwargs)
    save(active, dict(approved=False, rollback=True))
    return process
