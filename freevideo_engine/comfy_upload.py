"""Stream browser media to ComfyUI input without buffering a clip in RAM."""
import asyncio
import collections
import errno
import json
import logging
import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import uuid

from . import canvas_origin
from .comfy_assets import media_kind
from .disk_space import Received

CHUNK_BYTES = 256 * 1024
# The folder a page names for a file it is about to send (receive's `into`): random, so a canvas can name the file while
# it is still on its way.
INTO = re.compile(r'[0-9a-f]{32}')
# Those being received now, with how many times (one cut off may still be read while it is sent again).
receiving = collections.Counter()


class UploadError(ValueError):
    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


def _same(path, size, digest, hasher):
    """Whether the file there already holds the bytes just received."""
    if path.stat().st_size != size:
        return False
    with path.open('rb') as kept:
        while chunk := kept.read(1 << 20):
            hasher.update(chunk)
    return hasher.hexdigest() == digest


async def receive(reader, input_directory, *, store_root=None, into=None, accept=None, check=None):
    """One file into the input folder. `into`: the folder its page named for it, which the file gets as its own; sent
    again after an answer that was lost, it is the file already there. A picture, video or sound, or with `accept` one
    of these extensions. `check(path)` may raise on what it holds, before it is kept."""
    if into is not None and not INTO.fullmatch(into):
        raise UploadError('Invalid upload folder', 'invalid')
    part = await reader.next()
    if part is None or part.name != 'file' or not part.filename:
        raise UploadError('Choose a media file', 'unsupported')
    name = PureWindowsPath(part.filename).name
    # Only the ending names anything on this disk, so a colon is no matter (a Mac writes a "/" in a file's name so).
    if not name or name in ('.', '..') or any(c in name for c in ('/', '\\', '\x00')):
        raise UploadError('Invalid media filename', 'invalid')
    if accept is None:
        try:
            media_kind(name)
        except ValueError as error:
            raise UploadError(str(error), 'unsupported') from error
    elif PurePosixPath(name).suffix.lower() not in accept:
        raise UploadError('Choose a file of the kind asked for', 'unsupported')
    from . import private_store
    base = Path(input_directory).resolve()
    # One copy per content: the folder is a keyed hash of the bytes and the file has a plain name, so neither
    # says what the user called it. The page keeps that name with the item that uses the file.
    suffix = PurePosixPath(name).suffix.lower()
    staging = base / 'freevideo' / uuid.uuid4().hex
    staging.resolve().relative_to(base)
    staging.mkdir(parents=True, exist_ok=False)
    # An upload that fails or is interrupted leaves nothing behind.
    try:
        temporary = staging / ('media' + suffix + '.partial')
        digest = private_store.hasher('upload' + suffix, root=store_root)
        size, room = 0, Received(staging)
        with temporary.open('xb') as output:
            while True:
                chunk = await part.read_chunk(size=CHUNK_BYTES)
                if not chunk:
                    break
                size += len(chunk)
                room.add(len(chunk))
                output.write(chunk)
                digest.update(chunk)
        if size == 0:
            raise UploadError('Media file is empty', 'empty')
        if await reader.next() is not None:
            raise UploadError('Upload one media file at a time', 'multiple')
        if check is not None:
            # Under its kind's own name: what opens it may go by the extension.
            temporary = temporary.rename(staging / ('media' + suffix))
            await asyncio.to_thread(check, temporary)
        folder = base / 'freevideo' / (into or digest.hexdigest()[:32])
        destination = folder / ('media' + suffix)
        from .file_ops import publish
        checked = into is None
        while True:
            if not checked and os.path.lexists(folder):
                # Read outside the lock: a clip may be many GB.
                if not (private_store.check(base, destination.relative_to(base).as_posix())[0] and await asyncio.to_thread(
                        _same, destination, size, digest.hexdigest(), private_store.hasher('upload' + suffix, root=store_root))):
                    raise UploadError('That upload folder is taken', 'taken')
                checked = True
            with private_store.LOCK:
                if not checked and os.path.lexists(folder):
                    continue  # it came while this one waited for the lock: compared first
                existing, _ = private_store.check(base, destination.relative_to(base).as_posix())
                if existing is not None and existing[1].st_size == size:
                    # The same bytes are already here: keep that one copy, newly used.
                    os.utime(destination)
                else:
                    if os.path.lexists(destination) or (os.path.lexists(folder) and not folder.is_dir()):
                        # Something FreeVideo would not reuse holds that name: this upload gets a folder of its own.
                        if into:
                            raise UploadError('That upload folder is taken', 'taken')
                        folder = base / 'freevideo' / uuid.uuid4().hex
                        destination = folder / ('media' + suffix)
                    folder.mkdir(exist_ok=True)
                    try:
                        publish(temporary, destination)
                    except BaseException:
                        try:
                            folder.rmdir()
                        except OSError:
                            pass
                        raise
                private_store.uploaded(private_store.classify(destination.relative_to(base).as_posix()))
                break
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    result = {'file': destination.relative_to(base).as_posix(), 'bytes': size, 'name': name}
    if accept is None and media_kind(name) == 'video':
        # Whether the clip has a sound track; the Replace person option is greyed out without one.
        try:
            from .guide_audio import has_audio
            result['audio'] = await asyncio.to_thread(has_audio, destination)
        except Exception:
            pass
    return result


def failure_body(error):
    """The JSON body and status for a failed upload. An OS error's raw text can hold the user's path, so the page gets a reason it can act on."""
    if isinstance(error, OSError):
        from .disk_space import ran_out
        code = 'disk_full' if ran_out(error) else 'not_writable' if isinstance(error, PermissionError) or error.errno in (errno.EACCES, errno.EROFS) else 'failed'
        logging.getLogger(__name__).warning('Media upload failed (%s, %s).', type(error).__name__, code, exc_info=error if code == 'failed' else None)
        return {'error': 'Upload failed', 'code': code}, 507 if code == 'disk_full' else 400
    return {'error': str(error), 'code': getattr(error, 'code', 'failed')}, 400


# The model files ComfyUI lists in a model folder (folder_paths.supported_pt_extensions, which custom nodes may extend: the
# host's own list counts when it has one). Settings lists the LoRA folder's .safetensors files, the only kind FreeVideo
# reads, and counts the other model files as files it does not read.
MODEL_FILES = frozenset(('.ckpt', '.pt', '.pt2', '.bin', '.pth', '.safetensors', '.pkl', '.sft'))


def lora_files(folders):
    """{files: the .safetensors files in the LoRA folders, sorted, by the names the create panel and /freevideo/lora/check
    use (as the host's folders name them, relative to the folder: on Windows ComfyUI's have backslashes); other: how many
    other model files are there}. In place of ComfyUI's /models/loras, which FreeVideo's own page service does not have."""
    kinds = {str(kind).lower() for kind in getattr(folders, 'supported_pt_extensions', None) or MODEL_FILES}
    names = [name for name in folders.get_filename_list('loras') if isinstance(name, str)]
    files = sorted({name for name in names if name.lower().endswith('.safetensors')})
    other = sum(1 for name in set(names) if not name.lower().endswith('.safetensors')
                and os.path.splitext(name)[1].lower() in kinds)
    return dict(files=files, other=other)


def register():
    from aiohttp import web
    from . import host
    folder_paths = host.folders()
    server = host.server()
    if server is None or getattr(server, '_freevideo_upload_registered', False):
        return

    def moving(into, more, tell=True):
        if into is None or not INTO.fullmatch(into):
            return
        receiving[into] += more
        if receiving[into] <= 0:
            del receiving[into]
        # listener(folder), on this loop: the canvases that name a file whose sending began, or ended without the file.
        for heard in getattr(server, '_freevideo_upload_moving', ()) if tell else ():
            heard(into)

    @server.routes.post('/freevideo/media/upload')
    async def upload(request):
        into, came = request.query.get('into'), False
        moving(into, 1)
        try:
            result = await receive(await request.multipart(), folder_paths.get_input_directory(), into=into)
            came = True
        except (OSError, ValueError) as error:
            body, status = failure_body(error)
            return web.json_response(body, status=status)
        finally:
            moving(into, -1, tell=not came)
        if into is not None:
            # listener(relative path), on this loop: the canvases that named the file while it was on its way.
            for heard in getattr(server, '_freevideo_upload_arrived', ()):
                heard(result['file'])
        return web.json_response(result)

    from .lora_triggers import get_trigger, set_trigger

    @server.routes.get('/freevideo/lora/triggers')
    async def lora_triggers(request):
        try:
            result = await asyncio.to_thread(get_trigger, request.query.get('name'), folders=folder_paths)
        except (OSError, ValueError) as error:
            return web.json_response({'error': str(error)}, status=400)
        return web.json_response(result, headers={'Cache-Control': 'no-store'})

    @server.routes.post('/freevideo/lora/triggers')
    async def save_lora_triggers(request):
        try:
            value = await request.json()
            if not isinstance(value, dict):
                raise ValueError('A JSON object is required')
            with canvas_origin.asked_by(request):
                await asyncio.to_thread(canvas_origin.named, value.get('words'))
            result = await asyncio.to_thread(set_trigger, value.get('name'), value.get('words'),
                                             folders=folder_paths)
        except (OSError, ValueError, TypeError) as error:
            return web.json_response({'error': str(error)}, status=400)
        return web.json_response(result, headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/lora/files')
    async def lora_list(request):
        try:
            result = await asyncio.to_thread(lora_files, folder_paths)
        except OSError:
            return web.json_response({'error': 'The LoRA folder could not be read', 'code': 'unreadable'}, status=500,
                                     headers={'Cache-Control': 'no-store'})
        return web.json_response(result, headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/lora/check')
    async def lora_check(request):
        from .comfy_assets import listed_lora, resolve_loras
        from .lora_check import check_installed_file, file_identity
        try:
            name = request.query.get('name')
            if request.query.get('kind') == 'image':
                from .image_gen.loras import check_named_file
                result = await asyncio.to_thread(check_named_file, name, folders=folder_paths)
            else:
                listed = folder_paths.get_filename_list('loras')
                if isinstance(name, str) and name.lower().endswith('.safetensors') and listed_lora(name, listed) is None:
                    # A row whose file is gone (deleted, renamed, or a workflow from another machine).
                    return web.json_response({'usable': False, 'reason': 'missing'}, headers={'Cache-Control': 'no-store'})
                path = resolve_loras(json.dumps([dict(name=name)]), listed,
                                     lambda n: folder_paths.get_full_path_or_raise('loras', n))[0]['path']
                result = await asyncio.to_thread(check_installed_file, path)
                if not result['usable'] and request.query.get('identity') == '1':
                    # Asked for when the details of one file are opened: hashing reads the whole file.
                    result['file'] = await asyncio.to_thread(file_identity, path)
        except (OSError, ValueError, TypeError) as error:
            if request.query.get('kind') == 'image':
                from .image_gen.loras import MESSAGE_ZH
                return web.json_response({'error': str(error),
                                          'message_zh': MESSAGE_ZH.get(str(error), MESSAGE_ZH['invalid_loras'])}, status=400)
            return web.json_response({'error': str(error)}, status=400)
        return web.json_response(result, headers={'Cache-Control': 'no-store'})

    @server.routes.post('/freevideo/media/audio-use')
    async def audio_use(request):
        from .audio_use_request import refusal, selection
        from .original_audio import AudioUseError
        try:
            value = await request.json()
            result = await asyncio.to_thread(selection, value, folder_paths.get_input_directory())
        except AudioUseError as error:
            return web.json_response(await asyncio.to_thread(refusal, error, value, folder_paths.get_input_directory()), status=400)
        except (OSError, ValueError) as error:
            return web.json_response({'error': str(error)}, status=400)
        return web.json_response(result, headers={'Cache-Control': 'no-store'})

    from . import private_refs, private_store

    @server.routes.post('/freevideo/private/pin')
    async def private_pin(request):
        # The files an open page shows: only the page knows them, and they stay while it has them.
        try:
            value = await request.json()
            if not isinstance(value, dict):
                raise ValueError('A JSON object is required')
            count = await asyncio.to_thread(private_store.pin, value.get('page'), value.get('files'))
        except (OSError, ValueError, TypeError) as error:
            return web.json_response({'error': str(error)}, status=400)
        return web.json_response({'pinned': count}, headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/private/cleanup')
    async def private_cleanup(request):
        result = await asyncio.to_thread(private_store.last_sweep)
        return web.json_response(dict(result, enabled=private_store.deletion_enabled()), headers={'Cache-Control': 'no-store'})

    def sweep_context():
        image = getattr(server, '_freevideo_image_gen', None)
        return dict(input_root=folder_paths.get_input_directory(), output_root=folder_paths.get_output_directory(),
                    user_root=folder_paths.get_user_directory(), queue=getattr(server, 'prompt_queue', None),
                    extra=image.held_tokens() if image is not None and hasattr(image, 'held_tokens') else (),
                    roots=private_refs.held_roots(), canvas=private_refs.canvas_path())
    private_refs.start_sweeps(sweep_context)
    private_refs.register_routes(server, web, folder_paths, sweep_context)
    from . import first_generation
    first_generation.register_routes(server, web, folder_paths)
    from . import accel_again, accel_use, accel_web, comfy_bridge, level_choices, levels
    accel_use.register_routes(server, web, comfy_bridge.installation_root)
    level_choices.register_routes(server, web, comfy_bridge.installation_root)
    levels.register_routes(server, web, comfy_bridge.installation_root)
    accel_web.register_routes(server, web, comfy_bridge.installation_root)
    accel_again.register_routes(server, web, comfy_bridge.installation_root)

    # Adding a LoRA from a link or a file, beside the list and the check above.
    from . import lora_add
    lora_add.register()
    from . import lora_repo
    lora_repo.register()
    # The failure card's Continue for a model-code folder Windows refuses to FreeVideo.
    from . import install_permissions
    install_permissions.register()
    server._freevideo_upload_registered = True
