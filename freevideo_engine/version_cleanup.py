"""Remove FreeVideo's own superseded copies after an update; never models or user files.

Every launcher update leaves the previous executable twice (its download and the
copy behind the desktop shortcut) and the previous source twice (the launcher's
copy and the installation's). An update of the user's ComfyUI used to leave a
whole separate ComfyUI environment, PyTorch included. Once the new version runs
ComfyUI, none of these is read again. Removal is limited to copies FreeVideo
itself wrote:

* updates/<sha256>/ in the launcher folder: the executable that digest names,
  checked, and interrupted downloads that stood still for a day; on a Mac the
  disk image, checked, with its two notes; never the running or approved one, a
  newer one downloaded and waiting to start, nor one a shortcut, a pinned
  taskbar item or a Dock item starts;
* source/<version>-<hash>/ in the launcher and installation folders: unmodified
  copies (each file as recorded in launcher-source.json, plus the installation
  binding, compiled bytecode, that version's setup logs and its editable-install
  metadata) older than the launcher's own or the one ComfyUI loads; never
  those, the one a running ComfyUI reports or one an environment installed in
  editable mode;
* launcher/application/<sha256>/ in the installation: the launcher an earlier
  desktop shortcut started, checked by its digest; never the current target or
  one any shortcut, pinned item or Dock item starts, nor one that another
  account using this installation has noted for its own (launcher/accounts);
* application/<sha256>/ in the launcher folder: the same copies for
  installations too deep for a shortcut path; never one any shortcut, pinned
  item or running launcher starts, this installation's target, or a copy of a
  running launcher's own version;
* envs/comfyui-*: a separate environment for this same ComfyUI folder that the
  current one replaced (none after going back from a later release, see
  later_version_left);
* the downloaded PyTorch wheel archives, once every environment has them.

Every path lies inside its folder and is reached without links or junctions. A
copy still in use is kept for the next run: no running process may name it as
its program, working folder, argument or PYTHONPATH, and Windows must allow
renaming the folder (it refuses while files inside are open). Package caches,
environments in use, models and outputs are never touched.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import time
import uuid

from .installation_cleanup import local_path, root_path
from .monitoring import save
from .long_paths import io_path, resolved as resolved_io, plain, plain_text, plain_data
from .system import windows
from .runtime_alias import is_junction, real_path, checked_real_path, AliasUnavailable

VERSION = re.compile(r'\d{4}\.\d{1,2}\.\d{1,2}\.\d{1,6}-[0-9a-f]{16}(?:-[0-9a-f]{8})?')
DIGEST = re.compile(r'[0-9a-f]{64}(?:-[0-9a-f]{8})?')
ENVIRONMENT = re.compile(r'comfyui-[0-9a-f]{16}')
RETIRED = re.compile(r'(?P<name>.+)\.retired-[0-9a-f]{8}')
EXECUTABLES = ('FreeVideo.exe', 'FreeVideo-Linux-x86_64.AppImage')
# What launcher_update downloads into updates/<sha256>/, and what a Mac's update writes beside its disk image.
PACKAGES = (*EXECUTABLES, 'FreeVideo-Windows-arm64.exe', 'FreeVideo-Mac-arm64.dmg')
MAC_NOTES = ('staged.txt', 'swap-app.sh')
STILL_SECONDS = 24 * 3600   # an update that arrived, or went on arriving, since then may be the one being installed
ACCOUNT_DAYS = 90       # how long the copies another account's icons start are kept after it last used FreeVideo


def tree_bytes(path):
    try:
        path = resolved_io(checked_real_path(path))
    except AliasUnavailable:
        return 0
    total = 0
    for directory, folders, files in os.walk(path, followlinks=False):
        folders[:] = [name for name in folders if not is_junction(Path(directory) / name)]
        for name in files:
            try:
                info = os.lstat(os.path.join(directory, name))
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
    return total


def digest(path):
    path = io_path(checked_real_path(path))
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            value.update(block)
    return value.hexdigest()


def plain_tree(path):
    """No redirects, retained originals or unreadable entries below path."""
    def unreadable(error):
        raise error
    try:
        path = resolved_io(checked_real_path(path))
        for directory, folders, files in os.walk(path, followlinks=False, onerror=unreadable):
            for name in [*folders, *files]:
                if '.replaced-' in name:
                    return False
                info = os.lstat(os.path.join(directory, name))
                if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                    return False
    except OSError:
        return False
    return True


def references():
    """Every path a running process names: its program, working folder, arguments
    and PYTHONPATH, which is how FreeVideo starts workers from a source folder."""
    try:
        import psutil
    except ImportError:
        return None  # Unknown: everything counts as in use.
    found = []
    for process in psutil.process_iter(['exe', 'cwd', 'cmdline']):
        info = process.info
        values = [info.get('exe'), info.get('cwd'), *(info.get('cmdline') or ())]
        try:
            values += (process.environ().get('PYTHONPATH') or '').split(os.pathsep)
        except (psutil.Error, OSError):
            pass  # Another user's process cannot run our copies.
        found += [os.path.normcase(plain_text(value)) for value in values if value]
    return found


def started_from(path, running):
    """Whether a running process uses path, by the references captured for this run."""
    if running is None:
        return True
    path = real_path(path)
    prefix = os.path.normcase(os.path.abspath(plain(path)))
    def reference(value):
        value = plain_text(value)
        if windows():
            # Process arguments can name the same installation through FV.
            # Keep the option prefix so the existing suffix/child test applies.
            option, separator, target = value.partition('=')
            part = target if separator and option.startswith('-') else value
            translated = real_path(part)
            if translated != Path(part):
                return option + separator + str(translated) if part == target else str(translated)
        return value
    # The folder itself, a path inside it, or an option ending with it (--root=...).
    values = (os.path.normcase(plain_text(reference(value))) for value in running)
    return any(value.endswith(prefix) or prefix + os.sep in value for value in values)


USER_FOLDERS = ('output', 'input', 'models', 'user', 'custom_nodes')


def protects(path, guarded):
    """Whether removing `path` would take a user folder of the ComfyUI folder or anything in one; the ComfyUI folder
    itself and its parents hold them all."""
    path = Path(os.path.abspath(path))
    return any(path.is_relative_to(folder) or folder.is_relative_to(path)
               for folder in (Path(os.path.abspath(f)) for f in guarded))


def remove(path, root, running=None):
    """Rename, then delete; a folder Windows cannot rename is still in use.

    A deletion that stops part-way leaves the renamed folder, which a later run
    finishes; nothing else ever has that name.
    """
    try:
        path, root = checked_real_path(path), checked_real_path(root)
        if is_junction(path) or started_from(io_path(path), running):
            return 0
        root, path = root_path(root, path)
    except AliasUnavailable:
        return 0
    if not local_path(root, path) or not plain_tree(path) or started_from(path, running):
        return 0
    size = tree_bytes(path)
    retired = path.with_name(path.name + '.retired-' + uuid.uuid4().hex[:8])
    try:
        os.rename(path, retired)
    except OSError:
        return 0
    shutil.rmtree(retired, ignore_errors=True)
    return size if not retired.exists() else size - tree_bytes(retired)


def finish_retired(parent, root, pattern):
    """Folders an earlier run renamed but could not finish deleting."""
    try:
        root, parent = root_path(root, parent)
    except AliasUnavailable:
        return 0
    released = 0
    if not local_path(root, parent):
        return released
    for path in sorted(io_path(parent).glob('*.retired-*')):
        match = RETIRED.fullmatch(path.name)
        if (match and pattern.fullmatch(match['name']) and path.is_dir()
                and local_path(Path(root), path) and plain_tree(path)):
            size = tree_bytes(path)
            shutil.rmtree(path, ignore_errors=True)
            released += size if not path.exists() else 0
    return released


def unchanged_source(path):
    """A materialized source exactly as deployed: launcher-source.json still describes every file."""
    try:
        path = resolved_io(checked_real_path(path))
        rows = json.loads((path / 'launcher-source.json').read_text(encoding='utf-8'))['sha256']
        if not isinstance(rows, dict) or not rows:
            return False
        seen = set()
        for directory, folders, files in os.walk(path, followlinks=False):
            if any(is_junction(Path(directory) / name) for name in folders):
                return False  # Refuse the source before walking a redirected child.
            for name in files:
                item = Path(directory) / name
                relative = item.relative_to(path).as_posix()
                if relative in rows:
                    if digest(item) != rows[relative]:
                        return False
                    seen.add(relative)
                elif relative not in ('launcher-source.json', 'comfyui.json') and not (
                        item.parent.name == '__pycache__' and item.suffix == '.pyc') and not (
                        # That version's setup logs and editable-install metadata.
                        relative.startswith(('.freevideo/comfy-setup/', 'freevideo_engine.egg-info/'))):
                    return False  # Something the user added.
        return seen == set(rows)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def editable_sources(engine):
    """Sources an environment installed in editable mode still imports from."""
    try:
        engine = resolved_io(checked_real_path(engine))
    except AliasUnavailable:
        return {None}
    from .engine_binding import editable_source
    found = set()
    for pattern in ('envs/*/Lib/site-packages/freevideo_engine-*.dist-info/direct_url.json',
                    'envs/*/lib/python3*/site-packages/freevideo_engine-*.dist-info/direct_url.json'):
        for path in io_path(engine).glob(pattern):
            try:
                source = editable_source(path)
                if source is not None:
                    found.add(str(source))
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                found.add(None)  # An unreadable record could name any source.
    return found


def resolved(value):
    try:
        return resolved_io(checked_real_path(value)) if value else None
    except (OSError, ValueError, TypeError):
        return None


def version(path):
    """The build version a source folder is named after, as numbers."""
    try:
        return tuple(int(part) for part in Path(path).name.split('-', 1)[0].split('.'))
    except (ValueError, TypeError):
        return None


def sources(parent, root, keep, current):
    """Source copies under parent older than the current one.

    A newer copy may belong to a newer launcher that is running; it is never
    an earlier version of this one.
    """
    rows = []
    try:
        root, parent = root_path(root, parent)
    except AliasUnavailable:
        return rows
    newest = version(current) if current else None
    if newest is None or not parent.is_dir() or not local_path(Path(root), parent):
        return rows
    keep = {path for path in map(resolved, keep) if path}
    for path in sorted(parent.iterdir()):
        if (not VERSION.fullmatch(path.name) or path.is_symlink() or is_junction(path)
                or not path.is_dir() or path.resolve() in keep):
            continue
        if (version(path) or newest) < newest and unchanged_source(path):
            rows.append(Path(plain(path)))
    return rows


def unfinished(name):
    """Whether launcher_update writes this name while a package arrives: the part, where it came from, and a copy that did
    not pass its check. Earlier versions wrote download-*.partial."""
    from .failed_copies import _SUFFIX
    if name.startswith('download-') and name.endswith('.partial'):
        return True
    return any(name in (package + '.partial', package + '.partial.source.json')
               or name.startswith(package) and _SUFFIX.fullmatch(name[len(package):]) for package in PACKAGES)


def downloads(parent, root, keep):
    """Launcher updates other than the running and the approved one."""
    rows = []
    try:
        root, parent = root_path(root, parent)
    except AliasUnavailable:
        return rows
    if not parent.is_dir() or not local_path(Path(root), parent):
        return rows
    for path in sorted(parent.iterdir()):
        if (not DIGEST.fullmatch(path.name) or path.is_symlink() or is_junction(path)
                or not path.is_dir() or path.name[:64] in keep):
            continue
        try:
            names = [item.name for item in path.iterdir()]
            packages = [name for name in names if name in PACKAGES]
            arriving = [name for name in names if unfinished(name)]
            notes = [name for name in names if name in MAC_NOTES and 'FreeVideo-Mac-arm64.dmg' in packages]
            if len(packages) + len(arriving) + len(notes) != len(names) or len(packages) > 1:
                continue
            if (any(name not in EXECUTABLES for name in names)
                    and max((path / name).lstat().st_mtime for name in names) > time.time() - STILL_SECONDS):
                continue
            if packages and digest(path / packages[0]) != path.name[:64]:
                continue
        except OSError:
            continue  # Unreadable: kept.
        rows.append(Path(plain(path)))
    return rows


def with_programs(targets):
    """These, and what belongs to each (start_program.py): the FreeVideo.exe behind the small program an icon starts, and the small
    program that waits for the icon."""
    from .start_program import behind, beside
    targets = list(targets)
    return targets + [program for path in targets for program in (behind(path), beside(path)) if program and program != path]


def recorded_targets(engine):
    """The launchers this installation's record says its shortcuts start: the desktop's, and the Start menu's, which is the only
    one where Windows did not allow the desktop. Only those that are there; empty when none is, or without a record that can
    be read."""
    try:
        record = json.loads((io_path(engine) / 'launcher' / 'desktop-shortcut.json').read_text(encoding='utf-8'))
        rows = [record, record.get('start_menu')]
        targets = [io_path(row['target']) for row in rows if isinstance(row, dict) and isinstance(row.get('target'), str) and row['target']]
        return [io_path(path) for path in with_programs(targets) if io_path(path).exists()]      # the program behind one that has gone is used all the same
    except (OSError, ValueError, TypeError, AttributeError):
        return []


def applications(parent, root, keep):
    """Launchers behind earlier desktop shortcuts, checked against the digest that names them."""
    rows = []
    try:
        root, parent = root_path(root, parent)
    except AliasUnavailable:
        return rows
    if not parent.is_dir() or not local_path(Path(root), parent):
        return rows
    keep = {path for path in map(resolved, keep) if path}
    for path in sorted(parent.iterdir()):
        if (not DIGEST.fullmatch(path.name) or path.is_symlink() or is_junction(path)
                or not path.is_dir() or path.resolve() in keep):
            continue
        try:
            names = sorted(item.name for item in path.iterdir())
            if 'launcher-build.json' in names:
                names.remove('launcher-build.json')
            if names == ['FreeVideo.app']:
                # The Mac copy is named by its executable and Info.plist digests.
                contents = path / 'FreeVideo.app' / 'Contents'
                actual = hashlib.sha256((digest(contents / 'MacOS' / 'FreeVideo') +
                                         digest(contents / 'Info.plist')).encode()).hexdigest()
            elif names in (['FreeVideo.exe'], ['FreeVideo.exe', '_internal'],
                           ['FreeVideo-Linux-x86_64.AppImage'], ['FreeVideo-Linux-x86_64.AppImage', 'freevideo.png']):
                actual = digest(path / names[0])
            else:
                continue
        except OSError:
            continue  # Unreadable: kept.
        if actual == path.name[:64]:
            rows.append(Path(plain(path)))
    return rows


def environments(engine, current):
    """Separate ComfyUI environments for the current ComfyUI folder that the current one replaced."""
    rows = []
    try:
        engine, current = checked_real_path(engine), checked_real_path(current)
        engine, current = resolved_io(engine), io_path(current)
        current_identity = json.loads((current / 'freevideo-host.json').read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return rows
    if not local_path(engine, engine / 'envs'):
        return rows
    for path in sorted((engine / 'envs').glob('comfyui-*')):
        if (not ENVIRONMENT.fullmatch(path.name) or path.is_symlink() or is_junction(path) or not path.is_dir()
                or path.resolve() == current.resolve()):
            continue
        try:
            identity = json.loads((path / 'freevideo-host.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue  # Without a receipt the owner is uncertain.
        if isinstance(identity, dict) and identity.get('comfy') == current_identity.get('comfy'):
            rows.append(Path(plain(path)))
    return rows


def torch_wheels(engine, pythons):
    """Downloaded PyTorch wheels that no environment can use any more.

    The wheels of the pinned versions stay: an environment rebuilt or repaired later (its interpreter gone, a changed
    cuDNN file, a startup repair) installs from them instead of downloading 2.5 GB again. A wheel goes once it is
    outside the pinned catalog and no environment here has its version installed: an earlier release's wheels.
    The "smallest disk" setup mode releases the whole folder itself (torch_download.release_cache).
    """
    try:
        engine = checked_real_path(engine)
        pythons = [checked_real_path(path) for path in pythons]
    except AliasUnavailable:
        return []
    engine = resolved_io(engine)
    if not windows():
        return []  # Other systems install PyTorch from the package cache.
    from .torch_download import REJECTED, catalog, installed_versions
    directory = io_path(engine) / 'downloads' / 'torch-wheels'
    if not pythons or not directory.is_dir() or not local_path(engine, directory):
        return []
    keep = {row['filename'] for row in catalog()}
    installed = set()
    for python in pythons:
        for package, version in installed_versions(python).items():
            installed.add((package.lower().replace('_', '-'), version))
    found = []
    for path in directory.iterdir():
        name = path.name
        if REJECTED in name and name.split(REJECTED)[0].endswith('.whl'):
            # A damaged copy set aside by an install that stopped before it could remove it.
            try:
                info = path.lstat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                found.append(Path(plain(path)))
            continue
        wheel = name.split('.partial')[0]
        if wheel in keep or not wheel.endswith('.whl'):
            continue
        # torch-2.13.0+cu130-cp312-cp312-win_amd64.whl -> ('torch', '2.13.0+cu130')
        # Only the PyTorch family's own wheels are judged; any other file here is left as it is.
        parts = wheel.split('-')
        if len(parts) < 5 or parts[0].lower() not in ('torch', 'torchvision', 'torchaudio'):
            continue
        if (parts[0].lower(), parts[1]) in installed:
            continue
        try:
            info = path.lstat()
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            found.append(Path(plain(path)))
    return found


def _links_below(folder):
    """The Windows shortcuts in a folder and below it; ValueError when any part of it cannot be listed."""
    def stop(error):
        raise ValueError('The folder could not be read') from error
    return [Path(parent) / name for parent, _, names in os.walk(folder, onerror=stop) for name in names if name.lower().endswith('.lnk')]


def freevideo_links(strict=True):
    """{shortcut: what it starts} of this person's Windows shortcuts that name FreeVideo: on the desktop, in the Start menu, pinned. None
    when one of them cannot be read; those that can, without `strict`."""
    from .desktop_shortcut import desktop_directory, read_link_targets
    folders = [desktop_directory()]
    for variable, relative in (('APPDATA', 'Microsoft/Windows/Start Menu'), ('PROGRAMDATA', 'Microsoft/Windows/Start Menu'),
                               ('APPDATA', 'Microsoft/Internet Explorer/Quick Launch'), ('PUBLIC', 'Desktop')):
        if os.environ.get(variable):
            folders.append(Path(os.environ[variable]) / relative)
    links = []
    for folder in folders:
        # The desktop: one FreeVideo may not write to can hold an icon of an earlier version, so whatever cannot be
        # read there (a folder that is away, any shortcut) leaves it unknown which copies are used.
        desktop = folder is folders[0]
        try:
            paths = _links_below(folder) if desktop else folder.rglob('*.lnk') if folder.is_dir() else ()
        except ValueError:
            if strict:
                raise
            continue
        for path in paths:
            try:
                data = path.read_bytes()[:1 << 16]
            except FileNotFoundError:
                continue   # deleted meanwhile
            except OSError:
                if strict and (desktop or 'freevideo' in path.name.lower()):
                    return None
                continue
            if b'FreeVideo' in data or 'FreeVideo'.encode('utf-16-le') in data:
                links.append(path)
    targets = read_link_targets(links)
    return None if strict and any(str(path) not in targets for path in links) else targets


def shortcut_targets():
    """Programs the user's own shortcuts, pinned taskbar items or Dock items start.

    Pinning a running launcher records the path of that exact copy, so a copy
    a shortcut names stays even when it is old. None when they cannot be read.
    """
    found = set()
    try:
        if windows():
            links = freevideo_links()
            if links is None:
                return None
            found |= {Path(target) for target in links.values()}
        elif sys.platform == 'linux':
            from .desktop_shortcut import desktop_entry_target, linux_desktop_directory
            data = os.environ.get('XDG_DATA_HOME', '')
            folders = [Path(data) if os.path.isabs(data) else Path.home() / '.local/share', linux_desktop_directory()]
            for path in [*(folders[0] / 'applications').glob('*.desktop'), *folders[1].glob('*.desktop')]:
                target = desktop_entry_target(path)
                if target is not None:
                    found.add(target)
        elif sys.platform == 'darwin':
            import plistlib
            from urllib.parse import unquote, urlsplit
            dock = plistlib.loads((Path.home() / 'Library/Preferences/com.apple.dock.plist').read_bytes())
            for key in ('persistent-apps', 'persistent-others', 'recent-apps'):
                for item in dock.get(key, []):
                    url = ((item.get('tile-data') or {}).get('file-data') or {}).get('_CFURLString', '')
                    if url.startswith('file://'):
                        found.add(Path(unquote(urlsplit(url).path).rstrip('/')))
    except FileNotFoundError:
        pass  # No Dock preferences yet.
    except Exception:
        return None
    return {path for path in map(resolved, with_programs(found)) if path}


def other_accounts_possible(engine):
    """Whether another account of this computer may use the installation: not one inside this account's own folder."""
    home = Path.home()
    if Path(plain(engine)).is_relative_to(home):
        return False
    try:
        return any(entry.is_dir() and entry.name.lower() not in
                   (home.name.lower(), 'public', 'default', 'default user', 'all users', 'shared') for entry in os.scandir(home.parent))
    except OSError:
        return True


def _noted_copies(path):
    return {str(name) for name in json.loads(path.read_text(encoding='utf-8'))['copies']}


def copies_of_other_accounts(engine, launcher_root, linked, targets):
    """The launcher copies in this installation that the icons of other accounts start, by folder name; None while that is
    not known. Two Windows accounts can use one installation, and neither can read the other's desktop, Start menu and
    pinned items: each notes here which copies its own start, whenever it cleans up. A note counts until its account has not
    done so for ACCOUNT_DAYS, so one that is gone holds no disk space for ever."""
    folder = io_path(engine) / 'launcher' / 'accounts'
    mine = folder / (hashlib.sha256(os.path.normcase(plain_text(launcher_root)).encode('utf-8')).hexdigest()[:16] + '.json')
    used = {path.parent.name for path in (targets if linked is None else linked) if DIGEST.fullmatch(path.parent.name)}
    if linked is None:      # this account's icons cannot be read now: what it noted last still holds
        try:
            used |= _noted_copies(mine)
        except (OSError, ValueError, KeyError, TypeError):
            pass
    try:
        if not folder.is_dir() and other_accounts_possible(engine):
            # Nobody could note anything before: what is there now may be another account's.
            save(folder / 'earlier.json', dict(copies=sorted(
                path.name for kind in ('application', 'application.noindex') for path in (folder.parent / kind).glob('*') if DIGEST.fullmatch(path.name))))
        save(mine, dict(copies=sorted(used)))
    except OSError:
        pass
    found = set()
    for path in folder.glob('*.json'):
        if path.name == mine.name:
            continue
        try:
            if abs(time.time() - path.stat().st_mtime) > ACCOUNT_DAYS * 86400:
                try:
                    path.unlink()
                except OSError:
                    pass
                continue
            found |= _noted_copies(path)
        except FileNotFoundError:
            continue
        except (OSError, ValueError, KeyError, TypeError):
            return None
    return found


def superseded(candidate, current):
    """Whether the running launcher is this build or a newer one of the same kind."""
    if current is None:
        return False
    from .launcher_update import manifest, newer
    try:
        candidate = manifest(candidate)
        return candidate['revision'] == current['revision'] or newer(current, candidate)
    except (ValueError, TypeError, KeyError, AttributeError):
        return False


def approved_digests(launcher_root, current=None):
    """The approved update, and a found one the running launcher would still offer."""
    keep = set()
    try:
        launcher_root = resolved_io(checked_real_path(launcher_root))
    except AliasUnavailable:
        return keep
    updates = io_path(launcher_root) / 'updates'
    for name, read in (('active.json', lambda value: value['candidate']), ('available.json', lambda value: value)):
        try:
            found = read(json.loads((updates / name).read_text(encoding='utf-8')))
            digest = str(found['asset']['sha256'])
        except (OSError, ValueError, TypeError, KeyError):
            continue
        # A reminder of an update older than the running launcher is ignored by
        # the launcher too; only an unknown or newer one keeps its download.
        if name == 'available.json' and superseded(found, current):
            continue
        keep.add(digest)
    return keep


def rollback_note(launcher_root):
    """What a later release wrote when the user went back from it (updates/rollback.json); {} when none."""
    try:
        value = json.loads((io_path(launcher_root) / 'updates' / 'rollback.json').read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def later_version_left(launcher_root, build):
    """The note's row for the version that was left, when it is later than the running build; else None."""
    from .release_notes import older
    left = rollback_note(launcher_root).get('left') if launcher_root else None
    return left if isinstance(left, dict) and isinstance(build, dict) and older(build, left) else None


def run(*, launcher_root=None, launcher_source=None, launcher_build=None, running=(), engine=None,
        comfy_root=None, engine_source=None, server_source=None, receipt=True):
    """Remove what the current launcher and installation no longer use; report what was freed."""
    result = dict(released_bytes=0, download_bytes=0, removed=[], kept=[])
    try:
        launcher_root = checked_real_path(launcher_root) if launcher_root else None
        engine = checked_real_path(engine) if engine else None
        comfy_root = checked_real_path(comfy_root) if comfy_root else None
    except AliasUnavailable:
        result['kept'].append(dict(kind='installation', reason='invalid runtime alias'))
        return result
    launcher_root = resolved_io(launcher_root) if launcher_root else None
    engine = resolved_io(engine) if engine else None
    comfy_root = resolved_io(comfy_root) if comfy_root else None
    from .locking import runtime_lock
    snapshot = references()
    engine = io_path(engine).absolute() if engine else None

    # The user's works, uploads, models, saved workflows and nodes live in the ComfyUI folder: no removal may be
    # that folder, hold it, or reach into those parts of it, whatever the layout (the engine can sit inside it).
    guarded = [io_path(comfy_root).absolute() / name for name in USER_FOLDERS] if comfy_root else []

    # After going back from a later release, going forward again should not download it once more. Its launcher
    # copies carry its digest in their path; its sources are newer than ours, which is never removed anyway.
    left = later_version_left(launcher_root, launcher_build)
    spared = {part[:64] for part in re.split(r'[\\/]', str(left.get('exe'))) if DIGEST.fullmatch(part)} if left else set()

    def drop(path, root, kind):
        path = io_path(path)
        if guarded and protects(path, guarded):
            result['kept'].append(dict(kind=kind, path=plain(path), reason='user folder'))
            return
        if path.name[:64] in spared:
            return
        released = remove(path, root, snapshot)
        if not Path(path).exists():
            result['released_bytes'] += released
            result['removed'].append(dict(kind=kind, path=plain(path), bytes=released))
        else:
            result['kept'].append(dict(kind=kind, path=plain(path), reason='in use'))

    running = [path for path in map(resolved, running) if path]
    # The previous version, and the one just left after going back, stay (update_rollback).
    rollback = dict(exes=[], sources=[])
    if launcher_root and launcher_build:
        try:
            from . import update_rollback
            # A version that never noted itself (from before going back existed) is found on disk first, so this
            # very cleanup keeps it.
            update_rollback.claim_previous(launcher_root, launcher_build, engine=engine)
            rollback = update_rollback.kept(launcher_root, launcher_build)
        except Exception:
            rollback = None
    linked = shortcut_targets()
    if rollback is None:
        linked = None  # Unknown which copies the way back needs: keep every launcher copy this run.
        rollback = dict(exes=[], sources=[])
        result['kept'].append(dict(kind='launcher-copies', reason='rollback record unreadable'))
    if linked is None:
        result['kept'].append(dict(kind='launcher-copies', reason='shortcuts unreadable'))
    if launcher_root:
        launcher_root = io_path(launcher_root).absolute()
        keep = approved_digests(launcher_root, launcher_build) | {path.parent.name[:64] for path in [*running, *(linked or ()), *rollback['exes']]}
        for path in downloads(launcher_root / 'updates', launcher_root, keep) if linked is not None else ():
            drop(path, launcher_root, 'launcher-update')
        result['released_bytes'] += finish_retired(launcher_root / 'updates', launcher_root, DIGEST)
        editable = editable_sources(engine) if engine else set()
        if None not in editable:
            for path in sources(launcher_root / 'source', launcher_root, {launcher_source, *editable, *rollback['sources']}, launcher_source):
                drop(path, launcher_root, 'launcher-source')
        result['released_bytes'] += finish_retired(launcher_root / 'source', launcher_root, VERSION)
        if linked is not None:
            # Copies for installations too deep for a shortcut path (desktop_shortcut.copies_folder),
            # shared by every installation: keep what any shortcut, running launcher or this
            # installation's record starts, and the copy of a running launcher's own version.
            keep = {path.parent for path in [*running, *linked, *rollback['exes']]}
            if engine:
                keep.update(path.parent for path in recorded_targets(engine))
            versions = {path.parent.name[:64] for path in running}
            for path in applications(launcher_root / 'application', launcher_root, keep):
                if path.name[:64] not in versions:
                    drop(path, launcher_root, 'launcher-copy')
            result['released_bytes'] += finish_retired(launcher_root / 'application', launcher_root, DIGEST)
    if engine:
        receipt_source, in_use = None, set()
        if comfy_root:
            from .installed_files import node_source, recorded
            receipt_source = (recorded(engine, comfy_root) or {}).get('source')
            # The FreeVideo a ComfyUI of the user's still loads as a node stays too.
            loaded = node_source(comfy_root)
            if loaded:
                in_use.add(loaded)
        editable = editable_sources(engine)
        # Unknown which copy ComfyUI or an environment loads: keep them all.
        if receipt_source and None not in editable:
            for path in sources(engine / 'launcher' / 'source', engine,
                                {receipt_source, engine_source, server_source, *in_use, *editable, *rollback['sources']}, receipt_source):
                drop(path, engine, 'engine-source')
            result['released_bytes'] += finish_retired(engine / 'launcher' / 'source', engine, VERSION)
        targets = recorded_targets(engine)
        others = copies_of_other_accounts(engine, launcher_root, linked, targets) if launcher_root else set()
        if others is None:
            result['kept'].append(dict(kind='launcher-copies', reason='another account unreadable'))
        elif targets and linked is not None:
            keep = {*(path.parent for path in targets), *(path.parent for path in [*running, *linked, *rollback['exes']])}
            for folder in ('application', 'application.noindex'):
                for path in applications(engine / 'launcher' / folder, engine, keep):
                    if path.name not in others:
                        drop(path, engine, 'launcher-copy')
                result['released_bytes'] += finish_retired(engine / 'launcher' / folder, engine, DIGEST)
        # Environments and downloads belong to installation: never race it.
        try:
            with runtime_lock(engine / 'setup.lock', inherit=False), \
                    runtime_lock(engine / 'launcher' / 'host-setup.lock', inherit=False):
                pythons, current = [], None
                try:
                    machine = json.loads((engine / 'machine.json').read_text(encoding='utf-8'))
                    pythons.append(io_path(machine['python']))
                except (OSError, ValueError, KeyError, TypeError):
                    machine = None
                try:
                    host = json.loads((engine / 'launcher' / 'comfy-host.json').read_text(encoding='utf-8'))
                    current = io_path(host['environment'])
                    pythons.append(io_path(host['python']))
                except (OSError, ValueError, KeyError, TypeError):
                    pass
                # What setup moved out of the way when Windows did not let it delete an environment.
                from .environment_aside import NAMES
                result['released_bytes'] += finish_retired(engine / 'envs', engine, NAMES)
                if current is not None and current.is_dir() and local_path(engine, current):
                    # An environment records no release, so after going back none can be told to be an earlier one.
                    for path in environments(engine, current) if left is None else ():
                        drop(path, engine, 'comfyui-environment')
                    result['released_bytes'] += finish_retired(engine / 'envs', engine, ENVIRONMENT)
                # Offline package extractions and download leftovers that duplicate verified model files.
                from .package_cleanup import run as package_leftovers
                leftovers = package_leftovers(engine, comfy_root, running=snapshot)
                result['released_bytes'] += leftovers['released_bytes']
                result['removed'] += leftovers['removed']
                result['kept'] += leftovers['kept']
                result['copied_model_bytes'] = leftovers['copied_model_bytes']
                result['copied_model_reason'] = leftovers['copied_model_reason']
                if machine and machine.get('ready') is True and all(python.is_file() for python in pythons):
                    for path in torch_wheels(engine, pythons):
                        path = io_path(path)
                        try:
                            size = path.stat().st_size
                            path.unlink()
                            result['released_bytes'] += size
                            result['download_bytes'] += size
                            result['removed'].append(dict(kind='torch-wheel', path=plain(path), bytes=size))
                        except OSError:
                            result['kept'].append(dict(kind='torch-wheel', path=plain(path), reason='in use'))
        except OSError as error:  # Includes BlockingIOError: an installation holds the lease.
            result['kept'].append(dict(kind='installation', reason=type(error).__name__))
        if receipt and result['removed']:
            save(engine / 'logs' / ('cleanup-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '.json'), result)
    if launcher_root:
        # Last, after the engine's copies of earlier sources went too: earlier versions must not offer one whose
        # files are gone (update_rollback._settled).
        try:
            from . import update_rollback
            update_rollback.settle(launcher_root)
        except Exception:
            pass
    return plain_data(result)
