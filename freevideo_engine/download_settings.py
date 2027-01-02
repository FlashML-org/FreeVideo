"""Model mirror preferences and explicit commands for active download workers."""
import json
import logging
import math
from pathlib import Path
import threading
import time
import uuid
from . import shared_file
from .monitoring import save
from .long_paths import io_path
from .proxy import MODES

CHOICES = ('auto', 'official', 'hf-mirror', 'modelscope')
# Shown as is by the Tk window and mapped to Chinese by the setup page.
SPEED_TEST_FAILED = 'The speed test did not finish. Click "Test source speeds".'
# The launcher's own words, by rough cause; the raw error is not kept (it can carry request headers).
SPEED_TEST_REASONS = {
    'offline': ('The speed test could not reach any download source. Check the network or proxy, then click "Test speed" again.',
                '测速无法连接任何下载源。请检查网络或代理，再点击“测速”。'),
    'timeout': ('The speed test timed out. The network may be slow; click "Test speed" again.',
                '测速超时，网络可能较慢。请再点击“测速”。'),
    'other': ('The speed test did not finish. Click "Test speed" again.', '测速未完成，请再点击“测速”。'),
}
# Reason 'denied': the result could not be written because the installation folder is closed to this account. Testing
# again does not help, so it says what to do instead, in the installation folder failure card's words.
SPEED_TEST_DENIED = ('Windows does not let this account create folders in this location. Choose a folder in the user folder or on another drive.',
                     'Windows 不允许当前账户在这个位置创建文件夹。请改选用户文件夹或其他硬盘上的文件夹。')


def speed_test_reason(error):
    """'timeout', 'offline' or 'other' for a failed speed test, from the exception type only."""
    import socket
    import urllib.error
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, (TimeoutError, socket.timeout)):
            return 'timeout'
        if isinstance(error, (ConnectionError, socket.gaierror)):
            return 'offline'
        if isinstance(error, urllib.error.URLError) and not isinstance(error, urllib.error.HTTPError):
            error = error.reason if isinstance(error.reason, BaseException) else None
            if error is None:
                return 'offline'
            continue
        error = error.__cause__ or error.__context__
    return 'other'
FAMILIES = ('edge-models', 'vdn-models', 'encoder-models', 'models', 'image-models')


def speed_text(row, zh=False):
    if not row.get('ok'):
        return '未连通' if zh else 'Unavailable'
    rate = row.get('bytes_per_second')
    if (row.get('speed_measured') is False or not isinstance(rate, (int, float))
            or not math.isfinite(rate) or rate <= 0):
        return '已连通，尚未测出速度' if zh else 'Connected; speed not measured yet'
    speed = rate / 2**20
    return '<0.01 MiB/s' if speed < .005 else (('%.2f' if speed < 1 else '%.1f') % speed + ' MiB/s')


_told = set()


def read(path, tries=1):
    """The chosen source and connection. What cannot be understood counts as not chosen: a file a power loss left empty or full of
    zeros, or a choice only a newer version knows. It is read before every download and before a new choice is saved, so
    refusing it would stop both for good. `tries`: for a caller that may wait while the file is being replaced (shared_file)."""
    from .download_mirror import _roots
    _roots.add(str(Path(path).parent))
    try:
        value = json.loads(shared_file.read_text(io_path(path), tries=tries))
    except FileNotFoundError:
        value = None
    except ValueError:
        if str(path) not in _told:          # read before every download, and while it runs: said once
            _told.add(str(path))
            logging.warning('[FreeVideo] The chosen download source could not be read; the automatic choice is used.')
        value = None
    if not isinstance(value, dict):
        value = {}
    if value.get('source') not in CHOICES:
        value['source'] = 'auto'
    if value.get('proxy_mode') not in MODES:
        value['proxy_mode'] = 'auto'
    for name in NUMBERS:
        try:
            if name in value and number(name, value[name]) is None:
                del value[name]
        except NotUsable:
            del value[name]
    return value


NUMBERS = ('speed_limit', 'connections')        # MB a second, of all downloads together; connections of one file


class NotUsable(ValueError):
    """A number that cannot be. `field`: which of NUMBERS; `reason`: 'not-a-number', 'not-above-zero' or 'not-whole'."""
    def __init__(self, field, reason):
        self.field, self.reason = field, reason
        super().__init__(field + ': ' + reason)


def number(name, value):
    """One of NUMBERS as it is kept; None for not set. Only what cannot be is refused: there is no largest and no smallest."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or isinstance(value, float) and not math.isfinite(value):
        raise NotUsable(name, 'not-a-number')
    if value <= 0:
        raise NotUsable(name, 'not-above-zero')
    if name == 'connections':
        if value != int(value):
            raise NotUsable(name, 'not-whole')
        return int(value)
    return value


def set_numbers(root, **values):
    """Keep the given ones of NUMBERS; None takes one away. The chosen source stays as it is, and so does `switch_id`: a download under
    way goes on from where it gets its bytes now."""
    values = {name: number(name, value) for name, value in values.items() if name in NUMBERS}
    path = Path(root) / 'download-settings.json'
    value = read(path, shared_file.TRIES)
    changed = {name: value.get(name) for name in values} != values
    for name, given in values.items():
        value.pop(name, None)
        if given is not None:
            value[name] = given
    if changed:
        save(path, value)
    return value


SPEED_FILE = 'download-speed.json'
SPEED_MIN_BYTES = 32 * 2**20


def record_speed(root, size, seconds):
    """Remember how fast the last large download ran, to say how long the next one takes."""
    if not (size >= SPEED_MIN_BYTES and seconds >= 1.5):
        return
    path = Path(root) / SPEED_FILE
    rate = size / seconds
    try:
        old = _remembered(root)
        save(path, dict(bytes_per_second=rate if old is None else (old + rate) / 2, updated_at=time.time()))
    except OSError:
        pass  # A missing estimate only hides the time, never stops a download.


def observed_speed(root):
    """Bytes per second of recent real downloads, else the best connected source of the last speed test; no more than the person allows."""
    rate, limit = _remembered(root), read(Path(root) / 'download-settings.json').get('speed_limit')
    return rate if rate is None or limit is None else min(rate, min(limit, 2**62) * 1e6)


def _remembered(root):
    try:
        rate = json.loads(io_path(Path(root) / SPEED_FILE).read_text(encoding='utf-8')).get('bytes_per_second')
        if isinstance(rate, (int, float)) and math.isfinite(rate) and rate > 0:
            return float(rate)
    except (OSError, ValueError, AttributeError):
        pass
    try:
        rows = [r for family in read(Path(root) / 'download-settings.json').get('probe', {}).get('sources', {}).values()
                for r in family if r.get('ok') and r.get('speed_measured') is not False]
        rates = [r['bytes_per_second'] for r in rows
                 if isinstance(r.get('bytes_per_second'), (int, float)) and math.isfinite(r['bytes_per_second'])
                 and r['bytes_per_second'] > 0]
        return float(max(rates)) if rates else None
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def preference(root, source=None, *, proxy_mode=None, mirror=None):
    """`mirror`: the address asked first (download_mirror), '' for none; Refused, a ValueError, where it is no such address."""
    if source is not None and source not in CHOICES:
        raise ValueError('Choose Auto, Hugging Face, HF Mirror or ModelScope')
    if proxy_mode is not None and proxy_mode not in MODES:
        raise ValueError('Choose Auto, Proxy only or Direct only')
    if mirror is not None:
        from .download_mirror import checked, keep
        mirror = checked(mirror)
    path=Path(root)/'download-settings.json'
    value=read(path)
    if source is not None:
        value['source'] = source
    if proxy_mode is not None:
        value['proxy_mode'] = proxy_mode
    if mirror is not None:
        value.pop('mirror', None)
        if mirror:
            value['mirror'] = mirror
    value.update(updated_at=time.time(),switch_id=uuid.uuid4().hex)
    save(path,value)
    if mirror is not None:
        keep(root, '', [mirror])         # what was said was of the one before
    return value


class SwitchRequested(Exception):
    """Separate user intent from a failed source; never retry the old source."""
    def __init__(self, value):
        self.value=value
        super().__init__('Download settings changed')


def current(network):
    path=network.get('download_settings_path')
    return read(path, shared_file.TRIES) if path else dict(source='auto', proxy_mode=network.get('proxy_mode', 'auto'))


def order(network, family, names):
    if network.get('mode')=='official':
        return ['official']
    path=network.get('download_settings_path')
    if not path:
        return names
    value=read(path, shared_file.TRIES)
    rows=value.get('probe',{}).get('sources',{}).get(family,[])
    fresh=(time.time()-value.get('probe',{}).get('measured_at',0) < 86400 and
           value.get('probe',{}).get('proxy_mode', 'auto') == value['proxy_mode'])
    if fresh:
        measured=list(dict.fromkeys(r['id'] for r in rows if r.get('ok') and r.get('id') in names))
        names=measured+[n for n in names if n not in measured]
    selected=value['source']
    # A source selection only applies to families with a supported route; the
    # remaining families keep their measured and configured HF source order.
    return [selected]+[n for n in names if n!=selected] if family in FAMILIES and selected in names else names


class Probe:
    def __init__(self):
        self.lock=threading.Lock()
        self.state=dict(status='idle')
        self.thread=None

    def snapshot(self):
        with self.lock:
            return dict(self.state)

    def start(self, root, hf_token=''):
        from .hf_auth import environment
        env = environment(hf_token)
        root=Path(root)
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                return dict(self.state)
            self.state=dict(status='running',root=str(root))
            selected_mode = read(root/'download-settings.json')['proxy_mode']
            def work():
                try:
                    from . import network
                    from .environments import bootstrap_versions
                    package=io_path(Path(__file__).parent)
                    spec=json.loads((package/'dependencies.json').read_text())
                    versions=bootstrap_versions(json.loads((package/'bootstrap_versions.json').read_text()))
                    def progress(value):
                        with self.lock:
                            self.state.update(progress=value)
                    result=network.plan(spec,versions,timeout=5,env=env,proxy_mode=selected_mode,
                                        measure_speed=True,progress=progress)
                    fields=('id','route','ok','bytes_per_second','seconds','bytes','speed_measured',
                            'startup_seconds','ttfb_seconds','transfer_seconds','measured_bytes','stop_reason',
                            'score', 'body_stalled')
                    unavailable = not any(r.get('ok') for rows in result['sources'].values() for r in rows)
                    result=dict(measured_at=time.time(),method='http-body-v2',proxy_mode=selected_mode,network_unavailable=unavailable,sources={family:[{k:r[k] for k in fields if k in r}
                        for r in rows] for family,rows in result['sources'].items()})
                    # Keep any preference chosen while probes were in flight.
                    with self.lock:
                        value=read(root/'download-settings.json')
                        if value['proxy_mode'] != selected_mode:
                            self.state=dict(status='idle',root=str(root))
                            return
                        value['probe']=result
                        save(root/'download-settings.json',value)
                        self.state=dict(status='complete',root=str(root),**result)
                except Exception as error:
                    from .denied_access import engine_folder_error
                    # Where the result cannot be written, trying again does not help: the folder is closed to this account.
                    reason='denied' if engine_folder_error(error,root) is not None else speed_test_reason(error)
                    with self.lock:
                        # Provider exceptions can contain request headers/URLs.
                        self.state=dict(status='failed',root=str(root),
                            error=SPEED_TEST_FAILED,reason=reason)
            self.thread=threading.Thread(target=work,daemon=True)
            self.thread.start()
            return dict(self.state)

    def set_numbers(self, root, **values):
        with self.lock:
            return set_numbers(root, **values)

    def select(self, root, source=None, *, proxy_mode=None, mirror=None):
        with self.lock:
            return preference(root,source,proxy_mode=proxy_mode,mirror=mirror)
