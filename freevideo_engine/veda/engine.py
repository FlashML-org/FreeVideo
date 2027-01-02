"""One block-sparse attention call: gather the heads into tile order, score the video tiles, keep the best, run the kernel
over what is kept, and put the rows back."""
import torch

from . import predictor, selection, tiling
from ..residual import locked_copy

# Bounds of one tile-ordered copy of a group of heads; four of them are alive at once.
CHUNK_SHARE = 8             # of the free memory
MIN_CHUNK_BYTES = 128 * 2**20
MAX_CHUNK_BYTES = 1024 * 2**20
DEFAULT_CHUNK_BYTES = 256 * 2**20
WORKING_SET_SHARE = 6       # of the call's own output: a card with room to spare does not make the group grow


class Stats:
    """What the sparse calls computed: counted on the card, read once at the end of a pass."""

    def __init__(self):
        self.kept = self.work = None
        self.video_pairs, self.dense_work = 0, 0.

    def add(self, keep, layout):
        heads, kept = keep.shape[0], keep.sum()
        work = kept + heads * layout.n_global_tiles * (layout.n_tiles + layout.n_video_tiles)
        self.kept = kept if self.kept is None else self.kept + kept
        self.work = work if self.work is None else self.work + work
        self.video_pairs += heads * layout.n_video_tiles ** 2
        self.dense_work += heads * (layout.seq_len / tiling.TILE_SIZE) ** 2

    def kept_fraction(self):
        """Kept share of the pairs of video tiles."""
        return None if self.kept is None else float(self.kept) / self.video_pairs

    def compute_fraction(self):
        """Share of the work of full attention, over all rows."""
        return None if self.work is None else min(1., float(self.work) / self.dense_work)


class VedaEngine:
    def __init__(self, bundle, budget, kernel, device):
        self.bundle, self.budget, self.kernel, self.device = bundle, budget, kernel, device
        self.stats, self.layouts = Stats(), {}
        self.pinned = device.type == 'cuda'

    def plan_for(self, spec):
        return self.bundle.plans.select(spec.target.grid)

    def layout(self, spec, shape):
        key = (spec, shape)
        if key not in self.layouts:
            self.layouts[key] = tiling.build_tile_layout([tiling.TiledSpan(spec.target.start, spec.target.grid, shape)],
                                                         spec.seq_len, self.device)
        return self.layouts[key]

    def weights(self, layer, heads):
        """Projections of these heads on the device; the host copy stays."""
        result = []
        for held in (self.bundle.proj_q, self.bundle.proj_k):
            if self.pinned and not held[layer].is_pinned():
                try:
                    held[layer] = locked_copy(held[layer])
                except RuntimeError:
                    self.pinned = False
            result.append(held[layer][heads].to(self.device, non_blocking=True))
        return result

    def chunk_bytes(self):
        if self.device.type != 'cuda':
            return DEFAULT_CHUNK_BYTES
        from .. import room
        return int(min(max(room.free(self.device, torch=torch) // CHUNK_SHARE, MIN_CHUNK_BYTES), MAX_CHUNK_BYTES))

    @torch.no_grad()
    def attention(self, q, k, v, layer, spec, plan, heads):
        """[rows, heads, size] after the norms and the rotation, the same out. `heads` is the slice of the layer's heads that
        q, k and v hold, and `plan` numbers them from 0."""
        rows, count, size = q.shape
        dtype = q.dtype
        if dtype not in self.kernel.DTYPES:
            q, k, v = (x.to(self.kernel.DTYPES[0]) for x in (q, k, v))
        out = q.new_empty(rows + 1, count, size)    # The last row takes what padding writes.
        proj_q, proj_k = self.weights(layer, heads)
        limit = self.chunk_bytes()
        for group in plan.head_groups(layer, self.device):
            layout = self.layout(spec, group.shape)
            blocks = selection.column_blocks(layout, self.budget, selection.Budget(ratio=1.))
            per_head = layout.num_slots * size * q.element_size()
            step = min(max(1, limit // per_head), max(1, out.numel() * out.element_size() // (per_head * WORKING_SET_SHARE)))
            for part in group.heads.split(step):
                q_t, k_t = tiling.gather_tiles(q, layout, part), tiling.gather_tiles(k, layout, part)
                scores = predictor.tile_logits(predictor.pool_video_tiles(q_t, layout), predictor.pool_video_tiles(k_t, layout),
                                               proj_q.index_select(0, part), proj_k.index_select(0, part))
                index, keep = selection.select(scores, layout, blocks)
                del scores
                self.stats.add(keep, layout)
                mask = selection.block_mask(index, keep, layout)
                del index, keep
                v_t = tiling.gather_tiles(v, layout, part)
                o_t = self.kernel.blocks(q_t, k_t, v_t, mask, layout)
                del q_t, k_t, v_t, mask
                tiling.scatter_tiles_(out, o_t, layout, part)
                del o_t
        out = out[:rows]
        return out if out.dtype == dtype else out.to(dtype)
