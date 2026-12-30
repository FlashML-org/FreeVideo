"""A work back as a generate request, from what its file keeps: read only, nothing is made.

A FreeVideo video keeps the ComfyUI prompt it ran and the canvas workflow as two QuickTime keys in its moov box
(comfy_metadata.embed_comfy_metadata); a PNG keeps them as text chunks, as ComfyUI writes them; a work in the library
also keeps the canvas workflow beside the video (workflow.json). spec.from_comfy turns them into a request.

A dropped file is untrusted: it is read here, never by a media library, and only the boxes and chunks that can hold
the two keys are read, each within a limit. Anything malformed, truncated or over a limit reads as "nothing to
restore", never as an error of the reader.
"""
import json
import logging
import os
from pathlib import Path
import re
import struct
import time
import zlib

from . import request_paths
from .agent import spec_comfy
from .agent.spec import SpecError

KEYS = ('prompt', 'workflow', 'freevideo')       # the third: a download with its settings (film_settings.py)
MAX_MOOV = 64 * 1024 * 1024          # the moov box read into memory
MAX_VALUE = 32 * 1024 * 1024         # one key's value, also once decompressed
MAX_BOXES = 4096                     # boxes walked in one file
MAX_DEPTH = 8                        # boxes inside boxes
MAX_CHUNKS = 100000                  # PNG chunks walked
MAX_KEYS = 64                        # names in a QuickTime keys box (FreeVideo writes two)
# A key's JSON: values in it (objects, arrays and scalars) and the longest string. The largest seen in 6,409 real
# works and saves is 2,430 values and 10,522 characters; these are about 20 and 95 times that.
MAX_NODES = 50000
MAX_STRING = 1000000
CONTAINERS = {b'moov', b'udta', b'meta', b'trak', b'mdia', b'minf', b'stbl', b'edts', b'dinf'}
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
WORK = re.compile(r'^(\d{4}-\d{2}-\d{2})/([0-9a-f]{32})$')
NOTHING = ('This file has no FreeVideo settings that can be restored.', '这个文件中没有可以还原的 FreeVideo 设置。')
UNREADABLE = ('The settings in this file could not be read.', '无法读取这个文件中的设置。')


class Unreadable(ValueError):
    """The file is malformed, truncated or over a limit."""


def _box_header(stream, end):
    """(type, start of body, end of box) of the box at the stream's position, or None at the end."""
    start = stream.tell()
    if start + 8 > end:
        return None
    head = stream.read(8)
    if len(head) < 8:
        raise Unreadable('truncated box header')
    size, kind = struct.unpack('>I4s', head)
    body = start + 8
    if size == 1:
        large = stream.read(8)
        if len(large) < 8:
            raise Unreadable('truncated box size')
        size = struct.unpack('>Q', large)[0]
        body += 8
    elif size == 0:
        size = end - start
    if size < body - start or start + size > end:
        raise Unreadable('box size outside its parent')
    return kind, body, start + size


def _mdta_values(moov):
    """{key: value} of the QuickTime keys under moov (moov/meta or moov/udta/meta with handler mdta). ``moov`` is
    a memoryview: boxes are views of it, never copies."""
    found, walked = {}, [0]

    def count(number=1):
        walked[0] += number
        if walked[0] > MAX_BOXES:
            raise Unreadable('too many boxes')

    def walk(data, depth):
        if depth > MAX_DEPTH:
            raise Unreadable('boxes nested too deep')
        at, boxes = 0, []
        while at + 8 <= len(data):
            count()
            size, kind = struct.unpack_from('>I4s', data, at)
            head = 8
            if size == 1:
                if at + 16 > len(data):
                    raise Unreadable('truncated box size')
                size, head = struct.unpack_from('>Q', data, at + 8)[0], 16
            elif size == 0:
                size = len(data) - at
            if size < head or at + size > len(data):
                raise Unreadable('box size outside its parent')
            boxes.append((kind, data[at + head:at + size]))
            at += size
        return boxes

    def meta(body, depth):
        # A QuickTime meta box has no version field; an ISO one has four bytes of it first.
        for offset in (0, 4):
            try:
                boxes = walk(body[offset:], depth)
            except Unreadable:
                continue
            kinds = [kind for kind, _ in boxes]
            if b'keys' in kinds and b'ilst' in kinds:
                return boxes
        return []

    def keys_of(body):
        if len(body) < 8:
            raise Unreadable('short keys box')
        number = struct.unpack_from('>I', body, 4)[0]
        if number > MAX_KEYS:
            raise Unreadable('too many keys')
        count(number)
        names, at = [], 8
        for _ in range(number):
            if at + 8 > len(body):
                raise Unreadable('truncated keys box')
            size, space = struct.unpack_from('>I4s', body, at)
            if size < 8 or at + size > len(body):
                raise Unreadable('key size outside its box')
            names.append(bytes(body[at + 8:at + size]).decode('utf-8', 'replace') if space == b'mdta' else None)
            at += size
        return names

    def search(data, depth):
        for kind, body in walk(data, depth):
            if kind == b'meta':
                boxes = meta(body, depth + 1)
                handler = next((b for k, b in boxes if k == b'hdlr'), memoryview(b''))
                if len(handler) >= 12 and bytes(handler[8:12]) != b'mdta':
                    continue
                names = next((keys_of(b) for k, b in boxes if k == b'keys'), [])
                for kind_item, item in walk(next((b for k, b in boxes if k == b'ilst'), memoryview(b'')), depth + 2):
                    index = struct.unpack('>I', kind_item)[0] - 1
                    if not 0 <= index < len(names) or names[index] not in KEYS or names[index] in found:
                        continue
                    for kind_data, data_box in walk(item, depth + 3):
                        # data box: type indicator (1 = UTF-8), locale, then the value.
                        if kind_data == b'data' and len(data_box) >= 8 and bytes(data_box[:4]) == b'\x00\x00\x00\x01':
                            value = data_box[8:]
                            if len(value) > MAX_VALUE:
                                raise Unreadable('value over the limit')
                            found[names[index]] = str(value, 'utf-8', 'replace')  # decoded from the view, no copy
                            break
            elif kind == b'udta':
                search(body, depth + 1)

    search(moov, 0)
    return found


def mp4_tags(path):
    """{'prompt': text, 'workflow': text} an MP4 keeps (either may be absent). Raises Unreadable."""
    moov = _moov(path)
    return {} if moov is None else _mdta_values(memoryview(moov))


def _moov(path):
    """The moov box of an MP4 (what it holds and where, none of the pictures), or None. Raises Unreadable."""
    with open(path, 'rb') as stream:
        end = os.fstat(stream.fileno()).st_size
        boxes = 0
        while True:
            boxes += 1
            if boxes > MAX_BOXES:
                raise Unreadable('too many top-level boxes')
            header = _box_header(stream, end)
            if header is None:
                return None
            kind, body, stop = header
            if boxes == 1 and kind != b'ftyp':
                raise Unreadable('not an MP4 file')
            if kind == b'moov':
                if stop - body > MAX_MOOV:
                    raise Unreadable('moov over the limit')
                data = stream.read(stop - body)
                if len(data) < stop - body:
                    raise Unreadable('truncated moov')
                return data
            stream.seek(stop)


def _sizes(path):
    """The size of every packet of the MP4's streams, stream by stream (the moov box's stsz and stco counts are written anew by
    every program that copies a video, its packets are not): two files with the same list are copies of one video."""
    found, boxes = [], 0

    def walk(data, depth=0):
        nonlocal boxes
        if depth > MAX_DEPTH:
            raise Unreadable('boxes nested too deep')
        at = 0
        while at + 8 <= len(data):
            boxes += 1
            if boxes > MAX_BOXES:
                raise Unreadable('too many boxes')
            size, kind = struct.unpack_from('>I4s', data, at)
            if size < 8 or at + size > len(data):
                raise Unreadable('box size outside its parent')
            if kind == b'stsz':
                found.append(bytes(data[at + 12:at + size]))
            elif kind in CONTAINERS and kind not in (b'meta', b'udta'):
                walk(data[at + 8:at + size], depth + 1)
            at += size
    walk(memoryview(_moov(path) or b''))
    return found


# A copy without its settings (comfy_metadata.stripped_copy: every download and share) is this much smaller at most.
COPY_LESS = 4 * 1024 * 1024
COPY_MORE = 64 * 1024
COPY_SECONDS = 3.     # the longest the library is looked through for one file (thousands of videos on a slow drive)


def same_work(path, output_root):
    """The library's own video that the MP4 at `path` is a copy of ('YYYY-MM-DD/<id>'), or None. FreeVideo writes no prompt
    into a video that leaves it, so a download put back on the canvas is known by its pictures and sound: every packet the
    same. Only videos of nearly its size are opened, the nearest first, and of those only the box that lists the packets."""
    from .comfy_library import _saved_videos
    from .comfy_metadata import _media
    try:
        size, sizes = os.stat(path).st_size, _sizes(path)
    except (OSError, Unreadable):
        return None
    if not sizes:
        return None
    found = [row for row in _saved_videos(Path(output_root).resolve()) if -COPY_MORE <= row[2].st_size - size <= COPY_LESS]
    # Of two alike the newest: a video made twice is the last one made.
    until, own = time.monotonic() + COPY_SECONDS, None
    for identity, video, _ in sorted(found, key=lambda row: (abs(row[2].st_size - size), -row[2].st_mtime)):
        if time.monotonic() > until:
            return None
        try:
            if _sizes(video) == sizes:
                own = own or _media(path)       # read whole: once
                if _media(video) == own:
                    return identity
        except Exception:  # noqa: BLE001 - one that cannot be read is not it
            continue
    return None


def png_tags(path):
    """{'prompt': text, 'workflow': text} a PNG keeps as text chunks (tEXt, iTXt, zTXt). Raises Unreadable."""
    found = {}
    with open(path, 'rb') as stream:
        if stream.read(8) != PNG_SIGNATURE:
            raise Unreadable('not a PNG file')
        for _ in range(MAX_CHUNKS):
            head = stream.read(8)
            if len(head) < 8:
                raise Unreadable('truncated chunk')
            length, kind = struct.unpack('>I4s', head)
            if kind == b'IEND':
                return found
            if kind not in (b'tEXt', b'iTXt', b'zTXt'):
                stream.seek(length + 4, os.SEEK_CUR)
                continue
            if length > MAX_VALUE + 1024:
                raise Unreadable('text chunk over the limit')
            data = stream.read(length)
            stream.seek(4, os.SEEK_CUR)
            if len(data) < length:
                raise Unreadable('truncated chunk')
            name, _, rest = data.partition(b'\x00')
            key = name.decode('latin-1')
            if key not in KEYS or key in found:
                continue
            if kind == b'tEXt':
                found[key] = rest.decode('latin-1')
            elif kind == b'zTXt':
                found[key] = _inflate(rest[1:]).decode('latin-1')
            else:
                if len(rest) < 2:
                    raise Unreadable('short iTXt chunk')
                compressed, text = rest[0], rest[2:]
                # language tag and translated keyword, each ended by a zero byte
                parts = text.split(b'\x00', 2)
                if len(parts) < 3:
                    raise Unreadable('short iTXt chunk')
                found[key] = (_inflate(parts[2]) if compressed else parts[2]).decode('utf-8', 'replace')
        raise Unreadable('too many chunks')


def _inflate(data):
    inflater = zlib.decompressobj()
    try:
        value = inflater.decompress(data, MAX_VALUE + 1)
    except zlib.error as error:
        raise Unreadable('compressed text does not inflate') from error
    if len(value) > MAX_VALUE or inflater.unconsumed_tail:
        raise Unreadable('text over the limit once inflated')
    return value


def file_tags(path):
    """The keys of a dropped MP4 or PNG, by its first bytes (not its name). Raises Unreadable."""
    with open(path, 'rb') as stream:
        start = stream.read(12)
    if start[:8] == PNG_SIGNATURE:
        return png_tags(path), 'png'
    if start[4:8] == b'ftyp':
        return mp4_tags(path), 'mp4'
    raise Unreadable('neither an MP4 nor a PNG file')


def _json(text, *, limits=False):
    """The JSON object ``text`` holds, or None. With ``limits`` (a file's keys), a value with more values than
    MAX_NODES or a string longer than MAX_STRING raises Unreadable. The values are bounded before anything is parsed:
    JSON never holds more than one value more than it has brackets and commas."""
    if not isinstance(text, str):
        return None
    if limits and text.count('{') + text.count('[') + text.count(',') > MAX_NODES:
        raise Unreadable('too many values')
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, dict):
        return None
    if limits:
        stack = [value]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                if any(len(key) > MAX_STRING for key in item):
                    raise Unreadable('string over the limit')
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, str) and len(item) > MAX_STRING:
                raise Unreadable('string over the limit')
    return value


def _read_json(path):
    try:
        return _json(Path(path).read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError):
        return None


def _answer(state, words=None, **extra):
    value = dict(state=state, request=None, notes=[], missing=[], open_in_comfy=[], version=spec_comfy.FROM_COMFY_VERSION)
    if words:
        value['reason'] = dict(en=words[0], zh=words[1])
    value.update(extra)
    return value


def from_tags(tags, *, resolve=None, source='file'):
    """The answer for the keys a file keeps: ready (with the request), open_in_comfy, or unreadable."""
    try:
        prompt, workflow = _json(tags.get('prompt'), limits=True), _json(tags.get('workflow'), limits=True)
    except Unreadable as error:
        return _answer('unreadable', UNREADABLE, source=source, detail=str(error))
    if not prompt and not workflow:
        return from_settings(tags.get('freevideo'), source) or _answer('unreadable', NOTHING, source=source)
    graph = {key: value for key, value in (('prompt', prompt), ('workflow', workflow)) if value}
    try:
        try:
            read = spec_comfy.from_comfy(graph, resolve=resolve)
        except spec_comfy.OpenInComfy:
            raise
        except SpecError:
            # A prompt key that names no FreeVideo generator (another tool wrote it): the canvas workflow may still.
            if not (prompt and workflow):
                raise
            read = spec_comfy.from_comfy({'workflow': workflow}, resolve=resolve)
    except spec_comfy.OpenInComfy as error:
        return _answer('open_in_comfy', spec_comfy.OPEN_IN_COMFY, source=source, open_in_comfy=error.nodes)
    except SpecError as error:
        return _answer('unreadable', NOTHING, source=source, detail=str(error)[:500])
    return dict(_answer('ready', source=source), request=read['request'], notes=read['notes'], missing=read['missing'],
                repaired=read['repaired'], version=read['version'])


def from_settings(text, source='file'):
    """The answer for what a download with its settings says of itself (film_settings.settings_of), or None: anybody can
    write such a file, so only those fields are read, each within what a request may ask for. It names no file and no seed."""
    from .film_settings import MOST_LETTERS
    try:
        told = _json(text, limits=True) or {}
    except Unreadable:
        return None
    prompt, seconds, sides = told.get('prompt', ''), told.get('seconds'), (told.get('width'), told.get('height'))
    if not isinstance(prompt, str) or len(prompt) > MOST_LETTERS or type(seconds) not in (int, float) or not 0 < seconds < 86400:
        return None
    if not all(type(side) is int and 16 <= side <= 16384 for side in sides):
        return None
    # As a request may ask for it (agent/schema.py): a video made larger, or a very short one, by the nearest it takes.
    fit = min(1, 4096 / max(sides))
    width, height = (max(256, round(side * fit / 32) * 32) for side in sides)
    request = dict(kind='generate', prompt=prompt.strip(), width=width, height=height,
                   seconds=min(max(1.625, float(seconds)), spec_comfy.contract.MAX_SECONDS))
    if told.get('quality') in (*spec_comfy.QUALITY, FAST):
        request['quality'] = told['quality']
    return dict(_answer('ready', source=source), request=request, settings_only=True)


def _malformed(error, source):
    """The answer for a file whose content broke a reader: only the kind of failure is logged, nothing of the file."""
    logging.info('[FreeVideo] A file to restore could not be read (%s).', type(error).__name__)
    return _answer('unreadable', UNREADABLE, source=source, detail='malformed')


def inside(root, relative):
    """The real path of `relative` under `root`, or None when it leaves it (.., an absolute path, a link outward)."""
    if not request_paths.relative(relative):    # before resolve(), which asks the disk
        return None
    root = Path(root).resolve()
    path = (root / relative).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        return None
    return path


def input_resolver(input_root):
    """resolve(file) for from_comfy: a file in ComfyUI's input folder comes in as it is; one that is not there is
    missing (None)."""
    def resolve(file):
        path = inside(input_root, file) if isinstance(file, str) else None
        return {'file': file} if path is not None and path.is_file() else None
    return resolve


def restore_file(path, *, input_root=None):
    """The answer for a dropped file (an upload in the input folder). Never raises."""
    try:
        tags, kind = file_tags(path)
    except (Unreadable, OSError) as error:
        return _answer('unreadable', UNREADABLE, source='file', detail=str(error)[:200])
    except Exception as error:  # noqa: BLE001
        return _malformed(error, 'file')
    try:
        return from_tags(tags, resolve=input_resolver(input_root) if input_root else None, source=kind)
    except Exception as error:  # noqa: BLE001
        return _malformed(error, kind)


def _from_recipe(folder, *, resolve=None, output_root=None, deep=4):
    """The answer from the recipe beside a work (recipe.py): the request it was submitted with, or None without one."""
    value = _read_json(folder / 'recipe.json') if inside(folder, 'recipe.json') is not None else None
    asked = value.get('request') if isinstance(value, dict) else None
    if isinstance(asked, dict) and asked.get('kind') == 'refine' and output_root is not None and deep:
        # The second pass of a preview: what the preview was asked for, whole (itself one made larger, maybe).
        work = (asked.get('params') or {}).get('work')
        preview = inside(Path(output_root) / 'FreeVideo', work) if isinstance(work, str) and WORK.match(work) else None
        answer = _from_recipe(preview, resolve=resolve, output_root=output_root, deep=deep - 1) if preview is not None else None
        if answer is not None:
            answer['request'].pop('preview', None)
        return answer
    if not isinstance(asked, dict) or asked.get('kind') != 'video' or not isinstance(asked.get('params'), dict):
        return None
    params = asked['params']
    if not isinstance(params.get('prompt'), str) or not all(
            type(params.get(name)) in (int, float) for name in ('width', 'height', 'seconds', 'seed')):
        return None
    request = dict(kind='generate', **{name: params[name] for name in ('prompt', 'width', 'height', 'seconds', 'seed')})
    if params.get('quality') in (*spec_comfy.QUALITY, FAST):
        request['quality'] = params['quality']
    elif isinstance(params.get('sampling'), dict):
        request['sampling'] = params['sampling']
    else:
        return None
    request.update({name: params[name] for name in ('preview', 'first_frame_reference', 'loras', 'single', 'block_seconds') if params.get(name)})
    missing = []

    def used(item, role):
        there = False
        if isinstance(item, dict) and (item.get('edit') or item.get('frame', FRAME_TAKEN[role]) != FRAME_TAKEN[role]):
            there = True      # another moment of a video, or one cut to size: a card's link cannot say so, and would make with another picture
        elif isinstance(item, dict) and isinstance(item.get('library'), str) and WORK.match(item['library']) and output_root is not None:
            video = inside(Path(output_root) / 'FreeVideo', item['library'] + '/video.mp4')
            if video is not None and video.is_file():
                return item
        elif isinstance(item, dict) and isinstance(item.get('file'), str):
            if resolve is None or resolve(item['file']) is not None:
                return item
        # Given by its place on this computer or by another request, or gone since: listed, as for a video's own keys.
        missing.append(dict(file=(item.get('file') or item.get('name')) if isinstance(item, dict) else None, role=role, **(dict(there=True) if there else {})))
        return None
    media, given = {}, params.get('media') if isinstance(params.get('media'), dict) else {}
    for role in ('first', 'last'):
        if given.get(role) is not None and (item := used(given[role], role)):
            media[role] = item
    for role, name in (('middle', 'middle'), ('references', 'reference')):
        if rows := [item for row in given.get(role) or [] if (item := used(row, name))]:
            media[role] = rows
    if media:
        request['media'] = media
    notes = [dict(continue_from=params['continue_from'])] if params.get('continue_from') else []
    return dict(_answer('ready', source='library'), request=request, notes=notes, missing=missing)


# The frame a canvas link takes of a video, by its use (canvas_objects.request_of); a reference is the whole of it.
FRAME_TAKEN = dict(first='last', middle='last', last='first', reference=None)
FAST = 'fast'      # the fastest mode's own level (agent/schema.FAST): not a plan of steps


def restore_work(work, *, output_root, input_root=None):
    """The answer for a work of the library; never raises (see _restore_work)."""
    try:
        return _restore_work(work, output_root=output_root, input_root=input_root)
    except Exception as error:  # noqa: BLE001
        return _malformed(error, 'library')


def _preview_level(request, state):
    """The level a kept preview was made at, or None to leave the request as it was read. A preview's graph has no upscale
    factor (it has no second pass), so levels alike but for the factor read as the first of them (spec_comfy._quality); the
    run's own record names the level, taken only when the rest of its plan is what the graph says."""
    chosen = state.get('choice')
    level, read = chosen.get('level') if isinstance(chosen, dict) else None, request.get('quality')
    plans = spec_comfy.QUALITY
    if not (state.get('preview') is True and request.get('preview') and isinstance(level, str) and level != read
            and level in plans and read in plans):
        return None
    steps = [(plans[name], spec_comfy.sampling({'quality': name}, ours=True).get('step_cache')) for name in (level, read)]
    return level if steps[0] == steps[1] else None


def _restore_work(work, *, output_root, input_root=None):
    """The answer for a work of the library ('YYYY-MM-DD/<id>'): the video's own keys first (they hold the exact
    prompt), else the canvas workflow kept beside it. What kind of run it was is noted."""
    if not isinstance(work, str) or not WORK.match(work):
        return _answer('unreadable', NOTHING, source='library', detail='not a library work')
    folder = inside(Path(output_root) / 'FreeVideo', work)
    if folder is None or not folder.is_dir():
        return _answer('unreadable', NOTHING, source='library', detail='no such work')
    resolve = input_resolver(input_root) if input_root else None
    tags = {}
    video = folder / 'video.mp4'
    if video.is_file() and inside(folder, 'video.mp4') is not None:
        try:
            tags = mp4_tags(video)
        except (Unreadable, OSError):
            tags = {}
    if not _json(tags.get('prompt')) and not _json(tags.get('workflow')):
        from .comfy_metadata import saved_workflow
        workflow = saved_workflow(folder / 'workflow.json') if inside(folder, 'workflow.json') is not None else None
        tags = {'workflow': json.dumps(workflow)} if workflow else {}
    answer = from_tags(tags, resolve=resolve, source='library')
    if answer['state'] == 'unreadable':      # FreeVideo's own engine writes nothing into the video: the request is beside it
        answer = _from_recipe(folder, resolve=resolve, output_root=output_root) or answer
    state = _read_json(folder / 'comfy-request.json') if inside(folder, 'comfy-request.json') is not None else None
    run = {}
    if isinstance(state, dict):
        if state.get('preview') is True:
            run['preview'] = True
        if isinstance(state.get('command'), list) and '--upscale-from' in state['command']:
            run['upscale'] = True
        if isinstance(state.get('status'), str) and state['status'] != 'complete':
            run['status'] = state['status']
        if answer['state'] == 'ready' and (level := _preview_level(answer['request'], state)):
            answer['request'] = dict(answer['request'], **spec_comfy.said_as_made(level))
    if (folder / 'media.json').is_file() and inside(folder, 'media.json') is not None:
        run['media_kept'] = True
    if run and answer['state'] == 'ready':
        answer['notes'] = answer['notes'] + [dict(run=run)]
    return answer


def register(server=None, *, input_root=None, output_root=None):
    """POST /freevideo/restore {file: an upload's path in the input folder} or {work: a library work}: read only.
    The folders default to the host's input and output folders (host.py: ComfyUI's, or FreeVideo's own page
    service's), read on each request."""
    import asyncio
    from aiohttp import web
    from . import host
    if server is None:
        server = host.server()
    if server is None or getattr(server, '_freevideo_restore_registered', False):
        return
    server._freevideo_restore_registered = True

    def folders():
        if input_root is not None and output_root is not None:
            return input_root, output_root
        folder_paths = host.folders()
        return (input_root or folder_paths.get_input_directory(), output_root or folder_paths.get_output_directory())

    def reply(value, status=200):
        return web.json_response(value, status=status, headers={'Cache-Control': 'no-store'})

    # One file is read at a time (a reader holds up to a moov and a value in memory); the request body is read first,
    # outside it, so a slow sender holds nothing up.
    gate = asyncio.Semaphore(1)

    @server.routes.post('/freevideo/restore')
    async def restore(request):
        # It reads an upload: a page of this server only, as the editor's writes (another site's form or script is
        # refused, a signed-in device through the sign-in proxy is not).
        from .comfy_editor import _local_page
        if not _local_page(request):
            return reply({'error': 'Not allowed', 'code': 'forbidden'}, 403)
        try:
            return await answer_for(request)
        except Exception as error:  # noqa: BLE001 - only a fixed sentence goes back
            logging.info('[FreeVideo] A restore request failed (%s).', type(error).__name__)
            return reply({'error': 'The file could not be read.', 'code': 'unreadable'}, 422)

    async def answer_for(request):
        try:
            body = await request.json()
        except (ValueError, RecursionError):
            body = None
        if not isinstance(body, dict) or (('file' in body) == ('work' in body)):
            return reply({'error': 'Send file or work', 'code': 'invalid_request'}, 400)
        inputs, outputs = folders()
        if 'file' in body:
            path = inside(inputs, body['file'])
            if path is None or not path.is_file():
                return reply({'error': 'No such file in the input folder', 'code': 'not_found'}, 404)
            async with gate:
                answer = await asyncio.to_thread(restore_file, path, input_root=inputs)
        else:
            async with gate:
                answer = await asyncio.to_thread(restore_work, body['work'], output_root=outputs, input_root=inputs)
        return reply(answer)
