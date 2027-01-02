"""transformers looks once through all its models, not at every start of a process.

While it is imported it opens the source of every model it has, twice, some three thousand files, only to list which names each of them
holds. That list depends on nothing but its version. It is written when the libraries are compiled (engine_bytecode) and read from then
on; a virus scanner that looks at each file that is opened has that much less to do. Without the list, or with one that is damaged or of
another version, transformers looks itself, as it always did."""
import hashlib
import marshal
import os
from pathlib import Path
import sys

MODULE, LOOKS = 'transformers.utils.import_utils', 'create_import_structure_from_path'
FORM = 1


def _models(path):
    """The folder of all models, where `path` means that one: itself or the file in it."""
    folder = Path(path)
    folder = folder.parent if folder.suffix == '.py' else folder
    return folder if (folder.name, folder.parent.name) == ('models', 'transformers') else None


def _place(folder):
    """Beside its compiled modules and named like one: a repair and the clean-up of old versions take it along (engine_bytecode.remove)."""
    return folder / 'freevideo_index.py'


def _of(folder):
    facts = (folder / '__init__.py').stat()
    return [FORM, str(sys.modules['transformers'].__version__), facts.st_size, facts.st_mtime_ns]


def _read(folder):
    from .source_bytecode import compiled
    try:
        data = compiled(_place(folder)).read_bytes()
        if hashlib.sha256(data[32:]).digest() != data[:32]:
            return None
        of, found = marshal.loads(data[32:])
        return found if of == _of(folder) else None
    except Exception:       # noqa: BLE001 - then it looks itself
        return None


def _taught(module):
    looks = getattr(module, LOOKS, None)
    if looks is None:
        return

    def known(path, *more, **named):
        folder = None if more or named else _models(path)
        found = None if folder is None else _read(folder)
        return looks(path, *more, **named) if found is None else found
    known.looks = looks
    setattr(module, LOOKS, known)


class _Finder:
    def find_spec(self, name, path=None, target=None):
        if name != MODULE:
            return None
        from importlib.machinery import PathFinder
        spec = PathFinder.find_spec(name, path)
        if spec is not None and spec.loader is not None:
            run = spec.loader.exec_module

            def exec_module(module):
                run(module)
                _taught(module)
            spec.loader.exec_module = exec_module
        return spec


def install():
    """For a process that may import transformers; costs nothing where it does not."""
    if not getattr(sys, 'frozen', False) and MODULE not in sys.modules and not any(type(one) is _Finder for one in sys.meta_path):
        sys.meta_path.insert(0, _Finder())


def write(root):
    """Look through the models once and keep what was found; only of a transformers inside `root`. Whether there is a list now."""
    import importlib
    import importlib.util
    from . import source_bytecode
    from .long_paths import io_path
    try:
        found, inside = importlib.util.find_spec('transformers'), str(io_path(root).resolve())
        folder = io_path(Path(found.origin).parent / 'models')
        if os.path.commonpath([inside, str(folder.resolve())]) != inside:
            return False            # not this installation's, and not imported to learn that
        looks = getattr(getattr(importlib.import_module(MODULE), LOOKS), 'looks', None)
        if looks is None:
            return False
        if _read(folder) is None:
            data = marshal.dumps([_of(folder), looks(folder)])
            source_bytecode.put(_place(folder), hashlib.sha256(data).digest() + data, kept=False)
        return _read(folder) is not None
    except Exception:       # noqa: BLE001 - no transformers here, another one than we know, or a folder that cannot be written: nothing is lost
        return False
