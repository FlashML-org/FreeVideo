"""Private local IPC for a ComfyUI-owned, reusable engine worker.

The worker receives the active controller's real GPU lease by descriptor/handle
transfer. It closes that lease before going idle. The controller still measures
and can stop the physical worker, so caching does not bypass RAM guards, attempt
history, cancellation, or the Windows process tree supervisor. No public port.
"""
import atexit
import contextlib
from dataclasses import replace
import json
import logging
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess
import sys
import threading
import time

from .execution_paths import execution_environment
from . import processes
from .monitoring import save

ENV = 'FREEVIDEO_RESIDENT_SESSION'
GiB = 2**30
# A successful request settles individual caches inside the worker, then keeps
# it without an idle limit unless KEEP_IDLE_SECONDS sets one. It gives up the
# worker at once when another program's GPU use grows, host memory runs low, an
# image or prompt model starts (those release it themselves), or the agent asks
# for the card back. A failed request without a queued part releases it as
# before; a next part already on its way is held for HOLD_SECONDS.
HOLD_SECONDS = 90.
# How often a held idle worker is asked what it gave back by itself.
STATUS_SECONDS = 10.
AGENT_HOLD_SECONDS = 30.
KEEP_IDLE_SECONDS = None
OTHER_GPU_GROWTH = 512 * 2**20
AHEAD_CARD_FREE = 256 * 2**20   # see ahead_pressure
# Another program's growth asks for the kept models only when the card runs short: with this share of it still free, and
# at least this many bytes, that program has room and the next video starts with the models loaded. A large card only:
# with 24 GB or less, kept video models leave less than this.
ROOMY_CARD_SHARE, ROOMY_CARD_BYTES = .25, 8 * GiB
# How many of the programs that took the card a release record names.
OTHER_PROGRAMS_NAMED = 3
PRELOAD_CONTEXT_BYTES = 1536 * 2**20  # what the preload's process adds beside its weights (context, allocator, staging; measured 1.4 GiB)
HOST_FLOOR = 4 * GiB
# The host memory a kept idle worker leaves free, as a share of the memory this process may use (the cgroup limit
# when there is one, else the machine's); never less than HOST_FLOOR. Below it another program is pressing and the
# worker goes. There is no fixed floor beyond this: the next request's plan counts the idle worker's reclaimable
# memory as available (credit) and the worker gives back only what that request needs (ModelBank.make_room).
HOST_MARGIN_FRACTION = .05
RELEASE_LOG = 20


SESSIONS_KEPT = 10
SESSION_NAME = re.compile(r'interactive-[0-9a-f]{16}')


# A worker that stopped taking requests, or that left with this one already at its door.
GONE = (FileNotFoundError, ConnectionRefusedError, ConnectionResetError, BrokenPipeError, EOFError)


class SessionRestarted(RuntimeError):
    """No new GPU work started; the old worker was confirmed stopped."""


class SessionBusy(RuntimeError):
    """A running request owns this worker; its allocations are not idle credit."""


class StartStopped(RuntimeError):
    """The caller asked to stop while the worker was still starting; it was stopped and nothing ran on it."""


class MissingCapability(RuntimeError):
    """The running worker is from before the requested operation. Nothing was sent to it."""


class WorkerStillRunning(RuntimeError):
    """The old worker was told to stop and is still there, so no other GPU work may start beside it."""
    worker_stop_confirmed = False


# How long to wait for a worker that was told to stop. Ending a process that holds a large CUDA context can take
# far longer than a few seconds on Windows; a worker that leaves sooner ends the wait at once.
EXIT_WAIT = 60.
# How long after its end a worker may still be giving back what it held.
RETURN_WAIT = 20.


def _exited(pid, created, seconds=EXIT_WAIT):
    deadline = time.monotonic() + seconds
    while alive(pid, created) and time.monotonic() < deadline:
        time.sleep(.025)
    if alive(pid, created):
        return False
    _given_back(pid, created)
    return True


def _given_back(pid, created, seconds=RETURN_WAIT):
    """Waits until an ended worker has given back its memory and the card's; never a reason to refuse.

    Linux calls a process a zombie as soon as its first thread has ended, but what it held goes with the last one: with
    14 GB of locked weights that took two seconds more, and a retry planned in between saw a quarter of the memory.
    """
    deadline = time.monotonic() + seconds
    while _ending(pid, created) and time.monotonic() < deadline:
        time.sleep(.025)


def _ending(pid, created):
    import psutil
    try:
        process = psutil.Process(pid)
        return (process.create_time() == created and process.status() == psutil.STATUS_ZOMBIE
                and process.num_threads() > 1)
    except (psutil.Error, OSError, ValueError):
        return False


def _still_running(why):
    return WorkerStillRunning('The previous FreeVideo background process did not close (%s); '
                              'refusing concurrent GPU work' % why)


def send(connection, value):
    connection.send_bytes(json.dumps(value, allow_nan=False).encode('utf-8'))


def receive(connection, timeout=None):
    if timeout is not None and not connection.poll(timeout):
        raise TimeoutError('Resident engine did not respond')
    return json.loads(connection.recv_bytes(2**20))


def _send_lease(connection, descriptor, destination_pid):
    if os.name != 'nt':
        from multiprocessing.reduction import send_handle
        send_handle(connection, descriptor, destination_pid)
        return
    import _winapi
    import msvcrt
    # CPython 3.9/3.12 send_handle passes DUPLICATE_SAME_ACCESS as the desired
    # access mask, not DuplicateHandle's options. For files that becomes only
    # FILE_WRITE_DATA, losing the permissions needed to validate/use the lease.
    # Duplicate explicitly with unchanged access and transfer only its integer
    # value over our authenticated JSON channel. The receiver owns the copy;
    # RemoteProcess stops it on any failed/ambiguous handoff, closing that copy.
    target = _winapi.OpenProcess(_winapi.PROCESS_DUP_HANDLE, False, destination_pid)
    try:
        handle = _winapi.DuplicateHandle(_winapi.GetCurrentProcess(),
            msvcrt.get_osfhandle(descriptor), target, 0, False, _winapi.DUPLICATE_SAME_ACCESS)
        send(connection, dict(command='lease', handle=handle))
    finally:
        _winapi.CloseHandle(target)


def _receive_lease(connection):
    if os.name != 'nt':
        from multiprocessing.reduction import recv_handle
        return recv_handle(connection)
    import _winapi
    import msvcrt
    message = receive(connection, 10.)
    handle = message.get('handle')
    if message.get('command') != 'lease' or type(handle) is not int or handle <= 0:
        raise ValueError('Invalid resident runtime lease transfer')
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
    except BaseException:
        _winapi.CloseHandle(handle)
        raise


def alive(pid, created):
    import psutil
    try:
        process = psutil.Process(pid)
        return process.create_time() == created and process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    except (psutil.Error, ValueError):
        return False


def forget_sessions(folder, keep=SESSIONS_KEPT):
    """Remove what engine sessions long over left (an address, a log), all but the `keep` newest. One whose program or
    engine still runs stays, and so does a folder holding a folder or a link: no session makes those."""
    def running(path, pid, created):
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
            return alive(value[pid], value[created])
        except (OSError, ValueError, KeyError, TypeError):
            return False
    try:
        found = sorted((one.stat(follow_symlinks=False).st_mtime, one.path) for one in os.scandir(folder)
                       if SESSION_NAME.fullmatch(one.name) and one.is_dir(follow_symlinks=False))
    except OSError:
        return
    for _, path in found[:max(0, len(found) - keep)]:
        path = Path(path)
        if running(path/'endpoint.json', 'owner_pid', 'owner_created') or running(path/'ready.json', 'pid', 'created'):
            continue
        try:
            files = list(os.scandir(path))
            if any(one.is_symlink() or one.is_dir(follow_symlinks=False) for one in files):
                continue
            for one in files:
                os.unlink(one.path)
            path.rmdir()
        except OSError:
            continue


def connect(path):
    from multiprocessing.connection import Client
    record = json.loads(Path(path).read_text(encoding='utf-8'))
    ready = json.loads(Path(path).with_name('ready.json').read_text(encoding='utf-8'))
    if not alive(ready['pid'], ready['created']):
        raise SessionRestarted('The previous resident worker has stopped; resume in a fresh worker')
    if ready.get('idle') is False:
        raise SessionBusy('Resident engine is executing another request')
    try:
        connection = Client(record['address'], family=record['family'], authkey=bytes.fromhex(record['key']))
        try:
            hello = receive(connection, 5.)
        except BaseException:
            connection.close()
            raise
    except GONE as error:
        # The pipe closes before the process has left: this names the worker that is exiting.
        error.resident_worker = (ready['pid'], ready['created'])
        raise
    if (hello['pid'] != ready['pid'] or hello['created'] != ready['created'] or
            not alive(hello['pid'], hello['created'])):
        connection.close()
        raise RuntimeError('Resident engine process changed')
    return connection, hello


def status(environment=None):
    path = (os.environ if environment is None else environment).get(ENV)
    if not path:
        return None
    try:
        connection, _ = connect(path)
        try:
            send(connection, {'command': 'status'})
            return receive(connection, 5.)
        finally:
            connection.close()
    except (OSError, ValueError, EOFError, TimeoutError, SessionRestarted, SessionBusy):
        return None


def status_meanwhile(environment):
    """Asks the resident worker for its status on a thread of its own: status()'s answer, once called."""
    import threading
    answer = {}
    def ask():
        try:
            answer['state'] = status(environment)
        except Exception as error:      # raised where the answer is taken, as status() would
            answer['error'] = error
    thread = threading.Thread(target=ask, name='freevideo-worker-status', daemon=True)
    thread.start()
    def taken():
        thread.join()
        if 'error' in answer:
            raise answer['error']
        return answer['state']
    return taken


def credit(hardware, environment=None, *, reuse_encoder=False, keep_worker=False, asked=None):
    """Plan whole-worker budgets using only authenticated idle allocations. `asked`: the answer of a status_meanwhile."""
    state = status(environment) if asked is None else asked()
    if not state or not hardware.gpu_uuid or state.get('gpu_uuid') != hardware.gpu_uuid or not state.get('idle'):
        return hardware, None
    gpu = state.get('reclaimable_gpu_bytes')
    ram = state.get('reclaimable_ram_bytes', 0)
    if type(gpu) is not int or gpu < 0 or type(ram) is not int or ram < 0:
        return hardware, None
    # Nominal or explicit user capacities still cap choose(). Active allocations
    # from ComfyUI or unrelated applications are never included in this credit.
    available = min(hardware.ram_total, hardware.ram_available + ram)
    owned_encoding_ram = owned_idle_ram = 0
    memory = state.get('memory') or {}
    if hardware.system == 'Windows':
        # Windows global availability excludes our resident mapped weights.
        # Reuse the worker guard's effective availability, capped by physical
        # RAM and commit headroom. Never add mapped credit to min(RAM, commit)
        # directly: that would manufacture commit capacity.
        keys = ('effective_available_bytes', 'system_physical_available_bytes',
                'system_commit_available_bytes', 'reclaimable_mapped_bytes', 'guard_bytes')
        if all(type(memory.get(k)) is int and memory[k] >= 0 for k in keys):
            # Pinned private storage of an idle model is memory this worker
            # already committed: reusing it charges nothing new and evicting it
            # returns the commit. Commit headroom alone counted it twice, so a
            # repeat was planned with less RAM than the model it already held.
            # Pinned read-only checkpoint maps are file-backed and earn none.
            owned = min(ram, memory['guard_bytes'])
            committed = state.get('reclaimable_commit_bytes', 0)
            committed = min(owned, committed) if type(committed) is int and committed > 0 else 0
            available = min(hardware.ram_total, memory['system_commit_available_bytes'] + committed,
                memory['effective_available_bytes'] + owned,
                memory['system_physical_available_bytes'] + memory['reclaimable_mapped_bytes'] + owned)
            if (reuse_encoder and memory.get('guard_metric') == 'tree private working set'
                    and any(model.get('role') == 'encoder' for model in state.get('models', []))):
                # The encoder is staying in this same worker. Its measured
                # private working set is already charged to both RAM and
                # Commit; a whole-worker budget must not charge it again as
                # newly allocated memory. Replace the pin credit, do not add
                # both. No RSS, mapped section or nonresident commit is added.
                owned_encoding_ram = memory['guard_bytes']
                available = min(hardware.ram_total,
                    memory['effective_available_bytes'] + owned_encoding_ram,
                    memory['system_commit_available_bytes'] + owned_encoding_ram,
                    memory['system_physical_available_bytes'] + memory['reclaimable_mapped_bytes'] + owned_encoding_ram)
        else:
            available = hardware.ram_available  # Unknown commit/mapped accounting earns no RAM credit.
    else:
        # The RAM guard charges the request with this worker's whole working set, the part it held while idle
        # included, and that part is already missing from available RAM: counted twice, a second request in
        # the same session planned about 2.4 GiB less than the first (fewer pinned layers, a streamed decoder)
        # and a session restart gave it back. Credit the idle working set once; pinned model storage that it
        # may contain is not added again.
        own = state.get('idle_working_ram_bytes')
        if type(own) is int and own > ram:
            owned_idle_ram = own
            available = min(hardware.ram_total, hardware.ram_available + own)
    base = state.get('process_rss_bytes')
    if keep_worker and hardware.system == 'Linux' and type(base) is int and base > 0:
        # The emptied worker stays and runs the video itself: the anonymous memory its process holds is the video's own,
        # not new load. A restarted worker would be planned from a reading without it (file pages are free memory already).
        # The idle working set credited above is this same memory: only what the process holds beyond it is added.
        available = min(hardware.ram_total, available + max(0, base - owned_idle_ram))
    state = dict(state, ram_accounting=dict(raw_available_bytes=hardware.ram_available,
        credited_available_bytes=available, pinned_model_bytes=ram,
        reused_encoder_working_bytes=owned_encoding_ram, idle_working_bytes=owned_idle_ram,
        scope=('Windows whole-worker encoding allowance: effective physical/commit headroom plus '
               'already resident private working set, counted once; no new system capacity'
               if owned_encoding_ram else
               'Windows worker effective physical availability bounded by commit; Linux available RAM plus owned pins')))
    if keep_worker and hardware.system == 'Linux':
        # What the stayed process still has allocated is not returned as an exit would return it; only its cached,
        # unallocated reserve is room. Without the figure nothing of the reserve is counted. Its CUDA context stays
        # too, so the plan gets no more card than the process can still allocate.
        allocated = state.get('allocated_gpu_bytes')
        gpu = max(0, gpu - allocated) if type(allocated) is int and allocated >= 0 else 0
    gpu_available = min(hardware.vram_total, hardware.vram_free + gpu)
    capacity = state.get('gpu_capacity')
    if hardware.system == 'Windows' and isinstance(capacity, dict):
        limit = capacity.get('allocator_limit_bytes')
        if type(limit) is int and 0 <= limit <= hardware.vram_total:
            gpu_available = min(gpu_available, limit)
    return replace(hardware, vram_free=gpu_available,
                   ram_available=available), state


def _exit_handle(pid):
    """Windows tells the exit code of a process that has gone only to a handle opened while it ran."""
    if os.name != 'nt':
        return None
    import _winapi
    try:
        return subprocess.Handle(_winapi.OpenProcess(0x101000, False, pid))  # SYNCHRONIZE, PROCESS_QUERY_LIMITED_INFORMATION
    except OSError:
        return None


class RemoteProcess:
    """Popen-shaped active request; pid is the measured GPU worker, not an RPC shim."""
    exit_handle = None

    def __init__(self, endpoint, command, environment, descriptor, log, *, required_capabilities=(), operation='run'):
        import psutil
        if operation not in ('run', 'release', 'trim'):
            raise ValueError('Invalid resident operation')
        try:
            self.connection, hello = connect(endpoint)
        except GONE as error:
            worker = getattr(error, 'resident_worker', None)
            if worker is None:
                raise
            if not _exited(*worker):
                if not isinstance(error, (FileNotFoundError, ConnectionRefusedError)):
                    raise           # it is there, and something else is wrong between us
                raise _still_running('it no longer accepts requests: %s' % error) from error
            raise SessionRestarted('The previous resident worker has stopped; resume in a fresh worker') from error
        self.pid, self.created = hello['pid'], hello['created']
        self.exit_handle = _exit_handle(self.pid)
        self.returncode = None
        self.settled = False
        self.args = command
        if not set(required_capabilities).issubset(hello.get('capabilities', [])):
            # A previous worker must not interpret a weights-only request as
            # ordinary prompt encoding. Complete a read-only exchange and keep
            # it idle, without transferring a lease or beginning CUDA work.
            try:
                send(self.connection, {'command': 'status'})
                receive(self.connection, 5.)
            finally:
                self.connection.close()
            raise MissingCapability('Resident worker does not support the requested idle preparation; restart the app')
        selected = environment.get('PYTORCH_ALLOC_CONF', environment.get('PYTORCH_CUDA_ALLOC_CONF', ''))
        if hello.get('allocator_config') is not None and hello['allocator_config'] != selected:
            self.kill()
            exited = _exited(self.pid, self.created)
            self.connection.close()
            if not exited:
                raise _still_running('its memory settings differ from this request')
            raise SessionRestarted('Allocator settings changed; cleared idle cache and started a fresh worker')
        try:
            send(self.connection, dict(command=operation, argv=list(command), environment=dict(environment),
                log=str(Path(log).resolve()), owner_pid=os.getpid(), owner_created=psutil.Process().create_time()))
            _send_lease(self.connection, descriptor, self.pid)
            try:
                accepted = receive(self.connection, 10.)
            except (EOFError, OSError) as error:
                raise RuntimeError('Resident worker disconnected during runtime lease handoff; see ' +
                    str(Path(endpoint).with_name('session.log'))) from error
            if accepted.get('status') != 'accepted':
                raise RuntimeError('Resident worker rejected request during ' +
                    str(accepted.get('phase', 'handoff')) + ': ' + str(accepted.get('error')))
        except BaseException as error:
            # A failed handoff must not leave a worker waiting for a descriptor,
            # or executing work which the controller cannot monitor/cancel.
            try:
                self.stop_request(grace=.25)
                error.worker_stopped = True
            except BaseException as cleanup:
                error.worker_stop_confirmed = False
                error.worker_stop_error = repr(cleanup)
            self.connection.close()
            raise

    def _lost(self):
        """The exit code of a worker that went without an answer: the status Windows ended it with, or its abort (3).
        Every other code would be read as the request's own result, so it stays -1, as where no code is known."""
        handle, self.exit_handle = self.exit_handle, None
        if handle is None:
            return -1
        import _winapi
        try:
            if _winapi.WaitForSingleObject(handle, 5000) != 0:   # the pipe closes a moment before the process has gone
                return -1
            code = _winapi.GetExitCodeProcess(handle)
        except OSError:
            return -1
        return code if code == 3 or code > 0x7FFFFFFF else -1

    def poll(self):
        if self.returncode is not None:
            return self.returncode
        try:
            if self.connection.poll(0):
                result = receive(self.connection)
                self.returncode = int(result['returncode'])
                self.settled = True
                self.exit_handle = None
                self.connection.close()
            elif not alive(self.pid, self.created):
                self.returncode = self._lost()
                self.connection.close()
        except (EOFError, OSError):
            self.returncode = self._lost()
            self.connection.close()
        return self.returncode

    def wait(self, timeout=None):
        started = time.monotonic()
        while self.poll() is None:
            if timeout is not None and time.monotonic() - started >= timeout:
                raise subprocess.TimeoutExpired(self.args, timeout)
            time.sleep(.025)
        return self.returncode

    def send_signal(self, value):
        if alive(self.pid, self.created):
            try:
                os.kill(self.pid, value)
            except (PermissionError, ProcessLookupError):
                # Windows answers "access denied" for a process that is already
                # ending, which is what a worker does after it reports a CUDA
                # error. Whether it is gone is decided by watching it in
                # stop_request, never by what this call said.
                pass

    def kill(self):
        import psutil
        try:
            if alive(self.pid, self.created):
                process = psutil.Process(self.pid)
                for child in reversed(process.children(recursive=True)):
                    try:
                        child.kill()
                    except psutil.Error:
                        pass
                process.kill()
        except psutil.Error:
            # Same race as send_signal: a process that is ending refuses the
            # kill. The caller still waits for it to disappear.
            pass

    def terminate(self):
        self.send_signal(signal.SIGTERM)

    def stop_request(self, grace=10):
        self.poll()
        if self.settled:
            return
        self.terminate()
        deadline = time.monotonic()+grace
        while alive(self.pid, self.created) and time.monotonic() < deadline:
            time.sleep(.025)
        if alive(self.pid, self.created):
            self.kill()
            _exited(self.pid, self.created)
        if alive(self.pid, self.created):
            raise subprocess.TimeoutExpired(self.args, grace+EXIT_WAIT)
        _given_back(self.pid, self.created)
        self.poll()
        self.connection.close()


def release_idle_cache(environment, descriptor, keep=(), trim=False):
    """Release only our authenticated idle process, under the runtime lease.

    With ``keep`` (model roles such as ``'encoder'``) the process stays and gives back every other
    cached model, so a picture request can take the card's memory without losing the text encoder. With ``trim``
    alone the process stays and gives back every cached model.

    Used once when cached models prevent admitting the next stage. Exiting the
    process releases encoder mappings, CUDA allocations and WDDM commit together.
    Conditioning already saved on disk is unaffected; no generation is repeated.
    """
    endpoint = environment[ENV]
    log = Path(endpoint).with_name('release-%d.log' % time.time_ns())
    if keep or trim:
        keep = sorted(set(keep))
        try:
            worker = RemoteProcess(endpoint, ['trim-idle-cache', '--keep', *keep], environment,
                descriptor, log, required_capabilities=('idle-cache-trim',), operation='trim')
        except RuntimeError as error:
            if not getattr(error, 'worker_stopped', False):
                raise
            raise SessionRestarted('The idle worker was stopped after: %s' % error) from error
        try:
            code = worker.wait(timeout=30.)
            if code:
                # A trim only fails by losing the worker.
                if not worker.settled:
                    _stop_idle(worker, 'trim ended with exit %s' % code)
                    raise SessionRestarted('The idle worker stopped while trimming its cache')
                raise RuntimeError('Idle cache trim failed with exit %s' % code)
            return dict(released=False, kept=keep, pid=worker.pid)
        except (SessionRestarted, WorkerStillRunning):
            raise
        except BaseException as error:
            if not worker.settled:
                _stop_idle(worker, error)
            raise
        finally:
            worker.connection.close()
    worker = RemoteProcess(endpoint, ['release-idle-cache'], environment, descriptor, log,
        required_capabilities=('idle-cache-release',), operation='release')
    try:
        code = worker.wait(timeout=5.)
        if code:
            raise RuntimeError('Idle cache release failed with exit %s' % code)
        if not _exited(worker.pid, worker.created, 5.):
            worker.kill()
            if not _exited(worker.pid, worker.created):
                raise _still_running('it was asked to release its memory')
        return dict(released=True, pid=worker.pid, reason='Release idle models before replanning; saved conditioning retained')
    except WorkerStillRunning:
        raise
    except BaseException as error:
        # The release was accepted under our lease. Do not leave a half-stopped
        # process or assume its memory is available after an IPC timeout.
        if alive(worker.pid, worker.created):
            if worker.settled:
                worker.kill()
            else:
                _stop_idle(worker, error)
        raise
    finally:
        worker.connection.close()


def _stop_idle(worker, why):
    """Stop a worker whose release or trim went wrong; one that stays is the error to report."""
    try:
        worker.stop_request(grace=1.)
    except subprocess.TimeoutExpired as error:
        raise _still_running(why) from error


class SessionOwner:
    """One persistent worker owned by the interactive ComfyUI process."""
    def __init__(self):
        self.process = None
        self.endpoint = None
        self.identity = None
        self.active = False
        self.prewarm = None
        self.gpu = self.baseline = self.own = self.foreign = None
        self.others = {}  # The other programs on the card when the hold began: {pid: bytes or None}.
        self.ahead = True  # whether what the worker holds was loaded by a warm-up, not left by a video
        self.mutex = threading.RLock()
        self.generation = 0
        self.idle_since = None
        self.decisions = []
        # (worker pid, last eviction number) already recorded from the worker's status.
        self.evictions_seen = (None, 0)
        self.preloads_seen = (None, 0)
        atexit.register(self.close)

    def record(self, **row):
        row.setdefault('at', time.time())
        # Who took the card goes to this machine's monitor only: the decisions reach the request's files, and those
        # go into the diagnostic report and the feedback bundle, so they keep only each program's card bytes.
        others = row.pop('other_programs', None)
        if others is not None:
            row['other_programs_gpu_bytes'] = [other.get('gpu_bytes') for other in others]
        with self.mutex:
            self.decisions = (self.decisions + [row])[-RELEASE_LOG:]
        if row.get('action') in ('released', 'trimmed'):
            from . import server_mode
            server_mode.released('video', row if others is None else dict(row, other_programs=others))
        return row

    def note_evictions(self, answer):
        """Record the models the worker gave back by itself (inside a request, to make room for a stage) from a
        status ``answer``, as trims: without this only the worker knew the card had been emptied."""
        rows = answer.get('evictions') if isinstance(answer, dict) else None
        if not isinstance(rows, list):
            return []
        with self.mutex:
            pid = self.process.pid if self.process is not None else None
            seen = self.evictions_seen[1] if self.evictions_seen[0] == pid else 0
            new = [row for row in rows if isinstance(row, dict) and type(row.get('seq')) is int and row['seq'] > seen]
            if new:
                self.evictions_seen = (pid, max(row['seq'] for row in new))
        for row in new:
            text = str(row.get('reason') or '')
            self.record(action='trimmed', reason='host_memory_low' if 'host' in text.lower() else 'worker_made_room',
                        role=str(row.get('role')), detail=text[:200], pid=pid,
                        released_gpu_bytes=row.get('released_gpu_bytes'),
                        **({'at': row['at']} if isinstance(row.get('at'), (int, float)) else {}))
        self.note_preloads(answer, pid)
        return new

    def note_preloads(self, answer, pid):
        """Log what each preloaded video model became (engine_preload): used by the next video, not used because it
        asked for other settings, or released before any video."""
        rows = answer.get('preloads')
        if not isinstance(rows, list):
            return []
        with self.mutex:
            seen = self.preloads_seen[1] if self.preloads_seen[0] == pid else 0
            new = [row for row in rows if isinstance(row, dict) and type(row.get('seq')) is int and row['seq'] > seen]
            if new:
                self.preloads_seen = (pid, max(row['seq'] for row in new))
        for row in new:
            outcome = row.get('outcome')
            if outcome == 'hit':
                logging.info('[FreeVideo] Preloaded video model: hit, the video used it (loaded %.0f s before)',
                             float(row.get('waited_seconds') or 0))
            elif outcome == 'miss':
                logging.info('[FreeVideo] Preloaded video model: miss, the video asked for other settings (%s)',
                             ', '.join(str(name) for name in row.get('differs') or []) or 'unknown')
            else:
                logging.info('[FreeVideo] Preloaded video model released before any video: %s',
                             str(row.get('reason') or '')[:200])
        return new

    def peek_decisions(self):
        """The keep or release decisions since the previous request, read without taking them and without the lock: the
        list is only ever replaced whole, never changed in place, so this sees one whole list even while start() holds
        the lock for the seconds a worker takes to start (a request's first progress message reads it)."""
        return list(self.decisions)

    def take_decisions(self):
        """Keep or release decisions since the previous request, for its report."""
        with self.mutex:
            rows, self.decisions = self.decisions, []
        return rows

    def finished(self, *, next_part=None, agent=False, gpu=None, warm=False, decisions=None, ahead=False):
        """Release the idle worker now, or keep it for the next request.

        A successful request (warm) keeps its settled caches above HOST_FLOOR while the card's use can be read, so
        another program's growth is seen; a next part on its way keeps it for a short hold. Anything else
        gives the memory back now. ``ahead``: a warm-up loaded them, no video was made (ahead_pressure); None: a
        warm-up that found the video model there, so what a video left goes on as such.
        """
        with self.mutex:
            if self.active or self.process is None or self.process.poll() is not None:
                return None
            hold = min(HOLD_SECONDS, AGENT_HOLD_SECONDS) if agent else HOLD_SECONDS
            if not next_part and warm and gpu_used(gpu) is not None:
                hold, next_part = KEEP_IDLE_SECONDS, 'warm'
            else:
                warm = False
            if not next_part or (hold is not None and hold <= 0):
                return self.release('finished' if not next_part else 'no_hold')
            # The worker settles individual caches against its live RAM budget, and the next request takes back only
            # what it needs: a small host alone is no reason to discard everything it kept.
            reason = pressure(gpu, None)
            if reason:
                return self.release(reason)
            if ahead is not None:
                self.ahead = ahead
            self.generation += 1
            self.idle_since = time.monotonic()
            baseline = gpu_used(gpu)
            if warm and baseline is None:
                return self.release('gpu_unreadable')
            self.gpu, self.baseline = gpu, baseline
            self.own = gpu_own(gpu) if warm else None
            self.others = card_others(gpu) if warm else {}
            # A server counts only programs outside it: the picture worker beside the video models is its own.
            from . import server_mode
            self.foreign = (baseline - self.own if warm and server_mode.coresident() and self.own is not None
                            and baseline is not None else None)
            threading.Thread(target=self._watch, args=(self.generation, self.idle_since, hold, gpu, self.ahead),
                             name='freevideo-resident-hold', daemon=True).start()
            return self.record(action='kept', reason=next_part, seconds=hold, pid=self.process.pid,
                               **(held_summary(decisions) if decisions else {}))

    def preloading(self):
        return self.prewarm is not None and self.prewarm.thread is not None and self.prewarm.thread.is_alive()

    def warm_encoder(self, output, python, environment, *, busy=None, notify=None):
        """Place the encoder on the card while the kept worker idles, under the worker's own lease.

        Only the models the worker can hold beside what it keeps are placed (it
        sizes that from live free memory), and any new request, queued prompt or
        memory pressure stops it first.
        """
        with self.mutex:
            if (self.process is None or self.process.poll() is not None or self.active or
                    environment.get('FREEVIDEO_ENCODER_PREWARM', 'auto').lower() in ('0', 'off', 'false')):
                return False
            self.stop_prewarm()
            if self.process is None:
                return False
            from .idle_encoder import IdleEncoder
            self.prewarm = IdleEncoder()
            return self.prewarm.schedule(self.endpoint, output, python, environment, busy=busy, notify=notify)

    def release_idle(self, reason='requested'):
        """Give the card and host memory back on a caller's request; never touches a running request."""
        with self.mutex:
            if self.active:
                return dict(released=False, reason='busy')
            if self.process is None or self.process.poll() is not None:
                return dict(released=False, reason='nothing_held')
            row = self.release(reason)
        return dict(released=True, reason=reason, **{k: v for k, v in (row or {}).items()
                                                      if k in ('idle_seconds', 'worker_rss_bytes')})

    def placed_bytes(self):
        """Card bytes the last idle preload accounts for: its reported growth, else its budget, plus the context."""
        try:
            report = json.loads(Path(self.prewarm.report).read_text(encoding='utf-8'))
            before, after = report.get('gpu_bytes_before'), report.get('gpu_bytes_after')
            if type(before) is int and type(after) is int:
                known = max(0, after - before)
            else:
                known = max(0, int(report.get('gpu_budget_bytes') or 0))
        except (AttributeError, OSError, TypeError, ValueError):
            known = 0
        return known + PRELOAD_CONTEXT_BYTES

    def _watch(self, generation, since, hold, gpu, ahead=False):
        placing = False
        read_at = time.monotonic()
        while True:
            time.sleep(.5)
            if time.monotonic() - read_at >= STATUS_SECONDS and not self.preloading():
                read_at = time.monotonic()
                with self.mutex:
                    endpoint = self.endpoint if not self.active else None
                if endpoint:
                    try:
                        self.note_evictions(status({ENV: str(endpoint)}))
                    except Exception:
                        logging.warning('[FreeVideo] Reading what the video worker gave back failed', exc_info=True)
            # Our own idle preload grows the card; only another program's growth counts,
            # so the reference is read again once placement has ended.
            unreadable = False
            if self.preloading():
                placing = True
            elif placing:
                placing = False
                used = gpu_used(gpu)
                own = gpu_own(gpu)
                if used is None:
                    unreadable = True  # Same as at the start of the hold: never keep without a reading.
                elif own is not None and self.own is not None and self.baseline is not None:
                    # Only the part this tree added moves the reference; another program's share stays visible.
                    self.baseline += max(0, own - self.own)
                    self.own = own
                elif self.baseline is not None:
                    # No per-process bytes (WDDM): only what the preload reports it placed, plus its
                    # context, moves the reference; the rest of the growth is another program's.
                    self.baseline += min(max(0, used - self.baseline), self.placed_bytes())
                else:
                    self.baseline = used
            reason = ('gpu_unreadable' if unreadable else
                      'idle' if hold is not None and time.monotonic() - since >= hold
                      else server_pressure(gpu, self.foreign) if self.foreign is not None
                      else pressure(gpu, None if placing else self.baseline)
                      or (ahead_pressure(gpu, self.baseline) if ahead and not placing else None))
            # Who needs the card, read before taking the lock: the release record names them.
            detail = dict(other_programs=other_programs(gpu, self.others)) if reason == 'other_program_gpu' else {}
            with self.mutex:
                if generation != self.generation or self.active or self.process is None:
                    return
                if self.process.poll() is not None:
                    return  # The image or prompt model released it and recorded why.
                if reason:
                    self.release(reason, **detail)
                    return

    def release(self, reason, **detail):
        with self.mutex:
            if self.process is None or self.process.poll() is not None:
                self.close()
                return None
            row = dict(action='released', reason=reason, pid=self.process.pid,
                       idle_seconds=None if self.idle_since is None else round(time.monotonic() - self.idle_since, 1),
                       **worker_memory(self.process.pid), **detail)
            self.generation += 1
            self.idle_since = None
            self.close()
            return self.record(**row)

    def start(self, root, source, python, environment, busy=False, stop=None):
        """``stop``, an Event: set while the worker is still starting, the start ends at once (StartStopped), so a
        speculative start never keeps a video or a picture waiting for it."""
        with self.mutex:
            self.generation += 1
            self.idle_since = None
            endpoint = self._start(root, source, python, environment, stop)
            # Marked under the same lock, so a release cannot land between starting and using the worker.
            if busy:
                self.active = True
            return endpoint

    def _start(self, root, source, python, environment, stop=None):
        import hashlib
        import psutil
        from .triton_compat import COMPILER_ENVIRONMENT_KEYS, environment as compiler_environment
        environment = compiler_environment(root, environment)
        self.stop_prewarm()
        source = Path(source).resolve()
        signature = hashlib.sha256()
        for file in sorted((source/'freevideo_engine').glob('*.py')):
            signature.update(file.name.encode())
            signature.update(file.read_bytes())
        compiler = tuple(environment.get(key) for key in COMPILER_ENVIRONMENT_KEYS)
        identity = (str(source), str(python), signature.hexdigest(), environment.get('CUDA_VISIBLE_DEVICES'), compiler)
        if (self.process is not None and self.process.poll() is None and self.identity == identity
                and not self.worker_gone()):
            return str(self.endpoint)
        self.close()
        self.ahead = True
        directory = Path(root)/'sessions'/('interactive-' + secrets.token_hex(8))
        forget_sessions(directory.parent)
        directory.mkdir(parents=True, mode=0o700)
        self.endpoint = directory/'endpoint.json'
        family = 'AF_PIPE' if os.name == 'nt' else 'AF_UNIX'
        address = (r'\\.\pipe\FreeVideo-' + secrets.token_hex(16) if os.name == 'nt'
                   else str(directory/'worker.sock'))
        # Unix-domain paths have a short OS limit; use a private short directory.
        if os.name != 'nt' and len(address.encode()) >= 100:
            import tempfile
            socket_directory = Path(tempfile.mkdtemp(prefix='freevideo-session-'))
            address = str(socket_directory/'worker.sock')
        save(self.endpoint, dict(address=address, family=family, key=secrets.token_hex(32),
            owner_pid=os.getpid(), owner_created=psutil.Process().create_time(), source_sha256=identity[2]))
        if os.name != 'nt':
            self.endpoint.chmod(0o600)
        env = dict(environment, PYTHONPATH=str(source), PYTHONUNBUFFERED='1')
        env.pop(ENV, None)
        env.pop('FREEVIDEO_RUNTIME_LOCK_FD', None)
        env.pop(processes.HANDLE_ENV, None)
        if stop is not None and stop.is_set():      # asked while the files above were read: no process is made only to be ended
            with contextlib.suppress(OSError):
                self.endpoint.unlink()
                directory.rmdir()
            raise StartStopped('Resident worker start stopped for another request')
        with (directory/'session.log').open('wb') as log:
            self.process = processes.popen([str(python), '-B', '-m', 'freevideo_engine.resident_worker',
                '--endpoint', str(self.endpoint)], env=env, cwd=source, stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True, supervise=True)
        self.identity = identity
        # A cold disk or a virus scanner can hold up the first import; a worker that fails ends, which is seen at once.
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError('Resident worker could not start; see ' + str(directory/'session.log'))
            if (directory/'ready.json').exists():
                return str(self.endpoint)
            if stop is not None and stop.is_set():
                self.close()
                raise StartStopped('Resident worker start stopped for another request')
            time.sleep(.05)
        self.close()
        raise TimeoutError('Resident worker startup timed out')

    def worker_gone(self):
        """The worker has exited although the process that supervises it has not been collected yet."""
        try:
            ready = json.loads(self.endpoint.with_name('ready.json').read_text(encoding='utf-8'))
            return not alive(ready['pid'], ready['created'])
        except (OSError, ValueError, KeyError):
            return False

    def stop_prewarm(self):
        receipt = {}
        if self.prewarm is not None:
            stopped = self.prewarm.stop()
            from .encoder_diagnostics import prewarm_receipt
            receipt = prewarm_receipt(self.prewarm.report, gpu=True)
            receipt['worker_released'] = False
            self.prewarm = None
            # An interrupted native loader can be stuck in IO. Never grant
            # memory credit or start another request until it yielded/exited.
            if self.process is not None and self.process.poll() is None:
                try:
                    ready = json.loads(self.endpoint.with_name('ready.json').read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    ready = {}
                if not stopped or ready.get('idle') is not True:
                    self._end(1.)
                    receipt['worker_released'] = True
        return receipt

    def close(self):
        self.stop_prewarm()
        if self.process is not None:
            self._end(2)

    def _end(self, grace):
        """A worker that has not said it is ready has taken no request: nothing of it is waited for."""
        processes.stop(self.process, grace=grace, at_work=self.endpoint.with_name('ready.json').exists() if self.endpoint else None)
        self.process = None


def held_summary(decisions):
    """Roles the worker still holds after a request and why others were given back (fields for the kept event)."""
    held, evicted = {}, []
    for row in decisions if isinstance(decisions, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get('role'), str):
            continue
        if row.get('action') in ('admit', 'park', 'reuse', 'unpark'):
            held[row['role']] = True
        elif row.get('action') == 'evict':
            held.pop(row['role'], None)
            evicted.append({'role': row['role'], 'reason': str(row.get('reason') or '')[:120]})
    return {'held': sorted(held), 'evicted': evicted}


def gpu_memory(gpu):
    """(used, total) bytes of the whole device, other programs included; None when unreadable."""
    try:
        from .background_room import Gpu
        device = Gpu(gpu)
        try:
            return device.memory() or None
        finally:
            device.close()
    except (OSError, RuntimeError, AttributeError, ValueError, ImportError):
        return None


def gpu_used(gpu):
    memory = gpu_memory(gpu)
    return memory[0] if memory else None


def roomy(gpu):
    """Whether the card has plenty free beside everything on it now."""
    memory = gpu_memory(gpu)
    if not memory or len(memory) < 2 or not memory[1]:
        return False
    used, total = memory
    return total - used >= max(ROOMY_CARD_BYTES, total * ROOMY_CARD_SHARE)


def gpu_own(gpu):
    """Card bytes held by this process tree (the kept worker and its leases), or None if not listed."""
    try:
        from .background_room import Gpu, family
        device = Gpu(gpu)
        try:
            rows = device.processes()
        finally:
            device.close()
        if rows is None or any(size is None for size in rows.values()):
            return None
        pids = family(os.getpid())
        return sum(size for pid, size in rows.items() if pid in pids)
    except (OSError, RuntimeError, AttributeError, ValueError, ImportError):
        return None


def card_others(gpu):
    """{pid: bytes or None} of the card's processes outside this process tree; {} when the driver cannot list them."""
    try:
        from .background_room import Gpu, family
        device = Gpu(gpu)
        try:
            rows = device.processes()
        finally:
            device.close()
        ours = family(os.getpid())
        return {pid: size for pid, size in (rows or {}).items() if pid not in ours}
    except (OSError, RuntimeError, AttributeError, ValueError, ImportError):
        return {}


def other_programs(gpu, before, limit=OTHER_PROGRAMS_NAMED):
    """The programs that came onto the card, or grew on it, since ``before`` ({pid: bytes or None}), most growth
    first: [{'pid', 'name', 'gpu_bytes'}]. Where the driver gives no per-process bytes (WDDM) every newcomer is
    listed with ``gpu_bytes`` None. The names reach only this machine's monitor (SessionOwner.record)."""
    rows = []
    for pid, size in card_others(gpu).items():
        grown = None if size is None else size - (before.get(pid) or 0)
        if pid not in before or (grown or 0) > 0:
            rows.append((grown, pid, size))
    rows.sort(key=lambda row: -(row[0] or 0))
    return [dict(pid=pid, name=process_name(pid), gpu_bytes=size) for grown, pid, size in rows[:limit]]


def process_name(pid):
    try:
        import psutil
        return psutil.Process(pid).name()[:80] or None
    except Exception:
        return None


def host_margin():
    """The host memory a kept idle worker leaves free: HOST_MARGIN_FRACTION of the cgroup limit, or of the machine's
    memory without one, and at least HOST_FLOOR."""
    limit = None
    try:
        from .hardware import cgroup_memory
        limit = cgroup_memory().get('limit_bytes')
    except (OSError, RuntimeError, ValueError, ImportError):
        pass
    if type(limit) is not int or limit <= 0:
        try:
            from .system import system_memory
            limit = system_memory().get('total_bytes')
        except (OSError, RuntimeError, ValueError, ImportError, KeyError):
            limit = None
    if type(limit) is not int or limit <= 0:
        return HOST_FLOOR
    return max(HOST_FLOOR, int(limit * HOST_MARGIN_FRACTION))


def pressure(gpu, baseline):
    """Why a kept idle worker should go now, or None."""
    try:
        from .background_room import available_memory
        if available_memory() < host_margin():
            return 'host_memory_low'
    except (OSError, RuntimeError, AttributeError, ValueError, ImportError):
        pass
    if baseline is not None:
        # The idle worker does not allocate, so growth on the card is another program's.
        used = gpu_used(gpu)
        if used is None:
            return 'gpu_unreadable'
        if used - baseline >= OTHER_GPU_GROWTH and not roomy(gpu):
            return 'other_program_gpu'
    return None


def ahead_pressure(gpu, baseline):
    """Why models a warm-up loaded should go on Windows before any video was asked for, or None.

    Windows moves another program's memory out of a full card, a browser's too, so the card's use stops growing there and
    ``pressure`` never sees OTHER_GPU_GROWTH: here half of what was free when the hold began is enough, and a card with
    next to nothing free gives them back at once. Models kept after a video stay as before."""
    from .system import windows
    memory = gpu_memory(gpu) if windows() else None
    if not memory or len(memory) < 2 or not memory[1]:
        return None
    used, total = memory
    grown = baseline is not None and used - baseline >= max(1, min(OTHER_GPU_GROWTH, (total - baseline) // 2))
    return 'other_program_gpu' if total - used < AHEAD_CARD_FREE or grown and not roomy(gpu) else None


def server_pressure(gpu, foreign):
    """Why a kept worker of a server should go now, or None: as ``pressure``, but card growth counts only for
    programs outside this server's process tree (the picture worker loading beside the video models is inside it)."""
    reason = pressure(gpu, None)
    if reason:
        return reason
    used, own = gpu_used(gpu), gpu_own(gpu)
    if used is None or own is None:
        return 'gpu_unreadable'
    return 'other_program_gpu' if used - own - foreign >= OTHER_GPU_GROWTH and not roomy(gpu) else None


def worker_memory(pid):
    """Host memory the release returns, from the worker tree."""
    try:
        import psutil
        from .background_room import family
        rss = private = 0
        for member in family(pid):
            info = psutil.Process(member).memory_info()
            rss += info.rss
            private += getattr(info, 'private', 0) or getattr(info, 'rss', 0) - getattr(info, 'shared', 0)
        return dict(worker_rss_bytes=rss, worker_private_bytes=private)
    except Exception:
        return {}


OWNER = SessionOwner()


def serve(endpoint, runner, snapshot, trim=None):
    """Shared transport with a CPU-injectable runner for lifecycle tests. `runner.after`, if it has one, is what a request
    leaves to do: the controller has its answer and does not wait, the next request does. `snapshot.greeting`, if it has
    one, gives the allocator_config and capabilities of a snapshot alone."""
    from multiprocessing.connection import Listener
    import psutil
    record = json.loads(Path(endpoint).read_text(encoding='utf-8'))
    hello = dict(pid=os.getpid(), created=psutil.Process().create_time())
    done = threading.Event()
    def owner_watch():
        while not done.wait(.5):
            if not alive(record['owner_pid'], record['owner_created']):
                os._exit(72)  # Owner crash must not leave a hidden CUDA worker.
    threading.Thread(target=owner_watch, daemon=True).start()
    try:
        with Listener(record['address'], family=record['family'], authkey=bytes.fromhex(record['key'])) as listener:
            ready_path = Path(endpoint).with_name('ready.json')
            save(ready_path, dict(hello, idle=True))
            while True:
                with listener.accept() as connection:
                    # Every controller that connects is greeted; what memory this process holds takes a tenth of a second or
                    # more to read with a model in it, and is read only for the one that asks (`status`).
                    state = getattr(snapshot, 'greeting', snapshot)()
                    send(connection, dict(hello, allocator_config=state.get('allocator_config'),
                                          capabilities=list(state.get('capabilities', []))+['idle-cache-release']+(['idle-cache-trim'] if trim else [])))
                    request = receive(connection, 10.)
                    if request.get('command') == 'status':
                        send(connection, dict(snapshot(), idle=True))
                        continue
                    if request.get('command') not in ('run', 'release', 'trim'):
                        raise ValueError('Unknown resident worker command')
                    save(ready_path, dict(hello, idle=False))
                    descriptor = None
                    accepted = False
                    phase = 'runtime lease transfer'
                    stopped = threading.Event()
                    def request_watch():
                        while not stopped.wait(.25):
                            if not alive(request['owner_pid'], request['owner_created']):
                                os._exit(73)  # Preserve the unsettled attempt/lease evidence.
                    watcher = threading.Thread(target=request_watch, daemon=True)
                    previous = dict(os.environ)
                    try:
                        descriptor = _receive_lease(connection)
                        phase = 'runtime lease validation'
                        environment = execution_environment(request['environment'])
                        os.environ.clear()
                        os.environ.update(environment)
                        from .triton_compat import own_temporary_environment
                        own_temporary_environment()
                        os.environ.pop(processes.HANDLE_ENV, None)
                        os.environ['FREEVIDEO_RUNTIME_LOCK_FD'] = str(descriptor)
                        from .locking import runtime_lock
                        with runtime_lock():
                            send(connection, {'status': 'accepted'})
                            accepted = True
                            watcher.start()
                            code = runner(request) if request['command'] == 'run' else trim(request) if request['command'] == 'trim' else 0
                    except BaseException as error:
                        if not accepted:
                            failure = dict(status='rejected', phase=phase,
                                           error=type(error).__name__ + ': ' + str(error))
                            # Send the cause before closing the pipe. No argv,
                            # environment, IPC key or model data is logged.
                            try:
                                with Path(request['log']).open('a', encoding='utf-8') as log:
                                    log.write(json.dumps(failure, ensure_ascii=False) + '\n')
                            except OSError:
                                pass
                            try:
                                send(connection, failure)
                            except (EOFError, OSError):
                                pass
                        raise
                    finally:
                        stopped.set()
                        if watcher.is_alive():
                            watcher.join(timeout=1)
                        if descriptor is not None:
                            os.close(descriptor)
                        os.environ.clear()
                        os.environ.update(previous)
                    save(ready_path, dict(hello, idle=request['command'] != 'release'))
                    send(connection, {'returncode': code})
                    if request['command'] == 'release':
                        return
                after = getattr(runner, 'after', None)
                if after is not None:
                    after()
    finally:
        done.set()


# Read by the page's own process (video warm-up, the image service), which has no torch: so it lives here, not in
# image_gen/h3_pipeline (which imports torch at its top).
def placed_encoder_bytes(endpoint):
    """Card bytes of the text encoder in the resident worker at ``endpoint``; 0 when it holds none there or cannot say."""
    held = status({ENV: endpoint})
    try:
        return sum(int(row.get('gpu_bytes') or 0) for row in held.get('models') or [] if row.get('role') == 'encoder')
    except (AttributeError, TypeError, ValueError):
        return 0
