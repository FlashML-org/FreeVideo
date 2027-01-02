"""Compile the libraries of an installation once, so that every process reads them instead of compiling them again.

Packages are installed without bytecode, Python's own library comes without it as well, and every process is started with -B:
it reads compiled modules and never writes any. So each one compiled all the library modules it loads. An installation compiles
them while it downloads the models. What is missing after that, or after a package was replaced, is compiled once nothing is
being made, by a child process at the lowest priority.

Python's usual check is used for them, the size and time of the source: a check by content (source_bytecode) opens every
source file at each start, and opening files is the slow part where a virus scanner reads each one. Only __pycache__ folders
inside the installation's own folders of packages are written or emptied. FreeVideo's own modules are source_bytecode's.
"""
import importlib.util
import json
import marshal
import os
from pathlib import Path
import shutil
import sys
import time

from . import library_index, processes, source_bytecode
from .long_paths import io_path, plain
from .runtime_alias import is_junction

LIST = 'compiled-modules.json'
FOLDERS = ('envs', 'vendor', 'python')      # the environments, the model's code, and the Python they are made from
UNUSED = {'test', 'tests', 'idlelib', 'turtledemo', 'node_modules', '.git', '__pycache__'}       # no process loads these
TRIES = 3                   # for one state of the environment: a folder that cannot be written is not tried at every start
SETTLED_SECONDS = 300       # by then every system has written to the drive what it was given
FREE_BYTES = 2 * 2**30      # all of it is some 220 MB; a nearly full disk is left alone


def _inside(root):
    """(folder, folders in it, files in it) of all that is the installation's own: a link leads to what is not."""
    for name in FOLDERS:
        start = io_path(root) / name
        if start.is_symlink() or is_junction(start):
            continue
        for folder, folders, files in os.walk(start):
            folders[:] = sorted(one for one in folders if not is_junction(os.path.join(folder, one)) and not os.path.islink(os.path.join(folder, one)))
            yield Path(folder), folders, files


def modules(root):
    """Every library file that Python could keep compiled."""
    for folder, folders, files in _inside(root):
        folders[:] = [name for name in folders if name.lower() not in UNUSED]
        yield from (folder / name for name in sorted(files) if name.endswith('.py'))


def read(root):
    try:
        value = json.loads((io_path(root) / LIST).read_text(encoding='utf-8'))
        if isinstance(value, dict) and value.get('python') == sys.implementation.cache_tag:
            return value
    except (OSError, ValueError):
        pass
    return dict(python=sys.implementation.cache_tag)


def write(root, value):
    from .monitoring import save
    save(io_path(root) / LIST, value)


def state(root):
    """What the compiled files depend on: the packages, whose records change when one comes, goes or changes, and the model's code."""
    marks, root = [str(sys.version_info[:3])], io_path(root)
    for pattern in ('envs/*/lib/python*/site-packages/*.dist-info', 'envs/*/Lib/site-packages/*.dist-info', 'vendor/*', 'python/*'):
        try:
            # Compiled files written inside or beside these do not change their times.
            marks += sorted({'%s:%d' % (path.relative_to(root).as_posix().lower(), path.stat().st_mtime_ns if path.suffix == '.dist-info' else 0)
                             for path in root.glob(pattern)})
        except OSError:
            marks.append('unread')
    import hashlib
    return hashlib.sha256('\n'.join(marks).encode()).hexdigest()


def cut_short(value):
    """Whether the computer stopped while these files were written or soon after it. Each of them waiting for the drive took most of
    the time of it all, so the system writes them when it likes to: the end of any may be lost then, and nothing would show it."""
    written = value.get('written')
    if not isinstance(written, (int, float)):
        return False
    try:
        import psutil
        started = psutil.boot_time()
    except Exception:       # noqa: BLE001 - not known: taken as they are, a repair deletes them
        return False
    return started > written - 60 and (bool(value.get('running')) or started < written + SETTLED_SECONDS)


def mend(root):
    """Before anything loads the libraries: where the computer stopped while they were written, none of the compiled files is trusted."""
    if cut_short(read(root)):
        remove(root)


def owed(root):
    value, now = read(root), state(root)
    return value.get('done') != now and not (value.get('tried') == now and value.get('tries', 0) >= TRIES)


def current(path):
    """Whether Python would take the compiled file as it is, by the rule it uses itself (PEP 552)."""
    found = source_bytecode.compiled(path)
    try:
        with found.open('rb') as stream:
            head = stream.read(16)
        facts = path.stat()
    except OSError:
        return False
    if len(head) < 16 or head[:4] != importlib.util.MAGIC_NUMBER:
        return False
    flags = int.from_bytes(head[4:8], 'little')
    if flags & 1:
        return bool(flags & 2) is False or head[8:16] == importlib.util.source_hash(path.read_bytes())
    return head[8:16] == header(facts)[8:16]


def header(facts):
    return (importlib.util.MAGIC_NUMBER + bytes(4) + (int(facts.st_mtime) & 0xFFFFFFFF).to_bytes(4, 'little')
            + (facts.st_size & 0xFFFFFFFF).to_bytes(4, 'little'))


def compile_file(path):
    """The source is looked at before and after it is read: one replaced meanwhile keeps no compiled file of the old."""
    before = path.stat()
    code = compile(path.read_bytes(), str(plain(path)), 'exec', dont_inherit=True)
    source_bytecode.put(path, header(before) + marshal.dumps(code), kept=False)
    after = path.stat()
    if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
        source_bytecode.compiled(path).unlink(missing_ok=True)


def compile_when_quiet(root, python, busy, *, environment, cwd, delay=source_bytecode.DELAY):
    """As source_bytecode's, for the libraries; `environment()` is the engine's, asked for when it is needed."""
    mend(root)
    if not owed(root):
        return False
    return source_bytecode.run_when_quiet(lambda: processes.popen(
        [str(python), '-B', '-m', __name__, str(root)], env=environment(), cwd=cwd, **source_bytecode.SILENT), busy, delay=delay)


def main(root, processes_=1):
    from .precompile import lower_priority
    lower_priority()
    root = io_path(root)
    if shutil.disk_usage(root).free < FREE_BYTES:
        return 0
    value, began, now = read(root), time.monotonic(), state(root)
    if cut_short(value):
        remove(root)
        value = read(root)
    write(root, dict({name: row for name, row in value.items() if name != 'done'}, written=time.time(), running=True))
    count = max(1, int(processes_))
    others = []
    if count > 1:
        from concurrent.futures import ProcessPoolExecutor
        files = [str(path) for path in modules(root)]
        with ProcessPoolExecutor(count, initializer=lower_priority) as pool:
            others = list(pool.map(compile_all, [files[share::count] for share in range(count)]))
    else:
        others = [compile_all(modules(root))]
    made, size, failed = (sum(column) for column in zip(*others))
    library_index.write(root)
    write(root, dict(python=value['python'], written=time.time(), tried=now, tries=value.get('tries', 0) + 1 if value.get('tried') == now else 1, made=made, bytes=size,
                     seconds=round(time.monotonic() - began, 1), **({} if failed else {'done': now})))
    return int(failed > 0)


def compile_all(files):
    """(how many were compiled, their bytes, how many could not be written). A file that is no Python of this version, as some
    packages carry, is none of them: nothing can load it."""
    made, size, failed = [], 0, 0
    for path in map(Path, files):
        try:
            if not current(path):
                compile_file(path)
                made.append(source_bytecode.compiled(path))
                size += made[-1].stat().st_size
        except (ValueError, SyntaxError, RecursionError):
            continue
        except FileNotFoundError:
            continue        # replaced or removed meanwhile: then the state is another one
        except OSError:
            failed += 1
            if failed == source_bytecode.FAILURES:
                break
    return len(made), size, failed


def remove(root):
    """Delete the compiled files, for a repair: one may be damaged. Python compiles those modules again."""
    removed = 0
    for folder, _, files in _inside(root):
        if folder.name != '__pycache__':
            continue
        for name in files:
            if name.endswith('.pyc'):
                try:
                    (folder / name).unlink()
                    removed += 1
                except OSError:
                    pass
    try:
        (io_path(root) / LIST).unlink(missing_ok=True)
    except OSError:
        pass
    return removed


if __name__ == '__main__':
    raise SystemExit(main(*sys.argv[1:3]))
