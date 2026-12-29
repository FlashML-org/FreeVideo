"""The large packages of a Linux environment, downloaded so that a broken connection goes on where it stopped.

uv unpacks a package while it arrives. When the connection breaks it starts that package again from its first byte, and
with several large ones on their way a minute without network costs about a gigabyte (measured with uv 0.9.0 and 0.14.0).
So setup fetches the packages of large_packages.json itself, several at once, into files it can resume and has checked
against their digests, and hands each to uv as soon as it is complete. The usual install command runs afterwards and finds
them installed. Whatever does not work out here is left to that command.

uv remembers in its cache which index a package came from, and an environment made again later takes it from there. A path
or a changing port would be forgotten with the file. So a small server in this process answers for one index name that
stays the same and exists nowhere else; uv reaches it as its proxy, for this command only.
"""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from email.utils import formatdate
import html
import importlib.metadata
import json
import logging
import os
from pathlib import Path
import re
import platform
import shutil
import socket
import subprocess
import threading
import time
from urllib.parse import quote, unquote, urlsplit

from . import disk_space, network, processes, torch_download
from .environments import linux_machine, uv_file_arguments
from .long_paths import plain
from .prebuilt_wheels import ONLY_WHEELS
from .runtime_libraries import normalize_name, site_for

LIST = Path(__file__).with_name('large_packages.json')
FOLDER = 'large-packages'
HOST = 'wheels.freevideo.invalid'
INDEX = 'http://' + HOST + '/simple'
AT_ONCE = 4
SPARE_BYTES = 2**30
# How often one package is tried again while the connection is gone, and how long no byte of any may arrive before the
# usual command gets its turn.
CYCLES = 8
SILENT_SECONDS = 180
# Whose own choice of index or files decides, not this list.
OWN_CHOICE = ('UV_DEFAULT_INDEX', 'UV_INDEX_URL', 'PIP_INDEX_URL', 'UV_INDEX', 'UV_EXTRA_INDEX_URL', 'PIP_EXTRA_INDEX_URL',
              'UV_FIND_LINKS', 'UV_NO_CACHE')
INDEX_KEYS = ('UV_DEFAULT_INDEX', 'UV_INDEX_URL', 'UV_INDEX', 'UV_EXTRA_INDEX_URL', 'UV_INDEX_STRATEGY', 'UV_FIND_LINKS')


class Cancelled(RuntimeError):
    pass


def catalog(machine=None):
    machine = linux_machine(machine)
    return [row for row in json.loads(LIST.read_text(encoding='utf-8'))['linux_cp312'] if row['machine'] == machine]


def installed_versions(python):
    site = site_for(python)
    return {} if site is None else {normalize_name(row.metadata['Name']): row.version for row in
                                    importlib.metadata.distributions(path=[str(site)]) if row.metadata['Name']}


def pinned(constraints):
    rows = (re.match(r'([\w.-]+)==([^\s;]+)', line) for line in Path(constraints).read_text(encoding='utf-8').splitlines())
    return {normalize_name(row[1]): row[2] for row in rows if row}


def fits(row, libc=None):
    """Whether this computer's C library is new enough for the wheel; uv would refuse it after the download."""
    name, version = platform.libc_ver() if libc is None else libc
    needs = min(((int(a), int(b)) for a, b in re.findall(r'manylinux_(\d+)_(\d+)_', row['filename'])), default=(2, 17))
    return name == 'glibc' and tuple(int(part) for part in re.findall(r'\d+', version)[:2]) >= needs


def folder(root):
    return Path(root) / 'downloads' / FOLDER


def clear(root):
    """Every large package is installed: what a download left behind is of no more use."""
    path = folder(root)
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)


def here(root):
    """Bytes of the packages that are being downloaded, or wait to be installed. A file may go while this looks."""
    total = 0
    for path in folder(root).glob('*.whl*'):
        try:
            total += path.stat().st_size
        except OSError:
            pass
    return total


def room(root, rows):
    """Whether the disk holds the installed packages and, beside them, the archives that are here at the same time."""
    archives = sum(sorted((row['bytes'] for row in rows), reverse=True)[:AT_ONCE + 1])
    return disk_space.free_bytes(root) + here(root) >= sum(row['unpacked'] for row in rows) + archives + SPARE_BYTES


class Index:
    """HTTP for uv alone: the pages and files of these packages, one answer to a connection. Written on a socket, for the
    launcher has no http.server in it: with a module it was not built with, everybody would need the whole package of an
    update instead of the small one."""

    def __init__(self, rows):
        self.rows, self.files, self.closing = rows, {}, threading.Event()
        self.socket = socket.create_server(('127.0.0.1', 0))
        self.socket.settimeout(.1)
        self.port = self.socket.getsockname()[1]
        self.thread = threading.Thread(target=self.listen, daemon=True)
        self.thread.start()

    def close(self):
        self.closing.set()
        self.thread.join(5)
        self.socket.close()

    def listen(self):
        while not self.closing.is_set():
            try:
                connection = self.socket.accept()[0]
            except OSError:         # nobody for a moment, or one that went away at once
                continue
            threading.Thread(target=self.serve, args=(connection,), daemon=True).start()

    def serve(self, connection):
        try:
            with connection, connection.makefile('rb') as asked:
                connection.settimeout(60)
                method, address, _ = asked.readline(2**16).decode('latin-1').split()
                while asked.readline(2**16).strip():
                    pass
                connection.settimeout(None)         # uv unpacks what it is sent, as fast as the disk lets it
                self.answer(connection, method, urlsplit(address))
        except (OSError, ValueError):               # uv went away, or this was not HTTP
            pass

    def answer(self, connection, method, address):
        def head(status, size, **headers):
            headers = {'Date': formatdate(usegmt=True), 'Content-Length': size, 'Connection': 'close', **headers}
            connection.sendall(('HTTP/1.1 %s\r\n%s\r\n' % (status, ''.join('%s: %s\r\n' % row for row in headers.items()))).encode('latin-1'))
        name = unquote(address.path.rstrip('/').rsplit('/', 1)[-1])
        if method not in ('GET', 'HEAD'):
            return head('405 Method Not Allowed', 0)
        if address.netloc != HOST:      # only uv's requests for the index above; this is no way to anywhere else
            return head('404 Not Found', 0)
        path = self.files.get(name) if address.path.startswith('/files/') else None
        if path is not None:
            with path.open('rb') as stream:
                head('200 OK', os.fstat(stream.fileno()).st_size, **{'Content-Type': 'application/octet-stream',
                                                                      'Cache-Control': 'max-age=365000000, immutable'})
                if method == 'GET':
                    connection.sendfile(stream)
            return
        rows = [row for row in self.rows if row['filename'] in self.files
                and address.path.rstrip('/') == '/simple/' + normalize_name(row['package'])]
        if not rows:
            return head('404 Not Found', 0)
        body = ''.join('<a href="/files/%s#sha256=%s">%s</a>\n' % (quote(row['filename']), row['sha256'], html.escape(row['filename']))
                       for row in rows).encode()
        # Never kept as it is: a later version of the package is offered on the same page.
        head('200 OK', len(body), **{'Content-Type': 'text/html', 'Cache-Control': 'no-cache'})
        if method == 'GET':
            connection.sendall(body)


@contextmanager
def serving(rows):
    server = Index(rows)
    try:
        yield server
    finally:
        server.close()


def index_environment(environ, port=None):
    """uv's environment for the index above: only this request path, whatever proxy the person uses for everything else."""
    drop = {*INDEX_KEYS, *network.PROXY_KEYS}
    env = {key: value for key, value in environ.items() if key not in drop}
    if port:
        env.update({key: 'http://127.0.0.1:%d' % port for key in ('HTTP_PROXY', 'http_proxy')})
    return dict(env, UV_NO_CONFIG='1')


class Installer:
    """One environment's large packages. install() returns whether every one of them is installed."""

    def __init__(self, uv, python, rows, *, root, networking, env, ui, check, log, family):
        self.uv, self.python, self.rows, self.root = str(uv), str(python), rows, Path(root)
        self.networking, self.env, self.ui, self.check, self.log, self.family = networking, env, ui, check, log, family
        self.into = ['--python', self.python]
        self.stopped = threading.Event()
        self.lock, self.looked, self.arrived, self.since = threading.Lock(), 0., -1, time.monotonic()

    def run(self, arguments, env):
        """A short uv command; its words go to the log file of this step. The exit code."""
        command, cwd = uv_file_arguments([self.uv, 'pip', 'install', *ONLY_WHEELS, *arguments])
        with open(self.log, 'ab') as stream:
            stream.write(('$ ' + ' '.join(command) + '\n').encode('utf-8', 'replace'))
            stream.flush()
            child = processes.popen(command, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                                    start_new_session=True, supervise=True)
            try:
                while True:
                    try:
                        return child.wait(timeout=.25)
                    except subprocess.TimeoutExpired:
                        self.check()
            except BaseException:
                processes.stop(child)
                raise

    def requirement(self, rows):
        path = folder(self.root) / 'requirements.txt'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(''.join('%s==%s --hash=sha256:%s\n' % (row['package'], row['version'], row['sha256']) for row in rows), encoding='utf-8')
        return ['--no-deps', '--default-index', INDEX, '-r', str(path)]

    def cached(self, rows):
        """The rows whose package uv's cache does not hold; the others are installed from it."""
        cache = Path(self.env.get('UV_CACHE_DIR') or self.root / 'downloads' / 'uv-cache')
        # uv keeps a folder per index and package (wheels-v5/index/<index>/<package>, wheels-v5/pypi/<package>).
        known = {path.name for pattern in ('wheels-v*/pypi/*', 'wheels-v*/index/*/*') for path in cache.glob(pattern)}
        there = [row for row in rows if normalize_name(row['package']) in known]
        left = [row for row in rows if row not in there]
        offline = index_environment(self.env)
        if there and self.run([*self.into, '--offline', *self.requirement(there)], offline) == 0:
            return left
        for row in there:
            if self.run([*self.into, '--offline', *self.requirement([row])], offline) == 0:
                continue
            # An environment made by an earlier version left it there under the usual index.
            family = self.family if row['family'] == 'torch' or row['package'].startswith('nvidia-') else 'pypi'
            usual = network.package_environment(self.networking, family, network.ordered(self.networking, family)[0], self.env)
            if self.run([*self.into, '--offline', '--no-deps', '%(package)s==%(version)s' % row], usual) != 0:
                left.append(row)
        return left

    def stop_check(self):
        if self.stopped.is_set():
            raise Cancelled('Stopped with the others.')
        self.check()
        with self.lock:
            now = time.monotonic()
            if now - self.looked < 1:
                return
            self.looked, before = now, self.arrived
            self.arrived = here(self.root)
            if self.arrived != before:
                self.since = now
            elif now - self.since > SILENT_SECONDS and not network.outage_goes_on():
                raise Cancelled('Nothing arrived for %d seconds.' % SILENT_SECONDS)

    def download(self, row, receipt):
        return torch_download.fetch(row, self.root, self.family if row['family'] == 'torch' else 'pypi',
                                    dict(self.networking, side_by_side=True), self.env, self.ui, self.stop_check, receipt=receipt,
                                    folder=FOLDER, low_speed_limit=64 * 1024, cycles=CYCLES)

    def fetch_and_hand_over(self, rows):
        """Downloads side by side, each installed as soon as it is complete. The rows that did not get there."""
        left, receipt, self.since = [], [], time.monotonic()
        waiting = sorted(rows, key=lambda row: -row['bytes'])
        with serving(rows) as server, ThreadPoolExecutor(AT_ONCE, thread_name_prefix='large-package') as pool:
            env = index_environment(self.env, server.port)
            running = {}
            try:
                while waiting or running:
                    while waiting and len(running) < AT_ONCE:
                        row = waiting.pop(0)
                        running[pool.submit(self.download, row, receipt)] = row
                    for future in wait(running, return_when=FIRST_COMPLETED).done:
                        row = running.pop(future)
                        try:
                            path = future.result()
                        except Exception as error:
                            self.check()
                            if disk_space.ran_out(error):
                                raise
                            logging.getLogger(__name__).warning('%s is left to uv: %s', row['filename'], error)
                            left.append(row)
                            if not all(each.get('error_class') in ('http', 'integrity') for each in getattr(error, 'package_attempts', ())):
                                # No connection for minutes: the others would each wait as long for the same answer.
                                left, waiting = [*left, *waiting], []
                            continue
                        server.files[row['filename']] = path
                        installed = self.run([*self.into, *self.requirement([row])], env) == 0
                        del server.files[row['filename']]
                        path.unlink(missing_ok=True)
                        if not installed:
                            # uv says no to this one here, and will to the others: they are not fetched for nothing.
                            self.stopped.set()
                            left, waiting = [*left, row, *waiting], []
            except BaseException:
                self.stopped.set()
                raise
            finally:
                if receipt:
                    torch_download.record(self.root, dict(at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), reason='large packages',
                                                          repaired=[], wheels=receipt))
        return left

    def install(self):
        installed = installed_versions(self.python)
        present = [installed.get(normalize_name(row['package'])) for row in self.rows]
        rows = [row for row, version in zip(self.rows, present) if version != row['version']]
        if not rows:
            return True
        # An environment that works with other versions is the usual command's: it changes nothing before it has every
        # package, the small ones too.
        if any(version not in (None, row['version']) for row, version in zip(self.rows, present)):
            return False
        self.check()
        # Before the room is looked at: what uv's cache holds takes little of it, and the usual command cannot find it there.
        rows = self.cached(rows)
        if not rows:
            return True
        if self.env.get('UV_OFFLINE'):
            return False
        if not room(self.root, rows):
            clear(self.root)            # the usual command needs that space and cannot go on from these files
            return False
        return not self.fetch_and_hand_over(rows)


def install(uv, python, constraints, *, root, networking, env, ui, check, log, family):
    """Put the large packages this environment pins into it. False when the usual command has some or all of it to do.

    Stops only for a cancelled setup and a full disk; every other trouble is that command's."""
    if any(env.get(key) for key in OWN_CHOICE):
        return False
    try:
        pins = pinned(constraints)
        rows = [row for row in catalog() if pins.get(normalize_name(row['package'])) == row['version']]
        return bool(rows) and all(map(fits, rows)) and Installer(uv, python, rows, root=root, networking=networking, env=env, ui=ui,
                                                                 check=check, log=log, family=family).install()
    except Exception as error:
        check()
        if disk_space.ran_out(error):
            raise
        logging.getLogger(__name__).warning('The large packages are left to uv: %s', plain(str(error)))
        return False
