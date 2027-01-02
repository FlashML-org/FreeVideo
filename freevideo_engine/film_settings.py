"""The settings a video carries when its person asks for a download with them: the words they wrote, the size, the length
and the quality level, as one JSON text under one key (comfy_metadata.SETTINGS_KEY). A plain download, a share and the
library's own file carry none.

The file goes to other people, so nothing else is written: no seed, LoRA, model or file name, no path, title or date, and
no words but the person's own. A character's or a picture's "@name" is often a file's or a real person's name: it is
written as the <Picture N> it stood for, and words in which one cannot be told are left out whole."""
import json
from pathlib import Path
import re

from . import comfy_library as library

VERSION = 1
MOST_LETTERS = 15000                    # of the words; longer ones are left out, never cut
_MEDIA = re.compile(r'<(?:Picture|Video|Audio) \d+>')
_NAMED = re.compile(r'@(?=[^\s@])')     # an "@" with something right after it
# The definitions in front of a prompt (agent/cast_mention.py): who or what, up to the picture that shows it.
_START = re.compile(r'<Subject (\d+)> is |(?<!\S)(?:setting|prop): ')
_END = re.compile(r'[:.](?=\s|$)|\n')
_SHOWN = re.compile(r'<(?:Picture|Audio) \d+>(?= is | shows? | to <|, <| and <)')
_FILE_END = re.compile(r'\.[A-Za-z0-9]{1,5}$')


def _defined(head):
    """(subject number or None, name, where the name begins, its picture) of each definition. Each part is looked for
    once, never back again: the words may be a stranger's, made to take long."""
    at = 0
    while start := _START.search(head, at):
        end = _END.search(head, start.end())
        if end is None:
            return
        if end[0] == '\n':              # no name on this line
            at = end.end()
            continue
        shown = _SHOWN.search(head, end.start())
        if shown is None:
            return
        yield start[1], head[start.end():end.start()], start.end(), shown[0]
        at = shown.end()


def _people(sent):
    """([(name, what the prompt says from the name on, its picture)], {subject number: picture}, the prompt's own text) of
    a prompt with its names written out."""
    head = sent.lstrip()
    end = library._DEFINED.search(head) or library._AFTER.search(head)
    head, body = (head[:end.end()], head[end.end():]) if end else (head, '')
    rows, subjects = [], {}
    for number, name, at, shown in _defined(head):
        rows.append((name, head[at:], shown))
        if number:
            subjects[number] = shown
    return rows, subjects, body


def _unnamed(words, rows):
    """(the words with every "@name" as its picture, those names), or None when one is left that cannot be told."""
    names = [name for name, _, _ in rows]
    if len(set(names)) != len(names) or not all(names):
        return None                     # two of one name: which one an "@" means is not in the prompt
    out, at, gone = '', 0, []
    for mark in _NAMED.finditer(words):
        if mark.start() < at:
            return None
        rest = words[mark.end():]
        fits = [(name, said, shown) for name, said, shown in rows if rest.startswith(name)
                and not (re.search('[A-Za-z0-9_]$', name) and re.match('[A-Za-z0-9_]', rest[len(name):]))]
        if not fits:
            return None
        name, said, shown = max(fits, key=lambda row: len(row[0]))
        same = 0                        # a name with a full stop in it ("Dr. Lin") is longer than what was read of it
        while same < min(len(rest), len(said)) and rest[same] == said[same]:
            same += 1
        if re.search(r'\w', rest[len(name):same]):
            return None
        number = re.match(r' #\d+(?!\w)', rest[len(name):])      # "@Ann #2": the second card of that name
        out, at = out + words[at:mark.start()] + shown, mark.end() + len(name) + (number.end() if number else 0)
        gone.append(name)
    return out + words[at:], gone


def _replaced(own, text):
    """The names whose "@name" is a picture in the text, or None when the two do not agree. The words between two names
    are the same in both, so each name is what is left of them, read from the end."""
    marks, at, names = [mark.start() for mark in _NAMED.finditer(own)], len(text), []
    for mark, end in zip(reversed(marks), [len(own), *reversed(marks)]):
        same = 0
        while same < min(end - mark - 1, at) and own[end - same - 1] == text[at - same - 1]:
            same += 1
        at -= same
        picture = re.search(r'<(?:Picture|Video|Audio) \d{1,4}>$', text[max(0, at - 16):at])
        if picture is None:
            return None
        names.append(own[mark + 1:end - same])
        at -= len(picture[0])
    return names if text[:at] == own[:marks[0] if marks else len(own)] else None


def _still_there(names, text):
    """Whether one of the names, or a file's without its ending, stands in the text once more, written without the "@"."""
    for name in {part for name in names for part in (name, _FILE_END.sub('', name))}:
        name = name.strip()
        ends = [r'(?<![A-Za-z0-9_])' if re.match('[A-Za-z0-9_]', name) else '', r'(?![A-Za-z0-9_])' if re.search('[A-Za-z0-9_]$', name) else '']
        if name and re.search(ends[0] + re.escape(name) + ends[1], text, re.IGNORECASE):
            return True
    return False


def _only_theirs(text, own):
    """Whether the text says nothing but the person's words, in their order, with a picture for each of their names."""
    rest = iter(library._WORD.findall(own.lower()))
    return (len(_MEDIA.findall(text)) >= len(_NAMED.findall(own))
            and all(word in rest for word in library._WORD.findall(_MEDIA.sub(' ', text).lower())))


def clean_words(own, sent, *, loras=False):
    """The person's words as another person may read them, or None. own: as they were typed, None when that was not kept;
    sent: as the model was given them, which may be a rewrite. loras: its trigger words may stand in what was sent."""
    if library._DEFINITIONS.match(sent):
        rows, subjects, body = _people(sent)
        if ' (also called ' in sent[:len(sent) - len(body)]:
            return None                 # written only where another name of somebody stands in the words without its "@"
    else:
        rows, subjects, body = [], {}, sent
    if own is None:
        if library._REWRITTEN.match(sent) or library._DEFINITIONS.match(sent) or loras:
            return None                 # not known to be their words
        own = sent
    own = own.strip()
    if len(own) > MOST_LETTERS:
        return None
    text, gone = (None if library._DEFINITIONS.match(own) or library._REWRITTEN.match(own) else _unnamed(own, rows)) or (None, [])
    # A picture's name is known only from what was sent in its place. A place's and a thing's stand there as they are.
    if text is None and not library._REWRITTEN.match(sent) and not any(name and name.lower() in body.lower() for name, _, _ in rows):
        body = re.sub(r'<Subject (\d+)>', lambda found: subjects.get(found[1]) or found[0], body)
        if '<Subject ' not in body and not _NAMED.search(body) and _only_theirs(body, own):
            text, gone = body.strip(), _replaced(own, body.strip())
    text = (text or '').strip()
    return text if text and len(text) <= MOST_LETTERS and gone is not None and not _still_there(gone, text) else None


def _own(output_directory, identity, sent):
    from .words_used import _asked
    root = Path(output_directory).resolve() / 'FreeVideo'
    made = library._first_made(output_directory, library._video(output_directory, identity).parent)
    own = _asked(library._saved_json(made / 'workflow.json', root))
    if own is None:
        own = library._kept_words(output_directory, made, sent, bool(library._DEFINITIONS.match(sent)))
    return own


def _whole(value, most):
    return type(value) is int and 0 < value <= most


def settings_of(output_directory, identity):
    """What a download of this video carries, or None for one that kept no prompt (an edit, a joined film) or is not
    listed. No `prompt` in it: it could not be told apart from a name or a rewrite."""
    row = library.library_video(output_directory, identity)
    sent = library.prompt_text(output_directory, identity) if row is not None else None
    if not sent:
        return None
    result = dict(v=VERSION)
    made = row.get('settings') or {}
    words = clean_words(_own(output_directory, identity, sent), sent, loras=bool(made.get('loras')))
    if words is not None:
        result['prompt'] = words
    shape = (row.get('preview_geometry') if row.get('preview') else None) or row.get('geometry') or {}
    if _whole(shape.get('width'), 16384) and _whole(shape.get('height'), 16384):
        result.update(width=shape['width'], height=shape['height'])
    seconds = shape.get('seconds', (row.get('geometry') or {}).get('seconds'))
    if type(seconds) in (int, float) and 0 < seconds < 86400:
        result['seconds'] = round(seconds, 3)
    if isinstance(made.get('level'), str):
        result['quality'] = made['level']
    return result if len(result) > 1 else None


def text_of(settings):
    return json.dumps(settings, ensure_ascii=False, separators=(',', ':'))
