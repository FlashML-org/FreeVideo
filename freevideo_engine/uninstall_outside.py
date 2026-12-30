"""What an installation has outside its own folders: icons, menu entries, the freevideo command, the service of the user's session, and
its place in the launcher's settings. One is this installation's when what it starts lies in it. All of them are looked for again each
time and none is needed for the next one, so that it does not matter where the computer goes off.
"""
import contextlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys

from .long_paths import io_path, plain, resolved

SELECTED = 'installation', 'engine', 'comfy', 'python', 'offline_runtime', 'models'          # of the launcher's settings


def _inside(target, engine):
    """By name: what it starts is gone by now."""
    if not target:
        return False
    target = Path(os.path.normcase(plain(os.path.abspath(target))))
    return any(target.is_relative_to(os.path.normcase(plain(one))) for one in {os.path.abspath(engine), str(resolved(engine))})


def _receipt(engine):
    try:
        said = json.loads((io_path(engine) / 'launcher/desktop-shortcut.json').read_text(encoding='utf-8'))
        return said if isinstance(said, dict) else {}
    except (OSError, ValueError):
        return {}


def _text(path):
    try:
        return path.read_text(encoding='utf-8', errors='replace') if path.is_file() and not path.is_symlink() else ''
    except OSError:
        return ''


def _names(path, engine, quote):
    """Whether this file of the terminal's setup starts this installation: it names the folder, written as that kind of file writes it."""
    text = _text(path)
    return any(re.search(' --root ' + re.escape(quote(one)) + r'(?=\s|$)', text) for one in {os.path.abspath(engine), str(resolved(engine))})


def links(engine):
    """[{path, target}] of the icon and the menu entry as the launcher wrote them down here, to be asked before that goes: where the
    program lies outside the installation, nothing else says whose they are."""
    said = _receipt(engine)
    menu = said.get('start_menu')
    return [dict(path=row['path'], target=row['target']) for row in (said, menu if isinstance(menu, dict) else {})
            if isinstance(row.get('path'), str) and isinstance(row.get('target'), str)]


def _same(first, second):
    return os.path.normcase(plain(os.path.abspath(first))) == os.path.normcase(plain(os.path.abspath(second)))


def _ours(path, target, engine, written):
    """What starts a program of this installation, or was written down here and by no other installation: several can share a program."""
    if not target or _inside(target, engine):
        return bool(target)
    from .other_installations import opened
    others = [row for other in opened() if not _same(resolved(other), engine) for row in links(other)]
    return (any(_same(row['path'], path) and _same(row['target'], target) for row in written)
            and not any(_same(row['path'], path) or _same(row['target'], target) for row in others))


def _windows(engine, written):
    from . import desktop_shortcut as shortcuts
    for folder in (shortcuts.desktop_directory, shortcuts.start_menu_directory):
        try:
            there = list(folder().glob('*.lnk'))
            named = shortcuts.read_link_targets(there)
        except (OSError, AttributeError, ValueError):
            continue
        yield from (path for path in there if _ours(path, named.get(str(path)), engine, written))


def _mac(engine, written):
    for path in {Path(row['path']) for row in written}:
        if path.is_symlink() and _ours(path, os.readlink(path), engine, written):
            yield path


def _linux(engine, written):
    from . import comfy_service as terminal, desktop_shortcut as shortcuts
    data = shortcuts._xdg('XDG_DATA_HOME', Path.home() / '.local/share')
    menu, own = data / 'applications' / (shortcuts.APP_ID + '.desktop'), data / 'applications' / terminal.DESKTOP_ID
    gone = [path for path in (menu, shortcuts.linux_desktop_directory() / 'FreeVideo.desktop')
            if _ours(path, shortcuts.desktop_entry_target(path), engine, written)]
    if gone and not (_text(menu) and menu not in gone):
        gone.append(data / 'icons/hicolor/512x512/apps' / (shortcuts.APP_ID + '.png'))
    yield from filter(os.path.lexists, gone)
    command = Path.home() / '.local/bin/freevideo'
    if terminal.WRAPPER_MARK in _text(command) and _names(command, engine, shlex.quote):
        yield command
    if _names(own, engine, shortcuts.desktop_quote):
        yield own
        kind = data / 'mime/packages/freevideo-project.xml'
        if _text(kind) == terminal.PROJECT_MIME_XML:
            yield kind


def entries(engine, written):
    """The icons, menu entries and commands that start this installation. `written`: what links said before anything went."""
    yield from (_windows if os.name == 'nt' else _mac if sys.platform == 'darwin' else _linux)(engine, written)


def service(engine):
    """Whether FreeVideo of this installation starts with the user's session."""
    from . import comfy_service as terminal
    return sys.platform.startswith('linux') and _names(terminal.unit_path(), engine, terminal.systemd_quote)


@contextlib.contextmanager
def service_stopped(engine):
    """Its service would open the page again. It is only stopped at first, and runs again where the uninstall does not begin; what is
    given takes it out for good."""
    from . import comfy_service as terminal
    if not service(engine):
        yield lambda: None
        return
    ran, out = bool(shutil.which('systemctl')) and terminal.systemctl('is-active', terminal.UNIT).returncode == 0, []
    if ran:
        terminal.systemctl('stop', terminal.UNIT)

    def for_good():
        terminal.disable_unit(out=lambda text: None)
        out.append(True)
    try:
        yield for_good
    finally:
        if ran and not out:
            terminal.systemctl('start', terminal.UNIT)


def remove(engine, settings=False, written=()):
    """Delete them. Returns those that could not be deleted: an icon that stays starts nothing, and keeps nothing else from going."""
    left, went = [], []
    for path in list(entries(engine, written)):
        try:
            path.unlink()
            went.append(path)
        except FileNotFoundError:
            pass
        except OSError:
            left.append(plain(path))
    if any(path.name == 'freevideo-project.xml' for path in went) and shutil.which('update-mime-database'):
        try:
            subprocess.run(['update-mime-database', str(went[-1].parents[1])], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        except (OSError, subprocess.SubprocessError):
            pass
    _forget(engine, settings)
    return left


def _forget(engine, settings):
    """The launcher's settings no longer name it. They go where they are to go too and name no other installation, and never when
    another computer wrote them: the language, the folders of models and the like are the person's."""
    from . import launcher_settings
    from .monitoring import save
    store = launcher_settings.model_directory_store()
    ours = lambda value: _inside((value.get('installation') or {}).get('engine') or value.get('engine'), engine)
    with store.exclusive():
        found = {path: value for one in store.paths for path in (one, one.with_suffix('.previous.json')) if (value := launcher_settings.read(path))
                 and (one == store.local or not store.foreign(value))}
        if not any(map(ours, found.values())):
            return
        others = any((value.get('installation') or {}).get('engine') and not ours(value) for value in found.values())
        for path, value in found.items():
            try:
                if others or not settings:
                    if ours(value):
                        save(path, {key: item for key, item in value.items() if key not in SELECTED})
                elif path.parent != store.local.parent:         # the launcher's own folder goes when its window has closed
                    path.unlink()
            except OSError:
                continue
        if not others and store.primary != store.local:
            for name in ('lora-fingerprints.json', *(('lora-triggers.json',) if settings else ())):         # the first is only computed
                try:
                    (store.primary.parent / name).unlink()
                except OSError:
                    continue
            try:
                store.primary.parent.rmdir()        # what the person saved there, such as reports, stays with it
            except OSError:
                pass
