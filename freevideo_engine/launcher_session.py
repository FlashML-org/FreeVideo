"""Widget-independent state for the Qt launcher; uses the existing installer."""
from copy import deepcopy
from functools import lru_cache
import importlib
import json
import logging
import os
import re
from pathlib import Path
from .long_paths import io_path, resolved, plain, plain_text, plain_data
from .package_layout import CONTAINERS, layout_name
import sys
import threading
import time
import uuid
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .base_model import none_installed
from . import __version__
from . import disk_space, installed_files, lan_page, windows_names
from .comfy_launcher_runtime import (ENGINE_UPDATE_WAITS, announce_stop, SETUP_WAITS_FOR_JOB, Controller, local_url, network_access,
                                     paused_waiting, pictures_left, queue_busy, queue_state)
from .desktop_runtime import launcher_root, materialize_source
from .download_settings import Probe, read as download_preferences, speed_text
from .launcher_settings import Store, default_language
from .launcher_copy import ACTION_COPY, Phrase, follow_language, size_text
# The installer's model phases as an environment-only first install names them (no model is downloaded there).
ENV_ONLY_PHASES = {'Install components in parallel': ('Install components', '安装组件'),
                   'Install with space saver': ('Install components (space saver)', '安装组件（极限省空间）')}
from .launcher_terminal import Tail
from .model_status import FAMILIES, NAMES
from .connection import Watch
from .model_guidance import (package_instructions, video_instructions, runtime_packages_supported, download_view,
                             export_download_list, DownloadListError, DOWNLOAD_COPY,
                             image_download_view, export_image_download_list, IMAGE_COPY)
from .setup_progress import DownloadStall, LineHold, ModelLine, progress_text
from .terminal_ui import clean, duration
from .model_upgrade import TARGET
from .runtime_alias import checked_real_path

# Background launcher release checks while the window stays open.
CHECK_SECONDS = 30 * 60
MODEL_FILE_MISSING = r'Missing or incomplete bundled file: models/|Bundled model file has incorrect size: '     # how a start of an offline installation ends (portable.verify)
AHEAD_SECONDS = 2           # from a quiet window to the page service being loaded ahead (Session._service_ahead)
SETTLE_SECONDS = 60
LAUNCH_ENDS = 10             # closing waits this long for it: whether the new version opens decides what the open pages are told
LAUNCH_SECONDS = .05        # the window waits this long for the start of a new version, and then looks again at its next tick
# A dismissed update stays closed until the launcher is opened again (the state is in memory only);
# a newer release reminds at once.
SNOOZE_SECONDS = 365 * 24 * 3600
DOWNLOAD_STOP_QUIET_SECONDS = 2.   # a model download that stops this soon needs no word about it
IMAGE_FILES_SECONDS = 2.           # how old the reading of an image model's files may be when the window draws
DOWNLOAD_STOP_SECONDS = 45         # an image model's own end may take 30
QUEUE_POLL_SECONDS = 3
VERSION_WAIT_SECONDS = 15   # how long a version switch waits for the first answer about the queue


_last_logged = [None]


def log_error(trace, root=None):
    """Keep every launcher failure on disk, errors/launcher-<ns>.log, so one that is dismissed or never read still leaves a trace.

    Returns the file, or None when the same failure was just written (a refresh that fails every tick) or the disk refuses.
    """
    text = plain_text(trace)
    if not text or text == _last_logged[0]:
        return None
    try:
        path = Path(root or launcher_root()) / 'errors' / ('launcher-' + str(time.time_ns()) + '.log')
        io_path(path.parent).mkdir(parents=True, exist_ok=True)
        io_path(path).write_text(text, encoding='utf-8')
    except OSError:
        return None
    _last_logged[0] = text
    return path
RECEIPT_POLL_SECONDS = 5
EXIT_AGAIN = 30 * 60         # an exit this soon after FreeVideo was started again for another one is not followed by a third start


# package_cleanup.failure_reason codes; the raw error stays in the details.
ARCHIVE_FAILURES = {
    'changed': ('The file changed after the check, so it was kept.', '文件在检查后有改动，已保留。'),
    'busy': ('An installation or a video is in progress. Try again when it finishes.', '有安装或生成正在进行，完成后可以再删除。'),
    'in-use': ('Another program is using it, or this account does not have permission to delete it.', '正被其他程序使用，或当前账户没有删除权限。'),
    'failed': ('It could not be deleted. Check again; if it happens again, use "Report a problem".',
               '未能删除。请重新检查；如果再次出现，请点击“提交问题”。'),
}
# Storage cleanup by package_cleanup.failure_reason code.
CLEANUP_FAILURES = {
    'changed': ('Cleanup stopped because files changed after the check. Check again, then clean.',
                '检查之后文件有变化，清理已停止。请重新检查后再清理。'),
    'busy': ('An installation or a video is in progress. Try again when it finishes.', '有安装或生成正在进行，请在完成后再清理。'),
    'in-use': ('Cleanup could not finish: some files are in use by another program, or this account cannot delete them. '
               'Close the programs using them, then check again.',
               '清理未完成：部分文件正被其他程序使用，或当前账户没有删除权限。请关闭正在使用它们的程序，再重新检查。'),
    'failed': ('Cleanup could not finish because of an unexpected error. Check again; if it happens again, use '
               '"Report a problem".', '清理因意外错误未完成。请重新检查；如果再次出现，请点击“提交问题”。'),
}
# Report exports that failed for a reason the user can act on; anything else keeps its own words.
EXPORT_FAILURES = {
    'exists': ('A file with this name already exists. Choose another name.', '已有同名文件，请换一个文件名。'),
    'permission': ('This folder cannot be written to. Choose another folder.', '该文件夹无法写入，请选择其他文件夹。'),
    'in-use': ('The existing file is open in another program or is read-only, so it was not replaced. '
               'Close that program, or choose another name.',
               '原文件正被其他程序打开或为只读，未被替换。请关闭该程序，或换一个文件名。'),
    'disk': ('Not enough disk space. Free up space, then export again.', '磁盘空间不足，请释放空间后再导出。'),
    'pack': ('The report could not be prepared. Free up disk space and try again, or use "Copy details" and paste them into the issue.',
             '报告未能生成。请释放磁盘空间后再试，或改用“复制详情”，把内容贴到问题里。'),
    'other': ('The report could not be saved. Choose another folder, or use "Copy details" and paste them into the issue.',
              '报告未能保存。请换一个文件夹，或改用“复制详情”，把内容贴到问题里。'),
}


def report_target(path):
    """The file to write and whether the save dialog already asked about that name.

    The collector accepts a name only when Path.suffix is .zip, so the same test decides here: a name such as
    '.zip' (no stem) or 'report.zip.' ends in the letters but not in the suffix, and is extended like any other."""
    path = str(path)
    if Path(path).suffix.lower() == '.zip':
        return path, True
    return path + '.zip', False


def export_reason(error):
    """The EXPORT_FAILURES key for an export error, or '' when its words are the only explanation."""
    import errno
    code, winerror = getattr(error, 'errno', None), getattr(error, 'winerror', None)
    if isinstance(error, FileExistsError):
        return 'exists'
    if code in (errno.ENOSPC, getattr(errno, 'EDQUOT', None)) or winerror in (39, 112):
        return 'disk'
    if isinstance(error, PermissionError) or code in (errno.EACCES, errno.EPERM, errno.EROFS):
        return 'permission'
    return ''



def _lan_password():
    # Resolved per call: the access module is optional and may be absent.
    return importlib.import_module('.lan_password', __package__)


@lru_cache(maxsize=4)
def _qr_rows(text):
    from .qr_code import encode
    try:
        return [''.join('1' if cell else '0' for cell in row) for row in encode(text)]
    except ValueError:
        return []


# Why an install step stopped and what is kept: network, disk space, permission.
STEP_CAUSES = (
    (r'No space left|Not enough disk space|not enough space on the disk|(?<!Host is down \()os error 112\b|磁盘空间不足|ENOSPC|disk[ -]full',
     ('The disk is full. The downloaded files are kept; free some space and the retry continues from where it stopped.',
      '磁盘空间不足。已下载的文件都已保留，腾出空间后重试会从中断处继续。')),
    (r'Permission denied|Access is denied|EACCES|EPERM|read-only file system',
     ('This account cannot write to the install location. Make sure it can, then try again; the downloaded files are kept.',
      '当前账户没有写入安装位置的权限。请确认可以写入后重试，已下载的文件会保留。')),
    (r'connection (reset|refused|aborted)|timed? ?out|Could not fetch|Temporary failure in name resolution|Name or service not known|getaddrinfo|URLError|SSL',
     ('The network connection was interrupted. The downloaded files are kept, and the retry continues from where it stopped.',
      '网络连接中断。已下载的文件都已保留，重试会从中断处继续。')),
)

BUSY_KEYS = ('busy_switch', 'busy_download', 'busy_install', 'busy_import', 'busy_cleanup', 'busy_update')


# Texts a function gave only in Chinese (no English to look the pair up by); Session.both notes them, tests read it.
CHINESE_ONLY = set()

class VersionSwitchFailed(Exception):
    """Going to another version stopped; `reason` is a short word the page can show. `short`: for 'disk', the bytes
    still to free as the download itself counted them (0 when not known)."""
    def __init__(self, reason, short=0, exception=None):
        super().__init__(reason)
        self.reason, self.short = reason, int(short or 0)
        self.exception = exception      # the name of the error behind it, where the update client kept one


def _switch_reason(error):
    """The short word the version page and the launcher have a sentence for; anything else keeps its own name."""
    import errno
    from . import windows_blocked
    from .launcher_update import LauncherStartBlocked
    # A file only in use or refused for now (RETRYABLE) says nothing about security software, unless it was the start itself.
    if isinstance(error, LauncherStartBlocked) or getattr(error, 'winerror', None) in windows_blocked.REASONS.keys() - windows_blocked.RETRYABLE:
        return 'security'
    if getattr(error, 'errno', None) == errno.ENOSPC or getattr(error, 'winerror', None) == 112:
        return 'disk'
    from .launcher_update import _file_kind
    kind = _file_kind(error)
    if kind in ('in-use', 'denied'):
        return kind
    reason = getattr(error, 'reason', None) or str(error) or type(error).__name__
    return {'connection': 'network', 'threat': 'security'}.get(reason, reason)


# Reasons a switch that failed has a sentence of its own for (Main.qml backFailure).
SWITCH_WORDED = ('disk', 'busy', 'downloads_running', 'network', 'security')


def _free_bytes(folder):
    try:
        return disk_space.free_bytes(folder)
    except OSError:
        return 0


def _recorded_source(selected):
    """The engine source the installation in `selected` names now (installed_files.recorded), or None."""
    engine = (selected or {}).get('engine') if isinstance(selected, dict) else None
    if not engine:
        return None
    from . import installed_files
    try:
        return (installed_files.recorded(engine, selected.get('root')) or {}).get('source')
    except (OSError, ValueError, TypeError, KeyError):
        return None


class Beside:
    """Work that the window does not wait for: done(seconds) whether it is over, then result(), which raises what it raised."""

    def __init__(self, work):
        self.error = None

        def run():
            try:
                work()
            except BaseException as error:      # noqa: BLE001 - it is raised again where it is asked for
                self.error = error
        self.thread = threading.Thread(target=run, name='freevideo-update-launch')
        self.thread.start()

    def done(self, seconds=0):
        self.thread.join(seconds)
        return not self.thread.is_alive()

    def result(self):
        if self.error is not None:
            raise self.error


class Session:
    opened = None              # (server, selection, state) of the FreeVideo this launcher started, as last seen open
    back_version = ''          # the older version that waits for a video (action_notice back_waits)
    back_asked = 0.0           # when an older version's wish to go back to it was last looked for
    lan_switched = None        # when the LAN access switch was used here, until it is saved
    # A launcher started from an offline package (portable_launcher.PortableSession).
    bundled = False
    # Update flow defaults; __init__ starts each launcher session from these.
    update_snoozed = {}
    # Going back to the previous version: a switch in progress, and whether this build was noted in the ledger.
    version_switch = None
    version_switch_cancel = None
    models_there = None      # {(engine, version, package): (when, _models_there)}
    version_refused = None   # {direction, reason} of a switch that something running held back, until that has ended
    version_waiting = None   # (direction, deadline, revision) of a switch asked for before the queue was known
    version_noted = False
    updates_chosen = False   # the person set updating by itself since this start: what ran before no longer stops it
    switching_from = None     # the version this one takes over from after its file was opened by hand (update_rollback.ask_switch)
    switch_tries = 0
    # Model folders this session leaves out of the check because they held too much to check (never saved).
    skipped_model_folders = ()
    skip_check_ran = False  # the check started with skipped folders has been seen running
    # The "Reuse models" folder the Models page brings into view with its Remove focused (from a crowded-folder card).
    focus_model_folder = ''
    update_intent = None
    update_source = 'launcher'
    update_waiting = update_restarting = False
    update_launch = None        # the start of the new version, while it is under way (Beside)
    stops_for_update = False    # closing to put an update in: the open pages are told before the service ends
    switch_stopped = False      # its service was stopped for a switch of versions
    update_waits_since = None   # when an update began to wait for the model download to stop, None while it does not
    update_hold = False
    update_background = False   # downloaded by itself for the next start: no bar, nothing restarts
    update_after_failure = False   # taken by itself because this start failed (failed_start_update_due)
    next_start_install = False  # a held, downloaded update is being installed at this start
    updated_at_start = ''  # the version installed at this start (the page says so once)
    update_force = False
    # Windows refused to start the downloaded launcher: how many times so far, when to try again, and the file.
    update_start_failures, update_start_retry_at, update_blocked_path = 0, 0., ''
    engine_updating = engine_autoinstall = reload_expected = resume_pages = fresh_install_session = retry_continues = resume_checked = False
    resume_opened = None
    # #1493: started by an update hand-over; opened afresh by itself after a silent start; that start still to make; tried.
    handed_off = relaunched = relaunch_start = relaunch_tried = False
    # #1505: a start ended because an environment's Python lost the interpreter it forwards to; its one repair was
    # started; that repair's plan installs without a review.
    lost_python_tried = lost_python_install = False
    lost_python_result = ''     # how far the repair after it got: 'checking', 'installing', 'stopped', 'finished'
    lost_python_step = ''
    code_replaced = frozenset()   # the source folders a start that ended on their own code was replaced for
    # A page this launcher opened (it may still be open in the browser when FreeVideo starts again).
    page_opened = False
    # The other ways to open the page still to try (windows_ux.ROUTES), the address they open, and when the page was
    # last opened one of the ways.
    browser_routes_left = ()
    browser_address = browser_tried = None
    # The controller's status and address when an engine update began (its inspection replaces the state): what a
    # wait for a running video goes back to.
    engine_update_from = None
    browser_wait = queue_state = queue_thread = bridge = None
    # Setup that stopped for a running job and continues by itself once the queue is empty.
    setup_job_wait, setup_job_tries = False, 0
    foreign_state = foreign_thread = None
    clients_polled = queue_polled = foreign_polled = receipt_polled = beside_polled = resume_until = resume_polled = bridge_polled = 0.
    beside_seen = None
    bridge_pending = False
    _ahead_at = None        # when the page service begins to load beside the window (_service_ahead)
    update_moved = False   # Update was pressed in a Mac app that was moved while it runs: the window says what to do
    bridge_written = (0., None)
    update_checked = 0.
    settle_at = None
    page = 'comfy'
    selected = installed_versions = engine_identity = bundled_identity = None
    release_details = None
    # The picture or video above the release notes: verified copies in the launcher's folder. The update's file is
    # fetched while it is on offer; the version in use's only once its notes are opened.
    release_media = None
    release_media_wanted = False
    adaln_thread = adaln_result = adaln_found = None
    adaln_polled = 0.
    lan_synced = 0.
    adaln_hidden = adaln_retry = False
    # The source whose earlier copies were removed once ComfyUI ran it.
    old_versions_retired = None
    archives_busy = False
    action_notice = ''
    away_form, away_disk = None, ''            # what the location page showed when the disk of the installation was found away, and that disk
    away_times = 0             # how often it was, so that an answer about an earlier time is not taken for this one
    image_engine_probe, image_engine_clicked = None, False
    # The report form opened last: (key, when). The same report is not opened again within REPORT_COOLDOWN.
    report_opened = ('', 0.)
    _card_read, _card = False, None             # _read_card: graphics_card.read's answer
    pending_update = None
    pending_check = None
    upgrade = image_installer = h3_installer = prompt_installer = None
    model_switch = None
    language = 'en'
    # Raised when the app asks for the launcher (adding the video model); the window comes to the front once per raise.
    attention = 0
    add_video_seen = None
    not_packages = ()          # (file name, kind) of what was dropped as an offline package and is none
    video_waits = False        # the video model's installation was pressed while another model downloads: it is planned after that

    _look = (None, {})         # (the thread that looks, what it has asked so far): one_look
    aside = None               # launcher_aside.Aside once the window is there: what it shows of the disk is asked beside it

    def __init__(self, source=None, *, controller=None, store=None, updater=None, smoke=False, unattended=False):
        from .offline_packages import Importer
        from .installation_cleanup import Cleaner
        from .model_upgrade import ModelUpgrade
        self.cleaner = Cleaner()
        self.importer = Importer()
        self.imported_batch = None
        self._beside = {}               # the long questions put once (beside)
        self.restoring = False          # an import that brings an installation's own files back, and then opens it
        self.other_package = False      # the package chosen for that was not the one the installation was made from
        self.import_retry = None
        self.first_use_run = False
        self.offline_review_page = None
        self.source = Path(source or materialize_source())
        self.controller = controller or Controller(self.source)
        self.upgrade = ModelUpgrade(self.source, address=self.service_address)
        self.model_switch = None
        self.package_count = (None, dict(count=0, usable=[], incomplete=[]))
        self.store = store or Store(launcher_root())
        saved = self.store.read()
        home = Path(os.environ.get('USERPROFILE') or os.environ.get('HOME') or launcher_root().parent)
        self.form = dict(comfy='', destination=str(home / 'FreeVideo'), engine='', python='',
                         url='http://127.0.0.1:8188', models='', model_dirs=[], model_method='auto', environment_method='auto',
                         separate=False, repair=False, new_comfy=True, offline_runtime='', offline_models=[], imported_dirs=[],
                         imported_archives=[], kept_archives=[], sampling_caches=not saved.get('installation'),
                         image_model=False, prompt_model=False, prompt_hint_dismissed=False,
                         install_model='video', install_image='h3')
        self.form['lan_access'] = self.form['lan_moved'] = False
        self.form.update({k: v for k, v in saved.items() if k in self.form})
        if 'imported_dirs' not in saved and self.form['offline_models']:       # saved by a version that did not tell them apart
            from .offline_packages import package_model_dirs
            folders = [folder for root in self.form['offline_models'] for folder in package_model_dirs(root)]
            self.form['imported_dirs'] = list(dict.fromkeys(folders + [plain(resolved(folder)) for folder in folders]))
        if 'environment_method' not in saved and self.form['offline_runtime']:
            self.form['environment_method'] = 'manual'
        if self.form['model_method'] == 'reuse':
            self.form['model_method'] = 'manual' if self.form['offline_runtime'] else 'auto'
        if not runtime_packages_supported():
            self.form.update(environment_method='auto', offline_runtime='')
        self.form['engine'] = os.environ.get('FREEVIDEO_HOME') or self.form['engine']
        if saved.get('comfy') and 'new_comfy' not in saved:
            self.form['new_comfy'] = False
        # A new installation follows the system language ('auto'); the language key's first item.
        self.language = saved['language'] if 'language' in saved else 'auto'
        # The language in the settings file as last read or written here: the web page's settings write the same file, and a
        # different value there means it was changed on the page (a choice made here is written at once).
        self._language_seen = saved.get('language')
        self.selected = saved.get('installation')
        self.repair_request = None
        self.saved_setup = saved.get('setup', {})
        self.page = 'comfy'
        self.token = ''
        self.error = ''
        self.field_error = {}
        self.lan_programs_failed = ''
        self.lan_programs_seen = ''     # the installation whose programs were last seen allowed
        self.notice = ''
        self.offline_picked, self.connection = False, Watch()
        self.action_notice = ''
        self.pending_update = None
        self.pending_action = None
        self.pending_imports = []
        self.pending_check = None
        self.report = dict(status='idle', path='', error='')
        self.report_record = b''   # the generation records last shown before an export
        self.report_draft = None    # the packed report being read before it is saved
        self.report_drafts = []     # every one made, removed when the launcher closes
        self.compatibility = dict(available=False, level=0, automatic=False)
        self.probe = Probe()
        self.tail = Tail()
        self.first_use_failure_shown = False
        self.log_source = None
        self.model_groups = []
        self.image_installer = self.h3_installer = self.prompt_installer = None
        from .launcher_video_models import Watcher
        self.other_videos = Watcher()       # the video models that run in a process of their own, here or not
        self.image_files = {}               # the last reading of each image model's files (_image_files)
        self.download_export = self.download_error = self.download_error_key = ''
        self._download_view = None
        # 'image' opens the image model's own list, which needs no file check; any other value is the video list.
        self.download_scope = 'video'
        self._image_download_view = None
        self.browser_attempted = False
        self.browser_url = None
        self.port_notice_url = None
        self.browser_error = ''
        self.pending_link = None  # ('plugin', id) or ('code', code) from a freevideo:// link, opened once ready
        # What the opened page reported about loading FreeVideo (web/health.js).
        from .page_check import PageCheck
        self.page_check = PageCheck()
        self.browser_opened = None
        self.page_error = ''
        self.unattended = unattended        # FreeVideo.exe /S: no page is opened and no update starts (unattended.py)
        self.restarting = ''                # the person asked FreeVideo to restart: 'stop' until it has ended, 'start' until it runs again
        self.exit_handled = None            # the record of the exit that was looked at last
        self.exit_started = None            # when FreeVideo was last started again after it had ended by itself
        self.started = None
        self.closing = False
        self.archives_busy = False
        self.archives_from_dialog = False
        self.archives_thread = self.archives_result = self.archives_deleting_offer = None
        self.archives_failures = []
        self.archives_retry_dialog = False
        self.archives_prompt_offer = None
        self.archives_freed = 0
        self.archives_toast_until = 0.
        self.smoke = smoke
        self.reported_setup = None
        # An explicit update continues from tick() through update_intent:
        # 'check', 'launcher' or 'engine'. Other defaults are class attributes.
        self.update_snoozed = {}
        self.installed_versions = {}
        # Before this start binds the engine to this build's source, the installation still names the source of the
        # build that ran here last: on a build's first start that is where it came from (update_rollback.note_replaced).
        replaced = _recorded_source(self.selected)
        self.network_address = self.take_network_address()
        if self.controller.restore(dict(saved, engine=self.form['engine'])):
            self.remember(self.controller.selection, persist=False)
            self.page = 'launcher'
            if not smoke:
                self.keep_network_address()
        elif self.selected and self.away(True):
            self.disk_is_away()
        elif self.saved_setup.get('status') in ('running', 'failed', 'cancelled'):
            self.page = 'progress'      # also of one that goes into another folder, the old one being gone
        elif self.selected and not io_path(self.selected['engine']).is_dir():
            self.disk_is_away()
        self.updater = updater
        if updater is None and not smoke:
            from .launcher_update import current_build, UpdateClient
            identity = current_build()
            if identity:
                self.updater = UpdateClient(identity, launcher_root(), language=self.language)
                self.updater.making = self._makes_videos
                from . import launcher_update
                launcher_update.connection = lambda: launcher_update.connection_of(self.engine_root)
                launcher_update.settings_file = lambda: launcher_update.settings_file_of(self.engine_root)
        candidate = None
        if self.updater and not smoke:
            try:
                self._keep_to_version(self.updater.current)     # before an update that waited for this start goes in
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
        if self.updater and not smoke and not unattended:
            from .launcher_settings import auto_update_setting
            from .launcher_update import manual_install, next_start_candidate, next_start_unasked
            # One downloaded by itself waits while automatic updates are turned off.
            candidate = next_start_candidate(self.updater.root, self.updater.available,
                                             automatic_on=auto_update_setting()['on'])
            # Going back from that version, or an install done by hand, leaves the note alone.
            if candidate and (candidate.get('product_version') == self.rollback_skipped()
                              or manual_install(self.updater.current, self.updater)):
                candidate = None
        if candidate and not self.updater.busy:
            # Held update: download it again (a verified file is reused) and install before the engine starts.
            self.next_start_install = True
            self.update_intent, self.update_source, self.update_hold = 'launcher', 'start', False
            self.updater.run('download', candidate, **({'background': True} if next_start_unasked(self.updater.root) else {}))
        elif self.updater and not self.updater.busy and not unattended:
            self.updater.run('check')
        if self.updater and replaced and not smoke:
            from . import update_rollback
            try:
                update_rollback.note_replaced(self.updater.root, self.updater.current, replaced)
            except (OSError, ValueError, TypeError, KeyError):
                pass
        self.update_checked = time.monotonic()
        if self.updater and not smoke:
            # A restart from an explicit update finishes by updating the engine.
            # Check now so the engine reminder does not flash first, and keep
            # checking briefly in case the previous launcher writes late.
            self.resume_until = time.monotonic() + 20
            self._check_resumed(time.monotonic())
            self._note_relaunch()
        if controller is None and not smoke:
            from .launcher_bridge import create
            try:
                self.bridge = create(launcher_root())
                self.controller.update_bridge = self.bridge
            except (OSError, ValueError) as error:
                # Only updates started from the web page are lost; the launcher still opens.
                self.bridge = None
                print('Launcher bridge unavailable: %s' % type(error).__name__, file=sys.stderr)
        if self.form['environment_method'] == 'manual' and self.form['offline_runtime'] and not controller:
            root = io_path(self.form['offline_runtime'])
            if (root / 'portable.json').is_file():
                self.activate_offline(root)
        self.inspect_compatibility()

    # An installation that Windows signing out or restarting stopped goes on by itself once the launcher is open again
    # (the plan was agreed to before; completed files are kept and checked). A little after opening, so a computer just
    # started is not asked for its disk and network at once.
    RESUME_DELAY = 20.

    def _resume_interrupted_setup(self):
        if self.resume_checked:
            return
        if self.resume_opened is None:
            self.resume_opened = time.monotonic()
        if time.monotonic() - self.resume_opened < self.RESUME_DELAY:
            return
        self.resume_checked = True
        if (self.smoke or self.page != 'progress' or self.saved_setup.get('status') != 'running'
                or self.saved_setup.get('action') != 'install' or self.selected or self.task_busy()):
            return
        self.persist()
        self.controller.run('inspect', self.setup_values(self.repair_request or self.form))
        self.retry_continues = True
        self.started = time.monotonic()
    MEMORY_POLL = 5.
    memory_polled, memory_tries, memory_request = 0., 0, None

    def _continue_when_memory_is_free(self, row, busy):
        """An installation that stopped on its memory budget waits as paused (the card says so) and goes on by itself once the
        free memory it named is there: downloaded files are kept and the plan agreed to stands, as in a retry."""
        if busy or self.smoke or self.memory_tries >= 5 or row.get('action') != 'install' or row.get('status') != 'failed':
            self.memory_request = None
            return
        found = re.search(r'Installation crossed its RAM budget.*?At least ([\d.]+) GiB of RAM must be free',
                          str(row.get('error') or ''), re.S)
        # Only the request that stopped goes on: the card must still be what the person sees, and the form as it was.
        request = json.dumps(self.form, sort_keys=True, default=str)
        if not found or self.page != 'progress':
            self.memory_request = None
            return
        if self.memory_request is None:
            self.memory_request = request
        if request != self.memory_request:
            return
        now = time.monotonic()
        if now - self.memory_polled < self.MEMORY_POLL:
            return
        self.memory_polled = now
        from .system import effective_available
        if effective_available() >= float(found.group(1)) * 2**30:
            self.memory_tries += 1   # a few times, so a budget the machine keeps missing does not loop
            self.persist()
            self.controller.run('inspect', self.setup_values(self.repair_request or self.form))
            self.retry_continues = True
            self.started = time.monotonic()

    def t(self, en, zh, values=None):
        """The interface text for a pair in the interface language ({name} placeholders filled from values)."""
        from .i18n import tr
        return tr(en, zh, self.ui_language(), values)

    def folder_name_problem(self, found):
        """The line under a folder field for a name Windows refuses; the texts match windows_names.message, which
        a test compares, and are written out here so the language files collect them."""
        kind, number, character = found
        if kind == 'reserved':
            return self.t('Folder name {number} in the path is a name Windows reserves for devices (such as CON, NUL or COM1). '
                          'Choose another folder.',
                          '路径中的第 {number} 个文件夹名是 Windows 为设备保留的名称（例如 CON、NUL、COM1）。请另选一个文件夹。',
                          {'number': number})
        if kind == 'ending':
            return self.t('Folder name {number} in the path ends with a space or a dot, which Windows does not allow. '
                          'Choose another folder.',
                          '路径中的第 {number} 个文件夹名以空格或句点结尾，Windows 不允许这样的名称。请另选一个文件夹。',
                          {'number': number})
        if character:
            return self.t('Folder name {number} in the path contains "{character}", which Windows does not allow. '
                          'Choose another folder.',
                          '路径中的第 {number} 个文件夹名含有 Windows 不允许出现在文件夹名中的“{character}”。请另选一个文件夹。',
                          {'number': number, 'character': character})
        return self.t('Folder name {number} in the path contains a control character, which Windows does not allow. '
                      'Choose another folder.',
                      '路径中的第 {number} 个文件夹名含有 Windows 不允许出现在文件夹名中的控制字符。请另选一个文件夹。',
                      {'number': number})

    def location_problem_text(self, found, disk=''):
        """The line under a folder field for a folder nothing can be installed in (installed_files.location_problem)."""
        if found == 'away':
            return self.t('"{name}" is not connected. Connect it to continue.', '“{name}”没有连接，请接上这块硬盘。',
                          {'name': disk})
        if found == 'number-sign':
            return self.t('The installation path cannot contain "#". Choose another folder.',
                          '安装位置的路径里不能有“#”，请换一个文件夹。')
        if found == 'fat32':
            return self.t('This disk is formatted as FAT32, which cannot hold model files larger than 4 GB. Choose another disk.',
                          '这块磁盘的格式是 FAT32，放不下 4 GB 以上的模型文件。请换一块磁盘。')
        if found == 'refused':
            return self.t('FreeVideo cannot create files in this folder. Choose another folder.',
                          'FreeVideo 不能在这个文件夹里新建文件，请换一个文件夹。')
        return ''

    def location_problem(self, now=False):
        """What is wrong with the folder on the location page, said there while another can be chosen. Read off the
        interface thread and again from time to time, as a disk may be slow to answer or be changed; now=True: at once."""
        if self.page != 'comfy':
            return ''
        if self.away_form == self.form and not now:
            return self.location_problem_text('away', self.away_disk)        # until _disk_is_back finds it there
        new, engine, destination = self.form['new_comfy'], self.form['engine'].strip(), self.install_location()
        def read():
            gone = self.away(self.away_form == self.form)
            if gone or not new:
                return 'away' if gone else '', gone
            return installed_files.location_problem(engine or installed_files.chosen(destination)[1]), ''
        try:
            found = read() if now else disk_space._cache.get(('location', engine, destination), read) or ('', '')
            if not found[0] and new and self._place_refused((engine, destination), now):
                found = 'refused', ''
            return self.location_problem_text(*found)
        except (OSError, RuntimeError, ValueError):
            return ''       # said by the step that uses the folder

    _place_tried = None     # (engine, destination) that a person chose, or that refused new files: while it is shown it is tried
    _place_times = 0

    def _place_refused(self, place, now):
        """Whether nothing can be written in the chosen place (installed_files.refused). That makes folders for a moment, so it is
        only tried for a folder that somebody chose, when the installation is asked for, and again while the answer was no."""
        if now:
            self._place_times += 1          # an answer from before does not count any more
        elif self._place_tried is None or self._place_tried[:2] != place:
            return False
        times = self._place_times

        def tried():
            return installed_files.refused(place[0] or installed_files.chosen(place[1])[1], lambda: times == self._place_times)
        found = tried() if now else disk_space._cache.get(('refused', *place, times), tried)
        if found is not None and times == self._place_times:
            self._place_tried = (*place, found) if found else None
        return bool(self._place_tried and self._place_tried[2])

    def _place_done(self):
        """No folder is tried any more, and one that is being tried is left as it was: nothing of a trial stays when the window closes."""
        self._place_times, self._place_tried = self._place_times + 1, None
        installed_files.settled(2)

    def away(self, installed):
        """The name of the disk that is not there (disk_space.away) under the installation in use, or under the folders
        the location page shows; '' when it is there."""
        folders = ([self.selected.get('engine'), self.selected.get('root')] if installed and self.selected else
                   [self.form['engine'].strip(), self.install_location()])
        return next(filter(None, map(disk_space.away, filter(None, folders))), '')

    def own_model_folders(self):
        """The folders of models to use again that the person chose. Those that importing offline packages added are used just as well,
        but are inside FreeVideo's own folder: the window names the packages instead."""
        imported = self.form.get('imported_dirs') or ()
        return [folder for folder in self.form.get('model_dirs') or () if folder not in imported]

    def model_folders_away(self):
        """The folders of models to use again whose disk is not there: they are left out of the check, and their models would
        be downloaded once more."""
        folders = tuple(self.own_model_folders())
        return folders and disk_space._cache.get(('models', folders), lambda: [row for row in folders if disk_space.away(row)]) or []

    def disk_is_away(self):
        """The installation cannot be opened, as its disk is not there or its folder is gone: the location page says so, and
        offers another folder. Nothing is forgotten: once the disk is there again, that installation opens (_disk_is_back)."""
        self.away_disk = self.away(True)
        self.away_times += 1
        self.away_form = dict(self.form) if self.away_disk else None
        self.action_notice = 'installation_unavailable'
        self.page = 'comfy'

    def _disk_is_back(self):
        if self.away_form is None or self.controller.busy:
            return
        if self.page != 'comfy' or self.form != self.away_form or not self.selected:
            self.away_form = None       # another folder was chosen
            if self.action_notice == 'installation_unavailable':
                self.action_notice = ''
        elif disk_space._cache.get(('back', self.away_times), lambda: (self.away(True),)) == ('',):
            self.away_form = None
            if self.controller.restore({'installation': self.selected}):
                self.remember(self.controller.selection, persist=False)
                self.action_notice = ''
                self.page = 'launcher'
                self.keep_network_address()

    def chinese(self):
        """Whether text written as an (English, Chinese) pair shows its Chinese: the interface is Simplified Chinese. Other
        languages read their file through t(); functions that only take zh= give them English for now."""
        return self.ui_language() == 'zh-Hans'

    def phrase(self, make):
        """Text that stays on screen: make(t) builds it with t(en, zh), and a language switch rewords it."""
        return Phrase.build(make, self.ui_language())

    def first_use_installing(self):
        """The first start's engine is still installing behind the page (its own process, not a launcher task)."""
        selection = getattr(self.controller, 'selection', None) or {}
        if not selection.get('page_only') or not selection.get('engine'):
            return False
        try:
            from . import engine_install
            return engine_install.read(selection['engine'])['state'] == 'installing'
        except (OSError, ValueError, KeyError):
            return False

    def first_use_failure(self):
        """Why the first start's engine install ended in failure, as the text the failure card reads ('' when it did not).
        The failed step and its exit code come from the install's own output. Without them it names none: the installation
        went away without a word (CUT_OFF, and what is known about its end), or said only how or why it ended."""
        selection = getattr(self.controller, 'selection', None) or {}
        if not selection.get('page_only') or not selection.get('engine'):
            return ''
        try:
            from . import engine_install
            record = engine_install.read(selection['engine'])
            if record['state'] != 'failed':
                return ''
            lines = engine_install.failure_text(selection['engine']).splitlines()
            ending = engine_install.ending(selection['engine'])
        except (OSError, ValueError, KeyError):
            return ''
        if not any(line.startswith('Failed step: ') for line in lines):
            from .failure_details import CUT_OFF, UNKNOWN_STEP
            if record.get('reason') == 'stopped' and not engine_install.says_why(selection['engine']):
                lines[:0] = [CUT_OFF + (', during "%s"' % record['step'] if record.get('step') else ''), *ending]
            else:
                # It says how or why it ended, not which of its steps did not finish: no name is put to it.
                code = str(record.get('reason') or '').replace('exit_', '') or 'unknown'
                lines[:0] = ['Failed step: %s (exit code %s)' % (UNKNOWN_STEP, code), *ending]
        return '\n'.join(lines)

    first_use_continued = False

    def _continue_first_use(self):
        """A first install whose process goes away without a word while the launcher is open (something ended it, or the page
        service that had started it again was stopped) goes on once by itself: started from here, it does not end with the
        page. A step that failed says why on its card instead. A launcher opened later offers to go on (install_continues)."""
        selection = getattr(self.controller, 'selection', None) or {}
        if (self.first_use_continued or self.smoke or self.page not in ('comfy', 'models', 'progress')
                or not selection.get('page_only') or not selection.get('engine') or self.task_busy(downloads=False)):
            return
        from . import engine_install
        record = engine_install.read(selection['engine'])
        if (record['state'], record['reason']) != ('failed', 'stopped') or engine_install.says_why(selection['engine']):
            return
        self.first_use_continued = True
        engine_install.mark_auto(selection['engine'], True)
        try:
            engine_install.start(selection['engine'], selection.get('python'), source=selection.get('source'))
        except OSError:
            pass    # its card says so

    def task_busy(self, downloads=True):
        """Work that must finish before another installation operation starts. downloads=False: a picture model's download is
        no such work, for an update, which stops it itself just before it replaces files (_waits_for_downloads)."""
        return bool(self.controller.busy or self.first_use_installing() or self.importer.busy or self.cleaner.busy
                    or self.archives_busy or self.closing or self.upgrade and self.upgrade.active
                    or self.model_switch or self.engine_updating
                    or self.background_download_busy(downloads))

    def can_manage(self):
        return not (self.task_busy() or self.update_holds())

    def update_working(self):
        """An update is being fetched or put in. Only looking whether there is one touches no file here: it holds nothing back."""
        return bool(self.updater and self.updater.busy and self.updater.operation != 'check')

    def busy_key(self):
        """The notice that names the running operation holding this one back (the plain 'busy' when none stands out)."""
        if self.first_use_installing():
            return 'first_use'
        if self.model_switch or self.upgrade and self.upgrade.active:
            return 'busy_switch'
        if self.background_download_busy():
            return 'busy_download'
        if self.importer.busy:
            return 'busy_import'
        if self.cleaner.busy:
            return 'busy_cleanup'
        if self.controller.busy:
            # Starting FreeVideo, or switching local network access, installs nothing.
            return 'busy' if self.controller.state.get('action') in ('launch', 'connect', 'configure_access', 'stop_engine') else 'busy_install'
        if self.update_intent == 'check' and not self.engine_updating:
            return 'checking_update'
        if self.engine_updating or self.update_intent or self.upgrade and self.upgrade.active or self.update_working():
            return 'busy_update'
        return 'busy'

    def explain_busy(self):
        self.action_notice = self.busy_key()

    def folder_chosen(self):
        """An installation folder has been chosen (engine_root() answers instead of asking for one)."""
        return bool(self.form['engine'].strip() or self.form['new_comfy'] or self.form['comfy'].strip())

    def _repairable(self, folder):
        from . import install_permissions
        try:
            return sys.platform == 'win32' and install_permissions.contained(Path(folder), self.engine_root())
        except Exception:       # noqa: BLE001 - then the key only tries again
            return False

    def one_look(self, look):
        """What the window is given in one go is asked of the disk once: a slow disk would hold the window once per question. Only for
        the thread that looks, and only until it has looked."""
        before, self._look = self._look, (threading.get_ident(), {})
        try:
            return look()
        finally:
            self._look = before

    def engine_root(self):
        whose, known = self._look
        if whose != threading.get_ident():
            return self._find_engine_root(self.form)
        asked = tuple(self.form[name] for name in ('engine', 'new_comfy', 'destination', 'comfy'))
        if asked not in known:
            try:
                form = dict(self.form)
                known[asked] = self.seen(('engine folder', asked), lambda: self._find_engine_root(form))
            except (OSError, ValueError) as error:
                known[asked] = error
        if isinstance(known[asked], Exception):
            raise known[asked]
        return known[asked]

    def _find_engine_root(self, form):
        if form['engine'].strip():
            return Path(plain(resolved(Path(form['engine']).expanduser())))
        if form['new_comfy']:
            return Path(plain(installed_files.chosen(form['destination'])[1]))
        if form['comfy'].strip():
            return Path(plain(installed_files.engine_beside(installed_files.existing(form['comfy']))))
        raise ValueError(self.t('Choose your installation folder first.', '请先选择安装位置。'))

    def seen(self, name, ask):
        """What the disk says: the last answer while the window is drawn (one_look), once there is an Aside. Whatever is decided on it, an
        update begun by itself above all, asks the disk."""
        drawing = self._look[0] == threading.get_ident()
        return self.aside.ask(name, ask) if drawing and self.aside and self.aside.mine() else ask()

    def beside(self, name, ask):
        """The answer to a long question, asked once on a thread of its own while the window goes on; None until it is there."""
        if not (self.aside and self.aside.mine()):
            return ask()
        if name not in self._beside:
            found = self._beside[name] = []

            def run():
                try:
                    found.append(ask())
                except Exception:       # noqa: BLE001 - said in the log; nothing is done on it
                    log_error(__import__('traceback').format_exc())
                    found.append(False)
            threading.Thread(target=run, name='freevideo-beside', daemon=True).start()
        return self._beside[name][0] if self._beside[name] else None

    def acted(self):
        """The person has done something: what the disk said before counts no more."""
        if self.aside:
            self.aside.forget()

    def install_continues(self):
        """The first page's folder holds an installation the person cancelled or that was cut off: its key goes on with it."""
        if self.page != 'comfy' or not self.first_start():
            return False
        from . import engine_install
        try:
            root = self.engine_root()
            return self.seen(('install stopped', str(root)), lambda: engine_install.stopped(root))
        except (OSError, ValueError):
            return False

    def install_location(self):
        """The installation folder the setup page shows: the one that holds the engine and the files folder."""
        if self.form['new_comfy']:
            return self.form['destination']
        files = self.form['comfy']
        return str(Path(files).parent) if files and Path(files).name == installed_files.FOLDER else files

    def installation_engine(self):
        """The engine folder of the installation in use; None before one is chosen."""
        selected = self.selected or self.controller.selection or {}
        engine = selected.get('engine')
        if engine is None and getattr(self.controller, 'fixed_environment', False) is True:
            engine = self.controller.root / 'engine'
        return engine

    def persist(self):
        if self.selected and self.form['comfy'] == self.selected.get('root') and self.form['engine'] == self.selected.get('engine'):
            try:
                self.selected['url'] = local_url(self.form['url'])
                if 'lan_access' in self.selected or self.form.get('lan_access') is True:
                    self.selected['lan_access'] = self.form.get('lan_access') is True
            except ValueError:
                pass  # Save the editable draft while retaining a valid installation.
        self.follow_saved_language()
        # Only with the save of the switch itself: a server command running on this installation stops at once (lan_page.run_open).
        switched, self.lan_switched = self.lan_switched, None
        self.store.write(dict(self.form, lan_switched_at_ns=switched, lan_switched_on=self.form.get('lan_access') is True) if switched else self.form, self.language, self.selected, self.saved_setup)
        self._language_seen = self.language

    def follow_saved_language(self):
        """Take the interface language saved on the web page while the launcher is open, so saving any other setting here
        does not put the old language back. Read before every save and when the window comes to the front; True when the
        language changed."""
        try:
            saved = self.store.read().get('language')
        except (OSError, ValueError):
            return False
        if saved is None or saved == self._language_seen:
            return False
        self._language_seen = saved
        if saved == self.language:
            return False
        self.set_language(saved)
        return True

    def set_language(self, value):
        self.language = str(value)
        if self.updater:
            self.updater.language = self.language
        # Messages already shown are reworded too, not left in the old language until the next failure.
        for name in ('browser_error', 'notice', 'download_error'):
            setattr(self, name, follow_language(getattr(self, name), self.ui_language()))

    def take_network_address(self):
        """Turn an address in the form that other devices reach into this computer's and LAN access: its one address of this
        computer, '' for all of them, None when the form's was this computer's already or is unfinished."""
        try:
            url, lan, host = network_access(local_url(self.form['url']), self.form.get('lan_access'))
            if url == local_url(self.form['url']):
                return None
        except ValueError:
            return None
        self.form.update(url=url, lan_access=lan)
        self.lan_switched = time.time_ns()
        return host or ''

    def keep_network_address(self):
        """An address an earlier version opened to the network without a link is LAN access from here on: saved once, the
        address and the switch together, so a switch turned off later stays off. The launcher then says which link to use."""
        if self.network_address is None or not self.selected:
            return
        self.network_address, self.form['lan_moved'] = None, True
        self.persist()

    def remember(self, selection, persist=True):
        self.selected = dict(selection)
        self.form.update(comfy=selection['root'], engine=selection['engine'],
                         python=selection.get('python') or '', url=selection['url'],
                         separate=selection.get('separate', False), new_comfy=False, repair=False)
        self.form['lan_access'] = selection.get('lan_access') is True
        if persist:
            self.persist()

    def edit(self, key, value):
        if key == 'model_dirs':
            # A changed list of folders starts afresh: nothing is skipped any more.
            self.skipped_model_folders, self.skip_check_ran = (), False
        # A rejected entry stays explained until that field is accepted; the text is in the old
        # interface language after a switch.
        if self.field_error and key in (self.field_error.get('key'), 'language'):
            self.field_error = {}
        if key in ('engine', 'comfy', 'destination', 'new_comfy', 'offline_runtime') and not self.can_manage():
            self.explain_busy()
            return
        if key == 'language':
            # Take a change made on the web page first, so the save below does not read this choice as stale.
            self.follow_saved_language()
            self.set_language(value)
            self.persist(); return
        if key == 'token':
            if self.controller.busy:
                raise ValueError(self.t('Pause installation before changing the token.', '请先暂停安装，再修改 Token。'))
            from .hf_auth import ERROR_EN, ERROR_ZH, validate
            try:
                self.token = validate(str(value))
            except ValueError:
                raise ValueError(self.t(ERROR_EN, ERROR_ZH)) from None
            return
        if key == 'proxy_address':
            # For all downloads of this account; empty goes back to the system's proxy.
            from . import proxy
            before = proxy.chosen()
            try:
                proxy.choose(value)
            except ValueError:
                raise ValueError(self.t('Not a valid address, for example {example}', '地址不对，例如 {example}',
                                        dict(example='http://127.0.0.1:7890'))) from None
            if proxy.chosen() != before:
                self._engine_write(lambda root: self.probe.select(root))        # a download under way takes the new way
            return
        if key in ('speed_limit', 'connections'):
            # Empty for none. Digits typed wide, and a comma before the decimals, are read as meant.
            import unicodedata
            text = unicodedata.normalize('NFKC', str(value)).strip()
            form = r'\d+' if key == 'connections' else r'\d+([.,]\d*)?|[.,]\d+'
            number = None if not text else float(text.replace(',', '.')) if re.fullmatch(form, text, re.ASCII) else 0
            from .download_settings import NotUsable
            try:
                self._engine_write(lambda root: self.probe.set_numbers(root, **{key: number if number is None or number % 1 else int(number)}))
            except NotUsable:
                raise ValueError(self.t('Enter a whole number, 1 or more', '请填写 1 或更大的整数') if key == 'connections' else
                                 self.t('Enter a number above 0', '请填写大于 0 的数')) from None
            return
        if key == 'mirror_address':
            # Asked before the usual sources for model files; empty for none.
            from .download_mirror import Refused
            try:
                self._engine_write(lambda root: self.probe.select(root, mirror=str(value)))
            except Refused as error:
                raise ValueError(self.t('The address cannot contain a user name, a password, "?" or "#"', '地址中不能有用户名、密码、“?”或“#”')
                                 if error.reason == 'more_than_an_address' else
                                 self.t('Enter an address that begins with https://', '请填写 https:// 开头的地址')) from None
            return
        if key == 'lan_every':
            # Every address instead of the one: what typing 0.0.0.0 does.
            return self.edit('url', 'http://0.0.0.0:%d' % (urlsplit(local_url(self.form['url'])).port or 80))
        if key not in self.form:
            return
        if self.controller.busy or self.importer.busy or self.cleaner.busy or self.archives_busy:
            self.explain_busy()
            return
        if key in ('destination', 'engine') and isinstance(value, str) and value.strip():
            found = windows_names.refused(value)
            if found:
                raise ValueError(self.folder_name_problem(found))
            found = key == 'engine' and (installed_files.location_problem(value) or installed_files.refused(value) and 'refused')
            if found:
                raise ValueError(self.location_problem_text(found, disk_space.away(value)))
        if key in ('separate', 'repair', 'new_comfy', 'sampling_caches', 'lan_access', 'lan_moved', 'image_model', 'prompt_model', 'prompt_hint_dismissed'):
            value = bool(value)
        if key == 'url':
            try:
                value = local_url(str(value))
            except ValueError as exc:
                if str(exc).startswith(('Invalid port', 'Port ')):
                    message = self.t('The server port is not valid. Enter a number from 1 to 65535.', '服务端口无效，请填写 1 到 65535 之间的数字。')
                else:
                    message = self.t(
                        'Enter localhost or an IP address of this computer, for example http://127.0.0.1:8188.',
                        '请输入 localhost 或本机的 IP 地址，例如 http://127.0.0.1:8188。')
                raise ValueError(message) from None
        if key == 'environment_method' and value not in ('auto', 'manual'):
            raise ValueError('Unknown environment installation method')
        if key == 'environment_method' and value == 'manual' and not runtime_packages_supported():
            system = 'Mac' if sys.platform == 'darwin' else 'Linux'
            raise ValueError(self.t('The {system} environment is prepared automatically. Import model packages in the next step.',
                                   '{system} 运行环境由安装器自动准备，请在下一步导入模型包。', dict(system=system)))
        if key == 'model_method' and value not in ('auto', 'manual', 'reuse'):
            raise ValueError('Unknown model download method')
        if key == 'install_model' and value not in ('video', 'image'):
            raise ValueError('Unknown model to install')
        if key == 'install_image' and value not in ('h3', 'qwen'):
            raise ValueError('Unknown image model to install')
        if self.form[key] == value:
            return
        if self.importer.state.get('status') == 'review':
            self.importer.state = dict(status='idle', packages=[])
            self.importer.pending = None
            if self.offline_review_page is not None:
                self.page, self.offline_review_page = self.offline_review_page, None
        self.repair_request = None
        self.form[key] = value
        lan_host = self.take_network_address() if key == 'url' else None
        if key == 'lan_moved':
            self.persist()
            return
        if key == 'lan_access':
            self.lan_switched = time.time_ns()
        if key == 'lan_access' and not value:
            self.form['lan_moved'] = False
        if (key in ('url', 'lan_access') and self.selected and not self.form['new_comfy']
                and self.form['comfy'] == self.selected.get('root') and self.form['engine'] == self.selected.get('engine')):
            selected = dict(self.controller.selection or self.selected, url=local_url(self.form['url']),
                            lan_access=self.form.get('lan_access') is True)
            # The one address stays the one while LAN access is off and on again; another typed here takes its place,
            # and only 0.0.0.0 (or its key) opens every one.
            if lan_host is not None:
                selected.pop('lan_host', None)
            if lan_host:
                selected['lan_host'] = lan_host
            lan_host = selected.get('lan_host')
            previous_status = self.controller.state.get('status')
            self.selected = selected
            if key == 'url':
                self.browser_attempted = False
                self.page_opened = False   # asked for by the user: a page opens at once
            self.browser_error = self.error = ''
            self.persist()
            if previous_status == 'open':
                self.controller.run('configure_access', dict(url=selected['url'], lan_access=selected['lan_access'],
                                                              **({'lan_host': lan_host} if lan_host else {})))
            else:
                self.controller.selection = dict(selected)
                self.controller.state = dict(status='ready', selection=dict(selected), engine_update_available=bool(
                    self.controller.state.get('engine_update_available')))
            return
        if key == 'destination':
            # One that is in that folder already is found there (installed_files.chosen).
            self.form.update(new_comfy=True, comfy='')
        if key in ('new_comfy', 'destination', 'comfy'):
            # A remembered installation's engine belongs to that installation;
            # another location installs into its own FreeVideo-engine.
            self.form['engine'] = os.environ.get('FREEVIDEO_HOME') or ''
        if key == 'destination':
            self._place_times += 1
            self._place_tried = (self.form['engine'].strip(), self.install_location(), False)
        if ((key == 'destination' and self.form['new_comfy'])
                or (key == 'comfy' and not self.form['new_comfy'])):
            # Package paths belong to the chosen installation. Keep unrelated
            # user libraries, but stop counting the previous location's packs.
            from .offline_packages import model_packages_at, package_model_dirs
            old = {io_path(folder) for root in self.form['offline_models'] for folder in package_model_dirs(root)}
            if self.form['offline_runtime']:
                old.add(io_path(self.form['offline_runtime']) / 'models')
            self.form['model_dirs'] = [root for root in self.form['model_dirs'] if io_path(root) not in old]
            roots = model_packages_at(value)
            self.form.update(offline_runtime='', offline_models=roots)
            folders = [str(Path(root) / 'models') for root in roots]
            self.form['model_dirs'] += folders
            self.form['imported_dirs'] = [folder for folder in self.form.get('imported_dirs') or () if folder in self.form['model_dirs']] + folders + [
                plain(resolved(folder)) for folder in folders]            # as a folder added later writes them
        self.import_retry = None
        self.cleaner.plan = None
        self.cleaner.state = dict(status='idle', bytes=0, error='')
        self.controller.selection = None
        self.controller.state = dict(status='idle')
        self.download_export = self.download_error = self.download_error_key = ''
        self.browser_attempted = False
        self.page_opened = False   # asked for by the user: a page opens at once
        self.port_notice_url = None
        self.browser_error = self.error = ''
        self.persist()

    def use_disk(self, folder):
        """Move a new installation to another disk, then show the location page to confirm it."""
        if not self.can_manage():
            self.explain_busy()
            return
        if not self.form['new_comfy']:
            return
        self.edit('destination', str(folder))
        self.page = 'comfy'

    def disk_view(self, row, failure):
        """The disk under the chosen location, with other disks to move to (macOS only)."""
        if self.page != 'comfy' and not str(failure.get('kind', '')).startswith('disk'):
            return None
        need = sum(d.get('needed_bytes', 0) for d in row.get('disks', [])) if row.get('status') == 'review' else 0
        folder = self.form['destination'] if self.form['new_comfy'] else self.form['comfy']
        return disk_space.location(folder, need_bytes=need, suggest=self.form['new_comfy'])

    def add_folder(self, folder, imported=False):
        """`imported`: by importing an offline package, not by the person, whose own choice of the same folder counts more."""
        from .local_models import library_roots
        # Saved folders that were deleted since are dropped instead of blocking the new one.
        kept = [p for p in self.form['model_dirs'] if io_path(Path(p).expanduser()).is_dir()]
        own, name = self.own_model_folders(), library_roots([str(folder)])[0]
        folders = library_roots(kept + [folder])
        marked = [path for path in self.form.get('imported_dirs') or () if path in folders and path != name]
        self.form['imported_dirs'] = marked + ([name] if imported and name in folders and name not in own else [])
        self.edit('model_dirs', folders)

    def set_download_scope(self, scope):
        scope = 'image' if scope == 'image' else 'video'
        if scope != self.download_scope:
            self.download_scope = scope
            self.download_export = self.download_error = self.download_error_key = ''

    def prepare_download_list(self):
        if self.download_scope == 'image':
            return
        if self.controller.busy or self.importer.busy or self.cleaner.busy:
            return
        if (self.controller.state.get('plan', {}).get('download_files_verified')
                and self.controller.state.get('status') == 'review'
                and self.download_error_key not in ('unchecked', 'changed')):
            return
        self.error = ''
        self.download_export = self.download_error = self.download_error_key = ''
        self.persist()
        self.controller.run('inspect', self.setup_values(download_list=True))

    def export_downloads(self, folder):
        """The dialog shows a worded error; nothing raises into a traceback."""
        self.download_export = self.download_error = self.download_error_key = ''
        image = self.download_scope == 'image'
        if not image and (self.controller.busy or self.controller.state.get('status') != 'review'):
            self.download_error = self.phrase(lambda t: t('Wait for the file check to finish.', '请等待文件检查完成。'))
            return
        preferences = download_preferences(self.engine_root() / 'download-settings.json')
        try:
            self.download_export = (export_image_download_list(folder, preferences['source'], self._image_location()[0]) if image else
                                    export_download_list(self.controller.state.get('plan', {}), folder, preferences['source']))
        except DownloadListError as error:
            self.download_error_key = error.key
            reason = ('', '')
            if error.key == 'write':
                reason = DOWNLOAD_COPY.get('write_' + error.reason, DOWNLOAD_COPY['write_other'])
                # Session has no log writer; keep the OS detail on stderr, without the user's paths.
                from .failure_details import redacted_launcher_error
                print('Download list export failed (%s): %s' % (error.reason, redacted_launcher_error(error.original_error)),
                      file=sys.stderr)
            texts = dict(DOWNLOAD_COPY, error_changed=IMAGE_COPY['error_changed']) if image else DOWNLOAD_COPY
            self.download_error = self.phrase(lambda t: t(*texts['error_' + error.key]).format(reason=t(*reason)))

    def use_downloaded_folder(self, folder):
        if not self.can_manage():
            self.explain_busy()
            return
        self.add_folder(folder)
        # Even a folder already in the list may have received new downloads.
        self.controller.state = dict(status='idle')
        self.prepare_download_list()

    def downloads_view(self):
        if self.download_scope == 'image':
            zh, decimal_sizes = self.ui_language(), True
            key = (zh, decimal_sizes)
            if self._image_download_view is None or self._image_download_view[0] != key:
                self._image_download_view = (key, image_download_view(zh, decimal_sizes=decimal_sizes))
            return self._image_download_view[1]
        row = self.controller.state
        plan = row.get('plan', {}) if row.get('status') == 'review' else {}
        if not plan.get('download_files_verified', True):
            plan = {}
        zh = self.ui_language()
        decimal_sizes = True
        # Only inputs that affect list content belong here. Disk/progress/notice
        # updates must not replace the QML model or its file delegates.
        key = ('download_files' in plan, plan.get('download_files', []),
               (plan.get('local_models') or {}).get('matches', {}), zh, decimal_sizes)
        if self._download_view is None or self._download_view[0] != key:
            view = download_view(plan, zh, decimal_sizes=decimal_sizes)
            if self._download_view is None or self._download_view[1] != view:
                self._download_view = (deepcopy(key), view)
            else:
                self._download_view = (deepcopy(key), self._download_view[1])
        return self._download_view[1]

    def remove_folder(self, index):
        removed = self.form['model_dirs'][index]
        if removed == self.focus_model_folder:
            self.focus_model_folder = ''
        self.edit('model_dirs', [p for i, p in enumerate(self.form['model_dirs']) if i != index])
        self.edit('offline_models', [p for p in self.form['offline_models']
                                    if io_path(p) / 'models' != io_path(removed)])

    def clear_runtime(self):
        # Detach it from this plan; imported files remain available for reuse.
        self.edit('offline_runtime', '')
        self.edit('environment_method', 'auto')
        self.edit('model_method', 'auto')


    @staticmethod
    def _no_package(path):
        """'launcher' for FreeVideo's own download, 'file' for anything else that is no ZIP, '' for what the import reads."""
        from .offline_packages import is_launcher, not_an_archive
        if is_launcher(path):
            return 'launcher'
        try:
            return 'file' if not_an_archive(path) else ''
        except OSError:
            return ''       # the import says why it cannot be read

    def not_packages_text(self):
        def line(name, kind):
            name = name if len(name) <= 48 else name[:30] + '…' + name[-17:]
            if kind == 'launcher' and self.page == 'comfy':
                # The environment's own page: the choice is on the one before it.
                return self.t('{name} is the FreeVideo installer, not an offline package, and is not needed here. To install online, choose "Back", then "Automatic install".',
                              '{name} 是 FreeVideo 的安装程序，不是离线包，这里用不到。要联网安装，请点“上一步”，再选“自动安装”。', {'name': name})
            if kind == 'launcher':
                return self.t('{name} is the FreeVideo installer, not an offline package, and is not needed here. To install online, choose "Automatic install".',
                              '{name} 是 FreeVideo 的安装程序，不是离线包，这里用不到。要联网安装，请选“自动安装”。', {'name': name})
            return self.t('{name} is not an offline package. Choose the .zip file you downloaded.',
                          '{name} 不是离线包。请选择下载好的 .zip 文件。', {'name': name})
        return '\n'.join(line(*row) for row in self.not_packages)

    def import_packages(self, paths):
        # What is no package is named in a hint, not a failure: the card stays as it was, and packages chosen along with
        # it are imported.
        other = [(path, kind) for path, kind in ((path, self._no_package(path)) for path in paths) if kind]
        self.not_packages = [(Path(path).name, kind) for path, kind in other]
        paths = [path for path in paths if path not in dict(other)]
        if other or self.action_notice == 'not_a_package':
            self.action_notice = 'not_a_package' if other else ''
        if not paths:
            return
        if self.task_busy() or self.update_holds() or self.pending_update:
            self.pending_imports = list(dict.fromkeys(self.pending_imports + list(paths)))
            self.action_notice = 'import_queued'
            return
        self.repair_request = None
        installed = self.offline_installation()
        if installed is not None and layout_name(installed.parent.parent.name) in map(layout_name, CONTAINERS):
            # Packages imported again go next to the environment they complete,
            # never inside the installation.
            destination = installed.parent.parent.parent
        else:
            destination = (Path(plain(resolved(Path(self.form['destination']).expanduser()))) if self.form['new_comfy']
                           else self.engine_root().parent)
        self.importer.start(paths, destination)
        self.import_retry = ('import', list(paths), destination)
        self.imported_batch = None
        self.error = ''

    def offline_archive(self):
        """The environment package this offline installation was put together from, while its ZIP is still where it was."""
        if self.repair_unavailable() != 'offline' or self.offline_installation() is None:
            return None
        for record in reversed(self.form['imported_archives']):
            if record.get('kind') == 'runtime' and record.get('root') == self.form['offline_runtime']:
                try:
                    said = io_path(record['path']).stat()
                except OSError:
                    continue
                if (said.st_size, said.st_mtime_ns) == (record.get('bytes'), record.get('mtime_ns')):
                    return record['path']
        return None

    def offline_consent(self):
        """Written once the licences of this offline installation were accepted, at its first start."""
        return io_path(self.controller.root) / 'engine/portable-consent.json'

    def restore_offline(self, paths):
        """Bring back in place what this offline installation lacks of its environment, then open it."""
        installed = self.offline_installation()
        if installed is None or self.busy_with_files() or self.importer.busy:
            return
        self.remember(self.selected, persist=False)
        self.repair_request, self.error = None, ''
        self.offline_review_page, self.page = 'launcher', 'progress'
        self.import_retry = ('restore', list(paths))
        self.imported_batch, self.restoring, self.other_package = None, True, False
        self.started = time.monotonic()
        self.importer.start(paths, installed.parent.parent.parent, restore=installed)

    def offline_installation(self):
        """The assembled offline installation selected now, or None.

        Once it has run, the setup form names its ComfyUI as an existing one; a
        package imported for it still goes through offline assembly and review.
        """
        runtime = self.form['offline_runtime']
        if not runtime:
            return None
        try:
            runtime = Path(plain(resolved(Path(runtime).expanduser())))
            if not (io_path(runtime) / 'portable.json').is_file():
                return None
            self.engine_root().relative_to(runtime)
        except (OSError, ValueError):
            return None
        return runtime

    def prepare_offline(self):
        """Reuse installed models, packages and libraries before filling gaps."""
        if self.archives_busy:
            return
        libraries = dict(model_dirs=list(self.form['model_dirs'])) if self.form['model_dirs'] else {}
        if self.form['model_method'] == 'auto' and not self.form['offline_models']:
            self.importer.download(self.form['offline_runtime'], self.source, False, **libraries)
        else:
            options = dict(libraries)
            if self.form['model_method'] == 'auto':
                options.update(download_missing=True, sampling_caches=False)
            self.importer.prepare(self.form['offline_runtime'], self.form['offline_models'], self.source, **options)

    def installed_machine(self):
        """machine.json of the installation this form points at; empty before one is ready."""
        try:
            file = self.engine_root() / 'machine.json'
            value = self.seen(('machine', str(file)), lambda: json.loads(file.read_text(encoding='utf-8')))
        except (OSError, ValueError, TypeError):
            return {}
        return value if isinstance(value, dict) and value.get('ready') else {}

    def video_missing(self):
        """The selected installation was set up with MiniMax H3 Image alone (home shows "Add" for the video model)."""
        engine = (self.selected or {}).get('engine')
        if not isinstance(engine, str) or not engine:
            return False
        value = self.installed_machine_of(engine)
        return value.get('ready') is True and none_installed(value)

    @staticmethod
    def installed_machine_of(engine):
        """machine.json of an installation; empty where it cannot be read."""
        try:
            value = json.loads((Path(engine) / 'machine.json').read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            return {}
        return value if isinstance(value, dict) else {}

    def video_lacks(self, now=False):
        """What has to be downloaded before a video can be made ('', 'shared' or 'own', video_needs): with a model of the acceleration
        page nothing, or only what every model reads. The window asks several times a second and never waits: it is told the last
        answer while another is found behind it, and nothing (None) before the first or while it cannot be known. `now`: a key was pressed,
        which needs the answer."""
        if not self.video_missing():
            return ''
        from . import video_needs
        engine, kept = self.selected['engine'], self._lacks

        def ask():
            lacks, last = video_needs.least(engine), self._lacks
            self._lacks = engine, time.monotonic(), last[2] if lacks is None and last and last[0] == engine else lacks
            return lacks
        if now:
            return ask()
        if kept is None or kept[0] != engine:
            kept = self._lacks = engine, None, None if self.installed_machine_of(engine).get('models') else 'own'     # nothing beside: known at once
        if (kept[1] is None or time.monotonic() - kept[1] >= 3) and not (self._lacks_asked and self._lacks_asked.is_alive()):
            self._lacks_asked = threading.Thread(target=ask, name='freevideo-video-needs', daemon=True)
            self._lacks_asked.start()
        return kept[2]

    _lacks = _lacks_asked = None

    def adding_video(self):
        """The model step of an installation with MiniMax H3 Image alone, now with MiniMax H3 Video chosen:
        "Check & continue" plans that installation even while its ComfyUI is open (setup stops it first)."""
        return (self.page == 'models' and self.form.get('install_model') == 'video'
                and none_installed(self.installed_machine()))

    def adding_image(self):
        """The same for the other image model: chosen on the model step of an image-only installation while its
        files are not here. With the files here there is nothing to plan, and the open page is just shown."""
        if self.page != 'models' or not self.image_only_choice() or not none_installed(self.installed_machine()):
            return False
        from .image_gen import image_pack
        choice = self.form.get('install_image')
        return (choice != image_pack.first_choice(self.installed_machine().get('image_group'))
                and not self.image_models_installed().get(choice))

    def installed_form(self, form):
        """The form for work on what is installed (repair, update): an image-only installation keeps its own image
        model and an engine without a model stays one, whatever the model step says now (it defaults to the video model,
        and a card can be clicked without going on)."""
        machine = self.installed_machine()
        if not none_installed(machine):
            return form
        from .image_gen import image_pack
        kept = dict(form, install_model='image', install_image=image_pack.first_choice(machine.get('image_group')))
        if not machine.get('image_group') and (machine.get('engine_only') or sys.platform == 'darwin'):
            # The engine alone (a first start): otherwise a repair would plan the image model, a download nobody asked for,
            # and the one after a lost Python installs without a question. Models added from the page stay as they are.
            kept['only'] = 'engine'
        elif sys.platform == 'darwin':
            # A Mac's setup offers no choice of model (model_choice), so what is installed is named here: without it the
            # check takes the missing video model for work to do, and an update stops there until somebody presses Install.
            kept['only'] = 'image'
        return kept

    def _model_step_asks_as_shown(self):
        """Back at the model step after an update or a repair: "Check & continue" there asks for what the step shows,
        not for what that work named as installed (installed_form)."""
        request = self.repair_request
        if request and (request.get('only') or not request.get('repair')):
            self.repair_request = dict(self.form, repair=True) if request.get('repair') else None

    def model_choice(self, form=None):
        """Whether this setup can install an image model instead of the video model.

        Only a first installation (or one that already has no video model) offers it, on the
        systems that carry MiniMax H3 Image, with the automatic environment.
        """
        form = self.form if form is None else form
        if sys.platform == 'darwin' or form.get('offline_runtime'):
            return False
        machine = self.installed_machine()
        return not machine or none_installed(machine)

    def image_only_choice(self, form=None):
        form = self.form if form is None else form
        return form.get('install_model') == 'image' and self.model_choice(form)

    def first_start(self, page='comfy'):
        """The first page of a new installation: Automatic install or Offline install, and the install location.
        Automatic install sets up the environment alone and FreeVideo opens; with model folders chosen it goes
        on to the model step."""
        return (self.page == page and self.form['new_comfy'] and not self.selected and not self.form['comfy'].strip()
                and self.form['environment_method'] == 'auto' and not self.form['offline_runtime']
                # Imported model packages already made a choice the long pages carry out.
                and self.form['model_method'] == 'auto' and not self.form['offline_models']
                and getattr(self.controller, 'fixed_environment', False) is not True
                and getattr(self.controller, 'first_use_supported', lambda: False)() is True)

    def pick_offline(self, picked):
        """Which of the two cards of the first page is chosen."""
        self.offline_picked = bool(picked)
        self._look_at_connection()

    def needs_connection(self):
        """Model packages are being brought to a computer whose environment is still to be installed, which here comes from
        the internet alone (Linux, Mac): without a connection the packages would be imported for nothing."""
        return bool(not runtime_packages_supported() and self.form['new_comfy'] and not self.selected
                    and (self.first_start() and self.offline_picked or self.page == 'models' and self.form['model_method'] == 'manual')
                    and getattr(self.controller, 'fixed_environment', False) is not True and not self.installed_machine())

    def _look_at_connection(self):
        self.connection.look(self.needs_connection())

    def offline_way(self):
        """Whether the card of a first installation that could not download leads to the offline packages: where there is
        an environment package (Windows), and nothing is installed or imported yet that the change would put aside.
        Only for the installation of the environment alone: the long one downloads models too, and the package holds none."""
        environment_alone = self.first_use_failure() or (
            self.first_use_run and (self.controller.state or {}).get('action') != 'install')
        return bool(runtime_packages_supported() and self.repair_request is None and self.first_start('progress')
                    and environment_alone)

    def start_mode(self):
        """The first start of a new installation: one \"Get started\" with the install location beside it. Anything else
        (an existing folder, an imported environment package, a repair, models to reuse) keeps the long setup pages."""
        return self.first_start() and not self.form['model_dirs']

    def quick_start(self):
        """The model step of a first start left as it came (models to download, the video model, nothing added): the same
        one-click first use as before, the page opening at once. Any other choice there takes the long pages that carry it out."""
        f = self.form
        return (self.first_start('models') and not f['model_dirs'] and f.get('install_model', 'video') == 'video'
                and not f.get('image_model') and not f.get('prompt_model') and f.get('sampling_caches') is not False)

    def first_use_values(self):
        """What the controller needs for a first start: the folder (it derives the engine and files folders itself, but for an
        engine folder chosen under Settings)."""
        values = dict(destination=self.form['destination'], token=self.token, lan_access=self.form.get('lan_access') is True)
        if (self.form.get('engine') or '').strip():
            values['engine'] = self.form['engine']
        # The launcher's own interpreter builds the page environment when it is the version the engine uses; otherwise, and for a
        # packaged launcher, that version is downloaded.
        if not getattr(sys, 'frozen', False) and sys.version_info[:2] == (3, 12):
            values['base'] = sys.executable
        return values

    def image_models_installed(self):
        """Which of the two image models the model step can mark as installed: only an image-only installation asks."""
        if self.page != 'models' or not none_installed(self.installed_machine()):
            return {}
        from .image_gen import image_pack
        found = {}
        for choice in image_pack.FIRST_CHOICES:
            try:
                found[choice] = bool(image_pack.ready(self._image_location()[0], group=image_pack.first_group(choice)))
            except (OSError, ValueError, image_pack.PackError):
                found[choice] = False
        return found

    def setup_values(self, form=None, **extra):
        """Only the visible automatic-setup option can request every quality level."""
        form = self.form if form is None else form
        values = dict(form, token=self.token, **extra)
        if self.skipped_model_folders:
            values['skip_libraries'] = list(self.skipped_model_folders)
        if form.get('only') or self.image_only_choice(form):
            # An image model alone: an automatic download of the engine and the image model, nothing of the video model.
            # Or the engine alone (installed_form): no model at all.
            values.update(only=form.get('only') or 'image', model_method='auto', offline_models=[], sampling_caches=False,
                          image_model=False, prompt_model=False)
            return values
        if (form['model_method'] == 'manual' or
                (runtime_packages_supported() and form['new_comfy']
                 and form['environment_method'] == 'manual')):
            values['sampling_caches'] = False
        return values

    def activate_offline(self, root):
        from .offline_packages import check_runtime_platform
        check_runtime_platform()
        from .portable_launcher import PortableController
        root = Path(plain(root))
        controller = PortableController(root, bundled=self.source)
        values = {'url': self.form['url']}
        selected = self.selected or {}
        # Imported environments must not inherit another installation's LAN access.
        if (selected.get('engine') and Path(plain(resolved(selected['engine'])))
                == Path(plain(resolved(root / 'engine')))):
            values['installation'] = selected
        controller.restore(values)
        # The icon check the opening left for later goes with the controller that is replaced.
        controller.shortcut_due = getattr(self.controller, 'shortcut_due', False) is True
        self.controller.close()
        self.repair_request = None
        self.controller = controller
        self.form['offline_runtime'] = plain(root)
        self.remember(controller.selection)
        self.page = 'launcher'
        self.persist()

    def take_back_offline(self):
        """The folder a check is about to look at holds an installation from offline packages, and the launcher took it for one of
        its own (its settings were lost, or the folder was chosen by hand). A check would only refuse it: it is taken up as what it
        is, at its launch page, or at the model step where it has no video model yet. Whether it was."""
        from .kept_records import offline
        if getattr(self.controller, 'fixed_environment', False) is True:
            return False
        try:
            engine = Path(plain(self.engine_root()))
        except ValueError:
            return False
        if engine.name != 'engine' or not offline(engine.parent):
            return False
        try:
            self.activate_offline(engine.parent)
        except (OSError, ValueError, KeyError, TypeError):
            logging.exception('[FreeVideo] The record of this offline installation cannot be read')
            return False            # the check says what the folder is
        self.form['environment_method'] = 'manual'
        self.persist()
        self.inspect_compatibility()
        self.open_offline_models()
        self.attention += 1
        return True

    def _own_server(self):
        """The process of the FreeVideo this launcher started, or None. An offline package's controller has it one below."""
        if getattr(self.controller, 'owns_server', lambda: False)() is not True:
            return None
        return getattr(getattr(self.controller, 'comfy_controller', None) or self.controller, 'server', None)

    def own_server_open(self):
        """Whether the FreeVideo this launcher started for the selected installation is open. Its state (the address, Stop,
        the links for other devices) is put back where a plan checked meanwhile took its place."""
        running = self._own_server()
        if running is None:
            return False
        if self.controller.state.get('status') not in ('open', 'restart-required'):
            server, selection, state = self.opened or (None, {}, {})
            # Another start of the server that has not opened yet is not the one that was seen open.
            if server is not running or selection.get('engine') != self.selected.get('engine'):
                return False
            self.controller.selection, self.controller.state = dict(selection), dict(state)
        return True

    def action(self, name, accepted=False, *, retry=None):
        if self.action_notice in ('installation_unavailable', 'engine_current', 'start_stopped',
                                  'install_stopped', 'install_goes_on'):
            self.action_notice = ''
        if name == 'stop':
            self.pending_action = None
            if self.action_notice == 'setup_queued':
                self.action_notice = ''
            self.setup_job_wait = False
        if name != 'stop':
            self.setup_job_tries = 0
        if name in ('back', 'setup', 'launcher'):
            self.setup_job_wait = False
        if name == 'setup' and (self.first_use_installing() or self.first_use_failure()):
            self.page = 'progress'   # the first install is running: the Installation page only shows it
            return
        if name in ('primary', 'retry') and self.first_use_installing() and self.page != 'launcher':
            self.explain_busy()   # it is installing already: a click now must not queue a second installation
            return
        if (name in ('primary', 'retry') and self.page != 'comfy' and not self.controller.busy
                and getattr(self.controller, 'fixed_environment', False) is not True and self.away(self.page == 'launcher')):
            # Not an error to read: the page with the folder says which disk it is, and another can be chosen there.
            self.error = ''
            self.disk_is_away() if self.selected else setattr(self, 'page', 'comfy')
            return
        setup_action = (name == 'primary' and self.page != 'launcher'
                        or name == 'retry' and self.retry_kind() != 'launch')
        if setup_action and self.task_busy():
            self.pending_action = (name, accepted, self.page, self.retry_kind() if name == 'retry' else None)
            self.action_notice = 'setup_queued'
            return
        if self.cleaner.busy or self.archives_busy:
            return
        if self.background_download_busy() and (
                name == 'setup' or name == 'update-engine'
                or name == 'retry' and self.retry_kind() != 'launch'
                or name == 'primary' and self.page != 'launcher'):
            return
        # The model download holds the setup lease; launching and opening
        # FreeVideo continue, anything that would start setup waits for it.
        # Retrying a failed start only launches again.
        if (self.upgrade.active or self.model_switch) and (
                name == 'setup' or (name == 'retry' and self.retry_kind() != 'launch')
                or (name == 'primary' and self.page != 'launcher')):
            return
        if self.importer.busy:
            if name == 'stop':
                self.importer.cancelled.set()
            return
        if self.controller.busy:
            if name == 'stop':
                self.restarting = ''
                self.controller.cancel()
            return
        if name == 'stop' and self.first_use_installing():
            self.controller.run('stop_first_use')   # the first install runs behind the page, in a process of its own
            return
        self.error = ''
        if name in ('stop-engine', 'restart-engine'):
            owns = getattr(self.controller, 'owns_server', None)
            if self.restarting and name == 'restart-engine':
                return                  # pressed twice: it is one restart
            if callable(owns) and owns() is True:
                # An update waiting for the video to finish would start the engine again: the user asked for a stop.
                self.setup_job_wait = False
                self.restarting = 'stop' if name == 'restart-engine' else ''
                self.queue_state = None
                self.controller.run('stop_engine', *([True] if self.restarting else []))
            return
        if name == 'primary' and self.importer.state.get('status') == 'review':
            if not accepted:
                return  # The button stays disabled until the plan is accepted.
            self.importer.confirm()
            self.imported_batch = None
            self.started = time.monotonic()
            return
        if name in ('setup', 'launcher', 'launch', 'update-engine'):
            self.repair_request = None
        if name in ('setup', 'launcher', 'back') and self.importer.state.get('status') == 'review':
            self.importer.state = dict(status='idle', packages=[])
            self.importer.pending = None
            if self.offline_review_page is not None:
                self.page, self.offline_review_page = self.offline_review_page, None
        if name in ('setup', 'launcher', 'back', 'repair'):
            # Leaving a failed assembly too: the progress page is the installer's again.
            self.offline_review_page = None
        if name == 'repair':
            # One click instead of Settings › repair switch › Installation › Check:
            # plan a repair of this installation. The review installs it, and
            # setup first stops this launcher's own idle ComfyUI.
            archive = self.offline_archive()
            if archive:
                self.restore_offline([archive])
                return
            if not self.can_repair():
                return
            # Restore the selected target before freezing this session's repair;
            # the editable setup form may currently describe another installation.
            self.remember(self.selected, persist=False)
            if self.take_back_offline():
                return
            self.repair_request = self.installed_form(dict(self.form, repair=True))
            self.persist()
            self.controller.run('inspect', self.setup_values(self.repair_request))
            self.page = 'progress'
            self.model_groups = []
            self.started = time.monotonic()
            return
        if name == 'add-video':
            # An installation with MiniMax H3 Image alone adds the video model: its model step opens with
            # MiniMax H3 Video chosen. "Check & continue" plans it, and the review downloads only once accepted;
            # files already there are kept.
            if self.open_offline_models() or not self.can_repair():
                return
            lacks = self.video_lacks(now=True)
            if lacks is None:
                self.action_notice = 'not_checked'
                return
            if lacks == 'shared':
                self.action('install-models')       # nothing to choose: it is made with a model that is here
                return
            self.remember(self.selected, persist=False)
            if not none_installed(self.installed_machine()):
                return
            self.form['install_model'] = 'video'
            self.repair_request = None
            self.persist()
            self.page = 'models'
            self.attention += 1
            return
        if name == 'install-models':
            # The Models page installs models into the installation in use (the first install sets up the
            # environment alone): downloaded, taken from the model folders added there, or from imported offline
            # packages. It is planned as the model step's "Check & continue" plans it, and reviewed before anything downloads.
            if self.open_offline_models():
                if self.form['offline_models'] or self.form['model_dirs']:
                    self.import_retry = ('prepare',)
                    self.prepare_offline()
                return
            if not self.can_repair():
                self.explain_busy()
                return
            lacks = self.video_lacks(now=True)
            if lacks is None:
                self.action_notice = 'not_checked'
                return
            self.remember(self.selected, persist=False)
            if self.take_back_offline():
                return
            if none_installed(self.installed_machine()):
                self.form['install_model'] = 'video'
            self.repair_request = None
            self.persist()
            self.controller.run('inspect', self.setup_values(dict(self.form, only='shared') if lacks == 'shared' else self.form))
            self.page = 'progress'
            self.model_groups = []
            self.started = time.monotonic()
            self.attention += 1
            return
        if name == 'open-kept':
            self.open_kept_version()
            return
        if name == 'retry':
            kind = retry or self.retry_kind()
            if self.switching_from:
                self.switch_tries += 1
            if kind == 'install' and self.lost_python() and self.selected:
                if self.can_repair():
                    self._set_up_again()
                else:
                    self.explain_busy()
            elif kind == 'import':
                _, paths, destination = self.import_retry
                self.importer.start(paths, destination)
                self.imported_batch = None
            elif kind == 'restore':
                self.restore_offline(self.import_retry[1])
            elif kind == 'prepare':
                self.prepare_offline()
                self.imported_batch = None
            elif kind == 'launch':
                self.action('launch', accepted)
            elif kind == 'install' and self.first_use_failure():
                # The first install's engine step failed: its own process runs again and resumes at the failed step.
                from . import engine_install
                selection = self.controller.selection
                engine_install.start(selection['engine'], selection['python'], source=selection['source'])
                self.first_use_failure_shown = False
                self.page = 'progress'
                self.started = time.monotonic()
            elif kind == 'install' and self.first_use_run and (self.controller.state or {}).get('action') == 'first_use':
                # The first start failed before or beside its engine install (no connection yet): that same start again.
                # The plan below is the long setup's, which installs the models too.
                self.controller.run('first_use', self.first_use_values())
                self.page = 'progress'
                self.started = time.monotonic()
            elif kind in ('check', 'install') and self.take_back_offline():
                pass
            elif kind in ('check', 'install'):
                # Recompute the plan and live disk space; never install a stale
                # failed review or discard completed/resumable downloads.
                self.persist()
                failed_install = kind == 'install' and (self.controller.state or {}).get('action') == 'install'
                self.controller.run('inspect', self.setup_values(self.repair_request or self.form))
                # Retrying a failed step goes on with it: the plan already agreed to is installed once it is recomputed.
                self.retry_continues = failed_install
                self.page = 'progress'
                self.started = time.monotonic()
            return
        if name == 'setup':
            if getattr(self.controller, 'fixed_environment', False) is True:
                self.controller.close()
                self.controller = Controller(self.source)
                self.controller.update_bridge = self.bridge
            self.page = 'comfy'; return
        if name == 'launcher' and self.selected:
            if self.own_server_open():   # reading the installation again would show it as not started
                self.page = 'launcher'
                return
            if not self.controller.restore({'installation': self.selected}):
                # A moved, renamed or unplugged folder is expected: go to Setup
                # with the saved paths filled in instead of a failure card.
                self.disk_is_away()
                return
            self.page = 'launcher'
            return
        if name == 'previous-version':
            self.change_version('back')
            return
        if name == 'earlier-version':
            self.change_version('earlier')
            return
        if name == 'resume-updates':
            self.choose_auto_update(on=True)
            return
        if name == 'cancel-version':
            self.cancel_version_switch()
            return
        if name == 'update-engine' and self.selected:
            self.update_intent, self.update_source = 'engine', 'launcher'
            self.queue_state = None
            self._update_engine_when_idle()
            return
        if name == 'keep_adaln':
            self.keep_adaln(); return
        if name == 'delete_adaln':
            self.delete_adaln(); return
        if name == 'back' and self.page == 'comfy' and self.form.get('environment_method') == 'manual':
            # The offline route's first step: back is the page it was chosen on, with the automatic install again.
            self.edit('environment_method', 'auto')
            return
        if (name == 'back' and self.page == 'models' and not runtime_packages_supported() and self.form['model_method'] == 'manual'
                and not self.form['offline_models'] and not self.form['model_dirs']):
            # Offline install chosen on the first page where there is no environment package (Mac, Linux) went straight to
            # the model step's packages: back, with none imported, is that first page again, not the long setup page.
            self.edit('model_method', 'auto')
        if name == 'back':
            if self.page == 'progress' and self.first_use_failure():
                self.first_use_failure_shown = True     # its card was seen here: the page does not turn back to it
            self._model_step_asks_as_shown()
            # The first start has no models page between the location and the install: one step back is the location.
            self.page = 'comfy' if self.page == 'models' or self.first_use_run else 'models'
            if self.first_use_run and self.controller.state.get('status') == 'failed':
                # The failed first run belongs to the page left behind: the location page starts clean.
                self.controller.state = dict(self.controller.state, status='idle', error=None, errors=[],
                                             exception=None, denied=None)
            self.first_use_run = False
            return
        if name == 'offline-packages':
            # From the failure card: back to the first page, with "Offline install" chosen and its import page open.
            if self.offline_way():
                self.first_use_run = True       # the way back that leaves its failure behind, to the first page
                self.action('back')
                self.edit('environment_method', 'manual')
            return
        if name == 'browser':
            self.open_browser(); return
        if name == 'delete_archives':
            self.delete_archives(); return
        if name == 'delete_archives_dialog':
            self.delete_archives(dialog=True); return
        if name == 'keep_archives':
            self.keep_archives(); return
        if name == 'app_moved_seen':
            self.update_moved = False; return
        if name in ('shortcut', 'shortcut_seen'):
            shortcut = self.controller.state.get('shortcut') or {}
            if shortcut.get('say') and (self.controller.selection or {}).get('engine'):
                from .desktop_shortcut import said
                said(self.controller.selection['engine'])
                self.controller.state = dict(self.controller.state, shortcut=dict(shortcut, say=''))
            if name == 'shortcut_seen':
                return
            self.controller.run('shortcut', self.controller.state.get('status')); return
        if name not in ('primary', 'launch'):
            return
        if self.first_use_installing():
            self.explain_busy(); return   # the engine is installing: Get started must not start it a second time
        if self.next_start_install and self.update_intent == 'launcher' and not self.closing:
            return  # the held update installs first (a cancelled or failed install no longer holds the engine back)
        state = self.controller.state.get('status')
        if (self.page == 'models' and (self.form['new_comfy'] or self.offline_installation() is not None)
                and self.form['environment_method'] == 'manual' and self.form['offline_runtime']):
            self.import_retry = ('prepare',)
            self.prepare_offline()
            return
        if self.page == 'comfy':
            if self.form['new_comfy'] and self.form['environment_method'] == 'manual' and not self.form['offline_runtime']:
                raise ValueError(self.t('Import the Environment ZIP, or choose Automatic installation.',
                                       '请导入运行环境包，或选择「自动安装」。'))
            # A rejected entry never reaches the form, so the text still shown must not continue into the old location.
            if self.form['new_comfy'] and self.field_error.get('key') == 'destination':
                raise ValueError(self.field_error.get('message') or self.t('Choose a valid installation folder first.', '请先选择有效的安装位置。'))
            if self.location_problem(now=True):
                return      # the page says it under the folder
            installed_files.chosen(self.form['destination']) if self.form['new_comfy'] else installed_files.existing(self.form['comfy'])
            if self.form['environment_method'] != 'manual' and self.take_back_offline():
                return
            if self.environment_alone():
                # As the automatic first install: the environment, and FreeVideo opens. Models come later, or with the
                # model packages imported together with it, which keep the model step.
                self.persist()
                self.import_retry = ('prepare',)
                self.prepare_offline()
                return
            if self.start_mode() and self.form['engine'].strip() and self.controller.restore(self.form):
                # The engine folder chosen has an installation: that one opens, as at the launcher's next start.
                self.remember(self.controller.selection)
                self.inspect_compatibility()
                self.page = 'launcher'; return
            if self.start_mode():
                # The first install sets up the environment alone and FreeVideo opens: no model step. Models are
                # installed later from the Models page (download, offline packages, existing folders) or where the app needs one.
                self.persist(); self.page = 'progress'; self.first_use_run = self.fresh_install_session = True
                self.controller.run('first_use', self.first_use_values())
                self.started = time.monotonic()
                return
            # Other ways in (an existing folder, the offline environment, model folders to reuse) keep the model step.
            self.persist(); self.page = 'models'; return
        if self.quick_start():
            # Nothing to review and nothing changed on the model step: the page opens at once, the engine installs behind it.
            values = self.first_use_values()
            self.persist(); self.page = 'progress'; self.first_use_run = self.fresh_install_session = True
            self.controller.run('first_use', values)
            self.started = time.monotonic()
            return
        self.browser_attempted = False
        self.page_opened = False   # asked for by the user: a page opens at once
        self.port_notice_url = None
        self.browser_error = ''
        if self.page == 'launcher':
            self.repair_request = None
        if self.page == 'launcher' and getattr(self.controller, 'fixed_environment', False) is True:
            consent = self.offline_consent()
            if not consent.exists():
                if not accepted:
                    raise ValueError(self.t('Accept the installation plan and licenses.', '请先同意安装计划及许可证。'))
                from .monitoring import save
                save(consent, dict(accepted_at=time.time()))
            if self.old_installation():   # an offline installation too: this version's code first, then open it
                self._install_code_first()
                return
            self.controller.run('launch', {'url': self.form['url'], 'lan_access': self.form.get('lan_access') is True})
        elif self.page == 'launcher' and self.old_installation():
            # It ran inside ComfyUI, which this version does not start: install this version, then open it.
            self._install_code_first()
            return
        elif self.page == 'launcher':
            self.controller.run('launch', {'installation': self.selected})
        elif self.page == 'progress' and state == 'review':
            if not accepted or self.controller.state.get('errors'):
                raise ValueError(self.t('Accept the reviewed installation plan to continue.', '请先同意本次安装计划及许可证。'))
            self.controller.run('install', True)
        elif state in ('open', 'restart-required') and not (self.adding_video() or self.adding_image()):
            self.controller.run('connect')
        elif not self.take_back_offline():
            self.persist()
            self.controller.run('inspect', self.setup_values(self.repair_request or self.form))
            self.page = 'progress'
            self.model_groups = []
        self.started = time.monotonic()

    def _install_code_first(self):
        """This launcher's code goes into the installation, which opens when that is done."""
        self.update_intent, self.update_source = 'engine', 'launcher'
        self.queue_state = None
        self._update_engine_when_idle()

    def _replace_broken_code(self):
        """#1563: a start that ended on FreeVideo's own modules not fitting together (two versions in one folder, whatever
        the check before the start found) puts this launcher's code in once and starts again. Not when that code is
        what just failed, or older than the installation's."""
        row = self.controller.state
        if (not row.get('broken_code') or row.get('status') != 'failed' or row.get('action') not in ('launch', 'connect')
                or self.closing or self.page != 'launcher' or self.update_intent or self.pending_update or self.task_busy()
                or self.update_after_failure or self.updater and self.updater.busy or self.failed_start_update_due(ask=False)):
            return
        source = (getattr(self.controller, 'selection', None) or {}).get('source')
        if not source or source in self.code_replaced:
            return
        from .desktop_runtime import compare_source, source_damaged
        other = self.beside(('code', source), lambda: compare_source(self.source, source) is False or source_damaged(source, self.source))
        if other is None:
            return                      # two whole copies are being read: said at a later turn
        self.code_replaced = self.code_replaced | {source}
        from .release_notes import older
        self.bundled_identity = self.stamped(self.source, self.bundled_identity)
        self.engine_identity = self.stamped(source, self.engine_identity)
        if older(self.bundled_identity[1], self.engine_identity[1]) or not other:
            return
        self._install_code_first()

    def old_installation(self):
        """Whether the installation in use still runs a FreeVideo from before it opened without ComfyUI."""
        ask = getattr(self.controller, 'needs_update_first', None)
        return ask is not None and ask() is True

    def can_repair(self):
        """An installed engine this launcher can check and reinstall again."""
        return (bool(self.selected) and getattr(self.controller, 'fixed_environment', False) is not True
                and not self.busy_with_files())

    def busy_with_files(self):
        """A task that reads or changes the installation is running."""
        return bool(self.controller.busy or self.importer.busy or self.cleaner.busy or self.archives_busy or self.closing
                    or self.engine_updating or self.upgrade.active or self.model_switch or self.background_download_busy())

    def environment_alone(self):
        """A first installation from the environment package with no model package and no model folder chosen."""
        f = self.form
        if not (f['new_comfy'] and f['environment_method'] == 'manual' and f['offline_runtime'] and f['model_method'] == 'manual'
                and not f['offline_models'] and not f['model_dirs']):
            return False
        return not (io_path(f['offline_runtime']) / 'portable.json').exists()

    def can_add_video(self):
        """The video model can be added now: by a check of the installation, or, in one from offline packages (which is
        never checked or repaired), by its own model step."""
        return self.can_repair() or self.can_add_offline_video()

    def can_add_offline_video(self, short=False):
        """`short`: it was found to lack model files, or its last start ended on one."""
        return bool(self.selected and getattr(self.controller, 'fixed_environment', False) is True and not self.bundled
                    and self.offline_installation() is not None and (short or self.models_short() or self.video_missing())
                    and not self.busy_with_files())

    def models_short(self):
        row = getattr(self.controller, 'state', None) or {}
        return row.get('status') == 'failed' and re.search(MODEL_FILE_MISSING, str(row.get('error') or '')) is not None

    def open_offline_models(self, short=False):
        """Open the model step of an installation from an environment package alone. "Check & continue" there assembles
        it again with the models (downloaded, or from packages and folders); every start reads that record, so a model
        added any other way would be gone after a restart. Whether the step was opened."""
        if not self.can_add_offline_video(short):
            return False
        self.edit('environment_method', 'manual')
        if not self.form['offline_models'] and not self.form['model_dirs']:
            self.edit('model_method', 'auto')   # nothing imported yet: downloading is what goes on without another step
        self.form['install_model'] = 'video'
        self.repair_request = None
        self.persist()
        self.page = 'models'
        self.attention += 1
        return True

    def repair_unavailable(self):
        """Why Repair is missing: it appears once a task ends, never in an offline
        environment, and needs an installed engine (WITHOUT_REPAIR's reasons)."""
        if getattr(self.controller, 'fixed_environment', False) is True:
            return 'bundled' if self.bundled else 'offline'
        return 'busy' if self.selected else 'none'

    def repairs_page(self):
        """FreeVideo's page runs in the environment this launcher made, so Repair reinstalls its packages."""
        return bool(self.selected) and getattr(self.controller, 'own_page_environment', False) is True

    def runtime_needed(self):
        """A new installation with the offline environment chosen and no Environment ZIP imported yet."""
        return bool(self.form['new_comfy'] and self.form['environment_method'] == 'manual' and not self.form['offline_runtime'])

    def offline_page(self):
        """The progress page shows the offline import: its review, then its assembly."""
        return self.page == 'progress' and (self.offline_review_page is not None
                                            or self.importer.state.get('status') == 'review')

    def recheck_driver(self):
        """#1479: the old-driver card has no "Check again"; when the window comes back (perhaps from the driver's installer)
        nvidia-smi is read once in the background. A driver new enough now retries (tick); an old one leaves the card as
        it is, with nothing shown meanwhile."""
        check = getattr(self, '_driver_check', None)
        if check is not None and check.is_alive():
            return

        def read():
            from .hardware import driver_reading, driver_too_old
            reading = driver_reading()
            self._driver_ready = isinstance(reading, tuple) and not driver_too_old(reading)
        self._driver_check = threading.Thread(target=read, name='freevideo-driver-check', daemon=True)
        self._driver_check.start()

    def _retry_after_driver(self):
        if not getattr(self, '_driver_ready', False):
            return
        self._driver_ready = False
        if self.retry_kind() and not getattr(self.controller, 'busy', False):
            self.action('retry')

    def _card_failure(self, failure):
        """Whether the installation page shows that the last installation found no card that can make a video."""
        from .graphics_card import KINDS
        return self.page == 'progress' and failure.get('kind') in KINDS and self.retry_kind() in ('install', 'check')

    def _read_card(self, failure):
        """Once, when the first page of a new installation is up, or a failure about the card, which may be from before another
        card was put in: read the graphics card in the background. Until then, and when it cannot be read, the page is as usual."""
        if self._card_read or sys.platform == 'darwin' or not (self.first_start() or self._card_failure(failure)):
            return
        self._card_read = True

        def read():
            from . import graphics_card
            try:
                self._card = graphics_card.read()
            except Exception:
                pass                        # setup makes its own check
        threading.Thread(target=read, name='freevideo-card', daemon=True).start()

    def card_unfit(self, failure, error):
        """What the page about a card that can make no video names: dict(kind, name, gb, back), or None. The card that is in
        now decides; the last installation's words count only while it cannot be read, and then `back` leads out."""
        self._read_card(failure)
        first = self.first_start()
        if first and self.error or not first and not self._card_failure(failure) or self._card == 'fits':
            return None
        if self._card:
            return dict(self._card, back=False)
        if first:
            return None
        kind, name, gb = failure['kind'], '', 0
        if kind == 'gpu-memory':
            found = re.search(r'This graphics card has (\d+) GB of graphics memory', error)
            gb = int(found[1]) if found else 0
            hardware = ((self.controller.state.get('plan') or {}).get('inventory') or {}).get('hardware') or {}
            name = hardware.get('gpu_name') or ''
        elif kind == 'gpu-architecture':
            found = re.search(r'\[CUDA_ARCH_UNSUPPORTED\]\s+(.+?)\s+\(SM', error)
            name = found[1] if found else ''
        else:
            name = failure.get('adapter') or ''
        return dict(kind=kind, name=name, gb=gb, back=True) if (gb if kind == 'gpu-memory' else name) else None

    def nvidia_device_state(self):
        """device_status.nvidia_state, read again at most every few seconds: the view is built many times a second, and
        a card enabled in Device Manager meanwhile shows on the next reading."""
        import time
        from .device_status import nvidia_state
        now = time.monotonic()
        last = getattr(self, '_nvidia_device_state', None)
        if last is None or now - last[0] > 5:
            last = self._nvidia_device_state = (now, nvidia_state())
        return last[1]

    def skip_model_folder(self, folder):
        """Check again without the model folder that held too much to check, for this session only: the models it
        could have provided are downloaded instead. The folder stays in Settings."""
        if not isinstance(folder, str) or not folder.strip():
            return
        self.skipped_model_folders = tuple(dict.fromkeys((*self.skipped_model_folders, folder)))
        self.skip_check_ran = False
        self.focus_model_folder = ''
        self.controller.run('inspect', self.setup_values(self.repair_request or self.form))
        self.page = 'progress'
        self.model_groups = []
        self.started = time.monotonic()

    def manage_model_folder(self, folder):
        """Back to the Models page with the folder that held too much to check in view, its Remove button focused."""
        if not isinstance(folder, str) or folder not in (self.form.get('model_dirs') or []):
            return
        self.focus_model_folder = folder
        self._model_step_asks_as_shown()
        self.page = 'models'

    def _end_skip_when_check_ends(self):
        """A skipped folder is for one check only: once the check that started with it has ended (reviewed, failed or
        cancelled) the list is empty again. The installation after the review keeps it: it runs with that check's
        manifest, which names the folders to skip."""
        if not self.skipped_model_folders:
            return
        if self.controller.busy:
            self.skip_check_ran = True
        elif self.skip_check_ran:
            self.skipped_model_folders, self.skip_check_ran = (), False

    def retry_kind(self):
        if self.importer.state.get('status') == 'error' and self.import_retry:
            return self.import_retry[0]
        if self.offline_page():
            # What the idle installer last did, such as a failed start, is not this page's failure.
            return ''
        row = self.controller.state
        if self.page == 'progress' and self.first_use_failure():
            return 'install'
        if self.page == 'progress' and row.get('status') == 'review' and row.get('errors'):
            return 'check'
        if row.get('status') in ('failed', 'cancelled'):
            if self.page == 'launcher':
                # Starting again would end the same way: the key sets the environment up again.
                return 'install' if self.lost_python() and getattr(self.controller, 'fixed_environment', False) is not True else 'launch'
            if self.page == 'progress':
                return 'install'
        return ''

    def cleanup_downloads(self, remove=False):
        if not self.can_manage() or self.update_working():
            self.explain_busy()
            return
        self.cleaner.start(self.engine_root(), remove=remove)

    def _image_location(self):
        engine = Path(self.installation_engine() or self.engine_root())
        try:
            machine = json.loads(io_path(engine / 'machine.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            machine = {}
        if not isinstance(machine, dict):
            machine = {}
        if not machine.get('model_root'):
            from .portable import first_places          # an offline installation has no record before its first start
            machine = first_places(engine)
        root = Path(os.environ.get('FREEVIDEO_MODEL_ROOT') or machine.get('model_root') or engine / 'models')
        return root.expanduser(), engine

    def h3_group(self):
        """The MiniMax H3 Image files of this machine: its weights tier plus the shared files."""
        from .image_gen import image_pack
        try:
            file = Path(self.engine_root()) / 'machine.json'
            vram = self.seen(('machine', str(file)), lambda: json.loads(file.read_text(encoding='utf-8'))).get('vram_gib')
        except (OSError, ValueError, TypeError, AttributeError):
            vram = None
        return 'h3-image:' + image_pack.default_tier(vram)

    def _image_engine_state(self, engine, fresh=False):
        """'running' (a task holds the engine lease) | 'stopped' | 'unknown' for the lease Repair and Remove need; read again after two seconds."""
        from .image_gen import image_pack
        now = time.monotonic()
        probe = self.image_engine_probe
        if not fresh and probe and probe[0] == engine and now - probe[1] < 2:
            return probe[2]
        state = image_pack.engine_state(engine)
        self.image_engine_probe = (engine, now, state)
        if state != 'running':
            self.image_engine_clicked = False
        return state

    def image_pack_action(self, action):
        from .image_gen import image_pack
        # "h3:install" acts on MiniMax H3 Image, a plain action on the image model that was there before.
        h3 = action.startswith('h3:')
        action = action[3:] if h3 else action
        if action == 'cancel':
            installer = self._image_download(h3)
            if installer:
                installer.cancel()
            return
        if self.model_actions_blocked():
            return
        root, engine = self._image_location()
        # Repair and Remove need the engine lease, which a task (or the idle image session) holds; say why instead of failing a second later.
        if action in ('repair', 'remove', 'verify') and self._image_engine_state(engine, fresh=True) == 'running':
            self.image_engine_clicked = True
            return
        # Both packs share one lease and one disk: a repair, check or removal waits for the download; a second download
        # takes its place in the queue the page shows too.
        if action != 'install' and any(item and item.live for item in (self._image_download(False), self._image_download(True))):
            return
        # An install is the quiet kind: it stops while a video is generating and carries on afterwards.
        self._image_download(h3).start(action, background=action == 'install')

    def _image_download(self, h3):
        """The download of an image model: the row of the model table the page draws too (image_download). None before an
        installation is chosen."""
        from .image_gen import image_download
        if not self.installation_engine():
            return None
        root, engine = self._image_location()
        group = self.h3_group() if h3 else 'image'
        installer = self.h3_installer if h3 else self.image_installer
        if not (installer and installer.root == root and installer.engine_root == engine and installer.group == group):
            installer = image_download.Download(root, engine_root=engine, group=group, 
                                                busy=lambda: self._queue_busy(any_server=True) is True)
            if h3:
                self.h3_installer = installer
            else:
                self.image_installer = installer
        return installer

    def generating(self):
        """Whether the opened ComfyUI is running or holding a job (read from the download thread)."""
        url = (self.controller.selection or self.selected or {}).get('url') or self.form['url']
        return queue_busy(url)

    def videos_wait(self):
        """Whether the opened ComfyUI holds a job that has not begun (read from the acceleration page's thread)."""
        from .comfy_launcher_runtime import get_json, loopback_url
        url = (self.controller.selection or self.selected or {}).get('url') or self.form['url']
        try:
            return bool(get_json(loopback_url(url) + '/queue', timeout=3).get('queue_pending'))
        except (OSError, ValueError, AttributeError):
            return False

    def service_address(self):
        """Where this installation's service answers while it runs (read from the model upgrade's thread)."""
        return (self.controller.selection or self.selected or {}).get('url') or self.form['url']

    close_waiting = 0   # the videos the last close_choice() found waiting in a paused queue, or all that is unfinished
    close_pictures = 0  # the pictures among them

    def models_downloading(self):
        """Whether the downloader has a model to fetch: it goes on after this program and FreeVideo have closed."""
        from . import model_store
        engine = self.installation_engine()
        return bool(engine) and any(kept.get('state') in model_store.LIVE for kept in model_store.Store(engine).read()['rows'].values())

    def close_choice(self):
        """What closing the window asks about the ComfyUI this launcher started.

        '' when there is nothing to keep (none running, or one started elsewhere, which is never stopped),
        'running' when it is up, 'generating' when it is also making a video, 'unknown' when its queue cannot be read
        (it may or may not be making one), 'paused' when none is being made and close_waiting videos wait in a paused
        queue; 'unfinished' as soon as pictures are being made or wait: close_waiting of them and of videos. Read when the window is closed, so the queue is asked directly rather than taken from the cached poll."""
        self.close_waiting = self.close_pictures = 0
        owns = getattr(self.controller, 'owns_server', None)
        if not callable(owns) or owns() is not True:
            return ''
        url = (self.controller.selection or self.selected or {}).get('url') or self.form['url']
        state = queue_state(url, timeout=1)
        pictures = 0 if state == 'unknown' else pictures_left(url, timeout=1)
        if pictures:
            self.close_pictures = pictures
            self.close_waiting = pictures + (max(1, sum(self._queue_rows(url))) if state == 'busy' else 0)
            return 'unfinished'
        if state == 'busy':
            self.close_waiting = paused_waiting(url, timeout=1)
        if self.close_waiting:
            return 'paused'
        return 'running' if state == 'idle' else 'unknown' if state == 'unknown' else 'generating'

    @staticmethod
    def _queue_rows(url):
        """How many videos wait and how many are being made; one being made where the queue cannot be read."""
        from .comfy_launcher_runtime import get_json
        try:
            queue = get_json(url.split('/?')[0].rstrip('/') + '/queue', timeout=1)
            return len(queue['queue_pending']), len(queue['queue_running'])
        except (OSError, ValueError, KeyError, TypeError):
            return 0, 1

    def stop_choice(self):
        """What the ready page's Stop would end: kind '' (no ComfyUI of ours), 'idle', 'generating', 'queued' (count
        waiting), 'both' (one being made and count waiting), 'unfinished' (pictures, or pictures and videos: count of
        all, and as `videos` what would be said without the pictures) or 'unknown' (the queue cannot be read)."""
        state = self.close_choice()
        if state in ('', 'unknown'):
            return dict(kind=state, count=0)
        if state == 'running':
            return dict(kind='idle', count=0)
        waiting, running = self._queue_rows((self.controller.selection or self.selected or {}).get('url') or self.form['url'])
        videos = dict(kind='generating' if not waiting else 'both' if running else 'queued', count=waiting)
        if state != 'unfinished':
            return videos
        return dict(kind=state, count=self.close_waiting,
                    videos=videos if self.close_waiting > self.close_pictures else dict(kind='idle', count=0))

    def image_disk_fits(self, total):
        """Whether the disk the image model downloads to has room for it, by the margin that
        download itself keeps and after the video models still waiting on the same disk."""
        from .image_gen import image_pack
        folder = Path(self.form['destination'] if self.form['new_comfy'] else self.form['comfy'])
        if self.installation_engine():
            # An existing installation downloads to its own model folder, which may be on another disk.
            try:
                folder = self._image_location()[0]
            except (OSError, ValueError):
                pass
        try:
            folder = folder.expanduser()
            free = self.seen(('free space', str(folder)), lambda: disk_space.free_bytes(folder))
            row = getattr(self.controller, 'state', None) or {}
            if row.get('status') == 'review':
                key = disk_space.disk_key(folder)
                free -= sum(d.get('needed_bytes', 0) for d in row.get('disks', [])
                            if d.get('path') and disk_space.disk_key(d['path']) == key)
            return free >= total + image_pack.BACKGROUND_RESERVE
        except Exception:  # A page reading the disk must never fail to draw.
            return True

    def _image_files(self, root, group, now_doing, kept):
        """image_pack.status and the bytes a removal frees. kept: the window draws four times a second and each reading asks
        the disk about every file of the model, so a drawing takes the last one again for IMAGE_FILES_SECONDS, unless what
        is being done with the model has changed (now_doing)."""
        from .image_gen import image_pack
        key, now = (str(root), now_doing), time.monotonic()
        found = self.image_files.get(group)
        if kept and found and found[0] == key and now - found[1] < IMAGE_FILES_SECONDS:
            return dict(found[2]), found[3]
        value, removable = image_pack.status(root, group=group), image_pack.removal_plan(root, group=group)['bytes']
        self.image_files[group] = key, now, value, removable
        return dict(value), removable

    def image_pack_view(self, model='image', kept=False):
        from .image_gen import image_pack
        from .failure_details import image_pack_failure, image_pack_write_known
        group = self.h3_group() if model == 'h3-image' else 'image'
        title = ('MiniMax H3 Image', 'MiniMax H3 Image') if model == 'h3-image' else NAMES['image']
        try:
            total = self.seen(('picture model', group), lambda: sum(r['bytes'] for r in image_pack.rows(group=group)))
        except image_pack.PackError:
            total = 0
        if not self.installation_engine():
            return dict(installable=False, ready=False, state='missing', visible=False, busy=False,
                        downloaded_bytes=0, verified_bytes=0, total_bytes=total, bytes=total,
                        title=self.t(*title), detail=self.t('Not installed', '未安装'),
                        install={}, can_act=False, removable_bytes=0, repairable=False, failure={}, report_id=None, report_line='', report_offered=True,
                        engine_state='unknown', engine_note='', engine_clicked=False)
        root, engine = self._image_location()
        installer = self._image_download(model == 'h3-image')
        active = installer.state()
        try:
            value, removable = self._image_files(root, group, (active['state'], active.get('action')), kept)
        except (OSError, ValueError, image_pack.PackError):
            value = dict(installable=False, ready=False, state='invalid', downloaded_bytes=0, verified_bytes=0,
                         total_bytes=total, bytes=0)
            removable = 0
        busy = active['state'] in ('running', 'queued', 'paused_for_generation')
        if active['state'] == 'idle' or active['state'] == 'done' and active.get('action') == 'install' and value['state'] != 'ready':
            active = {}                 # nothing under way, or downloaded once and removed since
        failure = {}
        labels = {'missing': ('Not installed', '未安装'), 'partial': ('Paused', '已暂停'),
                  'ready': ('Ready', '已就绪'), 'invalid': ('Needs repair', '需要修复')}
        # Files the video model shares with the pack are not a started download: with no download record and
        # nothing of the pack's own on disk, it was never begun, so it is not "Paused".
        if value['state'] == 'partial' and not active and not value.get('own_bytes', 1):
            value = dict(value, state='missing')
        detail = self.t(*labels[value['state']])
        if value.get('checking'):
            detail = self.t('Checking', '正在校验')
        # Repair only answers a pack known to be damaged (or a check that found damage); half a download just continues.
        repairable = value['state'] == 'invalid'
        # A finished check that found damage is an answer, not a failure: the card says how many files need repair and offers Repair.
        if (active.get('action') == 'verify' and active.get('state') == 'failed'
                and active.get('reason') in ('needs_repair', 'integrity_failed')):
            bad = sum(1 for v in installer.file_checks.values() if v.get('verification') in ('mismatch', 'missing')) or 1
            active = dict(active, state='checked')
            repairable = True
            detail = (self.t('1 file needs repair', '有 1 个文件需要修复') if bad == 1 else
                      self.t('{count} files need repair', '有 {count} 个文件需要修复', {'count': bad}))
        if active.get('state') == 'running':
            labels = {'install': ('Downloading', '正在下载'), 'repair': ('Repairing', '正在修复'),
                      'remove': ('Removing', '正在删除'), 'verify': ('Checking', '正在检查')}
            detail = self.t(*labels[active['action']])
            if active['action'] == 'verify' and active.get('verify_total'):
                percent = min(100, int(100 * (active.get('verify_done') or 0) / active['verify_total']))
                detail = self.t('Checking {percent}%', '检查中 {percent}%', {'percent': percent})
            if active.get('action') == 'install' and active.get('phase') == 'verify':
                detail = self.t('Checking', '正在校验')
        elif active.get('state') == 'queued':
            detail = self.t('Queued', '排队中')
        elif active.get('action') == 'verify' and active.get('state') == 'done':
            detail = self.t('Files intact', '文件完好')
        elif active.get('state') == 'paused_for_generation':
            # What the download waits for: a video, a picture, or another task holding the graphics card.
            detail = {'busy_video': self.t('Paused while a video generates', '视频生成中，已暂停'),
                      'busy_picture': self.t('Paused while an image is made', '正在出图，已暂停'),
                      'busy_setup': self.t('Paused while FreeVideo installs, updates or cleans up', 'FreeVideo 正在安装、更新或清理，已暂停')}.get(
                active.get('reason'), self.t('Paused: the graphics card is busy', '显卡忙，已暂停'))
        elif active.get('state') == 'cancelled':
            detail = self.t('Paused', '已暂停')
        elif active.get('state') == 'failed':
            failure = self.both(lambda zh: image_pack_failure(
                active.get('reason'), zh=zh, **{name: active.get(name) for name in ('write', 'stage', 'error')}))
            detail = failure['detail']
            repairable = repairable or active.get('reason') in ('needs_repair', 'integrity_failed')
        blocked = self.model_actions_blocked()
        # Only a card that offers Repair or Remove asks whether FreeVideo is running.
        offers = not busy and (removable > 0 or repairable and value.get('downloaded_bytes', 0) > 0)
        engine_state = self._image_engine_state(engine) if offers else 'unknown'
        running = engine_state == 'running'
        return dict(value, visible=bool(self.installation_engine()), title=self.t(*title),
                    detail=detail, busy=busy, install=active, can_act=not (blocked or busy or value.get('checking')),
                    removable_bytes=removable,
                    repairable=repairable, failure=failure, report_id=active.get('report_id'),
                    # A write that failed for a known reason has its own next step: the export stays, "Report a problem" goes.
                    report_offered=not (active.get('reason') == 'write_failed' and image_pack_write_known(active.get('write'))),
                    report_line=self._image_pack_report_line(installer),
                    engine_state=engine_state,
                    engine_note=self.both(lambda zh: image_pack_failure('busy_engine', zh=zh))['detail'] if running else '',
                    engine_clicked=running and self.image_engine_clicked)

    def _image_pack_report_line(self, installer=None):
        """Where and how the pack operation stopped, for the issue form: stage, code and exception class, and for a download
        that no source could give what each source answered."""
        installer = installer or self.image_installer
        report = installer.failure_report() if installer else None
        if not isinstance(report, dict):
            # Without a report (it could not be kept) the row still says where it stopped and by what.
            state = installer.state() if installer else {}
            parts = [str(state.get(name) or '') for name in ('stage', 'reason', 'error')] if state.get('state') == 'failed' else []
            return 'Image pack: ' + ', '.join(part for part in parts if part) + ', no report' if any(parts) else ''
        error = report.get('error') or {}
        parts = [str(report.get('stage_at_failure') or ''), str(error.get('code') or ''), str(error.get('class') or '')]
        if error.get('cause') and error['cause'] != error.get('class'):
            parts.append(str(error['cause']))       # what the class only carries: the error itself
        # A write that failed: its step and the codes the system gave (no file: the card above names it).
        write = (error.get('details') or {}).get('write') or {}
        parts += [str(write.get('step') or '')] + [('curl %d' % write['curl']) if type(write.get('curl')) is int else '',
                                                   str(write.get('errno') or ''),
                                                   ('WinError %d' % write['winerror']) if type(write.get('winerror')) is int else '']
        from .network import sources_text
        return 'Image pack: ' + ', '.join(part for part in parts if part) + sources_text((error.get('details') or {}).get('sources') or [])

    def image_pack_report(self):
        if self.image_installer:
            root, engine = self._image_location()
            if self.image_installer.root == root and self.image_installer.engine_root == engine:
                report = self.image_installer.failure_report()
                return report if isinstance(report, dict) else None
        return None

    def start_image_model_after_install(self):
        """The installer's "also install the image model": once ComfyUI opens, the download runs in the background."""
        if self.image_only_choice():
            return  # A MiniMax H3 Image installation hides these ticks; an earlier tick must not start a download.
        if self.form['prompt_model'] and self.installation_engine() and self.controller.state.get('status') == 'open' \
                and not self.controller.busy and not (self.prompt_installer and self.prompt_installer.busy):
            from .prompt_vlm import assets
            # Without its model list the download cannot start; the tick stays for a later start.
            if assets.available() and not assets.ready(self._image_location()[1]):
                self.prompt_model_action('install')
            if self.prompt_installer and self.prompt_installer.busy or assets.ready(self._image_location()[1]):
                self.form['prompt_model'] = False
                self.persist()
        if (not self.form['image_model'] or sys.platform == 'darwin' or not self.installation_engine()
                or self.controller.state.get('status') != 'open' or self.controller.busy):
            return
        if self.image_installer and self.image_installer.live:
            return
        self.image_pack_action('install')
        if self.image_installer and self.image_installer.live:
            self.form['image_model'] = False
            self.persist()

    def background_download_busy(self, downloads=True):
        return bool(any(item and (item.busy if downloads else item.local.busy) for item in (self.image_installer, self.h3_installer))
                    or self.prompt_installer and self.prompt_installer.busy)

    def model_actions_blocked(self):
        """Installation work that is running: no model is installed, repaired or removed meanwhile."""
        return bool(self.controller.busy or self.importer.busy or self.cleaner.busy or self.archives_busy
                    or self.closing or self.engine_updating or self.upgrade.active or self.model_switch or self.update_holds())

    def video_queues(self):
        """Only another model's download is in the way of the video model's installation, which then waits for it."""
        return bool(self.background_download_busy() and not self.model_actions_blocked() and self.selected
                    and getattr(self.controller, 'fixed_environment', False) is not True)

    def _install_waiting_video(self):
        if not self.video_waits:
            return
        if not self.video_missing():
            self.video_waits = False
        elif self.can_add_video() and not self.update_holds() and self.page != 'progress':
            self.video_waits = False
            self.action('install-models')

    def update_holds(self):
        """An update that was asked for or is being put in. Looking for one, and fetching one for the next start, touch no
        file of the installation, and either can go on for long on a slow network: the installation stays usable meanwhile.
        So can one that was asked for while it waits to be fetched again."""
        if self.update_background and self.update_intent != 'engine' or (self.update_intent == 'launcher' and self.updater and not self.updater.busy
                                      and self.updater.state.get('retry_at')):
            return False
        return self.update_intent not in (None, 'check') or self.update_working()

    def only_updating(self):
        """An update of the launcher is being fetched and nothing else is under way: FreeVideo can be launched meanwhile."""
        return self.update_working() and not self.task_busy() and self.update_intent != 'engine' and not self.pending_update

    def models_reason(self):
        """Why the Models page can start no installation now; '' when nothing that runs is in the way."""
        if not (self.model_actions_blocked() or self.busy_with_files() or self.first_use_installing()):
            return ''
        return self.t(*ACTION_COPY[self.busy_key()])

    def prompt_model_action(self, action):
        from .prompt_vlm import installer as prompt_installer
        if action == 'cancel':
            if self.prompt_installer:
                self.prompt_installer.cancel()
            return
        if self.model_actions_blocked() or not self.installation_engine():
            return
        engine = self._image_location()[1]
        if self.prompt_installer and self.prompt_installer.busy:
            return
        from .prompt_vlm import assets
        if assets.checking(engine) or not assets.available():
            return
        if not (self.prompt_installer and self.prompt_installer.root == engine):
            self.prompt_installer = prompt_installer.Installer(engine, busy=self.generating)
        self.prompt_installer.start()

    def prompt_model_view(self):
        """The prompt model as a row of the download card and as the suggestion on the home page."""
        from .prompt_vlm import assets
        try:
            spec = self.seen('prompt model', assets.catalog)
        except (OSError, ValueError):
            # Without its model list the row can neither be described nor offered, but
            # a missing resource must not take the whole launcher page down with it.
            return dict(ready=False, checking=False, unavailable=True, total_bytes=0, enough_disk=True, busy=False,
                        install={}, failure='', downloaded_bytes=0, title=self.t(*NAMES['text']), suggest=False)
        total = sum(row['bytes'] for row in spec['files'])
        engine = self._image_location()[1] if self.installation_engine() else None
        ready = bool(engine) and assets.ready(engine)
        checking = bool(engine) and not ready and assets.checking(engine)
        installer = self.prompt_installer
        active = installer.state() if installer and engine and installer.root == engine else {}
        busy = bool(active and installer.busy)
        try:
            folder = Path(self.form['destination'] if self.form['new_comfy'] else self.form['comfy'])
            if engine:
                folder = engine
            folder = folder.expanduser()
            enough = self.seen(('free space', str(folder)), lambda: disk_space.free_bytes(folder)) >= total + 2 * 2**30
        except Exception:  # A page reading the disk must never fail to draw.
            enough = True
        failure = ''
        if active.get('state') == 'failed':
            unknown = active.get('reason') == 'download_failed' and active.get('error')
            failure = {'disk_space': self.t('Not enough disk space.', '磁盘空间不足。'),
                       'ram_space': self.t('Not enough free memory to prepare this model. Resume to try again.',
                                           '可用内存不足，无法准备这个模型。请点击“继续”重试。'),
                       'network_failed': self.t('The download stopped: the connection to the download server was lost. Resume to continue.',
                                                '下载中断：与下载服务器的连接断开。请点击“继续”接着下载。'),
                       'write_failed': self.t('The download stopped: the model files could not be written to this folder. Check the folder, then resume.',
                                              '下载中断：模型文件无法写入这个文件夹。请检查文件夹后点击“继续”。'),
                       'verify_failed': self.t('The download stopped: a downloaded file did not pass the check. Resume to download it again.',
                                               '下载中断：下载的文件没有通过校验。请点击“继续”重新下载。'),
                       'busy': self.t('Another download of this model is running.', '这个模型正在被另一处下载。')}.get(
                active.get('reason'), self.t('The download stopped. Choose "Resume" to continue. Send us the report and we\'ll tune FreeVideo for your device.',
                                             '下载中断。请点击“继续”。把报告发给我们，我们会针对你的设备专门优化。'))
            failure = self.named(failure, unknown)
        return dict(ready=ready, checking=checking, total_bytes=total, enough_disk=enough, busy=busy, install=active, failure=failure,
                    can_act=not (self.model_actions_blocked() or checking),
                    downloaded_bytes=active.get('done', 0), title=self.t(*NAMES['text']),
                    suggest=bool(engine) and not ready and not checking and not busy and enough and not self.form['prompt_hint_dismissed'] and not self.fresh_install_session and not self.switch_offer_showing()
                    and active.get('state') not in ('failed', 'cancelled'))

    def switch_offer_showing(self):
        """One download card at a time on the launch page: the switch-model card comes first."""
        return self.upgrade.state.get('status') in ('available', 'low-disk', 'downloading', 'downloaded', 'switching', 'failed')

    def dismiss_prompt_hint(self):
        self.form['prompt_hint_dismissed'] = True
        self.persist()

    def upgrade_model(self):
        """The user's one consent: download int8 beside the current model, switch, then release the old one.

        After a failure only the step that failed runs again: a stopped download,
        or a switch that failed before setup started, is offered afresh (files
        already fetched count); a failed release retries the release. A switch
        that failed during setup is retried from the setup page, which restores
        the previous model. An old model left after the switch is released here
        too, when the user asks.
        """
        if not self.can_manage():
            self.explain_busy()
            return
        state = self.upgrade.state
        if (state.get('status') not in ('available', 'failed', 'releasable') or self.upgrade.busy or self.model_switch
                or self.closing or self.controller.busy or self.importer.busy or self.cleaner.busy or self.archives_busy or self.engine_updating):
            return
        root = self.engine_root()
        # Started from Settings after "Later": show the card again.
        self.upgrade.state = state = dict(state, dismissed=False)
        if state.get('status') == 'releasable' or state.get('status') == 'failed' and state.get('step') == 'release':
            # After the switch the int8 model must be in use; files offered on
            # their own name the variant they keep.
            self.upgrade.release(root, state.get('in_use') or TARGET, *([state['beside']] if state.get('beside') else []))
            return
        if state.get('status') == 'failed':
            # A switch that failed after setup started leaves the installation
            # unfinished; Retry on the setup page restores it first.
            if state.get('step') not in ('download', 'switch') or state.get('step') == 'switch' and not state.get('kept'):
                return
            from .model_upgrade import offer
            state = offer(root)
            self.upgrade.state = state
            if state.get('status') != 'available':
                return
        from .desktop_runtime import materialize_source
        self.upgrade.source = materialize_source(self.source, root / 'launcher' / 'source')
        self.upgrade.download(root, state)

    def cancel_model_upgrade(self):
        self.upgrade.cancel()

    def dismiss_model_upgrade(self):
        # Hides the card for this session; Settings › Preferences › Storage keeps the entry.
        if not self.upgrade.busy and not self.model_switch:
            self.upgrade.state = dict(self.upgrade.state, dismissed=True)

    def _beside_changed(self, status):
        """Whether a model beside the installation's own may have come into use or gone out of it since this was found: another
        set was chosen, a video was added or is done."""
        if status not in ('unavailable', 'releasable', 'complete') or time.monotonic() - self.beside_polled < RECEIPT_POLL_SECONDS:
            return False
        self.beside_polled = time.monotonic()
        from .beside_use import stamp
        try:
            now = status, stamp(self.engine_root())
        except (OSError, ValueError):
            return False
        before, self.beside_seen = self.beside_seen, now
        return before is not None and before[0] == status and now[1] is not None and before[1] != now[1]

    def _tick_model_upgrade(self, row, busy):
        upgrade = self.upgrade
        state = upgrade.state
        if self.closing or upgrade.busy or self.archives_busy:
            return
        if (state.get('status') == 'idle' and self.page == 'launcher' and not busy
                and row.get('status') in ('open', 'ready')):
            try:
                upgrade.inspect(self.engine_root())
            except ValueError:
                pass
            return
        if self.page == 'launcher' and not busy and self._beside_changed(state.get('status')):
            upgrade.inspect(self.engine_root())
            return
        if (state.get('status') == 'unavailable' and state.get('reason') == 'int8-kernels'
                and self.page == 'launcher' and not busy):
            # A failed int8 probe is final until the GPU checks run again (a
            # setup or repair, for example after a driver update).
            now = time.monotonic()
            if now - self.receipt_polled >= RECEIPT_POLL_SECONDS:
                self.receipt_polled = now
                from .model_upgrade import kernel_receipt
                try:
                    changed = kernel_receipt(self.engine_root()) != state.get('receipt')
                except ValueError:
                    changed = False
                if changed:
                    upgrade.inspect(self.engine_root())
            return
        if state.get('status') == 'downloaded' and self.model_switch is None:
            # Switch only between videos, as an engine update does.
            if busy or self.engine_updating or self._queue_busy() is not False:
                return
            # The switch restarts our ComfyUI so its resident worker lets go of
            # the old model and the GPU packages setup reinstalls. A ComfyUI
            # this launcher did not start cannot be restarted: wait until the
            # user closes it.
            foreign = self._foreign_server()
            if foreign is not False:
                if foreign:
                    upgrade.waiting_for('comfy')
                return
            self.model_switch = 'inspect'
            self.repair_request = None
            upgrade.switching()
            self.controller.run('inspect', self.setup_values(self.installed_form(self.form), repair=True, prepared_format='int8'))
            if self.page != 'launcher':
                # The check after the download stays on the launch page, in the model card; the setup wizard is not shown again.
                self.page = 'progress'
            self.model_groups = []
            self.started = time.monotonic()
            return
        if self.model_switch == 'inspect' and not busy and row.get('action') == 'inspect' and row.get('status') != 'running':
            plan = row.get('plan') or {}
            if (row.get('status') == 'review' and not row.get('errors') and plan.get('prepared_format') == 'int8_convrot'
                    and plan.get('model_download_bytes', 1 << 62) <= 64 * (1 << 20)):
                # Everything was downloaded and verified beside the old model;
                # the user agreed to this switch when starting the upgrade.
                self.model_switch = 'install'
                self.controller.run('install', True)
            else:
                # Only a plan was made; machine.json is unchanged.
                self.model_switch = None
                upgrade.switch_failed('\n'.join(row.get('errors') or []) or row.get('error') or
                                      self.t('The switch needs more files than were downloaded; check again.',
                                             '切换还需要未下载的文件，请重新检查。'), kept=True)
            return
        if self.model_switch == 'install' and not busy and row.get('action') == 'install' and row.get('status') != 'running':
            self.model_switch = None
            if row.get('status') in ('open', 'restart-required') or row.get('deployed'):
                upgrade.release(self.engine_root())
            elif row.get('status') == 'ready':
                # Installed, and the user cancelled the start that follows. The old model stays until the new one has
                # opened or the user removes it: the card looks again and says it is still on disk.
                upgrade.state = dict(status='idle')
            else:
                # Setup marks the installation unfinished when it starts; then
                # Retry on the setup page restores the previous model.
                upgrade.switch_failed(row.get('error') or self.t(
                    'The model switch stopped before it finished. Try again on the Installation page; if it cannot finish, '
                    'the previous model is restored.', '模型切换未完成。请到“安装”页重试；无法完成时会恢复原来的模型。'),
                                      kept=self._installation_ready())

    def language_view(self):
        """For the language key: the languages there are, the saved choice ('auto' or the tag it reads as) and the
        system's language. The list reads every language file, so it is made again only when the choice changes."""
        if getattr(self, '_language_view', (None, None))[0] != self.language:
            from .i18n import interface_language, language_choices
            setting = str(self.language or '').strip()
            follows = not setting or setting.lower() == 'auto'
            self._language_view = (self.language, dict(
                languages=language_choices(), language_setting='auto' if follows else interface_language(setting, default_language),
                system_language=interface_language('auto', default_language)))
        return self._language_view[1]

    def both(self, make):
        """make(zh) in the interface language. English and Simplified Chinese call it once; any other language calls it in
        both and takes every text through t(English, Chinese): the language file's entry, Traditional Chinese's own
        characters, else the English. A Chinese text without its English is noted in CHINESE_ONLY (tests read it)."""
        language = self.ui_language()
        if language in ('en', 'zh-Hans'):
            return make(language == 'zh-Hans')
        return self._paired(make(False), make(True), getattr(make, '__qualname__', 'text'))

    def named(self, text, exception):
        """`text` in the interface language with an error's name in it (known_reasons.with_error_name)."""
        from .known_reasons import with_error_name
        return with_error_name(text, exception, zh=self.ui_language().startswith('zh'))

    def update_error(self, row):
        """Why an update failed, in the interface language: each part is looked up by itself."""
        from .launcher_update import error_text
        return error_text(row, zh=self.ui_language().startswith('zh'), say=self.t)

    def _paired(self, en, zh, where):
        if isinstance(en, dict) and isinstance(zh, dict):
            return {key: self._paired(en.get(key), zh.get(key), where + '.' + str(key)) for key in {**en, **zh}}
        if isinstance(en, (list, tuple)) and isinstance(zh, (list, tuple)) and len(en) == len(zh):
            return type(en)(self._paired(a, b, where) for a, b in zip(en, zh))
        if isinstance(zh, str) and zh and not (isinstance(en, str) and en):
            CHINESE_ONLY.add(where)
            return self.t('', zh)
        if isinstance(en, str) and isinstance(zh, str) and en != zh:
            # A card's text is often a few sentences joined line by line (a detected model, then the steps): when the
            # whole is not in the file, each line is looked up on its own.
            lines_en, lines_zh = en.split('\n'), zh.split('\n')
            held = self._held(en, zh)
            if len(lines_en) > 1 and len(lines_en) == len(lines_zh) and not held:
                return '\n'.join(self._paired(a, b, where) for a, b in zip(lines_en, lines_zh))
            if not held:
                # A line made with values (a detected card and driver) is looked up as the pair it was made from.
                from .failure_details import STEP_UNFINISHED, VALUE_LINES, step_title
                from .i18n import made_from
                found = made_from(VALUE_LINES, en, zh)
                if found:
                    return self.t(*found)
                name = step_title(en, zh)
                if name:
                    return self.t(*STEP_UNFINISHED) % self._paired(*name, where)
            return self.t(en, zh)
        return en

    def _held(self, en, zh):
        """Whether the interface language's file holds this text (as English␟Chinese or as the English)."""
        from .i18n import KEY_SEPARATOR, catalog
        entries = catalog(self.ui_language())
        return isinstance(entries.get(en + KEY_SEPARATOR + zh), str) or isinstance(entries.get(en), str)

    def notes_zh(self):
        """Whether release notes and their media captions show in Chinese: Simplified Chinese, and a language whose file
        falls back to it (Traditional Chinese reads the Chinese notes in its own characters, not the English)."""
        return self.chinese() or self._falls_back_to_chinese()

    def _falls_back_to_chinese(self):
        from .i18n import catalog
        meta = catalog(self.ui_language()).get('_meta') or {}
        return meta.get('fallback') == 'zh-Hans'

    def notes_in_language(self, value):
        """The update view with every Chinese text of its releases (notes, media captions) in the interface language's
        characters; unchanged unless the language falls back to Simplified Chinese."""
        if self.chinese() or not self._falls_back_to_chinese():
            return value
        from .i18n import catalog, from_simplified
        entries = catalog(self.ui_language())

        def convert(item, chinese=False):
            if isinstance(item, dict):
                return {key: convert(part, chinese or key == 'zh') for key, part in item.items()}
            if isinstance(item, list):
                return [convert(part, chinese) for part in item]
            return from_simplified(entries, item) if chinese and isinstance(item, str) else item
        return convert(value)

    def ui_language(self):
        """The language the interface shows (a language file's tag: 'en', 'zh-Hans', 'zh-Hant', ...): the saved setting,
        or the system language when it is 'auto', matched to the languages there are. Kept until the setting changes."""
        if getattr(self, '_ui_language', (None, None))[0] != self.language:
            from .i18n import interface_language
            self._ui_language = (self.language, interface_language(self.language, default_language))
        return self._ui_language[1]

    def _browser_url(self, address):
        """Return the URL used by the browser, with the launcher's interface language: freevideo_lang=zh for Simplified
        Chinese, en for English, the tag for any other language. English is named too, so a page in a Chinese browser
        still shows English when English is the chosen language."""
        language = self.ui_language()
        if not address:
            return address
        parsed = urlsplit(address)
        query = dict(parse_qsl(parsed.query, keep_blank_values=True))
        query['freevideo_lang'] = 'zh' if language == 'zh-Hans' else language
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path,
                           urlencode(query), parsed.fragment))

    def open_link(self, link):
        """A freevideo:// link (link_scheme): open the page at that plugin now when FreeVideo is open, else once it is.
        Never installs anything; the plugins page asks first."""
        from .link_scheme import parse
        found = parse(link)
        if found is None:
            return False
        self.pending_link = found
        if self.controller.state.get('status') == 'open' and not self.closing:
            self.open_browser()
        return True

    def open_browser(self, page=None):
        """Open FreeVideo's address in the browser; page: another address on the same server (the ComfyUI node view).
        A pending freevideo:// link goes along as freevideo_open=plugin:<id> or code:<code>, once."""
        if self.controller.state.get('status') != 'open':
            return
        from .windows_ux import open_browser
        self.browser_attempted = True
        if self.unattended:
            return
        self.browser_url = self.controller.state['url']
        address = self._browser_url(page or self.browser_url)
        if self.pending_link and not page:
            from .link_scheme import page_parameter
            parsed = urlsplit(address)
            query = parse_qsl(parsed.query, keep_blank_values=True) + [('freevideo_open', page_parameter(self.pending_link))]
            address = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment))
            self.pending_link = None
        moved_from = None if page else self.controller.state.get('moved_from')
        if moved_from and self.port_notice_url != self.browser_url:
            parsed = urlsplit(address)
            query = parse_qsl(parsed.query, keep_blank_values=True)
            query.append(('freevideo_port_from', moved_from))
            address = urlunsplit((parsed.scheme, parsed.netloc, parsed.path,
                                 urlencode(query), parsed.fragment))
        # ComfyUI itself may follow the browser's language, but the FreeVideo
        # panels need an explicit choice when the launcher language differs
        # from the operating system. Keep the controller's canonical URL
        # unchanged so saved installations and existing integrations remain
        # compatible; only the browser hint is added at launch time.
        # When the system's own way does not open the page, the other ways are tried at once (windows_ux.ROUTES);
        # one that starts a browser whose page never reports is followed by the next (_tick_page_check).
        from . import windows_ux
        self.browser_address = address
        try:
            self.browser_routes_left = list(windows_ux.browser_routes())
        except Exception:
            self.browser_routes_left = []
        try:
            opened = bool(open_browser(address))
        except Exception as error:
            # What the system said goes to the launcher's log (and its report); the user is shown our sentence.
            log_error("Opening the browser the system's way failed: %s: %s" % (type(error).__name__, error))
            opened = False
        while not opened and self.browser_routes_left:
            opened = self._open_next_way()
        if opened:
            if moved_from:
                self.port_notice_url = self.browser_url
            self.browser_error = ''
            self.browser_opened = self.browser_tried = time.monotonic()
            self.page_opened = True
        else:
            self.browser_error = self.phrase(lambda t: t('FreeVideo is ready, but the browser could not be opened. Click Copy address and open it in your browser.',
                                                         'FreeVideo 已就绪，但未能自动打开浏览器。请点击“复制地址”，在浏览器中打开。'))

    def _open_next_way(self):
        """Open the page the next way left (windows_ux.open_route); False when it could not start a browser."""
        from . import windows_ux
        name = self.browser_routes_left.pop(0)
        try:
            from .desktop_runtime import launcher_root
            profile = Path(launcher_root()) / 'browser-window'
            if name == 'window':
                profile.mkdir(parents=True, exist_ok=True)
            return bool(windows_ux.open_route(name, self.browser_address, profile))
        except Exception:
            return False

    def select_source(self, name):
        self._engine_write(lambda root: self.probe.select(root, name))

    def select_proxy_mode(self, mode):
        self._engine_write(lambda root: self.probe.select(root, proxy_mode=mode))

    @staticmethod
    def proxy_address():
        from . import proxy
        return proxy.shown()

    def _engine_write(self, write):
        """A choice saved in the engine folder, which may not exist before installing: where Windows does not let this
        account create it there, the error says so in the installation folder failure's words, not as a bare refusal."""
        root = self.engine_root()
        try:
            return write(root)
        except OSError as error:
            from .denied_access import engine_folder_error
            explained = engine_folder_error(error, root)
            if explained is None:
                raise
            raise explained from error

    def speed_test(self):
        self.probe.start(self.engine_root(), self.token)

    def inspect_compatibility(self):
        from .compatibility import check_installation
        try:
            root = self.engine_root()
            if (io_path(root) / 'machine.json').is_file():
                # The hardware check has run (machine.json is there): an unavailable level now means no GPU was identified.
                self.compatibility = dict(check_installation(root, in_all=.5), checked=True)
                if self.compatibility.get('notice'):
                    from .compatibility_copy import notice_text
                    self.notice = Phrase(notice_text(self.compatibility, False), notice_text(self.compatibility, True),
                                         self.ui_language())
        except Exception:       # read before the window opens, and only shown: whatever is wrong with it, the window opens
            log_error('Reading the compatibility setting failed:\n' + __import__('traceback').format_exc())
            self.compatibility = dict(available=False, level=0, automatic=False)

    def device_change(self):
        """The saved graphics card against the one the driver lists now: `{before, after}` or None.

        Read again only when machine.json changes (a finished check rewrites it, which ends the notice), so the
        driver is asked once per installation state and not on every refresh of the page. It is asked in the
        background: a driver that does not answer must not hold the window. None until it has answered.
        """
        try:
            path = io_path(self.engine_root()) / 'machine.json'
            key = (str(path), path.stat().st_mtime_ns)
        except (OSError, ValueError):
            return None
        running = getattr(self, '_device_check', None)
        if getattr(self, '_device_stamp', None) != key and (running is None or not running.is_alive()):
            self._device_check = threading.Thread(target=self._read_device, args=(path, key),
                                                  name='freevideo-device-check', daemon=True)
            self._device_check.start()
        found = getattr(self, '_device_found', None)
        return found[1] if found and found[0] == key[0] else None

    def _read_device(self, path, key):
        from .device_change import changed_device, refresh_device
        try:
            found = changed_device(path.parent)
            # The card was replaced: describe the new one in machine.json without asking anything. Only an
            # installation whose model files suit another kind of card keeps the notice and the check.
            outcome = refresh_device(path.parent) if found else None
            if outcome in ('refreshed', 'unchanged'):
                found = None      # unchanged: the file was written meanwhile, and is read again
            if outcome == 'refreshed':
                key = (key[0], path.stat().st_mtime_ns)
        except Exception:
            found = None
        self._device_found = (key[0], found)
        self._device_stamp = key

    def set_compatibility(self, level, automatic):
        from .compatibility import Store, installed_identity
        root = self.engine_root()
        Store(root).set(installed_identity(root), level, automatic, shown=self.compatibility)
        self.inspect_compatibility()

    def set_compatibility_level(self, level):
        # Only moving the slider to Off clears automatic activation. The
        # independent switch can still enable it again while the level is 0.
        self.set_compatibility(level, False if level == 0 else self.compatibility['automatic'])

    def dismiss_notice(self):
        from .compatibility import Store, installed_identity
        if self.compatibility.get('notice'):
            root = self.engine_root()
            Store(root).acknowledge(installed_identity(root), self.compatibility['notice']['id'])
        self.notice = ''

    def full_log(self):
        from .diagnostics import read_complete
        from .failure_details import redacted_launcher_error
        if self.tail.path is None:
            return self.tail.text
        raw, _ = read_complete(io_path(self.tail.path))
        return redacted_launcher_error(plain_text(raw.decode('utf-8-sig', errors='replace')),
                                       [(self.token, '<REDACTED>')] if self.token else [])

    def _raw_error(self, *, installer=True):
        row = self.controller.state
        errors = [self.error, self.browser_error, self.page_error]
        shortcut = row.get('shortcut') or {}
        if installer:
            errors += [row.get('error', ''), *row.get('errors', [])]
            if not row.get('error'):
                errors.append(self.first_use_failure())
            # With `say` it is a hint beside its key (Windows): everything else is installed and works.
            if shortcut.get('status') == 'failed' and 'say' not in shortcut:
                errors.append(self.both(lambda zh: shortcut.get('error_zh' if zh else 'error') or shortcut.get('error', '')))
        message = plain_text('\n'.join(str(e) for e in errors if e))
        if installer and self.lost_python_shown():
            message += '\nAutomatic repair: ' + self.lost_python_line()
        if installer and row.get('error') and row.get('denied'):
            from .denied_access import text
            from .failure_details import launcher_failure
            # Windows words many refusals alike and often names no file; where it happened travels with the message.
            # Only a permission failure takes the line: the other cards read the first lines of the message.
            if launcher_failure(message)['kind'] in ('permission', 'engine-folder-denied'):
                message = plain_text(self.both(lambda zh: text(row['denied'], zh)) + '\n' + message)
        return message

    def diagnostic_error(self):
        """Full retained causes, including alias failures shown in storage settings."""
        from .failure_details import redacted_launcher_error
        from .offline_errors import alias_failure
        raw = self._raw_error()
        for state in (self.cleaner.state, self.importer.state, self.upgrade.state):
            value = state.get('error') or ''
            if (alias_failure(value) or (state is self.upgrade.state and state.get('status') == 'failed')) and value not in raw:
                raw += ('\n' if raw else '') + value
        if 'NVIDIA driver/nvidia-smi is missing.' in raw:
            # Six reports said the driver was missing without saying whether a card was there.
            from .display_adapters import adapters, report_line
            raw += ('\n' if raw else '') + report_line(adapters())
        from .launcher_issue import cuda_lines
        # A failure about the GPU or the start of ComfyUI also says how many CUDA devices the driver showed.
        raw += ''.join('\n' + line for line in cuda_lines(raw))
        pack_report = self.image_pack_report()
        if pack_report:
            # The existing ZIP exporter retains launcher/error.txt in full.
            # Capture the structured, redacted pack snapshot here before a
            # retry can replace it; collection needs no writable model folder.
            raw += ('\n\n' if raw else '') + 'Image model diagnostic report:\n' + json.dumps(pack_report, ensure_ascii=False, indent=2)
        return redacted_launcher_error(raw, [(self.token, '<REDACTED>')] if self.token else [])

    def preview_report(self):
        """The generation records the next export adds, as the text to show first; empty when there are none."""
        from .diagnostics import generations_record
        root = self.engine_root() if self.folder_chosen() else None
        comfy = None if self.form['new_comfy'] else self.form['comfy'].strip() or None
        self.report_record = generations_record(root, Path(comfy).expanduser() if comfy and root is not None else None)
        return self.report_record.decode('utf-8')

    def draft_report(self):
        """Pack the whole report into a temporary file, so that every file in it can be read before it is saved."""
        if self.report['status'] == 'running':
            return
        from .report_draft import ReportDraft
        self.discard_report()
        try:
            self.preview_report()
        except Exception:
            # The report must still be exportable; it then goes without the records.
            self.report_record = b''
        fallback = None
        if self.folder_chosen():
            root = self.engine_root()
            if root.is_dir():
                fallback = root / '.freevideo' / 'diagnostics'
        try:
            draft = ReportDraft(fallback)
        except OSError as error:
            self.report = dict(status='error', path='', reason=export_reason(error) if export_reason(error) == 'disk' else 'pack',
                               error=str(error))
            return
        # Every draft until the launcher closes, including one still being packed after its window was closed.
        self.report_drafts = [row for row in self.report_drafts if row.folder.exists()] + [draft]
        self.report_draft = draft
        self.export_report(draft.path, draft=draft)

    def save_report(self, output, overwrite=False):
        """Save the report that was read, byte for byte. It stays readable if the save fails."""
        draft = self.report_draft
        if draft is None or self.report['status'] == 'running':
            return
        from .diagnostics import Redactor
        try:
            draft.save(output, overwrite)
        except OSError as error:
            reason = ('in-use' if overwrite and isinstance(error, PermissionError) and Path(output).exists()
                      else export_reason(error))
            replacements = [(self.token, '<REDACTED>')] if self.token else []
            self.report = dict(status='error', path=str(output), reason=reason,
                               error=Redactor(replacements).text(str(error)))
            return
        self.report = dict(status='complete', path=str(output), error='', collection_errors=draft.collection_errors)
        self.report_draft = None
        draft.discard()

    def discard_report(self):
        """Close the report being read without saving it; one still being packed is removed when it is done."""
        draft, self.report_draft = self.report_draft, None
        if draft is None:
            return
        if self.report['status'] != 'running':
            draft.discard()
        if self.report['status'] != 'error':
            self.report = dict(status='idle', path='', error='')

    def remove_report_drafts(self):
        self.report_draft = None
        for draft in self.report_drafts:
            draft.discard()

    def export_report(self, output, overwrite=False, draft=None):
        """Write the report ZIP; overwrite replaces a file the save dialog already asked about."""
        if self.report['status'] == 'running':
            return
        from .diagnostics import collect, Redactor
        # Before an installation folder is chosen, the report holds the launcher's own logs, the error and this computer's
        # summary: the people who cannot install yet are the ones who most need to send one.
        root = self.engine_root() if self.folder_chosen() else None
        # Capture the failure and selected logs before another action changes
        # the screen. Collection does not need a working Python/GPU runtime.
        notes = self.diagnostic_error()
        logs = tuple(path for _, path in self.controller.terminal_sources())
        replacements = [(self.token, '<REDACTED>')] if self.token else []
        # Only records that were shown are saved; none were when no preview was made.
        record, self.report_record = self.report_record, b''
        started = time.monotonic()
        self.report = dict(status='running', path=str(output), error='', files=0)

        def current():
            return draft is None or self.report_draft is draft

        def packed(count):
            # The count is shown only when packing takes longer than a few seconds.
            if current() and self.report.get('status') == 'running':
                self.report = dict(self.report, files=count if draft or time.monotonic() - started > 5 else 0)

        def work():
            target = Path(output)
            # Collection never writes over a file; a confirmed replacement is built beside it and swapped in whole.
            partial = target.with_name('.%s.%s.partial.zip' % (target.name, uuid.uuid4().hex[:8])) if overwrite else target
            replacing = False
            try:
                # The count is read here, off the window's thread, when no ComfyUI start has read it.
                from .launcher_issue import cuda_lines
                text = notes + ''.join('\n' + line for line in cuda_lines(notes, read=True))
                def pack(into):
                    return collect(root, root / 'machine.json' if root is not None else None, None, into,
                                   complete=True, extra_files=logs, notes=text, progress=packed, generations=record)
                try:
                    result = pack(partial)
                except OSError:
                    if draft is None or not current() or not draft.relocate():
                        raise
                    target = partial = draft.path
                    result = pack(partial)
                if draft:
                    draft.collection_errors = len(result['errors'])
                if partial != target:
                    replacing = True
                    os.replace(io_path(partial), io_path(target))
                if current():
                    self.report = dict(status='ready' if draft else 'complete', path='' if draft else str(output),
                                       error='', collection_errors=len(result['errors']))
            except Exception as error:
                # The new file was already written beside the old one, so the folder is writable:
                # Windows refuses the swap when the old file is open elsewhere or read-only.
                reason = 'in-use' if replacing and isinstance(error, PermissionError) else export_reason(error)
                if draft is not None and reason != 'disk':
                    # Nothing was being saved: no folder has been chosen yet.
                    reason = 'pack'
                if current():
                    self.report = dict(status='error', path='' if draft else str(output), reason=reason,
                                       error=Redactor(replacements).text(str(error)))
                    if draft is not None:
                        self.report_draft = None
                        draft.discard()
            finally:
                if draft is not None and not current():
                    draft.discard()
                if partial != target:
                    try:
                        io_path(partial).unlink()
                    except OSError:
                        pass

        threading.Thread(target=work, name='freevideo-export-report', daemon=True).start()

    def engine_update_pending(self):
        """This launcher carries a newer engine than the installed one.

        An older launcher opened later would otherwise offer a downgrade."""
        if not (self.selected and self.controller.state.get('engine_update_available')):
            return False
        # The order the installation check applies: an offered update is never refused there.
        from .release_notes import older
        self.bundled_identity = self.stamped(self.source, self.bundled_identity)
        self.engine_identity = self.stamped((self.selected or {}).get('source'), self.engine_identity)
        return not older(self.bundled_identity[1], self.engine_identity[1])

    def update_key(self):
        """The current reminder: a newer launcher first, then the bundled engine."""
        row = self._update_row()
        if row.get('candidate') and row.get('status') in ('available', 'downloading', 'ready', 'error', 'cancelled'):
            return 'launcher:' + str(row['candidate'].get('revision', ''))
        if self.engine_update_pending():
            return 'engine:' + __version__
        return ''

    def dismiss_update(self):
        if self.update_launch:          # the new version is being started: that is not taken back
            return
        self.pending_update = None
        self.update_hold = self.update_force = self.update_background = self.update_after_failure = False
        self.bridge_pending = False
        if self.action_notice == 'update_queued':
            self.action_notice = ''
        self._snooze_update()
        self.update_intent = None
        self.update_waiting, self.update_waits_since = False, None
        if self.updater and (self.updater.state['status'] == 'downloading'
                             or self.updater.state.get('retry_operation') == 'download'):
            self.updater.cancelled.set()
            self.updater.stop()

    def _snooze_update(self):
        key = self.update_key()
        if key:
            self.update_snoozed = dict(self.update_snoozed, **{key: time.monotonic() + SNOOZE_SECONDS})

    def _unsnooze(self):
        key = self.update_key()
        self.update_snoozed = {k: v for k, v in self.update_snoozed.items() if k != key}

    def check_update(self, token=''):
        if not self.updater:
            return
        self.action_notice = 'checking_update'
        if self.updater.busy:
            self.pending_check = token
            return
        self.pending_check = None
        if token.strip():
            self.updater.token = token.strip()
        self.update_checked = time.monotonic()
        self.updater.run('check')

    def _app_moved(self):
        """The Mac app was moved while it runs: nothing can take its place until it is opened again from where it is now."""
        from . import mac_app_update
        return bool(self.updater and self.updater.current.get('packaging') == 'app' and mac_app_update.moved())

    def _open_release_page(self):
        """A package the user installs themselves (macOS app, Windows folder): the release
        page opens and the reminder closes. True when this update was handled that way."""
        row = self.updater.state if self.updater else {}
        from .launcher_update import manual_install, release_page
        if not (row.get('candidate') and row.get('status') != 'checking'
                and manual_install(self.updater.current, self.updater)):
            return False
        from .windows_ux import open_browser
        self.pending_update = None
        self.update_intent = None
        try:
            opened = open_browser(release_page(self.updater.current))
        except OSError:
            opened = False
        if opened:
            self.action_notice = ''
            self._snooze_update()
        else:
            self.action_notice = 'update_page_failed'
        return True

    def update(self, token='', source='launcher', hold=False, force=False, background=False):
        """One explicit update: the newest launcher if one is known, otherwise
        the engine bundled with this launcher. Downloading, waiting for running
        ComfyUI jobs and restarting continue from tick()."""
        if self.engine_updating or self.update_restarting:
            return
        if self.update_key() and self._app_moved():
            self.pending_update = self.update_intent = None
            self._snooze_update()
            self.update_moved = True
            if source == 'browser':
                self.attention += 1     # asked for on the page; the answer is in this window
            return
        if self._open_release_page():
            return
        if (self.background_download_busy() and not self.controller.busy
                and not self.importer.busy and not self.cleaner.busy and not self.archives_busy
                and not self.closing and not self.upgrade.active and not self.model_switch):
            # An explicit update goes first. The image model download is the long, quiet kind and
            # keeps what it has; it carries on from there after the update.
            for installer in (self.image_installer, self.h3_installer):
                if installer:
                    installer.hold()
            if self.prompt_installer:
                self.prompt_installer.cancel()
        if self.task_busy() or self.updater and self.updater.busy:
            self.pending_update = (token, source, hold, force)
            if not background:
                self.update_background = False      # asked for now: the download under way by itself is shown from here on
            self.action_notice = 'update_queued'
            return
        self.pending_update = None
        self.update_hold = hold and not force
        self.update_background = background and self.update_hold
        self.update_after_failure = False
        self.update_force = force
        if self.action_notice == 'update_queued':
            self.action_notice = ''
        self.repair_request = None
        if self.updater and token.strip():
            self.updater.token = token.strip()
        self.update_source = source
        self.queue_state = None
        row = self.updater.state if self.updater else {}
        if self.updater and row.get('candidate') and row.get('status') != 'checking':
            self._unsnooze()
            self.update_intent = 'launcher'
            if row['status'] == 'ready':
                if self.update_hold:
                    self._remember_held(row)
                    self.update_intent, self.update_waiting, self.update_waits_since = None, False, None
                else:
                    self._restart_when_idle()
            elif not self.updater.busy:
                self.updater.run('download', row['candidate'], **({'background': True} if self.update_background else {}))
        elif self.engine_update_pending():
            self._unsnooze()
            self.update_intent = 'engine'
            self._update_engine_when_idle()
        elif self.updater and not self.updater.busy:
            self.update_intent = 'check'
            self.update_checked = time.monotonic()
            self.updater.run('check')

    def _queue_busy(self, any_server=False):
        """True or False once known for a server this launcher owns, None before. An engine update
        also waits for a server another program started: it moves the same installation. An answer nobody kept asking
        for is not known any more: a video may have started since, and what is about to happen would end it."""
        owns = getattr(self.controller, 'owns_server', None)
        if not any_server and (not callable(owns) or owns() is not True):
            return False
        now = time.monotonic()
        if now - self.queue_polled > 2 * QUEUE_POLL_SECONDS:
            self.queue_state = None
        if (self.queue_thread is None or not self.queue_thread.is_alive()) and (
                self.queue_state is None or now - self.queue_polled >= QUEUE_POLL_SECONDS):
            from .comfy_launcher_runtime import held_waiting, pictures_held, pictures_left, queue_busy
            url = (self.controller.selection or self.selected or {}).get('url') or self.form['url']
            self.queue_polled = now
            def poll():
                # Off the UI thread: a stalled server must not freeze the window.
                videos = queue_busy(url)
                self.queue_pictures = not videos and pictures_left(url) > 0
                self.queue_held = held_waiting(url) if videos else pictures_held(url) if self.queue_pictures else 0
                self.queue_state = videos or self.queue_pictures
            self.queue_thread = threading.Thread(target=poll, name='freevideo-queue', daemon=True)
            self.queue_thread.start()
        return self.queue_state

    def _makes_videos(self):
        """For a thread of its own: it waits for the answer. Not where the person restarts without waiting for the video."""
        from .comfy_launcher_runtime import queue_busy
        if self.update_force or self.controller.state.get('status') not in ('open', 'restart-required'):
            return False
        return queue_busy((self.controller.selection or self.selected or {}).get('url') or self.form['url'])

    queue_held = 0   # of the queue the last poll found busy: the videos, or the pictures alone, a paused queue holds back
    queue_pictures = False   # it is busy with pictures alone

    def held_videos(self):
        """The videos or pictures a paused queue holds back, for what is waiting for that queue to empty."""
        return self.queue_held if self.queue_state else 0

    def _foreign_server(self):
        """Whether this installation's FreeVideo, not started by this launcher, answers at the address; None before known."""
        owns = getattr(self.controller, 'owns_server', None)
        if callable(owns) and owns() is True:
            return False
        now = time.monotonic()
        if (self.foreign_thread is None or not self.foreign_thread.is_alive()) and (
                self.foreign_state is None or now - self.foreign_polled >= QUEUE_POLL_SECONDS):
            from .comfy_launcher_runtime import same_installation, server_info
            selected = dict(self.controller.selection or self.selected or {})
            url = selected.get('url') or self.form['url']
            self.foreign_polled = now
            def poll():
                # Off the UI thread, like the queue poll. Another program's server
                # at this address is not FreeVideo, which then takes a free port.
                info = server_info(url)
                self.foreign_state = bool(selected.get('engine')) and same_installation(info, selected)
            self.foreign_thread = threading.Thread(target=poll, name='freevideo-server', daemon=True)
            self.foreign_thread.start()
        return self.foreign_state

    def _installation_ready(self):
        try:
            return json.loads((io_path(self.engine_root()) / 'machine.json').read_text(encoding='utf-8')).get('ready') is True
        except (OSError, ValueError, AttributeError):
            return False

    def _remember_held(self, row):
        """A downloaded update the person put off: install it at the next launcher start."""
        from .launcher_update import remember_next_start
        try:
            remember_next_start(self.updater.root, row['candidate'], automatic=self.update_background)
            self.held_next_start = row['candidate'].get('revision')
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass

    def _note_relaunch(self):
        """#1493: whether an update hand-over started this launcher, and whether it was opened afresh by the one before.
        Only a packaged launcher restarts itself; an unreadable record is no record (opening never fails on it)."""
        if not getattr(sys, 'frozen', False):
            return
        from .launcher_update import started_by_update, take_relaunch
        try:
            self.handed_off = bool(started_by_update(self.updater.current, self.updater.root))
            reason = take_relaunch(self.updater.root)
            # After a switch of versions a start that ends silently still gets its one more try.
            self.relaunch_start, self.relaunched = reason is not None, reason not in (None, 'version-switch')
        except Exception:
            log_error('Reading the launcher restart records failed:\n' + __import__('traceback').format_exc())

    def _recover_silent_start(self):
        """#1493: a start whose page service ended with a non-zero code and no output, in a launcher an update started or
        one whose engine is another version, is made again once from this launcher opened afresh. The person only sees
        FreeVideo start; when that start ends the same way too, the card says so in one sentence."""
        row = self.controller.state
        if (self.relaunched or self.relaunch_tried or self.closing or self.smoke or not self.updater
                or not getattr(sys, 'frozen', False) or getattr(self.controller, 'busy', False)
                or row.get('status') != 'failed' or row.get('action') not in ('launch', 'connect') or not row.get('silent_exit')):
            return
        if not (self.handed_off or row.get('engine_update_available')):
            return
        # A newer version that installs by itself goes first (failed_start_update_due): it replaces the launcher anyway,
        # and opening this one afresh would end its download.
        if (self.update_after_failure or self.updater and self.updater.busy or self.failed_start_update_due(ask=False)):
            return
        self.relaunch_tried = True
        from .launcher_update import relaunch_self
        self.persist()
        self.closing = True   # set first: the new launcher asks this one and is told it is closing
        try:
            relaunch_self(self.updater.root, 'silent-start-exit')
        except Exception:
            self.closing = False
            import traceback
            log_error('Opening the launcher afresh after a silent start failed:\n' + traceback.format_exc())

    def lost_python(self):
        """The start that failed last did so because FreeVideo's Python is gone."""
        from .failure_details import lost_python_start
        row = self.controller.state
        return row.get('status') == 'failed' and lost_python_start(row.get('error'))

    def lost_python_shown(self):
        from .failure_details import ORPHANED_PYTHON
        row = self.controller.state
        return row.get('status') == 'failed' and bool(re.search(ORPHANED_PYTHON, str(row.get('error') or '')))

    def missing_python(self):
        """The Python file the installation runs on and that is not there, or ''. The error itself names no folder."""
        from .page_environment import missing_interpreter
        try:
            engine = self.installation_engine()
            return missing_interpreter(engine) if engine else ''
        except (OSError, ValueError):
            return ''

    def lost_python_state(self):
        """What the card says of the repair (failure_details.LOST_PYTHON_CARDS)."""
        if self.lost_python_tried:
            return 'again' if self.lost_python_result == 'finished' else 'unfinished'
        return 'waiting' if self.selected and not self.can_repair() else ''

    def lost_python_line(self):
        """The same for the details and the report, in fixed words: whether it was made and where it stopped."""
        if getattr(self.controller, 'fixed_environment', False) is True:
            return 'not available for an installation from offline packages'
        if not self.lost_python_tried:
            return 'not made yet; another task is running' if self.selected and not self.can_repair() else 'not made yet'
        return {'finished': 'finished; the Python file is missing again',
                'stopped': 'stopped' + (' at the step ' + self.lost_python_step if self.lost_python_step else ' at the check of the installation'),
                }.get(self.lost_python_result, 'started')

    def _follow_lost_python(self, row):
        """How far the repair got, kept after its own card is gone."""
        if not self.lost_python_result or self.lost_python_result in ('stopped', 'finished') or row.get('status') in ('running', None):
            return
        if row.get('action') == 'install' and not self.lost_python():
            if row.get('status') in ('failed', 'cancelled'):
                step = re.search(r'^(?:Setup failed: )?(?:[\w.]+: )?Failed step: ([\w-]+)', str(row.get('error') or ''), re.M)
                self.lost_python_result, self.lost_python_step = 'stopped', step[1] if step else 'install'
            elif row.get('status') in ('ready', 'open', 'restart-required'):
                self.lost_python_result = 'finished'
        elif row.get('action') in ('launch', 'connect', 'install'):
            self.lost_python_result = 'finished' if self.lost_python_result == 'installing' else 'stopped'
        elif row.get('status') in ('failed', 'cancelled') or row.get('errors'):
            self.lost_python_result = 'stopped'

    def _set_up_again(self):
        """Restore this installation as it was accepted, without a review, then open FreeVideo."""
        self.lost_python_tried = self.lost_python_install = True
        self.lost_python_result, self.lost_python_step = 'checking', ''
        self.remember(self.selected, persist=False)
        if self.take_back_offline():
            return
        self.repair_request = self.installed_form(dict(self.form, repair=True))
        self.persist()
        self.controller.run('inspect', self.setup_values(self.repair_request))
        self.page = 'progress'
        self.model_groups = []
        self.started = time.monotonic()

    def _repair_lost_python(self):
        """#1505: a start that ended with Windows' "No Python at ..." (an environment's python.exe whose interpreter was
        removed, often by security software) sets the installation up again once, as Setup does for that environment
        (bootstrap.environment_python_orphaned), and FreeVideo opens when it is done; the files that are still in place
        are kept. When the repair cannot be made, its own failure card says so, with Retry."""
        row = self.controller.state
        if (self.lost_python_tried or self.closing or self.page not in ('launcher', 'progress') or getattr(self.controller, 'busy', False)
                or not (self.lost_python() or self.lost_python_shown() and row.get('action') in ('launch', 'connect'))
                or not self.can_repair()):
            return
        self._set_up_again()

    def _start_after_exit(self):
        """FreeVideo ended by itself while it was open: it is started again at once, as the person's own click would. The page
        that is open finds it at the same address. Ending again within EXIT_AGAIN seconds shows the card instead, and so
        does an exit while something else is under way here."""
        now, last = time.monotonic(), self.exit_started
        if (last is not None and now - last < EXIT_AGAIN or self.closing or self.smoke or self.page not in ('launcher', 'progress')
                or self.controller.state.get('status') != 'restart-required' or self.update_intent or self.pending_update or self.pending_action
                or self.task_busy(downloads=False) or self.updater and self.updater.busy):
            return
        self.exit_started = now
        self._start_again()

    def _start_after_stop(self):
        """The second half of the person's Restart, once FreeVideo has ended. On the launch page it goes on beside a download of
        models, as Launch does."""
        if not self.restarting or (self.task_busy(downloads=False) if self.page != 'launcher' else
                                   self.controller.busy or self.importer.busy or self.cleaner.busy or self.archives_busy
                                   or self.closing or self.model_switch or self.engine_updating):
            return
        asked, ended = self.restarting, self.controller.state.get('status') == 'ready'
        if asked == 'stop' and ended and not self.closing and self.page not in ('launcher', 'progress'):
            return                      # another page is open: it starts when the person comes back from there
        self.restarting = ''
        if asked == 'stop' and ended and not self.closing:
            self._start_again()
            self.restarting = 'start'

    def _start_again(self):
        """Start FreeVideo at the address it had. The page that is open is used again: nobody asked for another."""
        opened = self.page_opened
        try:
            self.action('primary')
            self.page_opened = opened
        except Exception as error:
            self.error = str(error)

    relaunch_engine = False   # the engine asked to be started again (plugin_restart), once nothing is being made

    def _relaunch_engine_when_idle(self):
        """A plugin the registry stopped keeps threads it started until the engine restarts, so the engine asks for it
        ('relaunch'): once nothing is being made the engine stops, then starts as the person's own Start would
        (_start_after_relaunch). Only an engine this launcher started; never under an update or another operation."""
        if not self.relaunch_engine or self.task_busy() or self.update_restarting:
            return
        owns = getattr(self.controller, 'owns_server', None)
        if not callable(owns) or owns() is not True:
            self.relaunch_engine = False   # not this launcher's engine: nothing of ours to restart
            return
        if self._queue_busy() is not False:
            return   # a video is being made, or not known yet: looked at again at the next tick
        self.relaunch_engine = False
        self.relaunch_start = True
        self.queue_state = None
        self.controller.run('stop_engine')

    def _start_after_relaunch(self):
        """The start the launcher that opened this one could not make: made once, as the person's own click would."""
        if (not self.relaunch_start or self.closing or getattr(self.controller, 'busy', False) or self.page != 'launcher'
                or not self.selected or self.controller.state.get('status') in ('running', 'open')):
            return
        self.relaunch_start = False
        try:
            self.action('primary')
        except Exception as error:
            self.error = str(error)

    def _restart_when_idle(self):
        if self.task_busy(downloads=False):
            return
        row = self.updater.state
        if row.get('status') != 'ready' or self.update_restarting:
            return
        if self._app_moved():
            # Moved while the download or a video was waited for: the update is offered again, and its key says what to do.
            self.update_intent, self.update_waiting, self.update_waits_since = None, False, None
            return
        if self.next_start_install:
            busy = self._queue_busy(any_server=True)
            if busy is None:
                return
            if busy:
                # Generations still run from before: keep the note, try at the next start.
                self.next_start_install = False
                self.update_intent, self.update_waiting, self.update_waits_since = None, False, None
                self.updater.run('check', background=True)
                return
        else:
            # A restart the page confirmed does not wait for the queue.
            busy = False if self.update_force else self._queue_busy()
        self.update_waiting = bool(busy)
        if busy is not False:
            self.update_waits_since = None          # it waits for the generation now, not for the download
            return
        if self._waits_for_downloads():
            return
        from .launcher_update import ask_again, handoff, launch_download, overtaken
        if time.monotonic() < self.update_start_retry_at:
            return  # Security software may still be examining the new file: tick tries again after the wait.
        if ask_again(row):
            self.updater.run('download', row['candidate'])  # the whole file is used as it is; only the question is new
            return
        newest = overtaken(self.updater, row)
        if newest is not None:
            # The launcher that opened beside this one fetched it, so it is started as it is: a source update of a version
            # in between is not here, and asking for the download would fetch the full package. Kept in the state, for a
            # start that is refused is tried again.
            row = self.updater.state = dict(row, candidate=newest)
        self.persist()
        source, pages, root, token = self.update_source, self.controller.state.get('status') == 'open', self.updater.root, self.updater.token

        def launch():
            handoff(row['candidate'], root, source, pages=pages)
            launch_download(row['candidate'], root, token=token)
        # Beside the window: the whole file is compared once more, and Windows may look at it before it lets it start. The window answers meanwhile.
        self.update_launch, self.update_restarting = Beside(launch), True
        self._update_launched()

    def _update_launched(self):
        """The new version was started, or why not. Asked at each tick until that is known."""
        from .launcher_update import DownloadedLauncherUnavailable, LauncherStartBlocked, START_RETRY_WAITS
        if not self.update_launch.done(LAUNCH_SECONDS):
            return
        launch, self.update_launch, self.update_restarting = self.update_launch, None, False
        row = self.updater.state
        try:
            launch.result()
        except DownloadedLauncherUnavailable:
            self.error = ''
            self.updater.run('download', row['candidate'])
            return
        except LauncherStartBlocked as error:
            if error.retryable and self.update_start_failures < len(START_RETRY_WAITS):
                self.update_start_retry_at = time.monotonic() + START_RETRY_WAITS[self.update_start_failures]
                self.update_start_failures += 1
                self.update_intent = 'launcher'  # tick comes back here once the wait is over
                return
            self.update_start_failures, self.update_start_retry_at = 0, 0.
            self.update_blocked_path = str(error.path)
            self.update_intent = None
            raise
        except Exception:
            self.update_intent = None
            raise
        self.update_start_failures, self.update_start_retry_at, self.update_blocked_path = 0, 0., ''
        if self.next_start_install:
            from .launcher_update import forget_next_start
            try:
                forget_next_start(self.updater.root)
            except OSError:
                pass
        self.update_restarting = self.stops_for_update = True
        self._write_bridge_status(force=True)
        self.closing = True

    def engine_still_outdated(self):
        """Compare again before an engine update starts: the offer was made when the launcher opened, and the code
        may be in place by now (or a file could not be read then). When it is, the offer is withdrawn quietly."""
        outdated = getattr(self.controller, 'engine_outdated', None)
        if outdated is None or outdated():
            return True
        self.controller.state = dict(self.controller.state, engine_update_available=False)
        self.update_waiting, self.update_waits_since = False, None
        self.action_notice = 'engine_current'
        return False

    def _update_engine_when_idle(self):
        if self.task_busy(downloads=False):
            return
        busy = self._queue_busy(any_server=True)
        self.update_waiting = bool(busy)
        if busy is not False:
            self.update_waits_since = None          # it waits for the generation now, not for the download
            return
        if self._waits_for_downloads():
            return                      # a model download still holds files: tick comes back to this
        self.repair_request = None
        self.update_intent = None
        if not self.engine_still_outdated():
            return
        self.engine_updating = self.engine_autoinstall = True
        self.engine_update_from = dict(status=self.controller.state.get('status'), url=self.controller.state.get('url'))
        # Open pages reload themselves after the restart; without any, open
        # the browser as soon as ComfyUI is ready.
        self.reload_expected = (self.update_source == 'browser' or self.resume_pages
                                or self.controller.state.get('status') == 'open')
        self.browser_attempted = False
        self.port_notice_url = None
        self.browser_wait = None
        self.persist()
        form = self.installed_form(self.form)
        # Kept for a retry, which goes on without asking: from the form alone it would plan the video model too.
        self.repair_request = form if form is not self.form else None
        self.controller.run('inspect', self.setup_values(form))
        self.page = 'progress'
        self.model_groups = []
        self.started = time.monotonic()

    def _tick_updates(self):
        self.updates_ticked = True
        if self.update_launch:
            self._update_launched()
            self._write_bridge_status()
            return
        if self.unattended:
            return
        now = time.monotonic()
        updater = self.updater
        self.note_running_version()
        self._go_back_when_asked(now)
        if updater:
            updater.poll(allow_download=not (self.controller.busy or self.importer.busy or self.cleaner.busy))
        if (updater and self.pending_check is not None and not updater.busy and not self.closing
                and not self.update_intent and not self.pending_update):
            self.check_update(self.pending_check)
        if (self.action_notice == 'checking_update' and self.pending_check is None
                and updater and not updater.busy and updater.state.get('status') != 'checking'):
            self.action_notice = ''
        if (updater and self.update_intent is None and not self.pending_update and not updater.busy and now - self.update_checked >= CHECK_SECONDS
                and not updater.retry
                and updater.state.get('status') in ('idle', 'current', 'available', 'error', 'cancelled')):
            self.update_checked = now
            updater.run('check', background=True)
        if self.resume_until:
            self._check_resumed(now)
        if updater and updater.current.get('packaging') == 'app' and sys.platform == 'darwin':
            # A new app has to run for a while before the old one beside it is deleted.
            self.settle_at = self.settle_at or now + SETTLE_SECONDS
            if now >= self.settle_at:
                self.settle_at = float('inf')
                from . import mac_app_update
                app = mac_app_update.current_app()
                if app is not None:
                    mac_app_update.settle(app)
        if self.bridge and now - self.bridge_polled >= 1:
            self.bridge_polled = now
            from .launcher_bridge import take_request
            from .launcher_bridge import take_settings
            for setting in take_settings(self.bridge):
                self.acted()            # chosen on the page: the window shows it in this same round
                if setting['action'] == 'version':
                    self.change_version(setting.get('direction'))
                elif setting['action'] == 'auto_update':
                    self.choose_auto_update(setting.get('on'), setting.get('asked'))
            request = take_request(self.bridge)
            if request and request['action'] in ('download', 'restart'):
                self.bridge_pending = False
                self.update(source='browser', hold=request['action'] == 'download',
                            force=request['action'] == 'restart')
            elif request and request['action'] == 'models':
                self.open_offline_models(short=True)        # refused while files are being worked on; the page's key can be pressed again
            elif request and request['action'] == 'cancel':
                self.bridge_pending = False
                if self.update_intent or self.pending_update:
                    self.dismiss_update()
            elif request and request['action'] == 'relaunch':
                self.relaunch_engine = True   # the engine asks for its own restart (plugin_restart)
            elif request or (self.bridge_pending and not self.controller.busy):
                self.bridge_pending = False
                self.update(source='browser')
        due = self.auto_update_due() or self.failed_start_update_due()
        if due == 'failed-start':
            # FreeVideo could not start and a newer version is known: it is fetched and put in now, as an update the
            # person asked for (nothing runs to be interrupted); the new version then starts by itself.
            self.failed_start_updated = self.update_key()
            self.update(source='launcher')
            self.update_after_failure = True
        elif due:
            # Not asked yet: downloaded and checked quietly, installed at the next start (nothing restarts now).
            self.update(source='launcher', hold=due == 'next-start', background=due == 'next-start')
        if self.pending_update and not self.task_busy() and not (updater and updater.busy):
            token, source, *rest = self.pending_update
            self.update(token, source, *rest)
        row = updater.state if updater else {}
        if self.update_intent == 'check' and updater and not updater.busy:
            self.update_intent = None
            if row.get('candidate') or self.engine_update_pending():
                self.update(source=self.update_source)
        elif self.update_intent == 'launcher' and updater and not updater.busy:
            if row.get('status') == 'ready':
                if self.update_hold:
                    self._remember_held(row)
                    self.update_intent, self.update_waiting, self.update_waits_since = None, False, None
                else:
                    self._restart_when_idle()
            elif row.get('status') != 'downloading' and not row.get('retry_at'):
                self.update_intent, self.update_waiting, self.update_waits_since = None, False, None
                self.next_start_install = False
        elif self.update_intent == 'engine':
            self._update_engine_when_idle()
        self._write_bridge_status()

    def _check_resumed(self, now):
        if now >= self.resume_until or self.update_intent:
            self.resume_until = 0.
        elif self.engine_update_pending() and now - self.resume_polled >= 1:
            self.resume_polled = now
            from .launcher_update import resumed_update
            resumed = resumed_update(self.updater.current, self.updater.root)
            if not resumed:
                from .update_rollback import switch_asked
                self.switching_from = switch_asked(self.updater.root, self.updater.current)
                resumed = self.switching_from and dict(source='launcher', pages=False)
            if resumed:
                self.resume_until = 0.
                if resumed['source'] == 'start':
                    self.updated_at_start = self.updater.current.get('product_version') or __version__
                self.update_intent = 'engine'
                self.update_source = 'launcher' if resumed['source'] == 'start' else resumed['source']
                self.resume_pages = resumed.get('pages', False)

    def _clients_connected(self):
        """A FreeVideo page reconnected to the restarted server."""
        now = time.monotonic()
        if now - self.clients_polled < 1:
            return False
        self.clients_polled = now
        from .app_entry import base_url
        from .comfy_launcher_runtime import ask_unreachable, get_json
        try:
            return get_json(base_url(self.controller.state['url']) + '/freevideo/updates', timeout=1).get('clients', 0) > 0
        except (OSError, ValueError, KeyError, AttributeError) as error:
            return bool(ask_unreachable(self.controller.state.get('url') or '', error, 'clients', timeout=1))

    def update_phase(self):
        row = self._update_row()
        if self.update_restarting:
            return 'restarting'
        if self.engine_updating:
            return 'engine'
        if self.update_waiting:
            return 'waiting'
        if row.get('status') == 'downloading':
            return 'downloading'
        if self.update_intent and row.get('status') == 'checking':
            return 'checking'
        if self.selected and self.page == 'progress' and self.controller.state.get('status') == 'review':
            return 'review'
        return ''

    def model_phase(self):
        """For open pages: switching to the int8 model restarts our ComfyUI once."""
        if self.model_switch:
            return 'switching'
        state = self.upgrade.state
        if state.get('status') == 'downloaded' and not state.get('waiting'):
            return 'waiting'
        return ''

    def source_stamp(self, source):
        """(version, built_at) of an engine source; a source checkout has neither."""
        if not source:
            return '', 0
        if self.installed_versions is None:
            self.installed_versions = {}
        if str(source) not in self.installed_versions:
            package = io_path(source) / 'freevideo_engine'
            try:
                identity = json.loads((package / 'build-identity.json').read_text(encoding='utf-8'))
                stamp = str(identity['version']), int(identity['built_at'])
            except (OSError, ValueError, KeyError, TypeError):
                try:
                    stamp = (package / 'build-version.txt').read_text(encoding='utf-8').strip(), 0
                except OSError:
                    stamp = Path(source).name.split('-')[0], 0
            self.installed_versions[str(source)] = stamp
        return self.installed_versions[str(source)]

    def installed_version(self):
        return self.source_stamp((self.selected or {}).get('source'))[0]

    @staticmethod
    def stamped(source, cached):
        """(key, stamp) of an engine source, read again only when its stamp file changes."""
        if not source:
            return (None, {})
        try:
            changed = (io_path(source) / 'freevideo_engine' / 'build-identity.json').stat().st_mtime_ns
        except OSError:
            changed = None
        key = (plain(source), changed)
        if cached is not None and cached[0] == key:
            return cached
        from .desktop_runtime import source_release
        return (key, source_release(source))

    def engine_release(self):
        """The stamp of the engine the selected installation runs."""
        self.engine_identity = self.stamped((self.selected or {}).get('source'), self.engine_identity)
        return self.engine_identity[1]

    def installed_product_version(self):
        """The product version of the engine the selected installation runs, if it says."""
        source = (self.selected or {}).get('source')
        try:
            value = json.loads((io_path(source) / 'freevideo_engine/release_notes.json').read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            return None
        return value.get('product_version') if isinstance(value, dict) else None

    def _update_row(self):
        """What the update client holds of an update. While it fetches an earlier version for a switch its state is that
        version, which is no update: then the one known before."""
        if self.updater and (self.version_switch or {}).get('phase') in ('downloading', 'working'):
            return dict(status='current', candidate=self.updater.available)
        return self.updater.state if self.updater else {}

    def update_view(self):
        from .release_notes import installed_details, public_details
        if self.release_details is None:
            self.release_details = installed_details(Path(__file__).parent, __version__)
        row = dict(self._update_row()) if self.updater else dict(status='development')
        # Only display fields from the update manifest, never access tokens.
        view = {k: row[k] for k in ('status', 'error', 'progress', 'candidate', 'stage') if k in row}
        if self.update_background and row.get('status') == 'downloading':
            view['background'] = True
        if self.update_after_failure and row.get('status') in ('downloading', 'error'):
            view['after_failure'] = True
        from .launcher_update import manual_install, release_page
        if row.get('error_code'):
            # The name goes in after the translation: with it no language file would hold the sentence.
            view['error'] = self.named(self.update_error(row), row.get('exception'))
            if view.get('after_failure') and row['error_code'] not in ('connection', 'blocked'):
                # The start failed and so did the new version: only a lost network is one to check. No word of a later
                # retry: the person is at this page to start FreeVideo now.
                view['after_failure_reason'] = self.named(self.update_error(dict(row, retry_at=None)), row.get('exception'))
                if row['error_code'] in ('withdrawn', 'denied'):
                    # The first alone: withdrawn's second sentence says the installed version works, and that is the one that did
                    # not start; what follows the reason here already says to try again.
                    view['after_failure_reason'] = re.sub(r'(?<=[.。।]).*', '', view['after_failure_reason'], flags=re.S)
            if row['error_code'] == 'withdrawn':
                view['withdrawn'] = True    # nothing failed and nothing is left to retry, download or report
        view['release_page'] = release_page(self.updater.current) if self.updater else ''
        if self.updater and self.updater.install_failed and view.get('candidate'):
            # The new app did not go in and the old one is back: the reminder says so.
            from .launcher_update import mac_install_failure
            reason = self.both(lambda zh: mac_install_failure(self.updater.install_failed_reason, zh))
            first = self.t(*ACTION_COPY['update_install_failed'])
            # Sentences that end in a full stop of their own (Chinese, Japanese) need no space between them.
            view['status'], view['error'] = 'error', first + (('' if first.endswith(('。', '．', '！', '？')) else ' ') + reason if reason else '')
        key = self.update_key()
        view.update(engine=self.engine_update_pending(), current=__version__,
                    current_release=public_details(self.updater.current) if self.updater else self.release_details,
                    engine_release=self.engine_release(),
                    installed=self.installed_version(), phase=self.update_phase(), key=key, held=self.held_videos(),
                    waits_for='download' if self.update_waiting and self.update_waits_since is not None else '',
                    channel=self.updater.current.get('channel') if self.updater else None,
                    track=self.updater.current.get('track', 'stable') if self.updater else 'stable',
                    # A moved app keeps its Update key, which says what to do.
                    manual=bool(self.updater and not self._app_moved() and manual_install(self.updater.current, self.updater)),
                    moved=self.update_moved,
                    check_requested=self.pending_check is not None or row.get('status') == 'checking',
                    check_text=self.t(*ACTION_COPY['checking_update']))
        # Versions between the one in use and the update, so skipped notes are not lost.
        from .release_notes import since
        current = view['current_release'] or {}
        view['candidate_earlier'] = since(view.get('candidate'), current.get('product_version')) if view.get('candidate') else []
        view['engine_earlier'] = since(current, self.installed_product_version()) if view['engine'] else []
        due = ((view.get('candidate') and row['status'] in ('available', 'ready', 'error'))
               or (view['engine'] and self.page == 'launcher'))
        # The version just left by going back is not offered again; a later one is.
        left = self.rollback_skipped()
        hidden = bool(left and (view.get('candidate') or {}).get('product_version') == left)
        view['skipped'] = left
        view['rollback'] = self.rollback_view()
        view['automatic'] = self.auto_update_view()
        view['remind'] = bool(key and due and self.update_snoozed.get(key, 0) <= time.monotonic()
                              and not self.update_intent and not view['phase'] and not hidden)
        view['media'] = self.release_media_view(view)
        return view

    def rollback_skipped(self):
        """The version left by going back, which no update offers again; '' when none."""
        if not self.updater:
            return ''
        from . import update_rollback
        try:
            root = self.updater.root
            return self.seen(('version left', str(root)), lambda: update_rollback.skipped(root))
        except (TypeError, ValueError):
            return ''  # No launcher home to read (a session without one)

    def rollback_view(self):
        """Going back / forward on the version page: the versions, the room they hold, and a switch in progress."""
        if not self.updater or not self.running_executable():
            return None
        if self.updater.current.get('packaging') == 'app':
            from . import mac_app_update
            if not mac_app_update.replaceable():
                return None     # started from the disk image, or from a folder that cannot be written
        from . import update_rollback
        try:
            opens = self.opens_offline()
            view = dict(update_rollback.view(self.updater.root, self.updater.current, opens), switching=self.version_switch,
                        refused=self.version_refused)
            if opens is not None and not (view['back'] or view['earlier'] or view['forward']):
                view.update(offline=True)
            if not self._open_now():
                view.update(back_starts=False, earlier_starts=False)
            for way in ('back', 'earlier'):
                if view.get(way):
                    view.update({way + '_' + key: size for key, size in self._models_there(view[way], view.get(way + '_download_bytes') or 0).items()})
            return view
        except (TypeError, ValueError, KeyError, OSError):
            return None  # an unreadable ledger offers no way back and never breaks the launcher's view

    def _models_there(self, version, package):
        """What an earlier version downloads beside its own `package` before it can make videos: {model_bytes, and short_bytes when
        the disk lacks room for all of it}, or {} when nothing. Looked at once a minute: the view is made
        many times a second, and reading the lists of files takes a twentieth of one."""
        engine = (getattr(self, 'selected', None) or {}).get('engine')
        if not engine:
            return {}
        key, now = (engine, version, package), time.monotonic()
        seen = self.models_there or {}
        if key not in seen or now - seen[key][0] >= 60:
            from . import prepared_model
            found = {}
            try:
                models = prepared_model.fetched_by(engine, version)
                if models:
                    short = prepared_model.short_of(engine, models, package, Path(self.updater.root) / 'updates')
                    found = dict(model_bytes=models, **({'short_bytes': short} if short else {}))
            except (OSError, ValueError, KeyError, TypeError):
                pass            # not known now: the way back is offered as ever
            self.models_there = seen = {**{each: row for each, row in seen.items() if now - row[0] < 60}, key: (now, found)}
        return seen[key][1]

    def _open_now(self):
        """Whether this launcher has FreeVideo open: it opens again after a switch of versions only then."""
        controller = getattr(self, 'controller', None)
        owns = getattr(controller, 'owns_server', None)
        state = getattr(controller, 'state', None)
        return isinstance(state, dict) and state.get('status') == 'open' and callable(owns) and owns() is True

    def opens_offline(self):
        """None for an ordinary installation. For one made from offline packages, whether it can open a version (a ledger row):
        only one whose engine code ran with this very environment before (PortableController.ran_here)."""
        from . import engine_binding, update_rollback
        from .portable_launcher import PortableController
        controller, engine = getattr(self, 'controller', None), (getattr(self, 'selected', None) or {}).get('engine')
        if isinstance(controller, PortableController):
            return lambda row: controller.can_switch() and update_rollback.knows_offline(row) and controller.ran_here(row.get('source'))
        if isinstance(engine, str) and engine != '' and engine_binding.from_package(engine):
            return lambda row: False
        return None

    def note_running_version(self):
        """Once the installation uses this launcher's own engine source, remember both for going back."""
        source = (self.selected or {}).get('source')
        if self.version_noted or not self.updater or not source or not (self.selected or {}).get('ready'):
            return
        from . import update_rollback
        from .desktop_runtime import source_release
        from .launcher_update import running_overlay
        build = self.updater.current
        if source_release(source).get('built_at') != build.get('built_at'):
            return
        exe = self.running_executable()
        if exe is None:
            return
        self.version_noted, self.switching_from = True, None
        self._keep_to_version(build)
        try:
            # The version this one replaced, when it never noted itself (from before going back existed).
            update_rollback.claim_previous(self.updater.root, build, engine=(self.selected or {}).get('engine'))
        except (OSError, ValueError, TypeError, KeyError):
            pass
        update_rollback.note_run(self.updater.root, build, exe, source, candidate=self._cached_candidate(),
                                 overlay=running_overlay())

    def _keep_to_version(self, build):
        """Updating by itself ends with any way back, also with an older version installed by hand, until the person updates."""
        from . import update_rollback
        from .launcher_settings import auto_update_setting
        from .launcher_update import forget_next_start
        root = self.updater.root
        paused = update_rollback.updates_paused(root)
        if paused:
            self.set_auto_update(**paused)      # as it was until going back to a version that skips none, or loses it
        ended = update_rollback.stop_ended(root, build)
        if ended:
            self.set_auto_update(**ended)
        was = auto_update_setting()
        if not self.updates_chosen and self._updates_stopped() is None and update_rollback.opened_older(root, build):
            try:
                # A second step back keeps what was before the first.
                update_rollback.stop_updates(root, build, was if was['on'] else update_rollback.stopped_anywhere(root) or was)
            except OSError:
                pass        # a full disk: the setting itself says it is off
            forget_next_start(root)     # an update put off to the next start was asked for before this way back
            if was['on']:
                self.set_auto_update(on=False, asked=True)

    def switch_failed(self):
        """The versions a switch that did not succeed is between ({'old', 'new', 'again', 'network'}), or None. `again`: more than once."""
        from .failure_details import network_trouble
        row = self.controller.state
        if (not self.switching_from or self.controller.busy
                or not (row.get('status') == 'failed' or row.get('status') == 'review' and row.get('errors'))):
            return None
        return dict(old=self.switching_from['product_version'], new=self.updater.current.get('product_version') or '',
                    again=self.switch_tries > 0, network=network_trouble(row.get('error'), row.get('exception')))

    def open_kept_version(self):
        """Close this window and open the version still in use, as the icon does."""
        from .launcher_update import forward_approved
        self.persist()
        self.closing = True     # set first: the launcher that opens asks this one and is told it is closing
        if not forward_approved(self.updater.current, self.updater.root):
            self.closing = False
            self.error = self.t('Open FreeVideo from its icon.', '请从图标打开 FreeVideo。')

    def running_executable(self):
        """The file this launcher was started from: the AppImage itself on Linux (the interpreter runs from its
        temporary mount), else the executable. None for an AppImage whose file cannot be found."""
        if (self.updater.current or {}).get('packaging') == 'appimage':
            from .linux_bundle import appimage
            path = appimage()
            return os.path.abspath(path) if path else None
        return sys.executable

    def _cached_candidate(self):
        """The approved update this build was started from, when it is the cached copy and not the original."""
        try:
            record = json.loads((io_path(self.updater.root) / 'updates/active.json').read_text(encoding='utf-8'))
            from .launcher_update import manifest
            candidate = manifest(record.get('candidate'))
            return candidate if candidate['revision'] == self.updater.current['revision'] else None
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    def auto_update_view(self):
        """{'on', 'asked', 'available', 'stopped', 'resumes'}: an install that cannot replace itself (manual_install) is told to update by
        hand, so the setting does nothing there."""
        from .launcher_settings import auto_update_setting
        from .launcher_update import manual_install
        value = self.seen('updates by themselves', auto_update_setting)
        value['available'] = bool(self.updater) and not manual_install(self.updater.current, self.updater)
        value.update(self.updates_stopped_here())
        return value

    def updates_stopped_here(self):
        """{'stopped': this version was gone back to and does not update by itself, 'resumes': it did before, and does again
        once the person updates}."""
        from .launcher_settings import auto_update_setting
        was = self._updates_stopped()
        stopped = was is not None and not self.seen('updates by themselves', auto_update_setting)['on']
        return dict(stopped=stopped, resumes=stopped and was['on'])

    def _updates_stopped(self):
        from . import update_rollback
        try:
            root, current = self.updater.root, self.updater.current
            return self.seen(('updates stopped', str(root), json.dumps(current, sort_keys=True, default=str)), lambda: update_rollback.updates_stopped(root, current))
        except (AttributeError, TypeError, ValueError):
            return None     # no launcher home to read (a session without one)

    def choose_auto_update(self, on=None, asked=None):
        """The person's own choice. Turned on again after a way back, it is as before that: the version left is offered too."""
        self.updates_chosen = self.updates_chosen or type(on) is bool
        if type(on) is bool and self._updates_stopped() is not None:
            from . import update_rollback
            update_rollback.forget_stop(self.updater.root)
            if on:
                update_rollback.clear_skip(self.updater.root)
        self.set_auto_update(on, asked)

    def set_auto_update(self, on=None, asked=None):
        from .launcher_settings import model_directory_store
        try:
            model_directory_store().save_auto_update(on if type(on) is bool else None, asked if type(asked) is bool else None)
            self.acted()
        except (OSError, RuntimeError, ValueError):
            pass

    def auto_update_due(self):
        """'now', 'next-start' or False: an update is known, nobody asked for it, and the setting says to install it
        (it is on unless turned off). Once the one question about the setting was answered it installs when idle
        ('now'); before that it is downloaded and checked in the background and installed at the next start
        ('next-start'). Never while the user said remind me later, and never over a running job."""
        updater = self.updater
        if (not updater or self.update_intent or self.pending_update or updater.busy or self.closing
                or self.update_restarting or self.engine_updating or self.task_busy()
                or (self.version_switch or {}).get('phase') in ('downloading', 'working')
                or updater.state.get('status') != 'available' or not updater.state.get('candidate')):
            return False
        if updater.state['candidate'].get('product_version') == self.rollback_skipped():
            return False                # the version just left by going back is not put back by itself
        value = self.auto_update_view()
        if not (value['on'] and value['available']):
            return False
        if self.update_snoozed.get(self.update_key(), 0) > time.monotonic():
            return False
        return 'now' if value['asked'] else 'next-start'

    failed_start_updated = None   # the update a failed start already went to, so it is not taken twice
    held_next_start = None        # the revision of the downloaded update that installs at the next start

    def failed_start_update_due(self, ask=True):
        """'failed-start' when this start failed and a newer version is known that would install by itself (the setting is
        on, the install can replace itself): the failure card need not wait for the person. Asked again at most once a
        minute while the start stays failed and no newer version is known yet (not with ask=False: only whether it would go)."""
        updater = self.updater
        if (not updater or self.controller.state.get('status') != 'failed' or self.update_intent or self.pending_update
                or updater.busy or self.closing or self.update_restarting or self.engine_updating or self.task_busy()
                or (self.version_switch or {}).get('phase') in ('downloading', 'working')):
            return False
        value = self.auto_update_view()
        if not (value['on'] and value['available']):
            return False
        row = updater.state
        if row.get('status') != 'available' or not row.get('candidate'):
            if ask and row.get('status') in ('idle', 'current', 'error', 'cancelled') and time.monotonic() - self.update_checked >= 60:
                self.update_checked = time.monotonic()
                updater.run('check', background=True)
            return False
        if row['candidate'].get('product_version') == self.rollback_skipped() or self.failed_start_updated == self.update_key():
            return False
        return 'failed-start'

    def change_version(self, direction, revision=None):
        """'back' to the previous version, 'earlier' to the one before it, or 'forward' to the one just left ('cancel'
        stops its download). Waits for nothing: a running job or queue refuses. The switch (engine packages, entry point) runs off the page's thread; the launcher then
        closes as it does for an update. `revision`: 'back' to that older version (an older launcher was opened by hand).
        Updating by itself stops at a version gone back to, if it opens, until the person updates (stop_updates)."""
        from . import update_rollback
        if direction == 'cancel':
            self.cancel_version_switch()
            return
        if (not self.updater or (self.version_switch or {}).get('phase') in ('downloading', 'working')
                or self.update_restarting or direction not in ('back', 'earlier', 'forward', 'unskip')):
            return
        if direction == 'unskip':
            # Offer the version that was left again: only the note that skipped it goes.
            update_rollback.clear_skip(self.updater.root)
            return
        queue = self._queue_busy(any_server=True)
        if self.task_busy() or queue is True or self._changed_elsewhere():
            self.version_waiting = None
            if queue is True and not self.task_busy() and self._back_waits(revision):
                return
            self._refuse_version(direction, video=queue is True and not self.queue_pictures)
            return
        if queue is None:
            # The queue is being asked right now (the first ask takes up to a few seconds): the click is kept and
            # decided as soon as the answer is in (tick), instead of being dropped without a word.
            if not self.version_waiting:
                self.version_waiting = (direction, time.monotonic() + VERSION_WAIT_SECONDS, revision)
            return
        self.version_waiting = self.version_refused = None
        root, build = self.updater.root, self.updater.current
        if update_rollback.noted(root, build) is None:
            return  # not offered before this version is noted (rollback_view), so nothing to say
        row = (update_rollback.chosen(root, build, revision) if revision else
               dict(back=update_rollback.previous, earlier=update_rollback.earlier,
                    forward=update_rollback.forward)[direction](root, build, fetch=True))
        if row is None:
            # The failure card names the version and offers the release page (failure_details, VERSION_INCOMPLETE).
            self.error = '[VERSION_INCOMPLETE %s]' % (update_rollback.version_of(root, revision)
                                                       or update_rollback.aimed(root, build, direction) or '-')
            return
        opens = self.opens_offline()
        if opens is not None and not opens(row):
            return  # not offered (rollback_view), so nothing to say
        version = row.get('product_version')
        fetch = ((update_rollback.fetchable(row) or update_rollback.damaged(row))
                 and not update_rollback.downloaded(root, row))

        before = self.version_switch or {}
        starts = self._open_now() and update_rollback.starts_itself(row)     # FreeVideo is open there again by itself
        # How many times in a row it has not worked: from the second time the launcher offers to report it as well.
        tries = 1 + (before.get('tries') or 0) if (before.get('phase'), before.get('version')) == ('failed', version) else 1

        def show(phase, done=0, total=0, reason=None, **more):
            self.version_switch = dict(direction=direction, version=version, phase=phase, done=done, total=total,
                                       reason=reason, tries=tries, starts=starts, **more)
        cancel = self.version_switch_cancel = threading.Event()
        show('downloading' if fetch else 'working')
        selected = dict(self.selected or self.controller.selection or {})
        self.persist()

        def launch(target):
            # Just before the other version starts, which reads the setting; as it was if that did not start.
            from .launcher_settings import auto_update_setting
            before, undo = auto_update_setting(), None
            if direction == 'forward':
                return self._open_version(target, start=starts)
            # A second step back keeps what was before the first.
            was = before if before['on'] else self._updates_stopped() or before
            if update_rollback.loses_setting(row) or (was['on'] and not update_rollback.shows_ways(row)):
                # Nothing there skips the version left: it must not come back by itself. And a version that drops the
                # setting must not turn it on again for the person who turned it off.
                try:
                    update_rollback.pause_updates(root, **was)
                except OSError:
                    pass        # a full disk does not keep anybody here; the setting itself says it is off
            try:
                undo = update_rollback.stop_updates(root, row, was)
            except OSError:
                pass
            if before['on']:
                self.set_auto_update(on=False, asked=True)
            try:
                return self._open_version(target, start=starts)
            except BaseException:
                self.set_auto_update(**before)
                update_rollback.updates_paused(root)
                if undo:
                    undo()
                raise

        def work():
            try:
                if fetch:
                    self._fetch_version(row, show, cancel=cancel)
                    if cancel.is_set():
                        raise VersionSwitchFailed('cancelled')
                    show('working')
                self._stop_model_downloads()
                owns = getattr(self.controller, 'owns_server', None)
                url = getattr(self.controller, 'server_url', None)
                if callable(owns) and owns() is True and url:
                    videos = queue_busy(url)
                    self.queue_pictures = not videos and pictures_left(url) > 0
                    if videos or self.queue_pictures:     # started since the check above: before the pages are told
                        raise RuntimeError(ENGINE_UPDATE_WAITS)
                    announce_stop(url, 'back' if direction == 'earlier' else direction)
                def waiting(other):     # another launcher is changing this installation
                    if other:
                        from .locking import ENGINE_BUSY
                        raise BlockingIOError(ENGINE_BUSY)
                update_rollback.go(root, build, row, switch_engine=lambda source: self.controller.switch_source(selected, source, waiting),
                                   launch=launch)
                from .launcher_update import forget_newer_choice, forget_next_start
                forget_newer_choice(root)
                if direction != 'forward':
                    forget_next_start(root)     # an update put off to the next start was asked for before this way back
                self.update_restarting = True
                self.closing = True
            except Exception as error:
                if self.switch_stopped:     # this version stays: FreeVideo opens here again (_start_after_relaunch)
                    self.controller.state = dict(self.controller.state, status='ready')
                    self.relaunch_start, self.switch_stopped = True, False
                reason = _switch_reason(error)
                if reason == 'cancelled':
                    self.version_switch = None      # asked for by the user: no failure row
                elif str(error).startswith(ENGINE_UPDATE_WAITS):
                    self.version_switch = None      # nothing failed: it waits for the work, as when the check above saw it
                    self._refuse_version(direction, video=not self.queue_pictures)
                elif isinstance(error, BlockingIOError) and self._changed_elsewhere():
                    self.version_switch = None      # it began since the check above
                    self._refuse_version(direction, video=False)
                elif reason == 'disk' and fetch:
                    asset = (row.get('candidate') or row.get('package') or {}).get('asset') or {}
                    # Where the package goes, which can be another disk than the launcher's own folder.
                    free = _free_bytes(Path(root) / 'updates' / str(asset.get('sha256') or ''))
                    short = getattr(error, 'short', 0)
                    show('failed', reason=reason, need=free + short if short else (asset.get('bytes') or 0) + 16*2**20,
                         free=free)
                else:
                    import traceback
                    from .known_reasons import exception_name
                    log_error('Going to version %s failed:\n%s' % (version, traceback.format_exc()))
                    show('failed', reason=reason, exception=getattr(error, 'exception', None) or exception_name(error))
        threading.Thread(target=work, name='freevideo-version', daemon=True).start()

    def _go_back_when_asked(self, now):
        """An older version opened by hand left its wish to go back to it (update_rollback.ask_back). Not before this
        version is noted: without that there is no way forward again."""
        if not self.updater or not self.version_noted or now - self.back_asked < 1:
            return
        self.back_asked = now
        from .update_rollback import asked_back
        revision = asked_back(self.updater.root)
        if revision:
            self.change_version('back', revision)

    def _back_waits(self, revision):
        """An older version opened by hand has to wait for the video being made: say so, and where it is found afterwards."""
        from . import update_rollback
        root, build = self.updater.root, self.updater.current
        row = update_rollback.chosen(root, build, revision) if revision else None
        if row is None:
            return False
        listed = [r['revision'] for r in (update_rollback.previous(root, build, fetch=True), update_rollback.earlier(root, build, fetch=True)) if r]
        self.back_version = row.get('product_version') or ''
        self.action_notice = 'back_waits' if revision in listed else 'back_waits_reopen'
        return True

    def _open_version(self, row, start):
        """Open the launcher of another version; `start`: FreeVideo was open here and starts there by itself too."""
        from . import update_rollback
        from .launcher_update import drop_start_note, leave_start_note
        root = self.updater.root
        try:
            if start:
                leave_start_note(root, 'version-switch')
        except OSError:
            start = False       # the person presses Start, as before
        try:
            if start:
                # Before the other launcher looks for a service to join: this version's own must be gone by then.
                self.switch_stopped = True
                self.controller.stop_owned_server(grace=3)
            return update_rollback.launch_row(row, root)
        except BaseException:
            if start:
                drop_start_note(root)
            raise

    def version_checking(self):
        """A confirmed switch is kept while the queue is still being asked: its key says it is checking (snapshot)."""
        return bool(self.version_waiting)

    def _changed_elsewhere(self):
        """Whether another program (a second launcher, the `freevideo` command) is changing this installation right now."""
        from . import engine_binding
        chosen = self.selected or getattr(getattr(self, 'controller', None), 'selection', None)
        engine = chosen.get('engine') if isinstance(chosen, dict) else None
        return bool(engine) and engine_binding.being_changed(engine)

    def _refuse_version(self, direction, video):
        """Say why a switch does not start now, also in its own row: the notice stands elsewhere on the page."""
        self.version_refused = dict(direction=direction, reason='video' if video else 'busy')
        self.explain_busy()

    def _decide_waiting_version(self):
        """A version switch asked for while the queue was still being asked: go on once the answer is in."""
        if (self.version_refused and not self.task_busy() and self._queue_busy(any_server=True) is False
                and not self._changed_elsewhere()):
            self.version_refused = None         # what it was held back for has ended
        if not self.version_waiting:
            return
        direction, deadline, revision = self.version_waiting
        if self._queue_busy(any_server=True) is not None:
            self.version_waiting = None
            self.change_version(direction, revision)
        elif time.monotonic() >= deadline:
            self.version_waiting = None
            self._refuse_version(direction, video=False)

    def _version_switch_view(self):
        """The switch as the launcher shows it. `text`: why it failed, where the program knows it from the file itself, or
        the plain sentence with the error's name where nobody foresaw it."""
        move = self.version_switch
        if not move or move.get('phase') != 'failed' or move.get('reason') in SWITCH_WORDED:
            return move
        if move.get('reason') in ('in-use', 'denied'):
            return dict(move, text=self.update_error(dict(error_code=move['reason'])))
        if not move.get('exception'):
            return move
        current = (self.updater.current if self.updater else {}).get('product_version')
        text = (self.t('Could not go back. This is still {current}.', '没有退回成功，现在仍是 {current}。', {'current': current}) if current
                else self.t('Could not go back.', '没有退回成功。'))
        return dict(move, text=self.named(text, move['exception']))

    def cancel_version_switch(self):
        """Stop the download of a version switch; once the engine files are being switched it can not be stopped."""
        if (self.version_switch or {}).get('phase') != 'downloading' or self.version_switch_cancel is None:
            return
        self.version_switch_cancel.set()
        self.updater.cancelled.set()
        self.updater.stop()

    def _fetch_version(self, row, show, cancel=None):
        """Download the package of a version that is no longer on this computer, reporting the bytes. The update
        client does the work; what it shows for an ordinary update is put back afterwards. Its own later tries, minutes
        apart, are for an update nobody waits for: here every source has been tried once and the person is told."""
        updater = self.updater
        if updater.busy:
            raise VersionSwitchFailed('busy')
        # A version no longer whole keeps its package under 'package' (update_rollback._settled).
        package = row['candidate'] if 'candidate' in row else row.get('package')
        if package is None:
            raise VersionSwitchFailed('manual')
        try:
            updater.run('download', package, chosen=True)
        except ValueError:
            raise VersionSwitchFailed('manual')
        show('downloading')
        while True:
            time.sleep(0.5)
            state = updater.state
            if updater.busy:
                progress = state.get('progress') or {}
                show('downloading', done=int(progress.get('done') or 0), total=int(progress.get('total') or 0))
                continue
            if updater.retry:
                updater.stop()
                state = updater.state
            break
        # A cancel stops the update client (cancel_version_switch): its thread ends before its row is put back.
        status = state.get('status')
        updater.state = dict(status='current', candidate=updater.available) if updater.available is None else \
            dict(status='available', candidate=updater.available)
        if cancel is not None and cancel.is_set():
            raise VersionSwitchFailed('cancelled')
        if status != 'ready':
            raise VersionSwitchFailed(state.get('error_code') or status or 'failed', short=state.get('need_bytes'),
                                      exception=state.get('exception'))

    def _downloads_stopped(self):
        """The detached model download is stopped (or none runs), so an update may replace files; False means wait."""
        try:
            from . import model_downloader
        except ImportError:
            return True
        ask = getattr(model_downloader, 'ask_stop', None)     # absent where the download process is not yet part of this build
        folder = self._downloader_folder()
        return True if ask is None or folder is None else ask(folder)     # no waiting: the window's tick asks again

    def _waits_for_downloads(self):
        """True while an update has to wait for the model download to stop. It stops within a moment, or once the file it
        checks is done; from DOWNLOAD_STOP_QUIET_SECONDS on the update says that it waits, and for what."""
        if self._downloads_stopped():
            self.update_waits_since = None
            return False
        now = time.monotonic()
        if self.update_waits_since is None:
            self.update_waits_since = now
        elif now - self.update_waits_since >= DOWNLOAD_STOP_QUIET_SECONDS:
            self.update_waiting = True
        return True

    def _stop_model_downloads(self):
        """The model download runs apart from this program and holds files of the version that is about to be
        replaced (Windows will not replace a file in use): it stops first and carries on after the switch."""
        try:
            from . import model_downloader
        except ImportError:
            return
        wait = getattr(model_downloader, 'stop_and_wait', None)
        folder = self._downloader_folder()
        if wait is not None and folder is not None and not wait(folder, DOWNLOAD_STOP_SECONDS):
            raise VersionSwitchFailed('downloads_running')

    def _downloader_folder(self):
        """The folder that holds the model queue and the downloader's lease: the engine folder of the user's installation,
        where the page keeps them (comfy_bridge.installation_root), not the folder around it and never the program's own.
        None before an installation is chosen: nothing downloads then."""
        try:
            engine = self.installation_engine()
            if not engine and self.install_location():
                engine = self.engine_root()
        except (AttributeError, KeyError, OSError, ValueError):
            return None
        return Path(engine) if engine else None

    def release_media_view(self, view):
        """The cover and file of the update's and the current version's media, for the notes windows."""
        from .release_media import Store, view as media_view
        if self.release_media is None:
            self.release_media = Store(launcher_root() / 'release-media')
        return dict(candidate=media_view(self.release_media, view.get('candidate'), fetch=True),
                    current=media_view(self.release_media, view.get('current_release'), fetch=self.release_media_wanted))

    def _write_bridge_status(self, force=False):
        if self.bridge:
            self.one_look(lambda: self._tell_page(force))       # shown there as it is here

    def _tell_page(self, force):
        view = self.update_view()
        from .release_notes import public_details
        candidate = view.get('candidate') or {}
        phase = view['phase']
        row = self.updater.state if self.updater else {}
        if (not phase and row.get('status') == 'ready' and row.get('candidate') and self.update_intent is None
                and not self.version_switch):
            phase = 'ready'
        value = dict(version=__version__, phase=phase, model=self.model_phase(), held=view['held'],
                     status=view.get('status'), waits_for=view['waits_for'],
                     progress=view.get('progress'), stage=view.get('stage'), background=bool(view.get('background')), stays=bool(self.pending_update[2] if self.pending_update else self.update_hold), manual=view['manual'], channel=view['channel'], track=view['track'],
                     candidate=public_details(candidate) if candidate.get('version') else None,
                     engine=dict(view['current_release'], pending=view['engine'], installed=view['installed']),
                     error=str(view.get('error') or '')[:500], withdrawn=view.get('withdrawn') is True,
                     rollback=view['rollback'], skipped=view['skipped'], auto_update=self.auto_update_view(),
                     next_start=bool(candidate.get('revision')) and candidate.get('revision') == self.held_next_start,
                     updated=self.updated_at_start)
        now = time.monotonic()
        last, previous = self.bridge_written
        if not force and value == previous and now - last < 5:
            return
        from .launcher_bridge import write_status
        try:
            write_status(self.bridge, value)
            self.bridge_written = (now, value)
        except OSError:
            pass

    def close(self):
        self.repair_request = None
        self.importer.cancelled.set()
        if hasattr(self, 'report_drafts'):
            self.remove_report_drafts()
        if getattr(self, '_closed', False):
            return
        try:
            # A finished deletion is recorded (and saved) inside the same guarantee:
            # a failed save never skips closing the engine.
            if self.archives_thread:
                self.archives_thread.join()
                self._finish_archives()
            self.persist()
        finally:
            self.closing = True
            self._place_done()
            if self.updater:
                self.updater.cancelled.set()
            self.upgrade.close()
            self.other_videos.close()
            for installer in (self.image_installer, self.h3_installer):
                if installer:
                    installer.close()      # its own repair or check; a download goes on
            if self.prompt_installer:
                self.prompt_installer.cancel()
                if self.prompt_installer.thread:
                    self.prompt_installer.thread.join(5)
            if self.update_launch and (not self.update_launch.done(LAUNCH_ENDS) or self.update_launch.error is None):
                self.update_restarting = self.stops_for_update = True       # closed while the new version was being started: it opens, and this one ends for it
            url = getattr(self.controller, 'server_url', None)
            if self.stops_for_update and url and self.controller.owns_server():
                announce_stop(url, 'update')
            if self.restarting:             # between its two halves: nothing of it is running that would be cancelled
                getattr(self.controller, '_give_up_restart', lambda: None)()
            self.controller.close()
            from .launcher_bridge import remove
            remove(self.bridge)
            self._closed = True

    # -- AdaLN sources the engine no longer reads: the user decides ---------------------
    def adaln_offer(self):
        """The background check's standing offer for this installation, or None; read at most every 5 s."""
        now = time.monotonic()
        if now - self.adaln_polled < 5:
            return self.adaln_found
        self.adaln_polled, self.adaln_found = now, None
        try:
            from . import adaln_reclaim
            machine = json.loads((io_path(self.engine_root()) / 'machine.json').read_text(encoding='utf-8'))
            offer = adaln_reclaim.offer(machine['cache'])
            line = adaln_reclaim.release_line(self.installed_product_version() or adaln_reclaim.installed_release())
            size = sum(offer.get(key, 0) for key in ('bytes', 'tables_bytes'))
            if (all(type(offer.get(key, 0)) is int for key in ('bytes', 'tables_bytes')) and size >= 2**30
                    and offer.get('manifest') and (line is None or offer.get('declined') != line)):
                self.adaln_found = dict(bytes=size, machine=machine, line=line)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        return self.adaln_found

    def adaln_idle(self):
        return (self.controller.state.get('status') == 'open'
                and not (self.controller.busy or self.importer.busy or self.cleaner.busy or self.closing
                         or self.update_intent or self.engine_updating or self.update_restarting
                         or self.updater and self.updater.busy or self.upgrade.busy or self.model_switch)
                and self._queue_busy() is False)

    def keep_adaln(self):
        """"Later": the question does not come back before the next release line."""
        offer = self.adaln_offer()
        if self.adaln_thread is not None or not offer:
            return
        if offer['line']:
            from . import adaln_reclaim
            try:
                adaln_reclaim.decline(offer['machine']['cache'], offer['line'])
            except OSError:
                pass
        self.adaln_hidden = True

    def delete_adaln(self):
        offer = self.adaln_offer()
        if self.adaln_thread is not None or not offer or not self.adaln_idle():
            return
        machine = offer['machine']
        def work():
            from . import adaln_reclaim
            self.adaln_result = adaln_reclaim.apply(machine)
        self.adaln_retry = False
        self.adaln_thread = threading.Thread(target=work, name='freevideo-adaln-cleanup', daemon=True)
        self.adaln_thread.start()

    def adaln_dialog_view(self, error, update):
        thread = self.adaln_thread
        if thread is not None and not thread.is_alive():
            result, self.adaln_thread, self.adaln_result = self.adaln_result or {}, None, None
            thread = None
            # Busy GPU: ask again; anything else (deleted, or the conditions stopped holding) ends the question.
            self.adaln_retry = result.get('reason') in ('busy', 'stopped')
            self.adaln_hidden = not self.adaln_retry
            self.adaln_polled, self.adaln_found = 0., None
        offer = None if self.adaln_hidden else self.adaln_offer()
        remind = bool(offer and self.page == 'launcher' and not error and not update['remind']
                      and (thread is not None or self.adaln_idle()))
        size = size_text((offer or {}).get('bytes', 0), decimal_sizes=True)
        return dict(remind=remind, busy=thread is not None,
                    title=self.t('Delete model files no longer in use?', '删除不再使用的模型文件？'),
                    body=self.t('This frees %s of disk space. If the files are needed later, they will be downloaded again automatically.',
                                '可释放 %s 磁盘空间。以后如需要，会自动重新下载。') % size,
                    delete_text=(self.t('Deleting…', '正在删除…') if thread is not None else
                                 self.t('Retry', '重试') if self.adaln_retry else self.t('Delete', '删除')),
                    later_text=self.t('Not now', '暂不删除'))

    def sync_lan_from_store(self):
        """Follow a LAN switch changed from the page's phone panel (it writes the shared settings)."""
        now = time.monotonic()
        if now - self.lan_synced < RECEIPT_POLL_SECONDS or not self.selected:
            return
        if self.controller.busy or self.importer.busy or self.cleaner.busy or self.archives_busy:
            return  # edit() would refuse and tell the user the app is busy; follow the store once it is idle
        self.lan_synced = now
        settings = self.store.read()
        saved = settings.get('installation') or {}
        if (saved.get('root') != self.selected.get('root') or saved.get('engine') != self.selected.get('engine')
                or type(saved.get('lan_access')) is not bool):
            return
        # A later save of another setting may still carry an older lan_access: the last use of the switch decides.
        opened = saved['lan_access'] and lan_page.last_switched([settings])[1]
        if opened != (self.form.get('lan_access') is True):
            self.edit('lan_access', opened)

    def setup_replayable(self):
        """Whether the accepted plan can still be installed as it is. The engine's own install consumes
        the plan, so a job met after it (the ComfyUI environment step of a first installation) leaves
        Retry installation, which inspects again."""
        return bool((self.controller.selection or {}).get('ready')) or getattr(self.controller, 'section', None) == 'engine'

    def _first_use_done(self):
        """The first start installed the environment alone: FreeVideo opens
        without any model, and nothing is downloaded by itself. The launcher shows its home; the models are installed
        from its Models page (download, offline packages, existing folders) or where FreeVideo needs one."""
        if not self.selected and getattr(self.controller, 'selection', None):
            self.remember(self.controller.selection, persist=False)
        if self.page == 'progress' and self.selected and not self.controller.busy:
            self.page = 'launcher'

    updates_ticked = False   # this tick reached the update part (_tick_updates)

    def tick(self):
        """One pass of the window's timer. A failure in an earlier part still lets the update part run and the status
        reach the page: the page reads a status older than FRESH_SECONDS as no launcher at all, and then can only offer
        the download page instead of updating in place."""
        self.updates_ticked = False
        try:
            self._tick_parts()
        except Exception:
            if not self.updates_ticked:
                try:
                    self._tick_updates()
                except Exception:
                    log_error('The update part of the launcher tick failed:\n' + __import__('traceback').format_exc())
            self._bridge_heartbeat()
            raise

    def _bridge_heartbeat(self):
        """Keep the page's launcher status fresh when building it failed: write it afresh, else the last one written
        again (only its time changes), so the page still updates through this launcher."""
        if not self.bridge:
            return
        try:
            self._write_bridge_status()
            return
        except Exception:
            log_error('Writing the launcher status for the page failed:\n' + __import__('traceback').format_exc())
        last, previous = self.bridge_written
        if previous is None or time.monotonic() - last < 5:
            return
        from .launcher_bridge import write_status
        try:
            write_status(self.bridge, previous)
            self.bridge_written = (time.monotonic(), previous)
        except OSError:
            pass

    def _service_ahead(self):
        """The window is there and the person has not pressed anything: the page service loads meanwhile (Controller.service_ahead).
        Once for as long as nothing else happens, and not in the first moments, which are the window's."""
        if self.smoke or self.controller.state.get('status') != 'ready':
            self._ahead_at = None
            return
        now = time.monotonic()
        if self._ahead_at is None:
            self._ahead_at = now + AHEAD_SECONDS
        elif self._ahead_at and now >= self._ahead_at:
            self._ahead_at = 0
            threading.Thread(target=self.controller.service_ahead, name='freevideo-service-ahead', daemon=True).start()

    def _tick_parts(self):
        self._look_at_connection()
        self._retry_after_driver()
        self._read_card({})
        if isinstance(self.controller, Controller) and not self.controller.busy:
            self.controller.check_server_exit()
            self.controller.check_shortcut()
            self._service_ahead()
            # Read from the state: the look at the network links may have been the first to notice.
            ended = self.controller.state.get('engine_exit')
            if ended and ended is not self.exit_handled:
                self.exit_handled = ended
                self._start_after_exit()
            self.controller.poll_access_proxy()
            self.sync_lan_from_store()
            if self.controller.adopt_finished_first_use():
                self.first_use_run = False
                self._first_use_done()
        self._disk_is_back()
        self._recover_silent_start()
        self._replace_broken_code()
        self._repair_lost_python()
        self._relaunch_engine_when_idle()
        self._start_after_relaunch()
        self._start_after_stop()
        self._resume_interrupted_setup()
        self._continue_first_use()
        if self.page in ('comfy', 'models') and self.first_use_failure() and not self.first_use_failure_shown:
            # The first install ended in failure behind the page: its failure card is the page, not the first page again.
            self.first_use_failure_shown = True
            self.page = 'progress'
        self._finish_archives()
        self._decide_waiting_version()
        imported = self.importer.state
        if not self.importer.busy and imported is not self.imported_batch:
            self.imported_batch = imported
            retry, restoring = self.import_retry, self.restoring
            for package in imported.get('packages', []):
                if package.get('archive'):
                    # The user's own ZIP: offered for deletion once the installation holds its contents.
                    record = dict(path=package['archive'], bytes=package['archive_bytes'],
                                  mtime_ns=package['archive_mtime_ns'], kind=package['kind'], root=package['root'])
                    self.form['imported_archives'] = [r for r in self.form['imported_archives']
                                                      if r.get('path') != record['path']] + [record]
                    self.archive_view = None
                if restoring:
                    continue            # it went back into the installation that is there: nothing is chosen anew
                if package['kind'] == 'runtime':
                    earlier = self.form['offline_runtime']
                    if earlier and plain(earlier) != plain(package['root']) and io_path(Path(earlier) / 'models').is_dir():
                        self.add_folder(plain(Path(earlier) / 'models'), imported=True)    # another version: the models already here serve it
                    self.edit('offline_runtime', package['root'])
                    self.edit('environment_method', 'manual')
                else:
                    roots = self.form['offline_models']
                    if package['root'] not in roots:
                        self.form['offline_models'] = roots + [package['root']]
                    from .offline_packages import package_model_dirs
                    for folder in package_model_dirs(package['root']):
                        self.add_folder(folder, imported=True)
            if imported.get('packages'):
                if not restoring:
                    self.edit('model_method', 'manual')
                self.persist()
            if imported.get('runtime_skipped') and not any(p['kind'] == 'runtime' for p in imported.get('packages', [])):
                # The runtime installs automatically; imported model packages still feed it.
                self.edit('offline_runtime', '')
                self.edit('environment_method', 'auto')
            if imported['status'] == 'error':
                self.import_retry = retry
                self.error = imported['error']
            elif imported['status'] == 'review':
                if self.offline_review_page is None:
                    self.offline_review_page = self.page
                self.page = 'progress'
            elif imported['status'] == 'prepared':
                self.offline_review_page = None
                self.activate_offline(imported['ready_root'])
            elif imported['status'] == 'complete' and self.offline_review_page is not None:
                self.page, self.offline_review_page = self.offline_review_page, None
            self.restoring = False
            if restoring and imported['status'] == 'complete':
                self.import_retry, self.other_package = None, imported.get('other_package') is True
            if restoring and imported['status'] == 'complete' and imported.get('packages'):
                self.controller.state = dict(self.controller.state, status='idle', error=None, errors=[])
                if self.offline_consent().exists():
                    self.action('launch')           # otherwise its first start is the person's, beside the licences

        self.start_image_model_after_install()
        if not self.controller.busy and self.first_use_run:
            adopt = getattr(self.controller, 'adopt_first_use', None)
            if adopt and adopt():
                self.first_use_run = False
        row = self.controller.state
        busy = self.controller.busy
        selection = getattr(self.controller, 'selection', None)
        if row.get('status') == 'open' and not busy and selection and self._own_server() is not None:
            self.opened = self._own_server(), dict(selection), dict(row)
        if (row.get('status') == 'open' and not busy and not self.smoke and selection
                and selection.get('source') != self.old_versions_retired):
            # ComfyUI runs this version now: earlier FreeVideo copies are no longer read.
            self.old_versions_retired = selection.get('source')
            retire = getattr(self.controller, 'retire_old_versions', None)
            if retire:
                retire(dict(selection))
        if not busy and row.get('action') == 'inspect' and row.get('engine_current'):
            # The update found its code already in place: back to the launcher, without a card.
            self.engine_autoinstall = self.engine_updating = self.reload_expected = False
            self.controller.state = row = dict(row, engine_current=False)
            self.action_notice = 'engine_current'
            if self.page == 'progress':
                self.page = 'launcher'
        if self.retry_continues and not busy and row.get('action') == 'inspect' and row.get('status') != 'running':
            self.retry_continues = False
            if row.get('status') == 'review' and not row.get('errors'):
                self.controller.run('install', True)   # the failed step's retry: no second confirmation, the consent stands
                row, busy = self.controller.state, self.controller.busy
        if self.lost_python_install and not busy and row.get('action') == 'inspect' and row.get('status') != 'running':
            # The repair after a lost Python (_repair_lost_python): it restores what was installed and accepted, so its plan
            # installs at once; a plan with errors stays on its review, as any other.
            self.lost_python_install = False
            if row.get('status') == 'review' and not row.get('errors'):
                self.lost_python_result = 'installing'
                self.controller.run('install', True)
                row, busy = self.controller.state, self.controller.busy
        if not busy:
            self._follow_lost_python(row)
        if self.lost_python_tried and not busy and row.get('status') == 'open':
            self.lost_python_tried, self.lost_python_result = False, ''   # opened again: a later loss is repaired again
        if self.engine_autoinstall and not busy and row.get('action') == 'inspect' and row.get('status') != 'running':
            self.engine_autoinstall = False
            selection = row.get('selection') or {}
            if row.get('status') == 'review' and selection.get('ready') and not row.get('errors'):
                # Nothing new to download or approve: install it, then restart.
                self.controller.run('install', True)
                row, busy = self.controller.state, self.controller.busy
        if (not busy and row.get('status') == 'failed' and row.get('action') == 'install'
                and str(row.get('error') or '').startswith(SETUP_WAITS_FOR_JOB) and self.setup_job_tries < 3
                and self.setup_replayable()):
            # A video is generating, so setup stopped before it changed anything. Keep the plan the user
            # accepted and install it when the queue is empty, instead of a failure card.
            self.setup_job_tries += 1
            self.setup_job_wait = True
            self.queue_state = None
            self.controller.state = row = dict(row, status='review', action='inspect', error=None, exception=None)
        self._continue_when_memory_is_free(row, busy)
        if self.setup_job_wait and row.get('status') != 'review':
            self.setup_job_wait = False
        if self.setup_job_wait and not self.task_busy() and self._queue_busy(any_server=True) is False:
            self.setup_job_wait = False
            self.controller.run('install', True)
            row, busy = self.controller.state, self.controller.busy
        if (self.engine_updating and not busy and row.get('status') == 'failed'
                and str(row.get('error') or '').startswith(ENGINE_UPDATE_WAITS)):
            # A video started after the check: keep waiting for it instead of showing a failure, as things were before
            # the update looked at the installation: open at its address, or ready (a ComfyUI started some other way).
            before = self.engine_update_from
            url = (before.get('url') if before.get('status') == 'open' else None) if before else row.get('url')
            back = dict(status='open', url=url) if url else dict(status='ready')
            self.controller.state = row = dict(row, **back, error=None, exception=None)
            self.engine_updating = self.engine_autoinstall = False
            self.update_intent = 'engine'
            self.queue_state = None
        if self.engine_updating and not busy and not self.engine_autoinstall:
            self.engine_updating = False
        groups = row.get('task', {}).get('model_groups') or row.get('model_groups') or row.get('plan', {}).get('model_groups')
        if groups:
            self.model_groups = groups
        selection = row.get('selection')
        if not busy and selection and selection.get('ready') and (row.get('deployed') or row.get('lan_status') == 'stopped' or row.get('status') in ('open', 'restart-required')):
            self.repair_request = None
            if selection != self.selected:
                self.remember(selection)
                # A first installation wrote machine.json after the launcher started: read its device identity now.
                self.inspect_compatibility()
            if row.get('action') == 'install' or row.get('status') in ('open', 'restart-required'):
                self.page = 'launcher'
        if not busy and row.get('start_stopped'):
            # Stopped while starting: no card, one line, and the page that starts it.
            self.controller.state = row = dict(row, start_stopped=None)
            self.action_notice = 'start_stopped'
            if self.page == 'progress' and row.get('status') == 'ready':
                if selection and selection != self.selected:
                    self.remember(selection)
                    self.inspect_compatibility()
                self.page = 'launcher'
            elif self.page == 'progress' and self.first_use_run and not self.first_use_installing():
                self.page, self.first_use_run = 'comfy', False
        if not busy and row.get('install_stopped') is not None:
            # Cancel during the first installation: back to the page that starts it, or the line that it goes on.
            stopped = row['install_stopped']
            self.controller.state = row = {key: value for key, value in row.items() if key not in ('install_stopped', 'start_stopped')}
            self.action_notice = 'install_stopped' if stopped else 'install_goes_on'
            if stopped:
                self.first_use_run = False
                if self.page in ('progress', 'launcher'):
                    self.page = 'comfy'
        if row.get('action') == 'install':
            saved = dict(status=row.get('status', ''), action='install', phase=row.get('overall', {}).get('label', ''))
            if self.saved_setup != saved:
                self.saved_setup = saved; self.persist()
            if not busy and self.started and row.get('status') in ('open', 'failed', 'cancelled', 'restart-required'):
                key = 'setup-%s-%s' % (self.started, row['status'])
                if self.reported_setup != key and not self.smoke:
                    self.reported_setup = key
                    from .installation_diagnostics import write
                    write(self.engine_root(), time.time()-(time.monotonic()-self.started),
                        {'summary': {'status': 'complete' if row['status'] in ('open', 'restart-required') else 'incomplete',
                        'hardware': row.get('plan', {}).get('inventory', {}).get('hardware', {}),
                        'stages': [{'stage': 'installation', 'seconds': time.monotonic()-self.started}]},
                        'request': {'exception': row.get('exception', []), 'phase': self.controller.section or 'installation'},
                        'log_tails': {'installation': row.get('error', '')}})
        if (not busy and row.get('status') == 'open' and row.get('moved_from')
                and row.get('url') != self.browser_url):
            self.browser_attempted = False
            self.reload_expected = False
        installing = bool((getattr(self.controller, 'selection', None) or {}).get('page_only'))   # the first start's engine is still being installed
        if self.pending_link and not busy and not self.closing and row.get('status') == 'open' and not installing:
            # A link opens its own tab, even when a FreeVideo page is open already: that page cannot be told to go there.
            self.open_browser()
        if not busy and not self.closing and row.get('status') == 'open' and not self.browser_attempted and not installing:
            # After an update, open pages reload themselves; open a new tab
            # only if none of them returns. So does a page this launcher opened before FreeVideo started again (a
            # model switch, a restart) at the same address: it is used again instead of a second tab.
            if self.page_opened and row.get('url') == self.browser_url and not self.reload_expected and self.browser_wait is None:
                self.reload_expected = True
            if self.reload_expected and self.browser_wait is None:
                self.browser_wait = time.monotonic() + 10
            if self.reload_expected and self._clients_connected():
                self.browser_attempted = True
                self.reload_expected, self.browser_wait = False, None
            elif not self.reload_expected or time.monotonic() >= self.browser_wait:
                self.reload_expected, self.browser_wait = False, None
                self.open_browser()
        self._tick_page_check(row)
        self._tick_model_upgrade(row, busy)
        sources = self.controller.terminal_sources()
        if sources:
            selected = next((p for _, p in sources if p == self.log_source), sources[-1][1])
            self.tail.select(selected)
            self.tail.read(final=not self.controller.terminal_running(selected))
        self._tick_updates()
        self._install_waiting_video()
        if self.action_notice in ('busy', 'first_use') + BUSY_KEYS and self.can_manage() and not self.update_working():
            self.action_notice = ''
        if self.pending_imports and not self.task_busy() and not self.update_holds() and not self.pending_update:
            paths, self.pending_imports = self.pending_imports, []
            if self.action_notice == 'import_queued':
                self.action_notice = ''
            self.import_packages(paths)
        if self.pending_action and not self.task_busy() and not self.update_holds() and not self.pending_update:
            name, accepted, page, retry = self.pending_action
            self.pending_action = None
            if self.action_notice == 'setup_queued':
                self.action_notice = ''
            self.page = page
            if name == 'primary' and page == 'models':
                self._model_step_asks_as_shown()      # an update may have run, and failed, while this waited
            if retry:
                Session.action(self, name, accepted, retry=retry)
            else:
                self.action(name, accepted)

    def _tick_page_check(self, row):
        """Show a page that failed to load FreeVideo, or never reported, in the failure card."""
        # An open row without an address has no page of this launcher's to check (nothing it opened itself).
        if row.get('status') != 'open' or not row.get('url') or self.closing or self.smoke:
            self.page_check.reset()
            self.browser_opened, self.page_error = None, ''
            return
        from .app_entry import base_url
        address = base_url(row['url'])
        self.page_check.poll(address)
        opened = self.browser_opened
        if opened is not None and not self.page_check.report.get('state'):
            # No page has run FreeVideo since the browser was opened: after a while the next way opens it; the page is
            # said to be silent only once every way was tried and the last one had the full wait (page_check).
            from .page_check import DIRECT_AFTER
            now = time.monotonic()
            tried = self.browser_tried if self.browser_tried is not None else opened
            if self.browser_routes_left and now - tried >= DIRECT_AFTER and self._clients_connected():
                # A page is open there already (one the browser had kept, say): no other window is started.
                self.browser_routes_left = []
            if self.browser_routes_left and now - tried >= DIRECT_AFTER:
                while self.browser_routes_left:
                    if self._open_next_way():
                        self.browser_tried = tried = now
                        break
            # The last way gets the full wait before the card says the page did not open.
            opened = None if self.browser_routes_left else tried
        else:
            self.browser_routes_left = []
        self.page_error = self.page_check.text(self.t, opened, address)
        request = self.page_check.report.get('add_video')
        at = request.get('at') if isinstance(request, dict) else None
        if type(at) in (int, float) and at != self.add_video_seen:
            # Only a click from the last minute: a launcher started later does not replay an old one.
            if abs(time.time() - at) >= 60:
                self.add_video_seen = at
            # A busy launcher, or an installation review on screen, takes the click once it is free again.
            elif self.can_add_video() and self.page != 'progress':
                self.add_video_seen = at
                self.action('add-video', False)

    def engine_exit_text(self, row):
        """The sentence for a ComfyUI that stopped by itself while it was open; empty otherwise."""
        value = row.get('engine_exit')
        if row.get('status') != 'restart-required' or not isinstance(value, dict) or type(value.get('at')) not in (int, float):
            return ''
        from .engine_exit import describe
        return self.both(lambda zh: describe(value, zh))

    def old_versions_text(self):
        """What the background removal of earlier FreeVideo copies freed this session."""
        value = getattr(self.controller, 'old_versions', None)
        released = value.get('released_bytes') if isinstance(value, dict) else None
        if isinstance(released, int):
            # PyTorch wheels a fresh installation downloaded are not an earlier version.
            downloads = value.get('download_bytes')
            released -= downloads if isinstance(downloads, int) else 0
        if not isinstance(released, int) or released < 2**20:
            return ''
        kinds = {row.get('kind') for row in value.get('removed', []) if isinstance(row, dict)}
        if kinds and kinds <= {'offline-package', 'download-leftover', 'torch-wheel'}:
            # Only this installation's own extractions and download leftovers: not an earlier version.
            return self.t('Temporary setup files removed · %s freed', '已清理安装时的临时文件 · 释放 %s') % size_text(released)
        return self.t('Old versions removed · %s freed', '已清理旧版本 · 释放 %s') % size_text(released)

    def copied_models_text(self):
        """Models copied from a library the installation could not link to, with what would save the space."""
        value = getattr(self.controller, 'old_versions', None)
        copied = value.get('copied_model_bytes') if isinstance(value, dict) else None
        if not isinstance(copied, int) or copied < 2**30:
            return ''
        if value.get('copied_model_reason') == 'exfat':
            return self.t('This disk uses exFAT, so %s of models had to be copied instead of shared with your model library.',
                          '这块硬盘是 exFAT 格式，有 %s 的模型只能复制，不能和模型库共用。') % size_text(copied)
        return self.t('%s of models were copied from another disk. Keep your model library on the same disk as FreeVideo '
                      'to avoid this.',
                      '有 %s 的模型是从另一块硬盘复制来的。把模型库和 FreeVideo 放在同一块硬盘上，就不会多占这部分空间。') % size_text(copied)

    def archive_offer(self):
        """The imported ZIPs whose contents the running installation holds, verified."""
        if self.controller.state.get('status') != 'open' or not self.form.get('imported_archives'):
            return None
        engine = (self.controller.selection or {}).get('engine')
        if not engine:
            return None
        def identity(path):
            try:
                # An alias slot is authenticated before anything below it is read.
                info = os.lstat(io_path(checked_real_path(path)))
                return path, info.st_size, info.st_mtime_ns, info.st_ino, info.st_dev, info.st_mode, info.st_nlink
            except OSError:
                return path, None, None
        # A ZIP moved, changed or deleted while the launcher is open is noticed on the next view.
        key = (engine, tuple((tuple(r.items()), identity(r['path'])) for r in self.form['imported_archives']),
               tuple(identity(str(Path(engine) / name)) for name in ('verified-models.json', 'portable-verified.json')))
        if getattr(self, 'archive_view', None) is None or self.archive_view[0] != key:
            from .package_cleanup import archives
            self.archive_view = (key, archives(self.form['imported_archives'], engine))
        return self.archive_view[1]

    def archives_idle(self):
        """Use the engine update's queue check, including its unknown/wait state."""
        return (not (self.controller.busy or self.importer.busy or self.cleaner.busy or self.archives_busy
                     or self.closing or self.update_intent or self.engine_updating or self.update_restarting
                     or self.updater and self.updater.busy or self.upgrade.busy or self.model_switch)
                and self._queue_busy() is False)

    @staticmethod
    def archive_path(path):
        """The authenticated real spelling that offers and removals report."""
        try:
            return plain(checked_real_path(path))
        except (OSError, KeyError, TypeError, ValueError):
            return path

    @classmethod
    def archive_identity(cls, row):
        return dict(path=cls.archive_path(row['path']), bytes=row['bytes'], mtime_ns=row['mtime_ns'])

    @staticmethod
    def archive_size(value):
        return size_text(value, decimal_sizes=True)

    def keep_archives(self):
        if self.archives_busy:
            return
        offer = self.archives_prompt_offer or self.archive_offer() or {}
        recorded = [self.archive_identity(row) for row in self.form['imported_archives']]
        kept = [row for row in self.form['kept_archives'] if row in recorded]
        shown = [self.archive_identity(row) for row in offer.get('files', [])]
        self.form['kept_archives'] = kept + [row for row in shown if row not in kept]
        self.archives_retry_dialog = False
        self.archives_prompt_offer = None
        self.persist()

    def delete_archives(self, dialog=False):
        from .package_cleanup import delete_archives
        engine = (self.controller.selection or {}).get('engine')
        if self.controller.state.get('status') != 'open' or not engine or not self.archives_idle():
            return
        offer = self.archives_prompt_offer if dialog and self.archives_prompt_offer else self.archive_offer()
        if not offer or not offer['paths']:
            return
        self.archives_busy = True
        self.archives_from_dialog = dialog
        self.archives_deleting_offer = offer
        self.archives_failures = []
        records = [dict(r) for r in self.form['imported_archives']]
        def work():
            try:
                self.archives_result = delete_archives(records, engine, offered=offer)
            except Exception as error:
                self.archives_result = (0, [], [dict(path=p, reason='failed', detail=str(error)) for p in offer['paths']])
        self.archives_thread = threading.Thread(target=work, name='freevideo-delete-archives')
        self.archives_thread.start()

    def _finish_archives(self):
        if self.archives_result is None:
            return
        freed, removed, failures = self.archives_result
        offered = {r['path']: r for r in (self.archives_deleting_offer or {}).get('files', [])}
        # Keep the checked size even if the file changed or is no longer eligible.
        self.archives_failures = [dict(row, bytes=offered.get(row['path'], {}).get('bytes', 0))
                                  for row in failures]
        self.archives_result = None
        self.archives_busy = False
        self.archives_retry_dialog = bool(self.archives_failures) and self.archives_from_dialog
        if self.archives_retry_dialog:
            failed_paths = {r['path'] for r in self.archives_failures}
            remaining = [r for r in offered.values() if r['path'] in failed_paths]
            self.archives_prompt_offer = dict(bytes=sum(r['bytes'] for r in remaining), files=remaining,
                                             paths=[r['path'] for r in remaining])
        else:
            self.archives_prompt_offer = None
        self.archives_deleting_offer = None
        gone = set(removed)
        self.form['imported_archives'] = [r for r in self.form['imported_archives']
                                          if r['path'] not in gone and self.archive_path(r['path']) not in gone]
        self.archive_view = None
        self.archives_freed = freed
        self.archives_toast_until = time.monotonic() + 3 if freed else 0.
        self.persist()

    def archives_dialog_view(self, offer, idle, error, update):
        files = (offer or {}).get('files', [])
        kept = self.form['kept_archives']
        new = any(self.archive_identity(row) not in kept for row in files)
        remind = (self.page == 'launcher' and not error and (not update['remind'] or self.archives_busy)
                  and ((idle and ((offer or {}).get('bytes', 0) >= 2**30 and new or self.archives_retry_dialog))
                       or self.archives_busy and self.archives_from_dialog))
        if remind and not self.archives_busy and not self.archives_retry_dialog:
            self.archives_prompt_offer = offer
        groups = {}
        for row in files:
            folder = str(Path(row['path']).parent)
            groups.setdefault(folder, []).append(dict(name=Path(row['path']).name, size=self.archive_size(row['bytes'])))
        size, count = self.archive_size((offer or {}).get('bytes', 0)), len(files)
        retry = self.archives_retry_dialog
        if retry:
            failed_title = self.t('%d file could not be deleted' if count == 1 else '%d files could not be deleted',
                                  '%d 个文件未能删除') % count
            title = (self.t('%s freed. ', '已释放 %s，') % self.archive_size(self.archives_freed)
                     if self.archives_freed else '') + failed_title
        else:
            title = self.t('Free up %s of disk space', '可以释放 %s 磁盘空间') % size
        return dict(remind=bool(remind), size=size, count=count, retry=retry, title=title,
                    body='' if retry else self.t(
                        'The imported offline package ZIPs are still on the drive, and FreeVideo no longer needs them. '
                        'Deleting them does not affect models, the runtime or your videos.',
                        '导入过的离线包压缩包仍保留在磁盘上，FreeVideo 已不再需要。删除后，模型、运行环境和作品都不受影响。'),
                    delete_text=(self.t('Deleting…', '正在删除…') if self.archives_busy else
                                 self.t('Retry', '重试') if retry else
                                 self.t('Delete and free %s', '删除并释放 %s') % size),
                    keep_text=self.t('Keep for now', '暂时保留'),
                    footnote=self.t('You can also delete them later in Settings › Preferences › Storage.',
                                    '以后也可以在“设置 → 偏好 → 存储”里删除。'),
                    groups=[dict(folder=folder, files=rows) for folder, rows in groups.items()])

    def archives_text(self):
        offer = self.archive_offer()
        if offer and offer['bytes'] > 0:
            return self.t('The ZIPs used for importing are no longer needed. Deleting them frees %s.',
                          '导入用的压缩包已不再需要，删除后可释放 %s。') % self.archive_size(offer['bytes'])
        return ''

    def archives_confirm_text(self):
        offer = self.archive_offer()
        if not offer or offer['bytes'] <= 0:
            return ''
        count = len(offer['paths'])
        values = dict(count=count, size=self.archive_size(offer['bytes']))
        if count == 1:
            return self.t('Delete 1 ZIP file ({size})? This cannot be undone.', '删除 {count} 个压缩包（{size}）？删除后不能恢复。', values)
        return self.t('Delete {count} ZIP files ({size})? This cannot be undone.', '删除 {count} 个压缩包（{size}）？删除后不能恢复。', values)

    def archives_done_text(self):
        freed = getattr(self, 'archives_freed', 0) or 0
        return self.t('ZIP files deleted · %s freed', '已删除压缩包 · 释放 %s') % self.archive_size(freed) if freed > 0 else ''

    def archives_failed_text(self):
        return '\n'.join(self.t('%s (%s): %s', '%s（%s）：%s') % (
                             Path(row['path']).name, self.archive_size(row['bytes']),
                             self.t(*ARCHIVE_FAILURES.get(row.get('reason'), ARCHIVE_FAILURES['failed'])))
                         for row in self.archives_failures)

    def licenses(self, row):
        """What the consent accepts, listed when the user reads the licences: an offline runtime's, or the installation plan's."""
        from .component_licenses import MODEL, named
        if getattr(self.controller, 'fixed_environment', False) is True:
            rows = self.controller.licenses
        else:
            rows = [named(url) for url in row.get('plan', {}).get('licenses') or ()]
        return self.licence_rows(rows or [MODEL])

    def licence_rows(self, rows):
        """Rows of component_licenses as the window that lists them draws them."""
        from .component_licenses import is_file
        return [dict(key=value['key'], name=self.t(*value['name']), license=self.t(*value['license']),
                     terms=self.t(*value['terms']) if value['terms'] else '', url=value['link'], file=is_file(value['link']))
                for value in rows]

    def lan_qr_rows(self):
        """The first access link as rows of '0'/'1' for the settings page to draw."""
        links = self.controller.access_links
        if self.controller.state.get('status') != 'open' or not isinstance(links, list) or not links:
            return []
        return _qr_rows(str(links[0]))

    def lan_password_state(self):
        """(supported, set) for the optional LAN password; unsupported without the access module."""
        engine = (self.controller.selection or {}).get('engine')
        try:
            lan_password = _lan_password()
            return True, bool(engine) and bool(lan_password.is_set(engine))
        except (ImportError, OSError):
            return False, False

    def lan_password_min(self):
        try:
            lan_password = _lan_password()
            return int(getattr(lan_password, 'MIN_LENGTH', 6))
        except (ImportError, OSError, TypeError, ValueError):
            return 6

    def change_lan_password(self, text=None):
        """Set or change the password (text), or remove it (None). Other devices must sign in again."""
        engine = (self.controller.selection or {}).get('engine')
        if not engine:
            return
        lan_password = _lan_password()
        if text is None:
            lan_password.remove(engine)
        else:
            text = str(text)
            least = self.lan_password_min()
            if len(text) < least:
                raise ValueError(self.t('Use at least {count} characters.', '至少 {count} 个字符。', dict(count=least)))
            lan_password.set_password(engine, text)
        # The links change with the password; do not wait for the next poll.
        self.controller.access_polled = 0

    def lan_programs_state(self):
        """(whether programs on other computers may use this FreeVideo, whether they could until a moment ago). Their key ends
        by the switch, with LAN access and with the password or link it was made for (lan_programs)."""
        engine = (self.controller.selection or {}).get('engine')
        if not engine or self.form.get('lan_access') is not True:
            return False, False
        from . import lan_programs
        try:
            on = lan_programs.current(engine) is not None
        except (OSError, ValueError):
            return False, False
        if on:
            self.lan_programs_seen = engine
        return on, not on and self.lan_programs_seen == engine

    def change_lan_programs(self, action):
        """'on', 'off' or 'replace'. What could not be saved stays as it was and is said under the switch."""
        engine = (self.controller.selection or {}).get('engine')
        if not engine or action != 'off' and self.form.get('lan_access') is not True:
            return
        from . import lan_programs
        try:
            with self.store.exclusive():
                if action == 'off':
                    lan_programs.off(engine)
                elif action == 'replace' or lan_programs.current(engine) is None:
                    lan_programs.renew(engine)
            self.lan_programs_failed = ''
        except OSError as error:
            log_error('Programs on other computers, %s: %s' % (action, type(error).__name__))
            self.lan_programs_failed = action

    def lan_programs_message(self):
        failed = self.lan_programs_failed
        return (self.t('Could not turn it on. Try again.', '未能开启。请重试。') if failed == 'on' else
                self.t('Could not turn it off. Try again.', '未能关闭。请重试。') if failed == 'off' else
                self.t('Could not replace it. Try again.', '未能更换。请重试。') if failed else '')

    def lan_programs_text(self):
        """What Copy puts on the clipboard: address, key and an example. '' while there is no address. The key goes nowhere else:
        not into a snapshot, a log or a report."""
        from . import lan_programs
        engine, links = (self.controller.selection or {}).get('engine'), self.controller.access_links
        row = lan_programs.current(engine) if engine else None
        if row is None or self.controller.state.get('status') != 'open' or not isinstance(links, list) or not links:
            return ''
        parts = urlsplit(str(links[0]))
        address = '%s://%s%s' % (parts.scheme, parts.netloc, lan_programs.PREFIX)
        return '\n'.join((
            self.t('FreeVideo: make images and videos from a program on another computer', 'FreeVideo：在其他电脑上用程序生成图片和视频'), '',
            self.t('Address: {address}', '地址：{address}', dict(address=address)),
            self.t('Connection key: {key}', '连接密钥：{key}', dict(key=row['key'])), '',
            self.t('Send this with every request: {header}', '每个请求都要带上：{header}', dict(header='Authorization: Bearer ' + row['key'])),
            self.t('First send a GET request to the address above: it returns the full instructions and the sizes and lengths to choose from.',
                   '先用 GET 请求上面的地址，会返回完整的用法，以及可以选择的尺寸和时长。'), '',
            self.t('Example: a 5-second video (on Windows, run it in Command Prompt)', '例子：生成一条 5 秒的视频（Windows 请在命令提示符中运行）'),
            lan_programs.example(address, row['key']),
            self.t("The answer has the task's id. GET /jobs/ID shows its progress; when it is done, GET /jobs/ID/result downloads the video.",
                   '返回的内容里有任务编号（id）。用 GET /jobs/编号 查看进度，完成后用 GET /jobs/编号/result 下载视频。'), '',
            self.t('If it cannot connect, copy this again in the FreeVideo launcher: the address of the computer that runs FreeVideo may have changed.',
                   '如果连接不上，请在 FreeVideo 启动器里重新复制，运行 FreeVideo 的电脑的地址可能已经改变。'),
            self.t('Anyone with the key can make images and videos on the computer that runs FreeVideo, so keep it private.',
                   '拿到密钥的人可以用运行 FreeVideo 的电脑生成图片和视频，请勿公开。'), ''))

    REPORT_COOLDOWN = 60.

    @staticmethod
    def report_key(error, title):
        return f'{error}\x01{title}'

    def report_cooling(self, key):
        opened, at = self.report_opened
        return bool(opened) and opened == key and time.monotonic() - at < self.REPORT_COOLDOWN

    def start_report(self, error, title):
        """True when the form is to be opened now; a second click on the same report within the cooldown is not."""
        key = self.report_key(error, title)
        if self.report_cooling(key):
            return False
        self.report_opened = (key, time.monotonic())
        return True

    def offline_models(self):
        """Usable model packages (offline_packages.imported_models), counted again only when something that changes the count did.

        Counting checks every file an installed runtime lists, hundreds of them, and the
        snapshot is read several times a second: counting on each read kept the window
        busy, so controls timed out.
        """
        batch, cleanup = self.importer.state, self.cleaner.state
        key = (self.form['offline_runtime'], tuple(self.form['offline_models']),
               self.importer.busy, batch.get('status'), batch.get('ready_root'), len(batch.get('packages', ())),
               self.cleaner.busy, cleanup.get('status'), cleanup.get('bytes'),
               bool(self.upgrade.active), bool(self.model_switch))
        if self.package_count[0] != key:
            from .offline_packages import imported_models
            self.package_count = (key, imported_models(self.form['offline_runtime'], self.form['offline_models']))
        return self.package_count[1]

    def offline_model_names(self):
        """What the imported packages hold, as words inside a sentence."""
        from .model_status import NAMES
        language, found = self.ui_language(), self.offline_models()

        def word(key):
            text = self.t(*NAMES[key])
            if language == 'de':        # its nouns have a capital anywhere
                return text
            return (text[:1].translate({ord('İ'): 'i', ord('I'): 'ı'}) if language == 'tr' else text[:1]).lower() + text[1:]
        return dict(imported=('、' if language in ('zh-Hans', 'zh-Hant', 'ja') else ', ').join(map(word, found['usable'])),
                    incomplete=[word(key) for key in found['incomplete']])

    def snapshot(self):
        return self.one_look(self._snapshot)

    def _snapshot(self):
        from .failure_details import REPAIR_KINDS, WRONG_FILE, launcher_failure, redacted_launcher_error, display_launcher_error, model_mismatch_package
        from .launcher_copy import display, log_name, progress_view, source_name
        language = self.ui_language()     # engine progress text in any language with a file
        row = self.controller.state
        first_use = self.first_use_installing()
        busy = self.controller.busy or self.importer.busy or self.cleaner.busy or first_use
        # The sidebar card shows work being done; a plan waiting for confirmation is not work, but an
        # import or a cleanup started from that page is.
        working = bool(self.importer.busy or self.cleaner.busy or first_use
                       or (self.controller.busy and row.get('status') != 'review'))
        lan_programs, lan_programs_ended = self.lan_programs_state()
        task = row.get('task', {})
        port_from = int(row['moved_from']) if row.get('status') == 'open' and 'moved_from' in row else 0
        port_to = (urlsplit(row.get('selection', {}).get('url') or row['url']).port or 80) if port_from else 0
        core_repair_needed = row.get('status') == 'open' and row.get('core_repair_needed') is True
        progress = progress_view(task.get('progress') or {}, language)
        offline_review = self.importer.state.get('status') == 'review'
        offline_progress = self.page == 'progress' and self.offline_review_page is not None
        if offline_progress:
            progress = progress_view(self.importer.state, language)
        overall = progress_view(row.get('overall') or task.get('phase_progress') or {}, language)
        if (self.first_use_run or self.first_use_installing() or self.first_use_failure()) and (row.get('overall') or {}).get('label') in ENV_ONLY_PHASES:
            # The first install sets up the environment alone: its parallel phase downloads no model, so it does not say so.
            overall = dict(overall, label=self.t(*ENV_ONLY_PHASES[row['overall']['label']]))
        waits_for_video = task.get('stage') == 'turn' and self.controller.busy
        if waits_for_video:
            # Nothing is installed until the video in hand is done; the share stays where the download brought it.
            overall, progress = dict(overall, label=self.t('Downloaded. Installation starts when the video being generated is done.',
                                                           '下载完成，正在生成的视频做完后开始安装。')), {}
        if self.importer.busy:
            # The sidebar's Working card follows the offline import, not the idle installer.
            state = self.importer.state
            if state.get('status') == 'downloading':
                label = self.t('Downloading models', '下载模型')
            elif state.get('status') == 'preparing':
                label = self.t('Checking offline packages', '检查离线包')
            else:
                label = self.t('Importing offline packages', '导入离线包')
                if (state.get('count') or 0) > 1:
                    label += ' %d/%d' % (state.get('index') or 1, state['count'])
                if state.get('detail'):
                    label += ' · ' + display(state['detail'], language)
            overall = dict(label=label, done=state.get('done'), total=state.get('total'))
        offline = False
        if first_use and not self.controller.busy and not self.importer.busy:
            from . import engine_install
            step = engine_install.read(self.controller.selection['engine'])
            named = ENV_ONLY_PHASES.get(step['step'])   # this install downloads no model, so its phase does not say so
            overall = dict(label=self.t(*named) if named else
                           display(step['step'], language) or self.t('Installing FreeVideo', '正在安装 FreeVideo'),
                           done=step['done'], total=step['total'])
            offline = bool(step.get('offline'))
        shortcut = row.get('shortcut') or {}
        # The offline import reports through self.error; what the idle installer last reported stays off its page.
        self._end_skip_when_check_ends()
        raw_error = self._raw_error(installer=not self.offline_page())
        hidden = [(self.token, '<REDACTED>')] if self.token else []
        error = self.seen(('error', raw_error, self.token), lambda: redacted_launcher_error(raw_error, hidden))
        by_id = {r['id']: r for r in self.model_groups}
        # The page that opens at once on a first start is open before its engine and models are there: nothing is ready yet.
        ready = bool((row.get('selection', {}).get('ready') or row.get('status') == 'open')
                     and not (self.controller.selection or {}).get('page_only')
                     and not self.video_lacks())     # an engine-only install without any model is never ready
        models = []
        states = {'ready': ('Ready', '已就绪'), 'done': ('Done', '已完成'), 'waiting': ('Waiting for scan', '等待检查'),
                  'pending': ('Download needed', '需要下载'), 'replace': ('Needs replacing', '需要替换'),
                  'queued': ('Waiting to download', '等待下载'), 'downloading': ('Downloading', '正在下载'),
                  'verifying': ('Downloaded; verifying', '已下载，正在校验'),
                  'paused': ('Paused', '已暂停'),
                  'offline-replace': ('Will be replaced with the version from the offline package', '换成离线包里的版本'),
                  'installed': ('Installed; no change needed', '已安装，无需改动')}
        review = row.get('status') == 'review'
        # The model files are checked once the environment is installed; until their step
        # reports, say that instead of a bare "waiting".
        before_models = (row.get('action') == 'install' and row.get('status') == 'running'
                         and not (row.get('task', {}).get('model_groups') or row.get('model_groups')))
        # Offline review names its groups from the review itself: the group whose file is
        # replaced, and in an installed offline copy the groups that stay as they are.
        replaced = set()
        if offline_review:
            from .offline_packages import pack_title
            zh_names = {chinese: key for key, (_, chinese) in NAMES.items()}
            replaced = {zh_names.get(pack_title(str(entry.get('path', '')), zh=True).split('（', 1)[0])
                        for entry in self.importer.state.get('replace_models', [])}
        kept = offline_review and self.offline_installation() is not None
        interrupted = ('Network interrupted; resumes automatically when it returns (downloaded parts are kept)',
                       '网络中断，恢复后会自动继续（已下载的部分会保留）')
        long_interrupted = ('Network interrupted; reconnecting. You can also choose another download source',
                            '网络断开，正在重新连接。也可以换一个下载来源')
        stalled_names = set()
        from .failure_details import CUT_OFF
        for name in FAMILIES:
            if name == 'image' and name not in by_id:
                continue  # Optional weights have their own receipt; video ready cannot make them ready.
            if name == 'sampling' and name not in by_id and not self.form['sampling_caches']:
                continue
            if offline_review and name == 'sampling' and name not in replaced:
                continue
            item = dict(by_id.get(name, {}))
            state = 'ready' if ready and name != 'image' else item.get('state', 'waiting')
            if offline_review and (name in replaced or kept):
                state = 'offline-replace' if name in replaced else 'installed'
            if state == 'pending':
                # Part of the group is ready; the rest (often small config files) waits for a download slot.
                state = 'queued'
            elif state == 'waiting' and item.get('download_bytes'):
                state = 'pending' if review else 'queued'
            elif state == 'waiting' and 0 < item.get('total_bytes', 0) <= item.get('verified_bytes', 0):
                # Every file of this group is here and already verified: nothing is left to check.
                # Files that only match in size still wait for their integrity check.
                state = 'ready'
            if state == 'ready' and item.get('download_bytes') and not review:
                state = 'done'  # Downloaded during this installation.
            total = item.get('total_bytes', 0)
            done = total if state == 'ready' else min(total,
                    item.get('verified_bytes', 0)+item.get('downloaded_bytes', 0))
            if state == 'waiting' and re.search(r'^Failed step: |^' + CUT_OFF, str(raw_error or ''), re.M):
                # The step that stopped the setup left this one unchecked; it is not "waiting" for anything.
                state = 'unfinished'
                shown = ('Not started', '未开始')
            elif state == 'waiting' and before_models:
                shown = ('Checked after setup', '安装环境后检查')
            else:
                shown = states.get(state, states['waiting'])
            if not hasattr(self, 'download_stall'):
                self.download_stall = DownloadStall()
            named = progress.get('activity') == 'download' and progress.get('name') == self.t(*NAMES[name])
            # Only bytes that are still arriving can stall: a file being verified, ready or done is not "interrupted".
            if self.download_stall.stalled(name, (item.get('downloaded_bytes', 0), progress.get('done') if named else None),
                                           (state == 'downloading' or named and state not in ('verifying', 'ready', 'done'))
                                           and self.controller.busy):
                if self.download_stall.long(name):
                    interrupted = long_interrupted
                shown = interrupted
                stalled_names.add(self.t(*NAMES[name]))
            elif state == 'paused' and self.controller.busy:
                # The setup has no pause key: a row the engine left "paused" while it still runs waits for a download slot.
                state = 'queued'
                shown = states['queued']
            elif (state == 'paused' and row.get('status') == 'failed'
                  and launcher_failure(error, zh=False).get('kind') in ('download', 'model-source')):
                # The setup stopped on the network: the row says so, as the card above does.
                # Any other failure leaves the row "Paused"; the card carries its own cause.
                wrong = launcher_failure(error, zh=False).get('wrong_file')
                shown = WRONG_FILE[wrong][0] if wrong else ('Network interrupted', '网络中断')
            models.append(dict(id=name, title=self.t(*NAMES[name]), state=state, links=not offline_review,
                detail=self.t(*shown), done=done, total=total,
                found=item.get('existing_bytes', 0), download=item.get('download_bytes', 0),
                rate='%.1f MiB/s' % (item['bytes_per_second']/2**20) if item.get('bytes_per_second') else ''))
        image_pack = self.image_pack_view(kept=True)
        image_pack['enough_disk'] = self.image_disk_fits(image_pack['total_bytes'])
        if self.video_missing() and image_pack['state'] == 'missing' and not self.installed_machine().get('engine_only'):
            # Set up with an image model alone: Qwen-Image is shown only when its files are here (or on their way). An
            # installation of the environment alone (the first install) offers every model on the Models page.
            image_pack['visible'] = False
        prompt_model = self.prompt_model_view()
        try:
            from .download_settings import observed_speed
            root = self.engine_root()
            speed = self.seen(('speed', str(root)), lambda: observed_speed(root)) or 0
        except Exception:
            speed = 0
        h3 = self.image_pack_view('h3-image', kept=True)
        if h3['visible'] and sys.platform != 'darwin' and 'h3-image' not in by_id:
            models.append(dict(id='h3-image', title=h3['title'], state=h3['state'], detail=h3['detail'],
                               done=h3['downloaded_bytes'], total=h3['total_bytes'], found=h3['verified_bytes'],
                               download=h3['bytes'], rate=''))
        if image_pack['visible'] and 'image' not in by_id:
            models.append(dict(id='image', title=image_pack['title'], state=image_pack['state'],
                               detail=image_pack['detail'], done=image_pack['downloaded_bytes'],
                               total=image_pack['total_bytes'], found=image_pack['verified_bytes'],
                               download=image_pack['bytes'], rate=''))
        # A model download names its group, so it shows the group's download, as in the plan and the rows below.
        groups = {self.t(*NAMES[group['id']]): group for group in self.model_groups
                  if group.get('id') in NAMES and group.get('download_bytes')}
        current = progress
        if progress.get('activity') == 'download' and progress.get('name') in groups:
            group = groups[progress['name']]
            current = dict(progress, unit='bytes', total=group['download_bytes'],
                           done=min(group['download_bytes'], group.get('downloaded_bytes') or 0),
                           rate=group.get('bytes_per_second') or progress.get('rate'))
        file_text = progress_text(current, self.ui_language(), decimal_sizes=True)
        if not hasattr(self, 'model_line'):
            self.model_line = ModelLine()
        steady = self.model_line.line(progress, groups, display('Connecting to download server', language), language,
                                      True)
        file_text = steady if steady is not None else file_text
        if progress.get('activity') == 'download' and progress.get('name') in stalled_names:
            steady = file_text = self.t(*interrupted)
        if self.importer.busy and self.importer.state.get('activity'):
            imported = self.importer.state
            file_text = progress_text(dict(activity=imported['activity'], unit='bytes',
                name=display('Package files', language), done=imported.get('activity_done'), total=imported.get('activity_total')), language)
        if not hasattr(self, 'line_hold'):
            self.line_hold = LineHold()
        detail = clean(progress.get('detail', ''))
        urgent = (progress.get('notice') or progress.get('activity') == 'resume'
                  or progress.get('state') in ('failed', 'cancelled') or steady == display('Connecting to download server', language) or steady == self.t(*interrupted))
        held = self.line_hold.text(file_text or detail, immediate=bool(urgent), zh=language)   # a change of language resets the hold
        if held != (file_text or detail):
            file_text, detail = held, ''
        else:
            detail = '' if file_text else detail
        # The time row's estimate: only while downloading, from what is left at the current speed.
        from .setup_progress import number
        left, rate = (current.get('total') or 0) - (current.get('done') or 0), current.get('rate')
        remaining = (left / rate if current.get('activity') == 'download' and current.get('unit') == 'bytes'
                     and number(rate) and rate > 0 and number(left) and left > 0 else None)
        try:
            file = self.engine_root() / 'download-settings.json'
            preferences = self.seen(('download settings', str(file)), lambda: download_preferences(file))
        except (OSError, ValueError):
            preferences = dict(source='auto', proxy_mode='auto')
        source = preferences['source']
        from . import download_mirror
        mirror = download_mirror.address(preferences)
        plan = row.get('plan', {})
        from .model_repair import review_lines
        replace_models = self.both(lambda zh: review_lines(self.importer.state.get('replace_models', []) if offline_review else
                                                           plan.get('replace_models', []), zh=zh, offline=offline_review))
        estimate = []
        if plan.get('disk_mode') == 'extreme':
            estimate.append(self.t('Space saver (automatic)', '极限省空间（自动启用）'))
        gpu = plan.get('inventory', {}).get('hardware', {}).get('gpu_name')
        if gpu:
            estimate.append(gpu)
        if 'model_download_bytes' in plan:
            from .bootstrap import download_bytes
            estimate.append(self.t('Download {size}', '需下载 {size}', dict(size=size_text(download_bytes(plan), decimal_sizes=True))))
        if row.get('disks'):
            estimate.append(self.t('Peak disk ~{size}', '磁盘峰值约 {size}', dict(size=size_text(sum(d.get('needed_bytes', 0) for d in row['disks']), decimal_sizes=True))))
        update = self.update_view()
        probe = self.probe.snapshot()
        if probe.get('status') == 'failed' and probe.get('error'):
            from .download_settings import SPEED_TEST_DENIED, SPEED_TEST_REASONS
            reasons = dict(SPEED_TEST_REASONS, denied=SPEED_TEST_DENIED)
            probe = dict(probe, error=self.t(*reasons.get(probe.get('reason'), SPEED_TEST_REASONS['other'])))
        speeds = []
        for group, entries in probe.get('sources', {}).items():
            for entry in entries:
                names = {'edge-models': ('Video model', '视频模型'), 'vdn-models': ('Decoder', '解码器'),
                         'encoder-models': ('Text encoder', '文本编码器'),
                         'image-models': NAMES['image'],
                         'models': NAMES['text'], 'pypi': ('Python packages', 'Python 依赖'),
                         'github': ('Tools', '安装工具'), 'git': ('Git', 'Git'), 'cuda': ('CUDA', 'CUDA')}
                if group.startswith('torch-'):
                    names[group] = ('GPU packages', 'GPU 依赖')
                route = self.t('direct', '直连') if entry.get('route') == 'direct' else self.t('current connection', '当前连接')
                speeds.append(dict(source=self.both(lambda zh: source_name(entry['id'], zh))+' · '+route, group=self.t(*names.get(group, (group, group))),
                    ok=entry.get('ok', False), rate=self.both(lambda zh: speed_text(entry, zh))))
        from .sampling_assets import total_bytes
        # The controller's record of the exception (class names and errno) belongs to its own message only: it tells an
        # unexpected failure from a message the launcher wrote, which str(error) alone cannot.
        own = (bool(row.get('error')) and not (self.error or self.browser_error or self.page_error)
               and not self.offline_page())
        repair_state = dict(can_repair=self.can_repair(), repairs_page=self.repairs_page(), unavailable=self.repair_unavailable())
        retry = self.retry_kind()
        launch = retry == 'launch'
        from .failure_details import MODEL_FOLDER_CROWDED, away_drive
        # The person's own folder, as the unredacted error names it: shown whole on the card, matched with "Reuse models".
        crowded = re.search(MODEL_FOLDER_CROWDED, str(raw_error or ''), re.M)
        failure = self.both(lambda zh: launcher_failure(error, zh=zh, **repair_state, model_package=model_mismatch_package(raw_error, zh),
                                                        exception=row.get('exception') if own else None, launch=launch,
                                                        reuse_folders=self.form.get('model_dirs') or (),
                                                        crowded_folder=crowded.group(1).strip() if crowded else '',
                                                        lost_python=self.lost_python_state(), offline=retry in ('import', 'prepare')))
        archive = None
        if error and self.repair_unavailable() == 'offline' and self.offline_installation() is not None:
            from .failure_details import offline_files
            archive = self.offline_archive()
            failure = self.both(lambda zh: offline_files(failure, raw_error, archive, zh, self.other_package)) or failure
        if failure.get('kind') == 'model-folder-crowded':
            # Translated with the placeholder; the path is shown whole, as found.
            failure['detail'] = failure['detail'].replace('{folder}', failure['folder'])
        drive = failure.get('kind') == 'disk-missing' and (failure.get('disk') or away_drive(raw_error))
        if drive:
            # Which disk it is: the text handed in no longer says it, as paths are left out of what is shown.
            failure['action'] = (self.t('Connect "{name}" and try again, or install on another disk.', '请接上“{name}”后重试，或者改装到其他硬盘。', {'name': drive})
                                 if self.form['new_comfy'] else self.t('Connect "{name}", then try again.', '请接上“{name}”后重试。', {'name': drive}))
        if failure.get('kind') == 'gpu-driver-missing':
            from .display_adapters import adapters, line, nvidia_driver_listed, only_other_vendors
            names = adapters()
            note = self.both(lambda zh: line(zh, names))
            if note:
                failure['note'] = note
            if only_other_vendors(names):
                # No NVIDIA card is listed: the card says what FreeVideo needs; the note names what was found.
                from .failure_details import UNSUPPORTED_VENDOR, card_text
                failure['title'], failure['action'] = self.both(lambda zh: card_text(UNSUPPORTED_VENDOR, zh, launch))
                # Its own kind: like an unsupported card it offers no "Report a problem" (a report cannot change it).
                failure['kind'], failure['adapter'] = 'gpu-vendor', names[0]
            elif nvidia_driver_listed(names):
                # Its driver named the card, so a driver is installed but does not answer: reinstall it.
                from .failure_details import DRIVER_NOT_WORKING, card_text
                failure['title'], failure['action'] = self.both(lambda zh: card_text(DRIVER_NOT_WORKING, zh, launch))
            elif names:
                from .failure_details import DRIVER_FOR_LISTED_CARD, card_text
                failure['title'], failure['action'] = self.both(lambda zh: card_text(DRIVER_FOR_LISTED_CARD, zh, launch))
        if failure.get('kind') == 'gpu-driver-not-loaded':
            # Windows can say why the installed driver does not answer: a disabled card, a driver that did not start, or
            # a card Windows does not detect now. Any other answer, or none, keeps the general card.
            from .failure_details import NVIDIA_DEVICE_CARDS
            card = NVIDIA_DEVICE_CARDS.get(self.nvidia_device_state())
            if card:
                failure['title'], failure['action'] = self.both(lambda zh: (card[0][zh], card[1][zh]))
        if launch and row.get('silent_exit') and self.relaunched:
            # Opened afresh and still no output: one sentence and "Retry launch" (the log stays in the details).
            from .failure_details import SILENT_START_CARD
            failure['detail'], failure['action'], failure['kind'] = self.both(lambda zh: SILENT_START_CARD[zh]), '', 'silent-start'
        if re.search(r'^Failed step: ', str(raw_error or ''), re.M):
            from .failure_details import UNKNOWN_NEXT_STEP
            failure['step'] = True
            for sentence in UNKNOWN_NEXT_STEP:
                failure['detail'] = failure['detail'].replace(sentence, '').strip()
            # One written sentence on why and what is kept, by the kind of error; none when the kind is not known. The card
            # shows no action beside a detail, so a cause with a next step of its own keeps it (the disk's sentence says both).
            known = failure['action'] and failure.get('kind') != 'disk'
            for pattern, words in STEP_CAUSES:
                if not known and not failure['detail'] and re.search(pattern, str(raw_error or ''), re.I):
                    failure['detail'] = self.both(lambda zh: words[zh])
                    break
        if failure.get('kind') == 'environment-python-orphaned' and not failure.get('path'):
            # Which file is missing: shown whole on the card, left out of the copied details.
            missing = self.missing_python()
            if missing:
                failure['path'] = missing
        elif failure.get('path'):
            # The local repair instruction needs the actual file location; copied details stay redacted.
            from .model_repair import MISMATCH_PATH
            for line in reversed(raw_error.splitlines()):
                if line.startswith(MISMATCH_PATH + ': ') and line[len(MISMATCH_PATH) + 2:]:
                    failure['path'] = line[len(MISMATCH_PATH) + 2:]
                    break
        if failure.get('kind') == 'folder-denied':
            # The folder the installer could not move, as it named it; copied details stay redacted.
            from .install import FOLDER_DENIED_PATH
            for line in reversed(raw_error.splitlines()):
                if line.startswith(FOLDER_DENIED_PATH + ': '):
                    failure['path'] = line[len(FOLDER_DENIED_PATH) + 2:]
                    break
            # Whether the main key repairs the folder's permissions before it tries again.
            failure['fix'] = '[WinError 5]' in raw_error and bool(failure.get('path')) and self._repairable(failure['path'])
        if failure.get('kind') == 'engine-folder-denied' and not failure.get('path'):
            # The error names only a drive; the card names the folder the person chose, copied details stay redacted.
            try:
                failure['path'] = str(self.engine_root())
            except Exception:
                pass
        if failure.get('kind') == 'update-start-blocked' and self.update_blocked_path:
            # The card names the folder the user can start the new launcher from; copied details stay redacted.
            failure['path'] = str(Path(self.update_blocked_path).parent)
        if failure.get('kind') in ('permission', 'engine-folder-denied') and row.get('error') and row.get('denied'):
            from .denied_access import card_text
            # The card shows the detail instead of the action, so the action goes under the location.
            location = self.both(lambda zh: card_text(row['denied'], zh))
            if location:
                failure = dict(failure, detail=location + '\n' + failure['action'], action='')
        reasons = self.importer.state.get('write_reasons') or []
        if (self.importer.state.get('status') == 'error' and reasons
                and self.error == self.importer.state.get('error') and failure.get('kind') != 'runtime-alias'):
            from .offline_errors import guidance
            failure = dict(title=self.both(lambda zh: guidance('import-title', zh)),
                           detail=self.both(lambda zh: guidance(reasons[0], zh)), action='', kind='offline-write')
        disk = self.disk_view(row, failure)
        if disk and str(failure.get('kind', '')).startswith('disk'):
            other_disk = self.form['new_comfy'] and any(d['enough'] for d in disk['others'])
            failure = self.both(lambda zh: launcher_failure(error, zh=zh, other_disk=other_disk,
                                                            disk_name=disk['name'] if disk['problem'] == 'disconnected' else ''))
        # A problem card comes first: no update window opens over it (one already open closes
        # without counting as "Later", and reminds again once the card is gone). Repair installs
        # the launcher's own engine as it sets up again, so with Repair on the card the engine
        # update is part of it rather than a second offer.
        repair_offered = bool(error) and (self.can_repair() and failure.get('kind') in REPAIR_KINDS
                                          or failure.get('kind') == 'offline-files' and bool(archive))
        update = dict(update, remind=update['remind'] and not error,
                      with_repair=repair_offered and bool(update.get('engine')))
        cleanup = dict(self.cleaner.state, busy=self.cleaner.busy)
        from .offline_errors import alias_failure
        if alias_failure(cleanup.get('error', '')):
            cleanup['error'] = self.both(lambda zh: display_launcher_error(cleanup['error'], zh=zh))
        elif cleanup.get('status') == 'error':
            cleanup['message'] = self.t(*CLEANUP_FAILURES.get(cleanup.get('reason'), CLEANUP_FAILURES['failed']))
        # A video running now (the last queue reading of our ComfyUI): the switch waits for it, and the page says so only then.
        model_upgrade = dict(self.upgrade.state, busy=self.upgrade.busy, video_running=self.queue_state is True,
                             held=self.held_videos())
        if self.fresh_install_session and model_upgrade.get('status') in ('available', 'low-disk'):
            # The first launch after a fresh install offers no download: the switch-model card waits for the next launch.
            model_upgrade['status'] = 'none'
        if alias_failure(model_upgrade.get('error', '')):
            model_upgrade['error'] = self.both(lambda zh: display_launcher_error(model_upgrade['error'], zh=zh))
        archive_offer = (self.archives_deleting_offer if self.archives_busy else
                         self.archives_prompt_offer if self.archives_retry_dialog else self.archive_offer())
        archives_idle = bool(archive_offer and archive_offer['paths']) and self.archives_idle()
        archive_dialog = self.archives_dialog_view(archive_offer, archives_idle, error, update)
        downloads = self.downloads_view()
        inspection_read_error = (row.get('status') == 'failed' and row.get('action') == 'inspect'
                                 and 'Download list error: read' in row.get('error', '').splitlines())
        download_state = dict(checking=bool(self.controller.busy), error=self.download_error,
            needs_check=self.download_error_key in ('unchecked', 'changed'), folder=self.download_export,
            inspection_error=inspection_read_error,
            # Any failed check: the list's own line asks for Check again, so the raw error stays in the details.
            inspection_failed=row.get('status') == 'failed' and row.get('action') == 'inspect',
            notice=downloads['copy']['exported'].format(folder=self.download_export) if self.download_export else '')
        if inspection_read_error:
            download_state.update(error=self.t(*DOWNLOAD_COPY['error_read']), needs_check=True)
        from . import launcher_models
        ways = self.rollback_view() or {}
        disk_away = self.page == 'comfy' and self.action_notice == 'installation_unavailable' and self.away_form == self.form
        return plain_data(dict(download_list=download_state, sampling_cache_bytes=total_bytes(), version=__version__, image_pack=image_pack,
                               model_list=launcher_models.model_list(self, image_pack, prompt_model),
            prompt_model=prompt_model, bytes_per_second=speed,
            disk=disk, decimal_sizes=True, zh=self.chinese(), ui_language=self.ui_language(), **self.language_view(),
            form=dict(self.form), offline_way=self.offline_way(), start_mode=self.start_mode(), first_start=self.first_start(), install_continues=self.install_continues(), first_models=self.first_start('models'), environment_alone=self.page == 'comfy' and self.environment_alone(), env_only_steps=bool((self.page == 'comfy' and self.environment_alone()) or self.first_use_run or self.first_use_installing() or self.first_use_failure()),
            model_choice=self.model_choice(), image_only=self.image_only_choice(),
            image_installed=none_installed(self.installed_machine()),
            image_models_installed=self.image_models_installed(),
            video_missing=self.page == 'launcher' and bool(self.video_lacks()), can_add_video=self.can_add_video(),
            page=self.page, status=('review' if offline_review else self.importer.state['status'] if offline_progress
                                    else row.get('status', 'idle')), busy=busy, working=working,
            action_notice=(self.t('"{name}" is not connected. Connect it, or choose another folder.', '“{name}”没有连接。请接上这块硬盘，或选择其他文件夹。',
                                  {'name': self.away_disk}) if disk_away else
                           self.not_packages_text() if self.action_notice == 'not_a_package' else
                           self.t(*ACTION_COPY[self.action_notice], {'old': self.back_version}) if self.action_notice else ''), disk_away=disk_away,
            action_notice_key=self.action_notice or '',
            setup_pending=bool(self.pending_action) or self.setup_job_wait, setup_job_wait=self.setup_job_wait,
            setup_wait_text=self.t(*ACTION_COPY['setup_job' if self.setup_job_wait else 'setup_queued']),
            can_manage=self.can_manage(), only_updating=self.only_updating(), busy_reason=self.t(*ACTION_COPY[self.busy_key()]), models_reason=self.models_reason(),
            first_use_installing=first_use, first_use_failed=bool(self.first_use_failure()),
            cleanup=cleanup,
            can_cleanup=self.can_manage() and not self.update_working(),
            model_upgrade=dict(model_upgrade, switching=bool(self.model_switch),
                               check=dict(done=overall.get('done'), total=overall.get('total'))
                               if self.model_switch and overall.get('total') else None),
            offline=dict(progress_view(self.importer.state, language), runtime=bool(self.form['offline_runtime']),
                runtime_supported=runtime_packages_supported(), no_internet=self.connection.is_gone and self.needs_connection(),
                models=self.offline_models()['count'], **self.offline_model_names(), runtime_needed=self.runtime_needed(),
                guide=package_instructions(self.runtime_needed(), t=self.t)),
            video_model_guide=self.both(video_instructions),
            adaln_dialog=self.adaln_dialog_view(error, update),
            selected=bool(self.selected), can_repair=self.can_repair(), repair_offered=repair_offered, error=error,
            previous_version=ways.get('back') or '', earlier_version=ways.get('earlier') or '', version_switch=self._version_switch_view(), version_refused=self.version_refused,
            # A confirmed switch kept while the queue is still being asked (change_version): its key says it is checking.
            version_checking=self.version_checking(),
            field_error=dict(self.field_error or {}), retry_kind=self.retry_kind(), notice=self.notice,
            device_change=self.device_change() if self.page == 'launcher' and self.can_repair() else None,
            focus_model_folder=self.focus_model_folder, own_model_folders=self.own_model_folders(), model_folders_away=self.model_folders_away(),
            # Qt reads a list as an array; LEVELS is a tuple.
            compatibility=dict(self.compatibility, levels=list(self.compatibility.get('levels') or ())),
            report=dict(self.report, error=self.t(*EXPORT_FAILURES.get(self.report.get('reason') or 'other',
                                                                         EXPORT_FAILURES['other']))
                        if self.report.get('status') == 'error' else self.report.get('error', '')),
            models=models, overall=overall, progress=progress, detail=detail,
            waits_for_video=waits_for_video, progress_text=file_text, remaining_seconds=remaining, offline_text=self.t(*interrupted) if offline else '',
            # The elapsed row is only shown while working. An idle clock would
            # keep publishing changed snapshots after a launch has failed.
            elapsed=duration(time.monotonic()-self.started) if self.started and busy else '', summary=' · '.join(estimate),
            failure=failure, switch_failed=self.switch_failed(), card_unfit=self.card_unfit(failure, str(raw_error or '')), card_fits=self._card == 'fits', report_opened=self.report_opened[0] if self.report_cooling(self.report_opened[0]) else '',
            source=source, source_name=self.both(lambda zh: source_name(source, zh)), proxy_mode=preferences['proxy_mode'], proxy_address=self.seen('proxy', self.proxy_address),
            speed_limit='%s' % preferences.get('speed_limit', ''), connections='%s' % preferences.get('connections', ''),
            mirror_address=mirror, mirror_said=download_mirror.last(self.engine_root()) if mirror else '',
            probe=probe, speeds=speeds, token_set=bool(self.token),
            log=self.t(*ACTION_COPY['first_use_log']) if first_use else self.tail.text,
            logs=[] if first_use else [dict(label=log_name(n, language), path=str(p)) for n, p in self.controller.terminal_sources()],
            url=(self._browser_url(row.get('url', '')) if row.get('status') == 'open' else ''), shortcut=shortcut,
            unopened=(self.browser_address or '') if self.browser_error and not self.error else '',     # the page no browser was opened for
            access_links=(list(self.controller.access_links) if row.get('status') == 'open'
                          and isinstance(self.controller.access_links, list) else []),
            lan_one=str((self.selected or {}).get('lan_host') or ''), lan_one_away=row.get('lan_status') == 'address-away',
            lan_qr=self.lan_qr_rows(), lan_password_set=self.lan_password_state()[1],
            lan_programs=lan_programs, lan_programs_ended=lan_programs_ended, lan_programs_message=self.lan_programs_message(),
            can_stop_engine=row.get('status') == 'open' and getattr(self.controller, 'owns_server', lambda: False)() is True,
            stopping=bool(busy and row.get('action') in ('stop_engine', 'stop_first_use')) and not self.restarting, restarting=bool(self.restarting),
            lan_password_available=self.lan_password_state()[0], lan_password_min=self.lan_password_min(),
            lan_message=(self.t('LAN access has stopped. Turn it on again.', '局域网访问已停止，请重新开启。')
                         if row.get('lan_status') == 'stopped' else
                         self.t('No LAN address found. Connect to Wi-Fi or a wired network first.', '未找到局域网地址，请先连接 Wi-Fi 或有线网络。')
                         if row.get('lan_status') == 'no-address' else ''),
            port_from=port_from, port_to=port_to, core_repair_needed=core_repair_needed,
            engine_exit_text=self.engine_exit_text(row),
            old_versions=self.old_versions_text(), copied_models=self.copied_models_text(),
            archives=self.archives_text(), archives_confirm=self.archives_confirm_text(),
            archives_done=self.archives_done_text(), archives_failed=self.archives_failed_text(),
            archives_dialog=archive_dialog, archives_busy=self.archives_busy, can_delete_archives=archives_idle,
            archives_toast=(self.t('Freed %s', '已释放 %s') % self.archive_size(self.archives_freed)
                            if self.archives_freed and time.monotonic() < self.archives_toast_until else ''),
            install_location=self.install_location(), location_problem=self.location_problem(),
            can_shortcut=bool(self.controller.selection and self.controller.selection.get('ready')),
            update=self.notes_in_language(update), notes_zh=self.notes_zh(), engine_update_available=bool(row.get('engine_update_available')),
            settings_path=str(self.store.primary),
            review_id=json.dumps(self.importer.state.get('replace_models', []), sort_keys=True) if offline_review else
                      row.get('plan', {}).get('plan_id', ''),
            consent=self.t('I accept the installation plan and model / toolkit licenses.', '我同意安装计划及模型／工具包许可证。'),
            licenses=self.licenses(row), portable=False, needs_consent=bool(getattr(self.controller, 'fixed_environment', False) is True
                and not self.offline_consent().exists()),
            review=dict(engine=str(row.get('selection', {}).get('engine', self.form['engine'])),
                        replace_models=replace_models,
                        comfy=str(row.get('selection', {}).get('root', self.form['comfy'])))))
