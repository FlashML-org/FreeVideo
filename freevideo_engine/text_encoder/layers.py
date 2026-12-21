# SPDX-License-Identifier: Apache-2.0
"""Building blocks of the text encoder: linear layers in the checkpoint's storage formats, the embedding, RMS norm.

Structure follows Hugging Face transformers 5.15.0 ``models/qwen3_vl/modeling_qwen3_vl.py`` (Apache-2.0,
Copyright 2025 The Qwen Team and The HuggingFace Inc. team): ``Qwen3VLTextRMSNorm`` and the projection layers.
Parameter names equal the checkpoint's tensor names so a state dict loads by name. Every stored tensor is a
``Parameter`` with ``requires_grad=False`` even when it is packed (uint8) or a scale, because placement
(``Encoder.place``) moves parameters.

A layer uses a weight that is not on the activation's device through a temporary copy of that weight; the
copy dies with the call. The layer-wise streaming in ``streaming.py`` makes such copies ahead of time.
"""
import torch
from torch import nn
import torch.nn.functional as F

from . import formats


def _param(shape, dtype):
    return nn.Parameter(torch.empty(shape, dtype=dtype), requires_grad=False)


def on(tensor, device):
    """The tensor itself when it is on ``device``, else a temporary copy there."""
    return tensor if tensor.device == device else tensor.to(device)


class DenseLinear(nn.Module):
    def __init__(self, in_features, out_features, bias=False, dtype=torch.bfloat16):
        super().__init__()
        self.in_features, self.out_features = in_features, out_features
        self.weight = _param((out_features, in_features), dtype)
        self.bias = _param((out_features,), dtype) if bias else None

    def forward(self, x):
        weight = on(self.weight, x.device).to(x.dtype)
        bias = None if self.bias is None else on(self.bias, x.device).to(x.dtype)
        return F.linear(x, weight, bias)


class NVFP4Linear(nn.Module):
    """A bias-free linear layer whose weight is stored as NVFP4 (see ``formats``).

    Some layers carry ``pre_quant_scale``, a per-input-feature factor from activation-aware quantization (AWQ):
    the input is multiplied by it before the matrix product. The product runs in the activation dtype on the
    decoded weight (the checkpoint marks these layers as full-precision matrix multiplication)."""

    def __init__(self, in_features, out_features, awq=False):
        super().__init__()
        if in_features % formats.BLOCK or out_features % 128 or (in_features // formats.BLOCK) % 4:
            raise ValueError('NVFP4 layer shape must fill whole 128 x 64 scale tiles')
        self.in_features, self.out_features = in_features, out_features
        self.weight = _param((out_features, in_features // 2), torch.uint8)
        self.weight_scale = _param((out_features, in_features // formats.BLOCK), torch.float8_e4m3fn)
        self.weight_scale_2 = _param((), torch.float32)
        self.pre_quant_scale = _param((in_features,), torch.bfloat16) if awq else None

    def dense_weight(self, device, dtype):
        from . import fused_nvfp4
        packed, scale, scale_2 = on(self.weight, device), on(self.weight_scale, device), on(self.weight_scale_2, device)
        dense = fused_nvfp4.decode(packed, scale, scale_2, dtype)     # the same numbers in one GPU pass, when it can
        return formats.decode_nvfp4(packed, scale, scale_2, dtype) if dense is None else dense

    def forward(self, x):
        if self.pre_quant_scale is not None:
            x = x * on(self.pre_quant_scale, x.device).to(x.dtype)
        return F.linear(x, self.dense_weight(x.device, x.dtype))


class Embedding(nn.Module):
    """Token embedding, dense or INT8 with per-row scales.

    Looks up on the device the table is on and returns the rows on ``ids``' device: a table that stays in host
    memory costs only the rows used, never a copy of the table."""

    def __init__(self, vocab, hidden, int8=False, dtype=torch.bfloat16):
        super().__init__()
        self.weight = _param((vocab, hidden), torch.int8 if int8 else dtype)
        self.weight_scale = _param((vocab, 1), torch.float32) if int8 else None

    def forward(self, ids, dtype=None):
        """Rows in ``dtype``; by default BF16 for an INT8 table and the table's own dtype for a dense one."""
        dtype = dtype or (torch.bfloat16 if self.weight_scale is not None else self.weight.dtype)
        table_device = self.weight.device
        index = ids.to(table_device)
        rows = F.embedding(index, self.weight)
        if self.weight_scale is not None:
            rows = formats.decode_int8_rows(rows, F.embedding(index, self.weight_scale), dtype)
        else:
            rows = rows.to(dtype)
        return rows.to(ids.device)


class RMSNorm(nn.Module):
    """Qwen3VLTextRMSNorm with the scale multiplied in FP32: normalise and scale in FP32, round once to the input dtype.

    (transformers rounds the normalised value to the input dtype before the scale; the checkpoints' reference
    outputs match this single-rounding order better.)"""

    def __init__(self, size, eps=1e-6, dtype=torch.bfloat16):
        super().__init__()
        self.weight = _param((size,), dtype)
        self.eps = eps

    def forward(self, x):
        dtype = x.dtype
        x = x.to(torch.float32)
        x = x * torch.rsqrt(x.pow(2).mean(-1, keepdim=True) + self.eps)
        return (on(self.weight, x.device).to(torch.float32) * x).to(dtype)


def make_linear(kind, in_features, out_features, bias=False, awq=False):
    """The layer class for a storage ``kind`` named by the checkpoint ('dense' or 'nvfp4')."""
    if kind == 'nvfp4':
        if bias:
            raise ValueError('NVFP4 layers carry no bias')
        return NVFP4Linear(in_features, out_features, awq=awq)
    if kind == 'dense':
        if awq:
            raise ValueError('Dense layers carry no AWQ scale')
        return DenseLinear(in_features, out_features, bias=bias)
    raise ValueError('Unsupported weight format: %r' % (kind,))
