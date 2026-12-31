"""ComfyUI's own routes that FreeVideo's pages call, answered by FreeVideo's page service (S3 item 6).

Inside ComfyUI these are ComfyUI's (server.py). The page service answers the ones the pages use, with ComfyUI's request
and answer shapes, so a page works the same on either host and never starts ComfyUI for them:

    GET  /view               a file of the output or input folder: a work, its picture, an uploaded reference
    GET  /models/{folder}    the model files in one of ComfyUI's model folders (the LoRA lists)
    POST /upload/image       a picture into the input folder (the image service's references)

Each is also answered under /api (page_service.api_twins, as ComfyUI does for every route). They sit behind the same
checks as every other route of the service: this machine only, or a network device with the access proxy's token
(and its rule for the input folder); another site's page may not post. A request names one plain file name and a
subfolder of plain names, nothing hidden (FreeVideo's own records under output/FreeVideo/.agent are not files to view):
it cannot step out of its folder. A link or junction the user put inside output/ or input/ (a folder kept on another
drive) is followed, as ComfyUI follows it (a check may not stop what worked in 0.6).
"""
import asyncio
import mimetypes
import os
from pathlib import Path
import re
import secrets
from urllib.parse import quote

from aiohttp import web

from . import disk_space, host, request_paths

KINDS = ('output', 'input')
# ComfyUI's annotated file name ("a.png [input]"): the folder named in it wins over `type`, as in ComfyUI and as the
# access proxy reads it (input_allowed).
ANNOTATED = re.compile(r'^(.*) \[(output|input|temp)\]$', re.S)
# Shown in the page: pictures, video and sound. Anything else (a page, a script, an SVG that can carry one) downloads.
INLINE = ('image/', 'video/', 'audio/')
NOT_INLINE = frozenset(('image/svg+xml',))
# No script runs in a file opened by itself. It keeps this address's origin: a video in its own tab asks for its next
# part as the page it is, not as another site (page_service.from_another_site).
VIEW_HEADERS = {'X-Content-Type-Options': 'nosniff', 'Content-Security-Policy': 'sandbox allow-same-origin',
                # Checked again on every use, as private_refs makes ComfyUI's /view: a deleted work is not kept.
                'Cache-Control': 'private, no-cache'}
# ComfyUI's model folders (folder_paths), without custom_nodes; and the files it lists in them.
MODEL_FOLDERS = frozenset(('checkpoints', 'configs', 'loras', 'vae', 'vae_approx', 'text_encoders', 'clip', 'diffusion_models',
                           'unet', 'clip_vision', 'style_models', 'embeddings', 'diffusers', 'controlnet', 't2i_adapter',
                           'gligen', 'upscale_models', 'latent_upscale_models', 'hypernetworks', 'photomaker', 'classifiers',
                           'model_patches', 'audio_encoders'))
MODEL_FILES = ('.ckpt', '.pt', '.pt2', '.bin', '.pth', '.safetensors', '.pkl', '.sft')
UPLOAD_KINDS = ('input',)
NO_STORE = {'Cache-Control': 'no-store'}
# Windows' device names, with or without an extension (older Windows also reads 'NUL .png' as the device).
DEVICE = re.compile(r'^(con|prn|aux|nul|conin\$|conout\$|com[0-9\u00b9\u00b2\u00b3]|lpt[0-9\u00b9\u00b2\u00b3])\s*(\..*)?$', re.I)


def folder(kind):
    """The output or input folder of this host, or None for another kind (the page service has no temp folder)."""
    folders = host.folders()
    return {'output': folders.get_output_directory, 'input': folders.get_input_directory}[kind]() if kind in KINDS else None


def plain_name(name, windows=None):
    """One file or folder name: no separator, nothing hidden ('.', '..', '.agent', an upload's parked file). On
    Windows also no drive or alternate stream (':'), no trailing dot (Windows drops it: 'a.' is 'a'), and no device
    name (CON, NUL, COM1.txt...), so the name read here is the file Windows opens."""
    windows = os.name == 'nt' if windows is None else windows
    if not (isinstance(name, str) and 0 < len(name) <= 255 and not name.startswith('.') and name == name.strip()
            and not any(c in name for c in '/\\\0')):
        return False
    return not windows or (':' not in name and not name.endswith('.') and not DEVICE.match(name))


def subfolder_parts(value):
    """The names of a relative subfolder ('' for none, a trailing '/' allowed), or None when it is not one."""
    if not isinstance(value, str) or value.startswith('/'):
        return None
    parts = [part for part in value.split('/') if part]
    return parts if all(plain_name(part) for part in parts) else None


def viewed(query):
    """The file a /view query names, or (status, reason)."""
    name, kind = query.get('filename', ''), query.get('type') or 'output'
    annotated = ANNOTATED.match(name)
    if annotated:
        name, kind = annotated.group(1), annotated.group(2)
    parts = subfolder_parts(query.get('subfolder', ''))
    if not plain_name(name) or parts is None:
        return 400, 'invalid file name'
    root = folder(kind)
    if root is None:
        return 404, 'no such folder'
    path = Path(root).joinpath(*parts, name)
    return path if path.is_file() else (404, 'not found')


def disposition(name, inline):
    return '%s; filename*=UTF-8\'\'%s' % ('inline' if inline else 'attachment', quote(name, safe=''))


def model_files(name):
    """ComfyUI's /models/{folder}: the model files under it, by their path inside it."""
    return [file for file in host.folders().get_filename_list(name)
            if file.lower().endswith(MODEL_FILES) and not any(part.startswith('.') for part in file.split('/'))]


async def save_upload(request):
    """ComfyUI's /upload/image (image, type, subfolder, overwrite): the picture into the input folder, never over another
    file unless asked, of any size the disk has room for. {'name', 'subfolder', 'type'}, or raises web.HTTPException."""
    if request.content_type != 'multipart/form-data':
        raise web.HTTPBadRequest(text='expected a form', headers=NO_STORE)
    try:
        reader = await request.multipart()
    except (AssertionError, ValueError, KeyError):
        raise web.HTTPBadRequest(text='expected a form', headers=NO_STORE) from None
    fields, upload, parked = {}, None, None
    root = Path(folder('input'))
    root.mkdir(parents=True, exist_ok=True)
    try:
        while True:
            part = await reader.next()
            if part is None:
                break
            if part.name == 'image' and part.filename is not None and upload is None:
                parked = root / ('.upload-%s.part' % secrets.token_hex(8))
                room = disk_space.Received(root)
                with open(parked, 'xb') as file:
                    while chunk := await part.read_chunk(1 << 20):
                        room.add(len(chunk))
                        file.write(chunk)
                with open(parked, 'rb') as file:
                    listed = request_paths.playlist(file.read(16))
                if listed:
                    raise web.HTTPUnsupportedMediaType(text='a list of files is not a picture', headers=NO_STORE)
                upload = part.filename
            elif part.name in ('type', 'subfolder', 'overwrite') and part.name not in fields:
                fields[part.name] = (await part.read(decode=True))[:4096].decode('utf-8', 'replace')
            else:
                await part.release()
        kind = fields.get('type') or 'input'
        parts = subfolder_parts(fields.get('subfolder', ''))
        if upload is None or not plain_name(upload) or parts is None or kind not in UPLOAD_KINDS:
            raise web.HTTPBadRequest(text='invalid upload', headers=NO_STORE)
        place = await asyncio.to_thread(made_folder, root, parts)
        if place is None:
            raise web.HTTPForbidden(headers=NO_STORE)
        overwrite = fields.get('overwrite', '').lower() in ('true', '1')
        name = await asyncio.to_thread(_place, parked, place, upload, overwrite)
        parked = None
        return dict(name=name, subfolder='/'.join(parts), type=kind)
    finally:
        if parked is not None:
            try:
                parked.unlink()
            except OSError:
                pass


def made_folder(root, parts):
    """root/parts, each folder made as needed, one at a time; None when one on the way is not a folder (a file), so a
    refused upload has made nothing. A folder the user linked in from elsewhere is a folder, written into as ComfyUI does."""
    place = root
    for part in parts:
        place = place / part
        try:
            place.mkdir()
        except FileExistsError:
            pass
        except OSError:
            return None
        if not place.is_dir():
            return None
    return place


def _place(parked, place, name, overwrite):
    """Move the parked upload to `name` in `place` (ComfyUI's "name (1).png" when it is taken and not to be replaced)."""
    stem, suffix = os.path.splitext(name)
    for attempt in range(10000):
        target = place / (name if attempt == 0 else '%s (%d)%s' % (stem, attempt, suffix))
        if not overwrite:
            try:
                os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
            except FileExistsError:
                continue
        elif target.is_symlink() or (target.exists() and not target.is_file()):
            raise web.HTTPConflict(text='not a file', headers=NO_STORE)
        os.replace(parked, target)
        return target.name
    raise web.HTTPConflict(text='no free name', headers=NO_STORE)


def register(routes):
    """Add the routes to the page service's table (before its /api twins are made)."""

    @routes.get('/view')
    async def view(request):
        found = await asyncio.to_thread(viewed, request.rel_url.query)
        if isinstance(found, tuple):
            return web.Response(status=found[0], text=found[1], headers=NO_STORE)
        kind = mimetypes.guess_type(found.name)[0] or 'application/octet-stream'
        inline = kind.startswith(INLINE) and kind not in NOT_INLINE
        return web.FileResponse(found, headers=dict(VIEW_HEADERS, **{
            'Content-Type': kind if inline else 'application/octet-stream',
            'Content-Disposition': disposition(found.name, inline)}))

    @routes.get('/models/{folder}')
    async def models(request):
        name = request.match_info['folder']
        if name not in MODEL_FOLDERS:
            return web.Response(status=404, headers=NO_STORE)
        return web.json_response(await asyncio.to_thread(model_files, name), headers=NO_STORE)

    @routes.post('/upload/image')
    async def upload(request):
        try:
            return web.json_response(await save_upload(request), headers=NO_STORE)
        except OSError as error:
            if not disk_space.ran_out(error):
                raise
            return web.json_response(dict(error='disk_full'), status=507, headers=NO_STORE)

    return routes
