"""The workflows a plugin comes with ("workflows" in plugin.json), each put on the canvas with one press.

    "workflows": [{"file": "workflows/remove.freevideo.json", "label": {"en": "...", "zh": "..."}, "picture": "workflows/remove.jpg",
                   "media": {"c1": {"file": "workflows/street.mp4", "from": "Made with FreeVideo by the author", "licence": "CC0-1.0"}}}]

One that makes a sound has no "picture": the page draws a wave.
"note" beside the label, {language: words}: what it does in its first line, then how it is used, a step to a line ("1. ..."). Its group
says it over the cards on the canvas, where the person changes it or takes it away.
`file` is what "Save as workflow" on the canvas writes (app/src/flows/file.ts). Such a file never holds media: here the plugin gives
them beside it, by the card they go on. Everything in the folder is somebody else's data. The page reads the file by its own rule, as
one that was sent to the person; here only the media named for its cards leave the folder, into the input folder under our names, as
an upload does. Nothing runs and nothing is installed by it.

read() is what is shown of them, taking what it can; looked() is the maker's check, and says all that is wrong."""
import contextlib
import functools
import json
import re
from pathlib import Path

FILE_BYTES = 1024 * 1024
PICTURE_BYTES = 1024 * 1024
MEDIA_BYTES = 20 * 1024 * 1024
PICTURE = 640       # wide, at least, and 16:9: the page shows it so
LISTED = 200        # of one plugin: the list of plugins, which holds them all, stays one a page can read
DRAWN = 60          # cards its little drawing is made from; what is put on the canvas is whole
EASY = 6            # cards that are seen whole without moving the canvas: more is only pointed out
NAMES = dict(zh=10, other=34)
NOTE = 1000         # characters of what stands over its cards, in each language
PLACE = re.compile(r'(?i)[a-z0-9_][a-z0-9._-]*(?:/[a-z0-9_][a-z0-9._-]*){0,3}')
CARD = re.compile(r'[A-Za-z0-9_-]{1,64}')
END = '.freevideo.json'
PICTURES = ('.png', '.jpg', '.jpeg', '.webp')
# The kind of media an empty card of a workflow file waits for (flows/kept.ts emptied): a sound's is a media card that says so.
WAITS = {'shot': 'video', 'image': 'image', 'media': 'audio'}
OURS = ('shot', 'image', 'media', 'text', 'enhance', 'join', 'skill', 'agent')
FORM = ('"workflows": [{"file": "workflows/one.freevideo.json", "label": {"en": "...", "zh": "..."}, "picture": "workflows/one.jpg", '
        '"media": {"c0": {"file": "workflows/street.mp4", "from": "who made it", "licence": "CC0-1.0"}}}]')


def _file(folder, value, ends, most):
    """The file of the plugin that `value` names, or None: a plain path below its folder, no link, not empty and not too large."""
    if not isinstance(value, str) or not PLACE.fullmatch(value) or not value.lower().endswith(ends):
        return None
    try:
        root = Path(folder).resolve()
        path = root / value
        if not path.exists():
            root, path = _ours(root, value) or (root, path)
        if path.resolve() != path or not path.is_file() or not 0 < path.stat().st_size <= most:
            return None
    except OSError:
        return None
    return path


def _ours(folder, value):
    """Where the clips of the plugins that come with FreeVideo lie. An update of FreeVideo carries no video below
    freevideo_engine: an installed launcher refuses it (freevideo_source_bootstrap.safe_name), and the person would download
    the whole of FreeVideo again. A clip in a folder `tutorial` of web it takes, so theirs are there; all else is as in any plugin."""
    from . import plugin_host
    if folder.parent != plugin_host.official_root().resolve() or Path(value).suffix not in ('.mp4', '.m4a'):
        return None
    clips = folder.parents[2] / 'web' / 'assets' / 'plugins' / 'tutorial'
    return clips, clips / (folder.name + '.' + Path(value).name + ('' if value.endswith('.mp4') else '.mp4'))


def _media_ends():
    from .canvas_objects import INPUT_KINDS
    return tuple('.' + end for end in INPUT_KINDS)


def _end(path):
    """Its ending as the author named it: a sound of ours is kept as `voice.m4a.mp4` (_ours)."""
    path = Path(path)
    return '.m4a' if path.name.lower().endswith('.m4a.mp4') else path.suffix.lower()


def kind_of(path):
    from .canvas_objects import INPUT_KINDS
    return INPUT_KINDS.get(_end(path)[1:])


def _content(path):
    """(cards, links) of a workflow file as far as this module needs them, or None."""
    try:
        value = json.loads(path.read_text(encoding='utf-8-sig'))
        clip = value['clip']
        cards, links = clip['cards'], clip['links']
        if value['kind'] != 'freevideo.workflow' or type(value['version']) is not int or not isinstance(cards, list) or not isinstance(links, list) or not cards:
            return None
        rows = {card['key']: card for card in cards if isinstance(card['type'], str) and CARD.fullmatch(card['key'])}
        ends = [(link['use'], link['from']['key'], link['from'].get('port'), link['to']['key'], link['to'].get('port')) for link in links if link.get('enabled') is not False]
        if len(rows) != len(cards) or not all(isinstance(one, str) for end in ends for one in end) or any(end[at] not in rows for end in ends for at in (1, 3)):
            return None
        return rows, ends
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


def waits_for(card):
    """The kind of media this card of a workflow file can be given, or None."""
    settings = card.get('settings') if isinstance(card.get('settings'), dict) else {}
    return None if card['type'] == 'media' and settings.get('empty') != 'audio' else WAITS.get(card['type'])


def declared(folder):
    try:
        value = json.loads((Path(folder) / 'plugin.json').read_text(encoding='utf-8'))
        return value.get('workflows') if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def _note(value):
    """{language: words, in lines} of its "note", or None: what cannot be shown keeps nothing else from being so."""
    from .plugin_host import LANGUAGE, MOST_LANGUAGES
    rows = {tag: text.replace('\r\n', '\n').strip()[:NOTE] for tag, text in list(value.items())[:MOST_LANGUAGES]
            if isinstance(tag, str) and LANGUAGE.fullmatch(tag) and isinstance(text, str) and text.strip()} if isinstance(value, dict) else {}
    return rows if 'en' in rows else None


def _rows(folder, only=None):
    """(number, its row of plugin.json, its label, its file) of those that can be used; `only`: that one alone."""
    from .plugin_host import _label
    rows = declared(folder)
    for number, row in enumerate(rows if isinstance(rows, list) else ()):
        if only is not None and number != only:
            continue
        try:
            file, label = _file(folder, row['file'], (END,), FILE_BYTES), _label(row['label'], '')
        except (KeyError, TypeError, ValueError):
            continue
        if file is not None and label:
            yield number, row, label, file


def read(folder, only=None):
    """[{number, label, picture (its path or None), file, media: {card: path}}] of the usable ones; `number` is the place in plugin.json."""
    out = []
    for number, row, label, file in _rows(folder, only):
        content = _content(file)
        if content is None:
            continue
        given, media = row.get('media') if isinstance(row.get('media'), dict) else {}, {}
        for key, one in given.items():
            path = _file(folder, one.get('file'), _media_ends(), MEDIA_BYTES) if isinstance(one, dict) else None
            if path is not None and key in content[0] and waits_for(content[0][key]) == kind_of(path):
                media[key] = path
        out.append(dict(number=number, label=label, picture=_file(folder, row.get('picture'), PICTURES, PICTURE_BYTES), file=file, media=media, cards=content[0], links=content[1]))
    return out


def shown(folder):
    """The same as the page lists them; `cards` and `links`: what its little drawing is made from (flows/sketch.tsx)."""
    out = []
    for number, row, label, file in _rows(folder):
        try:
            stat = file.stat()
        except OSError:
            continue
        drawing = _drawing(file, stat.st_mtime_ns, stat.st_size)
        if drawing is not None:
            note = _note(row.get('note'))
            out.append(dict(number=number, label=label, picture=_file(folder, row.get('picture'), PICTURES, PICTURE_BYTES) is not None, cards=drawing[0], links=drawing[1],
                            **({} if 'picture' in row else dict(sound=True)), **(dict(note=note) if note else {})))
        if len(out) == LISTED:
            break
    return out


@functools.lru_cache(512)
def _drawing(file, _changed, _size):
    """(cards, links) of the drawing. Kept while the file stays as it is: the list of plugins is asked for often."""
    content = _content(file)
    if content is None:
        return None
    cards = dict(list(content[0].items())[:DRAWN])
    return [_drawn(key, card) for key, card in cards.items()], [list(pair) for pair in dict.fromkeys((link[1], link[3]) for link in content[1]) if set(pair) <= set(cards)]


def _drawn(key, card):
    number = lambda name: card[name] if type(card.get(name)) in (int, float) and abs(card[name]) < 1e6 else 0
    sound = card['type'] == 'media' and waits_for(card) == 'audio'
    return dict(key=key, type=card['type'][:200], dx=number('dx'), dy=number('dy'), **(dict(sound=True) if sound else {}))


def one(folder, number):
    return next(iter(read(folder, number)), None)


def opened(folder, number, input_directory):
    """{file: the workflow file's text, media: {card: 'input:...'}} with its media put into the input folder, one copy for each content
    as an upload has; None when there is no such workflow."""
    row = one(folder, number)
    if row is None:
        return None
    return dict(file=row['file'].read_text(encoding='utf-8-sig'), media={key: 'input:' + _put(path, input_directory) for key, path in row['media'].items()})


def _put(path, input_directory):
    """A copy of it as an upload is kept (comfy_upload): the same bytes once, under a name that says nothing of them."""
    import os
    import shutil
    import uuid
    from . import private_store
    base, suffix = Path(input_directory).resolve(), _end(path)
    digest, size, staging = private_store.hasher('upload' + suffix), 0, base / 'freevideo' / uuid.uuid4().hex
    staging.mkdir(parents=True)
    try:
        fresh = staging / ('media' + suffix)
        with path.open('rb') as source, fresh.open('xb') as target:
            while chunk := source.read(1024 * 1024):
                size += len(chunk)
                target.write(chunk)
                digest.update(chunk)
        relative = 'freevideo/%s/media%s' % (digest.hexdigest()[:32], suffix)
        with private_store.LOCK:
            there, _ = private_store.check(base, relative)
            if there is not None and there[1].st_size == size:
                os.utime(base / relative)       # newly used
            else:
                if os.path.lexists((base / relative).parent):       # something else has that name: under one of its own
                    relative = 'freevideo/%s/media%s' % (uuid.uuid4().hex, suffix)
                (base / relative).parent.mkdir()
                os.replace(fresh, base / relative)
            private_store.uploaded(private_store.classify(relative))
        return relative
    finally:
        shutil.rmtree(staging, ignore_errors=True)


NONE = ('workflows', 'no example workflow', 'every plugin with a node comes with one people can put on the canvas and run: try each node with example true and no picture, video or sound in inputs, and FreeVideo writes it')


def wanting(folder, kinds):
    """A plugin that adds nodes and has no workflow: only pointed out."""
    return 'node' in (kinds or ()) and not declared(folder)


def problems(folder, plugin_id, nodes=None, measure=True):
    """[(where, problem, fix)] of those that do not work as they are."""
    return looked(folder, plugin_id, nodes, measure)[0]


def looked(folder, plugin_id, nodes=None, measure=True):
    """(what keeps one from working, what is only pointed out), each [(where, problem, fix)]. `nodes` ({name: node} as registered) when the plugin was loaded: then also
    whether the cards, their settings and their links are ones it has. `measure` opens the media."""
    rows = declared(folder)
    if rows is None or rows == []:
        return [], []
    if not isinstance(rows, list):
        return [('workflows', 'workflows is a list', FORM)], []
    from . import plugin_needs_here
    from .plugin_host import _label
    out, looks, used, beside = [], [], set(), plugin_needs_here.of(folder)
    for number, row in enumerate(rows):
        where = 'workflows[%d]' % number

        def say(problem, fix):
            out.append((where, problem, fix))

        def point(problem, fix):
            looks.append((where, problem, fix))
        if not isinstance(row, dict):
            say('is not an object', FORM)
            continue
        for key in sorted(set(row) - {'file', 'label', 'note', 'picture', 'media'})[:3]:
            point('nothing reads the key %r' % str(key)[:40], FORM)
        label = row.get('label')
        if not isinstance(label, dict) or not all(isinstance(text, str) and 0 < len(text.strip()) <= NAMES['zh' if str(tag).startswith('zh') else 'other'] for tag, text in label.items()) \
                or not label.get('en') or not any(label.get(tag) for tag in ('zh', 'zh-Hans', 'zh-CN')):
            (point if isinstance(label, (str, dict)) and _label(label, '') else say)('label needs a Chinese name of at most %(zh)d characters and an English one of at most %(other)d, as any other language' % NAMES, '"label": {"en": "Take something out of a video", "zh": "去掉视频里的一样东西"}')
        note = row.get('note')
        if 'note' in row and (not isinstance(note, dict) or not _note(note) or not any(note.get(tag) for tag in ('zh', 'zh-Hans', 'zh-CN')) or not all(isinstance(text, str) and len(text.strip()) <= NOTE for text in note.values())):
            point('note is no text in English and in Chinese of at most %d characters in each language' % NOTE, '"note": {"en": "Use your own video, then generate.", "zh": "..."}')
        picture = _file(folder, row.get('picture'), PICTURES, PICTURE_BYTES)
        if 'picture' not in row:
            pass        # said below, unless what it makes is a sound: the page draws that itself
        elif picture is None:
            point('picture is not a .png, .jpg or .webp file of this plugin of at most 1 MB', 'a picture this workflow made, 16:9, %d pixels wide or more' % PICTURE)
        elif measure and not _wide(picture):
            point('picture is not 16:9 and %d pixels wide or more' % PICTURE, 'a picture this workflow made, without words on it')
        file = _file(folder, row.get('file'), (END,), FILE_BYTES)
        content = _content(file) if file else None
        if content is None:
            say('file is not a workflow file of this plugin', 'on the canvas, select the cards, "Save as workflow", then save it as a file into the plugin\'s folder')
            continue
        cards, links = content
        if 'picture' not in row and not _sounds(cards, links, nodes):
            point('no picture of what it makes', 'a picture this workflow made, 16:9, %d pixels wide or more; only one that makes a sound has none' % PICTURE)
        media = row.get('media', {})
        if not isinstance(media, dict):
            say('media is not an object', FORM)
            media = {}
        for key, given in media.items():
            name = 'media %s' % str(key)[:64]
            if key not in cards or waits_for(cards[key]) is None:
                say('%s: the file has no card of that name to put a file on' % name, 'its cards that take one: %s' % (', '.join(k for k, card in cards.items() if waits_for(card)) or 'none'))
                continue
            if not isinstance(given, dict) or not all(isinstance(given.get(word), str) and given[word].strip() for word in ('from', 'licence')):
                point('%s: where it comes from and its licence are not said' % name, '"from": "Made with FreeVideo by the author", "licence": "CC0-1.0"; only what you may pass on')
            path = _file(folder, given.get('file') if isinstance(given, dict) else None, _media_ends(), MEDIA_BYTES)
            if path is None:
                say('%s: its file is not here, or is larger than 20 MB' % name, 'a picture, a video or a sound in the plugin\'s folder')
                continue
            if kind_of(path) != waits_for(cards[key]):
                say('%s: the card takes a %s' % (name, dict(video='video', image='picture', audio='sound')[waits_for(cards[key])]), 'another file, or another card')
            elif measure and not _opens(path):
                say('%s: it cannot be opened' % name, 'a file that plays')
        _cards(say, plugin_id, cards, links, media, nodes, used, beside)
    if nodes is not None:
        missing = [name for name in nodes if name not in used]
        if missing:
            looks.append(('workflows', 'no workflow has the node %s' % ', '.join(missing[:8]), 'one workflow at least for each node'))
    return out, looks


def put(path, data):
    """`data` as the file `path`, whole or not at all; Windows refuses it while something else reads the file, for a moment."""
    from .monitoring import replace_bytes
    from .shared_file import patiently
    fresh = path.with_name(path.name + '.tmp')
    try:
        patiently(lambda: replace_bytes(path, data, temporary=fresh))
    except BaseException:
        with contextlib.suppress(OSError):
            fresh.unlink(missing_ok=True)
        raise


def moved(folder, old, new):
    """The plugin gets the id `new`: so do its own cards in its workflows, which are another plugin's otherwise."""
    rows = declared(folder)
    for row in rows if isinstance(rows, list) else ():
        file = _file(folder, row.get('file'), (END,), FILE_BYTES) if isinstance(row, dict) else None
        if file is None or _content(file) is None:
            continue
        flow = json.loads(file.read_text(encoding='utf-8-sig'))
        own = [card for card in flow['clip']['cards'] if card['type'].startswith(old + '.node-')]
        for card in own:
            card['type'] = new + card['type'][len(old):]
        if own:
            put(file, (json.dumps(flow, indent=1, ensure_ascii=False) + '\n').encode())


def _sounds(cards, links, nodes):
    """Whether all that it makes last is sound. Without the nodes a plugin's card counts as one: the check with them says."""
    gives = {link[1] for link in links}
    for key, card in cards.items():
        if key in gives:
            continue
        name = card['type'].split('.node-', 1)[1] if '.node-' in card['type'] else None
        if name is None:
            if waits_for(card) != 'audio':
                return False
        elif nodes is not None and name in nodes:
            made = nodes[name]['outputs']
            if next((port for port in made if port.get('main')), made[0] if made else dict(type=None))['type'] != 'audio':
                return False
    return True


def hints(folder):
    """What is worth another look, and keeps nothing back."""
    return [('workflows[%d]' % row['number'], '%d cards: more than are seen at once' % len(row['cards']), '%d or fewer read more easily' % EASY)
            for row in read(folder) if len(row['cards']) > EASY]


def _wide(path):
    from .picture_open import open_picture
    try:
        with open_picture(path) as picture:
            wide, high = picture.size
    except Exception:   # noqa: BLE001 - no picture, whatever its reader says of it
        return False
    return wide >= PICTURE and abs(wide / high - 16 / 9) < .02


def _opens(path):
    from .agent import media
    try:
        media.inspect(path)
    except Exception:   # noqa: BLE001 - a file that is none: whatever the reader says of it
        return False
    return True


def _cards(say, plugin_id, cards, links, media, nodes, used, beside=()):
    into = {key: [link for link in links if link[3] == key] for key in cards}
    for key, card in cards.items():
        kind, settings = card['type'], card.get('settings') if isinstance(card.get('settings'), dict) else {}
        if '.node-' in kind:
            owner, name = kind.split('.node-', 1)
            if owner in beside:
                continue        # installed with it; its settings are looked at where it is drawn, as on any canvas
            if owner != plugin_id:
                say('card %s is a node of another plugin, %s' % (key, owner[:80]), '"needs": {"%s": ""} in plugin.json, or take the card out' % owner[:80])
                continue
            used.add(name)
            if nodes is not None:
                _node(say, key, name, settings, into[key], cards, links, nodes)
            continue
        if kind not in OURS:
            say('card %s cannot be in one: %s' % (key, 'its picture would not come along' if kind == 'cast' else 'the person may not have its file' if kind == 'lora' else 'it is of an unknown kind'),
                'take the card out, or use a picture')
            continue
        if settings.get('loras'):
            say('card %s names a LoRA, which the person may not have' % key, 'take it off the card')
        words = any(isinstance(text, str) and text.strip() for text in (card.get('text'), settings.get('prompt')))
        makes = words or into[key] or settings.get('music') or settings.get('speech') or settings.get('shot')
        if waits_for(card) and not makes and key not in media:
            say('card %s is empty' % key, 'give it a file under media, or a prompt')


def _node(say, key, name, settings, into, cards, links, nodes):
    from . import plugin_edit, plugin_host as host
    node = nodes.get(name)
    if node is None:
        say('card %s is the node %s, which this plugin does not have' % (key, name[:60]), 'its nodes: %s' % (', '.join(list(nodes)[:12]) or 'none'))
        return
    ports = {port['name']: port for port in node['inputs']}
    for field, value in (settings.get('fields') if isinstance(settings.get('fields'), dict) else {}).items():
        port = ports.get(field)
        chosen = port is not None and (port['type'] in host.PICKS or plugin_edit.painted(port))
        if port is None or port['type'] in host.MEDIA_TYPES and not chosen:
            say('card %s: %s is no setting of the node %s' % (key, str(field)[:40], name), 'save the workflow again with this version of the plugin')
            continue
        try:
            plugin_edit.read(port, value) if chosen else host._value(port, value)
        except ValueError:
            say('card %s: %s cannot be %s' % (key, field, json.dumps(value, ensure_ascii=False)[:40]), 'save the workflow again with this version of the plugin')
    for use in sorted({link[0] for link in into} - {'reference'}):
        say('card %s: a link to it is a %s' % (key, use[:20]), 'link the card again to one of its inputs: %s' % ', '.join(ports))
    held = {link[4] for link in into}
    for port in sorted(held - set(ports)):
        say('card %s: the node %s has no input %s' % (key, name, port[:40]), 'its inputs: %s' % ', '.join(ports))
    for port in ports.values():
        if port['type'] in host.MATERIAL and not (plugin_edit.painted(port) and port['name'] in (settings.get('fields') or {})) and not port.get('optional') and 'when' not in port and port['name'] not in held:
            say('card %s: nothing is linked to %s, and it cannot run without' % (key, port['name']), 'link a card to it, and save the workflow again')
    outputs = {port['name'] for port in node['outputs']} | {'out'}
    for _use, _from, port, *_ in (link for link in links if link[1] == key):
        if port not in outputs:
            say('card %s: the node %s has no output %s' % (key, name, port[:40]), 'its outputs: %s' % ', '.join(sorted(outputs - {'out'})))
