"""The acceleration sets a plugin comes with ("accelerations" in plugin.json), listed on the acceleration page.

    "accelerations": [{"code": "FV-XXXX-XXXX-...", "label": {"en": "Four steps", "zh": "四步"}, "note": {"en": "For fast motion", "zh": "适合快动作"}}]

`code` is what "Share" on the acceleration page writes (accel_code): the pieces, and for a LoRA in a public repository where it is and
its checksum. So a plugin brings no weights and no code with it, and nothing of it runs. A set of the list is looked at on the page
as a code somebody sent: what is in it, what is missing and how large that is, and put on only there, by the person. From then on it
is the person's own, as one they pasted, and stays when the plugin is turned off; only the list loses it.

read() is what is shown of a plugin's, taking what it can; problems() is the maker's check, and says all that is wrong."""
import re
from pathlib import Path

LISTED = 12         # of one plugin
NAMES = dict(zh=10, other=34)
NOTES = dict(zh=40, other=110)
CHINESE = ('zh', 'zh-Hans', 'zh-CN')
FORM = '"accelerations": [{"code": "FV-...", "label": {"en": "Four steps", "zh": "四步"}, "note": {"en": "For fast motion", "zh": "适合快动作"}}]'
# How much faster is not the plugin's to say: it is another number on every computer, and the page reckons it for this one.
SPEED = re.compile(r'(?i)\d\s*(?:x|×|times|倍|%|％)|\d\s*(?:s|sec|seconds?|秒)\s*(?:faster|less|更快|以内)')


def _words(value, most):
    """{language: text} as it may be shown, or None."""
    from .plugin_registry import plain_text
    if not isinstance(value, dict) or not value or not all(isinstance(tag, str) and isinstance(text, str) for tag, text in value.items()):
        return None
    out = {tag: plain_text(text).strip() for tag, text in value.items()}
    if not out.get('en') or not any(out.get(tag) for tag in CHINESE):
        return None
    return out if all(text and len(text) <= most['zh' if tag.startswith('zh') else 'other'] for tag, text in out.items()) else None


def _datas():
    """The pieces of every video model whose acceleration can be chosen, the usual one first."""
    from . import chosen_video_model
    from .schemes import read as schemes
    yield schemes.OWN, schemes.load()
    for family in schemes.families():
        if family != schemes.OWN:
            yield family, chosen_video_model.data_of(family)


def _whole(data, text):
    """What a code says when all of it is known here and nothing was left out of it when it was written; else why not."""
    from . import accel_code
    try:
        found = accel_code.scan(data, text)
    except accel_code.Bad as error:
        return error.reason
    return 'newer' if found['newer'] else 'left' if found['left'] else found if found['stack'] or found['beside'] else 'bad'


def read(value):
    """[{code, label, note}] of a manifest's value; what is not right is left out."""
    out = []
    for row in value if isinstance(value, list) else ():
        if not isinstance(row, dict) or not isinstance(row.get('code'), str) or not 0 < len(row['code']) <= 2000:
            continue
        label = _words(row.get('label'), NAMES)
        if label:
            out.append(dict(code=row['code'].strip(), label=label, note=_words(row.get('note'), NOTES)))
        if len(out) == LISTED:
            break
    return out


def problems(value, datas=None):
    """[(where, problem, fix)] of what is wrong with a manifest's value."""
    from .accel_sets import level_names
    if value is None:
        return []
    if not isinstance(value, list) or not value:
        return [('accelerations', 'accelerations is a list with one at least', FORM)]
    out, used = [], set()
    datas = [data for _, data in datas or _datas()]
    if len(value) > LISTED:
        out.append(('accelerations', 'more than %d' % LISTED, 'keep those that differ most'))
    taken = {name.casefold() for name in level_names()}
    for number, row in enumerate(value[:LISTED]):
        def say(problem, fix, where='accelerations[%d]' % number):
            out.append((where, problem, fix))
        if not isinstance(row, dict):
            say('is not an object', FORM)
            continue
        for key in sorted(set(map(str, row)) - {'code', 'label', 'note'})[:3]:
            say('nothing reads the key %r' % key[:40], FORM)
        label, note = _words(row.get('label'), NAMES), _words(row.get('note'), NOTES)
        if label is None:
            say('label needs a Chinese name of at most %(zh)d characters and an English one of at most %(other)d, as any other language' % NAMES, '"label": {"en": "Four steps", "zh": "四步"}')
        if 'note' in row and note is None:
            say('note needs Chinese of at most %(zh)d characters and English of at most %(other)d, as any other language' % NOTES, 'one plain sentence on what it is good for, or none')
        said = [*(label or {}).values(), *(note or {}).values()]
        if any(text.casefold() in taken for text in (label or {}).values()):
            say('label is the name of a quality level of FreeVideo', 'another name')
        if any(re.search(r'(?i)\bofficial\b|官方', text) for text in said):
            say('calls itself official', 'leave that word out')
        if any(SPEED.search(text) for text in said):
            say('says how much faster it is', 'leave it out: the page reckons the time on each computer')
        code = row.get('code')
        if not isinstance(code, str):
            say('code is missing', 'on the acceleration page, Share, and copy the code')
            continue
        found = [_whole(data, code) for data in datas]
        if not any(isinstance(one, dict) for one in found):
            why = next((reason for reason in ('left', 'newer') if reason in found), 'bad')
            say(*dict(left=('code leaves out a file that is only on your computer', 'put that LoRA into a public repository, add it on the acceleration page with its link, and share again'),
                      newer=('code has a piece this FreeVideo does not know', 'share it again from this version'),
                      bad=('code is not a whole code', 'copy all of it again'))[why])
        elif code.strip() in used:
            say('the same code is listed twice', 'keep one')
        used.add(code.strip())
    return out


_read = [None, ()]


def _stamp(roots):
    """Changes whenever a plugin comes, goes or is another version."""
    out = []
    for path in (path / 'plugin.json' for base in roots if base.is_dir() for path in sorted(base.iterdir())):
        try:
            info = path.stat()
        except OSError:
            continue
        out.append((str(path), info.st_mtime_ns, info.st_size))
    return out


def installed():
    """[{plugin, name, i18n, code, label, note}] of the plugins that are turned on. Only what the files say is remembered: whether
    plugins are open here at all, and whether this one runs (the person's switch, the signed index that stops or takes back one),
    is asked each time. Opened is asked here because plugin_stop.why() knows a closed list only inside the engine, and the
    launcher is a process of its own."""
    from . import plugin_host, plugin_stop
    if not plugin_stop.opened():
        return []
    stamp = _stamp([Path(plugin_host.official_root()), Path(plugin_host.root())])
    if stamp != _read[0]:
        _read[:] = stamp, [manifest for _, manifest, _ in plugin_host.discover() if manifest and manifest.get('accelerations')]
    if not _read[1]:
        return []
    state, rows = plugin_host.read_state(), []
    for manifest in _read[1]:
        entry = state.get(manifest['id'])
        if plugin_host._state_of(manifest, entry if isinstance(entry, dict) else {}) in ('enabled', 'trial'):
            rows += [dict(row, plugin=manifest['id'], name=manifest['name'], i18n=manifest['i18n']) for row in manifest['accelerations']]
    return rows


def offered(machine, here, datas=None):
    """Those of installed() that this computer can make a video with: every piece is known and usable, and its video model is one of
    `here`. The others are not shown."""
    from .schemes import resolve
    rows, out = installed(), []
    if not rows:
        return out
    datas = list(datas or _datas())
    for row in rows:
        for family, data in datas:
            found = _whole(data, row['code']) if family in here else None
            if isinstance(found, dict) and all(resolve.usable(data, entry['id'], machine) is None for entry in found['stack']):
                out.append(dict(row, family=family))
                break
    return out
