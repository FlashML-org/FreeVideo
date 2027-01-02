"""Does a new thread wait for a library that another thread is just loading, and one that runs already not? (Windows)

    python threads_ready.py <new work folder>

Each in a process of its own: a library whose own beginning takes three seconds, and the real one a page loads at its first video (PyAV),
with the protection of Windows as it is here. Every few milliseconds a thread is begun, or an item is given to one of the page's own
threads, all begun before, and it is timed until it has run. The first must wait for the made library, the second must not."""
from concurrent.futures import ThreadPoolExecutor
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

SECONDS = 3
SOURCE = '#include <windows.h>\nBOOL WINAPI DllMain(HINSTANCE me, DWORD why, LPVOID no) { (void)me; (void)no; if (why == DLL_PROCESS_ATTACH) Sleep(%d); return TRUE; }\n' % (SECONDS * 1000)


def ready(count):
    """That many threads that run already."""
    pool, go = ThreadPoolExecutor(count), threading.Event()
    for _ in range(count):
        pool.submit(go.wait)
    go.set()
    return pool


def one(way, library):
    pool = ready(8) if way == 'ready' else None
    done, longest, times, took = threading.Event(), 0., 0, []

    def load():
        began = time.monotonic()
        if library == 'av':
            import av  # noqa: F401
        else:
            ctypes.WinDLL(library)
        took.append(time.monotonic() - began)
        done.set()
    threading.Thread(target=load, daemon=True).start()
    while not done.is_set():
        began, ran = time.monotonic(), threading.Event()
        if pool:
            pool.submit(ran.set)
        else:
            threading.Thread(target=ran.set, daemon=True).start()
        ran.wait(30)
        longest, times = max(longest, time.monotonic() - began), times + 1
        time.sleep(.003)
    print(json.dumps(dict(way=way, library=Path(library).name, loaded_in=round(took[0], 3), longest_wait=round(longest, 3), times=times)), flush=True)


def main():
    work = Path(sys.argv[1]).resolve()
    work.mkdir(parents=True)
    (work / 'slow.c').write_text(SOURCE, encoding='ascii')
    subprocess.run([sys.executable, '-m', 'ziglang', 'cc', '-target', 'x86_64-windows-gnu', '-shared', '-o', 'slow.dll', 'slow.c'], cwd=work, check=True)
    said = {}
    for turn in range(2):
        for library in ('av', str(work / 'slow.dll')):          # the first of all is the only one that Windows has not in memory yet
            for way in ('new', 'ready'):
                done = subprocess.run([sys.executable, '-B', __file__, '--one', way, library], capture_output=True, text=True, timeout=120)
                print(turn, done.stdout.strip() or done.stderr[-1500:], flush=True)
                if done.returncode:
                    raise SystemExit('VERDICT: FAIL, it did not run')
                said[turn, Path(library).name, way] = json.loads(done.stdout)['longest_wait']
    waits = min(said[turn, 'slow.dll', 'new'] for turn in range(2)) > SECONDS - 1
    free = max(said[turn, 'slow.dll', 'ready'] for turn in range(2)) < .5
    print('a new thread waits for the library:', waits, '; one that runs already does not:', free, flush=True)
    print('VERDICT:', 'PASS' if waits and free else 'FAIL', flush=True)
    raise SystemExit(not (waits and free))


if __name__ == '__main__':
    one(*sys.argv[2:]) if sys.argv[1] == '--one' else main()
