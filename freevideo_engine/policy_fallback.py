"""Requests every placement refuses for want of RAM: run them at the size asked for, slowly, when the system can make
the room by paging other programs out; refuse them as before when it cannot.

choose() offers such a request to policy.REFUSAL_FALLBACKS; this module registers take_shortfall there when it is
imported. The generation path imports it (generate.automatic_profile) before it plans; other callers of the planner
(admission checks, replays) plan without it unless they import it.

The placement is the planner's own for the memory counted: the smallest RAM budget that admits the request, found by
asking the planner, so weights it cannot keep in RAM are read from disk every step and nothing is pinned beyond what
that budget allows. Only RAM refusals are taken; the size, length, steps and every GPU decision stay the planner's,
and a request the GPU refuses keeps its refusal (and the smaller sizes the refusal names) exactly as before.

What is counted is memory other programs hold, bounded as FREEVIDEO_MEMORY_TAKE bounds it: they keep at least
policy.memory_take_floor (the larger of 6 GiB and a fifth of RAM, or FREEVIDEO_MEMORY_TAKE_FLOOR_GIB), and no more is
counted than the page file (Windows: commit headroom beyond free physical RAM) or free swap (Linux) can take, less
1 GiB. Both count together: with FREEVIDEO_MEMORY_TAKE on, what it took already comes off. "Other programs" is
everything the reading does not show as available, so FreeVideo's own processes other than the idle models the
caller credits (resident_process.credit: those are available already) count among them, as they do for
memory_take. The plan records the whole amount in Policy.ram_taken_bytes, which the history's placement choice adds
back to live memory (prediction_policy.select). A machine short of commit headroom has nothing
to page to and stays refused. Unified-memory machines and macOS are left alone.

Off until measured on Windows: FREEVIDEO_REFUSAL_FALLBACK=1 turns it on. A run it plans is watched while it samples
(paging_guard) and stopped, with what fits now, when paging keeps it slow enough to take more than twice its time.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace

from . import policy
from .hardware import GiB

# What is counted moves in steps of this size, so the plan does not depend on a few bytes of a reading.
STEP_BYTES = 256 * 2**20
NOTE_PREFIX = 'Memory fallback:'
_HELD = ContextVar('freevideo_refusal_fallback_held', default=False)


def enabled():
    return (not _HELD.get()
            and os.environ.get('FREEVIDEO_REFUSAL_FALLBACK', '0').strip().lower() in ('1', 'true', 'on', 'yes'))


@contextmanager
def held():
    """Refusals inside stand as they are: the caller has a faster way out to try first (FreeVideo's own idle models
    to release, generate.automatic_profile), and plans again without this once that is spent."""
    token = _HELD.set(True)
    try:
        yield
    finally:
        _HELD.reset(token)


def room(hardware):
    """Bytes of other programs' memory the system can page out for this request (0 when none)."""
    pageable = getattr(hardware, 'ram_pageable', None)
    if (type(pageable) is not int or hardware.system == 'Darwin' or policy.shared_pool(hardware)
            or type(hardware.ram_total) is not int or type(hardware.ram_available) is not int):
        return 0
    others = hardware.ram_total - min(hardware.ram_total, max(0, hardware.ram_available))
    value = min(others - policy.memory_take_floor(hardware.ram_total), pageable - GiB)
    return max(0, value // STEP_BYTES * STEP_BYTES)


def take_shortfall(hardware, refusal, *, canvas=None, stage='generation', **options):
    """The plan at the smallest step of counted memory that admits a request refused for RAM, or None."""
    details = getattr(refusal, 'details', None) or {}
    if not enabled() or 'ram' not in details.get('insufficient', ()):
        return None
    # A RAM capacity the caller set is a ceiling, not a reading to add to.
    if options.get('ram_gib') is not None:
        return None
    limit = room(hardware)
    if limit < STEP_BYTES:
        return None

    def plan(taken):
        trial = replace(hardware, ram_available=hardware.ram_available + taken,
                        ram_pageable=hardware.ram_pageable - taken)
        try:
            return policy._choose_routes(trial, canvas=canvas, stage=stage, **options)
        except policy.ResourceBudgetError:
            return None

    best = plan(limit)
    if best is None:
        return None
    # The smallest step that admits it: the least taken from other programs.
    low, high = 0, limit // STEP_BYTES
    while high - low > 1:
        middle = (low + high) // 2
        found = plan(middle * STEP_BYTES)
        if found is None:
            low = middle
        else:
            high, best = middle, found
    taken = high * STEP_BYTES + best.ram_taken_bytes  # with what memory_take counted on the trial reading
    note = ('%s every placement was refused for want of RAM; this one counts %.2f GiB of other programs\' memory that '
            'the system can move to its page file or swap, keeps the requested size, length and steps, and reads the '
            'weights it cannot keep in RAM from disk every step, so it is slower than with that memory free.'
            % (NOTE_PREFIX, taken / GiB))
    # The plan keeps the machine as measured; its budgets, and ram_taken_bytes, carry what was counted.
    return replace(best, hardware=hardware.to_dict(), notes=list(best.notes) + [note], ram_taken_bytes=taken)


def taken_bytes(profile):
    """The memory a plan from take_shortfall counted (Policy.ram_taken_bytes, from a legacy profile or a policy
    dict), or None for any other plan. Its note tells it from a plan of memory_take alone, which counts too."""
    if not isinstance(profile, dict):
        return None
    policy_row = profile.get('policy') if isinstance(profile.get('policy'), dict) else profile
    notes = policy_row.get('notes')
    taken = policy_row.get('ram_taken_bytes')
    if type(taken) is not int or taken <= 0 or not isinstance(notes, list):
        return None
    return taken if any(isinstance(note, str) and note.startswith(NOTE_PREFIX) for note in notes) else None


if take_shortfall not in policy.REFUSAL_FALLBACKS:
    policy.REFUSAL_FALLBACKS.append(take_shortfall)
