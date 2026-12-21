# SPDX-License-Identifier: Apache-2.0
"""NVFP4 weight decode in one GPU pass (Triton), bit for bit the same as ``formats.decode_nvfp4``.

The reference decode builds several temporary tensors per row chunk (codes, a table lookup, the scales) and costs
about 13 ms per encoder layer on a large GPU; this reads the packed bytes and the block scales once and writes the
dense weight, about 1.4 ms. The arithmetic keeps the reference order, which is what makes the results identical:
the FP8 block scale (exact in the compute dtype) times the tensor scale rounded to the compute dtype, rounded once
to the compute dtype; then the code's value times that, rounded once.

Only CUDA devices with BF16 or FP16 compute take it. Without Triton, or when the computer refuses the kernel built
here, or when it fails to build, this process keeps the reference decode (same numbers, slower).
"""
import torch

BLOCK_ROWS = 32
BLOCK_COLUMNS = 256

_kernel = None
_off = False


def usable(device, dtype):
    return not _off and dtype in (torch.bfloat16, torch.float16) and torch.device(device).type == 'cuda' \
        and torch.version.hip is None


def decode(packed, block_scale, tensor_scale, dtype):
    """Dense [N, K] weights of ``dtype``, or None when this process uses the reference decode instead."""
    global _kernel, _off
    if not usable(packed.device, dtype):
        return None
    n, half = packed.shape
    if (half * 2) % 16 or n * half * 2 >= 1 << 31:
        return None     # the reference raises on a partial block; offsets in the kernel are 32-bit
    try:
        if _kernel is None:
            _kernel = _build()
        return _run(packed, block_scale, tensor_scale, dtype)
    except Exception as error:  # noqa: BLE001 - any failure to build or load the kernel: the reference decode
        from ..local_build import record, refusal
        if isinstance(error, torch.cuda.OutOfMemoryError):
            raise
        if refusal(error):
            record(error)
        _off = True
        import logging
        logging.getLogger(__name__).warning('Text encoder: one-pass NVFP4 decode unavailable (%s: %s); using the '
                                            'reference decode', type(error).__name__, str(error).splitlines()[:1])
        return None


def _run(packed, block_scale, tensor_scale, dtype):
    import triton
    n, half = packed.shape
    k = half * 2
    out = torch.empty((n, k), dtype=dtype, device=packed.device)
    scale2 = tensor_scale.reshape(1).to(dtype)        # the tensor scale rounded to the compute dtype, as the reference
    grid = (triton.cdiv(n, BLOCK_ROWS), triton.cdiv(k, BLOCK_COLUMNS))
    _kernel[grid](packed.contiguous(), block_scale.contiguous().reshape(-1), scale2, out, n, k,
                  -(-(k // 16) // 4), BLOCK_N=BLOCK_ROWS, BLOCK_K=BLOCK_COLUMNS, OUT_BF16=dtype == torch.bfloat16)
    return out


def _build():
    from ..local_build import refused
    if refused():
        raise ImportError('modules built on this computer are refused in this process')
    import triton
    import triton.language as tl
    from ..triton_compat import activate
    activate()

    @triton.jit
    def kernel(packed, scales, scale2_ptr, out, n, k, column_tiles,
               BLOCK_N: tl.constexpr, BLOCK_K: tl.constexpr, OUT_BF16: tl.constexpr):
        rows = tl.program_id(0) * BLOCK_N + tl.arange(0, BLOCK_N)
        cols = tl.program_id(1) * BLOCK_K + tl.arange(0, BLOCK_K)
        mask = (rows < n)[:, None] & (cols < k)[None, :]
        byte = tl.load(packed + rows[:, None] * (k // 2) + (cols[None, :] // 2), mask=mask, other=0).to(tl.int32)
        code = tl.where((cols[None, :] % 2) == 0, byte >> 4, byte & 15)   # first element in the high nibble
        # E2M1: sign bit 3, exponent bits 2..1, mantissa bit 0; magnitudes 0, .5, 1, 1.5, 2, 3, 4, 6.
        exponent = (code >> 1) & 3
        mantissa = (code & 1).to(tl.float32)
        magnitude = tl.where(exponent == 0, mantissa * 0.5,
                             (1.0 + mantissa * 0.5) * tl.exp2((exponent - 1).to(tl.float32)))
        # Times -1, not negation: -x compiles to 0 - x, which turns code 8 (-0) into +0.
        value = magnitude * (1.0 - 2.0 * ((code >> 3) & 1).to(tl.float32))
        # cuBLAS block-scale layout (formats.unswizzle_block_scales): 128 x 4 tiles, row-tile major, inside a tile
        # (row % 32, row // 32, column).
        block = cols // 16
        offset = (((rows[:, None] // 128) * column_tiles + (block[None, :] // 4)) * 512
                  + (rows[:, None] % 32) * 16 + ((rows[:, None] // 32) % 4) * 4 + (block[None, :] % 4))
        scale = tl.load(scales + offset, mask=mask, other=0.).to(tl.float32)
        scale2 = tl.load(scale2_ptr).to(tl.float32)
        if OUT_BF16:
            result = (value * (scale * scale2).to(tl.bfloat16).to(tl.float32)).to(tl.bfloat16)
        else:
            result = (value * (scale * scale2).to(tl.float16).to(tl.float32)).to(tl.float16)
        tl.store(out + rows[:, None] * k + cols[None, :], result, mask=mask)
    return kernel
