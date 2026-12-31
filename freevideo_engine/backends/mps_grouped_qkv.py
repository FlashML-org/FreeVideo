"""MPS projection groups with bounded Q/K/V lifetimes.

Project independent output channels per head group. Reuse original norms,
RoPE, window attention, delta scans and full-width output projections. Grouped
GEMM/text-state shapes can change rounding; native/full-output checks are required.
Int8 projections take their channel slice of the same product (bit-identical).
Planning binds this adapter only where the smallest original partition's full
Q/K/V do not fit, and for a stage retried after running out of memory.

With row_readout the linear branch keeps every head's state instead of its
full-sequence readout, a buffer as large as the softmax output, and reads the
states out a few frames at a time after the softmax output is projected. Each
row's query is projected a second time for that. The equations are the same;
the smaller GEMM and einsum shapes can change rounding like the groups above.
"""
import types

# Whole frames per readout, up to about this many rows: beside one head group's
# planes of a full sequence their buffers are small.
READOUT_ROWS = 1024


def install(model, attention, *, head_chunk=4, row_chunk=1024, qk_prepare=None, row_readout=False):
    import torch
    import torch.nn.functional as F
    from src.models.hybrid_attention import HybridAttention
    from src.models.linear_attention.scan import _run_scans, gather_linear_state
    from .mps_attention import prepare_qk, project_rows
    from .mps_linear import frame_mean, frame_statistics
    from ..lora_online import apply as apply_lora
    qk_prepare = prepare_qk if qk_prepare is None else qk_prepare
    for value in (head_chunk, row_chunk):
        if type(value) is not int or value < 1:
            raise ValueError('Positive integer group sizes required')
    if type(row_readout) is not bool:
        raise ValueError('The row readout must be explicitly enabled or disabled')
    modules = tuple(module for module in model.modules() if isinstance(module, HybridAttention))
    if not modules:
        raise ValueError('Expected at least one pinned HybridAttention module')
    for module in modules:
        projections = (module.orig.to_q, module.orig.to_k, module.orig.to_v)
        if any(not isinstance(projection, torch.nn.Linear) for projection in projections):
            raise TypeError('Grouped MPS attention requires eager Linear projections')
        if any(projection.out_features != module.orig.heads * module.head_dim for projection in projections):
            raise ValueError('Projection width must match the original attention heads')
    policy = dict(implementation='mps-grouped-qkv-v1', branches=0,
                  head_chunk=head_chunk, row_chunk=row_chunk,
                  largest_projected_elements=0, full_projection_elements=0,
                  **(dict(row_readouts=0) if row_readout else {}))

    def project(module, value, channels, count, dim):
        if not isinstance(module, torch.nn.Linear):
            raise TypeError('Grouped MPS attention requires eager Linear projections')
        channel_forward = getattr(module, '_freevideo_project_channels', None)
        if channel_forward is not None:
            # Int8 storage: the same product as the full projection, these columns only.
            output = channel_forward(value, channels)
        else:
            weight = module.weight[channels]
            bias = None if module.bias is None else module.bias[channels]
            output = F.linear(value, weight, bias)
        output = apply_lora(module, value, output, channels=channels)
        policy['largest_projected_elements'] = max(policy['largest_projected_elements'], output.numel())
        return output.unflatten(-1, (count, dim))

    def add_readout(owner, out, xv, states, first, frames, tokens):
        """out[first:] += the linear branch's gated, projected readout of `states`, whole frames at a time."""
        branch, orig = owner.linear_attention, owner.orig
        dim, heads = owner.head_dim, orig.heads
        step = max(1, READOUT_ROWS // tokens)
        frame_size = owner.layout.frame_size if branch.short_conv is not None else None
        for begin in range(0, frames, step):
            stop = min(begin + step, frames)
            count = stop - begin
            part_x = xv[begin * tokens:stop * tokens]
            query = project(orig.to_q, part_x, slice(0, heads * dim), heads, dim)
            query = branch._feature_one(query.contiguous(), 'q', count, frame_size, heads=slice(0, heads))
            part = torch.einsum('fhvk,fshk->fshv', states[begin:stop], query.view(count, tokens, heads, dim))
            del query
            part = branch.norm(part.reshape(count * tokens, heads, dim)).to(xv.dtype)
            target = first + begin * tokens
            for row in range(0, len(part), row_chunk):
                rows = slice(row, min(row + row_chunk, len(part)))
                gated = part[rows].mul_(branch.output_gate(part_x[rows]))
                out[target + rows.start:target + rows.stop] += owner.to_out_linear(gated.flatten(1))
            del part, gated
            policy['row_readouts'] += 1

    def forward(owner, x, rotary_emb):
        if torch.is_grad_enabled() or owner.training or owner.inference_mode or owner.hybrid_inference_mode:
            raise RuntimeError('Grouped MPS QKV requires eager no-grad inference')
        orig, layout = owner.orig, owner.layout
        bounds = owner._bounds(layout) if layout is not None else None
        full = layout is None or all(lo <= 0 and hi >= layout.num_frames - 1 for lo, hi in bounds)
        dim, heads = owner.head_dim, orig.heads
        policy['full_projection_elements'] = max(policy['full_projection_elements'], x.shape[0] * heads * dim)
        softmax = None
        linear_active = not full and owner.linear_attention_enabled
        linear = beta = alpha = text_beta = xv = states = None
        by_rows = False
        if linear_active:
            branch = owner.linear_attention
            start, end = layout.video_start, layout.video_end
            skip = owner.anchor_frames == 'both'
            tokens = layout.tokens_per_frame
            frames = layout.num_frames - 2 if skip else layout.num_frames
            inner = slice(tokens, (layout.num_frames - 1) * tokens) if skip else slice(None)
            # A query convolved over the frames cannot be made a few frames at a time; the released checkpoints
            # convolve only keys and values.
            by_rows = row_readout and frames > 0 and (branch.short_conv is None or 'q' not in branch.short_conv.projs)
            if not by_rows:
                linear = x.new_zeros(layout.num_frames * tokens, heads, dim)
            xv = x[start:end][inner]
            inner_bounds = [(lo - 1, hi - 1) for lo, hi in bounds[1:-1]] if skip else bounds
            if frames > 0:
                beta = torch.sigmoid(branch.beta_proj(xv)).view(frames, tokens, heads).permute(0, 2, 1)
                alpha = branch.alpha(frame_mean(xv, frames, tokens))
                backend = branch._delta_backend('backend', tokens)
                if owner.enable_text_state:
                    ta, tb = layout.text_range
                    text_beta = torch.sigmoid(branch.beta_proj(x[ta:tb]))
        for begin in range(0, heads, head_chunk):
            group = slice(begin, min(begin + head_chunk, heads))
            count = group.stop - group.start
            channels = slice(group.start * dim, group.stop * dim)
            raw = tuple(project(module, x, channels, count, dim)
                        for module in (orig.to_q, orig.to_k, orig.to_v))
            if softmax is None:
                # Preserve the reference projection dtype under autocast, too.
                softmax = raw[0].new_empty(x.shape[0], heads, dim)
                policy['softmax_buffer_dtype'] = str(softmax.dtype)
                policy['softmax_buffer_bytes'] = softmax.numel() * softmax.element_size()
            if linear_active and raw[0].dtype != x.dtype:
                raise ValueError('MPS linear readout output dtype differs')
            query = qk_prepare(raw[0], orig.norm_q, rotary_emb, row_chunk)
            key = qk_prepare(raw[1], orig.norm_k, rotary_emb, row_chunk)
            if full:
                from diffusers.models.attention_dispatch import dispatch_attention_fn
                part = dispatch_attention_fn(query.unsqueeze(0), key.unsqueeze(0), raw[2].unsqueeze(0),
                    attn_mask=None, dropout_p=0., is_causal=False,
                    backend=getattr(type(orig.processor), '_attention_backend', None)).squeeze(0)
            else:
                part = attention(query, key, raw[2], layout, bounds, dim ** -.5, owner.anchor_frames)
            softmax[:, group] = part
            del query, key, part
            if linear_active and frames > 0:
                initial = None
                if text_beta is not None:
                    initial = branch._text_state(None, tuple(value[ta:tb] for value in raw),
                        heads=group, text_beta=text_beta[:, group])
                shape = (frames, tokens, count, dim)
                query, key, value = (None if by_rows and name == 'q' else
                    branch._feature_one(value[start:end][inner].contiguous(), name,
                    frames, layout.frame_size if branch.short_conv is not None else None, heads=group)
                    for name, value in zip(('q', 'k', 'v'), raw))
                A, B = frame_statistics(key.view(shape).permute(0, 2, 1, 3),
                    value.view(shape).permute(0, 2, 1, 3), beta[:, group], a_fp32=branch.a_fp32)
                del key, value
                prefix, suffix = _run_scans(backend, alpha[:, group], A, B, text_state=initial)
                del A, B
                state = gather_linear_state(prefix, suffix, alpha[:, group], inner_bounds,
                    bridge=branch.bridge, text_state=initial).to(x.dtype)
                del prefix, suffix
                if by_rows:
                    if states is None:
                        states = state.new_empty(frames, heads, *state.shape[2:])
                    states[:, group] = state
                    del state, query, initial
                else:
                    part = torch.einsum('fhvk,fshk->fshv', state, query.view(shape))
                    linear[inner, group] = branch.norm(part.reshape(frames * tokens, count, dim))
                    del state, query, part, initial
            del raw
        if owner.enable_softmax_gate:
            gate = owner.softmax_gate(x).to(softmax.dtype)
            softmax.mul_(gate)
            del gate
        out = orig.to_out[1](project_rows(softmax.reshape(x.shape[0], -1), orig.to_out[0],
                                        chunk=row_chunk, dtype=x.dtype, reuse=True))
        del softmax
        if by_rows:
            # The anchor frames the branch does not cover have a zero readout: nothing is added to them.
            add_readout(owner, out, xv, states, start + (tokens if skip else 0), frames, tokens)
        elif linear_active:
            if frames > 0:
                for begin in range(0, len(xv), row_chunk):
                    stop = min(begin + row_chunk, len(xv))
                    linear[inner][begin:stop].mul_(branch.output_gate(xv[begin:stop]))
            readout = linear.reshape(end - start, -1)
            for begin in range(0, end - start, row_chunk):
                stop = min(begin + row_chunk, end - start)
                out[start + begin:start + stop] += owner.to_out_linear(readout[begin:stop].type_as(x))
        return out

    for module in modules:
        module._hybrid_forward = types.MethodType(forward, module)
        policy['branches'] += 1
    return policy
