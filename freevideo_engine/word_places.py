"""Where a few words stand in a prompt. Without PyTorch: the page's side asks it too, before anything is drawn."""
import unicodedata

# Written without a space between words, or with its endings joined on: any place counts there.
UNSPACED = ('CJK', 'HIRAGANA', 'KATAKANA', 'HANGUL', 'IDEOGRAPHIC', 'HALFWIDTH', 'THAI', 'LAO', 'KHMER', 'MYANMAR', 'BOPOMOFO')


def _spelled(letter):
    """A letter or digit of a script that puts spaces between its words."""
    return letter.isalnum() and not unicodedata.name(letter, '').startswith(UNSPACED)


def places(text, prompt):
    """[(start, end)] of every place `text` is written in `prompt` as it stands, whole words only: red is not in redraw."""
    found, start = [], prompt.find(text) if text else -1
    while start >= 0:
        end = start + len(text)
        if not (start and _spelled(text[0]) and _spelled(prompt[start - 1])) and not (end < len(prompt) and _spelled(text[-1]) and _spelled(prompt[end])):
            found.append((start, end))
        start = prompt.find(text, start + 1)
    return found
