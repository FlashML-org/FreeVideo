"""Every plugin the AI makes is a git repository on this computer (internal).

The person never sees git:
- made: ensure_repository() turns the plugin folder into a repository with its first version;
- "make changes" (继续修改 / 接着改): save_version() records the folder as a new version;
- "restore the previous version": restore_previous() goes one version back, and again one further each time;
- publishing: public_snapshot() records the cleaned files (plugin_privacy) as a commit on a separate branch `public`,
  whose parent is the previous published snapshot. Only `public` is ever pushed, so nothing of the private history (the
  AI's intermediate versions, anything the privacy scan removed) leaves this computer.

Git comes from FREEVIDEO_GIT, else the one the installer named in machine.json (it may have brought its own), else PATH.
Commits are made as "FreeVideo" with a no-reply address; the publisher's name goes into the LICENSE and the registry, not into local commits.
"""
from __future__ import annotations

import fnmatch
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path


from . import log_tail
PRIVATE, PUBLIC = 'main', 'public'
RESTORES = 'FreeVideo-Restores:'
ASKED = 'FreeVideo-Asked:'      # the person's message a version was made for: all that were made for one count as one
IDENTITY = ('-c', 'user.name=FreeVideo', '-c', 'user.email=plugins@freevideo.invalid', '-c', 'commit.gpgsign=false',
            '-c', 'core.autocrlf=false', '-c', 'core.hooksPath=' + os.devnull, '-c', 'init.defaultBranch=' + PRIVATE,
            '-c', 'core.fsmonitor=false', '-c', 'core.longpaths=true')     # the last: Windows refuses a path over 260 characters without it
# Where the repositories live: never inside the plugin folder. A .git there (made by the AI, copied in, or arriving in
# a download) could hold a config, a commondir or an alternates file that makes git run commands; git is always
# started with --git-dir in FreeVideo's own store and --work-tree on the plugin folder, so nothing in the folder can
# act as a repository. The store's configs are FreeVideo's own; anything beyond these keys means
# they were changed from outside, and git does not run.
SAFE_CONFIG = {'core.repositoryformatversion', 'core.filemode', 'core.bare', 'core.logallrefupdates',
               'core.ignorecase', 'core.precomposeunicode', 'core.symlinks'}
NEVER_IN_STORE = ('commondir', 'config.worktree', 'objects/info/alternates', 'objects/info/http-alternates', 'hooks')
_store = None
IGNORED = ('.deps/', '.deps-*/', '__pycache__/', '*.pyc', '*.log', '.DS_Store', 'Thumbs.db', '.env', 'outputs/', 'cache/', '*.tmp')
LEADS = (b'120000', b'160000')      # the kinds of entry that hold no file: a link, and a repository inside
EMPTY = b'e69de29bb2d1d6434b8b29ae775ad8c2e48c5391'      # the file with nothing in it, which git always knows
# What a version holds: not the packages installed for it (plugin_host). Written as a pattern: where the folder's own ignore file
# names .deps too, git takes the plain name for one asked for by name, and adds nothing at all.
OWN = ('.', ':(exclude).dep[s]', ':(exclude).dep[s]/*', ':(exclude).deps-*')


_fetching = threading.Lock()


class GitMissing(RuntimeError):
    pass


class UnsafeRepository(RuntimeError):
    pass


def _installed():
    """The git machine.json names, or None when it names none or that file is gone. The engine's own environment does not name the one
    the installer brought along, and a computer without another git has it nowhere on PATH."""
    from .paths import data_root
    try:
        found = json.loads((data_root() / 'machine.json').read_text(encoding='utf-8')).get('git')
        if isinstance(found, str) and found and Path(found).is_file():
            return found
    except (OSError, ValueError, AttributeError):
        pass
    own = _own()[1] if sys.platform == 'win32' else None
    return str(own) if own is not None and own.is_file() else None


def _own():
    """(what the installer knows of the small Git for Windows, where its program is in this installation)."""
    from .paths import data_root
    spec = json.loads(Path(__file__).with_name('bootstrap_versions.json').read_text(encoding='utf-8'))['windows']['git']
    return spec, data_root() / 'tools' / ('git-' + spec['version']) / spec['executable']


def fetch():
    """The small Git for Windows, brought when it is first needed: an installation there no longer needs one and brings none, as
    those of Linux and the Mac do. The same file as the installer's, checked the same way, at the same place. True when it is here."""
    if sys.platform != 'win32':
        return False
    from . import plugin_host
    from .plugin_github_login import _download
    with _fetching:
        spec, program = _own()
        if program.is_file():
            return True
        folder = program.parents[len(Path(spec['executable']).parts) - 1]
        folder.parent.mkdir(parents=True, exist_ok=True)
        for left in folder.parent.glob('.git-*'):      # of a download that was cut off
            if time.time() - left.stat().st_mtime > 86400:
                shutil.rmtree(left, ignore_errors=True)
        with tempfile.TemporaryDirectory(prefix='.git-', dir=folder.parent, ignore_cleanup_errors=True) as work:
            archive, whole = Path(work) / 'git.zip', Path(work) / 'git'
            _download(spec['url'], archive, spec['sha256'], spec['bytes'])
            with zipfile.ZipFile(archive) as pack:
                pack.extractall(whole)
            if not (whole / spec['executable']).is_file():
                return False
            if program.is_file():      # another process brought it meanwhile
                return True
            shutil.rmtree(folder, ignore_errors=True)      # one that was left half there
            plugin_host._rename(whole, folder)
        return program.is_file()


def fetch_quietly():
    """fetch() for a thread of its own: False when it could not be brought, or is being brought already."""
    try:
        return not _fetching.locked() and fetch()
    except Exception as error:   # noqa: BLE001 - asked for again when it is needed
        logging.getLogger(__name__).warning('Git could not be brought (%s).', type(error).__name__)
        return False


def _behind(found):
    """found, but on a Mac the git behind /usr/bin/git: that file is only Apple's launcher, and where the developer tools are missing
    starting it opens an installation dialog."""
    if not found or sys.platform != 'darwin' or os.path.realpath(found) != '/usr/bin/git':
        return found
    from .macos_bootstrap import developer_git
    return developer_git()


def git_executable(environ=None):
    """Asked before every git command, so it only looks at files and starts nothing."""
    environ = os.environ if environ is None else environ
    found = environ.get('FREEVIDEO_GIT') or _behind(_installed()) or next(filter(None, (
        _behind(shutil.which('git', path=place)) for place in (environ.get('PATH') or os.defpath).split(os.pathsep) if place)), None)
    if not found:
        raise GitMissing('git is not available')
    return found


def own_emails():
    """The e-mail addresses this person's own git signs with, so that none goes public inside a file."""
    try:
        found = subprocess.run([git_executable(), 'config', '--global', '--get-all', 'user.email'], capture_output=True, text=True, timeout=10, cwd=os.path.expanduser('~')).stdout
    except (OSError, GitMissing, subprocess.SubprocessError):
        return ()
    return tuple(sorted({line.strip() for line in found.splitlines() if '@' in line and not line.strip().lower().endswith(('noreply.github.com', '.invalid'))}))


def use_store(path):
    """Where repositories are kept (the Publisher sets <plugins>/.publishing/repos)."""
    global _store
    _store = Path(path)


def store():
    if _store is None:
        raise RuntimeError('no repository store set')
    return _store


def git_dir(folder):
    return store() / (Path(folder).name + '.git')


def _empty_config():
    path = store() / 'empty.gitconfig'
    if not path.is_file() or path.stat().st_size:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'')
    return str(path)


def _env(config=None):
    """No system or personal git configuration either (their hooks, aliases, helpers do not apply here). config: an empty one, when not the store's."""
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_TERMINAL_PROMPT='0', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=config or _empty_config(), LC_ALL='C')
    return env


def store_problem(folder):
    """None when the folder's repository in the store is absent or as FreeVideo made it; else why not."""
    where = git_dir(folder)
    if not os.path.lexists(where):
        return None
    if where.is_symlink() or not where.is_dir():
        return 'the repository is not a plain folder'
    for name in NEVER_IN_STORE:
        found = where / name
        if os.path.lexists(found) and not (name == 'hooks' and found.is_dir() and not any(found.iterdir())):
            return name
    config = where / 'config'
    if not config.exists():
        return None
    if config.is_symlink():
        return 'config is a link'
    listed = subprocess.run([git_executable(), 'config', '--file', str(config), '--no-includes', '--list', '-z',
                             '--name-only'], capture_output=True, env=_env(), timeout=60)
    if listed.returncode != 0:
        return 'config cannot be read'
    for key in listed.stdout.decode('utf-8', 'replace').split('\0'):
        if key and key.lower() not in SAFE_CONFIG:
            return key
    return None


def set_aside(folder):
    """Move a .git out of the plugin folder (beside it, hidden), so it is neither used nor published."""
    folder = Path(folder)
    stamp, n = int(time.time()), 0
    target = folder.parent / ('.%s.git-set-aside-%d' % (folder.name, stamp))
    while os.path.lexists(target):
        n += 1
        target = folder.parent / ('.%s.git-set-aside-%d-%d' % (folder.name, stamp, n))
    os.replace(folder / '.git', target)
    return target


def git(folder, *args, input=None, env=None, check=True, where=None, _made=False):
    """Run git on folder with its repository in the store (or at `where`); stdout as text (bytes when input is bytes)."""
    problem = None if _made or where else store_problem(folder)
    if problem:
        raise UnsafeRepository(problem)
    binary = isinstance(input, bytes)
    try:
        result = subprocess.run([git_executable(), '--git-dir=' + str(where or git_dir(folder)), '--work-tree=' + str(folder),
                                 *IDENTITY, *args], cwd=folder, input=input, capture_output=True,
                                text=not binary, env=env or _env(), timeout=300)
    except subprocess.TimeoutExpired:
        raise RuntimeError('git %s failed: timed out' % args[0]) from None
    if check and result.returncode != 0:
        error = result.stderr.decode('utf-8', 'replace') if binary else result.stderr
        raise RuntimeError('git %s failed: %s' % (args[0], log_tail.tail(error.strip(), 500)))
    return result.stdout


def is_repository(folder):
    return (git_dir(folder) / 'HEAD').is_file()


def init(folder):
    """An empty repository for folder in the store (no hooks, no work tree written into its config)."""
    git_dir(folder).parent.mkdir(parents=True, exist_ok=True)
    git(folder, 'init', '-q', '--template=', '-b', PRIVATE)
    git(folder, 'config', '--unset', 'core.worktree', check=False, _made=True)


def ensure_repository(folder, message='First version'):
    """Make the plugin folder a repository with its first version; nothing happens when it is one already."""
    folder = Path(folder)
    if os.path.lexists(folder / '.git'):
        set_aside(folder)
    # The ignore file is put back first: installing a new copy of the plugin replaces the folder without it, and a
    # repository that already exists must not then start keeping .env folders, .pyc files and the like.
    exists = is_repository(folder)      # (raises first when there is no store to keep versions in: nothing is written then)
    ignore = folder / '.gitignore'
    if not ignore.exists():
        ignore.write_text('\n'.join(IGNORED) + '\n', encoding='utf-8')
    if exists:
        return head(folder)
    init(folder)
    return save_version(folder, message) or head(folder)


def head(folder, branch=PRIVATE):
    out = git(folder, 'rev-parse', '--verify', '-q', branch + '^{commit}', check=False).strip()
    return out or None


def _open(folder, **at):
    """Make git take the folder's files as they are now. A library copied in with its own .git git would keep as one line naming its commit,
    without its files, and would go into it and do what its config says: an entry inside it (of no file, gone with the next add) makes it
    a folder like any other, and its .git stays where it is and is never kept. Lines of that kind, and links, of an earlier version are looked at anew."""
    folder = Path(folder)
    entries = [row.split(b'\t', 1) for row in git(folder, 'ls-files', '-s', '-z', input=b'', **at).split(b'\0') if row]
    anew = [name for kind, name in entries if kind.split()[0] in LEADS]
    if anew:
        git(folder, 'update-index', '--force-remove', '-z', '--stdin', input=b'\0'.join(anew) + b'\0', **at)
    inside = []
    for base, folders, names in os.walk(folder):
        here = Path(base).relative_to(folder)
        if here.parts and any(name.lower() == '.git' for name in (*folders, *names)):
            inside.append(b'100644 %s\t%s\0' % (EMPTY, os.fsencode((here / '.freevideo-look').as_posix())))
        folders[:] = [name for name in folders if name.lower() != '.git' and (here.parts or name != '.deps' and not name.startswith('.deps-'))]
    if inside:
        git(folder, 'update-index', '--add', '-z', '--index-info', input=b''.join(inside), **at)


def _add(folder):
    _open(folder)
    git(folder, 'add', '-A', '--', *OWN)


def _changed(folder):
    return bool(git(folder, 'diff-index', '--cached', '--name-only', PRIVATE, '--'))     # what was added just now


def save_version(folder, message):
    """Record the folder as a new version; None when nothing changed."""
    _add(folder)
    if head(folder) and not _changed(folder):
        return None
    git(folder, 'commit', '-q', '--allow-empty-message', '-m', message or 'Changes')
    return head(folder)


def amend(folder):
    """Put the folder as it is into its newest version instead of a new one: for what FreeVideo changed, not the person."""
    _add(folder)
    if not head(folder) or not _changed(folder):
        return
    saved = git(folder, 'log', '-1', '--format=%cI', PRIVATE, '--').strip()     # it was saved when it was, not now
    git(folder, 'commit', '-q', '--amend', '--no-edit', '--allow-empty-message', env=dict(_env(), GIT_COMMITTER_DATE=saved))


def versions(folder):
    """[(sha, message)] of the private history, newest first. What an assistant saved on the way, for the same message of the
    person's, is not among them: of those the last counts. Every one stays in the repository."""
    out, rows, after = git(folder, 'log', '--format=%x1e%H%x00%s%x00%b', PRIVATE, '--', check=False), [], None
    for row in out.split('\x1e')[1:]:
        sha, message, body = row.split('\0', 2)
        asked = next((line for line in body.splitlines() if line.startswith(ASKED)), None)
        if asked is None or asked != after:
            rows.append((sha, message))
        after = asked
    return rows


def _restored_from(folder, sha):
    body = git(folder, 'log', '-1', '--format=%B', sha)
    for line in body.splitlines():
        if line.startswith(RESTORES):
            return line[len(RESTORES):].strip()
    return None


def restore_previous(folder):
    """Go one version back: the folder gets the files of the version before the one it has now, as a new version, so
    nothing is lost and a second restore goes one further back. Returns the restored version, or None when there is
    no earlier one. Unsaved changes are saved first."""
    save_version(folder, 'Changes before restoring')
    current = head(folder)
    shown = _restored_from(folder, current) or current
    parent = git(folder, 'rev-parse', '--verify', '-q', shown + '^', check=False).strip()
    if not parent:
        return None
    keep_id(folder, parent)
    git(folder, 'commit', '-q', '--allow-empty', '-m', 'Restore the previous version\n\n%s %s' % (RESTORES, parent))
    return parent


def keep_id(folder, version):
    """Put the files of `version` in the folder, but with the plugin's present id: an older version may carry the
    id the plugin had before it moved under an account, and the folder is named after the present one."""
    path = Path(folder) / 'plugin.json'
    try:
        present = json.loads(path.read_text(encoding='utf-8')).get('id')
    except (OSError, ValueError, AttributeError):
        present = None
    git(folder, 'read-tree', '-u', '--reset', version)
    if isinstance(present, str) and present:
        try:
            manifest = json.loads(path.read_text(encoding='utf-8'))
            if manifest.get('id') != present:
                manifest['id'] = present
                path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
                git(folder, 'add', 'plugin.json')
        except (OSError, ValueError, AttributeError):
            pass


def public_snapshot(folder, files, message):
    """Commit files ({relative path: bytes}, already cleaned) on branch `public`, after the last published snapshot.
    Builds the tree in a separate index, so the folder and the private history are untouched. Returns the commit."""
    folder = Path(folder)
    index = git_dir(folder) / 'freevideo-public-index'
    env = dict(_env(), GIT_INDEX_FILE=str(index))
    try:
        git(folder, 'read-tree', '--empty', env=env)
        for path in sorted(files):
            relative = Path(path)
            if relative.is_absolute() or '..' in relative.parts or relative.parts[:1] == ('.git',):
                raise ValueError('not a file inside the plugin: %s' % path)
            blob = git(folder, 'hash-object', '-w', '--stdin', input=files[path], env=env).decode('ascii').strip()
            mode = '100755' if path.endswith(('.sh', '.command')) else '100644'
            git(folder, 'update-index', '--add', '--cacheinfo', '%s,%s,%s' % (mode, blob, relative.as_posix()), env=env)
        tree = git(folder, 'write-tree', env=env).strip()
    finally:
        if index.exists():
            index.unlink()
    previous = head(folder, PUBLIC)
    if previous and git(folder, 'rev-parse', previous + '^{tree}').strip() == tree:
        return previous  # nothing new to publish
    parents = ['-p', previous] if previous else []
    commit = git(folder, 'commit-tree', tree, *parents, '-m', message).strip()
    git(folder, 'update-ref', 'refs/heads/' + PUBLIC, commit, *([previous] if previous else []))
    return commit


def tracked_files(folder, ref=PRIVATE):
    """{relative path: bytes} of a version: what publishing starts from (never files git ignores)."""
    names = os.fsdecode(git(folder, 'ls-tree', '-r', '-z', '--name-only', ref, input=b'')).split('\0')
    return {name: git(folder, 'show', '%s:%s' % (ref, name), input=b'') for name in names if name}


def links(folder, ref=PRIVATE):
    """The paths of a version that are links: git keeps where one leads, not the file there, and that is what tracked_files gives."""
    rows = [row.split(b'\t', 1) for row in git(folder, 'ls-tree', '-r', '-z', ref, input=b'').split(b'\0') if row]
    return [os.fsdecode(name) for kind, name in rows if kind.split()[0] in LEADS]


def coming(folder):
    """The names of the files publishing would start from: what save_version would add now, and tracked_files then give. No version
    is made for it, and nothing is written in the folder."""
    folder = Path(folder)
    # A folder without an ignore file gets one with these lines before its first version (ensure_repository).
    ignored = () if (folder / '.gitignore').exists() else ['--exclude=' + line for line in IGNORED]
    look = ('ls-files', '-z', '--cached', '--others', '--exclude-standard', *ignored, '--', *OWN)
    try:
        with tempfile.TemporaryDirectory() as directory:       # what is asked is written in an index of its own
            if _store is not None and is_repository(folder):
                at, now = dict(env=dict(_env(), GIT_INDEX_FILE=str(Path(directory, 'index')))), git_dir(folder) / 'index'
                if now.is_file():
                    shutil.copyfile(now, Path(directory, 'index'))
            else:       # an empty repository, for this one question
                config = Path(directory, 'empty.gitconfig')
                config.write_bytes(b'')
                at = dict(where=Path(directory, 'look.git'), env=_env(str(config)))
                git(folder, 'init', '-q', '--template=', **at)
            _open(folder, **at)
            out = git(folder, *look, input=b'', **at)
    except GitMissing:        # a check started where git is not found still looks at the files, without the author's own .gitignore
        left, names = [line.rstrip('/') for line in (*IGNORED, '.git')], []
        for base, folders, found in os.walk(folder):
            folders[:] = [name for name in folders if not any(fnmatch.fnmatch(name, line) for line in left)]
            names += [Path(base, name).relative_to(folder).as_posix() for name in found if not any(fnmatch.fnmatch(name, line) for line in left)]
        return sorted(names)
    return sorted({name for name in os.fsdecode(out).split('\0') if name and os.path.lexists(folder / name)})


def archive(folder, ref, destination):
    """A zip of a published snapshot (git archive), its sha256 and size."""
    import hashlib
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    data = git(folder, 'archive', '--format=zip', ref, input=b'')
    destination.write_bytes(data)
    return hashlib.sha256(data).hexdigest(), len(data)
