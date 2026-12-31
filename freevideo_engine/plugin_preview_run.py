"""The process that draws a plugin node's picture with other settings (started by plugin_preview, one at a time).

The plugin's `preview` function gets arrays and gives one back; it is given no path. FreeVideo's own code reads the pictures.
Once the plugin is imported, writing a file, a connection and another program are refused here: a guard against mistakes,
not a sandbox (review and signatures are that layer). The graphics card is hidden, no model is downloaded, no package is
installed, and nothing that goes wrong counts against the plugin.

One request a line on standard input (plugin_preview._message), answered with one line of JSON, {"bytes": n, "seconds": s}
followed by n bytes of WebP, or {"error": "..."}. seconds: how long the drawing took, without reading the pictures. The first line is {"ready": true}.
"""
import argparse
import json
import os
import sys
import time
import traceback
import types
from pathlib import Path

from .plugin_environment import ends_first

REFUSED = ('socket.connect', 'socket.bind', 'socket.sendto', 'socket.getaddrinfo', 'socket.gethostbyname', 'subprocess.Popen', 'os.system',
           'os.exec', 'os.fork', 'os.forkpty', 'os.posix_spawn', 'os.spawn', 'os.startfile', 'os.remove', 'os.rename', 'os.rmdir', 'os.mkdir',
           'os.link', 'os.symlink', 'os.truncate', 'os.chmod', 'os.chown', 'os.utime', 'shutil.rmtree', 'shutil.move', 'shutil.copyfile', 'sqlite3.connect')
WRITES = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
KEPT = 4            # requests whose pictures were made ready, kept for the next ones
BESIDE = 960        # an input of another size than the first picture is made to fit this
SIDE_MOST = 4096    # of a picture the plugin gives back


def _refuse(event, args):
    if event == 'open':
        path, _, flags = args
        if isinstance(path, int) or not (isinstance(flags, int) and flags & WRITES) or os.fspath(path) == os.devnull:
            return
        raise PermissionError('preview does not write files')
    if event in REFUSED:
        raise PermissionError('preview does not use %s' % event)


def _no_model(self, *args, **more):
    raise RuntimeError('preview does not download models')


def _torch(folder):
    """torch, where the plugin names it, before anything is refused: its import looks for a library with the computer's own C
    compiler, through a file of its own. A Mac has no variable that hides its graphics card, so it is hidden here."""
    if not any(b'torch' in path.read_bytes() for path in folder.rglob('*.py') if path.is_file()):
        return
    try:
        import torch
        if sys.platform == 'darwin':
            torch.backends.mps.is_available = lambda: False
    except Exception:   # noqa: BLE001 - one that does not load is said when the plugin asks for it
        pass


def _load(plugin_id, node_name):
    """(the node, its preview function), after the same looks as a run (plugin_node_run)."""
    from . import plugin_host as host, plugin_stop
    folder = host.folder_of(plugin_id)
    if folder is None or folder.parent not in (host.root(), host.official_root()) or folder.is_symlink() or not folder.is_dir():
        raise LookupError('not_found')
    manifest = host.read_manifest(folder)
    if folder.parent != host.official_root() and not plugin_stop.opened():
        raise LookupError('stopped')
    entry = host.read_state().get(plugin_id)
    if host._state_of(manifest, entry if isinstance(entry, dict) else {}) not in ('enabled', 'trial') or not manifest['engine_entry']:
        raise LookupError('stopped')
    host.PluginApi.download = _no_model
    _torch(folder)
    node = host._import(manifest, folder).api.nodes[node_name]
    return node, node['preview']


def _read(path, at, mask=False):
    """(the picture, or the video's frame shown at `at` seconds, as a person sees it: (rows, columns, 3), uint8; how opaque each of its
    pixels is, (rows, columns), None where all are). A mask: one channel, (rows, columns), the same as a run reads."""
    import numpy
    from PIL import ImageOps
    from .canvas_objects import INPUT_KINDS
    from .plugin_node_run import _chosen
    from .plugin_upright import eight_bits, open_picture
    if INPUT_KINDS.get(Path(path).suffix.lower()[1:]) == 'image':
        with open_picture(path) as picture:
            upright = eight_bits(ImageOps.exif_transpose(picture))      # as a run is given it
            if mask:
                return numpy.asarray(_chosen(upright)), None
            opacity = numpy.asarray(upright.convert('RGBA').getchannel('A')) if upright.has_transparency_data else None
            return numpy.asarray(upright.convert('RGB')), None if opacity is None or opacity.min() == 255 else opacity
    from . import video_colour
    from .editor_frames import shown_pixels
    from .plugin_upright import open_media
    with open_media(path) as container:
        stream, chosen = container.streams.video[0], None
        if at > 2:
            container.seek(int((at - 2) / stream.time_base), stream=stream, backward=True)
        for frame in video_colour.frames(container, stream):
            if chosen is not None and (frame.time or 0) > at + 1e-6:
                break
            chosen = frame
        if chosen is None:
            raise ValueError('no frame')
        pixels = shown_pixels(chosen, stream.sample_aspect_ratio)
        return pixels[..., 0] if mask else pixels, None


def _sized(array, size):
    import numpy
    from PIL import Image
    if (array.shape[1], array.shape[0]) == tuple(size):
        return numpy.array(array)
    return numpy.array(Image.fromarray(array).resize(size, Image.LANCZOS))


def _scaled(array, factor):
    return _sized(array, (max(1, round(array.shape[1] * factor)), max(1, round(array.shape[0] * factor))))


def _ready(message):
    """({input: array, list of arrays or None}, how opaque they are in the same form, the scale) for one request."""
    import numpy
    width, height, first = message['width'], message['height'], message['first']
    full, masks = {}, set(message['masks'])
    for name, path in message['media'].items():
        one = lambda value: _read(value, message['at'], name in masks)      # noqa: E731
        full[name] = None if path is None else [one(each) for each in path] if isinstance(path, list) else one(path)
    lead = (full[first][0] if isinstance(full[first], list) else full[first])[0]
    ratio = (width / lead.shape[1], height / lead.shape[0])
    scale = min(1., *ratio)

    def fit(pair):
        if pair is None:
            return None, None
        array, opacity = pair
        factor = scale if array.shape[:2] == lead.shape[:2] else min(1., BESIDE / max(array.shape[:2]))
        if opacity is None:
            return _scaled(array, factor), None
        made = _scaled(numpy.dstack([array, opacity]), factor)      # as one: the colors hidden under what is see-through stay out of its edges
        return made[..., :3].copy(), made[..., 3].copy()
    fitted = {name: [fit(pair) for pair in value] if isinstance(value, list) else fit(value) for name, value in full.items()}
    given, opacity = ({name: [pair[part] for pair in value] if isinstance(value, list) else value[part] for name, value in fitted.items()} for part in (0, 1))
    return given, opacity, scale


def _checked(result):
    """What the plugin gave back, if it is a picture."""
    import numpy
    if not isinstance(result, numpy.ndarray) or result.dtype != numpy.uint8 or result.ndim != 3 or result.shape[2] not in (3, 4) \
            or not 0 < min(result.shape[:2]) <= max(result.shape[:2]) <= SIDE_MOST:
        raise ValueError('preview returns a numpy array of height x width x 3 (or 4, with how opaque each pixel is), uint8')
    return result


def _seeded():
    """The same random numbers every time, so that grain does not jump while a slider moves."""
    import random
    import numpy
    random.seed(0)
    numpy.random.seed(0)
    if 'torch' in sys.modules:
        sys.modules['torch'].manual_seed(0)


def draw(function, message, kept):
    """(the WebP of one request, the seconds it took). `kept`: pictures made ready before."""
    import io
    from copy import deepcopy
    from PIL import Image
    from . import plugin_host as host
    files = [path for value in message['media'].values() for path in (value if isinstance(value, list) else [value]) if path]
    key = json.dumps([message[name] for name in ('media', 'at', 'width', 'height')] + [os.stat(path).st_mtime_ns for path in files])
    if key not in kept:
        while len(kept) >= KEPT:
            kept.pop(next(iter(kept)))
        kept[key] = _ready(message)
    pictures, opacity, scale = kept[key]
    began = time.monotonic()
    given = {**deepcopy(pictures), **message['values']}      # its own arrays: it may paint on them
    context = types.SimpleNamespace(scale=scale, opacity=deepcopy(opacity))
    _seeded()
    made = _checked(function(given, context) if host.takes_context(function) else function(given))
    picture = _scaled(made, min(1., message['width'] / made.shape[1], message['height'] / made.shape[0]))
    out = io.BytesIO()
    Image.fromarray(picture).save(out, 'WEBP', quality=90, method=0)
    return out.getvalue(), round(time.monotonic() - began, 4)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='freevideo_engine.plugin_preview_run')
    parser.add_argument('--plugin', required=True)
    parser.add_argument('--node', required=True)
    args = parser.parse_args(argv)
    ends_first()
    # The two pipes are kept for the requests and the answers: what the plugin prints goes to the log.
    asked, answers = os.fdopen(os.dup(0), 'rb'), os.fdopen(os.dup(1), 'wb')
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.dup2(2, 1)
    sys.dont_write_bytecode = True
    if hasattr(os, 'nice'):
        os.nice(10)

    def answer(head, body=b''):
        answers.write(json.dumps(head).encode('utf-8') + b'\n' + body)
        answers.flush()
    try:
        _, function = _load(args.plugin, args.node)
        import numpy, PIL.Image, PIL.WebPImagePlugin      # noqa: E401, F401 - before nothing more is let through
    except Exception as error:   # noqa: BLE001
        traceback.print_exc()
        answer(dict(error=str(error)[:300] or type(error).__name__))
        return 1
    sys.addaudithook(_refuse)
    answer(dict(ready=True))
    kept = {}
    for line in asked:
        try:
            body, seconds = draw(function, json.loads(line), kept)
        except Exception as error:   # noqa: BLE001 - the page keeps what it shows
            traceback.print_exc()
            answer(dict(error=('%s: %s' % (type(error).__name__, error))[:300]))
        else:
            answer(dict(bytes=len(body), seconds=seconds), body)
    return 0


if __name__ == '__main__':
    sys.exit(main())
