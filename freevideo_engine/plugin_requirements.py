"""What of a plugin's requirements.txt reaches pip: plain package lines only (a name, extras, versions, a marker), from
FreeVideo's own package sources, as ready-made wheels.

pip reads much more in such a file: other indexes, addresses, folders, other files, options. Each would let a plugin fetch
from where nobody looked, or run a package's build script, so a file with any of them is not installed at all. The check
before a plugin is listed (scripts/plugin_review_check.py) refuses them too; this is what holds on the person's computer.

LOCK, beside it in a listed plugin's archive, names the packages those lines came to when the plugin was looked at: each with
its version and the sha256 of its wheels. The list writes it (scripts/plugin_request.py), and the archive it is in is the one
the list signed. Where it is there, only what it names is installed: a version a package's maker puts out later is not."""
import importlib
import os
import re

VERSION = r'(?:~=|===?|!=|<=|>=|<|>)\s*[A-Za-z0-9][A-Za-z0-9.*+!_-]*'
LINE = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?'                                       # the name
                  r'\s*(?:\[\s*[A-Za-z0-9._-]+(?:\s*,\s*[A-Za-z0-9._-]+)*\s*\])?'                     # [extras]
                  r'\s*(?:\(\s*{0}(?:\s*,\s*{0})*\s*\)|{0}(?:\s*,\s*{0})*)?'                           # versions
                  r'''\s*(?:;[A-Za-z0-9_.\s'"<>=!~()+-]*)?'''.replace('{0}', VERSION))                 # ; marker
LARGEST, MOST = 64 * 1024, 200      # bytes of the file, package lines in it
LOCK = 'requirements.lock'
LOCKED = re.compile(r'([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)==([A-Za-z0-9][A-Za-z0-9.!_-]*)((?: --hash=sha256:[0-9a-f]{64}){1,400})')
LARGEST_LOCK = 2 * 1024 * 1024


class NotPlain(ValueError):
    """A line that is not a plain package line."""


def plain(data):
    """The package lines of a requirements.txt (its bytes); NotPlain names the first line that is anything else."""
    if len(data) > LARGEST:
        raise NotPlain('the file is too large')
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError as error:
        raise NotPlain('the file is not UTF-8 text') from error
    rows = []
    for number, line in enumerate(text.replace('\r\n', '\n').split('\n'), 1):
        # pip also ends a line at characters an editor may not show as one: none of them, not even in a comment.
        if len(line.splitlines()) > 1 or '\r' in line or '\x00' in line or line.endswith('\\') or len(line) > 1000:
            raise NotPlain('line %d' % number)
        line = re.sub(r'(^|\s)#.*$', '', line).strip()
        if not line:
            continue
        if not LINE.fullmatch(line) or len(rows) >= MOST:
            raise NotPlain('line %d: %s' % (number, line[:80]))
        rows.append(line)
    return rows


def key(name):
    """A package's name as every index compares it."""
    return re.sub(r'[-_.]+', '-', str(name)).lower()


def locked(data):
    """{key: (name==version, its line for pip with the hashes)} of a LOCK (its bytes); NotPlain where anything else is in it."""
    if len(data) > LARGEST_LOCK:
        raise NotPlain('the file is too large')
    rows = {}
    try:
        lines = data.decode('ascii').replace('\r\n', '\n').split('\n')
    except UnicodeDecodeError as error:
        raise NotPlain('the file is not plain text') from error
    for number, line in enumerate(lines, 1):
        if not line or re.fullmatch(r'# [ -~]*', line):
            continue
        found = LOCKED.fullmatch(line)
        if found is None or key(found[1]) in rows or len(rows) >= MOST:
            raise NotPlain('line %d' % number)
        rows[key(found[1])] = ('%s==%s' % (found[1], found[2]), line)
    return rows


def versioned(lines):
    """Those of `lines` (plain) that name a version: the only ones another version of the package can be wrong for. The list
    keeps them with each version of a plugin (`packages`), so that its card says so before anything is fetched."""
    return [line for line in lines if re.search('[<>=~]', line.partition(';')[0])]


def other_version(lines, engine):
    """The first package of `lines` (plain) that the engine has ({key: version}) at a version the line does not allow, or None.
    Nothing is asked of the network, so what a package of theirs needs in turn is found only when they are installed (pip).
    None too where it cannot be told."""
    try:
        from packaging.requirements import Requirement
    except ImportError:
        try:
            Requirement = importlib.import_module('pip._vendor.packaging.requirements').Requirement      # by its name, for the reason of plugin_rules.toml
        except ImportError:
            return None
    for line in lines:
        try:
            wanted = Requirement(line)
            have = engine.get(key(wanted.name))
            if have and (wanted.marker is None or wanted.marker.evaluate({'extra': ''})) and not wanted.specifier.contains(have, prereleases=True):
                return wanted.name
        except (ValueError, TypeError, LookupError):      # not a line or a version it can read: pip says what is wrong with it
            continue
    return None


def engine_only(name):
    """Whether only the engine may install this package (plugin_rules; setuptools and wheel come with many harmless ones)."""
    from . import plugin_rules
    return key(name) in plugin_rules.ENGINE_PACKAGES - {'setuptools', 'wheel'}


def source(network=None, environ=None):
    """The package index to ask: the first of FreeVideo's sources for this computer (one the person set counts), never one
    a plugin names."""
    from . import network as net
    environ = os.environ if environ is None else environ
    try:
        plan = net.installed_plan() if network is None else network
        return net.source_url('pypi', net.ordered(plan, 'pypi')[0], environ)
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return net.SOURCES['pypi']['official']


def pip(python, *arguments, index=None):
    """(command, environment) of one pip run: that Python alone (-I: not the folder it is started in, no PYTHONPATH), no
    pip settings from files or the environment, wheels only, one index."""
    held = ['--only-binary', ':all:', '--index-url', index or source()] if 'install' in arguments else []
    command = [str(python), '-I', '-m', 'pip', *arguments, *held, '--disable-pip-version-check', '--no-input']
    environment = {key: value for key, value in os.environ.items() if not key.upper().startswith('PIP_')}
    environment['PIP_CONFIG_FILE'] = os.devnull
    return command, environment
