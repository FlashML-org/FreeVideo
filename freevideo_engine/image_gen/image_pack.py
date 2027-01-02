"""Optional, hash-pinned image weights under <model_root>/image_gen/.

Downloads use the engine's source ranking, proxy policy and resumable transfers.
Status reads verification stamps without hashing gigabytes on the caller's thread;
a full-size file whose stamp no longer matches (a hard link raised its change time,
the folder moved) is hashed once in the background and re-stamped. Repair hashes
every file and retains mismatches; removal touches only unchanged files we created.
Installer.start('install', background=True) yields to the existing engine lease
or an optional busy callback. The CLI writes atomic, read-only status snapshots.
"""
from collections import deque
from copy import deepcopy
from contextlib import ExitStack, contextmanager
import errno
import json
import logging
import os
import platform
from pathlib import Path, PurePosixPath
import re
import signal
import stat
import sys
import tempfile
import threading
import time
import traceback
import uuid
from urllib.parse import urlsplit

from .. import disk_space, download_parts, model_repair, network, provision, shared_file
from ..keep_awake import awake_for
from ..locking import runtime_lock, windows_open_error
from ..file_ops import in_use
from ..monitoring import save
from ..failure_details import (DISK_DROPS, Redactor, disk_code, error_name, image_pack_busy_lock, image_pack_error_code, image_pack_write_details,
                               redacted_launcher_error)

H3_TIERS = ('int8',)
MOSS_GROUP = 'moss-image'
MOSS_ONLY_COMPONENTS = ('transformer', 'tokenizer', 'scheduler', 'license')
H3_GROUPS = ('h3-image-core', 'h3-text-encoder') + tuple('h3-image-dit-' + tier for tier in H3_TIERS)
LEDGER = 'download-verified.json'
OWNERSHIP = 'owned-files.json'
# A swap of a shared file in progress: the kept original's name and identity, written before the first rename.
SWAPS = 'logs/model-swaps.json'
RESERVE = 256 * 2**20
FAMILY = 'image-models'
BACKGROUND_RESERVE = 2 * 2**30
GENERATION_POLL_SECONDS = .25
GENERATION_RESUME_SECONDS = 10.
# A background download whose lease is refused by a setup, update or cleanup waits for it instead of failing.
SETUP_WAIT_SECONDS = 1800.
SETUP_POLL_SECONDS = 1.
SETUP_LOCKS = ('setup.lock',)
# Asking ComfyUI whether it is busy can take seconds (a closed port on Windows
# refuses only after about 2 s), and hashing checks once per 4 MiB block. Ask at
# most every 2 s, and a slow answer waits four times its own cost before the next.
GENERATION_PROBE_SECONDS = 2.
GENERATION_PROBE_COST_FACTOR = 4
SPEED_WINDOW_SECONDS = 10.
STATUS_INTERVAL_SECONDS = .25
DROP_WAITS = 3, 5, 10       # seconds before each new try after the disk dropped out (DISK_DROPS)
DROP_PROGRESS_BYTES = 64 * 2**20    # this much more of the file since the last drop: the tries are counted anew
OFFLINE_TRANSFER_REASONS = frozenset(('curl-5', 'curl-6', 'curl-7'))


class PackError(Exception):
    def __init__(self, reason, **details):
        super().__init__(reason)
        self.reason = reason
        self.details = details


@contextmanager
def _step(name):
    """Names the step a write failed in: an OSError raised inside keeps the innermost step (failure_details
    image_pack_write_details reads it for the card and the report line)."""
    try:
        yield
    except OSError as error:
        if getattr(error, 'pack_step', None) is None:
            error.pack_step = name
        raise


class _LeaseWait:
    """What an Installer's task does while another task holds a lease it needs: say so, sleep one poll, and stop at once
    on a cancel. The words are those of a download waiting for an installation, update or cleanup (it resumes by
    itself, no "continue now"): the holders it waits for are those and the same pack's task in another FreeVideo
    window. waiting_for names which ('pack' or 'setup') for the failure report."""
    def __init__(self, installer, stop):
        self.installer, self.stop = installer, stop

    def wait(self, error=None):
        name = Path(getattr(error, 'busy_lock_path', '') or '').name
        self.installer._set(state='paused_for_generation', reason='busy_setup',
                            waiting_for='pack' if name == 'pack.lock' else 'setup')
        if self.stop.wait(SETUP_POLL_SECONDS):
            raise InterruptedError('cancelled')

    def resumed(self):
        self.installer._set(state='running', reason=None, waiting_for=None)


class _GenerationPause(Exception):
    """Unwind the transfer so curl is stopped before waiting for generation."""


class _Background:
    def __init__(self, installer, stop):
        self.installer, self.stop = installer, stop
        self.resume_at = None
        self.paused = False
        self.probed_at, self.probe_gap, self.busy_seen = None, 0., False
        self.reason = None

    def generating(self):
        """Why the download waits, or None. Only real work waits it: a video this process runs (generation_busy),
        or a holder of engine.lock that is not known to be idle. This process's own image worker that only keeps or
        warms its model (lease_idle) holds the lock without using the card for a picture, so the download goes on.
        After the user asks to continue (resume_anyway), nothing waits it."""
        if self.installer.resume_anyway.is_set():
            return None
        if self.installer.generation_busy:
            if self.probed_at is None or time.monotonic() - self.probed_at >= self.probe_gap:
                began = time.monotonic()
                self.busy_seen = bool(self.installer.generation_busy())
                self.probed_at = time.monotonic()
                self.probe_gap = max(GENERATION_PROBE_SECONDS,
                                     GENERATION_PROBE_COST_FACTOR * (self.probed_at - began))
            if self.busy_seen:
                return 'busy_video'
        # Probe the existing lease exclusively, without borrowing an inherited
        # descriptor. This also detects shared device work. Release immediately:
        # downloads never hold engine.lock or delay a generation acquiring it.
        path = (Path(self.installer.engine_root) / 'engine.lock'
                if self.installer.engine_root is not None else None)
        try:
            with runtime_lock(path, inherit=False):
                return None
        except BlockingIOError:
            holder = self.installer.lease_holder() if self.installer.lease_holder else None
            if holder == 'idle':
                return None
            return 'busy_picture' if holder == 'picture' else 'busy_engine'

    def wait_for_setup(self):
        """Sleep one poll while a setup, update or cleanup holds the lease; a cancel ends the wait at once."""
        self.installer._set(state='paused_for_generation', reason='busy_setup')
        if self.stop.wait(SETUP_POLL_SECONDS):
            raise InterruptedError('cancelled')

    def check(self):
        if self.stop.is_set():
            raise InterruptedError('cancelled')
        reason = self.generating()
        if reason:
            self.paused, self.reason = True, reason
            self.resume_at = None
            raise _GenerationPause()

    def wait(self):
        while True:
            try:
                self.check()
            except _GenerationPause:
                pass
            else:
                if self.paused and self.resume_at is None:
                    self.resume_at = time.monotonic() + GENERATION_RESUME_SECONDS
                if not self.paused or time.monotonic() >= self.resume_at or self.installer.resume_anyway.is_set():
                    self.resume_at = None
                    self.paused = False
                    self.installer._set(state='running', reason=None)
                    return
            # Reached only after the active transfer has been reaped, or at an
            # in-process checkpoint, so paused really means no active download.
            self.installer._set(state='paused_for_generation', reason=self.reason or 'busy_engine')
            self.stop.wait(GENERATION_POLL_SECONDS)


# The catalog's text last found valid: the page's info reads the catalog about fifteen times, and checking it each
# time took most of that answer. A catalog that changed on disk is checked again.
_CHECKED_CATALOG = None


def catalog():
    global _CHECKED_CATALOG
    try:
        text = Path(__file__).with_name('image_models.json').read_text(encoding='utf-8')
        spec = json.loads(text)
    except (OSError, ValueError) as error:
        raise PackError('invalid_catalog') from error
    if text != _CHECKED_CATALOG:
        validate_catalog(spec)
        _CHECKED_CATALOG = text
    return spec


def _relative(name):
    if (not isinstance(name, str) or not name or '\\' in name or ':' in name
            or name.startswith('/') or any(p in ('', '.', '..') for p in name.split('/'))):
        raise PackError('invalid_catalog')
    return PurePosixPath(name)


def validate_catalog(spec):
    try:
        if (spec['format'] != 1 or spec['family'] != 'image' or not spec['model_id']
                or not isinstance(spec['repo'], str) or not spec['repo']
                or not isinstance(spec['revision'], str) or not spec['revision']):
            raise PackError('invalid_catalog')
        image_rows = spec['groups']['image']
        # A group of its own holds only its own component; the image group holds neither.
        own = {group: spec['groups'].get(group, []) for group in ('segment', 'music', 'stems')}
        h3 = {group: spec['groups'].get(group, []) for group in H3_GROUPS}
        moss = spec['groups'].get(MOSS_GROUP, [])
        found = image_rows + [row for found in own.values() for row in found] + [row for found in h3.values() for row in found] + moss
        if (not image_rows or len({r['file'] for r in found}) != len(found) or set(spec['groups']) - {'image', *own, *h3, MOSS_GROUP}
                or any(row['component'] in own for row in image_rows)
                or any(row['component'] != group for group, found in own.items() for row in found)
                or any(row['component'] in MOSS_ONLY_COMPONENTS for row in found if row not in moss)):
            raise PackError('invalid_catalog')
        for row in found:
            _relative(row['file'])
            if (type(row['bytes']) is not int or row['bytes'] <= 0
                    or not re.fullmatch('[0-9a-f]{64}', row['sha256'])
                    or row['component'] not in ('dit', 'text_encoder', 'vae', 'text_encoder_config', 'processor', 'config', 'segment', 'music', 'stems',
                                            *MOSS_ONLY_COMPONENTS)
                    or row.get('shared', 'video-encoder') != 'video-encoder'):
                raise PackError('invalid_catalog')
            replaces = row.get('replaces')
            if replaces is not None and (not isinstance(replaces, dict) or type(replaces.get('bytes')) is not int
                                         or not re.fullmatch('[0-9a-f]{64}', replaces.get('sha256') or '')
                                         or _relative(replaces.get('file')) is None or replaces['file'] in {r['file'] for r in found}):
                raise PackError('invalid_catalog')
            ids = [s['id'] for s in row['sources']]
            required = {'official', 'modelscope'}
            if (len(set(ids)) != len(ids) or not required <= set(ids)
                    or not set(ids) <= {'official', 'modelscope', 'hf-mirror'}):
                raise PackError('invalid_catalog')
            for source in row['sources']:
                url = urlsplit(source['url'])
                if url.scheme not in ('https', 'http') or not url.netloc or url.username or url.password:
                    raise PackError('invalid_catalog')
    except (KeyError, TypeError, ValueError) as error:
        raise PackError('invalid_catalog') from error


def group_names(group):
    """'h3-image:<tier>' is the files one machine needs: shared setup, text encoder and that tier's DiT."""
    if isinstance(group, str) and group.startswith('h3-image:'):
        tier = group.split(':', 1)[1]
        if tier not in H3_TIERS:
            raise PackError('invalid_catalog')
        return ['h3-image-core', 'h3-text-encoder', 'h3-image-dit-' + tier]
    return [group]


def default_tier(vram_gib=None):
    """The H3 Image weights for every machine: one file for all GPUs, int8 convrot until the final choice."""
    return 'int8'


# The image models a first installation can choose from, one of them: its choice, the files and the name shown.
FIRST_CHOICES = {'h3': 'MiniMax H3 Image', 'qwen': 'Qwen-Image 2.1'}


def first_group(choice):
    return 'image' if choice == 'qwen' else 'h3-image:' + default_tier()


def first_choice(group):
    """The choice behind the image_group that setup recorded; H3 for installations from before there was a choice."""
    return 'qwen' if group == 'image' else 'h3'


def rows(spec=None, *, group='image'):
    if spec is None:
        spec = catalog()                    # checked there
    else:
        validate_catalog(spec)
    groups = spec['groups'].values() if group is None else [spec['groups'][name] for name in group_names(group)]
    return [dict(row, family='image', model_id=row.get('model_id', spec['model_id']),
                 repo=row.get('repo', spec['repo']), revision=row.get('revision', spec['revision']))
            for found in groups for row in found]


def base(root=None):
    if root is None:
        from ..paths import installed_model_root
        root = installed_model_root()
    return Path(root).expanduser().absolute() / 'image_gen'


class _Folders(threading.local):
    plain = None        # folders found to be no link while status() looks through one pack on this thread; None outside it


_FOLDERS = _Folders()


def _linked_folder(path):
    """_linked of a folder above a file: one that holds many files is looked at once for all of them (status)."""
    if _FOLDERS.plain is None:
        return _linked(path)
    if path in _FOLDERS.plain:
        return False
    found = _linked(path)
    if not found:
        _FOLDERS.plain.add(path)
    return found


def _linked(path):
    """A symbolic link, or a Windows directory junction (which is_symlink() does not count)."""
    if path.is_symlink():
        return True
    junction = getattr(path, 'is_junction', None)
    return bool(junction and junction())


LINK_REASONS = 'broken_link', 'link_mismatch', 'unsafe_path'


def seen_link(link):
    """What stands behind a link now: to tell later whether the person has put something else there."""
    try:
        found = os.stat(link)
    except OSError:
        return None
    return [found.st_size, found.st_mtime_ns]


def _own_link(root, path):
    """Whether a link belongs to the image model alone: its folder, or something in it. A link above that, or the one of the
    text encoder's folder, leads to the video models too."""
    return Path(os.path.abspath(path)).is_relative_to(base(os.path.abspath(root)))


def remove_link(root, state):
    """The link the last download stopped at, taken away as the person asks for the download again: the link only, never what
    it points to. Only one that is still a link, and never one the video models are reached by."""
    link = state.get('link') if state.get('state') == 'failed' and state.get('reason') in LINK_REASONS else None
    if not link:
        return False
    path = Path(os.path.abspath(link))
    # A single file of the text encoder that is the wrong one is replaced by the right one: nothing else is reached by its link.
    single = state['reason'] == 'link_mismatch' and path.is_relative_to(os.path.abspath(root)) and os.path.isfile(path)
    if not (single or _own_link(root, path)) or not _linked(path):
        return False
    # Looked at again first: a drive connected since, or another file put behind the link, keeps it.
    if state['reason'] == 'broken_link' and os.path.exists(path):
        return False
    if state['reason'] == 'link_mismatch' and seen_link(path) != state.get('link_seen'):
        return False
    try:
        if path.is_symlink():
            path.unlink()
        else:
            os.rmdir(path)              # a Windows junction: the directory entry, not what is behind it
    except OSError as error:
        logging.warning('[FreeVideo] An image model link could not be removed: %s', type(error).__name__)
        return False
    return True


def _follow(path):
    """A link people use to keep the models on another drive must lead somewhere that exists."""
    try:
        path.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        logging.warning('[FreeVideo] An image model link leads nowhere: %s', redacted_launcher_error(str(path)))
        raise PackError('broken_link', link=str(path)) from error


def _reach(place):
    """A folder the files go into, or one above it, may be a link that leads nowhere (_follow says so): making the folder
    there would only fail as "already there". One that can be opened is never looked at further, and where looking itself is
    refused (a folder above that is shut, a network drive that dropped out) nothing is said here: the step that makes the
    folder gets the same answer and has the words for it."""
    if os.path.isdir(place):
        return
    place = Path(os.path.abspath(place))
    for folder in (*reversed(place.parents), place):
        try:
            if not _linked(folder):
                continue
            folder.resolve(strict=True)
        except (OSError, RuntimeError) as error:
            # Nothing there, or a link that leads round to itself (said in another way by each system and Python).
            if isinstance(error, (FileNotFoundError, NotADirectoryError, RuntimeError)) or error.errno == errno.ELOOP or getattr(error, 'winerror', None) == 1921:
                _follow(folder)
            return


def _path(folder, name, *, kind='record'):
    """Where `name` lives in the pack. People keep models on another drive with a link, so the pack folder, its
    subfolders and the weights ('weight') may be links that lead to something that exists. A file FreeVideo writes
    itself is never a link: a partial or source record ('beside') sits in its weight's folder wherever that is, and
    any other record (receipts, ownership, the lock, logs, the notice) stays inside the pack folder itself.
    Names never leave the pack: _relative refuses absolute paths and '..'."""
    relative = _relative(name)
    path = folder
    if _linked_folder(path):
        _follow(path)
    for index, part in enumerate(relative.parts):
        path /= part
        last = index == len(relative.parts) - 1
        if not (_linked if last else _linked_folder)(path):
            continue
        if last and kind != 'weight':
            logging.warning('[FreeVideo] An image model record file is a link: %s', redacted_launcher_error(str(path)))
            raise PackError('unsafe_path', link=str(path))
        _follow(path)
    if kind == 'record' and len(relative.parts) > 1:
        try:
            inside = path.parent.resolve().is_relative_to(folder.resolve())
        except (OSError, RuntimeError):
            inside = False
        if not inside:
            logging.warning('[FreeVideo] An image model record folder leads outside the pack: %s', redacted_launcher_error(str(path)))
            raise PackError('unsafe_path', link=str(path.parent))
    return path


def shared_root(root=None):
    """Where setup puts the video text encoder (<encoder_dir>/text_encoders/...), which H3 Image uses as is.

    The folder setup recorded wins, also when the caller names the model folder (almost every caller does): an
    encoder folder chosen apart from the model folder is only in machine.json. The record counts for the model
    folder it was written for; any other model folder keeps the encoder folder beside it. Without a named folder an
    explicit FREEVIDEO_MODEL_ROOT decides (the portable build sets it for its own process, so with a named folder
    the record is judged by the folder alone)."""
    from ..paths import data_root, installed_model_root
    try:
        machine = json.loads((data_root() / 'machine.json').read_text(encoding='utf-8'))
        saved = machine['encoder_model_root']
        if isinstance(saved, str) and saved:
            if root is None and not os.environ.get('FREEVIDEO_MODEL_ROOT'):
                return Path(saved).expanduser()
            if root is not None and _same_folder(machine.get('model_root'), root):
                return Path(saved).expanduser()
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if root is None:
        root = installed_model_root()
    return Path(root).expanduser().absolute().parent / 'encoder'


def _same_disk(first, second):
    try:
        return os.stat(disk_space.existing(first)).st_dev == os.stat(disk_space.existing(second)).st_dev
    except OSError:
        return True


def _same_folder(first, second):
    # Compared as text after normalising (case and slash direction on Windows), not with samefile: the recorded model
    # folder may sit on a drive that is not mounted right now, and samefile raises for a folder that is not there.
    try:
        return os.path.normcase(os.path.abspath(Path(first).expanduser())) == os.path.normcase(os.path.abspath(Path(second).expanduser()))
    except (TypeError, ValueError, OSError):
        return False


def target(row, root=None):
    if row.get('shared'):
        return shared_root(root) / _relative(row['file'])
    return _path(base(root), row['file'], kind='weight')


def _side(folder, row, root, suffix):
    """A partial or source record sits next to its file, also for a file outside the pack folder."""
    if row.get('shared'):
        return Path(str(target(row, root)) + suffix)
    return _path(folder, row['file'] + suffix, kind='beside')


def _read(folder, name, tries=shared_file.TRIES):
    try:
        value = json.loads(shared_file.read_text(_path(folder, name), tries=tries))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _moved_stamp(ledger, path, row):
    """Adopt the stamp of the same file recorded under another installation directory.

    Stamps are keyed by absolute path and carry inode, device and change time, all of which a move,
    a hard link or a copy that keeps modification times changes. A file at a new place whose size,
    modification time and expected hash equal a verification stamp recorded for the same
    relative name is the same file: it is stamped again here instead of being hashed again. Any
    difference in size or modification time still means a full check.
    """
    name = str(path)
    try:
        if not path.is_file():
            return False
        info = path.stat()
        if info.st_size != row['bytes'] or info.st_mtime_ns >= time.time_ns() - 10**9:
            return False
        suffix = '/' + row['file']
        for key, prior in ledger.items():
            if (key != name and isinstance(prior, dict) and key.replace('\\', '/').endswith(suffix)
                    and prior.get('bytes') == row['bytes'] and prior.get('mtime_ns') == info.st_mtime_ns
                    and prior.get('sha256') == row.get('sha256')):
                ledger[name] = dict(provision.file_identity(path, row), method='relocated_unchanged_file')
                return True
    except OSError:
        pass
    return False


def _intact(path, row, ledger):
    try:
        prior = ledger.get(str(path), {})
        # The device's number alone is no change: an external disk gets another one each time it is connected.
        return path.is_file() and path.stat().st_size == row['bytes'] and isinstance(prior, dict) and all(
            prior.get(k) == v for k, v in provision.file_identity(path, row).items() if k != 'device')
    except OSError:
        return False


def _legacy(row, root, ledger):
    """Whether the file `row` replaces is there at its size and as it was checked (the stamp of its own path)."""
    old = row.get('replaces')
    if not old:
        return False
    try:
        return _intact(_path(base(root), old['file'], kind='weight'), old, ledger)
    except (PackError, OSError):
        return False


def _extract_replaced(root, engine_root, group, check):
    """Make each new file of the pack that an installed older file holds from that file, on this computer, instead of
    downloading it: checked against the catalog's SHA-256, written beside and renamed in, and the older file removed
    only where this installation owns it (storage.release_owned). A result that does not check, or no room, leaves
    everything as it was and the new file comes by download."""
    from .. import music_detok
    for row in rows(group=group):
        old = row.get('replaces')
        if not old or not row['file'].endswith(music_detok.SUFFIX):
            continue
        check()
        try:
            path, source = target(row, root), _path(base(root), old['file'], kind='weight')
            if path.is_file() or not source.is_file() or source.stat().st_size != old['bytes']:
                continue
            if disk_space.free_bytes(path.parent) < row['bytes'] + RESERVE:
                continue
            from ..paths import install_root, installed_model_root
            owner, models = (Path(engine_root) if engine_root else install_root()), (Path(root) if root else installed_model_root())
            from ..storage import release_owned
            music_detok.upgrade(source.parent, source.name, row['sha256'],
                                remove_source=lambda gone: release_owned(owner, models, gone))
        except (PackError, OSError, ValueError):
            continue


def _owned_intact(path, stamp):
    """Whether the file at path is still the one noted as ours. Its change time may differ: it moves when another name of the
    same file goes (the user's own copy a weight was linked from). A file put in its place has another file number, one
    written over another modification time or size. Without a file number nothing may differ."""
    if not path.is_file() or not isinstance(stamp, dict):
        return False
    now = provision.file_identity(path, stamp)
    # On Windows ctime_ns is the time the file was created, which stays.
    loose = ('change_time_ns' if 'change_time_ns' in now else 'ctime_ns',) if now['inode'] else ()
    return all(stamp.get(k) == v for k, v in now.items() if k not in loose)


def _begun_by_us(path, row):
    """Whether what an unfinished download left of this row's file (`path`: its .partial or the record beside that) is ours
    though it was never noted, or noted at another size: a computer that went off, or a process that was ended, stops a
    download before it is. The record names the file's own checksum, and only FreeVideo's download writes one."""
    if row is None or row.get('shared') or not path.is_file():
        return False
    record = path if path.name.endswith('.partial.source.json') else path.with_name(path.name + '.source.json')
    expected = row.get('sha256') or row.get('git_blob')
    try:
        if not expected or _linked(record) or record.stat().st_size > 4096:
            return False
        value = json.loads(record.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return isinstance(value, dict) and value.get('expected') == expected


# The notice written next to the weights. The text lives here; licenses/NOTICE.txt carries the same words
# for people reading the source and is never needed at run time.
NOTICE_TEXT = (b'Qwen is licensed under the Qwen RESEARCH LICENSE AGREEMENT, Copyright (c) 2026 Hangzhou Tongyi '
               b'Laboratory Technology Co., Ltd. All Rights Reserved.\n')
SEGMENT_NOTICE_TEXT = (b'SAM 2.1 Hiera small, Copyright (c) Meta Platforms, Inc. and affiliates.\n'
                       b'Licensed under Apache-2.0; see freevideo_engine/licenses/SAM2-Apache-2.0.txt.\n'
                       b'https://github.com/facebookresearch/sam2\n')
MUSIC_NOTICE_TEXT = (b'ACE-Step 1.5, Copyright (c) 2026 ACEStep. Licensed under the MIT License; see '
                     b'freevideo_engine/licenses/ACE-Step-MIT.txt.\nhttps://github.com/ace-step/ACE-Step-1.5\n'
                     b'Qwen3-Embedding-0.6B, Copyright (c) Alibaba Cloud. Licensed under Apache-2.0; see '
                     b'freevideo_engine/licenses/Qwen3-Embedding-Apache-2.0.txt.\nhttps://huggingface.co/Qwen/Qwen3-Embedding-0.6B\n'
                     b'Silero VAD, Copyright (c) 2020-present Silero Team. Licensed under the MIT License; see '
                     b'freevideo_engine/licenses/Silero-VAD-MIT.txt.\nhttps://github.com/snakers4/silero-vad\n')
STEMS_NOTICE_TEXT = (b'Bandit Plus (cocktail-party separation model). Weights: Watcharasupat et al., CC BY-NC 4.0; see '
                     b'freevideo_engine/licenses/Bandit-CC-BY-NC-4.0.txt.\nhttps://zenodo.org/records/10160698\n'
                     b'Code: Copyright (c) the Bandit authors, Apache-2.0; see freevideo_engine/licenses/Bandit-Apache-2.0.txt.\n'
                     b'https://github.com/kwatcharasupat/bandit\n')
H3_NOTICE_TEXT = (b'MiniMax-H3-Image is licensed under the MiniMax-H3-Image Community License Agreement, '
                  b'Copyright \xc2\xa9 2026 MiniMax. All Rights Reserved.\n')
MOSS_NOTICE_TEXT = (b'MOSS-Image is licensed under the Apache License, Version 2.0 (the LICENSE file in this folder); '
                    b'its VAE is the FLUX.2 small decoder, also Apache-2.0. The weights are published by the OpenMOSS Team.\n')
NOTICES = {'image': ('NOTICE.txt', NOTICE_TEXT), 'h3-image': ('MINIMAX-H3-IMAGE-NOTICE.txt', H3_NOTICE_TEXT), 'segment': ('SAM2-NOTICE.txt', SEGMENT_NOTICE_TEXT),
           'music': ('MUSIC-NOTICE.txt', MUSIC_NOTICE_TEXT),
           'stems': ('STEMS-NOTICE.txt', STEMS_NOTICE_TEXT),
           'moss-image': ('MOSS-IMAGE-NOTICE.txt', MOSS_NOTICE_TEXT)}
# An agreement that has to travel with the weights and is not one of the pack's downloaded files (H3 Image and
# MOSS-Image download theirs): written beside them from the copy FreeVideo ships.
AGREEMENTS = {'image': ('QWEN-IMAGE-LICENSE.txt', Path(__file__).resolve().parents[1] / 'licenses/Qwen-Research-License.txt')}


def _notice():
    return NOTICE_TEXT


def _notice_key(group):
    return 'h3-image' if isinstance(group, str) and group.startswith('h3-') else group


def _notice_ready(path, *, group='image'):
    """Informational only: a missing or different notice never makes the pack unusable."""
    try:
        return path.is_file() and path.read_bytes() == NOTICES[_notice_key(group)][1]
    except OSError:
        return False


def _papers(group):
    """The names of the notice and, when there is one, the agreement kept beside this group's weights."""
    key = _notice_key(group)
    return [NOTICES[key][0], *([AGREEMENTS[key][0]] if key in AGREEMENTS else [])]


def _write_notice(folder, owned, *, group='image'):
    """Put the notice and agreement into the model folder when possible; a failure is logged and the install goes on."""
    key = _notice_key(group)
    texts = [(NOTICES[key][0], lambda: NOTICES[key][1])]
    if key in AGREEMENTS:
        texts.append((AGREEMENTS[key][0], AGREEMENTS[key][1].read_bytes))
    for name, read in texts:
        try:
            path = _path(folder, name)
            if path.exists():
                continue   # present (ours or the user's own text): left as it is
            path.write_bytes(read())
            _own(folder, owned, path)
        except Exception as error:
            logging.warning('[FreeVideo] Could not write the image model notice: %s', redacted_launcher_error(error))


_RECHECKS = {}
_RECHECKED = set()
_RETRY_AT = {}
_KEYS = {}
_RECHECK_GUARD = threading.Lock()
_RETRY_SECONDS = 300


def _stale(path, row, ledger):
    """A complete file that was verified before and whose stamp no longer matches."""
    try:
        return path.is_file() and path.stat().st_size == row['bytes'] and isinstance(ledger.get(str(path)), dict)
    except OSError:
        return False


def _same_file(path, row, before):
    try:
        return provision.file_identity(path, row) == before
    except OSError:
        return False


def _recheck(root, folder, pending):
    """Hash files whose stamp went stale and refresh the receipt; contents decide, not the stamp.

    Hashing only reads. Under the pack lease the result is merged only into the receipt and the
    file it was read from: a file or receipt changed in the meantime (a repair, an install) keeps
    its newer state and is looked at again later. A file is marked as checked only once its result
    was published; any failure leaves it to be retried after a pause.
    """
    published = []
    try:
        stamps = deepcopy(_read(folder, LEDGER))
        results = []
        for row in rows(group=None):
            path = target(row, root)
            name = str(path)
            if name in pending and _stale(path, row, stamps):
                prior, before, shape = deepcopy(stamps[name]), provision.file_identity(path, row), model_repair.identity(path)
                results.append((row, path, prior, before, shape, provision.verified(path, row, stamps, mode='full')))
        with _lease(root):
            ledger = _read(folder, LEDGER)
            for row, path, prior, before, shape, intact in results:
                name = str(path)
                if ledger.get(name) != prior or not _same_file(path, row, before):
                    continue
                if intact:
                    stamp = stamps[name]
                    if not all(stamp.get(k) == v for k, v in before.items()):
                        continue
                    ledger[name] = stamp
                else:
                    ledger.pop(name, None)
                    model_repair.record(folder, path, row, shape)
                published.append(name)
            save(_path(folder, LEDGER), ledger)
    except Exception as error:
        published = []
        logging.warning('[FreeVideo] Could not re-check the image model files: %s', redacted_launcher_error(error))
    finally:
        with _RECHECK_GUARD:
            for name in pending:
                key = _KEYS.pop((folder, name), None)
                if key is None:
                    continue
                if name in published and key[1] is not None:
                    _RECHECKED.add(key[0])
                else:
                    _RETRY_AT[key[0]] = time.monotonic() + _RETRY_SECONDS
            _RECHECKS.pop(folder, None)



def _start_recheck(root, folder, stale):
    """One background check per folder; a file already checked at this identity is not hashed again."""
    keys = {}
    for path in stale:
        try:
            info = provision.fingerprint(path)
        except OSError:
            continue
        # The same identity the receipt is compared by, so a change the stamp would notice is noticed here.
        keys[str(path)] = (str(path), tuple(sorted(info.items())))
    now = time.monotonic()
    with _RECHECK_GUARD:
        if folder in _RECHECKS:
            return True
        pending = {name for name, key in keys.items()
                   if key not in _RECHECKED and _RETRY_AT.get(key, 0) <= now}
        if not pending or downloading(root):
            return False
        for name in pending:
            reliable = dict(keys[name][1]).get('change_time_ns', 0) is not None
            _KEYS[(folder, name)] = (keys[name], reliable)
        worker = threading.Thread(target=_recheck, args=(root, folder, pending), name='image-pack-recheck', daemon=True)
        try:
            worker.start()
        except Exception:
            for name in pending:
                _KEYS.pop((folder, name), None)
            raise
        # Registered only after it runs, so a lease taken meanwhile never joins a thread that has not started.
        _RECHECKS[folder] = worker
    return True


def _size(path):
    """A file's size, 0 when it is not there: a removal running beside this read can take it between two looks."""
    try:
        found = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return 0
    return found.st_size if stat.S_ISREG(found.st_mode) else 0


def status(root=None, *, group='image'):
    """Missing files and unique retained bytes; no network and no weight reads on this thread."""
    outer, _FOLDERS.plain = _FOLDERS.plain, set()
    try:
        return _status(root, group)
    finally:
        _FOLDERS.plain = outer


def _status(root, group):
    folder = base(root)
    ledger = _read(folder, LEDGER, tries=1)         # a window asks this again and again: it never waits here
    files, missing, downloaded, verified_bytes, own = [], [], 0, 0, 0
    stale = []
    for row in rows(group=group):
        path = target(row, root)
        intact = _intact(path, row, ledger)
        if not intact and row.get('sha256') and _moved_stamp(ledger, path, row):
            intact = _intact(path, row, ledger)
        # A file made from another that an earlier version installed (row['replaces']): while that one is there and was
        # checked, the weights are all there (the engine reads them from it), and install() extracts the new file from it.
        intact = intact or _legacy(row, root, ledger)
        old = not intact and _stale(path, row, ledger)
        if old:
            stale.append(path)
        size = _size(path)
        part = _side(folder, row, root, '.partial')
        partial = _size(part)
        retained = row['bytes'] if intact else min(row['bytes'], max(size, partial))
        # A file the video install put there is not downloaded again; install() checks its hash.
        present = bool(row.get('shared')) and not intact and size == row['bytes']
        downloaded += retained
        # Bytes of this pack's own download; a file the video install put there is not a download of this pack.
        own += partial if row.get('shared') and not intact else retained if not row.get('shared') else 0
        verified_bytes += row['bytes'] if intact else 0
        if not intact:
            missing.append(row['file'])
        files.append(dict(file=row['file'], bytes=row['bytes'], ready=intact, downloaded_bytes=retained, stale=old,
                          present=present, shared=bool(row.get('shared'))))
    checking = bool(stale) and _start_recheck(root, folder, stale)
    try:
        notice_ready = _notice_ready(_path(folder, NOTICES[_notice_key(group)][0]), group=group)
    except PackError:
        notice_ready = False
    total = sum(r['bytes'] for r in files)
    available = not missing
    # Files being re-checked are all there: nothing to download for them.
    return dict(installable=True, ready=available, total_bytes=total, verified_bytes=verified_bytes,
                downloaded_bytes=downloaded,
                bytes=sum(r['bytes'] for r in files if not r['ready'] and not r['present'] and not (checking and r['stale'])),
                remaining_bytes=sum(r['bytes'] - r['downloaded_bytes'] for r in files if not r['ready'] and not r['present']),
                own_bytes=sum(r['downloaded_bytes'] for r in files if not r['shared']),
                missing=missing, notice_ready=notice_ready, files=files, checking=checking,
                state='ready' if available else 'partial' if own else 'missing')


def checking(root=None) -> bool:
    """True while a background stamp re-check of this pack is hashing."""
    return base(root) in _RECHECKS


def ready(root=None, *, group='image'):
    return status(root, group=group)['ready']


def downloading(root=None, engine_root=None) -> bool:
    """Probe the existing pack lease without creating files or waiting."""
    try:
        path = _path(base(root), 'pack.lock')
        # install() holds this lease through transfers and generation pauses.
        # A separate descriptor also detects a holder in this process.
        with path.open('rb') as stream:
            if sys.platform == 'win32':
                import msvcrt
                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBRLCK, 1)
                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    return True
            else:
                import fcntl
                try:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return True
        return False
    except Exception:
        return False


LEASE_WAIT_SECONDS = 1.0
# A pack task the launcher or the page runs (Installer) whose lease is held by an installation, update or cleanup,
# or whose pack is held by a task outside this process (the launcher and the page each have their own), waits for it,
# showing that it waits, up to SETUP_WAIT_SECONDS; a cancel ends the wait. A running video or picture (engine.lock)
# and a second task of this process on the same pack are still answered at once, as is a direct call after
# LEASE_WAIT_SECONDS.
_LEASE_WAITER = threading.local()
_WAITED_LOCKS = ('setup.lock', 'host-setup.lock')
_RUNNING = {}            # pack folder -> Installer tasks of this process running on it
_RUNNING_GUARD = threading.Lock()


def _waits_for(error, folder):
    with _RUNNING_GUARD:
        if _RUNNING.get(folder, 0) > 1:
            return False  # another task of this process holds this pack's leases: it answers at once, as before
    return Path(getattr(error, 'busy_lock_path', '') or '').name in (*_WAITED_LOCKS, 'pack.lock')


def _lease_held(path):
    """Whether another holder has this lease right now (taken and released at once)."""
    try:
        with runtime_lock(path, inherit=False):
            return False
    except BlockingIOError:
        return True
    except Exception:
        return False


def engine_state(engine_root):
    """Whether something holds the installation lease that repair and remove need first.

    'running' when the lease is held, 'stopped' when it is free, 'unknown' when it cannot be told.
    Holding it is not the same as FreeVideo being open: an open, idle FreeVideo does not hold it. It is held
    while a video or picture is made, while an idle image session waits for the next picture (45 s, up to
    10 min after mostly pictures), during an installation or update, while the background compile runs and
    while the prompt model, dubbing or stems run. It asks the same lease those actions take, without
    waiting and without creating folders, and lets go at once."""
    if engine_root is None:
        return 'unknown'
    try:
        if not Path(engine_root).is_dir():
            return 'unknown'
        with runtime_lock(Path(engine_root) / 'engine.lock', inherit=False):
            return 'stopped'
    except BlockingIOError:
        return 'running'
    except Exception:
        return 'unknown'


@contextmanager
def _lease(root, engine_root=None, destructive=False):
    if root is None and engine_root is None:
        from ..paths import data_root
        engine_root = data_root()
    folder = base(root)
    _path(folder, 'pack.lock')
    _path(folder, 'logs/model-mismatches.json')
    # A stamp re-check started by status() only reads and then merges its receipt; let it finish first.
    worker = _RECHECKS.get(folder)
    if worker is not None and worker is not threading.current_thread():
        worker.join()
    # The status probe in downloading() takes the same lease for an instant; a holder that short is waited out,
    # a real one still ends in 'busy' after LEASE_WAIT_SECONDS.
    deadline = time.monotonic() + LEASE_WAIT_SECONDS
    waiter = getattr(_LEASE_WAITER, 'value', None)
    patience = deadline + SETUP_WAIT_SECONDS
    waited = False
    while True:
        stack = ExitStack()
        try:
            if engine_root is not None:
                engine = Path(engine_root)
                stack.enter_context(runtime_lock(engine / 'setup.lock', inherit=False))
                if destructive:
                    stack.enter_context(runtime_lock(engine / 'engine.lock', inherit=False))
                    stack.enter_context(runtime_lock(engine / 'launcher/host-setup.lock', inherit=False))
            with _step('folder'):
                stack.enter_context(runtime_lock(folder / 'pack.lock', inherit=False))
            break
        except BlockingIOError as error:
            stack.close()
            if time.monotonic() < deadline:
                time.sleep(0.05)
                continue
            if waiter is not None and time.monotonic() < patience and _waits_for(error, folder):
                waiter.wait(error)
                waited = True
                continue
            # Another pack task holds the pack lease too; a setup or cleanup holds only the others.
            error.pack_lock_held = _lease_held(folder / 'pack.lock')
            raise
    if waited:
        waiter.resumed()
    with stack:
        yield folder


@contextmanager
def _install_lease(root, engine_root, repair, background):
    """The lease for an install. A background download whose lease is held by a setup, update or cleanup (not by
    another pack task) waits for it, up to SETUP_WAIT_SECONDS, and goes on once it is free; any other refusal,
    and every foreground action, is raised as before."""
    deadline = time.monotonic() + SETUP_WAIT_SECONDS
    waited = False
    with ExitStack() as held:
        while True:
            try:
                folder = held.enter_context(_lease(root, engine_root, destructive=repair))
                break
            except BlockingIOError as error:
                setup = Path(getattr(error, 'busy_lock_path', '') or '').name in SETUP_LOCKS
                if background is None or repair or not setup or getattr(error, 'pack_lock_held', False) or time.monotonic() >= deadline:
                    raise
                waited = True
                background.wait_for_setup()
        if waited:
            background.installer._set(state='running', reason=None)
        yield folder


def verify(root=None, progress=None, check=None, *, group='image'):
    """Explicit full integrity check; bad stamps are discarded, files are kept."""
    with _lease(root) as folder:
        _verify(folder, root, progress or (lambda v: None), check or (lambda: None), full=True, group=group)
        return status(root, group=group)


def _verify(folder, root, progress, check, full=False, *, group='image'):
    ledger = _read(folder, LEDGER)
    snapshot = json.dumps(ledger, sort_keys=True)
    todo = []
    total = sum(r['bytes'] for r in rows(group=group))
    done = 0
    for row in rows(group=group):
        check()
        path = target(row, root)
        hashed = False
        def checked(current, size):
            nonlocal hashed
            hashed = True
            check()
            progress(dict(phase='verify', done=done + current, total=total, verify_done=done + current, verify_total=total))
        before = model_repair.identity(path)
        if not full and row.get('sha256') and not _intact(path, row, ledger):
            _moved_stamp(ledger, path, row)
        intact = provision.verified(path, row, ledger, mode='full' if full else 'auto', progress=checked)
        progress(dict(phase='diagnostic', diagnostic=dict(file=row['file'], verification='verified' if intact else
                                      'mismatch' if path.exists() else 'missing',
                                      method='sha256' if hashed else 'receipt' if intact else 'size')))
        if intact and row.get('shared'):
            try:
                _swap_record(folder, path)       # the file is there and right: a record of an interrupted swap is moot
            except OSError:
                pass
        if not intact:
            ledger.pop(str(path), None)
            if path.exists():
                # A file shared with the video install is recorded too: repair may replace it only after this record.
                with _step('record'):
                    model_repair.record(folder, path, row, before)
            todo.append(row)
        done += row['bytes']
    if json.dumps(ledger, sort_keys=True) != snapshot or not _path(folder, LEDGER).is_file():
        with _step('record'):
            save(_path(folder, LEDGER), ledger)
    return ledger, todo


def _download_plan(engine_root=None):
    from ..adaln_assets import _download_plan as installed
    plan = installed(engine_root)
    plan = dict(plan, sources={k: [dict(r) for r in v] for k, v in plan.get('sources', {}).items()})
    # Older installations measured these same hosts for video weights. Keep
    # that measured ranking until an image-specific probe is available.
    if FAMILY not in plan['sources']:
        inherited = plan['sources'].get('vdn-models', [])
        plan['sources'][FAMILY] = [dict(r) for r in inherited if r['id'] in ('official', 'modelscope', 'hf-mirror')]
    known = {r['id'] for r in plan['sources'][FAMILY]}
    plan['sources'][FAMILY] += [dict(id=s) for s in ('official', 'hf-mirror', 'modelscope') if s not in known]
    return plan


def _bring_in(folder, root, todo, ledger, progress, check):
    """What of `todo` is already on this computer comes from there (model_reuse.bring_in); returns what is left to fetch."""
    from .. import model_reuse
    places = {row['file']: target(row, root) for row in todo}
    # A file an unfinished swap left beside its place is put there by install().
    asked = [dict(row, target=str(places[row['file']])) for row in todo
             if not os.path.lexists(str(places[row['file']]) + '.replacing')]
    brought = model_reuse.bring_in(asked, check, lambda done, total: progress(
        dict(phase='verify', done=done, total=total, verify_done=done, verify_total=total)), beside=folder) if asked else ()
    if not brought:
        return todo
    owned = _read(folder, OWNERSHIP)
    with _step('record'):
        for row in todo:
            if row['file'] not in brought:
                continue
            path = places[row['file']]
            ledger[str(path)] = provision.file_identity(path, row)
            if row.get('shared'):
                continue
            for suffix in ('.partial', '.partial.source.json'):     # a download of it that was begun is of no more use
                part = _side(folder, row, root, suffix)
                if _owned_intact(part, owned.get(part.relative_to(folder).as_posix())):
                    download_parts.forget(_side(folder, row, root, '.partial'))
                    part.unlink(missing_ok=True)
                    owned.pop(part.relative_to(folder).as_posix())
            _own(folder, owned, path, row)      # the link or the copy is ours to remove; the file it came from is not
        save(_path(folder, LEDGER), ledger)
    return [row for row in todo if row['file'] not in brought]


def _own(folder, owned, path, row=None):
    owned[path.relative_to(folder).as_posix()] = provision.file_identity(path, row or {})
    save(_path(folder, OWNERSHIP), owned)


def _transfer(plan, row, path, progress, check, background=None, diagnostic=None):
    from ..download_mirror import KEY, chosen
    from ..download_settings import current, SwitchRequested
    failures = deque(maxlen=128)
    plan = dict(plan)
    prior_event = plan.get('event_callback')
    def event(value):
        if value.get('action') in ('fallback', 'route-retry'):
            failures.append((value.get('reason'), value.get('http_status')))
        # Only catalogue labels and bounded numeric transfer metadata cross
        # into diagnostics. Never retain URLs, headers, paths or settings.
        details = {k: value[k] for k in ('action', 'source', 'route', 'reason', 'http_status',
                                        'bytes', 'resume_bytes', 'observed_bytes', 'expected_bytes') if k in value}
        details['file'] = row['file']
        if value.get('action') == 'verified':
            details.update(verification='verified', method='sha256')
        elif value.get('reason') == 'integrity-mismatch':
            details.update(verification='mismatch', method='sha256')
        if diagnostic and value.get('action') == 'verify-progress':
            diagnostic(dict(phase='verify', verify_done=value.get('done_bytes'), verify_total=value.get('total_bytes')))
            return prior_event(value) if prior_event else None
        if diagnostic:
            diagnostic(dict(phase='diagnostic', diagnostic=details))
            if value.get('action') == 'verifying':
                diagnostic(dict(phase='verify'))  # A finished file is being hashed: say so, not "downloading".
        if prior_event:
            prior_event(value)
    plan['event_callback'] = event
    drops, reached = iter(DROP_WAITS), _downloaded(path) or 0
    def waited():
        """The disk or network folder that holds the file dropped out for a moment: wait for a new try, which goes on with
        what is there of the file. False when it was tried often enough."""
        nonlocal drops, reached
        have = _downloaded(path)
        if have is not None and have >= reached + DROP_PROGRESS_BYTES:
            drops, reached = iter(DROP_WAITS), have
        wait = next(drops, None)
        if wait is None:
            return False
        until = time.monotonic() + wait
        while time.monotonic() < until:
            time.sleep(.25)
            try:
                check()
            except _GenerationPause:
                if background is None:
                    raise
        return True
    while True:
        if background is not None:
            background.wait()
        settings = current(plan)
        # An explicit choice supersedes affinity to the old partial's source.
        plan['manual_source_switch'] = chosen(settings) in ('official', 'hf-mirror', 'modelscope', KEY)
        def resource_check():
            check()
            latest = current(plan)
            if any(latest.get(k) != settings.get(k) for k in ('source', 'proxy_mode', KEY)):
                raise SwitchRequested(latest)
        plan['resource_check'] = resource_check
        try:
            failures.clear()
            network.download(network.model_urls(plan, row), path, row['sha256'], progress,
                             network=plan, keep_going=True, size=row['bytes'], category=FAMILY,
                             keep_partial=True, stall_seconds=30,
                             slow_seconds=15, low_speed_limit=64 * 1024, cycles=4, patient=True)
            return
        except SwitchRequested:
            if background is None:
                check()  # Resume with the newly selected policy.
        except _GenerationPause:
            # network.download's finally terminates/reaps curl, retaining the
            # partial and source affinity. The next attempt uses its Range.
            if background is None:
                raise
        except ConnectionError as error:
            raise PackError('offline') from error
        except OSError as error:
            # Held by another program, for longer than who opens it waits: the other files of the model are not given up for that.
            if getattr(error, 'winerror', None) not in DISK_DROPS and not in_use(error) or not waited():
                raise
        except RuntimeError as error:
            offline = failures and all(reason in OFFLINE_TRANSFER_REASONS and
                                       status in (None, '', '000') for reason, status in failures)
            reason = ('integrity_failed' if failures and failures[-1][0] in ('integrity-mismatch', 'response-size-exceeded')
                      else 'write_failed' if failures and failures[-1][0] == 'curl-23'
                      else 'offline' if offline else 'source_failed')
            if reason == 'write_failed':
                # curl writes the file: a drop shows as its 23, and what the system answers to a write of our own tells.
                failure, dropped = _download_write_failure(path, row['bytes'], error)
                if dropped and waited():
                    continue
                raise failure
            raise PackError(reason) from error


def _downloaded(path):
    """How much of the file is here; None when that cannot be asked (its disk is away)."""
    from ..long_paths import io_path
    try:
        return io_path(path.with_suffix(path.suffix + '.partial')).stat().st_size
    except FileNotFoundError:
        return 0
    except OSError:
        return None


WRITE_CHECK_PREFIX = '.freevideo-write-check-'
# A check file another program holds for a moment (Windows: a scanner opening every new file) is deleted again a few
# times before it is left to the next run; FreeVideo removes its own leftovers, the person need not (12-19 #25).
WRITE_CHECK_TRIES, WRITE_CHECK_WAIT = 4, .15


def _clear_write_checks(folder):
    """Remove the check files an earlier run could not delete; any that are still held stay for the next time."""
    from ..long_paths import io_path
    try:
        found = list(io_path(folder).glob(WRITE_CHECK_PREFIX + '*'))
    except OSError:
        return
    for old in found:
        try:
            old.unlink()
        except OSError:
            pass


def _write_answer(partial):
    """(answer, left): what the system answers when FreeVideo itself opens the download's partial file for writing
    (or, without one, makes a new file beside it), None when it can; and the check's own file when it could be made
    but not deleted again after a few tries. That is no answer about the write: the write's reason stays."""
    from ..long_paths import io_path
    left = None
    try:
        if os.path.lexists(partial):
            with open(io_path(partial), 'ab'):
                pass
        else:
            io_path(partial.parent).mkdir(parents=True, exist_ok=True)
            _clear_write_checks(partial.parent)     # an earlier check's file that could not be deleted then
            handle, name = tempfile.mkstemp(prefix=WRITE_CHECK_PREFIX, dir=io_path(partial.parent))
            os.close(handle)
            for attempt in range(WRITE_CHECK_TRIES):
                try:
                    os.unlink(name)
                    break
                except OSError:
                    if attempt + 1 == WRITE_CHECK_TRIES:
                        left = name
                    else:
                        time.sleep(WRITE_CHECK_WAIT)
    except OSError as answer:
        if answer.errno == errno.EACCES and getattr(answer, 'winerror', None) is None and os.path.isfile(partial):
            # Python's open gives Windows' "in use" and "no permission" one number: which it was is asked of Windows.
            code = windows_open_error(io_path(partial))
            if code in (32, 33):
                answer.winerror = code
        return answer, None
    return None, left


def _download_write_failure(path, size, error):
    """curl stopped because it could not write the download (exit 23), which names no cause. A full disk is said as
    one; otherwise FreeVideo writes the same place itself, and what the system answers is the reason on the card. The
    chain keeps curl's failure under that answer for the report. The second value: whether the disk only dropped out for a
    moment (it says so, or can be written again already), or another program holds the file."""
    partial = path.with_suffix(path.suffix + '.partial')
    try:
        have = partial.stat().st_size if partial.is_file() else 0
        free = disk_space.free_bytes(partial.parent)
    except OSError:
        have, free = 0, None
    if free is not None and free < size - have:
        failure = PackError('disk_space', needed_bytes=size - have, free_bytes=free)
        failure.__cause__ = error
        return failure, False
    # A check file still held after the tries is FreeVideo's to remove (the next install clears it): the card does
    # not ask the person to delete it.
    answer, left = _write_answer(partial)
    failure = PackError(answer is not None and disk_code(answer) or 'write_failed', step='download', path=str(partial), curl=23)
    if answer is not None:
        answer.__cause__ = error
    failure.__cause__ = answer or error
    return failure, not left if answer is None else getattr(answer, 'winerror', None) in (*DISK_DROPS, 32, 33)


def _swap_record(folder, path, approved=None):
    """Write (or, without approved, drop) the record of a swap that has begun at path."""
    values = _read(folder, SWAPS)
    if approved is None:
        if str(path) not in values:
            return
        del values[str(path)]
    else:
        values[str(path)] = dict({key: approved[key] for key in model_repair.IDENTITY}, keep_as=approved['keep_as'])
    save(_path(folder, SWAPS), values)


def _put_back(folder, path):
    """A swap stopped after it moved the original away and before the new file was in place: the original, found by
    the record the swap left (its name and identity), goes back. A .replaced file from a swap that finished has no
    record and stays where it is."""
    try:
        record = _read(folder, SWAPS).get(str(path))
        if not isinstance(record, dict):
            return False
        if os.path.lexists(path):
            _swap_record(folder, path)           # the path has a file again: the record is a leftover
            return False
        name = record.get('keep_as')
        kept = path.with_name(name) if model_repair.valid_name(name) else None
        if kept is None or not model_repair.same_identity(model_repair.identity(kept), record):
            return False
        model_repair.rename_noreplace(kept, path)
        _swap_record(folder, path)
        return True
    except (OSError, ValueError):
        return False


def _swap_in(folder, path, staged, approved, prior):
    """The verified new file takes the place of the original, which is kept as .replaced-<date>.

    A record of the swap is written first and dropped when both renames are done, so a stop in between can be told
    from an old .replaced file. If the second rename cannot be done the original goes back, so the path is never left
    empty by this function."""
    try:
        _swap_record(folder, path, approved)
    except PermissionError as error:
        raise PackError('write_failed', step='record', path=error.filename or str(_path(folder, SWAPS)), kept_new=True) from error
    try:
        kept = model_repair.retain(folder, path, approved)
    except BaseException as error:
        # retain may have failed after its rename (writing the mismatch record): then the original goes back. Only when
        # it is still in place was nothing renamed (Windows: another program holds the file open); the verified new
        # file waits as <name>.replacing either way.
        keep = path.with_name(approved['keep_as'])
        if not os.path.lexists(path) and keep.exists():
            try:
                model_repair.restore(folder, path, keep, approved, prior)
            except (OSError, ValueError):
                pass
        if os.path.lexists(path):
            try:
                _swap_record(folder, path)
            except OSError:
                pass
        if isinstance(error, PermissionError):
            raise PackError('write_failed', step='replace', path=error.filename or str(path), kept_new=True) from error
        raise
    try:
        model_repair.rename_noreplace(staged, path)
    except BaseException as error:
        try:
            model_repair.restore(folder, path, kept, approved, prior)
            _swap_record(folder, path)
        except (OSError, ValueError):
            pass
        if isinstance(error, PermissionError):
            # Windows: another program or security software holds the new file. The original went back above.
            raise PackError('write_failed', step='replace', path=error.filename or str(staged), kept_new=True) from error
        raise
    try:
        _swap_record(folder, path)
    except OSError:
        pass


def _finish_swap(staged, path):
    """The rename an earlier, interrupted swap left: the verified new file takes the empty place."""
    try:
        model_repair.rename_noreplace(staged, path)
    except PermissionError as error:
        raise PackError('write_failed', step='replace', path=error.filename or str(staged)) from error


def _windows_retry(call, check):
    """A swap Windows refused with a code the shared table tries again (windows_blocked: security software still
    examining the file, another program holding it) is tried again after each of the table's waits. _swap_in leaves
    the original in place and the verified new file beside it every time, so each try starts from the same state."""
    from .. import windows_blocked
    for wait in (*windows_blocked.RETRY_WAITS, None):
        try:
            return call()
        except PackError as error:
            code = getattr(error.__cause__, 'winerror', None)
            if wait is None or error.reason != 'write_failed' or code not in windows_blocked.RETRYABLE:
                raise
        deadline = time.monotonic() + wait
        while True:
            check()
            left = deadline - time.monotonic()
            if left <= 0:
                break
            time.sleep(min(left, .25))


def install(root=None, progress=None, check=None, *, engine_root=None, repair=False, _background=None, group='image', confirm=None):
    """Install only missing weights. Repair also hashes and retains bad originals.

    A damaged file the video install shares is renamed only after the user has seen it: with repair or confirm given,
    a shared file that differs and is not in confirm stops the run with PackError('confirm_replace', replace=rows)
    before anything is touched, and passing those rows as confirm (setup's reviewed plan lists them: bootstrap
    replace_models) replaces them. A plain install reports 'shared_mismatch' and changes nothing.

    A call with confirm takes no engine lease of its own (only repair=True does). That holds because its one caller,
    bootstrap's Installer.install_image_only, runs inside a setup that holds the installation's engine lease for its
    whole run, so no video runs while a file is replaced. Any new caller that passes confirm must do the same."""
    progress = progress or (lambda v: None)
    check = check or (lambda: None)
    transfer_check = _background.check if _background is not None else check
    try:
        _reach(base(root))
        if any(row.get('shared') for row in rows(group=group)):
            _reach(shared_root(root))
        with _install_lease(root, engine_root, repair, _background) as folder:
            # Check files an earlier failed write could not delete go now, wherever this install writes.
            for where in {_side(folder, row, root, '.partial').parent for row in rows(group=group)}:
                _clear_write_checks(where)
            replacing = repair or confirm is not None
            for row in rows(group=group):
                if replacing and row.get('shared') and not os.path.lexists(target(row, root)):
                    new = Path(str(target(row, root)) + '.replacing')
                    if not (new.is_file() and new.stat().st_size == row['bytes']):
                        # An earlier swap moved the original away and stopped before the new file was in place:
                        # a repair puts the original back first (before the check, which then sees it), so the video
                        # is not left without its file. Only a swap that left its record is undone, and only in a
                        # repair (which holds the engine lease); a plain install never renames the user's files.
                        _put_back(folder, target(row, root))
            _extract_replaced(root, engine_root, group, check)
            with _step('check'):
                ledger, todo = _verify(folder, root, progress, check, full=repair, group=group)
            todo = _bring_in(folder, root, todo, ledger, progress, check)
            total = sum(r['bytes'] for r in todo)
            reserve = BACKGROUND_RESERVE if _background is not None else RESERVE
            # Each disk a file lands on must hold what lands there: the shared encoder goes to the video encoder
            # folder, which may be another disk, also when its file is missing (a failed repair) or kept beside its copy.
            disks = []
            for row in todo:
                parts = [_side(folder, row, root, '.partial')]
                if row.get('shared'):
                    parts.append(Path(str(target(row, root)) + '.replacing.partial'))
                have = max([p.stat().st_size for p in parts if p.is_file() and p.stat().st_size < row['bytes']] or [0])
                if row.get('shared') and Path(str(target(row, root)) + '.replacing').is_file() and \
                        Path(str(target(row, root)) + '.replacing').stat().st_size == row['bytes']:
                    have = row['bytes']       # the new file is already on the disk (an earlier run): only a rename is left
                where = target(row, root).parent if row.get('shared') else folder
                for entry in disks:
                    if _same_disk(entry[0], where):
                        entry[1] += row['bytes'] - have
                        break
                else:
                    disks.append([where, row['bytes'] - have])
            for where, amount in disks:
                if amount <= 0:
                    continue          # only renames are left (a new file already on the disk)
                needed, free = amount + reserve, disk_space.free_bytes(where)
                if free < needed:
                    raise PackError('disk_space', needed_bytes=needed, free_bytes=free)
            replacements = {}
            if replacing:
                # Before anything is renamed or downloaded: which shared files would be replaced, and did the user confirm them.
                asked = []
                reviewed = {row.get('path'): row for row in confirm or [] if isinstance(row, dict)}
                for row in todo:
                    path = target(row, root)
                    if not row.get('shared') or not path.exists():
                        continue
                    if _linked(path):
                        raise PackError('link_mismatch', link=str(path))
                    approved = model_repair.replacement(path, row, model_repair.read(folder), set())
                    if approved is None:
                        raise PackError('changed')
                    prior = reviewed.get(approved['path'])
                    if prior is not None and model_repair.same_identity(approved, prior):
                        model_repair.reuse_names([approved], [prior])
                    else:
                        asked.append(approved)
                    replacements[str(path)] = approved
                if asked:
                    raise PackError('confirm_replace', replace=asked)
            plan = _download_plan(engine_root)
            plan.update(quiet=True, resource_check=check)
            owned = _read(folder, OWNERSHIP)
            with _step('record'):
                _write_notice(folder, owned, group=group)
            done = 0
            pending_prefixes = 0
            if _background is not None:
                done = sum(r['bytes'] for r in rows(group=group)) - total
                total += done
                pending_prefixes = sum(min(row['bytes'], _side(folder, row, root, '.partial').stat().st_size)
                                       for row in todo if _side(folder, row, root, '.partial').is_file())
                progress(dict(phase='download', done=done + pending_prefixes, total=total))
            for row in todo:
                check()
                swap = None
                path = target(row, root)
                # A shared file that is replaced stays where it is while the new one is fetched beside it, as
                # <name>.replacing; only a verified new file is swapped in, so no stop leaves the video without it.
                staged = path.with_name(path.name + '.replacing') if row.get('shared') else None
                download_to = path
                if staged is not None and not os.path.lexists(path) and staged.is_file():
                    # An earlier swap stopped between its two renames: the verified new file is still waiting.
                    download_to = staged
                if path.exists():
                    if _linked(path) and (replacing or not row.get('shared')):
                        # The user's link leads to a different file: neither the link nor that file is ours to replace.
                        raise PackError('link_mismatch', link=str(path))
                    if not repair and not (row.get('shared') and replacing):
                        # A plain install never renames a file the video install shares: setup's repair does, after a review.
                        if row.get('shared'):
                            raise PackError('shared_mismatch', file=path.name, path=str(path))
                        raise PackError('needs_repair')
                    approved = replacements.get(str(path)) or model_repair.replacement(path, row, model_repair.read(folder), set())
                    if approved is None:
                        raise PackError('changed')
                    if row.get('shared'):
                        swap = (approved, model_repair.read(folder).get(str(path)))
                        download_to = staged
                    else:
                        with _step('replace'):
                            model_repair.retain(folder, path, approved)
                        owned.pop(row['file'], None)
                        with _step('record'):
                            save(_path(folder, OWNERSHIP), owned)
                partial = _side(folder, row, root, '.partial')
                if _background is not None and partial.is_file():
                    pending_prefixes -= min(row['bytes'], partial.stat().st_size)
                affinity = _side(folder, row, root, '.partial.source.json')
                may_own = {p: not row.get('shared') and (not p.exists() or _owned_intact(p, owned.get(p.relative_to(folder).as_posix())) or _begun_by_us(p, row))
                           for p in (partial, affinity)}
                def moved(current, size, speed, **kwargs):
                    progress(dict(phase='download', done=done + current + pending_prefixes, total=total))
                    transfer_check()
                try:
                    try:
                        with _step('download'):
                            _transfer(plan, row, download_to, moved, transfer_check, _background, progress)
                    except ValueError as error:
                        # download() refuses to overwrite a finished file that fails its check. A leftover <name>.replacing
                        # that does not hold the tested bytes is our own staging file: removed, then fetched again, once.
                        if download_to is not staged or not str(error).startswith('Existing file failed integrity check'):
                            raise
                        with _step('download'):
                            staged.unlink()
                            download_to = staged
                            _transfer(plan, row, download_to, moved, transfer_check, _background, progress)
                    if swap is not None:
                        _windows_retry(lambda: _swap_in(folder, path, staged, *swap), check)
                    elif download_to is staged:
                        with _step('replace'):
                            _windows_retry(lambda: _finish_swap(staged, path), check)
                        with _step('record'):
                            _swap_record(folder, path)      # the swap an earlier run began is finished
                except BaseException as error:
                    if replacing and staged is not None and not os.path.lexists(path):
                        _put_back(folder, path)         # this run could not bring the new file: the original stays the video's
                    if isinstance(error, PackError) and error.details.get('kept_new') and not (
                            os.path.lexists(path) and staged is not None and staged.is_file()):
                        error.details['kept_new'] = False   # the original did not come back: the card must not say it is there
                    raise
                finally:
                    # Completed files and cancellable prefixes have separate identities.
                    with _step('record'):
                        for artifact in (partial, affinity):
                            if not row.get('shared') and may_own[artifact] and _path(folder, artifact.relative_to(folder).as_posix(), kind='beside').is_file():
                                _own(folder, owned, artifact)
                if staged is not None:
                    try:
                        _swap_record(folder, path)      # a record an interrupted swap left is moot once the path has its file
                    except OSError:
                        pass
                ledger[str(path)] = provision.file_identity(path, row)
                with _step('record'):
                    save(_path(folder, LEDGER), ledger)
                    if not row.get('shared'):
                        _own(folder, owned, path, row)   # the video's text encoder is never ours to remove
                done += row['bytes']
                progress(dict(phase='download', done=done + pending_prefixes, total=total))
            check()
            return status(root, group=group)
    except (PackError, InterruptedError):
        raise
    except BlockingIOError as error:
        raise PackError('busy') from error
    except Exception as error:
        raise PackError('download_failed') from error


def repair(root=None, progress=None, check=None, *, engine_root=None, group='image', confirm=None):
    return install(root, progress, check, engine_root=engine_root, repair=True, group=group, confirm=confirm)


def _kinds(group):
    """The files of a group FreeVideo may remove, by kind for _path: each weight and what resumes its download."""
    kinds = {}
    for row in rows(group=group):
        if not row.get('shared'):
            kinds.update({row['file']: 'weight', row['file'] + '.partial': 'beside', row['file'] + '.partial.source.json': 'beside'})
    return kinds


def _begun(group):
    """What an unfinished download of a group may leave, by name, with the row it is of."""
    return {row['file'] + end: row for row in rows(group=group) if not row.get('shared') for end in ('.partial', '.partial.source.json')}


def removal_plan(root=None, *, group='image'):
    folder = base(root)
    owned = _read(folder, OWNERSHIP)
    begun = _begun(group)
    papers = _papers(group)
    kinds = _kinds(group)
    allowed = {*papers, *kinds}
    for name in kinds:
        _path(folder, name, kind=kinds[name])
    files, skipped = [], []
    for name in [*owned, *(name for name in begun if name not in owned)]:
        stamp = owned.get(name)
        if name not in allowed or name in owned and not isinstance(stamp, dict):
            continue
        try:
            path = _path(folder, name, kind=kinds.get(name, 'record'))
        except PackError:
            if name not in papers:
                raise
            skipped.append(name)
            continue
        try:
            if not path.exists():
                continue
            # A weight the user replaced with a link is theirs now: neither the link nor what it leads to is removed.
            if not _linked(path) and _owned_intact(path, stamp):
                files.append(dict(file=name, identity=stamp, bytes=path.stat().st_size))
            elif not _linked(path) and _begun_by_us(path, begun.get(name)):
                files.append(dict(file=name, identity=provision.file_identity(path, {}), bytes=path.stat().st_size))
            elif name in owned:
                skipped.append(name)
        except FileNotFoundError:
            continue  # removed while this was read (a removal running beside it): nothing left to plan for
    # The notice and agreement go last: a removal stopped part way leaves them beside the weights still there. So does the record
    # of a download after what it fetched: it is what tells whose that is.
    files.sort(key=lambda f: (f['file'] in papers, f['file'] == papers[0], f['file'].endswith('.source.json')))
    return dict(files=files, bytes=sum(f['bytes'] for f in files), skipped=skipped)


def _in_use(error):
    """A file another program has open (Windows refuses to delete it): kept for now, the rest still goes."""
    return isinstance(error, PermissionError) and (os.name == 'nt' or getattr(error, 'winerror', None) in (5, 32))


def remove(root=None, check=None, *, engine_root=None, group='image'):
    """Delete our unchanged downloads/partials/notice; keep imports and repairs.

    Each file removed is recorded at once, so the records always match the disk. A file in use is left and named
    (in_use); any other error stops the removal there, with everything removed so far already recorded."""
    check = check or (lambda: None)
    try:
        with _lease(root, engine_root, destructive=True) as folder:
            plan = removal_plan(root, group=group)
            owned, ledger = _read(folder, OWNERSHIP), _read(folder, LEDGER)
            released, removed, in_use = 0, [], []
            kinds = _kinds(group)
            for entry in plan['files']:
                check()
                path = _path(folder, entry['file'], kind=kinds.get(entry['file'], 'record'))
                stamp = entry['identity']
                if _linked(path) or not _owned_intact(path, stamp):
                    plan['skipped'].append(entry['file'])
                    continue
                try:
                    with _step('remove'):
                        path.unlink()
                        if kinds.get(entry['file']) == 'beside':        # what several connections had fetched ahead of it
                            download_parts.forget(_path(folder, entry['file'].removesuffix('.source.json'), kind='beside'))
                except OSError as error:
                    if not _in_use(error):
                        raise
                    in_use.append(entry['file'])
                    continue
                removed.append(entry['file'])
                released += entry['bytes']
                owned.pop(entry['file'], None)
                ledger.pop(str(path), None)
                with _step('record'):
                    save(_path(folder, OWNERSHIP), owned)
                    save(_path(folder, LEDGER), ledger)
            return dict(released_bytes=released, removed=removed, skipped=plan['skipped'], in_use=in_use)
    except BlockingIOError as error:
        raise PackError('busy') from error


class Installer:
    """One background action per pack; cancel keeps completed files and prefixes."""
    def __init__(self, root=None, *, engine_root=None, busy=None, group='image', holder=None):
        self.root, self.engine_root = root, engine_root
        self.group = group
        # busy(): a video this process runs. holder(): what holds engine.lock in this process -- 'picture' (a picture
        # is being made), 'idle' (the image worker only keeps or warms its model) or None (not this process).
        self.generation_busy = busy
        self.lease_holder = holder
        # Set when the user asks to continue a paused download: it then runs beside whatever holds the card.
        self.resume_anyway = threading.Event()
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread = None
        self.value = dict(state='idle', done=0, total=0, bytes_per_second=0, reason=None)
        self.samples = deque()
        self.transferred = 0
        self.last_done = None
        self.background = False
        self.reports = {}
        self.file_checks = {}
        self.events = deque(maxlen=128)
        self.started = None

    def failure_report(self, report_id=None):
        """An immutable, already redacted snapshot; exports survive a retry."""
        with self.lock:
            return deepcopy(self.reports.get(report_id or self.value.get('report_id')))

    @property
    def busy(self):
        return self.thread is not None and self.thread.is_alive()

    def state(self):
        with self.lock:
            return dict(self.value, bytes_per_second=self._rate(time.monotonic()))

    def _rate(self, now):
        if self.value['state'] != 'running' or not self.samples:
            return 0
        cutoff = now - SPEED_WINDOW_SECONDS
        while len(self.samples) > 1 and self.samples[1][0] <= cutoff:
            self.samples.popleft()
        start, amount = self.samples[0]
        if start < cutoff:
            if len(self.samples) > 1:
                end, next_amount = self.samples[1]
                amount += (next_amount - amount) * (cutoff - start) / (end - start)
            else:
                amount = self.transferred
            start = cutoff
        return max(0, self.transferred - amount) / (now - start) if now > start else 0

    def _progress(self, value):
        value = dict(value)
        diagnostic = value.pop('diagnostic', None)
        if diagnostic is not None:
            with self.lock:
                file = diagnostic['file']
                self.file_checks.setdefault(file, {}).update({k: diagnostic[k] for k in
                    ('verification', 'method', 'source') if k in diagnostic})
                if 'action' in diagnostic:
                    self.events.append(dict(diagnostic))
            return
        with self.lock:
            if value.get('phase') == 'download':
                value.update(verify_done=None, verify_total=None)
                now, done = time.monotonic(), value['done']
                if self.last_done is not None:
                    self.transferred += max(0, done - self.last_done)
                self.last_done = done
                if not self.samples or now > self.samples[-1][0]:
                    self.samples.append((now, self.transferred))
                self.value.update(bytes_per_second=self._rate(now))
            elif self.background:
                # Verification byte counts measure hashing, not downloaded bytes.
                value.pop('done', None)
                value.pop('total', None)
        self._set(**value)

    def _set(self, **value):
        with self.lock:
            if 'state' in value and value['state'] != self.value['state'] and self.samples:
                self.samples.append((time.monotonic(), self.transferred))
            self.value.update(value)

    def start(self, action='install', *, background=False):
        if action not in ('install', 'repair', 'remove', 'verify'):
            raise ValueError('Unknown image pack action')
        if background and action != 'install':
            raise ValueError('Background mode is only available for install')
        with self.lock:
            if self.busy:
                return dict(self.value)
            if action in ('install', 'repair'):
                remove_link(self.root, self.value)
            self.stop = threading.Event()
            self.resume_anyway.clear()
            self.background = background
            self.samples.clear()
            self.transferred, self.last_done = 0, None
            self.file_checks.clear()
            self.events.clear()
            self.started = time.monotonic()
            self.value = dict(state='running', action=action, done=0, total=0, bytes_per_second=0, reason=None, report_id=None)
            self.thread = threading.Thread(target=awake_for('download', self._run), args=(action, self.stop, background),
                                           name='freevideo-image-pack', daemon=True)
            self.thread.start()
            return dict(self.value)

    def cancel(self):
        self.stop.set()
        return self.state()

    def continue_anyway(self):
        """The user asked to go on with a paused download: it no longer waits for this run."""
        self.resume_anyway.set()
        return self.state()

    def _run(self, action, stop, background):
        def check():
            if stop.is_set():
                raise InterruptedError('cancelled')
        try:
            control = _Background(self, stop) if background else None
            if background:
                initial = status(self.root, group=self.group)
                self._set(done=initial['downloaded_bytes'], total=initial['total_bytes'])
            options = dict(root=self.root, check=control.wait if control else check)
            if self.group != 'image':
                options['group'] = self.group
            if control:
                options['_background'] = control
            if action != 'verify':
                options['engine_root'] = self.engine_root
            if action != 'remove':
                options['progress'] = self._progress
            folder = base(self.root)
            with _RUNNING_GUARD:
                _RUNNING[folder] = _RUNNING.get(folder, 0) + 1
            _LEASE_WAITER.value = _LeaseWait(self, stop)
            try:
                result = globals()[action](**options)
            finally:
                _LEASE_WAITER.value = None
                with _RUNNING_GUARD:
                    _RUNNING[folder] -= 1
                    if not _RUNNING[folder]:
                        del _RUNNING[folder]
            check()
            if action == 'verify' and not result['ready']:
                raise PackError('integrity_failed' if any(v.get('verification') == 'mismatch'
                                for v in self.file_checks.values()) else 'needs_repair')
            if background:
                self._set(done=result['total_bytes'], total=result['total_bytes'])
            self._set(state='done', reason=None, result=result)
        except InterruptedError:
            self._set(state='cancelled', reason=None)
        except Exception as error:
            try:
                self._failed(action, error)
            except Exception:
                # Whoever waits for this thread must see an end, with or without a report.
                logging.getLogger(__name__).warning('The report of a failed image model operation could not be made', exc_info=True)
                self._set(state='failed', reason='failed', **self._where(action, error))

    def _where(self, action, error):
        """Which step ended and by what error, for the card (failure_details.IMAGE_PACK_UNEXPECTED)."""
        stage = {'install': self.value.get('phase') or 'download', 'verify': 'check'}.get(action, action)
        return dict(stage=stage, error=error_name(error))

    def _failed(self, action, error):
        """Collect metadata only, even when the pack or catalogue is unreadable."""
        from .. import __version__
        code = image_pack_error_code(error)
        try:
            spec = catalog()
            entries = rows(spec, group=self.group)
        except Exception:
            spec, entries = {}, []
        try:
            pack = status(self.root, group=self.group)
        except Exception:
            pack = dict(ready=False, files=[], missing=[], downloaded_bytes=0)
        with self.lock:
            checks, events = deepcopy(self.file_checks), list(self.events)
            downloaded = self.transferred
        live = {f['file']: f for f in pack['files']}
        files = []
        for row in entries:
            observed = live.get(row['file'], {})
            file = dict(file=row['file'], expected_bytes=row['bytes'], expected_sha256=row['sha256'],
                        downloaded_bytes=observed.get('downloaded_bytes', 0), ready=observed.get('ready', False),
                        verification='not_checked', method=None)
            file.update(checks.get(row['file'], {}))
            files.append(file)
        pack = {k: pack[k] for k in ('ready', 'missing', 'downloaded_bytes', 'verified_bytes', 'total_bytes') if k in pack}
        identity = entries[0] if entries and self.group == 'segment' else spec
        pack.update(name=identity.get('model_id', 'image'), repo=identity.get('repo'), revision=identity.get('revision'),
                    format=spec.get('format'), files=files, transferred_bytes=downloaded,
                    sources=[dict(file=row['file'], id=s['id'], host=urlsplit(s['url']).hostname)
                             for row in entries for s in row['sources']], events=events)
        details = {k: v for k, v in getattr(error, 'details', {}).items()
                   if k in ('needed_bytes', 'free_bytes') and type(v) is int}
        if code == 'write_failed':
            # The step, the file (from the model folder or the encoder folder) and what the system answered.
            try:
                folders = (base(self.root).parent, shared_root(self.root))
            except Exception:
                folders = ()
            details['write'] = image_pack_write_details(error, folders)
        busy_lock = image_pack_busy_lock(error)
        busy_lock = dict(busy_lock=busy_lock) if busy_lock else {}
        redactor = Redactor()
        # No source lines in stack frames: a caller may have embedded user
        # data in source. Retain filenames, line numbers, functions and the
        # complete exception chain, redacted by the shared launcher policy.
        stack, seen, cause, sources = [], set(), error, []
        while cause is not None and id(cause) not in seen:
            seen.add(id(cause))
            sources = sources or getattr(cause, 'package_attempts', None) or []     # what each source and route answered
            stack.append('Traceback (most recent call last):\n')
            stack.extend('  File "%s", line %d, in %s\n' % (Path(frame.f_code.co_filename).name, line, frame.f_code.co_name)
                         for frame, line in traceback.walk_tb(cause.__traceback__))
            stack.append('%s: %s\n' % (type(cause).__name__, cause))
            cause = cause.__cause__ or (None if cause.__suppress_context__ else cause.__context__)
            if cause is not None:
                stack.append('Caused by:\n')
        if sources:
            details['sources'] = [{key: row[key] for key in ('source', 'route', 'host', 'error_class', 'code', 'proxy_from',
                                                             'message', 'elapsed_seconds') if row.get(key)}
                                  for row in sources[-network.SOURCE_LINES:]]
        report = dict(schema='freevideo.image-report', schema_version=1,
                      created_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                      kind='download' if action == 'install' else 'install', operation=action,
                      analysis=dict(version=__version__, hardware=dict(system=platform.system()), geometry={}),
                      summary=dict(request_seconds=max(0, time.monotonic() - self.started) if self.started else 0),
                      request={}, plan=None, stages=[], stage_at_failure=self.value.get('phase', action),
                      error=dict(code=code, **{'class': type(error).__name__}, message=str(error),
                                 cause=error_name(error), traceback=''.join(stack), details=details, **busy_lock), pack=pack,
                      service=dict(video_busy=code == 'busy_video', worker_restarts=0))
        report = json.loads(redactor.data(json.dumps(report).encode('utf-8'), '.json'))
        report_id = uuid.uuid4().hex
        with self.lock:
            self.reports[report_id] = report
            while len(self.reports) > 16:
                del self.reports[next(iter(self.reports))]
            details.pop('sources', None)
            if code in LINK_REASONS and getattr(error, 'details', {}).get('link'):
                details['link'] = str(error.details['link'])     # kept beside the report, not in it: remove_link
                details['link_seen'] = seen_link(details['link'])
                if code == 'broken_link' and not _own_link(self.root, details['link']):
                    code = 'models_away'            # remove_link leaves it: only connecting the drive helps
            self.value.update(state='failed', reason=code, report_id=report_id, **self._where(action, error), **details)


def main(argv=None):
    """Download worker and read-only status reader for installer/launcher callers."""
    import argparse
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == '--status':
        argv[0] = 'status'
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    download = commands.add_parser('download')
    download.add_argument('--background', action='store_true')
    download.add_argument('--group', default='image',
                          type=lambda name: name if name in ('image', 'segment', 'music', 'stems', MOSS_GROUP) or (
                              name.startswith('h3-image:') and name[9:] in H3_TIERS) else
                          parser.error('unknown group ' + name))
    download.add_argument('--root', type=Path)
    download.add_argument('--engine-root', type=Path)
    download.add_argument('--status-file', type=Path, required=True)
    reader = commands.add_parser('status')
    reader.add_argument('--status-file', type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == 'status':
        try:
            sys.stdout.write(args.status_file.read_text(encoding='utf-8'))
            return 0
        except OSError:
            print('Image pack status is unavailable.', file=sys.stderr)
            return 1

    installer = Installer(args.root, engine_root=args.engine_root, group=args.group)
    received = threading.Event()
    def cancelled(signum, frame):
        received.set()
        # A signal can interrupt state() while its lock is held in this thread.
        # Set only the cancellation event here; the worker publishes the state.
        installer.stop.set()
    handlers = {}
    try:
        for name in ('SIGTERM', 'SIGBREAK', 'SIGINT'):
            if hasattr(signal, name):
                signum = getattr(signal, name)
                handlers[signum] = signal.signal(signum, cancelled)
        installer.start('install', background=args.background)
        if received.is_set():
            installer.cancel()
        while True:
            save(args.status_file, dict(installer.state(), updated_at=time.time()))
            if not installer.busy:
                # The thread may finish between snapshotting and checking busy.
                save(args.status_file, dict(installer.state(), updated_at=time.time()))
                return 0 if installer.state()['state'] == 'done' and not received.is_set() else 1
            installer.thread.join(STATUS_INTERVAL_SECONDS)
    except OSError:
        print('Could not update image pack status.', file=sys.stderr)
        return 1
    finally:
        if installer.busy:
            installer.cancel()
            installer.thread.join()
        for signum, handler in handlers.items():
            signal.signal(signum, handler)


if __name__ == '__main__':
    raise SystemExit(main())
