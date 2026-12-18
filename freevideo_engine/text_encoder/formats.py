# SPDX-License-Identifier: Apache-2.0
"""Decoders for the weight storage formats of the text encoder checkpoint (reference implementations).

Written from the public format descriptions, not from any other implementation:

* NVFP4 (NVIDIA Blackwell 4-bit float): every weight is a 4-bit E2M1 code (1 sign, 2 exponent, 1 mantissa
  bit, values 0, 0.5, 1, 1.5, 2, 3, 4, 6 and their negatives); two codes per byte, the first (even-index)
  element in the high nibble. Each block of 16 consecutive elements along the input dimension shares one
  FP8 E4M3 scale, and one FP32 scale covers the whole tensor: w = e2m1 * block_scale * tensor_scale.
  The block scales are stored in the cuBLAS block-scaling-factor layout (NVIDIA cuBLAS documentation,
  "Block Scaling Factors Layout"): the scale matrix [rows, columns / 16] is cut into tiles of 128 rows by
  4 columns, tiles run row-block major, and inside a tile the 512 bytes are ordered (row % 32, row // 32,
  column).
* INT8 rows: signed 8-bit weights with one FP32 scale per row (used for the token embedding).

The file stores the same layouts the checkpoint's own header describes. Speed is not the aim here: the
decode is plain torch, chunked by rows so its temporary tensors stay small. The arithmetic runs in the compute
dtype in a fixed order, the one the checkpoint's existing decode produces bit for bit (measured on the shipped
file: the other orders differ in about one element of six by one rounding step): the block scale times the tensor
scale is rounded to the compute dtype first, and the code is multiplied by that. A fused kernel can replace
this without changing results as long as it keeps the order.
"""
import torch

E2M1_VALUES = (0.0, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0, -0.0, -0.5, -1.0, -1.5, -2.0, -3.0, -4.0, -6.0)
BLOCK = 16
_ROW_CHUNK_ELEMENTS = 1 << 25      # about 33.5M decoded elements (134 MB of FP32) per step

_tables = {}


def _table(device):
    key = str(device)
    if key not in _tables:
        _tables[key] = torch.tensor(E2M1_VALUES, dtype=torch.float32, device=device)
    return _tables[key]


def unswizzle_block_scales(blocked, rows, columns):
    """Block scales from the cuBLAS tiled layout back to [rows, columns] (both padded up to 128 and 4).

    ``blocked`` holds rows_pad * columns_pad scale elements (any shape); the result is the row-major scale
    matrix cropped to [rows, columns]."""
    row_tiles = -(-rows // 128)
    column_tiles = -(-columns // 4)
    flat = blocked.reshape(row_tiles, column_tiles, 32, 4, 4)         # tile, tile, row % 32, row // 32, column
    matrix = flat.permute(0, 3, 2, 1, 4).reshape(row_tiles * 128, column_tiles * 4)
    return matrix[:rows, :columns]


def to_blocked(matrix):
    """Block scales [rows, columns] into the cuBLAS tiled layout, a flat tensor (the inverse of ``unswizzle_block_scales``).

    Rows are padded with zeros up to a multiple of 128 and columns up to a multiple of 4. Written from the same
    layout description as above (NVIDIA cuBLAS documentation, "Block Scaling Factors Layout"); the checkpoints
    already hold their scales this way, so only tests and tools that build a weight need it."""
    rows, columns = matrix.shape
    row_tiles, column_tiles = -(-rows // 128), -(-columns // 4)
    padded = matrix.new_zeros((row_tiles * 128, column_tiles * 4))
    padded[:rows, :columns] = matrix
    tiles = padded.reshape(row_tiles, 4, 32, column_tiles, 4)         # tile, row // 32, row % 32, tile, column
    return tiles.permute(0, 3, 2, 1, 4).reshape(-1)


def decode_nvfp4(packed, block_scale, tensor_scale, dtype, rows=None):
    """Decode packed NVFP4 weights [N, K/2] into a dense [N, K] tensor of ``dtype`` on the packed tensor's device.

    ``rows`` limits the decode to the first output rows (used by tests)."""
    n, half = packed.shape
    k = half * 2
    if k % BLOCK:
        raise ValueError('NVFP4 input dimension must be a multiple of 16')
    n = n if rows is None else rows
    scales = unswizzle_block_scales(block_scale, packed.shape[0], k // BLOCK)[:n]
    scale2 = tensor_scale.reshape(()).to(dtype)
    table = _table(packed.device).to(dtype)
    out = torch.empty((n, k), dtype=dtype, device=packed.device)
    step = max(1, _ROW_CHUNK_ELEMENTS // k)
    for start in range(0, n, step):
        stop = min(n, start + step)
        bytes_ = packed[start:stop]
        codes = torch.stack((bytes_ >> 4, bytes_ & 15), dim=-1).reshape(stop - start, k)
        values = table[codes.to(torch.int32)].view(stop - start, k // BLOCK, BLOCK)
        effective = scales[start:stop].to(dtype) * scale2                  # one rounding to the compute dtype
        values.mul_(effective.unsqueeze(-1))
        out[start:stop] = values.view(stop - start, k)
    return out


def decode_int8_rows(weight, row_scale, dtype):
    """INT8 [N, K] weights with one FP32 scale per row (shape [N, 1]) to ``dtype``."""
    return (weight.to(torch.float32) * row_scale.to(torch.float32)).to(dtype)
