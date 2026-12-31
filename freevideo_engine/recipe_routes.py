"""The page's routes for a work's recipe: read it with whether this computer can make it again bit for bit, and make it
again. Under /freevideo/recipes/v1; the canvas reads a version's recipe and its "reuse settings" here (a version's ref
is work:<id>).

- GET  /works/<day>/<hex>        {recipe, settings, check: {same, differences}} or 404 {error: {code: 'no_recipe',
                                 state?}}; settings are a shot card's settings for "reuse settings" (None for a
                                 second pass). ?stored=1: {recipe, settings} as kept with the work, read and nothing
                                 else (no check, which reads whole model files; no older work converted); 404 too
                                 where none is kept
- POST /works/<day>/<hex>/redo   {key?} -> {job}: the recipe's request sent again through the queue with the result
                                 cache bypassed, so a new video is made. For the library and the Agent: a canvas card's
                                 new version comes only from the canvas's own run, which records it on the card.

Only this computer's page may call them: a recipe holds the prompt. A write also carries X-FreeVideo-Canvas: 1.
recipe.local.json (where the work's input files are on this computer) is read only to make the work again: no answer
holds it. A file that is gone or changed since gives 409 {error: {code: 'media_missing', name}}.
"""
import asyncio
import json
import logging
import re

from . import accel_again, project_open as po, recipe, video_request

PREFIX = '/freevideo/recipes/v1'
DAY, HEX = re.compile(r'\d{4}-\d{2}-\d{2}'), re.compile(r'[0-9a-f]{32}')
HEADER = 'X-FreeVideo-Canvas'
KEY = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}')


def check(document, home, lora_folders):
    """Whether this computer can make the work again bit for bit (project_file.verify against this installation)."""
    from . import __version__
    from .project_file import verify
    return verify(document, models_now=po.models_now(home, [row.get('name') for row in document.get('models') or []]),
                  loras_now=po.loras_now([row.get('name') for row in document.get('loras') or []], lora_folders),
                  engine_now=dict(version=__version__), machine_now=po.machine_now(home) or {})


def redo_body(document, paths=None):
    """The queue request that makes a work again from its recipe: the request as kept, the result cache bypassed.
    Media named by content go back on their files of this computer (paths: recipe.local.json); raises
    recipe.MediaMissing when one is gone or changed."""
    request = recipe.with_local_files(document.get('request') or {}, paths or {})
    params = request.get('params')
    if not isinstance(params, dict):
        raise ValueError('no request')
    if request.get('kind') == 'refine':
        return dict(kind='generate', refine_from=params['work'], force_regenerate=True,
                    **{key: params[key] for key in ('label', 'project') if key in params})
    if request.get('kind') != 'video':
        raise ValueError('not a video request')
    return dict(params, kind='generate', force_regenerate=True)


def register(server=None, *, output_root=None, input_root=None, home=None, lora_folders=None):
    """The folders default to ComfyUI's output and input folders and this installation, read on each request."""
    from aiohttp import web
    from . import host
    if server is None:
        server = host.server()
    if server is None or getattr(server, '_freevideo_recipes_registered', False):
        return
    server._freevideo_recipes_registered = True

    def folders():
        if output_root is not None:
            return output_root, input_root, home, list(lora_folders or ())
        folder_paths = host.folders()
        from .comfy_bridge import installation_root
        try:
            loras = folder_paths.get_folder_paths('loras')
        except Exception:  # noqa: BLE001
            loras = []
        return folder_paths.get_output_directory(), folder_paths.get_input_directory(), installation_root(), loras

    def reply(value, status=200):
        return web.json_response(value, status=status, headers={'Cache-Control': 'no-store'},
                                 dumps=lambda v: json.dumps(v, ensure_ascii=False))

    def refused(request, write=False):
        from .agent.access import check as access
        from .agent.jobs import JobError
        try:
            access(request, local=True)
        except JobError:
            return reply({'error': dict(code='forbidden', message='Not allowed')}, 403)
        if write and request.headers.get(HEADER) != '1':
            return reply({'error': dict(code='forbidden', message='Not allowed')}, 403)
        return None

    def work_of(request):
        day, hexa = request.match_info['day'], request.match_info['hex']
        return '%s/%s' % (day, hexa) if DAY.fullmatch(day) and HEX.fullmatch(hexa) else None

    def missing(answer=None):
        error = dict(code='no_recipe', message='This video keeps no settings that can be made again.')
        if answer and answer.get('state') in ('unreadable', 'open_in_comfy', 'unavailable'):
            error['state'] = answer['state']
        return reply({'error': error}, 404)

    @server.routes.get(PREFIX + '/works/{day}/{hex}')
    async def read(request):
        denied = refused(request)
        if denied is not None:
            return denied
        work = work_of(request)
        if work is None:
            return missing()
        outputs, inputs, installation, loras = folders()

        def settings(document):
            return video_request.as_card(accel_again.on_card(recipe.card_settings(document), accel_again.of_work(outputs, work)), ((document or {}).get('request') or {}).get('params') or {})

        def load():
            if request.query.get('stored') == '1':
                document = recipe.read(outputs, work)
                return document and dict(recipe=document, settings=settings(document)), None
            document = recipe.for_work(outputs, work, input_root=inputs)
            if document is None:
                return None, recipe.converted(outputs, work, input_root=inputs)[1]
            return dict(recipe=document, settings=settings(document),
                        check=check(document, installation, loras)), None
        try:
            value, answer = await asyncio.to_thread(load)
        except Exception as error:  # noqa: BLE001 - only the kind of failure is logged, nothing of the work
            logging.info('[FreeVideo] A recipe could not be read (%s).', type(error).__name__)
            return missing()
        return reply(value) if value is not None else missing(answer)

    @server.routes.post(PREFIX + '/works/{day}/{hex}/redo')
    async def redo(request):
        denied = refused(request, write=True)
        if denied is not None:
            return denied
        work = work_of(request)
        jobs = getattr(server, '_freevideo_agent', None)
        if work is None:
            return missing()
        if jobs is None:
            return reply({'error': dict(code='queue_unavailable', message='The queue is not running.')}, 503)
        try:
            body = await request.json()
        except (ValueError, RecursionError):
            body = {}
        key = body.get('key') if isinstance(body, dict) else None
        if key is not None and (not isinstance(key, str) or not KEY.fullmatch(key)):
            return reply({'error': dict(code='invalid_request', message='key is 1-128 letters, digits, ".", "_", ":" '
                                        'or "-"')}, 400)
        outputs, inputs, _, _ = folders()
        document = await asyncio.to_thread(recipe.for_work, outputs, work, input_root=inputs)
        if document is None:
            return missing()
        try:
            value = redo_body(document, await asyncio.to_thread(recipe.local_paths, outputs, work))
        except recipe.MediaMissing as error:
            return reply({'error': dict(code='media_missing', name=error.name,
                                        message='A picture or clip this video was made from is no longer on this '
                                                'computer as it was.')}, 409)
        except (KeyError, ValueError):
            return missing()
        from .agent.spec import SpecError
        from .agent.jobs import JobError
        try:
            rows, _ = await asyncio.to_thread(jobs.submit_request, value, client='page', key=key)
        except SpecError as error:
            return reply({'error': dict(code='invalid_request', message='The recipe asks for something this version '
                                        'cannot make.', details=[str(item)[:300] for item in error.errors][:8])}, 422)
        except JobError as error:
            return reply({'error': dict(code=error.code, message=str(error))}, 409)
        await jobs.tick()
        view = await asyncio.to_thread(jobs.view, rows[0])
        return reply(dict(job=view), 201)
