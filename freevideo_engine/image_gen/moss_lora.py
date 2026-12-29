"""LoRAs for the MOSS-Image DiT (``lora_branches``).

The files people train name the blocks' projections as the model does (``layers.N.proj.q`` ... ``ffn_down``); some fuse q, k
and v into one ``qkv``, whose rows are taken apart here. Many also train the few layers outside the blocks: the text
projection, the modulation, the ends. A file without block 22 is whole: MOSS leaves that block out for its own guidance.
"""
import json
from pathlib import Path

import torch

from . import lora_branches
from .lora_branches import card_gib, key  # noqa: F401  (the pipeline asks this module)

UNUSABLE = 'This LoRA was not trained for MOSS-Image and cannot be used.'
FUSED = ('q', 'k', 'v')
DIM, FFN, LAYERS = 3072, 8192, 42   # the released model's, for a file looked at before the model is installed
TEXT, FREQUENCY, LATENT = 4096, 256, 128


def layout(dim, ffn, layers, text=TEXT, frequency=FREQUENCY, latent=LATENT):
    """name -> (in, out) of every layer a LoRA may name, the fused ``qkv`` of each block among them."""
    ends = {'text_embedder.proj': (text, dim), 'video_embedder': (latent, dim), 'final_linear_video': (dim, latent),
            'time_embedding.0': (frequency, dim), 'time_embedding.2': (dim, dim),
            'shared_block_modulation': (dim, 6 * dim), 'video_head_modulation': (dim, 2 * dim)}
    block = dict(qkv=(dim, dim * len(FUSED)), proj=(dim, dim), ffn_gate=(dim, ffn), ffn_up=(dim, ffn), ffn_down=(ffn, dim))
    ends.update({'text_embedder.blocks.%d.%s' % (i, part): shape for i in range(2) for part, shape in block.items()})
    return dict(ends, **_blocks(dim, ffn, layers))


def _blocks(dim, ffn, layers):
    parts = dict(q=(dim, dim), k=(dim, dim), v=(dim, dim), o=(dim, dim), qkv=(dim, dim * len(FUSED)),
                 ffn_up_gate=(dim, 2 * ffn), ffn_down=(ffn, dim))
    return {'layers.%d.proj.%s' % (i, part): shape for i in range(layers) for part, shape in parts.items()}


def shapes(transformer):
    proj = transformer.layers[0].proj
    known = {name: (module.in_features, module.out_features) for name, module in transformer.named_modules()
             if isinstance(module, torch.nn.Linear) and not name.startswith('layers.')}
    return dict(known, **_blocks(proj['q'].in_features, proj['ffn_down'].in_features, len(transformer.layers)))


def inspect_file(path):
    return lora_branches.inspect(path, layout(DIM, FFN, LAYERS))


def check(loras, folder):
    config = json.loads((Path(folder) / 'transformer' / 'config.json').read_text(encoding='utf-8'))
    lora_branches.check(loras, layout(config['dim'], config['ffn_dim'], config['num_layers'], config.get('text_dim', TEXT),
                                      config.get('freq_dim', FREQUENCY), config.get('latent_channels', LATENT)), UNUSABLE)


class MossLoras(lora_branches.Branches):
    unusable = UNUSABLE

    def __init__(self, loras, transformer, device):
        self.dim = transformer.layers[0].proj['q'].in_features
        super().__init__(loras, shapes(transformer), device)

    def place(self, name):
        if name.endswith('.proj.qkv'):
            return [(name[:-3] + part, i * self.dim, self.dim, 0) for i, part in enumerate(FUSED)]
        return None
