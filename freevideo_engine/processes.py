"""Worker creation, inherited leases and platform-specific bounded cleanup."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import threading
from contextlib import contextmanager

from . import launch_view
from .system import windows

HANDLE_ENV = 'FREEVIDEO_RUNTIME_LOCK_HANDLE'
CREATE_SUSPENDED = 0x4
# Windows: how long a new process is taken to be still loading its first libraries. A stop signal that reaches it then can end it
# in the middle of that, for which Windows has an error window of its own (0xc0000142). Each start is two of them, the host and
# the command it starts, tenths of a second one after the other. A few seconds cover both and cost nothing that was made: before a
# worker has put its own handler in place, which comes after its imports, the signal ends it on the spot as well. From a cold
# disk it can take longer than this: a caller that is told when its process is up says so (stop's `at_work`).
NEW_SECONDS = 3.
_spawn_lock = threading.Lock()


def inherited_fd():
    """Adopt a Windows handle once; CRT descriptor numbers are process-local."""
    value = os.environ.get(HANDLE_ENV)
    if windows() and value:
        import msvcrt
        handle = int(value)
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
        os.environ.pop(HANDLE_ENV)
        os.environ['FREEVIDEO_RUNTIME_LOCK_FD'] = str(descriptor)
        return descriptor
    value = os.environ.get('FREEVIDEO_RUNTIME_LOCK_FD')
    return int(value) if value is not None else None


def descriptors():
    descriptor = inherited_fd()
    return () if descriptor is None else (descriptor,)


def frozen_windows():
    """The packaged Windows launcher: sys.executable is FreeVideo.exe, which has no Python command line. A child it
    starts with its own environment joins its PyInstaller extraction instead of running Python."""
    return bool(getattr(sys, 'frozen', False)) and os.name == 'nt'


def module_command(module, *arguments, python=None, source=None):
    """Also works with portable Windows Python, whose ._pth ignores PYTHONPATH.

    python and source name another interpreter and the folder holding freevideo_engine, as the packaged Windows
    launcher needs: it cannot run a module itself (frozen_windows)."""
    if python is None and getattr(sys, 'frozen', False) and sys.platform.startswith('linux'):
        # The Linux launcher (AppImage) runs its own helpers; see modern_launcher.main.
        return [sys.executable, '--freevideo-module', module, *map(str, arguments)]
    from .installed_entry import INSTALLED_ONLY
    code = (INSTALLED_ONLY + "import runpy;sys.path.insert(0,sys.argv.pop(1));"
            "runpy.run_module(sys.argv.pop(1),run_name='__main__',alter_sys=True)")
    if python is not None:
        return [str(python), '-B', '-X', 'utf8', '-c', code, str(source or Path(__file__).resolve().parents[1]), module,
                *map(str, arguments)]
    source = Path(__file__).resolve().parents[1]
    view = launch_view.current()
    if view is not None:
        # Resolving leads back to the real folder; the child imports from the short one.
        source = launch_view.value(source, view)
    return [sys.executable, '-B', '-X', 'utf8', '-c', code, str(source), module, *map(str, arguments)]


def start_note(process):
    """What was unusual when `process` was started, one line for the log of the run, or ''."""
    note = getattr(process, 'start_note', '')
    return note if isinstance(note, str) else ''


class WindowsPopen(subprocess.Popen):
    start_note = ''
    began = None        # time.monotonic() when it was let run

    def __init__(self, command, *, pass_fds=(), env=None, **kwargs):
        import ctypes
        import msvcrt
        from .win32 import Job, HANDLE, checked, kernel32, resume_suspended
        lib = kernel32()
        self.job = Job()
        handles = []
        environment = dict(os.environ if env is None else env)
        # A worker must belong to the Job before it can spawn anything; this
        # closes the launch/kill race. The frozen GUI starts the worker itself
        # suspended, assigns it and resumes it. It used to start a hidden
        # PowerShell gate with -ExecutionPolicy Bypass, the pattern behind a
        # Defender Trojan:Script/Wacatac.B!ml verdict on the unsigned EXE.
        # Managed Python keeps its Python gate, which waits for assignment.
        frozen = getattr(sys, 'frozen', False)
        try:
            if frozen:
                if pass_fds:
                    raise ValueError('The desktop launcher delegates runtime leases to managed Python')
                host, flags = list(command), subprocess.CREATE_NEW_PROCESS_GROUP | CREATE_SUSPENDED
            else:
                gate = checked(lib.CreateEventW(None, True, False, None))
                handles.append(gate)
                host, flags = module_command('freevideo_engine.process_host', gate, *command), subprocess.CREATE_NEW_PROCESS_GROUP
            with _spawn_lock:
                if not frozen:
                    checked(lib.SetHandleInformation(gate, 1, 1))
                if len(pass_fds) > 1:
                    raise ValueError('Only the runtime lease may be inherited by a Windows worker')
                for fd in pass_fds:
                    duplicate = HANDLE()
                    current = lib.GetCurrentProcess()
                    checked(lib.DuplicateHandle(current, msvcrt.get_osfhandle(fd), current,
                                                ctypes.byref(duplicate), 0, True, 2))
                    handles.append(duplicate.value)
                    environment[HANDLE_ENV] = str(duplicate.value)
                if not pass_fds:
                    environment.pop(HANDLE_ENV, None)
                    environment.pop('FREEVIDEO_RUNTIME_LOCK_FD', None)
                info = subprocess.STARTUPINFO()
                info.lpAttributeList = {'handle_list': handles}
                # Managed Python is not frozen. It still launches native
                # helpers after the GUI starts; hide those job gates too.
                info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                info.wShowWindow = 0
                kwargs.pop('start_new_session', None)
                kwargs.pop('close_fds', None)
                super().__init__(host, env=environment, startupinfo=info, close_fds=True,
                                 creationflags=flags, **kwargs)
                self.job.assign(self._handle)
                if frozen:
                    threads, holds = resume_suspended(self.pid)
                    notes = []
                    if threads > 1:
                        notes.append('The new process %d had %d threads before it ran: another program put %d in. '
                                     'It was started.' % (self.pid, threads, threads - 1))
                    if holds:
                        notes.append('Another program held the new process %d too (%d).' % (self.pid, holds))
                    self.start_note = ' '.join(notes)
                else:
                    checked(lib.SetEvent(gate))
                self.began = time.monotonic()
        except BaseException:
            if getattr(self, '_child_created', False):
                super().kill()
                super().wait(timeout=5)
            self.job.close()
            raise
        finally:
            for handle in handles:
                lib.CloseHandle(handle)

    def poll(self):
        value = super().poll()
        if value is not None:
            self.job.close()
        return value

    def wait(self, timeout=None):
        value = super().wait(timeout=timeout)
        self.job.close()
        return value

    def kill(self):
        self.job.kill()

    def terminate(self):
        self.kill()

    def end_all(self, timeout=5):
        """End everything in the job, and return once nothing of it runs: what it held open is free then."""
        self.job.kill()
        until = time.monotonic() + timeout
        while (self.job.used() or (0, 0))[1] and time.monotonic() < until:
            time.sleep(.01)
        self.wait(timeout=timeout)


# Windows, for a process that goes on after the one that starts it: a process group of its own, out of the starter's job, and
# with a console nobody sees. Not DETACHED_PROCESS, which leaves it without any and makes Windows ignore CREATE_NO_WINDOW:
# the python.exe of a virtual environment starts the real Python as a program of its own, and that one then gets a new
# console window on the screen. Closing that empty window ends the work behind it.
OUT_OF_JOB = 0x01000000                             # CREATE_BREAKAWAY_FROM_JOB
APART = 0x00000200 | 0x08000000 | OUT_OF_JOB        # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW


def popen(command, *, pass_fds=(), supervise=False, **kwargs):
    for name in ('creationflags', 'startupinfo'):
        if name in kwargs:      # set here on Windows, windowless; said on every system, so that a caller is not wrong on Windows alone
            raise TypeError('processes.popen sets %s itself' % name)
    # A child of an offline runtime that needs its short root, or of a process
    # already running from it, starts from that root (see launch_view).
    view = launch_view.current(kwargs.get('env')) or launch_view.current()
    if view is not None:
        command, kwargs['env'], cwd = launch_view.execution(command, kwargs.get('env'), kwargs.get('cwd'), view)
        if cwd is not None:
            kwargs['cwd'] = cwd
    if windows():
        return WindowsPopen(command, pass_fds=pass_fds, **kwargs)
    if sys.platform == 'darwin':
        import shutil
        from .macos_process_host import command as watched
        executable = str(command[0])
        if os.sep in executable and not os.path.isabs(executable):
            executable = str(Path(kwargs.get('cwd') or os.getcwd()) / executable)
        if shutil.which(executable, path=(kwargs.get('env') or os.environ).get('PATH')) is None:
            raise FileNotFoundError(2, 'Install executable not found', str(command[0]))
        command = watched(command, pass_fds)
    if supervise and sys.platform == 'linux':
        import shutil
        executable = str(command[0])
        if os.sep in executable and not os.path.isabs(executable):
            executable = str(Path(kwargs.get('cwd') or os.getcwd()) / executable)
        if shutil.which(executable, path=(kwargs.get('env') or os.environ).get('PATH')) is None:
            raise FileNotFoundError(2, 'Install executable not found', str(command[0]))
        command = module_command('freevideo_engine.linux_process_host',
                                 os.getpid(), ','.join(map(str, pass_fds)), *command)
    return subprocess.Popen(command, pass_fds=pass_fds, **kwargs)


def end(process):
    """End one from popen at once, without waiting for it. On a Mac that is the watcher it was started under: killed, it
    would leave the worker running with its output open, asked to end it takes the worker with it."""
    (process.terminate if sys.platform == 'darwin' else process.kill)()


def gone(process):
    """The worker process no longer exists, checked directly rather than by a signal."""
    try:
        if hasattr(process, 'created'):
            from .resident_process import alive
            return not alive(process.pid, process.created)
        return process.poll() is not None
    except BaseException:
        return False


def started_at(pid, shared=False):
    """When process `pid` was created, as a value comparable only with another reading for the same pid on this
    computer: a process that was given the pid later reads differently. None when it cannot be read.
    shared: for a value another process compares, which may run in another language or time zone (macOS writes it out)."""
    try:
        if windows():
            from .win32 import process_start_tick
            return process_start_tick(pid)
        if sys.platform.startswith('linux'):
            stat = Path('/proc/%d/stat' % pid).read_text(encoding='ascii', errors='replace')
            # The name in parentheses may hold spaces; the start time is field 22, the 20th after it.
            return int(stat[stat.rindex(')') + 2:].split()[19])
        if sys.platform == 'darwin':
            found = subprocess.run(['ps', '-o', 'lstart=', '-p', str(pid)], capture_output=True, text=True, timeout=5,
                                   env=dict(os.environ, LC_ALL='C', TZ='UTC') if shared else None)
            return (found.stdout.strip() or None) if found.returncode == 0 else None
    except (OSError, ValueError, IndexError, AttributeError, subprocess.SubprocessError):
        return None
    return None


def still_runs(pid, created):
    """Whether the process that `started_at(pid, shared=True)` read as `created` goes on. One that has ended may be listed for as
    long as its parent has not asked how, or another program has it open."""
    if type(pid) is not int or pid <= 0 or created is None or started_at(pid, shared=True) != created:
        return False
    if windows():
        from .win32 import process_exited
        return process_exited(pid) is not True
    try:
        stat = Path('/proc/%d/stat' % pid).read_text(encoding='ascii', errors='replace')
        return stat[stat.rindex(')') + 2] not in 'ZX'
    except (OSError, ValueError, IndexError):
        return not sys.platform.startswith('linux')


def end_left(pid, created, grace=2.):
    """End a process that is no child of this one: `pid`, and `created` as `started_at(pid, shared=True)` read when it was
    started, so that another one that was given the number since is left alone. True once it is gone, or was."""
    if type(pid) is not int or pid <= 0 or created is None or pid == os.getpid():
        return False
    if windows():
        from .win32 import end_process
        return end_process(pid, created)
    for number, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 3.)):
        if not still_runs(pid, created):
            return True
        try:
            os.kill(pid, number)
        except ProcessLookupError:
            return True
        except OSError:
            return False
        until = time.monotonic() + wait
        while time.monotonic() < until and still_runs(pid, created):
            time.sleep(.05)
    return not still_runs(pid, created)


def _new(process):
    began = getattr(process, 'began', None)
    return isinstance(began, float) and time.monotonic() - began < NEW_SECONDS


def stop(process, grace=10, *, at_work=None):
    """Ask it to end, and end it after `grace` seconds. On Windows one that was only just started is ended at once with
    everything it started, without the signal (NEW_SECONDS). `at_work`: whether it has come up, where the caller knows."""
    if hasattr(process, 'stop_request'):
        return process.stop_request(grace=grace)
    if sys.platform == 'darwin':
        from .macos_process_host import stop as stop_native
        return stop_native(process, grace=grace)
    if process.poll() is not None:
        return
    if windows() and (_new(process) if at_work is None else not at_work):
        process.end_all()
        return
    try:
        if windows():
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            os.killpg(process.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        if windows():
            process.kill()
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.wait(timeout=5)


def _runs(process):
    import psutil
    try:
        return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def stop_service(pid, port, at_rest, grace=10):
    """End process `pid`, which said it is FreeVideo's page service, with the processes it started. True once they ended;
    None when it is working after all; False, with nothing stopped, when it is not this user's process listening on `port`."""
    import psutil
    try:
        service = psutil.Process(pid)
        # Its own sockets only: looking through every process's needs an administrator on a Mac.
        sockets = getattr(service, 'net_connections', None) or service.connections
        if (pid in (os.getpid(), os.getppid()) or service.username() != psutil.Process().username()
                or not any(row.status == psutil.CONN_LISTEN and row.laddr and row.laddr.port == port for row in sockets(kind='tcp'))):
            return False

        def spent(processes):
            total = 0.
            for each in processes:
                try:
                    total += sum(each.cpu_times()[:2])
                except psutil.Error:
                    pass
            return total
        tree = [service, *service.children(recursive=True)]
        before = spent(tree)
        time.sleep(1)
        # Work it does not speak of (a piece of music, a file being joined) shows as processor time: at rest it is 0.01 s
        # at most, while work on a crowded computer may get far less than the whole second.
        if spent(tree) - before > .1 or not at_rest():
            return None

        def left(processes, seconds):
            """Those still running after at most `seconds`; one that ended and only waits for its parent is not."""
            until = time.monotonic() + seconds
            while True:
                processes = [each for each in processes if _runs(each)]
                if not processes or time.monotonic() >= until:
                    return processes
                time.sleep(.1)
        tree = [service, *service.children(recursive=True)]
        service.terminate()
        left([service], grace)
        rest = left(tree, 1)
        for process in rest:
            try:
                process.kill()
            except psutil.NoSuchProcess:
                pass
        return not left(rest, 5)
    except (psutil.Error, OSError):
        return False


def run(command, *, timeout=None, check=False, capture_output=False, input=None, **kwargs):
    if capture_output:
        kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if input is not None:
        kwargs['stdin'] = subprocess.PIPE
    kwargs.setdefault('start_new_session', True)
    with popen(command, **kwargs) as process:
        try:
            stdout, stderr = process.communicate(input, timeout=timeout)
        except BaseException:
            stop(process)
            raise
        result = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
    if check:
        result.check_returncode()
    return result


def termination_handler(handler):
    """Enter cancellation once; repeated signals must not interrupt cleanup.

    A supervisor may signal both a process group and its adopted children.
    Raising again while stop()/report settlement is running turns a confirmed
    user cancellation into an unacknowledged worker exit. Forced termination
    remains the supervising process's bounded SIGKILL / Job responsibility.
    """
    names = (signal.SIGINT, signal.SIGTERM, signal.SIGBREAK) if windows() else (signal.SIGINT, signal.SIGTERM)
    cancelled = False
    def once(signum, frame):
        nonlocal cancelled
        if not cancelled:
            cancelled = True
            handler(signum, frame)
    return {name: signal.signal(name, once) for name in names}


# Windows console control events (SetConsoleCtrlHandler); Python turns each of them into SIGBREAK.
CONSOLE_EVENTS = {0: 'Ctrl+C', 1: 'Ctrl+Break', 2: 'console closed', 5: 'Windows sign-out', 6: 'Windows shutdown or restart'}


def interruption_message(signum, event=None):
    """What setup raises when a stop signal ends it; the Windows console event, when one came, tells a sign-out or a
    shutdown apart (failure_details.setup_stopped reads it)."""
    return 'Setup interrupted by signal %s%s' % (
        signum, '' if event is None else '; Windows console event %d (%s)' % (event, CONSOLE_EVENTS.get(event, 'other')))


def console_event_recorder():
    """(last, remove): last() is the Windows console control event this process received last, or None; remove() stops
    recording. The handler only records and lets the next handler (Python's own, which raises SIGBREAK) run; elsewhere
    nothing is recorded."""
    if not windows():
        return (lambda: None), (lambda: None)
    import ctypes
    from ctypes import wintypes
    seen = []
    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
    def record(kind):
        seen.append(int(kind))
        return False
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.SetConsoleCtrlHandler.argtypes = [ctypes.c_void_p, wintypes.BOOL]
    kernel32.SetConsoleCtrlHandler.restype = wintypes.BOOL
    added = bool(kernel32.SetConsoleCtrlHandler(ctypes.cast(record, ctypes.c_void_p), True))

    def remove():
        if added:
            kernel32.SetConsoleCtrlHandler(ctypes.cast(record, ctypes.c_void_p), False)
    remove.handler = record  # the callback must outlive the registration
    return (lambda: seen[-1] if seen else None), remove


def restore_handlers(previous):
    for name, handler in previous.items():
        signal.signal(name, handler)


def pin_attention_priority():
    """Fix the order in which native attention tries its kernels.

    The text encoder's attention changes this process-wide order and never
    restores it, so the text refiner picked flash attention after an encode in
    the same process but cuDNN attention in a fresh one on Blackwell, with
    different bf16 results for the same input. Call it once CUDA is
    initialized, before native attention runs: flash, memory-efficient, math,
    cuDNN. The first kernel selection on a device installs the default order
    and overrides an earlier setting, so one selection is made first.
    """
    try:
        import torch
        if torch.cuda.is_available():
            probe = torch.empty(1, 1, 16, 64, device='cuda', dtype=torch.bfloat16)
            torch._fused_sdp_choice(probe, probe, probe)
        torch._C._set_sdp_priority_order([2, 1, 0, 3, 4])
        torch._C._set_sdp_priority_order([1, 2, 0, 3, 4])
    except (ImportError, AttributeError, RuntimeError, TypeError):
        pass


@contextmanager
def worker_signals():
    """Let Windows workers finalize stage reports before the Job timeout."""
    def interrupted(signum, frame):
        raise KeyboardInterrupt('Worker interrupted by signal %s' % signum)
    previous = termination_handler(interrupted) if windows() else {}
    try:
        yield
    finally:
        restore_handlers(previous)
