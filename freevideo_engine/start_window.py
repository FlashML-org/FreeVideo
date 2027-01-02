"""The small window a double click on FreeVideo.exe shows before the launcher's own. (Windows)

It is drawn by the program that unpacks FreeVideo, before there is a Python (scripts/start_window/start_window.c), and its number
is in FREEVIDEO_START_WINDOW. From here it is told that the launcher's window is drawn, or what went wrong before that. Standard
library only: the entry point uses it when the launcher itself could not load. Nothing of it may stop a start.
"""
import os
from pathlib import Path
import sys

VARIABLE = 'FREEVIDEO_START_WINDOW'
FILE = 'start-window.txt'           # the language chosen in FreeVideo, for the next start
WM_COPYDATA, OPENED = 0x4A, 0x8001
FAILURE, NAME = 1, 2                # as start_window.c has them

# What it says: (English, Chinese). scripts/start_window.py puts the words of every language into the program.
WORDS = (
    ('Opening…', '正在打开…'),
    ('Taking longer than usual, still opening', '比平时久一些，仍在打开'),
    ('FreeVideo could not open', 'FreeVideo 未能打开'),
    ('The system drive is full. Free some space, then try again.', '系统盘空间不足。请清理出一些空间后重试。'),
    ('This Windows account cannot read or write the FreeVideo folder.', '当前的 Windows 账号不能读写 FreeVideo 的文件夹。'),
    ('Some FreeVideo program files are missing. Install it again; models and videos are kept.', 'FreeVideo 的程序文件不完整。请重新安装，模型和视频都会保留。'),
    ('This file is only used by FreeVideo itself. Opening it does not install or start FreeVideo.', '这个文件由 FreeVideo 自己使用，双击它不会安装或打开 FreeVideo。'),
    ('FreeVideo stopped while starting. Export the report.', '启动时出错，请导出报告。'),
    ('Try again', '重试'),
    ('Export report', '导出报告'),
    ('Exported', '已导出'),
    ('Report a problem', '提交问题'),
    ('Close', '关闭'),
    ('Download FreeVideo.exe', '请下载 FreeVideo.exe'),         # one that was downloaded by hand: what to do comes first, it is no failure
    ('Open releases page', '打开发布页'),
)
_window = []


def take():
    """Its number, out of the environment: programs started from here are not to have it. None when there is none."""
    value = os.environ.pop(VARIABLE, None)
    if value and value.isdecimal() and sys.platform == 'win32':
        _window[:] = [int(value)]
    return _window[0] if _window else None


def _user():
    import ctypes
    from ctypes import wintypes
    user = ctypes.WinDLL('user32')
    user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_void_p, wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
    return user


def opened():
    """The launcher's window, or a question of its own, is on the screen: the small one goes. Only the first time counts."""
    window = take()
    if window is None:
        return False
    try:
        return bool(_user().PostMessageW(window, OPENED, 0, 0))
    except (OSError, AttributeError):
        return False


def _say(kind, text):
    window = take()
    if window is None:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class Said(ctypes.Structure):
            _fields_ = [('kind', ctypes.c_size_t), ('size', wintypes.DWORD), ('text', ctypes.c_wchar_p)]
        said, reply = Said(kind, (len(text.encode('utf-16-le')) // 2 + 1) * 2, text), ctypes.c_size_t()
        return bool(_user().SendMessageTimeoutW(window, WM_COPYDATA, 0, ctypes.byref(said), 2, 2000, ctypes.byref(reply))) and reply.value == 1
    except (OSError, AttributeError):
        return False


def answers_on(name):
    """The name the open launcher answers on: a later double click of the same file asks it at once, without unpacking itself."""
    return _say(NAME, name)


def cause(error, folder):
    """'full', 'rights', 'missing' or '': only what the error itself says for certain. `folder`: the launcher's own."""
    import errno
    if isinstance(error, ImportError):
        # Everything the program imports is in the program: what is not there has gone. One of its files that is there and cannot be loaded is not this.
        return 'missing' if isinstance(error, ModuleNotFoundError) and getattr(sys, 'frozen', False) else ''
    if not isinstance(error, OSError):
        return ''
    if error.errno == errno.ENOSPC or getattr(error, 'winerror', None) in (39, 112):
        return 'full' if _on_system_drive(error.filename or folder) else ''
    place = os.path.normcase(os.path.abspath(str(error.filename))) if isinstance(error.filename, (str, os.PathLike)) else ''
    if isinstance(error, PermissionError) and getattr(error, 'winerror', None) != 32:       # 32: another program has it open
        own = os.path.normcase(os.path.abspath(str(folder)))
        return 'rights' if place == own or place.startswith(own.rstrip('\\/') + os.sep) else ''
    if isinstance(error, FileNotFoundError) and getattr(sys, '_MEIPASS', None):
        return 'missing' if place.startswith(os.path.normcase(os.path.abspath(sys._MEIPASS)).rstrip('\\/') + os.sep) else ''
    return ''


def _on_system_drive(path):
    drive = os.path.splitdrive(os.path.abspath(str(path)))[0].lower()
    return drive == os.environ.get('SystemDrive', 'C:').lower()


def failed(found, file, address):
    """Whether the small window says it now: what was found (cause), with a key for the file about it and one for where to report it."""
    return _say(FAILURE, '\n'.join(str(part or '').replace('\n', ' ') for part in (found, file, address)))


def remember(root, language):
    """Keep the language for the next start; written only when it is another one."""
    path, text = Path(root) / FILE, language + '\n'
    try:
        if path.is_file() and path.read_text(encoding='utf-8') == text:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    except (OSError, ValueError):
        pass
