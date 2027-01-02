"""One question to the prompt model on this computer, or two, before a node runs.

A node of interface 2 may bring `ask(given)`, which returns {'system': its rules, 'text': the question, 'pictures': [input
names]}, or None for no question. FreeVideo asks the local prompt model and lets it go again before the run has the graphics
card; the run finds the answer as context.answer, a dict of words, numbers and true or false, or None.
A list of at most two questions is answered by a list as long, None for the one without a usable answer; the model is loaded
once, and the limits hold for both together. Where nothing was asked (no model here, a wrong question) it is None all the same.

`ask` runs in a process of the plugin's own that sees no graphics card. It reads no file: a video or a picture is told as the words
it was made from (or ''), a selection as whether there is one, a range and a move as their numbers, everything else as
run gets it. A node with `again` finds there under that name how often another way was asked for.
It names pictures by input and never by place; FreeVideo makes them: a video as the frame the selection is on, a selection as
that frame with the chosen part outlined.

The model's answer is only ever data: what is too large or not one flat object is no answer at all, and nothing in it is read as a
path, a model or a setting here. Without a model, with a wrong question or no usable answer the node runs all the same.
"""
import json
import logging
import math
import os
import re
from contextlib import suppress
from pathlib import Path

from . import picture_size

log = logging.getLogger(__name__)

SYSTEM, TEXT, ANSWER = 8 * 1024, 4 * 1024, 4 * 1024      # bytes
OWN = 16 * 1024      # an answer with the person's own description in it
PICTURES = 2
MOST = 2                                                 # questions
LONGER = 1024                                            # px, the longer side of a picture that is shown
QUESTION, REPLY = 'question.json', 'answer.json'
KEYS = {'system', 'text', 'pictures'}
SHOWN = ('image', 'video', 'mask', 'move')


def checked(made, node):
    """The question as it is asked, None for none. ValueError says to the author what is wrong with it."""
    if made is None:
        return None
    if not isinstance(made, (list, tuple)):
        return _question(made, node)
    if not 1 <= len(made) <= MOST:
        raise ValueError('ask returns at most %d questions, or None for none' % MOST)
    asked = [_question(one, node) for one in made]
    for key, most in (('system', SYSTEM), ('text', TEXT)):
        if sum(len(one[key].encode('utf-8', 'replace')) for one in asked) > most:
            raise ValueError('ask: %s is longer than %d KB, all questions together' % (key, most // 1024))
    if len(_shown(asked)) > PICTURES:
        raise ValueError('ask: at most %d pictures, all questions together' % PICTURES)
    return asked


def _shown(questions):
    return list(dict.fromkeys(name for one in questions for name in one['pictures']))


def _question(made, node):
    if not isinstance(made, dict) or not set(made) <= KEYS:
        raise ValueError("ask returns {'system': text, 'text': text, 'pictures': [input names]}, or None")
    for key, most in (('system', SYSTEM), ('text', TEXT)):
        if not isinstance(made.get(key, ''), str):
            raise ValueError('ask: %s is text' % key)
        if len(made.get(key, '').encode('utf-8', 'replace')) > most:
            raise ValueError('ask: %s is longer than %d KB' % (key, most // 1024))
    if not made.get('text', '').strip():
        raise ValueError('ask: text is the question, and it is empty')
    pictures = made.get('pictures') or []
    names = {port['name'] for port in node['inputs'] if port['type'] in SHOWN and 'many' not in port}
    if not isinstance(pictures, (list, tuple)) or len(pictures) > PICTURES or not all(isinstance(name, str) and name in names for name in pictures):
        raise ValueError('ask: pictures names at most %d of %s' % (PICTURES, ', '.join(sorted(names)) or 'its pictures (it has none)'))
    return dict(system=made.get('system', ''), text=made['text'], pictures=list(dict.fromkeys(pictures)))


def answer(value, most=ANSWER):
    """What the model said, as the node reads it: one flat object of words, numbers and true or false; else None."""
    if not isinstance(value, dict) or not value:
        return None
    for key, item in value.items():
        if not isinstance(key, str) or type(item) not in (str, int, float, bool) or type(item) is float and not math.isfinite(item):
            return None
    try:
        return dict(value) if _size(value) <= most else None
    except ValueError:       # half of a character
        return None


def _size(value):
    return len(json.dumps(value, ensure_ascii=False).encode('utf-8'))


def answers(value, most=ANSWER):
    """`answer` to one question; to a list of them a list as long, None for one that is no answer or has no room left beside
    the one before it."""
    if not isinstance(value, list):
        return answer(value, most)
    if not 1 <= len(value) <= MOST:
        return None
    kept = []
    for one in value:
        said = answer(one, most)
        most -= 0 if said is None else _size(said)
        kept.append(said)
    return kept


def own_answer(value, name):
    """The last answer with the person's own description in it under `name`, in the first where there are two; None where it is not one."""
    kept = answers(value, OWN)
    if written(kept, name) is None or isinstance(kept, list) and [one is None for one in kept] != [one is None for one in value]:
        return None
    return kept


def written(value, name):
    """The description in an answer, as it is written there; None without one."""
    first = value[0] if isinstance(value, list) and value else value
    words = first.get(name) if isinstance(first, dict) else None
    return words if isinstance(words, str) and words.strip() else None


# ---- in the plugin's process

def told(node, values, words=None):
    """What `ask` is given: no place of any file. `words`: {file: what it was made from}."""
    from . import plugin_host as host
    given = {}
    for port in node['inputs']:
        name, kind = port['name'], port['type']
        value = values.get(name)
        if kind == 'range':
            given[name] = value and dict(value)
        elif kind == 'move':
            given[name] = value and dict(dx=value['dx'], dy=value['dy'])
        elif kind == 'mask':
            given[name] = bool(value)
        elif kind in host.MEDIA_TYPES:
            files = value if isinstance(value, list) else [value]
            said = [str((words or {}).get(_file(one)) or '') for one in files if one]
            given[name] = said if isinstance(value, list) else said[0] if said else None
        else:
            given[name] = host._value(port, value if name in values else port.get('default'))
    return given


def _file(value):
    return str(value.get('part')) if isinstance(value, dict) else str(value)


def write(node, values, words, out, own=(), again=0):
    """Has the author's function make its question and FreeVideo its pictures, into `out`. 0 in any case: a question that cannot
    be asked is said in the log and to the author who tries the node, and the run goes on without."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        given = told(node, values, words)
        question = checked(node['ask'](dict(given, again=again) if node.get('again') else given), node)
        if question is not None:
            asked = question if isinstance(question, list) else [question]
            shown = {name: picture(node, values, name, out, own) for name in _shown(asked)}
            for one in asked:
                one['pictures'] = [shown[name] for name in one['pictures']]
        (out / QUESTION).write_text(json.dumps(dict(question=question)), encoding='utf-8')
    except Exception as error:   # noqa: BLE001 - without the question, the node still runs
        import traceback
        traceback.print_exception(error)
        (out / QUESTION).write_text(json.dumps(dict(question=None, problem=str(error)[:300])), encoding='utf-8')
    return 0


def picture(node, values, name, out, own):
    """The name of a small PNG in `out` that shows an input."""
    from .plugin_node_run import _media_in
    from PIL import Image
    ports = {port['name']: port for port in node['inputs']}
    port = ports[name]
    chosen = port['type'] in ('mask', 'move')
    under = ports[port['of']] if chosen else port
    if values.get(under['name']) is None or chosen and values.get(name) is None:
        raise ValueError('ask: there is nothing in %s to show' % name)
    marks = values.get(name) if chosen else next((values.get(row['name']) for row in node['inputs'] if row['type'] in ('mask', 'move') and row.get('of') == name), None)
    path = _media_in(_file(values[under['name']]), own)
    if under['type'] == 'video':
        seconds = _moment(node, values, under['name'], marks)
        begins = values[under['name']]['first'] / _fps() if isinstance(values[under['name']], dict) else 0.
        shown = frame(path, begins + seconds)
    else:
        from .plugin_upright import eight_bits, open_picture
        from PIL import ImageOps
        with open_picture(path) as source:
            shown = eight_bits(ImageOps.exif_transpose(source)).convert('RGB')
    if chosen:
        shown = outlined(shown, _area(marks, shown.size, own, 0. if under['type'] != 'video' else seconds))
    shown = picture_size.within(shown, LONGER, Image.Resampling.LANCZOS)
    target = out / ('%s.png' % name)
    shown.save(target)
    return target.name


def _fps():
    from .plugin_edit import FPS
    return FPS


def _moment(node, values, video, marks):
    """The second the selection was made at, within the chosen stretch; else where that begins."""
    span = next((values.get(row['name']) for row in node['inputs'] if row['type'] == 'range' and row.get('of') == video), None) or {}
    at = marks.get('at', 0.) if isinstance(marks, dict) else 0.
    begins, ends = span.get('from') or 0., span.get('to')
    return begins if at < begins or ends is not None and at >= ends else at


def frame(path, second):
    """The picture shown at this second, upright; the last one where the video ends before."""
    from PIL import Image
    from . import video_colour
    from .editor_frames import shown_pixels
    from .plugin_upright import open_media
    with open_media(path) as source:
        track, found = source.streams.video[0], None
        zero = float((track.start_time or 0) * track.time_base)
        if second > 1:
            source.seek(int((zero + second) * 1_000_000))
        for one in video_colour.frames(source, track):
            if found is not None and one.pts is not None and float(one.pts * track.time_base) - zero > second + 1e-3:
                break
            found = one
        if found is None:
            raise ValueError('not_media')
        return Image.fromarray(shown_pixels(found, track.sample_aspect_ratio))


def _area(marks, size, own, second):
    """[L] white where chosen: what was painted here, or a mask from another node."""
    from PIL import Image, ImageChops, ImageDraw
    from . import region_video
    from .picture_open import open_picture
    if not isinstance(marks, dict):
        from .plugin_node_run import _chosen, _media_in
        from .canvas_objects import INPUT_KINDS
        path = _media_in(marks, own)
        if INPUT_KINDS.get(Path(path).suffix.lower()[1:]) == 'video':
            return picture_size.resize(frame(path, second).convert('L'), size)
        with open_picture(path) as mask:
            return picture_size.resize(_chosen(mask), size)
    area, around = Image.new('L', size, 0), max(6, round(min(size) * .05))
    for taken in (False, True):
        for shape in marks['shapes']:
            if shape['subtract'] is not taken:
                continue
            if shape['kind'] == 'rect':
                one = region_video._rect_mask(size, shape)
            elif taken:       # a point says "not this thing", and which thing that is nobody knows yet
                continue
            else:
                one, x, y = Image.new('L', size, 0), shape['x'] * size[0], shape['y'] * size[1]
                ImageDraw.Draw(one).ellipse((x - around, y - around, x + around, y + around), fill=255)
            area = ImageChops.subtract(area, one) if taken else ImageChops.lighter(area, one)
    return area


def outlined(shown, area):
    """The picture with a line round the chosen part, one that is seen on any colour."""
    from PIL import ImageChops, ImageFilter
    wide = max(3, round(max(shown.size) / 250)) | 1
    area = area.point(lambda light: 255 if light > 127 else 0)
    inner, outer = area.filter(ImageFilter.MaxFilter(wide)), area.filter(ImageFilter.MaxFilter(2 * wide + 1))
    shown = shown.copy()
    shown.paste((0, 0, 0), mask=ImageChops.subtract(outer, inner))
    shown.paste((255, 0, 0), mask=ImageChops.subtract(inner, area))
    return shown


# ---- in the engine's

def read(out):
    """The question a plugin's process left, looked at again; None for none."""
    out = Path(out)
    try:
        if (out / QUESTION).stat().st_size > 8 * (SYSTEM + TEXT):       # JSON writes a letter in six at most
            return None
        question = json.loads((out / QUESTION).read_text(encoding='utf-8'))['question']
        asked = question if isinstance(question, list) else [question]
        if question is None or not 1 <= len(asked) <= MOST or not all(set(one) == KEYS and all(isinstance(one[key], str) for key in ('system', 'text')) for one in asked) \
                or sum(len(one['system'].encode()) for one in asked) > SYSTEM or sum(len(one['text'].encode()) for one in asked) > TEXT:
            return None
        if not all(isinstance(one['pictures'], list) and all(isinstance(name, str) and re.fullmatch(r'\w{1,64}\.png', name) for name in one['pictures']) for one in asked) \
                or len(_shown(asked)) > PICTURES:
            return None
        return question
    except (OSError, ValueError, KeyError, TypeError):
        return None


def put(question, out, ask, inputs, identity):
    """The model's answer to it, or None. Its pictures lie in FreeVideo's input folder, where the model's job finds them, while it is asked."""
    asked, several = question if isinstance(question, list) else [question], isinstance(question, list)
    none = [None] * len(asked) if several else None
    placed, folder = {}, Path(inputs) / 'freevideo' / 'plugin-ask'
    for left in folder.glob('p-*-?.png'):       # of a question FreeVideo was ended in: one is asked at a time
        with suppress(OSError):
            left.unlink()
    try:
        for number, name in enumerate(_shown(asked)):
            source, target = Path(out) / name, 'freevideo/plugin-ask/%s-%d.png' % (identity, number)
            if source.is_symlink() or not source.is_file():
                return none
            kept = Path(inputs) / target
            kept.parent.mkdir(parents=True, exist_ok=True)
            _picture_again(source, kept)
            placed[name] = target
        given = [(one['system'].strip() + '\n\n' + one['text'] if one['system'].strip() else one['text'], [placed[name] for name in one['pictures']]) for one in asked]
        if not several:
            return answer(ask(*given[0], schema={'type': 'object'}, max_tokens=1500))
        try:
            each = getattr(ask, 'each', None)      # an agent is asked one thing after the other
            said = each(given, schema={'type': 'object'}, max_tokens=1500) if each else [ask(*one, schema={'type': 'object'}, max_tokens=1500) for one in given]
            return answers(said) or none
        except Exception as error:   # noqa: BLE001 - not answered in time, or taken back: the list is as long all the same
            log.warning('The questions of a plugin were not answered (%s)', type(error).__name__)
            return none
    finally:
        for target in placed.values():
            with suppress(OSError):
                os.unlink(Path(inputs) / target)


def _picture_again(source, kept):
    """Read and written anew: what a plugin's process left is taken as a picture and nothing else."""
    from .picture_open import open_stored
    with open_stored(source, formats=('PNG',)) as shown:
        if max(shown.size) > LONGER:
            raise ValueError('too large')
        shown.convert('RGB').save(kept, 'PNG')
