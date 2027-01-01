"""One-click clean: what on this computer slows generation now (check), and what FreeVideo can do about it.

check() is read only and answers within about a second; a reading it cannot take is None and the page leaves it out.
It names other programs by the name the user knows them by (gpu_holders.label: Windows' product description, else
the executable's name), never by path, command line or user name, and only on this machine's own page. FreeVideo's
own processes (this one and everything it started, and any process running from FreeVideo's own folder) are not
others.
"""
from __future__ import annotations

import json
import logging
import os
import re
import stat
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

GiB = 2**30
# Other programs listed by memory: the largest few, each at least this large.
OTHERS_LIMIT = 3
OTHERS_FLOOR = 256 * 2**20
# Executables looked at for a name: naming reads each one's version resource, so only the largest are named.
NAMED_CANDIDATES = 12
# Findings: from where on each is reported.
DISK_SEVERE_BYTES = 10 * GiB
VRAM_OTHERS_BYTES, VRAM_OTHERS_PART = GiB, 1 / 8     # other programs' share of the card: both must be reached
DISK_SLOW_MBPS = 200   # a measured read speed under this slows a request that reads weights from disk
# Free memory under this is worth a word: whatever its settings, no video is planned with less than 4 GiB (Linux: 3.6) beyond
# the 1 GiB left to the system. What one request needs is not known here (the memory budget in a report is what was free then,
# not what it needed), so no figure is given for it and memory alone is never a severe finding.
MEMORY_LOW_BYTES = 5 * GiB


def _gb(value):
    return round(value / GiB, 1) if isinstance(value, (int, float)) else None


def own_processes(table=None, roots=()):
    """PIDs that are FreeVideo's: this process and its descendants, and processes whose executable is in one of
    `roots` (FreeVideo's folders), with theirs."""
    from .background_room import family, parents
    table = parents() if table is None else table
    own = family(os.getpid(), table)
    if roots:
        import psutil
        folders = [Path(root).resolve() for root in roots if root]
        for pid in list(table):
            if pid in own:
                continue
            try:
                executable = psutil.Process(pid).exe()
            except (psutil.Error, OSError, ValueError):
                continue
            try:
                path = Path(executable).resolve()
            except (OSError, ValueError):
                continue
            if any(path.is_relative_to(folder) for folder in folders):
                own |= family(pid, table)
    return own


def _same_user(process):
    import psutil
    try:
        if hasattr(os, 'getuid'):
            return process.uids().real == os.getuid()
        mine = psutil.Process().username()
        return process.username() == mine
    except (psutil.Error, OSError, KeyError):
        return False


def memory_others(own, *, limit=OTHERS_LIMIT):
    """[{'name', 'gb'}] of the same user's other programs holding the most memory, largest first; [] when none.

    A program running as several processes (a browser) is one row. Memory is the resident set (Windows: working set),
    which counts memory shared between a program's processes more than once: a ranking, not an exact sum."""
    import psutil
    from .gpu_holders import label
    by_executable = {}
    for process in psutil.process_iter(['pid', 'name', 'memory_info']):
        info = process.info
        if info['pid'] in own or info.get('memory_info') is None or not info.get('name'):
            continue
        row = by_executable.setdefault(info['name'], [0, process])
        row[0] += info['memory_info'].rss
    named = {}
    for size, process in sorted(by_executable.values(), key=lambda row: -row[0])[:NAMED_CANDIDATES]:
        if size < OTHERS_FLOOR or not _same_user(process):
            continue
        name = label(process)
        if name:
            named[name] = named.get(name, 0) + size
    rows = sorted(named.items(), key=lambda row: -row[1])[:limit]
    return [dict(name=name, gb=_gb(size)) for name, size in rows]


def memory_reading():
    """(free bytes, commit headroom bytes or None): physical memory available, and on Windows what can still be
    committed (memory plus page file)."""
    if sys.platform == 'win32':
        from .win32 import memory_status
        status = memory_status()
        return status['physical_available_bytes'], status['commit_available_bytes']
    import psutil
    return psutil.virtual_memory().available, None


def vram_reading(device=0, own=None):
    """{'others': [{'name', 'gb'}], 'others_total_gb', 'free_gb', 'total_gb'} or None without NVML; free_gb is the card's
    free memory (total less used, whoever uses it), total_gb all it has, both None when NVML gives no memory reading.

    Windows often gives no per-process size; then others is empty and others_total_gb is what the card has in use
    beyond FreeVideo's own, when FreeVideo holds none of it (else None)."""
    from .background_room import Gpu
    from .gpu_holders import holders
    try:
        gpu = Gpu(device)
    except (OSError, RuntimeError, ValueError, AttributeError):
        return None
    try:
        memory = gpu.memory()
        listed = gpu.processes()
    finally:
        gpu.close()
    try:
        named = holders(device) or []
    except Exception:   # noqa: BLE001 - a name is a nicety
        named = []
    others = [dict(name=row['name'], gb=_gb(row['bytes'])) for row in named]
    total = None
    if listed is not None and memory is not None:
        # A size above all the card has is no measurement (gpu_holders).
        listed = {pid: None if size is not None and size > memory[1] else size for pid, size in listed.items()}
        own = own if own is not None else own_processes()
        sizes = [size for pid, size in listed.items() if pid not in own]
        own_sizes = [size for pid, size in listed.items() if pid in own]
        if sizes and all(size is not None for size in sizes):
            total = sum(sizes)
        elif not own_sizes:
            total = memory[0]   # nothing of FreeVideo's on the card: all of it is others' (and the desktop's)
        elif all(size is not None for size in own_sizes):
            total = max(0, memory[0] - sum(own_sizes))
    if total is None and named:
        total = sum(row['bytes'] for row in named)
    if total is not None and memory is not None:
        total = min(total, memory[0])       # programs that share memory each count it: never more than is in use
    free = None if memory is None else max(0, memory[1] - memory[0])
    return dict(others=others, others_total_gb=_gb(total), free_gb=_gb(free), total_gb=_gb(memory and memory[1]))


def power_reading():
    """{'battery', 'saver'}, or None where neither can be read."""
    if sys.platform == 'win32':
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [('ACLineStatus', ctypes.c_ubyte), ('BatteryFlag', ctypes.c_ubyte),
                        ('BatteryLifePercent', ctypes.c_ubyte), ('SystemStatusFlag', ctypes.c_ubyte),
                        ('BatteryLifeTime', ctypes.c_uint32), ('BatteryFullLifeTime', ctypes.c_uint32)]
        status = Status()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            return None
        # SystemStatusFlag 1: battery saver is on.
        return dict(battery=status.ACLineStatus == 0, saver=bool(status.SystemStatusFlag & 1))
    from .sleep_guard import on_battery
    return dict(battery=bool(on_battery()), saver=False)


def findings(reading):
    """[{'key', 'severe'}] for what the reading shows slows generation, most severe first."""
    found = []
    memory = reading.get('memory') or {}
    if memory.get('free_gb') is not None and memory['free_gb'] < MEMORY_LOW_BYTES / GiB:
        found.append(dict(key='memory', severe=False))
    vram = reading.get('vram') or {}
    if (vram.get('others_total_gb') or 0) >= max(VRAM_OTHERS_BYTES / GiB, VRAM_OTHERS_PART * (vram.get('total_gb') or 0)):
        found.append(dict(key='vram', severe=False))
    disk = reading.get('disk') or {}
    if disk.get('free_gb') is not None and disk['free_gb'] < DISK_SEVERE_BYTES / GiB:
        found.append(dict(key='disk_space', severe=True))
    if disk.get('read_mbps') is not None and disk['read_mbps'] < DISK_SLOW_MBPS:
        found.append(dict(key='disk_read', severe=False))
    power = reading.get('power') or {}
    if power.get('battery') or power.get('saver'):
        found.append(dict(key='power', severe=False))
    return sorted(found, key=lambda row: not row['severe'])


def _part(name, read):
    try:
        return read()
    except Exception:   # noqa: BLE001 - one reading never stops the check
        logging.getLogger(__name__).debug('env check: %s not read', name, exc_info=True)
        return None


def _current_card():
    from .current_card import current
    return current()


def _card_or_first():
    """The card FreeVideo works on now or the next video goes to, card 0 when that cannot be told."""
    card = _part('current card', _current_card)
    return 0 if card is None else card


def check(*, engine_root=None, device=None):
    """The reading the page's health check shows. device None: the card FreeVideo works on now or the next video goes
    to, card 0 when that cannot be told."""
    from .paths import data_root
    engine_root = engine_root or _part('engine root', data_root)
    own = _part('own processes', lambda: own_processes(roots=[engine_root] if engine_root else ())) or {os.getpid()}
    memory = None
    values = _part('memory', memory_reading)
    if values is not None:
        free, commit = values
        memory = dict(free_gb=_gb(free), commit_left_gb=_gb(commit),
                      others=_part('memory others', lambda: memory_others(own)) or [])
    disk = None
    if engine_root:
        from .comfy_monitor import disk_free
        free = disk_free(engine_root)
        # The measured read speed of the last request is not given until it is measured apart from cache hits.
        disk = dict(free_gb=_gb(free), read_mbps=None) if free is not None else None
    if device is None:
        device = _card_or_first()
    reading = dict(at=time.time(), memory=memory, vram=_part('vram', lambda: vram_reading(device, own)),
                   disk=disk, power=_part('power', power_reading))
    reading['findings'] = findings(reading)
    return reading


def for_the_network(reading):
    """The reading as another device on the LAN sees it: how much other programs hold, never their names."""
    reading = dict(reading)
    if isinstance(reading.get('memory'), dict):
        reading['memory'] = dict(reading['memory'], others=[])
    if isinstance(reading.get('vram'), dict):
        reading['vram'] = dict(reading['vram'], others=[])
    return reading


def may_clean(request):
    """Only FreeVideo's own page on this machine cleans it: a request from this machine that carries the page's
    header. ComfyUI lets a request with Origin: null through, so without the header any web page open in a browser on
    this machine could start a clean."""
    from .comfy_monitor import from_this_machine
    return from_this_machine(request) and request.headers.get('X-FreeVideo-Library') == '1'


def register():
    from aiohttp import web
    import asyncio
    from . import host
    from .comfy_monitor import from_this_machine
    server = host.server()
    if server is None or getattr(server, '_freevideo_env_clean', False):
        return
    server._freevideo_env_clean = True
    folder_paths = host.folders()

    @server.routes.get('/freevideo/env/check')
    async def env_check(request):
        reading = await asyncio.to_thread(check)
        if not from_this_machine(request):
            reading = for_the_network(reading)
        return web.json_response(reading, headers={'Cache-Control': 'no-store'})

    def busy():
        queue = server.prompt_queue
        return bool(queue is not None and queue.get_current_queue()[0])

    @server.routes.get('/freevideo/env/clean/plan')
    async def clean_plan(request):
        return web.json_response(await asyncio.to_thread(plan), headers={'Cache-Control': 'no-store'})

    lock = asyncio.Lock()

    @server.routes.post('/freevideo/env/clean')
    async def clean_now(request):
        if not may_clean(request):
            return web.json_response(dict(error='local_only'), status=403)
        try:
            body = await request.json()
        except ValueError:
            body = None
        keys = body.get('keys') if isinstance(body, dict) else None
        if not isinstance(keys, list) or not keys or not all(key in ORDER for key in keys):
            return web.json_response(dict(error='keys'), status=400)
        if busy() or lock.locked():
            return web.json_response(dict(error='busy'), status=409)
        try:
            output = folder_paths.get_output_directory()
        except Exception:   # noqa: BLE001
            output = None
        async with lock:
            result = await asyncio.to_thread(clean, keys, output_directory=output,
                                             keep_partial_downloads=body.get('partial_downloads') is not True)
        return web.json_response(result, headers={'Cache-Control': 'no-store'})


# ---- What FreeVideo left behind that it can make again (own_leftovers) ----
#
# The rules: only fixed folders under the
# engine root are looked at, no link, junction or file with another hard link is followed or removed, nothing outside
# the engine root is reached, a download in progress is never touched, and remove() checks every item again against
# a fresh listing before it deletes it. What the launcher already clears at every start (earlier versions, unused
# PyTorch wheels, ComfyUI run folders) is not listed again here.
DAY = 86400
# A download left this long without a change has stopped for good; one in progress writes to it all the time.
STALE_PARTIAL_DAYS = 7
# Install records: the newest this many stay, and every one of the last this many days (whichever keeps more); the
# diagnostic report reads the newest (diagnostics.latest).
RECORDS_KEPT = 10
RECORDS_DAYS = 7
DOWNLOAD_LOCKS = ('model-downloader.lock', 'fast-pack-download.lock')
# Kept beside a partial download (network: where it came from).
SIDECAR = '.source.json'


@dataclass(frozen=True)
class Item:
    rel: str      # path under the engine root, with forward slashes
    bytes: int
    kind: str     # 'partial' | 'failed_copy' | 'setup_run'
    why: str      # why it can go: what makes it again, in words for the log


def _plain_entry(path, root):
    """lstat of path when it is a plain file or folder inside root with one link, else None."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if stat.S_ISLNK(info.st_mode):
        return None
    from .failed_copies import _junction
    if _junction(path):
        return None
    if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
        return None
    if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
        return None
    try:
        resolved = Path(path).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not resolved.is_relative_to(root) or resolved == root:
        return None
    return info


def _tree_bytes(path, root):
    """Bytes of the plain files of a folder; None when any part of it is a link, junction or shared file."""
    total = 0
    for folder, folders, files in os.walk(path, followlinks=False):
        for name in folders + files:
            info = _plain_entry(os.path.join(folder, name), root)
            if info is None:
                return None
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
    return total


def _downloads_running(root):
    """A download holds one of its locks here: leave every partial file alone."""
    from .locking import runtime_lock
    for path in [root / name for name in DOWNLOAD_LOCKS] + [root / 'downloads' / name for name in DOWNLOAD_LOCKS]:
        if not path.exists():
            continue  # never create a lock only to look
        try:
            with runtime_lock(path, inherit=False):
                pass
        except BlockingIOError:
            return True
        except OSError:
            return True
    return False


def leftovers(engine_root, *, now=None):
    """[Item] FreeVideo can remove from engine_root now, largest first. Lists only; removes nothing."""
    from .download_parts import NAMES
    from .failed_copies import _SUFFIX
    root = Path(engine_root).resolve()
    now = time.time() if now is None else now
    found = []
    downloads = root / 'downloads'
    if _plain_entry(downloads, root) is not None and not _downloads_running(root):
        for folder, folders, files in os.walk(downloads, followlinks=False):
            folders[:] = [name for name in folders if _plain_entry(os.path.join(folder, name), root) is not None]
            for name in files:
                path = Path(folder) / name
                info = _plain_entry(path, root)
                if info is None or not stat.S_ISREG(info.st_mode):
                    continue
                rel = path.relative_to(root).as_posix()
                if name.endswith('.partial' + SIDECAR):
                    continue  # listed with its partial download, never alone
                if re.search(_SUFFIX.pattern + r'$', name):
                    found.append(Item(rel, info.st_size, 'failed_copy',
                                      'a copy that failed its check, kept only for diagnosis; downloaded again if needed'))
                elif name.endswith('.partial') and now - info.st_mtime >= STALE_PARTIAL_DAYS * DAY:
                    found.append(Item(rel, info.st_size, 'partial',
                                      'a download unchanged for %d days; started again if needed' % STALE_PARTIAL_DAYS))
                    # What the download kept beside it (where it came from) goes with it.
                    side = path.with_name(name + SIDECAR)
                    side_info = _plain_entry(side, root)
                    if side_info is not None and stat.S_ISREG(side_info.st_mode):
                        found.append(Item(side.relative_to(root).as_posix(), side_info.st_size, 'partial',
                                          'the record of a download listed with it'))
                elif re.search(r'\.partial' + NAMES.pattern, name) and now - info.st_mtime >= STALE_PARTIAL_DAYS * DAY:
                    found.append(Item(rel, info.st_size, 'partial', 'a part of a download unchanged for %d days' % STALE_PARTIAL_DAYS))
    runs = root / 'setup-runs'
    if _plain_entry(runs, root) is not None:
        try:
            entries = sorted((entry for entry in runs.iterdir() if entry.is_dir()), key=lambda entry: entry.name, reverse=True)
        except OSError:
            entries = []
        for index, entry in enumerate(entries):
            info = _plain_entry(entry, root)
            if info is None or index < RECORDS_KEPT or now - info.st_mtime < RECORDS_DAYS * DAY:
                continue
            size = _tree_bytes(entry, root)
            if size is not None:
                found.append(Item(entry.relative_to(root).as_posix(), size, 'setup_run',
                                  'the record of an earlier install or repair; the newest stay'))
    return sorted(found, key=lambda item: -item.bytes)


def _clear_read_only(path, root):
    """Take the read-only mark off a plain file inside root (Windows' attribute, elsewhere the owner's write bit);
    True when it had one."""
    info = _plain_entry(path, root)
    if info is None or not stat.S_ISREG(info.st_mode):
        return False
    if sys.platform == 'win32':
        attributes = getattr(info, 'st_file_attributes', 0)
        if not attributes & stat.FILE_ATTRIBUTE_READONLY:
            return False
    elif info.st_mode & stat.S_IWUSR:
        return False
    os.chmod(path, info.st_mode | stat.S_IWUSR)
    return True


def _writable_and_again(root):
    """rmtree's onerror: a read-only file in a listed folder loses the mark and is removed; anything else stops."""
    def again(function, path, error):
        if function in (os.unlink, os.remove) and _clear_read_only(path, root):
            function(path)
            return
        raise error[1]
    return again


@dataclass(frozen=True)
class Result:
    rel: str
    bytes: int
    removed: bool
    reason: str | None = None


def remove(engine_root, items, *, now=None):
    """Remove the items that are still on a fresh listing of engine_root, one by one; [Result].

    items say what the caller wants removed, never what may be: each is looked up again by its rel in a listing made
    now, and goes only if it is there with the same kind. One that cannot be removed is skipped and counted."""
    import shutil
    root = Path(engine_root).resolve()
    current = {item.rel: item for item in leftovers(root, now=now)}
    results = []
    for wanted in items:
        rel = wanted.rel if isinstance(wanted, Item) else str(wanted)
        item = current.get(rel)
        if item is None or (isinstance(wanted, Item) and wanted.kind != item.kind):
            results.append(Result(rel, 0, False, 'no longer listed'))
            continue
        path = root / item.rel
        info = _plain_entry(path, root)
        if info is None:
            results.append(Result(rel, 0, False, 'changed since it was listed'))
            continue
        try:
            if stat.S_ISDIR(info.st_mode):
                size = _tree_bytes(path, root)
                if size is None:
                    results.append(Result(rel, 0, False, 'changed since it was listed'))
                    continue
                try:
                    shutil.rmtree(path, onerror=_writable_and_again(root))
                except OSError as error:
                    # Part of the folder may be gone: what went is what was there less what is left.
                    left = _tree_bytes(path, root) if path.exists() else 0
                    results.append(Result(rel, max(0, size - (left or 0)) if left is not None else 0, False,
                                          'in_use' if isinstance(error, PermissionError) else type(error).__name__))
                    continue
            else:
                size = info.st_size
                try:
                    os.unlink(path)
                except PermissionError:
                    # A listed file marked read-only: FreeVideo's own, so the mark goes and the file with it (the
                    # permissions themselves are never changed). Still refused: in use, skipped.
                    if not _clear_read_only(path, root):
                        raise
                    os.unlink(path)
        except OSError as error:
            results.append(Result(rel, 0, False, 'in_use' if isinstance(error, PermissionError) else type(error).__name__))
            continue
        results.append(Result(rel, size, True))
    removed = [row for row in results if row.removed]
    # bytes counts what went, a folder removed in part included.
    logging.getLogger(__name__).info('One-click clean removed %d of %d items, %d bytes: %s', len(removed), len(results),
                                     sum(row.bytes for row in results),
                                     json.dumps([asdict(row) for row in results])[:4000])
    return results


# ---- The plan and the clean (sections 2 and 3) ----
# Order of a clean: FreeVideo's own idle models first (their memory is the largest and comes back at once), then its
# files, then other programs' idle memory.
ORDER = ('engine_cache', 'own_leftovers', 'trim_others')
# Trimming moves a program's pages to the modified list first; they count as available once written to the page file.
# Measured on a Windows runner: +0.3 GB at once, +1.2 GB after 5 s, of 2 GB trimmed.
SETTLE_SECONDS = 5.
TRIM_SHARE = .5   # of the trimmed working sets, what the plan says may come free ("about")
FASTER_AFTER_BYTES = GiB   # trimmed memory that changes the next plan
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_SET_QUOTA = 0x0100


def engine_cache_bytes():
    """(memory, graphics memory) bytes FreeVideo's idle video workers would give back, or None when they hold none."""
    from .tasks.engine_executor import pool
    cards = pool()
    found = [value for value in (own_cache_bytes(), cards.held_bytes() if cards is not None else None) if value]
    return (sum(value[0] for value in found), sum(value[1] for value in found)) if found else None


def own_cache_bytes():
    """engine_cache_bytes of this process's own idle video worker (with several cards each has a process of its own)."""
    from .resident_process import ENV, OWNER, status
    endpoint = OWNER.endpoint
    state = status({ENV: str(endpoint)}) if endpoint else None
    if not state or not state.get('idle'):
        return None
    ram, gpu = state.get('reclaimable_ram_bytes'), state.get('reclaimable_gpu_bytes')
    ram = ram if type(ram) is int and ram > 0 else 0
    gpu = gpu if type(gpu) is int and gpu > 0 else 0
    return (ram, gpu) if ram or gpu else None


def gpu_used(device=None, card=None):
    """Bytes in use on the card (every program's), or None without NVML; with several cards, on all of them.

    device None without a card pool: `card` when given, else the current card as check() decides it."""
    from .background_room import Gpu
    if device is None:
        from .tasks.engine_executor import pool
        cards = pool()
        if cards is not None:
            used = [gpu_used(uuid) for uuid in cards.cards]
            return None if None in used else sum(used)
        device = _card_or_first() if card is None else card
    gpu = Gpu(device)
    try:
        memory = gpu.memory()
    finally:
        gpu.close()
    return memory[0] if memory else None


def release_engine_cache():
    """What was given back counts, though another card may be at work (its models stay)."""
    from .tasks.engine_executor import release_idle
    answer = release_idle('clean')
    return dict(answer, released=answer['released'] or any(row['released'] for row in answer.get('cards') or ()))


def _foreground_family(table):
    """The process tree of the window in front (the browser showing FreeVideo when the button is pressed)."""
    import ctypes
    from .background_room import family
    user32 = ctypes.windll.user32
    window = user32.GetForegroundWindow()
    if not window:
        return set()
    pid = ctypes.c_ulong()
    user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
    if not pid.value:
        return set()
    # The browser's main process may have been started by another of its processes: go up while the name matches.
    import psutil
    root = pid.value
    try:
        name = psutil.Process(root).name()
        while True:
            parent = table.get(root)
            if not parent or psutil.Process(parent).name() != name:
                break
            root = parent
    except psutil.Error:
        pass
    return family(root, table)


def trim_candidates(engine_root=None):
    """{pid: working set bytes} of the processes trim_others would trim: Windows only, the same user's, in this
    session, not FreeVideo's, not the window in front and its process tree. {} elsewhere."""
    if sys.platform != 'win32':
        return {}
    import ctypes
    import psutil
    from .background_room import parents
    table = parents()
    skip = own_processes(table, roots=[engine_root] if engine_root else ()) | _foreground_family(table)
    session = ctypes.c_ulong()
    kernel32 = ctypes.windll.kernel32
    kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
    mine = psutil.Process().username()
    found = {}
    for process in psutil.process_iter(['pid', 'username', 'memory_info']):
        info = process.info
        if info['pid'] in skip or info['pid'] in (0, 4) or info.get('username') != mine or info.get('memory_info') is None:
            continue
        theirs = ctypes.c_ulong()
        if not kernel32.ProcessIdToSessionId(info['pid'], ctypes.byref(theirs)) or theirs.value != session.value:
            continue   # services run in session 0
        found[info['pid']] = info['memory_info'].rss
    return found


def trim_others(pids):
    """EmptyWorkingSet on each pid this user may open; (trimmed, refused) counts. Nothing is ended or suspended: a
    program reads its pages back when it uses them."""
    import ctypes
    kernel32, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
    kernel32.OpenProcess.restype = ctypes.c_void_p
    trimmed = refused = 0
    for pid in pids:
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SET_QUOTA, False, pid)
        if not handle:
            refused += 1
            continue
        try:
            if psapi.EmptyWorkingSet(ctypes.c_void_p(handle)):
                trimmed += 1
            else:
                refused += 1
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    return trimmed, refused


def plan(*, engine_root=None):
    """{'actions': [{key, kind, bytes_est, ...}]}: what a clean can do now, in the order it does it."""
    from .paths import data_root
    engine_root = engine_root or data_root()
    actions = []
    cache = _part('engine cache', engine_cache_bytes)
    if cache:
        actions.append(dict(key='engine_cache', kind='memory', bytes_est=cache[0], vram_bytes_est=cache[1]))
    items = _part('leftovers', lambda: leftovers(engine_root)) or []
    if items:
        # Partial downloads are listed apart: removing one means downloading it from the start again.
        partial = sum(item.bytes for item in items if item.kind == 'partial')
        actions.append(dict(key='own_leftovers', kind='disk', bytes_est=sum(item.bytes for item in items),
                            partial_download_bytes=partial))
    candidates = _part('trim candidates', lambda: trim_candidates(engine_root)) or {}
    if candidates:
        actions.append(dict(key='trim_others', kind='memory', bytes_est=int(sum(candidates.values()) * TRIM_SHARE),
                            programs=len(candidates)))
    # Whether "the next generation will be faster after a clean" may be said (from measurements): only
    # when other programs' memory can be trimmed (Windows) and enough of it to let the plan keep more in memory. The
    # engine's own cache is freed by the plan anyway (about 1 s) and deleting files does not change speed.
    trimmed = next((row['bytes_est'] for row in actions if row['key'] == 'trim_others'), 0)
    return dict(actions=actions, faster_after=trimmed >= FASTER_AFTER_BYTES)


def clean(keys, *, engine_root=None, output_directory=None, sleep=time.sleep,
          keep_partial_downloads=True):
    """Do the actions named in keys, in ORDER; {'actions': [{key, done, bytes_freed}], 'before', 'after'}.

    Everything is decided again here, not taken from an earlier plan: the files from a fresh listing, the programs
    from a fresh reading. Memory freed is measured, about SETTLE_SECONDS after the last action, as the difference
    between the checks before and after; disk freed is what was removed."""
    from .paths import data_root
    engine_root = engine_root or data_root()
    keys = [key for key in ORDER if key in set(keys)]
    # Decided once: work starting or ending during the clean must not make the two readings read different cards.
    card = _card_or_first()
    before = check(engine_root=engine_root, device=card)
    free_before = _part('memory', memory_reading)
    used_before = None
    rows = []
    for key in keys:
        row = dict(key=key, done=False, bytes_freed=0)
        try:
            if key == 'engine_cache':
                used_before = _part('card memory', lambda: gpu_used(card=card))
                row['done'] = bool(release_engine_cache().get('released'))
            elif key == 'own_leftovers':
                items = [item for item in leftovers(engine_root)
                         if not (keep_partial_downloads and item.kind == 'partial')]
                results = remove(engine_root, items)
                row.update(done=all(result.removed for result in results), bytes_freed=sum(r.bytes for r in results),
                           skipped=sum(1 for result in results if not result.removed))
            elif key == 'trim_others':
                trimmed, refused = trim_others(trim_candidates(engine_root))
                row.update(done=trimmed > 0, programs=trimmed, skipped=refused)
        except Exception:   # noqa: BLE001 - one action failing leaves the others
            logging.getLogger(__name__).warning('One-click clean: %s failed', key, exc_info=True)
        rows.append(row)
    if any(row['key'] in ('engine_cache', 'trim_others') for row in rows):
        sleep(SETTLE_SECONDS)
    free_after = _part('memory', memory_reading)
    for row in rows:
        if row['key'] == 'engine_cache' and row['done'] and used_before is not None:
            used_after = _part('card memory', lambda: gpu_used(card=card))
            if used_after is not None:
                # The card's memory in use before the release and after settling, measured: what it gave back.
                row['vram_bytes_freed'] = max(0, used_before - used_after)
    after = check(engine_root=engine_root, device=card)
    # Measured in bytes, not from the checks' figures (rounded to 0.1 GB for the page).
    gained = (max(0, free_after[0] - free_before[0]) if free_before is not None and free_after is not None
              else None)
    memory_rows = [row for row in rows if row['key'] in ('engine_cache', 'trim_others') and row['done']]
    if memory_rows and gained is not None:
        # The memory actions are measured together: the last of them carries the gain.
        memory_rows[-1]['bytes_freed'] = gained
    return dict(actions=rows, before=before, after=after)
