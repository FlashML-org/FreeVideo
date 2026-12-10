"""MOSS-Image layout prompts: boxes drawn on the picture, each saying what goes there, written as the JSON MOSS reads.

The model-facing form is MOSS-Image's own (USERGUIDE "Layout Prompts", Apache-2.0):

    {"summary": {"caption": <the whole picture>}, "items": [{"label", "caption", "text"?, "palette"?, "bbox"}],
     "bbox_coord_space": "abs_centralized", "bbox_format": "yxyx"}

``bbox`` is [top, left, bottom, right] in pixels of the picture made, measured from its centre (x to the right, y
down). Boxes come in as fractions of the picture (0..1, from the top-left), so they are written only once the final
width and height are known: a box drawn on the page lands on the same part of the picture whatever size is made.
Fractional edges enclose the box (top/left down, bottom/right up) before the centre is taken off.

The text is passed to the model as it is: a prompt rewrite would rewrite the JSON as prose and drop the boxes.
"""
import json
import math

LABELS = ('object', 'character', 'text')
MAX_PALETTE = 5
# How much of a prompt MOSS-Image is given, chat template included. Its encoder reads far more than the 4096 its own
# pipeline file defaults to, so the limit is passed in. Measured at 1024x1024, a request in the last sentence of the
# prompt: drawn up to 15836 tokens; pictures clean to 14330 tokens in Chinese and 11902 in English (two seeds each),
# faded from 13734 in English and 15836 in Chinese, broken at 22614. The value is 11902 less 2 %.
MAX_TOKENS = 11664


class LayoutError(ValueError):
    """A layout that cannot be written; ``code`` is the reason the page shows."""

    def __init__(self, code, index=None):
        super().__init__(code if index is None else '%s (box %d)' % (code, index + 1))
        self.code = code
        self.index = index


def _words(value, code, index, required=True):
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value.strip()):
        raise LayoutError(code, index)
    return value.strip()


def _edges(box, width, height, index):
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        raise LayoutError('invalid_layout', index)
    if not all(type(v) in (int, float) and math.isfinite(v) for v in box):
        raise LayoutError('invalid_layout', index)
    x0, y0, x1, y1 = box
    if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        raise LayoutError('invalid_layout', index)
    # Rounded first so that a fraction written from whole pixels comes back as those pixels.
    top, left = math.floor(round(y0 * height, 6)), math.floor(round(x0 * width, 6))
    bottom, right = math.ceil(round(y1 * height, 6)), math.ceil(round(x1 * width, 6))
    # A box thinner than the rounding keeps no width or height in pixels; MOSS's own compiler refuses it too.
    if not (top < bottom and left < right):
        raise LayoutError('invalid_layout', index)
    return [top - height // 2, left - width // 2, bottom - height // 2, right - width // 2]


def compile_layout(caption, items, width, height):
    """The MOSS prompt for ``caption`` (the whole picture) and ``items`` on a ``width`` x ``height`` picture.

    Each item: ``label`` (object, character or text), ``caption`` (what it looks like), ``text`` (the exact words, for
    a text box), optional ``palette`` (up to five colours) and ``box`` [left, top, right, bottom] as fractions."""
    caption = _words(caption, 'invalid_prompt', None)
    if type(width) is not int or type(height) is not int or width <= 0 or height <= 0:
        raise LayoutError('invalid_dimensions')
    if not isinstance(items, list) or not items:
        raise LayoutError('invalid_layout')
    out = []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or not set(item) <= {'label', 'caption', 'text', 'palette', 'box'}:
            raise LayoutError('invalid_layout', index)
        label = item.get('label', 'object')
        if label not in LABELS:
            raise LayoutError('invalid_layout', index)
        row = {'label': label}
        text = _words(item.get('text'), 'invalid_layout', index, required=label == 'text')
        # A text box may say only its words; the model still wants a caption, so the words stand in for it.
        row['caption'] = _words(item.get('caption') or (text and 'The words "%s".' % text),
                                'invalid_layout', index)
        if label == 'text':
            row['text'] = text
        palette = item.get('palette')
        if palette:
            if (not isinstance(palette, list) or len(palette) > MAX_PALETTE
                    or not all(isinstance(c, str) and 0 < len(c) <= 32 for c in palette)):
                raise LayoutError('invalid_layout', index)
            row['palette'] = palette
        row['bbox'] = _edges(item.get('box'), width, height, index)
        out.append(row)
    prompt = json.dumps({'summary': {'caption': caption}, 'items': out, 'bbox_coord_space': 'abs_centralized',
                         'bbox_format': 'yxyx'}, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    return prompt


def _longest(most, fits):
    """The largest ``n`` in 0..``most`` with ``fits(n)``; ``fits`` holds up to some size and not past it."""
    low, high = 0, most
    while low < high:
        middle = (low + high + 1) // 2
        low, high = (middle, high) if fits(middle) else (low, middle - 1)
    return low


def fit_prompt(prompt, count, limit=MAX_TOKENS):
    """``(prompt, None)`` when the encoder reads all of it, else the longest start that fits and what was used of it.

    ``count`` gives the tokens of a prompt with its chat template, so the template's end is never cut. In a layout
    the JSON stays whole: the descriptions are shortened first (the whole picture's, then the boxes'), then the
    words to draw, and only when that is not enough are boxes left out from the end."""
    if count(prompt) <= limit:
        return prompt, None
    try:
        layout = json.loads(prompt)
        caption = layout['summary']['caption']
        captions = [item['caption'] for item in layout['items']]
        words = [caption, *captions, *(item.get('text', '') for item in layout['items'])]
        if not all(isinstance(value, str) for value in words):
            raise TypeError('not a layout')
    except (ValueError, KeyError, TypeError):
        used = _longest(len(prompt), lambda n: count(prompt[:n]) <= limit)
        return prompt[:used], dict(used=used, total=len(prompt))

    items = layout['items']
    texts = [item.get('text', '') for item in items]
    longest = max(map(len, texts), default=0)

    def write(summary, boxes, drawn=longest, keep=len(items)):
        layout['summary']['caption'] = caption[:summary]
        for item, words, text in zip(items, captions, texts):
            item['caption'] = words[:boxes]
            if text:
                item['text'] = text[:drawn]
        return json.dumps(dict(layout, items=items[:keep]), ensure_ascii=False, separators=(',', ':'))

    most, least = max(map(len, captions), default=0), min(1, len(caption))
    drawn, keep = longest, len(items)
    summary = _longest(len(caption), lambda n: count(write(n, most)) <= limit)
    boxes = most
    if not summary:
        boxes = _longest(most, lambda n: count(write(least, n)) <= limit)
        if count(write(least, boxes)) > limit:
            drawn = _longest(longest, lambda n: count(write(least, 0, n)) <= limit)
            if not drawn:
                drawn = min(1, longest)
                keep = _longest(len(items), lambda n: count(write(least, 0, drawn, n)) <= limit)
                drawn = _longest(longest, lambda n: count(write(least, 0, n, keep)) <= limit)
        summary = _longest(len(caption), lambda n: count(write(n, boxes, drawn, keep)) <= limit)
    total = len(caption) + sum(map(len, captions))
    used = summary + sum(min(len(words), boxes) for words in captions[:keep])
    if drawn < longest or keep < len(items):
        total += sum(map(len, texts))
        used += sum(min(len(text), drawn) for text in texts[:keep])
    cut = dict(used=used, total=total, layout=True)
    if keep < len(items):
        cut['boxes'] = len(items) - keep
    return write(summary, boxes, drawn, keep), cut
