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
import contextlib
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
TOGETHER = 8            # windows between two looks at the card, however many of them attend at once
LAYOUTS = (('card', 'card', None, TOGETHER), ('card', 'card', ROWS, 2), ('card', 'host', ROWS, 2), ('host', 'host', ROWS, 2))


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
    def __init__(self, weights, device, *, tile=4096, layout=LAYOUTS[0], progress=None, looked=None):
        """weights: the adapter's tensors whose names start with dwd_pixel_refiner. (consumed). layout: one of LAYOUTS.
        progress: called with the part done, 0 to 1. looked(done, left): after every TOGETHER windows, where off_card and fewer may be called."""
        self.layers = [_Layer(weights, index, device) for index in range(8)]
        get = lambda name: weights.pop(PREFIX + name).to(device, compute_type(device))
        self.registers = get('register_tokens')
        self.expand, self.expand_bias = get('feature_expand.weight'), get('feature_expand.bias')
        self.norm_weight, self.norm_bias = (weights.pop(PREFIX + 'norm_out.' + name).to(device, torch.float32)
                                            for name in ('weight', 'bias'))
        self.project, self.project_bias = get('proj_out.weight'), get('proj_out.bias')
        self.first, self.first_bias = get('first_frame_proj_out.weight'), get('first_frame_proj_out.bias')
        self.device, self.tile, self.dtype = device, tile, compute_type(device)
        self.progress, self.looked = progress or (lambda part: None), looked or (lambda done, left: None)
        self.lay_out(layout)

    def lay_out(self, layout):
        """How the next call lies in memory: one of LAYOUTS. What a call that failed left is dropped."""
        tokens, added, self.rows, self.window_batch = layout
        self.tokens_on, self.added_on = (self.device if place == 'card' else torch.device('cpu') for place in (tokens, added))
        self.drop()

    def drop(self):
        """The arrays of the whole video: nowhere else is one of them held, so that they can leave the card between two windows."""
        self.x = self.out = None
        self.cache = {}

    def off_card(self, fits):
        """Between two windows: the arrays of the whole video's tokens lie in host memory from now on, and the bytes that gives back. The numbers
        are made on the card as before, of as many rows at a time, so the picture is the same to the bit. fits(bytes): whether the host has room."""
        host = torch.device('cpu')
        mine = [each for each in (self.x, self.out) if each is not None and each.device != host]
        rest = [each for kept in self.cache.values() for each in kept if each.device != host]
        size = sum(each.numel() * each.element_size() for each in mine)
        # One of them may be made anew for the next layer.
        whole = 0 if self.x is None else self.x.numel() * self.x.element_size()
        if not size or not fits(max(size, 2 * whole if self.added_on != host else whole)):
            return 0
        self.tokens_on = self.added_on = host
        self.x = self.x.to(host)
        self.out = None if self.out is None else self.out.to(host)
        for key, kept in self.cache.items():
            # Of the windows only the tokens' numbers are looked up where the tokens are.
            self.cache[key] = (kept[0].to(host), *kept[1:]) if 'windows' in key else tuple(each.to(host) for each in kept)
        del mine, rest
        return size

    def fewer(self):
        """Fewer windows and rows at once from the next one on. False: it is at the smallest."""
        rows, together = LAYOUTS[-1][2:]
        if (self.rows, self.window_batch) == (rows, together):
            return False
        self.rows, self.window_batch = rows, together
        return True

    def _layer(self, layer, depth, registers, frames, height, width):
        count = frames * height * width
        blocks, per_block = registers.shape[:2]
        shift, time_shift = (WINDOW // 2, TIME_SHIFT) if depth % 2 else (0, 0)
        flat_registers = registers.flatten(0, 1)

        def qkv(rows):
            z = F.linear(_norm(rows, layer.norm1), layer.qkv, layer.qkv_bias).view(-1, HEADS, 3, HEAD_DIM)
            return _norm(z[:, :, 0]), _norm(z[:, :, 1]), z[:, :, 2]
        if (shift, time_shift) not in self.cache:
            self.cache[shift, time_shift] = tuple(part.to(self.tokens_on) for part in
                                             _rope(frames, height, width, shift, time_shift, self.device))

        def take(ids):  # rotary on the tokens only; ids lie where the tokens do
            q, k, v = qkv(self.x.index_select(0, ids).to(self.device, self.dtype))
            cos_sin = tuple(part.index_select(0, ids).to(self.device) for part in self.cache[shift, time_shift])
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
        if key not in self.cache:
            ids, nt, per = _windows(frames, height, width, shift, time_shift, self.device)
            spans = [(max(t * BLOCK_FRAMES - time_shift, 0) // BLOCK_FRAMES,
                      (min((t + 1) * BLOCK_FRAMES - time_shift, frames) - 1) // BLOCK_FRAMES) for t in range(nt)]
            register_ids = torch.tensor([[b * per_block + m for b in pair for m in range(per_block)] for pair in spans],
                                        device=self.device)
            register_valid = torch.tensor([[True] * per_block + [p1 != p0] * per_block for p0, p1 in spans],
                                          device=self.device)
            self.cache[key] = (ids.to(self.tokens_on), register_ids.repeat_interleave(per, 0), register_valid.repeat_interleave(per, 0))
            del ids
        _, register_ids, register_valid = self.cache[key]
        windows, start = len(register_ids), 0
        self.out = torch.zeros(count, HEADS * HEAD_DIM, dtype=self.x.dtype, device=self.added_on)
        while start < windows:
            # Where the arrays lie and how many windows attend at once may change after any of them (looked).
            end = min(start + self.window_batch, windows)
            rows = self.cache[key][0][start:end]
            present = rows >= 0
            flat = rows.clamp(min=0)
            q, k, v = take(flat.reshape(-1))
            tokens = flat.shape[1]
            q, k, v = (t.view(len(rows), tokens, HEADS, HEAD_DIM) for t in (q, k, v))
            picked = register_ids[start:end]
            k = torch.cat((k, gk[picked]), 1)
            v = torch.cat((v, gv[picked]), 1)
            mask = torch.cat((present.to(self.device), register_valid[start:end]), 1)
            o = _attention(q, k, v, mask[:, None, None, :]).flatten(2)
            self.out.index_copy_(0, rows[present].to(self.added_on), o[present.to(self.device)].to(self.added_on, self.x.dtype))
            self.progress((depth - LAYERS + 8 + end / windows) / 8 * .97)
            del q, k, v, o, rows, present, flat, picked, mask
            if end // TOGETHER > start // TOGETHER:
                # Groups of as many windows take the same time, however they are cut.
                self.looked(end // TOGETHER, (windows - end + (LAYERS - 1 - depth) * windows) / TOGETHER)
            start = end
        x, rows = self.x, self.rows or count
        for start in range(0, count, rows):
            added = F.linear(self.out[start:start + rows].to(self.device, self.dtype), layer.out, layer.out_bias) * layer.scale1
            x[start:start + rows] += added.to(self.tokens_on, x.dtype)
            del added
        self.out = None
        registers = flat_registers + F.linear(out_registers, layer.out, layer.out_bias) * layer.scale1

        def feed_forward(h):
            gate, up = F.linear(_norm(h, layer.norm2), layer.w1, layer.w1_bias).chunk(2, -1)
            return F.linear(F.silu(gate) * up, layer.w2, layer.w2_bias)
        for start in range(0, len(x), self.tile):
            x[start:start + self.tile] += (feed_forward(x[start:start + self.tile].to(self.device, self.dtype)) * layer.scale2).to(self.tokens_on, x.dtype)
        registers = registers + feed_forward(registers) * layer.scale2
        return registers.view(blocks, per_block, DIM)

    @torch.no_grad()
    def __call__(self, features, grid):
        """features (frames * h * w, 5376), on the host or the head's device; grid (latent frames, h, w). Float pixels per block."""
        frames, h, w = grid
        height, width = h * 2, w * 2
        self.drop()
        x = self.x = torch.empty(frames * height * width, DIM, dtype=torch.bfloat16, device=self.tokens_on)
        for a in range(0, len(features), ROWS):
            grown = F.linear(features[a:a + ROWS].to(self.device, self.dtype), self.expand, self.expand_bias).view(-1, DIM)
            at = torch.arange(a, a + len(grown) // 4, device=self.tokens_on)
            frame, row, column = at // (h * w), at // w % h, at % w
            corner = (frame * height + 2 * row) * width + 2 * column           # each feature becomes 2x2 tokens
            x.index_copy_(0, torch.stack((corner, corner + 1, corner + width, corner + width + 1), 1).flatten(),
                          grown.to(self.tokens_on, x.dtype))
        blocks = -(-frames // BLOCK_FRAMES)
        registers = torch.cat((self.registers[0], self.registers.new_zeros(1, DIM))).unsqueeze(0).expand(blocks, -1, -1).contiguous()
        del x
        for depth, layer in enumerate(self.layers, LAYERS - 8):
            registers = self._layer(layer, depth, registers, frames, height, width)
        x = self.x
        self.drop()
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


def _jump(picture, top, left, side):
    """How much more a picture (height, width, channels) changes over the rim of a square than one pixel further out and further in,
    each colour by itself: a square may be as bright as what is around it."""
    jumps = []
    for field, start, across in ((picture, top, left), (picture.swapaxes(0, 1), left, top)):
        for edge, step in ((start, 1), (start + side - 1, -1)):
            if 0 <= edge - 2 * step < field.shape[0]:
                out, rim, inside, further = (field[edge + n * step, across:across + side].astype('float32') for n in (-1, 0, 1, -2))
                jumps.append(abs(rim - out).mean() - (abs(out - further).mean() + abs(rim - inside).mean()) / 2)
    return sum(jumps) / len(jumps)


def _spread(rim):
    """What runs evenly from the values around a square (side + 2, side + 2, channels) to its inside: each value is the mean of
    the four beside it (Laplace's equation, solved by sines)."""
    import numpy as np
    side = len(rim) - 2
    n = np.arange(1, side + 1)
    sine = np.sqrt(2 / (side + 1)) * np.sin(np.pi * np.outer(n, n) / (side + 1))
    root = 2 - 2 * np.cos(np.pi * n / (side + 1))
    given = np.zeros((rim.shape[2], side, side))
    given[:, 0] += rim[0, 1:-1].T
    given[:, -1] += rim[-1, 1:-1].T
    given[:, :, 0] += rim[1:-1, 0].T
    given[:, :, -1] += rim[1:-1, -1].T
    return (sine @ (sine @ given @ sine / (root[:, None] + root)) @ sine).transpose(1, 2, 0)


def _steps(picture, side, band):
    """The step in colour from outside into every square of the grid over each of its four sides, from what is `band` pixels wide
    along them: (rows, columns, 4, channels), NaN where the frame ends."""
    import numpy as np
    height, width = picture.shape[0] // side, picture.shape[1] // side
    steps = np.full((height, width, 4, picture.shape[2]), np.nan, np.float32)
    for across, field in enumerate((picture, picture.swapaxes(0, 1))):
        lines, along = field.shape[0] // side, field.shape[1] // side
        squares = field[:lines * side, :along * side].reshape(lines, side, along, side, -1)
        head, foot = squares[:, :band].mean((1, 3)), squares[:, -band:].mean((1, 3))
        out = steps if across == 0 else steps.swapaxes(0, 1)
        out[1:, :, 2 * across], out[:-1, :, 2 * across + 1] = head[1:] - foot[:-1], foot[:-1] - head[1:]
    return steps


def _alike(steps):
    """Of steps over the sides of a square (..., sides, channels): the least of them along the colour they share."""
    import numpy as np
    colour = np.nanmean(steps, -2, keepdims=True)
    return np.nanmin((steps * colour / np.linalg.norm(colour, axis=-1, keepdims=True).clip(1e-6)).sum(-1), -1)


def _moved(first, second, trusted, top, left, side, reach, every=1):
    """Where the second frame agrees best with the first around a square: how far apart they are there, (down, right), and the tone
    between them; None where nothing around it can be trusted. `every`: of so many pixels one is looked at."""
    import numpy as np
    height, width = first.shape[:2]
    y0, y1, x0, x1 = max(0, top - reach), min(height, top + side + reach), max(0, left - reach), min(width, left + side + reach)
    rows, columns = (found[::every] for found in np.nonzero(trusted[y0:y1, x0:x1]))
    if not len(rows):
        return None
    ways = sorted(((down, right) for down in range(max(-reach, -y0), min(reach, height - y1) + 1)
                   for right in range(max(-reach, -x0), min(reach, width - x1) + 1)), key=lambda way: abs(way[0]) + abs(way[1]))
    places = (rows + y0) * width + columns + x0
    here, there = first.reshape(height * width, -1)[places].astype(np.float32), second.reshape(height * width, -1)
    apart, tones = [], []
    for at in range(0, len(ways), 32):
        field = here - there[places + np.array([down * width + right for down, right in ways[at:at + 32]])[:, None]]
        tone = field.mean(1)
        apart.append(abs(field - tone[:, None]).mean((1, 2)) + abs(tone).mean(1) / 4)
        tones.append(tone)
    apart = np.concatenate(apart)
    best = int(apart.argmin())      # the nearest of equal ones: they are in that order
    return float(apart[best]), ways[best], np.concatenate(tones)[best]


# A square is off by one colour along all four sides, this many times what is left between the two frames around it, and by this much of
# 255. Where more than REST_MOST is left the frame after shows something else there, a caption for one.
OFF, OFF_LEAST, REST_MOST = 3., 1.5, 8.


def off_colour(first, second, side, reach=8, band=4):
    """The (row, column) of squares of the first frame that are off by one colour as a whole. A size does not tell them all
    (fast_tier_runtime.left_large). What belongs in the picture is off along one side or two, or does not agree around it either."""
    import numpy as np
    steps = _steps(first, side, band)
    # Those off all around while nothing is moved yet, which costs next to nothing: a dozen of a thousand.
    likely = (_alike(steps - _steps(second, side, band)) > OFF_LEAST) & (_alike(steps) > 0)
    found = []
    height, width = first.shape[:2]
    for row, column in np.argwhere(likely).tolist():
        top, left = row * side, column * side
        trusted = np.zeros((height, width), bool)
        trusted[max(0, top - reach):top + side + reach, max(0, left - reach):left + side + reach] = True
        trusted[top:top + side, left:left + side] = False
        rest, (down, right), _tone = _moved(first, second, trusted, top, left, side, reach, every=3)
        if rest > REST_MOST:
            continue
        def between(y0, y1, x0, x1):
            y0, y1, x0, x1 = max(y0, 0, -down), min(y1, height, height - down), max(x0, 0, -right), min(x1, width, width - right)
            if y0 < y1 and x0 < x1:
                return (first[y0:y1, x0:x1].astype(np.float32) - second[y0 + down:y1 + down, x0 + right:x1 + right]).mean((0, 1))
        bottom, end = top + side, left + side
        sides = [(between(*inside), between(*outside)) for inside, outside in (
            ((top, top + band, left, end), (top - band, top, left, end)), ((bottom - band, bottom, left, end), (bottom, bottom + band, left, end)),
            ((top, bottom, left, left + band), (top, bottom, left - band, left)), ((top, bottom, end - band, end), (top, bottom, end, end + band)))]
        sides = np.array([inside - outside for inside, outside in sides if inside is not None and outside is not None])
        if len(sides) < 2:
            continue
        off = float(_alike(sides))
        if off > OFF_LEAST and off > OFF * max(rest, .5):
            found.append((row, column))
    return found


def _fill(first, second, large, side, reach, gain=0.):
    """Fills the squares `large` of one frame from the frame after it, in place, and says how many: those whose rim then stands out
    less, by more than `gain`."""
    import numpy as np
    height, width = first.shape[:2]
    trusted = np.ones((height, width), bool)
    for row, column in large:
        trusted[row * side:(row + 1) * side, column * side:(column + 1) * side] = False
    count = 0
    for row, column in large:
        top, left = row * side, column * side
        found = _moved(first, second, trusted, top, left, side, reach)
        if found is None:
            continue
        _rest, (down, right), tone = found
        square = first[top:top + side, left:left + side]
        as_drawn, stood_out = square.copy(), _jump(first, top, left, side)
        taken = second[top + down:top + down + side, left + right:left + right + side] + tone
        square[:] = taken.clip(0, 255).round()
        if _jump(first, top, left, side) >= stood_out - gain:
            square[:] = as_drawn
            continue
        rim = np.zeros((side + 2, side + 2, first.shape[2]), np.float32)
        y0, y1 = max(0, top - 1, -down), min(height, top + side + 1, height - down)
        x0, x1 = max(0, left - 1, -right), min(width, left + side + 1, width - right)
        rim[y0 - top + 1:y1 - top + 1, x0 - left + 1:x1 - left + 1] = np.where(
            trusted[y0:y1, x0:x1, None], first[y0:y1, x0:x1].astype(np.float32) - second[y0 + down:y1 + down, x0 + right:x1 + right] - tone, 0)
        square[:] = (taken + _spread(rim)).clip(0, 255).round()
        trusted[top:top + side, left:left + side] = True
        count += 1
    return count


# A strong square shows faintly in the second frame too, at the same place. It is mended there first where that takes this much of 255
# off its rim, or it would come into the first with what is taken.
CARRIED = 1.


def filled(frames, large, side=2 * PATCH, reach=8):
    """Fills squares of the first frame from the second, in place, and says how many.

    `large`: the (row, column) of the patches fast_tier_runtime.left_large names; to them come those that off_colour sees. The frame
    after, a twenty-fourth of a second later, shows the same place as it should be: what is taken from it is moved by up to `reach`
    pixels, and its tone by a constant, to where the frame around the square agrees best. A square stays as it is where that makes its
    rim stand out more. In a filled one what still differs along the rim (light that falls off across the square) is spread over it, so
    that no edge is left. Nothing but these squares is changed, in the second frame neither (CARRIED).
    """
    if len(frames) < 2:
        return 0
    # As they are, a byte a colour: only the few places looked at are turned into numbers with a fraction, not whole frames.
    first, second = (frames[n].numpy().copy() for n in (0, 1))
    large = list(dict.fromkeys([tuple(at) for at in large] + off_colour(first, second, side, reach)))
    if not large:
        return 0
    if len(frames) > 2 and _fill(second, frames[2].numpy(), large, side, reach, CARRIED):
        frames[1] = torch.from_numpy(second)
    count = _fill(first, second, large, side, reach)
    if count:
        frames[0] = torch.from_numpy(first)
    return count


def host_bytes(layout, device, tokens):
    """Host memory a layout takes for the arrays of the whole video's tokens, beside the features and the frames."""
    arrays = 2 if torch.device(device).type == 'cpu' else layout[:2].count('host')
    return arrays * tokens * DIM * 2


def host_has(size, model_cache=None):
    """Whether host memory takes `size` bytes more and keeps room to work in. What cannot be read is no."""
    try:
        if model_cache is not None:
            return bool(model_cache.ram_fits(size + (2 << 30)))
        from .system import system_memory
        said = system_memory()
        room = [said[name] for name in ('available_bytes', 'commit_available_bytes') if type(said.get(name)) is int]
        return bool(room) and min(room) >= size + (2 << 30)
    except Exception:
        return False


def render(features, grid, adapter, device, model_cache=None, progress=None, give_way=None):
    """uint8 frames (count, height, width, 3) on the CPU and the head's timings and peak.

    The sampling behind the features took minutes, so a card without room for them ends nothing here: the next of LAYOUTS
    is tried, which needs less of the card, and after the last the CPU draws the video (ways).

    The peak is the CUDA allocator's (reserved and allocated) or, on a Mac, what the Metal driver held at the end
    (unified memory has no separate reserved peak); the CPU reports none. ``model_cache``: the resident worker's
    model bank, which keeps the head's host tensors for the next video (head_weights), and gives up its other models
    before the head is laid out leaner. progress(done, total, seconds): about once a second, in frames. give_way(bytes): models
    nobody uses now leave the card. Where other programs take the card meanwhile they go first, then the head's own arrays
    (off_card), then it works in smaller pieces (decode._Way, room.pace).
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
    class Own:
        fewer = staticmethod(lambda: head.fewer())
    def off_card(over):
        moved = head.off_card(lambda size: host_has(size, model_cache))
        empty_cache(asked)
        return moved
    from .decode import _Way
    with _Way(give_way, Own, smallest=False, give=off_card) if asked.type == 'cuda' else contextlib.nullcontext() as way:
        def looked(done, left):
            # The first windows of all also warm the card up.
            way.room.beat('decode', done, 'windows', fresh=way.done == 0, left=left, lost=time.perf_counter() - started)
            way.done += 1
        for at, (on, layout) in enumerate(choices):
            if way is not None and on.type == 'cuda' and choices[at + 1][0].type != 'cuda':
                # After this only the CPU is left, which takes many times longer: no limit of ours sends the video there.
                way.room.let_go()
            try:
                if head is None or head.device != on:
                    head = None
                    head = Head(dict(weights), on, progress=tell, looked=looked if on.type == 'cuda' else None)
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
            head.drop() if head is not None else None
            empty_cache(asked)
            if model_cache is not None:
                # Kept models leave the card first, and the host when the next layout puts its arrays there.
                following, layout = choices[at + 1]
                model_cache.make_room(ROLE, model_cache.gpu_budget,
                                      ram_need=(2 << 30) + host_bytes(layout, following, tokens))
        gave = way.report() if way is not None else {}
    result, invalid = drawn
    synchronize(on)
    report = dict(head_load_seconds=round(loaded - started, 3), head_seconds=round(time.perf_counter() - loaded, 3),
                  frames=len(result), decoded_nonfinite_values=invalid, head_weights_reused=reused,
                  head_device=on.type, head_layout='/'.join(str(part or 'whole') for part in layout), head_memory_retries=short, **gave)
    if asked.type == 'cuda':
        report.update(head_peak_reserved_bytes=torch.cuda.max_memory_reserved(asked),
                      head_peak_allocated_bytes=torch.cuda.max_memory_allocated(asked))
    elif asked.type == 'mps':
        report.update(head_driver_bytes=torch.mps.driver_allocated_memory())
    del head, weights
    return result, report
