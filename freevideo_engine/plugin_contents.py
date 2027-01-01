"""Whether a plugin has any code, seen from its files and not from what it says of itself: one of workflows and writing styles alone.

By a list of what may be in it, never of what may not: whatever is not named here (a page, a program, a file without an ending) counts
as code. What it asks for has to be nothing as well: no node, no page, no packages, no network, no models or fonts of its own.

The plugin list checks with this too, on a computer without FreeVideo: nothing of the engine is imported here."""
import re
from pathlib import PurePosixPath

WORDS = ('.md', '.txt')
NAMED = ('license', 'licence', 'copying', 'notice', 'readme')
MEDIA = ('.png', '.jpg', '.jpeg', '.webp', '.mp4', '.webm', '.mov')
BRINGS = ('web', 'engine', 'models', 'fonts', 'video_models', 'accelerations', 'assistant', 'requirements', 'permissions', 'domains', 'kinds', 'needs')

# What a plugin brings for the AI assistant (plugin_guides): words, and nothing of them out of a reader's sight.
GUIDE_BYTES, GUIDE_ENDS = 16384, ('.md',)
LONG = re.compile(r'[A-Za-z0-9+/=_%-]{160,}')       # no word is that long: something encoded, which nobody reads before it is used
SHOWN = re.compile(r'!\[|<\s*(?:img|script|iframe|object|embed|style|link)\b', re.I)
ADDRESS = re.compile(r'\b(?:data|javascript|vbscript)\s*:\s*\S', re.I)


def codeless(value, names):
    """`value`: its plugin.json; `names`: every file in it, with / between folders."""
    if not isinstance(value, dict) or any(value.get(key) for key in BRINGS) or not (value.get('workflows') or value.get('skills')):
        return False
    skills = value.get('skills') or []
    if not isinstance(skills, list) or any(not isinstance(row, dict) or row.get('for') is not None for row in skills):
        return False        # what an assistant is to do is looked at as code is
    from .plugin_fields import workflow_files
    flows = {name for name in workflow_files(value) or () if name.endswith('.freevideo.json')}
    return all(_allowed(name, flows) for name in names)


def _allowed(name, flows):
    path = PurePosixPath(name)
    if name == 'plugin.json' or name in flows:
        return True
    if any(part.startswith('.') for part in path.parts) or path.name.lower() == 'requirements.txt':
        return False
    return path.suffix.lower() in WORDS + MEDIA or not path.suffix and path.name.lower() in NAMED


def skill_files(value):
    """The files plugin.json names as writing styles, or None when there is none or they are not written as they have to be."""
    rows = value.get('skills') if isinstance(value, dict) else None
    named = [row.get('file') if isinstance(row, dict) else None for row in rows] if isinstance(rows, list) else []
    return named if named and all(isinstance(name, str) for name in named) else None


def skills_going(fields, files):
    """Raises when one plugin.json names does not go out with the plugin; files: those that do."""
    gone = [name for name in fields.get('skills') or () if name not in files]
    if gone:
        from .plugin_fields import Problem
        raise Problem('bad_skills', 'Files of its writing styles are not among the plugin files.', files=gone[:8])


def refused(text):
    """What in it a person reading the file would not see or could not judge, or ''."""
    from .plugin_registry import HIDDEN
    if any(ord(c) < 32 and c not in '\t\r\n' or 0x7f <= ord(c) < 0xa0 or ord(c) in HIDDEN or 0xe0000 <= ord(c) <= 0xe007f for c in text.removeprefix('\ufeff')):
        return 'it has characters that are not seen'
    if '<!--' in text:
        return 'it has a comment that is not seen where it is shown'
    if ADDRESS.search(text):
        return 'it has a data: or javascript: address'
    if SHOWN.search(text):
        return 'it has a picture or a page element: words alone are read'
    if LONG.search(text):
        return 'it has a long run of characters that is no word'
    return ''


def guides_read(value, files):
    """Raises when what it brings for an assistant cannot be read by a person; files: {name: bytes} of those that go out."""
    rows = value.get('skills') if isinstance(value, dict) else None
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict) or row.get('for') is None:
            continue
        name, data = str(row.get('file')), files.get(row['file']) if isinstance(row.get('file'), str) else None
        try:
            text = data.decode('utf-8-sig')
        except (AttributeError, UnicodeDecodeError):
            text = None
        why = 'it is not for the assistant' if row['for'] != 'assistant' else 'it is no text' if text is None else 'it is no .md file of at most %d KB' % (GUIDE_BYTES // 1024) \
            if len(data) > GUIDE_BYTES or not name.endswith(GUIDE_ENDS) else refused(text)
        if why:
            from .plugin_fields import Problem
            raise Problem('bad_skills', 'What this plugin brings for the assistant cannot be listed: %s: %s.' % (name[:120], why))
