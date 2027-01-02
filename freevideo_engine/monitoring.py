"""Whole-device NVML sampling; values include driver reservations."""
import bisect
from collections import deque
import csv
import ctypes
import errno
import json
import os
import re
import sys
from pathlib import Path
import threading
import time
import tempfile
from . import shared_file
from .system import windows
from .long_paths import io_path, plain_data


def load_ledger(path, *, retain=True):
    """Read a verification ledger; a missing, unreadable or non-object file counts as empty.

    A ledger only caches what was verified, so damage (for example a file zero-filled
    by a power loss) must lead to a fresh check, never to a failed install or run.
    A damaged file is renamed to ``<name>.corrupt-<date>`` so it stays available for
    diagnosis; ``retain=False`` leaves it in place for read-only callers."""
    path = io_path(path)
    try:
        value = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
        if isinstance(value, dict):
            return value
    except (OSError, ValueError):
        pass
    if retain and path.is_file():
        try:
            kept = path.with_name(path.name + '.corrupt-' + time.strftime('%Y%m%d'))
            if not kept.exists():
                path.replace(kept)
        except OSError:
            pass
    return {}


def save(path, value, *, staging=None, plain_paths=True, durable=False):
    path = io_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Unique, closed staging file; Windows readers/antivirus may briefly hold
    # the destination. Keep the previous good report and the failed staging file.
    # ``staging`` names it for a caller whose folder cannot take a longer name
    # than the file itself.
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n',
            prefix=path.name + '.' if staging is None else staging, suffix='.tmp',
            dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(json.dumps(plain_data(value) if plain_paths else value, ensure_ascii=False, indent=2) + '\n')
        if durable:
            # Without this, a power loss after the replace can leave a zero-filled file.
            stream.flush()
            os.fsync(stream.fileno())
    for attempt in range(8):
        try:
            temporary.replace(path)
            return
        except PermissionError:
            if not windows() or attempt == 7:
                raise
            time.sleep(.1 * (attempt + 1))


def replace_bytes(path, data, *, temporary):
    """Put `data` in place of `path` by way of `temporary` beside it; a power loss leaves the former file or this one."""
    with open(temporary, 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    shared_file.replace(temporary, path)


def on_disk(*paths, tries=shared_file.TRIES):
    """Return once these files, all in one folder, would be there after a power loss: until then a file just written, and its
    name, may be in the computer's memory only. Raises OSError when the disk does not say so. `tries`: of shared_file, for a large file,
    which an antivirus looks at for longer."""
    from .shared_file import patiently
    for path in paths:
        # Windows does this only for a file opened for writing, which an antivirus looking at a new file refuses for a moment.
        with patiently(lambda: open(io_path(path), 'r+b' if windows() else 'rb'), tries=tries) as stream:
            _to_disk(stream.fileno())
    if paths and not windows():                          # Windows keeps the name with the file
        folder = os.open(io_path(paths[0]).parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        except OSError as error:
            if error.errno not in (errno.EINVAL, errno.ENOTSUP):        # some network folders have no such thing
                raise
        finally:
            os.close(folder)


def _to_disk(descriptor):
    if sys.platform == 'darwin':
        import fcntl
        try:
            fcntl.fcntl(descriptor, fcntl.F_FULLFSYNC)      # fsync there leaves it in the disk's own memory
            return
        except OSError:
            pass                                            # a disk that has no such thing
    os.fsync(descriptor)


class Memory(ctypes.Structure):
    _fields_ = [('total', ctypes.c_ulonglong), ('free', ctypes.c_ulonglong),
               ('used', ctypes.c_ulonglong)]


class Utilization(ctypes.Structure):
    _fields_ = [('gpu', ctypes.c_uint), ('memory', ctypes.c_uint)]


class Activity:
    """Constant-space driver observations; unsupported sensors remain unknown."""
    fields = ('gpu_util_percent', 'temperature_c', 'power_mw', 'sm_clock_mhz', 'memory_clock_mhz')
    clock_reasons = {'sw_power_cap': 0x04, 'hw_slowdown': 0x08,
                     'sw_thermal': 0x20, 'hw_thermal': 0x40, 'hw_power_brake': 0x80}

    def __init__(self):
        self.samples = 0
        self.values = {}
        self.reason_samples = 0
        self.reason_counts = {key: 0 for key in self.clock_reasons}
        self.reason_mask = 0

    def add(self, util, auxiliary, reasons):
        self.samples += 1
        for name, value in zip(self.fields, (util, *auxiliary)):
            if type(value) not in (int, float) or not 0 <= value < float('inf'):
                continue
            row = self.values.setdefault(name, dict(samples=0, total=0, minimum=value, maximum=value))
            row['samples'] += 1
            row['total'] += value
            row['minimum'] = min(row['minimum'], value)
            row['maximum'] = max(row['maximum'], value)
        if type(reasons) is int and reasons >= 0:
            self.reason_samples += 1
            self.reason_mask |= reasons
            for key, mask in self.clock_reasons.items():
                self.reason_counts[key] += bool(reasons & mask)

    def result(self):
        result = dict(samples=self.samples, clock_reason_samples=self.reason_samples)
        for name, row in self.values.items():
            result[name] = dict(samples=row['samples'], minimum=row['minimum'], maximum=row['maximum'],
                                mean=row['total']/row['samples'])
        if self.reason_samples:
            result['clock_reason_mask'] = self.reason_mask
            result['clock_reason_counts'] = dict(self.reason_counts)
        return result


def thermal_slowdown(measured, *, share=.5, clock_ratio=.7, minimum_samples=200):
    """The worker's busy time held back by driver thermal slowdown, or None.

    Counted only when thermal reasons cover at least `share` of the busy
    samples and the mean SM clock stays below `clock_ratio` of the highest
    one observed, so a brief hot spell or a normal power cap is not reported.
    """
    busy = measured.get('busy_activity') if isinstance(measured, dict) else None
    if not isinstance(busy, dict):
        return None
    samples = _count(busy.get('clock_reason_samples'))
    counts = busy.get('clock_reason_counts')
    counts = counts if isinstance(counts, dict) else {}
    clock = busy.get('sm_clock_mhz')
    clock = clock if isinstance(clock, dict) else {}
    mean, peak = _count(clock.get('mean')), _count(clock.get('maximum'))
    if samples < minimum_samples or not mean or not peak:
        return None
    thermal = min(samples, max(_count(counts.get('sw_thermal')), _count(counts.get('hw_thermal'))))
    if thermal < share * samples or mean > clock_ratio * peak:
        return None
    temperature = busy.get('temperature_c')
    temperature = temperature.get('mean') if isinstance(temperature, dict) else None
    return dict(share=round(thermal / samples, 3), sm_clock_mean_mhz=round(mean), sm_clock_max_mhz=round(peak),
                temperature_mean_c=round(temperature, 1) if type(temperature) in (int, float) and 0 <= temperature <= 1000 else None)


# A module FreeVideo starts a helper with: processes.module_command, `-m` or the AppImage's --freevideo-module.
FREEVIDEO_MODULE = re.compile(r'freevideo_engine(\.[A-Za-z_][A-Za-z0-9_]*)+\Z')


def started_module(command):
    """The freevideo_engine module a command line runs, or None.

    `python -m module`, the Linux AppImage's `--freevideo-module module`, or
    processes.module_command's `python -c <runpy code> <source> module`.
    Windows' process_host wrapper is such a module too, so the helper it
    holds is found as its descendant. A third-party node's script is not."""
    command = [str(part) for part in command or ()]
    for index, part in enumerate(command[:-1]):
        if part in ('-m', '--freevideo-module'):
            module = command[index + 1]
            break
        if part == '-c':
            module = command[index + 3] if 'runpy.run_module' in command[index + 1] and len(command) > index + 3 else None
            break
    else:
        return None
    return module if module and FREEVIDEO_MODULE.match(module) else None


def process_command(pid):
    """A process's command line, or None when it is gone or cannot be read (read again at every refresh, so a
    reused process id is judged by its new command)."""
    try:
        import psutil
        return psutil.Process(pid).cmdline()
    except Exception:
        return None


def power_limited(measured, *, share=.25, clock_ratio=.7, minimum_samples=200):
    """The worker's busy time held back by the driver's power limit, or None.

    A desktop card often sits at its power limit near its full clock; that is
    normal and not reported. Counted only when the power-limit reasons cover
    at least `share` of the busy samples and the mean SM clock stays below
    `clock_ratio` of the highest one observed (a laptop or small system whose
    power limit is lowered on battery, in a power-saving mode or to keep its
    case cool). A run thermal_slowdown already names gives None: one note.
    `share` in the result is the part of the busy time held at the limit; the
    page's note gives the mean clock as a share of the peak instead.
    """
    if thermal_slowdown(measured) is not None:
        return None
    busy = measured.get('busy_activity') if isinstance(measured, dict) else None
    if not isinstance(busy, dict):
        return None
    samples = _count(busy.get('clock_reason_samples'))
    counts = busy.get('clock_reason_counts')
    counts = counts if isinstance(counts, dict) else {}
    clock = busy.get('sm_clock_mhz')
    clock = clock if isinstance(clock, dict) else {}
    mean, peak = _count(clock.get('mean')), _count(clock.get('maximum'))
    if samples < minimum_samples or not mean or not peak:
        return None
    limited = min(samples, max(_count(counts.get('sw_power_cap')), _count(counts.get('hw_power_brake'))))
    if limited < share * samples or mean > clock_ratio * peak:
        return None
    power = busy.get('power_mw')
    power = power.get('mean') if isinstance(power, dict) else None
    return dict(share=round(limited / samples, 3), sm_clock_mean_mhz=round(mean), sm_clock_max_mhz=round(peak),
                power_mean_w=round(power / 1000, 1) if type(power) in (int, float) and 0 <= power <= 1e7 else None)


class OtherPrograms:
    """Other programs' share of the GPU's cores while a worker computes.

    A game, a browser tab or another generation on the same GPU slows every
    step, yet the device still reads fully busy at its full clock, exactly as
    when the worker has it alone. NVML's per-process samples tell the two
    apart where the driver reports them. Our processes are the one that
    monitors, the worker and their descendants. With `host`, the FreeVideo
    process that started this request, the processes under it that FreeVideo
    started by a known entry (a freevideo_engine module: the prompt model,
    pictures, music, an idle encoder) and their descendants are FreeVideo's
    other work, counted apart from other programs. Anything else under the
    host, such as a third-party node's child process, and the host itself
    stay other programs. Windows gives no per-process graphics memory, so
    only shares of the cores are kept. Constant space: counts and sums over
    the checks made while the worker was computing.
    """
    seconds = 1.
    refresh_seconds = 5.
    share_percent = 20
    # The worker's own share below which a check is not counted: while it
    # loads files, another program's work delays nothing of ours.
    own_percent = 15
    failures_allowed = 5

    def __init__(self, lib, handle, pid=None, host=None):
        self.lib, self.handle, self.pid, self.host = lib, handle, pid, host
        self.since = int(time.time() * 1e6)
        self.ours, self.seen, self.helpers = set(), set(), set()
        self.checked = self.refreshed = 0.
        self.supported = None
        self.own_reported = False
        self.failures = 0
        self.checks = self.shared = 0
        self.other_total = self.own_total = self.other_peak = 0.
        self.helper_shared = 0
        self.helper_total = self.helper_peak = 0.
        # FreeVideo's other work in the last counted check, for the sample file.
        self.last_helpers = None

    def read(self):
        """{pid: mean % of cores} over the sample periods newer than the last ones read; None when unavailable.

        The driver leaves a process out of a period in which it did nothing,
        so the mean is over the periods the busiest reporter has, not over a
        process's own rows.
        """
        from .background_room import UtilizationSample, NOT_FOUND, INSUFFICIENT_SIZE
        function = getattr(self.lib, 'nvmlDeviceGetProcessUtilization', None)
        if function is None:
            return None
        count = ctypes.c_uint(0)
        rc = function(self.handle, None, ctypes.byref(count), ctypes.c_ulonglong(self.since))
        if rc == NOT_FOUND:
            return {}
        if rc != INSUFFICIENT_SIZE:
            return None
        count = ctypes.c_uint(count.value + 16)
        rows = (UtilizationSample * count.value)()
        rc = function(self.handle, rows, ctypes.byref(count), ctypes.c_ulonglong(self.since))
        if rc == NOT_FOUND:
            return {}
        if rc:
            return None
        totals, periods = {}, {}
        for row in rows[:count.value]:
            if row.sm <= 100:
                totals[row.pid] = totals.get(row.pid, 0) + row.sm
                periods[row.pid] = periods.get(row.pid, 0) + 1
            self.since = max(self.since, row.timestamp)
        number = max(periods.values(), default=1)
        return {pid: total / number for pid, total in totals.items()}

    def refresh(self):
        """A worker must never turn into another program for want of a process list: the last known ones stay ours.

        One listing serves every family; a process is never both ours and FreeVideo's other work."""
        from .background_room import family, parents
        try:
            table = parents()
            self.ours = family(os.getpid(), table) | (family(self.pid, table) if self.pid else set())
        except OSError:
            self.ours = self.ours or {pid for pid in (os.getpid(), self.pid) if pid}
            self.helpers -= self.ours
            return
        if self.host:
            try:
                self.helpers = self.freevideo_work(table) - self.ours
            except OSError:
                self.helpers -= self.ours  # The last known ones stay FreeVideo's.

    def freevideo_work(self, table):
        """The processes under the host that FreeVideo started by a known entry, with their descendants."""
        from .background_room import family
        work = set()
        for pid in family(self.host, table) - {self.host} - self.ours:
            if started_module(process_command(pid)) is not None:
                work |= family(pid, table)
        return work

    def check(self, util):
        """Read once a second; count the reading when the worker is computing on a busy device.

        Returns the other programs' share of the cores in percent for a reading that was counted, else None;
        FreeVideo's other work in that reading is left in `last_helpers`.
        """
        self.last_helpers = None
        now = time.monotonic()
        if self.supported is False or now - self.checked < self.seconds:
            return None
        self.checked = now
        found = self.read()
        if found is None:
            self.failures += 1
            if self.supported is None and self.failures >= self.failures_allowed:
                self.supported = False
            return None
        self.supported = True
        if not found or util is None or util < 50:
            return None
        # A process we have not seen may be a child the worker just started.
        if now - self.refreshed >= self.refresh_seconds or any(pid not in self.seen for pid in found):
            self.refresh()
            self.refreshed, self.seen = now, set(found)
        other = min(100., sum(value for pid, value in found.items() if pid not in self.ours and pid not in self.helpers))
        helpers = min(100., sum(value for pid, value in found.items() if pid in self.helpers and pid not in self.ours))
        own = min(100., sum(value for pid, value in found.items() if pid in self.ours))
        self.own_reported = self.own_reported or own > 0
        if not self.own_reported:
            # Some drivers report no samples for a compute process: what the
            # device did beyond the other programs was the worker's.
            own = max(0., util - other - helpers)
        if own < self.own_percent:
            return None
        self.checks += 1
        self.shared += other >= self.share_percent
        self.other_total += other
        self.own_total += own
        self.other_peak = max(self.other_peak, other)
        if self.host:
            self.helper_shared += helpers >= self.share_percent
            self.helper_total += helpers
            self.helper_peak = max(self.helper_peak, helpers)
            self.last_helpers = helpers
        return other

    def result(self):
        result = dict(supported=bool(self.supported), own_reported=self.own_reported, checks=self.checks,
                      shared_checks=self.shared, check_seconds=self.seconds, share_percent=self.share_percent)
        if self.checks:
            result.update(other_mean_percent=self.other_total / self.checks, other_peak_percent=self.other_peak,
                          own_mean_percent=self.own_total / self.checks)
        if self.host:
            result.update(helpers_counted=True, helpers_shared_checks=self.helper_shared)
            if self.checks:
                result.update(helpers_mean_percent=self.helper_total / self.checks, helpers_peak_percent=self.helper_peak)
        return result


def shared_gpu(measured, *, share=.5, minimum_checks=30, who='other'):
    """Other programs holding a real part of the GPU for most of the time the worker computed, or None.

    Counted only when they took at least `share_percent` of the cores in at
    least `share` of the checks, so a desktop that draws now and then or a
    short video is not reported. `who='helpers'` asks the same of FreeVideo's
    other work (OtherPrograms with a host); the result then holds
    helpers_mean_percent.
    """
    programs = measured.get('other_programs') if isinstance(measured, dict) else None
    if not isinstance(programs, dict):
        return None
    shared_key = 'shared_checks' if who == 'other' else who + '_shared_checks'
    checks, shared, mean = (programs.get(key) for key in ('checks', shared_key, who + '_mean_percent'))
    if (any(type(value) not in (int, float) for value in (checks, shared, mean))
            or not minimum_checks <= checks <= 1e9 or not 0 <= shared <= checks or not 0 <= mean <= 100
            or shared < share * checks):
        return None
    return {'share': round(shared / checks, 3), who + '_mean_percent': round(mean)}


# Other programs' mean share of the GPU, in percent, from which the result says so:
# the run took at least about a quarter longer than with the GPU to itself.
SHARED_NOTE_PERCENT = 20


def shared_gpu_note(measured):
    """{other_mean_percent, helpers_mean_percent} for the note under a result, either or both, or None.

    Each is given when it averaged at least SHARED_NOTE_PERCENT of the GPU,
    and shared_gpu holds for it: at least 30 checks, using at least 20% in at
    least half of them. Other programs and FreeVideo's other work are said
    apart, so the note never asks a user to close FreeVideo's own work.
    """
    note = {}
    for who in ('other', 'helpers'):
        if shared_gpu(measured, who=who) is not None:
            mean = measured['other_programs'][who + '_mean_percent']
            if mean >= SHARED_NOTE_PERCENT:
                note[who + '_mean_percent'] = mean
    return note or None


def _count(value):
    return value if type(value) in (int, float) and 0 <= value <= 1e12 else 0


def combined(rows):
    """Several attempts' busy-time clock reasons and other programs' checks as one observation.

    Only what thermal_slowdown, power_limited and shared_gpu read: counts add up, means are
    weighted by their samples and peaks are the highest.
    """
    result = {}
    busy = [row['busy_activity'] for row in rows if isinstance(row.get('busy_activity'), dict)]
    if busy:
        merged = dict(clock_reason_samples=sum(_count(item.get('clock_reason_samples')) for item in busy),
                      clock_reason_counts={key: sum(_count(item['clock_reason_counts'].get(key)) for item in busy
                                                    if isinstance(item.get('clock_reason_counts'), dict))
                                           for key in Activity.clock_reasons})
        for field in ('sm_clock_mhz', 'temperature_c', 'power_mw'):
            parts = [(item[field], _count(item[field].get('samples')) or _count(item.get('clock_reason_samples')))
                     for item in busy if isinstance(item.get(field), dict) and _count(item[field].get('mean'))]
            weight = sum(samples for _, samples in parts)
            if weight:
                merged[field] = dict(mean=sum(_count(part.get('mean')) * samples for part, samples in parts) / weight,
                                     maximum=max(_count(part.get('maximum')) for part, _ in parts))
        result['busy_activity'] = merged
    programs = [row['other_programs'] for row in rows if isinstance(row.get('other_programs'), dict)]
    if programs:
        counted = [(item, _count(item.get('checks'))) for item in programs]
        checks = sum(number for _, number in counted)
        merged = dict(supported=any(item.get('supported') is True for item in programs),
                      own_reported=any(item.get('own_reported') is True for item in programs),
                      checks=checks, shared_checks=sum(_count(item.get('shared_checks')) for item in programs))
        if checks:
            merged.update(other_mean_percent=sum(_count(item.get('other_mean_percent')) * number for item, number in counted) / checks,
                          other_peak_percent=max(_count(item.get('other_peak_percent')) for item in programs),
                          own_mean_percent=sum(_count(item.get('own_mean_percent')) * number for item, number in counted) / checks)
        helped = [(item, number) for item, number in counted if item.get('helpers_counted') is True]
        if helped:
            # Only attempts that told FreeVideo's other work apart; their checks are the mean's weight.
            weight = sum(number for _, number in helped)
            merged.update(helpers_counted=True,
                          helpers_shared_checks=sum(_count(item.get('helpers_shared_checks')) for item, _ in helped))
            if weight:
                merged.update(helpers_mean_percent=sum(_count(item.get('helpers_mean_percent')) * number
                                                       for item, number in helped) / weight,
                              helpers_peak_percent=max(_count(item.get('helpers_peak_percent')) for item, _ in helped))
        result['other_programs'] = merged
    return result


def worker_gpu(report):
    """The video worker's GPU telemetry for a whole request, or None.

    A request's report keeps it in `resources.gpu` and a written diagnostic
    report in `memory.video.gpu`, but that is the last attempt's alone: after
    a retry that only decodes, the attempt that sampled is in
    `resource_attempts`. Several attempts are combined, so a share of the
    request's busy time is a share of all of it.
    """
    report = report if isinstance(report, dict) else {}
    attempts = report.get('resource_attempts')
    rows = [row['resources']['gpu'] for row in attempts if isinstance(row, dict) and isinstance(row.get('resources'), dict)
            and isinstance(row['resources'].get('gpu'), dict) and row['resources']['gpu']] if isinstance(attempts, list) else []
    if len(rows) > 1:
        return combined(rows)
    video = report.get('memory').get('video') if isinstance(report.get('memory'), dict) else None
    for section in (report.get('resources'), video):
        if isinstance(section, dict) and isinstance(section.get('gpu'), dict) and section['gpu']:
            return section['gpu']
    return None


def nvml_device(device=None):
    """Initialize NVML and select one GPU by UUID or index; returns (library, handle, device)."""
    if windows():
        candidates = [Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/nvml.dll',
                      Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'NVIDIA Corporation/NVSMI/nvml.dll']
        library = next((p for p in candidates if p.is_file()), None)
        if library is None:
            raise RuntimeError('NVML DLL is missing from the NVIDIA driver installation; repair the driver and rerun test.')
        lib = ctypes.CDLL(str(library))
    else:
        lib = ctypes.CDLL('libnvidia-ml.so.1')
    rc = lib.nvmlInit_v2()
    if rc:
        raise RuntimeError(f'NVML initialization returned {rc}')
    handle = ctypes.c_void_p()
    device = str(device if device is not None else os.environ.get('CUDA_VISIBLE_DEVICES', '0').split(',')[0])
    if device.startswith('GPU-'):
        rc = lib.nvmlDeviceGetHandleByUUID(device.encode(), ctypes.byref(handle))
    else:
        rc = lib.nvmlDeviceGetHandleByIndex_v2(int(device), ctypes.byref(handle))
    if rc:
        lib.nvmlShutdown()
        raise RuntimeError(f'NVML could not select {device}: {rc}')
    return lib, handle, device


class DeviceMemory:
    """Whole-device memory in use by every process, read on demand.

    Windows' per-process budget and CUDA's free memory leave out what other
    applications hold until the device is already full; NVML counts them.
    """
    def __init__(self, device=None):
        self.lib, self.handle, self.device = nvml_device(device)

    def sample(self):
        m = Memory()
        rc = self.lib.nvmlDeviceGetMemoryInfo(self.handle, ctypes.byref(m))
        if rc:
            raise RuntimeError(f'NVML memory read returned {rc}')
        if m.used > m.total or not m.total:
            raise RuntimeError('Driver returned unavailable NVML device memory')
        return dict(used_bytes=m.used, total_bytes=m.total)

    def close(self):
        lib, self.lib = self.lib, None
        if lib is not None:
            lib.nvmlShutdown()


NOT_SUPPORTED = 3  # NVML_ERROR_NOT_SUPPORTED


def shared_memory():
    """(used, total) of the one memory a GB10 (DGX Spark) keeps for the card and the system together: its driver answers
    NOT_SUPPORTED when asked for the card's own. None off Linux, where the two are kept apart."""
    if not sys.platform.startswith('linux'):
        return None
    from .system import system_memory
    memory = system_memory()
    return max(0, memory['total_bytes'] - memory['available_bytes']), memory['total_bytes']


class Monitor:
    shared = False      # the readings are of the memory the card shares with the system (shared_memory)

    def __init__(self, path, interval=0.05, device=None, pid=None, host=None):
        self.lib, self.handle, device = nvml_device(device)
        self.device = device
        self.programs = OtherPrograms(self.lib, self.handle, pid, host)
        self.path, self.interval = Path(path), interval
        self.stop_event = threading.Event()
        self.peak = 0
        self.baseline = 0
        self.last = 0
        self.count = 0
        self.errors = []
        self.max_temperature = None
        self.max_power_mw = None
        self.activity, self.busy_activity = Activity(), Activity()

    def sample(self):
        m, u = Memory(), Utilization()
        rc = self.lib.nvmlDeviceGetMemoryInfo(self.handle, ctypes.byref(m))
        pool = shared_memory() if rc == NOT_SUPPORTED else None
        if pool:
            self.shared = True
            m.used, m.total = pool
        elif rc:
            raise RuntimeError(f'NVML memory read returned {rc}')
        if m.used > m.total or not m.total:
            raise RuntimeError('Driver returned unavailable NVML device memory; no zero/estimated peak will be reported.')
        try:
            rc = self.lib.nvmlDeviceGetUtilizationRates(self.handle, ctypes.byref(u))
        except AttributeError:
            rc = -1
        return m.used, m.total, u.gpu if rc == 0 and u.gpu <= 100 else None

    def start(self):
        self.baseline = self.sample()[0]
        self.peak = self.baseline
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()
        return self

    def auxiliary(self):
        values = []
        for name, extra in [('nvmlDeviceGetTemperature', (0,)), ('nvmlDeviceGetPowerUsage', ()),
                            ('nvmlDeviceGetClockInfo', (1,)), ('nvmlDeviceGetClockInfo', (2,))]:
            value = ctypes.c_uint()
            try:
                rc = getattr(self.lib, name)(self.handle, *extra, ctypes.byref(value))
                values.append(value.value if rc == 0 else None)
            except AttributeError:
                values.append(None)
        return values

    def clock_reasons(self):
        for name in ('nvmlDeviceGetCurrentClocksEventReasons', 'nvmlDeviceGetCurrentClocksThrottleReasons'):
            try:
                value = ctypes.c_ulonglong()
                if getattr(self.lib, name)(self.handle, ctypes.byref(value)) == 0:
                    return value.value
            except AttributeError:
                pass
        return None

    def loop(self):
        with self.path.open('w', buffering=1, encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow(['epoch_seconds', 'monotonic_seconds', 'used_bytes', 'total_bytes', 'gpu_util_percent',
                             'temperature_c', 'power_mw', 'sm_clock_mhz', 'memory_clock_mhz', 'clock_reason_mask',
                             'other_programs_percent', 'freevideo_helpers_percent'])
            while not self.stop_event.is_set():
                try:
                    used, total, util = self.sample()
                    self.peak = max(self.peak, used)
                    self.last = used
                    self.count += 1
                    auxiliary = self.auxiliary()
                    reasons = self.clock_reasons()
                    self.activity.add(util, auxiliary, reasons)
                    if util is not None and util >= 50:
                        self.busy_activity.add(util, auxiliary, reasons)
                    if auxiliary[0] is not None:
                        self.max_temperature = max(self.max_temperature or 0, auxiliary[0])
                    if auxiliary[1] is not None:
                        self.max_power_mw = max(self.max_power_mw or 0, auxiliary[1])
                    try:
                        other = self.programs.check(util)
                        helpers = self.programs.last_helpers
                    except Exception:
                        other = helpers = None
                    writer.writerow([time.time(), time.monotonic(), used, total, util, *auxiliary, reasons,
                                     '' if other is None else '%.1f' % other,
                                     '' if other is None or helpers is None else '%.1f' % helpers])
                except Exception as e:
                    if str(e) not in self.errors and len(self.errors) < 20:
                        self.errors.append(str(e))
                self.stop_event.wait(self.interval)

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=5)
        self.lib.nvmlShutdown()
        return {'device': self.device, 'gpu_peak_bytes': self.peak, 'gpu_peak_mib': self.peak / 2**20,
                'gpu_baseline_bytes': self.baseline, 'gpu_last_bytes': self.last,
                **({'gpu_memory_scope': 'The memory the card shares with the whole system.'} if self.shared else {}),
                'max_temperature_c': self.max_temperature, 'max_power_mw': self.max_power_mw,
                'activity': self.activity.result(), 'busy_activity': self.busy_activity.result(),
                'busy_util_threshold_percent': 50,
                'activity_scope': 'Whole device during this worker request, including load and decode. '
                                  'Sample means, not duration-weighted measurements. Busy subset has GPU utilization >= 50%; '
                                  'clock reasons are driver observations, not attribution of elapsed time.',
                'other_programs': self.programs.result(),
                'other_programs_scope': 'Per-process driver samples read once a second while the worker was computing on a '
                                        'busy device: the share of its cores used by processes outside this worker and its '
                                        'monitor. shared_checks counts readings at or above share_percent. Without own_reported '
                                        "the worker's share is the device's utilization beyond the other programs. A driver "
                                        'without per-process samples reports no checks. With helpers_counted, the rest of the '
                                        "FreeVideo process tree that started this request is FreeVideo's other work: its share "
                                        'is helpers_* and is not in other_*. Shares of the cores only; no per-process memory.',
                'sampling_interval_seconds': self.interval, 'samples': self.count,
                'sampling_errors': self.errors, 'sample_csv': str(self.path)}



# The columns of a monitor's sample file that a report may carry, and the number each cell must be.
SAMPLE_COLUMNS = ('epoch_seconds', 'monotonic_seconds', 'used_bytes', 'total_bytes', 'gpu_util_percent', 'temperature_c',
                  'power_mw', 'sm_clock_mhz', 'memory_clock_mhz', 'clock_reason_mask', 'other_programs_percent',
                  'freevideo_helpers_percent')
SAMPLE_NUMBER = re.compile(rb'-?[0-9]{1,20}(?:\.[0-9]{1,12})?(?:[eE][-+]?[0-9]{1,3})?')
# About the last five minutes at the monitor's 20 samples a second.
SAMPLE_ROWS = 6000


def last_samples(csv_path, *, rows=SAMPLE_ROWS, limit_bytes=64 * 2**20):
    """The last samples of a monitor's file, as numbers only, for the report of a run that was cut off.

    Only the known columns are read, and a line with anything but a number or an empty cell in one of them is left out:
    so is the tail a power loss leaves half written or zero-filled. The times are rounded to milliseconds.
    dict(file, columns, rows, total_rows), or None without a readable sample."""
    path = io_path(csv_path)
    try:
        if path.is_symlink() or not path.is_file():
            return None
        size = path.stat().st_size
        with path.open('rb') as handle:
            header = handle.readline(4096)
            if size - len(header) > limit_bytes:
                handle.seek(size - limit_bytes)
                handle.readline()
            body = handle.read(limit_bytes)
    except OSError:
        return None
    names = header.strip().decode('ascii', 'replace').split(',')
    kept = [(index, name) for index, name in enumerate(names) if name in SAMPLE_COLUMNS]
    if not kept:
        return None
    found, total = deque(maxlen=rows), 0
    # The last piece has no line end: it is empty, or a line cut in the middle.
    for line in body.split(b'\n')[:-1]:
        cells = line.rstrip(b'\r').split(b',')
        if len(cells) != len(names):
            continue
        values = []
        for index, name in kept:
            cell = cells[index].strip()
            if not cell:
                values.append(None)
            elif not SAMPLE_NUMBER.fullmatch(cell):
                break
            elif name.endswith('_seconds'):
                values.append(round(float(cell), 3))
            else:
                number = float(cell)
                values.append(int(number) if number.is_integer() else number)
        else:
            found.append(values)
            total += 1
    if not found:
        return None
    return dict(file=path.name, columns=[name for _, name in kept], rows=list(found), total_rows=total)


def step_activity(csv_path, steps, *, limit_bytes=64 * 2**20):
    """Add each sampling step's whole-device NVML samples to it as `device_activity`.

    A request-wide mean cannot show one slow step: whether the device was full,
    another process kept it busy or clocks fell during that step. Steps carry
    the monotonic time they ended; the monitor's CSV, written by the parent
    process, carries the same clock. Returns how many steps were annotated.
    Missing, oversized or partial files add nothing.
    """
    windows = sorted((row['monotonic_seconds'] - row['seconds'], row['monotonic_seconds'], index)
                     for index, row in enumerate(steps if isinstance(steps, list) else [])
                     if isinstance(row, dict) and all(type(row.get(key)) in (int, float) and row[key] >= 0
                                                      for key in ('monotonic_seconds', 'seconds')))
    if not windows:
        return 0
    try:
        from .finished_records import monitor
        if os.path.lexists(csv_path) and Path(csv_path).stat().st_size > limit_bytes:
            return 0
        with monitor(csv_path) as handle:
            samples = list(csv.DictReader(handle))
    except (OSError, ValueError, csv.Error):
        return 0
    def number(sample, key):
        try:
            value = float(sample.get(key) or 'nan')
        except ValueError:
            return None
        return value if 0 <= value < float('inf') else None
    starts = [start for start, _, _ in windows]
    found = {}
    for sample in samples:
        moment = number(sample, 'monotonic_seconds')
        if moment is None:
            continue
        position = bisect.bisect_right(starts, moment) - 1
        if position < 0 or moment > windows[position][1]:
            continue
        item = found.setdefault(windows[position][2], dict(samples=0, busy_samples=0, sums={}))
        item['samples'] += 1
        util = number(sample, 'gpu_util_percent')
        item['busy_samples'] += util is not None and util >= 50
        for key, value in (('gpu_util_mean_percent', util), ('sm_clock_mean_mhz', number(sample, 'sm_clock_mhz')),
                           ('power_mean_mw', number(sample, 'power_mw'))):
            if value is not None:
                total = item['sums'].setdefault(key, [0., 0])
                total[0] += value
                total[1] += 1
        other = number(sample, 'other_programs_percent')
        if other is not None and other <= 100:
            item['other_programs_checks'] = item.get('other_programs_checks', 0) + 1
            item['other_programs_percent_peak'] = max(item.get('other_programs_percent_peak', 0.), other)
            total = item['sums'].setdefault('other_programs_percent_mean', [0., 0])
            total[0] += other
            total[1] += 1
        helpers = number(sample, 'freevideo_helpers_percent')
        if helpers is not None and helpers <= 100:
            item['freevideo_helpers_checks'] = item.get('freevideo_helpers_checks', 0) + 1
            item['freevideo_helpers_percent_peak'] = max(item.get('freevideo_helpers_percent_peak', 0.), helpers)
            total = item['sums'].setdefault('freevideo_helpers_percent_mean', [0., 0])
            total[0] += helpers
            total[1] += 1
        used, size = number(sample, 'used_bytes'), number(sample, 'total_bytes')
        if used is not None:
            item['device_used_peak_bytes'] = max(item.get('device_used_peak_bytes', 0), int(used))
            item['device_used_minimum_bytes'] = min(item.get('device_used_minimum_bytes', int(used)), int(used))
        if size is not None:
            item['device_total_bytes'] = int(size)
    for index, item in found.items():
        for key, (total, count) in item.pop('sums').items():
            item[key] = total / count
        steps[index]['device_activity'] = item
    return len(found)
