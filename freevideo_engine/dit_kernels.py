"""Fused int8 kernels for the published model's transformer blocks (CUDA).

Between the int8 products of a block, the separate steps read and write whole BF16 planes: the norm with its modulation, the
gated sum, the rotation to int8 (which reads its input twice), the norm and turn of queries and keys (three passes each) and
the gate of the feed-forward. These kernels do neighbouring steps in one pass over the rows:

  modulated_rows     the norm, the modulation, the rotation and the int8 rows
  added_rows         the gated sum in the branch's place, then the same
  rotate_quantize    int8_ops.rotate_quantize for rows of up to three powers of two: rotates each row once, not twice
  norm_turn          the norm and rotary embedding of queries or keys
  gated_matmul       the int8 product of both feed-forward halves and value * silu(gate)

Values are rounded to BF16 exactly where the separate steps stored BF16, in the same order of operations, so that the results
are theirs bit for bit. One thing is left to the compiler of the separate steps: the order in which it adds up a row for the
norm. The two norms here add as it does with the block sizes it chose on the cards measured (8 neighbours in a thread, 512
threads a row of the stream, 16 threads a head). Where it chooses others, the FP32 sum can differ in its last bit, and one BF16
value in about a hundred thousand by one step.

No row or head count selects another variant: each kernel is compiled once for a model.
"""
import torch
import triton
import triton.language as tl

from .int8_ops import GROUP, _rotate, hadamard16

# The norm holds a row of the stream in two planes of this many values.
HALF = 4096


@triton.jit
def _rotated(x, h16, WIDTH: tl.constexpr, BM: tl.constexpr):
    return tl.reshape(_rotate(tl.reshape(x, (BM * WIDTH // 256, 256)), h16, BM * WIDTH // 256), (BM, WIDTH))


@triton.jit
def _store_int8(Q, x, scale, mask):
    value = tl.extra.cuda.libdevice.rint(tl.fdiv(x, scale[:, None], ieee_rounding=True))
    value = tl.minimum(tl.maximum(value, -127.), 127.)
    tl.store(Q, value.to(tl.int8), mask)


@triton.jit
def _h16(H):
    pair = tl.arange(0, 16)
    return tl.load(H + pair[:, None] * 16 + pair[None, :])


# ---- rows to int8 ------------------------------------------------------------------------------------------------

@triton.jit(do_not_specialize=['M'])
def _rotate_quantize_once(X, Q, S, H, M, K: tl.constexpr, A: tl.constexpr, B: tl.constexpr, C: tl.constexpr, BM: tl.constexpr):
    # A + B + C = K: Triton's planes are powers of two.
    rows = tl.program_id(0).to(tl.int64) * BM + tl.arange(0, BM)
    live = rows < M
    h16 = _h16(H)
    at = rows[:, None] * K + tl.arange(0, A)[None, :]
    a = _rotated(tl.load(X + at, live[:, None], other=0.).to(tl.float32), h16, A, BM)
    largest = tl.max(tl.abs(a), 1)
    if B > 0:
        at_b = rows[:, None] * K + A + tl.arange(0, B)[None, :]
        b = _rotated(tl.load(X + at_b, live[:, None], other=0.).to(tl.float32), h16, B, BM)
        largest = tl.maximum(largest, tl.max(tl.abs(b), 1))
    if C > 0:
        at_c = rows[:, None] * K + A + B + tl.arange(0, C)[None, :]
        c = _rotated(tl.load(X + at_c, live[:, None], other=0.).to(tl.float32), h16, C, BM)
        largest = tl.maximum(largest, tl.max(tl.abs(c), 1))
    scale = tl.maximum(largest, 1e-12) / 127.
    tl.store(S + rows, scale, live)
    _store_int8(Q + at, a, scale, live[:, None])
    if B > 0:
        _store_int8(Q + at_b, b, scale, live[:, None])
    if C > 0:
        _store_int8(Q + at_c, c, scale, live[:, None])


# Values one program holds, and its warps for rows up to 8192 wide and for wider ones (at most 32 values a thread).
ROW_BLOCKS = dict(held=8192, num_warps=8, wide_warps=16)


def _powers(width):
    """`width` as three powers of two of whole groups, the largest first and zeros at the end, or None."""
    parts = [1 << bit for bit in range(width.bit_length() - 1, -1, -1) if width >> bit & 1]
    if width % GROUP or not 1 <= len(parts) <= 3 or parts[0] > 8192:
        return None
    return (*parts, 0, 0)[:3]


def _empty_rows(count, width, device):
    return (torch.empty((count, width), device=device, dtype=torch.int8), torch.empty(count, device=device, dtype=torch.float32))


def rotate_quantize(value):
    """int8_ops.rotate_quantize, bit for bit, reading and rotating each row once. Other widths take that kernel."""
    parts = _powers(value.shape[-1])
    if parts is None:
        from .int8_ops import rotate_quantize as rotate_quantize_twice
        return rotate_quantize_twice(value)
    rows = value.reshape(-1, value.shape[-1]).contiguous()
    m, k = rows.shape
    quantized, scales = _empty_rows(m, k, rows.device)
    if m:
        block = 1 << (max(1, ROW_BLOCKS['held'] // k).bit_length() - 1)
        _rotate_quantize_once[(triton.cdiv(m, block),)](
            rows, quantized, scales, hadamard16(rows.device), m, k, *parts, BM=block,
            num_warps=ROW_BLOCKS['num_warps' if k <= 8192 else 'wide_warps'])
    return quantized, scales


# ---- the norm and its modulation ---------------------------------------------------------------------------------

@triton.jit
def _modulated(x, factor, W, SCALE, SHIFT, mask):
    x = x * factor
    x = x * tl.load(W, mask, other=0.).to(tl.float32)
    x = x * (tl.load(SCALE, mask, other=0.).to(tl.float32) + 1.) + tl.load(SHIFT, mask, other=0.).to(tl.float32)
    return x.to(tl.bfloat16).to(tl.float32)     # the separate rotation reads the norm as BF16


@triton.jit
def _sum_in_place(x, Y, GATE, mask):
    # No other program touches these rows, and each stored value depends on the load of its address.
    total = x + tl.load(GATE, mask, other=0.).to(tl.float32) * tl.load(Y, mask, other=0.).to(tl.float32)
    total = total.to(tl.bfloat16)
    tl.store(Y, total, mask)
    return total.to(tl.float32)


@triton.jit(do_not_specialize=['TG', 'TM'])
def _modulated_rows(X, Y, GATE, W, SCALE, SHIFT, INDEX, Q, S, H, TG, TM, EPS, K: tl.constexpr, ADD: tl.constexpr, HALF: tl.constexpr):
    row = tl.program_id(0).to(tl.int64) + tl.arange(0, 1)      # one row a program, as the separate norm adds it up
    entry = tl.load(INDEX + row).to(tl.int64)
    at = row[:, None] * K + tl.arange(0, HALF)[None, :]
    entry_at = (entry * TM)[:, None] + tl.arange(0, HALF)[None, :]
    gate_at = (entry * TG)[:, None] + tl.arange(0, HALF)[None, :]
    cols = tl.arange(0, HALF)[None, :]
    low = cols < K
    x = tl.load(X + at, low, other=0.).to(tl.float32)
    if ADD:
        x = _sum_in_place(x, Y + at, GATE + gate_at, low)
    squares = tl.where(low, x * x, 0.)
    if K > HALF:
        high = cols + HALF < K
        z = tl.load(X + at + HALF, high, other=0.).to(tl.float32)
        if ADD:
            z = _sum_in_place(z, Y + at + HALF, GATE + gate_at + HALF, high)
        squares = tl.where(high, squares + z * z, squares)
    factor = tl.extra.cuda.libdevice.rsqrt(tl.sum(squares, 1) / K + EPS)[:, None]
    h16 = _h16(H)
    x = _rotated(_modulated(x, factor, W + cols, SCALE + entry_at, SHIFT + entry_at, low), h16, HALF, 1)
    largest = tl.max(tl.abs(x), 1)
    if K > HALF:
        z = _rotated(_modulated(z, factor, W + cols + HALF, SCALE + entry_at + HALF, SHIFT + entry_at + HALF, high), h16, HALF, 1)
        largest = tl.maximum(largest, tl.max(tl.abs(z), 1))
    scale = tl.maximum(largest, 1e-12) / 127.
    tl.store(S + row, scale)
    _store_int8(Q + at, x, scale, low)
    if K > HALF:
        _store_int8(Q + at + HALF, z, scale, high)


NORM_BLOCKS = dict(num_warps=16)


def norm_fits(width):
    return width % GROUP == 0 and GROUP <= width <= 2 * HALF


def _run_norm(rows, branch, gate, weight, scale, shift, indices, eps, add):
    m, k = rows.shape
    if not norm_fits(k) or not rows.is_contiguous() or any(plane.dtype != torch.bfloat16 for plane in (rows, branch)):
        raise ValueError('The fused norm needs contiguous BF16 rows of whole groups, at most %d wide' % (2 * HALF))
    if weight.shape != (k,) or indices.shape != (m,) or indices.dtype != torch.int64 or len({len(t) for t in (gate, scale, shift)}) != 1 \
            or any(t.ndim != 2 or t.shape[1] != k or t.stride(1) != 1 for t in (gate, scale, shift)) or scale.stride(0) != shift.stride(0):
        raise ValueError('The norm, the modulation tables or their rows do not fit the stream')
    quantized, scales = _empty_rows(m, k, rows.device)
    if m:
        _modulated_rows[(m,)](rows, branch, gate, weight.contiguous(), scale, shift, indices.contiguous(), quantized, scales,
                              hadamard16(rows.device), gate.stride(0), scale.stride(0), float(eps), k, add, HALF, **NORM_BLOCKS)
    return quantized, scales


def modulated_rows(x, weight, scale, shift, indices, eps=1e-5):
    """BF16 [M, K] -> (int8 [M, K], FP32 [M] row scales) of rms_norm(x) * weight * (1 + scale[i]) + shift[i].

    `scale` and `shift` are tables of [entries, K], `indices` names every row's entry."""
    return _run_norm(x, x, scale, weight, scale, shift, indices, eps, False)


def added_rows(x, branch, gate, weight, scale, shift, indices, eps=1e-5):
    """branch = x + gate[i] * branch in the branch's own memory, then modulated_rows(branch, ...), in one pass. x is only read."""
    if branch.shape != x.shape or not branch.is_contiguous():
        raise ValueError("The stream and the layer's output differ in shape")
    result = _run_norm(x, branch, gate, weight, scale, shift, indices, eps, True)
    torch.autograd.graph.increment_version(branch)      # PyTorch does not see a kernel's writes; Int8Linear's memo asks it
    return result


# ---- queries and keys --------------------------------------------------------------------------------------------

@triton.jit(do_not_specialize=['M', 'HEADS'])
def _norm_turn(X, W, COS, SIN, O, M, HEADS, EPS, D: tl.constexpr, R: tl.constexpr, BM: tl.constexpr):
    unit = tl.program_id(0).to(tl.int64) * BM + tl.arange(0, BM)        # one head of one token
    live = (unit < M)[:, None]
    token = unit // HEADS
    c = tl.arange(0, D)[None, :]
    at = unit[:, None] * D + c
    x = tl.load(X + at, live, other=0.).to(tl.float32)
    factor = tl.extra.cuda.libdevice.rsqrt(tl.sum(x * x, 1) / D + EPS)
    x = x * factor[:, None]
    x = x * tl.load(W + c).to(tl.float32)
    turned = c < R
    partner = tl.where(c < R // 2, c + R // 2, tl.where(turned, c - R // 2, c))
    other = tl.gather(x, tl.broadcast_to(partner, (BM, D)), 1)
    # The separate steps store the partner as BF16, and nothing else before the end.
    other = tl.where(c < R // 2, -other, other).to(tl.bfloat16).to(tl.float32)
    cos = tl.load(COS + token[:, None] * R + c, live & turned, other=1.).to(tl.float32)
    sin = tl.load(SIN + token[:, None] * R + c, live & turned, other=0.).to(tl.float32)
    tl.store(O + at, tl.where(turned, x * cos + other * sin, x).to(tl.bfloat16), live)


TURN_BLOCKS = dict(BM=32, num_warps=4)


def norm_turn(value, weight, eps, cos, sin):
    """BF16 [tokens, heads, channels] -> the same shape: the RMS norm of every head, its first R channels turned by cos and sin
    [tokens, R], channel i with i + R / 2."""
    tokens, heads, d = value.shape
    r = cos.shape[-1]
    if value.dtype != torch.bfloat16 or d & (d - 1) or weight.shape != (d,):
        raise ValueError('The fused rotary step needs BF16 heads of a power of two of channels, with one weight each')
    if cos.shape != (tokens, r) or sin.shape != cos.shape or r % 2 or r > d:
        raise ValueError('The rotary embedding does not fit the tokens or the channels of a head')
    output = torch.empty(value.shape, device=value.device, dtype=value.dtype)
    if tokens * heads:
        _norm_turn[(triton.cdiv(tokens * heads, TURN_BLOCKS['BM']),)](
            value.contiguous(), weight.contiguous(), cos.contiguous(), sin.contiguous(), output, tokens * heads, heads,
            float(eps), d, r, **TURN_BLOCKS)
    return output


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
    # The separate gate reads both halves as BF16.
    value = value.to(tl.bfloat16).to(tl.float32)
    gate = gate.to(tl.bfloat16).to(tl.float32)
    out = value * (gate / (tl.extra.cuda.libdevice.exp(-gate) + 1.))
    tl.store(O + rows[:, None] * N + cols[None, :], out.to(tl.bfloat16), live[:, None] & used[None, :])


GATED_BLOCKS = dict(BM=128, BN=64, BK=128, GROUP_M=8, num_warps=8, num_stages=3)


def gated_matmul(quantized, weight, weight_scale, bias=None):
    """(int8 [M, K], FP32 [M]) x int8 [2 N, K] rows with FP32 [2 N] scales -> BF16 value * silu(gate) [M, N].

    The first N rows of the weight give the value, the others the gate."""
    values, scales = quantized
    n, k = weight.shape
    weight_scale = weight_scale.reshape(-1)
    if values.ndim != 2 or values.shape[1] != k or k % 128 or n % 2:
        raise ValueError('Int8 widths differ or are not multiples of 128, or the value rows and gate rows are not as many')
    if len(scales) != len(values) or len(weight_scale) != n or (bias is not None and bias.shape != (n,)):
        raise ValueError('Every int8 row needs one scale, every output one bias')
    m, n = len(values), n // 2
    output = torch.empty((m, n), device=values.device, dtype=torch.bfloat16)
    if m:
        grid = (triton.cdiv(m, GATED_BLOCKS['BM']) * triton.cdiv(n, GATED_BLOCKS['BN']),)
        _gated_matmul[grid](values.contiguous(), weight.contiguous(), scales, weight_scale,
                            bias if bias is not None else weight_scale, output, m, n, k, bias is not None, **GATED_BLOCKS)
    return output
