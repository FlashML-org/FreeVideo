"""The engine's own fixed sentences, taken from its code, so that a name a person chose is not mistaken for them.

A report is full of the engine's sentences ("GPU NVIDIA GeForce RTX 3090 12.0 GiB", "Memory: ..."). A person may call a
work or a folder Memory, video or GPU; hiding that word wherever it stands would ruin those sentences. The pieces of text
the code is made of (a string, or what stands between the holes of an f-string or a `%s` / `{}` format) are read from
the engine's own files once, and a name that stands inside one of them, with the text around it as the code has it, is
the engine's. Nothing is listed by hand. A name that stands anywhere else is a person's.
"""
import ast
import functools
import logging
from pathlib import Path
import re

_LOG = logging.getLogger(__name__)
HOLE = re.compile(r'%(?:\([^)]*\))?[-#0 +]*(?:\d+|\*)?(?:\.(?:\d+|\*))?[sdrfxXeEgGicaoub]|\{[^{}]*\}')
WORD = re.compile(r'\w+')
SMALLEST = 3
# Words besides the name a piece holds before it is taken for a sentence: "{} video failed" is a name and a verb.
MORE_WORDS = 2


def _pieces(text):
    for piece in HOLE.split(text.replace('{{', '\0').replace('}}', '\1')):
        piece = piece.replace('\0', '{').replace('\1', '}')
        if len(piece) >= SMALLEST and any(ch.isalpha() for ch in piece):
            yield piece


@functools.cache
def _index():
    """lower-case word -> the pieces of the engine's text that hold it (lower case)."""
    index = {}
    seen = set()
    try:
        files = sorted(Path(__file__).resolve().parent.rglob('*.py'))
    except OSError:
        return {}
    for path in files:
        try:
            tree = ast.parse(path.read_text(encoding='utf-8'))
        except (OSError, SyntaxError, ValueError, UnicodeError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                parts = _pieces(node.value)
            else:
                continue
            for piece in parts:
                low = piece.lower()
                if low in seen:
                    continue
                seen.add(low)
                for word in set(WORD.findall(low)):
                    index.setdefault(word, []).append(low)
    return index


@functools.cache
def _candidates(name):
    """The pieces of the engine's text that can cover `name` (lower case), each with where the name stands in it."""
    words = set(WORD.findall(name))
    if not words:
        return ()
    found = []
    for piece in _index().get(min(words, key=lambda word: len(_index().get(word, ()))), ()):
        if len(piece) <= len(name) or name not in piece:
            continue
        label = piece.rstrip().endswith(':') and not (set(WORD.findall(piece)) - words)
        if not label and len(set(WORD.findall(piece)) - words) < MORE_WORDS:
            continue
        offsets, offset = [], piece.find(name)
        while offset != -1:
            offsets.append(offset)
            offset = piece.find(name, offset + 1)
        found.append((piece, tuple(offsets)))
    return tuple(found)


def covered(text, name):
    """The places in `text` where `name` stands inside the engine's own text, as the set of positions it starts at.
    Worked out once for a text and a name: every piece is looked for with str.find, the matches are then looked up."""
    low, name = text.lower(), name.lower()
    starts = set()
    try:
        candidates = _candidates(name)
    except Exception:
        _LOG.debug('The engine\'s text could not be read.', exc_info=True)
        return starts
    for piece, offsets in candidates:
        at = low.find(piece)
        while at != -1:
            starts.update(at + offset for offset in offsets)
            at = low.find(piece, at + 1)
    return starts


def owned(text, start, end):
    """Whether text[start:end], a name, stands inside a piece of the engine's own text with the text around it the same.
    Pieces count when they hold two other words (a label, or a name with a verb, says nothing of who wrote the line),
    or are a label with a colon, which the engine fills in ("Memory: {} GiB free")."""
    return start in covered(text, text[start:end])
