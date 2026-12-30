"""How fast one large file is read again and again in three ways, with plenty of free memory and with little: around the system's file
cache, through it, and as a mapped file. It only measures: whatever the numbers are, it ends with 0 when all of them are there.

    python read_ways.py <source> <folder for one temporary file> [GiB of the file]

As a video reads its model: whole blocks in one order, each pass the same. The bytes of every way are compared with what was written. Memory
is made scarce by a second process of this file that holds some and gives it back at the end; nothing of the system is changed."""
import ctypes
import json
import mmap
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import zlib

GIB, BLOCK, PASSES, WAYS = 1 << 30, 256 << 20, 3, ('around', 'through', 'mapped')
LEAVE = 2.5                 # GiB that stay free when memory is scarce
WINDOWS = os.name == 'nt'


def counters():
    """(bytes that are free now, pages the system has fetched from a disk because they were not in memory) since it started."""
    if not WINDOWS:
        free = int(next(line for line in open('/proc/meminfo') if line.startswith('MemAvailable')).split()[1]) * 1024
        return free, int(next(line for line in open('/proc/vmstat') if line.startswith('pgmajfault ')).split()[1])
    said, length = ctypes.create_string_buffer(1024), ctypes.c_ulong()
    ask = ctypes.WinDLL('ntdll').NtQuerySystemInformation       # SystemPerformanceInformation
    if ask(2, said, 1024, ctypes.byref(length)) and (not length.value or ask(2, said, length.value, ctypes.byref(length))):
        raise OSError('the system does not say how much it has read')
    numbers = (ctypes.c_uint32 * 14).from_buffer(said, 32)      # behind four times of eight bytes
    return numbers[3] * mmap.PAGESIZE, numbers[12]


def hold(size):
    """The second process: holds this much until its input closes."""
    if WINDOWS:
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.SetProcessWorkingSetSizeEx.argtypes = ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_ulong
        kept = kernel.SetProcessWorkingSetSizeEx(kernel.GetCurrentProcess(), size + (64 << 20), size + (256 << 20), 1)      # at least this much stays in memory
        print('kept in memory:', bool(kept), ctypes.get_last_error(), file=sys.stderr, flush=True)
    data = bytearray(size)
    for at in range(0, size, mmap.PAGESIZE):
        data[at:at + 8] = at.to_bytes(8, 'little')
    print('held', flush=True)
    sys.stdin.read()


def write(path, blocks):
    base, sums = os.urandom(BLOCK // 16), []
    with open(path, 'wb', buffering=0) as file:
        for number in range(blocks):
            piece = bytes([number + 1]) * 4096 + base[4096:]
            data = piece * 16
            sums.append(zlib.crc32(data))
            view = memoryview(data)
            while view:
                view = view[file.write(view):]
        os.fsync(file.fileno())
    return sums


def fetch(around_cache, path, way, blocks, target, sums, check):
    """One pass over the file; seconds without the time of comparing."""
    took = 0.
    if way == 'mapped':
        with open(path, 'rb') as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as pages:
            for number in range(blocks):
                began = time.perf_counter()
                target[:] = memoryview(pages)[number * BLOCK:(number + 1) * BLOCK]
                took += time.perf_counter() - began
                if check and zlib.crc32(target) != sums[number]:
                    raise ValueError('other bytes: %s, block %d' % (way, number))
        return took
    descriptor = around_cache.open_file(path, way == 'around')
    try:
        for number in range(blocks):
            began, have = time.perf_counter(), 0
            while have < BLOCK:
                came = around_cache.read_at(descriptor, target[have:have + (16 << 20)], number * BLOCK + have)
                if came <= 0:
                    raise ValueError('the file ended')
                have += came
            took += time.perf_counter() - began
            if check and zlib.crc32(target) != sums[number]:
                raise ValueError('other bytes: %s, block %d' % (way, number))
    finally:
        os.close(descriptor)
    return took


def main():
    source, folder, blocks = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), int(float(sys.argv[3] if len(sys.argv) > 3 else 4) * GIB) // BLOCK
    sys.path.insert(0, str(source))
    from freevideo_engine import around_cache
    if shutil.disk_usage(folder).free < 3 * blocks * BLOCK:
        print('MEASURED: nothing, there is no room for the file')
        return 1
    path, buffer, rows, holder = folder / ('read-ways-%d.bin' % os.getpid()), mmap.mmap(-1, BLOCK), [], None
    target = memoryview(buffer)
    try:
        sums = write(path, blocks)
        for scarce in (False, True):
            if scarce:
                size = int(counters()[0] - LEAVE * GIB)
                if size > 0:
                    holder = subprocess.Popen([sys.executable, '-B', __file__, 'hold', str(size)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
                    if holder.stdout.readline().strip() != 'held':
                        raise RuntimeError('the memory could not be held')
            for way in WAYS:
                around_cache.os.close(around_cache.open_file(path, True))      # what the way before left in the cache is written off by Windows here
                for turn in range(PASSES):
                    free, before = counters()
                    seconds = fetch(around_cache, path, way, blocks, target, sums, turn == 0)
                    after = counters()
                    rows.append(dict(memory='scarce' if scarce else 'plenty', way=way, turn=turn + 1, free_gib=round(free / GIB, 1), free_after_gib=round(after[0] / GIB, 1),
                                     seconds=round(seconds, 2), mb_per_second=round(blocks * BLOCK / 1e6 / max(seconds, 1e-6)), pages_fetched=(after[1] - before) & 0xffffffff))
                    print('ROW', json.dumps(rows[-1]), flush=True)
    finally:
        if holder:
            holder.stdin.close()
            holder.wait(60)
        target.release()
        path.unlink(missing_ok=True)
    whole = len(rows) == 2 * PASSES * len(WAYS)
    little = [row['free_gib'] for row in rows if row['memory'] == 'scarce']
    if whole and min(little) > LEAVE + 1.5:
        print('NOTE memory was not scarce: %s GiB were free' % min(little))
    print('MEASURED: %d of %d rows' % (len(rows), 2 * PASSES * len(WAYS)))
    return not whole


if __name__ == '__main__':
    sys.exit(hold(int(sys.argv[2])) if sys.argv[1:2] == ['hold'] else main())
