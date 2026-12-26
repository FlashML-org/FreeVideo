"""How large H3 Image's references are made, and whether they fit the card.

Free of torch and PIL: the page's process reads it too.
"""
import math

SIDE_MULTIPLE = 32
# The released edit pipeline's reference sizes: the VAE copy keeps its size while the short edge is within
# [1024, 2048] and is scaled to the nearer bound otherwise; the vision copy has a short edge of exactly 1024. A
# resized side rounds to 32. References are never resized to the output size.
REFERENCE_SHORT_EDGE = (1024, 2048)
VISION_SHORT_EDGE = 1024
# Upper bounds of the VAE copy's short edge, tried in order, the same one for every picture.
ALL_EDGES = (2048, 1536, 1024)
# Both smaller ones were compared with 2048 on a real card (16 references, seeds 1 to 4): faces, clothes and things
# look the same.
EDGES = ALL_EDGES
PICTURE_CONTEXT = int(0.75 * 2**30)
# Left out beside H3 Image's resident encoder worker, in the count and in the engine's own refusal. The worker is a
# process of its own with a CUDA context on the same card (measured 0.96 GiB), and beside it sampling needs more than the
# streamed floor. With 7.6 GiB of a card free: a floor of 5.4 made its picture (4 references), 5.86 and 6.9 ran out.
# One and a half gigabytes let a floor of 5.25 through on an 8 GB card.
BESIDE_ENCODER = int(1.5 * 2**30)
# What the streamed-only floor must leave free, beyond this process's CUDA context, for the request to be tried at
# all. Under an 8 GiB cap 16 photos (floor 7.99 GiB) ran out in the first step with 0.84 GiB held in pieces; with the
# context taken off the cap (7.25 GiB usable) 10 photos (floor 6.93 GiB, 0.32 GiB to spare) finished.
REFUSE_ALLOWANCE = 0.25 * 2**30


def canvas_size(height, width, min_area=2048 * 2048, multiple=32):
    scale = max(1.0, math.sqrt(min_area / (width * height)))
    return (max(multiple, round(height * scale / multiple) * multiple),
            max(multiple, round(width * scale / multiple) * multiple))


def bound_short_edge(width, height, low, high, multiple=SIDE_MULTIPLE):
    """(width, height) a reference is resized to for one consumer (the released pipeline's rule)."""
    short = min(width, height)
    if low <= short <= high:
        return width, height
    scale = (low if short < low else high) / short
    return (max(multiple, round(width * scale / multiple) * multiple),
            max(multiple, round(height * scale / multiple) * multiple))


def vae_size(width, height, edge):
    return bound_short_edge(width, height, REFERENCE_SHORT_EDGE[0], edge)


def vision_size(width, height):
    return bound_short_edge(width, height, VISION_SHORT_EDGE, VISION_SHORT_EDGE)


def sequence_rows(pairs):
    """Rows the references add to the transformer's sequence: their latent patches and their vision tokens.

    ``pairs`` are (VAE copy (width, height), vision copy (width, height)).
    """
    rows = 0
    for index, (vae, vision) in enumerate(pairs):
        width, height = vae
        rows += (height // 16 // 2) * (width // 16 // 2)
        width, height = vision
        # The vision block with its two markers, and the label ("Picture 1: " is five tokens, "Picture 10: " six).
        rows += round(height / 32) * round(width / 32) + 2 + 4 + len(str(index + 1))
    return rows


def floor_bytes(rows, width, height):
    """The denoising stage's peak with nothing resident: the least any plan for these reference rows needs."""
    from .image_policy import ImageShape, stage_peaks
    canvas_h, canvas_w = canvas_size(height, width)
    return stage_peaks(ImageShape(), 0, 0, width=canvas_w, height=canvas_h, sequence_rows=rows)['denoise']


def pick_edge(sizes, width, height, usable):
    """The first edge of ``EDGES`` at which the pictures fit in ``usable`` bytes, else None.

    ``sizes`` are (width, height) of the pictures as read upright; with none, ``EDGES[0]``.
    """
    if not sizes:
        return EDGES[0]
    for edge in EDGES:
        rows = sequence_rows([(vae_size(*size, edge), vision_size(*size)) for size in sizes])
        if floor_bytes(rows, width, height) + REFUSE_ALLOWANCE <= usable:
            return edge
    return None


def most(sizes, width, height, usable):
    """How many of the pictures, from the first, fit together (0 when even one does not)."""
    for count in range(len(sizes), 0, -1):
        if pick_edge(sizes[:count], width, height, usable) is not None:
            return count
    return 0
