"""How hard the host is paging, and how much of its memory is cold cache: the numbers a memory plan and its guard need.

`sample()` returns, where the platform reports them:

- `standby_bytes`: cached pages nobody is using, which the system hands out before paging anything (the Windows
  standby lists; on Linux the inactive file cache). Already part of available memory: recorded so a report shows how
  much of what was available was cache rather than free memory.
- `modified_bytes`: changed pages waiting to be written before they can be reused (Windows modified list; Linux dirty
  pages). Memory that is not available at once.
- `hard_faults_per_second` / `swap_in_per_second`: pages read from disk because they were not in memory, as a rate since
  the previous sample (None on the first). Hard faults include file pages the engine reads on purpose (weights it
  streams); `swap_in_per_second` (Linux swap-ins, Windows page-file reads where known) counts only memory that was pushed
  out and is needed again, which is what thrashing is.
- `page_file`: the page file's current size and, where the platform says, how far it may grow
  (`system_managed`, `max_bytes`). On Linux the swap total and free.
- `memory_pressure_avg10`: Linux PSI `some avg10`, the share of the last 10 s some task waited on memory.
- `memory_pressure_full_avg10`: Linux PSI `full avg10`, the share of the last 10 s every task waited on memory.
- `memory_pressure_level`: macOS kernel memory pressure (1 normal, 2 warning, 4 critical).

Nothing here needs admin rights. Every reader returns what it could read and never raises.
"""
import ctypes as C
import os
import sys
import threading
import time

_previous = {}
_lock = threading.Lock()


def _rate(key, value, now):
    """Per-second change of a cumulative counter since the previous sample of the same key."""
    with _lock:
        before = _previous.get(key)
        _previous[key] = (value, now)
    if before is None or now <= before[1] or value < before[0]:
        return None
    return (value - before[0]) / (now - before[1])


def _linux():
    result = {}
    try:
        meminfo = {}
        with open('/proc/meminfo', encoding='utf-8') as handle:
            for line in handle:
                key, _, rest = line.partition(':')
                parts = rest.split()
                if parts and parts[-1] == 'kB':
                    meminfo[key] = int(parts[0]) * 1024
        if 'Inactive(file)' in meminfo:
            result['standby_bytes'] = meminfo['Inactive(file)']
        if 'Dirty' in meminfo:
            result['modified_bytes'] = meminfo['Dirty'] + meminfo.get('Writeback', 0)
        if 'SwapTotal' in meminfo:
            result['page_file'] = dict(current_bytes=meminfo['SwapTotal'], free_bytes=meminfo.get('SwapFree'),
                                       system_managed=False, max_bytes=meminfo['SwapTotal'])
    except (OSError, ValueError):
        pass
    try:
        counters = {}
        with open('/proc/vmstat', encoding='utf-8') as handle:
            for line in handle:
                key, _, value = line.partition(' ')
                if key in ('pgmajfault', 'pswpin'):
                    counters[key] = int(value)
        now = time.monotonic()
        if 'pgmajfault' in counters:
            result['hard_faults_per_second'] = _rate('pgmajfault', counters['pgmajfault'], now)
        if 'pswpin' in counters:
            # pswpin counts pages; report pages like the other rates.
            result['swap_in_per_second'] = _rate('pswpin', counters['pswpin'], now)
    except (OSError, ValueError):
        pass
    try:
        with open('/proc/pressure/memory', encoding='utf-8') as handle:
            for line in handle:
                fields = dict(part.split('=', 1) for part in line.split()[1:] if '=' in part)
                if line.startswith('some '):
                    result['memory_pressure_avg10'] = float(fields['avg10'])
                elif line.startswith('full '):
                    # Every task waited on memory at once: the share of time the machine made no progress for it.
                    result['memory_pressure_full_avg10'] = float(fields['avg10'])
    except (OSError, ValueError, KeyError):
        pass
    return result


# English PDH counter paths; PdhAddEnglishCounterW resolves them on every display language.
_WINDOWS_COUNTERS = {
    'standby_core': r'\Memory\Standby Cache Core Bytes',
    'standby_normal': r'\Memory\Standby Cache Normal Priority Bytes',
    'standby_reserve': r'\Memory\Standby Cache Reserve Bytes',
    'modified': r'\Memory\Modified Page List Bytes',
    'pages_input': r'\Memory\Pages Input/sec',
}
_PDH_FMT_DOUBLE = 0x200


class _FormattedValue(C.Structure):
    _fields_ = [('status', C.c_uint32), ('pad', C.c_uint32), ('value', C.c_double)]


class _PdhQuery:
    """One query kept open for the process: Windows rate counters need two collections, the previous one is the base."""

    def __init__(self):
        self.pdh = C.WinDLL('pdh')
        self.query = C.c_void_p()
        if self.pdh.PdhOpenQueryW(None, None, C.byref(self.query)):
            raise OSError('PdhOpenQueryW failed')
        self.counters = {}
        for key, path in _WINDOWS_COUNTERS.items():
            counter = C.c_void_p()
            if self.pdh.PdhAddEnglishCounterW(self.query, path, None, C.byref(counter)) == 0:
                self.counters[key] = counter
        self.collected = False

    def read(self):
        if self.pdh.PdhCollectQueryData(self.query):
            return {}
        first = not self.collected
        self.collected = True
        values = {}
        for key, counter in self.counters.items():
            if first and key == 'pages_input':
                continue
            value = _FormattedValue()
            if self.pdh.PdhGetFormattedCounterValue(counter, _PDH_FMT_DOUBLE, None, C.byref(value)) == 0 \
                    and value.status in (0, 1):
                values[key] = value.value
        return values


_pdh = None


def _paging_files():
    """The PagingFiles setting every user can read, one text for each file; None when unknown."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r'SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management') as key:
            entries, _ = winreg.QueryValueEx(key, 'PagingFiles')
    except (OSError, ImportError):
        return None
    return [entries] if isinstance(entries, str) else list(entries or ())


def managed_page_file_drives():
    """The drives whose page file Windows sizes itself ('D:'), as the setting names them; '?:' is the system's choice."""
    rows = [entry.split() for entry in _paging_files() or ()]
    return [parts[0][:2].upper() for parts in rows if parts and (len(parts) == 1 or parts[0].startswith('?') or parts[1:3] == ['0', '0'])]


def _page_file_setting():
    """(system_managed, max_bytes) from that setting; (None, None) when unknown."""
    entries = _paging_files()
    if entries is None:
        return None, None
    managed, largest = False, 0
    for entry in entries:
        parts = entry.split()
        if not parts:
            continue
        # "?:\pagefile.sys" = system managed on every drive; "C:\pagefile.sys 0 0" = system managed on C:;
        # "C:\pagefile.sys 4096 16384" = fixed sizes in MB.
        if parts[0].startswith('?') or len(parts) == 1 or parts[1:3] == ['0', '0']:
            managed = True
        elif len(parts) >= 3 and parts[2].isdigit():
            largest += int(parts[2]) * 2**20
    if not entries:
        return False, 0
    return managed, None if managed else largest


def _windows():
    global _pdh
    result = {}
    try:
        if _pdh is None:
            _pdh = _PdhQuery()
        values = _pdh.read()
    except (OSError, AttributeError, ValueError):
        values = {}
    standby = [values[k] for k in ('standby_core', 'standby_normal', 'standby_reserve') if k in values]
    if len(standby) == 3:
        result['standby_bytes'] = int(sum(standby))
    if 'modified' in values:
        result['modified_bytes'] = int(values['modified'])
    if 'pages_input' in values:
        result['hard_faults_per_second'] = values['pages_input']
    try:
        from .win32 import memory_status
        memory = memory_status()
        managed, largest = _page_file_setting()
        result['page_file'] = dict(current_bytes=max(0, memory['commit_limit_bytes'] - memory['total_bytes']),
                                   system_managed=managed, max_bytes=largest)
    except (OSError, KeyError, AttributeError, ValueError):
        pass
    return result


def _mac():
    result = {}
    try:
        import subprocess
        text = subprocess.run(['/usr/sbin/sysctl', '-n', 'vm.swapusage'], capture_output=True, text=True,
                              timeout=2).stdout
        # "total = 2048.00M  used = 1023.25M  free = 1024.75M  (encrypted)"
        fields = text.replace('=', ' ').split()
        sizes = {fields[i]: fields[i + 1] for i in range(0, len(fields) - 1) if fields[i] in ('total', 'used', 'free')}
        def size(text):
            unit = {'K': 2**10, 'M': 2**20, 'G': 2**30}[text[-1]]
            return int(float(text[:-1]) * unit)
        if 'total' in sizes and 'free' in sizes:
            result['page_file'] = dict(current_bytes=size(sizes['total']), free_bytes=size(sizes['free']),
                                       system_managed=True, max_bytes=None)
    except (OSError, ValueError, KeyError, IndexError, ImportError):
        pass
    try:
        from .macos_memory import paging_counters
        counters = paging_counters()
        result['swap_in_per_second'] = _rate('swapins', counters['swapins'], time.monotonic())
        if counters['pressure_level'] is not None:
            result['memory_pressure_level'] = counters['pressure_level']
    except (OSError, RuntimeError, ValueError, KeyError, ImportError):
        pass
    return result


def sample():
    """The current reading; see the module docstring. Never raises."""
    try:
        if os.name == 'nt':
            return _windows()
        if sys.platform == 'darwin':
            return _mac()
        return _linux()
    except Exception:  # A diagnostic reading must never stop a request.
        return {}
