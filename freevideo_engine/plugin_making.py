"""What the assistant is doing to the plugin it makes, as facts for the make panel (GET /freevideo/plugins/making).

The tools that make a plugin (agent/plugin_tools) run in the assistant's own process, so they write down here, in the
plugins folder, what they do as they do it: one small record, `.making/now.json`, and for each try one clip to look at.
Nothing in it is a guess: a step stands there because its tool runs or has ended.

- step: 'new', 'check', 'try' or 'install'; running; ok (once it ended); at (when, in seconds).
- id, name, said: the plugin's own, read from its folder (the name only once it has one of its own).
- pair: what the last try that worked did, `before | after` in one picture that moves where the plugin makes a video (one
  file, so the two halves never drift apart), with its first picture as poster; `sides` 2, or 1 where the plugin takes no
  picture (then it is only what came out). before: the material alone, there from the start.
The clips lie in `.making/<the plugin's folder name>/`; the newest KEEP of a plugin stay."""
import itertools
import json
import os
import re
import shutil
import time
from pathlib import Path

from . import plugin_dev, plugin_host

FOLDER = '.making'
STEPS = ('new', 'check', 'try', 'install')
KEEP = 24
WIDTH, HEIGHT = 960, 540
SECONDS, FPS = 5, 24
FILE = re.compile(r'(?:before|pair)-\d{10,16}\.(?:jpg|mp4)')
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,120}')


def root():
    return plugin_host.root() / FOLDER


def _folder(plugin_id):
    return root() / plugin_dev.folder_for(plugin_id)


def _id(folder):
    try:
        value = json.loads((Path(folder) / 'plugin.json').read_text(encoding='utf-8'))
        return value if isinstance(value, dict) and plugin_dev.valid_id(value.get('id')) else None
    except (OSError, ValueError, TypeError):
        return None


def note(folder, step, ok=None, kept=None):
    """The tool `step` begins (ok None) or has ended on this plugin folder. Never fails: making a plugin does not depend on it."""
    try:
        if step not in STEPS:
            return
        manifest = _id(folder)
        if manifest is None:
            return
        was = _read() or {}
        same = was.get('id') == manifest['id']
        now = dict(id=manifest['id'], folder=str(Path(folder)), step=step, running=ok is None, ok=ok, at=round(time.time(), 1))
        for key in ('before', 'pair', 'poster', 'sides'):
            value = (kept or {}).get(key) or (was.get(key) if same else None)
            if value:
                now[key] = value
        root().mkdir(parents=True, exist_ok=True)
        path = root() / 'now.json'
        fresh = path.with_name('now.%d.tmp' % os.getpid())
        fresh.write_text(json.dumps(now, ensure_ascii=False), encoding='utf-8')
        os.replace(fresh, path)
    except (OSError, ValueError):
        pass


def _read():
    try:
        value = json.loads((root() / 'now.json').read_text(encoding='utf-8'))
        return value if isinstance(value, dict) and plugin_dev.valid_id(value.get('id')) else None
    except (OSError, ValueError):
        return None


def _uninstalled_since(was):
    """Its clips are there again when that is undone (plugin_row_actions.ASIDE); one made since with the same id is another."""
    try:
        return (plugin_host.root() / '.uninstalled' / (plugin_dev.folder_for(was['id']) + '.json')).stat().st_mtime + .1 >= was.get('at', 0)      # noted to a tenth of a second
    except (OSError, TypeError):
        return False


def now():
    """The record as the page reads it, without a path of this computer; {} when nothing was made here yet."""
    was = _read()
    if was is None or _uninstalled_since(was):
        return {}
    row = {key: was[key] for key in ('id', 'step', 'running', 'ok', 'at', 'sides') if key in was}
    installed = plugin_host.folder_of(was['id'])
    manifest = _id(was.get('folder') or '') or (_id(installed) if installed else None) or {}
    name, said = manifest.get('name'), manifest.get('description')
    row['name'] = name[:80] if isinstance(name, str) and name.strip() and name != was['id'] else ''
    row['said'] = said[:300] if isinstance(said, str) else ''
    row['i18n'] = {tag: {key: text for key, text in words.items() if key != 'usage'} for tag, words in plugin_host._i18n(manifest.get('i18n'), was['id']).items()} if row['name'] else {}
    for key in ('before', 'pair', 'poster'):
        if isinstance(was.get(key), str) and FILE.fullmatch(was[key]):
            row[key] = '%s/%s' % (plugin_dev.folder_for(was['id']), was[key])
    return row


def file(folder, name):
    """The clip's path, or None for anything that is not one."""
    if not (isinstance(folder, str) and NAME.fullmatch(folder) and isinstance(name, str) and FILE.fullmatch(name)):
        return None
    path = root() / folder / name
    return path if path.is_file() and not path.is_symlink() else None


def forget(plugin_id):
    """An uninstalled plugin's clips go with it: they may show the person's own pictures. Never fails."""
    try:
        was = _read()
        if was is not None and was['id'] == plugin_id:
            (root() / 'now.json').unlink(missing_ok=True)
        shutil.rmtree(_folder(plugin_id), ignore_errors=True)
    except (OSError, ValueError):
        pass


def material(folder):
    """At the very start: the picture a try will be made on, for a plugin that takes one. {before} or {}."""
    from . import plugin_try
    clip = plugin_try.CLIP
    manifest = _id(folder)
    if manifest is None or not clip.is_file():
        return {}
    try:
        from PIL import Image
        picture = next(_pictures(clip, 1), None)
        if picture is None:
            return {}
        target = _folder(manifest['id'])
        target.mkdir(parents=True, exist_ok=True)
        name = 'before-%d.jpg' % int(time.time() * 1000)
        _fit(picture, WIDTH, HEIGHT, Image).save(target / name, quality=86)
        return dict(before=name)
    except Exception:   # noqa: BLE001 - only a picture to look at
        return {}


def _pictures(path, most):
    """A picture file's one picture, or a video's first `most` at FPS a second."""
    from PIL import ImageOps
    from . import video_colour
    from .plugin_upright import open_media, open_picture
    path = Path(path)
    if path.suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp', '.bmp'):
        with open_picture(path) as opened:
            yield ImageOps.exif_transpose(opened).convert('RGB')
        return
    with open_media(path) as container:
        stream = container.streams.video[0]
        due, given, last = 0., 0, None
        for frame in video_colour.frames(container, stream):
            at = frame.time if frame.time is not None else given / FPS
            if frame.time is None or at + 1e-6 >= due:
                last = video_colour.rgb(frame).to_image()
            while last is not None and due <= at + 1e-6 and given < most:
                yield last
                given, due = given + 1, due + 1 / FPS
            if given >= most:
                return


def _fit(picture, width, height, Image):
    """Filling the box, cut around its middle; a tall picture whole, on black, so nobody's head is cut off."""
    if picture.height > picture.width:
        scale = height / picture.height
        size = (max(2, round(picture.width * scale)), height)
        sheet = Image.new('RGB', (width, height))
        sheet.paste(picture.resize(size, Image.Resampling.BILINEAR), ((width - size[0]) // 2, 0))
        return sheet
    scale = max(width / picture.width, height / picture.height)
    size = (max(width, round(picture.width * scale)), max(height, round(picture.height * scale)))
    left, top = (size[0] - width) // 2, (size[1] - height) // 2
    return picture.resize(size, Image.Resampling.BILINEAR).crop((left, top, left + width, top + height))


def keep(target, given, node, outputs):
    """The clip of one try, written into `target`: {before, pair, poster, sides}, or {} for a plugin with nothing to see.
    `given` and `outputs` are the node's values by port."""
    from PIL import Image
    first = lambda ports, values: next((str(values[p['name']]) for p in ports if p['type'] in ('video', 'image') and values.get(p['name'])), None)
    after = first(node['outputs'], outputs)
    if after is None:
        return {}
    before = first(node['inputs'], given)
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    stamp = int(time.time() * 1000)
    # One picture of each side at a time: a try may run on a computer with little memory.
    fitted = lambda path: (_fit(p, WIDTH, HEIGHT, Image) for p in _pictures(path, SECONDS * FPS))
    lefts, rights = fitted(before) if before else iter(()), fitted(after)
    left, right = next(lefts, None), next(rights, None)
    if right is None:
        return {}
    kept = dict(sides=2 if left else 1)
    if left:
        kept['before'] = 'before-%d.jpg' % stamp
        left.save(target / kept['before'], quality=86)

    def pair(left, right):
        sheet = right.copy()
        if left:
            # Each its own middle, so what stands there is whole on both sides of the line.
            middle = (WIDTH // 4, 0, WIDTH // 4 + WIDTH // 2, HEIGHT)
            sheet.paste(sheet.crop(middle), (WIDTH // 2, 0))
            sheet.paste(left.crop(middle), (0, 0))
        return sheet

    def pairs():
        """As long as what came out moves, else as long as what went in does; a side that has ended stays on its last picture."""
        l, r = left, right
        yield pair(l, r)
        later = next(rights, None)
        leads = rights if later is not None else lefts
        while True:
            if leads is rights:
                r, l = later, next(lefts, l)
                later = next(rights, None)
            else:
                l = next(lefts, None)
            if (r if leads is rights else l) is None:
                return
            yield pair(l, r)
    kept['poster'] = 'pair-%d.jpg' % stamp
    sheets = pairs()
    first_sheet, second = next(sheets), next(sheets, None)
    if second is None:
        first_sheet.save(target / kept['poster'], quality=86)
    else:
        import av
        import numpy
        from . import video_colour, video_threads
        name = 'pair-%d.mp4' % stamp
        with av.open(str(target / name), 'w', options=dict(movflags='+faststart')) as container:
            stream = video_colour.written(container.add_stream('libx264', rate=FPS))
            stream.width, stream.height, stream.pix_fmt = WIDTH, HEIGHT, 'yuv420p'
            stream.options = dict(crf='23', preset='veryfast')
            stream = video_threads.pin(stream)
            count = 0
            for sheet in itertools.chain((first_sheet, second), sheets):
                count += 1
                for packet in stream.encode(av.VideoFrame.from_ndarray(numpy.asarray(sheet), format='rgb24')):
                    container.mux(packet)
            for packet in stream.encode():
                container.mux(packet)
        kept['pair'] = name
        middle = None                  # the poster is its middle: what a plugin does has begun by then
        for middle in _pictures(target / name, count // 2 + 1):
            pass
        (middle or first_sheet).save(target / kept['poster'], quality=86)
    for old in sorted((p for p in target.iterdir() if FILE.fullmatch(p.name)), key=lambda p: p.stat().st_mtime)[:-KEEP]:
        old.unlink(missing_ok=True)
    return kept
