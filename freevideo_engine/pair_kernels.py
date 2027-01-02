"""The norm and rotary embedding of queries or keys in one pass, for models whose embedding turns neighbouring channels (CUDA).

dit_kernels.norm_turn does this for a model that turns channel i with i + R / 2. It is in another file because a compiled kernel
is known by its text and its line: nothing compiled before is compiled again for this one.

Everything is FP32 from the load to the store. No row or head count selects another variant."""
import torch
import triton
import triton.language as tl


@triton.jit(do_not_specialize=['M', 'HEADS'])
def _norm_turn_pairs(X, W, F, COS, SIN, O, M, HEADS, EPS, D: tl.constexpr, ROW: tl.constexpr, BM: tl.constexpr):
    unit = tl.program_id(0).to(tl.int64) * BM + tl.arange(0, BM)        # one head of one token
    live = unit < M
    token = unit // HEADS
    c = tl.arange(0, D)[None, :]
    at = unit[:, None] * D + c
    x = tl.load(X + at, live[:, None], other=0.).to(tl.float32)
    if ROW:             # the norm is that of all heads of the token together, with a weight for each of their channels
        factor = tl.load(F + token, live, other=0.)
        weight = tl.load(W + (unit % HEADS)[:, None] * D + c, live[:, None], other=0.).to(tl.float32)
    else:
        factor = tl.extra.cuda.libdevice.rsqrt(tl.sum(x * x, 1) / D + EPS)
        weight = tl.load(W + c).to(tl.float32)
    x = x * factor[:, None]
    x = x * weight
    even = c % 2 == 0
    other = tl.gather(x, tl.broadcast_to(tl.where(even, c + 1, c - 1), (BM, D)), 1)
    other = tl.where(even, -other, other)
    turn = token[:, None] * (D // 2) + c // 2
    cos = tl.load(COS + turn, live[:, None], other=1.).to(tl.float32)
    sin = tl.load(SIN + turn, live[:, None], other=0.).to(tl.float32)
    tl.store(O + at, (x * cos + other * sin).to(tl.bfloat16), live[:, None])


PAIR_BLOCKS = dict(BM=32, num_warps=4)


def norm_turn_pairs(value, weight, factor, eps, cos, sin):
    """BF16 [tokens, heads, channels] -> the same shape: the RMS norm, then channels 2 i and 2 i + 1 turned by cos and sin [tokens, channels / 2].
    `weight` [channels] and no `factor`: the norm of each head. `weight` [heads * channels] with `factor` [tokens]: that of them all, which is
    what every value of the token is multiplied by."""
    tokens, heads, d = value.shape
    row = factor is not None
    if value.dtype != torch.bfloat16 or d < 2 or d & (d - 1) or weight.shape != ((heads * d,) if row else (d,)) or row and factor.shape != (tokens,):
        raise ValueError('The fused rotary step needs BF16 heads of a power of two of channels, and the weight and factor of its norm')
    if cos.shape != (tokens, d // 2) or sin.shape != cos.shape:
        raise ValueError('The rotary embedding does not fit the tokens or the channels of a head')
    output = torch.empty(value.shape, device=value.device, dtype=value.dtype)
    if tokens * heads:
        _norm_turn_pairs[(triton.cdiv(tokens * heads, PAIR_BLOCKS['BM']),)](
            value.contiguous(), weight.contiguous(), factor.contiguous() if row else weight, cos.contiguous(), sin.contiguous(), output,
            tokens * heads, heads, float(eps), d, row, **PAIR_BLOCKS)
    return output
