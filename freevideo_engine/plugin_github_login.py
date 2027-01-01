"""Signing in to GitHub for publishing a plugin, with GitHub's own command line tool (gh) and nothing else of ours.

FreeVideo has no GitHub App. The official gh of one fixed version (its sha256 is here) is kept in FreeVideo's own folder;
nothing is installed on the computer. `gh auth login` gives the code the sign-in card shows. gh writes what it got into a
folder made for this one sign-in; FreeVideo reads it once and deletes the folder, so the sign-in is in memory only and
gh's place in the system keychain, where the person's own gh keeps theirs, is never touched.

FreeVideo may be closed while gh still waits for the person, who then allows it: gh would write the sign-in and nobody
would delete it. So the folder and gh's process are noted on disk, a normal exit ends both, and after any other end the
next start does: first gh, then the folder (gh would make the folder again).

What the person allows on GitHub's page is wide and gh cannot ask for less: all their repositories, private ones too. The
sign-in card says so. FreeVideo uses it for one thing, the plugin's own repository and the request to list it, and keeps it
nowhere afterwards (plugin_publishing.Publisher.sign_out).

A gh the person signed in themselves is used only after they said yes (`theirs` names the account without reading the
token), is never written to and never signed out.
"""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import zipfile
from pathlib import Path

VERSION = '2.108.0'
SOURCE = 'https://github.com/cli/cli/releases/download/v%s/' % VERSION
# (system, machine): file, sha256, bytes, as gh_<version>_checksums.txt of that release says.
FILES = {
    ('linux', 'x86_64'): ('gh_%s_linux_amd64.tar.gz', '09e70fd99387e52be0194131aafbac111d3404970ccc0a936f77654bba5f691e', 15257291),
    ('linux', 'arm64'): ('gh_%s_linux_arm64.tar.gz', '46bb1b078dc84ce817b6a14dc1eeb3e1d7c7e6c16f61a84b73ed8a2f4466df02', 13866349),
    ('darwin', 'x86_64'): ('gh_%s_macOS_amd64.zip', '6cbee34b495083414c5d24539741b1cd0628ac96f8ee1007ca205f1a4a3f50c4', 15944025),
    ('darwin', 'arm64'): ('gh_%s_macOS_arm64.zip', '1d64e18a3b08c9c22109179b4c7e71efee59851afdcf36a67f0dbedbb77dc509', 14320655),
    ('win32', 'x86_64'): ('gh_%s_windows_amd64.zip', 'fbf16c540c4c167fd0b55da15e52cd62ee47a36bdb54e3092583699eff301ef7', 15420133),
    ('win32', 'arm64'): ('gh_%s_windows_arm64.zip', 'b5c83ab9c836e89ebbe779902495565903b9eddf98688c7bf4af8898693c087e', 13839077),
}
MACHINES = {'amd64': 'x86_64', 'x64': 'x86_64', 'aarch64': 'arm64'}
SIGN_IN = 'https://github.com/login/device'
SIGN_UP = 'https://github.com/signup'
CODE = re.compile(r'\b[A-Z0-9]{4}-[A-Z0-9]{4}\b')
TOKEN = re.compile(r'[A-Za-z0-9_]{20,255}')
CODE_SECONDS = 30       # how long gh may take to give the code
TOOL_SECONDS = 20
MOST_TOOL = 200 * 1024 * 1024
MARK = 'freevideo-sign-in-'     # the folders made for one sign-in, in the person's own temporary folder
NOTE = 'sign-in.json'   # in our folder: the sign-in under way


class Failed(Exception):
    """code: offline (GitHub or the download was not reached), unsupported (no gh for this computer), failed."""
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _spec(system=None, machine=None):
    system = system or ('linux' if sys.platform.startswith('linux') else sys.platform)
    machine = (machine or platform.machine()).lower()
    found = FILES.get((system, MACHINES.get(machine, machine)))
    if found is None:
        raise Failed('unsupported')
    return found[0] % VERSION, found[1], found[2], 'gh.exe' if system == 'win32' else 'gh'


def _sha256(path):
    value = hashlib.sha256()
    with open(path, 'rb') as stream:
        while block := stream.read(1 << 20):
            value.update(block)
    return value.hexdigest()


def _download(url, path, sha256, size):
    """The engine's own downloader for one GitHub file whose SHA-256 is known: the sources and the proxy the person set apply here
    as everywhere."""
    from . import adaln_assets, network
    networking = adaln_assets._download_plan()
    network.download(network.pinned_urls(networking, url), path, sha256, network=networking, size=size, category='github')


def _program(archive, name):
    """The bytes of bin/gh in the official archive; no other member is read."""
    def wanted(member):
        parts = member.replace('\\', '/').split('/')
        return parts[-2:] == ['bin', name] and '..' not in parts
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as pack:
            rows = [i for i in pack.infolist() if wanted(i.filename) and i.file_size <= MOST_TOOL]
            if len(rows) == 1:
                return pack.read(rows[0])
    else:
        with tarfile.open(archive) as pack:
            rows = [m for m in pack.getmembers() if m.isfile() and wanted(m.name) and m.size <= MOST_TOOL]
            if len(rows) == 1:
                return pack.extractfile(rows[0]).read()
    raise Failed('failed')


def _environment(config=None):
    """gh's environment: a token or another host set for the person's own gh never decides who publishes here, and gh
    sends no usage data and asks nothing."""
    env = {k: v for k, v in os.environ.items() if k.upper() not in (
        'GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN', 'GH_HOST', 'GH_REPO', 'GH_DEBUG', 'DEBUG')}
    env.update(GH_PROMPT_DISABLED='1', GH_NO_UPDATE_NOTIFIER='1', GH_TELEMETRY='0', NO_COLOR='1')
    if config is not None:
        env['GH_CONFIG_DIR'] = str(config)
    return env


def _flags():
    return dict(creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) if os.name == 'nt' else {}


def _born(pid):
    """When the process started, or None when it is gone: a number that is used again does not match."""
    import psutil
    try:
        return psutil.Process(pid).create_time()
    except (psutil.Error, OSError, ValueError, TypeError, OverflowError):
        return None


def _left_running(note):
    """The gh of a noted sign-in, when it still runs."""
    import psutil
    pid, born = note.get('pid'), note.get('born')
    if pid is not None:
        return [psutil.Process(pid)] if born is not None and _born(pid) == born else []
    # Closed between starting gh and noting it: gh is the one told to use this folder. Only a gh is asked what it was
    # told: to read that of every program is slow, and to a security program it looks like spying.
    found = []
    for process in psutil.process_iter():
        try:
            if process.name().lower() in ('gh', 'gh.exe') and process.environ().get('GH_CONFIG_DIR') == note['folder']:
                found.append(process)
        except (psutil.Error, OSError):
            pass
    return found


class GitHubLogin:
    """folder: FreeVideo's own folder, for the tool and the note of a sign-in under way."""
    def __init__(self, folder, *, download=_download, find=shutil.which):
        self.folder, self.download, self.find = Path(folder), download, find
        self._lock = threading.Lock()
        self._process = self._config = None
        self._output = []
        self.clear()

    # ---- the tool
    def tool(self):
        """gh of the fixed version in our folder, downloaded and checked when it is not there."""
        archive_name, sha256, size, name = _spec()
        place = self.folder / VERSION
        program, note = place / name, place / 'sha256'
        try:
            if program.is_file() and note.read_text(encoding='ascii').strip() == _sha256(program):
                return program
        except (OSError, ValueError):
            pass
        place.mkdir(parents=True, exist_ok=True)
        archive = place / archive_name
        try:
            self.download(SOURCE + archive_name, archive, sha256, size)
        except Failed:
            raise
        except Exception as error:   # noqa: BLE001 - whatever stopped it, the tool is not here
            raise Failed('offline') from error
        if _sha256(archive) != sha256:
            archive.unlink(missing_ok=True)
            raise Failed('failed')
        data = _program(archive, name)
        part = place / (name + '.part')
        part.write_bytes(data)
        part.chmod(0o700)
        os.replace(part, program)
        note.write_text(hashlib.sha256(data).hexdigest(), encoding='ascii')
        archive.unlink(missing_ok=True)
        return program

    def ready(self):
        """Whether the tool is here already: signing in then downloads nothing."""
        try:
            return (self.folder / VERSION / _spec()[3]).is_file()
        except Failed:
            return False

    def getting(self):
        """{got, size} in bytes while the tool is being downloaded, else None."""
        try:
            name, _, size, _ = _spec()
            got = max((f.stat().st_size for f in (self.folder / VERSION).glob(name + '*') if not f.name.endswith('.json')), default=None)
        except (Failed, OSError):
            return None
        return None if got is None else dict(got=min(got, size), size=size)

    def _ask(self, program, *args, config=None):
        try:
            done = subprocess.run([str(program), *args], env=_environment(config), stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, encoding='utf-8', errors='replace', timeout=TOOL_SECONDS, **_flags())
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout.strip() if done.returncode == 0 else None

    # ---- a gh the person signed in themselves
    def _their_program(self):
        """Their gh, by its full address. Windows looks in the current folder first: a gh found there is not used."""
        program = self.find('gh')
        if not program or not os.path.isabs(program) or os.path.realpath(os.path.dirname(program)) == os.path.realpath(os.getcwd()):
            return None
        return program

    def theirs(self):
        """The account the person's own gh is signed in with, or None. Reads its settings only, never the token."""
        program = self._their_program()
        login = self._ask(program, 'config', 'get', 'user', '--host', 'github.com') if program else None
        return login if login and re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})', login) else None

    def use_theirs(self):
        """The token of the person's own gh, after they said yes. Kept by the caller in memory; that gh is left as it is."""
        program = self._their_program()
        token = self._ask(program, 'auth', 'token', '--hostname', 'github.com') if program else None
        if not token or not TOKEN.fullmatch(token):
            raise Failed('failed')
        return token

    # ---- signing in
    def start(self):
        """{user_code, verification_uri}: gh waits for the person from here on (wait)."""
        self.cancel()
        self.clear()
        program = self.tool()
        self.folder.mkdir(parents=True, exist_ok=True)
        # In the person's own temporary folder: FreeVideo's may be on a drive where other accounts of the computer can read.
        config = Path(tempfile.mkdtemp(prefix=MARK))
        note = dict(folder=str(config), owner=os.getpid(), owner_born=_born(os.getpid()))
        self._note(note)
        try:
            process = subprocess.Popen(
                [str(program), 'auth', 'login', '--hostname', 'github.com', '--git-protocol', 'https', '--web',
                 '--skip-ssh-key', '--insecure-storage'],      # "insecure": into `config`, not into gh's place in the keychain
                env=_environment(config), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding='utf-8', errors='replace', **_flags())
        except OSError as error:
            self._remove(config)
            raise Failed('failed') from error
        self._note(dict(note, pid=process.pid, born=_born(process.pid)))
        atexit.register(self._end)
        output, seen, code = [], threading.Event(), []

        def read():
            with process.stdout:
                for line in process.stdout:
                    output.append(line)
                    found = CODE.search(line)
                    if found and not code:
                        code.append(found.group(0))
                    if code and SIGN_IN in line:
                        seen.set()
            seen.set()
        threading.Thread(target=read, daemon=True).start()
        with self._lock:
            self._process, self._config, self._output = process, config, output
        if not seen.wait(CODE_SECONDS) or not code:
            self.cancel()
            raise Failed('offline')
        return dict(user_code=code[0], verification_uri=SIGN_IN)

    def wait(self, seconds):
        """('waiting', None), ('signed_in', token), or how it ended: ('expired' | 'declined' | 'offline', None)."""
        with self._lock:
            process, config, output = self._process, self._config, self._output
        if process is None:
            return 'none', None
        try:
            code = process.wait(max(0, seconds))
        except subprocess.TimeoutExpired:
            return 'waiting', None
        token = self._ask(self.tool(), 'auth', 'token', '--hostname', 'github.com', config=config) if code == 0 else None
        self._end()
        if token and TOKEN.fullmatch(token):
            return 'signed_in', token
        said = ''.join(output).lower()
        if 'denied' in said:
            return 'declined', None
        return ('expired' if 'expired' in said or 'timed out' in said else 'offline'), None

    def _end(self):
        with self._lock:
            process, config = self._process, self._config
            self._process, self._config = None, None
        if process is not None and process.poll() is None:
            process.kill()
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                pass
        if config is not None:
            self._remove(config)
        atexit.unregister(self._end)

    cancel = _end

    def _note(self, value):
        part = self.folder / (NOTE + '.part')
        part.write_text(json.dumps(value), encoding='utf-8')
        os.replace(part, self.folder / NOTE)

    def _remove(self, config):
        """The folder, then the note: while the folder is there, so is the note, for the next start to try again."""
        shutil.rmtree(config, ignore_errors=True)
        if not os.path.lexists(config):
            (self.folder / NOTE).unlink(missing_ok=True)

    def clear(self):
        """Ends a sign-in that an earlier FreeVideo was closed in the middle of: its gh first, then its folder."""
        try:
            note = json.loads((self.folder / NOTE).read_text(encoding='utf-8'))
            config = Path(note['folder'])
        except (OSError, ValueError, KeyError, TypeError):
            return
        owner = note.get('owner')
        if owner == os.getpid() or note.get('owner_born') is not None and _born(owner) == note['owner_born']:
            return                                       # under way here, or in another FreeVideo that runs
        if not config.name.startswith(MARK) or config.is_symlink():
            return                                       # not a folder this module makes
        for process in _left_running(note):
            try:
                process.kill()
                process.wait(5)
            except Exception:   # noqa: BLE001 - gone already, or not ours to end: the folder below tells
                pass
        self._remove(config)
