"""The video models this program knows, a row each, made from their sheets (model_sheets/<id>.json): what pages, the canvas, the queue and plugins ask before a video is made.

Nothing else asks which model it is: a model that differs says so in its row. What only one model has stays with that model.
`part`: the folder below <installation>/video-models that makes the video in a process of its own (video_part); None for the
model the engine runs itself. A row says what can be asked for now; False means it is not connected, not that the model cannot."""
import json
import logging
import math
import os
from pathlib import Path
import threading
import time

from . import model_sheet
from .geometry import LONGEST_SIDE, SHORTEST_FRAMES
from .input_error import InputError
from .media_request import MAX_REFERENCES

BUILT_IN = 'h3'
FAKE_ENV = 'FREEVIDEO_FAKE_VIDEO_MODEL'     # 1: one more model that draws a small moving picture, for tests and page work
FAKE_PROGRAM = Path(__file__).resolve().parents[1] / 'tests' / 'fake_video_model.py'       # in the source only, never in a release

# The MAGI-2 rewrite is in, and off until films show it no worse than the typed words: off, its words go as typed and no
# page offers to enhance them. The one switch.
MAGI2_ENHANCE = False


def _row(name, label, *, part, side, size, rates, seconds, steps, takes, does, state, references=None, words=None, reads_disk=False, card_bytes=None):
    """`rates`: for each frame rate the counts of frames a video has, step * n + plus, from `least` on; `tail`: the frames the model
    makes beyond them, which its process leaves out. `seconds`: the length a video has when none was chosen, `size`: how large it
    is then, in megapixels (of 1024 x 1024), and with `most` the largest there is: a larger one is made at that (`within`). `more`,
    {steps, most}: from so many steps on it is another. `words`: whose way of writing a description its rewriting keeps to, None while
    there is none. `reads_disk`: a video reads much of the model from the disk, again and again. `card_bytes`: what of the card its process
    takes at the least, which one that stopped for want of it waits for; None: it takes nothing of it. `takes`: how many of each
    kind of media (0: none). `references`: of each kind of reference it takes, how many (`most`), and how long one and all of them
    may be; a kind that is not there is not taken. Of a video `sound`, False: its own sound is used only when that is asked for; None: it cannot be. Of a sound
    `from_voice`: it is used from its first word on (usable). `does`: what of the program's own ways to work it is connected to, and, for the pages, each media
    it takes and sound."""
    return dict(id=name, label=label, part=part, side=side, size=size, rates=rates, seconds=seconds, steps=steps, takes=takes, references=references or {}, state=state, words=words, reads_disk=reads_disk, card_bytes=card_bytes,
                does=dict({one: one in does for one in WAYS}, audio=True, enhance=words is not None and (words != 'magi2' or MAGI2_ENHANCE), **{one: count > 0 for one, count in takes.items()}))


WAYS = model_sheet.WAYS['video']


def described(sheet):
    """The row of a video model as its sheet has it."""
    does, needs = sheet['does'], sheet['needs']
    row = _row(sheet['id'], sheet['label'], part=sheet['program'], side=does['side'], size=does['size'], rates=does['rates'], seconds=does['seconds'],
               steps=sheet['sampling']['steps'], takes=does['takes'], references=does.get('references'), does=does['ways'], state=does.get('state'), words=sheet['words'],
               reads_disk=needs.get('reads_disk', False), card_bytes=needs.get('card_bytes'))
    row['does']['audio'] = sheet['sound']
    return row


# The built-in one first: where its sheet cannot be read nothing can be made, and the error says which file it is. Another is left out alone.
SHEETS = {BUILT_IN: model_sheet.find(BUILT_IN), **model_sheet.offered(program=True)}
ROWS = tuple(described(sheet) for sheet in SHEETS.values())
_OTHER = next((one for one in ROWS if one['part']), ROWS[0])
FAKE = dict(_OTHER, id='fake', card_bytes=None, does=dict(_OTHER['does'], enhance=True), label='Test model', part='fake', reads_disk=False, size=dict(_OTHER['size'], more=dict(steps=16, most=.8789)), references=dict(_OTHER['references'], audio=_OTHER['references']['video']), rates=[dict(one, tail=0) for one in _OTHER['rates']])


def rows():
    return (*ROWS, FAKE) if os.environ.get(FAKE_ENV) == '1' and FAKE_PROGRAM.is_file() else ROWS


def first_read(root, model):
    """GB of 10**9 bytes that the first step of a process just started reads from the disk with the weights installed here, or None where that is not
    known (a later step reads this less what it kept in memory): the page shows how far a long first step is."""
    known = SHEETS[model['id']]['needs'].get('first_read') if model['id'] in SHEETS else None
    return known['gb'] if known and (part(root, model) or {}).get('weights') == known['weights'] else None


VOICE_FILE = 'silero-vad/model.onnx'       # hears where a voice begins (video_part.from_the_voice)


def hears(root, model, base=None):
    """The small model that hears voices: with the video model's own files or with those for music, in the models folder (`base`). None: not here."""
    from .image_gen import image_pack
    from .long_paths import io_path
    from .speech import MODEL_FILE
    return next((path for path in (files(root, model, base) / VOICE_FILE, image_pack.base(base or _models(root)) / MODEL_FILE) if io_path(path).is_file()), None)


def usable(root, model):
    """The row as it is on this computer. A model that repeats the start of a reference sound (`from_voice`) takes sounds only where it can be
    told where the voice in them begins, and offers a reference video's own sound (`sound`) only there."""
    if not (model['references'].get('audio') or {}).get('from_voice') or not installed(root, model) or hears(root, model):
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
    return dict(version=str(said.get('version') or ''), command=command, weights=said.get('weights'), files=said.get('files'),
                **{key: said[key] for key, kind in (('before', dict), ('refused', str)) if isinstance(said.get(key), kind)})        # video_part_setup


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


def _files_there(root, model, named):
    """Whether the files the model was set up with, [name, bytes] each, are in the models folder as it is now: one that was deleted, or left
    in an earlier folder, is offered for download again. Their content is not read here. The archive of the program is not looked for once
    it is unpacked (part): a video is made without it, also while a newer one is being fetched in its place."""
    if not named:
        return True
    from .long_paths import io_path

    def there(here, name, size):
        try:
            return io_path(here / name).stat().st_size == size
        except OSError:
            return False
    try:
        here = files(root, model)
    except OSError:
        return False
    gone = [name for name, size in named if not there(here, name, size)]
    if len(gone) != 1:
        return not gone
    from .video_part_pack import catalogue
    return gone[0] == (catalogue(model['part']) or {}).get('program') and len(named) > 1


def only_built_in(root):
    """Whether this computer makes videos with the engine's own model alone: the others have no program for a Mac."""
    try:
        return json.loads((Path(root) / 'machine.json').read_text(encoding='utf-8')).get('device_backend') == 'mps'
    except (OSError, ValueError, AttributeError):
        return False


def _models(root):
    from .comfy_bridge import engine_model_root
    return engine_model_root(environ=dict(os.environ, FREEVIDEO_HOME=str(root)))


def weights(base, model):
    """Where the model's files are in the models folder a person chose, like every other large file."""
    from . import part_places
    return part_places.inside(None, model['part'], base)


def files(root, model, base=None):
    """Where they are now: there, or on the disk a person chose for this model (part_places)."""
    from . import part_places
    return part_places.folder(root, model['part'], base or _models(root))


def away(root, model):
    """{path, name, missing} of the disk the model's files are on while it is not connected, else None."""
    from . import part_places
    try:
        return part_places.away(root, model['part'])
    except OSError:
        return None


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


LIVE = ('queued', 'downloading', 'checking')        # model_store.LIVE


def _place(root, model):
    """The folder a model that is downloaded apart is, or would be, installed in, as a person writes it; '' for any other."""
    if model['part'] is None:
        return ''
    from . import part_places
    from .long_paths import plain
    try:
        return plain(part_places.at(root, model['part'], _models(root)))
    except (OSError, ValueError, ImportError):
        return ''
STATES = dict(ready='ready', absent='missing', queued='downloading', downloading='downloading', paused='paused', checking='verifying', failed='failed',
              unsupported='unsupported')


def listed(root, table=()):
    """What the pages read: the rows, and of each model whether it is here and how far its download is. `table`: the rows of the
    model queue (model_store), where a model of its own has one under its id."""
    queue, found = {one['id']: one for one in table}, []
    for model in rows():
        row, here = queue.get(model['id']) or {}, installed(root, model)
        size, done = row.get('bytes', 0), row.get('done', 0)
        if row.get('away') and not row['away']['missing'] and row.get('state') not in LIVE:
            row = dict(row, state='failed', reason='disk_away')         # not missing: it is there again with its disk
        found.append(dict({key: value for key, value in usable(root, model).items() if key != 'part'}, built_in=model['part'] is None, installed=here,
                          state='ready' if here else STATES.get(row.get('state'), 'missing'), bytes=size, have_bytes=row.get('have_bytes', 0),
                          fraction=1. if here else min(1., done / row['total']) if row.get('total') else 0., reason=None if here else row.get('reason'),
                          can=row.get('can', []), levels=levels_of(root, model), **({'short': row['short']} if 'short' in row and not here else {}),
                          **{key: row[key] for key in ('away', 'moving', 'left') if row.get(key)},
                          **({'place': place} if (place := _place(root, model)) else {})))
    return dict(chosen=chosen(root), models=found)


def install_at(store, base, pack, path):
    """This model is installed in a folder ('': the models folder; the one it has: as it is), and what there is of it goes there
    (part_places.choose): its download brings it."""
    from . import model_routes
    from .model_store import ModelError
    said = pack.place_for(path)
    if said['problem'] or said['short']:
        raise ModelError(said['problem'] or 'disk_space')
    pack.place(path)
    model_routes.again(store, base, pack.kind)


PRESSED = ('install', 'pause', 'stay', 'tidy')


def press(store, base, pack, action):
    """What a person asks of a model that is downloaded apart, on a page or in the launcher. `install`: begun, or gone on with, also bringing
    it to another place; `stay`: it is not brought there after all; `tidy`: what could not be deleted where it was before is tried again."""
    from . import model_routes
    row = next(row for row in store.table([pack.kind])['models'] if row['id'] == pack.kind)
    if action == 'tidy':
        pack.tidy()
    elif action == 'stay':
        pack.stay()
        if row['state'] in LIVE and not pack.rows()[0]['ready']:
            model_routes.act(store, base, pack.kind, 'pause')           # it stays as far as it is, where it is
    elif action == 'install' and row.get('moving'):
        model_routes.again(store, base, pack.kind)
    else:
        model_routes.act(store, base, pack.kind, action)


_tidied = {}


def tidy(store, every=60.):
    """Files of a model that were left in another place while something held them are deleted when nothing does (video_part_pack.tidy)."""
    from . import part_places
    for pack in store.providers.values():
        if not pack.video_model or time.monotonic() - _tidied.get(pack.kind, -every) < every:
            continue
        _tidied[pack.kind] = time.monotonic()
        try:
            if part_places.of(pack.root, pack.part)['left']:
                threading.Thread(target=pack.tidy, name='freevideo-model-left', daemon=True).start()
        except OSError:
            pass


def add_routes(routes, root):
    """GET /freevideo/video-models: the rows and the chosen one. POST …/install, …/pause {id}: its download, the same as
    model_routes' actions on the row of that id. The rest only for this computer, as another device is not told where anything is:
    GET …/place?id=&path=: where its files are or would go, and whether they fit (PartPack.place_for);
    GET …/folders?path=: the folders a person can choose one from (folder_list);
    POST …/place {id, path}: it is installed there, and what is here of it goes there; …/stay {id}: it does not after all;
    POST …/tidy {id}: what could not be deleted where it was is tried again."""
    import asyncio
    from aiohttp import web
    from . import device_rights, model_routes, model_store
    headers = {'Cache-Control': 'no-store'}

    def asks_here(request):
        # The page's own header, which another site cannot send: reading a folder named in an address is enough to reach a network place.
        return device_rights.may_change(request) and request.headers.get('X-FreeVideo-Canvas') == '1'

    def now():
        store, base = model_routes.build(engine_root=root())
        table = store.table()['models']
        model_routes.keep_running(store, base, table)
        tidy(store)
        return listed(root(), table)

    @routes.get('/freevideo/video-models')
    async def models(request):
        return web.json_response(seen(await asyncio.to_thread(now), request), headers=headers)

    def seen(said, request):
        """As the one who asks may have it: what the disks are called is not for another device, which changes nothing of it either."""
        if device_rights.may_change(request):
            return said
        return dict(said, models=[dict({key: value for key, value in row.items() if key != 'place'}, **{key: dict(row[key], name='', **({'path': ''} if key == 'away' else {})) for key in ('away', 'moving') if key in row})
                                  for row in said['models']])

    def pack(store, identity):
        found = store.providers.get(identity)
        if found is None or not found.video_model:
            raise ValueError('Invalid request')
        return found

    def asked(identity, path, go=False):
        store, base = model_routes.build(engine_root=root())
        if path and not os.path.isabs(path):
            if go:
                raise ValueError('Invalid folder')
            return dict(path=path, problem='relative', short=0, here=False)
        if go:
            return install_at(store, base, pack(store, identity), path)
        from .long_paths import plain
        said = pack(store, identity).place_for(path)
        return dict(said, path=plain(said['path']))

    @routes.get('/freevideo/video-models/place')
    async def place(request):
        if not asks_here(request):
            return device_rights.refused()
        try:
            return web.json_response(await asyncio.to_thread(asked, request.query.get('id', ''), request.query.get('path')), headers=headers)
        except (ValueError, OSError) as error:
            return web.json_response(dict(error=str(error) if isinstance(error, ValueError) else 'folder'), status=400, headers=headers)

    @routes.get('/freevideo/video-models/folders')
    async def folders(request):
        if not asks_here(request):
            return device_rights.refused()
        from . import folder_list
        try:
            return web.json_response(await asyncio.to_thread(folder_list.look, request.query.get('path', '')), headers=headers)
        except (ValueError, OSError):
            return web.json_response(dict(error='folder'), status=400, headers=headers)

    @routes.post('/freevideo/video-models/place')
    async def put(request):
        if not asks_here(request):
            return device_rights.refused()
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {'id', 'path'} or not all(isinstance(value, str) for value in body.values()):
                raise ValueError('Invalid request')
            await asyncio.to_thread(asked, body['id'], body['path'], True)
        except ValueError as error:
            return web.json_response(dict(error=str(error)), status=400, headers=headers)
        except (model_store.ModelError, OSError) as error:
            logging.warning('[FreeVideo] A video model could not be given a folder (%s)', getattr(error, 'reason', None) or type(error).__name__)
            return web.json_response(dict(error=getattr(error, 'reason', None) or 'read-only'), status=409, headers=headers)
        return web.json_response(await asyncio.to_thread(now), headers=headers)

    def action(name):
        async def answer(request):
            if name in ('stay', 'tidy') and not device_rights.may_change(request):
                return device_rights.refused()
            try:
                body = await request.json()
                if not isinstance(body, dict) or set(body) != {'id'} or row(body['id'])['part'] is None:
                    raise ValueError('Invalid request')

                def go():
                    store, base = model_routes.build(engine_root=root())
                    press(store, base, pack(store, body['id']), name)
                await asyncio.to_thread(go)
            except model_store.ModelError as error:
                return web.json_response(dict(error=error.reason), status=409, headers=headers)
            except ValueError as error:
                return web.json_response(dict(error=str(error)), status=400, headers=headers)
            return web.json_response(seen(await asyncio.to_thread(now), request), headers=headers)
        return answer
    for name in PRESSED:
        routes.post('/freevideo/video-models/' + name)(action(name))
