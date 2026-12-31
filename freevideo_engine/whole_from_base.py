"""The installation's own whole weights made from those of a model beside it, where that one was here first.

A model beside brings MiniMax H3 whole (20 GB). The installation's own weights are H3 with an acceleration trained into it, nearly
the same bytes: a small file for each weight file says what is different, 3.4 GB in place of 24. Each whole file is made on this
computer from both and is used only when it is, byte for byte, the published one; one that cannot be made is downloaded as it always was.
What there is to do is reading and writing: the arithmetic is half a second for each file.

`instead` says which files setup fetches in that way, `make` is what setup calls once the small ones are here, and `whole` makes one
file; it needs torch, so `make` runs it in the engine's Python (`python -m freevideo_engine.whole_from_base`, one JSON row a line).
"""
from contextlib import suppress
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import threading
import time

from .long_paths import io_path
from .system import windows

FORMAT, HEAD, CHANGE = 'freevideo-int8-own-1', 'head/', 'change/'
FOLDER = 'made-from-h3'                 # in the folder of the installation's own weights, until they are made
WAY_SECONDS = .5
HELD_SECONDS = 30.                      # how long a finished file waits, after all others, for the program that has it open
ROOM = 16 << 30                         # what stays free besides both; with less there is no place for the small ones too


@lru_cache(1)
def catalog():
    return json.loads(Path(__file__).with_name('whole_from_base.json').read_text(encoding='utf-8'))


def _inside(prepared):
    """How the names of the weight files begin in the list of what setup fetches; None where they lie in another folder: nothing is made there."""
    try:
        return Path(prepared['cache']).relative_to(prepared['directory']).as_posix() + '/'
    except ValueError:
        return None


def instead(root, prepared, rows, *, only=None, but=(), spec=None, small=None):
    """[(row of a whole weight file that is not here, row of the small one that is fetched for it, the file it is made from)] of `rows`. Nothing
    without an engine, which does it. `only`: no others than these (`file`), those the person was told of, for which the room was looked
    at then. `but`: keys of rows that are found elsewhere on this computer (local_models.key)."""
    from . import beside_install, disk_space, one_base
    from .bootstrap import existing_parent
    from .engine_helper import engine_python
    from .local_models import key
    if not prepared or not prepared.get('cache') or only is not None and not only or engine_python() is None:
        return []
    root, spec, small = Path(root), spec or beside_install.catalog(), small or catalog()
    model, inside = spec['models'].get(small['model']), _inside(prepared)
    if model is None or inside is None or not spec.get('repo') or not spec.get('revision'):
        return []
    try:
        if beside_install.away(root, spec, small['model'], 'base'):
            return []
        cache = beside_install.place(root, spec, small['model'], 'base') / model['cache']
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []                       # it cannot be said now
    pieces, found = {row['file']: row for row in small['files']}, []
    made_of = {row['file'][len(model['cache']) + 1:]: row['bytes'] for row in model['packages']['base']['files']}
    published = next((about['upgrade']['from'] for about in model['packages'].values() if about.get('upgrade')), {})
    for row in rows:
        file = row['file'][len(inside):] if row.get('prepared') and row['file'].startswith(inside) else None
        if file not in pieces or published.get(file) != row['sha256'] or only is not None and row['file'] not in only or key(row) in but:
            continue
        target = Path(prepared['directory']) / row['file']
        if os.path.lexists(io_path(target)) or not one_base._sized(cache / file, made_of.get(file)):
            continue
        there = '%s/%s' % (small['folder'], file)
        found.append((row, dict(file=there, bytes=pieces[file]['bytes'], sha256=pieces[file]['sha256'], repo=spec['repo'], revision=spec['revision'],
                                prepared=True, at=str(Path(prepared['directory']) / FOLDER / file), **one_base._copy(spec, there)), str(cache / file)))
    if only is not None:
        return found
    try:
        free = disk_space.free_bytes(existing_parent(Path(prepared['directory'])))
    except OSError:
        return []
    return found if free >= sum(row['bytes'] + piece['bytes'] - _here(piece) for row, piece, _ in found) + ROOM else []


def _here(piece):
    """How much of a small file an earlier run has put on the disk: it is not needed there a second time."""
    for name in piece['at'], piece['at'] + '.partial':
        with suppress(OSError):
            return min(io_path(name).stat().st_size, piece['bytes'])
    return 0


def fetched(root, prepared, rows):
    """`rows` as they are downloaded: the small files in place of the whole ones that are made here."""
    made = instead(root, prepared, rows)
    here = {row['file'] for row, *_ in made}
    return [row for row in rows if row['file'] not in here] + [small for _, small, _ in made]


class Held(Exception):
    """The file is made and right, and another program, as a virus scanner, has it open: Windows does not let it have its name yet."""


def _part(target):
    return target.with_name(target.name + '.part')


def _named(target, **patience):
    """Give a finished file its name."""
    from .monitoring import on_disk
    from .shared_file import replace
    replace(_part(target), target, **patience)
    # The small one goes after this. What is in the file is on the disk already; one that is being looked at refuses to be opened for this.
    with suppress(PermissionError):
        on_disk(target)


def whole(base, small, row, target):
    """Write the weight file `row` (bytes, sha256) to `target`: the one of the base with what the small one has. A whole file, or none (Damaged).
    Held: it is whole and has not its name; _named gives it that once it is let go."""
    import torch
    from .weight_delta import add, furthest, starts
    from .weight_own import KINDS, PARTS, Weights
    from .weight_upgrade import Damaged, official
    target = io_path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    part, digest, size, held = _part(target), hashlib.sha256(), 0, False
    try:
        with Weights(base) as there, Weights(small) as mine, part.open('wb') as stream:
            if (mine.metadata or {}).get('format') != FORMAT:
                raise Damaged('Not a small weight file this version reads')
            name = next((name for name in mine.about if name.startswith(HEAD)), HEAD)
            head = bytes(mine.raw(name))
            try:
                about = {name: row['data_offsets'] for name, row in json.loads(head).items() if name != '__metadata__'}
                order = sorted(about, key=lambda name: about[name])
            except (ValueError, AttributeError, KeyError, TypeError) as error:
                raise Damaged('A small weight file has no header') from error

            def put(data):
                nonlocal size
                digest.update(data)
                stream.write(data)
                size += len(data)
            put(struct.pack('<Q', len(head)))
            put(head)
            for name in order:
                data = mine.raw(name) if name in mine.about else there.raw(official(name))
                parts = {part: torch.frombuffer(mine.raw(key), dtype=KINDS[kind]) for part, kind in PARTS.items()
                         if (key := '%s%s.%s' % (CHANGE, name, part)) in mine.about}
                if parts:
                    value, begins = torch.frombuffer(data, dtype=torch.int8), starts(parts['code']) if 'code' in parts else []
                    if furthest(parts, begins) >= len(value):
                        raise Damaged('This change belongs to other weights: ' + name)
                    add(value, parts, begins)
                put(data)
            stream.flush()
            os.fsync(stream.fileno())
        if (size, digest.hexdigest()) != (row['bytes'], row['sha256']):
            raise Damaged('The weights could not be made: ' + target.name)
        try:
            _named(target)              # patiently: a virus scanner holds a new file for a moment
        except PermissionError as error:
            held = windows()            # elsewhere it is the folder's permissions, which waiting does not change
            if held:
                raise Held(target.name) from error
            raise
    finally:
        if not held:
            with suppress(OSError):
                part.unlink(missing_ok=True)


def make(asked, *, check=lambda: None, made=lambda row, index: None, way=lambda: False, waits=lambda index, waiting: None, sleep=time.sleep):
    """Make the whole files of `asked` ([(row, its path, the small one's path, the file it is made from)]). `made(row, index)` for each one that is in place;
    its small file is gone then. The rows that could not be made: they have to be downloaded. `check` ends it by raising: what is made stays.
    While `way()` says so, as when a video is made, nothing is read or written: the file in hand is begun again afterwards. `waits(index, waiting)` tells that, and that it goes on."""
    rest, failed = list(asked), []
    while rest:
        if way():
            waits(len(asked) - len(rest), True)
            while way():
                check()
                sleep(WAY_SECONDS)
            waits(len(asked) - len(rest), False)
        before = len(asked) - len(rest)
        rest, bad = _make(rest, check, lambda row, index: made(row, before + index), way)
        failed += bad
    return failed


def _make(asked, check, made, way):
    """One run of the engine's Python: what is still to do, because it gave way, and the rows it could not make."""
    from . import processes
    from .engine_helper import engine_python
    from .shared_file import remove
    left, python, bad = {row['file']: (row, small) for row, _, small, _ in asked}, engine_python(), set()
    if not asked or python is None:
        return [], [row for row, *_ in asked]
    command = processes.module_command('freevideo_engine.whole_from_base')
    command[0] = python
    process = processes.popen(command, env=dict(os.environ, CUDA_VISIBLE_DEVICES='', HIP_VISIBLE_DEVICES='', PYTHONUTF8='1', PYTHONIOENCODING='utf-8',
                                                OMP_NUM_THREADS='2', MKL_NUM_THREADS='2', OPENBLAS_NUM_THREADS='2'),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding='utf-8',
                              errors='replace', supervise=True, start_new_session=True)
    over, stopped, gave_way = threading.Event(), [], threading.Event()

    def watch():
        while not over.wait(.2):
            try:
                check()
            except BaseException as error:      # noqa: BLE001 - raised again below, by the caller's thread
                stopped.append(error)
                processes.stop(process, grace=1)
                return
            if way():
                gave_way.set()
                processes.stop(process, grace=1)
                return
    watcher = threading.Thread(target=watch, name='freevideo-whole-weights', daemon=True)
    watcher.start()
    try:
        with suppress(OSError):         # it ended at once: nothing is made
            json.dump([dict(file=row['file'], bytes=row['bytes'], sha256=row['sha256'], path=str(path), small=str(small), base=str(base))
                       for row, path, small, base in asked], process.stdin)
            process.stdin.close()
        for line in process.stdout:
            try:
                said = json.loads(line)
                bad |= {said['file']} if 'reason' in said else set()
                file = said['made']
            except (ValueError, KeyError, TypeError):
                continue
            if file in left:
                row, small = left.pop(file)
                made(row, len(asked) - len(left))
                with suppress(OSError):
                    remove(io_path(small))
    finally:
        over.set()
        watcher.join()
        if process.poll() is None:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                processes.stop(process, grace=1)
        process.stdout.close()
    if stopped:
        raise stopped[0]
    if gave_way.is_set():
        return [entry for entry in asked if entry[0]['file'] in left and entry[0]['file'] not in bad], [row for row, _ in left.values() if row['file'] in bad]
    return [], [row for row, _ in left.values()]


def tidy(prepared, rows):
    """Setup has put all files of `rows` in place. With the whole weights among them, what is left of the small ones is of no use: after a
    stop they may have come whole after all."""
    inside = _inside(prepared) if prepared and prepared.get('cache') else None
    if inside is not None and {inside + row['file'] for row in catalog()['files']} <= {row['file'] for row in rows}:
        import shutil
        from .shared_file import remove
        shutil.rmtree(io_path(Path(prepared['directory']) / FOLDER), ignore_errors=True)
        for row in catalog()['files']:
            part = _part(io_path(Path(prepared['directory']) / (inside + row['file'])))
            if part.exists():           # it was held, or the computer stopped, while it was made
                with suppress(OSError):
                    remove(part)


def main():
    from .weight_upgrade import Damaged
    held = []

    def told(row, error=None):
        print(json.dumps(dict(made=row['file']) if error is None else dict(file=row['file'], reason=type(error).__name__)), flush=True)
    for row in json.load(sys.stdin):
        try:
            whole(row['base'], row['small'], row, row['path'])
        except Held:
            held.append(row)
        except (OSError, Damaged, ValueError) as error:
            told(row, error)
        else:
            told(row)
    # Those are whole: they are waited for before half a gigabyte is downloaded in place of each.
    until = time.monotonic() + HELD_SECONDS
    for row in held:
        target = io_path(row['path'])
        while True:
            try:
                _named(target, tries=1)
            except PermissionError as error:
                if time.monotonic() < until:
                    time.sleep(WAY_SECONDS)
                    continue
                told(row, error)
            except OSError as error:
                told(row, error)
            else:
                told(row)
            break
        with suppress(OSError):
            _part(target).unlink(missing_ok=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
