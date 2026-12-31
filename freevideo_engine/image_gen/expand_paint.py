"""The pixels of a picture made larger (expand.py says what is asked for and at what size): what the model is shown, and how what
it painted is laid around the picture."""
import secrets

import numpy as np
from PIL import Image, ImageFilter

from .. import picture_size
from .expand import LEAST_PIXELS, NOTHING_PAINTED, WORDS, canvas, place, stages

GREY = (128, 128, 128)
TRIES = 3
UNPAINTED = .2                  # of the new area; painted ones measured 0 to .05, the others .7 and more
BROKEN = .1                     # of the picture's sides: things that do not meet are seen from .14 on, the others measured .07 and less


def shown(picture, frame, made):
    """What the model is given: the frame at the canvas's size, grey around the picture."""
    box = place(frame, picture.size, made)
    out = Image.new('RGB', made, GREY)
    out.paste(fitted(picture, box), box[:2])
    return out


def fitted(picture, box):
    size = box[2] - box[0], box[3] - box[1]
    return picture if picture.size == size else picture_size.resize(picture, size, Image.Resampling.LANCZOS)


def unpainted(painted, picture, box):
    """The share left as one flat colour that does not go on from the picture, of the new area or, when it is more, of what
    lies along the picture's sides; 0 for one that is painted. About one in fifteen comes back like that, with the picture itself in its place."""
    array, old = np.asarray(painted, np.float32), np.asarray(picture, np.float32)
    down, across = array.shape[0] // 32, array.shape[1] // 32
    blocks = array[:down * 32, :across * 32].reshape(down, 32, across, 32, 3)
    mean, spread = blocks.mean((1, 3)), blocks.std((1, 3)).max(-1)
    ys, xs = np.mgrid[0:down, 0:across] * 32
    new = (xs + 32 <= box[0]) | (xs >= box[2]) | (ys + 32 <= box[1]) | (ys >= box[3])
    still = mean[new & (spread < 2.5)]
    if not len(still):
        return 0.
    colour = np.median(still, 0)
    edge = np.concatenate([part.reshape(-1, 3) for part in (old[:8], old[-8:], old[:, :8], old[:, -8:])])
    goes_on = (np.abs(edge - colour).max(-1) < 24).mean() > .02         # a white wall or a black sky
    whole = 0. if goes_on else float((np.abs(still - colour).max(-1) < 6).sum() / new.sum())
    return max(whole, _breaks(array, old, box))


def _breaks(array, old, box):
    """Along the picture's sides, 32 pixels at a time: how many of them have one flat colour next to them that is not theirs.
    Snow at the foot of a picture does not make plain white beside its trees a sequel."""
    pieces = wrong = 0
    for turned in (False, True):        # left and right, then the same with the pictures on their side
        a, o = (array.swapaxes(0, 1), old.swapaxes(0, 1)) if turned else (array, old)
        x0, y0, x1, y1 = (box[1], box[0], box[3], box[2]) if turned else box
        for beyond, own in ((a[:, max(0, x0 - 40):max(0, x0 - 8)], o[:, :8]), (a[:, x1 + 8:x1 + 40], o[:, -8:])):       # 8 off: the picture may be a little out of place
            if beyond.shape[1] < 16:
                continue
            for y in range(0, y1 - y0 - 31, 32):
                there, here = beyond[y0 + y:y0 + y + 32].reshape(-1, 3), own[y:y + 32].reshape(-1, 3)
                pieces += 1
                wrong += bool(there.std(0).max() < 2.5 and np.abs(there.mean(0) - here.mean(0)).max() > 24)
    return wrong / pieces if pieces else 0.


def offset(painted, picture, box):
    """How the picture is off in what was painted, as (stretch, shift) across and down: Gauss-Newton on brightness, coarse
    to fine, begun from several sizes, for one in six comes back a twentieth to a tenth larger or smaller. None when it is
    too far off to be told, and then nothing is moved."""
    width, height = box[2] - box[0], box[3] - box[1]
    if min(width, height) < 64:
        return None
    soft, found = ImageFilter.GaussianBlur(1), None
    there, own = painted.convert('L').crop(box), picture.convert('L')
    for k in (16, 8, 4, 2):       # the full size would take four times as long and move it by a fifth of a pixel at most
        size = width // k, height // k
        if min(size) < 24:
            continue
        wanted, got = (np.asarray(picture_size.resize(one, size, Image.Resampling.BOX).filter(soft), np.float64) for one in (own, there))
        starts = [np.array((s, 0., s, 0.)) for s in (0., .05, -.05, .1, -.1)] if found is None else [found]
        tried = [one for one in (_steps(wanted, got, k, start) for start in starts) if one is not None]
        if not tried:
            return None
        found = min(tried, key=lambda one: one[1])[0]
    if found is None or max(abs(found[0]), abs(found[2])) > .15 or max(abs(found[1]) / width, abs(found[3]) / height) > .08:
        return None
    return tuple(float(v) for v in found)


def _steps(wanted, got, k, found):
    """(the offset ``found`` led to, what is left of the difference) on pictures made ``k`` times smaller, or None."""
    found, size = found.copy(), (wanted.shape[1], wanted.shape[0])
    slope_y, slope_x = np.gradient(got)
    ys, xs = np.mgrid[0:size[1], 0:size[0]]
    u, v = (xs - size[0] / 2) / size[0], (ys - size[1] / 2) / size[1]
    inner = (slice(4, -4), slice(4, -4))
    for _ in range(12):
        fx, fy = xs + found[0] * u * size[0] + found[1] / k, ys + found[2] * v * size[1] + found[3] / k
        x0 = np.floor(fx).astype(int).clip(0, size[0] - 2)
        y0 = np.floor(fy).astype(int).clip(0, size[1] - 2)
        tx, ty = (fx - x0).clip(0, 1), (fy - y0).clip(0, 1)

        def at(a):
            return ((a[y0, x0] * (1 - tx) + a[y0, x0 + 1] * tx) * (1 - ty)
                    + (a[y0 + 1, x0] * (1 - tx) + a[y0 + 1, x0 + 1] * tx) * ty)

        along, down = at(slope_x), at(slope_y)
        slopes = np.stack([along * u * size[0], along / k, down * v * size[1], down / k], -1)[inner].reshape(-1, 4)
        rest = (wanted - at(got))[inner].ravel()
        rest = rest - np.median(rest)
        left = float(np.abs(rest).mean())
        weight = 1 / (1 + (rest / (1.5 * np.median(np.abs(rest)) + 1e-3)) ** 2)      # what was painted otherwise counts little
        step = np.linalg.solve((slopes * weight[:, None]).T @ slopes + np.eye(4) * 1e-6, (slopes * weight[:, None]).T @ rest)
        if not np.isfinite(step).all():
            return None
        found += step
        if np.abs(step * (size[0] * k, 1, size[1] * k, 1)).max() < .01:
            break
    return found, left


def moved(painted, frame, picture, off, box, pad=256):
    """What was painted at the frame's size, moved by ``off`` where the picture stands. From there to the frame's edge the
    move fades to nothing, so no edge is left empty."""
    size = frame['width'], frame['height']
    across, down = size[0] / painted.width, size[1] / painted.height
    if across < 1 or down < 1:      # made smaller: by averaging, then only moved
        painted = picture_size.resize(painted, size, Image.Resampling.LANCZOS)
        kx, ky = across, down
    else:
        kx = ky = 1.
    a, b, c, d = off or (0., 0., 0., 0.)

    def stops(start, length, full, low, high, grow, shift, k, last):
        """(place in the frame, place in what was painted): from edge to edge by way of the picture's two sides."""
        half = grow * (high - low) / 2
        inside = [(start, (low + shift - half) * k), (start + length, (high + shift + half) * k)]
        return [(0, 0.)] * (start > 0) + inside + [(full, last)] * (start + length < full)

    xs = stops(frame['x'], picture[0], size[0], box[0], box[2], a, b, kx, float(painted.width))
    ys = stops(frame['y'], picture[1], size[1], box[1], box[3], c, d, ky, float(painted.height))
    if all(abs(at - there) < 1e-3 for at, there in (*xs, *ys)) and painted.size == size:
        return painted
    wide = Image.fromarray(np.pad(np.asarray(painted), ((pad, pad), (pad, pad), (0, 0)), 'edge'))
    mesh = [((x0, y0, x1, y1), tuple(v + pad for v in (u0, v0, u0, v1, u1, v1, u1, v0)))
            for (x0, u0), (x1, u1) in zip(xs, xs[1:]) for (y0, v0), (y1, v1) in zip(ys, ys[1:])]
    return wide.transform(size, Image.Transform.MESH, mesh, Image.Resampling.BICUBIC)


def _mean(line, r):
    """A running mean of 2r+1 rows, the ends repeated."""
    total = np.pad(line, ((r + 1, r), (0, 0)), mode='edge').cumsum(0)
    return (total[2 * r + 1:] - total[:-2 * r - 1]) / (2 * r + 1)


def _median(line, r):
    """A running median of 2r+1 rows, seventeen of them looked at."""
    r = max(8, r)
    wide = np.pad(line, ((r, r), (0, 0)), mode='edge')
    return np.median(np.stack([wide[at:at + len(line)] for at in np.linspace(0, 2 * r, 17).astype(int)]), 0).astype(np.float32)


def spread(size, box, sides, cells=256):
    """``sides`` (a colour for each pixel along the left, right, top and bottom of ``box``) carried on over the whole frame as
    evenly as it goes, like a sheet held at the box and free at the frame's edge. Solved small, coarse to fine: a grid of about
    ``cells`` along the frame's longer side."""
    (W, H), (x0, y0, x1, y1) = size, box
    k = max(1., max(size) / cells)
    grids = [(max(2, round(W / k)), max(2, round(H / k)))]
    while min(grids[-1]) >= 16:
        grids.append(tuple((n + 1) // 2 for n in grids[-1]))
    field = None
    for w, h in reversed(grids):
        xs, ys = (np.arange(w) + .5) * W / w, (np.arange(h) + .5) * H / h
        held = ((xs >= x0) & (xs < x1))[None] & ((ys >= y0) & (ys < y1))[:, None]
        held[min(h - 1, int((y0 + y1) / 2 * h / H)), min(w - 1, int((x0 + x1) / 2 * w / W))] = True      # a box smaller than a cell
        far = float(W + H)
        near = np.stack(np.broadcast_arrays(xs[None] - x0 if x0 else far, x1 - xs[None] if x1 < W else far,
                                            ys[:, None] - y0 if y0 else far, y1 - ys[:, None] if y1 < H else far, held)[:4]).argmin(0)
        down, across = (ys - y0).astype(int).clip(0, y1 - y0 - 1), (xs - x0).astype(int).clip(0, x1 - x0 - 1)
        whole = (h, w, 3)
        own = np.choose(near[..., None], [np.broadcast_to(sides['l'][down][:, None], whole), np.broadcast_to(sides['r'][down][:, None], whole),
                                          np.broadcast_to(sides['t'][across][None], whole), np.broadcast_to(sides['b'][across][None], whole)])
        field = np.broadcast_to(own[held].mean(0), whole) if field is None else _sized(field, (w, h))
        field = np.where(held[..., None], own, field).astype(np.float32)
        for _ in range(80):
            around = np.pad(field, ((1, 1), (1, 1), (0, 0)), mode='edge')
            field = np.where(held[..., None], field, (around[:-2, 1:-1] + around[2:, 1:-1] + around[1:-1, :-2] + around[1:-1, 2:]) / 4)
    return field


def _sized(field, size, part=None):
    return np.stack([np.asarray(picture_size.resize(Image.fromarray(field[..., c]), size, Image.Resampling.BICUBIC, part)) for c in range(3)], -1)


def laid(around, picture, at, *, reach=24, band=12, smooth=16, most=16):
    """The picture laid into what was painted, exact. By how much the painted part differs in colour along the picture's edge is
    spread over all of it, so no patch is seen around the picture; what is left right at the edge fades over ``reach`` pixels.
    Things that do not meet at the edge are no difference in colour: a median passes them by, and ``most`` keeps them from leaving a smear."""
    out = np.array(around, np.uint8)
    old = np.asarray(picture, np.uint8)
    (x, y), (w, h), (H, W) = at, picture.size, out.shape[:2]
    band = min(band, w, h)
    there = out[y:y + h, x:x + w]

    def side(new, gone, axis):
        return (new.astype(np.float32) - gone).mean(axis)

    sides = dict(l=side(old[:, :band], there[:, :band], 1), r=side(old[:, -band:], there[:, -band:], 1),
                 t=side(old[:band], there[:band], 0), b=side(old[-band:], there[-band:], 0))
    slow = {name: _mean(_median(line, min(3 * smooth, len(line) // 2)), min(3 * smooth, len(line) // 2)) for name, line in sides.items()}
    field = spread((W, H), (x, y, x + w, y + h), slow)
    rows = field.shape[0] / H
    beside = {}
    for y0 in range(0, H, 256):         # a wide picture as floats at once would be 250 MB
        y1 = min(H, y0 + 256)
        part = _sized(field, (W, y1 - y0), (0, y0 * rows, field.shape[1], min(field.shape[0], y1 * rows)))
        beside.setdefault('l', []).append(part[:, max(0, x - 1)])
        beside.setdefault('r', []).append(part[:, min(W - 1, x + w)])
        for name, row in (('t', max(0, y - 1)), ('b', min(H - 1, y + h))):
            if y0 <= row < y1:
                beside[name] = part[row - y0, x:x + w]
        out[y0:y1] = np.rint(out[y0:y1] + part).clip(0, 255).astype(np.uint8)
    for name in 'lr':
        beside[name] = np.concatenate(beside[name])[y:y + h]
    sides = {name: (_mean(line, smooth) - beside[name]).clip(-most, most) for name, line in sides.items()}
    fade = lambda n: np.clip(1 - np.arange(n) / 48, 0, 1)[:, None].astype(np.float32)
    corner = {v + s: (sides[v][j] + sides[s][i]) / 2 for v, i in (('t', 0), ('b', -1)) for s, j in (('l', 0), ('r', -1))}
    ends = {v: (corner[v + 'l'] - sides[v][0], corner[v + 'r'] - sides[v][-1]) for v in 'tb'}
    ends.update({s: (corner['t' + s] - sides[s][0], corner['b' + s] - sides[s][-1]) for s in 'lr'})
    for name, n in (('t', w), ('b', w), ('l', h), ('r', h)):        # two sides agree on the corner they share
        sides[name] = sides[name] + fade(n) * ends[name][0] + fade(n)[::-1] * ends[name][1]
    top, foot, left, right = max(0, y - reach), min(H, y + h + reach), max(0, x - reach), min(W, x + w + reach)
    for name, (y0, y1, x0, x1) in dict(l=(top, foot, left, x), r=(top, foot, x + w, right),
                                       t=(top, y, x, x + w), b=(y + h, foot, x, x + w)).items():
        if y1 <= y0 or x1 <= x0:
            continue
        ys, xs = np.mgrid[y0:y1, x0:x1]
        dx, dy = np.maximum(x - xs, xs - (x + w - 1)).clip(0), np.maximum(y - ys, ys - (y + h - 1)).clip(0)
        near = np.clip(1 - np.hypot(dx, dy) / reach, 0, 1)
        along = (ys - y).clip(0, h - 1) if name in 'lr' else (xs - x).clip(0, w - 1)
        part = out[y0:y1, x0:x1] + sides[name][along] * (near * near * (3 - 2 * near))[..., None]
        out[y0:y1, x0:x1] = np.rint(part).clip(0, 255).astype(np.uint8)
    out[y:y + h, x:x + w] = old
    return Image.fromarray(out)


def joined(painted, picture, frame):
    """The finished picture: the frame's size, the picture in its place unchanged."""
    painted, picture = painted.convert('RGB'), picture.convert('RGB')
    box = place(frame, picture.size, painted.size)
    off = offset(painted, fitted(picture, box), box)
    scale = max(1., frame['width'] / painted.width)
    return laid(moved(painted, frame, picture.size, off, box), picture, (frame['x'], frame['y']),
                reach=round(24 * scale), band=round(12 * scale), smooth=round(16 * scale))


def broken(done, picture, frame, scale=1.):
    """The share of the picture's sides, 32 pixels at a time, over which what was painted does not go on from it: lines that
    do not meet, or a frame painted around it. ``scale``: how much what was painted was enlarged; seen as it was painted."""
    scale = max(1., scale)
    if scale > 1:
        done = picture_size.resize(done, (round(done.width / scale), round(done.height / scale)), Image.Resampling.LANCZOS)
    array = np.asarray(done, np.float32)
    x, y, w, h = (round(value / scale) for value in (frame['x'], frame['y'], *picture))
    pieces = wrong = 0
    for a, start, size, low, length in ((array, y, h, x, w), (array.swapaxes(0, 1), x, w, y, h)):
        for side in (start, start + size):
            if side < 12 or side > len(a) - 12:
                continue
            at = a[side - 10:side + 10, low:low + length]       # the side is between 9 and 10
            over = np.abs(at[11] - at[8]).mean(-1)
            beside = (np.abs(at[8] - at[5]).mean(-1) + np.abs(at[14] - at[11]).mean(-1)) / 2
            for n in range(0, at.shape[1] - 31, 32):
                pieces += 1
                wrong += bool(over[n:n + 32].mean() - 1.5 * beside[n:n + 32].mean() > 8)
    return wrong / pieces if pieces else 0.


def paint(generate, seed, picture, frame, made, *, cancel=None):
    """(the finished picture, the seed the tries began with: the same one makes the same picture again). ``generate(seed, shown, words)`` paints a picture of the size it is
    shown, with the user's words when ``words`` is None. Each frame of ``stages`` is painted again with another seed, and at
    the size where that is rare, when nothing was painted around the picture or its sides are broken; of broken ones the least is kept."""
    picture = picture.convert('RGB')
    seed = secrets.randbits(32) if seed is None else seed
    most, parts = made[0] * made[1], stages(frame, picture.size)
    for number, part in enumerate(parts):
        last, best = number + 1 == len(parts), None
        full = part['width'], part['height']
        for attempt in range(TRIES):
            own = (seed + (number * TRIES + attempt) * 104729) % 2 ** 53
            size = canvas(full, min(LEAST_PIXELS, most)) if attempt else made if last else canvas(full, most)
            box = place(part, picture.size, size)
            painted = generate(own, shown(picture, part, size), None if last else WORDS).convert('RGB')
            if cancel is not None and cancel():
                raise InterruptedError('cancelled')
            if unpainted(painted, fitted(picture, box), box) > UNPAINTED:
                continue
            done = joined(painted, picture, part)
            off = broken(done, picture.size, part, part['width'] / painted.width)
            if best is None or off < best[0]:
                best = off, done
            if off <= BROKEN:
                break
        if best is None:
            raise ValueError(NOTHING_PAINTED)
        picture = best[1]
    return picture, seed
