"""GPU memory models: what a combination of backends needs on the card, apart from the planner's choices.

Each row of the backend table names one model here (`vram_model`), and the planner reads the model through the table
(policy._vram). The measured tables below moved here unchanged from
policy.py, which still imports their names; every number is the one it had there. Later steps record on which cards each
table was measured and let new backends bring their own model.
"""
from __future__ import annotations

from .hardware import GiB

# One prepared FP8 transformer block, as reserved on the host allocator.
BLOCK_BYTES = 432_500_000


# The transformer's attention heads; a group this wide is unchunked.
ALL_HEADS = 56


# Whole-device bytes a request needs beside the resident blocks, by head
# group and token count, with the attention outputs on the GPU. A head-group
# slice is tokens x heads x 128 x 2 bytes, so this scales with the request
# and cannot be one number per group: the same 10 GiB card takes sixteen
# heads at 41472 tokens and not even eight at 102816.
#
# Read off complete eight-step runs as peak minus the blocks the run held,
# from the cases where residency had been reduced until the plan just fit --
# those are the ones at their true minimum. Four independent cards agreed on
# head 16 at 72576 tokens to a hundredth of a GiB:
#
#   11 GiB card, 2 blocks   peak 10.86  ->  10.05
#   12 GiB card, 4 blocks   peak 11.66  ->  10.05
#   13 GiB card, 7 blocks   peak 12.86  ->  10.04
#   13 GiB card, 6 blocks   peak 12.46  ->  10.05
#
# Cards with slack report more, because the allocator keeps a larger pool;
# those readings describe the allocator, not the requirement.
#
# Selecting the widest group whose requirement fits the budget reproduces
# every measured boundary: sixteen heads overran a 10 GiB card at 72576
# tokens by 1.09 GiB and fit an 11 GiB card by 0.14; eight overran an 8 GiB
# card by 0.02 and fit a 9 GiB card; at 102816 tokens eight overran 10 GiB
# by 0.44 and fit 12, and sixteen overran 12 by 0.87 and fit 16.
# See benchmarks/2026-09-15-consumer-capacity-grid.json.
ACTIVATION_BY_TOKENS = {
    4: ((41472, 6.11), (72576, 7.69), (102816, 9.97)),
    8: ((41472, 6.11), (72576, 8.03), (102816, 10.53)),
    16: ((41472, 6.75), (72576, 10.05), (102816, 14.21)),
    # Wider groups for cards with room to spare. Linux RTX PRO 6000, eight
    # resident blocks, complete requests from 672x384 to 1920x1088, measured
    # with the feed-forward unchunked, which needs a little more than the
    # 2048-row tiles kept here (0.6 GiB at 72576 tokens): whole-device peak
    # minus the blocks, times 1.05 because FP8 measured 4% above int8 (20.66
    # against 19.82 GiB at 72576 tokens), plus 0.25 GiB. The same method gave
    # 4.79 / 7.15 / 10.31 / 13.72 / 18.09 GiB for sixteen heads, close to the
    # anchors above. With the 2048-row tiles kept, complete 1344x768x243
    # requests against sixteen heads: all 56 took 7.7% less time per
    # full-resolution step and 9.3% per first-pass step (int8; FP8 8.1 and
    # 11.3%), 28 heads 6.4% at full resolution; a 16 GiB budget, which widens
    # only the first pass, sampled 6% faster, 20 GiB 8.6% and 96 GiB 10.8%.
    # The tiles stay: a pass with a different group changes them in place,
    # and the unchunked feed-forward would cost that path special cases for
    # 2 to 3%.
    28: ((18144, 6.32), (41472, 9.85), (72576, 14.89), (102816, 21.08), (146880, 28.83)),
    ALL_HEADS: ((18144, 8.42), (41472, 13.73), (72576, 21.06), (102816, 29.0), (146880, 39.54)),
}


def activation_bytes(head, tokens):
    """Measured GPU bytes a head group needs beside the resident blocks.

    Piecewise linear through the measured token counts, extrapolated with the
    nearest measured slope.
    """
    tokens = 72576 if tokens is None else tokens

    def interpolate(group):
        anchors = ACTIVATION_BY_TOKENS[group]
        for (low, at_low), (high, at_high) in zip(anchors, anchors[1:]):
            if tokens <= high or (high, at_high) == anchors[-1]:
                slope = (at_high - at_low) / (high - low)
                return int((at_low + slope * (tokens - low)) * GiB)
        raise AssertionError('unreachable: anchors are non-empty and ordered')

    # A wider group cannot need less. Below the measured range the two slopes
    # crossed, which is the extrapolation talking, not the requirement.
    return max(interpolate(group) for group in ACTIVATION_BY_TOKENS if group <= head)


# Reference requests. Every temporal window attends to the whole reference set
# beside its own frames, and a window batch holds one copy of those keys per
# window, so the memory grows with references times window_batch. The pictures
# are in the sequence twice, as vision tokens of the text and as latents, and
# the activation anchors above know only the latents: with 16 or more pictures
# the first plan ran out of memory and was retried smaller.
#
# Fitted to 28 distinct sampling-pass peaks of complete requests (RTX PRO 6000,
# int8, 124 frames, 672x384 and 1344x768), 5 to 40 pictures,
# head groups 8 to 56, window batch 1 and 4, 0 and 8 resident blocks: rms error
# 0.11 GiB, largest under-estimate 0.35 GiB.
REFERENCE_BASE_BYTES = 992_000_000
REFERENCE_ROW_BYTES = 52_290          # per sequence row, any head group
REFERENCE_KEY_BYTES = 57_140          # per key row of one window batch, at all heads
REFERENCE_QUERY_BYTES = 92_820        # per sequence row, at all heads
# Under this many reference rows (about two pictures) the plan is left alone, as it is for first and last frames.
# The floor does change plans: a long or large one-picture request on an 8 GB card keeps its measured window.
REFERENCE_FIT_ROWS = 2048
# The figures above were measured on these compute capabilities only (sm120). Others keep the plan they had
# until their own peaks are measured: an estimate that is low there would leave a request short of memory.
REFERENCE_FIT_CAPABILITIES = ((12, 0),)
# Kept free beside the estimate. Windows backs an overrun with system memory in
# silence instead of failing, so it keeps more.
REFERENCE_MARGIN = {'Windows': 3 * GiB // 2}
REFERENCE_MARGIN_DEFAULT = 3 * GiB // 4
# Generated audio rows per video frame (414 at 124 frames).
AUDIO_ROWS_PER_FRAME = 3.4


def reference_activation_bytes(canvas, rows, head, window_batch):
    """GPU bytes sampling holds beside resident weights and transfer slots for a reference request."""
    frame = (canvas['width'] // 32) * (canvas['height'] // 32)
    latent_frames = max(1, canvas['video_tokens'] // frame)
    everywhere = rows - canvas['video_tokens']  # text, references and audio: keys of every window
    keys = min(window_batch, -(-latent_frames // 5)) * (everywhere + min(17, latent_frames) * frame)
    return int(REFERENCE_BASE_BYTES + REFERENCE_ROW_BYTES * rows
               + head / ALL_HEADS * (REFERENCE_KEY_BYTES * keys + REFERENCE_QUERY_BYTES * rows))


# The int8 staging path -- four heads, the residual stream staged, no resident
# blocks -- measured with the allocator capped on an RTX PRO 6000:
#
#   1344x768x243, 72576 tokens   outputs on the GPU    5.14 GiB reserved  20.6 s/step
#                                outputs in host RAM   3.15 GiB           42.0 s/step
#   1184x672x243, 55944 tokens   outputs on the GPU    4.48 GiB with one resident
#                                block, at the 4.76 GiB budget of an RTX 3060
#                                Laptop report (4.08 without the block)
#
# Keeping the outputs on the card costs about 2 GiB at 72576 tokens, not the
# 0.3 GiB surcharge the FP8 path's larger estimate absorbed. Linear in the
# token count between those anchors, plus a margin.
#
# Linux only. On an RTX 3090 under Windows -- no expandable segments, and an
# Ampere attention path -- the same placement needed far more. Capped at that
# laptop's 4.76 GiB, 1184x672x243 with one resident block ran out of memory in
# its second pass and peaked at 4.38 GiB allocated, 4.67 reserved, without it.
# Capped at 6.05 GiB, 1344x768x243 with no block ran out of memory in attention
# at 5.89 GiB allocated (above the 5.14 peak with a 0.85 GiB margin), and the
# retry at two heads was no faster than outputs in host memory at four (74-84
# against 78-85 s/step). So 0.3.3 kept the FP8-derived choice 0.3.2 made on
# Windows.
#
# Since the attention tail writes into the block's own input and the softmax
# plane borrows that input's storage (head_chunk.py), the same placement holds
# one sequence buffer less, and on Windows the output goes back into that input
# too. The first attention call of each length compiles and used to leave dead
# Q/K/V and the previous block's output in reference cycles until the
# collector ran; that call now collects (head_chunk.py, packing.py). Second-pass
# peaks reserved, four heads, no resident block, int8 ConvRot, measured
# without instrumentation (the earlier Windows figures came from synchronizing
# probes that hid the cycles: 7.03 GiB recorded where 8.23 was reserved):
#
#   tokens     PRO 6000 (Linux)    RTX 3090 (Windows)
#    55944     3.40 GiB  16.1 s
#    72576     4.18 GiB  20.0 s     4.21 GiB  61.5 s/step (host outputs 79.0)
#   107856     5.95 GiB  29.2 s     5.97 GiB  91.8 s/step (host outputs 117)
#   218280    11.10 GiB  64.6 s     11.27 GiB 231.5 s/step (host outputs 283)
#
# On Linux, 1184x672x243 with two resident blocks peaked at 4.20 GiB under the
# 4.76 GiB budget of a 6 GiB laptop, and 1344x768x243 peaked at 4.18 under 4.55.
#
# Windows changes its local budget at run time: a larger margin, and below the
# first measured token count the measurement is not extrapolated. There the
# plan keeps whichever of the two estimates allows the outputs on the card, so
# no request that 0.3.3 placed on the card moves to host memory.
#
# A LoRA branch on an attention projection keeps the full-height tail, so a
# request with adapters is planned from the anchors measured before it.
INT8_GPU_OUTPUT_PEAKS = ((55944, 3.4), (72576, 4.18), (107856, 5.95), (218280, 11.1))
INT8_GPU_OUTPUT_PEAKS_WINDOWS = ((72576, 4.21), (107856, 5.97), (218280, 11.27))
INT8_GPU_OUTPUT_PEAKS_FULL_TAIL = ((55944, 4.08), (72576, 5.14))
INT8_GPU_OUTPUT_MARGIN = int(.25 * GiB)
INT8_GPU_OUTPUT_MARGIN_WINDOWS = int(.5 * GiB)


# Windows has no measurement below 72576 tokens, so int8_gpu_output_need holds
# the 72576 figure there. Whether the outputs stay on the card is decided with
# the PRO 6000 curve carried over instead: it measures 0.78 GiB less at 55944
# tokens than at 72576, and the Windows figures run 0.03 GiB above it at 72576.
# The 16-step reference schedule charges 0.22 GiB of modulation tables to the
# budget, which moved a 56721-token request on a 4.75 GiB budget to host
# outputs for a 0.18 GiB shortfall against the clamped figure.
INT8_GPU_OUTPUT_PEAKS_WINDOWS_LOW = ((55944, 3.43),) + INT8_GPU_OUTPUT_PEAKS_WINDOWS


def int8_gpu_output_need(tokens, windows=False, full_tail=False, below_measured=False):
    """Bytes the int8 staging path needs with its attention outputs on the GPU.

    Windows has no full-tail measurement, so it returns None there: the caller
    keeps the FP8-derived estimate 0.3.3 used. ``below_measured`` carries the
    PRO 6000 curve under the first Windows measurement instead of holding it."""
    if full_tail and windows:
        return None
    peaks = (INT8_GPU_OUTPUT_PEAKS_FULL_TAIL if full_tail
             else (INT8_GPU_OUTPUT_PEAKS_WINDOWS_LOW if below_measured else INT8_GPU_OUTPUT_PEAKS_WINDOWS) if windows
             else INT8_GPU_OUTPUT_PEAKS)
    margin = INT8_GPU_OUTPUT_MARGIN_WINDOWS if windows else INT8_GPU_OUTPUT_MARGIN
    tokens = 72576 if tokens is None else tokens
    if tokens <= peaks[0][0]:
        peak = peaks[0][1]
    else:
        segment = next(((a, b) for a, b in zip(peaks, peaks[1:]) if tokens <= b[0]), peaks[-2:])
        (low, at_low), (high, at_high) = segment
        peak = at_low + (at_high - at_low) / (high - low) * (tokens - low)
    return int(peak * GiB) + margin


FF_STASH_WIDTH = 14336  # BF16 SwiGLU output channels kept for the per-tensor FP8 scale

# Int8 GPU-output workspace in GiB, second transfer slot included, for
# canvases below the envelope's anchors: (video tokens, GiB). A two-pass
# 960x544 / 4.5 s request on a Windows RTX 5060 Ti 16 GB peaked 2.48 GiB at
# 4320 tokens and 3.46 GiB at 16320 tokens beyond its sixteen resident
# blocks, against 7.14 and 7.82 from the envelope, so the plan held sixteen
# and eighteen blocks where the budget held about twenty-five and streamed
# the rest from disk on every step. Each figure carries one GiB of margin.
# It rests on one card and holds only up to its last measured point. Joined
# straight to the envelope's anchor, a 16 GB Windows laptop's 44370-token
# refinement held three more blocks than the envelope gave, filled the card
# beside other programs, and Windows moved memory to system RAM: each step
# took five times as long. Above 16320 tokens the envelope applies.
SMALL_CANVAS_INT8_WORKSPACE = (
    (4320, 3.48),
    (16320, 4.46),
)


def windows_gpu_output_workspace(video_tokens, *, prefetch=False, ff_stash=True, small_canvas=False):
    """Starting workspace for head-8 GPU outputs with the full per-tensor FF stash.

    Int8 projections scale each activation row on its own, so every FF row tile
    finishes immediately and nothing is stashed; ff_stash=False removes that
    term (1.94 GiB at 72576 tokens, linear in the token count).

    Two complete Windows 5060 Ti requests constrain this estimate: 896-square
    / 243 frames used 11.14 GiB reserved with zero resident blocks; 1344x768
    / 243 used 13.75 GiB with eight blocks and FF recomputation. Subtracting
    those weights and adding the avoided 1.96 GiB stash gives 12.49 GiB.
    The 6.5 + 6 * token-ratio envelope covers both anchors. It is a cold-start
    estimate, not a fitted throughput model or proof of capacity elsewhere.
    The OS growth reserve has already been subtracted from the budget.

    small_canvas=True counts resident blocks up to the last measured point
    from the int8 curve (SMALL_CANVAS_INT8_WORKSPACE) instead of the envelope.
    Head-group choices keep using the envelope.
    """
    tokens = 72576 if video_tokens is None else video_tokens
    if small_canvas and not ff_stash and tokens <= SMALL_CANVAS_INT8_WORKSPACE[-1][0]:
        for (low, at_low), (high, at_high) in zip(SMALL_CANVAS_INT8_WORKSPACE, SMALL_CANVAS_INT8_WORKSPACE[1:]):
            if tokens <= high:
                at = at_low + (at_high - at_low) * max(0, tokens - low) / (high - low)
                return int(at * GiB) - (0 if prefetch else BLOCK_BYTES)
    workspace = int((6.5 + 6. * tokens / 72576) * GiB) + (BLOCK_BYTES if prefetch else 0)
    return workspace if ff_stash else workspace - tokens * FF_STASH_WIDTH * 2


def linear_statistics_bytes(head, video_tokens):
    """GPU bytes of the float32 [tokens, heads, head_dim] tensor the linear branch's statistics build for a head group."""
    tokens = 72576 if video_tokens is None else video_tokens
    return tokens * head * 128 * 4

class VdnVram:
    """The memory model of the VDN transformer with the backends the planner picks today (FP8 or int8 projections,
    cudnn / torch-flash / sage2 attention, Linux or Windows). Every method is the module function of the same table."""
    name = 'vdn'
    # The stages whose peak the planner asks for: one workspace beside the resident blocks (the picture model has several).
    stage_names = ('denoise',)

    def block_bytes(self):
        return BLOCK_BYTES

    def head_groups(self):
        """The head groups with a measured activation curve, widest first."""
        return sorted(ACTIVATION_BY_TOKENS, reverse=True)

    def activation(self, head, tokens):
        return activation_bytes(head, tokens)

    def reference(self, canvas, rows, head, window_batch):
        return reference_activation_bytes(canvas, rows, head, window_batch)

    def int8_output(self, tokens, windows=False, full_tail=False, below_measured=False):
        return int8_gpu_output_need(tokens, windows=windows, full_tail=full_tail, below_measured=below_measured)

    def int8_output_margin(self, windows=False):
        return INT8_GPU_OUTPUT_MARGIN_WINDOWS if windows else INT8_GPU_OUTPUT_MARGIN

    def windows_workspace(self, video_tokens, *, prefetch=False, ff_stash=True, small_canvas=False):
        return windows_gpu_output_workspace(video_tokens, prefetch=prefetch, ff_stash=ff_stash, small_canvas=small_canvas)

    def ff_stash_bytes(self, tokens):
        """The BF16 feed-forward stash the per-tensor FP8 scale keeps for this many rows."""
        return tokens * FF_STASH_WIDTH * 2

    def linear_statistics(self, head, video_tokens):
        return linear_statistics_bytes(head, video_tokens)


# The transformer with full attention (the model as it was published), int8 blocks, all heads together: bytes of a block, and
# what a pass reserves beside the blocks on the card. Linux RTX PRO 6000, complete runs without references with every block
# there: 1344x768 with 124 frames (37296 tokens) reserved 5.56 GB and its first pass (9324) 1.89, with 243 frames 10.5 GB
# (72576, what else lay on the card taken off) and 2.7 (18144). The hybrid model's table above gives 13.7 GB for the first.
FULL_ATTENTION_BLOCK_BYTES = 385_700_000
FULL_ATTENTION_WORKSPACE = ((9324, 1.95e9), (18144, 3.0e9), (37296, 5.7e9), (72576, 10.9e9))
# The two decoders, kept on the card between videos: 2.44 GB for the picture (int8) and 0.61 for the sound. Loading them takes
# 2.4 s a video. Room for them is taken from the blocks only where few blocks are copied at each step then.
FULL_ATTENTION_DECODERS_BYTES = 3_100_000_000
FULL_ATTENTION_COPIED_BLOCKS = 18
# Left free of a plan that fills the card: the process takes 1.33 GiB outside PyTorch's allocator (context, compiled kernels), and
# the budget sets aside only a fortieth of the card, 0.6 GiB of 24.
FULL_ATTENTION_MARGIN_BYTES = 1_300_000_000


def full_attention_blocks(budget, tokens, slot_bytes):
    """The blocks of the full-attention model a card budget holds through a pass of this many tokens, or None where that was
    not measured. All of them need no transfer slots; with fewer, `slot_bytes` are kept for those."""
    points, budget = FULL_ATTENTION_WORKSPACE, budget - FULL_ATTENTION_MARGIN_BYTES
    if type(tokens) is not int or tokens > points[-1][0]:
        return None
    work = points[0][1]
    for (low, at_low), (high, at_high) in zip(points, points[1:]):
        if tokens > low:
            work = at_low + (at_high - at_low) * (min(tokens, high) - low) / (high - low)
    if budget - work >= 50 * FULL_ATTENTION_BLOCK_BYTES:
        return 50
    return max(0, min(49, int((budget - work - slot_bytes) // FULL_ATTENTION_BLOCK_BYTES)))


# What the room left on a card is used for, by the attention of the model: the function that says how many blocks fit, or None
# where more blocks than host memory asks for gain nothing. Hybrid: 8 blocks measured faster than 29 or 48 at the same cap, and
# with the room of a 24 GB card filled the decoders lost their place and were loaded again for each video. Full: no step is
# faster while host memory holds the rest, but blocks on the card are never read from the drive again, and a model that lies
# there whole is still there for the next video instead of being loaded for each one.
ROOM_FOR_BLOCKS = {'full': full_attention_blocks, 'hybrid': None}


def blocks_with_room(attention, budget, tokens, asked, block_bytes, lockable):
    """The blocks a card budget keeps where that is more than the `asked` that host memory needs there, else None. `lockable`: the
    host bytes that may be locked for the blocks copied at each step."""
    fits = ROOM_FOR_BLOCKS[attention]
    fitting = fits and fits(budget, tokens, 2 * FULL_ATTENTION_BLOCK_BYTES)
    if fitting is None or fitting <= asked:
        return None
    # A few blocks fewer leave the decoders their place, where host memory locks all that is copied then.
    beside = fits(budget - FULL_ATTENTION_DECODERS_BYTES, tokens, 2 * FULL_ATTENTION_BLOCK_BYTES)
    if beside >= max(asked, 50 - FULL_ATTENTION_COPIED_BLOCKS) and (50 - beside) * block_bytes <= lockable:
        return beside
    return fitting


class H3ImageVram:
    """The memory model of H3 Image. The picture planner (image_gen/image_policy.py) keeps its own tables and stages; this
    class names the model and calls it, and holds no number of its own. The planner's default shape is another model's,
    so a call without H3's shape is an error."""
    name = 'h3-image'
    stage_names = ('encode', 'denoise', 'decode', 'reference_encode')     # the last only with reference pictures

    def stages(self, shape, dit_resident, te_resident, **request):
        """Largest allocation of each stage for a residency, bytes (image_policy.stage_peaks)."""
        from .image_gen import image_policy
        if shape is None:
            raise ValueError('H3 Image needs its own shape')
        return image_policy.stage_peaks(shape, dit_resident, te_resident, **request)

    def plan(self, *, shape, **request):
        from .image_gen import image_policy
        if shape is None:
            raise ValueError('H3 Image needs its own shape')
        return image_policy.plan_image(shape=shape, **request)


MODELS = {VdnVram.name: VdnVram(), H3ImageVram.name: H3ImageVram()}


def model(name):
    """The memory model a backend-table row names; KeyError when there is none."""
    return MODELS[name]
