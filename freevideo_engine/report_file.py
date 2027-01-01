"""The report a person is about to attach to the feedback form, as a file they can take hold of: kept in a folder of ours on
this computer and shown there, selected where the file manager can be asked to.

A browser saves a download where only it knows, and says nothing of it to the page; the form takes no file from an address. So
the page hands the report over to be kept here, and saves it itself only where this cannot be done (another device, a computer
without a file manager)."""
import os
from pathlib import Path
import re
import sys

from . import shared_file

NAME = re.compile(r'FreeVideo-report-\d{8}-\d{6}\.(?:json|zip)')
WAIT = 3            # seconds an opener has to fail in; the page itself waits 5 (app/src/report/handover.ts)
KEPT = 5            # the newest ones stay, for a form that is still open; nobody is asked to clear the rest


def folder(root):
    return Path(root) / 'reports'


def keep(root, name, data):
    """The report's file, written whole; ValueError for a name that is not a report's. Older ones of ours beyond KEPT go."""
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError('not a report')
    from .long_paths import io_path
    place = io_path(folder(root))
    place.mkdir(parents=True, exist_ok=True)
    path = place / name
    try:
        same = path.read_bytes() == data
    except FileNotFoundError:
        same = False
    if not same:                                # asked again, it is only shown: a browser may be reading it now
        new = place / (name + '.new')
        try:
            new.write_bytes(data)
            shared_file.replace(new, path)
        finally:
            new.unlink(missing_ok=True)
    older = sorted((row for row in os.listdir(place) if NAME.fullmatch(row) and row != name), reverse=True, key=lambda row: row[17:32])
    for row in older[KEPT - 1:]:
        try:
            (place / row).unlink()
        except OSError:
            pass                                # in use; it goes the next time
    return folder(root) / name


def show(path):
    """True once the file manager of this computer was asked to show `path`; False where there is none to ask, or it failed."""
    if sys.platform.startswith('linux') and not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
        return False                            # a server without a screen, its page reached from elsewhere
    from .windows_ux import reveal_file
    return reveal_file(path, WAIT)


def add_routes(routes, home):
    """POST /freevideo/report-file, a form with `file`: {opened}. Only for the computer FreeVideo runs on: it opens a window there."""
    from aiohttp import web

    @routes.post('/freevideo/report-file')
    async def report_file(request):
        import asyncio
        from .comfy_monitor import from_this_machine
        headers = {'Cache-Control': 'no-store'}
        # The header is one another website cannot send unasked.
        if not from_this_machine(request) or request.headers.get('X-FreeVideo-Canvas') != '1':
            return web.json_response(dict(error='not_local'), status=403, headers=headers)
        given = (await request.post()).get('file') if request.content_type == 'multipart/form-data' else None
        if not isinstance(given, web.FileField):
            return web.json_response(dict(error='invalid_request'), status=400, headers=headers)

        def kept():
            path = keep(home(), given.filename, given.file.read())
            if show(path):
                return True
            path.unlink(missing_ok=True)        # the browser saves it instead: one file, not two
            return False
        try:
            return web.json_response(dict(opened=await asyncio.to_thread(kept)), headers=headers)
        except ValueError:
            return web.json_response(dict(error='invalid_request'), status=400, headers=headers)
        except OSError as error:
            import logging
            logging.getLogger(__name__).warning('[FreeVideo] The report could not be kept as a file (%s %s).', type(error).__name__, error.errno or '')
            return web.json_response(dict(opened=False), headers=headers)
