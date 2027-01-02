"""Windows allocator admission; no Torch import or device probing at import time."""
import math
import threading
import time
from . import room
from .device_index import device_properties
from .system import windows

_trial_allocator_owner = None


def owned_pool_capacity(torch):
    """Read the idle owner's pool capacity before policy subtracts its reserve.

    A fresh Windows CUDA context's free-memory reading cannot tell us how much
    of the resident worker's pool has already been included by the driver.
    Use the same owner/context and bounds as allocator admission instead.
    """
    total = device_properties(torch).total_memory
    free = room.free(torch=torch)
    reserved = torch.cuda.memory_reserved()
    local = None
    try:
        from .room.windows import once
        local = once().get('local')
    except (OSError, RuntimeError, AttributeError, ValueError):
        pass
    return allocator_ceiling(total, total, free, reserved, 0, local)


def allocator_ceiling(budget, total, free, reserved, reserve, local=None):
    """Bound the *whole process allocator*, crediting its own pool exactly once.

    The policy budget already excludes growth headroom. Live free memory and
    the WDDM process budget are independent bounds, each with that same reserve,
    not deductions from the already reduced policy budget. WDDM is not a PCIe
    traffic counter and allocations outside Torch remain outside this ceiling.
    """
    for value in (budget, total, free, reserved, reserve):
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError('GPU allocator admission requires finite nonnegative byte counts')
    if not budget or not total:
        raise ValueError('GPU allocator admission requires positive capacity and budget')
    bounds = dict(planning_budget_bytes=int(budget), physical_capacity_bytes=int(total),
                  live_pool_capacity_bytes=max(0, int(free + reserved - reserve)))
    native = None
    if isinstance(local, dict):
        driver_budget, usage = local.get('budget_bytes'), local.get('usage_bytes')
        if (type(driver_budget) is int and driver_budget > 0 and
                type(usage) is int and usage >= 0):
            native = max(0, usage - reserved)
            bounds['wddm_pool_capacity_bytes'] = max(0, int(driver_budget - native - reserve))
    return dict(allocator_limit_bytes=min(bounds.values()), bounds=bounds,
                observed_non_torch_local_bytes=native,
                owned_allocator_reserved_bytes=int(reserved), live_free_bytes=int(free),
                growth_reserve_bytes=int(reserve))


def configure(torch, budget_bytes, explicit_limit=None, *, reserve_bytes=0, system=None, capacity_trial=False, held=None):
    """Bound Windows, a low-memory trial, or an explicit benchmark allocation.

    Reclaimed pool blocks can still be reused by the caching allocator. Its own
    OOM is recoverable by the controller, unlike silently relying on WDDM to
    back excessive GPU allocation with system memory. This is not a whole-device
    limit and cannot prevent every instance of driver paging.

    `held` is the budget Windows really left an earlier process of this video
    (held_budget): a process that has just started reads a higher one.
    """
    global _trial_allocator_owner
    from .policy import memory_fraction
    total = device_properties(torch).total_memory
    planned = memory_fraction(budget_bytes, total)
    if explicit_limit is not None and (type(explicit_limit) is not int or not 0 < explicit_limit <= total):
        raise ValueError('Benchmark allocator limit must be positive and no larger than physical VRAM')
    desktop = windows() if system is None else system == 'Windows'
    report = dict(device_total_bytes=total, budget_bytes=budget_bytes, planned_fraction=planned,
                  enforced=False, benchmark_allocator_limit_bytes=explicit_limit,
                  benchmark_allocator_limit_enforced=explicit_limit is not None,
                  capacity_trial_limit_enforced=False,
                  windows_allocator_limit_enforced=False,
                  scope='PyTorch caching allocator only; other CUDA allocations and whole-device usage are not capped.')
    limit = explicit_limit
    if desktop:
        # Initialize CUDA before asking the driver for a context-matched LUID.
        torch.cuda.init()
        free = room.free(torch=torch)
        reserved = torch.cuda.memory_reserved()
        local = None
        try:
            from .room.windows import once
            observed = once()
            local = observed.get('local')
            if not isinstance(local, dict) or type(local.get('budget_bytes')) is not int or local['budget_bytes'] <= 0:
                raise ValueError('WDDM returned no usable local GPU budget')
            report['windows_memory'] = dict(status='available', **observed)
        except (OSError, RuntimeError, AttributeError, ValueError) as error:
            report['windows_memory'] = dict(status='unavailable', reason=str(error))
    elif capacity_trial:
        free = room.free(torch=torch)
        reserved = torch.cuda.memory_reserved()
        local = None
    if desktop or capacity_trial:
        decision = allocator_ceiling(budget_bytes, total, free, reserved, reserve_bytes, local)
        report['admission'] = decision
        if desktop and held is not None:
            decision = dict(decision, allocator_limit_bytes=_held_limit(torch, report, decision, held, local, reserved))
        limit = min(decision['allocator_limit_bytes'], limit if limit is not None else total)
        if limit <= 0:
            raise torch.cuda.OutOfMemoryError('CUDA out of memory: no local GPU allocator capacity remains after live budgets')
        report.update(enforced=True, windows_allocator_limit_enforced=desktop,
                      capacity_trial_limit_enforced=bool(capacity_trial),
                      reason='Keep the CUDA allocator within the live local-memory budget; '
                             'recover with controlled weight offload instead of permitting allocator oversubscription.')
        # A resident process may already have a larger *unused* pool. A new
        # fraction affects future allocation, so release that pool once now.
        if reserved > limit:
            torch.cuda.empty_cache()
            report['released_cached_pool_before_request'] = True
    if limit is not None:
        room.allow(limit, total, torch=torch)
        _trial_allocator_owner = torch if capacity_trial and not desktop else None
    elif _trial_allocator_owner is torch:
        # A later Linux request can regain ordinary capacity in the same
        # resident worker. Do not leave yesterday's temporary trial cap active.
        room.allow(None, torch=torch)
        _trial_allocator_owner = None
        report['released_capacity_trial_limit'] = True
    report['effective_allocator_limit_bytes'] = limit
    return report


def _held_limit(torch, report, decision, held, local, reserved):
    """The limit under the budget this video measured before, or the usual one where other programs left the card since."""
    from . import held_budget
    limit = decision['allocator_limit_bytes']
    row = report['held_budget'] = dict(applied=False, given=dict(held))
    usage = local.get('usage_bytes') if isinstance(local, dict) else None
    row['card_free_bytes'] = free = device_free(torch)
    if held_budget.returned(held, free, usage):
        row['reason'] = 'returned'
        return limit
    allowed = held_budget.allowance(held, decision['observed_non_torch_local_bytes'] or 0)
    if 0 < allowed < limit:
        row.update(applied=True, limit_bytes=allowed)
        return allowed
    row['reason'] = 'not_lower'
    return limit


def device_free(torch):
    """Bytes of the whole card no program holds (NVML), or None. CUDA's own figure on Windows leaves other programs out."""
    try:
        from .monitoring import DeviceMemory
        uuid = str(getattr(torch.cuda.get_device_properties(torch.cuda.current_device()), 'uuid', ''))
        if uuid and not uuid.startswith(('GPU-', 'MIG-')):
            uuid = 'GPU-' + uuid
        device = open_bounded(lambda: DeviceMemory(uuid or None), DEVICE_OPEN_SECONDS)
        try:
            memory = device.sample()
            return max(0, int(memory['total_bytes'] - memory['used_bytes']))
        finally:
            device.close()
    except (OSError, RuntimeError, AttributeError, KeyError, TypeError, ValueError):   # a TimeoutError is an OSError
        return None


# A falling driver budget can be Windows answering a full device: once this
# process frees its optional cache planes the budget returns within seconds.
# Before lowering the cap below the next step's measured workspace (a certain
# OOM and a full restart), wait this long for it to come back.
SETTLE_SECONDS = 15.
SETTLE_INTERVAL = .5
# NVML answers in milliseconds. It is opened before the model loads and before
# any progress event, where a driver call that does not return would hold the
# request at "Loading video model" for good. Past this, the budget goes without
# the whole-device reading, as it did before that reading existed.
DEVICE_OPEN_SECONDS = 2.


def open_bounded(factory, seconds):
    """`factory()`, or TimeoutError after `seconds`; a late result is closed."""
    lock, state = threading.Lock(), {}

    def work():
        try:
            value = factory()
        except BaseException as error:
            with lock:
                state['error'] = error
            return
        with lock:
            late = state.get('abandoned', False)
            if not late:
                state['value'] = value
        if late:
            try:
                value.close()
            except (OSError, RuntimeError, AttributeError):
                pass
    thread = threading.Thread(target=work, name='freevideo-device-memory', daemon=True)
    thread.start()
    thread.join(seconds)
    with lock:
        if 'value' in state:
            return state['value']
        if 'error' in state:
            raise state['error']
        state['abandoned'] = True
    raise TimeoutError('NVML did not answer within %g s; device-wide memory is not read for this request' % seconds)


class LiveGPUBudget:
    """Refresh a Windows allocator ceiling at idle CUDA stage/step boundaries.

    The 256 MiB reserve is growth headroom, in addition to observed allocations
    outside Torch. A larger driver budget must survive two observations before
    use. Pressure takes effect immediately, reclaiming optional weights first;
    a cap that would fall below the next step's workspace first waits briefly
    for the budget to recover. No background thread changes CUDA limits or
    frees tensors in active kernels.
    """
    def __init__(self, torch, report, maximum_bytes, reserve_bytes, *, reader_factory=None,
                 device_factory=None, settle_seconds=SETTLE_SECONDS, sleep=time.sleep, clock=time.monotonic,
                 device_open_seconds=DEVICE_OPEN_SECONDS, usual_step=None, grow_only=False,
                 keep=True):
        from .held_budget import Readings, valid
        self.torch, self.report = torch, report
        # What Windows really leaves this process (held_budget): measured by its own readings, or by an earlier
        # process of this video. `usual_step` gives the seconds such a step took on this computer before, or None.
        # A later attempt keeps its placement: there the limit is only loosened (`grow_only`). `keep` is False where no
        # try would come after one that ran out under it.
        self.readings = Readings(clock)
        self.readings.add((report.get('windows_memory') or {}).get('local'))
        row = report.get('held_budget') or {}
        self.given = valid(row.get('given')) if row.get('applied') else None
        self.usual_step, self.grow_only, self.keep = usual_step or (lambda: None), grow_only, keep
        self.steps = 0          # sampled under this controller
        self.lowered = False    # the latest reading was replaced by the held budget
        self.total = report['device_total_bytes']
        self.limit = report['effective_allocator_limit_bytes']
        self.maximum = min(maximum_bytes, self.total,
                           report.get('benchmark_allocator_limit_bytes') or self.total)
        self.reserve = reserve_bytes
        # A ceiling the request's own placement sets below the driver's budget,
        # such as the commit headroom sampling can be backed by; None for none.
        self.ceiling = None
        self.pending = None
        self.settle_seconds, self.sleep, self.clock = settle_seconds, sleep, clock
        self.started = clock()
        self.reader = None
        self.device = None
        self.device_memory = None
        self.receipt = report['dynamic_budget'] = dict(enabled=True,
            base_reserve_bytes=reserve_bytes, maximum_allocator_bytes=self.maximum,
            minimum_limit_bytes=self.limit, maximum_limit_bytes=self.limit,
            observations=0, transitions=[], errors=[])
        try:
            if reader_factory is None:
                from .room.windows import AdapterMemory
                reader_factory = AdapterMemory
            self.reader = reader_factory()
        except (OSError, RuntimeError, AttributeError, ValueError) as error:
            self._error(error)
        try:
            if device_factory is None and windows():
                from .monitoring import DeviceMemory
                uuid = str(getattr(torch.cuda.get_device_properties(torch.cuda.current_device()), 'uuid', ''))
                if uuid and not uuid.startswith(('GPU-', 'MIG-')):
                    uuid = 'GPU-' + uuid
                device_factory = lambda: DeviceMemory(uuid or None)
            if device_factory is not None:
                self.device = open_bounded(device_factory, device_open_seconds)
        except (OSError, RuntimeError, AttributeError, ValueError) as error:
            self._error(error)

    def cut(self):
        """The limit where other programs' memory has brought it below what this process began with, else None."""
        most = self.receipt['maximum_limit_bytes'] if self.ceiling is None else min(self.receipt['maximum_limit_bytes'], self.ceiling)
        return self.limit if self.limit < most else None

    def set_ceiling(self, ceiling):
        """Hold the limit at or below `ceiling` (None lifts it).

        Lifting it only removes the cap: growth still needs the same
        confirmed driver reading as any other increase.
        """
        if ceiling is None and self.ceiling is not None:
            # A growth the old cap held back is not a reading of the lifted limit.
            self.pending = None
        self.ceiling = ceiling

    def _error(self, error):
        errors = self.receipt['errors']
        if len(errors) < 8 and str(error) not in errors:
            errors.append(str(error))

    def _observe(self):
        cuda = self.torch.cuda
        free = self._free()
        reserved = cuda.memory_reserved()
        local = None
        if self.reader is not None:
            try:
                local = self.reader.sample().get('local')
            except (OSError, RuntimeError, AttributeError, ValueError) as error:
                self._error(error)
        self.device_memory = None
        if self.device is not None:
            try:
                self.device_memory = self.device.sample()
            except (OSError, RuntimeError, AttributeError, ValueError) as error:
                self._error(error)
        self.note(local, reserved)
        held, reserve, bound, self.lowered = self.held(), self.reserve, local, False
        if held is not None and isinstance(local, dict) and type(local.get('usage_bytes')) is int:
            from . import held_budget
            card = self.device_headroom()
            if not held_budget.returned(held, card, local['usage_bytes']):
                reserve = min(reserve, held_budget.RESERVE_BYTES)
                if (local['usage_bytes'] < held_budget.OWN_BYTES and type(local.get('budget_bytes')) is int
                        and card is not None and local['budget_bytes'] > held_budget.room(held)):
                    # Read while this process holds nothing: what Windows names then is not what it leaves. Only where the
                    # card itself can be read, or the end of the shortage would not be seen either.
                    bound, self.lowered = dict(local, budget_bytes=held_budget.room(held)), True
        decision = allocator_ceiling(self.maximum, self.total, free, reserved, reserve, bound)
        candidate = decision['allocator_limit_bytes']
        # An unavailable driver reading never grants extra residency. CUDA can
        # still report less live capacity and trigger reclamation.
        known = 'wddm_pool_capacity_bytes' in decision['bounds']
        if not known:
            candidate = min(candidate, self.limit)
        if self.ceiling is not None:
            candidate = min(candidate, self.ceiling)
        return free, reserved, local, decision, known, candidate

    def _free(self):
        return room.free(torch=self.torch)

    def _allow(self, size):
        """What the allocator may hold from here on."""
        room.allow(max(0, size), self.total, torch=self.torch)

    def held(self):
        """The budget Windows really leaves this process, or None where it gives what it named."""
        return (self.readings.value or self.given) if self.keep else None

    def note(self, local, reserved):
        """One more reading; what they say goes with the attempt's record to the next one."""
        value = self.readings.add(local, reserved)
        if value is not None:
            self.report.setdefault('held_budget', dict(applied=False))['observed'] = value

    def device_headroom(self):
        """Physical device memory no process holds at the last observation, or None if unread."""
        memory = self.device_memory or {}
        used, total = memory.get('used_bytes'), memory.get('total_bytes')
        if type(used) is not int or type(total) is not int:
            return None
        return max(0, total - used)

    def device_free(self):
        """Physical device memory no process holds right now, or None if unread."""
        self.device_memory = None
        if self.device is not None:
            try:
                self.device_memory = self.device.sample()
            except (OSError, RuntimeError, AttributeError, ValueError) as error:
                self._error(error)
        return self.device_headroom()

    def local_memory(self):
        """This process's local budget and usage as the driver reports them now, or None."""
        if self.reader is None:
            return None
        try:
            local = self.reader.sample().get('local')
        except (OSError, RuntimeError, AttributeError, ValueError) as error:
            self._error(error)
            return None
        self.note(local, self.torch.cuda.memory_reserved())
        if (not isinstance(local, dict) or type(local.get('budget_bytes')) is not int
                or type(local.get('usage_bytes')) is not int or local['budget_bytes'] <= 0):
            return None
        return dict(budget_bytes=local['budget_bytes'], usage_bytes=local['usage_bytes'])

    def _settle(self, workspace):
        """Wait for a driver budget that again covers `workspace` twice in a row."""
        deadline = self.clock() + self.settle_seconds
        seen, samples = [], 0
        while self.clock() < deadline:
            self.sleep(SETTLE_INTERVAL)
            *_, known, candidate = self._observe()
            samples += 1
            seen = seen + [candidate] if known and candidate >= workspace else []
            if len(seen) == 2:
                return min(seen), samples
        return None, samples

    def _harmless(self, stage, workspace, candidate, seconds):
        """Whether this pass is better left over the budget Windows holds it to than placed again."""
        held = self.held()
        if held is None or stage != 'sample' or workspace is None or candidate >= workspace:
            return False
        from . import held_budget
        slowed = held_budget.slow(seconds, self.usual_step())
        if slowed and self.steps <= 1:
            slowed = None       # the first step also compiles
        return held_budget.harmless(held, workspace - candidate, slowed)

    def _coming_back(self, reserved):
        """Whether waiting may bring the budget back: not after it stayed low for longer than the wait, unless this
        process gave memory back just now, which may be what the budget had fallen for."""
        held = self.readings.value if self.keep else None
        return (held is None or held['seconds'] < self.settle_seconds
                or reserved - self.torch.cuda.memory_reserved() >= 64 * 2**20)

    def _loosened(self, target, native):
        """Two readings in a row were higher: forget the held budget where the memory is back, keep to the higher one else."""
        from .held_budget import RESERVE_BYTES, RETURNED_BYTES
        held, budget = self.held(), target + native + RESERVE_BYTES
        self.readings.forget()
        if budget >= held['budget_bytes'] + RETURNED_BYTES or target >= self.maximum:
            self.given = None
            self.report['held_budget'] = dict(applied=False, reason='returned')
        else:
            self.given = dict(held, budget_bytes=int(max(budget, held['budget_bytes'])))
            self.report['held_budget']['given'] = self.given

    def over_step(self, seconds, part):
        """Remember what a step of this pass took over the budget: the next attempt is held against it."""
        row = self.report.get('held_budget') or {}
        if seconds and row.get('observed') and not row.get('applied') and self.limit > row['observed']['budget_bytes']:
            row['over_step'] = dict(seconds=round(seconds, 3), part=part)

    def slower_than_over(self, seconds, part):
        """After a step under a held budget: take the limit off where the same step took no longer over the budget."""
        self.steps += 1
        over = (self.given or {}).get('over_step') or {}
        if self.steps == 1 or over.get('part') != part or not over.get('seconds') or not seconds or seconds < over['seconds']:
            return False
        cuda = self.torch.cuda
        # As this attempt would have had it: a retry was never held to the sampling ceiling.
        self.limit = max(self.limit, min(self.maximum, int(self._free() + cuda.memory_reserved() - self.reserve)))
        self._allow(self.limit)
        self.report['effective_allocator_limit_bytes'] = self.limit
        self.report['held_budget'].update(applied=False, lifted=True, reason='no_faster', step_seconds=seconds)
        self.given = None
        return True

    def refresh(self, stage, reclaim=None, workspace=None, confirm=False, seconds=None, fewer=None):
        """fewer(limit): blocks planned to stay on the card leave it for a limit below `workspace`; what the next step needs then."""
        cuda = self.torch.cuda
        if stage == 'sample' and not self.grow_only:
            self.steps += 1
        free, reserved, local, decision, known, candidate = self._observe()
        target, action = self.limit, 'hold'
        if candidate < self.limit and self.grow_only:
            self.pending = None
        elif candidate < self.limit and self._harmless(stage, workspace, candidate, seconds):
            action, self.pending = 'over_allowed', None
            if reclaim is not None:
                reclaim(candidate)      # what is only kept to save time goes back all the same
            if cuda.memory_reserved() > candidate:
                cuda.empty_cache()
        elif candidate < self.limit:
            target, action, self.pending = candidate, 'shrink', None
        elif candidate >= self.limit + 64 * 2**20:
            if self.pending is None and confirm:
                # A pass boundary has no earlier step to have seen the larger
                # budget, and the next pass allocates against this limit at
                # once. Confirm with a second reading here instead of starting
                # it under a cap left over from the last pass's pressure.
                self.sleep(SETTLE_INTERVAL)
                *_, again_known, again = self._observe()
                if again_known and again >= self.limit + 64 * 2**20:
                    self.pending = candidate = min(candidate, again)
            if self.pending is not None:
                target, action = min(candidate, self.pending), 'grow'
                self.pending = None
            else:
                self.pending, action = candidate, 'pending'
        else:
            self.pending = None
        row = dict(stage=stage, elapsed_seconds=self.clock()-self.started,
                   previous_limit_bytes=self.limit, candidate_limit_bytes=candidate,
                   allocator_limit_bytes=target, action=action, driver_available=known,
                   live_free_bytes=free, reserved_bytes=reserved,
                   non_torch_local_bytes=decision['observed_non_torch_local_bytes'],
                   driver_budget_bytes=local.get('budget_bytes') if known else None,
                   device_used_bytes=(self.device_memory or {}).get('used_bytes'))
        self.receipt['observations'] += 1
        self.receipt['last'] = row
        if action in ('shrink', 'grow'):
            if len(self.receipt['transitions']) < 64:
                self.receipt['transitions'].append(row)
            if action == 'shrink':
                if reclaim is not None:
                    reclaim(target)
                if fewer is not None and workspace is not None and target < workspace:
                    planned, workspace = workspace, fewer(target)
                    if workspace < planned:
                        row['given_bytes'] = int(planned - workspace)
                if cuda.memory_reserved() > target:
                    cuda.empty_cache()
                if known and workspace is not None and target < workspace and self._coming_back(reserved):
                    started = self.clock()
                    settled, samples = self._settle(workspace)
                    row.update(settle_seconds=self.clock() - started, settle_samples=samples,
                               workspace_bytes=int(workspace))
                    if settled is not None:
                        target = min(settled, self.limit)
                        row.update(action='settled', allocator_limit_bytes=target, settled_candidate_bytes=settled)
            # The setter only governs future allocations. If active tensors
            # cannot fit after reclamation, use the existing controlled OOM
            # recovery rather than assume that setting a fraction evicts them.
            self._allow(target)
            self.limit = target
            self.report['effective_allocator_limit_bytes'] = target
            if action == 'shrink' and self.lowered:
                self.report.setdefault('held_budget', {})['applied'] = True
            if action == 'grow' and self.held() is not None:
                self._loosened(target, decision['observed_non_torch_local_bytes'] or 0)
            self.receipt['minimum_limit_bytes'] = min(self.receipt['minimum_limit_bytes'], target)
            self.receipt['maximum_limit_bytes'] = max(self.receipt['maximum_limit_bytes'], target)
            if target <= 0 or cuda.memory_allocated() > target:
                raise cuda.OutOfMemoryError('CUDA out of memory: live local GPU budget decreased below active allocations')
        return self.limit

    def close(self):
        reader, self.reader = self.reader, None
        if reader is not None:
            try:
                reader.close()
            except (OSError, RuntimeError) as error:
                self._error(error)
        device, self.device = self.device, None
        if device is not None:
            try:
                device.close()
            except (OSError, RuntimeError) as error:
                self._error(error)
