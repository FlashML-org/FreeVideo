"""Validate the pinned VDN first/last-frame conditioning contract."""
from . import picture_size


def first_pass_size(sampling):
    """What the encoder needs to encode a keyframe for the smaller first pass too, or None without one."""
    first, lift = sampling['first'], sampling.get('upscale_target')
    if not sampling.get('enabled') or not lift or first == lift:
        return None
    return dict(width=first['width'], height=first['height'], left=sampling['crop']['left'], top=sampling['crop']['top'])


def first_pass_picture(picture, size):
    """One [height, width, 3] uint8 keyframe at the first-pass size, with the border the upscaled video is cropped by."""
    import numpy as np
    from PIL import Image
    left, top = size['left'], size['top']
    if left or top:
        picture = np.pad(picture, ((top, top), (left, left), (0, 0)), mode='edge')
    return np.array(picture_size.resize(Image.fromarray(picture), (size['width'], size['height']), Image.Resampling.LANCZOS))


def used_pictures(encoded, conditions, canvas):
    """Whether ``encoded`` holds every keyframe of ``conditions`` at the size of ``canvas``."""
    return bool(encoded and (encoded['width'], encoded['height']) == (canvas['width'], canvas['height'])
                and len(encoded['latents']) == len(conditions[1]))


def first_pass_conditions(conditions, target, canvas, encoded=None):
    """The keyframe latents of the smaller first-pass canvas.

    ``encoded`` is what the encoder made of the pictures at that size (first_pass_latents of the conditioning). A
    latent is not a picture: resized, it no longer stands for the same picture made smaller, and thin dark lines of
    the keyframe turn white in the frames between. Resizing it remains for conditioning without the pictures.

    Pad the same border that will be cropped after upscaling, then resample
    spatially with antialiasing. The original encoded anchors are untouched
    and used at full resolution for the tail. This also supports native
    ComfyUI conditioning, where the source pixels are no longer available.
    """
    from torch.nn import functional as F
    from .two_pass import plan, SCALES
    # The first-pass canvas tells the upscale factor apart: each factor has its own size.
    for scale in SCALES:
        sampling = plan(target, staged=True, scale=scale)
        if all(canvas[key] == sampling['first'][key] for key in ('width', 'height', 'frames')):
            break
    else:
        raise ValueError('Keyframe resize must match the planned first-pass canvas')
    anchors, latents = conditions
    if used_pictures(encoded, conditions, canvas):
        return anchors, [small.to(latent.device, latent.dtype) for small, latent in zip(encoded['latents'], latents)]
    left, top = (sampling['crop'][key] // 16 for key in ('left', 'top'))
    size = (canvas['height'] // 16, canvas['width'] // 16)
    resized = []
    for latent in latents:
        image = latent.squeeze(2)
        if left or top:
            image = F.pad(image, (left, left, top, top), mode='replicate')
        resized.append(F.interpolate(image, size=size, mode='bilinear',
                                    align_corners=False, antialias=True).unsqueeze(2).contiguous())
    return anchors, resized


def validate_conditioning(prompt, tags, conditions, task, width, height):
    import torch

    if prompt.ndim != 2 or prompt.shape[1] != 5120 or not prompt.shape[0]:
        raise ValueError('Expected H3 layer-50 prompt embeddings [L,5120]')
    if tags.ndim != 1 or tags.shape[0] != prompt.shape[0] or not bool(((tags == 0) | (tags == 1)).all()):
        raise ValueError('Invalid H3 text/vision token tags')
    if task == 't2va':
        if conditions or not bool((tags == 1).all()):
            raise ValueError('Keyframe input requires an Engine with task=fl2va')
        return
    expected_anchors = {'i2va': ('first',), 'l2va': ('last',), 'fl2va': ('first', 'last')}
    if task not in expected_anchors or not conditions:
        raise ValueError('Keyframe task requires its encoded anchors')
    anchors, latents = conditions
    from .mid_keyframes import native_anchors, validate_order
    validate_order(tuple(anchors), task)
    if native_anchors(anchors) != expected_anchors[task] or len(latents) != len(anchors):
        raise ValueError(task + ' requires anchors ' + repr(expected_anchors[task]))
    if not bool((tags == 0).any()):
        raise ValueError('Keyframes require prompt embeddings encoded with their images')
    expected = (1, 24, 1, height // 16, width // 16)
    for value in latents:
        if not isinstance(value, torch.Tensor) or tuple(value.shape) != expected:
            raise ValueError('Keyframe latent shape does not match the requested canvas')
        if value.dtype != torch.float32 or not bool(torch.isfinite(value).all()):
            raise ValueError('Keyframe latents must be finite float32 tensors')
