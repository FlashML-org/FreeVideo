"""Whether a Windows int8 pass has room for a faster placement than the older memory tables gave it.

Those tables were made from whole-card peaks of earlier versions; step_need counts what a step holds now. The placement they choose stays
the starting point: this only looks for one that is faster and that the count covers, so a request is never refused, narrowed or moved to
host memory here. Not for a pass whose attention outputs lie in host memory by either account: the count is not confirmed there."""
from . import step_need

# Beside the counted step, from 32 runs with int8 weights and both attention legs on SageAttention 2 (4 to 56 heads, 8,600 to 111,000
# rows; within 0.08 GB): what the transformer keeps for the whole pass, and bytes for each row of the sequence. Weights where every row
# attends to every other keep the same (78 passes, 9,400 to 72,700 rows).
KEPT, KEPT_PER_ROW = 700_000_000, 11_500
# What the allocator holds and cannot use on Windows, which has no expandable segments: 0.7 GB as a rule, no more than this in nine
# passes of ten. It gives part of it back when the card is nearly full.
UNUSED = 1_350_000_000
# The process beside the allocator (driver context, libraries): 0.2 to 0.35 GB as a rule. The automatic reserve is 0.25 GiB.
OUTSIDE = 400_000_000
MARGIN = 1_000_000_000
# A LoRA computed beside the weights: its down projections of the rows, kept for the other head groups (lora_online.SHARED_LIMIT_BYTES at
# most), and where attention has windows the plane of the rows (LORA_ROW each), which such a layer still reads when the output is
# written. Counted by scripts/step_room.py with ranks of 16 to 512. The LoRA's own weights are taken off the budget before.
LORA_SHARED, LORA_ROW = 256 * 2**20, 10_752
# A prompt without references is not counted before it is encoded. Long ones have about this many rows.
PROMPT_ROWS = 1_500
AUDIO_ROWS_PER_FRAME = 10 / 3
# Seconds a step takes against 56 heads with everything on the card. Same request, only the group changed: 4 to 8 heads 7 to 35% (9 pairs),
# 8 to 16 heads 2 to 11%, 16 to 28 heads 2%, all heads 4%. The residual in host memory: 5 to 36% at four and eight heads.
SECONDS = {56: 1., 28: 1.02, 16: 1.04, 8: 1.09, 4: 1.2, 2: 1.6}
STAGED = 1.15
# The same for weights where every row attends to every other, which gain less: 16 to 56 heads 1.1 and 1.7%, 8 to 28 heads 2.5%, 8 to 56
# heads 2.6% (pairs on an RTX PRO 6000). Four and two heads were not measured.
SECONDS_WHOLE = {56: 1., 28: 1.005, 16: 1.014, 8: 1.03, 4: 1.13, 2: 1.5}
# Other groups round otherwise, so the picture changes a little: only for at least this many seconds of a step, on the card those pairs
# were timed on (STEP). A placement that only keeps more blocks on the card was no faster at all.
WORTH = .1
# Off until films of both placements were compared without their names: what the older tables plan is then used as it is.
ON = False


def step_seconds(rows, whole):
    """About what a step takes there with everything on the card: 5 and 10 seconds at 960x544 and at 1344x768."""
    return 5.7 * (rows / 37_296) ** 1.6 if whole else 1.7e-4 * rows


def held(architecture, canvas, rows, *, heads, window_batch, whole=False, lora=False, way='direct'):
    """Bytes a pass holds on the card beside its blocks and transfer slot, or None where the count does not answer. `way`: where its
    rows and attention outputs lie (step_need.need), on the card unless said. `whole`: the weights are of a model where every row attends to every other (base_model).
    `lora`: one is computed beside the weights."""
    height, width, frames = canvas['height'] // 32, canvas['width'] // 32, canvas['latent_frames']
    video = canvas['video_tokens']
    if frames * height * width != video or rows < video:
        return None
    text = canvas.get('reference_text_tokens')
    if text is None:
        if rows > video:
            return None  # the pictures a reference adds to the text are not known yet
        text = PROMPT_ROWS
    asked = dict(frames=frames, height=height, width=width, text=text, references=rows - video,
                 audio=int(AUDIO_ROWS_PER_FRAME * canvas['frames']), heads=heads, window_batch=window_batch)
    # Without and with the kernels that may be used, whichever holds more: it is only known on the card whether they run.
    kinds = (False, True) if whole or architecture.startswith('sm12') else (False,)
    beside = 0
    if lora:
        beside = LORA_SHARED + (0 if whole else LORA_ROW * (rows + text + asked['audio']))
    # With the rows in host memory they are not kept on the card for the whole pass.
    per_row = KEPT_PER_ROW * (rows + text) if way == 'direct' else 0
    return max(step_need.need(way, fast, whole, architecture, **asked) for fast in kinds) + beside + KEPT + per_row


# Eight heads on a small Windows card whose tables stop at four for longer videos. One film of 379 frames at 1344x768 for each group and
# prompt, two prompts, an RTX PRO 6000 held to 6.7 GB: the pass of 896x512 with its rows on the card took 10.5% less for a step, the one
# of 1344x768 with rows and attention outputs in host memory 6.6% less. They held 4.6 and 4.7 GB beside the weights where the count says
# 5.2 and 4.6. Both groups round otherwise, so the picture is another one: films of both were compared without
# their names and neither was found better. Not measured beyond these rows and frames, nor with references.
EIGHT_WAYS, EIGHT_ROWS, EIGHT_FRAMES = ('direct', 'host'), 112_896, 379
EIGHT_ON = True


def eight_heads(architecture, canvas, rows, budget, block_bytes, *, way, blocks):
    """Whether a pass planned with four heads has room for eight, everything else staying where it is. `way`: as step_need.need() has it;
    `blocks`: how many the card holds, the transfer slots beyond the first with them. MARGIN is not asked: a pass that does not fit
    after all goes on with four heads after its last whole step (adaptive.execute_attempts), or inside the step (step_pressure)."""
    if not EIGHT_ON or way not in EIGHT_WAYS or rows != canvas['video_tokens'] or rows > EIGHT_ROWS or canvas['frames'] > EIGHT_FRAMES:
        return False
    workspace = held(architecture, dict(canvas, reference_text_tokens=canvas.get('reference_text_tokens') or PROMPT_ROWS), rows,
                     heads=8, window_batch=4, way=way)
    return workspace is not None and workspace + UNUSED + OUTSIDE + blocks * block_bytes <= budget


def faster(canvas, rows, budget, block_bytes, *, architecture, heads, staged, slot, resident, wanted, most, loaded=0, window_batch=4,
           whole=False, lora=False):
    """(heads, resident blocks, workspace bytes) of a faster placement within `budget`, all of it with the rows on the card, or None.
    `staged`: the residual lies in host memory now. `slot`: a second transfer slot is planned; it stays. `resident`: the blocks planned on
    the card; `wanted`: how many of them the plan keeps in the end (larger cards go down to eight, or to what host memory cannot hold);
    `most`: the most it may hold. `loaded`: blocks an earlier part of the request put on the card; they lie there whatever is planned. `whole`, `lora`: as held() reads them."""
    ratios = SECONDS_WHOLE if whole else SECONDS
    if heads not in ratios or canvas is None:
        return None
    # Never fewer than the plan would keep: a block more in host memory is memory the computer may not have.
    least = max(min(resident, wanted), loaded)
    now, step = ratios[heads] * (STAGED if staged else 1.), step_seconds(rows, whole)
    best = None
    for group, seconds in ratios.items():
        if group < heads or (now - seconds) * step < WORTH:
            continue
        workspace = held(architecture, canvas, rows, heads=group, window_batch=window_batch, whole=whole, lora=lora)
        if workspace is None:
            return None
        workspace += UNUSED + OUTSIDE + MARGIN + (block_bytes if slot else 0)
        blocks = min(most, int((budget - workspace) // block_bytes))
        if blocks < least or (best is not None and best[0] <= seconds):
            continue
        best = seconds, group, blocks, workspace
    return None if best is None else (best[1], best[2], int(best[3]))
