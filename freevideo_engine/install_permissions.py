"""Give a folder of FreeVideo's own installation the permissions of the folder it is in (Windows only).

A folder made by tempfile.mkdtemp (Python 3.12.4 and later) admits only its owner, and a folder moved
within a drive keeps the permissions it was given where it was made instead of taking those of its new
place. Files set up in the temporary folder and then moved into the installation can therefore be
refused later to the account that runs FreeVideo, for example after an installation made as
administrator. `icacls <folder> /reset` gives that folder back the permissions the installation hands
down, and what is inside it, which inherits from it, follows (Windows passes the change on).

Only the one folder named is changed, strictly inside the given root, never the root itself, anything
outside it, or a link or junction; icacls is never asked to walk the folder (/T would follow junctions
and links inside it out of the installation). Nothing happens on other systems.
"""
import ntpath
import os
import stat
import subprocess
import sys
from pathlib import Path

from .system import windows

RESET_SECONDS = 300
DENIED_WINERROR = 5


def denied(error):
    """A refusal to read, not a file in use (Windows error 32 is a PermissionError too) or a missing file."""
    code = getattr(error, 'winerror', None)
    return code == DENIED_WINERROR or (code is None and isinstance(error, PermissionError))


def _normal(path):
    value = os.fspath(path)
    if value.startswith('\\\\?\\'):
        value = '\\\\' + value[8:] if value[4:8].upper() == 'UNC\\' else value[4:]
    return os.path.normcase(os.path.realpath(value))


def contained(folder, root):
    """Whether folder lies strictly inside root once links are followed (a junction out of it is not)."""
    try:
        inner, outer = _normal(folder), _normal(root)
        return inner != outer and os.path.commonpath([inner, outer]) == outer
    except (OSError, ValueError, TypeError):
        return False


def _reparse(path):
    """A symbolic link, junction or other reparse point itself (not what it points to), or not known not to be one."""
    path = Path(path)
    try:
        if path.is_symlink() or getattr(path, 'is_junction', lambda: False)():
            return True
        attributes = getattr(path.stat(follow_symlinks=False), 'st_file_attributes', 0)
    except OSError:
        return True                         # cannot be looked at: not known to be safe
    return bool(attributes & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))


def _named_safely(folder):
    """Whether folder, as given and as resolved, is a plain folder (icacls would change a link's target)."""
    return not _reparse(folder) and not _reparse(_normal(folder))


def refused_folder(folders):
    """The first of folders (the ones FreeVideo moves into place, outermost first) that this process may not list: one
    moved in with an owner-only ACL, whose files inherit from it. None when each can be listed or is missing."""
    for folder in folders:
        try:
            with os.scandir(folder):
                pass
        except OSError as error:
            if denied(error):
                return Path(folder)
    return None


def _icacls():
    system = os.environ.get('SystemRoot') or os.environ.get('WINDIR') or 'C:\\Windows'
    return ntpath.join(system, 'System32', 'icacls.exe')


def _log(text):
    # Kept in the worker's log for reports; the words avoid those the failure summary reads as a refusal.
    print('Installation folder permissions ' + text, file=sys.stderr, flush=True)


def reset_arguments(target):
    """icacls's arguments: give target itself the permissions handed down (no /T: icacls would follow junctions and
    links inside it), quietly; /L acts on a link itself, should target be swapped for one after it was checked. The
    long-path form, for a folder deeper than 260 characters."""
    from .long_paths import extended
    return [extended(target, windows=True), '/reset', '/C', '/Q', '/L']


def _icacls_reset(target, **options):
    """Run icacls /reset on target; True when it exited with 0 (which proves nothing: without the right to change
    the permissions it also exits with 0, so callers look at the files again)."""
    from . import subprocess_output
    try:
        result = subprocess_output.run_external(
            [_icacls(), *reset_arguments(target)], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=RESET_SECONDS, **options)
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def reset(folder, root, *, reason=''):
    """Let folder take the permissions root hands down (what is inside it follows). True when icacls exited with 0.

    Refuses (False, nothing run) for a folder that is not strictly inside root, that is a link or junction itself,
    and on other systems."""
    if not contained(folder, root) or not windows():
        return False
    from .windows_ux import hidden_console
    target = _normal(folder)
    if not _named_safely(folder):
        _log('left as they are: %s is a link' % os.path.basename(target))
        return False
    ok = _icacls_reset(target, **hidden_console())
    _log('reset%s: %s (%s)' % (' after ' + reason if reason else '', os.path.basename(target), 'done' if ok else 'incomplete'))
    return ok


ERROR_CANCELLED = 1223  # the person chose No in the Windows prompt


# Where the repair the page started stands, for its key's busy words (GET /freevideo/install/permissions): 'asking'
# while the Windows prompt is up, 'resetting' once it was allowed, '' otherwise.
_progress = ''


def progress():
    return _progress


def _stage(value):
    global _progress
    _progress = value


def repair(folder, root):
    """Ask Windows, through its own prompt, to run icacls with administrator rights on folder, so that it takes the
    permissions root hands down. Started only by the person's Continue on the failure card (the engine route below):
    one prompt for each Continue, never from a worker, a probe or a command line.

    What runs with those rights is Windows's own icacls.exe from the system folder, never this installation's
    Python or files (they can be changed without administrator rights), on that one folder only (no /T: nothing in it
    is walked or followed; /L: a link put in its place after the check is changed itself, not what it points to). Before the prompt, without those rights: the folder must be strictly inside root and not
    be a link or junction itself.

    The answer is 'done' when icacls ran to the end (its exit code proves nothing; the caller reads again),
    'declined', 'refused' (not strictly inside root, or a link) or 'failed'."""
    if not contained(folder, root):
        return 'refused'
    if not windows():
        return 'failed'
    target = _normal(folder)
    if not _named_safely(folder):
        _log('left as they are: %s is a link' % os.path.basename(target))
        return 'refused'
    _stage('asking')
    try:
        outcome = _run_elevated(target, allowed=lambda: _stage('resetting'))
    except (OSError, AttributeError, ValueError, TypeError):
        outcome = 'failed'  # the prompt could not be brought up (no desktop, a missing system library)
    finally:
        _stage('')
    _log('reset with administrator rights: %s (%s)' % (os.path.basename(target), outcome))
    return outcome


def _run_elevated(folder, allowed=lambda: None):
    """Run the system's icacls.exe on folder through the Windows prompt, hidden, and wait: 'done' (it ran to the
    end), 'declined' or 'failed'. `allowed` is called once the person allowed it (the prompt returns only then)."""
    import ctypes
    from ctypes import wintypes

    class ShellExecuteInfo(ctypes.Structure):
        _fields_ = [('cbSize', wintypes.DWORD), ('fMask', wintypes.ULONG), ('hwnd', wintypes.HWND),
                    ('lpVerb', wintypes.LPCWSTR), ('lpFile', wintypes.LPCWSTR), ('lpParameters', wintypes.LPCWSTR),
                    ('lpDirectory', wintypes.LPCWSTR), ('nShow', ctypes.c_int), ('hInstApp', wintypes.HINSTANCE),
                    ('lpIDList', ctypes.c_void_p), ('lpClass', wintypes.LPCWSTR), ('hkeyClass', wintypes.HKEY),
                    ('dwHotKey', wintypes.DWORD), ('hIconOrMonitor', wintypes.HANDLE), ('hProcess', wintypes.HANDLE)]
    shell32 = ctypes.WinDLL('shell32', use_last_error=True)
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(ShellExecuteInfo)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.GetSystemDirectoryW.argtypes = [wintypes.LPWSTR, wintypes.UINT]
    kernel32.GetSystemDirectoryW.restype = wintypes.UINT
    # The system folder as Windows knows it, not as this process's environment says (%SystemRoot% can be set).
    system = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
    length = kernel32.GetSystemDirectoryW(system, wintypes.MAX_PATH)
    if not 0 < length < wintypes.MAX_PATH:
        return 'failed'
    program = os.path.join(system.value, 'icacls.exe')
    # SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC | SEE_MASK_FLAG_NO_UI; SW_HIDE.
    info = ShellExecuteInfo(cbSize=ctypes.sizeof(ShellExecuteInfo), fMask=0x40 | 0x100 | 0x400, lpVerb='runas',
                            lpFile=program, lpParameters=subprocess.list2cmdline(reset_arguments(folder)),
                            lpDirectory=system.value, nShow=0)
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        return 'declined' if ctypes.get_last_error() == ERROR_CANCELLED else 'failed'
    if not info.hProcess:
        return 'failed'
    allowed()
    try:
        return 'done' if kernel32.WaitForSingleObject(info.hProcess, (RESET_SECONDS + 30) * 1000) == 0 else 'failed'
    finally:
        kernel32.CloseHandle(info.hProcess)


def add_routes(routes, repair_model_code):
    """POST /freevideo/install/permissions: the card's Continue, answered when the repair ended. No folder is sent: the
    engine repairs only its own model-code folder. A page of another site cannot send the custom header without the
    browser's pre-check, and one forwarded from another device (LAN access) is refused. One at a time: a second
    request while a prompt waits is answered 'busy' and brings up no prompt. GET: how far the repair is (progress()),
    for the busy key; it says nothing else."""
    import asyncio
    import threading
    from aiohttp import web
    from .comfy_monitor import from_this_machine
    one = threading.Lock()  # one Windows prompt at a time: a second Continue while one waits is answered 'busy'

    @routes.get('/freevideo/install/permissions')
    async def install_permissions_progress(request):
        # Read while the POST below waits: whether the Windows prompt is still up or the folder is being reset.
        return web.json_response({'progress': progress()}, headers={'Cache-Control': 'no-store'})

    @routes.post('/freevideo/install/permissions')
    async def install_permissions(request):
        # Only the page on this computer, where the person sees the prompt (not another device through LAN access).
        if not from_this_machine(request) or request.headers.get('X-FreeVideo-Library') != '1':
            raise web.HTTPForbidden(text='Repair from the FreeVideo page on this computer')
        if not one.acquire(blocking=False):
            return web.json_response({'state': 'busy'}, headers={'Cache-Control': 'no-store'})
        try:
            state = await asyncio.to_thread(repair_model_code)
        except (OSError, RuntimeError, ValueError):
            state = 'failed'
        finally:
            one.release()
        return web.json_response({'state': state}, headers={'Cache-Control': 'no-store'})


def register():
    from . import host
    from .paths import repair_model_code_permissions
    server = host.server()
    if server is None or getattr(server, '_freevideo_install_permissions', False):
        return
    server._freevideo_install_permissions = True
    add_routes(server.routes, repair_model_code_permissions)
