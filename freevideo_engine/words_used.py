"""What a saved video was really made with, beside the words its person wrote (GET /freevideo/library/prompt?versions=1).

Prompt enhance writes the words again, a long video is divided and each part has its own, a canvas may send English for
another language. What only changes how the same words are put down is no difference: a "@name" written out, a picture's
number, blanks, time lines in the model's notation, trigger words in front. A video that kept no words of its person
is given none: nothing is guessed."""
from pathlib import Path
import re

from . import comfy_library as library

_MEDIA = re.compile(r'<(?:Picture|Video|Audio) \d+>')
_MARK = re.compile(r'<Subject \d+>|\[Shot \d+\]|</?d>')
_AT = re.compile(r'@(?=\w)')
LONGEST = 999                   # seconds, more than a line of time can name on any video


def _said(text):
    """The text as its words are compared: without what the names were defined as, each name in its place."""
    if library._DEFINITIONS.match(text):
        head = text.lstrip()
        end = library._DEFINED.search(head) or library._AFTER.search(head)
        names = dict(re.findall(r'<Subject (\d+)> is ([^\n]*?)(?: \(also called [^()\n]*\))?[:.](?=\s|$)', head[:end.end()] if end else head))
        text = re.sub(r'<Subject (\d+)>', lambda found: names.get(found[1], found[0]), head[end.end():] if end else '')
    return _MEDIA.sub(' ', _AT.sub('', text)).lower()


def _in_short(own, sent):
    """Whether the words are the ones of the sections sent, as the creation panel's box shows them: the picture's description
    first, its subjects by what they are."""
    if not library._was_sent(own, sent, False):
        return False
    shown = iter(library._WORD.findall(own.strip().split('\n\n')[0].lower()))
    picture = library._description(sent, library._VISUAL_FIELD.search(sent))
    return all(word in shown for word in library._WORD.findall(_MARK.sub(' ', picture).lower()))


def same(own, sent):
    """Whether the words sent are the person's own, put down for the model."""
    from .canvas_objects import cut_words
    from .timed_prompt import timed_text
    if library._REWRITTEN.match(sent) and not library._REWRITTEN.match(own):
        return _in_short(own, sent)
    after = _said(sent)
    found = list(library._WORD.finditer(after))
    for text in (own, timed_text(own, LONGEST, cut_words())):
        words = library._WORD.findall(_said(text))
        if not words or [one[0] for one in found[-len(words):]] != words:
            continue
        # What stands in front is trigger words or a mark, which end there; never the beginning of the same sentence.
        front = after[:found[-len(words)].start()].rstrip(' \t"\'“「[(')
        if len(found) == len(words) or front.endswith(tuple(',.:\n，。：')):
            return True
    return False


def _asked(saved):
    """The words a canvas's or an assistant's run was asked for, as its record keeps them, or None."""
    own = library._own_words(saved)
    if own is None:
        agent = saved.get('freevideo_agent') if isinstance(saved, dict) else None
        own = agent.get('asked') if isinstance(agent, dict) else None
        if isinstance(own, str) and library._DEFINITIONS.match(own):
            own = library._names_back(own)
    return own if isinstance(own, str) and own.strip() else None


def versions(output_directory, identity):
    """{own, sent}, or {own, parts: [text…]} of a video put together from parts; {} when both are the same words, or one
    of them is not kept any more. `less` with them: only the words of "less speech" were put around the person's own."""
    from .comfy_chain import description, part_videos
    root = Path(output_directory).resolve() / 'FreeVideo'
    folder = library._video(output_directory, identity).parent
    made = library._first_made(output_directory, folder)
    identity = made.relative_to(root).as_posix()
    parts, seen = part_videos(identity), {identity}
    while not parts:        # a larger copy of a joined video, which kept no workflow of its own
        state = library._saved_json(root / identity / 'comfy-request.json', root)
        source = state.get('upscaled_work') if isinstance(state, dict) else None
        earlier = library._identity_of(output_directory, source) if isinstance(source, str) else None
        if earlier is None or earlier in seen or len(seen) > 8:
            break
        seen.add(earlier)
        identity, parts = earlier, part_videos(earlier)
    if len(parts) > 1:
        own = _asked(library._saved_json(root / parts[0] / 'workflow.json', root))
        if own is None:
            sent = description(identity)        # None: its parts were described one by one, there is no other text
            found = library.whole_words(output_directory, parts[0], sent) if sent is not None else []
            own = found[0] if len(found) == 1 else sent
            if not own or library._REWRITTEN.match(own) and not found:
                return {}
            if library._DEFINITIONS.match(own):
                own = library._names_back(own)
        texts = [library.prompt_text(output_directory, part) for part in parts]
        return dict(own=own.strip(), parts=texts) if all(texts) else {}
    sent = library.prompt_text(output_directory, made.relative_to(root).as_posix())
    if not sent:
        return {}
    own = _asked(library._saved_json(made / 'workflow.json', root))
    if own is None:
        own = library._kept_words(output_directory, made, sent, bool(library._DEFINITIONS.match(sent)))
    if own is None:
        return {}
    from .less_speech import same_words
    if same_words(own, sent):       # said as what it is: only that was put around them
        return dict(own=own.strip(), sent=sent, less=True)
    return {} if same(own, sent) else dict(own=own.strip(), sent=sent)
