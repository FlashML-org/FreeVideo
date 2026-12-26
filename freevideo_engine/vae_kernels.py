"""Fused int8 kernels for the video decoder's transformer blocks (CUDA), with the same arithmetic in PyTorch.

A decoder block with ConvRot int8 matrices spends a third of its time between the matrices: the gate of the
feed-forward layer, the residual sums, the norms and the conversion to int8 each read and write whole FP16 planes.
These kernels do neighbouring steps in one pass over the rows:

  gated_matmul       the int8 product of both feed-forward halves and value * silu(gate)
  add_norm_quantize  the residual sum (in place), the next layer's RMS norm, the rotation and the int8 rows
  norm_quantize      the same without a sum, for the first layer
  rotate_quantize    int8_ops.rotate_quantize for wide rows: rotates each row once, not twice
  norm_turn          the RMS norm and rotary embedding of queries and keys, and [tile, head, token, channel] order

Values pass through FP16 where the separate steps stored FP16 (each name's docstring says where), so the results are
those of the separate steps. The int8 conventions (H256 = H16 (x) H16, a row's largest value / 127) are int8_ops's.

Block sizes are fixed, and the row count never selects another variant: each kernel is compiled once for a decoder.
They stay below the 99 KB of shared memory that a block may use on compute capability 8.6, 8.9 and 12.x.
"""
import torch
import triton
import triton.language as tl

from . import int8_torch
from .int8_ops import GROUP, _rotate, hadamard16, portable
from .int8_ops import rotate_quantize as rotate_quantize_twice

# The widest row one program holds in registers.
WIDEST = 8192


# ---- gated product -----------------------------------------------------------------------------------------------

@triton.jit(do_not_specialize=['M'])
def _gated_matmul(A, W, SA, SW, B, O, M, N, K: tl.constexpr, HAS_BIAS: tl.constexpr,
                  BM: tl.constexpr, BN: tl.constexpr, BK: tl.constexpr, GROUP_M: tl.constexpr):
    pid = tl.program_id(0)
    blocks_m, blocks_n = tl.cdiv(M, BM), tl.cdiv(N, BN)
    per_group = GROUP_M * blocks_n
    first_m = (pid // per_group) * GROUP_M
    size_m = tl.minimum(blocks_m - first_m, GROUP_M)
    pid_m = first_m + (pid % per_group) % size_m
    pid_n = (pid % per_group) // size_m
    rows = pid_m.to(tl.int64) * BM + tl.arange(0, BM)
    cols = pid_n.to(tl.int64) * BN + tl.arange(0, BN)
    inner = tl.arange(0, BK)
    live, used = rows < M, cols < N
    a_ptrs = A + rows[:, None] * K + inner[None, :]
    value_ptrs = W + cols[None, :] * K + inner[:, None]
    gate_ptrs = W + (cols + N)[None, :] * K + inner[:, None]
    value_acc = tl.zeros((BM, BN), dtype=tl.int32)
    gate_acc = tl.zeros((BM, BN), dtype=tl.int32)
    for _ in range(K // BK):
        a = tl.load(a_ptrs, live[:, None], other=0)
        value_acc = tl.dot(a, tl.load(value_ptrs, used[None, :], other=0), value_acc, out_dtype=tl.int32)
        gate_acc = tl.dot(a, tl.load(gate_ptrs, used[None, :], other=0), gate_acc, out_dtype=tl.int32)
        a_ptrs += BK
        value_ptrs += BK
        gate_ptrs += BK
    sa = tl.load(SA + rows, live, other=0.)[:, None]
    value = value_acc.to(tl.float32) * sa * tl.load(SW + cols, used, other=0.)[None, :]
    gate = gate_acc.to(tl.float32) * sa * tl.load(SW + cols + N, used, other=0.)[None, :]
    if HAS_BIAS:
        value += tl.load(B + cols, used, other=0.).to(tl.float32)[None, :]
        gate += tl.load(B + cols + N, used, other=0.).to(tl.float32)[None, :]
    # The separate gate read both halves as FP16.
    value = value.to(tl.float16).to(tl.float32)
    gate = gate.to(tl.float16).to(tl.float32)
    out = value * (gate / (tl.extra.cuda.libdevice.exp(-gate) + 1.))
    tl.store(O + rows[:, None] * N + cols[None, :], out.to(tl.float16), live[:, None] & used[None, :])


GATED_BLOCKS = dict(BM=128, BN=64, BK=128, GROUP_M=8, num_warps=8, num_stages=3)


def _product_operands(quantized, weight, weight_scale, bias):
    values, scales = quantized
    n, k = weight.shape
    if values.ndim != 2 or values.shape[1] != k or k % 128:
        raise ValueError('Int8 projection widths differ or are not multiples of 128')
    if n % 2:
        raise ValueError('A gated product needs the value rows and as many gate rows')
    weight_scale = weight_scale.reshape(-1)
    if len(scales) != len(values) or len(weight_scale) != n or (bias is not None and bias.shape != (n,)):
        raise ValueError('Every int8 row needs one scale, every output one bias')
    return values, scales, weight_scale


def gated_matmul(quantized, weight, weight_scale, bias=None):
    """(int8 [M, K], FP32 [M]) x int8 [2 N, K] rows with FP32 [2 N] scales -> FP16 value * silu(gate) [M, N].

    The first N rows of the weight give the value, the others the gate. Both products are exact in int32 and rounded
    to FP16 as int8_ops.matmul returns them; the gate is computed in FP32 and rounded once."""
    if portable():
        return gated_matmul_torch(quantized, weight, weight_scale, bias)
    values, scales, weight_scale = _product_operands(quantized, weight, weight_scale, bias)
    m, n, k = len(values), len(weight) // 2, weight.shape[1]
    output = torch.empty((m, n), device=values.device, dtype=torch.float16)
    if m:
        grid = (triton.cdiv(m, GATED_BLOCKS['BM']) * triton.cdiv(n, GATED_BLOCKS['BN']),)
        _gated_matmul[grid](values.contiguous(), weight.contiguous(), scales, weight_scale,
                            bias if bias is not None else weight_scale, output, m, n, k, bias is not None, **GATED_BLOCKS)
    return output


def gated_matmul_torch(quantized, weight, weight_scale, bias=None):
    values, scales, weight_scale = _product_operands(quantized, weight, weight_scale, bias)
    output = torch.empty((len(values), len(weight) // 2), device=values.device, dtype=torch.float16)
    for part in _parts(len(values)):
        both = int8_torch.matmul((values[part], scales[part]), weight, weight_scale, bias, torch.float16)
        value, gate = both.float().chunk(2, dim=1)
        output[part].copy_(value * (gate / (torch.exp(-gate) + 1.)))
    return output


# ---- rows to int8 ------------------------------------------------------------------------------------------------

@triton.jit
def _store_rows(x, Q, S, H, rows, live, K: tl.constexpr, BM: tl.constexpr):
    # Rotates whole rows held in registers, so the largest value and the quotients come from one rotation.
    pair = tl.arange(0, 16)
    h16 = tl.load(H + pair[:, None] * 16 + pair[None, :])
    x = tl.reshape(_rotate(tl.reshape(x, (BM * K // 256, 256)), h16, BM * K // 256), (BM, K))
    # The card's maximum passes over a NaN. The sum does not: its row's scale becomes NaN too, and so do the pixels, which the
    # decode then finds; a finite row gets a zero added.
    scale = tl.maximum(tl.max(tl.abs(x), 1), 1e-12) / 127. + tl.sum(x, 1) * 0.
    tl.store(S + rows, scale, live)
    value = tl.extra.cuda.libdevice.rint(tl.fdiv(x, scale[:, None], ieee_rounding=True))
    value = tl.minimum(tl.maximum(value, -127.), 127.)
    tl.store(Q + rows[:, None] * K + tl.arange(0, K)[None, :], value.to(tl.int8), live[:, None])


@triton.jit(do_not_specialize=['M'])
def _rotate_quantize_once(X, Q, S, H, M, K: tl.constexpr, BM: tl.constexpr):
    rows = tl.program_id(0).to(tl.int64) * BM + tl.arange(0, BM)
    live = rows < M
    x = tl.load(X + rows[:, None] * K + tl.arange(0, K)[None, :], live[:, None], other=0.).to(tl.float32)
    _store_rows(x, Q, S, H, rows, live, K, BM)


@triton.jit(do_not_specialize=['M'])
def _norm_quantize(X, Y, SCALE, W, Q, S, H, M, EPS, K: tl.constexpr, ADD: tl.constexpr, BM: tl.constexpr):
    rows = tl.program_id(0).to(tl.int64) * BM + tl.arange(0, BM)
    cols = tl.arange(0, K)
    live = rows < M
    at = rows[:, None] * K + cols[None, :]
    x = tl.load(X + at, live[:, None], other=0.).to(tl.float32)
    if ADD:
        # In place: no other program touches these rows, and each stored value depends on the load of its address.
        y = tl.load(Y + at, live[:, None], other=0.).to(tl.float32)
        total = (x + y * tl.load(SCALE + cols)[None, :]).to(X.dtype.element_ty)
        tl.store(X + at, total, live[:, None])
        x = total.to(tl.float32)
    factor = tl.extra.cuda.libdevice.rsqrt(tl.sum(x * x, 1) / K + EPS)
    # The separate rotation read the norm as FP16.
    x = (x * factor[:, None] * tl.load(W + cols)[None, :]).to(tl.float16).to(tl.float32)
    _store_rows(x, Q, S, H, rows, live, K, BM)


# Values of the rows one program holds: 32 a thread to rotate, 16 beside a residual and a norm. Two such programs fit
# the registers of a multiprocessor; twice the values a thread would leave one, waiting for memory alone.
ROW_BLOCKS = dict(held=8192, num_warps=8)
NORM_BLOCKS = dict(held=4096, num_warps=8)


def _row_launch(blocks, rows):
    m, k = rows.shape
    block = max(1, blocks['held'] // k)
    return (triton.cdiv(m, block),), dict(BM=block, num_warps=blocks['num_warps'])


def _held(channels):
    """Whether one program can hold a row (Triton's planes are powers of two)."""
    return GROUP <= channels <= WIDEST and channels & (channels - 1) == 0


def _empty_rows(rows):
    return (torch.empty(rows.shape, device=rows.device, dtype=torch.int8),
            torch.empty(len(rows), device=rows.device, dtype=torch.float32))


def rotate_quantize(value):
    """int8_ops.rotate_quantize, bit for bit, reading and rotating each row once.

    Rows wider than a program can hold, or not a power of two, take that kernel."""
    if portable():
        return int8_torch.rotate_quantize(value)
    if not _held(value.shape[-1]):
        return rotate_quantize_twice(value)
    rows = value.reshape(-1, value.shape[-1]).contiguous()
    m, k = rows.shape
    quantized, scales = _empty_rows(rows)
    if m:
        grid, options = _row_launch(ROW_BLOCKS, rows)
        _rotate_quantize_once[grid](rows, quantized, scales, hadamard16(rows.device), m, k, **options)
    return quantized, scales


def _norm_operands(x, weight):
    k = x.shape[-1]
    if not _held(k):
        raise ValueError('The fused norm needs a power of two of channels, 256 to 8192')
    if weight.shape != (k,):
        raise ValueError('The norm needs one weight for every channel')
    return x.reshape(-1, k), weight.float().contiguous()


def _residual_operands(x, y, scale):
    if x.dtype not in (torch.float32, torch.float16) or not x.is_contiguous():
        raise ValueError('The residual is a contiguous FP32 or FP16 plane, changed in place')
    if y.numel() != x.numel() or y.shape[-1] != x.shape[-1] or scale.shape != (x.shape[-1],):
        raise ValueError("The residual, the layer's output and the scale differ in shape")
    return y.reshape(-1, y.shape[-1]).contiguous(), scale.float().contiguous()


def _run_norm(rows, y, scale, weight, eps, add):
    m, k = rows.shape
    quantized, scales = _empty_rows(rows)
    if m:
        grid, options = _row_launch(NORM_BLOCKS, rows)
        _norm_quantize[grid](rows, y, scale, weight, quantized, scales, hadamard16(rows.device), m, float(eps), k, add,
                             **options)
    return quantized, scales


def norm_quantize(x, weight, eps=1e-5):
    """[..., K] FP32/FP16 -> (int8 [M, K], FP32 [M] row scales) of x * rsqrt(mean(x^2) + eps) * weight.

    The norm is computed in FP32 and rounded to FP16 before the rotation, as when it is stored in between."""
    if portable():
        return norm_quantize_torch(x, weight, eps)
    rows, weight = _norm_operands(x, weight)
    return _run_norm(rows.contiguous(), weight, weight, weight, eps, False)


def add_norm_quantize(x, y, scale, weight, eps=1e-5):
    """x += y * scale in place, then norm_quantize(x, weight, eps), in one pass.

    The sum is computed in FP32 with one rounding and stored in the residual's own dtype; the norm reads what was
    stored. A FP16 residual therefore differs from a FP32 one by the rounding of every sum."""
    if portable():
        return add_norm_quantize_torch(x, y, scale, weight, eps)
    y, scale = _residual_operands(x, y, scale)
    rows, weight = _norm_operands(x, weight)
    result = _run_norm(rows, y, scale, weight, eps, True)
    torch.autograd.graph.increment_version(x)   # PyTorch does not see a kernel's writes; Int8Linear's memo asks it
    return result


def _parts(count):
    return [slice(start, min(start + int8_torch.ROWS, count)) for start in range(0, count, int8_torch.ROWS)]


def norm_quantize_torch(x, weight, eps=1e-5):
    rows, weight = _norm_operands(x, weight)
    quantized, scales = _empty_rows(rows)
    for part in _parts(len(rows)):
        full = rows[part].float()
        full = (full * torch.rsqrt(full.square().mean(-1, keepdim=True) + eps) * weight).half()
        quantized[part], scales[part] = int8_torch.rotate_quantize(full)
    return quantized, scales


def add_norm_quantize_torch(x, y, scale, weight, eps=1e-5):
    y, scale = _residual_operands(x, y, scale)
    rows, _ = _norm_operands(x, weight)
    for part in _parts(len(rows)):
        rows[part] = (rows[part].float() + y[part].float() * scale).to(x.dtype)
    return norm_quantize_torch(x, weight, eps)


# ---- queries, keys and values ------------------------------------------------------------------------------------

@triton.jit
def _turn(x, partner, cos, sin, turned, EPS, D: tl.constexpr):
    x = x.to(tl.float32)
    x = x * tl.extra.cuda.libdevice.rsqrt(tl.sum(x * x, 1) / D + EPS)[:, None]
    other = tl.gather(x, partner, 1)
    other = tl.where(tl.arange(0, D)[None, :] < partner, -other, other)   # the first half meets the second, negated
    return tl.where(turned, x * cos + other * sin, x).to(tl.float16)


@triton.jit(do_not_specialize=['L'])
def _norm_turn(QKV, COS, SIN, Q, K, V, L, EPS, HEADS: tl.constexpr, D: tl.constexpr, R: tl.constexpr,
               VALUE: tl.constexpr, BT: tl.constexpr, BH: tl.constexpr):
    tile = tl.program_id(0).to(tl.int64)
    row = tl.arange(0, BT * BH)
    token = tl.program_id(1).to(tl.int64) * BT + row // BH
    head = tl.program_id(2).to(tl.int64) * BH + row % BH
    live = (token < L)[:, None]
    c = tl.arange(0, D)[None, :]
    source = QKV + (((tile * L + token) * 3 * HEADS + head) * D)[:, None] + c
    target = (((tile * HEADS + head) * L + token) * D)[:, None] + c
    turned = c < R
    partner = tl.where(c < R // 2, c + R // 2, tl.where(turned, c - R // 2, c))
    partner = tl.broadcast_to(partner, (BT * BH, D))
    cos = tl.load(COS + (token * R)[:, None] + c, live & turned, other=1.).to(tl.float32)
    sin = tl.load(SIN + (token * R)[:, None] + c, live & turned, other=0.).to(tl.float32)
    q = _turn(tl.load(source, live, other=0.), partner, cos, sin, turned, EPS, D)
    tl.store(Q + target, q, live)
    k = _turn(tl.load(source + HEADS * D, live, other=0.), partner, cos, sin, turned, EPS, D)
    tl.store(K + target, k, live)
    if VALUE:
        tl.store(V + target, tl.load(source + 2 * HEADS * D, live, other=0.), live)


TURN_BLOCKS = dict(BT=8, BH=4, num_warps=4)


def _turn_operands(qkv, cos, sin, heads):
    width = qkv.shape[-1]
    if qkv.dtype != torch.float16 or heads < 1 or width % (3 * heads):
        raise ValueError('Queries, keys and values are one FP16 plane of 3 x heads x channels')
    channels, turned = width // (3 * heads), cos.shape[-1]
    if cos.numel() != sin.numel() or sin.shape[-1] != turned or turned % 2 or turned > channels:
        raise ValueError('The rotary embedding does not fit the channels of a head')
    qkv, cos, sin = qkv.reshape(-1, width), cos.reshape(-1, turned), sin.reshape(-1, turned)
    if not len(cos) or len(qkv) % len(cos):
        raise ValueError('The rows are not whole tiles of the rotary embedding')
    return qkv, cos.to(torch.float16), sin.to(torch.float16), channels


def norm_turn(qkv, cos, sin, heads, eps=1e-5, copy_value=True):
    """FP16 [tiles x tokens, 3 x heads x channels] -> FP16 q, k, v [tiles, heads, tokens, channels].

    cos and sin are one tile's, [..., tokens, R]: the first R channels of a head turn, channel i with i + R / 2.
    Norm and turn are computed in FP32 and rounded to FP16 once, at the end. copy_value=False returns v as a view of
    qkv in the same order of axes (not contiguous), without a copy."""
    if portable():
        return norm_turn_torch(qkv, cos, sin, heads, eps)
    qkv, cos, sin, d = _turn_operands(qkv, cos, sin, heads)
    if d & (d - 1) or heads % TURN_BLOCKS['BH']:
        raise ValueError('The fused rotary step needs a power of two of channels a head, and heads in fours')
    tokens = len(cos)
    tiles = len(qkv) // tokens
    q, k = (torch.empty((tiles, heads, tokens, d), device=qkv.device, dtype=torch.float16) for _ in range(2))
    v = torch.empty_like(q) if copy_value else qkv.view(tiles, tokens, 3, heads, d)[:, :, 2].transpose(1, 2)
    if tiles:
        grid = (tiles, triton.cdiv(tokens, TURN_BLOCKS['BT']), heads // TURN_BLOCKS['BH'])
        _norm_turn[grid](qkv.contiguous(), cos.contiguous(), sin.contiguous(), q, k, v, tokens, float(eps),
                         heads, d, cos.shape[-1], copy_value, **TURN_BLOCKS)
    return q, k, v


def norm_turn_torch(qkv, cos, sin, heads, eps=1e-5):
    qkv, cos, sin, d = _turn_operands(qkv, cos, sin, heads)
    q, k, v = qkv.view(-1, len(cos), 3, heads, d).permute(2, 0, 3, 1, 4)
    r = cos.shape[-1]
    done = []
    for one in (q, k):
        one = one.float()
        one = one * torch.rsqrt(one.square().mean(-1, keepdim=True) + eps)
        first, second = one[..., :r].chunk(2, dim=-1)
        turned = one[..., :r] * cos.float() + torch.cat([-second, first], dim=-1) * sin.float()
        done.append(torch.cat([turned, one[..., r:]], dim=-1).half())
    return (*done, v.contiguous())
