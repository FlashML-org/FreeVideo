"""An installation's own weights made from those of a model beside it: while other programs hold the files, and after a sudden end.

    python made_here_walk.py <source> <folder for the temporary files>

The model step of setup is run as it is, each time as a program of its own, on made-up weights of a few files. Only the list of files and
the download are stand-ins: that one hands out what was made here, and writes down what it was asked for. No graphics card is used.
Another program is this one: it opens a file as a virus scanner does, so that Windows lets nobody rename or delete it, and it lets go.
Red is: a weight file that is not, byte for byte, the published one, one that is downloaded whole although it could be made here, a program
that goes on after setup was ended, or something left over once setup came to its end. Where Windows is not there nothing refuses:
elsewhere this only shows that the check itself runs. What the page says meanwhile is not seen here."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

COUNT, SIZE = 4, 96 << 20
WINDOWS = os.name == 'nt'
wrong = []


def sha(path):
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def judge(good, what):
    print('PASS' if good else 'FAIL', what, flush=True)
    if not good:
        wrong.append(what)


def write(store):
    """The published files: those of the base, the whole ones, and the small ones that lead from the first to the second."""
    import torch
    from safetensors.torch import save_file
    from tests.test_whole_from_base import small_of
    noise = torch.Generator().manual_seed(5)
    for number in range(COUNT):
        name = 'blocks/%02d.safetensors' % number
        weight = torch.randint(-100, 100, (SIZE // 4096, 4096), dtype=torch.int8, generator=noise)
        near = torch.zeros_like(weight)
        near.view(-1)[number::1001] = 3
        scale = torch.rand(64, generator=noise)
        for kind, tensors in (('base', {'a.attn.weight': weight, 'a.scale': scale}),
                              ('whole', {'a.attn.orig.weight': weight + near, 'a.scale': scale, 'a.attn.gate': torch.rand(4, generator=noise)})):
            (store / kind / name).parent.mkdir(parents=True, exist_ok=True)
            save_file(tensors, store / kind / name)
        (store / 'small' / name).parent.mkdir(parents=True, exist_ok=True)
        (store / 'small' / name).write_bytes(small_of((store / 'whole' / name).read_bytes(), (store / 'base' / name).read_bytes()))
    listed = {kind: [dict(file=path.relative_to(store / kind).as_posix(), bytes=path.stat().st_size, sha256=sha(path))
                     for path in sorted((store / kind).rglob('*.safetensors'))] for kind in ('base', 'whole', 'small')}
    (store / 'listed.json').write_text(json.dumps(listed), encoding='utf-8')
    return listed


def setup(store, root):
    """The program that is ended or refused: the model step of setup, for the installation in `root`."""
    from unittest import mock
    from freevideo_engine import beside_install, disk_space, provision, whole_from_base
    listed, own = json.loads((store / 'listed.json').read_text(encoding='utf-8')), root / 'own'
    rows = [dict(row, file='int8/' + row['file'], repo='FreeVideoAI/own', revision='a' * 40, prepared=True) for row in listed['whole']]
    prepared = dict(directory=str(own), cache=str(own / 'int8'), variant='int8')
    spec = dict(repo='FreeVideoAI/h3', revision='b' * 40, modelscope=None, models=dict(h3=dict(cache='base', packages=dict(
        base=dict(folder='', files=[dict(row, file='base/' + row['file']) for row in listed['base']]),
        upgrade=dict(folder='upgrade', files=[], upgrade={'change': 'x', 'from': {row['file']: row['sha256'] for row in listed['whole']}})))))
    small = dict(model='h3', folder='small', files=listed['small'])
    (root / 'models').mkdir(exist_ok=True)

    def download(row, path, plan, progress, headers, **more):
        with open(root / 'asked.txt', 'a', encoding='utf-8') as stream:
            stream.write(row['file'] + '\n')
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(store / (row['file'] if row['file'].startswith('small/') else 'whole/' + row['file'][5:]), path)
    plan = dict(root=str(root), model_dir=str(root / 'models'), encoder_dir=str(root / 'encoder'), verification='auto', prepared_model=prepared,
                from_base=[row['file'] for row in rows])
    with mock.patch.object(beside_install, 'catalog', lambda: spec), mock.patch.object(beside_install, 'away', lambda *a: False), \
            mock.patch.object(beside_install, 'place', lambda *a: store), mock.patch.object(whole_from_base, 'catalog', lambda: small), \
            mock.patch.object(disk_space, 'free_bytes', lambda path: 1 << 50), mock.patch('freevideo_engine.engine_helper.engine_python', lambda *a: sys.executable), \
            mock.patch.object(provision, 'installation_model_files', return_value=rows), mock.patch.object(provision.model_transfer, 'download', side_effect=download):
        provision.models(plan, beside=True)


def grab(path, shares):
    """Open `path` as another program, which lets others do only what `shares` says (1 read, 2 write, 4 delete). None: it is not there, or in use."""
    if not WINDOWS:
        try:
            return open(path, 'rb')
        except OSError:
            return None
    import ctypes
    from ctypes import wintypes
    system = ctypes.WinDLL('kernel32', use_last_error=True)
    system.CreateFileW.restype = wintypes.HANDLE
    system.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    handle = system.CreateFileW(str(path), 0x80000000, shares, None, 3, 0x80, None)
    if handle is None or handle == wintypes.HANDLE(-1).value:
        return None

    class Held:
        def close(self):
            system.CloseHandle(wintypes.HANDLE(handle))
    return Held()


class Holder(threading.Thread):
    """Holds each of `paths` from the moment it is there: until `whole()` is true for it and `seconds` more, or until `end`."""

    def __init__(self, paths, shares=3, seconds=None, whole=lambda path: True):
        super().__init__(daemon=True)
        self.paths, self.shares, self.seconds, self.whole, self.over, self.had = list(paths), shares, seconds, whole, threading.Event(), []

    def run(self):
        held, waiting = [], list(self.paths)
        while not self.over.is_set():
            for path in list(waiting):
                handle = grab(path, self.shares)
                if handle is not None:
                    waiting.remove(path)
                    self.had.append(path.name)
                    held.append([path, handle, None])
            for one in list(held):
                if self.seconds is not None and one[2] is None and self.whole(one[0]):
                    one[2] = time.monotonic() + self.seconds
                if one[2] is not None and time.monotonic() >= one[2]:
                    one[1].close()
                    held.remove(one)
            time.sleep(.002)
        for one in held:
            one[1].close()

    def end(self):
        self.over.set()
        self.join()


class Case:
    def __init__(self, folder, store, listed, name):
        self.store, self.listed, self.root = store, listed, folder / name
        self.root.mkdir()
        self.own, self.names = self.root / 'own', [row['file'] for row in listed['whole']]
        self.targets = [self.own / 'int8' / name for name in self.names]
        print('\n== ' + name, flush=True)

    def start(self):
        self.begun, self.before = time.monotonic(), len(self.asked())
        # Into a file: a pipe takes only a few KB on Windows, and a setup whose words nobody reads stands still.
        with open(self.root / 'said.txt', 'wb') as said:
            return subprocess.Popen([sys.executable, '-B', __file__, '--setup', str(self.store), str(self.root)], stdout=said, stderr=subprocess.STDOUT)

    def asked(self):
        file = self.root / 'asked.txt'
        return file.read_text(encoding='utf-8').split() if file.exists() else []

    def press(self):
        """Setup from beginning to end: (its exit code, what was downloaded in this run)."""
        run = self.start()
        run.wait(300)
        said = (self.root / 'said.txt').read_text(encoding='utf-8', errors='replace')
        now = self.asked()[self.before:]
        print('exit %d after %.1f s; downloaded: %s; not made: %d' % (run.returncode, time.monotonic() - self.begun, ' '.join(now) or 'nothing', said.count('"model_not_made"')), flush=True)
        if run.returncode:
            print(said[-1500:], flush=True)
        return run.returncode, now

    def good(self):
        return [path.is_file() and sha(path) == row['sha256'] for path, row in zip(self.targets, self.listed['whole'])]

    def rest(self):
        """What is there besides the weights."""
        return sorted(path.relative_to(self.own).as_posix() for path in self.own.rglob('*') if path.is_file() and path not in self.targets)

    def came_out(self, code, asked, what):
        judge(code == 0 and all(self.good()), what + ': all files are the published ones')
        judge(not [name for name in asked if name.startswith('int8/')], what + ': none was downloaded whole')


def parts(case):
    size = {path.name + '.part': row['bytes'] for path, row in zip(case.targets, case.listed['whole'])}

    def whole(path):
        try:
            return path.stat().st_size >= size[path.name]
        except OSError:
            return True
    return [path.with_name(path.name + '.part') for path in case.targets], whole


def main(source, folder):
    folder = folder / 'made here 中文'
    folder.mkdir(parents=True)
    store = folder / 'published'
    listed = write(store)
    case = Case(folder, store, listed, 'nobody else')
    case.came_out(*case.press(), 'as it is')
    judge(not case.rest(), 'nothing is left over: %s' % case.rest())

    case = Case(folder, store, listed, 'a scanner holds each new file for a second')
    paths, whole = parts(case)
    holder = Holder(paths, seconds=1, whole=whole)
    holder.start()
    case.came_out(*case.press(), 'a second')
    holder.end()
    judge(len(holder.had) == COUNT, 'each was held: %d of %d' % (len(holder.had), COUNT))
    judge(not case.rest(), 'nothing is left over: %s' % case.rest())

    case = Case(folder, store, listed, 'another program reads the finished ones and does not let go')
    holder = Holder(case.targets)
    holder.start()
    case.came_out(*case.press(), 'finished ones held')
    judge(len(holder.had) == COUNT, 'each was held: %d of %d' % (len(holder.had), COUNT))
    holder.end()

    case = Case(folder, store, listed, 'the small files are held until the end')
    small = [case.own / 'made-from-h3' / name for name in case.names]
    holder = Holder(small)
    holder.start()
    case.came_out(*case.press(), 'small ones held')
    judge(len(holder.had) == COUNT, 'each was held: %d of %d' % (len(holder.had), COUNT))
    holder.end()
    print('left while they were held:', case.rest(), flush=True)
    code, asked = case.press()
    judge(code == 0 and not asked and not case.rest(), 'the next time they go, and nothing is downloaded: %s %s' % (asked, case.rest()))

    case = Case(folder, store, listed, 'the first one is held for twelve seconds')
    paths, whole = parts(case)
    holder = Holder(paths[:1], seconds=12, whole=whole)
    holder.start()
    case.came_out(*case.press(), 'twelve seconds')
    holder.end()
    judge(len(holder.had) == 1, 'it was held')
    judge(not case.rest(), 'nothing is left over: %s' % case.rest())

    case = Case(folder, store, listed, 'the first one is held for longer than setup waits')
    paths, whole = parts(case)
    holder = Holder(paths[:1])
    holder.start()
    code, asked = case.press()
    # It is not laid down that it is made all the same: a whole download is the way out there. But nothing may be wrong or stay for good.
    print('downloaded whole instead:', [name for name in asked if name.startswith('int8/')], '; left:', case.rest(), flush=True)
    judge(code != 0 or all(case.good()), 'where setup says that it is done, all files are the published ones')
    holder.end()
    judge(len(holder.had) == 1, 'it was held')
    code, _ = case.press()
    judge(code == 0 and all(case.good()) and not case.rest(), 'once it is let go, the next time ends with the published files and nothing left over: %s' % case.rest())

    case = Case(folder, store, listed, 'setup is ended while the second file is made')
    paths, _ = parts(case)
    run, until = case.start(), time.monotonic() + 120
    while not (case.targets[0].exists() and paths[1].exists()) and time.monotonic() < until and run.poll() is None:
        time.sleep(.001)
    run.kill()
    run.wait()
    here = [path.is_file() for path in case.targets]
    judge(here[0] and not all(here), 'it was ended in the middle: %d of %d were there' % (sum(here), COUNT))
    time.sleep(.3)          # no longer: one that was not ended too would have made its file by then, and be quiet
    size = lambda: [(path.name, path.stat().st_size) for path in sorted(case.own.rglob('*')) if path.is_file()]
    before = size()
    time.sleep(5)
    judge(before == size(), 'nothing goes on by itself')
    print('left by the end:', case.rest(), flush=True)
    judge(all(good for good, there in zip(case.good(), [path.is_file() for path in case.targets]) if there), 'what is there under its own name is whole')
    first = [(path, path.stat().st_mtime_ns) for path in case.targets if path.is_file()]
    code, asked = case.press()
    case.came_out(code, asked, 'the next time')
    judge(not asked, 'nothing is downloaded a second time')
    judge(all(path.stat().st_mtime_ns == at for path, at in first), 'what was made before is not made again')
    judge(not case.rest(), 'nothing is left over: %s' % case.rest())
    judge(all(sha(store / 'base' / row['file']) == row['sha256'] for row in listed['base']), 'the weights of the model beside are as they were')
    shutil.rmtree(folder, ignore_errors=True)
    print('\nVERDICT:', 'FAIL ' + '; '.join(wrong) if wrong else 'PASS' if WINDOWS else 'PASS (not Windows: nothing was refused)', flush=True)
    return bool(wrong)


if __name__ == '__main__':
    if sys.argv[1] == '--setup':
        sys.path.insert(0, os.environ['MADE_HERE_SOURCE'])
        setup(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        os.environ['MADE_HERE_SOURCE'] = os.environ['PYTHONPATH'] = str(Path(sys.argv[1]).resolve())
        sys.path.insert(0, os.environ['MADE_HERE_SOURCE'])
        sys.exit(main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()))
