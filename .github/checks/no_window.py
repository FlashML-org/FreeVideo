"""The first installation and the model download go on when the window that asked for them is closed, and open no window of
their own: an empty black one gets closed, and that ends the work behind it.

    python no_window.py <source> <a new folder> [--uv FILE]

The product's own engine_install.start and model_downloader.ensure_running, called from a process in a job as the launcher
holds the page service in one, once from an environment made by Python and once from one made by the real uv: the python.exe of
both starts the real Python as a program of its own. The installation is a stand-in that only stays; the download is the real
one with nothing to do. Windows that show are looked for from outside. Then the job is ended, and both must still run.
First the same with the flag that leaves them without any console: a window must be seen there, or nothing here can be told."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

WINDOWS = os.name == 'nt'
SOURCE, ROOT = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
UV = Path(sys.argv[sys.argv.index('--uv') + 1]).resolve() if '--uv' in sys.argv else None
ROOT.mkdir(parents=True)
os.environ['FREEVIDEO_HOME'] = str(ROOT / 'base')
sys.path.insert(0, str(SOURCE))
from freevideo_engine import model_downloader, processes, uv_restore   # noqa: E402
NO_CONSOLE = 0x01000000 | 0x00000008 | 0x00000200      # BREAKAWAY_FROM_JOB | DETACHED_PROCESS | NEW_PROCESS_GROUP
CLASSES = ('ConsoleWindowClass', 'CASCADIA_HOSTING_WINDOW_CLASS')
LIMIT = 60
bad = []

STAYS = '''import os, sys, time
def run(folder, extra=()):
    end = time.monotonic() + 90
    while time.monotonic() < end and not os.path.exists(os.path.join(folder, 'enough')):
        with open(os.path.join(folder, 'stays'), 'w') as stream:
            stream.write(str(time.time()))
        time.sleep(.3)
'''
ASKS = '''import json, sys, time
sys.path.insert(0, sys.argv[1])
from freevideo_engine import engine_install, model_downloader, processes
if sys.argv[5] != '0':
    processes.APART = int(sys.argv[5])
engine_install.start(sys.argv[2], sys.executable, source=sys.argv[3])
how = model_downloader.ensure_running(sys.argv[4], sys.argv[2], idle=80)
print(json.dumps(how), flush=True)
time.sleep(120)
'''


def say(good, text, found=''):
    print('%-4s %s%s' % ('OK' if good else 'BAD', text, (': ' + str(found)) if found != '' else ''), flush=True)
    if not good:
        bad.append(text)


def until(there, seconds=LIMIT):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if there():
            return True
        time.sleep(.2)
    return bool(there())


def windows():
    """{handle: class} of every window that shows."""
    found = {}
    if WINDOWS:
        import ctypes
        from ctypes import wintypes
        user = ctypes.WinDLL('user32')
        kind = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user.EnumWindows.argtypes = [kind, wintypes.LPARAM]
        user.IsWindowVisible.argtypes = [wintypes.HWND]
        user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]

        def each(handle, _):
            if user.IsWindowVisible(handle):
                name = ctypes.create_unicode_buffer(256)
                user.GetClassNameW(handle, name, 256)
                found[handle] = name.value
            return True
        user.EnumWindows(kind(each), 0)
    return found


def fresh(folder):
    try:
        return time.time() - (folder / 'engine' / 'stays').stat().st_mtime < 3
    except OSError:
        return False


def once(name, python, flags=0):
    """What showed, and whether both went on after the end of the one that asked."""
    folder = ROOT / name
    engine, queue, stand = folder / 'engine', folder / 'queue', folder / 'stand'
    for one in (engine, queue, stand / 'freevideo_engine'):
        one.mkdir(parents=True)
    (stand / 'freevideo_engine/__init__.py').write_text('', encoding='utf-8')
    (stand / 'freevideo_engine/engine_install.py').write_text(STAYS, encoding='utf-8')
    before = windows()
    with open(folder / 'asks.log', 'wb') as log:
        asks = processes.popen([str(python), '-X', 'utf8', '-c', ASKS, str(SOURCE), str(engine), str(stand), str(queue), str(flags)],
                               stdin=subprocess.DEVNULL, stdout=log, stderr=log, **({} if WINDOWS else dict(start_new_session=True)))
    runs = until(lambda: asks.poll() is not None or fresh(folder) and model_downloader.running(queue)) and asks.poll() is None
    say(runs, name + ': both were started')
    if not runs:
        print((folder / 'asks.log').read_text(encoding='utf-8', errors='replace')[-3000:])
        for log in folder.rglob('*.log'):
            print('--', log.name, log.read_text(encoding='utf-8', errors='replace')[-1500:])
    seen = {}
    for _ in range(15):         # a window that only flashes counts too
        seen.update({handle: kind for handle, kind in windows().items() if handle not in before})
        time.sleep(.2)
    how = (folder / 'asks.log').read_text(encoding='utf-8', errors='replace').strip()[-200:]
    if WINDOWS:
        asks.kill()
    else:
        os.killpg(asks.pid, 9)
    asks.wait(timeout=20)
    time.sleep(5)
    goes_on = dict(installation=fresh(folder), download=model_downloader.running(queue))
    (engine / 'enough').write_text('', encoding='utf-8')
    ended = model_downloader.stop_and_wait(queue, 30) if goes_on['download'] else True
    until(lambda: not fresh(folder), 10)
    print('    download said %s; new windows: %s; ended on request: %s' % (how, sorted(seen.values()) or 'none', ended))
    return [kind for kind in seen.values() if kind in CLASSES], goes_on


def main():
    environments = dict(python=ROOT / 'environments/python', uv=ROOT / 'environments/uv')
    subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(environments['python'])], check=True, timeout=120)
    uv = UV or Path(uv_restore.restore(ROOT / 'base', 'Windows'))
    subprocess.run([str(uv), 'venv', '--no-config', '--offline', '--python', sys.executable, str(environments['uv'])], check=True, timeout=120)
    for name, folder in environments.items():
        python = folder / ('Scripts/python.exe' if WINDOWS else 'bin/python')
        if WINDOWS:
            shown, _ = once(name + ', without a console', python, NO_CONSOLE)
            say(bool(shown), name + ', without a console: a window that shows is seen from here, so the next answers count', shown)
        shown, goes_on = once(name, python)
        if WINDOWS:
            say(not shown, name + ': no window of its own', shown or 'none')
        say(all(goes_on.values()), name + ': both go on after the one that asked was ended', json.dumps(goes_on))
    if not WINDOWS:
        print('Not Windows: whether a window shows was not looked at')
    print('VERDICT:', 'FAIL' if bad else 'PASS')
    return bool(bad)


if __name__ == '__main__':
    sys.exit(main())
