"""What reading model files ahead does to the rest of a computer, before and after it was put last in line. No graphics card; about four
minutes; 9 GB in the folder, taken away again. Windows or Linux.

    python reads_last_in_line.py <encoder_prewarm.py before> <encoder_prewarm.py after> <new folder>      (PYTHONPATH: the source after)

 taken   the system accepted the order
 other   another program reads 4 KB at a time from a file that is not in memory meanwhile: reads a second, the slowest tenth and the slowest, ms
 copy    another program copies 1.5 GB meanwhile: seconds
 start   a video starts while the disk is busy with that copy: reading ahead is told to stop, then 1 GB of the same file is read: seconds
None, before and after take turns, three rounds. Prints one line of JSON. Nothing here is red: the numbers are for reading."""
import importlib.util
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import threading
import time

GB = 1 << 30
OTHER = r'''
import json, os, random, sys, time
file = open(sys.argv[1], 'rb', buffering=0)
blocks, pick, took = os.fstat(file.fileno()).st_size >> 12, random.Random(int(sys.argv[3])), []
end = time.perf_counter() + float(sys.argv[2])
while time.perf_counter() < end:
    begin = time.perf_counter()
    file.seek(pick.randrange(blocks) << 12)
    file.read(4096)
    took.append(time.perf_counter() - begin)
took.sort()
print(json.dumps([len(took) / float(sys.argv[2]), took[int(.9 * len(took))] * 1e3, took[-1] * 1e3]))
'''
COPY = r'''
import os, shutil, sys, time
begin = time.perf_counter()
shutil.copyfile(sys.argv[1], sys.argv[2])
with open(sys.argv[2], 'rb+') as file:
    os.fsync(file.fileno())
print(time.perf_counter() - begin)
'''


def load(path, name):
    spec = importlib.util.spec_from_file_location('freevideo_engine.' + name, path)
    module = importlib.util.module_from_spec(spec)
    module.__package__ = 'freevideo_engine'
    spec.loader.exec_module(module)
    return module


def fill(path, size):
    with open(path, 'wb') as file:
        for _ in range(size >> 22):
            file.write(os.urandom(1 << 22))
        file.flush()
        os.fsync(file.fileno())
    return path


def forget(path):
    """Out of the memory the system keeps files in: Windows drops a file's pages when it is opened without buffering."""
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32')
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CloseHandle(wintypes.HANDLE(kernel.CreateFileW(str(path), 0x80000000, 7, None, 3, 0x20000000, None)))
    else:
        file = os.open(path, os.O_RDONLY)
        os.posix_fadvise(file, 0, 0, os.POSIX_FADV_DONTNEED)
        os.close(file)


class Ahead:
    """The model file read ahead by one version's own code; nothing at all without one."""
    def __init__(self, module, path):
        self.end, self.found, self.thread = threading.Event(), {}, None
        if module:
            self.thread = threading.Thread(target=lambda: self.found.update(module.prefetch(
                path, module.plan(path.stat().st_size, 64 * GB), self.end, availability=lambda: (64 * GB, True))))
            self.thread.start()

    def stop(self, wait=None):
        self.end.set()
        if self.thread:
            self.thread.join(wait)


def run(code, *values):
    return subprocess.Popen([sys.executable, '-c', code, *map(str, values)], stdout=subprocess.PIPE, text=True)


def main(before, after, folder):
    folder = Path(folder)
    folder.mkdir(parents=True)
    ways = dict(none=None, before=load(before, 'prewarm_before'), after=load(after, 'prewarm_after'))
    out = dict(system=sys.platform, other={}, copy={}, start={}, speed={})
    model, other, source, copied = (folder / (name + '.bin') for name in ('model', 'other', 'source', 'copied'))

    def fresh():
        for path in (model, other, source):
            forget(path)
        copied.unlink(missing_ok=True)
    try:
        for path, size in ((model, 4 * GB), (other, GB), (source, 3 * GB // 2)):
            fill(path, size)
        with open(model, 'rb', buffering=0) as file, ways['after'].last_in_line(file) as taken:
            out['taken'] = taken
        for turn in range(3):
            for way, module in random.Random(turn).sample(list(ways.items()), 3):
                fresh()
                ahead, program = Ahead(module, model), run(OTHER, other, 6, turn)
                out['other'].setdefault(way, []).append([round(value, 2) for value in json.loads(program.communicate()[0])])
                ahead.stop()
                if module:
                    out['speed'].setdefault(way, []).append(round(ahead.found['bytes_per_second'] / 1e6))
                fresh()
                ahead, program = Ahead(module, model), run(COPY, source, copied)
                out['copy'].setdefault(way, []).append(round(float(program.communicate()[0]), 2))
                ahead.stop()
                fresh()
                program, ahead = run(COPY, source, copied), Ahead(module, model)
                time.sleep(1)
                begin = time.perf_counter()
                ahead.stop(1)           # as long as a video that starts waits for it
                with open(model, 'rb', buffering=0) as file:
                    file.seek(ahead.found.get('done_bytes', 0))
                    left = GB
                    while left > 0:
                        left -= len(file.read(1 << 23)) or left
                out['start'].setdefault(way, []).append(round(time.perf_counter() - begin, 2))
                program.communicate()
                ahead.stop()
    finally:
        for path in (model, other, source, copied):
            path.unlink(missing_ok=True)
    print(json.dumps(out))


if __name__ == '__main__':
    main(*sys.argv[1:])
