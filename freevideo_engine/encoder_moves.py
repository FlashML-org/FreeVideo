"""The convolutions of H3's video encoder with fewer copies of what they read.

Between two convolutions the published encoder writes the same values out up to five times: its rows turned so that the
normalization sees one frame at a time, turned back, the activation, the reflected border, the two empty frames in front. On an
RTX PRO 6000 that was two fifths of its time. Here the normalized frames are activated in place and copied once, straight to
where the convolution reads them; the border is copied from there. The convolution gets the same bits in the same layout, so
the latents are the same, on the card to the bit. FREEVIDEO_ENCODER_MOVES=off leaves the published forwards."""
import os
import types

SWITCH = 'FREEVIDEO_ENCODER_MOVES'


def _known(conv, spatial):
    return (conv.spatial_padding == spatial and conv.temporal_padding == 2 and conv.spatial_padding_mode == 'reflect'
            and tuple(conv.kernel_size) == (3, 3, 3) and conv.groups == 1)


def _alone(hidden, conv):
    """One clip, large enough to be reflected, that nobody asks a gradient of. Whether gradients are on at all is a setting of the
    thread: with nothing that needs one it changes no value, and a caller that left it on gets the fewer copies too."""
    import torch
    return (hidden.shape[0] == 1 and min(hidden.shape[-2:]) >= 2
            and not (torch.is_grad_enabled() and (hidden.requires_grad or conv.weight.requires_grad)))


def _framed(frames, before, after):
    """[frames, channels, height, width] as the [1, channels, 2 + frames, height + before + after, width + before + after] a causal
    convolution reads: two empty frames in front, a border reflected about the outermost pixels."""
    import torch
    count, channels, height, width = frames.shape
    out = torch.empty((1, channels, count + 2, height + before + after, width + before + after), dtype=frames.dtype, device=frames.device)
    out[:, :, :2].zero_()
    seen = out[0, :, 2:]
    seen[:, :, before:before + height, before:before + width] = frames.transpose(0, 1)
    rows = seen[:, :, before:before + height]
    if before:
        rows[..., 0] = rows[..., 2]
    if after:
        rows[..., -1] = rows[..., -3]
    # The corners last, from rows that have their own border.
    if before:
        seen[:, :, 0] = seen[:, :, 2]
    if after:
        seen[:, :, -1] = seen[:, :, -3]
    return out


def _convolved(conv, read):
    import torch.nn.functional as F
    return F.conv3d(read, conv.weight, conv.bias, stride=conv.stride, padding=0, dilation=conv.dilation)


def _activated(norm, hidden):
    """What norm and SiLU make of `hidden` [1, channels, frames, height, width], frame by frame: [frames, channels, height, width]."""
    import torch.nn.functional as F
    frames = hidden[0].transpose(0, 1).contiguous().unsqueeze(2)
    return F.silu(F.group_norm(frames, norm.num_groups, norm.weight, norm.bias, norm.eps), inplace=True).squeeze(2)


def _resnet(self, hidden_states):
    if not _alone(hidden_states, self.conv1):
        return self._freevideo_published_forward(hidden_states)
    residual = hidden_states
    hidden = _convolved(self.conv1, _framed(_activated(self.norm1, hidden_states), 1, 1))
    hidden = _convolved(self.conv2, _framed(_activated(self.norm2, hidden), 1, 1))
    if self.conv_shortcut is not None:
        residual = self.conv_shortcut(residual)
    return hidden.add_(residual)


def _downsample(self, hidden_states):
    if not _alone(hidden_states, self.conv):
        return self._freevideo_published_forward(hidden_states)
    return _convolved(self.conv, _framed(hidden_states[0].transpose(0, 1), 0, 1))


def install(encoder):
    """Give the blocks of a MiniMaxH3VideoEncoder3d these forwards; a block that is not built as published keeps its own.

    Returns how many blocks have them."""
    import torch
    if os.environ.get(SWITCH, '').strip().lower() in ('off', '0', 'false') or torch.version.hip:    # not measured on an AMD card
        return 0
    count = 0
    for block in getattr(encoder, 'down_blocks', ()):
        parts = [(each, _resnet) for each in block.resnets if _known(each.conv1, 1) and _known(each.conv2, 1)]
        parts += [(each, _downsample) for each in block.downsamplers or () if each.spatial_stride == 2 and each.spatial_padding_mode == 'reflect'
                  and _known(each.conv, 0)]
        for module, forward in parts:
            if not hasattr(module, '_freevideo_published_forward'):
                module._freevideo_published_forward = module.forward
                module.forward = types.MethodType(forward, module)
                count += 1
    return count
