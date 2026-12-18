"""What an edit and its exported video are called.

``edit_name`` names an edit opened from somewhere else (app/src/edit/names.ts is the same rule for the page; both
are checked against app/src/edit/names.cases.json):
- a canvas group sent whole: "{canvas} · {group}";
- one or more cards: the canvas's name;
- no canvas name: the first card title that is not empty;
- a finished work: its title, else the beginning of its prompt (as the library names a work).
Always one line; a name longer than ``MAX_NAME`` letters is cut with "…". '' when there is nothing to name it by (the
edit then shows "Untitled edit").

``export_file_name`` is the name of the second link to an exported video in its own folder,
"{edit name} {YYYY-MM-DD HH.mm}.mp4", made safe for Windows and kept within its path length.
"""
import re
import unicodedata

MAX_NAME = 120
PROMPT_LETTERS = 24  # the library's workName (app/src/studio/right/library.ts NAME_LETTERS)
FILE_NAME_LETTERS = 80
WINDOWS_PATH = 259  # MAX_PATH less the closing NUL
_SPACE = re.compile(r'\s+')
_NOT_IN_FILE = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')
_RESERVED = re.compile(r'(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', re.IGNORECASE)


def one_line(value):
    return _SPACE.sub(' ', str(value or '')).strip()


def _cut(text, letters):
    letters_of = list(text)
    if len(letters_of) <= letters:
        return text
    return ''.join(letters_of[:letters]).strip() + '…'


def edit_name(*, canvas='', group='', shots=(), work='', prompt=''):
    """The name of an edit opened from a canvas (canvas, group, shots) or from a finished work (work, prompt)."""
    work, prompt = one_line(work), one_line(prompt)
    if work or prompt:
        return _cut(work, MAX_NAME) if work else _cut(prompt, PROMPT_LETTERS)
    canvas, group = one_line(canvas), one_line(group)
    if canvas:
        return _cut(f'{canvas} · {group}' if group else canvas, MAX_NAME)
    first = next((one_line(shot) for shot in shots or () if one_line(shot)), '')
    return _cut(first, MAX_NAME)


def safe_file_stem(name):
    """`name` as a Windows file name stem: no characters Windows refuses, no closing dots or spaces, not a device name."""
    # Format characters (bidirectional marks, zero-width ones) would show the name turned around in the file manager.
    text = ''.join(ch for ch in str(name or '') if unicodedata.category(ch) != 'Cf')
    stem = one_line(_NOT_IN_FILE.sub(' ', text))
    # One dot at a time: the library takes no name with "..".
    stem = re.sub(r'\.{2,}', '.', stem).rstrip('. ')
    if _RESERVED.fullmatch(stem):
        # Windows keeps "LPT1" and "LPT1.anything" for devices: the mark goes before the first dot.
        head, dot, rest = stem.partition('.')
        stem = head + '_' + dot + rest
    return stem


def same_file(one, other):
    """Whether two stat results are one file (an export and its named link). Only a device and file number that are
    both known say so: a file system that gives 0 for either never counts as the same file (sizes are then counted
    twice and a named link is not taken as the export's own, never the other way round)."""
    return bool(one.st_dev and one.st_ino and (one.st_dev, one.st_ino) == (other.st_dev, other.st_ino))


def _units(text):
    """Length as Windows counts a path: UTF-16 code units."""
    return len(str(text).encode('utf-16-le')) // 2


def export_file_name(name, when, folder, taken=()):
    """The file name for an export of the edit called `name` finished at `when` (a datetime), in `folder`.

    The edit's name is cut so the whole path stays within Windows' limit (and at most FILE_NAME_LETTERS letters); a
    second export in the same minute is "… (2).mp4", and so on past the names in `taken`. None when not even the
    time fits."""
    stamp = when.strftime('%Y-%m-%d %H.%M')
    taken = {str(item).casefold() for item in taken}
    room = WINDOWS_PATH - _units(folder) - 1  # the separator
    whole = safe_file_stem(name)
    for number in range(1, 100):
        tail = f' {stamp}' + (f' ({number})' if number > 1 else '') + '.mp4'
        if _units(tail) - 1 > room:
            return None
        letters = list(whole)[:FILE_NAME_LETTERS]
        while letters and _units(''.join(letters)) + _units(tail) > room:
            letters.pop()
        stem = safe_file_stem(''.join(letters))
        candidate = stem + tail if stem else tail.lstrip()
        if candidate.casefold() not in taken:
            return candidate
    return None
