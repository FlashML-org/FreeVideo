"""How a requested length becomes one generation or a chain of blocks.

One rule for the creation panel, the editor and the server: under 30 s is one
generation when this device can do it; 30 s and longer, and lengths this device
cannot do at once, are cut into blocks that continue one another. A block
length given explicitly also cuts a video under 30 s.
"""
import json
import math
from pathlib import Path

from .geometry import SHORTEST_SECONDS, geometry

FPS, UNIT, OVERLAP = 24, 17, 22
SINGLE_SECONDS, BLOCK_SECONDS, SHORTEST_BLOCK = 30, 15, 5
# The limits on continuing parts, shared with the page (web/chain_rules.js: one JSON object) so that both apply
# the same numbers.
RULES = json.loads((Path(__file__).resolve().parents[1] / 'web' / 'chain_rules.js').read_text(encoding='utf-8')
                   .partition('=')[2].strip().removesuffix(';'))
# A part that continues another is at least MIN_PART_SECONDS (the first part is not held to it). A video with a
# continuing part shorter than FULL_PART_SECONDS has at most SHORT_MAX_PARTS parts, or MAX_PARTS with the
# first-frame reference; every other video has at most MAX_PARTS.
MIN_PART_SECONDS, FULL_PART_SECONDS = RULES['min_part_seconds'], RULES['full_part_seconds']
MAX_PARTS, SHORT_MAX_PARTS = RULES['max_parts'], RULES['short_max_parts']
# The length a new continuation starts with, and its length on devices that cannot continue with a full part.
CONTINUE_SECONDS, SHORT_CONTINUE_SECONDS = RULES['continue_seconds'], RULES['short_continue_seconds']
# The last part of a video, and nothing that another part continues, may be as short as MIN_TAIL_SECONDS.
MIN_TAIL_SECONDS = RULES['min_tail_seconds']


def part_frames(seconds):
    """The fewest frames a continuing block of `seconds` whole seconds asks for. Each block takes the shortest step
    that reaches its whole second, so a block after another may ask for up to UNIT - 1 frames fewer than the same
    length on its own (5 s alone is 158 frames, after another part 141)."""
    return OVERLAP + UNIT * math.ceil((FPS * seconds - (UNIT - 1)) / UNIT)


# Continuing blocks below MIN_PART_FRAMES are too short; below FULL_PART_FRAMES they are short parts.
MIN_PART_FRAMES, FULL_PART_FRAMES = part_frames(MIN_PART_SECONDS), part_frames(FULL_PART_SECONDS)
MIN_TAIL_FRAMES = part_frames(MIN_TAIL_SECONDS)
SHORTEST_FIRST = 2  # whole seconds: what the first part keeps when the continuing parts take the rest
MAX_SECONDS = 7200
MAX_BLOCKS = MAX_SECONDS // SHORTEST_BLOCK


def _tail_lengths(total, following):
    """Lengths of a video that continues a saved one when no even split gives every part MIN_PART_SECONDS: parts as
    long as the device allows, and a last part of MIN_TAIL_SECONDS or more for the rest. None if no such split."""
    count = math.ceil(round(total, 6) / following)
    if count > MAX_BLOCKS or total < MIN_TAIL_SECONDS + MIN_PART_SECONDS * (count - 1):
        return None
    lengths = [following] * (count - 1)
    lengths.append(round(total - sum(lengths), 6))
    if lengths[-1] < MIN_TAIL_SECONDS:  # take what the last part lacks from the one before it
        lengths[-2] = round(lengths[-2] - (MIN_TAIL_SECONDS - lengths[-1]), 6)
        lengths[-1] = MIN_TAIL_SECONDS
    return lengths if all(length >= MIN_PART_SECONDS for length in lengths[:-1]) else None


def parts_limit(short, first_frame=False, max_parts=MAX_PARTS):
    """The most parts one video may have: fewer when one of its continuing parts is short, unless every
    continuing part also sees the first frame."""
    return max_parts if not short or first_frame else min(max_parts, SHORT_MAX_PARTS)


class PlanError(ValueError):
    """`details`: fields the page reads besides the code, such as the shortest length for `too_short`."""
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code = code
        self.details = details


def _number(value, name, whole=False):
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0 or whole and type(value) is not int:
        raise PlanError('invalid', '%s must be a positive %s' % (name, 'integer' if whole else 'number'))
    return value


def _first_frames(seconds):
    return geometry(seconds=seconds)['frames']


def _lengths(total, first, following, least, continued):
    """Part lengths in seconds with every continuing part from `least` to `following` seconds, or None."""
    if first < (least if continued else SHORTEST_BLOCK) or following < least:
        return None
    # The part that starts a new video is not held to `least`; a rest too short for the continuing parts is
    # taken from that part.
    rest = total if continued else total - min(first, total)
    count = math.ceil(round(rest, 6) / following) if rest > 0 else 0
    rest = max(rest, least * count)
    whole = math.ceil(round(rest, 6))
    if continued and round(rest - total, 6) > 0 or not continued and total - whole < SHORTEST_FIRST:
        return None
    if count > MAX_BLOCKS:
        raise PlanError('too_long', 'This length needs too many blocks')
    lengths = [whole // count + (index < whole % count) for index in range(count)]
    if continued:
        lengths[0] = round(lengths[0] - (whole - total), 6)  # a fractional request keeps its length in the first part
    else:
        lengths.insert(0, round(total - whole, 6))
    return lengths


def _over(lengths, first_frame, most):
    """Whether this cut of a new video has more parts than a video with such parts may have."""
    return len(lengths) > parts_limit(any(length < FULL_PART_SECONDS for length in lengths[1:]), first_frame, most)


def _reach(block, head, follow, first_frame, most):
    """The longest new video parts of `block` seconds make (app/src/studio/limits/grid.ts longestSeconds)."""
    following = min(block, follow)
    if following < MIN_PART_SECONDS:
        return 0
    return min(block, head) + following * (parts_limit(following < FULL_PART_SECONDS, first_frame, most) - 1)


def _longer(total, block, head, follow, continued, most, fine=None):
    """The shortest part length past `block` that cuts this video into no more than `most` parts (and passes `fine`),
    with its first and continuing lengths and the cut; None when no length up to one generation does. Every length
    tried is one a person can set by hand (`block_seconds`), and gives the same blocks."""
    for longer in range(max(block + 1, math.ceil(round(total, 6) / most)), min(SINGLE_SECONDS, head) + 1):
        first, following = min(longer, head), min(longer, follow)
        for least in (FULL_PART_SECONDS, MIN_PART_SECONDS):
            lengths = _lengths(total, first, following, least, continued)
            if lengths is not None:
                break
        if lengths is not None and len(lengths) + continued <= most and (fine is None or fine(lengths)):
            return longer, first, following, lengths
    return None


def single_seconds(max_frames=None):
    """Whole seconds of the longest first block a device with this frame limit generates at once (unknown: 15 s)."""
    if max_frames is None:
        return BLOCK_SECONDS
    limit = _number(max_frames, 'The frame limit', whole=True)
    return (limit - (limit - 5) % UNIT) // FPS if limit >= 39 else 0


def plan(seconds, single=False, max_frames=None, single_limit_seconds=None, block_seconds=None, continued=False,
         max_parts=None, first_frame=False):
    """`max_frames`: the most frames this device generates at once for the current settings (unknown: 15 s).

    `continued`: the video goes on from a saved one, so its first block too spends OVERLAP frames on what
    came before and adds only the rest.

    `max_parts`: the most parts one video may have; `first_frame`: every continuing part also sees the first
    frame, which keeps that limit when a part is short. A video that needs more parts is refused here, before
    anything is submitted; a continued one adds to parts this planner does not know, so it counts one for them
    and the server checks the rest on submission.

    Continuing parts are FULL_PART_SECONDS or longer whenever the length allows it, else at least MIN_PART_SECONDS.

    Parts are BLOCK_SECONDS long unless `block_seconds` is given. Where that would make more parts than a video may
    have (`max_parts`, else MAX_PARTS) and this device generates longer ones, they are lengthened as little as
    needed, up to SINGLE_SECONDS, and the plan says so in `lengthened`. A given `block_seconds` is lengthened the
    same way only for a new video it reaches whose length the part rules cannot cut with it.
    """
    _number(seconds, 'Length')
    if type(single) is not bool:
        raise PlanError('invalid', 'Single must be true or false')
    try:
        if max_frames is not None:
            limit = _number(max_frames, 'The frame limit', whole=True)
        else:
            limit = _first_frames(BLOCK_SECONDS if single_limit_seconds is None
                                  else _number(single_limit_seconds, 'The single generation limit'))
        if seconds >= SINGLE_SECONDS:
            seconds = math.floor(seconds + .5)  # 30 s and longer are planned in whole seconds
        frames = _first_frames(seconds)
    except PlanError:
        raise
    except ValueError as error:
        raise PlanError('too_short', str(error), min_seconds=SHORTEST_SECONDS) from None
    if seconds > MAX_SECONDS:
        raise PlanError('too_long', 'A video is at most 2 hours long')
    # The longest whole-second block this device can start a video with, and continue one with.
    first = (limit - (limit - 5) % UNIT) // FPS if limit >= 39 else 0
    following = (limit - OVERLAP) // UNIT * UNIT // FPS if limit >= OVERLAP + UNIT else 0
    new = frames
    if continued:
        new = max(1, math.ceil(round(FPS * seconds, 6) / UNIT)) * UNIT
        frames = new + OVERLAP
    block = BLOCK_SECONDS
    if block_seconds is not None:
        block = math.floor(_number(block_seconds, 'The block length') + .5)
        if block < SHORTEST_BLOCK:
            raise PlanError('block_too_short', 'A block is at least %d s long' % SHORTEST_BLOCK)
        if block > first:
            raise PlanError('block_too_long', 'This device cannot generate a block of this length')
    fits = frames <= limit
    alone = dict(seconds=seconds, frames=new, single=True, hide_frames=0,
                 blocks=[dict(seconds=seconds, frames=frames, new_frames=new)])
    head = following if continued else first  # the longest part this video can start with
    # Under 30 s stays one generation unless a block length was asked for; 30 s is two blocks of 15 s.
    if fits and (single or block_seconds is None and seconds < SINGLE_SECONDS or seconds <= min(block, head)):
        return alone
    if block < MIN_PART_SECONDS:
        if fits and seconds < SINGLE_SECONDS:
            return alone  # a block this short cannot continue another: a short video stays one generation
        raise PlanError('block_too_short', 'A block that continues another is at least %d s long' % MIN_PART_SECONDS)
    follow = following  # the longest this device continues with, whatever the part length
    first, following = min(block, head), min(block, following)
    # Under 30 s the length stays as asked (it may be fractional); from 30 s it is whole seconds already.
    total = seconds
    lengths = None
    for least in (FULL_PART_SECONDS, MIN_PART_SECONDS):
        if least < FULL_PART_SECONDS and block >= FULL_PART_SECONDS and fits and seconds < SINGLE_SECONDS:
            break  # a video that fits at once stays one generation rather than take short parts
        lengths = _lengths(total, first, following, least, continued)
        if lengths is not None:
            break
    if lengths is None:
        if fits and seconds < SINGLE_SECONDS:
            return alone  # a requested block length never makes a part this device cannot do
        if continued and following >= MIN_PART_SECONDS:
            lengths = _tail_lengths(total, following)  # the last part may be shorter than the others
    lengthened = None
    most = MAX_PARTS if max_parts is None else max_parts
    # A part length of the person's own that reaches this far, but not in parts the rules allow: a little longer does.
    if (block_seconds is not None and not continued and not (fits and seconds <= SINGLE_SECONDS)
            and (lengths is None or _over(lengths, first_frame, most))
            and total <= _reach(block, head, follow, first_frame, most)):
        longer = _longer(total, block, head, follow, continued, most, lambda cut: not _over(cut, first_frame, most))
        if longer is not None:
            lengthened, first, following, lengths = longer
    if lengths is None:
        if first < (MIN_PART_SECONDS if continued else SHORTEST_BLOCK) or following < MIN_PART_SECONDS:
            raise PlanError('device_limit', 'This device cannot generate this length at this size')
        raise PlanError('length_not_splittable', 'This length cannot be cut into parts of the requested length')
    if block_seconds is None and len(lengths) + continued > most:
        longer = _longer(total, block, head, follow, continued, most)
        if longer is not None:
            lengthened, first, following, lengths = longer
    if max_parts is not None:
        parts = len(lengths) + continued  # a continued video has at least one part before these
        short = any(length < FULL_PART_SECONDS for length in lengths[0 if continued else 1:])
        allowed = parts_limit(short, first_frame, max_parts)
        if parts > allowed and fits and seconds <= SINGLE_SECONDS:
            return alone  # one generation makes this length: never refuse it for the parts a short block length gives
        if parts > allowed and allowed < max_parts:
            raise PlanError('too_many_short_parts', 'With a part shorter than %d seconds, one continuous shot can have up to '
                            '%d parts. Make every part at least %d seconds long, or use fewer parts.'
                            % (FULL_PART_SECONDS, allowed, FULL_PART_SECONDS))
        if parts > allowed:
            raise PlanError('too_many_parts', 'One continuous shot can have up to %d parts. Make it shorter.' % max_parts)
    frames_all = int(round(FPS * total))
    blocks, shown = [], 0
    for index, length in enumerate(lengths):
        target = int(round(FPS * sum(lengths[:index + 1])))
        if index == 0 and not continued:
            new = requested = _first_frames(length)
        else:
            # Each block takes the shortest step that reaches its whole second; nothing is cut in between.
            new = max(1, math.ceil((target - shown) / UNIT)) * UNIT
            requested = new + OVERLAP
        if requested > limit or length > (first if not index else following):
            raise PlanError('device_limit', 'This device cannot generate this length at this size')
        shown += new
        blocks.append(dict(seconds=length, frames=requested, new_frames=new))
    result = dict(seconds=total, frames=frames_all, single=False, hide_frames=shown - frames_all, blocks=blocks)
    if lengthened is not None:
        result['lengthened'] = lengthened
    return result
