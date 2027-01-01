"""What the assistant is doing to the plugin it makes, as facts for the make panel (GET /freevideo/plugins/making).

The tools that make a plugin (agent/plugin_tools) run in the assistant's own process, so they write down here, in the
plugins folder, what they do as they do it: one small record, `.making/now.json`, and for each try one clip to look at.
Nothing in it is a guess: a step stands there because its tool runs or has ended.

- step: 'new', 'check', 'try' or 'install'; running; ok (once it ended); at (when, in seconds).
- id, name, said: the plugin's own, read from its folder (the name only once it has one of its own).
- pair: what the last try that worked did (of the same code, the last one whose result was chosen to be shown, or else the first), `before | after` in one picture that moves where the plugin makes a video (one
  file, so the two halves never drift apart), with its first picture as poster; `sides` 2, or 1 where the plugin takes no
  picture (then it is only what came out). before: the material alone, there from the start.
- made: the same try, only what came out and whole, with a picture of it as `still`: what the panel's finished card shows.
- done: false from the empty folder on, and while a tool runs or after one that found a problem. going: it is being worked on,
  by its last step and the files written since. An assistant may listen for the person's next words while it goes on, and the
  service then takes its turn for over (agent/sessions.working): this says that it is not, until it has said what came of it.
The clips lie in `.making/<the plugin's folder name>/`; the newest KEEP of a plugin stay."""
import hashlib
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
KEEP = 40
WIDTH, HEIGHT = 960, 540
SECONDS, FPS = 5, 24
# Nothing written and no tool run for so long, in seconds, and nobody is at it any more: a tool that runs, which no try outlasts;
# a plugin not done, whose next file an assistant may think about for minutes; one that works, whose assistant has not said so yet;
# one that works, and its assistant has said something without ending its turn.
RUNS, WRITES, TRIES, SAYS = 1800, 600, 180, 60
_NEW = {}       # {the plugin made for the first time: when it was begun}, until it is done
MOST_FILES = 2000
CODE = ('.py', '.js', '.mjs', '.css', '.html', '.glsl', '.frag', '.cube')
EXAMPLE = re.compile(rb'''['"]?\bexample['"]?\s*[=:]\s*(['"])[^'"\n]*\1''')
MOST_BYTES = 4 << 20
FILE = re.compile(r'(?:before|pair|made)-\d{10,16}\.(?:jpg|mp4)')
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


def note(folder, step, ok=None, kept=None, example=False):
    """The tool `step` begins (ok None) or has ended on this plugin folder; `example`: a try whose result the assistant chose to be
    shown. Never fails: making a plugin does not depend on it."""
    try:
        if step not in STEPS:
            return
        manifest = _id(folder)
        if manifest is None:
            return
        was = _read() or {}
        same = was.get('id') == manifest['id']
        now = dict(id=manifest['id'], folder=str(Path(folder)), step=step, running=ok is None, ok=ok, at=round(time.time(), 1))
        # The first that worked stays, until one is chosen to be shown or the code is another: what comes after is often something
        # odd, such as words far too long. `code`: what made the clip; `tried`: what the try under way runs.
        code = was.get('code') if same else None
        if step == 'try' and ok is None:
            now['tried'] = _code(folder)
        elif step == 'try' and kept:
            ran = was.get('tried') if same and was.get('running') else _code(folder)
            if code is not None and ran == code and not example:
                kept = None
            code = ran
        if code is not None:
            now['code'] = code
        for key in ('before', 'pair', 'poster', 'made', 'still', 'sides'):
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


def _files(folder):
    """The plugin's files; what FreeVideo itself puts there (names with a dot, caches) is none."""
    looked = 0
    for base, folders, files in os.walk(folder):
        folders[:] = sorted(name for name in folders if not name.startswith('.') and name != '__pycache__')
        for name in sorted(files):
            looked += 1
            if looked > MOST_FILES:
                return
            if not name.startswith('.'):
                yield os.path.join(base, name)


def _code(folder):
    """What its code does, as a hash: the picture a node shows before its first run (`example`, put in after a try) is no part of it. None: a file
    cannot be read now."""
    found = hashlib.sha256()
    for path in _files(folder):
        if path.endswith(CODE):
            try:
                with open(path, 'rb') as stream:
                    text = stream.read(MOST_BYTES)
            except OSError:
                return None
            found.update(os.path.relpath(path, folder).encode() + b'\0' + b''.join(EXAMPLE.sub(b'', text).replace(b',', b'').split()) + b'\0')
    return found.hexdigest()


def _written(folder):
    """When a file of the plugin was last written, in seconds."""
    newest = 0
    try:
        for path in _files(folder):
            newest = max(newest, os.stat(path, follow_symlinks=False).st_mtime)
    except (OSError, TypeError, ValueError):
        pass
    return newest


def _standing(was, manifest):
    """dict(done, going), see above."""
    step, at = was.get('step'), was.get('at')
    at = at if type(at) in (int, float) else 0
    done = not was.get('running') and was.get('ok') is not False and step != 'new'
    kinds = manifest.get('kinds')
    if was.get('running'):
        limit = RUNS
    elif not done:
        limit = WRITES
    else:
        # It works. Whether more is to come only the assistant knows: it is through once it says something after its last tool (one
        # that listens for the next words as it goes on does not come back for them). One that says nothing is waited for a while.
        from .agent.sessions import Sessions, words_now
        turn, said, told = words_now()
        if told is not None and told >= at and turn and Sessions.here is not None and Sessions.here.working(turn.rsplit('.', 1)[0]):
            at, limit = told, SAYS          # on its way it also says how far it is: its turn is not over
        elif told is not None and told >= at or said is None and not (step == 'check' and isinstance(kinds, list) and 'node' in kinds):
            return dict(done=True, going=False)
        else:
            limit = TRIES
    return dict(done=done, going=abs(time.time() - max(at, _written(was.get('folder') or ''))) < limit)


def now():
    """The record as the page reads it, without a path of this computer; {} when nothing was made here yet."""
    was = _read()
    if was is None or _uninstalled_since(was):
        return {}
    row = {key: was[key] for key in ('id', 'step', 'running', 'ok', 'at', 'sides') if key in was}
    installed = plugin_host.folder_of(was['id'])
    manifest = _id(was.get('folder') or '') or (_id(installed) if installed else None) or {}
    row.update(_standing(was, manifest))
    name, said = manifest.get('name'), manifest.get('description')
    row['name'] = name[:80] if isinstance(name, str) and name.strip() and name != was['id'] else ''
    row['said'] = said[:300] if isinstance(said, str) else ''
    row['i18n'] = {tag: {key: text for key, text in words.items() if key != 'usage'} for tag, words in plugin_host._i18n(manifest.get('i18n'), was['id']).items()} if row['name'] else {}
    for key in ('before', 'pair', 'poster', 'made', 'still'):
        if isinstance(was.get(key), str) and FILE.fullmatch(was[key]):
            row[key] = '%s/%s' % (plugin_dev.folder_for(was['id']), was[key])
    return row


def first():
    """The id of the plugin being made for the first time and not done yet: no card of it is shown until it is. None: there is none.
    It is one begun (its mark written) since the person last said something, and stays it until it is done, whatever they say
    meanwhile; one that was there before goes on being shown."""
    was = _read()
    if was is None or not _standing(was, _id(was.get('folder') or '') or {})['going']:
        _NEW.clear()
        return None
    from .agent.sessions import words_now
    from .plugin_dev import DEV_MARK
    said = words_now()[1]
    try:
        begun = (plugin_host.root() / plugin_host.folder_name(was['id']) / DEV_MARK).stat().st_mtime
    except OSError:
        return None
    if said is not None and begun >= said:
        _NEW[was['id']] = begun
    return was['id'] if _NEW.get(was['id']) == begun else None


def file(folder, name):
    """The clip's path, or None for anything that is not one."""
    if not (isinstance(folder, str) and NAME.fullmatch(folder) and isinstance(name, str) and FILE.fullmatch(name)):
        return None
    path = root() / folder / name
    return path if path.is_file() and not path.is_symlink() else None


def example(plugin_id):
    """What the last try shown of this plugin did, before beside after, as a JPEG's bytes; None when there is none. Its tries from before
    its maker signed in lie under its earlier id."""
    ids = [plugin_id, *(old for old, new in plugin_host._aliases().items() if new == plugin_id)]
    was = _read() or {}
    names = [(was['id'], was['poster'])] if was.get('id') in ids and isinstance(was.get('poster'), str) else []
    for one in ids:
        try:
            names += [(one, name) for name in sorted((p.name for p in _folder(one).glob('pair-*.jpg')), reverse=True)]
        except (OSError, ValueError):
            continue
    for one, name in names:
        path = file(plugin_dev.folder_for(one), name)
        if path is not None:
            try:
                return path.read_bytes()
            except OSError:
                continue
    return None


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


def _fit(picture, width, height, Image, whole=False):
    """Filling the box, cut around its middle; a tall picture (with `whole`: any of another shape) whole, on black, so nobody's
    head is cut off."""
    if picture.height > picture.width or whole and abs(picture.width / picture.height / (width / height) - 1) > .03:
        scale = min(height / picture.height, width / picture.width)
        size = (max(2, round(picture.width * scale)), max(2, round(picture.height * scale)))
        sheet = Image.new('RGB', (width, height))
        sheet.paste(picture.resize(size, Image.Resampling.BILINEAR), ((width - size[0]) // 2, (height - size[1]) // 2))
        return sheet
    scale = max(width / picture.width, height / picture.height)
    size = (max(width, round(picture.width * scale)), max(height, round(picture.height * scale)))
    left, top = (size[0] - width) // 2, (size[1] - height) // 2
    return picture.resize(size, Image.Resampling.BILINEAR).crop((left, top, left + width, top + height))


def _clip(sheets, target, name, still, at):
    """Writes the pictures as the clip `name`, and the one `at` of its length as `still`. False where there is only one: no clip."""
    first, second = next(sheets), next(sheets, None)
    if second is None:
        first.save(still, quality=86)
        return False
    import av
    import numpy
    from . import video_colour, video_threads
    with av.open(str(target / name), 'w', options=dict(movflags='+faststart')) as container:
        stream = video_colour.written(container.add_stream('libx264', rate=FPS))
        stream.width, stream.height, stream.pix_fmt = WIDTH, HEIGHT, 'yuv420p'
        stream.options = dict(crf='23', preset='veryfast')
        stream = video_threads.pin(stream)
        count = 0
        for sheet in itertools.chain((first, second), sheets):
            count += 1
            for packet in stream.encode(av.VideoFrame.from_ndarray(numpy.asarray(sheet), format='rgb24')):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    shown = None
    for shown in _pictures(target / name, int(count * at) + 1):
        pass
    (shown or first).save(still, quality=86)
    return True


def keep(target, given, node, outputs):
    """The clip of one try, written into `target`: {before, pair, poster, made, still, sides}, or {} for a plugin with nothing to see.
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
    if _clip(pairs(), target, 'pair-%d.mp4' % stamp, target / kept['poster'], .5):      # its middle: what a plugin does has begun by then
        kept['pair'] = 'pair-%d.mp4' % stamp
    kept['still'] = 'made-%d.jpg' % stamp
    if _clip((_fit(p, WIDTH, HEIGHT, Image, whole=True) for p in _pictures(after, SECONDS * FPS)), target, 'made-%d.mp4' % stamp, target / kept['still'], .85):      # and is done by then
        kept['made'] = 'made-%d.mp4' % stamp
    for old in sorted((p for p in target.iterdir() if FILE.fullmatch(p.name)), key=lambda p: p.stat().st_mtime)[:-KEEP]:
        old.unlink(missing_ok=True)
    return kept
