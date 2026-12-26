"""Which picture model a request uses, and the sizes each model is asked for.

The picture page keeps its choice in the browser; the Agent runs on the server, so the page's last request
also leaves the choice in a small file next to the models (`remember`). With one model installed that model
is used; with both, the remembered one (H3 Image before any choice, as the page does).
"""
import json
import math
from pathlib import Path

from ..monitoring import save

QWEN = 'qwen-image-2.1-turbo'
H3 = 'minimax-h3-image'
MOSS = 'moss-image-sft'
MODELS = (H3, QWEN, MOSS)
FILE = 'image-model.json'

# Side of the square whose area each size tier asks for. H3 Image starts at 4 MP (2048 x 2048) and goes to 16 MP;
# the same table as the picture page.
H3_AREAS = {'standard': 2048, 'high': 4096}
# Sampling steps of one H3 Image picture (h3_dit.SIGMAS has one point more than this).
H3_STEPS = 6
# The sampling steps each model takes: fixed by the model, not asked for. A report names them (MOSS: moss_pipeline.STEPS).
STEPS = {QWEN: 8, H3: H3_STEPS, MOSS: 50}
# MOSS-Image: side of the square whose area each tier asks for (1 MP, 4 MP).
MOSS_AREAS = {'standard': 1024, 'high': 2048}
# Qwen-Image takes no tier by name: 1 MP.
QWEN_SIDE = 1024
RATIOS = {'1:1': (1, 1), '16:9': (16, 9), '9:16': (9, 16), '4:3': (4, 3), '3:4': (3, 4)}
# The most pixels each model makes, from its own description: 2400x1792 is Qwen-Image 2.1's largest recommended
# size, MOSS-Image takes any shape up to 4 MP, H3 Image up to 16 MP. The limit is the area, not a side.
MOST_PIXELS = {QWEN: 2400 * 1792, MOSS: MOSS_AREAS['high'] ** 2, H3: H3_AREAS['high'] ** 2}
# The longest side of a picture that can be saved and opened: JPEG holds 65500 pixels a side, a browser canvas 65535.
# This is the largest step of 32 under both. Only H3 Image's area reaches it (256 x 65536).
MOST_SIDE = 65472
STEP, LEAST_SIDE = 32, 256


def remembered(root):
    try:
        value = json.loads((Path(root) / FILE).read_text(encoding='utf-8')).get('model')
    except (OSError, ValueError, AttributeError):
        return None
    return value if value in MODELS else None


def remember(root, model):
    """Keep the model the page last generated with; a missing or unknown id changes nothing."""
    if model in MODELS and model != remembered(root):
        try:
            save(Path(root) / FILE, dict(model=model))
        except OSError:
            pass  # The choice only goes unremembered.


def choose(info, remembered_model=None):
    """The model id for a request that names none, from the service's `info()`; Qwen when it lists no models."""
    ready = [row['id'] for row in (info or {}).get('models') or () if row.get('ready') and row.get('id') in MODELS]
    if not ready:
        return QWEN
    if len(ready) == 1:
        return ready[0]
    return remembered_model if remembered_model in ready else (H3 if H3 in ready else ready[0])


def many_to_h3(info):
    """Whether a request that names no model goes to H3 Image when it has more pictures than Qwen-Image takes, from the
    service's `info()`: where H3 Image is installed, or no model is yet and it is one this computer runs."""
    rows = [row for row in (info or {}).get('models') or () if row.get('id') in MODELS]
    h3 = next((row for row in rows if row['id'] == H3), None)
    if h3 is None:
        return False
    return bool(h3.get('ready')) or not h3.get('unavailable_reason') and not any(row.get('ready') for row in rows)


def size_for(model, ratio, area):
    """Width and height at about this area and shape (width over height), in steps of 32 inside the model's limits.

    The picture page's rule (web/image_view_size.js sizeFor), so a shape has one size wherever it is chosen: the page, a
    canvas card or the AI. tests/image_sizes.json holds both to the same answers.
    """
    long = max(ratio, 1 / ratio)
    most_side = min(MOST_SIDE, MOST_PIXELS[model] // LEAST_SIDE // STEP * STEP)
    least = max(H3_AREAS['standard'] ** 2 if model == H3 else 0, LEAST_SIDE ** 2 * long)
    most = min(MOST_PIXELS[model], most_side ** 2 / long)
    target = min(most, max(least, area))
    exact = math.sqrt(target * ratio)

    def stepped(turn):
        return tuple(min(most_side, max(LEAST_SIDE, turn(side / STEP) * STEP)) for side in (exact, exact / ratio))

    sides = stepped(lambda steps: math.floor(steps + .5))
    # Rounding may step outside the area limits: then both sides go the other way.
    if sides[0] * sides[1] < least:
        sides = stepped(math.ceil)
    if sides[0] * sides[1] > most:
        sides = stepped(math.floor)
    return sides


def size(model, aspect, tier='standard'):
    """Width and height for a named shape at a tier: H3 Image at 4 or 16 MP, MOSS-Image at 1 or 4, Qwen-Image at 1."""
    areas = {H3: H3_AREAS, MOSS: MOSS_AREAS}.get(model)
    side = areas.get(tier, areas['standard']) if areas else QWEN_SIDE
    ratio_w, ratio_h = RATIOS[aspect]
    return size_for(model, ratio_w / ratio_h, side * side)


def within_most(model, width, height):
    """The same shape inside the model's area and MOST_SIDE on the 32-pixel grid; a size inside both is unchanged.

    No model named is Qwen-Image. A side that would go under 256 stays at 256 and the other one gives way.
    """
    most = MOST_PIXELS[model or QWEN]
    if width * height <= most and max(width, height) <= MOST_SIDE:
        return width, height
    scale = min(math.sqrt(most / (width * height)), MOST_SIDE / max(width, height))
    sides = (width * scale, height * scale)
    if min(sides) < 256:
        long = min(most // 256 // 32 * 32, MOST_SIDE)
        return (long, 256) if width > height else (256, long)
    near = [(math.floor(side / 32 + 1e-6) * 32, math.ceil(side / 32 - 1e-6) * 32) for side in sides]
    return min(((w, h) for w in near[0] for h in near[1] if w * h <= most),
               key=lambda size: (abs(size[0] / size[1] - width / height), -size[0] * size[1]))


def smaller_h3(width, height, pixels):
    """The same shape for H3 Image in at most ``pixels``, never under the 4 MP it starts at; None when that is not smaller,
    or the size is one of its 4 MP ones already (their sides are whole steps, so a few are a little over).
    A side that would go under 256 stays at 256 and the other one gives way."""
    least = H3_AREAS['standard'] ** 2
    target = max(pixels, least)
    if width * height <= max(target, least * 1.04):
        return None
    if target == least and min(width, height) * math.sqrt(least / (width * height)) >= LEAST_SIDE:
        size = tuple(round(side * math.sqrt(least / (width * height)) / STEP) * STEP for side in (width, height))
    else:
        scale = math.sqrt(target / (width * height))
        size = tuple(int(side * scale) // STEP * STEP for side in (width, height))
        if min(size) < LEAST_SIDE:
            long = int(target // LEAST_SIDE) // STEP * STEP
            size = (long, LEAST_SIDE) if width > height else (LEAST_SIDE, long)
    size = at_least_four_megapixels(H3, *size)
    return size if size[0] * size[1] < width * height else None


def at_least_four_megapixels(model, width, height):
    """H3 Image is asked for the same shape at 4 MP when the request is smaller; the picture is not scaled back.

    Whole steps can leave it just under 4 MP (1280 x 704: 2752 x 1504), and the engine raises that once more
    (h3_dit.canvas_size). So it is raised here until it stays: the size named is the one drawn, and the finished
    picture is not refused for having another."""
    least = H3_AREAS['standard'] ** 2
    while model == H3 and width * height < least:
        scale = math.sqrt(least / (width * height))
        drawn = tuple(max(32, round(value * scale / 32) * 32) for value in (width, height))
        if drawn == (width, height):
            break
        width, height = drawn
    return width, height
