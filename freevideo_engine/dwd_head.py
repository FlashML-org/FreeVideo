"""The fastest mode's pixel head: frames straight from the last step's features, without the video VAE.

It follows the structure of the no-decode head published with pi-H3 (the last eight
window-attention layers of a video decoder, LakonLab, Apache-2.0): features expand to a
2x2 grid of 2048-wide tokens, eight blocks of window attention (16x16 tokens, five latent
frames, every other block shifted) with eight register tokens per five-frame block, then
a projection to 4x16x16 pixels per token (one frame of 16x16 for each block's first frame).

The memory-lean order: Q/K/V are built only for the windows being processed and the
feed-forward runs in row tiles, so the card holds the weights, a few arrays of the whole
video's tokens and one batch of windows. For a card with less room those arrays are turned in
tiles too, or lie in host memory (LAYOUTS): slower, the same picture to a few levels of 255. Weights are
read from the adapter file when the head runs, after the transformer has been released.
"""
import math

import torch
import torch.nn.functional as F

DIM, HEADS, HEAD_DIM, WINDOW, BLOCK_FRAMES, TIME_SHIFT, LAYERS = 2048, 32, 64, 16, 5, 2, 24
PATCH, TIME_PATCH, CHANNELS = 16, 4, 3
# The head's own output normalization (its pixels are in [-1, 1] before this).
PIXEL_MEAN, PIXEL_STD = (-.03, -.088, -.188), (.458, .448, .45)
PREFIX = 'dwd_pixel_refiner.'
# Ways of laying the head out, tried in this order: a video that is sampled is never given up because its pixels need more
# of the card than there is. Each names where the two arrays of the whole video's tokens lie (the tokens, and what a layer's
# attention adds to them), how many tokens that addition turns at a time (None for all of them), and how many windows
# attend at once. A matrix product of fewer rows can round differently on a card, so the first way, for cards with room,
# keeps the whole one.
ROWS = 8192
LAYOUTS = (('card', 'card', None, 8), ('card', 'card', ROWS, 2), ('card', 'host', ROWS, 2), ('host', 'host', ROWS, 2))


def _rope(frames, height, width, shift, time_shift, device):
    lt = ((torch.arange(frames, device=device) + time_shift) % BLOCK_FRAMES).float()
    ly = ((torch.arange(height, device=device) + shift) % WINDOW).float()
    lx = ((torch.arange(width, device=device) + shift) % WINDOW).float()
    grid = torch.stack(torch.meshgrid((lt + .5) / 5 * 2 - 1, (ly + .5) / WINDOW * 2 - 1, (lx + .5) / WINDOW * 2 - 1,
                                      indexing='ij'), -1).reshape(-1, 3)
    inverse = 1. / 100. ** torch.arange(0, 1, 6 / 48, dtype=torch.float32, device=device)
    angles = (2 * math.pi * grid[:, :, None] * inverse).flatten(1)
    return angles.cos(), angles.sin()


def _rotate(x, cos_sin):
    cos, sin = cos_sin[0][:, None].to(x.dtype), cos_sin[1][:, None].to(x.dtype)
    half = cos.size(-1)
    a, b = x[..., :half], x[..., half:2 * half]
    return torch.cat((a * cos - b * sin, b * cos + a * sin, x[..., 2 * half:]), -1)


def _windows(frames, height, width, shift, time_shift, device):
    """Row ids (windows, tokens) of each window (-1 where none) and the window count per time block."""
    tp = -(-(frames + time_shift) // BLOCK_FRAMES) * BLOCK_FRAMES
    hp, wp = -(-(height + shift) // WINDOW) * WINDOW, -(-(width + shift) // WINDOW) * WINDOW
    ids = torch.full((tp, hp, wp), -1, device=device, dtype=torch.long)
    ids[time_shift:time_shift + frames, shift:shift + height, shift:shift + width] = torch.arange(
        frames * height * width, device=device).view(frames, height, width)
    nt, nh, nw = tp // BLOCK_FRAMES, hp // WINDOW, wp // WINDOW
    ids = ids.view(nt, BLOCK_FRAMES, nh, WINDOW, nw, WINDOW).permute(0, 2, 4, 1, 3, 5).reshape(nt * nh * nw, -1)
    return ids, nt, nh * nw


def _norm(x, weight=None, eps=1e-5):
    return F.rms_norm(x.float(), (x.shape[-1],), weight, eps).to(x.dtype)


def _attention(q, k, v, mask=None):  # (batch, tokens, heads, dim)
    return F.scaled_dot_product_attention(q.transpose(1, 2), k.transpose(1, 2), v.transpose(1, 2),
                                          attn_mask=mask).transpose(1, 2)


def compute_type(device):
    """The head multiplies in BF16; on the CPU in FP32, which processors without BF16 instructions do several times faster."""
    return torch.float32 if torch.device(device).type == 'cpu' else torch.bfloat16


class _Layer:
    def __init__(self, weights, index, device):
        prefix = f'{PREFIX}blocks.{index}.'
        get = lambda name: weights.pop(prefix + name).to(device, compute_type(device))
        self.qkv, self.qkv_bias = get('attn.to_qkv.weight'), get('attn.to_qkv.bias')
        self.out, self.out_bias = get('attn.to_out.weight'), get('attn.to_out.bias')
        self.w1, self.w1_bias, self.w2, self.w2_bias = get('ff.w1.weight'), get('ff.w1.bias'), get('ff.w2.weight'), get('ff.w2.bias')
        self.norm1, self.norm2 = (weights.pop(prefix + name + '.weight').to(device, torch.float32) for name in ('norm1', 'norm2'))
        self.scale1, self.scale2 = get('scale1'), get('scale2')


class Head:
    def __init__(self, weights, device, *, tile=4096, layout=LAYOUTS[0], progress=None):
        """weights: the adapter's tensors whose names start with dwd_pixel_refiner. (consumed). layout: one of LAYOUTS.
        progress: called with the part done, 0 to 1."""
        self.layers = [_Layer(weights, index, device) for index in range(8)]
        get = lambda name: weights.pop(PREFIX + name).to(device, compute_type(device))
        self.registers = get('register_tokens')
        self.expand, self.expand_bias = get('feature_expand.weight'), get('feature_expand.bias')
        self.norm_weight, self.norm_bias = (weights.pop(PREFIX + 'norm_out.' + name).to(device, torch.float32)
                                            for name in ('weight', 'bias'))
        self.project, self.project_bias = get('proj_out.weight'), get('proj_out.bias')
        self.first, self.first_bias = get('first_frame_proj_out.weight'), get('first_frame_proj_out.bias')
        self.device, self.tile, self.dtype = device, tile, compute_type(device)
        self.progress = progress or (lambda part: None)
        self.lay_out(layout)

    def lay_out(self, layout):
        """How the next call lies in memory: one of LAYOUTS."""
        tokens, added, self.rows, self.window_batch = layout
        self.tokens_on, self.added_on = (self.device if place == 'card' else torch.device('cpu') for place in (tokens, added))

    def _layer(self, layer, depth, x, registers, frames, height, width, cache):
        count = frames * height * width
        blocks, per_block = registers.shape[:2]
        shift, time_shift = (WINDOW // 2, TIME_SHIFT) if depth % 2 else (0, 0)
        flat_registers = registers.flatten(0, 1)

        def qkv(rows):
            z = F.linear(_norm(rows, layer.norm1), layer.qkv, layer.qkv_bias).view(-1, HEADS, 3, HEAD_DIM)
            return _norm(z[:, :, 0]), _norm(z[:, :, 1]), z[:, :, 2]
        if (shift, time_shift) not in cache:
            cache[shift, time_shift] = tuple(part.to(self.tokens_on) for part in
                                             _rope(frames, height, width, shift, time_shift, self.device))
        rope = cache[shift, time_shift]

        def take(ids):  # rotary on the tokens only; ids lie where the tokens do
            q, k, v = qkv(x.index_select(0, ids).to(self.device, self.dtype))
            cos_sin = tuple(part.index_select(0, ids).to(self.device) for part in rope)
            return _rotate(q, cos_sin), _rotate(k, cos_sin), v
        gq, gk, gv = qkv(flat_registers)
        # Register tokens attend to their own five-frame block and its registers.
        out_registers = []
        for block in range(blocks):
            a, z = block * BLOCK_FRAMES * height * width, min((block + 1) * BLOCK_FRAMES * height * width, count)
            keys, values = [], []
            for start in range(a, z, 8192):
                _, k, v = take(torch.arange(start, min(start + 8192, z), device=self.tokens_on))
                keys.append(k)
                values.append(v)
            keys.append(gk[block * per_block:(block + 1) * per_block])
            values.append(gv[block * per_block:(block + 1) * per_block])
            out_registers.append(_attention(gq[block * per_block:(block + 1) * per_block][None],
                                            torch.cat(keys)[None], torch.cat(values)[None])[0])
            del keys, values
        out_registers = torch.cat(out_registers).flatten(1)
        # Window attention; a window's keys end with the registers of the time blocks it overlaps.
        key = (shift, time_shift, 'windows')
        if key not in cache:
            ids, nt, per = _windows(frames, height, width, shift, time_shift, self.device)
            spans = [(max(t * BLOCK_FRAMES - time_shift, 0) // BLOCK_FRAMES,
                      (min((t + 1) * BLOCK_FRAMES - time_shift, frames) - 1) // BLOCK_FRAMES) for t in range(nt)]
            register_ids = torch.tensor([[b * per_block + m for b in pair for m in range(per_block)] for pair in spans],
                                        device=self.device)
            register_valid = torch.tensor([[True] * per_block + [p1 != p0] * per_block for p0, p1 in spans],
                                          device=self.device)
            cache[key] = (ids.to(self.tokens_on), register_ids.repeat_interleave(per, 0), register_valid.repeat_interleave(per, 0))
        ids, register_ids, register_valid = cache[key]
        out = torch.zeros(count, HEADS * HEAD_DIM, dtype=x.dtype, device=self.added_on)
        for start in range(0, len(ids), self.window_batch):
            rows = ids[start:start + self.window_batch]
            present = rows >= 0
            flat = rows.clamp(min=0)
            q, k, v = take(flat.reshape(-1))
            tokens = flat.shape[1]
            q, k, v = (t.view(len(rows), tokens, HEADS, HEAD_DIM) for t in (q, k, v))
            picked = register_ids[start:start + self.window_batch]
            k = torch.cat((k, gk[picked]), 1)
            v = torch.cat((v, gv[picked]), 1)
            mask = torch.cat((present.to(self.device), register_valid[start:start + self.window_batch]), 1)
            o = _attention(q, k, v, mask[:, None, None, :]).flatten(2)
            out.index_copy_(0, rows[present].to(self.added_on), o[present.to(self.device)].to(self.added_on, x.dtype))
            self.progress((depth - LAYERS + 8 + min(start + self.window_batch, len(ids)) / len(ids)) / 8 * .97)
            del q, k, v, o
        rows = self.rows or count
        for start in range(0, count, rows):
            added = F.linear(out[start:start + rows].to(self.device, self.dtype), layer.out, layer.out_bias) * layer.scale1
            x[start:start + rows] += added.to(self.tokens_on, x.dtype)
            del added
        del out
        registers = flat_registers + F.linear(out_registers, layer.out, layer.out_bias) * layer.scale1

        def feed_forward(h):
            gate, up = F.linear(_norm(h, layer.norm2), layer.w1, layer.w1_bias).chunk(2, -1)
            return F.linear(F.silu(gate) * up, layer.w2, layer.w2_bias)
        for start in range(0, len(x), self.tile):
            x[start:start + self.tile] += (feed_forward(x[start:start + self.tile].to(self.device, self.dtype)) * layer.scale2).to(self.tokens_on, x.dtype)
        registers = registers + feed_forward(registers) * layer.scale2
        return x, registers.view(blocks, per_block, DIM)

    @torch.no_grad()
    def __call__(self, features, grid):
        """features (frames * h * w, 5376), on the host or the head's device; grid (latent frames, h, w). Float pixels per block."""
        frames, h, w = grid
        height, width = h * 2, w * 2
        x = torch.empty(frames * height * width, DIM, dtype=torch.bfloat16, device=self.tokens_on)
        for a in range(0, len(features), ROWS):
            grown = F.linear(features[a:a + ROWS].to(self.device, self.dtype), self.expand, self.expand_bias).view(-1, DIM)
            at = torch.arange(a, a + len(grown) // 4, device=self.tokens_on)
            frame, row, column = at // (h * w), at // w % h, at % w
            corner = (frame * height + 2 * row) * width + 2 * column           # each feature becomes 2x2 tokens
            x.index_copy_(0, torch.stack((corner, corner + 1, corner + width, corner + width + 1), 1).flatten(),
                          grown.to(self.tokens_on, x.dtype))
        blocks = -(-frames // BLOCK_FRAMES)
        registers = torch.cat((self.registers[0], self.registers.new_zeros(1, DIM))).unsqueeze(0).expand(blocks, -1, -1).contiguous()
        cache = {}
        for depth, layer in enumerate(self.layers, LAYERS - 8):
            x, registers = self._layer(layer, depth, x, registers, frames, height, width, cache)
        for a in range(0, frames, BLOCK_FRAMES):
            c = F.layer_norm(x[a * height * width:(a + BLOCK_FRAMES) * height * width].to(self.device).float(), (DIM,),
                             self.norm_weight, self.norm_bias, 1e-5).to(self.dtype).view(-1, height, width, DIM)
            n = len(c)
            parts = [F.linear(c[:1], self.first, self.first_bias).view(height, width, CHANNELS, 1, PATCH, PATCH).permute(
                3, 2, 0, 4, 1, 5).reshape(1, CHANNELS, height * PATCH, width * PATCH)]
            if n > 1:
                parts.append(F.linear(c[1:], self.project, self.project_bias).view(
                    n - 1, height, width, CHANNELS, TIME_PATCH, PATCH, PATCH).permute(0, 4, 3, 1, 5, 2, 6).reshape(
                    (n - 1) * TIME_PATCH, CHANNELS, height * PATCH, width * PATCH))
            yield torch.cat(parts).float()


def synchronize(device):
    """Wait for the device's queued work (CUDA, MPS); nothing to wait for on the CPU."""
    device = torch.device(device)
    if device.type == 'cuda':
        torch.cuda.synchronize(device)
    elif device.type == 'mps':
        torch.mps.synchronize()


def empty_cache(device):
    """Return the device allocator's cached, unused blocks (CUDA, MPS)."""
    device = torch.device(device)
    if device.type == 'cuda':
        torch.cuda.empty_cache()
    elif device.type == 'mps':
        torch.mps.empty_cache()


class HeadWeights:
    """The head's tensors as read from the adapter file (int8 matrices already turned back), kept on the host by the
    resident worker's model bank between videos (role ROLE): reading and turning them back is CPU work that took
    1.5 s on an idle machine and over 20 s on a busy one, every video. The bank counts them as host memory
    (parameters) and releases them like any other model (to)."""
    def __init__(self, tensors):
        self.tensors = tensors

    def parameters(self):
        return list(self.tensors.values())

    def buffers(self):
        return []

    def to(self, *_args, **_kw):
        self.tensors = {}
        return self


ROLE = 'pixel_head'
# Kept only while the host keeps this much room beside them: the next video's encoder start (as settle counts it).
KEEP_SPARE_BYTES = 8 << 30


def head_weights(adapter, model_cache=None, device=None):
    """(the head's tensors, whether they came from the bank). With a bank on a CUDA card they are taken from it when
    kept for this adapter file, and kept after a read when host memory has room for them beside the next start;
    the caller builds its Head from a copy of the dict, so the kept tensors stay whole."""
    from .fast_tier_runtime import adapter_tensors
    keep = model_cache is not None and device is not None and torch.device(device).type == 'cuda'
    identity = None
    if keep:
        from .resident_models import file_identity, key
        identity = key([file_identity(adapter), PREFIX])
        kept = model_cache.take(ROLE, identity)
        if kept is not None and kept.tensors:
            return kept.tensors, True
    tensors = adapter_tensors(adapter, lambda name: name.startswith(PREFIX))
    if keep:
        size = sum(t.numel() * t.element_size() for t in tensors.values())
        try:
            fits = model_cache.ram_fits(size + KEEP_SPARE_BYTES)
        except Exception:
            fits = False
        if fits:
            model_cache.put(ROLE, identity, HeadWeights(tensors))
    return tensors, False


def out_of_memory(error):
    """Whether the device had no room (CUDA's own error, or the driver's words inside another)."""
    return isinstance(error, torch.cuda.OutOfMemoryError) or (isinstance(error, RuntimeError) and any(
        words in str(error).lower() for words in ('cuda out of memory', 'cuda error: out of memory', 'mps backend out of memory')))


def ways(device):
    """[(device, layout)] the head is tried in, the fastest first: less and less on the card, and the CPU last. A Mac has one
    memory, so laying an array out on its host side gives its card nothing."""
    device = torch.device(device)
    if device.type == 'cpu':
        return [(device, LAYOUTS[0])]
    return ([(device, layout) for layout in LAYOUTS if device.type == 'cuda' or 'host' not in layout]
            + [(torch.device('cpu'), LAYOUTS[1])])


def draw(head, features, grid):
    """uint8 frames (count, height, width, 3) on the CPU, and how many values were not finite."""
    from .decoded_pixels import count_invalid
    device = head.device
    mean = torch.tensor(PIXEL_MEAN, device=device).view(3, 1, 1)
    std = torch.tensor(PIXEL_STD, device=device).view(3, 1, 1)
    latent, h, w = grid
    blocks = -(-latent // BLOCK_FRAMES)
    result = torch.empty(blocks + (latent - blocks) * TIME_PATCH, h * 2 * PATCH, w * 2 * PATCH, CHANNELS, dtype=torch.uint8)
    invalid = done = 0
    for pixels in head(features, grid):
        pixels = pixels * std + mean
        invalid += count_invalid(pixels, 0, done)
        pixels = pixels.nan_to_num(nan=-1., posinf=1., neginf=-1.).clamp(-1, 1)
        result[done:done + len(pixels)] = ((pixels * .5 + .5) * 255).round().byte().permute(0, 2, 3, 1).cpu()
        done += len(pixels)
    if done != len(result):
        raise RuntimeError('The pixel head drew %d of %d frames' % (done, len(result)))
    return result, invalid


def host_bytes(layout, device, tokens):
    """Host memory a layout takes for the arrays of the whole video's tokens, beside the features and the frames."""
    arrays = 2 if torch.device(device).type == 'cpu' else layout[:2].count('host')
    return arrays * tokens * DIM * 2


def render(features, grid, adapter, device, model_cache=None, progress=None):
    """uint8 frames (count, height, width, 3) on the CPU and the head's timings and peak.

    The sampling behind the features took minutes, so a card without room for them ends nothing here: the next of LAYOUTS
    is tried, which needs less of the card, and after the last the CPU draws the video (ways).

    The peak is the CUDA allocator's (reserved and allocated) or, on a Mac, what the Metal driver held at the end
    (unified memory has no separate reserved peak); the CPU reports none. ``model_cache``: the resident worker's
    model bank, which keeps the head's host tensors for the next video (head_weights), and gives up its other models
    before the head is laid out leaner. progress(done, total, seconds): about once a second, in frames.
    """
    import time
    asked = torch.device(device)
    started = time.perf_counter()
    weights, reused = head_weights(adapter, model_cache, asked)
    if asked.type == 'cuda':
        torch.cuda.reset_peak_memory_stats(asked)
    choices = ways(asked)
    head = drawn = None
    short = 0
    tokens = grid[0] * grid[1] * grid[2] * 4
    blocks = -(-grid[0] // BLOCK_FRAMES)
    count, told = blocks + (grid[0] - blocks) * TIME_PATCH, [started]
    def tell(part):
        now = time.perf_counter()
        if progress is not None and now - told[0] >= 1.:
            told[0] = now
            progress(int(count * part), count, round(now - started, 1))
    for at, (on, layout) in enumerate(choices):
        try:
            if head is None or head.device != on:
                head = None
                head = Head(dict(weights), on, progress=tell)
                loaded = time.perf_counter()
            head.lay_out(layout)
            drawn = draw(head, features, grid)
        except (RuntimeError, torch.cuda.OutOfMemoryError) as error:
            if not out_of_memory(error) or at + 1 == len(choices):
                raise
        if drawn is not None:
            break
        # Outside the handler: the error's own frames held the arrays.
        short += 1
        empty_cache(asked)
        if model_cache is not None:
            # Kept models leave the card first, and the host when the next layout puts its arrays there.
            following, layout = choices[at + 1]
            model_cache.make_room(ROLE, model_cache.gpu_budget,
                                  ram_need=(2 << 30) + host_bytes(layout, following, tokens))
    result, invalid = drawn
    synchronize(on)
    report = dict(head_load_seconds=round(loaded - started, 3), head_seconds=round(time.perf_counter() - loaded, 3),
                  frames=len(result), decoded_nonfinite_values=invalid, head_weights_reused=reused,
                  head_device=on.type, head_layout='/'.join(str(part or 'whole') for part in layout), head_memory_retries=short)
    if asked.type == 'cuda':
        report.update(head_peak_reserved_bytes=torch.cuda.max_memory_reserved(asked),
                      head_peak_allocated_bytes=torch.cuda.max_memory_allocated(asked))
    elif asked.type == 'mps':
        report.update(head_driver_bytes=torch.mps.driver_allocated_memory())
    del head, weights
    return result, report
