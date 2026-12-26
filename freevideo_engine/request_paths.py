"""What a request may name, judged from its text alone: nothing here asks a disk or a network.

A route that turns part of a request into a path asks here first. Looking at a path (is it a file, what does it resolve
to) already opens it, and on Windows a path may name another computer, so the text is judged before the disk is asked.
"""
from pathlib import PurePosixPath, PureWindowsPath

from .long_paths import is_windows, plain

# Through the access proxy a device on the network reads the input folder only in FreeVideo's own folders: the input
# folder itself and any other folder there may hold the user's own pictures.
INPUT_FOLDERS = ('freevideo', 'freevideo-image', 'freevideo-image-ref', 'freevideo-draft')


def relative(name):
    """Whether `name` names something below the folder it is joined to: no drive, no network share, no root, no '..',
    read by both systems' rules on every computer; on Windows no ':' either (a file's other stream)."""
    if not isinstance(name, str) or not name or '\0' in name or (is_windows() and ':' in name):
        return False
    windows = PureWindowsPath(name)
    return bool(windows.parts) and not (windows.drive or windows.root or '..' in windows.parts or '..' in PurePosixPath(name).parts)


def on_network(value, *, windows=None):
    """Whether a folder's text names a place on another computer (a Windows network path) or a device."""
    if not (is_windows() if windows is None else windows):
        return False
    return plain(str(value).strip(), windows=True).replace('/', '\\').startswith(('\\\\', '\\??\\'))


def same_text(left, right, *, windows=None):
    """Whether two folder texts are the same folder as written: letter case and separators do not count on Windows."""
    import ntpath
    windows = is_windows() if windows is None else windows
    if not windows:
        return str(PurePosixPath(str(left))) == str(PurePosixPath(str(right)))
    return ntpath.normcase(ntpath.normpath(plain(str(left).strip(), windows=True))) == ntpath.normcase(
        ntpath.normpath(plain(str(right).strip(), windows=True)))


def own_input(name):
    """Whether `name`, below the input folder, is in one of FreeVideo's own folders there."""
    parts = [part for part in str(name).replace('\\', '/').split('/') if part not in ('', '.')]
    return len(parts) > 1 and '..' not in parts and parts[0] in INPUT_FOLDERS


def playlist(head):
    """Whether a media file that begins with these bytes holds no picture or sound itself, only the names of other files
    to play: what it names was never chosen by the person."""
    return head.startswith((b'#EXTM3U', b'ffconcat'))
