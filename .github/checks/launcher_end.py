"""launcher_end.py SOURCE_TREE WORK_FOLDER KIND...: does the launcher end as it should? (Windows)

The window of accel_window.py was now and then gone with an access violation after it had said all it had to say, in the check's own last
line, os._exit(0). The launcher does not end that way. Here the same window, every page of it visited, is ended in each of these ways, and
the exit code of every one is read:

read      closed, after the Models page has read the disk
reading   closed while the Models page still reads it, which is made slow for this: its thread is told to stop and not waited for
restart   ended by the launcher itself, as after an update and before another installation is opened
tray      ended by Exit in the menu of the icon beside the clock
cut       ended as the check did it before: what the others are compared with

The first four are opened by the launcher's own main(), which closes the window, lets it go and returns; Python ends by itself after it. KIND is one of
them with how often, as read=10. The code comes from a source tree and runs in python.exe, not in
the packaged program. What Windows wrote down of a program that crashed
is printed too, with the library it happened in.
The last line is VERDICT: PASS when each of the first four ended with 0 every time, FAIL when one did not, wherever it was, and CANNOT TELL
when this check could not walk its window, or an end with 0 was not the end it was meant to be (`missing`). A `cut` that crashes is no fault of the launcher: it is counted, and not judged."""
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

from accel_window import CUDNN, FASTEST, OPEN, WINDOW, Host, House, opened
from back_check import CannotTell

LEAVE = 'leave = window.close\n'
FROM_PACKAGE = "source.activate(Path(home), (source.read_manifest(source.io_path(bundle) / 'source-base.json'), source.io_path(bundle) / 'engine-source'))\n"
WAYS = {
    'read': """
click('navModels'); until(lambda: bridge.shelf.value.get('ready') and not bridge.shelf.value.get('recalled'), 'the list of the models'); pump(5)
print('the models were read before the end', file=sys.stderr, flush=True)
""" + LEAVE,
    'reading': """
from freevideo_engine import model_shelf
reading, view_ = [], model_shelf.view
def slow(root):
    reading.append(1)
    end = time.monotonic() + 30
    while time.monotonic() < end:
        for folder, _, names in os.walk(runs):
            for name in names[:20]:
                Path(folder, name).read_bytes()
                if time.monotonic() > end: break
    reading.pop()
    return view_(root)
model_shelf.view = slow
click('launcher') if item('launcher') else setattr(s, 'page', 'launcher'); pump(5)
click('navModels'); until(lambda: reading, 'the reading of the models'); pump(3)
def leave(window=window):
    print('closed while the models are read:', bool(reading), file=sys.stderr, flush=True)
    window.close()
""",
    'restart': """
def leave(s=s): s.closing = True
""",
    'tray': """
from PySide6.QtWidgets import QSystemTrayIcon
print('there is a place beside the clock:', QSystemTrayIcon.isSystemTrayAvailable(), file=sys.stderr, flush=True)
app.setQuitOnLastWindowClosed(False)
bridge.tray = bridge.make_tray(); bridge.tray.show(); window.hide(); pump(5)
leave = bridge.menu.actions()[-1].trigger
""",
}
AFTER = {'reading': "print('and still read after it:', bool(reading), file=sys.stderr, flush=True)\n"}
CLOSED = 'closed as the launcher closes; held by this check: nothing;'
SAID = {'read': ('the models were read before the end', CLOSED), 'restart': (CLOSED,), 'tray': (CLOSED,), 'cut': ('the page has ended',),
        'reading': ('closed while the models are read: True', CLOSED, 'and still read after it: True')}
CUT = """if bridge.acceleration is not None: bridge.acceleration.end()
print('the page has ended', file=sys.stderr, flush=True)
os._exit(0)
"""


def text(kind):
    assert WINDOW.count(LEAVE) == WINDOW.count(FROM_PACKAGE) == 1
    whole = WINDOW.replace(FROM_PACKAGE, '')
    return whole.replace(LEAVE, CUT) if kind == 'cut' else opened(whole.replace(LEAVE, WAYS[kind]), AFTER.get(kind, ''))


def ends(kind, times, version, work, address):
    """How many of them ended with 0."""
    houses = [House(work / ('%s %d' % (kind, number)), version, address) for number in range(min(4, times))]

    def some(at):
        good, house = 0, houses[at]
        for number in range(at, times, len(houses)):
            try:
                done = house.code(version, text(kind), house.engine, house.pictures, 'words', 'en', CUDNN, FASTEST)
                code, last = done.returncode, done.stderr
            except subprocess.TimeoutExpired:
                raise CannotTell('%s %d did not end at all' % (kind, number + 1)) from None
            shown = ' | '.join(last[-5000:].splitlines())
            if code and ('the walk stopped' in last or code == 1 and 'all is said' not in last):
                raise CannotTell('%s %d: its window could not be walked: %s' % (kind, number + 1, shown))
            if code:
                print('     %s %d of %d: exit code %d (0x%08X): %s' % (kind, number + 1, times, code, code & 0xffffffff, shown), flush=True)
            else:
                missing = [text for text in ('all is said', *SAID[kind]) if text not in last]
                if missing:
                    raise CannotTell('%s %d ended with 0, but this is missing: %s: %s' % (kind, number + 1, missing, shown))
                print('     %s %d: %s' % (kind, number + 1, ' | '.join(row for row in last.splitlines() if row.startswith(('closed', 'and still', 'the ', 'there is')))), flush=True)
            good += not code
        return good
    with ThreadPoolExecutor(len(houses)) as hands:
        return sum(hands.map(some, range(len(houses))))


def written_down(began):
    """The crashes in Windows' own list since then: program, library, code and place in it."""
    if os.name != 'nt':
        return
    ask = ("Get-WinEvent -FilterHashtable @{LogName='Application';Id=1000;StartTime=(Get-Date).AddSeconds(-%d)} -ErrorAction SilentlyContinue | "
           "ForEach-Object { '     ' + (($_.Message -split '\\r?\\n' | Select-Object -First 5) -join ' | ') }; exit 0" % (time.monotonic() - began + 5))
    done = subprocess.run(['powershell.exe', '-NoProfile', '-Command', ask], capture_output=True, text=True, encoding='utf-8', errors='replace')
    print("in Windows' own list of crashes:", *(done.stdout.splitlines() or ['none']), done.stderr.strip()[-500:], sep='\n', flush=True)


def tree(folder, work):
    """What accel_window takes for a package: the source of the launcher as it lies in the program."""
    bundle = work / 'bundle'
    shutil.copytree(folder, bundle / 'engine-source', ignore=lambda at, names: [name for name in names if name in ('.git', '.github', 'app_dist', 'docs')])
    return SimpleNamespace(bundle=bundle, folder=bundle, launcher=Path(sys.executable), name='source')


def main():
    kinds = [(kind, int(times or 1)) for kind, _, times in (one.partition('=') for one in sys.argv[3:])]
    if not kinds or not {kind for kind, _ in kinds} <= {*WAYS, 'cut'}:
        raise SystemExit(__doc__)
    work, began, bad, host = Path(sys.argv[2]).resolve(), time.monotonic(), [], Host()
    work.mkdir(parents=True)
    OPEN[0] = True
    version = tree(Path(sys.argv[1]).resolve(), work)
    try:
        for kind, times in kinds:
            since = time.monotonic()
            good = ends(kind, times, version, work, host.address)
            print('%s: %d of %d ended with 0 (%.0f s)' % (kind, good, times, time.monotonic() - since), flush=True)
            if good != times and kind != 'cut':
                bad.append(kind)
    except CannotTell as error:
        written_down(began)
        print('VERDICT: CANNOT TELL,', error, flush=True)
        return 2
    written_down(began)
    print('VERDICT:', 'FAIL' if bad else 'PASS', *bad, flush=True)
    return bool(bad)


if __name__ == '__main__':
    sys.exit(main())
