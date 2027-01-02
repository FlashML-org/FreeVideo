"""A place on a video that nobody pointed at, found by what the person wrote.

A mask or a move of a video may say `find`, the name of a text input: where nothing was chosen, FreeVideo shows the first picture of the
stretch and those words to the prompt model on this computer (find_by_words) and puts in what it finds, so the node reads the same as
after a click. What was found goes on as a rectangle that says `follow`: the thing in it is followed, where one a person drew stays
where it is. A run that finds nothing, or more than one thing, ends before the graphics card is taken, and the person points at it.

With the person's own AI agent linked to the card (an input of the type "agent"), the agent is asked in place of that model, for any place
that is chosen on a video."""
from collections import OrderedDict
from contextlib import suppress
from pathlib import Path
import hashlib
import math
import threading

from . import picture_size, plugin_edit

NONE, SEVERAL, UNANSWERED, NO_MODEL = CODES = 'find_none', 'find_several', 'find_unanswered', 'find_no_model'
AGENT_OFF, AGENT = 'agent_off', dict(away='agent_away', busy='agent_busy', late='agent_late', declined='agent_declined')      # agent_ask's own words
SAID = 300      # characters of why an agent could not do it
WHOLE = .95     # of the picture: a place as large as this is no thing to follow, it is the picture
MOST = 12       # places told to the page


class Known:
    """What the prompt model said of a picture and some words, in memory alone: what was looked for while the person wrote is there when the
    run begins (plugin_finds_ahead), and one who asks the same meanwhile waits for that answer."""
    KEPT, WAITS = 32, .1

    def __init__(self):
        self.lock, self.said, self.asking = threading.Lock(), OrderedDict(), {}

    def answer(self, key, ask, stopped):
        while True:
            with self.lock:
                if key in self.said:
                    self.said.move_to_end(key)
                    return self.said[key]
                under_way = self.asking.get(key)
                if under_way is None:
                    done = self.asking[key] = threading.Event()
                    break
            while not under_way.wait(self.WAITS):
                if stopped():
                    return None
        try:
            made = ask()
            if isinstance(made, dict) and made.get('state') in ('found', 'several', 'none'):      # no answer is asked for anew
                with self.lock:
                    self.said[key] = made
                    while len(self.said) > self.KEPT:
                        self.said.popitem(last=False)
            return made
        finally:
            with self.lock:
                self.asking.pop(key, None)
            done.set()


KNOWN = Known()


def findable(node, port):
    """Whether a place there can be found: it is chosen on a video."""
    return plugin_edit.painted(port) and any(one['name'] == port.get('of') and one['type'] == 'video' for one in node.get('inputs') or ())


def words_of(node, port, agent=False):
    """The text input that says what to find there, None where nothing is looked for. `agent`: the person's own agent is linked, which
    looks for what the text with a box of its own asks, whatever the input says."""
    if port.get('find') or not agent or not findable(node, port):
        return port.get('find')
    return next((one['name'] for one in node['inputs'] if one['type'] == 'text' and one.get('lines')), None)


def ports(node, values, agent=False):
    """The inputs of a run that are to be found: nothing was chosen there, and there are words and a video to find it by."""
    return [port for port in node.get('inputs') or () if values.get(port['name']) is None and values.get(port.get('of')) is not None
            and str(values.get(words_of(node, port, agent)) or '').strip()]


def boxes(rows):
    """[[x0, y0, x1, y1]] as shares of the picture, each with a size; anything else a model said is none."""
    kept = []
    for row in rows if isinstance(rows, (list, tuple)) else ():
        if isinstance(row, (list, tuple)) and len(row) == 4 and all(type(side) in (int, float) and math.isfinite(side) for side in row):
            x0, y0, x1, y1 = (min(1., max(0., float(side))) for side in row)
            if x1 > x0 and y1 > y0:
                kept.append([x0, y0, x1, y1])
    return kept[:MOST]


def chosen(port, at, places, to=None):
    """As a page sends what was chosen there. `to`: where the middle of the one place goes, for a move."""
    dx, dy = (round(to[side] - (places[0][side] + places[0][side + 2]) / 2, 4) for side in (0, 1)) if to and len(places) == 1 else (0., 0.)
    shapes = [dict(kind='rect', x=x0, y=y0, w=x1 - x0, h=y1 - y0, subtract=False, **(dict(follow=True) if (x1 - x0) * (y1 - y0) < WHOLE else {})) for x0, y0, x1, y1 in places]
    return dict(at=at, shapes=shapes, **(dict(dx=dx, dy=dy) if port['type'] == 'move' else {}))


def look(node, values, ask, inputs, identity, find=None, agent=False):
    """({input: {at, boxes}}, {input: its value}, code, told): what was found, what the run reads there, and why it cannot go on (None when
    it can) with what goes with that, the input and what an agent said. `ask`: None without the model; `agent`: it is the person's own
    agent (agent_ask), which says why it did not answer."""
    from PIL import Image
    from . import plugin_ask
    found, given = {}, {}
    if find is None:
        from .find_by_words import find
    for port in ports(node, values, agent):
        name, clip, moves = port['name'], values[port['of']], port['type'] == 'move'
        told = dict(port=name)
        if ask is None:
            return found, given, AGENT_OFF if agent else NO_MODEL, told
        at = plugin_ask._moment(node, values, port['of'], None)
        begins = clip['first'] / plugin_edit.FPS if isinstance(clip, dict) else 0.
        target = 'freevideo/plugin-ask/%s-find.png' % identity
        kept = Path(inputs) / target
        kept.parent.mkdir(parents=True, exist_ok=True)
        parts = []
        try:
            shown = plugin_ask.frame(clip['part'] if isinstance(clip, dict) else clip, begins + at)
            full, shown = shown, picture_size.within(shown, plugin_ask.LONGER, Image.Resampling.LANCZOS)
            shown.save(kept, 'PNG')
            words = str(values[words_of(node, port, agent)])

            def closer(box):
                wide, high = full.size
                part = full.crop((int(box[0] * wide), int(box[1] * high), max(int(box[0] * wide) + 1, round(box[2] * wide)), max(int(box[1] * high) + 1, round(box[3] * high))))
                larger = plugin_ask.LONGER / max(part.size)
                name = 'freevideo/plugin-ask/%s-find-%d.png' % (identity, len(parts) + 1)
                parts.append(Path(inputs) / name)
                part.resize([max(1, round(side * larger)) for side in part.size], Image.Resampling.LANCZOS).save(parts[-1], 'PNG')
                return name

            def asked():        # the person's own agent is asked once only: each look is a question to it
                return find(words, target, ask, **(dict(move=True) if moves else {}) if agent else dict(closer=closer))
            if agent:       # asked anew each time: it may know more by then, and says itself what became of it
                made = asked()
            else:
                key = hashlib.sha256(shown.tobytes() + repr((shown.size, words)).encode('utf-8', 'surrogatepass')).digest()
                made = KNOWN.answer(key, asked, getattr(ask, 'stop', None) or (lambda: False))
        finally:
            for one in (kept, *parts):
                with suppress(OSError):
                    one.unlink()
        made = made if isinstance(made, dict) else {}
        places, state = boxes(made.get('boxes')), made.get('state')
        if places:
            found[name] = dict(at=at, boxes=places)
        if state == 'several':
            return found, given, SEVERAL, dict(told, at=at, boxes=places)
        if state != 'found' or not places:
            why = getattr(ask, 'why', None) if agent and state != 'none' else None
            if why in AGENT:
                said = str(getattr(ask, 'said', None) or '').strip()[:SAID]
                return found, given, AGENT[why], dict(agent_said=said) if why == 'declined' and said else {}
            return found, given, NONE if state == 'none' else UNANSWERED, told
        try:
            given[name] = plugin_edit.read(port, chosen(port, at, places, made.get('to')))
        except ValueError:      # a thing that is only ever moved, and nothing said where to
            return found, given, NONE, told
    return found, given, None, {}
