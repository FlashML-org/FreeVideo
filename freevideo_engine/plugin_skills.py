"""The writing styles a plugin comes with ("skills" in plugin.json), listed for the prompt enhancement beside the person's own.

    "skills": [{"file": "skills/rain.md", "label": {"en": "Rain at night", "zh": "雨夜"}, "lang": "zh"}]

`file` is a .md or .txt file of the plugin; `lang` (zh or en) lists it in pages of that language alone, as FreeVideo's own are.
Somebody else wrote them, so they are read as any style is: in a frame of ours (prompt_vlm.skills), by a model that has no tools and
no settings. They can be copied, not changed. A plugin that is turned off, stopped or removed takes its styles out of the list; a card
on the canvas that was given one keeps the words it has.

rows() is what is listed, taking what it can; looked() is the maker's check, and says all that is wrong."""
import hashlib
import json
from pathlib import Path

from . import plugin_workflows
from .prompt_vlm import skills

MOST = 20           # of one plugin
LANGUAGES = ('zh', 'en')
NAMES = dict(zh=14, other=40)
ENDS = ('.md', '.txt')
FORM = '"skills": [{"file": "skills/rain.md", "label": {"en": "Rain at night", "zh": "雨夜"}}]'


def _text(path):
    """What the file says, or None when it is no text or says nothing."""
    try:
        text = path.read_text(encoding='utf-8-sig')
    except (OSError, UnicodeDecodeError):
        return None
    return text if text.strip() and '\0' not in text else None


def labelled(rows, use=None):
    """(row, its names) of those for `use`: None a way to word a prompt, 'assistant' a way of working (plugin_guides)."""
    from .plugin_host import _label
    from .plugin_registry import plain_text
    for row in rows[:MOST] if isinstance(rows, list) else ():
        try:
            label = _label(row['label'], '') if row.get('for') == use and isinstance(row['file'], str) else None
        except (KeyError, TypeError, AttributeError, ValueError):
            continue
        label = {tag: plain_text(name).strip() for tag, name in label.items() if isinstance(name, str)} if isinstance(label, dict) else {}
        if label.get('en'):
            yield row, label


def read(folder, rows):
    """[{file, label, lang?, text}] of the usable ones of `rows`, what plugin.json has under "skills"."""
    out, seen = [], set()
    for row, label in labelled(rows):
        path, lang = plugin_workflows._file(folder, row['file'], ENDS, skills.BYTES), row.get('lang')
        text = _text(path) if path is not None and row['file'] not in seen and lang in LANGUAGES + (None,) else None
        if text is not None:
            seen.add(row['file'])
            out.append(dict(file=row['file'], label=label, text=text, **(dict(lang=lang) if lang else {})))
    return out


def identity(plugin_id, file):
    """The same after an update of the plugin: a card and a request keep the style they were given."""
    return 'p-' + hashlib.sha256(('%s\n%s' % (plugin_id, file)).encode('utf-8')).hexdigest()[:16]


def on():
    """(folder, manifest) of every plugin that is on and has any."""
    from . import plugin_host
    state = plugin_host.read_state()
    for folder, manifest, _reason in plugin_host.here():
        if manifest is None or not manifest.get('skills'):
            continue
        entry = state.get(manifest['id'])
        if plugin_host._state_of(manifest, entry if isinstance(entry, dict) else {}) not in ('enabled', 'trial'):
            continue
        yield folder, manifest


def maker(manifest):
    """Which plugin it is from, as the page names it."""
    return dict(id=manifest['id'], name=manifest['name'], i18n={tag: dict(name=words['name']) for tag, words in (manifest['i18n'] or {}).items() if words.get('name')})


def rows():
    """For skill_store.SOURCES: those of every plugin that is on."""
    out = []
    for folder, manifest in on():
        for one in read(folder, manifest['skills']):
            out.append(dict(id=identity(manifest['id'], one['file']), name=one['label']['en'], names=one['label'],
                            text=one['text'], source='plugin', plugin=maker(manifest),
                            **(dict(lang=one['lang']) if 'lang' in one else {})))
    return out


def declared(folder):
    try:
        value = json.loads((Path(folder) / 'plugin.json').read_text(encoding='utf-8'))
        return value.get('skills') if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def problems(folder, rows):
    """[(where, problem, fix)] of those that cannot be used as they are."""
    return looked(folder, rows)[0]


def looked(folder, rows):
    """(what keeps one from being used, what is only pointed out), each [(where, problem, fix)]."""
    if rows is None or rows == []:
        return [], []
    if not isinstance(rows, list):
        return [('skills', 'skills is a list', FORM)], []
    from . import plugin_guides
    out, looks, seen = [], [], set()
    if len(rows) > MOST:
        looks.append(('skills', '%d writing styles, and only the first %d are listed' % (len(rows), MOST), 'keep those people will choose'))
    for number, row in enumerate(rows[:MOST]):
        def say(problem, fix):
            out.append(('skills[%d]' % number, problem, fix))

        def point(problem, fix):
            looks.append(('skills[%d]' % number, problem, fix))
        if not isinstance(row, dict):
            say('is not an object', FORM)
            continue
        for key in sorted(set(row) - {'file', 'label', 'lang', 'for'})[:3]:
            point('nothing reads the key %r' % str(key)[:40], FORM)
        label = row.get('label')
        if not isinstance(label, dict) or not all(isinstance(text, str) and 0 < len(text.strip()) <= NAMES['zh' if str(tag).startswith('zh') else 'other'] for tag, text in label.items()) \
                or not label.get('en') or not any(label.get(tag) for tag in ('zh', 'zh-Hans', 'zh-CN')):
            (point if next(labelled([dict(row, file='-', **{'for': None})]), None) else say)('label needs a Chinese name of at most %(zh)d characters and an English one of at most %(other)d, as any other language' % NAMES, '"label": {"en": "Rain at night", "zh": "雨夜"}')
        if row.get('lang') not in LANGUAGES + (None,):
            say('lang is "zh" or "en"', 'leave it out: then it is listed in every language')
        name = row.get('file')
        guide = row.get('for') == 'assistant'
        if row.get('for') not in (None, 'assistant'):
            say('"for" is "assistant", for a way of working the AI assistant follows when a person picks it', 'leave it out for a way to word a prompt')
        ends, most, form = (plugin_guides.ENDS, plugin_guides.BYTES, plugin_guides.FORM) if guide else (ENDS, skills.BYTES, FORM)
        path = plugin_workflows._file(folder, name, ends, most)
        if path is None:
            say('file is not a %s file of this plugin of at most %d KB' % (' or '.join(ends), most // 1024), form)
        elif name in seen:
            point('the same file as another one', 'one file for each')
        elif _text(path) is None:
            say('its file says nothing, or is not text in UTF-8', 'write how the prompt is to be worded, for example: one movement in each sentence')
        elif guide:
            if wrong := plugin_guides.refused(_text(path)):
                say('%s cannot be used: %s' % (name, wrong), 'plain sentences that a person reads as they are')
        elif not skills.plain(skills.body(_text(path))).strip():
            say('nothing is left of its words: what stands in it are marks, not words', 'plain sentences')
        seen.add(name) if isinstance(name, str) else None
    return out, looks
