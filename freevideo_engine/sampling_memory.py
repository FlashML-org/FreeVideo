"""Bounded per-step allocator and WDDM observations; no policy changes."""
import copy
import os
import threading
import time

from .monitoring import save
from . import compilation_diagnostics as compilation


# Host paging readings kept with each step (host_pressure.sample).
PAGING_KEYS = ('hard_faults_per_second', 'swap_in_per_second', 'memory_pressure_avg10', 'memory_pressure_full_avg10',
               'memory_pressure_level')


def disk_delta(before, after):
    """The step's reads on the disk that read the most during it (where the weights are read from): bytes that reached
    the disk (not cache hits), the time spent reading (Windows sums overlapping requests) and, where counted, the time
    the disk was busy. None without both readings."""
    best = None
    for name, (read_bytes, read_ms, busy_ms) in (after or {}).items():
        old = (before or {}).get(name)
        if old is None or read_bytes < old[0] or read_ms < old[1]:
            continue
        row = dict(read_bytes=read_bytes - old[0], read_ms=read_ms - old[1])
        if busy_ms is not None and old[2] is not None and busy_ms >= old[2]:
            row['busy_ms'] = busy_ms - old[2]
        if best is None or row['read_bytes'] > best['read_bytes']:
            best = row
    return best


class SamplingMemory:
    def __init__(self, torch, path=None, *, reader_factory=None, interval=.5):
        self.torch, self.path, self.interval = torch, path, interval
        self.lock, self.stop_event = threading.Lock(), threading.Event()
        self.thread = self.reader = None
        self.started = time.monotonic()
        self.index = 1
        self.rows, self.windows, self.errors = [], {}, []
        self.hosts = {}
        self.status = 'not-applicable'
        self.identity = None
        self.previous_process = None
        self.previous_disks = None
        self.process = None
        self.previous_compiler = compilation.snapshot()
        if reader_factory is None and os.name == 'nt':
            from .windows_gpu_memory import AdapterMemory
            reader_factory = AdapterMemory
        if reader_factory is not None:
            try:
                self.reader = reader_factory()
                self.identity = self.reader.identity
                self.status = 'observing'
            except Exception as error:
                self.status = 'unavailable'
                self.errors.append(str(error))

    def start(self):
        self.previous_process = self.process_counters()
        self.previous_disks = self.disk_counters()
        self.paging_reading()   # starts the host's paging rates of the first step
        self.poll()
        if self.reader is not None:
            self.thread = threading.Thread(target=self.loop, name='FreeVideo WDDM diagnostics', daemon=True)
            self.thread.start()
        self.persist()
        return self

    def loop(self):
        try:
            while not self.stop_event.wait(self.interval):
                self.poll()
                self.persist()
        finally:
            self.release_reader()

    def release_reader(self):
        reader, self.reader = self.reader, None
        if reader is not None:
            try:
                reader.close()
            except Exception as error:
                with self.lock:
                    self.errors.append(str(error))

    def host_reading(self):
        """System commit and physical availability and this process's commit, or {} where unread."""
        result = {}
        try:
            from .system import system_memory
            memory = system_memory()
            for key in ('commit_available_bytes', 'physical_available_bytes'):
                if type(memory.get(key)) is int and memory[key] >= 0:
                    result[key] = memory[key]
        except Exception:
            pass
        try:
            if self.process is None:
                import psutil
                self.process = psutil.Process(os.getpid())
            info = self.process.memory_info()
            # psutil names the Windows private commit `private` (also `pagefile`) and the working set `wset`.
            for key, names in (('private_commit_bytes', ('private', 'pagefile', 'vms')),
                               ('working_set_bytes', ('wset', 'rss'))):
                value = next((getattr(info, name) for name in names if type(getattr(info, name, None)) is int), None)
                if value is not None and value >= 0:
                    result[key] = value
        except Exception:
            pass
        return result

    def mark_host(self, index):
        """Fold one reading into this step's lows and highs; the report otherwise has only step-end values."""
        reading = self.host_reading()
        if not reading or index > 256:
            return
        with self.lock:
            host = self.hosts.setdefault(index, dict(samples=0))
            host['samples'] += 1
            for key, low in (('commit_available_bytes', True), ('physical_available_bytes', True),
                             ('private_commit_bytes', False), ('working_set_bytes', False)):
                if key not in reading:
                    continue
                name = ('min_' if low else 'peak_') + key
                old = host.get(name)
                host[name] = reading[key] if old is None else (min if low else max)(old, reading[key])

    def poll(self):
        if self.reader is None:
            return
        index = self.index
        self.mark_host(index)
        try:
            value = self.reader.sample()
            for name in ('local', 'nonlocal'):
                sample = value[name]
                if any(type(sample.get(k)) is not int or sample[k] < 0 for k in ('usage_bytes', 'budget_bytes')):
                    raise ValueError('Invalid WDDM counters')
            if value['local']['budget_bytes'] == 0:
                raise ValueError('WDDM did not report a usable local video-memory budget')
        except Exception as error:
            with self.lock:
                if len(self.errors) < 8 and str(error) not in self.errors:
                    self.errors.append(str(error))
            return
        with self.lock:
            if index > 256:
                return
            row = self.windows.setdefault(index, dict(samples=0, first_elapsed_seconds=time.monotonic()-self.started))
            row['samples'] += 1
            row['last_elapsed_seconds'] = time.monotonic() - self.started
            for name in ('local', 'nonlocal'):
                sample = value[name]
                old = row.setdefault(name, dict(peak_usage_bytes=sample['usage_bytes'],
                    first_budget_bytes=sample['budget_bytes'], maximum_budget_bytes=sample['budget_bytes'],
                    last_budget_bytes=sample['budget_bytes'], budget_changes=0,
                    minimum_budget_bytes=sample['budget_bytes'], over_budget_samples=0))
                old['peak_usage_bytes'] = max(old['peak_usage_bytes'], sample['usage_bytes'])
                old['minimum_budget_bytes'] = min(old['minimum_budget_bytes'], sample['budget_bytes'])
                old['maximum_budget_bytes'] = max(old['maximum_budget_bytes'], sample['budget_bytes'])
                old['budget_changes'] += old['last_budget_bytes'] != sample['budget_bytes']
                old['last_budget_bytes'] = sample['budget_bytes']
                old['last_usage_bytes'] = sample['usage_bytes']
                old['over_budget_samples'] += sample['usage_bytes'] > sample['budget_bytes']

    def complete(self, seconds):
        # The absolute monotonic end lets the report place the GPU monitor's
        # samples (another process, same clock) inside each step.
        now = time.monotonic()
        row = dict(step=self.index, seconds=seconds, elapsed_seconds=now-self.started, monotonic_seconds=now)
        current_compiler = compilation.snapshot()
        row['compiler'] = compilation.difference(self.previous_compiler, current_compiler)
        self.previous_compiler = current_compiler
        row['host'] = self.host_counters()
        current = self.process_counters()
        row['process_delta'] = {key: value-self.previous_process[key] for key, value in current.items()
                                if self.previous_process is not None and key in self.previous_process
                                and value >= self.previous_process[key]}
        self.previous_process = current
        disks = self.disk_counters()
        delta = disk_delta(self.previous_disks, disks)
        if delta:
            row['disk_delta'] = delta
        self.previous_disks = disks
        paging = self.paging_reading()
        if paging:
            row['paging'] = paging
        try:
            cuda = self.torch.cuda
            stats = cuda.memory_stats()
            row.update(allocated_bytes=cuda.memory_allocated(), reserved_bytes=cuda.memory_reserved(),
                cumulative_peak_allocated_bytes=cuda.max_memory_allocated(),
                cumulative_peak_reserved_bytes=cuda.max_memory_reserved(),
                inactive_split_bytes=stats.get('inactive_split_bytes.all.current'),
                allocation_retries=stats.get('num_alloc_retries'), allocator_ooms=stats.get('num_ooms'))
        except Exception as error:
            row['allocator_error'] = str(error)
        with self.lock:
            if len(self.rows) < 256:
                self.rows.append(row)
            self.index += 1
        self.persist()

    @staticmethod
    def disk_counters():
        """{disk: (read_bytes, read_time_ms, busy_time_ms or None)} of every disk the system counts, or {}."""
        try:
            import psutil
            found = psutil.disk_io_counters(perdisk=True) or {}
        except Exception:
            return {}
        return {name: (value.read_bytes, value.read_time, getattr(value, 'busy_time', None))
                for name, value in found.items()}

    @staticmethod
    def paging_reading():
        """The host's paging over the step (host_pressure rates since the previous reading), and memory pressure."""
        try:
            from .host_pressure import sample
            value = sample()
        except Exception:
            return {}
        return {key: value[key] for key in PAGING_KEYS if type(value.get(key)) in (int, float)}

    @staticmethod
    def process_counters():
        # Read only at step boundaries, not on the kernel/attention hot path.
        # CPU time can exceed elapsed time when several host threads work.
        result = {}
        try:
            import psutil
            process = psutil.Process(os.getpid())
            value = process.cpu_times()
            result.update(cpu_user_seconds=value.user, cpu_system_seconds=value.system)
            value = process.io_counters()
            result.update(read_bytes=value.read_bytes, write_bytes=value.write_bytes)
            # Windows page faults include the hard faults of memory-mapped weights, which the I/O counters miss.
            faults = getattr(process.memory_info(), 'num_page_faults', None)
            if type(faults) is int:
                result['page_faults'] = faults
        except Exception:
            # Includes unavailable psutil counters; keep any earlier readings.
            pass
        return result

    def host_counters(self):
        result = {}
        try:
            stats = self.torch.cuda.memory.host_memory_stats()
            for target, source in (('pinned_allocated_bytes', 'allocated_bytes.current'),
                                   ('pinned_active_bytes', 'active_bytes.current')):
                if type(stats.get(source)) is int and stats[source] >= 0:
                    result[target] = stats[source]
            if ('pinned_allocated_bytes' in result and 'pinned_active_bytes' in result
                    and result['pinned_allocated_bytes'] >= result['pinned_active_bytes']):
                result['pinned_cached_bytes'] = result['pinned_allocated_bytes'] - result['pinned_active_bytes']
        except Exception:
            pass  # Optional on older/CPU wheels. Absence is not zero pins.
        try:
            from .system import system_memory
            memory = system_memory()
            for key in ('physical_available_bytes', 'commit_available_bytes'):
                if type(memory.get(key)) is int and memory[key] >= 0:
                    result[key] = memory[key]
        except Exception:
            pass
        for key, getter in (('torch_threads', 'get_num_threads'), ('torch_interop_threads', 'get_num_interop_threads')):
            try:
                result[key] = getattr(self.torch, getter)()
            except Exception:
                pass
        return result

    def result(self):
        with self.lock:
            rows = [dict(row, windows=copy.deepcopy(self.windows.get(row['step'])),
                         host_window=copy.deepcopy(self.hosts.get(row['step']))) for row in self.rows]
            return dict(steps=rows, current_step=self.index,
                incomplete_step_windows=copy.deepcopy(self.windows.get(self.index)),
                incomplete_step_host_window=copy.deepcopy(self.hosts.get(self.index)),
                incomplete_step_compiler=compilation.difference(self.previous_compiler, compilation.snapshot()),
                compiler_scope=compilation.SCOPE,
                windows_status=self.status, windows_identity=self.identity, errors=list(self.errors),
                windows_sample_interval_seconds=self.interval, retained_step_limit=256,
                scope='Allocator peaks are cumulative since sampling reset; current counters are at completed step boundaries. '
                      'Allocation retry/OOM counters cover the process lifetime, not individual steps. '
                      'DXGI local/nonlocal values describe this CUDA process on its LUID-matched adapter. '
                      'Nonlocal usage alone is not proof of CUDA spill or PCIe paging traffic. '
                      'Host counters are step-boundary observations, not peaks. Pinned allocated bytes include '
                      'active and allocator-cached rounded blocks across this process, not just model weights. '
                      'Process I/O deltas are OS counters; they do not measure mmap hard faults or PCIe transfers. '
                      'Windows page faults count soft and hard faults of the whole process. '
                      'A step\'s host lows and highs (system commit and physical memory available, the process commit and working set) come from the same 0.5 s samples. '
                      'These diagnostic observations do not change memory policy.')

    def persist(self):
        if self.path is not None:
            try:
                save(self.path, self.result())
            except Exception as error:
                with self.lock:
                    if len(self.errors) < 8 and str(error) not in self.errors:
                        self.errors.append(str(error))

    def close(self):
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=2)
            if self.thread.is_alive():
                result = self.result()
                result['windows_status'] = 'reader-still-stopping'
                result['errors'].append('WDDM query did not finish')
                return result
        if self.status == 'observing':
            self.release_reader()
            self.status = ('partial' if self.errors else 'complete') if self.windows else 'unavailable'
        self.persist()
        return self.result()
