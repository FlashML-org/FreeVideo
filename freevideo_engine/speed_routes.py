"""GET /freevideo/speed: the Generation speed page's data for one run.

?id=<day>/<work> is the run opened from a work, ?key=<kind> the latest of a kind; without either, the latest run.
An id without a row answers run: null (a work that kept no times). Numbers and fixed words only; the page has the
sentences. The first call reads the works made before the rows were kept, once. The card's use through the run (band)
comes from the work's own files: a deleted work has none. &detail=1 adds memory, temperature and power to it.

GET /freevideo/speed/report?id=<day>/<work>: the number that run's diagnostic report is read by, {report_id}; null with
why: deleted, or none (it left no record). Also of a part of a longer video, which the library does not list.
"""
from __future__ import annotations

import re
from pathlib import Path

KEY = re.compile(r'[0-9a-f]{16}\Z')


def read(root, output_directory, identity=None, key=None, detail=False):
    from . import speed_compare, speed_record
    if output_directory:
        speed_record.fill(root, output_directory)
    value = speed_compare.page(speed_record.rows(root), identity, key)
    run = value['run']
    if run is not None and run['timeline'] and output_directory and run['id']:
        band = speed_record.band(Path(output_directory) / 'FreeVideo' / run['id'] / 'video.engine.gpu.csv', run['total'], detail)
        if band is not None:
            run['band'] = band
    return value


def report(output_directory, identity):
    from .comfy_progress import REPORTS
    video = Path(output_directory).resolve() / 'FreeVideo' / identity / 'video.mp4'
    if not video.parent.is_dir():
        return dict(report_id=None, why='deleted')
    token = REPORTS.number(video)
    return dict(report_id=token) if token else dict(report_id=None, why='none')


def register():
    import asyncio
    from aiohttp import web
    from . import host
    from .comfy_bridge import installation_root
    from .speed_record import IDENTITY
    server = host.server()
    if server is None or getattr(server, '_freevideo_speed', False):
        return
    server._freevideo_speed = True
    root, folders, lock = installation_root(), host.folders(), asyncio.Lock()

    @server.routes.get('/freevideo/speed')
    async def speed(request):
        identity, key = request.query.get('id'), request.query.get('key')
        if (identity is not None and not IDENTITY.fullmatch(identity)) or (key is not None and not KEY.fullmatch(key)):
            return web.json_response(dict(error='id'), status=400)
        try:
            output = folders.get_output_directory()
        except Exception:   # noqa: BLE001
            output = None
        async with lock:   # the first reading of the earlier works happens once
            value = await asyncio.to_thread(read, root, output, identity, key,
                                            request.query.get('detail') == '1')
        return web.json_response(value, headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/speed/report')
    async def speed_report(request):
        identity = request.query.get('id')
        if identity is None or not IDENTITY.fullmatch(identity):
            return web.json_response(dict(error='id'), status=400)
        try:
            value = await asyncio.to_thread(report, folders.get_output_directory(), identity)
        except Exception:   # noqa: BLE001 - the output folder cannot be read now: not the same as having no report
            return web.json_response(dict(error='unread'), status=503)
        return web.json_response(value, headers={'Cache-Control': 'no-store'})
