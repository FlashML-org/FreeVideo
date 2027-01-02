"""ComfyUI launcher control plane. No Torch, package installs in the host, or models.

The existing Setup service owns the engine plan, approval, downloads and repair.
Only our node entry point and our template are installed in the selected ComfyUI.
An existing server is never stopped by this launcher.
"""
import errno
import hashlib
import ipaddress
import re
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request

from .base_model import none_installed
from .comfy_bridge import installation
from . import disk_space, launch_view, loopback
from .comfy_environment import isolated_environment
from .comfy_setup import Setup, SetupRunner
from .desktop_runtime import materialize_source, own_code_broken, source_release
from .monitoring import replace_bytes, save
from .long_paths import io_path, resolved, plain, plain_error, plain_errors
from .app_entry import base_url, page_url
from .portable import follow_list
from .bootstrap import INSTALL_WAIT
from . import engine_binding, engine_bytecode, engine_install, installed_files, kept_records, package_updates, page_environment, processes, lan_password
from . import service_ready, source_bytecode, start_steps, uv_restore

PROTOCOL = 1
TEMPLATE = 'FreeVideo-All-in-One.json'
# Best-effort cancellation must not hold application shutdown hostage. The
# daemon's join is a wall-clock bound even if a server trickles HTTP bytes.
SHUTDOWN_CANCEL_SECONDS = 3.
# What a task this launcher stopped says; failure_details shows it as a stop, not as an error.
STOPPED = 'Stopped; files retained'
SHUTDOWN_REQUEST_SECONDS = .5
# After this long the card says ComfyUI is still loading; the wait goes on while the process lives, and past
# the limit for as long as it works (start_steps.Working): a slow or busy drive has no longest time.
# The log is no signal: importing Torch and its libraries can print nothing for minutes.
START_WAIT_SECONDS = 180
START_WAIT_LIMIT_SECONDS = 600
# Each start of the page service carries a one-time token; its handshake (/freevideo/launcher) returns it, so the launcher
# knows the answer is this start's and not another program's at the same address.
START_TOKEN_ENV = 'FREEVIDEO_START_TOKEN'
# Answers that are not this start's for this long (another program answers at the address, or something on the computer
# breaks local connections): the service moves once to a free port; if that does not help either, the start ends.
WRONG_ANSWER_SECONDS = 30
SHUTDOWN_POLL_SECONDS = .1


def announce_stop(url, reason=None, timeout=2):
    """Tell the open pages that this end is the user's, so they do not report a crash. A server that does not answer
    is stopped all the same."""
    try:
        request = Request(loopback_url(url) + '/freevideo/launcher/stopping', data=json.dumps({'reason': reason} if reason else {}).encode(),
                          headers={'Content-Type': 'application/json'}, method='POST')
        with loopback.opener().open(request, timeout=timeout):
            pass
    except (OSError, ValueError) as error:
        if not ask_unreachable(url, error, 'stopping', timeout=timeout, reason=reason):
            return
    # The message is sent from the server's own loop: give it a moment before the process ends.
    time.sleep(.3)


def wait_unanswered(url, seconds=3.):
    """After an end by force: until nothing listens at the address any more, so the next start gets it and the open pages
    find it there."""
    from urllib.parse import urlsplit
    there = urlsplit(url)
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        try:
            loopback.connect((there.hostname, there.port), timeout=.3).close()
        except (OSError, ValueError):
            return
        time.sleep(.05)


def cancel_running_generation(url):
    """Use the page's request-local cancel route, then wait until those requests end.

    The bridge writes its existing durable cancellation receipt before stopping
    the CLI, so a request has its receipt once it leaves the running queue. No
    receipt is invented here when ComfyUI cannot answer. Requests still waiting
    in the queue never launched a worker; stopping the server discards them.
    """
    deadline = time.monotonic() + SHUTDOWN_CANCEL_SECONDS
    stopped = threading.Event()

    def timeout():
        remaining = deadline - time.monotonic()
        if stopped.is_set() or remaining <= 0:
            raise TimeoutError('Shutdown cancellation deadline')
        return min(SHUTDOWN_REQUEST_SECONDS, remaining)

    def cancel_and_wait():
        try:
            requested = set()
            while True:
                queue = get_json(url + '/queue', timeout=timeout())
                running = queue['queue_running']
                targets = [(row[1], str(node)) for row in running
                           for node, value in row[2].items()
                           if value.get('class_type') == 'FreeVideoGenerate']
                fresh = [target for target in targets if target not in requested]
                # Done once nothing new is generating and every cancelled request has
                # ended. An idle queue (or another node type) needs no wait at all.
                if not fresh and not any(target in requested for target in targets):
                    return
                for prompt_id, node_id in fresh:
                    request = Request(url + '/freevideo/cancel',
                        data=json.dumps(dict(prompt_id=prompt_id, node_id=node_id)).encode(),
                        headers={'Content-Type': 'application/json'}, method='POST')
                    with loopback.opener().open(request, timeout=timeout()) as reply:
                        reply.read(4096)
                    requested.add((prompt_id, node_id))
                stopped.wait(min(SHUTDOWN_POLL_SECONDS, timeout()))
        except Exception:
            # Missing route, malformed queue, timeout and HTTP errors all fall
            # back to the same process-tree stop. Shutdown never depends on it.
            return

    worker = threading.Thread(target=cancel_and_wait, name='FreeVideo shutdown cancellation', daemon=True)
    worker.start()
    worker.join(max(0., deadline - time.monotonic()))
    stopped.set()


RUNS_KEPT = 10
RUN_NAME = re.compile(r'^\d{8}T\d{6}-[0-9a-f]{8}$')


def prune_runs(folder, *, keep, limit=RUNS_KEPT):
    """Keep the newest ``limit`` ComfyUI run folders (their logs can hold file names and prompts); never ``keep``.

    Only folders this launcher named are touched; whatever cannot be removed now stays for the next start."""
    try:
        runs = sorted((item for item in Path(folder).iterdir() if RUN_NAME.match(item.name) and item.is_dir()),
                      key=lambda item: item.name)
    except OSError:
        return
    for old in runs[:max(0, len(runs) - limit)]:
        if old.name != Path(keep).name:
            shutil.rmtree(old, ignore_errors=True)


class OlderLauncher(ValueError):
    def __init__(self, launcher_label, installed_label):
        self.launcher_label = launcher_label
        self.installed_label = installed_label
        super().__init__(f'This launcher ({launcher_label}) is older than the installed FreeVideo '
                         f'({installed_label}); nothing was changed.')


@plain_errors
def check_source_release(source, installed):
    """Reject only a provably older source, before any installation writes."""
    from .release_notes import label, older
    if not isinstance(installed, (str, Path)) or not installed:
        return
    source, installed = resolved(source), resolved(installed)
    if not installed.is_dir() or source == installed:
        return
    candidate, current = source_release(source), source_release(installed)
    if older(candidate, current):
        raise OlderLauncher(label(candidate), label(current))


def disk_is_there(*folders):
    """Before the first folder is made: on a disk that is not there, Windows only says that a path was not found."""
    from . import disk_space
    for folder in folders:
        if disk_space.away(folder):
            raise ValueError(disk_space.NOT_CONNECTED % plain(folder))


@plain_errors
def check_installed_sources(source, root, engine):
    """Either the installation's record or the machine record can identify the installed code."""
    found = installed_files.recorded(engine, root)
    if found:
        check_source_release(source, found['source'])
    try:
        value = json.loads((io_path(engine) / 'machine.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return
    if isinstance(value, dict):
        check_source_release(source, value.get('source'))


@plain_errors
def kept_python(files, engine, saved, machine=None):
    """The Python the launcher's settings name. FreeVideo's page runs in its own environment whatever this says
    (Controller._page_python); in a ComfyUI it stays the one ComfyUI ran in, which an earlier FreeVideo reads when the
    user goes back to it, and is '' when that is not known (it looks for it then)."""
    page = page_environment.python(engine, borrowed=True)
    if installed_files.is_comfyui(files):
        return plain(saved) if saved and plain(saved) != page and io_path(saved).is_file() else ''
    return page or (plain(machine['python']) if machine else page_environment.base_python(engine) or '')


@plain_errors
def managed_frontend(selected):
    """Identify our frontend even after reopening makes `separate` false.

    Do not resolve the executable: venv Python is a symlink on Linux, but its
    environment and installed packages still belong to the venv directory.
    """
    python = io_path(os.path.abspath(selected['python']))
    environment = python.parent.parent
    return (python.parent.name in ('Scripts', 'bin')
            and (environment.name == page_environment.NAME or environment.name.startswith('comfyui-'))
            and environment.parent.resolve() == (io_path(selected['engine']) / 'envs').resolve())


def local_url(value):
    value = value.strip() or 'http://127.0.0.1:8188'
    parsed = urlsplit(value if '://' in value else 'http://' + value)
    host = parsed.hostname
    try:
        ip = ipaddress.ip_address(host) if host != 'localhost' else None
    except ValueError:
        raise ValueError('Enter localhost or an IP address of this computer, for example http://127.0.0.1:8188.') from None
    if (parsed.scheme != 'http' or not host or (ip is not None and ip.is_multicast)
            or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('', '/')):
        raise ValueError('Enter localhost or an IP address of this computer, for example http://127.0.0.1:8188.')
    port = parsed.port if parsed.port is not None else 80
    if not 1 <= port <= 65535:
        raise ValueError('Invalid port')
    return urlunsplit(('http', parsed.netloc, '', '', ''))


def loopback_url(value):
    """The launcher's browser and control requests always use IPv4 loopback."""
    parsed = urlsplit(value)
    return urlunsplit(('http', '127.0.0.1:%d' % (parsed.port or 80), parsed.path, parsed.query, parsed.fragment))


def loopback_host(hostname):
    try:
        return hostname == 'localhost' or ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def network_access(url, lan, host=None):
    """(address of the page, whether LAN access is on, its one address or None) for a saved or typed address.

    An address other devices can reach asks for LAN access: the page itself answers only this computer, and they come
    through the access proxy, with its link. 0.0.0.0 opens every address; one address of this computer only that one, also
    after LAN access was off for a while."""
    hostname = urlsplit(url).hostname
    if loopback_host(hostname):
        return url, lan is True, host or None
    return loopback_url(url), True, None if ipaddress.ip_address(hostname).is_unspecified else hostname


def listen_hosts(hostname):
    # A specific interface (including IPv6 loopback) does not accept IPv4
    # loopback. ComfyUI supports a comma-separated list of listening addresses.
    if hostname in ('localhost', '127.0.0.1', '0.0.0.0'):
        return (hostname,)
    return ('127.0.0.1', hostname)


def matches_listener(info, url):
    """An external server must already listen on the requested interfaces."""
    wanted = urlsplit(url).hostname
    hosts = set((info.get('listen') or '').split(','))
    if hosts == {''}:
        return wanted in ('localhost', '127.0.0.1', '::1')
    hosts = {'127.0.0.1' if host == 'localhost' else host for host in hosts}
    wanted = '127.0.0.1' if wanted == 'localhost' else wanted
    return wanted in hosts or ('::' if ':' in wanted else '0.0.0.0') in hosts


def get_json(url, timeout=2):
    # Proxy settings must never send loopback requests to an external proxy.
    try:
        with loopback.opener().open(Request(loopback_url(url), headers={'Accept': 'application/json'}), timeout=timeout) as reply:
            value = reply.read(2 * 1024 * 1024 + 1)
            if len(value) > 2 * 1024 * 1024:
                raise ValueError('ComfyUI response is too large')
            return json.loads(value)
    except HTTPException as error:
        if isinstance(error, OSError):
            raise   # closed without an answer: a connection's error, as the callers know it
        raise ValueError('The answer is not HTTP') from error   # another program holds the port and speaks something else


def server_info(url):
    """What answers at `url`. When nothing does, 'reason' says why FreeVideo's own address gave no answer:
    no_answer_in_time, refused, not_freevideo, … (no_answer_reason)."""
    url = loopback_url(url)
    reason = 'failed'
    try:
        value = get_json(url + '/freevideo/launcher')
        if (isinstance(value, dict) and value.get('protocol') == PROTOCOL
                and all(isinstance(value.get(k), str) and value[k] for k in ('source', 'engine_root', 'comfy_root'))):
            return dict(value, status='freevideo')
        reason = 'not_freevideo'
    except (OSError, ValueError) as error:
        reason = no_answer_reason(error)
        note = _note(url) if unreachable(error) else None
        value = note and note.info()
        if value:
            return dict(value, status='freevideo')
        if reason == 'refused':
            return dict(status='offline', reason=reason)        # nothing listens: there is no other program to ask for
    try:
        value = get_json(url + '/system_stats')
        if isinstance(value, dict) and 'system' in value:
            argv = value['system'].get('argv') if isinstance(value['system'], dict) else None
            main = argv[0] if isinstance(argv, list) and argv and isinstance(argv[0], str) else ''
            return dict(status='restart-required', main=main)
    except (OSError, ValueError):
        pass
    return dict(status='offline', reason=reason)


def no_answer_reason(error):
    """A request's failure in a word: no answer in time, refused (nothing listens); or what answered in FreeVideo's
    place (wrong_answer): an HTTP error (http_404), a connection broken at once (reset), a reply that is not JSON
    (unreadable). Anything else is failed_ and the system's number for it (failed_10013: Windows lets this program make no
    such connection), or the error's kind when it has none (cannot_reach)."""
    if isinstance(error, HTTPError):
        return 'http_%d' % error.code
    reason = getattr(error, 'reason', error)   # urllib wraps the socket error
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return 'no_answer_in_time'
    if isinstance(reason, ConnectionRefusedError):
        return 'refused'
    if isinstance(reason, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
        return 'reset'
    if isinstance(error, ValueError):
        return 'unreadable'
    number = getattr(reason, 'winerror', None) or getattr(reason, 'errno', None)
    return 'failed_%s' % (number if isinstance(number, int) else type(reason if isinstance(reason, Exception) else error).__name__)


def unreachable(error):
    """Whether a request never got to the address, for a reason of the system's own (cannot_reach): Windows lets this program
    make no such connection, say, while the browser may."""
    return isinstance(error, OSError) and no_answer_reason(error).startswith('failed')


def _note(url):
    """What this launcher and the service it started at `url` tell each other without a connection, or None."""
    from . import service_note
    return service_note.of(urlsplit(loopback_url(url)).port or 80)


def ask_unreachable(url, error, what, *, timeout=2, **more):
    """After `error` from asking the service at `url`: what it answers in the folder of its start (service_note), when this
    program cannot connect to it at all; else None."""
    note = _note(url) if url and unreachable(error) else None
    return None if note is None else note.ask(what, timeout, **more)


def _work_unreachable(url, timeout):
    """queue_state's answer when this program cannot connect to the address: what the service says in the folder of its
    start, and 'unknown' when it gives no answer there; while it did not say that it is open, and without a start of this
    launcher, 'idle' when nothing listens, else 'unknown'."""
    note = _note(url)
    if note is not None and note.info() is not None:
        working = note.ask('work', timeout)
        return 'unknown' if working is None else 'busy' if working else 'idle'
    try:
        # Asked for every address and for this one: Windows gives 127.0.0.1 to a second program where another has them all.
        bind_check('0.0.0.0', urlsplit(loopback_url(url)).port or 80)
        return 'idle'
    except OSError:
        return 'unknown'


def cannot_reach(info):
    """Whether this check never got to the address at all, for a reason of the system's own (failed_…). A service still
    starting is not this: nothing listens there yet, so its checks are refused or have no answer in time."""
    return info.get('status') == 'offline' and str(info.get('reason') or '').startswith('failed')


def wrong_answer(info, token):
    """Whether this check was answered, but not by the start that carries `token`: another program at the address,
    something breaking local connections, or a FreeVideo of another start. A start of a version without tokens is
    not told apart."""
    if info.get('status') == 'freevideo':
        return bool(token) and info.get('start') is not None and info.get('start') != token
    reason = str(info.get('reason') or '')
    return info.get('status') == 'offline' and (reason.startswith('http_') or reason in ('reset', 'unreadable', 'not_freevideo'))


def mismatched_paths(info, root, engine, source):
    """The keys of a FreeVideo answer whose folder is not the selected one (key names only, never the folders)."""
    return [key for key, path in (('comfy_root', root), ('engine_root', engine), ('source', source))
            if not info.get(key) or resolved(info[key]) != resolved(path)]


def start_check(info, root, engine, source, token=None):
    """One check of a starting ComfyUI, in words that name no folder (launch.json, the failure details)."""
    if info.get('status') == 'freevideo' and wrong_answer(info, token):
        return 'FreeVideo of another start answered'
    if info.get('status') == 'freevideo':
        try:
            keys = mismatched_paths(info, root, engine, source)
        except (OSError, ValueError):
            keys = ['unreadable']
        return 'FreeVideo answered for other folders: ' + ', '.join(keys) if keys else 'FreeVideo answered'
    if info.get('status') == 'restart-required':
        return 'ComfyUI answered without FreeVideo'
    return 'no answer: ' + str(info.get('reason') or 'failed')


def bind_check(hostname, port):
    """Raise OSError unless a new server could listen on this local address now."""
    hosts = ('127.0.0.1', '::1') if hostname == 'localhost' else listen_hosts(hostname)
    if hostname in ('0.0.0.0', '::'):
        hosts = (*hosts, '127.0.0.1' if hostname == '0.0.0.0' else '::1')
    for host in hosts:
        try:
            with socket.socket(socket.AF_INET6 if ':' in host else socket.AF_INET, socket.SOCK_STREAM) as check:
                if sys.platform != 'win32':
                    # Tolerate TIME_WAIT, as ComfyUI does. On Windows this
                    # option would let two servers share the port.
                    check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                check.bind((host, port))
        except OSError as error:
            if hostname == 'localhost' and host == '::1' and error.errno in (errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL):
                continue
            raise


def address_here(host):
    """Whether this computer still has the one address LAN access was opened on (another network gives another)."""
    try:
        bind_check(host, 0)
    except OSError as error:
        return error.errno != errno.EADDRNOTAVAIL
    return True


def lan_error(reason, message):
    """The launcher's message, with the lan_page reason code the phone panel shows."""
    error = ValueError(message)
    error.lan_reason = reason
    return error


def address(hostname, port):
    return 'http://%s:%d' % ('[%s]' % hostname if ':' in hostname else hostname, port)


def lan_access_links(engine, port, *, password_set=None, host=None, scheme='http'):
    """Use the same phone entry and authentication policy for launcher and page."""
    from .comfy_service import token
    from .proxy import local_addresses
    hosts = local_addresses() if host in (None, '', '0.0.0.0', '::') else [host]
    if not hosts:
        return []
    if password_set is None:
        password_set = lan_password.is_set(engine)
    suffix = '/m/' if password_set else '/m/?freevideo=launch&token=' + token(engine)
    return [scheme + address(each, port)[len('http'):] + suffix for each in hosts]


def reserved_port(error):
    """Whether no program may listen on this port at all. Windows with WSL or Hyper-V reserves
    whole blocks of ports (often 100 or more in a row), and binding one fails with WSAEACCES."""
    return error.errno == errno.EACCES or getattr(error, 'winerror', None) == 10013


def next_free_address(url, count=12):
    """The next local address after this one that nothing listens or answers on, as setup.sh chooses.
    Reserved ports are skipped without counting, so a reserved block does not end the search."""
    parsed = urlsplit(url)
    port = parsed.port or 80
    while count > 0 and port < 65535:
        port += 1
        try:
            bind_check(parsed.hostname, port)
        except OSError as error:
            if not reserved_port(error):
                count -= 1
            continue
        count -= 1
        candidate = address(parsed.hostname, port)
        if server_info(loopback_url(candidate))['status'] == 'offline':
            return candidate
    return None


@plain_errors
def same_installation(info, selected):
    """Whether the server answering at an address is FreeVideo on this very installation (its engine folder), however it
    was started: an earlier version's, or another launcher's. Anything else there is another program's."""
    return (info.get('status') == 'freevideo' and bool(info.get('engine_root'))
            and resolved(info['engine_root']) == resolved(selected['engine']))


def network_wide(info):
    """Whether the FreeVideo answering there listens for other devices itself, as earlier versions did for 0.0.0.0, without
    a link. No version does from 0.7.6 on."""
    return info.get('status') == 'freevideo' and not all(map(loopback_host, (info.get('listen') or '127.0.0.1').split(',')))


def at_rest(url):
    """Whether the FreeVideo page service at `url` surely makes nothing now and has nothing waiting: videos, videos in parts,
    pictures, voices, prompts, and whatever else it keeps the computer awake for. What gives no clear answer is work."""
    if work_running(url) or held_waiting(url):
        return False
    for path, key in (('image-gen', 'busy'), ('dubbing', 'busy'), ('prompt-vlm', 'busy'), ('awake', 'held')):
        try:
            if get_json(loopback_url(url) + '/freevideo/' + path, timeout=3).get(key):
                return False
        except HTTPError as error:
            if error.code not in (400, 404):    # not set up on this installation, or not in that version
                return False
        except (OSError, ValueError, AttributeError):
            return False
    return True


def close_network_wide(info, selected, url):
    """(what answers at `url` now, why it was left running or '') for a service of this installation that an earlier version
    left open to the network (network_wide). FreeVideo's own page service is closed when it is at rest, so this version can
    start its own. A ComfyUI the user runs, which may answer for this installation too, is theirs to close."""
    if not network_wide(info) or not same_installation(info, selected):
        return info, ''
    if info.get('host') != 'freevideo-pages':
        return info, RUNNING_EARLIER
    if not at_rest(url):
        return info, RUNNING_JOB
    try:
        service = get_json(loopback_url(url) + '/freevideo/service', timeout=3)
        pid = service.get('pid') if service.get('service') == 'freevideo-pages' else None
    except (OSError, ValueError, AttributeError):
        pid = None
    if type(pid) is not int:
        return info, RUNNING_EARLIER
    from .processes import stop_service
    ended = stop_service(pid, urlsplit(url).port or 80, lambda: at_rest(url))
    return (dict(status='offline'), '') if ended else (info, RUNNING_JOB if ended is None else RUNNING_EARLIER)


ENGINE_UPDATE_WAITS = 'FreeVideo is running a job, so the engine update waits'
# Setup or Repair never starts beside a job; the launcher continues it when the queue is empty.
SETUP_WAITS_FOR_JOB = 'FreeVideo is running a job. Try again after it finishes; the job is left running.'
RUNNING_ELSEWHERE = ('FreeVideo is already running on this computer and does not use this address. '
                     'After its jobs finish, close it and choose "Connect again".')
RUNNING_EARLIER = ('FreeVideo is already running from another launcher or an earlier version. '
                   'After its jobs finish, close it and choose "Connect again". Existing jobs are left running.')
RUNNING_JOB = ('FreeVideo is still running a job. Choose "Connect again" after it finishes to restart with the update; '
               'the job is left running.')
PORT_TAKEN = 'This port is in use by another application. Set a different local server address.'
START_FAILED = 'FreeVideo could not start.'
# What could not be made, by page_environment.failure_kind: the first line picks the launcher card (failure_details.PAGE_CARDS,
# one sentence in both languages), the cause follows for the details and the report only.
PAGE_PREPARE_FAILED = 'FreeVideo could not prepare its files (%s).\nCause: %s'
# While no download source answers: the start waits and goes on by itself when the network is back.
PAGE_NETWORK_WAIT = 'FreeVideo needs an internet connection once to finish preparing. It continues by itself when the connection is back.'
PAGE_PREPARING = "Preparing FreeVideo's files"
NETWORK_WAIT_SECONDS = 30 * 60
NETWORK_CHECK_SECONDS = 10


START_UNANSWERED = 'FreeVideo is still starting or could not load; choose "Retry launch".'


class StartStopped(RuntimeError):
    """The user stopped FreeVideo while it was starting: not a failure."""


class SilentStartExit(RuntimeError):
    """The page service ended with a non-zero code before writing a single line (#1493: exit code 5 in a launcher an update
    started; the same start succeeded once the launcher was opened afresh)."""


class BrokenCodeExit(RuntimeError):
    """The page service ended on FreeVideo's own modules not fitting together (desktop_runtime.own_code_broken): the
    installation's source folder holds two versions, whatever the check before the start found (#1563)."""


def _refused(error):
    return isinstance(error, ConnectionRefusedError) or isinstance(getattr(error, 'reason', None), ConnectionRefusedError)


def _chain_working(row):
    """A listed chain that is being made or is about to be; not one that waits for a paused queue."""
    state = row.get('state')
    return (row.get('joining') is True or state in ('running', 'cancelling')
            or state == 'queued' and row.get('waiting_for') not in ('queue_paused', 'setup', 'setup_unfinished'))


def chains_state(url, timeout=3):
    """'busy' while a video is being made in parts. /queue shows one only while a part of it is there: not while its
    descriptions are written, between parts or while they are joined, and not at all in FreeVideo's own page service.
    'idle' when none is, or there is no such interface; 'unknown' when it cannot be read."""
    try:
        value = get_json(loopback_url(url) + '/freevideo/chains', timeout=timeout)
        working = value.get('working')
        if not isinstance(working, bool):
            # An engine from before it said so: what it lists.
            working = any(_chain_working(row) for row in value.get('chains') or ())
        return 'busy' if working else 'idle'
    except HTTPError as error:
        return 'idle' if error.code == 404 else 'unknown'
    except (OSError, ValueError, AttributeError, TypeError) as error:
        return 'idle' if _refused(error) else 'unknown'


def queue_state(url, timeout=3):
    """'busy' while ComfyUI is running or holding jobs, a video is being made in parts, or a pool has not confirmed
    every executor idle; 'idle' when nothing is running (a refused connection means nothing listens, so there is no
    job); 'unknown' when the queue, the pool or the videos in parts cannot be read, a timeout included."""
    return _queue_state(url, timeout)[0]


def _queue_state(url, timeout):
    """queue_state, and whether this program can connect to the address at all."""
    from .gpu_pool import pool_enabled
    try:
        value = get_json(loopback_url(url) + '/queue', timeout=timeout)
        if value.get('queue_running') or value.get('queue_pending'):
            return 'busy', True
        if pool_enabled():
            state = get_json(loopback_url(url) + '/freevideo/pool', timeout=timeout)
            if state.get('busy') is not False or state.get('confirmed') is not True:
                return 'busy', True
    except (OSError, ValueError, AttributeError) as error:
        if unreachable(error):
            return _work_unreachable(url, timeout), False
        return 'idle' if _refused(error) else 'unknown', True
    return chains_state(url, timeout), True


def _paused_queue(url, timeout):
    """/queue's running and waiting rows, and the prompt ids among the waiting ones that a paused queue holds back (the
    videos the task interface lists as waiting in ComfyUI). Nothing is held when the queue is not paused or either
    cannot be read."""
    from .tasks.model import PREFIX
    try:
        value = get_json(loopback_url(url) + '/queue', timeout=timeout)
        running, pending = value.get('queue_running'), value.get('queue_pending')
        if not pending:
            return running, [], set()
        queue = get_json(loopback_url(url) + PREFIX + '/queue', timeout=timeout)['queue']
        if queue['paused'] is not True:
            return running, pending, set()
        listed = {entry.get('prompt_id') for line in queue['lines'].values() for entry in line
                  if entry.get('origin') == 'comfy'}
        return running, pending, {row[1] for row in pending if row[1] in listed}
    except Exception:  # noqa: BLE001 - a question about the queue that raises is not asked; the busy one stays
        return None, [], set()


def queued_graphs(url, timeout=3):
    """The requests this service makes or holds; [] when none runs there. OSError or ValueError: it cannot be said."""
    try:
        value = get_json(loopback_url(url) + '/queue', timeout=timeout)
        return [row[2] for part in ('queue_running', 'queue_pending') for row in value[part]]
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError('The queue could not be read') from error
    except OSError as error:
        if _refused(error):
            return []
        raise


def models_let_go(url, timeout=30):
    """Ask this service to end an engine that only keeps a model for the next video; False while one is at work. A service that is
    not there, or of a version that does not know the question, holds nothing back: deleting looks at the engine's lock itself."""
    try:
        request = Request(loopback_url(url) + '/freevideo/launcher/let-go', data=b'{}', headers={'Content-Type': 'application/json'}, method='POST')
        with loopback.opener().open(request, timeout=timeout) as reply:
            return json.loads(reply.read(65536)).get('gone') is not False
    except (OSError, ValueError, AttributeError, HTTPException):
        return True


def held_waiting(url, timeout=3):
    """How many videos a paused queue holds back, whether or not one is being made: whatever waits for the queue to
    empty (an update, a model switch) waits until a resume."""
    return len(_paused_queue(url, timeout)[2])


def paused_waiting(url, timeout=3):
    """How many videos wait in a paused queue with none being made: all that /queue holds is held back and no video in
    parts is under way, so nothing starts before a resume. 0 in every other case."""
    running, pending, held = _paused_queue(url, timeout)
    if running or not pending or len(held) != len(pending):
        return 0
    return len(held) if chains_state(url, timeout) == 'idle' else 0


RETIRE_IDLE_SECONDS = 30.


def work_running(url):
    """True while ComfyUI runs or holds a job, or its picture service is making a picture. An unreadable queue
    counts as running; a picture service that does not answer (not installed) as not."""
    if not url or queue_state(url) != 'idle':
        return bool(url)
    try:
        return get_json(loopback_url(url) + '/freevideo/image-gen', timeout=3).get('busy') is True
    except (OSError, ValueError, AttributeError):
        return False


def pictures_left(url, timeout=3):
    """How many pictures are being made or wait to be: they stand in no queue of ComfyUI's, and ending the service ends
    them. A version that does not say, or no picture service, has none."""
    try:
        value = get_json(loopback_url(url) + '/freevideo/image-gen/line', timeout=timeout)
        return int(value.get('making') is True) + int(value.get('waiting') or 0)
    except (OSError, ValueError, AttributeError, TypeError):
        return 0


def pictures_held(url, timeout=3):
    """How many of the pictures that wait are kept back by the paused queue: they are not made before a resume."""
    try:
        return int(get_json(loopback_url(url) + '/freevideo/image-gen/line', timeout=timeout).get('held') or 0)
    except (OSError, ValueError, AttributeError, TypeError):
        return 0


def only_wait_for_setup(url, timeout=3):
    """Whether all this service has in its queue are videos that wait for an installation to end (setup_under_way): they stand in the
    queue again once the service is back, and nothing is made before."""
    from .tasks.model import PREFIX
    try:
        if get_json(loopback_url(url) + '/queue', timeout=timeout)['queue_running'] or pictures_left(url, timeout) or chains_state(url, timeout) != 'idle':
            return False
        rows = [entry for line in get_json(loopback_url(url) + PREFIX + '/queue', timeout=timeout)['queue']['lines'].values() for entry in line]
        return bool(rows) and all(entry.get('held') or (entry.get('model_wait') or {}).get('kind') == 'setup' for entry in rows)
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return False


def ends_work(url, timeout=3):
    """Whether ending the service at `url` would end something being made or waiting: a video or a picture."""
    return queue_busy(url, timeout) or pictures_left(url, timeout) > 0


def queue_busy(url, timeout=3):
    """Preserve the legacy check; a pool must confirm every executor is idle, so an unreadable pool counts as busy. So does
    an address this program cannot connect to at all: something listens there, and a video may be under way."""
    from .gpu_pool import pool_enabled
    state, reached = _queue_state(url, timeout)
    return state == 'busy' or state == 'unknown' and (pool_enabled() or not reached)


@plain_errors
def matches_server(info, root, engine, source):
    return (info.get('status') == 'freevideo'
            and all(info.get(k) and resolved(info[k]) == resolved(p)
                    for k, p in (('comfy_root', root), ('engine_root', engine), ('source', source))))


def bring_works_back(selected):
    """Works an earlier freevideo command made in a folder of its own join the library (installed_files.bring_back),
    unless its background service still runs on that folder."""
    try:
        if not io_path(Path(selected['engine']) / installed_files.FOLDER).is_dir():
            return
        from .comfy_service import running
        service = running(selected['engine'])
        if service is None or service.get('pid') == os.getpid():
            if installed_files.bring_back(selected['engine'], selected['root']):
                installed_files.record(selected['root'], selected['source'], selected['engine'])
    except (OSError, ImportError) as error:
        print('[FreeVideo] Some works are still in %s: %s' % (Path(selected['engine']) / installed_files.FOLDER, error), flush=True)


def page_service_command(selected, hostname, port):
    """FreeVideo's own page service on the installation's folders.

    The engine's folder is put on the path by the command itself (processes.module_command), not by PYTHONPATH: when the
    page runs in the Python of a portable Windows ComfyUI (its own page environment could not be made), that Python's
    ._pth file ignores PYTHONPATH and the working folder, and it imported an older freevideo_engine of its own, or none
    ("No module named freevideo_engine.page_service"). -u for the same reason: PYTHONUNBUFFERED is ignored there too."""
    command = processes.module_command('freevideo_engine.page_service', '--base', str(selected['root']),
                                       '--listen', ','.join(listen_hosts(hostname)), '--port', str(port),
                                       python=selected['python'], source=selected.get('source'))
    command.insert(1, '-u')
    if start_steps.written_by(selected.get('source') or Path(__file__).resolve().parents[1]):
        code = command.index('-c') + 1
        command[code] = start_steps.first(command[code])
    return command


def page_service_install_environment(selected):
    """What the page service needs to show and retry the first start's engine install (engine_install_routes.py). Passed in
    the environment, not as arguments: a page service older than the launcher (components not updated yet) ignores
    an unknown variable, and exits on an unknown argument."""
    values = dict(FREEVIDEO_INSTALL_ENGINE=selected.get('engine'), FREEVIDEO_INSTALL_PYTHON=selected.get('install_python'),
                  FREEVIDEO_INSTALL_SOURCE=selected.get('source'))
    return {name: str(value) for name, value in values.items() if value}


def node_target(root):
    parent = io_path(root) / 'custom_nodes'
    found = []
    if parent.is_dir():
        for path in parent.iterdir():
            if path.name.endswith('.disabled') or not path.is_dir():
                continue
            code = path / 'freevideo_engine' / 'comfy_nodes.py'
            if (path / 'freevideo-launcher.json').is_file() or (code.is_file() and 'FreeVideoGenerate' in code.read_text(encoding='utf-8')):
                found.append(path)
    if len(found) > 1:
        managed = [path for path in found if (path / 'freevideo-launcher.json').is_file()]
        if len(managed) != 1:
            raise ValueError('Multiple FreeVideo node installations found. Keep one enabled before installing.')
        logging.getLogger(__name__).warning('Multiple FreeVideo node installations found; using %s with '
            'freevideo-launcher.json and leaving the other folders unchanged.', plain(managed[0]))
        found = managed
    target = found[0] if found else parent / 'FreeVideo'
    if target.exists() and not found and any(target.iterdir()):
        raise ValueError('custom_nodes/FreeVideo already contains unrelated files. Choose another ComfyUI or rename that folder first.')
    return Path(plain(target))


GIT_IGNORE = ('# FreeVideo engine: environments, models and caches, not part of any git checkout.\n'
              '# Keeps an update of a surrounding ComfyUI from copying, moving or deleting them.\n*\n')



def shield_engine(engine):
    """Keep a surrounding git checkout's operations away from the engine.

    Inside an existing ComfyUI the engine is an untracked folder of tens of
    gigabytes. An updater that stashes or cleans untracked files (git stash -u,
    git add -A, git clean) would copy it into git or move it away. Only the
    launcher's engine folders get the marker, never a source checkout.
    """
    engine = io_path(engine)
    marker = engine / '.gitignore'
    if (not engine.is_dir() or os.path.lexists(marker) or (engine / '.git').exists()
            or (engine / 'freevideo_engine').is_dir()):
        return False
    try:
        marker.write_text(GIT_IGNORE, encoding='utf-8')
    except OSError:
        return False
    return True


def checkout_entry(data, folder):
    """A FreeVideo checkout's own entry point, put back by git, a node updater or a copied repository."""
    text = data.decode('utf-8', 'replace')
    return ('async def comfy_entrypoint' in text and 'from .freevideo_engine.' in text
            and (io_path(folder) / 'freevideo_engine' / 'comfy_nodes.py').is_file())


PRESTARTUP_MARK = '# Installed by FreeVideo launcher.\n'


def install_prestartup(target, engine):
    """ComfyUI runs prestartup_script.py of a node folder before it imports its server. The launcher's
    small loader runs the certificate fix from the source; a file that is not the launcher's stays."""
    path = target / 'prestartup_script.py'
    if path.is_file() and not path.read_text(encoding='utf-8', errors='replace').startswith(PRESTARTUP_MARK):
        return
    code = (PRESTARTUP_MARK +
            "import json as _json\nfrom pathlib import Path as _Path\n"
            "_source = _Path(_json.loads((_Path(__file__).parent / 'freevideo-launcher.json').read_text(encoding='utf-8'))['source'])\n"
            + launch_view.entry_lines(launch_view.for_engine(engine)) +
            "_script = _source / 'freevideo_engine' / 'windows_ssl.py'\n"
            "if _script.is_file():\n"
            "    exec(compile(_script.read_text(encoding='utf-8'), str(_script), 'exec'))\n").encode()
    if path.is_file() and path.read_bytes() != code:
        # An older loader, or one the user added to: keep a copy, as for the entry point.
        backup = engine / 'launcher' / 'backups' / (target.name + '-' + hashlib.sha256(path.read_bytes()).hexdigest()[:12] + '-prestartup.py')
        backup.parent.mkdir(parents=True, exist_ok=True)
        if not backup.exists():
            backup.write_bytes(path.read_bytes())
    if not path.is_file() or path.read_bytes() != code:
        replace_bytes(path, code, temporary=path.with_suffix('.py.launcher-tmp'))


def workflow_template(source):
    """The bundled workflow from the engine source.

    A saved source that lost the file (security software, a cleaner, an earlier
    interrupted copy) must not stop the installation: the complete source this
    launcher runs holds the same file, and the engine source is replaced by it
    on the next update.

    Only used when going back to a version that ran inside ComfyUI: that version's source carries the file. FreeVideo
    0.7 ships none (the template is a test fixture), so for a damaged older source there is nothing to fall back on."""
    relative = Path('example_workflows') / TEMPLATE
    try:
        found = (io_path(source) / relative).read_bytes()
        # An interrupted copy leaves an empty file, which is as good as none.
        if found:
            return found
    except OSError:
        pass
    try:
        return (io_path(materialize_source()) / relative).read_bytes()
    except OSError:
        raise FileNotFoundError(errno.ENOENT, 'The FreeVideo workflow template is missing from the engine source '
                                'and from this launcher. Run Update or Repair in the launcher to restore it',
                                TEMPLATE) from None


def running_files():
    """The files this launcher runs from: the executable, and on Linux the AppImage itself (the interpreter runs from
    its temporary mount, so the executable alone does not name the file that must stay)."""
    from .linux_bundle import appimage
    image = appimage()
    return [sys.executable] + ([os.path.abspath(image)] if image else [])


def deploy(root, source, engine):
    """Put an earlier version's entry point back into the ComfyUI it ran in: going back to a version that runs inside
    ComfyUI is the one use (switch_source). Only that entry is changed; source edits, libraries and templates stay."""
    root, source, engine = map(resolved, (root, source, engine))
    target = io_path(node_target(root))
    receipt = target / 'freevideo-launcher.json'
    previous = json.loads(receipt.read_text(encoding='utf-8')) if receipt.is_file() else {}
    shield_engine(engine)
    target.mkdir(parents=True, exist_ok=True)
    entry = target / '__init__.py'
    old = entry.read_bytes() if entry.is_file() else None
    if (old is not None and previous.get('entry_sha256') and hashlib.sha256(old).hexdigest() != previous['entry_sha256']
            and not checkout_entry(old, target)):
        logging.getLogger(__name__).warning('The managed FreeVideo entry point (%s) was edited; '
            'backing it up in launcher/backups before restoring the loader.', plain(entry))
    # The small loader may be replaced; all original checkout files remain intact.
    code = ("# Installed by FreeVideo launcher. Original entry points are retained in the engine launcher/backups folder.\n"
            "import importlib.util as _util\nimport json as _json\nfrom pathlib import Path as _Path\nimport sys as _sys\n"
            "_record = _json.loads((_Path(__file__).parent / 'freevideo-launcher.json').read_text(encoding='utf-8'))\n"
            "_source = _Path(_record['source'])\n"
            # The receipt keeps the real folder; beyond the path limit the source is read from the short root.
            + launch_view.entry_lines(launch_view.for_engine(engine)) +
            "_spec = _util.spec_from_file_location(__name__ + '._engine', _source / '__init__.py', submodule_search_locations=[str(_source)])\n"
            "_engine = _util.module_from_spec(_spec)\n_sys.modules[_spec.name] = _engine\n_spec.loader.exec_module(_engine)\n"
            "WEB_DIRECTORY = str(_source / 'web')\ncomfy_entrypoint = _engine.comfy_entrypoint\n").encode()
    if old is not None and old != code:
        backup = engine / 'launcher' / 'backups' / (target.name + '-' + hashlib.sha256(old).hexdigest()[:12] + '-init.py')
        backup.parent.mkdir(parents=True, exist_ok=True)
        if not backup.exists():
            backup.write_bytes(old)
    save(source / 'comfyui.json', dict(installation=plain(engine)), durable=True)
    save(receipt, dict(protocol=PROTOCOL, source=plain(source), engine_root=plain(engine), entry_sha256=hashlib.sha256(code).hexdigest()),
         durable=True)
    replace_bytes(entry, code, temporary=entry.with_suffix('.py.launcher-tmp'))
    install_prestartup(target, engine)
    # FreeVideo 0.7 ships no workflow template: a source without one deploys its node and places no workflow.
    try:
        template = workflow_template(source)
    except FileNotFoundError:
        template = None
    digest = hashlib.sha256(template or b'').hexdigest()[:12]
    saved = []
    for parent in (target / 'example_workflows', root / 'user' / 'default' / 'workflows' / 'FreeVideo') if template else ():
        parent.mkdir(parents=True, exist_ok=True)
        file = parent / TEMPLATE
        if file.exists() and file.read_bytes() != template:
            file = parent / ('FreeVideo-All-in-One-' + digest + '.json')
        if not file.exists():
            file.write_bytes(template)
        saved.append(plain(file))
    return dict(node=plain(target), workflows=saved)


# One value per launcher process (see Controller.launcher_session).
LAUNCHER_SESSION = secrets.token_hex(16)


SHORTCUT_WAITS = 2      # seconds the window has for itself before the icon check reads the disk


CORE_REPAIR_TRIES = 2
CORE_REPAIR_LABEL = 'A plugin changed parts FreeVideo needs to run. Repairing them…'


class Controller:
    # An offline package brings the Python its page runs in and changes nothing in it (portable.connect).
    own_page_environment = True
    engine_python_told = False

    def __init__(self, source, *, child_environment=None):
        self.source = Path(source)
        self.child_environment = child_environment
        self.state = dict(status='idle')
        self.selection = self.setup = None
        self.thread = None
        self._access_poll_thread = None
        self.cancelled = threading.Event()
        self.stop_reason = 'stop'  # 'exit' when closing the launcher stopped the task
        self.server = None
        # The ComfyUI this launcher started that ran out its start wait without ever answering: its pid and when it
        # was created, so the next Connect stops that one process tree and no other program (_connect_comfy).
        self.unanswered_start = None
        self.opened_server = None       # the server this launcher started, once it answered as FreeVideo
        self._exit_seen = None
        self.server_url = None
        self.server_address = None
        self.access_proxy = None
        self.access_configuration = None
        # Shared only by the ComfyUI this controller starts and the access proxy in front of it.
        self.hop_secret = secrets.token_urlsafe(32)
        # This launcher run: written into an exit record and given to each ComfyUI it starts (engine_exit.current).
        # The run is the launcher process, not this controller: a package makes a new controller on every connect.
        self.launcher_session = LAUNCHER_SESSION
        self.access_links = []
        # The check of the desktop icon a restore leaves for later (check_shortcut).
        self.shortcut_due = False
        self._shortcut_lock = threading.Lock()
        self._shortcut_thread = self._shortcut_found = self._shortcut_from = None
        self.access_polled = 0
        self._server_lock = threading.RLock()
        self._ready_service = None      # one that loads while nothing was pressed yet (service_ahead)
        self._closed = False
        self.server_log = None
        self.sections = []
        self.section = None
        # Set by the Qt session: lets the server it starts hand browser update
        # requests back to this launcher.
        self.update_bridge = None
        # Earlier FreeVideo copies removed in the background once ComfyUI runs
        # this version; kept out of `state`, which the task thread replaces.
        self.old_versions = dict(released_bytes=0, download_bytes=0)
        self._old_versions_thread = None
        # A ComfyUI the launcher downloaded moves to the next free port when
        # another program holds its address. setup.sh's service keeps the port
        # it was asked to serve.
        self.move_when_taken = True
        self.port_move = None

    def retire_old_versions(self, selected):
        """Once ComfyUI runs this version, earlier FreeVideo copies are no longer read."""
        if self._old_versions_thread is not None and self._old_versions_thread.is_alive():
            return
        def work():
            # Not while something is being made: removing a package file that is another name of an installed
            # model changes that model's metadata under a generation reading it. Wait for an idle server.
            while work_running(selected.get('url')):
                time.sleep(RETIRE_IDLE_SECONDS)
            from .desktop_runtime import launcher_root
            from .launcher_update import current_build
            from .version_cleanup import run
            try:
                result = run(launcher_root=launcher_root(), launcher_source=self.source, launcher_build=current_build(),
                             running=running_files() if getattr(sys, 'frozen', False) else [],
                             engine=selected['engine'], comfy_root=selected['root'],
                             engine_source=selected['source'], server_source=server_info(selected['url']).get('source'))
            except Exception as error:  # Cleanup never affects using ComfyUI.
                result = dict(released_bytes=0, error=type(error).__name__ + ': ' + str(error))
            self.old_versions = dict(result, released_bytes=self.old_versions['released_bytes'] + result['released_bytes'],
                                     download_bytes=self.old_versions.get('download_bytes', 0) + result.get('download_bytes', 0))
        self._old_versions_thread = threading.Thread(target=work, name='freevideo-old-versions', daemon=True)
        self._old_versions_thread.start()

    def owns_server(self):
        return self.server is not None and self.server.poll() is None

    def unanswered_owned(self):
        """Whether the ComfyUI this launcher runs is the one whose start ran out without ever answering: the same
        process object, still running, with the pid and creation time it had then. Never another program."""
        record = self.unanswered_start
        if not record or record['started'] is None or self.server is not record['server'] or not self.owns_server():
            return False
        return processes.started_at(record['pid']) == record['started']

    def stop_owned_server(self, *, grace=5, again=False):
        """`again`: for a restart. Nothing is cancelled: the videos go on after it as after a crash, from what they kept."""
        with self._server_lock:
            self.stop_access_proxy()
            if self.server is not None:
                if self.server.poll() is None and self.server_url and not again:
                    try:
                        cancel_running_generation(self.server_url)
                    except Exception:
                        # Even failure to start the bounded helper must not
                        # prevent the original process-tree cleanup.
                        pass
                alive = self.server.poll() is None
                was_open = alive and self.state.get('status') == 'open'
                processes.stop(self.server, grace=0 if again else grace)
                if was_open:
                    self._record_own_stop(self.server)
                root = (self.selection or {}).get('root')
                # One that ended by itself lists what waited at its next start, which may be ended before it did so.
                if root and alive and self.server is self.opened_server:
                    from . import kept_queue
                    kept_queue.forget(root)
                self.server = self.opened_server = None
                self.server_address = None
                self.unanswered_start = None

    def _record_own_stop(self, server):
        """Write that this launcher ended the engine while it was open (class stopped_by_us), so a report read later can
        tell that from the system ending it or a crash. Never raises; a record that cannot be written is only missing."""
        try:
            from . import engine_exit
            engine = (self.selection or {}).get('engine')
            code = server.returncode
            if engine and type(code) is int:
                engine_exit.record(engine, code, self.server_log, session=self.launcher_session, requested_stop=True)
        except Exception:
            pass

    def stop_access_proxy(self):
        with self._server_lock:
            if self.access_proxy is not None:
                processes.stop(self.access_proxy, grace=3)
                self.access_proxy = None
            self.access_configuration = None
            self.access_links = []
            self.state = dict(self.state, lan_status='')

    def _access_stopped(self):
        self.stop_access_proxy()
        self.selection = dict(self.selection, lan_access=False)
        self.state = dict(self.state, selection=dict(self.selection), lan_status='stopped')

    def _address_away(self):
        """The one address the user opened is gone (another network): FreeVideo goes on here, no other address is opened in its
        place, and LAN access comes back with it (check_access_proxy)."""
        self.stop_access_proxy()
        self.selection = dict(self.selection, lan_access=True)
        self.state = dict(self.state, selection=dict(self.selection), lan_status='address-away')
        self.access_polled = time.monotonic()

    def waits_for_address(self):
        return self.access_proxy is None and self.state.get('lan_status') == 'address-away'

    def refresh_access_links(self):
        self.access_polled = time.monotonic()
        password_set = lan_password.is_set(self.selection['engine'])
        self.access_links = lan_access_links(self.selection['engine'], self.selection['lan_port'],
                                            password_set=password_set, host=self.selection.get('lan_host'))
        self.state = dict(self.state, lan_status='' if self.access_links else 'no-address', lan_password_set=password_set)

    def check_server_exit(self):
        """Record a ComfyUI this launcher started that ended while it was open, and offer to start it again.

        Only a process the launcher did not stop itself counts (stop_owned_server clears self.server under
        the same lock). An exit the user made (a normal exit, Ctrl+C, closed from another FreeVideo's page) gives no
        notice: the launcher is ready to start it again. Returns the record or None.
        """
        with self._server_lock:
            server = self.server
            if (server is None or self.state.get('status') != 'open' or self._exit_seen is server
                    or server.poll() is None):
                return None
            self._exit_seen = server
            code, log = server.returncode, self.server_log
            engine = (self.selection or {}).get('engine')
            from . import engine_exit
            if engine_exit.by_the_user(code):
                # Its address answers nothing any more: Launch, not Open (as after _stop_engine).
                self.state = {key: value for key, value in dict(self.state, status='ready').items() if key not in ('url', 'error')}
                return None
            if not engine:
                return None
            value = engine_exit.record(engine, code, log, oom_before=getattr(self, 'server_oom_kills', None),
                                       session=self.launcher_session)
            self.state = dict(self.state, status='restart-required', engine_exit=engine_exit.public(value))
            return value

    def check_access_proxy(self):
        """Poll child lifetimes and refresh network links without moving ComfyUI."""
        waits = self.waits_for_address()
        if self.access_proxy is None and not waits:
            return
        if self.server is not None and self.server.poll() is not None:
            with self._server_lock:
                # This check may see the exit before the launcher's own does: record it first.
                self.check_server_exit()
                self._access_stopped()
                # An engine that ended while open keeps its "stopped" notice.
                self.state = dict(self.state, status='restart-required' if self.state.get('engine_exit') else 'ready')
        elif not waits and self.access_proxy.poll() is not None:
            from .launcher_session import log_error
            log_error('Access from other devices stopped: its program ended with exit code %s' % self.access_proxy.poll())
            self._access_stopped()
        elif time.monotonic() - self.access_polled >= 5:
            if self.server is None and server_info(self.selection['url'])['status'] == 'offline':
                self._access_stopped()
                self.state = dict(self.state, status='ready')
            elif self.selection.get('lan_host') and not address_here(self.selection['lan_host']):
                self._address_away()
            elif waits:
                self._start_access_proxy(waited=True)
            else:
                self.refresh_access_links()

    def poll_access_proxy(self):
        """Keep network/file probes and bounded process cleanup off the UI thread.

        The check is not a launcher task: the window stays as it is while it
        runs. A task started meanwhile waits for it in run().
        """
        poll = self._access_poll_thread
        if self._closed or self.busy or (poll is not None and poll.is_alive()):
            return
        child = getattr(self, 'comfy_controller', None) or self
        proxy = child.access_proxy
        if proxy is None and not child.waits_for_address():
            return
        exited = ((child.server is not None and child.server.poll() is not None)
                  or proxy is not None and proxy.poll() is not None)
        if not exited and time.monotonic() - child.access_polled < 5:
            return
        def work():
            try:
                self.check_access_proxy()
            except Exception:
                # A failed token/interface read withdraws the unusable link, keeps
                # the local page and lets the user turn access on again. The page says only that it stopped:
                # why goes to the launcher's log, which a report carries.
                import traceback
                from .launcher_session import log_error
                code = proxy.poll() if proxy is not None else None
                log_error('Access from other devices stopped%s:\n%s' % (
                    '' if code is None else ' (its program ended with exit code %s)' % code, traceback.format_exc()))
                child._access_stopped()
                if child is not self:
                    self._sync_access(False)
        self._access_poll_thread = threading.Thread(target=work, name='freevideo-access-poll', daemon=True)
        self._access_poll_thread.start()

    def terminal_sources(self):
        sources = []
        setup_log = self.setup.state.get('log') if self.setup else None
        if setup_log:
            sources.append(('setup', str(Path(setup_log) / 'launcher.log')))
        if self.server_log:
            sources.append(('comfy', str(self.server_log)))
        return sources

    def terminal_running(self, path):
        if path and self.server_log and Path(path) == self.server_log:
            return self.server is None or self.server.poll() is None
        return self.busy

    def restore_terminal(self, engine):
        # This is log viewing only: a persisted path grants no process-control
        # authority over an existing server. Never scan entire run directories.
        self.server_log = None
        try:
            root = io_path(engine) / 'launcher'
            value = json.loads((root / 'comfy-console.json').read_text(encoding='utf-8'))
            path = (root / value['log']).resolve()
            path.relative_to((root / 'comfy-runs').resolve())
            if path.is_file():
                self.server_log = Path(plain(path))
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def attach_console(self, info):
        if info.get('console_log'):
            try:
                root = io_path(self.selection['engine']) / 'launcher'
                path = resolved(info['console_log'])
                path.relative_to((root / 'comfy-runs').resolve())
                self.server_log = Path(plain(path))
                save(root / 'comfy-console.json', dict(log=str(path.relative_to(root.resolve()))))
            except (OSError, ValueError) as error:
                plain_error(error)
                raise
        elif info.get('console_error'):
            self.state = dict(self.state, error=info['console_error'])

    def restore(self, values):
        """Read a completed installation without probing a GPU or installing anything."""
        record = values.get('installation') or {}
        try:
            if record:
                files, engine = record['root'], record['engine']
            elif values.get('new_comfy'):
                files, engine = installed_files.chosen(values['destination'])
                engine = values.get('engine') or engine
            else:
                if not values.get('comfy'):
                    return False
                files = installed_files.existing(values['comfy'])
                engine = values.get('engine') or installed_files.engine_beside(files)
            engine = Path(plain(resolved(Path(engine).expanduser())))
            kept_records.mend(engine)
            follow_list(engine)         # models imported by a version that left the record as it was
            found = installed_files.recorded(engine, files)
            if found is None:
                return False
            source = Path(found['source'])
            if not io_path(source / 'freevideo_engine/bootstrap.py').is_file():
                return False
            _, machine = installation(source, {'FREEVIDEO_HOME': str(engine)})
            url, lan, lan_host = network_access(local_url(record.get('url') or values.get('url', '')),
                                                record.get('lan_access', values.get('lan_access', False)),
                                                # A plain start names no installation: the one address stays the one.
                                                record.get('lan_host') if record else (self.selection or {}).get('lan_host'))
            self.selection = dict(root=found['files'], source=str(source), engine=str(engine),
                python=kept_python(found['files'], engine, record.get('python') or values.get('python'), machine),
                url=url, ready=True, lan_access=lan, lan_port=record.get('lan_port'), **(dict(lan_host=lan_host) if lan_host else {}))
            from .desktop_runtime import seems_matching
            self.state = dict(status='ready', engine_update_available=not seems_matching(self.source, source),
                              selection=dict(self.selection))
            self.restore_terminal(engine)
            from .linux_bundle import appimage
            from .system import windows
            if getattr(sys, 'frozen', False) and (windows() or appimage() is not None):
                # Opening the launcher repairs a missing, broken or stale shortcut
                # even when no launch follows, such as one that failed to start. It reads the whole program, and copies it
                # after an update, so it waits until the window is there (check_shortcut).
                self.shortcut_due = True
            return True
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def needs_update_first(self):
        """Whether the installed FreeVideo opens only once this version is installed: one that ran inside ComfyUI, or
        a folder an interrupted update left with modules of two versions (source_damaged). The update writes this
        version's whole source to a fresh folder before the page starts."""
        if not self.selection:
            return False
        from .desktop_runtime import source_damaged
        source = self.selection['source']
        return not installed_files.runs_alone(source) or source_damaged(source, self.source)

    def _launch(self, values):
        if not self.restore(values):
            raise ValueError('The saved installation is unavailable or incomplete. Return to Installation settings to locate or repair it; saved paths and model folders are retained.')
        self.state = dict(self.state, status='running', action='launch')
        self._repair_marked_core(values)
        self._connect()

    def _clear_core_mark(self, engine):
        from . import plugin_host
        try:
            io_path(plugin_host.root(home=engine) / plugin_host.CORE_REPAIR_MARK).unlink()
        except OSError:
            pass
        self.state = dict(self.state, core_repair_needed=False)

    @staticmethod
    def _core_marked(engine):
        from . import plugin_host
        return io_path(plugin_host.root(home=engine) / plugin_host.CORE_REPAIR_MARK).is_file()

    def _repair_marked_core(self, values):
        """A plugin was stopped because it changed the core libraries (plugin_host leaves a mark): this start runs the
        repair the Repair button runs (without connecting), removes the mark and logs it; the caller connects, and a
        connection that fails is reported as it always is, not as a repair that failed. True when the repair finished;
        one that cannot finish leaves the mark for the next start and the start goes on as it was."""
        from . import plugin_host
        log = logging.getLogger(__name__)
        if self._core_marked(self.selection['engine']):
            self.end_service_ahead()
        mark = plugin_host.root(home=self.selection['engine']) / plugin_host.CORE_REPAIR_MARK   # where its engine writes it
        try:
            if not io_path(mark).is_file():
                return False
            lines = io_path(mark).read_text(encoding='utf-8').splitlines()
        except (OSError, ValueError):
            return False
        # The first line names the plugin (one line, an id's characters, never what a plugin could shape a log line from);
        # the second counts the automatic tries already made.
        plugin = re.sub(r'[^A-Za-z0-9._/@-]', '?', (lines[0] if lines else '')[:80])
        try:
            tries = int(lines[1].removeprefix('tries=')) if len(lines) > 1 else 0
        except ValueError:
            tries = 2
        if tries >= CORE_REPAIR_TRIES:
            # Repairing again at every start would only make every start wait (offline, say): the person is told.
            log.warning('[FreeVideo] The installation was not repaired after a plugin (%s) changed the core libraries; '
                        'use Repair in the launcher', plugin)
            self.state = dict(self.state, core_repair_needed=True)
            return False
        try:
            io_path(mark).write_text('%s\ntries=%d\n' % (plugin, tries + 1), encoding='utf-8')
        except OSError:
            pass
        self.core_repair_label = CORE_REPAIR_LABEL
        log.info('[FreeVideo] A plugin (%s) changed the core libraries: repairing the installation at this start', plugin)
        try:
            self._inspect(dict(values, repair=True))
            if self.state.get('errors'):
                raise RuntimeError('; '.join(map(str, self.state['errors']))[:300])
            self._set_up(True)
        except Exception as error:   # noqa: BLE001 - the start goes on; the mark stays for the next one
            self.core_repair_label = None
            if self._closed or self.cancelled.is_set():
                raise
            log.warning('[FreeVideo] The repair after a plugin changed the core libraries did not finish (%s): %s',
                        type(error).__name__, error)
            if not self.restore(values):
                raise
            return False
        self.core_repair_label = None
        try:
            io_path(mark).unlink()
        except FileNotFoundError:
            pass
        self.state = dict(self.state, core_repair_needed=False)
        log.info('[FreeVideo] The installation was repaired after a plugin (%s) changed the core libraries; mark removed', plugin)
        return True

    def stage(self, name, *, done=0, total=1, label=''):
        label = getattr(self, 'core_repair_label', None) or label     # why this start is slow (a plugin changed core parts)
        self.section = name
        offset = 0
        for key, count in self.sections:
            if key == name:
                fraction = min(1., max(0., done / total)) if total else 0.
                self.state = dict(self.state, overall=dict(done=offset + count * fraction,
                    total=sum(row[1] for row in self.sections), label=label))
                return
            offset += count

    def open_ceiling(self):
        """How far through the last section the start-up wait may show: the whole bar stays under 97%."""
        total = sum(count for _, count in self.sections)
        offset = 0
        for key, count in self.sections:
            if key == 'open':
                return max(0., min(.9, (.97 * total - offset) / count)) if count else 0.
            offset += count
        return 0.

    @property
    def busy(self):
        return self.thread is not None and self.thread.is_alive()

    def run(self, operation, *args):
        if self._closed:
            raise RuntimeError('The launcher is closing')
        if self.busy:
            raise ValueError('A launcher task is already running')
        if operation not in ('inspect', 'install', 'connect', 'launch', 'shortcut', 'configure_access', 'stop_engine', 'first_use',
                             'stop_first_use'):
            raise ValueError('Unknown launcher action')
        if operation == 'install' and (self.state.get('status') != 'review' or self.state.get('errors')):
            raise ValueError('Inspect and review a valid installation plan first')
        poll = self._access_poll_thread
        if poll is not None:
            # A link check in flight finishes first, so it cannot overwrite this task's state.
            poll.join()
        with self._server_lock:
            self.state = dict(self.state, status='running')     # none is started from here on (service_ahead)
        if operation not in ('connect', 'launch'):
            self.end_service_ahead()
        self.cancelled.clear()
        self.stop_reason = 'stop'
        self.state = dict(self.state, status='running', action=operation, error=None, exception=None, denied=None, silent_exit=None, broken_code=None,
                          start_stopped=None, task={}, overall={},
                          model_groups=[] if operation == 'inspect' else self.state.get('model_groups', []))
        if operation in ('connect', 'launch', 'configure_access', 'first_use'):
            self.sections = [('open', 1)]
        def work():
            try:
                getattr(self, '_' + operation)(*args)
            except Exception as error:
                if (isinstance(error, StartStopped) and self.cancelled.is_set() and self.stop_reason == 'stop'
                        and operation != 'configure_access'):
                    # As if nothing had been started: no failure card. The launcher says it once (Session.tick).
                    logging.getLogger(__name__).info('[FreeVideo] %s', error)
                    state = {key: value for key, value in self.state.items() if key not in ('url', 'moved_from', 'engine_exit')}
                    self.state = dict(state, status='ready' if (self.selection or {}).get('ready') else 'idle',
                                      task={}, overall={}, start_stopped=True)
                    return
                from .diagnostic_resources import exception_details
                opened = self.state.get('status') == 'open'
                if operation == 'configure_access':
                    # The address change may already have stopped the old server.
                    # A remembered URL alone cannot prove the local page is usable.
                    opened = bool(self.state.get('url')) and server_info(base_url(self.state['url']))['status'] == 'freevideo'
                if operation == 'stop_engine':
                    opened = self.owns_server()         # it was not stopped: a restart that would have lost the queue
                status = 'open' if opened else 'failed'
                from .denied_access import describe
                # Inspection fails before a selection exists, so the requested folder stands in.
                engine = (self.selection or {}).get('engine') or (
                    args[0].get('engine') if args and isinstance(args[0], dict) else None)
                roots = [('INSTALL', engine)] if engine else []
                self.state = dict(self.state, status='cancelled' if self.cancelled.is_set() else status,
                                  error=str(error).strip() or type(error).__name__,
                                  exception=exception_details(error), denied=describe(error, roots),
                                  silent_exit=isinstance(error, SilentStartExit) or None,
                                  broken_code=isinstance(error, BrokenCodeExit) or None)
        if operation in ('install', 'first_use'):
            from .keep_awake import awake_for
            work = awake_for('setup', work)
        self.thread = threading.Thread(target=work, daemon=True)
        self.thread.start()

    def _service_wrote(self, log):
        """Whether the page service wrote anything to its log, beyond the launcher's own first lines."""
        try:
            return io_path(log).stat().st_size > getattr(self, 'server_log_start', 0)
        except OSError:
            return True   # unknown: not taken for a silent exit

    @staticmethod
    def _last_output(log, limit=65536):
        try:
            with io_path(log).open('rb') as stream:
                stream.seek(max(0, stream.seek(0, os.SEEK_END) - limit))
                return stream.read().decode('utf-8', 'replace')
        except OSError:
            return ''

    def _stop_engine(self, again=False):
        """The ready page's Stop: end the ComfyUI this launcher started, as exiting does, and stay open. `again`: its Restart,
        which keeps what is being made and what waits (kept_queue).

        Its worker processes end with it, which frees the GPU memory; starting again is an ordinary launch."""
        root = (self.selection or {}).get('root')
        if root:
            from . import kept_queue
            (kept_queue.ask if again else kept_queue.withdraw)(root)        # not stopped when the queue cannot be kept
        if self.owns_server() and self.server_url:
            announce_stop(self.server_url)
        url, again = self.server_url, bool(root and again)
        ours = self.owns_server()
        self.stop_owned_server(again=again)
        if root and ours and not again:
            from . import kept_queue
            kept_queue.forget_loops(root)
        if again and url:
            wait_unanswered(url)
        if self.cancelled.is_set():
            self._give_up_restart()             # asked for before the mark was there
        self.state = dict(self.state, status='ready', url=None, moved_from=None, engine_exit=None, error=None)

    def cancel(self, reason='stop'):
        if not self.cancelled.is_set():
            self.stop_reason = reason
        self.cancelled.set()
        if self.busy and self.state.get('action') in ('stop_engine', 'launch', 'connect'):
            self._give_up_restart()
        if self.setup:
            self.setup.runner.cancel(self.stop_reason)

    def _give_up_restart(self):
        """The person pressed Stop or Exit: a restart on its way ends here, with the queue it kept. One whose start failed by
        itself keeps it, for the next start."""
        root = (self.selection or {}).get('root')
        if root:
            from . import kept_queue
            if kept_queue.give_up(root) and self.stop_reason == 'stop':
                kept_queue.forget_loops(root)

    def tell_exit(self):
        """Before Exit ends an open FreeVideo: its pages say it was stopped here, as after Stop, not that it crashed. One that
        does not answer holds the exit no longer than any other request of it."""
        if self.state.get('status') == 'open' and self.owns_server() and self.server_url:
            announce_stop(self.server_url, timeout=SHUTDOWN_REQUEST_SECONDS)

    def close(self):
        """Stop only the process tree created by this launcher instance."""
        with self._server_lock:
            self._closed = True
        try:
            self.cancel('exit')
            if self.state.get('status') == 'open' and self.owns_server():
                self._give_up_restart()         # as Stop does: a mark could not be removed when its restart was over
            self.tell_exit()
        finally:
            self.end_service_ahead()
            self.stop_owned_server(grace=3)

    def _wait_setup(self):
        # The Setup service and its runner stay the single source of truth.
        while True:
            row = self.setup.status()
            self.state = dict(self.state, task=row,
                              model_groups=row.get('model_groups') or self.state.get('model_groups', []))
            phase = row.get('phase_progress', {})
            if phase.get('total') and self.section:
                self.stage(self.section, done=phase.get('done', 0), total=phase['total'], label=phase.get('label', ''))
            if self.cancelled.is_set():
                self.setup.cancel(self.stop_reason)
            if not row['busy'] and row['status'] != 'running':
                if self.cancelled.is_set() or row['status'] == 'cancelled':
                    # This launcher stopped setup: setup's own words on the way out ("interrupted by signal") are no failure.
                    raise RuntimeError(STOPPED)
                if row['status'] != 'complete' and not (row.get('action') == 'plan' and row.get('plan')):
                    raise RuntimeError(row.get('error') or row.get('tail', '') or 'Installation stopped before it finished; completed files are retained. '
                                       'Select Continue to resume.')
                return row
            self.cancelled.wait(.1)

    @plain_errors
    def _inspect(self, values):
        self.selection = None
        self.sections, self.section = [], None
        self.state = dict(status='running', action='inspect')
        if values.get('new_comfy', False):
            files, engine = installed_files.chosen(values.get('destination', ''))
        else:
            files = installed_files.existing(values['comfy'])
            engine = installed_files.engine_beside(files)
        engine = Path(plain(resolved(Path(values.get('engine') or engine).expanduser())))
        found = None if values.get('new_comfy', False) else installed_files.recorded(engine, files)
        # An installation keeps the files folder its record names, the one it opens with (restore).
        files = found['files'] if found else plain(files)
        disk_is_there(files, engine)
        check_installed_sources(self.source, files, engine)
        python = page_environment.python(engine, borrowed=True) or page_environment.base_python(engine)
        # Validate before copying even the small launcher payload.
        libraries = installed_files.model_folders(files, python)
        folders = SimpleNamespace(base_path=files, models_dir=str(Path(files) / 'models'), get_folder_paths=lambda _: libraries)
        validator = Setup(self.source, folders, SetupRunner)
        validator.validate_root(str(engine))
        source = self._own_source(engine)
        if values.get('repair'):
            # Before the check of the installation, which runs this source: a damaged compiled module would end it too.
            source_bytecode.remove(source)
            engine_bytecode.remove(engine)      # and one of a library a video
        self.setup = Setup(source, folders, SetupRunner)
        from .hf_auth import validate
        self.setup.runner.token = validate(values.get('token', ''))
        url = local_url(values.get('url', ''))
        ready = False
        if not values.get('repair'):
            try:
                _, machine = installation(source, {'FREEVIDEO_HOME': str(engine)})
                # With every quality level requested, set up again only while some are missing.
                from .sampling_assets import installed as sampling_installed
                ready = (not values.get('sampling_caches') or none_installed(machine)
                         or sampling_installed(machine))
                # An installation without the video model sets up again when the video model is asked for.
                if none_installed(machine) and values.get('only') not in ('image', 'engine'):
                    ready = False
                # The same when the other image model is chosen and its files are not here yet.
                choice = values.get('install_image')
                if ready and none_installed(machine) and choice:
                    from .image_gen import image_pack
                    if choice != image_pack.first_choice(machine.get('image_group')):
                        try:
                            ready = bool(image_pack.ready(machine['model_root'], group=image_pack.first_group(choice)))
                        except image_pack.PackError:
                            ready = False
            except (OSError, ValueError, KeyError):
                pass
        self.selection = dict(root=files, engine=str(engine), source=str(source), url=url, ready=ready,
                              python=kept_python(files, engine, values.get('python')),
                              repair_page=bool(values.get('repair')), lan_access=values.get('lan_access') is True)
        self.state = dict(self.state, selection=dict(self.selection))
        # Third-party downloads (manual models, no offline packages) are checked
        # file by file, so files the user downloaded are found on a ready engine too.
        checked = bool(values.get('download_list') or (
            values.get('model_method') == 'manual' and not values.get('offline_models')))
        if not ready or checked:
            extra = values.get('model_dirs', [])
            if not isinstance(extra, list) or any(not isinstance(p, str) for p in extra):
                raise ValueError('Model folders must be a list of directory paths')
            from .launcher_settings import extra_model_directories
            extra = extra + ([values['models']] if values.get('models') else []) + extra_model_directories()
            # A saved folder that no longer exists (for example a removed offline
            # package) has nothing to reuse; it must not stop the installation.
            extra = [p for p in dict.fromkeys(extra) if p.strip() and io_path(Path(p).expanduser()).is_dir()]
            self.setup.inspect(dict(root=str(engine), extra_libraries=extra, copy=False,
                skip_libraries=[p for p in values.get('skip_libraries') or [] if isinstance(p, str)],
                sampling_caches=bool(values.get('sampling_caches')), prepared_format=values.get('prepared_format'),
                **({'download_list': True} if checked else {}),
                **(dict(only='image', image_choice=values.get('install_image')) if values.get('only') == 'image'
                   else {'only': values['only']} if values.get('only') == 'engine' else {})))
            row = self._wait_setup()
            self.state = dict(self.state, plan=row['plan'])
            # A ready receipt covers the engine, not every model file: when the
            # file-by-file check finds models to place or download, accepting the
            # plan prepares them before connecting.
            plan = row['plan']
            if ready and checked and (
                    plan.get('download_files') or (plan.get('local_models') or {}).get('matches')):
                self.selection = dict(self.selection, ready=False)
                self.state = dict(self.state, selection=dict(self.selection))
        from .install_disk import errors as disk_errors
        disks = [dict(disk, paths=list(disk['paths']), free_bytes=disk_space.free_bytes(disk['paths'][0]))
                 for disk in self.state.get('plan', {}).get('disks', [])]
        errors = list(self.state.get('plan', {}).get('errors', []))
        self.state = dict(self.state, status='review', disks=disks, errors=list(dict.fromkeys(errors + disk_errors(disks))))

    def _install(self, accepted):
        self._set_up(accepted, then=[('open', 1)])
        self._connect()

    def _set_up(self, accepted, *, then=()):
        """Install or complete the selected FreeVideo, or change nothing where it is whole; it is not opened. then: the
        sections of what its caller does afterwards, for the overall progress."""
        if not accepted or not self.selection:
            raise ValueError('Review and accept the current installation plan first')
        selected = dict(self.selection)
        check_installed_sources(self.source, selected['root'], selected['engine'])
        self.sections = ([('engine', 8)] if not selected['ready'] else []) + [('files', 1), *then]

        def stopped():
            if self.cancelled.is_set():
                raise RuntimeError(STOPPED)
        stopped()
        if not selected['ready']:
            self.stage('engine', label='Prepare FreeVideo')
            current = self.setup.status()
            if self.setup.downloads_beside():
                # The page stays open and makes videos during the download; it is stopped when the files are there, between two.
                self.setup.making = lambda: self._still_making(selected['url'])
            else:
                self._stop_server_for_setup(selected['url'])
            self.setup.install(dict(plan_id=current.get('plan_id'), accept_licenses=True))
            self._wait_setup()
        stopped()
        # The engine's Python imports the source its editable install names (commands, direct runs):
        # move it to this source too. Only a real switch stops our idle service first.
        machine = json.loads((io_path(selected['engine']) / 'machine.json').read_text(encoding='utf-8'))
        # The packages are replaced only where the service was stopped for it; otherwise the next start does that.
        stopped_for_it = not selected['ready']
        if engine_binding.pending(machine, selected['source']):
            stopped_for_it = True
            # Whoever started it (another launcher, the freevideo command), a FreeVideo of this installation
            # that is generating keeps its packages: the switch waits for the job.
            if ends_work(loopback_url(self.server_address or self.selection['url'])):
                raise RuntimeError(ENGINE_UPDATE_WAITS + '. Try again after it finishes; the job is left running.')
            self._stop_server_for_setup(selected['url'])
        self.stage('files', label='Finishing the installation')

        def waiting(other):
            stopped()
            self.stage('files', label=INSTALL_WAIT if other else 'Finishing the installation')
        # A uv that security software removed is downloaded again, as the installer does.
        engine_binding.rebind(selected['engine'], machine, selected['source'], waiting=waiting,
                              restore=lambda root, system: uv_restore.restore(root, system, cancelled=stopped),
                              packages=stopped_for_it,
                              out=lambda label: self.stage('files', label=label), cancelled=self.cancelled.is_set)
        repaired = selected.pop('repair_page', False)
        if repaired and self.own_page_environment:
            # Windows cannot replace packages an open page has loaded.
            self._stop_server_for_setup(selected['url'])
            page_environment.ensure(selected['engine'], repair=True, cancelled=stopped)
        if repaired:
            self._clear_core_mark(selected['engine'])     # the repair a plugin's change asked for is this one
        selected['python'] = kept_python(selected['root'], selected['engine'], selected.get('python'), machine)
        shield_engine(selected['engine'])
        installed_files.record(selected['root'], selected['source'], selected['engine'])
        source_bytecode.compile_now(selected['source'], page_environment.python(selected['engine'], borrowed=True) or selected['python'],
                                    cancelled=self.cancelled.is_set)
        selected['ready'] = True
        self.selection = selected
        self.state = dict(self.state, selection=dict(selected))

    def first_use_supported(self):
        return True

    def adopt_first_use(self):
        """The engine of a first start finished installing behind the page: the selection becomes a ready one, as it does
        after a restart, once the video model is in place too. True when it changed."""
        selected = self.selection
        if not selected or not selected.get('page_only') or selected.get('ready'):
            return False
        engine = selected['engine']
        if engine_install.read(engine)['state'] != 'ready':
            return False
        try:
            machine = json.loads((io_path(engine) / 'machine.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return False
        if not isinstance(machine, dict) or machine.get('ready') is not True or none_installed(machine):
            return False
        selected = dict(selected, ready=True, python=kept_python(selected['root'], engine, selected.get('python'), machine))
        selected.pop('page_only', None)
        self.selection = selected
        self.state = dict(self.state, selection=dict(selected))
        return True

    def _own_source(self, engine):
        """The engine's code in the installation; a place that lets nothing be written is named as that."""
        try:
            return materialize_source(self.source, engine / 'launcher' / 'source')
        except OSError as error:
            from .denied_access import engine_folder_error
            explained = engine_folder_error(error, engine)
            if explained is None:
                raise
            raise explained from error

    def _first_use(self, values):
        """Open FreeVideo's page on a new installation before its engine is there. `values`: destination, engine (or
        None), url, lan_access, and what the page's Python is made with: base (a Python), uv (the download tool)."""
        files, engine = installed_files.chosen(values.get('destination', ''))
        files, engine = plain(files), Path(plain(resolved(Path(values.get('engine') or engine).expanduser())))
        disk_is_there(files, engine)
        check_installed_sources(self.source, files, engine)
        # The check its updates make, before anything is written.
        folders = SimpleNamespace(base_path=files, models_dir=str(Path(files) / 'models'), get_folder_paths=lambda _: [])
        Setup(self.source, folders, SetupRunner).validate_root(str(engine))
        source = self._own_source(engine)
        def stopped():
            if self._closed or self.cancelled.is_set():
                raise StartStopped('FreeVideo startup cancelled')
        python = page_environment.ensure(engine, base=values.get('base'), uv=values.get('uv'), cancelled=stopped)
        shield_engine(engine)
        installed_files.record(files, source, engine)
        # The engine installs behind the page: the page's own small Python runs it (the engine environment is what
        # it builds and replaces), with the copied source on its path.
        engine_install.start(engine, python, source=source)
        self.selection = dict(root=files, engine=str(engine), source=str(source), python=python,
                              url=local_url(values.get('url', '')), ready=False, page_only=True,
                              lan_access=values.get('lan_access') is True)
        self.state = dict(self.state, selection=dict(self.selection))
        try:
            self._connect()
        except StartStopped:
            # Cancel while the page was starting: the install behind it stops too. Closing the launcher does not stop it.
            if not self._closed and self.cancelled.is_set() and self.stop_reason == 'stop':
                self._stop_first_use()
            raise

    def _stop_first_use(self):
        """Cancel during the first installation: the install behind the page ends, then the page itself, which has nothing
        to work with. The folder keeps what was downloaded, and Install goes on from there."""
        if not engine_install.stop(self.selection['engine']):
            self.state = dict(self.state, status='open' if self.owns_server() else 'idle', install_stopped=False)
            return
        if self.owns_server():
            self._stop_engine()
        self.selection = None
        self.state = {key: value for key, value in dict(self.state, status='idle', url=None, task={}, overall={},
                                                        install_stopped=True).items() if key != 'selection'}

    def adopt_finished_first_use(self):
        """The engine installed behind the page is finished: the selection is a completed installation from now on
        (Launch, the models and Repair work on it). True when this call changed it."""
        selection = self.selection
        if not selection or not selection.get('page_only') or selection.get('ready'):
            return False
        if engine_install.read(selection['engine'])['state'] != 'ready':
            return False
        self.selection = {key: value for key, value in dict(selection, ready=True).items() if key != 'page_only'}
        self.state = dict(self.state, selection=dict(self.selection))
        return True

    def switch_source(self, selected, source, waiting=None):
        """Make the installation use `source` (another version's engine source, possibly an older one): the
        engine's own packages are bound to it, then the installation's record names it. Used only when going
        back to the previous version (update_rollback); a running generation is left alone and refuses. `waiting`: see
        engine_binding.rebind."""
        alone = installed_files.runs_alone(source)
        if not alone and not installed_files.is_comfyui(selected['root']):
            raise ValueError('The other version runs inside ComfyUI, and this installation has none. Nothing was changed.')
        machine = json.loads((io_path(selected['engine']) / 'machine.json').read_text(encoding='utf-8'))
        unfinished = package_updates.unfinished(selected['engine'])
        if unfinished or engine_binding.pending(machine, source):
            if ends_work(loopback_url(self.server_address or selected['url'])):
                raise RuntimeError(ENGINE_UPDATE_WAITS + '. Try again after it finishes; the job is left running.')
            self._stop_server_for_setup(selected['url'])
        if unfinished:
            # The version gone back to may not know the note of a package update that stopped midway: finished here,
            # from the files kept on this computer.
            with engine_binding._alone(selected['engine'], waiting):
                try:
                    package_updates.recover(selected['engine'])
                except Exception as error:   # going back is the way out: it goes on, and a repair there installs them
                    logging.warning('[FreeVideo] The packages could not be put back before going back: %s', error)
        from . import model_code
        model_code.serve_earlier(selected['engine'], source)
        # The packages stay as they are: the earlier version works with this one's, and nothing is downloaded to go back.
        engine_binding.rebind(selected['engine'], machine, source, waiting=waiting, restore=lambda root, system: uv_restore.restore(root, system),
                              packages=False)
        if not alone:
            deploy(selected['root'], source, selected['engine'])
        # Last: a step that fails leaves the record naming the version that still runs.
        installed_files.record(selected['root'], source, selected['engine'])

    def _move_address(self, selected):
        """Take the next free port for this ComfyUI and keep it in the selection the launcher saves."""
        url = next_free_address(selected['url'])
        if url is None:
            raise ValueError('This port and the next ones are in use or reserved by the system. Set a different local server address.')
        if self.port_move is None:
            self.port_move = urlsplit(selected['url']).port or 80
        selected = self.selection = dict(selected, url=url)
        self.state = dict(self.state, selection=dict(selected))
        return loopback_url(url), selected

    def _still_making(self, url):
        """Whether our page still makes a video; it is stopped once it does not."""
        try:
            self._stop_server_for_setup(url)
        except RuntimeError as error:
            if str(error) != SETUP_WAITS_FOR_JOB:
                raise
            return True
        return False

    def _stop_server_for_setup(self, url):
        """Setup or source rebinding replaces packages that our ComfyUI's resident worker
        keeps loaded after a video (Windows refuses to replace SageAttention's
        _fused.pyd), and a model switch must not leave the old model in that
        worker. Stop our own idle server; connecting after setup starts it
        again. A running job is never stopped, in a server another program started either."""
        address = loopback_url(self.server_address or url)
        waiting = ends_work(address) and only_wait_for_setup(address)
        if not waiting and ends_work(address):
            raise RuntimeError(SETUP_WAITS_FOR_JOB)
        root = (self.selection or {}).get('root')
        if waiting and root and self.owns_server():
            from . import kept_queue
            kept_queue.ask(root)            # they are in the queue again when the page is
        if self.owns_server():
            self.stop_owned_server()

    def ensure_shortcut(self, **asked):
        with self._shortcut_lock:
            self.shortcut_due, self._shortcut_found = False, None
            made = self._make_shortcut(dict(self.selection), **asked)
        self.state = dict(self.state, shortcut=made)

    def _make_shortcut(self, selection, **asked):
        from .desktop_shortcut import create_after_install
        made = create_after_install(selection['engine'], selection['source'],
                                    portable_root=getattr(self, 'shortcut_root', None), **asked)
        if not getattr(self, 'shortcut_root', None) and made.get('status') in ('created', 'present'):
            from . import start_program
            start_program.later(selection['engine'], selection['source'], lambda: self._icon_again(selection))
        return made

    def _icon_again(self, selection):
        """What the icon starts has gone: it starts FreeVideo.exe itself again."""
        from .desktop_shortcut import create_after_install
        with self._shortcut_lock:
            create_after_install(selection['engine'], selection['source'])

    def check_shortcut(self):
        """The window is there and no task runs: look after the icon a restore left for later, beside the window. A task that
        opens the page does it itself. Called again and again; what came of it is taken over here, where no task writes the state."""
        if self._shortcut_thread is not None:
            if self._shortcut_thread.is_alive():
                return
            self._shortcut_thread, found, self._shortcut_found = None, self._shortcut_found, None
            if found is not None:
                self.state = dict(self.state, shortcut=found)
        if not self.shortcut_due or not self.selection:
            self._shortcut_from = None
            return
        if self._shortcut_from is None:
            self._shortcut_from = time.monotonic()
        if time.monotonic() - self._shortcut_from < SHORTCUT_WAITS:
            return
        selection = dict(self.selection)

        def work():
            with self._shortcut_lock:
                if self.shortcut_due:       # else a task did it meanwhile
                    self.shortcut_due = False
                    self._shortcut_found = self._make_shortcut(selection)
        # Not a daemon: a launcher closed meanwhile ends once the copy is whole, instead of leaving half of one.
        self._shortcut_thread = threading.Thread(target=work, name='freevideo-shortcut')
        self._shortcut_thread.start()

    def _shortcut(self, previous_status='ready'):
        if not self.selection or not self.selection.get('ready'):
            raise ValueError('A completed installation is required to create its shortcut')
        self.ensure_shortcut(asked=True)
        self.state = dict(self.state, status='open' if previous_status == 'open' else 'ready')

    def _configure_access(self, values, *, connect=False):
        if not self.selection or not (self.selection.get('ready') or self.selection.get('page_only')):
            raise ValueError('Choose a completed installation first')
        url, enabled, lan_host = network_access(local_url(values.get('url') or self.selection['url']), values.get('lan_access'),
                                                values.get('lan_host'))
        changed = url != self.selection['url'] or (self.owns_server() and self.server_address != url)
        self.selection = dict(self.selection, url=url, lan_access=False)
        self.selection.pop('lan_host', None)
        if lan_host:
            self.selection['lan_host'] = lan_host
        self.state = dict(self.state, selection=dict(self.selection))
        if changed:
            self.stop_access_proxy()
        if changed or connect:
            from . import one_service
            with one_service.alone(self.selection['engine'], wait=self.cancelled.wait, stopped=self._stopped):
                self._connect_pages()
        if self.state.get('status') not in ('open', 'running'):
            return
        if enabled:
            self._start_access_proxy()
        else:
            self.stop_access_proxy()
        self.state = dict(self.state, status='open', selection=dict(self.selection))

    @plain_errors
    def _connect(self):
        saved = self.selection or {}
        self._configure_access(dict(lan_access=saved.get('lan_access'), **({'lan_host': saved['lan_host']} if saved.get('lan_host') else {})), connect=True)

    def _start_access_proxy(self, waited=False):
        from . import lan_page
        engine = self.selection['engine']
        try:
            self._open_access_proxy(waited)
        except Exception as error:
            # The page's phone panel shows why instead of waiting; a launcher closing is not a failure.
            if not (self._closed or self.cancelled.is_set()):
                lan_page.note_failure(engine, getattr(error, 'lan_reason', 'failed'))
            raise
        lan_page.forget_failure(engine)

    def _open_access_proxy(self, waited=False):
        from .comfy_service import TOKEN, check_proxy, folder, start_proxy, token
        # Off until it answers. One that waited for its address stays on meanwhile, as the switch shows it.
        if self.waits_for_address() and not waited:
            self.state = dict(self.state, lan_status='')
        self.selection = selected = dict(self.selection, lan_access=waited)
        self.state = dict(self.state, selection=dict(selected))
        if not self.owns_server():
            info = server_info(selected['url'])
            hosts = (info.get('listen') or '').split(',')
            if not hosts or not all(loopback_host(host) for host in hosts):
                raise lan_error('comfy_on_network', 'The FreeVideo already running is open to the network directly. After its jobs finish, restart it on 127.0.0.1, then turn on LAN access.')
        host = selected.get('lan_host') or '0.0.0.0'
        configuration = (*(selected[k] for k in ('root', 'engine', 'source', 'python', 'url')), host)
        if (self.access_configuration != configuration or
                self.access_proxy is not None and self.access_proxy.poll() is not None):
            self.stop_access_proxy()
        if self.access_proxy is None:
            port = selected.get('lan_port')
            if type(port) is not int or not 1 <= port <= 65535:
                port = (urlsplit(selected['url']).port or 80) + 1
            if host != '0.0.0.0' and not address_here(host):
                return self._address_away()
            candidate = next_free_address(address(host, port - 1)) if port <= 65535 else None
            if candidate is None:
                raise lan_error('ports_in_use', 'The ports for LAN access and the ports after them are in use or reserved by the system. Close the programs using these ports, then turn it on again.')
            port = urlsplit(candidate).port
            self.selection = selected = dict(selected, lan_port=port)
            self.state = dict(self.state, selection=dict(selected))
            secret = token(selected['engine'])
            from .windows_ux import external_python
            with self._server_lock, external_python():
                if self._closed or self.cancelled.is_set():
                    raise RuntimeError('LAN access startup canceled')
                self.access_proxy = start_proxy(selected, listen=host, port=port,
                    upstream=loopback_url(selected['url']), token_file=folder(selected['engine']) / TOKEN, tls=None,
                    hop_secret=self.hop_secret if self.owns_server() else None)
            try:
                check_proxy(self.access_proxy, scheme='http', port=port, secret=secret, listen=host)
                if self._closed or self.cancelled.is_set():
                    raise RuntimeError('LAN access startup canceled')
            except Exception:
                self._access_stopped()
                raise
            self.access_configuration = configuration
        self.selection = dict(selected, lan_access=True)
        self.state = dict(self.state, selection=dict(self.selection))
        self.refresh_access_links()

    def _engine_python_there(self, selected):
        """The engine's own environment whose interpreter is gone ends this start with the sentence the launcher sets the
        installation up again for (launcher_session._repair_lost_python), before a video fails with it. Once: when that
        could not be done, the next start opens the page all the same, with the works and everything else in it."""
        if self.engine_python_told or not self.own_page_environment or selected.get('ready') is False:
            return
        gone = page_environment.engine_python_gone(selected['engine'])
        if gone is None:
            return
        self.engine_python_told = True
        raise RuntimeError("FreeVideo could not start.\nEnvironment: engine\nNo Python at '%s'" % gone)

    def _service_start(self, selected, python, parsed, view):
        """(command, environment, a key log left out) of the page service, the same at every start with these settings."""
        env = (self.child_environment() if self.child_environment is not None else
               isolated_environment(selected['engine'], selected['source']))
        from .installed_entry import SAFE_PATH
        env.pop(SAFE_PATH, None)
        env['PYTHONPATH'] = str(selected['source'])
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        env.update(PYTHONUNBUFFERED='1', PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
        from .proxy import bypass_local
        if not loopback_host(parsed.hostname):
            env = bypass_local(env, parsed.hostname)
        from .engine_exit import SESSION_ENV
        env[SESSION_ENV] = self.launcher_session
        from .proxy_identity import ENV as HOP
        self.hop_secret = env.get(HOP) or self.hop_secret
        env[HOP] = self.hop_secret
        from .launcher_bridge import ENV as BRIDGE
        env.pop(BRIDGE, None)
        if self.update_bridge:
            env[BRIDGE] = str(self.update_bridge)
        command = page_service_command(dict(selected, python=python, install_python=selected.get('python')), parsed.hostname, parsed.port or 80)
        env.update(page_service_install_environment(dict(selected, install_python=selected.get('python'))))
        from .comfy_environment import configure_pages, drop_unwritable_ssl_keylog
        env = configure_pages(env)   # several cards: a worker per card under this process
        ignored_keylog = drop_unwritable_ssl_keylog(env)
        return command, launch_view.environment_view(env, view), ignored_keylog

    def service_ahead(self):
        """The window is there and nothing runs: the page service loads meanwhile, and waits for the key (service_ready). Only for an
        installation that is whole and has nothing left to do at its next start; anything else, and any failure, leaves it to the start."""
        selected, python = dict(self.selection or {}), None
        try:
            if (self._ready_service is not None or self._closed or self.state.get('status') != 'ready' or self.owns_server() or not selected.get('ready')
                    or not service_ready.written_by(selected['source']) or package_updates.pending_at_start(selected['engine'])
                    or self.state.get('core_repair_needed') or self._core_marked(selected['engine'])):
                return False
            if not self.own_page_environment or os.environ.get(page_environment.ENV) == 'off':
                python = selected.get('python')
            else:
                python = page_environment.python(selected['engine'], current=True)
            engine_bytecode.mend(selected['engine'])
            view = launch_view.for_engine(selected['engine'])
            if not python or not io_path(python).is_file() or view.used:
                return False
            command, env, _ = self._service_start(selected, python, urlsplit(selected['url']), view)
            with self._server_lock:
                if self._closed or self.state.get('status') != 'ready' or self._ready_service is not None:
                    return False
                self._ready_service = service_ready.Ready(command, selected['source'], env)
            return True
        except Exception as error:      # noqa: BLE001 - only the start is no quicker
            logging.getLogger(__name__).info('[FreeVideo] The page service was not loaded ahead: %s', error)
            return False

    def end_service_ahead(self):
        """Before anything of the installation is changed, and when the launcher closes."""
        ready, self._ready_service = self._ready_service, None
        if ready is not None:
            ready.end()

    def _page_python(self, selected):
        """The Python the page service runs in: FreeVideo's own page environment, made or repaired now when needed (never
        a Python of the person's own). Without a network it waits for one and goes on, unless an environment an earlier
        version made is there: the page runs in that one meanwhile."""
        engine = selected['engine']
        if not self.own_page_environment or os.environ.get(page_environment.ENV) == 'off':
            saved = selected.get('python') or page_environment.base_python(engine)
            if saved and io_path(saved).is_file():
                return saved
            raise ValueError(PAGE_PREPARE_FAILED % ('missing', 'Python is missing from this installation.'))
        ready = page_environment.python(engine, current=True)
        if ready:
            return ready

        def stopped():
            if self._closed or self.cancelled.is_set():
                raise StartStopped('FreeVideo startup cancelled')
        self.end_service_ahead()
        waited = time.monotonic()
        while True:
            self.stage('open', label=PAGE_PREPARING)
            try:
                return page_environment.ensure(engine, cancelled=stopped)
            except Exception as error:
                stopped()
                failure, kind = error, page_environment.failure_kind(error)
                logging.getLogger(__name__).warning('[FreeVideo] The page environment could not be prepared (%s): %s', kind, error)
            # Meanwhile an environment an earlier version made runs the page, also one it made from the person's own Python
            # (kept or put back when the new one could not be made); that one is made again at the next start.
            earlier = page_environment.python(engine, borrowed=True)
            if earlier:
                return earlier
            if kind != 'network' or time.monotonic() - waited > NETWORK_WAIT_SECONDS:
                break
            self.stage('open', label=PAGE_NETWORK_WAIT)
            while time.monotonic() - waited <= NETWORK_WAIT_SECONDS and not page_environment.online():
                for _ in range(NETWORK_CHECK_SECONDS * 2):
                    stopped()
                    time.sleep(.5)
        raise RuntimeError(PAGE_PREPARE_FAILED % (kind, str(plain_error(failure)))) from failure

    def _stopped(self):
        if self._closed or self.cancelled.is_set():
            raise StartStopped('FreeVideo startup cancelled')

    def _other_service(self, selected, url):
        """The FreeVideo that already runs this installation's tasks, at any port (one_service): (its address, its answer)
        when it is this version, which is opened; 'closed' when it was another version's, or never answered, and had
        nothing to do; 'left' when it works or cannot say (the state says so). None when there is none."""
        from . import one_service
        found = one_service.find(selected['root'], selected['engine'])
        if found is None:
            return None
        held, process, there = found
        info = one_service.answer(process, there, wait=self.cancelled.wait, stopped=self._stopped)
        if matches_server(info, selected['root'], selected['engine'], selected['source']):
            if there != url and not self.move_when_taken:
                self.state = dict(self.state, status='restart-required', url=there, error=RUNNING_ELSEWHERE)
                return 'left'
            self.selection = dict(selected, url=there)
            self.state = dict(self.state, selection=dict(self.selection))
            return there, info
        if one_service.close(held, selected['root'], selected['engine']) is not None:
            self.state = dict(self.state, status='restart-required', url=there, error=RUNNING_EARLIER)
            return 'left'
        return 'closed'

    def _without_bytecode(self, selected):
        """Whether to start once more after a start that ended before it answered: the compiled modules of its source and of its
        libraries are gone now, one of which may have been damaged, and the source is whole. A damaged source has its own way
        (BrokenCodeExit)."""
        from .desktop_runtime import source_damaged
        gone = source_bytecode.remove(selected['source']) + engine_bytecode.remove(selected['engine'])
        return gone > 0 and not source_damaged(selected['source'], self.source)

    def _connect_pages(self, moved=False, again=False, recompiled=False):
        """Open FreeVideo's own page service on the selected installation, or join the one already open on it.
        `moved`: this start already took another port because something else answered at the first one.
        `again`: the process of the start before stood still and was ended; there is no third.
        `recompiled`: this start already follows one that ended, without its compiled modules (_without_bytecode)."""
        self.state = {key: value for key, value in self.state.items() if key not in ('moved_from', 'engine_exit')}
        if not self.selection or not (self.selection['ready'] or self.selection.get('page_only')):
            raise ValueError('Choose a completed installation first')
        selected = self.selection
        from .desktop_runtime import matching_source
        self.state = dict(self.state, engine_update_available=not matching_source(self.source, selected['source']))
        # Covers old installations, deleted links and directly connecting to an
        # existing server, as well as the first installation.
        self.ensure_shortcut()
        shield_engine(selected['engine'])
        url = loopback_url(selected['url'])

        def waiting(other):
            self._stopped()
            self.stage('open', label=INSTALL_WAIT if other else 'Open FreeVideo')
        if engine_binding.binding_unfinished(selected['engine']) and server_info(url)['status'] == 'offline':
            # A power loss or crash in the middle of an update: put back what is not intact before starting. An update that
            # another launcher is still making is waited for: FreeVideo never starts from half-changed packages.
            try:
                engine_binding.recover_binding(selected['engine'], waiting=waiting)
            except BlockingIOError:
                raise
            except Exception:
                self._stopped()
        self.stage('open', label='Open FreeVideo')
        info = server_info(url)
        if not self.owns_server():
            info, left = close_network_wide(info, selected, url)
            if left:
                self.state = dict(self.state, status='restart-required', url=url, error=left)
                return
        matched = matches_server(info, selected['root'], selected['engine'], selected['source'])
        if matched and not self.owns_server() and not matches_listener(info, selected['url']):
            self.state = dict(self.state, status='restart-required', url=url, error=RUNNING_ELSEWHERE)
            return
        if (self.owns_server() and self.server_address is not None
                and self.server_address != selected['url']):
            if ends_work(loopback_url(self.server_address or self.selection['url'])):
                raise RuntimeError('A generation is running. Change the address after it finishes.')
            self.stop_owned_server()
            info = dict(status='offline')
            matched = False
        stopped_own = recompiled
        if not matched and not self.owns_server():
            found = self._other_service(selected, url)
            if found == 'left':
                return
            if found == 'closed':
                info, stopped_own = server_info(url), True
            elif found:
                url, info = found
                selected, matched = self.selection, True
        if matched:
            self.attach_console(info)
            self.opened_server = self.server
            self.stage('open', done=1, label='Ready')
            self.state = dict(self.state, status='open', url=page_url(url))
            if self.port_move is not None:
                self.state = dict(self.state, moved_from=self.port_move)
                self.port_move = None
            return
        if info['status'] == 'offline' and self.unanswered_owned():
            # The service the last start left running never answered, so nothing can be running on it: stop that one
            # tree and start again, rather than find the port taken by it. Shown as any start.
            self.stop_owned_server(grace=3)
            stopped_own = True
        # Another program's server at this address (a ComfyUI the user runs, say) keeps it: FreeVideo takes the next
        # port. A FreeVideo of this same installation is asked to be closed instead: two must not share its engine.
        movable = self.move_when_taken and not self.owns_server() and not same_installation(info, selected)
        moves = 0
        if info['status'] == 'offline' and movable and wrong_answer(info, None):
            # Something already answers at this address in FreeVideo's place (an HTTP error, a connection broken at once):
            # start on the next free port rather than find out after the start. With none free, start here: the checks
            # after the start move it or end it (WRONG_ANSWER_SECONDS).
            try:
                url, selected = self._move_address(selected)
                moves += 1
            except ValueError:
                pass
        if info['status'] != 'offline':
            if movable:
                url, selected = self._move_address(selected)
                moves += 1
                info = dict(status='offline')
            elif not self.owns_server() and same_installation(info, selected):
                self.state = dict(self.state, status='restart-required', url=url, error=RUNNING_EARLIER)
                return
            elif not self.owns_server():
                raise ValueError(PORT_TAKEN)
            if ends_work(loopback_url(self.server_address or self.selection['url'])):
                self.state = dict(self.state, status='restart-required', url=url, error=RUNNING_JOB)
                return
            # Our own idle service still runs the previous source: restart it.
            self.stage('open', label='Open FreeVideo')
            self.stop_owned_server()
        parsed = urlsplit(selected['url'])
        deadline = time.monotonic() + 10
        while True:
            try:
                bind_check(parsed.hostname, parsed.port or 80)
                break
            except OSError as error:
                # A server this launcher just stopped can hold the port briefly.
                if (info['status'] != 'offline' or stopped_own) and time.monotonic() < deadline:
                    self.cancelled.wait(.5)
                    continue
                if error.errno == errno.EADDRNOTAVAIL:
                    raise ValueError('This address does not belong to this computer. Enter one of its IP addresses or 0.0.0.0.') from error
                if movable and moves < 12:
                    # A program that answers no request holds the address.
                    url, selected = self._move_address(selected)
                    moves += 1
                    parsed = urlsplit(selected['url'])
                    continue
                raise ValueError(PORT_TAKEN) from error
        bring_works_back(selected)
        engine_bytecode.mend(selected['engine'])
        if package_updates.pending_at_start(selected['engine']) and (not (moves or moved) or package_updates.unfinished(selected['engine'])):
            # An update that was offline or stopped midway left packages behind. Nothing of this installation runs here: what
            # held the address before a move may be an earlier FreeVideo of it that cannot be asked, so that start replaces
            # none, and only puts back what stopped midway.
            self.end_service_ahead()
            self.stage('open', label=package_updates.LABEL)
            package_updates.update_at_start(selected['engine'], cancelled=self.cancelled.is_set, waiting=waiting,
                                            restore=lambda root, system: uv_restore.restore(root, system))
            self.stage('open', label='Open FreeVideo')
        # Before anything is started: a folder Windows needs a short name for and cannot give one stops here.
        view = launch_view.for_engine(selected['engine'])
        python = self._page_python(selected)
        self._engine_python_there(selected)
        managed = managed_frontend(dict(selected, python=python))
        directory = io_path(selected['engine']) / 'launcher' / 'comfy-runs' / (time.strftime('%Y%m%dT%H%M%S') + '-' + secrets.token_hex(4))
        directory.mkdir(parents=True)
        prune_runs(directory.parent, keep=directory)
        self.server_log = Path(plain(directory / 'comfy.log'))
        save(Path(selected['engine']) / 'launcher/comfy-console.json',
             dict(log=str(self.server_log.relative_to(Path(selected['engine']) / 'launcher'))))
        command, env, ignored_keylog = self._service_start(selected, python, parsed, view)
        token = secrets.token_hex(8)
        from . import service_note
        # What only this start has; all else a service that waits was started with already (service_ready).
        own = {'FREEVIDEO_COMFY_LOG': str(self.server_log), START_TOKEN_ENV: token, service_note.ENV: plain(directory)}
        context = dict(environment='freevideo-managed' if managed else 'existing-comfyui', custom_nodes='none',
                       host='freevideo-pages')
        from .windows_ux import external_python
        with self._server_lock, external_python(), io_path(self.server_log).open('wb') as log:
            if self._closed or self.cancelled.is_set():
                raise StartStopped('FreeVideo startup cancelled')
            if ignored_keylog:
                log.write(('[FreeVideo] SSLKEYLOGFILE points to a file that cannot be written (%s): '
                           'ignored for this start.\n' % ignored_keylog).encode('utf-8', 'replace'))
                log.flush()
            # What the launcher itself wrote: the service's own output starts after it (a start that ends with none is told apart).
            self.server_log_start = log.tell()
            # Keep durable embedded output, but own the whole tree: Windows
            # Job / Linux supervisor also reclaim independently grouped model
            # workers when the launcher dies without running Python cleanup.
            ready, self._ready_service = self._ready_service, None
            server = ready and ready.take(command, selected['source'], env, more=own, log=plain(self.server_log))
            context['loaded_ahead'] = server is not None
            if server is None:
                server = processes.popen(command, cwd=selected['source'], env=dict(env, **own), stdin=subprocess.DEVNULL,
                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True, supervise=True)
            self.server = server
            service_note.started(directory, token, urlsplit(url).port or 80, lambda: server.poll() is None)
            self.unanswered_start = None
            # When it was started, so a crash record of Windows can be matched to this run (crash_event).
            self.server_started_at = time.time()
            from .engine_exit import oom_baseline
            # The kernel's out-of-memory counts when the service started: its own cgroup's, and the whole computer's.
            self.server_oom_kills = oom_baseline(server.pid)
            self.server_url = url
            self.server_address = selected['url']
        # Not in the server's log: what stands there after the start counts as the service's own output.
        if processes.start_note(server):
            context = dict(context, start_note=processes.start_note(server))
        if again:
            context = dict(context, started_again=True)
        save(directory / 'launch.json', dict(command=command, pid=server.pid, root=selected['root'], url=url, **context))
        self.state = dict(self.state, task=dict(progress=dict(label='Starting FreeVideo', detail=''), log=plain(directory)))
        waiting_since = time.monotonic()
        # What the checks found, so a start that runs out says whether the service ever answered (launch.json, details).
        checks, answered = {}, False
        # Since when every check was answered, but not by this start (wrong_answer), or never got there (cannot_reach). A
        # service that writes down when it is open has only not opened yet: another port would change nothing for it.
        wrong_since = None
        says_open = service_note.written_by(selected['source'])
        notes_steps = start_steps.written_by(selected['source'])
        still = start_steps.Still(directory, server) if notes_steps and not again else None

        def found(check):
            summary = dict(seconds=round(time.monotonic() - waiting_since), last=check, found=checks)
            if not answered:
                summary['stopped_at'] = start_steps.stopped_at(directory, server, '127.0.0.1', urlsplit(url).port or 80,
                                                               noted=notes_steps, note=processes.start_note(server))
                if again:
                    summary['stopped_at'].append('Started a second time: the first process stood still')
            save(directory / 'launch.json', dict(command=command, pid=server.pid, root=selected['root'], url=url, **context,
                                                 start_checks=summary))
            return summary
        extended = False
        working = start_steps.Working(server)
        shown = 0.
        # Start-up has no countable steps. The bar creeps through the last section and stays below the
        # displayed 97%, so a long start never reads as nearly done and then waits there.
        ceiling = self.open_ceiling()
        while True:
            now = time.monotonic()
            fraction = round(ceiling * (1 - 1 / (1 + (now - waiting_since) / 30)), 2)
            if self.section == 'open' and fraction >= shown + .02:
                shown = fraction
                self.stage('open', done=fraction, label=(self.state.get('overall') or {}).get('label', 'Open FreeVideo'))
            if self.cancelled.is_set():
                with self._server_lock:
                    if self.server is server:
                        self.stop_owned_server(grace=3)
                raise StartStopped('FreeVideo startup cancelled')
            if server.poll() is not None:
                if server.returncode != 0 and not answered and not recompiled and self._without_bytecode(selected):
                    logging.getLogger(__name__).warning('[FreeVideo] The page ended before it opened (exit code %s); starting '
                                                        'once more without its compiled modules.', server.returncode)
                    return self._connect_pages(moved=moved, again=again, recompiled=True)
                from .failure_details import startup_failure
                from . import crash_event
                crash = None
                if os.name == 'nt' and crash_event.native(server.returncode):
                    crash = crash_event.read(getattr(self, 'server_started_at', time.time() - 600), pids={server.pid},
                                             roots=[selected['engine'], selected['root']])
                message = startup_failure(START_FAILED, directory / 'comfy.log',
                                          exit_code=server.returncode, context=context, crash=crash)
                if managed:
                    # Only on this failure path: it reads every package's RECORD.
                    from .failure_details import ENVIRONMENT_FILES
                    from .runtime_libraries import incomplete
                    changed = incomplete(python)
                    if changed:
                        message += '\n\n' + ENVIRONMENT_FILES + ', '.join(changed)
                if server.returncode != 0 and not self._service_wrote(directory / 'comfy.log'):
                    raise SilentStartExit(message)
                if server.returncode != 0 and own_code_broken(self._last_output(directory / 'comfy.log')):
                    raise BrokenCodeExit(message)
                raise RuntimeError(message)
            info = server_info(url)
            check = start_check(info, selected['root'], selected['engine'], selected['source'], token)
            checks[check] = checks.get(check, 0) + 1
            if wrong_answer(info, token) or cannot_reach(info) and not says_open:
                wrong_since = now if wrong_since is None else wrong_since
            else:
                wrong_since = None
                answered = answered or info.get('status') != 'offline'
            if wrong_since is not None and now - wrong_since >= WRONG_ANSWER_SECONDS:
                if moved or not self.move_when_taken:
                    break   # a second port did not help either (or the port was asked for): say so now, not in 10 minutes
                with self._server_lock:
                    if self.server is server:
                        self.stop_owned_server(grace=3)
                try:
                    self._move_address(selected)
                except ValueError:
                    break
                logging.getLogger(__name__).warning('[FreeVideo] %s (%s); starting on the next free port.',
                                                    'The page address could not be reached' if cannot_reach(info) else
                                                    'Another program answered at the page address', check)
                return self._connect_pages(moved=True, again=again, recompiled=recompiled)
            if not wrong_answer(info, token) and matches_server(info, selected['root'], selected['engine'], selected['source']):
                self.opened_server = server
                self.stage('open', done=1, label='Ready')
                self.state = dict(self.state, status='open', url=page_url(url))
                if self.port_move is not None:
                    self.state = dict(self.state, moved_from=self.port_move)
                    self.port_move = None
                return
            if (still is not None and not answered and self.server is server and still.too_long(now)
                    and not self._service_wrote(directory / 'comfy.log')):
                found(check)
                with self._server_lock:
                    if self.server is server:
                        self.stop_owned_server(grace=3)
                logging.getLogger(__name__).warning('[FreeVideo] The new process stands still; starting once more.')
                return self._connect_pages(moved=moved, again=True, recompiled=recompiled)
            if now - waiting_since >= START_WAIT_SECONDS:
                # One that answers, and not as this start, is loaded: waiting longer changes nothing.
                works = not answered and working.look(now)
                if now - waiting_since >= START_WAIT_LIMIT_SECONDS and not works:
                    break
                if not extended:
                    extended = True
                    self.state = dict(self.state, task=dict(progress=dict(
                        label='Starting FreeVideo', detail='Still loading. This may take a few more minutes.'), log=plain(directory)))
            self.cancelled.wait(.5)
        if not answered:
            self.unanswered_start = dict(server=server, pid=server.pid, started=processes.started_at(server.pid))
        from .failure_details import startup_failure
        raise RuntimeError(startup_failure(START_UNANSWERED, directory / 'comfy.log', checks=found(check)))
