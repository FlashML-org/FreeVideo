"""Geometry-aware resource placement, with local history and measured tuning.

Capacity fields use bytes, CLI sizes use GiB. Predictions are not hard limits or
evidence of measured speed on an untested GPU. A process OOM remains a failure.
"""
from __future__ import annotations
from dataclasses import asdict, dataclass, replace
import contextvars
import math
from .hardware import Hardware, GiB
from .system import HOST_WEIGHT_HEADROOM, weight_cache_headroom, residual_host_headroom, host_staging_growth
import functools
from . import backend_table, tiers, vram_models
# The measured memory tables live in vram_models; their names stay importable from here.
from .vram_models import (  # noqa: F401
    BLOCK_BYTES, ALL_HEADS, ACTIVATION_BY_TOKENS, activation_bytes, REFERENCE_BASE_BYTES, REFERENCE_ROW_BYTES,
    REFERENCE_KEY_BYTES, REFERENCE_QUERY_BYTES, REFERENCE_FIT_ROWS, REFERENCE_FIT_CAPABILITIES, REFERENCE_MARGIN,
    REFERENCE_MARGIN_DEFAULT, AUDIO_ROWS_PER_FRAME, reference_activation_bytes, INT8_GPU_OUTPUT_PEAKS,
    INT8_GPU_OUTPUT_PEAKS_WINDOWS, INT8_GPU_OUTPUT_PEAKS_FULL_TAIL, INT8_GPU_OUTPUT_MARGIN,
    INT8_GPU_OUTPUT_MARGIN_WINDOWS, INT8_GPU_OUTPUT_PEAKS_WINDOWS_LOW, int8_gpu_output_need, FF_STASH_WIDTH,
    SMALL_CANVAS_INT8_WORKSPACE, windows_gpu_output_workspace, linear_statistics_bytes,)


@functools.lru_cache(maxsize=None)
def _vram():
    """The memory model the backend table names for the transformer the planner places."""
    return vram_models.model(backend_table.vram_model('vdn'))


# GPU bytes a request needs beyond resident block weights under the sub-10 GiB
# chunking profile: activations, the block-output cache, the transfer slot, root
# weights and allocator slack. From one complete 1344x768, 243-frame, 8-step run
# on a 12 GiB RTX 4080 Laptop at resident_blocks 9, where reserved VRAM peaked at
# 11.06 GiB; subtracting the nine resident blocks leaves 7.43 GiB. head_chunk 4
# then measured 0.73 GiB more than head_chunk 2 over three warm steps, and this
# keeps a small margin above the sum. window_batch stays at 1 in this band, so
# nothing is added for batched windows.
#
# Use the whole-run peak, not a slope. Reserved VRAM climbs 0.74 GiB per step
# for the first steps and then flattens, so extrapolating three probe steps
# predicted 11.82 GiB against the 11.06 GiB actually measured over eight.
# Compare against reserved rather than allocated: reserved is what occupies the
# device, and expandable segments are unavailable on Windows.
#
# Earlier interrupted runs reported a 5.15 GiB peak and are not evidence: the
# RAM guard stopped them inside the first sampling step, before the peak.
# Measured on Ada only; larger profiles keep their own estimates.
#
# Reference arithmetic for small-memory requests. Larger head groups are
# optimizer candidates; apply them after complete local output comparison.
# Head group and its activation allowance for the band under 10 GiB. Four
# heads cost exactly what two do. Measured on an H200 at three corners of the
# band with the card as the ceiling, changing nothing but the group:
#
#   8 GiB, 243 frames    45.41 -> 37.22 s/step   peak 7.34 GiB both
#   9 GiB, 345 frames    72.11 -> 58.26 s/step   peak 8.34 GiB both
#  10 GiB, 345 frames    56.11 -> 47.31 s/step   peak 9.39 GiB both
#
# Those corners span residual offload on and off, the host attention buffer on
# and off, and 0 to 2 resident blocks, and the peak did not move in any of
# them. The arithmetic bound agrees: a slice is tokens x heads x 128 x 2
# bytes, so doubling the group adds 151 MiB of QKV at 345 frames with all
# three tensors live, against 0.66 GiB of measured spare. That bound is what
# carries this to architectures with no measurement here -- every corner above
# is SM90. This needs no arithmetic of its own -- unlike eight heads, which
# cost 0.00, 0.41 and 0.84 GiB at the same three corners and overran a 10 GiB
# card at 345 frames. That interacts with where the attention outputs live and
# would need its own accounting and more corners than three.
# Eight heads in this band, where the budget covers them. Measured on an
# H200 at 1344x768x243 with the card as the ceiling, changing only the group:
#
#   9 GiB card, budget 8.50    13.03 -> 10.43 s/step   peak 8.34 -> 8.43
#  10 GiB card, budget 9.50    13.00 -> 10.37 s/step   peak 9.33 -> 9.33
#
# So 20% for 0.09 GiB at one corner and nothing at the other. Two corners
# refuse it, and 8.5 GiB is the reserve that reproduces all four: an 8 GiB
# card's 7.50 budget does not reach it, and the group peaked 8.02 there,
# over the card by 0.02 with every window and both chunk sizes. A 10 GiB
# card at 345 frames needs 10.42 after the token scaling below against a
# 9.50 budget, and the group peaked 10.30 there, over by 0.30.
#
# Where the outputs live interacts with this: a 9 GiB card at 345 frames
# stages residuals and outputs on the host, and eight heads did fit there
# at a 8.34 GiB peak. This reserve declines that corner, which costs the
# 15% it measured and keeps one rule for the band. The token axis is under
# measurement and is what would separate them.
#
# The entry is 8.2, not 8.5, because both peaks above were measured with the
# attention outputs on the GPU and GPU_ATTENTION_OUTPUT_BYTES adds that 0.3
# back after selection. Carrying 8.5 here charged it twice, which pushed a
# 9 GiB card's outputs to the host -- and eight heads with host outputs
# measured 102.88 s/step against 13.03, an eightfold loss. A reserve must
# not be able to buy the wider group by giving up the outputs.
SMALL_ACTIVATION_RESERVES = ((8, int(8.2 * GiB)), (4, int(7.6 * GiB)))
# The 8 GiB Windows path need not keep four heads at every token count.
# PRO 6000 full two-pass runs at 9720 first-pass rows measured head 4/8 at
# 11.78/9.81 s per warm step and 3.955/3.957 GiB reserved. At 18144 rows,
# the pair measured 7.72/6.13 s with both reserving 4.328 GiB. Native Windows
# reports 202/203 cover head-4 baselines through 18144 rows. Allow eight only
# in that small-canvas interval through the measured 243 frames, with its
# existing larger workspace allowance and GPU outputs fully funded. References
# count toward the same interval; equal token counts at longer durations do
# not prove that the linear-attention scan workspace remains the same.
# Larger groups can change floating-point rounding; bit identity is not a
# requirement for a measured chunking policy. Sixteen was no faster here.
#
# The ceiling used to be that canvas alone, so one image reference or keyframe
# (1008 rows at 1344x768) put a 10-second first pass back on four heads.
# Native Windows int8, RTX 5060 Ti held to an 8 GiB laptop's 7.14 GB budget,
# 1344x768x243 with one image reference: head 4/8 at 20.90/19.22 s per warm
# first-pass step, 6.39/6.28 GB reserved with the pass cache. With four image
# references (18144 + 4032 rows) eight heads peaked at 6.64 GB reserved, no
# allocator retry and no sample over the local budget.
WINDOWS_SMALL_HEAD8_TOKENS = 18144 + 4 * 1008
WINDOWS_SMALL_HEAD8_FRAMES = 243
# The same interval for Ada and Blackwell reaches 12.25 s (294 frames): the
# 672x384x277 first pass of a 1344x768 11.5 s request measured head 4/8 at
# 22.3/15.5, 19.7/17.6 and 21.6/17.4 s per warm step on an RTX PRO 6000 held to
# an 8 GB laptop's 6.96 GB budget, 3.50 and 3.87 GiB reserved, no allocator
# retry, all without LoRA. Requests with LoRA, Ampere FP8 and the two Windows
# int8 paths above the small canvas (windows_int8_full, windows_int8_staged_head8)
# keep 243, but for the interval below.
WINDOWS_SMALL_HEAD8_LONG_FRAMES = 294
# Int8 without LoRA reaches 15 s, up to the rows measured there. One pass of 384x672 with three picture references on an
# RTX PRO 6000 whose allocator was held to an 8 GB laptop's 7.04 GB, seconds per warm step and GB reserved, five or six
# blocks on the card in each:
#
#   328 frames, 25214 rows   head 4   8.61   5.30        head 8   6.63   5.71       head 8, second slot   5.61   5.71
#   362 frames, 27734 rows   head 4   9.35   5.06        head 8   6.82   5.59
#
# Eight heads held .53 GB more at 362 frames, .06 more than their row share of WINDOWS_INT8_HEAD8_EXTRA; the four-head
# reserve it is added to covers that many times over at these rows. The second slot changed no bit of the video. Half of the weights were read from a fast drive there, with either slot
# count; a slow drive was not measured, so the slot is given only where host memory holds what is copied.
WINDOWS_INT8_HEAD8_LONG_FRAMES = 362
WINDOWS_INT8_HEAD8_LONG_ROWS = 24444 + 2520 + 770
# Int8 without LoRA reaches full resolution at the same frame count. With the
# Windows allocator (no expandable segments; its four-head workspace measured
# 6.15 GiB against 6.18 natively on Windows at the same placement),
# 1344x768x243 with two resident blocks over 16 steps:
#
#   head 4                     17.59 s/step   6.96 GiB reserved
#   head 4, second slot        16.84          7.38
#   head 8                     15.33          8.11
#   head 8, second slot        14.97          8.53
#
# Eight heads hold 1.15 GiB more than four at this length, not the 0.34 the
# token table gives, so the group is charged that much over the four-head
# reserve, in proportion to the rows, and residency pays for it. The second
# transfer slot is one block of the same weights and takes one resident
# block's place. Blocks buy under 1%; both changes together take 16% off the
# step at the four-head footprint. At an 8 GiB laptop's 6.65 GiB budget,
# 960x544x243 went from head 4 with one block (10.37 s/step, 4.68 GiB) to
# head 8 with none (8.43 s, 4.18 GiB).
WINDOWS_INT8_HEAD8_TOKENS = 72576
# Native FP8 (Ada and Blackwell) takes the same rule up to a two-pass first
# pass. On a Blackwell card held to an 8 GiB laptop's 6.48 GiB allocator limit
# with the Windows allocator (no expandable segments), 832x448x243 (26208 rows)
# with two resident blocks and the second slot peaked 4.74 GiB reserved with
# four heads and 5.03 with eight, 0.29 GiB against the 0.42 the rule charges at
# this length.
# Full-resolution FP8 stays on four heads until it is measured.
WINDOWS_FP8_HEAD8_TOKENS = 4 * 9072
WINDOWS_INT8_HEAD8_EXTRA = int(1.15 * GiB)
# Beyond that row count the four-head plan stayed on 12 GB cards although the
# budget covers eight heads. Reserved peak of eight heads and no resident
# block, complete requests with the allocator capped at 10.48 GiB and the
# Windows allocator emulated (no expandable segments), 1344x768:
#
#    72576 rows   7.04 GiB    97776 rows   9.40    107856 rows   10.23
#
# Four heads with two blocks at 97776 rows reserved 8.81 here and 9.31 under
# Windows on an RTX 3060, so 0.5 GiB is added for the Windows allocator and
# compositor. Eight heads charge the larger of the figure below and the plan at
# 72576 rows, which keeps the requirement continuous there and never lower than
# before. Frames do not matter, only rows: the figures come from 243, 328 and
# 360 frames.
WINDOWS_INT8_LONG_HEAD8_TOKENS = 107856
WINDOWS_INT8_LONG_HEAD8_BASE = int(7.54 * GiB)
WINDOWS_INT8_LONG_HEAD8_PER_ROW = .0937 * GiB / 1000
WINDOWS_INT8_HEAD8_AMPERE_EXTRA = int(.3 * GiB)
# Below that band an 8 GiB card stages the residual stream, and the staged
# pass kept four heads. With the Windows allocator (no expandable segments)
# capped at an 8 GiB laptop's 6.65 GiB budget, 1344x768x243 staged with its
# outputs on the GPU and no resident block, steps 2-8 of two alternating pairs:
#
#   head 4    144.2-146.5 s   4.16 GiB allocated   4.32 reserved
#   head 8    129.3-131.5     5.10                 5.35
#
# and 78624 rows peaked at 5.79 GiB reserved with eight. Natively on Windows,
# an RTX 5060 Ti held to that budget took 78.75 s per second-pass step with
# eight heads against 81.8 with four, at 5.95 GB reserved. Eight heads are
# charged the same extra over the Windows staged measurement and its margin,
# not over the lower FP8-derived estimate, which leaves about 0.5 GiB over
# both peaks. Native Windows RTX 3090, held to an RTX 3070's 7.132 GB
# budget, 1344x768x243 with one image reference (552 rows), both passes staged:
#
#   head 4    68.80/68.98 s/step   4.95 GB reserved
#   head 8    65.22                6.25 GB (5.82 GiB)
#
# The first pass with eight heads reserved 2.75 GB. All four runs had no
# allocator retry, OOM or sample over the local budget. Ampere's second-pass
# peak is about 0.28 GiB above the RTX 5060 Ti's 5.95 GB (5.54 GiB), so charge
# another 0.3 GiB at 72576 rows, scaled by rows, to keep the same margin.
WINDOWS_INT8_STAGED_HEAD8_TOKENS = 72576 + 4 * 1008
# Keeping the attention outputs on the GPU instead of in host memory costs this
# much extra peak. See benchmarks/2026-09-15-consumer-capacity-grid.json. Measured at four corners of the band that uses the host
# buffer: 0.15 GiB at 8 GiB/1344x768x243, 0.23 at 8 GiB/1024x1024x243, 0.22 at
# 9 GiB/1344x768x345 and 0.04 at 10 GiB/1344x768x345. Rounded up past the worst
# of those so residency, not the reserve's slack, pays for it.
GPU_ATTENTION_OUTPUT_BYTES = int(.3 * GiB)
# Whole-device peak of running the bottom of the band without residual storage:
# head 4, no resident weights, attention outputs on the GPU. Measured over
# complete eight-step requests on an 8 GiB card at 1344x768x243: 7.68 GiB at
# 32 GiB of RAM and 7.70 at 16 GiB with one window, and 7.69 with four on the
# same card. Rounded up past all three, because what it replaces -- moving the
# residual stream to the host -- measured 2.6 times slower.
SMALL_NO_WEIGHTS_PEAK = int(7.8 * GiB)
# The same path one card size down, with the attention outputs in host memory
# because the budget cannot also cover them on the card. Whole-device peak over
# complete eight-step requests on a 7 GiB card at 1344x768x243: 6.33 GiB at 8,
# 12, 16 and 32 GiB of RAM. The plan streams weights at the first three of
# those and holds them at the last, and the peak did not move, so this is the
# activation path rather than an allocator accident. Rounded up past it by the
# 0.30 GiB of margin the figure above keeps, which also keeps a 6 GiB card out:
# that card fits the same path at 5.90 of its 6.00, and 0.10 GiB is half the
# thinnest margin any Windows request in the field has survived.
SMALL_HOST_OUTPUT_PEAK = int(6.7 * GiB)
SMALL_ACTIVATION_RESERVE = SMALL_ACTIVATION_RESERVES[-1][1]

def memory_take():
    """Whether planning may count memory other programs hold as room for this request (on unless FREEVIDEO_MEMORY_TAKE=0).

    On by default: measured with the same seed, output is bit-identical and each GiB taken is about a GiB fewer read
    from disk every step (first pass 29% faster at 1344x768 5 s on a 16 GB machine); on Windows the system moves the
    other programs' memory to the page file once, before the weights load. On a fast NVMe drive the two about cancel.
    FREEVIDEO_MEMORY_TAKE=0 turns it off. When on, the system is left to move other programs' memory to its page file or
    swap, up to what that can hold (Hardware.ram_pageable), so weights that would be read from disk every step stay
    in RAM; programs keep a floor of their memory (memory_take_floor). Where memory was taken, the RAM reserve drops to
    its minimum and the host allowance under an 8 GiB budget follows the measured line instead of the fixed 8 GiB.
    """
    import os
    if _MEMORY_TAKE_OFF.get():
        return False
    return os.environ.get('FREEVIDEO_MEMORY_TAKE', '1').strip().lower() not in ('0', 'false', 'off', 'no')


# Set for the rest of a request whose run with memory taken was stopped by paging (paging_guard): its retry is planned
# as if taking were off (adaptive.next_placement, generate). A context variable, so a resident process's next request
# takes again.
import contextvars
_MEMORY_TAKE_OFF = contextvars.ContextVar('memory_take_off', default=False)


def memory_take_off():
    """Plan without taking until the returned token is given to memory_take_on(token)."""
    return _MEMORY_TAKE_OFF.set(True)


def memory_take_on(token):
    _MEMORY_TAKE_OFF.reset(token)


def memory_take_floor(ram_total):
    """Memory left to the system and other programs when taking: FREEVIDEO_MEMORY_TAKE_FLOOR_GIB, else the larger of
    6 GiB and a fifth of the machine's RAM."""
    import os
    try:
        value = float(os.environ.get('FREEVIDEO_MEMORY_TAKE_FLOOR_GIB', ''))
        if math.isfinite(value) and value >= 0:
            return int(value * GiB)
    except ValueError:
        pass
    return max(6 * GiB, ram_total // 5)


# The most one request takes while this machine has no measurement of its own (memory_take_cap). Moving other
# programs' memory to the page file is a one-time wait before the weights load (about 24-38 s per GiB measured on a
# 126 MB/s drive), paid back by about a GiB less read every step; a 32 GB machine would otherwise take 15 GiB, a wait
# not measured.
MEMORY_TAKE_CAP = 8 * GiB
# That wait per GiB at the slower end, and the drive it was measured on: scaled by a machine's own read rate, since the
# page file is written to the same kind of drive the weights are read from.
TAKE_TRANSITION_SECONDS_PER_GIB = 38.
TAKE_TRANSITION_DRIVE_BYTES_PER_SECOND = 126e6
# What this machine's last complete request at the same size measured (generate sets it from the resource history; see
# take_evidence): its RAM budget, the read time per step the GPU waited for, the drive's read rate and the steps.
_TAKE_EVIDENCE = contextvars.ContextVar('memory_take_evidence', default=None)


def take_evidence(rows, width, height, frames):
    """The newest resource-history row of this size with a read measurement, as memory_take_cap reads it; else None."""
    for row in reversed(rows or []):
        geometry, observation = row.get('geometry') or {}, row.get('observation') or {}
        exposure, budget = observation.get('read_exposure'), (row.get('config') or {}).get('inference_ram_budget_gb')
        if (isinstance(exposure, dict) and type(budget) in (int, float) and math.isfinite(budget) and budget > 0
                and (geometry.get('width'), geometry.get('height'), geometry.get('frames')) == (width, height, frames)):
            return dict(exposure, ram_budget_bytes=int(budget * 1e9))
    return None


def memory_take_cap(free_ram):
    """The most this request takes beside `free_ram`: what pays back on this machine, MEMORY_TAKE_CAP until measured.

    Each GiB taken is about a GiB fewer read from the drive every step (5 GiB taken read 5.3 GiB less per step), which
    saves time only while the GPU waits for those reads. So the last request of this size decides, through the RAM
    budget it had. When its GPU did not wait, its reads were hidden behind compute: this request takes only up to that
    budget again, and no more than MEMORY_TAKE_CAP for it, since how much of that budget the reads needed is not known.
    When it waited, the take grows by the bytes the drive reads in that wait, since keeping them in RAM ends it; that
    growth must pay back the one-time page-out (TAKE_TRANSITION_SECONDS_PER_GIB at this drive's rate) within the
    request's steps, which five or more steps do at any drive speed, since both scale with it. A request that takes
    keeps MIN_RAM_RESERVE_GIB in reserve, so its budget is that much below free plus taken.
    """
    evidence = _TAKE_EVIDENCE.get()
    if not isinstance(evidence, dict):
        return MEMORY_TAKE_CAP
    budget, waited, rate, steps = (evidence.get(key) for key in (
        'ram_budget_bytes', 'exposed_seconds_per_step', 'read_bytes_per_second', 'steps'))
    if (type(budget) is not int or budget <= 0 or type(steps) is not int or steps <= 0
            or any(type(value) not in (int, float) or not math.isfinite(value) for value in (waited, rate))
            or waited < 0 or rate <= 0):
        return MEMORY_TAKE_CAP
    restore = min(MEMORY_TAKE_CAP, max(0, budget + int(MIN_RAM_RESERVE_GIB * GiB) - free_ram))
    if waited and steps * GiB / rate > TAKE_TRANSITION_SECONDS_PER_GIB * TAKE_TRANSITION_DRIVE_BYTES_PER_SECOND / rate:
        return restore + int(waited * rate)
    return restore


def memory_taken(hardware, ram_total, free_ram):
    """Bytes of other programs' memory this request may count on (0 unless memory_take()), at most memory_take_cap()."""
    pageable = getattr(hardware, 'ram_pageable', None)
    if not memory_take() or type(pageable) is not int or shared_pool(hardware):
        return 0
    return max(0, min(ram_total - free_ram - memory_take_floor(ram_total), pageable - GiB, memory_take_cap(free_ram)))


def windows_no_weights():
    """Whether Windows takes the no-weights route of the small band (outputs on the card, see below), as Linux does.

    It was Linux-only because WDDM backs an over-full card with system memory instead of failing. Windows requests
    now run under an allocator ceiling at the live local budget (gpu_budget.allocator_ceiling), so a step that does not
    fit should fail as an out-of-memory error, which the retry ladder (adaptive.next_placement) recovers from, instead
    of spilling. That has not been measured on a Windows card yet, so the route stays off there unless
    FREEVIDEO_WINDOWS_NO_WEIGHTS=1 turns it on, for those measurements.
    """
    import os
    if _WINDOWS_NO_WEIGHTS_OFF.get():
        return False
    return os.environ.get('FREEVIDEO_WINDOWS_NO_WEIGHTS', '0').strip().lower() in ('1', 'true', 'on', 'yes')


# Set while choose() asks again without the Windows no-weights routes (see choose).
_WINDOWS_NO_WEIGHTS_OFF = contextvars.ContextVar('windows_no_weights_off', default=False)


# Residency ceiling. Blocks held on the GPU do not buy time, and past a
# point they cost it. Measured at the same cap and geometry, changing only
# how many blocks are held:
#
#   24 GiB cap   29 blocks  9.24 s/step  peak 22.11 GiB
#                 8 blocks  9.20 s/step  peak 16.61 GiB   -0.4%, frees 5.50
#   32 GiB cap   48 blocks  9.28 s/step  peak 29.75 GiB
#                 8 blocks  9.15 s/step  peak 16.61 GiB   -1.3%, frees 13.14
#
# Holding all 50 and dropping prefetch to afford them was worse still: 9.206 s
# at 31.95 GiB against 9.047 s at 30.22 GiB for 44 plus prefetch. Streaming
# the remainder moved 19.3 GiB in 0.44 s of a 72 s request over a link
# measured at 47.7 to 54.1 GB/s, so the transfers are not the cost; the
# resident copies are. Hold the smallest number that was measured, and spend
# nothing further on memory that buys no time.
# See benchmarks/2026-09-15-consumer-capacity-grid.json.
# Blocks the GPU holds when host RAM does not need it to hold more. Zero is
# not measured, so keep the smallest count that is.
RESIDENT_TARGET = 8

# Above this the resident copies displace nothing useful, so it bounds the
# VRAM-side arithmetic before host RAM narrows it further.
RESIDENT_VRAM_CEILING = 44
# Extra card memory the whole stack needs beyond the table's activations: the
# 1280x704 run peaked 0.5 GiB above the plan, and one more GiB stays free.
WHOLE_STACK_MARGIN = int(1.5 * GiB)

# A streamed transformer uses one device transfer slot without prefetch.  The
# read-ahead slot adds one prepared block (BLOCK_BYTES) and lets host staging
# overlap the previous block's compute.  The old 14 GiB gate left the lower
# part of the 16 GiB Windows tier (for example a 13.7 GiB live budget) on the
# synchronous path even though that tier still has enough allocator headroom
# for the second slot.  Keep the 12 GiB tier unchanged; its measured budget
# is 11.5 GiB and remains below this threshold.
PREFETCH_GPU_BUDGET = int(13.5 * GiB)


def prefetch_for_budget(gpu_budget, *, twelve=False, ampere=False, system='Linux'):
    """Whether a second weight transfer slot fits the selected GPU budget.

    Windows also takes it at 13.5--14 GiB. Residency below includes the second
    device slot in its complete token-scaled workspace; this never spends an
    unaccounted extra block.
    """
    # This extra lower-16-GiB rule was measured on Windows WDDM.  Linux has
    # different page-cache and allocator behaviour, so do not silently apply
    # a Windows-only transfer overlap threshold there.  The established
    # high-capacity and Ampere paths below remain cross-platform.
    #
    # The band was first opened for low-RAM hosts and then for the Windows
    # Blackwell card it was measured on. Nothing in it depends on either: the
    # slot is one block of the same weights, charged to the same workspace,
    # and every architecture takes it from 14 GiB, so a 16 GB card whose
    # desktop held 0.2 GiB more lost it. Without the slot each streamed layer
    # is copied between two layers' compute, adding its transfer to the step.
    # The checks in choose() still give the slot up before it displaces a
    # layer the host would otherwise retain or the workspace itself.
    return (gpu_budget >= 14 * GiB
            or (gpu_budget >= PREFETCH_GPU_BUDGET and system == 'Windows')
            or (twelve and ampere))




# Windows takes groups wider than sixteen only up to this many rows: the
# largest token count at which they were measured there (see choose()).
WINDOWS_WIDE_GROUP_TOKENS = 18144





def reference_fit(canvas, rows, budget, *, head, window_batch, resident, prefetch, block_bytes, needed=0):
    """(head, window_batch, resident, prefetch) for a reference request, never above what was planned.

    Cheapest first, as measured: a smaller window batch costs nothing (15.45
    against 15.70 s/step at 16 pictures), fewer resident blocks next to nothing,
    a narrower head group about 5% per halving. The `needed` blocks are the ones
    host memory cannot take: giving those up would reread them from disk every
    step, so the head group narrows first. Where nothing fits the estimate the
    smallest plan is returned and the request is still attempted.
    """
    batches = [n for n in (window_batch, 2, 1) if n <= window_batch]
    heads = [head] + [n for n in (28, 16, 8, 4) if n < head]
    for floor in (min(needed, resident), 0):
        for group in heads:
            for batch in batches:
                held = (resident + bool(prefetch)) * block_bytes
                if _vram().reference(canvas, rows, group, batch) + held <= budget:
                    return group, batch, resident, prefetch
            room = budget - _vram().reference(canvas, rows, group, 1)
            if room >= floor * block_bytes:
                slot = bool(prefetch) and room >= (floor + 1) * block_bytes
                return group, 1, min(resident, int((room - slot * block_bytes) // block_bytes)), slot
    return heads[-1], 1, 0, False


# Host memory the text encoder holds while it runs, which happens before the
# transformer is placed at all and was not modelled here. Measured on an H200
# at three GPU budgets, after its weights reach the device and its consumed
# checkpoint pages are released:
#
#   GPU budget  6.45 GiB   2.33 GiB resident = 1.94 anonymous + 0.39 mapped
#   GPU budget  9.50 GiB   3.46 GiB          = 3.07 + 0.39
#   GPU budget   120 GiB   2.91 GiB          = 2.52 + 0.39
#
# Before that release the same measurements were 7.82, 6.10 and 9.44 GiB,
# almost all of it clean page cache the transfer walked through. A guard that
# credits clean pages sees past it; a hard cgroup or commit limit does not
# wait for reclaim, and a 10 GiB limit killed the encoder at 9.84 GiB with no
# disk read recorded, before a single sampling step. Rounded up past the
# largest of the three.
#
# The encoder and the transformer never run at once -- the encode child exits
# before sampling -- so this is a floor on admission, not an addition to the
# request's budget. Cached or preencoded conditioning skips the encoder
# entirely and this does not apply.
ENCODER_HOST_BYTES = int(3.6 * GiB)
# The host floor for the video stage is 4 GiB. On Linux, freed VAE-load
# temporaries are returned to the OS (ram.release_freed_heap), which took the
# measured 1344x768/10 s anonymous peak from 4.8 to 3.5 GiB; full runs passed
# with 4.0, 4.5 and 5.0 GiB of RAM. There the floor is the encoder floor, so one
# request is not admitted for the video stage and then refused for the encoder
# in front of it. Windows and macOS do not run that trim and keep 4 GiB.
VIDEO_HOST_BYTES = 4*GiB
LINUX_VIDEO_HOST_BYTES = ENCODER_HOST_BYTES

# Residual placement keeps the same head/FF/projection kernels. Full-capacity
# qualification and its platform scope are recorded in docs/POLICY.md. This
# lower estimate applies only when the original small path cannot fit; spare
# memory on larger cards must not trigger additional residual transfers.
RESIDUAL_ACTIVATION_RESERVE = int(6.4 * GiB)

# What that path actually needed on the card that was refused for wanting 6.4.
# An RTX PRO 6000 request was refused at a 6.267 GiB budget, 0.133 short. Run
# there with the plan this branch builds -- staging on, attention outputs in
# host memory, no resident blocks -- it completed all eight steps at 36.86
# s/NFE with a 5.246 GiB sampling Torch reserved peak and a 6.712 GiB
# whole-device NVML peak, of which 0.533 is the MPS server's own allocation:
# 6.179 GiB of client memory against a 6.267 budget. So the refusal was a
# false negative by about 0.2 GiB, and admission is separated from the reserve
# the plan is then built with, which stays at 6.4 so no already-admitted card
# changes placement.
#
# Linux only, like every other measurement in this band. The same run has not
# been done on native Windows, where exceeding the card is a silent WDDM spill
# rather than an error, and 0.09 GiB of measured margin is not enough to
# assume it. benchmarks/pro6000-verification/results-pro6000.md.
RESIDUAL_ADMISSION_FLOOR = int(6.25 * GiB)
# Every floor above is an estimate, and estimates choose a placement; they do not refuse. A generation that has nothing of its
# own left to release tries the leanest placement down to this budget, and a real shortage on the card ends it
# (allow_capacity_trial). Under it one transformer block, its successor and the work beside them have no room at all.
TRIAL_GPU_FLOOR = 2 * GiB
# The same for system memory (allow_host_trial). The budget is what is free less a reserve for other programs, so being short
# of it is not being short of memory. A trial locks none of the model's blocks and reads them from disk (the fast mode's own
# matrices look at what is free: fast_tier_runtime.room_to_lock); the guards of the running request (system.TRIAL_EMERGENCY_BYTES,
# paging_guard) end it when what is really free runs out. Under this neither the text encoder nor one block beside the
# libraries has room.
TRIAL_HOST_FLOOR = 2 * GiB



# Report 243, B200 on pinned OpenVDN/Diffusers, int8, cudnn/torch-flash,
# native allocator, 1088x1920x362 + 2040 reference rows (220320 effective
# tokens), staged residual, grouped host outputs, stream, no resident block,
# window 4, FF 2048 / projection 1024. One cold and two warm refinement steps
# at the same 10 GiB cap: head 4/2 allocated peaks 7.309/6.797 GiB; the largest
# paired-step widening cost was 601331200 bytes (0.56003 GiB, the cold step).
# That is 2729.35 bytes per effective token, scaled below without rounding down.
# Reserved peaks were 8.342/8.736 GiB: pool layout is not live activation cost.
# At a shared 14 GiB cap, allocated was 7.313/6.797 (delta 0.516 GiB), but
# reserved was 10.299/8.693 (delta 1.605 GiB). The 0.56003 paired-step bound
# covers both caps; the reserved delta must not become an activation slope.
# See benchmarks/report243-b200. B200 absolute peaks are NOT Windows/sage2
# peaks. Charge only its measured widening delta over the existing Windows
# staged envelope, with the same 0.5 GiB allocator margin used above. Report
# 243's allocator fell from its 10.69 GiB plan to 10.00 GiB before refinement;
# a plan's budget is only an upper bound on that live allocator ceiling.
# Do not extrapolate this correction below its measured token count: smaller
# Windows staging requests already have completed head-4 capacity evidence.
WINDOWS_INT8_CPU_HEAD_TOKENS = 220320
WINDOWS_INT8_CPU_HEAD4_EXTRA = 601331200


def windows_int8_cpu_output_need(tokens, canvas=None):
    """Head-4 staged Windows envelope including measured widening and margin.

    A starting estimate for this large-token route, not B200/Windows capacity
    equivalence. None preserves the smaller, independently qualified paths.
    """
    if tokens is None or tokens < WINDOWS_INT8_CPU_HEAD_TOKENS:
        return None
    adjustment = int(4.6 * GiB * (tokens / (72 * 1008) - 1.))
    staged = max(decoder_workspace(canvas),
                 RESIDUAL_ACTIVATION_RESERVE + adjustment - _vram().ff_stash_bytes(tokens))
    extra = (WINDOWS_INT8_CPU_HEAD4_EXTRA * tokens + WINDOWS_INT8_CPU_HEAD_TOKENS - 1) // WINDOWS_INT8_CPU_HEAD_TOKENS
    return staged + extra + _vram().int8_output_margin(windows=True)


def windows_int8_refinement_head_need(engine, canvas, *, windows=False, lora=False):
    """The measured envelope only for the eligible Windows refinement route."""
    if (not windows or lora or engine.get('linear_compute') != 'int8' or engine.get('head_chunk') != 4
            or not engine.get('residual_offload') or not engine.get('attention_cpu_outputs')
            or not engine.get('grouped_attention_outputs') or not engine.get('stream_weights')
            or engine.get('resident_blocks') != 0):
        return None
    from .two_pass import placement_tokens
    return windows_int8_cpu_output_need(placement_tokens(canvas), canvas)


def windows_int8_refinement_heads(engine, canvas, allocator_limit, *, windows=False, lora=False):
    """Pass-local narrowing when Windows's allocator shrank since planning."""
    if type(allocator_limit) is not int or allocator_limit <= 0:
        return None
    need = windows_int8_refinement_head_need(engine, canvas, windows=windows, lora=lora)
    return {'head_chunk': 2} if need is not None and need > allocator_limit else None


MIN_GPU_RESERVE_GIB = .2
# The smallest default RAM growth headroom a Windows foreground request may be
# admitted with: the floor Linux already uses.
MIN_RAM_RESERVE_GIB = 1.




# Unified-memory architectures are ARM computers; their placement has no measurement behind this reserve. The CPU
# architecture itself is not part of the hardware, so the compute capability stands in for it: a Windows ARM computer
# with a separate card is not told apart from x86 and takes the reserve too, which only keeps fewer blocks resident.
UNIFIED_MEMORY_ARCHITECTURES = ('blackwell-unified', 'blackwell-tegra')
# Budgets above this have no measured workspace fit and reserve the statistics tensor separately.
WINDOWS_STATISTICS_RESERVE_FROM = 18 * GiB




# The refusals that rest on an estimate of the card's memory alone: such a request may be tried (allow_capacity_trial).
ESTIMATED_GPU_REQUIREMENTS = ('estimated_working_set', 'estimated_floor')


def trial_options(error, tried):
    """The options that let a refused request be tried, on top of those tried already; None when the refusal stands."""
    options = dict(tried)
    for name in error.details['insufficient']:
        if name == 'ram':
            options['allow_host_trial'] = True
        elif options.get('allow_capacity_trial') or error.details.get('gpu_requirement') in ESTIMATED_GPU_REQUIREMENTS:
            options['allow_capacity_trial'] = True
        else:
            return None
    return options if options != tried else None


def choose_or_try(hardware, *, may_try=lambda error: True, planner=None, **options):
    """(plan, the first refusal or None): the plan of choose, or the leanest one to try where only estimates refuse it."""
    tried, refusal = {}, None
    while True:
        try:
            return (planner or choose)(hardware, **options, **tried), refusal
        except ResourceBudgetError as error:
            more = trial_options(error, tried)
            if more is None or not may_try(error):
                raise
            tried, refusal = more, refusal or error


class ResourceBudgetError(ValueError):
    """A rejected plan with the exact capacities, reserves and shortfalls."""
    def __init__(self, hardware, gpu_total, ram_total, free_gpu, free_ram, reserve_gpu, reserve_ram,
                 *, gpu_minimum_bytes=5*GiB, gpu_requirement=None, canvas=None,
                 ram_minimum_bytes=4*GiB, ram_requirement=None, gpu_reserve_explicit=False):
        self.details = dict(gpu=hardware.gpu_name, system=hardware.system,
            gpu_total_bytes=hardware.vram_total, gpu_capacity_bytes=gpu_total,
            gpu_available_bytes=free_gpu, gpu_reserve_bytes=int(reserve_gpu * GiB),
            gpu_budget_bytes=free_gpu-int(reserve_gpu * GiB), gpu_minimum_bytes=gpu_minimum_bytes,
            ram_total_bytes=hardware.ram_total, ram_capacity_bytes=ram_total,
            ram_available_bytes=free_ram, ram_reserve_bytes=int(reserve_ram * GiB),
            ram_budget_bytes=free_ram-int(reserve_ram * GiB), ram_minimum_bytes=ram_minimum_bytes,
            cgroup_ram_limit_bytes=hardware.cgroup_ram_limit,
            ram_physical_available_bytes=hardware.ram_physical_available,
            ram_commit_available_bytes=hardware.ram_commit_available)
        # One pool (resource_budget): the GPU's usable figure is what is left after the host's share and reserve.
        host_share = UNIFIED_HOST_BYTES + int(reserve_ram * GiB) if shared_pool(hardware) else 0
        if host_share:
            self.details.update(gpu_budget_bytes=self.details['gpu_budget_bytes'] - host_share, unified_host_share_bytes=host_share)
        failed = [name for name in ('gpu', 'ram')
                  if self.details[name+'_budget_bytes'] < self.details[name+'_minimum_bytes']]
        self.details['insufficient'] = failed
        # A reserve the user set, and which alone keeps the request out: the
        # automatic reserve would leave enough. Said in the refusal so the
        # setting is named instead of looking like a shortage of memory.
        automatic = int(automatic_gpu_reserve_gib(hardware.system == 'Windows', free_gpu) * GiB)
        automatic_budget = free_gpu - automatic - host_share
        self.details['gpu_reserve_explicit'] = bool(gpu_reserve_explicit)
        if ('gpu' in failed and gpu_reserve_explicit and int(reserve_gpu * GiB) > automatic
                and automatic_budget >= gpu_minimum_bytes):
            self.details['gpu_budget_with_automatic_reserve_bytes'] = automatic_budget
        for name in ('gpu', 'ram'):
            self.details[name+'_shortfall_bytes'] = max(
                0, self.details[name+'_minimum_bytes'] - self.details[name+'_budget_bytes'])
        if gpu_requirement is not None:
            self.details['gpu_requirement'] = gpu_requirement
        if ram_requirement is not None:
            self.details['ram_requirement'] = ram_requirement
        # The geometry belongs to the refusal, not to whichever of the two
        # budgets happened to fail: a VRAM refusal is the one a user most
        # needs it for, because the way out is a smaller request.
        self.details['geometry'] = dict(canvas) if canvas is not None else None
        lines = ['FreeVideo resource planning could not admit this request: ' + ', '.join(name.upper() for name in failed),
                 'GPU: %s (%s)' % (hardware.gpu_name, hardware.system)]
        if ram_requirement == 'text_encoder_host':
            lines.append('The text encoder holds %.2f GiB of host memory while it runs, and this '
                         'machine offers %.2f GiB. It runs before sampling, so the request would '
                         'stop there. Reuse cached text conditioning, or supply it preencoded, '
                         'and the encoder is not loaded at all.'
                         % (self.details['ram_minimum_bytes'] / GiB,
                            self.details['ram_budget_bytes'] / GiB))
        if ram_requirement == 'host_staging':
            lines.append('At this size the video is made with its attention outputs and residuals held in host memory, '
                         'which needs about %.2f GiB of RAM, and this machine offers %.2f GiB. With less, the run '
                         'would stop part-way, after most of its time was spent. A smaller size or a shorter length '
                         'needs less.' % (self.details['ram_minimum_bytes'] / GiB, self.details['ram_budget_bytes'] / GiB))
        if gpu_requirement in ESTIMATED_GPU_REQUIREMENTS:
            lines.append('The smallest-profile VRAM estimate includes activations, fixed weights and '
                         'transfer/work buffers, with CPU residual staging and no resident transformer blocks. '
                         'This is a planning estimate, not a measured OOM.')
            if canvas is not None:
                lines.append('Request: %d x %d, %d frames (%.3f s); %d video tokens, %d reference tokens.' %
                             (canvas['width'], canvas['height'], canvas['frames'], canvas['frames']/24,
                              canvas['video_tokens'], canvas.get('reference_video_tokens', 0) +
                              canvas.get('reference_audio_tokens', 0)))
        if host_share:
            lines.append('The GPU and the host share one memory pool: VRAM and RAM below are the same %.2f GiB, and the '
                         'usable VRAM leaves the host %.2f GiB of it.' % (free_gpu / GiB, host_share / GiB))
        lines += self._budget_lines('gpu', 'VRAM') + self._budget_lines('ram', 'RAM')
        if hardware.ram_commit_available is not None and hardware.ram_physical_available is not None:
            lines.append('Windows reports %.2f GiB of free physical RAM and %.2f GiB of commit headroom.' %
                         (hardware.ram_physical_available / GiB, hardware.ram_commit_available / GiB))
        lines.append('Available memory includes validated idle-cache credit, if present. Resolution, frames and steps were not reduced.')
        super().__init__('\n'.join(lines))

    def _budget_lines(self, name, label):
        lines = ['%s: %.2f GiB available, %.2f GiB reserved for system growth, '
                 '%.2f GiB usable; minimum %.2f GiB. Capacity %.2f / %.2f GiB.' %
                 (label, self.details[name+'_available_bytes']/GiB,
                  self.details[name+'_reserve_bytes']/GiB, self.details[name+'_budget_bytes']/GiB,
                  self.details[name+'_minimum_bytes']/GiB, self.details[name+'_capacity_bytes']/GiB,
                  self.details[name+'_total_bytes']/GiB)]
        if self.details[name+'_shortfall_bytes']:
            lines.append('%s shortfall: %.2f GiB.' % (label, self.details[name+'_shortfall_bytes']/GiB))
        if name == 'gpu' and 'gpu_budget_with_automatic_reserve_bytes' in self.details:
            lines.append('Reserved VRAM is set to %.2f GiB; with the automatic reserve this request would have '
                         '%.2f GiB usable. Set Reserved VRAM to automatic to use it.' %
                         (self.details['gpu_reserve_bytes']/GiB,
                          self.details['gpu_budget_with_automatic_reserve_bytes']/GiB))
        return lines

    def withdraw_automatic_reserve(self):
        """The automatic reserve was offered on the floor of the check that refused, and the whole request does not start with it."""
        before = '\n'.join(self._budget_lines('gpu', 'VRAM'))
        del self.details['gpu_budget_with_automatic_reserve_bytes']
        self.args = (self.args[0].replace(before, '\n'.join(self._budget_lines('gpu', 'VRAM')), 1),) + self.args[1:]

    def state_free_vram_needed(self, needed):
        """Say the minimum and the shortfall from the free VRAM the whole request needs.

        The check that refused compares with its own floor, which the first of several checks reaches at the same
        few GiB however long the video is: a request four times too large was said to miss by 0.43 GiB. The floor
        stays in the details; nothing is planned from these figures once the refusal is raised.
        """
        details = self.details
        minimum = needed - (details['gpu_available_bytes'] - details['gpu_budget_bytes'])
        details['gpu_free_needed_bytes'] = needed
        if minimum <= details['gpu_minimum_bytes']:
            return
        before = '\n'.join(self._budget_lines('gpu', 'VRAM'))
        details.update(gpu_refusing_minimum_bytes=details['gpu_minimum_bytes'], gpu_minimum_bytes=minimum,
                       gpu_shortfall_bytes=max(0, minimum - details['gpu_budget_bytes']))
        self.args = (self.args[0].replace(before, '\n'.join(self._budget_lines('gpu', 'VRAM')), 1),) + self.args[1:]

    def name_pixel_head(self, canvas):
        """The fast mode's sampling fits and its pixel head does not: say so, with the two ways out."""
        self.details['gpu_requirement'] = 'fast_mode_decode'
        line = ('Fastest mode: sampling fits, but its pixel head, which decodes the video after sampling, needs '
                '%.2f GiB of VRAM for %d x %d, %d frames. Use the light level, or a shorter video. This is a planning '
                'estimate from measured peaks, not a measured OOM.'
                % (pixel_head_least_bytes(canvas) / GiB, canvas['width'], canvas['height'], canvas['frames']))
        self.args = ((self.args[0] + '\n' if self.args else '') + line,)

    def add_own_memory(self, own):
        """Say how much of the physical RAM already taken is FreeVideo's own."""
        self.details.update(own)
        parts = []
        if 'own_private_working_set_bytes' in own:
            partial = own.get('own_unreadable_processes', 0)
            parts.append('FreeVideo\'s generation processes hold %s%.2f GiB of private physical RAM (%d processes%s)' %
                         ('at least ' if partial else '', own['own_private_working_set_bytes'] / GiB,
                          own.get('own_processes', 0), ', %d unreadable' % partial if partial else ''))
        if 'resident_private_working_set_bytes' in own:
            parts.append('FreeVideo\'s resident worker holds %.2f GiB' % (own['resident_private_working_set_bytes'] / GiB))
        if 'host_private_working_set_bytes' in own:
            parts.append('the largest process above the generation process holds %.2f GiB' % (own['host_private_working_set_bytes'] / GiB))
        if parts:
            parts[0] = parts[0][0].upper() + parts[0][1:]
            self.args = ('%s\n%s.' % (self.args[0], '; '.join(parts)),)


class CardRanOut(ResourceBudgetError):
    """A request tried below the planner's estimates (allow_capacity_trial, allow_host_trial) that really ran out of the
    card's or the computer's memory, with the smaller ones the planner admits; details as a refusal's, so the page offers
    them the same way."""

    def __init__(self, rows, name='gpu'):
        self.details = {'insufficient': [name], name + '_requirement': 'ran_out', 'alternatives': rows}
        # Out of system memory it is told as the memory guard tells it: the request was running and was stopped.
        said = ('FreeVideo resource planning could not admit this request: GPU\nIt was tried with the leanest placement, and the '
                'graphics card ran out of memory.' if name == 'gpu' else
                'RAM guard: system_or_commit_pressure. The request was tried with the leanest placement, and the computer ran out '
                'of memory.')
        ValueError.__init__(self, said + ('\n' + describe_alternatives(rows) if rows else ''))


def feasible_alternatives(hardware, canvas, **options):
    """Smaller requests this machine can plan now, for a refusal to name.

    The longest video at the requested size, and the requested length at the
    largest of the smaller pixel targets (from 24 megapixels down to 0.5)
    that fits; each one admitted by this same planner, never estimated
    separately.
    """
    from .geometry import geometry
    # Everything the request says beside its size and length goes with every candidate (its fastest mode, its references,
    # its steps): one left out would be checked as another request, and the size named here refused again.
    keep = {key: value for key, value in canvas.items()
            if key not in geometry(canvas['width'], canvas['height'], frames=canvas['frames']) and key != 'sampling_plan'}

    def fits(width, height, frames):
        try:
            candidate = dict(geometry(width, height, frames=frames), **keep)
            if canvas.get('early_reference') is not None and canvas.get('sampling_plan'):
                from .two_pass import plan
                sampling = canvas['sampling_plan']
                candidate['sampling_plan'] = plan(candidate, sampling['enabled'], canvas.get('task', 't2va'),
                    base_steps=sampling['base_steps'], refine_steps=sampling['refine_steps'] or 3,
                    staged=sampling.get('staged', False), scale=sampling.get('scale', 2),
                    made_for=sampling.get('made_for'), own_points=sampling.get('own_points', False))
            choose(hardware, **dict(options, canvas=candidate))
            return True
        except (ResourceBudgetError, ValueError):
            return False

    return smaller_requests(canvas['width'], canvas['height'], canvas['frames'], fits)


def offered(frames):
    """The length named for `frames`, to a tenth of a second and never above it: asked for again, a length rounded up
    is one step of frames longer, and that is refused."""
    return math.floor(frames / 24 * 10 + 1e-9) / 10


def smaller_requests(width, height, frames, fits):
    """The smaller requests feasible_alternatives describes, each admitted by `fits(width, height, frames)`."""
    result = []
    lengths = [n for n in range(39, frames, 17)]
    low, high, best = 0, len(lengths) - 1, None
    while low <= high:
        middle = (low + high) // 2
        if fits(width, height, lengths[middle]):
            best, low = lengths[middle], middle + 1
        else:
            high = middle - 1
    if best is not None:
        result.append(dict(kind='shorter', width=width, height=height, frames=best, seconds=offered(best)))
    ratio = width / height
    for megapixels in (24., 16., 12., 8., 6., 4., 3., 2., 1.5, 1., .75, .5):
        area = megapixels * 1024 * 1024
        smaller_width = max(256, int(round((area * ratio) ** .5 / 32)) * 32)
        smaller_height = max(256, int(round((area / ratio) ** .5 / 32)) * 32)
        if smaller_width * smaller_height >= width * height:
            continue
        if fits(smaller_width, smaller_height, frames):
            result.append(dict(kind='smaller', width=smaller_width, height=smaller_height, frames=frames,
                               seconds=offered(frames)))
            break
    return result


def describe_alternatives(rows):
    """One parseable line for logs, reports and the error panel."""
    return 'Fits now: ' + '; '.join('%dx%d %s %.1f s' % (row['width'], row['height'],
                                     'up to' if row['kind'] == 'shorter' else 'at', row['seconds'])
                                     for row in rows) + '.'


LARGEST_CARD_BYTES = 128 * GiB  # the largest card a refusal looks at for what a request needs


def _planned_stages(options):
    """The stage that refused, and the video stage that follows it."""
    return [options, *([{key: value for key, value in options.items() if key != 'stage'}] if 'stage' in options else [])]


def starts_with_automatic_reserve(hardware, **options):
    """Whether this request, refused with the reserve the user set, starts with the automatic one."""
    try:
        for each in _planned_stages({key: value for key, value in options.items() if key != 'gpu_reserve_gib'}):
            choose(hardware, **each)
    except (ResourceBudgetError, ValueError):
        return False
    return True


def free_vram_needed(hardware, *, larger_card=False, **options):
    """The free VRAM this refused request would start with, for the refusal to say; None if freeing VRAM is not enough.

    `larger_card`: what it would need free on a card with more memory, where this one is too small even when empty; None
    where the empty card is refused for the RAM as well: with that freed, this card may do.

    The minimum printed with a refusal is the one of the path that refused, and
    a larger path above it can have a larger one: freeing up to the printed
    figure then gets a second refusal. So ask this same planner, for the stage
    that refused and for the video stage that follows it.
    """
    if shared_pool(hardware):
        return None
    stages = _planned_stages(options)

    def starts(free):
        trial = replace(hardware, vram_free=free, vram_total=max(hardware.vram_total, free))
        try:
            for each in stages:
                choose(trial, **each)
        except (ResourceBudgetError, ValueError):
            return False
        return True

    if larger_card:
        try:
            for each in stages:
                choose(replace(hardware, vram_free=hardware.vram_total), **each)
        except ResourceBudgetError as error:
            if error.details.get('insufficient') != ['gpu']:
                return None
    low, high = hardware.vram_free, LARGEST_CARD_BYTES if larger_card else hardware.vram_total
    if high <= low or not starts(high):
        return None
    while high - low > GiB // 20:
        middle = (low + high) // 2
        if starts(middle):
            high = middle
        else:
            low = middle
    return high


def describe_free_vram(hardware, needed):
    """One parseable line for logs, reports and the error panel. Rounded so the figure named is enough, and so that it is
    above the card's own exactly when the request is: a canvas card tells the two cases apart by these numbers."""
    total = round(hardware.vram_total / GiB, 1)
    about = math.ceil(needed * 10 / GiB) / 10
    if needed > hardware.vram_total:  # Not "free up to": no amount freed on this card starts it.
        return 'This request needs a GPU with about %.1f GiB of free VRAM; this one has %.1f GiB in all.' % (
            max(about, total + .1), total)
    return 'Free VRAM needed: about %.1f GiB; free now: %.1f GiB of %.1f GiB.' % (
        min(about, total), math.floor(hardware.vram_free * 10 / GiB) / 10, total)


def memory_fraction(budget_bytes, total_bytes):
    """Share of the device a budget represents, or None if it covers all of it.

    Pure arithmetic, so it lives with the budgets rather than in the worker:
    the CPU test job has no torch, and importing the worker there pulled it in.
    Pure planning arithmetic. The Windows worker applies a separate live
    allocator ceiling; Linux only enforces explicit benchmark ceilings.
    """
    if not budget_bytes or not total_bytes or budget_bytes <= 0:
        raise ValueError('A positive GPU budget and device capacity are required')
    if budget_bytes >= total_bytes:
        return None
    return budget_bytes / total_bytes


@dataclass
class Policy:
    schema_version: int
    hardware: dict
    gpu_budget_bytes: int
    ram_budget_bytes: int
    gpu_system_reserve_bytes: int
    ram_system_reserve_bytes: int
    allocator_config: str
    engine: dict
    decoder: dict
    evidence: str
    notes: list[str]
    capacity_trial: bool = False
    host_trial: bool = False
    lora_max_block_bytes: int = 0
    lora_root_bytes: int = 0
    # The file an acceleration LoRA is kept as (weight_delta): host memory beside the weights; 0 without one.
    weight_change_bytes: int = 0
    full_attention: bool = False    # the prepared model is the one without the hybrid attention
    preview_decoder_bytes: int = 0
    commit_gpu_limit_bytes: int | None = None
    # Other programs' memory the RAM budget counts (memory_take); 0 when none was taken.
    ram_taken_bytes: int = 0
    # The resident blocks the time model is told when a resident block was given for the second transfer slot: the
    # count before the swap. The model counts resident blocks and not slots, so the estimate stays where it was until
    # the slot is measured on Windows; None when no block was given.
    estimate_resident_blocks: int | None = None
    # Eight heads by the count where the tables give four (step_budget.eight_heads); `four_heads`: not in this request.
    counted_heads: bool = False
    four_heads: bool = False

    def to_dict(self):
        # Saved policies of machines without a commit limit, or that took no memory, keep their shape.
        value = asdict(self)
        if value['commit_gpu_limit_bytes'] is None:
            del value['commit_gpu_limit_bytes']
        if not value['ram_taken_bytes']:
            del value['ram_taken_bytes']
        if not value['host_trial']:
            del value['host_trial']
        if not value['weight_change_bytes']:
            del value['weight_change_bytes']
        if not value['full_attention']:
            del value['full_attention']
        if value['estimate_resident_blocks'] is None:
            del value['estimate_resident_blocks']
        for name in ('counted_heads', 'four_heads'):
            if not value[name]:
                del value[name]
        return value

    def legacy_profile(self):
        return dict(name='Automatic VDN Engine policy', gpu_budget_gb=self.gpu_budget_bytes / 1e9,
                    inference_ram_budget_gb=self.ram_budget_bytes / 1e9,
                    allocator_config=self.allocator_config, engine=self.engine, decoder=self.decoder,
                    policy=self.to_dict())


# Windows charges every byte the CUDA allocator reserves to system commit, and
# the host's private memory draws on the same headroom. A request whose weights
# and workspace fit the card can still run the machine out of commit, which is
# a RAM-guard failure and a fresh worker. A complete 24 GB request measured
# 20.25 GB reserved beside 4.6 GB of private host memory (pinned buffers,
# CUDA context and working set, nothing pinned), against 25.6 GB of commit
# headroom: 0.28 GB was left. The sampling budget therefore keeps the host's
# private memory and a spare for other programs' growth out of the commit
# headroom. Below the floor the card's own budget stays, as before.
WINDOWS_COMMIT_HOST_BYTES = 4608 * 2**20
WINDOWS_COMMIT_SPARE_BYTES = 2**30
WINDOWS_COMMIT_GPU_FLOOR = 8 * 2**30


def commit_gpu_limit(hardware: Hardware, request_budget):
    """GPU bytes the commit headroom can back during sampling; None when it does not bind."""
    commit = hardware.ram_commit_available
    if hardware.system != 'Windows' or type(commit) is not int or commit < 0:
        return None
    limit = max(commit - WINDOWS_COMMIT_HOST_BYTES - WINDOWS_COMMIT_SPARE_BYTES,
                min(request_budget, WINDOWS_COMMIT_GPU_FLOOR))
    return int(limit) if limit < request_budget else None


# GB10 and the RTX Spark laptops built on it (compute capability 12.1) keep the GPU's memory in system memory.
#
# On Linux (DGX Spark) it is one pool: CUDA's free figure and MemAvailable describe the same bytes, and a byte the GPU
# takes is gone for the host. The host's share is the private memory measured beside a complete request on Windows,
# where the allocator's reservations are charged to the same commit account (WINDOWS_COMMIT_HOST_BYTES), plus its
# spare for other programs: a starting point from that measurement, to be calibrated on a GB10 (arm64 2b).
#
# On Windows the GPU's part is a dedicated carve-out the user can resize (NVML reports only that part; 96 GiB of a
# 128 GB laptop left the CPU about 30.5 GiB), so the two figures do not overlap. What they share is the commit
# account: NVIDIA confirmed that CUDA allocations are charged to it even inside the carve-out. commit_gpu_limit
# already holds the GPU budget to the commit headroom less the host's share, as on every Windows machine.
UNIFIED_HOST_BYTES = WINDOWS_COMMIT_HOST_BYTES + WINDOWS_COMMIT_SPARE_BYTES


def unified_memory(hardware: Hardware):
    """Whether the GPU's memory is system memory, so a host copy of a weight is a second copy, not a saving."""
    return hardware.architecture == 'blackwell-unified'


def shared_pool(hardware: Hardware):
    """Whether the GPU's free figure and the host's available memory are the same bytes (unified memory on Linux)."""
    return unified_memory(hardware) and hardware.system != 'Windows'


def automatic_gpu_reserve_gib(desktop, free_gpu):
    """The VRAM growth reserve when none is set: a fixed share on Windows, a fraction of the free card elsewhere."""
    return .25 if desktop else max(.5, min(1., free_gpu / GiB * .025))


def resource_budget(hardware: Hardware, *, vram_gib=None, ram_gib=None,
                    gpu_reserve_gib=None, ram_reserve_gib=None):
    """Live capacity and growth reserves, without admitting a generation request."""
    # Saved policies store whole bytes. Validate in that same unit so the
    # minimum reserve survives the bytes -> GiB round trip between passes.
    if gpu_reserve_gib is not None and (not math.isfinite(gpu_reserve_gib) or
                                      gpu_reserve_gib * GiB < int(MIN_GPU_RESERVE_GIB * GiB)):
        raise ValueError('Keep at least 0.2 GiB GPU reserve for the system.')
    for name, value in [('VRAM', vram_gib), ('RAM', ram_gib)]:
        if value is not None and (not math.isfinite(value) or value <= 0):
            raise ValueError(name + ' capacity must be positive')
    gpu_total = min(hardware.vram_total, int(vram_gib * GiB)) if vram_gib else hardware.vram_total
    ram_total = min(hardware.ram_total, int(ram_gib * GiB)) if ram_gib else hardware.ram_total
    desktop = hardware.system == 'Windows'
    # Available memory already excludes the OS and other applications. Reserve
    # modest growth headroom from that live remainder, not a second fixed share
    # of nominal capacity. Explicit capacities remain upper bounds, never extra
    # physical memory or pagefile capacity.
    free_gpu = max(0, min(gpu_total, hardware.vram_free))
    free_ram = max(0, min(ram_total, hardware.ram_available))
    taken = memory_taken(hardware, ram_total, free_ram)
    free_ram += taken
    if hardware.cgroup_ram_limit is not None:
        free_ram = min(free_ram, hardware.cgroup_ram_limit)
    unified = shared_pool(hardware)
    if unified:
        # One pool, counted once. CUDA's figure leaves out reclaimable page cache and MemAvailable counts it, so the
        # smaller of the two is what both sides can rely on.
        free_gpu = free_ram = min(free_gpu, free_ram)
    reserve_gpu = (gpu_reserve_gib if gpu_reserve_gib is not None else
                   automatic_gpu_reserve_gib(desktop, free_gpu))
    reserve_ram = (ram_reserve_gib if ram_reserve_gib is not None else MIN_RAM_RESERVE_GIB if taken else
                   max(2. if desktop else 1., min(4., free_ram / GiB * .05)))
    if not math.isfinite(reserve_ram) or reserve_ram < 0:
        raise ValueError('System RAM headroom must be finite and nonnegative.')
    gpu_budget = free_gpu - int(reserve_gpu * GiB)
    ram_budget = free_ram - int(reserve_ram * GiB)
    if unified:
        # The GPU budget leaves the host its share and its reserve. The RAM budget, which the RAM guard enforces,
        # stays the whole pool less its reserve: whether the guard's reading includes CUDA allocations on these
        # machines is not known yet (arm64 2e), and a guard that saw them would stop every request at a host-sized
        # budget. The planner keeps no weights in host memory here (see _choose), so the host does not grow into it.
        gpu_budget -= UNIFIED_HOST_BYTES + int(reserve_ram * GiB)
    return dict(gpu_capacity_bytes=gpu_total, ram_capacity_bytes=ram_total,
                gpu_available_bytes=free_gpu, ram_available_bytes=free_ram,
                gpu_system_reserve_bytes=int(reserve_gpu * GiB),
                ram_system_reserve_bytes=int(reserve_ram * GiB),
                gpu_budget_bytes=gpu_budget, ram_budget_bytes=ram_budget,
                **({'ram_taken_bytes': taken} if taken else {}))


def decoder_workspace(canvas=None):
    """Existing offloaded decoder allowance; fixed weights do not shrink with video length."""
    area = canvas['width'] * canvas['height'] / (1344 * 768) if canvas is not None else 1.
    return int(3.25 * GiB * max(1., area))


# The fast mode ('fast2': two steps, no VAE) decodes with the adapter's pixel head instead of the video VAE. Like the
# VAE it runs after sampling has released the transformer, and the head's weights load only then; the VAE is not read.
# Reserved peaks of the memory-saving head, its BF16 weights (1.1 GiB) included, by latent frames and pixel area. They were
# measured with the four-step adapter's head, whose tensors have the same names and shapes as the two-step one's,
# on the product path (INT8 adapter, RTX PRO 6000 with 8-24 GB caps; torch.cuda.max_memory_reserved over the whole
# pixel-head stage, after empty_cache). 1344x768 and 768x1344: 5 s 5.24-5.54, 10 s 8.94-9.56, 15 s 12.72 GiB (the 8-24 GB
# cap matrix), 20 s 16.47 GiB (24 GB cap). 960x544: 5 s 3.15-3.37, 10 s 5.14-5.30, 15 s 7.02-7.43, 20 s 9.37-9.38 GiB (the
# same matrix). 480x288 15 s measured 2.78 GiB, under the line. The reserve is not proportional to the area (the
# allocator keeps relatively more at the smaller size: reserved/allocated 1.19 against 1.14 at 15 s), so at each length the
# planner draws the line through the two sizes' largest reserved peaks, by pixel area, and keeps that plus
# PIXEL_HEAD_MARGIN; smaller sizes follow the line (never below the weights), larger ones the line or the large size scaled
# by the area, whichever is more; lengths beyond the points follow the nearest segment.
FAST_MODES = ('none', 'fast2')
PIXEL_HEAD_WEIGHT_BYTES = int(1.1 * GiB)
PIXEL_HEAD_MARGIN = int(.25 * GiB)
_SMALL_AREA = 960 * 544 / (1344 * 768)
PIXEL_HEAD_MEASURED = ((37, ((1., int(5.54 * GiB)), (_SMALL_AREA, int(3.37 * GiB)))),
                       (72, ((1., int(9.56 * GiB)), (_SMALL_AREA, int(5.30 * GiB)))),
                       (107, ((1., int(12.72 * GiB)), (_SMALL_AREA, int(7.43 * GiB)))),
                       (142, ((1., int(16.47 * GiB)), (_SMALL_AREA, int(9.38 * GiB)))))


def _pixel_head_points(area):
    """(latent frames, reserved bytes) at this pixel area (1 = 1344x768), margin included."""
    points = []
    for latent, ((a1, p1), (a2, p2)) in PIXEL_HEAD_MEASURED:
        peak = p2 + (p1 - p2) * (area - a2) / (a1 - a2)
        if area > a1:  # larger than any size measured: no lower than the larger size's figure scaled by the area
            peak = max(peak, PIXEL_HEAD_WEIGHT_BYTES + (p1 - PIXEL_HEAD_WEIGHT_BYTES) * area / a1)
        points.append((latent, int(max(PIXEL_HEAD_WEIGHT_BYTES, peak)) + PIXEL_HEAD_MARGIN))
    return tuple(points)


PIXEL_HEAD_RESERVED = _pixel_head_points(1.)
# The figures above are what the head takes when it has room (dwd_head.LAYOUTS, the first). With less it lies in tiles and in
# host memory, down to this on the card whatever the length; so they say what to clear before it runs, never that a video
# cannot be made. By pixel area, beside the weights and PIXEL_HEAD_MARGIN: reserved 2.53 GiB at 1344x768, 1.84 at 960x544.
PIXEL_HEAD_LEAST_WORK = int(1.43 * GiB)
# In the fast mode blocks 46-49 swap twelve int8 matrices for the adapter's BF16 ones (2.16 GB): about 1.08 GB more
# weight than the int8 layers they replace (inferred, not measured). They go with their blocks during sampling.
FAST2_EXTRA_WEIGHT_BYTES = 2_160_000_000 // 2
# Those twelve BF16 matrices are not module parameters: a resident block keeps them on the GPU (counted
# above), a streamed one keeps all 2.16 GB pinned in host memory and lends one (about 180 MB) to the GPU per call. So a
# fast plan that streams any block holds them in RAM beside its weight cache (the int8 layers they replace are no longer
# read, which this does not count back).
FAST2_PINNED_BYTES = 2_160_000_000
# At the end of the last step the pixel head's features (the final block's video rows, 5376 BF16 channels each) are
# copied to host memory, while the weight cache is still held, so the transformer can be released before the head runs
# (fast_tier_runtime.Features). In the 8-24 GB cap matrix, 1344x768 15 s at a 16 GiB budget crossed the RAM guard by
# 0.34 GiB there.
FAST2_FEATURE_BYTES_PER_TOKEN = 5376 * 2
# With both counted, the peak working PSS (PSS less clean file pages) under a RAM cap, on the second RTX PRO 6000
# machine: 1344x768 15 s, 16 GiB RAM and 16 GB VRAM, 14.04-14.32 GiB against a 14.97 GiB budget; 960x544 15 s, 12 GiB
# RAM, 9.86-10.18 GiB against 10.95-10.97 GiB. The same request run twice on the same tree differed by 0.28 GiB (14.32
# and 14.04), and two and four steps on one tree agreed within that (planner measurements).
# A RAM margin set from such measurements covers at least that run-to-run spread.
# The RAM floor of a fast plan that offloads blocks, beside those host bytes. Ten requests at --ram-gib 8 with nothing
# pinned (Linux, same machine; 480x288 to 1920x1088, 5 to 20 s, 4 to 40 resident blocks, streamed or not) peaked at
# 2.33-2.45 GiB of working PSS above the pinned matrices and the features, always when the features are copied at the
# end of sampling (planner measurements). The floor is the largest of them plus the
# 0.28 GiB run-to-run spread. All of them kept their outputs and residuals on the GPU (0.5 GiB of host activations); a
# plan that puts them in host memory, and every other system, was not measured and keeps the video stage's floor.
FAST2_HOST_FLOOR_BYTES = int((2.45 + .28) * GiB)


def fast_host_bytes(canvas, stage='generation'):
    """Host bytes the fast mode holds beside the weight cache during sampling: the pinned matrices and the features."""
    if canvas is None or stage != 'generation' or fast_mode(canvas) != 'fast2':
        return 0
    return FAST2_PINNED_BYTES + canvas['video_tokens'] * FAST2_FEATURE_BYTES_PER_TOKEN


def fast_mode(canvas=None):
    """The canvas's fast mode: 'none' (every quality level) or 'fast2'."""
    value = (canvas or {}).get('fast_mode') or 'none'
    if value not in FAST_MODES:
        raise ValueError('Unsupported fast mode')
    return value


def pixel_head_bytes(canvas):
    """Reserved GPU bytes of the fast mode's pixel head for this canvas, its weights included."""
    from .geometry import geometry
    latent = geometry(canvas['width'], canvas['height'], frames=canvas['frames'])['latent_frames']
    points = _pixel_head_points(canvas['width'] * canvas['height'] / (1344 * 768))
    index = next((i for i in range(1, len(points) - 1) if latent <= points[i][0]), len(points) - 1)
    (x0, y0), (x1, y1) = points[index - 1], points[index]
    return int(max(PIXEL_HEAD_WEIGHT_BYTES + PIXEL_HEAD_MARGIN, y0 + (y1 - y0) * (latent - x0) / (x1 - x0)))


def pixel_head_least_bytes(canvas):
    """Reserved GPU bytes the pixel head cannot do without: its last layout on the card."""
    area = canvas['width'] * canvas['height'] / (1344 * 768)
    return min(pixel_head_bytes(canvas), PIXEL_HEAD_WEIGHT_BYTES + PIXEL_HEAD_MARGIN + int(PIXEL_HEAD_LEAST_WORK * area))


def decode_workspace(canvas=None, *, roomy=False):
    """GPU bytes the stage after sampling needs: the pixel head in the fast mode, else the VAE decoder's workspace.
    roomy: what it uses when the card has it, for giving it room; not a reason to refuse."""
    if canvas is not None and fast_mode(canvas) == 'fast2' and canvas.get('fast_decode') != 'vae':
        return pixel_head_bytes(canvas) if roomy else pixel_head_least_bytes(canvas)
    return decoder_workspace(canvas)


def decoder_block_bytes(*, linear_compute_cache=False):
    """GPU bytes of one resident decoder block.

    A block holds 268,435,456 bytes of FP32 Linear weights and 139,264 of
    other parameters. The Linear compute cache keeps those Linear weights
    as FP16 and the rest FP32: 134,217,728 + 139,264 bytes.
    """
    return 134356992 if linear_compute_cache else 268574720


def decoder_resident_blocks(gpu_budget, canvas=None, *, linear_compute_cache=False):
    """Offloaded decoder blocks kept on the GPU beside its clip workspace."""
    return max(0, min(36, int((gpu_budget - decoder_workspace(canvas))
                              / decoder_block_bytes(linear_compute_cache=linear_compute_cache))))


# What of a longer sampling table lies inside the allowances for host work, which keep 0.44 GiB or more over what was measured
# (system.weight_cache_headroom): all of it for 20 steps from text (0.22 GiB). Taking it from the locked weights too costs
# a layer of them, read again from the drive in every step.
TABLE_ROOM = 256 * 2**20


def adaln_extra_bytes(canvas=None):
    """Modulation constants in host memory beyond the measured eight-step schedule.

    Every schedule row of all fifty layers stays in host memory; the GPU holds
    the step being computed (adaln.StepModulation), whatever the step count, so
    placement pays nothing for more steps. What is kept in locked memory
    beside them does: it leaves room for what is above TABLE_ROOM. The
    eight-step table itself (0.14 GiB for text) is inside the measured allowances. Each timestep has three modality rows of six 5376-channel BF16
    vectors. Video and audio each add a timestep; image/keyframe conditioning
    and reference audio each add one more. The common first row cancels when
    subtracting the same task's eight-step table. This is tensor storage, not
    an activation estimate or a reason to change the requested step count.
    """
    from .media_request import TASKS
    canvas = canvas or {}
    steps, task = canvas.get('steps', 8), canvas.get('task', 't2va')
    if type(steps) is not int or steps < 1 or task not in TASKS:
        raise ValueError('Resource policy requires a supported sampling schedule')
    times_per_step = (2 + int(task in ('i2va', 'l2va', 'fl2va', 'ref2va', 'ref2va_av'))
                      + int(task in ('ref2va_audio', 'ref2va_av')))
    return max(0, steps - 8) * times_per_step * 50 * 3 * 6 * 5376 * 2


STEP_CACHES = ('easycache-av', 'fbcache')
# Engine choices the first-block cache may change. B200 at 24 GiB, 20 steps with the
# cache against without: 8 resident blocks given up 297 s vs 396 s sampling (20 s),
# head chunk 16 -> 8 368 s vs 439 s, 28 -> 16 149-166 s vs 184-200 s (10 s). Host pins
# follow the GPU placement. Anything else (prefetch, attention outputs on the CPU, ...)
# costs more than the skipped steps save, and the request runs every step instead.
FIRST_BLOCK_CACHE_MAY_CHANGE = ('pin_host_gb', 'resident_blocks', 'head_chunk')
# Reserved growth over the counted video rows: 3.34 GiB measured / 2.87 GiB counted (B200, 20 s 1344x768).
FIRST_BLOCK_CACHE_RESERVED_SCALE = 1.17


def first_block_cache_bytes(canvas):
    """GPU storage the first-block cache keeps through a sampling pass.

    It holds two packed residuals of the last full step: block 0's output and
    the remaining blocks' contribution, BF16 rows of 5376 channels. At 20 s of
    1344x768 the video rows are 2 x 1.43 GiB; B200 measured 2.98 GiB more
    allocated and 3.34 GiB more reserved than the same request without it (text
    and audio rows, allocator rounding), so the rows are scaled to the reserved
    growth.
    """
    from .two_pass import placement_tokens
    return math.ceil(2 * placement_tokens(canvas) * 5376 * 2 * FIRST_BLOCK_CACHE_RESERVED_SCALE)


# Compute shapes the commit cap must leave as planned: it trades resident
# weights for commit headroom, never the arithmetic partitions or the output
# placement. Prefetch is a transfer slot and may go with the weights.
COMMIT_CAP_KEEPS = ('head_chunk', 'window_batch', 'ff_chunk', 'projection_chunk',
                    'attention_cpu_outputs', 'grouped_attention_outputs',
                    'fp8_ff_recompute', 'residual_offload')


def choose_placement(hardware: Hardware, *, canvas=None, stage='generation', **options):
    """Placement for a request, with sampling kept inside the Windows commit headroom.

    The plan the card's budget alone gives is made first. Where the machine's
    commit headroom cannot back that budget beside the host's memory, the
    smallest cap that keeps every compute shape of that plan is used instead,
    so only resident weights, pinned weights and the pass cache give way.
    """
    base = _choose_with_step_cache(hardware, canvas=canvas, stage=stage, commit_cap=None, **options)
    if hardware.system != 'Windows' or stage != 'generation':
        return base
    limit = commit_gpu_limit(hardware, base.gpu_budget_bytes)
    if limit is None:
        return base
    # The cap rises until the plan's compute shapes fit under it. Shapes widened into the card's free memory (step_budget) would raise it
    # past what commit can back, so a machine short of commit keeps the shapes the tables give.
    options['counted'] = False
    base = _choose_with_step_cache(hardware, canvas=canvas, stage=stage, commit_cap=None, **options)
    shape = lambda plan: {key: plan.engine.get(key) for key in COMMIT_CAP_KEEPS}
    cap = limit
    while cap < base.gpu_budget_bytes:
        try:
            capped = _choose_with_step_cache(hardware, canvas=canvas, stage=stage, commit_cap=cap, **options)
        except ResourceBudgetError:
            capped = None
        if capped is not None and shape(capped) != shape(base) and capped.engine.get('prefetch'):
            # The slot's block can be what moves a compute shape at this cap:
            # it gives way to the weights here rather than raising the cap.
            try:
                unslotted = _choose_with_step_cache(hardware, canvas=canvas, stage=stage, commit_cap=cap,
                                                    slot_from_cap=True, **options)
            except ResourceBudgetError:
                unslotted = None
            if unslotted is not None and shape(unslotted) == shape(base):
                capped = unslotted
        if capped is not None and shape(capped) == shape(base):
            # The decoder runs after sampling has released the transformer and
            # keeps the request's own budget, prefetch slot included.
            from dataclasses import replace
            return capped if capped.decoder == base.decoder else replace(capped, decoder=base.decoder)
        cap += GiB // 2
    return base


def _choose_with_step_cache(hardware: Hardware, *, canvas=None, stage='generation', **options):
    """Placement for a request; canvas['step_cache'] asks for a step cache.

    The first-block cache is kept when reserving its storage only gives up
    resident blocks or at most halves the head chunk; otherwise the request
    samples every step in full. EasyCache keeps only latent-sized tensors and
    is always kept.
    """
    wanted = (canvas or {}).get('step_cache') if stage == 'generation' else None
    if wanted is None:
        plain = canvas if canvas is None or 'step_cache' not in canvas else {
            key: value for key, value in canvas.items() if key != 'step_cache'}
        return _choose(hardware, canvas=plain, stage=stage, **options)
    if not tiers.step_cache_known(wanted):
        raise ValueError('Step cache must be one of ' + ', '.join(STEP_CACHES))
    from dataclasses import replace
    plain = {key: value for key, value in canvas.items() if key != 'step_cache'}
    base = _choose(hardware, canvas=plain, stage=stage, **options)
    kept, note = True, None
    if wanted == 'fbcache':
        try:
            cached = _choose(hardware, canvas=plain, stage=stage, step_cache_bytes=first_block_cache_bytes(plain), **options)
        except ResourceBudgetError:
            cached = None
        route = lambda engine: {key: value for key, value in engine.items() if key not in FIRST_BLOCK_CACHE_MAY_CHANGE}
        kept = (cached is not None and route(cached.engine) == route(base.engine)
                and 2 * (cached.engine.get('head_chunk') or 0) >= (base.engine.get('head_chunk') or 0))
        note = ('First-block cache keeps %.2f GiB of residuals in free GPU memory.' if kept else
                'First-block cache needs %.2f GiB the placement does not leave free; every step runs in full.'
                ) % (first_block_cache_bytes(plain) / GiB)
        if kept:
            # Decoding starts after the pass has released the cache.
            base = replace(base, engine=cached.engine)
    # Without a cache the engine options stay exactly those of a plain request,
    # so its history and identities still match.
    return replace(base, engine=dict(base.engine, step_cache=wanted) if kept else base.engine,
                   notes=list(base.notes) + ([note] if note else []))


def choose(hardware: Hardware, *, canvas=None, stage='generation', **options):
    """The placement of choose_placement, plus the sampling preview's small decoder when it fits.

    The decoder's GPU bytes are charged like the step cache's. It is kept only
    when charging them leaves the placement exactly as it was; otherwise the
    request keeps the per-pixel preview and the placement of a request without it.
    """
    try:
        return _choose_routes(hardware, canvas=canvas, stage=stage, **options)
    except ResourceBudgetError as error:
        # A request every placement above refuses is offered to the slower fallbacks registered here, in order
        # (REFUSAL_FALLBACKS); the first plan one returns is used, and the original refusal stands when none does.
        for fallback in REFUSAL_FALLBACKS:
            plan = fallback(hardware, error, canvas=canvas, stage=stage, **options)
            if plan is not None:
                return plan
        raise


# fallback(hardware, refusal, *, canvas, stage, **options) -> Plan | None, tried after a refusal (choose).
REFUSAL_FALLBACKS = []


def _choose_routes(hardware: Hardware, *, canvas=None, stage='generation', **options):
    if hardware.system == 'Windows' and windows_no_weights():
        # Where the no-weights route ends in a refusal the staged placement would not have made, plan the request as
        # before instead: the route may only make plans faster, never refuse one.
        try:
            return _choose_plan(hardware, canvas=canvas, stage=stage, **options)
        except ResourceBudgetError as error:
            token = _WINDOWS_NO_WEIGHTS_OFF.set(True)
            try:
                return _choose_plan(hardware, canvas=canvas, stage=stage, **options)
            except ResourceBudgetError:
                raise error from None
            finally:
                _WINDOWS_NO_WEIGHTS_OFF.reset(token)
    return _choose_plan(hardware, canvas=canvas, stage=stage, **options)


def _choose_plan(hardware: Hardware, *, canvas=None, stage='generation', **options):
    from dataclasses import replace
    try:
        plan = choose_placement(hardware, canvas=canvas, stage=stage, **options)
    except ResourceBudgetError as error:
        # In the fast mode, a refusal the VAE's workspace would not have made is the pixel head's: its way out (the
        # light level, or a shorter video) differs from a sampling shortfall's. Ask the same plan once more with that.
        if (canvas is not None and fast_mode(canvas) == 'fast2' and 'ram' not in error.details['insufficient']
                and error.details.get('gpu_requirement') != 'fast_mode_decode'):
            try:
                choose_placement(hardware, canvas=dict(canvas, fast_decode='vae'), stage=stage, **options)
            except ResourceBudgetError:
                pass
            else:
                error.name_pixel_head(canvas)
        raise
    if (stage != 'generation' or canvas is None or hardware.system == 'Darwin' or not hardware.vram_total
            or options.get('allow_capacity_trial') or plan.capacity_trial):
        return plan
    from .frame_preview_decoder import reserve_bytes
    reserve = reserve_bytes(canvas['width'], canvas['height'])
    extra = options.get('step_cache_bytes', 0) + reserve
    wanted = canvas.get('step_cache')
    if wanted == 'fbcache' and 'step_cache' in plan.engine:
        extra += first_block_cache_bytes({k: v for k, v in canvas.items() if k != 'step_cache'})
    try:
        plain = {k: v for k, v in canvas.items() if k != 'step_cache'}
        # The plan's own commit cap is charged too, or its engine could never match.
        charged = _choose(hardware, canvas=plain, stage=stage, commit_cap=plan.commit_gpu_limit_bytes,
                          slot_from_cap=plan.commit_gpu_limit_bytes is not None and not plan.engine.get('prefetch'),
                          **{**options, 'step_cache_bytes': extra, 'preview_charged': True, 'counted': options.get('counted', True)
                             and (hardware.system != 'Windows' or commit_gpu_limit(hardware, plan.gpu_budget_bytes) is None)})
    except ResourceBudgetError:
        return plan
    same = {k: v for k, v in plan.engine.items() if k != 'step_cache'}
    if charged.engine != same or charged.decoder != plan.decoder:
        # A counted placement (step_budget) may come out another size with the preview's decoder in the budget. Where the tables alone had the
        # preview it is kept: the placement that has room for it is taken, unless it is behind the tables' own.
        if hardware.system == 'Windows' and options.get('precision') == 'int8' and options.get('counted', True):
            tables = _choose_plan(hardware, canvas=canvas, stage=stage, **{**options, 'counted': False})
            if (tables.preview_decoder_bytes and same == plan.engine and charged.decoder == plan.decoder
                    and all(charged.engine[key] >= tables.engine[key] for key in ('head_chunk', 'resident_blocks', 'prefetch'))
                    and all(charged.engine[key] <= tables.engine[key] for key in ('residual_offload', 'attention_cpu_outputs'))):
                return replace(charged, preview_decoder_bytes=reserve)
        return plan
    return replace(plan, preview_decoder_bytes=reserve)



# Adding a weight change to a block on the card (weight_delta.add): 31 MB measured beside the block, for changes of 0.2 to 1.3 GB.
WEIGHT_CHANGE_WORKSPACE = 32 * 2**20


def _roomier(hardware, canvas, rows, budget, block_bytes, **now):
    """step_budget.faster for this card, or None: also where the count has no answer or fails, and then the plan stays as it is."""
    try:
        from . import step_budget
        if not step_budget.ON:
            return None
        return step_budget.faster(canvas, rows, budget, block_bytes, architecture='sm%d%d' % tuple(hardware.capability), **now)
    except Exception as error:      # a faster placement is an addition: nothing wrong with it may stop a request that has a plan
        _count_failed(type(error).__name__, str(error)[:200])
        return None


def _eight_heads(hardware, canvas, rows, budget, block_bytes, **now):
    """step_budget.eight_heads for this card; False also where the count fails, and then the plan stays as it is."""
    try:
        from . import step_budget
        return step_budget.eight_heads('sm%d%d' % tuple(hardware.capability), canvas, rows, budget, block_bytes, **now)
    except Exception as error:
        _count_failed(type(error).__name__, str(error)[:200])
        return False


@functools.lru_cache(maxsize=16)        # one request asks many times: said once for each reason
def _count_failed(kind, why):
    import logging
    logging.getLogger(__name__).warning('[FreeVideo] No count of this step (%s: %s); the measured tables plan it alone.', kind, why)


def _choose(hardware: Hardware, **options):
    """_choose_once; when a resident block went for a second transfer slot of a smaller card, the time model
    is told the resident blocks the planner gave without those rules (Policy.estimate_resident_blocks): it counts
    resident blocks and not slots, so the estimate stays as it was until the slot is measured on Windows.

    Until then these rules are off; FREEVIDEO_SECOND_SLOT=1 turns them on, for those measurements."""
    import os
    asked = os.environ.get('FREEVIDEO_SECOND_SLOT', '0').strip().lower() in ('1', 'true', 'on', 'yes')
    plan = _choose_once(hardware, new_slot_rules=asked, **options)
    if plan.estimate_resident_blocks is None:
        return plan
    try:
        before = _choose_once(hardware, new_slot_rules=False, **options).engine['resident_blocks']
    except ResourceBudgetError:
        before = None
    return replace(plan, estimate_resident_blocks=before if before is not None and before != plan.engine['resident_blocks']
                   else None)


def _choose_once(hardware: Hardware, *, vram_gib=None, ram_gib=None, attention='auto',
            gpu_reserve_gib=None, ram_reserve_gib=None, available_backends=None, canvas=None,
            demonstrated_ram_bytes=None, allow_capacity_trial=False, allow_host_trial=False, stage='generation',
            lora_max_block_bytes=0, lora_root_bytes=0, precision='fp8', step_cache_bytes=0,
            commit_cap=None, slot_from_cap=False, loaded_blocks=None, weight_change_bytes=0, new_slot_rules=True,
            full_attention=False, counted=True, preview_charged=False, four_heads=False):
    """precision is the prepared cache's: int8 caches run int8 projections.

    four_heads: eight heads by the count (step_budget.eight_heads) did not fit in this request; the tables' own group is planned.

    commit_cap is the sampling budget the Windows commit headroom allows, or None.
    counted=False leaves out step_budget: the placement the memory tables alone give.
    preview_charged: step_cache_bytes holds the sampling preview's decoder; without it step_budget leaves that much free.
    slot_from_cap judges the second transfer slot against that capped budget, as
    a plan without the slot's own allowance would.
    loaded_blocks is set for the first of two passes: the blocks the load already put on the card.
    full_attention: the prepared model is the one without the hybrid attention (base_model.describe); step_budget counts its
    steps as they are."""
    from .geometry import geometry
    if stage not in ('encoding', 'generation'):
        raise ValueError('Resource planning stage must be encoding or generation')
    if precision not in ('fp8', 'int8'):
        raise ValueError('Resource planning needs the FP8 or int8 prepared model')
    int8 = precision == 'int8'
    if type(lora_max_block_bytes) is not int or lora_max_block_bytes < 0:
        raise ValueError('LoRA block bytes must be a nonnegative integer')
    if type(lora_root_bytes) is not int or lora_root_bytes < 0:
        raise ValueError('LoRA root bytes must be a nonnegative integer')
    if stage == 'encoding':
        lora_max_block_bytes = lora_root_bytes = weight_change_bytes = 0
    lora = bool(lora_max_block_bytes or lora_root_bytes)
    block_bytes = BLOCK_BYTES + lora_max_block_bytes
    # Two transfer slots plus bounded raw-SwiGLU/LoRA workspace. Resident and
    # retained-host blocks below use the enlarged per-block storage as well.
    lora_workspace = (128 * 2**20 + 2 * lora_max_block_bytes + lora_root_bytes
                      if lora_max_block_bytes or lora_root_bytes else 0)
    table_host = 0
    if stage == 'generation':
        # Refuses a step count or task without a sampling schedule.
        table_host = max(0, adaln_extra_bytes(canvas) - TABLE_ROOM)
    table_host += weight_change_bytes            # read whole, and kept beside the weights
    fast2 = canvas is not None and fast_mode(canvas) == 'fast2'
    fast_weights = FAST2_EXTRA_WEIGHT_BYTES if fast2 and stage == 'generation' else 0
    placement_workspace = (lora_workspace + step_cache_bytes + fast_weights
                           + (WEIGHT_CHANGE_WORKSPACE if weight_change_bytes else 0))
    if canvas is not None:
        checked = geometry(canvas['width'], canvas['height'], frames=canvas['frames'])
        if any(canvas.get(k) != checked[k] for k in ('width', 'height', 'frames', 'video_tokens')):
            raise ValueError('Resource policy requires aligned, consistent request geometry')
    reference_rows = 0
    if canvas is not None:
        for name in ('reference_video_tokens', 'reference_audio_tokens'):
            count = canvas.get(name, 0)
            if type(count) is not int or count < 0:
                raise ValueError('Reference token counts must be nonnegative integers')
            reference_rows += count
    from .two_pass import placement_tokens
    effective_tokens = placement_tokens(canvas) if canvas is not None else None
    compatibility = hardware.cuda_compatibility()
    if compatibility['error']:
        raise ValueError(compatibility['error'])
    budget = resource_budget(hardware, vram_gib=vram_gib, ram_gib=ram_gib,
                             gpu_reserve_gib=gpu_reserve_gib, ram_reserve_gib=ram_reserve_gib)
    gpu_total, ram_total = budget['gpu_capacity_bytes'], budget['ram_capacity_bytes']
    free_gpu, free_ram = budget['gpu_available_bytes'], budget['ram_available_bytes']
    reserve_gpu, reserve_ram = budget['gpu_system_reserve_bytes']/GiB, budget['ram_system_reserve_bytes']/GiB
    gpu_budget, ram_budget = budget['gpu_budget_bytes'], budget['ram_budget_bytes']
    desktop = hardware.system == 'Windows'
    # The encoding phase already has a measured host floor. Do not discard a
    # preloaded encoder because the later video stage needs a larger minimum;
    # automatic_profile replans generation after conditioning has been saved.
    ram_minimum = (ENCODER_HOST_BYTES if stage == 'encoding' else
                   LINUX_VIDEO_HOST_BYTES if hardware.system == 'Linux' else VIDEO_HOST_BYTES)
    # Let a Windows foreground request spend RAM growth headroom before
    # rejecting it, as the GPU's is spent below: the default 2 GiB is taken
    # from live available memory, so a machine whose free RAM sits a few
    # hundred MB under the minimum plus that reserve was refused outright.
    # Only a request the default reserve alone refuses changes; admitted
    # placements and an explicit reserve stay as they were. Neither the
    # minimum nor the working-set estimate is relaxed. The reserve drops to
    # the Linux floor, not to whatever leaves exactly the minimum: a
    # 1344x768, 243-frame request on the smallest plan reached a 4.11 GiB
    # working set against a 4.00 GiB budget and was stopped by the RAM guard
    # when the VAE loaded, so the budget keeps every byte the floor leaves.
    if (desktop and ram_reserve_gib is None and ram_budget < ram_minimum
            and free_ram - int(MIN_RAM_RESERVE_GIB * GiB) >= ram_minimum):
        reserve_ram = MIN_RAM_RESERVE_GIB
        ram_budget = free_ram - int(reserve_ram * GiB)
    request_gpu_budget = gpu_budget
    # Sampling (not the decoder, which runs after the transformer is released)
    # stays inside what the commit headroom can back beside the host's memory.
    commit_limit = commit_cap if desktop and stage == 'generation' and commit_cap is not None else None
    if commit_limit is not None:
        gpu_budget = min(gpu_budget, commit_limit)
    gpu_budget -= placement_workspace
    # What this machine has actually held, for the weight cache only.
    #
    # Retaining weights is worth a 20 GB disk read per step, and only while
    # the retained pages stay physically resident: a retained block paged out
    # is a slower disk, not a saving. So the ceiling on retention is physical
    # RAM this machine can hold, which is not what an availability API
    # reports. GlobalMemoryStatusEx counts free and standby pages only, so a
    # tree's own resident mapped weights are missing from it -- a request
    # using 4.30 GiB was once refused against an 8.50 GiB budget while the
    # tree held a 21.85 GiB working set. The runtime guard already credits
    # those pages back; planning did not, so a machine that had just held the
    # model saw a small availability figure and retained nothing. On a 31.6
    # GiB laptop reporting 7.5 GiB available that meant no retention at all
    # and 21.6 GB read from disk every step.
    #
    # The credit is a measurement, not an assumption about other processes:
    # the caller passes the largest RAM peak a complete, verified run reached
    # on this machine under the same compute build and geometry, or None. A
    # first run gets no credit and behaves exactly as before. It cannot raise
    # the guard's budget or admission -- only what the weight cache may keep.
    retention_budget = ram_budget
    if demonstrated_ram_bytes is not None:
        if type(demonstrated_ram_bytes) is not int or demonstrated_ram_bytes < 0:
            raise ValueError('Demonstrated RAM must be a nonnegative byte count')
        retention_budget = max(ram_budget, min(demonstrated_ram_bytes,
                                               ram_total - int(reserve_ram * GiB)))
    if unified_memory(hardware):
        # A weight kept in host memory is a second copy in the same pool, which saves nothing: blocks the GPU budget
        # does not hold are read from the model file instead, and the GPU budget above already holds what fits.
        retention_budget = 0
    small_adjustment = (int(4.6 * GiB * (effective_tokens / (72 * 1008) - 1.))
                        if canvas is not None else 0)
    # Scale the existing activation estimate with output and reference rows.
    # Keep the decoder's fixed workspace funded; neither weights nor its
    # temporal tile shrink in proportion to the number of output frames.
    # The decoder runs after the transformer is released, and with it the
    # schedule tables, LoRA workspace and step cache: it is funded from the
    # request budget, as its resident blocks are below. gpu_budget has those
    # sampling allocations taken out already, so charge the decoder only what
    # they do not cover. Sampling still has to fit its own working set beside
    # them. Charging both refused full-size requests whose sampling and decode
    # each fit the card.
    fixed_workspace = max(0, decode_workspace(canvas) - placement_workspace)
    # The staging estimate was measured on per-tensor FP8, whose FF keeps every
    # SwiGLU row for one scale (1.94 GiB at 72576 tokens). Int8 rows carry their
    # own scales and stash nothing. At 1344x768x243 on int8, with a 4.70 GiB
    # allocator cap (a 6 GiB RTX 3060 Laptop's budget), this path -- four heads,
    # attention outputs in host memory, the residual stream staged -- completed
    # the second pass at a 3.15 GiB reserved peak and decoded at 3.01, where the
    # FP8-derived 6.4 GiB estimate refused the laptop outright.
    stash = _vram().ff_stash_bytes(effective_tokens) if int8 and effective_tokens else 0
    fp8_residual_need = max(fixed_workspace, RESIDUAL_ACTIVATION_RESERVE + small_adjustment)
    residual_need = max(fixed_workspace, RESIDUAL_ACTIVATION_RESERVE + small_adjustment - stash)
    residual_floor = (residual_need if desktop else
                      max(fixed_workspace, RESIDUAL_ADMISSION_FLOOR + small_adjustment - stash))
    # Preserve the reference-canvas trial boundary while allowing smaller
    # requests to reach their geometry-aware placement below 5 GiB.
    gpu_minimum = max(fixed_workspace, min(5 * GiB, residual_floor))
    original_reserve_gpu = reserve_gpu
    # Let a foreground request spend growth headroom before rejecting it.
    # This is live free memory, not the card's nominal capacity: a busy larger
    # card benefits too. Keep admitted placements and explicit user reserves
    # unchanged. Below 10 GiB even the reduced reserve stays in the bounded
    # small-card path. Neither the working-set estimate nor RAM is relaxed.
    # The reduced floor is the same on Windows. A larger one there is
    # tempting, because over-allocating VRAM is backed by system memory
    # instead of failing and the result is a collapse in speed rather than a
    # recoverable error -- but the field does not support it and a refusal is
    # its own failure. Three complete Windows requests peaked at 10.50 GiB of
    # local usage against 10.70 GiB of live free VRAM, 0.20 GiB of margin,
    # with no over-budget sample in any of them. Raising the floor to 0.50
    # turned a 6.8 GiB card from admitted into refused and bought nothing the
    # field had measured. What protects Windows instead is the allocator
    # ceiling, which makes the caching allocator OOM rather than leaning on
    # WDDM, and the two bounds above: the head group may not exceed its
    # measured requirement, and the no-weights path stays on the platform
    # whose margin was measured.
    # The trigger keeps the decoder's whole workspace. The credit above is for
    # admission; the cards this reduction already covered spend the headroom
    # keeping attention outputs on the GPU, which is worth more than the margin.
    if (not desktop and gpu_reserve_gib is None and free_gpu < 10 * GiB
            and gpu_budget < max(residual_need, decode_workspace(canvas, roomy=True))):
        reserve_gpu = MIN_GPU_RESERVE_GIB
        request_gpu_budget = free_gpu - int(reserve_gpu * GiB)
        gpu_budget = request_gpu_budget - placement_workspace
    # A trial holds no block on the card: the fast mode's own matrices stay in host memory, and only the one in use is on
    # the card, about 180 MB (FAST2_PINNED_BYTES). Not their whole size decides whether it may start.
    trial_budget = gpu_budget + fast_weights
    # A capacity the caller set is a ceiling, and one shared pool is counted by its own rules: no trial there.
    allow_host_trial = allow_host_trial and ram_gib is None and not unified_memory(hardware)
    if (trial_budget < min(TRIAL_GPU_FLOOR, gpu_minimum) if allow_capacity_trial else gpu_budget < gpu_minimum) or (
            ram_budget < (min(TRIAL_HOST_FLOOR, ram_minimum) if allow_host_trial else ram_minimum)):
        raise ResourceBudgetError(hardware, gpu_total, ram_total, free_gpu, free_ram, reserve_gpu, reserve_ram,
                                  gpu_minimum_bytes=gpu_minimum + placement_workspace, ram_minimum_bytes=ram_minimum,
                                  gpu_requirement='estimated_floor' if gpu_budget < gpu_minimum and trial_budget >= TRIAL_GPU_FLOOR else None,
                                  canvas=canvas, gpu_reserve_explicit=gpu_reserve_gib is not None)
    if ram_budget < ENCODER_HOST_BYTES and not allow_host_trial:
        # Say so here rather than let a request spend a minute loading a
        # 14.6 GiB encoder and die before the first sampling step, which is
        # what a 10 GiB host did. Cached conditioning skips the encoder, so
        # this is what the note below offers.
        raise ResourceBudgetError(hardware, gpu_total, ram_total, free_gpu, free_ram,
                                  reserve_gpu, reserve_ram, canvas=canvas,
                                  gpu_minimum_bytes=gpu_minimum + placement_workspace, ram_minimum_bytes=ENCODER_HOST_BYTES,
                                  ram_requirement='text_encoder_host')
    # A foreground generation may try the existing bounded path below a
    # measured estimate after reclaiming owned idle caches. This does not add
    # capacity or spend the user's reserve; real allocator OOMs remain bounded
    # recoverable failures. Strict estimates remain the default for callers;
    # installation may preview this candidate without claiming it fits.
    capacity_trial = bool(allow_capacity_trial and gpu_budget < residual_floor)
    available = set(available_backends if available_backends is not None else {'cudnn', 'torch-flash'})
    if attention == 'auto':
        attention = next((name for name in ('sage2', 'torch-flash', 'cudnn') if name in available), '')
    legs = [tiers.RETIRED_ATTENTION.get(leg, leg) for leg in attention.split('/')]
    if len(legs) == 1:
        legs *= 2
    if len(legs) != 2 or any(leg not in available for leg in legs):
        raise ValueError('Requested attention backend is unavailable or failed its kernel probe: ' + attention)
    # Ampere's own plan exists for its bounded BF16 compute, which widens FP8
    # weights per projection: one attention window, and residency taken from
    # the activation table alone. Int8 projections run the same kernels on
    # every architecture, so they take the common plan. On a 12 GiB card
    # emulating Ampere the Ampere plan held four blocks and ran out of memory
    # in attention quantization (9.61 GiB allocated against 9.85 allowed),
    # where the common plan holds one and completes.
    ampere = hardware.architecture == 'ampere' and not int8
    # Small cards trade extra transfers for lower activation storage. The
    # 12 GiB native-FP8 preset comes from the matched 12/32 capacity experiments.
    small = gpu_budget < 10 * GiB
    # Lowering Windows headroom can lift a 12 GiB laptop across the old
    # 10 GiB boundary. Keep its affordable head-4 path in that narrow band
    # until the larger path's actual workspace fits; entering that path only
    # to fall back to CPU residuals would waste the newly available memory.
    if (desktop and not ampere and gpu_budget < 11 * GiB
            and gpu_budget < _vram().windows_workspace(effective_tokens, prefetch=False, ff_stash=not int8)):
        small = True
    # No gap between the small and twelve bands. A 0.25 GiB sliver used to fall
    # through both and take an unmeasured branch with three resident blocks,
    # which made residency drop as the budget grew: three blocks at 10.1 GiB
    # against one at 10.3 GiB.
    twelve = not small and gpu_budget < 14 * GiB
    # The second transfer slot is judged against what the card itself can hold.
    # A commit cap lowers what sampling may reserve, and the slot is one block
    # of that allowance: the checks below still give it up when the capped
    # budget cannot hold it with the workspace, and residency, which buys no
    # time, pays for it. Judging it against the capped budget instead removed
    # the slot from every 16 GiB card whose commit headroom put the cap under
    # 13.5 GiB, and each streamed layer was then copied between two layers'
    # compute. The small band sizes its resident blocks from the whole budget
    # and takes no allowance for the slot, so there the capped budget decides,
    # as it always has; slot_from_cap asks for the same where giving the slot
    # up is all that lets the cap keep the plan's compute shapes.
    slot_budget = (gpu_budget if commit_limit is None or small or slot_from_cap
                   else request_gpu_budget - placement_workspace)
    prefetch = prefetch_for_budget(slot_budget, twelve=not small and slot_budget < 14 * GiB, ampere=ampere,
                                   system=hardware.system)
    # The larger head group is worth about 10% at no extra peak at all. Paying
    # for its wider activation allowance out of residency, measured on an H200
    # at 1344x768x243 with the card as the ceiling:
    #
    #   cap 15 GiB   head 8 -> 16   9.93 -> 9.08 s/step   peak 14.68 both
    #   cap 16 GiB   head 8 -> 16   9.96 -> 8.99 s/step   peak 15.83 both
    #   cap 18 GiB   head 8 -> 16  10.05 -> 9.01 s/step   peak 16.61 both
    #   cap 20 GiB   head 8 -> 16  10.13 -> 9.10 s/step   peak 17.72/17.70
    #
    # The peaks are equal to the hundredth of a GiB: five fewer resident blocks
    # is 2.01 GiB, which is what the wider allowance asks for. The old 20 GiB
    # floor cost every card between there and the twelve band about a tenth of
    # its sampling time for nothing.
    #
    # Windows keeps the old floor for FP8. Its GPU output workspace below is
    # written for head 8 and was added for a 15.9 GiB card, which is the band
    # this moves; no Windows measurement covers the wider FP8 group there.
    #
    # Int8 without LoRA tries sixteen heads below the floor too, from the
    # twelve band up, and the two checks below narrow it where the measured
    # requirement or the head-8 workspace plus the wider group's surcharge does
    # not fit. LoRA keeps eight until the wider group is measured with it.
    # Measured under Windows on an RTX 5060 Ti 16 GB, int8, 1344x768x243
    # two-pass:
    #
    #   first pass,  18144 tokens   head 8 -> 16   14.25 -> 13.44 s/step
    #   second pass, 72576 tokens   head 8 -> 16   56.18 -> 55.04 s/step
    #
    # Local peaks did not rise: 14.29 -> 14.07 GiB in the first pass with the
    # same eight resident blocks, and the second pass with two blocks instead
    # of eight peaked at 10.59 against 13.31. Capped at a 12 GB card's 10.95
    # GiB, the first pass ran sixteen heads at a 10.42 GiB reserved peak with
    # no retry, and the second pass kept eight (14.55 and 57.5 s/step). The
    # wider group pays its surcharge out of residency, which buys under 2%;
    # where that would turn weights the host retains into per-step reads,
    # eight heads stay.
    if desktop:
        widened = int8 and not small and not lora and gpu_budget < 20 * GiB
        head = 16 if gpu_budget >= 20 * GiB or widened else 8
        # The band alone never checked whether the group's activations fit,
        # and on Windows nothing downstream would tell us: exceeding the card
        # is backed by system memory instead of failing, which is a silent
        # collapse in speed rather than an error the controller can recover.
        # The measured requirement is SM90's, and Windows needs at least that
        # much -- no expandable segments, and a compositor taking VRAM during
        # the run -- so it is a lower bound here and may only narrow the group,
        # never widen it. A 11 GiB card at 345 frames took head 8 against a
        # 10.00 GiB budget for a group measuring 10.53.
        while head > 4 and _vram().activation(head, effective_tokens) > gpu_budget:
            head //= 2
        # The GPU-output workspace below adds the wider group's surcharge to
        # its head-8 estimate, and a miss there moves attention outputs and
        # residuals to host memory. Narrow the group first; the second
        # transfer slot is given up below before anything is staged. A 32 GB
        # RTX 4080 SUPER at 1344x768x736 fit sixteen heads by 0.10 GiB, missed
        # their workspace by 4.77 and staged both, holding 14.5 of its 32 GB at
        # 360-595 s/step; eight heads needed 25.07 of its 30.40 GiB budget.
        # Without this, 26 to 30 s at 1344x768 staged and 31 to 38 s did not.
        if not small and not ampere:
            while head > 8 and (_vram().windows_workspace(effective_tokens, prefetch=False, ff_stash=not int8)
                                + _vram().activation(head, effective_tokens)
                                - _vram().activation(8, effective_tokens)) > gpu_budget:
                head //= 2
            def held(group):
                workspace = (_vram().windows_workspace(effective_tokens, prefetch=prefetch, ff_stash=not int8)
                             + _vram().activation(group, effective_tokens) - _vram().activation(8, effective_tokens))
                return max(0, min(RESIDENT_VRAM_CEILING, int((gpu_budget - workspace) / block_bytes)))
            # Groups wider than sixteen where the head-8 workspace, the wider
            # group's surcharge and the blocks the card holds anyway all fit:
            # in practice a two-pass request's first pass, whose spare memory
            # otherwise only caches layers that the second transfer slot
            # already hides. Same rule as the Linux branch below, against the
            # larger Windows workspace: keep the eight blocks every larger card
            # keeps, or more where RAM cannot take the rest, so a wider group
            # never moves weights to disk. Measured under Windows on an RTX 5060
            # Ti 16 GB, int8, 1344x768x243 two-pass with a 13.77 GiB budget, two
            # runs each: the first pass (18144 tokens) took 28 heads at 13.29
            # s/step against 13.60 with sixteen, peaking 12.57-12.96 GiB against
            # 12.50-12.79 as the pass cache gave up two or three layers; the
            # second pass was unchanged. All 56, forced, ran 13.09 at a 12.87
            # GiB peak; the workspace estimate keeps it to 28 there.
            #
            # RAM here is the request's budget, the figure the eight-head check
            # below uses, not the remembered peak: with a history credit the two
            # disagreed, and a group this rule took was then sent to eight,
            # below the sixteen allowed before. Only up to the token count
            # measured on Windows; a group's requirement at a given token count
            # does not depend on the card, so the bound is in tokens, not in
            # budget.
            if (int8 and not lora and head == 16 and effective_tokens is not None
                    and effective_tokens <= WINDOWS_WIDE_GROUP_TOKENS):
                keep = max(RESIDENT_TARGET, 50 - max(0, int((ram_budget - 2.5 * GiB) // block_bytes)))
                head = next((group for group in (ALL_HEADS, 28)
                             if held(group) >= max(RESIDENT_TARGET, min(keep, held(16)))), 16)
            if widened and head > 8:
                if ((50 - held(head)) * block_bytes + int(2.5 * GiB) > ram_budget
                        >= (50 - held(8)) * block_bytes + int(2.5 * GiB)):
                    head = 8
    else:
        # The widest group the request can afford at its own token count.
        # A fixed budget threshold cannot express this: 41472 tokens take
        # sixteen heads on an 8 GiB card and 102816 do not take eight on a
        # 10 GiB one, and the group is worth 13 to 51% where it fits.
        # Groups wider than sixteen only with room left for the blocks the
        # card holds anyway: the eight every larger card keeps, or more where
        # RAM cannot take the rest (ram_wants below), so a wider group never
        # moves weights to disk.
        held = max(RESIDENT_TARGET, 50 - max(0, int((retention_budget - 2.5 * GiB) // block_bytes)))
        head = next((group for group in _vram().head_groups()
                     if gpu_budget >= _vram().activation(group, effective_tokens)
                     + (held * block_bytes if group > 16 else 0)), 4)
    resident = (4 if ampere else 1) if twelve else 3
    residual_offload = False
    slot_credit = 0  # resident blocks given for the second transfer slot (Policy.estimate_resident_blocks)
    cpu_outputs = False
    no_weights = False
    if small:
        # Match the reference activation allowance to the actual geometry,
        # then spend remaining memory on useful residency.
        # Full-resolution Windows requests keep their existing conservative
        # path. Small canvases can use the wider measured group, paying its
        # larger allowance out of residency, never out of system reserves or
        # by moving attention outputs to the host just to widen the group.
        windows_int8_long_small = (desktop and int8 and not lora and legs == ['sage2', 'sage2']
                                   and effective_tokens is not None
                                   and WINDOWS_SMALL_HEAD8_FRAMES < canvas['frames'] <= WINDOWS_INT8_HEAD8_LONG_FRAMES
                                   and effective_tokens <= WINDOWS_INT8_HEAD8_LONG_ROWS)
        windows_small_head8 = (desktop and not ampere and legs == ['sage2', 'sage2']
                              and effective_tokens is not None
                              and (canvas['frames'] <= WINDOWS_SMALL_HEAD8_FRAMES
                                   or (not lora and canvas['frames'] <= WINDOWS_SMALL_HEAD8_LONG_FRAMES)
                                   or windows_int8_long_small)
                              and effective_tokens <= WINDOWS_SMALL_HEAD8_TOKENS)
        windows_int8_full = (desktop and not lora and legs == ['sage2', 'sage2']
                             and effective_tokens is not None
                             and (canvas['frames'] <= WINDOWS_SMALL_HEAD8_FRAMES or windows_int8_long_small)
                             and WINDOWS_SMALL_HEAD8_TOKENS < effective_tokens
                             <= (WINDOWS_INT8_HEAD8_TOKENS if int8 else 0 if ampere else WINDOWS_FP8_HEAD8_TOKENS))
        windows_int8_staged_head8 = (desktop and int8 and not lora and legs == ['sage2', 'sage2']
                                     and effective_tokens is not None
                                     and canvas['frames'] <= WINDOWS_SMALL_HEAD8_FRAMES
                                     and effective_tokens <= WINDOWS_INT8_STAGED_HEAD8_TOKENS)
        windows_int8_long = (desktop and int8 and not lora and legs == ['sage2', 'sage2']
                             and effective_tokens is not None
                             and not (canvas.get('reference_video_tokens') or canvas.get('reference_audio_tokens'))
                             and WINDOWS_INT8_HEAD8_TOKENS < effective_tokens <= WINDOWS_INT8_LONG_HEAD8_TOKENS)
        reserves = SMALL_ACTIVATION_RESERVES
        if windows_int8_long:
            four = dict(SMALL_ACTIVATION_RESERVES)[4]
            wanted = max(four + WINDOWS_INT8_HEAD8_EXTRA,
                         WINDOWS_INT8_LONG_HEAD8_BASE
                         + int(WINDOWS_INT8_LONG_HEAD8_PER_ROW * (effective_tokens - WINDOWS_INT8_HEAD8_TOKENS)))
            reserves = tuple((heads, max(need, wanted - small_adjustment) if heads == 8 else need)
                             for heads, need in reserves)
        if windows_int8_full:
            four = dict(SMALL_ACTIVATION_RESERVES)[4]
            extra = int(WINDOWS_INT8_HEAD8_EXTRA * effective_tokens / WINDOWS_INT8_HEAD8_TOKENS)
            reserves = tuple((heads, max(need, four + extra) if heads == 8 else need) for heads, need in reserves)
        if not desktop and head >= 8:
            # The measured requirement for the group this request can afford,
            # already scaled by its token count, so the band's own reference
            # allowance and its linear correction do not apply. The figure
            # includes the GPU attention outputs; the allowance added after
            # selection puts them back, so take them off here rather than
            # charge them twice -- doing that once bought a wider group by
            # moving the outputs to the host, which measured eight times
            # slower.
            selected = (head, _vram().activation(head, effective_tokens) - GPU_ATTENTION_OUTPUT_BYTES)
        else:
            available = [(heads, need) for heads, need in reserves
                         if heads <= 4 or not desktop or ((windows_small_head8 or windows_int8_full or windows_int8_long)
                             and gpu_budget >= need + small_adjustment + GPU_ATTENTION_OUTPUT_BYTES)]
            selected = next(((heads, need + small_adjustment) for heads, need in available
                             if gpu_budget >= need + small_adjustment), None)
        # An int8 budget a little above the four-head reserve admits that group
        # but cannot also hold its attention outputs, which then go to the host
        # with staged residuals: a slower placement than the no-weights route
        # below, although live VRAM already satisfies that route's gate. The
        # route is taken at every smaller budget, so a card with a little more
        # free memory must not be handed the slower one.
        # Windows reaches the same choice at every precision: there a four-head selection whose outputs do not fit
        # beside it ends in host outputs and residual staging, which the no-weights route beats on any card that
        # passes its gate (outputs on the card, nothing staged).
        outputs_would_leave_gpu = ((int8 or desktop) and selected is not None and selected[0] < 8
                                   and gpu_budget < selected[1] + GPU_ATTENTION_OUTPUT_BYTES)
        # Windows takes the routes only under the automatic reserve: a reserve the user set is kept, not spent.
        no_weights_route = not desktop or (windows_no_weights() and gpu_reserve_gib is None)
        # What the route's peak is checked against: live VRAM, and on Windows also what the commit headroom lets
        # sampling allocate (commit_limit), since card allocations are charged to commit there. Windows also keeps
        # its automatic VRAM reserve beside the peak: memory outside the PyTorch allocator (the CUDA context, library
        # workspaces) is not under the allocator ceiling, and the compositor can take VRAM during the run.
        no_weights_room = free_gpu - placement_workspace
        if desktop:
            no_weights_room -= int(automatic_gpu_reserve_gib(True, free_gpu) * GiB)
            if commit_limit is not None:
                no_weights_room = min(no_weights_room, commit_limit)
            # The route's peak was measured at 243 frames; longer requests must also fit the activation table's
            # four-head figure (measured with the residual and the outputs on the card, as this route keeps them).
            if effective_tokens is None or _vram().activation(4, effective_tokens) > no_weights_room:
                no_weights_route = False
        if ((selected is None or outputs_would_leave_gpu) and no_weights_route
                and no_weights_room >= SMALL_NO_WEIGHTS_PEAK + small_adjustment):
            # Hold no weights at all rather than move the residual stream to
            # the host. The card can take the whole activation path; what it
            # cannot take is that path plus a resident block. On an 8 GiB card
            # at 1344x768x243, against the residual-storage plan this replaces:
            #
            #   32 GiB RAM   34.76 -> 13.49 s/step   peak 7.68 GiB of 8.00
            #   16 GiB RAM   34.17 -> 14.75 s/step   peak 7.70 GiB of 8.00
            #
            # One resident block does not fit beside it -- 8.04 and 8.02 GiB,
            # over the card at both RAM values and both chunk sizes -- and the
            # block is worth under 1% against this path's 2.6x. Eight
            # heads do not fit either, and the head group rather than the
            # batching is why: window 1, 2 and 4 and both chunk sizes all
            # peaked exactly 8.02 GiB.
            #
            # The gate is live free VRAM rather than the budget, because the
            # growth headroom is what pays: the peak leaves 0.30 GiB of an
            # 8 GiB card where the reserve would hold back 0.50. That is the
            # same trade the reserve reduction below makes, for 2.6x instead
            # of for admission.
            #
            # Windows can take it too where FREEVIDEO_WINDOWS_NO_WEIGHTS=1 (windows_no_weights): the allocator ceiling
            # should turn the spill described below into an error the retries recover from; off until measured.
            #
            # Linux only. This is a measured whole-device peak with 0.20 to
            # 0.32 GiB of margin, not an arithmetic bound, and three things
            # stop that margin transferring to Windows: PyTorch has no
            # expandable segments there, so a tight allocation fragments
            # instead of growing a segment; the desktop compositor takes VRAM
            # during the run, so the live figure this gate reads can shrink
            # under it; and exceeding the card does not fail there. WDDM backs
            # the excess with system memory silently, which is catastrophically
            # slow rather than an error the controller can recover. A platform
            # with no error to catch needs a margin it has measured.
            selected = (4, SMALL_ACTIVATION_RESERVE + small_adjustment)
            no_weights = True
        # Linux only. With the outputs in host memory every branch of this band now stages the residual as well (see
        # `residual_offload or cpu_outputs` below), so on Windows this route would only move the outputs of the staged
        # placement it replaces to the host: the same staging plus 19-36% for the host outputs.
        if (selected is None and not desktop
                and reserve_gpu == original_reserve_gpu
                and no_weights_room >= SMALL_HOST_OUTPUT_PEAK + small_adjustment
                and gpu_budget < SMALL_HOST_OUTPUT_PEAK + GPU_ATTENTION_OUTPUT_BYTES):
            # The same no-weights path one card size down, where the budget
            # cannot also cover the attention outputs, so they stay in host
            # memory. Leaving the reserve below the budget keeps them there and
            # holds no blocks, which is the configuration measured.
            #
            # The second condition is what keeps this to that configuration. An
            # 8 GiB card with 7.5 GiB live has a 7.00 GiB budget, which does
            # cover the outputs on the card -- and then the peak to beat is the
            # 7.68-7.70 GiB the branch above measured, against 7.5 of live
            # VRAM. That card keeps staging, as its own test says.
            #
            # The reserve condition is the other half of that. This route
            # trades peak for speed, and a card whose growth reserve has
            # already been reduced to be admitted at all has nothing left to
            # trade: a 6.8 GiB free card reaches a 6.60 budget only by
            # spending 0.30 of its reserve, and stacking a higher-peak route
            # on top of that is two risks for one gain. Those keep staging.
            #
            # This is what the 7 GiB band should have been running. It reached
            # the residual-staging route below because that route's gate asks
            # for 6.4 GiB of budget while the no-weights gate above asks for
            # 7.8 GiB of live VRAM -- and 7.8 was measured with the outputs on
            # the card. With them in host memory the same path peaks 6.33 GiB
            # on a 7 GiB card, which the gate above never asked about. The
            # staging it replaces moves 158 GB over PCIe every step for
            # nothing: measured at 1344x768x243, whole-device peak 6.33 either
            # way, at 8, 12, 16 and 32 GiB of RAM.
            #
            #   staging on   39.07  38.37  --     38.25 s/NFE
            #   staging off  22.64  21.65  21.09  19.04
            #
            # Also measured at consumer compute, because this cluster's card
            # is not the target: at an MPS thread share of 6%, calibrated to
            # reproduce an RTX 4080 Laptop's measured 101.6 s/NFE, the pair is
            # 136.78 against 118.77 -- 1.15x rather than 2.05x, since the
            # staging is PCIe-bound and does not scale with the cards. A
            # consumer card's narrower bus makes 1.15x the floor, not the
            # estimate. Linux only, for the reasons the branch above gives.
            selected = (4, SMALL_HOST_OUTPUT_PEAK + small_adjustment)
        if selected is None and (gpu_budget >= residual_floor or capacity_trial):
            # Four heads here too: the 8 GiB corner above takes this path and
            # measured the same peak as two with 18% less sampling time.
            selected = (4, residual_need)
            # Staging stays on here, and the measurement that said otherwise
            # was reading an allocator rather than a requirement. On an H200
            # with the capacity simulated, complete eight-step requests at
            # three budgets peaked identically with staging on and off --
            # 6.267 -> 6.098 both ways, 35.03 against 19.12 s/NFE -- so
            # staging looked like pure cost. It is not. Both configurations
            # were then run at that budget on the RTX PRO 6000 the budget came
            # from, and with the outputs in host memory and no staging the
            # first sampling step died trying to allocate 112 MiB with 18.86
            # MiB free, at a 7.665 GiB whole-device peak. With staging the
            # same request completed at 6.712 GiB and 36.86 s/NFE. Staging is
            # worth 0.95 GiB of peak in this band; expandable_segments only
            # made the H200's peak track its budget because nothing there
            # enforced one.
            #
            # This mattered in production, not in theory: every Linux card
            # with 6.6 to 7.2 GiB of visible free memory -- the 8 GiB consumer
            # band -- was being handed exactly the configuration that died.
            # Windows always staged, so it was never exposed.
            # benchmarks/pro6000-verification/results-pro6000.md.
            residual_offload = True
        if selected is None:
            # Use the same recoverable admission error as the coarse floor.
            # A plain ValueError bypasses the controller's one idle-cache
            # release/remeasurement and loses the actual request shortfall.
            raise ResourceBudgetError(hardware, gpu_total, ram_total, free_gpu, free_ram,
                                      reserve_gpu, reserve_ram, gpu_minimum_bytes=residual_floor + placement_workspace,
                                      gpu_requirement='estimated_working_set', canvas=canvas,
                                      gpu_reserve_explicit=gpu_reserve_gib is not None)
        head, reserve = selected
        # The host attention-output buffer was tied to this band with no
        # arithmetic behind it. It saves 0.04 to 0.23 GiB of peak and costs 19%
        # to 36% of sampling time -- 400 host round trips per request, 50
        # blocks by 8 steps -- measured at four corners of the band. Keep the
        # outputs on the GPU when the budget covers their peak, and let
        # residency pay for them: residency buys under 1% here, so one block is
        # a good price for a fifth to a third of the sampling time. When the
        # budget cannot cover them the host buffer stays, which is what the
        # 9 GiB/1344x768x345 corner needs.
        staged_need = residual_need + GPU_ATTENTION_OUTPUT_BYTES
        if int8:
            staged_need = _vram().int8_output(effective_tokens, windows=desktop, full_tail=lora, below_measured=desktop)
            if desktop:
                staged_need = min(fp8_residual_need + GPU_ATTENTION_OUTPUT_BYTES, staged_need or float('inf'))
        reduced = free_gpu - int(MIN_GPU_RESERVE_GIB * GiB) - placement_workspace
        reduced_covers = (hardware.system == 'Linux' and not int8 and gpu_reserve_gib is None and free_gpu < 7.5 * GiB
                          and reserve_gpu > MIN_GPU_RESERVE_GIB and reduced >= reserve + GPU_ATTENTION_OUTPUT_BYTES)
        if (not residual_offload and not no_weights and not reduced_covers and staged_need
                and staged_need <= gpu_budget < reserve + GPU_ATTENTION_OUTPUT_BYTES):
            # The unstaged route has room for itself but not for the outputs: it would move them to host memory and
            # stage the residual as well. Staging alone fits, and a slightly smaller budget already takes it.
            head, reserve, residual_offload = 4, residual_need, True
        if int8 and residual_offload and not no_weights:
            # Int8 staging keeps its outputs on the GPU only where the measured
            # requirement of that placement fits; GPU_ATTENTION_OUTPUT_BYTES
            # was an FP8 surcharge absorbed by that path's larger estimate.
            # Windows has its own measurement (INT8_GPU_OUTPUT_PEAKS_WINDOWS)
            # and keeps the FP8-derived estimate wherever that one is lower.
            need = staged_need
            cpu_outputs = gpu_budget < need
            if not cpu_outputs:
                reserve = max(reserve, need)
                if windows_int8_staged_head8 and head == 4:
                    # Charged over the Windows measurement itself, not the
                    # lower FP8-derived estimate kept below its first token
                    # count. Never with the outputs in host memory: eight
                    # heads there measured eight times slower.
                    wider = (max(reserve, _vram().int8_output(effective_tokens, windows=True))
                             + int(WINDOWS_INT8_HEAD8_EXTRA * effective_tokens / WINDOWS_INT8_HEAD8_TOKENS))
                    if hardware.architecture == 'ampere':
                        wider += int(WINDOWS_INT8_HEAD8_AMPERE_EXTRA * effective_tokens / WINDOWS_INT8_HEAD8_TOKENS)
                    if gpu_budget >= wider:
                        head, reserve = 8, wider
        else:
            cpu_outputs = not no_weights and gpu_budget < reserve + GPU_ATTENTION_OUTPUT_BYTES
            if cpu_outputs and reduced_covers:
                # Host outputs plus staging cost 70 to 100 times the sampling
                # time, so a shortfall of a few MiB must not select them while
                # the minimum growth reserve would cover the outputs. A 6 GiB
                # card at 20 steps missed by 13 MiB (the modulation tables
                # grow with steps) and the same request one step count lower
                # ran the plain route in 211 s. The plain route peaked 5312 MiB
                # of a 6246 MiB cap at 6.1 GiB, so the reduced reserve is the
                # same trade the residual admission above already makes.
                reserve_gpu = MIN_GPU_RESERVE_GIB
                request_gpu_budget = free_gpu - int(reserve_gpu * GiB)
                gpu_budget = reduced
                cpu_outputs = False
            if not cpu_outputs:
                reserve += GPU_ATTENTION_OUTPUT_BYTES
        # Outputs in host memory means the budget could not cover them on the
        # card, which is exactly the regime the PRO 6000 run measured: there,
        # not staging cost 0.95 GiB of peak and died in the first sampling
        # step. So every branch in this band that moves the outputs to the
        # host stages as well, not just the one that computes residual_need.
        # Without this the host-output branch alone still handed the dead
        # configuration to every Linux card with 6.7 to 7.2 GiB free.
        residual_offload = residual_offload or cpu_outputs
        if desktop and not residual_offload:
            # The old linear geometry discount may undercut the measured
            # token table at intermediate canvases. Residency must fund that
            # difference instead of spending the smaller OS reserve.
            reserve = max(reserve, _vram().activation(head, effective_tokens))
        # Residency comes last because it buys under 1% here: measured H2D
        # weight traffic is 6.78 s of 878 s sampling, and block 45 on mapped
        # weights ran no slower than block 5 on pinned weights. It still
        # relieves host RAM, so the leftover goes to it rather than staying idle.
        resident = max(0, min(RESIDENT_VRAM_CEILING, int((gpu_budget - reserve) / block_bytes)))
        if desktop and int8 and residual_offload:
            # Except int8 staging on Windows, where that leftover is what absorbs
            # fragmentation and a desktop budget that can shrink mid-run. On an
            # RTX 3090 capped at 4.76 GiB, 1184x672x243 with outputs in host
            # memory and two blocks peaked at 4.39 GiB allocated, 4.61 reserved,
            # after two allocator retries; 1344x768x243 without blocks, 3.88 and
            # 4.52 with none. Every 0.3.2 Windows staging plan held no blocks.
            resident = 0
        windows_int8_small = (desktop and int8 and not lora and legs == ['sage2', 'sage2'] and effective_tokens is not None
                              and canvas['frames'] <= WINDOWS_SMALL_HEAD8_FRAMES
                              and effective_tokens <= WINDOWS_SMALL_HEAD8_TOKENS)
        # The small-request swap was measured without references: with them the reference fit decides the window. Nor where
        # host memory cannot hold every block that is copied: one slot reads the next of those from the drive beside the
        # compute (offload.LayerOffloader, host prefetch), two do not, and which is faster there is not measured.
        swap_held = (50 - max(0, resident - 1)) * block_bytes + int(2.5 * GiB) <= ram_budget
        if (((windows_int8_full and (swap_held or not windows_int8_long_small)) or (windows_int8_small and new_slot_rules and swap_held and not reference_rows)) and not residual_offload
                and not prefetch and resident >= 1):
            # The second transfer slot in place of one resident block. A two-pass request's first pass needs it more than
            # its second: the fewer the tokens, the larger the share of a step the copies take. Measured 960x544 int8,
            # same bits: a 9.7 GiB budget's first-pass steps 11% faster (seven blocks either way); a 7.0 GiB budget,
            # four blocks against three and the slot, first pass 11% and second pass 17% at the lower quartile.
            prefetch, resident = True, resident - 1
            # Only the small-request swap is new to the time model; the full-canvas one is in its fit already.
            slot_credit = 0 if windows_int8_full else 1
    pinned_like = None
    whole_stack = False
    if not small:
        # One measured requirement for the group in use, so the block count is
        # continuous across the band edges rather than restarting at each.
        card_blocks = int((gpu_budget - _vram().activation(head, effective_tokens)) / block_bytes)
        resident = max(0, min(RESIDENT_VRAM_CEILING, card_blocks))
        # The card holds every block with the activations to spare: keeping them
        # all there costs no host copy and no locked pages, and the sampling
        # latents come out the same (measured at 1280x704, 96 GB).
        # Windows keeps its own margin: the display can take card memory mid-run.
        # Unified memory holds nothing in host memory either, so there every
        # block left out was read from the model file again at each step.
        whole_stack = ((hardware.system != 'Windows' or unified_memory(hardware)) and
                       gpu_budget - _vram().activation(head, effective_tokens) - WHOLE_STACK_MARGIN >= 50 * block_bytes)
        if whole_stack and hardware.system == 'Windows':
            # The workspace measured on Windows is larger than that margin where the blocks just fit, so they also have
            # to fit beside it, counted as below without the second transfer slot: no block is moved then.
            workspace = (_vram().windows_workspace(effective_tokens, prefetch=False, ff_stash=not int8, small_canvas=True)
                         + max(0, _vram().activation(head, effective_tokens) - _vram().activation(8, effective_tokens)))
            whole_stack = gpu_budget - workspace >= 50 * block_bytes
        # The pinned subset below keeps the size sixteen heads give it: a
        # wider group's activations come out of the same budget, and a lower
        # count here would only lock more host memory, which no run measured.
        if head > 16:
            pinned_like = max(0, min(RESIDENT_VRAM_CEILING,
                                     int((gpu_budget - _vram().activation(16, effective_tokens)) / block_bytes)))
    # Placement alone is numerically neutral. Scale the activation allowance
    # with the actual token count before spending memory on resident weights.
    # The small staging path is anchored to the complete 243-frame Ada run;
    # the larger path to the complete 345-frame Linux capacity run. This is
    # a starting estimate, not a peak extrapolated from incomplete steps.
    geometry_adjustment = 0
    if canvas is not None:
        reference_tokens = (72 if small else 102) * 1008
        variable_gib = 4.6 if small else (6. if head == 8 else 7.5)
        geometry_adjustment = int(variable_gib * GiB * (effective_tokens / reference_tokens - 1.))
        # No geometry credit on top of the measured requirement: that is
        # already a function of the token count, so crediting a shorter
        # request again counted the same discount twice. At 72576 tokens
        # against the old 102816-token reference it added five blocks to a
        # 15 GiB card, and the plan then peaked 16.65 GiB against a 14.50
        # budget. The small path keeps its own correction, which applies to
        # a reference figure rather than to a measurement.
    windows_workspace = None
    windows_activation_limited = False
    if desktop and not ampere and not small:
        # The twelve-band formula predates GPU attention outputs and the full
        # FF stash. In addition, crediting a shorter geometry against its old
        # 345-frame anchor added five blocks to a request that already OOMed.
        # Budget the current execution path before host placement is planned.
        windows_workspace = _vram().windows_workspace(effective_tokens, prefetch=prefetch, ff_stash=not int8,
                                                         small_canvas=True)
        windows_workspace += max(0, _vram().activation(head, effective_tokens) - _vram().activation(8, effective_tokens))
        if (new_slot_rules and int8 and not lora and legs == ['sage2', 'sage2'] and not prefetch and not residual_offload
                and gpu_budget < PREFETCH_GPU_BUDGET and not reference_rows
                and windows_workspace + _vram().block_bytes() <= gpu_budget
                and (50 - max(0, min(resident, int((gpu_budget - windows_workspace) / block_bytes)) - 1)) * block_bytes
                + int(2.5 * GiB) <= ram_budget):
            # The second transfer slot below 13.5 GiB too, for one resident block: with most of the stack streamed,
            # each layer copied between two layers' compute adds its transfer to the step. The checks below still
            # give the slot up before it costs host retention or the workspace itself. Only where host memory holds every
            # copied block (as for the small requests above), below the line where
            # Windows has the slot anyway, and without references (their fit sets the window batch; not measured).
            # Measured with an 11.2 GiB budget, 960x544 / 10 s int8, five resident blocks against four and the
            # slot: second-pass steps 20% faster at the lower quartile, first-pass steps 3% (the fastest 17%), the
            # same bits.
            prefetch = twelve_slot = True
            windows_workspace += _vram().block_bytes()
        else:
            twelve_slot = False
        if prefetch and gpu_budget < 14 * GiB:
            # Saving a transfer slot must not turn fully retained host weights
            # into per-step disk reads. Compare both placements, including the
            # full FF workspace, before spending that slot.
            with_slot = min(resident, max(0, int((gpu_budget - windows_workspace) / block_bytes)))
            without_slot = min(resident, max(0, int((gpu_budget - windows_workspace + BLOCK_BYTES) / block_bytes)))
            host_need = (50 - with_slot) * block_bytes + int(2.5 * GiB)
            if host_need > ram_budget >= (50 - without_slot) * block_bytes + int(2.5 * GiB):
                prefetch = False
                windows_workspace -= BLOCK_BYTES
        # The second transfer slot is worth about 2.5%; host attention outputs
        # and a host residual cost 15% to 2x. Give up the slot first.
        if prefetch and windows_workspace > gpu_budget >= windows_workspace - BLOCK_BYTES:
            prefetch = False
            windows_workspace -= BLOCK_BYTES
        # The statistics of the linear branch build one float32 tensor per head group, tokens x heads x 128, beside
        # the workspace. Blocks were counted to the byte, so the part of a block left over was all the room that
        # tensor had, and a Windows card that fragments could not hand it out.
        # The workspace curves of the 12 and 16 GB cards were fitted to measured peaks, which already hold that
        # tensor; only the larger cards, which have no such fit, reserve it separately.
        statistics = (_vram().linear_statistics(head, effective_tokens) if gpu_budget > WINDOWS_STATISTICS_RESERVE_FROM
                      and hardware.architecture not in UNIFIED_MEMORY_ARCHITECTURES else 0)
        held_before = resident
        resident = min(resident, max(0, int((gpu_budget - windows_workspace - statistics) / block_bytes)))
        if twelve_slot and prefetch:
            slot_credit = min(held_before, max(0, int((gpu_budget - windows_workspace + _vram().block_bytes() - statistics)
                                                      / block_bytes))) - resident
        # Do not enable FF recomputation merely to retain all host mappings.
        # Native 5060 Ti measurements show that doing so makes the same layer
        # 18% slower. Reopening an unpinned layer can hit the OS file cache and
        # overlap compute; it is not proof of physical disk traffic. Keep the
        # full FF workspace and bound host storage below. Recompute remains a
        # capacity/recovery option and an explicitly measurable tuning option.
        if windows_workspace > gpu_budget:
            # Zero resident weights is not a solution when activations alone
            # exceed the budget. Report 177 still admitted head 8 at 107856
            # tokens: 15.42 GiB workspace against 12.99 GiB, then OOMed with
            # 59 GiB of physical RAM and 303 GiB of commit still available.
            # Use the existing bounded path before the first sampling step.
            # In particular, do not credit FF recomputation here: Ada rowwise
            # FF already tiles its activations, so that flag saves nothing.
            if gpu_budget < residual_floor and not capacity_trial:
                raise ResourceBudgetError(hardware, gpu_total, ram_total, free_gpu, free_ram,
                    reserve_gpu, reserve_ram, gpu_minimum_bytes=residual_floor + placement_workspace,
                    gpu_requirement='estimated_working_set', canvas=canvas,
                    gpu_reserve_explicit=gpu_reserve_gib is not None)
            head = 4
            residual_offload = True
            # Staging the residual alone is the placement measured under
            # Windows (INT8_GPU_OUTPUT_PEAKS_WINDOWS): 1920x1088x362 peaked at
            # 11.27 GiB reserved, where outputs in host memory pinned another
            # 6 GiB of RAM for a slower step.
            gpu_need = _vram().int8_output(effective_tokens, windows=True, full_tail=lora) if int8 else None
            cpu_outputs = gpu_need is None or gpu_budget < gpu_need
            prefetch = False
            # Do not immediately spend the saved activation space on weights.
            # A complete local request can supply measured placement later.
            resident = 0
            windows_workspace = residual_need if cpu_outputs else max(residual_need, gpu_need)
            windows_activation_limited = True
    if capacity_trial:
        head, resident, prefetch = 4, 0, False
        cpu_outputs = residual_offload = True
    window_batch = 1 if ampere else 4
    roomier = None
    if (desktop and int8 and legs == ['sage2', 'sage2'] and stage == 'generation' and canvas is not None
            and counted and not capacity_trial and not cpu_outputs and not whole_stack and fast_mode(canvas) == 'none' and not unified_memory(hardware)):
        from .frame_preview_decoder import reserve_bytes
        room = gpu_budget - (0 if preview_charged else reserve_bytes(canvas['width'], canvas['height']))
        roomier = _roomier(hardware, canvas, effective_tokens, room, block_bytes, heads=head, staged=residual_offload,
                           slot=prefetch, resident=resident, most=RESIDENT_VRAM_CEILING, window_batch=window_batch, whole=full_attention, lora=lora,
                           loaded=loaded_blocks or 0, wanted=resident if small else max(RESIDENT_TARGET, 50 - max(0, int((ram_budget - 2.5 * GiB) // block_bytes))))
    if roomier is not None:
        roomier_before = head, residual_offload, resident
        head, resident, windows_workspace = roomier
        residual_offload = windows_activation_limited = no_weights = False
    fast_host = fast_host_bytes(canvas, stage)  # the fast mode's pinned matrices and its pixel head's features
    residual_host = residual_host_headroom(canvas) if residual_offload else 0
    host_activation = (2. if small or cpu_outputs else .5) * GiB + residual_host + fast_host
    # Blocks the card has to hold because host memory cannot (see ram_wants below).
    ram_wants = max(0, 50 - max(0, int((retention_budget - host_activation - 2 * GiB) // block_bytes)))
    reference_fitted = None
    text_rows = canvas.get('reference_text_tokens') if canvas is not None else None
    # Sampling only: the other stage, 'encoding', runs before the references have a length and holds no attention.
    # reference_fit was measured on attention with windows; a placement counted without them has the references in its count.
    if (not (roomier is not None and full_attention) and text_rows and reference_rows >= REFERENCE_FIT_ROWS and stage == 'generation'
            and tuple(hardware.capability) in REFERENCE_FIT_CAPABILITIES):
        rows = effective_tokens + text_rows + int(AUDIO_ROWS_PER_FRAME * canvas['frames'])
        room = gpu_budget - REFERENCE_MARGIN.get(hardware.system, REFERENCE_MARGIN_DEFAULT)
        planned = (head, window_batch, 50 if whole_stack else resident, prefetch)
        fitted = reference_fit(canvas, rows, room, head=head, window_batch=window_batch,
                               resident=planned[2], prefetch=prefetch, block_bytes=block_bytes, needed=ram_wants)
        if loaded_blocks is not None and fitted[2] < loaded_blocks:
            # A pass cannot take the load's blocks off the card, so its attention narrows beside them instead.
            fitted = reference_fit(canvas, rows, room, head=head, window_batch=window_batch, resident=loaded_blocks,
                                   prefetch=prefetch, block_bytes=block_bytes, needed=loaded_blocks)
            if fitted[2] < loaded_blocks:  # nothing fits beside them: the narrowest work there is
                fitted = min(head, 4), 1, loaded_blocks, False
        if fitted != planned:
            head, window_batch, held, prefetch = fitted
            whole_stack = whole_stack and held == 50
            resident = min(resident, held)
            reference_fitted = (rows, planned, (head, window_batch, held, prefetch))
    pin = max(0, min(22_000_000_000, retention_budget - HOST_WEIGHT_HEADROOM - fast_host - table_host)) / 1e9
    pin = min(pin, (50 - (resident if pinned_like is None else pinned_like)) * block_bytes / 1e9)
    if small:
        # Only locking every offloaded layer removes the offloader's own
        # staging buffers, so a partial pin pays full memory for both: a
        # 16.2 GB plan locked 14.51 GiB, left nothing for those buffers and
        # failed the request. All or nothing here.
        #
        # Locking all of them is worth about 3%. The figure this used to cite
        # -- 0.57%, from 4.97 s of host staging in 878 s of sampling -- was
        # measured when a step took 110 s. A step is now 12.6 s, and the same
        # comparison at that speed, changing only the lock:
        #
        #    8 GiB card   12.89 -> 12.53 s/step   peak 7.69 -> 7.72
        #    9 GiB card   13.03 -> 12.62          peak 8.34 -> 8.34
        #   10 GiB card   13.00 -> 12.61          peak 9.33 -> 9.33
        #
        # So 2.8 to 3.1% for at most 0.03 GiB of VRAM. Prefetching on top of
        # it took another 2.5% at 10 GiB but overran an 8 GiB card by 0.04,
        # so that stays on its own budget threshold.
        #
        # The streaming branch below recomputes the pin against its own host
        # headroom, so the all-or-nothing test is applied after it rather
        # than here.
        pass
    # Reopening a layer releases its mapping after the transfer slot is filled.
    # Use this only when keeping all offloaded mappings would exceed live RAM.
    # Larger machines keep the faster persistent mappings and optional pins.
    # Where the fast mode's host bytes were measured (Linux, outputs and residuals on the GPU),
    # they are not a reason to stream, and the RAM floor is the measured working set beside them. Elsewhere the plan
    # stays as it was: the host bytes count toward streaming and the floor is the video stage's beside them.
    fast_measured = hardware.system == 'Linux' and not (small or cpu_outputs or residual_offload)
    # Residency is not a way to spend spare VRAM: 8 blocks measured faster
    # than 29 or 48 at the same cap. What it is for is keeping the rest of the
    # model in RAM, because rereading weights from disk every step dominates a
    # request. So hold the smallest number RAM asks for, and no more -- which
    # makes the two capacities covariates rather than independent axes:
    #
    #   RAM 32 GiB   the host takes all 50   ->  hold 8
    #   RAM 24 GiB   the host takes all 50   ->  hold 8
    #   RAM 20 GiB   the host takes 40       ->  hold 10
    #   RAM 16 GiB   the host takes 31       ->  hold 19
    #
    # A card too small for what RAM asks still streams from disk; the retained
    # subset below is what bounds that case.
    if not small:
        resident = min(resident, max(RESIDENT_TARGET, ram_wants))
        if whole_stack:
            resident, pin = 50, 0.
        elif (int8 and not lora and hardware.system == 'Linux' and not unified_memory(hardware)
                and not reference_rows and stage == 'generation' and not capacity_trial):
            lockable = max(0, min(22_000_000_000, retention_budget - HOST_WEIGHT_HEADROOM - fast_host - table_host))
            more = vram_models.blocks_with_room('full' if full_attention else 'hybrid', gpu_budget, effective_tokens, resident,
                                                block_bytes, lockable)
            if more is not None:
                resident, pin = more, min(lockable, (50 - more) * block_bytes) / 1e9
    # Windows reads non-streamed offloaded blocks into private memory (pread;
    # a section view would be charged to commit in full). The RAM guard counts
    # it, it cannot be reclaimed, and pins planned after that load-all pass find
    # no room: after a 20 s request, 27.98 GiB RTX 5060 Ti, the next 768p plan
    # crossed this threshold and sampled with 21.2 GiB private, nothing pinned
    # and 2.5 GiB available. Streaming pins a bounded subset block by block and
    # keeps read-only views of the rest, which avoid rereads while RAM allows.
    streamed_weights = ((hardware.system == 'Windows' and resident < 50)
                        or (50 - resident) * block_bytes + host_activation - (fast_host if fast_measured else 0)
                        + 2 * GiB > retention_budget)
    fast_floor = ((FAST2_HOST_FLOOR_BYTES if fast_measured else ram_minimum) + fast_host
                  if fast_host and resident < 50 else 0)
    # The placement with attention outputs and the residual in host memory holds locked buffers that grow with the request.
    staging_growth = host_staging_growth(canvas) if canvas is not None and cpu_outputs and residual_offload and stage == 'generation' else 0
    staging_floor = ram_minimum + staging_growth if staging_growth else 0
    if ram_budget < staging_floor and not allow_host_trial:
        raise ResourceBudgetError(hardware, gpu_total, ram_total, free_gpu, free_ram, reserve_gpu, reserve_ram,
                                  gpu_minimum_bytes=gpu_minimum + placement_workspace,
                                  ram_minimum_bytes=max(ram_minimum, staging_floor), canvas=canvas,
                                  ram_requirement='host_staging', gpu_reserve_explicit=gpu_reserve_gib is not None)
    if ram_budget < fast_floor and not allow_host_trial:
        # A fast plan that offloads blocks holds the adapter's matrices and the features beside its measured working set.
        raise ResourceBudgetError(hardware, gpu_total, ram_total, free_gpu, free_ram, reserve_gpu, reserve_ram,
                                  gpu_minimum_bytes=gpu_minimum + placement_workspace,
                                  ram_minimum_bytes=max(ram_minimum, fast_floor), canvas=canvas,
                                  gpu_reserve_explicit=gpu_reserve_gib is not None)
    if unified_memory(hardware):
        # Nothing is kept in host memory there (retention_budget is 0): only blocks the GPU does not hold are read.
        streamed_weights = resident < 50
    if streamed_weights:
        # When the remaining weights exceed RAM, a bounded retained subset
        # prevents rereading those bytes every step. This addresses disk I/O,
        # unlike pinning already-cached mappings (under 1% in the Ada trace).
        # Weight rereads dominate a disk-backed request. Reserve the working
        # memory of this execution path, not the unrelated Windows CPU-output
        # path's 8 GiB. Runtime still clamps against live physical/cgroup RAM.
        # Name the decision, not the band. `small` used to imply the host
        # attention buffer, so passing it here described the execution path;
        # now the buffer follows the budget, and a small-band request that
        # keeps its outputs on the GPU was still reserving the host-output
        # allowance -- 5.00 GiB instead of 3.50 at this geometry, so 1.5 GiB
        # of pinning it could have used, about four blocks it re-read instead.
        host_headroom = (weight_cache_headroom(system=hardware.system, streamed=True,
                                               cpu_outputs=cpu_outputs, canvas=canvas)
                         if ram_budget >= 8 * GiB or budget.get('ram_taken_bytes') else HOST_WEIGHT_HEADROOM)
        host_headroom += residual_host + fast_host + table_host
        pin = max(0, min((50 - resident) * block_bytes, retention_budget - host_headroom)) / 1e9
    if small and not streamed_weights and pin * 1e9 < (50 - resident) * block_bytes:
        # All or nothing only when the weights already sit in RAM. On a
        # disk-backed request the partial pin is not a transfer optimisation
        # at all -- it is the bounded retained subset that stops those bytes
        # being reread every step, which is the larger cost there.
        pin = 0.
    host_trial = allow_host_trial and ram_budget < max(ram_minimum, staging_floor, fast_floor)
    if host_trial:
        pin = 0.
    windows_cpu_head_limited = False
    if (desktop and int8 and not lora and stage == 'generation' and not capacity_trial
            and head == 4 and residual_offload and cpu_outputs and streamed_weights and resident == 0):
        head4_need = windows_int8_cpu_output_need(effective_tokens, canvas)
        if head4_need is not None and head4_need > gpu_budget:
            # Fund activations before dispatch. Keep residency, windows, host
            # caching and every other compute/placement choice intact.
            head = 2
            windows_cpu_head_limited = True
    counted_heads = False
    if (small and desktop and int8 and not lora and legs == ['sage2', 'sage2'] and head == 4 and not four_heads and roomier is None
            and stage == 'generation' and canvas is not None and counted and not capacity_trial and not host_trial and not whole_stack
            and not no_weights and not full_attention and not reference_rows and not text_rows and window_batch == 4
            and hardware.architecture in ('ada', 'blackwell-rtx') and fast_mode(canvas) == 'none' and not unified_memory(hardware)):
        from .frame_preview_decoder import reserve_bytes
        room = gpu_budget - (0 if preview_charged else reserve_bytes(canvas['width'], canvas['height']))
        counted_heads = _eight_heads(hardware, canvas, effective_tokens, room, block_bytes, blocks=resident + bool(prefetch),
                                     way='host' if cpu_outputs else 'staged' if residual_offload else 'direct')
        head = 8 if counted_heads else head
    engine = dict(attention='/'.join(legs), prefetch=prefetch,
                  adaln_cache=True, adaln_disk_cache=True, inference_kernels=True,
                  # One chunk size for every band, on neutrality rather than
                  # speed. The small band's 512 measured 13.3% slower at a
                  # 10 GiB cap -- 32.95 against 28.58 s/step -- but only while
                  # the attention outputs still went to host memory. With them
                  # kept on the GPU the host round trips are gone, the FF loop
                  # is off the critical path, and the same caps measure within
                  # 1.5%: 36.55, 20.35 and 20.51 s/step at 8, 9 and 10 GiB.
                  # So this claims no speed. It is kept because the peak is
                  # identical at all twelve verified caps, because a slice is
                  # chunk x width x 2 bytes and so costs a fixed 47 MiB at any
                  # geometry, and because it drops a conditional tied to a band
                  # whose other couplings proved mispriced. The head-dependent
                  # 1024 it replaces was unreachable: only the small band had a
                  # head group under 8, and it took the 512.
                  ff_chunk=2048, head_chunk=head,
                  head_parallelism=1,  # Increased only by a locally validated tuning profile.
                  projection_chunk=1024, offload_refiner=True,
                  attention_cpu_outputs=cpu_outputs, grouped_attention_outputs=cpu_outputs,
                  residual_offload=residual_offload,
                  # Do not recompute unconditionally. Earlier runs saved no
                  # peak VRAM: reserved
                  # matched the recomputing run to the byte across three probe
                  # steps (6.63, 7.37, 8.11 GiB) because those activations are
                  # freed within each block, while it cost 5% of sampling time.
                  fp8_ff_recompute=(capacity_trial and hardware.capability[0] >= 10 and not int8), cache_refined_text=True,
                  resident_blocks=resident, pin_host_gb=round(pin, 3),
                  stream_weights=streamed_weights,
                  # Larger looped batches are optimization candidates; full
                  # request comparison validates numerical equivalence.
                  # Window batching is close to free at the bottom too. On an
                  # 8 GiB card, window 1 measured 13.75 s/step at a 7.68 GiB
                  # peak and window 4 measured 12.88 at 7.69, so 6.3% for
                  # 0.01 GiB. The allowance derivation above assumed window 1
                  # and added nothing for batched windows; 0.01 GiB is inside
                  # the margin it keeps. Ampere alone keeps the single window,
                  # as it does in the twelve band: no measurement here covers
                  # Ampere with the larger batch. Platform is not a gate; the
                  # twelve band already batches four on Windows.
                  # Four windows everywhere except Ampere, which has no
                  # measurement with the larger batch. Above the twelve band
                  # it measured 9.23 -> 9.10 s/step at a 16 GiB cap and
                  # 9.24 -> 9.11 at 20 GiB, with the whole-device peak
                  # unchanged at 15.83 and 18.09 GiB. Dropping to two at a
                  # 12 GiB cap cost 0.2%, so one rule covers every band.
                  window_batch=window_batch,
                  linear_compute='int8' if int8 else 'bf16-weight-only' if ampere else 'native-fp8')
    notes = ['Request resolution, frame count, steps and attention backend are preserved.',
             'Budgets use current free VRAM and available physical/commit RAM, with growth headroom; OS usage is already excluded.',
             'Automatic execution uses matching GPU kernel probes; read-only plans may use package discovery. Small probes do not prove full-video capacity.',
             'Budgets guide placement; cgroup/MPS enforcement belongs to capacity benchmarks.']
    if canvas is not None:
        notes.append('Geometry: %dx%d, %d frames, %d video tokens; resident-weight allowance adjusted by %.3f GiB for activation storage.' %
                     (canvas['width'], canvas['height'], canvas['frames'], canvas['video_tokens'], geometry_adjustment / GiB))
    if desktop and small and head == 8:
        notes.append('Use eight-head groups for this small Windows canvas (%d generated and reference rows). '
                     'Its larger workspace allowance and GPU attention outputs fit inside the current budget. '
                     'Each pass is planned at its own total token count. '
                     'Eight heads measured faster on native Windows as well as on Linux.'
                     % effective_tokens)
    if capacity_trial:
        notes.append('The %.2f GiB live budget is below the %.2f GiB working-set estimate. '
                     'Attempt the bounded host-output/residual path with no resident blocks; '
                     'per-tensor FP8 recomputes FF tiles instead of retaining the full activation stash. '
                     'Keep resolution, duration, steps, backend and reserves unchanged. '
                     'This is a capacity attempt, not measured proof that this GPU fits.' %
                     (gpu_budget / GiB, residual_floor / GiB))
    if roomier is not None:
        notes.append('A step of this request needs %.2f GiB with %d-head groups and everything but the streamed blocks on the card, by the count '
                     'of what a step holds and with its margins: from %d heads%s and %d resident blocks to %d heads and %d blocks.'
                     % (windows_workspace / GiB, head, roomier_before[0], ', the residual in host memory' if roomier_before[1] else '',
                        roomier_before[2], head, resident))
    elif counted_heads:
        notes.append('Eight attention heads together, not four: by the count of what a step holds they fit beside everything '
                     'this plan keeps. A pass where they do not goes on with four.')
    elif windows_activation_limited:
        notes.append('The Windows GPU-output activation estimate exceeds the live budget even with zero resident blocks. Start this token count with %s-head groups, %s attention outputs and one host residual buffer; estimated workspace %.2f GiB. Resolution, duration, steps, weights and attention backend are preserved. This is request-specific, not a persistent compatibility downgrade.' % ('two' if head == 2 else 'four', 'host' if cpu_outputs else 'GPU', windows_workspace / GiB))
    elif windows_workspace is not None:
        notes.append('Windows head-8 GPU-output workspace estimate: %.2f GiB for the selected FF storage path, caches and transfer buffers; remaining live budget permits %d resident blocks. Based on complete Windows measurements, not a capacity guarantee. Head/window/FF tile shapes and system reserves are unchanged.' %
                     (windows_workspace / GiB, resident))
    if windows_cpu_head_limited:
        notes.append('The large-token Windows int8 host-output/residual path estimates %.2f GiB for four heads, including measured widening workspace and allocator margin, above the %.2f GiB planning upper bound on the live allocator. Start with two heads; resident blocks, window batch, weight caching, geometry, steps and backend are preserved. B200 measured the head-width delta, not this Windows GPU\'s capacity.' %
                     (head4_need / GiB, gpu_budget / GiB))
    if residual_offload:
        notes.append('The original small path exceeds the live VRAM budget: stage residuals in one reusable CPU buffer, preserving kernel shapes, dtype and every requested row. Host weight caching leaves an additional %.2f GiB for this buffer. Extra transfers cost time; this is a capacity route, not a claimed speedup.' % (residual_host / GiB))
    if streamed_weights:
        if hardware.system == 'Windows':
            notes.append('Windows streams offloaded layers: keep at most %.3f GB pinned and read-only views of the rest while RAM allows, reopening a layer only after its view is shed; no arithmetic or attention change.' % pin)
        else:
            notes.append('Live RAM cannot retain all offloaded mappings: keep at most %.3f GB pinned, reopen only remaining layers per transfer; no arithmetic or attention change.' % pin)
        notes.append('Host weight cache keeps %.2f GiB for this path\'s working memory, inside the separate OS growth reserve; the runtime rechecks available RAM.' % (host_headroom / GiB))
    if ampere:
        notes.append('Ampere keeps FP8 weight storage and uses bounded BF16 compute; no native FP8 tensor-core claim.')
    if desktop:
        notes.append('Windows keeps %.2f GiB beyond current GPU usage and %.2f GiB beyond current available RAM/commit; pagefile capacity is not added to RAM.' % (reserve_gpu, reserve_ram))
    if commit_limit is not None:
        notes.append('Windows commit headroom is %.2f GiB: sampling keeps its GPU allocation within %.2f GiB, the most that commit can back beside the host\'s memory without changing the planned compute shapes. Weights beyond that stay streamed; arithmetic and attention are unchanged.'
                     % ((hardware.ram_commit_available or 0) / GiB, commit_limit / GiB))
    if shared_pool(hardware):
        notes.append('One memory pool serves the GPU and the host: the GPU budget leaves the host %.2f GiB and its reserve, and no weights are kept in host memory.'
                     % (UNIFIED_HOST_BYTES / GiB))
    elif unified_memory(hardware):
        notes.append('The GPU memory is a carve-out of system memory and CUDA allocations are charged to Windows commit: the commit headroom bounds the GPU budget, and no weights are kept in host memory.')
    if retention_budget > ram_budget:
        notes.append('Weight caching may keep %.2f GiB rather than the %.2f GiB currently reported available: a complete verified request on this machine, under this compute build and geometry, held that much. The request budget and admission still use the reported figure.'
                     % (retention_budget / GiB, ram_budget / GiB))
    if reserve_gpu < original_reserve_gpu:
        notes.append('Foreground VRAM growth reserve reduced from %.2f to %.2f GiB: %.2f GiB live free minus the original reserve could not cover the %.2f GiB smallest-profile estimate. The request can try the available capacity; this is not measured proof that it fits.' %
                     (original_reserve_gpu, reserve_gpu, free_gpu / GiB, residual_need / GiB))
    # The transformer is released before decode. Full-GPU VAE decode measured
    # below 14 GiB on SM120; keep additional margin for other devices/backends.
    if lora_workspace:
        notes.append('Online LoRA reserves %d bytes per block plus %d bytes for transfer slots and bounded workspace.'
                     % (lora_max_block_bytes, lora_workspace))
    gpu_budget = request_gpu_budget
    decoder_offload = gpu_budget < 20 * GiB
    if reference_rows:
        notes.append('Reference conditioning adds %d packed rows; activation placement scales with total rows. This is a starting estimate, not a verified reference-capacity result.' % reference_rows)
    if reference_fitted:
        notes.append('The references make %d sequence rows: start with head group %d, window batch %d, %d resident '
                     'blocks (from %d, %d, %d) so the first attempt fits. Resolution, duration, steps and references are '
                     'unchanged.' % ((reference_fitted[0],) + reference_fitted[2][:3] + reference_fitted[1][:3]))
    if canvas is not None and canvas.get('early_reference') is not None:
        from .two_pass import stage_tokens
        rows = stage_tokens(canvas)
        notes.append('Early reference placement: first pass %d rows, refinement %s rows; fixed engine covers %d rows.'
                     % (rows['first'], rows['refinement'], rows['engine']))
    # A full floating video plus its RGB copy grows with output geometry.
    # The temporal streaming path uses the original decoder tiles and blend;
    # completed uint8 frames go to the retained disk artifact immediately.
    output_bytes = (canvas['width'] * canvas['height'] * canvas['frames'] * 3
                    if canvas is not None else 1344 * 768 * 243 * 3)
    stream_output = decoder_offload or ram_budget < 8 * GiB + 3 * output_bytes
    decoder_stream_weights = decoder_offload and ram_budget < 14 * GiB
    # The bounded decoder loader stores Linear weights in the FP16 dtype that
    # autocast would use anyway. This reduces streamed transfer volume and
    # avoids repeated conversion in a fully resident decoder. Both paths are
    # bit-identical on Linux RTX PRO 6000 Blackwell and native Windows
    # RTX 4060 Ti / RTX 5060 Ti. The Windows Blackwell cache also avoids
    # materializing a full FP32 checkpoint on the host before decode.
    # Windows also avoids the whole-checkpoint CPU load before uploading the
    # resident prefix.
    # On Linux every architecture: the cache holds exactly the FP16 values
    # autocast casts to on each call. On an RTX PRO 6000 a 1344x768x243
    # decode measured 19.2 s without it and 15.4 s with it, 4.2 GiB lower,
    # bit-identical; Hopper and Ampere cast the same way.
    # Windows Ampere takes the same values, so it uses the cache as well. Its
    # half-size blocks also let 8 and 12 GB cards keep more of the decoder on
    # the GPU: at a 7.13 GB limit, 1344x768x243 keeps 27 blocks instead of 13,
    # and decoded in 15.3 s instead of 24.6 s on the RTX PRO 6000, with peaks
    # of 4.65 and 4.67 GiB reserved.
    decoder_linear_cache = (hardware.system == 'Linux'
                            or (hardware.architecture in ('ampere', 'ada', 'blackwell-rtx', 'blackwell-unified')
                                and hardware.system == 'Windows'))
    # Temporal streaming bounds the live clip workspace, so use spare VRAM for
    # the repeatedly-read decoder blocks before spending RAM on host copies. At
    # the reference canvas a streamed/offloaded clip measured 3.07 GiB
    # whole-GPU; 3.25 GiB includes the transfer slot and a small workspace
    # allowance. Blocks count at the size they are held in, so the cache's
    # half-size blocks fill the room it frees: streamed blocks are read and
    # converted again for every clip. RTX PRO 6000, streamed FP16 decoder,
    # 243 frames: 960x544 took 11.0 s with 29 blocks and 8.9 s with all 36;
    # 1344x768 at a 7 GB limit 20.5-25.2 s with 13 and 16.8-17.2 s with 26;
    # all 36 peaked at 5.65 GiB allocated there. Same values in every case.
    vae_resident = (decoder_resident_blocks(gpu_budget, canvas, linear_compute_cache=decoder_linear_cache)
                    if decoder_offload else 0)
    if decoder_offload:
        weight_format = 'FP16 Linear / FP32 other' if decoder_linear_cache else 'FP32'
        notes.append('Decoder keeps %d/36 %s blocks on GPU using live free VRAM; streams only the remainder, with original tiles and blending.' % (vae_resident, weight_format))
    if stream_output:
        notes.append('Decode streams original temporal clips into rgb.npy; full floating video and duplicate RGB storage are avoided.')
    pixel_head = {}
    if fast2:
        pixel_head = dict(vae='skipped', pixel_head_bytes=decode_workspace(canvas, roomy=True))
        notes.append('Fastest mode: after sampling releases the transformer, the pixel head decodes the video in '
                     '%.2f GiB, or in less and more slowly, and the video VAE is not loaded. The %d-step sampling '
                     'keeps %.2f GB for the adapter\'s BF16 layers in blocks 46-49.'
                     % (pixel_head['pixel_head_bytes'] / GiB, canvas['steps'], fast_weights / 1e9))
    return Policy(2, hardware.to_dict(), gpu_budget, ram_budget, int(reserve_gpu * GiB),
                  int(reserve_ram * GiB), 'backend:native,pinned_max_round_threshold_mb:1,expandable_segments:True',
                  # Below 10 GiB too, the next streamed decoder block is read
                  # while the current one runs: 504 serialized VAE weight
                  # transfers filled 124.8 s of a 140.4 s decode with one slot.
                  # Complete requests, RTX PRO 6000 at an 8 GiB limit, 1344x768
                  # 5 s, same output bit for bit: with the half-size linear
                  # cache (33/36 blocks kept) video decode 10.8-13.9 s -> 8.0-8.5
                  # s, 960x544 7.3 -> 5.4 s; with the cache forced off (16/36
                  # kept) 29.4-30.7 s -> 18.6-21.8 s. The second slot is
                  # one block (decode peak +0.13 GiB with the cache, +0.25 GiB
                  # without), inside the clip workspace's allowance.
                  engine, dict(offload=decoder_offload, prefetch=decoder_offload,
                               tile_group=decoder_offload, preload=False,
                               pin_weights=decoder_offload and ram_budget >= 16 * GiB,
                               stream_output=stream_output, stream_weights=decoder_stream_weights,
                               resident_blocks=vae_resident,
                               linear_compute_cache=decoder_linear_cache, **pixel_head),
                  'Architecture-specific candidate; validate this exact policy on the target GPU.', notes,
                  capacity_trial=capacity_trial, host_trial=host_trial, lora_max_block_bytes=lora_max_block_bytes,
                  lora_root_bytes=lora_root_bytes, weight_change_bytes=weight_change_bytes, full_attention=full_attention,
                  commit_gpu_limit_bytes=commit_limit, ram_taken_bytes=budget.get('ram_taken_bytes', 0),
                  estimate_resident_blocks=min(50, resident + slot_credit) if prefetch and slot_credit > 0 else None,
                  counted_heads=counted_heads, four_heads=four_heads)
