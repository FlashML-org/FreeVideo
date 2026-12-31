"""Small Windows desktop helpers; no admin rights or persistent settings."""
from contextlib import contextmanager
import os
import sys
import threading
from .system import windows


def taskbar_identity():
    """Identify the launcher before creating windows, including source launches."""
    if windows():
        import ctypes
        function = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        function.argtypes = [ctypes.c_wchar_p]
        function.restype = ctypes.c_long
        function('FlashML.FreeVideo.Launcher')


def folder_opener():
    """The command that shows a folder in the file manager, or None when the system has none."""
    import shutil
    for name, extra in (('xdg-open', []), ('gio', ['open'])):
        found = shutil.which(name)
        if found:
            return [found] + extra
    return None


def _did_open(started, wait):
    """Whether the opener `started` opened something, as far as `wait` seconds tell: one that ends with an error in that time
    did not. One still running has the folder open (some file managers stay in it). `wait` 0 asks nothing."""
    if not wait:
        return True
    import subprocess
    try:
        return started.wait(wait) == 0
    except subprocess.TimeoutExpired:
        return True


def open_folder(folder, wait=0):
    """Show a folder in the file manager on Linux; False when no opener exists, it cannot start, or it fails within `wait` seconds."""
    import subprocess
    from .linux_bundle import child_environment
    command = folder_opener()
    if not command:
        return False
    try:
        started = subprocess.Popen(command + [str(folder)], env=child_environment(), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return False
    return _did_open(started, wait)


def reveal_file(path, wait=0):
    """Show `path` selected in this computer's file manager (Windows, Mac), or its folder elsewhere; False when that cannot
    be done, `wait` as in open_folder (Explorer's exit code says nothing, so it is not asked). Here, with the standard library only: the packaged launcher has no numpy and shows files too."""
    if sys.platform == 'darwin':
        import subprocess
        try:
            started = subprocess.Popen(['/usr/bin/open', '-R', str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            return False
        return _did_open(started, wait)
    if not windows():
        return open_folder(os.path.dirname(path), wait)
    import subprocess
    try:
        with external_python():
            # Windows' names cannot hold a quote, so the path needs no escaping inside one.
            subprocess.Popen('explorer.exe /select,"%s"' % os.path.normpath(path), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except OSError:
        return False
    return True


def open_security():
    """Open Windows Security where Controlled folder access is set, else its first page; False when neither opens."""
    if not windows():
        return False
    for page in ('windowsdefender://RansomwareProtection', 'windowsdefender:'):
        try:
            with external_python():
                os.startfile(page)
            return True
        except OSError:
            continue
    return False


def open_browser(url):
    """Use Windows' URL association directly and retain its actionable errors."""
    with external_python():
        if windows():
            import os
            os.startfile(url)
            return True
        from .linux_bundle import child_environment, frozen_linux
        if frozen_linux():
            # webbrowser would hand the launcher's own environment to the browser.
            import shutil
            import subprocess
            opener = shutil.which('xdg-open')
            if opener:
                command = [opener, url]
            else:
                # Without xdg-open, start the browser webbrowser would choose (gio open,
                # x-www-browser, firefox...) the same way.
                import webbrowser
                try:
                    browser = webbrowser.get()
                except webbrowser.Error:
                    return False
                command = [browser.name] + [arg.replace('%s', url) for arg in browser.args]
            try:
                subprocess.Popen(command, env=child_environment(), stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            except OSError:
                return False
            return True
        import webbrowser
        return webbrowser.open(url, new=2)


# The other ways to open FreeVideo's page when the system's own way did not (open_browser). The default browser's open
# command can be broken (a removed or damaged default browser): Windows then returns without error and no page opens.
# First a known browser started by its own program, then a Chromium-family browser as an app window with a profile of
# its own, which a browser process that hangs or a broken default profile does not affect.
ROUTES = ('browser', 'window')
# Windows registers each browser's program under App Paths whether or not it is the default (Edge is part of Windows 10
# and 11); the usual install folders cover a registration that is missing.
_WINDOWS_BROWSERS = {
    'edge': ('msedge.exe', ('Microsoft', 'Edge', 'Application', 'msedge.exe')),
    'chrome': ('chrome.exe', ('Google', 'Chrome', 'Application', 'chrome.exe')),
    'firefox': ('firefox.exe', ('Mozilla Firefox', 'firefox.exe')),
}
_LINUX_BROWSERS = {
    'chrome': ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser'),
    'edge': ('microsoft-edge', 'microsoft-edge-stable'),
    'firefox': ('firefox',),
}
_MAC_BROWSERS = {
    'chrome': '/Applications/Google Chrome.app',
    'edge': '/Applications/Microsoft Edge.app',
    'firefox': '/Applications/Firefox.app',
}
# The browser each way looks for, in order: any browser for the first, only Chromium-family ones (--app) for the window.
_ROUTE_BROWSERS = {'browser': ('edge', 'chrome', 'firefox'), 'window': ('edge', 'chrome')}


def browser_program(name):
    """The program Windows registers for browser `name` (App Paths), or None."""
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, 'Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\' + name) as key:
                value = winreg.QueryValue(key, None)
        except OSError:
            continue
        value = value.strip().strip('"')
        if value and os.path.isfile(value):
            return value
    return None


def _find_browser(kind):
    """The program (an .exe or command on Windows and Linux, an .app on macOS) of a browser kind, or None."""
    if windows():
        registered, folders = _WINDOWS_BROWSERS[kind]
        try:
            found = browser_program(registered)
        except (ImportError, OSError):
            found = None
        if found:
            return found
        for base in ('ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'):
            folder = os.environ.get(base)
            if folder:
                path = os.path.join(folder, *folders)
                if os.path.isfile(path):
                    return path
        return None
    if sys.platform == 'darwin':
        path = _MAC_BROWSERS[kind]
        return path if os.path.isdir(path) else None
    import shutil
    return next((found for found in map(shutil.which, _LINUX_BROWSERS[kind]) if found), None)


def _route_browsers(name):
    """The browsers of this way that are on this computer, in the order they are tried: (kind, program)."""
    return ((kind, found) for kind in _ROUTE_BROWSERS[name] for found in [_find_browser(kind)] if found)


def browser_routes():
    """The other ways to open a page this computer has a browser for, in the order they are tried."""
    return [name for name in ROUTES if any(_route_browsers(name))]


def _route_command(name, kind, program, url, profile):
    if name == 'browser':
        args = ['-new-window' if kind == 'firefox' else '--new-window', url]
    else:
        args = ['--app=' + url, '--user-data-dir=' + str(profile), '--no-first-run', '--no-default-browser-check']
    if sys.platform == 'darwin':
        # open -a hands the address to the running browser; an app window needs its own instance (-n) for its profile.
        return ['/usr/bin/open', '-a', program, url] if name == 'browser' else ['/usr/bin/open', '-na', program, '--args'] + args
    return [program] + args


def open_route(name, url, profile):
    """Open url another way (ROUTES): True when a browser was started, False when there is none or none could start.
    A browser that is there but does not start (one the computer's rules forbid) is passed over for the next."""
    import subprocess
    for kind, program in _route_browsers(name):
        try:
            with external_python():
                options = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if windows():
                    options['creationflags'] = (getattr(subprocess, 'DETACHED_PROCESS', 0x8)
                                                | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x200))
                    options['close_fds'] = True
                else:
                    options['start_new_session'] = True
                    if sys.platform.startswith('linux'):
                        from .linux_bundle import child_environment
                        options['env'] = child_environment()
                subprocess.Popen(_route_command(name, kind, program, url, profile), **options)
            return True
        except (OSError, ValueError, KeyError):
            continue
    return False


def _viewer_path(path, engine):
    """A text in an installation deeper than the viewer can open, named through that installation's short folder."""
    from . import launch_view
    from .long_paths import plain
    path = plain(path)
    try:
        # The file's own runtime first: it can be another one than the selected.
        view = launch_view.for_file(path) or (launch_view.for_engine(engine) if engine else launch_view.current())
    except OSError:
        return path  # No short folder can be made: the viewer gets the path as it is.
    return path if view is None else str(launch_view.value(path, view))


def open_text(path, *, engine=None):
    """Show a text file on this computer (a licence, the notices) in the system's text viewer."""
    path = str(path)
    with external_python():
        if windows():
            path = _viewer_path(path, engine)
            if path.lower().endswith('.txt'):
                import os
                os.startfile(path)
            else:
                # LICENSE has no program of its own; Notepad reads it.
                import subprocess
                subprocess.Popen(['notepad.exe', path])
            return True
        if sys.platform == 'darwin':
            import subprocess
            subprocess.Popen(['/usr/bin/open', '-t', path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            return True
    from pathlib import Path
    return open_browser(Path(path).as_uri())

def hidden_console():
    """Hide a console and keep it inheritable by native helper processes."""
    if not windows():
        return {}
    import subprocess
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 0
    return dict(startupinfo=info)


_DLL_LOCK = threading.Lock()
_DLL_USERS = 0
_DLL_PREVIOUS = None


@contextmanager
def external_python():
    """Keep PyInstaller's private DLL search directory out of external Python.

    The directory is process-wide and parallel source probes start several curl
    processes at once: clear it for the first user and restore it after the last,
    so overlapping callers cannot leave the launcher without its DLL directory.
    """
    global _DLL_USERS, _DLL_PREVIOUS
    if not (windows() and getattr(sys, 'frozen', False)):
        yield
        return
    import ctypes
    with _DLL_LOCK:
        if not _DLL_USERS:
            buffer = ctypes.create_unicode_buffer(32768)
            ctypes.windll.kernel32.GetDllDirectoryW(len(buffer), buffer)
            _DLL_PREVIOUS = buffer.value
            ctypes.windll.kernel32.SetDllDirectoryW(None)
        _DLL_USERS += 1
    try:
        yield
    finally:
        with _DLL_LOCK:
            _DLL_USERS -= 1
            if not _DLL_USERS:
                ctypes.windll.kernel32.SetDllDirectoryW(_DLL_PREVIOUS or None)


def work_area(window):
    left, top = 0, 0
    width, height = window.winfo_screenwidth(), window.winfo_screenheight()
    if windows():
        import ctypes
        from ctypes import wintypes
        rectangle = wintypes.RECT()
        function = ctypes.WinDLL('user32', use_last_error=True).SystemParametersInfoW
        function.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
        function.restype = wintypes.BOOL
        if function(0x30, 0, ctypes.byref(rectangle), 0):
            left, top = rectangle.left, rectangle.top
            width, height = rectangle.right-rectangle.left, rectangle.bottom-rectangle.top
    return left, top, width, height


def window_size(window):
    _, _, width, height = work_area(window)
    return min(width-40, max(680, int(width*.82))), min(height-60, max(600, int(height*.86)))
