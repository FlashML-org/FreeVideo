"""A real update on Windows, from the real addresses: the new version's first start finds its files unpacked already.

    python update_first.py --earlier <update-windows.json of the latest release>       this source becomes an earlier version, then it is built
    python update_first.py <new work folder> <folder with FreeVideo.exe and update-windows.json> <the small program>

The launcher of this source says that it is the version before the latest release, and is opened with automatic updates on. Nothing
answers in the release's place: it finds the latest version, downloads it, closes and opens it, and all that real_update.py looks at has to
be right. Beside that is written down when the download was there, when its files were, whether the old window went on answering while they
were unpacked, when the new version began and when its window could be seen. A source that changed like this is good for nothing else."""
import ctypes
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
ROOT = Path(__file__).resolve().parents[2]


def earlier(published):
    latest = json.loads(Path(published).read_text(encoding='utf-8'))
    path = ROOT / 'freevideo_engine/release_notes.json'
    value = json.loads(path.read_text(encoding='utf-8'))
    while value['product_version'] == latest['product_version'] or value['history'][0]['product_version'] == latest['product_version']:
        value = dict(schema=value['schema'], **value['history'][0], history=value['history'][1:])
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
    path = ROOT / 'scripts/build_windows.py'
    text = path.read_text(encoding='utf-8')
    if text.count('built_at = int(time.time())') != 1:
        raise SystemExit('the time of a build is written down in another way now')
    path.write_text(text.replace('built_at = int(time.time())', 'built_at = %d' % (latest['built_at'] - 86400)), encoding='utf-8')
    print('this source is', value['product_version'], 'now, the latest release is', latest['product_version'], flush=True)


def answers(window):
    """Seconds until the window answered a question that asks nothing; 5 where it did not."""
    user, reply, began = ctypes.WinDLL('user32'), ctypes.c_size_t(), time.monotonic()
    user.SendMessageTimeoutW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p]
    return time.monotonic() - began if user.SendMessageTimeoutW(window, 0, 0, 0, 0, 5000, ctypes.byref(reply)) else 5.


def watch(home, temporary, seen):
    """When each thing happened as Windows itself has it, for a window that is slow to answer holds up this loop."""
    import first_click
    import psutil
    from freevideo_engine import start_program
    place, asked, folders = None, [], set()
    while 'window' not in seen and not seen.get('over'):
        time.sleep(.05)
        windows = first_click.windows_now()
        if place is None:
            folders = set(temporary.glob('_MEI*'))
            place = next(iter((home / 'updates').glob('*/FreeVideo.exe')), None)
            if place is None:
                continue
            seen['fetched'] = time.time()
        if 'begun' not in seen:
            for number in windows:
                at = time.time()
                asked.append((at, answers(number)))
        if 'unpacked' not in seen:
            try:
                seen['unpacked'] = (home / start_program.HOME / place.parent.name[:16] / start_program.LIST).stat().st_mtime
            except OSError:
                pass
        for process in psutil.process_iter(['exe', 'create_time']):
            if process.info['exe'] and os.path.normcase(process.info['exe']) == os.path.normcase(place):
                seen['begun'] = min(seen.get('begun', process.info['create_time']), process.info['create_time'])
                if process.pid in windows.values():
                    seen['window'] = time.time()
        if 'begun' in seen:
            seen['own'] = sorted(path.name for path in set(temporary.glob('_MEI*')) - folders)
            # Until the new one is started, and apart from that the answer during which it was: then the old window compares the file and closes.
            seen['longest'] = round(max([took for at, took in asked if at + took <= seen['begun']] or [5.]), 2)
            seen['longest_at_the_start'] = round(max([took for at, took in asked if at + took > seen['begun']] or [0.]), 2)


def main():
    work, folder, small = (Path(value).resolve() for value in sys.argv[1:4])
    import real_update
    from freevideo_engine import start_program
    seen = {}

    class Desk(real_update.Desk):
        def __init__(self, place):
            super().__init__(place)
            there = self.home / 'application' / start_program.given()['sha256'] / start_program.EXE
            there.parent.mkdir(parents=True)
            shutil.copyfile(small, there)           # as after a session of this version
            start_program._note(self.home, 'ok')
            threading.Thread(target=watch, args=(self.home, place / 'Temp', seen), daemon=True).start()
    real_update.Desk = Desk
    sys.argv[1:] = [str(work), str(folder)]
    code = real_update.main()
    seen['over'] = True
    since = seen.get('fetched', 0)
    print('UPDATE', json.dumps({key: round(value - since, 2) if key in ('fetched', 'unpacked', 'begun', 'window') else value for key, value in seen.items()}), flush=True)
    told = [('the update itself', code == 0), ('its files were there before it began', seen.get('unpacked', 1e9) < seen.get('begun', 0)),
            ('it unpacked none of its own', seen.get('own') == []), ('the old window went on answering', seen.get('longest', 5) < 1), ('its window came', 'window' in seen)]
    for text, good in told:
        print('PASS' if good else 'FAIL', text, flush=True)
    good = all(good for _, good in told)
    print('VERDICT: ' + ('PASS' if good else 'RED'), flush=True)
    return not good


if __name__ == '__main__':
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':         # it changes this source, and the desktop it opens FreeVideo on
        raise SystemExit('only on a computer of GitHub that is thrown away afterwards')
    earlier(sys.argv[2]) if sys.argv[1] == '--earlier' else sys.exit(main())
