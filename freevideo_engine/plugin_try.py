"""Run one node of a plugin once, with sample inputs, and show what came out (internal; plugins are private for now).

  python -m freevideo_engine.plugin_try <plugin folder> [--node NAME] [--inputs JSON] [--out DIR] [--keep DIR]

For whoever makes a plugin, a person or an agent: nothing of FreeVideo's changes. The folder is copied into a temporary plugins
folder, imported there the way the engine imports it, and the node is run by the same runner the queue uses
(plugin_node_run), in this process's own interpreter, so FreeVideo's own plugins and files are left alone; the packages
its requirements.txt names are fetched into the copy when the node first misses one. Inputs not
given are made up: a text, a number, a choice's first option, and for a picture, a video or a sound a few seconds of a
talking toy rabbit at a potter's wheel (one of FreeVideo's own tour clips; drawn scenes and a tone where that clip is not there).
A picture given for a video input is made into a short video that moves over it.
A node that edits with FreeVideo's own video model (video_model) is tried with a stand-in for it (plugin_video_fake): no graphics
card and no model are needed; what would be drawn is painted in one colour, all else is the original. A place to mark is the
middle of the video, a stretch of time all of it.
The code of a plugin runs here as it is, with what your own account may do: read a stranger's plugin first, or run this where
nothing of yours is.
Prints one JSON object: {ok, node, outputs, shot?, seconds} or {error, fix}. With --keep, a clip of before | after for the
make panel is written there (plugin_making.keep) and named in `kept`.
`shot` is one picture to look at: a picture output as it is; a video output as its first, middle and last frame side by
side. A sound or a value gives no picture, its path or value is in `outputs`."""
import argparse
import itertools
import json
import math
import shutil
import sys
import tempfile
import time
import wave
from pathlib import Path

from . import plugin_edit
from .plugin_environment import ends_first

SAMPLE_SECONDS = 1
SHOT_HEIGHT = 270
PICTURES = ('.png', '.jpg', '.jpeg', '.webp')
CLIP = Path(__file__).resolve().parent.parent / 'web' / 'assets' / 'tour' / 'cc-speech.mp4'
CLIP_SECONDS = 4
MARK = dict(kind='rect', x=.35, y=.3, w=.3, h=.4)        # the place an edit is tried on: the middle


def _scene(width, height, shift=0, seed=1):
    """A picture with detail to look at: a sky and a floor with grain, sharp edges, fine lines, a face-like disc and text."""
    import numpy
    from PIL import Image, ImageDraw
    rng = numpy.random.default_rng(seed)
    y = numpy.linspace(0, 1, height)[:, None]
    base = numpy.zeros((height, width, 3), dtype=numpy.float32)
    base[:, :, 0] = 90 + 80 * y
    base[:, :, 1] = 140 + 60 * (1 - y)
    base[:, :, 2] = 210 - 90 * y
    floor = int(height * .62)
    base[floor:] = base[floor:] * .35 + numpy.array([120, 100, 70], dtype=numpy.float32) * .65
    base += rng.normal(0, 7, base.shape)                       # grain (what a denoiser removes)
    image = Image.fromarray(base.clip(0, 255).astype('uint8'))
    draw = ImageDraw.Draw(image)
    for x in range(0, width, 6):                                # fine lines (what a sharpener shows)
        draw.line((x, floor + 8, x + (x % 24), height), fill=(40, 30, 20), width=1)
    left = int(width * .18) + shift
    draw.rectangle((left, int(height * .3), left + int(width * .22), floor), fill=(190, 60, 50), outline=(20, 20, 20), width=2)
    for row in range(int(height * .3) + 6, floor - 4, 10):      # windows: small hard edges
        draw.rectangle((left + 8, row, left + 22, row + 5), fill=(250, 230, 140))
    cx, cy, r = int(width * .66) + shift, int(height * .42), int(height * .16)
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(232, 190, 160), outline=(60, 40, 30), width=2)
    draw.ellipse((cx - r // 2 - 4, cy - r // 4, cx - r // 2 + 4, cy - r // 4 + 8), fill=(30, 30, 30))
    draw.ellipse((cx + r // 2 - 4, cy - r // 4, cx + r // 2 + 4, cy - r // 4 + 8), fill=(30, 30, 30))
    draw.arc((cx - r // 2, cy, cx + r // 2, cy + r // 2), 20, 160, fill=(120, 40, 40), width=2)
    draw.text((8, 8), 'FreeVideo sample 123', fill=(255, 255, 255))
    return image


def _clip_video(path):
    """The first CLIP_SECONDS of CLIP, picture and sound as they are."""
    import av
    with av.open(str(CLIP)) as source, av.open(str(path), 'w') as target:
        streams = {stream.index: target.add_stream_from_template(stream) if hasattr(target, 'add_stream_from_template') else target.add_stream(template=stream)
                   for stream in (*source.streams.video[:1], *source.streams.audio[:1])}
        for packet in source.demux([source.streams[index] for index in streams]):
            if packet.dts is not None and float(packet.dts * packet.time_base) < CLIP_SECONDS:
                packet.stream = streams[packet.stream.index]
                target.mux(packet)


def _clip_image(path):
    import av
    from . import video_colour
    with av.open(str(CLIP)) as source:
        video_colour.rgb(next(video_colour.frames(source))).to_image().save(path)


def _clip_audio(path):
    import av
    with av.open(str(CLIP)) as source:
        resampler, sound = av.AudioResampler(format='s16', layout='mono', rate=16000), b''
        for frame in source.decode(source.streams.audio[0]):
            sound += b''.join(part.to_ndarray().tobytes() for part in resampler.resample(frame))
            if len(sound) >= 2 * 16000 * CLIP_SECONDS:
                break
    if not sound:
        raise ValueError('no sound')
    with wave.open(str(path), 'wb') as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(sound[:2 * 16000 * CLIP_SECONDS])


def _sample_media(kind, path):
    """The sample for a picture, a video or a sound: from CLIP, or drawn where that is not there or cannot be read."""
    if CLIP.is_file():
        try:
            return dict(image=_clip_image, video=_clip_video, audio=_clip_audio)[kind](path)
        except Exception:   # noqa: BLE001
            pass
    return dict(image=_sample_image, video=_sample_video, audio=_sample_audio)[kind](path)


def _sample_image(path):
    _scene(512, 384).save(path)


def _moving(picture, count):
    """`count` frames of a picture as a slow camera move over it, from its left to its right: all of its height, five
    sixths of its width."""
    from PIL import Image, ImageOps
    from .picture_open import open_picture
    with open_picture(picture) as opened:
        image = ImageOps.exif_transpose(opened).convert('RGB')
    image.thumbnail((1152, 1152))
    width, height = max(16, image.width * 5 // 6 // 2 * 2), max(16, image.height // 2 * 2)
    for index in range(count):
        left = max(0, image.width - width) * index // max(1, count - 1)
        yield image.crop((left, 0, left + width, height))


def _scenes(count):
    """`count` frames of two made-up scenes, moving, with a cut between them."""
    from PIL import ImageChops
    scenes = (_scene(480, 270, 0, 1), _scene(480, 270, 60, 2))
    for index in range(count):
        yield ImageChops.offset(scenes[0 if index < count // 2 else 1], (index * 3) % 480, 0)


def _sample_video(path, picture=None):
    """3 seconds, 24 frames a second, with a tone for sound: landscape 480x270, or a camera move over `picture`."""
    import av
    import numpy
    from . import video_colour, video_threads
    fps, seconds = 24, 3
    frames = _moving(picture, fps * seconds) if picture else _scenes(fps * seconds)
    first = next(frames)
    with av.open(str(path), 'w') as container:
        stream = video_colour.written(video_threads.pin(container.add_stream('libx264', rate=fps)))
        (stream.width, stream.height), stream.pix_fmt = first.size, 'yuv420p'
        sound = None
        try:
            sound = container.add_stream('aac', rate=16000)
            sound.layout = 'mono'
        except Exception:
            sound = None
        for frame in itertools.chain([first], frames):
            for packet in stream.encode(av.VideoFrame.from_ndarray(numpy.asarray(frame), format='rgb24')):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
        if sound is not None:
            total = 16000 * seconds
            samples = (8000 * numpy.sin(2 * numpy.pi * 440 * numpy.arange(total) / 16000)).astype('int16')[None, :]
            audio = av.AudioFrame.from_ndarray(samples, format='s16', layout='mono')
            audio.sample_rate = 16000
            for packet in sound.encode(audio):
                container.mux(packet)
            for packet in sound.encode():
                container.mux(packet)


def _sample_audio(path):
    with wave.open(str(path), 'wb') as sound:
        sound.setnchannels(1)
        sound.setsampwidth(2)
        sound.setframerate(16000)
        sound.writeframes(b''.join(int(8000 * math.sin(2 * math.pi * 440 * i / 16000)).to_bytes(2, 'little', signed=True)
                                   for i in range(16000 * SAMPLE_SECONDS)))


def _sample_file(path, accept):
    """A small file of the first extension the port takes; a .cube is an identity colour table."""
    if accept[0] == '.cube':
        rows = ['LUT_3D_SIZE 2']
        for blue in (0, 1):
            for green in (0, 1):
                for red in (0, 1):
                    rows.append('%d %d %d' % (red, green, blue))
        path.write_text('\n'.join(rows) + '\n', encoding='utf-8')
    else:
        path.write_text('sample\n', encoding='utf-8')


def _sample(port, folder):
    """A value to try the port with: its default; for media, sample files. Of interface 2: a port for several gets as many
    as it needs, two at least. A port that may stay empty gets one only in a try that names no inputs at all."""
    kind = port['type']
    if 'default' in port:
        return port['default']
    if kind == 'range':
        return None         # all of it
    if kind == 'move' or plugin_edit.painted(port):       # as the page sends it: the runner makes the masks (plugin_edit.selection)
        return dict(at=0, shapes=[dict(MARK)], **(dict(dx=.25, dy=0) if kind == 'move' else {}))
    if 'many' in port:
        one = {key: value for key, value in port.items() if key != 'many'}
        return [_sample(dict(one, name='%s-%d' % (port['name'], n + 1)), folder)
                for n in range(min(max(2, port['many']['min']), port['many']['max']))]
    if kind == 'text':
        return 'sample'
    if kind == 'number':
        return 1
    if kind == 'boolean':
        return False
    if kind == 'choice':
        return port['options'][0]
    if kind == 'file':
        path = folder / ('sample-%s%s' % (port['name'], port['accept'][0]))
        _sample_file(path, port['accept'])
        return str(path)
    path = folder / ('sample-%s.%s' % (port['name'], dict(image='png', video='mp4', audio='wav', mask='png')[kind]))
    if kind != 'mask':      # drawn once its picture is known: _sample_mask
        _sample_media(kind, path)
    return str(path)


def _stand_in(node, given, out):
    """The video model of a try, for a node that edits with one: plugin_video_fake."""
    if node.get('video_model') is None:
        return {}
    from . import plugin_host as host, plugin_video_fake
    files = [given[port['name']] for port in node['inputs'] if port['type'] in host.MEDIA_TYPES and isinstance(given.get(port['name']), str)]
    return dict(video=plugin_video_fake.FakeEngine(files, out))


def _asked(plugin_id, name, node, given, out):
    """The question of a node that has one, as it would be asked: {text, pictures: [their places]}, {questions: [those]} of a list, {problem} or {} for none. Nobody is
    asked here: the node runs with --answer, or with None, which is what it finds where no prompt model is installed."""
    if not node.get('ask'):
        return None
    from . import plugin_ask, plugin_node_run
    place = out / 'asked'
    plugin_node_run.run(plugin_id, name, given, place, ask={})
    try:
        kept = json.loads((place / plugin_ask.QUESTION).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return dict(problem='ask ended without a question')
    if kept.get('problem'):
        return dict(problem=kept['problem'])
    question = kept['question']
    rows = [dict(text=one['text'], pictures=[str(place / shown) for shown in one['pictures']]) for one in (question if isinstance(question, list) else [question] if question else ())]
    return dict(questions=rows) if isinstance(question, list) else rows[0] if rows else {}


def _frame_at(path, fraction):
    pictures = _pictures(path, (fraction,))
    return pictures[0] if pictures else None


def _frames(path, fractions=(0., .5, 1.)):
    """One picture per fraction of the video's length, side by side."""
    from PIL import Image
    pictures = _pictures(path, fractions)
    if not pictures:
        return None
    scaled = [picture.resize((max(1, round(picture.width * SHOT_HEIGHT / picture.height)), SHOT_HEIGHT)) for picture in pictures]
    sheet = Image.new('RGB', (sum(p.width for p in scaled), SHOT_HEIGHT))
    left = 0
    for picture in scaled:
        sheet.paste(picture, (left, 0))
        left += picture.width
    return sheet


def _pictures(path, fractions):
    """The frames at these fractions of the video's length (PyAV)."""
    import av
    from . import video_colour
    pictures = []
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        total = float(stream.duration * stream.time_base) if stream.duration else float(container.duration or 0) / 1_000_000
        for fraction in fractions:
            target = max(0., total * fraction - (.05 if fraction >= 1 else 0.))
            container.seek(int(target / stream.time_base), stream=stream, backward=True)
            last = None
            for frame in video_colour.frames(container, stream):
                last = frame
                if frame.time is not None and frame.time >= target:
                    break
            if last is not None:
                pictures.append(video_colour.rgb(last).to_image())
    return pictures


def _sample_mask(path, picture):
    """A mask to try: the middle of the picture it belongs to (its size), white on black."""
    from PIL import Image, ImageDraw
    from .plugin_node_inputs import shown
    size = (640, 360)
    if isinstance(picture, str) and picture:
        size = shown(picture)       # as a person sees it: a phone's upright photo is stored lying
    mask = Image.new('L', size, 0)
    ImageDraw.Draw(mask).ellipse([size[0] // 4, size[1] // 4, size[0] * 3 // 4, size[1] * 3 // 4], fill=255)
    mask.save(path)


def _shot(outputs, node, out):
    for port in sorted(node['outputs'], key=lambda port: (port['type'] == 'mask', not port.get('main'))):
        value = outputs.get(port['name'])
        value = value[0] if isinstance(value, list) and value else value
        if port['type'] in ('image', 'mask') and value:
            return value
        if port['type'] == 'video' and value:
            sheet = _frames(value)
            if sheet is not None:
                path = out / 'shot.png'
                sheet.save(path)
                return str(path)
    return None


def _example(outputs, node, name, folder):
    """The result kept as the node's example picture, examples/<node>.jpg in the plugin's folder (.webp when parts of it are
    see-through; of a video, its middle frame), at most 1024 px and the size the host takes. Its place, or None: the
    result has no picture, or the folder has something else there."""
    from PIL import Image
    from .plugin_host import EXAMPLE_BYTES
    from .plugin_upright import open_picture
    for port in sorted(node['outputs'], key=lambda port: (port['type'] == 'mask', not port.get('main'))):
        value = outputs.get(port['name'])
        value = value[0] if isinstance(value, list) and value else value
        if port['type'] not in ('image', 'video', 'mask') or not value:
            continue
        if port['type'] == 'video':
            picture = _frame_at(value, .5)
        else:
            with open_picture(value) as opened:
                picture = opened.convert('RGBA' if opened.mode in ('RGBA', 'LA', 'PA') or 'transparency' in opened.info else 'RGB')
        if picture is None:
            return None
        clear = picture.mode == 'RGBA' and picture.getchannel('A').getextrema()[0] < 255
        picture = picture if clear else picture.convert('RGB')
        target = folder / 'examples' / ('%s.%s' % (name, 'webp' if clear else 'jpg'))
        if target.parent.is_symlink() or target.is_symlink() or (target.parent.exists() and not target.parent.is_dir()):
            return None
        target.parent.mkdir(exist_ok=True)
        for side in (1024, 768, 512):
            picture.thumbnail((side, side))
            picture.save(target, quality=90)
            if target.stat().st_size <= EXAMPLE_BYTES:
                return target.relative_to(folder).as_posix()
        target.unlink()
        return None
    return None


KEEP_TRIES_SECONDS = 24 * 3600
KEEP_TRIES = 20
COPY_SECONDS = 15 * 60     # longer than a try may run (agent/plugin_tools): what is left of a copy by then is nobody's
COPY = 'fv-plugin-copy-'   # a folder of a try's own, only for its copy of the plugin
PACKAGES = 'fv-plugin-packages-'     # the packages one plugin folder's last try fetched, for its next
KEEP_PACKAGES = 5
COPIES = ('plugins', 'no-official-plugins')     # where a try of an earlier version left its copy, in its own try folder


def clear_old_tries(now=None):
    """Remove this account's try folders from more than a day ago, and all but the newest KEEP_TRIES. A try's folder holds
    the samples and the outputs, and stays after the run because the assistant looks at the result; nothing else removes
    it. A copy of a plugin a try could not remove itself (Windows holds a loaded file) goes with the next one."""
    import os
    import stat
    now = time.time() if now is None else now
    cutoff = now - KEEP_TRIES_SECONDS
    uid = os.getuid() if hasattr(os, 'getuid') else None
    try:
        entries = list(os.scandir(tempfile.gettempdir()))
    except OSError:
        return 0
    removed, mine, packages = 0, [], []
    for entry in entries:
        if not entry.name.startswith(('fv-plugin-try-', COPY, PACKAGES)):
            continue
        try:
            info = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        if stat.S_ISDIR(info.st_mode) and (uid is None or info.st_uid == uid):
            if entry.name.startswith(PACKAGES):
                packages.append((info.st_mtime, entry.path))
            elif not entry.name.startswith(COPY):
                mine.append((info.st_mtime, entry.path))
            elif info.st_mtime < now - COPY_SECONDS:
                shutil.rmtree(entry.path, ignore_errors=True)
    for index, (at, path) in enumerate(sorted(packages, reverse=True)):
        if at < cutoff or index >= KEEP_PACKAGES:
            shutil.rmtree(path, ignore_errors=True)
    for index, (at, path) in enumerate(sorted(mine, reverse=True)):
        if at < cutoff or index >= KEEP_TRIES:
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
        elif at < now - COPY_SECONDS:
            for copy in COPIES:
                shutil.rmtree(Path(path) / copy, ignore_errors=True)
    return removed


def _packages(folder):
    """Where the packages of this plugin folder wait between tries, None when it asks for none. Another requirements.txt,
    another folder or another FreeVideo has another place."""
    import hashlib
    import sys
    from . import plugin_host, plugin_requirements
    named = plugin_requirements.file_of(folder)
    if named is None:
        return None
    try:
        wanted = named.read_bytes()
    except OSError:
        return None
    told = '\0'.join((str(folder), sys.executable, sys.version, plugin_host.engine_constraints())).encode('utf-8', 'surrogateescape')
    return Path(tempfile.gettempdir()) / (PACKAGES + hashlib.sha256(told + b'\0' + wanted).hexdigest()[:32])


def _move_packages(source, target):
    """Renamed, so two tries at once never share them: the second finds none and fetches its own. Only a folder of this
    account that nobody else may write in is taken. False when there is none or it cannot be moved (Windows holds a loaded file)."""
    import os
    import stat
    try:
        info = os.lstat(source)
        if not stat.S_ISDIR(info.st_mode) or (hasattr(os, 'getuid') and (info.st_uid != os.getuid() or info.st_mode & 0o022)):
            return False
        os.rename(source, target)
        return True
    except OSError:
        return False


def run(folder, node=None, inputs=None, out=None, keep=None, example=False, at=None, reply=None):
    if not out:
        clear_old_tries()
    out = Path(out) if out else Path(tempfile.mkdtemp(prefix='fv-plugin-try-'))
    out.mkdir(parents=True, exist_ok=True)
    # Never in `out`: that may be a folder of the person's, with a `plugins` of its own in it.
    work = Path(tempfile.mkdtemp(prefix=COPY))
    import os
    folder = Path(folder).expanduser().resolve()
    packages = _packages(folder)
    try:
        return _run(folder, node, inputs, out, keep, work, example, packages, at, **(dict(reply=reply) if reply else {}))
    finally:        # the copy is large; the samples and the results stay, and the packages for the next try of this folder
        for fetched in work.glob('*/*/.deps') if packages else ():
            if _move_packages(fetched, packages):
                os.utime(packages)
        shutil.rmtree(work, ignore_errors=True)


def _from(at, value):
    """A file named from the folder the caller stands in, or from the person's own, as its full path."""
    return str(Path(at or '.').absolute() / Path(value).expanduser()) if isinstance(value, str) and value else value


def _run(folder, node, inputs, out, keep, work, example=False, packages=None, at=None, reply=None):
    try:
        plugin_id = json.loads((folder / 'plugin.json').read_text(encoding='utf-8'))['id']
        if not isinstance(plugin_id, str):
            raise ValueError('id')
    except (OSError, ValueError, KeyError):
        return dict(ok=False, error='no readable plugin.json with an id', fix='fv plugin check %s' % folder)
    import os
    plugins = work / 'plugins'
    plugins.mkdir()
    os.environ['FREEVIDEO_PLUGINS'] = '1'
    os.environ['FREEVIDEO_PLUGINS_DIR'] = str(plugins)
    os.environ['FREEVIDEO_PLUGIN_GITHUB'] = '1'      # a copy in a folder of this run's own: FreeVideo's plugins are left alone
    from . import plugin_dev
    if not plugin_dev.valid_id(plugin_id):
        return dict(ok=False, error='id %r is not <owner>/<name>' % plugin_id, fix='fv plugin check %s' % folder)
    from . import plugin_host as host
    from . import plugin_ask, plugin_node_run, plugin_refuse
    # A plugin made to replace one of FreeVideo's own (same id) is tried as itself: here the official folder holds only
    # it (outside that folder, FreeVideo's owner reads as someone passing as FreeVideo and is not read at all).
    nothing = work / 'no-official-plugins'
    nothing.mkdir(exist_ok=True)
    host.official_root = lambda: nothing
    from . import plugin_registry
    target = plugin_dev.staged(folder, nothing if plugin_id.split('/', 1)[0] in plugin_registry.OFFICIAL_OWNERS else plugins)
    try:
        manifest = host.read_manifest(target)
    except ValueError:
        return dict(ok=False, error='FreeVideo cannot read the manifest', fix='fv plugin check %s' % folder)
    if manifest['id'] in host.ONE_PRESS:
        host.write_state({manifest['id']: dict(installed=True)})     # in this run's own folder: off until Install is pressed
    page = None
    if manifest.get('web_entry'):
        from . import plugin_page_check
        result = plugin_page_check.load(target / manifest['web_entry'], [target / file for file in manifest.get('web_files') or [] if file != manifest['web_entry']])
        page = dict(loaded=result['ran'] and not result['errors'], registered=result['registered'], errors=result['errors'], pressed=result.get('actions') or [], cards_after=result.get('cards') or [], typing=result.get('typing') or []) if result['ran'] else dict(loaded=None, note='no node on this computer, so the page module was not loaded')
        if page and any(not row['update_called'] for row in page.get('typing') or []):
            page['warning'] = 'typing into a card\'s box did not call update, so the text is lost when the card redraws: on: value => update({ words: value }), and show card.settings.words'
    if not manifest['engine_entry']:
        return dict(ok=not (page and page.get('errors')), node=None, page=page, note='no engine code, so no node to run')
    if packages:
        _move_packages(packages, target / host.DEPS)
    try:
        loaded = host._import(manifest, target)
    except Exception as error:   # noqa: BLE001
        return dict(ok=False, error='import failed', detail=str(error)[:120], fix='fv plugin check %s' % folder)
    nodes = loaded.api.nodes
    if not nodes:
        return dict(ok=not (page and page.get('errors')), node=None, page=page, note='it registers no node')
    if node is None and len(nodes) == 1:
        node = next(iter(nodes))
    if node not in nodes:
        return dict(ok=False, error='which node?', nodes=sorted(nodes), fix='fv plugin try %s --node <one of nodes>' % folder)
    given = dict(inputs or {})
    for port in nodes[node]['inputs']:
        if port['type'] in host.MEDIA_TYPES and given.get(port['name']):
            value = given[port['name']]
            given[port['name']] = [_from(at, one) for one in value] if isinstance(value, list) else _from(at, value)
    samples = out / 'samples'
    samples.mkdir(exist_ok=True)
    try:
        for port in nodes[node]['inputs']:
            if port['name'] not in given:
                given[port['name']] = None if inputs and port.get('optional') else _sample(port, samples)
            elif 'many' in port and isinstance(given[port['name']], str):
                given[port['name']] = [given[port['name']]]
            elif port['type'] == 'video' and Path(str(given[port['name']])).suffix.lower() in PICTURES:
                moving = samples / ('sample-%s.mp4' % port['name'])
                _sample_video(moving, Path(given[port['name']]).expanduser())
                given[port['name']] = str(moving)
        for port in nodes[node]['inputs']:
            if (port['type'] == 'range' or plugin_edit.painted(port)) and isinstance(given.get(port['name']), dict):
                given[port['name']] = plugin_edit.read(port, given[port['name']])       # as the page sends it
            elif port['type'] == 'mask' and not plugin_edit.painted(port) and port['name'] not in (inputs or {}) and given[port['name']]:
                _sample_mask(given[port['name']], given.get(port['of']))
    except Exception as error:   # noqa: BLE001
        return dict(ok=False, error='no sample for %s: %s' % (port['name'], str(error)[:80]), fix='give it in --inputs')
    _gpu_peak_reset()
    started = time.perf_counter()
    result_dir = out / 'run'
    asked = _asked(manifest['id'], node, nodes[node], given, out)
    if asked and 'problem' in asked:
        return dict(ok=False, node=node, error='bad_question', detail=asked['problem'], fix='correct what `ask` returns; the node would run without an answer')
    plugin_node_run.run(manifest['id'], node, given, result_dir, **_stand_in(nodes[node], given, result_dir), **({} if asked is None else dict(answer=plugin_ask.answers(reply))))
    try:
        result = json.loads((result_dir / 'result.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        result = dict(error='plugin_failed')
    seconds = round(time.perf_counter() - started, 1)
    if 'outputs' not in result:
        fixes = dict(plugin_failed='correct what detail says, at the line it names, then check and try again', bad_value='run returns {output name: value}, a file as its place in context.out: fv plugin api node',
                     not_found='fv plugin check %s' % folder, stopped='fv plugin check %s' % folder)
        if result.get('error') == plugin_refuse.CODE:      # as it should: the sample does not suit it
            fixes[plugin_refuse.CODE] = 'the node refused the sample, in the words a person will see: give one that suits it in --inputs'
            result['detail'] = ' '.join(filter(None, (plugin_refuse.english(result.get('said')), plugin_refuse.english(result.get('said_next')))))
        wrong = next((port for port in nodes[node]['inputs'] if port['name'] == result.get('port')), None) if result.get('error') == 'bad_value' else None
        if wrong:       # what was given, not what the plugin did
            result['detail'] = 'input %s: not a value it takes' % wrong['name']
            fixes['bad_value'] = ('give it in --inputs: the path of a file that is there' if wrong['type'] in host.MEDIA_TYPES else
                                  'give it in --inputs a %s within what the input declares, or correct its default' % wrong['type'])
        last = (host.read_state().get(manifest['id']) or {}).get('last_error')
        last = last if isinstance(last, dict) else {}
        said = str(result.get('detail') or last.get('error') or '')
        if 'No module named' in said:
            fixes['plugin_failed'] = 'name the package it is in, one a line, in requirements.txt beside plugin.json; a file of the plugin\'s own is found after sys.path.append(str(Path(__file__).parent))'
        return dict(ok=False, node=node, error=result.get('error'), detail=said[:200] or None,
                    fix=fixes.get(result.get('error'), 'fv plugin check %s' % folder), seconds=seconds)
    shot = _shot(result['outputs'], nodes[node], out)
    answer = dict(ok=not (page and page.get('errors')), node=node, outputs=result['outputs'], shot=shot, page=page, seconds=seconds, folder=str(out))
    if asked:
        answer['asked'] = asked
    declared = nodes[node]
    if declared.get('video_model') is not None:
        answer['note'] = 'a stand-in drew this: what is painted in one colour is what the video model would draw, all else is the original'
        if example:     # it would show people what the plugin does not make
            answer['example'], example = 'not saved: make one with the real model, on the canvas', False
    if example:
        saved = _example(result['outputs'], nodes[node], node, folder)
        answer['example'] = saved or 'not saved: the result has no picture'
        from . import plugin_sample_workflow
        answer['workflow'] = plugin_sample_workflow.write(folder, manifest['id'], nodes, node, given, inputs, result['outputs'], lambda path: _frame_at(path, .5))
    if keep:
        try:
            from . import plugin_making
            answer['kept'] = plugin_making.keep(keep, given, nodes[node], result['outputs']) or None
        except Exception:   # noqa: BLE001 - only a clip to look at
            pass
    peak = _gpu_peak()
    if peak:
        answer['gpu_peak_mb'] = peak     # the most graphics memory the node held at once (what decides which model fits which card)
    return answer


def _torch():
    import sys
    torch = sys.modules.get('torch')
    try:
        return torch if torch is not None and torch.cuda.is_available() else None
    except Exception:   # noqa: BLE001
        return None


def _gpu_peak_reset():
    torch = _torch()
    if torch is not None:
        torch.cuda.reset_peak_memory_stats()


def _gpu_peak():
    """Peak graphics memory in MB (decimal) the node used, or 0 when it used none or torch is not loaded."""
    torch = _torch()
    return round(torch.cuda.max_memory_allocated() / 1e6) if torch is not None else 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog='freevideo_engine.plugin_try')
    parser.add_argument('folder')
    parser.add_argument('--node')
    parser.add_argument('--inputs')
    parser.add_argument('--out')
    parser.add_argument('--keep')
    parser.add_argument('--example', action='store_true')
    parser.add_argument('--at')         # where a file of --inputs is looked for when it is named from a folder
    parser.add_argument('--answer')      # what the prompt model is taken to say to the node's question
    args = parser.parse_args(argv)
    ends_first()
    try:
        inputs, reply = (json.loads(given) if given else None for given in (args.inputs, args.answer))
    except ValueError:
        print(json.dumps(dict(ok=False, error='--inputs or --answer is not JSON')))
        return 2
    value = run(args.folder, args.node, inputs, args.out, args.keep, args.example, args.at, reply)
    print(json.dumps({k: v for k, v in value.items() if v is not None}, ensure_ascii=False))
    return 0 if value.get('ok') else 1


if __name__ == '__main__':
    sys.exit(main())
