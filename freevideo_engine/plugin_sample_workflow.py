"""The example workflow of a plugin somebody makes here, written from a try of it that worked (plugin_try with `example`).

An assistant makes a plugin in its folder and has no canvas to save a workflow from, and a plugin with a node is not published
without one. So the try writes it: a card for each picture, video and sound that went in, the node with the settings it ran with,
and a picture of what came out. Only FreeVideo's own sample goes into it, never a file that was given: that may be the person's,
or somebody else's. One the maker saved from the canvas is left as it is."""
import contextlib
import io
import json
from pathlib import Path

from . import plugin_host as host
from . import plugin_workflows as workflows

OURS = '-sample' + workflows.END      # the end of a file written here: the next try of that node writes it anew
CARDS = dict(image=dict(type='image'), video=dict(type='shot'), audio=dict(type='media', settings=dict(empty='audio')))
WIDE, HIGH = 320, 180
COVER = (1280, 720)
FROM = {'from': 'Made with FreeVideo', 'licence': 'Apache-2.0'}
NOT = 'not written: '


def write(folder, *args):
    try:
        return _write(Path(folder), *args)
    except (OSError, ValueError):
        return NOT + 'its files could not be written: try it with example true once more'


def _write(folder, plugin_id, nodes, name, given, inputs, outputs, sample):
    """What to say of it: the place of the file, or why none was written and what to change; None where the plugin has one of its
    maker's for this node. Never fails: the try worked. `inputs` was given for the try, `given` is all that it ran with; `sample(path)`: a frame of a video."""
    rows = workflows.declared(folder)
    rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    file = 'workflows/%s%s' % (name, OURS)
    if any(row.get('file') != file and _has(folder, row, plugin_id, name) for row in rows):
        return None
    node = nodes[name]
    why = _unfit(node, given, inputs or {})
    if why:
        return NOT + why
    manifest = json.loads((folder / 'plugin.json').read_text(encoding='utf-8'))
    was = next((row for row in rows if row.get('file') == file), {})
    label = was.get('label') or _name(node, manifest)
    if label is None:
        return NOT + 'it is named after the node: give the node, or the plugin, a name of at most %(other)d characters in English and %(zh)d in Chinese' % workflows.NAMES
    if any(path.is_symlink() for path in (folder / 'workflows', folder / 'plugin.json')):
        return NOT + 'workflows and plugin.json are a folder and a file, not links'
    clip, media, files = _clip(plugin_id, name, node, given)
    cover = _cover(node, given, outputs, sample) or _icon(folder, manifest)
    if cover is None and not _sounds(node):
        return NOT + 'it needs a picture, and nothing to look at comes out: give the plugin its icon (icon.png), which is taken then, and try it again'
    kept = _Kept(folder)
    try:
        for place, source in files.items():
            kept.write(place, _jpeg(source) if place.endswith('.jpg') else Path(source).read_bytes())
        row = dict(file=file, label=label)
        if cover is not None:
            row['picture'] = 'workflows/%s-sample.jpg' % name
            kept.write(row['picture'], _saved(cover, 88))
        if media:
            row['media'] = media
        flow = dict(kind='freevideo.workflow', version=1, name=label['en'], clip=clip)
        kept.write(file, (json.dumps(flow, ensure_ascii=False, indent=1) + '\n').encode())
        manifest['workflows'] = [row if one.get('file') == file else one for one in rows] if was else rows + [row]
        kept.write('plugin.json', (json.dumps(manifest, indent=2, ensure_ascii=False) + '\n').encode())
        where = 'workflows[%d]' % manifest['workflows'].index(row)
        wrong = next((found for found in workflows.problems(folder, plugin_id, nodes) if found[0] == where), None)
    except BaseException:
        kept.back()
        raise
    if wrong:
        kept.back()
        return NOT + '%s; %s' % wrong[1:]
    return file


def _has(folder, row, plugin_id, name):
    file = workflows._file(folder, row.get('file'), (workflows.END,), workflows.FILE_BYTES)
    content = workflows._content(file) if file else None
    return content is not None and any(card['type'] == '%s.node-%s' % (plugin_id, name) for card in content[0].values())


def _material(node, given):
    """(port, the files it ran with), of the inputs that are linked in."""
    for port in node['inputs']:
        value = given.get(port['name'])
        if port['type'] in host.MATERIAL and value:
            yield port, value if isinstance(value, list) else [value]


def _unfit(node, given, inputs):
    """Why this try is no example for others, with what to do about it, or None."""
    away = host.unseen(node['inputs'], given)
    for port in node['inputs']:
        name, kind, value = port['name'], port['type'], given.get(port['name'])
        if name in away or value in (None, [], ''):
            continue
        if kind == 'mask':
            return 'it cannot hold a mask: try it with "%s": null in inputs' % name if port.get('optional') else 'a mask is drawn by hand: fv plugin api workflow'
        if kind == 'file':
            return 'it cannot hold the file of %s: try it without one, or fv plugin api workflow' % name
        if kind in host.MATERIAL and inputs.get(name):
            return 'only FreeVideo\'s own sample may go into it: try it with example true and no %s in inputs' % name
        if kind == 'text' and name not in inputs and 'default' not in port:
            return 'give %s in inputs, as a person would write it' % name
    return None


def _name(node, manifest):
    """{language: name} of the node, or of the plugin where the node's does not fit; None without an English and a Chinese one."""
    own = node.get('label')
    own = own if isinstance(own, dict) else dict(en=own)
    further = manifest.get('i18n') if isinstance(manifest.get('i18n'), dict) else {}
    plugin = dict(dict(en=manifest.get('name')), **{tag: one.get('name') for tag, one in further.items() if isinstance(one, dict)})
    for names in (own, plugin):
        out = {tag: text.strip() for tag, text in names.items() if tag != 'values' and isinstance(text, str)
               and 0 < len(text.strip()) <= workflows.NAMES['zh' if str(tag).startswith('zh') else 'other']}
        if out.get('en') and any(out.get(tag) for tag in ('zh', 'zh-Hans', 'zh-CN')):
            return out
    return None


def _clip(plugin_id, name, node, given):
    """(the cards and links, media of its row, {place in the folder: file})."""
    cards, links, media, files = [], [], {}, {}

    def card(key, kind, x, y, settings=None):
        cards.append(dict(key=key, id=key, type=kind, dx=x, dy=y, w=WIDE, h=HIGH, versions=[], current=None, **(dict(settings=settings) if settings else {})))
    away = host.unseen(node['inputs'], given)
    for port, values in _material(node, given):
        if port['name'] in away:
            continue
        for order, value in enumerate(values):
            key, kind = 'c%d' % len(cards), port['type']
            place = 'workflows/sample%s' % ('.jpg' if kind == 'image' else Path(value).suffix.lower())
            card(key, CARDS[kind]['type'], 0, len(cards) * (HIGH + 40), CARDS[kind].get('settings'))
            links.append(dict(use='reference', order=order, **{'from': dict(key=key, port='out'), 'to': dict(key='node', port=port['name'])}))
            media[key], files[place] = dict(FROM, file=place), value
    fields = {port['name']: given[port['name']] for port in node['inputs']
              if port['type'] not in host.MEDIA_TYPES and port['name'] not in away and given.get(port['name']) is not None and given[port['name']] != port.get('default')}
    card('node', '%s.node-%s' % (plugin_id, name), WIDE + 80 if cards else 0, 0, dict(fields=fields) if fields else None)
    return dict(kind='freevideo.cards', version=1, canvas=None, origin=dict(x=0, y=0), inputs=[], cards=cards, links=links), media, files


def _sounds(node):
    return next((port for port in node['outputs'] if port.get('main')), node['outputs'][0])['type'] == 'audio'


def _cover(node, given, outputs, sample):
    """What came out, whole, on a 16:9 picture filled with the same, blurred and darker; where nothing to look at came out, what went in."""
    from PIL import Image, ImageFilter, ImageOps
    from .plugin_upright import open_picture
    if _sounds(node):
        return None
    out = [(port['type'], outputs.get(port['name'])) for port in sorted(node['outputs'], key=lambda port: (port['type'] == 'mask', not port.get('main')))]
    for kind, value in out + [(port['type'], values) for port, values in _material(node, given)]:
        value = value[0] if isinstance(value, list) and value else value
        if kind not in ('image', 'video', 'mask') or not value:
            continue
        if kind == 'video':
            picture = sample(value)
            if picture is None:
                continue
        else:
            with open_picture(value) as opened:
                picture = opened.convert('RGBA')
            plain = Image.new('RGBA', picture.size, (128, 128, 128, 255))
            plain.alpha_composite(picture)
            picture = plain
        picture = picture.convert('RGB')
        ground = ImageOps.fit(picture, COVER).filter(ImageFilter.GaussianBlur(40)).point(lambda level: level * 6 // 10)
        wide = picture.width / picture.height / (COVER[0] / COVER[1])
        whole = ImageOps.fit(picture, COVER) if .97 < wide < 1.03 else ImageOps.contain(picture, COVER)
        ground.paste(whole, ((COVER[0] - whole.width) // 2, (COVER[1] - whole.height) // 2))
        return ground
    return None


def _icon(folder, manifest):
    """For one that only gives words: the plugin's icon, on its own colours."""
    from PIL import Image, ImageFilter, ImageOps
    from .plugin_upright import open_picture
    path = workflows._file(folder, manifest.get('icon'), workflows.PICTURES, workflows.PICTURE_BYTES)
    if path is None:
        return None
    with open_picture(path) as opened:
        icon = ImageOps.contain(opened.convert('RGBA'), (320, 320))
    ground = ImageOps.fit(icon.convert('RGB'), COVER).filter(ImageFilter.GaussianBlur(120)).point(lambda level: level * 4 // 10)
    ground.paste(icon, ((COVER[0] - icon.width) // 2, (COVER[1] - icon.height) // 2), icon)
    return ground


def _saved(picture, quality):
    out = io.BytesIO()
    picture.save(out, 'JPEG', quality=quality)
    return out.getvalue()


def _jpeg(source):
    from .plugin_upright import open_picture
    with open_picture(source) as opened:
        return _saved(opened.convert('RGB'), 92)


class _Kept:
    """The files written over, as they were, to go back to."""

    def __init__(self, folder):
        self.folder, self.was, self.made = folder, {}, not (folder / 'workflows').exists()
        (folder / 'workflows').mkdir(exist_ok=True)

    def write(self, place, data):
        path = self.folder / place
        if path.is_symlink():
            path.unlink()
        self.was.setdefault(path, path.read_bytes() if path.is_file() else None)
        workflows.put(path, data)

    def back(self):
        for path, data in self.was.items():
            with contextlib.suppress(OSError):
                if data is None:
                    path.unlink(missing_ok=True)
                elif path.read_bytes() != data:
                    workflows.put(path, data)
        if self.made:
            with contextlib.suppress(OSError):
                (self.folder / 'workflows').rmdir()
