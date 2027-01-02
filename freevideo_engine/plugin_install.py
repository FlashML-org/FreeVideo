"""Install a plugin from the registry (a canvas's missing plugins are installed from its bar, in one
confirmation). Installed means on, without a restart.

Two steps, both from this machine only (plugin_routes):
- prepare(ids): the registry's signed layered index (plugin_registry.refresh and entries_for over its mirrors: a
  root FreeVideo trusts, a snapshot signed by its online key and never older than the last accepted, kept in
  .index_state.json, the shards it names byte for byte), then for each id (<owner>/<name>, kept in a folder
  <owner>__<name>) its entry and the newest version this FreeVideo can use, and that version's archive fetched
  (plugin_registry.archive_addresses, in order) and
  checked against the signed index — size and sha256 — before a byte of it is read. The archive is kept in a staging
  folder; its manifest is read from a copy unpacked beside it. Answers what the page lists: the name, the author as the
  registry verified it (never what the archive says), the version, what it does, its permissions; or why not.
- install(ids, allow): each again from the signed index; the kept archive's sha256 checked again before it is used, unpacked
  afresh into the plugins folder, enabled. `allow` holds what the page showed of each: a version that may do more is not
  put in, and what it may do goes back to be asked about. A page part the page loads at once; an engine part is imported by the
  engine itself when nothing is being made (plugin_host.load_live), so nothing waits for a restart.

An index that cannot be checked is as no index: nothing is installed. Nothing is fetched over plain http. An archive is
never larger than the index says, nor than MOST_BYTES; a member that would land outside its folder (.., an absolute or
drive path, a backslash), a link or a device or pipe, too many files or too much unpacked refuse the whole archive.

FREEVIDEO_PLUGIN_INDEX (plugin_registry.layer_addresses) may name another index base, or a folder (tests, a development
registry; its signatures are checked all the same);
FREEVIDEO_PLUGIN_ARCHIVES a folder or https address holding <owner>__<name>-<version>.zip, tried before the registry's own.
"""
import email.utils
import errno
import hashlib
import http.client
import io
import json
import os
import re
import shutil
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from . import plugin_host, plugin_needs, plugin_needs_here, plugin_registry, plugin_rules
from .file_ops import in_use

MOST_STATUS = 64 * 1024
MOST_BYTES = 200 * 1024 * 1024        # an archive at most (the index's own figure must be within it)
MOST_UNPACKED = 1024 * 1024 * 1024    # what an archive unpacks to at most
MOST_FILES = 5000
FETCH_SECONDS = 60                     # one file of the index, from asking for it to its last byte
SILENT_SECONDS = 10                    # without a byte (each of a host's addresses in turn): the next mirror is asked
LEAST_RATE = 20 * 1024                 # bytes a second an archive may come at and still be waited for
ASK_LAST_SECONDS = 10 * 60             # a host that did not answer is asked after the others for this long
STAGING = '.staging'
STATE = '.index_state.json'
ARCHIVE = 'archive.zip'
REASONS = ('no_index', 'not_found', 'no_version', 'fetch_failed', 'bad_archive', 'bad_files', 'mismatch', 'installed', 'in_use', 'paused', 'withdrawn', 'asks_more',
           'other_version',     # (`package`: it needs another version of that one than the engine has)
           'needs')             # (`needs`: plugins it needs that are not here; plugin_needs)
_lock = threading.Lock()


def _disk(error):
    """Why this computer's disk did not take a plugin's files: it is full, or something else that may pass."""
    return 'no_space' if getattr(error, 'errno', None) in (errno.ENOSPC, getattr(errno, 'EDQUOT', None)) or getattr(error, 'winerror', None) == 112 else 'bad_archive'


class Refused(Exception):
    """absent: a place answered that it has no such file, which is not the same as no answer. more: what the page is told
    beside the reason."""
    def __init__(self, reason, absent=False, **more):
        super().__init__(reason)
        self.reason, self.absent, self.more = reason, absent, more


def _place(source, target):
    """plugin_host._rename; Refused in_use when another program still has a file of it open: the files are whole, so nothing else is said."""
    try:
        plugin_host._rename(source, target)
    except OSError as error:
        if in_use(error):
            raise Refused('in_use') from None
        raise


def _where(value):
    """An https address as it is, a path as a Path; anything else (plain http, another scheme) None."""
    value = (value or '').strip()
    if value.startswith('https://'):
        return value
    if not value or '://' in value:
        return None
    return Path(value).expanduser()


_silent = {}   # host -> until when (monotonic) it is asked after the others


def _host(where):
    return urllib.parse.urlsplit(where).hostname if isinstance(where, str) else None


_pauses = {}   # host -> until when (monotonic) it asked not to be asked


def paused_by(where):
    """Whether its host asked for a pause that is not over: what FreeVideo asks by itself waits for that, what a person asks for does not."""
    return _pauses.get(_host(where), 0) > time.monotonic()


def list_paused():
    """Whether every address of the list asked for a pause: while one did not, that one is asked."""
    return bool(_bases()) and not _bases(by_itself=True)


def note_pause(where, error):
    """A host that answers that it was asked too often says for how long: seconds, or a date."""
    if getattr(error, 'code', None) not in (429, 503):
        return
    said = (error.headers.get('Retry-After') or '').strip() if error.headers else ''
    try:
        seconds = float(said) if said else 600
    except ValueError:
        try:
            seconds = email.utils.parsedate_to_datetime(said).timestamp() - time.time()
        except (ValueError, TypeError):
            seconds = 600
    if error.code == 429 or said:
        _pauses[_host(where)] = time.monotonic() + min(max(seconds, 1), 86400)


_tagged = {}   # the snapshot's address -> (its ETag, its bytes): asked for often and seldom new, so that nothing is sent when it is not

NEWER_SECONDS = 600
_absent = {}        # {path of a root nobody had: when it is asked for again}


def answering_first(places):
    """The places in their order, those on a host that did not answer lately last: where GitHub cannot be reached, its
    silence is waited for once and not for every file."""
    return sorted(places, key=lambda where: _silent.get(_host(where), 0) > time.monotonic())


def _within(seconds, work):
    """work(until), given up after `seconds` whatever it is doing: urllib's timeout is for each wait alone, so a host that
    sends a byte now and then would hold its caller (the read of the stops, above all) for as long as it likes."""
    done = []

    def run():
        try:
            done.append((work(time.monotonic() + seconds), None))
        except BaseException as error:   # noqa: BLE001 - raised again in the caller's thread
            done.append((None, error))
    worker = threading.Thread(target=run, name='plugin-read', daemon=True)
    worker.start()
    worker.join(seconds)
    if not done:
        raise TimeoutError('no whole answer in time')
    value, error = done[0]
    if error is not None:
        raise error
    return value


def _read(where, most, seconds=None):
    """The bytes at an https address or a file, at most `most` (Refused fetch_failed / bad_archive otherwise), in at most
    `seconds` (FETCH_SECONDS)."""
    if isinstance(where, Path):
        try:
            if where.stat().st_size > most:
                raise Refused('bad_archive')
            return where.read_bytes()
        except OSError as error:
            raise Refused('fetch_failed', isinstance(error, FileNotFoundError)) from None
    if not isinstance(where, str) or not where.startswith('https://'):
        raise Refused('fetch_failed')
    known = _tagged.get(where)
    request = urllib.request.Request(where, headers={'User-Agent': 'FreeVideo', **({'If-None-Match': known[0]} if known else {})})
    tag = []

    def work(until):
        with urllib.request.urlopen(request, timeout=SILENT_SECONDS) as answer:   # noqa: S310 - https only, checked above
            if where.endswith('/snapshot.json'):
                tag.append((getattr(answer, 'headers', None) or {}).get('ETag'))
            parts, size = [], 0
            while size <= most:
                part = answer.read1(min(1 << 20, most + 1 - size))
                if not part:
                    break
                if time.monotonic() > until:
                    raise TimeoutError('no whole answer in time')
                parts.append(part)
                size += len(part)
            return b''.join(parts)
    try:
        data = _within(FETCH_SECONDS if seconds is None else seconds, work)
    except urllib.error.HTTPError as error:   # it answered
        if error.code == 304 and known:
            _silent.pop(_host(where), None)
            return known[1]
        note_pause(where, error)
        raise Refused('fetch_failed', error.code in (404, 410)) from None
    except (OSError, http.client.HTTPException):
        _silent[_host(where)] = time.monotonic() + ASK_LAST_SECONDS
        raise Refused('fetch_failed') from None
    _silent.pop(_host(where), None)
    if len(data) > most:
        raise Refused('bad_archive')
    if tag and tag[0]:
        _tagged[where] = (tag[0], data)
    return data


_checked = {}   # path -> ((mtime_ns, size), what plugin_registry.kept made of it)


def _state():
    """What this computer accepted last from the registry: {root, serial, stop, signed} (plugin_registry.refresh), as
    far as the signed bytes kept with it show it again (plugin_registry.kept); a file changed by hand, or by a plugin,
    counts as nothing accepted yet. Checked again only when the file changed."""
    path = plugin_host.root() / STATE
    nothing = dict(root=None, serial=0)
    try:
        info = os.stat(path)
        stamp = (info.st_mtime_ns, info.st_size)
    except OSError:
        return nothing
    known = _checked.get(str(path))
    if known is None or known[0] != stamp:
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            value = None
        known = _checked[str(path)] = (stamp, plugin_registry.kept(value))
    return dict(known[1]) if known[1] else nothing


def _keep_state(state):
    try:
        with plugin_host.held_index():
            def place(value):
                return ((value.get('root') or {}).get('version') or 0, value.get('serial') or 0)    # a new root may count from 1 again
            if place(_state()) > place(state):
                return      # another program accepted a newer index while this one was read
            plugin_host.keep(STATE, state)
    except OSError:
        pass
    _checked.pop(str(plugin_host.root() / STATE), None)


LISTED = '.index_files'      # the list's files as last read, each under its own sha256
LISTED_AT_MOST = 300         # one summary, a file for every two symbols an id's hash can begin with, and some of the list before


def _listed_here(snapshot, path):
    """The bytes of a file of the checked list, where they are here already: its name is what they must add up to. None otherwise."""
    try:
        place = plugin_host.root() / LISTED / snapshot['files'][path]['sha256']
        data = place.read_bytes()
        plugin_registry.verify_file(snapshot, path, data)
        os.utime(place)
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _keep_listed(snapshot, path, data):
    """They are kept for the next read; those not used for longest go."""
    folder = plugin_host.root() / LISTED
    name = snapshot['files'][path]['sha256']
    try:
        folder.mkdir(parents=True, exist_ok=True)
        temporary = folder / ('%s.%d-%d.tmp' % (name, os.getpid(), threading.get_ident()))
        temporary.write_bytes(data)
        os.replace(temporary, folder / name)
        here = [(one.stat().st_mtime, one) for one in folder.iterdir()]
        for _, one in sorted(here, key=lambda row: row[0], reverse=True)[LISTED_AT_MOST:]:
            one.unlink(missing_ok=True)
    except OSError:
        pass


def _fetcher(bases=None):
    """fetch(path) over the registry's mirrors in turn (plugin_registry.layer_addresses): the first whose bytes are
    readable — and, once the snapshot is checked, exactly the ones it names — is used; a mirror that fails or serves
    something else is passed over. `checked` takes the snapshot once it is known, and has `newer` for plugin_registry.refresh:
    the same with a check of the caller's, not asking a host that did not answer lately; what no mirror has is not asked
    for again for NEWER_SECONDS."""
    bases = _bases() if bases is None else bases

    def newer(path, check):
        if _absent.get(path, 0) > time.monotonic():
            raise ValueError('no mirror gave %s lately' % path)
        try:
            return fetch(path, check)
        except ValueError:
            _absent[path] = time.monotonic() + NEWER_SECONDS
            raise
    checked = dict(newer=newer)

    def fetch(path, check=None):
        if not plugin_registry.LAYER_PATH.fullmatch(path):
            raise ValueError('not a plugin list path: %r' % (path,))
        snapshot = checked.get('snapshot')
        named = snapshot is not None and path in snapshot['files']
        if named and (data := _listed_here(snapshot, path)) is not None:
            return data         # unchanged since it was last read: nothing is asked
        for base in answering_first(bases):
            if check is not None and _silent.get(_host(base), 0) > time.monotonic():
                continue
            where = base / path if isinstance(base, Path) else base.rstrip('/') + '/' + path
            try:
                data = _read(where, plugin_registry.MOST_FILE)
                if named:
                    plugin_registry.verify_file(snapshot, path, data)
                    _keep_listed(snapshot, path, data)
                if check is not None:
                    check(data)
                return data
            except (Refused, ValueError):
                continue
        raise ValueError('no mirror gave %s' % path)
    return fetch, checked


def _bases(by_itself=False):
    """The list's addresses. One whose host asked for a pause is the last a person's own request turns to, and is not asked by what
    FreeVideo does by itself (`by_itself`)."""
    found = [where for where in (_where(a) for a in plugin_registry.layer_addresses()) if where is not None]
    return [where for where in found if not paused_by(where)] + ([] if by_itself else [where for where in found if paused_by(where)])


def refreshed(by_itself=False):
    """(fetch, snapshot, state): the signed index read over the mirrors, each mirror first in turn. The root and the
    snapshot are checked only as a whole, after they are read, so a mirror serving a changed, cut-short or older one
    is passed over here for the next; ValueError when none gives an index that checks."""
    bases, last = _bases(by_itself), ValueError('no mirror')
    for start in range(len(bases)):
        fetch, checked = _fetcher(bases[start:] + bases[:start])
        try:
            _, snapshot, state = plugin_registry.refresh(fetch, _state(), newer=checked.get('newer'))
        except (ValueError, OSError, KeyError, TypeError) as error:
            last = error
            continue
        checked['snapshot'] = snapshot
        return fetch, snapshot, state
    raise last if isinstance(last, ValueError) else ValueError(str(last))


def registry_status(plugin_id):
    """What the registry last said about a request for this plugin (status/<owner>/<name>.json beside the signed list), or
    None when it said nothing yet. It is not signed: it is shown to the author and nothing is installed or run by it. Refused no_index when that
    is not known: a mirror did not answer, and none of the others has it."""
    if not plugin_registry.ID.fullmatch(plugin_id):
        return None
    answered = True
    for base in answering_first(_bases()):
        path = 'status/%s.json' % plugin_id
        try:
            value = json.loads(_read(base / path if isinstance(base, Path) else base.rstrip('/') + '/' + path, MOST_STATUS))
        except Refused as refused:
            # A folder that is not there at all has not said that the file is not in it.
            answered = answered and refused.absent and not (isinstance(base, Path) and not base.is_dir())
            continue
        except ValueError:
            answered = False
            continue
        return value if isinstance(value, dict) else None
    if not answered:
        raise Refused('no_index')
    return None


def index(ids, by_itself=False):
    """{id: entry} of `ids` that the registry lists (removed plugins left out), from its signed layered index: a root
    FreeVideo trusts, a snapshot its online key signed (never older than the one accepted last, which is kept), and the
    shards it names byte for byte. Refused no_index when it cannot be checked: an index that does not check is never
    used."""
    try:
        fetch, snapshot, state = refreshed(by_itself)
        entries = plugin_registry.entries_for(set(ids), fetch, snapshot)
    except (ValueError, OSError, KeyError, TypeError):
        raise Refused('no_index') from None
    _keep_state(state)
    return plugin_registry.live(entries)


def _folder(plugin_id):
    """The folder an id is kept in here (<owner>__<name>, plugin_registry.folder_name); None for no plugin id."""
    try:
        return plugin_host.folder_name(plugin_id)
    except ValueError:
        return None


def _archive_addresses(plugin_id, version):
    name = f'{_folder(plugin_id)}-{version}.zip'
    extra = _where(os.environ.get('FREEVIDEO_PLUGIN_ARCHIVES'))
    first = [] if extra is None else [extra / name if isinstance(extra, Path) else extra.rstrip('/') + '/' + urllib.parse.quote(name)]
    return first + list(plugin_registry.archive_addresses(plugin_id, version))


def _fetch_archive(plugin_id, row, rounds=2):
    """The archive's bytes, from the first address that gives exactly what the signed index says. Every address is
    tried in turn, then all once more (a download cut short or a mirror caught mid-update repairs itself:
    repair first, then say why)."""
    if row['archive_bytes'] > MOST_BYTES:
        raise Refused('bad_archive')
    reason = 'fetch_failed'
    places = _archive_addresses(plugin_id, row['version'])
    for where in (where for _ in range(rounds) for where in answering_first(places)):
        try:
            data = _read(where, row['archive_bytes'], FETCH_SECONDS + row['archive_bytes'] / LEAST_RATE)
        except Refused as refused:
            reason = refused.reason if refused.reason != 'fetch_failed' else reason
            continue
        if len(data) == row['archive_bytes'] and hashlib.sha256(data).hexdigest() == row['archive_sha256']:
            return data
        reason = 'mismatch'
    raise Refused(reason)


def _unpack(data, folder):
    """The archive's files into `folder` (made here); Refused bad_files, with `folder` removed, for any archive it
    cannot unpack whole (a damaged member, a bad CRC, encryption, an unknown compression, as well as the checks below)."""
    try:
        _unpack_checked(data, folder)
    except Refused:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    except OSError as error:      # this computer's disk: trying again may help (one path both a file and a folder is the archive's own)
        shutil.rmtree(folder, ignore_errors=True)
        raise Refused('bad_files' if isinstance(error, (FileExistsError, NotADirectoryError, IsADirectoryError)) else _disk(error)) from None
    except Exception:   # noqa: BLE001 - zlib.error, BadZipFile (CRC), RuntimeError (encrypted), NotImplementedError…
        shutil.rmtree(folder, ignore_errors=True)
        raise Refused('bad_files') from None


def _unpack_checked(data, folder):
    """Everything under one top folder (as `git archive --prefix`) has that folder taken off."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        members = archive.infolist()
    except (zipfile.BadZipFile, ValueError):
        raise Refused('bad_files') from None
    if len(members) > MOST_FILES or sum(m.file_size for m in members) > MOST_UNPACKED:
        raise Refused('bad_files')
    names = [m.filename for m in members]
    if plugin_rules.odd_names(names):
        raise Refused('bad_files')
    strip = bool(names) and len({name.split('/', 1)[0] for name in names}) == 1 and all('/' in name for name in names)
    folder.mkdir(parents=True)
    base = folder.resolve()
    written = 0
    for member in members:
        name = member.filename.split('/', 1)[1] if strip else member.filename
        mode = member.external_attr >> 16
        kind = stat.S_IFMT(mode)
        if kind and kind not in (stat.S_IFREG, stat.S_IFDIR):   # a link, a device, a pipe or a socket
            raise Refused('bad_files')
        if name.startswith('/') or '\\' in name or ':' in name or any(part == '..' or _git(part) for part in name.split('/')):
            raise Refused('bad_files')
        if not name or name.endswith('/'):
            continue
        target = (folder / name).resolve()
        if base not in target.parents:
            raise Refused('bad_files')
        if re.match(r'\.deps(?:-|$)', target.relative_to(base).parts[0].rstrip('. ').casefold()):      # where it lands, however it is written (./.deps)
            raise Refused('bad_files')      # FreeVideo's own, for the packages it installs: not read when a plugin's files are checked
        target.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(member) as source, open(target, 'wb') as out:
            while True:
                block = source.read(1024 * 1024)
                if not block:
                    break
                written += len(block)
                if written > MOST_UNPACKED:   # what the archive said its files hold is not trusted either
                    raise Refused('bad_files')
                out.write(block)


def _git(part):
    """A path part naming a git folder, as any system would read it: .git in any case, with the dots or spaces Windows
    drops from a name's end, or its 8.3 short name GIT~1. A plugin's own .git/config could make FreeVideo run commands
    the next time it runs git in that folder (core.fsmonitor, filters, diff.external)."""
    name = part.rstrip('. ').lower()
    return name == '.git' or name == 'git~1'


def _staged(plugin_id, version):
    return plugin_host.root() / STAGING / f'{_folder(plugin_id)}-{version}'


def _checked_archive(plugin_id, row):
    """The version's archive bytes: the one kept in staging when its sha256 is still the signed index's, else fetched
    again (and kept). Any other staging content is removed first."""
    staged = _staged(plugin_id, row['version'])
    kept = staged / ARCHIVE
    try:
        data = kept.read_bytes()
        if len(data) == row['archive_bytes'] and hashlib.sha256(data).hexdigest() == row['archive_sha256']:
            return data
    except OSError:
        pass
    shutil.rmtree(staged, ignore_errors=True)
    data = _fetch_archive(plugin_id, row)
    try:
        staged.mkdir(parents=True, exist_ok=True)
        kept.write_bytes(data)
    except OSError:
        pass
    return data


def _same(manifest, plugin_id, row):
    """Refused when the archive holds another plugin or version than the registry's row, or a model file whose format can run
    code and that nobody reviewed."""
    from . import plugin_models
    if manifest['id'] != plugin_id or manifest['version'] != row['version'] or plugin_models.unreviewed(manifest['models'], row):
        raise Refused('bad_files')


def _fits(folder):
    """Refused other_version when the plugin in `folder` needs a package at another version than the engine's own."""
    package = plugin_host.needs_other_in(folder)
    if package:
        raise Refused('other_version', package=package)


def _manifest_of(plugin_id, row, data):
    """(manifest, _may_do) of the archive `data` (checked), read from a copy unpacked in a folder of its own and removed."""
    work = _staged(plugin_id, row['version']) / ('look-%d' % threading.get_ident())
    shutil.rmtree(work, ignore_errors=True)
    try:
        _unpack(data, work / _folder(plugin_id))
        manifest = plugin_host.read_manifest(work / _folder(plugin_id), ours=True)     # the signed list's
        does = _may_do(work / _folder(plugin_id), row)
        _fits(work / _folder(plugin_id))
    except (ValueError, FileNotFoundError):      # no plugin.json, or one that cannot be read
        raise Refused('bad_files') from None
    except OSError as error:
        raise Refused(_disk(error)) from None
    finally:
        shutil.rmtree(work, ignore_errors=True)
    _same(manifest, plugin_id, row)
    return manifest, does


def _may_do(folder, row=None):
    """What the version in `folder` may do, by its own word and the list's (`row`): its permissions, and 'network:<host>'
    for each address. An address alone says 'network' too."""
    from . import plugin_row_actions
    does = (plugin_host._asks(folder) or set()) | (plugin_row_actions._row_asks(row) if row else set())
    return does | ({'network'} if any(one.startswith('network:') for one in does) else set())


def _as_shown(plugin_id, version, does, allow, brought=False):
    """Refused asks_more when the version may do more than the page showed of the plugin before Install was pressed. 'network'
    shown without an address covers any address: the plugin list names none. Nothing said of what was shown: not looked at, but for one
    that another plugin needs (`brought`): the person did not pick it, so what was not said of it was not shown."""
    if not isinstance(allow, dict) or plugin_id not in allow:
        if not brought:
            return
        allow = {plugin_id: []}
    shown = {one for one in allow[plugin_id] if isinstance(one, str)} if isinstance(allow[plugin_id], (list, tuple)) else set()
    anywhere = 'network' in shown and not any(one.startswith('network:') for one in shown)
    if any(one not in shown and not (anywhere and one.startswith('network:')) for one in does):
        raise Refused('asks_more', version=version, asks=sorted(does))


def _chosen(entries, plugin_id, wanted=None, within=''):
    """(entry, row): the version `wanted` (a recipe's) while this FreeVideo can still use it, else the newest it can
    (a version taken down, deprecated, held, out of range or in need of another version of a package the engine has is never
    chosen just because a recipe names it).
    A plugin the registry's stop switch stops is refused before anything of it is fetched, unpacked or installed,
    whatever asks (a canvas, a link, an update): 'paused' (every third-party one, for now) or 'withdrawn' (named).
    within: the range of its versions that another plugin needs (plugin_needs)."""
    stopped = stop_reason(plugin_id)
    if stopped:
        raise Refused(stopped)
    entry = entries.get(plugin_id)
    if entry is None:
        raise Refused('not_found')
    try:
        product = plugin_registry.current_product_version()
        rows = [row for row in entry.get('versions') or [] if isinstance(row, dict) and (not within or plugin_needs.fits(row.get('version'), within))]
        fit = [row for row in rows if not plugin_host.needs_other(row.get('packages') or [])]
        same = [row for row in fit if row.get('version') == wanted]
        row = plugin_registry.usable(dict(entry, versions=same), product) if wanted and same else None
        row = row or plugin_registry.usable(dict(entry, versions=fit), product)
        other = None if row else plugin_registry.usable(dict(entry, versions=rows), product)
    except ValueError:
        row = other = None
    if other is not None:
        raise Refused('other_version', package=plugin_host.needs_other(other['packages']))
    if row is None:
        raise Refused('no_version')
    return entry, row


def stop_reason(plugin_id):
    """'paused' (the stop switch stops every third-party plugin, for now), 'withdrawn' (it names this one), or None."""
    from . import plugin_stop
    return dict(all_third_party='paused', stopped='withdrawn').get(plugin_stop.why(dict(id=plugin_id)))


def _split(item):
    """'<owner>/<name>' or '<owner>/<name>@<version>' (a recipe asks for the version it was made with) → (id, version)."""
    plugin_id, _, version = item.partition('@')
    return plugin_id, (version if VERSION.fullmatch(version) else None)


VERSION = re.compile(r'[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]{1,40})?')


def prepare_one(item, entries=None, within=''):
    """{id, name, author, version, description, permissions, engine, page} of the version that would be installed, or
    {id, reason} (REASONS) when it cannot be. item: an id, or id@version for the version a recipe was made with; when
    that version cannot be installed any more the newest that can is offered, and `asked` says which was named."""
    plugin_id, wanted = _split(item)
    if _folder(plugin_id) is None:
        return dict(id=plugin_id, reason='not_found')
    from . import plugin_row_actions
    if (plugin_host.root() / _folder(plugin_id)).exists() and _folder(plugin_id) not in plugin_row_actions.leaving():
        return dict(id=plugin_id, reason='installed')
    try:
        entries = index([plugin_id]) if entries is None else entries
        entry, row = _chosen(entries, plugin_id, wanted, within)
        manifest, does = _manifest_of(plugin_id, row, _checked_archive(plugin_id, row))
    except Refused as refused:
        return dict(id=plugin_id, reason=refused.reason, **refused.more)
    from .plugin_catalog import listed_words
    who = plugin_registry.author(entry)
    out = dict(id=plugin_id, name=entry['name'], author=who.get('login'), version=row['version'],
               description=manifest['description'], permissions=sorted(one for one in does if not one.startswith('network:')),
               engine=bool(manifest['engine_entry']), page=bool(manifest['web_entry']), **listed_words(entry.get('i18n')))
    if wanted and wanted != row['version']:
        out['asked'] = wanted
    if manifest.get('needs'):
        out['needs'] = manifest['needs']
    return out


def _ids(ids):
    """The items asked for, once per plugin id (the first wins), at most 32."""
    seen, out = set(), []
    for item in ids if isinstance(ids, (list, tuple)) else []:
        if isinstance(item, str) and _split(item)[0] not in seen:
            seen.add(_split(item)[0])
            out.append(item)
    return out[:32]


def prepare(ids):
    try:
        entries = index([_split(i)[0] for i in _ids(ids) if _folder(_split(i)[0])])
    except Refused as refused:
        return [dict(id=_split(i)[0], reason=refused.reason) for i in _ids(ids)]
    return _with_needed([prepare_one(item, entries) for item in _ids(ids)])


def _with_needed(rows):
    """The rows, and after them one for each plugin they need that is not here, and for what those need: as any row, with `needed_by`. A plugin
    that needs one that cannot be had is not offered: its row says `needs`, with which."""
    asked, at = {row['id'] for row in rows}, 0
    while at < len(rows):
        for one, text in (rows[at].get('needs') or {}).items():
            row = next((row for row in rows if row['id'] == one), None)
            if row is None and plugin_needs_here.here(one) is None and len(rows) < 32:
                row = _one_press(one) or prepare_one(one, within=text)
                rows.append(row)
            elif row is not None and 'version' in row and not plugin_needs.fits(row['version'], text):      # asked for as well, or needed by two
                both = ','.join(other['needs'][one] for other in rows if (other.get('needs') or {}).get(one))
                by = row.get('needed_by')
                rows[rows.index(row)] = row = dict(prepare_one(one, within=both), **(dict(needed_by=by) if by else {}))
            if row is not None and one not in asked:
                row.setdefault('needed_by', []).append(rows[at]['id'])
        at += 1
    for _ in rows:      # what cannot be had takes those with it that need it, however long the chain
        gone = {row['id'] for row in rows if 'reason' in row and row['reason'] != 'installed'}
        for at, row in enumerate(rows):
            lost = [one for one in row.get('needs') or () if one in gone or one not in {row['id'] for row in rows} and plugin_needs_here.here(one) is None]
            if lost and 'reason' not in row:
                rows[at] = dict(id=row['id'], reason='needs', needs=lost, **(dict(needed_by=row['needed_by']) if 'needed_by' in row else {}))
    return rows


def _one_press(plugin_id):
    """The row of one of FreeVideo's own that is in it and off until its one press: nothing is fetched for it. None for any other."""
    if not plugin_host.is_available(plugin_id):
        return None
    folder = plugin_host.folder_of(plugin_id)
    try:
        manifest = plugin_host.read_manifest(folder)
    except (OSError, ValueError):
        return None
    from .plugin_catalog import listed_words
    return dict(id=plugin_id, name=manifest['name'], author=plugin_host.OFFICIAL_OWNER, version=manifest['version'], description=manifest['description'],
                permissions=sorted(one for one in _may_do(folder) if not one.startswith('network:')), engine=bool(manifest['engine_entry']), page=bool(manifest['web_entry']),
                **listed_words(manifest['i18n']))


def _again(plugin_id, wanted, left, allow=None, brought=False):
    """For one uninstalled while its files were in use, so its folder is here until the next start. None: not one of those, or its
    folder could be removed now, and it is installed as any other. True: still in use, and turned on again instead. Else why
    that cannot be done either: 'in_use' (another version is asked for, or this one was stopped for good), or taken back. Refused
    asks_more when the one still here may do more than the page showed."""
    from . import plugin_row_actions
    folder = plugin_host.folder_of(plugin_id)
    if folder is None or folder.name not in plugin_row_actions.leaving():
        return None
    try:
        manifest = plugin_host.read_manifest(folder)
    except (OSError, ValueError):
        manifest = None
    if plugin_row_actions.remove_now(plugin_id):
        left.append((plugin_id, plugin_row_actions._models_of(manifest)))
        return None
    if manifest is None or wanted and wanted != manifest['version']:
        return 'in_use'
    if plugin_host.why_not(plugin_id) in ('plugin_paused', 'plugin_withdrawn'):      # taken back since: turned on, it would not run
        return stop_reason(plugin_id) or 'withdrawn'
    _as_shown(plugin_id, manifest['version'], _may_do(folder), allow, brought)
    try:
        return 'in_use' if plugin_host.set_disabled(plugin_id, False) == 'core_stopped' else True
    except Exception:   # noqa: BLE001 - in, and it could not load: its row says so
        return True


def _needs_of(entry, wanted):
    """What the version named, else the newest, says it needs by the list: only the order things go in hangs on it."""
    rows = [row for row in (entry or {}).get('versions') or [] if isinstance(row, dict)]
    row = next((row for row in rows if row.get('version') == wanted), rows[-1] if rows else {})
    return row['needs'] if isinstance(row.get('needs'), dict) else {}


def install(ids, *, busy=lambda: False, allow=None):
    """`allow`: {id: [what the page showed the plugin may do]} (_as_shown); one it does not name is installed as it is, unless another plugin needs it."""
    left = []
    try:
        return _install(ids, busy, left, allow)
    finally:      # the models of an older version removed on the way, unless the one here now needs them
        from . import plugin_row_actions
        for plugin_id, models in left:
            plugin_row_actions._let_go(plugin_id, models)


def _install(ids, busy, left, allow=None):
    """Each plugin into the plugins folder, enabled: {installed, failed: [{id, reason}]}, with version and asks for asks_more
    (_as_shown). One that fails leaves the others to go in. One with an engine part is imported by the engine once nothing
    is being made (`busy`), on a thread of its own."""
    installed, failed = [], []
    for item in _ids(ids):      # FreeVideo's own one-press plugins are already here: no registry, no network
        plugin_id = _split(item)[0]
        if plugin_id in plugin_host.ONE_PRESS:
            if plugin_host.is_available(plugin_id) and plugin_host.install_available(plugin_id, busy=busy):
                installed.append(plugin_id)
            else:
                failed.append(dict(id=plugin_id, reason='installed'))
            continue
        try:
            again = _again(*_split(item), left, allow, len(_ids(ids)) > 1)      # which of them needs which is not known yet
        except Refused as refused:
            failed.append(dict(id=plugin_id, reason=refused.reason, **refused.more))
            continue
        if isinstance(again, str):
            failed.append(dict(id=plugin_id, reason=again))
        elif again:
            installed.append(plugin_id)
    done = {*installed, *(row['id'] for row in failed)}
    ids = [item for item in _ids(ids) if _split(item)[0] not in plugin_host.ONE_PRESS and _split(item)[0] not in done]
    if not ids:
        return dict(installed=installed, failed=failed)
    try:
        entries = index([_split(i)[0] for i in _ids(ids) if _folder(_split(i)[0])])
    except Refused as refused:
        return dict(installed=installed, failed=failed + [dict(id=_split(i)[0], reason=refused.reason) for i in _ids(ids)])
    asked = {_split(item)[0]: item for item in _ids(ids)}
    coming = plugin_needs.in_order(list(asked), lambda one: _needs_of(entries.get(one), _split(asked[one])[1]))      # what one needs goes in before it
    within = {}     # of one that others in this request need, a version that suits them
    for one in asked:
        for needed, text in _needs_of(entries.get(one), _split(asked[one])[1]).items():
            within[needed] = ','.join(part for part in (within.get(needed), text) if part)
    with _lock:
        for at, plugin_id in enumerate(coming):
            _, wanted = _split(asked[plugin_id])
            folder = _folder(plugin_id)
            if folder is None:
                failed.append(dict(id=plugin_id, reason='not_found'))
                continue
            target = plugin_host.root() / folder
            if target.exists():
                failed.append(dict(id=plugin_id, reason='installed'))
                continue
            work = plugin_host.root() / STAGING / ('%s.%d-%d.part' % (folder, os.getpid(), time.time_ns()))
            try:
                _, row = _chosen(entries, plugin_id, wanted, within.get(plugin_id, ''))
                data = _checked_archive(plugin_id, row)   # checked again here: what was looked at is what goes in
                shutil.rmtree(work, ignore_errors=True)
                _unpack(data, work / folder)
                manifest = plugin_host.read_manifest(work / folder, ours=True)
                _same(manifest, plugin_id, row)
                _fits(work / folder)
                _as_shown(plugin_id, row['version'], _may_do(work / folder, row), allow, plugin_id in within)
                lost = [one for one in plugin_needs_here.missing(manifest.get('needs') or {}) if one not in coming[at + 1:]]
                if lost:
                    raise Refused('needs', needs=lost)
                now = time.time()
                with plugin_host.held():        # in its place and its record in one step, for any other program on this computer
                    if target.exists():
                        raise Refused('installed')
                    with plugin_host.changing() as state:      # first: without it the folder would read as one from elsewhere
                        state.setdefault(plugin_id, {})['source'] = dict(kind='registry')
                    _place(work / folder, target)
                    try:
                        os.utime(target, (now, now))
                        plugin_host.set_disabled(plugin_id, False, apply=False)
                    except OSError:      # not on record as on (no room): out again, so that what the person is told is so
                        _place(target, work / folder)
                        raise
            except Refused as refused:
                failed.append(dict(id=plugin_id, reason=refused.reason, **refused.more))
                continue
            except (OSError, ValueError) as error:
                failed.append(dict(id=plugin_id, reason='bad_files' if isinstance(error, (ValueError, FileNotFoundError)) else _disk(error)))
                continue
            finally:
                shutil.rmtree(work, ignore_errors=True)
            shutil.rmtree(_staged(plugin_id, row['version']), ignore_errors=True)
            # An engine part waits for load_live (once nothing is being made); a page-only plugin is on at once.
            if not manifest['engine_entry']:
                plugin_host.apply_now(plugin_id, True)
            installed.append(plugin_id)
            if manifest['engine_entry']:
                plugin_host.load_live(plugin_id, busy=busy)
    return dict(installed=installed, failed=failed)
