"""Where the generated video lies in a packed sequence. Every other row is always read in full."""
import dataclasses

import torch


@dataclasses.dataclass(frozen=True)
class SpanSpec:
    """A video span: rows [start, start + T * H * W), row-major in T, H, W."""
    start: int
    grid: tuple


@dataclasses.dataclass(frozen=True)
class LayoutSpec:
    seq_len: int
    target: SpanSpec


def segment_grid(position_ids, start, stop):
    """(T, H, W) of the rows if they are T, H, W row-major, else None."""
    pos = position_ids[start:stop]
    if not len(pos):
        return None
    axes = [torch.unique(pos[:, i]) for i in range(3)]
    t, h, w = (a.numel() for a in axes)
    if t * h * w != stop - start:
        return None
    expected = torch.stack(torch.meshgrid(*axes, indexing='ij'), dim=-1).reshape(-1, 3)
    return (t, h, w) if torch.equal(expected, pos.to(expected.dtype)) else None
