"""Going back to the previous version, and forward again.

Each start notes the build that runs (its executable and the engine source it deployed) in updates/versions.json,
and a build's first start also notes the build that ran before it ("from"). The previous version is the one the person
used before updating: the first earlier product version along those "from" notes (a rebuild of the same version is
passed over). When that one is not known or no longer complete, it is the newest earlier product version in the
ledger whose executable and engine source are still complete. Going back keeps the works and settings (they are not part of either), switches the engine source
the installation points at, makes the next start open the previous executable, and skips the version that was left
(updates/rollback.json) so it is not reinstalled at once. A later release is offered as usual, but not installed by itself:
updating by itself stops with a way back (updates/stopped.json) until the person updates or turns it on again. Standard
library only.
"""
import json
import os
from pathlib import Path
import sys
import time

from .long_paths import io_path
from .shared_file import remove

LEDGER = 'versions.json'
LEDGER_COPY = 'versions.kept.json'
STATE = 'rollback.json'
KEEP = 4
EARLIER_ROOM = 10 * 2**30     # the version before the previous one is kept only while its disks have this much free


def _read(path):
    try:
        return json.loads(io_path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def mend_ledger(root):
    """Put the noted versions back from their copy when a power loss damaged the file, or bring the copy up to date."""
    from .kept_records import mend_file
    mend_file(_updates(root) / LEDGER, _updates(root) / LEDGER_COPY)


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


def _last(root):
    """The revision of the build noted as running last (note_run with ran), or None."""
    value = _read(_updates(root) / LEDGER)
    last = value.get('last') if isinstance(value, dict) else None
    return last if isinstance(last, str) else None


NOTES_ITSELF = '0.7.0'


def _opened_since(row, build, root):
    """Whether the version gone back to has been open since, for one from before versions noted themselves. Every start of a
    launcher looks for updates: a list of updates newer than the going back that names `build` or an older version was found
    by an older one, as no version lists itself. A list that names a still newer one, or a line in the log, can be from
    `build` as well, so these count only until `build` opened itself (`stays`). Once seen it is kept with the note of the
    going back (`came_up`): the icon may be pressed again before that version has looked for updates. A version that noted
    itself after the going back ends all this."""
    from .launcher_update import SOURCE_LOG, newer
    from .release_notes import older
    if not row.get('product_version') or not older(_release(row), dict(product_version=NOTES_ITSELF, built_at=None)):
        return False

    def at(name):
        try:
            return os.stat(io_path(_updates(root) / name)).st_mtime_ns
        except OSError:
            return 0
    switched, note = at(STATE), state(root)
    if not note or at(LEDGER) >= switched:
        return False
    if note.get('came_up') is True:
        return True
    listed, found = _read(_updates(root) / 'available.json') if at('available.json') > switched else None, False
    if isinstance(listed, dict):
        try:
            found = not newer(listed, build)
        except (TypeError, ValueError, KeyError):
            listed = None
    if not found and note.get('stays') is not True:
        found = isinstance(listed, dict) or at(SOURCE_LOG) > switched
    if note.get('came_up' if found else 'stays') is not True:
        _add_to_note(root, dict(note, **{'came_up' if found else 'stays': True}))
    return found


def _add_to_note(root, value):
    """Rewrite the note of the last going back; its time stays the time of the going back."""
    from .monitoring import save
    path = _updates(root) / STATE
    try:
        when = os.stat(io_path(path)).st_mtime_ns
        save(path, value, durable=True)
        os.utime(io_path(path), ns=(when, when))
    except OSError:
        pass


def note_run(root, build, exe, source, *, candidate=None, ran=True, overlay=None):
    """Remember that this build ran from `exe` with the engine source in `source`; the last KEEP builds stay. On its
    first start the build that ran before it is noted as where it came from. `ran=False` notes a build found on disk
    (claim_previous) without counting it as the one running now."""
    from .monitoring import save
    mend_ledger(root)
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
    if overlay:
        # A source update runs the same executable with a newer source on top (freevideo_source_bootstrap): this
        # build is that executable together with its overlay folder.
        row['overlay'] = str(overlay)
        row['overlay_files'] = _files_in(overlay)
    before = _last(root)
    known = next((r for r in entries(root) if r['revision'] == row['revision']), None)
    if known is not None and isinstance(known.get('from'), str):
        row['from'] = known['from']          # where it came from stays what its first start found
    elif known is None and ran:
        came = _ran_before(root, entries(root), row)
        if came:
            row['from'] = came
    # One file holds one build: a file replaced in place under the same name (an AppImage, say) is the new build now,
    # so an older row naming it would start this build while switching the engine to the older one.
    # A Mac app is replaced in place by every full update: the one before is set aside or fetched again (_app_copy).
    replaced = [r for r in entries(root) if r['revision'] != row['revision'] and _same_file(r['exe'], exe)
                and r.get('overlay') == row.get('overlay') and not _mac_app(row)]
    # A build that replaced the one that ran before it in the same file came from where that one came from.
    for gone in replaced:
        if row.get('from') == gone['revision']:
            row['from'] = gone['from'] if isinstance(gone.get('from'), str) else None
            if row['from'] is None:
                del row['from']
    gone = {r['revision'] for r in replaced} | {row['revision']}
    rows = [r for r in entries(root) if r['revision'] not in gone]
    for r in rows:
        # Noted by a version that did not count them: counted now, at the first start after it.
        if r.get('overlay') and type(r.get('overlay_files')) is not int:
            r['overlay_files'] = _files_in(r['overlay'])
    rows = sorted(rows + [row], key=lambda r: r['built_at'])
    # Several builds of one version (test builds, a re-published release) must not push the way back out: the newest
    # earlier product version stays whatever else is trimmed, preferring a row whose files are still whole.
    back = _way_back(rows, row)
    rows = rows[-KEEP:] if back is None or back in rows[-KEEP:] else sorted([back] + rows[-(KEEP - 1):],
                                                                            key=lambda r: r['built_at'])
    try:
        _updates(root).mkdir(parents=True, exist_ok=True)
        save(_updates(root) / LEDGER, dict(entries=[_settled(r) for r in rows], **({'last': row['revision']} if ran else
                                                                                  {'last': before} if before else {})),
             durable=True)
    except OSError:
        pass
    mend_ledger(root)


def _package(row):
    """The update a row's version came from, so its package can be fetched again; None when there is none."""
    value = (row.get('candidate') or row.get('package')) if isinstance(row, dict) else None
    return value if isinstance(value, dict) else None


def _files_in(overlay):
    """How many files a source update brought. Which ones they are is known only to the executable it was made for, so
    the number is what shows later, to any other, that one has gone (source_update.intact)."""
    try:
        return sum(not path.is_dir() for path in (io_path(overlay) / 'files').rglob('*'))
    except (OSError, TypeError, ValueError):
        return 0


def _settled(row):
    """The row as it is saved: a version no longer whole keeps its package under 'package', which only versions that
    switch the engine to the fetched version's source read. Earlier versions read 'candidate' and would open the
    fetched launcher on the engine source of the version they run."""
    if isinstance(row.get('candidate'), dict) and not _complete(row):
        row = dict({k: v for k, v in row.items() if k != 'candidate'}, package=row['candidate'])
    return row


def settle(root):
    """After the cleanup removed files of saved versions: rewrite the ledger so earlier versions do not offer to
    download one that is no longer whole (see _settled). Nothing changes when every row is as saved."""
    from .monitoring import save
    value = _read(_updates(root) / LEDGER)
    if not isinstance(value, dict) or not isinstance(value.get('entries'), list):
        return
    rows = [_settled(r) if isinstance(r, dict) else r for r in value['entries']]
    if rows != value['entries']:
        try:
            save(_updates(root) / LEDGER, dict(value, entries=rows), durable=True)
        except OSError:
            pass


REPLACED = 'replaced.json'


def note_replaced(root, build, source):
    """On the first start of `build`, before it binds the engine to its own source: `source` is the engine source the
    installation ran with until now, so the ledger row deployed there is the build that ran before this one. Kept in
    updates/replaced.json for _ran_before; versions that note nothing themselves (0.7.1 and earlier) are found too."""
    from .monitoring import save
    rows = entries(root)
    if not build.get('revision') or any(r['revision'] == build['revision'] for r in rows):
        return None                         # not its first start: where it came from is in its row
    row = next((r for r in rows if r.get('source') and _same_file(r['source'], source)), None)
    if row is None:
        return None
    try:
        _updates(root).mkdir(parents=True, exist_ok=True)
        save(_updates(root) / REPLACED, dict(revision=build['revision'], came=row['revision']), durable=True)
    except OSError:
        return None
    return row


def _replaced(root, build):
    value = _read(_updates(root) / REPLACED)
    if isinstance(value, dict) and value.get('revision') == build.get('revision') and isinstance(value.get('came'), str):
        return value['came'] if value['came'] != build.get('revision') else None
    return None


def _ran_before(root, rows, build):
    """The revision of the build that ran before `build` started for the first time, or None: the build whose engine
    source the installation named when `build` first started (note_replaced); else the one noted as running last;
    when no build noted that (versions before this one did not), the one that the last going back opened (never the
    version it left). The same answer before and after `build` notes itself, so a cleanup that runs first keeps the
    same way back."""
    replaced = _replaced(root, build)
    if replaced:
        return replaced
    before = _last(root)
    if before:
        return before if before != build.get('revision') else None
    went = _went_back_to(root, rows, build)
    return went['revision'] if went is not None else None


def _went_back_to(root, rows, build):
    """When the last switch went back from a version (rollback.json: left, and skipped is its version): the version that
    going back opened, as previous() chose it then (the newest earlier whole version below the one left), else None."""
    from .release_notes import older
    value = state(root)
    left = value.get('left')
    if not (isinstance(left, dict) and left.get('product_version') and value.get('skipped') == left['product_version']):
        return None
    below = _release(left)
    try:
        noted_at = os.stat(io_path(_updates(root) / STATE)).st_mtime_ns
    except OSError:
        return None
    # A version as new as the one left that came onto this computer after going back (0.6.29 went back, then updated
    # to 0.7.1, then to this): the note is older than that start, so it says nothing about where this build came from.
    # One that was here before going back (0.7.1, back to 0.7.0, back to 0.6.29) does not count.
    if any(r['revision'] not in (left.get('revision'), build.get('revision')) and r.get('product_version')
           and not older(_release(r), below) and not _here_before(r, noted_at) for r in rows):
        return None
    for row in sorted(rows, key=lambda r: r['built_at'], reverse=True):
        if (row['revision'] not in (left.get('revision'), build.get('revision')) and row.get('product_version')
                and row.get('product_version') != left['product_version'] and older(_release(row), below)
                and _complete(row)):
            return row
    return None


def _here_before(row, moment):
    """The row's executable and deployed engine source are both older than `moment` (st_mtime_ns); unknown is not."""
    times = []
    for path in (row.get('exe'), (Path(row['source']) / 'launcher-source.json') if row.get('source') else None):
        try:
            times.append(os.stat(io_path(path)).st_mtime_ns)
        except (OSError, TypeError):
            return False
    return bool(times) and max(times) < moment


def _came_from(rows, build, root=None):
    """The version the person used before this build: along the "from" notes, the first row of an earlier product
    version (rebuilds of this version are passed over), or None when that is not known. With `root`, a build that has
    not noted itself yet counts as coming from the build that ran before it."""
    from .release_notes import older
    now = _release(build)
    by_revision = {r['revision']: r for r in rows}
    row, seen = by_revision.get(build.get('revision')), set()
    if row is None and root is not None:
        came = _ran_before(root, rows, build)
        row = dict(revision=build.get('revision'), **({'from': came} if came else {}))
    while row is not None and isinstance(row.get('from'), str) and row['from'] not in seen:
        seen.add(row['from'])
        row = by_revision.get(row['from'])
        if row is None:
            return None
        if row.get('product_version') and row.get('product_version') != build.get('product_version'):
            return row if older(_release(row), now) else None
    return None


def _way_back(rows, build):
    """The row previous() would offer from these rows: the version used before this one when it is known, else the
    newest earlier product version, a whole one first."""
    from .release_notes import older
    came = _came_from(rows, build)
    if came is not None and (_complete(came) or fetchable(came)):
        return came                         # kept only when previous() can use it, else the row it would choose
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
        note_run(root, claimed, exe, source, ran=False)
        row = next((r for r in entries(root) if r['revision'] == claimed['revision']), None)
        if row is not None and _complete(row):
            return row
    return None


def _same_file(a, b):
    # By real path, so a link and the file it names count as one.
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _mac_app(row):
    """Told by its path: versions before 0.7.8 noted themselves on a Mac too, without saying what they are."""
    return '.app/Contents/MacOS/' in str(row.get('exe')).replace(os.sep, '/')


def _in_place(row):
    """The row's executable is where it ran. The same size and, when noted, the same modification time: a different file
    in that place is not this build."""
    try:
        found = os.stat(io_path(row['exe']))
    except OSError:
        return False
    return found.st_size == row.get('size') and (type(row.get('mtime_ns')) is not int or found.st_mtime_ns == row['mtime_ns'])


def _app_copy(row):
    """The Mac app of this build that the update after it set aside, or None."""
    if not _mac_app(row):
        return None
    from .mac_app_update import kept_copy
    return kept_copy(row['exe'], row.get('size'), row.get('mtime_ns'))


def _waits(row):
    """The Mac app of this build stands aside until the one that replaced it has run for a while (mac_app_update.settle).
    It is not opened before that, but the cleanup, which runs as soon as the page is open, must leave its engine source."""
    if not isinstance(row, dict) or not _mac_app(row) or not _source_whole(row):
        return False
    from .mac_app_update import kept_copy
    return kept_copy(row['exe'], row.get('size'), row.get('mtime_ns'), waiting=True) is not None


def _complete(row):
    """The executable is where it was with the size it had, and the engine source it deployed is whole. A row without
    them (a version that was never noted) is not complete."""
    exe = row.get('exe') if isinstance(row, dict) else None
    if not isinstance(exe, str):
        return False
    if not _in_place(row) and _app_copy(row) is None:
        return False
    source = row.get('source')
    overlay = row.get('overlay')
    if overlay is not None and not (isinstance(overlay, str) and (io_path(overlay) / 'receipt.json').is_file()):
        return False
    return bool(source) and (io_path(source) / 'launcher-source.json').is_file()


OVERLAYS = 'overlay/active.json'


def _point_overlays(root, target):
    """Make the executable start `target`'s own source: its overlay when it ran with one, else the executable's own
    (an older executable picks any newer overlay named in overlay/active.json). Returns a function that puts the file
    back as it was."""
    from .monitoring import save
    path = Path(root) / OVERLAYS
    try:
        before = io_path(path).read_bytes()
    except OSError:
        before = None
    overlay = target.get('overlay')
    entries = [Path(overlay).name] if isinstance(overlay, str) else []
    if before is None and not entries:
        return lambda: None
    io_path(path.parent).mkdir(parents=True, exist_ok=True)
    save(path, dict(entries=entries), durable=True)

    def restore():
        try:
            if before is None:
                io_path(path).unlink(missing_ok=True)
            else:
                io_path(path).write_bytes(before)
        except OSError:
            pass
    return restore


def state(root):
    value = _read(_updates(root) / STATE)
    return value if isinstance(value, dict) else {}


def skipped(root):
    """The product version that was left and is not offered again; '' when none."""
    value = state(root).get('skipped')
    return value if isinstance(value, str) else ''


def clear_skip(root):
    """Offer the version that was left again; the way forward back to it stays."""
    value = state(root)
    if value.get('skipped'):
        _add_to_note(root, dict(value, skipped=''))


def fetchable(row):
    """A version whose executable is gone but that came from an update, so its package can be fetched again. Its engine
    source must still be here: a fetched package does not put an older engine source back when it starts, so without
    it going back would open the older launcher on this version's engine."""
    candidate = _package(row)
    return (isinstance(candidate, dict) and isinstance(candidate.get('asset'), dict) and not _complete(row)
            and _source_whole(row))


def damaged(row):
    """A version whose executable is here but whose source update lost or changed a file: it can not be opened, only its
    package fetched again. Reads the whole update, so it is asked when the person has chosen the version, not before."""
    return bool(row.get('overlay') and _package(row) and _complete(row)) and not _own_update(row)


def _source_whole(row):
    source = row.get('source') if isinstance(row, dict) else None
    try:
        return bool(source) and (io_path(source) / 'launcher-source.json').is_file()
    except (OSError, TypeError, ValueError):
        return False


def downloaded(root, row):
    """The package of a fetchable version is here and checked, so it can be started."""
    from . import launcher_update as update, source_update
    candidate = _package(row)
    if not isinstance(candidate, dict):
        return False
    try:
        return (source_update.prepared(update.manifest(candidate), root) is not None
                or update.verified(update.executable_path(root, update.manifest(candidate)), candidate['asset'])
                and (not _mac_app(row) or update.staged_app(root, candidate) is not None))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def previous(root, build, fetch=False):
    """The version going back would open, or None: the version used before this one (its "from" notes) when it is
    still complete, else the newest earlier product version that is (with `fetch`, also one whose package can be
    downloaded again)."""
    from .release_notes import older
    now = _release(build)
    rows = entries(root)
    came = _came_from(rows, build, root)
    if came is not None and (_complete(came) or (fetch and fetchable(came))):
        return came
    for row in sorted(rows, key=lambda r: r['built_at'], reverse=True):
        if (row.get('product_version') and row.get('product_version') != build.get('product_version')
                and older(_release(row), now) and (_complete(row) or (fetch and fetchable(row)))):
            return row
    return None


def earlier(root, build, fetch=False):
    """The version before the one going back opens, chosen from that one as previous() chooses from this: for whoever
    wants to pass over it. None when there is none."""
    back = previous(root, build, fetch=fetch)
    return previous(root, back, fetch=fetch) if back is not None else None


REQUEST = 'go-back.json'
PAUSED = 'automatic-paused.json'
SWITCH = 'switch-here.json'
REQUEST_SECONDS = 600


def ask_back(root, build, exe, source, *, overlay=None):
    """An older version was opened by hand and the person chose to go back to it. It is noted, and the newer version does
    the switch once it is up (asked_back), with the steps and the messages of any other way back. One noted before that can
    still be opened stays as it is: its row says more (its small update, its package, where it came from)."""
    from .monitoring import save
    known = next((row for row in entries(root) if row['revision'] == build['revision']), None)
    if known is None or not _complete(known):
        note_run(root, build, exe, source, ran=False, overlay=overlay, candidate=_package(known))
    if noted(root, build) is None:
        raise OSError('The older version could not be noted')
    save(_updates(root) / REQUEST, dict(revision=build['revision'], at=time.time()))


def asked_back(root):
    """The revision an older version asked to go back to a moment ago, or None. Read once: it is not asked again."""
    path = _updates(root) / REQUEST
    value = _read(path)
    if value is None:
        return None
    try:
        io_path(path).unlink()
    except OSError:
        return None     # it would be done again at every start
    at, revision = value.get('at'), value.get('revision')
    return revision if type(at) in (int, float) and 0 <= time.time() - at < REQUEST_SECONDS and isinstance(revision, str) else None


def ask_switch(root, build, old):
    """A newer version the person had gone back from was opened by hand and they chose to switch to it from `old`. It is
    the one running, so it moves the engine itself once it is up (switch_asked)."""
    from .monitoring import save
    save(_updates(root) / SWITCH, dict(revision=build['revision'], at=time.time(),
                                       old=dict(revision=old['revision'], product_version=old.get('product_version') or '')))


def switch_asked(root, build):
    """The version `build` was asked to take over from a moment ago ({'revision', 'product_version'}), or None. Read once."""
    path = _updates(root) / SWITCH
    value = _read(path)
    if value is None:
        return None
    try:
        io_path(path).unlink()
    except OSError:
        return None     # it would be done again at every start
    at, old = value.get('at'), value.get('old')
    if (value.get('revision') != build['revision'] or type(at) not in (int, float) or not 0 <= time.time() - at < REQUEST_SECONDS
            or not isinstance(old, dict) or not isinstance(old.get('revision'), str)):
        return None
    return dict(revision=old['revision'], product_version=str(old.get('product_version') or ''))


def chosen(root, build, revision):
    """The older version noted under `revision`, when it can be opened; None otherwise."""
    from .release_notes import older
    row = next((r for r in entries(root) if r['revision'] == revision), None)
    return row if row is not None and older(_release(row), _release(build)) and (_complete(row) or fetchable(row)) else None


def version_of(root, revision):
    """The product version noted under `revision`; '' when there is none."""
    return next((r.get('product_version') or '' for r in entries(root) if revision and r['revision'] == revision), '')


def pause_updates(root, on=True, asked=False):
    """Automatic updates were on and are switched off for a version that can not skip the one it came from. `on`, `asked`:
    the setting as it was. A version that does not know it (loses_setting) drops it when it writes the settings."""
    from .monitoring import save
    save(_updates(root) / PAUSED, dict(at=time.time(), on=on is True, asked=asked is True), durable=True)


def loses_setting(target):
    """Whether `target` is from before updates could install by themselves: it does not keep the setting for that."""
    from .release_notes import older
    return older(_release(target), dict(product_version=NOTES_ITSELF, built_at=None))


def updates_paused(root):
    """The setting pause_updates kept, {'on': bool, 'asked': True or None}, or None when there is none. Read once: from then on
    the setting is the person's own again."""
    path = _updates(root) / PAUSED
    note = _read(path)
    try:
        io_path(path).unlink()
    except OSError:
        return None
    note = note if isinstance(note, dict) else {}
    return dict(on=note.get('on') is not False, asked=True if note.get('asked') is True else None)


STOPPED = 'stopped.json'


def stop_updates(root, target, was):
    """Updating by itself stops at `target`, the older version that is opened. `was`: the setting before, {'on', 'asked'}, for
    when the person updates. Returns what puts the note back as it was, for a version that did not open. Not in
    automatic-paused.json: the earlier versions that know that one turn the setting on again at their start."""
    from .monitoring import save
    path, before = _updates(root) / STOPPED, _read(_updates(root) / STOPPED)
    save(path, dict(revision=target.get('revision'), product_version=target.get('product_version') or '', built_at=target.get('built_at'),
                    on=was['on'] is True, asked=was['asked'] is True, at=time.time()), durable=True)

    def undo():
        try:
            if before is None:
                io_path(path).unlink()
            else:
                save(path, before, durable=True)
        except OSError:
            pass
    return undo


def _stop(root):
    note = _read(_updates(root) / STOPPED)
    return note if isinstance(note, dict) and isinstance(note.get('revision'), str) and type(note.get('built_at')) is int else None


def _setting(note):
    return dict(on=note.get('on') is True, asked=note.get('asked') is True)


def updates_stopped(root, build):
    """The setting as it was before updating by itself stopped at `build`, the version gone back to, or None."""
    note = _stop(root)
    return _setting(note) if note and note['revision'] == build.get('revision') else None


def stopped_anywhere(root):
    """The same for the last version gone back to, whichever that is."""
    note = _stop(root)
    return _setting(note) if note else None


def forget_stop(root):
    try:
        remove(io_path(_updates(root) / STOPPED))      # the window's own thread may be reading it
    except OSError:
        pass


def stop_ended(root, build):
    """The setting to have again, once: `build` is newer than the version updating stopped at, so the person updated. None
    when it was off before, nothing stopped, or the version that runs is that one or a still older one."""
    note = _stop(root)
    if not note or build.get('built_at', 0) <= note['built_at']:
        return None
    try:
        remove(io_path(_updates(root) / STOPPED))
    except OSError:
        return None     # it would be done again at every start, over what the person chose since
    return _setting(note) if note.get('on') is True else None


def opened_older(root, build):
    """Whether a later version ran here last: this one was installed or opened by hand. Asked before this start is noted."""
    from .release_notes import older
    last = _last(root)
    row = next((r for r in entries(root) if last and r['revision'] == last), None)
    return row is not None and row['revision'] != build.get('revision') and older(_release(build), _release(row))


def forward(root, build, fetch=False):
    """After going back: the newer version it left, when it is still complete (with `fetch`, also when its package can be
    downloaded again, as going back does)."""
    from .release_notes import older
    left = state(root).get('left')
    if isinstance(left, dict) and older(_release(build), _release(left)) and (_complete(left) or (fetch and fetchable(left))):
        return left
    return None


def aimed(root, build, direction):
    """The product version going 'back', 'earlier' or 'forward' would open, whether or not it is still complete; '' when none."""
    from .release_notes import older
    if direction == 'forward':
        left = state(root).get('left')
        value = left.get('product_version') if isinstance(left, dict) else None
        return value if isinstance(value, str) else ''
    if direction == 'earlier':
        back = previous(root, build, fetch=True)
        return aimed(root, back, 'back') if back is not None else ''
    now = _release(build)
    rows = entries(root)
    came = _came_from(rows, build, root)
    if came is not None and (_complete(came) or fetchable(came)):
        return came['product_version']
    for row in sorted(rows, key=lambda r: r['built_at'], reverse=True):
        if row.get('product_version') and row.get('product_version') != build.get('product_version') and older(_release(row), now):
            return row['product_version']
    return ''


def kept(root, build):
    """What the cleanup after an update must leave alone so the way back and the way forward stay: the executables
    and engine sources of the previous version and of the one just left, as paths."""
    # The version used before this one, whole or downloadable again, is the one the version page offers
    # (previous with fetch): keep its source even when an older whole version is there too (an AppImage replaced in
    # place leaves no earlier file). Otherwise a whole version first, then one that can be fetched.
    def before(one):
        came = _came_from(entries(root), one, root)
        return (came if came is not None and (_complete(came) or fetchable(came) or _waits(came))
                else previous(root, one) or previous(root, one, fetch=True))
    back = before(build)
    # And the one before that, which the version page offers too (earlier): the first to go when a disk fills up.
    second = back and before(back)
    left = state(root).get('left')
    ahead = forward(root, build) or forward(root, build, fetch=True) or (left if _waits(left) else None)
    rows = [row for row in (back, second if second and _room(second) else None, ahead) if row]
    return dict(exes=[Path(row['exe']) for row in rows], sources=[Path(row['source']) for row in rows if row.get('source')])


def overlays(root, build):
    """The folder names of the source updates that `build`, about to start, must still find for the ways back it offers:
    those of the version running now and of `build`, and of the one before each while there is room (kept)."""
    rows = {r['revision']: r for r in entries(root)}
    found = set()
    for row in filter(None, (rows.get(_last(root)), rows.get(build['revision']))):
        before = previous(root, row)
        found |= {Path(one['overlay']).name for one in (row, before if before and _room(before) else None)
                  if one and one.get('overlay')}
    return found


def _room(row):
    from .disk_space import free_bytes
    try:
        return all(free_bytes(row[name]) >= EARLIER_ROOM for name in ('exe', 'source') if row.get(name))
    except OSError:
        return True             # unknown is no reason to remove it


def noted(root, build):
    """This build's own ledger row when it is complete, else None. A switch needs it: it is the way back to here if
    the other version does not start, and the way forward from there."""
    row = next((r for r in entries(root) if r['revision'] == build.get('revision')), None)
    return row if row is not None and _complete(row) else None


def view(root, build, opens=None):
    """What the version page shows: {'back': version or None, 'earlier': the one before that or None, 'forward': version or
    None, 'skipped': version}. Nothing is offered until this build is noted, nor a row that `opens` says no to."""
    here = noted(root, build) is not None
    back, ahead = (previous(root, build, fetch=True), forward(root, build, fetch=True)) if here else (None, None)
    before = earlier(root, build, fetch=True) if here else None
    if opens is not None:
        back, before, ahead = (row if row is not None and opens(row) else None for row in (back, before, ahead))
    loaded = [r for r in (back, before, ahead) if r and not fetchable(r)]
    return dict(back=back.get('product_version') if back else None, earlier=before.get('product_version') if before else None,
                forward=ahead.get('product_version') if ahead else None,
                back_starts=bool(back and starts_itself(back)), earlier_starts=bool(before and starts_itself(before)),
                skipped=skipped(root), back_download=bool(back and fetchable(back)),
                back_download_bytes=(_package(back)['asset'].get('bytes') if back and fetchable(back)
                                     and type(_package(back)['asset'].get('bytes')) is int else 0),
                earlier_download=bool(before and fetchable(before)),
                earlier_download_bytes=(_package(before)['asset'].get('bytes') if before and fetchable(before)
                                        and type(_package(before)['asset'].get('bytes')) is int else 0),
                forward_download=bool(ahead and fetchable(ahead)),
                forward_download_bytes=(_package(ahead)['asset'].get('bytes') if ahead and fetchable(ahead)
                                        and type(_package(ahead)['asset'].get('bytes')) is int else 0),
                bytes=sum(r['size'] + (r.get('source_bytes') if type(r.get('source_bytes')) is int else 0) for r in loaded))


# The first release whose way forward puts overlay/active.json back (_point_overlays). Earlier ones go forward by
# starting the left row's executable with its engine source only.
OVERLAY_FORWARD = '0.7.2'
# The first Mac release whose pages show the way back, and with it the key that offers a skipped version again.
MAC_BACK = '0.7.8'


# The first release that leaves an installation from offline packages alone when another version was opened for it. An
# earlier one shows a way forward there that it cannot go.
OFFLINE_BACK = '0.7.7'


# The first release that starts FreeVideo by itself when the launcher that opened it asks for it (launcher_update
# take_relaunch). In an earlier one the person presses Start.
STARTS_ITSELF = '0.7.1'


def starts_itself(target):
    from .release_notes import older
    return not older(_release(target), dict(product_version=STARTS_ITSELF, built_at=None))


def knows_offline(target):
    from .release_notes import older
    return not older(_release(target), dict(product_version=OFFLINE_BACK, built_at=None))


def shows_ways(target):
    """Whether that version's pages can offer the version that was left again. One that can not must not be told to skip
    it: nothing there would bring it back."""
    from .release_notes import older
    return not _mac_app(target) or not older(_release(target), dict(product_version=MAC_BACK, built_at=None))


def _left_note(mine, target):
    """The row of the version being left, as rollback.json keeps it for the way forward. Going back from a source
    update (an overlay) to a release before OVERLAY_FORWARD, that release's own version page would offer the way forward
    and then start itself again without the overlay, silently. Without the executable the row is not whole there, so
    that page offers no such button; the update check still offers the version that was left."""
    from .release_notes import older
    if mine.get('overlay') and target.get('product_version') and older(
            _release(target), dict(product_version=OVERLAY_FORWARD, built_at=None)):
        return {key: value for key, value in mine.items() if key != 'exe'}
    return mine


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
    left = _left_note(mine, target) if back else mine
    note, before = io_path(_updates(root) / STATE), state(root)     # the going back before this one
    when = note.stat().st_mtime_ns if before else 0

    def stay():
        # This version keeps running: its own engine source goes back in place, however far the switch went.
        try:
            switch_engine(mine['source'])
        except Exception:
            pass
    try:
        # A fetched package does not put its older engine source back when it starts: its source is still here
        # (fetchable), so the engine points at it now, as for a version whose files are whole.
        switch_engine(target['source'])
    except BaseException:
        stay()
        raise
    # From here the engine points at the other version: anything that fails before it has started (writing the
    # note of the switch, a full disk, the launch itself) puts this version back as it was.
    withdraw, withdrawn = _updates(root) / 'active.json', None
    overlays = lambda: None
    try:
        save(_updates(root) / STATE, dict(left=left, skipped=build.get('product_version') or '' if back and shows_ways(target) else '',
                                          **({'chosen': target.get('revision')} if back else {})), durable=True)
        overlays = _point_overlays(root, target)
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
        # The other version did not start: this one stays, with its own engine source and no note of this switch. The note
        # of the going back before it returns, with its time: the way forward, and the version not offered again.
        stay()
        overlays()
        try:
            if before:
                try:
                    save(note, before, durable=True)
                    os.utime(note, ns=(when, when))
                except OSError:
                    if state(root) != before:       # on a full disk this switch's note may not have been written either
                        note.unlink()       # better none than the one of a switch that did not happen
            else:
                note.unlink()
        except OSError:
            pass
        if withdrawn is not None:
            try:
                save(withdraw, withdrawn, durable=True)  # the install waiting for the next start is waiting again
            except OSError:
                pass
        raise


def launch_row(row, root, *, popen=None):
    """Start a ledger row's executable. A row that came from the update cache starts as an approved update
    marked as a way back, so the original shortcut keeps opening it (an older approved build is otherwise
    never forwarded to); the original executable simply starts itself."""
    from . import launcher_update as update
    from .monitoring import save
    active = _updates(root) / 'active.json'
    counted = {k: row[k] for k in ('overlay_files',) if type(row.get(k)) is int}
    candidate = _package(row)
    app = None if _in_place(row) else _app_copy(row)
    if app is not None:
        # It takes the place of the running app once that has ended, and that one comes back if it does not stay open.
        import subprocess
        from . import mac_app_update
        folder = _updates(root) / 'back'
        folder.mkdir(parents=True, exist_ok=True)
        process = mac_app_update.activate(app, mac_app_update.current_app(), folder, popen=popen or subprocess.Popen)
        save(active, dict(approved=True, candidate=update.manifest(candidate), rollback=True, **counted) if candidate else
             dict(approved=False, rollback=True, opened=row.get('revision'), **counted))
        return process
    if candidate:
        # A source update holds only the files its own executable does not have, and an executable passes over one older
        # than itself: after a full package, only the earlier executable can open it.
        if _another_executable(row) and _own_update(row):
            process = _start(row, root, popen)
        else:
            if row.get('overlay'):
                from . import source_update
                source_update.note_again(update.manifest(candidate), root, row['overlay'])
            process = update.launch_download(candidate, root, popen=popen)
        save(active, dict(approved=True, candidate=update.manifest(candidate), rollback=True, **counted), durable=True)
        return process
    process = _start(row, root, popen)
    save(active, dict(approved=False, rollback=True, opened=row.get('revision'), **counted), durable=True)
    return process


def _start(row, root, popen=None):
    from . import execution_paths
    from .linux_bundle import child_environment
    import subprocess
    path = Path(row['exe'])
    # Often this very executable (a small update keeps it): with its variables it would use the files unpacked for this process,
    # which are deleted when this one ends.
    from .start_program import environment
    env = environment(path, dict(child_environment(), FREEVIDEO_LAUNCHER_HOME=str(Path(root).resolve())))
    kwargs = dict(cwd=path.parent, env=env, close_fds=True)
    if os.name == 'nt':
        kwargs['creationflags'] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs['start_new_session'] = True
    return (popen or execution_paths.popen)([str(path)], **kwargs)


def _another_executable(row):
    from .linux_bundle import appimage
    return not _same_file(row['exe'], appimage() or sys.executable)


def _own_update(row):
    """The version was a source update, and its executable and the update are both still whole here."""
    from . import source_update
    return bool(row.get('overlay')) and _complete(row) and source_update.intact(row['overlay'], row.get('overlay_files'))


def _chosen(revision, root):
    """The ledger row of the version gone back to. A version from before the files of a source update were counted writes
    its own row anew at its start, without the number: the one noted when going back (launch_row) stands in for it."""
    row = next((r for r in entries(root) if r['revision'] == revision), None)
    if row is not None and row.get('overlay') and type(row.get('overlay_files')) is not int:
        row = dict(row, overlay_files=(_read(_updates(root) / 'active.json') or {}).get('overlay_files'))
    return row


def reopen(candidate, root):
    """A launcher the person had left was opened (its old shortcut): start the version they went back to from its own
    files, when it has no package of its own here. False: not possible."""
    row = _chosen(candidate['revision'], root)
    if row is None or not _another_executable(row) or not _own_update(row):
        return False  # its own executable, running without the update it could not open: starting it again changes nothing
    return _reopened(row, root)


def was_left(build, revision, root):
    """Whether `build`, opened now, is a version the person left for the older one `revision`: it has run here, and the
    older one was the last to run. A newer version installed by hand after going back has not run here yet, or ran last
    itself, and so did the version that was left when the older one never came up: those open as usual."""
    rows = {r['revision']: r for r in entries(root)}
    return build['revision'] in rows and (_last(root) in (None, revision) or revision in rows and _opened_since(rows[revision], build, root))


def went_back(revision, build, root):
    """Whether the last switch here went back to `revision`, from `build` or, after more than one step back, from a version
    between the two. The version in between may be from before 0.7.8 and note only the one it left, itself: then the order
    of the three tells."""
    from .release_notes import older
    note = state(root)
    left, chosen = note.get('left'), note.get('chosen')
    if not isinstance(left, dict) or revision == build['revision']:
        return False
    if isinstance(chosen, str):
        return chosen == revision
    row = next((r for r in entries(root) if r['revision'] == revision), None)
    return left.get('revision') == build['revision'] or (
        row is not None and older(_release(row), _release(left)) and older(_release(left), _release(build)))


def reopen_chosen(revision, build, root, instead=None):
    """The desktop icon keeps opening the version that was left: an older version never takes the icon from a newer one.
    So a start of `build` opens the version the person went back to (`revision`), when that one is older, still whole
    and `build` is one they left for it (was_left). False: not possible, or `instead(row)` says that `build` opens."""
    from .release_notes import older
    if revision is None:
        # Versions before 0.7.7 do not note which version installed by hand they went back to. It is the one that ran
        # last, when the note of the going back fits it: one that never came up did not run, and the icon opens as usual.
        revision = _last(root)
        if not isinstance(revision, str) or not went_back(revision, build, root):
            return False
    row = _chosen(revision, root)
    if (row is None or not was_left(build, revision, root) or not older(_release(row), _release(build))
            or not _another_executable(row)):
        return False
    # With a source update that is no longer whole its executable would go on without it, as a still older version.
    if not (_own_update(row) if row.get('overlay') else _complete(row)) or (instead is not None and instead(row)):
        return False
    return _reopened(row, root)


def _reopened(row, root):
    restore = _point_overlays(root, row)
    try:
        _start(row, root)
        return True
    except BaseException:
        restore()
        raise
