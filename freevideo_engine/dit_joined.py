"""The steps between the int8 products of the published model's transformer blocks, joined (dit_kernels).

A block with ConvRot int8 matrices spends a sixth to a quarter of its time between its products, each step a pass over whole
planes. Joined, the norm before a layer ends in the int8 rows that layer reads, so its BF16 plane is never written; the sum
after the attention and the next norm are one pass; queries and keys take one pass each instead of three; the gate belongs to
its product; and a product writes to its place instead of into a plane that is copied there.

The blocks return the same bits. On an RTX PRO 6000 a block of 38170 rows takes 115 ms instead of 125, one of 10198 rows
18.5 ms instead of 20.4, and up to 0.9 GB less of the card's memory.

FREEVIDEO_DIT_JOINED=off keeps the separate steps. It is for full attention with int8 matrices alone. A layer that carries a LoRA computed
beside it needs the BF16 plane, so its whole block keeps the separate steps, as do blocks of any other kind. A residual kept
in host memory is normalized in tiles: before the attention by the joined step, straight into int8 rows; before the feed-forward by the
separate one, because its output takes the place of the plane it reads. The layers' own steps are joined in both. Where a kernel does
not compile or run, nothing is joined (works()).
"""
import json
import os

import torch

SWITCH = 'FREEVIDEO_DIT_JOINED'
# How often each part ran joined, for measurements.
CALLS = dict(blocks=0, attention=0, feed_forward=0)
_works = {}     # the shapes of a block's kernels -> whether they ran in this process


def asked():
    return os.environ.get(SWITCH, '').lower() not in ('0', 'off', 'false')


class Rows:
    """The int8 rows of a BF16 plane [1, tokens, channels] that is not kept: what every product of a layer reads."""

    def __init__(self, values, scales):
        self.values, self.scales = values, scales
        self.device, self.dtype = values.device, torch.bfloat16

    def __len__(self):
        return len(self.values)

    def fill(self, start, stop, rows):
        self.values[start:stop].copy_(rows[0])
        self.scales[start:stop].copy_(rows[1])

    def part(self, rows):
        return Rows(self.values[rows], self.scales[rows])

    def product(self, linear, channels=slice(None), out=None):
        """The output channels of an int8 linear layer, [tokens, channels] in BF16."""
        from .int8_ops import matmul
        return matmul((self.values, self.scales), linear.weight_int8[channels], linear.weight_scale.reshape(-1)[channels],
                      None if linear.bias is None else linear.bias[channels], out_dtype=self.dtype, out=out)


def rows_of(plane):
    """The int8 rows of BF16 rows [..., channels]."""
    from . import dit_kernels
    _forget_last_input()
    return Rows(*dit_kernels.rotate_quantize(plane))


def _forget_last_input():
    """Int8Linear keeps the input it read last; nothing here replaces it, so it would stay on the card."""
    from .int8_ops import Int8Linear
    Int8Linear._last.clear()


def _alone(*linears):
    """Int8 layers with nothing put on them: a LoRA beside one reads the BF16 plane."""
    from .int8_ops import Int8Linear
    return all(type(linear) is Int8Linear and 'forward' not in vars(linear) and not hasattr(linear, '_freevideo_lora')
               for linear in linears)


def _attention_layers(attn):
    return attn.to_q, attn.to_k, attn.to_v, attn.to_out[0]


def _feed_forward_layers(ff):
    return ff.net[0].proj, ff.net[2]


def attention_joins(attn, hidden):
    return (getattr(attn, '_freevideo_joined', False) and hidden.dtype == torch.bfloat16
            and _alone(*_attention_layers(attn)))


def feed_forward_joins(ff, hidden):
    return (getattr(ff, '_freevideo_joined', False) and hidden.dtype == torch.bfloat16
            and _alone(*_feed_forward_layers(ff)))


def block_joins(block, hidden, tables):
    """Whether both norms of a block may hand int8 rows to their layers instead of a plane."""
    return (getattr(block, '_freevideo_joined', False) and len(hidden) == 1 and hidden.is_contiguous()
            and all(plane.dtype == torch.bfloat16 for plane in (hidden, *tables, block.norm1.weight, block.norm2.weight))
            and getattr(block.attn.forward, 'takes_rows', False) and getattr(block.ff.forward, 'takes_rows', False)
            and attention_joins(block.attn, hidden) and feed_forward_joins(block.ff, hidden))


def normalized(hidden, norm, scale, shift, indices):
    """The int8 rows of the modulated norm of `hidden`, [1, tokens, channels]."""
    from . import dit_kernels
    _forget_last_input()
    CALLS['blocks'] += 1
    return Rows(*dit_kernels.modulated_rows(hidden[0], norm.weight, scale, shift, indices, norm.eps))


def attention_takes_tiles(block, hidden, tables):
    """Whether the norm before the attention may write int8 rows tile by tile, where the stream itself goes to host memory."""
    return (getattr(block, '_freevideo_joined', False) and len(hidden) == 1 and hidden.is_contiguous() and getattr(block.attn.forward, 'takes_rows', False)
            and all(plane.dtype == torch.bfloat16 for plane in (hidden, *tables, block.norm1.weight)) and attention_joins(block.attn, hidden))


def normalized_in_tiles(hidden, norm, scale, shift, indices, tiles):
    """normalized(), written while `tiles(hidden, write)` walks the stream. Every row has its own scale, so tiles change no bit."""
    from . import dit_kernels
    _forget_last_input()
    _, count, channels = hidden.shape
    result = Rows(torch.empty((count, channels), dtype=torch.int8, device=hidden.device), torch.empty(count, dtype=torch.float32, device=hidden.device))
    tiles(hidden, lambda rows, start, stop: result.fill(start, stop, dit_kernels.modulated_rows(
        rows[0], norm.weight, scale, shift, indices[start:stop], norm.eps)))
    return result


def added_and_normalized(hidden, gate, branch, norm, scale, shift, indices):
    """branch = hidden + gate[i] * branch in its own memory, and the int8 rows of its modulated norm."""
    from . import dit_kernels
    return Rows(*dit_kernels.added_rows(hidden[0], branch[0], gate, norm.weight, scale, shift, indices, norm.eps))


def feed_forward(ff, hidden, chunk):
    """The feed-forward of `hidden`, a plane or its Rows, `chunk` rows at a time. A plane that the block hands over takes the
    output, tile by tile."""
    from . import dit_kernels
    CALLS['feed_forward'] += 1
    wide, back = _feed_forward_layers(ff)
    ready = isinstance(hidden, Rows)
    if ready:
        output = torch.empty((1, len(hidden), back.out_features), device=hidden.device, dtype=hidden.dtype)
    else:
        output = hidden if getattr(ff, '_freevideo_owns_input', False) else torch.empty_like(hidden)
        hidden = hidden.reshape(-1, hidden.shape[-1])
    out = output.view(-1, output.shape[-1])
    for start in range(0, len(hidden), chunk):
        tile = slice(start, start + chunk)
        rows = hidden.part(tile) if ready else rows_of(hidden[tile])
        value = dit_kernels.gated_matmul((rows.values, rows.scales), wide.weight_int8, wide.weight_scale, wide.bias)
        del rows
        value = rows_of(value)
        value.product(back, out=out[tile])
        del value
    return output


def works(hidden, heads, head_dim, wide, turned, eps, device):
    """Whether every kernel runs here, tried once in a process on a few rows of a block's own widths. That also compiles them:
    no row count makes another variant."""
    key = hidden, heads, head_dim, wide, turned, str(device)
    if key in _works:
        return _works[key]
    try:
        from . import dit_kernels as kernels, int8_ops
        if not kernels.norm_fits(hidden):
            raise ValueError('no kernel for a stream of %d channels' % hidden)
        plane = lambda *shape: torch.ones(shape, device=device, dtype=torch.bfloat16)
        x, table, indices = plane(3, hidden), plane(2, hidden), torch.tensor([0, 1, 0], device=device)
        rows = kernels.modulated_rows(x, table[0], table, table, indices, eps)
        kernels.added_rows(x, plane(3, hidden), table, table[0], table, table, indices, eps)
        angle = torch.ones((3, turned), device=device)
        kernels.norm_turn(plane(3, heads, head_dim), plane(head_dim), eps, angle, angle)
        kernels.rotate_quantize(plane(3, heads * head_dim))
        kernels.rotate_quantize(plane(3, wide))
        value = kernels.gated_matmul(rows, torch.ones((128, hidden), device=device, dtype=torch.int8), torch.ones(128, device=device) / 1e6)
        if not all(bool(torch.isfinite(result).all()) for result in (rows[1], value)):
            raise RuntimeError('the kernels returned non-finite values')
        _works[key] = True
    except Exception as error:
        _works[key] = False
        print(json.dumps(dict(event='dit_steps_not_joined', error=f'{type(error).__name__}: {error}'[:300])), flush=True)
    return _works[key]


def install(transformer):
    """Let the blocks of a loaded model use the joined steps where they can. True when they may."""
    if not asked() or torch.version.hip:        # not measured on an AMD card
        return False
    from . import full_attention
    from .int8_ops import Int8Linear, portable
    blocks = list(transformer.transformer_blocks)
    if portable() or not blocks or not full_attention.used(transformer) or type(blocks[0].attn.to_q) is not Int8Linear:
        return False
    attn, wide = blocks[0].attn, blocks[0].ff.net[0].proj
    if not works(attn.to_q.in_features, attn.heads, attn.head_dim, wide.out_features // 2, 6 * transformer.rope.rope_freq_dim,
                 attn.norm_q.eps, torch.device('cuda')):
        return False
    for block in blocks:
        block._freevideo_joined = block.attn._freevideo_joined = block.ff._freevideo_joined = True
    return True
