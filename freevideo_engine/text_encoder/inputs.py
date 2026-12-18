# SPDX-License-Identifier: Apache-2.0
"""One request's model inputs, and the 3-axis rotary positions and vision masks derived from them.

``ModelInputs`` is what the tokenizer stage hands the model: the token ids of the whole presentation (vision
blocks appear as runs of the image or video placeholder id, one placeholder per merged vision token) and the
flattened patches of each modality's batch, in the order the placeholder runs appear.

Positions follow ``Qwen3VLModel.get_rope_index`` of Hugging Face transformers 5.15.0
(``models/qwen3_vl/modeling_qwen3_vl.py``, Apache-2.0, Copyright 2025 The Qwen Team and The HuggingFace Inc.
team), written for a single sequence: text advances all three axes together; a vision block takes
(time, row, column) positions offset by the current position and advances the sequence position by the larger
side of its merged grid.
"""
import itertools
from dataclasses import dataclass
from typing import Optional

import torch


@dataclass
class ModelInputs:
    input_ids: torch.Tensor                       # [L] long
    image_pixels: Optional[torch.Tensor] = None   # [patches, 3 * temporal * patch * patch]
    image_grid_thw: Optional[torch.Tensor] = None   # [images, 3] (t, h, w) in patches
    video_pixels: Optional[torch.Tensor] = None
    video_grid_thw: Optional[torch.Tensor] = None
    tags: Optional[torch.Tensor] = None           # [L] per-token modality tags of the presentation (not used by the model)

    @property
    def length(self):
        return int(self.input_ids.shape[-1])


def token_types(ids, image_token_id, video_token_id):
    """0 for text, 1 for an image placeholder, 2 for a video placeholder."""
    types = torch.zeros_like(ids)
    types[ids == image_token_id] = 1
    types[ids == video_token_id] = 2
    return types


def rope_positions(inputs, config):
    """[3, L] rotary positions (time, row, column) of the sequence."""
    merge = config.vision.spatial_merge_size
    types = token_types(inputs.input_ids.reshape(-1), config.image_token_id, config.video_token_id).tolist()
    grids = {1: iter(inputs.image_grid_thw.tolist() if inputs.image_grid_thw is not None else []),
             2: iter(_split_video_grids(inputs.video_grid_thw))}
    parts, current = [], 0
    for kind, group in itertools.groupby(types):
        length = len(list(group))
        if kind == 0:
            parts.append(torch.arange(length).view(1, -1).expand(3, -1) + current)
            current += length
            continue
        try:
            t, h, w = next(grids[kind])
        except StopIteration:
            raise ValueError('More vision placeholder runs than vision inputs') from None
        rows, cols = h // merge, w // merge
        if t * rows * cols != length:
            raise ValueError('A vision placeholder run holds %d tokens but its grid needs %d' % (length, t * rows * cols))
        time = torch.arange(t).view(-1, 1, 1).expand(t, rows, cols)
        row = torch.arange(rows).view(1, -1, 1).expand(t, rows, cols) + current
        col = torch.arange(cols).view(1, 1, -1).expand(t, rows, cols) + current
        parts.append(torch.stack((time + current, row, col)).reshape(3, -1))
        current += max(rows, cols)
    for kind, rest in grids.items():
        if next(rest, None) is not None:
            raise ValueError('Fewer vision placeholder runs than vision inputs')
    return torch.cat(parts, dim=1)


def _split_video_grids(grid):
    """Each temporal group of a video is its own placeholder run (the presentation labels them one by one)."""
    if grid is None:
        return []
    rows = []
    for t, h, w in grid.tolist():
        rows.extend([[1, h, w]] * t)
    return rows


def _patches(frames, grid, config):
    """Flattened patches [t*h*w, 3*temporal*patch*patch] of ``frames`` ([N, H, W, 3], 0..1), resized to ``grid``.

    Layout follows ``Qwen2VLImageProcessor._preprocess`` / ``Qwen3VLVideoProcessor`` of transformers (Apache-2.0,
    Copyright 2025 The Qwen Team and The HuggingFace Inc. team): bicubic resize, rescale to -1..1 (mean = std = 0.5),
    pad the frame count to a multiple of the temporal patch by repeating the last frame, then group
    (time, merge-row, merge-col, merge-sub-row, merge-sub-col) so a merge window is contiguous.
    """
    import torch.nn.functional as F
    vision = config.vision
    patch, merge, temporal = vision.patch_size, vision.spatial_merge_size, vision.temporal_patch_size
    t, h, w = grid
    x = torch.as_tensor(frames).float()
    x = x.permute(0, 3, 1, 2)                                    # [N, 3, H, W]
    if tuple(x.shape[-2:]) != (h * patch, w * patch):
        x = F.interpolate(x, size=(h * patch, w * patch), mode='bicubic', antialias=True, align_corners=False)
        x = x.clamp_(0, 1)
    x = (x - 0.5) / 0.5
    if x.shape[0] % temporal:
        x = torch.cat([x, x[-1:].expand(temporal - x.shape[0] % temporal, -1, -1, -1)])
    if x.shape[0] // temporal != t:
        raise ValueError('A source of %d frames does not fit a grid of %d temporal patches' % (x.shape[0], t))
    c = x.shape[1]
    x = x.reshape(t, temporal, c, h // merge, merge, patch, w // merge, merge, patch)
    x = x.permute(0, 3, 6, 4, 7, 2, 1, 5, 8)
    return x.reshape(t * h * w, c * temporal * patch * patch)


def to_inputs(tokens, config):
    """``ModelInputs`` of a tokenizer ``Tokens`` (a ``ModelInputs`` passes through)."""
    if isinstance(tokens, ModelInputs):
        return tokens
    temporal = config.vision.temporal_patch_size
    groups = {'image': ([], []), 'video': ([], [])}
    for source in tokens.vision_sources:
        frames = torch.as_tensor(source.data)
        if source.kind == 'image' and frames.shape[0] == 1:
            frames = frames.expand(temporal, -1, -1, -1)         # a picture is one temporal patch of the same frame twice
        pixels, grids = groups[source.kind]
        pixels.append(_patches(frames, source.grid, config))
        grids.append(list(source.grid))

    def pack(kind):
        pixels, grids = groups[kind]
        if not pixels:
            return None, None
        return torch.cat(pixels), torch.tensor(grids, dtype=torch.long)

    image_pixels, image_grid = pack('image')
    video_pixels, video_grid = pack('video')
    return ModelInputs(input_ids=torch.tensor(tokens.ids, dtype=torch.long), image_pixels=image_pixels,
                       image_grid_thw=image_grid, video_pixels=video_pixels, video_grid_thw=video_grid,
                       tags=torch.tensor(tokens.tags) if tokens.tags is not None else None)
