# SPDX-License-Identifier: Apache-2.0
"""The text encoder network: the Qwen3-VL vision tower and its language model cut to 50 decoder layers.

Structure and arithmetic follow Hugging Face transformers 5.15.0 ``models/qwen3_vl/modeling_qwen3_vl.py`` and
``vision_utils.py`` (Apache-2.0, Copyright 2025 The Qwen Team and The HuggingFace Inc. team), rewritten for
inference only: no caches, no attention masks beyond causality, no training paths. What MiniMax H3 reads from
it (diffusers ``modular_pipelines/minimax_h3/encoders.py``, Apache-2.0) is the hidden state after decoder layer
50, before any final norm, so this checkpoint has no final norm and no output head.

Parameter paths equal the checkpoint's tensor names (``model.embed_tokens``, ``model.layers.N...``,
``visual.blocks.N...``), so a state dict loads by name.

Memory behaviour (the planner decides placement, see ``Encoder.place``): the forward pass takes a compute
``device``; weights that are elsewhere are streamed one layer ahead (``streaming.run_units``). Long inputs run
attention and the MLP in blocks of ``chunk`` tokens, which never builds a T x T mask.
"""
import torch
from torch import nn
import torch.nn.functional as F

from .config import H3_CONFIG
from .inputs import rope_positions, token_types
from .layers import DenseLinear, Embedding, RMSNorm, make_linear, on, _param
from .streaming import run_units


# ---------------------------------------------------------------- language model

def mrope_cos_sin(positions, inv_freq, section, dtype):
    """cos and sin [1, L, head_dim] from [3, L] (time, row, column) positions with interleaved multi-axis rotary.

    Frequency slots are dealt out round-robin: slot i belongs to time, row or column as i % 3 says, until each
    axis has used its ``section`` count; the rest follow time. FP32 throughout, cast to ``dtype`` at the end."""
    freqs = positions[:, :, None].to(torch.float32) * inv_freq[None, None, :]      # [3, L, half]
    merged = freqs[0].clone()
    for axis, offset in ((1, 1), (2, 2)):
        stop = section[axis] * 3
        merged[:, offset:stop:3] = freqs[axis][:, offset:stop:3]
    emb = torch.cat((merged, merged), dim=-1)
    return emb.cos().to(dtype).unsqueeze(0), emb.sin().to(dtype).unsqueeze(0)


def rotate_half(x):
    half = x.shape[-1] // 2
    return torch.cat((-x[..., half:], x[..., :half]), dim=-1)


def apply_rope(x, cos, sin):
    """x [B, heads, L, D]; cos and sin [1, L, D]. Multiply-add in FP32, one rounding back to x's dtype."""
    xf = x.to(torch.float32)
    return (xf * cos.unsqueeze(1).to(torch.float32) + rotate_half(xf) * sin.unsqueeze(1).to(torch.float32)).to(x.dtype)


# {(device, dtype): whether grouped heads must be expanded before SDPA there}; see expand_kv_heads.
_EXPAND = {}


def expand_kv_heads(q):
    """True when SDPA would serve grouped-query attention on q's card with the math kernel.

    With enable_gqa only the flash kernel takes a grouped call. A build without it (PyTorch's Windows builds
    have none) runs the math kernel, which holds the whole FP32 score matrix: heads x L x L x 4 bytes, 9.3 GiB
    for 64 heads and 6244 tokens (five reference images), more than a 12 GB card has beside the weights. With
    the key/value heads expanded first, the memory-efficient and cuDNN kernels serve the same call in memory
    proportional to L. Where flash serves it nothing changes. Read once per card and dtype from PyTorch's own
    check on a tiny grouped call (it respects the build, the card, the dtype and the switches)."""
    if not q.is_cuda:
        return False
    key = (q.device, q.dtype)
    if key not in _EXPAND:
        try:
            query = torch.zeros(1, 4, 16, q.shape[-1], dtype=q.dtype, device=q.device)
            kv = torch.zeros(1, 2, 16, q.shape[-1], dtype=q.dtype, device=q.device)
            params = torch.backends.cuda.SDPAParams(query, kv, kv, None, 0., True, True)
            _EXPAND[key] = not torch.backends.cuda.can_use_flash_attention(params, False)
        except (AttributeError, TypeError, RuntimeError):
            _EXPAND[key] = False    # a torch without this check keeps the call as it was
    return _EXPAND[key]


def causal_attention(q, k, v, chunk=None):
    """Causal attention with grouped K/V heads. q [B, H, L, D], k and v [B, Hkv, L, D].

    Whole sequence at once, or per block of ``chunk`` queries against all earlier keys (lower-right causal
    bias, one K/V group at a time as an expanded view), so memory stays proportional to the block."""
    if chunk is None or q.shape[2] <= chunk:
        if q.shape[1] != k.shape[1] and expand_kv_heads(q):
            # Query head h reads key/value head h // (H / Hkv), as enable_gqa does.
            per_group = q.shape[1] // k.shape[1]
            return F.scaled_dot_product_attention(q, k.repeat_interleave(per_group, dim=1),
                                                  v.repeat_interleave(per_group, dim=1), is_causal=True)
        return F.scaled_dot_product_attention(q, k, v, is_causal=True, enable_gqa=q.shape[1] != k.shape[1])
    from torch.nn.attention.bias import causal_lower_right
    batch, heads, length, width = q.shape
    groups = k.shape[1]
    per_group = heads // groups
    out = torch.empty_like(q)
    for start in range(0, length, chunk):
        stop = min(length, start + chunk)
        bias = causal_lower_right(stop - start, stop)
        for group in range(groups):
            first = group * per_group
            keys = k[:, group:group + 1, :stop].expand(batch, per_group, stop, width)
            values = v[:, group:group + 1, :stop].expand(batch, per_group, stop, width)
            out[:, first:first + per_group, start:stop] = F.scaled_dot_product_attention(
                q[:, first:first + per_group, start:stop], keys, values, attn_mask=bias)
    return out


class Attention(nn.Module):
    def __init__(self, cfg, kinds):
        super().__init__()
        self.heads, self.kv_heads, self.head_dim = cfg.num_heads, cfg.num_kv_heads, cfg.head_dim
        h = cfg.hidden_size
        self.q_proj = make_linear(kinds('q_proj'), h, self.heads * self.head_dim, awq=kinds.awq('q_proj'))
        self.k_proj = make_linear(kinds('k_proj'), h, self.kv_heads * self.head_dim, awq=kinds.awq('k_proj'))
        self.v_proj = make_linear(kinds('v_proj'), h, self.kv_heads * self.head_dim, awq=kinds.awq('v_proj'))
        self.o_proj = make_linear(kinds('o_proj'), self.heads * self.head_dim, h, awq=kinds.awq('o_proj'))
        self.q_norm = RMSNorm(self.head_dim, cfg.rms_norm_eps)
        self.k_norm = RMSNorm(self.head_dim, cfg.rms_norm_eps)
        self.attention = None   # a caller may set (q, k, v, chunk) -> [B, H, L, D] to replace the kernel for this layer

    def forward(self, x, cos, sin, chunk=None):
        batch, length, _ = x.shape
        q = self.q_norm(self.q_proj(x).view(batch, length, self.heads, self.head_dim)).transpose(1, 2)
        k = self.k_norm(self.k_proj(x).view(batch, length, self.kv_heads, self.head_dim)).transpose(1, 2)
        v = self.v_proj(x).view(batch, length, self.kv_heads, self.head_dim).transpose(1, 2)
        q, k = apply_rope(q, cos, sin), apply_rope(k, cos, sin)
        out = (self.attention or causal_attention)(q, k, v, chunk)
        return self.o_proj(out.transpose(1, 2).reshape(batch, length, -1))


class MLP(nn.Module):
    def __init__(self, cfg, kinds):
        super().__init__()
        h, i = cfg.hidden_size, cfg.intermediate_size
        self.gate_proj = make_linear(kinds('gate_proj'), h, i, awq=kinds.awq('gate_proj'))
        self.up_proj = make_linear(kinds('up_proj'), h, i, awq=kinds.awq('up_proj'))
        self.down_proj = make_linear(kinds('down_proj'), i, h, awq=kinds.awq('down_proj'))

    def forward(self, x, chunk=None):
        if chunk is None or x.shape[1] <= chunk:
            return self.down_proj(F.silu(self.gate_proj(x)) * self.up_proj(x))
        out = torch.empty_like(x)
        for start in range(0, x.shape[1], chunk):
            part = x[:, start:start + chunk]
            out[:, start:start + chunk] = self.down_proj(F.silu(self.gate_proj(part)) * self.up_proj(part))
        return out


class DecoderLayer(nn.Module):
    def __init__(self, cfg, kinds):
        super().__init__()
        self.self_attn = Attention(cfg, kinds.child('self_attn'))
        self.mlp = MLP(cfg, kinds.child('mlp'))
        self.input_layernorm = RMSNorm(cfg.hidden_size, cfg.rms_norm_eps)
        self.post_attention_layernorm = RMSNorm(cfg.hidden_size, cfg.rms_norm_eps)

    def forward(self, x, cos, sin, chunk=None):
        x = x + self.self_attn(self.input_layernorm(x), cos, sin, chunk)
        return x + self.mlp(self.post_attention_layernorm(x), chunk)


class TextModel(nn.Module):
    """Embedding and decoder layers; no final norm (the conditioning is the output of the last layer)."""

    def __init__(self, cfg, kinds):
        super().__init__()
        self.cfg = cfg
        self.embed_tokens = Embedding(cfg.vocab_size, cfg.hidden_size, int8=kinds.embedding_int8)
        self.layers = nn.ModuleList(DecoderLayer(cfg, kinds.child('layers.%d' % i)) for i in range(cfg.num_layers))

    def inv_freq(self, device):
        half = self.cfg.head_dim // 2
        return 1.0 / (self.cfg.rope_theta ** (torch.arange(0, self.cfg.head_dim, 2, dtype=torch.float32, device=device) / self.cfg.head_dim))

    def forward(self, embeds, positions, device, deepstack=None, visual_mask=None, chunk=None, source=None):
        """embeds [1, L, hidden] on ``device``; positions [3, L]; deepstack: list of [n_visual, hidden]."""
        cos, sin = mrope_cos_sin(positions.to(device), self.inv_freq(device), self.cfg.mrope_section, embeds.dtype)
        holder = [embeds]

        def step(index, layer):
            x = layer(holder[0], cos, sin, chunk)
            if deepstack is not None and index < len(deepstack):
                x[:, visual_mask] = x[:, visual_mask] + deepstack[index].to(device=x.device, dtype=x.dtype)
            holder[0] = x

        run_units(list(self.layers), device, step, source)
        return holder[0]


# ---------------------------------------------------------------- vision tower

class LayerNorm(nn.Module):
    def __init__(self, size, eps, dtype=torch.bfloat16):
        super().__init__()
        self.weight = _param((size,), dtype)
        self.bias = _param((size,), dtype)
        self.eps = eps

    def forward(self, x):
        return F.layer_norm(x, (x.shape[-1],), on(self.weight, x.device).to(x.dtype), on(self.bias, x.device).to(x.dtype), self.eps)


class PatchProjection(nn.Module):
    def __init__(self, cfg, dtype=torch.bfloat16):
        super().__init__()
        self.kernel = (cfg.temporal_patch_size, cfg.patch_size, cfg.patch_size)
        self.weight = _param((cfg.hidden_size, cfg.in_channels) + self.kernel, dtype)
        self.bias = _param((cfg.hidden_size,), dtype)

    def forward(self, x):
        return F.conv3d(x, on(self.weight, x.device), on(self.bias, x.device), stride=self.kernel)


class PatchEmbed(nn.Module):
    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        self.proj = PatchProjection(cfg)

    def forward(self, pixels):
        c = self.cfg
        x = pixels.view(-1, c.in_channels, c.temporal_patch_size, c.patch_size, c.patch_size)
        return self.proj(x.to(self.proj.weight.dtype)).view(-1, c.hidden_size)


class PositionTable(nn.Module):
    def __init__(self, count, size, dtype=torch.bfloat16):
        super().__init__()
        self.weight = _param((count, size), dtype)


def interpolation_taps(index, size, side):
    """Bilinear taps into a ``side``-long table for positions ``index`` of ``size`` (end points aligned)."""
    index = index.to(torch.float32)
    source = index * (side - 1) / max(size - 1, 1)
    floor = torch.floor(source)
    taps = (floor.long()[:, None] + torch.arange(0, 2, device=index.device)).clamp(0, side - 1)
    weights = (1 - (source[:, None] - floor[:, None] - torch.arange(0, 2, device=index.device)).abs()).clamp(min=0)
    return taps, weights


def block_order(t, h, w, merge):
    """Row and column of each patch of a t x h x w grid, in the order patches are stored: merge-block major."""
    rows, cols = torch.meshgrid(torch.arange(h), torch.arange(w), indexing='ij')
    shape = (h // merge, merge, w // merge, merge)
    rows = rows.reshape(shape).transpose(1, 2).flatten()
    cols = cols.reshape(shape).transpose(1, 2).flatten()
    return rows.repeat(t), cols.repeat(t)


class VisionAttention(nn.Module):
    def __init__(self, cfg):
        super().__init__()
        self.heads = cfg.num_heads
        self.qkv = DenseLinear(cfg.hidden_size, cfg.hidden_size * 3, bias=True)
        self.proj = DenseLinear(cfg.hidden_size, cfg.hidden_size, bias=True)
        self.attention = None   # a caller may set (q, k, v, segments) -> one [1, H, length, D] per segment

    def forward(self, x, cos, sin, segments):
        n = x.shape[0]
        q, k, v = self.qkv(x).reshape(n, 3, self.heads, -1).permute(1, 0, 2, 3).unbind(0)
        dtype = q.dtype
        cos_, sin_ = cos.unsqueeze(-2).float(), sin.unsqueeze(-2).float()
        q = ((q.float() * cos_) + (rotate_half(q.float()) * sin_)).to(dtype)
        k = ((k.float() * cos_) + (rotate_half(k.float()) * sin_)).to(dtype)
        q, k, v = (t.transpose(0, 1).unsqueeze(0) for t in (q, k, v))
        if self.attention is not None:
            parts = self.attention(q, k, v, segments)
        else:
            parts = [F.scaled_dot_product_attention(a, b, c) for a, b, c in
                     zip(q.split(segments, dim=2), k.split(segments, dim=2), v.split(segments, dim=2))]
        return self.proj(torch.cat([part.transpose(1, 2) for part in parts], dim=1).reshape(n, -1))


class VisionMLP(nn.Module):
    def __init__(self, cfg):
        super().__init__()
        self.linear_fc1 = DenseLinear(cfg.hidden_size, cfg.intermediate_size, bias=True)
        self.linear_fc2 = DenseLinear(cfg.intermediate_size, cfg.hidden_size, bias=True)

    def forward(self, x):
        return self.linear_fc2(F.gelu(self.linear_fc1(x), approximate='tanh'))


class VisionBlock(nn.Module):
    def __init__(self, cfg):
        super().__init__()
        self.norm1 = LayerNorm(cfg.hidden_size, cfg.layer_norm_eps)
        self.norm2 = LayerNorm(cfg.hidden_size, cfg.layer_norm_eps)
        self.attn = VisionAttention(cfg)
        self.mlp = VisionMLP(cfg)

    def forward(self, x, cos, sin, segments):
        x = x + self.attn(self.norm1(x), cos, sin, segments)
        return x + self.mlp(self.norm2(x))


class PatchMerger(nn.Module):
    def __init__(self, cfg, postshuffle):
        super().__init__()
        self.size = cfg.hidden_size * cfg.spatial_merge_size ** 2
        self.postshuffle = postshuffle
        self.norm = LayerNorm(self.size if postshuffle else cfg.hidden_size, cfg.layer_norm_eps)
        self.linear_fc1 = DenseLinear(self.size, self.size, bias=True)
        self.linear_fc2 = DenseLinear(self.size, cfg.out_hidden_size, bias=True)

    def forward(self, x):
        x = self.norm(x.reshape(-1, self.size) if self.postshuffle else x).reshape(-1, self.size)
        return self.linear_fc2(F.gelu(self.linear_fc1(x)))


class VisionTower(nn.Module):
    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        self.side = int(cfg.num_position_embeddings ** 0.5)
        self.patch_embed = PatchEmbed(cfg)
        self.pos_embed = PositionTable(cfg.num_position_embeddings, cfg.hidden_size)
        self.blocks = nn.ModuleList(VisionBlock(cfg) for _ in range(cfg.depth))
        self.merger = PatchMerger(cfg, postshuffle=False)
        self.deepstack_merger_list = nn.ModuleList(PatchMerger(cfg, postshuffle=True) for _ in cfg.deepstack_visual_indexes)

    def position_inputs(self, grid_thw, device):
        """Learned-position gather taps and weights, rotary cos/sin and attention segment lengths for the grids."""
        cfg = self.cfg
        taps, weights, rows_all, cols_all, segments = [], [], [], [], []
        for t, h, w in grid_thw.tolist():
            rows, cols = block_order(t, h, w, cfg.spatial_merge_size)
            rows_all.append(rows), cols_all.append(cols)
            # Taps follow the raster position of each patch inside one frame, repeated for every frame.
            h_taps, h_weights = interpolation_taps(rows, h, self.side)
            w_taps, w_weights = interpolation_taps(cols, w, self.side)
            taps.append((h_taps[:, :, None] * self.side + w_taps[:, None, :]).reshape(-1, 4))
            weights.append((h_weights[:, :, None] * w_weights[:, None, :]).reshape(-1, 4))
            segments.extend([h * w] * t)
        rows, cols = torch.cat(rows_all), torch.cat(cols_all)
        head_dim = cfg.hidden_size // cfg.num_heads
        inv_freq = 1.0 / (10000.0 ** (torch.arange(0, head_dim // 2, 2, dtype=torch.float32) / (head_dim // 2)))
        position = torch.stack((rows, cols), dim=-1)                                     # [n, 2]
        freqs = (position.unsqueeze(-1) * inv_freq).flatten(1)                           # [n, head_dim // 2]
        emb = torch.cat((freqs, freqs), dim=-1)
        return (torch.cat(taps).to(device), torch.cat(weights).to(device), emb.cos().to(device), emb.sin().to(device), segments)

    def forward(self, pixels, grid_thw, device, source=None):
        """Returns (merged features [n / 4, out_hidden], [deepstack features [n / 4, out_hidden], ...])."""
        cfg = self.cfg
        taps, weights, cos, sin, segments = self.position_inputs(grid_thw, device)
        x = self.patch_embed(pixels.to(device))
        table = on(self.pos_embed.weight, device)
        x = x + (F.embedding(taps, table) * weights[:, :, None]).sum(1).to(x.dtype)
        indexes = list(cfg.deepstack_visual_indexes)
        deepstack = []
        holder = [x]

        def step(index, block):
            x = block(holder[0], cos, sin, segments)
            if index in indexes:
                deepstack.append(self.deepstack_merger_list[indexes.index(index)](x))
            holder[0] = x

        run_units(list(self.blocks), device, step, source)
        return self.merger(holder[0]), deepstack


# ---------------------------------------------------------------- whole encoder

class _Kinds:
    """Which storage format each linear layer of the layer stack has, from the checkpoint's own markers."""

    def __init__(self, formats=None, awq=None, prefix='model.', embedding_int8=False):
        self.formats = formats or {}
        self.awq_paths = awq or set()
        self.prefix = prefix
        self.embedding_int8 = embedding_int8

    def child(self, name):
        return _Kinds(self.formats, self.awq_paths, self.prefix + name + '.', self.embedding_int8)

    def __call__(self, name):
        return self.formats.get(self.prefix + name, 'dense')

    def awq(self, name):
        return (self.prefix + name) in self.awq_paths


class TextEncoderModel(nn.Module):
    def __init__(self, config=H3_CONFIG, formats=None, awq=None, embedding_int8=False):
        super().__init__()
        self.config = config
        kinds = _Kinds(formats, awq, 'model.', embedding_int8)
        self.model = TextModel(config.text, kinds)
        self.visual = VisionTower(config.vision)

    def pass_units(self, inputs):
        """The units whose weights a pass over these inputs streams, in the order it comes to them."""
        pictures = [grid for grid in (inputs.image_grid_thw, inputs.video_grid_thw) if grid is not None and len(grid)]
        return list(self.visual.blocks) * len(pictures) + list(self.model.layers)

    def forward(self, inputs, device, chunk=None, source=None):
        """The hidden state after the last decoder layer, [1, L, hidden], in the weights' compute dtype (BF16)."""
        device = torch.device(device)
        cfg = self.config
        ids = inputs.input_ids.reshape(1, -1)
        embeds = self.model.embed_tokens(ids.to(self.model.embed_tokens.weight.device)).to(device)
        types = token_types(ids[0], cfg.image_token_id, cfg.video_token_id)
        deepstack, visual_mask = None, None
        features = {}
        for kind, pixels, grid in ((1, inputs.image_pixels, inputs.image_grid_thw), (2, inputs.video_pixels, inputs.video_grid_thw)):
            if grid is not None and len(grid):
                features[kind] = self.visual(pixels, grid, device, source)
        if features:
            mask = (types != 0).to(device)
            visual_mask = mask
            merged = embeds.new_zeros((int(mask.sum()), embeds.shape[-1]))
            deepstack = [embeds.new_zeros((merged.shape[0], embeds.shape[-1])) for _ in cfg.vision.deepstack_visual_indexes]
            joint = types[types != 0].to(device)
            for kind, (image_embeds, layers) in features.items():
                select = joint == kind
                if int(select.sum()) != image_embeds.shape[0]:
                    raise ValueError('Placeholder count does not match the vision features of kind %d' % kind)
                merged[select] = image_embeds.to(merged.dtype)
                for slot, layer in zip(deepstack, layers):
                    slot[select] = layer.to(slot.dtype)
            embeds = embeds.clone()
            embeds[:, mask] = merged
        positions = rope_positions(inputs, cfg)
        return self.model(embeds, positions, device, deepstack, visual_mask, chunk, source)
