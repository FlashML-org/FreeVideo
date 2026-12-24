"""What the prepared weights are a model of: VDN's hybrid attention, or H3 as it was published.

The manifest of prepared weights says it in `model`; without that entry they are the hybrid ones, as every file
prepared before it was. Not in weights.py: the hash of that file is part of the name of the weights people prepared."""
import json
from pathlib import Path

HYBRID = {'attention': 'hybrid', 'video_shift': 12., 'audio_shift': 3.}


def describe(manifest):
    said = manifest.get('model')
    if said is None:
        return dict(HYBRID)
    if set(said) != set(HYBRID) or said['attention'] not in ('hybrid', 'full'):
        raise ValueError('These weights are of a model this version does not know')
    return dict(said, video_shift=float(said['video_shift']), audio_shift=float(said['audio_shift']))



def check_request(manifest, fast_mode=None, mac=False):
    """Refuse, before anything is loaded, what these weights cannot do. The hybrid ones do all of it."""
    if describe(manifest)['attention'] == 'hybrid':
        return
    if mac:
        raise ValueError('These weights are not available on Mac yet')
    if fast_mode:
        raise ValueError('The fastest mode was trained for other weights than these')


def shifts(description, asked=None):
    """The time shifts to sample with: those the request asks for ([video, audio]), else the model's own.

    A LoRA for fewer steps is trained at its own shifts, so they belong to the request and not to the weights."""
    keys = ('video_shift', 'audio_shift')
    if asked is None:
        return {key: description[key] for key in keys}
    if (not isinstance(asked, (list, tuple)) or len(asked) != 2
            or any(type(n) not in (int, float) or not 0 < n <= 100 for n in asked)):
        raise ValueError('Time shifts are two numbers above 0: video and audio')
    return dict(zip(keys, map(float, asked)))


def skeleton(base, checkpoint, description):
    from . import weights
    if description['attention'] == 'hybrid':
        return weights.skeleton(base, checkpoint)
    import torch
    from .paths import add_vdn
    add_vdn()       # the diffusers with this model comes from there
    from diffusers import MiniMaxH3Transformer3DModel
    from diffusers.models.transformers.transformer_minimax_h3 import MiniMaxH3RotaryPosEmbed
    config = json.loads((Path(base) / 'transformer/config.json').read_text(encoding='utf-8'))
    with torch.device('meta'):
        model = MiniMaxH3Transformer3DModel.from_config(config).bfloat16()
        for name, module in model.named_modules():
            if any(key in name for key in model._keep_in_fp32_modules):
                module.float()
    model.rope = MiniMaxH3RotaryPosEmbed(config['rope_freq_dim'], config['rope_theta'])
    return model.eval().requires_grad_(False)
