"""What a person sees when FreeVideo fails before its window opens.

Standard library only: the entry points call this when the launcher itself could not load, so nothing it
uses may be the part that failed. The traceback goes to startup-error.txt, with local folders removed, never into the
message box.
"""
import os
from pathlib import Path
import re
import sys
import tempfile
import traceback

FILE = 'startup-error.txt'
ISSUES = 'https://github.com/FlashML-org/FreeVideo/issues/new'
TITLE = 'FreeVideo'


def launcher_folder():
    """The packaged launcher's own folder (desktop_runtime.launcher_root), without importing the engine."""
    if os.environ.get('FREEVIDEO_LAUNCHER_HOME'):
        return Path(os.environ['FREEVIDEO_LAUNCHER_HOME'])
    if sys.platform == 'darwin':
        return Path.home() / 'Library/Application Support/FreeVideo/launcher'
    return Path(os.environ.get('LOCALAPPDATA') or str(Path.home())) / 'FreeVideo-launcher'


def private(detail):
    """The traceback as the file a person attaches to a public issue holds it: source file names and line numbers stay,
    folders (with the account and installation folder names), sign-ins and addresses of mail do not."""
    try:
        home = str(Path.home())
    except (RuntimeError, OSError, KeyError):
        home = ''
    try:
        # Imported here: the engine may be the part that failed.
        from . import long_paths
        detail = re.sub(r'(?i)((?:https?|socks[45]?[ah]?)://)[^\s/\x27\x22]+@', r'\1<REDACTED>@', detail)
        detail = long_paths.AUTHORIZATION.sub(r'\1\2\3<REDACTED>', detail)
        detail = long_paths.EMAIL.sub('<REDACTED>', detail)
        return long_paths.ABSOLUTE_PATH.sub(long_paths.path_match, detail)
    except Exception:
        return detail.replace(home, '~').replace(home.replace('\\', '\\\\'), '~') if len(home) > 1 else detail


def save(detail, folder):
    """Write the traceback to the first folder that takes it; None when none does."""
    for place in (Path(folder), Path(tempfile.gettempdir())):
        try:
            place.mkdir(parents=True, exist_ok=True)
            path = place / FILE
            path.write_text(private(detail), encoding='utf-8')
            return path
        except OSError:
            continue
    return None


def name_of(error):
    """'ImportError', 'PermissionError 13', 'WinError 32', or '' without an error: never its text, which can hold a path.
    (failure_details.error_name says the same, but the engine may be the part that failed.)"""
    if error is None:
        return ''
    if type(getattr(error, 'winerror', None)) is int:
        return 'WinError %d' % error.winerror
    if type(getattr(error, 'sqlite_errorname', None)) is str:
        return '%s %s' % (type(error).__name__, error.sqlite_errorname)
    number = getattr(error, 'errno', None) if isinstance(error, OSError) else None
    return type(error).__name__ + (' %d' % number if type(number) is int else '')


def message(path, name=''):
    """The short text for the person, in Chinese and English: what happened, where the details are, where to report, and
    the error's name on a line of its own: a person whose FreeVideo does not open has nowhere else to look."""
    if path:
        where = '错误详情已保存到：\nThe details were saved to:\n' + str(path)
        report = '请在下面的地址提交问题，并附上这个文件：\nPlease report the problem here and attach the file:\n'
    else:
        # Nothing to attach: only where to report.
        where = '错误详情未能保存。\nThe details could not be saved.'
        report = '请在下面的地址提交问题：\nPlease report the problem here:\n'
    return 'FreeVideo 未能启动。\nFreeVideo could not start.\n\n' + where + '\n\n' + report + ISSUES + ('\n\n' + name if name else '')


def in_start_window(path, name, folder):
    """Whether the small window of this start says it, with its two keys (start_window.py)."""
    try:
        from urllib.parse import urlencode
        from . import start_window
        return start_window.failed(start_window.cause(sys.exc_info()[1], folder), path, ISSUES + '?' + urlencode(dict(title='FreeVideo could not start' + (': ' + name if name else ''))))
    except Exception:
        return False


def unpack_again():
    """Where this start used files an earlier one unpacked, FreeVideo is opened with its own instead; whether it is."""
    try:
        from . import start_program
        start_program.forget()
        return start_program.open_anew()
    except Exception:
        return False


def report(folder, detail=None):
    """Save the current exception's traceback and tell the person; returns the file it was saved to. FreeVideo.exe /S runs
    without a person: a message would hold it for ever, its exit code and the saved file say it."""
    name = name_of(sys.exc_info()[1])
    show = not any(word.lower() == '/s' for word in sys.argv[1:])
    detail = detail if detail is not None else traceback.format_exc()
    path = save(detail, folder)
    text = message(path, name)
    if show and unpack_again():
        return path
    if sys.stderr is not None:
        # A console shows the whole traceback; the short text comes last, where the person looks.
        sys.stderr.write(detail + '\n' + text + '\n')
    elif show and sys.platform == 'win32' and not in_start_window(path, name, folder):
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x10)
    return path
