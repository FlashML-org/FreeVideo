"""Exclude setup, tests and GPU work; children retain their parent's lease.

GPU work is device-scoped, so it takes the machine lease shared and its own
device lease exclusively. Setup still takes the machine lease exclusively and
therefore still excludes every device. Without this split one measurement
occupied an entire multi-GPU host.
"""
from contextlib import contextmanager
import math
import os
from pathlib import Path
import re
import stat
import sys
import threading
import time


from .paths import data_root
from .system import windows
from .processes import inherited_fd
LOCK_PATH = Path(os.environ.get('FREEVIDEO_LOCK_PATH', data_root() / 'engine.lock'))
LOCK_ENV = 'FREEVIDEO_RUNTIME_LOCK_FD'
ENGINE_BUSY = 'Setup, testing or generation is already using this installation/GPU lock. Retry after it finishes.'
# The line a failed video adds under the holders when one of this FreeVideo's own tasks holds the GPU-work lock;
# error_panel.js and failure_details name the task from its key (OWN_TASKS).
OWN_HOLDER = 'Held by FreeVideo itself: '
# This process's own tasks that take the GPU-work lock (engine.lock), by the module that takes it.
OWN_TASK_MODULES = {
    'freevideo_engine.image_gen.service': 'picture',
    'freevideo_engine.prompt_vlm.service': 'prompt',
    'freevideo_engine.music.service': 'music',
    'freevideo_engine.stems.service': 'stems',
    'freevideo_engine.dubbing.service': 'dubbing',
    'freevideo_engine.video_warm': 'preload', 'freevideo_engine.idle_encoder': 'preload',
    'freevideo_engine.encoder_prewarm': 'preload', 'freevideo_engine.resident_process': 'preload',
    'freevideo_engine.background_compile': 'compile',
    **{'freevideo_engine.' + name: 'setup' for name in (
        'bootstrap', 'provision', 'managed', 'comfy_host', 'portable', 'offline_packages', 'image_gen.image_pack',
        'installation_cleanup', 'package_cleanup', 'variant_cleanup', 'version_cleanup', 'model_guidance')},
}
# How long a video started from this server waits for each of its own tasks to give the lock back. Before it starts,
# the video stops pictures (one under way included), preloading, the background compile, music and track separation,
# which let go within seconds; the picture limit covers that stop and a picture that starts again in between. A prompt
# rewrite under way is not stopped and finishes first. Dubbing and installing, updating or repairing are not stopped
# and can take many minutes: the video says which one holds the lock at once instead of waiting.
OWN_WAIT_SECONDS = dict(picture=180, prompt=120, music=60, stems=60, preload=30, compile=30, other=30,
                        dubbing=0, setup=0)
OWN_TASKS = tuple(OWN_WAIT_SECONDS)
_OWN = {}
_OWN_GUARD = threading.Lock()


def _own_task():
    """The task of the code that asked for a lease: the first caller outside this module and contextlib."""
    frame = sys._getframe(1)
    while frame is not None and frame.f_globals.get('__name__') in (__name__, 'contextlib'):
        frame = frame.f_back
    return OWN_TASK_MODULES.get(frame.f_globals.get('__name__') if frame is not None else None, 'other')


def own_holders():
    """This process's own tasks that hold the GPU-work lock now, in a fixed order."""
    with _OWN_GUARD:
        held = set(_OWN.values())
    return [task for task in OWN_TASKS if task in held]


# Its work for the sound of a film. Asked for beside the task list, so what waits for the card has to look here.
SOUND_TASKS = ('music', 'stems', 'dubbing')


def sound_on_card():
    """The sound task of this process that holds the GPU-work lock now, or None."""
    return next((task for task in own_holders() if task in SOUND_TASKS), None)


def after_own(check, busy=lambda: sound_on_card() is not None, poll=.25):
    """Returns once other work of this process has left the card. It ends by itself, so it is waited for without a limit;
    ``check`` raises when what waits was stopped."""
    while True:
        check()
        if not busy():
            return
        time.sleep(poll)


def wait_for_own_holders(said=lambda task: None, stopped=lambda: False, poll=.25):
    """Wait for this process's own tasks to give the GPU-work lock back, a bounded time per task.

    A task that is not stopped for a video (OWN_WAIT_SECONDS 0) ends the wait at once: the video then fails naming
    it. `said` is told the task waited for, once per task."""
    started, told, deadline = time.monotonic(), [], None
    while True:
        held = own_holders()
        if not held or stopped():
            break
        budget = max(OWN_WAIT_SECONDS[task] for task in held)
        if any(OWN_WAIT_SECONDS[task] == 0 for task in held):
            break
        deadline = max(deadline or 0., started + budget)
        if time.monotonic() >= deadline:
            break
        if held[0] not in told:
            told.append(held[0])
            said(held[0])
        time.sleep(poll)
    return dict(waited_seconds=round(time.monotonic() - started, 2), tasks=told, held=own_holders())


def lock_holders(paths, *, deadline=None):
    """Read-only Linux diagnostics, including orphans retaining inherited FDs."""
    if windows() or not Path('/proc/self/fd').is_dir():
        return []
    identities = set()
    for path in paths:
        if deadline is not None and time.monotonic() >= deadline:
            break
        try:
            item = Path(path).stat()
            identities.add((item.st_dev, item.st_ino))
        except OSError:
            pass
    holders = []
    if not identities:
        return []
    for directory in Path('/proc').iterdir():
        if deadline is not None and time.monotonic() >= deadline:
            break
        if not directory.name.isdigit():
            continue
        try:
            for fd in (directory / 'fd').iterdir():
                if deadline is not None and time.monotonic() >= deadline:
                    break
                try:
                    item = fd.stat()
                    if (item.st_dev, item.st_ino) in identities:
                        holders.append(int(directory.name))
                        break
                except OSError:
                    continue
        except OSError:
            continue
    return sorted(holders)


# Only these small, public command identifiers may leave process diagnostics.
_COMMAND_WORD = re.compile(r'[a-z][a-z0-9_.-]{0,40}\Z')
_EXECUTABLE = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,80}\Z')
_HOLDER_TIMEOUT = 2.0


def _executable_basename(value):
    name = value.replace('\\', '/').rsplit('/', 1)[-1]
    return name if _EXECUTABLE.fullmatch(name) else 'unknown'


def _lock_command(cmdline):
    """Pure allowlist parser: no scripts, option values, prompts or environment."""
    arguments = cmdline.decode('utf-8', errors='replace').rstrip('\0').split('\0')
    executable = _executable_basename(arguments[0])
    index = 1
    # Do not mistake a script/-c argument or an option's value for Python's -m.
    while index < len(arguments) and arguments[index] in (
            '-B', '-u', '-E', '-s', '-S', '-I', '-O', '-OO', '-q', '-P'):
        index += 1
    words = []
    if index < len(arguments) and arguments[index] == '-m':
        # Words after the module are that program's own arguments. Only our own
        # modules have subcommands known not to carry private values.
        own = arguments[index + 1].startswith('freevideo_engine') if index + 1 < len(arguments) else False
        for word in arguments[index + 1:index + (4 if own else 2)]:
            if not _COMMAND_WORD.fullmatch(word):
                break  # Never skip an option/path to expose its value as a word.
            words.append(word)
    return executable, ' '.join(words)


def _holder_line(pid, executable, command='', seconds=None):
    line = f'Lock file open: pid {int(pid)}, {_executable_basename(executable)}'
    if command:
        line += f' ({command})'
    if seconds is not None and math.isfinite(seconds) and seconds >= 0:
        line += f', running {int(seconds)} s'
    return line


def _linux_holder(pid):
    executable, command, seconds = 'unknown', '', None
    try:
        with (Path('/proc') / str(pid) / 'cmdline').open('rb') as stream:
            executable, command = _lock_command(stream.read(65536))
    except Exception:
        pass
    try:
        # comm may itself contain spaces and parentheses; starttime is field 22.
        stat = (Path('/proc') / str(pid) / 'stat').read_text()
        ticks = int(stat.rsplit(')', 1)[1].split()[19])
        uptime = float(Path('/proc/uptime').read_text().split()[0])
        seconds = uptime - ticks / os.sysconf('SC_CLK_TCK')
    except Exception:
        pass
    return _holder_line(pid, executable, command, seconds)


def _windows_command(pid):
    """The allowlisted words of a process's command line, or '' when it cannot be read."""
    try:
        import psutil
        arguments = psutil.Process(pid).cmdline()
    except Exception:
        return ''
    if not arguments:
        return ''
    return _lock_command('\0'.join(arguments).encode('utf-8', errors='replace'))[1]


def _windows_lock_holders(paths, deadline, lines):
    """Restart Manager is read-only here: never request a shutdown or restart."""
    import ctypes
    from ctypes import POINTER, c_int32, c_uint32, c_void_p, c_wchar, c_wchar_p

    class FileTime(ctypes.Structure):
        _fields_ = [('low', c_uint32), ('high', c_uint32)]

    class UniqueProcess(ctypes.Structure):
        _fields_ = [('pid', c_uint32), ('started', FileTime)]

    class ProcessInfo(ctypes.Structure):
        _fields_ = [('process', UniqueProcess), ('app', c_wchar * 256),
                    ('service', c_wchar * 64), ('kind', c_int32),
                    ('status', c_uint32), ('session', c_uint32), ('restartable', c_int32)]

    manager = ctypes.WinDLL('rstrtmgr.dll', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32.dll', use_last_error=True)
    signatures = (
        (manager.RmStartSession, [POINTER(c_uint32), c_uint32, c_wchar_p], c_uint32),
        (manager.RmRegisterResources, [c_uint32, c_uint32, POINTER(c_wchar_p), c_uint32,
                                      POINTER(UniqueProcess), c_uint32, POINTER(c_wchar_p)], c_uint32),
        (manager.RmGetList, [c_uint32, POINTER(c_uint32), POINTER(c_uint32),
                           POINTER(ProcessInfo), POINTER(c_uint32)], c_uint32),
        (manager.RmEndSession, [c_uint32], c_uint32),
        (kernel.OpenProcess, [c_uint32, c_int32, c_uint32], c_void_p),
        (kernel.QueryFullProcessImageNameW, [c_void_p, c_uint32, c_wchar_p, POINTER(c_uint32)], c_int32),
        (kernel.CloseHandle, [c_void_p], c_int32),
    )
    for function, arguments, result in signatures:
        function.argtypes, function.restype = arguments, result
    session = c_uint32()
    if time.monotonic() >= deadline or manager.RmStartSession(ctypes.byref(session), 0, ctypes.create_unicode_buffer(33)):
        return
    try:
        resources = (c_wchar_p * len(paths))(*(str(Path(path).absolute()) for path in paths))
        if not resources or time.monotonic() >= deadline:
            return
        if manager.RmRegisterResources(session, len(resources), resources, 0, None, 0, None):
            return
        needed, count, reason = c_uint32(), c_uint32(), c_uint32()
        items = None
        # The list can grow between calls. Bound both allocation and retries.
        for _ in range(3):
            if time.monotonic() >= deadline:
                return
            status = manager.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), items, ctypes.byref(reason))
            if status == 0:
                break
            if status != 234 or not 0 < needed.value <= 4096:  # ERROR_MORE_DATA
                return
            count.value = needed.value
            items = (ProcessInfo * count.value)()
        else:
            return
        holders = {item.process.pid: item for item in (items or ())[:count.value]
                   if item.process.pid and item.process.pid != os.getpid()}
        for pid in sorted(holders)[:5]:
            if time.monotonic() >= deadline:
                return
            item = holders[pid]
            executable = _executable_basename(item.app)
            seconds = None
            try:
                ticks = (item.process.started.high << 32) | item.process.started.low
                if ticks:
                    seconds = time.time() - (ticks / 10_000_000 - 11_644_473_600)
            except Exception:
                pass
            # RM's app name is the fallback when the process has exited or access
            # is denied. QueryFullProcessImageNameW returns no command arguments.
            position = len(lines)
            lines.append(_holder_line(pid, executable, seconds=seconds))
            handle = None
            try:
                handle = kernel.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
                if handle and time.monotonic() < deadline:
                    image = ctypes.create_unicode_buffer(32768)
                    size = c_uint32(len(image))
                    if kernel.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size)):
                        lines[position] = _holder_line(pid, image.value, seconds=seconds)
                        # The image is python.exe for every FreeVideo process; its -m module (allowlisted, as on
                        # Linux) tells a warm-up worker from a compile or a generation.
                        command = _windows_command(pid) if time.monotonic() < deadline else ''
                        if command:
                            lines[position] = _holder_line(pid, image.value, command, seconds)
            except Exception:
                pass
            finally:
                if handle:
                    kernel.CloseHandle(handle)
        if len(holders) > 5:
            lines.append(f'Lock file open: and {len(holders) - 5} more')
    finally:
        manager.RmEndSession(session)


def describe_lock_holders(paths) -> list[str]:
    """Best-effort, redacted diagnostics; even a stalled OS call gets two seconds.

    A daemon thread is deliberate: native calls have no timeout, and an attempt
    to cancel Restart Manager must not delay the busy exit or interpreter exit.
    Completed rows remain available if a later process/API query fails or hangs.
    """
    lines = []

    def query():
        try:
            if windows():
                _windows_lock_holders(paths, deadline, lines)
            else:
                holders = sorted(set(lock_holders(paths, deadline=deadline)) - {os.getpid()})
                for pid in holders[:5]:
                    if time.monotonic() >= deadline:
                        return
                    lines.append(_linux_holder(pid))
                if len(holders) > 5:
                    lines.append(f'Lock file open: and {len(holders) - 5} more')
        except Exception:
            pass
        finally:
            done.set()

    try:
        deadline = time.monotonic() + _HOLDER_TIMEOUT
        done = threading.Event()
        threading.Thread(target=query, daemon=True, name='lock-holder-diagnostics').start()
        done.wait(max(0, deadline - time.monotonic()))
    except Exception:
        pass
    return lines[:]


def device_lock_path(device, path=None):
    """The lease for one device, beside the machine lease it shares a root with."""
    base = Path(path or os.environ.get('FREEVIDEO_LOCK_PATH', data_root() / 'engine.lock'))
    token = re.sub(r'[^A-Za-z0-9-]', '_', str(device))[:64] or 'unknown'
    return base.with_name(base.stem + '-gpu-' + token + base.suffix)


def name_busy_lock(error, path, shared, wait_seconds):
    """Say which lease a refused acquisition wanted; the bare errno names nothing."""
    path = Path(path)
    token = path.stem.partition('-gpu-')[2]
    error.busy_lock = dict(lock=('device lease ' + path.name.replace(token, token[:8]) if token
                                 else 'installation lease ' + path.name),
                           shared=bool(shared), waited_seconds=round(wait_seconds, 3))
    error.busy_lock_path = path


def busy_lock_details(error):
    """Name, wait and current holders of the lease an acquisition was refused, else {}."""
    details = dict(getattr(error, 'busy_lock', None) or {})
    if details:
        try:
            details['holders'] = describe_lock_holders([error.busy_lock_path])
        except Exception:
            pass
    return details


def failure_frames(error, limit=12):
    """The traceback as 'file:line in function' rows: no source text, no folders, no values."""
    import traceback
    return ['%s:%d in %s' % (Path(frame.filename).name, frame.lineno, frame.name)
            for frame in traceback.extract_tb(error.__traceback__)[-limit:]]


LOCKFILE_FAIL_IMMEDIATELY = 0x1


def windows_byte_lock_call(name, descriptor, *flags):
    """kernel32 LockFileEx / UnlockFileEx on the first byte (Offset 0, length 1) of the descriptor's file."""
    import ctypes
    import msvcrt

    class Overlapped(ctypes.Structure):  # OVERLAPPED: the byte range starts at Offset/OffsetHigh (0 here)
        _fields_ = [('Internal', ctypes.c_void_p), ('InternalHigh', ctypes.c_void_p), ('Offset', ctypes.c_uint32),
                    ('OffsetHigh', ctypes.c_uint32), ('hEvent', ctypes.c_void_p)]

    call = getattr(ctypes.WinDLL('kernel32', use_last_error=True), name)
    call.argtypes = [ctypes.c_void_p] + [ctypes.c_uint32] * (len(flags) + 2) + [ctypes.POINTER(Overlapped)]
    call.restype = ctypes.c_int
    if not call(msvcrt.get_osfhandle(descriptor), *flags, 1, 0, ctypes.byref(Overlapped())):
        raise ctypes.WinError(ctypes.get_last_error())


def windows_shared_lock(descriptor):
    """A shared lock on the file's first byte, failing at once when it is held exclusively (Windows).

    msvcrt.locking has no shared mode: its LK_NBRLCK is the same as LK_NBLCK, an exclusive LockFile, so two holders
    of the "shared" machine lease excluded each other and a generation on a second GPU waited for the first one to
    end. LockFileEx without LOCKFILE_EXCLUSIVE_LOCK takes the shared lock; the exclusive leases keep msvcrt.locking,
    whose LockFile lock on the same byte excludes it and is excluded by it."""
    windows_byte_lock_call('LockFileEx', descriptor, LOCKFILE_FAIL_IMMEDIATELY, 0)


def windows_shared_unlock(descriptor):
    """Release the shared lock taken by windows_shared_lock, at the same byte, before the handle is closed."""
    windows_byte_lock_call('UnlockFileEx', descriptor, 0)


def windows_open_error(path):
    """The Windows error code of opening the file for writing, as Python's open() reports only errno 13 for both a
    sharing violation (32) and a refused access (5); None when it opens (and is closed again) or cannot be asked."""
    try:
        import ctypes
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.CreateFileW.restype = ctypes.c_void_p
        kernel32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                         ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        # FILE_APPEND_DATA, shared for read, write and delete, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL
        handle = kernel32.CreateFileW(str(path), 0x0004, 0x7, None, 4, 0x80, None)
        if handle in (None, ctypes.c_void_p(-1).value):
            return ctypes.get_last_error()
        kernel32.CloseHandle(ctypes.c_void_p(handle))
    except (AttributeError, OSError, ValueError):
        pass
    return None


def open_lease_file(path, shared=False):
    """Open a lease's file for appending. Two Windows refusals of the open mend themselves or wait: a file marked
    read-only (copied from a read-only folder, or set by a sync tool) gets its write permission back and is opened
    again; a file another program has open without sharing (an antivirus or backup scan) is refused as busy, so a
    caller that waits for the lease tries again, as for any other holder."""
    try:
        return path.open('a+b')
    except PermissionError as error:
        if not windows():
            raise
        if windows_open_error(path) == 32:  # ERROR_SHARING_VIOLATION: open in another program for now
            busy = BlockingIOError(ENGINE_BUSY)
            name_busy_lock(busy, path, shared, 0)
            raise busy from error
        try:
            mode = path.stat().st_mode
        except OSError:
            raise error from None
        if mode & stat.S_IWRITE:
            raise
        os.chmod(path, mode | stat.S_IWRITE)
        return path.open('a+b')


@contextmanager
def runtime_lock(path=None, *, inherit=True, shared=False, wait_seconds=0):
    """Take a lease, optionally waiting a bounded time for acquisition only."""
    if not math.isfinite(wait_seconds) or wait_seconds < 0:
        raise ValueError('Runtime lock wait must be finite and nonnegative')
    path = Path(path or os.environ.get('FREEVIDEO_LOCK_PATH', data_root() / 'engine.lock'))
    path.parent.mkdir(parents=True, exist_ok=True)
    task = _own_task()
    inherited = inherited_fd() if inherit else None
    # One deadline for the whole acquisition: a lease file another program has open for a moment is waited for too.
    deadline = time.monotonic() + wait_seconds
    if inherited is None:
        while True:
            try:
                stream = open_lease_file(path, shared)
                break
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise
                time.sleep(min(0.075, remaining))
    else:
        descriptor = int(inherited)
        actual, expected = os.fstat(descriptor), path.stat()
        if (actual.st_dev, actual.st_ino) != (expected.st_dev, expected.st_ino):
            raise ValueError('Inherited runtime lock descriptor does not match the GPU-work lock')
        stream = os.fdopen(os.dup(descriptor), 'a+b')
    windows_shared_held = False
    try:
        # An inherited descriptor shares the parent's open-file description.
        # Close our descriptor on exit; do not unlock the parent's live work.
        while True:
            try:
                if windows():
                    if inherited is None:
                        import msvcrt
                        if path.stat().st_size == 0:
                            stream.write(b'\0')
                            stream.flush()
                        stream.seek(0)
                        try:
                            if shared:
                                windows_shared_lock(stream.fileno())
                                windows_shared_held = True
                            else:
                                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                        except OSError as error:
                            raise BlockingIOError(ENGINE_BUSY) from error
                    # The parent holds the byte-range lock; its Job Object owns this
                    # worker tree. Closing a duplicated child handle must not unlock it.
                else:
                    import fcntl
                    fcntl.flock(stream, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
                break
            except BlockingIOError as error:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    name_busy_lock(error, path, shared, wait_seconds)
                    raise
                time.sleep(min(0.075, remaining))
                # A delayed wakeup must not start another attempt after budget.
                if time.monotonic() >= deadline:
                    name_busy_lock(error, path, shared, wait_seconds)
                    raise
        # The body is outside the retry loop: a failed request must never rerun.
        if inherited is None and path.name == 'engine.lock':
            with _OWN_GUARD:
                _OWN[id(stream)] = task
        yield stream.fileno()
    finally:
        with _OWN_GUARD:
            _OWN.pop(id(stream), None)
        if windows_shared_held:
            try:
                windows_shared_unlock(stream.fileno())
            except OSError as error:
                # The close below releases the byte range anyway.
                print('Could not unlock the shared lease at %s: %s.' % (path, error), file=sys.stderr, flush=True)
        # Releasing the lease must not discard completed work. Taking it still
        # fails loudly, but once the request has run, a close that fails has
        # nothing left to protect: the kernel drops the descriptor when this
        # process exits, and the lease is advisory, so the next holder waits on
        # the file rather than on this handle. Observed once in 120 concurrent
        # eight-GPU measurements on a WekaFS share, as OSError EBADFD raised by
        # the close itself after a full video had been sampled, decoded and
        # written; the exit code threw that video away.
        try:
            stream.close()
        except OSError as error:
            print('Could not release the runtime lease at %s: %s. The request is '
                  'unaffected; the descriptor is dropped when this process exits.'
                  % (path, error), file=sys.stderr, flush=True)
