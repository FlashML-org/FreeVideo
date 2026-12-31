"""Chinese written in Traditional characters, as Taiwan writes them, word by word.

The words stay the ones that were said: only the characters change, one for one, so whatever is timed by character keeps
its times. The table comes from OpenCC (scripts/hant_words.py). Text in another language must not be given to it: Japanese
uses some of the same characters.
"""
from functools import lru_cache
from pathlib import Path
import json

from . import packed_text

WORDS = Path(__file__).parent / 'word_tables' / 'hant_words.json'


def entries():
    """{word: how it is written, '' where its characters say so}, as scripts/hant_words.py made it."""
    return json.loads(packed_text.read(WORDS))


@lru_cache(maxsize=1)
def _table():
    single, words = {}, {}
    for key, value in entries().items():
        if len(key) == 1:
            single[key] = value
        else:
            words[key] = value
    # A word without a value reads as its characters do.
    words = {key: value or ''.join(single.get(one, one) for one in key) for key, value in words.items()}
    return single, words, max(map(len, words))


def traditional(text):
    """`text` in Traditional characters; the longest known word first, from the left."""
    single, words, longest = _table()
    made, at = [], 0
    while at < len(text):
        for size in range(min(longest, len(text) - at), 1, -1):
            value = words.get(text[at:at + size])
            if value is not None:
                break
        else:
            size, value = 1, single.get(text[at], text[at])
        made.append(value)
        at += size
    return ''.join(made)


def heard(lines):
    """Heard lines ({text, words: [{text}]}) in Traditional characters. Each word takes its characters from its line's, so
    the two never disagree."""
    made = []
    for line in lines:
        text, at, words = traditional(line['text']), 0, []
        for word in line.get('words') or ():
            found = line['text'].find(word['text'], at)
            if found < 0:
                words.append(dict(word, text=traditional(word['text'])))
                continue
            at = found + len(word['text'])
            words.append(dict(word, text=text[found:at]))
        made.append(dict(line, text=text, words=words) if 'words' in line else dict(line, text=text))
    return made
