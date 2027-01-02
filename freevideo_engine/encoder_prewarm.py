"""Idle, interruptible model file-cache prefetch for interactive sessions.

The native encoder maps its checkpoint, and the video engine maps the
transformer blocks it does not keep on the GPU. Reading them while idle warms
the same OS pages without keeping another Torch process, private model copy or
CUDA context. The OS can reclaim all warmed pages. This is not GPU residency.
"""
from contextlib import contextmanager
import ctypes
import os
from pathlib import Path
import platform
import sys
import threading
import time

from .hardware import cgroup_memory
from .monitoring import save
from .system import system_memory

GiB = 1 << 30
CHUNK = 8 * 1024 * 1024
# One read of the prefetch: what starts meanwhile and needs the same part of the file waits for no more than this, which is last in line.
READ = 1024 * 1024
# The share of the time in which the drive is read from: nobody waits for this, and who uses the computer meanwhile must not feel it.
SHARE = .25


MINIMUM_PARTIAL = 256 * 1024 * 1024


def plan(size, available, *, ram_budget=None, complete=True, partial=False):
    """Choose how much of the files to read. A sequential read of more than the cache holds evicts its own
    earlier pages, so a partial read stops at the memory that is really free instead of exceeding it."""
    reserve = 2 * GiB
    limit = max(0, available - reserve)
    if ram_budget is not None:
        limit = min(limit, max(0, int(ram_budget)))
    whole = bool(complete and size > 0 and size <= limit)
    part = bool(partial and complete and size > limit >= MINIMUM_PARTIAL)
    return dict(enabled=whole or part, partial=part, bytes=size, read_bytes=size if whole else (limit if part else 0),
                memory_allowance_bytes=limit, system_reserve_bytes=reserve,
                scope='Reclaimable OS file cache; no private model copy or GPU allocation',
                reason=('Idle RAM covers the checkpoint plus system headroom' if whole
                        else 'Idle RAM covers the first part of the files, read in the order of use' if part
                        else 'Leave memory for active applications; encoder loads on demand'))


def warm_target(report):
    """What an idle session warms after this saved video: (purpose, files) or None.

    After a preview the likely next request is its upscale, which encodes
    nothing, so warm the files it reads; the encoder's pages would push those
    out of a small OS file cache. After any other video, warm the encoder.
    """
    preview = report.get('preview') or {}
    if preview:
        files = (preview.get('upscale_reads') or {}).get('files')
        return ('upscale', files) if files else None
    encoder = (report.get('encoding') or {}).get('encoder')
    return ('encoder', encoder) if encoder else None


def startup_files(machine):
    """What the first request after an engine start reads first: the text encoder."""
    return [Path(machine['encoder_model_root']) / 'text_encoders' / machine['encoder']]


def found_in_memory(path):
    """Whether the text encoder's next load takes from the file cache what was read into it. Where memory cannot hold the whole
    file, a load on Linux reads the drive around the cache (encoder_upload): reading it ahead would be for nothing."""
    from .encoder_read_ahead import can_keep
    from .encoder_upload import wanted
    try:
        return not wanted() or can_keep(path.stat().st_size)
    except OSError:
        return False


# ioprio_set and ioprio_get have no function in the C library: their numbers by processor.
IOPRIO = dict(x86_64=(251, 252), aarch64=(30, 31))


def available_memory():
    memory = system_memory()
    group = cgroup_memory()
    available = memory['available_bytes']
    if group.get('available_bytes') is not None:
        # Use actual remaining cgroup capacity, not host RAM or an assumption
        # that the kernel will reclaim other applications' pages in time.
        available = min(available, group['available_bytes'])
    return available, group.get('complete', True)


@contextmanager
def last_in_line(stream):
    """The reads of this file by this thread wait for every other program's; alone on the disk they are as fast as before.

    Only the reads, never the processor: this thread runs inside the page service, and one that holds the interpreter's
    lock while it waits for a busy processor would hold up the page. That is why Windows' background mode, which lowers
    both, is not used. A system or a disk driver without such an order reads as before. Gives whether the system took it."""
    before, taken = None, False
    try:
        if sys.platform == 'win32':
            import msvcrt
            hint = ctypes.c_longlong(0)  # FILE_IO_PRIORITY_HINT_INFO, aligned on 8 bytes: IoPriorityHintVeryLow
            kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel32.SetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
            taken = bool(kernel32.SetFileInformationByHandle(msvcrt.get_osfhandle(stream.fileno()), 12, ctypes.byref(hint), 4))
        elif sys.platform.startswith('linux') and platform.machine() in IOPRIO:
            call, (setter, getter) = ctypes.CDLL(None, use_errno=True).syscall, IOPRIO[platform.machine()]
            now = call(getter, 1, 0)  # this thread
            if now >= 0 and call(setter, 1, 0, 3 << 13) == 0:  # the idle class
                before, taken = (call, setter, now), True
    except (OSError, AttributeError, ValueError, ImportError):
        pass
    try:
        yield taken
    finally:
        if before:
            call, setter, now = before
            call(setter, 1, 0, now)  # what this thread starts later must not inherit it


class Aside:
    """The read-ahead stands still while the person is at it in the page (the pointer, the keys, another view): until `SECONDS`
    after the last time the page said so."""
    SECONDS = 5.

    def __init__(self, clock=time.monotonic):
        self.clock, self.until, self.reading, self.lock, self.opened = clock, 0., 0, threading.Lock(), threading.Event()

    def step(self):
        """The page says that the person is at it. Whether anything is being read: the page need not say it again soon if not."""
        self.until = self.clock() + self.SECONDS
        self.opened.set()
        return dict(reading=self.reading > 0)

    def settle(self, page=60., most=10.):
        """Until the page's first screen is there (it says so) and the person has let go of it for `SECONDS`, or `most` seconds after
        that screen; without a page, `page` seconds."""
        if self.opened.wait(page):
            end = self.clock() + most
            while (left := min(self.until, end) - self.clock()) > 0:
                time.sleep(min(left, .1))

    def wait(self, cancelled, busy, rest=0.):
        """Stand still for `rest` seconds, and for as long as the person is at it. New work ends it at once."""
        until = self.clock() + rest
        while (left := max(until, self.until) - self.clock()) > 0 and not cancelled.is_set() and not (busy and busy()):
            cancelled.wait(min(left, .1))


ASIDE = Aside()


@contextmanager
def being_read():
    with ASIDE.lock:
        ASIDE.reading += 1
    try:
        yield
    finally:
        with ASIDE.lock:
            ASIDE.reading -= 1


def prefetch(path, selected, cancelled, *, busy=None, notify=None, availability=None, gently=False):
    """Read one checkpoint, or several files in the order given, into the OS file cache. `gently`: for SHARE of the time, and not
    while the person is at it in the page."""
    if availability is None:
        availability = available_memory
    paths = [Path(item) for item in path] if isinstance(path, (list, tuple)) else [Path(path)]
    result = dict(selected, state='skipped', done_bytes=0)
    started = time.monotonic()
    if not selected['enabled']:
        return result
    result['state'] = 'reading'
    buffer = bytearray(min(READ, CHUNK))
    view = memoryview(buffer)
    last = 0.
    limit = selected.get('read_bytes', sum(item.stat().st_size for item in paths))
    spent = 0.
    for item in paths:
        initial = item.stat()
        remaining, looked = initial.st_size, 0
        with item.open('rb', buffering=0) as stream, last_in_line(stream), being_read():
            while remaining > 0 and result['done_bytes'] < limit:
                if gently and result['done_bytes'] >= looked:  # a piece is read: a rest three times as long
                    ASIDE.wait(cancelled, busy, spent * (1 / SHARE - 1))
                    spent = 0.
                if cancelled.is_set() or busy and busy():
                    result.update(state='cancelled', reason='A new request takes priority')
                    break
                if result['done_bytes'] >= looked:  # the memory is looked at once for each CHUNK
                    available, complete = availability()
                    if not complete or available < selected['system_reserve_bytes'] + CHUNK:
                        result.update(state='released', reason='Live RAM pressure; warmed pages remain reclaimable')
                        break
                    looked = result['done_bytes'] + CHUNK
                began = time.monotonic()
                count = stream.readinto(view[:min(len(view), limit - result['done_bytes'])])
                spent += time.monotonic() - began
                if not count:
                    raise ValueError('A model file changed during prefetch')
                remaining -= count
                result['done_bytes'] += count
                elapsed = time.monotonic() - started
                result.update(elapsed_seconds=elapsed, bytes_per_second=result['done_bytes'] / max(.001, elapsed))
                if notify and elapsed - last >= 1:
                    notify(dict(result))
                    last = elapsed
        if result['state'] != 'reading':
            break
        if remaining > 0:
            result.update(state='partial', reason='The first part of the files is read; the rest loads on demand')
            break
        current = item.stat()
        if (current.st_size, current.st_mtime_ns) != (initial.st_size, initial.st_mtime_ns):
            raise ValueError('A model file changed during prefetch')
    else:
        result.update(state='ready', reason='File pages read; the next load reuses them while they stay cached')
    result['elapsed_seconds'] = time.monotonic() - started
    return result


class IdlePrewarmer:
    def __init__(self):
        self.thread = None
        self.cancelled = threading.Event()
        self.guard = threading.Lock()
        self.report = None

    def stop(self):
        self.cancelled.set()
        thread = self.thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=1.)
        from .encoder_diagnostics import prewarm_receipt
        return prewarm_receipt(self.report, gpu=False)

    def schedule(self, path, report, *, ram_budget=None, busy=None, notify=None, purpose='encoder', delay=2.):
        """Warm the encoder checkpoint, or the files an upscale of a preview reads."""
        paths = [Path(item) for item in path] if isinstance(path, (list, tuple)) else [Path(path)]
        with self.guard:
            self.stop()
            if self.thread and self.thread.is_alive():
                return False  # At most one bounded read, even on a stalled disk.
            self.cancelled = threading.Event()
            self.report = Path(report)
            cancel = self.cancelled
            def work():
                result = {'state': 'cancelled', 'reason': 'A new request takes priority', 'purpose': purpose}
                try:
                    # Return the completed video to the user before doing work.
                    if cancel.wait(delay) or busy and busy():
                        return
                    available, complete = available_memory()
                    selected = plan(sum(item.stat().st_size for item in paths), available,
                                    ram_budget=ram_budget, complete=complete, partial=purpose == 'startup')
                    selected['purpose'] = purpose
                    if not selected['enabled'] and purpose == 'upscale':
                        selected['reason'] = 'Leave memory for active applications; the upscale reads its files on demand'
                    # One switch for all idle file warming.
                    if os.environ.get('FREEVIDEO_ENCODER_PREWARM', 'auto').lower() in ('0', 'off', 'false'):
                        selected.update(enabled=False, reason='Disabled by FREEVIDEO_ENCODER_PREWARM')
                    result = prefetch(paths, selected, cancel, busy=busy, notify=notify, gently=True)
                except Exception as error:
                    result = {'state': 'failed', 'reason': str(error), 'purpose': purpose}
                finally:
                    try:
                        save(report, dict(result, files=[str(item) for item in paths], completed_epoch=time.time()))
                        if notify:
                            notify(result)
                    except (OSError, RuntimeError):
                        pass  # Optional idle preparation cannot fail a saved video.
            self.thread = threading.Thread(target=work, name='FreeVideo %s prefetch' % purpose, daemon=True)
            self.thread.start()
            return True


IDLE = IdlePrewarmer()
