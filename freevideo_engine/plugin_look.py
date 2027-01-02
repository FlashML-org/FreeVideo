"""What a node made, looked at by the person's own assistant, and made another way where it is not what was asked for.

A video-edit node with `again` (interface 2) may bring `look(given, answer)`: `given` and `answer` are what `ask` was given and what it
found. It returns None for nothing to look at, or
    {'told': what the pictures show, 'questions': [{'text': …, 'good': 'yes' or 'no', 'must': True or False}], 'at': [shares of the length]}
FreeVideo makes the pictures: at each of these moments the video before and after, cut to the chosen part with as much again round it.
The assistant says yes or no to each question at each moment, and the worst moment counts. A film is good when every question that
must be is; else the node runs again with context.again one higher, TAKES films at most, and the one with the most good answers stays.

Only where the card has an assistant connected. One that is away, busy or silent changes nothing: the film made last stays. The
questions come out of the plugin's process and the answers from the assistant: both are read as data and no more.
"""
import json
import logging
import os
import re
import traceback
from contextlib import suppress
from pathlib import Path

from . import picture_size

log = logging.getLogger(__name__)

TAKES = 3
MOMENTS, QUESTIONS = 3, 10
TOLD, TEXT = 1000, 600       # characters
SECONDS = 180                # for the answer, once the assistant has it
LEAST = 170                  # px, the smallest part that is looked at
FOLDER, FILE = 'look', 'look.json'


def checked(made):
    """What `look` returned, as it is asked; None for nothing. ValueError says to the author what is wrong with it."""
    if made is None:
        return None
    if not isinstance(made, dict) or not set(made) <= {'told', 'questions', 'at'}:
        raise ValueError("look returns {'told': text, 'questions': [...], 'at': [...]}, or None")
    told, questions, moments = made.get('told', ''), made.get('questions'), made.get('at', [1 / 6, 1 / 2, 5 / 6])
    if not isinstance(told, str) or len(told) > TOLD:
        raise ValueError('look: told is text, at most %d characters' % TOLD)
    if not isinstance(questions, (list, tuple)) or not 1 <= len(questions) <= QUESTIONS:
        raise ValueError('look: questions is a list of at most %d' % QUESTIONS)
    asked = []
    for one in questions:
        if not isinstance(one, dict) or not set(one) <= {'text', 'good', 'must'} or not isinstance(one.get('text'), str) \
                or not 0 < len(one['text'].strip()) <= TEXT or one.get('good') not in ('yes', 'no') or type(one.get('must', True)) is not bool:
            raise ValueError("look: a question is {'text': at most %d characters, 'good': 'yes' or 'no', 'must': True or False}" % TEXT)
        asked.append(dict(text=one['text'].strip(), good=one['good'], must=one.get('must', True)))
    if not any(one['must'] for one in asked):
        raise ValueError('look: no question must be good, so nothing would be made again')
    if not isinstance(moments, (list, tuple)) or not 1 <= len(moments) <= MOMENTS or not all(type(at) in (int, float) and 0 <= at <= 1 for at in moments):
        raise ValueError('look: at is at most %d shares of the length, from 0 to 1' % MOMENTS)
    return dict(told=told.strip(), questions=asked, at=sorted(set(moments)))


# ---- in the plugin's process, once it has made its video

def write(node, values, given, outputs, out, words=None, answer=None, again=0):
    """The questions and their pictures into `out`/look, or why there are none, for the log; the film stays as it is then."""
    from . import plugin_ask, plugin_edit
    folder, why = Path(out) / FOLDER, None
    try:
        folder.mkdir()
        asked = checked(node['look'](dict(plugin_ask.told(node, values, words), again=again), answer))
        before = plugin_edit.edited(node.get('kind'), node['inputs'])
        after = next(port['name'] for port in node['outputs'] if port['type'] == 'video')
        if asked is None or not given.get(before):
            why = 'the plugin asks nothing about this one'
            return
        marks = next((given.get(port['name']) for port in node['inputs'] if port['type'] in ('mask', 'move') and port.get('of') == before), None)
        marks = [marks['from'], marks['to']] if isinstance(marks, dict) else [marks] if marks else []      # a move: where it was, and where it goes
        span = next((given.get(port['name']) for port in node['inputs'] if port['type'] == 'range' and port.get('of') == before), None)
        begins, ends = (span['start'], span['end']) if span else (0., plugin_edit.length(given[before]))
        pairs = []
        for share in asked.pop('at'):
            second = begins + (ends - begins) * share
            shown = plugin_ask.frame(given[before], second).convert('RGB')
            part = _part(marks, second, shown.size)
            if part is None:         # the chosen thing is not in this picture
                continue
            made = plugin_ask.frame(outputs[after], second).convert('RGB')
            pair = []
            for name, picture in (('before', shown), ('after', made if made.size == shown.size else picture_size.resize(made, shown.size))):
                picture = picture_size.within(picture.crop(part), plugin_ask.LONGER)
                pair.append('%s%d.png' % (name, len(pairs)))
                picture.save(folder / pair[-1])
            pairs.append(pair)
        if pairs:
            (folder / FILE).write_text(json.dumps(dict(asked, pairs=pairs)), encoding='utf-8')
        else:
            why = 'nothing is chosen in any of the pictures'
    except Exception as error:   # noqa: BLE001 - the film is made: it stays, looked at or not
        traceback.print_exception(error)
        where = traceback.extract_tb(error.__traceback__)[-1]
        why = '%s in %s, line %s' % (type(error).__name__, Path(where.filename).name, where.lineno)      # not what it said: that may be the person's words
    finally:
        if why:
            with suppress(OSError):
                (folder / FILE).write_text(json.dumps(dict(why=why)), encoding='utf-8')


def _part(marks, second, size):
    """(left, top, right, bottom) of what is looked at: the chosen part and as much again round it, the whole picture without one;
    None where nothing is chosen in this picture."""
    if not marks:
        return 0, 0, *size
    from .picture_open import open_picture
    from .plugin_ask import frame
    boxes = []
    for path in dict.fromkeys(marks):
        if Path(path).suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp'):
            with open_picture(path) as opened:
                area = opened.convert('L')
        else:
            area = frame(path, second).convert('L')
        boxes.append(picture_size.resize(area, size).point(lambda light: 255 if light > 127 else 0).getbbox())
    boxes = [box for box in boxes if box]
    box = (*map(min, zip(*(box[:2] for box in boxes))), *map(max, zip(*(box[2:] for box in boxes)))) if boxes else None
    if box is None:
        return None
    wide, high = (max(LEAST, 2 * (box[end] - box[end - 2])) for end in (2, 3))
    across, down = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return (int(max(0, across - wide / 2)), int(max(0, down - high / 2)), int(min(size[0], across + wide / 2)), int(min(size[1], down + high / 2)))


# ---- in the engine's

def read(out):
    """What a plugin's process left to be looked at, looked at again; None for nothing."""
    folder = Path(out) / FOLDER
    try:
        if (folder / FILE).stat().st_size > 64 * 1024:
            return None
        found = json.loads((folder / FILE).read_text(encoding='utf-8'))
        if set(found) == {'why'}:
            log.info('What a plugin made is not looked at: %s', re.sub(r'[^\w ,.-]', '', str(found['why']))[:200])
            return None
        pairs = found.pop('pairs')
        asked = checked(found)
        if not isinstance(pairs, list) or not 1 <= len(pairs) <= MOMENTS or not all(
                isinstance(pair, list) and len(pair) == 2 and all(isinstance(name, str) and re.fullmatch(r'\w{1,64}\.png', name) for name in pair) for pair in pairs):
            return None
        return dict(asked, pairs=pairs)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def text(asked):
    count = len(asked['pairs'])
    shown = 'Pictures 1 and 2 are a pair' + ''.join(', %d and %d the next' % (2 * n + 1, 2 * n + 2) for n in range(1, count))
    return ('%s: one moment of a video before an edit, and the same moment after it. %s\n\n'
            'Look closely at what the pictures really show. Answer each question for each pair, in their order: true for yes, false for no.\n%s'
            % (shown, asked['told'], '\n'.join('q%d: %s' % (n, one['text']) for n, one in enumerate(asked['questions'], 1))))


def schema(asked):
    count = len(asked['pairs'])
    keys = ['q%d' % n for n in range(1, len(asked['questions']) + 1)]
    return dict(type='object', additionalProperties=False, required=keys,
                properties={key: dict(type='array', items=dict(type='boolean'), minItems=count, maxItems=count) for key in keys})


def verdict(asked, answer):
    """{'good', 'score'} of an answer: the worst moment of each question counts."""
    right = []
    for number, one in enumerate(asked['questions'], 1):
        said = answer['q%d' % number]
        right.append(all(said) if one['good'] == 'yes' else not any(said))
    return dict(good=all(well for well, one in zip(right, asked['questions']) if one['must']), score=sum(right))


def judged(out, agent, inputs, identity):
    """The assistant's verdict on what lies in `out`, None without one. Its pictures lie in FreeVideo's input folder while it looks."""
    from .plugin_ask import _picture_again
    asked = read(out)
    if asked is None:
        return None
    folder, placed = Path(inputs) / 'freevideo' / 'plugin-look', []
    with suppress(OSError):
        for left in folder.glob('p-*.png'):       # of a run FreeVideo was ended in: one runs at a time
            left.unlink()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for name in (name for pair in asked['pairs'] for name in pair):
            source = Path(out) / FOLDER / name
            if source.is_symlink() or not source.is_file():
                return None
            kept = folder / ('%s-%d.png' % (identity, len(placed)))
            placed.append(kept)
            _picture_again(source, kept)
        answer = agent(text(asked), ['freevideo/plugin-look/' + path.name for path in placed], schema=schema(asked))
        return None if answer is None else verdict(asked, answer)
    finally:
        for path in placed:
            with suppress(OSError):
                os.unlink(path)
