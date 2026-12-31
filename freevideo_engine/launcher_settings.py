"""Durable launcher preferences, independent of an EXE's unpack directory."""
from contextlib import ExitStack, contextmanager
import json
import os
import re
from pathlib import Path
import shutil
import sys
import time

from . import shared_file
from .monitoring import save as _save
from .long_paths import io_path, plain_data

TEXT = ('comfy', 'destination', 'engine', 'models', 'python', 'url', 'language', 'offline_runtime')
SELECTION = ('root', 'engine', 'source', 'python', 'url')
ARCHIVE = ('path', 'bytes', 'mtime_ns', 'kind', 'root')
ARCHIVE_IDENTITY = ('path', 'bytes', 'mtime_ns')
# What may come from another computer through a Documents folder both share (OneDrive, iCloud Drive). Everything else is
# a folder, an address or a choice about the files of one computer.
TRAVELS = ('language', 'auto_update', 'auto_update_asked', 'prompt_hint_dismissed')


def save(path, value):
    # sanitize() already normalizes the other settings. Keep directory choices
    # verbatim, including a user's explicit Windows namespace spelling.
    _save(path, value, plain_paths=False, durable=True)


def default_language():
    if sys.platform == 'darwin':
        from .macos_preferences import preferred_language
        try:
            language = preferred_language()
            if language:
                return language
        except (OSError, AttributeError, ValueError):
            pass
    if sys.platform == 'win32':
        language = windows_language()
        if language:
            return language
    import locale
    try:
        return (locale.getlocale()[0] or '').lower()
    except ValueError:                        # an unparsable locale setting: no system language, English follows
        return ''


def windows_language():
    """Windows's display language as a tag ('zh-CN', 'en-US'), else its regional format's; '' when neither can be read.
    locale.getlocale() there gives a full name such as 'Chinese (Simplified)_China', which no language tag matches."""
    try:
        import ctypes
        kernel = ctypes.windll.kernel32
        count, size = ctypes.c_ulong(0), ctypes.c_ulong(0)
        MUI_LANGUAGE_NAME = 0x8
        if kernel.GetUserPreferredUILanguages(MUI_LANGUAGE_NAME, ctypes.byref(count), None, ctypes.byref(size)) and size.value:
            buffer = ctypes.create_unicode_buffer(size.value)
            if kernel.GetUserPreferredUILanguages(MUI_LANGUAGE_NAME, ctypes.byref(count), buffer, ctypes.byref(size)):
                first = buffer.value          # the list is NUL-separated; value stops at the first NUL
                if first:
                    return first
        buffer = ctypes.create_unicode_buffer(85)
        if kernel.GetUserDefaultLocaleName(buffer, 85):
            return buffer.value
    except Exception:                         # any failure of the system call reads as "not known": English follows
        pass
    return ''


def sanitize(value):
    extra = value.get('extra_model_dirs', []) if isinstance(value, dict) else []
    value = plain_data(value) if isinstance(value, dict) else {}
    result = {k: value[k] for k in TEXT if isinstance(value.get(k), str)}
    for key in ('separate', 'new_comfy', 'sampling_caches', 'lan_access', 'image_model', 'prompt_model', 'prompt_hint_dismissed',
                'auto_update', 'auto_update_asked', 'lan_moved', 'lan_switched_on'):
        if type(value.get(key)) is bool:
            result[key] = value[key]
    if value.get('model_method') in ('auto', 'manual', 'reuse'):
        result['model_method'] = value['model_method']
    if value.get('environment_method') in ('auto', 'manual'):
        result['environment_method'] = value['environment_method']
    if value.get('install_model') in ('video', 'image'):
        result['install_model'] = value['install_model']
    if value.get('install_image') in ('h3', 'qwen'):
        result['install_image'] = value['install_image']
    folders = value.get('model_dirs')
    if isinstance(folders, list) and all(isinstance(p, str) for p in folders):
        result['model_dirs'] = list(dict.fromkeys(folders))
    offline = value.get('offline_models')
    if isinstance(offline, list) and all(isinstance(p, str) for p in offline):
        result['offline_models'] = list(dict.fromkeys(offline))
    imported = value.get('imported_dirs')               # those of model_dirs that importing a package added, not the person
    if isinstance(imported, list) and all(isinstance(p, str) for p in imported):
        result['imported_dirs'] = list(dict.fromkeys(imported))
    archives = value.get('imported_archives')
    if isinstance(archives, list):
        result['imported_archives'] = [
            {k: row[k] for k in ARCHIVE} for row in archives
            if isinstance(row, dict) and all(isinstance(row.get(k), str) for k in ('path', 'root', 'kind'))
            and all(type(row.get(k)) is int for k in ('bytes', 'mtime_ns'))][-64:]
    kept = value.get('kept_archives')
    if isinstance(kept, list):
        result['kept_archives'] = [
            {k: row[k] for k in ARCHIVE_IDENTITY} for row in kept
            if isinstance(row, dict) and isinstance(row.get('path'), str)
            and all(type(row.get(k)) is int for k in ('bytes', 'mtime_ns'))][-64:]
    record = value.get('installation')
    # Its Python may not be known (comfy_launcher_runtime.kept_python): that is no reason to forget the installation.
    if isinstance(record, dict) and all(isinstance(record.get(k), str) and (record[k] or k == 'python') for k in SELECTION):
        result['installation'] = {k: record[k] for k in SELECTION}
        result['installation']['separate'] = record.get('separate') is True
        result['installation']['lan_access'] = record.get('lan_access') is True
        if type(record.get('lan_port')) is int and 1 <= record['lan_port'] <= 65535:
            result['installation']['lan_port'] = record['lan_port']
        if isinstance(record.get('lan_host'), str) and re.fullmatch(r'[0-9A-Fa-f.:]{2,45}', record['lan_host']):
            result['installation']['lan_host'] = record['lan_host']
    for key in ('saved_at_ns', 'lan_switched_at_ns'):       # the second: when the page's switch was last used
        if type(value.get(key)) is int:
            result[key] = value[key]
    if isinstance(value.get('computer'), str) and re.fullmatch('[0-9a-f]{32}', value['computer']):
        result['computer'] = value['computer']
    resume = value.get('setup')
    if isinstance(resume, dict):
        result['setup'] = {k: resume[k] for k in ('status', 'action', 'phase') if isinstance(resume.get(k), str)}
    if 'extra_model_dirs' in value:
        from .local_models import directory_choices
        try:
            result['extra_model_dirs'] = directory_choices(extra)
        except (OSError, RuntimeError, ValueError, TypeError):
            result['extra_model_dirs'] = []
    return result


def read(path):
    try:
        return sanitize(json.loads(shared_file.read_text(io_path(path), tries=3)))
    except (OSError, ValueError):
        return {}


KEPT_COPIES = 3


def keep_unreadable(path):
    """Copy a settings file that exists but cannot be parsed aside before a save replaces it."""
    try:
        text = io_path(path).read_text(encoding='utf-8')
        if not text.strip() or isinstance(json.loads(text), dict):
            return None
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        pass
    kept = Path(str(path) + '.bad-' + time.strftime('%Y%m%d-%H%M%S'))
    try:
        shutil.copyfile(io_path(path), io_path(kept))
    except OSError:
        return None
    # A save that keeps failing leaves the file unreadable, so every retry copies it again.
    older = sorted(kept.parent.glob(Path(path).name + '.bad-*'))[:-KEPT_COPIES]
    for stale in older:
        try:
            io_path(stale).unlink()
        except OSError:
            pass
    return kept


def write(path, values, language, selection=None):
    payload = dict(values, language=language, installation=selection)
    save(path, sanitize(payload))


def documents_directory():
    override = os.environ.get('FREEVIDEO_DOCUMENTS_HOME')
    if override:
        return Path(override).expanduser()
    if os.name == 'nt':
        # CSIDL_PERSONAL honors redirected/OneDrive Documents and localized names.
        import ctypes
        from ctypes import wintypes
        buffer = ctypes.create_unicode_buffer(32768)
        function = ctypes.windll.shell32.SHGetFolderPathW
        function.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR]
        function.restype = ctypes.c_long
        if function(None, 5, None, 0, buffer) == 0 and buffer.value:
            return Path(buffer.value)
    if os.name != 'nt':
        configured = xdg_documents_directory()
        if configured:
            return configured
    return Path.home() / 'Documents'


def xdg_documents_directory():
    """The Documents folder the desktop chose (localized or moved), from the XDG user-dirs file."""
    value = os.environ.get('XDG_DOCUMENTS_DIR')
    if not value:
        base = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
        try:
            text = (base / 'user-dirs.dirs').read_text(encoding='utf-8')
        except (OSError, UnicodeError):
            return None
        match = re.search(r'^\s*XDG_DOCUMENTS_DIR\s*=\s*"([^"\n]+)"', text, re.M)
        value = match.group(1) if match else None
    if not value:
        return None
    value = value.replace('$HOME', str(Path.home()))
    path = Path(value)
    # An unset folder is written as $HOME itself; that is not a Documents folder.
    if not path.is_absolute() or path == Path.home():
        return None
    return path


class Store:
    def __init__(self, legacy_root, documents=None):
        self.local = Path(legacy_root) / 'comfy-launcher.json'
        try:
            self.primary = (Path(documents) if documents is not None else documents_directory()) / 'FreeVideo' / 'launcher.json'
        except (OSError, RuntimeError, AttributeError):
            self.primary = self.local
        self.paths = list(dict.fromkeys((self.primary, self.local)))

    def _here(self, shared):
        """The settings in this computer's own folders, one by one: the launcher's, this store's, and those of the
        installations they and `shared` name (the page service keeps its copy there)."""
        from .desktop_runtime import launcher_root
        engines = [shared]
        for path in dict.fromkeys((launcher_root() / self.local.name, self.local)):
            value = read(path)
            if value:
                engines.append(value)
                yield value
        for engine in dict.fromkeys(value['installation']['engine'] for value in engines if value.get('installation')):
            value = read(Path(engine) / self.local.name)
            if value:
                yield value

    def foreign(self, shared):
        """Whether a copy in Documents was written by another computer. Each save writes the same copy into a folder of
        its own computer, so one of this computer has its mark or, from a version without marks, its time here. Without
        the launcher's own file (Windows installed again) the copy is what finds the installation: not foreign."""
        from .desktop_runtime import launcher_root
        for value in self._here(shared) if 'saved_at_ns' in shared else ():
            if value.get('saved_at_ns') == shared['saved_at_ns'] or 'computer' in shared and value.get('computer') == shared['computer']:
                return False
        return 'saved_at_ns' in shared and bool(read(launcher_root() / self.local.name))

    def read(self):
        candidates = [(path, p, read(p)) for path in self.paths for p in (path, path.with_suffix('.previous.json'))]
        # What another computer wrote counts while it is the file there, not as the copy kept of it when this one saved.
        candidates = [(path, value) for path, p, value in candidates
                      if value and (p == path or path == self.local or not self.foreign(value))]
        if not candidates:
            return {}
        age = lambda value: value.get('saved_at_ns', 0)
        path, newest = max(candidates, key=lambda row: age(row[1]))
        if path == self.local or not self.foreign(newest):
            return newest
        own = [value for path, value in candidates if path == self.local or not self.foreign(value)]
        return dict(max([*own, *self._here({})], key=age), **{key: newest[key] for key in TRAVELS if key in newest})

    def current(self):
        """The settings files as they are now, an empty one for each that is missing, without what another computer wrote."""
        values = [(path, read(path)) for path in self.paths]
        return [value for path, value in values if path == self.local or not self.foreign(value)]

    def _mark(self):
        """This computer's mark: random, says nothing about it, and lives in the settings files alone."""
        from .desktop_runtime import launcher_root
        kept = (read(path).get('computer') for path in (launcher_root() / self.local.name, self.local))
        return next(filter(None, kept), None) or os.urandom(16).hex()

    def currently_allows(self, key):
        """Permissions require explicit current copies; recovery preferences cannot grant access."""
        values = self.current()
        return bool(values) and all(value.get(key) is True for value in values)

    @contextmanager
    def exclusive(self, wait=10.):
        """Serialize read-merge-write between the launcher and the node panel.

        A lock that cannot be taken in time never stops a save: the settings
        are small and a rare lost update is better than a button that does nothing.
        """
        from .locking import runtime_lock
        stack, deadline = ExitStack(), time.monotonic() + wait
        while True:
            try:
                stack.enter_context(runtime_lock(self.local.with_suffix('.lock'), inherit=False))
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    break
                time.sleep(.05)
            except (OSError, ValueError):
                break
        with stack:
            yield

    def write(self, values, language, selection=None, setup=None):
        with self.exclusive():
            return self.write_locked(values, language, selection, setup)

    def write_locked(self, values, language, selection=None, setup=None):
        # A launcher form opened before a node-panel save does not own this
        # field. Preserve its current value when other preferences are saved.
        values = dict(values)
        for key in ('extra_model_dirs', 'auto_update', 'auto_update_asked', 'lan_switched_at_ns', 'lan_switched_on'):
            if key not in values:
                current = self.read()
                if key in current:
                    values[key] = current[key]
        payload = sanitize(dict(values, language=language, installation=selection,
                                setup=setup, saved_at_ns=time.time_ns(), computer=self._mark()))
        before = (self.read().get('installation') or {}).get('engine')
        if before and before != (payload.get('installation') or {}).get('engine'):
            # Two more saves and nothing knows of that one any more; it may use another installation's model.
            from .other_installations import say_used
            say_used(before)
        failures, written = [], []
        for path in self.paths:
            try:
                previous = read(path)
                if previous:
                    save(path.with_suffix('.previous.json'), previous)
                else:
                    keep_unreadable(path)
                save(path, payload)
                written.append(path)
            except OSError as error:
                failures.append((path, error))
        if not written:
            raise failures[0][1]
        return written, failures

    def save_language(self, language):
        """The interface language, set from the page's settings: the launcher and the page share it."""
        with self.exclusive():
            saved = self.read()
            self.write_locked(saved, language, saved.get('installation'), saved.get('setup'))
        return language

    def save_auto_update(self, on=None, asked=None):
        """Whether updates install by themselves, and whether the one question about it has been answered."""
        with self.exclusive():
            saved = self.read()
            for key, value in (('auto_update', on), ('auto_update_asked', asked)):
                if type(value) is bool:
                    saved[key] = value
            self.write_locked(saved, saved.get('language', default_language()),
                              saved.get('installation'), saved.get('setup'))
        return auto_update_setting(saved)

    def save_model_directories(self, values):
        from .local_models import directory_choices
        choices = directory_choices(values)
        with self.exclusive():
            saved = self.read()
            saved['extra_model_dirs'] = choices
            self.write_locked(saved, saved.get('language', default_language()),
                              saved.get('installation'), saved.get('setup'))
        return choices


def auto_update_setting(saved=None):
    """{'on': bool, 'asked': bool}: updates install by themselves unless turned off; asked says the one question
    about it has been shown."""
    try:
        saved = model_directory_store().read() if saved is None else saved
    except (OSError, RuntimeError, ValueError, TypeError):
        saved = {}
    return dict(on=saved.get('auto_update') is not False, asked=saved.get('auto_update_asked') is True)


def model_directory_store():
    from .desktop_runtime import launcher_root
    return Store(launcher_root())


def extra_model_directories():
    """Untrusted preferences are validated on every read, including startup."""
    try:
        return model_directory_store().read().get('extra_model_dirs', [])
    except (OSError, RuntimeError, ValueError, TypeError):
        return []


def saved_model_libraries():
    from .local_models import library_roots
    try:
        return library_roots(extra_model_directories(), skip_missing=True)
    except (OSError, RuntimeError, ValueError, TypeError):
        return []
