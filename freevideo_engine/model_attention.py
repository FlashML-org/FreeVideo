"""The attention of a model a sheet describes: queries and keys normed and turned, and every token to every other.

Each step has a fast way for the cards it is made for and the plain way of PyTorch for all else. That of the norm and turn rounds where
the plain one does. That of the attention (SageAttention) is not exact: only a sheet that asks for it has it. Whether one runs is tried once, with a
few tokens of the model's own widths before it starts, and stays: nothing changes over while something is made, and an error there is
the caller's to see. `used` says how often each way was taken, for the report.

H3 keeps its own arrangement (full_attention, attention.WindowAttention); the kernels called here are the same ones."""
import collections
import json

import torch
import torch.nn.functional as F

TRIED_TOKENS = 64
PLAIN_ROWS = 4096       # tokens normed and turned at a time by the plain way, which holds them in fp32
_tried = {}


def _runs(key, kernel):
    """Whether `kernel` gives finite values here, tried once in a process. What ran out of memory was not tried."""
    if key not in _tried:
        try:
            if not bool(torch.isfinite(kernel()).all()):
                raise RuntimeError('the kernel returned non-finite values')
            _tried[key] = True
        except torch.OutOfMemoryError:
            raise
        except Exception as error:
            _tried[key] = False
            print(json.dumps(dict(event='model_step_plain', step=key[0], error=f'{type(error).__name__}: {error}'[:300])), flush=True)
    return _tried[key]


def _sage(device):
    """SageAttention where it has kernels for the card and is installed, else None."""
    import importlib.metadata
    from .kernel_capabilities import SAGE2_CAPABILITIES
    if device.type != 'cuda' or torch.version.hip or torch.cuda.get_device_capability(device) not in SAGE2_CAPABILITIES:
        return None
    try:
        from .backends.cuda_attention import CUDAAttentionKernels
        return CUDAAttentionKernels('sage2', 'sage2')
    except (ImportError, importlib.metadata.PackageNotFoundError):
        return None


class ModelAttention:
    """For one part of one model: heads of `channels`, on `device`. Made once, when the part is placed."""

    def __init__(self, heads, channels, device, *, pairs=True, rows=False, normed=True, attention='exact'):
        """pairs: the embedding turns neighbouring channels, not channel i with that half the channels on. normed: queries and keys have an RMS
        norm; rows: one over all heads of a token, not one for each head. attention: as the sheet says, exact or sage2."""
        self.heads, self.channels, self.device, self.pairs, self.rows = heads, channels, torch.device(device), pairs, rows
        self.used = collections.Counter()
        kind = heads, channels, str(self.device)
        sage = _sage(self.device) if attention == 'sage2' else None
        tokens = lambda: torch.ones((TRIED_TOKENS, heads, channels), device=self.device, dtype=torch.bfloat16)
        self.sage = sage if sage is not None and _runs(('attention', *kind), lambda: self._by_sage(sage, *(tokens() for _ in 'qkv'), None)) else None
        self.fused = self.device.type == 'cuda' and not torch.version.hip and normed and not channels & (channels - 1) and _runs(
            ('turn', *kind, pairs, rows), lambda: self._fused(tokens(), torch.ones(heads * channels if rows else channels, device=self.device, dtype=torch.bfloat16),
                                                               1e-5, *(torch.ones((TRIED_TOKENS, channels // 2 if pairs else channels), device=self.device),) * 2))

    def turn(self, value, weight, eps, cos, sin):
        """[tokens, heads, channels] -> the same: normed by `weight` (None: not) and turned. cos and sin are fp32, one for each token and pair
        where neighbours turn, else one for each token and channel."""
        if self.fused and weight is not None and value.dtype == torch.bfloat16:
            self.used['turn_fused'] += 1
            return self._fused(value, weight, eps, cos, sin)
        self.used['turn_plain'] += 1
        out = torch.empty_like(value)
        for start in range(0, len(value), PLAIN_ROWS):
            part = slice(start, start + PLAIN_ROWS)
            out[part] = self._plain(value[part], weight, eps, cos[part], sin[part])
        return out

    def full(self, q, k, v, mask=None, scale=None):
        """[tokens, heads, channels] each, k and v of as many tokens as they like -> q's shape. mask: [tokens of q, tokens of k], true where one is
        looked at, or what is added. scale: what the products are multiplied by, one over the root of the channels if none is given."""
        if self.sage is not None and mask is None and q.dtype == k.dtype == v.dtype and q.dtype in (torch.bfloat16, torch.float16):
            self.used['attention_sage2'] += 1
            return self._by_sage(self.sage, q, k, v, scale)
        self.used['attention_plain'] += 1
        return F.scaled_dot_product_attention(*(t.transpose(0, 1)[None] for t in (q, k, v)), attn_mask=mask, scale=scale)[0].transpose(0, 1)

    def _by_sage(self, sage, q, k, v, scale):
        return sage.batched('sage2', q[None], k[None], v[None], self.channels ** -.5 if scale is None else scale)[0]

    def _factor(self, value, eps):
        """What the norm over all heads multiplies each token by. The sum is taken in fp32 without a copy of the plane in it."""
        return torch.rsqrt(torch.linalg.vector_norm(value.flatten(1), dim=-1, dtype=torch.float32).square() / (self.heads * self.channels) + eps)

    def _fused(self, value, weight, eps, cos, sin):
        if self.pairs:
            from .pair_kernels import norm_turn_pairs
            return norm_turn_pairs(value, weight, self._factor(value, eps) if self.rows else None, eps, cos, sin)
        from .dit_kernels import norm_turn
        if self.rows:
            raise ValueError('no kernel for a norm over all heads whose halves turn')
        return norm_turn(value, weight, eps, cos, sin)

    def _plain(self, value, weight, eps, cos, sin):
        x = value.float()
        if weight is not None and self.rows:
            x = x * self._factor(value, eps)[:, None, None] * weight.float().view(self.heads, self.channels)
        elif weight is not None:
            x = x * torch.rsqrt(x.square().sum(-1, keepdim=True) / self.channels + eps) * weight.float()
        cos, sin = cos.float()[:, None], sin.float()[:, None]
        if self.pairs:
            first, second = x[..., ::2], x[..., 1::2]
            return torch.stack([first * cos - second * sin, first * sin + second * cos], -1).flatten(-2).to(value.dtype)
        first, second = x.chunk(2, -1)
        # As its kernel, which H3 uses too: the partner is stored in the plane's own precision, and nothing else before the end.
        return (x * cos + torch.cat([-second, first], -1).to(value.dtype).float() * sin).to(value.dtype)
