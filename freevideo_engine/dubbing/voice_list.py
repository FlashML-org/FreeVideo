"""The voices that come with FreeVideo, for a text read aloud.

``voices/voices.json`` names them in the order the page shows them: {"voices": [{"id": "young-woman", "file":
"young-woman.wav"}]}. The page has the name of each id in every language; a recording that is not there is left out. With
none there is no voice to begin with, and the page does not offer to read a text aloud."""
import json
import re
from pathlib import Path

FOLDER = Path(__file__).with_name('voices')
NAME = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')


def listed():
    """The voices that can be used: [{'id', 'path'}]."""
    try:
        rows = json.loads((FOLDER / 'voices.json').read_text(encoding='utf-8'))['voices']
    except (OSError, ValueError, KeyError, TypeError):
        return []
    found, seen = [], set()
    for row in rows if isinstance(rows, list) else ():
        identity, file = (row.get('id'), row.get('file')) if isinstance(row, dict) else (None, None)
        if not isinstance(identity, str) or not isinstance(file, str) or not NAME.fullmatch(identity) or identity in seen:
            continue
        path = FOLDER / file
        if path.parent == FOLDER and path.is_file():
            seen.add(identity)
            found.append(dict(id=identity, path=path))
    return found


def path(identity):
    """The recording of one of them; None when there is no such voice."""
    return next((row['path'] for row in listed() if row['id'] == identity), None)
