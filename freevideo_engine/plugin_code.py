"""The file with which a plugin takes part in making a video (a step cache: step_cache_plugin), as the engine's process gets it.

It is kept by what is in it, in a folder of its own: <data>/plugin-code/<sha256>/code.py. Its name, `plugin:<piece>@<version>:<sha256>`, is all
that a request, a level and a record hold of it, so that whatever tells two requests apart tells these apart too, and a video that is
being made goes on with the file it began with though the plugin is updated, turned off or taken away meanwhile.

A request names only the file of a plugin that is turned on (plugin_pieces.there). One that was withdrawn meanwhile is not run again either,
whoever asks for it (load)."""
import ast
import hashlib
import os
import re
import stat
import sys
import time
from pathlib import Path

VERSION = re.compile(r'[0-9A-Za-z.+_-]{1,32}')
NAME = re.compile(r'plugin:([A-Za-z0-9][A-Za-z0-9._-]{0,63}/[a-z0-9][a-z0-9._-]{0,63}/[a-z0-9][a-z0-9._-]{0,40})@(' + VERSION.pattern + r'):([0-9a-f]{64})')
LARGEST = 512 * 1024
ALLOWED = {'torch', *sys.stdlib_module_names}


class Bad(Exception):
    """The file cannot be used; the text says why, for its author."""


def is_name(value):
    return isinstance(value, str) and NAME.fullmatch(value) is not None


def about(name):
    """{id, plugin, version, sha256} of a name, or None when it is none."""
    found = NAME.fullmatch(name) if isinstance(name, str) else None
    return dict(id=found[1], plugin=found[1].rpartition('/')[0], version=found[2], sha256=found[3]) if found else None


def root():
    # Within plugin_host.of(): the installation the launcher reads. The process that makes the video has no need of that module.
    host = sys.modules.get(__package__ + '.plugin_host')
    home = host._home.get() if host else None
    if home is None:
        from .paths import data_root
        home = data_root()
    return Path(home) / 'plugin-code'


def check(source, wanted='StepCache'):
    """Raises Bad for a file that is not read: another package than PyTorch, an installer, no class of that name."""
    from .plugin_guard import scan_source
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError) as error:
        raise Bad('it cannot be read as Python: %s' % error) from None
    for node in ast.walk(tree):
        names = [one.name for one in node.names] if isinstance(node, ast.Import) else ['.' if node.level else node.module or ''] if isinstance(node, ast.ImportFrom) else []
        for name in names:
            if name.split('.')[0] not in ALLOWED:
                raise Bad('line %d imports %s: only PyTorch and what comes with Python are there, and the file stands alone' % (node.lineno, 'another file' if name == '.' else name))
    problems = scan_source(source, 'line')
    if problems:
        raise Bad(problems[0])
    if not any(isinstance(node, ast.ClassDef) and node.name == wanted for node in tree.body):
        raise Bad('it has no class %s' % wanted)


def keep(path, piece, version, wanted='StepCache'):
    """The name of a plugin's file, which is kept for the engine from now on."""
    from .long_paths import io_path
    with open(io_path(Path(path)), 'rb') as file:
        content = file.read(LARGEST + 1)
    if len(content) > LARGEST:
        raise Bad('it is larger than %d KB' % (LARGEST // 1024))
    try:
        check(content.decode('utf-8'), wanted)
    except UnicodeDecodeError:
        raise Bad('it is not written in UTF-8') from None
    sha = hashlib.sha256(content).hexdigest()
    name = 'plugin:%s@%s:%s' % (piece, version, sha)
    if not is_name(name):
        raise Bad('its name or version has signs that are not allowed: %s %s' % (piece, version))
    _write(root() / sha / 'code.py', content)
    return name


def _write(target, content):
    import tempfile
    from .long_paths import io_path
    folder = io_path(target.parent)
    try:
        if io_path(target).read_bytes() == content:
            return
    except OSError:
        pass
    folder.mkdir(parents=True, exist_ok=True)
    handle, made = tempfile.mkstemp(dir=folder, suffix='.part')
    try:
        with os.fdopen(handle, 'wb') as file:
            file.write(content)
        os.replace(made, io_path(target))
    except BaseException:
        Path(made).unlink(missing_ok=True)
        raise


def tidy(names, after=7 * 86400):
    """Takes away the kept files that none of `names` is of and that were not used for a week; the number of them. Only what keep() put
    there itself: a folder with anything else in it stays."""
    from .long_paths import io_path
    try:
        folders = os.listdir(io_path(root()))
    except OSError:
        return 0
    wanted, gone = {said['sha256'] for said in map(about, names) if said}, 0
    for name in folders:
        place = io_path(root() / name)
        if name in wanted or not re.fullmatch('[0-9a-f]{64}', name):
            continue
        try:
            if not stat.S_ISDIR(os.lstat(place).st_mode) or os.listdir(place) != ['code.py']:
                continue
            info = os.lstat(place / 'code.py')
            if not stat.S_ISREG(info.st_mode) or not 0 <= after <= time.time() - info.st_mtime:
                continue
            if info.st_size > LARGEST or hashlib.sha256((place / 'code.py').read_bytes()).hexdigest() != name:
                continue        # somebody wrote in it: it is theirs
            os.unlink(place / 'code.py')
            os.rmdir(place)
            gone += 1
        except OSError:
            continue
    return gone


def unnamed(value):
    """What a report holds, without the names of plugins: that one was used is said, not which. The value itself where it has none."""
    if isinstance(value, (str, bytes)):
        text = isinstance(value, str)
        if ('plugin:' if text else b'plugin:') not in value:
            return value
        return NAME.sub('plugin', value) if text else NAME.sub('plugin', value.decode('utf-8', 'surrogateescape')).encode('utf-8', 'surrogateescape')
    if isinstance(value, dict):
        made = {key: unnamed(item) for key, item in value.items()}
        return made if any(made[key] is not item for key, item in value.items()) else value
    if isinstance(value, (list, tuple)):
        made = [unnamed(item) for item in value]
        return type(value)(made) if any(one is not other for one, other in zip(made, value)) else value
    return value


def load(name, wanted='StepCache'):
    """The class of a kept file, run in this process for the first time or once more: nothing of one video is there for the next."""
    from types import ModuleType
    from . import plugin_guard
    from .long_paths import io_path
    from .plugin_stop import why
    said = about(name)
    if said is None:
        raise Bad('%r is no name of a plugin\'s file' % name)
    withdrawn = why(dict(id=said['plugin'], version=said['version']))
    if withdrawn:
        raise Bad('the plugin may not run here: %s' % withdrawn)
    path = root() / said['sha256'] / 'code.py'
    content = io_path(path).read_bytes()
    try:
        os.utime(io_path(path))         # in use (tidy)
    except OSError:
        pass
    if hashlib.sha256(content).hexdigest() != said['sha256']:
        raise Bad('the kept file is not the one it was')
    source = content.decode('utf-8')
    check(source, wanted)
    plugin_guard.watch(root())
    module = ModuleType('freevideo_plugin_' + said['sha256'][:12])
    module.__file__ = str(path)
    sys.modules[module.__name__] = module       # a dataclass looks for its own module
    exec(compile(source, str(path), 'exec'), module.__dict__)
    return getattr(module, wanted)
