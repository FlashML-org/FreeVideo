"""Windows memory/process primitives. No CUDA, psutil, admin rights or shell."""
import ctypes as C
from functools import lru_cache
import os
import time

DWORD, BOOL, HANDLE, SIZE_T = C.c_uint32, C.c_int32, C.c_void_p, C.c_size_t
QWORD = C.c_uint64


@lru_cache(None)
def kernel32():
    lib = C.WinDLL('kernel32', use_last_error=True)
    declarations = {
        'CloseHandle': (BOOL, [HANDLE]),
        'GetCurrentProcess': (HANDLE, []),
        'OpenProcess': (HANDLE, [DWORD, BOOL, DWORD]),
        'GetExitCodeProcess': (BOOL, [HANDLE, C.POINTER(DWORD)]),
        'TerminateProcess': (BOOL, [HANDLE, C.c_uint]),
        'CreateToolhelp32Snapshot': (HANDLE, [DWORD, DWORD]),
        'Process32FirstW': (BOOL, [HANDLE, C.c_void_p]),
        'Process32NextW': (BOOL, [HANDLE, C.c_void_p]),
        'Thread32First': (BOOL, [HANDLE, C.c_void_p]),
        'Thread32Next': (BOOL, [HANDLE, C.c_void_p]),
        'OpenThread': (HANDLE, [DWORD, BOOL, DWORD]),
        'ResumeThread': (DWORD, [HANDLE]),
        'SuspendThread': (DWORD, [HANDLE]),
        'GetThreadTimes': (BOOL, [HANDLE, C.c_void_p, C.c_void_p, C.c_void_p, C.c_void_p]),
        'GetProcessIoCounters': (BOOL, [HANDLE, C.c_void_p]),
        'GetProcessTimes': (BOOL, [HANDLE, C.c_void_p, C.c_void_p, C.c_void_p, C.c_void_p]),
        'GlobalMemoryStatusEx': (BOOL, [C.c_void_p]),
        'CreateJobObjectW': (HANDLE, [C.c_void_p, C.c_wchar_p]),
        'SetInformationJobObject': (BOOL, [HANDLE, C.c_int, C.c_void_p, DWORD]),
        'QueryInformationJobObject': (BOOL, [HANDLE, C.c_int, C.c_void_p, DWORD, C.c_void_p]),
        'AssignProcessToJobObject': (BOOL, [HANDLE, HANDLE]),
        'TerminateJobObject': (BOOL, [HANDLE, DWORD]),
        'CreateEventW': (HANDLE, [C.c_void_p, BOOL, BOOL, C.c_wchar_p]),
        'SetEvent': (BOOL, [HANDLE]),
        'WaitForSingleObject': (DWORD, [HANDLE, DWORD]),
        'DuplicateHandle': (BOOL, [HANDLE, HANDLE, HANDLE, C.POINTER(HANDLE), DWORD, BOOL, DWORD]),
        'SetHandleInformation': (BOOL, [HANDLE, DWORD, DWORD]),
        'GetConsoleMode': (BOOL, [HANDLE, C.POINTER(DWORD)]),
        'SetConsoleMode': (BOOL, [HANDLE, DWORD]),
        'CreateFileW': (HANDLE, [C.c_wchar_p, DWORD, DWORD, C.c_void_p, DWORD, DWORD, HANDLE]),
        'GetFileInformationByHandle': (BOOL, [HANDLE, C.c_void_p]),
        'GetFileInformationByHandleEx': (BOOL, [HANDLE, C.c_int, C.c_void_p, DWORD]),
        'SetStdHandle': (BOOL, [DWORD, HANDLE]),
        'ExitProcess': (None, [DWORD]),
    }
    for name, (result, arguments) in declarations.items():
        function = getattr(lib, name)
        function.restype, function.argtypes = result, arguments
    return lib


def checked(value):
    if not value:
        raise C.WinError(C.get_last_error())
    return value


def private_stdin(encoding='utf-8'):
    """Read the parent's pipe through a private handle; standard input becomes NUL.

    A thread blocked reading the standard-input pipe stalls DLL loads on the
    main thread: importing numpy (its OpenBLAS) queries the standard handles
    and waits until the parent writes again. A private duplicate keeps those
    queries away from the pending read.
    """
    import msvcrt
    import sys
    private = os.dup(sys.stdin.fileno())
    try:
        null = os.open(os.devnull, os.O_RDONLY)
        try:
            os.dup2(null, 0)
        finally:
            os.close(null)
        checked(kernel32().SetStdHandle(DWORD(-10 & 0xffffffff), msvcrt.get_osfhandle(0)))  # STD_INPUT_HANDLE
    except OSError:
        # Put the pipe back so the caller can still read from sys.stdin.
        os.dup2(private, 0)
        os.close(private)
        raise
    return open(private, encoding=encoding, errors=sys.stdin.errors)


def process_exited(pid):
    """True/False/None for exited/running/uninspectable, without waiting.

    A terminated Windows process can retain its PID/object while handles remain
    open. Its process object is already signaled, even if metadata enumeration
    still finds it or reports access denied. Do not infer exit from either of
    those metadata results, or from an exit code that could equal STILL_ACTIVE.
    """
    if type(pid) is not int or not 0 < pid <= 0xffffffff:
        return None
    lib = kernel32()
    handle = lib.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE only; no admin access.
    if not handle:
        return True if C.get_last_error() == 87 else None  # ERROR_INVALID_PARAMETER: PID absent.
    try:
        result = lib.WaitForSingleObject(handle, 0)
        if result == 0:  # WAIT_OBJECT_0: all process threads have terminated.
            return True
        if result == 0x102:  # WAIT_TIMEOUT: the process is not yet signaled.
            return False
        return None  # WAIT_FAILED or any unexpected status is not death evidence.
    except OSError:
        return None
    finally:
        lib.CloseHandle(handle)


def process_start_tick(pid):
    """When process `pid` was created (GetProcessTimes, 100 ns since 1601), or None when it cannot be read. A pid that
    Windows gave to a later process reads differently."""
    if type(pid) is not int or not 0 < pid <= 0xffffffff:
        return None
    lib = kernel32()
    handle = lib.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        times = [QWORD() for _ in range(4)]
        if not lib.GetProcessTimes(handle, *(C.byref(t) for t in times)):
            return None
        return times[0].value
    finally:
        lib.CloseHandle(handle)


def end_process(pid, created):
    """Ends the process that has `pid` and was created at `created` (process_start_tick). The handle is held while it is
    compared and ended, so the pid cannot pass to another program in between. True once it is gone (or was already)."""
    if type(pid) is not int or not 0 < pid <= 0xffffffff:
        return False
    lib = kernel32()
    handle = lib.OpenProcess(0x1 | 0x1000 | 0x100000, False, pid)  # TERMINATE, QUERY_LIMITED_INFORMATION, SYNCHRONIZE
    if not handle:
        return C.get_last_error() == 87   # ERROR_INVALID_PARAMETER: PID absent.
    try:
        if lib.WaitForSingleObject(handle, 0) == 0:
            return True
        times = [QWORD() for _ in range(4)]
        if not lib.GetProcessTimes(handle, *(C.byref(t) for t in times)):
            return False
        if times[0].value != created:
            return True   # the install ended, and Windows gave its pid to another program
        if not lib.TerminateProcess(handle, 1):
            return lib.WaitForSingleObject(handle, 0) == 0
        return lib.WaitForSingleObject(handle, 5000) == 0
    finally:
        lib.CloseHandle(handle)


def file_change_time_ns(path):
    """NTFS ChangeTime, unlike Windows stat().st_ctime (creation time).

    None means the filesystem/API cannot establish a reusable file identity.
    The caller must hash the content or retain the source in that case.
    """
    class BasicInfo(C.Structure):
        _fields_ = [(name, C.c_int64) for name in ('created', 'accessed', 'written', 'changed')] + [('attributes', DWORD)]
    lib = kernel32()
    handle = lib.CreateFileW(str(path), 0x80, 7, None, 3, 0x02000000, None)
    if handle == C.c_void_p(-1).value:
        return None
    try:
        info = BasicInfo()
        if not lib.GetFileInformationByHandleEx(handle, 0, C.byref(info), C.sizeof(info)) or info.changed <= 116444736000000000:
            return None
        return (info.changed - 116444736000000000) * 100
    finally:
        lib.CloseHandle(handle)


def open_regular(path):
    """Open the link itself, reject reparse points, then transfer handle to CRT."""
    import msvcrt
    class FileInfo(C.Structure):
        _fields_ = [('attributes', DWORD), ('created', DWORD * 2), ('accessed', DWORD * 2),
                    ('written', DWORD * 2), ('volume', DWORD), ('size_high', DWORD),
                    ('size_low', DWORD), ('links', DWORD), ('index_high', DWORD), ('index_low', DWORD)]
    lib = kernel32()
    handle = lib.CreateFileW(str(path), 0x80000000, 7, None, 3, 0x00200000 | 0x08000000, None)
    if handle == C.c_void_p(-1).value:
        raise C.WinError(C.get_last_error())
    try:
        info = FileInfo()
        checked(lib.GetFileInformationByHandle(handle, C.byref(info)))
        if info.attributes & (0x400 | 0x10):
            raise ValueError('Not a regular file; links and directories are excluded from diagnostics')
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        handle = None
        return descriptor
    finally:
        if handle:
            lib.CloseHandle(handle)


class MemoryStatus(C.Structure):
    _fields_ = [('length', DWORD), ('load', DWORD)] + [(n, QWORD) for n in
        ('total_physical', 'available_physical', 'commit_limit', 'commit_available',
         'total_virtual', 'available_virtual', 'available_extended')]


def memory_status():
    value = MemoryStatus()
    value.length = C.sizeof(value)
    checked(kernel32().GlobalMemoryStatusEx(C.byref(value)))
    return {'total_bytes': value.total_physical,
            'available_bytes': min(value.available_physical, value.commit_available),
            'physical_available_bytes': value.available_physical,
            'commit_limit_bytes': value.commit_limit, 'commit_available_bytes': value.commit_available,
            'swap_total_bytes': None, 'swap_free_bytes': None,
            'scope': 'GlobalMemoryStatusEx: available = min(physical RAM, commit headroom); pagefile is not extra physical RAM.'}


class ProcessEntry(C.Structure):
    _fields_ = [('dwSize', DWORD), ('cntUsage', DWORD), ('pid', DWORD), ('heap', SIZE_T),
                ('module', DWORD), ('threads', DWORD), ('parent', DWORD),
                ('priority', C.c_int32), ('flags', DWORD), ('exe', C.c_wchar * 260)]


class ThreadEntry(C.Structure):
    _fields_ = [('dwSize', DWORD), ('cntUsage', DWORD), ('tid', DWORD), ('pid', DWORD),
                ('base_priority', C.c_long), ('delta_priority', C.c_long), ('flags', DWORD)]


def thread_ids(pid):
    """The threads of process `pid`, in the order Windows lists them (the order they were made in)."""
    lib = kernel32()
    snapshot = lib.CreateToolhelp32Snapshot(4, 0)  # TH32CS_SNAPTHREAD
    if snapshot == C.c_void_p(-1).value:
        raise C.WinError(C.get_last_error())
    threads = []
    try:
        entry = ThreadEntry()
        entry.dwSize = C.sizeof(entry)
        more = lib.Thread32First(snapshot, C.byref(entry))
        while more:
            if entry.pid == pid:
                threads.append(entry.tid)
            more = lib.Thread32Next(snapshot, C.byref(entry))
    finally:
        lib.CloseHandle(snapshot)
    return threads


def thread_created(tid):
    """When a thread was made (100 ns since 1601), or None when it cannot be read or has ended."""
    lib = kernel32()
    thread = lib.OpenThread(0x0800, False, tid)  # THREAD_QUERY_LIMITED_INFORMATION
    if not thread:
        return None
    try:
        times = [QWORD() for _ in range(4)]
        return times[0].value if lib.GetThreadTimes(thread, *(C.byref(t) for t in times)) else None
    finally:
        lib.CloseHandle(thread)


def _resume(lib, thread):
    """Take one hold off a thread; how many it had. It runs once none is left."""
    before = lib.ResumeThread(thread)
    if before == 0xFFFFFFFF:
        raise C.WinError(C.get_last_error())
    return before


def _held(lib, thread):
    """Whether anything still holds a thread. Windows tells it only to one that holds it too, for that moment."""
    before = lib.SuspendThread(thread)
    if before == 0xFFFFFFFF:
        return False    # it has ended
    _resume(lib, thread)
    return before > 0


def resume_suspended(pid):
    """Resume the initial thread of a process created with CREATE_SUSPENDED; (how many threads the process had, how many
    holds of other programs the thread had besides ours).

    Only our own hold is taken off. What another program holds, security software that looks into new processes for one,
    is its decision and stays held until it lets go; the count is for the report of a start that never answered.

    Such a process has run nothing yet, so more than one thread means that another program (an overlay, security
    software) put its own in. Those are its business and stay as they are; ours is the one Windows made with the
    process, the earliest (the clock can read the same for several: then the first listed)."""
    lib = kernel32()
    threads = thread_ids(pid)
    if not threads:
        raise OSError('No thread was found in the new process %d' % pid)
    first = threads[0]
    if len(threads) > 1:
        made = [(created, place) for place, created in enumerate(map(thread_created, threads)) if created is not None]
        if made:
            first = threads[min(made)[1]]
    thread = checked(lib.OpenThread(0x0002, False, first))  # THREAD_SUSPEND_RESUME
    try:
        others = max(0, _resume(lib, thread) - 1)
    finally:
        lib.CloseHandle(thread)
    return len(threads), others


def held_threads(pid):
    """(threads of process `pid`, how many of them something holds): a held thread does not run, whatever it was doing."""
    lib, threads, held = kernel32(), thread_ids(pid), 0
    for tid in threads:
        thread = lib.OpenThread(0x0002, False, tid)
        if thread:
            try:
                held += _held(lib, thread)
            finally:
                lib.CloseHandle(thread)
    return len(threads), held


class ProcessCounters(C.Structure):
    _fields_ = [('cb', DWORD), ('faults', DWORD)] + [(n, SIZE_T) for n in
        ('peak_working_set', 'working_set', 'peak_paged_pool', 'paged_pool',
         'peak_nonpaged_pool', 'nonpaged_pool', 'pagefile', 'peak_pagefile', 'private_usage')]


class VmCountersEx2(C.Structure):
    """ProcessVmCounters (Win8+). Private working set excludes mapped files.

    GetProcessMemoryInfo offers no equivalent: its working set counts resident
    mapped file pages and its PrivateUsage counts nonresident commit.
    """
    _fields_ = ([(n, SIZE_T) for n in ('peak_virtual', 'virtual_size')] + [('faults', DWORD)] +
                [(n, SIZE_T) for n in ('peak_working_set', 'working_set', 'peak_paged_pool',
                 'paged_pool', 'peak_nonpaged_pool', 'nonpaged_pool', 'pagefile',
                 'peak_pagefile', 'private_usage', 'private_working_set', 'shared_commit')])


class IoCounters(C.Structure):
    _fields_ = [(n, QWORD) for n in ('reads', 'writes', 'other', 'read_bytes', 'write_bytes', 'other_bytes')]


@lru_cache(None)
def psapi():
    lib = C.WinDLL('psapi', use_last_error=True)
    lib.GetProcessMemoryInfo.argtypes = [HANDLE, C.POINTER(ProcessCounters), DWORD]
    lib.GetProcessMemoryInfo.restype = BOOL
    return lib


@lru_cache(None)
def ntdll():
    lib = C.WinDLL('ntdll', use_last_error=True)
    lib.NtQueryInformationProcess.argtypes = [HANDLE, C.c_int, C.c_void_p, DWORD, C.POINTER(DWORD)]
    lib.NtQueryInformationProcess.restype = C.c_long
    return lib


def private_working_set(handle):
    """Resident private bytes, or None when this kernel cannot report them.

    PROCESS_QUERY_LIMITED_INFORMATION is sufficient; no admin rights.
    """
    counters, written = VmCountersEx2(), DWORD()
    status = ntdll().NtQueryInformationProcess(handle, 3, C.byref(counters),
                                               C.sizeof(counters), C.byref(written))
    if status < 0 or written.value < C.sizeof(counters):
        return None
    return counters.private_working_set


def processes():
    lib = kernel32()
    snapshot = lib.CreateToolhelp32Snapshot(2, 0)
    if snapshot == C.c_void_p(-1).value:
        raise C.WinError(C.get_last_error())
    try:
        entry = ProcessEntry()
        entry.dwSize = C.sizeof(entry)
        more = lib.Process32FirstW(snapshot, C.byref(entry))
        if not more:
            checked(more)
        result = {}
        while more:
            result[entry.pid] = entry.parent
            more = lib.Process32NextW(snapshot, C.byref(entry))
        return result
    finally:
        lib.CloseHandle(snapshot)


class InaccessibleProcess(PermissionError):
    """OpenProcess refused even PROCESS_QUERY_LIMITED_INFORMATION for this PID."""


def process_names():
    """Executable names by PID for diagnostics; empty when a snapshot is unavailable."""
    try:
        lib = kernel32()
        snapshot = lib.CreateToolhelp32Snapshot(2, 0)
        if snapshot == C.c_void_p(-1).value:
            return {}
        try:
            entry = ProcessEntry()
            entry.dwSize = C.sizeof(entry)
            names, more = {}, lib.Process32FirstW(snapshot, C.byref(entry))
            for _ in range(1 << 16):
                if not more:
                    break
                names[entry.pid] = entry.exe
                more = lib.Process32NextW(snapshot, C.byref(entry))
            return names
        finally:
            lib.CloseHandle(snapshot)
    except (OSError, AttributeError, ValueError):
        return {}


def process_memory(pid, *, parent_start_tick=None):
    """Read counters; a tree query also returns identity for old/exited children."""
    lib = kernel32()
    # Current Windows supports these queries without PROCESS_VM_READ. Keep a
    # synchronized handle so exit during a query is checked on this same process,
    # not on a potentially recycled PID.
    handle, synchronized = lib.OpenProcess(0x1000 | 0x100000, False, pid), True
    if not handle:
        error = C.get_last_error()
        if error == 87:  # PID exited between enumeration and OpenProcess.
            return None
        if error != 5:
            raise C.WinError(error)
        # Another account's process can grant PROCESS_QUERY_LIMITED_INFORMATION
        # but not SYNCHRONIZE; read it with that right and judge exit by its code.
        handle, synchronized = lib.OpenProcess(0x1000, False, pid), False
        if not handle:
            error = C.get_last_error()
            if error == 87:
                return None
            if error == 5:
                raise InaccessibleProcess(5, 'Access is denied.', None, 5)
            raise C.WinError(error)
    started = None
    def signaled():
        if synchronized:
            return lib.WaitForSingleObject(handle, 0) == 0
        code = DWORD()
        # An exit code equal to STILL_ACTIVE reads as running, never as exited.
        return bool(lib.GetExitCodeProcess(handle, C.byref(code))) and code.value != 259
    def exited_row():
        return {'start_tick': started, 'exited': True} if parent_start_tick is not None and started is not None else None
    try:
        times = [QWORD() for _ in range(4)]
        checked(lib.GetProcessTimes(handle, *(C.byref(t) for t in times)))
        started = times[0].value
        # Toolhelp retains a child's original parent PID after the parent exits.
        # A new worker can reuse it. Reject that entire old branch before asking
        # for memory counters (which may be inaccessible for system processes).
        if parent_start_tick is not None and started < parent_start_tick:
            return {'start_tick': started, 'excluded': 'predates-parent'}
        if signaled():
            return exited_row()
        memory, io = ProcessCounters(), IoCounters()
        memory.cb = C.sizeof(memory)
        checked(psapi().GetProcessMemoryInfo(handle, C.byref(memory), memory.cb))
        io_ok = lib.GetProcessIoCounters(handle, C.byref(io))
        resident = private_working_set(handle)
        if resident is None:
            raise OSError('ProcessVmCounters did not report a private working set')
        return {'rss_bytes': memory.working_set, 'private_commit_bytes': memory.private_usage,
                'private_working_set_bytes': resident,
                'read_bytes': io.read_bytes if io_ok else 0, 'write_bytes': io.write_bytes if io_ok else 0,
                'io_complete': bool(io_ok), 'start_tick': started}
    except OSError:
        if signaled():
            return exited_row()
        raise
    finally:
        lib.CloseHandle(handle)


class ProcessMemory:
    """Working set, private commit and private working set, never called PSS.

    The RAM guard is the private working set: the other two each include memory
    the process does not hold in physical RAM. All three remain in the report.
    """
    def __init__(self):
        self.peak_rss = self.peak_private = self.peak_guard = self.samples = 0
        self.peak_resident = 0
        self.minimum_available = self.minimum_physical = self.minimum_commit = None
        self.minimum_effective = None
        self.complete = self.io_complete = True
        self.io = {}
        self.io_baseline = {}
        # Process creation times are FILETIMEs. A process created before this
        # observation (a resident worker) already counts earlier requests.
        self.started_tick = int((time.time() + 11644473600) * 10**7)
        self.errors = []
        self.excluded = []

    def sample(self, root_pid):
        parents = processes()
        children = {}
        for pid, parent in parents.items():
            children.setdefault(parent, []).append(pid)
        pending, visited = [(root_pid, None)], set()
        rss = private = resident = count = 0
        incomplete, errors, excluded = [], [], []
        names = None
        # Parents first: each edge must agree with the processes' creation times.
        for pid, parent_started in pending:
            if pid in visited:
                continue
            visited.add(pid)
            started = parent_started
            try:
                row = process_memory(pid, parent_start_tick=parent_started)
                if row is None:
                    # An exiting intermediate may still have live children in
                    # this snapshot. Check those against the known ancestor.
                    if parent_started is not None:
                        pending.extend((child, parent_started) for child in children.get(pid, []))
                    continue
                started = row['start_tick']
                if row.get('excluded'):
                    excluded.append(dict(pid=pid, parent_pid=parents.get(pid),
                        start_tick=started, parent_start_tick=parent_started, reason=row['excluded']))
                    continue
                if row.get('exited'):
                    pending.extend((child, started) for child in children.get(pid, []))
                    continue
                count += 1
                rss += row['rss_bytes']
                private += row['private_commit_bytes']
                resident += row['private_working_set_bytes']
                key = (pid, row['start_tick'])
                if key not in self.io_baseline:
                    self.io_baseline[key] = ((row['read_bytes'], row['write_bytes'])
                                             if row['start_tick'] < self.started_tick else (0, 0))
                self.io[key] = (row['read_bytes'], row['write_bytes'])
                self.io_complete &= row['io_complete']
            except InaccessibleProcess as error:
                names = process_names() if names is None else names
                if parent_started is None:
                    # The request's own worker must stay measurable.
                    incomplete.append(pid)
                    errors.append(dict(pid=pid, parent_pid=parents.get(pid), exe=names.get(pid),
                        error=str(error), winerror=5, exited=None))
                else:
                    # FreeVideo starts its helpers under the same account, so it
                    # can always open them. A descendant refused even limited
                    # query was started by Windows in another context (a crash
                    # reporter, for one); its pages are not this request's
                    # working set, and the system availability floor still
                    # applies. One such child used to abort a generation.
                    excluded.append(dict(pid=pid, parent_pid=parents.get(pid), exe=names.get(pid),
                        start_tick=None, parent_start_tick=parent_started, reason='inaccessible'))
                    pending.extend((child, parent_started) for child in children.get(pid, []))
                    continue
            except OSError as error:
                exited = process_exited(pid)
                if exited is not True:
                    names = process_names() if names is None else names
                    incomplete.append(pid)
                    error_row = dict(pid=pid, parent_pid=parents.get(pid),
                        error=str(error), winerror=getattr(error, 'winerror', None), exited=exited)
                    if names.get(pid):
                        error_row['exe'] = names[pid]
                    errors.append(error_row)
            pending.extend((child, started) for child in children.get(pid, []))
        self.errors.extend(errors[:max(0, 16-len(self.errors))])
        self.excluded.extend(excluded[:max(0, 16-len(self.excluded))])
        memory = memory_status()
        self.samples += 1
        self.complete &= not incomplete
        self.peak_rss, self.peak_private = max(self.peak_rss, rss), max(self.peak_private, private)
        self.peak_resident = max(self.peak_resident, resident)
        # Neither GetProcessMemoryInfo counter measures held physical RAM.
        # Measured on an RTX 4080 Laptop: 7 GiB of VRAM moved private commit by
        # 7.01 GiB but the working set by 48 KiB, because WDDM charges GPU
        # allocations to PrivateUsage without residency; faulting in a 14.61 GiB
        # mapped model file moved the working set by the touched amount while
        # private commit stayed flat. A budget compared against either one
        # rejects requests that fit, and the working set grows with free RAM
        # because clean mapped pages are only reclaimed under pressure.
        # Private working set excludes mapped files and nonresident commit.
        # Commit exhaustion stays bounded by the system floor, where available
        # is min(physical RAM, commit headroom).
        guard = resident
        if not incomplete:
            self.peak_guard = max(self.peak_guard, guard)
        # GlobalMemoryStatusEx counts only free and standby pages, so resident
        # clean mapped pages are missing from availability. Linux MemAvailable
        # includes reclaimable page cache, which is why offloaded weights cost
        # nothing there. Offloaded weights are mapped read-only from the
        # prepared cache and can be dropped under pressure: measured a 21.85 GiB
        # working set holding 4.30 GiB of private bytes while availability read
        # 1.62 GiB, which stopped a request using 4.30 GiB against an 8.50 GiB
        # budget. Credit only this tree's own resident non-private pages, never
        # system-wide cache, and stay bounded by commit headroom and total RAM.
        reclaimable = max(0, rss - resident) if not incomplete else 0
        effective = min(memory['total_bytes'], memory['commit_available_bytes'],
                        memory['physical_available_bytes'] + reclaimable)
        for attribute, field in (('minimum_available', 'available_bytes'),
                                 ('minimum_physical', 'physical_available_bytes'),
                                 ('minimum_commit', 'commit_available_bytes')):
            old = getattr(self, attribute)
            setattr(self, attribute, memory[field] if old is None else min(old, memory[field]))
        self.minimum_effective = effective if self.minimum_effective is None else min(self.minimum_effective, effective)
        return {'rss_bytes': rss, 'pss_bytes': None, 'private_commit_bytes': private,
                'private_working_set_bytes': resident,
                'guard_bytes': guard if not incomplete else None,
                'guard_metric': 'tree private working set',
                'processes': count, 'unreadable_memory_pids': incomplete,
                'memory_read_errors': errors, 'excluded_processes': excluded,
                'reclaimable_mapped_bytes': reclaimable,
                'effective_available_bytes': effective,
                'system_available_bytes': memory['available_bytes'],
                'system_physical_available_bytes': memory['physical_available_bytes'],
                'system_commit_available_bytes': memory['commit_available_bytes']}

    def result(self):
        return {'process_tree_peak_rss_bytes': self.peak_rss, 'process_tree_peak_pss_bytes': None,
                'process_tree_pss_complete': False, 'process_tree_peak_private_commit_bytes': self.peak_private,
                'process_tree_peak_private_working_set_bytes': self.peak_resident,
                'process_tree_peak_guard_bytes': self.peak_guard, 'process_tree_guard_complete': self.complete,
                'process_tree_memory_errors': list(self.errors),
                'process_tree_excluded_processes': list(self.excluded),
                'ram_guard_metric': 'tree private working set',
                'system_min_available_bytes': self.minimum_available,
                'system_min_physical_available_bytes': self.minimum_physical,
                'system_min_commit_available_bytes': self.minimum_commit,
                'effective_min_available_bytes': self.minimum_effective,
                'ram_observation_samples': self.samples,
                'process_tree_disk_read_bytes': sum(max(0, v[0] - self.io_baseline[k][0]) for k, v in self.io.items()),
                'process_tree_disk_write_bytes': sum(max(0, v[1] - self.io_baseline[k][1]) for k, v in self.io.items()),
                'process_tree_io_complete': self.io_complete, 'process_tree_io_version': 4,
                'process_tree_io_scope': 'Windows per-process transfer counters, retained by PID/creation time and counted from this observation: a process created earlier (a resident worker) contributes only transfers after its first sample. Includes cached I/O, not physical disk traffic.',
                'ram_observation_scope': 'RAM guard is the summed private working set (ProcessVmCounters): resident private bytes, excluding mapped files and nonresident commit. PSS unavailable; this is not PSS and does not apportion shared pages. Working set and private commit are retained for diagnosis only and must not be compared against a RAM budget: the working set counts resident mapped file pages, which grow with free RAM, and WDDM charges GPU allocations to PrivateUsage without residency while per-PID VRAM attribution is unavailable. Effective availability adds back this tree own resident non-private pages, which are clean mapped weight pages the kernel can drop, because GlobalMemoryStatusEx counts only free and standby pages unlike Linux MemAvailable; it stays bounded by commit headroom and total RAM and never credits system-wide cache. Pagefile not added to physical RAM.'}


class JobBasicLimits(C.Structure):
    _fields_ = [('process_time', C.c_int64), ('job_time', C.c_int64), ('flags', DWORD),
                ('min_working_set', SIZE_T), ('max_working_set', SIZE_T), ('active_processes', DWORD),
                ('affinity', SIZE_T), ('priority', DWORD), ('scheduling', DWORD)]


class JobLimits(C.Structure):
    _fields_ = [('basic', JobBasicLimits), ('io', IoCounters), ('process_memory', SIZE_T),
                ('job_memory', SIZE_T), ('peak_process_memory', SIZE_T), ('peak_job_memory', SIZE_T)]


class JobAccounting(C.Structure):
    _fields_ = [(n, C.c_int64) for n in ('user', 'kernel', 'period_user', 'period_kernel')] + [
        (n, DWORD) for n in ('faults', 'total', 'active', 'terminated')] + [('io', IoCounters)]


class JobProcesses(C.Structure):
    _fields_ = [('assigned', DWORD), ('count', DWORD), ('ids', SIZE_T * 64)]


class Job:
    """Uninherited owner handle: controller death kills its entire worker tree."""
    def __init__(self):
        self.handle = checked(kernel32().CreateJobObjectW(None, None))
        limits = JobLimits()
        # KILL_ON_JOB_CLOSE, and BREAKAWAY_OK: only a process that asks (CREATE_BREAKAWAY_FROM_JOB) leaves the job,
        # as the model downloader does so that a download goes on after the window that asked has closed.
        limits.basic.flags = 0x2000 | 0x800
        try:
            checked(kernel32().SetInformationJobObject(self.handle, 9, C.byref(limits), C.sizeof(limits)))
        except BaseException:
            self.close()
            raise

    def assign(self, process_handle):
        checked(kernel32().AssignProcessToJobObject(self.handle, int(process_handle)))

    def kill(self):
        if self.handle:
            checked(kernel32().TerminateJobObject(self.handle, 1))

    def counts(self):
        """JobAccounting of everything in the job, what has ended included; None when closed."""
        if not self.handle:
            return None
        counts = JobAccounting()
        checked(kernel32().QueryInformationJobObject(self.handle, 8, C.byref(counts), C.sizeof(counts), None))
        return counts

    def pids(self):
        """The processes in the job now (the first 64)."""
        if not self.handle:
            return []
        listed = JobProcesses()
        kernel32().QueryInformationJobObject(self.handle, 3, C.byref(listed), C.sizeof(listed), None)   # fails with more: the first ones are there
        return list(listed.ids[:min(listed.count, len(listed.ids))])

    def used(self):
        """(seconds of processor time, processes now)."""
        counts = self.counts()
        return counts and ((counts.user + counts.kernel) / 1e7, counts.active)

    def progress(self):
        """(seconds of processor time, page faults, (reads, processes ever started)): none of it moves while everything in
        the job stands still. A library is mapped, not read: Windows fetches it by page faults, which are no reads."""
        counts = self.counts()
        return counts and ((counts.user + counts.kernel) / 1e7, counts.faults, (counts.io.reads, counts.total))

    def close(self):
        if self.handle:
            kernel32().CloseHandle(self.handle)
            self.handle = None
