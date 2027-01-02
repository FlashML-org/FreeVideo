"""A durable, per-user shortcut: a Windows link, or a Linux desktop entry for the AppImage.

No shell scripts or registry writes.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

from .monitoring import save
from .long_paths import io_path, resolved, plain, plain_text, plain_error, plain_errors
from .system import windows


def read_build(path):
    """A launcher stamp, or an unknown identity for legacy/unreadable copies."""
    from .launcher_update import build_identity
    try:
        return build_identity(json.loads(io_path(path).read_text(encoding='utf-8')))
    except (OSError, ValueError, TypeError):
        return {}


def _newer_copy(target, current):
    from .release_notes import older
    return older(current or {}, read_build(Path(target).parent / 'launcher-build.json'))


def digest(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(chunk)
    return value.hexdigest()


PROGRAMS_READ = 'programs-read.json'      # in the installation's launcher folder
READ_AGAIN = 7 * 24 * 3600          # seconds after which a program is read whole once more, whatever it looks like
_programs = {}                      # what this process read: one look at the icons asks twice for each


def program_digest(engine, path, keep=True):
    """digest() of a whole FreeVideo program, which every start needs of the one that runs and of the copy the icon opens: one that is still
    the file it was is not read again for a week. Raises, like digest, where it cannot be read now. `keep`: may be written down."""
    def looks():
        held = Path(path).stat()
        return [held.st_size, held.st_mtime_ns, held.st_ino]
    record, name, seen, now = io_path(engine) / 'launcher' / PROGRAMS_READ, os.path.normcase(plain(path)), looks(), time.time()
    try:
        rows = json.loads(record.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        rows = {}
    rows = rows if isinstance(rows, dict) else {}

    def holds(row):
        return (isinstance(row, dict) and row.get('looks') == seen and isinstance(row.get('sha256'), str) and len(row['sha256']) == 64
                and isinstance(row.get('at'), (int, float)) and 0 <= now - row['at'] < READ_AGAIN)
    row = next((row for row in (rows.get(name), _programs.get(name)) if holds(row)), None)
    if row is None:
        row = dict(looks=seen, sha256=digest(path), at=now)
        if looks() != seen:
            return row['sha256']        # written meanwhile
        _programs[name] = row
    else:
        with Path(path).open('rb') as stream:
            stream.read(1)
    # (A folder whose name is not text, as Linux allows, cannot be written down.)
    if keep and rows.get(name) != row and name.encode('utf-8', 'ignore').decode() == name:
        try:
            save(record, dict({other: kept for other, kept in rows.items() if os.path.exists(io_path(other))}, **{name: row}))
        except OSError:
            pass            # read whole again next time
    return row['sha256']


def _shell_folder(csidl, what):
    import ctypes
    from ctypes import wintypes
    buffer = ctypes.create_unicode_buffer(32768)
    call = ctypes.WinDLL('shell32').SHGetFolderPathW
    call.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR]
    call.restype = ctypes.c_long
    if call(None, csidl | 0x8000, None, 0, buffer) != 0 or not buffer.value:  # CSIDL_FLAG_CREATE
        raise OSError('Windows could not locate your %s folder' % what)
    return Path(buffer.value)


def desktop_directory():
    return _shell_folder(0x10, 'desktop')  # CSIDL_DESKTOPDIRECTORY, redirected desktops included


def start_menu_directory():
    """Start menu Programs, where Windows search finds FreeVideo when the desktop has no shortcut."""
    return _shell_folder(0x02, 'Start menu')  # CSIDL_PROGRAMS


def tell_windows(stage, path):
    """Explorer hears of the link when it is saved, under its first name; the desktop it then did not draw the icon on
    showed nothing until it was refreshed. So it is told of the last name as well. Never a reason to fail."""
    try:
        import ctypes
        from ctypes import wintypes
        call = ctypes.WinDLL('shell32').SHChangeNotify
        call.argtypes = [wintypes.LONG, wintypes.UINT, ctypes.c_wchar_p, ctypes.c_wchar_p]
        call.restype = None
        here = 0x0005 | 0x3000  # SHCNF_PATHW, SHCNF_FLUSHNOWAIT
        for event, first, second in ((0x0001, stage, path),             # SHCNE_RENAMEITEM
                                     (0x0002, path, None),              # SHCNE_CREATE, when it never knew the first name
                                     (0x2000, path, None)):             # SHCNE_UPDATEITEM, when the same name starts another copy now
            if stage == path and event != 0x2000: continue      # no new name: only what it starts is another
            call(event, here, plain_text(str(first)), second and plain_text(str(second)))
    except (OSError, AttributeError, ValueError):
        pass


def start_instead(path, before, target):
    """An icon or pinned copy that starts `before` starts `target` from now on. Its name, place, key and everything else stay as they are,
    and a picture the person gave it too."""
    write_link(path, target, None, Path(target).parent, target, before=before)
    tell_windows(path, path)


def same_file_name(one, other):
    """Two ways Windows may write one path: with the variables of the system in it, in another case, with the long prefix."""
    return os.path.normcase(plain_text(os.path.expandvars(str(one)))) == os.path.normcase(plain_text(os.path.expandvars(str(other))))


def write_link(path, target, arguments, working_directory, icon, before=None):
    """Use IShellLinkW / IPersistFile, including Unicode and redirected desktops. `before`: the link is there and starts that; it is
    read first, and only what it starts is changed."""
    import ctypes as c
    class GUID(c.Structure):
        _fields_ = [('data', c.c_ubyte * 16)]
        def __init__(self, value):
            super().__init__()
            self.data[:] = uuid.UUID(value).bytes_le
    ole = c.WinDLL('ole32')
    ole.CoInitializeEx.argtypes = [c.c_void_p, c.c_uint32]; ole.CoInitializeEx.restype = c.c_long
    ole.CoUninitialize.argtypes = []; ole.CoUninitialize.restype = None
    ole.CoCreateInstance.argtypes = [c.POINTER(GUID), c.c_void_p, c.c_uint32, c.POINTER(GUID), c.POINTER(c.c_void_p)]
    ole.CoCreateInstance.restype = c.c_long
    initialized = ole.CoInitializeEx(None, 2)
    if initialized < 0 and initialized != -2147417850:  # Already initialized in another COM mode is usable.
        raise OSError('Windows shortcut initialization failed: 0x%08x' % (initialized & 0xffffffff))
    link, persist = c.c_void_p(), c.c_void_p()
    def checked(result):
        if result < 0:
            raise OSError('Windows shortcut failed: 0x%08x' % (result & 0xffffffff))
    def method(obj, index, types, *values):
        table = c.cast(obj, c.POINTER(c.POINTER(c.c_void_p))).contents
        result = c.WINFUNCTYPE(c.c_long, c.c_void_p, *types)(table[index])(obj, *values)
        checked(result)
    try:
        cls = GUID('00021401-0000-0000-c000-000000000046')
        iid = GUID('000214f9-0000-0000-c000-000000000046')
        checked(ole.CoCreateInstance(c.byref(cls), None, 1, c.byref(iid), c.byref(link)))
        persist_iid = GUID('0000010b-0000-0000-c000-000000000046')
        method(link, 0, [c.POINTER(GUID), c.POINTER(c.c_void_p)], c.byref(persist_iid), c.byref(persist))
        picture = True
        if before is not None:
            method(persist, 5, [c.c_wchar_p, c.c_uint32], str(path), 2)  # Load, to be read and written
            shown, number = c.create_unicode_buffer(32768), c.c_int()
            method(link, 16, [c.c_wchar_p, c.c_int, c.POINTER(c.c_int)], shown, len(shown), c.byref(number))
            picture = not shown.value or same_file_name(shown.value, before)
        method(link, 20, [c.c_wchar_p], str(target))
        method(link, 9, [c.c_wchar_p], str(working_directory))
        if picture:
            method(link, 17, [c.c_wchar_p, c.c_int], str(icon), 0)
        if before is None:
            method(link, 11, [c.c_wchar_p], subprocess.list2cmdline(arguments))
            method(link, 7, [c.c_wchar_p], 'FreeVideo')
        method(persist, 6, [c.c_wchar_p, c.c_int], str(path), 1)
    finally:
        if persist: method(persist, 2, [])
        if link: method(link, 2, [])
        if initialized >= 0: ole.CoUninitialize()


def read_link_targets(paths):
    """The programs Windows shortcuts start, keyed by shortcut; unreadable ones are skipped."""
    import ctypes as c
    class GUID(c.Structure):
        _fields_ = [('data', c.c_ubyte * 16)]
        def __init__(self, value):
            super().__init__()
            self.data[:] = uuid.UUID(value).bytes_le
    ole = c.WinDLL('ole32')
    ole.CoInitializeEx.argtypes = [c.c_void_p, c.c_uint32]; ole.CoInitializeEx.restype = c.c_long
    ole.CoUninitialize.argtypes = []; ole.CoUninitialize.restype = None
    ole.CoCreateInstance.argtypes = [c.POINTER(GUID), c.c_void_p, c.c_uint32, c.POINTER(GUID), c.POINTER(c.c_void_p)]
    ole.CoCreateInstance.restype = c.c_long
    initialized = ole.CoInitializeEx(None, 2)
    if initialized < 0 and initialized != -2147417850:
        raise OSError('Windows shortcut initialization failed: 0x%08x' % (initialized & 0xffffffff))
    def method(obj, index, types, *values):
        table = c.cast(obj, c.POINTER(c.POINTER(c.c_void_p))).contents
        result = c.WINFUNCTYPE(c.c_long, c.c_void_p, *types)(table[index])(obj, *values)
        if result < 0:
            raise OSError('Windows shortcut failed: 0x%08x' % (result & 0xffffffff))
    targets = {}
    try:
        cls = GUID('00021401-0000-0000-c000-000000000046')
        iid = GUID('000214f9-0000-0000-c000-000000000046')
        persist_iid = GUID('0000010b-0000-0000-c000-000000000046')
        for path in paths:
            link, persist = c.c_void_p(), c.c_void_p()
            try:
                if ole.CoCreateInstance(c.byref(cls), None, 1, c.byref(iid), c.byref(link)) < 0:
                    continue
                method(link, 0, [c.POINTER(GUID), c.POINTER(c.c_void_p)], c.byref(persist_iid), c.byref(persist))
                method(persist, 5, [c.c_wchar_p, c.c_uint32], str(path), 0)  # Load, read-only.
                buffer = c.create_unicode_buffer(32768)
                method(link, 3, [c.c_wchar_p, c.c_int, c.c_void_p, c.c_uint32], buffer, len(buffer), None, 0)
                if buffer.value:
                    targets[str(path)] = buffer.value
            except OSError:
                continue
            finally:
                if persist: method(persist, 2, [])
                if link: method(link, 2, [])
    finally:
        if initialized >= 0: ole.CoUninitialize()
    return targets


# IShellLinkW::SetPath fails (E_FAIL) for a target of MAX_PATH, 260 characters, or more.
LINK_PATH_LIMIT = 259


def copies_folder(engine, fingerprint):
    """Where the launcher copy behind the shortcut goes: in the installation, unless the path
    would be too long for a Windows shortcut, as in an offline installation in a deep folder."""
    parent = Path(os.path.abspath(engine)) / 'launcher/application'
    if len(str(parent / (fingerprint + '-' + 'f' * 8) / 'FreeVideo.exe')) <= LINK_PATH_LIMIT:
        return parent
    from .desktop_runtime import launcher_root
    return Path(os.path.abspath(launcher_root())) / 'application'


def _complete(engine, root, fingerprint, folder, keep):
    """A launcher copy the shortcut can start; one this account cannot read is not."""
    try:
        return (program_digest(engine, root / 'FreeVideo.exe', keep) == fingerprint
                and (not folder or (root / '_internal').is_dir()))
    except OSError:
        return False


@plain_errors
def launcher_target(engine, source, portable_root=None, *, prepare=True):
    if portable_root:
        target = io_path(portable_root) / 'FreeVideo.exe'
        if not target.is_file():
            raise FileNotFoundError('Bundle launcher is missing: ' + plain(target))
        target = Path(plain(target))
        return target, [], target
    if getattr(sys, 'frozen', False):
        try:
            executable = resolved(sys.executable)
            from .launcher_update import current_build
            identity = current_build() or {}
            folder = identity.get('packaging') == 'onedir'
            fingerprint = program_digest(engine, executable, prepare)
            parent = io_path(copies_folder(engine, fingerprint))
            for root in [parent / fingerprint, *sorted(parent.glob(fingerprint + '-*'))]:
                if _complete(engine, root, fingerprint, folder, prepare):
                    target = Path(plain(root / 'FreeVideo.exe'))
                    return target, [], target
            if not prepare:
                target = Path(plain(parent / fingerprint / 'FreeVideo.exe'))
                return target, [], target
            parent.mkdir(parents=True, exist_ok=True)
            # Not tempfile.mkdtemp: since Python 3.12.4 that folder admits only its owner, so a copy
            # made while running as administrator could not be opened from the shortcut afterwards.
            stage = parent / ('launcher-' + uuid.uuid4().hex)
            stage.mkdir()
            try:
                shutil.copy2(executable, stage / 'FreeVideo.exe')
                if folder:
                    shutil.copytree(executable.parent / '_internal', stage / '_internal')
                if digest(stage / 'FreeVideo.exe') != fingerprint:
                    raise OSError('Launcher changed while preparing the desktop shortcut; retry installation')
                if identity:
                    save(stage / 'launcher-build.json', identity)
                root = parent / fingerprint
                if os.path.lexists(root):
                    root = root.with_name(fingerprint + '-' + uuid.uuid4().hex[:8])
                stage.rename(root)
            finally:
                if stage.exists(): shutil.rmtree(stage, ignore_errors=True)  # Every start retries: no partial copies.
            target = Path(plain(root / 'FreeVideo.exe'))
            return target, [], target
        except (OSError, ValueError) as error:
            plain_error(error)
            raise
    python = resolved(sys.executable)
    if python.with_name('pythonw.exe').is_file():
        python = python.with_name('pythonw.exe')
    from .installed_entry import INSTALLED_ONLY
    code = INSTALLED_ONLY + "import runpy;sys.path.insert(0,sys.argv[1]);runpy.run_module('freevideo_engine.modern_launcher',run_name='__main__')"
    return Path(plain(python)), ['-c', code, plain(resolved(source))], Path(plain(source)) / 'freevideo_engine/assets/icon.ico'


def _same(first, second):
    return bool(first) and bool(second) and os.path.normcase(str(first)) == os.path.normcase(str(second))


@plain_errors
def _ours(path, entry, target):
    """A shortcut this or an earlier FreeVideo installation wrote, not one of the user's own.

    The recorded digest stops matching once Windows rewrites a link's tracking
    data in place, and a reinstall into another folder starts with no record.
    Either way the old link was kept as the user's own and a second shortcut
    added next to it, one of them starting a launcher that no longer exists.
    A link that starts a FreeVideo launcher copy, or names a FreeVideo.exe that
    is gone, is still ours; a user's own link to anything else is left alone.
    """
    if _same(entry.get('path'), path) and entry.get('sha256'):
        try:
            if digest(path) == entry['sha256']:
                return True
        except OSError:
            pass
    try:
        named = read_link_targets([path]).get(str(path))
    except (OSError, AttributeError, ValueError):
        return False  # Unreadable: treat it as the user's.
    if not named:
        return False
    named = Path(named)
    if _same(named, target) or _same(named, entry.get('target')):
        return True
    return named.name.lower() == 'freevideo.exe' and (
        not io_path(named).exists() or named.parent.parent.name.lower() in ('application', 'application.noindex'))


def _starts(path, target):
    try:
        return _same(read_link_targets([path]).get(str(path)), target)
    except (OSError, AttributeError, ValueError):
        return False


def _renamed(folder, entry, target):
    """This installation's link under a name the user chose; refresh it rather than add another."""
    links = [path for path in folder.glob('*.lnk') if not path.name.startswith('FreeVideo-')]
    try:
        named = read_link_targets(links)
    except (OSError, AttributeError, ValueError):
        return None
    copies = Path(target).parent.parent  # <engine>/launcher/application
    for path in links:
        found = named.get(str(path))
        if found and (_same(found, target) or _same(found, entry.get('target'))
                      or copies.name == 'application' and _same(Path(found).parent.parent, copies)
                      and Path(found).name.lower() == 'freevideo.exe'):
            return path
    return None


def _can_be_read(path):
    """Raises when it cannot: another program may have our own link open so that nobody else reads it. What it starts is not
    known then, and taking it for the user's own put a FreeVideo (2) next to it. That passes: the next start tries again."""
    with path.open('rb'):
        return True


def _link_path(folder, entry, target):
    """Select the managed link without changing it or preparing a launcher copy."""
    path = folder / 'FreeVideo.lnk'
    old = Path(entry['path']) if entry.get('path') else None
    if old is not None and old.parent == folder and old.is_file() and (_ours(old, entry, target) or _can_be_read(old) and _ours(old, entry, target)):
        path = old
    elif not (path.is_file() and _ours(path, entry, target)):
        path = _renamed(folder, entry, target) or path
        index = 2
        while path.name.startswith('FreeVideo') and path.exists() and not _ours(path, entry, target):
            path = folder / ('FreeVideo (%d).lnk' % index); index += 1
    return path


def _place(folder, entry, target, arguments, icon):
    """Write or refresh FreeVideo.lnk in one folder, keeping a user's own link of that name."""
    path = _link_path(folder, entry, target)
    if path.is_file():
        if (_same(entry.get('path'), path) and _same(entry.get('target'), target)
                and entry.get('arguments') == arguments and entry.get('sha256') == digest(path)):
            return dict(entry, status='present')
        if not arguments and _starts(path, target):
            # Renamed, given another icon or hotkey, or its tracking data rewritten by
            # Windows: it still starts this launcher, so keep it as it is and record it.
            return dict(status='present', path=str(path), target=str(target), arguments=arguments, sha256=digest(path))
    stage = folder / ('FreeVideo-' + uuid.uuid4().hex + '.lnk')
    try:
        try:
            write_link(stage, target, arguments, target.parent, icon)
        except OSError as error:
            text = str(error).lower()
            error.folder_refused = isinstance(error, PermissionError) or '0x80070005' in text or 'access is denied' in text
            raise
        os.replace(stage, path)     # refused while the older link is open somewhere: that passes, whatever its error number
        tell_windows(stage, path)
    finally:
        if stage.exists(): stage.unlink()
    return dict(status='created', path=str(path), target=str(target), arguments=arguments, sha256=digest(path))


def _denied(error):
    """Whether Windows let nothing new be written in the folder: only that lasts until the person allows it."""
    return getattr(error, 'folder_refused', False)


def _is_there(entry):
    """Whether the link this record is about is still in its folder."""
    try:
        return bool(entry.get('path')) and Path(entry['path']).is_file()
    except (OSError, TypeError, ValueError):
        return False


def _failure(error, menu_ready):
    """What the launcher says when the desktop refused the shortcut, in both languages."""
    text = str(error)
    denied = _denied(error)
    en = ['The desktop shortcut could not be created:']
    zh = ['桌面快捷方式没有创建成功：']
    if denied:
        # Controlled folder access (Windows Security) refuses unknown programs on the desktop.
        en.append('Windows did not allow FreeVideo to write to the desktop. If Controlled folder access is on in '
                  'Windows Security, allow FreeVideo there, then click Create desktop shortcut.')
        zh.append('Windows 不允许 FreeVideo 写入桌面。如果在“Windows 安全中心”里开启了“受控文件夹访问”，'
                  '请允许 FreeVideo，然后点击“创建桌面快捷方式”。')
    else:
        # The system's own words are the cause; the next step is the same button.
        cause = text.strip().rstrip('.。')
        en.append(cause + '. Click Create desktop shortcut to try again.')
        zh.append(cause + '。请点击“创建桌面快捷方式”重试。')
    if menu_ready:
        en.append('FreeVideo is in the Start menu.'); zh.append('开始菜单里可以找到 FreeVideo。')
    return ' '.join(en), ''.join(zh)


# --- Linux: the AppImage in the application menu and on the desktop ---------------

APP_ID = 'org.flashml.FreeVideo'
APPIMAGE_NAME = 'FreeVideo-Linux-x86_64.AppImage'


def desktop_quote(value):
    """Desktop Entry quoting: double quotes, with a backslash before \\, ", ` and $."""
    value = str(value).replace('%', '%%')
    if not any(c in value for c in ' \t\n"\'\\><~|&;$*?#()`'):
        return value
    return '"' + ''.join('\\' + c if c in '"`$\\' else c for c in value) + '"'


def _xdg(variable, fallback):
    value = os.environ.get(variable, '')
    return Path(value) if os.path.isabs(value) else fallback


def linux_desktop_directory():
    """The desktop folder the file manager shows (XDG_DESKTOP_DIR), which may be localized."""
    config = _xdg('XDG_CONFIG_HOME', Path.home() / '.config') / 'user-dirs.dirs'
    try:
        for line in config.read_text(encoding='utf-8').splitlines():
            if line.startswith('XDG_DESKTOP_DIR='):
                return Path(line.split('=', 1)[1].strip().strip('"').replace('$HOME', str(Path.home())))
    except OSError:
        pass
    return Path.home() / 'Desktop'


def appimage_target(engine, appimage):
    """A copy of the AppImage for the menu entry, wherever the download itself later goes."""
    fingerprint = program_digest(engine, appimage)
    parent = copies_folder(engine, fingerprint)
    for root in [parent / fingerprint, *sorted(parent.glob(fingerprint + '-*'))]:
        try:
            if program_digest(engine, root / APPIMAGE_NAME) == fingerprint and os.access(root / APPIMAGE_NAME, os.X_OK):
                return root / APPIMAGE_NAME
        except OSError:
            continue
    parent.mkdir(parents=True, exist_ok=True)
    stage = parent / ('launcher-' + uuid.uuid4().hex)
    stage.mkdir()
    try:
        shutil.copy2(appimage, stage / APPIMAGE_NAME)
        (stage / APPIMAGE_NAME).chmod(0o755)
        if digest(stage / APPIMAGE_NAME) != fingerprint:
            raise OSError('Launcher changed while preparing the desktop shortcut; retry installation')
        from .launcher_update import current_build
        identity = current_build()
        if identity:
            save(stage / 'launcher-build.json', identity)
        root = parent / fingerprint
        if os.path.lexists(root):
            root = root.with_name(fingerprint + '-' + uuid.uuid4().hex[:8])
        stage.rename(root)
    finally:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
    return root / APPIMAGE_NAME


def desktop_entry(target, icon, links=False):
    """links: the entry also opens freevideo:// links (Exec gets the link as %u; link_scheme)."""
    from .link_scheme import LINUX_TYPE
    return ('[Desktop Entry]\nType=Application\nName=FreeVideo\nComment=Install and open FreeVideo\n'
            'Comment[zh_CN]=安装并打开 FreeVideo\nExec=%s%s\nIcon=%s\nTerminal=false\n'
            'Categories=AudioVideo;Video;Graphics;\nStartupWMClass=FreeVideo\n%s'
            % (desktop_quote(target), ' %u' if links else '', icon, 'MimeType=%s;\n' % LINUX_TYPE if links else ''))


def desktop_entry_target(path):
    """Read the executable in a FreeVideo desktop entry, including quoted paths."""
    import re
    import shlex
    try:
        for line in Path(path).read_text(encoding='utf-8', errors='replace').splitlines():
            if line.startswith('Exec=') and 'FreeVideo' in line:
                command = line[5:].replace('%%', '%').lstrip()
                quoted = re.match(r'^"((?:\\.|[^"\\])*)"(?:\s|$)', command)
                if quoted:
                    # Desktop Entry quoting also escapes $ and ` inside double
                    # quotes; shlex leaves those backslashes in the filename.
                    return Path(re.sub(r'\\([\\"`$])', r'\1', quoted[1]))
                return Path(shlex.split(command)[0])
    except (OSError, ValueError, IndexError):
        pass
    return None


def _write_entry(path, content, *, trusted=False):
    """Write or repair our entry; a file of the same name that starts something else stays."""
    try:
        current = path.read_text(encoding='utf-8', errors='replace')
    except FileNotFoundError:
        current = None
    if current == content:
        return dict(status='present', path=str(path))
    if current is not None and not any(line.startswith('Exec=') and 'FreeVideo' in line for line in current.splitlines()):
        return dict(status='kept', path=str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name('.' + path.name + '.' + uuid.uuid4().hex[:8])
    temporary.write_text(content, encoding='utf-8')
    temporary.chmod(0o755)
    os.replace(temporary, path)
    if trusted and shutil.which('gio'):
        # GNOME asks before running a desktop launcher it has not been told to trust.
        from .linux_bundle import child_environment
        subprocess.run(['gio', 'set', str(path), 'metadata::trusted', 'true'], env=child_environment(),
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return dict(status='created', path=str(path))


def create_linux(engine):
    from .linux_bundle import appimage
    image = appimage()
    if image is None:
        return dict(status='not-applicable')  # Started from a checkout: ./setup.sh adds the freevideo command.
    engine = Path(engine)
    data = _xdg('XDG_DATA_HOME', Path.home() / '.local/share')
    desktop = linux_desktop_directory()
    from .launcher_update import current_build
    current = current_build()
    for path in (data / 'applications' / (APP_ID + '.desktop'), desktop / 'FreeVideo.desktop'):
        named = desktop_entry_target(path)
        if named is not None and _newer_copy(named, current):
            return dict(status='present', path=str(path), target=str(named))
    target = appimage_target(engine, image)
    icon = data / 'icons/hicolor/512x512/apps' / (APP_ID + '.png')
    source_icon = Path(__file__).parent / 'assets/icon.png'
    if not icon.is_file() or digest(icon) != digest(source_icon):
        icon.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_icon, icon)
    from . import link_scheme
    links = link_scheme.enabled()
    content = desktop_entry(target, icon, links=links)
    menu = _write_entry(data / 'applications' / (APP_ID + '.desktop'), content)
    if links and menu['status'] in ('created', 'present'):
        from .linux_bundle import child_environment
        try:
            link_scheme.register_linux(APP_ID + '.desktop', data / 'applications', environment=child_environment())
        except Exception as error:  # a link handler must never cost the shortcut
            _log_links(error)
    # A server has no desktop folder; never create one for it.
    result = (_write_entry(desktop / 'FreeVideo.desktop', content, trusted=True) if desktop.is_dir()
              else dict(status='not-applicable', path=str(desktop / 'FreeVideo.desktop')))
    result = dict(result, target=str(target), start_menu=menu)
    if result['status'] == 'not-applicable':
        result['status'] = menu['status']
    receipt = engine / 'launcher/desktop-shortcut.json'
    try:
        previous = json.loads(receipt.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        previous = None
    if result != previous:
        save(receipt, result)
    return result


# What is still to be said of an installation's desktop shortcut in this run of the launcher, which asks for it several times.
_to_say = {}


def said(engine):
    """The person closed the hint, or asked for the shortcut again."""
    _to_say.pop(str(Path(engine)), None)


@plain_errors
def create(engine, source, portable_root=None, *, asked=False):
    """`asked`: the person clicked Create desktop shortcut. A desktop Windows does not let FreeVideo write to is tried once,
    then only when asked: each try is refused again, and Windows Security may tell the person of each. The record says so
    (`desktop_failed`: 'denied', or 'other' for a cause that may pass, tried at every start). The answer's `say`: what the
    launcher tells the person, once: 'menu' (open it from the Start menu), 'folder' (from its folder: `target`), 'blocked'
    or 'again' after they asked; '' for nothing, as when an older icon of ours is still on the desktop."""
    if not windows():
        if sys.platform == 'darwin':
            from .macos_shortcut import create as create_mac
            return create_mac(engine)
        if sys.platform.startswith('linux'):
            return create_linux(engine)
        return dict(status='not-applicable')
    engine = Path(engine)
    receipt = io_path(engine) / 'launcher/desktop-shortcut.json'
    try:
        previous = json.loads(receipt.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        previous = {}
    if not isinstance(previous, dict):
        previous = {}
    recorded = {key: value for key, value in previous.items() if key not in ('start_menu', 'desktop_failed', 'desktop_error')}
    before = previous.get('desktop_failed')
    from .launcher_update import current_build
    current = current_build()
    if current:
        # Check both places before copying an EXE or writing either link/receipt.
        target, _, _ = launcher_target(engine, source, portable_root, prepare=False)
        for directory, entry in ((start_menu_directory, previous.get('start_menu') or {}),
                                 (desktop_directory, recorded)):
            try:
                path = _link_path(directory(), entry, target)
                named = read_link_targets([path]).get(str(path))
            except (OSError, AttributeError, ValueError):
                continue
            if named and _newer_copy(named, current):
                _register_links(named, [], current)
                return dict(status='present', path=str(path), target=str(named))
    target, arguments, icon = launcher_target(engine, source, portable_root)
    shown = target, icon
    if not arguments:
        from .start_program import front
        shown = (front(target),) * 2        # shows a window at once and opens that one. The Start menu and links never depend on it
    _register_links(target, arguments, current)
    # Each place on its own: a refused desktop must not cost the Start menu entry.
    try:
        menu = _place(start_menu_directory(), previous.get('start_menu') or {}, target, arguments, icon)
    except OSError as error:
        menu = dict(status='failed', error=str(error))
    ready = menu['status'] in ('created', 'present')
    if before == 'denied' and ready and not asked:
        result = dict(recorded, start_menu=menu, desktop_failed=before, desktop_error=previous.get('desktop_error'))
        if result != previous:
            save(receipt, result)
        return dict(status='refused', say=_to_say.get(str(engine), ''), target=str(target), start_menu=menu)
    try:
        desktop = _place(desktop_directory(), recorded, shown[0], arguments, shown[1])
    except OSError as error:
        en, zh = _failure(error, ready)
        # With no Start menu entry either, the desktop is still tried at every start.
        save(receipt, dict(recorded, start_menu=menu if ready else previous.get('start_menu') or {},
                           desktop_failed='denied' if ready and _denied(error) else 'other', desktop_error=str(error)))
        if asked:
            _to_say[str(engine)] = 'blocked' if _denied(error) else 'again'
        elif before is None and not _is_there(recorded):
            _to_say[str(engine)] = 'menu' if ready else 'folder'
        return dict(status='failed', say=_to_say.get(str(engine), ''), target=str(target), error=en, error_zh=zh, start_menu=menu)
    _to_say.pop(str(engine), None)
    result = dict(desktop, start_menu=menu)
    if result != previous:
        save(receipt, result)
    return result


def _register_links(target, arguments, current):
    """freevideo:// links start this launcher (Windows, the launcher executable only; never from a source checkout,
    whose start needs arguments). A failure is logged and never costs the shortcut."""
    from . import link_scheme
    if arguments:
        return None
    try:
        return link_scheme.register_windows(target, newer_copy=lambda named: _newer_copy(named, current))
    except Exception as error:
        _log_links(error)
        return None


def _log_links(error):
    try:
        from .launcher_session import log_error
        log_error('freevideo:// links were not registered: %s' % plain_text(str(error)))
    except Exception:
        pass


def create_after_install(engine, source, portable_root=None, *, asked=False):
    # An unwritable desktop must not undo a successful model installation.
    try:
        return create(engine, source, portable_root, asked=asked)
    except (OSError, ValueError) as error:
        # A shortcut failure is its own kind, with the same cause and next step as the shortcut button.
        en, zh = _failure(error, menu_ready=False)
        failed = dict(status='failed', kind='shortcut', error='Installed successfully. ' + en, error_zh='安装已完成。' + zh)
        if windows():
            # Neither link could be made: the program that runs is the one to open.
            say = _to_say[str(Path(engine))] = ('blocked' if _denied(error) else 'again') if asked else 'folder'
            failed.update(say=say, target=str(sys.executable))
        return failed
