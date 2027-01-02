"""Runs one plugin node in a process of its own.

The canvas queues a node card that takes media or uses the graphics card as a job of kind plugin_node;
the queue holds the graphics card for it as for a generation and starts this module:

    python -m freevideo_engine.plugin_node_run --plugin <id> --node <name> --inputs <inputs.json> --out <folder> [--own <folder>]...

`inputs.json` is {input name: value}; a media input's value is the file's path, which the canvas resolved from its
image:/work:/input: reference; `--own` names a folder of FreeVideo's own that such files lie in (_network_path). The node's run function
gets the values and, when it takes a second argument, a context
with `out` (a pathlib.Path: the folder its media outputs go in). A media output must be a file inside `out`; the canvas moves it to the
library. The result is written to `<out>/result.json`: {"outputs": {...}} or {"error": "plugin_failed" | "bad_value" |
"not_found" | "stopped" | "out_of_memory" (the graphics card) | "ram_pressure" (the computer) | "host_failed" (the engine's own problem: a module of
its environment missing) | "no_space" (the disk is full) |
"packages_offline" (no connection for the packages it needs) | "plugin_refused" (the node says what is wrong with what it was given, plugin_refuse); these six are never
counted against the plugin}; the exit code is 0 only with outputs.

A crash or an out-of-memory error here leaves the engine and its resident models alone. Each run is a fresh load, so a
plugin's failures in a row are counted across runs in its state file: after twice ERRORS_IN_A_ROW (the host's "load
once more, then stop") it is stopped with repeated_errors.
"""
import argparse
import contextlib
import json
import ntpath
import os
import re
import sys
import time
import traceback
import types
from pathlib import Path

from . import plugin_ask, plugin_edit, plugin_host as host
from .app_control import refused
from .canvas_objects import INPUT_KINDS
from .disk_space import ran_out
from .long_paths import plain
from .plugin_environment import ends_first
from .plugin_refuse import Refusal
from .plugin_upright import eight_bits, open_media, upright
from .plugin_video_pipe import NOT_THE_PLUGINS, Remote, VideoError, take, video_error


def _result(out, value):
    out.mkdir(parents=True, exist_ok=True)
    (out / 'result.json').write_text(json.dumps(value), encoding='utf-8')
    return 0 if 'outputs' in value else 1


def _network_parts(value):
    """A path's parts as Windows compares them when it is one of the network, None when it is not. Judged by its text alone. Empty when no
    folder may be said to hold it: a device, or a part that Windows drops or steps back at ('', '.', '..', also with dots or spaces after)."""
    text = ntpath.normcase(str(value))      # '/' as '\\', letters as Windows makes them equal
    if not text.startswith('\\\\') or re.match(r'\\\\\?\\[a-z]:\\', text) and '..' not in text.split('\\'):      # \\?\C:\ is a disk of this computer
        return None
    parts = (text[8:] if text.startswith('\\\\?\\unc\\') else text[2:]).removesuffix('\\').split('\\')
    return parts if len(parts) > 1 and parts[0] != '?' and all(part.strip(' .') for part in parts) else []


def _network_path(value, own=()):
    """A network path (\\\\host\\share, //host/share, \\\\?\\UNC\\...): looking at one on Windows sends the person's sign-in to that
    host, so no media path, in or out, may be one. Except inside `own`, FreeVideo's own folders: on a network drive they resolve to such
    paths themselves, and the computer is signed in there already."""
    parts = _network_parts(value)
    return parts is not None and not any(place and parts[:len(place)] == place for place in map(_network_parts, own))


def _media_in(value, own=()):
    if not isinstance(value, str) or not value:
        raise ValueError('media')
    if _network_path(value, own):
        raise ValueError('media')
    path = Path(value)
    if not path.is_absolute() or not path.is_file():
        raise ValueError('media')
    return str(path)


def _endings(port):
    """What a file made for this output may end in, from interface 2 on: with another ending the page has nothing to show."""
    if port['type'] == 'file':
        return tuple(port['accept'])
    if port['type'] == 'audio':
        return tuple('.' + ending for ending, kind in INPUT_KINDS.items() if kind == 'audio')
    return dict(image=('.png', '.jpg', '.jpeg'), mask=('.png',), video=('.mp4',))[port['type']]


class WrongEnding(ValueError):
    pass


def _media_out(value, out, port=None):
    inside = Path(plain(out.resolve()))
    path = Path(plain(str(value))).resolve() if isinstance(value, (str, Path)) and not _network_path(value, (out, inside)) else None
    if path is None:
        raise ValueError('run gave %s, not the place of a file' % ('nothing' if value is None else type(value).__name__))
    if not path.is_file():
        raise ValueError('run named a file that is not there')
    try:
        path.relative_to(inside)
    except ValueError as error:
        raise ValueError('run named a file outside context.out') from error
    if port is not None and path.suffix.lower() not in _endings(port):
        moving = ' A moving picture is a file output whose accept is .gif and .webp.' if path.suffix.lower() in ('.gif', '.webp') else ''
        raise WrongEnding('output %s is %s, so its file ends in %s, not %s.%s' % (port['name'], port['type'], ' or '.join(_endings(port)), path.suffix or 'nothing', moving))
    return str(path)


def sound_of(path, folder):
    """The sound track of the video at `path`, written into `folder` as a wav at its own rate, in step with the picture:
    where the sound starts late or breaks off there is silence, and no more than two channels. A damaged piece of it is silence
    too, and one that changes on its way goes on as it began. LookupError: it has none."""
    import av
    from .plugin_upright import evenly
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / (Path(path).stem + '.wav')
    with open_media(path) as source:
        if not source.streams.audio:
            raise LookupError('no sound')
        track = source.streams.audio[0]
        picture = source.streams.video[0] if source.streams.video else None
        start = float(picture.start_time * picture.time_base) if picture is not None and picture.start_time else 0.0
        graph, frames = None, evenly(track)
        with av.open(str(target), 'w') as wav:
            out = wav.add_stream('pcm_s16le', rate=track.rate)
            out.layout = 'stereo' if len(track.layout.channels) > 2 else track.layout

            def write():
                while True:
                    try:
                        frame = graph.pull()
                    except (av.error.BlockingIOError, av.error.EOFError):
                        return
                    frame.pts = None
                    wav.mux(out.encode(frame))
            for frame in (one for packet in source.demux(track) for one in frames(packet)):
                if graph is None:
                    graph = av.filter.Graph()
                    steps = [graph.add_abuffer(template=track), graph.add('aresample', 'async=1:min_hard_comp=0.05:first_pts=0')]
                    if len(track.layout.channels) > 2:
                        steps.append(graph.add('aformat', 'channel_layouts=stereo'))
                    steps.append(graph.add('abuffersink'))
                    for one, other in zip(steps, steps[1:]):
                        one.link_to(other)
                    graph.configure()
                if frame.pts is not None:
                    frame.pts -= round(start / float(frame.time_base))
                graph.push(frame)
                write()
            if graph is not None:
                graph.push(None)
                write()
            wav.mux(out.encode(None))
    if graph is None:
        raise LookupError('no sound')
    return str(target)


class _Unfit(Exception):
    def __init__(self, error, port, index, **more):
        self.answer = dict(error=error, port=port, **({} if index is None else dict(index=index)), **more)

    @classmethod
    def of(cls, error, port, index):
        """Why a file could not be made ready: a full disk or too little memory is not the file's fault, and trying again
        helps there; anything else is the file's."""
        traceback.print_exception(error)      # into FreeVideo's log
        return cls(memory_short(error) or ('no_space' if ran_out(error) else 'not_media'), port, index)


def _chosen(picture):
    """One channel, white where chosen. A picture with see-through parts chooses by them (what is left of a cut-out),
    whatever colour it is; any other by how light it is."""
    if 'A' in picture.getbands() or 'transparency' in picture.info:
        alpha = picture.convert('RGBA').getchannel('A')
        if alpha.getextrema()[0] < 255:
            return alpha
    return eight_bits(picture).convert('L')


NOTES = 64 * 1024     # the longest note kept with a mask


def _notes(picture):
    """What a node wrote into the mask it made for the next one (text parts of a PNG whose names begin with fv_), or None."""
    from PIL.PngImagePlugin import PngInfo
    kept = {name: str(value) for name, value in (getattr(picture, 'text', None) or {}).items() if name.startswith('fv_')}
    if not kept or sum(map(len, kept.values())) > NOTES:
        return None
    notes = PngInfo()
    for name, value in kept.items():
        notes.add_text(name, value)
    return notes


def _mask(path, picture, folder, port):
    """The mask a node reads: one channel, white where chosen, as large as the picture it was painted on is shown. One of
    another size is refused, never stretched."""
    from PIL import ImageOps
    from .plugin_node_inputs import shown
    from .plugin_upright import open_picture
    try:
        size, under = shown(path), shown(picture)
        if size != under:
            raise _Unfit('mask_size', port, None, mask=size, image=under)
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / (Path(path).stem + '.png')
        with open_picture(path) as mask:
            _chosen(ImageOps.exif_transpose(mask)).save(target, compress_level=1, pnginfo=_notes(mask))
    except _Unfit:
        raise
    except Exception as error:   # noqa: BLE001 - never the plugin's
        raise _Unfit.of(error, port, None) from None
    return str(target)


PROMPTS = 'prompts.json'      # beside the inputs of a node that borrows the video model: {file: the words it was made from}
TURNING = .5     # the share of the bar for making the copies a node reads (plugin_upright), where one is made


class _Turning:
    """How far those copies are: every video a run is given has its part of TURNING."""
    def __init__(self, out, videos):
        self.out, self.videos, self.number, self.said = out, max(1, videos), 0, False

    def next(self):
        part = TURNING / self.videos
        write = _progress_writer(self.out, part * self.number, part * (self.number + 1), 'plugin_given')
        self.number += 1

        def say(fraction):
            self.said = True
            write(fraction)
        return say

    def done(self):
        """Where the node's own part of the bar begins. A node that never says how far it is must not seem to stand still there."""
        if self.said:
            try:
                (self.out / 'progress.json').unlink(missing_ok=True)
            except OSError:
                pass        # Windows does not delete a file that is being read; the bar stands at the node's beginning then
        return TURNING if self.said else 0.


def _as_given(kind, path, folder, port, index, turning=None):
    """The file a node reads for one item of an input: a picture or video turned the way a person sees it, a video given
    to a sound input as its sound track, each in a folder of its own. Masks are given as they are."""
    try:
        if kind in ('video', 'audio'):
            with open_media(path):     # nothing that is not really a video or a sound reaches the plugin as one
                pass
        if kind in ('image', 'video'):
            return upright(kind, path, folder, turning.next() if turning is not None and kind == 'video' else None)
        if kind == 'audio' and INPUT_KINDS.get(Path(path).suffix.lower()[1:]) == 'video':
            return sound_of(path, folder)
        return path
    except LookupError:
        raise _Unfit('no_sound', port, index) from None
    except Exception as error:   # noqa: BLE001 - never the plugin's
        raise _Unfit.of(error, port, index) from None


def _selected(port, values, ports, clip, folder, video=None):
    """What was chosen on the video, as the node reads it (plugin_edit.selection). `video`: this process sees no graphics card, and the queue,
    which has it, has the chosen thing followed."""
    def tracker(pictures, prompts, keep):
        if video is not None:
            return video.follow(pictures, prompts, keep)
        from .image_gen.segment import point_tracker
        return point_tracker()(pictures, prompts, keep)
    within = next((values.get(other['name']) for other in ports if other['type'] == 'range' and other['of'] == port['of']), None)
    try:
        found = plugin_edit.selection(port, values[port['name']], clip, folder, within=within, tracker=tracker)
    except FileNotFoundError as error:
        traceback.print_exception(error)      # into FreeVideo's log
        raise _Unfit('plugin_model_missing', port['name'], None) from None      # what follows a chosen thing is not here
    except VideoError as error:
        traceback.print_exception(error)
        raise _Unfit(NOT_THE_PLUGINS.get(error.code, 'host_failed'), port['name'], None) from None
    except Exception as error:   # noqa: BLE001 - never the plugin's
        raise _Unfit.of(error, port['name'], None) from None
    if found is None and not port.get('optional'):
        raise _Unfit('no_area', port['name'], None)
    return found


def _linked(path, clip, folder, port):
    """A mask video of another node, as large as the video and with its frames (plugin_edit.linked)."""
    try:
        return plugin_edit.linked(path, clip, folder)
    except plugin_edit.Unlike as error:
        raise _Unfit(error.code, port, None, **error.more) from None
    except Exception as error:   # noqa: BLE001 - never the plugin's
        raise _Unfit.of(error, port, None) from None


def _cut(path, value, folder, port):
    try:
        return plugin_edit.cut(path, value, folder)
    except Exception as error:   # noqa: BLE001 - never the plugin's
        raise _Unfit.of(error, port, None) from None


def _same(node, given, outputs):
    """An edit gives back what it was given, as large and as long: it takes the place of it."""
    main = next(port['name'] for port in node['outputs'] if port.get('main'))
    wrong = plugin_edit.changed(node['kind'], given[plugin_edit.edited(node['kind'], node['inputs'])], outputs[main])
    if wrong:
        raise WrongEnding('output %s: %s' % (main, wrong))


def _stamp(path):
    try:
        found = os.stat(path)
    except OSError:
        return None
    return found.st_size, found.st_mtime_ns


def _outputs(node, result, out, interface):
    """What the run returned, all of it checked before any of it is kept. ValueError: something is missing or not what the
    node declared."""
    if not isinstance(result, dict):
        raise ValueError('run returned %s, not {output name: value} with %s' % ('nothing' if result is None else type(result).__name__,
                                                                                 ', '.join(port['name'] for port in node['outputs'])))
    outputs, seen = {}, set()
    for port in node['outputs']:
        name, kind, value = port['name'], port['type'], result.get(port['name'])
        if name not in result:
            raise ValueError('output %s is not among what run returned (%s)' % (name, ', '.join(str(key)[:40] for key in list(result)[:5]) or 'nothing'))
        if kind not in host.MEDIA_TYPES:
            try:
                outputs[name] = host._value(port, value, output=True)
            except ValueError:
                raise ValueError('output %s: run gave %s, not a %s' % (name, type(value).__name__, kind)) from None
            continue
        if 'many' in port and (not isinstance(value, (list, tuple)) or len(value) > port['many']['max']):
            raise ValueError('output %s: run gives a list of at most %d' % (name, port['many']['max']))
        try:
            items = [_media_out(one, out, port if interface >= 2 else None) for one in (value if 'many' in port else [value])]
        except WrongEnding:
            raise
        except ValueError as error:
            raise ValueError('output %s: %s' % (name, error)) from None
        if interface >= 2:
            if seen & set(items) or len(set(items)) != len(items):
                raise ValueError('output %s: each file is given once' % name)
            seen |= set(items)
        outputs[name] = items if 'many' in port else items[0]
    return outputs


ALIVE = 5.


def _progress_writer(out, begins=0., ends=1., stage='plugin_node'):
    """context.progress(fraction): how far the node is, 0 to 1, for the queue to show (out/progress.json, the file a
    plugin's download writes too), as the part of the bar from `begins` to `ends`. Called for every frame, it writes only
    when the percent is another, or as a sign of life ALIVE seconds after the last time. A bad value or an unwritable file never stops the node."""
    target, last, when = out / 'progress.json', None, 0.

    def progress(fraction):
        nonlocal last, when
        try:
            value = begins + (ends - begins) * max(0.0, min(1.0, float(fraction)))
            if last == int(value * 100) and time.monotonic() - when < ALIVE:
                return
            temporary = target.with_name('progress.json.tmp')
            temporary.write_text(json.dumps(dict(stage=stage, fraction=value)), encoding='utf-8')
            os.replace(temporary, target)
            last, when = int(value * 100), time.monotonic()
        except (OSError, ValueError, TypeError, OverflowError):
            pass
    return progress


HOST_MODULES = {'torch', 'torchvision', 'torchaudio', 'av', 'numpy', 'PIL', 'cv2', 'safetensors', 'triton', 'transformers', 'diffusers',
                'freevideo_engine'}


MAC_FULL = re.compile(r'mps backend out of memory', re.I)      # a Mac's graphics part uses the computer's own memory
CARD_FULL = re.compile(r'out of memory|cudaerrormemoryallocation|(?:cublas|cudnn)_status_alloc_failed', re.I)
RAM_FULL = re.compile(r"not enough memory|can't allocate memory|cannot allocate memory|paging file is too small|os error 1455", re.I)


def memory_short(error):
    """'out_of_memory' when the graphics card had no room left, 'ram_pressure' when the computer had none, else None. An error
    a plugin raised because of one counts as that one."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, MemoryError) or RAM_FULL.search(str(error)) or MAC_FULL.search(str(error)):
            return 'ram_pressure'
        if type(error).__name__ == 'OutOfMemoryError' or CARD_FULL.search(str(error)):
            return 'out_of_memory'
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return None


def not_fetched(error):
    """{error: 'download_failed', 'no_space', or 'plugin_model_missing' with `needed`} when a model the plugin asked for
    (api.download) could not be had, else None. Also when the plugin raised an error of its own because of it. Never the
    plugin's fault, so it does not count against it."""
    from .plugin_download import NotAllowed, NotFetched
    from .plugin_models import NoSpace
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, NotAllowed):
            return dict(error='plugin_model_missing', needed=error.needed)
        if isinstance(error, (NotFetched, NoSpace)):
            return dict(error='download_failed' if isinstance(error, NotFetched) else 'no_space')
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return None


def host_problem(error):
    """Whether an error is the engine's or this computer's, not the plugin's: a module FreeVideo's own environment should have, no
    memory (the graphics card or the host), no room on the disk, an operation this kind of graphics part does not have, a
    library Windows refused to load. Those never count against the plugin."""
    if isinstance(error, ModuleNotFoundError) and str(error.name or '').split('.')[0] in HOST_MODULES:
        return True
    if memory_short(error) or ran_out(error) or refused(error):
        return True
    text = str(error).lower()
    return type(error).__name__ == 'AcceleratorError' or 'cuda error' in text or 'cuda driver' in text or 'for the mps device' in text


def _count_failure(plugin_id, version, error, folder):
    host.record_error(plugin_id, 'run', error, folder, version)
    with host.changing() as state:
        entry = host._entry(state, plugin_id)
        row = entry.get('queue_failures') if isinstance(entry.get('queue_failures'), dict) else {}
        count = (row.get('count', 0) if row.get('version') == version else 0) + 1
        entry['queue_failures'] = dict(version=version, count=count)
    if count >= 2 * host.ERRORS_IN_A_ROW:
        host.stop(plugin_id, 'repeated_errors', version)


def _count_success(plugin_id):
    the_id = host.plugin_id(plugin_id) or plugin_id
    if 'queue_failures' in (host.read_state().get(the_id) or {}):
        with host.changing() as state:
            (state.get(the_id) or {}).pop('queue_failures', None)


def _packages(plugin_id, manifest, folder, error):
    """None when the package a node missed was installed now (its requirements.txt, into the plugin's own folder; once for a
    version), so it can run again; else the error to count, saying why its packages could not be installed."""
    if not isinstance(error, ModuleNotFoundError) or not (folder / 'requirements.txt').is_file() \
            or folder.parent == host.official_root() or host._repaired_once(plugin_id, manifest['version'], 'run'):
        return error
    return None if host.repair_requirements(folder) else host.unrepaired(error, folder, plugin_id, 'run')


def _offline(out, plugin_id, manifest, folder, error):
    """Its packages could not be installed for want of a connection or of room: told, not counted against the plugin."""
    host.record_error(plugin_id, 'run', error, folder, manifest['version'])
    return _result(out, dict(error=dict(connection='packages_offline', space='no_space').get(error.lacks, 'plugin_failed')))


def run(plugin_id, node_name, values, out, *, again=False, prepare=False, own=(), video=None, ask=None, answer=None, times=0, wrote=False, look=None):
    """`ask`: only the node's question is made ({file: the words it was made from}; plugin_ask). `answer`: what the model said to it.
    `times`: how often the person asked for another way. `wrote`: the description in the answer is the person's own.
    `look`: what it made will be looked at ({file: the words it was made from}; plugin_look)."""
    out = Path(out)
    plugin_id = host.plugin_id(plugin_id)   # <owner>/<name>; a bare name from before ids had an owner as freevideo/<name>
    folder = host.folder_of(plugin_id)
    if folder is None or folder.parent not in (host.root(), host.official_root()) or folder.is_symlink() or not folder.is_dir():
        return _result(out, dict(error='not_found'))
    try:
        manifest = host.read_manifest(folder)
    except ValueError:
        return _result(out, dict(error='not_found'))
    from . import plugin_stop
    if folder.parent != host.official_root() and not plugin_stop.opened():   # closed since the job was queued
        return _result(out, dict(error='stopped'))
    entry = host.read_state().get(plugin_id)
    if host._state_of(manifest, entry if isinstance(entry, dict) else {}) not in ('enabled', 'trial'):
        return _result(out, dict(error='stopped'))
    if not manifest['engine_entry']:
        return _result(out, dict(error='not_found'))
    try:
        loaded = host._import(manifest, folder)
    except Exception as error:   # noqa: BLE001
        if (prepare or ask is not None) and not isinstance(error, ModuleNotFoundError):
            return 0      # only a missing package is this step's business: imported without a card, the run itself judges
        if not again:      # first: a package the engine may have (cv2) can be one this plugin brings
            error = _packages(plugin_id, manifest, folder, error)
            if error is None:
                return run(plugin_id, node_name, values, out, again=True, prepare=prepare, own=own, video=video, ask=ask, answer=answer, times=times, wrote=wrote, look=look)
            if getattr(error, 'network', False) or getattr(error, 'lacks', None):
                return _offline(out, plugin_id, manifest, folder, error)
        traceback.print_exception(error)      # into FreeVideo's log (plugin_node_queue._tell)
        if host_problem(error):
            return _result(out, dict(error=memory_short(error) or ('no_space' if ran_out(error) else 'host_failed')))
        _count_failure(plugin_id, manifest['version'], error, folder)
        return _result(out, dict(error='plugin_failed'))
    if prepare:      # before a node takes the graphics card: it imports, its packages installed if it needed them
        return 0
    node = loaded.api.nodes.get(node_name)
    if node is None:
        return _result(out, dict(error='not_found'))
    values = values if isinstance(values, dict) else {}
    if ask is not None:
        return plugin_ask.write(node, values, ask, out, own, times) if node.get('ask') else 0
    out.mkdir(parents=True, exist_ok=True)
    given, originals, hidden = {}, [], host.unseen(node['inputs'], values)
    videos = [values.get(port['name']) for port in node['inputs'] if port['type'] == 'video']
    turning = _Turning(out, sum(len(value) if isinstance(value, list) else 1 for value in videos if value))
    for port in node['inputs']:
        name, kind = port['name'], port['type']
        value = values.get(name, port.get('default'))
        try:
            if isinstance(value, dict) and plugin_edit.painted(port) or kind in host.PICKS:
                given[name] = None      # below: it is chosen on a video that is made ready first
            elif isinstance(value, dict) and name == plugin_edit.edited(node.get('kind'), node['inputs']):       # a part of a video in the edit view
                originals.append(_media_in(value['part'], own))
                given[name] = _cut(_as_given(kind, originals[-1], out / '.given' / name, name, None, turning), value, out / '.given' / name / 'part', name)
            elif kind not in host.MEDIA_TYPES:
                given[name] = host._value(port, value)
            elif kind == 'file' and value is None and name in hidden:      # not asked for with what is chosen
                given[name] = None
            elif kind == 'file':
                given[name] = _media_in(value, own)
                if Path(given[name]).suffix.lower() not in port['accept']:
                    raise ValueError('file')
                originals.append(given[name])
            elif 'many' in port:
                if not isinstance(value, list):
                    raise ValueError('list')
                given[name] = []
                for index, item in enumerate(value):
                    originals.append(_media_in(item, own))
                    given[name].append(_as_given(kind, originals[-1], out / '.given' / name / str(index), name, index, turning))
            elif value is None and port.get('optional'):
                given[name] = None
            else:
                originals.append(_media_in(value, own))
                given[name] = _as_given('video' if plugin_edit.painted(port) else kind, originals[-1], out / '.given' / name, name, None, turning)
        except _Unfit as unfit:
            return _result(out, unfit.answer)
        except ValueError:
            return _result(out, dict(error='bad_value', port=name))
    for port in node['inputs']:      # after the loop: the picture a mask lies on may be named after it
        name = port['name']
        if port['type'] == 'range':
            try:
                given[name] = given[port['of']] and plugin_edit.span(port, values.get(name), given[port['of']])
            except Exception as error:   # noqa: BLE001 - never the plugin's
                return _result(out, _Unfit.of(error, port['of'], None).answer)
        elif plugin_edit.painted(port):
            try:
                if isinstance(values.get(name), dict):
                    given[name] = _selected(port, values, node['inputs'], given[port['of']], out / '.given' / name, video)
                elif given.get(name) is not None and given.get(port['of']) is not None:
                    given[name] = _linked(given[name], given[port['of']], out / '.given' / name / 'mask', name)
            except _Unfit as unfit:
                return _result(out, unfit.answer)
        elif port['type'] == 'mask' and given.get(name) is not None and given.get(port['of']) is not None:
            try:
                given[name] = _mask(given[name], given[port['of']], out / '.given' / name, name)
            except _Unfit as unfit:
                return _result(out, unfit.answer)
    stamps = {path: _stamp(path) for path in originals}
    os.environ['FREEVIDEO_PLUGIN_PROGRESS'] = str(out / 'progress.json')
    try:
        function = node['run']
        context = types.SimpleNamespace(out=out, progress=_progress_writer(out, turning.done()), **host.says(loaded.api.interface))
        if node.get('ask'):
            context.answer = answer
        if node.get('described'):
            context.described = plugin_ask.written(answer, node['described']) if wrote else None
        if node.get('again'):
            context.again = times
        if video is not None:
            from .plugin_video import Video
            known, names = getattr(video, 'prompts', None) or {}, [port['name'] for port in node['inputs'] if port['type'] == 'video' and isinstance(values.get(port['name']), str)]
            prompts = {given[name]: known[values[name]] for name in names if values[name] in known and given.get(name)}     # by the copy it reads
            context.video, context.on_card = Video(video, out, prompts), video.on_card
        result = function(given, context) if host.takes_context(function) else function(given)   # out: a Path
    except Exception as error:   # noqa: BLE001
        refused = error.answer() if isinstance(error, Refusal) and loaded.api.interface >= 2 else None
        if refused is not None and not any(_stamp(path) != stamp for path, stamp in stamps.items()):
            print(error, file=sys.stderr)      # into FreeVideo's log: that it did, not what it said
            return _result(out, refused)       # neither counted nor clearing the count
        if not_fetched(error):
            traceback.print_exception(error)
            return _result(out, not_fetched(error))
        asked = NOT_THE_PLUGINS.get(getattr(video_error(error), 'code', None))
        if asked:
            traceback.print_exception(error)
            return _result(out, dict(error=asked))
        if isinstance(error, Refusal):
            error = RuntimeError('the node changed a file it was given' if refused is not None else 'context.refuse needs its sentence in English')
        elif not again:      # first: a package the engine may have (cv2) can be one this plugin brings
            error = _packages(plugin_id, manifest, folder, error)
            if error is None:
                return run(plugin_id, node_name, values, out, again=True, own=own, video=video, answer=answer, times=times, wrote=wrote, look=look)
            if getattr(error, 'network', False) or getattr(error, 'lacks', None):
                return _offline(out, plugin_id, manifest, folder, error)
        traceback.print_exception(error)      # into FreeVideo's log (plugin_node_queue._tell)
        if host_problem(error):
            return _result(out, dict(error=memory_short(error) or ('no_space' if ran_out(error) else 'host_failed')))
        _count_failure(plugin_id, manifest['version'], error, folder)
        return _result(out, dict(error='plugin_failed'))
    if any(_stamp(path) != stamp for path, stamp in stamps.items()):
        changed = RuntimeError('the node changed a file it was given')
        _count_failure(plugin_id, manifest['version'], changed, folder)
        return _result(out, dict(error='plugin_failed'))
    try:
        outputs = _outputs(node, result, out, loaded.api.interface)
        if node.get('kind'):
            _same(node, given, outputs)
    except WrongEnding as error:
        print(error, file=sys.stderr)      # into FreeVideo's log, and to the assistant that tries it
        _count_failure(plugin_id, manifest['version'], error, folder)
        return _result(out, dict(error='bad_value', detail=str(error)))
    except ValueError as error:
        _count_failure(plugin_id, manifest['version'], error, folder)
        return _result(out, dict(error='bad_value'))
    _count_success(plugin_id)
    if look is not None and node.get('look'):
        from . import plugin_look
        plugin_look.write(node, values, given, outputs, out, look, answer, times)
    return _result(out, dict(outputs=outputs))


def main(argv=None):
    parser = argparse.ArgumentParser(prog='freevideo_engine.plugin_node_run')
    parser.add_argument('--plugin', required=True)
    parser.add_argument('--node', required=True)
    parser.add_argument('--inputs')
    parser.add_argument('--prepare', action='store_true')
    parser.add_argument('--ask', action='store_true')      # only the question of the node is made (plugin_ask)
    parser.add_argument('--out', required=True)
    parser.add_argument('--own', action='append', default=[])
    parser.add_argument('--video', action='store_true')      # the node borrows the video model: its standard input and output are the way to it
    args = parser.parse_args(argv)
    video = Remote(*take(), args.out) if args.video else None      # before a line of the plugin's
    ends_first()
    if args.prepare:
        return run(args.plugin, args.node, {}, args.out, prepare=True)
    try:
        values = json.loads(Path(args.inputs).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return _result(Path(args.out), dict(error='bad_value'))
    def beside(name):
        with contextlib.suppress(OSError, ValueError):
            return json.loads(Path(args.inputs).with_name(name).read_text(encoding='utf-8'))
    more = beside(plugin_ask.REPLY) or {}
    if args.ask:
        return run(args.plugin, args.node, values, args.out, own=args.own, ask=beside(PROMPTS) or {}, times=more.get('again', 0))
    if video is not None:
        video.prompts = beside(PROMPTS)
    return run(args.plugin, args.node, values, args.out, own=args.own, video=video, answer=plugin_ask.answers(more.get('answer'), plugin_ask.OWN), times=more.get('again', 0), wrote=more.get('own') is True,
               look=(beside(PROMPTS) or {}) if more.get('look') is True else None)


if __name__ == '__main__':
    sys.exit(main())
