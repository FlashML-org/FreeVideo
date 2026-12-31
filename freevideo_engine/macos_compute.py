"""Per-stage compute partitions for the native Mac engine, sized by unified memory.

Every partition below changes only how independent heads, rows and windows are
grouped; reductions, precision, geometry, steps and seeds are unchanged.
Larger groups mean fewer Metal dispatches: on an M5 / 24 GiB the first-pass block
went from 4.84 s with four heads per group to 3.90 s with fourteen.

Activation bytes per token come from H3's widths: a 5376-channel residual, 7168
attention channels for Q/K/V and the softmax output, and the linear branch's
features for each head group. Memory left after the working set retains
streamed layers between steps, which matters once a larger GPU makes the
compute per step short.
"""
GiB = 2**30
HIDDEN, HEADS, HEAD_DIM, FF = 5376, 56, 128, 17920
# MiniMax-H3's audio clock matches Diffusers' audio_latent_num_frames and MINIMAX_H3_AUDIO_CHANNELS.
VIDEO_FPS, AUDIO_LATENT_FPS, AUDIO_CHANNELS = 24, 40, 2
LAYER_BYTES = 856_311_776          # one decoded BF16 transformer block
PREFETCH_BYTES = 512 << 20        # total bound for one layer, including LoRA sidecars
RESIDENT_LIMIT = 50
RETENTION_HEADROOM = 4 * GiB
GROUPS = (56, 28, 14, 8, 4)
# A sampling or decoding worker stops itself below this much available RAM, and a
# fresh worker that needs less memory retries. The request-level guard
# must act only after that: a tripwire at the same 1 GiB ended a request
# 77 minutes in, at 0.76 GiB, before the worker's recoverable stop could run.
WORKER_FLOOR_BYTES = GiB
FLOOR_FAILURE = 'physical RAM emergency floor'
ENGINE_TRIPWIRE_BYTES = GiB * 3 // 4
RETRIED_PHASES = ('first-pass', 'refinement', 'decode')


def request_floor(phase, tripwire=ENGINE_TRIPWIRE_BYTES, floor=GiB):
    """Request-level floor for the engine child: lower only while a sampling or decoding worker runs.

    Those workers check the 1 GiB floor themselves and are tried again (macos_stages); the
    other stages cannot recover, so they keep the full floor."""
    return tripwire if phase in RETRIED_PHASES else floor


def working_bytes(tokens, group, *, ff_chunk=4096, window_bytes=1 << 29, frames=72):
    """Estimated peak activations of one block at `tokens` rows and `group` heads.

    The linear branch also keeps FP32 [frames, heads, 128, 128] banks: A, B,
    transitions, injections, both scan directions, the gathered state and the
    inverse's iterates. A full 10 s first pass measured about 5.4 GiB of live
    working memory with all 56 heads; this estimate is 5.5 GiB there."""
    attention = HEADS * HEAD_DIM
    shared = tokens * (HIDDEN * 2 * 3          # residual, normed input and block output
                       + attention * 2 * 3     # raw Q/K/V
                       + attention * 2)        # softmax output before projection
    per_group = tokens * group * HEAD_DIM * (2 * 2   # normalized Q/K
                                             + 2 * 3  # MLX copies of Q/K/V (same pool)
                                             + 2 * 3  # linear features
                                             + 4 * 2)  # FP32 statistics operands
    banks = frames * group * HEAD_DIM * HEAD_DIM * 4 * 6
    ff = ff_chunk * FF * 2 * 2
    return shared + per_group + banks + ff + window_bytes


# Fastest first. The tail keeps the reference engine's small row chunks for the
# tightest allowances, where a 4096-row FF chunk alone needs 0.27 GiB.
CANDIDATES = tuple((group, 4096, 1 << 29) for group in GROUPS) + ((4, 1024, 1 << 28), (4, 256, 1 << 27))


def bounded_working_bytes(tokens, *, frames=72):
    """Conservative working estimate for the four-head/256-row owned profile.

    Unlike the original adapter, grouped projections retain two full attention
    outputs (softmax and linear), but only one group's raw Q/K/V. Full RMSNorm
    reductions remain: their full-size inputs/outputs must still be counted.
    This estimate includes MLX and host prefetch allowances through the planner;
    fitting a PyTorch allocator cap alone does not validate this unified budget.
    """
    if any(type(value) is not int or value <= 0 for value in (tokens, frames)):
        raise ValueError('Bounded planning needs positive integer row and frame counts')
    group, chunk, window = CANDIDATES[-1]
    hidden = tokens * HIDDEN * 2
    attention = tokens * HEADS * HEAD_DIM * 2
    # Residual and normalized input coexist with both full attention outputs.
    # Allow eight BF16 group planes for raw projections, features, contiguity
    # preparation and readout; softmax and linear-leg temporaries do not overlap.
    grouped = tokens * group * HEAD_DIM * 2 * 8
    banks = frames * group * HEAD_DIM * HEAD_DIM * 4 * 6
    # Frame-statistic casts and means are explicitly bounded in mps_linear.
    scratch = (16 + 32) << 20
    row_temporaries = chunk * (HIDDEN * 2 * 5 + FF * 2 * 2)
    return 2 * hidden + 2 * attention + grouped + banks + window + scratch + row_temporaries


# What a pass holds on the GPU for each packed row beside its blocks' buffers and the streamed layer: rotary tables and latents.
HELD_BYTES_PER_ROW = 2560


def lean_working_bytes(tokens, *, frames=72):
    """Working estimate of the leanest profile: the owned one with the linear branch read out by rows (mps_grouped_qkv).

    That branch's full-sequence output, as large as the softmax output, is replaced by one BF16 [frames, heads, 128, 128]
    state bank. It chooses how a pass runs and which smaller video is suggested; it never keeps a pass from starting.
    """
    working = bounded_working_bytes(tokens, frames=frames)
    readout = tokens * HEADS * HEAD_DIM * 2
    states = frames * HEADS * HEAD_DIM * HEAD_DIM * 2
    return working - readout + states + tokens * HELD_BYTES_PER_ROW


def sequence_tokens(canvas, prompt_rows):
    """Count all packed rows with the pinned audio clock and validated references."""
    from diffusers.modular_pipelines.minimax_h3.modular_pipeline import (
        MINIMAX_H3_AUDIO_CHANNELS, audio_latent_num_frames)
    if type(prompt_rows) is not int or prompt_rows <= 0:
        raise ValueError('Compute planning needs the actual positive prompt row count')
    rows = dict(text=prompt_rows, video=canvas['video_tokens'],
                audio=MINIMAX_H3_AUDIO_CHANNELS * audio_latent_num_frames(canvas['frames']),
                reference_video=canvas.get('reference_video_tokens', 0),
                reference_audio=canvas.get('reference_audio_tokens', 0))
    if 'continuation_tokens' in canvas:
        # Additional resident prefix copies and row-time workspace; the prefix
        # itself occupies generated rows rather than changing the packed layout.
        rows['continuation_context'] = canvas['continuation_tokens']
    if any(type(value) is not int or value < 0 for value in rows.values()):
        raise ValueError('Packed row counts must be nonnegative integers')
    return dict(rows, total=sum(rows.values()))


def fast_budget(budget_bytes, fast_mode):
    """The bytes a sampling stage may plan with: in the fastest mode the adapter's whole BF16 matrices of blocks
    46-49 (policy.FAST2_PINNED_BYTES) stay in unified memory beside the stage, so they are not the plan's to use."""
    if fast_mode != 'fast2':
        return budget_bytes
    from .policy import FAST2_PINNED_BYTES
    return max(1, int(budget_bytes) - FAST2_PINNED_BYTES)


def plan(budget_bytes, tokens, *, frames=72, reserve_bytes=GiB, layers=50,
         allow_retention=True, allow_bounded=False, force_bounded=False, lean=False):
    """Head group, row chunks and retained-layer bytes for one sampling stage.

    `lean` takes the least memory a pass can run with, whatever the budget: the owned buffers, the linear branch read
    out by rows and no layer read ahead. It is slower, so only a pass that fits no other way asks for it."""
    if type(budget_bytes) is not int or budget_bytes <= 0 or type(tokens) is not int or tokens <= 0:
        raise ValueError('Compute planning needs a positive byte budget and token count')
    if type(allow_bounded) is not bool or type(force_bounded) is not bool:
        raise ValueError('Bounded planning must be explicitly enabled or disabled')
    if force_bounded and not allow_bounded:
        raise ValueError('Forced bounded planning must also allow bounded buffers')
    if type(lean) is not bool:
        raise ValueError('Lean planning must be explicitly enabled or disabled')
    if lean and not force_bounded:
        raise ValueError('Lean planning builds on bounded buffers')
    available = budget_bytes - reserve_bytes - LAYER_BYTES - PREFETCH_BYTES
    # Keep a tenth of the allowance unplanned for allocator fragmentation.
    group, chunk, window = CANDIDATES[-1] if force_bounded else next(
        ((g, c, w) for g, c, w in CANDIDATES
         if working_bytes(tokens, g, ff_chunk=c, window_bytes=w, frames=frames) <= .9 * available),
        CANDIDATES[-1])
    working = working_bytes(tokens, group, ff_chunk=chunk, window_bytes=window, frames=frames)
    # Grouped projections and owned buffers cover only the smallest partition,
    # and only where its full Q/K/V do not fit (a 10 s 1344x768 second pass on
    # a 24 GiB Mac with other applications open) or after a stage ran out of
    # memory. Allowances the original partitions fit keep their path and
    # speed; do not increase head/FF groups or retain weights with the
    # released buffers.
    bounded = allow_bounded and (group, chunk, window) == CANDIDATES[-1] and (force_bounded or working > available)
    if bounded:
        working = bounded_working_bytes(tokens, frames=frames)
    if lean:
        least = lean_working_bytes(tokens, frames=frames)
        # With few rows in a frame the states are no smaller than the output they replace.
        readout_by_rows = least < working
        working, available = min(least, working), available + PREFETCH_BYTES
    # A retained layer saves one 0.12 s load per step on an M5, against 2.7 s
    # of compute: only spend memory the system will not miss. The first 4 GiB
    # beyond the working set stay free for other applications and the OS file
    # cache; on a 24 GiB Mac, retaining 14 layers pushed it into swap.
    spare = max(0, available - working - RETENTION_HEADROOM)
    retained = min(layers, RESIDENT_LIMIT, spare // LAYER_BYTES) if allow_retention and not bounded else 0
    result = dict(head_chunk=group, attention_chunk=chunk, ff_chunk=chunk, window_batch=64,
                attention_batch_bytes=window,
                resident_bytes=int(retained * LAYER_BYTES), retained_layers=int(retained),
                estimated_working_bytes=int(working), budget_bytes=int(budget_bytes),
                fits=working <= available,
                scope='Grouping of independent heads, rows and windows; reductions unchanged.')
    if bounded:
        result.update(bounded_buffers=True,
            scope='Grouped projections and owned intermediate buffers; unified working estimate is not a physical capacity result.')
    if lean:
        result.update(lean_buffers=True, readout_by_rows=readout_by_rows, prefetch=False)
    return result


def generated_audio_tokens(frames):
    return AUDIO_CHANNELS * int(round(frames / VIDEO_FPS * AUDIO_LATENT_FPS))


def request_admission(resource, sampling, *, preview=False, working_set_bytes=None, reference_tokens=0,
                      text_tokens=None, continuation=None, fast_mode=None):
    """Before any model loads: does this request's largest sampling pass fit?

    Each sampling stage plans against the request's allocator capacity, live
    available memory after the reserve and Metal's recommended working set,
    and takes grouped projections when its full Q/K/V do not fit. Clamp the
    preflight capacity and live allowance to that recommendation when known.
    Compare the smallest such plan now, so a second pass that may not fit is
    known before a 20-minute first pass. 'tight': more than is free now; 'fits'
    otherwise. An estimate refuses nothing: such a request starts, its pass has
    a leaner profile to run with, and only an allocation that really fails ends
    it. `leanest_bytes` is what that profile is estimated to need and
    `over_capacity` whether even that is more than this Mac allows; both are for
    the report. Approximate rows (video + 1024) precede conditioning.
    Add the known reference video and audio rows to that estimate.
    With text_tokens, use the actual text rows and generated audio clock instead.
    """
    from .geometry import geometry
    if type(reference_tokens) is not int or reference_tokens < 0:
        raise ValueError('Request admission needs a nonnegative integer reference token count')
    if text_tokens is not None and (type(text_tokens) is not int or text_tokens <= 0):
        raise ValueError('Request admission needs a positive integer text token count')
    phase = 'refinement' if sampling['enabled'] and not preview else 'first-pass'
    canvas = sampling['second' if phase == 'refinement' else 'first']
    shape = geometry(canvas['width'], canvas['height'], frames=canvas['frames'])
    conditioning_tokens = 1024 if text_tokens is None else text_tokens + generated_audio_tokens(canvas['frames'])
    continuation_tokens = 0
    if continuation is not None:
        from .continuation import LATENT_FRAMES
        continuation_tokens = (LATENT_FRAMES * (canvas['width'] // 32) * (canvas['height'] // 32)
                               + 2 * continuation['audio_latents'])
        if 'tail' in continuation:
            # Encoding both canvases and the 15 s sound window precedes model loading.
            from .continuation_tail import AUDIO_WINDOW_TICKS
            first = sampling['first']
            continuation_tokens += (LATENT_FRAMES * (first['width'] // 32) * (first['height'] // 32)
                                    + 2 * AUDIO_WINDOW_TICKS)
    tokens, frames = (shape['video_tokens'] + conditioning_tokens + reference_tokens + continuation_tokens,
                      shape['latent_frames'])
    needed = bounded_working_bytes(tokens, frames=frames) + GiB + LAYER_BYTES + PREFETCH_BYTES
    leanest = lean_working_bytes(tokens, frames=frames) + LAYER_BYTES
    decode = None
    if fast_mode == 'fast2':
        # The fastest mode keeps the adapter's whole BF16 matrices of blocks 46-49 in unified memory while it samples,
        # and its decode stage (a process of its own) holds the last step's features beside the pixel head, whose
        # peak is the one measured on CUDA (reserved bytes, weights and margin included).
        from .policy import FAST2_FEATURE_BYTES_PER_TOKEN, FAST2_PINNED_BYTES, pixel_head_bytes
        needed += FAST2_PINNED_BYTES
        # Unified memory also holds the head's uint8 frames as it returns them and once more joined (torch.cat),
        # which a CUDA reserved peak does not count: twice frames x height x width x 3.
        decode = (pixel_head_bytes(canvas) + shape['video_tokens'] * FAST2_FEATURE_BYTES_PER_TOKEN
                  + 2 * canvas['frames'] * canvas['width'] * canvas['height'] * 3)
        if decode > needed:
            phase, needed = 'decode', decode
        leanest = max(leanest, decode)      # the pixel head has one way to run
    capacity, allowance = resource['allocator_capacity_bytes'], resource['allocator_bytes']
    if working_set_bytes is not None:
        capacity, allowance = min(capacity, working_set_bytes), min(allowance, working_set_bytes)
    return dict(state='tight' if needed > min(capacity, allowance) else 'fits', phase=phase, needed_bytes=int(needed),
                leanest_bytes=int(leanest), over_capacity=leanest > capacity,
                allowance_bytes=int(allowance), capacity_bytes=int(capacity),
                tokens=tokens, width=canvas['width'], height=canvas['height'],
                frames=canvas['frames'], working_set_bytes=working_set_bytes, reference_tokens=reference_tokens,
                text_tokens=text_tokens, continuation_tokens=continuation_tokens,
                **(dict(fast_mode=fast_mode, decode_bytes=int(decode)) if decode is not None else {}),
                scope='Smallest grouped-projection plan of the largest sampling pass, before model load.')


def shared_sampling_plan(budget_bytes, sampling, prompt_rows, *, phase_reference_tokens=None):
    """Candidate cross-pass lifetime from an already enforced allocator cap.

    The caller validates conditioning and supplies its per-pass reference rows.
    Actual per-pass admission and
    pressure checks still run before sampling; this predicts whether retaining
    weights across the boundary can help, not physical workload capacity.
    """
    from .geometry import geometry
    if type(budget_bytes) is not int or budget_bytes <= 0:
        raise ValueError('Shared sampling needs an enforced positive byte budget')
    if type(prompt_rows) is not int or prompt_rows <= 0:
        raise ValueError('Shared sampling needs the actual positive prompt row count')
    if phase_reference_tokens is not None:
        if (not isinstance(phase_reference_tokens, dict)
                or set(phase_reference_tokens) != {'first-pass', 'refinement'}
                or any(not isinstance(row, dict)
                    or set(row) - {'reference_video_tokens', 'reference_audio_tokens'}
                    or any(type(n) is not int or n < 0 for n in row.values())
                    for row in phase_reference_tokens.values())):
            raise ValueError('Shared sampling needs both validated per-pass reference token counts')
    if not sampling['enabled']:
        return dict(eligible=False, reason='single-pass', budget_bytes=budget_bytes)
    phases = {}
    for phase, key in (('first-pass', 'first'), ('refinement', 'second')):
        canvas = geometry(**sampling[key])
        if phase_reference_tokens is not None:
            canvas.update(phase_reference_tokens[phase])
        rows = sequence_tokens(canvas, prompt_rows)
        phases[phase] = plan(budget_bytes, rows['total'], frames=canvas['latent_frames'])
        phases[phase]['packed_rows'] = rows
    eligible = all(p['fits'] and p['retained_layers'] > 0 for p in phases.values())
    return dict(eligible=eligible, reason='retained-weights-in-both-passes' if eligible else
                'no-cross-pass-retention-allowance', budget_bytes=budget_bytes, phases=phases,
                refinement_resident_bytes=phases['refinement']['resident_bytes'],
                scope='Enforced live cap and actual text rows; per-pass planning and pressure reclamation remain active.')
