"""Is a new icon drawn on the desktop, or only in its folder? Real Windows, a person's desktop session.

    python icon_drawn.py <FreeVideo source> <new work folder>

FreeVideo saves its link under a passing name and then renames it. In a packaging round the file was there, Explorer listed it, and the
desktop did not show it. Here links to Notepad are put on the desktop in several ways, one after the other, and each time the desktop's
own list of icons is read (the names in Explorer's list window), for up to 25 s, and a picture of the screen is kept:

  direct     saved under its last name: the control. When this one is not drawn, nothing can be told
  renamed    saved, then renamed, and nobody is told: what FreeVideo 0.7.10 and earlier do
  +rename, +create, +update   the same, and Explorer is told by one kind of notice each: which one is needed
  product    what this source does, by its own code (desktop_shortcut._place)
  again      the same icon once more, for another program: it must stay, once

At the end the whole desktop is refreshed and read once more: an icon that shows only then was there and not drawn.
VERDICT: PASS (product and again are drawn), FAIL, or CANNOT TELL; exit code 0, 1, 2. The links stay: the computer is thrown away after."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

WAIT = 25


class CannotTell(Exception):
    pass


def desktop_list():
    """The window of Explorer that draws the desktop's icons."""
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.FindWindowExW.argtypes, user.FindWindowExW.restype = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR], wintypes.HWND
    for top in ('Progman', 'WorkerW'):
        window = user.FindWindowExW(None, None, top, None)
        while window:
            view = user.FindWindowExW(window, None, 'SHELLDLL_DefView', None)
            icons = view and user.FindWindowExW(view, None, 'SysListView32', None)
            if icons:
                return icons
            window = user.FindWindowExW(None, window, top, None)
    raise CannotTell('Explorer has no list of icons on the desktop')


class Item(ctypes.Structure):
    """LVITEMW"""
    _fields_ = [('mask', wintypes.UINT), ('item', ctypes.c_int), ('sub', ctypes.c_int), ('state', wintypes.UINT), ('states', wintypes.UINT),
                ('text', ctypes.c_void_p), ('length', ctypes.c_int), ('image', ctypes.c_int), ('param', wintypes.LPARAM), ('indent', ctypes.c_int),
                ('group', ctypes.c_int), ('columns', wintypes.UINT), ('order', ctypes.c_void_p), ('format', ctypes.c_void_p), ('groups', ctypes.c_int)]


def drawn():
    """The names of the icons the desktop has (LVM_GETITEMCOUNT, LVM_GETITEMTEXTW: the text is written in Explorer's memory and read there)."""
    user, kernel = ctypes.WinDLL('user32', use_last_error=True), ctypes.WinDLL('kernel32', use_last_error=True)
    ask = user.SendMessageTimeoutW
    ask.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
    ask.restype = ctypes.c_ssize_t
    window, answer = desktop_list(), ctypes.c_size_t()

    def say(message, first=0, second=0):
        if not ask(window, message, first, second, 2, 5000, ctypes.byref(answer)):
            raise CannotTell('the desktop does not answer (%d)' % ctypes.get_last_error())
        return answer.value
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    kernel.OpenProcess.argtypes, kernel.OpenProcess.restype = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE
    kernel.VirtualAllocEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
    kernel.VirtualAllocEx.restype = ctypes.c_void_p
    kernel.VirtualFreeEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
    for call in (kernel.WriteProcessMemory, kernel.ReadProcessMemory):
        call.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    owner = wintypes.DWORD()
    user.GetWindowThreadProcessId(window, ctypes.byref(owner))
    process = kernel.OpenProcess(0x38, False, owner.value)      # VM_OPERATION, VM_READ, VM_WRITE
    if not process:
        raise CannotTell('Explorer cannot be read (%d)' % ctypes.get_last_error())
    size, there = ctypes.sizeof(Item), None
    try:
        there = kernel.VirtualAllocEx(process, None, size + 1024, 0x3000, 4)
        if not there:
            raise CannotTell('Explorer cannot be read (%d)' % ctypes.get_last_error())
        names, count = [], say(0x1004)
        for number in range(count):
            item, text = Item(mask=1, item=number, text=there + size, length=511), ctypes.create_unicode_buffer(512)
            if not kernel.WriteProcessMemory(process, there, ctypes.byref(item), size, None):
                raise CannotTell('Explorer cannot be read (%d)' % ctypes.get_last_error())
            say(0x1073, number, there)
            if not kernel.ReadProcessMemory(process, there + size, text, 1022, None):
                raise CannotTell('Explorer cannot be read (%d)' % ctypes.get_last_error())
            names.append(text.value)
        return names
    finally:
        if there:
            kernel.VirtualFreeEx(process, there, 0, 0x8000)
        kernel.CloseHandle(process)


def picture(work, name):
    """The screen, beside the numbers: a person can look whether the count tells the truth."""
    out = str(work / 'screens' / (name + '.png')).replace("'", "''")
    words = ("Add-Type -AssemblyName System.Drawing, System.Windows.Forms; $b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds; "
             "$i = New-Object System.Drawing.Bitmap $b.Width, $b.Height; $g = [System.Drawing.Graphics]::FromImage($i); "
             "$g.CopyFromScreen($b.Location, [System.Drawing.Point]::Empty, $b.Size); $i.Save('%s')" % out)
    program = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    env = {key: value for key, value in os.environ.items() if key.upper() != 'PSMODULEPATH'}      # 5.1 cannot load the modules of 7
    done = subprocess.run([str(program), '-NoProfile', '-NonInteractive', '-Command', words], env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    if done.returncode:
        print('NOTE no picture of', name, done.stderr[-200:], flush=True)


def seen(work, way, name):
    """Seconds until the desktop shows it, or None; and how often it is there."""
    began = time.monotonic()
    while True:
        names = drawn()
        if name in names or time.monotonic() - began > WAIT:
            picture(work, way)
            return (round(time.monotonic() - began, 1) if name in names else None), names.count(name)
        time.sleep(1)


def notice(event, first=None, second=None):
    call = ctypes.WinDLL('shell32').SHChangeNotify
    call.argtypes, call.restype = [wintypes.LONG, wintypes.UINT, ctypes.c_wchar_p, ctypes.c_wchar_p], None
    call(event, 0x3005 if first else 0x1000, first, second)


def main():
    source, work = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    (work / 'screens').mkdir(parents=True)
    sys.path.insert(0, str(source))
    from freevideo_engine import desktop_shortcut as d
    desktop, system = d.desktop_directory(), Path(os.environ['SystemRoot']) / 'System32'
    notepad = system / 'notepad.exe'
    # Its own programs: an icon that starts the same one would be taken for FreeVideo's, renamed by the person.
    one, other = work / 'one' / 'FreeVideo.exe', work / 'two' / 'FreeVideo.exe'
    for path in (one, other):
        path.parent.mkdir()
        shutil.copyfile(notepad, path)
    picture(work, 'before')
    print('the desktop shows', drawn(), flush=True)
    rows = {}

    def tell(way, name):
        rows[way] = seen(work, way.strip('+'), name)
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
    print('after a refresh the desktop shows', drawn(), flush=True)
    picture(work, 'after a refresh')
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
