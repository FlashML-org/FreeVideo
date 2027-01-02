"""Background launcher updates. Standard library only; no model installation.

Executables live in a versioned user cache. The original EXE stays intact and
forwards to a newer, explicitly approved download on subsequent starts.
"""
from contextlib import contextmanager
import errno
import hashlib
import logging
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout, as_completed
from email.utils import parsedate_to_datetime
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import execution_paths
from .top_level_modules import load
from .monitoring import save
from .long_paths import io_path, resolved, plain, plain_errors
from . import disk_space, known_reasons, network, windows_blocked
from .launcher_settings import default_language
from .system import windows

ed25519, keys = load('freevideo_ed25519'), load('freevideo_update_keys')

REPOSITORY = 'FlashML-org/FreeVideo'
# Mirror repository on the ModelScope domestic site; the release script uploads each release there.
MIRROR_BASE = 'https://modelscope.cn/models/BowenXue/FreeVideo-releases/resolve/master'
# ModelScope redirects large files to its regional CDN: cdn-lfs-cn-<n>.modelscope.cn.
MIRROR_CDN = re.compile(r'cdn-lfs-cn-[0-9]{1,2}\.modelscope\.cn')
UPDATE_STALL_SECONDS = 30
# A source this slow for this long gives way to the next one, keeping the bytes
# already fetched; if every source is slow, the fastest one finishes the file.
UPDATE_SLOW_SECONDS = 15
UPDATE_SLOW_BYTES_PER_SECOND = 256 * 1024
MANIFEST_CHECK_SECONDS = 20
# How long past MANIFEST_CHECK_SECONDS a check waits for a request that does not end by itself (a hung name lookup).
CHECK_GRACE_SECONDS = 5
# How long an install waits for the answer whether its version is still offered.
STILL_OFFERED_SECONDS = 6
# A downloaded update that waited longer than this for its restart is asked about again.
STILL_OFFERED_AGAIN_SECONDS = 600
_metadata_budget = threading.local()
log = logging.getLogger(__name__)


def mirror_url(relative):
    return MIRROR_BASE + '/' + urllib.parse.quote(relative, safe='/')


def source_order(language=None):
    # 'auto' (follow the system) and nothing both mean the system's language.
    language = (default_language() if language is None or str(language).strip().lower() in ('', 'auto') else language).lower()
    # Windows names its locales in words ('Chinese (Simplified)_China'), not 'zh_CN'.
    return ('mirror', 'github') if language.startswith(('zh', 'chinese')) else ('github', 'mirror')


# The channel names the platform; launchers from before combined releases read
# these tags, which the release workflow keeps up to date for them.
CHANNEL = 'windows-preview'
API = 'https://api.github.com/repos/' + REPOSITORY
WEB = 'https://github.com/' + REPOSITORY
RELEASE_PAGE = WEB + '/releases/latest'
MAX_EXE_BYTES = 512 * 2**20
MAX_DMG_BYTES = 2**30
MAC_CHANNEL = 'macos-preview'
# Linux has no release before combined releases, so no platform tag to fall back on.
LINUX_CHANNEL = 'linux-preview'
# Native Windows ARM64 is a platform of its own: its package and manifest names
# differ from x64, so an x64 launcher never reads an ARM64 update and the other
# way round. Like Linux it has no release before combined releases.
WINDOWS_ARM64_CHANNEL = 'windows-arm64-preview'
NO_LEGACY_CHANNELS = (LINUX_CHANNEL, WINDOWS_ARM64_CHANNEL)
# Stable builds follow the latest vX.Y.Z release; nightly builds follow the
# rolling `nightly` prerelease. Both carry every platform in one release.
TRACKS = ('stable', 'nightly')
NIGHTLY_TAG = 'nightly'
RELEASE_ASSETS = {CHANNEL: ('FreeVideo.exe', 'update-windows.json'),
                  MAC_CHANNEL: ('FreeVideo-Mac-arm64.dmg', 'update-macos.json'),
                  LINUX_CHANNEL: ('FreeVideo-Linux-x86_64.AppImage', 'update-linux.json'),
                  WINDOWS_ARM64_CHANNEL: ('FreeVideo-Windows-arm64.exe', 'update-windows-arm64.json')}
CHANNELS = tuple(RELEASE_ASSETS)
MANIFEST_DOMAIN = b'FreeVideo update manifest v1\x00'
# Every platform's mirror manifest carries the release signature, which binds the
# package digest. The Windows launcher also checks a mirror-only download's
# Authenticode publisher. The Mac codesign check before use is an integrity check
# only: it does not require a particular developer identity.
MIRROR_CHANNELS = CHANNELS
RETRY_SECONDS = 60
MAX_RETRY_SECONDS = 15 * 60
OFTEN = 30     # so many tries of a download that lost its connection come RETRY_SECONDS apart, then MAX_RETRY_SECONDS
# No answer may postpone the next attempt beyond the service's own hourly window.
MAX_SERVER_WAIT_SECONDS = 3600
# Every released launcher stops reading update metadata at this size.
MAX_MANIFEST_BYTES = 65536
_api_retry_at = 0.


class UpdateUnavailable(OSError):
    def __init__(self, kind, retry_after=0, need=0):
        # need: for 'disk', the bytes still to free (0 when not known).
        self.kind, self.retry_after, self.need = kind, retry_after, int(need)
        super().__init__('Update service temporarily unavailable')


def retry_after(error):
    """Respect GitHub's primary/secondary limit and HTTP Retry-After headers."""
    if isinstance(error, UpdateUnavailable):
        return error.retry_after
    headers = {str(k).lower(): v for k, v in (getattr(error, 'headers', None) or {}).items()}
    delays = [0]
    value = headers.get('retry-after', '')
    try:
        delays.append(float(value))
    except (ValueError, TypeError):
        try:
            delays.append(parsedate_to_datetime(value).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            pass
    if headers.get('x-ratelimit-remaining') == '0':
        try:
            delays.append(float(headers.get('x-ratelimit-reset', '')) - time.time() + 1)
        except (ValueError, TypeError):
            pass
    return min(MAX_SERVER_WAIT_SECONDS, max(d for d in delays if d == d))


def _file_kind(error):
    """What the system answered about a file of the update on this computer: 'disk', 'in-use', 'denied', 'threat' (security
    software), or 'write' for any other answer; None when the error is not about a file. A network error is an OSError too."""
    if not isinstance(error, OSError) or isinstance(error, (urllib.error.URLError, ConnectionError, TimeoutError,
                                                            socket.gaierror, ssl.SSLError)):
        return None
    winerror = getattr(error, 'winerror', None)
    if type(winerror) is int and winerror >= 10000:     # Winsock's own numbers
        return None
    if disk_space.ran_out(error):
        return 'disk'
    if winerror == 225:
        return 'threat'
    if winerror in (32, 33) or error.errno in (errno.EBUSY, getattr(errno, 'ETXTBSY', errno.EBUSY)):
        return 'in-use'
    if winerror in (5, 19) or winerror is None and error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        return 'denied' if winerror or error.filename is not None else None      # a connection a firewall refuses names no file
    from .failure_details import disk_code
    return 'write' if error.filename is not None or disk_code(error) else None


def failure_kind(error):
    if isinstance(error, UpdateUnavailable):
        return error.kind
    if isinstance(error, network.CurlUnavailable):
        return 'tool'
    if isinstance(error, network.DownloadError):
        return 'invalid' if getattr(error, 'integrity', False) else 'tool' if getattr(error, 'no_curl', False) else 'connection'
    kind = _file_kind(error)
    if kind:
        return kind
    if isinstance(error, urllib.error.HTTPError):
        headers = {str(k).lower(): v for k, v in (error.headers or {}).items()}
        if error.code == 429 or (error.code == 403 and
                (headers.get('x-ratelimit-remaining') == '0' or headers.get('retry-after'))):
            return 'rate_limited'
        if error.code == 404:
            return 'missing'
        if error.code in (401, 403):
            return 'blocked'
    if isinstance(error, OSError):
        return 'connection'
    # Bad JSON, a manifest that does not validate or a checksum mismatch say the files are wrong; anything
    # else is a fault in FreeVideo itself, not in what was downloaded.
    return 'invalid' if isinstance(error, ValueError) else 'unexpected'


# The reasons mac_app_update's swap script records, as a cause and the next step.
MAC_INSTALL_FAILURES = {
    'old app did not exit': ('The previous FreeVideo did not close within 10 minutes. Quit FreeVideo completely, then update again.',
                             '旧版 FreeVideo 在 10 分钟内未退出。请完全退出 FreeVideo 后再更新。'),
    'could not set the old app aside': ('macOS did not allow the app in its folder to be replaced. Move FreeVideo to the Applications folder, or download the new version from the release page.',
                                        'macOS 不允许替换所在文件夹里的应用。请把 FreeVideo 移到“应用程序”文件夹，或去发布页下载新版本。'),
    'the new app did not open': ('The new version did not start on this Mac, so the previous version was put back. Download the new version from the release page; if it does not start either, use "Report a problem".',
                                 '新版本在这台 Mac 上未能启动，已换回原来的版本。请去发布页下载新版本；如果仍然无法启动，请点击“提交问题”。'),
}
MAC_INSTALL_FAILURES['could not put the new app in place'] = MAC_INSTALL_FAILURES['could not set the old app aside']
MAC_INSTALL_FAILURES['the new app did not stay open'] = MAC_INSTALL_FAILURES['the new app did not open']


def mac_install_failure(reason, zh=False):
    """Cause and next step for a recorded swap failure, or '' when the reason is not one of ours."""
    return MAC_INSTALL_FAILURES.get(reason, ('', ''))[bool(zh)]


# Ends whose sentence gives no cause: the error's name goes with it.
UNEXPLAINED = ('write', 'unexpected')


def error_sentences(row):
    """What the interface says about a failed update: [(English, Chinese, values)], one for each part that is translated
    by itself (a language file holds the parts, not every way they are put together). None for an error that brings
    its own words. Product copy stays separate from raw exceptions, URLs and credentials."""
    from .failure_details import PERMISSION_ACTION_OTHER, PLAIN_CAUSES, UPDATE_START_BLOCKED
    messages = {
        'denied': PLAIN_CAUSES['denied'][0],
        'rate_limited': ('The update service is busy.', '更新服务繁忙。'),
        'missing': ('The files for the new version are still being published.', '新版本的文件还在发布中。'),
        'blocked': ('The update service could not be reached.', '无法访问更新服务。'),
        'connection': ('Could not connect to the download server.', '无法连接下载服务器。'),
        'tool': ('The download tool is unavailable.', '下载工具不可用。'),
        'invalid': ('The downloaded update files are incomplete or damaged.', '下载的更新文件不完整或已损坏。'),
        'disk': ('There is not enough disk space to download the update.', '磁盘空间不足，无法下载更新。'),
        'in-use': PLAIN_CAUSES['in-use'][0],
        'threat': UPDATE_START_BLOCKED['threat'],
        'write': ('The update could not be saved. Try again.', '更新文件无法保存，请重试。'),
        'withdrawn': ('This version is no longer offered, so it was not installed. You can keep using the current version.',
                      '这个版本已不再提供，因此没有安装。当前版本可以照常使用。'),
        'unexpected': ('The update stopped because of an error in FreeVideo. If it happens again, use "Report a problem".',
                       '更新因 FreeVideo 自身的错误而中断。如果再次出现，请点击“提交问题”。'),
    }
    message = messages.get(row.get('error_code'))
    if message is None:
        return None
    parts = [(*message, None)]
    if row.get('error_code') == 'denied':       # what to do, not that it is tried again: nobody else can allow it
        parts.append((*PERMISSION_ACTION_OTHER, None))
    elif row.get('retry_at'):
        parts.append(('FreeVideo will try again later. You can keep using the current version.',
                      '稍后会自动重试，当前版本可以照常使用。', None))
    # The buttons beside the reason already offer retrying and the release page; only a full disk needs a step first.
    elif row.get('error_code') == 'disk':
        need = int(row.get('need_bytes') or 0)
        if need > 0:
            from .launcher_copy import size_text
            amount = size_text(need + 2**20 - 1 - (need + 2**20 - 1) % 2**20)  # rounded up to whole MiB
            parts.append(('About {size} more is needed. Free up that much, then retry; the download continues where it stopped.',
                          '还需要释放约 {size}，腾出后点击“重试更新”，下载会从中断处继续。', dict(size=amount)))
        else:
            parts.append(('Free up disk space, then try again.', '请清理磁盘空间后重试。', None))
    return parts


def error_text(row, zh=False, say=None):
    """error_sentences as one text. `say(English, Chinese, values)` gives a part in another language than the code's two;
    zh then says whether that language puts no space between sentences."""
    from .i18n import fill
    parts = error_sentences(row)
    if parts is None:
        return row.get('error', '')  # Other frontend errors retain their own copy.
    say = say or (lambda en, cn, values: fill(cn if zh else en, values) if values else cn if zh else en)
    return ('' if zh else ' ').join(say(*part) for part in parts)


# One line per failed update source, kept beside the update cache and added to
# a diagnostic report. The interface keeps showing error_text() only.
SOURCE_LOG = 'update-sources.log'
SOURCE_LOG_LINES = 200
_source_log_lock = threading.Lock()


def _timed_out(error):
    return isinstance(error, (TimeoutError, socket.timeout))


def source_failure(error):
    """(kind, HTTP status or None, short redacted message) for one source."""
    # Classify the text only: an HTTPError proxies attribute reads to its
    # response body, which may be missing or already closed.
    text = str(error)
    status = None
    if isinstance(error, UpdateUnavailable):
        kind = error.kind
    elif isinstance(error, urllib.error.HTTPError):
        kind, status = 'http', error.code
    elif isinstance(error, urllib.error.URLError) and not isinstance(error.reason, str):
        reason = error.reason
        if isinstance(reason, socket.gaierror):
            kind = 'dns'
        elif isinstance(reason, ssl.SSLError):
            kind = 'tls'
        elif _timed_out(reason):
            kind = 'connect-timeout'
        else:
            kind = network.failure_reason(str(reason))[0]
    elif isinstance(error, ssl.SSLError):
        kind = 'tls'
    elif _timed_out(error):
        # Our own budgets say "deadline"/"time limit"; anything else stalled mid-response.
        kind = 'timeout' if re.search(r'deadline|time limit', text, re.I) else 'read-timeout'
    elif isinstance(error, (ValueError, TypeError, AttributeError)):
        kind = 'invalid'
    else:
        kind = network.failure_reason(text)[0]
    detail = network.failure_reason(text)[1] if not isinstance(error, UpdateUnavailable) else ''
    message = type(error).__name__ + (': ' + detail if detail else '')
    return kind, status, message[:160]


def failure_row(name, error, seconds):
    kind, status, message = source_failure(error)
    row = dict(source=name, error_class=kind, message=message, elapsed_seconds=round(max(0., seconds), 1))
    if status:
        row['code'] = status
    return row


def log_source_failures(root, operation, rows):
    """Append report-safe lines; a log that cannot be written never blocks an update."""
    lines = []
    stamp = time.strftime('%Y-%m-%d %H:%M:%S %z')
    for row in rows or ():
        head = str(row.get('source') or 'unknown')
        if row.get('route'):
            head += '/' + str(row['route'])
        if row.get('host'):
            head += ' (%s)' % row['host']
        parts = [str(row.get('error_class') or 'other')]
        if row.get('code'):
            parts.append(str(row['code']))
        parts.append('%.1f s' % float(row.get('elapsed_seconds') or 0))
        message = re.sub(r'\S*<REDACTED>\S*', '<REDACTED>', network._redact(row.get('message') or ''))
        message = ' '.join(message.split())[:160]
        line = '%s %s %s: %s' % (stamp, operation, head, ', '.join(parts)) + (': ' + message if message else '')
        lines.append(line)
        log.info('Update source %s: %s', 'finished' if row.get('error_class') == 'ok' else 'failed', line[len(stamp) + 1:])
    if not lines or root is None:
        return
    try:
        path = io_path(root) / 'updates' / SOURCE_LOG
        with _source_log_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                old = path.read_text(encoding='utf-8', errors='replace').splitlines()
            except FileNotFoundError:
                old = []
            kept = (old + lines)[-SOURCE_LOG_LINES:]
            path.write_text('\n'.join(kept) + '\n', encoding='utf-8')
    except OSError:
        pass


def asset_url(tag, name):
    return WEB + '/releases/download/' + urllib.parse.quote(tag, safe='') + '/' + name


def _asset_url(candidate):
    return candidate['asset'].get('url') or (asset_url(NIGHTLY_TAG, RELEASE_ASSETS[candidate['channel']][0])
            if build_track(candidate) == 'nightly' else
            RELEASE_PAGE + '/download/' + RELEASE_ASSETS[candidate['channel']][0])


def build_target(value):
    """Legacy identities are Windows x64; never mix host update artifacts."""
    return value.get('target', 'windows-x86_64')


def build_track(value):
    return value.get('track', 'stable')


def manual_install(current, client=None):
    """Whether the user installs the update themselves from the release page."""
    if current.get('packaging') == 'app':
        if client is not None and client.install_failed:
            return True
        from . import mac_app_update
        return not mac_app_update.replaceable()
    return current.get('packaging') == 'onedir'


def release_page(current):
    if build_track(current) == 'nightly':
        return 'https://github.com/' + REPOSITORY + '/releases/tag/' + NIGHTLY_TAG
    return RELEASE_PAGE


def build_identity(value):
    if (not isinstance(value, dict) or value.get('repository') != REPOSITORY
            or value.get('channel') not in CHANNELS or value.get('schema') != 1
            or not re.fullmatch(r'[0-9a-f]{40,64}', str(value.get('revision', '')))
            or type(value.get('built_at')) is not int or value['built_at'] <= 0
            or not isinstance(value.get('version'), str) or len(value['version']) > 64):
        raise ValueError('Invalid launcher build identity')
    if value['channel'] == MAC_CHANNEL:
        if value.get('target') != 'macos-arm64' or value.get('packaging') != 'app':
            raise ValueError('Invalid Mac launcher build identity')
    elif value['channel'] == LINUX_CHANNEL:
        if value.get('target') != 'linux-x86_64' or value.get('packaging') != 'appimage':
            raise ValueError('Invalid Linux launcher build identity')
    elif value['channel'] == WINDOWS_ARM64_CHANNEL:
        if build_target(value) != 'windows-arm64':
            raise ValueError('Invalid Windows ARM64 launcher build identity')
    elif build_target(value) != 'windows-x86_64':
        raise ValueError('Launcher update channel does not match its target')
    if build_track(value) not in TRACKS:
        raise ValueError('Unknown launcher release track')
    result = {k: value[k] for k in ('schema', 'repository', 'channel', 'revision', 'built_at', 'version')}
    if build_track(value) != 'stable':
        result['track'] = build_track(value)
    if value.get('packaging') == 'onedir':
        result['packaging'] = 'onedir'
    if value['channel'] == MAC_CHANNEL:
        result.update(target='macos-arm64', packaging='app')
    if value['channel'] == LINUX_CHANNEL:
        result.update(target='linux-x86_64', packaging='appimage')
    if value['channel'] == WINDOWS_ARM64_CHANNEL:
        result['target'] = 'windows-arm64'
    from .release_notes import optional_fields
    result.update(optional_fields(value))
    return result


def current_build():
    if not getattr(sys, 'frozen', False):
        return None
    try:
        import freevideo_source_bootstrap
        if freevideo_source_bootstrap.ACTIVE:
            return build_identity(freevideo_source_bootstrap.ACTIVE['manifest']['build'])
        return build_identity(json.loads((io_path(sys._MEIPASS) / 'launcher-build.json').read_text(encoding='utf-8')))
    except (OSError, ValueError, TypeError):
        return None


def manifest(value):
    result = build_identity(value)
    asset = value.get('asset', {})
    if (not isinstance(asset, dict) or type(asset.get('id')) is not int or asset['id'] <= 0
            or type(asset.get('bytes')) is not int or not 2 <= asset['bytes'] <= (MAX_DMG_BYTES if result['channel'] == MAC_CHANNEL else MAX_EXE_BYTES)
            or not re.fullmatch(r'[0-9a-f]{64}', str(asset.get('sha256', '')))):
        raise ValueError('Invalid launcher update asset')
    result['asset'] = {k: asset[k] for k in ('id', 'bytes', 'sha256')}
    if download_address(asset.get('url'), result):
        result['asset']['url'] = asset['url']
    return result


def download_address(url, build):
    """Whether url is this platform's package on a tag of its own track.

    The address is optional. One this build does not recognise is left out
    rather than failing the update: size and SHA-256 still bind the package."""
    prefix = WEB + '/releases/download/'
    if not isinstance(url, str) or not url.startswith(prefix):
        return False
    parts = url[len(prefix):].split('/')
    tags = (NIGHTLY_TAG,) if build_track(build) == 'nightly' else (build['channel'],)
    return (len(parts) == 2 and parts[1] == RELEASE_ASSETS[build['channel']][0]
            and (parts[0] in tags or (build_track(build) == 'stable'
                                      and re.fullmatch(r'v\d+\.\d+\.\d+', parts[0]) is not None)))


def newer(candidate, current):
    from .release_notes import older
    return (build_target(candidate) == build_target(current)
            and candidate.get('channel', CHANNEL) == current.get('channel', CHANNEL)
            and build_track(candidate) == build_track(current)
            and not older({'product_version': candidate.get('product_version')},
                          {'product_version': current.get('product_version')})
            and candidate['revision'] != current['revision'] and candidate['built_at'] > current['built_at'])


def _trusted_url(url):
    if any(ord(character) <= 32 for character in url):
        raise ValueError('Invalid update URL')
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme != 'https' or parsed.username is not None or parsed.password is not None or parsed.port not in (None, 443)
            or not (parsed.hostname in ('api.github.com', 'github.com', 'release-assets.githubusercontent.com',
                                        'objects.githubusercontent.com', 'github-releases.githubusercontent.com',
                                        'modelscope.cn', 'www.modelscope.cn')
                    or MIRROR_CDN.fullmatch(parsed.hostname or ''))):
        raise ValueError('Update redirect is not an approved HTTPS download')


def _github_url(url):
    _trusted_url(url)
    if urllib.parse.urlsplit(url).hostname not in (
            'api.github.com', 'github.com', 'release-assets.githubusercontent.com',
            'objects.githubusercontent.com', 'github-releases.githubusercontent.com'):
        raise ValueError('Source trust requires GitHub HTTPS')


class UpdateRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, *, github_only=False):
        super().__init__()
        self.github_only = github_only

    def redirect_request(self, request, fp, code, msg, headers, newurl):
        (_github_url if self.github_only else _trusted_url)(newurl)
        if time.monotonic() >= getattr(_metadata_budget, 'deadline', float('inf')):
            raise TimeoutError('Update metadata deadline exceeded')
        redirected = super().redirect_request(request, fp, code, msg, headers, newurl)
        if urllib.parse.urlsplit(newurl).hostname != 'api.github.com':
            redirected.remove_header('Authorization')
        return redirected


def connection():
    """The connection chosen for downloads ('auto', 'proxy', 'direct') in this installation. The launcher's session puts its
    own here: its installation is the one chosen in the window."""
    from .paths import data_root
    return connection_of(data_root)


def settings_file():
    """Where the speed limit for all downloads is kept, or None; the launcher's session puts its own here as well."""
    from .paths import data_root
    return settings_file_of(data_root)


def settings_file_of(folder):
    try:
        return str(folder() / 'download-settings.json')
    except (OSError, ValueError, RuntimeError):
        return None


def connection_of(folder):
    from .download_settings import read
    try:
        return read(folder() / 'download-settings.json')['proxy_mode']
    except (OSError, ValueError, RuntimeError):       # none is chosen yet, or its settings cannot be read now
        return 'auto'


def _ways():
    """Whether each try goes directly: through the proxy first, then without it, unless one of them alone was chosen."""
    return dict(proxy=(False,), direct=(True,)).get(connection(), (False, True))


def _handlers(direct):
    """For build_opener: the address typed in the settings, else the system's proxy as urllib finds it."""
    from . import proxy
    return [urllib.request.ProxyHandler({})] if direct else proxy.handlers() or [urllib.request.ProxyHandler(None)]


def open_download(url, token='', *, binary=False, github_only=False):
    # One inherited route, then one direct route. Do not mutate shell, Git or
    # registry proxies. Package bodies use network.download instead.
    global _api_retry_at
    is_api = url.startswith(API + '/')
    if not is_api and not (url.startswith(WEB + '/releases/download/')
                          or url.startswith(RELEASE_PAGE + '/download/')
                          or url.startswith(MIRROR_BASE + '/')):
        raise ValueError('Unexpected update download address')
    (_github_url if github_only else _trusted_url)(url)
    if is_api and time.time() < _api_retry_at:
        raise UpdateUnavailable('rate_limited', _api_retry_at - time.time())
    ways = _ways()
    for direct in ways:
        opener = urllib.request.build_opener(*_handlers(direct), UpdateRedirect(github_only=github_only))
        headers = {'User-Agent': 'FreeVideo-launcher', 'Accept': 'application/octet-stream' if binary else 'application/vnd.github+json'}
        if token and is_api:
            headers['Authorization'] = 'Bearer ' + token
        try:
            remaining = getattr(_metadata_budget, 'deadline', time.monotonic()+5) - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('Update metadata deadline exceeded')
            return opener.open(urllib.request.Request(url, headers=headers), timeout=min(5, remaining))
        except urllib.error.HTTPError as error:
            if failure_kind(error) == 'rate_limited':
                if is_api:
                    _api_retry_at = time.time() + max(RETRY_SECONDS, retry_after(error))
                raise
            if direct is ways[-1] or error.code in (401, 404):
                raise  # Repeating a missing asset does not help; a blocked proxy may.
        except (OSError, urllib.error.URLError):
            if direct is ways[-1]:
                raise


def _bytes(response, limit, cancel=None, seconds=15):
    deadline = min(time.monotonic() + seconds, getattr(_metadata_budget, 'deadline', float('inf')))
    done = 0
    read = getattr(response, 'read1', response.read)
    while True:
        if cancel is not None and cancel.is_set():
            raise InterruptedError('Update download stopped; existing installation is unchanged')
        if time.monotonic() > deadline:
            raise TimeoutError('Update transfer exceeded its time limit; retry when the connection is available')
        part = read(min(256*1024, limit-done+1))
        if not part:
            return
        done += len(part)
        if done > limit:
            raise ValueError('Update response exceeds the expected size')
        yield part


def _json(url, token, *, binary=False, limit=2**20):
    with open_download(url, token, binary=binary) as response:
        return json.loads(b''.join(_bytes(response, limit)))


def _release(token, channel, track):
    """The release holding this platform's update, and its metadata asset name."""
    executable, metadata = RELEASE_ASSETS[channel]
    if track == 'nightly':
        release = _json(API + '/releases/tags/' + NIGHTLY_TAG, token)
        if not isinstance(release, dict) or release.get('draft') or release.get('tag_name') != NIGHTLY_TAG:
            raise UpdateUnavailable('missing')
        return release, executable, metadata
    try:
        release = _json(API + '/releases/latest', token)
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        release = None
    names = {a.get('name') for a in (release or {}).get('assets', []) if isinstance(a, dict)}
    if isinstance(release, dict) and not release.get('draft') and not release.get('prerelease') and metadata in names:
        return release, executable, metadata
    if channel in NO_LEGACY_CHANNELS:
        raise UpdateUnavailable('missing')
    # Until the first combined release, updates come from the platform tag.
    release = _json(API + '/releases/tags/' + channel, token)
    if not isinstance(release, dict) or release.get('draft') or release.get('tag_name') != channel:
        raise UpdateUnavailable('missing')
    return release, executable, 'update.json'


def _api_latest_release(token, channel, track):
    """Compatibility fallback for releases without directly readable metadata."""
    release, executable_name, metadata_name = _release(token, channel, track)
    assets = {a.get('name'): a for a in release.get('assets', []) if isinstance(a, dict)}
    metadata, executable = assets.get(metadata_name, {}), assets.get(executable_name, {})
    if type(metadata.get('id')) is not int:
        raise UpdateUnavailable('missing')
    candidate = manifest(_json(API + '/releases/assets/' + str(metadata['id']), token, binary=True, limit=MAX_MANIFEST_BYTES))
    _selection(candidate, channel, track)
    if candidate['asset']['id'] != executable.get('id') or candidate['asset']['bytes'] != executable.get('size'):
        raise UpdateUnavailable('missing')
    candidate['asset'].setdefault('url', asset_url(release['tag_name'], executable_name))
    return manifest(candidate)


def _fallback(primary, call):
    """The API route after the direct one failed. The direct route needs no
    quota, so a limited API does not decide when it is tried again."""
    try:
        return call()
    except OSError as error:
        if failure_kind(error) == 'rate_limited':
            raise primary
        raise


def _selection(candidate, channel, track):
    if candidate['channel'] != channel:
        raise ValueError('Update metadata belongs to a different platform')
    if build_track(candidate) != track:
        raise ValueError('Update metadata belongs to a different release track')


def _github_release(token='', *, channel=CHANNEL, track='stable'):
    """Read and validate the published build without downloading an executable."""
    if channel not in CHANNELS:
        raise ValueError('Unknown launcher update channel')
    if track not in TRACKS:
        raise ValueError('Unknown launcher release track')
    metadata = RELEASE_ASSETS[channel][1]
    url = (asset_url(NIGHTLY_TAG, metadata) if track == 'nightly' else
           RELEASE_PAGE + '/download/' + metadata)
    try:
        candidate = manifest(_json(url, '', binary=True, limit=MAX_MANIFEST_BYTES))
    except urllib.error.HTTPError as error:
        if error.code == 404 and track == 'stable' and channel not in NO_LEGACY_CHANNELS:
            try:
                candidate = manifest(_json(asset_url(channel, 'update.json'), '', binary=True, limit=MAX_MANIFEST_BYTES))
            except OSError as legacy:
                return _fallback(legacy, lambda: _api_latest_release(token, channel, track))
            _selection(candidate, channel, track)
            # Older manifests have no URL; keep their package on the same tag.
            candidate['asset'].setdefault('url', asset_url(channel, RELEASE_ASSETS[channel][0]))
            return candidate
        return _fallback(error, lambda: _api_latest_release(token, channel, track))
    except OSError as error:
        return _fallback(error, lambda: _api_latest_release(token, channel, track))
    _selection(candidate, channel, track)
    return candidate


def manifest_signature_ok(data, signature):
    """Whether `signature` (hex) is the release key's signature over the manifest bytes."""
    try:
        return (keys.ED25519_RELEASE_KEY_ENABLED and
                keys.ED25519_PUBLIC_KEY != keys.PLACEHOLDER_PUBLIC_KEY and
                ed25519.verify(keys.ED25519_PUBLIC_KEY, MANIFEST_DOMAIN + data,
                               bytes.fromhex(signature.decode('ascii').strip())))
    except (TypeError, ValueError, UnicodeDecodeError):
        return False


def _mirror_bytes(url, limit):
    with open_download(url, '', binary=True) as response:
        return b''.join(_bytes(response, limit))


def _mirror_release(channel, track):
    if channel not in MIRROR_CHANNELS:
        raise ValueError('No mirror for this platform')
    name = RELEASE_ASSETS[channel][1]
    data = _mirror_bytes(mirror_url('channels/stable/' + name), MAX_MANIFEST_BYTES)
    # A mirror is not the publisher: its manifest counts only with the release
    # signature, otherwise this source is skipped and GitHub still decides.
    if not manifest_signature_ok(data, _mirror_bytes(mirror_url('channels/stable/' + name + '.sig'), 256)):
        raise ValueError('Mirror manifest signature is not valid')
    candidate = manifest(json.loads(data))
    _selection(candidate, channel, track)
    if not candidate.get('product_version'):
        raise ValueError('Mirror updates require a product version')
    return candidate


def _same_build(one, other):
    return one['revision'] == other['revision'] and one['built_at'] == other['built_at']


def _choose_release(found, order):
    github, mirror = found.get('github'), found.get('mirror')
    conflict = (github is not None and mirror is not None
                and github.get('product_version') == mirror.get('product_version')
                and github['asset']['sha256'] != mirror['asset']['sha256'])
    if conflict:
        selected = github
    else:
        selected = next(found[name] for name in order if name in found)
        for candidate in found.values():
            if newer(candidate, selected):
                selected = candidate
    # Local provenance, never read from remote JSON. Persist it with the reminder
    # so a mirror-only check still requires the same verification after restart.
    result = dict(selected)
    if mirror is None:
        return result
    result['_update_sources'] = dict(github='github' in found, mirror='mirror' in found,
                                   mirror_allowed=not conflict,
                                   offered=[name for name in ('github', 'mirror') if name in found and _same_build(found[name], selected)])
    return result


def latest_release(token='', *, channel=CHANNEL, track='stable', language=None, on_candidate=None,
                   on_failure=None):
    """Race bounded metadata requests; reconcile both before explicit download.

    A first valid result can immediately display a reminder. The background
    check settles the other small request before allowing activation/download,
    so neither a stale mirror nor a digest conflict can win on latency alone.
    """
    if channel not in CHANNELS or track not in TRACKS:
        raise ValueError('Unknown launcher update channel or track')
    def failed(name, error, seconds):
        if on_failure is not None:
            try:
                on_failure(name, error, seconds)
            except Exception:  # Logging a failure never changes the result.
                log.debug('Update failure callback failed', exc_info=True)
    if track != 'stable':
        started = time.monotonic()
        try:
            return _github_release(token, channel=channel, track=track)
        except (OSError, ValueError, TypeError, AttributeError) as error:
            failed('github', error, time.monotonic() - started)
            raise
    order = [name for name in source_order(language) if name == 'github' or channel in MIRROR_CHANNELS]
    calls = dict(github=lambda: _github_release(token, channel=channel, track=track),
                 mirror=lambda: _mirror_release(channel, track))
    elapsed = {}
    def fetch(name):
        started = time.monotonic()
        _metadata_budget.deadline = started + MANIFEST_CHECK_SECONDS
        try:
            return calls[name]()
        finally:
            del _metadata_budget.deadline
            elapsed[name] = time.monotonic() - started
    found, failures = {}, {}
    # Every request has its own deadline, but a name lookup that hangs is not bounded by socket timeouts: the check
    # returns when the whole budget is spent and leaves such a request behind instead of waiting for it.
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='launcher-manifest')
    try:
        pending = {pool.submit(fetch, name): name for name in order}
        try:
            for future in as_completed(pending, timeout=MANIFEST_CHECK_SECONDS + CHECK_GRACE_SECONDS):
                name = pending[future]
                try:
                    found[name] = future.result()
                except (OSError, ValueError, TypeError, AttributeError) as error:
                    failures[name] = error
                    failed(name, error, elapsed.get(name, 0.))
                if found and on_candidate:
                    on_candidate(_choose_release(found, order))
        except FuturesTimeout:
            for future, name in pending.items():
                if not future.done():
                    error = TimeoutError('Update check exceeded its time limit')
                    failures[name] = error
                    failed(name, error, MANIFEST_CHECK_SECONDS + CHECK_GRACE_SECONDS)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if not found:
        raise failures.get('github') or next(iter(failures.values()))
    return _choose_release(found, order)


def _offered_by(candidate):
    """The sources that offered this version when it was seen. Without a mirror's answer it was GitHub; a record from
    before `offered` was kept names the sources that answered."""
    row = candidate.get('_update_sources')
    if not isinstance(row, dict):
        return ('github',)
    offered = row.get('offered')
    return tuple(name for name in ('github', 'mirror') if (name in offered if isinstance(offered, list) else row.get(name)))


def ask_again(row):
    """Whether a downloaded update (`UpdateClient.state`) waited so long for its restart that it may have been taken back."""
    return time.time() - (row.get('offered_at') or time.time()) > STILL_OFFERED_AGAIN_SECONDS


def approved(root):
    """The version the icon opens, when it came with an update; None for a way back, for none and for a damaged record."""
    try:
        receipt = json.loads((io_path(root) / 'updates' / 'active.json').read_text(encoding='utf-8'))
        if receipt.get('approved') is not True or receipt.get('rollback') is True:
            return None
        return manifest(receipt.get('candidate'))
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def overtaken(client, row):
    """The newer version another launcher of this installation has started since `client`'s opened, or None.

    Two can be open when one is stuck (modern_launcher.own_name). The stuck one still holds what it offered before;
    starting that would point the icon back at the older version. Each version is named once: one that was taken back
    since does not keep this launcher from the one offered now. A version the person picked (Versions) is left alone."""
    if 'offered_at' not in row:
        return None
    there = approved(client.root)
    if there is None or there['revision'] == client.approved_before or not newer(there, row['candidate']):
        return None
    client.approved_before = there['revision']
    return there


def withdrawn(candidate, token='', *, seconds=STILL_OFFERED_SECONDS):
    """Whether the version seen earlier has been taken back: a source that offered it now offers an older one, and no
    source that answers offers it or a newer one. No answer in `seconds` (no network, a busy service, a file that is
    missing or damaged) is not a withdrawal: a downloaded and verified update is installed as before. None where nobody answered."""
    channel, track = candidate.get('channel', CHANNEL), build_track(candidate)
    if track != 'stable':
        return False
    calls = dict(github=lambda: _github_release(token, channel=channel, track=track))
    if channel in MIRROR_CHANNELS:
        calls['mirror'] = lambda: _mirror_release(channel, track)
    def ask(name):
        _metadata_budget.deadline = time.monotonic() + seconds
        try:
            return calls[name]()
        finally:
            del _metadata_budget.deadline
    answers = {}
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='launcher-offered')
    try:
        pending = {pool.submit(ask, name): name for name in calls}
        try:
            for future in as_completed(pending, timeout=seconds + .5):
                try:
                    answers[pending[future]] = future.result()
                except (OSError, ValueError, TypeError, AttributeError):
                    pass
        except FuturesTimeout:
            pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if not answers:
        return None
    if any(_same_build(answer, candidate) or not newer(candidate, answer) for answer in answers.values()):
        return False
    return any(name in answers for name in _offered_by(candidate))


def check(current, token='', *, language=None, on_candidate=None, on_failure=None):
    current = build_identity(current)
    options = {}
    if language is not None:
        options['language'] = language
    if on_candidate is not None:
        options['on_candidate'] = on_candidate
    if on_failure is not None:
        options['on_failure'] = on_failure
    candidate = latest_release(token, channel=current['channel'], track=build_track(current), **options)
    return candidate if newer(candidate, current) else None


@plain_errors
def checksum(path):
    digest = hashlib.sha256()
    with io_path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(256*1024), b''):
            digest.update(block)
    return digest.hexdigest()


def verified(path, asset):
    try:
        path = io_path(path)
        return (path.is_file() and not path.is_symlink() and path.stat().st_size == asset['bytes']
                and checksum(path) == asset['sha256'])
    except OSError:
        return False


@plain_errors
def executable_path(root, candidate):
    filename = RELEASE_ASSETS[candidate['channel']][0]
    return Path(plain(resolved(root))) / 'updates' / candidate['asset']['sha256'] / filename


def authenticode(path):
    """Use Windows PowerShell 5.1's WinTrust-backed check, with a literal path.

    Only an exit code leaves PowerShell; certificate/path/provider diagnostics
    and user data are never logged. The script contains no interpolated path.
    """
    from .windows_ux import external_python, hidden_console
    system = Path(os.environ.get('SystemRoot', r'C:\Windows'))
    executable = system / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    script = ("$ErrorActionPreference='Stop'; try {"
              "$s=Get-AuthenticodeSignature -LiteralPath $env:FREEVIDEO_SIGNATURE_PATH;"
              "if ($s.Status -eq 'UnknownError') {exit 2};"
              "if ($s.Status -eq 'Valid' -and $s.SignerCertificate -and "
              "$s.SignerCertificate.Subject -cmatch '(^|,\\s*)CN=FlashML LLC(,|$)' -and "
              "$s.SignerCertificate.GetNameInfo([System.Security.Cryptography.X509Certificates.X509NameType]::SimpleName,$false) -ceq 'FlashML LLC') "
              "{exit 0}; exit 1} catch {exit 2}")
    # A launcher started from PowerShell 7 inherits its PSModulePath, and Windows PowerShell 5.1 then loads 7's modules
    # and fails at once: it gets only its own module folder, as when started from Explorer.
    env = {k: v for k, v in os.environ.items() if k.upper() not in ('PSMODULEPATH', 'PSMODULEANALYSISCACHEPATH')}
    env.update(FREEVIDEO_SIGNATURE_PATH=str(io_path(resolved(path))),
               PSModulePath=str(system / 'System32/WindowsPowerShell/v1.0/Modules'))
    try:
        with external_python():
            result = execution_paths.run([str(executable), '-NoLogo', '-NoProfile', '-NonInteractive',
                                          '-Command', script], env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, **hidden_console())
        return {0: True, 1: False}.get(result.returncode)  # None: the check itself could not be completed
    except (OSError, subprocess.SubprocessError):
        return None


def _signature_verifier(candidate, provenance, root=None):
    """For a launcher from the mirror only: its Authenticode publisher, checked after its sha256 matched the signed
    manifest. A file Windows finds not signed by FlashML is refused (the next source is tried). When the check cannot be
    made (no network for the revocation list, PowerShell timed out or failed: authenticode() is None), the file is
    taken: its sha256 is the one the release key signed in the mirror manifest, so it is the released file."""
    if not windows() or build_target(candidate) != 'windows-x86_64' or provenance.get('github', True):
        return None
    def verify(path):
        began = time.monotonic()
        valid = authenticode(path)
        if valid is None:
            log.warning('Launcher Authenticode could not be checked; the file matches the signed manifest')
            log_source_failures(root, 'download', [dict(source='mirror', route='publisher', error_class='not-checked',
                                                        message='taken: sha256 matches the signed manifest',
                                                        elapsed_seconds=time.monotonic() - began)])
            return True
        # This launcher's own signature only matters for a file found not signed by FlashML (one check, not two, after
        # the download in the usual case): an unsigned build of our own takes it, anything else refuses it. A check
        # that could not run is treated as signed: fail closed, switch source.
        current = None if valid else authenticode(sys.executable)
        enforced = current is not False
        (log.info if valid else log.warning)('Launcher Authenticode: current=%s enforced=%s valid=%s',
                                             current, enforced, valid)
        if not valid and enforced:
            log_source_failures(root, 'download', [dict(source='mirror', route='publisher', error_class='refused',
                                                        message='not signed by FlashML LLC; the next source is tried',
                                                        elapsed_seconds=time.monotonic() - began)])
        return valid or not enforced
    return verify


def download_sources(candidate, language=None):
    sources = {'github': _asset_url(candidate)}
    provenance = candidate.get('_update_sources', {})
    if (build_track(candidate) == 'stable' and candidate.get('product_version')
            and candidate.get('channel') in MIRROR_CHANNELS and provenance.get('mirror_allowed', True)):
        sources['mirror'] = mirror_url('releases/v' + candidate['product_version'] + '/' +
                                       RELEASE_ASSETS[candidate['channel']][0])
    return [(name, sources[name]) for name in source_order(language) if name in sources]


# Before an update download, each source's first bytes are timed for this long and the fastest goes first, as for
# models (network.plan); a source that cannot be timed keeps the order of source_order().
PROBE_SECONDS = 3
# Below this size the timing would take about as long as the download (a source update is a few MB): no probe.
PROBE_MIN_BYTES = 20 * 2**20


def resolved_url(url, *, timeout=5, direct=False):
    """Where `url` leads, following only redirects the update policy approves (_trusted_url), so a speed sample of
    the answer never contacts an unchecked address. `direct` asks without the system proxy, as the direct route
    downloads."""
    _trusted_url(url)
    opener = urllib.request.build_opener(*_handlers(direct), UpdateRedirect())
    request = urllib.request.Request(url, headers={'User-Agent': 'FreeVideo-launcher', 'Range': 'bytes=0-0'})
    with opener.open(request, timeout=timeout) as response:
        final = response.geturl()
    _trusted_url(final)
    return final


def _probe(url, env=None, direct=False):
    try:
        _, result = network.speed_sample(resolved_url(url, direct=direct), timeout=5, duration=PROBE_SECONDS,
                                         follow=False, env=env)
        if result.get('speed_measured'):
            return result.get('bytes_per_second')
        # Too short a sample for a model's speed figure, still enough to tell which source answers faster.
        seconds, measured = result.get('transfer_seconds') or 0, result.get('measured_bytes') or 0
        return measured / seconds if seconds > 0 and measured > 0 else None
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, urllib.error.URLError):
        return None


def route_rates(candidates, settings):
    """{(source, route): bytes per second} from a short timed sample of every source on every route it may take (over
    the system proxy and directly), for network.download to start on the fastest pair; {} when there is nothing to
    choose or timing is off. A pair that cannot be timed is left out."""
    if os.environ.get('FREEVIDEO_UPDATE_PROBE') == 'off':
        return {}
    pairs = [(name, url, route) for name, url in candidates
             for route in network.route_order(settings, 'launcher-update', name)]
    if len(pairs) < 2:
        return {}
    def sample(row):
        name, url, route = row
        return _probe(url, network.route_environment(settings, 'launcher-update', name, None, route),
                      direct=route == 'direct')
    with ThreadPoolExecutor(max_workers=len(pairs), thread_name_prefix='update-probe') as pool:
        rates = list(pool.map(sample, pairs))
    return {(name, route): rate for (name, _, route), rate in zip(pairs, rates) if rate}


def fastest_first(candidates, rates=None):
    """`candidates` [(name, url)] in language order, the source with the fastest timed route first (route_rates);
    the ones that could not be timed after, in their order."""
    if rates is None:
        rates = route_rates(candidates, {})
    best = {name: max((rate for (source, _), rate in rates.items() if source == name), default=None)
            for name, _ in candidates}
    ranked = sorted(range(len(candidates)), key=lambda i: (best[candidates[i][0]] is None,
                                                           -(best[candidates[i][0]] or 0), i))
    return [candidates[i] for i in ranked]


def fetch(candidates, target, sha256, size, report, root, operation, *, cancelled, verify=None, fallbacks=None):
    """Download one update file the way model files are downloaded: fastest source first, every source over the
    system proxy and directly, a slow or stalled source left for a faster one with the bytes kept, and the source
    that finished noted in the update log (log_source_failures)."""
    started, attempts, way = time.monotonic(), [], dict(python=False)
    switch = dict(on=False, done=None)

    def on_event(row):
        if row.get('action') == 'curl-unavailable':
            log_source_failures(root, operation, [dict(source='curl', route=each.get('origin'), error_class=each.get('status'),
                                                       code=each.get('windows_exit_code') or each.get('winerror')) for each in row['looked']])
        if row.get('action') == 'attempt':
            way['python'] = row.get('method') == 'python'
            if attempts and (row.get('source'), row.get('route')) != attempts[-1]:
                switch.update(on=True, done=None)      # another source: shown until it delivers bytes
            attempts.append((row.get('source'), row.get('route')))

    def progress(done, total, speed):
        if switch['on']:
            if switch['done'] is None:
                switch['done'] = done
            elif done > switch['done']:
                switch['on'] = False
        report(done, total, speed, switching=switch['on'])
    settings = dict(quiet=True, resource_check=cancelled, event_callback=on_event, resolve_url=resolved_url, proxy_mode=connection(),
                    limits_path=settings_file())
    rates = route_rates(candidates, settings) if size >= PROBE_MIN_BYTES else {}
    if rates:
        settings['route_rates'] = rates   # network.download starts on the fastest source and route
    network.download(fastest_first(candidates, rates), io_path(target), sha256, progress, network=settings,
        size=size, stall_seconds=UPDATE_STALL_SECONDS, slow_seconds=UPDATE_SLOW_SECONDS,
        low_speed_limit=UPDATE_SLOW_BYTES_PER_SECOND, cycles=2, category='launcher-update',
        validate_url=_trusted_url, verify=verify, fallbacks=fallbacks or {})
    source, route = attempts[-1] if attempts else (None, None)
    log_source_failures(root, operation, [dict(source=source, route=route, error_class='ok',
                                               elapsed_seconds=time.monotonic() - started,
                                               message='%d bytes, %d attempt(s)%s' % (size, len(attempts), ', without curl' if way['python'] else ''))])


def download_fallbacks(candidate, token=''):
    if time.time() < _api_retry_at:
        return {}
    headers = ('Accept: application/octet-stream',)
    if token:
        headers += ('Authorization: Bearer ' + token,)
    return {'github': (API + '/releases/assets/' + str(candidate['asset']['id']), headers)}


def _arriving(root):
    """The partial files of updates under way, full packages and source updates, with their sizes."""
    sizes = {}
    for path in (io_path(root) / 'updates').glob('*/*.partial'):
        try:
            sizes[path.parent.name] = path.stat().st_size
        except OSError:
            pass
    return sizes


# How long the file another launcher fetches may stay the same size before this one stops waiting for it.
OTHER_DOWNLOAD_STILL_SECONDS = 120


@contextmanager
def only_download(candidate, root, *, progress=None, cancel=None, poll=.5):
    """One launcher of an installation at a time fetches an update; the other waits, shows a full package's progress, and then
    finds the file.

    Both would write the same .partial file, which then fails its check. The lock is beside the updates folder: a
    version's own folder holds the launcher alone. Where no lock can be made the download goes ahead, as it does when the
    other one stands still (a program that is paused keeps its lock)."""
    from .locking import runtime_lock
    path = io_path(root) / 'update-download.lock'
    total, whole = candidate['asset']['bytes'], candidate['asset']['sha256']
    began = moved = time.monotonic()
    first, seen, lock = None, None, None
    while lock is None:
        try:
            attempt = runtime_lock(path, inherit=False)
            attempt.__enter__()
            lock = attempt
            break
        except BlockingIOError:
            pass
        except OSError:
            break
        if cancel is not None and cancel.is_set():
            raise InterruptedError('Update stopped before activation')
        now, sizes = time.monotonic(), _arriving(root)
        if sizes != seen:
            seen, moved, size = sizes, now, sizes.get(whole)
            if size is not None:
                first = size if first is None else first
                speed = max(size - first, 0) / max(now - began, poll)
                if progress:
                    progress(dict(done=min(size, total), total=total, bytes_per_second=speed,
                                  remaining_seconds=(total - size) / speed if speed > 0 else 0))
        elif now - moved >= OTHER_DOWNLOAD_STILL_SECONDS:
            log.warning('Another launcher holds the update download and its file has not grown for %d seconds; going ahead',
                        now - moved)
            break
        time.sleep(poll)
    try:
        yield
    finally:
        if lock is not None:
            lock.__exit__(None, None, None)


@plain_errors
def download(candidate, root, token='', *, progress=None, cancel=None, language=None):
    provenance = candidate.get('_update_sources', {})
    candidate = dict(manifest(candidate), _update_sources=provenance)
    from .source_update import try_download
    overlay = try_download(candidate, root, token, progress=progress, cancel=cancel, language=language)
    if overlay is not None:
        return overlay
    asset = candidate['asset']
    target = executable_path(root, candidate)
    def cancelled():
        if cancel is not None and cancel.is_set():
            raise InterruptedError('Update stopped before activation')
    cancelled()
    verify_signature = _signature_verifier(candidate, provenance, root)
    if verified(target, asset) and (verify_signature is None or verify_signature(target)):
        cancelled()
        return target
    io_path(target.parent).mkdir(parents=True, exist_ok=True)
    # Only the selected cache artifact is ours. Other update versions/attempts
    # and the original launcher remain untouched.
    io_path(target).unlink(missing_ok=True)
    partial = io_path(str(target) + '.partial')
    retained = min(asset['bytes'], partial.stat().st_size) if partial.is_file() else 0
    wanted = asset['bytes'] - retained + 16*2**20
    free = disk_space.free_bytes(target.parent)
    if free < wanted:
        raise UpdateUnavailable('disk', need=wanted - free)
    def report(done, total, speed, switching=False):
        cancelled()
        if progress:
            progress(dict(done=done, total=total, bytes_per_second=speed, **({'switching': True} if switching else {}),
                          remaining_seconds=(total-done)/speed if speed > 0 else 0))
    try:
        fetch(download_sources(candidate, language), target, asset['sha256'], asset['bytes'], report, root, 'download',
              cancelled=cancelled, verify=verify_signature, fallbacks=download_fallbacks(candidate, token))
    except network.DownloadError as error:
        log_source_failures(root, 'download', getattr(error, 'package_attempts', None))
        if getattr(error, 'integrity', False):
            raise UpdateUnavailable('invalid') from error
        # A disk that filled up while writing stops the transfer like a lost connection, so say which it was: curl
        # reports a failed write (23), and what is free now against what is still to come tells the same.
        kept = min(asset['bytes'], partial.stat().st_size) if partial.is_file() else 0
        short = asset['bytes'] - kept + 16*2**20 - disk_space.free_bytes(target.parent)
        rows = getattr(error, 'package_attempts', None) or ()
        if short > 0 or any(row.get('error_class') == 'disk-full' for row in rows):
            raise UpdateUnavailable('disk', need=max(short, 0)) from error
        if (any(row.get('reason') == 'curl-23' for row in getattr(error, 'attempts', None) or ())
                or any(row.get('error_class') == 'write' for row in rows)):
            # Room is left, so it is not the disk's size: a write of our own to the same place says what it is.
            from .image_gen.image_pack import _write_answer
            answer = _write_answer(Path(str(target) + '.partial'))[0]
            if answer is not None:
                raise answer from None
            raise UpdateUnavailable('write') from error
        raise UpdateUnavailable(failure_kind(error)) from error
    cancelled()
    if build_target(candidate) == 'linux-x86_64':
        io_path(target).chmod(0o755)
    return target


class DownloadedLauncherUnavailable(ValueError):
    """The cached executable needs downloading again before it can be started."""


# What Windows answers when the downloaded launcher may not start (windows_blocked.json, shared with setup). 5 (access
# denied) and 32 (in use) are often security software still examining the new file, so the launcher tries again after
# these waits (seconds); the others are a decision on this computer that waiting does not change.
START_BLOCKED = windows_blocked.REASONS
START_RETRY_WAITS = windows_blocked.RETRY_WAITS
# The marker failure_details reads: the reason in brackets, then the downloaded file (local only; reports redact it).
START_BLOCKED_MARKER = 'UPDATE_START_BLOCKED'


class LauncherStartBlocked(RuntimeError):
    """Windows did not let the downloaded launcher start; the running launcher keeps working."""

    def __init__(self, code, path):
        self.code, self.path = code, Path(path)
        self.reason = START_BLOCKED[code]
        self.retryable = code in windows_blocked.RETRYABLE
        super().__init__('The downloaded launcher could not start [%s %s] (Windows error %d): %s'
                         % (START_BLOCKED_MARKER, self.reason, code, path))


def staged_app(root, candidate):
    """The app prepared from a downloaded Mac image, beside the running one, or None when it is not there (it is used up by
    the swap that puts it in place)."""
    try:
        note = Path(executable_path(root, manifest(candidate))).parent / 'staged.txt'
        app = Path(note.read_text(encoding='utf-8').strip())
        return app if (app / 'Contents/Info.plist').is_file() else None
    except (OSError, ValueError):
        return None


@plain_errors
def launch_download(candidate, root, *, token='', popen=None):
    candidate = manifest(candidate)
    from . import source_update
    overlay = source_update.prepared(candidate, root)
    if overlay is not None:
        return source_update.launch(candidate, root, overlay, token=token, popen=popen)
    path = executable_path(root, candidate)
    if not verified(path, candidate['asset']):
        raise DownloadedLauncherUnavailable('Downloaded launcher is missing or changed; download again')
    if build_target(candidate) == 'macos-arm64':
        from . import mac_app_update
        try:
            location = staged_app(root, candidate)
            if location is None:
                raise FileNotFoundError('The prepared app is missing')
            process = mac_app_update.activate(location, mac_app_update.current_app(), path.parent, popen=popen or subprocess.Popen)
        except (OSError, ValueError, AttributeError):
            raise DownloadedLauncherUnavailable('The prepared app is missing; download again')
        save(Path(root) / 'updates' / 'active.json', dict(approved=True, candidate=candidate), durable=True)
        return process
    from .linux_bundle import child_environment
    # PYINSTALLER_RESET_ENVIRONMENT: opened again from the same file, it unpacks its own files (relaunch_self), or takes the kept ones (start_program.environment).
    from .start_program import environment
    env = environment(path, dict(child_environment(), FREEVIDEO_LAUNCHER_HOME=plain(resolved(root))))
    if token:
        env['GITHUB_TOKEN'] = token  # Session only; never stored in a receipt or command.
    kwargs = dict(cwd=path.parent, env=env, close_fds=True)
    if os.name == 'nt':
        kwargs['creationflags'] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs['start_new_session'] = True
    try:
        process = (popen or execution_paths.popen)([str(path)], **kwargs)
    except OSError as error:
        if windows() and getattr(error, 'winerror', None) in START_BLOCKED:
            raise LauncherStartBlocked(error.winerror, path) from error
        raise
    # Start first: a spawn error must not replace the approved startup receipt.
    save(Path(root) / 'updates' / 'active.json', dict(approved=True, candidate=candidate), durable=True)
    return process


OLDER_ASK = 'updates/older-ask.json'
NEWER_ASK = 'updates/newer-ask.json'


def _arrived(path):
    """When this file came to this computer: a copy or a download has a new creation time on Windows, a new modification
    time elsewhere. None when it is not known."""
    try:
        found = os.stat(io_path(path))
    except (OSError, TypeError, ValueError):
        return None
    return getattr(found, 'st_birthtime', found.st_ctime) if windows() else found.st_mtime


def _opened_file():
    from .linux_bundle import appimage
    return str(appimage() or sys.executable)


def _brought_later(exe, newer_file, root):
    """Whether the opened launcher came here after the newer version did: it was fetched on purpose. The file somebody has
    been opening all along, to be handed on to the newer version, is older than that and asks nothing. Nor does a copy
    FreeVideo made: the icons' is made during the installation, when an update may be here already."""
    mine, other = _arrived(exe), _arrived(newer_file)
    return _by_hand(exe, root) and mine is not None and other is not None and mine > other


def _newer_file(root, candidate):
    """A file that came with the newer version: its small update's receipt, or its package."""
    from . import source_update
    folder = source_update.prepared(candidate, root)
    return folder / 'receipt.json' if folder is not None else executable_path(root, candidate)


def _ask_older(root, old, new, ask):
    """'new', 'old' (go back), 'cancel' (open nothing) or None: the question could not be shown."""
    if _older_choice(root, old) == 'new':
        return 'new'
    try:
        answer = ask(old.get('product_version') or '', new.get('product_version') or '')
    except Exception:  # noqa: BLE001 - a question that cannot be asked changes nothing
        return None
    answer, keep = answer if isinstance(answer, tuple) else (answer, False)
    if keep and answer == 'new':
        save(io_path(root)/OLDER_ASK, dict(revision=old['revision'], choice='new', at=time.time()), durable=True)
    return answer if answer in ('new', 'old', 'cancel') else None


def running_overlay():
    """The folder of the small update this launcher runs on top of its executable, or None."""
    try:
        import freevideo_source_bootstrap as source
        return str(source.ACTIVE['folder']) if source.ACTIVE else None
    except (ImportError, KeyError, TypeError):
        return None


def opened_under_update(root, ask):
    """A launcher fetched by hand whose small update is here already runs as the newer version from its first line, so the
    newer one asks. True: the window was closed, and nothing is to be opened."""
    try:
        import freevideo_source_bootstrap as source
        active, context = source.ACTIVE, source.bundle_context()
        if not active or context is None:
            return False
        exe, (base, bundle) = _opened_file(), context
        old, new = base['build'], active['manifest']['build']
        if not old.get('product_version') or not _brought_later(exe, Path(active['folder']) / 'receipt.json', root):
            return False
        answer = _ask_older(root, old, new, ask)
        if answer == 'old':
            from .desktop_runtime import materialize_source
            from .update_rollback import ask_back
            ask_back(root, old, exe, materialize_source(bundle))
        return answer == 'cancel'
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ImportError):
        return False


def _by_hand(exe, root):
    """Whether this is a launcher file of the person's own (a download), not one of the copies FreeVideo keeps for itself:
    the icons start the copy in <engine>/launcher/application/<fingerprint> (application.noindex on a Mac), an update the
    one below the launcher's folder."""
    path, home = resolved(exe), resolved(root)
    parts = [part.lower() for part in path.parts]
    return home not in path.parents and not {('launcher', 'application'), ('launcher', 'application.noindex')} & {*zip(parts, parts[1:])}


class _OpenNothing(Exception):
    """The question was closed: neither version opens."""


def _switch_here(root, current, old, ask):
    """The person went back from this version and now opened its file by hand: whether it takes over again. Asked with
    `ask(current's version, old's version)`: 'new' switches, 'old' keeps the version in use, 'cancel' opens nothing."""
    from .release_notes import older
    if ask is None or older(current, old) or not _by_hand(_opened_file(), root):
        return False        # a file from before the version in use is no version to switch to: its engine would stay
    try:
        kept = json.loads((io_path(root)/NEWER_ASK).read_text(encoding='utf-8'))
        if kept.get('revision') == current['revision'] and kept.get('choice') == 'old':
            return False
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    try:
        answer = ask(old.get('product_version') or '', current.get('product_version') or '')
    except Exception:  # noqa: BLE001 - a question that cannot be asked changes nothing
        return False
    answer, keep = answer if isinstance(answer, tuple) else (answer, False)
    if answer == 'cancel':
        raise _OpenNothing
    if answer == 'new':
        from .update_rollback import ask_switch
        ask_switch(root, current, old)
        return True
    if answer == 'old' and keep:
        save(io_path(root)/NEWER_ASK, dict(revision=current['revision'], choice='old', at=time.time()), durable=True)
    return False


def forget_newer_choice(root):
    """The version was changed since: opening the newer file by hand asks again."""
    try:
        (io_path(root)/NEWER_ASK).unlink()
    except OSError:
        pass


def _older_choice(root, current):
    """What the user asked to be remembered for opening this older build: 'new', 'old' or None."""
    try:
        value = json.loads((io_path(root)/OLDER_ASK).read_text(encoding='utf-8'))
        return value.get('choice') if value.get('revision') == current['revision'] and value.get('choice') in ('new', 'old') else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def forward_approved(current, root, ask=None, ask_newer=None):
    """Opening the original shortcut starts the last approved newer EXE.

    An AppImage, or an executable that came here after the newer build did, asks first when `ask(old, new)` is given: it
    answers 'new' (go on to the newer build), 'old' (the newer one goes back to this build: update_rollback.ask_back) or
    'cancel' (open nothing). "Don't ask again" (`ask` returns (answer, True)) is kept for 'new' only. After a way back the
    icon opens the version gone back to without a word; the newer version's own file, opened by hand, asks with
    `ask_newer(old, new)` first (_switch_here)."""
    if current.get('packaging') in ('onedir', 'app'):
        return False  # Keep the user's folder distribution; do not switch to onefile.
    from . import update_rollback
    update_rollback.mend_ledger(root)
    try:
        receipt = json.loads((io_path(root)/'updates/active.json').read_text(encoding='utf-8'))
        if receipt.get('approved') is not True:
            # A way back to a version that has no package here (it was installed by hand).
            return receipt.get('rollback') is True and update_rollback.reopen_chosen(
                receipt.get('opened'), current, root, lambda row: _switch_here(root, current, row, ask_newer))
        candidate = manifest(receipt.get('candidate'))
        if (receipt.get('rollback') is not True and not newer(candidate, current)
                and update_rollback.went_back(candidate['revision'], current, root)):
            # A still older launcher file, opened in between, wrote a plain approval over the mark of the way back.
            receipt = dict(receipt, rollback=True)
        if not newer(candidate, current):
            # A way back (update_rollback) names an older build on purpose, for the version that was left; a newer one
            # installed by hand since then opens itself, at its first start and after it.
            if (receipt.get('rollback') is not True or candidate['revision'] == current['revision']
                    or not update_rollback.was_left(current, candidate['revision'], root)):
                return False
        if resolved(executable_path(root, candidate)) == resolved(sys.executable):
            return False  # A bad release identity must never recursively launch itself.
        appimage = current.get('packaging') == 'appimage'
        if ask is not None and receipt.get('rollback') is not True and (
                appimage and _by_hand(_opened_file(), root) or _brought_later(_opened_file(), _newer_file(root, candidate), root)):
            answer = _ask_older(root, current, candidate, ask)
            if answer == 'cancel':
                return True
            if answer is None and appimage:
                return False  # not asked: the opened build stays
            if answer == 'old':
                from .desktop_runtime import materialize_source
                from .update_rollback import ask_back
                ask_back(root, current, _opened_file(), materialize_source(), overlay=running_overlay())
        if receipt.get('rollback') is True:
            if _switch_here(root, current, candidate, ask_newer):
                return False
            if update_rollback.reopen(candidate, root):
                return True
        launch_download(candidate, root)
        if receipt.get('rollback') is True:
            # Starting it wrote a plain approval, which an older build does not have: without the mark the next opening of
            # this shortcut would stay in the version that was left.
            try:
                save(io_path(root)/'updates/active.json', receipt, durable=True)
            except OSError:
                pass  # it has started: this launcher must not open as well
        return True
    except _OpenNothing:
        return True
    except (OSError, ValueError, TypeError, AttributeError, LauncherStartBlocked):
        return False  # A missing/corrupt or blocked cached update leaves the original app usable.


def handoff(candidate, root, source, *, pages=False):
    """Record which explicit action restarted into a newer launcher, and
    whether FreeVideo pages may be waiting to reconnect."""
    save(Path(root) / 'updates' / 'handoff.json',
         dict(revision=manifest(candidate)['revision'], source=source, pages=bool(pages), at=time.time()), durable=True)


NEXT_START = 'install-next.json'


def remember_next_start(root, candidate, *, automatic=False):
    """Note that a downloaded update was held: it is installed at the next launcher start. `automatic`: it was downloaded
    by itself (the automatic-update setting), not put off by the person, so it goes in only while that setting is on."""
    found = manifest(candidate)
    save(Path(root) / 'updates' / NEXT_START, dict(revision=found['revision'], built_at=found['built_at'],
                                                   product_version=found.get('product_version'), at=time.time(),
                                                   **({'automatic': True} if automatic else {})), durable=True)


def next_start_candidate(root, available, *, automatic_on=True):
    """`available` when the held-update note names exactly it, else None; one downloaded by itself only while the
    automatic-update setting is on (turned off since: it is not installed, and the note stays for when it is on again)."""
    try:
        note = json.loads((io_path(root) / 'updates' / NEXT_START).read_text(encoding='utf-8'))
        found = manifest(available)
        if note.get('automatic') is True and not automatic_on:
            return None
        if note['revision'] == found['revision'] and note['built_at'] == found['built_at']:
            return available
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return None


def next_start_unasked(root):
    """Whether the held update was downloaded by itself, not put off by the person."""
    try:
        return json.loads((io_path(root) / 'updates' / NEXT_START).read_text(encoding='utf-8')).get('automatic') is True
    except (OSError, ValueError, AttributeError):
        return False


def forget_next_start(root):
    try:
        (io_path(root) / 'updates' / NEXT_START).unlink()
    except OSError:
        pass


def handed_over(current, root, *, seconds=600):
    """True when the launcher that was running just recorded a hand-over to this exact build. It is read-only (unlike
    resumed_update) and needs no approved receipt: the old launcher writes the record before it starts this one."""
    try:
        record = json.loads((io_path(root) / 'updates' / 'handoff.json').read_text(encoding='utf-8'))
        return record.get('revision') == current['revision'] and -60 <= time.time() - record.get('at', 0) <= seconds
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return False


def resumed_update(current, root, *, seconds=600):
    """Return the explicit update that just started this build, at most once.

    The approved receipt must name this exact build and be recent. Launchers
    without a handoff record (older releases) still count as an update. The
    original shortcut later forwards here again, so a marker prevents a second
    automatic engine update for the same build.
    """
    updates = io_path(root) / 'updates'
    try:
        receipt = updates / 'active.json'
        value = json.loads(receipt.read_text(encoding='utf-8'))
        candidate = manifest(value.get('candidate'))
        age = time.time() - receipt.stat().st_mtime
        marker = updates / 'resumed.json'
        if marker.is_file() and json.loads(marker.read_text(encoding='utf-8')).get('revision') == current['revision']:
            return None
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if (value.get('approved') is not True or candidate['revision'] != current['revision']
            or candidate['built_at'] != current['built_at'] or not -60 <= age <= seconds):
        return None
    result = dict(source='launcher', pages=False)
    try:
        record = json.loads((updates / 'handoff.json').read_text(encoding='utf-8'))
        if record.get('revision') == current['revision'] and -60 <= time.time() - record.get('at', 0) <= seconds:
            source = record.get('source') if record.get('source') in ('launcher', 'browser', 'start') else 'launcher'
            result = dict(source=source, pages=source != 'start' and (record.get('pages') is True or source == 'browser'))
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    try:
        save(updates / 'resumed.json', dict(revision=current['revision'], at=time.time()), durable=True)
    except OSError:
        pass        # asked while the launcher opens, which a full disk must not stop: at worst the next start asks once more
    return result


def started_by_update(current, root, *, seconds=600):
    """Whether an update hand-over started this build: the approved receipt names it and was written just before it started.
    Read only (resumed_update keeps its own once-only marker); asked once, when the launcher opens."""
    try:
        receipt = io_path(root) / 'updates' / 'active.json'
        value = json.loads(receipt.read_text(encoding='utf-8'))
        candidate = manifest(value.get('candidate'))
        age = time.time() - receipt.stat().st_mtime
    except (OSError, ValueError, TypeError, AttributeError):
        return False
    return (value.get('approved') is True and candidate['revision'] == current['revision']
            and candidate['built_at'] == current['built_at'] and -60 <= age <= seconds)


# A launcher started by another one (an update hand-over) quit a start with no output from the page service (#1493:
# exit code 5, fine again once the launcher was opened afresh): it opens itself afresh once and starts again.
RELAUNCH = 'relaunch.json'
RELAUNCH_SECONDS = 120


def leave_start_note(root, reason):
    """Ask the launcher that opens next to start FreeVideo by itself, once (take_relaunch)."""
    save(Path(root) / RELAUNCH, dict(reason=reason, at=time.time(), pid=os.getpid()))


def drop_start_note(root):
    try:
        (io_path(root) / RELAUNCH).unlink()
    except OSError:
        pass


def relaunch_self(root, reason, *, popen=None):
    """Start this packaged launcher again as a new, independent process (as if opened from the desktop) and leave a note
    that the new one starts FreeVideo once. Returns the process; raises OSError when it cannot be started."""
    leave_start_note(root, reason)
    env = {name: value for name, value in os.environ.items()
           if not name.upper().startswith(('_PYI_', '_MEI', 'PYINSTALLER_'))}
    from .linux_bundle import child_environment
    env = dict(child_environment(env), FREEVIDEO_LAUNCHER_HOME=plain(resolved(root)))
    # A onefile launcher started with its parent's PyInstaller variables would take that parent's unpacked files.
    from .start_program import environment
    executable = Path(sys.executable)
    env = environment(executable, env)
    kwargs = dict(cwd=executable.parent, env=env, close_fds=True)
    if os.name == 'nt':
        kwargs['creationflags'] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs['start_new_session'] = True
    try:
        return (popen or execution_paths.popen)([str(executable)], **kwargs)
    except BaseException:
        drop_start_note(root)
        raise


def take_relaunch(root, *, seconds=RELAUNCH_SECONDS):
    """The note relaunch_self left for this launcher, at most once: its reason, or None (none, or too old)."""
    path = io_path(root) / RELAUNCH
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    try:
        path.unlink()
    except OSError:
        return None   # another launcher took it
    if not isinstance(value, dict) or not -60 <= time.time() - value.get('at', 0) <= seconds:
        return None
    return str(value.get('reason') or 'relaunch')


class UpdateClient:
    @plain_errors
    def __init__(self, current, root, token=None, *, language=None):
        # Python 3.9 on Windows can leave a nonexistent relative path relative
        # in resolve(). Updates must survive changing cwd to the EXE directory.
        self.current, self.root = build_identity(current), Path(plain(resolved(root)))
        self.token = token if token is not None else os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN', '')
        self.language = language
        self.making = None          # asked from the download's own thread: whether a video is being made, for what else uses the drive
        self.state = dict(status='idle')
        self.available = None
        # Older launchers saved this as a mandatory update. Read it only as a
        # cached reminder; a known newer version never prevents using this one.
        for name in ('available.json', 'required.json'):
            try:
                cached = json.loads((io_path(self.root) / 'updates' / name).read_text(encoding='utf-8'))
                candidate = manifest(cached)
                if isinstance(cached.get('_update_sources'), dict):
                    candidate['_update_sources'] = cached['_update_sources']
                if newer(candidate, self.current) and (self.available is None or newer(candidate, self.available)):
                    self.available = candidate
            except (OSError, ValueError, TypeError):
                pass
        # What the icon opened when this launcher started (overtaken).
        self.approved_before = (approved(self.root) or {}).get('revision')
        self.thread = None
        self.operation = ''   # what `thread` does: 'check' or 'download'
        self.cancelled = threading.Event()
        self.retry = None
        self.failures = 0
        self.asked_at = None   # when the download under way was last told that its version is still offered
        self.asking = False, False      # of the download under way: whether to ask if it is still offered, whether nobody asked for it
        # The swap of an earlier run put the old app back: say so once, and
        # leave the release page as the way to update this time.
        self.install_failed, self.install_failed_reason = False, ''
        if self.current.get('packaging') == 'app':
            marker = io_path(self.root) / 'updates' / 'mac-update-failed.json'
            try:
                self.install_failed = marker.is_file()
                if self.install_failed:
                    # Read why before the marker goes: the swap script records one fixed reason.
                    try:
                        self.install_failed_reason = str(json.loads(marker.read_text(encoding='utf-8')).get('reason') or '')
                    except (OSError, ValueError, AttributeError):
                        pass
                marker.unlink(missing_ok=True)
            except OSError:
                pass

    def _forget(self, candidate):
        """A version that was taken back: no longer shown, not installed at the next start."""
        if self.available is not None and _same_build(self.available, candidate):
            self.available = None
        for name in ('available.json', 'required.json', NEXT_START):
            path = io_path(self.root) / 'updates' / name
            try:
                row = json.loads(path.read_text(encoding='utf-8'))
                if _same_build(row, candidate):
                    path.unlink()
            except (OSError, ValueError, TypeError, KeyError):
                pass

    @property
    def busy(self):
        return self.thread is not None and self.thread.is_alive()

    def stop(self):
        self.cancelled.set()
        self.retry = None
        self.state = {k: v for k, v in self.state.items() if k not in ('retry_at', 'retry_operation')}
        if self.state.get('error_code'):
            self.state['error'] = error_text(self.state)

    def poll(self, *, allow_download=True):
        """UI ticks dispatch due retries; no sleeping worker blocks launch or close."""
        if self.cancelled.is_set():
            self.retry = None
        if self.busy or not self.retry:
            return
        operation, candidate, at = self.retry
        if time.time() >= at and (operation != 'download' or allow_download):
            self.run(operation, candidate, background=operation == 'check', _retry=True)

    def run(self, operation, candidate=None, *, background=False, chosen=False, _retry=False):
        """Only an explicit download, or its retry, fetches a package. `background`: nobody asked for it, so a
        version that was taken back is dropped without a word. `chosen`: a version the person picked (Versions), which is
        fetched whether or not it is still the one offered."""
        if self.busy:
            return
        if operation not in ('check', 'download'):
            raise ValueError('Unknown update operation')
        if operation == 'download' and manual_install(self.current):
            kind = 'application' if self.current.get('packaging') == 'app' else 'folder'
            raise ValueError('Download and extract the updated %s ZIP from the release page' % kind)
        self.cancelled.clear()
        self.retry = None
        self.operation = operation
        if not _retry:
            self.failures, self.asked_at = 0, None
            self.asking = operation == 'download' and not chosen, operation == 'download' and background
        ask, unasked = self.asking
        quiet = background and operation == 'check'
        if not quiet:
            self.state = dict(status='checking' if operation == 'check' else 'downloading', candidate=candidate)
        def source_failed(name, error, seconds):
            log_source_failures(self.root, 'check', [failure_row(name, error, seconds)])
        def work():
            selected = candidate
            began = time.monotonic()
            try:
                if operation == 'check':
                    def noticed(value):
                        if not self.cancelled.is_set() and newer(value, self.current):
                            shown = self.available
                            if shown is None or newer(value, shown):
                                self.state = dict(status='available', candidate=value)
                    found = check(self.current, self.token, language=self.language, on_candidate=noticed,
                                  on_failure=source_failed)
                    if self.cancelled.is_set():
                        raise InterruptedError('Update check cancelled')
                    if found and (self.available is None or newer(found, self.available)
                                  or (found['revision'] == self.available['revision']
                                      and found['built_at'] == self.available['built_at']
                                      and found.get('product_version') == self.available.get('product_version'))
                                  or (found.get('product_version') == self.available.get('product_version')
                                      and found.get('_update_sources', {}).get('mirror_allowed') is False)):
                        self.available = found
                        save(self.root / 'updates/available.json', found, durable=True)
                    elif (self.available is not None and (found is None or newer(self.available, found))
                          and withdrawn(self.available, self.token)):
                        self._forget(self.available)
                        self.available = found
                        if found:
                            save(self.root / 'updates/available.json', found, durable=True)
                    self.state = dict(status='available' if self.available else 'current', candidate=self.available)
                else:
                    if _retry and (not candidate['asset'].get('url') or build_track(candidate) == 'nightly'
                                   or candidate['asset']['url'] == asset_url(candidate['channel'], RELEASE_ASSETS[candidate['channel']][0])):
                        # A rolling release or a legacy latest URL may have moved.
                        found = check(self.current, self.token, language=self.language,
                                      on_failure=source_failed)
                        if found and newer(found, candidate):
                            selected = found
                    def prepare_app(dmg):
                        from . import mac_app_update
                        app = mac_app_update.current_app()
                        if app is None:
                            raise ValueError('Not running from an app bundle')
                        staged = mac_app_update.prepare(dmg, app, dmg.parent)
                        (dmg.parent / 'staged.txt').write_text(str(staged), encoding='utf-8')
                    again = []

                    def progress(value):
                        # Every byte is in: what follows (sha256, the publisher check) is checking, not downloading.
                        # A file refused after that is fetched again from its beginning: the bar shows the real bytes
                        # again and says so till the end. 'switching' is another source, until that one delivers.
                        # network.download holds the count at size - 1 until the file is checked and in place:
                        # that is "every byte is in".
                        whole = bool(value.get('total')) and (value.get('done') or 0) >= value['total'] - 1
                        if (not whole and self.state.get('stage') == 'verifying'        # and not the full package after a small one
                                and (self.state.get('progress') or {}).get('total') == value.get('total')):
                            again.append(True)
                        stage = ('switching' if value.get('switching') else 'verifying' if whole else
                                 'again' if again else None)
                        self.state = dict(status='downloading', candidate=selected, progress=value,
                                          **({'stage': stage} if stage else {}))
                    # A version seen or downloaded earlier may have been taken back since.
                    # Asked again only now and then: one that waits for its connection tries every minute.
                    ask_now = ask and (self.asked_at is None or not 0 <= time.time() - self.asked_at < MAX_RETRY_SECONDS)
                    gone = withdrawn(selected, self.token) if ask_now else False
                    if ask_now:         # a question without the network is not asked: it may have been taken back meanwhile
                        self.asked_at = None if gone is None else time.time()
                    if gone:
                        self._forget(selected)
                        if unasked:
                            self.state = dict(status='available' if self.available else 'current', candidate=self.available)
                            return
                        raise UpdateUnavailable('withdrawn')
                    offered_at = self.asked_at or time.time()
                    if self.cancelled.is_set():
                        raise InterruptedError('Update stopped before activation')
                    with only_download(selected, self.root, progress=progress, cancel=self.cancelled):
                        target = download(selected, self.root, self.token, progress=progress, cancel=self.cancelled, language=self.language)
                        # An incremental overlay comes back instead of the DMG; only the DMG is mounted.
                        if self.current.get('packaging') == 'app' and Path(target) == executable_path(self.root, selected):
                            self.state = dict(self.state, status='downloading', candidate=selected, stage='preparing')
                            prepare_app(target)
                        elif windows() and Path(target) == executable_path(self.root, selected):
                            from . import start_program         # what it would unpack at its first start, with no window yet, is there by then
                            self.state = dict(self.state, status='downloading', candidate=selected, stage='preparing')
                            start_program.unpack(target, self.cancelled, self.making)
                            if self.cancelled.is_set():
                                raise InterruptedError('Update stopped before activation')
                    self.state = dict(status='ready', candidate=selected, **({'offered_at': offered_at} if ask else {}))
                self.failures = 0
            except Exception as error:
                self.failures += 1
                stopped = self.cancelled.is_set()
                gone = not stopped and isinstance(error, UpdateUnavailable) and error.kind == 'withdrawn'
                row = dict(status='cancelled' if stopped else 'error', candidate=None if gone else selected or self.available)
                if not stopped:
                    row['error_code'] = failure_kind(error)
                    # The diagnostic report carries this log (diagnostics: launcher/update-sources.log): the update's
                    # own outcome, not only each source's, and the step it stopped at.
                    log_source_failures(self.root, operation, [dict(
                        source='update', route=self.state.get('stage') or self.state.get('status'),
                        error_class=row['error_code'], message='%s: %s' % (type(error).__name__, error),
                        elapsed_seconds=time.monotonic() - began)])
                    if isinstance(error, UpdateUnavailable) and error.need > 0:
                        row['need_bytes'] = error.need
                    if row['error_code'] in UNEXPLAINED:
                        row['exception'] = known_reasons.exception_name(error)
                    if row['error_code'] == 'unexpected':
                        log.exception('Launcher update %s stopped unexpectedly', operation)
                # It goes on by itself until it is there or the person says Later: what was fetched is kept, and the wait
                # grows to MAX_RETRY_SECONDS. What waiting cannot change is left to the person.
                if not stopped and row['error_code'] not in ('invalid', 'disk', 'withdrawn', 'threat', *(() if operation == 'check' else ('write',))):
                    # A download whose connection is gone waits for the network: with longer waits it stood still for minutes
                    # after the network was back. Not every minute for ever: each try keeps the computer awake.
                    waits_for_network = operation == 'download' and row['error_code'] == 'connection'
                    longer = (0 if self.failures <= OFTEN else 4) if waits_for_network else min(self.failures - 1, 4)
                    delay = max(min(MAX_RETRY_SECONDS, RETRY_SECONDS * 2**longer), retry_after(error))
                    row['retry_at'] = time.time() + delay
                    row['retry_operation'] = operation
                    self.retry = (operation, selected, row['retry_at'])
                # A background check nobody asked for leaves what is shown alone
                # and only retries; the failure of a check that is shown stays current.
                if quiet and self.state.get('retry_operation') != 'check':
                    return
                row['error'] = known_reasons.with_error_name(error_text(row), row.get('exception'))
                self.state = row
        if operation != 'check':
            from .keep_awake import awake_for
            work = awake_for('update', work)
        self.thread = threading.Thread(target=work, daemon=True)
        self.thread.start()
