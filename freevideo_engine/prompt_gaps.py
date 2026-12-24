"""The prompt's placeholders of media that is gone, cut from a canvas card's prompt as the creation panel cuts them
before it sends one (web/prompt_references.js referenceGaps and withoutReferenceGaps; tests/test_canvas_objects.py and
tests/prompt_references.mjs run the same cases). The page writes them in its own language, which the server does not
know, so every language file's wording counts. Standard library only."""
from functools import lru_cache
import json
import re

from . import i18n


@lru_cache(maxsize=1)
def _pattern():
    """"[Removed reference]" and "[Turned off: name]" in any language's exact form."""
    removed, off = {'[Removed reference]'}, {'[Turned off: {name}]'}
    for tag in i18n.available_languages(drafts=True):
        words = json.loads((i18n.LOCALES / (tag + '.json')).read_text(encoding='utf-8'))
        for found, key in ((removed, '[Removed reference]'), (off, '[Turned off: {name}]')):
            if isinstance(words.get(key), str):
                found.add(words[key])
    forms = [re.escape(word) for word in sorted(removed)]
    forms += [r'[^\[\]\n]+?'.join(map(re.escape, form.split('{name}', 1))) for form in sorted(off) if '{name}' in form]
    return re.compile('|'.join(forms))


@lru_cache(maxsize=1)
def _removed():
    words = {'[Removed reference]'}
    for tag in i18n.available_languages(drafts=True):
        said = json.loads((i18n.LOCALES / (tag + '.json')).read_text(encoding='utf-8')).get('[Removed reference]')
        if isinstance(said, str) and said:
            words.add(said)
    return tuple(sorted(words))


def names_removed(text):
    """Whether the text still says "[Removed reference]" where it named media that is gone, in any language. Media that is
    only turned off was left out on purpose, and its words are cut."""
    return isinstance(text, str) and any(word in text for word in _removed())


def without_gaps(text):
    """The text without those placeholders and without the space that stood between one and the text before it (at the
    start of a line, the space after it)."""
    out, last = '', 0
    for gap in _pattern().finditer(text):
        before, end = out + text[last:gap.start()], gap.end()
        if before.endswith(' '):
            before = before[:-1]
        elif (not before or before.endswith('\n')) and text[end:end + 1] == ' ':
            end += 1
        out, last = before, end
    return out + text[last:]
