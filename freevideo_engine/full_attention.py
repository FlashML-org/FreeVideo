"""H3's own attention, every packed row to every other, through the engine's attention kernels.

Head groups bound the work as they do for the hybrid layers. The softmax of one head reads nothing of another, so the
groups change no value of the int8 path; the output plane may live in host memory between the groups and the output
projection. Where the steps between the int8 products are joined (dit_joined), the input is its int8 rows."""
import types

import torch

from . import dit_joined
from .lora_online import shared_down
from .residual import locked_empty


def install(transformer, policy, chunk=0, *, cpu_outputs=False, projection_chunk=1024):
    from src.models.softmax_attention.kernels import _qk_prep
    from .fp8_ops import sliced_projection
    from .head_chunk import TAIL_ROWS, release_readouts

    def host_plane(shape, dtype):
        from .activation_staging import LockedCopies
        key = ('full', shape, dtype)
        if getattr(policy, 'host_output_key', None) != key:
            release_readouts(policy)
            policy.host_outputs = (locked_empty(shape, dtype),)
            policy.host_output_key = key
            policy.host_copies = LockedCopies()
        return policy.host_outputs[0]

    def forward(attn, hidden_states, rotary_emb=None, attention_mask=None):
        ready = isinstance(hidden_states, dit_joined.Rows)
        if attention_mask is not None or not ready and hidden_states.shape[0] != 1:
            raise ValueError('One request is one packed document, without a mask')
        joined = ready or dit_joined.attention_joins(attn, hidden_states)
        x, size = hidden_states if ready else hidden_states[0], attn.head_dim
        if joined:
            from .dit_kernels import norm_turn
            dit_joined.CALLS['attention'] += 1
            x = x if ready else dit_joined.rows_of(x)
        width, step = attn.heads * size, chunk or attn.heads
        plane = None        # one group on the card: what it returns is the plane
        if cpu_outputs:
            plane = host_plane((len(x), width), x.dtype)
        elif not joined or step < attn.heads:
            plane = torch.empty((len(x), width), dtype=x.dtype, device=x.device)
        with shared_down():
            for start in range(0, attn.heads, step):
                end = min(start + step, attn.heads)
                channels = slice(start * size, end * size)
                q, k, v = ((x.product(projection, channels) if joined else sliced_projection(projection, x, channels, None))
                           .view(len(x), end - start, size) for projection in (attn.to_q, attn.to_k, attn.to_v))
                turned = norm_turn if joined else _qk_prep
                q = turned(q, attn.norm_q.weight, attn.norm_q.eps, *rotary_emb)
                k = turned(k, attn.norm_k.weight, attn.norm_k.eps, *rotary_emb)
                sparse = getattr(policy, 'sparse', None)
                emphasis = getattr(policy, 'emphasis', None)
                if emphasis is not None:
                    # What the sparse attention leaves out would count as not looked at: this layer is computed whole.
                    from .emphasis import dense
                    ask = dense(lambda rows, kept, values: policy.dense(q[rows], k if kept is None else k[kept], values, size ** -.5), len(k))
                    attended = emphasis(policy.dense(q, k, v, size ** -.5), v, ask).flatten(1)
                elif sparse is not None and sparse.wants(attn._freevideo_layer):
                    attended = sparse(q, k, v, attn._freevideo_layer, start).flatten(1)
                else:
                    attended = policy.dense(q, k, v, size ** -.5).flatten(1)
                del q, k, v
                if cpu_outputs:
                    policy.host_copies.to_host(plane[:, channels], attended)
                elif plane is None:
                    plane = attended
                else:
                    plane[:, channels].copy_(attended)
                del attended
        out = torch.empty((len(x), attn.to_out[0].out_features), dtype=x.dtype, device=x.device)
        if cpu_outputs:
            torch.cuda.current_stream(x.device).synchronize()   # the plane is read back below
        for row in range(0, len(x), projection_chunk if cpu_outputs else TAIL_ROWS):
            rows = slice(row, row + (projection_chunk if cpu_outputs else TAIL_ROWS))
            part = policy.host_copies.to_device(plane[rows], x.device) if cpu_outputs else plane[rows]
            if joined:
                dit_joined.rows_of(part).product(attn.to_out[0], out=out[rows])
            else:
                out[rows] = attn.to_out[1](attn.to_out[0](part)).to(out.dtype)
            del part
        return out[None]
    forward.takes_rows = True       # the int8 rows of a plane in its place, where attention_joins

    for index, block in enumerate(transformer.transformer_blocks):
        block.attn._freevideo_layer = index
        block.attn.forward = types.MethodType(forward, block.attn)
    return len(transformer.transformer_blocks)


def used(transformer):
    from src.models.hybrid_transform import iter_hybrids
    return next(iter_hybrids(transformer), None) is None
