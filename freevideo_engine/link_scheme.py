"""freevideo:// links. Windows sends them to FreeVideo whether plugins
are open or not, so that opening plugins needs no release; while they are closed a link only opens FreeVideo: the page
drops it and says nothing (app/src/settings/plugins/openLink.ts).

A link on a plugin's page or in a post opens FreeVideo at that plugin:

    freevideo://plugin/<owner>/<name>   the plugin with this registry id
    freevideo://code/<code>       a share code (plugin_share), same as pasting it into the plugins search

Nothing is installed by a link: it only opens the plugins page there, which asks first. Anything else (another
host, a query, a path, more than 200 characters) is not a FreeVideo link and is ignored.

How each system sends the link to the launcher:
- Windows: HKCU\\Software\\Classes\\freevideo, written next to the Start menu shortcut, runs the launcher with the link
  as its argument (no administrator rights: the current user's classes only).
- Linux: the menu entry says MimeType=x-scheme-handler/freevideo and Exec=... %u; xdg-mime makes it the handler when
  no other program is.
- macOS: not yet. It needs macos_url_types() in the app's Info.plist (CFBundleURLTypes in scripts/build_macos.py), and a change of a
  packing script makes every system download the whole package once: it goes in with the next one that does. The system then
  sends an open-URL event, which Qt delivers as QFileOpenEvent to the running launcher (modern_launcher). Until then the
  plugin's page, which gets no answer to its link, shows its download part.
A new user who downloaded FreeVideo from a plugin's page: on the very first start of a new
installation, first_start_code looks for the share code in the downloaded file's name (Windows: the launcher .exe;
Linux: the AppImage), and only when there is none reads the clipboard once, keeping nothing but an FV code. Not on a
macOS that asks the person before an app reads the clipboard (macOS 16 and later): there the plugin's page keeps a
freevideo:// button instead.
A launcher already running gets the link from the next start over its single-instance socket ("open <link>\\n").
The link reaches the page as the address parameter freevideo_open=plugin:<id> or code:<code>.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

SCHEME = 'freevideo'
MAX_LENGTH = 200
_ID = re.compile(r'[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,38}/[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,63}')  # <owner>/<name>
_LINK = re.compile(r'freevideo://(plugin|code)/([A-Za-z0-9-]{1,64}(?:/[A-Za-z0-9-]{1,64})?)/?', re.I)
WINDOWS_KEY = r'Software\Classes\freevideo'
LINUX_TYPE = 'x-scheme-handler/freevideo'


def parse(link):
    """('plugin', id) or ('code', CODE) for a FreeVideo link, else None."""
    if not isinstance(link, str) or len(link) > MAX_LENGTH:
        return None
    match = _LINK.fullmatch(link.strip())
    if not match:
        return None
    kind, value = match.group(1).lower(), match.group(2)
    if kind == 'plugin':
        return ('plugin', value) if _ID.fullmatch(value) else None
    from .plugin_share import valid
    code = value.upper().replace('-', '')
    if code.startswith('FV') and len(code) == 9:
        code = code[2:]
    return ('code', code) if valid(code) else None


def link(kind, value):
    return '%s://%s/%s' % (SCHEME, kind, value)


def _is_link(argument):
    return isinstance(argument, str) and argument[:len(SCHEME) + 1].lower() == SCHEME + ':'


def only_link_argv(argv):
    """A start for a link runs with that link alone: when the first argument is a freevideo: link, every other argument
    is dropped before anything reads them (a crafted link that breaks out of its quotes on Windows cannot add
    --smoke-test or any other option). Other starts keep their arguments."""
    return list(argv[:2]) if len(argv) > 1 and _is_link(argv[1]) else list(argv)


def from_argv(argv):
    """The link a start was given as its first argument (Windows "%1", Linux %u), or None. A link anywhere else on
    the command line is not taken."""
    return argv[0].strip() if argv and _is_link(argv[0]) and parse(argv[0]) else None


START_VARIABLE = 'FREEVIDEO_OPEN_LINK'


def take_start_link(argv, smoke=False):
    """The link this launcher start was given (arguments, or FREEVIDEO_OPEN_LINK from the launcher that started it),
    left in FREEVIDEO_OPEN_LINK so a newer approved launcher started instead (it gets no arguments) still opens it."""
    if smoke:
        return None
    found = from_argv(argv) or os.environ.get(START_VARIABLE)
    if not parse(found):
        os.environ.pop(START_VARIABLE, None)
        return None
    os.environ[START_VARIABLE] = found
    return found


def clear_start_link():
    """This launcher keeps the link: nothing it starts (FreeVideo, helpers) inherits it."""
    os.environ.pop(START_VARIABLE, None)


FIRST_START_MARK = 'plugin-first-start.json'


def macos_asks_before_paste(version):
    """Whether this macOS shows a privacy prompt when an app reads the clipboard (macOS 16 and later)."""
    try:
        return int(str(version).split('.')[0]) >= 16
    except ValueError:
        return True  # unknown: do not risk the prompt


def code_in(text):
    """An FV code, or the code of a freevideo://code/ link, in text nobody pasted on purpose (a file name, the
    clipboard); a bare 7-character word does not count."""
    from .plugin_share import find
    if not isinstance(text, str) or len(text) > 5000:
        return None
    for match in re.finditer(r'freevideo://code/[A-Za-z0-9-]{1,20}', text, re.I):
        found = parse(match.group(0))
        if found:
            return found[1]
    found = find(text, bare=False)
    return found[1] if found and found[0] == 'code' else None


def code_from_file_name(path):
    return code_in(Path(str(path)).name) if path else None


def first_start_code(root, *, platform, executable=None, environ=None, read_clipboard=None, mac_version=''):
    """The share code a new user brought, once per installation; None when there is none or it was looked for before.

    Only a mark that the look happened is kept (no text, no code); the clipboard is read at most once, and only an FV
    code in it is used."""
    import json
    mark = Path(root) / FIRST_START_MARK
    if mark.exists():
        return None
    environ = os.environ if environ is None else environ
    name = executable if platform == 'win32' else environ.get('APPIMAGE') if platform.startswith('linux') else None
    code, source = code_from_file_name(name), 'file name'
    if code is None and read_clipboard is not None and not (platform == 'darwin' and macos_asks_before_paste(mac_version)):
        source = 'clipboard'
        try:
            text = read_clipboard()
            code = code_in(text)
        except Exception:
            code = None
        text = None
    try:
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text(json.dumps(dict(looked=True, found=bool(code), source=source if code else None)) + '\n',
                        encoding='utf-8')
    except OSError:
        return None  # without the mark it would look again at every start: rather not at all
    return code


def page_parameter(found):
    """The value of freevideo_open for the page: plugin:<id> or code:<code>."""
    return '%s:%s' % found


# --- Windows -----------------------------------------------------------------------------------------------------------

def windows_command(target):
    return '"%s" "%%1"' % target


def _command_target(command):
    match = re.match(r'\s*"([^"]+)"', command or '') or re.match(r'\s*(\S+)', command or '')
    return Path(match.group(1)) if match else None


def register_windows(target, *, winreg=None, newer_copy=None):
    """Make freevideo:// links start this launcher for the current user. {status: created|present|kept}.

    kept: the links already open another program (not a FreeVideo.exe), or a newer FreeVideo copy; left as they are."""
    if winreg is None:
        import winreg
    target = Path(target)
    command = windows_command(target)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WINDOWS_KEY + r'\shell\open\command') as key:
            current = winreg.QueryValueEx(key, '')[0]
    except OSError:
        current = None
    if current == command:
        return dict(status='present', target=str(target))
    named = _command_target(current)
    if named is not None and named.is_file():
        if named.name.lower() != 'freevideo.exe':
            return dict(status='kept', target=str(named))
        if newer_copy is not None and newer_copy(named):
            return dict(status='kept', target=str(named))
    values = ((WINDOWS_KEY, '', 'URL:FreeVideo'), (WINDOWS_KEY, 'URL Protocol', ''),
              (WINDOWS_KEY + r'\DefaultIcon', '', '"%s",0' % target),
              (WINDOWS_KEY + r'\shell\open\command', '', command))
    for path, name, value in values:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
    return dict(status='created', target=str(target))


# --- Linux -------------------------------------------------------------------------------------------------------------

def register_linux(desktop_id, applications, *, run=subprocess.run, which=shutil.which, environment=None):
    """Make our menu entry (which carries MimeType=x-scheme-handler/freevideo) the handler, unless another program is.
    {status: created|present|kept|not-applicable}."""
    if not which('xdg-mime'):
        return dict(status='not-applicable')
    options = dict(capture_output=True, text=True, timeout=30, env=environment, stdin=subprocess.DEVNULL)
    try:
        current = run(['xdg-mime', 'query', 'default', LINUX_TYPE], **options).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return dict(status='not-applicable')
    if current == desktop_id:
        return dict(status='present')
    if current and not current.lower().startswith('freevideo') and current != desktop_id:
        return dict(status='kept', handler=current)
    try:
        if which('update-desktop-database'):
            run(['update-desktop-database', str(applications)], **options)
        done = run(['xdg-mime', 'default', desktop_id, LINUX_TYPE], **options)
    except (OSError, subprocess.SubprocessError):
        return dict(status='not-applicable')
    return dict(status='created' if done.returncode == 0 else 'not-applicable')


# --- macOS -------------------------------------------------------------------------------------------------------------

def macos_url_types():
    """Info.plist CFBundleURLTypes for scripts/build_macos.py, which does not have them yet (above)."""
    return [dict(CFBundleURLName='org.flashml.FreeVideo.link', CFBundleURLSchemes=[SCHEME])]


def enabled():
    """Whether plugins are open (plugin_routes.enabled): only then does the first start look for the share code a new user
    brought (the clipboard is never read for a closed feature), and only then is the Linux menu entry the links' handler
    (it is rewritten at each start of the launcher, so it follows by itself). Where the plugin list was never read, as on
    every new installation, plugins are open and both of these still wait for it: the list must have said so."""
    from .plugin_routes import enabled as opened
    from .plugin_stop import forced, said
    return opened() and (forced() is True or (said() or {}).get('open') is True)
