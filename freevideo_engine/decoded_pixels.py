"""Non-numbers in decoded pixels. Converted to 8-bit they become black without any error, so a decode counts them."""

# A frame with more than this share of its values invalid would be visibly broken: no video is saved. Fewer are
# counted in the run record and the video is kept.
FRAME_SHARE = .01


class InvalidPixels(RuntimeError):
    """`share` is the largest invalid share of one frame when the error names it; `report` holds what the decode
    knew when it failed (compiled blocks, chunk records), filled in by the decode that raised it."""
    share = None
    report = None


def count_invalid(pixels, frame_dim, first_frame):
    """The number of NaN and infinite values in a float tensor of frames, before any clamp (which hides infinities).

    Raises InvalidPixels when one frame holds too many. `first_frame` is the video frame the tensor starts at.
    """
    import torch
    # One sum is NaN or infinite when any value is, and costs next to nothing on a sound decode.
    if bool(torch.isfinite(pixels.sum())):
        return 0
    invalid = ~torch.isfinite(pixels)
    # On the CPU from here: MPS has no float64.
    per_frame = invalid.sum(dim=[d for d in range(pixels.ndim) if d != frame_dim]).cpu()
    return judge(per_frame, pixels.numel() // pixels.shape[frame_dim], first_frame)


def judge(per_frame, values, first_frame):
    """The sum of the invalid values of each frame (host memory); raises InvalidPixels as count_invalid does. `values`: of one frame."""
    share = per_frame.double() / values
    broken = (share > FRAME_SHARE).nonzero()
    if len(broken):
        index = int(broken[0])
        error = InvalidPixels('The video decoder produced invalid pixels, so no video was saved: %.0f%% of frame %d '
                              'is not a number.' % (100 * float(share[index]), first_frame + index + 1))
        error.share = float(share[index])
        raise error
    return int(per_frame.sum())
