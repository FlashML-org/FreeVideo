"""ConvRot int8 projections in PyTorch alone, for a computer that refuses modules built on it (#1373).

Windows Smart App Control and other application control policies refuse the unsigned extension modules Triton builds
on the computer (cuda_utils and every kernel's launcher), so int8_ops cannot run there. This is the same arithmetic
with kernels that ship inside PyTorch: the group-256 rotation is one FP32 product with H16 (x) H16 (the kernel's
H16 X H16 over each 16 x 16 group, both factors symmetric), each row is scaled by its largest value / 127 and rounded
half to even, and the int8 product is cuBLAS's (torch._int_mm, exact in int32); the epilogue applies both scales.

Measured against int8_ops on an RTX PRO 6000: the scales agree to 1e-7, fewer than one int8 value in a million
differs by one, and outputs differ by at most one BF16 unit in the last place (the kernel's epilogue fuses its
multiply-adds). It is slower: about 1.4 to 3.4 times a projection, in the rotation and the epilogue.
"""
import torch

from .int8_ops import GROUP, hadamard16

_H256 = {}
# Rows of one int32 product at a time: bounds the int32 and FP32 epilogue planes (4096 x 13824 is 216 MiB each).
ROWS = 4096
# torch._int_mm wants more than 16 rows. It runs on cuBLAS int8 GEMM, compute capability 7.5 and later; FreeVideo's CUDA
# route admits 8.0 and later (cuda_compatibility minimum_capability), so every card that reaches here has it.
MIN_ROWS = 17


def h256(device):
    key = str(device)
    if key not in _H256:
        h16 = hadamard16(device)
        _H256[key] = torch.kron(h16, h16).contiguous()
    return _H256[key]


def rotate_quantize(value):
    """[..., K] BF16/FP16 -> (int8 [M, K], FP32 [M] row scales) after the ConvRot rotation, as int8_ops.

    ROWS rows at a time, so the FP32 rotation plane stays ROWS x K (4096 x 13824 is 216 MiB) whatever M is."""
    rows = value.reshape(-1, value.shape[-1])
    m, k = rows.shape
    if k % GROUP:
        raise ValueError('ConvRot activations need a multiple of 256 channels')
    quantized = torch.empty((m, k), device=rows.device, dtype=torch.int8)
    scales = torch.empty((m,), device=rows.device, dtype=torch.float32)
    h = h256(rows.device)
    tf32 = torch.backends.cuda.matmul.allow_tf32
    torch.backends.cuda.matmul.allow_tf32 = False   # the kernel's dots are IEEE FP32
    try:
        for start in range(0, m, ROWS):
            count = min(ROWS, m - start)
            part = rows[start:start + count]
            rotated = torch.matmul(part.reshape(count * (k // GROUP), GROUP).float(), h).reshape(count, k)
            part_scales = rotated.abs().amax(1).clamp_(min=1e-12).div_(127.)
            quantized[start:start + count].copy_(rotated.div_(part_scales[:, None]).round_().clamp_(-127, 127))
            scales[start:start + count] = part_scales
    finally:
        torch.backends.cuda.matmul.allow_tf32 = tf32
    return quantized, scales


def matmul(quantized, weight, weight_scale, bias=None, out_dtype=torch.bfloat16):
    """(int8 [M, K], FP32 [M]) x int8 [N, K] rows with FP32 [N] scales -> out_dtype [M, N], as int8_ops."""
    values, scales = quantized
    m, k = values.shape
    n, weight_k = weight.shape
    if k != weight_k or k % 128:
        raise ValueError('Int8 projection widths differ or are not multiples of 128')
    weight_scale = weight_scale.reshape(-1)
    output = torch.empty((m, n), device=values.device, dtype=out_dtype)
    columns = weight.t()   # [K, N] column-major: what cuBLAS takes without a copy
    for start in range(0, m, ROWS):
        count = min(ROWS, m - start)
        rows = values[start:start + count]
        if count < MIN_ROWS:
            rows = torch.cat([rows, rows.new_zeros((MIN_ROWS - count, k))])
        plane = torch._int_mm(rows, columns)[:count].float()
        plane.mul_(scales[start:start + count, None]).mul_(weight_scale)
        if bias is not None:
            plane.add_(bias)
        output[start:start + count].copy_(plane)
    return output
