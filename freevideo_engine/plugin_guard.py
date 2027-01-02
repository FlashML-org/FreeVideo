"""What a plugin may not do to the engine it runs in.

Two rules, kept from the first day: a plugin does not change torch and the other core libraries, and it does not install
dependencies while it runs. Its dependencies are declared in requirements.txt and the host installs them (plugin_host
repair_requirements, held to the versions the engine already has). A plugin that breaks a rule is stopped alone.

Three checks, none of which runs the plugin's code:
- scan(folder): before the plugin is imported, its own .py files are read for the calls that install a package or
  replace a core library (a literal command, a name written out; code that builds the command from pieces is the
  runtime check's to catch);
- changed(before): after it is imported, the core libraries must be the same modules at the same versions;
- the audit hook: while the plugin runs, a process it starts (or a command it gives the shell) that installs a package
  is refused when the call comes from the plugin's own files, found by walking the stack. The engine's own installs
  (an update, the host's repair of requirements) are not from those files and are not touched.
"""
import ast
import importlib.metadata
import os
import re
import sys
from pathlib import Path

from . import plugin_rules

# The distributions whose version must not move (plugin_rules: what the review check also uses).
LOCKED = tuple(sorted(plugin_rules.ENGINE_PACKAGES - {'pip', 'setuptools', 'wheel', 'uv'} | plugin_rules.CORE_PACKAGES))
# The import names of the same (a distribution and its module are not always called alike).
LOCKED_MODULES = {'torch', 'torchvision', 'torchaudio', 'triton', 'numpy', 'safetensors', 'transformers', 'tokenizers',
                  'huggingface_hub', 'accelerate', 'PIL', 'aiohttp'}
INSTALL_OWN = re.compile(r'(?:\bpip\d*(?:\.exe)?\b.*\b(?:install|download|wheel|uninstall)\b|-m\s+pip\b|\buv\b.*\b(?:pip|add|sync|tool)\b'
                     r'|\bconda\b.*\b(?:install|update|remove)\b|\beasy_install\b|\bsetup\.py\b.*\binstall\b|\bensurepip\b)', re.S)
class _Either:
    """Either pattern: the guard's own (a command's words anywhere in the call) or the review check's."""
    def search(self, text):
        return INSTALL_OWN.search(text) or plugin_rules.INSTALL_TEXT.search(text)


INSTALL = _Either()
SHELLS = {('os', 'system'), ('os', 'popen'), ('subprocess', 'run'), ('subprocess', 'Popen'), ('subprocess', 'call'),
          ('subprocess', 'check_call'), ('subprocess', 'check_output'), ('subprocess', 'getoutput'), ('subprocess', 'getstatusoutput')}
PIP_MODULES = {'pip', 'ensurepip', 'pkg_resources', 'setuptools', 'pipx', 'uv'}


class NotAllowed(Exception):
    """A plugin broke one of the two rules. `reason` is the safe-mode reason: core_blocked (the change was stopped before
    it was made) or core_changed (it was found made afterwards)."""

    def __init__(self, message, reason='core_blocked'):
        super().__init__(message)
        self.reason = reason


def _strings(node):
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return '.'.join(reversed(parts))
    return ''


def scan_source(source, name='<plugin>'):
    """The problems in one file's source: [str]."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []        # the import will say so
    problems, locked_names = [], set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split('.')[0]
                if root in PIP_MODULES - {'pkg_resources', 'setuptools'}:
                    problems.append('%s:%d imports %s (a plugin does not install packages)' % (name, node.lineno, alias.name))
                if root in LOCKED_MODULES:
                    locked_names.add(alias.asname or root)
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or '').split('.')[0]
            if root in PIP_MODULES - {'pkg_resources', 'setuptools'}:
                problems.append('%s:%d imports from %s (a plugin does not install packages)' % (name, node.lineno, node.module))
        elif isinstance(node, ast.Call):
            dotted = _dotted(node.func)
            tail = tuple(dotted.split('.')[-2:])
            if tail in SHELLS or dotted.endswith(('os.execv', 'os.execvp', 'os.execl', 'os.spawnl', 'os.spawnv', 'os.posix_spawn')):
                text = ' '.join(_strings(node))
                if INSTALL.search(text) or re.search(r'\bpip\b', text) and re.search(r'\binstall\b', text):
                    problems.append('%s:%d runs an installer (%s)' % (name, node.lineno, text[:60]))
            elif dotted in ('runpy.run_module', 'importlib.import_module', '__import__') and node.args and isinstance(node.args[0], ast.Constant) \
                    and str(node.args[0].value).split('.')[0] in PIP_MODULES - {'pkg_resources', 'setuptools'}:
                problems.append('%s:%d loads %s (a plugin does not install packages)' % (name, node.lineno, node.args[0].value))
            elif dotted == 'importlib.reload' and node.args and isinstance(node.args[0], ast.Name) and node.args[0].id in locked_names:
                problems.append('%s:%d reloads a core library' % (name, node.lineno))
        elif isinstance(node, (ast.Assign, ast.Delete)):
            targets = node.targets
            for target in targets:
                if isinstance(target, ast.Subscript) and _dotted(target.value) == 'sys.modules':
                    key = target.slice
                    if isinstance(key, ast.Constant) and str(key.value).split('.')[0] in LOCKED_MODULES:
                        problems.append('%s:%d replaces a core library in sys.modules' % (name, node.lineno))
    return problems


def scan(folder):
    """The problems in a plugin folder's own .py files (not the packages it carries in .deps): [str]."""
    problems = []
    folder = Path(folder)
    for path in sorted(folder.rglob('*.py')):
        relative = path.relative_to(folder)
        if relative.parts and (relative.parts[0] in ('.deps', 'node_modules', '__pycache__') or relative.parts[0].startswith('.deps-')):   # .deps-: being installed
            continue
        try:
            source = path.read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError):
            continue
        problems.extend(scan_source(source, relative.as_posix()))
        if len(problems) > 20:
            break
    return problems


def snapshot_modules():
    rows = {}
    for name in LOCKED_MODULES:
        module = sys.modules.get(name)
        rows[name] = (id(module) if module is not None else None, getattr(module, '__file__', None) if module is not None else None)
    return rows


_versions = {}     # (where a package's own description is, when it was written) -> the version it says
_found = [None, {}]     # where packages were looked for, as it was -> {a package's name: its distribution, or None}


def _places():
    """Where packages are looked for, and when each of these folders was last written: one that comes, goes or is exchanged changes it."""
    def written(place):
        try:
            return os.stat(place or '.').st_mtime_ns
        except OSError:
            return None
    return tuple((place, written(place)) for place in sys.path), tuple(map(id, sys.meta_path))


def _versions_now(names):
    """{a package's name: its installed version, or None}. Each name is looked for again only where a folder of packages was written since,
    and its description read again only where that was: three looks for each plugin of a hundred would go through every folder for every
    name three hundred times as FreeVideo starts."""
    places = _places()
    if _found[0] != places:
        _found[:] = [places, {}]
    found = _found[1]
    for name in names:
        if name not in found:
            try:
                found[name] = importlib.metadata.distribution(name)
            except importlib.metadata.PackageNotFoundError:
                found[name] = None
    return {name: _version(found[name]) for name in names}


def _version(found):
    if found is None:
        return None
    try:
        place = found._path / 'METADATA'
        key = str(place), place.stat().st_mtime_ns
    except (AttributeError, OSError):      # an egg, or one of another kind
        return found.version
    if key not in _versions:
        _versions[key] = found.version
    return _versions[key]


def snapshot():
    """Which module object and which version each core library is now."""
    rows = snapshot_modules()
    return dict(modules=rows, versions=_versions_now(LOCKED))


def changed(before, versions=True, now=None):
    """What differs in the core libraries from `before` (a snapshot): [str]. `versions=False` compares the module
    objects only (cheap enough after every call a plugin handles); `now`: a snapshot just taken."""
    now = now or (snapshot() if versions else dict(modules=snapshot_modules(), versions={}))
    out = []
    for name, row in before['modules'].items():
        if now['modules'][name] != row and row[0] is not None:
            out.append('the core library %s was replaced' % name)
    for dist, version in before['versions'].items() if versions else ():
        if now['versions'][dist] != version:
            out.append('the core library %s changed from %s to %s' % (dist, version, now['versions'][dist]))
    return out


_last_versions = [0.0]


def versions_due(every=30.0):
    """Whether it is time to read the installed versions again (a plugin's calls may be many; the read is not free)."""
    import time
    now = time.monotonic()
    if now - _last_versions[0] >= every:
        _last_versions[0] = now
        return True
    return False


# ------------------------------------------------------------ the audit hook (the plugin's own calls only)

_roots = []        # folders whose files are plugin code
_installed = []


def watch(root):
    """Refuses a package install made by code under `root` (the plugins folder) from now on; once per process."""
    # A plugins folder reached through a link is named by both its paths: a file's name in a frame is the one it was imported by.
    for form in (str(Path(root).resolve()), os.path.abspath(str(root))):
        if form not in _roots:
            _roots.append(form)
    if not _installed:
        sys.addaudithook(_audit)
        _mark_tasks()
        _installed.append(True)


_started = {}      # a plugin's folder (as a frame names it) -> the threads its code started (weak: gone when they end)


def _owner(frame):
    """The plugin folder whose code is the nearest on the stack, as the frame names it; None when none is."""
    while frame is not None:
        name = frame.f_code.co_filename or ''
        for root in _roots:
            if name.startswith(root + os.sep):
                part = name[len(root) + 1:].split(os.sep)[0]
                if part and _plugin_file(name):
                    return os.path.join(root, part)
        frame = frame.f_back
    return None


def started_by(folder):
    """The threads a plugin's code started (Thread.start with its code on the stack) that still run."""
    names = {str(Path(folder).resolve()), os.path.abspath(str(folder))}
    return [t for name in names for t in list(_started.get(name, ())) if t.is_alive()]


def _plugin_file(path):
    for root in _roots:
        if path.startswith(root + os.sep):
            return '.deps' not in Path(path[len(root) + 1:]).parts
    return False


_task = None


def _local():
    global _task
    if _task is None:
        import threading
        _task = threading.local()
    return _task


def _from_plugin():
    """Whether the call is the plugin's: its code is on the stack, or it runs as a task the plugin's code handed to a
    thread (the mark follows the task, never the thread: a pool the engine shares is not the plugin's)."""
    if getattr(_local(), 'plugin_task', False):
        return True
    return _plugin_on_stack(sys._getframe(2))


def _plugin_on_stack(frame):
    while frame is not None:
        if frame.f_code.co_filename and _plugin_file(frame.f_code.co_filename):
            return True
        frame = frame.f_back
    return False


def _carry(function, marked):
    """The function with the plugin mark set while it runs (and put back after), when it was handed over by a plugin."""
    if not marked:
        return function
    import functools

    @functools.wraps(function)
    def run(*args, **kwargs):
        local = _local()
        before = getattr(local, 'plugin_task', False)
        local.plugin_task = True
        try:
            return function(*args, **kwargs)
        finally:
            local.plugin_task = before
    return run


def _mark_tasks():
    """A task a plugin hands to a thread (Thread(target=...), a pool's submit, which asyncio.to_thread and
    run_in_executor use too) is the plugin's while it runs; a task the engine hands over is not, even on the same pool."""
    import concurrent.futures
    import concurrent.futures.thread
    import threading
    start, submit = threading.Thread.start, concurrent.futures.ThreadPoolExecutor.submit

    def marked():
        try:
            return bool(_roots) and (getattr(_local(), 'plugin_task', False) or _plugin_on_stack(sys._getframe(2)))
        except Exception:    # noqa: BLE001 - never in the way of starting work
            return False

    def thread_start(self, *args, **kwargs):
        # A pool starts its workers inside submit with the plugin's frames still on the stack; a worker serves every
        # task handed to the pool, so it is never marked: its tasks are marked one by one in pool_submit.
        if getattr(self, '_target', None) is not concurrent.futures.thread._worker and marked():
            self.run = _carry(self.run, True)
            try:   # whose it is, so that a plugin stopped later is known to have left threads (plugin_restart)
                owner = _owner(sys._getframe(1))
                if owner is not None:
                    import weakref
                    _started.setdefault(owner, weakref.WeakSet()).add(self)
            except Exception:   # noqa: BLE001 - never in the way of starting work
                pass
        return start(self, *args, **kwargs)

    def pool_submit(self, function, /, *args, **kwargs):
        return submit(self, _carry(function, marked()), *args, **kwargs)

    threading.Thread.start = thread_start
    concurrent.futures.ThreadPoolExecutor.submit = pool_submit


def _audit(event, args):
    if event not in ('subprocess.Popen', 'os.system', 'os.exec', 'os.spawn', 'os.posix_spawn') or not _roots:
        return
    try:
        text = ' '.join(str(part) for part in (args[1] if event == 'subprocess.Popen' and len(args) > 1 and isinstance(args[1], (list, tuple))
                                                else args if isinstance(args, (list, tuple)) else (args,))
                        if not isinstance(part, (dict, type(None))))
    except Exception:    # noqa: BLE001 - an audit hook must never break the call it watches
        return
    if INSTALL.search(text) and _from_plugin():
        raise NotAllowed('A plugin does not install packages while it runs.')
