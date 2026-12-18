# SPDX-License-Identifier: Apache-2.0
"""Build the encoder module from a safetensors checkpoint and hand it its weights without copying them.

The reader is FreeVideo's own read-only map (``encoder_checkpoint.read_only_state_dict``): tensors stay views
of the mapped file, so building costs no host memory beyond the page cache and ``Encoder.place`` can later
point parameters back at them. Tensor names are the module's parameter paths. Layers marked with a
``<layer>.comfy_quant`` entry (a small JSON text, ``{"format": "nvfp4", ...}``) name their storage format;
a layer without one is dense.
"""
import json
from dataclasses import replace

import torch

from .config import H3_CONFIG
from .model import TextEncoderModel

DTYPES = {'BF16': torch.bfloat16, 'F16': torch.float16, 'F32': torch.float32, 'F64': torch.float64,
          'U8': torch.uint8, 'I8': torch.int8, 'I16': torch.int16, 'I32': torch.int32, 'I64': torch.int64,
          'BOOL': torch.bool, 'F8_E4M3': torch.float8_e4m3fn, 'F8_E5M2': torch.float8_e5m2}
SUFFIX = '.comfy_quant'
SUPPORTED = {'nvfp4', 'int8_tensorwise'}


def parse_formats(state):
    """(weights without format markers, {layer path: format name}); raises on a format this build cannot run."""
    formats, weights = {}, {}
    for name, tensor in state.items():
        if not name.endswith(SUFFIX):
            weights[name] = tensor
            continue
        try:
            info = json.loads(bytes(tensor.tolist()).decode('utf-8'))
            kind = info['format']
        except (ValueError, KeyError, TypeError) as error:
            raise ValueError('Unreadable format marker for %s' % name[:-len(SUFFIX)]) from error
        if kind not in SUPPORTED:
            raise ValueError('Unsupported weight format %r for %s' % (kind, name[:-len(SUFFIX)]))
        formats[name[:-len(SUFFIX)]] = kind
    return weights, formats


def config_from_state(weights, base=H3_CONFIG):
    """``base`` with the number of decoder layers the checkpoint actually holds."""
    count = 1 + max((int(name.split('.')[2]) for name in weights if name.startswith('model.layers.')), default=-1)
    return replace(base, text=replace(base.text, num_layers=count))


def build(state, config=None):
    """The module with ``state``'s tensors as its parameters (assigned, not copied). Returns the module."""
    weights, formats = parse_formats(state)
    awq = {name[:-len('.pre_quant_scale')] for name in weights if name.endswith('.pre_quant_scale')}
    config = config or config_from_state(weights)
    kinds = {path: kind for path, kind in formats.items() if kind == 'nvfp4'}
    with torch.device('meta'):
        model = TextEncoderModel(config, kinds, awq, embedding_int8=formats.get('model.embed_tokens') == 'int8_tensorwise')
    model.load_state_dict(weights, strict=True, assign=True)
    model.requires_grad_(False)
    return model.eval()


def load_model(path, progress=None, check=None, config=None):
    from ..encoder_checkpoint import read_only_state_dict
    if progress:
        progress('encoder_checkpoint_map')
    state, _ = read_only_state_dict(path, DTYPES)
    if progress:
        progress('encoder_construct')
    if check is not None:
        check()
    return build(state, config)
