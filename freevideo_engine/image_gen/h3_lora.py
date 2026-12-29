"""LoRAs for the MiniMax H3 Image DiT (``lora_branches``).

Most files name the projections as the model does (``blocks.N.attn.qkv_proj`` ... ``mlp.fc2``, and the two blocks of the
``token_refiner``). A diffusers file has q, k and v apart, which are parts of one layer here, and the two halves of the
first feed-forward layer the other way round. The video model has the same layers at the same sizes, so a file cannot be
told from one trained for it.
"""
from functools import lru_cache

from . import lora_branches
from .h3_dit import FFN, HEAD_DIM, HEADS, HIDDEN, LAYERS, REFINER_LAYERS
from .lora_branches import card_gib  # noqa: F401  (the pipeline asks this module)

UNUSABLE = 'This LoRA was not trained for MiniMax H3 Image and cannot be used.'
INNER = HEADS * HEAD_DIM
NATIVE = {'attn.qkv_proj': (HIDDEN, INNER * 3), 'attn.out_proj': (INNER, HIDDEN), 'mlp.fc1': (HIDDEN, FFN * 2), 'mlp.fc2': (FFN, HIDDEN)}
# A diffusers name -> its size, and the (layer, first row, rows, column) its rows go to.
DIFFUSERS = {'attn.to_q': ((HIDDEN, INNER), [('attn.qkv_proj', 0, INNER, 0)]),
             'attn.to_k': ((HIDDEN, INNER), [('attn.qkv_proj', 0, INNER, INNER)]),
             'attn.to_v': ((HIDDEN, INNER), [('attn.qkv_proj', 0, INNER, INNER * 2)]),
             'attn.to_out.0': ((INNER, HIDDEN), [('attn.out_proj', 0, HIDDEN, 0)]),
             'ff.net.0.proj': ((HIDDEN, FFN * 2), [('mlp.fc1', 0, FFN, FFN), ('mlp.fc1', FFN, FFN, 0)]),
             'ff.net.2': ((FFN, HIDDEN), [('mlp.fc2', 0, HIDDEN, 0)])}


@lru_cache(maxsize=1)
def _names():
    """(name -> (in, out) of every layer a LoRA may name, a diffusers name -> where its rows go)."""
    known, places = {}, {}
    for ours, theirs, count in (('blocks.%d.', 'transformer_blocks.%d.', LAYERS),
                                ('token_refiner.blocks.%d.', 'token_refiner.refiner_blocks.%d.', REFINER_LAYERS)):
        for i in range(count):
            known.update({ours % i + part: shape for part, shape in NATIVE.items()})
            for part, (shape, rows) in DIFFUSERS.items():
                known[theirs % i + part] = shape
                places[theirs % i + part] = [(ours % i + layer, *where) for layer, *where in rows]
    return known, places


def inspect_file(path):
    return lora_branches.inspect(path, _names()[0])


def check(loras):
    lora_branches.check(loras, _names()[0], UNUSABLE)


class H3Loras(lora_branches.Branches):
    rows = 1024   # the first feed-forward layer is 28672 wide: more at a time would hold half a GiB beside the picture
    unusable = UNUSABLE

    def __init__(self, loras, device):
        super().__init__(loras, _names()[0], device)

    def place(self, name):
        return _names()[1].get(name)
