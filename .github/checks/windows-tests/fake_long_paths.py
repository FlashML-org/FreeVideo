"""Map an absolute virtual prefix to Linux files; never claims Windows API proof."""
import builtins
from contextlib import ExitStack
import importlib
import io
import os
import sqlite3
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from unittest.mock import patch
import unittest

from tests import long_path_test_support as support


class ExtendedFilesystem:
    prefix = '/__extended__'
    MODULES = ('long_paths', 'offline_packages', 'package_layout', 'portable', 'package_cleanup', 'desktop_runtime',
               'monitoring', 'installation_cleanup', 'version_cleanup', 'launcher_settings',
               'file_ops', 'portable_launcher', 'launcher_session', 'local_models', 'download_settings',
               'launcher_terminal', 'comfy_launcher_runtime', 'installed_files', 'compatibility', 'diagnostics',
               'runtime_alias', 'storage', 'launcher_bridge', 'comfy_library', 'model_repair')
    OS_FUNCTIONS = ('stat', 'lstat', 'open', 'mkdir', 'unlink', 'rmdir', 'link',
                    'rename', 'replace', 'readlink', 'statvfs', 'listdir', 'scandir')

    def __init__(self, protected):
        self.protected = str(Path(protected).absolute())
        self.calls = []
        self.stack = ExitStack()

    def plain(self, value, **kwargs):
        value = os.fspath(value)
        return value[len(self.prefix):] or '/' if value.startswith(self.prefix) else value

    def io_path(self, value):
        value = os.path.abspath(os.fspath(value))
        return Path(value if value.startswith(self.prefix) else self.prefix + value)

    def mapped(self, value, operation):
        if not isinstance(value, (str, bytes, os.PathLike)):
            return value
        raw = os.fsdecode(value)
        self.calls.append((operation, raw))
        if raw.startswith(self.protected) and not raw.startswith(self.prefix):
            raise AssertionError('Unprefixed installer I/O (%s): %s' % (operation, raw))
        return self.plain(raw)

    def __enter__(self):
        if support.host_is_windows():
            raise unittest.SkipTest(support.SIMULATION_REASON)
        # __exit__ is never called when __enter__ raises. Keep the whole
        # installation, including subclass hooks, inside a rollback stack.
        with ExitStack() as rollback:
            rollback.callback(self.stack.close)
            self._install()
            rollback.pop_all()
        return self

    def _install(self):
        from freevideo_engine import long_paths, runtime_alias
        # Do not retain fake policy answers or virtual manifest paths.
        for cached in (runtime_alias.system_long_paths, runtime_alias._manifest_longest):
            cached.cache_clear()
            self.stack.callback(cached.cache_clear)
        convert = long_paths.extended
        strip = long_paths.plain
        def extended(value, **kwargs):
            raw = os.path.abspath(os.fspath(value))
            if raw.startswith(self.prefix):
                return raw
            # Exercise the real conversion and io_path; adapt only the Windows
            # drive spelling to a virtual path this Linux filesystem can open.
            win = convert('C:' + raw.replace('/', '\\'), windows=True)
            return self.prefix + win[len(long_paths.PREFIX) + 2:].replace('\\', '/')
        def plain(value, **kwargs):
            return strip(self.plain(value), windows=True)
        self.stack.enter_context(patch.object(long_paths, 'extended', extended))
        self.stack.enter_context(patch.object(long_paths, 'is_windows', return_value=True))
        for name in self.MODULES:
            module = importlib.import_module('freevideo_engine.' + name)
            for attr, function in (('plain', plain),):
                if hasattr(module, attr):
                    self.stack.enter_context(patch.object(module, attr, function))
        for owner, name, count in [(builtins, 'open', 1), (io, 'open', 1)] + [
                (os, name, 2 if name in ('link', 'rename', 'replace') else 1)
                for name in self.OS_FUNCTIONS if name != 'scandir' and hasattr(os, name)]:
            original = getattr(owner, name)
            def wrapper(*args, _original=original, _name=name, _count=count, **kwargs):
                return _original(*(self.mapped(arg, _name) if index < _count else arg
                                   for index, arg in enumerate(args)), **kwargs)
            self.stack.enter_context(patch.object(owner, name, wrapper))
        original_scandir = os.scandir
        owner = self

        class Entry:
            def __init__(self, entry):
                self.entry = entry
                self.path = str(owner.io_path(entry.path))
                self.name = entry.name

            def __getattr__(self, name):
                return getattr(self.entry, name)

        class Scan:
            def __init__(self, stream):
                self.stream = stream

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.stream.close()

            def __iter__(self):
                return self

            def __next__(self):
                return Entry(next(self.stream))

            def close(self):
                self.stream.close()

        self.stack.enter_context(patch.object(os, 'scandir', lambda path: Scan(
            original_scandir(self.mapped(path, 'scandir')))))
        from freevideo_engine import model_repair
        exclusive = model_repair.exclusive_rename
        # The system call takes the real name; the virtual prefix exists only in this simulation.
        self.stack.enter_context(patch.object(model_repair, 'exclusive_rename', lambda source, target: exclusive(
            self.mapped(source, 'rename'), self.mapped(target, 'rename'))))
        connect = sqlite3.connect
        def database(path, *args, **kwargs):
            if kwargs.get('uri'):
                uri = urlsplit(path)
                path = 'file:' + quote(self.mapped(unquote(uri.path), 'sqlite'), safe='/:') + '?' + uri.query
            else:
                path = self.mapped(path, 'sqlite')
            return connect(path, *args, **kwargs)
        self.stack.enter_context(patch.object(sqlite3, 'connect', database))
        return self

    def __exit__(self, *args):
        return self.stack.__exit__(*args)
