"""Where in a picture the thing is that a sentence wants changed ("take the left chair away"), asked of the prompt model on this
computer. For any caller: it knows no plugin and no node.

The model is a Qwen3-VL, which gives places in thousandths of the picture. It is asked for the box round the thing and for a point
on the thing itself: the middle of a chair's or a bicycle's box is often what is seen through it, and what follows a thing starts
from a point."""

MOST = 12            # things looked at in an answer
WORDS = 2000         # characters of the sentence that are asked about
SAME = .8            # two boxes that share this much of what they cover together are one thing named twice
ASK = '''This picture is from a video that someone wants to edit. Their request, in any language, is between the lines:
---
{words}
---
Find the thing in the picture that the request is about: what is to be changed, replaced, moved or removed. Not what it is to become, and not where it is to go. If something new is to be added, find the thing or place it is to be added to.
If the request says which one (by its side, its colour, what it does), give only that one. If several things fit and the request does not say which, give each of them. If nothing in the picture fits, give an empty list.
Answer with one JSON object: {{"all": true or false, "things": [{{"label": "a few words", "bbox_2d": [x0, y0, x1, y1], "point_2d": [x, y]}}]}}
"all" is true only if the request is about all of them together ("all the chairs", "both people"). "bbox_2d" is the box round the whole thing. "point_2d" is a point on the solid part of the thing itself, not on a gap in it. Places are from 0 to 1000 across and down the picture.'''


TO = ''' If the request moves the thing to another place in the picture, also give "to_2d": [x, y] with it, in the same thousandths: where the middle of its box is to be.'''


def find(words, picture, ask, move=False):
    """{'state', 'boxes', 'points'}: boxes [x0, y0, x1, y1] and points [x, y] as shares of the picture, a point for each box or None.
    state: 'found' (one thing, or several that are all meant), 'several' (one of them is meant and the words do not say which),
    'none' (nothing there fits), 'unanswered' (the model gave no answer that can be read: nothing is known of the picture).
    `move`: also asked where a thing goes, and 'to' is that place as shares of the picture, or None.
    `ask(text, [picture], schema=, max_tokens=)` gives the model's JSON object, or None (agent.builtin_director.JobAsk)."""
    words = ' '.join(words.split())[:WORDS] if isinstance(words, str) else ''
    if not words:
        return _result('none')
    answer = ask(ASK.format(words=words) + (TO if move else ''), [picture], schema={'type': 'object'}, max_tokens=900)
    things = answer.get('things') if isinstance(answer, dict) else None
    if not isinstance(things, list):
        return _result('unanswered')
    kept = []
    for thing in things[:MOST]:
        box = _box(thing.get('bbox_2d')) if isinstance(thing, dict) else None
        if box is not None and all(_shared(box, other) < SAME for other, _ in kept):
            kept.append((box, _point(thing.get('point_2d'), box)))
    if not kept:
        return _result('unanswered' if things else 'none')
    made = _result('found' if len(kept) == 1 or answer.get('all') is True else 'several', kept)
    if move:
        made['to'] = _shares(things[0].get('to_2d'), 2) if len(things) == 1 else None
    return made


def _result(state, kept=()):
    return dict(state=state, boxes=[box for box, _ in kept], points=[point for _, point in kept])


def _shares(value, count):
    if not isinstance(value, (list, tuple)) or len(value) != count \
            or not all(type(number) in (int, float) and 0 <= number <= 1000 for number in value):
        return None
    return [round(number / 1000, 4) for number in value]


def _box(value):
    box = _shares(value, 4)
    return box if box is not None and box[0] < box[2] and box[1] < box[3] else None


def _point(value, box):
    point = _shares(value, 2)
    return point if point is not None and box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3] else None


def _shared(one, other):
    """What two boxes cover both, as a share of what they cover together."""
    across, down = min(one[2], other[2]) - max(one[0], other[0]), min(one[3], other[3]) - max(one[1], other[1])
    both = max(0., across) * max(0., down)
    return both / (sum((box[2] - box[0]) * (box[3] - box[1]) for box in (one, other)) - both)
