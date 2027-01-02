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
Find the thing in the picture that the request is about, as it is now.
"kind" is "change" if something is to be changed, replaced, moved or removed; "add" if something new is to be put into the picture; "whole" if the picture as a whole is to change: its time of day, its weather, its season, its light, its style, all its colours.
"wanted" is, in English, the thing to look for. For "change" it is what is to be changed, not what it is to become: for "make the cup green" it is "the cup".
"in_picture" is false if the picture shows no such thing. Then the list is empty: never give another thing in its place.
"how_many" is how many of them the picture shows. "which" is true if the request says which one is meant, by its side, its colour or what it does, and false if it says only "a cup", "one cup" or "the cup". "all" is true only if the request is about all of them together ("all the cups", "both people", "the cup and the plate").
"things" has the one that is meant if "which" is true. Else it has every one of them, each with a box of its own: for "remove a cup" in a picture with five cups it has five. Do not choose one yourself. It is empty for "whole".
Answer with one JSON object: {{"kind": "change", "add" or "whole", "wanted": "...", "in_picture": true or false, "how_many": a number, "which": true or false, "all": true or false, "things": [{{"label": "...", "bbox_2d": [x0, y0, x1, y1], "point_2d": [x, y]}}]}}
"label" says what it is. "bbox_2d" is the box round the whole thing. "point_2d" is a point on the solid part of the thing itself, not on a gap in it. Places are from 0 to 1000 across and down the picture.'''


PLACE = '''This picture is from a video. Someone wants to put something new into it. Their request, in any language, is between the lines:
---
{words}
---
The new thing is not in the picture yet: do not look for it. Which thing that the picture shows already is it put on, in, beside or given to? For "put a hat on the boy" that is the boy, for "a lamp next to the bed" the bed.
Answer with one JSON object: {{"named": true or false, "things": [{{"label": "...", "bbox_2d": [x0, y0, x1, y1], "point_2d": [x, y]}}]}}
"named" is false, and the list empty, if the request names no such place, as for "add some fog". "label" says what the thing is, "bbox_2d" is the box round the whole of it and "point_2d" a point on its solid part. Places are from 0 to 1000 across and down the picture.'''


CLOSER = '''This is an enlarged part of a picture. Find this in it: {label}. It is about in the middle; another one like it beside it is not meant.
Give the box round the whole of it, with every part that belongs to it, thin ones too (legs and arms of a chair, the handle and the spout of a pot, hair, hands, what a person holds), and nothing beside it. If it names one thing with another ("a cup with a spoon"), the box holds both, from the top of the upper one to the foot of the lower one.
Answer with one JSON object: {{"bbox_2d": [x0, y0, x1, y1], "point_2d": [x, y]}}
"point_2d" is a point on the solid part of the thing itself, not on a gap in it. Places are from 0 to 1000 across and down this enlarged part.'''
AROUND, LEAST, LARGE = .6, .25, .7       # shown with this much of its size on each side; at least so much of the picture; from this size on it was seen large enough
AGREES = .5                              # of what was found first lies in the closer box too: else it is another thing
CLOSE = 4                                # things looked at once more, at most


TO = ''' If the request moves the thing to another place in the picture, also give "to_2d": [x, y] with it, in the same thousandths: where the middle of its box is to be.'''


def find(words, picture, ask, move=False, closer=None):
    """{'state', 'boxes', 'points'}: boxes [x0, y0, x1, y1] and points [x, y] as shares of the picture, a point for each box or None.
    state: 'found' (one thing, or several that are all meant, or the whole picture), 'several' (one of them is meant and the words do not say which),
    'none' (nothing there fits), 'unanswered' (the model gave no answer that can be read: nothing is known of the picture).
    `closer(box)` gives the name of an enlarged picture of that part: each thing found is looked at once more there, for what is small in
    the whole picture is often boxed with a part of it cut off.
    `move`: also asked where a thing goes, and 'to' is that place as shares of the picture, or None.
    `ask(text, [picture], schema=, max_tokens=)` gives the model's JSON object, or None (agent.builtin_director.JobAsk)."""
    words = ' '.join(words.split())[:WORDS] if isinstance(words, str) else ''
    if not words:
        return _result('none')
    answer = ask(ASK.format(words=words) + (TO if move else ''), [picture], schema={'type': 'object'}, max_tokens=900)
    things = answer.get('things') if isinstance(answer, dict) else None
    if not isinstance(things, list):
        return _result('unanswered')
    everywhere = _result('found', [([0., 0., 1., 1.], None)])
    if answer.get('kind') == 'add':              # it names the new thing, however it is asked: where that goes is a question of its own
        answer = ask(PLACE.format(words=words), [picture], schema={'type': 'object'}, max_tokens=400)
        things = answer.get('things') if isinstance(answer, dict) else None
        if not isinstance(things, list):
            return _result('unanswered')
        if answer.get('named') is False or not things:
            return everywhere
        answer = {}
    if answer.get('in_picture') is False:        # also where it then points at something else, the nearest it saw
        return _result('none')
    if answer.get('kind') == 'whole' and not things:
        return everywhere
    kept, labels = [], []
    for thing in things[:MOST]:
        box = _box(thing.get('bbox_2d')) if isinstance(thing, dict) else None
        if box is not None and all(_shared(box, other) < SAME for other, _ in kept):
            kept.append((box, _point(thing.get('point_2d'), box)))
            labels.append(' '.join(str(thing.get('label') or '').split())[:200])
    if not kept and answer.get('kind') == 'whole':
        return everywhere
    if not kept:
        return _result('unanswered' if things else 'none')
    many = answer.get('how_many')       # more than were given, and not said which: it chose one itself
    chose = type(many) is int and many > len(kept) and answer.get('which') is False
    state = 'found' if answer.get('all') is True or len(kept) == 1 and not chose else 'several'
    if closer is not None and len(kept) <= CLOSE:
        for at, label in enumerate(labels):
            near = _closer(label or words, *kept[at], ask, closer)
            if all(_shared(near[0], other) < SAME for other, _ in kept[:at] + kept[at + 1:]):
                kept[at] = near
    made = _result(state, kept)
    if move:
        made['to'] = _shares(things[0].get('to_2d'), 2) if len(things) == 1 else None
    return made


def _closer(label, box, point, ask, closer):
    """(box, point) as they are seen in an enlarged part of the picture; as they were where that says nothing better."""
    if max(box[2] - box[0], box[3] - box[1]) >= LARGE:
        return box, point
    part = []
    for low, high in ((box[0], box[2]), (box[1], box[3])):
        half = max((high - low) * (.5 + AROUND), LEAST / 2)
        part.append((max(0., (low + high) / 2 - half), min(1., (low + high) / 2 + half)))
    (left, right), (top, bottom) = part
    answer = ask(CLOSER.format(label=label), [closer([left, top, right, bottom])], schema={'type': 'object'}, max_tokens=200)
    seen = _box(answer.get('bbox_2d')) if isinstance(answer, dict) else None
    if seen is None:
        return box, point
    wide, high = right - left, bottom - top

    def whole(place):
        return [round((left, top)[side % 2] + value * (wide, high)[side % 2], 4) for side, value in enumerate(place)]
    made = whole(seen)
    both = max(0., min(box[2], made[2]) - max(box[0], made[0])) * max(0., min(box[3], made[3]) - max(box[1], made[1]))
    if both < AGREES * (box[2] - box[0]) * (box[3] - box[1]):
        return box, point
    on = _point(answer.get('point_2d'), seen)
    return made, whole(on) if on else point if point and made[0] <= point[0] <= made[2] and made[1] <= point[1] <= made[3] else None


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
