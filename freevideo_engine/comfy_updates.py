"""Optional browser update notices. Applying an update is delegated to the
launcher that started this server; the server itself never installs anything."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import threading
import time

from . import launcher_update, release_media
from .paths import data_root
from .release_notes import installed_details, public_details

# How long a page waits for a release video before it keeps the cover.
MEDIA_WAIT_SECONDS = 8
# How long "Update now" waits for the launcher that started this engine when its status is late (it writes one at
# least every HEARTBEAT_SECONDS; a busy or failing pass can hold it back) before the page offers the download instead.
LAUNCHER_WAIT_SECONDS = 25


def installed_build(package):
    """Use the loaded engine's release stamp, never the source fallback version."""
    package = Path(package)
    try:
        return launcher_update.build_identity(json.loads(
            (package / 'build-identity.json').read_text(encoding='utf-8')))
    except (OSError, ValueError, TypeError):
        pass
    # EXEs built before browser notices only stamped this timestamp file.
    try:
        version = (package / 'build-version.txt').read_text(encoding='utf-8').strip()
        if not re.fullmatch(r'\d{4}\.\d{1,2}\.\d{1,2}\.\d{1,6}', version):
            return None
        year, month, day, clock = map(int, version.split('.'))
        stamp = datetime(year, month, day, clock // 10000, clock // 100 % 100,
                         clock % 100, tzinfo=timezone.utc)
        return dict(version=version, built_at=int(stamp.timestamp()), revision=None)
    except (OSError, ValueError):
        return None


def offline_installation():
    """Whether this folder was installed from offline packages (same test as bootstrap)."""
    from .kept_records import offline
    try:
        return offline(data_root().parent)
    except OSError:
        return False


def launcher_view(status):
    """The parts of a launcher status a page may show; None without a launcher."""
    if not isinstance(status, dict):
        return None
    view = {k: status.get(k) for k in ('version', 'phase', 'model', 'status', 'progress', 'candidate', 'engine', 'error', 'manual', 'channel', 'track')}
    view['phase'] = str(view['phase'] or '')
    if isinstance(status.get('updated'), str) and status['updated']:
        view['updated'] = status['updated']   # the version a start-time install just brought in
    # Present only when they hold. `background`, `next_start`: downloaded by itself, installs at the next start. `stays`: the
    # download does not restart anything when it is done. `withdrawn`: the update asked for was taken back; `error` says so, and there is no candidate.
    view.update({k: True for k in ('background', 'next_start', 'stays', 'withdrawn') if status.get(k) is True})
    view.update({k: status[k] for k in ('stage', 'waits_for') if isinstance(status.get(k), str) and status[k]})
    held = status.get('held')
    if type(held) is int and held > 0:
        view['held'] = held   # videos a paused queue holds back: the update or model switch waits for a resume
    # Going back to the previous version: present only with a launcher that keeps a way back.
    if isinstance(status.get('rollback'), dict):
        view['rollback'] = {k: status['rollback'].get(k) for k in (
            'back', 'earlier', 'forward', 'skipped', 'bytes', 'switching', 'refused', 'back_download', 'back_download_bytes',
            'earlier_download', 'earlier_download_bytes', 'forward_download', 'forward_download_bytes', 'offline', 'back_starts', 'earlier_starts')}
        # What the earlier version downloads of the video model, and what the disk lacks for all of it: only when there is any.
        view['rollback'].update({k: status['rollback'][k] for k in ('back_model_bytes', 'back_short_bytes', 'earlier_model_bytes', 'earlier_short_bytes')
                                 if type(status['rollback'].get(k)) is int and status['rollback'][k] > 0})
        view['skipped'] = status.get('skipped') if isinstance(status.get('skipped'), str) else ''
    auto = status.get('auto_update')
    if isinstance(auto, dict):
        view['auto_update'] = {k: auto.get(k) is True for k in ('on', 'asked', 'available', 'stopped', 'resumes')}
    return view


def skipped_version():
    """The version left by going back (updates/rollback.json of the launcher), which pages do not bring up unasked."""
    from .desktop_runtime import launcher_root
    from .version_cleanup import rollback_note
    value = rollback_note(launcher_root()).get('skipped')
    return value if isinstance(value, str) else ''


def running_tasks():
    """ComfyUI prompts running or waiting in this server; 0 when unknown."""
    try:
        from . import host
        count = int(host.server().prompt_queue.get_tasks_remaining())
        return max(count, 0)
    except Exception:
        return 0


def generating():
    """Whether a video is being made or waits here, one made in parts included (between its parts nothing is in the
    queue): the launcher does not switch versions before it finishes."""
    if running_tasks():
        return True
    try:
        from . import comfy_chain
        return comfy_chain.RUNNER is not None and comfy_chain.RUNNER.working() is True
    except Exception:
        return False  # not known here: the launcher asks again before it stops anything


class UpdateStatus:
    """One bounded background check per server, shared by all browser tabs.

    When the launcher that started this server is running, its own release
    check and engine comparison are used instead of a second GitHub request.
    """
    def __init__(self, current, bridge=None):
        self.current = current
        self.bridge = bridge
        self.state = dict(status='idle' if current else 'source',
                          current_version=current['version'] if current else None,
                          current_release=public_details(current) if current else installed_details(Path(__file__).parent),
                          channel=(current or {}).get('channel', launcher_update.CHANNEL),
                          track=launcher_update.build_track(current or {}),
                          available=None)
        self.next_check = 0
        self.client_seen = -1e9
        self.lock = threading.Lock()
        self.thread = None
        self.failures = 0
        self.media = None

    def launcher(self):
        if not self.bridge:
            return None
        from .launcher_bridge import read_status
        return launcher_view(read_status(self.bridge))

    def snapshot(self, *, client=False):
        launcher = self.launcher()
        with self.lock:
            now = time.monotonic()
            if client:
                self.client_seen = now
            if (launcher is None and self.current and now >= self.next_check
                    and not (self.thread and self.thread.is_alive())):
                self.state['status'] = 'checking'
                self.thread = threading.Thread(target=self._check, daemon=True,
                                               name='FreeVideo-update-check')
                self.thread.start()
            state = dict(self.state)
            # Pages that reload themselves after an update polled recently.
            state['clients'] = int(now - self.client_seen < 20)
        state['offline_installation'] = offline_installation()
        # Started by a launcher whose status is late: it is likely only busy, so the page still offers updating in place.
        state['launcher_away'] = launcher is None and bool(self.bridge)
        if launcher is not None:
            if launcher.get('channel') in launcher_update.CHANNELS:
                state['channel'] = launcher['channel']
            if launcher.get('track') in launcher_update.TRACKS:
                state['track'] = launcher['track']
            engine = launcher.get('engine') or {}
            candidate = launcher.get('candidate') if isinstance(launcher.get('candidate'), dict) else None
            available = (public_details(candidate) if candidate and candidate.get('version') else
                         public_details(engine) if engine.get('pending') and engine.get('version') else None)
            # The version just left by going back is not offered again until the person asks to be reminded (Settings'
            # Skipped row); a later one is. The launcher hides its own reminder the same way (update_view).
            if available and launcher.get('skipped') and available.get('product_version') == launcher['skipped']:
                available = None
            if self.current or available:
                state.update(status='available' if available else 'current', available=available)
            launcher['running'] = running_tasks()
            state['launcher'] = launcher
        offered = (state.get('available') or {}).get('product_version')
        state['skipped'] = bool(offered) and offered == skipped_version()
        # The update's cover and video come ahead of the click that shows them.
        available = release_media.entry((state.get('available') or {}).get('media'))
        if client and available and self.media is not None:
            for part in ('poster', 'media'):
                self.media.start(available, part)
        return state

    def media_file(self, release, part, seconds):
        """The verified local cover or media file of 'available' or 'current'; None while absent."""
        if self.media is None or part not in release_media.PARTS:
            return None
        key = dict(available='available', current='current_release').get(release)
        value = release_media.entry((self.snapshot().get(key) or {}).get('media')) if key else None
        return self.media.get(value, part, seconds) if value else None

    def _check(self):
        try:
            channel = self.current.get('channel', launcher_update.CHANNEL)
            track = launcher_update.build_track(self.current)
            candidate = launcher_update.latest_release(channel=channel, track=track)
            if (candidate.get('channel', launcher_update.CHANNEL) != channel
                    or launcher_update.build_target(candidate) != launcher_update.build_target(self.current)
                    or launcher_update.build_track(candidate) != track):
                raise ValueError('Update belongs to a different platform')
            newer = launcher_update.newer(candidate, self.current)
            available = public_details(candidate) if newer else None
            with self.lock:
                self.state.update(status='available' if available else 'current', available=available)
                self.failures = 0
                self.next_check = time.monotonic() + 15 * 60
        except Exception as error:
            # Offline/rate-limited checks must not interrupt a running server.
            # Keep a previously verified notice and retry without a user action.
            with self.lock:
                self.failures += 1
                self.state['status'] = 'unavailable'
                delay = max(min(launcher_update.MAX_RETRY_SECONDS,
                                launcher_update.RETRY_SECONDS * 2**min(self.failures - 1, 4)),
                            launcher_update.retry_after(error))
                self.next_check = time.monotonic() + delay


def register():
    from aiohttp import web
    from . import host
    server = host.server()
    if server is None or getattr(server, '_freevideo_updates', None):
        return
    # Capture once: replacing files on disk cannot update a running engine.
    from . import device_rights
    from .launcher_bridge import ENV, request as ask_launcher
    bridge = os.environ.get(ENV) or None
    status = UpdateStatus(installed_build(Path(__file__).parent), bridge=bridge)
    status.media = release_media.Store(data_root() / 'release-media')
    server._freevideo_updates = status

    @server.routes.get('/freevideo/updates')
    async def updates(request):
        value = status.snapshot(client=request.query.get('client') == '1')
        if not device_rights.may_change(request):
            value = device_rights.updates_view(value)
        return web.json_response(value, headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/updates/media')
    async def media(request):
        # The picture or video above the release notes, verified and kept on this computer.
        # The page shows the cover until this answers; any failure leaves the cover.
        import asyncio
        release, part = request.query.get('release'), request.query.get('part')
        path = await asyncio.get_running_loop().run_in_executor(
            None, status.media_file, release, part, MEDIA_WAIT_SECONDS)
        if path is None:
            return web.Response(status=404, headers={'Cache-Control': 'no-store'})
        return web.FileResponse(path, headers={
            'Content-Type': release_media.TYPES.get(path.suffix.lower(), 'application/octet-stream'),
            'Cache-Control': 'private, max-age=86400', 'X-Content-Type-Options': 'nosniff'})

    @server.routes.post('/freevideo/updates/apply')
    async def apply(request):
        # An explicit click in the page; the launcher verifies, downloads,
        # waits for running jobs and restarts. Without one, show the release.
        launcher = status.launcher()
        if launcher is None and bridge:
            # The launcher that started this engine has a late status: give it a moment to answer.
            import asyncio
            deadline = time.monotonic() + LAUNCHER_WAIT_SECONDS
            while launcher is None and time.monotonic() < deadline:
                await asyncio.sleep(1)
                launcher = status.launcher()
        if launcher is None:
            return web.json_response(dict(status='unavailable'), status=409)
        try:
            body = await request.json()
        except Exception:
            body = None
        flag = body.get('restart') if isinstance(body, dict) else None
        if flag is False:
            ask_launcher(bridge, 'download')
        elif flag is True:
            ask_launcher(bridge, 'restart')
        else:
            ask_launcher(bridge)
        return web.json_response(dict(status='requested'), headers={'Cache-Control': 'no-store'})

    @server.routes.post('/freevideo/updates/version')
    async def update_version(request):
        # Back to the previous version, or forward to the one just left: the launcher does the switch.
        # 'cancel' stops a download of that switch which is still in progress.
        from .launcher_bridge import setting
        try:
            body = await request.json()
        except ValueError:
            body = None
        value = body.get('direction') if isinstance(body, dict) else None
        if value not in ('back', 'earlier', 'forward', 'unskip', 'cancel'):
            return web.json_response(dict(status='invalid'), status=400)
        if not device_rights.may_change(request) and not device_rights.version_allowed(body):
            return device_rights.refused()
        if (status.launcher() or {}).get('rollback') is None:
            return web.json_response(dict(status='unavailable'), status=409)
        if value in ('back', 'earlier', 'forward') and generating():
            # The launcher would refuse as well, but only its own window says so: the page that asked can say it here.
            return web.json_response(dict(error='generating'), status=409, headers={'Cache-Control': 'no-store'})
        # `stay`: updating by itself is turned off with the switch, or the newest version would come straight back.
        setting(bridge, 'version', direction=value, **({'stay': True} if body.get('stay') is True else {}))
        return web.json_response(dict(status='requested'), headers={'Cache-Control': 'no-store'})

    @server.routes.post('/freevideo/updates/auto')
    async def update_auto(request):
        # Whether updates install by themselves, and that the one question about it has been answered.
        from .launcher_bridge import setting
        if not device_rights.may_change(request):
            return device_rights.refused()
        try:
            body = await request.json()
        except ValueError:
            body = None
        fields = {k: body[k] for k in ('on', 'asked') if isinstance(body, dict) and type(body.get(k)) is bool}
        if not fields:
            return web.json_response(dict(status='invalid'), status=400)
        if (status.launcher() or {}).get('auto_update') is None:
            return web.json_response(dict(status='unavailable'), status=409)
        setting(bridge, 'auto_update', **fields)
        return web.json_response(dict(status='requested'), headers={'Cache-Control': 'no-store'})

    @server.routes.post('/freevideo/updates/cancel')
    async def cancel(request):
        # Withdraws an update that still waits for running jobs.
        if status.launcher() is None:
            return web.json_response(dict(status='unavailable'), status=409)
        ask_launcher(bridge, 'cancel')
        return web.json_response(dict(status='cancelled'), headers={'Cache-Control': 'no-store'})
