"""How the preview while generating is shown: automatic (default: a loop of the video in progress, four of its frames
when the loop would not be seen moving), always the loop, or always the sheet of four frames."""
import json
from pathlib import Path

from .monitoring import save

STYLES = ('auto', 'loop', 'sheet')
FILE = 'preview-settings.json'


def read(root):
    """{'style': 'auto' | 'loop' | 'sheet', 'chosen': bool}; anything unreadable, or not chosen, is the default auto."""
    try:
        value = json.loads((Path(root) / FILE).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return dict(style='auto', chosen=False)
    if not isinstance(value, dict) or value.get('style') not in STYLES or value.get('chosen') is not True:
        return dict(style='auto', chosen=False)
    return dict(style=value['style'], chosen=True)


def write(root, style):
    """Save the user's choice; a saved choice also means the first-time hint has no more to say."""
    if style not in STYLES:
        raise ValueError('The preview is shown automatically, as a loop or as a sheet')
    result = dict(style=style, chosen=True)
    save(Path(root) / FILE, result, durable=True)
    return result
