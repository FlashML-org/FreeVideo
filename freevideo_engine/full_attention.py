"""H3's own attention, every packed row to every other, through the engine's attention kernels.

Head groups bound the work as they do for the hybrid layers. The softmax of one head reads nothing of another, so the
groups change no value of the int8 path; the output plane may live in host memory between the groups and the output
projection."""
import types

import torch

from .lora_online import shared_down


def install(transformer, policy, chunk=0, *, cpu_outputs=False, projection_chunk=1024):
    from src.models.softmax_attention.kernels import _qk_prep
    from .fp8_ops import sliced_projection
    from .head_chunk import TAIL_ROWS, release_readouts

    def host_plane(shape, dtype):
        from .activation_staging import LockedCopies
        key = ('full', shape, dtype)
        if getattr(policy, 'host_output_key', None) != key:
            release_readouts(policy)
            policy.host_outputs = (torch.empty(shape, dtype=dtype, pin_memory=True),)
            policy.host_output_key = key
            policy.host_copies = LockedCopies()
        return policy.host_outputs[0]

    def forward(attn, hidden_states, rotary_emb=None, attention_mask=None):
        if attention_mask is not None or hidden_states.shape[0] != 1:
            raise ValueError('One request is one packed document, without a mask')
        x, size = hidden_states[0], attn.head_dim
        width, step = attn.heads * size, chunk or attn.heads
        plane = host_plane((len(x), width), x.dtype) if cpu_outputs else x.new_empty((len(x), width))
        with shared_down():
            for start in range(0, attn.heads, step):
                end = min(start + step, attn.heads)
                channels = slice(start * size, end * size)
                q, k, v = (sliced_projection(projection, x, channels, None).view(len(x), end - start, size)
                           for projection in (attn.to_q, attn.to_k, attn.to_v))
                q = _qk_prep(q, attn.norm_q.weight, attn.norm_q.eps, *rotary_emb)
                k = _qk_prep(k, attn.norm_k.weight, attn.norm_k.eps, *rotary_emb)
                sparse = getattr(policy, 'sparse', None)
                if sparse is not None and sparse.wants(attn._freevideo_layer):
                    attended = sparse(q, k, v, attn._freevideo_layer, start).flatten(1)
                else:
                    attended = policy.dense(q, k, v, size ** -.5).flatten(1)
                del q, k, v
                if cpu_outputs:
                    policy.host_copies.to_host(plane[:, channels], attended)
                else:
                    plane[:, channels].copy_(attended)
                del attended
        out = x.new_empty((len(x), attn.to_out[0].out_features))
        if cpu_outputs:
            torch.cuda.current_stream(x.device).synchronize()   # the plane is read back below
        for row in range(0, len(x), projection_chunk if cpu_outputs else TAIL_ROWS):
            rows = slice(row, row + (projection_chunk if cpu_outputs else TAIL_ROWS))
            part = policy.host_copies.to_device(plane[rows], x.device) if cpu_outputs else plane[rows]
            out[rows] = attn.to_out[1](attn.to_out[0](part)).to(out.dtype)
            del part
        return out[None]

    for index, block in enumerate(transformer.transformer_blocks):
        block.attn._freevideo_layer = index
        block.attn.forward = types.MethodType(forward, block.attn)
    return len(transformer.transformer_blocks)


def used(transformer):
    from src.models.hybrid_transform import iter_hybrids
    return next(iter_hybrids(transformer), None) is None
