"""The launcher's own modules after a small update, compiled once instead of at every opening.

A small update leaves FreeVideo.exe as it is and puts the new source beside it, and freevideo_source_bootstrap checks every file
of that source against the signed list before this package is imported. No other file may lie in that folder, so Python
compiled each module again at every opening. Here what was compiled is kept in one file in a folder beside it, for this source
and this Python alone: its name holds the identity of the signed list, and the folder was just checked against that list.

The file is read whole, and its own hash is compared first. One that is missing, damaged or of another Python changes nothing:
the modules are compiled as before, and the file is written again once the window is open and calm."""
import hashlib
import importlib.machinery
import importlib.util
import logging
import marshal
import os
from pathlib import Path
import re
import sys
import threading
import time
import uuid

BEGAN = time.time()         # the first line of FreeVideo's own code; the executable, Python and the check of the source come before it (launcher_opens)
PACKAGE = 'freevideo_engine.'
FOLDER, KEPT = 'source-compiled', 3        # one for the version that runs, the one before it and the one that comes
CALM = 10., 120.        # seconds after the window: what it took to open, and what was opened in it after that
LARGEST = 64 * 2**20
NAME = re.compile(r'\d+\.\d+\.\d+-[0-9a-f]{16}\.bin')

_ready, _made, _writing = {}, {}, threading.Lock()
_tree = None


def place(tree):
    """The file for a source folder, <home>/source-overlay/<version>-<identity>."""
    tree = Path(tree)
    return tree.parent.parent / FOLDER / (tree.name + '.bin')


def _read(tree):
    path = place(tree)
    try:
        if path.is_symlink() or path.parent.is_symlink() or path.stat().st_size > LARGEST:
            return {}
        data = path.read_bytes()
        mark, said, body = data[:4], data[4:36], memoryview(data)[36:]
        if mark != importlib.util.MAGIC_NUMBER or hashlib.sha256(body).digest() != said:
            return {}
        folder, modules = marshal.loads(body)
        return modules if folder == str(tree) else {}        # a launcher folder that was moved: its errors would name the old one
    except (OSError, ValueError, EOFError, TypeError):
        return {}


def _write(tree, modules):
    path = place(tree)
    path.parent.mkdir(exist_ok=True)
    body = marshal.dumps((str(tree), modules))
    stage = path.with_name('.%s' % uuid.uuid4().hex)
    try:
        with stage.open('xb') as stream:
            stream.write(importlib.util.MAGIC_NUMBER + hashlib.sha256(body).digest() + body)
        os.replace(stage, path)
    finally:
        stage.unlink(missing_ok=True)
    found = sorted((other for other in path.parent.iterdir() if NAME.fullmatch(other.name) and other != path),
                   key=lambda other: other.stat().st_mtime, reverse=True)
    for other in found[KEPT - 1:]:
        other.unlink()


class Loader(importlib.machinery.SourceFileLoader):
    def get_code(self, fullname):
        code = _ready.pop(fullname, None)
        if code is None:
            code = _made[fullname] = super().get_code(fullname)
        return code


class Finder:
    @staticmethod
    def find_spec(fullname, path=None, target=None):
        if not fullname.startswith(PACKAGE):
            return None
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec is None or type(spec.loader) is not importlib.machinery.SourceFileLoader or _tree not in Path(spec.origin).parents:
            return None         # the finder after this one decides, as it did
        spec.loader = Loader(fullname, spec.origin)
        return spec


def install():
    """Called as the first thing of the package, where the source of a small update runs."""
    global _tree
    active = getattr(sys.modules.get('freevideo_source_bootstrap'), 'ACTIVE', None)
    if _tree is not None or not active or Path(__file__).parent.parent != Path(active['source']):
        return False
    _tree = Path(active['source'])
    _ready.update(_read(_tree))
    sys.meta_path.insert(0, Finder)
    return True


def save():
    """Keep what this process had to compile. Whether anything was written; nothing is raised."""
    with _writing:
        made = dict(_made)
        if _tree is None or not made:
            return False
        try:
            _write(_tree, {**_read(_tree), **made})
        except (OSError, ValueError) as error:
            logging.getLogger(__name__).info('Compiled modules not kept (%s)', type(error).__name__)
            return False
        for name in made:
            _made.pop(name, None)
        return True


def later():
    """Beside the open window."""
    if _tree is None:
        return
    for seconds in CALM:
        timer = threading.Timer(seconds, save)
        timer.daemon = True          # it holds no FreeVideo open that is being closed
        timer.start()


def ahead(tree):
    """An update was made ready: compile for it what this launcher has loaded, so that already its first opening reads it.
    What only the new version has is compiled there. Nothing is raised."""
    tree = Path(tree)
    try:
        if place(tree).exists():
            return False
        modules = {}
        for name in sorted(name for name in list(sys.modules) if name.startswith(PACKAGE)):
            path = tree.joinpath(*name.split('.'))
            path = path / '__init__.py' if path.is_dir() else path.with_name(path.name + '.py')
            if path.is_file():
                modules[name] = compile(path.read_bytes(), str(path), 'exec', dont_inherit=True)
        _write(tree, modules)
        return True
    except (OSError, ValueError, SyntaxError) as error:
        logging.getLogger(__name__).info('The update is compiled when it opens (%s)', type(error).__name__)
        return False
