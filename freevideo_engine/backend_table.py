"""The backend table: one row per model, level and platform (speed/backend-table-draft-1220.md, step A).

Step A only writes down what is chosen today, and every value is taken from the place that decides it now (tiers.py), so
the two cannot differ. Step B: `vram_model` names the GPU memory model (vram_models.py) of the row's backends, and the
planner reads its memory tables through it (policy._vram); every row of a model names the same one until a row's
backends differ in memory.
`dit_quant`, `encoder_quant`, `decoder` and `attention` are 'planner' until then: the planner picks them from the card and the
request today. `step_lora` is None (the steps come from the level table); later a few-step LoRA's name.

The acceptance band belongs to an option, not to a row (speed/model-interface-speed-gate-1220.md): OPTION_BANDS says what
changing from the reference to this option does: 'exact' (same seed, same bits), 'close' (PSNR >= 35 dB) or 'changed'
(blind test). Only what has been measured is listed. A row records `accepted`: by which band and which evidence (a path to
the min5 or Bench 40 result) its defaults were fixed; None until a step records it."""
from __future__ import annotations

from . import tiers

PLANNER = 'planner'
PLATFORMS = ('cuda', 'mac')          # switching is open on cuda only; mac is one fixed row per level
BANDS = ('exact', 'close', 'changed')
ATTENTION = ('cudnn', 'torch-flash', 'sage2', 'fa2', 'fa4')      # attention.BACKENDS, spelled out so this file imports nothing heavy
DIT_QUANT = ('int8', 'bf16-weight-only', 'native-fp8')           # the engine's linear_compute values
# Draft names, fixed when the planner reads the table (steps B and C): the engine has no option of this name yet.
ENCODER_QUANT = ('bf16', 'nvfp4')
DECODER = ('fp16', 'full')
STEP_CACHE = (None, 'easycache-av', 'fbcache')                    # tiers.STEP_CACHES
# (column, option) -> (band, the option it is compared with)
OPTION_BANDS = {('attention', 'sage2'): ('close', 'cudnn'), ('step_cache', 'easycache-av'): ('changed', None)}
# (int8 against the weight-only bf16 and fp8 is not listed: which of them it was measured against is not recorded here.)

MODELS = ('vdn',)
VRAM_MODELS = {'vdn': 'vdn'}   # model -> its memory model in vram_models.MODELS


def rows(model='vdn'):
    """Every row of a model, in the order of the levels."""
    if model not in MODELS:
        raise KeyError(model)
    out = []
    for platform in PLATFORMS:
        for tier, plan in tiers.table(mac=platform == 'mac').items():
            out.append(dict(model=model, tier=tier, platform=platform, steps=plan['steps'], two_pass=plan['two_pass'],
                            step_cache=plan['step_cache'], upscale=plan['upscale'], dit_quant=PLANNER, encoder_quant=PLANNER,
                            decoder=PLANNER, attention=PLANNER, step_lora=None, accepted=None, vram_model=VRAM_MODELS[model]))
    return out


def row(model, tier, platform):
    """The row for (model, level, platform); KeyError when there is none."""
    for found in rows(model):
        if found['tier'] == tier and found['platform'] == platform:
            return found
    raise KeyError((model, tier, platform))


def vram_model(model='vdn'):
    """The memory model the planner uses for a model: the one all its rows name (it plans before a level is known)."""
    names = {found['vram_model'] for found in rows(model)}
    if len(names) != 1:
        raise ValueError('rows of %s name different memory models: %s' % (model, sorted(names)))
    return names.pop()
