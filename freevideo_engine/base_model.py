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


def name(manifest):
    """What beside_models.json calls these weights: '' for the hybrid ones, None for others it does not list.

    By the weights its sampling tables are for, as the tables of a request are found."""
    if describe(manifest)['attention'] == 'hybrid':
        return ''
    from .adaln_assets import weight_identity
    from .beside_install import catalog
    try:
        weights = weight_identity(manifest)
    except (KeyError, TypeError, ValueError):
        return None
    return next((model for model, said in catalog()['models'].items()
                 if any(table['identity']['weights'] == weights for table in (said.get('tables') or {}).get('sets', []))), None)


def own_record(root, cache):
    """What machine.json says of an installation whose own weights are a model of beside_models.json; {} for any other.

    A version from before that model takes every INT8 cache for the one it knows, and would load these weights as that.
    So the record reads there as that of an engine without a video model yet: it opens, and downloads its own before the
    first video. `own_model` is what this version goes by (`none_installed`)."""
    from .prepared_model import catalog
    from .variant_cleanup import variant_at
    known = catalog()
    model = variant_at(Path(root), known, cache)[0] if cache else None
    if model is None or not known['variants'][model].get('beside'):
        return {}
    return dict(video_model=False, engine_only=True, own_model=model, model_revision='beside/' + model)


def none_installed(machine):
    """Whether a machine.json says that this installation has no video model: the image model alone, or the engine alone."""
    return machine.get('video_model') is False and not machine.get('own_model')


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
