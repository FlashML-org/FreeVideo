"""The words people see on a plugin's card, held to one set of rules (internal; plugins are private for now).

A plugin's card is FreeVideo's own card: its author brings the content, and these rules keep the names on it as short and
plain as FreeVideo's own. `read` looks at what the plugin declared and nothing else. The check tool stops at what is
certainly wrong (a name that is long or carries a version number, a unit in a setting's name where it has a field of its own, a
setting with no default) and points out what an author may have a reason for (a number with no unit). An installed plugin is never asked, nor one installed again.
"""
import re

from .plugin_edit import PICKS

# How long a name may be on a card: (Chinese characters, letters); one with both is measured by its share of each.
NODE_MOST, PORT_MOST, HINT_MOST = (10, 24), (6, 18), (24, 60)
MEDIA = ('image', 'video', 'audio', 'mask')
# Words in Latin letters that a Chinese reader knows from everyday files and settings.
KNOWN = {'AI', 'GIF', 'WEBP', 'MP4', 'MP3', 'WAV', 'PNG', 'JPG', 'SRT', 'PDF', 'HDR', '3D', '2K', '4K', '8K'}
MARKS = re.compile(r'[()（）\[\]【】{}:：]')
VERSION = re.compile(r'(?<![A-Za-z0-9])(?:[vV]\d+(?:\.\d+)*|\d+\.\d+(?:\.\d+)*)(?![A-Za-z0-9])')
LATIN = re.compile(r'[A-Za-z0-9][A-Za-z0-9.+_-]*')
HAN = re.compile(r'[㐀-鿿]')
CODE = re.compile(r'[a-z0-9]+(?:_[a-z0-9]+)+|(?<!\w)[a-z][a-z0-9]+[A-Z]\w*')     # snake_case, camelCase; not GitHub, iPhone
NOTE = re.compile(r'\s*[(（][^()（）]*[)）]\s*$')       # "(s)", "（%）" at a name's end
UNIT = re.compile(r'(?<=\S)\s*(?:%|％|像素|毫秒|秒|(?<![A-Za-z])(?:px|pixels|ms|s|sec|seconds|fps|MB|GB|kbps))\s*$')


def _said(label, language):
    if isinstance(label, dict):
        keys = ('zh', 'zh-Hans', 'zh-CN') if language == 'zh' else ('en',)
        return next((str(label[key]) for key in keys if label.get(key)), '')
    text = str(label or '')
    return text if (language == 'zh') == bool(HAN.search(text)) else ''


def _long(text, most):
    wide = sum(ord(letter) > 0x2e7f for letter in text)
    return wide / most[0] + (len(text) - wide) / most[1] > 1


def name_problems(label, latin=True, most=NODE_MOST):
    """What is wrong with a name (a node's, a plugin's, or with PORT_MOST what a node takes): [words], empty when it is fine.
    latin=False: words in Latin letters in the Chinese name are left out."""
    zh, en, found = _said(label, 'zh'), _said(label, 'en'), []
    if MARKS.search(zh) or MARKS.search(en):
        found.append('has brackets or a colon')
    if VERSION.search(zh) or VERSION.search(en):
        found.append('has a version number')
    words = [word for word in LATIN.findall(VERSION.sub(' ', zh)) if word.upper() not in KNOWN and not word.isdigit()]
    if words and latin:
        found.append('has a word in Latin letters in its Chinese name (%s)' % ', '.join(words[:3]))
    if CODE.search(en):
        found.append('reads like code')
    if _long(zh, most) or _long(en, most):
        found.append('is longer than %d Chinese characters or %d letters' % most)
    return found


def _without_note(label):
    return {key: NOTE.sub('', text) for key, text in label.items() if isinstance(text, str)} if isinstance(label, dict) else NOTE.sub('', str(label or ''))


def read(nodes, name=None, units=None):
    """(stops, hints), each [(where, problem, fix)]: the names and settings of `nodes` ({name: {label, inputs, …}} as
    registered) and the plugin's own `name` (a string or {language: string}). A plugin's own name may say which model it
    brings, by which people look for it: that is a hint. `units`: a setting has a field for its unit (from interface 2 on);
    before, "Strength (%)" is the only place to say it."""
    if units is None:
        from .plugin_host import API
        units = API >= 2
    rows, hints = [], []
    certain = name_problems(name, latin=False) if name else []
    for problem in name_problems(name) if name else []:
        (rows if problem in certain else hints).append(('plugin.json', 'the plugin\'s name %s' % problem, 'a short plain name of what it does'))
    from .plugin_host import CATEGORIES, REPLACES
    for key, node in nodes.items():
        where = 'node %s' % key
        found = name_problems(node['label'])
        if found:
            rows.append((where, 'its name ' + '; '.join(found),
                         'say what it does in plain words, such as 图片调色 / Colour an image; what sets two nodes apart goes into the words, not after a colon'))
        if (units or node.get('category')) and node.get('category') not in CATEGORIES:
            hints.append((where, 'has no category, so it is listed under "Other"' if node.get('category') is None else 'its category "%s" is not known' % node['category'],
                          'category=\'look\' in api.node, one of %s: people find it there' % ', '.join(CATEGORIES)))
        if node.get('replaces') and node['replaces'] not in REPLACES:
            hints.append((where, 'its replaces "%s" is not known' % node['replaces'], 'one of %s, or leave it out' % ', '.join(REPLACES)))
        if units and not node.get('hint'):
            hints.append((where, 'has no line that says what it takes and gives', "hint={'en': 'Takes the colours of a photo you like', 'zh': '套用你喜欢的照片的色调'} in api.node"))
        elif node.get('hint') and any(_long(_said(node['hint'], language), HINT_MOST) for language in ('zh', 'en')):
            hints.append((where, 'its hint can have up to %d Chinese characters or %d letters' % HINT_MOST, 'one short line; a list cuts what does not fit'))
        settings = [port for port in node['inputs'] if port['type'] not in MEDIA]
        for port in node['inputs']:
            texts = [_said(port['label'], language) for language in ('zh', 'en')]
            if units and port['type'] == 'number' and any(UNIT.search(text) or NOTE.search(text) for text in texts):
                rows.append((where, 'the setting %s has its unit in its name' % port['name'], '"api": 2 in plugin.json and unit=\'%\' (px, s) on the setting: the card writes it beside the value'))
                continue
            wrong = name_problems(_without_note(port['label']) if port['type'] == 'number' else port['label'], most=PORT_MOST)
            if wrong:
                rows.append((where, 'the name of %s %s' % (port['name'], '; '.join(wrong)), 'a few plain words for what a person gives or sees change, such as 人物 / Person, 强度 / Strength'))
        code = [port['name'] for port in settings if _said(port['label'], 'en')[:1].islower()]
        if code:
            hints.append((where, 'settings that read like code: ' + ', '.join(code[:8]), 'name a setting by what a person sees change, such as 强度 / Strength'))
        empty = [port['name'] for port in settings if port['type'] not in ('text', 'file') + PICKS and 'default' not in port]
        if empty:
            rows.append((where, 'settings with no default: ' + ', '.join(empty[:8]), 'default=...: the plugin gives a good result with nothing changed'))
        bare = [port['name'] for port in settings if units and port['type'] == 'number' and not port.get('unit')]
        if bare:
            hints.append((where, 'numbers with no unit: ' + ', '.join(bare[:8]), 'unit=\'%\' (px, s) where there is one; a plain count needs none'))
    return rows, hints
