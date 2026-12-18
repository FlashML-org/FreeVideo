"""Shape-selected query slices for native FP32 H3 vision and language attention.

Every call runs ``attention_basic`` below (FP32: einsum, scale, additive mask, softmax, einsum), whole when the
score matrix fits the allowance and otherwise in query-row slices with complete keys and additive mask rows.
It is set on each attention layer of the FreeVideo text encoder instance (the layer's ``attention`` attribute).
No allocator queries, admission, OOM retries or backend changes take place here.
"""
import json

FULL_ATTENTION_MAX_BYTES = 640 * 2**20
# Additional explicit tensors, not an allocator reservation. The encoder streams
# one weight at a time; its 2 GiB system reserve is OUTSIDE the 3 GiB MPS cap.
# 256 MiB is below the tightest observed remaining allowance (~0.29 GiB).
SLICE_WORKING_BYTES = 256 * 2**20


def attention_basic(q, k, v, heads, mask=None, *, skip_reshape=True, enable_gqa=False):
    """Attention on pre-shaped heads, q [B, H, N, D] and k, v [B, Hkv, M, D] (Hkv divides H); out [B, N, H * D].

    Plain scaled dot-product attention written from its definition: scores = q k^T / sqrt(D), an additive mask
    (a [N, M] or broadcastable [1, 1|H, 1|N, M] tensor, large negative where a key is hidden), softmax over the
    keys, then the weighted sum of v. Grouped k and v are repeated up to the query heads when ``enable_gqa``."""
    import torch
    if not skip_reshape:
        raise ValueError('attention_basic expects pre-shaped heads')
    batch, _, _, dim = q.shape
    if enable_gqa and k.shape[1] != heads:
        k, v = (x.repeat_interleave(heads // x.shape[1], dim=1) for x in (k, v))
    q, k, v = (x.reshape(batch * heads, -1, dim) for x in (q, k, v))
    scores = torch.einsum('b i d, b j d -> b i j', q, k) * dim ** -.5
    if mask is not None:
        mask = mask.reshape(1, -1, *mask.shape[-2:]).expand(batch, heads, -1, -1).reshape(-1, *mask.shape[-2:])
        scores = scores + mask
    result = torch.einsum('b i j, b j d -> b i d', scores.softmax(-1), v)
    return result.reshape(batch, heads, -1, dim).transpose(1, 2).reshape(batch, -1, heads * dim)


def require_mps(q):
    if q.device.type != 'mps':
        raise ValueError('Bounded native encoder attention requires MPS')


def causal_mask(tokens, dtype, device):
    """Additive causal mask [N, N]: a large negative value above the diagonal, zero elsewhere."""
    import torch
    return torch.full((tokens, tokens), torch.finfo(dtype).min / 4, dtype=dtype, device=device).triu_(1)


def slice_plan(tokens, heads, dim, kv_heads=None, pool=1):
    """Pinned batch-one FP32 contract; include full output and both tile outputs.

    GQA visits one KV head's query heads at a time, with zero-stride KV views.
    This avoids basic's full repeat_interleave copies (191 MiB at N=3056).
    The estimate bounds explicit tensors, not opaque Metal kernel workspace.
    If even one row exceeds the allowance, retain one row and expose the
    over-budget estimate; do not perform admission or enlarge the allocator cap.
    """
    kv_heads = heads if kv_heads is None else kv_heads
    if min(tokens, heads, dim, kv_heads) < 1 or heads % kv_heads:
        raise ValueError('Expected positive self-attention dimensions and divisible GQA heads')
    group_heads = heads if heads == kv_heads else heads // kv_heads
    groups = heads // group_heads
    output_bytes = tokens * heads * dim * 4
    per_row = 2 * group_heads * (tokens + dim) * 4
    # Even if a whole GQA group fits, large calls still split the query axis.
    rows = min((tokens + 1) // 2, max(1, (SLICE_WORKING_BYTES * pool - output_bytes) // per_row))
    return dict(query_rows=rows, head_groups=groups,
                slice_working_bytes=output_bytes + rows * per_row,
                minimum_slice_bytes=output_bytes + per_row)


def plan(tokens, heads, dim, kv_heads=None, pool=1):
    kv_heads = heads if kv_heads is None else kv_heads
    selected = slice_plan(tokens, heads, dim, kv_heads, pool)
    full_bytes = heads * tokens * tokens * 4
    full = full_bytes <= FULL_ATTENTION_MAX_BYTES * pool
    if full:
        selected.update(query_rows=tokens, head_groups=1, slice_working_bytes=None)
    return dict(tokens=tokens, heads=heads, kv_heads=kv_heads, head_dim=dim,
                batch=1, dtype='torch.float32', full_matrix_bytes=full_bytes,
                mode='full' if full else 'sliced', **selected)


def sliced_basic(q, k, v, heads, rows, basic, *, mask=None, skip_reshape=True, enable_gqa=False):
    """Native batch-one FP32 self attention, with optional additive causal/pad mask."""
    import torch
    if (q.ndim != 4 or k.ndim != 4 or k.shape != v.shape or q.shape[0] != 1
            or k.shape[0] != 1 or q.shape[1] != heads or q.shape[2:] != k.shape[2:]
            or heads % k.shape[1] or (k.shape[1] != heads and not enable_gqa)
            or not skip_reshape or rows < 1
            or q.dtype != torch.float32 or k.dtype != q.dtype or v.dtype != q.dtype
            or k.device != q.device or v.device != q.device):
        raise ValueError('Expected native batch-one FP32 H3 self-attention tensors')
    if torch.is_grad_enabled():
        raise RuntimeError('Bounded encoder attention requires inference without gradients')
    tokens, dim = q.shape[2:]
    if mask is not None and (mask.dtype != q.dtype or mask.device != q.device
            or mask.ndim not in (2, 4) or mask.shape[-1] != tokens
            or mask.shape[-2] not in (1, tokens)
            or (mask.ndim == 4 and (mask.shape[0] != 1 or mask.shape[1] not in (1, heads)))):
        raise ValueError('Expected a native additive [N,N] or [1,1|H,1|N,N] mask')
    output = q.new_empty((1, tokens, heads * dim))
    kv_heads = k.shape[1]
    group_heads = heads if kv_heads == heads else heads // kv_heads
    for start in range(0, tokens, rows):
        stop = min(tokens, start + rows)
        row_mask = mask
        if mask is not None and mask.shape[-2] != 1:
            row_mask = mask[..., start:stop, :]
        for head in range(0, heads, group_heads):
            if kv_heads == heads:
                keys, values = k, v
            else:
                index = head // group_heads
                # Batch one is important: flattening [1,G,N,D] in basic keeps
                # these broadcasts as views, rather than allocating repeated KV.
                keys = k[:, index:index + 1].expand(1, group_heads, tokens, dim)
                values = v[:, index:index + 1].expand_as(keys)
            part_mask = row_mask
            if mask is not None and mask.ndim == 4 and mask.shape[1] == heads:
                part_mask = row_mask[:, head:head + group_heads]
            options = dict(skip_reshape=True)
            if mask is not None:
                options['mask'] = part_mask
            part = basic(q[:, head:head + group_heads, start:stop], keys, values,
                         group_heads, **options)
            output[:, start:stop, head * dim:(head + group_heads) * dim].copy_(part)
            if q.device.type == 'mps':
                # Complete pending Metal work before another tile can allocate.
                torch.mps.synchronize()
            del part
    return output


def install(encoder, pool_bytes=None):
    """Return shared dispatch statistics and removable instance hooks.

    Counts are attempts/planned basic invocations, not successful completions.
    Installed for text/audio-only prompts too; no shared code is changed.
    """
    model = encoder.module
    vision = [block.attn for block in model.visual.blocks]
    language = [layer.self_attn for layer in model.model.layers]
    if (not vision or not language
            or any((m.heads, m.qkv.out_features // 3 // m.heads) != (16, 72) for m in vision)
            or any((m.heads, m.kv_heads, m.head_dim) != (64, 8, 128) for m in language)):
        raise ValueError('Expected the pinned H3 vision and language attention geometry')
    from .macos_encoder_linear import pool_scale
    pool = pool_scale(pool_bytes)
    stats = dict(pool_scale=pool, full_calls=0, sliced_calls=0, slices=0, plans=[],
                 full_attention_max_bytes=FULL_ATTENTION_MAX_BYTES * pool,
                 slice_working_bytes=SLICE_WORKING_BYTES * pool,
                 kernel='attention_basic: einsum, scale, additive mask, softmax, einsum; FP32')
    seen, masks = set(), {}

    def run(kind, q, k, v, mask):
        """One batch-one FP32 self attention [1, H, N, D] on MPS, whole or sliced; out [1, H, N, D]."""
        require_mps(q)
        heads, tokens, dim = q.shape[1], q.shape[2], q.shape[3]
        selected = plan(tokens, heads, dim, k.shape[1], pool)
        key = (kind, tokens)
        if key not in seen:
            seen.add(key)
            stats['plans'].append(dict(kind=kind, **selected))
            print(json.dumps(dict(event='encoder_' + kind + '_attention', **selected,
                                  kernel=stats['kernel'])), flush=True)
        gqa = k.shape[1] != heads
        if selected['mode'] == 'full':
            stats['full_calls'] += 1
            stats['slices'] += 1
            out = attention_basic(q, k, v, heads, mask, enable_gqa=gqa)
        else:
            stats['sliced_calls'] += 1
            stats['slices'] += ((tokens + selected['query_rows'] - 1) // selected['query_rows']
                                * selected['head_groups'])
            out = sliced_basic(q, k, v, heads, selected['query_rows'], attention_basic,
                               mask=mask, skip_reshape=True, enable_gqa=gqa)
        return out.view(1, tokens, heads, dim).transpose(1, 2)

    def language_attention(q, k, v, chunk=None):
        if q.shape[0] != 1:
            raise ValueError('Expected H3 batch-one conditioning without a KV cache')
        require_mps(q)
        # One mask per forward pass (every layer has the same tokens): rebuilt only when the shape changes.
        key = (q.shape[2], q.dtype, q.device)
        if masks.get('key') != key:
            masks.clear()
            masks.update(key=key, mask=causal_mask(*key))
        return run('language', q, k, v, masks['mask'])

    def vision_attention(q, k, v, segments):
        # Each picture or frame attends only to itself: the sequence is cut at the segment lengths.
        return [run('vision', *(x.contiguous() for x in part), None) for part in
                zip(q.split(segments, dim=2), k.split(segments, dim=2), v.split(segments, dim=2))]

    class Restore:
        def __init__(self, module, function):
            self.module = module
            module.attention = function

        def remove(self):
            self.module.attention = None
            masks.clear()

    handles = []
    try:
        for modules, function in ((vision, vision_attention), (language, language_attention)):
            for module in modules:
                handles.append(Restore(module, function))
    except BaseException:
        for handle in handles:
            handle.remove()
        raise
    return stats, handles
