"""Is a new icon drawn on the desktop, or only in its folder? Real Windows, a person's desktop session.

    python icon_drawn.py <FreeVideo source> <new work folder>

FreeVideo saves its link under a passing name and then renames it. In a packaging round the file was there, Explorer listed it, and the
desktop did not show it. Here links to Notepad are put on the desktop in several ways, one after the other, and each time the desktop's
own list of icons is read (desktop_items.ps1), for up to 25 s:

  direct     saved under its last name: the control. When this one is not drawn, nothing can be told
  renamed    saved, then renamed, and nobody is told: what FreeVideo 0.7.10 and earlier do
  +rename, +create, +update   the same, and Explorer is told by one kind of notice each: which one is needed
  product    what this source does, by its own code (desktop_shortcut._place)
  again      the same icon once more, for another program: it must stay, once

At the end the whole desktop is refreshed and read once more: an icon that shows only then was there and not drawn.
VERDICT: PASS (product and again are drawn), FAIL, or CANNOT TELL; exit code 0, 1, 2. The links stay: the computer is thrown away after."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

HERE, WAIT = Path(__file__).resolve().parent, 25


class CannotTell(Exception):
    pass


def drawn(work, count=[0]):
    count[0] += 1
    out = work / ('desktop %03d.json' % count[0])
    program = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    env = {key: value for key, value in os.environ.items() if key.upper() != 'PSMODULEPATH'}      # 5.1 cannot load the modules of 7
    done = subprocess.run([str(program), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(HERE / 'desktop_items.ps1'),
                           '-Result', str(out)], env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    if not out.is_file():
        raise CannotTell('the desktop was not read: %r' % done.stderr[-400:])
    row = json.loads(out.read_text(encoding='utf-8'))
    if not row['done']:
        raise CannotTell('the desktop was not read: ' + row['why'])
    return row['names']


def seen(work, name):
    """Seconds until the desktop shows it, or None; and how often it is there."""
    began = time.monotonic()
    while True:
        names = drawn(work)
        if name in names or time.monotonic() - began > WAIT:
            return (round(time.monotonic() - began, 1) if name in names else None), names.count(name)
        time.sleep(1)


def notice(event, first=None, second=None):
    call = ctypes.WinDLL('shell32').SHChangeNotify
    call.argtypes, call.restype = [wintypes.LONG, wintypes.UINT, ctypes.c_wchar_p, ctypes.c_wchar_p], None
    call(event, 0x3005 if first else 0x1000, first, second)


def main():
    source, work = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    work.mkdir(parents=True)
    sys.path.insert(0, str(source))
    from freevideo_engine import desktop_shortcut as d
    desktop, system = d.desktop_directory(), Path(os.environ['SystemRoot']) / 'System32'
    notepad = system / 'notepad.exe'
    # Its own programs: an icon that starts the same one would be taken for FreeVideo's, renamed by the person.
    one, other = work / 'one' / 'FreeVideo.exe', work / 'two' / 'FreeVideo.exe'
    for path in (one, other):
        path.parent.mkdir()
        shutil.copyfile(notepad, path)
    before = drawn(work)
    print('the desktop shows', before, flush=True)
    rows = {}

    def tell(way, name):
        rows[way] = seen(work, name)
        print('%-8s in the folder: %s, drawn: %s' % (way, (desktop / (name + '.lnk')).is_file(),
                                                    'no, not in %d s' % WAIT if rows[way][0] is None else 'after %s s, %d time(s)' % rows[way]), flush=True)

    def link(way, *event):
        name = 'Drawn ' + way.strip('+')
        path = desktop / (name + '.lnk')
        if way == 'direct':
            d.write_link(path, notepad, [], system, notepad)
        else:
            stage = desktop / ('Passing %s.lnk' % way.strip('+'))
            d.write_link(stage, notepad, [], system, notepad)
            os.replace(stage, path)
            if event:
                notice(event[0], str(stage if event[0] == 1 else path), str(path) if event[0] == 1 else None)
        tell(way, name)

    link('direct')
    if rows['direct'][0] is None:
        raise CannotTell('even a link saved under its last name is not drawn')
    link('renamed')
    for way, event in (('+rename', 1), ('+create', 2), ('+update', 0x2000)):
        link(way, event)
    if (desktop / 'FreeVideo.lnk').exists():
        raise CannotTell('there is a FreeVideo icon already')
    first = d._place(desktop, {}, one, [], one)
    tell('product', 'FreeVideo')
    second = d._place(desktop, first, other, [], other)
    tell('again', 'FreeVideo')
    if second['path'] != first['path'] or d.read_link_targets([second['path']]).get(second['path'], '').lower() != str(other).lower():
        raise CannotTell('the second time another icon was written: %s, %s' % (first, second))
    notice(0x8000000)          # SHCNE_ASSOCCHANGED: everything is drawn anew
    time.sleep(5)
    late = drawn(work)
    print('after a refresh the desktop shows', late, flush=True)
    hidden = [way for way, (after, _) in rows.items() if after is None]
    print('NOTE not drawn before the refresh:', hidden or 'none', flush=True)
    if 'renamed' not in hidden:
        print('NOTE renamed without a notice it is drawn here as well: this run does not show that the notice is needed', flush=True)
    return rows['product'][0] is not None and rows['again'] == (rows['again'][0], 1) and rows['again'][0] is not None


if __name__ == '__main__':
    try:
        good = main()
        print('VERDICT:', 'PASS' if good else 'FAIL', flush=True)
        sys.exit(0 if good else 1)
    except (CannotTell, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print('VERDICT: CANNOT TELL', type(error).__name__, error, flush=True)
        sys.exit(2)
