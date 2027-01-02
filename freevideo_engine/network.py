"""Bounded route probes, ranked mirrors and resumable verified downloads.

Only curl and Python stdlib are needed before setup. Proxy and direct routes are
compared without changing user settings. Reports never include proxy credentials.
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import deque
import contextlib
import errno
import hashlib
import html
import json
import math
import os
import sys
from pathlib import Path
from queue import Empty, SimpleQueue
import re
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
from . import disk_space, download_hash, download_parts
from . import execution_paths
from . import subprocess_output
from .windows_ux import external_python, hidden_console
import threading
import time
import uuid
from urllib.parse import quote, unquote, urlencode, urljoin, urlsplit
from . import proxy
from .long_paths import io_path, is_windows, path_chars, plain, plain_errors, ABSOLUTE_PATH, AUTHORIZATION, EMAIL, path_match
from . import report_addresses
from .log_tail import tail as log_tail
from .system import curl_executable, curl_ca_arguments, missing_curl_message, windows


SOURCES = {
    'pypi': {'official': 'https://pypi.org/simple', 'tuna': 'https://pypi.tuna.tsinghua.edu.cn/simple'},
    'torch': {'official': 'https://download.pytorch.org/whl', 'nju': 'https://mirrors.nju.edu.cn/pytorch/whl',
              'sjtu': 'https://mirror.sjtu.edu.cn/pytorch-wheels', 'aliyun': 'https://mirrors.aliyun.com/pytorch-wheels'},
    'models': {'official': 'https://huggingface.co', 'hf-mirror': 'https://hf-mirror.com'},
    'vdn-models': {'official': 'https://huggingface.co', 'hf-mirror': 'https://hf-mirror.com',
                   'modelscope': 'https://www.modelscope.cn'},
    'edge-models': {'official': 'https://huggingface.co', 'hf-mirror': 'https://hf-mirror.com',
                    'modelscope': 'https://www.modelscope.cn'},
    'encoder-models': {'official': 'https://huggingface.co', 'hf-mirror': 'https://hf-mirror.com',
                       'modelscope': 'https://www.modelscope.cn'},
    'image-models': {'official': 'https://huggingface.co', 'hf-mirror': 'https://hf-mirror.com',
                     'modelscope': 'https://www.modelscope.cn'},
    'github': {'official': 'https://github.com'},
    'cuda': {'official': 'https://developer.download.nvidia.com/compute/cuda/redist',
             'nvidia-cn': 'https://developer.download.nvidia.cn/compute/cuda/redist'},
}
# PyTorch mirrors that publish a flat folder of wheels per CUDA build (<base>/<cuda>/<wheel>) instead of an index with a
# folder per package: they serve the Windows wheels torch_download fetches by address, but are no package index for
# uv, so other systems leave them out.
FLAT_TORCH_SOURCES = ('aliyun',)
# Public mirror of the python-build-standalone release files, used only for the
# Python runtime download (uv's UV_PYTHON_INSTALL_MIRROR layout). Every file uv
# fetches from it is still checked against the SHA-256 uv pins for that release.
# Copies of single GitHub files. Every one is checked against the SHA-256 FreeVideo names for the file, wherever it came from.
# Kept here: a word more in bootstrap_versions.json is another runtime to every offline installation (offline_packages.runtime_id).
OWN_COPIES = {
    'https://github.com/woct0rdho/SageAttention/releases/download/v2.2.0-windows.post6/sageattention-2.2.0%2Bcu130torch2.10.0andhigher.post6-cp310-abi3-win_amd64.whl':
        'https://www.modelscope.cn/models/BowenXue/FreeVideo-releases/resolve/master/tools/sageattention-2.2.0%2Bcu130torch2.10.0andhigher.post6-cp310-abi3-win_amd64.whl',
}
GIT_MIRROR = 'https://registry.npmmirror.com/-/binary/git-for-windows/'
# Public services that pass GitHub's files on. Such services come and go: asked last, only for a file whose SHA-256 is known, never
# for a Git repository.
RELAYS = {'gh-proxy': 'https://gh-proxy.com/', 'ghproxy': 'https://ghproxy.net/'}
PYTHON_MIRRORS = {'npmmirror': 'https://registry.npmmirror.com/-/binary/python-build-standalone'}
PROXY_KEYS = proxy.PROXY_KEYS
SAMPLE_BYTES = 256 * 1024
SPEED_SAMPLE_BYTES = 32 * 2**20
SPEED_SAMPLE_SECONDS = 3.
MIN_TRANSFER_LIMIT = 1024 * 1024
# A transfer that is moving but slowly is compared with the untried sources: after
# SWITCH_AFTER_SECONDS the others get one bounded speed sample and the transfer
# moves (resuming the same partial) when that saves a real amount of time.
SWITCH_AFTER_SECONDS = 15.
SWITCH_RECHECK_SECONDS = 180.
SWITCH_MAX_CHECKS = 3
SWITCH_MIN_REMAINING_SECONDS = 90.
SWITCH_MIN_SAVING_SECONDS = 60.
SWITCH_MIN_GAIN = 2.
# One quick pass over sources/routes, followed by at most one patient pass.
# These are inactivity timeouts, not deadlines for an entire installation.
DOWNLOAD_RETRY_PROFILES = (('fast', '20', '1'), ('patient', '120', '5'))
PATIENT_DOWNLOAD_NOTICE = 'The network is slow. Downloading again; this may take a while.'


def proxy_environment(environ=None):
    return proxy.inherited(environ)


def configured_source(family, env):
    names = {'pypi': ('UV_DEFAULT_INDEX', 'UV_INDEX_URL', 'PIP_INDEX_URL'),
             'models': ('HF_ENDPOINT',), 'vdn-models': ('HF_ENDPOINT',), 'edge-models': ('HF_ENDPOINT',),
             'encoder-models': ('HF_ENDPOINT',),
             'github': ('FREEVIDEO_GITHUB_MIRROR',)}.get(family, ())
    return next((env[k].rstrip('/') for k in names if env.get(k)), None)


def own_addresses(environ=None):
    """Where the person has this computer download packages and Python from. An environment without the computer's other
    Python, uv and pip settings keeps these: they are among the sources that are measured."""
    environ = os.environ if environ is None else environ
    names = ('UV_DEFAULT_INDEX', 'UV_INDEX_URL', 'PIP_INDEX_URL', 'UV_PYTHON_INSTALL_MIRROR')
    return {name: environ[name] for name in names if environ.get(name)}


def python_sources(network, names):
    """Where the Python runtime comes from, in order: GitHub, then the public mirror that serves these files; the mirror
    first when the source check just found GitHub away, whose timeouts would only be waited out."""
    if network.get('mode') == 'official':
        return names
    rows = [row for row in network.get('sources', {}).get('github', []) if row.get('id') == 'official']
    away = bool(rows) and all(row.get('ok') is False and not row.get('last_transfer_success') for row in rows)
    if away:
        return [*(name for name in names if name != 'official'), *PYTHON_MIRRORS, 'official']
    return [*names, *PYTHON_MIRRORS]


def source_url(family, name, env=None):
    family = 'torch' if family.startswith('torch-') else 'github' if family == 'git' else family
    env = os.environ if env is None else env
    if name == 'user':
        value = configured_source(family, env)
        if not value:
            raise ValueError('The user-configured source is no longer set in the environment')
        return value
    return SOURCES[family][name]


@plain_errors
def model_spec(spec=None):
    return (spec if spec is not None else
            json.loads(io_path(Path(__file__).with_name('dependencies.json')).read_text(encoding='utf-8')))['models']


def modelscope_mapping(row, spec=None):
    """Return only a published, verified HF-to-ModelScope revision pair."""
    # A file FreeVideo hosts itself names its ModelScope copy in its own row (repo, revision, file there).
    own = row.get('modelscope')
    if isinstance(own, dict) and all(isinstance(own.get(key), str) and own[key] for key in ('repo', 'revision', 'file')):
        return dict(own, family='vdn-models')
    settings = model_spec(spec)
    # A ModelScope commit is not a Hugging Face commit. Only the verified pair
    # shares content; unrelated or newer HF pins must keep using Hugging Face.
    encoder = settings.get('encoder_modelscope', {})
    if (encoder and row['repo'] == settings.get('encoder_repo') and
            row['revision'] == settings.get('encoder_revision') == encoder.get('hf_revision') and
            row.get('file') == settings.get('encoder_file')):
        return dict(encoder, family='encoder-models')
    upscaler = settings.get('latent_upscaler_modelscope', {})
    if (upscaler and row['repo'] == upscaler['repo'] and row['revision'] == upscaler['hf_revision'] and
            row.get('file') == upscaler['file']):
        return dict(upscaler, family='encoder-models')
    for prefix in ('vdn', 'edge'):
        mirror = settings.get(prefix + '_modelscope', {})
        if (mirror and row['repo'] == settings.get(prefix + '_repo', mirror['repo']) and
                row['revision'] == settings.get(prefix + '_revision', mirror['hf_revision']) == mirror['hf_revision']):
            return dict(mirror, family=prefix + '-models')
        # Additional formats in the same repository keep independent immutable
        # pins. Never move old installations just because a new variant exists.
        for variant in settings.get(prefix + '_modelscope_variants', {}).values():
            if row['repo'] == variant['repo'] and row['revision'] == variant['hf_revision']:
                return dict(variant, family=prefix + '-models')
    return None


def model_family(row, spec=None):
    if row.get('family') == 'image':
        return 'image-models'
    mirror = modelscope_mapping(row, spec)
    return mirror['family'] if mirror else 'models'


def model_url(row, name, env=None, *, spec=None):
    if name == 'mirror':
        from .download_mirror import VARIABLE, moved
        official = (next((s['url'] for s in row['sources'] if s['id'] in ('official', 'hf-mirror')), '') if row.get('family') == 'image'
                    else model_url(row, 'official', env, spec=spec))
        url = moved((os.environ if env is None else env).get(VARIABLE), official)
        if url is None:
            raise ValueError('There is no address of your own for this file')
        return url
    if row.get('family') == 'image':
        return next(s['url'] for s in row['sources'] if s['id'] == name)
    if name == 'modelscope':
        mirror = modelscope_mapping(row, spec)
        if not mirror:
            raise ValueError('No verified ModelScope mapping for this model revision')
        return (source_url(mirror['family'], name, env) + '/api/v1/models/' + quote(mirror['repo'], safe='/') +
                '/repo?' + urlencode({'Revision': mirror['revision'], 'FilePath': mirror.get('file', row['file'])}))
    return (source_url('models', name, env) + '/' + quote(row['repo'], safe='/') +
            '/resolve/' + quote(row['revision'], safe='') + '/' + quote(row.get('remote_file', row['file']), safe='/'))


def model_urls(network, row, env=None, *, spec=None):
    from .model_places import current
    row = current(network, row, env, spec=spec)
    family = model_family(row, spec)
    # Plans made before ModelScope support keep their existing HF ordering.
    if family != 'image-models' and family not in network.get('sources', {}):
        family = 'models'
    names = ['official'] if network.get('mode') == 'official' or row.get('official_only') else ordered(network, family)
    # A file FreeVideo hosts itself on ModelScope (its row names the copy; the SHA-256 is the same) is tried there too
    # by a plan made before that family was ranked, after the Hugging Face sources (sampling tables, 12-20).
    if (family == 'models' and 'modelscope' not in names and network.get('mode') != 'official' and not row.get('official_only')
            and isinstance(row.get('modelscope'), dict) and modelscope_mapping(row, spec)):
        names.append('modelscope')
    if family == 'image-models' and network.get('mode') != 'official' and not row.get('official_only'):
        available = {s['id'] for s in row['sources']}
        names = [n for n in names if n in available]
        names += [s['id'] for s in row['sources'] if s['id'] not in names]
    from .download_mirror import first
    return first(network, row, [(name, model_url(row, name, env, spec=spec)) for name in names])


def curl_config(url, headers=()):
    def quote(value):
        if any(c in str(value) for c in ('\n', '\r', '\x00')):
            raise ValueError('Invalid newline in network configuration')
        return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"') + '"'
    return ('url = ' + quote(url) + '\n' + ''.join('header = ' + quote(h) + '\n' for h in headers)).encode()


class CurlUnavailable(RuntimeError):
    """This computer has no curl that starts. `looked`: what each one answered, without folders."""
    def __init__(self, message, looked):
        super().__init__(message)
        self.looked = looked


def curl_command(timeout, env=None):
    executable = curl_executable(env)
    if executable is None:
        looked = [dict(origin='path', status='CURL_NOT_FOUND')]
        if windows():
            from .curl_windows import inspect, looked_at
            looked = looked_at(inspect(env))
        raise CurlUnavailable(missing_curl_message(env), looked)
    command = [executable, '--config', '-', '--silent', '--show-error', '--no-location-trusted', '--location',
            '--max-redirs', '5', '--fail', '--proto', '=https,http', '--proto-redir', '=https,http',
            '--connect-timeout', str(timeout), '--user-agent', 'FreeVideo-Setup/1']
    command += curl_ca_arguments(executable, env)
    if '--proxy-cacert' not in command and (env or {}).get('FREEVIDEO_CURL_PROXY_CA'):
        command += ['--proxy-cacert', env['FREEVIDEO_CURL_PROXY_CA']]
    if (env or {}).get('FREEVIDEO_PROXY_ROUTE') == 'direct':
        command += ['--proxy', '', '--noproxy', '*']
    return command


# Windows curl (Schannel) refuses a server whose certificate it could not check for revocation: the
# network blocks the revocation list or the OCSP responder. Only these two errors, on curl's own
# Schannel error line (no host name is in it), never another TLS error. A curl that has no name for
# the code prints it alone in brackets, as "Unknown error (0x80092012)".
REVOCATION_UNKNOWN = re.compile(r'^curl: \(35\) schannel: .*?(?:\bCRYPT_E_NO_REVOCATION_CHECK\b|'
                                r'\bCRYPT_E_REVOCATION_OFFLINE\b|\(0x8009201[23]\))', re.M)
# With this option Schannel goes on when the revocation status cannot be learned; the certificate,
# its chain and the host name are still checked, and a certificate known to be revoked still fails.
REVOKE_BEST_EFFORT = '--ssl-revoke-best-effort'
REVOKE_BEST_EFFORT_SINCE = (7, 70)


def revoke_best_effort_supported(executable, env=None):
    """Whether this curl takes REVOKE_BEST_EFFORT: Windows curl from 7.70 on."""
    if not windows():
        return False
    from .curl_windows import probe
    found = re.match(r'(\d+)\.(\d+)', str(probe(Path(executable), dict(os.environ if env is None else env)).get('version') or ''))
    return bool(found) and (int(found[1]), int(found[2])) >= REVOKE_BEST_EFFORT_SINCE


def curl_process(command, **kwargs):
    # Match discovery's environment: the frozen GUI's DLL directory can break
    # otherwise healthy external curl binaries (including Git's copy).
    try:
        with external_python():
            return execution_paths.popen(command, **kwargs, **hidden_console())
    except OSError as error:
        if not windows():
            raise
        code = 'CURL_START_DENIED' if isinstance(error, PermissionError) else 'CURL_START_FAILED'
        raise CurlUnavailable('[%s] curl could not start; exception=%s, winerror=%s, errno=%s. '
                              'Retry installation or export the report.' %
                              (code, type(error).__name__, getattr(error, 'winerror', None), error.errno),
                              [dict(origin='start', status=code, winerror=getattr(error, 'winerror', None))]) from error


def sample(url, timeout=5, limit=SAMPLE_BYTES, *, ranged=True, env=None, headers=()):
    """Read at most limit bytes; a hard deadline bounds DNS and slow reads."""
    try:
        return _curl_sample(url, timeout, limit, ranged=ranged, env=env, headers=headers)
    except CurlUnavailable:
        prefix, result = _python_sample(url, timeout, limit, timeout, ranged=ranged, env=env, headers=headers)
        if result['stop_reason'] == 'time-limit':
            raise RuntimeError('HTTP probe failed (too slow)')
        return prefix, result['seconds']


def _python_sample(url, timeout, limit, whole, duration=None, *, ranged=True, env=None, headers=(), follow=True, kept=None):
    """What a sample with curl gives, by Python's own HTTPS, where no curl starts: downloads come that way there too.
    It takes `whole` seconds at most, its body `duration`. Python's own limit is for each address and each read, and none for
    the name, so the request has a thread of its own, which is left alone once the time is over."""
    from . import python_fetch
    came, over, started = SimpleQueue(), threading.Event(), time.monotonic()

    def look():
        try:
            with python_fetch.begin(url, env=proxy_environment(env), headers=headers, timeout=timeout,
                                    limit=limit if ranged else None, follow=follow) as answer:
                rest, size = limit, 1
                while rest and not over.is_set():
                    block = answer.read1(min(size, rest))
                    came.put((time.monotonic(), block, None))
                    if not block:
                        break
                    rest, size = rest - len(block), 64 * 1024
        except Exception as error:
            came.put((time.monotonic(), b'', error))
    threading.Thread(target=look, name='freevideo-look-at-source', daemon=True).start()
    prefix, count, first, body_started, last_body, ends, stopped = b'', 0, 0, started, started, started + whole, 'byte-limit'
    try:
        while count < limit:
            left = ends - time.monotonic()
            try:
                if left <= 0:
                    raise Empty
                at, block, error = came.get(timeout=left)
            except Empty:
                stopped = 'time-limit'
                break
            if isinstance(error, TimeoutError) and count:
                stopped = 'time-limit'
                break
            if error is not None:
                raise RuntimeError('HTTP probe failed (%s)' % _why(error)) from error
            if not block:
                stopped = 'eof'
                break
            if not count:
                first, body_started = len(block), at
                ends = min(ends, at + duration) if duration else ends
            count, last_body = count + len(block), at
            if len(prefix) < (kept or limit):
                prefix += block[:(kept or limit) - len(prefix)]
    finally:
        over.set()
    if not prefix:
        raise RuntimeError('HTTP probe failed (%s)' % ('too slow' if stopped == 'time-limit' else 'no answer'))
    finished = time.monotonic()
    return prefix, _speed(count, first, started, body_started, last_body, finished, finished, duration or whole, stopped)


def _why(error):
    """What went wrong, without an address: 'HTTP 404', 'SSLCertVerificationError 1'."""
    cause = error.__cause__
    if cause is None:
        return str(error) if str(error).startswith('HTTP ') else type(error).__name__
    cause = cause.reason if isinstance(getattr(cause, 'reason', None), Exception) else cause
    return type(cause).__name__ + (' %s' % cause.errno if isinstance(getattr(cause, 'errno', None), int) else '')


def _speed(count, first, started, body_started, last_body, ended, finished, duration, stopped):
    seconds, measured = max(0., ended - body_started), count - first
    # Tiny files/bursts establish connectivity but cannot rank bandwidth.
    reliable = measured >= 256 * 1024 and (seconds >= .2 or measured >= 4 * 2**20)
    return dict(bytes=count, startup_seconds=body_started-started, ttfb_seconds=body_started-started,
        transfer_seconds=seconds, seconds=finished-started, measured_bytes=measured,
        bytes_per_second=measured / max(.001, seconds) if reliable else None,
        body_stalled=ended-last_body > max(.5, duration/2),
        speed_measured=reliable, stop_reason=stopped,
        scope='Bounded single-connection HTTP body transfer; startup excluded; SDK/Xet concurrency not measured')


def _curl_sample(url, timeout, limit, *, ranged, env, headers):
    command = curl_command(timeout, env) + ['--max-time', str(timeout)]
    if url.startswith('https://'):
        command += ['--proto-redir', '=https']
    if ranged:
        command += ['--range', '0-' + str(limit - 1)]
    config = curl_config(url, headers)
    started = time.monotonic()
    process = curl_process(command, env=proxy_environment(env), stdin=subprocess.PIPE,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        process.stdin.write(config)
        process.stdin.close()
        data = process.stdout.read(limit)
        bounded = len(data) == limit
        if bounded and process.poll() is None:
            process.terminate()
        code = process.wait(timeout=timeout + 2)
        if (code and not bounded) or not data:
            raise RuntimeError('HTTP probe failed (curl %s)' % code)
        return data, time.monotonic() - started
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdout.close()


class _RevocationUnknown(RuntimeError):
    pass


def speed_sample(url, timeout=5, limit=SPEED_SAMPLE_BYTES, duration=SPEED_SAMPLE_SECONDS, *, env=None, headers=(),
                 follow=True):
    """_sample_speed, tried once more without a revocation answer where a download would be (REVOCATION_UNKNOWN):
    networks that block the revocation servers otherwise leave every sample on Windows unmeasured."""
    try:
        return _sample_speed(url, timeout, limit, duration, env=env, headers=headers, follow=follow)
    except _RevocationUnknown:
        return _sample_speed(url, timeout, limit, duration, env=env, headers=headers, follow=follow, revocation=True)
    except CurlUnavailable:
        return _python_sample(url, timeout, limit, timeout + duration, duration, env=env, headers=headers, follow=follow, kept=64 * 1024)


def _sample_speed(url, timeout=5, limit=SPEED_SAMPLE_BYTES, duration=SPEED_SAMPLE_SECONDS, *, env=None, headers=(),
                  follow=True, revocation=False):
    """Time a bounded body transfer separately from connection/redirect startup.

    Retain only the first chunk for content validation. Curl bounds startup;
    a timer also ends a stalled body without relying on another byte arriving.
    A time/byte-limited sample is intentional, a disconnected transfer is not.
    """
    command = curl_command(timeout, env) + ['--no-buffer', '--max-time', str(timeout + duration),
                                       '--range', '0-' + str(limit - 1)]
    if url.startswith('https://'):
        command += ['--proto-redir', '=https']
    if not follow:
        command += ['--max-redirs', '0']   # `url` is already where redirects lead (a caller's checked resolve_url)
    if revocation:
        command.append(REVOKE_BEST_EFFORT)
    started = time.monotonic()
    # curl's error is one short line (--silent --show-error): read once it has ended, it cannot fill the pipe.
    process = curl_process(command, env=proxy_environment(env), stdin=subprocess.PIPE,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    timer = None
    stopped = []

    def stop(reason):
        if not stopped:
            stopped.append((reason, time.monotonic()))
        if process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass  # The process may have exited between poll and terminate.

    try:
        process.stdin.write(curl_config(url, headers))
        process.stdin.close()
        first = process.stdout.read(1)
        body_started = time.monotonic()
        prefix = first
        count = len(first)
        last_body = body_started
        timer = threading.Timer(duration, stop, args=('time-limit',))
        timer.daemon = True
        timer.start()
        while count < limit:
            block = process.stdout.read(min(64 * 1024, limit - count))
            if not block:
                break
            count += len(block)
            if len(prefix) < 64 * 1024:
                prefix += block[:64 * 1024-len(prefix)]
            last_body = time.monotonic()
        finished = time.monotonic()
        if count == limit:
            stop('byte-limit')
        code = process.wait(timeout=2)
        if not prefix or (code and not stopped and code != 28):
            if (code == 35 and not revocation
                    and REVOCATION_UNKNOWN.search(process.stderr.read(8192).decode('utf-8', errors='replace'))
                    and revoke_best_effort_supported(command[0], proxy_environment(env))):
                raise _RevocationUnknown('HTTP speed probe failed (curl 35, revocation status unavailable)')
            raise RuntimeError('HTTP speed probe failed (curl %s)' % code)
        ended = min(finished, stopped[0][1]) if stopped else finished
        return prefix, _speed(count, len(first), started, body_started, last_body, ended, finished, duration,
                              stopped[0][0] if stopped else ('deadline' if code == 28 else 'eof'))
    finally:
        if timer is not None:
            timer.cancel()
            timer.join()
        if process.poll() is None:
            process.kill()
            process.wait()
        if not process.stdin.closed:
            process.stdin.close()
        process.stdout.close()
        process.stderr.close()


def wheel_link(index, pattern, timeout, env):
    data, _ = sample(index, timeout, 2 * 2**20, ranged=False, env=env)
    links = [urljoin(index, html.unescape(value)) for value in re.findall(r'href=[\'"]([^\'"]+)', data.decode(errors='replace'))]
    matched = [link for link in links if re.search(pattern, unquote(urlsplit(link).path).rsplit('/', 1)[-1])]
    if not matched:
        raise RuntimeError('Mirror does not list the required wheel')
    return matched[-1]


def probe(family, name, spec, versions, timeout, env, *, measure_speed=False):
    base = source_url(family, name, env)
    started = time.monotonic()
    kind = 'artifact range'
    try:
        if family == 'pypi':
            url = wheel_link(base + '/packaging/', r'^packaging-26\.3-py3-none-any\.whl$', timeout, env)
        elif family.startswith('torch-'):
            _, cuda, version = family.split('-')
            target = (r'win_amd64' if versions.get('target_system') == 'Windows'
                      else r'(?:manylinux[^/]*|linux)_' + ('aarch64' if versions.get('target_machine') == 'aarch64' else 'x86_64'))
            index = base + '/' + cuda + ('/' if name in FLAT_TORCH_SOURCES else '/torch/')
            url = wheel_link(index, r'^torch-' + re.escape(version + '+' + cuda) + r'-cp312-cp312-' + target + r'\.whl$', timeout, env)
        elif family == 'models':
            settings = spec['models']
            url = model_url({'repo': settings['encoder_repo'], 'revision': settings['encoder_revision'],
                             'file': settings['encoder_file']}, name, env, spec=spec)
        elif family == 'image-models':
            from .image_gen.image_pack import rows
            url = model_url(rows()[0], name, env)
        elif family in ('vdn-models', 'edge-models', 'encoder-models'):
            settings = spec['models']
            if family == 'encoder-models':
                url = model_url({'repo': settings['encoder_repo'], 'revision': settings['encoder_revision'],
                                 'file': settings['encoder_file']}, name, env, spec=spec)
            else:
                mirror = settings[family.split('-')[0] + '_modelscope']
                url = model_url({'repo': mirror['repo'], 'revision': mirror['hf_revision'],
                                 'file': mirror['probe_file']}, name, env, spec=spec)
        elif family == 'github':
            url = versions.get('github_probe_url', versions['uv']['url']).replace(SOURCES['github']['official'], base, 1)
        elif family == 'git':
            endpoint = spec['vdn']['url'].replace(SOURCES['github']['official'], base, 1)
            kind = 'Git remote availability with effective Git configuration'
            # curl does not read Git's global/URL-scoped proxy settings. Probe
            # with Git itself, keeping custom URL credentials out of argv.
            import uuid
            remote = 'freevideo-probe-' + uuid.uuid4().hex
            settings = {'remote.' + remote + '.url': endpoint}
            # The probe measures our source, not where a rewrite rule of this computer would send it.
            settings.update([own_address(endpoint)])
            # remote.url is multivalued: reusing this checkout's origin can
            # select its existing SSH URL instead of the HTTPS URL being tested.
            # A private temporary name avoids that; carry origin's proxy policy
            # so the probe still matches the subsequent dependency fetch.
            origin_proxy = execution_paths.run(['git', 'config', '--get', 'remote.origin.proxy'], env=env,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3, **hidden_console())
            if origin_proxy.returncode == 0:
                settings['remote.' + remote + '.proxy'] = subprocess_output.decode_output(origin_proxy.stdout).rstrip('\r\n')
            elif origin_proxy.returncode != 1:
                raise RuntimeError('Git proxy configuration could not be read')
            git_env = proxy.git_environment(env, settings)
            git_env['GIT_TERMINAL_PROMPT'] = '0'
            from . import processes
            result = processes.run(['git', 'ls-remote', '--exit-code', remote, 'HEAD'],
                env=git_env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout, supervise=True)
            if result.returncode or not re.match(rb'[0-9a-f]{40,64}\s+HEAD', result.stdout):
                raise RuntimeError('Git connection probe failed')
            seconds = time.monotonic() - started
            return dict(id=name, ok=True, seconds=seconds, probe_seconds=seconds, bytes=len(result.stdout), scope=kind)
        else:
            component = versions['cuda_toolkits']['13.0']['components']['cuda_cudart']
            url = base + '/' + component['relative_path']
        headers = ()
        if (family in ('models', 'vdn-models', 'edge-models', 'encoder-models', 'image-models') and name == 'official'
                and urlsplit(url).scheme == 'https' and urlsplit(url).netloc == 'huggingface.co'):
            token = env.get('HF_TOKEN') or env.get('HUGGING_FACE_HUB_TOKEN')
            if token:
                # curl drops Authorization across redirect hosts; never use
                # --location-trusted. The secret is passed through stdin.
                headers = ('Authorization: Bearer ' + token,)
        measurement = None
        if measure_speed:
            data, measurement = speed_sample(url, timeout, env=env, headers=headers)
            seconds = measurement['seconds']
        else:
            data, seconds = sample(url, timeout, env=env, **({'headers': headers} if headers else {}))
        if family in ('pypi', 'github', 'cuda') or family.startswith('torch-'):
            if not data.startswith((b'PK', b'\x1f\x8b', b'\xfd7zXZ')):
                raise RuntimeError('Source returned a page instead of an archive')
        elif len(data) < 8 or int.from_bytes(data[:8], 'little') > 100 * 2**20:
            raise RuntimeError('Source did not return the pinned safetensors file')
        result = {'id': name, 'ok': True, 'seconds': seconds, 'probe_seconds': time.monotonic() - started,
                  'bytes': len(data), 'bytes_per_second': len(data) / max(.001, seconds), 'scope': kind}
        if measurement is not None:
            result.update(measurement)
        return result
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        # Do not persist URLs, proxy errors, access tokens or redirect queries.
        return {'id': name, 'ok': False, 'probe_seconds': time.monotonic() - started,
                'error': str(error) if isinstance(error, RuntimeError) else type(error).__name__, 'scope': kind}


def probe_score(row, family):
    """Expected bounded transfer rate, including startup and observed stalls."""
    if not row.get('ok'):
        return 0.
    latency = row.get('ttfb_seconds', row.get('startup_seconds', row.get('seconds', 0.))) or 0.
    if not isinstance(latency, (int, float)) or not math.isfinite(latency):
        latency = 0.
    latency = max(0., latency)
    if family == 'git':
        return 1. / max(.001, row.get('seconds') or .001)
    rate = row.get('bytes_per_second')
    if (row.get('speed_measured') is False or not isinstance(rate, (int, float))
            or not math.isfinite(rate) or rate <= 0):
        return 0.
    score = SPEED_SAMPLE_BYTES / (latency + SPEED_SAMPLE_BYTES/rate)
    return score * (.2 if row.get('body_stalled') else 1.)


def plan(spec, versions, layout='unified', *, mode='auto', timeout=5, offline=False, env=None,
         model_only=False, measure_speed=True, progress=None, proxy_mode='auto', git_available=True, only=None):
    from .environments import environment_spec, environment_names
    env = proxy_environment(env)
    started = time.monotonic()
    if proxy_mode not in proxy.MODES:
        raise ValueError('Unknown download connection mode')
    proxy_configured = proxy.configured(env)
    git_keys = [] if offline or model_only or not git_available else proxy.git_proxy_keys(env)
    families = ['pypi', 'models', 'vdn-models', 'image-models', 'github', 'git', 'cuda']
    if spec['models'].get('encoder_modelscope'):
        families.insert(2, 'encoder-models')
    if spec['models'].get('edge_modelscope'):
        families.insert(3, 'edge-models')
    if versions.get('target_system') in ('Windows', 'Darwin'):
        families.remove('cuda')
    for name in (() if versions.get('target_system') == 'Darwin' else environment_names(layout)):
        role = environment_spec(name, versions.get('target_system'), versions.get('target_machine'))
        family = 'torch-' + role['cuda'] + '-' + role['torch'][0].split('==')[1]
        if family not in families:
            families.append(family)
    if model_only:
        families=[family for family in families if family in ('models','encoder-models','vdn-models','edge-models','image-models')]
    if only is not None:
        families = [family for family in families if family in only]
    selections, jobs = {}, []
    arm_torch = versions.get('target_system') == 'Windows' and versions.get('target_machine') == 'arm64'
    for family in families:
        group = 'torch' if family.startswith('torch-') else 'github' if family == 'git' else family
        if arm_torch and group == 'torch':
            # Windows on Arm takes the torch family from NVIDIA's index, named in each wheel row; nothing to measure.
            selections[family] = []
            continue
        names = ['official'] if mode == 'official' else list(SOURCES[group])
        if group == 'torch' and versions.get('target_system') != 'Windows':
            names = [name for name in names if name not in FLAT_TORCH_SOURCES]
        if mode != 'official' and configured_source(group, env):
            names.insert(0, 'user')
        selections[family] = []
        routes = proxy.routes(env, git=family == 'git' and git_available, mode=proxy_mode)
        jobs += [(family, name, route) for name in names for route in routes]
    # Without a usable Git, any `git` on PATH may be Apple's tool launcher,
    # which opens an installation dialog when run. Leave those sources unmeasured.
    skipped = [job for job in jobs if job[0] == 'git' and not git_available and not offline]
    if skipped:
        jobs = [job for job in jobs if job not in skipped]
        for family, name, route in skipped:
            selections[family].append({'id': name, 'route': route, 'ok': None, 'score': 0, 'scope': 'Git not available yet; not measured'})
    if offline:
        for family, name, route in jobs:
            selections[family].append({'id': name, 'route': route, 'ok': None, 'scope': 'Offline fixture; not measured'})
    else:
        if progress:
            progress(dict(done=0, total=len(jobs)))
        # Bound parallel traffic and memory. Measure real body bytes, keeping
        # first-byte latency separate from throughput; no regional assumptions.
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = {pool.submit(probe, family, name, spec, versions, timeout,
                proxy.direct(env, git=family == 'git', keys=git_keys) if route == 'direct' else proxy.environment(env, route, git=family == 'git'),
                measure_speed=measure_speed): (family, name, route) for family, name, route in jobs}
            for index, future in enumerate(as_completed(futures), 1):
                family, name, route = futures[future]
                result = dict(future.result(), route=route)
                result['score'] = probe_score(result, family)
                selections[family].append(result)
                if progress:
                    progress(dict(done=index, total=len(jobs), family=family, source=name, route=route))
        for family, rows in selections.items():
            rows.sort(key=lambda r: (not r['ok'], -r['score'],
                r.get('ttfb_seconds', r.get('seconds', float('inf'))), r['id'], r['route']))
    return {'schema_version': 3, 'mode': mode, 'proxy_mode': proxy_mode,
            'proxy_variables': [k for k in PROXY_KEYS if env.get(k)],
            'proxy_configured': proxy_configured,
            'git_proxy_configured': bool(git_keys or env.get('GIT_PROXY_COMMAND')),
            'proxy_policy': 'Per-download connection mode; system proxy settings unchanged',
            'timeout_seconds': timeout, 'sources': selections, 'probe_seconds': time.monotonic() - started,
            'scope': 'Concurrent bounded samples: connectivity, first-byte latency and body transfer. No location lookup; pinned files unchanged.'}


def installed_plan(env=None):
    env = os.environ if env is None else env
    path = env.get('FREEVIDEO_NETWORK_PLAN')
    return json.loads(Path(path).read_text(encoding='utf-8')).get('network', {}) if path else {}


def ordered(network, family):
    rows = network.get('sources', {}).get(family)
    names=list(dict.fromkeys(row['id'] for row in rows)) if rows else ['official']
    if family in ('github', 'git'):
        # What an earlier version measured and saved may name a mirror that is no longer used.
        names = [name for name in names if name == 'user' or name in SOURCES['github']] or ['official']
    from .download_settings import order
    names = order(network,family,names)
    failed = {r['id'] for r in (rows or []) if r.get('last_transfer_success') is False}
    return sorted(names, key=lambda name: name in failed)


def source_health(network, family, name, success):
    rows = network.get('sources', {}).get(family, [])
    selected = [r for r in rows if r['id'] == name]
    for row in selected:
        row['last_transfer_success'] = success
    others = [r for r in rows if r['id'] != name]
    rows[:] = selected + others if success else others + selected


def route_order(network, family, name, env=None):
    from .download_settings import current
    preferences = current(network)
    mode = preferences['proxy_mode']
    allowed = proxy.routes(env, git=family == 'git', mode=mode)
    rows = [r for r in network.get('sources', {}).get(family, []) if r['id'] == name]
    measured = preferences.get('probe', {})
    if (time.time()-measured.get('measured_at', 0) < 86400 and
            measured.get('proxy_mode', 'auto') == mode):
        rows = [r for r in measured.get('sources', {}).get(family, [])
                if r.get('id') == name and r.get('ok')] + rows
    preferred = [r['last_successful_route'] for r in rows if r.get('last_successful_route') in allowed]
    tested = [r['route'] for r in rows if r.get('route') in allowed]
    return list(dict.fromkeys(preferred + tested + allowed))


def route_health(network, family, name, route):
    for row in network.get('sources', {}).get(family, []):
        if row['id'] == name:
            row['last_successful_route'] = route


def route_environment(network, family, name, env=None, route=None):
    allowed = route_order(network, family, name, env)
    selected = route if route in allowed else allowed[0]
    return proxy.environment(env, selected, git=family == 'git')


def urls(network, family, original, env=None):
    origin = SOURCES[family]['official']
    if not original.startswith(origin + '/'):
        return [('original', original)]
    path = original[len(origin):]
    return [(name, source_url(family, name, env) + path)
            for name in ordered(network, family)]


def pinned_urls(network, url, env=None):
    """[(source, address)] for one GitHub file whose SHA-256 is known: GitHub, a copy on a large public host, then the relays;
    the copy first where the package mirrors answered better than their official source."""
    rows = urls(network, 'github', url, env)
    if network.get('mode') == 'official':
        return rows
    release = url.partition('/git-for-windows/git/releases/download/')[2]
    copies = [('modelscope', OWN_COPIES[url])] if url in OWN_COPIES else [('npmmirror', GIT_MIRROR + release)] if release else []
    rows = copies + rows if ordered(network, 'pypi')[0] not in ('official', 'user') else rows + copies
    return rows + [(name, relay + url) for name, relay in RELAYS.items()]


def event(network, **details):
    row = dict(event='network', epoch=time.time(), **details)
    if network.get('download_settings_path'):
        from .download_notes import heard
        heard(network, row)
    if network.get('event_callback'):
        network['event_callback'](row)
    elif not network.get('quiet'):
        sys.stdout.write(json.dumps(row) + '\n')
        sys.stdout.flush()
    path = network.get('events_path') or os.environ.get('FREEVIDEO_NETWORK_EVENTS')
    if path:
        # One bounded line per attempt, no URLs or credentials.
        with Path(path).open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(row) + '\n')


def retryable(message):
    from .environment_aside import not_cleared
    if not_cleared(message):
        return False            # this computer kept a file: no other source changes that
    message = str(message).lower()
    return any(s in message for s in ('timed out', 'timeout', 'connection', 'could not resolve', 'failed to download',
        'failed to fetch', 'network is unreachable', 'ssl', 'tls', 'http status', 'status code',
        'requested url returned error', 'no solution found', 'no matching distribution', 'could not find a version',
        'rpc failed', 'early eof', 'unable to access', 'remote end hung up', 'couldn\'t connect', 'proxy',
        'too slow', 'empty reply from server', 'recv failure', 'send failure', 'transfer closed'))


# Git translates its own messages ("fatal: unable to access") into the system language, and the words above are
# English. These two settings choose English messages only, for the Git processes FreeVideo starts: LC_MESSAGES covers
# a system language set by LANG, LANGUAGE one set by LC_ALL. Character encoding and the user's own settings stay as
# they are.
GIT_ENGLISH = {'LC_MESSAGES': 'C', 'LANGUAGE': 'en'}


def connection_failure(message):
    return retryable(message) and not any(s in str(message).lower() for s in
        ('no solution found', 'no matching distribution', 'could not find a version'))


class PackageSourcesError(RuntimeError):
    """A package install failed on every retained source.

    The old error only named the package family, which made a setup report
    impossible to act on.  Keep the structured attempts on the exception so
    callers can render them locally while the message remains short enough for
    the launcher UI.
    """

    def __init__(self, family, attempts):
        self.family = family
        self.attempts = [dict(row) for row in attempts]
        self.package_attempts = self.attempts
        message = 'All package sources failed for %s. Check your network or connection mode in Downloads.' % family
        super().__init__(message + sources_text(self.attempts))


# Every source answered that no set of versions satisfies the requirements: the versions themselves do not
# fit this computer (a package without a build for it, or two pins that disagree), so another source or the
# network cannot help. The error names the packages and keeps the package manager's reason.
RESOLUTION_MESSAGE = 'Required packages cannot be installed on this computer'


class PackageResolutionError(PackageSourcesError):
    """No set of package versions fits this computer; every source tried gave the same answer."""

    def __init__(self, family, attempts, reason):
        super().__init__(family, attempts)
        self.reason = reason
        self.packages = resolution_packages(reason)
        message = '%s: %s.' % (RESOLUTION_MESSAGE, ', '.join(self.packages)) if self.packages else RESOLUTION_MESSAGE + '.'
        self.args = (message + ('\nReason: ' + reason if reason else '') + sources_text(self.attempts),)


def resolution_reason(text):
    """uv's explanation after "No solution found when resolving dependencies:" (pip's ResolutionImpossible
    line otherwise) on one redacted line, without hints; '' when the output is not a resolution failure."""
    text = _ANSI_ESCAPE.sub('', str(text or ''))
    found = re.search(r'No solution found when resolving dependencies[^:\n]*:[ \t]*\n?(.*)', text, re.S)
    if found:
        body = re.split(r'\n\s*(?:hint|help|warning):|\n(?:Failed step|Retained step log|Full step output|Stopped):', found[1])[0]
    else:
        found = re.search(r'ResolutionImpossible[^\n]*', text)
        if not found:
            return ''
        body = found[0]
    body = re.sub(r'[\u2500-\u257f\u25b6\u00d7]+', ' ', _redact(body))
    return re.sub(r'\s+', ' ', body).strip()[:600]


def resolution_packages(reason):
    """The packages a resolution failure names with a version, in order, FreeVideo's own engine left out."""
    names = []
    # uv writes a requirement's markers in braces (triton-windows{sys_platform == 'win32'}==3.7.1); they are not packages.
    plain = re.sub(r'\{[^{}]*\}', '', reason)
    for name in re.findall(r'(?<![\w.-])([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*(?:===|==|>=|<=|~=|!=|<|>)\s*[\w*]', plain):
        name = re.sub(r'[-_.]+', '-', name).lower()
        if name not in names and name != 'freevideo-engine':
            names.append(name)
    return names[:6]


_ANSI_ESCAPE = re.compile(r'\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])')


_URL_SIGN_IN = re.compile(r'(?i)\b([a-z][a-z0-9+.-]*://)[^\s/\x27\x22]+@')
# The second branch takes the rest of a run that holds no sign-in, so no later place in it is tried again:
# no sign-in could be found from one. Without it, a long run of "(" took the square of its length.
_PROXY_SIGN_IN = re.compile(r'(?<![^\s\x27\x22(=,;])(?:[^\s/:@\x27\x22]+:[^\s/\x27\x22]*@(?=[A-Za-z0-9[])()'
                            r'|[^\s/:@\x27\x22]+(?::[^\s/\x27\x22]*)?)')
# An address's query. It may be missing, so an address without one is read once and left as it is.
_QUERY = re.compile(r'(?i)(https?://[^\s?\x27\x22]+)(?:\?[^\s\x27\x22]+)?')


def _proxy_sign_in_removed(value):
    return _PROXY_SIGN_IN.sub(lambda match: match.group(0) if match.group(1) is None else '<REDACTED>@', value)


def _redacted_words(line):
    """A word that holds "<REDACTED>" as that alone (one pattern for it took the square of a long word)."""
    return re.sub(r'\S+', lambda word: '<REDACTED>' if '<REDACTED>' in word.group(0) else word.group(0), line)


def _redact(value):
    """Report-safe text: no credentials, email addresses, URL parameters, tokens or local paths."""
    if isinstance(value, bytes):
        value = value.decode('utf-8', errors='replace')
    value = _ANSI_ESCAPE.sub('', str(value)).replace('\x00', '')
    # An address keeps the path report_addresses keeps (on a repository host only FreeVideo's own
    # repositories), with no query or fragment; its user and password go below.
    value = report_addresses.sub_addresses(report_addresses.URL, report_addresses.record, value)
    # User information in any URL (https, socks5, a token alone before @), up to
    # the last @ before the host, so a password holding an @ goes as a whole.
    value = report_addresses.sub_addresses(_URL_SIGN_IN, r'\1<REDACTED>@', value)
    # A proxy written without a scheme: user:password@host[:port].
    value = _proxy_sign_in_removed(value)
    # Query strings routinely carry signed URLs and access tokens.
    value = _QUERY.sub(r'\1', value)
    # Any authorization value, not only a token-shaped one; then an email address on its own.
    value = AUTHORIZATION.sub(r'\1\2\3<REDACTED>', value)
    value = EMAIL.sub('<REDACTED>', value)
    value = re.sub(r'(?i)(\b(?:Bearer|Basic)\s+)[A-Za-z0-9._~+/=-]+', r'\1<REDACTED>', value)
    # Hugging Face, GitHub and API keys, wherever they appear (a URL path, a header).
    value = re.sub(r'\b(?:hf_|fvp_|sk-|gh[pousr]_|github_pat_)[A-Za-z0-9_-]{8,}\b', '<REDACTED>', value)
    value = re.sub(r'(?i)(\b[\w-]{0,64}(?:token|password|secret|api[_-]?key)\s*[=:]\s*)[^\s,;&]+',
                   r'\1<REDACTED>', value)
    # Keep a stable path marker without exposing usernames, drives, shares or
    # mounts; spaces, UNC and \\?\ paths included, as in a diagnostic report.
    # A marker already in place stays as it is, so redacting twice changes nothing.
    return ABSOLUTE_PATH.sub(_path_match, value)


def _path_match(match):
    # The rest of a URL whose token was removed (``.../<REDACTED>/file``).
    if match.string.endswith('<REDACTED>', 0, match.start()) and not re.search(r'[\\/]', match.group(0)[1:]):
        return match.group(0)
    return path_match(match)


def _package_failure(error):
    """Return a bounded, report-safe package error detail.

    Package managers frequently echo index URLs and environment-derived
    credentials.  Preserve useful stderr while removing credentials, bearer
    tokens and machine-specific absolute paths before it reaches events or a
    shared diagnostic report.
    """
    value = _redact(getattr(error, 'stderr', None) or getattr(error, 'stdout', None) or str(error))
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    detail = '\n'.join(lines[-12:])[-4096:] if lines else 'no package-manager output'
    summary = next((line for line in lines if line), detail).strip()[:320]
    return detail, summary


# What each source returned when a download fails on every source: Git sources,
# the Python runtime, packages and files. One short, redacted line per source
# and route keeps a report actionable (network, proxy, certificate, security
# software or disk) without the full command output.
SOURCE_LINES = 8
SOURCES_TRIED = '\nSources tried:'
# uv ends its line with the system's number: a full disk on Windows, and on Linux a host that is down.
DISK_CODE = r'(?<!Host is down \()os error 112\b'

# Checked in order on each output line; the last line that names a cause wins.
FAILURE_CLASSES = (
    ('disk-full', r'no space left on device|winerror 112\b|disk (?:is )?full|not enough space on the disk|磁盘空间不足|errno 28\b|' + DISK_CODE),
    # A word of its own: a host name that holds it (a mirror named like ghproxy) says nothing about a proxy.
    ('proxy', r'(?<![A-Za-z0-9.-])proxy|\b407\b'),
    ('dns', r'could not resolve|name or service not known|nodename nor servname|getaddrinfo|dns error|'
            r'failed to lookup address|name resolution|no such host|(?:winerror|os error) 11001\b'),
    ('timeout', r'timed out|timeout|operation too slow|(?:winerror|os error) 10060\b'),
    ('refused', r'connection refused|actively refused|(?:winerror|os error) 10061\b|econnrefused'),
    ('unreachable', r'network is unreachable|no route to host|host is unreachable|(?:winerror|os error) (?:1005[01]|10065)\b'),
    ('reset', r'connection (?:was )?reset|reset by peer|(?:winerror|os error) 10054\b|forcibly closed|remote end hung up|early eof|'
              r'unexpected eof|rpc failed|ssl_error_syscall|connection (?:was )?(?:closed|aborted)'),
    ('tls', r'certificate|ssl|tls|schannel|secure channel|handshake|sec_e_|crypt_e_'),
    ('connect', r"failed to connect|couldn't connect|could not connect|unable to connect|connect error|\(connect\)"),
    ('access-denied', r'access is denied|permission denied|operation not permitted|winerror 5\b|winerror 225\b|virus'),
    ('http', r'(?:returned error|status(?: code)?|http status [a-z ]+error)\D{0,4}\(?[1-5]\d\d\b'),
)
# What Windows answers about this computer's own files, by its number: the words beside it are in the system language
# (uv: "... (os error 5)"), and the path on the same line can hold a word of the table above (ssl, proxy). Windows only:
# elsewhere 5 is a disk that failed, 32 a closed pipe and 112 a host that is down.
_WINDOWS_FILE_CLASSES = {5: 'access-denied', 32: 'file-in-use', 112: 'disk-full', 225: 'access-denied'}
_WINDOWS_ERROR = re.compile(r'\b(?:os error|winerror) (\d+)\b', re.I)
_CURL_CLASSES = dict([*((code, 'tls') for code in (35, 51, 53, 54, 58, 59, 60, 64, 66, 77, 80, 82, 83, 90, 91)),
                      *((code, 'reset') for code in (16, 18, 52, 55, 56, 92, 95)),
                      (5, 'proxy'), (97, 'proxy'), (6, 'dns'), (7, 'connect'), (28, 'timeout'), (22, 'http'),
                      (23, 'write'), (47, 'redirect'), (63, 'size')])
# download_here's own reasons for stopping a transfer.
_REASON_CLASSES = {'no-progress': 'no-progress', 'slow-transfer': 'slow', 'faster-source': 'faster-source',
                   'integrity-mismatch': 'integrity', 'response-size-exceeded': 'size',
                   'web-page': 'web-page', 'incomplete-answer': 'incomplete', 'curl-unavailable': 'download-tool',
                   'source-does-not-support-range': 'no-resume', 'redirect-refused': 'redirect'}


def _host(address):
    """The host alone: never the user information, path or query of a URL."""
    try:
        return (urlsplit(str(address)).hostname or '')[:80]
    except ValueError:
        return ''


def source_host(family, name, env=None):
    try:
        return _host(source_url(family, name, env))
    except (KeyError, ValueError):
        return _host(PYTHON_MIRRORS[name]) if family == 'github' and name in PYTHON_MIRRORS else ''


def exit_code(error):
    """A failed command's exit code: its own, or the one a failed setup step names."""
    if not isinstance(error, str) and getattr(error, 'returncode', None) is not None:
        return error.returncode
    found = re.match(r'(?:[\w.]+: )?Failed step: [^\n]*\(exit code (-?\d+)\)', str(error))
    return int(found[1]) if found else None


def _windows_errors(text):
    """The numbers in _WINDOWS_FILE_CLASSES that Windows gave in text, in order; none on another system."""
    if not is_windows():
        return []
    return [code for code in map(int, _WINDOWS_ERROR.findall(text)) if code in _WINDOWS_FILE_CLASSES]


def failure_reason(error):
    """(class, one short redacted line) for a failed source attempt."""
    text = error if isinstance(error, str) else (getattr(error, 'stderr', None) or getattr(error, 'stdout', None) or str(error))
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode('utf-8', errors='replace')
    head, _, output = str(text).partition('\n\nFull step output:\n')
    lines = [line.strip() for line in _redact(output or head).splitlines() if line.strip()]
    returncode = exit_code(error)
    # A word that held a credential or a variable's value goes as a whole.
    lines = [_redacted_words(line) for line in lines]
    for line in reversed(lines):
        codes = _windows_errors(line)
        if codes:
            return _WINDOWS_FILE_CLASSES[codes[-1]], line[:160]
        for name, pattern in FAILURE_CLASSES:
            if re.search(pattern, line, re.I):
                return name, line[:160]
    plain_lines = [line for line in lines if not re.match(r'(?:Failed step|Retained step log|Full step output|Stopped):', line)]
    return ('exit' if returncode not in (None, 0) else 'other'), (plain_lines[-1][:160] if plain_lines else '')


def _source_row(source, route, host, error_class, message, seconds, code='', **extra):
    row = dict(source=source, route=route, host=host, error_class=error_class, message=message,
               elapsed_seconds=round(max(0., seconds), 1))
    if code:
        row['code'] = code
    row.update(extra)
    return row


def sources_text(rows, item=''):
    """The lines a copied error and a report carry: one per source and route tried.

    item names what was downloaded (a dependency folder's name), never a path.
    """
    lines = []
    for row in list(rows)[-SOURCE_LINES:]:
        head = '%s/%s' % (row.get('source', 'unknown'), row.get('route', 'unknown'))
        if row.get('host'):
            head += ' (%s)' % row['host']
        parts = [row.get('error_class') or 'other']
        if row.get('code'):
            parts.append(str(row['code']))
        elif row.get('returncode') not in (None, 0):
            parts.append('exit %s' % row['returncode'])
        if row.get('revocation_check') == 'best-effort':
            parts.append('retried without revocation status')
        if row.get('proxy_from') in PROXY_FROM:
            parts.append(PROXY_FROM[row['proxy_from']])
        # The time stays last: the launcher's source card reads it from there.
        parts.append('%.1f s' % float(row.get('elapsed_seconds') or 0))
        message = str(row.get('message') or '')
        lines.append('  - %s: %s' % (head, ', '.join(parts)) + (': ' + message if message else ''))
    if not lines:
        return ''
    return (SOURCES_TRIED[:-1] + (' for %s:' % item if item else ':')) + '\n' + '\n'.join(lines)


# What a failed source line says about the proxy of the route ("current connection"): where it came from, by kind.
PROXY_FROM = {'environment': 'proxy from environment variables', 'system': 'proxy from system settings',
              'chosen': 'proxy from FreeVideo settings',
              'git-config': 'proxy from Git settings'}
# A failure the client reports as a connection to the proxy itself: curl's "... via <proxy> after" and
# "connect to <proxy> port <its port>". Matched against the route's own proxies, never by a word in a host name.
_PROXY_VIA = r'\bvia \[?%s\]?(?![\w.-])|\bconnect to \[?%s\]? port %s\b'


def _proxies(env, git=False):
    """(host, port) of each proxy the route uses, for matching only; nothing of it is reported."""
    values = [v for k, v in env.items() if k.lower() in ('http_proxy', 'https_proxy', 'all_proxy') and v]
    if git:
        for key in ('http.proxy', 'https.proxy'):
            try:
                found = subprocess_output.run_external(['git', 'config', '--get', key], env=env, capture_output=True,
                                                       timeout=10)
            except (OSError, ValueError, subprocess.SubprocessError):
                continue
            if found.returncode == 0 and (found.stdout or '').strip():
                values.append(found.stdout.strip())
    out = set()
    for value in values:
        try:
            parts = urlsplit(value if '://' in value else 'http://' + value)
            if parts.hostname:
                # Without a port, curl (and Git through it) uses 1080 for every proxy except an https:// one, 443.
                out.add((parts.hostname, str(parts.port or (443 if parts.scheme == 'https' else 1080))))
        except ValueError:
            continue
    return out


def proxy_row(row, base_env, route, *, git=False):
    """A failed source row of the route through the inherited connection, with where its proxy came from (a kind only),
    and the proxy class when the failure was reaching that proxy. Other rows are returned as they are."""
    if route != 'inherited':
        return row
    kind = proxy.origin(base_env, git=git)
    if not kind:
        return row
    row['proxy_from'] = kind
    message = str(row.get('message') or '')
    route_env = proxy.environment(base_env, 'inherited', git=git)
    for host, port in _proxies(route_env, git):
        if re.search(_PROXY_VIA % (re.escape(host), re.escape(host), re.escape(port)), message, re.I):
            row['error_class'] = 'proxy'
            break
    return row


def _package_attempt(error, source, route, host='', seconds=0.):
    detail, summary = _package_failure(error)
    error_class, message = failure_reason(error)
    returncode = getattr(error, 'returncode', None)
    code = exit_code(error) if returncode is None else None
    output = getattr(error, 'stderr', None) or getattr(error, 'stdout', None) or str(error)
    reason = resolution_reason(output.decode('utf-8', errors='replace') if isinstance(output, bytes) else output)
    return _source_row(source, route, host, error_class, message, seconds, '' if code is None else 'exit %d' % code,
                       error_type=type(error).__name__, returncode=returncode, detail=detail, summary=summary,
                       **({'resolution': reason} if reason else {}))


def download_environment(environ, retry_mode='fast'):
    """Apply shared uv/pip defaults without replacing any user setting."""
    _, timeout, retries = next(row for row in DOWNLOAD_RETRY_PROFILES if row[0] == retry_mode)
    env = dict(environ)
    for key, value in (('UV_HTTP_TIMEOUT', timeout), ('UV_HTTP_RETRIES', retries),
                       ('PIP_DEFAULT_TIMEOUT', timeout), ('PIP_RETRIES', retries)):
        env.setdefault(key, value)
    return env


# Only a validation failure counts: a package or service that merely has
# "checksum" in its name must stay eligible for the slow-network retry. Keep in
# sync with fv_slow_download_failure in scripts/bootstrap_linux.sh.
_INTEGRITY_FAILURE = re.compile(
    r"\b(?:invalid|bad|wrong|incorrect|mismatched?)\s+checksums?\b"
    r"|\bchecksums?\s+(?:mismatch|error|failed|failure)\b"
    r"|\bchecksums?\s+(?:verification|validation)\s+(?:failed|failure|error)\b"
    r"|\bchecksums?\s+(?:does\s+not|doesn't|did\s+not|didn't|do\s+not|don't)\s+match\b"
    r"|\b(?:does\s+not|doesn't|did\s+not|didn't|do\s+not|don't)\s+match\s+(?:the\s+|its\s+|expected\s+)?(?:checksums?|hash(?:es)?)\b"
    r"|\bhash\s+(?:mismatch|check\s+failed|does\s+not\s+match)\b|\bhashes\s+(?:do\s+not|didn't)\s+match\b"
    r"|\bsha-?256\s+mismatch\b|\bdigest\s+mismatch\b"
    r"|\bintegrity\s+(?:check|verification)\s+failed\b")


def _download_integrity_failure(detail):
    # URL paths may contain validation words without a validation failure.
    detail = re.sub(r'https?://\S+', '', detail.lower())
    return bool(_INTEGRITY_FAILURE.search(detail))


def slow_download_failure(detail):
    """Mirror fallback is broader than permission to retry a whole slow pass."""
    return (connection_failure(detail) and not _download_integrity_failure(detail)
            # A full disk or a file taken for a virus stays so; one refused or in use (5, 32) is often let go after a while.
            and not {112, 225}.intersection(_windows_errors(detail))
            and not re.search(r'\b(?:401|403|404|410)\b', detail)
            and not any(word in detail.lower() for word in
                        ('certificate verify failed', 'certificate_verify_failed',
                         'invalid peer certificate', 'unknown issuer', 'not found',
                         'resolutionimpossible', 'failed to build', 'invalid wheel',
                         'permission denied', 'no space left on device', 'disk full',
                         'not enough space on the disk'))
            and not re.search(DISK_CODE, detail, re.I))


def _access_denied(detail):
    return bool(re.search(r'\b(?:401|403)\b', re.sub(r'https?://\S+', '', detail.lower())))


def package_environment(network, family, name, environ=None, *, route=None, retry_mode='fast'):
    env = route_environment(network, family, name, environ, route)
    env = download_environment(env, retry_mode)
    endpoint = source_url(family, name, environ)
    if family.startswith('torch-'):
        endpoint += '/' + family.split('-')[1]
    env.update(UV_DEFAULT_INDEX=endpoint, UV_INDEX_URL=endpoint, PIP_INDEX_URL=endpoint, UV_NO_CONFIG='1')
    for key in ('UV_INDEX', 'UV_EXTRA_INDEX_URL', 'PIP_EXTRA_INDEX_URL'):
        env.pop(key, None)
    if family.startswith('torch-') and name == 'nju' and not windows():
        # This mirror announces separate metadata files for the NVIDIA packages and does not have all of them (404); uv
        # believes the announcement and stops. So what PyPI has comes from there: uv asks UV_INDEX first and, with this
        # strategy, still finds the PyTorch builds here, for the constraints name them with their +cuXXX label, which no
        # package on PyPI has. Windows installs none of the NVIDIA packages.
        env.update(UV_INDEX=pypi_index(network, environ), UV_INDEX_STRATEGY='unsafe-best-match')
    return env


def pypi_index(network, environ=None):
    """The PyPI index that answers best on this network. An own one the environment no longer names is passed over."""
    env = os.environ if environ is None else environ
    names = [name for name in ordered(network, 'pypi') if name in SOURCES['pypi'] or name == 'user' and configured_source('pypi', env)]
    return source_url('pypi', names[0] if names else 'official', env)


# Keep in sync with the certificate words in slow_download_failure, fv_certificate_failure
# (scripts/bootstrap_linux.sh) and Test-FreeVideoCertificateFailure (windows_bootstrap.ps1).
_CERTIFICATE_KEYWORDS = (
    'certificate verify failed', 'certificate_verify_failed',
    'invalid peer certificate', 'unknown issuer',
)


def _certificate_failure(detail):
    detail = detail.lower()
    return any(word in detail for word in _CERTIFICATE_KEYWORDS)


def download_command(network, family, run, env=None, *, category=None, extra_sources=(), notice=None, reorder=None):
    """Run a source/route callback with the same bounded policy for uv and pip.

    Callbacks receive (source, route, retry_mode) and a native_tls keyword, True only for
    the single same-route retry after a certificate failure; each builds its child env from
    the original environment, so our fast defaults never become user overrides.
    """
    category = category or family
    operation = 'python' if category == 'python' else 'package'
    attempts = []
    for retry_mode, timeout, retries in DOWNLOAD_RETRY_PROFILES:
        if retry_mode == 'patient':
            # A mirror that refuses access (HTTP 401/403) says nothing about a
            # source that merely timed out: it is left out of the slow retry
            # and must not cancel it. Any other non-network failure still ends
            # the download here.
            denied = {row['source'] for row in attempts if _access_denied(row['detail'])}
            if (not attempts or all(row['source'] in denied for row in attempts)
                    or not all(slow_download_failure(row['detail']) or _access_denied(row['detail'])
                               for row in attempts)):
                break
            event(network, category=category, action='download-round-result', retry_mode='fast',
                  result='failed', attempts=len(attempts))
            event(network, category=category, action='download-patient-retry', retry_mode=retry_mode,
                  default_timeout_seconds=int(timeout), default_retries=int(retries))
            if notice is None:
                print(PATIENT_DOWNLOAD_NOTICE, flush=True)
            else:
                notice(PATIENT_DOWNLOAD_NOTICE)
        round_start = len(attempts)
        retry_details = {'retry_mode': retry_mode} if retry_mode == 'patient' else {}
        if retry_mode == 'patient':
            event(network, category=category, action='download-round-start', retry_mode=retry_mode)
        # Re-read health and allowed routes after the fast pass. Equal failures
        # retain the existing probe order; no new connectivity probes are made.
        for name in [*extra_sources, *(reorder(ordered(network, family)) if reorder else ordered(network, family))]:
            if retry_mode == 'patient' and name in denied:
                continue
            for route in route_order(network, family, name, env):
                if operation == 'package' or retry_mode == 'patient':
                    event(network, category=category, source=name, route=route,
                          action=operation + '-attempt', **retry_details)
                started = time.monotonic()
                try:
                    result = run(name, route, retry_mode)
                    source_health(network, family, name, True)
                    route_health(network, family, name, route)
                    if retry_mode == 'patient':
                        event(network, category=category, action='download-round-result', retry_mode=retry_mode,
                              result='success', attempts=len(attempts)-round_start+1)
                    return result
                except (RuntimeError, subprocess.CalledProcessError) as error:
                    elapsed = time.monotonic() - started
                    detail, _ = _package_failure(error)
                    native_retry = False
                    # A certificate this machine's system store trusts but uv's bundled roots do not
                    # (an antivirus or proxy that inspects HTTPS): ask the same route once more
                    # with the system store. Verification stays on; the first error is kept.
                    if _certificate_failure(detail):
                        native_retry = True
                        event(network, category=category, source=name, route=route,
                              action=operation + '-system-certificates', **retry_details)
                        try:
                            result = run(name, route, retry_mode, native_tls=True)
                            source_health(network, family, name, True)
                            route_health(network, family, name, route)
                            if retry_mode == 'patient':
                                event(network, category=category, action='download-round-result', retry_mode=retry_mode,
                                      result='success', attempts=len(attempts)-round_start+1)
                            return result
                        except (RuntimeError, subprocess.CalledProcessError):
                            pass
                    attempt = dict(proxy_row(_package_attempt(error, name, route, source_host(family, name, env), elapsed),
                                             env, route), retry_mode=retry_mode)
                    if native_retry:
                        attempt['system_certificates_tried'] = True
                    attempts.append(attempt)
                    event(network, category=category, source=name, route=route, action=operation + '-failed',
                          error_type=attempt['error_type'], returncode=attempt['returncode'],
                          detail=attempt['detail'], summary=attempt['summary'], host=attempt['host'],
                          error_class=attempt['error_class'], message=attempt['message'],
                          **({'proxy_from': attempt['proxy_from']} if attempt.get('proxy_from') else {}),
                          elapsed_seconds=attempt['elapsed_seconds'], **retry_details)
                    detail = attempt['detail']
                    if (not retryable(detail)
                            or (retry_mode == 'patient' and not slow_download_failure(detail))):
                        if retry_mode == 'patient':
                            event(network, category=category, action='download-round-result', retry_mode=retry_mode,
                                  result='failed', attempts=len(attempts)-round_start, reason='non-network-error')
                        # Retain original build/configuration/integrity errors.
                        try:
                            error.package_attempts = attempts
                        except Exception:
                            pass
                        raise
                    event(network, category=category, source=name, route=route, action=operation + '-fallback',
                          reason='network-or-unavailable-pinned-package', **retry_details)
                    if not connection_failure(detail):
                        break
            source_health(network, family, name, False)
        if retry_mode == 'patient':
            event(network, category=category, action='download-round-result', retry_mode=retry_mode,
                  result='failed', attempts=len(attempts)-round_start)
    # A mirror can lack a new version, so a resolution failure there moves on to the next source. When every
    # source answered so, or the official index did, the versions are what fails, not the download.
    resolved = [row for row in attempts if row.get('resolution')]
    if resolved and (len(resolved) == len(attempts) or any(row['source'] == 'official' for row in resolved)):
        reason = next((row['resolution'] for row in resolved if row['source'] == 'official'), resolved[-1]['resolution'])
        raise PackageResolutionError(category, attempts, reason)
    raise PackageSourcesError(category, attempts)


def package_command(network, family, run, env=None, *, notice=None):
    def attempt(name, route, retry_mode, native_tls=False):
        attempt_env = package_environment(network, family, name, env, route=route, retry_mode=retry_mode)
        if native_tls:
            attempt_env['UV_NATIVE_TLS'] = '1'
        # Private markers retain per-source/route logs; no package configuration.
        attempt_env['FREEVIDEO_PACKAGE_SOURCE'] = name
        attempt_env['FREEVIDEO_PACKAGE_ROUTE'] = route
        return run(attempt_env, name)
    return download_command(network, family, attempt, env, notice=notice)


def hash_file(path, algorithm='sha256', git_blob=False, *, discard_cache=False, progress=None):
    value = hashlib.new(algorithm)
    if git_blob:
        value.update(('blob %d\0' % path.stat().st_size).encode())
    with path.open('rb') as stream:
        offset = 0
        total = path.stat().st_size
        if progress:
            progress(0, total)
        for block in iter(lambda: stream.read(4 * 2**20), b''):
            value.update(block)
            if discard_cache:
                from .download_cache import discard_read_cache
                discard_read_cache(stream.fileno(), offset, len(block))
            offset += len(block)
            if progress:
                progress(offset, total)
    return value.hexdigest()


def tell_curl(process, config):
    """Give curl its address. One that has ended already takes nothing, which Windows calls an invalid argument and others a
    broken pipe: that says nothing of its own, and the caller goes on to curl's exit code, which does."""
    try:
        process.stdin.write(config)
        process.stdin.close()
    except OSError as error:
        if not isinstance(error, BrokenPipeError) and error.errno != errno.EINVAL:
            raise
        with contextlib.suppress(OSError):
            process.stdin.close()               # closed even so: closing tries once more to hand over what is left


def retain_partial(path, reason, *, observed=None, algorithm='sha256', network=None, category=None, source=None):
    """Keep a file or prefix that failed its check, as <name>.<reason>-<time>.

    The older kept copies of the same file go (the newest stays for diagnosis; failed_copies explains the
    rule). With `network`, a ``failed-copy`` event names the copy, its size and time and the digest it actually
    had, never a folder."""
    retained = path.with_name(path.name + '.' + reason + '-' + str(time.time_ns()))
    path.rename(retained)
    from . import failed_copies
    removed = failed_copies.prune(path, keep=1)
    if network is not None:
        event(network, category=category, source=source, file=failed_copies.base_name(path), action='failed-copy',
              reason=reason, removed_older=len(removed), removed_older_bytes=sum(row['bytes'] for row in removed),
              **failed_copies.describe(retained, observed, algorithm))
    return retained


def forget_failed(path, network=None, **details):
    """The right file has passed its sha256: every copy of it that did not pass goes."""
    from . import failed_copies
    removed = failed_copies.prune(path, keep=0)
    if removed and network is not None:
        event(network, file=failed_copies.base_name(path), action='failed-copies-removed', removed=len(removed),
              removed_bytes=sum(row['bytes'] for row in removed), **details)
    return removed


RETRY_DELAYS = (2, 5)
# Large files that have no model-style retry (GPU wheels) ask for patience: after
# the fast round has tried every source, each further round waits first and
# allows a longer connect time, so a slow or unstable link is not given up on
# within seconds. Round 0 is unchanged.
PATIENT_WAITS = (5, 15, 30)
PATIENT_CONNECT_SECONDS = (None, 15, 30, 60)
# The rounds count how often a download got nowhere. On a line that breaks again and again but brings this much more of the
# file, they start anew: gigabytes over such a line take more breaks than there are rounds.
ROUND_PROGRESS_BYTES = 64 * 2**20
# A first installation says that it goes on by itself once the network is back, so it waits this long for it: a router that
# starts anew or another network takes minutes. Not for ever: a way that was closed for these files alone looks the same from
# here, and the package command after us may have another. Before anything arrived at all there is no such wait.
OUTAGE_SECONDS, TOGETHER_SECONDS = float('inf'), 5     # an installation waits for the network it had, a whole night too
RECONNECT_WAITS = 5, 10, 20, 60     # between the rounds of a download that waits for its connection; the last one goes on
REQUEST_WAITS = 30 * 60             # a video that needs a file waits this long for a connection it had: others stand behind it
AWAY_SECONDS = 15                   # a download that gets nothing for so long, or reaches no source, says so, whichever try it is at
UNANSWERED_SECONDS = 60             # the same where no source answered at all: that can also be a first connection that is slow
REST_SECONDS = 10 * 60              # a source with no connection and not one byte so far is asked again after this
WRONG_FILES = 3                     # a file that arrives whole and fails its check this often is not waited for
STAYS = 2                           # how often a source that broke off is asked again at once, unless much arrived since
NO_CONNECTION = frozenset(('dns', 'connect', 'timeout', 'reset', 'proxy', 'no-progress'))
NO_WAY = frozenset(('dns', 'connect'))      # those that a slow network or a slow proxy does not give
_arrived = [None]           # when a byte last came in, by any download of this process


def outage_goes_on():
    """Whether a first installation still waits for the network it had."""
    return bool(os.environ.get('FREEVIDEO_PHASE_FILE')) and _arrived[0] is not None and time.monotonic() - _arrived[0] < OUTAGE_SECONDS


def retry_wait(network, attempt, *, delays=None, action='retry', **details):
    delays = RETRY_DELAYS if delays is None else delays   # read here, not when the module loads: tests set it to no wait
    delay = delays[min(attempt, len(delays)-1)]
    event(network, action=action, retry_number=attempt+1, wait_seconds=delay, **details)
    deadline = time.monotonic() + delay
    while time.monotonic() < deadline:
        if network.get('resource_check'):
            network['resource_check']()
        says_away(network)
        time.sleep(min(.2, max(0, deadline-time.monotonic())))


# What this process knows of the sources of the downloads that keep going, by (source, host): those that gave bytes, and
# when one that never did was last found without a connection.
_gave, _silent = set(), {}


def gave(source, address):
    _gave.add((source, _host(address)))
    _silent.pop((source, _host(address)), None)


def silent(source, address):
    if (source, _host(address)) not in _gave:
        _silent[source, _host(address)] = time.monotonic()


def awake(network, candidates):
    """The sources worth asking now: while one of them gives, those that had no connection from the start rest for a while.
    The one the person chose is always asked, and first: they may choose another while a download waits."""
    if not network.get('keep_going'):
        return candidates
    from .download_mirror import chosen as wanted
    from .download_settings import current
    chosen, now = wanted(current(network)), time.monotonic()
    candidates = sorted(candidates, key=lambda row: row[0] != chosen)
    if network.get('ask_all') or not any((name, _host(url)) in _gave for name, url in candidates):
        return candidates
    return [(name, url) for name, url in candidates
            if name == chosen or now - _silent.get((name, _host(url)), -REST_SECONDS) >= REST_SECONDS]


# How a provider's own downloader names a connection that broke, beside what connection_failure() knows.
_BROKEN = frozenset(('stalled-transfer', 'HTTPError', 'RemoteProtocolError', 'ProtocolError', 'ChunkedEncodingError',
                     'IncompleteRead', 'incomplete-sdk-transfer'))


# The classes that name a connection in the libraries the providers' downloaders use, some of them bases of many others.
_CONNECTION = frozenset(('ConnectionError', 'TimeoutError', 'Timeout', 'gaierror', 'herror', 'TransportError', 'RequestException',
                         'HTTPError', 'HTTPException', 'URLError', 'StreamError'))


# What it says of a file of this computer.
_THIS_COMPUTER = frozenset(number for name in ('ENOSPC', 'EDQUOT', 'EACCES', 'EROFS') if (number := getattr(errno, name, None)) is not None)
# What the system says of a network that is not there, where no class of its own says it (Windows: from 10050 on).
_UNREACHABLE = frozenset(number for name in ('ENETDOWN', 'ENETUNREACH', 'ENETRESET', 'EHOSTDOWN', 'EHOSTUNREACH', 'ECONNRESET', 'ECONNABORTED',
    'ECONNREFUSED', 'ETIMEDOUT', 'ENOTCONN', 'EPIPE', 'EADDRNOTAVAIL') if (number := getattr(errno, name, None))) | frozenset((*range(10050, 10066), *range(11001, 11005)))


def lost_connection(error):
    """Whether this error of a provider's downloader says that no connection was had, or that it broke: by its class, those it
    is made of, and what it was raised from. None: it says nothing of the kind."""
    seen, found = set(), None
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        names = {each.__name__ for each in type(error).__mro__}
        status = getattr(getattr(error, 'response', None), 'status_code', None)
        if 'SSLCertVerificationError' in names or isinstance(status, int) and status < 500 and status not in (408, 425, 429):
            return False
        if getattr(error, 'errno', None) in _THIS_COMPUTER and 'gaierror' not in names:      # met on a new try, with the lost connection behind it
            return None
        found = found or bool(names & _CONNECTION) or getattr(error, 'errno', None) in _UNREACHABLE or None
        reason = getattr(error, 'reason', None)     # urllib3 and urllib keep what was wrong there
        error = error.__cause__ or error.__context__ or (reason if isinstance(reason, BaseException) else None)
    return found


def may_come_back(error):
    """Whether what stopped a download may pass by itself: no connection, a server that is busy. Not a file that no source
    has, one that this computer cannot write, or a certificate that is refused."""
    if isinstance(error, (LocalFailure, ResumePaused)):
        return False
    if getattr(error, 'started_over', False):
        return True
    if isinstance(getattr(error, 'connection', None), bool):
        return error.connection
    rows = getattr(error, 'package_attempts', None)
    if rows is None:
        reason = getattr(error, 'reason', None)
        return isinstance(reason, str) and (reason in _BROKEN or connection_failure(reason))
    if any(row.get('error_class') in ('disk-full', 'write') for row in rows):
        return False
    return any(row.get('error_class') in NO_CONNECTION | {'slow', 'faster-source', 'web-page'} or row.get('returncode') == 35
               or str(row.get('code')).startswith('incomplete-answer')
               or str(row.get('http_status')) in ('408', '425', '429', '500', '502', '503', '504') for row in rows)


told = [None]       # who shows this process's downloads: called with the seconds without a connection, and None once it is over


def says_away(network):
    """Whether nothing has come in for a while, by any download of this process, though something did before, or though every source was
    asked and none could be reached: then whoever shows the download hears it, once a second. The tries of one round alone take most
    of a minute, and a silent connection has its own limit. A first connection that is only slow is not one that is away."""
    if not told[0] or 'asked_since' not in network or _arrived[0] is None and 'unreached' not in network:
        return False
    now = time.monotonic()
    seconds = now - max(network['asked_since'], _arrived[0] or network['asked_since'])
    if seconds < (AWAY_SECONDS if _arrived[0] is not None else network['unreached']):
        return False
    if now - network.get('said_away', now - 1) >= 1:
        network['said_away'] = now
        told[0](round(seconds))
    return True


class Reconnecting:
    """The waits of one download between two rounds through its sources. It has no end of its own: the network may be away for
    a night. `most`, where something else waits for the file: only a connection this process had is waited for, so long."""

    def __init__(self, network, category, file, most=None):
        self.network, self.category, self.file, self.most = network, category, file, most
        self.turn = self.wrong = 0
        self.since, self.have = time.monotonic(), 0

    def wait(self, error, have):
        """Returns when the next round may begin; raises `error` where waiting does not help."""
        now = time.monotonic()
        if have > self.have:
            self.turn, self.since = 0, now
        self.have = have
        wrong = any(row.get('error_class') == 'integrity' for row in getattr(error, 'package_attempts', None) or ())
        self.wrong += wrong
        if self.wrong >= WRONG_FILES or not (wrong or may_come_back(error)) or (
                self.most is not None and (_arrived[0] is None or now - _arrived[0] >= self.most)):
            raise error
        away = round(now - self.since)
        if told[0]:
            told[0](away)
        retry_wait(self.network, self.turn, delays=RECONNECT_WAITS, action='reconnecting', category=self.category, file=self.file,
                   resume_bytes=have, away_seconds=away)
        self.turn += 1
        self.network['ask_all'] = self.turn > 1     # the one that gave is away as well: another may be back by now


# How a web page starts: what a network's sign-in or block page, or a provider's own notice, sends in place of the file.
# Comments and an XML declaration may come first.
_WEB_PAGE = re.compile(rb'(?:\xef\xbb\xbf)?\s*(?:<\?xml[^>]*>\s*)?(?:<!--(?:(?!-->).)*-->\s*)*'
                       rb'<(?:!doctype\s+html|html|head|body|meta|script)\b', re.I | re.S)


def web_page(path):
    """Whether what a source sent is a web page. No file that is downloaded here is one."""
    try:
        with path.open('rb') as stream:
            return bool(_WEB_PAGE.match(stream.read(4096)))
    except OSError:
        return False


class ResumePaused(RuntimeError):
    """A download paused because no source can continue its retained prefix: starting the file over can still finish it."""


class LocalFailure(RuntimeError):
    """A download stopped by this computer (its disk or the file's permissions), not by a source: no other one helps."""


def pause_download(network, name, path, retained, reason, *, details=None, restartable=False, local=False, connection=None):
    """Stops a model download with its temporary files kept. `restartable`: what stopped it is a prefix no source can
    continue (the server ignores Range, the provider has no resume data), which a fresh download of the file can get past."""
    event(network, category='models', source=name, file=Path(path).name, action='paused',
          retained_bytes=retained, reason=reason, **({'size_error': details} if details else {}))
    explanation = ''
    if details:
        explanation = '%s: observed %d bytes; allowed %d bytes; complete model %d bytes. ' % (
            details['file'], details['observed_bytes'], details['allowed_bytes'], details['expected_model_bytes'])
    error = (LocalFailure if local else ResumePaused if restartable else RuntimeError)('Model download paused: %s (%s). Temporary files retained. '
        '%s'
        'Retry setup to continue the same source. If resume is unavailable, run setup '
        'with --allow-model-restart to download the file again from the start.' %
        (Path(path).name, reason, explanation))
    error.reason, error.connection = reason, connection
    raise error


class DownloadError(RuntimeError):
    """Every permitted source failed; an alternate artifact may be tried."""


MOST_SECONDS = 10**6          # of one curl: its numbers end at 2**31 milliseconds or seconds on some computers
REDIRECTS, MOST_REDIRECTS = ('301', '302', '303', '307', '308'), 5


def gives_parts(command, address, config, env, *, validate=None):
    """Whether the address answers a request for one byte with that byte, so that a download from it can be left and gone on with:
    None where it could not be asked. `command`: curl_command; `config(address)`: curl_config. `validate`: the caller's rule for
    addresses (download's validate_url): where a redirect leads is then asked only once it has passed."""
    command = [*command, '--range', '0-0', '--max-filesize', '1024', '--max-time', '5', '--output', os.devnull, '--write-out', '%{http_code}\n%{redirect_url}']
    if validate:
        command += ['--disable', '--max-redirs', '0']
        command.insert(1, command.pop(command.index('--disable')))
    until = time.monotonic() + 7
    for _ in range(MOST_REDIRECTS + 1):
        try:
            process = curl_process(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except CurlUnavailable:
            return None
        try:
            tell_curl(process, config(address))
            status, destination = _redirect_fields(process.stdout.read(65536).decode(errors='replace'))
            process.wait(timeout=max(.1, until - time.monotonic()))
        except subprocess.TimeoutExpired:
            return None
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()
        if not validate or status not in REDIRECTS or not destination or time.monotonic() > until:
            break
        address = urljoin(address, destination)
        try:
            validate(address)
        except ValueError:
            return None
    return True if status == '206' else False if status == '200' else None


def _faster_source(compare, now, started, offset, done, size, alternatives, timeout, env, network, category, headers_for,
                   full_restart=False, most=None):
    """Return the untried candidate worth moving to, or None. Never blocks the transfer loop. `most`: the bytes a second this file
    may have, which no other source changes."""
    thread = compare['thread']
    if thread is None:
        if now < compare['at']:
            return None
        rate = (done - offset) / max(.001, now - started)
        remaining = size - done
        if rate <= 0 or remaining / rate < SWITCH_MIN_REMAINING_SECONDS:
            compare['at'] = now + SWITCH_RECHECK_SECONDS
            return None
        compare['current'], compare['remaining'], compare['rates'] = rate, remaining, {}
        compare['checks'] += 1
        names = {}
        for row in alternatives:
            names.setdefault(row[0], row)

        def measure(row):
            name, url, route = row
            try:
                if network.get('resolve_url'):
                    url = network['resolve_url'](url, direct=route == 'direct')
                headers = headers_for(name) if headers_for else ()
                _, result = speed_sample(url, timeout, env=route_environment(network, category, name, env, route),
                                         headers=headers, follow=not network.get('resolve_url'))
                value = result.get('bytes_per_second') if result.get('speed_measured') else None
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                value = None
            if value:
                compare['rates'][row[0], row[2]] = value if most is None else min(value, most)
        compare['thread'] = threading.Thread(target=lambda: [measure(r) for r in list(names.values())[:3]], daemon=True)
        compare['thread'].start()
        return None
    if thread.is_alive():
        return None
    compare['thread'] = None
    compare['at'] = now + SWITCH_RECHECK_SECONDS
    best = max(compare['rates'].items(), key=lambda item: item[1], default=None)
    if best is None:
        return None
    rate, remaining = compare['current'], compare['remaining']
    if best[1] >= SWITCH_MIN_GAIN * rate and remaining / rate - (size if full_restart else remaining) / best[1] >= SWITCH_MIN_SAVING_SECONDS:
        return next((row for row in alternatives if (row[0], row[2]) == best[0]), None)
    return None



def _redirect_fields(text):
    """curl's http_code and redirect_url output as (status, url); Windows curl ends its lines with CRLF."""
    status, _, destination = text.partition('\n')
    return status.strip(), destination.strip()


DOWNLOAD_SIBLING_CHARS = 21  # '.partial.source.json' beside the file


def move_file(source, destination):
    """Move one file by the long-path entry; across volumes copy it and remove the source."""
    source, destination = io_path(source), io_path(destination)
    try:
        source.replace(destination)
    except OSError:
        shutil.copy2(source, destination)
        source.unlink()


# How long one attempt at another process's download lease waits before checking for cancellation again.
DOWNLOAD_LEASE_POLL_SECONDS = 1.


def _lease_file(path):
    return io_path(Path(path).parent) / ('.' + Path(path).name + '.download-lock')


def _this_computer():
    """A process number says nothing about a program on another computer that shares the folder."""
    import platform
    return hashlib.sha256(platform.node().encode('utf-8', 'replace')).hexdigest()[:16]


def note_writer(path, pid):
    """Write into the lease on `path` which process writes its .partial, and for whom. Killed, this process leaves curl
    writing; whoever has the lease next ends it (end_writer). Behind the first byte, which is what is locked on Windows."""
    from .processes import started_at
    try:
        with _lease_file(path).open('r+b', buffering=0) as stream:       # only where there is a lease
            of = lambda each: dict(pid=each, created=started_at(each, shared=True))
            stream.seek(1)
            stream.write(json.dumps(dict(computer=_this_computer(), writer=of(pid), owner=of(os.getpid()))).encode() + b'\n')      # a longer one may be there
    except (OSError, ValueError, TypeError):
        pass            # then it is as it was before there were notes


def end_writer(path):
    """For the holder of the lease on `path`: end what a holder that was killed left writing. It would go on beside the curl
    that comes now, both at the end of one .partial, which then is too long and is fetched all over again. Not while the one
    it writes for is there. True where there was one."""
    from .processes import end_left, still_runs
    try:
        with _lease_file(path).open('rb', buffering=0) as stream:
            stream.seek(1)
            said = json.loads(stream.read(4096).partition(b'\n')[0] or b'null')
        if not said or said['computer'] != _this_computer():
            return False
        writer, owner = said['writer'], said['owner']
        return still_runs(**writer) and not still_runs(**owner) and end_left(**writer)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def download_lease(path, network=None, category='download'):
    """One process at a time fetches a given file.

    Two processes fetching the same file (two GPUs of one installation sampling the same new schedule, or two
    installations sharing a folder) wrote the same resumable .partial and its source record: one renamed it away
    under the other, or published over it. The second now waits for the first and then finds the file there, checked,
    or resumes what the first left. The lease is an advisory lock on a small file beside the target
    (.<name>.download-lock), released by the operating system when its holder exits or is killed. The holder removes
    the file when it is done; one a killed holder left is taken and removed by the next download.
    A launcher update is left out: it has a lock of its own (launcher_update.only_download), for its folder must hold the
    launcher alone (version_cleanup). Where the lock file cannot be made, the download goes ahead as before.
    """
    from contextlib import contextmanager, nullcontext

    @contextmanager
    def lease():
        from .locking import runtime_lock
        folder = io_path(Path(path).parent)
        held, waited, mismatched = None, False, 0
        lock = _lease_file(path)
        while held is None:
            try:
                folder.mkdir(parents=True, exist_ok=True)
                attempt = runtime_lock(lock, inherit=False, wait_seconds=DOWNLOAD_LEASE_POLL_SECONDS)
                descriptor = attempt.__enter__()
                try:
                    mine = os.fstat(descriptor)
                    there = os.stat(lock)
                except OSError:
                    mine = there = None
                if mine is None or there is None or mine.st_nlink == 0:
                    # The previous holder removed the file this lock was taken on (POSIX removes it while held): a
                    # normal handover, so take the one at the path now, however often it happens.
                    attempt.__exit__(None, None, None)
                elif windows() or os.path.samestat(mine, there):
                    # Windows never hands out a removed file, and its file numbers need not compare (ReFS, SMB).
                    held = attempt
                else:
                    # Still linked, yet another file at the path: NFS renames a removed open file (.nfsXXXX) while a
                    # newcomer creates the path again, or the disk's inode numbers are not stable (SMB mounted with
                    # noserverino, some FUSE). Take the new file again, but no more than three times, so such a
                    # disk does not wait until someone cancels.
                    mismatched += 1
                    if mismatched >= 3:
                        held = attempt
                    else:
                        attempt.__exit__(None, None, None)
            except BlockingIOError:
                pass
            except OSError:
                break  # no lock file here (read-only or unusual folder): download as before
            if held is None:
                if not waited:
                    waited = True
                    event(network or {}, category=category, file=Path(path).name, action='waiting-for-same-download')
                check = (network or {}).get('resource_check')
                if check:
                    check()  # a cancellation stops the wait like any other step
        from .download_notes import watching
        try:
            if held is not None and end_writer(path):
                event(network or {}, category=category, file=Path(path).name, action='ended-left-download')
            with watching(network, path):
                yield
        finally:
            if held is not None:
                # The lock file goes with the lease, so no folder keeps one. While it is held (POSIX) a waiter still on
                # the old file sees the path changed and takes the new one; Windows cannot remove an open file, so it
                # goes after the close, and stays for whoever still has it open to remove in turn.
                if not windows():
                    try:
                        lock.unlink(missing_ok=True)
                    except OSError:
                        pass
                held.__exit__(None, None, None)
                if windows():
                    try:
                        lock.unlink(missing_ok=True)
                    except OSError:
                        pass

    return nullcontext() if category == 'launcher-update' else lease()


def download(candidates, path, expected, *args, keep_going=False, **options):
    """Fetch into `path`; where curl cannot name it (Windows, beyond 259 characters), by a short name of its folder.

    keep_going: a connection that is away is waited for, however long (a number: one that was there, so many seconds),
    and the download goes on from what is there, from the source chosen by then.

    Where the folder can have no short name (runtime_alias.folder_view), the file and what resumes it (partial bytes,
    source record) go to a short folder first, and whatever is left there comes back, also after a failure.
    One process at a time fetches a given path (download_lease).
    """
    from . import model_notes
    path = Path(path)
    with download_lease(path, options.get('network'), options.get('category', 'download')):
        try:
            if not io_path(path).is_file():
                model_notes.put(io_path(path.with_suffix(path.suffix + '.partial')), expected)
            if keep_going is False:
                return _download(candidates, path, expected, *args, **options)
            network = options['network'] = dict(options.get('network') or {}, keep_going=True, asked_since=time.monotonic())
            waits = Reconnecting(network, options.get('category', 'download'), path.name, None if keep_going is True else keep_going)
            partial = io_path(path.with_suffix(path.suffix + '.partial'))
            while True:
                try:
                    return _download(awake(network, candidates), path, expected, *args, **options)
                except DownloadError as error:
                    waits.wait(error, partial.stat().st_size if partial.is_file() else 0)
                except ResumePaused:
                    if network.get('allow_model_restart'):
                        raise
                    network['allow_model_restart'] = True       # no source goes on from what is here: once from the start
        finally:
            download_parts.forget(io_path(path.with_suffix(path.suffix + '.partial')))


def _curl_cannot_name(path):
    return path_chars(plain(path)) + DOWNLOAD_SIBLING_CHARS > GIT_PATH_LIMIT


def _download(candidates, path, expected, *args, **options):
    if not is_windows() or not _curl_cannot_name(path):
        return download_here(candidates, path, expected, *args, **options)
    from . import runtime_alias
    io_path(path.parent).mkdir(parents=True, exist_ok=True)
    short = runtime_alias.folder_view(path.parent)
    if short is not None and not _curl_cannot_name(short / path.name):
        return download_here(candidates, short / path.name, expected, *args, **options)
    scratch = git_scratch_folder()
    if scratch is None:
        return download_here(candidates, path, expected, *args, **options)
    try:
        room_for_download(path.parent, scratch, options.get('size'))
        for entry in io_path(path.parent).iterdir():
            if entry.name == path.name or entry.name.startswith(path.name + '.partial'):
                move_file(entry, scratch / entry.name)
        return download_here(candidates, scratch / path.name, expected, *args, **options)
    finally:
        for entry in io_path(scratch).iterdir():
            move_file(entry, path.parent / entry.name)
        remove_tree(scratch)


def room_for_download(folder, scratch, size):
    """A full disk said before the download, not halfway: `scratch` may be on another disk than `folder`, whose room was
    looked at when the download was chosen, and holds the whole file for a while."""
    if not size or os.stat(io_path(folder)).st_dev == os.stat(io_path(scratch)).st_dev:
        return
    if shutil.disk_usage(scratch).free < size:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(scratch))


def _no_room(partial, size):
    """Whether the disk is full, after curl could not write (23): curl gives no cause, and no other source helps then."""
    try:
        left = (size or 0) - (partial.stat().st_size if partial.exists() else 0)
        return disk_space.free_bytes(partial.parent) < max(left, 16 * 2**20)
    except OSError:
        return False


def download_here(candidates, path, expected, progress=None, *, network=None, **options):
    """_download_here, and what it may use of the speed and the connections the person allows (download_limits)."""
    from .download_limits import Share
    share = Share(network, Path(path).name)
    try:
        return _download_here(candidates, path, expected, progress, network=network, share=share, **options)
    finally:
        share.leave()


def _download_here(candidates, path, expected, progress=None, *, share, network=None, env=None, size=None,
             algorithm='sha256', git_blob=False, headers_for=None, stall_seconds=None, category='download',
             low_speed_limit=1024, max_seconds=None, cycles=2, slow_seconds=None, keep_partial=False,
             validate_url=None, verify=None, fallbacks=None, patient=False, skip_unresolved=False,
             replace_wrong=False, wait_out=False):
    """Resume ranked sources; defaults retain rejected bytes.

    replace_wrong is for FreeVideo's own download folders: a finished file there that fails its check is set aside
    (renamed, not removed: a person may have put it there; the one set aside before it goes) and fetched again. Without it the wrong file stays in
    place and the call fails, as in a model folder, and so would every later one. Only checked bytes are ever put at
    `path`, so one call sets aside at most one file.

    patient adds waiting and longer connect times to the rounds after the
    first, but only while the previous round failed for connection reasons.
    wait_out: rounds in which no source had a connection do not count while outage_goes_on().
    skip_unresolved leaves a source and route whose host name did not resolve
    for the rest of this call, and that failure earns no patient round.

    validate_url checks each redirect before curl can follow it; verify runs
    after the digest and before publication. fallbacks maps a source name to
    an alternate (url, headers) within the same source/route retry round.
    """
    network = network or {}
    path = Path(path)
    updating = category == 'launcher-update'
    integrity_failed = False
    attempts, failures, spent = {}, {}, {}
    # Sources and routes retried once without a revocation answer (REVOCATION_UNKNOWN); later attempts keep it.
    revocation_best_effort = set()

    def note_failure(source, route, reason, status='', address='', message=''):
        # The last reason each source and route gave, for the final error.
        attempts.pop((source, route), None)  # a repeat moves to the end, so the last 8 are the latest
        http = str(status).isdigit() and status != '000'
        attempts[source, route] = reason + (' (HTTP %s)' % status if http else '')
        code = int(reason[5:]) if re.fullmatch(r'curl-\d+', reason) else None
        if code == 35 and failure_reason(message)[0] == 'reset':
            code_class = 'reset'        # cut off during the handshake: nothing was said against the certificate
        elif code == 23 and _no_room(partial, size):
            code_class, message = 'disk-full', os.strerror(errno.ENOSPC)
        else:
            code_class = _CURL_CLASSES.get(code)
        error_class = (_REASON_CLASSES.get(reason) or ('http' if http and code == 22 else code_class)
                       or (failure_reason(message)[0] if message else 'exit'))
        failures.pop((source, route), None)
        failures[source, route] = proxy_row(_source_row(source, route, _host(address), error_class,
                                              failure_reason(message)[1] if message else '',
                                              spent.get((source, route), 0.), attempts[source, route],
                                              returncode=code, http_status=status if http else '',
                                              **(dict(revocation_check='best-effort') if (source, route) in revocation_best_effort else {})),
                                            env, route)

    failed_sources = set()
    transferred, high_water, last_rate = 0, 0, 0.
    transfer_samples = deque([(time.monotonic(), 0)])

    def update_progress(done, added):
        nonlocal transferred, high_water, last_rate
        now = time.monotonic()
        transferred += added
        transfer_samples.append((now, transferred))
        while len(transfer_samples) > 2 and transfer_samples[1][0] < now - 5:
            transfer_samples.popleft()
        seconds = now - transfer_samples[0][0]
        last_rate = (transferred-transfer_samples[0][1]) / max(.001, seconds)
        # A clean retry keeps the visible bar. Completion is reported only
        # after the hash and optional caller verification have both succeeded.
        high_water = max(high_water, min(done, size-1) if size else done)
        if progress:
            progress(high_water, size or 0, last_rate)

    observed, rejected = {}, []

    def reject(candidate, reason):
        nonlocal high_water
        rejected.append(reason)
        download_parts.forget(candidate)
        if updating:
            candidate.unlink(missing_ok=True)
            high_water = 0  # the bytes are gone: the bar starts again instead of waiting at the end
        else:
            retain_partial(candidate, reason, observed=observed.pop('digest', None) if reason == 'hash-rejected' else None,
                           algorithm=algorithm + ('-git-blob' if git_blob else ''), network=network, category=category,
                           source=observed.get('source'))

    def publish(candidate):
        check = network.get('resource_check')
        if updating and check:
            check()
        from .file_ops import publish as move
        try:
            move(candidate, path)
        except FileExistsError:
            # Another process published the same file first (a download that predates the lease, or a folder the
            # lease could not cover). The same bytes there are this download's result; other bytes still fail.
            if not path.is_file() or not matches(path):
                raise
            candidate.unlink(missing_ok=True)
            download_parts.forget(candidate)
            forget_failed(path, network, category=category)
            return
        download_parts.forget(candidate)
        forget_failed(path, network, category=category)
        if updating and progress:
            progress(path.stat().st_size, size or 0, last_rate)

    model = category in ('models', 'vdn-models', 'edge-models', 'encoder-models', 'image-models')
    stall_seconds = stall_seconds if stall_seconds is not None else 120 if model else 20

    partial = path.with_suffix(path.suffix + '.partial')
    following = download_hash.Following(algorithm, git_blob, size) if size and size >= download_hash.FROM_BYTES else None

    def matches(candidate, source='local'):
        observed.pop('digest', None)
        if size is not None and candidate.stat().st_size != size:
            return False
        event(network, category=category, source=source, file=path.name, action='verifying', algorithm=algorithm)
        check = network.get('resource_check') if keep_partial or updating else None
        from .install_activity import byte_progress
        report = byte_progress('verify_progress', path.name, report=lambda **row:
            event(network, category=category, source=source, action='verify-progress', **row))
        def verification(done, total):
            if check:
                check()
            if model:
                report(done, total)
        told = verification if model or check else None
        digest = following.finish(candidate, told) if following is not None and candidate == partial else None
        if digest != expected:          # nothing was read on the way, or before it is called wrong: from the first byte
            digest = hash_file(candidate, algorithm, git_blob, progress=told,
                               discard_cache=category in ('models', 'vdn-models', 'encoder-models', 'image-models'))
        observed['digest'], observed['source'] = digest, source
        matched = observed['digest'] == expected
        if matched:
            download_hash.remember(candidate, digest, algorithm, git_blob)
        if matched and verify is not None:
            matched = verify(candidate)
        return matched
    if path.is_file():
        if matches(path):
            forget_failed(path, network, category=category)
            return
        if not replace_wrong:
            from .runtime_alias import real_path     # a short name of the folder tells the reader nothing
            raise ValueError('Existing file failed integrity check; retained without overwrite: ' + str(real_path(path)))
        from . import failed_copies
        failed_copies.drop_set_aside(path)
        retain_partial(path, 'set-aside', observed=observed.pop('digest', None),
                       algorithm=algorithm + ('-git-blob' if git_blob else ''), network=network, category=category)
    io_path(path.parent).mkdir(parents=True, exist_ok=True)
    download_parts.join(partial)
    if partial.is_file() and (size is None or partial.stat().st_size == size):
        if matches(partial):
            publish(partial)
            return
        if size is not None:
            # A complete-but-corrupt file is not a resumable prefix.
            reject(partial, 'hash-rejected')
    timeout = network.get('timeout_seconds', 5)
    affinity = partial.with_name(partial.name + '.source.json')
    candidates = [(name, address, route, headers, (fallback, rank)) for name, url in candidates
                  for fallback, (address, headers) in enumerate([(url, ())] +
                      ([(fallbacks[name][0], tuple(fallbacks[name][1]))] if fallbacks and name in fallbacks else []))
                  for rank, route in enumerate(route_order(network, category, name, env))]
    if updating:
        # Every source's own address on its first route comes before any other
        # route or alternate address, so a slow source is left after one attempt.
        # Routes timed before the download (launcher_update.route_rates) go fastest first: a slow system proxy
        # is not where the download starts when going direct is faster.
        rates = network.get('route_rates') or {}
        candidates.sort(key=lambda row: (row[4][0], (row[0], row[2]) not in rates, -rates.get((row[0], row[2]), 0),
                                         row[4][1]))
    candidates = [row[:4] for row in candidates]
    if not candidates:
        raise RuntimeError('No download sources configured; existing files retained')
    if model and not network.get('manual_source_switch') and partial.exists() and affinity.is_file():
        try:
            prior = json.loads(affinity.read_text(encoding='utf-8'))
            if prior.get('expected') == expected:
                candidates.sort(key=lambda row: row[0] != prior.get('source'))
        except (OSError, ValueError, AttributeError):
            pass
    keep_going, stays = network.get('keep_going'), {}
    no_curl = None          # why this computer has no curl to download with (CurlUnavailable); Python's own HTTPS then does it all
    unreached = set()       # sources Python could not get through to the last time: that says nothing against the bytes that are there
    def python_instead(refused=None):
        """Python's own HTTPS for the sources this computer's curl refused outright (43) or could not be asked with (no_curl), or
        for that one; whether the file is there now. The caller's rule for addresses holds here too; never where it sends
        headers."""
        from . import download_limits
        from .python_fetch import Failed, Slow, Unsupported, fetch
        nonlocal integrity_failed
        unreached.clear()
        if headers_for and not no_curl:
            return False
        waiting = deque(row for row in ([refused] if refused else candidates) if not row[3] and row[1].startswith('https://')
                        and (refused or attempts.get((row[0], row[2])) in ('curl-43', 'curl-unavailable'))
                        and not (headers_for and headers_for(row[0])))
        slow_rates = {}     # as with curl, a slow source is left while there is another; what arrived is gone on with
        while waiting:
            if len(slow_rates) > 1 and all((row[0], row[2]) in slow_rates for row in waiting):
                waiting = deque(sorted(waiting, key=lambda row: -slow_rates[row[0], row[2]]))
            row = waiting.popleft()
            name, url, route, _ = row
            began = deque()
            def arrived(done, total, rate):
                now = time.monotonic()
                began.append((now, done))
                while len(began) > 2 and began[1][0] < now - slow_seconds:
                    began.popleft()
                seconds, got = now - began[0][0], done - began[0][1]
                allowed = share.each(1)
                if seconds >= slow_seconds and got / seconds < (low_speed_limit if allowed is None else min(low_speed_limit, allowed / 2)):
                    slow_rates[name, route] = got / seconds
                    raise Slow('slower than %d bytes per second' % low_speed_limit)
                if progress:
                    progress(done, total, rate)
            weigh = no_curl and slow_seconds is not None and waiting and (name, route) not in slow_rates
            shown = arrived if weigh else progress
            pace, read = download_limits.Pace(share), [partial.stat().st_size if partial.exists() else 0]
            def heard(done, *said, shown=shown, pace=pace, read=read):
                _arrived[0] = time.monotonic()      # as with curl: a connection that was there is waited for when it is gone
                if shown:
                    shown(done, *said)
                pace.take(max(0, done - read[0]), network.get('resource_check'))
                read[0] = done
            event(network, category=category, source=name, route=route, file=path.name, action='attempt', method='python',
                  resume_bytes=partial.stat().st_size if partial.exists() else 0, **share.noted())
            if following is not None:
                following.forget()          # it may begin the file anew
            try:
                fetch(url, partial, size=size, env=route_environment(network, category, name, env, route),
                      check=network.get('resource_check'), progress=heard, validate=validate_url)
            except Slow:
                event(network, category=category, source=name, route=route, file=path.name, action='fallback', method='python',
                      reason='slow-transfer')
                waiting.append(row)
                continue
            except Failed as error:
                if no_curl and (name, route) in failures:      # what stood in the way in the end
                    kind, said = failure_reason(str(error))
                    failures[name, route].update(error_class=kind, message=said)
                event(network, category=category, source=name, route=route, file=path.name, action='fallback', method='python',
                      reason=type(error).__name__)
                if not isinstance(error, Unsupported):
                    unreached.add((name, route))
                continue
            share.leave()
            if matches(partial, name):
                publish(partial)
                if keep_going:
                    gave(name, url)
                source_health(network, category, name, True)
                event(network, category=category, source=name, route=route, file=path.name, action='verified', method='python',
                      bytes=path.stat().st_size)
                return True
            reject(partial, 'hash-rejected')
            integrity_failed = integrity_failed or updating
            note_failure(name, route, 'integrity-mismatch', address=url)
        return False
    def without_curl(error, source, route, address):
        nonlocal no_curl
        no_curl = error
        note_failure(source, route, 'curl-unavailable', address=address)
        event(network, category=category, file=path.name, action='curl-unavailable', looked=error.looked)
    # Try the next ranked candidate promptly. The final candidate gets bounded
    # retries; every mirror must honor the retained prefix, with no silent reset.
    measured_rates = {}
    no_parts = set()            # (source, route) that did not give the file in parts
    one_connection = set()      # those that give it over one connection only
    broke_early = {}            # (source, route) -> how often in a row several connections broke off before they brought much
    # After two of those one connection fetches some parts, and then several are tried again: a network that was away for a moment
    # looks the same. Only where one did it and several broke off twice more is it the source.
    alone, alone_did, no_better = set(), set(), set()
    left_slow = set()
    unresolved = set()
    # Sources whose answer ended early without an error and is part of the prefix that is there now. Mostly the connection
    # ended; a source with another, shorter file looks the same until the whole file is checked.
    early = set()
    from .download_limits import BLOCK_BYTES, CHECKED_AGAIN_SECONDS, MOST_CONNECTIONS, UNUSED_SECONDS, another
    held_back = False           # whether the person's speed limit held for a part of this file
    refused = set()             # of no_parts and one_connection, those where the source wanted it so
    cycle, reached = 0, partial.stat().st_size if partial.exists() else 0
    unreached_since, held = None, reached        # when this file first found no connection since it last grew to `held`
    while cycle < cycles:
        # Per round: a source refused the retained prefix / another was only slow,
        # stalled or interrupted (those may still finish from the same bytes).
        if patient and cycle:
            # From the third round on, only connection-type failures earn more waiting.
            if cycle >= 2 and not retryable:
                break
            retry_wait(network, cycle - 1, delays=PATIENT_WAITS, category=category,
                       file=path.name, reason='connection-interrupted',
                       resume_bytes=partial.stat().st_size if partial.exists() else 0)
        connect_timeout = timeout
        if patient and cycle:
            connect_timeout = max(timeout, PATIENT_CONNECT_SECONDS[min(cycle, len(PATIENT_CONNECT_SECONDS) - 1)] or 0)
        # The stall clock starts with the request, so a longer connect wait must not be cut short by it.
        stall_limit = max(stall_seconds, connect_timeout + 5) if patient and cycle else stall_seconds
        resume_refused = retryable = False
        # Once every route has been tried, keep the fastest observed route even
        # if the user's entire connection is slow. Do not oscillate forever.
        if cycle and updating and not left_slow:
            break  # No source was left for being slow, so none is worth resuming.
        if cycle and measured_rates:
            candidates.sort(key=lambda row: -measured_rates.get((row[0], row[2]), 0))
        for candidate_index, (name, original_url, route, extra_headers) in enumerate(candidates):
            if name in failed_sources or (name, route) in unresolved:
                continue
            if no_curl:
                note_failure(name, route, 'curl-unavailable', address=original_url)
                continue
            url, redirects, restart, aside = original_url, 0, 0, None
            renewed = False         # left for other numbers of the person, to be gone on with at once
            # Redirects are individual curl requests when a caller supplies a
            # policy. Never let curl contact an unchecked redirect destination.
            tries, attempt = (16 if validate_url else (3 if model else 2)), 0
            while attempt < tries:
                attempt += 1
                if updating and network.get('resource_check'):
                    network['resource_check']()
                if validate_url:
                    try:
                        validate_url(url)
                    except ValueError:
                        failed_sources.add(name)
                        break
                offset = download_parts.join(partial)
                if renewed and size is None and offset and matches(partial, name):
                    publish(partial)        # it ended in the moment it was left
                    return
                if (keep_partial or renewed or size and size >= download_parts.FROM_BYTES) and size is not None and offset == size:
                    if matches(partial, name):
                        publish(partial)
                        return
                    reject(partial, 'hash-rejected')
                    offset = 0
                if size and offset > size:
                    reject(partial, 'oversized')
                    offset = 0
                if not offset:
                    early.clear()
                remembered = False
                def remember_source():
                    nonlocal remembered
                    if model and not remembered:
                        from .monitoring import save
                        save(affinity, dict(source=name, expected=expected))
                        remembered = True
                if model and offset == 0:
                    remember_source()
                attempt_env = route_environment(network, category, name, env, route)
                try:
                    command = curl_command(connect_timeout, attempt_env)
                except CurlUnavailable as error:
                    without_curl(error, name, route, url)
                    break
                way, renewed = (name, route), False
                def most_of(chosen):
                    """How many connections the rest of this file is worth, should the source take them."""
                    return 1 if (validate_url or updating or max_seconds is not None or way in no_parts
                                 ) else min(download_parts.wanted(partial, size, network, chosen and max(2, chosen)), MOST_CONNECTIONS)
                def worth(chosen):
                    return 1 if chosen == 1 or way in one_connection or way in alone else most_of(chosen)
                chosen = share.asked().connections
                connections, parts = worth(chosen), None
                if connections > 1 or most_of(chosen) > 1 and (way in alone or any(count for _, count, _ in download_parts.pieces(partial))):
                    split = connections > 1 and (chosen or share.asked().rate is not None)
                    parts = download_parts.Parts(partial, size, connections, few=way in alone, chosen=connections if split else None)
                if parts:
                    offset = parts.held()
                streams = max(1, min(connections, len(parts.rows))) if parts else 1
                def share_told():
                    share.tell(streams)
                    return share.each(streams)
                allowed = share_told()      # bytes a second of each connection; None: no limit
                event(network, category=category, source=name, route=route, file=path.name, action='attempt', method='curl', cycle=cycle, resume_bytes=offset,
                      **(dict(connections=connections) if parts else {}), **share.noted())
                if connections == 1 and (chosen or 1) > 1 and size and size >= download_parts.FROM_BYTES and way not in refused | alone:
                    # Where addresses are checked one by one, and with a curl that knows no more than one.
                    share.without_effect(network, 'connections', category=category, source=name, route=route)
                command += ['--output', str(partial), '--write-out', '%{http_code}']
                if validate_url:
                    command += ['--disable', '--max-redirs', '0', '--write-out', '%{http_code}\n%{redirect_url}']
                    # --disable must be the first option to suppress .curlrc.
                    command.insert(1, command.pop(command.index('--disable')))
                # A source that gives all it may is not slow, and what waits in curl's buffers is not silence.
                slow_below, silent_after, most_seconds = low_speed_limit, stall_limit, max_seconds
                if allowed is not None:
                    held_back = True
                    command += ['--limit-rate', str(allowed)]
                    slow_below = min(low_speed_limit, max(1, allowed * streams // 2))
                    silent_after = stall_limit + BLOCK_BYTES / allowed
                    if max_seconds is not None:
                        most_seconds = min(MOST_SECONDS, max(max_seconds, int(2 * (size - offset) / allowed))) if size else None
                if not model and slow_seconds is None and not updating:
                    command += ['--speed-limit', str(slow_below), '--speed-time', str(stall_seconds if allowed is None else int(silent_after))]
                if most_seconds is not None:
                    command += ['--max-time', str(most_seconds)]
                if url.startswith('https://'):
                    command += ['--proto-redir', '=https']
                if (name, route) in revocation_best_effort:
                    command.append(REVOKE_BEST_EFFORT)
                if size:
                    # curl also applies this cap to intermediate redirect
                    # bodies (e.g. HF Mirror's 307 for a 96-byte JSON file).
                    # Keep transfers bounded; the final file must still match
                    # its exact pinned size AND content hash below.
                    # The cap applies to this response, excluding an existing
                    # prefix. A broken Range reply must not append a full file.
                    command += ['--max-filesize', str(max(size - offset, MIN_TRANSFER_LIMIT))]
                if parts:
                    several = parts.command(command)
                    if parts.plain():
                        command = several
                    else:
                        no_parts.add(way)
                        parts.ended('')
                        parts, offset, connections, streams = None, download_parts.join(partial), 1, 1
                        if allowed is not None:
                            allowed = share_told() or allowed
                            command[command.index('--limit-rate') + 1] = str(allowed)
                if not parts:       # what lies ahead stays: should this one break off before it gets there, the next goes on with it
                    if offset:
                        command += ['--continue-at', str(offset)]
                try:
                    process = curl_process(command, env=attempt_env, stdin=subprocess.PIPE,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, **(dict(cwd=download_parts.folder(partial)) if parts else {}))
                except CurlUnavailable as error:
                    if parts:
                        # Nothing against curl yet: it was to start in the folder of the file, which only several connections need.
                        parts.ended('')
                        no_parts.add(way)
                        event(network, category=category, source=name, route=route, file=path.name, action='parts-ended',
                              reason='not-started', resume_bytes=offset, connections=1)
                        tries += 1
                        continue
                    without_curl(error, name, route, url)
                    break
                note_writer(path, process.pid)
                started = time.monotonic()
                oversized = None
                stalled = False
                slow = False
                too_far = False
                faster = None
                compare = dict(thread=None, rates={}, checks=0, at=started + SWITCH_AFTER_SECONDS, current=0.)
                # An update also weighs the same source on its other route (a working but slow system proxy
                # against going direct); models keep comparing other sources only.
                alternatives_ahead = list({(row[0], row[2]): row[:3] for row in candidates[candidate_index+1:]
                                           if row[0] != name or (updating and row[2] != route)}.values())
                last_body, previous_done = started, offset
                reported_done = offset
                asked_again, without_effect = 0., False
                recent = deque([(started, offset)])
                try:
                    if following is not None:
                        following.start(partial, offset)
                    def config_of(address):
                        return curl_config(address, tuple(headers_for(name) if headers_for else ()) + extra_headers
                                           if urlsplit(address).netloc == urlsplit(original_url).netloc else ())
                    said = config_of(url)
                    tell_curl(process, parts.config(said, slowest=1 if model or slow_seconds is not None else slow_below,
                                                    stall_seconds=silent_after) if parts else said)
                    while process.poll() is None:
                        if network.get('resource_check'):
                            network['resource_check']()
                        done = parts.held() if parts else partial.stat().st_size if partial.exists() else 0
                        if done > previous_done:
                            previous_done, last_body = done, time.monotonic()
                            _arrived[0] = last_body
                            remember_source()
                            if keep_going:
                                gave(name, original_url)
                        now = time.monotonic()
                        if parts and parts.too_far():
                            too_far = True
                            break
                        if now-last_body > silent_after:
                            stalled = True
                            break
                        latest, numbers = share_told(), share.asked()
                        # With a limit, a connection that is done gives its share to none of the others, so what is left is split anew.
                        unused = bool(parts and allowed is not None and (left := parts.left()) < streams
                                      and size - done > UNUSED_SECONDS * allowed * max(1, left))
                        if (not without_effect and now >= asked_again and
                                (unused or another(allowed, latest) or numbers.connections != chosen and worth(numbers.connections) != connections)):
                            # Left and gone on with from the bytes that are there. Where nothing shows yet that this source can go on
                            # from the middle of a file, it is asked first: one that cannot would have to give everything again.
                            able = parts or offset or done == offset or gives_parts(
                                curl_command(connect_timeout, attempt_env), original_url, config_of, attempt_env, validate=validate_url)
                            if able:
                                renewed = True
                                break
                            asked_again = time.monotonic() + CHECKED_AGAIN_SECONDS
                            if able is False:
                                without_effect = True
                                share.without_effect(network, 'speed_limit', 'connections', category=category, source=name, route=route,
                                                     reason='source-does-not-support-range')
                        if size is not None and done > size:
                            # Also cover chunked responses and curl versions
                            # whose size cap relies on Content-Length. Never
                            # turn these excess bytes into progress or an ETA.
                            oversized = done
                            break
                        if updating and done == offset:
                            # An update's speed is measured from its first body byte;
                            # a source that sends nothing is left by the stall rule.
                            recent = deque([(now, done)])
                        else:
                            recent.append((now, done))
                        window = max(5, slow_seconds or 0)
                        while len(recent) > 2 and recent[1][0] < now - window:
                            recent.popleft()
                        if (slow_seconds is not None and cycle == 0 and len(candidates) > 1
                                and now - recent[0][0] >= slow_seconds
                                and (done - recent[0][1]) / (now - recent[0][0]) < slow_below):
                            slow = True
                            left_slow.add((name, route))
                            break
                        # Speed samples follow redirects themselves; guarded updates
                        # must keep every request inside the caller's URL policy.
                        # A caller with a URL policy samples through network['resolve_url'], which follows only approved
                        # redirects; without it the samples' own redirects are not checked, so none are taken.
                        if ((not validate_url or network.get('resolve_url')) and cycle == 0 and size and alternatives_ahead
                                and compare['checks'] < SWITCH_MAX_CHECKS
                                # An address of the person's own is not left for speed; FreeVideo's own updates have a source of the same name.
                                and not network.get('manual_source_switch') and not (name == 'mirror' and network.get('download_settings_path'))
                                and (allowed is None or compare['thread'] or (done - offset) / max(.001, now - started) < allowed * streams / 2)):
                            faster = _faster_source(compare, now, started, offset, done, size, alternatives_ahead,
                                                    timeout, env, network, category, headers_for,
                                                    **(dict(most=allowed * streams) if allowed is not None else {}))
                            if faster is not None:
                                break
                        if not says_away(network) and progress:      # how far it is would take the word away again
                            if updating:
                                update_progress(done, max(0, done-reported_done))
                                reported_done = done
                            else:
                                sample = next((row for row in recent if row[0] >= now - 5), recent[0])
                                progress(done, size or 0, max(0, done - sample[1]) / max(.001, now - sample[0]))
                        try:
                            process.wait(timeout=.25)
                        except subprocess.TimeoutExpired:
                            pass
                finally:
                    share.leave()
                    if following is not None:
                        following.stop()
                    thread = compare['thread']
                    if thread is not None and thread.is_alive():
                        thread.join(timeout=timeout + SPEED_SAMPLE_SECONDS + 3)
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
                    if not process.stdin.closed:
                        process.stdin.close()
                    status = process.stdout.read(65536 if validate_url or parts else 16).decode(errors='replace')
                    if parts:
                        parts.ended(status)       # also when this download is stopped
                    process.stdout.close()
                    # --silent --show-error keeps this to a line or two.
                    stderr = process.stderr.read(2048) if process.returncode else b''
                    curl_message = _package_failure(SimpleNamespace(stderr=stderr))[1] if stderr.strip() else ''
                    process.stderr.close()
                if renewed and process.returncode:
                    # Left for the person's other numbers: no failure, no word against the source, and none of its tries.
                    current_size = parts.held() if parts else partial.stat().st_size if partial.exists() else 0
                    spent[name, route] = spent.get((name, route), 0.) + time.monotonic() - started
                    event(network, category=category, source=name, route=route, file=path.name, action='limits-changed', resume_bytes=current_size)
                    # From its own address again: where that led to may have been good for a while only.
                    tries += 1 + redirects
                    url, redirects = original_url, 0
                    continue
                renewed = False
                if validate_url:
                    status, destination = _redirect_fields(status)
                    if process.returncode == 47 and status in REDIRECTS:
                        redirects += 1
                        if not destination or redirects > MOST_REDIRECTS:
                            failed_sources.add(name)
                            break
                        url = urljoin(url, destination)
                        continue
                current_size = parts.held() if parts else partial.stat().st_size if partial.exists() else 0
                if parts:
                    if current_size > offset:
                        no_better.discard(way)
                    if current_size < size and (too_far or process.returncode == 0 and current_size > offset and not parts.whole_answers):
                        # What this try was for is here, or the gaps are to come first: on with the rest.
                        if connections == 1 and way in alone:
                            alone.discard(way)
                            alone_did.add(way)
                        elif parts.got_on():
                            alone_did.discard(way)
                        broke_early.pop(way, None)
                        tries += 1
                        continue
                    if connections == 1:
                        if parts.no_parts(process.returncode, status) or not process.returncode and current_size < size:
                            no_parts.add(way)       # also where all went well and nothing came
                            tries += 1
                            continue
                        if parts.away(process.returncode, status):      # it was not for the several connections
                            alone.discard(way)
                            broke_early.pop(way, None)
                            no_better.add(way)
                    elif (current_size < size and process.returncode not in (23, 35)
                            and not parts.away(process.returncode, status, way in no_better)
                            and not (stalled or slow or oversized or faster is not None)):
                        # Not a word against the source yet: it is asked once more, in the usual way where it does not give parts, or
                        # where several connections twice broke off before they had brought much.
                        broke_early[way] = 0 if parts.got_on() else broke_early.get(way, 0) + 1
                        if parts.got_on():
                            alone_did.discard(way)
                        if parts.no_parts(process.returncode, status):
                            no_parts.add(way)
                            if process.returncode != 2:         # an option this curl does not know: nothing the source said
                                refused.add(way)
                        elif parts.refused(process.returncode, status) or broke_early[way] == 2 and way in alone_did:
                            one_connection.add(way)
                            refused.add(way)
                        elif broke_early[way] == 2:
                            alone.add(way)
                        event(network, category=category, source=name, route=route, file=path.name, action='parts-ended',
                              reason='curl-%d' % process.returncode, http_status=parts.said(status), resume_bytes=current_size,
                              connections=1 if way in no_parts | one_connection | alone else connections)
                        if parts.lets_go(status):
                            retry_wait(network, 0, delays=(parts.lets_go(status),), action='connections-let-go', category=category, source=name,
                                       route=route, file=path.name)
                        tries += 1
                        continue
                    status = parts.said(status)
                if current_size > max(offset, previous_done):       # after the last look
                    _arrived[0] = time.monotonic()
                    if keep_going:
                        gave(name, original_url)
                spent[name, route] = spent.get((name, route), 0.) + time.monotonic() - started
                ended_at = process.returncode & 0xffffffff
                if windows() and ended_at >= 0xc0000000 and current_size <= offset:
                    # Windows ended it before it could ask for anything (a library that is missing, security software).
                    without_curl(CurlUnavailable('[CURL_START_FAILED] curl ended with 0x%08X. Retry installation or export the report.' % ended_at,
                                                 [dict(origin='start', status='CURL_START_FAILED', windows_exit_code='0x%08X' % ended_at)]), name, route, url)
                    break
                if (process.returncode == 35 and (name, route) not in revocation_best_effort
                        and REVOCATION_UNKNOWN.search(stderr.decode('utf-8', errors='replace'))
                        and revoke_best_effort_supported(command[0], attempt_env)):
                    # Once per source and route, as a try of its own; the report says so.
                    revocation_best_effort.add((name, route))
                    tries += 1
                    event(network, category=category, source=name, route=route, file=path.name,
                          action='revocation-best-effort', reason='revocation-status-unavailable')
                    continue
                if slow_seconds is not None:
                    # A later failure at another address of the same source and
                    # route must not erase the rate it was measured at.
                    measured_rates[name, route] = max(measured_rates.get((name, route), 0), (
                        max(0, current_size - offset) / max(.001, time.monotonic() - started)) if slow else 0)
                if faster is not None:
                    measured_rates[name, route] = compare['current']
                    measured_rates.update(compare['rates'])
                    # The faster source is tried next, with the retained prefix.
                    position = next(i for i, row in enumerate(candidates) if row[:3] == faster)
                    candidates.insert(candidate_index + 1, candidates.pop(position))
                ended = None
                if size is not None and not updating and faster is None and current_size != size:
                    if not offset and web_page(partial):
                        # Not a part of the file. Kept, the next source would go on from it and the whole file fail its check.
                        partial.unlink()
                        download_parts.forget(partial)
                        ended, current_size, oversized = 'web-page', 0, None
                    elif process.returncode == 0 and current_size < size and (offset or current_size >= MIN_TRANSFER_LIMIT):
                        # A connection that ended early without curl being told how much was to come. curl writes an answer
                        # to a resumed request only where it goes on from the prefix, so everything here is the file's.
                        ended = 'incomplete-answer'
                        early.add(name)
                if model and current_size > offset:
                    remember_source()
                if oversized is not None or (updating and process.returncode == 63):
                    if partial.exists():
                        reject(partial, 'oversized-response')
                    if updating:
                        integrity_failed = True
                        failed_sources.add(name)
                    source_health(network, category, name, False)
                    note_failure(name, route, 'response-size-exceeded', address=url)
                    event(network, category=category, source=name, file=path.name, action='fallback',
                          method='curl', reason='response-size-exceeded', observed_bytes=oversized,
                          expected_bytes=size, resume_bytes=offset)
                    break
                if updating and (size is None or current_size <= size):
                    update_progress(current_size, max(0, current_size-reported_done))
                if process.returncode == 0 and not ended:
                    if matches(partial, name):
                        publish(partial)
                        # One of several side by side had only its share of the connection: not a speed to remember.
                        if network.get('download_settings_path') and not network.get('side_by_side') and not held_back:
                            from .download_settings import record_speed
                            record_speed(Path(network['download_settings_path']).parent,
                                         max(0, current_size - offset), time.monotonic() - started)
                        source_health(network, category, name, True)
                        route_health(network, category, name, route)
                        event(network, category=category, source=name, route=route, file=path.name, action='verified', method='curl', bytes=path.stat().st_size)
                        return
                    reject(partial, 'hash-rejected')
                    if early - {name}:
                        # The beginning came from another source and may be another file's, so nothing is held against this
                        # one yet: it is asked once more, for the whole file (`early` is empty by then).
                        tries += 1
                        continue
                    if updating:
                        integrity_failed = True
                        # A corrupt retained prefix must not poison the good
                        # source. Give this source one clean fetch, then move on.
                        if offset and restart == 0:
                            restart += 1
                            continue
                        failed_sources.add(name)
                    source_health(network, category, name, False)
                    note_failure(name, route, 'integrity-mismatch', address=url)
                    event(network, category=category, source=name, file=path.name, action='fallback', reason='integrity-mismatch')
                    break
                if aside and (name, route) in unreached and not (partial.exists() and partial.stat().st_size):
                    # The whole file was refused as well, and Python had no connection: the prefix was not to blame.
                    try:
                        aside.replace(partial)
                    except OSError:
                        pass        # held by another program: it stays where it is
                    aside = None
                if offset and process.returncode == 43 and restart == 0 and partial.exists():
                    # Python goes on from the prefix where it can: a curl that refuses everything would throw it away each time
                    # the download is stopped and started again.
                    if python_instead((name, original_url, route, extra_headers)):
                        return
                    if not partial.exists() or partial.stat().st_size > offset:
                        restart += 1
                        continue        # Python got on, or found the bytes wrong: nothing to set aside
                    # curl refused an argument of the resumed request within a second (seen with hf-mirror): the
                    # prefix is set aside, not deleted, and this source is asked once for the whole file. A second
                    # 43 without a prefix is no resume matter and counts as a connection that failed.
                    event(network, category=category, source=name, route=route, file=path.name,
                          action='resume-bad-argument', resume_bytes=offset)
                    aside = retain_partial(partial, 'resume-bad-argument', network=network, category=category, source=name)
                    restart += 1
                    continue
                if offset and (process.returncode == 33 or process.returncode == 22 and status == '416') and restart == 0:
                    if model or keep_partial:
                        resume_refused = True
                        note_failure(name, route, 'source-does-not-support-range', address=url)
                        event(network, category=category, source=name, file=path.name,
                              action='resume-refused', resume_bytes=offset, reason='source-does-not-support-range')
                        break
                    # A mirror lacking Range must start over, with previous bytes kept.
                    reject(partial, 'resume-unavailable')
                    restart += 1
                    continue
                # A connection that was moving bytes and then ended with an
                # unclassified exit is an interruption, not a refusal.
                interrupted = process.returncode not in (0, 22, 33, 63) and current_size > offset
                # 43 without a prefix is what curl reports when its own wait for the network failed (easy_transfer in its
                # lib/easy.c), whatever the cause: it says nothing against the request.
                transient = (stalled or interrupted or ended == 'incomplete-answer'
                             or process.returncode in (5, 6, 7, 18, 28, 35, 43, 52, 55, 56, 92, 95)
                             or status in ('429', '500', '502', '503', '504'))
                if skip_unresolved and process.returncode == 6 and not interrupted:
                    unresolved.add((name, route))
                    transient = False
                retryable = retryable or transient or slow or faster is not None
                if keep_going and transient and current_size > offset:
                    # It was giving a moment ago: asked again where it broke off, before any other.
                    stays[name] = 1 if current_size - offset >= ROUND_PROGRESS_BYTES else stays.get(name, 0) + 1
                    if stays[name] <= STAYS:
                        retry_wait(network, 0, category=category, source=name, file=path.name, resume_bytes=current_size,
                                   reason='no-progress' if stalled else 'connection-interrupted')
                        tries += 1
                        continue
                if model and transient and restart < 2 and candidate_index + 1 == len(candidates) and process.returncode not in (5, 7):
                    retry_wait(network, restart, category=category, source=name, file=path.name,
                               resume_bytes=current_size, reason='no-progress' if stalled else 'connection-interrupted')
                    restart += 1
                    continue
                if updating and stalled:
                    failed_sources.add(name)
                reason = ended or ('no-progress' if stalled else 'slow-transfer' if slow else 'faster-source' if faster else 'curl-' + str(process.returncode))
                note_failure(name, route, reason, status, url, curl_message)
                alternatives = route_order(network, category, name, env)
                if alternatives.index(route) + 1 < len(alternatives):
                    event(network, category=category, source=name, route=alternatives[alternatives.index(route)+1],
                          file=path.name, action='route-retry', reason=reason, resume_bytes=current_size)
                else:
                    source_health(network, category, name, False)
                    if keep_going and failures[name, route]['error_class'] in NO_CONNECTION:
                        silent(name, original_url)
                    event(network, category=category, source=name, route=route, file=path.name, action='fallback', reason=reason, http_status=status, resume_bytes=current_size,
                          **(dict(detail=curl_message) if curl_message else {}))
                break
        if (no_curl or not cycle) and python_instead():
            return
        retryable = retryable or bool(no_curl and unreached)        # no connection for Python: the next round may have one, as with curl
        # Pause or start over only when a source refused the retained prefix and
        # no other source was merely slow, stalled or interrupted (it may still
        # finish from the same bytes in the next round). The last round never
        # starts over, since nothing would download afterwards.
        if (model and resume_refused and (not retryable or cycle + 1 == cycles)
                and partial.exists() and partial.stat().st_size):
            if not network.get('allow_model_restart'):
                pause_download(network, name, path, partial.stat().st_size, 'sources could not continue the retained prefix',
                               restartable=True)
            if cycle + 1 < cycles:
                event(network, category=category, source=name, file=path.name, action='restart-approved',
                      retained_bytes=partial.stat().st_size, reason='resume-unavailable')
                retain_partial(partial, 'restart-approved', network=network, category=category, source=name)
        cycle += 1
        network.pop('unreached', None)
        why = {row['error_class'] for row in failures.values()}
        if {row[0] for row in candidates} <= {name for name, _ in failures} and why <= NO_CONNECTION:
            network['unreached'] = AWAY_SECONDS if why <= NO_WAY else UNANSWERED_SECONDS
        have = partial.stat().st_size if partial.exists() else 0
        if patient and not rejected and have >= reached + ROUND_PROGRESS_BYTES:
            cycle, reached = 1, have
        if have > held:
            unreached_since, held = None, have
        elif wait_out and failures and outage_goes_on() and all(row.get('error_class') in NO_CONNECTION for row in failures.values()):
            unreached_since = unreached_since or time.monotonic()
            # Another file that goes on arriving shows that the network is there and only this file's servers are not. Those
            # of one break do not all stop in the same second. Two rounds are left for when the network is back.
            if _arrived[0] < unreached_since + TOGETHER_SECONDS:
                cycle = min(cycle, max(1, cycles - 2))
    message = 'Every download source failed for %s. Check your network or choose another connection mode in Downloads. Partial files retained' % path.name
    # Without curl the words that say so, and what to do about it, come first.
    error = DownloadError((str(no_curl) + '\n' if no_curl else '') + message + sources_text(failures.values()))
    error.no_curl = no_curl is not None
    error.attempts = [dict(source=source, route=route, reason=reason) for (source, route), reason in attempts.items()]
    error.package_attempts = list(failures.values())
    error.integrity = integrity_failed
    error.file = path.name
    if any(row.get('error_class') == 'disk-full' for row in failures.values()):
        error.__cause__ = OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))      # what disk_space.ran_out reads
    raise error


# clone() passes the remote through GIT_CONFIG_PARAMETERS and writes the sparse
# patterns itself instead of using GIT_CONFIG_COUNT (Git 2.31) or
# `sparse-checkout set --no-cone` (Git 2.35), so the Git that current Linux
# distributions ship works. MIN_GIT is the oldest Git this sequence is tested on.
MIN_GIT = (2, 17)
# Fetching without file contents and taking them at checkout (partial clone) is settled from this Git on.
PARTIAL_GIT = (2, 27)


def git_version(executable, env=None):
    """(major, minor) of a Git executable, or None when it cannot be run or read."""
    try:
        output = subprocess_output.run_external([str(executable), '--version'], env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=30, **hidden_console()).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    found = re.search(r'git version (\d+)\.(\d+)', output or '')
    return (int(found[1]), int(found[2])) if found else None


# Windows loader codes for a missing DLL, a missing export and a wrong-architecture image.
GIT_LOADER_FAILURES = {0xC0000135, 0xC0000139, 0xC000007B}


def git_https_ready(executable, env=None):
    """False when this Git's HTTPS helper cannot load its libcurl; True otherwise.

    `git --version` never loads libcurl, so a damaged Git passes it and fails at
    the first fetch. A request to a local port nobody listens on needs no network
    and reaches the helper: "connection refused" means libcurl loaded.
    """
    env = dict(env if env is not None else os.environ, NO_PROXY='*', no_proxy='*')
    try:
        result = subprocess_output.run_external(
            [str(executable), '-c', 'http.proxy=', 'ls-remote', 'https://127.0.0.1:9/probe.git'], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30, **hidden_console())
    except (OSError, ValueError, subprocess.SubprocessError):
        return True  # Not a library failure; the version check already ran the executable.
    output = (result.stdout or '').lower()
    if 'failed to load library' in output or ('libcurl' in output and 'dll' in output):
        return False
    return (result.returncode & 0xFFFFFFFF) not in GIT_LOADER_FAILURES


def old_git_message(version):
    return ('Git %d.%d is too old to download the pinned sources; FreeVideo needs Git %d.%d or newer. '
            'Click Retry installation to use FreeVideo\'s own Git.' % (*version, *MIN_GIT))


def git_parameter(value):
    """A `-c` setting quoted as Git quotes it in GIT_CONFIG_PARAMETERS."""
    return "'" + value.replace("'", "'\\''").replace('!', "'\\!'") + "'"


# A url.<base>.insteadOf rule in this computer's Git settings rewrites every address that starts with <base>, our own
# sources included (a GitHub mirror set up by hand, often one that no longer answers). Git takes the longest matching
# rule, so a rule that maps the whole address onto itself keeps that one address as it is and leaves every other setting
# (proxy, certificates, TLS backend) alone. Only a rule for the very same whole address can still win; setup checks.
def own_address(endpoint):
    """The Git setting that keeps `endpoint` from being rewritten."""
    return 'url.%s.insteadOf' % endpoint, endpoint


# The source name for one last try through this computer's own rewrite, after FreeVideo's sources failed. It starts with
# "user" so the launcher names it a custom source; the address it leads to is never written to a report.
GIT_SETTINGS_SOURCE = 'user-git-settings'
GIT_REWRITE_MESSAGE = ("This computer's Git settings rewrite this exact address to another one (a url.<address>.insteadOf rule), "
                       "so FreeVideo could not use the address it needs. To let FreeVideo use this source, remove that rule.")


def git_url(git, work, address, env):
    """The address Git will use for `address` (a remote name or a URL) after this computer's rewrite rules, or None.

    Only an address counts (scheme://… or user@host:path); anything else Git printed is no answer."""
    try:
        value = subprocess_output.output_external([str(git), '-C', str(work), 'ls-remote', '--get-url', address], env=env,
                                                  stderr=subprocess.DEVNULL, timeout=30, **hidden_console()).strip()
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return value if re.match(r'[A-Za-z][A-Za-z0-9+.-]*://|[^/\s@]+@[^:\s]+:', value) else None


# Git for Windows cannot find a repository from a working folder deeper than
# the ordinary path limit, with or without core.longpaths, and a junction does
# not help: the folder it reports is the real one. Git therefore works in a short
# real scratch folder and the finished checkout is moved into place.
GIT_FOLDER_RESERVE = 140
GIT_SCRATCH_BASE_CHARS = 80
GIT_PATH_LIMIT = 259


def git_folder_too_deep(path):
    return is_windows() and path_chars(plain(path)) + GIT_FOLDER_RESERVE > GIT_PATH_LIMIT


def git_scratch_folder():
    """A new short real folder for Git to work in, or None where none can be made."""
    bases = [tempfile.gettempdir()]
    for key in ('ProgramData', 'LOCALAPPDATA'):
        if os.environ.get(key):
            bases.append(os.path.join(os.environ[key], 'FV'))
    for base in bases:
        if path_chars(plain(base)) > GIT_SCRATCH_BASE_CHARS:
            continue
        try:
            os.makedirs(base, exist_ok=True)
            # Not tempfile.mkdtemp: since Python 3.12.4 its folder admits only its owner, and the checkout moved
            # out of it would keep that, refused to FreeVideo run by another account or without administrator rights.
            folder = Path(base) / ('fvgit-' + uuid.uuid4().hex[:12])
            folder.mkdir()
            return folder
        except OSError:
            continue
    return None


def remove_tree(path):
    def writable(function, name, _):
        os.chmod(name, 0o700)
        function(name)
    shutil.rmtree(io_path(path), onerror=writable)


RENAME_HELD_SECONDS = 8.0
HELD_FOLDER_ERRORS = (5, 32)  # Windows: access denied, sharing violation (a file inside is open elsewhere)


def _copy_checkout(source, destination, commit):
    shutil.copytree(source, destination, symlinks=True, copy_function=shutil.copyfile)
    head = io_path(destination / '.git' / 'HEAD').read_text(encoding='utf-8').strip()
    if head != commit:
        raise OSError('The copied folder is not at the pinned commit')


def rename_when_released(source, destination, commit=None, *, copy=None, sleep=time.sleep, clock=time.monotonic):
    """Put a finished download in place: a Git checkout at `commit`, or a folder that `copy(source, destination)` copies whole or not at all.

    Windows refuses to rename a folder while a program (a virus scanner, the search indexer) still has
    one of the files just written open. Such a hold is usually short, so the rename is tried again for a
    few seconds; if the folder stays held, its files are copied instead, and the copy is accepted only
    when it is whole (for a checkout: it holds the pinned commit). Any other error, and a hold that outlasts both, is raised as it came.
    """
    source, destination = io_path(source), io_path(destination)
    try:
        source.rename(destination)
        return
    except OSError as first:
        if getattr(first, 'winerror', None) not in HELD_FOLDER_ERRORS:
            raise
        failure = first
    deadline, pause = clock() + RENAME_HELD_SECONDS, .1
    while clock() < deadline:
        sleep(pause)
        pause = min(pause * 2, 1.0)
        try:
            source.rename(destination)
            return
        except OSError as again:
            if getattr(again, 'winerror', None) not in HELD_FOLDER_ERRORS:
                raise
            failure = again
    try:
        if copy:
            copy(source, destination)
        else:
            _copy_checkout(source, destination, commit)
    except BaseException as error:
        try:
            if destination.exists():
                remove_tree(destination)
        except OSError:
            pass  # Held by another program; the failure below is the one that matters.
        if not isinstance(error, Exception):
            raise
        raise failure from None


def relocate(source, destination):
    """Move a finished folder; where a rename cannot (another volume) copy it.

    A renamed folder keeps the permissions of the short folder it was made in; on Windows it is given
    those of its new place, so that it is not refused later to another run of FreeVideo (a copy has them)."""
    source, destination = io_path(source), io_path(destination)
    try:
        source.rename(destination)
    except OSError:
        pass
    else:
        from . import install_permissions
        install_permissions.reset(destination, destination.parent, reason='moving it into place')
        return
    try:
        shutil.copytree(source, destination, symlinks=True)
    except BaseException:
        if destination.exists():
            remove_tree(destination)
        raise
    remove_tree(source)


# Checks compare content only: a copy, restore or drive that changes permission
# bits, or a global line-ending setting, must not make a pinned checkout look
# edited. These settings apply to that one Git command and are never stored.
CONTENT_ONLY = ('-c', 'core.filemode=false', '-c', 'core.autocrlf=false')


def trust_own_folders(env):
    """A copy of `env` with which Git works in FreeVideo's own folders whoever Windows or the drive says owns them.

    Git refuses a repository whose folder it cannot show to belong to the current user (a drive without owners, such as
    exFAT, a network or removable drive, a folder made by an administrator or another account). The setting reaches only
    the Git processes started with this environment and is never written to a file. Git takes it from there since 2.38
    (2.35.2 to 2.37 read it only from the user's own settings)."""
    env = dict(env)
    setting, given = git_parameter('safe.directory=*'), env.get('GIT_CONFIG_PARAMETERS', '').strip()
    if setting not in given.split():
        env['GIT_CONFIG_PARAMETERS'] = (given + ' ' + setting).strip()
    return env


class GitError(subprocess.CalledProcessError):
    """A Git command that failed, with what Git said: the bare exit code (128 for nearly everything) explains nothing."""
    def __str__(self):
        words = git_words(self)
        return super().__str__() + ('\nGit said: ' + words if words else '')


# Git's refusal of a folder names the two Windows accounts, computer and user name included ("PC/name (S-1-5-21-…)").
GIT_ACCOUNT = re.compile(r"(?m)^([ \t]+)[^\n]*?(S-1-[0-9-]+)[)']*[ \t]*$")
WINDOWS_ACCOUNTS = {'S-1-5-18': 'the Windows system account', 'S-1-5-32-544': 'the Administrators group'}


def git_words(error, limit=2500):
    """What a failed Git command printed, without the names of the accounts on this computer."""
    text = '\n'.join(filter(None, (subprocess_output.decode_output(value) for value in (error.stderr, error.output))))
    text = GIT_ACCOUNT.sub(lambda found: found[1] + WINDOWS_ACCOUNTS.get(found[2], 'an account of this computer'), text)
    return log_tail(_redact(text.strip()), limit)


def _git_output(command, **options):
    """Git's output as text; a failure is a GitError, which says what Git said."""
    options.setdefault('stderr', subprocess.PIPE)
    try:
        return subprocess_output.output_external(command, **options)
    except subprocess.CalledProcessError as error:
        raise GitError(error.returncode, error.cmd, error.output, error.stderr) from None


def own_git(folder, *arguments, env=None, **options):
    """Run Git in one of FreeVideo's own checkouts and return its output. Every Git command in such a folder goes through
    here, repository_state() or clone(), so that none of them forgets what the others know (trust_own_folders)."""
    env = checkout_environment(folder, env)
    return _git_output([env.get('FREEVIDEO_GIT') or 'git', '-c', 'core.longpaths=true', '-C', str(folder), *arguments],
                       env=env, **dict(hidden_console(), **options))


def checkout_environment(path, env):
    """Git environment that reads the repository at `path` itself, never one around it, and whoever owns the folder."""
    env = trust_own_folders(os.environ if env is None else env)
    env.update(GIT_ENGLISH)
    for name in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_COMMON_DIR', 'GIT_OBJECT_DIRECTORY'):
        env.pop(name, None)
    # Without its own .git/refs (a backup that drops empty folders), Git would
    # otherwise climb to an enclosing repository and report that one's HEAD.
    env['GIT_CEILING_DIRECTORIES'] = os.path.dirname(os.path.abspath(str(path)))
    return env


def sparse_pathspecs(patterns):
    """Pathspecs equal to anchored, literal sparse patterns, or None when they cannot be expressed."""
    specs = []
    for pattern in patterns:
        pattern = pattern.strip()
        if not pattern or pattern.startswith('#'):
            continue
        if not pattern.startswith('/') or any(c in pattern for c in '!*?[\\'):
            return None
        name = pattern.strip('/')
        if not name:
            return None
        specs.append(':(top,literal)' + name)
    return specs or None


def sparse_enabled(path, git, env):
    value = config_value(path, 'core.sparseCheckout', git, env) or ''
    return value.lower() in ('true', 'yes', 'on', '1')


def sparse_patterns(path, git, env):
    """The sparse checkout patterns the checkout at `path` uses, or None."""
    if not sparse_enabled(path, git, env):
        return None
    try:
        text = io_path(Path(path) / '.git' / 'info' / 'sparse-checkout').read_text(encoding='utf-8')
    except OSError:
        return None
    return [line.strip() for line in text.splitlines() if line.strip()]


def checkout_status(path, git, env, hidden, *, filemode=False):
    """`git status` lines for tracked files, limited to the sparse checkout when there is one.

    Git 2.37 and newer report a file that appears at a path outside the sparse
    patterns; such a file is not part of what FreeVideo uses.
    """
    specs = sparse_pathspecs(sparse_patterns(path, git, env) or [])
    settings = CONTENT_ONLY if not filemode else ('-c', 'core.filemode=true', '-c', 'core.autocrlf=false')
    return _git_output([git, '-c', 'core.longpaths=true', '-C', str(path), *settings, 'status', '--porcelain',
                        '--untracked-files=no', *(['--', *specs] if specs else [])], env=env, **hidden)


def repository_state(path, git, env, revision='HEAD', **options):
    """What `revision` is and what content changes the checkout at `path` has."""
    path = Path(path)
    prefix = [git, '-c', 'core.longpaths=true']
    hidden = dict(hidden_console(), **options)
    env = checkout_environment(path, env)
    if not git_folder_too_deep(path):
        head = _git_output([*prefix, '-C', str(path), *CONTENT_ONLY, 'rev-parse', revision], env=env, **hidden).strip()
        dirty = checkout_status(path, git, env, hidden)
        return head, dirty
    # Name the repository instead of entering it. If Git cannot read it this
    # way, HEAD is read from the file and local changes cannot be checked.
    git_dir = '--git-dir=' + str(path / '.git')
    folder = tempfile.gettempdir()
    try:
        head = _git_output([*prefix, git_dir, *CONTENT_ONLY, 'rev-parse', revision], cwd=folder, env=env, **hidden).strip()
        dirty = _git_output([*prefix, git_dir, *CONTENT_ONLY, 'diff-index', '--cached', '--name-only', 'HEAD'],
                            cwd=folder, env=env, **hidden)
    except (subprocess.CalledProcessError, OSError):
        # Git also refuses a --git-dir this long, so read what is asked from the files.
        head = stored_head(path)
        if revision == 'HEAD':
            return head, ''
        tree = stored_tree(path, head) if revision == 'HEAD^{tree}' else None
        if tree is None:
            raise
        return tree, ''
    return head, dirty


def stored_reference(path, name):
    """The commit a reference such as refs/heads/main names, from its file or packed-refs, or None."""
    try:
        return io_path(path / '.git' / name).read_text(encoding='utf-8').strip()
    except OSError:
        pass
    try:
        packed = io_path(path / '.git' / 'packed-refs').read_text(encoding='utf-8')
    except OSError:
        return None
    for line in packed.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == name and not line.startswith(('#', '^')):
            return parts[0]
    return None


def stored_head(path):
    """The commit .git/HEAD names, following a symbolic reference such as `ref: refs/heads/main`."""
    head = io_path(path / '.git' / 'HEAD').read_text(encoding='utf-8').strip()
    if head.startswith('ref:'):
        return stored_reference(path, head.split(None, 1)[1].strip()) or head
    return head


def stored_tree(path, commit):
    """The tree named by a loose commit object, or None (packed or missing objects)."""
    import zlib
    try:
        if commit.startswith('ref:'):
            commit = stored_reference(path, commit.split(None, 1)[1].strip())
        raw = zlib.decompress(io_path(path / '.git' / 'objects' / commit[:2] / commit[2:]).read_bytes())
    except (OSError, ValueError, IndexError, TypeError, zlib.error):
        return None
    header, _, body = raw.partition(b'\0')
    first = body.split(b'\n', 1)[0]
    if header.startswith(b'commit ') and first.startswith(b'tree ') and len(first) == 45:
        return first[5:].decode('ascii')
    return None


def status_paths(lines):
    return [line[3:].split(' -> ')[-1] for line in (lines or '').splitlines() if len(line) > 3]


def config_value(path, key, git, env):
    """A value from the checkout's own config file (readable even where Git cannot open the repository)."""
    try:
        result = subprocess_output.run_external(
            [git, 'config', '--file', str(Path(path) / '.git' / 'config'), '--get', key], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, **hidden_console())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def same_source(first, second):
    def normal(url):
        url = url.strip().rstrip('/')
        return url[:-4] if url.endswith('.git') else url
    return normal(first) == normal(second)


# Why a folder in `vendor` is not a checkout clone() made: it came from another address (its own origin), it is a Git
# worktree or submodule of another repository (.git is a file), or its sparse checkout is not the one clone() sets.
# Only the kind reaches the report, never the address, which can name a private repository or carry a token.
FOREIGN_KINDS = ('other-origin', 'worktree', 'sparse')


def foreign_checkout(target, url, sparse, git, env, earlier_full=False):
    """None when `target` is a checkout FreeVideo made itself and may set aside; otherwise why not.

    Only dependency folders directly in a FreeVideo `vendor` folder qualify ('outside-vendor' otherwise), and
    only when the checkout is set up as clone() leaves it: the same sparse patterns, or (without them) no origin or
    the same origin (FOREIGN_KINDS otherwise). A ComfyUI the user works in is never replaced: its custom nodes and
    models live inside it. With `earlier_full`, a full checkout of the same origin (what FreeVideo made before it
    downloaded only the files the patterns keep) is FreeVideo's own too.
    """
    target = Path(target)
    if target.parent.name != 'vendor':
        return 'outside-vendor'
    if not io_path(target / '.git').is_dir():
        return 'worktree'
    enabled = sparse_enabled(target, git, env)
    if sparse:
        try:
            patterns = io_path(target / '.git' / 'info' / 'sparse-checkout').read_text(encoding='utf-8').split()
        except OSError:
            patterns = None
        if enabled and patterns == [p.strip() for p in sparse]:
            return None
        if not (earlier_full and not enabled):
            return 'sparse'
    if enabled:
        return 'sparse'
    origin = config_value(target, 'remote.origin.url', git, env)
    return None if origin is None or same_source(origin, url) else 'other-origin'


def owned_checkout(target, url, sparse, git, env):
    """Whether `target` is a checkout FreeVideo made itself and may set aside (see foreign_checkout)."""
    return foreign_checkout(target, url, sparse, git, env) is None


def mismatch_message(target, git, env, head, commit, dirty, foreign=None):
    """A specific description of how an existing checkout differs, naming only its folder and files.

    foreign: why foreign_checkout did not take the folder for FreeVideo's own. A folder in `vendor` that FreeVideo did
    not download is said to be one, and named as vendor\\<name> too: reports keep only the last part of a path, and
    the models folder can hold a folder of the same name."""
    target = Path(target)
    details = []
    if head is None:
        details.append('Its version could not be read.')
    elif head != commit:
        details.append('It holds a different version.')
    changed = status_paths(dirty)
    if changed:
        shown = ', '.join(changed[:8]) + (' and %d more' % (len(changed) - 8) if len(changed) > 8 else '')
        details.append('Files with changed content (%d): %s.' % (len(changed), shown))
    if head is not None:
        try:
            with_modes = status_paths(checkout_status(target, git, checkout_environment(target, env),
                                                      dict(hidden_console(), timeout=60), filemode=True))
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
            with_modes = []
        modes = [name for name in with_modes if name not in set(changed)]
        if modes:
            details.append('1 other file differs only in permissions, which does not block installation.'
                           if len(modes) == 1 else
                           '%d other files differ only in permissions, which do not block installation.' % len(modes))
    if foreign in FOREIGN_KINDS:
        details.append('FreeVideo did not download this folder and has not changed it.')
    shown = target
    if target.parent.name == 'vendor':
        shown = '%s (the %s folder inside the FreeVideo folder)' % (target, os.path.join('vendor', target.name))
    return ('A dependency folder differs from the version FreeVideo needs: %s. %s '
            'Rename or move this folder, then choose "Retry installation". FreeVideo will then download a new copy.'
            % (shown, ' '.join(details)))


# Git reads a checkout's settings from .git\config by its ordinary path, even in
# the deep-folder branch above. Past the path limit it cannot tell whether
# FreeVideo made the folder, and a new copy in the same place could not be read
# either, so such a folder is reported before anything is renamed.
GIT_SETTINGS_SUFFIX = '\\.git\\config'


def git_settings_out_of_reach(path):
    return is_windows() and path_chars(plain(path)) + len(GIT_SETTINGS_SUFFIX) > GIT_PATH_LIMIT


def path_too_long_message(target):
    return ('The path of the dependency folder %s is too long for Git to read. Install FreeVideo in a folder '
            'with a shorter path, such as D:\\FreeVideo, then click "Retry installation". '
            'The folder was left unchanged.' % plain(target))


REPLACED_MARKER = 'freevideo-replaced'


def set_aside(target):
    """Rename an outdated checkout to `<name>.replaced-<time>` beside it; return the new path."""
    old = target.with_name('%s.replaced-%s' % (target.name, time.strftime('%Y%m%d-%H%M%S')))
    if io_path(old).exists():
        old = old.with_name('%s-%d' % (old.name, time.time_ns()))
    try:
        io_path(target).rename(io_path(old))
    except OSError as error:
        raise ValueError('FreeVideo could not rename the dependency folder %s to replace it. Close programs that '
                         'use this folder, then retry installation. The folder was left unchanged.' % target) from error
    try:
        io_path(old / '.git' / REPLACED_MARKER).write_text(target.name + '\n', encoding='utf-8')
    except OSError:
        pass  # Without the marker the folder is never removed automatically.
    return old


def remove_earlier_replaced(target, keep):
    """Remove older folders set_aside() made for `target`; never another folder."""
    pattern = re.compile(re.escape(target.name) + r'\.replaced-\d{8}-\d{6}(-\d+)?')
    try:
        candidates = list(io_path(target.parent).glob(target.name + '.replaced-*'))
    except OSError:
        return  # The folder cannot be listed now; a later replacement tries again.
    for path in candidates:
        if (path.name == keep.name or not pattern.fullmatch(path.name) or path.is_symlink()
                or not (path / '.git' / REPLACED_MARKER).is_file()):
            continue
        try:
            remove_tree(path)
        except OSError:
            pass  # Held by another program; a later replacement tries again.


REPOSITORY_RETRY_SECONDS = (1, 3, 10)


def repository_missing(error):
    """Git's answer when the folder `git init` just made is not a repository."""
    text = str(error).lower()
    return 'not in a git directory' in text or 'not a git repository' in text


def repository_missing_message(target):
    return ('FreeVideo could not keep the Git repository it created for %s: its files disappeared right after Git '
            'wrote them. Another program on this computer, such as security software, or the drive may be removing '
            'or blocking them. Allow FreeVideo\'s folder in that program or install to another drive, then retry '
            'installation.' % Path(target).name)


def windows_store_retry(error):
    """Whether a failed Git fetch is worth one more try with the Windows certificate store.

    A Git built with OpenSSL trusts only the certificates in its own bundle. A program that
    inspects HTTPS traffic (security software, a company or school proxy) signs it with a root
    that only the Windows store holds, so the browser works and Git reports an unknown issuer.
    Git's other backend (Schannel) reads the Windows store; the check itself stays on.
    """
    text = str(error).lower()
    # Git's own wording is "SSL certificate OpenSSL verify result" in newer builds and "SSL certificate
    # problem" in older ones; a Schannel Git already reads the store and names itself in its errors.
    return (is_windows() and failure_reason(error)[0] == 'tls' and 'certificate' in text
            and not any(word in text for word in ('schannel', 'sec_e_', 'crypt_e_')))


# Git on Windows with Schannel refuses a server whose certificate it could not check for revocation, as curl does
# (REVOCATION_UNKNOWN): only these two errors, on Git's own "unable to access '<address>': schannel:" line.
GIT_REVOCATION_UNKNOWN = re.compile(r"^fatal: unable to access '[^'\n]*': schannel: [^\n]*?(?:\bCRYPT_E_NO_REVOCATION_CHECK\b|"
                                    r"\bCRYPT_E_REVOCATION_OFFLINE\b|\(0x8009201[23]\))", re.M)
# Git for Windows (2.26 and later) then goes on when the revocation status cannot be learned; the certificate, its chain
# and the host name are still checked, and a certificate known to be revoked still fails. Its default is the same unless
# a setting asks for the strict check. Never `false`, which turns the check off.
GIT_REVOKE_BEST_EFFORT = 'http.schannelCheckRevoke=best-effort'


def git_revocation_retry(error):
    """Whether a failed Git fetch is worth one more try with the revocation check done on a best-effort basis."""
    return is_windows() and bool(GIT_REVOCATION_UNKNOWN.search(str(error)))


def clone(target, url, commit, *, sparse=None, partial=False, run=None, network=None, env=None):
    """Fetch only the pinned commit, atomically; never reset existing checkouts.

    With `sparse` and `partial`, only the files the patterns keep are downloaded: the fetch leaves file contents
    out and the checkout takes the ones it needs from the same source. A Git older than PARTIAL_GIT, or a source
    that cannot serve them that way, gets the whole commit as before; an earlier full checkout FreeVideo made
    itself stays its own.

    An existing checkout at the pinned commit with unchanged content is used
    as it is. One FreeVideo made itself in its `vendor` folder that holds
    another version or changed content is replaced by a fresh verified
    download; the old folder is kept beside it as `<name>.replaced-<time>`.
    Any other differing folder is reported, never changed.
    """
    target = Path(target)
    network = installed_plan(env) if network is None else network
    env = proxy_environment(env)
    env.update(GIT_TERMINAL_PROMPT='0', GIT_HTTP_LOW_SPEED_LIMIT='1024', GIT_HTTP_LOW_SPEED_TIME='20', **GIT_ENGLISH)
    env = trust_own_folders(env)
    git = env.get('FREEVIDEO_GIT') or 'git'
    replacing = False
    if io_path(target).exists():
        if not io_path(target / '.git').exists():
            raise ValueError('Existing dependency is not a Git checkout of the pinned source: ' + str(target))
        try:
            head, dirty = repository_state(target, git, env)
        except (subprocess.CalledProcessError, OSError) as error:
            head, dirty = None, ''  # Git cannot read it as a repository of its own.
            print('Git could not read %s: %s' % (target.name, error), file=sys.stderr, flush=True)
        if head == commit and not dirty:
            return target
        if target.parent.name == 'vendor' and git_settings_out_of_reach(target):
            raise ValueError(path_too_long_message(target))
        foreign = foreign_checkout(target, url, sparse, git, env, earlier_full=partial)
        if foreign:
            if foreign in FOREIGN_KINDS:
                event(network, category='git', file=target.name, action='foreign-checkout', reason=foreign)
            raise ValueError(mismatch_message(target, git, env, head, commit, dirty, foreign))
        replacing = True
        event(network, category='git', file=target.name, action='replace-planned', commit=commit,
              reason='unreadable' if head is None else 'other-version' if head != commit else 'changed-content',
              changed_files=len(status_paths(dirty)))
    version = git_version(git, env) if replacing or not io_path(target).exists() else None
    if version and version < MIN_GIT:
        raise RuntimeError(old_git_message(version))
    def execute(label, command):
        command = [git, '-c', 'core.longpaths=true', *command[1:]]
        if run:
            return run(label, command, env=env)
        result = subprocess_output.run_external(list(map(str, command)), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **hidden_console())
        if result.returncode:
            failure = RuntimeError(log_tail(result.stdout, 2500))
            failure.returncode = result.returncode
            raise failure
    io_path(target.parent).mkdir(parents=True, exist_ok=True)
    candidates = urls(dict(network, sources=dict(network.get('sources', {}), github=network.get('sources', {}).get('git', [{'id': 'official'}]))), 'github', url, env)
    configured_env = env
    # A depth-1 fetch cannot continue an earlier attempt, so what a past run left beside the target is only waste.
    for stale in io_path(target.parent).glob(target.name + '.partial-*'):
        try:
            remove_tree(stale)
        except OSError:
            pass  # Held by another program; the download goes on and a later run tries again.
    attempts = []
    filtering = bool(partial and sparse and version and version >= PARTIAL_GIT)
    queue = [(name, endpoint, route, filtering) for name, endpoint in candidates
             for route in route_order(network, 'git', name, configured_env)]
    rewritten = False
    for position, (name, endpoint, route, filtered) in enumerate(queue):
        env = route_environment(network, 'git', name, configured_env, route)
        revocation_retried = False
        temporary = target.with_name(target.name + '.partial-' + str(time.time_ns()))
        event(network, category='git', source=name, route=route, file=target.name, action='attempt', commit=commit)
        scratch = git_scratch_folder() if git_folder_too_deep(temporary) else None
        work = scratch / 'repo' if scratch else temporary
        started = time.monotonic()
        fetching = fetched = False  # The filtered fetch was asked for / worked; what fails after it is the checkout.
        try:
            execute(target.name + '-init-' + name, ['git', 'init', '--quiet', work])
            # Never depend on a user's global CRLF conversion or long-path
            # settings when constructing the exact official patched tree.
            try:
                execute(target.name + '-line-endings', ['git', '-C', work, 'config', 'core.autocrlf', 'false'])
            except RuntimeError as error:
                if not repository_missing(error):
                    raise
                # Git reported success for `init`, yet the repository is not there: something
                # removed or blocked its files right after they were written. Start the
                # repository again a few times before giving up with a plain explanation.
                for pause in REPOSITORY_RETRY_SECONDS:
                    event(network, category='git', source=name, route=route, file=target.name, action='repository-missing',
                          commit=commit, wait_seconds=pause, head_present=io_path(work / '.git' / 'HEAD').is_file())
                    try:
                        remove_tree(work)
                    except OSError:
                        pass  # Held by another program; init below reports it if it matters.
                    time.sleep(pause)
                    execute(target.name + '-init-' + name, ['git', 'init', '--quiet', work])
                    try:
                        execute(target.name + '-line-endings', ['git', '-C', work, 'config', 'core.autocrlf', 'false'])
                        break
                    except RuntimeError as again:
                        if not repository_missing(again):
                            raise
                else:
                    raise RuntimeError(repository_missing_message(target)) from error
            execute(target.name + '-long-paths', ['git', '-C', work, 'config', 'core.longpaths', 'true'])
            if sparse:
                # The patterns file with cone mode off is what `sparse-checkout
                # set --no-cone` writes; every Git reads it at checkout.
                execute(target.name + '-sparse', ['git', '-C', work, 'config', 'core.sparseCheckout', 'true'])
                execute(target.name + '-sparse-cone', ['git', '-C', work, 'config', 'core.sparseCheckoutCone', 'false'])
                io_path(work / '.git' / 'info').mkdir(exist_ok=True)
                io_path(work / '.git' / 'info' / 'sparse-checkout').write_text(''.join(p + '\n' for p in sparse), encoding='utf-8')
            # The URL reaches Git the way `git -c` hands settings to its own
            # children, in every Git version: never in process arguments, logs
            # or the repository's config, even if the fetch is killed.
            original = env
            own = name != GIT_SETTINGS_SOURCE
            if own and not rewritten and git_url(git, work, endpoint, env) not in (None, endpoint):
                # This computer rewrites our address. Our sources go first as published; its own rewrite gets one
                # try at the end, so a hand-made mirror that works there still helps. Only that it happened is logged.
                rewritten = True
                event(network, category='git', source=name, route=route, file=target.name, action='git-url-rewrite')
                queue.append((GIT_SETTINGS_SOURCE, endpoint, route_order(network, 'git', name, configured_env)[0], filtering))
            env = dict(env, GIT_CONFIG_PARAMETERS=' '.join(filter(None, (
                env.get('GIT_CONFIG_PARAMETERS', '').strip(), git_parameter('remote.origin.url=' + endpoint),
                *([git_parameter('%s=%s' % own_address(endpoint))] if own else ())))))
            if own and git_url(git, work, 'origin', env) not in (None, endpoint):
                # A rule for this very address wins over ours: say so instead of reaching another host.
                failure = RuntimeError(GIT_REWRITE_MESSAGE)
                failure.error_class = 'git-rewrite'
                raise failure
            fetch = ['git', '-C', work, '-c', 'fetch.fsckObjects=true', 'fetch', '--depth=1', '--no-tags', 'origin', commit]
            settings = []  # What the fetch that worked added with -c; the checkout below repeats it.
            if filtered:
                # As `git clone --filter` sets up a repository, so that the checkout may take the missing files from origin.
                for key, value in (('core.repositoryformatversion', '1'), ('extensions.partialClone', 'origin'),
                                   ('remote.origin.promisor', 'true'), ('remote.origin.partialclonefilter', 'blob:none')):
                    execute(target.name + '-partial', ['git', '-C', work, 'config', key, value])
                fetch[-2:-2] = ['--filter=blob:none']
            try:
                fetching = filtered
                try:
                    execute(target.name + '-fetch-' + name, fetch)
                except RuntimeError as first:
                    if git_revocation_retry(first):
                        # Once per source and route, as for curl; the report says so.
                        revocation_retried = True
                        event(network, category='git', source=name, route=route, file=target.name,
                              action='revocation-best-effort', reason='revocation-status-unavailable')
                        try:
                            settings = ['-c', GIT_REVOKE_BEST_EFFORT]
                            execute(target.name + '-fetch-revocation-' + name, fetch[:3] + settings + fetch[3:])
                        except RuntimeError as second:
                            # A Git older than that value reads it as a yes/no setting and refuses it, in words that say
                            # nothing about the download: the first error stays the one reported then.
                            unsupported = re.search(r"bad (?:boolean|numeric) config value 'best-effort'", str(second), re.I)
                            raise first if unsupported else second from None
                    elif windows_store_retry(first):
                        event(network, category='git', source=name, route=route, file=target.name, action='certificate-store-retry',
                              reason='windows-certificate-store')
                        try:
                            settings = ['-c', 'http.sslBackend=schannel']
                            execute(target.name + '-fetch-windows-store-' + name, fetch[:3] + settings + fetch[3:])
                        except RuntimeError as second:
                            # A Git without that backend says so in words that say nothing about the
                            # download; the first error stays the one reported then.
                            unsupported = 'unsupported ssl backend' in str(second).lower()
                            raise second if failure_reason(second)[0] == 'tls' and not unsupported else first from None
                    else:
                        raise
                if filtered:
                    fetched = True
                    # The files the patterns keep are downloaded here, from the same address and with the same settings.
                    execute(target.name + '-checkout', ['git', '-C', work, *settings, 'checkout', '--detach', commit])
            finally:
                env = original
            if not filtered:
                execute(target.name + '-checkout', ['git', '-C', work, 'checkout', '--detach', commit])
            actual = _git_output([git, '-c', 'core.longpaths=true', '-C', str(work), 'rev-parse', 'HEAD'], env=env, **hidden_console()).strip()
            if actual != commit:
                raise ValueError('Downloaded source did not match its pinned commit')
            if scratch:
                relocate(work, temporary)
            old = set_aside(target) if replacing else None
            try:
                rename_when_released(temporary, target, commit)
            except OSError as error:
                if old is None:
                    raise
                try:
                    io_path(old).rename(io_path(target))
                except OSError:
                    raise ValueError('FreeVideo could not put the new copy of %s in place, and the previous files '
                                     'are now in %s. Close programs that use these folders, then retry '
                                     'installation.' % (target, old)) from error
                try:
                    io_path(target / '.git' / REPLACED_MARKER).unlink()
                except OSError:
                    pass
                raise ValueError('FreeVideo could not put the new copy of %s in place. Close programs that use '
                                 'this folder, then retry installation. The folder was left unchanged.' % target) from error
            if old is not None:
                event(network, category='git', file=target.name, action='replaced', commit=commit, kept=old.name)
                remove_earlier_replaced(target, old)
            source_health(network, 'git', name, True)
            route_health(network, 'git', name, route)
            event(network, category='git', source=name, route=route, file=target.name, action='verified', commit=commit)
            return target
        except RuntimeError as error:
            # The last try through this computer's own rewrite never ends the download with its own error.
            if fetched or fetching and not retryable(error):
                # The commit came and its files did not, or the filtered request itself was refused for a reason other
                # than the network: this source (or a proxy or mirror between) may serve only whole commits, refusing
                # single files with any HTTP error, or a filtered request with a protocol error. The same source and
                # route is tried once more for the whole commit, as before. A network failure of the fetch moves on to
                # the next source, and a failure before the fetch is reported, as always.
                event(network, category='git', source=name, route=route, file=target.name, action='filter-fallback',
                      reason=failure_reason(error)[0])
                queue.insert(position + 1, (name, endpoint, route, False))
                continue
            if not retryable(error) and not getattr(error, 'error_class', None) and name != GIT_SETTINGS_SOURCE:
                raise
            source_health(network, 'git', name, False)
            error_class, message = failure_reason(error)
            if getattr(error, 'error_class', None):
                error_class, message = error.error_class, str(error)
            # Where this computer's rewrite leads stays out of the report: it can name a private mirror, an address, a path
            # or an organisation. That row keeps only the kind of failure and its time, never Git's own words.
            host = '' if name == GIT_SETTINGS_SOURCE else _host(endpoint)
            if name == GIT_SETTINGS_SOURCE:
                message = ''
            attempt = proxy_row(_source_row(name, route, host, error_class, message, time.monotonic() - started,
                                            returncode=exit_code(error),
                                            **(dict(revocation_check='best-effort') if revocation_retried else {})),
                                configured_env, route, git=True)
            attempts.append(attempt)
            event(network, category='git', source=name, route=route, file=target.name, action='fallback',
                  reason='network-fetch-failed', host=attempt['host'], error_class=attempt['error_class'], message=message,
                  returncode=attempt['returncode'], elapsed_seconds=attempt['elapsed_seconds'],
                  **({'proxy_from': attempt['proxy_from']} if attempt.get('proxy_from') else {}))
        finally:
            # Best effort: a file still held by antivirus or git.exe must not replace the
            # error being handled or stop the fallback to the next source.
            for leftover in (scratch, io_path(temporary)):
                try:
                    if leftover and leftover.exists():
                        remove_tree(leftover)
                except OSError:
                    pass
    failure = RuntimeError('All Git sources failed. Check your network or connection mode in Downloads.'
                           + sources_text(attempts, target.name))
    failure.package_attempts = attempts
    raise failure
