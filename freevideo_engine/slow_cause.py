"""What mainly slowed a finished request: the page's "this time it was mostly slowed by …" (one-click clean, section 4).

Judged only from what this request measured, step by step while sampling (sampling_memory rows with the monitor's
device activity added, monitoring.step_activity): its own disk reads, the host's paging and the machine's power.
Thresholds are first values, to be tuned from
measurements on a small-memory computer. Paging comes first (it reads the disk too), then other programs' video memory, then disk. Anything not measured, or fewer than
MIN_STEPS steps, gives None: the page then says nothing rather than guess.

- paging: over the slow steps (more than SLOW_STEP times the median step; all steps when none is), on Windows the page
  reads beyond this process's own reads average at least PAGING_BYTES_PER_SECOND while physical memory or commit
  headroom fell under LOW_MEMORY_SHARE of the machine; on Linux swap-ins average at least SWAP_INS_PER_SECOND or memory
  pressure (PSI full) at least PSI_FULL; on macOS the kernel's memory pressure reached warning while pages were
  swapped back in.
- vram_others: when it was planned, other programs held at least VRAM_OTHERS_BYTES of the graphics card (its total less
  what was free and what FreeVideo's own idle worker held, others_bytes), and on Windows at least OVER_BUDGET_SHARE of the
  steps went over the video memory budget the system gave this process (DXGI: the system moved memory out of the card
  for it). Linux and macOS never move it out, so there it is not judged (None).
- disk: the median step kept the disk busy at least DISK_BUSY_SHARE of its time while the graphics card was busy
  under GPU_BUSY_PERCENT on the median step.
- power: on battery or with battery saver on when the request finished.
"""
from __future__ import annotations

from math import isfinite
from statistics import median

MIN_STEPS = 3
SLOW_STEP = 1.3
PAGE_BYTES = 4096
PAGING_BYTES_PER_SECOND = 25e6
LOW_MEMORY_SHARE = .05
SWAP_INS_PER_SECOND = 2500
PSI_FULL = 10.
MAC_PRESSURE_LEVEL = 2   # warning or critical
DISK_BUSY_SHARE = .3
GPU_BUSY_PERCENT = 60.
VRAM_OTHERS_BYTES = 2**30
OVER_BUDGET_SHARE = 1 / 3


def _number(value):
    return value if type(value) in (int, float) and value >= 0 else None


def weight_wait(offload):
    """Seconds one pass waited for its weights to be read or staged, from its offload record; None when a reading is not a time.

    With host read-ahead the inference thread waits only when a staged layer is late (host_prefetch_wait_seconds), and
    with two device slots staging runs on the prefetch thread; without either, the inference thread reads each streamed
    layer itself, so all its staging time is on the critical path. Either way the GPU then waits on the upload
    (prefetch_wait_seconds)."""
    waits = [offload.get(key) or 0. for key in ('host_prefetch_wait_seconds', 'prefetch_wait_seconds')]
    stage = offload.get('host_stage_seconds') or 0.
    if any(type(value) not in (int, float) or not isfinite(value) or value < 0 for value in (*waits, stage)):
        return None
    return sum(waits) + (0. if offload.get('host_prefetch') or offload.get('prefetch') else stage)


def _steps(rows):
    return [row for row in rows if isinstance(row, dict) and _number(row.get('seconds')) and row['seconds'] > 0]


def _slow(steps):
    middle = median(row['seconds'] for row in steps)
    slow = [row for row in steps if row['seconds'] > SLOW_STEP * middle]
    return slow or steps


def paging(steps, *, system, ram_total):
    """True, False, or None when the readings that decide it are missing."""
    slow = _slow(steps)
    if system == 'Windows':
        rates, lows = [], []
        for row in slow:
            faults = _number((row.get('paging') or {}).get('hard_faults_per_second'))
            if faults is None:
                continue
            own = _number((row.get('process_delta') or {}).get('read_bytes')) or 0
            rates.append(max(0., faults * PAGE_BYTES - own / row['seconds']))
            window, host = row.get('host_window') or {}, row.get('host') or {}
            values = [_number(window.get('min_physical_available_bytes')), _number(window.get('min_commit_available_bytes')),
                      _number(host.get('physical_available_bytes')), _number(host.get('commit_available_bytes'))]
            values = [value for value in values if value is not None]
            if values:
                lows.append(min(values))
        if not rates or not lows or not _number(ram_total):
            return None
        return sum(rates) / len(rates) >= PAGING_BYTES_PER_SECOND and min(lows) < LOW_MEMORY_SHARE * ram_total
    if system == 'Linux':
        swaps = [_number((row.get('paging') or {}).get('swap_in_per_second')) for row in slow]
        swaps = [value for value in swaps if value is not None]
        full = [_number((row.get('paging') or {}).get('memory_pressure_full_avg10')) for row in slow]
        full = [value for value in full if value is not None]
        if not swaps and not full:
            return None
        return bool((swaps and sum(swaps) / len(swaps) >= SWAP_INS_PER_SECOND) or (full and max(full) >= PSI_FULL))
    if system == 'Darwin':
        levels = [(row.get('paging') or {}).get('memory_pressure_level') for row in slow]
        levels = [value for value in levels if type(value) is int]
        swaps = [_number((row.get('paging') or {}).get('swap_in_per_second')) for row in slow]
        swaps = [value for value in swaps if value is not None]
        if not levels or not swaps:
            return None
        return max(levels) >= MAC_PRESSURE_LEVEL and sum(swaps) > 0
    return None


def others_bytes(profile, planning=None):
    """What other programs held on the graphics card when this request was planned, or None.

    From the planning readings as measured (report resource_planning: the card's free memory plus what FreeVideo's
    own idle worker held there): the plan's own figure is cut to the allocator limit on Windows, which would count the
    room the system keeps from any one process as other programs'. The plan's figure only when that reading is missing."""
    held = []
    for row in planning if isinstance(planning, list) else ():
        raw = row.get('raw') if isinstance(row, dict) else None
        if isinstance(raw, dict) and _number(raw.get('vram_total')) is not None and _number(raw.get('vram_free')) is not None:
            idle = row.get('idle_cache') if isinstance(row.get('idle_cache'), dict) else {}
            own = _number(idle.get('reclaimable_gpu_bytes')) or 0
            held.append(max(0, raw['vram_total'] - min(raw['vram_total'], raw['vram_free'] + own)))
    if held:
        # The least of the readings: a later one may include memory FreeVideo itself still held (the encoder's).
        return min(held)
    hardware = (((profile or {}).get('policy') or {}).get('hardware') or {}) if isinstance(profile, dict) else {}
    total, free = _number(hardware.get('vram_total')), _number(hardware.get('vram_free'))
    if total is None or free is None:
        return None
    return max(0, total - free)


def vram_others(steps, *, system, profile, planning=None):
    """True, False, or None when the readings that decide it are missing."""
    held = others_bytes(profile, planning)
    if held is None:
        return None
    if held < VRAM_OTHERS_BYTES:
        return False
    if system != 'Windows':
        return None
    counted = [((row.get('windows') or {}).get('local') or {}) for row in steps]
    counted = [value for value in counted if _number(value.get('over_budget_samples')) is not None]
    if len(counted) < MIN_STEPS:
        return None
    over = sum(value['over_budget_samples'] > 0 for value in counted)
    return over / len(counted) >= OVER_BUDGET_SHARE


def disk(steps):
    """True, False, or None without disk and graphics card readings for enough steps."""
    shares, busy = [], []
    for row in steps:
        delta = row.get('disk_delta') or {}
        spent = _number(delta.get('busy_ms'))
        spent = spent if spent is not None else _number(delta.get('read_ms'))
        if spent is not None:
            # Windows sums the time of overlapping reads: never more than the whole step.
            shares.append(min(1., spent / 1000 / row['seconds']))
        util = _number((row.get('device_activity') or {}).get('gpu_util_mean_percent'))
        if util is not None:
            busy.append(util)
    if len(shares) < MIN_STEPS or len(busy) < MIN_STEPS:
        return None
    return median(shares) >= DISK_BUSY_SHARE and median(busy) < GPU_BUSY_PERCENT


def judge(rows, *, system, ram_total, power=None, profile=None, planning=None):
    """{'slow_by': 'paging'|'vram_others'|'disk'|'power'|None, 'reads_slowest': bool}, and with vram_others
    'vram_others_gb', what other programs held on the card."""
    steps = _steps(rows if isinstance(rows, list) else [])
    cause = None
    if len(steps) >= MIN_STEPS:
        if paging(steps, system=system, ram_total=ram_total):
            cause = 'paging'
        elif vram_others(steps, system=system, profile=profile, planning=planning):
            cause = 'vram_others'
        elif disk(steps):
            cause = 'disk'
    if cause is None and isinstance(power, dict) and (power.get('battery') or power.get('saver')):
        cause = 'power'
    result = dict(slow_by=cause, reads_slowest=cause == 'disk')
    if cause == 'vram_others':
        result['vram_others_gb'] = round(others_bytes(profile, planning) / 2**30, 1)
    return result


def for_report(engine, gpu_csv, *, system, ram_total, profile=None, planning=None):
    """judge() on a finished request's engine record; never raises (None fields when it cannot tell)."""
    try:
        rows = ((engine or {}).get('sampling_memory') or {}).get('steps')
        if not isinstance(rows, list):
            return dict(slow_by=None, reads_slowest=False)
        rows = [dict(row) for row in rows if isinstance(row, dict)]
        from .monitoring import step_activity
        step_activity(gpu_csv, rows)
        from .env_clean import power_reading
        try:
            power = power_reading()
        except Exception:   # noqa: BLE001
            power = None
        return judge(rows, system=system, ram_total=ram_total, power=power, profile=profile, planning=planning)
    except Exception:   # noqa: BLE001 - a diagnosis never stops a finished request
        return dict(slow_by=None, reads_slowest=False)
