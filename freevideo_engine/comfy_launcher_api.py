"""Launcher handshake, the bundled default workflow, and the page check result."""
import asyncio
import json
import logging
import os
import time
from pathlib import Path


def page_report(value):
    """The browser page's own check, bounded; None for anything else.

    'loading' arrives as soon as FreeVideo's page script starts, before its
    check ends with 'ready' or 'error'.
    """
    if not isinstance(value, dict) or value.get('state') not in ('loading', 'ready', 'error'):
        return None
    rows = lambda key, count, limit: ([p[:limit] for p in value[key][:count] if isinstance(p, str)]
                                      if isinstance(value.get(key), list) else [])
    text = lambda key, limit: value.get(key)[:limit] if isinstance(value.get(key), str) else ''
    # When a launch's cover left and its workspace came to the front, in seconds from the page's start: numbers only.
    opening = value.get('opening') if isinstance(value.get('opening'), dict) else {}
    times = {key: round(float(opening[key]), 1) for key in ('cover_s', 'workspace_s')
             if type(opening.get(key)) in (int, float) and 0 <= opening[key] <= 3600}
    return dict(state=value['state'], problems=rows('problems', 8, 500), errors=rows('errors', 40, 300),
                ready=value.get('ready') is True, launch=value.get('launch') is True, view=text('view', 20),
                agent=text('agent', 300), frontend=text('frontend', 40), page=text('page', 200),
                client=text('client', 80), **({'opening': times} if times else {}), at=time.time())


PAGE_SCRIPTS_MISSING = (
    'FreeVideo’s page scripts have not run in this browser, so the creative workspace is missing. '
    'Press Ctrl+F5 to reload the page. If it stays missing, open the FreeVideo launcher, '
    'click Settings › Repair, and open FreeVideo again. '
    '浏览器没有运行 FreeVideo 的页面脚本，所以看不到创作面板。请按 Ctrl+F5 强制刷新页面；'
    '仍然没有时，请在 FreeVideo 启动器的“设置”里点击“修复”，然后重新打开 FreeVideo。')
# Without the launcher, the page's own Settings cannot open either.
PAGE_SCRIPTS_MISSING_NODE = (
    'FreeVideo’s page scripts have not run in this browser, so the creative workspace is missing. '
    'Press Ctrl+F5 to reload the page. If it stays missing, update FreeVideo. '
    '浏览器没有运行 FreeVideo 的页面脚本，所以看不到创作面板。请按 Ctrl+F5 强制刷新页面；'
    '仍然没有时，请更新 FreeVideo。')

# Where a node message sends the user to repair. The launcher has its own
# Repair; FreeVideo started without it has the page's Settings › Models (app/src/failure/repairStep.ts).
LAUNCHER_REPAIR = 'In the FreeVideo launcher, open Settings and click Repair.'
PAGE_REPAIR = 'In Settings, under Models, select "Check installation", then "Install", and retry.'
# The launcher reads /freevideo/launcher/ui every 3 s while FreeVideo runs.
LAUNCHER_SEEN = 30


def launcher_watching(server, now=None):
    """True while a FreeVideo launcher is reading this server's page check."""
    seen = getattr(server, '_freevideo_launcher_seen', None)
    now = time.monotonic() if now is None else now
    return isinstance(seen, float) and 0 <= now - seen < LAUNCHER_SEEN


def repair_hint(server=None):
    """The repair sentence for messages shown on FreeVideo's page."""
    server = comfy_server() if server is None else server
    return LAUNCHER_REPAIR if launcher_watching(server) else PAGE_REPAIR


def comfy_server():
    """The page service's server in this process, or None (the engine's own command line, a worker)."""
    from . import host
    return host.server(load=False)


def request_repair(text, server=None):
    """Ask the launcher reading this server for its Repair card, until FreeVideo restarts."""
    server = comfy_server() if server is None else server
    if server is not None and text:
        server._freevideo_repair = dict(kind='runtime-libraries', text=str(text)[:2000], at=time.time())


def launcher_view(page, server, now=None):
    """What the launcher reads: the page check, any repair a failed run asked for, and the page's
    request to add the video model."""
    server._freevideo_launcher_seen = time.monotonic() if now is None else now
    value = dict(page)
    repair = getattr(server, '_freevideo_repair', None)
    if isinstance(repair, dict):
        value['repair'] = repair
    add_video = getattr(server, '_freevideo_add_video', None)
    if isinstance(add_video, dict):
        value['add_video'] = add_video
    return value


def video_model_installed(engine_root):
    """False only for an installation set up with MiniMax H3 Image alone (machine.json says so)."""
    try:
        machine = json.loads((Path(engine_root) / 'machine.json').read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return True
    from .base_model import none_installed
    return not (isinstance(machine, dict) and none_installed(machine))


def video_model_there(engine_root):
    """As video_model_installed, and False too while a first start puts FreeVideo's components in: that installation takes no
    model (bootstrap's 'engine' setup), so the page can say before a press what comes after it."""
    from . import engine_install
    if not engine_install.installed(engine_root) and engine_install.read(engine_root)['state'] == 'installing':
        return False
    return video_model_installed(engine_root)


def request_add_video(server, now=None):
    """The page asks the launcher reading this server to open its installation with the video model.
    Returns whether a launcher is reading, so the page can say where to continue."""
    server._freevideo_add_video = dict(at=time.time() if now is None else now)
    return launcher_watching(server)


def page_notice(server):
    """Text for the generating node when no FreeVideo page has reported to this ComfyUI.

    The page check names its problems on the page, but it is itself one of
    FreeVideo's page scripts. When none of them runs, the nodes still generate
    and nothing on the page says the workspace is missing; ComfyUI's own node
    text is then the only place left to say so.
    """
    if server is None or getattr(server, '_freevideo_launcher', None) is None:
        return ''
    if getattr(server, '_freevideo_page_reported', None):
        return ''
    return PAGE_SCRIPTS_MISSING if launcher_watching(server) else PAGE_SCRIPTS_MISSING_NODE


def save_page_report(engine_root, report):
    """The latest page check and a short history, for diagnostic reports."""
    logs = Path(engine_root) / 'logs'
    logs.mkdir(parents=True, exist_ok=True)
    line = json.dumps(report, ensure_ascii=False)
    temporary = logs / 'page-check.json.tmp'
    temporary.write_text(line, encoding='utf-8')
    os.replace(temporary, logs / 'page-check.json')
    history = logs / 'page-checks.jsonl'
    rows = history.read_text(encoding='utf-8').splitlines()[-19:] if history.is_file() else []
    history.write_text('\n'.join([*rows, line]) + '\n', encoding='utf-8')


def register():
    from aiohttp import web
    from . import host
    folder_paths = host.folders()
    from .comfy_bridge import source_root, installation_root
    server = host.server()
    if server is None or getattr(server, '_freevideo_launcher', None):
        return
    # Capture the loaded source now. Replacing files does not make an old live
    # server eligible for opening a new-version workflow without restarting.
    source = source_root().resolve()
    root = Path(folder_paths.__file__).resolve().parent
    info = dict(protocol=1, source=str(source), engine_root=str(installation_root(source)),
                comfy_root=str(root), data_root=str(Path(folder_paths.base_path).resolve()))
    args = host.cli_args()
    info['listen'] = args.listen
    info['host'] = 'freevideo-pages'
    # This start's one-time token from the launcher (comfy_launcher_runtime.START_TOKEN_ENV): the answer is this start's.
    info['start'] = os.environ.get('FREEVIDEO_START_TOKEN') or None
    from .comfy_console import install
    try:
        info['console_log'] = str(install(info['engine_root']))
    except (OSError, ValueError) as error:
        info['console_error'] = 'Could not capture FreeVideo’s output: ' + str(error)
    server._freevideo_launcher = info

    @server.routes.get('/freevideo/launcher')
    async def launcher(request):
        return web.json_response(info)

    # Observes the event loop only: when it stops answering for five seconds, what every thread was doing is written down once.
    # On the loop the host serves on, which FreeVideo's own page service makes only as it starts (host.on_loop).
    from . import loop_stall
    server._freevideo_loop_watchdog = None
    host.on_loop(server, lambda loop: setattr(server, '_freevideo_loop_watchdog',
                                              loop_stall.install(loop, info['engine_root'])))

    @server.routes.get('/freevideo/launcher/loop-stalls')
    async def loop_stalls(request):
        """The latest times the engine's loop was held up: when, how long, the loop thread's innermost calls."""
        return web.json_response(dict(stalls=loop_stall.public(loop_stall.read(info['engine_root']))), headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/launcher/last-exit')
    async def last_exit(request):
        """When the ComfyUI before this one stopped by itself: numbers and fixed words, never log text."""
        from .engine_exit import current, public
        return web.json_response(dict(exit=public(current(info['engine_root']))), headers={'Cache-Control': 'no-store'})

    # web/health.js posts what it found; the launcher shows a failure to the
    # user. The latest page wins, which is the page the user is looking at.
    page = {}

    @server.routes.post('/freevideo/launcher/stopping')
    async def stopping(request):
        """The launcher is about to stop this server because the user asked: every open page is told."""
        try:
            reason = (await request.json()).get('reason')
        except ValueError:
            reason = None
        server._freevideo_leaving = time.monotonic()
        server.send_sync('freevideo_launcher_stopping', {'reason': reason} if reason in ('back', 'forward', 'update') else {})
        return web.json_response(dict(ok=True))

    @server.routes.post('/freevideo/launcher/let-go')
    async def let_go(request):
        """The launcher is about to delete a model nothing uses: an engine that only keeps one for the next video ends, as it
        would read the files again at the path it knows. A video being made goes on, and is said."""
        from .service_work import _asked_here
        if not _asked_here(request):
            return web.json_response(dict(error='Only the launcher on this computer asks this'), status=403)
        from .tasks.engine_executor import release_idle
        answer = await asyncio.to_thread(release_idle, 'clean')
        return web.json_response(dict(gone=bool(answer.get('released')) or answer.get('reason') == 'nothing_held'))

    @server.routes.post('/freevideo/launcher/ui')
    async def page_check(request):
        try:
            report = page_report(await request.json())
        except ValueError:
            report = None
        if report is None:
            return web.json_response(dict(error='Expected {"state": "loading" | "ready" | "error", "problems": [...]}'), status=400)
        report['source'] = info['source']
        page.clear(); page.update(report)
        server._freevideo_page_reported = report['at']
        try:
            save_page_report(info['engine_root'], report)
        except OSError as error:
            logging.warning('[FreeVideo] Could not save the page check: %s', error)
        if report['state'] == 'error':
            logging.warning('[FreeVideo] The browser page did not load FreeVideo completely: %s (%s)',
                            ' | '.join(report['problems']) or 'no details', report['agent'])
        return web.json_response(dict(ok=True))

    server._freevideo_page_view = lambda: launcher_view(page, server)

    @server.routes.get('/freevideo/launcher/ui')
    async def page_state(request):
        return web.json_response(launcher_view(page, server))

    @server.routes.get('/freevideo/launcher/models')
    async def installed_models(request):
        from . import video_needs
        said = await asyncio.to_thread(video_needs.asked, info['engine_root'], dict(request.query))
        return web.json_response(dict(said, launcher=launcher_watching(server)), headers={'Cache-Control': 'no-store'})

    @server.routes.post('/freevideo/launcher/add-video')
    async def add_video(request):
        # A JSON body: a plain cross-site form cannot send one, so another site cannot open the installation.
        if request.content_type != 'application/json':
            return web.json_response(dict(error='Expected application/json'), status=415)
        return web.json_response(dict(launcher=request_add_video(server)))
