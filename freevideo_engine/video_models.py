"""The video models this program knows, a row each: what pages, the canvas, the queue and plugins ask before a video is made.

Nothing else asks which model it is: a model that differs says so in its row. What only one model has stays with that model.
`part`: the folder below <installation>/video-models that makes the video in a process of its own (video_part); None for the
model the engine runs itself. A row says what can be asked for now; False means it is not connected, not that the model cannot."""
import json
import logging
import math
import os
from pathlib import Path

from .geometry import LONGEST_SIDE, SHORTEST_FRAMES
from .input_error import InputError
from .media_request import MAX_REFERENCES

BUILT_IN = 'h3'
FAKE_ENV = 'FREEVIDEO_FAKE_VIDEO_MODEL'     # 1: one more model that draws a small moving picture, for tests and page work
FAKE_PROGRAM = Path(__file__).resolve().parents[1] / 'tests' / 'fake_video_model.py'       # in the source only, never in a release

# The MAGI-2 rewrite is in, and off until films show it no worse than the typed words: off, its words go as typed and no
# page offers to enhance them. The one switch.
MAGI2_ENHANCE = False


def _row(name, label, *, part, side, size, rates, seconds, steps, takes, does, state, references=None, words=None, reads_disk=False):
    """`rates`: for each frame rate the counts of frames a video has, step * n + plus, from `least` on; `tail`: the frames the model
    makes beyond them, which its process leaves out. `seconds`: the length a video has when none was chosen, `size`: how large it
    is then, in megapixels (of 1024 x 1024), and with `most` the largest there is: a larger one is made at that (`within`). `more`,
    {steps, most}: from so many steps on it is another. `words`: whose way of writing a description its rewriting keeps to, None while
    there is none. `reads_disk`: a video reads much of the model from the disk, again and again. `takes`: how many of each
    kind of media (0: none). `references`: of each kind of reference it takes, how many (`most`), and how long one and all of them
    may be; a kind that is not there is not taken. Of a video `sound`, False: its own sound is used only when that is asked for; None: it cannot be. Of a sound
    `from_voice`: it is used from its first word on (usable). `does`: what of the program's own ways to work it is connected to, and, for the pages, each media
    it takes and sound."""
    return dict(id=name, label=label, part=part, side=side, size=size, rates=rates, seconds=seconds, steps=steps, takes=takes, references=references or {}, state=state, words=words, reads_disk=reads_disk,
                does=dict({one: one in does for one in WAYS}, audio=True, enhance=words is not None and (words != 'magi2' or MAGI2_ENHANCE), **{one: count > 0 for one, count in takes.items()}))


WAYS = ('second_pass', 'extend', 'redraw', 'step_cache', 'fast', 'lora', 'preview', 'parts', 'swap')
ROWS = (
    _row(BUILT_IN, 'MiniMax H3', part=None, side=dict(multiple=32, min=256, max=LONGEST_SIDE), size=dict(usual=.98),
         rates=[dict(fps=24, step=17, plus=5, least=SHORTEST_FRAMES, tail=0)], seconds=dict(usual=10.), steps=dict(usual=8, least=2, most=None),
         takes=dict(first=1, last=1, middle=9, references=MAX_REFERENCES), references={kind: dict(most=MAX_REFERENCES) for kind in ('image', 'video', 'audio')}, does=WAYS, state=dict(channels=24, cell=16, redraw_cell=32), words='h3'),
    _row('magi-2', 'MAGI-2', part='magi-2', side=dict(multiple=16, min=16, max=LONGEST_SIDE), size=dict(usual=.4375, most=.4375),
         # 896x512: larger ones had patches of colour in the sea of a test film, and 1280x720 did not fit on a card with 6.5 GiB free
         rates=[dict(fps=12.5, step=4, plus=3, least=3, tail=2), dict(fps=25, step=4, plus=3, least=3, tail=3)], seconds=dict(usual=5.), steps=dict(usual=8, least=1, most=None),
         takes=dict(first=1, last=0, middle=0, references=MAX_REFERENCES),
         references=dict(image=dict(most=50), video=dict(most=10, least_seconds=2., most_seconds=30., all_seconds=60., sound=False),
                         audio=dict(most=10, least_seconds=2., most_seconds=30., all_seconds=60., from_voice=True)), does=(), state=None, words='magi2', reads_disk=True),
)
FAKE = dict(ROWS[1], id='fake', does=dict(ROWS[1]['does'], enhance=True), label='Test model', part='fake', reads_disk=False, size=dict(ROWS[1]['size'], more=dict(steps=16, most=.8789)), references=dict(ROWS[1]['references'], audio=ROWS[1]['references']['video']), rates=[dict(one, tail=0) for one in ROWS[1]['rates']])


def rows():
    return (*ROWS, FAKE) if os.environ.get(FAKE_ENV) == '1' and FAKE_PROGRAM.is_file() else ROWS


VOICE_FILE = 'silero-vad/model.onnx'       # hears where a voice begins (video_part.from_the_voice)


def hears(base, model):
    """The small model that hears voices, from the models folder `base`: with the video model's own files or with those for music. None: not here."""
    from .image_gen import image_pack
    from .long_paths import io_path
    from .speech import MODEL_FILE
    return next((path for path in (weights(base, model) / VOICE_FILE, image_pack.base(base) / MODEL_FILE) if io_path(path).is_file()), None)


def usable(root, model):
    """The row as it is on this computer. A model that repeats the start of a reference sound (`from_voice`) takes sounds only where it can be
    told where the voice in them begins, and offers a reference video's own sound (`sound`) only there."""
    if not (model['references'].get('audio') or {}).get('from_voice') or not installed(root, model) or hears(_models(root), model):
        return model
    return dict(model, references={kind: dict(limit, sound=None) if 'sound' in limit else limit for kind, limit in model['references'].items() if kind != 'audio'})


def find(name):
    """The row of this name ('' or None: the built-in model), or None."""
    return next((one for one in rows() if one['id'] == (name or BUILT_IN)), None)


def row(name):
    """The same, where a name that is not known is refused: another model never stands in."""
    one = find(name)
    if one is not None:
        return one
    raise InputError('video_model', 'This version of FreeVideo does not know the video model %s.' % json.dumps(str(name)[:80]))


def rate(model, fps=None):
    for one in model['rates']:
        if fps is None or one['fps'] == fps:
            return one
    raise InputError('fps', '%s makes %s frames per second.' % (model['label'], ' or '.join('%g' % one['fps'] for one in model['rates'])))


def frames_for(model, seconds, fps=None):
    """(frames, frames per second) of the video for a length: the first count there is at or above it."""
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds <= 0:
        raise InputError('seconds', 'Duration must be a positive number of seconds.')
    kind = rate(model, fps)
    count = max(math.ceil(seconds * kind['fps']), kind['least'])
    return count + (kind['plus'] - count) % kind['step'], kind['fps']


OVER = 1.06         # the sides are whole steps of the grid, so another shape of the largest size can be a little larger


def largest(model, steps=None):
    """The largest size of a video of so many steps in megapixels, None where there is no limit."""
    more = model['size'].get('more')
    return more['most'] if more and steps is not None and steps >= more['steps'] else model['size'].get('most')


def within(model, width, height, steps=None):
    """(width, height), or the same shape at the largest size the model has."""
    most, step, least = largest(model, steps), model['side']['multiple'], model['side']['min']
    if most is None or type(width) is not int or type(height) is not int or min(width, height) < least or width * height <= most * OVER * 1024 ** 2:
        return width, height
    scale = math.sqrt(most * 1024 ** 2 / (width * height))
    sides = [max(least, round(side * scale / step) * step) for side in (width, height)]
    while sides[0] * sides[1] > most * OVER * 1024 ** 2 and max(sides) > least:         # a very long shape, or one near the least side
        sides[sides.index(max(sides))] -= step
    return tuple(sides)


def sizes_of(model, presets, steps=None):
    """Those of the usual sizes in megapixels it has. Its largest goes under the name of the usual one next to it, as on the panel
    (size.ts sizesFor): 896x512 is its 0.5."""
    most = largest(model, steps)
    if most is None:
        return list(presets)
    near = min(presets, key=lambda one: abs(one - most))
    top = near if abs(near - most) <= .2 * near else most * OVER
    return [one for one in presets if one <= top] or [min(presets)]


def canvas(model, width, height, seconds, fps=None, steps=None):
    """What will be made for this size and length, in the shape geometry.geometry gives."""
    side = model['side']
    for name, value in (('width', width), ('height', height)):
        if type(value) is not int or value % side['multiple'] or value < side['min']:
            raise InputError(name, 'Width and height must be multiples of %d, at least %d pixels.' % (side['multiple'], side['min']))
        if value > side['max']:
            raise InputError(name, 'A video file holds at most %d pixels a side.' % side['max'])
    width, height = within(model, width, height, steps)
    frames, fps = frames_for(model, seconds, fps)
    return dict(width=width, height=height, fps=fps, requested_seconds=seconds, frames=frames, seconds=frames / fps)


def folder(root, model):
    return Path(root) / 'video-models' / model['part'] if model['part'] else None


def part(root, model):
    """What the model's folder says of itself (part.json: version, command, weights), or None where it is not installed."""
    if model['part'] is None:
        return None
    if model['id'] == FAKE['id']:
        return dict(version='1', command=['{python}', '-B', '-u', str(FAKE_PROGRAM)], weights=None)
    try:
        said = json.loads((folder(root, model) / 'part.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    command = said.get('command') if isinstance(said, dict) else None
    if not isinstance(command, list) or not command or not all(isinstance(word, str) and word for word in command):
        return None
    if any(word.startswith('program-') and not (folder(root, model) / word).exists() for word in command):
        return None         # its program was deleted: it is set up again
    return dict(version=str(said.get('version') or ''), command=command, weights=said.get('weights'), files=said.get('files'))


def installed(root, model):
    """Whether a video can be made with it here. The built-in one is installed with the engine, unless only pictures were chosen."""
    if model['part'] is not None:
        said = part(root, model)
        return said is not None and _files_there(root, model, said.get('files'))
    from .base_model import none_installed
    try:
        return not none_installed(json.loads((Path(root) / 'machine.json').read_text(encoding='utf-8')))
    except (OSError, ValueError):
        return False


def _files_there(root, model, files):
    """Whether the files the model was set up with, [name, bytes] each, are in the models folder as it is now: one that was deleted, or left
    in an earlier folder, is offered for download again. Their content is not read here."""
    if not files:
        return True
    from .long_paths import io_path
    here = weights(_models(root), model)
    try:
        return all(io_path(here / name).stat().st_size == size for name, size in files)
    except OSError:
        return False


def _models(root):
    from .comfy_bridge import engine_model_root
    return engine_model_root(environ=dict(os.environ, FREEVIDEO_HOME=str(root)))


def weights(base, model):
    """Where the model's downloaded files are: in the models folder a person chose, like every other large file."""
    return Path(base) / 'video-model-files' / model['part']


def chosen(root):
    """The model of the level that is set (levels), while it is installed."""
    from . import levels
    name = getattr(levels, 'video_model', lambda root: BUILT_IN)(root)
    model = find(name)
    return model['id'] if model is not None and installed(root, model) else BUILT_IN


def levels_of(root, model):
    """The quality levels this model has now, [{id, steps}] in the order they are shown: from where the levels are kept (levels), with
    what a person changed there. A level that is not in it is not offered."""
    from . import levels
    try:
        return list(getattr(levels, 'video_levels', lambda root, name: ())(root, model['id']))
    except Exception:       # noqa: BLE001 - the models can be chosen all the same, each video is then made as it usually is
        logging.warning('[FreeVideo] The quality levels of a video model could not be read.', exc_info=True)
        return []


STATES = dict(ready='ready', absent='missing', queued='downloading', downloading='downloading', paused='paused', checking='verifying', failed='failed',
              unsupported='unsupported')


def listed(root, table=()):
    """What the pages read: the rows, and of each model whether it is here and how far its download is. `table`: the rows of the
    model queue (model_store), where a model of its own has one under its id."""
    queue, found = {one['id']: one for one in table}, []
    for model in rows():
        row, here = queue.get(model['id']) or {}, installed(root, model)
        size, done = row.get('bytes', 0), row.get('done', 0)
        found.append(dict({key: value for key, value in usable(root, model).items() if key != 'part'}, built_in=model['part'] is None, installed=here,
                          state='ready' if here else STATES.get(row.get('state'), 'missing'), bytes=size, have_bytes=row.get('have_bytes', 0),
                          fraction=1. if here else min(1., done / row['total']) if row.get('total') else 0., reason=None if here else row.get('reason'),
                          can=row.get('can', []), levels=levels_of(root, model), **({'short': row['short']} if 'short' in row and not here else {})))
    return dict(chosen=chosen(root), models=found)


def add_routes(routes, root):
    """GET /freevideo/video-models: the rows and the chosen one. POST …/install, …/pause {id}: its download, the same as
    model_routes' actions on the row of that id."""
    import asyncio
    from aiohttp import web
    from . import model_routes, model_store
    headers = {'Cache-Control': 'no-store'}

    def now():
        store, base = model_routes.build(engine_root=root())
        table = store.table()['models']
        model_routes.keep_running(store, base, table)
        return listed(root(), table)

    @routes.get('/freevideo/video-models')
    async def models(request):
        return web.json_response(await asyncio.to_thread(now), headers=headers)

    def action(name):
        async def answer(request):
            try:
                body = await request.json()
                if not isinstance(body, dict) or set(body) != {'id'} or row(body['id'])['part'] is None:
                    raise ValueError('Invalid request')
                await asyncio.to_thread(lambda: model_routes.act(*model_routes.build(engine_root=root()), body['id'], name))
            except model_store.ModelError as error:
                return web.json_response(dict(error=error.reason), status=409, headers=headers)
            except ValueError as error:
                return web.json_response(dict(error=str(error)), status=400, headers=headers)
            return web.json_response(await asyncio.to_thread(now), headers=headers)
        return answer
    for name in ('install', 'pause'):
        routes.post('/freevideo/video-models/' + name)(action(name))
