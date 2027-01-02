"""Browse completed FreeVideo outputs across ComfyUI/browser restarts."""
import asyncio
import copy
import hashlib
from contextlib import contextmanager, nullcontext, suppress
import io
import json
import logging
import os
import re
import stat
import unicodedata
import sys
import threading
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from . import file_memo, request_paths, shared_file
from .agent import enabled as agent_enabled
from .comfy_assets import output_summary
from . import video_colour
from .runtime_alias import is_junction, checked_real_path, AliasUnavailable
from .long_paths import io_path, plain
from .media_request import MAX_LISTED
from .disk_space import file_reason
from .page_state import FILE as PAGE_FILE, KEPT_BY, name_again
from .stopped_run import LOGS as STOPPED_LOGS
from .system import windows

_ID = re.compile(r'\d{4}-\d{2}-\d{2}/[0-9a-f]{32}')


class _Reading(threading.local):
    kept = None     # what one_video has read so far on this thread; None outside it


_READING = _Reading()


@contextmanager
def one_video():
    """While one saved video is read on this thread, where it lies and each small file of it are asked of the disk once: its
    prompt, its settings and its names each look at the same few files. Nothing is kept once the reading is over."""
    if _READING.kept is not None:       # a reading inside another
        yield
        return
    _READING.kept = {}
    try:
        yield
    finally:
        _READING.kept = None


def _once(key, read):
    kept = _READING.kept
    if kept is None:
        return read()
    if key not in kept:
        kept[key] = read()
    return kept[key]


def _library_root(output_directory):
    return _once(('root', str(output_directory)), lambda: Path(output_directory).resolve() / 'FreeVideo')


def _own(path):
    """Whether `path` is there and is itself: no link and no Windows junction. One look."""
    try:
        info = os.lstat(path)
    except (OSError, ValueError):
        return False
    return not (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400)      # a reparse point


def _straight(library, identity):
    """The video's path where no step of it below the output folder is a link: then it lies where its name says, and following
    it from the disk's root again would find the same. None otherwise."""
    day, run = identity.split('/')
    folder = library / day / run
    path = folder / 'video.mp4'
    if _once(('own', str(library)), lambda: _own(library)) and _own(library / day) and _own(folder) and _own(path):
        return path
    return None


def _video(root, identity):
    if not isinstance(identity, str) or not _ID.fullmatch(identity):
        raise ValueError('Invalid saved video')

    def look():
        library = _library_root(root)
        path = _straight(library, identity)
        if path is None:
            path = (library / identity / 'video.mp4').resolve()
        if not path.is_relative_to(library):
            raise ValueError('Saved video is outside the output folder')
        if _READING.kept is not None:       # resolved and inside: so is its folder (_inside)
            _READING.kept['folder', str(path.parent), str(library)] = True
        return path
    return _once(('video', str(root), identity), look)


def _inside(path, root):
    """Whether a file beside a saved video is the library's own: no link, and not in a folder that leads out of it."""
    if path.is_symlink():
        return False
    if _READING.kept is None:
        return path.resolve().is_relative_to(root)
    return _once(('folder', str(path.parent), str(root)), lambda: path.parent.resolve().is_relative_to(root))


class _Unfinished(ValueError):
    """A run whose summary says it did not finish: not a damaged record."""


def finished(report):
    """Whether a request summary describes a finished video. Upscales by the small frame-wise model (4K, quick 1.5x)
    were once saved without "success"; their summary is written only after the upscale finished, so one that holds the
    upscale result and no "success" at all is a finished video too. A summary that says success is false never is."""
    if not isinstance(report, dict):
        return False
    if report.get('success') is True:
        return True
    return 'success' not in report and isinstance(report.get('frame_upscale'), dict) and bool(report.get('upscaled_work'))


def _report(path):
    return _once(('report', str(path)), lambda: _read_report(path))


def _read_report(path):
    # Read only the small request summary, never tensors, prompts or media.
    with path.with_suffix('.request.json').open('rb') as stream:
        data = stream.read(4 * 1024 * 1024 + 1)
    if len(data) > 4 * 1024 * 1024:
        raise ValueError('Request summary is too large')
    report = json.loads(data)
    if not isinstance(report, dict):
        raise ValueError('Request summary is not an object')
    if not finished(report):
        raise _Unfinished('Video is not complete')
    return report


def _by_hand(client):
    """Whether the task store's `client` is a page, where its person pressed Generate. The shots of a film the assistant
    makes ('production:…') are the assistant's."""
    from .agent.access import OWN_CLIENT
    return bool(OWN_CLIENT.match(str(client or ''))) and not str(client).casefold().startswith('production')


def _agent(folder):
    """The agent job that made this run, from the small record requests leave in workflow.json; None for a request made by
    hand on a page (its client is the canvas or the page itself)."""
    try:
        with (folder / 'workflow.json').open('rb') as stream:
            data = stream.read(64 * 1024 + 1)
        if len(data) > 64 * 1024 or b'"freevideo_agent"' not in data:
            return None
        value = json.loads(data).get('freevideo_agent')
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(value, dict) or _by_hand(value.get('client')):
        return None
    return {key: str(value[key])[:120] for key in ('job', 'label', 'project', 'client') if value.get(key)}


def _identity_of(root, value):
    """The library identity of a video path named by a run, or None for a file elsewhere."""
    try:
        relative = Path(value).resolve().relative_to(Path(root).resolve() / 'FreeVideo')
    except (OSError, ValueError, TypeError):
        return None
    identity = '/'.join(relative.parts[:2])
    return identity if len(relative.parts) == 3 and relative.name == 'video.mp4' and _ID.fullmatch(identity) else None


def _source_identity(root, folder, report):
    """The saved video this run started from: the preview it upscales, or the footage it continues."""
    source = _source_path(folder, report)
    return _identity_of(root, source) if isinstance(source, str) else None


def _source_path(folder, report):
    """The path this run names as the video it started from (see _source_identity), or None."""
    source = (report.get('upscaled_preview') or {}).get('output') if isinstance(report.get('upscaled_preview'), dict) else None
    if not source:
        try:
            with (folder / 'comfy-request.json').open('rb') as stream:
                data = stream.read(1024 * 1024 + 1)
            command = json.loads(data).get('command') if len(data) <= 1024 * 1024 else None
            if isinstance(command, list) and '--continue-from' in command:
                source = command[command.index('--continue-from') + 1]
        except (OSError, ValueError, AttributeError, IndexError):
            pass
    return source if isinstance(source, str) else None


def _prompt_digest(folder):
    try:
        with os.fdopen(os.open(folder / 'prompt.txt', os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
                                | getattr(os, 'O_BINARY', 0)), 'rb') as stream:
            text = stream.read().decode('utf-8').strip()
    except (OSError, ValueError):
        return None
    return hashlib.sha256(text.encode('utf-8')).hexdigest() if text else None


# The same prompt links videos only while each is made within this time of the one before it and from the same
# pictures, clips and audio, across midnight too; the same words hours later, or on other pictures, are another task.
_SITTING_SECONDS = 2 * 3600
_INPUT_FILE = re.compile(r'(?:reference-\d{2}\.(?:png|mp4|wav)|(?:first|last)\.png)')


def _inputs_digest(folder):
    """What the run was given besides words: its reference pictures, clips and audio and its first and last frame."""
    parts = []
    try:
        for entry in sorted(os.scandir(folder), key=lambda item: item.name):
            if _INPUT_FILE.fullmatch(entry.name) and entry.is_file(follow_symlinks=False):
                with open(entry.path, 'rb') as stream:
                    parts.append('%s:%d:%s' % (entry.name, entry.stat().st_size, hashlib.sha256(stream.read(2**20)).hexdigest()))
    except OSError:
        return None
    return hashlib.sha256('\n'.join(parts).encode('utf-8')).hexdigest()[:16]


def _prompt_token(folder):
    """The task token of a run's words and inputs (see _tasks), or None for a run that kept no prompt."""
    digest = _prompt_digest(folder)
    return 'prompt:%s:%s' % (digest, _inputs_digest(folder)) if digest else None


def _tasks(root, rows, facts):
    """Name each row's task: the earliest video connected to it by a preview and its upscale, a continuation,
    one agent job, or the same prompt text and inputs within two hours of the one before. A video with no such link is its own task.
    facts: {id: (the path of the video it started from or None, its prompt token or None)}."""
    parent = {row['id']: row['id'] for row in rows}
    def find(item):
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item
    seen, latest = {}, {}
    for row in sorted(rows, key=lambda row: (row['created_at'], row['id'])):
        identity = row['id']
        tokens = ['id:' + identity]
        path, prompt = facts[identity]
        source = _identity_of(root, path) if path else None
        if source:
            tokens.append('id:' + source)
        if row.get('agent', {}).get('job'):
            tokens.append('job:' + row['agent']['job'])
        if prompt:
            tokens.append(prompt)
        moment = datetime.fromisoformat(row['created_at']).timestamp()
        for token in tokens:
            # Ascending order: a prompt token far from the video before it starts a new sitting.
            if token in seen and not (token.startswith('prompt:') and moment - latest[token] > _SITTING_SECONDS):
                parent[find(identity)] = find(seen[token])
            else:
                seen[token] = identity
            latest[token] = moment
    groups = {}
    for row in rows:
        groups.setdefault(find(row['id']), []).append(row)
    for members in groups.values():
        earliest = min(members, key=lambda row: (row['created_at'], row['id']))['id']
        for row in members:
            row['task'] = earliest


def _favorite(path):
    """A missing or damaged optional sidecar does not hide a saved video."""
    saved = path.with_suffix('.favorite.json')
    try:
        if not _plain(saved):
            return False
        with os.fdopen(os.open(saved, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
                                | getattr(os, 'O_BINARY', 0)), 'rb') as stream:
            data = stream.read(1025)
        value = json.loads(data) if len(data) <= 1024 else None
        return isinstance(value, dict) and value.get('favorite') is True
    except (OSError, ValueError):
        return False


def set_favorite(output_directory, identity, favorite):
    """Change only a completed creation's favorite sidecar, under the delete locks."""
    if type(favorite) is not bool:
        raise ValueError('Invalid favorite state')
    output_directory = checked_real_path(output_directory)
    root = _library_root(output_directory)
    with _PENDING, _RELEASING:
        path = _video(output_directory, identity)
        expected = root / identity / 'video.mp4'
        if path != expected or not all(_plain(p) for p in (root, path.parent.parent, path.parent, path)) or not path.is_file():
            raise ValueError('Saved video is not a regular library creation')
        report = path.with_suffix('.request.json')
        saved = path.with_suffix('.favorite.json')
        if not _plain(report) or saved.is_symlink() or (saved.exists() and (not _plain(saved) or not saved.is_file())):
            raise ValueError('Saved video sidecar is not a regular file')
        _report(path)
        if not path.stat().st_size:
            raise ValueError('Video is empty')
        if favorite:
            from .monitoring import save
            save(saved, dict(favorite=True))
        else:
            saved.unlink(missing_ok=True)
    return dict(id=identity, favorite=favorite)


def _linked(info):
    """Whether an lstat result is a link: a symbolic link, or on Windows a junction or other reparse point."""
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & _REPARSE_POINT)


def _entry_linked(entry):
    """_linked for a folder listing's entry, without another call to the file system where the listing tells it."""
    return entry.is_symlink() or (os.name == 'nt' and _linked(entry.stat(follow_symlinks=False)))


def _saved_videos(root):
    """[(identity, video path, its stat)] of every FreeVideo/<day>/<run>/video.mp4, as a glob of that pattern with
    _video() on each finds them. A path that goes through no link needs no resolving (it is inside the output folder);
    one that does, or a linked FreeVideo folder, is resolved by _video() and kept only when it stays inside."""
    base = root / 'FreeVideo'
    found = []
    try:
        linked = _linked(os.lstat(base))
        days = list(os.scandir(base))
    except OSError:
        return found
    for day in days:
        try:
            runs = list(os.scandir(day.path)) if day.is_dir() else ()
        except OSError:
            continue
        day_linked = linked or _entry_linked(day)
        for run in runs:
            identity = day.name + '/' + run.name
            if not _ID.fullmatch(identity):
                continue
            try:
                info = os.lstat(os.path.join(run.path, 'video.mp4'))
                if day_linked or _entry_linked(run) or _linked(info):
                    path = _video(root, identity)
                    info = path.stat()
                else:
                    path = base / day.name / run.name / 'video.mp4'
            except (OSError, ValueError):
                continue
            found.append((identity, path, info))
    return found


# What the library list shows of each saved video, kept while none of the files it was read from changes (file_memo):
# a list then reads no request summary again. Bounded: a larger library reads the rest each time, as before.
_ROWS = file_memo.Memo(4096)
_ROW_FILES = frozenset(('video.mp4', 'video.request.json', 'video.debug.json', 'video.favorite.json', 'workflow.json',
                        'comfy-request.json', 'media.json', 'prompt.txt'))


def _row_signature(folder):
    """The run folder's own identity (a file added, removed or replaced changes it) and that of each file a library row
    is read from, links marked: None when the folder cannot be listed."""
    try:
        with os.scandir(folder) as entries:
            names = sorted((entry.name, entry.is_symlink()) for entry in entries
                           if entry.name.lower() in _ROW_FILES or _INPUT_FILE.fullmatch(entry.name.lower()))
    except OSError:
        return None
    return (file_memo.stamp(folder),) + tuple((name, link, file_memo.stamp(os.path.join(folder, name))) for name, link in names)


def _list_context():
    """What a row is made from besides its own files, read once per list: whether the Agent's marks are shown, and
    whether this is an offline installation run from the launcher (the encoder notice, output_summary)."""
    from . import comfy_assets
    try:
        with_agent = bool(agent_enabled())
    except Exception as error:
        # Optional attribution must not hide an otherwise valid saved video.
        logging.getLogger(__name__).warning('[FreeVideo] Agent label unavailable: %s', error)
        with_agent = False
    try:
        offline = (comfy_assets.data_root().parent / 'portable.json').is_file()
    except OSError:
        offline = False
    return with_agent, offline, bool(os.environ.get(comfy_assets.launcher_bridge.ENV))


def _library_entry(root, path, relative, context):
    """One saved video as the list reads it from its own files: {state: listed, unreadable or skipped, favorite, and
    for a listed one its summary, Agent record, source path and prompt token}."""
    signature = _row_signature(path.parent)
    key = (str(root), str(path), context)
    if signature is not None:
        kept = _ROWS.get(key, signature)
        if kept is not file_memo.MISSING:
            return kept
    entry, keep = _read_entry(root, path, relative, context[0])
    if signature is not None and keep:
        _ROWS.put(key, signature, entry)
    return entry


def _read_entry(root, path, relative, with_agent):
    """(entry, whether it may be kept): a row whose Agent record could not be read is read again by the next list."""
    is_favorite = _favorite(path)
    try:
        report = _report(path)
    except (FileNotFoundError, _Unfinished):
        # A generation still writing its video has no summary yet; a failed run is not listed.
        return dict(state='skipped', favorite=is_favorite), True
    except OSError:
        # Not kept: a summary another program holds open is read again by the next list.
        return dict(state='unreadable', favorite=is_favorite), False
    except ValueError:
        return dict(state='unreadable', favorite=is_favorite), True
    try:
        summary = output_summary(report, relative)
        # Geometry may gain input metadata in future reports. Keep this API
        # an explicit allowlist, not an export of the retained report.
        summary['geometry'] = {k: v for k, v in summary['geometry'].items()
                               if k in ('width', 'height', 'frames', 'fps', 'seconds')
                               and type(v) in (int, float)}
        if 'encoder_file' in summary:
            # The library API exposes only relative paths.
            summary['encoder_file'] = dict(summary['encoder_file'])
            summary['encoder_file'].pop('path', None)
        if not (root / summary['report']).is_file():
            summary['report'] = None
        # A work a plugin's node made: which plugin and node, and the work it was made from (the page marks it).
        node = report.get('plugin_node')
        if isinstance(node, dict) and all(isinstance(node.get(key), str) for key in ('plugin', 'node')):
            summary['plugin_node'] = {key: node[key][:120] for key in ('plugin', 'node', 'source') if isinstance(node.get(key), str)}
        # A video made without a request of its own (the editor's merged export) can go to 4K but not up one step.
        summary['saved_request'] = (path.parent / 'comfy-request.json').is_file()
        settings = run_settings(path.parent, root / 'FreeVideo') or drawn_settings(report)
        if settings:
            summary['settings'] = settings
    except (OSError, ValueError, TypeError, AttributeError):
        # A partially written or old malformed report must not hide the
        # rest of the library or publish an unfinished generation.
        return dict(state='skipped', favorite=is_favorite), True
    agent, keep = None, True
    try:
        agent = _agent(path.parent) if with_agent else None
    except Exception as error:
        # Optional attribution must not hide an otherwise valid saved video.
        logging.getLogger(__name__).warning('[FreeVideo] Agent label unavailable: %s', error)
        keep = False
    return dict(state='listed', favorite=is_favorite, summary=summary, agent=agent,
                source=_source_path(path.parent, report), prompt=_prompt_token(path.parent)), keep


# The first list after a start reads the summary of every row on its page (about a tenth of a second for 48 on a quiet
# disk, more on a busy one), and the first edit list opens each edit's first video. Once the engine has started and
# nothing is being made, both are read in the background, one row and one edit at a time, so the first opening is as
# quick as the later ones; a request stops it.
WARM_AFTER_SECONDS = 60.
WARM_GIVE_UP_SECONDS = 3600.


def warm_first_page(output_directory, busy, *, pause=.02, saved=None):
    """Read the rows of the list's first page (its 48 newest saved videos) into the kept rows while busy() is false;
    returns how many listed rows were read. `saved`: _saved_videos as it was just read."""
    root = Path(output_directory).resolve()
    from .comfy_chain import hidden_outputs
    hidden = hidden_outputs(root)
    context = _list_context()
    found = sorted(((info.st_mtime_ns, identity, path) for identity, path, info in saved or _saved_videos(root) if info.st_size),
                   key=lambda item: item[:2], reverse=True)
    listed = 0
    for _, identity, path in found:
        if listed > 48 or busy():
            break
        relative = Path('FreeVideo') / identity / 'video.mp4'
        if relative.as_posix() in hidden:
            continue
        started = time.monotonic()
        listed += _library_entry(root, path, relative, context)['state'] == 'listed'
        time.sleep(max(pause, time.monotonic() - started))      # at most half of the time, as make_thumbnails
    return listed


async def _read_ahead(server, output_directory):
    """On the loop the host serves on: WARM_AFTER_SECONDS after it starts, the read-ahead (_warm_later)."""
    await asyncio.sleep(WARM_AFTER_SECONDS)
    _warm_later(server, output_directory)


def _warm_later(server, output_directory):
    """warm_first_page, then the edit list's covers (comfy_editor.warm_covers) and the thumbnails that are missing, once in a
    thread of their own when the start's own reading is over: never while a request is queued or running, nor while the
    startup read of the model files goes on; on Linux at the lowest priority."""
    from .encoder_prewarm import IDLE

    def busy():
        queue = getattr(server, 'prompt_queue', None)
        prefetch = IDLE.thread
        return bool(queue is not None and queue.get_tasks_remaining() > 0) or bool(prefetch and prefetch.is_alive())

    def work():
        try:
            if sys.platform.startswith('linux'):
                os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 19)  # this thread only
        except (OSError, AttributeError):
            pass
        try:
            deadline = time.monotonic() + WARM_GIVE_UP_SECONDS
            while busy():
                if time.monotonic() > deadline:
                    return
                time.sleep(5)
            folder = output_directory()
            saved = _saved_videos(Path(folder).resolve())
            warm_first_page(folder, busy, saved=saved)
            from .comfy_editor import warm_covers
            warm_covers(folder, busy)
            make_thumbnails(folder, busy, saved=saved)
        except Exception:
            # Optional: the list reads the rows itself when it is opened.
            logging.getLogger(__name__).debug('[FreeVideo] Creations were not read ahead.', exc_info=True)
    thread = threading.Thread(target=work, name='freevideo-library-warm', daemon=True)
    thread.start()
    return thread


# How many videos in a row that belong to no task of the page end the look past its end; how far back a source is followed.
_OTHERS, _SOURCES = 6, 64


def _beyond(root, rows, facts, rest, read):
    """The videos older than a page that belong to a task on it (see _tasks), as light rows; their facts are added to
    `facts`. Without them a task that a page's end divides would have another name, and a number of videos of its own, on
    each side of it. Read are the videos within a sitting of the page's end, until several others in a row, and those
    the page's own started from. rest: (time in ns, id) of the older videos, newest first; read(id): its row and facts, or None."""
    sitting, out, known, others = _SITTING_SECONDS * 10**9, [], {row['id'] for row in rows}, 0
    oldest = {}                                             # the oldest video found so far of each prompt and Agent job

    def tokens(row):
        job = row.get('agent', {}).get('job')
        return [token for token in (facts[row['id']][1], job and 'job:' + job) if token]
    for row in rows:
        for token in tokens(row):
            oldest[token] = int(row['cursor'].split(':', 1)[0])        # newest first: the last one stays
    for stamp, identity in rest:
        if others >= _OTHERS or not oldest or stamp < min(oldest.values()) - sitting:
            break
        found = read(identity)
        if found is None:
            others += 1
            continue
        row, facts[identity] = found
        if not any(token in oldest and stamp >= oldest[token] - sitting for token in tokens(row)):
            del facts[identity]
            others += 1
            continue
        oldest.update(dict.fromkeys(tokens(row), stamp))
        out.append(row)
        known.add(identity)
        others = 0
    for identity in list(known):                         # what each was made from, back to the first
        for _ in range(_SOURCES):
            path = facts[identity][0]
            identity = _identity_of(root, path) if path else None
            if identity is None or identity in known:
                break
            found = read(identity)
            if found is None:
                break
            facts[identity] = found[1]
            out.append(found[0])
            known.add(identity)
    return out


def list_videos(output_directory, *, before=None, limit=24, favorite=None):
    """Return a stable newest-first page, with only relative output paths. A row whose task has videos on later pages says
    how many the task has (`together`)."""
    if not 1 <= limit <= 48:
        raise ValueError('Invalid page size')
    if favorite is not None and type(favorite) is not bool:
        raise ValueError('Invalid favorite filter')
    cursor = None
    if before:
        stamp, identity = before.split(':', 1)
        if not stamp.isdigit() or not _ID.fullmatch(identity):
            raise ValueError('Invalid page cursor')
        cursor = (int(stamp), identity)
    root = Path(output_directory).resolve()
    from .comfy_chain import hidden_outputs
    hidden = hidden_outputs(root)
    candidates = []
    for identity, path, info in _saved_videos(root):
        key = (info.st_mtime_ns, identity)
        if info.st_size and (cursor is None or key < cursor):
            candidates.append((key, path, info))
    rows, unreadable, facts = [], [], {}
    context = _list_context()
    from .comfy_progress import REPORTS
    tokens = REPORTS.tokens(root)
    if tokens:
        REPORTS.roots.add(root / 'FreeVideo')  # a token of an earlier service stays readable
    candidates.sort(key=lambda item: item[0], reverse=True)
    for at, (key, path, info) in enumerate(candidates):
        relative = Path('FreeVideo') / key[1] / 'video.mp4'
        if relative.as_posix() in hidden:
            continue
        entry = _library_entry(root, path, relative, context)
        if favorite is not None and entry['favorite'] != favorite:
            continue
        if entry['state'] == 'unreadable':
            # Summaries are replaced atomically, so one that cannot be read is damaged.
            unreadable.append(key)
            continue
        if entry['state'] != 'listed':
            continue
        # The kept row is shared by later lists: each list gets its own copy.
        summary = copy.deepcopy(entry['summary'])
        if entry['agent']:
            summary['agent'] = dict(entry['agent'])
        if key[1] + '/video.mp4' in tokens:
            summary['report_id'] = tokens[key[1] + '/video.mp4']
        facts[key[1]] = entry['source'], entry['prompt']
        _not_used(root, key[1], summary)
        rows.append(dict(summary, id=key[1], bytes=info.st_size, favorite=entry['favorite'],
                         created_at=datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(),
                         cursor=str(key[0]) + ':' + key[1]))
        if len(rows) > limit:
            break
    more = len(rows) > limit
    rows = rows[:limit]
    if more:
        infos = {key[1]: (path, info) for key, path, info in candidates[at:]}

        def read(identity):
            if identity not in infos:
                return None
            relative = Path('FreeVideo') / identity / 'video.mp4'
            path, info = infos[identity]
            entry = None if relative.as_posix() in hidden else _library_entry(root, path, relative, context)
            if entry is None or entry['state'] != 'listed' or favorite is not None and entry['favorite'] != favorite:
                return None
            row = dict(id=identity, created_at=datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat())
            if entry['agent']:
                row['agent'] = entry['agent']
            return row, (entry['source'], entry['prompt'])
        older = _beyond(root, rows, facts, [key for key, _, _ in candidates[at:]], read)
        _tasks(root, [*rows, *older], facts)
        beyond = {row['task'] for row in older}
        for row in rows:
            if row['task'] in beyond:
                row['together'] = sum(other['task'] == row['task'] for other in [*rows, *older])
    else:
        _tasks(root, rows, facts)
    next_cursor = rows[-1]['cursor'] if more else None
    for row in rows:
        row.pop('cursor')
    # Each page counts the damaged summaries in its own range, so the pages add up.
    last = (int(next_cursor.split(':', 1)[0]), next_cursor.split(':', 1)[1]) if next_cursor else None
    return dict(items=rows, next=next_cursor, unreadable=sum(last is None or key > last for key in unreadable))


def library_video(output_directory, identity):
    """One saved video as the library's pages list it (the same row, as its own task), or None when they do not list
    it: no such video (deleted), a part a long video keeps hidden, a run that did not finish, or a damaged summary.
    Only a library id (YYYY-MM-DD/<32 hex>) is taken: anything else is a ValueError. A folder that cannot be read is an
    OSError, as for a page."""
    root = Path(output_directory).resolve()
    path = _video(root, identity)
    try:
        info = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    if not info.st_size:
        return None
    relative = Path('FreeVideo') / identity / 'video.mp4'
    from .comfy_chain import hidden_outputs
    if relative.as_posix() in hidden_outputs(root):
        return None
    entry = _library_entry(root, path, relative, _list_context())
    if entry['state'] != 'listed':
        return None
    summary = copy.deepcopy(entry['summary'])
    if entry['agent']:
        summary['agent'] = dict(entry['agent'])
    from .comfy_progress import REPORTS
    tokens = REPORTS.tokens(root)
    if tokens:
        REPORTS.roots.add(root / 'FreeVideo')
    if identity + '/video.mp4' in tokens:
        summary['report_id'] = tokens[identity + '/video.mp4']
    _not_used(root, identity, summary)
    row = dict(summary, id=identity, bytes=info.st_size, favorite=entry['favorite'],
               created_at=datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat())
    _tasks(root, [row], {identity: (entry['source'], entry['prompt'])})
    return row


def _not_used(root, identity, row):
    """A joined video keeps no request, so what was chosen for it and not used (levels.not_used) is read of the part it begins with."""
    if row.get('settings') or row.get('saved_request'):
        return
    from .comfy_chain import first_part
    part = first_part(identity)
    try:
        said = part and (run_settings(root / 'FreeVideo' / part, root / 'FreeVideo').get('made') or {}).get('acceleration_not_used')
    except (OSError, ValueError, TypeError, AttributeError):
        return          # the part is gone or cannot be read: the video is listed without it
    if said:
        row['acceleration_not_used'] = said


def videos_together(output_directory, identity):
    """The videos made together with this one (its task, _tasks), over the whole library and not one page, newest first; None
    when the library does not list it. dict(items, earlier, prompt or prompts):

    earlier: videos of the same prompt and inputs made before all of these, on another day or hours before. `prompt` when all of
    the task have the same words; else no earlier ones, and `prompts` with the words of each by its id."""
    root = Path(output_directory).resolve()
    _video(root, identity)      # only a library id
    from .comfy_chain import hidden_outputs
    hidden = hidden_outputs(root)
    context, found, facts, light = _list_context(), {}, {}, []
    for one, path, info in _saved_videos(root):
        relative = Path('FreeVideo') / one / 'video.mp4'
        if not info.st_size or relative.as_posix() in hidden:
            continue
        entry = _library_entry(root, path, relative, context)
        if entry['state'] != 'listed':
            continue
        found[one], facts[one] = (info, entry), (entry['source'], entry['prompt'])
        light.append(dict(id=one, created_at=datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(),
                          **(dict(agent=entry['agent']) if entry['agent'] else {})))
    if identity not in found:
        return None
    _tasks(root, light, facts)
    light.sort(key=lambda row: (found[row['id']][0].st_mtime_ns, row['id']), reverse=True)
    named = {row['id']: row['task'] for row in light}
    task = named[identity]
    together = [row['id'] for row in light if row['task'] == task]
    # prompt:<words>:<inputs>, see _prompt_token; a run that kept no prompt says nothing against the others' words.
    tokens = {facts[one][1] for one in together} - {None}
    same = len({token.rsplit(':', 1)[0] for token in tokens}) <= 1
    oldest = min(found[one][0].st_mtime_ns for one in together)
    earlier = [row['id'] for row in light if same and row['task'] != task and facts[row['id']][1] in tokens
               and found[row['id']][0].st_mtime_ns < oldest]
    from .comfy_progress import REPORTS
    reports = REPORTS.tokens(root)
    if reports:
        REPORTS.roots.add(root / 'FreeVideo')

    def full(one):
        info, entry = found[one]
        row = dict(copy.deepcopy(entry['summary']), id=one, bytes=info.st_size, favorite=entry['favorite'], task=named[one],
                   created_at=datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat())
        if entry['agent']:
            row['agent'] = dict(entry['agent'])
        if one + '/video.mp4' in reports:
            row['report_id'] = reports[one + '/video.mp4']
        _not_used(root, one, row)
        return row

    def words(one):
        try:
            return prompt_text(output_directory, one) or ''
        except (OSError, ValueError):
            return ''
    result = dict(items=[full(one) for one in together], earlier=[full(one) for one in earlier])
    if same:
        result['prompt'] = next((text for text in map(words, together) if text), '')
    else:
        result['prompts'] = {one: words(one) for one in together}
    return result


# What a canvas card shows of each saved video, kept as _ROWS keeps the list's rows: a canvas shows every video there is, and
# each was read from seven files at every opening.
_WORKS = file_memo.Memo(4096)


def saved_work(output_directory, identity):
    """One finished saved video, as a canvas card shows it: its geometry, prompt, favourite mark and when it was made.
    ValueError (or OSError) when the identity does not name a finished video in the library; only relative names."""
    from .comfy_progress import REPORTS
    with one_video():
        path = _video(output_directory, identity)
        # By its name too: a folder that is a link to another video's is a work of its own.
        signature, key = _row_signature(path.parent), (str(path), identity)
        kept = file_memo.MISSING if signature is None else _WORKS.get(key, signature)
        if kept is file_memo.MISSING:
            kept, alone = _read_work(output_directory, identity, path)
            if signature is not None and alone:
                _WORKS.put(key, signature, kept)
        library = _library_root(output_directory)
    # Its diagnostic report, as the library's row has it (the card's menu offers Download report with it).
    tokens = REPORTS.tokens(library.parent)
    if tokens:
        REPORTS.roots.add(library)
    report_id = tokens.get(identity + '/video.mp4')
    return dict(kept, geometry=dict(kept['geometry']), **({} if report_id is None else {'report_id': report_id}))


def _read_work(output_directory, identity, path):
    """(saved_work without its report, whether the video's own files say all of it): a larger copy and a joined video are named
    by the video they were made from, which may go or change by itself."""
    info = path.stat()
    if not info.st_size:
        raise ValueError('Saved video is empty')
    report = _report(path)
    summary = output_summary(report, Path('FreeVideo') / identity / 'video.mp4')
    geometry = {k: v for k, v in summary['geometry'].items()
                if k in ('width', 'height', 'frames', 'fps', 'seconds') and type(v) in (int, float)}
    try:
        prompt = prompt_text(output_directory, identity)
    except (OSError, ValueError, UnicodeDecodeError):
        prompt = None
    # Whether it can be upscaled one step, as the library tells it: a preview needs its second pass first; a video made
    # without a request of its own (the editor's merged export) can go to the larger sizes only.
    typed = typed_prompt(output_directory, identity, prompt)
    sent = _saved_json(path.with_name('comfy-request.json'), _library_root(output_directory))
    alone = bool(prompt) and not (isinstance(sent, dict) and (sent.get('upscaled_preview') or sent.get('upscaled_work')))
    return dict(id=identity, geometry=geometry, prompt=prompt, **({} if typed is None else {'typed': typed}),
                favorite=_favorite(path),
                request_seconds=summary.get('request_seconds'),
                created_at=datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(),
                preview=bool(summary.get('preview')), saved_request=path.with_name('comfy-request.json').is_file()), alone

def prompt_text(output_directory, identity):
    """The text a saved video was made from, or None for a run that kept none."""
    path = _video(output_directory, identity)
    root = _library_root(output_directory)
    saved = path.with_name('prompt.txt')
    if not _inside(saved, root):
        raise ValueError('Saved prompt is outside the library or is a symbolic link')
    _report(path)
    try:
        with os.fdopen(os.open(saved, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)), 'rb') as stream:
            data = stream.read()
    except FileNotFoundError:
        return None
    return data.decode('utf-8').strip()


_TITLE_LETTERS = 120
_CONTROL = re.compile(r'[\x00-\x1f\x7f-\x9f]')


def edit_given(output_directory, identity):
    """What the edit that made a saved video was asked with (plugin_node_queue._given), for the page that sets it up once
    more: dict(type, inputs, again, answer, own), or None for a video that no edit made or whose edit kept nothing. `answer` is there where the
    whole video was described, `own` true where the person wrote that."""
    node = _report(_video(output_directory, identity)).get('plugin_node')
    if not isinstance(node, dict) or not isinstance(node.get('given'), dict) or not all(isinstance(node.get(key), str) for key in ('plugin', 'node')):
        return None
    return dict(type='%s.%s' % (node['plugin'], node['node']), inputs=node['given'], again=node['again'] if type(node.get('again')) is int else 0,
                **(dict(answer=node['answer'], own=node.get('own') is True) if isinstance(node.get('answer'), (dict, list)) else {}))


def prompt_title(output_directory, identity):
    """An exported edit's name, or a joined film's, as its receipt keeps it (editor_export.name, sequence.label), or what a
    plugin's work was called when it was made (plugin_node.title), on one line and at most 120 letters; None for a
    generated video or when there is none."""
    path = _video(output_directory, identity)
    root = _library_root(output_directory)
    saved = path.with_suffix('.request.json')
    try:
        if not _inside(saved, root):
            return None
        with os.fdopen(os.open(saved, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)), 'rb') as stream:
            report = json.loads(stream.read(1 << 20).decode('utf-8'))
        name = ((report.get('editor_export') or {}).get('name') or (report.get('sequence') or {}).get('label')
                or (report.get('plugin_node') or {}).get('title')) if isinstance(report, dict) else None
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(name, str):
        return None
    return _short(_one_line(name))


def _one_line(text):
    # Control characters, and format characters (bidirectional marks, zero-width ones) that could turn a name around.
    return ' '.join(''.join('' if unicodedata.category(ch) == 'Cf' else ' ' if _CONTROL.match(ch) else ch for ch in text).split())


def _short(line):
    """A line as a title: at most _TITLE_LETTERS with … where it was cut; None when it is empty."""
    if not line:
        return None
    return line[:_TITLE_LETTERS].strip() + ('…' if len(line) > _TITLE_LETTERS else '')


# A video is never named by text written for the model: the definitions of "@name" (web/cast_mention.js,
# agent/drama.py) or a rewrite in its sections. Trigger words and the replace-person mark may stand in front of either.
# Words of the user's own that only name a section are neither.
_FRONT = r'\s*(?:[^\n]{1,400}?, )??(?:body_swap:\s*)?'
_DEFINITIONS = re.compile(
    _FRONT + r'(?:subject_definitions: <Subject 1> is '
    r'(?:(?!\s(?:summary|retention_analysis|detailed_description|integrated_multimodal_description):)[\s\S])*?'
    r'(?:<Picture \d+> shows? its appearance[.;]|<Audio \d+> is its voice\.)'
    r'|(?:setting|prop): [\s\S]*?<Picture \d+> shows the (?:place|object)\.)')
# The sections a rewrite is written in (prompt_vlm/rules.py), every heading on a line of its own and in this order, to
# the last one: words that only mention a section are not these. An edited rewrite has no summary (prompt_sections.js).
_REWRITTEN = re.compile(
    _FRONT + r'(?:subject_definitions:[\s\S]*?\n\s*)?'
    r'(?:integrated_multimodal_description:|(?:summary:[\s\S]*?\n\s*)?retention_analysis:[\s\S]*?\n\s*detailed_description:)'
    r'[\s\S]*?\n\s*overall_soundscape:[\s\S]*?\n\s*non_diegetic_music:')
# Both patterns are in web/shown_prompt.js and app/src/studio/run/shown.ts too.
# Where the definitions end: after the last sentence a written-out one closes with (a description may hold line breaks
# and blank lines of its own), else at the first blank line or the first field of a structured prompt.
_DEFINED = re.compile(r'(?:its appearance|its voice|shows the place|shows the object)\.[ \t]*\n\s*')
_AFTER = re.compile(r'\n\s*\n|\n(?=[a-z_]+:)')
# A structured prompt is read by its picture description, without the field name or the [Shot n] marks.
_VISUAL_FIELD = re.compile(r'(?m)(?:^|, |body_swap:)[^\S\n]*(?:integrated_multimodal_description|detailed_description)[^\S\n]*:\s*')
_NEXT_FIELD = re.compile(r'(?m)^[^\S\n]*[a-z][a-z_]*[^\S\n]*:')
_SHOT_MARK = re.compile(r'^\s*(\[[^\]\n]{1,40}\]\s*)+')
# The first words a rewrite says of a subject: "<Subject 1> is a young woman, from <Picture 1>."
_LOOK = re.compile(r'<Subject (\d+)>(?:\s+is\b|\s*[:=–—-])\s*([^\n,.;:(<]+)')
_TYPED_LETTERS = 500


def typed_prompt(output_directory, identity, prompt, letters=_TYPED_LETTERS):
    """What to call a video whose prompt does not name it, on one line, at most `letters` (None: all of it): for a
    prompt written for the model, the words typed for it, else its picture description; for a joined video, which kept
    no prompt, the one description it was made from, else its first part's name; for a prompt sent in other words than its
    person's (their English), the person's. None for any other video, which is
    named by its prompt."""
    sent = str(prompt or '')
    if not sent.strip():
        return _first_part_name(output_directory, identity, letters)
    named = bool(_DEFINITIONS.match(sent))
    written = named or bool(_REWRITTEN.match(sent))
    try:
        folder = _video(output_directory, identity).parent
    except (OSError, ValueError):
        return None
    if not written:
        words = _other_words(output_directory, folder, sent)
        return None if words is None else _one_line(words)[:letters].strip() or None
    words = _kept_words(output_directory, folder, sent, named)
    if words is None:
        words = _names_back(sent) if named else _pictured(sent)
    return _one_line(words)[:letters].strip() or None


def request_name(prompt, workflow, letters=_TYPED_LETTERS):
    """What to call a video that was asked for and not made, on one line: the words typed for it, as its workflow keeps them, else what
    the model was to be sent, read as typed_prompt reads it."""
    def written(text, how):
        # A text that is little but headings would keep the patterns busy for minutes; no rewrite has each more than once or twice.
        return sum(map(text.count, ('subject_definitions:', 'retention_analysis:', '_description:', 'overall_soundscape:', '<Subject 1> is '))) < 20 and how.match(text)
    sent = next((str(node['inputs'].get('text') or '') for node in prompt.values()
                 if isinstance(node, dict) and node.get('class_type') == 'FreeVideoGenerate' and isinstance(node.get('inputs'), dict)), '')
    own = _own_words(workflow)
    found = {own} if own is not None else {_typed_in(node, box) for node, box in _boxes(workflow)}
    found = [words for words in found if words.strip() and not written(words, _DEFINITIONS) and not written(words, _REWRITTEN)]
    words = found[0] if len(found) == 1 else _names_back(sent) if written(sent, _DEFINITIONS) else _pictured(sent) if written(sent, _REWRITTEN) else sent
    return _one_line(words)[:letters].strip()


def _first_part_name(output_directory, identity, letters):
    """What a joined video is called, or None: by its whole description (_whole_name), else as its first part. A larger
    copy of one asks the video it was made from."""
    from .comfy_chain import first_part
    root = _library_root(output_directory)
    seen = set()
    while identity not in seen and len(seen) < 8:
        seen.add(identity)
        earlier = first_part(identity)
        if earlier is not None:
            whole = _whole_name(output_directory, identity, earlier)
            if whole:
                return whole[:letters].strip()
        else:
            state = _saved_json(root / identity / 'comfy-request.json', root)
            source = state.get('upscaled_work') if isinstance(state, dict) else None
            earlier = _identity_of(output_directory, source) if isinstance(source, str) else None
        if earlier is None:
            return None
        identity = earlier
        try:
            text = prompt_text(output_directory, identity)
        except (OSError, ValueError):
            return None
        if text:
            return typed_prompt(output_directory, identity, text, letters) or _one_line(text)[:letters].strip() or None
    return None


def _whole_name(output_directory, joined, first):
    """The description of a long video made from one: the words typed for it, which every part's workflow keeps (a
    canvas or an assistant keeps them in its own record), else what its chain was sent. None when its parts were
    described one by one, or neither is kept any more."""
    from .comfy_chain import description
    sent = description(joined)
    if sent is None:
        return None
    found = whole_words(output_directory, first, sent)
    words = found[0] if len(found) == 1 else sent
    if _DEFINITIONS.match(words):
        words = _names_back(words)
    elif _REWRITTEN.match(words):
        words = _pictured(words)
    return _one_line(words) or None


def whole_words(output_directory, first, sent):
    """The words typed for a long video, as the workflow of its first part keeps them: none, one, or several when it cannot
    be told which. `sent`: what its chain was sent ('' when no longer kept)."""
    root = _library_root(output_directory)
    saved = _saved_json(root / first / 'workflow.json', root)
    own = _own_words(saved)
    if own is not None:
        found = {own}
    else:
        boxes = list(_boxes(saved))
        if sent:
            named = bool(_DEFINITIONS.match(sent))
            boxes = [(node, box) for node, box in boxes if _was_sent(box, sent, named)]
        elif len(boxes) != len(_generators(saved)):
            boxes = []  # a node took its words over a link, and a forgotten chain cannot tell whether that node ran
        found = {_typed_in(node, box) for node, box in boxes}
    return [words for words in found if words.strip() and not _DEFINITIONS.match(words) and not _REWRITTEN.match(words)]


def _own_words(saved):
    """The words a canvas or an assistant kept with a run in its saved workflow, or None."""
    agent = saved.get('freevideo_agent') if isinstance(saved, dict) else None
    metadata = agent.get('metadata') if isinstance(agent, dict) else None
    words = metadata.get('prompt_text') if isinstance(metadata, dict) else None
    return words if isinstance(words, str) else None


def _generators(saved):
    """The generate nodes of a saved workflow."""
    nodes = saved.get('nodes') if isinstance(saved, dict) else None
    return [node for node in nodes if isinstance(node, dict) and node.get('type') == 'FreeVideoGenerate'] \
        if isinstance(nodes, list) else []


def _boxes(saved):
    """The generate nodes of a saved workflow, each with the words in its box. A text linked in from another node
    leaves the box with words that were not sent, so such a node is left out."""
    for node in _generators(saved):
        values = node.get('widgets_values')
        linked = any(isinstance(row, dict) and row.get('name') == 'text' and row.get('link') is not None
                     for row in node.get('inputs') or ())
        if not linked and isinstance(values, list) and values and isinstance(values[0], str):
            yield node, values[0]


def _first_made(output_directory, folder):
    """The folder of the video a larger copy was made from (a preview's second pass, an upscale), through every copy
    between them; the folder itself for any other video, or once that video is gone. A copy takes its prompt, media,
    size and seed from there. Its own saved workflow is whatever the page sent with it, which may have moved on since."""
    root = _library_root(output_directory)
    seen = set()
    while folder not in seen and len(seen) < 8:
        seen.add(folder)
        state = _saved_json(folder / 'comfy-request.json', root)
        source = (state.get('upscaled_preview') or state.get('upscaled_work')) if isinstance(state, dict) else None
        earlier = _identity_of(output_directory, source) if isinstance(source, str) else None
        if earlier is None or not (root / earlier / 'workflow.json').is_file():
            break
        folder = root / earlier
    return folder


def _kept_words(output_directory, folder, sent, named):
    """The words kept with a run: a canvas's or an assistant's own record, else the sentence a rewrite was made from or
    the box of the generate node in its saved workflow. A larger copy asks the video it was made from (_first_made).
    None when there are none, they were written for the model themselves, the prompt has names
    written out and they hold no "@", the run is a part of a long video, or a background chain made it from words that
    are not the box's."""
    root = _library_root(output_directory)
    folder = _first_made(output_directory, folder)
    saved = _saved_json(folder / 'workflow.json', root)
    if not isinstance(saved, dict):
        return None
    # Every part of a long video is sent with one workflow, whose box does not hold this part's words. Its receipt says
    # how many parts there were (generation.run); a video extended on its own is a chain of one.
    receipt = _saved_json(folder / 'video.request.json', root)
    chain = receipt.get('chain') if isinstance(receipt, dict) else None
    if isinstance(chain, dict) and type(chain.get('count')) is int and chain['count'] > 1:
        return None
    own = _own_words(saved)
    if own is not None:
        found = {own}
    else:
        found = set()
        for node, box in _boxes(saved):
            # A part that waited its turn is started later, when the box may hold other words.
            if not isinstance(chain, dict) or _was_sent(box, sent, named):
                found.add(_typed_in(node, box))
    found = [words for words in found if words.strip() and (not named or '@' in words)
             and not _DEFINITIONS.match(words) and not _REWRITTEN.match(words)]
    return found[0] if len(found) == 1 else None


def _other_words(output_directory, folder, sent):
    """The words a canvas or an assistant kept with a run that was sent others, such as their English; None when it was
    sent the same words, or kept none. A part of a long video keeps the words of the whole."""
    root = _library_root(output_directory)
    folder = _first_made(output_directory, folder)
    own = _own_words(_saved_json(folder / 'workflow.json', root))
    if own is None or not own.strip() or _one_line(own) == _one_line(sent) or _DEFINITIONS.match(own) or _REWRITTEN.match(own):
        return None
    receipt = _saved_json(folder / 'video.request.json', root)
    chain = receipt.get('chain') if isinstance(receipt, dict) else None
    return None if isinstance(chain, dict) and type(chain.get('count')) is int and chain['count'] > 1 else own


# A word, or one character of a script written without spaces; numbers, times and marks are not counted.
_UNSPACED = r'\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff'
_WORD = re.compile(rf'[{_UNSPACED}]|[^\W\d_{_UNSPACED}]+')


def _was_sent(box, sent, named):
    """Whether every word of the box is in what was sent, in the box's order. Of a rewrite, the box's first paragraph is
    asked for: the box shows the sound under a heading of its own."""
    if _REWRITTEN.match(sent):
        box = box.strip().split('\n\n')[0]
    rest = iter(_WORD.findall((_names_back(sent) if named else sent).lower()))
    words = _WORD.findall(box.lower())
    return bool(words) and all(word in rest for word in words)


def _typed_in(node, box):
    """The sentence the box's rewrite was made from, while the box still holds that rewrite (or, for one made while the
    request waited, the sentence itself); else the box."""
    properties = node.get('properties')
    versions = properties.get('freevideo_prompt_versions') if isinstance(properties, dict) else None
    if not isinstance(versions, dict) or versions.get('selected') != 'rewritten':
        return box
    original = versions.get('original')
    if isinstance(original, str) and original.strip() and box in (versions.get('rewritten'), original):
        return original
    return box


def _names_back(prompt):
    """A written-out prompt without its definitions, each <Subject N> back to "@name", for a video that kept no typed
    words (an assistant's production, a part of a long video, a copy whose source is gone)."""
    text = prompt.lstrip()
    end = _DEFINED.search(text) or _AFTER.search(text)
    head, body = (text[:end.end()], text[end.end():]) if end else (text, '')
    names = dict(re.findall(r'<Subject (\d+)> is ([^\n]*?)(?: \(also called [^()\n]*\))?[:.](?=\s|$)', head))
    if not body.strip():
        return ' '.join('@' + name for name in names.values())
    field = _VISUAL_FIELD.search(body)
    if field:
        body = _description(body, field)
    return re.sub(r'<Subject (\d+)>', lambda found: '@' + names[found[1]] if found[1] in names else found[0], body)


def _pictured(prompt):
    """A rewrite's picture description, each <Subject N> back to the first words said of it, for a video that kept no
    typed words."""
    field = _VISUAL_FIELD.search(prompt)
    looks = {}
    for number, words in _LOOK.findall(prompt[:field.start()]):
        looks.setdefault(number, words.strip())
    body = re.sub(r'<Subject (\d+)>', lambda found: looks.get(found[1]) or found[0], _description(prompt, field)).lstrip()
    return body[:1].upper() + body[1:]


def _description(text, field):
    rest = text[field.end():]
    end = _NEXT_FIELD.search(rest)
    return _SHOT_MARK.sub('', rest[:end.start()] if end else rest)


def prompt_names(output_directory, identity, prompt):
    """What a list calls a video whose prompt was written for the model: `typed`, the words typed for it, and `title`
    unless its maker already named it (an assistant's or a canvas card's label). {} for any other video."""
    # All of it: the page can put it back into the prompt box.
    typed = typed_prompt(output_directory, identity, prompt, letters=None)
    if typed is None:
        return {}
    named = (_agent(_video(output_directory, identity).parent) or {}).get('label')
    return dict(typed=typed) if named else dict(title=_short(typed), typed=typed)


def prompt_seed(output_directory, identity):
    """The seed a saved video was generated with, or None (an export, an import, an old or damaged receipt)."""
    path = _video(output_directory, identity)
    root = _library_root(output_directory)
    saved = path.with_name('comfy-request.json')
    try:
        if not _inside(saved, root):
            return None
        with os.fdopen(os.open(saved, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)), 'rb') as stream:
            data = stream.read(4 * 1024**2 + 1)
        state = json.loads(data) if len(data) <= 4 * 1024**2 else None
    except (OSError, ValueError):
        return None
    seed = state.get('seed') if isinstance(state, dict) and state.get('status') == 'complete' else None
    return seed if type(seed) is int and 0 <= seed < 2**64 else None


def _saved_json(path, root):
    """A small JSON file of a saved run, read the way prompt_seed reads its request: inside the library, not through a
    link, at most 4 MiB. None when it is missing or cannot be read."""
    return _once(('json', str(path), str(root)), lambda: _read_json(path, root))


def _read_json(path, root):
    try:
        if not _inside(path, root):
            return None
        with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)), 'rb') as stream:
            data = stream.read(4 * 1024**2 + 1)
        return json.loads(data) if len(data) <= 4 * 1024**2 else None
    except (OSError, ValueError):
        return None


def _media_lists(workflow):
    """The media list each generate node of a saved workflow was given: [rows] per generate node ([] for one with no
    media), or None when a generate node takes its media from anything but a Media node, or a list cannot be read."""
    nodes = workflow.get('nodes') if isinstance(workflow, dict) else None
    links = workflow.get('links') if isinstance(workflow, dict) else None
    if not isinstance(nodes, list) or not isinstance(links, list):
        return None
    by_id = {str(node.get('id')): node for node in nodes if isinstance(node, dict)}
    # A link is [id, origin, origin slot, target, target slot, type] in a saved workflow, an object in a newer one.
    origins = {}
    for link in links:
        if isinstance(link, list) and len(link) >= 4:
            origins[str(link[0])] = str(link[1])
        elif isinstance(link, dict) and 'id' in link and 'origin_id' in link:
            origins[str(link['id'])] = str(link['origin_id'])
    lists = []
    for node in nodes:
        if not isinstance(node, dict) or node.get('type') != 'FreeVideoGenerate':
            continue
        media = next((row for row in node.get('inputs') or [] if isinstance(row, dict) and row.get('name') == 'media'), None)
        if media is None or media.get('link') is None:
            lists.append([])
            continue
        source = by_id.get(origins.get(str(media['link'])))
        values = source.get('widgets_values') if isinstance(source, dict) and source.get('type') == 'FreeVideoMedia' else None
        if not isinstance(values, list) or not values or not isinstance(values[0], str) or len(values[0]) > 128 * 1024:
            return None
        try:
            rows = json.loads(values[0])
        except ValueError:
            return None
        if (not isinstance(rows, list) or len(rows) > MAX_LISTED
                or not all(isinstance(row, dict) and _input_name(row.get('file')) for row in rows)):
            return None
        lists.append(rows)
    return lists


def _request_media(workflow):
    """[rows] of a work made through the task interface or the Agent: the panel rows its request's metadata kept
    (metadata.panel.media, the Media node's own shape, turned-off rows included), or None when it kept none."""
    agent = workflow.get('freevideo_agent') if isinstance(workflow, dict) else None
    panel = ((agent or {}).get('metadata') or {}).get('panel') if isinstance(agent, dict) else None
    rows = panel.get('media') if isinstance(panel, dict) else None
    if (not isinstance(rows, list) or len(rows) > MAX_LISTED
            or not all(isinstance(row, dict) and _input_name(row.get('file')) for row in rows)):
        return None
    return [rows]


# What of a reference the Media node's row holds under the same name as the request given to the engine.
_REFERENCE = ('early_steps', 'sound', 'guide', 'voice_only', 'keep_source_audio', 'use', 'range', 'segment', 'start')


def _engine_media(state, media, base, fps=24):
    """[rows] of a work whose page service keeps no workflow with it, as the Media node would hold them: from the request
    its engine was given (media.json). The cards that were turned off are not in it. None when a file of it is not one of
    the input folder's (a picture another node handed over, a clip made from the card's) or it has a part no card has."""
    command = state.get('command')
    if not isinstance(command, list) or 'generate' not in command:
        return None
    if '--media' not in command:
        return None if {'--refine-from', '--upscale-from'} & {part for part in command if isinstance(part, str)} else [[]]
    if not isinstance(media, dict) or media.get('version') != 1 or media.get('conditioning_info') is not None:
        return None

    def row(path, role, **more):
        return dict(file=Path(path).relative_to(base).as_posix(), role=role, enabled=True, **more)
    try:
        rows = [row(media[role], role) for role in ('first', 'last') if media.get(role)]
        rows += [row(each['path'], 'middle', seconds=round(each['frame'] / fps, 3)) for each in media.get('middle') or ()]
        for each in media.get('references') or ():
            if set(each) - {'path', 'kind', *_REFERENCE}:
                return None
            rows.append(row(each['path'], 'reference', **{name: each[name] for name in _REFERENCE if name in each}))
    except (KeyError, TypeError, ValueError):
        return None
    from .media_request import MAX_LISTED
    return [rows] if len(rows) <= MAX_LISTED and all(_input_name(each['file']) for each in rows) else None


def _input_name(name):
    """Whether a media row names a file inside ComfyUI's input folder the way the Media node writes it."""
    return (isinstance(name, str) and 0 < len(name) <= 1024 and '\x00' not in name and '\\' not in name and ':' not in name
            and not name.startswith('/') and '..' not in name.split('/'))


def saved_media(output_directory, input_directory, identity):
    """The media list a saved video was made from, to fill back into the Media node: {rows, missing}, `rows` as the
    Media node feeding its generate node held them (cards turned off stay off), `missing` the indexes of rows whose
    file is no longer in ComfyUI's input folder. Read from the run's own saved workflow, never from the panel, or for a
    task or Agent run from the panel rows its request kept (metadata.panel.media), or where the page service kept an
    record without a graph from what its engine was given (_engine_media); a run that kept none (an export, an
    import, an Agent job without them, an old receipt) or whose list cannot be told gives None. A larger copy
    gives the list of the video it was made from (_first_made). The rows go back to this machine's page only: file names are not logged."""
    path = _video(output_directory, identity)
    root = _library_root(output_directory)
    state = _saved_json(path.with_name('comfy-request.json'), root)
    if not isinstance(state, dict) or state.get('status') != 'complete':
        return None
    first = _first_made(output_directory, path.parent)
    if first != path.parent:
        path = first / 'video.mp4'
        state = _saved_json(first / 'comfy-request.json', root)
        if not isinstance(state, dict):
            return None
    workflow = _saved_json(path.with_name('workflow.json'), root)
    lists = _media_lists(workflow) or _request_media(workflow)
    base = Path(input_directory).resolve()
    if not lists and isinstance(workflow, dict) and (not workflow or workflow.get('kept_by') == KEPT_BY):
        lists = _engine_media(state, _saved_json(path.with_name('media.json'), root), base)
        lists = lists and [name_again(rows, workflow.get('media_names')) for rows in lists]
    if not lists:
        return None

    def place(row):
        if not request_paths.relative(row['file']):
            return None
        try:
            found = (base / row['file']).resolve()
            return found if found.is_relative_to(base) else None
        except (OSError, ValueError):
            return None
    distinct = list({json.dumps(rows, sort_keys=True): rows for rows in lists}.values())
    if len(distinct) > 1:
        # Several generate nodes with different lists: the one whose files that were on are all files the run read.
        command = state.get('command') if isinstance(state.get('command'), list) else []
        media = _saved_json(path.with_name('media.json'), root) if '--media' in command else {}
        if not isinstance(media, dict):
            return None
        read = set()
        for key in ('first', 'last'):
            if isinstance(media.get(key), str):
                read.add(media[key])
        for key in ('middle', 'references'):
            for row in media.get(key) if isinstance(media.get(key), list) else ():
                if isinstance(row, dict) and isinstance(row.get('path'), str):
                    read.add(row['path'])
        read = {str(Path(name).resolve()) for name in read}
        def read_all(rows):
            on = {str(place(row)) for row in rows if row.get('enabled', True) is not False}
            # A list with nothing on fits only a run that read no media.
            return on <= read if on else not read
        fits = [rows for rows in distinct if read_all(rows)]
        if len(fits) != 1:
            return None
        distinct = fits
    rows = distinct[0]
    missing = []
    for index, row in enumerate(rows):
        found = place(row)
        if found is None or not found.is_file():
            missing.append(index)
    return dict(rows=rows, missing=missing)


def drawn_settings(report):
    """run_settings of a video a plugin's node made with the video model: the seed and the steps of its last drawing. It was
    drawn on another video, so it is not one to be asked for again by itself."""
    said = report.get('settings') if isinstance(report.get('plugin_node'), dict) else None
    if not isinstance(said, dict):
        return {}
    result = {key: said[key] for key, most in (('seed', 2 ** 64), ('steps', 1000)) if type(said.get(key)) is int and 0 <= said[key] < most}
    return dict(result, of_another=True) if result else {}


def run_settings(folder, root):
    """The settings a saved video was made with, as the page shows them: its quality level, seed, sampling steps
    (only where they are not a level's own) and LoRAs (file name and strength). Read from what the run itself was given:
    the engine command of its saved request and that command's media.json, never from the panel. Only these fields go
    out, never a path or the command; a run that kept no complete request (an export, an import, an old receipt) has
    none, and a field that cannot be told is left out."""
    from . import tiers
    state = _saved_json(folder / 'comfy-request.json', root)
    if not isinstance(state, dict):
        return {}
    own = state.get('video_model')
    own = own if isinstance(own, dict) and isinstance(own.get('id'), str) else None
    # A model of its own puts the video in place a moment before its record says it is finished; what it is made with is known from the start.
    if state.get('status') not in (('complete', 'running') if own else ('complete',)):
        return {}
    result = {}
    seed = state.get('seed')
    if type(seed) is int and 0 <= seed < 2**64:
        result['seed'] = seed
    for key in ('disk_read', 'disk_written'):
        if type(state.get(key)) is int and state[key] >= 0:
            result[key] = state[key]
    if 'disk_read' in result and state.get('disk_cached') is True:
        result['disk_cached'] = True
    if own:        # made by a model of its own (video_part)
        result['video_model'] = own['id'][:80]
        if type(state.get('steps')) is int and state['steps'] >= 0:
            result['steps'] = state['steps']
        return result
    command = state.get('command')
    if not isinstance(command, list) or 'generate' not in command or not all(isinstance(part, str) for part in command):
        return result
    arguments = command[command.index('generate') + 1:]
    def value(flag):
        return arguments[arguments.index(flag) + 1] if flag in arguments[:-1] else None
    # The level: the one its command is, for a preview and its second pass as for any other. Previews of earlier versions
    # were all sampled for 2x, a 1.5x level's as well, and went on so: they and their second passes name the 2x level
    # they were made at, whichever was asked for. Settings that are no level show their steps.
    from .comfy_bridge import request_level
    if '--continue-from' in arguments or '--upscale-from' in arguments:
        result['of_another'] = True         # its request needs that video: not one to be asked for again by itself
    actual = steps = None
    try:
        fast = value('--fast-mode')
        if fast is not None or value('--base-steps') is not None:
            two_pass = '--no-two-pass' not in arguments
            steps = int(value('--base-steps') or 8)
            refine = int(value('--refine-steps') or tiers.REFINE_STEPS)
            upscale = float(value('--upscale-factor') or 2) if two_pass else 2
            actual = request_level(fast, steps, two_pass, refine, value('--step-cache'), upscale)
    except ValueError:
        steps = None
    if '--preview' in arguments:
        result['preview'] = True
    if actual is not None:
        result['level'] = actual
    elif steps is not None:
        result['steps'] = steps
    if state.get('after_fast'):
        from .fast_fallback import SET, SET_MISSING, SET_OFF, notes
        note = notes(state['after_fast'])[1]
        if result.get('level') == 'light' or note in SET + SET_OFF + SET_MISSING:    # asked for as Fast, or with a chosen set (fast_fallback)
            result['level_note'] = note
    # The run's own media.json only (the command names it): LoRAs by their file name, as the LoRA list writes them.
    if '--media' in arguments:
        media = _saved_json(folder / 'media.json', root)
        loras = media.get('loras') if isinstance(media, dict) else None
        rows = []
        for row in loras if isinstance(loras, list) else ():
            path, strength = (row.get('path'), row.get('strength', 1.)) if isinstance(row, dict) else (None, None)
            if not isinstance(path, str) or type(strength) not in (int, float):
                continue
            name = re.split(r'[\\/]', path)[-1]
            name = name[:-len('.safetensors')] if name.lower().endswith('.safetensors') else name
            if name:
                rows.append(dict(name=name, strength=round(float(strength), 2)))
        if rows:
            result['loras'] = rows
    from .accel_record import made
    said = made(folder, state) if state.get('accel') else None
    if said:
        result['made'] = said
    return result


def _first_frame(path, size=(384, 256)):
    """The video's first frame as a small JPEG."""
    # CPU decoding only. Grid thumbnails must not take CUDA memory from a
    # generation, and we only decode the first frame of each requested video.
    import av
    from PIL import Image
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        stream.thread_count = 1
        image = video_colour.rgb(next(video_colour.frames(container, stream))).to_image()
    image.thumbnail(size, Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format='JPEG', quality=80)
    return buffer.getvalue()


LARGE_COVER = 1280  # the long side of the larger cover a canvas card seen large asks for (&edge=1280), as work_thumbnails.LARGE


def large_cover(output_directory, identity, *, known=None):
    """(tag, JPEG) of a saved video's larger cover, made in memory: only the few cards seen large ask for it, and a deleted
    video leaves nothing behind. The tag is the file's size and time; when it is `known` nothing is decoded (JPEG None)."""
    path = _video(output_directory, identity)
    _report(path)
    info = path.stat()
    tag = '"c%d-%x-%x"' % (LARGE_COVER, info.st_size, info.st_mtime_ns)
    return tag, None if known == tag else _first_frame(path, (LARGE_COVER, LARGE_COVER))


def last_cover(output_directory, identity, *, known=None):
    """(tag, JPEG) of a saved video's last frame, made in memory as the larger cover is: the picture a shot that starts from it begins with."""
    from .canvas_objects import last_frame_poster
    path = _video(output_directory, identity)
    _report(path)
    info = path.stat()
    tag = '"last-%x-%x"' % (info.st_size, info.st_mtime_ns)
    return tag, None if known == tag else last_frame_poster(path)


def thumbnail(output_directory, identity, *, cached=False):
    """The JPEG thumbnail of a saved video: its first frame, made once and kept beside it. ``cached`` returns None
    instead of decoding."""
    with one_video():
        path, root = _video(output_directory, identity), _library_root(output_directory)
        saved = path.with_suffix('.thumbnail.jpg')

        def check_sidecar(sidecar):
            if not _inside(sidecar, root):
                raise ValueError('Saved thumbnail sidecar is outside the library or is a symbolic link')
        check_sidecar(path.with_suffix('.request.json'))
        check_sidecar(saved)
        _report(path)
        info = path.stat()
        try:
            held = saved.stat()
        except OSError:
            held = None
        if held is not None and stat.S_ISREG(held.st_mode) and held.st_mtime_ns >= info.st_mtime_ns:
            with os.fdopen(os.open(saved, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)), 'rb') as stream:
                data = stream.read(512 * 1024 + 1)
            if data.startswith(b'\xff\xd8') and len(data) <= 512 * 1024:
                return data
    if cached:
        return None
    data = _first_frame(path)
    check_sidecar(saved)
    # Whole under its name at once: the page may ask for it while it is made beside the page (thumbnail_later).
    fresh = saved.with_name(saved.name + '.' + os.urandom(8).hex())
    try:
        with os.fdopen(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
                                | getattr(os, 'O_BINARY', 0), 0o666), 'wb') as stream:
            stream.write(data)
        shared_file.replace(fresh, saved)
    except OSError:
        with suppress(OSError):
            os.unlink(fresh)
        check_sidecar(saved)
        pass  # A read-only output directory still supports browsing.
    return data


# Up to which video the thumbnails are made: only later ones are looked at by the next start. One deleted since is made as it is asked for.
_THUMBNAILS_MADE = '.thumbnails-made.json'


def make_thumbnails(output_directory, busy, *, pause=.05, wait=5., saved=None):
    """Make the missing thumbnails of the saved videos, newest first, waiting while busy(); returns how many were made.
    `saved`: _saved_videos as it was just read."""
    root = Path(output_directory).resolve()
    marker, missing, newest = root / 'FreeVideo' / _THUMBNAILS_MADE, [], 0
    try:
        before = json.loads(marker.read_text(encoding='utf-8'))['before']
        before = before if type(before) is int and before <= time.time_ns() else 0
    except (OSError, ValueError, KeyError, TypeError):
        before = 0
    for identity, path, info in saved or _saved_videos(root):
        newest = max(newest, info.st_mtime_ns)
        if info.st_mtime_ns <= before:
            continue
        try:
            if not info.st_size or os.stat(path.with_suffix('.thumbnail.jpg')).st_mtime_ns >= info.st_mtime_ns:
                continue
        except OSError:
            pass
        missing.append((info.st_mtime_ns, identity))
    made = 0
    for _, identity in sorted(missing, reverse=True):
        while busy():
            time.sleep(wait)
        started = time.monotonic()
        try:
            if thumbnail(output_directory, identity, cached=True) is None:
                thumbnail(output_directory, identity)
                made += 1
        except Exception:
            pass  # Unfinished or damaged: on to the next.
        time.sleep(max(pause, time.monotonic() - started))      # at most half of one core: a page may be open
    if newest > before:
        from .monitoring import save
        with suppress(OSError):
            save(marker, dict(schema=1, before=newest))
    return made


def thumbnail_later(output_directory, relative_video):
    """Make the thumbnail of a video just saved (FreeVideo/<day>/<id>/video.mp4) in a thread of its own."""
    def work():
        try:
            thumbnail(output_directory, '/'.join(Path(relative_video).parts[1:3]))
        except Exception:
            pass  # Optional: the page makes it when it asks.
    thread = threading.Thread(target=work, name='freevideo-thumbnail', daemon=True)
    thread.start()
    return thread


def download_settings(output_directory, identity):
    """Whether a download of this video can carry what it was made with: dict(prompt, settings), asked before the
    download starts, so that the page can say what is missing. None for a video that has nothing to carry."""
    from . import disk_space, film_settings
    try:
        found = film_settings.settings_of(output_directory, identity)
        if found is None:
            return None
        path = _video(output_directory, identity)
        room = disk_space.free_bytes(path.parent) >= path.stat().st_size + 256 * 1024 * 1024
    except (OSError, ValueError, TypeError):
        return dict(prompt=False, settings=False)
    return dict(prompt=room and 'prompt' in found, settings=room)


def video_download(output_directory, identity, *, workflow=False, settings=False):
    """The file to send for a download and its name, without renaming the engine's retained artifacts.

    A download leaves this machine, so by default it is a copy without the prompt and the workflow (which
    names the files the video read); the third value is that copy, for the caller to delete once sent.
    ``workflow`` sends the saved video itself, which restores its graph when dropped on the canvas. ``settings``: the copy
    carries the person's words, the size, the length and the level (film_settings.py); without them when that cannot be."""
    path = _video(output_directory, identity)
    _report(path)
    info = path.stat()
    if not info.st_size:
        raise ValueError('Video is empty')
    stamp = datetime.fromtimestamp(info.st_mtime, timezone.utc).strftime('%Y%m%d_%H%M%S')
    name = 'FreeVideo_%s_%s.mp4' % (stamp, identity.split('/')[-1][:12])
    from .comfy_metadata import carries_graph, stripped_copy
    if settings:
        from . import film_settings
        try:
            found = film_settings.settings_of(output_directory, identity)
            if found is not None:
                copy = stripped_copy(path, path.with_name('.download-' + os.urandom(16).hex() + '.mp4'), settings=film_settings.text_of(found))
                return copy, name, copy
        except Exception:  # noqa: BLE001 - the video itself is sent all the same
            logging.warning('FreeVideo sent a video without its settings: they could not be written.', exc_info=True)
    if workflow or not carries_graph(path):
        return path, name, None
    copy = stripped_copy(path, path.with_name('.download-' + os.urandom(16).hex() + '.mp4'))
    return copy, name, copy


def _picture(input_directory, file):
    """The saved picture named `file` ("freevideo-image/<leaf>"): a plain file of the image engine's own folder."""
    from .work_thumbnails import FOLDER, PICTURE
    leaf = file.rpartition('/')[2] if isinstance(file, str) else ''
    if not PICTURE.fullmatch(leaf) or file != FOLDER + '/' + leaf:
        raise ValueError('Invalid picture')
    path = Path(input_directory) / FOLDER / leaf
    try:
        info = os.lstat(path)
    except OSError:
        raise ValueError('Picture unavailable') from None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('Picture is not a plain file')
    return path


def picture_download(input_directory, file):
    """As video_download, for a picture: the file to send, its name, and the copy without prompt, workflow and seed
    for the caller to delete once sent (None when the picture itself is sent)."""
    path = _picture(input_directory, file)
    from .comfy_metadata import remove_leftovers, without_graph
    remove_leftovers([path.parent])         # of a download that was cut off: nothing else takes those away
    sent = without_graph(path, path.with_name('.download-' + os.urandom(16).hex() + path.suffix))
    return sent, path.name, sent if sent != path else None


ZIP_MOST_ITEMS = 500


class _ZipSink:
    """An unseekable target for zipfile: each take() hands over what was written since the last one."""
    def __init__(self):
        self.parts = []

    def write(self, data):
        self.parts.append(bytes(data))
        return len(data)

    def flush(self):
        pass

    def take(self):
        data, self.parts = b''.join(self.parts), []
        return data


def zip_plan(output_directory, input_directory, items):
    """Which of the asked-for works can be packed: ``([(kind, key, arcname)], [left out])``.

    A video is named by its saved id and a picture by its file in the image engine's own folder; anything else,
    a repeat, or a work that cannot be read now is left out (and named in the zip's skipped.txt)."""
    if not isinstance(items, list) or not items or len(items) > ZIP_MOST_ITEMS:
        raise ValueError('Invalid selection')
    plan, left, seen, taken = [], [], set(), set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('Invalid selection')
        kind = item.get('kind')
        key = item.get('id') if kind == 'video' else item.get('file') if kind == 'image' else None
        if not isinstance(key, str):
            raise ValueError('Invalid selection')
        if (kind, key) in seen:
            continue
        seen.add((kind, key))
        try:
            if kind == 'video':
                path = _video(output_directory, key)
                _report(path)
                if not path.stat().st_size:
                    raise ValueError('Video is empty')
                stamp = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).strftime('%Y%m%d_%H%M%S')
                name = 'videos/FreeVideo_%s_%s.mp4' % (stamp, key.split('/')[-1][:12])
            else:
                name = 'images/' + _picture(input_directory, key).name
        except (OSError, ValueError):
            left.append(key)
            continue
        base, dot, extension = name.rpartition('.')
        number = 1
        while name in taken:
            number += 1
            name = '%s-%d.%s' % (base, number, extension)
        taken.add(name)
        plan.append((kind, key, name))
    return plan, left


def zip_stream(output_directory, input_directory, plan, left, *, workflow=False, settings=False, copies=None):
    """The bytes of one zip of the planned works, produced piece by piece (stored, not recompressed, zip64).

    Every copy made without the prompt, workflow or seed is deleted as soon as it is written, also when the
    generator is closed half way. A work that cannot be read by now is added to skipped.txt at the end.
    ``copies``, when given, receives the path of each copy as it is made, for a caller that has to delete them itself."""
    import zipfile
    from .comfy_metadata import remove_leftovers
    from .work_thumbnails import FOLDER
    if any(kind == 'image' for kind, _, _ in plan):
        remove_leftovers([Path(input_directory) / FOLDER])
    sink = _ZipSink()
    left = list(left)
    with zipfile.ZipFile(sink, 'w', zipfile.ZIP_STORED, allowZip64=True) as archive:
        for kind, key, name in plan:
            copy, started = None, False
            try:
                if kind == 'video':
                    path, _, copy = video_download(output_directory, key, workflow=workflow, settings=settings)
                elif workflow:      # asked for: the picture as it was saved, its seed in it
                    path = _picture(input_directory, key)
                else:
                    path, _, copy = picture_download(input_directory, key)
                if copy is not None and copies is not None:
                    copies.append(copy)
                with open(path, 'rb') as source:
                    mtime = time.localtime(os.fstat(source.fileno()).st_mtime)[:6]
                    entry = zipfile.ZipInfo(name, date_time=max(mtime, (1980, 1, 1, 0, 0, 0)))
                    entry.compress_type = zipfile.ZIP_STORED
                    entry.external_attr = 0o644 << 16
                    with archive.open(entry, 'w', force_zip64=True) as target:
                        started = True
                        while True:
                            chunk = source.read(1024 * 1024)
                            if not chunk:
                                break
                            target.write(chunk)
                            yield sink.take()
            except (OSError, ValueError, TypeError):
                left.append(key + ' (only part of it is in this zip)' if started else key)
            finally:
                if copy is not None:
                    copy.unlink(missing_ok=True)
            yield sink.take()
        if left:
            archive.writestr('skipped.txt', 'These works could not be read and are not in this zip:\n' + '\n'.join(left) + '\n')
    yield sink.take()


# What a FreeVideo request writes into its own run folder, including what the page showed (page_state), the logs of an
# attempt gone on from (stopped_run) or repaired (comfy_bridge), the prompt-enhancement record, the work's recipe
# (recipe.py), the staging copy monitoring.save keeps when Windows would not let it replace a JSON record and the hidden
# videos (".<what>-<32 hex digits>.mp4") a share, download, export or join leaves when it is cut off, a replaced video's with its
# note (chain_join.settle). A creation whose folder holds anything else, or any link, is not deleted at all.
_OWNED_FILE = re.compile(r'(?:video\.[A-Za-z0-9._-]+|video-10bit\.mp4'
                         r'|video-10bit(?:\.rgb16)?\.partial\.(?:mp4|npy)|agent-generation-poll\.json(?:\.[0-9a-f]{32}\.tmp)?'
                         r'|prompt\.txt|workflow\.json|' + re.escape(PAGE_FILE) + r'|comfy-request\.json|generate(?:\.before-repair)?\.log'
                         r'|stopped-\d+\.(?:' + '|'.join(map(re.escape, STOPPED_LOGS)) + r')'
                         r'|continuation-source\.safetensors|recipe(?:\.local)?\.json'
                         r'|frame-preview\.jpg(?:\.tmp)?|media\.json|prompt-rewrite\.json|input-conditioning\.pt|(?:first|last)\.png'
                         r'|reference-\d{2}\.(?:png|mp4|wav)'
                         r'|\.(?:share|editor-export(?:-24)?|download|assemble|join(?:-(?:tail|conform|result|backup))?)-[0-9a-f]{32}\.mp4'
                         r'|\.join-backup-[0-9a-f]{32}\.json)(?:\.[a-z0-9_]{8}\.tmp)?')
_OWNED_FOLDER = 'video.artifacts'
# What a file manager writes into a folder it shows: how the folder looks in Finder and Explorer, and small previews.
_SYSTEM_FILES = {'desktop.ini', 'thumbs.db', 'ehthumbs.db'}   # Windows, where a name's case says nothing
_REPARSE_POINT = 0x400


class DeleteRefused(ValueError):
    def __init__(self, reason, kept=(), edits=()):
        super().__init__(reason)
        self.reason, self.kept, self.edits = reason, list(kept), list(edits)


def _plain(path):
    """A regular file or directory: never a symlink, junction or other reparse point."""
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & _REPARSE_POINT:
        return False
    return stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)


def _is_link(path):
    """A symbolic link, or on Windows a junction or other reparse point, without following it; False when absent."""
    try:
        return _linked(os.lstat(path))
    except OSError:
        return False


def _drop_link(path):
    """Remove a link itself, never what it points to: a file or folder symbolic link, or a Windows junction."""
    try:
        os.unlink(path)
    except (IsADirectoryError, PermissionError):
        if not windows():
            raise
        os.rmdir(path)  # a directory symbolic link or junction on Windows; never a real folder (it is not empty)


def _real_day(root, day):
    """The day folder of this library a linked day folder leads to, by name; None when it leads anywhere else."""
    try:
        real = (root / day).resolve(strict=True)
        if real.parent != root.resolve() or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', real.name) or not _plain(real):
            return None
        return real.name if real.is_dir() else None
    except (OSError, RuntimeError):
        return None


def _work_entry(root, identity):
    """The run folder of a creation as the library names it, FreeVideo/<day>/<run>, never resolved through a link,
    with whether that run folder is itself a link. Deleting works on this name: when the run folder is a link (or
    junction) the link is the creation, so it alone moves and goes; when its video.mp4 is a link the folder holding
    that link does. Resolving first would move or delete the creation the link points to instead (a link to another
    creation in the library). A creation reached through a linked FreeVideo or day folder is refused, 'linked-folder':
    moving the folder link would hide every creation behind it at once, and going through it would delete the
    original; it can be deleted where that folder really is."""
    if not isinstance(identity, str) or not _ID.fullmatch(identity):
        raise ValueError('Invalid saved video')
    day, run = identity.split('/')
    folder = root / day / run
    if _is_link(root):
        raise DeleteRefused('linked-folder')
    if _is_link(root / day):
        # Where it really is, when that is another day of this library: the page says where to delete it.
        raise DeleteRefused('linked-folder', [name for name in [_real_day(root, day)] if name])
    info = os.lstat(folder)  # FileNotFoundError when it is gone, as reading its summary says
    if _linked(info):
        return folder, True
    if not _plain(folder) or not stat.S_ISDIR(info.st_mode):
        raise DeleteRefused('not-freevideo')
    return folder, False


def _named_export(folder):
    """The second link an edit export made to its video ("{edit name} {time}.mp4", named in its receipt as
    editor_export.file); None unless the name is a plain file name in this folder, the entry is a regular file (not a
    link) and it is the same file as video.mp4 (device and inode)."""
    try:
        receipt = Path(folder) / 'video.request.json'
        if not _plain(receipt):
            return None
        with open(receipt, 'rb') as stream:
            report = json.loads(stream.read(1 << 20).decode('utf-8'))
        name = (report.get('editor_export') or {}).get('file') if isinstance(report, dict) else None
        # In this folder (no separator), not a stream of another file (':'), and not the folder itself or its parent.
        if (not isinstance(name, str) or name in ('', '.', '..', 'video.mp4') or '/' in name or '\\' in name or ':' in name
                or name != Path(name).name):
            return None
        named, video = os.lstat(Path(folder) / name), os.lstat(Path(folder) / 'video.mp4')
        if not stat.S_ISREG(named.st_mode) or not stat.S_ISREG(video.st_mode):
            return None
        from .edit_names import same_file
        return name if same_file(named, video) else None
    except (OSError, ValueError, AttributeError):
        return None


def _same_file(one, other):
    """The same file under two names (a hard link): the same device and file number, as os.path.samefile compares,
    without following links, and more than one name on both. Windows gives every NTFS file its number too. A file
    system that gives no number (0), or reports one number for different files (some network shares and FUSE file
    systems, where every file has one name), never matches."""
    try:
        first, second = os.lstat(one), os.lstat(other)
    except OSError:
        return False
    return (stat.S_ISREG(first.st_mode) and stat.S_ISREG(second.st_mode) and first.st_ino != 0
            and first.st_nlink > 1 and second.st_nlink > 1
            and (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino))


def _foreign(folder):
    """Names in a run folder that FreeVideo did not write, or that are links.

    A named copy of video.mp4 that is the same file (an export can add one, named after the canvas and the time) is
    FreeVideo's own. What a file manager wrote there is nobody's work and goes with the folder: .DS_Store, desktop.ini,
    the thumbnail databases, and "._name", where macOS keeps what a disk of another format cannot hold about "name",
    when "name" is FreeVideo's own or .DS_Store. A "._name" of a user's file, or of none, is the user's."""
    folder = io_path(checked_real_path(folder))
    kept, own, beside = [], {'.DS_Store'}, []
    named = _named_export(folder)
    for entry in sorted(folder.iterdir()):
        if not _plain(entry):
            kept.append(entry.name)
        elif entry.is_dir():
            if entry.name != _OWNED_FOLDER:
                kept.append(entry.name + '/')
                continue
            own.add(entry.name)
            for parent, folders, files in os.walk(entry):
                for name in folders + files:
                    if not _plain(Path(parent) / name):
                        kept.append((Path(parent) / name).relative_to(folder).as_posix())
                folders[:] = [name for name in folders if not is_junction(Path(parent) / name)]
        elif (_OWNED_FILE.fullmatch(entry.name) or entry.name == named
              or _same_file(entry, folder / 'video.mp4')):
            own.add(entry.name)
        elif entry.name.startswith('._'):
            beside.append(entry.name)
        elif entry.name != '.DS_Store' and entry.name.lower() not in _SYSTEM_FILES:
            kept.append(entry.name)
    return sorted(kept + [name for name in beside if name[2:] not in own]) if beside else kept


def _remove(folder):
    """Remove a verified folder bottom-up; return bytes freed and paths left behind."""
    try:
        folder = io_path(checked_real_path(folder))
    except AliasUnavailable:
        return 0, [plain(folder)]
    freed, left = 0, []
    if is_junction(folder) or _is_link(folder):
        # Walking a folder link would remove what it points to; a link is taken away with _drop_link.
        return 0, [plain(folder)]
    if windows():
        # Bottom-up os.walk cannot prune before entering a Windows junction.
        # Collect a pruned listing, then keep os.walk's original bottom-up
        # sibling order when removing ordinary rows.
        rows = {}
        for parent, folders, files in os.walk(folder):
            linked = [name for name in folders if is_junction(Path(parent) / name)]
            left.extend(plain(Path(parent) / name) for name in linked)
            folders[:] = [name for name in folders if name not in linked]
            rows[Path(parent)] = (parent, folders[:], files)
        ordered, pending = [], [(Path(folder), False)]
        while pending:
            current, visited = pending.pop()
            row = rows.get(current)
            if row is None:
                continue
            if visited:
                ordered.append(row)
            else:
                pending.append((current, True))
                pending.extend((current / name, False) for name in reversed(row[1]))
        walk = ordered
    else:
        walk = os.walk(folder, topdown=False)
    for parent, folders, files in walk:
        for name in files:
            path = Path(parent) / name
            try:
                if not _plain(path):
                    left.append(plain(path)); continue
                size = path.stat().st_size
                if path.suffix == '.safetensors':
                    # Request snapshots are read-only while used; Windows
                    # requires clearing that flag when deleting their run.
                    path.chmod(0o600)
                path.unlink()
                freed += size
            except FileNotFoundError:
                continue  # gone with another: macOS removes "._name" together with "name"
            except OSError:
                left.append(plain(path))
        for name in folders:
            try:
                (Path(parent) / name).rmdir()
            except OSError:
                left.append(plain(Path(parent) / name))
    try:
        Path(folder).rmdir()
    except OSError:
        left.append(plain(folder))
    return freed, left


# Decoded frames and audio the engine writes to build and check the MP4.
# Nothing reads them once a creation is saved: Creations, sharing and the
# workflow read the MP4, and an upscale reads the preview's first pass. The
# sampling result and conditioning go too (_WORKING), a preview's stay. A
# request that stopped goes on from its steps or its sampling result and decodes
# anew, so it never reads them either. rgb-new.npy is the trimmed copy decoding
# writes before it takes the name rgb.npy; only a run ended by force leaves it.
# rgb.partial.npy has the size of the whole video from its first frame on, and
# stays when decoding is cancelled or fails (decode_stream.render_rgb).
_DECODED = ('rgb.npy', 'rgb-new.npy', 'rgb.partial.npy', 'audio.npy', 'audio.wav')
# The normalized frames of reference videos and pictures: only the encoder reads
# them, once, to build the conditioning. About 1.3 GB per reference video.
_REFERENCE_FRAMES = 'media'
_ATTEMPT = re.compile(r'\d{2}-[0-9A-Za-z_-]+')
_RELEASED = '.decoded-released.json'
# The startup release, a generation re-arming it and a library delete take
# turns, so none of them reads a folder or the marker while another writes it.
_RELEASING = threading.Lock()


def release_decoded(folder, names=_DECODED, measure=False):
    """Delete a saved creation's decoded frames and audio, retried attempts' included.

    Only where the engine writes them: video.artifacts itself and its
    attempts/NN-id folders, and what a continuation keeps beside the video. A folder
    holding anything FreeVideo did not write, or any link, is left alone, as
    delete_video leaves it. Paths Windows still has open are listed. ``names`` and ``measure`` serve clear_working_files, which
    counts what it would free before it deletes. Before the first of them goes, the video itself is on the disk: after a power
    loss it could be made from nothing else. Where the disk does not say so they stay, for a later start.
    """
    try:
        folder = io_path(checked_real_path(folder))
        artifacts = folder / _OWNED_FOLDER
        if not _plain(folder) or _foreign(folder):
            return dict(freed_bytes=0, left=[], skipped='foreign-files')
        if not artifacts.is_dir():
            return dict(freed_bytes=0, left=[], skipped='no-artifacts')
        places, freed, left, held = [artifacts], 0, [], measure
        try:
            if (artifacts / 'attempts').is_dir():
                places += [path for path in sorted((artifacts / 'attempts').iterdir())
                           if _ATTEMPT.fullmatch(path.name) and path.is_dir()]
        except OSError:
            left.append(_OWNED_FOLDER + '/attempts')  # retried at a later start
        for place in places:
            paths = [place / name for name in names]
            try:
                if _DECODED[0] in names and (place / _REFERENCE_FRAMES).is_dir() and _plain(place / _REFERENCE_FRAMES):
                    paths += sorted((place / _REFERENCE_FRAMES).glob('*.npy'))
            except OSError:
                left.append((place / _REFERENCE_FRAMES).relative_to(folder).as_posix())
            if place == artifacts:
                paths += [folder / name for name in _BESIDE if name in names]
            for path in paths:
                try:
                    if not _plain(path):
                        continue
                    size = path.stat().st_size
                    if not held:
                        try:
                            _keep_video(folder)
                        except OSError:
                            logging.warning('FreeVideo keeps the working files of %s: the video is not on the disk for certain.', folder.name, exc_info=True)
                            return dict(freed_bytes=0, left=['.'], skipped='video-not-on-disk')
                        held = True
                    if not measure:
                        if path.suffix == '.safetensors':       # written read-only, which on Windows also forbids removing it
                            path.chmod(0o600)
                        path.unlink()
                    freed += size
                except FileNotFoundError:
                    continue
                except OSError:
                    left.append(path.relative_to(folder).as_posix())
        return dict(freed_bytes=freed, left=left)
    except OSError:
        # Listed as left, so a later start tries the whole folder again.
        return dict(freed_bytes=0, left=['.'], skipped='unreadable')


def _keep_video(folder):
    """The video in this folder and what describes it (without its summary the library does not show it) are on the disk. A
    request that made no video has nothing to keep. What was written over an hour ago is there by itself: a whole library is not
    asked for again, and a video that may not be written to (Windows opens it for this only then) does not keep its files for good."""
    from .monitoring import on_disk
    paths = [folder / name for name in ('video.mp4', 'video.request.json', 'video.engine.json')]
    if paths[0].is_file():
        recent = [path for path in paths if path.is_file() and time.time() - path.stat().st_mtime < 3600]
        if recent:
            on_disk(*recent)


# What a finished video's folder keeps for resuming a decode and for a preview's
# upscale: the sampling input, the sampled latents and a refinement's input. The
# MP4 is all that playback, export, a continuation (which re-reads the footage
# from it) and the editor use, so a video that is not a preview is rid of them as
# soon as it is saved and checked: they are about 13 times its size. A preview keeps them until its second pass is saved,
# or until newer ones push it out (trim_working).
_MAC_WORKING = ('conditioning.pt', 'latents.pt', 'refine-input.pt')
_SAMPLED = (*_MAC_WORKING, 'first-pass.pt', 'upscaled.pt', 'pixel-features.pt')
# What a continuation went on from: a copy of the ending (in the folder itself when the page asked for the video), or the last
# pictures and sound of a file and what they were encoded to; and the opening picture and sound of the first part, taken anew
# from its record whenever they are asked for. A preview's upscale and a request gone on from read them.
_BESIDE = ('continuation-source.safetensors', 'video.first-frame.png', 'video.first-sound.wav')
_CONTINUED = (*_BESIDE, 'continuation-encoded.safetensors', 'continuation-tail-hi.npy', 'continuation-tail-lo.npy', 'continuation-tail-audio.npy')
_WORKING = (*_SAMPLED, *_CONTINUED)
# A preview's second pass can be made again from its own request, but not the ending it went on from: that stays. The pictures and
# sound it was encoded from go.
_PREVIEW = (*_SAMPLED, *(name for name in _CONTINUED if name.endswith('.npy')))
if sys.platform == 'darwin':        # the rest stays there, and all of a preview's: that nothing needs it afterwards was never tried on a Mac
    _SAMPLED = _WORKING = _MAC_WORKING
    _PREVIEW = ()
_WORKING_RELEASED = '.working-released.json'


def release_finished(folder, preview=False):
    """release_decoded for a video just saved and checked: its working files too, unless it is a preview. `working` in the
    result says that they were to go, so a later start (release_earlier) frees what Windows still had open."""
    if preview:
        return release_decoded(folder)
    return dict(release_decoded(folder, _DECODED + _WORKING), working=True)


# Whether a saved video's working files may go (a finished video, not a preview), kept while its request summary is
# unchanged (file_memo): the settings panel asks on every opening, and the summary is hundreds of kilobytes of JSON.
_FINISHED_KINDS = file_memo.Memo(4096)


def release_second_pass(output_directory, preview, video):
    """Free the working files of a preview whose second pass is saved as `video`. The preview's own record names that video
    first: asked again for its second pass, it is that video that is given (second_pass_of). Raises OSError, and frees nothing,
    while that video is not on the disk for certain."""
    from .monitoring import save
    preview, video = Path(preview), Path(video)
    _keep_video(video.parent)
    record = preview.parent / 'comfy-request.json'
    state = json.loads(record.read_text(encoding='utf-8'))
    save(record, dict(state, second_pass=video.parent.parent.name + '/' + video.parent.name), durable=True)
    if not _PREVIEW:
        return dict(freed_bytes=0, left=[])
    with _RELEASING:
        return release_decoded(preview.parent, _PREVIEW)


def second_pass_state(output_directory, identity):
    """Of a saved preview: 'made' when the video its second pass made is there, 'gone' when it cannot be gone on from (its record
    of the first pass is not there; the large files are made again: preview.source), else None."""
    from .preview import CUDA_FILES, MAC_FILES, REMADE
    preview = _video(output_directory, identity)
    try:
        made = json.loads((preview.parent / 'comfy-request.json').read_text(encoding='utf-8')).get('second_pass')
        if isinstance(made, str) and _ID.fullmatch(made) and _video(output_directory, made).is_file():
            return 'made'
    except (OSError, ValueError, AttributeError):
        pass
    folder = preview.with_suffix('.artifacts')
    names = MAC_FILES if sys.platform == 'darwin' else CUDA_FILES
    return None if all((folder / name).is_file() for name in names if name not in REMADE) else 'gone'


def second_pass_of(output_directory, preview, state):
    """The saved second pass of this preview, once the preview's working files are gone; else None. Leaving the end out makes
    no other video: neither a preview nor its second pass does (generate.hide_tail_geometry)."""
    from .moved_works import same_work
    from .preview import first_pass_kept
    identity = state.get('second_pass')
    if not isinstance(identity, str) or not _ID.fullmatch(identity) or first_pass_kept(preview):
        return None
    try:
        video = _video(output_directory, identity)
        source = (_report(video).get('upscaled_preview') or {}).get('output')
        return video if video.is_file() and same_work(source, preview) else None
    except (OSError, ValueError, AttributeError):
        return None


def _counts_working_files(path):
    """True for a finished video that is not a preview, False for a preview, None when its summary cannot be read or
    says the run did not finish (as _report raising). A summary that could not be opened (OSError) is not kept."""
    summary = path.with_suffix('.request.json')
    signature = file_memo.stamp(summary)
    kept = _FINISHED_KINDS.get(str(summary), signature) if signature is not None else file_memo.MISSING
    if kept is not file_memo.MISSING:
        return kept
    try:
        value = not _report(path).get('preview')
    except OSError:
        return None
    except (ValueError, TypeError, AttributeError):
        value = None
    if signature is not None:
        _FINISHED_KINDS.put(str(summary), signature, value)
    return value


def clear_working_files(output_directory, *, apply=False, since=None):
    """Bytes the finished videos' decoded frames and working files hold; deleted when ``apply``. ``since``: only videos saved after it.

    A preview keeps them (trim_working says how many do), since its upscale starts from the first pass and the sampling
    input. The decoded frames go as well: release_earlier looks once, and earlier versions left out every video whose
    folder held a name they did not know. Nothing is touched for a video without a finished MP4 summary or one
    whose request is still queued or running. Paths Windows has open are counted
    in ``left`` and stay.
    """
    try:
        output_directory = checked_real_path(output_directory)
    except AliasUnavailable:
        raise OSError('The output folder cannot be accessed') from None
    root = _library_root(output_directory)
    totals = dict(bytes=0, freed_bytes=0, left=0)
    if not root.is_dir():
        return totals
    with _RELEASING:
        for path in sorted(root.glob('*/*/video.mp4')):
            folder = path.parent
            try:
                if (not _ID.fullmatch(folder.relative_to(root).as_posix())
                        or not _plain(folder.parent) or not _plain(folder)):
                    continue
                if since is not None and path.stat().st_mtime <= since:
                    continue
                finished = _counts_working_files(path)
                if finished is None:
                    continue
                request = folder / 'comfy-request.json'
                if request.is_file():
                    state = json.loads(request.read_text(encoding='utf-8')) if request.stat().st_size <= 1024 * 1024 else {}
                    if not isinstance(state, dict) or state.get('status') in ('queued', 'starting', 'running'):
                        continue
            except (OSError, ValueError, TypeError):
                continue
            # FREEVIDEO_KEEP_DECODED: for tests only (comfy_bridge.KEEP_DECODED).
            names = (() if os.environ.get('FREEVIDEO_KEEP_DECODED') == '1' else _DECODED) + (_WORKING if finished else ())
            result = release_decoded(folder, names, measure=not apply)
            totals['freed_bytes' if apply else 'bytes'] += result['freed_bytes']
            totals['left'] += len(result['left'])
    return totals


def clear_earlier_working_files(output_directory, busy=lambda: False, wait=time.sleep):
    """Once after updating: what clear_working_files frees, for the videos saved before their completion did it. Not at
    the start itself, nor while something is being made. A later start goes on while a file Windows kept open is left, and
    looks at videos saved since: an earlier version, gone back to for a while, leaves theirs."""
    from .monitoring import save
    try:
        root = Path(checked_real_path(output_directory)).resolve() / 'FreeVideo'
    except AliasUnavailable:
        return None
    marker, since = root / _WORKING_RELEASED, None
    try:
        before = json.loads(marker.read_text(encoding='utf-8'))
        if before.get('pending') is False:
            since = float(before['released_at'])
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        pass
    if not root.is_dir():
        return None
    wait(120)
    while busy():
        wait(60)
    started = time.time()
    totals = clear_working_files(output_directory, apply=True, since=since)
    save(marker, dict(schema=1, pending=totals['left'] > 0, released_at=started, freed_bytes=totals['freed_bytes']))
    return totals


# How much is kept to go on from, by last use and never by age: a preview's files, for its second pass (without them it
# makes its first pass again), and those of a request that failed or was stopped, for the same request to go on with.
PREVIEWS_KEPT, PREVIEW_BYTES_KEPT, STOPPED_KEPT = 20, 2_000_000_000, 5
_STEPS = ('first-pass-step.pt', 'refine-progress.pt')   # a stopped run's last steps (step_resume, decode_resume)


def working_used(video):
    """Count this preview as just used: its files are the last that trim_working lets go."""
    try:
        os.utime(Path(video).with_suffix('.artifacts') / 'first-pass.pt')
    except OSError:
        pass


def _waiting_previews(output_directory):
    """The previews whose second pass is queued or running here."""
    from . import host
    queue, found = getattr(host.server(), 'prompt_queue', None), set()
    for entry in (entry for rows in (queue.get_current_queue() if queue is not None else ()) for entry in rows):
        graph = entry[2] if isinstance(entry, (list, tuple)) and len(entry) > 2 else None
        for node in graph.values() if isinstance(graph, dict) else ():
            inputs = node.get('inputs') if isinstance(node, dict) else None
            source = inputs.get('refine_from') if isinstance(inputs, dict) else None
            if isinstance(source, str) and source:
                found.add((Path(output_directory) / source).resolve().parent)
    return found


def _stopped_at(root, folder):
    """When a request that failed or was stopped last wrote something, and whether it got as far as a sampling input; None for
    any other folder and for one with nothing to free. A film that is there is never one of them: a preview is saved before its
    last records are, so its request can end as failed while its upscale still needs the first pass."""
    from .interrupted_runs import UNFINISHED, _owner_alive
    record, video = folder / 'comfy-request.json', folder / 'video.mp4'
    try:
        if (not _ID.fullmatch(folder.relative_to(root).as_posix()) or not _plain(folder.parent) or not _plain(folder)
                or record.stat().st_size > 1024 * 1024
                or video.exists() and _counts_working_files(video) is not True
                or not release_decoded(folder, _WORKING + _STEPS, measure=True)['freed_bytes']):
            return None
        state, written = json.loads(record.read_text(encoding='utf-8')), record.stat().st_mtime
        used = max(path.stat().st_mtime for path in (record, *(folder / _OWNED_FOLDER).glob('*.pt')))
        # Cut off by force: nobody wrote its end. Its process is gone, and nothing was written for an hour.
        cut_off = (state.get('status') in UNFINISHED and state.get('output_saved') is not True
                   and time.time() - used > 3600 and not _owner_alive(state, written))
        if state.get('status') not in ('failed', 'cancelled') and not cut_off:
            return None
        return used, bool(release_decoded(folder, _SAMPLED + _STEPS, measure=True)['freed_bytes'])
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def _preview_at(root, folder):
    """When this folder's preview was last used and what its working files take, or None for any other folder. It is one by its
    own summary, however its request ended."""
    try:
        if (not _ID.fullmatch(folder.relative_to(root).as_posix()) or not _plain(folder.parent) or not _plain(folder)
                or _counts_working_files(folder / 'video.mp4') is not False):
            return None
        size = _PREVIEW and release_decoded(folder, _PREVIEW + _STEPS, measure=True)['freed_bytes']
        return (max(path.stat().st_mtime for path in (folder / 'comfy-request.json', *(folder / _OWNED_FOLDER).glob('*.pt'))), size) if size else None
    except (OSError, ValueError):
        return None


def trim_working(output_directory):
    """Free the working files of all but the previews and the stopped requests used last, and every stopped request's decoded
    frames and sound: one cut off by force had no chance to. Only those files: the videos, the records, the inputs and the
    failure reports stay, and so does everything of a request that runs or waits."""
    totals = dict(freed_bytes=0, left=0)
    try:
        output_directory = Path(checked_real_path(output_directory)).resolve()
    except AliasUnavailable:
        return totals
    root, waiting, previews, stopped = output_directory / 'FreeVideo', _waiting_previews(output_directory), [], []
    for record in root.glob('*/*/comfy-request.json'):
        folder = record.parent
        if (stood := _stopped_at(root, folder)) is not None:
            stopped.append((stood, folder))
        elif (found := _preview_at(root, folder)) is not None:
            previews.append((found[0], folder, found[1]))

    def release(folder, unchanged, names):
        with _RELEASING:
            if not unchanged():         # gone on from since it was looked at
                return
            result = release_decoded(folder, _DECODED + names)
        totals['freed_bytes'] += result['freed_bytes']
        totals['left'] += len(result['left'])
    # Those that ended before anything was sampled are counted apart: a few in a row never push out one worth going on from.
    for sampled in (True, False):
        for index, (stood, folder) in enumerate(sorted((row for row in stopped if row[0][1] is sampled), reverse=True)):
            release(folder, lambda: folder not in waiting and _stopped_at(root, folder) == stood,
                    _WORKING + _STEPS if index >= STOPPED_KEPT else ())
    held = 0
    for index, (used, folder, size) in enumerate(sorted(previews, reverse=True)):
        held += size
        # The newest one always stays, however large: it is what the person is looking at.
        if index and (index >= PREVIEWS_KEPT or held > PREVIEW_BYTES_KEPT):
            release(folder, lambda: folder not in _waiting_previews(output_directory) and _preview_at(root, folder) == (used, size), _PREVIEW + _STEPS)
    return totals


def trim_soon(output_directory):
    """trim_working beside whatever comes next: a request just ended, and a large library takes a while to look through."""
    def trim():
        try:
            trim_working(output_directory)
        except Exception:
            logging.warning('FreeVideo could not free what older requests no longer need.', exc_info=True)
        from .finished_records import tidy_quietly
        tidy_quietly(output_directory, most=5)        # the rest of a large library while nothing is made, at a start
    threading.Thread(target=trim, name='freevideo-trim-working', daemon=True).start()


# What an interrupted share, export, assembly or join leaves beside a creation: its working copy,
# written under a random name and renamed only when finished.
_INTERRUPTED = re.compile(r'\.(?:share|editor-export(?:-24)?|download|assemble|join(?:-(?:tail|conform|result))?)-[0-9a-f]{32}\.mp4')
# The note of a longer continuous video put in place of its earlier one: there only while that is not finished.
_REPLACEMENT = re.compile(r'\.join-backup-[0-9a-f]{32}\.json')


def clean_interrupted(output_directory, *, older=3600., now=None):
    """Delete working copies of shares and exports that a closed program left behind.

    Only files not written to for ``older`` seconds, so one being written now stays. A folder
    that holds nothing else afterwards (an export that never finished) goes with it.
    A saved video whose replacement was cut off is made whole on the way (chain_join.settle),
    here because this looks through every folder at a start anyway.
    Returns the bytes freed.
    """
    try:
        output_directory = checked_real_path(output_directory)
    except AliasUnavailable:
        return 0
    root = _library_root(output_directory)
    now = time.time() if now is None else now
    freed = 0
    for path in sorted(root.glob('*/*/.*')):
        try:
            folder = path.parent
            replacement = _REPLACEMENT.fullmatch(path.name)
            if (not (replacement or _INTERRUPTED.fullmatch(path.name)) or not _ID.fullmatch(folder.relative_to(root).as_posix())
                    or not _plain(folder.parent) or not _plain(folder) or not _plain(path)):
                continue
            if replacement:
                from . import chain_join
                # In this order: whoever waits for a join holds up no deletion meanwhile.
                with chain_join.REPLACING, _PENDING, _RELEASING:
                    chain_join.settle(path)
                continue
            info = path.stat()
            if now - info.st_mtime < older:
                continue
            path.unlink()
            freed += info.st_size
            try:
                folder.rmdir()
            except OSError:
                pass
        except OSError:
            continue
    return freed


# A request that failed or was stopped keeps its folder (prompt, workflow, input copies) for its failure report; after
# this long nothing offers that report any more, and the folder is listed for cleanup.
FAILED_KEEP = 7 * 24 * 3600.


def failed_runs(output_directory, *, now=None, older=FAILED_KEEP):
    """Run folders of requests that ended without a video, untouched for ``older`` seconds and holding only what
    FreeVideo writes, as [(id, bytes)]. A folder of a request that is still running, or of a saved video, is never one."""
    try:
        output_directory = checked_real_path(output_directory)
    except AliasUnavailable:
        return []
    root = _library_root(output_directory)
    now = time.time() if now is None else now
    rows = []
    for folder in sorted(root.glob('*/*')):
        try:
            identity = folder.relative_to(root).as_posix()
            if not _ID.fullmatch(identity) or not _plain(folder.parent) or not _plain(folder):
                continue
            state = json.loads((folder / 'comfy-request.json').read_text(encoding='utf-8'))
            if not isinstance(state, dict) or state.get('status') not in ('failed', 'cancelled'):
                continue
            if os.path.lexists(folder / 'video.mp4'):
                continue  # a saved video, whatever its records say, or when one cannot be read just now
            newest = max(entry.stat().st_mtime for entry in [folder, *folder.iterdir()])
            if now - newest < older or _foreign(folder):
                continue
            size = sum(path.stat().st_size for path in folder.rglob('*') if path.is_file() and not path.is_symlink())
            rows.append((identity, size))
        except (OSError, ValueError, AttributeError, AliasUnavailable):
            continue
    return rows


def remove_failed_run(output_directory, identity, *, now=None, older=FAILED_KEEP):
    """Remove one folder ``failed_runs`` lists, checked again first. Returns the bytes freed (0 when it stayed)."""
    if identity not in {row[0] for row in failed_runs(output_directory, now=now, older=older)}:
        return 0
    folder = Path(checked_real_path(output_directory)).resolve() / 'FreeVideo' / identity
    with _PENDING, _RELEASING:
        facts = _work_facts(folder)
        freed, left = _remove(folder)
    _forget_works(folder.parent.parent, [facts])
    return freed


def release_later(output_directory):
    """Have the next start finish a release that Windows kept open."""
    from .monitoring import save
    output_directory = checked_real_path(output_directory)
    with _RELEASING:
        save(_library_root(output_directory) / _RELEASED, dict(schema=1, pending=True))


def release_earlier(output_directory):
    """Once after updating, release the creations saved before completion did it.

    Only finished creations of the creative workspace, which writes
    comfy-request.json, and none that is being generated. Later starts repeat
    it while a file Windows kept open is left.
    """
    from .monitoring import save
    try:
        output_directory = checked_real_path(output_directory)
    except AliasUnavailable:
        return None
    root = _library_root(output_directory)
    marker = root / _RELEASED
    if not root.is_dir():
        return None
    with _RELEASING:
        # A marker Windows would not let save replace stays beside it as a
        # staging copy; the release it asked for is still owed.
        staged = sorted(root.glob(_RELEASED + '.*.tmp'))
        try:
            if not staged and json.loads(marker.read_text(encoding='utf-8')).get('pending') is not True:
                return None
        except (OSError, ValueError, AttributeError):
            pass
        totals = dict(videos=0, freed_bytes=0, left=0, skipped=0)
        for path in sorted(root.glob('*/*/video.mp4')):
            folder = path.parent
            try:
                if (not _ID.fullmatch(folder.relative_to(root).as_posix())
                        or not _plain(folder.parent) or not _plain(folder)):
                    continue
                _report(path)
                state = folder / 'comfy-request.json'
                if state.stat().st_size > 1024 * 1024:
                    continue
                state = json.loads(state.read_text(encoding='utf-8'))
                if not isinstance(state, dict) or state.get('status') in ('starting', 'running'):
                    continue
            except (OSError, ValueError, TypeError):
                continue
            # Working files only where this video's own completion was to free them: those of earlier versions' videos stay.
            asked = state.get('decoded_release')
            result = release_finished(folder, preview=not (isinstance(asked, dict) and asked.get('working') is True))
            totals['videos'] += result['freed_bytes'] > 0
            totals['freed_bytes'] += result['freed_bytes']
            totals['left'] += len(result['left'])
            totals['skipped'] += result.get('skipped') == 'foreign-files'
        # Stopped requests have no MP4 to find them by; their request record says they are over.
        for path in sorted(root.glob('*/*/comfy-request.json')):
            folder = path.parent
            try:
                if (not _ID.fullmatch(folder.relative_to(root).as_posix()) or (folder / 'video.mp4').exists()
                        or not _plain(folder.parent) or not _plain(folder) or path.stat().st_size > 1024 * 1024):
                    continue
                state = json.loads(path.read_text(encoding='utf-8'))
                if not isinstance(state, dict) or state.get('status') not in ('cancelled', 'failed'):
                    continue
            except (OSError, ValueError, TypeError):
                continue
            result = release_decoded(folder)
            totals['videos'] += result['freed_bytes'] > 0
            totals['freed_bytes'] += result['freed_bytes']
            totals['left'] += len(result['left'])
            totals['skipped'] += result.get('skipped') == 'foreign-files'
        save(marker, dict(schema=1, pending=totals['left'] > 0, released_at=time.time(), **totals))
        for path in staged:
            try:
                path.unlink()
            except OSError:
                pass
    return totals


def _queued_continuation_uses(path, output_directory, queue):
    if queue is None:
        return False
    from .comfy_continuation import resolve_continue_from
    for rows in queue.get_current_queue():
        for entry in rows:
            prompt = entry[2] if isinstance(entry, (list, tuple)) and len(entry) > 2 else None
            if not isinstance(prompt, dict):
                continue
            for node in prompt.values():
                if not isinstance(node, dict) or node.get('class_type') != 'FreeVideoGenerate':
                    continue
                inputs = node.get('inputs', {})
                source = inputs.get('continue_from') if isinstance(inputs, dict) else None
                if isinstance(source, (list, tuple)):
                    # A connected path is resolved only by execution. Until
                    # then the queue can still depend on this creation.
                    return True
                if not isinstance(source, str) or not source:
                    continue
                try:
                    # Saved creations live under output; its absolute paths
                    # and relative history names share the node's resolver.
                    resolved = resolve_continue_from(source, output_directory, output_directory)
                except ValueError:
                    continue
                if Path(resolved) == path:
                    return True
    return False


def _request_states(root, cache):
    """The small request records of every run, re-read only when their file changed."""
    rows = []
    for state_path in root.glob('*/*/comfy-request.json'):
        try:
            info = state_path.stat()
            key = (info.st_mtime_ns, info.st_size, getattr(info, 'st_ino', 0))
            known = cache.get(state_path)
            if known is None or known[0] != key:
                state = json.loads(state_path.read_text(encoding='utf-8')) if info.st_size <= 1024 * 1024 else {}
                known = cache[state_path] = (key, state)
        except (OSError, ValueError):
            continue
        rows.append(known[1])
    return rows


# Windows does not move a folder while any program has a file in it open, and what opens a new file there is mostly done
# with it at once: a virus scanner, the thumbnails, an index. One moment must not decide, so a refused move is tried again
# after these seconds before the creation is said to be in use.
_HELD_WAITS = (.2, .5, 1, 2)


def _held_open(error):
    """Whether a DeleteRefused is Windows refusing the move for an open file (access denied, sharing or lock violation)."""
    return error.reason == 'in-use' and getattr(error.__cause__, 'winerror', None) in (5, 32, 33)


class RecordUnsaved(Exception):
    """The record that names a folder before it moves could not be written, so nothing moved."""


def _trash_creation(output_directory, identity, queue, cache, announce=None, *, folder_name='.deleted'):
    """Check that a creation may go, and rename its folder into FreeVideo/.deleted (or ``folder_name``).

    Returns the trash folder and the content identifier of its video. Nothing is
    deleted yet: the caller removes the folder when it is sure it is not wanted back.
    ``announce(target, identifier)`` runs under the same locks just before the move, so a
    caller can write down where the folder is going first; if it raises, nothing moves.
    """
    root = _library_root(output_directory)
    folder, linked = _work_entry(root, identity)
    path = folder / 'video.mp4'
    from .report_later import wait
    wait(path, 5.)      # a report being written would come back into the folder after it is gone
    # Only the link goes when the creation is one (its run folder, or its video.mp4): what it points to, and the
    # records kept for that content, stay.
    video_linked = not linked and _is_link(path)
    _report(path)
    try:
        real = path.resolve()  # what a running request names, to tell whether it still reads this video
    except OSError:
        raise DeleteRefused('not-freevideo') from None
    # The queue below holds only the part being made now: a long video needs the parts before it until it is joined.
    from .comfy_chain import needed
    if needed(identity):
        raise DeleteRefused('continuation-in-use')
    # Not while the startup release is deleting files in this folder. _PENDING comes first,
    # as in undo_deleted, so the move and its in-flight mark cannot interleave with a purge.
    with _PENDING, _RELEASING, (queue.mutex if queue is not None else nullcontext()):
        from .comfy_editor import reference_edits
        try:
            edits = reference_edits(output_directory, identity)
        except (OSError, ValueError):
            raise DeleteRefused('editor-unavailable') from None
        # An earlier take of a part (not on the timeline, so there is nothing there to remove it from) no longer holds a
        # creation back: it is taken out of those edits just before the folder moves, and put back as it was when the
        # creation comes back (Undo, Recently deleted). A linked creation's folder is not ours to keep them in.
        takes = [edit for edit in edits if edit['where'] == 'version'] if not (linked or video_linked) else []
        edits = [edit for edit in edits if edit not in takes]
        if edits:
            # kept: the names, as before; edits: which edit, which clip and whether the timeline shows it.
            raise DeleteRefused('editor-in-use', [edit['name'] for edit in edits], edits)
        # A linked run folder's contents are not ours to judge: none of them moves or goes, only the link.
        kept = [] if linked else [name for name in _foreign(folder) if not (video_linked and name == 'video.mp4')]
        if kept:
            raise DeleteRefused('foreign-files', kept)
        if _queued_continuation_uses(real, output_directory, queue):
            raise DeleteRefused('continuation-in-use')
        # A second pass of this preview may be reading its first pass right now.
        for state in _request_states(root, cache):
            if not isinstance(state, dict) or state.get('status') not in ('queued', 'starting', 'running'):
                continue
            source = state.get('upscaled_preview')
            if isinstance(source, str) and Path(source).resolve() == real:
                raise DeleteRefused('in-use')
            command = state.get('command', [])
            if isinstance(command, list) and '--continue-from' in command:
                index = command.index('--continue-from') + 1
                if index < len(command) and isinstance(command[index], str) and Path(command[index]).resolve() == real:
                    raise DeleteRefused('continuation-in-use')
        # Content addressing needs the MP4 while it still exists. Optional
        # cleanup may fail, including in lightweight CI without PyAV.
        identifier = None
        try:
            from .continuation_store import video_id
            # Content addressing names the video a link points to: its data belongs to that creation, which stays.
            identifier = None if linked or video_linked else video_id(path)
        except ModuleNotFoundError as error:
            if error.name not in ('av', __package__ + '.continuation_store'):
                raise
        except Exception as error:
            logging.warning('[FreeVideo] Continuation cleanup failed (%s).', type(error).__name__)
        trash = root / folder_name
        trash.mkdir(exist_ok=True)
        if not _plain(trash):
            raise DeleteRefused('not-freevideo')
        target = trash / ('%s-%d' % (identity.replace('/', '-'), time.time_ns()))
        if takes:
            from .comfy_editor import put_back_takes, take_out_takes
            try:
                left = take_out_takes(output_directory, identity, [edit['id'] for edit in takes])
            except (OSError, ValueError):
                put_back_takes(output_directory, folder)
                raise DeleteRefused('editor-unavailable') from None
            if left:
                # An edit open in a page keeps it (that page would save its own copy over the change), and so does one
                # that still holds it elsewhere once its earlier takes are out (a part being made again).
                put_back_takes(output_directory, folder)
                takes = [dict(edit, where=left[edit['id']]) for edit in takes if edit['id'] in left]
                raise DeleteRefused('editor-in-use', [edit['name'] for edit in takes], takes)
        try:
            if announce is not None:
                announce(target, identifier)
            try:
                folder.rename(target)  # a link moves as itself, never what it points to
            except OSError as error:
                raise DeleteRefused('in-use') from error
        except BaseException:
            # Nothing moved: the edits get their takes back at once.
            if takes:
                put_back_takes(output_directory, folder)
            raise
        _INFLIGHT.add(target.name)
    return target, identifier


def _discard(folder):
    """Remove a creation taken into the trash for good: a link only as itself, a run folder with what it holds.
    Returns (bytes freed, paths left, the facts _forget_works needs or None for a link)."""
    if _is_link(folder):
        try:
            _drop_link(folder)
        except OSError:
            return 0, [plain(folder)], None
        return 0, [], None
    facts = _work_facts(folder)
    video = Path(folder) / 'video.mp4'
    if _is_link(video):
        # The one link a deletable run folder may hold (_trash_creation let it through): it goes as a link.
        try:
            _drop_link(video)
        except OSError:
            pass  # left, and _remove reports it
    freed, left = _remove(folder)
    return freed, left, facts


def _forget(identifiers, root):
    """Drop what only a deleted creation needed: its continuation data and reusable results."""
    for identifier in identifiers:
        if identifier is None:
            continue
        try:
            from .continuation_store import delete_id
            delete_id(identifier)
        except Exception as error:
            logging.warning('[FreeVideo] Continuation cleanup failed (%s).', type(error).__name__)


def _work_facts(folder):
    """What a work's run folder says about records kept elsewhere: ComfyUI's request id, the input-cache receipts it
    used, its run id, and a keyed hash of its prompt. Read before the folder goes."""
    facts = dict(run=Path(folder).name.split('-')[-2] if _TRASH_NAME.fullmatch(Path(folder).name) else Path(folder).name,
                 prompt_id=None, receipts=[], prompt=None)
    try:
        state = json.loads((Path(folder) / 'comfy-request.json').read_text(encoding='utf-8'))
        if isinstance(state.get('comfy_prompt_id'), str):
            facts['prompt_id'] = state['comfy_prompt_id']
    except (OSError, ValueError, AttributeError):
        pass
    try:
        report = json.loads((Path(folder) / 'video.request.json').read_text(encoding='utf-8'))
        rows = (report.get('input_cache') or {}).get('receipts') or []
        facts['receipts'] = [row for row in rows if isinstance(row, str)][:256]
    except (OSError, ValueError, AttributeError):
        pass
    try:
        from .private_store import name
        text = (Path(folder) / 'prompt.txt').read_text(encoding='utf-8')
        if text.strip():
            facts['prompt'] = name('prompt', text.strip())
    except (OSError, ValueError):
        pass
    return facts


def _kept_facts(root):
    """The receipts and prompt hashes the works still in the library (or still undoable) use."""
    from .private_store import name
    receipts, prompts = set(), set()
    for folder in [*root.glob('*/*'), *(root / _TRASH).glob('*'), *(root / _KEPT).glob('*')]:
        try:
            if not folder.is_dir() or folder.is_symlink():
                continue
            report = folder / 'video.request.json'
            if report.is_file():
                rows = (json.loads(report.read_text(encoding='utf-8')).get('input_cache') or {}).get('receipts') or []
                receipts.update(row for row in rows if isinstance(row, str))
            prompt = folder / 'prompt.txt'
            if prompt.is_file():
                text = prompt.read_text(encoding='utf-8').strip()
                if text:
                    prompts.add(name('prompt', text))
        except (OSError, ValueError, AttributeError):
            continue
    # A picture that still has the same prompt keeps it in the history too.
    try:
        from . import host
        records = json.loads((Path(host.folders().get_input_directory()) / 'freevideo-image' / 'image-records.json').read_text(encoding='utf-8'))
        prompts.update(row['prompt_hash'] for row in records.values()
                       if isinstance(row, dict) and isinstance(row.get('prompt_hash'), str))
    except Exception:
        pass
    return receipts, prompts


def _forget_works(root, facts):
    """After works are removed for good: ComfyUI's record of each request, the cached encodings only they used, and
    a note of their prompts so the page forgets them too unless a kept work uses the same prompt."""
    if not facts:
        return
    try:
        # The report number of each work, which named its run folder.
        from .comfy_progress import REPORTS
        REPORTS.forget(root, {fact['run'] for fact in facts})
    except Exception:
        logging.warning('[FreeVideo] Could not forget the report numbers of a deleted creation.', exc_info=True)
    try:
        # The last progress message of the run that made it, which a reopened page would put on its stage again.
        from .comfy_progress import STATE
        STATE.forget_runs({fact['run'] for fact in facts})
    except Exception:
        logging.warning('[FreeVideo] Could not forget the progress of a deleted creation.', exc_info=True)
    try:
        kept_receipts, kept_prompts = _kept_facts(root)
    except OSError:
        return
    from . import private_refs, private_store
    from .paths import data_root
    cache_root = data_root() / 'input-cache'
    # Together: every record is read once, however many videos go.
    owners = ['video:' + fact['run'] for fact in facts if re.fullmatch('[0-9a-f]{32}', fact['run'] or '')]
    if owners:
        private_refs.release_owner(owners)
    for receipt in {row for fact in facts for row in fact['receipts']} - kept_receipts:
        try:
            private_store.evict(cache_root, receipt)
        except OSError:
            pass
    try:
        private_store.forget_prompts({fact['prompt'] for fact in facts if fact['prompt']} - kept_prompts)
    except OSError:
        logging.warning('[FreeVideo] Could not note the prompt of a deleted creation.', exc_info=True)
    ids = {fact['prompt_id'] for fact in facts if fact['prompt_id']}
    runs = {fact['run'] for fact in facts if re.fullmatch('[0-9a-f]{32}', fact['run'] or '')}
    from .comfy_chain import discard_chains
    discard_chains(runs)  # a long video's chain record and its seam sound go with it
    try:
        from . import host
        server = host.server()
        queue = server.prompt_queue
    except (ImportError, AttributeError):
        return
    jobs = getattr(server, '_freevideo_agent', None)
    if jobs is not None and runs:
        try:
            jobs.forget_works(sorted(runs))  # an Agent job that made the work keeps no prompt or pictures of it
        except Exception:
            logging.warning('[FreeVideo] Could not update the Agent jobs of a deleted creation.', exc_info=True)
    try:
        with queue.mutex:
            history = dict(queue.history)
        for prompt_id, entry in history.items():
            if prompt_id in ids or (runs and any(run in json.dumps(entry, default=str) for run in runs)):
                queue.delete_history_item(prompt_id)
    except Exception:
        logging.warning('[FreeVideo] Could not remove ComfyUI\'s record of a deleted creation.', exc_info=True)


def _forget_results(identities, root):
    """A result-cache row naming a deleted creation can no longer be reused, and neither the record of finished jobs in
    the output folder nor the person's tags keep a line naming it."""
    from . import jobs_journal, work_tags
    jobs_journal.forget(identities, root=root.parent)
    work_tags.forget('video:%s' % identity for identity in identities)
    for index in (root / '.result-cache').glob('*.json'):
        try:
            if index.stat().st_size <= 1024 * 1024 and json.loads(index.read_text(encoding='utf-8')).get('id') in identities:
                index.unlink()
        except (OSError, ValueError, AttributeError, TypeError):
            pass


def delete_video(output_directory, identity, *, queue=None):
    """Delete one saved creation: its whole run folder, only when FreeVideo wrote everything in it.

    The folder is first renamed into FreeVideo/.deleted, so it leaves the
    library at once, or, when Windows still has a file open, nothing changes.
    """
    try:
        output_directory = checked_real_path(output_directory)
    except AliasUnavailable as error:
        raise DeleteRefused('not-freevideo') from error
    root = _library_root(output_directory)
    for pause in (*_HELD_WAITS, None):
        try:
            target, identifier = _trash_creation(output_directory, identity, queue, {})
            break
        except DeleteRefused as error:
            if pause is None or not _held_open(error):
                raise
        # No lock is held here: jobs start and videos are made meanwhile, and the next try checks everything again.
        time.sleep(pause)
    try:
        _forget([identifier], root)
        freed, left, facts = _discard(target)
        _forget_results({identity}, root)
        _forget_works(root, [facts] if facts else [])
    finally:
        with _PENDING:
            _INFLIGHT.discard(target.name)
    # Finish earlier deletions that Windows had kept open.
    freed += _purge_trash(root / '.deleted', keep={target.name})
    return dict(id=identity, freed_bytes=freed, left=len(left))


# Several creations deleted together stay in FreeVideo/.deleted for a few seconds, so
# one click can bring them back. A manifest beside them names what to restore or remove.
# A delete that asks to ``keep`` them (the new page's Recently deleted) holds them for
# KEEP_DAYS instead, over restarts, until the time is over or the user removes them there.
# Those have a folder of their own: FreeVideo 0.6, which someone may go back to, removes every
# batch it finds in .deleted when it starts, whatever the batch says.
_TRASH = '.deleted'
_KEPT = '.recently-deleted'
UNDO_SECONDS = 10
KEEP_DAYS = 30
_UNDO_GRACE = 3          # the server waits a little longer than the page shows
_MANIFEST = '.pending-'
_BATCH_NAME = re.compile(r'[0-9]{1,20}-[0-9a-f]{6}')
# A folder in the trash is named by the id it had, with its slash a dash, and the time it moved.
_TRASH_NAME = re.compile(r'(\d{4}-\d{2}-\d{2})-([0-9a-f]{32})-\d+')
_PENDING = threading.Lock()
MAX_BATCH = 500
MAX_EXTEND = 200
_SESSION = os.urandom(6).hex()
# Batch names taken in the last hour, and those whose deletion is still moving folders.
# A name is taken before the first folder moves, so a repeated or parallel request with it
# is refused instead of overwriting the other's record. Guarded by _PENDING.
_CLAIMED = {}
_ACTIVE = set()
_CLAIM_SECONDS = 3600
_CLAIM_LIMIT = 4096
# Folders already moved into a trash folder whose batch record is not written yet.
# A purge running at the same time must leave them alone. Guarded by _PENDING.
_INFLIGHT = set()
# The batches being removed for good now, so a second look at the trash leaves them to the first. Guarded by _PENDING.
_FINISHING = set()


def _pending_manifests(trash, unread=None):
    """The batch records in the trash. One that cannot be read or understood goes to ``unread`` (None stands for a
    trash that could not be listed)."""
    rows, unread = [], [] if unread is None else unread
    try:
        names = sorted(path for path in trash.iterdir() if path.name.startswith(_MANIFEST) and path.suffix == '.json')
    except OSError:
        unread.append(None)
        return rows
    for path in names:
        try:
            # A scan holds a file just written for a moment: passed over then, what it names would count as held by nothing.
            value = json.loads(shared_file.patiently(lambda: path.read_text(encoding='utf-8'), tries=3))
        except (OSError, ValueError):
            value = None
        if isinstance(value, dict) and isinstance(value.get('items'), list):
            rows.append((path, value))
        else:
            unread.append(path)
    return rows


def _may_still_keep(record):
    """Whether what a record that cannot be read names may still have to be kept: Recently deleted holds a creation
    for ``KEEP_DAYS`` after the record was written."""
    try:
        return record is None or time.time() < record.stat().st_mtime + KEEP_DAYS * 86400
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _trashes(root):
    """The trash folders there are: Recently deleted's and the ten-second undo's."""
    return [trash for trash in (root / _KEPT, root / _TRASH) if trash.is_dir() and _plain(trash)]


def _record(root, token):
    """The record of a batch, in whichever trash folder has it."""
    name = _MANIFEST + token + '.json'
    for trash in _trashes(root):
        if (trash / name).exists():
            return trash / name
    return root / _TRASH / name


def _claim(root, token):
    with _PENDING:
        now = time.monotonic()
        for name in [name for name, taken in _CLAIMED.items() if now - taken > _CLAIM_SECONDS]:
            del _CLAIMED[name]
        while len(_CLAIMED) >= _CLAIM_LIMIT:
            del _CLAIMED[next(iter(_CLAIMED))]
        if token in _CLAIMED or _record(root, token).exists():
            raise ValueError('Invalid selection')
        _CLAIMED[token] = now
        _ACTIVE.add(token)


def _hold(root, tokens, due):
    """Set the end of the undo time of batches an earlier request of the same click already made.

    Returns the batches whose record could not be written; those keep the time they had.
    """
    from .monitoring import save
    failed = []
    with _PENDING:
        for token in tokens:
            path = root / '.deleted' / (_MANIFEST + token + '.json')
            try:
                value = json.loads(path.read_text(encoding='utf-8'))
                current = float(value['due'])
                # A kept batch has its own, far longer time, which no later request may cut.
                if value.get('restore') or value.get('keep') or time.time() >= current:
                    continue
                value['due'] = due
                save(path, value)
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            except OSError:
                if path.exists():
                    failed.append(token)
    return failed


def _recover(root, path, value):
    """Try again to put back what a failed delete could not; never removes anything.

    The caller holds _PENDING and _RELEASING."""
    from .monitoring import save
    rows = [item for item in value['items'] if isinstance(item, dict) and isinstance(item.get('id'), str)
            and _ID.fullmatch(item['id']) and isinstance(item.get('name'), str)
            and _TRASH_NAME.fullmatch(item['name'])]
    failed = set(_restore_moved(root, rows))
    left = [row for row in rows if row['id'] in failed]
    try:
        if left:
            if len(left) != len(value['items']):
                save(path, dict(value, items=left))
        else:
            path.unlink()
    except OSError:
        logging.warning('FreeVideo could not update the record of creations it still has to put back.')
        return
    _INFLIGHT.difference_update(row['name'] for row in rows if row['id'] not in failed)


def _name_again(trash, folders):
    """Recently deleted holds creations no record names (a copied or synced folder whose record was lost or has not come
    yet): they count as deleted now. What was being removed for good is named by its own record (`going`), and a folder
    with another name is not ours to remove. The caller holds _PENDING."""
    from .monitoring import save
    found = [(_TRASH_NAME.fullmatch(folder.name), folder) for folder in folders]
    items = [dict(id='/'.join(name.groups()), name=folder.name, continuation=None) for name, folder in found
             if name and (_is_link(folder) or _plain(folder) and folder.is_dir())]
    if items:
        now = time.time()
        save(trash / (_MANIFEST + '%d-%s.json' % (time.time_ns(), os.urandom(3).hex())),
             dict(schema=1, due=now + KEEP_DAYS * 86400, born=now, session=_SESSION, items=items, keep=True), durable=True)
        logging.warning('FreeVideo found %d creations in Recently deleted without a record; they stay %d days from now.', len(items), KEEP_DAYS)


def _purge_trash(trash, keep=()):
    """Remove folders that earlier deletions left behind, except those a batch may still restore. In Recently deleted
    they are not removed but named again (_name_again).

    The folders to remove are chosen while no batch is moving one in, so a folder
    that is on its way into a batch record is never taken for left-over rubbish.
    """
    freed = 0
    try:
        with _PENDING:
            held, unread = set(keep) | _INFLIGHT, []
            for _, value in _pending_manifests(trash, unread):
                held.update(str(item.get('name')) for item in value['items'] if isinstance(item, dict))
            # A record that cannot be read may name any folder here: none is taken for rubbish while it may.
            if any(_may_still_keep(record) for record in unread):
                return freed
            leftovers = [earlier for earlier in trash.iterdir() if earlier.name not in held]
            if trash.name == _KEPT:
                _name_again(trash, [folder for folder in leftovers if folder not in unread])
                for record in unread:       # damaged, and past its time: what it named has a record again
                    record.unlink(missing_ok=True)
                return freed
        facts, removed = [], []
        for earlier in leftovers:
            try:
                if _is_link(earlier):
                    if _TRASH_NAME.fullmatch(earlier.name):
                        _drop_link(earlier)  # a linked creation left behind: only the link
                elif _plain(earlier) and earlier.is_dir():
                    facts.append(_work_facts(earlier))
                    freed += _remove(earlier)[0]
            except OSError:
                continue
            if _TRASH_NAME.fullmatch(earlier.name):
                removed.append('/'.join(earlier.name.rsplit('-', 2)[:2]))
        _forget_works(trash.parent, facts)
        # One that is back in the library keeps its tags.
        from . import work_tags
        work_tags.forget('video:' + identity for identity in removed if not os.path.lexists(trash.parent / identity))
    except OSError:
        pass
    return freed


def _restore_moved(root, rows):
    """Put folders back where they were taken from; returns the ids that could not be restored."""
    failed = []
    for row in rows:
        try:
            source, folder = root / _TRASH / row['name'], root / row['id']
            if not os.path.lexists(source):
                source = root / _KEPT / row['name']
            # Named before it moved: a folder that never left, or is already back, needs nothing.
            if not os.path.lexists(source):
                continue
            if os.path.lexists(folder):
                raise OSError
            folder.parent.mkdir(parents=True, exist_ok=True)
            source.rename(folder)  # a link comes back as the link it was
        except OSError:
            failed.append(row['id'])
            continue
        _put_back_takes(root.parent, folder)
    return failed


def _put_back_takes(output_directory, folder):
    """A creation is back: the edits whose earlier takes it was taken out of get them back (comfy_editor.put_back_takes)."""
    if _is_link(folder):
        return
    try:
        from .comfy_editor import put_back_takes
        put_back_takes(output_directory, folder)
    except Exception as error:  # the creation is back either way
        logging.warning('[FreeVideo] Edits could not get a restored creation back (%s).', type(error).__name__)


def delete_videos(output_directory, identities, *, queue=None, batch=None, extend=(), keep=False):
    """Delete several creations at once, each under the single delete's checks.

    A creation that is in use is skipped with its reason, never forced. The rest
    leave the library at once and are removed for good ``UNDO_SECONDS`` later;
    ``undo_deleted`` brings them back until then. ``batch`` lets the page name the batch
    before asking, so a page that is reloaded while the request runs can still undo it. A name
    is used once: a second request with it is refused. ``extend`` names the earlier batches of
    the same click; their undo time is kept open while this request runs and ends with it.
    With ``keep`` the creations stay for ``KEEP_DAYS`` instead (see ``list_deleted``).
    """
    if batch is not None and not (isinstance(batch, str) and _BATCH_NAME.fullmatch(batch)):
        raise ValueError('Invalid selection')
    if (not isinstance(identities, list) or not identities or len(identities) > MAX_BATCH
            or not all(isinstance(identity, str) for identity in identities)):
        raise ValueError('Invalid selection')
    if (not isinstance(extend, (list, tuple)) or len(extend) > MAX_EXTEND
            or not all(isinstance(name, str) and _BATCH_NAME.fullmatch(name) for name in extend)):
        raise ValueError('Invalid selection')
    try:
        output_directory = checked_real_path(output_directory)
    except AliasUnavailable as error:
        raise DeleteRefused('not-freevideo') from error
    root = _library_root(output_directory)
    finish_deleted(output_directory)
    cache, moved, skipped = {}, [], []
    from .monitoring import save
    from .comfy_chain import segment_identities, shared_segments
    # A long video's hidden part videos leave with it, in the same undo batch; one that is not ours to delete
    # (in use, not FreeVideo's) is skipped as any other. One that another long video is made of too stays for that one.
    parts = segment_identities(identities)
    if parts:
        shared = shared_segments(identities, output_directory)
        parts = [part for part in parts if part not in shared]
    # Which creation each part belongs to, so Recently deleted can restore and remove them together.
    owners = {part: owner for owner in identities for part in segment_identities([owner]) if part in parts} if keep and parts else {}
    identities = list(dict.fromkeys([*identities, *parts]))
    token = batch or '%d-%s' % (time.time_ns(), os.urandom(3).hex())
    folder_name = _KEPT if keep else _TRASH
    manifest = root / folder_name / (_MANIFEST + token + '.json')
    _claim(root, token)
    if extend:
        _hold(root, extend, time.time() + 120)

    def announce(row):
        # Written before the folder moves, as a record that only puts things back: if the move, the next
        # step, a later write or this process fails, whatever sits in the trash is named and never removed.
        # The caller holds _PENDING.
        def write(target, identifier):
            try:
                save(manifest, dict(schema=1, due=0, restore=True, session=_SESSION,
                                    items=moved + [dict(row, name=target.name, continuation=identifier)]))
            except OSError as error:
                raise RecordUnsaved from error
        return write

    def publish(due):
        # Every folder is in the trash and named; from now on the record removes them when the time is over.
        with _PENDING:
            # A kept batch's record has to outlive a power cut as long as the folders it names.
            save(manifest, dict(schema=1, due=due, born=time.time(), session=_SESSION, items=moved,
                                **({'keep': True} if keep else {})), durable=keep)
            _INFLIGHT.difference_update(row['name'] for row in moved)

    try:
        order, pauses = {identity: place for place, identity in enumerate(dict.fromkeys(identities))}, iter(_HELD_WAITS)
        waiting = list(order)
        while waiting:
            held = []
            for identity in waiting:
                try:
                    target, identifier = _trash_creation(output_directory, identity, queue, cache,
                                                         announce=announce(dict(id=identity)), folder_name=folder_name)
                except DeleteRefused as error:
                    row = dict(id=identity, reason=error.reason, kept=error.kept[:20], **({'edits': error.edits[:20]} if error.edits else {}))
                    (held if _held_open(error) else skipped).append(row)
                except RecordUnsaved:
                    skipped.append(dict(id=identity, reason='unsaved', kept=[]))
                except (FileNotFoundError, NotADirectoryError, ValueError):
                    # The creation is already gone from disk (or was never complete): it only has to leave the page.
                    skipped.append(dict(id=identity, reason='unavailable', kept=[]))
                except OSError:
                    # Still there but not readable or writable (permissions, read-only disk): it stays, and says so.
                    skipped.append(dict(id=identity, reason='failed', kept=[]))
                else:
                    moved.append(dict(id=identity, name=target.name, continuation=identifier,
                                      **({'part_of': owners[identity]} if identity in owners else {})))
            # The whole selection shares the waits, with no lock held; each try checks everything again.
            pause = next(pauses, None) if held else None
            if pause is None:
                skipped.extend(held)
                break
            time.sleep(pause)
            waiting = [row['id'] for row in held]
        moved.sort(key=lambda row: order[row['id']])
        if moved:
            # The undo time starts when the last creation has left the library.
            publish(time.time() + (KEEP_DAYS * 86400 if keep else UNDO_SECONDS + _UNDO_GRACE))
        else:
            with _PENDING:
                try:
                    manifest.unlink()
                except OSError:
                    pass
    except BaseException:
        with _PENDING, _RELEASING:
            failed = set(_restore_moved(root, moved))
            _INFLIGHT.difference_update(row['name'] for row in moved)
            try:
                if not failed:
                    manifest.unlink()
                else:
                    logging.warning('FreeVideo could not put back %d creations after a failed delete.', len(failed))
                    # What could not be put back stays named by a record that only restores it, until it can be.
                    save(manifest, dict(schema=1, due=0, restore=True, session=_SESSION,
                                        items=[row for row in moved if row['id'] in failed]))
            except OSError:
                # The record already on disk was written before the moves and says the same.
                pass
        raise
    finally:
        # The earlier chunks get their normal time before this one is reported as finished.
        if extend:
            _hold(root, extend, time.time() + UNDO_SECONDS + _UNDO_GRACE)
        with _PENDING:
            _ACTIVE.discard(token)
    if moved and not keep:
        # A kept batch needs no timer: it is finished at a later start, delete or look at Recently deleted.
        timer = threading.Timer(UNDO_SECONDS + _UNDO_GRACE + 1, _finish_quietly, (output_directory,))
        timer.daemon = True
        timer.start()
    return dict(batch=token if moved else None, undo_seconds=UNDO_SECONDS,
                deleted=[row['id'] for row in moved], skipped=skipped,
                **({'keep_days': KEEP_DAYS} if keep else {}))


def _finish_quietly(output_directory):
    try:
        finish_deleted(output_directory)
    except Exception:
        logging.warning('FreeVideo could not finish removing deleted creations.', exc_info=True)


def _move_kept(root):
    """Take the batches Recently deleted holds out of .deleted, where an earlier 0.7 put them.

    The record is written in the new folder before anything moves, and each side's record then names what is
    there: a move that fails or stops half way leaves every creation listed, and the next call goes on."""
    from .monitoring import save
    old, new = root / _TRASH, root / _KEPT
    if not old.is_dir() or not _plain(old):
        return
    with _PENDING:
        for path, value in _pending_manifests(old):
            try:
                if (not value.get('keep') or value.get('restore') or time.time() >= float(value['due'])
                        or path.name[len(_MANIFEST):-len('.json')] in _ACTIVE
                        or any(isinstance(item, dict) and item.get('name') in _INFLIGHT for item in value['items'])):
                    continue
                items = [item for item in value['items'] if isinstance(item, dict)
                         and isinstance(item.get('name'), str) and _TRASH_NAME.fullmatch(item['name'])]
                new.mkdir(exist_ok=True)
                if not _plain(new):
                    return
                moved = new / path.name
                try:
                    there = json.loads(moved.read_text(encoding='utf-8'))['items']
                except FileNotFoundError:
                    there = []
                named = {item['name'] for item in items}
                there = [item for item in there if item.get('name') not in named]
                save(moved, dict(value, items=there + items), durable=True)
                for item in items:
                    try:
                        if os.path.lexists(old / item['name']) and not os.path.lexists(new / item['name']):
                            os.rename(old / item['name'], new / item['name'])
                    except OSError:
                        logging.warning('FreeVideo could not move a creation of Recently deleted yet.')
                left = [item for item in items if os.path.lexists(old / item['name'])]
                held = there + [item for item in items if os.path.lexists(new / item['name'])]
                if held:
                    save(moved, dict(value, items=held), durable=True)
                else:
                    moved.unlink()
                if left:
                    save(path, dict(value, items=left), durable=True)
                else:
                    path.unlink()
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                logging.warning('FreeVideo could not move a batch of Recently deleted yet.', exc_info=True)


def finish_deleted(output_directory, *, everything=False):
    """Remove for good the batches whose undo time is over (all of them with ``everything``).

    Also what the continuation store and the result cache kept for them, and any
    folder an earlier deletion could not remove. Returns the bytes freed.
    """
    root = Path(checked_real_path(output_directory)).resolve() / 'FreeVideo'
    _move_kept(root)
    return sum(_finish_trash_folder(root, trash, everything) for trash in _trashes(root))


def _finish_trash_folder(root, trash, everything):
    from .monitoring import save
    claimed, recover = [], []
    with _PENDING:
        for path, value in _pending_manifests(trash):
            try:
                # A batch still moving folders is not touched.
                if path.name[len(_MANIFEST):-len('.json')] in _ACTIVE or path in _FINISHING or any(
                        isinstance(item, dict) and item.get('name') in _INFLIGHT for item in value['items']):
                    continue
                if value.get('restore'):
                    recover.append((path, value))
                # Starting up, only what an earlier session left is finished; a batch of this one is still undoable,
                # and a kept batch waits for its own time whichever session made it.
                elif (everything and not value.get('keep') and value.get('session') != _SESSION) \
                        or time.time() >= float(value.get('due', 0)):
                    # The record stays until its folders are gone, so one that cannot be removed now is known as such later.
                    value = dict(value, due=0, going=True)
                    try:
                        save(path, value)
                    except OSError:     # a full disk: removing is what helps
                        path.unlink()
                    _FINISHING.add(path)
                    claimed.append((path, value))
            except (OSError, ValueError, TypeError):
                continue
    if recover:
        with _PENDING, _RELEASING:
            for path, value in recover:
                _recover(root, path, value)
    try:
        freed = sum(_finish_batch(root, trash, path, value) for path, value in claimed)
    finally:
        with _PENDING:
            _FINISHING.difference_update(path for path, _ in claimed)
    return freed + _purge_trash(trash)


def _finish_batch(root, trash, path, value):
    from .monitoring import save
    freed = 0
    # One that is back in the library is not being removed, whatever an old record says.
    rows = [item for item in value['items'] if isinstance(item, dict) and isinstance(item.get('name'), str)
            and _TRASH_NAME.fullmatch(item['name'])
            and not (isinstance(item.get('id'), str) and _ID.fullmatch(item['id']) and (root / item['id']).is_dir()
                     and not os.path.lexists(trash / item['name']))]
    # Nor is one deleted again since, which lies in the trash under another name: what is kept for it stays.
    names, waiting = {item['name'] for item in rows}, set()
    with suppress(OSError):
        lying = {name for place in _trashes(root) for name in os.listdir(place)} - names
        waiting = {'/'.join(found.groups()) for found in map(_TRASH_NAME.fullmatch, lying) if found}
    over = [item for item in rows if item.get('id') not in waiting]
    _forget([item.get('continuation') for item in over], root)
    facts = []
    for item in rows:
        folder = trash / item['name']
        if not os.path.lexists(folder):
            continue        # removed already: the program stopped before its record could go
        if folder.name == item['name'] and (_is_link(folder) or (_plain(folder) and folder.is_dir())):
            gained, _, fact = _discard(folder)
            freed += gained
            if fact:
                facts.append(fact)
    _forget_results({item.get('id') for item in over}, root)
    _forget_works(root, facts)
    left = [item for item in rows if os.path.lexists(trash / item['name'])]
    with _PENDING:
        try:
            if left:
                save(path, dict(value, items=left))
            else:
                path.unlink(missing_ok=True)
        except OSError:
            pass        # it still names them all: tried again the next time
    return freed


class UndoBusy(ValueError):
    """The batch is still being deleted, or its record is held by another program; asking again works."""


def undo_deleted(output_directory, token):
    """Put a batch back while its undo time lasts; raises ValueError('expired') afterwards."""
    output_directory = checked_real_path(output_directory)
    root = _library_root(output_directory)
    if not isinstance(token, str) or not _BATCH_NAME.fullmatch(token):
        raise ValueError('Invalid batch')
    restored, lost = [], []
    from .monitoring import save
    with _PENDING, _RELEASING:
        if token in _ACTIVE:
            raise UndoBusy('busy')
        manifest = _record(root, token)
        trash = manifest.parent
        try:
            value = json.loads(shared_file.read_text(manifest))
            if value.get('restore') or time.time() >= float(value['due']):
                raise ValueError('expired')
            items = [item for item in value['items'] if isinstance(item, dict)]
        except (FileNotFoundError, KeyError, TypeError, AttributeError):
            raise ValueError('expired') from None
        except OSError:
            # Another program holds the record: said to be over, the page would forget the batch and it would go for good.
            raise UndoBusy('busy') from None
        rows = [item for item in items if isinstance(item.get('id'), str) and _ID.fullmatch(item['id'])
                and isinstance(item.get('name'), str) and _TRASH_NAME.fullmatch(item['name'])]
        # From here the record only puts things back, so whatever fails or stops half way is never removed.
        try:
            save(manifest, dict(value, restore=True, due=0, items=items))
        except OSError:
            logging.warning('FreeVideo could not record an undo, so nothing was restored.')
            return dict(restored=[], lost=[item.get('id') for item in items])
        # A long video before its parts: one that stays in Recently deleted keeps them with it.
        for item in sorted(items, key=lambda item: bool(item.get('part_of'))):
            if item not in rows:
                lost.append(item.get('id'))
                continue
            try:
                source, folder = trash / item['name'], root / item['id']
                if not os.path.lexists(source) and os.path.lexists(folder):
                    continue        # back already: another record named it too (_name_again)
                # A linked creation comes back as its link, pointing where it did.
                if (value.get('keep') and item.get('part_of') in lost or os.path.lexists(folder)
                        or not (_plain(source) or _is_link(source))):
                    raise OSError
                folder.parent.mkdir(parents=True, exist_ok=True)
                source.rename(folder)
                restored.append(item['id'])
                _put_back_takes(Path(output_directory), folder)
            except OSError:
                lost.append(item['id'])
        # What could not come back stays named by a record. One Recently deleted held stays there, to be restored
        # again; anything else (also a part of a video that did come back) is put back later and never removed.
        kept = [item for item in items if item.get('id') in lost]
        shown = [item for item in kept if value.get('keep') and item in rows
                 and (not item.get('part_of') or item['part_of'] in lost)]
        later = [item for item in kept if item not in shown]
        try:
            if shown:
                if later:
                    spare = '%d-%s' % (time.time_ns(), os.urandom(3).hex())
                    save(trash / (_MANIFEST + spare + '.json'), dict(value, restore=True, due=0, items=later))
                save(manifest, dict(value, items=shown))
            elif later:
                save(manifest, dict(value, restore=True, due=0, items=later))
            else:
                manifest.unlink()
        except OSError:
            pass
    # A hidden part of a video that came back may lie here with another one it is a part of too: it comes along.
    from .comfy_chain import segment_identities
    parts = set(segment_identities(restored)) if restored else ()
    for place in _trashes(root) if parts else ():
        # In a record that only puts back: whatever fails from here on, they are never removed, and come back later.
        try:
            tokens = _split_kept(place, (), parts, restore=True, due=0)[0]
        except OSError:         # the video is back either way; its part stays with the other one
            logging.warning('FreeVideo could not put back a part that two long videos share yet.', exc_info=True)
            continue
        with _PENDING, _RELEASING:
            for path, value in _pending_manifests(place):
                if path.name[len(_MANIFEST):-len('.json')] in tokens:
                    _recover(root, path, value)
    return dict(restored=restored, lost=lost)


def _kept_rows(trash):
    """Each creation Recently deleted holds, as (manifest path, manifest, item); the caller holds _PENDING."""
    for path, value in _pending_manifests(trash):
        if (not value.get('keep') or value.get('restore') or value.get('going')
                or path.name[len(_MANIFEST):-len('.json')] in _ACTIVE):
            continue
        for item in value['items']:
            # Only what is in this folder: a record that could not be updated may still name what has moved on.
            if (isinstance(item, dict) and isinstance(item.get('id'), str) and _ID.fullmatch(item['id'])
                    and isinstance(item.get('name'), str) and _TRASH_NAME.fullmatch(item['name'])
                    and os.path.lexists(path.parent / item['name'])):
                yield path, value, item


def _folder_bytes(folder):
    total = 0
    counted = set()  # a file with several names (a hard link, such as a named copy of the video) counts once
    if not _plain(folder):
        return 0
    for parent, folders, files in os.walk(folder):
        folders[:] = [name for name in folders if _plain(Path(parent) / name)]
        for name in files:
            try:
                info = os.lstat(Path(parent) / name)
                if not stat.S_ISREG(info.st_mode):
                    continue
                # A second link to the same file (an edit export's named link) holds no more bytes. Only a
                # known device and file number (neither 0), with more than one name, say two names are one.
                if info.st_dev and info.st_ino and info.st_nlink > 1:
                    if (info.st_dev, info.st_ino) in counted:
                        continue
                    counted.add((info.st_dev, info.st_ino))
                total += info.st_size
            except OSError:
                pass
    return total


def list_deleted(output_directory):
    """What Recently deleted holds, newest first: each creation with when it went, when it goes for good, its bytes
    (a long video's hidden parts included, not listed by themselves) and its prompt."""
    output_directory = checked_real_path(output_directory)
    finish_deleted(output_directory)
    with _PENDING:
        held = [(path.parent, value, item) for trash in _trashes(_library_root(output_directory))
                for path, value, item in _kept_rows(trash)]
    rows, extra = {}, {}
    for trash, value, item in held:
        folder = trash / item['name']
        try:
            # A linked creation is listed too, as the link it is: removing it frees nothing.
            linked = _is_link(folder)
            if not linked and (not _plain(folder) or not folder.is_dir()):
                continue
            size = 0 if linked else _folder_bytes(folder)
        except OSError:
            continue
        if item.get('part_of'):
            extra[item['part_of']] = extra.get(item['part_of'], 0) + size
            continue
        try:
            with open(folder / 'prompt.txt', encoding='utf-8') as stream:
                prompt = stream.read(400).strip()
        except (OSError, ValueError):
            prompt = ''
        try:
            expires = float(value['due'])
            deleted = float(value.get('born', expires - KEEP_DAYS * 86400))
        except (KeyError, TypeError, ValueError):
            continue
        rows[item['id']] = dict(id=item['id'], deleted_at=deleted, expires_at=expires, bytes=size, prompt=prompt)
    for identity, size in extra.items():
        if identity in rows:
            rows[identity]['bytes'] += size
    items = sorted(rows.values(), key=lambda row: row['deleted_at'], reverse=True)
    return dict(keep_days=KEEP_DAYS, items=items, bytes=sum(row['bytes'] for row in items))


def _checked_ids(identities):
    if (not isinstance(identities, list) or len(identities) > MAX_BATCH
            or not all(isinstance(identity, str) and _ID.fullmatch(identity) for identity in identities)):
        raise ValueError('Invalid selection')
    return set(identities)


def _split_kept(trash, chosen, parts=(), **changes):
    """Move the chosen creations (and their hidden parts) of each kept batch into a record of their own with
    ``changes``; returns the new batch names and the chosen ids found. ``parts``: hidden parts that come along whichever
    creation they were deleted with, as a part can belong to two long videos. The new record is written first, so a stop in
    between leaves a creation named twice, never not at all."""
    from .monitoring import save
    tokens, found = [], []
    with _PENDING:
        batches = {}
        for path, value, item in _kept_rows(trash):
            if item['id'] in chosen or item.get('part_of') in chosen or item.get('part_of') and item['id'] in parts:
                batches.setdefault(path, (value, []))[1].append(item)
        for path, (value, items) in batches.items():
            names = {item['name'] for item in items}
            left = [item for item in value['items'] if not (isinstance(item, dict) and item.get('name') in names)]
            token = '%d-%s' % (time.time_ns(), os.urandom(3).hex())
            save(trash / (_MANIFEST + token + '.json'), dict(value, items=items, **changes))
            if left:
                save(path, dict(value, items=left))
            else:
                path.unlink()
            tokens.append(token)
            found += [item['id'] for item in items if item['id'] in chosen]
    return tokens, found


def _hand_on_parts(trash, chosen):
    """Before these creations are removed for good: a hidden part that another creation in Recently deleted is made of too
    goes over to that one, and into its record. Written there first, so a stop in between names it twice, never not at all."""
    from .comfy_chain import segment_identities
    from .monitoring import save
    with _PENDING:
        rows = list(_kept_rows(trash))
        held = [(path, item) for path, _, item in rows if item.get('part_of') in chosen and item['id'] not in chosen]
        if not held:
            return
        heirs = {part: (path, item['id']) for path, _, item in rows if not item.get('part_of') and item['id'] not in chosen
                 for part in segment_identities([item['id']])}
        records = {path: value for path, value, _ in rows}
        for old, item in held:
            if item['id'] not in heirs:
                continue
            new, owner = heirs[item['id']]
            rest = [row for row in records[new]['items'] if not (isinstance(row, dict) and row.get('name') == item['name'])]
            records[new] = dict(records[new], items=rest + [dict(item, part_of=owner)])
            save(new, records[new])
            if old != new:
                records[old] = dict(records[old], items=[row for row in records[old]['items']
                                                         if not (isinstance(row, dict) and row.get('name') == item['name'])])
                save(old, records[old])


def restore_deleted(output_directory, identities):
    """Put these creations of Recently deleted back; ids it does not hold are left out of the answer."""
    chosen = _checked_ids(identities)
    output_directory = checked_real_path(output_directory)
    restored, lost = [], []
    for trash in _trashes(_library_root(output_directory)):
        for token in _split_kept(trash, chosen)[0]:
            answer = undo_deleted(output_directory, token)
            restored += [identity for identity in answer['restored'] if identity in chosen]
            lost += [identity for identity in answer['lost'] if identity in chosen]
    return dict(restored=sorted(set(restored)), lost=sorted(set(lost) - set(restored)))


def purge_deleted(output_directory, identities):
    """Remove these creations of Recently deleted for good now."""
    chosen = _checked_ids(identities)
    output_directory = checked_real_path(output_directory)
    trashes = _trashes(_library_root(output_directory))
    if not trashes:
        return dict(removed=[], freed_bytes=0)
    for trash in trashes:
        _hand_on_parts(trash, chosen)
    found = {identity for trash in trashes for identity in _split_kept(trash, chosen, due=0)[1]}
    return dict(removed=sorted(found), freed_bytes=finish_deleted(output_directory))


def kept_runs(output_directory):
    """The run folder names Recently deleted holds: records kept elsewhere about them stay until they are removed."""
    root = _library_root(output_directory)
    with _PENDING:
        return {item['id'].split('/')[1] for trash in _trashes(root) for _, _, item in _kept_rows(trash)}


def deleted_thumbnail(output_directory, identity):
    """The JPEG thumbnail of a creation in Recently deleted: the one kept beside it, else its first frame."""
    _checked_ids([identity])
    root = Path(checked_real_path(output_directory)).resolve() / 'FreeVideo'
    with _PENDING:
        folders = [path.parent / item['name'] for trash in _trashes(root)
                   for path, _, item in _kept_rows(trash) if item['id'] == identity]
    if not folders or not _plain(folders[0]):
        raise FileNotFoundError(identity)
    video = folders[0] / 'video.mp4'
    saved = video.with_suffix('.thumbnail.jpg')
    if video.is_symlink() or saved.is_symlink():
        raise ValueError('Saved thumbnail sidecar is a symbolic link')
    if saved.is_file():
        with open(saved, 'rb') as stream:
            data = stream.read(512 * 1024 + 1)
        if data.startswith(b'\xff\xd8') and len(data) <= 512 * 1024:
            return data
    return _first_frame(video)


def _checked_tokens(tokens):
    if (not isinstance(tokens, list) or len(tokens) > MAX_EXTEND
            or not all(isinstance(name, str) and _BATCH_NAME.fullmatch(name) for name in tokens)):
        raise ValueError('Invalid selection')
    return list(dict.fromkeys(tokens))


def undo_state(output_directory, tokens):
    """What the server says about each batch: ``busy`` (folders still moving), ``ready`` with the
    seconds left to undo it, or ``gone`` (finished, restored, expired or never made)."""
    tokens = _checked_tokens(tokens)
    root = Path(checked_real_path(output_directory)).resolve() / 'FreeVideo'
    states = {}
    with _PENDING:
        for token in tokens:
            if token in _ACTIVE:
                states[token] = dict(state='busy')
                continue
            try:
                value = json.loads(_record(root, token).read_text(encoding='utf-8'))
                left = float(value['due']) - time.time() - _UNDO_GRACE
                if value.get('restore') or left <= 0:
                    raise ValueError
                states[token] = dict(state='ready', seconds=left, count=len(value['items']))
            except (FileNotFoundError, ValueError, KeyError, TypeError, AttributeError):
                states[token] = dict(state='gone')
            except OSError:
                states[token] = dict(state='busy')      # held by another program: the page asks again
    return states


def hold_deleted(output_directory, tokens, *, running):
    """Keep earlier batches of one click undoable while its next request runs (``running``), or
    give them the normal undo time again once it is over; returns ``undo_state``.

    Raises OSError when a batch's record could not be written: the caller must not go on as if it was held.
    """
    tokens = _checked_tokens(tokens)
    if not isinstance(running, bool):
        raise ValueError('Invalid selection')
    root = Path(checked_real_path(output_directory)).resolve() / 'FreeVideo'
    seconds = 120 if running else UNDO_SECONDS + _UNDO_GRACE
    failed = _hold(root, tokens, time.time() + seconds)
    states = undo_state(output_directory, tokens)
    if any(row['state'] == 'ready' for row in states.values()):
        # The request that would have ended their time may never come: check once the time is over.
        timer = threading.Timer(seconds + 1, _finish_quietly, (output_directory,))
        timer.daemon = True
        timer.start()
    if failed:
        raise OSError('Could not keep the batches')
    return states


def folder_sizes(output_directory, identities):
    """Bytes each creation's whole run folder holds, links not followed; unknown ids are left out."""
    if not isinstance(identities, list) or len(identities) > MAX_BATCH:
        raise ValueError('Invalid selection')
    root = Path(checked_real_path(output_directory)).resolve() / 'FreeVideo'
    sizes = {}
    for identity in identities:
        if not isinstance(identity, str) or not _ID.fullmatch(identity):
            continue
        folder = root / identity
        try:
            if not _plain(folder):
                continue
            sizes[identity] = _folder_bytes(folder)
        except OSError:
            continue
    return sizes


def video_folder(output_directory, identity=None):
    """The folder holding the saved videos, or one saved video's own folder when `identity` names it."""
    root = _library_root(output_directory)
    if identity is None:
        folder = root
    else:
        if not isinstance(identity, str) or not _ID.fullmatch(identity):
            raise ValueError('Invalid video identity')
        folder = root / identity
        if folder.is_symlink() or is_junction(folder):
            raise ValueError('Invalid video identity')
    if not folder.is_dir():
        if identity is None and Path(output_directory).is_dir():
            return Path(output_directory).resolve()  # nothing generated yet: show where videos will be saved
        raise FileNotFoundError(str(folder))
    return folder


def lora_folder(folders):
    """Where LoRA files go: the first of the host's LoRA folders that is there, else the first one, made."""
    paths = [Path(path) for path in folders.get_folder_paths('loras')]
    if not paths:
        raise FileNotFoundError('loras')
    found = next((path for path in paths if path.is_dir()), None)
    if found is None:
        found = paths[0]
        found.mkdir(parents=True, exist_ok=True)
    return found.resolve()


def show_folder(folder):
    """Show a folder in this computer's file manager; False when that cannot be done."""
    if windows():
        failure = []

        def show():
            try:
                os.startfile(str(folder))
            except OSError as error:
                failure.append(error)
        # The shell can block for good without a desktop session (SSH, service); never wait on it here.
        thread = threading.Thread(target=show, name='library-open-folder', daemon=True)
        thread.start()
        thread.join(2)
        return thread.is_alive() is False and not failure
    from .windows_ux import open_folder
    return open_folder(folder)


def register():
    from aiohttp import web
    from . import host
    folder_paths = host.folders()
    server = host.server()
    if server is None or getattr(server, '_freevideo_library', False):
        return
    server._freevideo_library = True
    thumbnails = asyncio.Semaphore(1)

    def making():
        queue = getattr(server, 'prompt_queue', None)
        return queue is not None and any(queue.get_current_queue())

    def release():
        from .beside_install import put_back
        from .comfy_bridge import installation_root
        try:
            put_back(installation_root())       # an earlier version that ran in between does not know them
        except Exception:
            logging.warning('FreeVideo could not look up the models installed beside the usual one.', exc_info=True)
        try:
            result = release_earlier(folder_paths.get_output_directory())
            if result and result['freed_bytes']:
                logging.info('FreeVideo freed %.1f GB of decoded frames and audio from %d earlier videos.',
                             result['freed_bytes'] / 1e9, result['videos'])
        except Exception:
            logging.warning('FreeVideo could not free the decoded files of earlier videos.', exc_info=True)
        try:
            freed = clean_interrupted(folder_paths.get_output_directory())
            if freed:
                logging.info('FreeVideo removed %.1f MB left by an interrupted share or export.', freed / 1e6)
        except Exception:
            logging.warning('FreeVideo could not remove files left by an interrupted share or export.', exc_info=True)
        try:
            # A deletion the last session did not finish: its undo time is long over.
            finish_deleted(folder_paths.get_output_directory(), everything=True)
        except Exception:
            logging.warning('FreeVideo could not finish removing deleted creations.', exc_info=True)
        try:
            # Report numbers of works an earlier version deleted without forgetting them.
            from .comfy_progress import REPORTS
            output = folder_paths.get_output_directory()
            REPORTS.forget(Path(output).resolve() / 'FreeVideo', held=kept_runs(output))
        except Exception:
            logging.warning('FreeVideo could not tidy the report index.', exc_info=True)
        try:
            result = clear_earlier_working_files(folder_paths.get_output_directory(), busy=making)
            if result and result['freed_bytes']:
                logging.info('FreeVideo freed %.1f GB that finished videos no longer need.', result['freed_bytes'] / 1e9)
            trim_working(folder_paths.get_output_directory())
            from .finished_records import tidy_quietly
            tidy_quietly(folder_paths.get_output_directory(), busy=making, pause=3)
        except Exception:
            logging.warning('FreeVideo could not free what finished videos no longer need.', exc_info=True)
    threading.Thread(target=release, name='freevideo-release-decoded', daemon=True).start()
    # On the loop the host serves on (host.background): ComfyUI's, made with its server, or the one FreeVideo's own page
    # service makes when it starts. The task waits there, then reads in a thread of its own.
    host.background(server, lambda: _read_ahead(server, folder_paths.get_output_directory),
                    done=lambda task: setattr(server, '_freevideo_library_warm', task))

    @server.routes.get('/freevideo/sampling-estimate')
    async def sampling_estimate(request):
        from .comfy_bridge import installation
        from .effort_forecast import estimate, local_records
        from .geometry import geometry
        try:
            canvas = geometry(int(request.query['width']), int(request.query['height']),
                              seconds=float(request.query['seconds']))
            from .two_pass import SCALES, plan, sampling_canvas
            canvas = sampling_canvas(canvas)[0]
            task = request.query.get('task', 't2va')
            root, machine = installation()
            device = machine.get('device_identity') if machine.get('device_backend') == 'mps' else machine.get('gpu_uuid')
            rows = await asyncio.to_thread(local_records, folder_paths.get_output_directory(), device)
            adapters = request.query.get('adapters') == '1'
            # A small canvas runs in one pass whatever the switch says. A cached
            # level is keyed "<steps>:<cache>", a two-pass upscale factor other
            # than 2 "<steps>x<factor>". Without a run of it, plain runs stand
            # in: the first-block cache is counted at full time, since the
            # planner may not keep it on this card.
            share = {'fbcache': 1.}
            # A set in use that names a model: its own count of steps, timed by the runs with its LoRA alone.
            from .accel_use import model_in_use, own_in_use
            from .chosen_model import usual_runs
            own, usual = await asyncio.to_thread(model_in_use, root), await asyncio.to_thread(usual_runs, machine)
            if usual and await asyncio.to_thread(own_in_use, root):
                usual = {}

            def one(steps, cache, enabled, factor, made_for=usual.get('made_for'), lora=usual.get('lora'), refine=3):
                sampled = plan(canvas, enabled, task, base_steps=steps, refine_steps=refine, scale=factor, made_for=made_for)
                return estimate(rows, canvas, base_steps=steps, refine_steps=refine, two_pass=sampled['enabled'], task=task,
                                adapters=adapters, step_cache=cache, cache_share=share.get(cache),
                                upscale_factor=sampled.get('scale', 2), made_for=made_for, lora=lora)

            def key(steps, cache, factor):
                return str(steps) + (':' + cache if cache else '') + ('x%g' % factor if factor != 2 else '')
            result = {name: {key(steps, cache, factor):
                             one(steps, cache, enabled, factor)
                             for steps, cache, factor in ([(8, None, factor) for factor in SCALES] if enabled else
                                                          ((8, None, 2), (12, None, 2), (16, None, 2), (20, None, 2),
                                                           (20, 'easycache-av', 2), (20, 'fbcache', 2)))}
                      for name, enabled in (('single', False), ('two_pass', True))}
            if own:
                steps, two = own['request']['base_steps'], own['request']['two_pass']
                cache = own['request']['step_cache']
                cache = None if cache == 'none' else cache
                # The key names the first pass alone, and 8 is the Light level's there: always 8 + 3.
                refine = own['request'].get('refine_steps', 3) if two and own['made_for'] is not None else 3
                result['two_pass' if two else 'single'].update({
                    key(steps, cache, factor): one(steps, cache, two, factor, own['made_for'], own['lora'] or own['request']['model'], refine)
                    for factor in (SCALES if two else (2,))})
            return web.json_response(result, headers={'Cache-Control': 'no-store'})
        except (OSError, ValueError, TypeError, KeyError):
            # Estimation is advisory; installation and generation remain usable.
            return web.json_response({}, headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/request-assets')
    async def request_assets(request):
        """What this request still needs downloaded; advisory and read-only."""
        from .comfy_bridge import installation
        from .request_assets import inspect
        query = request.query
        try:
            root, machine = installation()
            value = dict(width=int(query['width']), height=int(query['height']), seconds=float(query['seconds']),
                         task=query.get('task', 't2va'), base_steps=int(query.get('base_steps', '8')),
                         refine_steps=int(query.get('refine_steps', '3')), two_pass=query.get('two_pass', '1') == '1', any_first=query.get('any_first') == '1',
                         enhance=query.get('enhance') == '1', loras=query.getall('lora', []))
            refs = []
            for item in query.getall('ref', [])[:32]:
                kind, _, name = item.partition(':')
                silent = kind == 'video-silent'
                if (kind in ('image', 'video', 'audio') or silent) and request_paths.relative(name):
                    refs.append(dict(kind='video', path=name, sound=False) if silent else dict(kind=kind, path=name))
            if refs:
                # The generation path's own classification decides the tables (audio track in a video).
                value.update(references=refs, media_base=folder_paths.get_input_directory())
            from .accel_use import named_for
            value.update(await asyncio.to_thread(named_for, root, value, query.get('set', '')[:200]))
            names = await asyncio.to_thread(folder_paths.get_filename_list, 'loras') if value['loras'] else None
            result = await asyncio.to_thread(inspect, root, machine, value, lora_names=names)
            return web.json_response(result, headers={'Cache-Control': 'no-store'})
        except (OSError, ValueError, TypeError, KeyError):
            # Advisory: generation still reports whatever it needs.
            return web.json_response({}, headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/library')
    async def library(request):
        try:
            favorite = request.query.get('favorite')
            if favorite is not None:
                if favorite not in ('true', 'false', '1', '0'):
                    raise ValueError('Invalid favorite filter')
                favorite = favorite in ('true', '1')
            rows = await asyncio.to_thread(list_videos, folder_paths.get_output_directory(),
                                           before=request.query.get('before'),
                                           limit=int(request.query.get('limit', '24')), favorite=favorite)
            return web.json_response(rows, headers={'Cache-Control': 'no-store'})
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        except OSError as error:
            # The output folder is offline or not readable: say which, so the page can name the cause.
            return web.json_response(dict(reason=file_reason(error, write=False)), status=500)

    @server.routes.get('/freevideo/library/work')
    async def library_work(request):
        # One saved video by its id, as a page lists it: a view opened with a work that is not among the newest finds
        # it here; 404 when the library does not list it (deleted).
        try:
            row = await asyncio.to_thread(library_video, folder_paths.get_output_directory(), request.query.get('id'))
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        except OSError as error:
            return web.json_response(dict(reason=file_reason(error, write=False)), status=500)
        if row is None:
            return web.json_response(dict(error='not_found'), status=404, headers={'Cache-Control': 'no-store'})
        return web.json_response(row, headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/library/together')
    async def library_together(request):
        # The videos made together with one, however many pages of the list they lie on (videos_together).
        try:
            value = await asyncio.to_thread(videos_together, folder_paths.get_output_directory(), request.query.get('id'))
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        except OSError as error:
            return web.json_response(dict(reason=file_reason(error, write=False)), status=500)
        if value is None:
            return web.json_response(dict(error='not_found'), status=404, headers={'Cache-Control': 'no-store'})
        return web.json_response(value, headers={'Cache-Control': 'no-store'})

    def words_of(output, files, identity, versions_too, edit_too=False):
        """What a saved video says of itself (the prompt route), its files looked at once for all of it."""
        with one_video():
            text = prompt_text(output, identity)
            # The seed is optional: without it, reusing the settings fills only the prompt and the size.
            seed = prompt_seed(output, identity)
            # An exported edit is named by its edit's name (the list shows it before the prompt's beginning).
            title = prompt_title(output, identity)
            # The media list is optional too: without it, reusing the settings leaves the Media node as it is.
            try:
                media = saved_media(output, files, identity)
            except (OSError, ValueError):
                media = None
            # A prompt with its "@names" written out is not a name: the list is told what was typed.
            names = prompt_names(output, identity, text)
            if title is not None:
                names['title'] = title
            if versions_too:        # asked for the one work whose information is read, not for a list
                from .words_used import versions
                try:
                    names['versions'] = versions(output, identity)
                except (OSError, ValueError):
                    names['versions'] = {}
            if edit_too:            # asked for the one work that is to be set up once more
                names['edit'] = edit_given(output, identity)
        return text, seed, media, names

    @server.routes.get('/freevideo/library/prompt')
    async def prompt(request):
        try:
            text, seed, media, names = await asyncio.to_thread(
                words_of, folder_paths.get_output_directory(), folder_paths.get_input_directory(), request.query.get('id'),
                request.query.get('versions') == '1', request.query.get('edit') == '1')
        except (OSError, ValueError, UnicodeDecodeError):
            raise web.HTTPNotFound(text='Prompt unavailable') from None
        return web.json_response(dict(prompt=text, **({} if seed is None else {'seed': seed}), **({} if media is None else {'media': media}), **names),
                                 headers={'Cache-Control': 'no-store'})

    @server.routes.post('/freevideo/library/favorite')
    async def favorite(request):
        try:
            body = await request.json()
            if not isinstance(body, dict) or type(body.get('favorite')) is not bool:
                raise ValueError('Invalid favorite state')
            result = await asyncio.to_thread(set_favorite, folder_paths.get_output_directory(),
                                             body.get('id'), body['favorite'])
        except (ValueError, TypeError) as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        except FileNotFoundError:
            raise web.HTTPNotFound(text='Saved video unavailable') from None
        except OSError:
            # The creation is there but its favorite could not be written; another try may work.
            raise web.HTTPInternalServerError(text='Could not save the favorite') from None
        return web.json_response(result, headers={'Cache-Control': 'no-store'})

    from . import less_speech, video_models, work_tags
    from .comfy_bridge import installation_root
    work_tags.add_routes(server.routes)
    less_speech.add_routes(server.routes, folder_paths)
    video_models.add_routes(server.routes, installation_root)

    @server.routes.get('/freevideo/library/working-files')
    async def working_files(request):
        try:
            result = await asyncio.to_thread(clear_working_files, folder_paths.get_output_directory())
        except OSError:
            raise web.HTTPInternalServerError(text='The output folder cannot be accessed') from None
        return web.json_response(dict(bytes=result['bytes']), headers={'Cache-Control': 'no-store'})

    @server.routes.post('/freevideo/library/working-files/clear')
    async def clear_working(request):
        try:
            result = await asyncio.to_thread(clear_working_files, folder_paths.get_output_directory(), apply=True)
        except OSError:
            raise web.HTTPInternalServerError(text='The output folder cannot be accessed') from None
        return web.json_response(dict(freed_bytes=result['freed_bytes'], left=result['left']),
                                 headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/library/thumbnail')
    async def preview(request):
        output, identity = folder_paths.get_output_directory(), request.query.get('id')
        try:
            last = request.query.get('at') == 'last'
            if (last or request.query.get('edge') == str(LARGE_COVER)) and not request.query.get('deleted'):
                # What a shot that starts from this video begins with; or a canvas card shown large.
                async with thumbnails:
                    tag, data = await asyncio.to_thread(last_cover if last else large_cover, output, identity, known=request.headers.get('If-None-Match'))
                headers = {'Cache-Control': 'private, no-cache', 'ETag': tag}
                return web.Response(status=304, headers=headers) if data is None else web.Response(body=data, content_type='image/jpeg', headers=headers)
            if request.query.get('deleted'):
                # One in Recently deleted, from its folder in the trash.
                async with thumbnails:
                    data = await asyncio.to_thread(deleted_thumbnail, output, identity)
            else:
                # A thumbnail made before is sent at once; only making one waits for the others being made.
                data = await asyncio.to_thread(thumbnail, output, identity, cached=True)
                if data is None:
                    async with thumbnails:
                        data = await asyncio.to_thread(thumbnail, output, identity)
        except Exception:
            # The full video remains playable if its thumbnail is missing.
            raise web.HTTPNotFound(text='Thumbnail unavailable', headers={'Cache-Control': 'no-store'}) from None
        tag = '"%s"' % hashlib.sha256(data).hexdigest()[:32]
        # Checked again on every use (an unchanged one answers 304 with no body), so no browser, on this computer or
        # another, keeps showing a deleted creation's picture.
        headers = {'Cache-Control': 'private, no-cache', 'ETag': tag}
        if request.headers.get('If-None-Match') == tag:
            return web.Response(status=304, headers=headers)
        return web.Response(body=data, content_type='image/jpeg', headers=headers)

    picture_thumbnails = asyncio.Semaphore(2)

    @server.routes.get('/freevideo/library/picture-thumbnail')
    async def picture_preview(request):
        from .work_thumbnails import EDGE, LARGE, PICTURE, cached_picture, picture_thumbnail, release, trashed_thumbnail
        folder, file = folder_paths.get_input_directory(), request.query.get('file')
        # `deleted` names the batch of a picture in Recently deleted.
        batch = request.query.get('deleted')
        try:
            # `edge` asks for the larger copy (a canvas card shown large); without it, or for a deleted one, the small one.
            edge = LARGE if request.query.get('edge') == str(LARGE) else EDGE
            found = None if batch else await asyncio.to_thread(cached_picture, folder, file, edge)
            if found is None:
                async with picture_thumbnails:
                    found = await (asyncio.to_thread(trashed_thumbnail, folder, batch, file) if batch
                                   else asyncio.to_thread(picture_thumbnail, folder, file, edge))
        except Exception:
            # Asked for a picture that is gone: its small copy goes too. The grid shows the picture itself otherwise.
            leaf = file.rpartition('/')[2] if isinstance(file, str) else ''
            if PICTURE.fullmatch(leaf) and file == 'freevideo-image/' + leaf:
                await asyncio.to_thread(lambda: os.path.lexists(Path(folder) / 'freevideo-image' / leaf) or release('image:' + leaf, folder))
            raise web.HTTPNotFound(text='Thumbnail unavailable', headers={'Cache-Control': 'no-store'}) from None
        data, tag, size = found
        # Checked again on every use, as a video's thumbnail is: a deleted picture's small copy stays in no browser.
        headers = {'Cache-Control': 'private, no-cache', 'ETag': tag}
        if size:
            # The picture's own size, for the library's labels, without loading the picture.
            headers.update({'X-Picture-Width': str(size[0]), 'X-Picture-Height': str(size[1])})
        if request.headers.get('If-None-Match') == tag:
            return web.Response(status=304, headers=headers)
        return web.Response(body=data, content_type='image/webp', headers=headers)

    @server.routes.post('/freevideo/library/open-folder')
    async def open_folder(request):
        # It opens a window on the computer running FreeVideo, so only that computer may ask: the LAN access proxy
        # forwards other devices' requests from this computer too, and from_this_machine tells them apart.
        # The custom header keeps other websites from posting to it without the browser's pre-check.
        from .comfy_monitor import from_this_machine
        if not from_this_machine(request) or request.headers.get('X-FreeVideo-Library') != '1':
            raise web.HTTPForbidden(text='Open the folder on the computer that runs FreeVideo')
        body = {}
        try:
            sent = await request.json()
            body = sent if isinstance(sent, dict) else body
            # A folder is asked for by its name here, never by a path.
            if body.get('folder') is None:
                folder = await asyncio.to_thread(video_folder, folder_paths.get_output_directory(), body.get('id'))
            elif body['folder'] == 'loras':
                folder = await asyncio.to_thread(lora_folder, folder_paths)
            else:
                raise ValueError('Invalid folder')
        except (ValueError, TypeError) as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        except OSError:
            raise web.HTTPNotFound(text='Saved video unavailable' if body.get('folder') is None else 'Folder unavailable') from None
        opened = await asyncio.to_thread(show_folder, folder)
        return web.json_response(dict(opened=True) if opened else dict(opened=False, folder=str(folder)),
                                 headers={'Cache-Control': 'no-store'})

    @server.routes.post('/freevideo/library/delete')
    async def delete(request):
        try:
            body = await request.json()
            result = await asyncio.to_thread(delete_video, folder_paths.get_output_directory(),
                                             body.get('id') if isinstance(body, dict) else None,
                                             queue=getattr(server, 'prompt_queue', None))
        except DeleteRefused as error:
            return web.json_response(dict(deleted=False, reason=error.reason, kept=error.kept[:20],
                                          **({'edits': error.edits[:20]} if error.edits else {})), status=409)
        except FileNotFoundError:
            raise web.HTTPNotFound(text='Saved video unavailable') from None
        except OSError as error:
            # Still there but could not be removed: another program holds it, or the folder is protected.
            return web.json_response(dict(deleted=False, reason=file_reason(error, write=True)), status=500)
        except (ValueError, TypeError):
            raise web.HTTPNotFound(text='Saved video unavailable') from None
        return web.json_response(dict(result, deleted=True))

    @server.routes.post('/freevideo/library/delete-batch')
    async def delete_batch(request):
        try:
            body = await request.json()
            result = await asyncio.to_thread(delete_videos, folder_paths.get_output_directory(),
                                             body.get('ids') if isinstance(body, dict) else None,
                                             queue=getattr(server, 'prompt_queue', None),
                                             batch=body.get('batch') if isinstance(body, dict) else None,
                                             extend=body.get('extend') or () if isinstance(body, dict) else (),
                                             keep=isinstance(body, dict) and body.get('keep') is True)
        except (DeleteRefused, ValueError, TypeError):
            raise web.HTTPBadRequest(text='Invalid selection') from None
        except OSError as error:
            return web.json_response(dict(reason=file_reason(error, write=True)), status=500)
        return web.json_response(result)

    @server.routes.post('/freevideo/library/undo')
    async def undo(request):
        try:
            body = await request.json()
            result = await asyncio.to_thread(undo_deleted, folder_paths.get_output_directory(),
                                             body.get('batch') if isinstance(body, dict) else None)
        except UndoBusy:
            return web.json_response(dict(restored=[], lost=[], busy=True), status=409)
        except (OSError, ValueError, TypeError):
            return web.json_response(dict(restored=[], lost=[], expired=True), status=410)
        return web.json_response(result)

    @server.routes.get('/freevideo/library/deleted')
    async def recently_deleted(request):
        try:
            result = await asyncio.to_thread(list_deleted, folder_paths.get_output_directory())
        except OSError as error:
            return web.json_response(dict(reason=file_reason(error, write=False)), status=500, headers={'Cache-Control': 'no-store'})
        return web.json_response(result, headers={'Cache-Control': 'no-store'})

    async def change_deleted(request, change):
        try:
            body = await request.json()
            result = await asyncio.to_thread(change, folder_paths.get_output_directory(),
                                             body.get('ids') if isinstance(body, dict) else None)
        except (ValueError, TypeError):
            raise web.HTTPBadRequest(text='Invalid selection') from None
        except OSError as error:
            return web.json_response(dict(reason=file_reason(error, write=True)), status=500)
        return web.json_response(result)

    @server.routes.post('/freevideo/library/restore')
    async def restore(request):
        return await change_deleted(request, restore_deleted)

    @server.routes.post('/freevideo/library/purge')
    async def purge(request):
        return await change_deleted(request, purge_deleted)

    @server.routes.post('/freevideo/library/undo-state')
    async def undo_status(request):
        try:
            body = await request.json()
            result = await asyncio.to_thread(undo_state, folder_paths.get_output_directory(),
                                             body.get('batches') if isinstance(body, dict) else None)
        except (OSError, ValueError, TypeError):
            raise web.HTTPBadRequest(text='Invalid selection') from None
        return web.json_response(dict(batches=result), headers={'Cache-Control': 'no-store'})

    @server.routes.post('/freevideo/library/hold')
    async def hold(request):
        try:
            body = await request.json()
            result = await asyncio.to_thread(hold_deleted, folder_paths.get_output_directory(),
                                             body.get('batches') if isinstance(body, dict) else None,
                                             running=body.get('running', False) if isinstance(body, dict) else None)
        except (OSError, ValueError, TypeError):
            raise web.HTTPBadRequest(text='Invalid selection') from None
        return web.json_response(dict(batches=result), headers={'Cache-Control': 'no-store'})

    @server.routes.post('/freevideo/library/sizes')
    async def sizes(request):
        try:
            body = await request.json()
            result = await asyncio.to_thread(folder_sizes, folder_paths.get_output_directory(),
                                             body.get('ids') if isinstance(body, dict) else None)
        except (OSError, ValueError, TypeError):
            raise web.HTTPBadRequest(text='Invalid selection') from None
        return web.json_response(dict(sizes=result), headers={'Cache-Control': 'no-store'})

    @server.routes.post('/freevideo/library/download-zip')
    async def download_zip(request):
        # One zip of several works. The page posts a form (so the browser streams the answer straight to disk) with
        # the choice in its ``payload`` field; a JSON body is read the same way.
        try:
            if request.content_type == 'application/json':
                body = await request.json()
            else:
                body = json.loads((await request.post()).get('payload'))
            if not isinstance(body, dict):
                raise ValueError('Invalid selection')
            output, source = folder_paths.get_output_directory(), folder_paths.get_input_directory()
            plan, left = await asyncio.to_thread(zip_plan, output, source, body.get('items'))
        except (OSError, ValueError, TypeError):
            raise web.HTTPBadRequest(text='Invalid selection') from None
        if not plan:
            raise web.HTTPNotFound(text='Saved works unavailable')
        if body.get('check') is True:
            # What the page asks before posting the form: the answer to a form lands in a hidden frame, where an error
            # would be seen by no one.
            answer = dict(ready=len(plan), skipped=len(left))
            if body.get('settings') is True:
                def carried():
                    return [row for kind, key, _ in plan if kind == 'video' and (row := download_settings(output, key)) is not None]
                rows = await asyncio.to_thread(carried)
                answer.update(carry=len(rows), no_prompt=sum(not row['prompt'] and row['settings'] for row in rows),
                              no_settings=sum(not row['settings'] for row in rows))
            return web.json_response(answer, headers={'Cache-Control': 'no-store'})
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        response = web.StreamResponse(headers={'Content-Type': 'application/zip', 'Cache-Control': 'private, no-store',
                                               'Content-Disposition': 'attachment; filename="FreeVideo_%s.zip"' % stamp,
                                               'X-FreeVideo-Skipped': str(len(left))})
        copies = []
        pieces = zip_stream(output, source, plan, left, workflow=body.get('workflow') is True, settings=body.get('settings') is True, copies=copies)
        try:
            await response.prepare(request)
            while True:
                chunk = await asyncio.to_thread(next, pieces, None)
                if chunk is None:
                    break
                if chunk:
                    await response.write(chunk)
            await response.write_eof()
        finally:
            # Also when the browser cancelled: the copies without the prompt and workflow are deleted.
            for _ in range(600):
                try:
                    await asyncio.to_thread(pieces.close)
                    break
                except ValueError:  # still reading its last piece in another thread
                    await asyncio.sleep(0.1)
            else:
                logging.warning('FreeVideo is still preparing a video for a cancelled zip download; its copy is removed when done.')
            for copy in copies:
                try:
                    await asyncio.to_thread(copy.unlink, missing_ok=True)
                except OSError:
                    pass  # Still open (Windows): the generator removes it itself once it returns.
        return response

    @server.routes.get('/freevideo/library/download')
    async def download(request):
        headers = {'Content-Type': 'video/mp4', 'Cache-Control': 'private, no-store'}
        if request.method == 'HEAD':
            # Whether the video can be read; nothing is copied for the check.
            try:
                path = await asyncio.to_thread(_video, folder_paths.get_output_directory(), request.query.get('id'))
                await asyncio.to_thread(_report, path)
                if not path.stat().st_size:
                    raise ValueError('Video is empty')
            except (OSError, ValueError, TypeError):
                raise web.HTTPNotFound(text='Saved video unavailable') from None
            return web.Response(headers=headers)
        try:
            path, name, copy = await asyncio.to_thread(video_download, folder_paths.get_output_directory(),
                                                       request.query.get('id'), workflow=request.query.get('workflow') == '1',
                                                       settings=request.query.get('settings') == '1')
        except (OSError, ValueError, TypeError):
            raise web.HTTPNotFound(text='Saved video unavailable') from None
        # ``named=0``: the page names the file itself (a canvas card's title), so no name is sent that would replace it.
        headers['Content-Disposition'] = 'attachment' if request.query.get('named') == '0' else 'attachment; filename="%s"' % name
        if copy is None:
            return web.FileResponse(path, headers=headers)
        return await send_copy(request, copy, headers)

    async def send_copy(request, copy, headers):
        # A download's copy is sent once and deleted, whether or not the download finished.
        response = web.StreamResponse(headers=dict(headers, **{'Content-Length': str(copy.stat().st_size)}))
        try:
            await response.prepare(request)
            with open(copy, 'rb') as stream:
                while True:
                    chunk = await asyncio.to_thread(stream.read, 1024 * 1024)
                    if not chunk:
                        break
                    await response.write(chunk)
            await response.write_eof()
        finally:
            await asyncio.to_thread(copy.unlink, missing_ok=True)
        return response

    @server.routes.get('/freevideo/library/picture-download')
    async def download_picture(request):
        source, file = folder_paths.get_input_directory(), request.query.get('file')
        head = request.method == 'HEAD'
        try:
            if head:
                # Whether the picture can be read; nothing is copied for the check.
                path = await asyncio.to_thread(_picture, source, file)
                with open(path, 'rb'):
                    pass
                name, copy = path.name, None
            else:
                path, name, copy = await asyncio.to_thread(picture_download, source, file)
        except (OSError, ValueError, TypeError):
            raise web.HTTPNotFound(text='Saved picture unavailable') from None
        headers = {'Content-Type': 'image/png' if name.endswith('.png') else 'image/jpeg',
                   'Cache-Control': 'private, no-store',
                   # Without a name of its own, for a page that saves under one it shows (a link's name loses to this one).
                   'Content-Disposition': 'attachment' if request.query.get('named') == '0' else 'attachment; filename="%s"' % name}
        if head:
            return web.Response(headers=headers)
        if copy is not None:
            return await send_copy(request, copy, headers)
        return web.FileResponse(path, headers=dict(headers, **{'Content-Length': str(path.stat().st_size)}))
